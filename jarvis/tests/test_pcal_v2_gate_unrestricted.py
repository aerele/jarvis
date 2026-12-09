"""R1a-AC41: the unrestricted test, the row gate and the drift rule of `pcal_gate` (plan T5, design 5, K-31, B1, S4).

Run: bench --site test_jarvis run-tests --module jarvis.tests.test_pcal_v2_gate_unrestricted
"""

import hashlib
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

import frappe
from rq.timeouts import JobTimeoutException

from jarvis import permission_hooks
from jarvis.payment_calendar import (
	batch_permission,
	compatibility,
	eligibility,
	pcal_gate,
	permissions,
	read_log,
)
from jarvis.payment_calendar.errors import CalendarSourceUnavailable
from jarvis.payment_calendar.open_index import change_sources, delta, metrics, state
from jarvis.payment_calendar.open_index.constants import DOCTYPE_OPEN_DAY, DOCTYPE_OPEN_ITEM, DOCTYPE_STATE
from jarvis.payment_calendar.open_index.keys import company_prefix
from jarvis.payment_calendar.open_index.lock import writer_lock
from jarvis.payment_calendar.v2 import (
	errors,
	export,
	lists,
	open_reads,
	overview,
	restricted,
	snapshot,
	updating,
)
from jarvis.payment_calendar.v2.args import Args
from jarvis.tests._frappe_local import patch_local
from jarvis.tests.payment_calendar_fixtures import (
	CalendarFixtures,
	ensure_party_types,
	require_calendar_test_site,
)
from jarvis.tests.pcal_v2_majors import major_only
from jarvis.tests.pcal_v2_open_fixtures import CLOCK, freeze_site_time

SAVEPOINT = "pcal_gate_unrestricted"
BUILD = 4_611_686_018_427_387_001
COMPANY_RESTRICTION = "erpnext.stock.doctype.company_restriction.company_restriction."
UNAUDITED = __name__ + ".unaudited_has_permission"
UNAUDITED_QUERY = __name__ + ".unaudited_query_conditions"


def unaudited_has_permission(*args, **kwargs):
	"""A hook that is not an audited one: it narrows nothing, but its code is nobody's audit."""
	return None


def unaudited_query_conditions(*args, **kwargs):
	return ""


class UnrestrictedCase(TestCase):
	def setUp(self):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		frappe.db.savepoint(SAVEPOINT)
		self.addCleanup(self.clean_fixtures)
		metrics._reset_queue()
		self.fx = CalendarFixtures()
		self.user = self.fx.user()
		frappe.get_doc("User", self.user).add_roles("Jarvis User")
		frappe.clear_cache(user=self.user)
		frappe.set_user(self.user)

	def clean_fixtures(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point=SAVEPOINT)
		metrics._reset_queue()
		# the doctypes any test here gave a Custom DocPerm or a Property Setter (the rollback does not clear the cache)
		for doctype in (
			"Sales Invoice",
			"Purchase Invoice",
			"Journal Entry",
			"Payment Entry",
			"Expense Claim",
			"Payment Schedule",
			"Exchange Rate Revaluation",
			"Company",
			"Customer",
			"Supplier",
		):
			frappe.clear_cache(doctype=doctype)
		frappe.local.role_permissions = {}
		frappe.clear_document_cache("Report", "Accounts Payable")
		frappe.clear_document_cache("Report", "Accounts Receivable")

	# --- helpers

	def result(self, company=None, build=BUILD):
		return pcal_gate.unrestricted(company or self.fx.company, build)

	def reasons(self, **kwargs):
		unrestricted, reasons = self.result(**kwargs)
		self.assertFalse(unrestricted)
		return reasons

	def admin(self):
		frappe.set_user("Administrator")

	def add_user_permission(self, allow, for_value, **extra):
		self.admin()
		frappe.get_doc(
			{"doctype": "User Permission", "user": self.user, "allow": allow, "for_value": for_value, **extra}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=self.user)
		frappe.set_user(self.user)

	def index_row(self, voucher_type, party_type, *, company=None, build=BUILD, voucher_no=None, party="P"):
		"""One Open Item row; only the columns the unrestricted test reads are set."""
		voucher_no = voucher_no or f"{voucher_type}-{party_type}-{build}"
		name = hashlib.sha1(f"{company or self.fx.company}|{build}|{voucher_no}".encode()).hexdigest()
		frappe.db.sql(
			f"""INSERT INTO `tab{DOCTYPE_OPEN_ITEM}`
			(name, creation, modified, modified_by, owner, docstatus, idx, company, build_version, side,
			 voucher_type, voucher_no, party_type, party)
			VALUES (%s, NOW(), NOW(), 'Administrator', 'Administrator', 0, 0, %s, %s, 'Receivable', %s, %s, %s, %s)""",
			(name, company or self.fx.company, build, voucher_type, voucher_no, party_type, party),
		)

	def set_permlevel(self, doctype, fieldname, level=2):
		self.admin()
		frappe.get_doc(
			{
				"doctype": "Property Setter",
				"doctype_or_field": "DocField",
				"doc_type": doctype,
				"field_name": fieldname,
				"property": "permlevel",
				"property_type": "Int",
				"value": str(level),
			}
		).insert(ignore_permissions=True)
		frappe.clear_cache(doctype=doctype)
		frappe.clear_cache(user=self.user)
		frappe.set_user(self.user)

	def hooks(self, **extra):
		"""`frappe.get_hooks` with the given doctype -> paths added to the named hook kinds."""
		real = frappe.get_hooks

		def get_hooks(hook=None, default=None, app_name=None):
			found = real(hook, default, app_name)
			if hook in extra:
				found = {**found, **extra[hook]}
			return found

		return patch("frappe.get_hooks", get_hooks)

	def server_script_queries(self, *doctypes):
		return patch.object(
			pcal_gate,
			"get_server_script_map",
			return_value={"permission_query": {doctype: "script" for doctype in doctypes}},
		)

	def shared_only(self, *doctypes):
		"""A read the doctype allows only through shares."""
		real = frappe.has_permission

		def has_permission(doctype=None, ptype="read", *args, **kwargs):
			if doctype in doctypes and ptype == "read" and not args and not kwargs.get("doc"):
				return not kwargs.get("ignore_share_permissions")
			return real(doctype, ptype, *args, **kwargs)

		return patch("frappe.has_permission", has_permission)

	def queued(self):
		return metrics._take_queue()

	def digest(self):
		return read_log.company_digest_or(self.fx.company, read_log.SITE_DIGEST)

	def site_digest(self):
		return read_log.SITE_DIGEST  # an empty company is the site bucket (`metrics.queue_alert`)


class CompanyPartyCase(UnrestrictedCase):
	def setUp(self):
		self.addCleanup(frappe.set_user, frappe.session.user)
		self.enterContext(freeze_site_time(CLOCK, change_sources, delta, state))
		super().setUp()
		self.admin()
		# Accounts Manager only has select on Employee.
		frappe.get_doc("User", self.user).add_roles("HR Manager")
		self.other_fx = CalendarFixtures()
		self.other = self.other_fx.company
		state.create(self.fx.company)
		frappe.db.set_value(DOCTYPE_STATE, self.fx.company, "build_version", BUILD)
		self.addCleanup(frappe.clear_cache, user=self.user)
		self.addCleanup(self.clear_party_cache)
		self.enterContext(patch.object(permission_hooks, "_restriction_configured", return_value=False))
		frappe.set_user(self.user)

	def clear_party_cache(self):
		keys = self.party_cache_keys()
		if keys:
			frappe.cache.delete(*keys)

	def party_cache_keys(self):
		return list(frappe.cache.scan_iter(match=company_prefix(self.fx.company) + ":party-companies:*"))

	def journal_party(self, suffix, party_type, company):
		self.admin()
		party = self.fx.insert(party_type, suffix, company=company)
		voucher = self.fx.insert("Journal Entry", "JE-" + suffix, company=self.fx.company, docstatus=1)
		self.index_row("Journal Entry", party_type, voucher_no=voucher, party=party)
		frappe.set_user(self.user)
		return frappe._dict(
			voucher_type="Journal Entry", voucher_no=voucher, party_type=party_type, party=party
		)

	def advance_delta_stamp(self):
		# Apply the state change of a committed delta within the fixture savepoint.
		self.admin()
		frappe.db.set_value(
			DOCTYPE_STATE,
			self.fx.company,
			"last_delta_at",
			CLOCK + timedelta(minutes=1),
			update_modified=False,
		)
		frappe.set_user(self.user)


class TestCompanyParty(CompanyPartyCase):
	def test_company_party_routes_restricted_and_hides_foreign_employee(self):
		self.add_user_permission("Company", self.fx.company)
		local = self.journal_party("Local", "Employee", self.fx.company)
		self.assertEqual(self.result(), (True, []))
		foreign = self.journal_party("Foreign", "Employee", self.other)
		self.advance_delta_stamp()
		gate = pcal_gate.entry(self.fx.company)
		with patch.object(restricted, "answer", return_value={"state": "calculating"}) as answer:
			shared = Mock()
			result, _, _ = overview.routed_read(gate, "get_overview", Args(company=gate.company), shared)
		self.assertEqual(result, {"state": "calculating"})
		answer.assert_called_once()
		shared.assert_not_called()
		self.assertEqual(self.result(), (False, ["company_party"]))
		self.assertEqual(
			restricted.visible_rows(gate.company, "Receivable", [local, foreign], None), ([local], False)
		)

	def test_foreign_shareholder_alone_adds_company_party_reason(self):
		self.add_user_permission("Company", self.fx.company)
		foreign = self.journal_party("Foreign", "Shareholder", self.other)
		self.assertIn("company_party", self.reasons())
		self.assertEqual(restricted.visible_rows(self.fx.company, "Receivable", [foreign], None), ([], False))
		self.add_user_permission("Company", self.other)
		self.assertEqual(self.result(), (True, []))

	def test_party_company_query_runs_once_cold_and_skips_users_without_company_permission(self):
		def statements(sql, fragment):
			return sum(
				fragment in str(call.args[0] if call.args else call.kwargs.get("query"))
				for call in sql.call_args_list
			)

		row = self.journal_party("Local", "Employee", self.fx.company)
		self.admin()
		frappe.db.sql(
			f"""INSERT INTO `tab{DOCTYPE_OPEN_ITEM}`
				(name, company, build_version, side, voucher_type, voucher_no, party_type, party)
			SELECT SHA1(CONCAT(%s, seq)), %s, %s, 'Receivable', 'Journal Entry', seq, 'Employee', %s
			FROM seq_1_to_99999""",
			(self.fx.company, self.fx.company, BUILD, row.party),
		)
		frappe.set_user(self.user)
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			self.assertEqual(self.result(), (True, []))
		self.assertEqual(statements(sql, "JOIN `tabEmployee`"), 0)
		self.assertEqual(statements(sql, "SELECT writer_epoch, build_version"), 0)
		self.add_user_permission("Company", self.fx.company)
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			self.assertEqual(self.result(), (True, []))
		self.assertEqual(statements(sql, "JOIN `tabEmployee`"), 1)
		with (
			patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql,
			patch_local("request_cache", defaultdict(dict)),
		):
			self.assertEqual(self.result(), (True, []))
		self.assertEqual(statements(sql, "JOIN `tabEmployee`"), 0)

	def test_blank_party_company_follows_strict_mode(self):
		self.add_user_permission("Company", self.fx.company)
		self.journal_party("Blank", "Employee", None)
		setting = frappe.get_system_settings
		for strict in (False, True):
			with (
				self.subTest(strict=strict),
				patch.object(
					frappe,
					"get_system_settings",
					side_effect=lambda key: strict
					if key == "apply_strict_user_permissions"
					else setting(key),
				),
			):
				self.assertEqual("company_party" in self.result()[1], strict)

	def test_missing_party_master_fails_closed(self):
		self.add_user_permission("Company", self.fx.company)
		self.index_row("Journal Entry", "Employee", party=self.fx.prefix + "Missing")
		self.assertIn("company_party", self.reasons())

	def test_party_company_read_error_fails_closed_with_drift(self):
		self.add_user_permission("Company", self.fx.company)
		self.journal_party("Local", "Employee", self.fx.company)
		with patch.object(pcal_gate, "party_companies", side_effect=RuntimeError("read failed")):
			self.assertEqual(self.result(), (False, [pcal_gate.DRIFT, pcal_gate.EVALUATOR_ERROR]))
		self.assertIn(("permission_drift", self.digest()), self.queued())

	def test_gate_build_race_uses_retry_envelope_without_drift(self):
		self.add_user_permission("Company", self.fx.company)
		self.journal_party("Local", "Employee", self.fx.company)
		gate = pcal_gate.entry(self.fx.company)
		stamp = snapshot.stamp(gate.company)
		with (
			patch.object(pcal_gate, "index_stamp", return_value=stamp._replace(build_version=BUILD + 1)),
			patch.object(restricted, "answer") as restricted_read,
			self.assertRaises(errors.TemporarilyUnavailable) as failure,
		):
			overview.routed_read(gate, "get_overview", Args(company=gate.company), Mock())
		restricted_read.assert_not_called()
		self.assertEqual(
			errors.envelope(failure.exception),
			{"ok": False, "state": "unavailable", "code": "temporarily_unavailable", "retryable": True},
		)
		self.assertEqual(self.queued(), {})

	def test_cold_party_read_stamp_race_does_not_cache_or_alert(self):
		self.add_user_permission("Company", self.fx.company)
		self.journal_party("Local", "Employee", self.fx.company)
		stamp = snapshot.stamp(self.fx.company)
		with (
			patch.object(pcal_gate, "index_stamp", side_effect=[stamp, stamp._replace(last_delta_at=CLOCK)]),
			self.assertRaises(errors.TemporarilyUnavailable),
		):
			self.result()
		self.assertEqual(self.queued(), {})
		self.assertEqual(self.party_cache_keys(), [])

	def test_invalid_cached_company_values_fail_closed(self):
		self.add_user_permission("Company", self.fx.company)
		self.journal_party("Local", "Employee", self.fx.company)
		self.assertEqual(self.result(), (True, []))
		[key] = self.party_cache_keys()
		frappe.cache.set(key, '["Company", 1]', ex=300)
		with patch_local("request_cache", defaultdict(dict)):
			self.assertEqual(self.result(), (False, [pcal_gate.DRIFT, pcal_gate.EVALUATOR_ERROR]))
		self.assertIn(("permission_drift", self.digest()), self.queued())

	def test_warm_redis_preserves_restrictive_company_values(self):
		self.add_user_permission("Company", self.fx.company)
		for case in ("foreign", "blank", "missing"):
			with self.subTest(case=case), patch_local("request_cache", defaultdict(dict)):
				self.clear_party_cache()
				frappe.db.delete(DOCTYPE_OPEN_ITEM, {"company": self.fx.company})
				if case == "missing":
					self.index_row("Journal Entry", "Employee", party=self.fx.prefix + "Missing")
				else:
					self.journal_party(case, "Employee", self.other if case == "foreign" else None)
				setting = frappe.get_system_settings
				with patch.object(
					frappe,
					"get_system_settings",
					side_effect=lambda key: True if key == "apply_strict_user_permissions" else setting(key),
				):
					self.assertEqual(self.result(), (False, ["company_party"]))
					with (
						patch_local("request_cache", defaultdict(dict)),
						patch.object(pcal_gate, "_read_party_companies") as cold_read,
					):
						self.assertEqual(self.result(), (False, ["company_party"]))
					cold_read.assert_not_called()

	def test_ignored_customer_company_field_skips_company_party_gate(self):
		self.add_user_permission("Company", self.fx.company)
		self.index_row("Sales Invoice", "Customer", party=self.fx.customer)
		setting = frappe.get_system_settings
		with (
			patch.object(
				frappe,
				"get_system_settings",
				side_effect=lambda key: True if key == "apply_strict_user_permissions" else setting(key),
			),
			patch.object(pcal_gate, "party_companies") as read,
		):
			self.assertEqual(self.result(), (True, []))
		read.assert_not_called()

	def test_custom_customer_company_field_routes_book_only_invoice_and_inline_export(self):
		self.admin()
		self.fx.invoice(paid=100, side="Receivable", schedules=False)
		doc = frappe.get_doc(
			doctype="Custom Field",
			dt="Customer",
			label="Payment Calendar Test Company",
			fieldname="custom_pcal_" + self.fx.prefix[-10:],
			insert_after="represents_company",
			fieldtype="Link",
			options="Company",
		)
		self.addCleanup(self.remove_custom_field, f"Customer-{doc.fieldname}")
		# This test uses the field metadata alone. Frappe can defer the table update.
		with patch.dict(frappe.flags, {"in_create_custom_fields": True}):
			doc.insert(ignore_permissions=True)
		frappe.clear_cache(doctype="Customer")
		self.add_user_permission("Company", self.fx.company)
		gate = pcal_gate.entry(self.fx.company)
		args = Args(company=gate.company)
		fields = {}
		shared = Mock()
		customer_meta = frappe.get_meta("Customer")
		with (
			patch_local("request_cache", defaultdict(dict)),
			patch_local("pcal_v2_metrics", fields),
			patch.object(
				customer_meta, "get_link_fields", wraps=customer_meta.get_link_fields
			) as link_fields,
			patch.object(restricted, "answer", return_value={"state": "calculating"}) as answer,
			patch.object(pcal_gate, "party_companies") as party_read,
			patch.object(open_reads, "snapshot", return_value=SimpleNamespace(build_version=BUILD)),
			patch.object(lists, "list_source"),
			patch.object(export, "_select_for_inline_export") as inline_sql,
		):
			self.assertEqual(self.result(), (False, ["company_party"]))
			self.assertEqual(
				overview.routed_read(gate, "get_overview", args, shared)[0], {"state": "calculating"}
			)
			self.assertEqual(export._read_export(gate, args, "Receivable", "Sales Invoice"), (None, 0))
			with patch.object(
				pcal_gate,
				"_side_status",
				side_effect=lambda _company, side: pcal_gate.OPEN
				if side == "Payable"
				else pcal_gate.FORBIDDEN,
			):
				self.assertEqual(self.result(), (False, ["company_party"]))
		answer.assert_called_once_with(gate, "get_overview", args)
		self.assertEqual(fields, {"source": "restricted", "route_reasons": ["company_party"]})
		link_fields.assert_called_once()
		shared.assert_not_called()
		party_read.assert_not_called()
		inline_sql.assert_not_called()

	def remove_custom_field(self, name):
		self.admin()
		frappe.delete_doc("Custom Field", name, ignore_permissions=True, delete_permanently=True)
		frappe.clear_cache(doctype="Customer")

	def test_company_permission_applicable_for_matches_party_doctype(self):
		self.journal_party("Foreign", "Employee", self.other)
		self.add_user_permission(
			"Company", self.fx.company, applicable_for="Sales Invoice", apply_to_all_doctypes=0
		)
		self.assertIn("scoped_company_permission", self.reasons())
		self.assertNotIn("company_party", self.reasons())
		self.add_user_permission(
			"Company", self.fx.company, applicable_for="Employee", apply_to_all_doctypes=0
		)
		self.assertIn("company_party", self.reasons())

	def test_checks_each_company_field_against_all_allowed_companies(self):
		self.journal_party("Local", "Employee", self.fx.company)
		self.add_user_permission("Company", self.fx.company, is_default=1)
		meta = frappe.get_meta("Employee")
		extra = frappe._dict(fieldname="custom_second_company", options="Company")
		stamp = snapshot.stamp(self.fx.company)
		with (
			patch_local("request_cache", defaultdict(dict)),
			patch.object(meta, "get_link_fields", return_value=[*meta.get_link_fields(), extra]),
			patch.object(
				pcal_gate,
				"party_companies",
				side_effect=lambda _company, _stamp, _doctype, field: frozenset(
					{self.other if field == extra.fieldname else self.fx.company}
				),
			) as read,
		):
			self.assertEqual(self.result(), (False, ["company_party"]))
			self.assertEqual(
				read.call_args_list,
				[call(self.fx.company, stamp, "Employee", field) for field in ("company", extra.fieldname)],
			)
			self.add_user_permission("Company", self.other)
			self.assertEqual(self.result(), (True, []))


class TestReadStampRouting(TestCase):
	def setUp(self):
		self.gate = pcal_gate.Gate(
			"Company", "actor", {"Receivable": pcal_gate.OPEN, "Payable": pcal_gate.OPEN}, {}, False
		)
		self.args = Args(company=self.gate.company)
		self.before = pcal_gate.IndexStamp(1, BUILD, CLOCK, CLOCK, 0)
		self.after = self.before._replace(modified=CLOCK + timedelta(seconds=1))
		self.final = self.before._replace(modified=CLOCK + timedelta(seconds=2))
		self.route = self.enterContext(patch.object(pcal_gate, "unrestricted", return_value=(True, [])))
		self.entry = self.enterContext(patch.object(pcal_gate, "entry", return_value=self.gate))
		self.stamps = self.enterContext(patch.object(snapshot, "stamp"))
		self.open = self.enterContext(
			patch.object(open_reads, "snapshot", return_value=SimpleNamespace(build_version=BUILD))
		)
		self.enterContext(patch.object(export, "_check_export_types"))

	def test_routed_read_rechecks_gate_after_same_build_change(self):
		self.stamps.side_effect = [self.before, *[self.after] * 3]
		self.route.side_effect = [(True, []), (False, ["company_party"])]
		fields = {}
		with (
			patch_local("pcal_v2_metrics", fields),
			patch.object(restricted, "answer", return_value={"state": "calculating"}),
		):
			result = overview.routed_read(self.gate, "get_overview", self.args, Mock())
		self.assertEqual(result, ({"state": "calculating"}, self.gate, None))
		self.assertEqual(self.route.call_args_list, [call(self.gate.company, BUILD)] * 2)
		self.assertEqual(fields["route_reasons"], ["company_party"])
		self.entry.assert_called_once_with(self.gate.company)
		self.open.assert_not_called()

	def test_inline_export_rechecks_gate_after_same_build_change(self):
		self.stamps.side_effect = [self.before, *[self.after] * 6]
		self.route.side_effect = [(True, []), (False, ["company_party"])]
		with (
			patch.object(lists, "list_source"),
			patch.object(export, "_select_for_inline_export") as select_inline,
		):
			self.assertEqual(self.read_export(), (None, 0))
		self.assertEqual(self.route.call_args_list, [call(self.gate.company, BUILD)] * 2)
		self.entry.assert_called_once_with(self.gate.company)
		self.open.assert_called_once_with(self.gate.company)
		select_inline.assert_not_called()

	def test_readers_stop_after_two_same_build_changes(self):
		for read in (self.read_overview, self.read_export):
			with self.subTest(read=read.__name__):
				self.stamps.side_effect = [self.before, *[self.after] * 3, *[self.final] * 3]
				self.entry.reset_mock()
				self.route.reset_mock()
				with self.assertRaises(errors.TemporarilyUnavailable):
					read()
				self.assertEqual(self.route.call_args_list, [call(self.gate.company, BUILD)] * 2)
				self.entry.assert_called_once_with(self.gate.company)
				self.open.assert_not_called()

	def test_inline_export_retries_when_open_snapshot_has_new_build(self):
		after = self.after._replace(build_version=BUILD + 1)
		self.stamps.side_effect = [self.before] * 3 + [after] * 8
		self.open.return_value = SimpleNamespace(build_version=BUILD + 1)
		source = SimpleNamespace(voucher_types_sql="voucher types", params=(), sql="export rows")
		with (
			patch.object(lists, "list_source", return_value=source),
			patch.object(lists, "_ListRead") as read,
			patch.object(export, "_hidden_map", return_value={}),
			patch.object(export, "_refuse_mask"),
			patch.object(export, "_select_for_inline_export", side_effect=[[], [(1,)]]),
			patch.object(export, "_small_csv", return_value=("csv", 1)) as csv,
		):
			read.return_value.examined_bound.return_value = 1
			read.return_value.sort.return_value = self.args.sort, self.args.order
			self.assertEqual(self.read_export(), ("csv", 1))
		csv.assert_called_once()
		self.entry.assert_called_once_with(self.gate.company)
		self.assertEqual(self.open.call_args_list, [call(self.gate.company)] * 2)
		self.assertEqual(
			self.route.call_args_list, [call(self.gate.company, BUILD), call(self.gate.company, BUILD + 1)]
		)

	def test_inline_export_rejects_build_mismatch_when_stamp_cannot_advance(self):
		self.stamps.return_value = self.before
		self.open.return_value = SimpleNamespace(build_version=BUILD + 1)
		with self.assertRaises(errors.TemporarilyUnavailable):
			self.read_export()
		self.entry.assert_not_called()

	def read_overview(self):
		return overview.routed_read(self.gate, "get_overview", self.args, Mock())

	def read_export(self):
		return export._read_export(self.gate, self.args, "Receivable", "Sales Invoice")


class TestCompanyPartyDelta(CompanyPartyCase):
	"""Use committed fixtures so the writer lock can see the Index State row."""

	def setUp(self):
		self.committed = False
		self.enterContext(patch.object(frappe, "enqueue"))
		self.enterContext(patch.object(delta.switches, "triggers_allowed", return_value=False))
		super().setUp()

	def clean_fixtures(self):
		if not self.committed:
			super().clean_fixtures()

	def register_committed_cleanup(self):
		self.committed = True
		self.addCleanup(metrics._reset_queue)
		self.addCleanup(frappe.db.commit)
		self.addCleanup(self.delete_fixture_rows)
		self.addCleanup(self.delete_user)
		self.addCleanup(self.delete_index_rows)
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(self.admin)

	def delete_index_rows(self):
		for doctype in (DOCTYPE_OPEN_DAY, DOCTYPE_OPEN_ITEM, DOCTYPE_STATE):
			frappe.db.delete(doctype, {"company": self.fx.company})

	def delete_user(self):
		frappe.db.delete("User Permission", {"user": self.user})
		try:
			frappe.delete_doc("User", self.user, force=True, ignore_permissions=True)
		finally:
			frappe.db.delete(
				"Deleted Document",
				{"deleted_name": self.user, "deleted_doctype": ("in", ("User", "Notification Settings"))},
			)

	def delete_fixture_rows(self):
		for fixture in (self.fx, self.other_fx):
			for doctype, name in reversed(fixture.created):
				frappe.db.delete(doctype, {"name": name})

	def test_same_build_delta_refreshes_a_cached_negative_answer(self):
		self.add_user_permission("Company", self.fx.company)
		self.journal_party("Local", "Employee", self.fx.company)
		self.admin()
		frappe.db.set_value(
			DOCTYPE_STATE,
			self.fx.company,
			{
				"window_set": 1,
				"lmin_receivable": 0,
				"lmax_receivable": 90,
				"lmin_payable": 0,
				"lmax_payable": 90,
				"index_rows": 1,
				**{f"{source}_wm": CLOCK - timedelta(minutes=1) for source in change_sources.SOURCES},
			},
		)
		self.register_committed_cleanup()
		frappe.db.commit()
		with writer_lock(self.fx.company) as held:
			# Warm the cache after the lock grant so both reads use the same writer epoch.
			frappe.set_user(self.user)
			gate = pcal_gate.entry(self.fx.company)
			request = Args(company=gate.company)
			shared = Mock(return_value={"state": "ready"})
			with (
				patch_local("request_cache", defaultdict(dict)),
				patch.object(open_reads, "snapshot", return_value=SimpleNamespace(build_version=BUILD)),
				patch.object(restricted, "answer") as answer,
			):
				first, _, _ = overview.routed_read(gate, "get_overview", request, shared)
				self.assertEqual(first["state"], "ready")
				answer.assert_not_called()
			employee, voucher = self.add_foreign_journal()
			frappe.db.commit()
			outcome = delta.run_delta(gate.company, lock=held)

		self.assertEqual(outcome.status, delta.DONE)
		self.assertTrue(
			frappe.db.exists(
				DOCTYPE_OPEN_ITEM,
				{
					"company": gate.company,
					"build_version": BUILD,
					"voucher_no": voucher,
					"party": employee,
				},
			)
		)
		current = state.get(gate.company)
		self.assertEqual(current.build_version, BUILD)
		self.assertEqual(current.writer_epoch, held.epoch)
		self.assertEqual(current.last_delta_at, CLOCK)
		frappe.set_user(self.user)
		with (
			patch_local("request_cache", defaultdict(dict)),
			patch.object(restricted, "answer", return_value={"state": "calculating"}) as answer,
		):
			second, _, _ = overview.routed_read(gate, "get_overview", request, shared)
		self.assertEqual(second["state"], "calculating")
		answer.assert_called_once_with(gate, "get_overview", request)
		shared.assert_called_once()
		self.assertEqual(self.result(), (False, ["company_party"]))

	def add_foreign_journal(self):
		self.admin()
		self.fx.created.extend(ensure_party_types("Employee"))
		employee = self.fx.insert("Employee", "DeltaEmployee", company=self.other)
		voucher = self.fx.voucher_lines(
			"Journal Entry",
			self.fx.prefix + "DeltaJE",
			[{"suffix": "DeltaPLE", "amount": 35, "party_type": "Employee", "party": employee}],
		)
		return employee, voucher


class TestD7Payable(UnrestrictedCase):
	def setUp(self):
		self.addCleanup(frappe.set_user, frappe.session.user)
		super().setUp()

	def test_role_with_payable_report_and_without_payment_ledger_read_keeps_shared_side(self):
		self.admin()
		role = frappe.get_doc(doctype="Role", role_name=self.fx.prefix + "Payable").insert(
			ignore_permissions=True
		)
		user = self.fx.user(role=role.name)
		frappe.get_doc("User", user).add_roles("Jarvis User")
		self.addCleanup(frappe.clear_cache, user=user)
		report = "Accounts Payable"
		frappe.get_doc(doctype="Custom Role", report=report, roles=[{"role": role.name}]).insert(
			ignore_permissions=True
		)
		frappe.clear_document_cache("Report", report)
		frappe.clear_cache()
		for doctype in (*pcal_gate._READ_DOCTYPES, "Company"):
			frappe.get_doc(
				doctype="Custom DocPerm",
				parent=doctype,
				role=role.name,
				read=1,
				report=int(doctype == "Purchase Invoice"),
			).insert(ignore_permissions=True)
			frappe.clear_cache(doctype=doctype)
		state.create(self.fx.company)
		frappe.db.set_value(DOCTYPE_STATE, self.fx.company, "build_version", BUILD)
		self.fx.insert(
			DOCTYPE_OPEN_DAY,
			"Due",
			company=self.fx.company,
			build_version=BUILD,
			side="Payable",
			date_basis="due",
			day=CLOCK.date(),
			kind="due",
			open_company=125,
			item_count=1,
			voucher_count=1,
		)
		frappe.clear_cache(user=user)
		frappe.set_user(user)
		self.assertTrue(permissions.can_run_standard_report(report))
		self.assertFalse(frappe.has_permission("Payment Ledger Entry", "read", ignore_share_permissions=True))
		gate = pcal_gate.entry(self.fx.company)
		self.assertEqual(gate.status["Payable"], pcal_gate.OPEN)
		snap = open_reads.OpenSnapshot(
			gate.company,
			state.get(gate.company),
			state.SeenSet(),
			CLOCK.date(),
			updating.UpdatingSet(frozenset(), frozenset(), None, False),
		)
		with (
			patch.object(open_reads, "snapshot", return_value=snap),
			patch.object(restricted, "answer") as answer,
		):
			figures, _, _ = overview.routed_read(
				gate, "get_overview", Args(company=gate.company), lambda gate, snap: open_reads.overview(snap)
			)
		answer.assert_not_called()
		self.assertEqual(figures["Payable"].total.amount, Decimal("125"))

	def test_standard_purchase_user_has_report_but_payable_side_is_forbidden(self):
		self.admin()
		user = self.fx.user(role="Purchase User")
		self.addCleanup(frappe.clear_cache, user=user)
		frappe.set_user(user)
		permissions.require_company(self.fx.company)
		self.assertTrue(permissions.can_run_standard_report("Accounts Payable"))
		self.assertFalse(frappe.has_permission("Payment Entry", "read", ignore_share_permissions=True))
		self.assertFalse(frappe.has_permission("Journal Entry", "read", ignore_share_permissions=True))
		self.assertEqual(pcal_gate._side_status(self.fx.company, "Payable"), pcal_gate.FORBIDDEN)


class TestFiveConditions(UnrestrictedCase):
	def test_plain_accounts_user_unrestricted(self):
		unrestricted, reasons = self.result()
		self.assertEqual((unrestricted, reasons), (True, []))

	def test_distinct_types_reads_only_the_two_allowlisted_columns(self):
		"""SEC-n6: the column is formatted into SQL, so any other name is refused before a query runs."""
		for column in ("voucher_type", "party_type"):
			self.assertIsInstance(pcal_gate._distinct_types(column, self.fx.company, 0), frozenset)
		with patch.object(frappe.db, "sql_list") as sql_list:
			for column in ("name", "voucher_type, name", "1; DROP TABLE x"):
				with self.assertRaises(ValueError):
					pcal_gate._distinct_types(column, self.fx.company, 1)
			sql_list.assert_not_called()

	def test_territory_user_permission_restricted(self):
		self.admin()
		territory = self.fx.insert(
			"Territory", "T", territory_name=self.fx.prefix + "T", parent_territory="All Territories"
		)
		self.add_user_permission("Territory", territory)
		self.assertIn("user_permission", self.reasons())

	def test_company_user_permission_two_companies_unrestricted(self):
		other = CalendarFixtures()
		self.add_user_permission("Company", self.fx.company)
		self.add_user_permission("Company", other.company)
		with patch.object(permission_hooks, "_restriction_configured", return_value=False):
			self.assertEqual(self.result(), (True, []))
			self.assertEqual(self.result(other.company), (True, []))

	def test_company_not_in_the_users_company_permissions_restricted(self):
		other = CalendarFixtures()
		self.add_user_permission("Company", other.company)
		with self.assertRaises(errors.LedgerScoped):
			self.result()

	def test_company_permission_routes_without_a_ledger_company_link(self):
		other = CalendarFixtures()
		self.add_user_permission("Company", other.company)
		from erpnext.accounts import utils

		link_fields = utils.get_link_fields_grouped_by_option

		def without_company(doctype):
			return {option: fields for option, fields in link_fields(doctype).items() if option != "Company"}

		with patch.object(utils, "get_link_fields_grouped_by_option", side_effect=without_company):
			self.assertIn("company_permission", self.reasons())

	def test_scoped_company_permission_restricted(self):
		self.add_user_permission(
			"Company", self.fx.company, applicable_for="Sales Invoice", apply_to_all_doctypes=0
		)
		with patch.object(permission_hooks, "_restriction_configured", return_value=False):
			self.assertIn("scoped_company_permission", self.reasons())

	def test_customer_has_permission_hook_restricted(self):
		with self.hooks(has_permission={"Customer": [UNAUDITED]}):
			self.assertIn("permission_hook", self.reasons())

	def test_query_hook_on_each_fixed_doctype_restricted(self):
		fixed = ("Account", "Sales Invoice", "Purchase Invoice", "Journal Entry", "Payment Entry")
		fixed += ("Payment Ledger Entry", "GL Entry", "*", "Customer", "Supplier")
		for doctype in fixed:
			for kind, path in (
				("permission_query_conditions", UNAUDITED_QUERY),
				("has_permission", UNAUDITED),
			):
				with self.subTest(doctype=doctype, kind=kind), self.hooks(**{kind: {doctype: [path]}}):
					self.assertIn("permission_hook", self.reasons())

	def test_hook_on_an_unrelated_doctype_does_not_count(self):
		with self.hooks(has_permission={"Note": [UNAUDITED]}):
			self.assertEqual(self.result(), (True, []))

	def test_permission_query_server_script_restricted(self):
		with self.server_script_queries("Sales Invoice"):
			self.assertIn("server_script_query", self.reasons())

	def test_server_script_on_an_unrelated_doctype_does_not_count(self):
		with self.server_script_queries("Note"):
			self.assertEqual(self.result(), (True, []))

	@major_only("16", pair="single:v15 registers no Company Restriction hook and has no pins for it")
	def test_v16_customer_restriction_hook_inert_only_when_audited_and_unconfigured(self):
		hooks = frappe.get_hooks("permission_query_conditions", {})
		self.assertEqual(hooks.get("Customer"), [COMPANY_RESTRICTION + "get_permission_query_conditions"])
		self.add_user_permission("Company", self.fx.company)
		with patch.object(permission_hooks, "_restriction_configured", return_value=False):
			self.assertEqual(self.result(), (True, []))
		# a Company Restriction is configured and the user has a Company permission: the hook can narrow
		with patch.object(permission_hooks, "_restriction_configured", return_value=True):
			self.assertIn("permission_hook", self.reasons())
		# an unaudited hook next to the audited one
		with (
			patch.object(permission_hooks, "_restriction_configured", return_value=False),
			self.hooks(has_permission={"Customer": [COMPANY_RESTRICTION + "has_permission", UNAUDITED]}),
		):
			self.assertIn("permission_hook", self.reasons())

	@major_only("16", pair="single:v15 registers no Company Restriction hook and has no pins for it")
	def test_audited_hook_without_a_company_permission_is_inert_even_when_configured(self):
		with patch.object(permission_hooks, "_restriction_configured", return_value=True):
			self.assertEqual(self.result(), (True, []))

	def test_pin_drift_restricted(self):
		audited = COMPANY_RESTRICTION + "has_permission"
		with (
			self.hooks(has_permission={"Customer": [audited]}),
			patch.object(compatibility, "reader_pin_drift", return_value=[audited]) as drift,
		):
			reasons = self.reasons()
		self.assertIn("permission_hook", reasons)
		self.assertIn("drift", reasons)
		drift.assert_called_with(eligibility.AUDITED_SOURCE_NAMES)
		self.assertIn(("permission_drift", self.digest()), self.queued())

	def test_unknown_hook_shape_restricted_with_drift(self):
		with self.hooks(has_permission={"Customer": 7}):
			reasons = self.reasons()
		self.assertIn("permission_hook", reasons)
		self.assertIn("drift", reasons)

	def test_if_owner_read_restricted(self):
		real = pcal_gate.get_role_permissions

		def owner_only(meta, *args, **kwargs):
			perms = dict(real(meta, *args, **kwargs))
			return {**perms, "if_owner": {"read": 1}} if meta.name == "Sales Invoice" else perms

		with patch.object(pcal_gate, "get_role_permissions", owner_only):
			self.assertIn("owner_only", self.reasons())

	def test_if_owner_on_write_only_does_not_count(self):
		real = pcal_gate.get_role_permissions

		def owner_write(meta, *args, **kwargs):
			perms = dict(real(meta, *args, **kwargs))
			return {**perms, "if_owner": {"write": 1}} if meta.name == "Sales Invoice" else perms

		with patch.object(pcal_gate, "get_role_permissions", owner_write):
			self.assertEqual(self.result(), (True, []))

	def test_shared_only_restricted(self):
		with self.shared_only("Sales Invoice"):
			reasons = self.reasons()
		self.assertIn("shared_only", reasons)

	def test_shared_only_custom_party_type_restricted(self):
		self.index_row("Sales Invoice", "Shareholder")
		with self.shared_only("Shareholder"):
			self.assertIn("shared_only", self.reasons())
		# the same doctype is not in the company's index: it is not part of the test
		with self.shared_only("Note"):
			self.assertEqual(self.result(), (True, []))

	def test_shared_only_el_voucher_type_restricted(self):
		self.index_row("Expense Claim", "Shareholder")
		with self.shared_only("Expense Claim"):
			self.assertIn("shared_only", self.reasons())

	def test_unreadable_doctype_restricted(self):
		real = frappe.has_permission

		def has_permission(doctype=None, ptype="read", *args, **kwargs):
			return False if doctype == "Purchase Invoice" else real(doctype, ptype, *args, **kwargs)

		with patch("frappe.has_permission", has_permission):
			self.assertIn("unreadable", self.reasons())

	def test_masked_field_restricted(self):
		self.set_permlevel("Sales Invoice", "due_date")
		self.assertIn("masked_field", self.reasons())

	def test_masked_payment_schedule_field_restricted(self):
		self.set_permlevel("Payment Schedule", "due_date")
		self.assertIn("masked_field", self.reasons())

	def test_masked_el_voucher_field_restricted(self):
		self.set_permlevel("Expense Claim", "posting_date")
		self.assertEqual(self.result(), (True, []))  # not in the index: not part of the test
		self.index_row("Expense Claim", "Shareholder")
		self.assertIn("masked_field", self.reasons())

	def test_masked_field_of_a_forbidden_side_is_ignored(self):
		self.admin()
		frappe.get_doc(
			{"doctype": "Custom Role", "report": "Accounts Payable", "roles": [{"role": "System Manager"}]}
		).insert(ignore_permissions=True)
		frappe.clear_document_cache("Report", "Accounts Payable")
		frappe.clear_cache()
		self.set_permlevel("Purchase Invoice", "due_date")
		self.assertEqual(self.result(), (True, []))

	def test_sales_person_user_restricted_both_majors(self):
		sales_person = self.fx.insert(
			"Sales Person", "SP", sales_person_name=self.fx.prefix + "SP", parent_sales_person="Sales Team"
		)
		self.add_user_permission("Sales Person", sales_person)
		reasons = self.reasons()
		self.assertIn("sales_person_rowgate", reasons)
		self.assertIn("user_permission", reasons)

	def test_sales_person_rowgate_alone_restricts(self):
		# condition 5 stands by itself: with condition 1 passing, the row gate still restricts
		with patch.object(pcal_gate, "_has_sales_person_permission", return_value=True):
			self.assertEqual(self.reasons(), ["sales_person_rowgate"])

	def test_no_report_side_forbidden_restricted(self):
		for report in ("Accounts Payable", "Accounts Receivable"):
			self.admin()
			frappe.get_doc(
				{"doctype": "Custom Role", "report": report, "roles": [{"role": "System Manager"}]}
			).insert(ignore_permissions=True)
			frappe.clear_document_cache("Report", report)
		frappe.clear_cache()
		frappe.set_user(self.user)
		self.assertIn("no_open_side", self.reasons())


class TestIndexScope(UnrestrictedCase):
	def test_custom_party_type_in_index_checked(self):
		with self.hooks(has_permission={"Shareholder": [UNAUDITED]}):
			self.assertEqual(self.result(), (True, []))
			self.index_row("Journal Entry", "Shareholder")
			self.assertIn("permission_hook", self.reasons())

	def test_el_voucher_type_in_index_checked(self):
		with self.hooks(permission_query_conditions={"Expense Claim": [UNAUDITED_QUERY]}):
			self.assertEqual(self.result(), (True, []))
			self.index_row("Expense Claim", "Shareholder")
			self.assertIn("permission_hook", self.reasons())

	def test_server_script_on_an_indexed_doctype_restricted(self):
		self.index_row("Expense Claim", "Shareholder")
		with self.server_script_queries("Expense Claim"):
			self.assertIn("server_script_query", self.reasons())

	def test_index_of_another_company_or_build_is_not_read(self):
		other = CalendarFixtures()
		self.index_row("Expense Claim", "Shareholder", company=other.company)
		self.index_row("Expense Claim", "Shareholder", build=BUILD + 1, voucher_no="other build")
		with self.hooks(has_permission={"Expense Claim": [UNAUDITED], "Shareholder": [UNAUDITED]}):
			self.assertEqual(self.result(), (True, []))

	def test_empty_party_type_is_skipped(self):
		self.index_row("Journal Entry", "")
		self.index_row("Journal Entry", None, voucher_no="no party")
		self.assertEqual(self.result(), (True, []))

	def test_no_build_reads_no_index(self):
		self.index_row("Expense Claim", "Shareholder")
		with self.hooks(has_permission={"Expense Claim": [UNAUDITED]}):
			self.assertEqual(self.result(build=0), (True, []))


class TestFailClosed(UnrestrictedCase):
	def test_evaluator_error_restricted_and_alert(self):
		with patch.object(pcal_gate, "get_user_permissions", side_effect=RuntimeError("boom")):
			unrestricted, reasons = self.result()
		self.assertFalse(unrestricted)
		self.assertEqual(reasons, ["drift", "evaluator_error"])
		queued = self.queued()
		self.assertEqual(list(queued), [("permission_drift", self.digest())])
		self.assertNotIn("boom", queued[("permission_drift", self.digest())])

	def test_unknown_doctype_in_the_index_restricted(self):
		self.index_row("No Such Doctype", None)
		unrestricted, reasons = self.result()
		self.assertFalse(unrestricted)
		self.assertIn("evaluator_error", reasons)

	def test_user_permissions_of_an_unknown_shape_restricted(self):
		with patch.object(pcal_gate, "get_user_permissions", return_value=["Territory"]):
			self.assertIn("evaluator_error", self.reasons())

	def test_job_deadline_is_not_swallowed(self):
		with patch.object(pcal_gate, "get_user_permissions", side_effect=JobTimeoutException()):
			with self.assertRaises(JobTimeoutException):
				self.result()

	def test_lost_transaction_is_not_swallowed(self):
		with patch.object(pcal_gate, "get_user_permissions", side_effect=frappe.QueryDeadlockError()):
			with self.assertRaises(frappe.QueryDeadlockError):
				self.result()

	def test_clean_test_queues_no_alert(self):
		self.result()
		self.assertEqual(self.queued(), {})


class TestRowGate(UnrestrictedCase):
	def setUp(self):
		super().setUp()
		self.names = {"A-1", "A-2", "A-3"}

	def test_visible_uses_the_row_gate(self):
		with patch.object(permissions, "visible_names", return_value={"A-1"}) as gate:
			self.assertEqual(pcal_gate.visible("Sales Invoice", self.names), ({"A-1"}, False))
		gate.assert_called_once_with("Sales Invoice", self.names)

	def test_real_invoice_visibility(self):
		self.admin()
		name = self.fx.invoice(side="Receivable")
		frappe.set_user(self.user)
		self.assertEqual(pcal_gate.visible("Sales Invoice", {name, "no-such-invoice"}), ({name}, False))

	def test_batch_refusal_falls_back_per_doc(self):
		calls = []

		def per_doc(doctype, allowed, ptype):
			calls.append((doctype, set(allowed), ptype))
			return {"A-2"}

		with (
			patch.object(permissions, "effective_hooks", return_value={"Sales Invoice": ["x"]}),
			patch.object(pcal_gate, "_query_allowed", return_value=set(self.names)),
			patch.object(frappe, "only_has_select_perm", return_value=False),
			patch.object(
				batch_permission, "batch_visible", side_effect=CalendarSourceUnavailable("mode_changed")
			),
			patch.object(permissions, "_visible_names_per_doc", per_doc),
		):
			result = pcal_gate.visible("Sales Invoice", self.names)
		self.assertEqual(result, ({"A-2"}, False))  # never a refusal, never partial
		self.assertEqual(calls, [("Sales Invoice", self.names, "read")])
		self.assertEqual(list(self.queued()), [("permission_drift", self.site_digest())])

	def test_per_doc_fallback_still_applies_the_query_gate(self):
		# the names the query gate hides never reach the per-document check
		seen = []
		with (
			patch.object(permissions, "effective_hooks", return_value={"Sales Invoice": ["x"]}),
			patch.object(pcal_gate, "_query_allowed", return_value={"A-1"}),
			patch.object(frappe, "only_has_select_perm", return_value=False),
			patch.object(batch_permission, "batch_visible", side_effect=CalendarSourceUnavailable()),
			patch.object(
				permissions,
				"_visible_names_per_doc",
				lambda d, allowed, p: seen.append(set(allowed)) or allowed,
			),
		):
			result = pcal_gate.visible("Sales Invoice", self.names)
		self.assertEqual(result, ({"A-1"}, False))
		self.assertEqual(seen, [{"A-1"}])

	def test_gate_error_fail_closed_partial(self):
		with patch.object(permissions, "visible_names", side_effect=RuntimeError("boom")):
			self.assertEqual(pcal_gate.visible("Sales Invoice", self.names), (set(), True))

	def test_gate_stop_marks_partial(self):
		with patch.object(permissions, "visible_names", side_effect=TimeoutError()):
			self.assertEqual(pcal_gate.visible("Sales Invoice", self.names), (set(), True))

	def test_failing_fallback_marks_partial(self):
		with (
			patch.object(permissions, "effective_hooks", return_value={"Sales Invoice": ["x"]}),
			patch.object(pcal_gate, "_query_allowed", return_value=set(self.names)),
			patch.object(frappe, "only_has_select_perm", return_value=False),
			patch.object(batch_permission, "batch_visible", side_effect=CalendarSourceUnavailable()),
			patch.object(permissions, "_visible_names_per_doc", side_effect=RuntimeError("boom")),
		):
			self.assertEqual(pcal_gate.visible("Sales Invoice", self.names), (set(), True))

	def test_job_deadline_in_the_row_gate_is_not_swallowed(self):
		with patch.object(permissions, "visible_names", side_effect=JobTimeoutException()):
			with self.assertRaises(JobTimeoutException):
				pcal_gate.visible("Sales Invoice", self.names)

	def test_empty_names_visible_nothing(self):
		self.assertEqual(pcal_gate.visible("Sales Invoice", set()), (set(), False))


class TestSelectOnly(UnrestrictedCase):
	"""A `select`-only user passes Frappe's row gate but may not read the amount fields: Frappe drops them
	(v16 `query.py` skips child fields, v15 `db_query` removes them). The gate must say hidden, never zero."""

	def setUp(self):
		super().setUp()
		self.admin()
		self.role = frappe.get_doc({"doctype": "Role", "role_name": self.fx.prefix + "SelectOnly"}).insert(
			ignore_permissions=True
		)
		# select, not read, on Sales Invoice; read on what else the user needs to get in
		frappe.get_doc(
			{
				"doctype": "Custom DocPerm",
				"parent": "Sales Invoice",
				"role": self.role.name,
				"read": 0,
				"select": 1,
			}
		).insert(ignore_permissions=True)
		for doctype in (
			"Purchase Invoice",
			"Payment Entry",
			"Journal Entry",
			"Company",
			"Customer",
			"Supplier",
		):
			self.grant_read(doctype)
		self.select_user = self.fx.user(role=self.role.name)
		frappe.get_doc("User", self.select_user).add_roles("Jarvis User")
		frappe.clear_cache(doctype="Sales Invoice")
		frappe.clear_cache(user=self.select_user)
		frappe.local.role_permissions = {}
		frappe.set_user(self.select_user)
		# the report roles are not under test here: the user has both reports
		report = patch.object(permissions, "can_run_standard_report", return_value=True)
		report.start()
		self.addCleanup(report.stop)

	def grant_read(self, doctype):
		frappe.get_doc(
			{"doctype": "Custom DocPerm", "parent": doctype, "role": self.role.name, "read": 1, "select": 1}
		).insert(ignore_permissions=True)
		frappe.clear_cache(doctype=doctype)

	def test_select_only_is_what_frappe_calls_select_only(self):
		self.assertTrue(frappe.only_has_select_perm("Sales Invoice"))
		self.assertFalse(frappe.has_permission("Sales Invoice", "read", ignore_share_permissions=True))
		self.assertTrue(frappe.has_permission("Purchase Invoice", "read"))

	def test_select_only_user_is_refused_or_masked(self):
		# the side is refused; the other side, with read, stays open
		gate = pcal_gate.entry(self.fx.company)
		self.assertEqual(gate.status, {"Receivable": "forbidden", "Payable": "ok"})
		self.assertEqual(gate.masked["Receivable"], ())
		# and no side is open when both need a read the user lacks
		frappe.set_user("Administrator")
		frappe.db.set_value(
			"Custom DocPerm",
			{"parent": "Purchase Invoice", "role": self.role.name},
			"read",
			0,
			update_modified=False,
		)
		frappe.clear_cache(doctype="Purchase Invoice")
		frappe.local.role_permissions = {}
		frappe.set_user(self.select_user)
		with self.assertRaises(frappe.PermissionError):
			pcal_gate.entry(self.fx.company)

	def test_select_only_row_gate_removes_rows_and_is_partial(self):
		self.assertEqual(pcal_gate.visible("Sales Invoice", {"A-1"}), (set(), True))

	def test_select_only_user_is_restricted(self):
		reasons = self.reasons()
		self.assertIn("unreadable", reasons)

	def test_dropped_child_field_counts_as_masked(self):
		masked = pcal_gate.masked_fields("Receivable")
		keys = {(m.doctype, m.fieldname) for m in masked}
		schedule = {
			name
			for doctype, name in {(m.doctype, m.fieldname) for m in pcal_gate.mask_list("Receivable")}
			if doctype == "Payment Schedule"
		}
		self.assertTrue(schedule)
		self.assertEqual({name for doctype, name in keys if doctype == "Payment Schedule"}, schedule)
		self.assertIn(("Sales Invoice", "base_grand_total"), keys)
		self.assertEqual(
			pcal_gate.by_voucher_doctype(masked)["Sales Invoice"] >= {("Payment Schedule", "due_date")}, True
		)
		# the other side reads Purchase Invoice: nothing of it is hidden
		self.assertEqual(pcal_gate.masked_fields("Payable"), [])

	@major_only(
		"16", pair="single:v15 drops the fields in db_query, not in query.py; read from source, no v15 site"
	)
	def test_frappe_drops_the_fields_of_a_select_only_user(self):
		self.admin()
		self.fx.invoice(side="Receivable")
		frappe.set_user(self.select_user)
		rows = frappe.get_list(
			"Sales Invoice",
			filters={"company": self.fx.company},
			fields=["name", "base_net_total", "payment_schedule.due_date"],
		)
		self.assertTrue(rows)
		# the query gate lets the names through; the child field and the non-search field are dropped, not refused
		self.assertEqual({tuple(row) for row in rows}, {("name",)})


class TestElVoucherMasks(UnrestrictedCase):
	"""C1-SEC-6 / O30-1: the entry gate masks the fields of the E-l voucher doctypes of the company's current
	build, one doctype at a time."""

	def current_build(self, build=BUILD):
		self.admin()
		state.create(self.fx.company)
		frappe.db.set_value("Jarvis Payment Calendar Index State", self.fx.company, "build_version", build)
		frappe.set_user(self.user)

	def test_masked_field_of_an_el_voucher_doctype_reaches_the_entry_gate(self):
		self.current_build()
		self.index_row("Exchange Rate Revaluation", "Shareholder")
		self.index_row("Dunning", "Shareholder")
		self.set_permlevel("Exchange Rate Revaluation", "posting_date")
		gate = pcal_gate.entry(self.fx.company)
		self.assertEqual(gate.voucher_doctypes, ("Dunning", "Exchange Rate Revaluation"))
		for side in ("Receivable", "Payable"):
			keys = {(m.doctype, m.fieldname) for m in gate.masked[side]}
			self.assertEqual(
				keys, {("Exchange Rate Revaluation", "posting_date")}, side
			)  # other doctypes unaffected
			self.assertEqual(
				pcal_gate.by_voucher_doctype(gate.masked[side]),
				{"Exchange Rate Revaluation": frozenset({("Exchange Rate Revaluation", "posting_date")})},
			)

	def test_unmasked_el_voucher_doctype_adds_nothing(self):
		self.current_build()
		self.index_row("Exchange Rate Revaluation", "Shareholder")
		gate = pcal_gate.entry(self.fx.company)
		self.assertEqual((gate.masked["Receivable"], gate.masked["Payable"]), ((), ()))

	def test_el_voucher_doctype_of_no_current_build_is_not_read(self):
		self.set_permlevel("Exchange Rate Revaluation", "posting_date")
		self.index_row("Exchange Rate Revaluation", "Shareholder")  # no Index State: no current build
		self.assertEqual(pcal_gate.entry(self.fx.company).masked["Receivable"], ())
		self.current_build(BUILD + 1)  # a build with no rows
		gate = pcal_gate.entry(self.fx.company)
		self.assertEqual((gate.masked["Receivable"], gate.voucher_doctypes), ((), ()))

	def test_invoice_doctypes_in_the_index_add_no_duplicate_entries(self):
		self.current_build()
		self.index_row("Sales Invoice", "Customer")
		self.index_row("Purchase Invoice", "Supplier")
		self.set_permlevel("Sales Invoice", "due_date")
		gate = pcal_gate.entry(self.fx.company)
		self.assertEqual(
			[(m.doctype, m.fieldname) for m in gate.masked["Receivable"]], [("Sales Invoice", "due_date")]
		)
		self.assertEqual(gate.masked["Payable"], ())
