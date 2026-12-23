"""A try marked right now counts only for the routine version that was tried. A mark made before
that (a practice run marked right, with no version kept) is stamped with the routine's version of
today, so it still lets the routine switch on, and a later change of what the routine does voids it
like any other mark. Safe to run again: a stamped mark is left alone. No commit: the migrate commits.
"""

import json

import frappe

AGENT = "Jarvis User Agent"
ROUTINE = "Jarvis Routine"


def execute():
	if not frappe.db.table_exists(AGENT) or not frappe.db.has_column(AGENT, "practice_json"):
		return
	# A patch runs in system context, so get_all (no permission check) is right here.
	rows = frappe.get_all(
		AGENT, filters={"practice_json": ["like", '%"right"%']}, fields=["name", "practice_json"]
	)
	loaded = {}
	for row in rows:
		try:
			data = json.loads(row.practice_json or "{}")
		except ValueError:
			continue
		items = data.get("routines") if isinstance(data, dict) else None
		if isinstance(items, list):
			loaded[row.name] = (data, items)
	names = {
		i["routine"]
		for _data, items in loaded.values()
		for i in items
		if isinstance(i, dict)
		and i.get("routine")
		and i.get("verdict") == "right"
		and i.get("version") is None
	}
	if not names:
		return
	versions = dict(
		frappe.get_all(
			ROUTINE, filters={"name": ["in", list(names)]}, fields=["name", "version"], as_list=True
		)
	)
	for agent, (data, items) in loaded.items():
		stamped = False
		for i in items:
			if isinstance(i, dict) and i.get("routine") in versions and i.get("version") is None:
				if i.get("verdict") == "right":
					i["version"] = int(versions[i["routine"]] or 1)
					stamped = True
		if stamped:
			frappe.db.set_value(AGENT, agent, "practice_json", json.dumps(data), update_modified=False)
