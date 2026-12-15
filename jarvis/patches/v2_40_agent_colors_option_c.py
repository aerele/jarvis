"""Chat revamp option C: the agent colour list changed. Blue, Green, Orange and Red are gone
(no blue, green reads as success, orange is Jarvis's colour, red reads as error), so stored
face colours move: red to Coral, orange to Sand, green to Teal, blue to Violet.

Colours are stored as #rrggbb in ``avatar_color``. Safe to run again: the old hexes no longer
match after the first run. No commit: the migrate commits.
"""

import frappe

AGENT = "Jarvis User Agent"

REMAP = {
	"#dc2626": "#f0765a",  # red -> Coral
	"#ea580c": "#b08a5a",  # orange -> Sand
	"#16a34a": "#0d9488",  # green -> Teal
	"#2563eb": "#7c3aed",  # blue -> Violet
}


def execute():
	if not frappe.db.table_exists(AGENT):
		return
	# A patch runs in system context, so get_all (no permission check) is right here.
	rows = frappe.get_all(AGENT, filters={"avatar_color": ["is", "set"]}, fields=["name", "avatar_color"])
	for row in rows:
		new = REMAP.get((row.avatar_color or "").strip().lower())
		if new:
			frappe.db.set_value(AGENT, row.name, "avatar_color", new, update_modified=False)
