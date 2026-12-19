"""A new agent's chat opens at once and its first answer waits only for what it must:
one push, the warm-up started by the push itself, and a turn held (not refused) meanwhile."""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import CallbackManager

from jarvis.chat import new_chat_warmup, prepare, user_agent_sync, user_agents
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as


def _pending_new(test, owner=OWNER, **values):
	"""A new agent: Pending and never pushed."""
	row = test.make_agent(owner, synced=False, **values)
	frappe.db.set_value(DOCTYPE, row.name, {"sync_status": "Pending", "synced_at": None, "sync_error": ""})
	return frappe.db.get_value(DOCTYPE, row.name, "*", as_dict=True)


class TestOneSyncJobPerCreate(FrappeTestCase):
	def test_two_asks_in_one_transaction_check_for_a_queued_job_at_commit(self):
		# Breaks if a create (two saves, two asks) queues the push twice: the dedupe check
		# ran when each ask was made, before the first job existed, so both passed it.
		queued = []

		def fake_enqueue(method, **kw):
			assert "enqueue_after_commit" not in kw  # the check must run at commit, not now
			if kw.get("deduplicate") and kw["job_id"] in queued:
				return
			queued.append(kw["job_id"])

		after_commit = CallbackManager()
		real = user_agent_sync.request_sync
		was, frappe.flags.in_test = frappe.flags.in_test, False
		self.addCleanup(setattr, frappe.flags, "in_test", was)
		with (
			patch.object(frappe.db, "after_commit", after_commit),
			patch("frappe.enqueue", side_effect=fake_enqueue) as enq,
		):
			real()
			real()
			enq.assert_not_called()
			after_commit.run()
		self.assertEqual(queued, [user_agent_sync.JOB_ID])


class TestOwnerMayChatWhileFirstPushRuns(UserAgentCase):
	def test_only_the_owner_of_a_never_synced_agent_gets_through(self):
		# Breaks if a shared person, or an edited agent catching up, opens a chat the runtime
		# cannot answer (they must keep the "not ready yet" refusal).
		new = frappe._dict(_pending_new(self))
		user_agents.refuse_unusable(new, user=OWNER)
		with self.assertRaises(user_agents.UserAgentNotReadyError):
			user_agents.refuse_unusable(new, user=OTHER)
		with self.assertRaises(user_agents.UserAgentNotReadyError):
			user_agents.refuse_unusable(new)
		edited = frappe._dict({**new, "synced_at": frappe.utils.now()})
		with self.assertRaises(user_agents.UserAgentNotReadyError):
			user_agents.refuse_unusable(edited, user=OWNER)

	def test_start_chat_creates_the_thread_while_pending_without_warming_it(self):
		# Breaks if chat-first cannot open the conversation, or warms a session on a runtime
		# that does not hold the agent yet (a failed warm that burns a cap slot).
		from jarvis.chat import user_agents_api

		row = _pending_new(self)
		with _as(OWNER), patch.object(new_chat_warmup.Warmup, "_set") as warm_set:
			res = user_agents_api.start_user_agent_chat(row.name)
		self.assertTrue(res["created"])
		self.assertEqual(
			frappe.db.get_value("Jarvis Conversation", res["conversation"], "user_agent"), row.agent_id
		)
		warm_set.assert_not_called()
		with _as(OWNER):
			self.assertEqual(new_chat_warmup.status(res["conversation"])["state"], new_chat_warmup.SYNCING)


class TestTurnWaitsForTheFirstPush(UserAgentCase):
	def _gate(self, **fields):
		frappe.db.delete(DOCTYPE)  # the site caps agents per person
		row = _pending_new(self)
		if fields:
			frappe.db.set_value(DOCTYPE, row.name, fields)
		return user_agents.sync_gate(row.agent_id)

	def test_gate_holds_while_a_push_is_coming_and_fails_when_none_will(self):
		# Breaks if a waiting message hangs for the 5 minute sweep after a refused push, or
		# is sent to a runtime that has no such agent.
		with patch("jarvis.chat.user_agent_sync.push_started", return_value=False):
			self.assertEqual(self._gate(), "hold")
			self.assertEqual(self._gate(sync_error="settings_changed"), "hold")
			with patch("frappe.utils.background_jobs.is_job_enqueued", return_value=False):
				self.assertEqual(self._gate(sync_error="overloaded"), "fail")
			with patch("frappe.utils.background_jobs.is_job_enqueued", return_value=True):
				self.assertEqual(self._gate(sync_error="overloaded"), "hold")
			self.assertEqual(self._gate(sync_status="Failed", sync_error="InvalidUserAgents"), "fail")
			self.assertEqual(self._gate(sync_status="Synced", sync_error=""), "")

	def test_prepare_leaves_a_held_turn_queued(self):
		# Breaks if the turn is claimed (and a session minted) before the agent exists.
		with (
			patch.object(prepare, "_agent_sync_gate", return_value="hold"),
			patch.object(prepare, "_claim_preparing_unit") as claim,
		):
			out = prepare.run_prepare("no-such-run")
		self.assertEqual(out["skipped"], "agent_syncing")
		claim.assert_not_called()

	def test_prepare_ends_a_turn_with_the_error_card_when_the_push_failed(self):
		# Breaks if a failed first push leaves the person's message queued for ever.
		conv = frappe.get_doc({"doctype": "Jarvis Conversation", "title": "t", "status": "Active"}).insert()
		turn = {"conversation": conv.name, "seed_message": "no-such-message", "version": 1}
		with (
			patch.object(prepare, "_agent_sync_gate", return_value="fail"),
			patch.object(
				prepare.txn,
				"replay_on_conflict",
				side_effect=[{"turn": turn, "claimed": True}, (True, "ASSISTANT-1")],
			),
			patch.object(prepare, "_prepare_error") as err,
		):
			out = prepare.run_prepare("no-such-run")
		self.assertEqual(out["skipped"], "agent_unavailable")
		err.assert_called_once()
		# The error lands on the assistant row, so the person sees the card, not a silent turn.
		self.assertEqual(err.call_args.args[2], "ASSISTANT-1")


class TestSettleStartsTheWarmUp(UserAgentCase):
	def _push(self):
		with (
			patch("jarvis.admin_client.post_push_user_agents", return_value={}),
			patch.object(frappe.db, "commit"),
			patch.object(frappe.db, "rollback"),
			patch("frappe.publish_realtime") as publish,
			patch.object(new_chat_warmup.Warmup, "start", return_value="warming") as warm,
		):
			user_agent_sync.run_sync()
		return publish, warm

	def test_the_owner_hears_of_the_new_agent_and_its_blank_thread_warms_at_once(self):
		# Breaks if the chat waits for the client to poll and route before the warm-up starts
		# (the 28-36 s warm-up then begins seconds late), or tells the wrong person.
		row = _pending_new(self)
		with _as(OWNER):
			thread = user_agents.open_conversation(frappe._dict(row))
		publish, warm = self._push()
		args, kwargs = publish.call_args
		self.assertEqual(args[0], user_agent_sync.SYNCED_EVENT)
		self.assertEqual(args[1], {"agents": [row.name]})
		self.assertEqual(kwargs["user"], OWNER)
		self.assertTrue(kwargs["after_commit"])
		warm.assert_called_once_with(user=OWNER, after_commit=False)
		self.assertEqual(frappe.db.get_value(DOCTYPE, row.name, "sync_status"), "Synced")
		self.assertTrue(thread)

	def test_an_agent_that_was_already_synced_is_not_announced_again(self):
		# Breaks if every push (which rewrites every row as Synced) spams every owner with an
		# event and a warm-up for agents that did not change.
		self.make_agent(OWNER, synced=True)
		publish, warm = self._push()
		publish.assert_not_called()
		warm.assert_not_called()

	def test_an_edit_catching_up_takes_no_event_and_no_warm_slot(self):
		# Breaks if every edit of an agent (Pending again, but synced before) spends a warm-up
		# cap slot (3 per site) on a thread that is already warm.
		row = self.make_agent(OWNER, synced=False)
		frappe.db.set_value(DOCTYPE, row.name, "synced_at", frappe.utils.now())
		publish, warm = self._push()
		publish.assert_not_called()
		warm.assert_not_called()
