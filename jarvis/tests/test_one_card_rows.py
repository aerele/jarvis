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
from jarvis.chat.pending_actions import _rows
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
		self.assertEqual(MAX_CARD_RECORDS, 200)
		r = api._run_tool("create_doc", {"docs": _docs(MAX_CARD_RECORDS + 1)})
		self.assertFalse(r["ok"])
		self.assertEqual(
			r["error"]["message"],
			"too many records in one card (201); the max is 200. Put them all in one card up to 200, "
			"or ask the person which ones to make first.",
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

	def test_200_records_park_with_all_on_the_card_and_20_dry_run(self):
		docs = _docs(MAX_CARD_RECORDS)
		with patch.object(api, "_run_preview", wraps=api._run_preview) as run:
			out = self.park_real(docs)
		self.assertTrue(out["ok"], out)
		self.assertEqual(out["data"]["status"], "pending_confirmation")
		tried = [len(c.args[1].get("docs") or []) for c in run.call_args_list]
		self.assertEqual(tried, [20])  # one sandbox run of 20 docs (every doctype is in it)
		card = self.parked_card()
		self.assertEqual(card["count"], 200)
		self.assertEqual(len(card["records"]), 200)
		self.assertEqual(card["checked"], 20)
		self.assertEqual(card["background_over"], 20)
		self.assertTrue(card["rowwise"])
		# Pairing by position: the checked records carry their dry-run name, the others none.
		self.assertEqual(card["records"][19]["title"], "pa-test-row-19")
		self.assertTrue(card["records"][19]["name"])
		self.assertEqual(card["records"][150]["title"], "pa-test-row-150")
		self.assertIsNone(card["records"][150]["name"])
		self.assertEqual(self.made(), [])  # the dry run rolled back
		note = out["data"]["preview"]["note"]
		self.assertIn("first 20 of 200", note)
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
