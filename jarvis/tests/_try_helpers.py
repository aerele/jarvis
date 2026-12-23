"""A passed try for tests about something else: a routine that acts by itself switches on only after
a try of its current version was marked right (``practice.switch_on_refusal``)."""

import json

import frappe


def pass_try(routine: str) -> None:
	"""Leave the routine as a try marked right of its current version leaves it."""
	agent, version = frappe.db.get_value("Jarvis Routine", routine, ["agent", "version"])
	raw = frappe.db.get_value("Jarvis User Agent", agent, "practice_json")
	data = json.loads(raw) if raw else {}
	items = [i for i in data.get("routines") or [] if i.get("routine") != routine]
	items.append(
		{
			"key": "",
			"routine": routine,
			"run": "TRIED",
			"verdict": "right",
			"enabled": False,
			"version": version,
		}
	)
	data["routines"] = items
	frappe.db.set_value("Jarvis User Agent", agent, "practice_json", json.dumps(data), update_modified=False)
