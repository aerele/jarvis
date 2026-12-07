"""Jarvis Agent Template: a site template (templates design 2c, TPL-2).

A frozen, stripped copy of an agent that people on the same site can make again for
themselves. Written ONLY through ``jarvis.agents.site_templates.store`` as its owner
(``flags.from_template_store``): a save from Desk, REST, a data import or a tool is refused,
so the snapshot always passed the strip table, the allow-list and the strict portable check.
Deletes go through the store too, for good; agents made from it are never touched (copy only).
``access``, ``source_agent`` and ``lint_json`` sit on permlevel 1, which no role reads: Desk and
REST never show them (the store reads and writes them in system context, as their owner path).
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document

from jarvis.agents.site_templates import sharing, store
from jarvis.permissions import NotRenamable, has_jarvis_admin_access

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

		if not self.flags.from_template_import:
			# The shipped import also lands while custom agents are off: the rows wait for the switch.
			user_agents.require_enabled()
		if not (self.flags.from_template_store or self.flags.from_template_import):
			frappe.throw(_(STORE_ONLY), frappe.PermissionError)
		self._validate_owner()
		self._keep_id()
		store.tidy(self)
		sharing.validate_access(self)

	def on_trash(self):
		"""Only ``store.delete`` (the owner) and ``store.remove`` (a Jarvis admin) delete a
		template, and both delete it for good (F7). A Desk or REST delete would leave a
		``Deleted Document`` copy of the snapshot and its sharing, so it is refused."""
		store.refuse_tool_write()
		if not self.flags.from_template_store:
			frappe.throw(_(STORE_ONLY), frappe.PermissionError)
		user = frappe.session.user
		if self.flags.template_admin_removal:
			if not has_jarvis_admin_access(user):
				frappe.throw(_(store.REMOVE_REFUSED), frappe.PermissionError)
		elif user != self.owner:
			frappe.throw(_(sharing.NOT_FOUND), frappe.PermissionError)
		if self.origin == store.ORIGIN_AERELE:
			# A shipped template that is taken down stays down at the next migrate.
			from jarvis.agents.site_templates import shipped

			shipped.mark_removed(self.template_id)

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
		"""The id and the origin are set once, on insert. A shipped (Aerele) row changes only
		through the import (``shipped.sync_shipped``): any other save of it is refused."""
		before = self.get_doc_before_save()
		if before and before.origin == store.ORIGIN_AERELE and not self.flags.from_template_import:
			frappe.throw(_(STORE_ONLY), frappe.PermissionError)
		if before:
			self.template_id = before.template_id
			self.origin = before.origin


def get_permission_query_conditions(user=None, doctype=None) -> str:
	return sharing.query_conditions(user, doctype)


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	return sharing.has_permission(doc, ptype, user)


def get_access_query_conditions(user=None, doctype=None) -> str:
	return sharing.access_query_conditions(user, doctype)
