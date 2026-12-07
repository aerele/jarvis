"""Who may see and who may change a site template (design 3a, section 7; copies stacks).

- The owner changes, shares and deletes it. Nobody else changes it (owner-only writes).
- A person it is Shared with (a User row, or a Role they hold) may read it and make an agent
  from it. Nobody else sees it, and they get the same words as for a template that does not
  exist (``NOT_FOUND``).
- Sharing with everyone on the site (a role in ``SITE_WIDE_ROLES``, or roles that reach more
  than ``MAX_AUDIENCE`` people or more than half the site's Jarvis users) needs a Jarvis admin
  (``may_share_site_wide``; OPEN 2 of the design, ASSUMED pick B).
- Principals are stored and compared by their stored name only (``resolve_access``).
- Administrator sees every template. System Manager gets no pass (as stacks and agents).

Every check reads the database fresh, as ``jarvis.agents.access`` does for agents.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, escape_html

from jarvis.agents import access as agent_access
from jarvis.permissions import JARVIS_ACCESS_ROLES, has_jarvis_admin_access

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
# F3: at most this many rows on an access list; and a list whose roles reach more than
# MAX_AUDIENCE people, or more than MAX_AUDIENCE_SHARE of the site's Jarvis users, needs a
# Jarvis admin (the SITE_WIDE_REFUSED sentence). One function decides: ``reaches_too_many``.
MAX_ACCESS_ROWS = 25
MAX_AUDIENCE = 50
MAX_AUDIENCE_SHARE = 0.5
TOO_MANY = "A template can be shared with at most {0} people and roles."
# F11: one sentence for a share target that does not exist, is disabled, has no Jarvis access
# or is never a target, so the share dialog tells nobody which of these it was.
TARGET_REFUSED = "You can share only with people and roles from the list."
ROW_FIELDS = ("name", "owner", "visibility")
# S3 review F14 (ASSUMED, an owner decision is pending): a template whose owner is disabled is
# not listed and not usable by anyone else; they get NOT_FOUND, as for a missing one. The owner
# is disabled, so their own access is moot. Set False to keep such a template shared.
HIDE_WHEN_OWNER_DISABLED = True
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
	if HIDE_WHEN_OWNER_DISABLED and not owner_active(row.get("owner")):
		return False
	return row.get("visibility") == SHARED and _in_access(row.get("name"), user)


def owner_active(owner) -> bool:
	"""F14: whether the template's owner is an enabled user (a cached read)."""
	return bool(owner) and bool(cint(frappe.get_cached_value("User", owner, "enabled")))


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


def resolve_access(current, rows) -> list[dict]:
	"""The access list a person asked for, each principal as its stored name (F1: a role or
	user id in another case or with accents is the same record to the database, so only the
	stored name is kept and compared). A principal already on the list stays; a new one must
	be a share target (``share_target``), else ``TARGET_REFUSED``, one sentence for every
	reason. Runs before the save, so Frappe's own link check never answers first."""
	if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
		frappe.throw(_("The people to share with must be a list of objects."))
	if len(rows) > MAX_ACCESS_ROWS:
		frappe.throw(_(TOO_MANY).format(MAX_ACCESS_ROWS))
	kept = {(r.principal_type, r.principal) for r in current or []}
	out = []
	for row in rows:
		kind, name = row.get("principal_type"), row.get("principal")
		if kind not in ("User", "Role") or not isinstance(name, str) or not name.strip():
			frappe.throw(_("Share with a user or a role."))
		stored = frappe.db.get_value(kind, name.strip(), "name")
		if not stored or ((kind, stored) not in kept and not share_target(kind, stored)):
			frappe.throw(_(TARGET_REFUSED), frappe.PermissionError)
		out.append({"principal_type": kind, "principal": stored})
	return out


def share_target(kind: str, name: str) -> bool:
	"""Who may be added to an access list: the people and roles
	``jarvis.agents.api_agents.search_share_targets`` offers (enabled System Users with
	Jarvis access; roles that are not disabled; never Guest, All or Administrator)."""
	if not isinstance(name, str) or name in NEVER_SHARE:
		return False
	if kind == "Role":
		role = frappe.qb.DocType("Role")
		return bool(
			frappe.qb.from_(role).select(role.name).where((role.name == name) & (role.disabled == 0)).run()
		)
	if kind != "User":
		return False
	user = frappe.qb.DocType("User")
	return bool(
		frappe.qb.from_(user)
		.select(user.name)
		.where((user.name == name) & user.name.isin(jarvis_people()))
		.run()
	)


def jarvis_people():
	"""A sub-query: the names of enabled System Users with Jarvis access (the people
	``search_share_targets`` lists). Used by the target check and by the audience count."""
	user, has_role = frappe.qb.DocType("User"), frappe.qb.DocType("Has Role")
	holders = (
		frappe.qb.from_(has_role)
		.select(has_role.parent)
		.where((has_role.parenttype == "User") & has_role.role.isin(list(JARVIS_ACCESS_ROLES)))
	)
	return (
		frappe.qb.from_(user)
		.select(user.name)
		.where((user.enabled == 1) & (user.user_type == "System User"))
		.where(user.name.notin(list(NEVER_SHARE)) & user.name.isin(holders))
	)


def reaches_too_many(roles) -> bool:
	"""F3: True when the people the ``roles`` reach together (enabled Jarvis users who hold
	any of them) are more than ``MAX_AUDIENCE`` or more than ``MAX_AUDIENCE_SHARE`` of all
	enabled Jarvis users. A role in ``SITE_WIDE_ROLES`` always does. Named people do not
	count: the row cap bounds them."""
	roles = sorted({r for r in roles or () if isinstance(r, str)})
	if not roles:
		return False
	if set(roles) & SITE_WIDE_ROLES:
		return True
	people, has_role = jarvis_people(), frappe.qb.DocType("Has Role")
	everyone = len(people.run(pluck=True))
	reached = len(
		set(
			frappe.qb.from_(has_role)
			.select(has_role.parent)
			.where((has_role.parenttype == "User") & has_role.role.isin(roles))
			.where(has_role.parent.isin(people))
			.run(pluck=True)
		)
	)
	return reached > MAX_AUDIENCE or reached > everyone * MAX_AUDIENCE_SHARE


def validate_access(doc) -> None:
	"""Controller check on ``visibility`` and the ``access`` rows (as stacks): the cap, no
	duplicate, never Guest, All or Administrator, and the audience rule (F3) when this save
	adds a role. ``store`` has already resolved every principal to its stored name; Frappe's
	link check (``Document._validate_links``) has too, before ``validate``."""
	if doc.visibility not in (PRIVATE, SHARED):
		doc.visibility = PRIVATE
	rows = doc.access or []
	if len(rows) > MAX_ACCESS_ROWS:
		frappe.throw(_(TOO_MANY).format(MAX_ACCESS_ROWS))
	before = doc.get_doc_before_save()
	kept = {(r.principal_type, r.principal) for r in (before.get("access") or [])} if before else set()
	seen, new_role = set(), False
	for row in rows:
		row.principal = (row.principal or "").strip()
		key = (row.principal_type, row.principal)
		if row.principal_type not in ("User", "Role") or not row.principal:
			frappe.throw(_("Share with a user or a role."))
		if row.principal in NEVER_SHARE:
			frappe.throw(_(TARGET_REFUSED), frappe.PermissionError)
		if key in seen:
			frappe.throw(
				_("{0} is listed twice. Remove one.").format(frappe.bold(escape_html(row.principal)))
			)
		seen.add(key)
		new_role = new_role or (row.principal_type == "Role" and key not in kept)
	# The shipped templates' import (S5) shares with Jarvis User in system context.
	if (
		new_role
		and not doc.flags.from_template_import
		and not may_share_site_wide(frappe.session.user)
		and reaches_too_many([r.principal for r in rows if r.principal_type == "Role"])
	):
		frappe.throw(_(SITE_WIDE_REFUSED), frappe.PermissionError)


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


def access_query_conditions(user=None, doctype=None) -> str:
	"""SQL for ``Jarvis Agent Template Access`` listed on its own (F2): only the rows of the
	caller's OWN templates (an access list is the owner's to see).

	Which list engine asks for this, from the Frappe 16.51 source:
	- ``frappe.get_list`` / ``frappe.client.get_list`` / ``frappe.desk.reportview`` use
	  ``frappe.model.qb_query`` and ``frappe.database.query.Engine``. For a child table with
	  ``parent_doctype`` it joins the parent and applies the PARENT's role rules and the
	  parent's hook (``add_permission_conditions``); this hook is not called there. Under it a
	  plain Jarvis User (an ``if_owner`` row) sees only their own templates' rows, and the
	  child fields sit on permlevel 1, which no role reads (a System Manager sharee gets
	  "You do not have permission to access field").
	- ``frappe.model.db_query.DatabaseQuery`` (the list engine of Frappe 15, which this app
	  also supports) keys the hook on the queried doctype, the child: this is the guard there.
	  Not checked against a v15 checkout (none on this machine)."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return (
		f"`tab{ACCESS}`.`parent` in (select `name` from `tab{TEMPLATE}` "
		f"where `owner` = {frappe.db.escape(user)})"
	)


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
