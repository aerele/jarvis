"""OC2: the built-in reader serves only users for whom the report narrows nothing; unknown means no."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe

from jarvis.payment_calendar import compatibility, eligibility, permissions
from jarvis.payment_calendar.errors import ReaderFallback
from jarvis.tests.payment_calendar_fixtures import CalendarFixtures, require_calendar_test_site
from jarvis.tests.payment_calendar_majors import GATE_NO_MASKED_FIELDS, IS_V15, v16_only

COMPANY = "Acme"
RESTRICTION = "erpnext.stock.doctype.company_restriction.company_restriction."
AUDITED_QUERY = RESTRICTION + "get_inherited_permission_query_conditions"
AUDITED_PERMISSION = RESTRICTION + "has_inherited_permission"


def inputs(**overrides):
	"""The inputs of an unrestricted Administrator; each test row changes one."""
	base = {
		"company": COMPANY,
		"scope_reasons": [],
		"user_permissions": {},
		"allowed_companies": None,
		"restriction_configured": False,
		"hooks": {"permission_query_conditions": {}, "has_permission": {}},
		"server_script_queries": frozenset(),
		"audited_sources_ok": True,
		"linked_doctypes": frozenset({"Territory", "Customer Group", "Warehouse", "Cost Center"}),
		"column_match_filters": {},
		"masked_report_fields": False,
		"shared_only": False,
		"ledger_unreadable": False,
	}
	base.update(overrides)
	return base


def permitted_all(doctype, *args, **kwargs):
	"""Every field the reader reads is permitted: a stand-in for the live meta, which parallel
	lanes on the shared site may change."""
	return sorted(eligibility.READER_FIELDS[doctype])


def unrestricted_fields(test):
	"""Make the field gate independent of live site meta (permlevels, masks) for this test case.

	`test.masked` maps a doctype to the fields the patched Meta.get_masked_fields reports. Frappe 15 has
	no such method and the reader does not call it there, so it is patched only where it exists.
	"""
	test.masked = {}
	patches = [("jarvis.payment_calendar.eligibility.get_permitted_fields", {"side_effect": permitted_all})]
	if compatibility.has_native_field_masks():
		patches.append(
			(
				"frappe.model.meta.Meta.get_masked_fields",
				{"autospec": True, "side_effect": lambda meta, *a, **k: test.masked.get(meta.name, [])},
			)
		)
	for target, kwargs in patches:
		patcher = patch(target, **kwargs)
		patcher.start()
		test.addCleanup(patcher.stop)


class TestIneligibilityReasons(TestCase):
	"""The pure rule table, one subtest per row."""

	def test_rule_table(self):
		rows = [
			("unrestricted administrator", {}, []),
			("incomplete scope", {"scope_reasons": ["restricted_obligations"]}, ["incomplete_scope"]),
			(
				"permission on a linked doctype",
				{"user_permissions": {"Territory": [{}]}},
				["user_permission"],
			),
			(
				"permission on Warehouse, linked from Sales Invoice",
				{"user_permissions": {"Warehouse": [{}]}},
				["user_permission"],
			),
			("permission on an unlinked doctype", {"user_permissions": {"Brand": [{}]}}, []),
			(
				"Company permission allowing the company",
				{"user_permissions": {"Company": [{}]}, "allowed_companies": {COMPANY, "Other"}},
				[],
			),
			(
				"Company permission scoped to Sales Invoice",
				{
					"user_permissions": {"Company": [{"applicable_for": "Sales Invoice"}]},
					"allowed_companies": {COMPANY},
				},
				["scoped_company_permission"],
			),
			(
				"global Company permission with report column filters",
				{
					"user_permissions": {"Company": [{"applicable_for": ""}]},
					"allowed_companies": {COMPANY},
					"column_match_filters": {"Account": [{"Company": [COMPANY]}]},
				},
				["column_filter"],
			),
			(
				"Company permission allowing only another company",
				{"user_permissions": {"Company": [{}]}, "allowed_companies": {"Other"}},
				["company_permission"],
			),
			(
				"Company permission with no allowed company",
				{"user_permissions": {"Company": [{}]}, "allowed_companies": set()},
				["company_permission"],
			),
			(
				"Company permission allowing the company and a restriction",
				{
					"user_permissions": {"Company": [{}]},
					"allowed_companies": {COMPANY},
					"restriction_configured": True,
				},
				["company_restriction"],
			),
			("restriction with no Company permission", {"restriction_configured": True}, []),
			(
				"server script permission query on a guarded doctype",
				{"server_script_queries": frozenset({"Sales Invoice"})},
				["permission_hook"],
			),
			(
				"server script permission query on the wildcard guard",
				{"server_script_queries": frozenset({"*"})},
				["permission_hook"],
			),
			(
				"server script permission query on an unrelated doctype",
				{"server_script_queries": frozenset({"ToDo"})},
				[],
			),
			(
				"unaudited query hook on Sales Invoice",
				{"hooks": {"permission_query_conditions": {"Sales Invoice": ["app.hooks.narrow"]}}},
				["permission_hook"],
			),
			(
				"unaudited query hook given as a string",
				{"hooks": {"permission_query_conditions": {"Sales Invoice": "app.hooks.narrow"}}},
				["permission_hook"],
			),
			(
				"unaudited has_permission hook on Employee (I1: rows pass visible_names)",
				{"hooks": {"has_permission": {"Employee": ["app.hooks.narrow"]}}},
				[],
			),
			(
				"unaudited wildcard has_permission hook (I1: rows pass visible_names)",
				{"hooks": {"has_permission": {"*": ["app.hooks.narrow"]}}},
				[],
			),
			(
				"unaudited wildcard query hook",
				{"hooks": {"permission_query_conditions": {"*": ["app.hooks.narrow"]}}},
				["permission_hook"],
			),
			(
				"unaudited hook next to the audited one",
				{
					"hooks": {
						"permission_query_conditions": {"*": [AUDITED_QUERY, "app.hooks.narrow"]},
					}
				},
				["permission_hook"],
			),
			(
				"audited wildcard hooks with audited sources",
				{
					"hooks": {
						"permission_query_conditions": {"*": [AUDITED_QUERY]},
						"has_permission": {"*": [AUDITED_PERMISSION]},
					}
				},
				[],
			),
			(
				"audited hooks with unaudited sources",
				{
					"hooks": {"permission_query_conditions": {"*": [AUDITED_QUERY]}},
					"audited_sources_ok": False,
				},
				["permission_hook"],
			),
			(
				"audited query function registered as the has_permission kind",
				{"hooks": {"has_permission": {"*": [AUDITED_QUERY]}}},
				[],
			),
			(
				"audited has_permission hooks with unaudited sources",
				{"hooks": {"has_permission": {"*": [AUDITED_PERMISSION]}}, "audited_sources_ok": False},
				[],
			),
			(
				"audited has_permission function registered as the query kind",
				{"hooks": {"permission_query_conditions": {"*": [AUDITED_PERMISSION]}}},
				["permission_hook"],
			),
			(
				"unaudited hook on an unguarded doctype",
				{"hooks": {"has_permission": {"ToDo": ["app.hooks.narrow"]}}},
				[],
			),
			(
				"has_permission hook of an unknown shape",
				{"hooks": {"has_permission": {"Customer": [1]}}},
				[],
			),
			(
				"query hook of an unknown shape",
				{"hooks": {"permission_query_conditions": {"Customer": [1]}}},
				["permission_hook"],
			),
			("hooks of an unknown shape", {"hooks": None}, ["permission_hook"]),
			("column match filters", {"column_match_filters": {"Territory": ["x"]}}, ["column_filter"]),
			("masked or restricted reader fields", {"masked_report_fields": True}, ["column_filter"]),
			(
				"several reasons are sorted",
				{"masked_report_fields": True, "scope_reasons": ["x"], "allowed_companies": set()},
				["column_filter", "company_permission", "incomplete_scope"],
			),
		]
		rows.append(("shares only", {"shared_only": True}, ["shared_only"]))
		rows.append(("ledger unreadable", {"ledger_unreadable": True}, ["ledger_unreadable"]))
		for label, overrides, expected in rows:
			with self.subTest(label):
				self.assertEqual(eligibility.ineligibility_reasons(**inputs(**overrides)), expected)

	def test_the_two_permission_inputs_of_s6_are_required(self):
		"""A caller that forgets one must fail, not be eligible."""
		for name in ("shared_only", "ledger_unreadable"):
			kwargs = inputs()
			del kwargs[name]
			with self.subTest(name), self.assertRaises(TypeError):
				eligibility.ineligibility_reasons(**kwargs)

	def test_the_ledger_read_rule_is_for_frappe_15_where_today_refuses(self):
		"""Frappe 15 raises for a user with neither `read` nor `select` on the ledger, and narrows an owner-only
		role to its own lines; Frappe 16 does not, so nothing changes there."""
		cases = (
			("15", {}, True),
			("15", {"read": 1}, False),
			("15", {"select": 1}, False),
			("15", {"write": 1}, True),
			("15", {"read": 1, "if_owner": {"read": 1}}, True),
			("15", {"read": 1, "if_owner": {"report": 1}}, False),
			("16", {}, False),
			("16", {"read": 1, "if_owner": {"read": 1}}, False),
		)
		for major, perms, expected in cases:
			with (
				self.subTest(major=major, perms=perms),
				patch.object(frappe, "__version__", f"{major}.0.0"),
				patch.object(eligibility, "get_role_permissions", return_value=perms),
			):
				self.assertEqual(eligibility._ledger_unreadable(), expected)

	def test_guarded_doctypes_are_each_checked_for_query_hooks(self):
		for doctype in eligibility.GUARDED_DOCTYPES:
			with self.subTest(doctype=doctype):
				hooks = {"permission_query_conditions": {doctype: ["app.hooks.narrow"]}}
				self.assertEqual(
					eligibility.ineligibility_reasons(**inputs(hooks=hooks)), ["permission_hook"]
				)

	def test_no_has_permission_hook_makes_a_user_ineligible(self):
		"""I1: the reader's rows reach a user only through `sources._assemble` -> `visible_names`, which
		runs every `has_permission` hook in the user's own session. A hook on any doctype is therefore
		not an eligibility reason (O1 = A)."""
		for doctype in eligibility.GUARDED_DOCTYPES:
			with self.subTest(doctype=doctype):
				hooks = {"has_permission": {doctype: ["app.hooks.narrow"]}}
				self.assertEqual(eligibility.ineligibility_reasons(**inputs(hooks=hooks)), [])

	def test_the_audited_source_names_are_derived_from_the_audited_hooks(self):
		every_path = {path for paths in eligibility.AUDITED_HOOKS.values() for path in paths}
		self.assertEqual(set(eligibility._AUDITED_SOURCE_NAMES), every_path)
		self.assertEqual(len(eligibility._AUDITED_SOURCE_NAMES), 4)
		self.assertEqual(list(eligibility._AUDITED_SOURCE_NAMES), sorted(every_path))

	def test_audited_hooks_are_the_company_restriction_functions(self):
		self.assertEqual(
			eligibility.AUDITED_HOOKS,
			{
				"permission_query_conditions": {
					RESTRICTION + "get_permission_query_conditions",
					AUDITED_QUERY,
				},
				"has_permission": {RESTRICTION + "has_permission", AUDITED_PERMISSION},
			},
		)


class TestColumnMatchFilters(TestCase):
	"""Class A of the first v15 probe: Frappe 15 raises for a column doctype the user cannot read."""

	DOCTYPES = ["Account", "Supplier Group", "Territory"]

	def ask(self, version, behaviour, doctypes=None):
		"""`_column_match_filters` under a patched Frappe major; `behaviour` maps a doctype to its answer or error."""
		calls = []

		def fake(asked, user):
			calls.append(list(asked))
			found = {}
			for doctype in asked:
				answer = behaviour[doctype]
				if isinstance(answer, Exception):
					raise answer
				if answer:
					found[doctype] = answer
			return found

		with (
			patch.object(frappe, "__version__", version),
			patch("frappe.desk.query_report.get_user_match_filters", side_effect=fake),
		):
			try:
				return eligibility._column_match_filters(doctypes or self.DOCTYPES, "someone"), calls
			except Exception as exc:
				return exc, calls

	def test_frappe_15_skips_a_doctype_the_user_cannot_read_and_keeps_the_other_filters(self):
		denied = frappe.PermissionError("No permission to read Supplier Group")
		found, calls = self.ask(
			"15.127.1", {"Account": [{"Account": ["A-1"]}], "Supplier Group": denied, "Territory": denied}
		)
		self.assertEqual(found, {"Account": [{"Account": ["A-1"]}]})
		self.assertEqual(calls, [["Account"], ["Supplier Group"], ["Territory"]])

	def test_frappe_15_with_nothing_denied_answers_as_one_call_would(self):
		found, _ = self.ask(
			"15.127.1",
			{"Account": [{"Account": ["A-1"]}], "Supplier Group": None, "Territory": [{"Territory": ["T"]}]},
		)
		self.assertEqual(found, {"Account": [{"Account": ["A-1"]}], "Territory": [{"Territory": ["T"]}]})

	def test_frappe_15_does_not_swallow_any_other_error(self):
		boom = RuntimeError("database gone")
		error, _ = self.ask("15.127.1", {"Account": boom, "Supplier Group": None, "Territory": None})
		self.assertIs(error, boom)

	def test_other_majors_ask_once_for_all_doctypes_and_let_an_error_through(self):
		for version in ("16.56.0", "17.0.0-dev"):
			with self.subTest(version=version):
				found, calls = self.ask(
					version, {"Account": [{"Account": ["A-1"]}], "Supplier Group": None, "Territory": None}
				)
				self.assertEqual(found, {"Account": [{"Account": ["A-1"]}]})
				self.assertEqual(calls, [self.DOCTYPES])
				denied = frappe.PermissionError("No permission to read Supplier Group")
				error, _ = self.ask(version, {"Account": None, "Supplier Group": denied, "Territory": None})
				self.assertIs(error, denied)


class TestReportFilterColumnsWiring(TestCase):
	"""AC-5b on develop CI: every call of Frappe's per-row filter goes through `report_filter_columns`."""

	COLUMNS = [
		{"fieldname": "party_type", "fieldtype": "Link", "options": "DocType"},
		{"fieldname": "party_account", "fieldtype": "Link", "options": "Account"},
	]

	def filtered_columns(self, call):
		with patch("frappe.desk.query_report.get_filtered_data", return_value=[]) as filtered:
			for version, expected_type in (("15.127.1", "Data"), ("16.56.0", "Link")):
				filtered.reset_mock()
				with patch.object(frappe, "__version__", version):
					call()
				columns = filtered.call_args.args[1]
				self.assertEqual(columns[0]["fieldtype"], expected_type, version)
				self.assertEqual(columns[1], self.COLUMNS[1], version)

	def test_the_publish_check_reads_the_report_filter_columns(self):
		from jarvis.payment_calendar import sources

		engine = SimpleNamespace(columns=self.COLUMNS, filters=SimpleNamespace(company="X"))
		self.filtered_columns(
			lambda: sources._visible_rows(engine, SimpleNamespace(ref_doctype="Report"), [])
		)

	def test_the_read_path_proof_check_reads_the_report_filter_columns(self):
		from jarvis.payment_calendar import access

		self.filtered_columns(
			lambda: access._check_proofs(SimpleNamespace(ref_doctype="Report"), self.COLUMNS, [], "someone")
		)


class TestLinkedDoctypes(TestCase):
	def setUp(self):
		require_calendar_test_site()

	def test_report_filter_columns_changes_only_the_columns_of_frappe_15(self):
		columns = [
			{"fieldname": "party_type", "fieldtype": "Link", "options": "DocType"},
			{"fieldname": "party_account", "fieldtype": "Link", "options": "Account"},
		]
		with patch.object(frappe, "__version__", "15.127.1"):
			filtered = permissions.report_filter_columns(columns)
		self.assertEqual(filtered[0], {"fieldname": "party_type", "fieldtype": "Data", "options": None})
		self.assertEqual(filtered[1], columns[1])
		for version in ("16.56.0", "17.0.0-dev", "14.0.0"):
			with self.subTest(version=version), patch.object(frappe, "__version__", version):
				self.assertIs(permissions.report_filter_columns(columns), columns)

	def test_linked_doctypes_read_the_report_filter_columns(self):
		columns = [{"fieldname": "zebra", "fieldtype": "Link", "options": "Zebra Doctype"}]
		self.assertIn("Zebra Doctype", eligibility.linked_doctypes(columns, ["Customer"]))
		with patch.object(permissions, "report_filter_columns", return_value=[]) as filtered:
			self.assertNotIn("Zebra Doctype", eligibility.linked_doctypes(columns, ["Customer"]))
		filtered.assert_called_once_with(columns)

	def test_header_link_targets_columns_party_types_and_dimensions_are_linked(self):
		columns = [
			{"fieldtype": "Link", "options": "Territory"},
			{"fieldtype": "Dynamic Link", "options": "party_type"},
			{"fieldtype": "Currency"},
		]
		linked = eligibility.linked_doctypes(columns, ["Customer"])
		for doctype in (
			"Warehouse",
			"Territory",
			"Customer",
			"Cost Center",
			"Project",
			"Company",
			"Payment Ledger Entry",
			"Sales Person",
		):
			with self.subTest(doctype):
				self.assertIn(doctype, linked)
		self.assertNotIn("party_type", linked)
		self.assertNotIn("Brand", linked)

	def test_every_reader_field_is_a_real_column(self):
		for doctype, fields in eligibility.READER_FIELDS.items():
			with self.subTest(doctype):
				self.assertLessEqual(fields, set(frappe.get_meta(doctype).get_valid_columns()))


class TestReaderIneligibility(TestCase):
	"""The wrapper, with live permissions on a fixture company."""

	def setUp(self):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		frappe.db.savepoint("calendar_eligibility")
		self.fx = CalendarFixtures()
		unrestricted_fields(self)
		pins = patch.object(compatibility, "reader_pin_drift", return_value=[])
		self.pin_drift = pins.start()
		self.addCleanup(pins.stop)
		restriction = patch("jarvis.permission_hooks._restriction_configured", return_value=False)
		restriction.start()
		self.addCleanup(restriction.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="calendar_eligibility")

	def reasons(self, columns=()):
		return eligibility.reader_ineligibility(self.fx.company, "Receivable", list(columns))

	def permit(self, user, allow, value, *, applicable_for=""):
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": user,
				"allow": allow,
				"for_value": value,
				"apply_to_all_doctypes": not applicable_for,
				"applicable_for": applicable_for,
			}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=user)

	def test_administrator_on_a_fixture_company_is_eligible(self):
		self.assertEqual(self.reasons(), [])

	def test_the_four_audited_sources_are_pin_checked(self):
		self.reasons()
		(names,) = self.pin_drift.call_args.args
		self.assertEqual(len(names), 4)
		self.assertTrue(all(name.startswith(RESTRICTION) for name in names))

	def test_a_pin_drift_of_the_audited_sources_is_ineligible_only_when_a_hook_is_registered(self):
		self.pin_drift.return_value = list(eligibility._AUDITED_SOURCE_NAMES)
		hooks = {"permission_query_conditions": {"*": [AUDITED_QUERY]}, "has_permission": {}}
		real = frappe.get_hooks

		def get_hooks(kind=None, *args, **kwargs):
			return hooks[kind] if kind in hooks else real(kind, *args, **kwargs)

		with patch("frappe.get_hooks", get_hooks):
			# D-S6-4: on Frappe 15 the audited `"*"` query hook is kept (no audit of it exists there), so the
			# scope check also reports `custom_accounting_scope`; on 16 it is dropped for this user.
			expected = ["incomplete_scope", "permission_hook"] if IS_V15 else ["permission_hook"]
			self.assertEqual(self.reasons(), expected)

	def test_eligibility_link_doctypes_come_from_the_report_filter_columns(self):
		"""AC-5b: a Link-to-DocType column (the AP/AR party_type and voucher_type on ERPNext 15) never reaches
		Frappe's match filter, which throws for a user who is not a System Manager."""
		user = self.fx.user()
		frappe.set_user(user)
		columns = [
			{"fieldname": "party_type", "fieldtype": "Link", "options": "DocType"},
			{"fieldname": "territory", "fieldtype": "Link", "options": "Territory"},
		]
		with (
			patch.object(
				permissions, "report_filter_columns", side_effect=permissions.row_filter_columns
			) as filtered,
			patch("frappe.desk.query_report.get_user_match_filters", return_value={}) as match,
		):
			self.reasons(columns)
		filtered.assert_called()
		self.assertEqual(match.call_args.args[0], ["Territory"])

	def test_a_user_without_a_ledger_read_is_ineligible(self):
		with patch.object(eligibility, "_ledger_unreadable", return_value=True):
			self.assertEqual(self.reasons(), ["ledger_unreadable"])
		with patch.object(eligibility, "_ledger_unreadable", return_value=False):
			self.assertEqual(self.reasons(), [])

	def test_a_user_who_reads_a_voucher_only_through_shares_is_ineligible(self):
		real = frappe.has_permission
		for doctype in eligibility._HEADER_DOCTYPES:

			def has_permission(dt, ptype=None, *args, doctype=doctype, **kwargs):
				if dt == doctype and ptype == "read":
					return not kwargs.get("ignore_share_permissions")
				return real(dt, ptype, *args, **kwargs)

			with self.subTest(doctype), patch("frappe.has_permission", has_permission):
				self.assertEqual(self.reasons(), ["shared_only"])

	def test_a_user_who_reads_a_voucher_with_or_without_shares_is_not_flagged(self):
		real = frappe.has_permission
		for readable in (True, False):

			def has_permission(dt, ptype=None, *args, readable=readable, **kwargs):
				if dt == "Sales Invoice" and ptype == "read":
					return readable
				return real(dt, ptype, *args, **kwargs)

			with self.subTest(readable=readable), patch("frappe.has_permission", has_permission):
				self.assertNotIn("shared_only", self.reasons())

	def test_a_customer_permission_is_ineligible_with_incomplete_scope(self):
		user = self.fx.user()
		self.permit(user, "Customer", self.fx.customer)
		frappe.set_user(user)
		self.assertEqual(self.reasons(), ["incomplete_scope", "user_permission"])

	def test_a_sales_person_permission_is_ineligible(self):
		user = self.fx.user()
		sales_person = frappe.get_doc(
			{"doctype": "Sales Person", "sales_person_name": self.fx.prefix + " rep", "is_group": 0}
		).insert(ignore_permissions=True)
		self.permit(user, "Sales Person", sales_person.name)
		frappe.set_user(user)
		self.assertEqual(self.reasons(), ["incomplete_scope", "user_permission"])

	def test_a_permission_on_a_linked_header_doctype_is_ineligible(self):
		user = self.fx.user()
		# A bare warehouse of the fixture company, in this test's savepoint: a CI site has none, and the
		# check must not be skipped there.
		warehouse = self.fx.insert(
			"Warehouse", "Warehouse", warehouse_name="Warehouse", company=self.fx.company, is_group=0
		)
		self.permit(user, "Warehouse", warehouse)
		frappe.set_user(user)
		self.assertIn("user_permission", self.reasons())

	def test_a_company_permission_allowing_the_company_is_eligible_with_no_report_columns(self):
		user = self.fx.user()
		self.permit(user, "Company", self.fx.company)
		frappe.set_user(user)
		self.assertEqual(self.reasons(), [])

	def test_a_company_permission_allowing_the_company_is_ineligible_with_the_reports_columns(self):
		"""By design in S2: the report's Account and Project columns get a Company match filter."""
		user = self.fx.user()
		self.permit(user, "Company", self.fx.company)
		frappe.set_user(user)
		columns = [
			{"fieldtype": "Link", "options": "Account"},
			{"fieldtype": "Link", "options": "Project"},
		]
		self.assertEqual(self.reasons(columns), ["column_filter"])

	def test_company_permission_scope_for_a_non_administrator(self):
		columns = [
			{"fieldtype": "Link", "options": "Account"},
			{"fieldtype": "Link", "options": "Project"},
		]
		for applicable_for, expected in (
			("Sales Invoice", ["company_permission", "scoped_company_permission"]),
			("Company", ["scoped_company_permission"]),
			("", ["column_filter"]),
		):
			with self.subTest(applicable_for=applicable_for):
				frappe.set_user("Administrator")
				user = self.fx.user()
				self.permit(user, "Company", self.fx.company, applicable_for=applicable_for)
				frappe.set_user(user)
				self.assertNotEqual(frappe.session.user, "Administrator")
				self.assertEqual(self.reasons(columns), expected)

	def test_a_company_permission_for_another_company_is_ineligible(self):
		user = self.fx.user()
		self.permit(user, "Company", CalendarFixtures().company)
		frappe.set_user(user)
		self.assertIn("company_permission", self.reasons())

	def test_a_company_permission_with_a_restriction_is_ineligible(self):
		user = self.fx.user()
		self.permit(user, "Company", self.fx.company)
		frappe.set_user(user)
		with patch("jarvis.permission_hooks._restriction_configured", return_value=True):
			self.assertIn("company_restriction", self.reasons())

	def test_match_filters_of_a_column_doctype_are_ineligible(self):
		columns = [{"fieldtype": "Link", "options": "Territory"}]
		with patch(
			"frappe.desk.query_report.get_user_match_filters", return_value={"Territory": ["India"]}
		) as match:
			self.assertEqual(self.reasons(columns), ["column_filter"])
		self.assertEqual(match.call_args.args[0], ["Territory"])

	def test_a_server_script_permission_query_on_a_guarded_doctype_is_ineligible(self):
		with patch.object(
			eligibility,
			"get_server_script_map",
			return_value={"permission_query": {"Sales Invoice": "narrow sales"}},
		):
			self.assertEqual(self.reasons(), ["permission_hook"])
		with patch.object(
			eligibility, "get_server_script_map", return_value={"permission_query": {"ToDo": "x"}}
		):
			self.assertEqual(self.reasons(), [])

	def test_the_live_server_script_map_is_read(self):
		"""A real Server Script with a permission query on a guarded doctype makes the user ineligible."""
		frappe.get_doc(
			{
				"doctype": "Server Script",
				"__newname": self.fx.prefix + "perm",
				"name": self.fx.prefix + "perm",
				"script_type": "Permission Query",
				"reference_doctype": "Sales Invoice",
				"script": "conditions = ''",
				"disabled": 0,
			}
		).insert(ignore_permissions=True)
		# Frappe 16 keeps the map in the client cache, Frappe 15 in the site cache.
		cache = getattr(frappe, "client_cache", frappe.cache)
		cache.delete_value("server_script_map")
		self.addCleanup(cache.delete_value, "server_script_map")
		self.assertEqual(self.reasons(), ["permission_hook"])

	def test_pins_proved_by_the_caller_are_not_checked_again(self):
		for proved in (True, False):
			with self.subTest(proved=proved):
				self.pin_drift.reset_mock()
				self.pin_drift.return_value = list(eligibility._AUDITED_SOURCE_NAMES)
				hooks = {"permission_query_conditions": {"*": [AUDITED_QUERY]}, "has_permission": {}}
				real = frappe.get_hooks

				def get_hooks(kind=None, *args, **kwargs):
					return hooks[kind] if kind in hooks else real(kind, *args, **kwargs)

				with patch("frappe.get_hooks", get_hooks):
					found = eligibility.reader_ineligibility(
						self.fx.company, "Receivable", [], audited_sources_ok=proved
					)
				self.pin_drift.assert_not_called()
				# D-S6-4: on Frappe 15 the kept audited hook adds `incomplete_scope` whatever `proved` says.
				scope = ["incomplete_scope"] if IS_V15 else []
				self.assertEqual(found, [*scope, *([] if proved else ["permission_hook"])])

	def test_any_unreadable_input_is_unknown(self):
		for target in (
			"frappe.get_hooks",
			"jarvis.payment_calendar.eligibility.get_user_permissions",
			"jarvis.payment_calendar.permissions.incomplete_scope_reasons",
			"jarvis.payment_calendar.eligibility.reader_fields_restricted",
			"jarvis.payment_calendar.eligibility.linked_doctypes",
			"jarvis.payment_calendar.eligibility._column_match_filters",
			"jarvis.permission_hooks._restriction_configured",
		):
			with self.subTest(target), patch(target, side_effect=RuntimeError("boom")):
				self.assert_unknown(RuntimeError)
		with patch.object(eligibility, "get_server_script_map", side_effect=RuntimeError("boom")):
			self.assert_unknown(RuntimeError)
		with patch.object(eligibility, "get_server_script_map", return_value={}):
			self.assert_unknown(KeyError)

	def assert_unknown(self, cause):
		"""The user is ineligible as unknown, and the class of the failure is recoverable."""
		with self.assertRaises(ReaderFallback) as raised:
			self.reasons()
		self.assertEqual(raised.exception.reason, "eligibility_unknown")
		self.assertIsInstance(raised.exception.__cause__, cause)

	def test_an_unreadable_pin_check_is_unknown(self):
		self.pin_drift.side_effect = RuntimeError("boom")
		self.assert_unknown(RuntimeError)

	def test_an_error_in_the_rule_table_is_unknown(self):
		with patch.object(eligibility, "ineligibility_reasons", side_effect=TypeError("boom")):
			self.assert_unknown(TypeError)

	def hooks_patch(self, **registered):
		"""`frappe.get_hooks` with the given hook kinds registered, every other call real."""
		real = frappe.get_hooks

		def get_hooks(kind=None, *args, **kwargs):
			return registered[kind] if kind in registered else real(kind, *args, **kwargs)

		return patch("frappe.get_hooks", get_hooks)

	def eligible_user(self):
		"""A non-Administrator whose scope is complete: a Company permission that allows the fixture company."""
		user = self.fx.user()
		self.permit(user, "Company", self.fx.company)
		frappe.set_user(user)
		self.assertNotEqual(frappe.session.user, "Administrator")
		self.assertEqual(self.reasons(), [])
		return user

	def test_an_unaudited_wildcard_has_permission_hook_alone_leaves_a_user_eligible(self):
		self.eligible_user()
		with self.hooks_patch(has_permission={"*": ["app.hooks.narrow"]}):
			self.assertEqual(self.reasons(), [])

	def test_an_unaudited_query_hook_makes_a_user_ineligible(self):
		self.eligible_user()
		# The scope rule sees a query hook too, so `incomplete_scope` comes with it.
		for registered in ({"*": ["app.hooks.narrow"]}, {"Sales Invoice": ["app.hooks.narrow"]}):
			with self.subTest(registered), self.hooks_patch(permission_query_conditions=registered):
				self.assertEqual(self.reasons(), ["incomplete_scope", "permission_hook"])

	def test_a_server_script_query_makes_a_non_administrator_ineligible(self):
		self.eligible_user()
		with patch.object(
			eligibility,
			"get_server_script_map",
			return_value={"permission_query": {"Sales Invoice": "narrow sales"}},
		):
			self.assertEqual(self.reasons(), ["permission_hook"])

	def test_any_failed_statement_in_the_eligibility_reads_is_unknown(self):
		for failed in (
			frappe.db.OperationalError(1054, "Unknown column"),
			frappe.db.OperationalError(2013, "lost"),
		):
			with self.subTest(failed.args[0]):
				with patch("jarvis.payment_calendar.eligibility.get_user_permissions", side_effect=failed):
					self.assert_unknown(frappe.db.OperationalError)
				self.pin_drift.side_effect = failed
				self.assert_unknown(frappe.db.OperationalError)
				self.pin_drift.side_effect = None

	def test_a_job_deadline_is_not_an_unknown_state(self):
		from rq.timeouts import JobTimeoutException

		for error in (TimeoutError, JobTimeoutException):
			with self.subTest(error.__name__):
				self.pin_drift.side_effect = error()
				with self.assertRaises(error):
					self.reasons()


class TestReaderFieldsRestricted(TestCase):
	def setUp(self):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		unrestricted_fields(self)

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_unrestricted_administrator(self):
		self.assertFalse(eligibility.reader_fields_restricted())

	def test_masks_are_not_asked_where_the_source_has_none(self):
		with (
			patch.object(compatibility, "has_native_field_masks", return_value=False),
			patch(
				"frappe.model.meta.Meta.get_masked_fields",
				side_effect=AssertionError("asked for masks"),
				create=True,
			),
		):
			self.assertFalse(eligibility.reader_fields_restricted())
			# The permlevel part still applies.
			with patch.object(
				eligibility,
				"get_permitted_fields",
				lambda dt, *a, **k: sorted(eligibility.READER_FIELDS[dt])[:-1],
			):
				self.assertTrue(eligibility.reader_fields_restricted())

	@v16_only(GATE_NO_MASKED_FIELDS)
	def test_masks_are_asked_where_the_source_has_them(self):
		self.assertTrue(compatibility.has_native_field_masks())
		with patch("frappe.model.meta.Meta.get_masked_fields", return_value=[]) as asked:
			self.assertFalse(eligibility.reader_fields_restricted())
		self.assertEqual(asked.call_count, len(eligibility.READER_FIELDS))

	@v16_only(GATE_NO_MASKED_FIELDS)
	def test_a_masked_field_the_reader_reads_is_restricted(self):
		for doctype, fieldname in (
			("Sales Invoice", "outstanding_amount"),
			("Purchase Invoice", "bill_no"),
			("Journal Entry", "due_date"),
			("Payment Entry", "party"),
		):
			with self.subTest(doctype):
				self.masked = {doctype: [frappe._dict(fieldname=fieldname)]}
				self.assertTrue(eligibility.reader_fields_restricted())

	@v16_only(GATE_NO_MASKED_FIELDS)
	def test_a_masked_field_the_reader_does_not_read_is_not_restricted(self):
		self.masked = {"Sales Invoice": [frappe._dict(fieldname="remarks")]}
		self.assertFalse(eligibility.reader_fields_restricted())

	def test_a_permlevel_restricted_field_the_reader_reads_is_restricted(self):
		for doctype, fieldname in (
			("Sales Invoice", "outstanding_amount"),
			("Purchase Invoice", "credit_to"),
			("Journal Entry", "bill_date"),
			("Payment Entry", "reference_no"),
		):

			def permitted(dt, *args, d=doctype, f=fieldname, **kwargs):
				return [x for x in permitted_all(dt) if not (dt == d and x == f)]

			with self.subTest(doctype), patch.object(eligibility, "get_permitted_fields", permitted):
				self.assertTrue(eligibility.reader_fields_restricted())


class TestReaderFieldsRestrictedThroughFrappe(TestCase):
	"""The real get_permitted_fields path; the permlevel grant is patched, so no shared state changes."""

	def setUp(self):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		frappe.db.savepoint("calendar_permlevel")
		self.addCleanup(frappe.db.rollback, save_point="calendar_permlevel")
		self.addCleanup(frappe.set_user, "Administrator")
		if compatibility.has_native_field_masks():
			patcher = patch("frappe.model.meta.Meta.get_masked_fields", return_value=[])
			patcher.start()
			self.addCleanup(patcher.stop)

	def test_a_user_without_the_permlevel_of_a_reader_field_is_restricted(self):
		user = CalendarFixtures().user()
		frappe.set_user(user)
		with patch("frappe.model.meta.Meta.get_permlevel_access", return_value=[1]):
			self.assertTrue(eligibility.reader_fields_restricted())

	def test_a_user_with_every_permlevel_is_not_restricted(self):
		user = CalendarFixtures().user()
		frappe.set_user(user)
		with patch("frappe.model.meta.Meta.get_permlevel_access", return_value=[0, 1, 2]):
			self.assertFalse(eligibility.reader_fields_restricted())
