"""Jarvis Agent Template: a site template (templates design 2c, TPL-2).

A frozen, stripped copy of an agent that people on the same site can make again for
themselves. Written ONLY through ``jarvis.agents.site_templates.store`` as its owner
(``flags.from_template_store``): a save from Desk, REST, a data import or a tool is refused,
so the snapshot always passed the strip table, the allow-list and the strict portable check.
The owner may delete it from Desk too; agents made from it are never touched (copy only).
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document

from jarvis.agents.site_templates import sharing, store
from jarvis.permissions import NotRenamable

STORE_ONLY = "Templates can only be changed on the Agents page."


class JarvisAgentTemplate(NotRenamable, Document):
	def before_insert(self):
		if not self.flags.from_template_import:
			# Only the shipped templates' import (S5) writes an ``aerele.`` id or origin.
			self.origin = store.ORIGIN_SITE
			self.template_id = store.new_template_id(self.template_name)
		self.made_count = 0

	def validate(self):
		store.refuse_tool_write()
		from jarvis.chat import user_agents

		user_agents.require_enabled()
		if not (self.flags.from_template_store or self.flags.from_template_import):
			frappe.throw(_(STORE_ONLY), frappe.PermissionError)
		self._validate_owner()
		self._keep_id()
		store.tidy(self)
		sharing.validate_access(self)

	def on_trash(self):
		store.refuse_tool_write()
		if frappe.session.user not in (self.owner, "Administrator"):
			frappe.throw(_(sharing.NOT_FOUND), frappe.PermissionError)

	def _validate_owner(self):
		owner = self.owner or frappe.session.user
		if owner in ("Administrator", "Guest") and not self.flags.from_template_import:
			frappe.throw(
				_("Sign in as your own user to make a template. Administrator and Guest cannot own one."),
				frappe.PermissionError,
			)
		before = self.get_doc_before_save()
		if before and before.owner != self.owner:
			frappe.throw(_("A template cannot be handed to another user."), frappe.PermissionError)
		if before and frappe.session.user != self.owner and not self.flags.from_template_import:
			frappe.throw(_(sharing.NOT_FOUND), frappe.PermissionError)

	def _keep_id(self):
		"""The id and the origin are set once, on insert."""
		before = self.get_doc_before_save()
		if before:
			self.template_id = before.template_id
			self.origin = before.origin


def get_permission_query_conditions(user=None, doctype=None) -> str:
	return sharing.query_conditions(user, doctype)


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	return sharing.has_permission(doc, ptype, user)
