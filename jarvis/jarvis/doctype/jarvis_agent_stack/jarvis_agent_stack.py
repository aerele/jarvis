"""Jarvis Agent Stack: a stack made on this site (design 2g, M-118).

Skills, short rules and ready routines a person adds to their OWN agent. Every save path
(the Stacks page, the builder, Desk, REST) goes through these checks. The rules that hold
a save are the ones that keep the row sane (names, types, sizes a database must not take);
the stack checks L1 to L9 run on every save and are stored as findings (``lint_json``):
warnings are shown, errors block Publish (``jarvis.agents.stacks.store.publish``).

Only the owner changes it. The server fields (id, status, version, copy source, checks)
keep their stored values unless the stack store writes them.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document

from jarvis.agents.stacks import sharing, store
from jarvis.permissions import NotRenamable

SERVER_FIELDS = (
	"stack_id",
	"status",
	"version",
	"latest_version",
	"has_changes",
	"forked_from",
	"cost_json",
	"lint_json",
)


class JarvisAgentStack(NotRenamable, Document):
	def before_insert(self):
		if not self.flags.from_stack_store:
			for field in SERVER_FIELDS:
				self.set(field, None)
		self.stack_id = store.new_stack_id(self.stack_name)
		self.status = sharing.DRAFT
		self.has_changes = 0

	def validate(self):
		store.refuse_tool_write()
		from jarvis.chat import user_agents

		user_agents.require_enabled()
		self._validate_owner()
		self._keep_server_fields()
		store.tidy(self)
		sharing.validate_access(self)
		store.check_into(self)
		self._mark_changed()

	def on_update(self):
		before = self.get_doc_before_save()
		if before and _share_of(before) != _share_of(self):
			from jarvis.agents.stacks import pins

			# Who may use it changed: agents that pin it are pushed again, so a person who lost
			# the share loses the stack's skills on their agent (STK-3).
			pins.on_stack_changed(self.name)

	def on_trash(self):
		store.refuse_tool_write()
		if frappe.session.user not in (self.owner, "Administrator"):
			frappe.throw(_("Only this stack's owner can delete it."), frappe.PermissionError)
		# Its versions go with it (a link would block the delete). The stack's own link to its
		# newest version goes first, or that link would block deleting the version.
		frappe.db.set_value(self.doctype, self.name, "latest_version", None, update_modified=False)
		store.delete_versions(self.name)

	def after_delete(self):
		from jarvis.agents.stacks import pins

		# Agents that pin it are pushed again without it; their pins stay and say why (STK-3).
		pins.on_stack_changed(self.name)

	def _validate_owner(self):
		owner = self.owner or frappe.session.user
		if owner in ("Administrator", "Guest"):
			frappe.throw(
				_("Sign in as your own user to make a stack. Administrator and Guest cannot own one."),
				frappe.PermissionError,
			)
		before = self.get_doc_before_save()
		if before and before.owner != self.owner:
			frappe.throw(_("A stack cannot be handed to another user."), frappe.PermissionError)
		if before and frappe.session.user != self.owner:
			frappe.throw(_("Only this stack's owner can change it."), frappe.PermissionError)

	def _keep_server_fields(self):
		before = self.get_doc_before_save()
		if self.flags.from_stack_store or not before:
			return
		for field in SERVER_FIELDS:
			self.set(field, before.get(field))

	def _mark_changed(self):
		"""A published stack whose content changes shows "Changed since publish" until the next
		Publish; agents keep the version they pinned (M-126)."""
		before = self.get_doc_before_save()
		if self.flags.from_stack_store or not before or self.status != sharing.PUBLISHED:
			return
		if store.content_signature(before) != store.content_signature(self):
			self.has_changes = 1


def _share_of(doc) -> tuple:
	return (
		doc.get("visibility"),
		tuple(sorted((r.get("principal_type"), r.get("principal")) for r in doc.get("access") or [])),
	)


def get_permission_query_conditions(user=None, doctype=None) -> str:
	return sharing.stack_query_conditions(user, doctype)


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	return sharing.stack_has_permission(doc, ptype, user)
