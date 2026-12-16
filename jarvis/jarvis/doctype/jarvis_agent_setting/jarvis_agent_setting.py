"""Jarvis Agent Setting: one setting of one user agent (design 2026-12-05 section 2, template part 6).

System Manager only at the role level. ``jarvis.agents.agent_settings`` reads and writes rows after
its own owner check, so no generic read reaches them."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Agent Setting"


class JarvisAgentSetting(NotRenamable, Document):
	pass


def on_doctype_update():
	"""One row per agent and key (also the lookup ``values_of`` runs at every routine start)."""
	import frappe

	frappe.db.add_unique(DOCTYPE, ["agent", "setting_key"], constraint_name="agent_setting_key")
