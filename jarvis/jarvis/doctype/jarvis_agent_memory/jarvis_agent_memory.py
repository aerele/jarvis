"""Jarvis Agent Memory: what one agent remembers about one person.

System Manager only at the role level. The memory API reads and writes rows with
``frappe.db`` after its own access check, so no generic read reaches them."""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Agent Memory"


class JarvisAgentMemory(NotRenamable, Document):
	def validate(self):
		"""A Desk write cannot exceed what the memory API allows (``memory.MAX_BYTES``)."""
		from jarvis.agents import memory

		size = len((self.content or "").encode("utf-8"))
		if size > memory.MAX_BYTES:
			frappe.throw(
				frappe._("Memory can be at most {0} bytes. This text is {1}.").format(memory.MAX_BYTES, size)
			)


def get_permission_query_conditions(user=None, doctype=None) -> str:
	"""List and report reads see the caller's own rows only, System Manager
	included, so one person never lists a colleague's memory."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return f"`tab{DOCTYPE}`.`user` = {frappe.db.escape(user)}"


def on_doctype_update():
	"""One memory row per agent and person. Frappe runs this when the DocType is
	synced, a new site's first sync included. ``add_unique`` no-ops when the index
	is already there."""
	frappe.db.add_unique(DOCTYPE, ["agent", "user"], constraint_name="agent_user")


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	"""Own rows only, every ptype; System Manager included (Administrator exempt)."""
	from jarvis.permissions import person_only

	return person_only(doc.get("user"), user)
