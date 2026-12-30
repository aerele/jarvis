"""Jarvis Custom Skill DocType controller.

One row per customer-authored skill. A company-wide row renders to a SKILL.md
(its name, its description and a pointer to the ``jarvis__get_skill`` tool, which
serves the instructions from this row) that is
pushed into the customer's agent container (under the runtime state directory,
relative path ``custom_skills/custom-<slug>/SKILL.md``) and loaded ALONGSIDE the shared
read-only persona skills. Rows are owned by the Frappe user who created them
(``if_owner`` permission); the push itself is bench-global (a Jarvis bench maps
to one customer / one container) and is triggered explicitly via
``jarvis.chat.custom_skills_api.apply_custom_skills``.

All the user-facing validation lives here so it runs on every insert/save
regardless of whether the write came from the SPA, the Desk, or a test.
"""

import re

import frappe
from frappe import _
from frappe.model.document import Document

from jarvis.permissions import (
	ARMED_MACRO_WRITE_FLAG,
	NotRenamable,
	has_jarvis_admin_access,
	refuse_unseen_change,
)

# A skill_name is a bare slug the customer authors (e.g. "invoicing"). It is
# lowercased and must be hyphen-separated alphanumerics. Everywhere it reaches
# agent it is prefixed with ``custom-`` (see chat/custom_skills.py) so it can
# never collide with a shared persona skill name.
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MIN_SLUG_LEN = 3
MAX_SLUG_LEN = 40
MAX_DESC_LEN = 500
MAX_INSTR_LEN = 20000
MAX_SKILLS_PER_OWNER = 25
RESERVED_PREFIX = "custom-"
# Bare-slug prefix reserved for the learning engine's compiled ``learned-<domain>``
# rows. A normal author is blocked from minting a ``learned-selling`` etc. slug so
# they cannot masquerade as a compiled learned skill; only the compiler (which
# sets ``frappe.flags.jarvis_pattern_engine``) or Administrator may author it.
LEARNED_PREFIX = "learned-"

# Scope ladder (security review PART 2 TASK 10), mirroring Jarvis Wiki Page.
SCOPES = ("User", "Role", "Org")

SKILL_DOCTYPE = "Jarvis Custom Skill"

# An admin's hold (``skills_admin_api.admin_hold``). The two columns arrive with a
# migrate; until it has run the doctype does not have them and nothing is held.
HOLD_FIELD = "admin_hold"
HOLD_REASON_FIELD = "admin_hold_reason"
# What a held skill may not be switched to. Switching either OFF stays free.
_HELD_OFF_FIELDS = ("enabled", "allow_approve_run")


class SkillOnHoldError(frappe.ValidationError):
	"""A Jarvis Admin has put the skill on hold."""


def hold_fields_exist() -> bool:
	"""Whether this site's ``Jarvis Custom Skill`` has the hold fields (the migrate ran).
	The doctype's meta, not ``frappe.db.has_column``, for the reasons given on the
	macro's own ``hold_fields_exist``: the meta is this site's own doctype."""
	return bool(frappe.get_meta(SKILL_DOCTYPE).has_field(HOLD_FIELD))


def held_message(reason: str | None) -> str:
	"""The one sentence for "on hold". A message, so HTML: the reason is an admin's
	free text and is escaped here; the SPA reads the reason itself raw."""
	reason = (reason or "").strip()
	if reason:
		return _("An admin has put this skill on hold: {0}. It stays off until an admin releases it.").format(
			frappe.utils.escape_html(reason.rstrip("."))
		)
	return _("An admin has put this skill on hold. It stays off until an admin releases it.")


class FileBoxCreatesError(frappe.ValidationError):
	"""A ``file_box_creates`` File Box can't draft (the editor shows it on that field)."""


def file_box_creates_filters() -> dict:
	"""DocType filters a ``file_box_creates`` must match: a submittable document outside
	the modules an unattended File Box run never writes (the editor's picker lists these)."""
	from jarvis.chat.held_writes import DENIED_MODULES

	return {"is_submittable": 1, "istable": 0, "module": ["not in", sorted(DENIED_MODULES)]}


def _clear_personal_clause_cache(owner: str | None) -> None:
	"""personal_skill_clause (chat/custom_skills.py) caches a per-user count of
	enabled Personal rows for 300s; drop it on any row change so a skill saved
	mid-conversation is announced on the owner's next turn."""
	try:
		from jarvis.chat.custom_skills import personal_skills_cache_key

		frappe.cache().delete_value(personal_skills_cache_key(owner or frappe.session.user))
	except Exception:
		pass


def _clear_pushable_org_rows_memo() -> None:
	"""_pushable_org_rows (chat/custom_skills.py) memoizes its light Org-row scan
	for the rest of the current request; drop it on any row change so a skill
	created, enabled, disabled or promoted mid-request (a promotion
	approval, an admin toggle) is seen by the very next call in the SAME
	request instead of a stale cached scan."""
	try:
		from jarvis.chat.custom_skills import _clear_pushable_org_rows_memo as _clear

		_clear()
	except Exception:
		pass


def _managed_flag_privileged(user: str | None = None) -> bool:
	"""True for writes allowed to touch the engine-owned ``managed_by_learning``
	flag: the compiler (which sets ``frappe.flags.jarvis_pattern_engine``),
	Administrator, or a System Manager. Everyone else is a normal author."""
	if frappe.flags.jarvis_pattern_engine:
		return True
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	return "System Manager" in frappe.get_roles(user)


def user_can_use_skill(skill, user: str | None = None, user_roles: list[str] | None = None) -> bool:
	"""Scope-ladder visibility rule (security review PART 2 TASK 13; the single
	rule every read path — generic REST via the ORM hook, the SPA list/get, the
	plugin find/get tools — now agrees on).

	A user may see/invoke a skill iff they are the owner, are in ``shared_with``,
	or the skill's scope admits them:

	  * ``User``  — owner only (private).
	  * ``Role``  — holders of ``target_role`` (or, for compiler-managed rows /
	    legacy multi-role narrowing, an ``allowed_roles`` intersection).
	  * ``Org``   — everyone, UNLESS ``allowed_roles`` is set (managed learned
	    rows + legacy "Org narrowed by roles"), in which case role-match.

	System Manager and Administrator pass every Role and Org skill, but a private
	(``User``) skill only as its owner or a ``shared_with`` user, like anyone else
	(jarvis-admin-v2#720, D6): this rule decides what an assistant may fetch, and an
	admin's assistant must not read a colleague's private skill. Administrator is
	treated as a System Manager here. Desk read/list is unaffected:
	``skill_permissions`` passes a System Manager before it reaches this rule.

	``skill`` may be a Document
	or any dict-like row; child tables absent from a ``frappe.get_all`` row are
	fetched by parent name. Instruction-level enforcement — see TASK 11 for why
	role-restricted skills must ALSO be kept off the shared container push (their
	name and description would show to every user's agent).
	"""
	user = user or frappe.session.user
	if (skill.get("owner") or "") == user:
		return True
	scope = skill_scope(skill)
	if scope == "User":
		# Private: a share is the only way in, for a System Manager too.
		return _shared_with(skill, user)
	if user == "Administrator":
		return True
	if user_roles is None:
		user_roles = frappe.get_roles(user)
	if "System Manager" in user_roles or _shared_with(skill, user):
		return True
	return scope_admits(skill, "Role" if scope == "Role" else "Org", user_roles)


def skill_scope(skill) -> str:
	"""``skill``'s ladder scope. NULL/empty is Org (pre-migration rows); "Personal"
	is the pre-ladder spelling of User (safe until the migration backfills the DB)."""
	scope = (skill.get("scope") or "Org").strip() or "Org"
	return "User" if scope == "Personal" else scope


def _shared_with(skill, user: str) -> bool:
	return user in _child_values(skill, "shared_with", "user", "Jarvis Custom Skill Share")


def scope_admits(skill, scope: str, user_roles) -> bool:
	"""The Role/Org audience rule of the scope ladder: a Role skill admits holders of
	``target_role`` (or of an ``allowed_roles`` role); an Org skill admits everyone
	unless ``allowed_roles`` narrows it. Any other scope admits nobody."""
	if scope not in ("Role", "Org"):
		return False
	roles = set(user_roles)
	allowed = set(_child_values(skill, "allowed_roles", "role", "Jarvis Custom Skill Allowed Role"))
	if scope == "Role":
		target_role = (skill.get("target_role") or "").strip()
		if target_role and target_role in roles:
			return True
		return bool(allowed & roles)
	return not allowed or bool(allowed & roles)


def _child_values(skill, fieldname: str, value_field: str, child_doctype: str) -> list[str]:
	rows = skill.get(fieldname)
	if rows is None:
		# Row without child tables loaded: fall back to a parent lookup.
		parent = skill.get("name")
		if not parent:
			return []
		return frappe.get_all(
			child_doctype,
			filters={"parenttype": SKILL_DOCTYPE, "parent": parent},
			pluck=value_field,
		)
	values = []
	for row in rows:
		value = (
			row
			if isinstance(row, str)
			else (row.get(value_field) if hasattr(row, "get") else getattr(row, value_field, None))
		)
		if value:
			values.append(value)
	return values


def prefetch_child_values(skills: list) -> None:
	"""Batch-load ``shared_with`` + ``allowed_roles`` onto a list of skill rows so
	``user_can_use_skill``'s per-row ``_child_values`` fallback does not fire.

	find_skills / get_skill fetch scalar-only candidate rows (no child tables), so
	each row would otherwise trigger up to two per-row ``get_all`` lookups inside
	the visibility check (an N+1). This resolves both child tables for the whole
	batch in two queries and attaches the results in place.

	Contract (must match ``_child_values`` exactly):
	- Seed EVERY row with a list (``[]`` when it has no child rows). A MISSING key
	  leaves ``skill.get(fieldname)`` as ``None`` → the per-row fallback re-fires,
	  silently undoing the batch.
	- Keep ``parenttype=SKILL_DOCTYPE``: ``Jarvis Custom Skill Allowed Role`` is a
	  child of BOTH this doctype and Jarvis Skill Promotion Request, so a bare
	  ``parent in names`` could pull a promotion request's rows.
	- Drop falsy values, mirroring ``_child_values``' ``if value`` filter.

	Pointless for a single-row batch, and for an Administrator / System Manager
	unless a row is another user's private skill: they pass every Role and Org row
	before any child read (``find_skills._maybe_prefetch_children`` gates this).
	"""
	names = [s.get("name") for s in skills if s.get("name")]
	if not names:
		return
	shares = _batch_child_values(names, "Jarvis Custom Skill Share", "user")
	roles = _batch_child_values(names, "Jarvis Custom Skill Allowed Role", "role")
	for s in skills:
		name = s.get("name")
		s["shared_with"] = shares.get(name, [])
		s["allowed_roles"] = roles.get(name, [])


def _batch_child_values(names: list, child_doctype: str, value_field: str) -> dict:
	"""``{parent: [value, ...]}`` for ``child_doctype`` rows under ``names``, in one
	query, scoped by ``parenttype``.

	The ``if value`` drop matches ``_child_values``' LIST branch (which every
	batch-attached row goes through) — the authoritative filter also used on the
	SPA/ORM Document path. Both child fields (``user``/``role``) are ``reqd: 1``
	and the controller writes only non-empty values, so a falsy value is not
	reachable through any app write; the filter is defensive alignment, not a
	behaviour change for real data."""
	grouped: dict = {}
	for row in frappe.get_all(
		child_doctype,
		filters={"parenttype": SKILL_DOCTYPE, "parent": ["in", names]},
		fields=["parent", value_field],
	):
		value = row.get(value_field)
		if value:
			grouped.setdefault(row.parent, []).append(value)
	return grouped


def _refuse_an_armed_macro_write():
	"""An armed macro's uncarded write never changes a skill: its steps apply skills,
	and a run that rewrote one would change what its own later runs follow. The gate
	parks such a call for a card (``api._writes_skill_config``); this refuses one it
	could not read (a Server Script, a whitelisted method that saves a skill).
	``permissions.refuse_unseen_change`` is the same rule for every uncarded mode."""
	if frappe.flags.get(ARMED_MACRO_WRITE_FLAG):
		frappe.throw(
			_("A macro that runs without asking for confirmation cannot change a skill."),
			frappe.PermissionError,
		)


class JarvisCustomSkill(NotRenamable, Document):
	def validate(self):
		_refuse_an_armed_macro_write()
		refuse_unseen_change(self)
		self._guard_admin_hold()
		self._validate_slug()
		self._validate_scope()
		self._guard_new_scope()
		self._guard_scope_change()
		self._guard_content_change()
		self._validate_lengths()
		self._validate_file_box_creates()
		self._validate_unique_per_owner()
		self._validate_shared_slug_unique()
		self._validate_owner_cap()
		self._guard_managed_flag()
		self._guard_allow_approve_run_enable()

	def on_update(self):
		_clear_personal_clause_cache(self.owner)
		_clear_pushable_org_rows_memo()
		self._sync_slug_reservation()

	def on_trash(self):
		_refuse_an_armed_macro_write()
		refuse_unseen_change(self)
		_clear_personal_clause_cache(self.owner)
		_clear_pushable_org_rows_memo()
		self._release_slug_reservation()

	def _guard_admin_hold(self):
		"""The hold is an admin's, never the owner's. Only the admin verbs write it, with
		a raw write that never reaches ``validate``; so whatever a save carries in the
		two fields is not theirs and the stored value wins: a form save, REST, a Data
		Import, a Desk Duplicate (an insert, where "stored" is "not held"). Permlevel 1
		with no writer does the same for a plain user's save, but not for one that
		ignores permissions or comes from Administrator; this does.

		While held, the save may not switch the skill on or arm it, judged against the
		STORED value: the SPA form always sends both switches and never a timestamp, so
		this, not ``modified``, is what refuses a form loaded before the hold."""
		if not hold_fields_exist():
			return
		before = self.get_doc_before_save()
		# As stored, NULL included: this doctype tracks changes.
		self.set(HOLD_FIELD, before.get(HOLD_FIELD) if before else 0)
		self.set(HOLD_REASON_FIELD, before.get(HOLD_REASON_FIELD) if before else None)
		if not frappe.utils.cint(self.get(HOLD_FIELD)):
			return
		for field in _HELD_OFF_FIELDS:
			if frappe.utils.cint(self.get(field)) and not frappe.utils.cint(before.get(field)):
				frappe.throw(held_message(self.get(HOLD_REASON_FIELD)), SkillOnHoldError)

	def _sync_slug_reservation(self):
		"""Keep the DB-unique shared-slug reservation (SR4-2) in step with this row on
		EVERY write path - on_update fires on both insert and save, so the SPA, the
		Desk, the tools, the promotion approval and the insight-apply create all pass
		through here. A shared (Role/Org) skill RESERVES its slug: the reservation
		doctype's name IS the slug, so the primary key makes a duplicate shared slug
		impossible regardless of path or concurrency - the hard guarantee under the fast
		belt query in ``_validate_shared_slug_unique``. A rename releases the old slug
		and reserves the new one; narrowing back to User releases it via the old-slug
		branch below. A merely-disabled shared skill KEEPS its reservation - the slug
		stays claimed so re-enabling it can never collide."""
		from jarvis.chat.custom_skills import release_shared_slug, reserve_shared_slug

		new_slug = (self.skill_name or "").strip().lower()
		new_shared = self.scope in ("Role", "Org")
		before = self.get_doc_before_save()
		if before is not None:
			old_slug = (before.skill_name or "").strip().lower()
			# On a rename, or when this row narrows out of the shared scopes, drop the
			# reservation it previously held under its old slug. release_shared_slug is a
			# no-op unless THIS row is the recorded holder, so a User row never releases a
			# shared row's reservation.
			if old_slug and (old_slug != new_slug or not new_shared):
				release_shared_slug(old_slug, self.name)
		if new_shared and new_slug:
			reserve_shared_slug(new_slug, self.name)

	def _release_slug_reservation(self):
		"""Release this row's shared-slug reservation when it is deleted (SR4-2). Keyed
		on the holder pointer, so deleting a User row that shadows a shared slug is a
		safe no-op."""
		from jarvis.chat.custom_skills import release_shared_slug

		release_shared_slug((self.skill_name or "").strip().lower(), self.name)

	def _validate_scope(self):
		# Scope ladder {User, Role, Org} (security review PART 2 TASK 10). NEW rows
		# default to User (private-first); pre-migration rows carry legacy scopes,
		# so a blank scope on an EXISTING row reads as Org (its historical meaning)
		# while a blank scope on a fresh insert defaults to User. "Personal" is the
		# pre-ladder spelling of User.
		raw = (self.scope or "").strip()
		if raw == "Personal":
			raw = "User"
		if not raw:
			raw = "User" if self.is_new() else "Org"
		self.scope = raw
		if self.scope not in SCOPES:
			frappe.throw(_("Scope must be one of {0}.").format(", ".join(SCOPES)))
		if self.scope == "Role":
			self.target_role = (self.target_role or "").strip() or None
			if not self.target_role:
				frappe.throw(_("Role-scope skills need a Target Role."))
			# The audience of a Role skill is its ``allowed_roles`` set; ``target_role``
			# is the primary and MUST be one of them. Every path that answers "which
			# skills may this user invoke" (``_role_scoped_invocable_names`` + the /slug
			# clause + the list query) matches on the child rows, and ``user_can_use_skill``
			# OR-s target_role with the allowed_roles intersection - so mirroring here is
			# what keeps the invocation plane honest.
			#
			# Multi-role (issue #478 extended): a promotion materializes the FULL role
			# set with target_role = its first, and we KEEP that set. But a single-role
			# create, or a Desk/REST re-target where target_role is changed to a role NOT
			# in the current set, self-heals to exactly ``[target_role]`` - so re-pointing
			# still drops stale roles the reviewer targeted away from, and a mismatched or
			# empty set can never leave the audience wider than intended. Compiler-managed
			# rows are pinned to Org scope and never reach this branch, so their multi-role
			# allowed_roles is untouched.
			existing = [
				(r.role or "").strip() for r in (self.get("allowed_roles") or []) if (r.role or "").strip()
			]
			if self.target_role in existing:
				seen: set[str] = set()
				ordered: list[str] = []
				for r in existing:
					if r not in seen:
						seen.add(r)
						ordered.append(r)
				self.set("allowed_roles", [{"role": r} for r in ordered])
			else:
				self.set("allowed_roles", [{"role": self.target_role}])
		elif self.scope == "User":
			# A private skill has no role audience — clear both so a stray
			# allowed_roles/target_role can never leak it to role-holders (TASK 13
			# U1: no silent Personal+roles no-op).
			self.target_role = None
			if not frappe.flags.jarvis_pattern_engine:
				self.set("allowed_roles", [])
		else:  # Org
			self.target_role = None

	def _scope_change_authorized(self) -> bool:
		"""Who may WIDEN a skill's scope (mint or promote it to Role/Org): the
		learning compiler (engine flag), Administrator, or a skill reviewer
		(Jarvis Skill Reviewer / Jarvis Admin / System Manager — TASK 15 set).
		A normal owner may only ever create/keep a User-scope skill; widening is
		reviewer-gated (the promotion workflow), never a self-service field flip."""
		if frappe.flags.jarvis_pattern_engine:
			return True
		from jarvis.permissions import is_skill_reviewer

		return is_skill_reviewer(frappe.session.user)

	def _guard_new_scope(self):
		"""Block a non-reviewer from CREATING a skill directly at Role/Org scope
		(the [E1]/[O1] self-service org-escalation the review flagged) — closes the
		generic-REST insert + the create_custom_skill tool's scope arg at the
		controller, so it holds no matter which door the insert comes through.
		New skills default to User; Role/Org creation needs the reviewer set."""
		if not self.is_new():
			return
		if self.scope in ("Role", "Org") and not self._scope_change_authorized():
			frappe.throw(
				_(
					"New skills are private (User scope); promoting to Role or Org "
					"needs a reviewer's approval."
				),
				frappe.PermissionError,
			)

	def _guard_scope_change(self):
		"""Only a reviewer (or the compiler) may re-scope or re-target an EXISTING
		skill — anything else would let an owner widen their own skill bench-wide
		via a save path (SPA, frappe.client.set_value, a raw controller write).
		Runs regardless of ignore_permissions, exactly like the Wiki page guard
		(jarvis_wiki_page._guard_scope_change), because the reviewer promotion
		writes save with ignore_permissions=True."""
		if self.is_new():
			return
		prev = frappe.db.get_value(self.doctype, self.name, ["scope", "target_role"], as_dict=True)
		if not prev:
			return
		prev_scope = (prev.scope or "").strip() or "Org"
		if self.scope == prev_scope and (self.target_role or None) == (prev.target_role or None):
			return
		if self._scope_change_authorized():
			return
		# Owner-initiated NARROWING (strictly fewer viewers down the User<Role<Org
		# ladder) is always safe — it reduces exposure — so the owner may
		# self-demote without a reviewer (e.g. un-publish an Org skill back to
		# private). WIDENING and lateral Role re-targeting stay reviewer-gated.
		# (Of the narrowings only the one to User goes through in the end: one to a
		# Role names a new audience, which ``_guard_content_change`` binds to review.)
		rank = {"User": 0, "Role": 1, "Org": 2}
		is_owner = (self.owner or "") == frappe.session.user
		if is_owner and rank.get(self.scope, 2) < rank.get(prev_scope, 2):
			return
		frappe.throw(
			_(
				"Only a reviewer can widen the scope or change the audience of an "
				"existing skill. Request a promotion instead."
			),
			frappe.PermissionError,
		)

	def _guard_content_change(self):
		"""Only a reviewer (or the compiler) may change the CONTENT of an existing
		Role/Org skill — the instructions, description, user-invocable flag or File
		Box routing (target doctype, re-enabling) the shared audience runs — or what
		decides WHO is told it and under which name: its name, switching it back on,
		and its audience (target role, allowed roles, a person added to the share
		list). ``get_skill`` serves a reviewed
		row before anyone's own of the same name, so each of those takes effect for
		the whole audience on the next fetch. Switching it off stays free. Without
		this, a promotion could be approved against a
		reviewed body and then have its instructions rewritten afterwards (or a hidden
		tail slipped in) with no second review — the four-eyes bypass Codex flagged
		(CDX-SP-1). Siblings _guard_new_scope / _guard_scope_change bind the SCOPE to
		review; this binds the CONTENT. Runs regardless of ignore_permissions (like
		the scope guard) because the reviewer promotion / insight-apply writes save
		with ignore_permissions=True. A private (User) skill is unguarded — its owner
		edits it freely; only widening to Role/Org needs a reviewer, and the guard
		then locks that reviewed content."""
		if self.is_new():
			return
		if self.scope not in ("Role", "Org"):
			return
		if self._scope_change_authorized():
			return
		from jarvis.chat.pending_actions._store import filebox_migrated

		fields = ["instructions", "description", "user_invocable", "skill_name", "enabled", "target_role"]
		file_box = filebox_migrated()  # code may be served ahead of the File Box columns
		if file_box:
			fields += ["file_box_creates", "use_in_file_box"]
		prev = frappe.db.get_value(self.doctype, self.name, fields, as_dict=True)
		if not prev:
			return
		# File Box: the target doctype, and opting back in (0 -> 1); opting out is free.
		changed = (
			(self.instructions or "") != (prev.instructions or "")
			or (self.description or "") != (prev.description or "")
			or int(self.user_invocable or 0) != int(prev.user_invocable or 0)
			or (self.skill_name or "") != (prev.skill_name or "")
			or (int(self.enabled or 0) and not int(prev.enabled or 0))
			or self._audience_changed(prev.target_role)
			or self._share_added()
			or (
				file_box
				and (
					(self.get("file_box_creates") or "") != (prev.file_box_creates or "")
					or (int(self.get("use_in_file_box") or 0) and not int(prev.use_in_file_box or 0))
				)
			)
		)
		if not changed:
			return
		frappe.throw(
			_(
				"This skill is shared (Role/Org). Only a skill reviewer can change its name, description, "
				"instructions, audience or File Box settings, or switch it back on. "
				"Ask a skill reviewer to make the change."
			),
			frappe.PermissionError,
		)

	def _audience_changed(self, stored_target_role) -> bool:
		"""Whether this save changes who the skill reaches: its target role and its
		``allowed_roles`` rows, taken together on each side.

		``_validate_scope`` has already run and, for a Role skill, rewrites the rows
		so they hold the target role: it adds it to an empty set and replaces a set
		that lacks it. Neither is the user's change, so the stored side is read the
		same way, or the owner of such an old skill could no longer save it at all,
		not even to switch it off."""
		stored = self._stored_child_values("allowed_roles", "role", "Jarvis Custom Skill Allowed Role")
		if stored_target_role and stored_target_role not in stored:
			stored = set()
		now = {r.role for r in self.get("allowed_roles") or []}
		return (stored | {stored_target_role or ""}) != (now | {self.target_role or ""})

	def _share_added(self) -> bool:
		"""Whether this save shares the skill with someone it was not shared with: a
		share reaches a person whatever their roles, so on a Role/Org skill it widens
		the audience like an added role. Taking a share away stays free."""
		now = {r.user for r in self.get("shared_with") or []}
		if not now:
			return False
		return bool(now - self._stored_child_values("shared_with", "user", "Jarvis Custom Skill Share"))

	def _stored_child_values(self, fieldname: str, column: str, child_doctype: str) -> set:
		"""The values one child table holds in the database: off the copy Frappe loads
		at the start of every save (``get_doc_before_save``). When there is none
		(``validate`` called on an object that was never saved) it reads them."""
		before = self.get_doc_before_save()
		if before is not None:
			return {row.get(column) for row in before.get(fieldname) or []}
		return set(
			frappe.get_all(
				child_doctype, filters={"parent": self.name, "parenttype": self.doctype}, pluck=column
			)
		)

	def _validate_slug(self):
		self.skill_name = (self.skill_name or "").strip().lower()
		if not self.skill_name:
			frappe.throw(_("Skill name is required."))
		if self.skill_name.startswith(RESERVED_PREFIX):
			frappe.throw(
				_("Skill name must not start with '{0}' (added automatically).").format(RESERVED_PREFIX)
			)
		# ``learned-`` is engine-only: the compiler authors ``learned-<domain>``
		# rows as Administrator under the engine flag; block every other author so
		# a customer cannot forge a skill that looks compiler-managed.
		if self.skill_name.startswith(LEARNED_PREFIX) and not (
			frappe.flags.jarvis_pattern_engine or frappe.session.user == "Administrator"
		):
			frappe.throw(
				_(
					"Skill name must not start with '{0}' (reserved for skills the learning engine manages)."
				).format(LEARNED_PREFIX)
			)
		if not (MIN_SLUG_LEN <= len(self.skill_name) <= MAX_SLUG_LEN):
			frappe.throw(_("Skill name must be {0}-{1} characters.").format(MIN_SLUG_LEN, MAX_SLUG_LEN))
		if not SLUG_RE.fullmatch(self.skill_name):
			frappe.throw(
				_(
					"Skill name may only contain lowercase letters, digits and "
					"single hyphens (e.g. 'monthly-close')."
				)
			)

	def _validate_lengths(self):
		self.description = (self.description or "").strip()
		self.instructions = (self.instructions or "").strip()
		if not self.description:
			frappe.throw(_("Description is required."))
		if not self.instructions:
			frappe.throw(_("Instructions are required."))
		if len(self.description) > MAX_DESC_LEN:
			frappe.throw(_("Description must be at most {0} characters.").format(MAX_DESC_LEN))
		if len(self.instructions) > MAX_INSTR_LEN:
			frappe.throw(_("Instructions must be at most {0} characters.").format(MAX_INSTR_LEN))

	def _validate_file_box_creates(self):
		"""The File Box target must be a document a File Box run may draft: submittable
		and outside the modules an unattended run never writes."""
		if not self.get("file_box_creates"):
			return
		if not frappe.db.exists("DocType", {"name": self.file_box_creates, **file_box_creates_filters()}):
			frappe.throw(
				_(
					"File Box creates must be a submittable document type File Box may draft (e.g. {0})."
				).format("Purchase Invoice"),
				FileBoxCreatesError,
			)

	def _validate_unique_per_owner(self):
		# Frappe's field-level ``unique`` is global, not per-owner; enforce
		# (owner, skill_name) uniqueness here so two customers can both have a
		# skill named "invoicing".
		owner = self.owner or frappe.session.user
		# R2-SP-3a: a reviewer-approved promotion materializes the shared copy under
		# the SYSTEM identity (MANAGED_OWNER), but frappe's insert forces ``owner`` to
		# the acting reviewer's session before this validate runs, then the endpoint
		# reassigns it. Validate uniqueness against the FINAL system owner instead, so
		# (a) the check catches a real duplicate Administrator-owned shared slug BEFORE
		# commit (never insert-then-reassign into a collision), and (b) a reviewer who
		# happens to own a private skill of the same slug does not spuriously block a
		# legitimate promotion.
		if frappe.flags.jarvis_promotion_materialize:
			from jarvis.chat.custom_skills import MANAGED_OWNER

			owner = MANAGED_OWNER
		# #595 code review: a materialized shared copy (scope Role/Org) is a
		# SEPARATE row from its private lineage source (``source_skill``), owned by
		# the system identity (MANAGED_OWNER) rather than the requester - but when
		# the requester's OWN owner happens to already be MANAGED_OWNER (an
		# Administrator-owned private skill), the copy and its own source collide
		# on this exact (owner, skill_name) check. Exempt the LINEAGE PAIR only
		# (not the whole cross-tier check): every chooser of a row by name
		# (``jarvis.tools.get_skill.served``) assumes an owner has at most one row
		# of a name, so an UNRELATED duplicate name under the same owner is still a
		# real ambiguity and stays rejected here. Symmetric so it also holds on a later save of
		# the PRIVATE source itself (self.source_skill is empty there; look up
		# anything descended FROM self instead).
		exclude_names = {self.name or ""}
		if self.source_skill:
			exclude_names.add(self.source_skill)
		elif self.name:
			exclude_names.update(
				frappe.get_list(
					"Jarvis Custom Skill",
					filters={"source_skill": self.name},
					pluck="name",
					ignore_permissions=True,
				)
			)
		clash = frappe.db.exists(
			"Jarvis Custom Skill",
			{
				"owner": owner,
				"skill_name": self.skill_name,
				"name": ["not in", list(exclude_names)],
			},
		)
		if clash:
			frappe.throw(_("You already have a skill named '{0}'.").format(self.skill_name))

	def _validate_shared_slug_unique(self):
		# R3-SP-1: GLOBAL uniqueness of ``skill_name`` among SHARED (Role/Org) skills.
		# ``_validate_unique_per_owner`` above only enforces ``(owner, skill_name)``;
		# but the container writes ONE ``custom-<slug>`` dir per authored slug, so at
		# most one SHARED copy may carry a given slug REGARDLESS of owner. Two shared
		# rows with the same slug reached through DIFFERENT authorized paths — a
		# System-Manager-owned direct Org create + an Administrator-owned promoted copy,
		# or an insight-apply-created Role row + a promotion — would collide on that one
		# dir and corrupt the push budget. So enforce the true invariant here: it runs
		# on EVERY shared-scope create/rename (not just promotion), since ``validate``
		# fires on every insert/save through the SPA, the Desk, the tools or a test.
		#
		# Only a NEW duplicate is blocked; an in-place UPDATE of an existing shared row
		# (insight-apply, a supersede-in-place promotion) excludes SELF via ``name !=``,
		# so legitimately editing the one shared copy of a slug is never blocked.
		#
		# ``("in", ("Role", "Org", ""))`` — not ``("not in", ("User", "Personal"))`` —
		# because db_query wraps the ``in`` operator in ``ifnull(scope, '')``, so a
		# legacy NULL-scope row (which means Org) matches the ``""`` entry; a ``!=`` /
		# ``not in`` would silently drop those NULL rows (NULL != 'User' is NULL, not
		# true), letting a legacy-shadowed duplicate slip through.
		if self.scope not in ("Role", "Org"):
			return
		clash = frappe.get_all(
			SKILL_DOCTYPE,
			filters={
				"skill_name": self.skill_name,
				"scope": ("in", ("Role", "Org", "")),
				"name": ("!=", self.name or ""),
			},
			pluck="name",
			limit=1,
		)
		if clash:
			frappe.throw(
				_(
					"A shared skill named '{0}' already exists. Two Role/Org skills cannot "
					"share a name. Rename one, or edit the existing shared skill instead."
				).format(self.skill_name)
			)

	def _validate_owner_cap(self):
		if not self.is_new():
			return
		# The reviewer-approved promotion materializes the shared Role/Org copy under
		# a system owner (see custom_skills_api.decide_skill_promotion); that copy is
		# not user hoarding, and the org-wide push budget (MAX_SKILLS_PER_PUSH) already
		# bounds the shared catalog, so the per-owner cap must not block a legitimate
		# approval once the system identity accumulates enough promoted skills.
		if frappe.flags.jarvis_promotion_materialize:
			return
		owner = self.owner or frappe.session.user
		count = frappe.db.count("Jarvis Custom Skill", {"owner": owner})
		if count >= MAX_SKILLS_PER_OWNER:
			frappe.throw(_("You can have at most {0} custom skills.").format(MAX_SKILLS_PER_OWNER))

	def _guard_managed_flag(self):
		"""``managed_by_learning`` is engine-owned (plan section 6.6 security).

		Without this guard a non-privileged owner could flip the flag to 1 on
		their OWN row via ``frappe.client.set_value`` / REST (the field carries no
		permlevel), and ``learned_skill_clause`` would then inject that rogue skill
		into EVERY user's chat turn. Only the compiler (engine flag), Administrator
		or a System Manager may set or change it; a normal author is frozen at its
		stored value (0 for their own rows)."""
		if _managed_flag_privileged():
			return
		new_val = 1 if self.managed_by_learning else 0
		before = self.get_doc_before_save()
		old_val = (1 if before.managed_by_learning else 0) if before is not None else 0
		if new_val or new_val != old_val:
			frappe.throw(
				_("Only the learning engine can set 'Managed by Learning'."),
				frappe.PermissionError,
			)

	def _guard_allow_approve_run_enable(self):
		"""``allow_approve_run`` arms this skill for the "Approve & run" flow
		(design doc D-CONTROL): once armed, a declared 2+-step plan run of this
		skill offers a single approval that opens an uncarded run of the explicit
		``_SKILL_AUTORUN_COVERED`` allowlist for the rest of that run (mirrors the
		macro's ``skip_confirmation`` arming - see ``jarvis_macro._guard_skip_
		confirmation_enable``). Only a Jarvis Admin / System Manager may enable
		it - a plain owner may author and invoke their own skill but must not
		self-grant the autorun bypass.

		Only the 0/unset -> 1 transition is gated; disabling and every other edit
		(including editing instructions while it stays on - the arm persists
		across content edits by design, same D6 trust model as the macro) are
		free for the owner. The toggle IS the kill switch: un-arming is instant,
		admin-only to turn on, free to turn off, no deploy needed."""
		if not self.allow_approve_run:
			return
		previous = self.get_doc_before_save()
		if previous and bool(previous.allow_approve_run):
			return
		# Never from a tool call, whoever the chat belongs to: the assistant would be
		# deciding what it may later do unasked. (A confirmed card is a tool call too.)
		# A job a tool call queued carries the guard's scope, not the dispatch depth.
		from jarvis.tools import _write_risk
		from jarvis.tools.registry import in_tool_dispatch

		if in_tool_dispatch() or _write_risk.in_guarded_call():
			frappe.throw(
				_("Approve & run is switched on from the skill's own page, not from chat."),
				frappe.PermissionError,
			)
		if not has_jarvis_admin_access(frappe.session.user):
			frappe.throw(
				_("Enabling Approve & run requires a Jarvis Admin or System Manager role."),
				frappe.PermissionError,
			)
