"""BASE-3 output standard: fixed error words per kind, two lines in a group, the rest behind the
person's own chat.

Pure checks: they read the source for every error code, build lines and call the helpers, so they
need no agent, routine or run."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.agents import error_words, runner, telegram_buttons, telegram_groups
from jarvis.agents import telegram_layouts as layout
from jarvis.connectors import plain_errors
from jarvis.exceptions import ResultTooLargeError

AGENTS = Path(__file__).resolve().parent.parent / "agents"
STEP_CODE = re.compile(r"StepError\(\s*\"([a-z_]+)\"")
EXCEPTION_CODE = re.compile(r"\"code\":\s*\"([a-z_]+)\"")
CODE_CONSTANT = re.compile(r"^[A-Z_]+_CODES?\s*=\s*(.+)$", re.MULTILINE)


def sources() -> list[Path]:
	return [*sorted((AGENTS / "steps").glob("*.py")), AGENTS / "runner.py"]


def codes_in_source() -> set[str]:
	found: set[str] = set()
	for path in sources():
		text = path.read_text()
		found |= set(STEP_CODE.findall(text))
		found |= set(EXCEPTION_CODE.findall(text))
	return found


class TestErrorWords(FrappeTestCase):
	def test_every_step_and_exception_code_has_a_kind(self):
		codes = codes_in_source()
		self.assertGreater(len(codes), 15, codes)
		missing = sorted(c for c in codes if c not in error_words.CODE_KIND)
		self.assertEqual(missing, [], "add these codes to error_words.CODE_KIND")

	def test_the_app_step_codes_have_a_kind(self):
		from jarvis.agents.steps import app

		named = {
			app.NOT_ON_LIST_CODE,
			app.NOT_A_READ_CODE,
			app.TURNED_OFF_CODE,
			app.NOT_PICKED_CODE,
			*app.FIT_CODES,
			*app.NOT_A_READ_CODES,
		}
		for code in named:
			self.assertIn(code, error_words.CODE_KIND, code)

	def test_the_connector_failure_keys_have_a_kind(self):
		keys = {
			plain_errors.NOT_CONNECTED,
			plain_errors.SIGN_IN_ENDED,
			plain_errors.SCOPE,
			plain_errors.GOOGLE_PROJECT,
			plain_errors.BUSY,
			plain_errors.TOOL_ERROR,
		}
		for key in keys:
			self.assertIn(key, error_words.CODE_KIND, key)

	def test_the_erp_tool_codes_and_the_agent_wire_codes_have_a_kind(self):
		from jarvis.agents import steps as S
		from jarvis.chat import agent_errors

		for code in (*S._TOOL_CODES.values(), "step_failed", *agent_errors.CODES.values()):
			self.assertIn(code, error_words.CODE_KIND, code)

	def test_a_failed_erp_call_reads_fixed_words_except_a_request_the_person_can_fix(self):
		from jarvis.agents import steps as S

		def envelope(code, message):
			return {"ok": False, "error": {"code": code, "message": message}}

		secret = "Credit limit 5,000 crossed for ACME Ltd (jane@example.com)"
		for code, kind in (
			("PermissionDeniedError", error_words.DENIED),
			("RetryLaterError", error_words.UNAVAILABLE),
			("QueryTooSlowError", error_words.LIMIT),
			("structure_refused", error_words.DENIED),
			("SomethingElseError", error_words.FAILED),
		):
			err = S.tool_error(envelope(code, secret))
			self.assertEqual(err.message, error_words.sentence(kind), code)
			self.assertNotIn("ACME", err.message)
			self.assertIn("ACME", err.detail)  # kept for the Error Log
		fixable = S.tool_error(envelope("InvalidArgumentError", "Please enter Delivery Date"))
		self.assertEqual((fixable.code, fixable.message), ("invalid_input", "Please enter Delivery Date"))
		empty = S.tool_error(envelope("InvalidArgumentError", ""))
		self.assertEqual(empty.message, error_words.sentence(error_words.INVALID))

	def test_every_mapped_code_names_a_real_kind(self):
		for code, kind in error_words.CODE_KIND.items():
			self.assertIn(kind, error_words.KINDS, code)

	def test_an_unmapped_code_reads_as_failed(self):
		self.assertEqual(error_words.kind_of_code("brand_new_code"), error_words.FAILED)
		self.assertEqual(error_words.kind_of_code(None), error_words.FAILED)
		self.assertEqual(error_words.kind_of_code("not_owner"), error_words.DENIED)
		self.assertEqual(error_words.kind_of_code("too_much_data"), error_words.LIMIT)

	def test_each_kind_has_one_plain_sentence_with_a_next_step(self):
		for kind in error_words.KINDS:
			text = error_words.sentence(kind)
			self.assertTrue(text.endswith("."), text)
			self.assertNotIn("{", text)
			self.assertNotIn("\n", text)
			self.assertNotIn("—", text)
			self.assertNotIn("Error:", text)
		self.assertEqual(len({error_words.sentence(k) for k in error_words.KINDS}), len(error_words.KINDS))

	def test_a_slot_is_one_short_line_and_a_blank_one_reads_the_generic_word(self):
		self.assertEqual(
			error_words.sentence(error_words.DENIED, "Sales Orders"),
			"You do not have access to Sales Orders. Ask your admin for access.",
		)
		self.assertIn("what this step needs", error_words.sentence(error_words.DENIED))
		self.assertIn("what this step needs", error_words.sentence(error_words.DENIED, "  "))
		long = error_words.sentence(error_words.NOT_FOUND, "x" * 500)
		self.assertLess(len(long), 140)
		multi = error_words.sentence(error_words.NOT_FOUND, "a\nb")
		self.assertNotIn("\n", multi)

	def test_the_failed_sentence_is_the_runners_own_fallback(self):
		self.assertEqual(error_words.sentence(error_words.FAILED), runner.INTERNAL)
		self.assertEqual(error_words.sentence("not a kind"), runner.INTERNAL)

	def test_frappes_exceptions_read_as_their_kind(self):
		cases = [
			(frappe.PermissionError("No permission for Sales Order SO-1"), error_words.DENIED),
			(frappe.DoesNotExistError("Sales Order SO-1 not found"), error_words.NOT_FOUND),
			# a bare validation error is also a credit limit or a closed period: not "invalid"
			(frappe.ValidationError("Credit limit crossed"), error_words.FAILED),
			(frappe.MandatoryError("x"), error_words.INVALID),
			(frappe.LinkValidationError("x"), error_words.INVALID),
			(ResultTooLargeError(5000, 1000, "query"), error_words.LIMIT),
			(frappe.QueryDeadlockError(), error_words.UNAVAILABLE),
			(frappe.exceptions.TimestampMismatchError(), error_words.UNAVAILABLE),
			(RuntimeError("boom"), error_words.FAILED),
		]
		for exc, kind in cases:
			self.assertEqual(error_words.kind_of_exception(exc), kind, exc)

	def test_the_sentence_of_an_exception_never_carries_its_text(self):
		for exc in (
			frappe.PermissionError("secret@example.com SQL: select * from tabUser"),
			frappe.DoesNotExistError("Traceback (most recent call last)"),
			RuntimeError("boom"),
		):
			_kind, words = error_words.for_exception(exc)
			for leak in ("secret", "SQL", "Traceback", "boom"):
				self.assertNotIn(leak, words)

	def test_a_refused_start_reads_fixed_words_for_a_permission_or_missing_record(self):
		denied = telegram_buttons._refusal_words(frappe.PermissionError("Insufficient Permission for X"))
		self.assertEqual(denied, error_words.sentence(error_words.DENIED, "this routine"))
		gone = telegram_buttons._refusal_words(frappe.DoesNotExistError("Jarvis Routine R-1 not found"))
		self.assertEqual(gone, error_words.sentence(error_words.NOT_FOUND, "this routine"))
		self.assertNotIn("R-1", gone)
		# a refusal the runner wrote itself is already a sentence
		own = telegram_buttons._refusal_words(frappe.ValidationError("This routine is off."))
		self.assertEqual(own, "This routine is off.")


class TestGroupLines(FrappeTestCase):
	def test_a_group_gets_the_first_two_lines_and_is_told_there_is_more(self):
		lines = [layout.bold("Title"), layout.text("Finished."), layout.BLANK, layout.text("Done: 3")]
		head, more = layout.group_cut(lines)
		self.assertEqual([line.plain for line in head], ["Title", "Finished."])
		self.assertTrue(more)

	def test_two_lines_or_fewer_have_nothing_left(self):
		head, more = layout.group_cut([layout.bold("Title"), layout.BLANK, layout.text("Finished.")])
		self.assertEqual([line.plain for line in head], ["Title", "Finished."])
		self.assertFalse(more)
		head, more = layout.group_cut([layout.text("One")])
		self.assertEqual([line.plain for line in head], ["One"])
		self.assertFalse(more)
		self.assertEqual(layout.group_cut([]), ([], False))

	def test_a_long_line_is_cut_short_and_stays_bold_when_it_was(self):
		head, more = layout.group_cut([layout.bold("T" * 500), layout.text("s" * 500)])
		self.assertTrue(more)
		for line in head:
			self.assertLessEqual(len(line.plain), layout.GROUP_LINE_CHARS)
			self.assertTrue(line.plain.endswith("..."))
		self.assertTrue(head[0].html.startswith("<b>"))
		self.assertFalse(head[1].html.startswith("<b>"))

	def test_a_cut_line_is_escaped_again(self):
		head, _more = layout.group_cut([layout.text("<b>" * 200)])
		self.assertNotIn("<b>", head[0].html)

	def test_a_group_result_is_the_title_then_the_state_and_the_first_report_line(self):
		lines = layout.group_result("Overdue reminders", "Finished.", ["Done: 12 emails sent", "Skipped: 3"])
		self.assertEqual(
			[line.plain for line in lines], ["Overdue reminders", "Finished. Done: 12 emails sent"]
		)
		self.assertEqual(len(layout.group_cut(lines)[0]), 2)
		self.assertFalse(layout.group_cut(lines)[1])

	def test_a_group_result_with_no_report_is_the_state_alone(self):
		lines = layout.group_result("Overdue reminders", "Did not finish.", [])
		self.assertEqual([line.plain for line in lines], ["Overdue reminders", "Did not finish."])

	def test_a_routine_message_to_a_group_is_two_lines_and_keeps_its_return_values(self):
		row = frappe._dict(agent="A-1", routine_owner="o@example.com", deliver_to_group="G-1")
		with (
			patch("frappe.db.get_value", side_effect=[row, "-1001234567890"]),
			patch.object(telegram_groups, "routine_group_refusal", return_value=None),
			patch("jarvis.agents.telegram_out.send", return_value=7) as send,
		):
			out = telegram_groups.send_routine_message("R-1", "Routine X finished", "one\ntwo\nthree")
		self.assertEqual(out, "sent")
		sent = send.call_args.args[2]
		self.assertEqual([line.plain for line in sent], ["Routine X finished", "one"])
		self.assertEqual(send.call_args.args[1], "-1001234567890")
		self.assertEqual(len(send.call_args.args), 3)  # no keyboard: a press in a group is refused

	def test_a_routine_with_no_group_sends_nothing(self):
		row = frappe._dict(agent="A-1", routine_owner="o@example.com", deliver_to_group="")
		with patch("frappe.db.get_value", return_value=row):
			self.assertIsNone(telegram_groups.send_routine_message("R-1", "S", "t"))
