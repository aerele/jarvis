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
	frappe.db.sql(
		"""
		update `tabJarvis Personalise Question`
		set retired = 1
		where origin = 'From your chat patterns'
			and status in ('Unanswered', 'Ignored')
			and coalesce(retired, 0) = 0
		"""
	)
