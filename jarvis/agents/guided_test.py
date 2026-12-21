"""BLD-5 (M-129 BQ1 A): the guided test of a draft agent.

The builder writes a few test questions from the interview, each with the answer the
person expects ("Asha Traders has an open dispute: no reminder"). They are kept on the
agent (``test_questions``, JSON). In the draft agent's own chat the owner asks each one
and marks the answer right or wrong; the builder reads the marks (``propose_agent`` with
``agent``) and fixes what was wrong. Machine-checked tests wait for the checker model
(M-060, M-061).

Stored form: ``[{question, expect, verdict}]``; ``verdict`` is "", "right" or "wrong".

Two kinds of row share the list. The builder's own tests (at most ``MAX_TESTS``), and the
questions the owner typed in the chat and marked (``expect`` is ``CHAT_EXPECT``, at most
``MAX_CHAT``). A typed question always takes a mark: it never competes with the builder's
tests for a slot, and a full list drops its oldest typed row.

A wrong answer is fixed in the same chat: the owner says what the agent should do instead,
and that line becomes a rule under ``CORRECTIONS`` in this agent's own instructions.
"""

from __future__ import annotations

import json
import unicodedata

import frappe
from frappe import _

MAX_TESTS = 5
# typed questions the owner marked in the chat; the oldest goes when a new one comes in
MAX_CHAT = 20
CHAT_EXPECT = "Marked in the chat"
MAX_TEXT = 300
# the section of an agent's instructions that holds the owner's corrections, one bullet each
CORRECTIONS = "## Corrections"
# the question is quoted in the rule for context, cut short
MAX_ASKED = 120
VERDICTS = ("", "right", "wrong")


def clean(value, kept=None) -> list[dict]:
	"""The test questions a save gives (``[{question, expect}]``, or a JSON string of it),
	checked and tidied. A question that stays as it was keeps its mark; a new or changed one
	starts unmarked. ``kept``: the stored list; the questions marked in the chat stay, after
	the given ones. Raises a plain sentence on a bad list."""
	items = [t for t in _as_list(value) if not (isinstance(t, dict) and t.get("expect") == CHAT_EXPECT)]
	if len(items) > MAX_TESTS:
		frappe.throw(_("Give at most {0} test questions.").format(MAX_TESTS))
	before = stored(kept)
	marks = {(t["question"], t["expect"]): t["verdict"] for t in before}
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
	return out + [t for t in before if is_chat(t) and t["question"] not in seen]


def is_chat(test: dict) -> bool:
	"""True for a question the owner typed in the chat and marked (not one of the builder's)."""
	return test.get("expect") == CHAT_EXPECT


def over_cap(value) -> bool:
	"""True when the stored list holds more of the builder's tests than ``MAX_TESTS``."""
	return sum(1 for t in stored(value) if not is_chat(t)) > MAX_TESTS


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
	"""The builder's tests as a save call carries them (no marks): ``[{question, expect}]``.
	The questions marked in the chat are not part of a save call; ``clean`` keeps them."""
	return [{"question": t["question"], "expect": t["expect"]} for t in stored(value) if not is_chat(t)]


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
	the list does not have yet is added (a question typed in the chat while trying), whatever
	the number of the builder's tests; its expected answer is ``CHAT_EXPECT``. A long question
	is kept by its first ``MAX_TEXT`` characters."""
	if verdict not in ("right", "wrong"):
		frappe.throw(_("Mark the answer right or wrong."))
	question = question_key(question)
	if not question:
		frappe.throw(_("The question is empty."))
	tests = stored(value)
	for t in tests:
		if t["question"] == question:
			t["verdict"] = verdict
			return json.dumps(tests)
	typed = [t for t in tests if is_chat(t)]
	if len(typed) >= MAX_CHAT:
		# room for the new one: the oldest typed row marked right goes, else the oldest typed row
		tests.remove(next((t for t in typed if t["verdict"] == "right"), typed[0]))
	tests.append({"question": question, "expect": CHAT_EXPECT, "verdict": verdict})
	return json.dumps(tests)


def unmark_question(value, question: str) -> str:
	"""The stored list (JSON) with the mark of ``question`` cleared, so its next answer is
	judged again. A question the list does not have changes nothing."""
	key = question_key(question)
	tests = stored(value)
	for t in tests:
		if t["question"] == key:
			t["verdict"] = ""
	return json.dumps(tests)


def with_correction(instructions: str, question: str, correction: str) -> str:
	"""``instructions`` with the owner's correction of a wrong answer added as one rule, word
	for word, at the end of the ``CORRECTIONS`` section (made at the end when there is none).
	The question is quoted in front, so the rule says when it applies. A second correction
	of the same question takes the place of the first: two rules for one question could
	disagree."""
	fix = _line(correction, _("What it should do instead"))
	if not fix:
		frappe.throw(_("Say what it should do instead."))
	asked = question_key(question)[:MAX_ASKED].rstrip().replace('"', "'")
	start = f'- Asked "{asked}": ' if asked else "- "
	rule = start + fix
	lines = (instructions or "").rstrip().splitlines()
	head = next((i for i, line in enumerate(lines) if line.strip().lower() == CORRECTIONS.lower()), None)
	if head is None:
		return "\n".join([*lines, "", CORRECTIONS, rule])
	end = next((i for i in range(head + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
	if asked:
		for i in range(head + 1, end):
			if lines[i].startswith(start):
				return "\n".join([*lines[:i], rule, *lines[i + 1 :]])
	while end > head + 1 and not lines[end - 1].strip():
		end -= 1
	return "\n".join([*lines[:end], rule, *lines[end:]])


def question_key(value) -> str:
	"""A question typed in the chat, as it is stored and matched: one clean line, cut to
	``MAX_TEXT`` characters (a long prompt is still markable). The client cuts the same way."""
	if value is not None and not isinstance(value, str):
		frappe.throw(_("{0} must be text.").format(_("The question")))
	return _clean_line(value or "")[:MAX_TEXT].rstrip()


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
	text = _clean_line(value)
	if len(text) > MAX_TEXT:
		frappe.throw(_("{0} is too long: at most {1} characters.").format(what, MAX_TEXT))
	return text


def _clean_line(value: str) -> str:
	"""``value`` on one line: control and format characters removed, spaces collapsed."""
	kept = "".join(
		" " if unicodedata.category(ch) == "Cc" else ch
		for ch in value
		if not unicodedata.category(ch).startswith(("Cf", "Cs", "Co", "Cn"))
	)
	return " ".join(kept.split())
