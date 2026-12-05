"""Jarvis Channel Link: which person a channel sender is, per agent bot.

System Manager only at the role level. The channel API reads and writes rows with
``frappe.db`` after its own access check, so no generic read reaches them."""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Channel Link"


class JarvisChannelLink(NotRenamable, Document):
	def on_update(self):
		"""A Desk edit (a status set to revoked included) cuts the sender off at once."""
		from jarvis.agents import channels

		channels.on_link_change(self)

	def on_trash(self):
		from jarvis.agents import channels

		channels.on_link_change(self)


def get_permission_query_conditions(user=None, doctype=None) -> str:
	"""List and report reads see the caller's own links only, System Manager included."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return f"`tab{DOCTYPE}`.`user` = {frappe.db.escape(user)}"


def on_doctype_update():
	"""One link per sender of one bot. Frappe runs this when the DocType is synced,
	a new site's first sync included. ``add_unique`` no-ops when the index is
	already there."""
	frappe.db.add_unique(
		DOCTYPE, ["channel", "account", "sender_id"], constraint_name="channel_account_sender"
	)


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	"""Own rows only, every ptype; System Manager included (Administrator exempt)."""
	from jarvis.permissions import person_only

	return person_only(doc.get("user"), user)
