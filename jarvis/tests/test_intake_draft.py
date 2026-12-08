"""Intake draft stage: link matching as the uploader, the required-field gate, the draft."""

import json
import types
from unittest import mock

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.intake import draft, guards, notify, reader, spec
from jarvis.intake import spec as intake_spec_module

PARENT = "Intake Test Order"
CHILD = "Intake Test Order Item"
CUSTOMER = "Intake Test Customer"
ACTIVITY = "Jarvis Trigger Activity"
TRIGGER = "Jarvis Trigger"
MAKER_ROLE = "Intake Test Maker"
READER_ROLE = "Intake Test Reader"
MAKER = "intake-maker@example.com"
READER_ONLY = "intake-reader@example.com"
NO_PERM = "intake-noperm@example.com"
# May create orders but not read customers: an exact-only link to a customer still resolves.
MAKER_NO_READ = "intake-maker-noread@example.com"
RECORD = "Intake Test Sheet"


def _field(fieldname, fieldtype, **kw):
	return {
		"fieldname": fieldname,
		"label": fieldname.replace("_", " ").title(),
		"fieldtype": fieldtype,
		**kw,
	}


def _perm(role, **rights):
	# DocPerm defaults create/write to 1, so say every right explicitly.
	return {"role": role, "permlevel": 0, "read": 0, "write": 0, "create": 0, **rights}


def _make_doctype(name, fields, perms, **kw):
	if frappe.db.exists("DocType", name):
		frappe.delete_doc("DocType", name, force=True, ignore_permissions=True)
	frappe.get_doc(
		{
			"doctype": "DocType",
			"name": name,
			"module": "Jarvis",
			"custom": 1,
			"fields": fields,
			"permissions": perms,
			**kw,
		}
	).insert(ignore_permissions=True)


def _user(email, roles):
	if frappe.db.exists("User", email):
		frappe.delete_doc("User", email, force=True, ignore_permissions=True)
	frappe.get_doc(
		{
			"doctype": "User",
			"email": email,
			"first_name": email.split("@")[0],
			"send_welcome_email": 0,
			"roles": [{"role": r} for r in roles],
		}
	).insert(ignore_permissions=True)


class _FakeTaxDoc:
	"""Stands in for an ERPNext document: only the surface ``_fill_taxes`` touches."""

	def __init__(self, taxes=None, erpnext=True):
		self.taxes = taxes or []
		# A non-empty field: an empty frappe._dict() is falsy and reads as "no taxes table".
		self.meta = frappe._dict(
			get_field=lambda name: frappe._dict(fieldname="taxes") if name == "taxes" else None
		)
		if erpnext:
			self.set_missing_values = mock.Mock()

	def get(self, key):
		return getattr(self, key, None)


class TestIntakeDraft(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for role in (MAKER_ROLE, READER_ROLE):
			if not frappe.db.exists("Role", role):
				frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert()
		_make_doctype(
			CUSTOMER,
			[_field("code", "Data", unique=1), _field("title", "Data")],
			[_perm("System Manager", read=1, create=1, write=1), _perm(READER_ROLE, read=1)],
			autoname="field:code",
			title_field="title",
		)
		_make_doctype(
			CHILD,
			[
				_field("item_name", "Data", reqd=1, in_list_view=1),
				_field("qty", "Float", reqd=1, in_list_view=1),
				_field("rate", "Currency"),
				_field("supplier", "Link", options=CUSTOMER),
			],
			[],
			istable=1,
		)
		_make_doctype(
			PARENT,
			[
				_field("title", "Data", reqd=1),
				_field("customer", "Link", options=CUSTOMER),
				_field("notes", "Small Text"),
				_field("priority", "Select", options="Low\nHigh"),
				_field("urgency", "Select", options="Low\nMedium\nHigh", default="Medium"),
				_field("grand_total", "Currency"),
				_field("items", "Table", options=CHILD),
			],
			[
				_perm("System Manager", read=1, create=1, write=1),
				_perm(MAKER_ROLE, read=1, create=1, write=1),
				_perm(READER_ROLE, read=1),
			],
		)
		_make_doctype(
			RECORD,
			[_field("progress", "Data"), _field("draft_link", "Data"), _field("other", "Data")],
			[_perm("System Manager", read=1, create=1, write=1)],
		)
		_user(MAKER, [MAKER_ROLE, READER_ROLE])
		_user(READER_ONLY, [READER_ROLE])
		_user(NO_PERM, [])
		_user(MAKER_NO_READ, [MAKER_ROLE])
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for dt in (PARENT, CHILD, CUSTOMER, RECORD):
			frappe.db.delete(dt)
			frappe.delete_doc("DocType", dt, force=True, ignore_permissions=True)
		for u in (MAKER, READER_ONLY, NO_PERM, MAKER_NO_READ):
			frappe.delete_doc("User", u, force=True, ignore_permissions=True)
		for role in (MAKER_ROLE, READER_ROLE):
			frappe.delete_doc("Role", role, force=True, ignore_permissions=True)
		frappe.db.commit()
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		for code, title in (("BRK-2290", "Brake pad"), ("BRK-2291", "Brake disc"), ("ACME", "Acme Traders")):
			if not frappe.db.exists(CUSTOMER, code):
				frappe.get_doc({"doctype": CUSTOMER, "code": code, "title": title}).insert()
		p = mock.patch("jarvis.permissions.is_valid_unattended_owner", return_value=True)
		p.start()
		self.addCleanup(p.stop)
		# notify.review_waiting lives on the UI branch until the two are merged.
		w = mock.patch.object(notify, "review_waiting", create=True)
		self.review_waiting = w.start()
		self.addCleanup(w.stop)
		self.addCleanup(frappe.set_user, "Administrator")
		# The class shares one transaction, so earlier tests' drafts would skew the counts.
		frappe.db.delete(PARENT)
		self._rules: list[str] = []
		self.addCleanup(self._drop_rules)

	def _drop_rules(self):
		for name in self._rules:
			frappe.db.delete(ACTIVITY, {"trigger": name})
			frappe.delete_doc(TRIGGER, name, force=True, ignore_permissions=True)

	# ---- helpers --------------------------------------------------------------
	def _spec(self, **over):
		data = {
			"fields": ["title", "customer", "notes", "priority"],
			"table": {"fieldname": "items", "columns": ["item_name", "qty", "rate", "supplier"]},
			"match": ["customer"],
		}
		data.update(over)
		return spec.IntakeSpec(
			target=PARENT,
			fields=data["fields"],
			table=data["table"],
			match=data["match"],
			defaults=data.get("defaults", {}),
		)

	def _rule(self, spec_data=None, **over):
		doc = {
			"doctype": TRIGGER,
			"trigger_name": f"intake-{frappe.generate_hash(length=8)}",
			"action_type": "Intake",
			"intake_source": "Folder",
			"intake_folder": "Home/Attachments",
			"intake_target_doctype": PARENT,
			"intake_spec": json.dumps(
				spec_data
				or {
					"fields": ["title", "customer", "notes"],
					"table": {"fieldname": "items", "columns": ["item_name", "qty", "rate"]},
					"match": ["customer"],
				}
			),
			"enabled": 1,
		}
		doc.update(over)
		rule = frappe.get_doc(doc).insert(ignore_permissions=True)
		self._rules.append(rule.name)
		return rule

	def _file(self):
		doc = frappe.get_doc(
			{"doctype": "File", "file_name": "sheet.txt", "content": b"hello", "is_private": 1}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "File", doc.name, force=True, ignore_permissions=True)
		return doc

	def _row(self, rule, uploader=MAKER, **over):
		values = {
			"doctype": ACTIVITY,
			"trigger": rule.name,
			"trigger_label": rule.trigger_name,
			"action_type": "Intake",
			"status": "Running",
			"source_file": self._file().name,
			"target_doctype": PARENT,
			"event_user": uploader,
			"summary": "Creating the draft",
		}
		values.update(over)
		# The uploader owns the file they uploaded, which is what lets them attach it.
		frappe.db.set_value("File", values["source_file"], "owner", uploader)
		return frappe.get_doc(values).insert(ignore_permissions=True)

	def _state(self, row):
		return frappe.db.get_value(
			ACTIVITY,
			row.name,
			["status", "summary", "draft_doctype", "draft_name", "approval_request", "detail"],
			as_dict=True,
		)

	def _resolve(self, user, values, **spec_over):
		frappe.set_user(user)
		return draft.resolve_links(self._spec(**spec_over), values)

	# ---- matching -------------------------------------------------------------
	def test_exact_and_unique_match(self):
		values, unresolved = self._resolve(MAKER, {"customer": "ACME"})
		self.assertEqual((values["customer"], unresolved), ("ACME", []))
		# Case-insensitive on name, and on the title field.
		values, unresolved = self._resolve(MAKER, {"customer": "acme"})
		self.assertEqual((values["customer"], unresolved), ("ACME", []))
		values, unresolved = self._resolve(MAKER, {"customer": "acme TRADERS"})
		self.assertEqual((values["customer"], unresolved), ("ACME", []))
		# A name with an underscore wildcard must not match a different name.
		values, unresolved = self._resolve(MAKER, {"customer": "AC_E"})
		self.assertEqual(unresolved[0]["field"], "customer")

	def test_ambiguous_match_unresolved(self):
		frappe.get_doc({"doctype": CUSTOMER, "code": "BRK-9", "title": "Dup"}).insert()
		frappe.get_doc({"doctype": CUSTOMER, "code": "DUP-2", "title": "dup"}).insert()
		values, unresolved = self._resolve(MAKER, {"customer": "dup"})
		self.assertIsNone(values["customer"])
		self.assertEqual(unresolved[0]["field"], "customer")
		self.assertIsNone(unresolved[0]["row"])
		self.assertEqual(unresolved[0]["value"], "dup")
		# Near misses are offered as candidates, at most three.
		values, unresolved = self._resolve(MAKER, {"customer": "BRK-2299"})
		self.assertIsNone(values["customer"])
		self.assertIn("BRK-2290", unresolved[0]["candidates"])
		self.assertLessEqual(len(unresolved[0]["candidates"]), 3)

	def test_match_uses_uploader_permissions(self):
		# The uploader may not read the customers: nothing resolves, nothing leaks.
		frappe.set_user(NO_PERM)
		values, unresolved = draft.resolve_links(self._spec(), {"customer": "ACME"})
		self.assertIsNone(values["customer"])
		self.assertEqual(unresolved[0]["candidates"], [])

	def test_link_outside_match_needs_exact_name(self):
		rows = [
			{"item_name": "a", "qty": 1, "supplier": "ACME"},
			{"item_name": "b", "qty": 1, "supplier": "acme"},
		]
		values, unresolved = self._resolve(MAKER, {"items": rows})
		self.assertEqual(values["items"][0]["supplier"], "ACME")
		self.assertIsNone(values["items"][1]["supplier"])
		self.assertEqual((unresolved[0]["field"], unresolved[0]["row"]), ("supplier", 2))

	def test_exact_link_resolves_in_a_doctype_the_uploader_cannot_read(self):
		rows = [
			{"item_name": "a", "qty": 1, "supplier": "ACME"},
			{"item_name": "b", "qty": 1, "supplier": "acme"},
			{"item_name": "c", "qty": 1, "supplier": "NOPE"},
		]
		values, unresolved = self._resolve(MAKER_NO_READ, {"items": rows})
		self.assertEqual([r["supplier"] for r in values["items"]], ["ACME", None, None])
		self.assertEqual([(u["row"], u["candidates"]) for u in unresolved], [(2, []), (3, [])])

	def test_unreadable_doctype_fallback_respects_user_permission_and_deny_list(self):
		rows = [{"item_name": "a", "qty": 1, "supplier": "ACME"}]
		perm = frappe.get_doc(
			{"doctype": "User Permission", "user": MAKER_NO_READ, "allow": CUSTOMER, "for_value": "BRK-2290"}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "User Permission", perm.name, force=True, ignore_permissions=True)
		values, _unresolved = self._resolve(MAKER_NO_READ, {"items": rows})
		self.assertIsNone(values["items"][0]["supplier"])
		frappe.set_user("Administrator")
		frappe.delete_doc("User Permission", perm.name, force=True, ignore_permissions=True)
		with mock.patch.object(guards, "refused_by_name", return_value=True):
			values, _unresolved = self._resolve(MAKER_NO_READ, {"items": rows})
		self.assertIsNone(values["items"][0]["supplier"])

	def test_exact_link_hidden_by_user_permission_stays_unresolved(self):
		perm = frappe.get_doc(
			{"doctype": "User Permission", "user": MAKER, "allow": CUSTOMER, "for_value": "BRK-2290"}
		).insert(ignore_permissions=True)
		# The class shares one transaction: other MAKER tests must not see this restriction.
		self.addCleanup(frappe.delete_doc, "User Permission", perm.name, force=True, ignore_permissions=True)
		rows = [{"item_name": "a", "qty": 1, "supplier": "ACME"}]
		values, unresolved = self._resolve(MAKER, {"items": rows})
		self.assertIsNone(values["items"][0]["supplier"])
		self.assertEqual(unresolved[0]["row"], 1)

	# ---- finish ---------------------------------------------------------------
	def test_strict_missing_raises_review_no_draft(self):
		rule = self._rule()
		row = self._row(rule)
		reading = {
			"title": "Sheet 1",
			"customer": "Nobody Ltd",
			"notes": None,
			"items": [{"item_name": "bolt", "qty": None, "rate": 3}],
			"_note": "Read 1 of 2 pages",
		}
		stored = json.loads(json.dumps(reading))
		with mock.patch("jarvis.intake.review.raise_request", return_value=self._approval()) as rr:
			draft.finish(row, reading)
		self.assertEqual(reading, stored, "finish must not mutate the stored reading")
		activity, values, missing = rr.call_args.args
		self.assertEqual(activity.name, row.name)
		self.assertEqual(values["title"], "Sheet 1")
		self.assertIn(("qty", 1), {(m["field"], m["row"]) for m in missing})
		state = self._state(row)
		self.assertEqual(state.status, "Needs Review")
		self.assertTrue(state.approval_request)
		self.assertIn("Waiting for a reviewer: ", state.summary)
		self.assertIn("field(s) need a value", state.summary)
		self.assertIn("Read 1 of 2 pages", state.summary)
		self.assertFalse(state.draft_name)
		self.assertFalse(frappe.db.count(PARENT))

	def _approval(self):
		return (
			frappe.get_doc({"doctype": "Jarvis Approval Request", "title": "t", "question": "q"})
			.insert(ignore_permissions=True)
			.name
		)

	def test_incomplete_creates_draft_with_comment(self):
		rule = self._rule(allow_incomplete_drafts=1)
		row = self._row(rule)
		reading = {
			"title": None,
			"customer": "BRK-2299",
			"notes": None,
			"items": [
				{"item_name": "bolt", "qty": None, "rate": 3},
				{"item_name": "nut", "qty": 2, "rate": None},
			],
		}
		with mock.patch("jarvis.intake.review.raise_request") as rr:
			draft.finish(row, reading)
		rr.assert_not_called()
		state = self._state(row)
		self.assertEqual(state.status, "Needs Review")
		self.assertIsNone(state.approval_request)
		self.assertEqual(state.draft_doctype, PARENT)
		self.assertIn(f"Draft ready: {PARENT} {state.draft_name}", state.summary)
		self.assertIn("field(s) to check)", state.summary)
		comment = frappe.db.get_value(
			"Comment",
			{"reference_doctype": PARENT, "reference_name": state.draft_name, "comment_type": "Comment"},
			"content",
		)
		self.assertIn("Qty, row 1: unreadable", comment)
		self.assertIn("Title: unreadable", comment)
		self.assertIn("Notes: blank", comment)
		self.assertIn("Rate: blank in row 2", comment)
		self.assertNotIn("Rate, row", comment)
		self.assertIn("BRK-2299: not found, closest", comment)
		self.assertEqual(
			frappe.db.count(
				"Comment",
				{"reference_doctype": PARENT, "reference_name": state.draft_name, "comment_type": "Comment"},
			),
			1,
		)

	def test_blank_optional_field_with_a_default_is_not_listed(self):
		# The doctype fills its own default on insert, so there is nothing to check.
		rule = self._rule(
			{
				"fields": ["title", "notes", "urgency"],
				"table": {"fieldname": "items", "columns": ["item_name", "qty"]},
			},
			allow_incomplete_drafts=1,
		)
		row = self._row(rule)
		reading = {
			"title": None,
			"notes": None,
			"urgency": None,
			"items": [{"item_name": "bolt", "qty": 1}],
		}
		draft.finish(row, reading)
		state = self._state(row)
		# Mandatory Title is counted; optional Notes (no default) is listed as blank but not
		# counted; Urgency is not listed.
		self.assertIn("(1 field(s) to check)", state.summary)
		comment = frappe.db.get_value(
			"Comment",
			{"reference_doctype": PARENT, "reference_name": state.draft_name, "comment_type": "Comment"},
			"content",
		)
		self.assertIn("Title: unreadable", comment)
		self.assertIn("Notes: blank", comment)
		self.assertNotIn("Urgency", comment)
		self.assertEqual(frappe.db.get_value(PARENT, state.draft_name, "urgency"), "Medium")

	def test_only_optional_blanks_are_not_fields_to_check(self):
		rule = self._rule(
			{
				"fields": ["title", "notes"],
				"table": {"fieldname": "items", "columns": ["item_name", "qty", "rate"]},
			}
		)
		row = self._row(rule)
		draft.finish(
			row,
			{
				"title": "T",
				"notes": None,
				"items": [
					{"item_name": "a", "qty": 1, "rate": None},
					{"item_name": "b", "qty": 2, "rate": None},
				],
			},
		)
		state = self._state(row)
		self.assertEqual(state.status, "Success")
		self.assertEqual(state.summary, f"Draft ready: {PARENT} {state.draft_name}")
		comment = frappe.db.get_value(
			"Comment",
			{"reference_doctype": PARENT, "reference_name": state.draft_name, "comment_type": "Comment"},
			"content",
		)
		self.assertIn("Notes: blank", comment)
		self.assertIn("Rate: blank in rows 1, 2", comment)

	def test_complete_reading_is_success(self):
		rule = self._rule()
		row = self._row(rule)
		reading = {
			"title": "Sheet <b>1</b>",
			"customer": "acme",
			"notes": "",
			"items": [{"item_name": "bolt", "qty": 4, "rate": 3}],
		}
		draft.finish(row, reading)
		state = self._state(row)
		self.assertEqual(state.status, "Success")
		doc = frappe.get_doc(PARENT, state.draft_name)
		self.assertEqual((doc.customer, len(doc.items), doc.items[0].qty), ("ACME", 1, 4))
		self.assertTrue(
			frappe.db.exists("Notification Log", {"for_user": MAKER, "subject": ["like", "Draft ready:%"]})
		)

	def test_draft_owned_by_uploader_and_source_attached(self):
		rule = self._rule()
		row = self._row(rule)
		draft.finish(
			row,
			{
				"title": "T",
				"customer": None,
				"notes": None,
				"items": [{"item_name": "x", "qty": 1, "rate": 1}],
			},
		)
		state = self._state(row)
		self.assertEqual(frappe.db.get_value(PARENT, state.draft_name, "owner"), MAKER)
		src_url = frappe.db.get_value("File", row.source_file, "file_url")
		self.assertTrue(
			frappe.db.exists(
				"File",
				{"attached_to_doctype": PARENT, "attached_to_name": state.draft_name, "file_url": src_url},
			)
		)
		self.assertEqual(frappe.session.user, "Administrator", "session restored")

	def test_writeback_only_configured_fields(self):
		sheet = frappe.get_doc({"doctype": RECORD, "progress": "new", "other": "keep"}).insert()
		rule = self._rule(
			intake_source="Record",
			intake_folder=None,
			intake_record_doctype=RECORD,
			intake_status_field="progress",
			intake_link_field="draft_link",
		)
		row = self._row(rule, target_docname=sheet.name)
		before = frappe.db.get_value(RECORD, sheet.name, "modified")
		draft.finish(
			row,
			{
				"title": "T",
				"customer": None,
				"notes": None,
				"items": [{"item_name": "x", "qty": 1, "rate": 1}],
			},
		)
		state = self._state(row)
		after = frappe.db.get_value(
			RECORD, sheet.name, ["progress", "draft_link", "other", "modified"], as_dict=True
		)
		self.assertEqual(
			(after.progress, after.draft_link, after.other), ("Success", state.draft_name, "keep")
		)
		self.assertEqual(after.modified, before)

	def test_writeback_skips_unset_and_unknown_fields(self):
		sheet = frappe.get_doc({"doctype": RECORD, "progress": "new"}).insert()
		rule = self._rule(
			intake_source="Record",
			intake_folder=None,
			intake_record_doctype=RECORD,
			intake_status_field="progress",
			intake_link_field=None,
		)
		row = self._row(rule, target_docname=sheet.name)
		draft.finish(
			row,
			{
				"title": "T",
				"customer": None,
				"notes": None,
				"items": [{"item_name": "x", "qty": 1, "rate": 1}],
			},
		)
		self.assertEqual(
			frappe.db.get_value(RECORD, sheet.name, ["progress", "draft_link"], as_dict=True),
			{"progress": "Success", "draft_link": None},
		)

	def test_no_create_permission_fails(self):
		rule = self._rule()
		row = self._row(rule, uploader=READER_ONLY)
		draft.finish(
			row,
			{
				"title": "T",
				"customer": None,
				"notes": None,
				"items": [{"item_name": "x", "qty": 1, "rate": 1}],
			},
		)
		state = self._state(row)
		self.assertEqual(state.status, "Failed")
		self.assertEqual(state.summary, f"You can't create {PARENT}")
		self.assertFalse(frappe.db.count(PARENT))

	def _portal_rule(self):
		"""A Customer rule that names portal_users: saved before the spec refused it (the
		stored JSON is written around validation)."""
		rule = self._rule(
			{"fields": ["customer_name"]},
			intake_target_doctype="Customer",
			allow_incomplete_drafts=1,
		)
		rule.db_set(
			"intake_spec",
			json.dumps(
				{
					"fields": ["customer_name"],
					"table": {"fieldname": "portal_users", "columns": ["user"]},
				}
			),
		)
		return rule

	def test_stored_spec_with_portal_users_is_refused_at_create(self):
		rule = self._portal_rule()
		row = self._row(rule, uploader="Administrator", target_doctype="Customer")
		reading = {"customer_name": "Acme Portal", "portal_users": [{"user": "Administrator"}]}
		with self.assertRaises(draft.DraftFailed):
			draft.create(row, reading, allow_missing=True)
		state = self._state(row)
		self.assertEqual(state.status, "Failed")
		self.assertEqual(state.summary, guards.TARGET_REFUSED_SUMMARY)
		self.assertFalse(frappe.db.exists("Customer", {"customer_name": "Acme Portal"}))

	def test_review_approval_refuses_a_stored_spec_with_portal_users(self):
		rule = self._portal_rule()
		row = self._row(rule, uploader="Administrator", target_doctype="Customer")
		reading = {"customer_name": "Acme Portal", "portal_users": [{"user": "Administrator"}]}
		with self.assertRaises(draft.DraftFailed):
			draft.create(row, reading, allow_missing=False, keep_row=True, tell_uploader=False)
		# keep_row: the row is untouched so the request stays open
		self.assertEqual(self._state(row).status, "Running")
		self.assertFalse(frappe.db.exists("Customer", {"customer_name": "Acme Portal"}))

	def test_create_refuses_a_target_that_became_refused(self):
		rule = self._rule()
		row = self._row(rule)
		with mock.patch.object(guards, "refused_doctype", return_value=True):
			with self.assertRaises(draft.DraftFailed):
				draft.create(row, {"title": "T"}, allow_missing=True)
		self.assertEqual(self._state(row).summary, guards.TARGET_REFUSED_SUMMARY)
		self.assertFalse(frappe.db.count(PARENT))

	def test_create_rechecks_the_uploader_may_create(self):
		rule = self._rule()
		row = self._row(rule, uploader=READER_ONLY)
		with self.assertRaises(draft.DraftFailed):
			draft.create(row, {"title": "T"}, allow_missing=True)
		self.assertEqual(self._state(row).summary, f"You can't create {PARENT}")

	def _insert_raises(self, error):
		real_insert = frappe.model.document.Document.insert

		def insert(doc, *args, **kwargs):
			if doc.doctype == PARENT:
				raise error
			return real_insert(doc, *args, **kwargs)

		return mock.patch("frappe.model.document.Document.insert", insert)

	def test_validation_error_is_failed_and_retryable(self):
		row = self._row(self._rule())
		with self._insert_raises(frappe.ValidationError("<b>Total</b> must be <i>positive</i>")):
			draft.finish(row, self._simple_reading())
		state = self._state(row)
		self.assertEqual(state.status, "Failed")
		# The target's own validation text is user-facing by design; its HTML is stripped.
		self.assertEqual(state.summary, "The draft could not be saved: Total must be positive")
		self.assertFalse(frappe.db.count(PARENT))

	def test_unexpected_error_text_stays_off_the_uploader_summary(self):
		row = self._row(self._rule())
		boom = RuntimeError("/home/secret/app.py: SELECT password FROM tabUser")
		with self._insert_raises(boom):
			draft.finish(row, self._simple_reading())
		state = self._state(row)
		self.assertEqual((state.status, state.summary), ("Failed", "The draft could not be saved."))
		self.assertIn("SELECT password", state.detail)  # managers only

	def test_invalid_uploader_fails(self):
		rule = self._rule()
		row = self._row(rule)
		with mock.patch("jarvis.permissions.is_valid_unattended_owner", return_value=False):
			draft.finish(row, {"title": "T"})
		state = self._state(row)
		self.assertEqual(state.status, "Failed")
		self.assertIn("can't be used for unattended work", state.summary)

	def test_defaults_fill_only_null_reads(self):
		rule = self._rule(
			spec_data={
				"fields": ["title", "priority"],
				"table": None,
				"match": [],
				"defaults": {"priority": "Low", "title": "Fallback"},
			}
		)
		row = self._row(rule)
		draft.finish(row, {"title": None, "priority": "High"})
		state = self._state(row)
		doc = frappe.get_doc(PARENT, state.draft_name)
		self.assertEqual((doc.title, doc.priority, state.status), ("Fallback", "High", "Success"))

	# ---- fix round 1 ----------------------------------------------------------
	def _simple_reading(self, **over):
		reading = {
			"title": "T",
			"customer": None,
			"notes": None,
			"items": [{"item_name": "x", "qty": 1, "rate": 1}],
		}
		reading.update(over)
		return reading

	def test_retry_after_post_insert_failure_makes_no_second_draft(self):
		row = self._row(self._rule())
		with mock.patch("jarvis.intake.draft._ignored_blanks", side_effect=RuntimeError("boom")):
			with self.assertRaises(RuntimeError):
				draft.finish(row, self._simple_reading())
		self.assertEqual(frappe.db.count(PARENT), 1)
		self.assertTrue(frappe.db.get_value(ACTIVITY, row.name, "draft_name"))
		draft.finish(row, self._simple_reading())
		self.assertEqual(frappe.db.count(PARENT), 1)
		state = self._state(row)
		self.assertEqual(state.status, "Success")
		self.assertIn(state.draft_name, state.summary)

	def test_failing_comment_or_attach_still_links_the_draft(self):
		row = self._row(self._rule(allow_incomplete_drafts=1))
		with (
			mock.patch("frappe.model.document.Document.add_comment", side_effect=RuntimeError("c")),
			mock.patch("jarvis.intake.draft.attach_file_to_doc", side_effect=RuntimeError("a")),
			mock.patch("jarvis.intake.draft._write_back", side_effect=RuntimeError("w")),
		):
			draft.finish(row, self._simple_reading(title=None))
		state = self._state(row)
		self.assertEqual(state.status, "Needs Review")
		self.assertTrue(state.draft_name)

	def test_unparseable_number_is_missing_not_zero(self):
		reading = self._simple_reading(items=[{"item_name": "x", "qty": "abc", "rate": 1}])
		rule = self._rule()
		row = self._row(rule)
		with mock.patch("jarvis.intake.review.raise_request", return_value=self._approval()) as rr:
			draft.finish(row, reading)
		missing = rr.call_args.args[2]
		self.assertEqual(
			[(m["field"], m["row"], m["reason"]) for m in missing],
			[("qty", 1, "Qty, row 1: not a number")],
		)
		self.assertFalse(frappe.db.count(PARENT))
		frappe.db.set_value(TRIGGER, rule.name, "allow_incomplete_drafts", 1)
		row2 = self._row(rule)
		draft.finish(row2, reading)
		state = self._state(row2)
		self.assertEqual(state.status, "Needs Review")
		item = frappe.get_doc(PARENT, state.draft_name).items[0]
		self.assertFalse(item.qty)
		comment = frappe.db.get_value(
			"Comment", {"reference_name": state.draft_name, "comment_type": "Comment"}, "content"
		)
		self.assertIn("Qty, row 1: not a number", comment)

	def test_number_and_date_normalising(self):
		values, unresolved = self._resolve(
			MAKER, {"items": [{"item_name": "a", "qty": "1,200.50", "rate": "\u20b91,000"}]}, fields=["title"]
		)
		self.assertEqual((values["items"][0]["qty"], values["items"][0]["rate"]), (1200.5, 1000))
		self.assertEqual(unresolved, [])

	def test_non_scalar_value_is_blank(self):
		values, unresolved = self._resolve(MAKER, {"title": ["a", "b"], "notes": {"x": 1}})
		self.assertEqual((values["title"], values["notes"]), (None, None))
		self.assertEqual({u["field"] for u in unresolved}, {"title", "notes"})

	def test_duplicate_entry_ends_failed_cleanly(self):
		row = self._row(self._rule())
		real_insert = frappe.model.document.Document.insert

		def insert(doc, *args, **kwargs):
			if doc.doctype == PARENT:
				raise frappe.DuplicateEntryError(PARENT, "x", None)
			return real_insert(doc, *args, **kwargs)

		with mock.patch("frappe.model.document.Document.insert", insert):
			draft.finish(row, self._simple_reading())
		state = self._state(row)
		self.assertEqual(state.status, "Failed")
		self.assertEqual(state.summary, "The draft could not be saved.")
		self.assertFalse(frappe.db.count(PARENT))
		self.assertEqual(frappe.session.user, "Administrator")

	def test_repeated_unresolved_value_is_looked_up_once(self):
		rows = [{"item_name": str(i), "qty": 1, "supplier": "NOPE-1"} for i in range(30)]
		with mock.patch("jarvis.intake.draft._readable_names", wraps=draft._readable_names) as spy:
			values, unresolved = self._resolve(MAKER, {"items": rows})
		self.assertEqual(len(unresolved), 30)
		self.assertEqual(spy.call_count, 2)  # exact name, then close names

	def test_failed_row_writes_status_back_but_not_the_link(self):
		sheet = frappe.get_doc({"doctype": RECORD, "progress": "new", "draft_link": "keep"}).insert()
		rule = self._rule(
			intake_source="Record",
			intake_folder=None,
			intake_record_doctype=RECORD,
			intake_status_field="progress",
			intake_link_field="draft_link",
		)
		row = self._row(rule, uploader=READER_ONLY, target_docname=sheet.name)
		draft.finish(row, self._simple_reading())
		self.assertEqual(self._state(row).status, "Failed")
		self.assertEqual(
			frappe.db.get_value(RECORD, sheet.name, ["progress", "draft_link"], as_dict=True),
			{"progress": "Failed", "draft_link": "keep"},
		)
		self.assertEqual(frappe.session.user, "Administrator", "session restored after DraftFailed")

	def test_detail_is_the_short_reason(self):
		row = self._row(self._rule())
		with self._insert_raises(frappe.ValidationError("x" * 300)):
			draft.finish(row, self._simple_reading())
		detail = self._state(row).detail
		self.assertLessEqual(len(detail), 140)
		self.assertNotIn("Traceback", detail)

	def test_clean_dates(self):
		date = frappe._dict(fieldtype="Date")
		self.assertEqual(draft._clean(date, "2026-11-03"), ("2026-11-03", None))
		self.assertEqual(draft._clean(date, "not a date"), (None, "not a date"))
		self.assertEqual(draft._clean(frappe._dict(fieldtype="Datetime"), "31/31/2026"), (None, "not a date"))
		self.assertEqual(draft._clean(frappe._dict(fieldtype="Int"), "2.5"), (None, "not a number"))

	def test_clean_select_and_check(self):
		select = frappe._dict(fieldtype="Select", options="\nOpen\nClosed")
		self.assertEqual(draft._clean(select, "Open"), ("Open", None))
		self.assertEqual(draft._clean(select, "Pending"), (None, "not an option"))
		self.assertEqual(draft._clean(select, ""), (None, None))
		check = frappe._dict(fieldtype="Check")
		for given, want in ((1, 1), (0, 0), (True, 1), (False, 0), ("1", 1), ("true", 1), ("False", 0)):
			self.assertEqual(draft._clean(check, given), (want, None), given)
		for bad in ("maybe", 2, "yes", 0.5):
			self.assertEqual(draft._clean(check, bad), (None, "not a yes/no value"), bad)

	def test_off_list_select_value_no_longer_fails_the_insert(self):
		row = self._row(self._rule(spec_data={"fields": ["title", "priority"], "table": None, "match": []}))
		draft.finish(row, {"title": "T", "priority": "Whenever"})
		got = self._state(row)
		self.assertEqual(got.status, "Success")
		self.assertIn("field(s) to check", got.summary)
		self.assertNotEqual(frappe.db.get_value(got.draft_doctype, got.draft_name, "priority"), "Whenever")

	def _site(self, number_format="#,###.##", date_format="yyyy-mm-dd"):
		"""Pretend the site has these System Settings (no global state is written)."""
		settings = {"number_format": number_format, "date_format": date_format}
		return mock.patch("frappe.get_system_settings", side_effect=settings.get)

	def _num(self, text, number_format="#,###.##", fieldtype="Float"):
		with self._site(number_format):
			return draft._clean(frappe._dict(fieldtype=fieldtype), text)

	def test_numbers_follow_the_site_format(self):
		bad = (None, "not a number")
		self.assertEqual(self._num("1,200.50"), (1200.5, None))
		self.assertEqual(self._num("1.200,50"), bad)
		self.assertEqual(self._num("1,5"), bad)
		self.assertEqual(self._num("1,20"), bad)
		self.assertEqual(self._num("1.200"), (1.2, None))  # a valid dot-decimal number
		self.assertEqual(self._num("1200.5"), (1200.5, None))
		self.assertEqual(self._num("-\u20b91,200"), (-1200, None))
		self.assertEqual(self._num("Rs. 15"), (15, None))
		self.assertEqual(self._num("1,2000"), bad)
		self.assertEqual(self._num("12abc"), bad)
		self.assertEqual(self._num(1200.5), (1200.5, None))
		self.assertEqual(self._num("1.200,50", "#.###,##"), (1200.5, None))
		self.assertEqual(self._num("1,5", "#.###,##"), (1.5, None))
		self.assertEqual(self._num("1,200.50", "#.###,##"), bad)
		self.assertEqual(self._num("1,20,000.50", "#,##,###.##"), (120000.5, None))
		self.assertEqual(self._num("120,000.50", "#,##,###.##"), bad)
		self.assertEqual(self._num("1 200,5", "# ###,##"), (1200.5, None))

	def test_whole_number_formats_take_integers_only(self):
		bad = (None, "not a number")
		self.assertEqual(self._num("1.2345", "#.###"), bad)
		self.assertEqual(self._num("1,2345", "#,###"), bad)
		self.assertEqual(self._num("1.234", "#.###"), (1234, None))
		self.assertEqual(self._num("1,234", "#,###"), (1234, None))
		self.assertEqual(self._num("1234", "#,###"), (1234, None))

	def test_dates_follow_iso_or_the_site_format(self):
		date = frappe._dict(fieldtype="Date")
		with self._site(date_format="dd-mm-yyyy"):
			self.assertEqual(draft._clean(date, "2026-11-03"), ("2026-11-03", None))
			self.assertEqual(draft._clean(date, "03-11-2026"), ("2026-11-03", None))
			self.assertEqual(draft._clean(date, "03/11/2026"), (None, "not a date"))
			self.assertEqual(draft._clean(date, "11-03-26"), (None, "not a date"))
			dt = frappe._dict(fieldtype="Datetime")
			self.assertEqual(draft._clean(dt, "2026-11-03 10:30:00"), ("2026-11-03 10:30:00", None))
			self.assertEqual(draft._clean(dt, "03-11-2026 10:30"), ("2026-11-03 10:30:00", None))
		with self._site(date_format="mm/dd/yyyy"):
			self.assertEqual(draft._clean(date, "03/11/2026"), ("2026-03-11", None))

	def test_prompt_asks_for_plain_numbers_and_iso_dates(self):
		from jarvis.intake import reader

		with self._site(date_format="dd-mm-yyyy"):
			prompt = reader.build_prompt(self._spec())
		self.assertIn("plain JSON numbers", prompt)
		self.assertIn("YYYY-MM-DD", prompt)
		self.assertIn("dd-mm-yyyy", prompt)

	def test_resumed_draft_does_not_attach_twice(self):
		row = self._row(self._rule())
		draft.finish(row, self._simple_reading())
		with mock.patch("jarvis.intake.draft.attach_file_to_doc") as attach:
			draft.finish(row, self._simple_reading())
		attach.assert_not_called()

	def test_failed_write_back_does_not_hide_the_failure(self):
		row = self._row(self._rule(), uploader=READER_ONLY)
		with mock.patch("jarvis.intake.draft._write_back", side_effect=RuntimeError("w")):
			draft.finish(row, self._simple_reading())
		self.assertEqual(self._state(row).status, "Failed")

	# ---- review fixes ------------------------------------------------------------
	def test_number_parsing_works_without_the_frappe_16_module(self):
		"""Frappe 15 has no frappe.utils.number_format and its own get_number_format_info
		answers (decimal, thousands, precision): the fallback must give the same answers."""
		import sys

		v15 = {
			"#,###.##": (".", ",", 2),
			"#.###,##": (",", ".", 2),
			"#,##,###.##": (".", ",", 2),
		}
		for fmt, text, expected in (
			("#,###.##", "1,200.50", 1200.5),
			("#.###,##", "1.200,50", 1200.5),
			("#,##,###.##", "12,34,567.8", 1234567.8),
		):
			with self.subTest(fmt=fmt):
				self.assertEqual(self._num(text, fmt), (expected, None))
				with (
					mock.patch.dict(sys.modules, {"frappe.utils.number_format": None}),
					mock.patch("frappe.utils.get_number_format_info", side_effect=v15.get),
				):
					self.assertEqual(self._num(text, fmt), (expected, None))
					self.assertEqual(draft._separators("#.###,##"), (".", ","))

	def test_other_field_types_are_validated_not_left_to_fail_the_insert(self):
		def clean(fieldtype, value, **df):
			return draft._clean(frappe._dict(fieldtype=fieldtype, **df), value)

		self.assertEqual(clean("Data", "x" * 141), (None, "too long"))
		self.assertEqual(clean("Data", "x" * 20, length=10), (None, "too long"))
		self.assertEqual(clean("Data", "ok"), ("ok", None))
		self.assertEqual(clean("Data", "nope", options="Email"), (None, "not an email address"))
		self.assertEqual(clean("Data", "a@b.com", options="Email"), ("a@b.com", None))
		self.assertEqual(clean("Data", "abc", options="Phone"), (None, "not a phone number"))
		self.assertEqual(clean("Data", "+91 98765 43210", options="Phone")[1], None)
		self.assertEqual(clean("Data", "not a url", options="URL"), (None, "not a URL"))
		self.assertEqual(clean("Data", "https://example.com/x", options="URL")[1], None)
		self.assertEqual(clean("Time", "9:05"), ("09:05:00", None))
		self.assertEqual(clean("Time", "25:00"), (None, "not a time"))
		self.assertEqual(clean("Time", "noon"), (None, "not a time"))
		self.assertEqual(clean("Duration", 90), (90, None))
		self.assertEqual(clean("Duration", "1h 30m"), (5400, None))
		self.assertEqual(clean("Duration", "-5"), (None, "not a duration"))
		self.assertEqual(clean("Rating", 4, options="5"), (0.8, None))
		self.assertEqual(clean("Rating", 7, options="5"), (None, "not a rating"))
		self.assertEqual(clean("Rating", "great"), (None, "not a rating"))

	def test_a_bad_value_is_blanked_and_listed_and_the_draft_still_saves(self):
		rule = self._rule(allow_incomplete_drafts=1)
		row = self._row(rule)
		# title is Data (140): a 200 character read is blanked, the other values survive.
		draft.finish(row, self._simple_reading(title="t" * 200, notes="keep me"))
		state = self._state(row)
		self.assertEqual(state.status, "Needs Review")
		doc = frappe.get_doc(state.draft_doctype, state.draft_name)
		self.assertEqual(doc.notes, "keep me")
		comment = frappe.db.get_value("Comment", {"reference_name": doc.name}, "content")
		self.assertIn("too long", comment)

	def test_iso_datetimes_with_zone_are_accepted(self):
		with self._site():
			dt = frappe._dict(fieldtype="Datetime")
			value, reason = draft._clean(dt, "2026-11-03T10:30:00Z")
			self.assertIsNone(reason)
			self.assertRegex(value, r"^2026-11-0[34] \d\d:\d\d:\d\d$")
			self.assertIsNone(draft._clean(dt, "2026-11-03T10:30:00+05:30")[1])
			self.assertEqual(
				draft._clean(frappe._dict(fieldtype="Date"), "2026-11-03T23:30:00Z"), ("2026-11-03", None)
			)

	def test_all_blank_child_rows_are_dropped(self):
		s = self._spec()
		values = draft.merge_values(
			s,
			{
				"title": "T",
				"items": [
					{"item_name": "bolt", "qty": 1, "rate": 2},
					{"item_name": None, "qty": "", "rate": None},
					{"item_name": " ", "qty": None, "rate": None},
				],
			},
		)
		self.assertEqual(len(values["items"]), 1)

	def test_strict_mode_honours_mandatory_depends_on(self):
		s = self._spec()

		def depends(df, values):
			return df.fieldname == "notes" and values.get("title") == "needs notes"

		with mock.patch.object(intake_spec_module, "depends_mandatory", side_effect=depends):
			missing = draft.missing_fields(s, {"title": "needs notes", "items": []}, [])
			self.assertIn("notes", [m["field"] for m in missing])
			missing = draft.missing_fields(s, {"title": "other", "items": []}, [])
			self.assertNotIn("notes", [m["field"] for m in missing])

	def test_required_fetched_field_is_not_missing_once_its_source_is_read(self):
		s = self._spec()
		D = frappe._dict
		meta = D(
			fields=[],
			get_field=lambda f: D(fetch_from="item_code.item_name") if f == "item_name" else D(),
		)
		with (
			mock.patch.object(intake_spec_module, "mandatory_fields", return_value=([], ["item_name"])),
			mock.patch.object(intake_spec_module, "_child_doctype", return_value="Row"),
			mock.patch("frappe.get_meta", return_value=meta),
		):
			rows = [{"item_code": "BOLT"}, {"item_code": ""}]
			missing = draft.missing_fields(s, {"items": rows}, [])
		self.assertEqual([(m["field"], m["row"]) for m in missing], [("item_name", 2)])

	def test_truncated_file_goes_to_review_in_strict_mode_and_the_reviewer_is_told(self):
		rule = self._rule()
		row = self._row(rule)
		reading = self._simple_reading(_note="Read 10 of 14 pages")
		with mock.patch("jarvis.intake.review.raise_request", return_value=self._approval()) as rr:
			draft.finish(row, reading)
		missing = rr.call_args.args[2]
		pages = [m for m in missing if m["field"] == draft.PAGES_FIELD]
		self.assertEqual([m["reason"] for m in pages], ["Only 10 of 14 pages read"])
		self.assertEqual(self._state(row).status, "Needs Review")
		self.review_waiting.assert_called_once()
		self.assertEqual(self.review_waiting.call_args.args[1], len(missing))

	def test_truncated_file_in_incomplete_mode_notes_it_on_the_draft_comment_and_the_bell(self):
		rule = self._rule(allow_incomplete_drafts=1)
		row = self._row(rule)
		draft.finish(row, self._simple_reading(_note="Read 10 of 14 pages"))
		state = self._state(row)
		self.assertIn("Read 10 of 14 pages", state.summary)
		comment = frappe.db.get_value("Comment", {"reference_name": state.draft_name}, "content")
		self.assertIn("Read 10 of 14 pages", comment)
		bell = frappe.db.get_value(
			"Notification Log",
			{"for_user": MAKER, "document_name": state.draft_name},
			"subject",
		)
		self.assertIn("Read 10 of 14 pages", bell)

	def test_create_can_refuse_without_touching_the_row_or_the_uploader(self):
		"""A reviewer's approval that fails insert keeps the request open: no Failed row, no bell."""
		rule = self._rule()
		row = self._row(rule, uploader=READER_ONLY)
		before = frappe.db.count("Notification Log", {"for_user": READER_ONLY})
		with self.assertRaises(draft.DraftFailed) as cm:
			draft.create(row, {"title": "T", "items": []}, allow_missing=False, keep_row=True)
		self.assertIn("You can't create", str(cm.exception))
		self.assertEqual(self._state(row).status, "Running")
		self.assertEqual(frappe.db.count("Notification Log", {"for_user": READER_ONLY}), before)

	def test_tell_uploader_false_sends_no_failed_bell(self):
		rule = self._rule()
		row = self._row(rule, uploader=READER_ONLY)
		before = frappe.db.count("Notification Log", {"for_user": READER_ONLY})
		with self.assertRaises(draft.DraftFailed):
			draft.create(row, {"title": "T", "items": []}, allow_missing=False, tell_uploader=False)
		self.assertEqual(self._state(row).status, "Failed")
		self.assertEqual(frappe.db.count("Notification Log", {"for_user": READER_ONLY}), before)
		# The default still tells them.
		row2 = self._row(rule, uploader=READER_ONLY)
		with self.assertRaises(draft.DraftFailed):
			draft.create(row2, {"title": "T", "items": []}, allow_missing=False)
		self.assertEqual(frappe.db.count("Notification Log", {"for_user": READER_ONLY}), before + 1)

	def test_strict_create_does_not_ignore_mandatory(self):
		"""allow_missing=False must reach insert as ignore_mandatory=False: a missing title fails."""
		rule = self._rule()
		row = self._row(rule)
		with self.assertRaises(draft.DraftFailed):
			draft.create(row, {"title": None, "items": []}, allow_missing=False)
		self.assertEqual(self._state(row).status, "Failed")
		self.assertIn("could not be saved", self._state(row).summary)

	def test_attach_marks_the_copy_so_capture_ignores_it(self):
		seen = []

		def attach(*a, **kw):
			seen.append(frappe.flags.get("jarvis_intake_attach"))
			return {}

		row = self._row(self._rule())
		with mock.patch("jarvis.intake.draft.attach_file_to_doc", side_effect=attach):
			draft.finish(row, self._simple_reading())
		self.assertEqual(seen, [True])
		self.assertFalse(frappe.flags.get("jarvis_intake_attach"))

	def test_write_back_works_when_the_uploader_cannot_write_the_record(self):
		sheet = frappe.get_doc({"doctype": RECORD, "progress": "new"}).insert()
		rule = self._rule(
			intake_source="Record",
			intake_folder=None,
			intake_record_doctype=RECORD,
			intake_status_field="progress",
		)
		# MAKER has no right on the sheet doctype at all; the system write still lands.
		row = self._row(rule, target_docname=sheet.name)
		draft.finish(row, self._simple_reading())
		self.assertEqual(frappe.db.get_value(RECORD, sheet.name, "progress"), "Success")

	def test_write_back_leaves_a_submitted_record_alone_with_a_detail_line_and_no_error_log(self):
		sheet = frappe.get_doc({"doctype": RECORD, "progress": "new"}).insert()
		frappe.db.set_value(RECORD, sheet.name, "docstatus", 1, update_modified=False)
		rule = self._rule(
			intake_source="Record",
			intake_folder=None,
			intake_record_doctype=RECORD,
			intake_status_field="progress",
		)
		row = self._row(rule, target_docname=sheet.name)
		with mock.patch("frappe.log_error") as log:
			draft.finish(row, self._simple_reading())
		self.assertEqual(frappe.db.get_value(RECORD, sheet.name, "progress"), "new")
		log.assert_not_called()  # a rule on submitted records is a normal setup, not a fault
		state = self._state(row)
		self.assertIn(f"{RECORD} {sheet.name} is submitted", state.detail)
		self.assertNotIn("Status not written back", state.summary or "")

	def test_write_back_with_no_field_configured_leaves_the_record_and_the_row_alone(self):
		sheet = frappe.get_doc({"doctype": RECORD, "progress": "new"}).insert()
		frappe.db.set_value(RECORD, sheet.name, "docstatus", 1, update_modified=False)
		rule = self._rule(
			intake_source="Record",
			intake_folder=None,
			intake_record_doctype=RECORD,
		)
		row = self._row(rule, target_docname=sheet.name)
		with mock.patch("frappe.log_error") as log:
			draft.finish(row, self._simple_reading())
		log.assert_not_called()
		self.assertEqual(frappe.db.get_value(RECORD, sheet.name, "progress"), "new")
		self.assertFalse(self._state(row).detail)

	def test_the_draft_belongs_to_the_uploader(self):
		rule = self._rule()
		row = self._row(rule, uploader=MAKER)
		draft.finish(row, self._simple_reading())
		self.assertEqual(frappe.db.get_value(PARENT, self._state(row).draft_name, "owner"), MAKER)

	def _reading_row(self, reading):
		# One rule per test: a second enabled rule for the same folder and target is refused.
		if not getattr(self, "_total_rule", None):
			self._total_rule = self._rule(
				{"fields": ["title", "grand_total"], "table": None, "match": []},
			)
		return self._row(self._total_rule, reading_json=json.dumps(reading))

	# ---- taxes -----------------------------------------------------------------
	def test_erpnext_fills_its_missing_values_before_insert(self):
		doc = _FakeTaxDoc()
		draft._fill_taxes(doc)
		doc.set_missing_values.assert_called_once_with()

	def test_taxes_left_alone_when_rows_exist_or_not_erpnext(self):
		rows = _FakeTaxDoc(taxes=[{"account_head": "x"}])
		draft._fill_taxes(rows)
		rows.set_missing_values.assert_not_called()
		# A target without ERPNext's set_missing_values (this site's own test doctype) is untouched.
		draft._fill_taxes(_FakeTaxDoc(erpnext=False))
		draft._fill_taxes(frappe.get_doc({"doctype": PARENT, "title": "T"}))

	def test_insert_fills_taxes_before_it_saves(self):
		row = self._reading_row({"title": "T"})

		def fill(doc):
			doc.notes = "filled before insert"

		with mock.patch("jarvis.intake.draft._fill_taxes", side_effect=fill):
			draft.finish(row, {"title": "T", "grand_total": None})
		self.assertEqual(
			frappe.db.get_value(PARENT, self._state(row).draft_name, "notes"), "filled before insert"
		)

	# ---- total check -----------------------------------------------------------
	def _finish_with_total(self, made, read):
		row = self._reading_row({"title": "T", "grand_total": made, "_document_total": read})
		draft.finish(row, {"title": "T", "grand_total": made})
		return row

	def test_total_mismatch_is_a_warning_not_a_review_status(self):
		row = self._finish_with_total(6716.10, 7925.00)
		state = self._state(row)
		# "Needs Review" with no approval request could never be cleared.
		self.assertEqual(state.status, "Success")
		self.assertEqual(
			state.summary,
			f"Draft ready: {PARENT} {state.draft_name}. Total differs: invoice 7,925.00, draft 6,716.10",
		)
		self.assertFalse(state.approval_request)
		comment = frappe.db.get_value(
			"Comment", {"reference_doctype": PARENT, "reference_name": state.draft_name}, "content"
		)
		self.assertIn("Total differs: invoice 7,925.00, draft 6,716.10", comment)

	def _summary(self, made, read):
		return self._state(self._finish_with_total(made, read)).summary

	def test_total_within_tolerance_unread_or_uncomputed_adds_no_warning(self):
		for made, read in ((7900.00, 7925.00), (100.00, None), (10.00, 10.90), (0, 500.00), (100.00, "n/a")):
			self.assertNotIn("Total differs", self._summary(made, read), (made, read))
		self.assertIn("Total differs", self._summary(10.00, 11.50))

	def test_total_read_as_text_is_parsed_with_the_site_number_format(self):
		self.assertIn("invoice 7,925.00", self._summary(6716.10, "7,925.00"))
		self.assertNotIn("Total differs", self._summary(7925.00, "7,925.00"))

	def test_rounded_total_within_tolerance_counts_as_a_match(self):
		meta = frappe._dict(get_field=lambda name: frappe._dict(fieldname=name))
		# Read 1,002.00, tolerance 5.01: grand_total 1,010.00 alone would differ, the rounded
		# total 1,000.00 matches, so there is no warning; once neither matches there is one.
		values = {"grand_total": 1010.00, "rounded_total": 1000.00}
		# SimpleNamespace, not frappe._dict: a dict keeps its own .get, so get=... is ignored.
		fake = types.SimpleNamespace(meta=meta, get=values.get)
		row = frappe._dict(reading_json=json.dumps({"_document_total": 1002.00}))
		self.assertEqual(draft._total_mismatch(row, fake), "")
		values["rounded_total"] = 990.00
		self.assertIn("Total differs", draft._total_mismatch(row, fake))

	def test_filled_doc_applies_the_doctype_defaults_before_the_fill(self):
		# ERPNext's fill needs defaults such as the company before insert(); get_doc only
		# applies them inside insert(), so the fill stopped with "Please select a Company".
		doc = draft._filled_doc({"doctype": PARENT, "title": "t"})
		self.assertEqual(doc.urgency, "Medium")
		self.assertEqual(doc.title, "t")

	def test_a_failing_tax_fill_still_saves_the_draft_without_taxes(self):
		row = self._reading_row({"title": "T"})

		def blow_up(doc):
			doc.notes = "half done"
			raise RuntimeError("no company")

		with (
			mock.patch("jarvis.intake.draft._fill_taxes", side_effect=blow_up),
			mock.patch("frappe.log_error") as log,
		):
			draft.finish(row, {"title": "T", "grand_total": None})
		state = self._state(row)
		self.assertEqual(state.status, "Success")
		self.assertFalse(frappe.db.get_value(PARENT, state.draft_name, "notes"))
		self.assertEqual(log.call_args.kwargs["title"], "Jarvis intake: tax fill skipped")

	# ---- reader schema and prompt ------------------------------------------------
	def test_total_is_asked_only_for_a_target_with_grand_total(self):
		with_total = self._spec()
		without = spec.IntakeSpec(target=CUSTOMER, fields=["title"], table=None, match=[], defaults={})
		for s, asked in ((with_total, True), (without, False)):
			data = next(b for b in spec.build_schema(s)["anyOf"] if "error" not in b["properties"])
			self.assertEqual(spec.DOCUMENT_TOTAL in data["properties"], asked)
			self.assertEqual(spec.DOCUMENT_TOTAL in data["required"], asked)
			self.assertEqual(spec.DOCUMENT_TOTAL in reader.build_prompt(s), asked)
		# Never a field the admin picks: the merged values ignore it.
		self.assertNotIn(spec.DOCUMENT_TOTAL, draft.merge_values(with_total, {spec.DOCUMENT_TOTAL: 5}))
