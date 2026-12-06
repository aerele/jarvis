"""Jarvis Agent Stack Version: one published version of a site stack, frozen.

An agent pins a version row, so a version never changes and stays while its stack does
(design 2g, M-126). Only the publish path makes one (``jarvis.agents.stacks.store.publish``);
any other insert, and every later save, is refused. It goes only with its stack.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document

from jarvis.agents.stacks import semver, sharing
from jarvis.permissions import NotRenamable


class JarvisAgentStackVersion(NotRenamable, Document):
	def validate(self):
		if not self.is_new():
			frappe.throw(
				_("A published stack version never changes. Publish a new version."), frappe.PermissionError
			)
		if not self.flags.from_stack_publish:
			frappe.throw(_("Stack versions are made only by Publish."), frappe.PermissionError)
		if not semver.is_version(self.version):
			frappe.throw(_("The version must look like 1.2.0."))
		if frappe.db.exists(sharing.VERSION, {"stack": self.stack, "version": self.version}):
			frappe.throw(_("Version {0} of this stack already exists.").format(self.version))

	def on_trash(self):
		if not self.flags.from_stack_delete:
			frappe.throw(
				_("A stack version goes only with its stack: an agent may still use it."),
				frappe.PermissionError,
			)


def get_permission_query_conditions(user=None, doctype=None) -> str:
	return sharing.version_query_conditions(user, doctype)


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	return sharing.version_has_permission(doc, ptype, user)
