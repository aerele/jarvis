"""One card for many records (``pending_actions._rows``): a ``create_doc(docs=[...])`` card is
created row by row, each row on its own call and in its own transaction, with the state of every
row kept on the card's row. The card ends once, with one receipt and one continuation."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis import api
from jarvis.chat import actions_api
from jarvis.chat import pending_actions as pa
from jarvis.chat.pending_actions import _rows, _rows_preview, _rows_run
from jarvis.tests._pending_action_helpers import (
	OTHER,
	OWNER,
	PA,
	PendingActionTestMixin,
	as_user,
	ensure_user,
)
from jarvis.tools._bulk import MAX_CARD_RECORDS

_SEEN: list = []
_CONTINUATION = "jarvis.tests.test_one_card_rows._continuation"
_LATER_USER = "pa-later@example.com"
_RETRY_USER = "pa-retry@example.com"


def _drop_user(email: str) -> None:
	frappe.db.delete("Contact", {"user": email})
	frappe.db.delete("User", {"name": email})
	frappe.db.commit()


def _continuation(conversation, items):
	won = pa.claim_settled([i["name"] for i in items])
	_SEEN.append((conversation, [i for i in items if i["name"] in won]))


def _docs(n: int, doctype: str = "ToDo", prefix: str = "pa-test-row") -> list[dict]:
	return [{"doctype": doctype, "values": {"description": f"{prefix}-{i}"}} for i in range(n)]


def _card(docs: list[dict]) -> dict:
	return {
		"kind": "batch_create",
		"count": len(docs),
		"rows": [],
		"records": [
			{"doctype": d["doctype"], "title": d["values"].get("description", ""), "rows": []} for d in docs
		],
		"rowwise": True,
	}


class _Base(PendingActionTestMixin, FrappeTestCase):
	def setUp(self):
		super().setUp()
		_SEEN.clear()
		self.conv = self.make_conv()
		patcher = patch.dict("jarvis.chat.pending_actions._settle.CONTINUATIONS", {"chat": _CONTINUATION})
		patcher.start()
		self.addCleanup(patcher.stop)

	def card(self, docs, **kw):
		return self.park(
			self.conv,
			tool="create_doc",
			args={"docs": docs},
			card=_card(docs),
			preview={"would": {"created": []}},
			summary="Create docs",
			**kw,
		)

	def rows(self, token, rows=None, user=OWNER, **kw):
		with as_user(user):
			return _rows.create_rows(token, rows, **kw)

	def made(self, prefix="pa-test-row"):
		return frappe.get_all("ToDo", filters={"description": ["like", f"{prefix}-%"]}, pluck="description")

	def state(self, token) -> dict:
		return json.loads(self.row(token)["row_state"] or "{}")


class TestCreateRows(_Base):
	def test_one_row_is_made_and_the_card_waits(self):
		token = self.card(_docs(3))
		out = self.rows(token, [1])
		self.assertTrue(out["ok"])
		self.assertEqual(self.made(), ["pa-test-row-1"])
		self.assertEqual(
			out["data"]["counts"], {"total": 3, "created": 1, "failed": 0, "removed": 0, "waiting": 2}
		)
		self.assertEqual(self.row(token)["status"], "Pending")
		self.assertEqual(_SEEN, [])  # no continuation while rows wait

	def test_all_rows_end_the_card_with_one_continuation(self):
		token = self.card(_docs(3))
		self.rows(token, [0])
		self.rows(token, [1])
		out = self.rows(token, [2])
		self.assertEqual(out["pa_status"], "Executed")
		self.assertEqual(len(self.made()), 3)
		self.assertEqual(len(_SEEN), 1)  # ONE continuation for the whole card
		item = _SEEN[0][1][0]
		made = item["result"]["data"]["created"]
		self.assertEqual([m["doctype"] for m in made], ["ToDo"] * 3)
		self.assertEqual(item["result"]["data"]["requested"], 3)
		self.assertEqual(item["outcome"], "confirmed")

	def test_the_receipt_the_agent_reads_names_created_and_failed(self):
		text = actions_api._one_card_receipt_text(
			{
				"created": [{"doctype": "Task", "name": "TASK-1"}, {"doctype": "Task", "name": "TASK-2"}],
				"requested": 3,
				"failed": [{"index": 2, "title": "Late task", "error": "Project is closed."}],
				"not_created": 0,
			}
		)
		self.assertIn("created 2 of 3 Task (TASK-1, TASK-2)", text)
		self.assertIn("FAILED 1: Late task: Project is closed.", text)

	def test_a_double_click_makes_the_record_once(self):
		token = self.card(_docs(2))
		self.rows(token, [0])
		again = self.rows(token, [0])
		self.assertEqual(self.made(), ["pa-test-row-0"])
		self.assertEqual(again["data"]["counts"]["created"], 1)

	def test_state_is_on_the_row_so_a_reload_reads_it(self):
		token = self.card(_docs(2))
		self.rows(token, [0])
		stored = self.state(token)["rows"]
		self.assertEqual(stored["0"]["s"], "created")
		self.assertTrue(frappe.db.exists("ToDo", stored["0"]["name"]))
		with as_user(OWNER):
			view = _rows.rows_view(token)
		self.assertEqual(view["data"]["rows"]["0"]["name"], stored["0"]["name"])
		self.assertEqual(view["data"]["counts"]["waiting"], 1)

	def test_a_failed_row_does_not_stop_the_others_and_can_be_retried(self):
		self.addCleanup(_drop_user, _LATER_USER)
		if frappe.db.exists("User", _LATER_USER):
			frappe.delete_doc("User", _LATER_USER, force=True)
			frappe.db.commit()
		docs = _docs(3)
		docs[1]["values"]["allocated_to"] = _LATER_USER  # a link that does not exist yet
		token = self.card(docs)
		out = self.rows(token, None)
		self.assertEqual(
			out["data"]["counts"], {"total": 3, "created": 2, "failed": 1, "removed": 0, "waiting": 0}
		)
		self.assertEqual(out["data"]["rows"]["1"]["s"], "failed")
		self.assertTrue(out["data"]["rows"]["1"]["error"])
		self.assertEqual(self.row(token)["status"], "Pending")  # it waits for a retry or "Leave them"
		ensure_user(_LATER_USER)
		retry = self.rows(token, [1])
		self.assertEqual(retry["pa_status"], "Executed")
		self.assertEqual(len(self.made()), 3)
		self.assertEqual(len(_SEEN), 1)

	def test_leave_them_ends_the_card_with_what_was_made(self):
		docs = _docs(3)
		docs[0]["values"]["allocated_to"] = "pa-nobody@example.com"
		token = self.card(docs)
		self.rows(token, None)
		with as_user(OWNER):
			out = _rows.finish_rows(token)
		self.assertEqual(out["pa_status"], "Executed")
		data = out["data"]
		self.assertEqual((len(data["created"]), data["requested"], len(data["failed"])), (2, 3, 1))
		self.assertEqual(len(_SEEN), 1)

	def test_a_left_out_row_is_never_made_and_can_come_back(self):
		token = self.card(_docs(3))
		with as_user(OWNER):
			_rows.mark_rows(token, [2], "removed")
			back = _rows.mark_rows(token, [2], "waiting")
			_rows.mark_rows(token, [2], "removed")
		self.assertEqual(back["data"]["counts"]["removed"], 0)
		out = self.rows(token, None)
		self.assertEqual(out["pa_status"], "Executed")  # nothing left waiting: the card ends
		self.assertEqual(sorted(self.made()), ["pa-test-row-0", "pa-test-row-1"])
		self.assertEqual(out["data"]["requested"], 2)
		# The agent is told, or it proposes the removed record again on a new card.
		text = actions_api._one_card_receipt_text(_SEEN[0][1][0]["result"]["data"])
		self.assertRegex(text, r"removed 1 from the card on purpose: \S")
		self.assertIn("Do not propose these again", text)

	def test_each_row_is_checked_for_permission_on_its_own(self):
		docs = _docs(2) + [{"doctype": "Role", "values": {"role_name": "pa-test-no-role"}}]
		token = self.card(docs)
		out = self.rows(token, None)
		self.assertEqual(out["data"]["rows"]["2"]["s"], "failed")
		self.assertFalse(frappe.db.exists("Role", "pa-test-no-role"))
		self.assertEqual(out["data"]["counts"]["created"], 2)

	def test_only_the_owner_can_act_on_the_card(self):
		token = self.card(_docs(2))
		out = self.rows(token, [0], user=OTHER)
		self.assertFalse(out["ok"])
		self.assertEqual(self.made(), [])

	def test_a_garbled_row_list_makes_nothing(self):
		token = self.card(_docs(2))
		for bad in ("{}", "3", "not json", "[]"):
			with self.subTest(rows=bad), as_user(OWNER):
				actions_api.confirm_rows(token, bad)
				self.assertEqual(self.made(), [])

	def test_a_row_outside_the_card_is_refused(self):
		token = self.card(_docs(2))
		self.assertFalse(self.rows(token, [5])["ok"])
		self.assertFalse(self.rows(token, [-1])["ok"])
		self.assertEqual(self.made(), [])


class TestWholeCardRoutes(_Base):
	"""Every other way to confirm or retire the card must respect the rows already made."""

	def test_a_whole_card_confirm_only_makes_the_rows_still_waiting(self):
		token = self.card(_docs(3))
		self.rows(token, [0, 1])
		with as_user(OWNER):
			out = pa.execute(token, kind="chat")
		self.assertEqual(out["pa_status"], "Executed")
		self.assertEqual(sorted(self.made()), [f"pa-test-row-{i}" for i in range(3)])  # none twice
		self.assertEqual(len(_SEEN), 1)

	def test_a_newer_proposal_or_stop_ends_a_part_made_card_as_made(self):
		token = self.card(_docs(3))
		self.rows(token, [0])
		pa.cancel_for_conversation(self.conv)
		row = self.row(token)
		self.assertEqual(row["status"], "Executed")
		item = _SEEN[0][1][0]
		self.assertEqual(item["outcome"], "confirmed")
		self.assertEqual(len(item["result"]["data"]["created"]), 1)
		self.assertEqual(item["result"]["data"]["requested"], 3)

	def test_a_card_with_nothing_made_is_cancelled_as_before(self):
		token = self.card(_docs(2))
		pa.cancel_for_conversation(self.conv)
		self.assertEqual(self.row(token)["status"], "Cancelled")

	def test_a_card_parked_before_the_flag_keeps_the_all_or_nothing_confirm(self):
		docs = _docs(2)
		old = {**_card(docs)}
		del old["rowwise"]
		token = self.park(self.conv, tool="create_doc", args={"docs": docs}, card=old, preview={"would": {}})
		self.assertFalse(_rows.is_rowwise(self.row(token)))
		out = self.rows(token, [0])
		self.assertFalse(out["ok"])


class TestRunGuards(_Base):
	"""Approve & run, and the checks that must hold for every row, not only the first."""

	def arm(self):
		return pa.ArmHook(refuse=lambda row: None, apply=MagicMock())

	def test_approve_and_run_opens_the_run_only_for_a_card_that_made_every_row(self):
		clean = self.card(_docs(2))
		arm = self.arm()
		self.rows(clean, None, finish="always", arm=arm)
		arm.apply.assert_called_once()
		bad = _docs(2, prefix="pa-test-bad")
		bad[1]["values"]["allocated_to"] = "pa-nobody@example.com"
		failing = self.card(bad)  # the first card ended, so it is superseded by this one's park
		arm2 = self.arm()
		with patch("jarvis.chat.turn_message_binding.end_skill_autorun_if_open") as end:
			self.rows(failing, None, finish="always", arm=arm2)
		arm2.apply.assert_not_called()
		end.assert_called_with(self.conv, "card_failed")

	def test_a_failed_row_ends_an_approved_run(self):
		docs = _docs(2)
		docs[0]["values"]["allocated_to"] = "pa-nobody@example.com"
		token = self.card(docs)
		with patch("jarvis.chat.turn_message_binding.end_skill_autorun_if_open") as end:
			self.rows(token, None)
		end.assert_called_with(self.conv, "card_failed")

	def test_a_refusal_between_two_rows_stops_the_rest(self):
		token = self.card(_docs(3))
		refusal = {"ok": False, "error": {"type": "InvalidConfirmation", "message": "no"}, "reason_code": "x"}
		# the first check is the call's own; the second is before row 1
		with patch.object(_rows, "_preflight", side_effect=[None, refusal]):
			out = self.rows(token, None)
		self.assertFalse(out["ok"])
		self.assertEqual(self.made(), ["pa-test-row-0"])
		self.assertEqual(out["counts"]["waiting"], 2)
		self.assertEqual(self.row(token)["status"], "Pending")

	def test_agents_paused_between_two_rows_stops_the_rest(self):
		token = self.card(_docs(3))
		with (
			patch.object(_rows, "_write_agent", return_value="agent"),
			patch.object(_rows, "_agents_paused", side_effect=[False, True]),
		):
			out = self.rows(token, None)
		self.assertFalse(out["ok"])
		self.assertEqual(self.made(), ["pa-test-row-0"])

	def test_a_close_between_two_rows_ends_the_card_with_what_was_made(self):
		token = self.card(_docs(3))
		with patch("jarvis.chat.agent_closure.confirmation_is_current", side_effect=[True, False]):
			out = self.rows(token, None)
		self.assertFalse(out["ok"])
		self.assertEqual(self.made(), ["pa-test-row-0"])
		self.assertEqual(self.row(token)["status"], "Executed")  # reports the one it made
		self.assertEqual(out["pa_status"], "Executed", "the reply says what the card is now")
		self.assertEqual(out["rows"]["0"]["s"], "created")


class TestCap(FrappeTestCase):
	def test_more_than_the_max_bounces_with_the_card_words(self):
		self.assertEqual(MAX_CARD_RECORDS, 100)
		r = api._run_tool("create_doc", {"docs": _docs(MAX_CARD_RECORDS + 1)})
		self.assertFalse(r["ok"])
		self.assertEqual(
			r["error"]["message"],
			"too many records in one card (101); the max is 100. Put the first 100 in one card, "
			"and the rest in a next card once it is answered.",
		)

	def test_more_than_twenty_is_no_longer_refused(self):
		with patch("jarvis.chat.pending_confirm.mint", return_value="tok") as mint:
			r = api._run_tool("create_doc", {"docs": _docs(25)})
		self.assertNotIn("too many", json.dumps(r))
		self.assertTrue(mint.called)  # the card parked: 25 records, one card

	def test_other_bulk_tools_keep_the_max_of_twenty(self):
		r = api._run_tool("submit_doc", {"doctype": "ToDo", "names": [f"TD-{i:04d}" for i in range(21)]})
		self.assertIn("the max is 20", r["error"]["message"])

	def test_the_card_of_a_batch_carries_every_record(self):
		from jarvis.chat import confirm_card

		docs = _docs(25)
		card = confirm_card.build_card(
			"create_doc",
			{"docs": docs},
			{"would": {"created": [{"doctype": "ToDo", "name": f"x{i}"} for i in range(25)]}},
		)
		self.assertTrue(card["rowwise"])
		self.assertEqual(len(card["records"]), 25)
		self.assertEqual(card["records"][24]["title"], "pa-test-row-24")


class TestParkSample(_Base):
	"""A big card dry-runs its first 20 records at park; every record is still on the card."""

	def park_real(self, docs, user=OWNER):
		with as_user(user):
			return api._run_tool("create_doc", {"docs": docs}, conversation=self.conv)

	def parked_card(self) -> dict:
		raw = frappe.db.get_value(PA, {"conversation": self.conv, "status": "Pending"}, "card")
		return json.loads(raw)

	def test_a_full_card_parks_with_all_on_the_card_and_20_dry_run(self):
		docs = _docs(MAX_CARD_RECORDS)
		with patch.object(api, "_run_preview", wraps=api._run_preview) as run:
			out = self.park_real(docs)
		self.assertTrue(out["ok"], out)
		self.assertEqual(out["data"]["status"], "pending_confirmation")
		tried = [len(c.args[1].get("docs") or []) for c in run.call_args_list]
		self.assertEqual(tried, [20])  # one sandbox run of 20 docs (every doctype is in it)
		card = self.parked_card()
		self.assertEqual(card["count"], MAX_CARD_RECORDS)
		self.assertEqual(len(card["records"]), MAX_CARD_RECORDS)
		self.assertEqual(card["checked"], 20)
		self.assertEqual(card["background_over"], 20)
		self.assertTrue(card["rowwise"])
		# Pairing by position: the checked records carry their dry-run name, the others none.
		self.assertEqual(card["records"][19]["title"], "pa-test-row-19")
		self.assertTrue(card["records"][19]["name"])
		self.assertEqual(card["records"][50]["title"], "pa-test-row-50")
		self.assertIsNone(card["records"][50]["name"])
		self.assertEqual(self.made(), [])  # the dry run rolled back
		note = out["data"]["preview"]["note"]
		self.assertIn("first 20 of 100", note)
		self.assertIn("NOT trial-run", note)

	def test_a_batch_of_20_or_fewer_has_no_checked_stamp(self):
		card = None
		out = self.park_real(_docs(20))
		self.assertTrue(out["ok"], out)
		card = self.parked_card()
		self.assertNotIn("checked", card)
		self.assertEqual(card["count"], 20)

	def test_a_bad_argument_after_the_sample_still_bounces_before_the_card(self):
		for label, bad, words in (
			("empty values", {"doctype": "ToDo", "values": {}}, "non-empty"),
			(
				"protected field",
				{"doctype": "ToDo", "values": {"description": "x", "owner": "a@b.c"}},
				"protected",
			),
			(
				"no permission",
				{"doctype": "Role", "values": {"role_name": "pa-test-no-role"}},
				"no create permission",
			),
		):
			with self.subTest(label):
				docs = _docs(60)
				docs[45] = bad
				out = self.park_real(docs)
				self.assertFalse(out["ok"])
				self.assertIn(words, out["error"]["message"])
				self.assertIsNone(frappe.db.get_value(PA, {"conversation": self.conv}, "name"))

	def test_a_structure_change_after_the_sample_is_refused_before_the_card(self):
		docs = _docs(40)
		docs[30] = {"doctype": "Custom Field", "values": {"dt": "ToDo", "fieldname": "pa_x", "label": "x"}}
		out = self.park_real(docs, user="Administrator")
		self.assertFalse(out["ok"], out)
		self.assertIn("database structure", out["error"]["message"])
		self.assertIsNone(frappe.db.get_value(PA, {"conversation": self.conv}, "name"))

	def test_a_sensitive_record_after_the_sample_makes_the_card_a_sensitive_one(self):
		from jarvis.tests._pending_action_helpers import SM_USER

		conv = self.make_conv(SM_USER)
		docs = _docs(30)
		docs[27] = {"doctype": "Role", "values": {"role_name": "pa-test-sensitive-role"}}
		with as_user(SM_USER):
			out = api._run_tool("create_doc", {"docs": docs}, conversation=conv)
		self.assertTrue(out["ok"], out)
		card = json.loads(frappe.db.get_value(PA, {"conversation": conv, "status": "Pending"}, "card"))
		self.assertEqual(card["risk"], "sensitive")
		self.assertEqual(card["checked"], 20)

	def test_the_row_create_refuses_a_structure_record_on_its_own(self):
		# A card that somehow holds one (an old card, a forged one): its row still fails.
		docs = _docs(24)
		docs.append({"doctype": "DocType", "values": {"name": "PA Test Structure", "module": "Core"}})
		token = self.card(docs)
		out = self.rows(token, [24])
		entry = out["data"]["rows"]["24"]
		self.assertEqual(entry["s"], "failed")
		self.assertIn("structure", entry["error"])
		self.assertFalse(frappe.db.exists("DocType", "PA Test Structure"))

	def test_probe_tries_one_doc_of_each_doctype_the_sample_missed(self):
		from jarvis.chat import park_sample
		from jarvis.exceptions import InvalidArgumentError, WriteRefusedError

		docs = _docs(30) + [
			{"doctype": "Note", "values": {"title": "a"}},
			{"doctype": "Note", "values": {"title": "b"}},
			{"doctype": "Comment", "values": {"content": "c"}},
		]
		self.assertEqual(park_sample.probe_indexes(docs, 20), [30 + 0, 32])
		seen = []

		def fake(tool, args):
			seen.append(args["doctype"])
			if args["doctype"] == "Note":
				raise InvalidArgumentError("a link the sample never created")  # left to its row
			raise WriteRefusedError("refused while saving")

		with self.assertRaises(WriteRefusedError):
			park_sample.probe(docs, 20, fake)
		self.assertEqual(seen, ["Note", "Comment"])

	def test_a_card_that_confirms_all_or_nothing_keeps_the_full_dry_run(self):
		docs = _docs(40)
		with patch("jarvis.chat.pending_actions._rows.ready", return_value=False):
			with patch.object(api, "_run_preview", wraps=api._run_preview) as run:
				out = self.park_real(docs)
		self.assertTrue(out["ok"], out)
		self.assertEqual([len(c.args[1].get("docs") or []) for c in run.call_args_list], [40])
		self.assertNotIn("checked", self.parked_card())


class TestUncardedCap(_Base):
	"""Nothing shows a card on these paths, and the batch is one transaction: 20 at most."""

	def test_the_uncarded_dispatch_refuses_21_and_names_the_split(self):
		with as_user(OWNER):
			out = api.dispatch_confirmed("create_doc", {"docs": _docs(21)}, uncarded=True)
		self.assertFalse(out["ok"])
		self.assertIn("the max is 20", out["error"]["message"])
		self.assertIn("Split into batches of 20", out["error"]["message"])
		self.assertEqual(self.made(), [])

	def test_the_uncarded_dispatch_still_makes_20(self):
		with as_user(OWNER):
			out = api.dispatch_confirmed("create_doc", {"docs": _docs(20)}, uncarded=True)
		self.assertTrue(out["ok"], out)
		self.assertEqual(len(self.made()), 20)

	def test_a_confirmed_card_batch_keeps_200(self):
		with as_user(OWNER):
			out = api.dispatch_confirmed("create_doc", {"docs": _docs(25)}, allow_risky=True)
		self.assertTrue(out["ok"], out)
		self.assertEqual(len(self.made()), 25)

	def test_auto_mode_bounces_21_with_the_split_words_and_runs_20(self):
		field = api._auto_mode_fields()[0]
		frappe.db.set_value("Jarvis Conversation", self.conv, field, 1)
		with as_user(OWNER):
			big = api._run_tool("create_doc", {"docs": _docs(21)}, conversation=self.conv)
			ok = api._run_tool("create_doc", {"docs": _docs(20)}, conversation=self.conv)
		self.assertFalse(big["ok"])
		self.assertIn("the max is 20", big["error"]["message"])
		self.assertIn("there is nothing to confirm", big["error"]["message"])
		self.assertTrue(ok["ok"], ok)
		self.assertEqual(len(self.made()), 20)


class TestBackgroundRun(_Base):
	"""Create all as one background job: one job per card, as the approver, stoppable, resumable."""

	def start(self, token, rows=None, user=OWNER):
		with patch("frappe.enqueue") as enqueue, as_user(user):
			out = _rows_run.start_rows(token, rows)
		return out, enqueue

	def job(self, token, nonce, user="Administrator"):
		"""The queued job, run by a worker whose session user is NOT the approver."""
		with as_user(user):
			_rows_run.run_job(token, nonce)

	def nonce(self, token) -> str:
		return _rows.load(self.row(token))["run"]["nonce"]

	def test_start_queues_one_long_job_and_reports_the_run(self):
		token = self.card(_docs(25))
		out, enqueue = self.start(token)
		self.assertEqual(out["data"]["run"], {"state": "queued", "total": 25, "done": 0, "failed": 0})
		self.assertEqual(set(out["data"]), {"rows", "counts", "status", "run"})
		enqueue.assert_called_once()
		kw = enqueue.call_args.kwargs
		self.assertEqual((kw["queue"], kw["deduplicate"]), ("long", True))
		self.assertEqual(kw["job_id"], f"jarvis-rows-{token}")
		self.assertEqual(self.made(), [])  # nothing is made inside the click

	def test_a_second_click_while_a_run_is_live_starts_no_second_job(self):
		token = self.card(_docs(25))
		_out, first = self.start(token)
		nonce = self.nonce(token)
		again, second = self.start(token)
		second.assert_not_called()
		self.assertEqual(self.nonce(token), nonce)
		self.assertEqual(again["data"]["run"]["state"], "queued")

	def test_a_garbled_row_list_starts_nothing(self):
		token = self.card(_docs(25))
		for bad in ("{}", "3", "not json", "[]"):
			with self.subTest(rows=bad), patch("frappe.enqueue") as enqueue, as_user(OWNER):
				actions_api.start_rows(token, bad)
				enqueue.assert_not_called()
		self.assertIsNone(_rows.load(self.row(token))["run"])

	def test_the_job_makes_every_row_as_the_approver_and_sends_one_continuation(self):
		token = self.card(_docs(25))
		self.start(token)
		nonce = self.nonce(token)
		self.job(token, nonce)  # the worker's session user is Administrator
		self.assertEqual(len(self.made()), 25)
		self.assertEqual(
			set(frappe.get_all("ToDo", filters={"description": ["like", "pa-test-row-%"]}, pluck="owner")),
			{OWNER},
		)
		self.assertEqual(self.row(token)["status"], "Executed")
		self.assertEqual(len(_SEEN), 1)
		self.job(token, nonce)  # a repeated or late job is a no-op
		self.assertEqual(len(_SEEN), 1)
		with as_user(OWNER):
			self.assertIsNone(_rows.rows_view(token)["run"])  # an ended card answers as its end reply

	def test_a_row_the_approver_may_not_create_fails_even_when_the_worker_could(self):
		docs = _docs(25)
		docs[3] = {"doctype": "Role", "values": {"role_name": "pa-test-no-role"}}
		token = self.card(docs)
		self.start(token)
		self.job(token, self.nonce(token))  # Administrator may create a Role; the approver may not
		self.assertFalse(frappe.db.exists("Role", "pa-test-no-role"))
		state = self.state(token)["rows"]
		self.assertEqual(state["3"]["s"], "failed")
		self.assertEqual(len(self.made()), 24)
		self.assertEqual(self.row(token)["status"], "Pending")  # a failed row waits for a retry
		with as_user(OWNER):
			view = _rows.rows_view(token)["data"]
		self.assertIsNone(view["run"])
		self.assertEqual(view["counts"]["failed"], 1)

	def test_a_run_started_by_someone_else_makes_nothing(self):
		token = self.card(_docs(25))
		self.start(token)
		state = _rows.load(self.row(token))
		state["run"]["by"] = OTHER
		self.set_col(token, row_state=json.dumps(state))
		self.job(token, state["run"]["nonce"])
		self.assertEqual(self.made(), [])

	def test_stop_leaves_the_rest_waiting(self):
		token = self.card(_docs(25))
		self.start(token)
		calls = []
		real = _rows_run._create

		def create_and_stop(name, index, conversation):
			entry = real(name, index, conversation)
			calls.append(index)
			if len(calls) == 2:
				out = _rows_run.stop_rows(name)
				self.assertEqual(out["data"]["run"]["state"], "stopping")
			return entry

		with patch.object(_rows_run, "_create", side_effect=create_and_stop):
			self.job(token, self.nonce(token))
		self.assertEqual(len(self.made()), 2)
		self.assertEqual(self.row(token)["status"], "Pending")
		with as_user(OWNER):
			view = _rows.rows_view(token)["data"]
		self.assertEqual(view["counts"]["waiting"], 23)
		self.assertIsNone(view["run"])  # stopped: Create all can start again

	def test_a_dead_run_reads_as_not_running_and_resumes_without_duplicates(self):
		token = self.card(_docs(25))
		self.start(token)
		old = self.nonce(token)
		state = _rows.load(self.row(token))
		state["run"].update(state="running", done=3, hb=1.0)  # beaten once, long ago
		self.set_col(token, row_state=json.dumps({"rows": {}, "run": state["run"]}))
		with as_user(OWNER):
			self.assertIsNone(_rows.rows_view(token)["data"]["run"])
		_out, enqueue = self.start(token)
		enqueue.assert_called_once()
		new = self.nonce(token)
		self.assertNotEqual(new, old)
		self.job(token, old)  # the old job wakes up late: it is not the card's run
		self.assertEqual(self.made(), [])
		self.job(token, new)
		self.assertEqual(len(self.made()), 25)
		self.assertEqual(len(set(self.made())), 25)

	def test_a_row_made_by_a_click_during_the_run_is_not_made_twice(self):
		token = self.card(_docs(25))
		self.start(token)
		self.rows(token, [10])
		self.job(token, self.nonce(token))
		self.assertEqual(len(self.made()), 25)
		self.assertEqual(len(set(self.made())), 25)

	def test_the_poll_that_finds_the_card_ended_carries_the_end_of_card_reply(self):
		docs = _docs(25)
		token = self.card(docs)
		self.start(token)
		cont = {"queued": True, "queued_position": 1, "run_id": "r1", "message_id": "m1"}
		with patch("jarvis.chat.actions_api._take_continuation", return_value=cont):
			self.job(token, self.nonce(token))
		for _poll in range(2):  # a reload or a second tab asks again: same answer
			with as_user(OWNER):
				out = actions_api.rows_state(token)
			self.assertTrue(out["ok"])
			self.assertEqual((out["pa_status"], out["outcome"]), ("Executed", "confirmed"))
			self.assertEqual(len(out["data"]["created"]), 25)
			self.assertEqual(out["data"]["requested"], 25)
			self.assertEqual(out["counts"]["created"], 25)
			self.assertEqual(out["rows"]["24"]["s"], "created")
			self.assertIsNone(out["run"])
			self.assertEqual((out["queued"], out["run_id"], out["message_id"]), (True, "r1", "m1"))

	def test_rows_read_created_as_soon_as_the_job_makes_each_one(self):
		token = self.card(_docs(25))
		self.start(token)
		seen = []
		real = _rows_run._tick

		def tick_and_look(name, nonce, entry):
			real(name, nonce, entry)
			with as_user(OWNER):
				view = _rows.rows_view(token)["data"]
			seen.append((view["counts"]["created"], view["run"]["done"] if view["run"] else None))

		with patch.object(_rows_run, "_tick", side_effect=tick_and_look):
			self.job(token, self.nonce(token))
		self.assertEqual(seen[0], (1, 1))
		self.assertEqual(seen[9], (10, 10))

	def test_start_accepts_failed_rows_and_a_later_finish_is_harmless(self):
		docs = _docs(25)
		docs[2]["values"]["allocated_to"] = _RETRY_USER  # no such user yet
		self.addCleanup(_drop_user, _RETRY_USER)
		token = self.card(docs)
		self.start(token)
		self.job(token, self.nonce(token))
		self.assertEqual(self.state(token)["rows"]["2"]["s"], "failed")
		ensure_user(_RETRY_USER)
		out, enqueue = self.start(token)  # Retry: only the failed row is in the new run
		self.assertEqual(out["data"]["run"]["total"], 1)
		self.job(token, self.nonce(token))
		self.assertEqual(self.row(token)["status"], "Executed")
		self.assertEqual(len(_SEEN), 1)
		with as_user(OWNER):
			late = _rows.finish_rows(token)  # the page's fallback after a run
		self.assertFalse(late["ok"])
		self.assertEqual(late["pa_status"], "Executed")
		self.assertEqual(len(_SEEN), 1)  # still one continuation
		out2, enqueue2 = self.start(token)
		enqueue2.assert_not_called()
		self.assertEqual(out2["pa_status"], "Executed")

	def age_run(self, token, seconds, state=None):
		stored = _rows.load(self.row(token))
		stored["run"]["hb"] -= seconds
		if state:
			stored["run"]["state"] = state
		self.set_col(token, row_state=json.dumps({"rows": stored["rows"], "run": stored["run"]}))

	def test_stop_reaches_a_run_that_reads_as_not_running(self):
		token = self.card(_docs(25))
		self.start(token)
		nonce = self.nonce(token)
		self.age_run(token, _rows.QUEUED_MAX_S + 60)  # queued far too long: shown as not running
		with as_user(OWNER):
			self.assertIsNone(_rows.rows_view(token)["data"]["run"])
			_rows_run.stop_rows(token)
		self.job(token, nonce)  # the queue picks it up later anyway
		self.assertEqual(self.made(), [])

	def test_a_run_queued_longer_than_the_limit_never_starts(self):
		token = self.card(_docs(25))
		self.start(token)
		nonce = self.nonce(token)
		self.age_run(token, _rows.QUEUED_MAX_S + 60)
		self.job(token, nonce)
		self.assertEqual(self.made(), [])
		self.assertIsNone(_rows.load(self.row(token))["run"])

	def interrupt_after_two(self, token, act):
		"""Run the job; ``act()`` happens right after its second row."""
		calls = []
		real = _rows_run._create

		def create_then_act(name, index, conversation):
			entry = real(name, index, conversation)
			calls.append(index)
			if len(calls) == 2:
				act()
			return entry

		with patch.object(_rows_run, "_create", side_effect=create_then_act):
			self.job(token, self.nonce(token))

	def test_a_job_that_woke_after_a_newer_run_took_over_stops_before_its_next_row(self):
		token = self.card(_docs(25))
		self.start(token)

		def resume_elsewhere():
			stored = _rows.load(self.row(token))
			stored["run"]["nonce"] = "someone-elses"
			self.set_col(token, row_state=json.dumps(stored))

		self.interrupt_after_two(token, resume_elsewhere)
		self.assertEqual(len(self.made()), 2)

	def test_leave_the_rest_during_a_run_stops_it(self):
		token = self.card(_docs(25))
		self.start(token)

		def leave():
			with as_user(OWNER):
				_rows.finish_rows(token)

		self.interrupt_after_two(token, leave)
		self.assertEqual(len(self.made()), 2)
		self.assertEqual(self.row(token)["status"], "Executed")

	def test_a_cancel_during_a_run_stops_it(self):
		token = self.card(_docs(25))
		self.start(token)
		self.interrupt_after_two(token, lambda: pa.cancel_for_conversation(self.conv))
		self.assertEqual(len(self.made()), 2)
		self.assertNotEqual(self.row(token)["status"], "Pending")

	def test_a_closed_card_stops_the_run(self):
		token = self.card(_docs(25))
		self.start(token)
		with patch("jarvis.chat.agent_closure.confirmation_is_current", side_effect=[True, True, False]):
			self.job(token, self.nonce(token))
		self.assertEqual(len(self.made()), 2)

	def test_a_failed_enqueue_leaves_no_run_behind(self):
		token = self.card(_docs(25))
		with patch("frappe.enqueue", side_effect=RuntimeError("redis down")), as_user(OWNER):
			out = _rows_run.start_rows(token, None)
		self.assertFalse(out["ok"])
		self.assertIsNone(_rows.load(self.row(token))["run"])

	def test_stop_and_rows_state_are_the_owners_only(self):
		token = self.card(_docs(25))
		self.start(token)
		with as_user(OTHER):
			self.assertFalse(_rows_run.stop_rows(token)["ok"])
			self.assertFalse(_rows_run.start_rows(token, None)["ok"])


class TestPartlyCheckedCard(_Base):
	"""Rows past the sample were never dry-run, so none of them may run DDL."""

	def test_probe_refuses_a_doc_whose_save_reached_ddl(self):
		from jarvis.chat import park_sample
		from jarvis.exceptions import WriteRefusedError

		def fake(tool, args):
			raise frappe.ValidationError("Only DDL statements can cause implicit commit")

		docs = _docs(21) + [{"doctype": "Note", "values": {"title": "x"}}]
		with self.assertRaises(WriteRefusedError):
			park_sample.probe(docs, 20, fake)

	def fenced_rows(self, card_extra: dict) -> list[bool]:
		"""Whether ``frappe.db.commit`` is neutralised while each row is saved."""
		docs = _docs(2)
		token = self.park(
			self.conv,
			tool="create_doc",
			args={"docs": docs},
			card={**_card(docs), **card_extra},
			preview={"would": {"created": []}},
			summary="Create docs",
		)
		from jarvis.tools import create_doc as create_doc_tool

		seen = []
		real = create_doc_tool._insert_one

		def spy(doctype, values, **kw):
			seen.append(frappe.db.commit.__name__ == "_no_commit")  # what the fence swaps in
			return real(doctype, values, **kw)

		with patch.object(create_doc_tool, "_insert_one", side_effect=spy):
			out = self.rows(token, None)
		self.assertTrue(out["ok"], out)
		return seen

	def test_a_row_of_a_partly_checked_card_is_saved_behind_the_no_commit_fence(self):
		self.assertEqual(self.fenced_rows({"checked": 1}), [True, True])

	def test_a_fully_checked_card_is_not_fenced_as_before(self):
		self.assertEqual(self.fenced_rows({}), [False, False])


class TestRowPreview(_Base):
	"""The side preview: what a save would leave, with nothing saved."""

	def setUp(self):
		super().setUp()
		self.addCleanup(lambda: [frappe.cache.delete_value(k) for k in self.keys])
		self.keys = []

	def ask(self, token, rows, user=OWNER):
		self.keys += [_rows_preview._key(token, i) for i in range(8)]
		with as_user(user):
			return _rows.rows_preview(token, rows)

	# Break: opening a row saves it, or shows only the call's values instead of the saved ones.
	def test_a_row_is_tried_and_nothing_is_saved(self):
		token = self.card(_docs(3))
		with patch.object(api, "_run_preview", wraps=api._run_preview) as run:
			view = self.ask(token, [1])["data"]["previews"]["1"]
			self.ask(token, [1])  # a second look is read back, not tried again
		self.assertEqual(run.call_count, 1)
		self.assertTrue(view["checked"])
		self.assertIn("pa-test-row-1", [f["value"] for f in view["fields"]])
		self.assertEqual(self.made(), [])
		self.assertEqual(self.state(token), {})

	# Break: the person only learns at Create that a row cannot be saved.
	def test_a_row_that_would_fail_says_why(self):
		docs = _docs(2)
		docs[1]["values"]["allocated_to"] = "pa-nobody@example.com"
		view = self.ask(self.card(docs), [1])["data"]["previews"]["1"]
		self.assertFalse(view["checked"])
		self.assertIn("pa-nobody@example.com", view["error"])

	# Break: another user reads the records on someone's card.
	def test_only_the_owner_sees_a_row(self):
		out = self.ask(self.card(_docs(2)), [0], user=OTHER)
		self.assertFalse(out["ok"])
		self.assertNotIn("data", out)

	# Break: one call tries every row, or a bad number reaches the sealed call.
	def test_too_many_or_unknown_rows_try_nothing(self):
		token = self.card(_docs(8))
		with patch.object(api, "_run_preview") as run:
			for rows in (list(range(6)), [8], [-1], [], None, ["1"]):
				self.assertFalse(self.ask(token, rows)["ok"], rows)
		run.assert_not_called()

	# Break: a trial takes locks against the run that is making the same rows.
	def test_a_made_row_and_a_live_run_are_not_tried(self):
		token = self.card(_docs(3))
		self.rows(token, [0])
		with patch.object(api, "_run_preview") as run:
			made = self.ask(token, [0])["data"]["previews"]["0"]
			self.assertTrue(made["checked"])  # read back from the saved record
			self.assertIn("pa-test-row-0", [f["value"] for f in made["fields"]])
			with patch.object(_rows_preview, "run_of", return_value={"state": "running"}):
				self.assertFalse(self.ask(token, [1])["data"]["previews"]["1"]["checked"])
		run.assert_not_called()

	# Break: a closed card, a changed identity or paused agents still run the document's code.
	def test_what_create_refuses_is_not_tried(self):
		token = self.card(_docs(2))
		execute = "jarvis.chat.pending_actions._execute."
		refused = (
			{"jarvis.chat.agent_closure.confirmation_is_current": False},
			{execute + "_preflight": {"ok": False}},
			{execute + "_write_agent": "an-agent", execute + "_agents_paused": True},
		)
		for case in refused:
			with patch.object(api, "_run_preview") as run:
				patches = [patch(target, return_value=value) for target, value in case.items()]
				for p in patches:
					p.start()
				try:
					self.assertFalse(self.ask(token, [0])["data"]["previews"]["0"]["checked"])
				finally:
					for p in patches:
						p.stop()
				run.assert_not_called()

	# Break: a dollar invoice reads in rupees, or a tax line is lost from the total.
	def test_totals_are_in_the_records_currency(self):
		if "erpnext" not in frappe.get_installed_apps():
			self.skipTest("needs ERPNext")
		totals = _rows_preview._totals(
			"Sales Invoice",
			{
				"currency": "USD",
				"net_total": 100,
				"grand_total": 118,
				"taxes": [{"description": "VAT", "tax_amount": 18}, {"description": "None", "tax_amount": 0}],
			},
		)
		self.assertEqual([t["label"] for t in totals][1:], ["VAT", "Grand Total"])
		self.assertEqual(len(totals), 3)
		self.assertTrue(all("$" in t["value"] for t in totals), totals)
