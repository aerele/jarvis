"""Retire unanswered "From your chat patterns" Personalise questions.

Chat habits are now offered as in-chat preference cards
(jarvis.learning.preference_suggest), and chat mining no longer creates inbox
questions. Leftover Unanswered / Ignored chat-pattern questions came from the
old, over-eager prompt, so they are hidden (``retired = 1``) rather than
converted. Answered ones keep their history. ``retired`` is not ``Deleted``:
Deleted means the user deleted it.
"""

import frappe

QUESTION = "Jarvis Personalise Question"


def execute():
	if not frappe.db.has_column(QUESTION, "retired"):
		return
	retire_open_chat_questions()


def retire_open_chat_questions(names: list[str] | None = None) -> None:
	"""Retire every open chat-pattern question, or only ``names`` (tests pass
	their own rows, so a test run never touches the site's real questions)."""
	filters = {
		"origin": "From your chat patterns",
		"status": ["in", ["Unanswered", "Ignored"]],
	}
	if names is not None:
		if not names:
			return
		filters["name"] = ["in", names]
	frappe.db.set_value(QUESTION, filters, "retired", 1, update_modified=False)
