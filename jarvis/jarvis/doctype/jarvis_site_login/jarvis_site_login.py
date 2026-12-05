"""Jarvis Site Login: one person's saved login for one website (RC23).

Server state. The role row is System Manager read only, and the row hook lets only the
person read their own row (System Manager gets no pass); every write is the server's own
(``jarvis.agents.site_logins``, ``ignore_permissions`` after its own check). The password
lives only in Frappe's encrypted password store: the ``secret`` column holds a fixed mask,
and no document method hands the password back (``get_password`` is refused, so
``frappe.client.get_password`` cannot read it either). The server reads it in exactly one
place, the sign-in call to the computer (``site_logins.secret_of``)."""

import frappe
from frappe import _
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Site Login"
NO_READ = "A saved password cannot be shown."


class JarvisSiteLogin(NotRenamable, Document):
	def get_password(self, fieldname="password", raise_exception=True):
		"""Refused for everyone: the password is never handed back by a document method
		(``frappe.client.get_password`` and every Desk door use this)."""
		frappe.throw(_(NO_READ), frappe.PermissionError)


def get_permission_query_conditions(user=None, doctype=None) -> str:
	"""List and report reads see the caller's own rows only, System Manager included."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return f"`tab{DOCTYPE}`.`person` = {frappe.db.escape(user)}"


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	"""Only reading, and only the person's own row. No create, write, delete, share,
	export or import through any generic door, for anyone."""
	from jarvis.permissions import person_only

	user = user or frappe.session.user
	return ptype == "read" and person_only(doc.get("person"), user)


def on_doctype_update():
	"""One row per person, website and user name. ``add_unique`` no-ops when the index is
	already there."""
	frappe.db.add_unique(DOCTYPE, ["person", "host", "username"], constraint_name="person_host_username")
