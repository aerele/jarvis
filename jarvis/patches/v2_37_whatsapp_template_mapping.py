"""Guess the Send on WhatsApp mapping for templates cached before templates had one."""

import json

import frappe

from jarvis.whatsapp import mapping

TEMPLATE_DT = "Jarvis WhatsApp Template"


def execute():
	rows = frappe.get_all(
		TEMPLATE_DT, filters={"fills": ("is", "not set")}, fields=["name", "template_name", "components"]
	)
	for row in rows:
		guess = mapping.guess(row.template_name, json.loads(row.components or "[]"))
		frappe.db.set_value(
			TEMPLATE_DT,
			row.name,
			{"use_for": guess["use_for"], "fills": json.dumps(guess["fills"])},
			update_modified=False,
		)
