"""Who may see, add and edit a site stack (M-124 SQ8b: shared like agents).

- The owner edits, shares, publishes and deletes. Nobody else edits (only the owner, M-124).
- A person the stack is Shared with (a User row, or a Role they hold) may read its newest
  PUBLISHED version and add it to their own agent. A Draft, or a stack never published, is
  invisible to them. They never see the owner's working rows, only the frozen snapshot.
- Administrator sees every stack. System Manager gets no pass (as ``Jarvis User Agent``).

Every check reads the database fresh, as ``jarvis.agents.access`` does for agents.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, escape_html

from jarvis.agents import access as agent_access
from jarvis.agents.stacks import aerele

STACK = "Jarvis Agent Stack"
VERSION = "Jarvis Agent Stack Version"
ACCESS = "Jarvis Agent Stack Access"
PRIVATE = "Private"
SHARED = "Shared"
DRAFT = "Draft"
PUBLISHED = "Published"
# Never a share target: these reach every user, or no real person.
NEVER_SHARE = frozenset({"Guest", "All", "Administrator"})
ROW_FIELDS = ("name", "owner", "visibility", "status", "latest_version")
_READ_PTYPES = ("read", "select")


def stack_row(name) -> frappe._dict | None:
	if not name or not isinstance(name, str):
		return None
	if aerele.is_id(name):
		return aerele.row(name)
	return frappe.db.get_value(STACK, name, ROW_FIELDS, as_dict=True)


def may_edit(name, user: str) -> bool:
	"""The owner only, and only a real, enabled person with Jarvis access. Never an Aerele
	stack: it is read only for everyone."""
	if aerele.is_id(name):
		return False
	row = stack_row(name)
	return bool(row) and row.owner == user and agent_access.person_ok(user)


def may_use(name, user: str) -> bool:
	"""True when ``user`` may read the newest published version of the stack and add it."""
	return row_allows(stack_row(name), user)


def row_allows(row, user: str) -> bool:
	"""``may_use`` on a row the caller has already read (``ROW_FIELDS``)."""
	if not row or not row.get("latest_version") or row.get("status") != PUBLISHED:
		return False
	if not agent_access.person_ok(user):
		return False
	if aerele.is_id(row.get("name")):
		return True  # an Aerele stack is shared with every person who may use Jarvis
	if row.get("owner") == user:
		return True
	return row.get("visibility") == SHARED and _in_access(row.get("name"), user)


def _in_access(name: str, user: str) -> bool:
	# system context: a child table read on a row the caller may not read; the rule
	# above it decides, and only a yes or no leaves this function.
	rows = frappe.get_all(
		ACCESS,
		filters={"parent": name, "parenttype": STACK, "parentfield": "access"},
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


def shared_rows(user: str) -> list:
	"""Other people's Shared, Published stacks that name ``user`` or one of their roles.
	System context: the caller cannot read another owner's row; ``row_allows`` then decides
	each one (the person is judged once by the caller)."""
	stack, child = frappe.qb.DocType(STACK), frappe.qb.DocType(ACCESS)
	roles = list(set(frappe.get_roles(user)) - NEVER_SHARE)
	named = (child.principal_type == "User") & (child.principal == user)
	if roles:
		named = named | ((child.principal_type == "Role") & child.principal.isin(roles))
	ids = (
		frappe.qb.from_(child)
		.select(child.parent)
		.where((child.parenttype == STACK) & (child.parentfield == "access") & named)
	)
	return (
		frappe.qb.from_(stack)
		.select(stack.star)
		.where((stack.visibility == SHARED) & (stack.status == PUBLISHED) & (stack.owner != user))
		.where(stack.latest_version.isnotnull())
		.where(stack.name.isin(ids))
		.orderby(stack.creation)
		.run(as_dict=True)
	)


def validate_access(doc) -> None:
	"""Controller check on ``visibility`` and the ``access`` rows (as the agent's own)."""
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
		_validate_principal(row, is_new=key not in kept)


def _validate_principal(row, *, is_new: bool) -> None:
	name = row.principal
	if row.principal_type not in ("User", "Role") or not name:
		frappe.throw(_("Share with a user or a role."))
	if name in NEVER_SHARE:
		frappe.throw(
			_("A stack cannot be shared with {0}.").format(frappe.bold(name)), frappe.PermissionError
		)
	if row.principal_type == "Role":
		if not frappe.db.exists("Role", name):
			frappe.throw(_("There is no role named {0}.").format(frappe.bold(escape_html(name))))
		return
	enabled = frappe.db.get_value("User", name, "enabled")
	if enabled is None:
		frappe.throw(_("There is no user {0}.").format(frappe.bold(escape_html(name))))
	if is_new and not cint(enabled):
		frappe.throw(_("{0} is disabled and cannot be added.").format(frappe.bold(escape_html(name))))


# --------------------------------------------------------------------------- #
# permission hooks (registered in hooks.py)
# --------------------------------------------------------------------------- #
def _visible_condition(user: str) -> str:
	"""SQL: the stacks ``user`` may read: their own, and Shared Published ones that name them."""
	me = frappe.db.escape(user)
	table = f"`tab{ACCESS}`"
	roles = [r for r in frappe.get_roles(user) if r not in NEVER_SHARE]
	named = f"({table}.`principal_type` = 'User' and {table}.`principal` = {me})"
	if roles:
		listed = ", ".join(frappe.db.escape(r) for r in roles)
		named = f"({named} or ({table}.`principal_type` = 'Role' and {table}.`principal` in ({listed})))"
	shared = (
		f"(`tab{STACK}`.`visibility` = 'Shared' and `tab{STACK}`.`status` = 'Published' "
		f"and `tab{STACK}`.`name` in (select `parent` from {table} "
		f"where `parenttype` = '{STACK}' and `parentfield` = 'access' and {named}))"
	)
	return f"(`tab{STACK}`.`owner` = {me} or {shared})"


def stack_query_conditions(user=None, doctype=None) -> str:
	user = user or frappe.session.user
	return "" if user == "Administrator" else _visible_condition(user)


def version_query_conditions(user=None, doctype=None) -> str:
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return f"(`tab{VERSION}`.`stack` in (select `tab{STACK}`.`name` from `tab{STACK}` where {_visible_condition(user)}))"


def stack_has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	"""The owner, for every ptype; a person it is shared with, to read a published stack."""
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
	return row_allows(stack_row(doc.get("name")), user)


def version_has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	"""Read only: the stack's owner, or a person who may use the stack. Versions are written
	by the publish path alone (``ignore_permissions``), so no person gets any other ptype."""
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	if ptype not in _READ_PTYPES:
		return False
	row = stack_row(doc.get("stack"))
	return bool(row) and (row.owner == user or row_allows(row, user))
