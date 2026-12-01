"""Stop Behavioural Learning findings becoming Personalise questions.

The Personalise page now shows My Preferences, plus open questions from the
organisation (admin question rules) or a reviewer; learning findings are used
while people work instead: auto-filled into chat drafts
(jarvis.learning.draft_fills) and listed for admins in the Review tab. The
per-user daily cap is set to 0 only where it is still the old default (5) or
unset: a cap an admin chose is kept. Nothing is deleted. Admin question rules
and reviewer questions are uncapped and are not touched here.
"""

import frappe
from frappe.utils import cint

OLD_DEFAULT_CAP = 5


def execute():
	current = frappe.db.get_single_value("Jarvis Settings", "personalise_daily_question_cap")
	if current in (None, "") or cint(current) == OLD_DEFAULT_CAP:
		frappe.db.set_single_value(
			"Jarvis Settings", "personalise_daily_question_cap", 0, update_modified=False
		)
