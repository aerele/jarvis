"""Who may see and who may change a site template (design 3a, section 7; copies stacks).

- The owner changes, shares and deletes it. Nobody else changes it (owner-only writes).
- A person it is Shared with (a User row, or a Role they hold) may read it and make an agent
  from it. Nobody else sees it, and they get the same words as for a template that does not
  exist (``NOT_FOUND``).
- Sharing with everyone on the site (a role in ``SITE_WIDE_ROLES``) needs a Jarvis admin
  (``may_share_site_wide``; OPEN 2 of the design, ASSUMED pick B).
- Administrator sees every template. System Manager gets no pass (as stacks and agents).

Every check reads the database fresh, as ``jarvis.agents.access`` does for agents.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, escape_html

from jarvis.agents import access as agent_access
from jarvis.permissions import has_jarvis_admin_access

TEMPLATE = "Jarvis Agent Template"
ACCESS = "Jarvis Agent Template Access"
PRIVATE = "Private"
SHARED = "Shared"
# One sentence for a template that does not exist and one the caller may not see or change,
# on every endpoint, so a person learns nothing about other people's templates.
NOT_FOUND = "This template was not found."
# Never a share target: these reach every user, or no real person.
NEVER_SHARE = frozenset({"Guest", "All", "Administrator"})
# ASSUMED (design OPEN 2, pick B): a share with one of these roles reaches about everyone on the
# site, so only a Jarvis admin (System Manager or Jarvis Admin) may add it. Change this set, or
# ``may_share_site_wide``, to flip the rule.
SITE_WIDE_ROLES = frozenset({"Jarvis User", "Desk User", "Employee", "Employee Self Service"})
SITE_WIDE_REFUSED = "Only a Jarvis admin can share a template with everyone on the site. Share it with people or a smaller role."
ROW_FIELDS = ("name", "owner", "visibility")
_READ_PTYPES = ("read", "select")


def template_row(name) -> frappe._dict | None:
	if not name or not isinstance(name, str):
		return None
	return frappe.db.get_value(TEMPLATE, name, ROW_FIELDS, as_dict=True)


def may_edit(name, user: str) -> bool:
	"""The owner only, and only a real, enabled person with Jarvis access."""
	row = template_row(name)
	return bool(row) and row.owner == user and agent_access.person_ok(user)


def may_read(name, user: str) -> bool:
	"""The owner, or a person it is shared with: may see it and make an agent from it."""
	return row_allows(template_row(name), user)


def row_allows(row, user: str) -> bool:
	"""``may_read`` on a row the caller has already read (``ROW_FIELDS``)."""
	if not row or not agent_access.person_ok(user):
		return False
	if row.get("owner") == user:
		return True
	return row.get("visibility") == SHARED and _in_access(row.get("name"), user)


def is_site_wide(principal_type: str, principal: str) -> bool:
	return principal_type == "Role" and principal in SITE_WIDE_ROLES


def may_share_site_wide(user: str) -> bool:
	"""ASSUMED (OPEN 2 B): System Manager or Jarvis Admin (Administrator too)."""
	return has_jarvis_admin_access(user)


def _in_access(name: str, user: str) -> bool:
	# system context: a child table read on a row the caller may not read; the rule above it
	# decides, and only a yes or no leaves this function.
	rows = frappe.get_all(
		ACCESS,
		filters={"parent": name, "parenttype": TEMPLATE, "parentfield": "access"},
		fields=["principal_type", "principal"],
	)
	roles = None
	for row in rows:
		if row.principal in NEVER_SHARE:
			continue
		if row.principal_type == "User" and row.principal == user:
			return True
		if row.principal_type == "Role":
			roles = roles if roles is not None else set(frappe.get_roles(user))
			if row.principal in roles:
				return True
	return False


def shared_rows(user: str, fields: list[str]) -> list:
	"""Other people's Shared templates that name ``user`` or one of their roles, oldest first.
	System context: the caller cannot read another owner's row; ``row_allows`` then decides
	each one (the person is judged once by the caller)."""
	template, child = frappe.qb.DocType(TEMPLATE), frappe.qb.DocType(ACCESS)
	roles = list(set(frappe.get_roles(user)) - NEVER_SHARE)
	named = (child.principal_type == "User") & (child.principal == user)
	if roles:
		named = named | ((child.principal_type == "Role") & child.principal.isin(roles))
	ids = (
		frappe.qb.from_(child)
		.select(child.parent)
		.where((child.parenttype == TEMPLATE) & (child.parentfield == "access") & named)
	)
	return (
		frappe.qb.from_(template)
		.select(*(template[f] for f in fields))
		.where((template.visibility == SHARED) & (template.owner != user))
		.where(template.name.isin(ids))
		.orderby(template.creation)
		.run(as_dict=True)
	)


def validate_access(doc) -> None:
	"""Controller check on ``visibility`` and the ``access`` rows (as stacks), plus the
	site-wide rule for a row that is new in this save."""
	if doc.visibility not in (PRIVATE, SHARED):
		doc.visibility = PRIVATE
	before = doc.get_doc_before_save()
	kept = {(r.principal_type, r.principal) for r in (before.get("access") or [])} if before else set()
	seen = set()
	for row in doc.access or []:
		key = (row.principal_type, (row.principal or "").strip())
		row.principal = key[1]
		if key in seen:
			frappe.throw(_("{0} is listed twice. Remove one.").format(frappe.bold(escape_html(key[1]))))
		seen.add(key)
		_validate_principal(row, is_new=key not in kept, system=bool(doc.flags.from_template_import))


def _validate_principal(row, *, is_new: bool, system: bool) -> None:
	name = row.principal
	if row.principal_type not in ("User", "Role") or not name:
		frappe.throw(_("Share with a user or a role."))
	if name in NEVER_SHARE:
		frappe.throw(
			_("A template cannot be shared with {0}.").format(frappe.bold(name)), frappe.PermissionError
		)
	if row.principal_type == "Role":
		if not frappe.db.exists("Role", name):
			frappe.throw(_("There is no role named {0}.").format(frappe.bold(escape_html(name))))
		# The shipped templates' import (S5) shares with Jarvis User in system context.
		if (
			is_new
			and not system
			and is_site_wide("Role", name)
			and not may_share_site_wide(frappe.session.user)
		):
			frappe.throw(_(SITE_WIDE_REFUSED), frappe.PermissionError)
		return
	enabled = frappe.db.get_value("User", name, "enabled")
	if enabled is None:
		frappe.throw(_("There is no user {0}.").format(frappe.bold(escape_html(name))))
	if is_new and not cint(enabled):
		frappe.throw(_("{0} is disabled and cannot be added.").format(frappe.bold(escape_html(name))))


# --------------------------------------------------------------------------- #
# permission hooks (registered in hooks.py)
# --------------------------------------------------------------------------- #
def query_conditions(user=None, doctype=None) -> str:
	"""SQL: the templates ``user`` may read. The same rule as ``has_permission``: their own,
	and, for a real person with Jarvis access, Shared ones that name them or a role of theirs."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	me = frappe.db.escape(user)
	own = f"`tab{TEMPLATE}`.`owner` = {me}"
	if not agent_access.person_ok(user):
		return f"({own})"
	table = f"`tab{ACCESS}`"
	roles = [r for r in frappe.get_roles(user) if r not in NEVER_SHARE]
	named = f"({table}.`principal_type` = 'User' and {table}.`principal` = {me})"
	if roles:
		listed = ", ".join(frappe.db.escape(r) for r in roles)
		named = f"({named} or ({table}.`principal_type` = 'Role' and {table}.`principal` in ({listed})))"
	shared = (
		f"(`tab{TEMPLATE}`.`visibility` = 'Shared' "
		f"and `tab{TEMPLATE}`.`name` in (select `parent` from {table} "
		f"where `parenttype` = '{TEMPLATE}' and `parentfield` = 'access' and {named}))"
	)
	return f"({own} or {shared})"


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	"""The owner, for every ptype (the controller still refuses a write that does not come
	through ``store``); a person it is shared with, to read only."""
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	owner = doc.get("owner")
	if ptype == "create":
		return not owner or owner == user
	if owner == user:
		return True
	if ptype not in _READ_PTYPES or not doc.get("name"):
		return False
	return row_allows(template_row(doc.get("name")), user)
