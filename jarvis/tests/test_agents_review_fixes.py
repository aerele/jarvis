"""Security review fixes for the agent card, memory and routine triggers (Amendments 11)."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

from jarvis.agents import (
	access,
	api_agents,
	api_memory,
	api_routines,
	lifecycle,
	memory,
	routine_store,
	runner,
	triggers,
)
from jarvis.chat import user_agent_sync, user_agents
from jarvis.connectors import broker
from jarvis.exceptions import AdminContractError
from jarvis.tests import test_agents_card as _card
from jarvis.tests._user_agent_helpers import DOCTYPE, ONE_STEP, OTHER, OWNER, UserAgentCase, _as
from jarvis.tests.test_part3_security import _ensure_user

ROUTINE = "Jarvis Routine"
MEMORY = "Jarvis Agent Memory"
START = "jarvis.agents.runner.start"
SM = "af-review-sm@example.com"


def routine_name_log(title):
	return frappe.db.count("Error Log", {"method": title})


def bell(user, like):
	return frappe.db.count("Notification Log", {"for_user": user, "subject": ["like", like]})


class TriggerCase(UserAgentCase):
	def setUp(self):
		super().setUp()
		frappe.db.delete(ROUTINE)
		triggers.clear_cache()
		self.addCleanup(triggers.clear_cache)
		self.agent = self.make_agent()
		self.start = self._start(patch(START, return_value="RUN-1"))

	def agent_with_room(self, owner) -> str:
		"""The test agent, or a fresh one once ``owner`` keeps the per-agent routine cap on it:
		these tests need more routines than one agent may hold."""
		held = frappe.db.count(ROUTINE, {"agent": self.agent.name, "routine_owner": owner})
		if held < routine_store.MAX_PER_AGENT:
			return self.agent.name
		self.agent = self.make_agent()
		return self.agent.name

	def routine(self, *, enabled=True, owner=OWNER, **values) -> str:
		fields = {
			"agent": self.agent_with_room(owner),
			"title": "rt",
			"trigger_type": "manual",
			"steps": [dict(ONE_STEP)],
			**values,
		}
		name = routine_store.save_routine(fields, owner=owner)
		if enabled:
			routine_store.set_enabled(name, True, owner=owner)
		return name

	def doc_routine(self, condition=None, **values) -> str:
		return self.routine(
			trigger_type="document_event",
			event_doctype="ToDo",
			event="on_update",
			event_condition=condition,
			**values,
		)

	def todo(self, allocated_to=OWNER, **values):
		doc = frappe.get_doc(
			{"doctype": "ToDo", "description": "first", "allocated_to": allocated_to, **values}
		)
		doc.insert(ignore_permissions=True)
		return doc


class TestTriggerReview(TriggerCase):
	# S1
	def test_a_switched_off_routine_does_not_start_from_a_stale_map(self):
		name = self.doc_routine()
		self.assertIn("ToDo", triggers._routine_map())
		frappe.db.set_value(ROUTINE, name, "enabled", 0)  # no cache clear
		self.todo()
		self.start.assert_not_called()

	# S2
	def test_a_refused_start_leaves_no_message_for_the_saver(self):
		self.doc_routine()
		self.start.side_effect = lambda *a, **k: frappe.throw("You have used your runs for today.")
		self.todo()
		self.assertNotIn("used your runs", json.dumps(getattr(frappe.local, "message_log", [])))

	def test_a_condition_date_message_does_not_reach_the_saver(self):
		with self.assertRaises(frappe.ValidationError):
			triggers.validate_condition("ToDo", '{"creation": {">": "not a date AUTHORSECRET"}}', OWNER)
		self.assertNotIn("AUTHORSECRET", json.dumps(getattr(frappe.local, "message_log", [])))
		name = self.doc_routine()
		frappe.db.set_value(ROUTINE, name, "event_condition", '{"creation": {">": "AUTHORSECRET"}}')
		self.todo()  # fire time: the bad operand is refused without a message for the saver
		self.assertNotIn("AUTHORSECRET", json.dumps(getattr(frappe.local, "message_log", [])))
		self.start.assert_not_called()

	# S3
	def test_a_long_document_name_still_fires_with_a_short_key(self):
		self.doc_routine()
		doc = self.todo()
		self.start.reset_mock()
		self.deferred.reset_mock()
		self.deferred.side_effect = None  # no record by this name: read the hand-off itself
		doc.name = "x" * 120
		triggers.on_doc_event(doc, "on_update")
		(start,) = self.deferred.call_args.args[0]
		key = start["context"]["dedupe_key"]
		self.assertLessEqual(len(key), 140)
		self.assertTrue(key.startswith(start["routine"] + ":"))
		doc.name = "y" * 120
		self.assertNotEqual(key, triggers.event_key("R", "ToDo", doc.name, "on_update", doc.modified))

	# S4
	def test_condition_limits(self):
		deep = {"description": {"in": ["a"]}}
		bad = {
			"too long": json.dumps({"description": "a" * 5000}),
			"101 items": json.dumps({"description": {"in": ["a"] * 101}}),
			"too deep": json.dumps({"a": {"b": {"c": {"d": 1}}}}),
			"recursion": "[" * 100000,
		}
		for label, text in bad.items():
			with self.subTest(label), self.assertRaises(frappe.ValidationError):
				self.routine(
					enabled=False,
					trigger_type="document_event",
					event_doctype="ToDo",
					event="on_update",
					event_condition=text,
				)
		self.doc_routine(json.dumps(deep))

	def test_at_most_twenty_enabled_event_routines_per_owner(self):
		for _i in range(triggers.MAX_ENABLED_EVENT_ROUTINES):
			self.doc_routine()
		with self.assertRaises(frappe.ValidationError):
			self.doc_routine()
		other = self.routine(
			owner=OWNER, enabled=False, trigger_type="document_event", event_doctype="ToDo", event="on_update"
		)
		with self.assertRaises(frappe.ValidationError):
			routine_store.set_enabled(other, True, owner=OWNER)

	def test_the_cached_map_carries_no_condition_text(self):
		name = self.doc_routine('{"status": "Open"}')
		triggers.clear_cache()
		cached = triggers._routine_map()
		self.assertNotIn("Open", repr(cached))
		self.assertNotIn("status", repr(cached))
		self.assertIn((name, OWNER, "on_update"), [tuple(r) for r in cached["ToDo"]])
		self.todo()
		self.start.assert_called()

	# S5
	def test_a_broken_condition_logs_once_an_hour_and_tells_the_owner_once(self):
		tag = "brk" + frappe.generate_hash(length=6)
		name = self.doc_routine(title=tag)
		frappe.db.set_value(ROUTINE, name, "event_condition", '{"no_such_field": 1}')
		title = f"Routine condition not understood: {name}"
		for _i in range(3):
			self.todo()
		self.assertEqual(routine_name_log(title), 1)
		self.assertEqual(bell(OWNER, f"Your routine {tag} did not start%"), 1)
		self.assertEqual(bell(OTHER, f"Your routine {tag} did not start%"), 0)

	def test_a_refused_start_is_recorded_for_the_owner_only(self):
		tag = "ref" + frappe.generate_hash(length=6)
		self.doc_routine(title=tag)
		self.start.side_effect = frappe.ValidationError("Your plan has no runs left")
		self.todo()
		self.todo()
		self.assertEqual(bell(OWNER, f"Your routine {tag} did not start%"), 1)
		self.assertEqual(bell(OTHER, f"Your routine {tag} did not start%"), 0)

	# N8
	def test_the_deny_list_is_longer_and_covers_child_and_single_doctypes(self):
		for doctype in (
			"Prepared Report",
			"Integration Request",
			"Webhook Request Log",
			"Energy Point Log",
			"View Log",
			"Deleted Document",
			"Submission Queue",
			"Email Flag Queue",
			"Unhandled Email",
			"RQ Job",
			"Error Snapshot",
			"Data Import Log",
			"Notification Settings",
			"Session Default",
			"Sales Invoice Item",
			"System Settings",
		):
			with self.subTest(doctype):
				self.assertTrue(triggers.event_doctype_denied(doctype))
		self.assertFalse(triggers.event_doctype_denied("ToDo"))

	# N9
	def test_operand_types_are_checked_per_field_type(self):
		for field, operand in (
			("description", ["a"]),
			("description", {"a": 1}),
			("description", True),
			("docstatus", [1]),
			("docstatus", True),
			("docstatus", "abc"),
			("date", "not a date"),
			("date", [1]),
		):
			with self.subTest(field=field, operand=operand), self.assertRaises(frappe.ValidationError):
				triggers.validate_condition("ToDo", json.dumps({field: operand}), OWNER)
		triggers.validate_condition(
			"ToDo", json.dumps({"docstatus": 1, "date": "2031-01-01", "description": "x"}), OWNER
		)

	def test_a_bad_operand_at_fire_time_does_not_fire(self):
		name = self.doc_routine()
		frappe.db.set_value(ROUTINE, name, "event_condition", '{"description": ["a"]}')
		self.todo()
		self.start.assert_not_called()


class TestRunnerEnabled(UserAgentCase):
	def test_runner_refuses_a_disabled_routine_for_a_trigger_but_not_run_now(self):
		frappe.db.delete(ROUTINE)
		agent = self.make_agent()
		name = routine_store.save_routine(
			{"agent": agent.name, "title": "off", "trigger_type": "manual"}, owner=OWNER
		)
		for trigger in ("schedule", "document_event"):
			with self.subTest(trigger), self.assertRaises(frappe.PermissionError) as ctx:
				runner.start(name, trigger=trigger, run_user=OWNER)
			self.assertIn("switched off", str(ctx.exception))
		for trigger in ("manual", "dry_run"):
			try:
				runner.start(name, trigger=trigger, run_user=OWNER)
			except Exception as exc:  # no steps, door or budget may refuse; never "switched off"
				self.assertNotIn("switched off", str(exc))


class TestAgentReview(_card.AgentCardCase):
	def setUp(self):
		super().setUp()
		_ensure_user(SM, ["Jarvis User", "System Manager"])
		frappe.db.delete(ROUTINE)
		frappe.db.delete(MEMORY)

	# N2
	def test_a_system_manager_cannot_read_a_private_agent(self):
		agent = self.make_agent()
		with _as(SM):
			self.assertFalse(frappe.has_permission(DOCTYPE, "read", agent.name))
			self.assertEqual(frappe.get_list(DOCTYPE, filters={"name": agent.name}), [])
		with _as(OWNER):
			self.assertTrue(frappe.has_permission(DOCTYPE, "read", agent.name))
			self.assertTrue(frappe.get_list(DOCTYPE, filters={"name": agent.name}))
		with _as("Administrator"):
			self.assertTrue(frappe.has_permission(DOCTYPE, "read", agent.name))

	def test_a_shared_person_may_read_but_not_write(self):
		"""The hook lets a shared person read. The Jarvis User role reads if_owner, so over
		REST the role still stops them; they read the card through the Agents API."""
		from jarvis.jarvis.doctype.jarvis_user_agent import jarvis_user_agent as controller

		agent = self.make_agent(enabled=1)
		self.share(agent, ("User", OTHER))
		doc = frappe._dict(name=agent.name, owner=OWNER)
		self.assertTrue(controller.has_permission(doc, "read", OTHER))
		self.assertFalse(controller.has_permission(doc, "write", OTHER))
		self.assertFalse(controller.has_permission(doc, "delete", OTHER))
		self.assertFalse(controller.has_permission(doc, "read", SM))
		self.assertIn(OTHER, controller.get_permission_query_conditions(OTHER))
		self.assertIn("Jarvis User Agent Access", controller.get_permission_query_conditions(OTHER))
		self.assertEqual(self.api(api_agents.get_agent, OTHER, agent.name)["name"], agent.name)
		with _as(SM):
			self.assertFalse(frappe.has_permission(DOCTYPE, "read", agent.name))

	# N4
	def test_list_agents_checks_the_person_once_not_once_per_agent(self):
		for n in range(3):
			agent = self.make_agent(agent_name=f"Shared {n}", enabled=1)
			self.share(agent, ("User", OTHER))
		with patch.object(access, "_in_access", side_effect=AssertionError("per-row check")):
			out = self.api(api_agents.list_agents, OTHER)
		self.assertEqual(len(out), 3)

	def test_list_agents_still_hides_everything_from_a_disabled_person(self):
		agent = self.make_agent(enabled=1)
		self.share(agent, ("User", OTHER))
		with patch.object(access, "person_ok", return_value=False):
			self.assertEqual(self.api(api_agents.list_agents, OTHER), [])

	# N7
	def test_search_share_targets_needs_two_characters_and_is_rate_limited(self):
		self.make_agent()
		with _as(OWNER):
			self.assertEqual(api_agents.search_share_targets("a")["data"], [])
			self.assertEqual(api_agents.search_share_targets("")["data"], [])
			with patch.object(api_agents, "_SEARCHES_PER_MINUTE", 2):
				frappe.cache.delete_value(api_agents._SEARCH_KEY.format(user=OWNER, minute=0))
				api_agents.search_share_targets("ua")
				api_agents.search_share_targets("ua")
				with self.assertRaises(frappe.TooManyRequestsError):
					api_agents.search_share_targets("ua")

	def test_list_models_needs_an_agent_or_the_right_to_make_one(self):
		with _as(OTHER):
			self.assertTrue(api_agents.list_models()["ok"])  # may still create one
		for _i in range(user_agents.MAX_PER_OWNER):
			self.make_agent(owner=OTHER)
		with _as(OTHER):
			self.assertTrue(api_agents.list_models()["ok"])  # owns agents
		with _as(SM), patch.object(frappe, "has_permission", return_value=False):
			with self.assertRaises(frappe.PermissionError):
				api_agents.list_models()

	# N10
	def test_list_routines_answers_the_same_for_missing_and_unshared(self):
		agent = self.make_agent(enabled=1)
		messages = []
		for name in (agent.name, "no-such-agent"):
			with _as(OTHER):
				try:
					api_routines.list_routines(name)
				except frappe.DoesNotExistError as exc:
					messages.append(str(exc))
		self.assertEqual(len(messages), 2)
		self.assertEqual(messages[0], messages[1])

	def share(self, agent, *principals):
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, agent.name)
			doc.visibility = "Shared"
			doc.set("access", [{"principal_type": t, "principal": p} for t, p in principals])
			doc.save()

	def unshare(self, agent):
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, agent.name)
			doc.visibility = "Private"
			doc.set("access", [])
			doc.save()

	def routine_of(self, owner, agent, enabled=False):
		name = routine_store.save_routine(
			{"agent": agent.name, "title": "mine", "trigger_type": "manual", "steps": [dict(ONE_STEP)]},
			owner=owner,
		)
		if enabled:
			routine_store.set_enabled(name, True, owner=owner)
		return name

	# S6b
	def test_deleting_an_agent_removes_routines_of_people_who_lost_access(self):
		agent = self.make_agent(enabled=1)
		self.share(agent, ("User", OTHER))
		theirs = self.routine_of(OTHER, agent)
		with _as(OWNER), self.assertRaises(frappe.ValidationError):  # still has access: blocks
			api_agents.delete_agent(agent.name)
		self.unshare(agent)
		self.assertTrue(frappe.db.exists(ROUTINE, theirs))  # unsharing removes nothing
		with _as(OWNER):
			api_agents.delete_agent(agent.name)
		self.assertFalse(frappe.db.exists(ROUTINE, theirs))
		self.assertFalse(frappe.db.exists(DOCTYPE, agent.name))

	def test_a_disabled_person_does_not_block_the_delete(self):
		agent = self.make_agent(enabled=1)
		self.share(agent, ("User", OTHER))
		theirs = self.routine_of(OTHER, agent)
		frappe.db.set_value("User", OTHER, "enabled", 0)
		self.addCleanup(frappe.db.set_value, "User", OTHER, "enabled", 1)
		with _as(OWNER):
			api_agents.delete_agent(agent.name)
		self.assertFalse(frappe.db.exists(ROUTINE, theirs))

	def test_a_run_in_progress_still_blocks_the_delete(self):
		agent = self.make_agent(enabled=1)
		self.share(agent, ("User", OTHER))
		self.routine_of(OTHER, agent)
		self.unshare(agent)
		with patch.object(routine_store, "run_in_progress", return_value=True):
			with _as(OWNER), self.assertRaises(frappe.ValidationError):
				api_agents.delete_agent(agent.name)
		self.assertTrue(frappe.db.exists(DOCTYPE, agent.name))

	def test_unsharing_switches_the_persons_routines_off_and_tells_them_once(self):
		agent = self.make_agent(enabled=1)
		self.share(agent, ("User", OTHER))
		theirs = self.routine_of(OTHER, agent, enabled=True)
		self.assertEqual(frappe.db.get_value(ROUTINE, theirs, "enabled"), 1)
		before = bell(OTHER, "%switched off%")
		self.unshare(agent)
		self.assertEqual(frappe.db.get_value(ROUTINE, theirs, "enabled"), 0)
		self.assertEqual(bell(OTHER, "%switched off%") - before, 1)
		with _as(OWNER):  # a later save tells nobody again
			frappe.get_doc(DOCTYPE, agent.name).save()
		self.assertEqual(bell(OTHER, "%switched off%") - before, 1)

	def test_people_who_still_have_access_keep_their_routines_on(self):
		agent = self.make_agent(enabled=1)
		self.share(agent, ("User", OTHER))
		theirs = self.routine_of(OTHER, agent, enabled=True)
		with _as(OWNER):
			frappe.get_doc(DOCTYPE, agent.name).save()
		self.assertEqual(frappe.db.get_value(ROUTINE, theirs, "enabled"), 1)

	# N5
	def test_deleting_a_user_removes_their_framework_rows(self):
		user = "af-review-gone@example.com"
		_ensure_user(user, ["Jarvis User"])
		agent = self.make_agent(enabled=1, memory_enabled=1)
		self.share(agent, ("User", user))
		with _as(user):
			memory.write(agent.name, user, "likes tea", None)
		routine = self.routine_of(user, agent)
		frappe.get_doc(
			{
				"doctype": "Jarvis Channel Link Code",
				"code_hash": "a" * 64,
				"user": user,
				"agent": agent.name,
				"expires_at": frappe.utils.add_to_date(now_datetime(), hours=1),
			}
		).insert(ignore_permissions=True)
		# the User delete hook, then Frappe's own link check (which raised LinkExistsError before)
		from frappe.model.delete_doc import check_if_doc_is_linked

		lifecycle.on_user_trash(frappe.get_doc("User", user))
		# A fresh site makes a Contact for the user; Frappe's own user trash removes it, and this
		# test is about the Jarvis rows.
		for contact in frappe.get_all("Contact", {"user": user}, pluck="name"):
			frappe.delete_doc("Contact", contact, force=True, ignore_permissions=True)  # with its child rows
		check_if_doc_is_linked(frappe.get_doc("User", user))
		self.assertFalse(frappe.db.exists(MEMORY, {"user": user}))
		self.assertFalse(frappe.db.exists(ROUTINE, routine))
		self.assertFalse(frappe.db.exists("Jarvis Channel Link Code", {"user": user}))

	def test_a_desk_write_cannot_exceed_the_memory_cap(self):
		agent = self.make_agent(enabled=1, memory_enabled=1)
		doc = frappe.get_doc(
			{"doctype": MEMORY, "agent": agent.name, "user": OWNER, "content": "x" * (memory.MAX_BYTES + 1)}
		)
		with self.assertRaises(frappe.ValidationError):
			doc.insert(ignore_permissions=True)

	# N6
	def test_set_my_memory_retries_a_deadlock_once(self):
		agent = self.make_agent(enabled=1, memory_enabled=1)
		real = memory.write
		calls = []

		def flaky(*args, **kwargs):
			calls.append(1)
			if len(calls) == 1:
				raise frappe.QueryDeadlockError()
			return real(*args, **kwargs)

		with _as(OWNER), patch.object(memory, "write", side_effect=flaky):
			out = api_memory.set_my_memory(agent.name, "hello")
		self.assertEqual(out["data"]["content"], "hello")
		self.assertEqual(len(calls), 2)
		with _as(OWNER), patch.object(memory, "write", side_effect=frappe.QueryDeadlockError()):
			with self.assertRaises(frappe.ValidationError):
				api_memory.set_my_memory(agent.name, "again")

	# S6a
	def push_ok(self, calls, refuse=None):
		def push(user_agents):
			calls.append(user_agents)
			if refuse and any(key in e for e in user_agents for key in refuse[0]):
				raise AdminContractError("no", code=refuse[1])
			return {"user_agents": [e["id"] for e in user_agents]}

		return push

	def run_sync(self, push):
		with (
			patch("jarvis.admin_client.post_push_user_agents", side_effect=push),
			patch.object(frappe.db, "commit"),
		):
			user_agent_sync.run_sync()

	def state(self, agent):
		return frappe.db.get_value(
			DOCTYPE, agent.name, ["sync_status", "sync_error", "sync_error_message"], as_dict=True
		)

	def test_one_agent_with_a_model_cannot_block_the_others(self):
		fine = self.make_agent(agent_name="Fine", enabled=1, synced=False)
		modelled = self.make_agent(
			agent_name="Modelled", enabled=1, synced=False, model_ref="openai-codex/gpt-5.1"
		)
		calls = []
		self.run_sync(self.push_ok(calls, (("model", "skills"), "user_agents_unsupported_fleet")))
		self.assertEqual(len(calls), 2)
		self.assertTrue(any("model" in e for e in calls[0]))
		self.assertEqual({e["id"] for e in calls[1]}, {fine.agent_id, modelled.agent_id})
		self.assertFalse(any("model" in e for e in calls[1]))
		self.assertEqual(self.state(fine).sync_status, "Synced")
		state = self.state(modelled)
		self.assertEqual((state.sync_status, state.sync_error), ("Failed", "user_agents_unsupported_fleet"))
		self.assertTrue(state.sync_error_message.endswith("."))

	def test_a_host_without_telegram_fails_only_the_telegram_agent(self):
		fine = self.make_agent(agent_name="Fine", enabled=1, synced=False)
		bot = self.make_agent(agent_name="Bot", enabled=1, synced=False)
		real = user_agent_sync._framework_keys

		def keys(row, drop_model=False):
			out = real(row, drop_model)
			if row.agent_id == bot.agent_id:
				out["telegram"] = {"token": "t", "account": bot.agent_id}
			return out

		calls = []
		with patch.object(user_agent_sync, "_framework_keys", side_effect=keys):
			self.run_sync(self.push_ok(calls, (("telegram",), "user_agent_telegram_unsupported")))
		self.assertEqual(self.state(fine).sync_status, "Synced")
		self.assertEqual(self.state(bot).sync_error, "user_agent_telegram_unsupported")
		self.assertFalse(any("telegram" in e for e in calls[-1]))

	def test_a_model_the_pool_no_longer_offers_is_dropped_with_a_message(self):
		agent = self.make_agent(enabled=1, synced=False, model_ref="openai-codex/gpt-5.1")
		self.pool.return_value = [{"provider": "anthropic", "model": "claude-sonnet-5"}]
		calls = []
		self.run_sync(self.push_ok(calls))
		self.assertEqual(len(calls), 1)
		self.assertFalse(any("model" in e for e in calls[0]))
		state = self.state(agent)
		self.assertEqual((state.sync_status, state.sync_error), ("Synced", "model_not_offered"))
		self.assertTrue(state.sync_error_message.endswith("."))

	def test_an_unreadable_pool_drops_nothing(self):
		self.make_agent(enabled=1, synced=False, model_ref="openai-codex/gpt-5.1")
		with patch("jarvis.agents.card.models_offered", return_value=[]):
			payload = user_agent_sync.build_payload()
		self.assertEqual(payload[0]["model"], "openai-codex/gpt-5.1")

	# N1
	def test_a_confirmed_connector_card_is_checked_against_the_agent(self):
		conn = self.connector(actions=("list_repos", "create_issue"))
		agent = self.make_agent(enabled=1, connector_actions=[{"connector": conn, "action": "list_repos"}])
		with _as(OWNER):
			conv = user_agents.open_conversation(frappe.db.get_value(DOCTYPE, agent.name, "*", as_dict=True))
		from jarvis import api

		execute = self._start(patch.object(broker, "_execute", return_value={"content": []}))
		frappe.db.set_value("Jarvis Connector", conn, {"last_test_status": "Passed", "tools_cache": "[]"})
		args = {"connector": "afgithub", "action": "create_issue", "args": {}}
		with _as(OWNER):
			out = api.dispatch_confirmed("call_connector", args, conversation=conv)
		self.assertEqual(out["data"]["error"]["code"], "action_not_on_agent")
		execute.assert_not_called()
		# the person lost the agent
		ok_args = {"connector": "afgithub", "action": "list_repos", "args": {}}
		frappe.db.set_value(DOCTYPE, agent.name, "enabled", 0)
		with _as(OWNER):
			out = api.dispatch_confirmed("call_connector", ok_args, conversation=conv)
		self.assertEqual(out["data"]["error"]["code"], "agent_not_usable")
		# an ordinary chat is unchanged
		with _as(OWNER):
			self.assertIsNone(api._agent_connector_refusal(ok_args, None))
