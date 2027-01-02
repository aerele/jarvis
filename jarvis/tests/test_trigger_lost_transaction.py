"""A save must stop when its automation script lost the database transaction.

A write conflict (MariaDB 1020, on by default from 11.6.2) or a deadlock (1213) drops the
whole transaction. The engine swallowed the script's error, so the save went on in a new
transaction and only its later part was committed: a draft with ledger entries.

The races here are real: a second connection and real commits (see
``jarvis.tests.race_harness``). The rows are committed, so each test removes its own.
"""

import contextlib
import re
import threading
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest import SkipTest
from unittest.mock import patch

import frappe
from frappe.core.doctype.doctype.test_doctype import new_doctype
from frappe.core.doctype.server_script.server_script import ServerScript
from frappe.desk.doctype.bulk_update import bulk_update
from frappe.model import workflow
from frappe.utils import add_days, now, today
from frappe.utils.safe_exec import safe_exec
from redis.exceptions import ConnectionError as RedisDown
from rq.timeouts import JobTimeoutException

from jarvis import api
from jarvis.chat import txn
from jarvis.tests import test_purchase_match as tpm
from jarvis.tests.race_harness import (
	as_job,
	assert_fix_closes_race,
	fix_disabled,
	open_read_view,
	other_connection,
	snapshot_isolation_off,
	snapshot_isolation_on,
)
from jarvis.tests.test_triggers_engine import ACTIVITY, CTRL_MOD, EXEC_FLAG, TRIGGER, _TriggerTestCase
from jarvis.triggers import engine

EXECUTE_DOC = "frappe.core.doctype.server_script.server_script.ServerScript.execute_doc"
OPERATOR_DOC = Path(__file__).parents[2] / "docs" / "script-automation-partial-save-audit.md"
SCRATCH_PARENT = "__jarvis_lost_transaction__"

# TODO is replaced with the name of the row the script writes.
WRITE = 'frappe.db.set_value("ToDo", "TODO", "priority", "High")\n'
HIDDEN = "try:\n    " + WRITE + "except Exception:\n    pass\n"

# Rows that saving and deleting leave behind. This module commits, so it removes them.
LOG_DOCTYPES = ("Comment", "Deleted Document", "Error Log", "Permission Log", "Jarvis Agent Write")
SERIES = "ACC-JV-%"

DOCTYPE = ""  # a submittable test doctype, for the saves that need no ledger
STARTED = ""
SERIES_BEFORE = ()
SESSION = ()


def setUpModule():
	global DOCTYPE, STARTED, SERIES_BEFORE, SESSION
	# An earlier module can leave the session without data, and saving a Version needs it.
	SESSION = (frappe.session.user, frappe.local.session.sid, frappe.local.session.data)
	frappe.set_user("Administrator")
	STARTED = now()
	SERIES_BEFORE = frappe.db.sql("SELECT name FROM `tabSeries` WHERE name LIKE %s", SERIES, pluck=True)
	DOCTYPE = new_doctype(custom=1, is_submittable=1).insert(ignore_permissions=True).name
	frappe.db.commit()


def tearDownModule():
	frappe.db.rollback()
	frappe.delete_doc("DocType", DOCTYPE, force=True, ignore_permissions=True)
	for doctype in LOG_DOCTYPES:
		frappe.db.delete(doctype, {"creation": [">=", STARTED]})
	# the Journal Entry counter, only when this module started it
	for name in set(frappe.db.sql("SELECT name FROM `tabSeries` WHERE name LIKE %s", SERIES, pluck=True)):
		if name not in SERIES_BEFORE:
			frappe.db.sql("DELETE FROM `tabSeries` WHERE name=%s", name)
	frappe.db.commit()
	frappe.db.sql_ddl(f"DROP TABLE IF EXISTS `tab{DOCTYPE}`")
	user, sid, data = SESSION
	frappe.set_user(user)
	frappe.local.session.sid, frappe.local.session.data = sid, data


def _read(query: str, *values):
	"""What another session sees: committed rows only."""
	with other_connection() as other:
		return other.sql(query, values)


def _compete(todo: str) -> None:
	"""Another session changes the row, after our transaction opened its snapshot."""
	with other_connection() as other:
		other.sql("UPDATE `tabToDo` SET description=%s WHERE name=%s", (frappe.generate_hash(length=8), todo))
		other.commit()


def _arm(todo: str) -> None:
	frappe.db.commit()
	open_read_view()
	_compete(todo)


def _priority(todo: str) -> str:
	return _read("SELECT priority FROM `tabToDo` WHERE name=%s", todo)[0][0]


def _write(todo: str) -> None:
	frappe.db.sql("UPDATE `tabToDo` SET priority='High' WHERE name=%s", todo)


def _write_quietly(todo: str) -> None:
	with contextlib.suppress(frappe.QueryDeadlockError):
		_write(todo)


def _request(action) -> Exception | None:
	"""Run ``action`` as a web request does: commit on success, roll back on an error."""
	try:
		action()
	except Exception as e:
		frappe.db.rollback()
		return e
	frappe.db.commit()
	return None


@contextlib.contextmanager
def _after_script(step):
	"""Run ``step`` inside the automation run, after the script: code that the script
	calls can commit, the sandboxed script itself cannot."""
	real = ServerScript.execute_doc

	def execute_doc(script, doc):
		real(script, doc)
		step()

	with patch(EXECUTE_DOC, execute_doc):
		yield


@contextlib.contextmanager
def _before_script(step):
	"""Run ``step`` inside the automation run, just before the script."""
	real = ServerScript.execute_doc

	def execute_doc(script, doc):
		step()
		real(script, doc)

	with patch(EXECUTE_DOC, execute_doc):
		yield


def _notices() -> list:
	return [m for m in frappe.local.message_log if "database conflict" in str(m.get("message"))]


def _own_callbacks() -> list:
	return [f for f in frappe.db.before_commit._functions if f.__module__ == txn.__name__]


class _Case(_TriggerTestCase):
	def setUp(self):
		super().setUp()
		frappe.local.message_log = []
		frappe.db.commit()

	def tearDown(self):
		# A red run can leave this counter wrong, and then nothing commits any more.
		if hasattr(frappe.db, "_disable_transaction_control"):
			frappe.db._disable_transaction_control = 0
		frappe.db.rollback()
		super().tearDown()

	def _todo(self) -> str:
		name = self._make_todo(priority="Low").name
		frappe.db.commit()
		return name

	def _trigger(self, target: str, event: str, body: str) -> str:
		with patch(CTRL_MOD + ".is_safe_exec_enabled", return_value=True):
			doc = frappe.get_doc(
				{
					"doctype": TRIGGER,
					"trigger_name": f"lost-{frappe.generate_hash(length=8)}",
					"target_doctype": target,
					"doc_events": event,
					"action_type": "Script",
					# a unique comment: two equal automations are refused
					"script_body": f"{body}\n# {frappe.generate_hash(length=8)}",
				}
			).insert(ignore_permissions=True)
		self._triggers.append(doc.name)
		engine.clear_cache()
		frappe.db.commit()
		return doc.name

	@contextlib.contextmanager
	def _automations_on(self):
		with patch(EXEC_FLAG, return_value=True), patch("frappe.enqueue") as enqueue:
			yield enqueue

	def _disable(self, *triggers: str) -> None:
		"""So that an assertion of a later subtest is not met by an older automation."""
		for trigger in triggers:
			frappe.db.set_value(TRIGGER, trigger, "enabled", 0)
		engine.clear_cache()
		frappe.db.commit()

	def _row(self) -> str:
		"""A committed document of the test doctype."""
		doc = frappe.get_doc({"doctype": DOCTYPE, "some_fieldname": "before"}).insert(ignore_permissions=True)
		frappe.db.commit()
		self.addCleanup(self._delete_row, doc.name)
		return doc.name

	def _delete_row(self, name: str) -> None:
		frappe.db.rollback()
		frappe.db.delete(DOCTYPE, {"name": name})
		frappe.db.commit()


class TestRaiseIfTransactionLost(_Case):
	"""The check by itself, without the trigger engine."""

	def test_a_block_with_no_conflict_passes_and_leaves_no_callback(self):
		todo = self._todo()
		with snapshot_isolation_on(), txn.raise_if_transaction_lost():
			_write(todo)
		self.assertEqual(_own_callbacks(), [])
		frappe.db.commit()
		self.assertEqual(_priority(todo), "High")

	def test_a_hidden_conflict_raises_a_deadlock_error(self):
		todo = self._todo()
		with snapshot_isolation_on():
			_arm(todo)
			with self.assertRaises(frappe.QueryDeadlockError) as caught:
				with txn.raise_if_transaction_lost():
					_write_quietly(todo)
		self.assertTrue(txn.is_transaction_lost(caught.exception))
		self.assertIsNone(caught.exception.__cause__)
		# Desk reads the class name from the last traceback line, split on full stops
		self.assertNotIn(".", str(caught.exception))
		self.assertEqual(_own_callbacks(), [])

	def test_the_blocks_own_error_is_kept_out_of_the_traceback(self):
		todo, secret = self._todo(), "script-" + "secret"
		with snapshot_isolation_on():
			_arm(todo)
			try:
				with txn.raise_if_transaction_lost():
					_write_quietly(todo)
					raise KeyError(secret)
			except frappe.QueryDeadlockError as e:
				error, shown = e, frappe.get_traceback()
			else:
				self.fail("the loss was not raised")
		self.assertNotIn(secret, shown)  # what the saving user can receive
		self.assertIn(secret, txn.hidden_error_trace(error))  # what a manager can read

	def test_the_notice_names_the_record(self):
		for name in ("<b>x</b>", "<b>x</b>", ""):
			txn.tell_user_not_saved("ToDo", name)
		named, new = _notices()
		self.assertIn("ToDo &lt;b&gt;x&lt;/b&gt; was not changed", named["message"])
		self.assertIn("A new ToDo was not saved", new["message"])
		self.assertTrue(named["raise_exception"])

	def test_a_full_rollback_in_the_block_is_a_loss(self):
		with self.assertRaises(frappe.QueryDeadlockError):
			with txn.raise_if_transaction_lost():
				frappe.db.rollback()

	def test_a_commit_in_a_nested_block_is_no_loss(self):
		todo = self._todo()
		with txn.raise_if_transaction_lost():
			with txn.raise_if_transaction_lost():
				_write(todo)
				frappe.db.commit()
		self.assertEqual(_priority(todo), "High")
		self.assertEqual(_own_callbacks(), [])

	def test_a_loss_in_the_outer_block_is_found_at_a_nested_commit(self):
		todo, late = self._todo(), self._todo()
		with snapshot_isolation_on():
			_arm(todo)
			with self.assertRaises(frappe.QueryDeadlockError):
				with txn.raise_if_transaction_lost():
					_write_quietly(todo)
					with txn.raise_if_transaction_lost():
						_write(late)
						frappe.db.commit()
		frappe.db.rollback()
		self.assertEqual(_priority(late), "Low", "the part written after the loss was committed")

	def test_a_conflict_in_a_callback_of_the_commit_is_found(self):
		for depth in (1, 2):
			with self.subTest(depth=depth):
				todo = self._todo()
				with snapshot_isolation_on():
					_arm(todo)
					with self.assertRaises(frappe.QueryDeadlockError):
						with txn.raise_if_transaction_lost():
							inner = (
								txn.raise_if_transaction_lost() if depth == 2 else contextlib.nullcontext()
							)
							with inner:
								frappe.db.before_commit.add(lambda name=todo: _write_quietly(name))
								frappe.db.commit()
				frappe.db.rollback()
				self.assertEqual(_own_callbacks(), [])

	def test_another_error_of_the_release_goes_up_unchanged(self):
		for error in (frappe.db.OperationalError(2013, "Lost connection"), JobTimeoutException("deadline")):
			with self.subTest(error=type(error).__name__):
				with patch.object(frappe.db, "release_savepoint", side_effect=error):
					with self.assertRaises(type(error)) as caught:
						with txn.raise_if_transaction_lost():
							pass
				self.assertIs(caught.exception, error)
				self.assertFalse(txn.is_transaction_lost(caught.exception))
				frappe.db.rollback()

	def test_a_job_deadline_in_the_block_goes_up_unchanged(self):
		todo = self._todo()
		with snapshot_isolation_on():
			_arm(todo)
			with self.assertRaises(JobTimeoutException):
				with txn.raise_if_transaction_lost():
					_write_quietly(todo)
					raise JobTimeoutException("deadline")
		self.assertEqual(_own_callbacks(), [])

	def test_a_failed_schema_change_does_not_leave_commits_switched_off(self):
		if not hasattr(frappe.db, "_disable_transaction_control"):
			self.skipTest("Frappe version-15 has no transaction control counter")
		frappe.db._disable_transaction_control = 1  # as inside a document event
		with self.assertRaises(frappe.db.ProgrammingError), txn.raise_if_transaction_lost():
			frappe.db.sql_ddl("ALTER TABLE `tabZz Jarvis Missing` ADD COLUMN a int")
		self.assertEqual(frappe.db._disable_transaction_control, 1)

	def test_another_database_is_not_checked(self):
		with (
			patch.object(frappe.db, "db_type", "postgres"),
			patch.object(frappe.db, "savepoint") as savepoint,
		):
			with txn.raise_if_transaction_lost():
				pass
		savepoint.assert_not_called()

	def test_the_race_harness_switches_the_check_off(self):
		with fix_disabled(), patch.object(frappe.db, "savepoint") as savepoint:
			with txn.raise_if_transaction_lost():
				pass
		savepoint.assert_not_called()


class TestStoppedSave(_Case):
	"""The engine around a script that lost the transaction."""

	def _lose(self, body: str = WRITE, event: str = "on_update"):
		"""Dispatch a ToDo automation whose write loses the race. Returns the error, the
		enqueue mock, the automation and the activity calls made on the save's own path."""
		document, todo = self._make_todo(), self._todo()
		trigger = self._trigger("ToDo", event, body.replace("TODO", todo))
		with snapshot_isolation_on(), self._automations_on() as enqueue:
			with patch.object(engine, "_record_activity", wraps=engine._record_activity) as recorded:
				_arm(todo)
				error = _request(lambda: engine.dispatch(document, event))
		self._disable(trigger)
		return error, enqueue, trigger, recorded

	def test_the_stopped_save_is_recorded_after_the_rollback(self):
		for body in (WRITE, HIDDEN):
			with self.subTest(hidden=body is HIDDEN):
				error, enqueue, trigger, recorded = self._lose(body)
				self.assertIsInstance(error, frappe.QueryDeadlockError)
				recorded.assert_not_called()  # no Success row, no "save not blocked" row
				enqueue.assert_called_once()
				self.assertNotIn("enqueue_after_commit", enqueue.call_args.kwargs)
				kwargs = {k: v for k, v in enqueue.call_args.kwargs.items() if k != "queue"}
				engine.write_activity(**kwargs)
				[row] = self._activities(trigger)
				self.assertEqual(row.status, "Failed")
				self.assertEqual(row.summary, "database conflict (save stopped, try again)")
				# only a script that did not catch the error has a traceback of its own
				self.assertEqual("QueryDeadlockError" in (row.detail or ""), body is WRITE)

	def test_the_scripts_own_error_is_for_managers_only(self):
		error, enqueue, trigger, _recorded = self._lose(HIDDEN + 'raise KeyError("script-" + "secret")')
		self.assertNotIn("script-secret", "".join(traceback.format_exception(error)))
		engine.write_activity(**{k: v for k, v in enqueue.call_args.kwargs.items() if k != "queue"})
		[row] = self._activities(trigger)
		self.assertIn("script-secret", row.detail)
		self.assertNotIn("script-secret", row.summary)

	def test_the_user_is_told_once_and_one_line_is_logged(self):
		document, todo = self._make_todo(), self._todo()
		self._trigger("ToDo", "on_update", HIDDEN.replace("TODO", todo))
		with snapshot_isolation_on(), self._automations_on():
			with patch("frappe.logger") as logger:
				_arm(todo)
				with self.assertRaises(frappe.QueryDeadlockError):
					engine.dispatch(document, "on_update")
		[notice] = _notices()
		self.assertIn(f"ToDo {document.name} was not changed", notice["message"])
		self.assertTrue(notice["raise_exception"])
		logger.return_value.error.assert_called_once()

	def test_a_job_deadline_while_reporting_ends_the_job(self):
		for target in ("frappe.enqueue", "frappe.logger", "jarvis.chat.txn.tell_user_not_saved"):
			with self.subTest(target=target):
				document, todo = self._make_todo(), self._todo()
				trigger = self._trigger("ToDo", "on_update", HIDDEN.replace("TODO", todo))
				with snapshot_isolation_on(), self._automations_on():
					_arm(todo)
					with patch(target, side_effect=JobTimeoutException("deadline")):
						with self.assertRaises(JobTimeoutException):
							engine.dispatch(document, "on_update")
				frappe.db.rollback()
				self._disable(trigger)

	def test_the_sandbox_refuses_the_marks(self):
		for mark in (txn._LOST, txn._CHECK_FAILED):
			with self.subTest(mark=mark), self.assertRaises(SyntaxError):
				with patch("frappe.utils.safe_exec.is_safe_exec_enabled", return_value=True):
					safe_exec(f"e = Exception()\ne.{mark} = True")

	def test_a_script_cannot_mark_its_own_error_as_a_conflict(self):
		for mark in ("jarvis_transaction_lost", "jarvis_check_failed"):
			with self.subTest(mark=mark):
				document = self._make_todo()
				trigger = self._trigger("ToDo", "on_update", f"e = Exception('x')\ne.{mark} = True\nraise e")
				with self._automations_on():
					self.assertIsNone(_request(lambda: engine.dispatch(document, "on_update")))
				self.assertEqual(_notices(), [])
				self._disable(trigger)

	def test_a_later_llm_automation_still_runs_after_a_refused_commit(self):
		document, todo = self._make_todo(), self._todo()
		self._make_llm_trigger(event="on_update")
		trigger = self._trigger("ToDo", "on_trash", HIDDEN.replace("TODO", todo))
		with snapshot_isolation_on(), self._automations_on() as enqueue:
			_arm(todo)
			engine.dispatch(document, "on_update")
			with _after_script(frappe.db.commit):
				self.assertIsNotNone(_request(lambda: engine.dispatch(document, "on_trash")))
			enqueue.reset_mock()
			engine.dispatch(document, "on_update")
			frappe.db.commit()
		jobs = [call.args[0] for call in enqueue.call_args_list]
		self.assertEqual(jobs.count("jarvis.triggers.llm_action.run_llm_action"), 1)
		self._disable(trigger)  # or the delete of the fixtures fires it again

	def _bulk(self, action: str, data=None):
		"""Two documents through the real bulk action of the list view, each losing."""
		names, todo = [self._row(), self._row()], self._todo()
		self._trigger(DOCTYPE, "on_update", HIDDEN.replace("TODO", todo))
		with snapshot_isolation_on(), self._automations_on(), _before_script(lambda: _compete(todo)):
			failed = bulk_update.submit_cancel_or_update_docs(DOCTYPE, names, action, data)
		self.assertEqual(failed, names)
		messages = [m["message"] for m in _notices()]
		self.assertEqual(len(messages), 2, messages)
		for name, message in zip(names, messages, strict=True):
			self.assertIn(name, message)

	def test_bulk_submit_names_each_stopped_record(self):
		self._bulk("submit")

	def test_bulk_edit_names_each_stopped_record(self):
		self._bulk("update", {"some_fieldname": "after"})

	def _workflow(self) -> None:
		"""A one-step approval (Draft to submitted) on the test doctype."""
		draft, approved, approve = "zz-jt Draft", "zz-jt Approved", "zz-jt Approve"
		self.addCleanup(self._drop_workflow, (draft, approved), approve)
		for state in (draft, approved):
			frappe.get_doc({"doctype": "Workflow State", "workflow_state_name": state}).insert()
		frappe.get_doc({"doctype": "Workflow Action Master", "workflow_action_name": approve}).insert()
		frappe.get_doc(
			{
				"doctype": "Workflow",
				"workflow_name": "zz-jt approval",
				"document_type": DOCTYPE,
				"is_active": 1,
				"workflow_state_field": "workflow_state",
				"states": [
					{"state": draft, "doc_status": 0, "allow_edit": "System Manager"},
					{"state": approved, "doc_status": 1, "allow_edit": "System Manager"},
				],
				"transitions": [
					{
						"state": draft,
						"action": approve,
						"next_state": approved,
						"allowed": "System Manager",
						"allow_self_approval": 1,
					}
				],
			}
		).insert()
		frappe.db.commit()

	def _drop_workflow(self, states: tuple, action: str) -> None:
		frappe.db.rollback()
		for name in frappe.get_all("Workflow Action", {"reference_doctype": DOCTYPE}, pluck="name"):
			frappe.db.delete("Workflow Action Permitted Role", {"parent": name})
			frappe.db.delete("Workflow Action", {"name": name})
		for doctype, name in (
			("Workflow", "zz-jt approval"),
			("Custom Field", f"{DOCTYPE}-workflow_state"),
			("Workflow Action Master", action),
			*(("Workflow State", state) for state in states),
		):
			if frappe.db.exists(doctype, name):
				frappe.delete_doc(doctype, name, force=True, ignore_permissions=True)
		frappe.clear_cache(doctype=DOCTYPE)
		frappe.db.commit()

	def test_bulk_approval_lists_the_stopped_documents_as_failed(self):
		self._workflow()
		names, todo = [self._row(), self._row()], self._todo()
		self._trigger(DOCTYPE, "on_update", HIDDEN.replace("TODO", todo))
		with snapshot_isolation_on(), self._automations_on(), _before_script(lambda: _compete(todo)):
			with patch.object(workflow, "print_workflow_log") as report:
				workflow._bulk_workflow_action(names, DOCTYPE, "zz-jt Approve")
		failed, successful = (call.args[0] for call in report.call_args_list)
		self.assertEqual(dict(successful), {})
		self.assertEqual(sorted(failed), sorted(names))
		for name in names:
			self.assertIn(name, failed[name][0]["message"])

	def test_redis_down_does_not_replace_the_error(self):
		document, todo = self._make_todo(), self._todo()
		self._trigger("ToDo", "on_update", HIDDEN.replace("TODO", todo))
		with snapshot_isolation_on(), self._automations_on() as enqueue:
			enqueue.side_effect = RedisDown("redis is down")
			_arm(todo)
			with self.assertRaises(frappe.QueryDeadlockError):
				engine.dispatch(document, "on_update")
		self.assertEqual(len(_notices()), 1)

	def test_a_later_script_bug_does_not_hide_the_loss(self):
		error, *_ = self._lose(HIDDEN + 'raise KeyError("x")')
		self.assertIsInstance(error, frappe.QueryDeadlockError)

	def test_a_loss_is_not_reported_as_a_block(self):
		error, enqueue, _trigger, _recorded = self._lose(HIDDEN + 'frappe.throw("stop")', "validate")
		self.assertIsInstance(error, frappe.QueryDeadlockError)
		self.assertEqual(enqueue.call_args.kwargs["status"], "Failed")

	def test_a_commit_after_a_hidden_conflict_commits_nothing(self):
		for hide_commit_error in (False, True):
			with self.subTest(hide_commit_error=hide_commit_error):
				late = self._todo()

				def write_and_commit():
					_write(late)
					for _attempt in range(2):  # every later commit must be refused too
						with contextlib.suppress(frappe.QueryDeadlockError if hide_commit_error else ()):
							frappe.db.commit()

				with _after_script(write_and_commit):
					error, *_ = self._lose(HIDDEN)
				self.assertIsInstance(error, frappe.QueryDeadlockError)
				self.assertEqual(_priority(late), "Low")

	def test_a_replay_that_succeeds_takes_the_message_back(self):
		document, todo = self._make_todo(), self._todo()
		self._trigger("ToDo", "on_update", WRITE.replace("TODO", todo))
		calls = []

		def unit():
			calls.append(1)
			engine.dispatch(document, "on_update")

		with snapshot_isolation_on(), self._automations_on():
			_arm(todo)
			txn.replay_on_conflict(unit, label="lost-transaction")
			frappe.db.commit()
		self.assertEqual(len(calls), 2)
		self.assertEqual(_notices(), [])
		self.assertEqual(_priority(todo), "High")

	def test_the_notice_of_a_stopped_insert_names_no_record(self):
		# a new document has a name already, but the record does not exist afterwards
		for event in ("validate", "after_insert", "on_update", "on_submit"):
			with self.subTest(event=event):
				todo = self._todo()
				trigger = self._trigger(DOCTYPE, event, HIDDEN.replace("TODO", todo))
				frappe.local.message_log = []
				with snapshot_isolation_on(), self._automations_on():
					_arm(todo)
					error = _request(frappe.get_doc({"doctype": DOCTYPE, "docstatus": 1}).insert)
				self.assertIsInstance(error, frappe.QueryDeadlockError)
				[notice] = _notices()
				self.assertIn(f"A new {DOCTYPE} was not saved", notice["message"])
				self._disable(trigger)

	def test_a_nested_automation_tells_when_the_outer_one_cannot(self):
		# after a commit in the outer run, that run does not check any more
		document, todo = self._make_todo(), self._todo()
		child = f'frappe.get_doc({{"doctype": "{DOCTYPE}"}}).insert(ignore_permissions=True)'
		triggers = [
			self._trigger("ToDo", "on_update", f"try:\n    {child}\nexcept Exception:\n    pass\n"),
			self._trigger(DOCTYPE, "after_insert", HIDDEN.replace("TODO", todo)),
		]
		steps = [lambda: _arm(todo)]  # commits, then another session writes: in the outer run only
		with snapshot_isolation_on(), self._automations_on():
			with _before_script(lambda: steps and steps.pop()()):
				self.assertIsNone(_request(lambda: engine.dispatch(document, "on_update")))
		[notice] = _notices()
		self.assertIn(f"A new {DOCTYPE} was not saved", notice["message"])
		self._disable(*triggers)

	def test_a_replay_that_stops_the_same_record_still_tells_the_user(self):
		calls = []

		def unit():
			calls.append(1)
			txn.tell_user_not_saved("ToDo", "zz-jt")  # an automation caught the loss
			if len(calls) == 1:
				raise frappe.QueryDeadlockError("again")

		txn.replay_on_conflict(unit, label="lost-transaction")
		self.assertEqual(len(_notices()), 1)

	def test_a_context_with_no_message_list_still_replays(self):
		calls = []

		def unit():
			calls.append(1)
			txn.tell_user_not_saved("ToDo", "zz-jt")
			if len(calls) == 1:
				raise frappe.QueryDeadlockError("again")

		# some callers run with a frappe.local that holds no request state
		with patch.object(frappe.db, "rollback"), patch.object(frappe, "logger"):
			with patch.object(frappe, "local", SimpleNamespace()):
				txn.replay_on_conflict(unit, label="lost-transaction")
		self.assertEqual(len(calls), 2)

	def _through_a_tool(self, event: str) -> None:
		name, todo = self._row(), self._todo()
		self._trigger(DOCTYPE, event, HIDDEN.replace("TODO", todo) + 'frappe.throw("stop")')
		args = {"doctype": DOCTYPE, "name": name, "changes": {"some_fieldname": "after"}}
		with snapshot_isolation_on(), self._automations_on():
			with patch("jarvis.api_errors.record_tool_failure"):
				_arm(todo)
				envelope = api._dispatch_and_wrap("update_doc", args, is_write=True)
				frappe.db.commit()  # frappe commits a request that returns an envelope
		self.assertFalse(envelope["ok"], envelope)
		self.assertEqual(envelope["error"]["kind"], "retry_later", envelope)
		self.assertEqual(
			_read(f"SELECT some_fieldname FROM `tab{DOCTYPE}` WHERE name=%s", name)[0][0], "before"
		)

	def test_a_tool_write_stopped_on_validate_can_be_retried(self):
		self._through_a_tool("validate")

	def test_a_tool_write_stopped_on_update_can_be_retried(self):
		self._through_a_tool("on_update")

	def test_a_background_job_replays_the_stopped_save(self):
		from frappe.utils.background_jobs import execute_job

		name, todo = self._row(), self._todo()
		self._trigger(DOCTYPE, "on_update", HIDDEN.replace("TODO", todo))

		def save_in_a_job():
			frappe.db.commit()
			doc = frappe.get_doc(DOCTYPE, name)
			_compete(todo)
			doc.some_fieldname = "after"
			doc.save(ignore_permissions=True)

		# as_job removes frappe.local.job again when there was none
		with as_job(), snapshot_isolation_on(), self._automations_on() as enqueue, patch("time.sleep"):
			with self.assertRaises(frappe.QueryDeadlockError):
				execute_job(frappe.local.site, save_in_a_job, None, "save", {}, is_async=False)
		frappe.db.rollback()
		# version-16 replays a deadlock five times, version-15 fails the job at once
		attempts = 1 if frappe.__version__.startswith("15.") else 6
		self.assertEqual(enqueue.call_count, attempts)


class TestUnchangedBehaviour(_Case):
	"""What did not lose the transaction stays as it was."""

	def _dispatch(self, body: str, event: str = "on_update"):
		document = self._make_todo()
		trigger = self._trigger("ToDo", event, body)
		with self._automations_on() as enqueue:
			with patch.object(engine, "_record_activity", wraps=engine._record_activity) as recorded:
				error = _request(lambda: engine.dispatch(document, event))
		self._disable(trigger)
		return error, enqueue, [call.kwargs for call in recorded.call_args_list]

	def test_a_script_error_does_not_stop_the_save(self):
		for body in ("1 / 0", 'frappe.throw("not a blocking event")'):
			with self.subTest(body=body):
				error, _enqueue, rows = self._dispatch(body)
				self.assertIsNone(error)
				self.assertIn("(save not blocked)", rows[-1]["summary"])

	def test_a_throw_still_blocks_the_save(self):
		error, enqueue, _rows = self._dispatch('frappe.throw("blocked here")', "validate")
		self.assertIsInstance(error, frappe.ValidationError)
		self.assertEqual(enqueue.call_args.kwargs["status"], "Blocked")

	def test_called_code_that_commits_still_works(self):
		todo = self._todo()
		with _after_script(frappe.db.commit):
			error, _enqueue, rows = self._dispatch(WRITE.replace("TODO", todo))
		self.assertIsNone(error)
		self.assertEqual(rows[-1]["status"], "Success")
		self.assertEqual(_priority(todo), "High")

	def test_a_lock_wait_timeout_is_still_a_script_error(self):
		if frappe.db.sql("SELECT @@innodb_rollback_on_timeout")[0][0]:
			self.skipTest("innodb_rollback_on_timeout is ON: a lock wait timeout loses the transaction")
		for body, status in ((WRITE, "Failed"), (HIDDEN, "Success")):
			with self.subTest(hidden=body is HIDDEN):
				earlier, locked = self._todo(), self._todo()
				frappe.db.sql("SET SESSION innodb_lock_wait_timeout=1")
				self.addCleanup(frappe.db.sql, "SET SESSION innodb_lock_wait_timeout=50")
				with other_connection() as other:
					other.sql("UPDATE `tabToDo` SET description='held' WHERE name=%s", locked)
					document = self._make_todo()
					trigger = self._trigger("ToDo", "on_update", body.replace("TODO", locked))
					_write(earlier)
					with self._automations_on():
						with patch.object(engine, "_record_activity", wraps=engine._record_activity) as rows:
							self.assertIsNone(_request(lambda: engine.dispatch(document, "on_update")))
				self.assertEqual([call.kwargs["status"] for call in rows.call_args_list], [status])
				self.assertEqual(_priority(earlier), "High")
				self._disable(trigger)

	def test_a_lost_connection_is_not_taken_for_a_script_error(self):
		lost = frappe.db.OperationalError(2013, "Lost connection")
		with patch.object(frappe.db, "release_savepoint", side_effect=lost):
			error, enqueue, rows = self._dispatch("x = 1")
		self.assertIs(error, lost)
		enqueue.assert_not_called()
		self.assertEqual(rows, [])

	def test_a_job_deadline_in_the_script_ends_the_job(self):
		with patch(EXECUTE_DOC, side_effect=JobTimeoutException("deadline")):
			error, _enqueue, rows = self._dispatch("x = 1")
		self.assertIsInstance(error, JobTimeoutException)
		self.assertEqual(rows, [])

	def test_no_query_without_a_script_automation(self):
		document = self._make_todo()
		self._make_llm_trigger(event="on_trash")
		engine.dispatch(document, "on_update")  # warm the cached map
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			engine.dispatch(document, "on_update")
		sql.assert_not_called()
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			engine.dispatch(document, "on_trash")
		self.assertNotIn("savepoint", " ".join(str(call.args[0]) for call in sql.call_args_list))


class TestLedger(_Case):
	"""Real Journal Entry submits: what another session sees after the request."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if "erpnext" not in frappe.get_installed_apps():
			raise SkipTest("ERPNext is required for ledger entries")
		cls.addClassCleanup(tpm._purge_ap_e2e, tpm._ap_e2e_fixtures())
		# a second account with no party, so a two-line entry needs no other master
		frappe.get_doc(
			{
				"doctype": "Account",
				"company": tpm.AP_E2E_CO,
				"account_name": "zz-apm Accrued",
				"parent_account": f"zz-apm Liabilities - {tpm.AP_E2E_ABBR}",
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()

	def _journal_entry(self) -> str:
		doc = frappe.get_doc(
			{
				"doctype": "Journal Entry",
				"company": tpm.AP_E2E_CO,
				"posting_date": today(),
				"accounts": [
					{"account": f"zz-apm Purchases - {tpm.AP_E2E_ABBR}", "debit_in_account_currency": 100},
					{"account": f"zz-apm Accrued - {tpm.AP_E2E_ABBR}", "credit_in_account_currency": 100},
				],
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
		self.addCleanup(self._purge_voucher, doc.name)
		return doc.name

	def _purge_voucher(self, name: str) -> None:
		frappe.db.rollback()
		for doctype, field in (
			("GL Entry", "voucher_no"),
			("Payment Ledger Entry", "voucher_no"),
			("Journal Entry Account", "parent"),
			("Journal Entry", "name"),
		):
			frappe.db.delete(doctype, {field: name})
		frappe.db.commit()

	def _books(self, name: str) -> tuple[int, int]:
		"""(docstatus, general ledger rows) of a voucher."""
		docstatus = _read("SELECT docstatus FROM `tabJournal Entry` WHERE name=%s", name)[0][0]
		rows = _read("SELECT COUNT(*) FROM `tabGL Entry` WHERE voucher_no=%s", name)[0][0]
		return docstatus, rows

	def _submit(self, name: str) -> Exception | None:
		with self._automations_on():
			return _request(frappe.get_doc("Journal Entry", name).submit)

	def _race(self, event: str, body: str = WRITE, conflict: bool = True):
		"""Submit a Journal Entry with an automation on ``event``. Returns (name, error)."""
		name, todo = self._journal_entry(), self._todo()
		self._trigger("Journal Entry", event, body.replace("TODO", todo))
		with snapshot_isolation_on(), self._automations_on() as enqueue:
			doc = frappe.get_doc("Journal Entry", name)  # opens the snapshot
			if conflict:
				_compete(todo)
			error = _request(doc.submit)
		# the activity rows of a stopped save go through the queue
		self._stopped_rows = [
			{key: value for key, value in call.kwargs.items() if key != "queue"}
			for call in enqueue.call_args_list
			if call.args[0] == "jarvis.triggers.engine.write_activity"
		]
		return name, error

	def _assert_stopped(self, name: str, error: Exception | None) -> None:
		self.assertEqual(self._books(name), (0, 0), f"error: {error!r}")
		self.assertIsInstance(error, frappe.QueryDeadlockError)

	def _assert_stopped_then_submits(self, name: str, error: Exception | None) -> None:
		self._assert_stopped(name, error)
		self.assertIsNone(self._submit(name))
		self.assertEqual(self._books(name), (1, 2))

	def test_a_submit_with_no_conflict_is_booked(self):
		name, error = self._race("on_update", conflict=False)
		self.assertIsNone(error)
		self.assertEqual(self._books(name), (1, 2))

	def test_a_conflict_on_validate_stops_the_submit(self):
		self._assert_stopped_then_submits(*self._race("validate"))

	def test_a_conflict_before_submit_stops_the_submit(self):
		self._assert_stopped_then_submits(*self._race("before_submit"))

	def test_a_conflict_on_update_stops_the_submit(self):
		self._assert_stopped_then_submits(*self._race("on_update"))

	def test_a_conflict_on_submit_stops_the_submit(self):
		self._assert_stopped_then_submits(*self._race("on_submit"))

	def test_a_conflict_that_the_script_hides_stops_the_submit(self):
		self._assert_stopped_then_submits(*self._race("on_update", HIDDEN))

	def test_the_check_is_what_stops_it(self):
		assert_fix_closes_race(
			self, lambda: self._race("on_update"), lambda outcome: self._assert_stopped(*outcome)
		)

	def test_a_deadlock_stops_the_submit_without_snapshot_isolation(self):
		for body in (WRITE, HIDDEN):
			with self.subTest(hidden=body is HIDDEN):
				self._assert_stopped(*self._deadlock(body))

	def _deadlock(self, body: str):
		"""A real 1213: the other session holds the script's row and then waits for the
		voucher the save wrote. It has changed more rows, so ours is rolled back."""
		name, todo = self._journal_entry(), self._todo()
		trigger = self._trigger("Journal Entry", "on_update", body.replace("TODO", todo))
		self.addCleanup(self._drop_scratch_rows)
		real = ServerScript.execute_doc
		frappe.db.sql("SET SESSION innodb_lock_wait_timeout=10")
		self.addCleanup(frappe.db.sql, "SET SESSION innodb_lock_wait_timeout=50")
		with snapshot_isolation_off(), other_connection() as other:
			for _ in range(100):
				other.sql(
					"INSERT INTO `tabDefaultValue` (name, parent, defkey, defvalue) VALUES (%s, %s, 'k', 'v')",
					(frappe.generate_hash(length=12), SCRATCH_PARENT),
				)
			other.sql("UPDATE `tabToDo` SET description='held' WHERE name=%s", todo)
			waiting = "UPDATE `tabJournal Entry` SET user_remark='other' WHERE name=%s"
			waiter = threading.Thread(target=other._conn.cursor().execute, args=(waiting, (name,)))

			def execute_doc(script, doc):
				waiter.start()
				real(script, doc)

			try:
				with patch(EXECUTE_DOC, execute_doc):
					error = self._submit(name)
			finally:
				if waiter.ident:
					waiter.join()
				other.rollback()
		self._disable(trigger)
		return name, error

	def _drop_scratch_rows(self) -> None:
		frappe.db.rollback()
		frappe.db.delete("DefaultValue", {"parent": SCRATCH_PARENT})
		frappe.db.commit()

	def test_a_loss_in_a_nested_automation_stops_the_submit(self):
		for body in (WRITE, HIDDEN):
			with self.subTest(hidden=body is HIDDEN):
				name, todo = self._journal_entry(), self._todo()
				child = f'frappe.get_doc({{"doctype": "{DOCTYPE}"}}).insert(ignore_permissions=True)'
				outer = f"try:\n    {child}\nexcept Exception:\n    pass\n"
				triggers = [
					self._trigger("Journal Entry", "on_update", outer),
					self._trigger(DOCTYPE, "after_insert", body.replace("TODO", todo)),
				]
				frappe.local.message_log = []
				with snapshot_isolation_on(), self._automations_on() as enqueue:
					doc = frappe.get_doc("Journal Entry", name)
					_compete(todo)
					error = _request(doc.submit)
				self._assert_stopped(name, error)
				# one notice, of the document the user saves; a row for each automation
				[notice] = _notices()
				self.assertIn(f"Journal Entry {name} was not changed", notice["message"])
				jobs = [call.args[0] for call in enqueue.call_args_list]
				self.assertEqual(jobs.count("jarvis.triggers.engine.write_activity"), 2)
				self._disable(*triggers)

	def test_a_failed_schema_change_does_not_unbook_the_voucher(self):
		self._row(), self._row()  # two rows with 0: the new column cannot be unique
		field = {
			"doctype": "Custom Field",
			"dt": DOCTYPE,
			"fieldname": "zz_clash",
			"label": "Clash",
			"fieldtype": "Int",
			"unique": 1,
		}
		body = f"try:\n    frappe.get_doc({field}).insert(ignore_permissions=True)\nexcept Exception:\n    pass\n"
		self.addCleanup(self._drop_custom_field, f"{DOCTYPE}-zz_clash")
		real, failed = frappe.db.sql_ddl, []

		def sql_ddl(*args, **kwargs):
			try:
				real(*args, **kwargs)
			except Exception as e:
				failed.append(e)
				raise

		with patch.object(frappe.db, "sql_ddl", sql_ddl):
			name, error = self._race("on_update", body, conflict=False)
		self.assertEqual(len(failed), 1, "the schema change did not fail")
		self.assertIsNone(error)
		self.assertEqual(self._books(name), (1, 2))

	def _drop_custom_field(self, name: str) -> None:
		if hasattr(frappe.db, "_disable_transaction_control"):
			frappe.db._disable_transaction_control = 0
		frappe.db.rollback()
		if frappe.db.exists("Custom Field", name):
			frappe.delete_doc("Custom Field", name, force=True, ignore_permissions=True)
		frappe.db.commit()

	def _books_entry(self, accounts: list, **fields) -> str:
		"""A submitted Journal Entry with its own lines: (account, side, amount, extra)."""
		doc = frappe.get_doc(
			{
				"doctype": "Journal Entry",
				"company": tpm.AP_E2E_CO,
				"posting_date": today(),
				"accounts": [
					{
						"account": f"{account} - {tpm.AP_E2E_ABBR}",
						f"{side}_in_account_currency": amount,
						**extra,
					}
					for account, side, amount, extra in accounts
				],
				**fields,
			}
		).insert(ignore_permissions=True)
		self.addCleanup(self._purge_voucher, doc.name)
		doc.submit()
		frappe.db.commit()
		return doc.name

	def _legitimate_entries(self) -> set:
		"""Correct vouchers that could look doubled or out of balance: a foreign currency,
		and one account on both sides."""
		usd = {"account_name": "zz-apm USD", "parent_account": f"zz-apm Liabilities - {tpm.AP_E2E_ABBR}"}
		frappe.get_doc(
			{"doctype": "Account", "company": tpm.AP_E2E_CO, "account_currency": "USD", **usd}
		).insert(ignore_permissions=True)
		foreign = self._books_entry(
			[
				("zz-apm Purchases", "debit", 835, {}),
				("zz-apm USD", "credit", 10, {"exchange_rate": 83.5}),
			],
			multi_currency=1,
		)
		both_sides = self._books_entry(
			[
				("zz-apm Purchases", "debit", 100, {}),
				("zz-apm Purchases", "credit", 40, {}),
				("zz-apm Accrued", "credit", 60, {}),
			]
		)
		return {foreign, both_sides}

	def _old_activity_row(self, voucher: str, action_type: str = "Script") -> None:
		"""A row as written before #818: the error class is only in ``detail``."""
		frappe.get_doc(
			{
				"doctype": ACTIVITY,
				"trigger": self._triggers[0],
				"target_doctype": "Journal Entry",
				"target_docname": voucher,
				"action_type": action_type,
				"status": "Failed",
				"summary": "script error (save not blocked)",
				"detail": "Traceback ... frappe.exceptions.QueryDeadlockError: (1020, ...)",
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()

	def test_the_operator_queries_find_damaged_vouchers_and_write_nothing(self):
		blocks = [b.strip() for b in re.findall(r"```sql\n(.*?)```", OPERATOR_DOC.read_text(), re.S)]
		self.assertTrue(all(b.upper().startswith(("SET", "SELECT")) for b in blocks), blocks)
		window, drafts, unbooked, doubled, unequal, failed = blocks
		with fix_disabled():  # damage the books the way the old engine did
			draft, _error = self._race("on_update")
			twice, _error = self._race("on_update")
			self.assertIsNone(self._submit(twice))
			edited, _error = self._race("on_update")
			changed = frappe.get_doc("Journal Entry", edited)
			changed.accounts[0].debit_in_account_currency = 70
			changed.accounts[1].credit_in_account_currency = 70
			changed.save(ignore_permissions=True)
			self.assertIsNone(self._submit(edited))
		empty, good = self._journal_entry(), self._journal_entry()
		for name in (empty, good):
			self.assertIsNone(self._submit(name))
		frappe.db.delete("GL Entry", {"voucher_no": empty})
		legitimate = self._legitimate_entries()
		self._old_activity_row(good)
		self._old_activity_row(empty, action_type="LLM")  # it runs after the save: no damage
		# a save that was stopped is not damaged, and query 4 must not list it
		stopped, error = self._race("on_update")
		self.assertIsNotNone(error)
		for call in self._stopped_rows:
			engine.write_activity(**call)

		# `bench mariadb` starts with these limits
		reset = "SET SESSION sql_safe_updates = DEFAULT, sql_select_limit = DEFAULT, max_join_size = DEFAULT"
		self.addCleanup(frappe.db.sql, reset)
		frappe.db.sql("SET sql_safe_updates = 1, sql_select_limit = 1000, max_join_size = 1000000")
		try:
			frappe.db.sql(window)
			limits = frappe.db.sql("SELECT @@sql_safe_updates, @@sql_select_limit, @@max_join_size")[0]
		finally:
			# not left to the cleanup: it runs after the teardown, which cannot delete under these
			frappe.db.sql(reset)
		self.assertEqual(limits[0], 1)  # the statement leaves safe updates on
		self.assertGreater(min(limits[1:]), 10**18)
		frappe.db.sql("SET @from_date = %s, @to_date = %s", (add_days(today(), -1), add_days(today(), 2)))

		def found(query: str, column: str = "voucher_no") -> set:
			ours = {draft, twice, edited, empty, good, stopped, *legitimate}
			return {row[column] for row in frappe.db.sql(query, as_dict=True)} & ours

		self.assertEqual(found(drafts), {draft})
		self.assertEqual(found(unbooked), {empty})
		self.assertEqual(found(doubled), {twice})
		self.assertEqual(found(unequal), {twice, edited, empty})
		self.assertEqual(found(failed, "target_docname"), {draft, twice, edited, good})
