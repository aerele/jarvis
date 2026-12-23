"""SPA-facing CRUD + apply for customer-authored custom skills.

The SPA (``/jarvis`` Skills settings tab) calls these whitelisted methods to
manage ``Jarvis Custom Skill`` rows (owner-scoped) and to APPLY them to the
running container. Apply is explicit (a button), not on every save: each apply
restarts the container (the only way agent re-scans ``workspace/skills``),
so reconciling all skills in one push avoids a restart storm.

The apply path mirrors ``JarvisSettings.on_update`` / ``_enqueued_sync_via_admin``
(jarvis/jarvis/doctype/jarvis_settings/jarvis_settings.py): mark a pending status
synchronously, enqueue a deduped redis-locked worker that calls the admin app,
and flip the status to a terminal ``ok ...`` / ``failed: ...`` the SPA polls.
"""

import contextlib
import time

import frappe
from frappe import _
from frappe.query_builder.functions import Coalesce, Count
from pypika.terms import Criterion

from jarvis.chat import list_filters, skill_permissions, skill_reviewer_edit
from jarvis.chat.custom_skills import (
	MANAGED_OWNER,
	MAX_SKILLS_PER_PUSH,
	build_push_payload,
	project_org_promotion_push,
	push_is_over_cap,
	pushable_org_skill_count,
	role_scoped_skill_rows,
)
from jarvis.chat.wiki_permissions import refuse_jarvis_app_roles
from jarvis.permissions import has_jarvis_admin_access, refuse_in_tool_dispatch, require_jarvis_user

SKILL = "Jarvis Custom Skill"
_SETTINGS = "Jarvis Settings"
_PUSH_JOB_ID = "jarvis_custom_skills_push"
_LOCK_NAME = "jarvis_custom_skills_push"
# The catalog-wide serializer shared with decide_skill_promotion (SR4-2 / R3-SP-3):
# the Org push budget is a catalog-wide resource, so every write that changes shared
# push-eligibility takes the SAME lock the approval holds through commit.
_CATALOG_LOCK = "skillpromo:org-catalog"


@contextlib.contextmanager
def _catalog_lock():
	"""Serialize a shared-catalog-eligibility-changing write with promotion approvals
	on the SAME catalog-wide lock ``decide_skill_promotion`` holds through commit
	(SR4-2). A shared (Role/Org) create, a rename or an enable/disable moves the push
	budget, so it must not commit between an approval's under-lock budget projection
	and that approval's publication. Held THROUGH the caller's commit. These are
	low-frequency reviewer / admin / insight-apply writes, so a short block is fine."""
	from jarvis._redis_lock import redis_lock

	with redis_lock(_CATALOG_LOCK, timeout_s=60, blocking_timeout_s=15.0) as acquired:
		if not acquired:
			frappe.throw(_("The shared skill catalog is busy right now; try again in a moment."))
		yield


# --------------------------------------------------------------------------- #
# CRUD (owner-scoped; frappe.get_doc enforces if_owner on read/write/delete)
# --------------------------------------------------------------------------- #
SHARE = "Jarvis Custom Skill Share"


def _full_name(user: str) -> str:
	return frappe.db.get_value("User", user, "full_name") or user


def _require_skill_owner(doc, action: str = "modify") -> None:
	"""Raise a CLEAR PermissionError unless the caller owns the skill (or is a
	System Manager / Administrator — matching skill_permissions.has_skill_permission
	write rule). The ORM hook denies a non-owner write anyway, but the framework's
	generic message is opaque; the user-facing SPA write endpoints surface this
	instead (security review PART 2 TASK E1)."""
	me = frappe.session.user
	if me == "Administrator" or (doc.get("owner") or "") == me:
		return
	if "System Manager" in frappe.get_roles(me):
		return
	frappe.throw(
		_("This skill belongs to someone else. Only the skill owner can {0} it.").format(action),
		frappe.PermissionError,
	)


def _require_skill_editor(doc, action: str = "edit") -> str:
	"""``"owner"`` for the skill's owner, ``"reviewer"`` for a skill reviewer on a
	shared (Role/company) skill they do not own; anyone else is refused with a clear
	PermissionError. The reviewer branch refuses tool calls, private and learned
	skills (``skill_reviewer_edit.require_editor``). Delete stays owner-only
	(``_require_skill_owner``)."""
	return skill_reviewer_edit.require_editor(doc, action)


def _skill_names_shared_with(user: str) -> list[str]:
	"""Skill row-names shared with ``user`` (child-table lookup, perm-free)."""
	return [
		r.parent
		for r in frappe.get_all(SHARE, filters={"user": user, "parenttype": SKILL}, fields=["parent"])
	]


def _file_box_cols(*fields: str) -> list[str]:
	"""File Box's skill columns among ``fields``, once migrated (code may be served
	ahead of migrate)."""
	meta = frappe.get_meta(SKILL)
	return [f for f in fields if meta.has_field(f)]


def _hold_cols() -> list[str]:
	"""The admin hold's two columns, once migrated (code may be served ahead of migrate)."""
	from jarvis.jarvis.doctype.jarvis_custom_skill import jarvis_custom_skill as skill_doctype

	if not skill_doctype.hold_fields_exist():
		return []
	return [skill_doctype.HOLD_FIELD, skill_doctype.HOLD_REASON_FIELD]


def _set_hold(row, mine: bool) -> None:
	"""The hold as the skill APIs show it, in place: 0 / "" when not held or before the
	migrate. The reason is the admin's word to the owner, so only the owner reads it."""
	held = frappe.utils.cint(row.get("admin_hold"))
	row["admin_hold"] = held
	row["admin_hold_reason"] = (row.get("admin_hold_reason") or "") if held and mine else ""


def _shared_fields() -> list[str]:
	# ``use_in_file_box``: the File Box pin picker offers only skills File Box may use.
	return [
		"name",
		"skill_name",
		"description",
		"user_invocable",
		"enabled",
		*_file_box_cols("use_in_file_box"),
		"owner",
		"modified",
	]


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_custom_skills() -> list[dict]:
	"""The current user's own skills PLUS skills shared with them (read-only).

	Own rows carry ``mine=1`` + ``shared_count``; shared-with-me rows carry
	``mine=0`` + ``shared_by`` (owner's name) and only when ``enabled`` (a draft
	the owner shared is not surfaced to recipients)."""
	me = frappe.session.user
	own = frappe.get_all(
		SKILL,
		filters={"owner": me},
		fields=[
			"name",
			"skill_name",
			"description",
			"user_invocable",
			"enabled",
			*_file_box_cols("use_in_file_box"),
			"modified",
			*_hold_cols(),
		],
		order_by="skill_name asc",
	)
	# One grouped query for ALL own rows' share counts (was an N+1 count per
	# skill — 123 queries at 121 skills, on every ChatView mount).
	share_counts: dict = {}
	own_names = [s["name"] for s in own]
	if own_names:
		for x in frappe.db.sql(
			"""SELECT parent, COUNT(*) n FROM `tabJarvis Custom Skill Share`
			WHERE parent IN %(names)s GROUP BY parent""",
			{"names": tuple(own_names)},
			as_dict=True,
		):
			share_counts[x.parent] = x.n
	for s in own:
		s["mine"] = 1
		s["shared_count"] = share_counts.get(s["name"], 0)
		_set_hold(s, mine=True)

	shared_names = _skill_names_shared_with(me)
	shared = []
	if shared_names:
		rows = frappe.get_all(
			SKILL,
			filters={"name": ["in", shared_names], "enabled": 1},
			fields=_shared_fields(),
			order_by="skill_name asc",
		)
		for s in rows:
			s["mine"] = 0
			_set_hold(s, mine=False)  # shared rows are enabled, so never held
			shared.append(s)

	# #628: Role-promoted skills. Invocation already accepted these (#477 / #478 via
	# PR #619) but discovery did not, so `/slug` fired while the composer dropdown
	# never listed it. The feature therefore only worked for someone who already knew
	# the slug existed, which is the opposite of what promoting a skill to a Role is
	# for. Same match the invocation path uses, read from one shared helper so the two
	# cannot drift apart again.
	seen = {s["name"] for s in own} | {s["name"] for s in shared}
	role_rows = [
		r
		for r in role_scoped_skill_rows(
			me,
			_shared_fields(),
		)
		if r["name"] not in seen
	]
	via_role = []
	for s in role_rows:
		s["mine"] = 0
		_set_hold(s, mine=False)
		# ``via_role`` lets the composer label these differently from a person-to-person
		# share: nobody shared it with this user, their ROLE grants it, and revoking the
		# role removes it. ``shared_by`` is still populated so a client that does not know
		# the flag renders an author rather than a blank.
		s["via_role"] = 1
		via_role.append(s)

	# ONE display-name query for every not-mine row, shared and role-granted alike.
	# These were two near-identical User lookups; a third source of borrowed rows would
	# have been a third copy, and nothing enforced looking names up the same way.
	_attach_shared_by(shared + via_role)
	return own + shared + via_role


def _attach_shared_by(rows: list) -> None:
	"""Replace each row's ``owner`` with a human ``shared_by`` label, in place.

	One query for all of them. Falls back to the raw owner id, then to a literal, so a
	row whose owner is empty (a legacy row minted by a script) still renders something
	identifiable instead of a blank author."""
	if not rows:
		return
	owners = {r.get("owner") for r in rows if r.get("owner")}
	full_names = (
		{
			u.name: u.full_name
			for u in frappe.get_all(
				"User", filters={"name": ["in", list(owners)]}, fields=["name", "full_name"]
			)
		}
		if owners
		else {}
	)
	for r in rows:
		owner = r.pop("owner", None)
		r["shared_by"] = full_names.get(owner) or owner or _("Unknown")


# --------------------------------------------------------------------------- #
# Paginated list (frozen envelope) — chat-features-page-migration-design §2.2.
# ADDITIVE: list_custom_skills (above) STAYS for the composer "/" autocomplete.
# --------------------------------------------------------------------------- #
_SKILLS_SORTABLE = {
	"skill_name": "skill_name",
	"modified": "modified",
	"creation": "creation",
	"enabled": "enabled",
}
_SKILLS_FILTERS = {"scope", "enabled", "user_invocable"}


# C08-5: ``_lk`` / ``_clamp_page`` / ``_bool01`` / ``_load_filters`` /
# ``_order_by`` were copied into six list modules and had begun to drift. The
# canonical implementations now live in ``jarvis.chat.list_filters``; these
# private names stay bound for this module's own readers.
_lk = list_filters.escape_like
_clamp_page = list_filters.clamp_page
_bool01 = list_filters.bool01
_load_filters = list_filters.load_legacy_filters
_order_by = list_filters.order_by


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
@list_filters.filter_errors_to_envelope
def list_custom_skills_page(
	search: str = "",
	filters: str | dict | None = None,
	filters_v2: str | list | None = None,
	sort_field: str = "",
	sort_dir: str = "",
	start: int = 0,
	page_length: int = 20,
) -> dict:
	"""Owner-scoped + shared-with-me skills, server-side search/filter/sort/paginate.

	Visibility parity with ``list_custom_skills``: own rows (any state) UNION
	shared-with-me rows (``enabled=1`` only) — expressed in ONE owner-scoped SQL
	WHERE so ``page_length``/``start`` slice the real result set (never a
	post-filtered page). Envelope: ``{rows, total, has_more, start, page_length}``.

	``filters_v2`` (plan 08 §6.2) is ADDITIVE: the canonical clause list, validated
	and compiled against this caller's schema by ``jarvis.chat.list_filters``.
	Legacy ``filters`` keeps working unchanged for the compatibility window. The
	own/shared scope predicate below is server-authored and stays on the query
	object's server side, so a user clause is ANDed INSIDE it and can never widen
	it (C08-5).
	"""
	me = frappe.session.user
	start, pl = _clamp_page(start, page_length)
	f = _load_filters(filters, _SKILLS_FILTERS)
	shared = tuple(_skill_names_shared_with(me))

	q = list_filters.new_query("skills")

	scope = f.get("scope")
	if scope is not None and scope not in ("mine", "shared"):
		frappe.throw(_("Invalid scope filter."))
	# The shared-name IN list is SERVER-authored (it is this user's DocShare-like
	# grant set, not request input), so the §9 client cap on `in` values does not
	# apply to it — C08-5.
	if scope == "mine":
		q.server_condition("owner = %(me)s", me=me)
	elif scope == "shared":
		if not shared:
			q.server_condition("1=0")
		else:
			q.server_condition("(name IN %(shared)s AND enabled = 1)", shared=shared)
	else:  # both
		if shared:
			q.server_condition(
				"(owner = %(me)s OR (name IN %(shared)s AND enabled = 1))", me=me, shared=shared
			)
		else:
			q.server_condition("owner = %(me)s", me=me)

	if search:
		q.server_condition("(skill_name LIKE %(q)s OR description LIKE %(q)s)", q=f"%{_lk(search)}%")
	if "enabled" in f:
		q.server_condition("enabled = %(enabled)s", enabled=_bool01(f["enabled"]))
	if "user_invocable" in f:
		q.server_condition("user_invocable = %(user_invocable)s", user_invocable=_bool01(f["user_invocable"]))

	q.apply(filters_v2)
	where = q.where()
	params = q.params({"start": start, "page_length": pl})
	order = _order_by(sort_field, sort_dir, _SKILLS_SORTABLE, "skill_name", "asc")

	total = list_filters.bounded_sql(f"SELECT COUNT(*) FROM `tabJarvis Custom Skill` WHERE {where}", params)[
		0
	][0]
	file_box = "".join(
		f", {c}" for c in [*_file_box_cols("use_in_file_box", "file_box_creates"), *_hold_cols()]
	)
	rows = list_filters.bounded_sql(
		f"""SELECT name, skill_name, description, user_invocable, enabled, modified, owner,
			ifnull(scope, 'Org') AS scope{file_box}
		FROM `tabJarvis Custom Skill`
		WHERE {where}
		ORDER BY {order}
		LIMIT %(page_length)s OFFSET %(start)s""",
		params,
		as_dict=True,
	)

	# One grouped child query for share counts over THIS page's own rows.
	my_names = [r.name for r in rows if r.owner == me]
	share_counts: dict = {}
	if my_names:
		for x in frappe.db.sql(
			"""SELECT parent, COUNT(*) n FROM `tabJarvis Custom Skill Share`
			WHERE parent IN %(names)s GROUP BY parent""",
			{"names": tuple(my_names)},
			as_dict=True,
		):
			share_counts[x.parent] = x.n
	for r in rows:
		mine = 1 if r.owner == me else 0
		r["mine"] = mine
		r["shared_by"] = "" if mine else _full_name(r.owner)
		r["shared_count"] = share_counts.get(r.name, 0) if mine else 0
		_set_hold(r, mine=bool(mine))
		r.pop("owner", None)

	return {
		"rows": rows,
		"total": total,
		"has_more": start + len(rows) < total,
		"start": start,
		"page_length": pl,
		# Additive: what an admin did to the caller's skills (a delete leaves no row).
		"notices": _owner_notices(me, start),
	}


# How many admin notices the Skills list shows at once.
_NOTICES_MAX = 5


def _owner_notices(me: str, start: int) -> list[dict]:
	"""The admin notices, on the first page only. A failed read is logged and shows
	none: the notices must never break the Skills list."""
	if start:
		return []
	from jarvis.chat import skills_admin

	try:
		return skills_admin.owner_notices(me, _NOTICES_MAX)
	except Exception:
		frappe.log_error(
			title="jarvis.chat.custom_skills_api.owner_notices_failed", message=frappe.get_traceback()
		)
		return []


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def dismiss_skill_notices(names: str | list | None = None) -> dict:
	"""Mark the caller's admin notices about their skills read: those named, or all of
	them when ``names`` is omitted (an empty list marks none). Another user's
	notification, or one of another kind, is never
	touched: the filter is the caller's own and the kind's own."""
	from jarvis.chat import skills_admin

	refuse_in_tool_dispatch()
	refused = _("Notices must be a list of names.")
	try:
		raw = frappe.parse_json(names) if isinstance(names, str) and names.strip() else names
	except ValueError:
		frappe.throw(refused, frappe.ValidationError)
	if raw is not None and not isinstance(raw, list):
		frappe.throw(refused, frappe.ValidationError)
	if raw and not all(isinstance(n, str) and n for n in raw):
		frappe.throw(refused, frappe.ValidationError)
	return {"ok": True, "dismissed": skills_admin.dismiss_notices(frappe.session.user, raw)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_custom_skill(name: str) -> dict:
	"""Return one skill incl. the full markdown instructions. Readable by the owner,
	a user it's shared with, or a skill reviewer when it is a Role or company skill
	(5c: a reviewer may read one outside their own roles). ``is_owner`` drives the
	owner's affordances (promote, delete, shares); ``can_edit`` the form: the owner,
	or a reviewer on a shared skill that is not learned. Who it is edited for, its
	roles and the roles it may be given go to an editor only, not to a recipient."""
	from jarvis.chat import skills_admin
	from jarvis.permissions import is_skill_reviewer

	doc = _skill_row(name)
	me = frappe.session.user
	is_owner = doc.owner == me
	reviewer = not is_owner and skills_admin.is_shared(doc) and is_skill_reviewer(me)
	if not (is_owner or reviewer or frappe.db.exists(SHARE, {"parent": doc.name, "user": me})):
		frappe.throw(
			_("This skill belongs to someone else. Ask the skill owner to share it with you."),
			frappe.PermissionError,
		)
	reviewer_edits = reviewer and not skills_admin.is_learned(doc)
	can_edit = is_owner or reviewer_edits
	# ``scope`` / ``target_role`` / ``managed_by_learning`` let the SPA gate the
	# "Request promotion…" affordance (owner + User-scope + not learned) and show
	# the current scope on the promotion status chip - the requester UI can't
	# reason about promotion without them. Read-only, still gated by the access
	# check above (Skills-area promotion surfacing).
	scope = (doc.scope or "Org") or "Org"
	if scope == "Personal":
		scope = "User"
	return {
		"name": doc.name,
		"skill_name": doc.skill_name,
		"description": doc.description,
		"instructions": doc.instructions,
		"user_invocable": int(doc.user_invocable or 0),
		"enabled": int(doc.enabled or 0),
		"modified": str(doc.modified or ""),
		"mine": int(is_owner),
		"is_owner": is_owner,
		"can_edit": can_edit,
		"shared_by": "" if is_owner else _full_name(doc.owner),
		# Whose skill a reviewer edits: for a published copy, its author's.
		"owner_name": (_full_name(skills_admin.lineage_author(doc) or doc.owner) if reviewer_edits else ""),
		"scope": scope,
		"target_role": doc.get("target_role") or "",
		"allowed_roles": _allowed_roles(doc.name) if can_edit else [],
		# The roles the form's picker offers (the server checks the same rule).
		"role_options": (
			skill_reviewer_edit.targetable_roles(reviewer_edits) if can_edit and scope == "Role" else []
		),
		"managed_by_learning": int(doc.get("managed_by_learning") or 0),
		# "Approve & run" arming (skill approve-and-run, D-CONTROL): the current
		# state so the editor can show the toggle, plus whether THIS viewer may
		# ENABLE it. Enabling is Jarvis Admin / System Manager only (the doctype's
		# _guard_allow_approve_run_enable is the real gate); disabling is free for
		# the owner (the toggle IS the kill switch). ``can_arm`` only drives the
		# UI's disable state - the server guard, not this flag, is authoritative.
		"allow_approve_run": int(doc.get("allow_approve_run") or 0),
		"can_arm": int(has_jarvis_admin_access(me)),
		"use_in_file_box": int(doc.get("use_in_file_box") or 0),
		"file_box_creates": doc.get("file_box_creates") or "",
		**_hold_of(doc, is_owner),
	}


def _skill_row(name: str) -> frappe._dict:
	"""The columns ``get_custom_skill`` shows (File Box and hold ones once migrated)."""
	fields = [
		"name",
		"owner",
		"skill_name",
		"description",
		"instructions",
		"user_invocable",
		"enabled",
		"modified",
		"scope",
		"target_role",
		"managed_by_learning",
		"allow_approve_run",
		"source_skill",
		*_file_box_cols("use_in_file_box", "file_box_creates"),
		*_hold_cols(),
	]
	row = frappe.db.get_value(SKILL, {"name": name}, fields, as_dict=True)
	if not row:
		frappe.throw(
			_("This skill was deleted. Go back to the list and pick another."), frappe.DoesNotExistError
		)
	return row


def _allowed_roles(name: str) -> list[str]:
	"""The skill's roles in order. Read after the caller's access check."""
	ar = frappe.qb.DocType("Jarvis Custom Skill Allowed Role")
	return (
		frappe.qb.from_(ar)
		.select(ar.role)
		.where((ar.parent == name) & (ar.parenttype == SKILL))
		.orderby(ar.idx)
		.run(pluck=True)
	)


def _hold_of(doc, mine: bool) -> dict:
	row = {"admin_hold": doc.get("admin_hold"), "admin_hold_reason": doc.get("admin_hold_reason")}
	_set_hold(row, mine)
	return row


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def create_custom_skill(
	skill_name: str,
	description: str,
	instructions: str,
	user_invocable: int = 1,
	enabled: int = 1,
	use_in_file_box: int = 1,
	file_box_creates: str | None = None,
) -> dict:
	"""Create a skill. Validation (slug/caps, the File Box target) runs in the
	doctype's validate()."""
	return _create_custom_skill_impl(
		skill_name,
		description,
		instructions,
		user_invocable,
		enabled,
		use_in_file_box=use_in_file_box,
		file_box_creates=file_box_creates,
	)


def _create_custom_skill_impl(
	skill_name: str,
	description: str,
	instructions: str,
	user_invocable: int = 1,
	enabled: int = 1,
	scope: str | None = None,
	ignore_permissions: bool = False,
	use_in_file_box: int = 1,
	file_box_creates: str | None = None,
) -> dict:
	"""Undecorated core of :func:`create_custom_skill`. Split out so a trusted
	server caller already authorized by its own gate can create a skill without
	re-tripping the ``@require_jarvis_user`` HTTP gate on the wrapper: the reviewer
	insight-apply path (``learned_api._apply_create_target``) is gated on
	``_REVIEWER_ROLES``, which admits a Jarvis Skill Reviewer / Jarvis Admin who
	holds neither Jarvis User nor System Manager.

	``scope`` is only accepted from trusted server callers (the reviewer
	insight-apply passes ``scope="Org"``); a blank scope defaults to User
	(private-first — security review PART 2 TASK 10). ``ignore_permissions``
	skips the doctype create-perm check for reviewer callers who may lack the
	Jarvis User role that the doctype now requires (the controller's own scope
	guard still runs and admits them as reviewers)."""
	fields = {
		"doctype": SKILL,
		"skill_name": skill_name,
		"description": description,
		"instructions": instructions,
		"user_invocable": int(user_invocable or 0),
		"enabled": int(enabled or 0),
		"use_in_file_box": int(use_in_file_box or 0),
		"file_box_creates": file_box_creates or None,
	}
	if scope:
		fields["scope"] = scope
	doc = frappe.get_doc(fields)
	# SR4-2: a shared (Role/Org) create moves the push budget - the direct-Org create
	# AND the reviewer insight-apply create (scope="Org") both land here - so serialize
	# it with promotion approvals on the catalog-wide lock, held THROUGH commit, so it
	# can never commit between an approval's under-lock projection and its publication.
	# A private (User) create touches no shared budget, so it stays lock-free.
	if (scope or "").strip() in ("Role", "Org"):
		with _catalog_lock():
			doc.insert(ignore_permissions=bool(ignore_permissions))
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- durable before catalog lock release
	else:
		doc.insert(ignore_permissions=bool(ignore_permissions))
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- each skill durable in batch ingest
	return {"ok": True, "data": {"name": doc.name, "skill_name": doc.skill_name}}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def update_custom_skill(
	name: str,
	skill_name: str | None = None,
	description: str | None = None,
	instructions: str | None = None,
	user_invocable: int | None = None,
	enabled: int | None = None,
	allow_approve_run: int | None = None,
	use_in_file_box: int | None = None,
	file_box_creates: str | None = None,
	allowed_roles: str | list | None = None,
) -> dict:
	"""Update provided fields of a skill: its owner, or a skill reviewer on a shared
	(Role/company) skill they do not own (5c, ``_require_skill_editor``).
	``file_box_creates=""`` clears the File Box target; the doctype validates it, and
	review-gates it and ``use_in_file_box`` 0 -> 1 on a Role/Org skill
	(``_guard_content_change``). ``allowed_roles`` replaces a Role skill's roles
	(``skill_reviewer_edit.set_allowed_roles``).

	``allow_approve_run`` (the "Approve & run" arm) is owner-gated, but ENABLING it
	(0 -> 1) additionally requires a Jarvis Admin / System Manager role - enforced by
	the doctype's ``_guard_allow_approve_run_enable`` in ``validate()`` (called by
	``save`` below), never here, so the one gate can't drift. Disabling (1 -> 0) is
	free for the owner: the toggle is the kill switch. A reviewer may change neither
	it nor the name; each reviewer edit is recorded and the author is told."""
	from jarvis.chat import skills_admin

	doc = frappe.get_doc(SKILL, name)
	reviewer = _require_skill_editor(doc, "edit") == skill_reviewer_edit.REVIEWER
	if reviewer:
		skill_reviewer_edit.refuse_fields(doc, skill_name=skill_name, allow_approve_run=allow_approve_run)
		before = skill_reviewer_edit.snapshot(doc)
	if skill_name is not None:
		doc.skill_name = skill_name
	if description is not None:
		doc.description = description
	if instructions is not None:
		doc.instructions = instructions
	if user_invocable is not None:
		doc.user_invocable = int(user_invocable)
	if enabled is not None:
		doc.enabled = int(enabled)
	if allow_approve_run is not None:
		doc.allow_approve_run = int(allow_approve_run)
	if use_in_file_box is not None:
		doc.use_in_file_box = int(use_in_file_box)
	if file_box_creates is not None:
		doc.file_box_creates = file_box_creates or None
	if allowed_roles is not None:
		skill_reviewer_edit.set_allowed_roles(doc, allowed_roles, reviewer=reviewer)
	# SR4-2: editing a SHARED (Role/Org) skill - an enable/disable, a rename, a
	# reviewer content edit - changes the shared push budget or the reserved slug, so
	# serialize it with promotion approvals on the catalog-wide lock, held THROUGH
	# commit. A private (User) edit touches no shared catalog, so it stays lock-free.
	# A reviewer's save ignores permissions (the ORM's write rule is owner-only); the
	# controller's guards still run. Its record lands in the same transaction.
	changed = []
	scope = (doc.scope or "Org").strip() or "Org"
	if scope in ("Role", "Org"):
		with _catalog_lock():
			# Read under the lock: the record's "waits for an Apply" needs the stored state.
			was_in_catalog = reviewer and skills_admin.in_company_catalog(doc.name)
			doc.save(ignore_permissions=reviewer)
			if reviewer:
				changed = skill_reviewer_edit.record(doc, before, was_in_catalog=was_in_catalog)
	else:
		doc.save()
	if changed:
		skill_reviewer_edit.tell_author(doc)
	return {"ok": True, "data": {"name": doc.name, "modified": str(doc.modified)}}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def file_box_doctypes(txt: str = "") -> list[str]:
	"""The editor's "File Box creates" search: document types matching ``txt`` that
	the doctype accepts there (the same rule, ``file_box_creates_filters``)."""
	from jarvis.jarvis.doctype.jarvis_custom_skill.jarvis_custom_skill import file_box_creates_filters

	filters = file_box_creates_filters()
	if txt:
		filters["name"] = ["like", f"%{_lk(str(txt))}%"]
	return frappe.get_all("DocType", filters=filters, pluck="name", order_by="name asc", limit=20)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def delete_custom_skill(name: str) -> dict:
	"""Delete a skill row (owner-gated). The delete only propagates to the
	container on the next Apply (the fleet endpoint does a full reconcile). Its
	Pending promotion request is rejected in the same commit (``delete_own``)."""
	from jarvis.chat import skills_admin

	row = skills_admin.load(name)
	_require_skill_owner(row, "delete")
	skills_admin.delete_own(row)  # ORM hook also enforces owner-only delete
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def delete_custom_skills_bulk(names: str | list | None = None) -> dict:
	"""Bulk delete skills the caller OWNS (DESIGN-V3 §8.3 / D20). ``names`` is a
	JSON array of skill row-names. Per-row try/except so one bad row never
	aborts the batch: shared-with-me / foreign rows skip with ``not owner``.
	One deduped skills-apply enqueue at the end (mirrors the save/delete
	auto-apply) — only when something was actually deleted.
	Returns ``{deleted, skipped: [{name, reason}]}``."""
	from jarvis.chat import skills_admin

	raw = frappe.parse_json(names) if isinstance(names, str) else (names or [])
	items = [str(n) for n in raw if n] if isinstance(raw, list) else []
	me = frappe.session.user
	deleted = 0
	skipped: list[dict] = []
	for n in items:
		try:
			row = skills_admin.load(n)
			if row.owner != me:
				skipped.append({"name": n, "reason": "not owner"})
				continue
			# Same path as delete_custom_skill: one commit per row, a failure undone.
			skills_admin.delete_own(row)
			deleted += 1
		except frappe.DoesNotExistError:
			skipped.append({"name": n, "reason": "not found"})
		except frappe.PermissionError:
			skipped.append({"name": n, "reason": "not permitted"})
		except Exception:
			# Never leak internal exception text to the client — log server-side.
			frappe.log_error(title="Jarvis: bulk skill delete failed", message=frappe.get_traceback())
			skipped.append({"name": n, "reason": "error"})
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- kept from when this endpoint also answered GET
	# Only a reviewer's delete reconciles the shared catalog (TASK 12): a plain
	# Jarvis User's rows are User/Role-scope and never in the shared push, so
	# their delete changes nothing there and must not trigger a bench-wide
	# restart. A reviewer deleting an Org skill DOES need the reconcile. (The
	# exception is a company skill from before the review workflow that a plain
	# user still owns: its entry stays in the container until a reviewer next
	# applies; a fetch of that name finds no company skill meanwhile.)
	if deleted:
		from jarvis.permissions import is_skill_reviewer

		if is_skill_reviewer(me):
			_apply_custom_skills_impl()
	return {"deleted": deleted, "skipped": skipped}


# --------------------------------------------------------------------------- #
# Sharing (owner shares a skill with specific users; recipients get read-only
# use — they cannot edit, disable, delete, or re-share it)
# --------------------------------------------------------------------------- #
@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_shareable_users() -> list[dict]:
	"""Users the current user can share a skill with (staff on this bench,
	excluding self + Guest). Feeds the share multiselect."""
	me = frappe.session.user
	return frappe.get_all(
		"User",
		filters={"enabled": 1, "name": ["not in", [me, "Guest", "Administrator"]]},
		fields=["name", "full_name"],
		order_by="full_name asc",
		limit_page_length=500,
	)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_skill_shares(name: str) -> dict:
	"""Return who a skill is currently shared with: for its owner, or a skill reviewer
	on a shared skill they do not own (5c)."""
	from jarvis.chat import skills_admin

	_require_skill_editor(skills_admin.load(name), "share")
	share = frappe.qb.DocType(SHARE)
	user = frappe.qb.DocType("User")
	rows = (
		frappe.qb.from_(share)
		.left_join(user)
		.on(user.name == share.user)
		.select(share.user, user.full_name)
		.where((share.parent == name) & (share.parenttype == SKILL))
		.orderby(share.idx)
		.run(as_dict=True)
	)
	return {"users": [{"name": r.user, "full_name": r.full_name or r.user} for r in rows]}


@frappe.whitelist(methods=["POST"])
def share_custom_skill(name: str, users: str | list | None = None) -> dict:
	"""Replace a skill's share list with ``users`` (a JSON array or list of user
	ids). Its owner, or a skill reviewer on a shared skill they do not own (5c: the
	edit is recorded and the author told). Recipients get read-only use; they can
	never re-share."""
	doc = frappe.get_doc(SKILL, name)
	reviewer = _require_skill_editor(doc, "share") == skill_reviewer_edit.REVIEWER
	if not reviewer:
		doc.check_permission("write")  # owner-gate
		clean = _set_shares(doc, users)
		doc.save()
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- kept from when this endpoint also answered GET
		return {"ok": True, "data": {"count": len(clean)}}
	from jarvis.chat import skills_admin

	# A reviewer's change is to a shared skill: under the catalog lock, as
	# update_custom_skill takes it, held through the commit with its record.
	with _catalog_lock():
		try:
			before = skill_reviewer_edit.snapshot(doc)
			was_in_catalog = skills_admin.in_company_catalog(doc.name)
			clean = _set_shares(doc, users)
			doc.save(ignore_permissions=True)
			changed = skill_reviewer_edit.record(doc, before, was_in_catalog=was_in_catalog)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- held through the catalog lock
		except Exception:
			frappe.db.rollback()  # the shares and their record land together or not at all
			raise
	if changed:
		skill_reviewer_edit.tell_author(doc)
	return {"ok": True, "data": {"count": len(clean)}}


def _set_shares(doc, users) -> list[str]:
	"""Replace ``doc``'s share list with ``users`` (a JSON array or a list of user
	ids): real users only, never its owner or Guest, each once. Returns the list."""
	raw = frappe.parse_json(users) if isinstance(users, str) else (users or [])
	clean, seen = [], set()
	for u in raw if isinstance(raw, list) else []:
		u = (u or "").strip()
		if not u or u in seen or u == doc.owner or u == "Guest":
			continue
		if not frappe.db.exists("User", u):
			continue
		seen.add(u)
		clean.append(u)
	doc.set("shared_with", [{"user": u} for u in clean])
	return clean


# --------------------------------------------------------------------------- #
# Scope promotion (User -> Role -> Org) — reviewer-gated widening workflow
# (security review PART 2 TASK 10, mirrors the wiki promotion machinery).
# --------------------------------------------------------------------------- #
PROMO = "Jarvis Skill Promotion Request"
_SCOPE_RANK = {"User": 0, "Personal": 0, "Role": 1, "Org": 2}


def _parse_ack_projection(ack):
	"""Coerce the reviewer's acknowledged push projection (a JSON string over HTTP,
	or a dict from a python caller) to a dict, or ``None``."""
	if isinstance(ack, str):
		if not ack.strip():
			return None
		try:
			ack = frappe.parse_json(ack)
		except Exception:
			return None
	return ack if isinstance(ack, dict) else None


def _projection_signature(proj) -> tuple | None:
	"""The decision-relevant fingerprint of a push projection (R2-SP-5). Two
	projections with the same signature warn the reviewer identically; a changed
	signature means the shared catalog moved under them and they must reconfirm.
	Only the fields that drive the warning are compared, so incidental fields never
	force a spurious reconfirm."""
	if not proj:
		return None
	return (
		bool(proj.get("over_budget")),
		bool(proj.get("at_budget")),
		int(proj.get("projected_count") or 0),
		tuple(proj.get("dropped_slugs") or []),
		bool(proj.get("promoted_dropped")),
	)


def _notify_skill_reviewers(request_name: str | None = None) -> None:
	"""Best-effort nudge to the skill-reviewer set that a promotion request
	landed. Carries the request name so the reviewer client can deep-link to it.
	Never breaks the request on failure."""
	try:
		from frappe.utils.user import get_users_with_role

		from jarvis.chat.events import publish_to_user
		from jarvis.permissions import JARVIS_REVIEWER_ROLES

		users: set = set()
		for role in JARVIS_REVIEWER_ROLES:
			try:
				users |= set(get_users_with_role(role))
			except Exception:
				pass
		payload = {"kind": "review:pending", "queue": "skill_promotion"}
		if request_name:
			payload["request"] = request_name
		for u in sorted(users):
			if u and u not in ("Administrator", "Guest"):
				publish_to_user(u, payload)
	except Exception:
		pass


def _normalize_promotion_roles(target_roles, target_role) -> list[str]:
	"""Order-preserving, de-duplicated role list from the multi-select payload,
	falling back to the single ``target_role``. Accepts a Python list or a
	JSON-encoded list string (Frappe form-data delivers arrays as strings)."""
	raw = target_roles
	if isinstance(raw, str):
		try:
			raw = frappe.parse_json(raw)
		except Exception:
			raw = [raw]
	if not isinstance(raw, (list, tuple)):
		raw = []
	seen: set[str] = set()
	out: list[str] = []
	for r in list(raw) + ([target_role] if target_role else []):
		r = str(r).strip() if r else ""
		if r and r not in seen:
			seen.add(r)
			out.append(r)
	return out


def _promotion_roles(req_name: str, target_role: str = "") -> list[str]:
	"""The ordered role names of a promotion request's ``target_roles`` child
	table; falls back to the single ``target_role`` for legacy single-role rows."""
	rows = frappe.get_all(
		"Jarvis Custom Skill Allowed Role",
		filters={"parenttype": PROMO, "parent": req_name},
		pluck="role",
		order_by="idx asc",
	)
	return rows or ([target_role] if target_role else [])


def _effective_shared_scope(skill_name: str) -> tuple[str | None, str]:
	"""The skill's CURRENT effective shared scope, resolved by lineage (R3-SP-2):
	if ``skill_name`` is itself already a shared (Role/Org) row, that IS the
	effective scope (a Role -> Org widen keeps promoting the same row); otherwise
	the most recent shared copy materialized FROM it (``source_skill ==
	skill_name``), if any - a private (User) source has at most one live shared
	descendant. Returns ``(existing_name, scope)``; ``existing_name`` is ``None``
	and ``scope`` is ``"User"`` when nothing has ever been shared.

	Single source of truth for the request-time guard
	(``request_skill_promotion``), the approval-time guard
	(``_materialize_promotion``) and the requester status read
	(``my_skill_promotion``) - #595 was exactly the first two drifting apart: the
	request-time check used to read the SOURCE row's own ``scope`` column, which
	never changes once a SEPARATE shared row is materialized from it, so a skill
	already promoted to Org could be re-requested endlessly and only fail (with a
	late, confusing error) at approval time.

	Looks ``skill_name`` up itself, rather than trusting a caller-supplied scope,
	so a skill deleted between request and decision is a DISTINCT, clear failure -
	never silently defaulted to "no scope = Org" (a deleted skill is not an
	already-shared Org skill; #595 code review).

	Uses ``get_list`` with an explicit ``ignore_permissions=True`` (never a bare
	``get_all``): this is an internal lineage-integrity lookup, not a listing
	served back to the caller, and the requester may have no read permission on
	the system-owned shared row it can resolve to. ``get_list`` + the explicit
	flag keeps the bypass visible in review instead of ``get_all``'s implicit
	one."""
	self_rows = frappe.get_list(
		SKILL, filters={"name": skill_name}, fields=["scope"], limit=1, ignore_permissions=True
	)
	if not self_rows:
		frappe.throw(_("This promotion is not allowed because the skill was deleted. Nothing was changed."))
	live = (self_rows[0].scope or "Org").strip() or "Org"
	if live == "Personal":
		live = "User"
	if live in ("Role", "Org"):
		return skill_name, live
	prior = frappe.get_list(
		SKILL,
		filters={"source_skill": skill_name, "scope": ("in", ("Role", "Org", ""))},
		fields=["name", "scope"],
		order_by="creation asc",
		limit=1,
		ignore_permissions=True,
	)
	if not prior:
		return None, "User"
	scope = (prior[0].scope or "Org").strip() or "Org"
	return prior[0].name, ("User" if scope == "Personal" else scope)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def request_skill_promotion(
	name: str,
	to_scope: str,
	target_role: str = "",
	note: str = "",
	target_roles: list | str | None = None,
) -> dict:
	"""Ask a reviewer to widen one of the caller's OWN skills up the scope ladder
	(User->Role->Org). Files a Pending ``Jarvis Skill Promotion Request`` and
	pings the reviewer set — the skill itself is untouched; promotion is a
	request, never a self-service scope switch (the controller's scope guard
	rejects a self-service widen anyway)."""
	me = frappe.session.user
	doc = frappe.get_doc(SKILL, name)
	if doc.owner != me and me != "Administrator":
		frappe.throw(
			_("This skill belongs to someone else. Only the skill owner can promote it."),
			frappe.PermissionError,
		)
	if doc.get("managed_by_learning"):
		frappe.throw(
			_("This promotion is not allowed because learned skills are managed on the learning board.")
		)

	from_scope = (doc.scope or "Org").strip() or "Org"
	if from_scope == "Personal":
		from_scope = "User"
	to_scope = (to_scope or "").strip()
	if to_scope not in ("Role", "Org"):
		frappe.throw(
			_("This promotion is not allowed because the target audience is wrong. Choose Role or Org.")
		)
	# #800: Jarvis's own roles are refused up front, before any lookup or row lock below.
	roles = _normalize_promotion_roles(target_roles, target_role)
	if to_scope == "Role":
		refuse_jarvis_app_roles(roles)
	if _SCOPE_RANK.get(to_scope, 0) <= _SCOPE_RANK.get(from_scope, 0):
		frappe.throw(_("This promotion is not allowed because it would not share the skill more widely."))
	# #595: ``from_scope`` above is only the SOURCE row's own scope column, which
	# never changes when a widen materializes a SEPARATE shared row (only a
	# further widen of an already-shared row reuses ``from_scope`` directly). Check
	# the real lineage state too, so a skill already shared at/above ``to_scope``
	# can't be re-requested - its approval would otherwise fail later in
	# ``_materialize_promotion`` with the same message, after a reviewer already
	# spent time on it. A legitimate further widen (Role -> Org after an approved
	# Role promotion) is unaffected: the lineage's effective scope is still below
	# Org, so this passes and the later approval check (same helper) agrees.
	_existing_shared_name, effective_scope = _effective_shared_scope(doc.name)
	if _SCOPE_RANK.get(to_scope, 0) <= _SCOPE_RANK.get(effective_scope, 0):
		frappe.throw(
			_(
				"This promotion is not allowed because the skill is already shared at {0} scope or wider."
			).format(effective_scope)
		)
	# TOCTOU (#595 code review): lock the source skill row so a concurrent SECOND
	# request for the SAME skill blocks HERE until the first request's transaction
	# commits (or rolls back) - only then does this session's exists() check run,
	# and it sees the first request's COMMITTED row. Without the lock, two
	# concurrent requests can each read "no Pending row yet" and both insert.
	# The lock is released when this request's own commit (below) ends the
	# transaction, so it never outlives this function.
	frappe.db.get_value(SKILL, doc.name, "name", for_update=True)
	# D2: a held skill is not promoted. Read under the row lock just taken, which an
	# admin's hold also takes, so a hold either committed before it or waits for this.
	_refuse_held(doc.name, for_update=True)
	if frappe.db.exists(PROMO, {"skill": doc.name, "status": "Pending"}):
		frappe.throw(_("A promotion request for this skill is already pending review."))
	# Multi-role: a Role-scope request may name several roles; ``target_role`` is
	# kept as the primary (first) for display + backward compatibility, and the
	# full requested audience is ``target_roles``. Only roles the requester may
	# actually target are accepted - never trust the client's list (this is the
	# server-side gate the old single-role path lacked).
	if to_scope == "Role":
		if not roles:
			frappe.throw(_("This promotion is not allowed because no target role was chosen. Choose a role."))
		allowed = set(promotable_target_roles().get("roles") or [])
		bad = [r for r in roles if r not in allowed]
		if bad:
			frappe.throw(
				_("This promotion is not allowed because you cannot share with these roles: {0}.").format(
					", ".join(bad)
				)
			)
		target_role = roles[0]
	else:
		roles = []
		target_role = None

	req = frappe.get_doc(
		{
			"doctype": PROMO,
			"skill": doc.name,
			"skill_name": doc.skill_name,
			# Immutable snapshot of the FULL content at request time (CDX-SP-1). The
			# reviewer decides on this, and approval promotes exactly this — so a
			# post-request edit, or content hidden past the old 300-char excerpt, can
			# never change what the Role/Org audience ends up running. The requester
			# owns ``doc`` (checked above), so this reads only their own content.
			"instructions_snapshot": doc.instructions or "",
			"description_snapshot": doc.description or "",
			"user_invocable_snapshot": int(doc.user_invocable or 0),
			# File Box routing publishes too (the reviewer sees it on the card).
			"use_in_file_box_snapshot": int(doc.get("use_in_file_box") or 0),
			"file_box_creates_snapshot": doc.get("file_box_creates") or None,
			"from_scope": from_scope,
			"to_scope": to_scope,
			"target_role": target_role if to_scope == "Role" else None,
			"target_roles": [{"role": r} for r in roles],
			"note": (note or "").strip()[:140] or None,
			"status": "Pending",
		}
	)
	req.insert(ignore_permissions=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist before notifying
	_notify_skill_reviewers(req.name)
	return {"ok": True, "request": req.name, "skill": doc.skill_name}


def _refuse_held(skill: str, *, for_update: bool = False) -> None:
	"""Refuse when an admin has put ``skill`` on hold, naming the hold and its reason.
	``for_update``: a locking read, which sees the latest committed row whatever
	snapshot the transaction opened earlier. A row another connection changed after
	that snapshot fails such a read (1020, ``jarvis.chat.txn``); that is said as a
	sentence the reviewer can act on. Nothing is held before the migrate."""
	from jarvis.jarvis.doctype.jarvis_custom_skill import jarvis_custom_skill as skill_doctype

	if not skill_doctype.hold_fields_exist():
		return
	fields = [skill_doctype.HOLD_FIELD, skill_doctype.HOLD_REASON_FIELD]
	from jarvis.chat import skills_admin

	with skills_admin.busy_as_retry():
		row = frappe.db.get_value(SKILL, skill, fields, as_dict=True, for_update=for_update)
	if row and frappe.utils.cint(row.get(skill_doctype.HOLD_FIELD)):
		frappe.throw(
			skill_doctype.held_message(row.get(skill_doctype.HOLD_REASON_FIELD)),
			skill_doctype.SkillOnHoldError,
		)


def _stamp_decision(
	req, reviewer: str, approved: bool, note: str, *, skip_link_validation: bool = False
) -> None:
	"""Write the terminal decision fields and commit. Shared by the approve and
	reject branches of :func:`decide_skill_promotion`; the approve branch calls it
	INSIDE the slug lock so the commit that publishes the shared copy happens while
	the lock is still held (R2-SP-3a).

	``skip_link_validation`` (#595 code review, hosted CI): the source skill can be
	DELETED between request and decision, leaving the request's ``skill`` Link
	dangling. A plain ``save()`` re-validates every Link and raises a raw, unrelated
	``LinkValidationError`` before this ever reaches the clearer message the caller
	already gave the reviewer - and a REJECT of such a request must still succeed
	(the reviewer is just acknowledging the skill is gone). The caller passes this
	only when it already confirmed the skill is missing; no other Link on this
	doctype (reviewer, target_role) can go stale in this same window."""
	req.status = "Approved" if approved else "Rejected"
	req.reviewer = reviewer
	req.decided_at = frappe.utils.now_datetime()
	req.decision_note = (note or "").strip()[:140] or None
	if skip_link_validation:
		req.flags.ignore_links = True
	req.save(ignore_permissions=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- decision survives later failure


@frappe.whitelist(methods=["POST"])
def decide_skill_promotion(
	request_name: str,
	approve: int | str,
	note: str = "",
	ack_projection: str | dict | None = None,
	approved_roles: list | str | None = None,
) -> dict:
	"""Approve or reject a skill promotion request. Reviewer-gated
	(``require_skill_reviewer``) + four-eyes (a reviewer cannot approve their own
	request). On approve, PUBLISH a new system-owned Role/Org skill from the
	request's immutable content snapshot, leaving the requester's private skill
	untouched (CDX-SP-1). The audience runs EXACTLY what the reviewer approved, and
	the requester holds no edit rights over the shared copy (they don't own it, and
	``_guard_content_change`` locks its content to reviewers), so the approval can
	never be silently rewritten after review. TOCTOU-safe: the status is re-read
	under a row lock, so two concurrent approvals can't double-publish.

	R2-SP-5 / R3-SP-3 (budget binding, catalog-wide): for an Org approval the
	push-budget projection is recomputed fresh — NOW while holding the catalog-wide
	lock — and compared to what the reviewer acknowledged (``ack_projection``, the
	fresh preflight they confirmed on). If a warning-worthy catalog moved under them,
	nothing is published — the NEW projection is returned and the reviewer must
	reconfirm against it. The push budget is a catalog-wide resource, so the recheck
	+ publication serialize under ONE ``skillpromo:org-catalog`` lock (not a per-slug
	one), held THROUGH commit: two DIFFERENT-slug approvals at the budget boundary can
	no longer both confirm a 25-projection and both commit to 26.

	R2-SP-3a / R3-SP-2 (atomic + lineage-by-source): the approve path holds that same
	catalog-wide lock across the lineage/slug resolution + insert/supersede + commit,
	so concurrent approvals serialize (the winner commits before releasing; a
	contender sees the published copy and either supersedes its own lineage row or
	refuses a different-lineage slug clash — never a duplicate shared row). Being
	global, the one lock also covers BOTH the old and the new slug when a renamed
	lineage copy is superseded. Nothing is pushed here (the push restarts the
	container and must not run under the catalog lock): an approval that lands the
	skill in the shared push set returns ``needs_apply`` and the reviewer's client
	runs the Apply right after."""
	from jarvis._redis_lock import redis_lock
	from jarvis.permissions import require_skill_reviewer

	require_skill_reviewer()
	reviewer = frappe.session.user
	req = frappe.get_doc(PROMO, request_name)
	if reviewer == (req.owner or "") and reviewer != "Administrator":
		frappe.throw(
			_("You cannot decide your own promotion request. Ask another reviewer to approve or reject it."),
			frappe.PermissionError,
		)
	status = frappe.db.get_value(PROMO, request_name, "status", for_update=True)
	if status != "Pending":
		return {"ok": False, "reason": _("Already {0}.").format((status or "").lower())}

	approved = str(approve).strip().lower() in ("1", "true", "yes", "on")

	# #595 code review (hosted CI): check the source skill's existence BEFORE any
	# save/materialize. An approve of a deleted skill fails anyway (inside
	# _materialize_promotion's own clearer check), but only AFTER the catalog
	# lock; check it up front instead so nothing is contended for a decision that
	# can never succeed. A REJECT must still be allowed to go through even though
	# the skill is gone - see _stamp_decision's skip_link_validation.
	skill_deleted = not frappe.db.exists(SKILL, req.skill)
	if skill_deleted and approved:
		frappe.throw(_("This promotion is not allowed because the skill was deleted. Nothing was changed."))

	out: dict = {"ok": True, "status": "Approved" if approved else "Rejected"}
	if not approved:
		_stamp_decision(req, reviewer, False, note, skip_link_validation=skill_deleted)
		return out

	# Multi-role reviewer trim: the reviewer may NARROW a Role promotion to a SUBSET
	# of the roles the requester asked for — approve fewer roles, never more. Adding a
	# role the requester did not request would let a reviewer grant an audience the
	# requester was never vetted for (the request-time `promotable_target_roles` gate),
	# so any role outside the request is refused here. ``approved_roles`` omitted (or a
	# legacy client) publishes the FULL requested set unchanged; Org has no roles to trim.
	# Validated BEFORE the catalog lock so a bad payload fails fast without contending.
	effective_roles = None
	decision_note = note
	if (req.to_scope or "") == "Role":
		requested = _promotion_roles(req.name, req.target_role or "")
		if approved_roles is None:
			effective_roles = requested
		else:
			kept = _normalize_promotion_roles(approved_roles, "")
			outside = [r for r in kept if r not in set(requested)]
			if outside:
				frappe.throw(
					_("You can only approve roles that were requested; '{0}' was not.").format(outside[0]),
					frappe.PermissionError,
				)
			if not kept:
				frappe.throw(_("Keep at least one role to approve, or reject the request instead."))
			effective_roles = kept
			if len(kept) < len(requested):
				# Audit the narrowing: record granted-vs-requested on the decision note.
				trimmed = _(" [Approved for {0} of {1} requested roles: {2}]").format(
					len(kept), len(requested), ", ".join(kept)
				)
				decision_note = (note + trimmed) if note else trimmed.strip()

	# R3-SP-3: serialize the WHOLE publish — the fresh budget recheck, the
	# lineage/slug resolution, the materialize and the commit — under ONE CATALOG-WIDE
	# lock held THROUGH commit. The Org push budget is a catalog-wide resource, not a
	# per-slug one: a slug-scoped lock let two DIFFERENT-slug approvals each confirm a
	# 25-projection, take different locks and both commit to 26, neither reconfirming
	# over budget. A single serializer for the (low-frequency, reviewer-gated)
	# promotions closes that, and — being global — also covers shared-slug uniqueness
	# across BOTH the old and the new slug when a renamed lineage copy is superseded
	# (R3-SP-2), subsuming the old same-slug lock. Role promotions take the same lock
	# so their shared-slug lineage resolution serializes too.
	with redis_lock("skillpromo:org-catalog", timeout_s=60, blocking_timeout_s=15.0) as acquired:
		if not acquired:
			return {
				"ok": False,
				"reason": _("Another skill promotion is being decided right now; try again in a moment."),
			}
		# R2-SP-5, now INSIDE the catalog lock (R3-SP-3): bind the budget projection to
		# THIS decision against a projection recomputed while holding the lock, so a
		# concurrent approval that already committed is reflected in it. A reconfirm is
		# required only when the reviewer would publish INTO a budget warning without
		# having acknowledged this exact (fresh, under-lock) projection. A clear (room
		# to spare) catalog never needs a reconfirm, so a well-formed under-budget
		# approval is unaffected.
		# D2 (plan check item 3): the source's hold, read FOR UPDATE now, inside the
		# catalog lock: an admin's hold takes the request row and the catalog lock in
		# this same order, so it either committed before this or waits for it. A
		# refusal leaves the request Pending (nothing here has committed).
		_refuse_held(req.skill, for_update=True)
		if (req.to_scope or "") == "Org":
			fresh = project_org_promotion_push(req.skill, req.skill_name or "")
			warned = bool(fresh and (fresh.get("over_budget") or fresh.get("at_budget")))
			if warned and _projection_signature(
				_parse_ack_projection(ack_projection)
			) != _projection_signature(fresh):
				return {
					"ok": False,
					"needs_reconfirm": True,
					"to_scope": "Org",
					"push_projection": fresh,
					"reason": _(
						"The shared catalog changed since you last checked. Review the updated "
						"push impact and confirm again."
					),
				}
		out.update(_materialize_promotion(req, roles=effective_roles))
		_stamp_decision(req, reviewer, True, decision_note)
	out["needs_apply"] = _approval_needs_apply(req.to_scope, out.get("push_projection"))
	return out


def _approval_needs_apply(to_scope: str | None, projection: dict | None) -> bool:
	"""Whether the reviewer's client should run the Apply after an approval. Only an
	Org copy enters the shared push set (it never carries roles; a Role copy never
	does), and only when the strict Apply can succeed: an over-cap catalog would
	refuse the push right after the success toast. Reads the projection the approval
	already computed (same ``_pushable_org_rows`` source), so no extra catalog query."""
	return (to_scope or "") == "Org" and not (projection or {}).get("strict_would_fail")


def _materialize_promotion(req, roles=None) -> dict:
	"""Publish the reviewed snapshot as a system-owned Role/Org skill (the approve
	path — CDX-SP-1). The requester's private (User) skill is left intact; the shared
	copy carries EXACTLY the request-time snapshot content, is owned by the system
	identity (``MANAGED_OWNER``) rather than the requester, and is content-locked to
	reviewers by the controller guard. Called INSIDE the catalog-wide lock held by
	:func:`decide_skill_promotion`. Returns ``{skill, materialized, push_projection?}``
	folded into the decision result."""
	# R3-SP-2 (lineage by SOURCE link, not slug), via the shared helper also used
	# by the request-time guard (#595): resolves the existing shared row for this
	# lineage, if any - the SOURCE itself when it's already Role/Org (a further
	# widen), otherwise a prior shared copy materialized FROM it. Re-checked here
	# (not just trusted from request time) because approval can lag a request by
	# any amount of time, during which another approval may have shared it - or
	# the requester may have deleted the source skill, which the helper now
	# refuses with a clear message instead of defaulting it to "already Org".
	existing_name, effective_scope = _effective_shared_scope(req.skill)
	if _SCOPE_RANK.get(req.to_scope, 0) <= _SCOPE_RANK.get(effective_scope, 0):
		frappe.throw(
			_(
				"This promotion is not allowed because the skill is already shared at {0} scope or wider."
			).format(effective_scope)
		)
	# D2: widening onto a published copy an admin has put on hold is refused, with the
	# hold named, before anything is saved (the controller guard would refuse the
	# re-enable too, with less to go on).
	if existing_name is not None:
		_refuse_held(existing_name, for_update=True)

	# R2-SP-1 + R3-SP-4: approval binds to the IMMUTABLE request-time snapshot and
	# NEVER reads the (mutable) live source at decision time — a live fallback would
	# reopen the CDX-SP-1 TOCTOU (reviewer sees v A, requester edits to v B, v B
	# publishes). The ``snapshotted`` presence marker proves ALL THREE content fields
	# were captured at request time; without it (a legacy pre-binding row, or a partial
	# snapshot) approval is refused with a resubmit message — never a null->0 fill that
	# would silently publish "invocable off" as if a reviewer had chosen it. A
	# resubmission mints a fresh full snapshot + marker; new requests are guarded at
	# request time, so this only ever trips a genuine pre-marker / partial row.
	if (
		not req.get("snapshotted")
		or req.get("instructions_snapshot") is None
		or req.get("description_snapshot") is None
		or req.get("user_invocable_snapshot") is None
	):
		frappe.throw(
			_(
				"This promotion request predates content-binding and cannot be approved; "
				"ask the requester to resubmit it."
			)
		)
	instructions = req.get("instructions_snapshot")
	description = req.get("description_snapshot") or ""
	user_invocable = int(req.get("user_invocable_snapshot"))
	# File Box routing, as reviewed; the skill's validate() re-checks the target. A
	# request older than these fields reads (1, None): what its skill then had.
	file_box = {
		"use_in_file_box": int(req.get("use_in_file_box_snapshot") or 0),
		"file_box_creates": req.get("file_box_creates_snapshot") or None,
	}
	# ``roles`` is the reviewer-approved EFFECTIVE audience (the subset the reviewer
	# kept — validated in ``decide_skill_promotion`` as a subset of the request). When
	# not passed, fall back to the request's FULL ``target_roles`` child rows, then the
	# legacy scalar ``target_role`` for pre-child-table rows. ``target_role`` is the
	# primary (first). An Org promotion carries no roles regardless of what was passed.
	if req.to_scope == "Role":
		if roles is None:
			roles = [r.role for r in (req.get("target_roles") or []) if r.role]
			if not roles and req.target_role:
				roles = [req.target_role]
	else:
		roles = []
	target_role = roles[0] if roles else None
	# ``allowed_roles`` carries the WHOLE set: every path that answers "which skills
	# may this user invoke" (``_role_scoped_invocable_names`` / the ``/slug`` clause /
	# the list query) matches on the child rows, and ``user_can_use_skill`` OR-s
	# ``target_role`` with the ``allowed_roles`` intersection - so all named roles get
	# access, not just the primary. An Org promotion clears it (an Org row carrying
	# allowed_roles is a role-restricted Org skill kept OFF the shared container push -
	# see ``_pushable_org_rows`` / TASK 11).
	allowed_roles = [{"role": r} for r in roles]

	# ``existing_name`` (resolved above, by immutable source link not slug) is the
	# one prior shared copy of THIS lineage to widen in place, independent of its
	# current slug - so a renamed source, or User->Role then User->Org, never
	# strands an orphan copy or inserts a duplicate.

	# Any OTHER shared row already holding the target slug is a DIFFERENT-lineage author
	# of the same slug — a hard conflict (one container dir per slug). The lineage copy
	# we are about to widen in place is excluded via ``name !=``. The
	# ``("in", ("Role", "Org", ""))`` form matches legacy NULL-scope (=Org) rows too
	# (db_query wraps ``in`` in ifnull), mirroring the controller belt (R3-SP-1).
	clash = frappe.get_all(
		SKILL,
		filters={
			"skill_name": req.skill_name,
			"scope": ("in", ("Role", "Org", "")),
			"name": ("!=", existing_name or ""),
		},
		pluck="name",
		limit=1,
	)
	if clash:
		frappe.throw(
			_("A shared skill named '{0}' already exists; remove or rename it before promoting.").format(
				req.skill_name
			)
		)

	prev_flag = frappe.flags.jarvis_promotion_materialize
	frappe.flags.jarvis_promotion_materialize = True
	try:
		if existing_name is not None:
			# Supersede the ONE prior shared copy of this lineage IN PLACE (atomic
			# one-row widen). It adopts the request's (possibly renamed) slug + the new
			# snapshot content, so the lineage keeps exactly one shared copy at the new
			# scope — no orphan Role copy, no dead-end for the requester.
			shared = frappe.get_doc(SKILL, existing_name)
			shared.skill_name = req.skill_name
			shared.scope = req.to_scope
			shared.target_role = target_role
			shared.set("allowed_roles", allowed_roles)
			shared.description = description
			shared.instructions = instructions
			shared.user_invocable = user_invocable
			shared.update(file_box)
			shared.enabled = 1
			shared.save(ignore_permissions=True)
			new_name = shared.name
		else:
			new = frappe.get_doc(
				{
					"doctype": SKILL,
					"skill_name": req.skill_name,
					"description": description,
					"instructions": instructions,
					"user_invocable": user_invocable,
					**file_box,
					"enabled": 1,
					"scope": req.to_scope,
					"target_role": target_role,
					"allowed_roles": allowed_roles,
					"source_skill": req.skill,
				}
			)
			new.insert(ignore_permissions=True)
			new_name = new.name
			# Deliberately NOT carrying the source's "Approve & run" arm (owner
			# decision, code review on #580): allow_approve_run stays 0 on a fresh
			# copy. Copying it would both bypass _guard_allow_approve_run_enable
			# (admin-only 0->1) and trust the LIVE source's arm state against the
			# request's own IMMUTABLE reviewed snapshot (a TOCTOU - the source could
			# be armed after the snapshot was taken, by someone who never reviewed
			# THIS content). A Jarvis Admin arms the new copy afterwards through the
			# existing toggle, same as any other skill.
	finally:
		frappe.flags.jarvis_promotion_materialize = prev_flag
	# Own the shared copy as the system identity, not the approving reviewer: the
	# requester must not own what the audience runs (they'd keep edit rights), and a
	# system owner survives reviewer account changes. Metadata-only, so a direct db
	# write (update_modified=False) is the right tool. Uniqueness was validated
	# against this FINAL owner before commit (see _validate_unique_per_owner under
	# the jarvis_promotion_materialize flag — R2-SP-3a).
	frappe.db.set_value(SKILL, new_name, "owner", MANAGED_OWNER, update_modified=False)

	out = {"skill": req.skill_name, "materialized": new_name}
	if req.to_scope == "Org":
		out["push_projection"] = project_org_promotion_push(new_name, req.skill_name)
	return out


_PROMO_STATUSES = ("Pending", "Approved", "Rejected")


@frappe.whitelist(methods=["POST"])
def list_skill_promotion_requests(
	status: str = "Pending",
	search: str = "",
	start: int = 0,
	page_length: int = 20,
) -> dict:
	"""Reviewer discovery queue for skill promotion requests. The doctype perms
	are ``All: read+if_owner`` (so a requester sees only their OWN requests) — a
	reviewer holding only Jarvis Skill Reviewer would get [] from generic
	get_list. So this reviewer-gated raw-SQL list sidesteps the doctype-perm limit
	exactly as ``learned_api.list_promotion_requests_page`` does for the wiki
	queue. Envelope parity: ``{rows, total, has_more, start, page_length}``.
	Requester full name resolved via one batched lookup."""
	from jarvis.permissions import require_skill_reviewer

	require_skill_reviewer()
	start, pl = _clamp_page(start, page_length)
	if status and status != "All" and status not in _PROMO_STATUSES:
		frappe.throw(_("Invalid status filter."))

	promo = frappe.qb.DocType(PROMO)
	conds = []
	if status and status != "All":
		conds.append(promo.status == status)
	if search:
		q = f"%{_lk(search)}%"
		conds.append(promo.skill_name.like(q) | promo.note.like(q))
	where = Criterion.all(conds)

	total = frappe.qb.from_(promo).select(Count("*")).where(where).run()[0][0]
	fields = [
		"name",
		"skill",
		"skill_name",
		"from_scope",
		"to_scope",
		"target_role",
		"note",
		"status",
		"owner",
		"creation",
		"reviewer",
		"decided_at",
		"decision_note",
		"instructions_snapshot",
		"description_snapshot",
		"user_invocable_snapshot",
	]
	# File Box's snapshot columns, once migrated (code may be served ahead of migrate).
	if frappe.get_meta(PROMO).has_field("file_box_creates_snapshot"):
		fields += ["use_in_file_box_snapshot", "file_box_creates_snapshot"]
	rows = (
		frappe.qb.from_(promo)
		.select(*(promo[f] for f in fields))
		.where(where)
		.orderby(promo.creation, order=frappe.qb.desc)
		.orderby(promo.name, order=frappe.qb.asc)
		.limit(pl)
		.offset(start)
		.run(as_dict=True)
	)

	# Multi-role: attach every request's FULL target_roles set (one batched query),
	# so the reviewer sees exactly which roles their approval grants access to - not
	# just the primary target_role. Legacy single-role rows fall back to target_role.
	_req_names = [r["name"] for r in rows]
	_role_map: dict[str, list[str]] = {}
	if _req_names:
		for _cr in frappe.get_all(
			"Jarvis Custom Skill Allowed Role",
			filters={"parenttype": PROMO, "parent": ("in", _req_names)},
			fields=["parent", "role"],
			order_by="idx asc",
		):
			_role_map.setdefault(_cr.parent, []).append(_cr.role)
	for r in rows:
		r["target_roles"] = _role_map.get(r["name"]) or ([r["target_role"]] if r.get("target_role") else [])

	owner_names = list({r["owner"] for r in rows if r.get("owner")})
	fullnames = {
		u.name: u.full_name
		for u in (
			frappe.get_all("User", filters={"name": ["in", owner_names]}, fields=["name", "full_name"])
			if owner_names
			else []
		)
	}
	# Reviewer content preview: return the request's IMMUTABLE snapshot (the FULL
	# content), not a 300-char live excerpt — the reviewer decides on EXACTLY what
	# approval promotes, so nothing can be hidden past a truncation or edited after
	# review (CDX-SP-1). R2-SP-2: materialization publishes the instructions AND the
	# description AND the user-invocable flag from the snapshot, so ALL THREE are
	# surfaced here — a reviewer must see every field their approval publishes.
	# Strict-need (SAR-3): the preview is only decision-relevant for Pending rows; a
	# decided (Approved/Rejected) row must NOT re-surface the requester's content.
	# Legacy rows filed before the snapshot fields fall back to the live values via
	# one reviewer-gated batch fetch (a reviewer cannot read a User-scope skill body
	# via get_custom_skill, so this raw fetch is the only surface that can show it —
	# the same reason the list itself sidesteps if_owner); such rows cannot actually
	# be approved (R2-SP-1) but the preview still explains what to resubmit.
	legacy_pending_skills = list(
		{
			r["skill"]
			for r in rows
			if r.get("skill") and r.get("status") == "Pending" and r.get("instructions_snapshot") is None
		}
	)
	legacy_live = {
		s.name: s
		for s in (
			frappe.get_all(
				SKILL,
				filters={"name": ["in", legacy_pending_skills]},
				fields=["name", "instructions", "description", "user_invocable"],
			)
			if legacy_pending_skills
			else []
		)
	}

	def _preview(r) -> str:
		if r.get("status") != "Pending":
			return ""
		snap = r.get("instructions_snapshot")
		if snap is not None:
			return snap
		live = legacy_live.get(r.get("skill"))
		return (live.instructions if live else "") or ""

	def _desc_preview(r) -> str:
		if r.get("status") != "Pending":
			return ""
		snap = r.get("description_snapshot")
		if snap is not None:
			return snap
		live = legacy_live.get(r.get("skill"))
		return (live.description if live else "") or ""

	def _ui_preview(r):
		# The user-invocable flag approval publishes (int 0/1), or None for a decided
		# row (nothing to surface).
		if r.get("status") != "Pending":
			return None
		snap = r.get("user_invocable_snapshot")
		if snap is not None:
			return int(snap or 0)
		live = legacy_live.get(r.get("skill"))
		return int(live.user_invocable or 0) if live else None

	def _file_box_preview(r):
		snap = r.get("use_in_file_box_snapshot")
		return int(snap) if r.get("status") == "Pending" and snap is not None else None

	def _projection(r):
		# Server-side push-budget projection for a Pending Org promotion, sharing
		# build_push_payload's exact logic (CDX-SP-2). The client renders THIS, not
		# a stale count-based guess. Role/User targets never touch the push.
		if r.get("status") == "Pending" and r.get("to_scope") == "Org" and r.get("skill"):
			return project_org_promotion_push(r["skill"], r.get("skill_name") or "")
		return None

	# 5c: an approved request links the reviewer to the live shared copy's form.
	shared_copies = _shared_copies(
		[r["skill"] for r in rows if r.get("status") == "Approved" and r.get("skill")]
	)
	out_rows = [
		{
			"name": r["name"],
			"skill": r.get("skill") or "",
			"shared_skill": shared_copies.get(r.get("skill") or "", "")
			if r.get("status") == "Approved"
			else "",
			"skill_name": r.get("skill_name") or "",
			"from_scope": r.get("from_scope") or "",
			"to_scope": r.get("to_scope") or "",
			"target_role": r.get("target_role") or "",
			# Full ordered role set for a multi-role Role request (computed above via the
			# batched child-table query); the reviewer card renders every role, and the
			# approve payload trims from THIS set. Falls back to [target_role] for legacy.
			"target_roles": r.get("target_roles") or ([r["target_role"]] if r.get("target_role") else []),
			"note": r.get("note") or "",
			"status": r.get("status") or "",
			"requested_by": r.get("owner") or "",
			"requested_by_name": fullnames.get(r.get("owner")) or (r.get("owner") or ""),
			"created": str(r.get("creation") or ""),
			"reviewer": r.get("reviewer") or "",
			"decided_at": str(r.get("decided_at") or ""),
			"decision_note": r.get("decision_note") or "",
			"body_excerpt": _preview(r),
			# R2-SP-2: the description + user-invocable flag approval ALSO publishes,
			# so the reviewer card + approve confirm render them alongside the body.
			"description_snapshot": _desc_preview(r),
			"user_invocable_snapshot": _ui_preview(r),
			# File Box routing approval publishes (Pending rows only, as above).
			"use_in_file_box_snapshot": _file_box_preview(r),
			"file_box_creates_snapshot": (
				(r.get("file_box_creates_snapshot") or "") if r.get("status") == "Pending" else ""
			),
			"push_projection": _projection(r),
		}
		for r in rows
	]
	return {
		"rows": out_rows,
		"total": total,
		"has_more": start + len(out_rows) < total,
		"start": start,
		"page_length": pl,
		# Coarse container push-budget context (uncapped pushable Org count + the
		# real cap). The AUTHORITATIVE per-row truth is each Pending Org row's
		# ``push_projection`` (recomputed fresh at approval via
		# ``preflight_skill_promotion``); these two stay for at-a-glance context.
		"push_count": pushable_org_skill_count(),
		"push_budget": MAX_SKILLS_PER_PUSH,
	}


def _shared_copies(sources: list[str]) -> dict[str, str]:
	"""``{source: shared row}``: the live Role / company copy each promoted skill has
	now, in one query. A private source maps to the newest copy materialized from it
	(#595); a source that is itself shared (a copy widened in place) maps to itself."""
	if not sources:
		return {}
	sk = frappe.qb.DocType(SKILL)
	shared = sk.scope.isin(["Role", "Org", ""]) | sk.scope.isnull()
	rows = (
		frappe.qb.from_(sk)
		.select(sk.name, sk.source_skill)
		.where((sk.name.isin(sources) | sk.source_skill.isin(sources)) & shared)
		.where(Coalesce(sk.managed_by_learning, 0) == 0)
		.orderby(sk.creation, order=frappe.qb.desc)
		.run(as_dict=True)
	)
	# A copy keys under its source; one that is itself a source (widened in place,
	# Role to company) under its own name too. Newest first, so the live copy wins.
	wanted = set(sources)
	out: dict[str, str] = {}
	for r in rows:
		for key in (r.source_skill, r.name):
			if key in wanted:
				out.setdefault(key, r.name)
	return out


@frappe.whitelist(methods=["POST"])
def preflight_skill_promotion(request_name: str) -> dict:
	"""Fresh, reviewer-gated push-budget projection for one Pending promotion,
	recomputed at the moment the reviewer is about to decide (CDX-SP-2) — a
	list-load value goes stale under concurrent promotions/edits. Returns
	``{ok, to_scope, push_projection}``; ``push_projection`` is ``None`` for
	Role/User targets (they never reach the container push) or a non-Pending row.
	Shares :func:`build_push_payload`'s exact logic via
	``project_org_promotion_push`` so the warning states the TRUTH, not a guess."""
	from jarvis.permissions import require_skill_reviewer

	require_skill_reviewer()
	req = frappe.get_doc(PROMO, request_name)
	projection = None
	if req.status == "Pending" and req.to_scope == "Org":
		projection = project_org_promotion_push(req.skill, req.skill_name or "")
	return {"ok": True, "to_scope": req.to_scope or "", "push_projection": projection}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def my_skill_promotion(name: str) -> dict:
	"""The caller's MOST-RECENT promotion request for one of their OWN skills —
	the requester-side status read (the reviewer list endpoint is reviewer-gated,
	so a requester needs their own read to render the "requested → approved /
	rejected" chip). Owner-scoped by the ``owner`` filter, so it can only ever
	return the caller's own request. Returns ``{}`` when there is none.

	Read-only, smallest addition (Skills-area promotion surfacing): the doctype
	perms are ``All: read + if_owner``, but the SPA does not use generic
	client.get_list anywhere, so this thin owner-scoped wrapper keeps the
	house "one whitelisted method per read" idiom.

	Also returns ``effective_scope`` (#595): the skill's REAL current shared
	scope by lineage (same helper the request/approval guards use), not the
	skill's own (possibly stale) ``scope`` column. The requester UI needs this
	to know whether ANY wider target remains, since a Pending/Approved/Rejected
	status alone can't tell it that.

	Ownership-gated BEFORE any of that is computed (#595 code review): a
	non-owner (or a ``name`` that no longer exists) gets exactly the same ``{}``
	as "no promotion history" - this must never compute or leak another user's
	private skill's shared-lineage state."""
	me = frappe.session.user
	owner = frappe.db.get_value(SKILL, name, "owner")
	if owner is None or (owner != me and me != "Administrator"):
		return {}
	_existing_shared_name, effective_scope = _effective_shared_scope(name)
	rows = frappe.get_list(
		PROMO,
		filters={"skill": name, "owner": me},
		fields=[
			"name",
			"status",
			"from_scope",
			"to_scope",
			"target_role",
			"note",
			"reviewer",
			"decided_at",
			"decision_note",
			"creation",
		],
		order_by="creation desc",
		limit=1,
	)
	if not rows:
		return {"effective_scope": effective_scope}
	r = rows[0]
	return {
		"name": r.name,
		"status": r.status or "",
		"from_scope": r.from_scope or "",
		"to_scope": r.to_scope or "",
		"target_role": r.target_role or "",
		"target_roles": _promotion_roles(r.name, r.target_role or ""),
		"note": r.note or "",
		"reviewer": r.reviewer or "",
		"reviewer_name": _full_name(r.reviewer) if r.reviewer else "",
		"decided_at": str(r.decided_at or ""),
		"decision_note": r.decision_note or "",
		"created": str(r.creation or ""),
		"effective_scope": effective_scope,
	}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def promotable_target_roles() -> dict:
	"""Role options for the promotion requester's Role picker: the caller's OWN
	desk roles, minus non-targetable system roles. A requester can only sensibly
	ask to widen a skill to a team they belong to; the reviewer makes the final
	call. Reuses the wiki's ``_NON_TARGETABLE_ROLES`` vocabulary so skill- and
	wiki-promotion requesters speak ONE consistent role language (the wiki
	reviewer-side ``manageable_roles`` is a CURATOR concept — empty for a plain
	user — and is the wrong source for a requester). Returns ``{roles: [...]}``.

	Gated with ``@require_jarvis_user`` (SAR-2) — no cross-user leak (it only
	ever reflects the caller's OWN session roles), but it carries the module's
	name-your-caller gate for surface uniformity with every sibling read."""
	return {"roles": skill_permissions.own_targetable_roles(frappe.session.user)}


# --------------------------------------------------------------------------- #
# Apply (explicit push to the container, via admin → fleet)
# --------------------------------------------------------------------------- #
@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_custom_skills_sync_status() -> dict:
	"""Lightweight poller mirroring onboarding.get_llm_sync_status."""
	return _custom_sync_status()


def _custom_sync_status() -> dict:
	"""Undecorated core of :func:`get_custom_skills_sync_status`. Split out so the
	reviewer Apply board (``learned_api._cutover_custom_sync_status``, reached from
	``get_learned_apply_status`` under ``_REVIEWER_ROLES``) can read the custom sync
	pair without tripping the ``@require_jarvis_user`` HTTP gate — a read of two
	``Jarvis Settings`` fields the reviewer is already authorized to see."""
	s = frappe.get_single(_SETTINGS)
	status = s.get("custom_skills_sync_status") or ""
	return {
		"last_sync_at": str(s.get("custom_skills_synced_at") or ""),
		"last_sync_status": status,
		"pending": status.startswith("pending:"),
	}


@frappe.whitelist(methods=["POST"])
def apply_custom_skills() -> dict:
	"""Push all enabled skills to the assistant (one restart). Explicit action.

	Reviewer/admin-gated (security review PART 2 TASK 12): a bench-wide push
	reconciles + RESTARTS the shared container for EVERY user, so a plain Jarvis
	User (which every backfilled user holds) must not be able to trigger it (DoS +
	it is what forces any Org skill out to all pods). Gated with the skill-reviewer
	set (Jarvis Skill Reviewer / Jarvis Admin / System Manager) — deliberately NOT
	stacked under @require_jarvis_user, since a reviewer/admin may hold neither
	Jarvis User nor System Manager.

	Builds the payload synchronously so size/cap errors surface immediately,
	marks a pending status, then enqueues the deduped worker (mirrors
	``JarvisSettings.on_update``). ``strict=True``: this is the interactive
	endpoint - a human is present to act on the over-cap error, so raise
	instead of truncating (the unattended worker below stays graceful).
	"""
	from jarvis.permissions import require_skill_reviewer

	require_skill_reviewer()
	return _apply_custom_skills_impl()


def _apply_custom_skills_impl() -> dict:
	"""Undecorated core of :func:`apply_custom_skills`. Split out so a caller
	already authorized by its own gate can reconcile the shared catalog without
	re-checking the reviewer gate (the bulk-delete path only invokes it for a
	reviewer)."""
	skills = build_push_payload(strict=True)
	frappe.db.set_single_value(_SETTINGS, "custom_skills_sync_status", "pending: applying skills")
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- visible to the job before enqueue
	run_inline = bool(frappe.flags.in_test or frappe.flags.run_admin_sync_inline)
	frappe.enqueue(
		"jarvis.chat.custom_skills_api._enqueued_push_custom_skills",
		queue="long",
		timeout=180,
		enqueue_after_commit=not run_inline,
		now=run_inline,
		job_id=_PUSH_JOB_ID,
		deduplicate=True,
	)
	return {"ok": True, "custom_skills_sync_status": "pending: applying skills", "count": len(skills)}


def _enqueued_push_custom_skills(confirm: int = 0) -> None:
	"""Background worker: push the enabled skills via admin → fleet → container.

	Re-builds the payload fresh (never trust a payload passed across the queue
	boundary) and mirrors ``_sync_via_admin``'s try/except/finally so the status
	never stays at ``pending:`` forever. ``strict=False``: this worker also runs
	unattended (post-restart resync), where an over-cap raise would leave a
	rebuilt container skill-less - truncate gracefully instead (the build logs
	the truncation loudly).

	A push whose answer timed out may have landed: it is re-sent once (``confirm``)
	after the assistant answers again, see ``push_confirm``.
	"""
	from jarvis import admin_client
	from jarvis._redis_lock import redis_lock
	from jarvis.chat import push_confirm

	if confirm:
		push_confirm.wait_for_agent()
	confirm_next = False
	with redis_lock(_LOCK_NAME, timeout_s=180, blocking_timeout_s=60.0) as acquired:
		if not acquired:
			frappe.db.set_single_value(
				_SETTINGS, "custom_skills_sync_status", "failed: skipped (concurrent sync)"
			)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- status survives caller rollback
			return

		terminal_written = False
		try:
			payload, settled = _send_until_settled()
			if settled:
				frappe.db.set_single_value(
					_SETTINGS,
					{
						"custom_skills_synced_at": frappe.utils.now(),
						"custom_skills_sync_status": f"ok (applied {len(payload)} via admin)",
					},
				)
			else:
				_fail("failed: skills changed while they were being applied; apply again")
				frappe.logger("jarvis").info(
					f"custom-skills push not settled: sent {len(payload)} skill(s), the list changed since"
				)
			terminal_written = True
		except admin_client.AdminAuthError as e:
			_fail(f"failed: auth: {e}")
			terminal_written = True
			frappe.log_error(title="Jarvis: custom-skills admin auth failed", message=frappe.get_traceback())
		except admin_client.AdminUnreachableError as e:
			terminal_written = True
			if not confirm and push_confirm.is_unconfirmed(e):
				frappe.db.set_single_value(_SETTINGS, "custom_skills_sync_status", push_confirm.CONFIRMING)
				confirm_next = True
			else:
				_fail(f"failed: admin unreachable: {e}")
				frappe.log_error(
					title="Jarvis: custom-skills admin unreachable", message=frappe.get_traceback()
				)
		except admin_client.AdminRateLimitedError as e:
			retry = getattr(e, "retry_after_seconds", 0) or 0
			retry_str = f"retry_after={retry}s" if retry > 0 else "retry shortly"
			_fail(f"failed: rate-limited; {retry_str}")
			terminal_written = True
		except admin_client.AdminValidationError as e:
			_fail(f"failed: invalid: {e}")
			terminal_written = True
		except Exception:
			# Graceful-resync guard: this worker also runs unattended after a
			# container restart, so ANY exception (build, network class the
			# admin_client doesn't translate, programmer error) must degrade to
			# a logged terminal failure - never a skill-less container with a
			# silent dead job. Mirrors _enqueued_push_learned_skills.
			_fail("failed: unexpected error; see Error Log")
			terminal_written = True
			frappe.log_error(title="Jarvis: custom-skills push failed", message=frappe.get_traceback())
		finally:
			if not terminal_written:
				try:
					_fail("failed: unexpected error; see Error Log")
				except Exception:
					pass
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- terminal status survives later failure
	if confirm_next:
		push_confirm.enqueue_confirm(
			"jarvis.chat.custom_skills_api._enqueued_push_custom_skills", _PUSH_JOB_ID
		)


# How many times one push job sends at most.
_MAX_PUSH_SENDS = 3
# A send can take minutes (the container restarts and is polled for health) and the
# job has one timeout for all of them: it sends again only this soon after it began.
_PUSH_RESEND_WITHIN_S = 60


def _send_until_settled() -> tuple[list, bool]:
	"""Send the push payload, and again while it has changed since: ``(what was last
	sent, whether that is still the current payload)``.

	A skill saved while a push runs is not in what was sent, and the Apply made for it
	was dropped, because an enqueue with this job's id is refused while the job is
	queued or started. So after each send the job commits (ending its snapshot, or it
	would not see rows saved meanwhile) and builds the payload again; a different one
	is sent too, at most ``_MAX_PUSH_SENDS`` sends and only while the job is young
	(``_PUSH_RESEND_WITHIN_S``). Past either limit the answer is "not settled", which
	the next Apply heals."""
	from jarvis import admin_client

	began = time.monotonic()
	payload = build_push_payload(strict=False)
	# A build logs an over-cap truncation; once per job is enough.
	logged = push_is_over_cap()
	for sends in range(1, _MAX_PUSH_SENDS + 1):
		admin_client.post_push_custom_skills(skills=payload)
		sent = payload
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- see rows saved during the send
		payload = build_push_payload(strict=False, log_truncation=not logged)
		logged = logged or push_is_over_cap()
		if payload == sent:
			return sent, True
		if sends == _MAX_PUSH_SENDS or time.monotonic() - began > _PUSH_RESEND_WITHIN_S:
			break
	return sent, False


def _fail(status: str) -> None:
	frappe.db.set_single_value(
		_SETTINGS, {"custom_skills_synced_at": frappe.utils.now(), "custom_skills_sync_status": status}
	)
