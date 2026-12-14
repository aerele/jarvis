"""BLD-5 (M-129 BQ1 A): the guided test of a draft agent.

The builder writes a few test questions from the interview, each with the answer the
person expects ("Asha Traders has an open dispute: no reminder"). They are kept on the
agent (``test_questions``, JSON). In the draft agent's own chat the owner asks each one
and marks the answer right or wrong; the builder reads the marks (``propose_agent`` with
``agent``) and fixes what was wrong. Machine-checked tests wait for the checker model
(M-060, M-061).

Stored form: ``[{question, expect, verdict}]``; ``verdict`` is "", "right" or "wrong".
"""

from __future__ import annotations

import json
import unicodedata

import frappe
from frappe import _

MAX_TESTS = 5
MAX_TEXT = 300
VERDICTS = ("", "right", "wrong")


def clean(value, kept=None) -> list[dict]:
	"""The test questions a save gives (``[{question, expect}]``, or a JSON string of it),
	checked and tidied. A question that stays as it was keeps its mark; a new or changed one
	starts unmarked. ``kept``: the stored list. Raises a plain sentence on a bad list."""
	items = _as_list(value)
	if len(items) > MAX_TESTS:
		frappe.throw(_("Give at most {0} test questions.").format(MAX_TESTS))
	marks = {(t["question"], t["expect"]): t["verdict"] for t in stored(kept)}
	out, seen = [], set()
	for n, item in enumerate(items, start=1):
		if not isinstance(item, dict):
			frappe.throw(_("Test question {0} must have a question and the answer you expect.").format(n))
		question = _line(item.get("question"), _("Test question {0}").format(n))
		expect = _line(item.get("expect"), _("The expected answer of test question {0}").format(n))
		if not question or not expect:
			frappe.throw(_("Test question {0} needs a question and the answer you expect.").format(n))
		if question in seen:
			continue
		seen.add(question)
		out.append({"question": question, "expect": expect, "verdict": marks.get((question, expect), "")})
	return out


def stored(value) -> list[dict]:
	"""The stored list, read leniently: rows that are not a test are left out."""
	try:
		items = json.loads(value) if isinstance(value, str) and value.strip() else value
	except ValueError:
		return []
	if not isinstance(items, list):
		return []
	out = []
	for item in items:
		if (
			isinstance(item, dict)
			and isinstance(item.get("question"), str)
			and isinstance(item.get("expect"), str)
		):
			verdict = item.get("verdict") if item.get("verdict") in VERDICTS else ""
			out.append({"question": item["question"], "expect": item["expect"], "verdict": verdict})
	return out


def call_form(value) -> list[dict]:
	"""The tests as a save call carries them (no marks): ``[{question, expect}]``."""
	return [{"question": t["question"], "expect": t["expect"]} for t in stored(value)]


def mark(value, index, verdict: str) -> str:
	"""The stored list (JSON) with test ``index`` (from 0) marked ``verdict``."""
	tests = stored(value)
	try:
		index = int(index)
	except (TypeError, ValueError):
		index = -1
	if not 0 <= index < len(tests):
		frappe.throw(_("This test question was not found. Reload the page and try again."))
	if verdict not in VERDICTS:
		frappe.throw(_("Mark the answer right or wrong."))
	tests[index]["verdict"] = verdict
	return json.dumps(tests)


def mark_question(value, question: str, verdict: str) -> str:
	"""The stored list (JSON) with the answer to ``question`` marked ``verdict``. A question
	the list does not have yet is added (a question typed in the chat while trying), within
	``MAX_TESTS``; its expected answer is the plain line "Marked in the chat"."""
	if verdict not in ("right", "wrong"):
		frappe.throw(_("Mark the answer right or wrong."))
	question = _line(question, _("The question"))
	if not question:
		frappe.throw(_("The question is empty."))
	tests = stored(value)
	for t in tests:
		if t["question"] == question:
			t["verdict"] = verdict
			return json.dumps(tests)
	if len(tests) >= MAX_TESTS:
		frappe.throw(_("Give at most {0} test questions.").format(MAX_TESTS))
	tests.append({"question": question, "expect": "Marked in the chat", "verdict": verdict})
	return json.dumps(tests)


def summary(value) -> dict:
	"""``{count, right, wrong, open}`` of the stored tests."""
	tests = stored(value)
	right = sum(1 for t in tests if t["verdict"] == "right")
	wrong = sum(1 for t in tests if t["verdict"] == "wrong")
	return {"count": len(tests), "right": right, "wrong": wrong, "open": len(tests) - right - wrong}


def _as_list(value) -> list:
	if value is None or value == "":
		return []
	if isinstance(value, str):
		try:
			value = json.loads(value)
		except ValueError:
			frappe.throw(_("The test questions must be a list."))
	if not isinstance(value, list):
		frappe.throw(_("The test questions must be a list."))
	return value


def _line(value, what: str) -> str:
	"""One line of plain text, at most ``MAX_TEXT`` characters (control and format
	characters removed, spaces collapsed). Anything that is not text is refused."""
	if value is None:
		return ""
	if not isinstance(value, str):
		frappe.throw(_("{0} must be text.").format(what))
	kept = "".join(
		" " if unicodedata.category(ch) == "Cc" else ch
		for ch in value
		if not unicodedata.category(ch).startswith(("Cf", "Cs", "Co", "Cn"))
	)
	text = " ".join(kept.split())
	if len(text) > MAX_TEXT:
		frappe.throw(_("{0} is too long: at most {1} characters.").format(what, MAX_TEXT))
	return text
