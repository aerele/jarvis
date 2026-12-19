"""Tests for the write-safety confirmation gate (issue #186).

The gate parks every mutating tool call in ``_GATED_WRITES`` instead of
running it: ``_run_tool`` returns ``status: pending_confirmation`` and mints a
single-use token in ``pending_confirm``. Only ``confirm_tool`` - a human
cookie-session endpoint - can then execute the stored call, owner-bound and
single-use. Non-gated writes still execute immediately.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis import api
from jarvis.chat import pending_confirm
from jarvis.chat.actions_api import confirm_tool
from jarvis.tests._pending_action_helpers import draft_doctype
from jarvis.tests._transport_helpers import provision_legacy_site


def _spy_mint():
	"""Return (patcher-context, captured-dict). The captured dict's ``token``
	key holds the token that the gate minted, since the model-facing return
	deliberately never carries it."""
	captured = {}
	real = pending_confirm.mint

	def spy(**kwargs):
		token = real(**kwargs)
		captured["token"] = token
		captured["kwargs"] = kwargs
		return token

	return patch("jarvis.chat.pending_confirm.mint", side_effect=spy), captured


class TestUnifiedBrakeCovered(FrappeTestCase):
	"""Task 3.1: one unified brake set + one unified covered set across BOTH armed
	modes (macro skip-confirmation and skill "Approve & run"). Before this, the two
	COVERED sets diverged on create_custom_skill (a real drift bug); now they are
	the SAME set - derived as ``_GATED_WRITES - _BRAKE`` - so they can never drift
	again. create_custom_skill lives in the brake, so it is excluded from BOTH
	covered sets (a deliberate behaviour change from the old macro set, which used
	to cover it)."""

	def test_brake_is_the_eight_always_ask_tools(self):
		# schedule_run: scheduling work to run later, unattended, is the user's call
		# every time, never an armed macro's or an approved skill's.
		self.assertEqual(
			api._BRAKE,
			frozenset(
				{
					"delete_doc",
					"cancel_doc",
					"amend_doc",
					"create_custom_skill",
					"call_connector",
					"schedule_run",
					# The root agent's builder saves: an agent or a routine runs unattended later.
					"save_agent",
					"save_routine",
					# Amendments 24: an agent widening its own settings asks its owner.
					"my_settings",
					# RC16: opening an agent's computer is always the person's own confirm.
					"computer_open",
				}
			),
		)

	def test_covered_is_gated_minus_brake_unified_across_modes(self):
		self.assertEqual(api._ARMED_SKIP_COVERED, api._SKILL_AUTORUN_COVERED)
		self.assertEqual(api._ARMED_SKIP_COVERED, api._GATED_WRITES - api._BRAKE)
		self.assertEqual(api._COVERED, api._GATED_WRITES - api._BRAKE)

	def test_create_custom_skill_in_neither_covered_set(self):
		self.assertNotIn("create_custom_skill", api._ARMED_SKIP_COVERED)
		self.assertNotIn("create_custom_skill", api._SKILL_AUTORUN_COVERED)

	def test_partition_holds_for_both_modes(self):
		for never in (api._ARMED_SKIP_NEVER, api._SKILL_AUTORUN_NEVER):
			self.assertEqual(api._ARMED_SKIP_COVERED | never, api._GATED_WRITES)
			self.assertEqual(api._ARMED_SKIP_COVERED & never, frozenset())
		self.assertEqual(api._ARMED_SKIP_NEVER, api._BRAKE)
		self.assertEqual(api._SKILL_AUTORUN_NEVER, api._BRAKE)


class TestLightWritesGated(FrappeTestCase):
	"""Task 3.2 (design A1): the light collaboration writes now gate in ordinary
	chat - every real change asks. Their bulk forms already parked; now the SINGLE
	forms park too. The genuinely personal / non-ERP-mutating tools stay ungated:
	follow/unfollow (a personal notification toggle), the export/download family
	(they hand the user a file, change no ERP data), save_dashboard (the builder
	canvas can't render behind a card), and the detached agent write-backs (no
	human present to click). Park happens before any dispatch, so minimal args are
	enough - nothing executes."""

	# (tool, minimal args) - each is a real _GATED_WRITES member post-3.2; the
	# park short-circuits before validation so the target need not exist.
	_LIGHT_WRITES = (
		("add_comment", {"doctype": "ToDo", "name": "x", "content": "c"}),
		("update_comment", {"name": "x", "content": "c"}),
		("add_tag", {"doctype": "ToDo", "name": "x", "tag": "t"}),
		("remove_tag", {"doctype": "ToDo", "name": "x", "tag": "t"}),
		("attach_to_doc", {"file_url": "/f.pdf", "target_doctype": "ToDo", "target_name": "x"}),
		("unshare_doc", {"doctype": "ToDo", "name": "x", "user": "u@example.com"}),
		("unassign_from", {"doctype": "ToDo", "name": "x", "user": "u@example.com"}),
	)

	def test_each_light_write_is_gated(self):
		for tool, _args in self._LIGHT_WRITES:
			with self.subTest(tool=tool):
				self.assertIn(tool, api._GATED_WRITES)

	def test_each_light_write_parks_a_card(self):
		for tool, args in self._LIGHT_WRITES:
			with self.subTest(tool=tool):
				patcher, captured = _spy_mint()
				with patch("jarvis.api.dispatch") as disp, patcher:
					r = api._run_tool(tool, args)
					# Parks BEFORE any dispatch: the write never fired.
					self.assertFalse(disp.called, f"{tool} must not execute at park")
				self.assertTrue(r["ok"], msg=f"{tool}: {r}")
				self.assertEqual(r["data"]["status"], "pending_confirmation", msg=tool)
				self.assertIsNotNone(captured.get("token"), msg=tool)

	def test_light_writes_are_covered_in_armed_modes(self):
		# A brake they are NOT (design A4): the light writes are reversible, so an
		# armed macro / approved skill runs them uncarded like other covered writes.
		for tool, _args in self._LIGHT_WRITES:
			with self.subTest(tool=tool):
				self.assertIn(tool, api._COVERED)
				self.assertNotIn(tool, api._BRAKE)

	def test_personal_and_export_tools_stay_ungated(self):
		for tool in (
			"follow_document",
			"unfollow_document",
			"download_pdf",
			"export_excel",
			"export_query",
			"report_pdf",
			"export_document",
			"save_dashboard",
			"record_agent_run",
			"record_app_wiki",
			"finish_app_learning_run",
			"save_agent_dashboard",
		):
			with self.subTest(tool=tool):
				self.assertNotIn(tool, api._GATED_WRITES)


class TestGateParks(FrappeTestCase):
	def test_gated_create_with_no_token_parks(self):
		desc = "jarvis-test-gate-park-001"
		patcher, captured = _spy_mint()
		with patcher:
			r = api._run_tool(
				"create_doc",
				{
					"doctype": "ToDo",
					"values": {"description": desc},
				},
			)
		# Non-executing pending status, model-facing.
		self.assertTrue(r["ok"])
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		self.assertEqual(r["data"]["tool"], "create_doc")
		# Nothing was written.
		self.assertFalse(frappe.db.exists("ToDo", {"description": desc}))
		# A token was minted and is retrievable from the store...
		token = captured["token"]
		self.assertIsNotNone(pending_confirm.peek(token))
		# ...but it is NEVER in the model-facing return dict.
		self.assertNotIn(token, frappe.as_json(r))

	def test_gated_create_pending_preview_is_sandboxed_shape(self):
		desc = "jarvis-test-gate-preview-002"
		patcher, _ = _spy_mint()
		with patcher:
			r = api._run_tool(
				"create_doc",
				{
					"doctype": "ToDo",
					"values": {"description": desc},
				},
			)
		preview = r["data"]["preview"]
		# Previewable tool -> the sandboxed _run_preview shape.
		self.assertTrue(preview["preview"])
		self.assertIn("would", preview)
		self.assertFalse(frappe.db.exists("ToDo", {"description": desc}))

	def test_send_email_parks_described_not_sent(self):
		patcher, captured = _spy_mint()
		# The site has email (#834 refuses the card on one that does not).
		with patch(_FIND_OUTGOING, return_value=object()), patch("jarvis.api.dispatch") as disp, patcher:
			r = api._run_tool(
				"send_email",
				{
					"recipients": "nobody@example.com",
					"subject": "hi",
					"content": "body",
					"doctype": "User",
					"name": "Administrator",
				},
			)
			# The gate parks BEFORE any dispatch: send_email never fired.
			self.assertFalse(disp.called)
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		preview = r["data"]["preview"]
		# send_email is not a dry run - a described intent, not a sandboxed one.
		self.assertFalse(preview["preview"])
		self.assertTrue(preview["described"])
		self.assertIn("summary", preview)
		self.assertIsNotNone(captured.get("token"))


class TestGateParkFailure(FrappeTestCase):
	"""When mint cannot stage the confirmation (a transient redis failure rolled
	the record back), it returns None. The gate must NOT publish a card against a
	token whose record does not exist - that card is un-confirmable and wedges the
	turn on an 'expired' toast. Instead it returns a RETRYABLE tool error so the
	model can simply call again."""

	def test_park_failure_returns_error_and_publishes_no_card(self):
		desc = "jarvis-test-gate-park-fail-001"
		with patch("jarvis.chat.pending_confirm.mint", return_value=None):
			with patch("jarvis.chat.events.publish_to_user") as pub:
				r = api._run_tool(
					"create_doc",
					{"doctype": "ToDo", "values": {"description": desc}},
				)
		# A legible error, NOT a pending_confirmation the model waits on.
		self.assertFalse(r["ok"])
		self.assertNotEqual(r.get("data", {}).get("status"), "pending_confirmation")
		# No action:pending card was published (nothing for the user to confirm).
		self.assertFalse(pub.called, "a failed park must not publish a dead card")
		# And nothing was written.
		self.assertFalse(frappe.db.exists("ToDo", {"description": desc}))


class TestShareAssignGatedWrites(FrappeTestCase):
	"""F17/F20 (share_doc) + F23 (assign_to): their own docstrings/descriptors
	say "ALWAYS confirm" (share_doc: re-share/everyone=true is a permission
	escalation; assign_to: a person gets a notification email) but neither
	tool was in _GATED_WRITES, so a model-path call fired immediately with no
	human confirmation - the exact prompt-injection escalation risk their own
	authors documented as requiring a gate. Both now park like send_email:
	described-intent preview, never sandbox-executed."""

	def test_share_doc_and_assign_to_are_gated_not_auto_applyable(self):
		self.assertIn("share_doc", api._GATED_WRITES)
		self.assertIn("assign_to", api._GATED_WRITES)
		self.assertNotIn("share_doc", api._AUTO_APPLYABLE)
		self.assertNotIn("assign_to", api._AUTO_APPLYABLE)

	def test_share_doc_parks_described_and_does_not_execute(self):
		todo = frappe.get_doc(
			{
				"doctype": "ToDo",
				"description": "jarvis-test-share-gate-target",
			}
		).insert(ignore_permissions=True)
		patcher, captured = _spy_mint()
		with patch("jarvis.api.dispatch") as disp, patcher:
			r = api._run_tool(
				"share_doc",
				{
					"doctype": "ToDo",
					"name": todo.name,
					"user": "jarvis-share-gate-target@example.com",
					"share": True,
				},
			)
			# The gate parks BEFORE any dispatch: share_doc never fired.
			self.assertFalse(disp.called)
		self.assertTrue(r["ok"])
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		self.assertEqual(r["data"]["tool"], "share_doc")
		preview = r["data"]["preview"]
		# Not previewable (no side-effect-free sandbox dry-run for a share
		# grant) - described intent, like send_email.
		self.assertFalse(preview["preview"])
		self.assertTrue(preview["described"])
		self.assertIn("summary", preview)
		self.assertIsNotNone(captured.get("token"))
		self.assertFalse(
			frappe.db.exists(
				"DocShare",
				{
					"share_doctype": "ToDo",
					"share_name": todo.name,
					"user": "jarvis-share-gate-target@example.com",
				},
			)
		)

	def test_assign_to_parks_described_and_does_not_execute(self):
		todo = frappe.get_doc(
			{
				"doctype": "ToDo",
				"description": "jarvis-test-assign-gate-target",
			}
		).insert(ignore_permissions=True)
		patcher, captured = _spy_mint()
		with patch("jarvis.api.dispatch") as disp, patcher:
			r = api._run_tool(
				"assign_to",
				{
					"doctype": "ToDo",
					"name": todo.name,
					"user": "Administrator",
				},
			)
			# The gate parks BEFORE any dispatch: assign_to never fired, so no
			# ToDo/notification is created for the confirmation-less call.
			self.assertFalse(disp.called)
		self.assertTrue(r["ok"])
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		self.assertEqual(r["data"]["tool"], "assign_to")
		preview = r["data"]["preview"]
		self.assertFalse(preview["preview"])
		self.assertTrue(preview["described"])
		self.assertIn("summary", preview)
		self.assertIsNotNone(captured.get("token"))


class TestDryRunOnParkInvariant(FrappeTestCase):
	"""api.py's comment above _DRY_RUN_ON_PARK documents an invariant: every
	tool dry-run at park time must also be _PREVIEWABLE, or the LIVE park
	path (a real sandboxed dry-run) and the RESYNC path (_pending_preview,
	which routes purely on _PREVIEWABLE membership) diverge - a reload/
	reconnect would silently degrade a real dry-run card to a blind
	described-intent one (see test_batch_create_resync_preview_is_dry_run_
	not_described below for the concrete failure mode this guards against).
	This asserts the invariant holds as a standing regression guard, since
	nothing else in the module enforces it structurally."""

	def test_dry_run_on_park_is_subset_of_previewable(self):
		self.assertTrue(api._DRY_RUN_ON_PARK.issubset(api._PREVIEWABLE))


_FIND_OUTGOING = "frappe.email.doctype.email_account.email_account.EmailAccount.find_outgoing"


class TestSendEmailNeedsAnOutgoingAccount(FrappeTestCase):
	"""#834: with no outgoing Email Account the send can only fail, so the gate says so
	before the card instead of after the user confirms it."""

	_SINGLE = {
		"recipients": "nobody@example.com",
		"subject": "hi",
		"content": "body",
		"doctype": "User",
		"name": "Administrator",
	}

	def _park(self, args, find_outgoing):
		patcher, captured = _spy_mint()
		with (
			patch(_FIND_OUTGOING, side_effect=find_outgoing) as find,
			patch("jarvis.chat.events.publish_to_user") as pub,
			patch("jarvis.api.dispatch") as disp,
			patcher,
		):
			r = api._run_tool("send_email", args)
		return r, captured, pub, disp, find

	def test_no_account_refuses_before_the_card(self):
		r, captured, pub, disp, _ = self._park(self._SINGLE, lambda **kw: None)
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "OutgoingEmailError")
		self.assertIn("Email is not set up", r["error"]["message"])
		self.assertIn("Nothing was sent", r["error"]["message"])
		# The same "ask your administrator" hint the confirmed send carries.
		self.assertIn("outgoing Email Account", r["error"]["hint"])
		self.assertIsNone(captured.get("token"))
		self.assertFalse(pub.called, "no card for an email that cannot be sent")
		self.assertFalse(disp.called)

	def test_batch_is_refused_when_any_doctype_has_no_account(self):
		args = {
			"messages": [
				{**self._SINGLE, "doctype": "ToDo", "name": "a"},
				{**self._SINGLE, "doctype": "Note", "name": "b"},
			]
		}
		r, captured, _, _, find = self._park(
			args, lambda **kw: None if kw.get("match_by_doctype") == "Note" else object()
		)
		self.assertEqual(r["error"]["code"], "OutgoingEmailError")
		self.assertIsNone(captured.get("token"))
		self.assertEqual({c.kwargs["match_by_doctype"] for c in find.call_args_list}, {"ToDo", "Note"})

	def test_with_an_account_it_still_parks(self):
		r, captured, _, disp, find = self._park(self._SINGLE, lambda **kw: object())
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		self.assertIsNotNone(captured.get("token"))
		self.assertFalse(disp.called)
		# Asked exactly as Frappe's send asks: the sender's address and the doctype.
		kw = find.call_args.kwargs
		self.assertEqual(kw["match_by_doctype"], "User")
		self.assertIn(frappe.session.user, kw["match_by_email"])

	def test_a_merge_is_checked_on_its_expanded_messages(self):
		from jarvis.tools.send_email import call_doctypes

		self.assertEqual(call_doctypes({"doctype": "ToDo"}), ["ToDo"])
		self.assertEqual(
			call_doctypes({"messages": [{"doctype": "Customer"}, {"doctype": "Supplier"}]}),
			["Customer", "Supplier"],
		)
		# A call with no doctype is still checked (Frappe falls back to the default account).
		self.assertEqual(call_doctypes({}), [None])


class TestSendEmailNeedsItsRecord(FrappeTestCase):
	"""jarvis-tracker#6: the confirmed send requires the record the email is about, so a
	call without one (or with one that does not exist) is refused before the card instead
	of parking a card that can only fail on Confirm."""

	_BODY = {"recipients": "nobody@example.com", "subject": "hi", "content": "body"}

	def _park(self, args):
		patcher, captured = _spy_mint()
		with (
			patch(_FIND_OUTGOING, return_value=object()),
			patch("jarvis.chat.events.publish_to_user") as pub,
			patch("jarvis.api.dispatch") as disp,
			patcher,
		):
			r = api._run_tool("send_email", args)
		return r, captured, pub, disp

	def _assert_refused(self, args, text):
		r, captured, pub, disp = self._park(args)
		self.assertFalse(r["ok"], r)
		self.assertEqual(r["error"]["code"], "InvalidArgumentError")
		self.assertIn(text, r["error"]["message"])
		self.assertIsNone(captured.get("token"))
		self.assertFalse(pub.called, "no card for an email that cannot be sent")
		self.assertFalse(disp.called)

	def test_an_unlinked_send_is_refused_before_the_card(self):
		for missing in ({}, {"doctype": "User"}, {"name": "Administrator"}):
			with self.subTest(missing=missing):
				self._assert_refused({**self._BODY, **missing}, "must be about a record")

	def test_an_unknown_record_or_doctype_is_refused(self):
		self._assert_refused({**self._BODY, "doctype": "User", "name": "zz-no-such-user"}, "unknown User")
		self._assert_refused({**self._BODY, "doctype": "zz No Such DocType", "name": "x"}, "unknown DocType")

	def test_a_batch_with_one_unlinked_message_is_refused(self):
		linked = {**self._BODY, "doctype": "User", "name": "Administrator"}
		self._assert_refused({"messages": [linked, dict(self._BODY)]}, "must be about a record")

	def test_a_linked_send_and_batch_still_park(self):
		linked = {**self._BODY, "doctype": "User", "name": "Administrator"}
		for args in (linked, {"messages": [linked, dict(linked)]}):
			with self.subTest(batch="messages" in args):
				r, captured, _, disp = self._park(args)
				self.assertEqual(r["data"]["status"], "pending_confirmation", r)
				self.assertIsNotNone(captured.get("token"))
				self.assertFalse(disp.called)


class TestGatePreValidatesBeforePark(FrappeTestCase):
	"""A dry-runnable gated write is validated in the sandbox BEFORE the
	confirmation card is minted. A deterministic failure (e.g. a missing
	mandatory field) is returned to the model immediately instead of parking a
	card that would die on click - the confirmed write is the SAME call as the
	same user, so a preview failure is a faithful predictor."""

	def test_gated_create_missing_mandatory_returns_error_not_park(self):
		# ToDo.description is mandatory. Pass a non-empty values dict that omits
		# it (an empty dict is refused earlier by _validate_create_args).
		patcher, captured = _spy_mint()
		with patch("jarvis.chat.events.publish_to_user") as pub, patcher:
			r = api._run_tool(
				"create_doc",
				{
					"doctype": "ToDo",
					"values": {"priority": "Medium"},
				},
			)
			# No confirmation card was published either.
			self.assertFalse(pub.called)
		# Model-facing validation error, NOT the park shape.
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "InvalidArgumentError")
		self.assertIn("description", r["error"]["message"].lower())
		# Did NOT park: no token minted (and the error envelope + no publish
		# above prove nothing was parked or executed).
		self.assertIsNone(captured.get("token"))

	def test_valid_gated_create_still_parks(self):
		# Regression guard: a preview that VALIDATES cleanly still parks a card
		# with the sandboxed dry-run shape and mints a token.
		desc = "jarvis-test-gate-prevalidate-valid-011"
		patcher, captured = _spy_mint()
		with patcher:
			r = api._run_tool(
				"create_doc",
				{
					"doctype": "ToDo",
					"values": {"description": desc},
				},
			)
		self.assertTrue(r["ok"])
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		self.assertTrue(r["data"]["preview"]["preview"])
		self.assertIn("would", r["data"]["preview"])
		self.assertIsNotNone(captured.get("token"))
		self.assertFalse(frappe.db.exists("ToDo", {"description": desc}))


class TestNonGatedWriteRunsImmediately(FrappeTestCase):
	def test_ungated_write_executes_inline(self):
		# add_comment is gated as of design A1; patched ungated here to prove the
		# INLINE path (an ungated write executes immediately, no park, and actually
		# writes) still works. The genuinely-ungated set is asserted by membership in
		# TestLightWritesGated.test_personal_and_export_tools_stay_ungated.
		todo = frappe.get_doc(
			{
				"doctype": "ToDo",
				"description": "jarvis-test-nongated-target",
			}
		).insert(ignore_permissions=True)
		with patch.object(api, "_GATED_WRITES", api._GATED_WRITES - {"add_comment"}):
			r = api._run_tool(
				"add_comment",
				{
					"doctype": "ToDo",
					"name": todo.name,
					"content": "inline note",
				},
			)
		self.assertTrue(r["ok"])
		# Ran, did not park.
		self.assertNotEqual((r.get("data") or {}).get("status"), "pending_confirmation")
		self.assertTrue(
			frappe.db.exists("Comment", {"reference_doctype": "ToDo", "reference_name": todo.name})
		)


class TestConfirmTool(FrappeTestCase):
	def _park(self, tool, args):
		patcher, captured = _spy_mint()
		with patcher:
			r = api._run_tool(tool, args)
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		return captured["token"]

	def test_confirm_executes_and_is_single_use(self):
		desc = "jarvis-test-confirm-create-003"
		token = self._park(
			"create_doc",
			{
				"doctype": "ToDo",
				"values": {"description": desc},
			},
		)
		self.assertFalse(frappe.db.exists("ToDo", {"description": desc}))

		res = confirm_tool(token)
		self.assertTrue(res["ok"])
		self.assertTrue(frappe.db.exists("ToDo", {"description": desc}))

		# Single use: the same token cannot execute again.
		again = confirm_tool(token)
		self.assertFalse(again["ok"])
		self.assertEqual(again["error"]["type"], "InvalidConfirmation")

	def test_confirm_by_wrong_owner_rejected_and_does_not_burn_token(self):
		desc = "jarvis-test-confirm-owner-004"
		# Parked as Administrator (the test session user).
		token = self._park(
			"create_doc",
			{
				"doctype": "ToDo",
				"values": {"description": desc},
			},
		)

		other = "jarvis-confirm-other@example.com"
		if not frappe.db.exists("User", other):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": other,
					"first_name": "Other",
					"send_welcome_email": 0,
					"user_type": "System User",
				}
			).insert(ignore_permissions=True)
		# confirm_tool is @require_jarvis_user-gated; a realistic non-owner caller
		# holds the role, so the owner-mismatch (not the role gate) is what rejects.
		if "Jarvis User" not in set(frappe.get_roles(other)):
			frappe.get_doc("User", other).add_roles("Jarvis User")

		original = frappe.session.user
		frappe.set_user(other)
		try:
			res = confirm_tool(token)
		finally:
			frappe.set_user(original)
		self.assertFalse(res["ok"])
		self.assertEqual(res["error"]["type"], "InvalidConfirmation")
		# Token was NOT burned by the wrong-owner attempt.
		self.assertFalse(frappe.db.exists("ToDo", {"description": desc}))

		# The real owner can still confirm.
		ok = confirm_tool(token)
		self.assertTrue(ok["ok"])
		self.assertTrue(frappe.db.exists("ToDo", {"description": desc}))

	def test_confirm_rejects_guest(self):
		token = self._park(
			"create_doc",
			{
				"doctype": "ToDo",
				"values": {"description": "jarvis-test-guest-005"},
			},
		)
		original = frappe.session.user
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				confirm_tool(token)
		finally:
			frappe.set_user(original)

	def test_confirm_unknown_token_is_invalid(self):
		res = confirm_tool("no-such-token-zzz")
		self.assertFalse(res["ok"])
		self.assertEqual(res["error"]["type"], "InvalidConfirmation")

	def test_confirm_storage_failure_is_not_reported_as_expiry_and_executes_nothing(self):
		desc = "jarvis-test-confirm-storage-unavailable"
		token = self._park(
			"create_doc",
			{"doctype": "ToDo", "values": {"description": desc}},
		)
		failure = pending_confirm.PendingConfirmStorageError("read unavailable")
		with patch.object(pending_confirm, "peek", side_effect=failure):
			with patch("jarvis.api.dispatch_confirmed") as dispatch:
				with patch.object(frappe, "logger"):
					res = confirm_tool(token)
		self.assertFalse(res["ok"])
		self.assertEqual(res["error"]["type"], "ConfirmationUnavailableError")
		self.assertIn("Nothing was changed", res["error"]["message"])
		dispatch.assert_not_called()
		self.assertFalse(frappe.db.exists("ToDo", {"description": desc}))
		self.assertIsNotNone(pending_confirm.peek(token))

	def test_confirm_unknown_consume_outcome_has_distinct_error_and_executes_nothing(self):
		desc = "jarvis-test-confirm-outcome-unknown"
		token = self._park(
			"create_doc",
			{"doctype": "ToDo", "values": {"description": desc}},
		)
		failure = pending_confirm.PendingConfirmOutcomeUnknown("recovery unavailable")
		with patch.object(pending_confirm, "consume", side_effect=failure):
			with patch("jarvis.api.dispatch_confirmed") as dispatch:
				with patch.object(frappe, "logger"):
					res = confirm_tool(token)
		self.assertFalse(res["ok"])
		self.assertEqual(res["error"]["type"], "ConfirmationOutcomeUnknownError")
		self.assertIn("Nothing was changed by this request", res["error"]["message"])
		dispatch.assert_not_called()
		self.assertFalse(frappe.db.exists("ToDo", {"description": desc}))

	def test_dismiss_storage_failure_keeps_token_and_reports_unavailable(self):
		from jarvis.chat.actions_api import dismiss_tool

		token = self._park(
			"create_doc",
			{"doctype": "ToDo", "values": {"description": "dismiss-storage"}},
		)
		failure = pending_confirm.PendingConfirmStorageError("read unavailable")
		with patch.object(pending_confirm, "peek", side_effect=failure):
			with patch.object(frappe, "logger"):
				res = dismiss_tool(token)
		self.assertFalse(res["ok"])
		self.assertEqual(res["error"]["type"], "ConfirmationUnavailableError")
		self.assertIsNotNone(pending_confirm.peek(token))


class TestGatedToolRefusesModelPreview(FrappeTestCase):
	"""Fix #14: a gated write called with ``preview=True`` must NOT take the
	model-facing preview branch (a dry-run that still fires inline non-DB hook
	side effects) AND must NOT silently park. It returns an informative
	InvalidArgumentError so a transition-window model that used preview to
	dry-run gets a legible signal instead of a premature pending card. It does
	not park (no token minted) and does not execute."""

	def test_gated_create_with_preview_true_returns_error_not_park(self):
		desc = "jarvis-test-gate-preview-bypass-010"
		patcher, captured = _spy_mint()
		with patcher:
			r = api._run_tool(
				"create_doc",
				{
					"doctype": "ToDo",
					"values": {"description": desc},
					"preview": True,
				},
			)
		# Informative error, NOT the park shape and NOT the dry-run shape.
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "InvalidArgumentError")
		self.assertIn("preview is not needed", r["error"]["message"])
		# Did NOT park: no token minted, nothing written.
		self.assertIsNone(captured.get("token"))
		self.assertFalse(frappe.db.exists("ToDo", {"description": desc}))

	def test_gated_run_method_with_preview_true_returns_error_and_does_not_execute(self):
		# run_method is gated + previewable. With preview=True it must return the
		# informative error without parking or dispatching. dispatch is patched,
		# so any execution would be visible.
		patcher, captured = _spy_mint()
		with patch("jarvis.api.dispatch") as disp, patcher:
			r = api._run_tool(
				"run_method",
				{
					"method": "frappe.ping",
					"preview": True,
				},
			)
			self.assertFalse(disp.called)
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "InvalidArgumentError")
		self.assertIsNone(captured.get("token"))


class TestRunMethodParkDoesNotSandboxExecute(FrappeTestCase):
	"""Fix 2: parking a run_method must NOT sandbox-execute the target method
	to build its preview (it is not _PREVIEWABLE) - the sandbox only rolls
	back DB writes, so a method's inline non-DB side effects (HTTP/email) would
	fire unconfirmed and its result would leak to the model. run_method parks
	with a described-intent preview (never executed at park time); the real
	call runs exactly once, only on confirm."""

	def test_run_method_parks_described_and_not_executed_at_park(self):
		patcher, captured = _spy_mint()
		with patch("jarvis.api.dispatch") as disp, patcher:
			r = api._run_tool("run_method", {"method": "frappe.ping"})
			# No sandbox execution at park time: dispatch is never touched.
			self.assertFalse(disp.called)
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		preview = r["data"]["preview"]
		# Described intent, explicitly NOT a dry run (no sandboxed "would").
		self.assertFalse(preview["preview"])
		self.assertTrue(preview["described"])
		self.assertIn("summary", preview)
		self.assertNotIn("would", preview)
		self.assertIsNotNone(captured.get("token"))

	def test_confirm_executes_run_method_exactly_once(self):
		patcher, captured = _spy_mint()
		with patcher:
			r = api._run_tool("run_method", {"method": "frappe.ping"})
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		token = captured["token"]
		# The method runs for the first and only time on confirm.
		with patch("jarvis.api.dispatch", return_value={"message": "pong"}) as disp:
			res = confirm_tool(token)
		self.assertTrue(res["ok"])
		self.assertEqual(disp.call_count, 1)
		self.assertEqual(disp.call_args.args[0], "run_method")


class TestConfirmExecUserBinding(FrappeTestCase):
	"""#1/#5/#6: the gate binds the token to the CONVERSATION OWNER (the human
	whose browser is subscribed), and the confirmed write EXECUTES as the stored
	``exec_user`` (the scoped model-execution identity) so a confirm never
	exceeds the model path's scope. When the two are the same user the
	impersonation no-ops."""

	_EXEC_USER = "jarvis-exec-identity@example.com"

	def _ensure_user(self, email):
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": "ExecIdentity",
					"send_welcome_email": 0,
				}
			).insert(ignore_permissions=True)
		return email

	def test_confirm_by_owner_executes_as_exec_user(self):
		# The gate binds owner=operator (the browser session, Administrator here)
		# and exec_user=tool_user. The operator confirms from their own session;
		# the write dispatches under the tool user, not the browser session (#6).
		tool_user = self._ensure_user(self._EXEC_USER)
		operator = frappe.session.user  # browser session == conversation owner
		token = pending_confirm.mint(
			conversation="",
			owner=operator,
			exec_user=tool_user,
			tool="create_doc",
			args={"doctype": "ToDo", "values": {"description": "sh-020"}},
			run_id="",
		)

		acting = {}

		def _spy_dispatch(tool, args):
			acting["user"] = frappe.session.user
			return {"name": "TODO-FAKE"}

		# Snapshot the browser cookie session's sid + data BEFORE confirm. A bare
		# frappe.set_user(exec_user) would gut both and end-of-request
		# Session.update would poison this sid's Redis cache -> the operator gets
		# logged out. impersonate must leave sid + data untouched.
		before_sid = frappe.session.sid
		before_data = frappe.session.data
		frappe.session.data.csrf_token = "SENTINEL-SH-020"

		with patch("jarvis.api.dispatch", side_effect=_spy_dispatch):
			res = confirm_tool(token)
		self.assertTrue(res["ok"])
		# #6: executed under the scoped tool user, not the browser-session owner.
		self.assertEqual(acting["user"], tool_user)
		# The confirming session user is restored after dispatch.
		self.assertEqual(frappe.session.user, operator)
		# The browser cookie session survives: sid + data (incl. the sentinel)
		# are the ORIGINAL objects, so end-of-request Session.update re-persists
		# the operator's real session instead of logging them out.
		self.assertEqual(frappe.session.sid, before_sid)
		self.assertIs(frappe.session.data, before_data)
		self.assertEqual(frappe.session.data.csrf_token, "SENTINEL-SH-020")
		# Single use.
		again = confirm_tool(token)
		self.assertFalse(again["ok"])

	def test_confirm_still_rejects_guest(self):
		tool_user = self._ensure_user(self._EXEC_USER)
		operator = frappe.session.user
		token = pending_confirm.mint(
			conversation="",
			owner=operator,
			exec_user=tool_user,
			tool="create_doc",
			args={"doctype": "ToDo", "values": {"description": "x-021"}},
			run_id="",
		)
		original = frappe.session.user
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				confirm_tool(token)
		finally:
			frappe.set_user(original)
		# Guest was rejected before consume, so the token is NOT burned.
		self.assertIsNotNone(pending_confirm.peek(token))

	def test_managed_confirm_owner_is_session_user_unchanged(self):
		# Managed mode: owner must equal the confirming session user.
		desc_ok = "jarvis-test-managed-owner-ok-022"
		desc_bad = "jarvis-test-managed-owner-bad-022"
		session_user = frappe.session.user  # Administrator in tests
		# Token minted under the session user -> confirms + executes.
		ok_token = pending_confirm.mint(
			conversation="",
			owner=session_user,
			tool="create_doc",
			args={"doctype": "ToDo", "values": {"description": desc_ok}},
			run_id="",
		)
		# Managed mode: owner == exec == session user, so confirm_tool's
		# impersonate no-ops - but the cookie session must STILL survive
		# intact (a bare unconditional frappe.set_user would gut it even for
		# the same user and log the operator out).
		before_sid = frappe.session.sid
		before_data = frappe.session.data
		frappe.session.data.csrf_token = "SENTINEL-MANAGED-022"
		res = confirm_tool(ok_token)
		self.assertTrue(res["ok"])
		self.assertTrue(frappe.db.exists("ToDo", {"description": desc_ok}))
		self.assertEqual(frappe.session.sid, before_sid)
		self.assertIs(frappe.session.data, before_data)
		self.assertEqual(frappe.session.data.csrf_token, "SENTINEL-MANAGED-022")

		# Token minted under a DIFFERENT owner -> rejected, not executed.
		bad_token = pending_confirm.mint(
			conversation="",
			owner="someone-else@example.com",
			tool="create_doc",
			args={"doctype": "ToDo", "values": {"description": desc_bad}},
			run_id="",
		)
		res = confirm_tool(bad_token)
		self.assertFalse(res["ok"])
		self.assertEqual(res["error"]["type"], "InvalidConfirmation")
		self.assertFalse(frappe.db.exists("ToDo", {"description": desc_bad}))


CONV = "Jarvis Conversation"


def _make_conv(owner: str) -> str:
	"""Create a Jarvis Conversation owned by ``owner`` and return its name."""
	orig = frappe.session.user
	frappe.set_user(owner)
	try:
		doc = frappe.get_doc({"doctype": CONV, "title": "confirm-gate test"})
		doc.insert(ignore_permissions=True)
		frappe.db.commit()
		return doc.name
	finally:
		frappe.set_user(orig)


class TestConfirmedWriteReceipt(FrappeTestCase):
	"""#7: a confirmed write must leave a transcript receipt (a role=tool Jarvis
	Chat Message) in the conversation, the same way the inline model-write path
	does, so a confirmed delete/submit/email shows on reload."""

	def tearDown(self):
		for name in frappe.get_all(CONV, filters={"title": "confirm-gate test"}, pluck="name"):
			frappe.delete_doc(CONV, name, force=True, ignore_permissions=True)
		frappe.db.commit()

	def test_confirmed_create_persists_tool_receipt(self):
		from jarvis.chat.api import get_conversation

		owner = frappe.session.user  # Administrator
		conv = _make_conv(owner)
		desc = "jarvis-test-confirm-receipt-040"
		token = pending_confirm.mint(
			conversation=conv,
			owner=owner,
			exec_user=owner,
			tool="create_doc",
			args={"doctype": "ToDo", "values": {"description": desc}},
			run_id="",
		)

		res = confirm_tool(token)
		self.assertTrue(res["ok"])
		self.assertTrue(frappe.db.exists("ToDo", {"description": desc}))

		# The receipt is visible via get_conversation as a role=tool message.
		msgs = get_conversation(conv)["messages"]
		tool_msgs = [m for m in msgs if m["role"] == "tool" and m["tool_name"] == "create_doc"]
		self.assertEqual(len(tool_msgs), 1)
		self.assertEqual(tool_msgs[0]["tool_status"], "completed")


class TestRealConversationGuard(FrappeTestCase):
	"""#11: confirm_tool accepts the conversation the click came from and passes
	it into consume as a REAL check. A mismatched conversation is rejected; the
	matching one succeeds; when omitted, owner + single-use still guard."""

	def tearDown(self):
		# These tests execute create_doc(ToDo) writes on the matching-confirm path but never
		# cleaned up the rows — so on a re-run/dirty site the "nothing executed" assertion saw a
		# stale ToDo and failed (non-idempotent). Clean the fixture ToDos so re-runs are stable.
		for name in frappe.get_all(
			"ToDo", filters={"description": ["like", "jarvis-test-confirm-convguard-%"]}, pluck="name"
		):
			frappe.delete_doc("ToDo", name, force=True, ignore_permissions=True)
		frappe.db.commit()

	def test_mismatched_conversation_rejected_and_token_not_burned(self):
		owner = frappe.session.user
		desc = "jarvis-test-confirm-convguard-050"
		token = pending_confirm.mint(
			conversation="conv-real",
			owner=owner,
			exec_user=owner,
			tool="create_doc",
			args={"doctype": "ToDo", "values": {"description": desc}},
			run_id="",
		)
		# Wrong conversation -> rejected, nothing executes, token still lives.
		res = confirm_tool(token, conversation="conv-other")
		self.assertFalse(res["ok"])
		self.assertEqual(res["error"]["type"], "InvalidConfirmation")
		self.assertFalse(frappe.db.exists("ToDo", {"description": desc}))
		self.assertIsNotNone(pending_confirm.peek(token))
		# Matching conversation -> succeeds.
		res = confirm_tool(token, conversation="conv-real")
		self.assertTrue(res["ok"])
		self.assertTrue(frappe.db.exists("ToDo", {"description": desc}))

	def test_no_conversation_arg_falls_back_to_owner_single_use(self):
		owner = frappe.session.user
		desc = "jarvis-test-confirm-convguard-051"
		token = pending_confirm.mint(
			conversation="conv-real",
			owner=owner,
			exec_user=owner,
			tool="create_doc",
			args={"doctype": "ToDo", "values": {"description": desc}},
			run_id="",
		)
		# No conversation passed: owner + single-use still guard, it executes.
		res = confirm_tool(token)
		self.assertTrue(res["ok"])
		self.assertTrue(frappe.db.exists("ToDo", {"description": desc}))
		# Single use.
		self.assertFalse(confirm_tool(token)["ok"])


class TestListPendingConfirmations(FrappeTestCase):
	"""The resync endpoint returns only the caller's OWN live parked tokens,
	owner-scoped, conversation-filterable, excluding expired/consumed."""

	_OWNER = "jarvis-listpending-owner@example.com"
	_OTHER = "jarvis-listpending-other@example.com"

	def _ensure(self, email):
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": "LP",
					"send_welcome_email": 0,
					"user_type": "System User",
				}
			).insert(ignore_permissions=True)
		# list_pending_confirmations is @require_jarvis_user-gated; the owner
		# caller needs the role to reach the owner-scoped listing.
		if "Jarvis User" not in set(frappe.get_roles(email)):
			frappe.get_doc("User", email).add_roles("Jarvis User")
		return email

	def setUp(self):
		# Dedicated owner + a cleared Redis index, so token-count assertions are
		# isolated from the many tokens other tests park under Administrator.
		self._ensure(self._OWNER)
		self._ensure(self._OTHER)
		for o in (self._OWNER, self._OTHER):
			frappe.cache().delete_value(pending_confirm._OWNER_PREFIX + o)
		self._orig = frappe.session.user
		frappe.set_user(self._OWNER)

	def tearDown(self):
		frappe.set_user(self._orig)

	def _ensure_other(self):
		return self._OTHER

	def test_returns_only_own_tokens_filtered_by_conversation(self):
		from jarvis.chat.actions_api import list_pending_confirmations

		owner = frappe.session.user
		other = self._ensure_other()
		t1 = pending_confirm.mint(
			conversation="lp-conv-1",
			owner=owner,
			exec_user=owner,
			tool="create_doc",
			args={"doctype": "ToDo", "values": {"description": "lp-1"}},
			run_id="r1",
		)
		pending_confirm.mint(
			conversation="lp-conv-2",
			owner=owner,
			exec_user=owner,
			tool="delete_doc",
			args={"doctype": "ToDo", "name": "X"},
			run_id="r2",
		)
		# Another user's token must never surface.
		pending_confirm.mint(
			conversation="lp-conv-1",
			owner=other,
			exec_user=other,
			tool="create_doc",
			args={"doctype": "ToDo", "values": {"description": "lp-other"}},
			run_id="",
		)

		res = list_pending_confirmations()
		self.assertTrue(res["ok"])
		items = res["data"]["pending"]
		# Only the caller's two tokens, each carrying the action:pending shape.
		self.assertEqual(len(items), 2)
		for it in items:
			self.assertIn("token", it)
			self.assertIn("preview", it)
			self.assertIn("summary", it)
			self.assertIn("conversation", it)
			self.assertIn("run_id", it)

		# Filtered by conversation.
		one = list_pending_confirmations(conversation="lp-conv-1")["data"]["pending"]
		self.assertEqual([i["token"] for i in one], [t1])

	def test_excludes_consumed(self):
		from jarvis.chat.actions_api import list_pending_confirmations

		owner = frappe.session.user
		t = pending_confirm.mint(
			conversation="lp-conv-3",
			owner=owner,
			exec_user=owner,
			tool="create_doc",
			args={"doctype": "ToDo", "values": {"description": "lp-3"}},
			run_id="",
		)
		pending_confirm.consume(t, owner=owner, conversation="lp-conv-3")
		tokens = [i["token"] for i in list_pending_confirmations()["data"]["pending"]]
		self.assertNotIn(t, tokens)

	def test_rejects_guest(self):
		from jarvis.chat.actions_api import list_pending_confirmations

		original = frappe.session.user
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				list_pending_confirmations()
		finally:
			frappe.set_user(original)

	def test_storage_failure_returns_error_instead_of_authoritative_empty_list(self):
		from jarvis.chat.actions_api import list_pending_confirmations

		failure = pending_confirm.PendingConfirmStorageError("index unavailable")
		with patch.object(pending_confirm, "list_items_for_owner", side_effect=failure):
			with patch.object(frappe, "logger"):
				res = list_pending_confirmations()
		self.assertFalse(res["ok"])
		self.assertEqual(res["error"]["type"], "ConfirmationUnavailableError")
		self.assertNotIn("data", res)


class TestCreateDocsGate(FrappeTestCase):
	def test_a_batch_create_parks_one_card_and_dry_runs_the_batch(self):
		patcher, captured = _spy_mint()
		with patcher:
			r = api._run_tool(
				"create_doc",
				{
					"docs": [
						{"doctype": "ToDo", "values": {"description": "jarvis-gate-a"}},
						{"doctype": "ToDo", "values": {"description": "jarvis-gate-b"}},
					]
				},
			)
		self.assertTrue(r["ok"])
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		self.assertEqual(r["data"]["tool"], "create_doc")
		# The dry-run preview lists both creates; nothing was committed.
		would = r["data"]["preview"]["would"]
		self.assertEqual(len(would["created"]), 2)
		self.assertFalse(frappe.db.exists("ToDo", {"description": "jarvis-gate-a"}))
		# Exactly one token for the whole batch.
		self.assertIsNotNone(pending_confirm.peek(captured["token"]))
		self.assertNotIn(captured["token"], frappe.as_json(r))

	def test_a_batch_create_is_gated_and_never_takes_the_auto_apply_fast_path(self):
		# Locked decision: in an ordinary chat masters are never created without
		# the batch card. A single create_doc may fast-path under auto_apply /
		# file_box; its ``docs=[...]`` batch is a bulk call, which never does. (The
		# uncarded modes run a batch like any other covered write.)
		self.assertIn("create_doc", api._GATED_WRITES)
		self.assertTrue(api._is_bulk_call({"docs": [{"doctype": "ToDo", "values": {}}]}))
		self.assertFalse(api._is_bulk_call({"doctype": "ToDo", "values": {}}))
		self.assertNotIn("create_docs", api._ACCEPTED_PARAMS, "the retired shim is not a tool")

	def test_a_bad_batch_create_bounces_at_park(self):
		# A deterministic failure (bad link on the 2nd doc) returns an error to
		# the model instead of parking a doomed card. (allocated_to not
		# assigned_by; see test_bulk_tools._BAD_USER for why.)
		r = api._run_tool(
			"create_doc",
			{
				"docs": [
					{"doctype": "ToDo", "values": {"description": "jarvis-gate-ok"}},
					{
						"doctype": "ToDo",
						"values": {
							"description": "jarvis-gate-bad",
							"allocated_to": "no-such-user@invalid.example",
						},
					},
				]
			},
		)
		self.assertFalse(r["ok"])
		self.assertFalse(frappe.db.exists("ToDo", {"description": "jarvis-gate-ok"}))

	def test_batch_create_resync_preview_is_dry_run_not_described(self):
		# Regression: the LIVE park path (_run_tool) builds the batch preview
		# via _DRY_RUN_ON_PARK's direct _run_preview call, so it always worked.
		# But the RESYNC path (list_pending_confirmations, hit on every
		# conversation load / socket reconnect) rebuilds the preview via
		# api._pending_preview, which routes on _PREVIEWABLE membership alone.
		# If create_doc is missing from _PREVIEWABLE, _pending_preview
		# short-circuits to a described-intent dict with no ``would`` - the
		# batch card renders blank after a reload and a human would confirm
		# master creation blind.
		from jarvis.chat.actions_api import list_pending_confirmations

		patcher, captured = _spy_mint()
		with patcher:
			r = api._run_tool(
				"create_doc",
				{
					"docs": [
						{"doctype": "ToDo", "values": {"description": "jarvis-resync-a"}},
						{"doctype": "ToDo", "values": {"description": "jarvis-resync-b"}},
					]
				},
			)
		self.assertTrue(r["ok"])
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		token = captured["token"]

		# Simulate a reload/reconnect: the resync endpoint rebuilds the card's
		# preview independently of the original park-time preview.
		resynced = list_pending_confirmations()
		items = [i for i in resynced["data"]["pending"] if i["token"] == token]
		self.assertEqual(len(items), 1)
		preview = items[0]["preview"]
		self.assertTrue(
			preview.get("preview"),
			f"resync preview degraded to described-intent (blank batch card): {preview}",
		)
		self.assertNotIn("described", preview)
		would = preview.get("would") or {}
		self.assertEqual(len(would.get("created", [])), 2)
		self.assertFalse(frappe.db.exists("ToDo", {"description": "jarvis-resync-a"}))


class TestBulkBatchCapAtPark(FrappeTestCase):
	"""F16: a bulk gated write over the shared max (20) bounces at PARK with a
	split-and-sequence instruction - before any card is minted - so an over-size
	batch never reaches a doomed confirmation card. create/update batches
	already bounced via their park-time dry-run; this also closes the
	consequential bulk writes (submit/cancel/delete/amend/workflow) which take a
	described preview with NO dry-run and would otherwise only fail at execution."""

	def test_oversize_bulk_bounces_before_any_card(self):
		names = [f"TD-{i:04d}" for i in range(21)]  # 21 > _MAX_BATCH (20)
		patcher, captured = _spy_mint()
		with patch("jarvis.chat.events.publish_to_user") as pub, patcher:
			r = api._run_tool("submit_doc", {"doctype": "ToDo", "names": names})
			self.assertFalse(pub.called)  # no card published
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "InvalidArgumentError")
		self.assertIn("too many records", r["error"]["message"])
		self.assertIsNone(captured.get("token"))  # nothing minted

	def test_at_limit_bulk_still_parks(self):
		names = [f"TD-{i:04d}" for i in range(20)]  # exactly the max
		patcher, captured = _spy_mint()
		with patcher:
			r = api._run_tool("submit_doc", {"doctype": "ToDo", "names": names})
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		self.assertIsNotNone(captured.get("token"))


class TestSequentialConfirmationGuard(FrappeTestCase):
	"""F16: at most ONE live confirmation card per conversation. A second gated
	park while one is pending in the SAME conversation is refused (the model is
	told to stop), so batches confirm strictly one at a time; a different
	conversation is unaffected; a stray conversation-less token does not block;
	once the pending token clears, the next batch parks."""

	def setUp(self):
		# Redis is NOT rolled back / flushed by FrappeTestCase and a parked token
		# lives 15 min, so a token minted by a PRIOR run of this suite would trip
		# the very guard under test (a leftover card in the same conversation).
		# Clear this owner's pending-confirm index so each run starts clean, the
		# same way TestListPendingConfirmations isolates its own owner.
		frappe.cache().delete_value(pending_confirm._OWNER_PREFIX + frappe.session.user)

	def tearDown(self):
		for name in frappe.get_all(CONV, filters={"title": "confirm-gate test"}, pluck="name"):
			frappe.delete_doc(CONV, name, force=True, ignore_permissions=True)
		frappe.db.delete("ToDo", {"description": ["like", "seq-e2e-%"]})
		frappe.db.commit()

	def test_second_park_in_same_conversation_is_refused(self):
		conv = "seq-guard-conv-100"
		patcher1, cap1 = _spy_mint()
		with patcher1:
			r1 = api._run_tool(
				"create_doc", {"doctype": "ToDo", "values": {"description": "seq-1"}}, conversation=conv
			)
		self.assertEqual(r1["data"]["status"], "pending_confirmation")
		self.assertIsNotNone(cap1.get("token"))

		patcher2, cap2 = _spy_mint()
		with patch("jarvis.chat.events.publish_to_user") as pub, patcher2:
			r2 = api._run_tool(
				"create_doc", {"doctype": "ToDo", "values": {"description": "seq-2"}}, conversation=conv
			)
			self.assertFalse(pub.called)  # no second card published
		self.assertFalse(r2["ok"])
		self.assertEqual(r2["error"]["code"], "ConfirmationPendingError")
		self.assertIsNone(cap2.get("token"))  # no second token minted

	def test_single_flight_storage_failure_fails_closed_without_parking(self):
		failure = pending_confirm.PendingConfirmStorageError("index unavailable")
		with patch.object(pending_confirm, "list_for_owner", side_effect=failure):
			with patch.object(pending_confirm, "mint") as mint:
				r = api._run_tool(
					"create_doc",
					{"doctype": "ToDo", "values": {"description": "seq-storage"}},
					conversation="seq-guard-storage",
				)
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "ConfirmationUnavailableError")
		mint.assert_not_called()

	def test_pending_card_does_not_block_a_different_conversation(self):
		with _spy_mint()[0]:
			a = api._run_tool(
				"create_doc",
				{"doctype": "ToDo", "values": {"description": "seq-A"}},
				conversation="seq-guard-conv-A",
			)
		self.assertEqual(a["data"]["status"], "pending_confirmation")
		patcher_b, cap_b = _spy_mint()
		with patcher_b:
			b = api._run_tool(
				"create_doc",
				{"doctype": "ToDo", "values": {"description": "seq-B"}},
				conversation="seq-guard-conv-B",
			)
		self.assertEqual(b["data"]["status"], "pending_confirmation")
		self.assertIsNotNone(cap_b.get("token"))

	def test_stray_conversation_less_token_does_not_block(self):
		# A conversation-less token for the same owner (a rare session-resolution
		# miss) must NOT block a legitimate new card - the guard matches the
		# conversation STRICTLY (list_for_owner surfaces conv-less under any filter).
		pending_confirm.mint(
			conversation="",
			owner=frappe.session.user,
			exec_user=frappe.session.user,
			tool="delete_doc",
			args={"doctype": "ToDo", "name": "x"},
			run_id="",
		)
		patcher, cap = _spy_mint()
		with patcher:
			r = api._run_tool(
				"create_doc",
				{"doctype": "ToDo", "values": {"description": "seq-cl"}},
				conversation="seq-guard-conv-CL",
			)
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		self.assertIsNotNone(cap.get("token"))

	def test_next_batch_parks_after_pending_confirmed(self):
		# End-to-end: confirm batch 1 (runs the write + consumes its token), then a
		# second gated park in the same conversation succeeds - the continuation
		# turn's next batch. Real conversation so confirm_tool's receipt attaches.
		owner = frappe.session.user
		conv = _make_conv(owner)
		patcher1, cap1 = _spy_mint()
		with patcher1:
			r1 = api._run_tool(
				"create_doc", {"doctype": "ToDo", "values": {"description": "seq-e2e-1"}}, conversation=conv
			)
		self.assertEqual(r1["data"]["status"], "pending_confirmation")
		with patch("jarvis.chat.api._dispatch_turn"):
			res = confirm_tool(cap1["token"], conversation=conv)
		self.assertTrue(res["ok"])
		# Batch 2 now parks - no pending card left in this conversation.
		patcher2, cap2 = _spy_mint()
		with patcher2:
			r2 = api._run_tool(
				"create_doc", {"doctype": "ToDo", "values": {"description": "seq-e2e-2"}}, conversation=conv
			)
		self.assertEqual(r2["data"]["status"], "pending_confirmation")
		self.assertIsNotNone(cap2.get("token"))


class TestConvLessTokenIsolation(FrappeTestCase):
	"""F1 follow-up (Codex/Fable adversarial review of #305): a conversation-less
	token is confirmable in whatever chat the owner is viewing, but WHAT executes
	is determined SOLELY by the token - never by the confirming conversation.
	Confirming in an unrelated conversation runs exactly the stored write,
	owner-scoped + single-use. This bounds the conv-less wart to receipt/
	continuation PLACEMENT, never to which (or whose) data is written."""

	def test_conv_less_token_runs_only_its_own_write_from_another_chat(self):
		owner = frappe.session.user
		desc = "jarvis-test-convless-isolation-060"
		token = pending_confirm.mint(
			conversation="",
			owner=owner,
			exec_user=owner,
			tool="create_doc",
			args={"doctype": "ToDo", "values": {"description": desc}},
			run_id="",
		)
		# Confirm from an unrelated conversation the owner is viewing.
		with patch("jarvis.chat.api._dispatch_turn"):
			res = confirm_tool(token, conversation="an-unrelated-conv")
		self.assertTrue(res["ok"])
		# Exactly the token's write ran - nothing else.
		self.assertTrue(frappe.db.exists("ToDo", {"description": desc}))
		# Single use: cannot be re-confirmed from any conversation.
		self.assertFalse(confirm_tool(token, conversation="an-unrelated-conv")["ok"])

	def test_conv_less_token_stays_owner_scoped(self):
		# The owner boundary still holds for a conv-less token: a different user
		# cannot confirm it, and the attempt does not burn it.
		owner = frappe.session.user
		desc = "jarvis-test-convless-isolation-061"
		token = pending_confirm.mint(
			conversation="",
			owner=owner,
			exec_user=owner,
			tool="create_doc",
			args={"doctype": "ToDo", "values": {"description": desc}},
			run_id="",
		)
		other = "jarvis-convless-other@example.com"
		if not frappe.db.exists("User", other):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": other,
					"first_name": "Other",
					"send_welcome_email": 0,
					"user_type": "System User",
				}
			).insert(ignore_permissions=True)
		if "Jarvis User" not in set(frappe.get_roles(other)):
			frappe.get_doc("User", other).add_roles("Jarvis User")
		original = frappe.session.user
		frappe.set_user(other)
		try:
			res = confirm_tool(token, conversation="whatever")
		finally:
			frappe.set_user(original)
		self.assertFalse(res["ok"])
		self.assertEqual(res["error"]["type"], "InvalidConfirmation")
		self.assertFalse(frappe.db.exists("ToDo", {"description": desc}))
		# The real owner can still confirm it (not burned by the wrong-owner try).
		with patch("jarvis.chat.api._dispatch_turn"):
			self.assertTrue(confirm_tool(token, conversation="mine")["ok"])


class TestConfirmCardWiring(FrappeTestCase):
	"""F9/F15 wiring: the gate attaches a render-ready ``card`` + ``expires_at`` to
	the stored/published preview, the model-facing return omits the ``card`` (UX,
	not model context), and the resync payload carries ``expires_at``."""

	def test_gate_attaches_card_and_expiry_and_strips_card_from_model_return(self):
		patcher, captured = _spy_mint()
		with patcher:
			r = api._run_tool("create_doc", {"doctype": "ToDo", "values": {"description": "card-wire-1"}})
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		# Model-facing preview: present, but WITHOUT the human card.
		self.assertNotIn("card", r["data"]["preview"])
		# The stored/published preview DOES carry the card, and expires_at is set.
		kw = captured["kwargs"]
		self.assertEqual(kw["preview"]["card"]["kind"], "create")
		self.assertIsInstance(kw["expires_at"], int)
		self.assertGreater(kw["expires_at"], 0)

	def test_resync_payload_carries_expires_at(self):
		from jarvis.chat import pending_confirm
		from jarvis.chat.actions_api import list_pending_confirmations

		owner = frappe.session.user
		pending_confirm.mint(
			conversation="cardwire-conv",
			owner=owner,
			exec_user=owner,
			tool="delete_doc",
			args={"doctype": "ToDo", "name": "X"},
			run_id="",
		)
		items = list_pending_confirmations(conversation="cardwire-conv")["data"]["pending"]
		self.assertTrue(items)
		self.assertIsInstance(items[0]["expires_at"], int)


class TestConfirmGracefulFailure(FrappeTestCase):
	"""F5: an UNEXPECTED exception during a confirmed write must fail gracefully -
	the endpoint returns {ok:false} instead of a 500 with the token burned and the
	agent stuck at 'awaiting confirmation', and it still fires the failed
	continuation so the agent learns the outcome."""

	def setUp(self):
		super().setUp()
		# CDX-10: asserts the LEGACY _dispatch_turn failed-continuation dispatch — provision legacy.
		provision_legacy_site(self)

	def tearDown(self):
		for name in frappe.get_all(CONV, filters={"title": "confirm-gate test"}, pluck="name"):
			frappe.delete_doc(CONV, name, force=True, ignore_permissions=True)
		frappe.db.commit()

	def test_unexpected_dispatch_exception_returns_graceful_error(self):
		owner = frappe.session.user
		conv = _make_conv(owner)
		token = pending_confirm.mint(
			conversation=conv,
			owner=owner,
			exec_user=owner,
			tool="delete_doc",
			args={"doctype": "ToDo", "name": "no-such"},
			run_id="",
		)
		# An UNTRANSLATED exception from the write (dispatch raises RuntimeError).
		with (
			patch("jarvis.api.dispatch", side_effect=RuntimeError("boom")),
			patch("jarvis.chat.api._dispatch_turn") as disp,
		):
			res = confirm_tool(token, conversation=conv)
		# Graceful envelope, NOT a raised 500.
		self.assertFalse(res["ok"])
		self.assertIn("error", res)
		# The agent still gets a (failed) continuation, so it isn't left hanging.
		self.assertEqual(disp.call_count, 1)


class TestFileBoxWikiWriteBack(FrappeTestCase):
	"""feat/filebox-wiki-review: a File Box (file_box=1) conversation's update_wiki
	is HELD as a Pending reviewer proposal (a ``Jarvis Approval Request`` of source
	``File Box Wiki`` carrying the raw args as ``wiki_payload``) instead of landing
	at drop time. The fenced funnel does NOT run at drop; it replays later, only
	when a reviewer approves (see TestWikiWriteReviewLanding). Attended chat + admin
	auto_apply are unaffected (still park a card - the guard is ``and file_box``,
	not ``or``). The wiki kill-switch still refuses a wiki-off file_box write before
	the branch. A destructive tool still parks; a single create_doc still
	auto-applies (unregressed). The bottom group are direct unit tests of the
	executor (:func:`api._file_box_wiki_write`) - unchanged by review-before-landing,
	just invoked from the reviewer approve path now instead of the dispatch."""

	_ARGS = {
		"slug": "party-fake-co",
		"title": "Fake Co",
		"page_type": "Customer",
		"append_md": "## Invoice INV-1\nTotal 100",
		"summary": "party page",
	}

	def tearDown(self):
		for name in frappe.get_all(CONV, filters={"title": "file-box-wiki test"}, pluck="name"):
			frappe.db.delete("Jarvis Approval Request", {"conversation": name})
			frappe.delete_doc(CONV, name, force=True, ignore_permissions=True)
		frappe.db.delete("ToDo", {"description": ["like", "file-box-wiki-%"]})
		frappe.db.commit()

	def _conv(self, **flags) -> str:
		"""A conversation owned by the test user, with ``file_box`` / ``auto_apply``
		set directly (bypassing the controller's admin-gate, exactly as drop_file
		does)."""
		doc = frappe.get_doc({"doctype": CONV, "title": "file-box-wiki test"})
		doc.insert(ignore_permissions=True)
		if flags:
			frappe.db.set_value(CONV, doc.name, flags, update_modified=False)
		return doc.name

	def test_file_box_update_wiki_proposes_not_executes(self):
		# Case 1 (review-before-landing): file_box + update_wiki -> the fenced funnel
		# does NOT run at drop; instead a Pending "File Box Wiki" proposal is created
		# holding the raw args, and no confirmation card is parked / raw tool
		# dispatched. The reviewer approve path (not this run) lands the write.
		conv = self._conv(file_box=1)
		with (
			patch("jarvis.chat.wiki.wiki_enabled", return_value=True),
			patch("jarvis.chat.wiki.apply_extracted_page_updates") as apply,
			patch("jarvis.chat.pending_confirm.mint") as mint,
			patch("jarvis.api.dispatch") as disp,
		):
			r = api._run_tool("update_wiki", dict(self._ARGS), conversation=conv)
		# The write is HELD, not applied: the funnel never runs at drop time.
		apply.assert_not_called()
		mint.assert_not_called()
		disp.assert_not_called()
		# Model-facing result: enveloped, inner ok=True + proposed (never "landed").
		self.assertTrue(r["ok"])
		self.assertTrue(r["data"]["ok"])
		self.assertTrue(r["data"]["proposed"])
		# A Pending reviewer proposal exists, source "File Box Wiki", holding the
		# raw args as wiki_payload, apply_status Pending, stamped to the dropper.
		name = r["data"]["approval"]
		ar = frappe.get_doc("Jarvis Approval Request", name)
		self.assertEqual(ar.status, "Pending")
		self.assertEqual(ar.source, "File Box Wiki")
		self.assertEqual(ar.apply_status, "Pending")
		self.assertEqual(ar.conversation, conv)
		self.assertEqual(ar.owner, frappe.db.get_value(CONV, conv, "owner"))
		self.assertEqual(frappe.parse_json(ar.wiki_payload)["slug"], "party-fake-co")

	def test_file_box_bulk_update_wiki_still_takes_the_proposal_path(self):
		# PR-1 §4: stray batch args must not route a File Box update_wiki to a park
		# card (whose confirm would run the raw, unfenced tool).
		conv = self._conv(file_box=1)
		args = {**self._ARGS, "docs": [{"slug": "other"}]}
		with (
			patch("jarvis.chat.wiki.wiki_enabled", return_value=True),
			patch("jarvis.chat.pending_confirm.mint") as mint,
			patch("jarvis.api.dispatch") as disp,
		):
			r = api._run_tool("update_wiki", args, conversation=conv)
		mint.assert_not_called()
		disp.assert_not_called()
		self.assertTrue(r["data"]["proposed"])

	def test_file_box_update_wiki_proposes_under_an_uncarded_run(self):
		# A typed "confirm all", an armed macro or an approved skill run never pre-empts
		# the fence into the raw covered update_wiki.
		now = frappe.utils.now_datetime()
		for flags in (
			{"request_autorun": 1, "request_autorun_at": now},
			{"skip_confirmation": 1},
			{"skill_autorun": 1, "skill_autorun_at": now, "skill_autorun_skill": "zz-armed-skill"},
		):
			with self.subTest(flags=sorted(flags)):
				conv = self._conv(file_box=1, **flags)
				with (
					patch("jarvis.chat.wiki.wiki_enabled", return_value=True),
					patch("jarvis.chat.wiki.apply_extracted_page_updates") as apply,
					patch("jarvis.api.dispatch") as disp,
				):
					r = api._run_tool("update_wiki", dict(self._ARGS), conversation=conv)
				apply.assert_not_called()
				disp.assert_not_called()
				self.assertTrue(r["data"]["proposed"])
				self.assertEqual(
					frappe.db.get_value("Jarvis Approval Request", r["data"]["approval"], "status"), "Pending"
				)

	def test_file_box_wiki_proposal_dedupes_on_retry(self):
		# A retried turn re-emitting the same (conversation, slug) write folds into
		# the existing Pending row rather than stacking duplicates for the reviewer.
		conv = self._conv(file_box=1)
		with patch("jarvis.chat.wiki.wiki_enabled", return_value=True):
			first = api._run_tool("update_wiki", dict(self._ARGS), conversation=conv)
			second = api._run_tool("update_wiki", dict(self._ARGS), conversation=conv)
		self.assertEqual(first["data"]["approval"], second["data"]["approval"])
		self.assertEqual(
			frappe.db.count(
				"Jarvis Approval Request",
				{"conversation": conv, "source": "File Box Wiki", "status": "Pending"},
			),
			1,
		)

	def test_executor_downgrades_replace_body_to_append(self):
		# Unit test of the executor (now invoked from the reviewer approve path):
		# append-only fence - a replace_body_md becomes append_md, so it can never
		# full-body-rewrite a page.
		conv = self._conv(file_box=1)
		args = {"slug": "party-fake-co", "replace_body_md": "WHOLE NEW BODY"}
		with (
			patch("jarvis.chat.wiki.wiki_enabled", return_value=True),
			patch(
				"jarvis.chat.wiki.apply_extracted_page_updates",
				return_value=[{"slug": "party-fake-co", "ok": True, "reason": "applied"}],
			) as apply,
			patch("jarvis.agent_audit.record_write"),
		):
			api._file_box_wiki_write(args, conv)
		update = apply.call_args.args[0][0]
		self.assertEqual(update["append_md"], "WHOLE NEW BODY")

	def test_executor_passes_fence_kwargs_and_provenance_user(self):
		# The executor runs the funnel with the append-only / preserve-curated /
		# file-box fence kwargs, and keys the provenance user= on the caller-supplied
		# dropper (not the acting session) so own-pages stays the dropper's namespace.
		conv = self._conv(file_box=1)
		with (
			patch("jarvis.chat.wiki.wiki_enabled", return_value=True),
			patch(
				"jarvis.chat.wiki.apply_extracted_page_updates",
				return_value=[{"slug": "party-fake-co", "ok": True, "reason": "applied"}],
			) as apply,
			patch("jarvis.agent_audit.record_write") as board,
		):
			api._file_box_wiki_write(
				dict(self._ARGS), conv, user="dropper@x.com", provenance="reviewer_approved"
			)
		kwargs = apply.call_args.kwargs
		self.assertEqual(kwargs["allow_body_replace"], False)
		self.assertEqual(kwargs["preserve_curated"], True)
		self.assertEqual(kwargs["provenance_prefix"], "file-box")
		self.assertEqual(kwargs["source"], "file-box:")
		self.assertEqual(kwargs["ref"], conv)
		self.assertEqual(kwargs["user"], "dropper@x.com")
		# The manager-board write-audit row carries the dropper as actor + the
		# reviewer-approved provenance label.
		self.assertEqual(board.call_args.kwargs["actor"], "dropper@x.com")
		self.assertEqual(board.call_args.kwargs["provenance"], "reviewer_approved")

	def test_executor_fence_refusal_reports_reason(self):
		# A funnel refusal (a slug colliding with a human/other page) surfaces as
		# ok=False + reason from the executor.
		conv = self._conv(file_box=1)
		with (
			patch("jarvis.chat.wiki.wiki_enabled", return_value=True),
			patch(
				"jarvis.chat.wiki.apply_extracted_page_updates",
				return_value=[{"slug": "party-fake-co", "ok": False, "reason": "refused"}],
			),
			patch("jarvis.agent_audit.record_write"),
		):
			r = api._file_box_wiki_write(dict(self._ARGS), conv)
		self.assertFalse(r["ok"])
		self.assertEqual(r["reason"], "refused")

	def test_normal_conversation_parks_card_not_fenced(self):
		# Case 2: file_box=0 -> the ordinary park path (a confirmation card), the
		# fenced funnel is never touched.
		conv = self._conv()  # file_box defaults to 0
		with (
			patch("jarvis.chat.wiki.wiki_enabled", return_value=True),
			patch("jarvis.chat.wiki.apply_extracted_page_updates") as apply,
			patch("jarvis.chat.events.publish_to_user"),
		):
			r = api._run_tool("update_wiki", dict(self._ARGS), conversation=conv)
		self.assertTrue(r["ok"])
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		apply.assert_not_called()

	def test_admin_auto_apply_parks_card_not_fenced(self):
		# Case 3: admin auto_apply (file_box=0) does NOT fenced-route update_wiki
		# (it is not in _AUTO_APPLYABLE, and the branch keys on file_box, not
		# auto_apply) - it still parks a card.
		conv = self._conv(auto_apply=1)  # file_box stays 0
		with (
			patch("jarvis.chat.wiki.wiki_enabled", return_value=True),
			patch("jarvis.chat.wiki.apply_extracted_page_updates") as apply,
			patch("jarvis.chat.events.publish_to_user"),
		):
			r = api._run_tool("update_wiki", dict(self._ARGS), conversation=conv)
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		apply.assert_not_called()

	def test_wiki_disabled_refuses_file_box_write_before_branch(self):
		# Case 4: the wiki kill-switch (top of _run_tool) refuses a wiki-off
		# file_box write before it can reach the branch - no funnel, no card.
		conv = self._conv(file_box=1)
		with (
			patch("jarvis.chat.wiki.wiki_enabled", return_value=False),
			patch("jarvis.chat.wiki.apply_extracted_page_updates") as apply,
			patch("jarvis.chat.pending_confirm.mint") as mint,
		):
			r = api._run_tool("update_wiki", dict(self._ARGS), conversation=conv)
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "FeatureDisabledError")
		apply.assert_not_called()
		mint.assert_not_called()

	def test_file_box_destructive_is_refused_not_parked(self):
		# Case 5 (PR-2c policy rule g): a _DESTRUCTIVE tool in a file_box run is refused
		# before any preview - no card, nothing deleted.
		conv = self._conv(file_box=1)
		todo = frappe.get_doc({"doctype": "ToDo", "description": "file-box-wiki-del"}).insert(
			ignore_permissions=True
		)
		with patch("jarvis.chat.pending_confirm.mint") as mint, patch("jarvis.api._pending_preview") as prev:
			r = api._run_tool("delete_doc", {"doctype": "ToDo", "name": todo.name}, conversation=conv)
		self.assertEqual(r["error"]["code"], "FileBoxRefusedError")
		mint.assert_not_called()
		prev.assert_not_called()
		self.assertTrue(frappe.db.exists("ToDo", todo.name))

	def test_file_box_draft_create_still_auto_applies(self):
		# Case 6 (policy rule e): a single create of a submittable draft still
		# auto-applies via dispatch_confirmed(provenance="auto_apply"), no card.
		dt = draft_doctype() or self.skipTest("no submittable doctype installed")
		conv = self._conv(file_box=1)
		with patch(
			"jarvis.api.dispatch_confirmed",
			return_value={"ok": True, "data": {"name": "DRAFT-FAKE"}},
		) as dc:
			r = api._run_tool("create_doc", {"doctype": dt, "values": {"remark": "x"}}, conversation=conv)
		dc.assert_called_once()
		self.assertEqual(dc.call_args.kwargs.get("provenance"), "auto_apply")
		self.assertTrue(r["ok"])
		self.assertNotEqual((r.get("data") or {}).get("status"), "pending_confirmation")

	def test_file_box_draft_update_still_auto_applies(self):
		# A single update_doc of a submittable draft this run created auto-applies
		# (provenance=auto_apply), no card - unregressed by the update_wiki branch.
		from jarvis.chat import held_writes

		dt = draft_doctype() or self.skipTest("no submittable doctype installed")
		conv = self._conv(file_box=1)
		held_writes.note_created_draft(conv, dt, "DRAFT-FAKE")
		with patch(
			"jarvis.api.dispatch_confirmed",
			return_value={"ok": True, "data": {"name": "DRAFT-FAKE"}},
		) as dc:
			r = api._run_tool(
				"update_doc",
				{"doctype": dt, "name": "DRAFT-FAKE", "changes": {"remark": "y"}},
				conversation=conv,
			)
		dc.assert_called_once()
		self.assertEqual(dc.call_args.args[0], "update_doc")
		self.assertEqual(dc.call_args.kwargs.get("provenance"), "auto_apply")
		self.assertTrue(r["ok"])

	def test_executor_files_both_audit_rows(self):
		# The executor files BOTH audit rows itself: the tool_audit logger line AND
		# the durable Jarvis Agent Write manager-board row - else an approved Org-scope
		# wiki write is missing from the board every other file_box write lands on.
		conv = self._conv(file_box=1)
		with (
			patch("jarvis.chat.wiki.wiki_enabled", return_value=True),
			patch(
				"jarvis.chat.wiki.apply_extracted_page_updates",
				return_value=[{"slug": "party-fake-co", "ok": True, "reason": "applied"}],
			),
			patch("jarvis.api.audit.record") as rec,
			patch("jarvis.agent_audit.record_write") as board,
		):
			api._file_box_wiki_write(dict(self._ARGS), conv)
		rec.assert_called_once()
		self.assertEqual(rec.call_args.kwargs["tool"], "update_wiki")
		self.assertTrue(rec.call_args.kwargs["ok"])
		board.assert_called_once()
		self.assertEqual(board.call_args.kwargs["tool"], "update_wiki")
		self.assertEqual(board.call_args.kwargs["outcome"], "applied")
		self.assertEqual(board.call_args.kwargs["provenance_name"], conv)

	def test_executor_refusal_audits_as_failed(self):
		# A fence refusal must audit as FAILED on both rows (not a false success).
		conv = self._conv(file_box=1)
		with (
			patch("jarvis.chat.wiki.wiki_enabled", return_value=True),
			patch(
				"jarvis.chat.wiki.apply_extracted_page_updates",
				return_value=[{"slug": "party-fake-co", "ok": False, "reason": "refused"}],
			),
			patch("jarvis.api.audit.record") as rec,
			patch("jarvis.agent_audit.record_write") as board,
		):
			api._file_box_wiki_write(dict(self._ARGS), conv)
		self.assertFalse(rec.call_args.kwargs["ok"])
		self.assertEqual(rec.call_args.kwargs["error_message"], "refused")
		self.assertEqual(board.call_args.kwargs["outcome"], "failed")

	def test_executor_txn_fatal_is_best_effort(self):
		# A transaction-fatal funnel error (deadlock / lock-wait) must NOT raise out
		# of the executor: it rolls back and returns a soft ok=False, so the reviewer
		# approve path can record apply_status=Failed instead of 500-ing.
		conv = self._conv(file_box=1)
		with (
			patch("jarvis.chat.wiki.wiki_enabled", return_value=True),
			patch(
				"jarvis.chat.wiki.apply_extracted_page_updates",
				side_effect=Exception("deadlock"),
			),
			patch("frappe.db.rollback") as rb,
			patch("jarvis.agent_audit.record_write"),
		):
			r = api._file_box_wiki_write(dict(self._ARGS), conv)
		self.assertFalse(r["ok"])
		self.assertEqual(r["reason"], "error")
		rb.assert_called()

	def test_executor_empty_outcomes_reads_as_skipped(self):
		# Defensive: the funnel returning no outcomes for our single update surfaces
		# as a soft ok=False (skipped), never an IndexError.
		conv = self._conv(file_box=1)
		with (
			patch("jarvis.chat.wiki.apply_extracted_page_updates", return_value=[]),
			patch("jarvis.api.audit.record"),
			patch("jarvis.agent_audit.record_write"),
		):
			r = api._file_box_wiki_write(dict(self._ARGS), conv)
		self.assertFalse(r["ok"])
		self.assertEqual(r["reason"], "skipped")
