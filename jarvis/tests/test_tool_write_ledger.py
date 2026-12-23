"""The write ledger: an agent write ends ``done`` or ``failed``, never "unknown".

The plugin stops waiting for ``call_tool`` after 30 s while the bench keeps running the
write. The model then re-sent a ``create_doc`` it was told had an unknown outcome, and
the record was saved twice. These tests drive ``_dispatch_from_session`` with a tool
body that makes a real row (a ToDo), so what is or is not saved is read back from the
database rather than from a mock.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime

from jarvis import api
from jarvis.chat import tool_write_ledger as ledger

LEDGER = ledger.DOCTYPE
CONV = "Jarvis Conversation"
SESSION = "Jarvis Chat Session"
KEY_PREFIX = "agent:test:write-ledger"


class LedgerBase(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.marker = "ledger-" + frappe.generate_hash(length=10)
		self.session_key = f"{KEY_PREFIX}:" + frappe.generate_hash(length=12)
		self.conversation = self._conversation(self.session_key)
		frappe.db.commit()  # the ledger commits mid-dispatch, so the chat must exist outside the test txn

	def tearDown(self):
		# The ledger commits, so remove this test's rows by hand.
		frappe.db.rollback()
		frappe.db.delete(LEDGER, {"conversation": ["in", self._conversations()]})
		frappe.db.delete("ToDo", {"description": ["like", f"{self.marker}%"]})
		frappe.db.delete(SESSION, {"session_key": ["like", f"{KEY_PREFIX}%"]})
		for name in self._conversations():
			frappe.delete_doc(CONV, name, force=True, ignore_permissions=True)
		frappe.db.commit()  # the cleanup must outlive the class rollback, like the rows it removes
		super().tearDown()

	def _conversations(self):
		return frappe.get_all(CONV, filters={"title": self.marker}, pluck="name")

	def _conversation(self, session_key):
		doc = frappe.get_doc(
			{"doctype": CONV, "title": self.marker, "session_key": session_key, "status": "Active"}
		)
		return doc.insert(ignore_permissions=True).name

	def _seed(self, call_id, *, tool="create_doc", age_s=0, status="running", conversation=None, **values):
		"""A ledger row as another request left it, committed."""
		conversation = conversation or self.conversation
		frappe.get_doc(
			{
				"doctype": LEDGER,
				"name": ledger.row_name(conversation, call_id),
				"conversation": conversation,
				"tool_call_id": call_id,
				"tool": tool,
				"status": status,
				"started_at": add_to_date(now_datetime(), seconds=-age_s),
				**values,
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()  # another request's row: committed, as the gate and the poll see it

	def _row(self, call_id, conversation=None):
		return frappe.db.get_value(
			LEDGER,
			ledger.row_name(conversation or self.conversation, call_id),
			["status", "rolled_back", "committed_mid_run", "result_json"],
			as_dict=True,
		)

	def _make_todo(self):
		"""The tool body: one real row, returned like a create_doc result."""
		todo = frappe.get_doc(
			{"doctype": "ToDo", "description": f"{self.marker} {frappe.generate_hash(length=6)}"}
		)
		todo.insert(ignore_permissions=True)
		return todo.name

	def _todos(self):
		return frappe.get_all("ToDo", filters={"description": ["like", f"{self.marker}%"]}, pluck="name")

	def _call(self, call_id, body=None, *, tool="create_doc", args=None, receipt_error=None):
		"""The agent's call through ``_dispatch_from_session``: ``(result, receipt result)``."""

		def run(*_args, **_kwargs):
			return body() if body else {"ok": True, "data": {"doctype": "ToDo", "name": self._make_todo()}}

		with (
			patch("jarvis.api._get_header", return_value=call_id),
			patch("jarvis.api._run_tool", side_effect=run) as run_tool,
			patch("jarvis.api._persist_and_publish_tool_call", side_effect=receipt_error) as receipt,
		):
			result = api._dispatch_from_session(
				frappe.session.user, self.session_key, tool, args or {"doctype": "ToDo", "doc": {}}
			)
		self.ran = run_tool.called
		return result, receipt.call_args.kwargs["result"] if receipt.called else None

	def _declare_failed(self, call_id):
		"""What a poll in another request does once the call is past the limit."""
		frappe.db.set_value(LEDGER, ledger.row_name(self.conversation, call_id), "status", "failed")


class TestOrphanGate(LedgerBase):
	def test_an_orphaned_write_still_running_refuses_the_next_write(self):
		# The duplicate-save bug: the plugin gave up on call-1 at 30 s, the model sent the
		# same create again as call-2 while call-1 was still running.
		self._seed("call-1", age_s=40)
		result, receipt = self._call("call-2")
		self.assertFalse(result["ok"])
		self.assertEqual(result["error"]["code"], "WriteInProgressError")
		# call-2 may be a separate, wanted change: the model must send it again later,
		# never drop it.
		message = result["error"]["message"]
		self.assertIn("create_doc", message)
		self.assertIn("was not run", message)
		self.assertIn("send this one again if it is still needed", message)
		self.assertNotIn("do not send", message)
		self.assertFalse(self.ran)
		self.assertEqual(self._todos(), [])
		self.assertIsNone(self._row("call-2"))
		self.assertEqual(receipt, result)  # recorded like every other refusal

	def test_a_young_running_write_does_not_block_a_parallel_one(self):
		self._seed("call-1", age_s=5)
		result, _ = self._call("call-2")
		self.assertTrue(result["ok"], result)
		self.assertEqual(len(self._todos()), 1)
		row = self._row("call-2")
		self.assertEqual(row.status, "done")
		self.assertEqual(json.loads(row.result_json), result)

	def test_an_orphan_past_the_limit_is_rolled_back_and_the_next_write_runs(self):
		self._seed("call-1", age_s=ledger.write_limit_s() + 5)
		result, _ = self._call("call-2")
		self.assertTrue(result["ok"], result)
		row = self._row("call-1")
		self.assertEqual((row.status, row.rolled_back), ("failed", 1))
		self.assertEqual(json.loads(row.result_json)["error"]["code"], "WriteTimedOut")

	def test_the_same_call_id_never_runs_twice(self):
		first, _ = self._call("call-1")
		again, receipt = self._call("call-1")
		self.assertEqual(again, first)
		self.assertEqual(len(self._todos()), 1)
		# No second receipt: one under the same id would dedupe the first call's away.
		self.assertIsNone(receipt)

	def test_the_same_call_still_running_is_told_not_to_send_again(self):
		self._call("call-1")
		frappe.db.set_value(
			LEDGER,
			ledger.row_name(self.conversation, "call-1"),
			{"status": "running", "started_at": now_datetime()},
		)
		frappe.db.commit()  # the first run, still going, as another request sees it
		again, receipt = self._call("call-1")
		self.assertEqual(again["error"]["code"], "WriteInProgressError")
		self.assertIn("do not send this again", again["error"]["message"])
		self.assertFalse(self.ran)
		self.assertIsNone(receipt)
		self.assertEqual(len(self._todos()), 1)

	def test_a_call_id_naming_another_call_runs_instead_of_replaying(self):
		# A replay claims the stored result for this call: only the same tool with the
		# same args may get it. A row without a hash cannot prove that, so it never does.
		stored = {"ok": True, "data": {"doctype": "ToDo", "name": "stored"}}
		self._seed("no-hash", status="done", result_json=json.dumps(stored))
		cases = (
			("other-tool", {"tool": "update_doc"}),
			("other-args", {"args": {"doctype": "ToDo", "doc": {"description": "another"}}}),
			("no-hash", {}),
		)
		for call_id, kwargs in cases:
			with self.subTest(call_id=call_id):
				if call_id != "no-hash":
					self._call(call_id)
				before = self._row(call_id)
				count = len(self._todos())
				result, _ = self._call(call_id, **kwargs)
				self.assertTrue(self.ran)
				self.assertTrue(result["ok"], result)
				self.assertEqual(len(self._todos()), count + 1)
				self.assertEqual(self._row(call_id), before)  # the earlier call's row is untouched


class TestWriterLosesTheFence(LedgerBase):
	def test_a_write_declared_failed_before_it_closes_is_rolled_back(self):
		def body():
			name = self._make_todo()
			self._declare_failed("call-1")
			return {"ok": True, "data": {"doctype": "ToDo", "name": name}}

		with patch("jarvis.api._record_tool_step") as step:
			result, receipt = self._call("call-1", body)
		self.assertFalse(result["ok"])
		self.assertEqual(result["error"]["code"], "WriteTimedOut")
		self.assertEqual(self._todos(), [])
		self.assertEqual(receipt, result)
		# The rollback took the ok step with it: a failed one is recorded after it.
		self.assertFalse(step.call_args.kwargs["ok"])
		self.assertEqual(step.call_args.kwargs["error_message"], result["error"]["message"])

	def test_a_commit_after_the_write_was_declared_failed_is_refused(self):
		# The skill and request auto-runs commit right after the write: that commit must
		# not save a write a poll already reported as rolled back.
		def body():
			self._make_todo()
			self._declare_failed("call-1")
			frappe.db.commit()  # the auto-run's own commit after the write, which must be refused
			return {"ok": True, "data": {}}

		with self.assertRaises(ledger.WriteFenceLost):
			self._call("call-1", body)
		frappe.db.rollback()
		self.assertEqual(self._todos(), [])

	def test_a_write_that_commits_while_it_runs_is_never_force_failed(self):
		def body():
			name = self._make_todo()
			frappe.db.commit()  # a tool that commits part of its work while it runs
			return {"ok": True, "data": {"doctype": "ToDo", "name": name}}

		result, _ = self._call("call-1", body)
		self.assertTrue(result["ok"])
		row = self._row("call-1")
		self.assertEqual((row.status, row.committed_mid_run), ("done", 1))

	def test_a_commit_after_a_full_rollback_inside_the_run_is_still_seen(self):
		# A rollback clears before_commit; unseen, this commit would let a poll past the
		# limit report the saved ToDo as rolled back.
		def body():
			self._make_todo()
			frappe.db.rollback()
			name = self._make_todo()
			frappe.db.commit()  # the tool's own commit after its rollback
			return {"ok": True, "data": {"doctype": "ToDo", "name": name}}

		self._call("call-1", body)
		row = self._row("call-1")
		self.assertEqual((row.status, row.committed_mid_run), ("done", 1))


class TestCallRaises(LedgerBase):
	def test_a_tool_that_raises_closes_its_row_failed_with_nothing_saved(self):
		def body():
			self._make_todo()
			raise RuntimeError("tool broke")

		with self.assertRaises(RuntimeError):
			self._call("call-1", body)
		frappe.db.rollback()  # what the 500 does to the request
		self.assertEqual(self._todos(), [])
		answer = ledger.status(self.conversation, "call-1")
		self.assertEqual((answer["state"], answer["rolled_back"]), ("failed", False))
		self.assertEqual(answer["result"]["error"]["code"], "WriteFailedError")
		self.assertIn("Nothing was saved", answer["result"]["error"]["message"])

	def test_a_receipt_that_fails_after_the_close_leaves_the_row_failed_not_running(self):
		# The 500 rolls the close back with the write; left running, a same-id retry
		# would be told "still running" with nothing running.
		with self.assertRaises(RuntimeError):
			self._call("call-1", receipt_error=RuntimeError("receipt broke"))
		frappe.db.rollback()  # what the 500 does to the request
		self.assertEqual(self._todos(), [])
		row = self._row("call-1")
		self.assertEqual((row.status, row.rolled_back), ("failed", 0))
		self.assertEqual(json.loads(row.result_json)["error"]["code"], "WriteFailedError")


class TestToolCallStatus(LedgerBase):
	def test_each_state_maps_to_the_wire_contract(self):
		done = {"ok": True, "data": {"doctype": "ToDo", "name": "T-1"}}
		self._seed("done-1", status="done", result_json=json.dumps(done))
		self._seed("late-1", age_s=ledger.write_limit_s() + 5)
		self.assertEqual(ledger.status(self.conversation, "done-1"), {"state": "done", "result": done})
		late = ledger.status(self.conversation, "late-1")
		self.assertEqual((late["state"], late["rolled_back"]), ("failed", True))
		self.assertEqual(late["error"]["code"], "WriteTimedOut")
		self.assertEqual(self._row("late-1").status, "failed")
		self.assertEqual(ledger.status(self.conversation, "missing"), {"state": "unknown"})

	def test_an_early_commit_tool_past_the_limit_is_not_force_failed(self):
		self._seed("import-1", tool="run_import", age_s=ledger.write_limit_s() + 5)
		self.assertEqual(ledger.status(self.conversation, "import-1"), {"state": "running"})
		self.assertEqual(self._row("import-1").status, "running")

	@patch.dict(frappe.conf, {"http_timeout": 120})
	def test_a_never_force_failed_row_past_the_stale_window_is_outcome_unknown(self):
		# Its request is gone, so the chat is freed, but nothing proves a rollback.
		self.assertEqual(ledger.stale_s(), 180)
		self._seed("send-1", tool="send_whatsapp", age_s=ledger.stale_s() - 5)
		self._seed("send-2", tool="send_whatsapp", age_s=ledger.stale_s() + 5)
		self.assertEqual(ledger.status(self.conversation, "send-1"), {"state": "running"})
		answer = ledger.status(self.conversation, "send-2")
		self.assertEqual((answer["state"], answer["rolled_back"]), ("failed", False))
		self.assertEqual(answer["result"]["error"]["code"], "WriteOutcomeUnknown")
		self.assertEqual(self._row("send-2").rolled_back, 0)


class TestToolCallStatusEndpoint(LedgerBase):
	def _session(self, session_key, **values):
		frappe.get_doc(
			{"doctype": SESSION, "session_key": session_key, "user": "Administrator", **values}
		).insert(ignore_permissions=True)

	def _poll(self, call_id, session_key=None):
		frappe.local.response.http_status_code = 200
		with (
			patch("jarvis.api.validate_tool_status_request", return_value=session_key or self.session_key),
			patch("jarvis.api._request_body_bytes", return_value=b"{}"),
		):
			return api.tool_call_status(tool_call_id=call_id)

	def test_the_session_reads_only_its_own_chats_calls(self):
		done = {"ok": True, "data": {"doctype": "ToDo", "name": "T-1"}}
		other_key = f"{KEY_PREFIX}-other:" + frappe.generate_hash(length=8)
		other = self._conversation(other_key)
		self._seed("mine", status="done", result_json=json.dumps(done))
		self._seed("theirs", status="done", result_json=json.dumps(done), conversation=other)
		self._session(self.session_key)
		self.assertEqual(self._poll("mine"), {"ok": True, "data": {"state": "done", "result": done}})
		self.assertEqual(self._poll("theirs"), {"ok": True, "data": {"state": "unknown"}})

	def test_an_unknown_or_stale_session_is_refused(self):
		self._seed("mine", status="done", result_json=json.dumps({"ok": True, "data": {}}))
		with self.subTest("no chat session row"):
			answer = self._poll("mine")
			self.assertEqual(answer["error"]["code"], "InvalidArgumentError")
			self.assertEqual(frappe.local.response.http_status_code, 400)
		with self.subTest("bound to a previous pairing"):
			self._session(self.session_key, chat_device_id="device-before-repair")
			real = frappe.db.get_single_value

			def settings(doctype, field, *args, **kwargs):
				if (doctype, field) == ("Jarvis Settings", "chat_device_id"):
					return "device-after-repair"
				return real(doctype, field, *args, **kwargs)

			with patch.object(frappe.db, "get_single_value", side_effect=settings):
				answer = self._poll("mine")
			self.assertEqual(answer["error"]["code"], "AuthenticationError")
			self.assertEqual(frappe.local.response.http_status_code, 401)
			self.assertNotIn("data", answer)


class TestPurge(LedgerBase):
	def test_only_rows_past_retention_are_deleted(self):
		self._seed("old-1", status="done", result_json="{}")
		self._seed("new-1", status="done", result_json="{}")
		old_name = ledger.row_name(self.conversation, "old-1")
		past = add_to_date(now_datetime(), days=-(ledger.RETENTION_DAYS + 1))
		frappe.db.set_value(LEDGER, old_name, "creation", past, update_modified=False)
		frappe.db.commit()  # purge reads committed rows in its own batches
		ledger.purge()
		self.assertFalse(frappe.db.exists(LEDGER, old_name))
		self.assertTrue(frappe.db.exists(LEDGER, ledger.row_name(self.conversation, "new-1")))


class TestUntrackedCalls(LedgerBase):
	def test_reads_and_calls_without_an_id_leave_no_row(self):
		for tool, call_id in (("get_list", "read-1"), ("create_doc", "")):
			with self.subTest(tool=tool, call_id=call_id):
				result, _ = self._call(call_id, lambda: {"ok": True, "data": {}}, tool=tool)
				self.assertTrue(result["ok"])
				self.assertFalse(frappe.db.exists(LEDGER, {"conversation": self.conversation}))
