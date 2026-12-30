"""Security review PART 2 — exploit reproductions + fix proofs.

Covers the Custom Skill scope ladder + guards + ORM hook (TASK 10, 13), the
role-restricted-body push exclusion (TASK 11), the reviewer/admin apply gate
(TASK 12), the wiki-promotion-request generic-REST leak (TASK 14), the
personalise-origin scrub provenance (TASK 16), the personalise-question
`user`-keyed ORM hook (TASK 17) and four-eyes on promotion (TASK 19).

Every test runs inside the FrappeTestCase transaction (rolled back), and each
exploit is exercised through the SAME door a real attacker would use — a
perm-checked ``doc.insert()`` / ``doc.save()`` (the generic-REST path) or the
whitelisted endpoint — NOT ``ignore_permissions`` (which would mask the gate).
"""

from __future__ import annotations

import contextlib
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat.custom_skills import build_push_payload, prefixed_slug
from jarvis.tests._role_guard import enforced_role_guards

SKILL = "Jarvis Custom Skill"
RESV = "Jarvis Shared Skill Slug"
WIKI = "Jarvis Wiki Page"
WIKI_PROMO = "Jarvis Wiki Promotion Request"
SKILL_PROMO = "Jarvis Skill Promotion Request"
QUESTION = "Jarvis Personalise Question"

REVIEWER = "p2-reviewer@example.com"
USER_A = "p2-usera@example.com"
USER_B = "p2-userb@example.com"
PFX = "p2sec"


@contextlib.contextmanager
def _as(user: str):
	orig = frappe.session.user
	frappe.set_user(user)
	try:
		yield
	finally:
		frappe.set_user(orig)


@contextlib.contextmanager
def _engine_flag():
	prev = frappe.flags.jarvis_pattern_engine
	frappe.flags.jarvis_pattern_engine = True
	try:
		yield
	finally:
		frappe.flags.jarvis_pattern_engine = prev


def _ensure_user(email: str, roles: list[str]) -> str:
	if not frappe.db.exists("User", email):
		u = frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": PFX,
				"send_welcome_email": 0,
				"enabled": 1,
				"user_type": "System User",
			}
		)
		u.flags.ignore_permissions = True
		u.insert(ignore_permissions=True)
	if frappe.db.get_value("User", email, "user_type") != "System User":
		frappe.db.set_value("User", email, "user_type", "System User")
	# Reload AFTER the db.set_value so add/remove_roles don't trip the timestamp
	# concurrency check; each roles mutation saves, so reload between them.
	if "System Manager" in set(frappe.get_roles(email)):
		frappe.get_doc("User", email).remove_roles("System Manager")
	add = [r for r in roles if r not in set(frappe.get_roles(email))]
	if add:
		frappe.get_doc("User", email).add_roles(*add)
	return email


def _sweep():
	"""Committing cleanup: several endpoints under test call frappe.db.commit()
	(approve/promote), so their rows survive the per-test rollback and would
	otherwise pollute later runs (and trip the unique pattern_key). Roll back
	uncommitted work first, then hard-delete + commit the committed residue."""
	frappe.db.rollback()
	# Reservation rows (SR4-2) are named after the bare slug, so a PFX-slug reservation
	# is a p2sec-... row; drop them first so the skill delete below never trips over a
	# lingering reservation and so a committed migration reservation is cleaned.
	if frappe.db.table_exists(RESV):
		for n in frappe.get_all(RESV, filters={"slug": ["like", f"{PFX}-%"]}, pluck="name"):
			frappe.delete_doc(RESV, n, force=True, ignore_permissions=True)
	for dt, filt in (
		(SKILL, {"skill_name": ["like", f"{PFX}-%"]}),
		(WIKI, {"slug": ["like", f"{PFX}-%"]}),
		("Jarvis Learned Pattern", {"pattern_key": ["like", f"{PFX}-%"]}),
	):
		for n in frappe.get_all(dt, filters=filt, pluck="name"):
			frappe.delete_doc(dt, n, force=True, ignore_permissions=True)
	for dt in (SKILL_PROMO, WIKI_PROMO, QUESTION):
		frappe.db.delete(dt, {"owner": ["in", [REVIEWER, USER_A, USER_B]]})
	frappe.db.commit()


def _mk_skill(
	owner, skill_name, *, scope="User", allowed_roles=None, target_role=None, shared_with=None, enabled=1
):
	"""Mint a skill owned by ``owner`` at any scope (engine flag bypasses the
	creation guard — that guard is proven separately)."""
	with _as(owner), _engine_flag():
		doc = frappe.get_doc(
			{
				"doctype": SKILL,
				"skill_name": skill_name,
				"description": f"{skill_name} desc",
				"instructions": "body",
				"scope": scope,
				"enabled": enabled,
				"user_invocable": 1,
				"target_role": target_role,
				"shared_with": [{"user": u} for u in (shared_with or [])],
				"allowed_roles": [{"role": r} for r in (allowed_roles or [])],
			}
		)
		doc.insert(ignore_permissions=True)
	return doc


class Part2Base(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		_sweep()
		_ensure_user(REVIEWER, ["Jarvis User", "Jarvis Skill Reviewer"])
		_ensure_user(USER_A, ["Jarvis User", "Sales User"])
		_ensure_user(USER_B, ["Jarvis User"])

	def tearDown(self):
		frappe.set_user("Administrator")
		_sweep()
		super().tearDown()


class TestScopeCreationGuard(Part2Base):
	"""TASK 10: new skills default User; a non-reviewer cannot mint or widen a
	Role/Org skill by any door."""

	def test_default_scope_is_user(self):
		with _as(USER_A):
			doc = frappe.get_doc(
				{
					"doctype": SKILL,
					"skill_name": f"{PFX}-default",
					"description": "d",
					"instructions": "i",
				}
			)
			doc.insert()
		self.assertEqual(frappe.db.get_value(SKILL, doc.name, "scope"), "User")

	def test_non_reviewer_cannot_create_org_skill(self):
		with _as(USER_A):
			doc = frappe.get_doc(
				{
					"doctype": SKILL,
					"skill_name": f"{PFX}-orgcreate",
					"description": "d",
					"instructions": "i",
					"scope": "Org",
				}
			)
			with self.assertRaises(frappe.PermissionError):
				doc.insert()

	def test_non_reviewer_cannot_flip_scope_via_save(self):
		# The frappe.client.set_value / REST-PUT path both go through doc.save().
		doc = _mk_skill(USER_A, f"{PFX}-flip", scope="User")
		with _as(USER_A):
			reloaded = frappe.get_doc(SKILL, doc.name)
			reloaded.scope = "Org"
			with self.assertRaises(frappe.PermissionError):
				reloaded.save()
		self.assertEqual(frappe.db.get_value(SKILL, doc.name, "scope"), "User")

	def test_reviewer_can_create_org_skill(self):
		with _as(REVIEWER):
			doc = frappe.get_doc(
				{
					"doctype": SKILL,
					"skill_name": f"{PFX}-revorg",
					"description": "d",
					"instructions": "i",
					"scope": "Org",
				}
			)
			doc.insert()
		self.assertEqual(frappe.db.get_value(SKILL, doc.name, "scope"), "Org")

	def test_tool_caps_scope_at_user(self):
		from jarvis.tools.create_custom_skill import create_custom_skill

		with _as(USER_A):
			out = create_custom_skill(f"{PFX}-toolorg", "desc", "instr", scope="Org")
		self.assertEqual(out["scope"], "User")
		self.assertEqual(frappe.db.get_value(SKILL, out["name"], "scope"), "User")

	def test_owner_can_narrow_own_scope(self):
		# TASK E2: narrowing (Org->User) reduces visibility, so the owner may
		# self-demote without a reviewer; only widening stays reviewer-gated.
		skill = _mk_skill(USER_A, f"{PFX}-narrow", scope="Org")
		with _as(USER_A):
			doc = frappe.get_doc(SKILL, skill.name)
			doc.scope = "User"
			doc.save()
		self.assertEqual(frappe.db.get_value(SKILL, skill.name, "scope"), "User")

	def test_non_owner_update_gets_clear_message(self):
		# TASK E1: a non-owner write is denied with a CLEAR message (not an
		# empty-string PermissionError).
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_B, f"{PFX}-e1", scope="Org")
		with _as(USER_A):
			with self.assertRaises(frappe.PermissionError) as ctx:
				custom_skills_api.update_custom_skill(name=skill.name, description="hax")
		self.assertIn("belongs to someone else", str(ctx.exception))


class TestSkillOrmHook(Part2Base):
	"""TASK 13: generic-REST (get_list) returns the SAME visibility set as the
	tools/SPA — owner OR scope=Org OR scope=Role role-match OR shared."""

	def test_get_list_scopes_to_visible_set(self):
		own = _mk_skill(USER_A, f"{PFX}-own", scope="User")
		org = _mk_skill(USER_B, f"{PFX}-org", scope="Org")
		role = _mk_skill(USER_B, f"{PFX}-role", scope="Role", target_role="Sales User")
		other_private = _mk_skill(USER_B, f"{PFX}-bpriv", scope="User")
		other_role_nomatch = _mk_skill(USER_B, f"{PFX}-rolex", scope="Role", target_role="Stock User")
		shared = _mk_skill(USER_B, f"{PFX}-shared", scope="User", shared_with=[USER_A])

		with _as(USER_A):
			names = set(
				frappe.get_list(
					SKILL, filters={"skill_name": ["like", f"{PFX}-%"]}, pluck="name", limit_page_length=0
				)
			)
		self.assertIn(own.name, names)  # own
		self.assertIn(org.name, names)  # org = everyone
		self.assertIn(role.name, names)  # role-match (USER_A is Sales User)
		self.assertIn(shared.name, names)  # shared with me
		self.assertNotIn(other_private.name, names)  # another user's private
		self.assertNotIn(other_role_nomatch.name, names)  # role I don't hold

	def test_has_permission_denies_foreign_private_read(self):
		bpriv = _mk_skill(USER_B, f"{PFX}-bpriv2", scope="User")
		with _as(USER_A):
			self.assertFalse(frappe.has_permission(SKILL, "read", bpriv.name))
			# write on a foreign row is denied too (owner-only).
			org = _mk_skill(USER_B, f"{PFX}-borg", scope="Org")
			self.assertFalse(frappe.has_permission(SKILL, "write", org.name))


class TestRoleRestrictedPushExclusion(Part2Base):
	"""TASK 11: a role-restricted Org body is never written to the shared,
	role-blind container push."""

	def test_role_restricted_org_skill_excluded_from_push(self):
		_mk_skill(REVIEWER, f"{PFX}-pushplain", scope="Org")
		_mk_skill(REVIEWER, f"{PFX}-pushrestricted", scope="Org", allowed_roles=["Sales User"])
		slugs = {p["slug"] for p in build_push_payload()}
		self.assertIn(prefixed_slug(f"{PFX}-pushplain"), slugs)
		self.assertNotIn(prefixed_slug(f"{PFX}-pushrestricted"), slugs)


class TestApplyGate(Part2Base):
	"""TASK 12: a plain Jarvis User cannot trigger a bench-wide apply."""

	def test_plain_user_apply_denied(self):
		from jarvis.chat import custom_skills_api

		with _as(USER_A):
			with self.assertRaises(frappe.PermissionError):
				custom_skills_api.apply_custom_skills()

	def test_reviewer_apply_passes_gate(self):
		from jarvis.chat import custom_skills_api

		with patch.object(custom_skills_api, "_apply_custom_skills_impl", return_value={"ok": True}) as impl:
			with _as(REVIEWER):
				out = custom_skills_api.apply_custom_skills()
		self.assertTrue(out["ok"])
		impl.assert_called_once()


class TestSkillPromotionWorkflow(Part2Base):
	"""TASK 10 promotion workflow + TASK 19 four-eyes."""

	def test_request_then_reviewer_publishes_shared_copy(self):
		# CDX-SP-1 materialize model: approval PUBLISHES a new system-owned Org copy
		# from the reviewed snapshot; the requester's OWN skill stays a private,
		# intact User row (it is NOT re-scoped in place).
		from jarvis.chat import custom_skills, custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-promote", scope="User")
		frappe.db.set_value(SKILL, skill.name, "instructions", "PROMOTE-BODY-v1")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		self.assertTrue(req["ok"])
		# Still private until a reviewer decides.
		self.assertEqual(frappe.db.get_value(SKILL, skill.name, "scope"), "User")
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(req["request"], 1)
		self.assertTrue(out["ok"])
		# The requester's OWN skill is untouched (private + still theirs).
		self.assertEqual(frappe.db.get_value(SKILL, skill.name, "scope"), "User")
		self.assertEqual(frappe.db.get_value(SKILL, skill.name, "owner"), USER_A)
		# A SEPARATE system-owned Org copy carries EXACTLY the reviewed snapshot and
		# is the one that reaches the shared container.
		shared = frappe.get_all(
			SKILL,
			filters={"skill_name": f"{PFX}-promote", "scope": "Org"},
			fields=["name", "owner", "instructions"],
		)
		self.assertEqual(len(shared), 1)
		self.assertEqual(shared[0].owner, "Administrator")
		self.assertEqual(shared[0].instructions, "PROMOTE-BODY-v1")
		self.assertEqual(out["skill"], f"{PFX}-promote")
		self.assertIn(
			prefixed_slug(f"{PFX}-promote"), {p["slug"] for p in custom_skills.build_push_payload()}
		)

	def test_promotion_never_carries_the_arm_onto_a_fresh_org_copy(self):
		"""issue #580 code review: promotion must NOT carry allow_approve_run,
		armed or not - a fresh materialized copy always starts at 0. Carrying it
		would both bypass _guard_allow_approve_run_enable (admin-only 0->1) and
		trust the LIVE source's arm against the request's own immutable reviewed
		snapshot (a TOCTOU: the source could be armed, by someone who never
		reviewed this content, any time between the request and this decision).
		A Jarvis Admin arms the new copy afterwards through the ordinary toggle."""
		from jarvis.chat import custom_skills_api

		armed_skill = _mk_skill(USER_A, f"{PFX}-armedpromote", scope="User")
		frappe.db.set_value(SKILL, armed_skill.name, "allow_approve_run", 1, update_modified=False)
		unarmed_skill = _mk_skill(USER_A, f"{PFX}-unarmedpromote", scope="User")
		with _as(USER_A):
			req_armed = custom_skills_api.request_skill_promotion(armed_skill.name, "Org")
			req_unarmed = custom_skills_api.request_skill_promotion(unarmed_skill.name, "Org")
		with _as(REVIEWER):
			custom_skills_api.decide_skill_promotion(req_armed["request"], 1)
			custom_skills_api.decide_skill_promotion(req_unarmed["request"], 1)
		for slug in (f"{PFX}-armedpromote", f"{PFX}-unarmedpromote"):
			shared_armed = frappe.db.get_value(
				SKILL, {"skill_name": slug, "scope": "Org"}, "allow_approve_run"
			)
			self.assertEqual(int(shared_armed or 0), 0, f"{slug} copy must start unarmed")
		# The armed source's own row is untouched by promotion - still armed.
		self.assertEqual(int(frappe.db.get_value(SKILL, armed_skill.name, "allow_approve_run") or 0), 1)

	def test_repromotion_leaves_an_existing_shared_copy_arm_untouched(self):
		"""The "widen an existing shared copy in place" branch (Role -> Org here)
		must not disturb whatever allow_approve_run an admin already set on that
		shared copy - it is a save of the SAME row, not a fresh materialization."""
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-widenarm", scope="User")
		with _as(USER_A):
			req_role = custom_skills_api.request_skill_promotion(skill.name, "Role", target_role="Sales User")
		with _as(REVIEWER):
			custom_skills_api.decide_skill_promotion(req_role["request"], 1)
		role_copy = frappe.db.get_value(
			SKILL, {"skill_name": f"{PFX}-widenarm", "owner": "Administrator"}, "name"
		)
		frappe.db.set_value(SKILL, role_copy, "allow_approve_run", 1, update_modified=False)
		from jarvis.chat.custom_skills import _clear_pushable_org_rows_memo

		_clear_pushable_org_rows_memo()  # raw write: on_update never fired
		with _as(USER_A):
			req_org = custom_skills_api.request_skill_promotion(skill.name, "Org")
		with _as(REVIEWER):
			custom_skills_api.decide_skill_promotion(req_org["request"], 1)
		# Same row, widened in place - its admin-set arm survives the re-promotion.
		self.assertEqual(frappe.db.get_value(SKILL, role_copy, "scope"), "Org")
		self.assertEqual(int(frappe.db.get_value(SKILL, role_copy, "allow_approve_run") or 0), 1)

	def test_requester_cannot_self_approve(self):
		from jarvis.chat import custom_skills_api

		# REVIEWER owns the skill AND requests promotion, then tries to decide.
		skill = _mk_skill(REVIEWER, f"{PFX}-selfpromote", scope="User")
		with _as(REVIEWER):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
			with self.assertRaises(frappe.PermissionError):
				custom_skills_api.decide_skill_promotion(req["request"], 1)
		self.assertEqual(frappe.db.get_value(SKILL, skill.name, "scope"), "User")

	def test_non_reviewer_cannot_decide(self):
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-nodecide", scope="User")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		with _as(USER_B):
			with self.assertRaises(frappe.PermissionError):
				custom_skills_api.decide_skill_promotion(req["request"], 1)

	def test_reviewer_discovers_pending_requests(self):
		# TASK D: a reviewer-only user must be able to SEE pending requests (the
		# doctype perms are owner-scoped, so a reviewer needs the gated list
		# endpoint to discover a JSPR they didn't create).
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-discover", scope="User")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		with _as(REVIEWER):
			res = custom_skills_api.list_skill_promotion_requests(status="Pending")
		names = [r["name"] for r in res["rows"]]
		self.assertIn(req["request"], names)
		row = next(r for r in res["rows"] if r["name"] == req["request"])
		self.assertEqual(row["requested_by"], USER_A)
		self.assertEqual(row["to_scope"], "Org")
		# A plain (non-reviewer) user cannot list the queue.
		with _as(USER_B):
			with self.assertRaises(frappe.PermissionError):
				custom_skills_api.list_skill_promotion_requests()


class TestOnlyTheOwnerShares(Part2Base):
	"""``share_custom_skill`` replaces a skill's share list. Only its owner may."""

	def setUp(self):
		super().setUp()
		# The base creates the users once per class and every tearDown starts with a
		# rollback: on a fresh database they are gone after this class's first test.
		_ensure_user(USER_A, ["Jarvis User", "Sales User"])
		_ensure_user(USER_B, ["Jarvis User"])
		_ensure_user(REVIEWER, ["Jarvis User", "Jarvis Skill Reviewer"])

	def _shared(self, name):
		return sorted(frappe.get_all("Jarvis Custom Skill Share", filters={"parent": name}, pluck="user"))

	def test_owner_shares_and_the_list_is_cleaned(self):
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-share-own")
		with _as(USER_A):
			out = custom_skills_api.share_custom_skill(
				skill.name, [USER_B, USER_B, USER_A, "Guest", "nobody-here@example.com", "", None]
			)
		self.assertEqual(out["data"]["count"], 1)
		self.assertEqual(self._shared(skill.name), [USER_B])

	def test_a_recipient_cannot_share_it_on(self):
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-share-recipient", shared_with=[USER_B])
		with _as(USER_B):
			with self.assertRaises(frappe.PermissionError):
				custom_skills_api.share_custom_skill(skill.name, [REVIEWER])
		self.assertEqual(self._shared(skill.name), [USER_B])

	def test_a_reviewer_who_is_not_the_owner_cannot_share_it(self):
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-share-reviewer")
		with _as(REVIEWER):
			with self.assertRaises(frappe.PermissionError):
				custom_skills_api.share_custom_skill(skill.name, [USER_B])
		self.assertEqual(self._shared(skill.name), [])

	def test_sharing_a_role_skill_with_someone_new_needs_a_reviewer(self):
		# A share reaches a person whatever their roles, and a reviewed skill is served
		# before that person's own of the same name: adding one widens the audience.
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(
			USER_A, f"{PFX}-share-role", scope="Role", target_role="Sales User", shared_with=[USER_B]
		)
		with _as(USER_A):
			with self.assertRaises(frappe.PermissionError):
				custom_skills_api.share_custom_skill(skill.name, [USER_B, REVIEWER])
		self.assertEqual(self._shared(skill.name), [USER_B])
		# Taking a share away is free, and putting it back is not.
		with _as(USER_A):
			custom_skills_api.share_custom_skill(skill.name, [])
		self.assertEqual(self._shared(skill.name), [])
		with _as(USER_A):
			with self.assertRaises(frappe.PermissionError):
				custom_skills_api.share_custom_skill(skill.name, [USER_B])
		self.assertEqual(self._shared(skill.name), [])
		# The same for a company skill narrowed to some roles.
		narrowed = _mk_skill(USER_A, f"{PFX}-share-org", scope="Org", allowed_roles=["Sales User"])
		with _as(USER_A):
			with self.assertRaises(frappe.PermissionError):
				custom_skills_api.share_custom_skill(narrowed.name, [USER_B])

	def test_a_reviewer_who_owns_a_role_skill_may_share_it(self):
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(REVIEWER, f"{PFX}-share-rev", scope="Role", target_role="Sales User")
		with _as(REVIEWER):
			custom_skills_api.share_custom_skill(skill.name, [USER_B])
		self.assertEqual(self._shared(skill.name), [USER_B])

	def test_a_system_manager_who_is_not_the_owner_cannot_share_it(self):
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-share-sm")
		with _as("Administrator"):
			with self.assertRaises(frappe.PermissionError):
				custom_skills_api.share_custom_skill(skill.name, [USER_B])
		self.assertEqual(self._shared(skill.name), [])


class TestWikiPromotionRequestLeak(Part2Base):
	"""TASK 14: a generic-REST insert of a promotion request pointing at another
	user's private wiki page must not snapshot that page's body."""

	def _mk_private_page(self, owner, slug, body):
		with _as(owner):
			doc = frappe.get_doc(
				{
					"doctype": WIKI,
					"slug": slug,
					"title": slug,
					"page_type": "Process",
					"scope": "User",
					"target_user": owner,
					"body_md": body,
					"status": "Active",
				}
			)
			doc.insert(ignore_permissions=True)
		return doc

	def _promo(self, page):
		return frappe.get_doc(
			{
				"doctype": WIKI_PROMO,
				"page": page,
				"from_scope": "User",
				"to_scope": "Org",
				"status": "Pending",
			}
		)

	def test_foreign_private_page_snapshot_blocked_via_rest(self):
		# Generic-REST insert (no ignore_permissions): the dropped `All: create`
		# grant denies it outright.
		victim_page = self._mk_private_page(USER_B, f"{PFX}-secret", "TOP SECRET personal note")
		with _as(USER_A):
			with self.assertRaises(frappe.PermissionError):
				self._promo(victim_page.name).insert()

	def test_foreign_private_page_snapshot_blocked_even_under_ignore_perms(self):
		# Defense in depth: even a create-perm-bypassing server path is blocked by
		# the before_insert read guard, so the victim's body is never snapshotted.
		victim_page = self._mk_private_page(USER_B, f"{PFX}-secret2", "TOP SECRET personal note")
		with _as(USER_A):
			with self.assertRaises(frappe.PermissionError):
				self._promo(victim_page.name).insert(ignore_permissions=True)

	def test_owner_can_still_snapshot_own_page(self):
		# The legit endpoint path inserts with ignore_permissions; the guard must
		# not over-block the owner reading their own page.
		mine = self._mk_private_page(USER_A, f"{PFX}-mine", "my own note body")
		with _as(USER_A):
			req = self._promo(mine.name)
			req.insert(ignore_permissions=True)
		self.assertEqual(req.body_snapshot, "my own note body")


class TestPersonaliseQuestionHook(Part2Base):
	"""TASK 17: generic-REST list of personalise questions is scoped on the
	`user` field, surviving owner/user drift."""

	def _mk_question(self, user, owner=None):
		doc = frappe.get_doc(
			{
				"doctype": QUESTION,
				"user": user,
				"question": f"{PFX} question for {user}",
				"origin": "From your organisation",
				"status": "Unanswered",
			}
		)
		doc.insert(ignore_permissions=True)
		if owner and owner != doc.owner:
			frappe.db.set_value(QUESTION, doc.name, "owner", owner, update_modified=False)
		return doc

	def test_list_scoped_on_user_not_owner(self):
		mine = self._mk_question(USER_A)
		theirs = self._mk_question(USER_B)
		# Drift: a row whose `user` is B but `owner` was flipped to A must NOT
		# leak to A (the hook keys on `user`).
		drift = self._mk_question(USER_B, owner=USER_A)
		with _as(USER_A):
			names = set(
				frappe.get_list(
					QUESTION, filters={"question": ["like", f"{PFX}%"]}, pluck="name", limit_page_length=0
				)
			)
		self.assertIn(mine.name, names)
		self.assertNotIn(theirs.name, names)
		self.assertNotIn(drift.name, names)


class TestPersonaliseOriginProvenance(Part2Base):
	"""TASK 16: a personalise-origin pattern carries a scrub warning to the
	reviewer on the board + the promote action."""

	def _mk_pattern(self, key, personalise_origin):
		with _engine_flag():
			doc = frappe.get_doc(
				{
					"doctype": "Jarvis Learned Pattern",
					"pattern_key": key,
					"detector_id": "voice_facts",
					"domain": "selling",
					"pattern_statement": f"{PFX} rule statement",
					"skill_draft": "- do the thing",
					"status": "Proposed",
					"strength_band": "High",
					"sensitivity": "A",
					"effective_sensitivity": "A",
					"surfaced": 1,
					"personalise_origin": 1 if personalise_origin else 0,
				}
			)
			doc.insert(ignore_permissions=True)
		return doc

	def test_board_row_carries_scrub_warning(self):
		from jarvis.chat import learned_api

		p = self._mk_pattern(f"{PFX}-po-key", personalise_origin=True)
		with _as(REVIEWER):
			res = learned_api.list_learned_patterns_page(status="Proposed", search=f"{PFX}")
		row = next(r for r in res["rows"] if r["name"] == p.name)
		self.assertEqual(row["personalise_origin"], 1)
		self.assertTrue(row["scrub_warning"])

	def test_approve_returns_scrub_warning_for_personalise_origin(self):
		# Run as Administrator: approving writes the SM-only JLP (the reviewer
		# save-perm mechanics are orthogonal to this provenance check).
		from jarvis.chat import learned_api

		p = self._mk_pattern(f"{PFX}-po-appr", personalise_origin=True)
		with _as("Administrator"):
			out = learned_api.approve_learned_pattern(p.name)
		self.assertIn("scrub_warning", out)

	def test_no_warning_for_non_personalise_pattern(self):
		from jarvis.chat import learned_api

		p = self._mk_pattern(f"{PFX}-nopo", personalise_origin=False)
		with _as("Administrator"):
			out = learned_api.approve_learned_pattern(p.name)
		self.assertNotIn("scrub_warning", out)


class TestSkillPromotionSurfacing(Part2Base):
	"""Skills-area promotion SURFACING (wiring the existing backend to the UI): the
	tab badge count, the reviewer content preview + push-budget context, and the
	requester-side status read + role picker the SPA needs. The request/decide/list
	endpoints already existed and are covered above; these are the smallest reads
	added to make them usable, plus the badge count."""

	def test_review_access_counts_pending_skill_promotions(self):
		from jarvis.chat import custom_skills_api, learned_api

		skill = _mk_skill(USER_A, f"{PFX}-badge", scope="User")
		with _as(REVIEWER):
			before = learned_api.get_review_access().get("pending_skill_promotions", 0)
		with _as(USER_A):
			custom_skills_api.request_skill_promotion(skill.name, "Org")
		with _as(REVIEWER):
			after = learned_api.get_review_access()
		self.assertEqual(after["pending_skill_promotions"], before + 1)

	def test_get_custom_skill_exposes_scope_fields(self):
		# The requester UI gates "Request promotion…" on scope=User + not-learned,
		# so get_custom_skill must expose them.
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-scopefield", scope="User")
		with _as(USER_A):
			out = custom_skills_api.get_custom_skill(skill.name)
		self.assertEqual(out["scope"], "User")
		self.assertEqual(out["managed_by_learning"], 0)
		self.assertIn("target_role", out)

	def test_reviewer_list_carries_body_excerpt_and_budget(self):
		# A reviewer can read a User-scope skill's BODY via the gated list even
		# though get_custom_skill denies them (owner/shared only) — the content
		# preview the decide UI needs — plus the push-budget context for ruling 2.
		from jarvis.chat import custom_skills, custom_skills_api

		secret = "SECRET-INSTRUCTIONS-marker-9f3"
		skill = _mk_skill(USER_A, f"{PFX}-excerpt", scope="User")
		frappe.db.set_value(SKILL, skill.name, "instructions", secret)
		with _as(USER_A):
			custom_skills_api.request_skill_promotion(skill.name, "Org")
		with _as(REVIEWER):
			res = custom_skills_api.list_skill_promotion_requests(status="Pending")
		row = next(r for r in res["rows"] if r["skill"] == skill.name)
		self.assertIn(secret, row["body_excerpt"])
		self.assertEqual(res["push_budget"], custom_skills.MAX_SKILLS_PER_PUSH)
		self.assertEqual(res["push_count"], custom_skills.pushable_org_skill_count())

	def test_push_count_reflects_only_pushable_org_skills(self):
		from jarvis.chat import custom_skills

		base = custom_skills.pushable_org_skill_count()
		_mk_skill(USER_A, f"{PFX}-org1", scope="Org", enabled=1)
		_mk_skill(USER_A, f"{PFX}-org2", scope="Org", enabled=1)
		# role-restricted Org row is NOT pushable (scope-exfil guard) → excluded
		_mk_skill(USER_A, f"{PFX}-orgrestr", scope="Org", enabled=1, allowed_roles=["Sales User"])
		# disabled Org row is NOT pushable → excluded
		_mk_skill(USER_A, f"{PFX}-orgoff", scope="Org", enabled=0)
		self.assertEqual(custom_skills.pushable_org_skill_count(), base + 2)

	def test_my_skill_promotion_is_owner_scoped(self):
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-mine", scope="User")
		with _as(USER_A):
			# The owner, with no request yet, still gets effective_scope (#595): the
			# requester UI needs it to know whether ANY wider target remains even
			# before a first request exists - {} alone can't answer that.
			self.assertEqual(custom_skills_api.my_skill_promotion(skill.name), {"effective_scope": "User"})
			req = custom_skills_api.request_skill_promotion(skill.name, "Role", target_role="Sales User")
			mine = custom_skills_api.my_skill_promotion(skill.name)
		self.assertEqual(mine["name"], req["request"])
		self.assertEqual(mine["status"], "Pending")
		self.assertEqual(mine["to_scope"], "Role")
		self.assertEqual(mine["target_role"], "Sales User")
		# A non-owner gets exactly {} (owner-scoped read; #595 code review: the
		# ownership check runs BEFORE effective_scope is even computed, so a
		# non-owner never learns the shared-lineage state of a skill they don't
		# own - unlike the owner-with-no-request case above).
		with _as(USER_B):
			self.assertEqual(custom_skills_api.my_skill_promotion(skill.name), {})

	def test_org_approval_asks_client_to_apply(self):
		# The approved Org copy is in the shared push set, but nothing server-side
		# pushes it: needs_apply is what makes the reviewer's client run the Apply.
		from jarvis.chat import custom_skills, custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-needsapply", scope="User")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(req["request"], 1)
		self.assertTrue(out["ok"])
		self.assertIs(out["needs_apply"], True)
		self.assertTrue(custom_skills.apply_would_push(out["materialized"]))
		# over the push cap the strict Apply would refuse, so the client is not asked
		with patch.object(custom_skills, "MAX_SKILLS_PER_PUSH", 0):
			self.assertFalse(custom_skills.apply_would_push(out["materialized"]))

	def test_approval_needs_apply_rule(self):
		from jarvis.chat.custom_skills_api import _approval_needs_apply

		self.assertTrue(_approval_needs_apply("Org", {"strict_would_fail": False}))
		self.assertTrue(_approval_needs_apply("Org", None))
		# over-cap: the strict Apply would fail right after the success toast
		self.assertFalse(_approval_needs_apply("Org", {"strict_would_fail": True}))
		self.assertFalse(_approval_needs_apply("Role", None))

	def test_role_approval_and_reject_need_no_apply(self):
		# A Role copy never enters the shared container, and a rejection writes no
		# skill, so neither may restart the container for everyone.
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-roleonly", scope="User")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Role", target_role="Sales User")
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(req["request"], 1)
		self.assertTrue(out["ok"])
		self.assertIs(out["needs_apply"], False)

		other = _mk_skill(USER_A, f"{PFX}-rejected", scope="User")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(other.name, "Org")
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(req["request"], 0, note="no")
		self.assertFalse(out.get("needs_apply"))

	def test_my_skill_promotion_reflects_decision(self):
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-decided", scope="User")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		with _as(REVIEWER):
			custom_skills_api.decide_skill_promotion(req["request"], 1, note="looks good")
		with _as(USER_A):
			mine = custom_skills_api.my_skill_promotion(skill.name)
		self.assertEqual(mine["status"], "Approved")
		self.assertEqual(mine["reviewer"], REVIEWER)
		self.assertEqual(mine["decision_note"], "looks good")

	def test_promotable_target_roles_are_own_targetable_roles(self):
		from jarvis.chat import custom_skills_api

		with _as(USER_A):
			roles = custom_skills_api.promotable_target_roles()["roles"]
		self.assertIn("Sales User", roles)  # USER_A holds Sales User
		self.assertNotIn("All", roles)
		self.assertNotIn("System Manager", roles)
		self.assertNotIn("Administrator", roles)

	def _give_user_a_jarvis_named_role(self, role: str) -> None:
		"""USER_A holds a role in Jarvis's own namespace that is NOT one of the named
		tenant roles - the prefix rule, not the tuple, has to catch it. Uncommitted:
		the per-test rollback removes it; the cache is dropped in cleanup."""
		if not frappe.db.exists("Role", role):
			frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(
				ignore_permissions=True
			)
		frappe.get_doc("User", USER_A).add_roles(role)
		self.addCleanup(frappe.clear_cache, user=USER_A)

	def test_promotable_target_roles_exclude_jarvis_app_roles(self):
		# #800: Jarvis's own roles (held by every app user) are no team to promote to.
		from jarvis.chat import custom_skills_api

		self._give_user_a_jarvis_named_role("Jarvis Promo Test Role")
		frappe.get_doc("User", USER_A).add_roles("Jarvis Skill Reviewer", "Jarvis Admin")
		with _as(USER_A):
			roles = custom_skills_api.promotable_target_roles()["roles"]
		self.assertEqual([r for r in roles if r.lower().startswith("jarvis")], [])
		self.assertIn("Sales User", roles)

	def test_reviewer_targetable_roles_exclude_jarvis_app_roles(self):
		from jarvis.chat import skill_permissions

		self._give_user_a_jarvis_named_role("Jarvis Promo Test Role")
		roles = skill_permissions.reviewer_targetable_roles()
		self.assertEqual([r for r in roles if r.lower().startswith("jarvis")], [])
		self.assertIn("Sales User", roles)

	def test_request_skill_promotion_refuses_jarvis_roles(self):
		from jarvis.chat import custom_skills_api

		self._give_user_a_jarvis_named_role("Jarvis Promo Test Role")
		skill = _mk_skill(USER_A, f"{PFX}-jarvis-role", scope="User")
		for roles in (["Jarvis User"], ["Sales User", "Jarvis Admin"], ["jarvis promo test role"]):
			with _as(USER_A):
				with self.assertRaises(frappe.ValidationError) as ctx:
					custom_skills_api.request_skill_promotion(skill.name, "Role", target_roles=roles)
			self.assertIn("are not team roles", str(ctx.exception))
		# The legacy single-role argument is refused the same way.
		with _as(USER_A), self.assertRaises(frappe.ValidationError):
			custom_skills_api.request_skill_promotion(skill.name, "Role", target_role="Jarvis User")
		self.assertFalse(frappe.db.exists(SKILL_PROMO, {"skill": skill.name}))

	def test_request_skill_promotion_still_accepts_a_team_role(self):
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-team-role", scope="User")
		with _as(USER_A):
			out = custom_skills_api.request_skill_promotion(skill.name, "Role", target_roles=["Sales User"])
		self.assertTrue(out["ok"])

	# ── negative gates: the reviewer reads refuse a non-reviewer ────────────────
	def test_non_reviewer_denied_on_reviewer_reads(self):
		# USER_B holds only "Jarvis User" — NOT a reviewer role. Both the reviewer
		# discovery list AND the Review-tab badge probe must refuse them (the
		# review surface is reviewer-gated end to end).
		from jarvis.chat import custom_skills_api, learned_api

		with _as(USER_B), enforced_role_guards():
			with self.assertRaises(frappe.PermissionError):
				custom_skills_api.list_skill_promotion_requests(status="Pending")
			with self.assertRaises(frappe.PermissionError):
				learned_api.get_review_access()

	def test_get_custom_skill_denies_stranger_even_with_scope_fields(self):
		# The new scope/target_role fields on get_custom_skill must NOT open a read
		# path: a third user who is neither the owner nor a share target is still
		# refused (owner/shared-only), fields or no fields.
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-stranger", scope="User")
		with _as(USER_B):
			with self.assertRaises(frappe.PermissionError):
				custom_skills_api.get_custom_skill(skill.name)

	# ── SAR-1 server belt: a stored wiki title can never carry markup ───────────
	def test_wiki_title_is_html_neutralized_at_write_funnel(self):
		# The reviewer's promotion-approve confirm renders the wiki title via
		# v-html; if a requester could store `<img onerror=…>` in a title, it would
		# run in the reviewer's privileged session on Approve. The write-funnel
		# sanitizer strips it, so the stored title is HTML-free. This is the
		# authoritative server-side XSS-closed proof (not just a JS assertion).
		with _as(USER_A):
			doc = frappe.get_doc(
				{
					"doctype": WIKI,
					"slug": f"{PFX}-xss",
					"title": "Safe Title <img src=x onerror=alert(1)>",
					"page_type": "Process",
					"scope": "User",
					"target_user": USER_A,
					"body_md": "body",
					"status": "Active",
				}
			)
			doc.insert(ignore_permissions=True)
		stored = frappe.db.get_value(WIKI, doc.name, "title")
		self.assertNotIn("<img", stored)
		self.assertNotIn("onerror", stored)
		self.assertNotIn("<", stored)
		self.assertNotIn(">", stored)
		self.assertIn("Safe Title", stored)  # legitimate text is preserved

	# ── SAR-3: body_excerpt over-reads only Pending private bodies ──────────────
	def test_body_excerpt_only_for_pending_rows(self):
		# A Pending row carries the current instructions excerpt (the reviewer
		# needs it to decide); a decided (Rejected/Approved) row must NOT over-read
		# the requester's now-private body — its excerpt is empty.
		from jarvis.chat import custom_skills_api

		secret = "SECRET-body-marker-4b2"
		skill = _mk_skill(USER_A, f"{PFX}-decidedbody", scope="User")
		frappe.db.set_value(SKILL, skill.name, "instructions", secret)
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		with _as(REVIEWER):
			pending = custom_skills_api.list_skill_promotion_requests(status="Pending")
		prow = next(r for r in pending["rows"] if r["skill"] == skill.name)
		self.assertIn(secret, prow["body_excerpt"])
		with _as(REVIEWER):
			custom_skills_api.decide_skill_promotion(req["request"], 0, note="no")
			decided = custom_skills_api.list_skill_promotion_requests(status="Rejected")
		drow = next(r for r in decided["rows"] if r["skill"] == skill.name)
		self.assertEqual(drow["body_excerpt"], "")

	# ── decide idempotency: an already-decided request is a no-op ───────────────
	def test_decide_already_decided_is_noop(self):
		# TOCTOU-safe re-read: the second decide of the same request returns
		# {ok: False, reason: …} rather than re-applying — this is exactly the
		# stale-card signal the SPA now refreshes on (SPX-6).
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-twice", scope="User")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		with _as(REVIEWER):
			first = custom_skills_api.decide_skill_promotion(req["request"], 1, note="ok")
			second = custom_skills_api.decide_skill_promotion(req["request"], 0, note="again")
		self.assertEqual(first.get("status"), "Approved")
		self.assertIs(second.get("ok"), False)
		self.assertIn("reason", second)


class TestSkillPromotionContentBinding(Part2Base):
	"""CDX-SP-1: the approval is bound to an IMMUTABLE snapshot of the full content,
	so the reviewer decides on exactly what the Role/Org audience ends up running —
	no truncated excerpt, no edit-between-request-and-approval swap, no post-approval
	rewrite by the requester. The four-eyes bypass Codex flagged is closed."""

	def test_reviewer_sees_full_snapshot_past_truncation(self):
		# Attack (a): content hidden past the old 300-char excerpt. The reviewer read
		# now returns the FULL bound snapshot, so a marker at char 400 is visible.
		from jarvis.chat import custom_skills_api

		marker = "HIDDEN-PAST-300-e7c1"
		body = ("x" * 400) + marker
		skill = _mk_skill(USER_A, f"{PFX}-longbody", scope="User")
		frappe.db.set_value(SKILL, skill.name, "instructions", body)
		with _as(USER_A):
			custom_skills_api.request_skill_promotion(skill.name, "Org")
		with _as(REVIEWER):
			res = custom_skills_api.list_skill_promotion_requests(status="Pending")
		row = next(r for r in res["rows"] if r["skill"] == skill.name)
		self.assertIn(marker, row["body_excerpt"])
		self.assertEqual(row["body_excerpt"], body)  # the FULL snapshot, not instr[:300]

	def test_edit_between_request_and_approval_promotes_snapshot_not_live(self):
		# Attack (b): the requester edits the skill AFTER filing the request. The
		# audience must get the REVIEWED snapshot (v1), never the post-request edit
		# (v2) — and the requester keeps their v2 privately (no data loss).
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-edited", scope="User")
		frappe.db.set_value(SKILL, skill.name, "instructions", "REVIEWED-v1")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
			custom_skills_api.update_custom_skill(name=skill.name, instructions="SNEAKED-v2")
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(req["request"], 1)
		self.assertTrue(out["ok"])
		shared = frappe.get_all(
			SKILL, filters={"skill_name": f"{PFX}-edited", "scope": "Org"}, fields=["instructions"]
		)
		self.assertEqual(len(shared), 1)
		self.assertEqual(shared[0].instructions, "REVIEWED-v1")  # audience = reviewed content
		# requester's private skill keeps their own edit, still User-scope + intact
		self.assertEqual(frappe.db.get_value(SKILL, skill.name, "instructions"), "SNEAKED-v2")
		self.assertEqual(frappe.db.get_value(SKILL, skill.name, "scope"), "User")

	def test_requester_cannot_edit_published_shared_skill(self):
		# Attack (c): after approval, the requester tries to rewrite the shared copy.
		# They do NOT own it (it is system-owned) → the write endpoint refuses them.
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-nopost", scope="User")
		frappe.db.set_value(SKILL, skill.name, "instructions", "REVIEWED")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		with _as(REVIEWER):
			custom_skills_api.decide_skill_promotion(req["request"], 1)
		shared_name = frappe.get_all(
			SKILL, filters={"skill_name": f"{PFX}-nopost", "scope": "Org"}, pluck="name"
		)[0]
		with _as(USER_A):
			with self.assertRaises(frappe.PermissionError):
				custom_skills_api.update_custom_skill(name=shared_name, instructions="HACKED")
		self.assertEqual(frappe.db.get_value(SKILL, shared_name, "instructions"), "REVIEWED")

	def test_guard_blocks_nonreviewer_content_change_on_shared_skill(self):
		# _guard_content_change: even the OWNER of a Role/Org skill cannot change the
		# content the audience runs without a reviewer — they must narrow it back to
		# private first (fewer viewers is always safe), then edit + re-request.
		skill = _mk_skill(USER_A, f"{PFX}-locked", scope="Org")
		with _as(USER_A):
			doc = frappe.get_doc(SKILL, skill.name)
			doc.instructions = "REWRITTEN without review"
			with self.assertRaises(frappe.PermissionError):
				doc.save()
		self.assertNotEqual(
			frappe.db.get_value(SKILL, skill.name, "instructions"), "REWRITTEN without review"
		)
		# narrow to private (safe), then the owner may edit their now-User skill
		with _as(USER_A):
			doc = frappe.get_doc(SKILL, skill.name)
			doc.scope = "User"
			doc.save()
			doc.instructions = "now editable as a private skill"
			doc.save()
		self.assertEqual(frappe.db.get_value(SKILL, skill.name, "scope"), "User")
		self.assertEqual(
			frappe.db.get_value(SKILL, skill.name, "instructions"), "now editable as a private skill"
		)

	def test_guard_binds_the_name_the_switch_and_the_audience_of_a_shared_skill(self):
		# get_skill serves a reviewed row before anyone's own of the same name, so who a
		# shared skill reaches, and under which name, is as review-bound as its text.
		skill = _mk_skill(USER_A, f"{PFX}-bound", scope="Org")
		off = _mk_skill(USER_A, f"{PFX}-bound-off", scope="Org", enabled=0)
		role = _mk_skill(USER_A, f"{PFX}-bound-role", scope="Role", target_role="Sales User")

		def refused(name, change):
			with _as(USER_A):
				doc = frappe.get_doc(SKILL, name)
				change(doc)
				with self.assertRaises(frappe.PermissionError):
					doc.save()

		refused(skill.name, lambda d: d.update({"skill_name": f"{PFX}-bound-renamed"}))
		refused(off.name, lambda d: d.update({"enabled": 1}))
		refused(skill.name, lambda d: d.append("allowed_roles", {"role": "Sales User"}))
		refused(role.name, lambda d: d.update({"target_role": "Jarvis User"}))
		# Narrowing a company skill to one role names a new audience too.
		refused(skill.name, lambda d: d.update({"scope": "Role", "target_role": "Sales User"}))
		self.assertEqual(frappe.db.get_value(SKILL, skill.name, "skill_name"), f"{PFX}-bound")
		self.assertEqual(int(frappe.db.get_value(SKILL, off.name, "enabled")), 0)

		# Switching it off is always allowed: fewer people told is safe.
		with _as(USER_A):
			doc = frappe.get_doc(SKILL, skill.name)
			doc.enabled = 0
			doc.save()
		self.assertEqual(int(frappe.db.get_value(SKILL, skill.name, "enabled")), 0)

		# A reviewer (System Manager here, who may write any row) can do each of them.
		with _as("Administrator"):
			doc = frappe.get_doc(SKILL, skill.name)
			doc.enabled = 1
			doc.append("allowed_roles", {"role": "Sales User"})
			doc.save()
		self.assertEqual(int(frappe.db.get_value(SKILL, skill.name, "enabled")), 1)

	def test_guard_binds_taking_a_role_away_from_a_shared_skill(self):
		# Fewer allowed roles on a company skill means MORE people are told it.
		skill = _mk_skill(USER_A, f"{PFX}-unrole", scope="Org", allowed_roles=["Sales User"])
		with _as(USER_A):
			doc = frappe.get_doc(SKILL, skill.name)
			doc.set("allowed_roles", [])
			with self.assertRaises(frappe.PermissionError):
				doc.save()
		self.assertEqual(
			frappe.get_all("Jarvis Custom Skill Allowed Role", filters={"parent": skill.name}, pluck="role"),
			["Sales User"],
		)

	def test_guard_covers_an_old_skill_stored_with_no_scope(self):
		# Rows from before the scope ladder carry no scope and mean company-wide.
		skill = _mk_skill(USER_A, f"{PFX}-noscope", scope="Org")
		off = _mk_skill(USER_A, f"{PFX}-noscope-off", scope="Org", enabled=0)
		for name in (skill.name, off.name):
			frappe.db.set_value(SKILL, name, "scope", None, update_modified=False)
		for name, change in (
			(skill.name, lambda d: d.update({"skill_name": f"{PFX}-noscope-renamed"})),
			(skill.name, lambda d: d.append("allowed_roles", {"role": "Sales User"})),
			(off.name, lambda d: d.update({"enabled": 1})),
		):
			with _as(USER_A):
				doc = frappe.get_doc(SKILL, name)
				change(doc)
				with self.assertRaises(frappe.PermissionError):
					doc.save()
		with _as(USER_A):
			doc = frappe.get_doc(SKILL, skill.name)
			doc.enabled = 0
			doc.save()
		stored = frappe.db.get_value(SKILL, skill.name, ["enabled", "scope", "skill_name"], as_dict=True)
		self.assertEqual((int(stored.enabled), stored.scope, stored.skill_name), (0, "Org", f"{PFX}-noscope"))

	def test_an_old_role_skill_whose_roles_lack_its_target_role_can_still_be_switched_off(self):
		# The save rewrites such a row's roles to its target role by itself; that is
		# not the owner's change, and switching a skill off must stay possible.
		skill = _mk_skill(USER_A, f"{PFX}-oldrole", scope="Role", target_role="Sales User")
		frappe.db.set_value(
			"Jarvis Custom Skill Allowed Role",
			{"parent": skill.name},
			"role",
			"Jarvis User",
			update_modified=False,
		)
		with _as(USER_A):
			doc = frappe.get_doc(SKILL, skill.name)
			doc.enabled = 0
			doc.save()
		self.assertEqual(int(frappe.db.get_value(SKILL, skill.name, "enabled")), 0)
		self.assertEqual(
			frappe.get_all("Jarvis Custom Skill Allowed Role", filters={"parent": skill.name}, pluck="role"),
			["Sales User"],
		)
		# Its own change of audience is still refused.
		with _as(USER_A):
			doc = frappe.get_doc(SKILL, skill.name)
			doc.append("allowed_roles", {"role": "Jarvis User"})
			with self.assertRaises(frappe.PermissionError):
				doc.save()

	def test_the_operator_check_lists_shared_skills_no_reviewer_owns(self):
		from jarvis.chat.skill_permissions import shared_skills_no_reviewer_owns

		old = _mk_skill(USER_A, f"{PFX}-chk-old", scope="Org", shared_with=[USER_B])
		frappe.db.set_value(SKILL, old.name, "scope", None, update_modified=False)
		role = _mk_skill(USER_A, f"{PFX}-chk-role", scope="Role", target_role="Sales User")
		_mk_skill(USER_B, f"{PFX}-chk-role", scope="User")  # someone's own, same name
		_mk_skill(REVIEWER, f"{PFX}-chk-reviewed", scope="Org")
		_mk_skill(USER_A, f"{PFX}-chk-private", scope="User")
		blank = _mk_skill(USER_A, f"{PFX}-chk-blank", scope="Org")
		frappe.db.set_value(SKILL, blank.name, "scope", "", update_modified=False)
		learned = _mk_skill(USER_A, f"{PFX}-chk-learned", scope="Org")
		frappe.db.set_value(SKILL, learned.name, "managed_by_learning", 1, update_modified=False)
		orphan = _mk_skill(REVIEWER, f"{PFX}-chk-orphan", scope="Org")
		frappe.db.set_value(SKILL, orphan.name, "owner", "", update_modified=False)
		with _as(REVIEWER):  # whoever runs the check does not stand in for a missing owner
			listed = shared_skills_no_reviewer_owns()
		found = {r["name"]: r for r in listed if r["skill_name"].startswith(PFX)}
		self.assertEqual(set(found), {old.name, role.name, blank.name, orphan.name})
		self.assertEqual(found[blank.name]["scope"], "Org")
		self.assertEqual(
			(found[old.name]["scope"], found[old.name]["shared_with"], found[old.name]["same_name_owned_by"]),
			("Org", 1, []),
		)
		self.assertEqual(found[role.name]["same_name_owned_by"], [USER_B])

	def test_a_shared_skill_cannot_be_handed_to_another_owner_by_a_save(self):
		# Who owns a shared skill decides who may save it, so a save must not change it.
		# Nothing of ours says so: the owner giving it away fails the write check (it
		# reads the owner off the document being saved), and someone else taking it
		# fails Frappe's rule that ``owner`` is set once. This pins both.
		skill = _mk_skill(USER_A, f"{PFX}-owner", scope="Org")
		for actor, refusal in (
			(USER_A, frappe.PermissionError),
			(USER_B, frappe.CannotChangeConstantError),
		):
			with _as(actor):
				doc = frappe.get_doc(SKILL, skill.name)
				doc.owner = USER_B
				with self.assertRaises(refusal):
					doc.save()
			self.assertEqual(frappe.db.get_value(SKILL, skill.name, "owner"), USER_A)

	def test_the_guard_reads_stored_roles_and_shares_without_a_save_too(self):
		skill = _mk_skill(
			USER_A, f"{PFX}-stored", scope="Org", allowed_roles=["Sales User"], shared_with=[USER_B]
		)
		doc = frappe.get_doc(SKILL, skill.name)  # never saved: no before-save copy
		self.assertIsNone(doc.get_doc_before_save())
		doc.append("allowed_roles", {"role": "Jarvis User"})
		doc.set("shared_with", [])
		roles = doc._stored_child_values("allowed_roles", "role", "Jarvis Custom Skill Allowed Role")
		shares = doc._stored_child_values("shared_with", "user", "Jarvis Custom Skill Share")
		self.assertEqual((roles, shares), ({"Sales User"}, {USER_B}))

	def test_a_private_skill_is_renamed_and_switched_freely(self):
		skill = _mk_skill(USER_A, f"{PFX}-free", scope="User", enabled=0)
		with _as(USER_A):
			doc = frappe.get_doc(SKILL, skill.name)
			doc.enabled = 1
			doc.skill_name = f"{PFX}-free-renamed"
			doc.save()
		self.assertEqual(frappe.db.get_value(SKILL, skill.name, "skill_name"), f"{PFX}-free-renamed")

	def test_reviewer_may_change_shared_skill_content(self):
		# The guard binds CONTENT to the four-eyes authority (a reviewer), mirroring
		# _guard_scope_change — a reviewer/admin may still maintain a shared skill.
		skill = _mk_skill(USER_A, f"{PFX}-revedit", scope="Org")
		with _as(REVIEWER):
			doc = frappe.get_doc(SKILL, skill.name)
			doc.instructions = "reviewer-maintained content"
			doc.save(ignore_permissions=True)
		self.assertEqual(
			frappe.db.get_value(SKILL, skill.name, "instructions"), "reviewer-maintained content"
		)

	def test_preflight_endpoint_gated_and_scope_aware(self):
		# CDX-SP-2: a fresh, reviewer-gated projection recomputed at decision time.
		# Org → a projection; Role → None (never reaches the push); non-reviewer → 403.
		from jarvis.chat import custom_skills_api

		org_skill = _mk_skill(USER_A, f"{PFX}-preflight", scope="User")
		role_skill = _mk_skill(USER_A, f"{PFX}-preflightrole", scope="User")
		with _as(USER_A):
			req_org = custom_skills_api.request_skill_promotion(org_skill.name, "Org")
			req_role = custom_skills_api.request_skill_promotion(
				role_skill.name, "Role", target_role="Sales User"
			)
		with _as(REVIEWER):
			org_pre = custom_skills_api.preflight_skill_promotion(req_org["request"])
			role_pre = custom_skills_api.preflight_skill_promotion(req_role["request"])
		self.assertIsNotNone(org_pre["push_projection"])
		self.assertEqual(org_pre["to_scope"], "Org")
		self.assertIsNone(role_pre["push_projection"])
		with _as(USER_B):
			with self.assertRaises(frappe.PermissionError):
				custom_skills_api.preflight_skill_promotion(req_org["request"])


class TestPromotionPushProjection(FrappeTestCase):
	"""CDX-SP-2: the server-side push projection tells the TRUTH per mode — the
	interactive Apply FAILS over the cap (nothing pushed), and the unattended sync
	drops the ``skill_name``-asc tail, which may be an EXISTING shared skill rather
	than the newly promoted one. Unit-tested against a controlled pushable set + a
	small cap so displacement vs omission is deterministic (no need to mint 25 rows)."""

	def _rows(self, *skill_names):
		return [frappe._dict(name=f"row-{s}", skill_name=s) for s in skill_names]

	def test_promoted_sorts_after_existing_is_the_dropped_one(self):
		from jarvis.chat import custom_skills

		with (
			patch.object(custom_skills, "MAX_SKILLS_PER_PUSH", 2),
			patch.object(custom_skills, "_pushable_org_rows", return_value=self._rows("aaa", "bbb")),
		):
			proj = custom_skills.project_org_promotion_push("row-zzz", "zzz")
		self.assertTrue(proj["over_budget"])
		self.assertTrue(proj["strict_would_fail"])
		self.assertEqual(proj["dropped_slugs"], [prefixed_slug("zzz")])
		self.assertTrue(proj["promoted_dropped"])  # the NEW skill is the one omitted

	def test_promoted_sorts_before_drops_an_existing_skill(self):
		from jarvis.chat import custom_skills

		with (
			patch.object(custom_skills, "MAX_SKILLS_PER_PUSH", 2),
			patch.object(custom_skills, "_pushable_org_rows", return_value=self._rows("bbb", "ccc")),
		):
			proj = custom_skills.project_org_promotion_push("row-aaa", "aaa")
		self.assertTrue(proj["over_budget"])
		# sorted [aaa, bbb, ccc], cap 2 → drops ccc (an EXISTING skill), NOT aaa
		self.assertEqual(proj["dropped_slugs"], [prefixed_slug("ccc")])
		self.assertFalse(proj["promoted_dropped"])

	def test_at_budget_is_not_over(self):
		from jarvis.chat import custom_skills

		with (
			patch.object(custom_skills, "MAX_SKILLS_PER_PUSH", 2),
			patch.object(custom_skills, "_pushable_org_rows", return_value=self._rows("aaa")),
		):
			proj = custom_skills.project_org_promotion_push("row-bbb", "bbb")
		self.assertFalse(proj["over_budget"])
		self.assertTrue(proj["at_budget"])
		self.assertEqual(proj["dropped_slugs"], [])

	def test_recompute_catches_concurrent_change(self):
		# A value captured when the catalog had room is WRONG after a concurrent
		# promotion fills it; a fresh server recompute reflects the new state.
		from jarvis.chat import custom_skills

		with patch.object(custom_skills, "MAX_SKILLS_PER_PUSH", 2):
			with patch.object(custom_skills, "_pushable_org_rows", return_value=self._rows("aaa")):
				before = custom_skills.project_org_promotion_push("row-zzz", "zzz")
			with patch.object(custom_skills, "_pushable_org_rows", return_value=self._rows("aaa", "bbb")):
				after = custom_skills.project_org_promotion_push("row-zzz", "zzz")
		self.assertFalse(before["over_budget"])  # a stale client would say "fine"
		self.assertTrue(after["over_budget"])  # the server recompute catches the truth

	def test_idempotent_reapprove_not_double_counted(self):
		# An already-pushable skill (its docname already in the set) is not added
		# again, so re-projecting an already-Org skill never inflates the count.
		from jarvis.chat import custom_skills

		with (
			patch.object(custom_skills, "MAX_SKILLS_PER_PUSH", 2),
			patch.object(custom_skills, "_pushable_org_rows", return_value=self._rows("aaa", "bbb")),
		):
			proj = custom_skills.project_org_promotion_push("row-aaa", "aaa")
		self.assertEqual(proj["projected_count"], 2)
		self.assertFalse(proj["over_budget"])

	def test_projection_orders_by_explicit_key_not_input_order(self):
		# R2-SP-4: the projection ranks the pushable set by the ONE deterministic
		# comparator (`_pushable_sort_key`), never the order rows happened to arrive
		# in. Hyphen + digit boundary names where a raw DB collation and Python
		# codepoint order can disagree, handed in a NON-sorted order:
		from jarvis.chat import custom_skills

		unsorted_rows = self._rows("ab", "a-2", "a1", "a-10")
		with (
			patch.object(custom_skills, "MAX_SKILLS_PER_PUSH", 2),
			patch.object(custom_skills, "_pushable_org_rows", return_value=unsorted_rows),
		):
			proj = custom_skills.project_org_promotion_push("row-zz", "zz")
		# Python order of the lowercased slugs: a-10 < a-2 < a1 < ab < zz; cap 2 keeps
		# the first two and DROPS the ordered tail — proving the sort key, not input
		# order, decides which skills are dropped.
		self.assertEqual(proj["dropped_slugs"], [prefixed_slug(s) for s in ("a1", "ab", "zz")])
		self.assertTrue(proj["promoted_dropped"])  # zz sorts last → the promoted one drops


class TestSkillPromotionRound2(Part2Base):
	"""Codex round-2 follow-ons on the promotion machinery: null-snapshot approval
	is refused with NO live fallback (R2-SP-1), the reviewer read surfaces EVERY
	field materialization publishes (R2-SP-2), materialization is atomic + lineage
	aware — same-slug conflicts, same-lineage supersedes (R2-SP-3), the pushable
	ranking is one shared comparator (R2-SP-4), and an Org approval rebinds the
	budget projection to the decision (R2-SP-5)."""

	# ── R2-SP-1: null / partial snapshot approval is refused, never live-read ────
	def test_null_snapshot_approval_refused_no_live_fallback(self):
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-legacy", scope="User")
		frappe.db.set_value(SKILL, skill.name, "instructions", "LIVE-BODY-must-not-publish")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		# Model a legacy pre-binding row by nulling the bound snapshot after the fact.
		frappe.db.set_value(SKILL_PROMO, req["request"], "instructions_snapshot", None)
		frappe.db.set_value(SKILL_PROMO, req["request"], "description_snapshot", None)
		with _as(REVIEWER):
			with self.assertRaises(frappe.ValidationError):
				custom_skills_api.decide_skill_promotion(req["request"], 1)
		# NOTHING is published — approval never falls back to the mutable live source.
		self.assertEqual(frappe.get_all(SKILL, filters={"skill_name": f"{PFX}-legacy", "scope": "Org"}), [])
		# The request is left Pending (not silently consumed), so a resubmit is possible.
		self.assertEqual(frappe.db.get_value(SKILL_PROMO, req["request"], "status"), "Pending")

	def test_new_request_must_carry_content_snapshot(self):
		# The request-time guard (R2-SP-1): a fresh JSPR without content snapshots is
		# refused at the controller, so no null-snapshot request can be filed anew.
		skill = _mk_skill(USER_A, f"{PFX}-needsnap", scope="User")
		with _as(USER_A):
			with self.assertRaises(frappe.ValidationError):
				frappe.get_doc(
					{
						"doctype": SKILL_PROMO,
						"skill": skill.name,
						"skill_name": skill.skill_name,
						"from_scope": "User",
						"to_scope": "Org",
						"status": "Pending",
						# deliberately NO instructions_snapshot / description_snapshot
					}
				).insert(ignore_permissions=True)

	# ── R2-SP-2: reviewer read carries EVERY field the approval publishes ────────
	def test_reviewer_read_carries_all_published_fields(self):
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-allfields", scope="User")
		frappe.db.set_value(
			SKILL,
			skill.name,
			{
				"instructions": "BODY-marker-11",
				"description": "DESC-marker-22",
				"user_invocable": 0,
			},
		)
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		with _as(REVIEWER):
			res = custom_skills_api.list_skill_promotion_requests(status="Pending")
		row = next(r for r in res["rows"] if r["skill"] == skill.name)
		# EVERY field _materialize_promotion consumes is present in the reviewer read.
		self.assertIn("BODY-marker-11", row["body_excerpt"])  # instructions_snapshot
		self.assertEqual(row["description_snapshot"], "DESC-marker-22")
		self.assertEqual(row["user_invocable_snapshot"], 0)
		# Strict-need parity (SAR-3): a decided row does NOT re-surface any of them.
		with _as(REVIEWER):
			custom_skills_api.decide_skill_promotion(req["request"], 0, note="no")
			decided = custom_skills_api.list_skill_promotion_requests(status="Rejected")
		drow = next(r for r in decided["rows"] if r["skill"] == skill.name)
		self.assertEqual(drow["body_excerpt"], "")
		self.assertEqual(drow["description_snapshot"], "")
		self.assertIsNone(drow["user_invocable_snapshot"])

	# ── R2-SP-3: atomic same-slug conflict + same-lineage supersede ─────────────
	def test_same_slug_different_lineage_conflicts_no_duplicate(self):
		# Two owners each hold a private skill with the SAME authored slug (allowed —
		# per-owner uniqueness). Promoting both to Org: the first publishes the one
		# shared copy, the second is a hard conflict (one container dir per slug), so
		# there is never a duplicate shared row.
		from jarvis.chat import custom_skills_api

		a = _mk_skill(USER_A, f"{PFX}-dup", scope="User")
		b = _mk_skill(USER_B, f"{PFX}-dup", scope="User")
		with _as(USER_A):
			req_a = custom_skills_api.request_skill_promotion(a.name, "Org")
		with _as(USER_B):
			req_b = custom_skills_api.request_skill_promotion(b.name, "Org")
		with _as(REVIEWER):
			out_a = custom_skills_api.decide_skill_promotion(req_a["request"], 1)
			self.assertTrue(out_a["ok"])
			with self.assertRaises(frappe.ValidationError):
				custom_skills_api.decide_skill_promotion(req_b["request"], 1)
		shared = frappe.get_all(
			SKILL, filters={"skill_name": f"{PFX}-dup", "scope": ["in", ["Role", "Org"]]}, fields=["name"]
		)
		self.assertEqual(len(shared), 1)  # exactly one wins; no duplicate slug
		# The losing request is untouched (still Pending) — a clear conflict, not a
		# double-publish and not a silent consume.
		self.assertEqual(frappe.db.get_value(SKILL_PROMO, req_b["request"], "status"), "Pending")

	def test_reviewer_owning_same_slug_private_skill_does_not_block_promotion(self):
		# R2-SP-3a: the shared copy's uniqueness is validated against the FINAL system
		# owner, so a reviewer who happens to own a private skill of the same slug
		# does NOT spuriously trip per-owner uniqueness on the insert.
		from jarvis.chat import custom_skills_api

		rev_own = _mk_skill(REVIEWER, f"{PFX}-collide", scope="User")  # reviewer's own private skill
		skill = _mk_skill(USER_A, f"{PFX}-collide", scope="User")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(req["request"], 1)
		self.assertTrue(out["ok"])
		shared = frappe.get_all(
			SKILL,
			filters={"skill_name": f"{PFX}-collide", "scope": "Org", "owner": "Administrator"},
			fields=["name"],
		)
		self.assertEqual(len(shared), 1)
		# the reviewer's own private skill is untouched (still User, still theirs)
		self.assertEqual(frappe.db.get_value(SKILL, rev_own.name, "owner"), REVIEWER)
		self.assertEqual(frappe.db.get_value(SKILL, rev_own.name, "scope"), "User")

	def test_user_role_then_org_supersedes_in_place(self):
		# R2-SP-3b: User->Role then User->Org from the intact private source leaves
		# ONE shared copy at Org (superseded in place), no orphan Role copy, and no
		# dead-end for the requester.
		from jarvis.chat import custom_skills, custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-ladder", scope="User")
		frappe.db.set_value(SKILL, skill.name, "instructions", "LADDER-v1")
		with _as(USER_A):
			req_role = custom_skills_api.request_skill_promotion(skill.name, "Role", target_role="Sales User")
		with _as(REVIEWER):
			custom_skills_api.decide_skill_promotion(req_role["request"], 1)
		role_copies = frappe.get_all(
			SKILL,
			filters={"skill_name": f"{PFX}-ladder", "owner": "Administrator"},
			fields=["name", "scope", "source_skill"],
		)
		self.assertEqual(len(role_copies), 1)
		self.assertEqual(role_copies[0].scope, "Role")
		self.assertEqual(role_copies[0].source_skill, skill.name)  # lineage persisted
		role_copy_name = role_copies[0].name

		# Now promote the SAME still-private source to Org.
		with _as(USER_A):
			req_org = custom_skills_api.request_skill_promotion(skill.name, "Org")
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(req_org["request"], 1)
		self.assertTrue(out["ok"])
		org_copies = frappe.get_all(
			SKILL,
			filters={"skill_name": f"{PFX}-ladder", "owner": "Administrator"},
			fields=["name", "scope"],
		)
		self.assertEqual(len(org_copies), 1)  # ONE shared copy — no orphan Role copy
		self.assertEqual(org_copies[0].scope, "Org")  # final scope Org
		self.assertEqual(org_copies[0].name, role_copy_name)  # superseded IN PLACE
		# The requester's private source is intact — still User, still theirs.
		self.assertEqual(frappe.db.get_value(SKILL, skill.name, "scope"), "User")
		self.assertEqual(frappe.db.get_value(SKILL, skill.name, "owner"), USER_A)
		# The superseded Org copy is now pushable to the shared container.
		self.assertIn(prefixed_slug(f"{PFX}-ladder"), {p["slug"] for p in custom_skills.build_push_payload()})

	# ── R2-SP-4: pushable rows + payload share one comparator (real rows) ────────
	def test_pushable_rows_and_payload_share_one_comparator(self):
		from jarvis.chat import custom_skills

		made = [f"{PFX}-a-2", f"{PFX}-a1", f"{PFX}-a-10", f"{PFX}-ab", f"{PFX}-a-b"]
		for sn in made:
			_mk_skill(USER_A, sn, scope="Org")
		mineset = set(made)
		expected = sorted(mineset, key=str.lower)
		# _pushable_org_rows is returned in the explicit-comparator order (not the DB
		# collation order), so build_push_payload inherits it.
		rows = [r.skill_name for r in custom_skills._pushable_org_rows() if r.skill_name in mineset]
		self.assertEqual(rows, expected)
		myslugs = {prefixed_slug(s) for s in made}
		payload = [p["slug"] for p in custom_skills.build_push_payload() if p["slug"] in myslugs]
		self.assertEqual(payload, [prefixed_slug(s) for s in expected])

	# ── R2-SP-5: an Org approval rebinds the budget projection to the decision ───
	def test_org_approve_requires_reconfirm_when_catalog_moved(self):
		from jarvis.chat import custom_skills, custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-reconf", scope="User")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		# A stale ack claiming "room to spare" against an over-budget catalog (cap 0):
		# the server recomputes fresh, sees the warning-worthy mismatch, and REFUSES
		# to publish — returning needs_reconfirm + the fresh projection.
		stale_ack = {
			"over_budget": False,
			"at_budget": False,
			"projected_count": 0,
			"dropped_slugs": [],
			"promoted_dropped": False,
		}
		with patch.object(custom_skills, "MAX_SKILLS_PER_PUSH", 0):
			with _as(REVIEWER):
				r1 = custom_skills_api.decide_skill_promotion(req["request"], 1, ack_projection=stale_ack)
		self.assertFalse(r1["ok"])
		self.assertTrue(r1.get("needs_reconfirm"))
		self.assertIsNotNone(r1["push_projection"])
		self.assertEqual(frappe.get_all(SKILL, filters={"skill_name": f"{PFX}-reconf", "scope": "Org"}), [])
		self.assertEqual(frappe.db.get_value(SKILL_PROMO, req["request"], "status"), "Pending")
		# Reconfirming against the FRESH projection publishes exactly once.
		fresh_ack = r1["push_projection"]
		with patch.object(custom_skills, "MAX_SKILLS_PER_PUSH", 0):
			with _as(REVIEWER):
				r2 = custom_skills_api.decide_skill_promotion(req["request"], 1, ack_projection=fresh_ack)
		self.assertTrue(r2["ok"])
		self.assertEqual(
			len(frappe.get_all(SKILL, filters={"skill_name": f"{PFX}-reconf", "scope": "Org"})), 1
		)

	def test_under_budget_org_approve_publishes_without_ack(self):
		# The reconfirm gate is warning-scoped: a clear (room to spare) catalog needs
		# no ack, so a well-formed under-budget approval publishes in one call.
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-roomy", scope="User")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(req["request"], 1)  # no ack
		self.assertTrue(out["ok"])
		self.assertEqual(
			len(frappe.get_all(SKILL, filters={"skill_name": f"{PFX}-roomy", "scope": "Org"})), 1
		)


class TestSkillPromotionRound3(Part2Base):
	"""Codex round-3: the promotion invariants are GLOBAL, not promotion-path-local.
	Shared-slug uniqueness holds across EVERY shared-write path (R3-SP-1), lineage is
	resolved by the immutable source link independent of the slug — Role sources and
	renamed sources included (R3-SP-2), the push budget serializes under ONE
	catalog-wide lock so different-slug approvals cannot both overshoot (R3-SP-3), and
	an immutable presence marker refuses a partial snapshot at approval (R3-SP-4)."""

	# ── R3-SP-1: GLOBAL shared-slug uniqueness across paths ─────────────────────
	def test_two_shared_skills_cannot_share_a_slug_across_owners(self):
		# A shared (Org) skill owned by USER_A blocks a SECOND shared skill of the same
		# slug owned by USER_B — no matter which path mints it. The container writes ONE
		# custom-<slug> dir, so this is the true invariant (owner-scoped uniqueness is
		# not enough).
		_mk_skill(USER_A, f"{PFX}-guniq", scope="Org")
		with self.assertRaises(frappe.ValidationError):
			_mk_skill(USER_B, f"{PFX}-guniq", scope="Org")
		# A Role skill of the same slug is a shared skill too → also blocked.
		with self.assertRaises(frappe.ValidationError):
			_mk_skill(USER_B, f"{PFX}-guniq", scope="Role", target_role="Sales User")
		# But a PRIVATE (User) skill of the same slug is fine — per-owner uniqueness
		# still lets two people each keep a private "guniq".
		priv = _mk_skill(USER_B, f"{PFX}-guniq", scope="User")
		self.assertEqual(frappe.db.get_value(SKILL, priv.name, "scope"), "User")

	def test_shared_slug_uniqueness_permits_in_place_update(self):
		# The uniqueness excludes SELF, so a legitimate in-place UPDATE of the ONE shared
		# row (the insight-apply / supersede path) is never blocked as a duplicate.
		org = _mk_skill(USER_A, f"{PFX}-inplace", scope="Org")
		with _engine_flag():
			doc = frappe.get_doc(SKILL, org.name)
			doc.description = "edited in place"
			doc.instructions = "new body"
			doc.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value(SKILL, org.name, "description"), "edited in place")

	def test_direct_org_create_blocks_conflicting_promotion(self):
		# The invariant holds across DIFFERENT paths: a directly-created shared Org skill
		# blocks a promotion of a different lineage's private skill with the same slug —
		# never a duplicate shared row.
		from jarvis.chat import custom_skills_api

		_mk_skill(REVIEWER, f"{PFX}-crosspath", scope="Org")  # direct shared create
		priv = _mk_skill(USER_A, f"{PFX}-crosspath", scope="User")  # different lineage
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(priv.name, "Org")
		with _as(REVIEWER):
			with self.assertRaises(frappe.ValidationError):
				custom_skills_api.decide_skill_promotion(req["request"], 1)
		shared = frappe.get_all(
			SKILL, filters={"skill_name": f"{PFX}-crosspath", "scope": ["in", ["Role", "Org"]]}
		)
		self.assertEqual(len(shared), 1)  # only the direct one; no duplicate minted
		self.assertEqual(frappe.db.get_value(SKILL_PROMO, req["request"], "status"), "Pending")

	# ── R3-SP-2: lineage by SOURCE link, not slug ───────────────────────────────
	def test_role_source_to_org_widens_in_place_no_dup(self):
		# Promoting a Role SOURCE to Org widens THAT row in place (the source itself is
		# the existing shared copy) — never a second Org row leaving the Role row.
		from jarvis.chat import custom_skills_api

		role = _mk_skill(USER_A, f"{PFX}-r2org", scope="Role", target_role="Sales User")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(role.name, "Org")
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(req["request"], 1)
		self.assertTrue(out["ok"])
		shared = frappe.get_all(
			SKILL,
			filters={"skill_name": f"{PFX}-r2org", "scope": ["in", ["Role", "Org"]]},
			fields=["name", "scope"],
		)
		self.assertEqual(len(shared), 1)  # widened in place — no duplicate
		self.assertEqual(shared[0].scope, "Org")
		self.assertEqual(shared[0].name, role.name)  # the SAME row
		self.assertEqual(frappe.db.get_value(SKILL, role.name, "owner"), "Administrator")

	def test_renamed_source_supersedes_role_copy_not_stranded(self):
		# User->Role, then the private source's slug is RENAMED, then User->Org: the
		# prior Role copy is found by its immutable source link (not the stale slug) and
		# SUPERSEDED in place — no stranded Role copy, no duplicate Org row.
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-ren1", scope="User")
		with _as(USER_A):
			req_role = custom_skills_api.request_skill_promotion(skill.name, "Role", target_role="Sales User")
		with _as(REVIEWER):
			custom_skills_api.decide_skill_promotion(req_role["request"], 1)
		role_copies = frappe.get_all(
			SKILL, filters={"source_skill": skill.name}, fields=["name", "scope", "skill_name"]
		)
		self.assertEqual(len(role_copies), 1)
		self.assertEqual(role_copies[0].scope, "Role")
		role_copy_name = role_copies[0].name

		# Rename the still-private source's slug BEFORE the Org promotion.
		with _as(USER_A):
			doc = frappe.get_doc(SKILL, skill.name)
			doc.skill_name = f"{PFX}-ren2"
			doc.save()
			req_org = custom_skills_api.request_skill_promotion(skill.name, "Org")
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(req_org["request"], 1)
		self.assertTrue(out["ok"])
		shared = frappe.get_all(
			SKILL, filters={"source_skill": skill.name}, fields=["name", "scope", "skill_name"]
		)
		self.assertEqual(len(shared), 1)  # ONE shared copy — the Role copy was not stranded
		self.assertEqual(shared[0].name, role_copy_name)  # superseded IN PLACE
		self.assertEqual(shared[0].scope, "Org")
		self.assertEqual(shared[0].skill_name, f"{PFX}-ren2")  # adopted the renamed slug
		# The private source is intact — still User, still theirs, at the new slug.
		self.assertEqual(frappe.db.get_value(SKILL, skill.name, "scope"), "User")
		self.assertEqual(frappe.db.get_value(SKILL, skill.name, "owner"), USER_A)

	# ── R3-SP-3: CATALOG-WIDE budget lock (different-slug serialization) ─────────
	def test_catalog_wide_budget_serializes_different_slug_approvals(self):
		# Two DIFFERENT-slug Org approvals at the budget boundary: the FIRST publishes on
		# its matching (at-budget) ack; the SECOND — acked against the SAME pre-publish
		# projection — must reconfirm, because the fresh recheck now runs UNDER the
		# catalog-wide lock and sees the first's committed publish (now over budget). A
		# slug-scoped lock would have let both commit.
		from jarvis.chat import custom_skills, custom_skills_api

		a = _mk_skill(USER_A, f"{PFX}-cw-a", scope="User")
		b = _mk_skill(USER_B, f"{PFX}-cw-b", scope="User")
		with _as(USER_A):
			req_a = custom_skills_api.request_skill_promotion(a.name, "Org")
		with _as(USER_B):
			req_b = custom_skills_api.request_skill_promotion(b.name, "Org")
		# Budget = current pushable + 1, so promoting EITHER one lands exactly at budget.
		base = custom_skills.pushable_org_skill_count()
		with patch.object(custom_skills, "MAX_SKILLS_PER_PUSH", base + 1):
			# Each reviewer confirms an at-budget projection computed BEFORE either commits.
			ack_a = custom_skills.project_org_promotion_push(a.name, f"{PFX}-cw-a")
			ack_b = custom_skills.project_org_promotion_push(b.name, f"{PFX}-cw-b")
			self.assertTrue(ack_a["at_budget"])
			self.assertTrue(ack_b["at_budget"])
			with _as(REVIEWER):
				r_a = custom_skills_api.decide_skill_promotion(req_a["request"], 1, ack_projection=ack_a)
				r_b = custom_skills_api.decide_skill_promotion(req_b["request"], 1, ack_projection=ack_b)
		self.assertTrue(r_a["ok"])  # first publishes without reconfirm
		self.assertTrue(r_b.get("needs_reconfirm"))  # second must reconfirm the moved catalog
		self.assertTrue(r_b["push_projection"]["over_budget"])  # now genuinely over budget
		shared = frappe.get_all(
			SKILL,
			filters={"skill_name": ["in", [f"{PFX}-cw-a", f"{PFX}-cw-b"]], "scope": "Org"},
			fields=["name"],
		)
		self.assertEqual(len(shared), 1)  # EXACTLY one published; the second held back
		self.assertEqual(frappe.db.get_value(SKILL_PROMO, req_b["request"], "status"), "Pending")

	# ── R3-SP-4: the request path always mints a FULL snapshot + presence marker ─
	def test_missing_invocable_snapshot_refused_at_request(self):
		# user_invocable_snapshot is a Check (tinyint NOT NULL): it can never be "missing"
		# — an omitted value is stored as 0, indistinguishable from a genuine False — so a
		# field-level "missing" refusal is impossible. The real request-time protection is
		# that request_skill_promotion ALWAYS captures a FULL snapshot from the source and
		# stamps the presence marker, so a legit request is always marked (and the marker
		# check at approval only ever trips a genuine legacy / partial row).
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-noinv", scope="User")
		# A distinctive (non-default) source value proves the snapshot is copied from source.
		frappe.db.set_value(SKILL, skill.name, "user_invocable", 0)
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		row = frappe.db.get_value(
			SKILL_PROMO,
			req["request"],
			["snapshotted", "instructions_snapshot", "description_snapshot", "user_invocable_snapshot"],
			as_dict=True,
		)
		self.assertEqual(row.snapshotted, 1)  # a legit request is always marked
		self.assertEqual(row.instructions_snapshot, "body")
		self.assertEqual(row.description_snapshot, f"{PFX}-noinv desc")
		self.assertEqual(int(row.user_invocable_snapshot), 0)  # captured the source's False

	def test_absent_marker_refused_at_approval(self):
		# A request whose presence marker is absent (a legacy / pre-binding row) is refused
		# at approval like a missing-instructions one — publishing nothing, leaving it Pending.
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-marker", scope="User")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		self.assertEqual(frappe.db.get_value(SKILL_PROMO, req["request"], "snapshotted"), 1)
		# Model a legacy / pre-binding row by clearing the presence MARKER. The marker — not
		# the Check value — is what proves a full snapshot: user_invocable_snapshot is a Check
		# (tinyint NOT NULL) that can never be null, and an omitted value is stored as 0
		# indistinguishable from a genuine False. So the marker's absence is what approval refuses.
		frappe.db.set_value(SKILL_PROMO, req["request"], "snapshotted", 0)
		with _as(REVIEWER):
			with self.assertRaisesRegex(frappe.ValidationError, "resubmit"):
				custom_skills_api.decide_skill_promotion(req["request"], 1)
		self.assertEqual(frappe.get_all(SKILL, filters={"skill_name": f"{PFX}-marker", "scope": "Org"}), [])
		self.assertEqual(frappe.db.get_value(SKILL_PROMO, req["request"], "status"), "Pending")

	def test_explicit_false_invocable_snapshot_publishes_as_false(self):
		# With the marker present and user_invocable explicitly False, approval publishes
		# invocable=False FAITHFULLY (not conflated with "omitted"): the marker records a
		# reviewed choice, so a full snapshot with a genuine False is honoured.
		from jarvis.chat import custom_skills_api

		skill = _mk_skill(USER_A, f"{PFX}-markok", scope="User")
		frappe.db.set_value(SKILL, skill.name, "user_invocable", 0)
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		self.assertEqual(frappe.db.get_value(SKILL_PROMO, req["request"], "snapshotted"), 1)
		self.assertEqual(frappe.db.get_value(SKILL_PROMO, req["request"], "user_invocable_snapshot"), 0)
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(req["request"], 1)
		self.assertTrue(out["ok"])
		mat = frappe.db.get_value(
			SKILL, {"skill_name": f"{PFX}-markok", "scope": "Org"}, ["name", "user_invocable"], as_dict=True
		)
		self.assertIsNotNone(mat)
		self.assertEqual(int(mat.user_invocable), 0)  # explicit False preserved end-to-end


class TestSkillPromotionRound4(Part2Base):
	"""Codex round-4: the shared-slug invariant is enforced at its TRUE scope - a
	DB-unique reservation (row name == slug) plus the catalog-wide lock on EVERY shared
	eligibility-changing write, not just the promotion path (SR4-2); and the v2_06
	backfill no longer blesses an ambiguous legacy snapshot from the Check column
	(SR4-1)."""

	# ── SR4-1: the migration does not backfill the marker from the Check column ──
	def test_migration_leaves_omitted_normalized_legacy_request_unmarked(self):
		# An omitted user-invocable normalized to 0 is indistinguishable from a genuine
		# False, so a non-NULL snapshot never proves capture. The v2_06 backfill must
		# leave such a legacy row UNMARKED, and approval must still refuse it.
		from jarvis.chat import custom_skills_api
		from jarvis.patches import v2_06_skill_promotion_marker_and_shared_slug as patch_mod

		skill = _mk_skill(USER_A, f"{PFX}-legacymark", scope="User")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(skill.name, "Org")
		# Model a legacy row: invocable snapshot 0 (as if omitted->0) + marker cleared.
		frappe.db.set_value(SKILL_PROMO, req["request"], "user_invocable_snapshot", 0)
		frappe.db.set_value(SKILL_PROMO, req["request"], "snapshotted", 0)
		frappe.db.commit()
		patch_mod.execute()  # run the migration - it must not bless the ambiguous row
		self.assertEqual(frappe.db.get_value(SKILL_PROMO, req["request"], "snapshotted"), 0)
		with _as(REVIEWER):
			with self.assertRaises(frappe.ValidationError):
				custom_skills_api.decide_skill_promotion(req["request"], 1)
		self.assertEqual(frappe.db.get_value(SKILL_PROMO, req["request"], "status"), "Pending")
		self.assertEqual(
			frappe.get_all(SKILL, filters={"skill_name": f"{PFX}-legacymark", "scope": "Org"}), []
		)

	# ── SR4-2: DB-unique slug reservation, kept in step on every write path ──────
	def test_shared_create_reserves_slug_and_release_frees_it(self):
		# A shared (Org) create RESERVES its slug (reservation name == slug). Narrowing
		# back to User releases it; deleting a shared skill releases it on trash.
		org = _mk_skill(USER_A, f"{PFX}-reserved", scope="Org")
		self.assertTrue(frappe.db.exists(RESV, f"{PFX}-reserved"))
		self.assertEqual(frappe.db.get_value(RESV, f"{PFX}-reserved", "skill"), org.name)
		with _as(USER_A):  # owner self-demote (narrowing) is allowed without a reviewer
			doc = frappe.get_doc(SKILL, org.name)
			doc.scope = "User"
			doc.save(ignore_permissions=True)
		self.assertFalse(frappe.db.exists(RESV, f"{PFX}-reserved"))  # released on narrow
		other = _mk_skill(USER_B, f"{PFX}-reserved2", scope="Org")
		self.assertTrue(frappe.db.exists(RESV, f"{PFX}-reserved2"))
		frappe.delete_doc(SKILL, other.name, force=True, ignore_permissions=True)
		self.assertFalse(frappe.db.exists(RESV, f"{PFX}-reserved2"))  # released on trash

	def test_reservation_blocks_duplicate_shared_slug_at_db(self):
		# The controller belt catches the SEQUENTIAL duplicate; the DB reservation is
		# the concurrent backstop for two shared writes that both pass the belt SELECT
		# before either commits. Neutralize the belt so the second create reaches the
		# reservation and is refused there.
		from jarvis.jarvis.doctype.jarvis_custom_skill.jarvis_custom_skill import JarvisCustomSkill

		first = _mk_skill(USER_A, f"{PFX}-dbuniq", scope="Org")
		with patch.object(JarvisCustomSkill, "_validate_shared_slug_unique", lambda self: None):
			with self.assertRaises(frappe.ValidationError):
				_mk_skill(USER_B, f"{PFX}-dbuniq", scope="Org")
		# The duplicate was BLOCKED at the DB reservation: the slug's reservation still points
		# at the FIRST skill — the meaningful invariant (one shared owner per slug). We assert
		# the reservation holder, not a post-failure row count, which would depend on Frappe's
		# insert/rollback timing for the refused second insert.
		self.assertEqual(frappe.db.get_value(RESV, f"{PFX}-dbuniq", "skill"), first.name)

	def test_rename_shared_skill_moves_reservation(self):
		# Renaming a shared skill releases the old slug's reservation and reserves the
		# new one, so the freed slug is available to a different shared skill.
		org = _mk_skill(REVIEWER, f"{PFX}-oldname", scope="Org")
		self.assertTrue(frappe.db.exists(RESV, f"{PFX}-oldname"))
		with _as(REVIEWER):
			doc = frappe.get_doc(SKILL, org.name)
			doc.skill_name = f"{PFX}-newname"
			doc.save(ignore_permissions=True)
		self.assertFalse(frappe.db.exists(RESV, f"{PFX}-oldname"))  # old slug freed
		self.assertEqual(frappe.db.get_value(RESV, f"{PFX}-newname", "skill"), org.name)
		other = _mk_skill(USER_A, f"{PFX}-oldname", scope="Org")  # freed slug reusable
		self.assertEqual(frappe.db.get_value(RESV, f"{PFX}-oldname", "skill"), other.name)

	def test_insight_apply_inplace_update_does_not_refail_reservation(self):
		# In-place shared UPDATE (insight-apply / a reviewer content re-save) re-reserves
		# its OWN slug - idempotent, never a spurious duplicate failure.
		org = _mk_skill(USER_A, f"{PFX}-idem", scope="Org")
		self.assertEqual(frappe.db.get_value(RESV, f"{PFX}-idem", "skill"), org.name)
		with _engine_flag():
			doc = frappe.get_doc(SKILL, org.name)
			doc.instructions = "reviewed new body"
			doc.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value(SKILL, org.name, "instructions"), "reviewed new body")
		self.assertEqual(len(frappe.get_all(RESV, filters={"slug": f"{PFX}-idem"})), 1)
		self.assertEqual(frappe.db.get_value(RESV, f"{PFX}-idem", "skill"), org.name)

	# ── SR4-2: the catalog-wide lock serializes non-promotion shared writes ──────
	def test_shared_create_blocked_when_catalog_lock_held(self):
		# A shared (Org) create takes the catalog-wide lock; when it is already held the
		# create refuses (serialized with approvals). A PRIVATE create takes no lock.
		import jarvis._redis_lock as rl
		from jarvis.chat import custom_skills_api

		@contextlib.contextmanager
		def _busy(name, **kw):
			yield False

		with patch.object(rl, "redis_lock", _busy):
			with _as(REVIEWER):
				with self.assertRaises(frappe.ValidationError):
					custom_skills_api._create_custom_skill_impl(
						skill_name=f"{PFX}-locked",
						description="d",
						instructions="i",
						scope="Org",
						ignore_permissions=True,
					)
			with _as(USER_A):  # private create is lock-free even while the lock is held
				out = custom_skills_api._create_custom_skill_impl(
					skill_name=f"{PFX}-lockfree", description="d", instructions="i"
				)
		self.assertTrue(out["ok"])
		self.assertEqual(frappe.db.get_value(SKILL, out["data"]["name"], "scope"), "User")
		self.assertEqual(frappe.get_all(SKILL, filters={"skill_name": f"{PFX}-locked"}), [])

	def test_direct_org_create_serializes_with_approval_budget(self):
		# The cross-path budget race: a direct Org create and an approval serialize on
		# the SAME catalog lock. Model the create-wins-the-lock ordering - a different-
		# slug direct Org create commits first, so the approval's fresh under-lock
		# projection SEES it and must reconfirm the now-over-budget catalog. Exactly one
		# lands at the budget boundary; the approval holds back.
		from jarvis.chat import custom_skills, custom_skills_api

		src = _mk_skill(USER_A, f"{PFX}-b4race", scope="User")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(src.name, "Org")
		base = custom_skills.pushable_org_skill_count()
		with patch.object(custom_skills, "MAX_SKILLS_PER_PUSH", base + 1):
			ack = custom_skills.project_org_promotion_push(src.name, f"{PFX}-b4race")
			self.assertTrue(ack["at_budget"])  # acked BEFORE the direct create
			with _as(REVIEWER):  # a different-slug direct Org create commits first
				custom_skills_api._create_custom_skill_impl(
					skill_name=f"{PFX}-b4race-x",
					description="d",
					instructions="i",
					scope="Org",
					ignore_permissions=True,
				)
				out = custom_skills_api.decide_skill_promotion(req["request"], 1, ack_projection=ack)
		self.assertTrue(out.get("needs_reconfirm"))  # the committed create moved the budget
		self.assertTrue(out["push_projection"]["over_budget"])
		self.assertEqual(frappe.db.get_value(SKILL_PROMO, req["request"], "status"), "Pending")
		self.assertEqual(
			len(frappe.get_all(SKILL, filters={"skill_name": f"{PFX}-b4race", "scope": "Org"})), 0
		)
		self.assertEqual(
			len(frappe.get_all(SKILL, filters={"skill_name": f"{PFX}-b4race-x", "scope": "Org"})), 1
		)


class TestRoleScopedSkillInvocation(Part2Base):
	"""Issues #477 + #478: the two halves of role-scoped /slug invocation.

	#478: a Role promotion wrote ``target_role`` only, so
	``_role_scoped_invocable_names`` (which matches on the ``allowed_roles`` CHILD
	rows) never saw it and no role-holder's ``/slug`` ever fired.

	#477: every invoked skill was named as an installed ``custom-<slug>``
	directory, including the role-restricted ones the push DELIBERATELY drops,
	so the trusted [Context:] line asserted a container dir that does not exist.

	They ship together: fixing #478 alone routes every Role-promoted skill into
	the phantom-directory clause, which is why #477's split lands with it.
	"""

	ROLE_HOLDER = "p2-roleholder@example.com"
	AUD_ROLE = "Sales User"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# A role-holder who does NOT own the source skill, the point of the whole
		# tier. (Owners already match via the owner branch of invoked_skill_clause,
		# so testing with the owner would pass even with the bug present.)
		_ensure_user(cls.ROLE_HOLDER, ["Jarvis User", cls.AUD_ROLE])

	def _promote_to_role(self, slug: str) -> str:
		"""Requester USER_A's private skill -> reviewer-approved Role copy. Returns
		the shared copy's docname."""
		from jarvis.chat import custom_skills_api

		src = _mk_skill(USER_A, slug, scope="User")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(src.name, "Role", target_role=self.AUD_ROLE)
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(req["request"], 1)
		self.assertTrue(out["ok"])
		return out["materialized"]

	# ── #478: the promotion must write allowed_roles, not just target_role ──────
	def test_role_promotion_writes_allowed_roles_alongside_target_role(self):
		shared = self._promote_to_role(f"{PFX}-roleaud")
		self.assertEqual(frappe.db.get_value(SKILL, shared, "scope"), "Role")
		self.assertEqual(frappe.db.get_value(SKILL, shared, "target_role"), self.AUD_ROLE)
		self.assertEqual(
			frappe.get_all(
				"Jarvis Custom Skill Allowed Role",
				filters={"parent": shared, "parenttype": SKILL},
				pluck="role",
			),
			[self.AUD_ROLE],
		)

	def test_role_promotion_to_multiple_roles(self):
		"""Multi-role (#478 extended): one request naming SEVERAL roles materializes a
		Role skill whose allowed_roles is the WHOLE set (target_role = the first). A
		holder of ANY named role - not only the primary - can use it, and a stranger
		holding neither still cannot."""
		from jarvis.chat import custom_skills_api
		from jarvis.jarvis.doctype.jarvis_custom_skill.jarvis_custom_skill import user_can_use_skill

		second = "Accounts User"
		owner = _ensure_user("p2-multiowner@example.com", ["Jarvis User", self.AUD_ROLE, second])
		holder2 = _ensure_user("p2-multiholder@example.com", ["Jarvis User", second])  # NOT Sales User
		self.addCleanup(lambda: frappe.db.delete(SKILL, {"owner": owner}))
		self.addCleanup(lambda: frappe.db.delete("Jarvis Skill Promotion Request", {"owner": owner}))

		src = _mk_skill(owner, f"{PFX}-multirole", scope="User")
		with _as(owner):
			req = custom_skills_api.request_skill_promotion(
				src.name, "Role", target_roles=[self.AUD_ROLE, second]
			)
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(req["request"], 1)
		self.assertTrue(out["ok"])
		shared = out["materialized"]

		# target_role is the primary (first); allowed_roles is the FULL set.
		self.assertEqual(frappe.db.get_value(SKILL, shared, "target_role"), self.AUD_ROLE)
		self.assertEqual(
			set(
				frappe.get_all(
					"Jarvis Custom Skill Allowed Role",
					filters={"parent": shared, "parenttype": SKILL},
					pluck="role",
				)
			),
			{self.AUD_ROLE, second},
		)
		# A holder of the SECOND role (never the primary) can use it - the whole point.
		doc = frappe.get_doc(SKILL, shared)
		self.assertTrue(user_can_use_skill(doc, holder2, frappe.get_roles(holder2)))
		# A Jarvis-User-only stranger still cannot.
		self.assertFalse(user_can_use_skill(doc, USER_B, frappe.get_roles(USER_B)))

	def test_role_promotion_rejects_a_role_the_requester_cannot_target(self):
		"""Server-side gate: a requester may only name roles in their OWN promotable
		set - a hand-crafted request for a role they do not hold is refused, even
		though the old single-role path validated presence only."""
		from jarvis.chat import custom_skills_api

		src = _mk_skill(USER_A, f"{PFX}-badrole", scope="User")
		with _as(USER_A), self.assertRaises(frappe.ValidationError):
			# USER_A holds Sales User, never "System Manager"; naming it must be refused.
			custom_skills_api.request_skill_promotion(
				src.name, "Role", target_roles=[self.AUD_ROLE, "System Manager"]
			)

	def test_role_promotion_accepts_json_string_target_roles(self):
		"""Regression: the SPA sends target_roles as a JSON-encoded STRING (the
		deleteCustomSkillsBulk convention), so the whitelisted endpoint must accept a
		str and decode it. The original ``list``-only annotation made Frappe's type
		validator reject the live request with a FrappeTypeError before any code ran."""
		import json

		from jarvis.chat import custom_skills_api

		second = "Accounts User"
		owner = _ensure_user("p2-jsonroles@example.com", ["Jarvis User", self.AUD_ROLE, second])
		self.addCleanup(lambda: frappe.db.delete(SKILL, {"owner": owner}))
		self.addCleanup(lambda: frappe.db.delete("Jarvis Skill Promotion Request", {"owner": owner}))

		src = _mk_skill(owner, f"{PFX}-jsonroles", scope="User")
		with _as(owner):
			req = custom_skills_api.request_skill_promotion(
				src.name, "Role", target_roles=json.dumps([self.AUD_ROLE, second])
			)
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(req["request"], 1)
		self.assertTrue(out["ok"])
		self.assertEqual(
			set(
				frappe.get_all(
					"Jarvis Custom Skill Allowed Role",
					filters={"parent": out["materialized"], "parenttype": SKILL},
					pluck="role",
				)
			),
			{self.AUD_ROLE, second},
		)

	# ── reviewer-side role trimming: approve a SUBSET, never widen the ask ──────
	def test_reviewer_approves_role_subset(self):
		"""The reviewer may NARROW a multi-role request: approving a kept subset
		publishes exactly those roles (target_role = the first kept), and a holder of
		a DROPPED role loses access even though it was requested."""
		from jarvis.chat import custom_skills_api
		from jarvis.jarvis.doctype.jarvis_custom_skill.jarvis_custom_skill import user_can_use_skill

		second = "Accounts User"
		owner = _ensure_user("p2-trimowner@example.com", ["Jarvis User", self.AUD_ROLE, second])
		dropped_holder = _ensure_user("p2-trimdropped@example.com", ["Jarvis User", self.AUD_ROLE])
		kept_holder = _ensure_user("p2-trimkept@example.com", ["Jarvis User", second])
		self.addCleanup(lambda: frappe.db.delete(SKILL, {"owner": owner}))
		self.addCleanup(lambda: frappe.db.delete("Jarvis Skill Promotion Request", {"owner": owner}))

		src = _mk_skill(owner, f"{PFX}-trim", scope="User")
		with _as(owner):
			req = custom_skills_api.request_skill_promotion(
				src.name, "Role", target_roles=[self.AUD_ROLE, second]
			)
		# Reviewer drops the PRIMARY (Sales User), keeps only Accounts User.
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(req["request"], 1, approved_roles=[second])
		self.assertTrue(out["ok"])
		shared = out["materialized"]

		self.assertEqual(frappe.db.get_value(SKILL, shared, "target_role"), second)
		self.assertEqual(
			frappe.get_all(
				"Jarvis Custom Skill Allowed Role",
				filters={"parent": shared, "parenttype": SKILL},
				pluck="role",
			),
			[second],
		)
		doc = frappe.get_doc(SKILL, shared)
		self.assertTrue(user_can_use_skill(doc, kept_holder, frappe.get_roles(kept_holder)))
		# The DROPPED role confers no access, though the requester had asked for it.
		self.assertFalse(user_can_use_skill(doc, dropped_holder, frappe.get_roles(dropped_holder)))

	def test_reviewer_cannot_approve_role_outside_request(self):
		"""Anti-escalation: the reviewer can only approve roles the requester ASKED
		for. A role outside the request is refused and NOTHING is published."""
		from jarvis.chat import custom_skills_api

		owner = _ensure_user("p2-escalowner@example.com", ["Jarvis User", self.AUD_ROLE])
		self.addCleanup(lambda: frappe.db.delete(SKILL, {"owner": owner}))
		self.addCleanup(lambda: frappe.db.delete("Jarvis Skill Promotion Request", {"owner": owner}))

		src = _mk_skill(owner, f"{PFX}-escal", scope="User")
		with _as(owner):
			req = custom_skills_api.request_skill_promotion(src.name, "Role", target_role=self.AUD_ROLE)
		with _as(REVIEWER), self.assertRaises(frappe.PermissionError):
			custom_skills_api.decide_skill_promotion(
				req["request"], 1, approved_roles=[self.AUD_ROLE, "Accounts User"]
			)
		# Nothing published; the request is still Pending and the source still private.
		self.assertEqual(
			frappe.db.get_value("Jarvis Skill Promotion Request", req["request"], "status"), "Pending"
		)
		self.assertEqual(frappe.db.get_value(SKILL, src.name, "scope"), "User")

	def test_reviewer_cannot_approve_empty_role_set(self):
		"""Removing ALL roles is not an approval - the reviewer must reject instead."""
		from jarvis.chat import custom_skills_api

		owner = _ensure_user("p2-emptyowner@example.com", ["Jarvis User", self.AUD_ROLE])
		self.addCleanup(lambda: frappe.db.delete(SKILL, {"owner": owner}))
		self.addCleanup(lambda: frappe.db.delete("Jarvis Skill Promotion Request", {"owner": owner}))

		src = _mk_skill(owner, f"{PFX}-empty", scope="User")
		with _as(owner):
			req = custom_skills_api.request_skill_promotion(src.name, "Role", target_role=self.AUD_ROLE)
		with _as(REVIEWER), self.assertRaises(frappe.ValidationError):
			custom_skills_api.decide_skill_promotion(req["request"], 1, approved_roles=[])
		self.assertEqual(
			frappe.db.get_value("Jarvis Skill Promotion Request", req["request"], "status"), "Pending"
		)

	def test_approve_without_approved_roles_grants_full_set(self):
		"""Back-compat: omitting approved_roles publishes the FULL requested set."""
		from jarvis.chat import custom_skills_api

		second = "Accounts User"
		owner = _ensure_user("p2-fullowner@example.com", ["Jarvis User", self.AUD_ROLE, second])
		self.addCleanup(lambda: frappe.db.delete(SKILL, {"owner": owner}))
		self.addCleanup(lambda: frappe.db.delete("Jarvis Skill Promotion Request", {"owner": owner}))

		src = _mk_skill(owner, f"{PFX}-full", scope="User")
		with _as(owner):
			req = custom_skills_api.request_skill_promotion(
				src.name, "Role", target_roles=[self.AUD_ROLE, second]
			)
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(req["request"], 1)  # no approved_roles
		self.assertEqual(
			set(
				frappe.get_all(
					"Jarvis Custom Skill Allowed Role",
					filters={"parent": out["materialized"], "parenttype": SKILL},
					pluck="role",
				)
			),
			{self.AUD_ROLE, second},
		)

	def test_reviewer_approved_roles_accepts_json_string(self):
		"""The approve payload arrives as a JSON-encoded STRING (Frappe form-data);
		the endpoint must decode it like target_roles - no FrappeTypeError."""
		import json

		from jarvis.chat import custom_skills_api

		second = "Accounts User"
		owner = _ensure_user("p2-jsonapprove@example.com", ["Jarvis User", self.AUD_ROLE, second])
		self.addCleanup(lambda: frappe.db.delete(SKILL, {"owner": owner}))
		self.addCleanup(lambda: frappe.db.delete("Jarvis Skill Promotion Request", {"owner": owner}))

		src = _mk_skill(owner, f"{PFX}-jsonapprove", scope="User")
		with _as(owner):
			req = custom_skills_api.request_skill_promotion(
				src.name, "Role", target_roles=[self.AUD_ROLE, second]
			)
		with _as(REVIEWER):
			out = custom_skills_api.decide_skill_promotion(
				req["request"], 1, approved_roles=json.dumps([second])
			)
		self.assertTrue(out["ok"])
		self.assertEqual(
			frappe.get_all(
				"Jarvis Custom Skill Allowed Role",
				filters={"parent": out["materialized"], "parenttype": SKILL},
				pluck="role",
			),
			[second],
		)

	def test_promotion_queue_serializes_target_roles(self):
		"""The reviewer-queue serializer carries the FULL ordered role set so the card
		renders every role (not just the primary)."""
		from jarvis.chat import custom_skills_api

		second = "Accounts User"
		owner = _ensure_user("p2-queueowner@example.com", ["Jarvis User", self.AUD_ROLE, second])
		self.addCleanup(lambda: frappe.db.delete(SKILL, {"owner": owner}))
		self.addCleanup(lambda: frappe.db.delete("Jarvis Skill Promotion Request", {"owner": owner}))

		src = _mk_skill(owner, f"{PFX}-queue", scope="User")
		with _as(owner):
			req = custom_skills_api.request_skill_promotion(
				src.name, "Role", target_roles=[self.AUD_ROLE, second]
			)
		with _as(REVIEWER):
			rows = custom_skills_api.list_skill_promotion_requests()["rows"]
		row = next(r for r in rows if r["name"] == req["request"])
		self.assertEqual(row["target_roles"], [self.AUD_ROLE, second])

	def test_role_promoted_skill_is_slug_invocable_by_a_role_holder(self):
		from jarvis.chat.custom_skills import _role_scoped_invocable_names, invoked_skill_clause

		self._promote_to_role(f"{PFX}-roleinv")
		with _as(self.ROLE_HOLDER):
			self.assertIn(f"{PFX}-roleinv", _role_scoped_invocable_names(self.ROLE_HOLDER))
			clause = invoked_skill_clause(f"/{PFX}-roleinv close the month")
		self.assertIn(prefixed_slug(f"{PFX}-roleinv"), clause)

	def test_role_promoted_skill_stays_invisible_to_a_non_role_holder(self):
		from jarvis.chat.custom_skills import invoked_skill_clause

		self._promote_to_role(f"{PFX}-rolepriv")
		with _as(USER_B):  # Jarvis User only, no Sales User
			self.assertEqual(invoked_skill_clause(f"/{PFX}-rolepriv go"), "")

	# ── #628: invocation without discovery is only useful if you already know ────
	def test_role_promoted_skill_is_listed_for_a_role_holder(self):
		"""#628: ``/slug`` fired (above) but ``list_custom_skills`` never matched on
		allowed_roles, so the composer dropdown did not show it. The feature therefore
		only worked for someone who already knew the slug existed, which is the opposite
		of what promoting a skill to a Role is for."""
		from jarvis.chat.custom_skills_api import list_custom_skills

		self._promote_to_role(f"{PFX}-rolelist")
		with _as(self.ROLE_HOLDER):
			rows = list_custom_skills()
		match = [r for r in rows if r["skill_name"] == f"{PFX}-rolelist"]
		self.assertEqual(len(match), 1, "a Role-promoted skill must be discoverable by a role holder")
		self.assertEqual(match[0]["mine"], 0)
		self.assertEqual(match[0].get("via_role"), 1, "the composer needs to tell this apart from a share")

	def test_role_promoted_skill_is_not_listed_for_a_non_role_holder(self):
		"""Discovery must not widen visibility beyond what invocation already allows."""
		from jarvis.chat.custom_skills_api import list_custom_skills

		self._promote_to_role(f"{PFX}-rolenolist")
		with _as(USER_B):  # Jarvis User only, no Sales User
			rows = list_custom_skills()
		self.assertEqual([r for r in rows if r["skill_name"] == f"{PFX}-rolenolist"], [])

	def test_a_role_skill_the_user_also_owns_is_not_listed_twice(self):
		"""The role rows are unioned onto own + shared, so an overlap would otherwise
		render the same skill twice in the dropdown."""
		from jarvis.chat.custom_skills_api import list_custom_skills

		_mk_skill(self.ROLE_HOLDER, f"{PFX}-roledup", scope="Role", target_role=self.AUD_ROLE)
		with _as(self.ROLE_HOLDER):
			rows = list_custom_skills()
		match = [r for r in rows if r["skill_name"] == f"{PFX}-roledup"]
		self.assertEqual(len(match), 1, "own + role must not duplicate the row")
		self.assertEqual(match[0]["mine"], 1, "ownership wins over the role grant")

	def test_a_disabled_role_skill_is_not_listed(self):
		"""Same enabled gate the invocation path applies, so a draft promotion does not
		surface in anyone's dropdown."""
		from jarvis.chat.custom_skills_api import list_custom_skills

		shared = self._promote_to_role(f"{PFX}-roledisabled")
		frappe.db.set_value(SKILL, shared, "enabled", 0, update_modified=False)
		frappe.db.commit()
		with _as(self.ROLE_HOLDER):
			rows = list_custom_skills()
		self.assertEqual([r for r in rows if r["skill_name"] == f"{PFX}-roledisabled"], [])

	def test_shared_by_never_renders_blank(self):
		"""Shared and role-granted rows go through one display-name lookup. A row whose
		owner is empty (a legacy row minted by a script) must still render something
		identifiable rather than a blank author."""
		from jarvis.chat.custom_skills_api import _attach_shared_by

		rows = [
			{"name": "x", "owner": self.ROLE_HOLDER},
			{"name": "y", "owner": ""},
			{"name": "z", "owner": "nobody@example.invalid"},
		]
		_attach_shared_by(rows)
		self.assertTrue(all(r["shared_by"] for r in rows), "no row may carry a blank shared_by")
		self.assertNotIn("owner", rows[0], "owner is replaced, not duplicated")
		# An unknown-but-present owner falls back to the raw id, which is still useful.
		self.assertEqual(rows[2]["shared_by"], "nobody@example.invalid")

	def test_patch_backfills_allowed_roles_on_a_pre_fix_role_skill(self):
		# The code fix only helps promotions made AFTER deploy. Rows promoted under the
		# old code carry target_role with an EMPTY allowed_roles, which is exactly the
		# broken state #478 describes, so the patch has to plant the child row.
		from jarvis.chat.custom_skills import invoked_skill_clause
		from jarvis.patches.v2_12_backfill_role_skill_allowed_roles import execute

		pre_fix = _mk_skill(REVIEWER, f"{PFX}-legacyrole", scope="Role", target_role=self.AUD_ROLE)

		def roles_on(skill) -> list:
			return frappe.get_all(
				"Jarvis Custom Skill Allowed Role",
				filters={"parent": skill, "parenttype": SKILL},
				pluck="role",
			)

		# Manufacture the legacy shape. The controller mirror now fills allowed_roles on
		# every save, so the only way to reproduce a row written before this fix is to
		# strip the child rows underneath it.
		frappe.db.delete("Jarvis Custom Skill Allowed Role", {"parent": pre_fix.name, "parenttype": SKILL})
		self.assertEqual(roles_on(pre_fix.name), [])  # the pre-fix shape
		with _as(self.ROLE_HOLDER):
			self.assertEqual(invoked_skill_clause(f"/{PFX}-legacyrole go"), "")  # dead by /slug

		execute()

		self.assertEqual(roles_on(pre_fix.name), [self.AUD_ROLE])
		with _as(self.ROLE_HOLDER):
			clause = invoked_skill_clause(f"/{PFX}-legacyrole go")
		self.assertIn(prefixed_slug(f"{PFX}-legacyrole"), clause)
		self.assertIn("jarvis__get_skill", clause)

		execute()  # idempotent: no duplicate child row on a second migrate
		self.assertEqual(roles_on(pre_fix.name), [self.AUD_ROLE])

	def test_patch_leaves_an_already_populated_row_alone(self):
		# Empty-only by design: a migration must not delete audience data it cannot prove
		# is stale. The controller mirror normalizes such a row on its next save instead.
		from jarvis.patches.v2_12_backfill_role_skill_allowed_roles import execute

		skill = _mk_skill(REVIEWER, f"{PFX}-preset", scope="Role", target_role=self.AUD_ROLE)
		# Plant a second role directly, bypassing the controller mirror, to model an
		# operator-set audience the patch must not touch. Only a row with a COMPLETELY
		# empty allowed_roles is in scope for the backfill.
		frappe.get_doc(
			{
				"doctype": "Jarvis Custom Skill Allowed Role",
				"parenttype": SKILL,
				"parentfield": "allowed_roles",
				"parent": skill.name,
				"role": "Purchase User",
			}
		).insert(ignore_permissions=True)
		before = sorted(
			frappe.get_all(
				"Jarvis Custom Skill Allowed Role",
				filters={"parent": skill.name, "parenttype": SKILL},
				pluck="role",
			)
		)
		execute()
		self.assertEqual(
			sorted(
				frappe.get_all(
					"Jarvis Custom Skill Allowed Role",
					filters={"parent": skill.name, "parenttype": SKILL},
					pluck="role",
				)
			),
			before,
		)

	def test_desk_retarget_rewrites_the_mirror_and_drops_the_stale_role(self):
		# The gap a promotion-seam-only fix leaves: a reviewer re-pointing target_role in
		# Desk or over REST must not leave the old role still able to fire /slug.
		from jarvis.chat.custom_skills import invoked_skill_clause

		shared = self._promote_to_role(f"{PFX}-retarget")
		with _as(self.ROLE_HOLDER):
			self.assertIn(prefixed_slug(f"{PFX}-retarget"), invoked_skill_clause(f"/{PFX}-retarget go"))
		with _as(REVIEWER):
			doc = frappe.get_doc(SKILL, shared)
			doc.target_role = "Purchase User"
			doc.save(ignore_permissions=True)
		self.assertEqual(
			frappe.get_all(
				"Jarvis Custom Skill Allowed Role",
				filters={"parent": shared, "parenttype": SKILL},
				pluck="role",
			),
			["Purchase User"],
		)
		with _as(self.ROLE_HOLDER):  # the re-targeted-away role loses /slug too
			self.assertEqual(invoked_skill_clause(f"/{PFX}-retarget go"), "")

	def test_role_to_org_widen_clears_allowed_roles_and_stays_pushable(self):
		# The Role copy's allowed_roles row must NOT survive a widen to Org: an Org
		# row carrying allowed_roles is "role-restricted" and _pushable_org_rows drops
		# it, which would silently un-push the skill the reviewer just widened.
		from jarvis.chat import custom_skills, custom_skills_api

		shared = self._promote_to_role(f"{PFX}-widen")

		def roles_on() -> list:
			return frappe.get_all(
				"Jarvis Custom Skill Allowed Role",
				filters={"parent": shared, "parenttype": SKILL},
				pluck="role",
			)

		# Pin the BEFORE state, so the assertion below proves a clear actually happened
		# rather than passing vacuously against a row that never carried the role.
		self.assertEqual(roles_on(), [self.AUD_ROLE])
		src = frappe.db.get_value(SKILL, shared, "source_skill")
		with _as(USER_A):
			req = custom_skills_api.request_skill_promotion(src, "Org")
		with _as(REVIEWER):
			self.assertTrue(custom_skills_api.decide_skill_promotion(req["request"], 1)["ok"])
		self.assertEqual(frappe.db.get_value(SKILL, shared, "scope"), "Org")
		self.assertEqual(roles_on(), [])
		self.assertIn(prefixed_slug(f"{PFX}-widen"), {p["slug"] for p in custom_skills.build_push_payload()})

	# ── #477, then pointer bodies: every invoked skill is fetched, none is "on disk" ───
	def test_pushed_org_skill_gets_the_fetch_clause_too(self):
		from jarvis.chat.custom_skills import invoked_skill_clause

		# Owned by the invoker: /slug matches on owner / shared_with / role, so an Org
		# skill is only ever invocable by someone one of those three admits.
		_mk_skill(USER_A, f"{PFX}-ondisk", scope="Org")
		self.assertIn(prefixed_slug(f"{PFX}-ondisk"), {p["slug"] for p in build_push_payload()})
		with _as(USER_A):
			clause = invoked_skill_clause(f"/{PFX}-ondisk run it")
		# Its file in the container holds a pointer, not its instructions.
		self.assertIn(prefixed_slug(f"{PFX}-ondisk"), clause)
		self.assertIn("jarvis__get_skill", clause)
		self.assertNotIn("apply them", clause)

	def test_a_private_skill_shared_with_the_invoker_gets_the_fetch_clause(self):
		from jarvis.chat.custom_skills import invoked_skill_clause

		_mk_skill(USER_B, f"{PFX}-sharedpriv", scope="User", shared_with=[USER_A])
		with _as(USER_A):
			clause = invoked_skill_clause(f"/{PFX}-sharedpriv run it")
		self.assertIn(prefixed_slug(f"{PFX}-sharedpriv"), clause)
		self.assertIn("jarvis__get_skill", clause)
		self.assertNotIn("apply them", clause)

	def test_role_restricted_org_skill_gets_the_fetch_clause_not_the_on_disk_one(self):
		# The exact failing scenario in #477: an Org skill narrowed by allowed_roles is
		# dropped from the push, so naming it as installed pointed the agent at a dir
		# that the next reconcile deleted.
		from jarvis.chat.custom_skills import invoked_skill_clause

		_mk_skill(REVIEWER, f"{PFX}-narrowed", scope="Org", allowed_roles=[self.AUD_ROLE])
		self.assertNotIn(prefixed_slug(f"{PFX}-narrowed"), {p["slug"] for p in build_push_payload()})
		with _as(self.ROLE_HOLDER):
			clause = invoked_skill_clause(f"/{PFX}-narrowed please")
		self.assertIn(prefixed_slug(f"{PFX}-narrowed"), clause)
		self.assertIn("jarvis__get_skill", clause)
		self.assertNotIn("apply them", clause)
		# and it must not imply container-side access to a body that is not there
		self.assertNotIn("workspace", clause)

	def test_role_promoted_skill_gets_the_fetch_clause(self):
		# The #478 <-> #477 join: Role scope is excluded from the push outright, so the
		# skill #478 just made invocable must NOT be announced as an on-disk directory.
		from jarvis.chat.custom_skills import invoked_skill_clause

		self._promote_to_role(f"{PFX}-rolefetch")
		self.assertNotIn(prefixed_slug(f"{PFX}-rolefetch"), {p["slug"] for p in build_push_payload()})
		with _as(self.ROLE_HOLDER):
			clause = invoked_skill_clause(f"/{PFX}-rolefetch now")
		self.assertIn("jarvis__get_skill", clause)
		self.assertNotIn("apply them", clause)

	def test_private_user_skill_invoked_by_its_owner_gets_the_fetch_clause(self):
		# User-scope rows are excluded from the push too, so the owner's own /slug hit
		# the same phantom-directory bug.
		from jarvis.chat.custom_skills import invoked_skill_clause

		_mk_skill(USER_A, f"{PFX}-mine", scope="User")
		with _as(USER_A):
			clause = invoked_skill_clause(f"/{PFX}-mine draft it")
		self.assertIn("jarvis__get_skill", clause)
		self.assertNotIn("apply them", clause)

	def test_org_skill_past_the_push_cap_gets_the_fetch_clause(self):
		# A skill the push dropped off the tail has no file in the container at all:
		# it is fetched like the rest.
		from jarvis.chat import custom_skills
		from jarvis.chat.custom_skills import invoked_skill_clause

		_mk_skill(USER_A, f"{PFX}-zzz-capped", scope="Org")
		base = custom_skills.pushable_org_skill_count()
		# Shrink the cap so the alphabetically-last row is the one truncated out.
		with patch.object(custom_skills, "MAX_SKILLS_PER_PUSH", base - 1):
			dropped = {p["slug"] for p in custom_skills.build_push_payload()}
			self.assertNotIn(prefixed_slug(f"{PFX}-zzz-capped"), dropped)
			with _as(USER_A):
				clause = invoked_skill_clause(f"/{PFX}-zzz-capped go")
		self.assertIn(prefixed_slug(f"{PFX}-zzz-capped"), clause)
		self.assertIn("jarvis__get_skill", clause)
		self.assertNotIn("apply them", clause)

	def test_one_message_names_every_invoked_skill_once(self):
		from jarvis.chat.custom_skills import invoked_skill_clause

		_mk_skill(self.ROLE_HOLDER, f"{PFX}-bothdisk", scope="Org")  # owned -> pushed
		_mk_skill(REVIEWER, f"{PFX}-bothrole", scope="Org", allowed_roles=[self.AUD_ROLE])
		with _as(self.ROLE_HOLDER):
			clause = invoked_skill_clause(f"/{PFX}-bothdisk then /{PFX}-bothrole")
		self.assertNotIn("apply them", clause)
		self.assertEqual(clause.count("jarvis__get_skill"), 1)
		for slug in (f"{PFX}-bothdisk", f"{PFX}-bothrole"):
			self.assertEqual(clause.count(prefixed_slug(slug)), 1)
