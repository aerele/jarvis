"""Jarvis Agent Installation DocType controller.

One row per (owner, agent) — a customer user installing a marketplace agent.
Owner-scoped (``if_owner`` permission), exactly like ``Jarvis Custom Skill``.
Enabling / scheduling is a pure DB write (no container restart); the bundle is
only pushed to the container on an explicit Apply
(``jarvis.chat.agents_api.apply_agents``).

All validation lives here so it runs on every insert/save regardless of whether
the write came from the SPA, the Desk, or a test — mirroring
``jarvis_custom_skill.py``.
"""

import frappe
from frappe import _
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

LISTING = "Jarvis Agent Listing"

# Per-owner install cap, mirroring jarvis_custom_skill._validate_owner_cap.
MAX_INSTALLS_PER_OWNER = 20


class JarvisAgentInstallation(NotRenamable, Document):
	def validate(self):
		# Code-owned closure comes before mutable listing/installability state.
		# This blocks Desk, REST, imports, and crafted ORM saves alike.
		from jarvis.chat.agent_closure import validate_installation

		validate_installation(self)
		self._guard_registry_no_runtime()
		self._default_reviewer()
		self._guard_installability()
		self._guard_operator_visibility()
		self._validate_unique_per_owner()
		self._validate_owner_cap()
		self._validate_run_as_user()
		self._guard_statutory_payroll_scope()
		self._guard_stock_variance_scope()
		self._validate_schedule_time()
		self._validate_schedule_day_of_month()
		self._validate_agent_config()
		self._validate_fefo_schedule_configuration()
		self._validate_schedule_budget()
		self._guard_activation_transition()

	def _guard_registry_no_runtime(self):
		"""Refuse new or enabled installs of a reviewed no-runtime teaser.

		Existing disabled rows stay recoverable, so an old or manually changed row
		can still be disabled, repaired, or removed without becoming runnable.
		"""
		from jarvis.chat.agent_catalog import registry_is_coming_soon_no_runtime

		if not registry_is_coming_soon_no_runtime(self.agent):
			return
		if self.is_new():
			frappe.throw(
				_("This agent is not available to install."),
				frappe.PermissionError,
				title=_("Agent not available"),
			)
		if frappe.utils.cint(self.get("enabled")):
			frappe.throw(
				_("This agent has no runnable bundled workflow and cannot be enabled."),
				frappe.PermissionError,
				title=_("Agent not available"),
			)

	def on_update(self):
		self._audit_cross_user_run_as()

	def _default_reviewer(self):
		"""PP-4: ``reviewer`` is reqd — the named human who sees this installation's
		SHADOW output (findings/dashboards) and whose explicit sign-off is the only
		path to ``live``. Default it to the run-as user (which itself defaults to the
		installer) so every write surface (SPA / Desk / data import / direct save /
		test) gets a sensible reviewer without the caller having to supply one; a
		Jarvis Admin may retarget it. Never leave it empty — a shadow install with no
		reviewer would have no one who can see its output or promote it. Runs before
		Frappe's mandatory check, so it satisfies ``reqd`` on every surface."""
		if not (self.reviewer or "").strip():
			self.reviewer = self.run_as_user or self.owner or frappe.session.user

	def _guard_installability(self):
		"""PP-3 / R5-J8: a capability is INSTALLABLE only when its listing's
		``min_apps`` are all installed AND its required DocTypes all exist. This is
		the authoritative install-time gate — it runs on EVERY insert/save regardless
		of surface (SPA / Desk / import / test), so an absent dependency can never
		enter through a path ``install_agent`` does not own.

		On a FRESH install an unmet dependency is refused (typed reason
		``app_absent_or_ineligible``) and the row is never created. For an EXISTING
		row the reconcile hook owns the ``installable`` flag (it marks a row 0 when an
		app disappears AFTER install, without deleting it); here we only refuse
		flipping such a row to ``enabled`` — the run/push gates cover the rest. A
		save that neither installs nor enables (e.g. a config edit on an already
		non-installable row) is left alone so it can still be repaired/uninstalled."""
		from jarvis.chat.agent_installability import evaluate_installability

		ok, reason, detail = evaluate_installability(self.agent)
		if self.is_new():
			if not ok:
				self.installable = 0
				self.not_installable_reason = reason
				frappe.throw(
					_("This agent requires {0}; it cannot be installed here.").format(detail),
					title=_("This agent cannot run here"),
				)
			self.installable = 1
			self.not_installable_reason = ""
			return
		# Existing row: never re-throw merely for being non-installable (reconcile
		# stamped it; the row must stay editable/uninstallable). But forbid ENABLING
		# a non-installable capability on ANY surface.
		if frappe.utils.cint(self.get("enabled")) and not ok:
			frappe.throw(
				_("This agent requires {0}; enable it once the dependency is present.").format(detail),
				title=_("This agent cannot run here"),
			)

	def _guard_operator_visibility(self):
		"""Operator overlay: a ``teaser`` (coming-soon) or ``hidden`` (withdrawn) agent
		is not installable. NEW installs ONLY — an EXISTING install of an agent later
		set teaser/hidden keeps working (grandfathering). This gate is deliberately
		SEPARATE from ``_guard_installability``/``evaluate_installability`` so
		``reconcile_installations`` never strips an existing install from the roster.

		Two tiers, by who set the visibility:
		- OPERATOR-GOVERNED (fleet policy) teaser/hidden -> HARD gate: not installable by
		  ANYONE, tenant admins included (the "disable"/coming-soon guarantee — an unreleased
		  or withdrawn agent must not be installable anywhere on the fleet).
		- tenant-local teaser/hidden (a tenant's own catalogue tidy) -> a Jarvis Admin may
		  still create an install (dogfood/testing), unchanged from Phase 1."""
		if not self.is_new():
			return
		from jarvis import catalogue_visibility
		from jarvis.permissions import has_jarvis_admin_access

		# Governed slugs are ALWAYS teaser/hidden (available == ungoverned), and the stored
		# keyset is authoritative — check it FIRST, before the local listing field. That field
		# can transiently lag at 'available' between a bundle sync creating the listing and the
		# next pull re-asserting the policy; a governed agent must be un-installable by ANYONE
		# (tenant admins included) in that window too.
		if catalogue_visibility.is_operator_governed(self.agent):
			frappe.throw(
				_("This agent is not available to install."),
				frappe.PermissionError,
				title=_("Agent not available"),
			)
		# Tenant-local teaser/hidden (a tenant's own catalogue tidy): a Jarvis Admin may still
		# dogfood-install it, unchanged from Phase 1.
		vis = frappe.db.get_value("Jarvis Agent Listing", self.agent, "operator_visibility") or "available"
		if vis != "available" and not has_jarvis_admin_access(frappe.session.user):
			frappe.throw(
				_("This agent is not available to install."),
				frappe.PermissionError,
				title=_("Agent not available"),
			)

	def _guard_activation_transition(self):
		"""PP-4 / PP-6: ``activation_state`` is THE flag. A fresh install is always
		born in ``shadow`` (it may not skip the reviewer-calibration stage), and the
		flip ``shadow -> live`` happens ONLY through the reviewer promotion path
		(``agents_api.promote_installation``, which stamps ``promoted_by``/
		``promoted_at``, checks the PP-6 global activation budget and writes a PP-5
		provenance event) and ``live -> shadow`` ONLY through the demotion/kill path —
		each sets its dedicated flag. A plain ORM save (a customer editing the row, a
		generic-REST PUT) may NOT flip it: that would bypass the sign-off, the who/when
		audit and the budget ceiling."""
		if self.is_new():
			if (self.activation_state or "shadow") != "shadow":
				frappe.throw(
					_("A new installation activates in shadow; promote it via reviewer sign-off (PP-4).")
				)
			return
		before = self.get_doc_before_save()
		if not before:
			return
		old = before.get("activation_state") or "shadow"
		new = self.activation_state or "shadow"
		if old == new:
			return
		if old == "shadow" and new == "live" and self.flags.get("promoting"):
			return
		if old == "live" and new == "shadow" and self.flags.get("demoting"):
			return
		frappe.throw(
			_("activation_state flips only via the reviewer promotion / demotion path (PP-4)."),
			frappe.PermissionError,
		)

	def _validate_schedule_time(self):
		"""#648: refuse a ``schedule_time`` that is not a time of day.

		The agent twin of ``JarvisMacro._validate_schedule_time`` (#472), and it has to
		live here for the same reason: Frappe runs the controller BEFORE its own Time
		field check (``Document.insert`` calls ``run_before_save_methods`` and only then
		``_validate``), so by the time the framework would object the value has already
		reached the schedule arithmetic. MariaDB's TIME column accepts up to 838:59:59,
		so the storage layer is not the guard either.

		``agents_api.set_schedule`` alone is not enough: it is one write surface among
		several, and a Desk edit, a data import, a bulk edit or a direct ``doc.save()``
		all bypass it. Since #472 made ``parse_schedule_seconds`` total, an out-of-range
		value no longer crashes the sweep, it silently schedules 09:00 instead — so
		without this check a customer who typed 99:00 would see runs at 09:00 with no
		explanation. Refusing at save is the honest answer.

		Checked whenever a value is PRESENT, not only when ``schedule_enabled`` is on:
		with the schedule off a bad value persists happily, and a later flip of
		``schedule_enabled`` would hand the stored garbage straight to the sweep.

		Runs on EVERY save, exactly like the macro sibling, and deliberately not scoped
		to "only when schedule_time changed". Review asked whether that strands a row
		holding a legacy bad value, since ``set_enabled`` and ``set_config`` both go
		through ``doc.save()``. It cannot, because such a row cannot be saved at all
		either way: the only values this check rejects that MariaDB will still STORE are
		``>= 24:00:00``, and those come back from a TIME column as a
		``datetime.timedelta`` with a days component, which Frappe writes back as
		``"4 days, 3:00:00"`` and MariaDB then refuses with error 1292. So there is no
		value that is simultaneously persistable, rejected here, and able to survive a
		read/write round trip. Scoping the check would add a branch for a state that
		cannot exist, and would split this rule from the macro one it shares."""
		from jarvis.chat.macro_scheduler import validate_schedule_time_or_throw

		validate_schedule_time_or_throw(self.schedule_time)

	def _validate_schedule_day_of_month(self):
		"""#653: the agent twin of ``JarvisMacro._validate_schedule_day_of_month`` -
		refuse a ``schedule_day_of_month`` outside 1-31 on every save surface, for the
		same reason ``_validate_schedule_time`` above gives (a Desk edit / data import /
		direct ``doc.save()`` all bypass ``agents_api.set_schedule``). The weekday Select
		is range-checked by the framework's own ``_validate_selects``; this Int field is
		not, so the check is explicit. Shared rule lives in ``macro_scheduler`` so this
		controller and ``JarvisMacro`` cannot drift apart."""
		from jarvis.chat.macro_scheduler import validate_schedule_day_of_month_or_throw

		validate_schedule_day_of_month_or_throw(self.schedule_day_of_month)

	def _validate_agent_config(self):
		"""Keep malformed FEFO settings out of every direct save surface.

		Incomplete policy is intentionally allowed so an owner can save setup in
		steps.  A supplied invalid value or the retired nested scope declaration is
		never useful and must not persist through Desk, REST, import, or the SPA.
		"""
		if self.agent != "fefo-expiry-compliance-auditor":
			return
		if not self.is_new() and not self.has_value_changed("config"):
			return
		from jarvis.chat.fefo_expiry_compliance import validate_configuration_edit

		try:
			validate_configuration_edit(self.config or "{}")
		except ValueError as exc:
			frappe.throw(str(exc))

	def _validate_fefo_schedule_configuration(self):
		"""Preflight every enabled FEFO schedule before this document is saved.

		This is the authoritative direct-save guard.  It deliberately does not run
		on a disable, so a legacy invalid schedule remains recoverable.
		"""
		if self.agent != "fefo-expiry-compliance-auditor" or not frappe.utils.cint(
			self.get("schedule_enabled")
		):
			return
		from jarvis.chat.fefo_expiry_compliance import assert_schedule_configuration

		assert_schedule_configuration(self)

	def _validate_schedule_budget(self):
		"""A14: warn (do not hard-block) when an enabled schedule's expected monthly
		runs exceed the per-installation run budget — the run would be starved
		mid-month, so surface it at configuration time rather than as a silent
		month-long outage. A msgprint (not a throw) keeps daily/weekly saves working
		while flagging a budget that a bench admin set too low."""
		if not self.get("schedule_enabled"):
			return
		from jarvis.chat.agent_scheduler import (
			_agent_run_budget_monthly,
			_expected_monthly_runs,
		)

		expected = _expected_monthly_runs(self.get("schedule_frequency"))
		budget = _agent_run_budget_monthly()
		if expected > budget:
			frappe.msgprint(
				_(
					"The run budget is too low. This {0} schedule needs {1} runs a month but your limit is {2}. "
					"Later runs this month will be skipped. Ask your workspace admin to raise the agent "
					"run budget in Jarvis Settings."
				).format(self.get("schedule_frequency") or "daily", expected, budget),
				indicator="orange",
				alert=True,
			)

	def _audit_cross_user_run_as(self):
		"""FIX 10 / A4: audit EVERY cross-user run_as mapping, on ANY write surface —
		Desk form, data import, bulk edit, direct ``doc.save()``, not just the SPA
		``set_run_as_user`` endpoint. The escalation GUARD is in validate() (holds
		everywhere); this makes the AUDIT hold everywhere too, so the exact authority
		residual A4 requires to be traceable can never occur untraced. Fires only when
		run_as_user CHANGES to someone OTHER than the setter (a self-map is not an
		escalation); the Link-free Data activity row survives the uninstall cascade."""
		target = (self.run_as_user or "").strip()
		setter = frappe.session.user
		if not target or target == setter:
			return
		before = self.get_doc_before_save()
		old = ((before.run_as_user or "").strip()) if before else ""
		if old == target:
			return  # unchanged mapping — an incidental save, already audited when set
		from jarvis.chat.agent_activity import log_activity

		log_activity(
			agent=self.agent,
			agent_title=frappe.db.get_value(LISTING, self.agent, "title"),
			installation=self.name,
			action="run_as_changed",
			detail=f"run as {target} (set by {setter})"
			+ (" (scoped visibility)" if self.get("scoped_visibility") else ""),
			owner=self.owner,
		)

	def _validate_unique_per_owner(self):
		# One install of a given agent per owner. This is the FRIENDLY path only:
		# check-then-act cannot serialize two concurrent inserts (both see no clash
		# under REPEATABLE READ and both commit under distinct hash names — #460),
		# so the real guarantee is the composite unique index created in
		# ``on_doctype_update`` below. Keep this check first so the ordinary
		# double-install gets a readable message instead of a constraint error.
		owner = self.owner or frappe.session.user
		clash = frappe.db.exists(
			"Jarvis Agent Installation",
			{"owner": owner, "agent": self.agent, "name": ["!=", self.name or ""]},
		)
		if clash:
			frappe.throw(_("You have already installed this agent."))

	def _validate_owner_cap(self):
		if not self.is_new():
			return
		owner = self.owner or frappe.session.user
		count = frappe.db.count("Jarvis Agent Installation", {"owner": owner})
		if count >= MAX_INSTALLS_PER_OWNER:
			frappe.throw(_("You can have at most {0} installed agents.").format(MAX_INSTALLS_PER_OWNER))

	# ------------------------------------------------------------------ #
	# run_as_user — the moat's second half (A4 escalation + A12 perms).
	#
	# This runs on EVERY insert/save regardless of write surface (SPA / Desk /
	# test), so it — not the API layer — is the authoritative escalation guard:
	# the bench trusts the per-run Jarvis Chat Session row and enforces NOTHING
	# at call_tool, so install-time is the only place a low-priv installer can be
	# stopped from mapping the agent to run as a high-priv user (data exfil).
	#
	# A NON-EMPTY mapping is litigated regardless of ``enabled``: a disabled row
	# must never be usable to stage an unvetted run_as_user that a later enable
	# would wave through (the "unchanged mapping" short-circuit below would skip
	# it). Only the BLANK case is conditional on enabled.
	# ------------------------------------------------------------------ #
	def _validate_run_as_user(self):
		target = (self.run_as_user or "").strip()
		if not target:
			# An ENABLED install must name the identity its runs execute as, so a
			# blank one is still refused on that path (and the explicit throw keeps
			# the escalation block below from ever running against a None). A
			# DISABLED install runs nothing — the scheduler filters on enabled=1 —
			# so it needs no executing identity, and refusing a blank one there had
			# a real cost: legacy rows predate the field and carry NULL, and since
			# ``agents_api.set_enabled`` disables through ``doc.save()`` -> validate(),
			# an unconditional throw made such a row impossible to DISABLE through
			# any supported surface. That is the only escape from a bench whose
			# agent push a legacy row has broken, so it must stay open.
			#
			# NOTE: this is the authoritative check — the field's Desk-side
			# ``mandatory_depends_on: eval:doc.enabled`` is a form cue only
			# (frappe evaluates it in JS, never in _validate_mandatory).
			if frappe.utils.cint(self.get("enabled")):
				frappe.throw(_("Run-as user is required."))
			return

		# Only re-litigate the mapping when it is actually being (re)assigned.
		# An unrelated save (enable / schedule / config) on a row whose
		# run_as_user is unchanged must not be blocked just because, e.g., an
		# System Manager earlier mapped it cross-user, and perms drift is re-checked at
		# each run's session-mint, not on every incidental write.
		if not self.is_new():
			old = frappe.db.get_value("Jarvis Agent Installation", self.name, "run_as_user")
			if old and old == target:
				return

		# Existence + enabled + never Administrator/Guest — reuse the exact
		# fail-closed shape the scheduler applies at run time.
		from jarvis.chat.agent_scheduler import _valid_owner

		if not _valid_owner(target):
			frappe.throw(_("Run-as user must be an existing, enabled, non-system user."))

		self._validate_run_as_escalation(target)
		self._validate_run_as_permissions(target)

	def _guard_stock_variance_scope(self):
		"""Check a Stock Variance Warehouse root as its execution identity.

		The person who edits an installation can differ from run_as_user. The
		Warehouse and Company checks must therefore run as run_as_user on every
		save: this covers an enable, a run-as remap, and a disabled setup draft.
		An empty disabled draft remains valid, but any supplied scope must already
		be readable by the identity that will run the audit. The launch guard keeps
		this invariant true for legacy rows and direct database writes.
		"""
		from jarvis.chat.stock_variance_scope import (
			is_stock_variance,
			require_configuration,
			validate_saved_configuration,
		)

		if not is_stock_variance(self.agent):
			return
		if not frappe.utils.cint(self.get("enabled")) and not (
			self.is_new()
			or self.has_value_changed("agent")
			or self.has_value_changed("config")
			or self.has_value_changed("run_as_user")
		):
			return
		run_as_user = (self.run_as_user or "").strip()
		if not run_as_user:
			return  # _validate_run_as_user() refuses this state when enabled.
		from jarvis._session import impersonate

		with impersonate(run_as_user):
			if frappe.utils.cint(self.get("enabled")):
				require_configuration(self.config or "{}")
			else:
				validate_saved_configuration(self.config or "{}")

	def _guard_statutory_payroll_scope(self):
		"""Validate the Payroll Entry as the identity that will run the audit.

		A person who edits an installation can be different from ``run_as_user``.
		The entry, company and required dates must therefore be read as the execution
		identity. A disabled empty draft remains repairable; any supplied entry is
		checked immediately, and enabled installations require a complete scope.
		Launch repeats this guard for legacy rows and direct database writes.
		"""
		from jarvis.chat.statutory_payroll_scope import (
			is_statutory_payroll,
			require_configuration,
			validate_saved_configuration,
		)

		if not is_statutory_payroll(self.agent):
			return
		if not frappe.utils.cint(self.get("enabled")) and not (
			self.is_new()
			or self.has_value_changed("agent")
			or self.has_value_changed("config")
			or self.has_value_changed("run_as_user")
		):
			return
		run_as_user = (self.run_as_user or "").strip()
		if not run_as_user:
			return  # _validate_run_as_user() refuses this state when enabled.
		from jarvis._session import impersonate

		with impersonate(run_as_user):
			if frappe.utils.cint(self.get("enabled")):
				require_configuration(self.config or "{}")
			else:
				validate_saved_configuration(self.config or "{}")

	def _validate_run_as_escalation(self, target: str) -> None:
		"""A4: mapping an install to run as ANOTHER user needs the setter to be
		Administrator or a System Manager; every other user may map ONLY to
		themselves. The same rule is re-checked at every run
		(``agent_scheduler.run_as_mapping_refusal``), against the setter's roles at
		that time."""
		from jarvis.permissions import is_system_manager

		setter = frappe.session.user
		if target != setter and not is_system_manager(setter):
			frappe.throw(
				_("Only a System Manager may set this agent to run as another user."),
				frappe.PermissionError,
			)

	def _validate_run_as_permissions(self, target: str) -> None:
		"""A12: the EXECUTING identity must actually be able to read what the
		agent scans (a sliced aggregate is numerically wrong, not just narrower).
		Require ``target`` read on every declared ``doctypes_required``
		(fail-closed on a missing read); detect a GL-dimension User Permission and
		stamp ``scoped_visibility`` (a flag + message for now, not a hard refuse)."""
		for dt in self._required_doctypes():
			# R5-J8: an ABSENT required DocType is no longer silently skipped — a
			# missing app takes its DocTypes with it, and skipping them let a
			# capability install/run without its data. An absent required DocType
			# fails the preflight with the SAME typed reason as min_apps
			# (``app_absent_or_ineligible``), and guards has_permission from a bogus
			# doctype name.
			if not frappe.db.exists("DocType", dt):
				frappe.throw(
					_(
						"Your ERP is missing {0}, which the agent needs. Ask your workspace admin to install it, or pick another agent."
					).format(dt),
					title=_("This agent cannot run here"),
				)
			if not self._run_as_can_read(dt, target):
				frappe.throw(
					_("Run-as user {0} lacks read access to {1}, which this agent requires.").format(
						target, dt
					)
				)
		self.scoped_visibility = 1 if self._detect_scoped_visibility(target) else 0

	def _run_as_can_read(self, dt: str, target: str) -> bool:
		"""Read check that understands child tables. A child DocType (``istable``)
		carries NO DocPerm rows of its own — its readability rides the PARENT it is
		embedded in — so a bare ``has_permission`` on it is False for every
		non-Administrator user, wrongly refusing a run-as user who CAN read the parent
		the agent scans it through. For a child, verify read via a parent that embeds it
		(``has_permission(..., parent_doctype=p)`` — Frappe's own child-permission path):
		readable when the user can read ANY embedding parent, refused when none is (so an
		orphan child with no embedding parent refuses — fail-closed). Non-child unchanged."""
		if not frappe.get_meta(dt).istable:
			return bool(frappe.has_permission(dt, "read", user=target))
		# Reuse the canonical parent finder (Table + Table MultiSelect, DocField + Custom
		# Field) rather than a second copy that would drift. Drop a discovered parent that is
		# no longer a real DocType (e.g. a Custom Field whose parent was later removed):
		# has_permission would get_meta it and raise DoesNotExistError, turning a clean
		# "lacks read access" refusal into a 500.
		from jarvis.tools.get_list import _child_table_parents

		parents = (p for p in _child_table_parents(dt) if frappe.db.exists("DocType", p))
		return any(frappe.has_permission(dt, "read", user=target, parent_doctype=p) for p in parents)

	def _required_doctypes(self) -> list[str]:
		# R5-J8: return the FULL declared set (trimmed, non-empty strings) — no
		# longer silently drop DocTypes that do not exist. Absence is a gate signal
		# the preflight above acts on, not something to hide.
		raw = frappe.db.get_value(LISTING, self.agent, "doctypes_required")
		try:
			vals = frappe.parse_json(raw) if raw else []
		except Exception:
			vals = []
		if not isinstance(vals, list):
			return []
		return [d.strip() for d in vals if isinstance(d, str) and d.strip()]

	def _detect_scoped_visibility(self, target: str) -> bool:
		"""Detect a launch identity slice using its bundled agent domain."""
		from frappe.permissions import get_user_permissions

		from jarvis.chat.agent_catalog import registry_domain
		from jarvis.chat.agent_visibility import permissions_scoped_visibility

		try:
			perms = get_user_permissions(target) or {}
			return permissions_scoped_visibility(perms, registry_domain(self.agent)) is True
		except Exception:
			return False


def on_doctype_update():
	"""Create the composite unique index on (owner, agent) — #460.

	``_validate_unique_per_owner`` is check-then-act: ``frappe.db.exists`` then
	``frappe.throw``. The doctype is ``autoname: hash`` / ``naming_rule: Random``
	and declares no ``unique`` field, so nothing at the DB level serialized two
	concurrent installs of the same agent by one owner — both saw no clash under
	REPEATABLE READ and both committed under distinct names. The duplicate
	inflated ``install_count`` and made a single uninstall leave a phantom row, so
	the agent still rendered as installed.

	The constraint lives HERE and not only in the patch because
	``install_app`` runs with ``set_as_patched=True``, which marks every entry in
	patches.txt executed WITHOUT running it: on any fresh install (CI, a new
	customer bench, a rebuilt site) the patch is skipped, and a patch-only
	constraint would silently never exist. Frappe calls ``on_doctype_update()``
	whenever the DocType document is saved, fresh installs included.

	The converse gap is why ``v2_13_unique_agent_installation`` also exists:
	``bench migrate`` re-imports a DocType only when its ``.json`` changes, so a
	``.py``-only change like this one never fires the hook on an EXISTING site.
	That patch reloads the doctype (and de-dupes first, since ALTER TABLE would
	fail on live duplicates).

	``add_unique`` no-ops when the index is already present, so a site running
	both paths is harmless.
	"""
	frappe.db.add_unique(
		"Jarvis Agent Installation",
		["owner", "agent"],
		constraint_name="owner_agent",
	)
