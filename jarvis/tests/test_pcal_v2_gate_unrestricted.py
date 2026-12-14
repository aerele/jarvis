"""R1a-AC41: the unrestricted test, the row gate and the drift rule of `pcal_gate` (plan T5, design 5, K-31, B1, S4).

Run: bench --site test_jarvis run-tests --module jarvis.tests.test_pcal_v2_gate_unrestricted
"""

import csv
import hashlib
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

import frappe
from pymysql.err import OperationalError
from rq.timeouts import JobTimeoutException

from jarvis import permission_hooks
from jarvis.api_errors import _split_tag
from jarvis.payment_calendar import (
	batch_permission,
	compatibility,
	eligibility,
	pcal_gate,
	permissions,
	read_log,
	visibility,
)
from jarvis.payment_calendar.errors import CalendarSourceUnavailable
from jarvis.payment_calendar.open_index import change_sources, delta, metrics, state
from jarvis.payment_calendar.open_index.constants import DOCTYPE_OPEN_DAY, DOCTYPE_OPEN_ITEM, DOCTYPE_STATE
from jarvis.payment_calendar.open_index.keys import company_prefix
from jarvis.payment_calendar.open_index.lock import writer_lock
from jarvis.payment_calendar.v2 import (
	constants,
	csv_writer,
	errors,
	export,
	lists,
	masks,
	open_reads,
	overview,
	payload,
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
from jarvis.tests.pcal_v2_mask_fixtures import MaskFixtures
from jarvis.tests.pcal_v2_open_fixtures import CLOCK, freeze_site_time
from jarvis.tests.test_pcal_v2_index_oracle import OracleBase, _ar_rows, _first_fill, _run_delta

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
			"Employee",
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

	def index_row(
		self,
		voucher_type,
		party_type,
		*,
		company=None,
		build=BUILD,
		voucher_no=None,
		party="P",
		side="Receivable",
		account=None,
	):
		"""One Open Item row; only the columns the unrestricted test reads are set."""
		voucher_no = voucher_no or f"{voucher_type}-{party_type}-{build}"
		if account is None:
			account = self.fx.payable if side == "Payable" else self.fx.receivable
		name = hashlib.sha1(f"{company or self.fx.company}|{build}|{voucher_no}".encode()).hexdigest()
		frappe.db.sql(
			f"""INSERT INTO `tab{DOCTYPE_OPEN_ITEM}`
			(name, creation, modified, modified_by, owner, docstatus, idx, company, build_version, side,
			 voucher_type, voucher_no, party_type, party, account)
			VALUES (%s, NOW(), NOW(), 'Administrator', 'Administrator', 0, 0, %s, %s, %s, %s, %s, %s, %s, %s)""",
			(
				name,
				company or self.fx.company,
				build,
				side,
				voucher_type,
				voucher_no,
				party_type,
				party,
				account,
			),
		)

	def set_permlevel(self, doctype, fieldname, level=2):
		self.admin()
		setter = frappe.get_doc(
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
		return setter.name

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
			if doctype in doctypes and ptype in ("read", "select") and not args and not kwargs.get("doc"):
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

	def journal_party(self, suffix, party_type, company, *, side="Receivable"):
		self.admin()
		party = self.fx.insert(party_type, suffix, company=company)
		voucher = self.fx.insert("Journal Entry", "JE-" + suffix, company=self.fx.company, docstatus=1)
		self.index_row("Journal Entry", party_type, voucher_no=voucher, party=party, side=side)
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


class TestPartyPermissionBoundary(TestCase):
	def setUp(self):
		self.company = "Company"
		self.user = "accountant@example.com"
		self.vouchers = {"Journal Entry"}
		self.parties = {"Employee"}
		self.select_only = {"Employee", "Note"}
		self.no_access = set()
		self.enterContext(patch.object(pcal_gate, "get_user_permissions", return_value={}))
		self.enterContext(patch.object(pcal_gate, "_side_status", return_value=pcal_gate.OPEN))
		self.enterContext(patch.object(pcal_gate, "_has_sales_person_permission", return_value=False))
		self.enterContext(patch.object(pcal_gate, "_hook_reasons", return_value=set()))
		self.real_mask_reasons = pcal_gate._mask_reasons
		self.mask_reasons = self.enterContext(patch.object(pcal_gate, "_mask_reasons", return_value=set()))
		self.enterContext(
			patch.object(pcal_gate, "get_server_script_map", return_value={"permission_query": {}})
		)
		self.enterContext(
			patch.object(frappe, "get_meta", side_effect=lambda name: SimpleNamespace(name=name))
		)
		self.enterContext(patch.object(pcal_gate, "get_role_permissions", return_value={}))
		self.enterContext(patch.object(frappe, "has_permission", side_effect=self.has_permission))
		self.enterContext(
			patch("erpnext.accounts.utils.get_party_types_from_account_type", return_value=["Employee"])
		)
		self.enterContext(
			patch.object(
				pcal_gate, "_index_doctypes", side_effect=lambda *a, **kw: (self.vouchers, self.parties)
			)
		)

	def has_permission(self, doctype, ptype, **kwargs):
		return doctype not in self.no_access and (ptype == "select" or doctype not in self.select_only)

	def reasons(self, build=BUILD):
		return pcal_gate._restriction_reasons(self.company, build, conn=None, actor=self.user)

	def employee_row(self, *, party_type="Employee", party="local"):
		return frappe._dict(
			voucher_type="Journal Entry", voucher_no="journal", party_type=party_type, party=party
		)

	def test_select_only_employee_does_not_force_restricted_routing(self):
		self.assertEqual(self.reasons(), set())

	def test_select_only_employee_still_passes_through_the_party_query(self):
		local = self.employee_row()
		foreign = self.employee_row(party="foreign")
		with patch.object(
			permissions, "visible_names", side_effect=lambda _, names: set(names) - {"foreign"}
		):
			self.assertEqual(
				restricted.visible_rows(self.company, "Payable", [local, foreign], None, voucher_doctypes=()),
				([local], False),
			)

	def test_no_employee_access_keeps_routing_and_row_gate_closed(self):
		self.no_access.add("Employee")
		self.assertIn("unreadable", self.reasons())
		with patch.object(permissions, "visible_names", side_effect=lambda _, names: set(names)):
			self.assertEqual(
				restricted.visible_rows(
					self.company, "Payable", [self.employee_row()], None, voucher_doctypes=()
				),
				([], True),
			)

	def test_select_only_extra_voucher_uses_ledger_rule(self):
		self.vouchers.add("Note")
		with (
			patch_local("db", SimpleNamespace(exists=lambda *_: True)),
			patch.object(pcal_gate, "_party_types", return_value=frozenset()),
			patch.object(pcal_gate, "_report_guard", return_value=({}, "ok")),
			patch.object(pcal_gate, "has_unrestricted_read_access", return_value=True),
			patch.object(pcal_gate, "_ref_masked", return_value=False),
		):
			self.assertNotIn("unreadable", self.reasons())

	def test_entry_and_unrestricted_run_timed_guard_once_after_statement_timeout(self):
		self.vouchers.add("Note")
		self.enterContext(patch_local("session", SimpleNamespace(user=self.user)))
		self.enterContext(patch_local("initialised", True))
		self.enterContext(patch_local("request_cache", defaultdict(dict)))
		self.enterContext(
			patch_local("db", SimpleNamespace(exists=lambda *_: True, is_interface_error=lambda _: False))
		)
		self.enterContext(patch.object(pcal_gate.access, "refresh_actor_access", return_value=self.user))
		self.enterContext(patch.object(pcal_gate.permissions, "require_company"))
		self.enterContext(patch.object(pcal_gate, "require_ledger"))
		self.enterContext(patch.object(state, "get", return_value=SimpleNamespace(build_version=BUILD)))
		self.enterContext(patch.object(pcal_gate, "indexed_master_masks"))
		self.enterContext(patch.object(pcal_gate, "masked_fields", return_value=()))
		self.enterContext(patch.object(pcal_gate, "_party_types", return_value=frozenset()))
		self.enterContext(patch.object(pcal_gate, "has_unrestricted_read_access", return_value=True))
		self.enterContext(patch.object(pcal_gate, "_ref_masked", return_value=False))
		# The request must memoize the denial even when there is no Redis cache key.
		self.enterContext(patch.object(pcal_gate, "_guard_stamp", return_value=None))
		with (
			patch.object(pcal_gate, "select", side_effect=OperationalError(1969, "timed out")) as query,
			patch.object(frappe, "logger") as logger,
		):
			gate = pcal_gate.entry(self.company)
			self.assertEqual(
				(gate.ledger_types, gate.ledger_withheld, gate.ledger_guard), (set(), ("Note",), "error")
			)
			self.assertEqual(pcal_gate.unrestricted(self.company, BUILD), (False, ["unreadable"]))
		query.assert_called_once()
		self.assertEqual(query.call_args.args[1]["seconds"], constants.SYNC_STATEMENT_S)
		logger.return_value.warning.assert_called_once_with(
			"pcal2 ledger guard failed class=%s", "OperationalError"
		)

	def test_select_only_overlap_keeps_voucher_rule_in_routing_and_row_gate(self):
		self.vouchers.add("Note")
		self.parties.add("Note")
		self.assertIn("unreadable", self.reasons())
		with patch.object(permissions, "visible_names", side_effect=lambda _, names: set(names)):
			self.assertEqual(
				restricted.visible_rows(
					self.company,
					"Payable",
					[self.employee_row(party_type="Note")],
					None,
					voucher_doctypes=self.vouchers,
				),
				([], True),
			)

	def test_select_only_core_voucher_stays_unreadable(self):
		self.select_only.add("Journal Entry")
		self.assertIn("unreadable", self.reasons())
		self.assertEqual(pcal_gate.visible("Journal Entry", {"journal"}), (set(), True))

	def test_receivable_mask_list_excludes_supplier_when_its_rows_are_payable(self):
		self.no_access = {"Supplier"}
		with (
			patch.object(frappe, "db", SimpleNamespace(exists=lambda *a: True)),
			patch.object(frappe, "get_meta", side_effect=self.party_meta),
			patch.object(pcal_gate, "_", side_effect=str),
			patch.object(pcal_gate, "select", return_value=[]) as select,
		):
			self.assertEqual({field.doctype for field in pcal_gate.mask_list("Receivable")}, {"Customer"})
			access = overview.read_access(self.gate(), BUILD)
			self.assertEqual(access["receivable"], {"status": "ok", "hidden": {}, "masked": []})
			self.assertEqual({field["doctype"] for field in access["payable"]["masked"]}, {"Supplier"})
			self.assertEqual(select.call_args.args[1], (self.company, BUILD, "Supplier", "Receivable"))

	def gate(self):
		return pcal_gate.Gate(
			self.company, self.user, {"Receivable": "ok", "Payable": "ok"}, {}, False, ("Journal Entry",)
		)

	def test_overview_reuses_the_entry_mask_query_on_the_read_build(self):
		self.select_only = {"Supplier"}
		self.mask_reasons.side_effect = self.real_mask_reasons
		stamp = pcal_gate.IndexStamp(1, BUILD, CLOCK, CLOCK, 0)
		current = state.IndexState(build_version=BUILD)
		snap = open_reads.OpenSnapshot(self.company, current, state.SeenSet.dropped_set(), CLOCK.date())
		db = SimpleNamespace(exists=lambda *a: True, get_value=lambda *a: "USD")
		with (
			patch_local("session", frappe._dict(user=self.user)),
			patch_local("pcal_indexed_master_masks", None),
			patch.object(frappe, "db", db),
			patch.object(frappe, "get_meta", side_effect=self.party_meta),
			patch.object(pcal_gate, "_", side_effect=str),
			patch.object(pcal_gate.access, "refresh_actor_access", return_value=self.user),
			patch.object(permissions, "require_company"),
			patch.object(pcal_gate, "require_ledger"),
			patch.object(pcal_gate, "_side_status", side_effect=("ok", "forbidden") * 2),
			patch.object(state, "get", return_value=current),
			patch.object(pcal_gate, "indexed_voucher_types", return_value=self.vouchers),
			patch.object(pcal_gate, "select", return_value=[]) as select,
			patch.object(snapshot, "stamp", return_value=stamp),
			patch.object(open_reads, "snapshot", return_value=snap) as read,
			patch.object(overview, "now_datetime", return_value=CLOCK),
			patch.object(
				overview.states, "overview_state", return_value=overview.states.StateInfo("preparing")
			),
			patch.object(overview.formats, "share_precision", return_value=2),
		):
			gate = pcal_gate.entry(self.company)
			page = overview.build_overview(gate, False)
		read.assert_called_once_with(self.company)
		self.assertEqual(page["access"]["receivable"]["masked"], [])
		self.assertEqual(select.call_count, 1)
		self.assertEqual(select.call_args.args[1], (self.company, BUILD, "Supplier", "Receivable"))

	def test_party_mask_error_hides_both_masters_and_logs_once(self):
		self.select_only = {"Customer", "Supplier"}
		gate = self.gate()
		gate.status["Payable"] = pcal_gate.FORBIDDEN
		with (
			patch_local("pcal_indexed_master_masks", {}),
			patch.object(
				frappe, "db", SimpleNamespace(exists=lambda *a: True, is_interface_error=lambda _: False)
			),
			patch.object(frappe, "get_meta", side_effect=self.party_meta),
			patch.object(pcal_gate, "_", side_effect=str),
			patch.object(pcal_gate, "select", side_effect=RuntimeError) as select,
			patch.object(frappe, "logger") as logger,
		):
			fields = pcal_gate.indexed_master_masks(self.company, "Receivable", BUILD)
			self.assertEqual({field.doctype for field in fields}, {"Customer", "Supplier"})
			access = overview.read_access(gate, BUILD)["receivable"]
		self.assertCountEqual([field["doctype"] for field in access["masked"]], ["Customer", "Supplier"])
		party_masks = masks.party_field_masks(access["masked"])
		for master in ("Customer", "Supplier"):
			row = self.employee_row(party_type=master, party=master)
			row.update(row_kind="due", company={}, party_name=master)
			shown = payload._row_payload(row, access["hidden"], "ready", 2, party_masks=party_masks)
			self.assertIsNone(shown["party"])
			self.assertIsNone(shown["party_name"])
		select.assert_called_once()
		logger.assert_called_once_with("payment_calendar")
		logger.return_value.warning.assert_called_once_with(
			"pcal2 party mask failed class=%s", "RuntimeError"
		)

	def test_party_mask_rechecks_when_the_same_build_changes(self):
		self.select_only = {"Supplier"}
		before = pcal_gate.IndexStamp(1, BUILD, CLOCK, CLOCK, 0)
		after = before._replace(modified=CLOCK + timedelta(seconds=1))
		with (
			patch_local("pcal_indexed_master_masks", {}),
			patch.object(frappe, "db", SimpleNamespace(exists=lambda *a: True)),
			patch.object(frappe, "get_meta", side_effect=self.party_meta),
			patch.object(pcal_gate, "_", side_effect=str),
			patch.object(pcal_gate, "select", side_effect=([], [1])) as select,
			patch.object(snapshot, "stamp", side_effect=(before, after, after, after)),
		):
			fields = snapshot.consistent(
				self.company, lambda: pcal_gate.indexed_master_masks(self.company, "Receivable", BUILD)
			)
		self.assertEqual([field.doctype for field in fields], ["Supplier"])
		self.assertEqual(select.call_count, 2)

	def test_select_only_party_rows_keep_amounts_and_hide_the_matching_party(self):
		gate = self.gate()
		for side, invoice, master, other, build, indexed in (
			("Receivable", "Sales Invoice", "Customer", "Supplier", BUILD, True),
			("Payable", "Purchase Invoice", "Supplier", "Customer", BUILD, True),
			("Receivable", None, "Supplier", "Customer", BUILD, True),
			("Receivable", None, "Supplier", "Customer", BUILD, False),
			("Receivable", None, "Supplier", "Customer", 0, False),
		):
			with (
				self.subTest(side=side, master=master, build=build, indexed=indexed),
				patch_local("request_cache", defaultdict(dict)),
				patch_local("pcal_indexed_master_masks", {}),
				patch_local("pcal_v2_metrics", {}) as fields,
				patch.object(frappe, "db", SimpleNamespace(exists=lambda *a: True)),
				patch.object(frappe, "get_meta", side_effect=self.party_meta),
				patch.object(pcal_gate, "_", side_effect=str),
				patch.object(permissions, "visible_names", side_effect=lambda _, names: set(names)),
				patch.object(
					pcal_gate,
					"_side_status",
					side_effect=lambda company, candidate: (
						pcal_gate.OPEN if candidate == side else pcal_gate.FORBIDDEN
					),
				),
				patch.object(
					pcal_gate,
					"select",
					side_effect=lambda query, params, **kwargs: (
						[1] if indexed and params == (self.company, build, master, side) else []
					),
				),
			):
				self.select_only = {master}
				self.parties = {master, other}
				self.mask_reasons.side_effect = self.real_mask_reasons
				expected_masters = {master} if indexed else set()
				self.assertEqual(self.reasons(build), {"masked_field"} if indexed else set())
				rows = [
					{
						**self.employee_row(party_type=party, party=party),
						"row_kind": "due",
						"party_name": party,
						"company": {"outstanding": Decimal("12")},
					}
					for party in (master, other)
				]
				visible, partial = restricted.visible_rows(
					self.company, side, rows, None, voucher_doctypes=gate.voucher_doctypes
				)
				self.assertEqual(visible, rows)
				self.assertFalse(partial)
				access = overview.read_access(gate, build)
				hidden = access[side.lower()]["hidden"]
				self.assertEqual(
					{field["doctype"] for field in access[side.lower()]["masked"]}, expected_masters
				)
				expected_types = {"Journal Entry", "Payment Entry"} | ({invoice} if invoice else set())
				self.assertEqual(set(hidden.get("party", ())), expected_types if indexed else set())
				head = payload.header(self.company, "ready", access=access, today=CLOCK.date(), as_of=CLOCK)
				list_args = dict(
					kind="overdue_and_today",
					side=side.lower(),
					currency="USD",
					p=2,
					open_state="ready",
					counts={},
					totals=payload.ListTotals(2, None, None, None, Decimal("24"), {"Journal Entry"}),
					rows=visible,
					formats={},
					candidates={},
					sort="date",
					order="asc",
					page=1,
					page_size=10,
				)
				if not indexed:
					with self.assertRaises(errors.TemporarilyUnavailable):
						payload.list_payload(head, **{**list_args, "sort": "party"})
					self.assertNotIn("route_reasons", fields)
				result = payload.list_payload(head, **list_args)
				self.assertEqual(fields.get("route_reasons"), ["masked_field"])
				result_access = result["access"][side.lower()]
				self.assertEqual(
					result_access["masked"],
					[
						{
							"doctype": master,
							"fieldname": f"{master.lower()}_name",
							"label": f"{master.lower()}_name",
						}
					],
				)
				self.assertEqual(
					set(result_access["hidden"]["party"]), expected_types if indexed else {"Journal Entry"}
				)
				redacted, shown = result["rows"]
				self.assertIsNone(redacted["party"])
				self.assertIsNone(redacted["party_name"])
				self.assertEqual(shown["party"], other)
				self.assertEqual(shown["party_name"], other)
				self.assertEqual(redacted["company"]["outstanding"], "12.00")

				fields.clear()
				source = lists.ListSource("SELECT ...", (), "due", "")
				with (
					patch.object(csv_writer, "_", side_effect=str),
					patch.object(lists.ListSource, "execute", return_value=[visible]),
					patch.object(lists, "_row_input", side_effect=lambda row: row),
					patch.object(export, "_company_currency", return_value="USD"),
				):
					body, count = export._small_csv(
						gate,
						Args(company=self.company, currency="company"),
						SimpleNamespace(open_state="ready"),
						source,
						{"Journal Entry"},
						hidden,
						SimpleNamespace(side=side, precision=2),
						("date", "asc"),
						pcal_gate.indexed_master_masks(self.company, side, build),
					)
				self.assertEqual(count, 2)
				_, redacted_csv, shown_csv = csv.reader(body.decode("utf-8-sig").splitlines())
				self.assertEqual(redacted_csv[3], "")
				self.assertEqual(shown_csv[3], other)
				self.assertEqual(fields.get("route_reasons"), ["masked_field"])

	@staticmethod
	def party_meta(doctype):
		fields = {
			"Customer": {"customer_name": frappe._dict(fieldname="customer_name", permlevel=0)},
			"Supplier": {"supplier_name": frappe._dict(fieldname="supplier_name", permlevel=0)},
		}
		return SimpleNamespace(istable=False, get_field=fields.get(doctype, {}).get)


class TestCompanyParty(CompanyPartyCase):
	def as_accounts_user(self):
		self.admin()
		self.user = self.fx.user(role="Accounts User")
		frappe.get_doc("User", self.user).add_roles("Jarvis User")
		self.addCleanup(frappe.clear_cache, user=self.user)
		frappe.set_user(self.user)
		self.assertTrue(frappe.only_has_select_perm("Employee"))

	def test_stock_accounts_user_gets_the_shared_employee_payable_total(self):
		self.journal_party("Local", "Employee", self.fx.company, side="Payable")
		self.admin()
		self.fx.insert(
			DOCTYPE_OPEN_DAY,
			"Employee due",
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
		snap = open_reads.OpenSnapshot(
			self.fx.company,
			state.get(self.fx.company),
			state.SeenSet(),
			CLOCK.date(),
			updating.UpdatingSet(frozenset(), frozenset(), None, False),
		)
		expected = open_reads.overview(snap)["Payable"].total.amount
		self.as_accounts_user()
		gate = pcal_gate.entry(self.fx.company)
		self.assertEqual(self.result(), (True, []))
		with patch.object(open_reads, "snapshot", return_value=snap):
			figures, effective_gate, _ = overview.routed_read(
				gate,
				"get_overview",
				Args(company=gate.company),
				lambda _gate, current: open_reads.overview(current),
			)
		self.assertEqual(effective_gate.status["Payable"], pcal_gate.OPEN)
		self.assertEqual(figures["Payable"].total.amount, expected)
		self.assertEqual(expected, Decimal("125"))

	def test_stock_accounts_user_company_permission_keeps_only_local_employee(self):
		local = self.journal_party("Local", "Employee", self.fx.company, side="Payable")
		foreign = self.journal_party("Foreign", "Employee", self.other, side="Payable")
		self.as_accounts_user()
		self.add_user_permission("Company", self.fx.company)
		self.assertEqual(
			restricted.visible_rows(self.fx.company, "Payable", [local, foreign], None, voucher_doctypes=()),
			([local], False),
		)

	def test_employee_row_gate_agrees_with_direct_list_for_cost_center_actor(self):
		row = self.journal_party("Local", "Employee", self.fx.company, side="Payable")
		self.admin()
		center = self.fx.insert(
			"Cost Center", "Center", cost_center_name="Calendar test", company=self.fx.company
		)
		ensure_party_types("Employee")
		self.fx.voucher_lines(
			row.voucher_type,
			row.voucher_no,
			[
				{
					"suffix": "Employee line",
					"posting_date": CLOCK.date(),
					"cost_center": center,
					"party_type": row.party_type,
					"party": row.party,
					"amount": 125,
				}
			],
		)
		self.as_accounts_user()
		gate = pcal_gate.entry(self.fx.company)
		self.assertIn("Payable", gate.allowed_sides)
		for scoped in (False, True):
			with self.subTest(cost_center_scope=scoped):
				if scoped:
					self.add_user_permission("Cost Center", center, hide_descendants=1)
					with self.assertRaises(errors.LedgerScoped):
						pcal_gate.entry(self.fx.company)
					self.assertFalse(visibility.can_view_payment_calendar())
				vouchers = frappe.get_list(
					"Journal Entry", filters={"name": ["in", [row.voucher_no]]}, pluck="name"
				)
				parties = frappe.get_list("Employee", filters={"name": ["in", [row.party]]}, pluck="name")
				report = _ar_rows(self.fx.company, "Payable", False, CLOCK.date())
				expected = [
					(item["voucher_type"], item["voucher_no"], item["party"])
					for item in report
					if item["voucher_no"] in vouchers and item["party"] in parties
				]
				self.assertEqual(expected, [(row.voucher_type, row.voucher_no, row.party)])
				visible, partial = restricted.visible_rows(
					gate.company, "Payable", [row], None, voucher_doctypes=gate.voucher_doctypes
				)
				self.assertEqual(
					[(item.voucher_type, item.voucher_no, item.party) for item in visible], expected
				)
				self.assertFalse(partial)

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
			restricted.visible_rows(gate.company, "Receivable", [local, foreign], None, voucher_doctypes=()),
			([local], False),
		)

	def test_foreign_shareholder_alone_adds_company_party_reason(self):
		self.add_user_permission("Company", self.fx.company)
		foreign = self.journal_party("Foreign", "Shareholder", self.other)
		self.assertIn("company_party", self.reasons())
		self.assertEqual(
			restricted.visible_rows(self.fx.company, "Receivable", [foreign], None, voucher_doctypes=()),
			([], False),
		)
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
					side_effect=lambda key: (
						strict if key == "apply_strict_user_permissions" else setting(key)
					),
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
		self.check_custom_party_company_field("Customer", "Receivable", "Sales Invoice")

	def test_custom_supplier_company_field_routes_book_only_invoice_and_inline_export(self):
		self.check_custom_party_company_field("Supplier", "Payable", "Purchase Invoice")

	def check_custom_party_company_field(self, party_type, side, invoice):
		self.admin()
		self.fx.invoice(paid=100, side=side, schedules=False)
		doc = frappe.get_doc(
			doctype="Custom Field",
			dt=party_type,
			label="Payment Calendar Test Company",
			fieldname="custom_pcal_" + self.fx.prefix[-10:],
			insert_after="represents_company",
			fieldtype="Link",
			options="Company",
		)
		self.addCleanup(self.remove_custom_field, party_type, f"{party_type}-{doc.fieldname}")
		# This test uses the field metadata alone. Frappe can defer the table update.
		with patch.dict(frappe.flags, {"in_create_custom_fields": True}):
			doc.insert(ignore_permissions=True)
		frappe.clear_cache(doctype=party_type)
		self.add_user_permission("Company", self.fx.company)
		gate = pcal_gate.entry(self.fx.company)
		args = Args(company=gate.company)
		fields = {}
		shared = Mock()
		party_meta = frappe.get_meta(party_type)
		with (
			patch_local("request_cache", defaultdict(dict)),
			patch_local("pcal_v2_metrics", fields),
			patch.object(party_meta, "get_link_fields", wraps=party_meta.get_link_fields) as link_fields,
			patch.object(restricted, "answer", return_value={"state": "calculating"}) as answer,
			patch.object(pcal_gate, "party_companies") as party_read,
			patch.object(open_reads, "snapshot", return_value=SimpleNamespace(build_version=BUILD)),
			patch.object(lists, "list_source"),
			patch.object(export, "_select_for_inline_export") as inline_sql,
			patch.object(frappe.permissions, "can_export", side_effect=lambda doctype: doctype == invoice),
		):
			self.assertEqual(self.result(), (False, ["company_party"]))
			self.assertEqual(
				overview.routed_read(gate, "get_overview", args, shared)[0], {"state": "calculating"}
			)
			self.assertEqual(export._read_export(gate, args, side, invoice), (None, 0))
			with patch.object(
				pcal_gate,
				"_side_status",
				side_effect=lambda _company, side: (
					pcal_gate.OPEN if side == "Payable" else pcal_gate.FORBIDDEN
				),
			):
				self.assertEqual(self.result(), (False, ["company_party"]))
		answer.assert_called_once_with(gate, "get_overview", args)
		self.assertEqual(fields, {"source": "restricted", "route_reasons": ["company_party"]})
		link_fields.assert_called_once()
		shared.assert_not_called()
		party_read.assert_not_called()
		inline_sql.assert_not_called()

	def remove_custom_field(self, party_type, name):
		self.admin()
		frappe.delete_doc("Custom Field", name, ignore_permissions=True, delete_permanently=True)
		frappe.clear_cache(doctype=party_type)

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
		self.enterContext(patch.object(export, "_check_invoice_export"))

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
			patch.object(pcal_gate, "indexed_master_masks", return_value=()) as masks,
			patch.object(export, "_hidden_map", return_value={}),
			patch.object(export, "_refuse_mask"),
			patch.object(export, "_select_for_inline_export", side_effect=[[], [(1,)]]),
			patch.object(export, "_small_csv", return_value=("csv", 1)) as csv,
		):
			read.return_value.examined_bound.return_value = 1
			read.return_value.sort.return_value = self.args.sort, self.args.order
			self.assertEqual(self.read_export(), ("csv", 1))
		csv.assert_called_once()
		masks.assert_called_once_with(self.gate.company, "Receivable", BUILD + 1)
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
		for doctype in (*sorted(pcal_gate.VOUCHER_READ_DOCTYPES), "Customer", "Supplier", "Company"):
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
		self.assertTrue(visibility.can_view_payment_calendar())
		self.assertTrue(
			any(pcal_gate._side_status(self.fx.company, side) == pcal_gate.OPEN for side in gate.status)
		)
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
		self.index_row("Expense Claim", "Shareholder", side="Payable")
		with self.shared_only("Expense Claim"):
			self.assertEqual(self.result(), (True, []))

	def test_expense_claim_owner_only_reader_keeps_document_rule(self):
		self.index_row("Expense Claim", "Shareholder", side="Payable")
		self.admin()
		role = self.fx.insert("Role", "ClaimsOwner", role_name=self.fx.prefix + "ClaimsOwner")
		frappe.permissions.setup_custom_perms("Expense Claim")
		frappe.get_doc(
			doctype="Custom DocPerm",
			parent="Expense Claim",
			role=role,
			permlevel=0,
			read=1,
			if_owner=1,
		).insert(ignore_permissions=True)
		frappe.get_doc("User", self.user).add_roles(role)
		frappe.clear_cache(doctype="Expense Claim")
		frappe.set_user(self.user)
		self.assertTrue(pcal_gate._role_read("Expense Claim", self.user))
		self.assertIn("owner_only", self.reasons())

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
		self.admin()
		frappe.get_doc("User", self.user).add_roles("HR User")
		self.set_permlevel("Expense Claim", "posting_date")
		self.assertEqual(self.result(), (True, []))  # not in the index: not part of the test
		self.index_row("Expense Claim", "Shareholder", side="Payable")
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

	def test_no_employee_select_or_read_keeps_employee_rows_hidden(self):
		self.admin()
		frappe.db.set_value(
			"Custom DocPerm",
			{"parent": "Sales Invoice", "role": self.role.name},
			"read",
			1,
		)
		frappe.clear_cache(doctype="Sales Invoice")
		employee = self.fx.insert("Employee", "Hidden Employee", company=self.fx.company)
		voucher = self.fx.insert("Journal Entry", "Employee journal", company=self.fx.company, docstatus=1)
		frappe.set_user(self.select_user)
		self.assertFalse(frappe.has_permission("Employee", "select", ignore_share_permissions=True))
		self.assertNotIn("unreadable", self.result()[1])
		self.index_row("Journal Entry", "Employee", voucher_no=voucher, party=employee, side="Payable")
		self.assertIn("unreadable", self.reasons())
		row = frappe._dict(
			voucher_type="Journal Entry", voucher_no=voucher, party_type="Employee", party=employee
		)
		self.assertEqual(
			restricted.visible_rows(self.fx.company, "Payable", [row], None, voucher_doctypes=()), ([], True)
		)

	def test_select_only_journal_entry_is_removed_by_the_row_gate(self):
		self.admin()
		frappe.db.set_value(
			"Custom DocPerm",
			{"parent": "Journal Entry", "role": self.role.name},
			"read",
			0,
		)
		frappe.clear_cache(doctype="Journal Entry")
		frappe.set_user(self.select_user)
		self.assertTrue(frappe.only_has_select_perm("Journal Entry"))
		row = frappe._dict(
			voucher_type="Journal Entry",
			voucher_no="journal",
			party_type="Supplier",
			party=self.fx.supplier,
		)
		self.assertEqual(
			restricted.visible_rows(self.fx.company, "Payable", [row], None, voucher_doctypes=()), ([], True)
		)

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

	def test_foreign_party_master_mask_uses_the_current_build_and_side(self):
		self.current_build()
		self.set_permlevel("Supplier", "supplier_name")
		self.index_row("Journal Entry", "Supplier", build=BUILD - 1)
		self.index_row("Journal Entry", "Supplier", side="Payable")
		gate = pcal_gate.entry(self.fx.company)
		self.assertNotIn("Supplier", {field.doctype for field in gate.masked["Receivable"]})

		self.index_row("Journal Entry", "Supplier", voucher_no="foreign-side")
		gate = pcal_gate.entry(self.fx.company)
		self.assertIn("Supplier", {field.doctype for field in gate.masked["Receivable"]})
		access = overview.read_access(gate, BUILD)["receivable"]
		self.assertIn("Supplier", {field["doctype"] for field in access["masked"]})
		self.assertEqual(set(access["hidden"]["party"]), {"Journal Entry", "Payment Entry"})


class TestLedgerRuleOffline(TestCase):
	actor = "accountant@example.com"
	vouchers = frozenset({"Expense Claim"})
	parties = frozenset({"Employee"})

	def setUp(self):
		self.enterContext(patch_local("db", SimpleNamespace(is_interface_error=lambda _: False)))
		self.enterContext(patch_local("request_cache", defaultdict(dict)))

	def test_no_candidate_skips_entry_party_type_query(self):
		with patch.object(pcal_gate, "_distinct_types", return_value={"Purchase Invoice"}) as read:
			vouchers, parties = pcal_gate._index_doctypes("Company", BUILD, parties_for_ledger_only=True)
		read.assert_called_once_with("voucher_type", "Company", BUILD, conn=None)
		self.assertEqual((vouchers, parties), ({"Purchase Invoice"}, frozenset()))
		with patch.object(pcal_gate, "_report_guard") as guard:
			result = pcal_gate.ledger_types("Company", BUILD, vouchers, parties, ("Payable",), self.actor)
		guard.assert_not_called()
		self.assertEqual(result, (frozenset(), (), "none"))

	def test_doctype_exists_is_cached_for_one_request(self):
		with (
			patch_local("initialised", True),
			patch_local("request_cache", defaultdict(dict)),
			patch_local("db", SimpleNamespace(exists=Mock(return_value=None))),
			patch.object(pcal_gate, "_party_types", return_value=frozenset()),
			patch.object(pcal_gate, "_role_read") as role,
		):
			for _ in range(2):
				self.assertFalse(pcal_gate.ledger_only("Missing", frozenset(), self.actor))
			frappe.db.exists.assert_called_once_with("DocType", "Missing")
		role.assert_not_called()

	def test_guard_negative_cache_and_lease_limit_retries_across_requests(self):
		cache = Mock()
		values = {}
		cache.get.side_effect = values.get
		cache.set.side_effect = lambda key, value, *, ex: values.update({key: value})
		stamp = pcal_gate.IndexStamp(1, BUILD, CLOCK, CLOCK, 0)
		with (
			patch_local("initialised", True),
			patch.object(frappe, "cache", cache),
			patch.object(frappe, "logger"),
			patch.object(pcal_gate, "company_key", side_effect=lambda *parts: ":".join(parts)),
			patch.object(pcal_gate, "_guard_stamp", return_value=stamp),
			patch.object(pcal_gate, "index_stamp", return_value=stamp),
			patch.object(pcal_gate, "_account_digest", return_value="accounts"),
			patch.object(
				pcal_gate, "_read_report_guard", side_effect=[OperationalError(1969, "timeout"), {}]
			) as read,
			patch.object(pcal_gate.redis_slots, "claim", side_effect=[False, True, True]) as claim,
			patch.object(pcal_gate.redis_slots, "release"),
		):
			for expected_reads in (0, 1, 1):
				with patch_local("request_cache", defaultdict(dict)):
					withheld, guard = pcal_gate._report_guard("Company", BUILD, self.vouchers)
				self.assertEqual((set(withheld), guard), (self.vouchers, "error"))
				self.assertEqual(read.call_count, expected_reads)
			cache.set.assert_called_once()
			self.assertEqual(cache.set.call_args.kwargs["ex"], 5)
			values.clear()  # Redis expires the negative entry.
			with patch_local("request_cache", defaultdict(dict)):
				self.assertEqual(pcal_gate._report_guard("Company", BUILD, self.vouchers), ({}, "ok"))
			self.assertEqual(read.call_count, 2)
			self.assertEqual(claim.call_count, 3)

	def test_guard_cache_separates_candidate_sets(self):
		cache = Mock()
		values = {}
		cache.get.side_effect = values.get
		cache.set.side_effect = lambda key, value, *, ex: values.update({key: value})
		stamp = pcal_gate.IndexStamp(1, BUILD, CLOCK, CLOCK, 0)
		expanded = self.vouchers | {"Gratuity"}
		withheld = {"Gratuity": pcal_gate._Withheld(False, True, "Payable")}
		with (
			patch_local("initialised", True),
			patch.object(frappe, "cache", cache),
			patch.object(pcal_gate, "company_key", side_effect=lambda *parts: ":".join(parts)),
			patch.object(pcal_gate, "_guard_stamp", return_value=stamp),
			patch.object(pcal_gate, "index_stamp", return_value=stamp),
			patch.object(pcal_gate, "_account_digest", return_value="accounts"),
			patch.object(pcal_gate, "_read_report_guard", side_effect=[{}, withheld]) as read,
			patch.object(pcal_gate, "_alert_ledger_rows"),
			patch.object(pcal_gate.redis_slots, "claim", return_value=True),
			patch.object(pcal_gate.redis_slots, "release"),
		):
			with patch_local("request_cache", defaultdict(dict)):
				self.assertEqual(pcal_gate._report_guard("Company", BUILD, self.vouchers), ({}, "ok"))
			cache.set.assert_called_once()
			with patch_local("request_cache", defaultdict(dict)):
				self.assertEqual(pcal_gate._report_guard("Company", BUILD, expanded), (withheld, "ok"))
		self.assertEqual(
			read.call_args_list, [call("Company", BUILD, self.vouchers), call("Company", BUILD, expanded)]
		)

	def test_guard_worker_uses_job_budget(self):
		conn = Mock()
		with patch.object(pcal_gate, "select", return_value=[]) as select:
			self.assertEqual(pcal_gate._report_guard("Company", BUILD, self.vouchers, conn=conn), ({}, "ok"))
		select.assert_called_once()
		self.assertEqual(select.call_args.args[1]["seconds"], constants.STATEMENT_MAX_S)
		self.assertIs(select.call_args.kwargs["conn"], conn)

	def test_guard_alert_read_error_withholds_every_candidate(self):
		with (
			patch.object(
				pcal_gate,
				"_read_report_guard",
				return_value={
					"Expense Claim": pcal_gate._Withheld(True, False, None),
				},
			),
			patch.object(pcal_gate, "_current_format", side_effect=RuntimeError),
			patch.object(frappe, "logger") as logger,
		):
			withheld, guard = pcal_gate._report_guard(
				"Company", BUILD, {"Expense Claim", "Gratuity"}, conn=object()
			)
		self.assertEqual((set(withheld), guard), ({"Expense Claim", "Gratuity"}, "error"))
		logger.return_value.warning.assert_called_once()

	def test_guard_timeout_propagates_through_unrestricted(self):
		def reasons(company, build, *, conn, actor):
			pcal_gate._report_guard(company, build, self.vouchers, conn=conn)
			return {"unreadable"}

		with (
			patch.object(pcal_gate, "require_ledger"),
			patch.object(pcal_gate, "_read_report_guard", side_effect=TimeoutError),
			patch.object(pcal_gate, "_restriction_reasons", side_effect=reasons),
			self.assertRaises(TimeoutError),
		):
			pcal_gate.unrestricted("Company", BUILD, conn=object(), actor=self.actor)

	def test_account_digest_reads_only_typed_accounts(self):
		from frappe.query_builder.utils import get_query_builder, patch_query_execute

		with (
			patch_local("qb", get_query_builder("mariadb")),
			patch_local("flags", frappe._dict()),
			patch.object(pcal_gate, "select", return_value=[]) as select,
		):
			patch_query_execute()  # frappe.init does this; an offline unittest run has no init.
			pcal_gate._account_digest("Company")
		query, parameters = select.call_args.args
		self.assertNotIn("COUNT(", query.upper())
		self.assertIn("`account_type` IN (", query)
		self.assertEqual(tuple(parameters.values()), ("Company", "Receivable", "Payable"))

	def test_ref_mask_uses_raw_null_permlevel(self):
		meta = Mock(fields=[frappe._dict(fieldname="currency", mask=1, permlevel=None)])
		meta.get_permlevel_access.return_value = [0]
		with (
			patch.object(compatibility, "has_native_field_masks", return_value=True),
			patch.object(frappe, "get_meta", return_value=meta),
		):
			self.assertTrue(pcal_gate._ref_masked("Purchase Invoice", self.actor))

	def test_ledger_only_excludes_core_parties_readers_and_missing_doctypes(self):
		def has_permission(doctype, permission, *, user, ignore_share_permissions):
			if permission == "select":
				return True
			return user in ("hr@example.com", "owner@example.com") or not ignore_share_permissions

		with (
			patch_local("db", SimpleNamespace(exists=Mock(side_effect=lambda _, dt: dt != "Missing"))),
			patch.object(frappe, "has_permission", side_effect=has_permission) as access,
			patch.object(pcal_gate, "_party_types", return_value={"Employee", "Shareholder"}),
			patch.object(pcal_gate, "_report_guard") as guard,
			patch.object(pcal_gate, "has_unrestricted_read_access"),
		):
			cases = (
				*((doctype, self.actor, False) for doctype in pcal_gate.VOUCHER_READ_DOCTYPES),
				("Employee", self.actor, False),
				("Shareholder", self.actor, False),
				("Note", self.actor, False),
				("Missing", self.actor, False),
				("Expense Claim", self.actor, True),
				("Expense Claim", "hr@example.com", False),
				("Expense Claim", "owner@example.com", False),
				("Gratuity", "select-only@example.com", True),
			)
			for doctype, user, expected in cases:
				with self.subTest(doctype=doctype, user=user):
					self.assertEqual(pcal_gate.ledger_only(doctype, frozenset({"Note"}), user), expected)
			guard.assert_not_called()
			self.assertTrue(all(call.kwargs["ignore_share_permissions"] for call in access.call_args_list))

	def test_requires_unrestricted_read_only_on_open_sides(self):
		with (
			patch.object(pcal_gate, "ledger_only", return_value=True),
			patch.object(
				pcal_gate,
				"has_unrestricted_read_access",
				side_effect=lambda doctype, user: doctype == "Purchase Invoice",
			) as read,
			patch.object(pcal_gate, "_report_guard", return_value=({}, "ok")) as guard,
			patch.object(pcal_gate, "_ref_masked", return_value=False),
			patch.object(frappe, "logger") as logger,
		):
			both = pcal_gate.ledger_types(
				"Company", BUILD, self.vouchers, self.parties, ("Payable", "Receivable"), self.actor
			)
			self.assertEqual((both.allowed, both.guard), (frozenset(), "ref_owner_only"))
			self.assertEqual(
				read.call_args_list, [call("Purchase Invoice", self.actor), call("Sales Invoice", self.actor)]
			)
			guard.assert_not_called()
			logger.return_value.debug.assert_called_once_with(
				"pcal2 ledger rule withheld ledger_guard=%s", "ref_owner_only"
			)
			read.reset_mock()
			one = pcal_gate.ledger_types(
				"Company", BUILD, self.vouchers, self.parties, ("Payable",), self.actor
			)
			self.assertEqual((one.allowed, one.guard), (self.vouchers, "ok"))
			read.assert_called_once_with("Purchase Invoice", self.actor)
			guard.assert_called_once()

	def test_ref_mask_feature_absent(self):
		with (
			patch.object(compatibility, "has_native_field_masks", return_value=False),
			patch.object(frappe, "get_meta") as meta,
		):
			self.assertFalse(pcal_gate._ref_masked("Purchase Invoice", self.actor))
		meta.assert_not_called()

	def test_ref_mask_checks_requested_actor_on_receivable_side(self):
		meta = Mock(
			fields=[frappe._dict(fieldname="currency", mask=1, permlevel=2)],
			get_masked_fields=Mock(return_value=[]),
		)
		meta.get_permlevel_access.return_value = [0]
		with (
			patch_local("session", SimpleNamespace(user="Administrator")),
			patch.object(compatibility, "has_native_field_masks", return_value=True),
			patch.object(frappe, "get_meta", return_value=meta),
			patch.object(pcal_gate, "ledger_only", return_value=True),
			patch.object(pcal_gate, "has_unrestricted_read_access", return_value=True),
			patch.object(pcal_gate, "_report_guard", return_value=({}, "ok")) as guard,
			patch.object(frappe, "logger") as logger,
		):
			result = pcal_gate.ledger_types(
				"Company", BUILD, self.vouchers, self.parties, ("Receivable",), self.actor
			)
		self.assertEqual((result.allowed, result.guard), (frozenset(), "ref_masked"))
		meta.get_permlevel_access.assert_called_once_with("mask", user=self.actor)
		guard.assert_not_called()
		logger.return_value.debug.assert_called_once_with(
			"pcal2 ledger rule withheld ledger_guard=%s", "ref_masked"
		)

	def test_guard_error_withholds_every_candidate(self):
		with (
			patch.object(pcal_gate, "_read_report_guard", side_effect=RuntimeError("guard failed")),
			patch.object(pcal_gate, "_must_propagate", return_value=False),
			patch.object(frappe, "logger") as logger,
		):
			withheld, state = pcal_gate._report_guard("Company", BUILD, self.vouchers, conn=object())
		self.assertEqual(set(withheld), self.vouchers)
		self.assertEqual(state, "error")
		logger.return_value.warning.assert_called_once()

	def test_guard_deletes_unknown_cached_shape_and_fails_closed(self):
		stamp = pcal_gate.IndexStamp(1, BUILD, CLOCK, CLOCK, 0)
		with (
			patch.object(frappe, "cache", Mock(**{"get.return_value": b"[]"})) as cache,
			patch.object(frappe, "logger"),
			patch.object(pcal_gate, "company_key", return_value="site|ledger-guard"),
			patch.object(pcal_gate, "_guard_stamp", return_value=stamp),
			patch.object(pcal_gate, "_account_digest", return_value="accounts"),
			patch.object(pcal_gate, "_read_report_guard") as query,
		):
			withheld, guard = pcal_gate._report_guard("Company", BUILD, self.vouchers)
		self.assertEqual((set(withheld), guard), (self.vouchers, "error"))
		cache.delete.assert_called_once_with("site|ledger-guard")
		query.assert_not_called()

	def test_visible_uses_the_ledger_rule_before_role_permissions(self):
		with patch.object(pcal_gate, "_role_access") as role:
			self.assertEqual(
				pcal_gate.visible("Expense Claim", {"claim", "", None}, ledger_types=self.vouchers),
				({"claim"}, False),
			)
		role.assert_not_called()

	def test_alert_names_keep_spaces_and_reject_unsafe_values(self):
		self.assertEqual(pcal_gate._alert_name("Creditors HR - ABC", "Fixture Co"), "Creditors HR - ABC")
		for value in ("Acc&Co", "Fixture Co Account", "", "a" * 81):
			with self.subTest(value=value):
				self.assertEqual(pcal_gate._alert_name(value, "Fixture Co"), "unknown")


class TestLedgerRule(UnrestrictedCase):
	def setUp(self):
		super().setUp()
		self.admin()
		ensure_party_types("Employee")
		state.create(self.fx.company)
		frappe.db.set_value(DOCTYPE_STATE, self.fx.company, "build_version", BUILD)
		self.addCleanup(self.clear_guard_cache)
		frappe.set_user(self.user)

	def guard_cache_keys(self):
		return list(frappe.cache.scan_iter(match=company_prefix(self.fx.company) + ":ledger-guard:*"))

	def clear_guard_cache(self):
		keys = self.guard_cache_keys()
		if keys:
			frappe.cache.delete(*keys)

	def gate(self):
		with patch_local("request_cache", defaultdict(dict)):
			return pcal_gate.entry(self.fx.company)

	def voucher(self, doctype="Expense Claim", *, party=None, side="Payable", account=None, suffix="Claim"):
		party = party or self.fx.insert("Employee", suffix + "Employee", company=self.fx.company)
		name = self.fx.prefix + suffix
		self.index_row(doctype, "Employee", side=side, account=account, party=party, voucher_no=name)
		return frappe._dict(voucher_type=doctype, voucher_no=name, party_type="Employee", party=party)

	def visible(self, gate, rows):
		return restricted.visible_rows(
			self.fx.company,
			"Payable",
			rows,
			None,
			voucher_doctypes=gate.voucher_doctypes,
			ledger_types=gate.ledger_types,
		)

	def test_payable_ledger_only_types_keep_accounts_manager_shared(self):
		self.voucher()
		self.voucher("Gratuity", suffix="Gratuity")
		expected = {"Expense Claim", "Gratuity"}
		if compatibility.source_profile().major == "16":
			self.voucher("Payroll Entry", suffix="Payroll")
			expected.add("Payroll Entry")
		gate = self.gate()
		self.assertEqual(self.result(), (True, []))
		self.assertEqual(gate.ledger_types, expected)
		vouchers, parties = pcal_gate._index_doctypes(self.fx.company, BUILD)
		self.assertLessEqual(gate.ledger_types, vouchers - parties - pcal_gate._party_types())
		self.assertNotIn("Employee", gate.ledger_types)

	def test_payable_ledger_only_types_do_not_contribute_voucher_masks(self):
		self.voucher()
		self.voucher("Gratuity", suffix="Gratuity")
		if compatibility.source_profile().major == "16":
			self.voucher("Payroll Entry", suffix="Payroll")
		self.assertEqual(self.gate().masked, {"Payable": (), "Receivable": ()})

	def test_current_format_alerts_on_receivable_employee_rows(self):
		from jarvis.payment_calendar.open_index.constants import INDEX_FORMAT

		row = self.voucher(side="Receivable")
		for index_format in ("pcal-index-1", INDEX_FORMAT):
			frappe.db.set_value(DOCTYPE_STATE, self.fx.company, "index_format", index_format)
			metrics._reset_queue()
			gate = self.gate()
			self.assertNotIn("Expense Claim", gate.ledger_types)
			self.assertIn("Expense Claim", gate.ledger_withheld)
			self.assertIn("unreadable", self.reasons())
			self.assertEqual(self.visible(gate, [row]), ([], True))
			queued = self.queued()
			key = ("ledger_rule_stale_rows", self.digest())
			self.assertEqual(key in queued, index_format == INDEX_FORMAT, queued)
			self.assertNotIn(("ledger_rule_withheld", self.digest()), queued)

	def test_missing_doctype_keeps_entry_safe_and_row_gate_closed(self):
		row = self.voucher("PCal No Such Doctype")
		gate = self.gate()
		self.assertNotIn(row.voucher_type, gate.ledger_types)
		self.assertIn(pcal_gate.EVALUATOR_ERROR, self.reasons())
		self.assertEqual(pcal_gate.visible(row.voucher_type, {row.voucher_no}), (set(), True))

	def test_hook_routes_ledger_only_vouchers_to_restricted_rows(self):
		row = self.voucher()
		with self.hooks(permission_query_conditions={"Expense Claim": [UNAUDITED_QUERY]}):
			self.assertIn("permission_hook", self.reasons())
			self.assertEqual(self.visible(self.gate(), [row]), ([row], False))

	def test_changed_account_type_withholds_only_its_voucher_types(self):
		from jarvis.tests.pcal_v2_report_parity import report_rows

		claim = self.voucher(account=self.fx.payable)
		control_account = self.fx.account("PayableControl", "Payable", "Liability")
		control = self.voucher("Gratuity", account=control_account, suffix="Gratuity")
		self.fx.invoice((100,), side="Payable", account=self.fx.payable)
		self.fx.voucher_lines(
			"Expense Claim",
			claim.voucher_no,
			[{"suffix": "ClaimPLE", "amount": 100, "party_type": "Employee", "party": claim.party}],
			header={"employee": claim.party},
		)
		self.assertEqual(
			report_rows(self.user, "Payable", self.fx.company, self.fx.today, {"Expense Claim"}),
			{("Expense Claim", claim.voucher_no, "Employee", claim.party): Decimal(100)},
		)
		# Prime the cache with the current account types before changing the account.
		self.assertEqual(self.gate().ledger_types, {"Expense Claim", "Gratuity"})
		frappe.db.set_value("Account", self.fx.payable, "account_type", "Receivable")
		gate = self.gate()
		before = restricted.fingerprint(self.user, self.fx.company, gate)
		self.assertEqual(gate.ledger_types, {"Gratuity"})
		self.assertEqual(gate.ledger_withheld, ("Expense Claim",))
		self.assertIn("unreadable", self.reasons())
		self.assertEqual(self.visible(gate, [claim, control]), ([control], True))
		for side in ("Payable", "Receivable"):
			self.assertEqual(
				report_rows(self.user, side, self.fx.company, self.fx.today, {"Expense Claim"}), {}
			)
		frappe.db.set_value("Account", self.fx.payable, "account_type", "Payable")
		gate = self.gate()
		self.assertEqual(gate.ledger_types, {"Expense Claim", "Gratuity"})
		self.assertNotEqual(restricted.fingerprint(self.user, self.fx.company, gate), before)

	def test_receivable_to_payable_account_type_change_withholds(self):
		self.index_row("Gratuity", "Customer", side="Receivable", party=self.fx.customer)
		self.assertEqual(self.gate().ledger_types, {"Gratuity"})
		frappe.db.set_value("Account", self.fx.receivable, "account_type", "Payable")
		self.assertEqual(self.gate().ledger_withheld, ("Gratuity",))
		frappe.db.set_value("Account", self.fx.receivable, "account_type", "Receivable")
		self.assertEqual(self.gate().ledger_types, {"Gratuity"})

	def test_null_and_unknown_accounts_withhold_the_type(self):
		row = self.voucher()
		for value in (None, self.fx.prefix + "MissingAccount"):
			with self.subTest(account=value):
				frappe.db.set_value(
					DOCTYPE_OPEN_ITEM,
					{"company": self.fx.company, "voucher_no": row.voucher_no},
					"account",
					value,
				)
				self.clear_guard_cache()
				gate = self.gate()
				self.assertEqual(gate.ledger_types, frozenset())
				self.assertEqual(gate.ledger_withheld, ("Expense Claim",))

	def test_report_guard_checks_uncached_stamp_before_cache_write(self):
		self.voucher()
		stamp = pcal_gate.index_stamp(self.fx.company)
		changed = stamp._replace(writer_epoch=stamp.writer_epoch + 1)
		with (
			patch_local("request_cache", defaultdict(dict)),
			patch.object(pcal_gate, "index_stamp", side_effect=[stamp, changed]) as read,
		):
			self.assertEqual(pcal_gate._report_guard(self.fx.company, BUILD, {"Expense Claim"}), ({}, "ok"))
		self.assertEqual(read.call_count, 2)
		self.assertEqual(self.guard_cache_keys(), [])

	def test_report_guard_rejects_an_unknown_cached_value(self):
		self.voucher()
		self.assertEqual(self.gate().ledger_types, {"Expense Claim"})
		[key] = self.guard_cache_keys()
		frappe.cache.set(key, "[]")
		gate = self.gate()
		self.assertEqual(gate.ledger_guard, "error")
		self.assertEqual(gate.ledger_withheld, ("Expense Claim",))
		self.assertEqual(gate.ledger_types, frozenset())
		self.assertFalse(frappe.cache.exists(key))
		self.assertEqual(self.gate().ledger_types, {"Expense Claim"})

	def test_account_type_alert_includes_safe_names_once(self):
		self.admin()
		abbr = frappe.db.get_value("Company", self.fx.company, "abbr")
		account = "Creditors HR - " + abbr
		self.assertNotIn(self.fx.company, account)
		frappe.get_doc(
			doctype="Account",
			name=account,
			account_name="Creditors HR",
			company=self.fx.company,
			account_type="Receivable",
			account_currency="INR",
			root_type="Liability",
		).db_insert()
		row = self.voucher(account=account)
		unchanged = "A HR - " + abbr
		frappe.get_doc(
			doctype="Account",
			name=unchanged,
			account_name="A HR",
			company=self.fx.company,
			account_type="Payable",
			account_currency="INR",
			root_type="Liability",
		).db_insert()
		self.voucher(account=unchanged, suffix="UnchangedClaim")
		self.voucher("Gratuity", suffix="Control")
		frappe.set_user(self.user)
		self.assertIn("ledger_rule_withheld", metrics.ALERT_KINDS)
		self.assertIn("ledger_rule_stale_rows", metrics.ALERT_KINDS)
		digest = self.digest()
		kind = "ledger_rule_withheld"
		message = f"type=Expense Claim account={account} types=1"
		self.addCleanup(frappe.cache.delete, read_log._window_key("pcal2:" + kind, digest))
		self.assertEqual(self.gate().ledger_withheld, ("Expense Claim",))
		self.assertEqual(getattr(frappe.local, metrics.LOCAL_QUEUE), {(kind, digest): message})
		frappe.set_user("Administrator")
		with patch.object(frappe.db, "commit"):
			metrics.flush_alerts()
			frappe.set_user(self.user)
			self.assertEqual(self.gate().ledger_withheld, ("Expense Claim",))
			frappe.set_user("Administrator")
			metrics.flush_alerts()
		written = frappe.get_all(
			"Error Log",
			filters={"method": metrics.error_title(kind), "error": ["like", f"company={digest} %"]},
			pluck="error",
		)
		self.assertEqual([_split_tag(error)[0] for error in written], [f"company={digest} {message}"])
		self.assertNotRegex(written[0], rf"(?:amount=|{row.party})")
		renamed = f"Acc&Co - {abbr}"
		frappe.db.sql("UPDATE `tabAccount` SET name = %s WHERE name = %s", (renamed, account))
		frappe.db.set_value(
			DOCTYPE_OPEN_ITEM,
			{"company": self.fx.company, "voucher_no": row.voucher_no},
			"account",
			renamed,
		)
		frappe.set_user(self.user)
		self.gate()
		self.assertEqual(self.queued(), {(kind, digest): "type=Expense Claim account=unknown types=1"})
		frappe.db.set_value("Account", renamed, "account_type", "Payable")
		self.assertIn("Expense Claim", self.gate().ledger_types)
		self.assertNotIn((kind, digest), self.queued())

	def test_cost_center_user_permission_withholds_before_report_guard(self):
		from jarvis.payment_calendar.v2 import export_job

		self.voucher()
		center = self.fx.insert(
			"Cost Center", "Center", cost_center_name="Ledger scope", company=self.fx.company
		)
		self.add_user_permission("Cost Center", center)
		run = export_job._ExportRun("pcx-0000000000000001", self.user)
		run.company = self.fx.company
		with (
			patch.object(pcal_gate, "ledger_types", wraps=pcal_gate.ledger_types) as ledger,
			patch.object(pcal_gate, "_report_guard", wraps=pcal_gate._report_guard) as guard,
		):
			for operation in (
				lambda: pcal_gate.entry(self.fx.company),
				lambda: self.result(),
				lambda: run.recheck("Payable"),
				lambda: run._snapshot_allowed(SimpleNamespace(actor=self.user), BUILD, BUILD, object()),
			):
				with self.assertRaises(errors.LedgerScoped):
					operation()
			self.assertFalse(visibility.can_view_payment_calendar())
		ledger.assert_not_called()
		guard.assert_not_called()
		self.assertFalse(any(kind.startswith("ledger_rule_") for kind, _ in self.queued()))

	def _set_report_mask(self, fieldname):
		doctype = "Purchase Invoice"
		level = self.set_permlevel(doctype, fieldname)
		self.addCleanup(self._remove_report_setters, level)
		self.admin()
		mask = frappe.get_doc(
			doctype="Property Setter",
			doctype_or_field="DocField",
			doc_type=doctype,
			field_name=fieldname,
			property="mask",
			property_type="Check",
			value="1",
		).insert(ignore_permissions=True)
		self.addCleanup(self._remove_report_setters, mask.name)
		frappe.clear_cache(doctype=doctype)
		frappe.set_user(self.user)
		return level, mask.name

	def _remove_report_setters(self, *names):
		frappe.db.delete("Property Setter", {"name": ("in", names)})
		frappe.clear_cache(doctype="Purchase Invoice")

	def _grant_report_field_access(self, *, mask):
		# Accounts Payable filters by posting_date before the report applies native masks.
		self.admin()
		frappe.permissions.setup_custom_perms("Purchase Invoice")
		frappe.get_doc(
			doctype="Custom DocPerm",
			parent="Purchase Invoice",
			role="Accounts Manager",
			permlevel=2,
			read=1,
			mask=int(mask),
		).insert(ignore_permissions=True)
		frappe.clear_cache(doctype="Purchase Invoice")
		frappe.set_user(self.user)

	def _report_date_rows(self):
		from frappe.desk import query_report

		result = query_report.run(
			"Accounts Payable",
			filters={
				"company": self.fx.company,
				"report_date": self.fx.today,
				# ERPNext can calculate ageing when the invoice due date is masked.
				"ageing_based_on": "Posting Date",
				"range": "30,60,90,120",
			},
			ignore_prepared_report=True,
		)
		return {
			(row.get("voucher_type"), row.get("voucher_no")): row
			for row in result["result"]
			if isinstance(row, dict)
		}

	@major_only("16", pair="single:Frappe v15 has no native field mask")
	def test_native_ref_masks_on_shown_fields_withhold_ledger_rows(self):
		row = self.voucher()
		self.fx.voucher_lines(
			"Expense Claim",
			row.voucher_no,
			[
				{
					"suffix": "MaskClaim",
					"amount": 100,
					"party_type": "Employee",
					"party": row.party,
					"due_date": self.fx.today,
				}
			],
			header={"employee": row.party},
		)
		self.admin()
		invoice_no = self.fx.invoice(schedules=False)
		self._grant_report_field_access(mask=False)
		for fieldname in ("posting_date", "due_date"):
			with self.subTest(field=fieldname):
				setters = self._set_report_mask(fieldname)
				try:
					with patch.object(pcal_gate, "_report_guard", wraps=pcal_gate._report_guard) as guard:
						gate = self.gate()
					guard.assert_not_called()
					self.assertEqual(gate.ledger_guard, "ref_masked")
					self.assertEqual(gate.ledger_types, frozenset())
					self.assertEqual(self.visible(gate, [row]), ([], True))
					rows = self._report_date_rows()
					self.assertEqual(rows["Purchase Invoice", invoice_no][fieldname], "XX-XX-XXXX")
					claim = rows["Expense Claim", row.voucher_no]
					self.assertEqual(claim[fieldname], "XX-XX-XXXX" if fieldname == "posting_date" else None)
				finally:
					self._remove_report_setters(*setters)
				self.assertFalse(frappe.get_meta("Purchase Invoice").get_field(fieldname).mask)

	@major_only("16", pair="single:Frappe v15 has no native field mask")
	def test_native_ref_mask_on_unshown_field_keeps_ledger_rule(self):
		self.voucher()
		self._grant_report_field_access(mask=False)
		self._set_report_mask("grand_total")
		self.assertIn(
			"grand_total", {df.fieldname for df in frappe.get_meta("Purchase Invoice").get_masked_fields()}
		)
		self.assertEqual(self.gate().ledger_types, {"Expense Claim"})

	@major_only("16", pair="single:Frappe v15 has no native field mask")
	def test_native_ref_mask_holder_keeps_ledger_rule(self):
		self.voucher()
		self._grant_report_field_access(mask=True)
		self._set_report_mask("posting_date")
		meta = frappe.get_meta("Purchase Invoice")
		self.assertTrue(meta.get_field("posting_date").mask)
		self.assertNotIn("posting_date", {df.fieldname for df in meta.get_masked_fields()})
		self.assertEqual(self.gate().ledger_types, {"Expense Claim"})

	def test_shared_request_metrics_keep_ledger_type_names_and_errors(self):
		from jarvis.payment_calendar import api_v2

		self.voucher()
		with patch.object(frappe, "logger") as logger, patch.object(metrics, "flush_alerts"):
			with patch_local("request_cache", defaultdict(dict)):
				self.assertTrue(api_v2.get_overview(self.fx.company)["ok"])
			self.clear_guard_cache()
			with (
				patch_local("request_cache", defaultdict(dict)),
				patch.object(pcal_gate, "_read_report_guard", side_effect=RuntimeError("test guard error")),
			):
				api_v2.get_overview(self.fx.company)
		first, second = [
			call.args[0]
			for call in logger.return_value.info.call_args_list
			if "op=api_v2.get_overview " in call.args[0]
		]
		self.assertIn("ledger_types=Expense_Claim ", first)
		self.assertIn("ledger_guard=ok", first)
		self.assertIn("ledger_guard=error", second)
		self.assertIn("ledger_withheld=Expense_Claim ", second)


class TestLedgerCompanyParty(CompanyPartyCase):
	def test_party_pass_never_takes_the_ledger_rule(self):
		ensure_party_types("Employee")
		local = self.journal_party("Local", "Employee", self.fx.company, side="Payable")
		foreign = self.journal_party("Foreign", "Employee", self.other, side="Payable")
		for row in (local, foreign):
			row.voucher_type = "Expense Claim"
			row.voucher_no += "-claim"
			self.index_row(
				row.voucher_type,
				row.party_type,
				party=row.party,
				voucher_no=row.voucher_no,
				side="Payable",
			)
		self.admin()
		self.user = self.fx.user("Accounts User")
		frappe.get_doc("User", self.user).add_roles("Jarvis User")
		self.add_user_permission("Company", self.fx.company)
		gate = pcal_gate.entry(self.fx.company)
		vouchers, parties = pcal_gate._index_doctypes(self.fx.company, BUILD)
		self.assertIn("Expense Claim", gate.ledger_types)
		self.assertLessEqual(gate.ledger_types, vouchers - parties - pcal_gate._party_types())
		self.assertEqual(
			restricted.visible_rows(
				self.fx.company,
				"Payable",
				[local, foreign],
				None,
				voucher_doctypes=gate.voucher_doctypes,
				ledger_types=gate.ledger_types | {"Employee"},
			),
			([local], False),
		)


class TestLedgerRuleReader(UnrestrictedCase):
	def test_department_permission_still_filters_claim_reader(self):
		from uuid import uuid4

		from jarvis.tests.pcal_v2_fixtures import V2Fixtures
		from jarvis.tests.pcal_v2_hr_fixtures import department, employee, expense_claim_for

		self.admin()
		fx = V2Fixtures(f"_JPC2_hrreader{uuid4().hex[:8]}")
		state.create(fx.company)
		frappe.db.set_value(DOCTYPE_STATE, fx.company, "build_version", BUILD)
		departments = [department(fx, name) for name in ("Allowed", "Other")]
		rows = []
		for value in departments:
			worker = employee(fx, department=value)
			claim = expense_claim_for(fx, worker, 100)
			self.index_row(
				"Expense Claim",
				"Employee",
				company=fx.company,
				voucher_no=claim.name,
				party=worker,
				side="Payable",
				account=fx.payable,
			)
			rows.append(
				frappe._dict(
					voucher_type="Expense Claim",
					voucher_no=claim.name,
					party_type="Employee",
					party=worker,
				)
			)
		frappe.get_doc("User", self.user).add_roles("HR User")
		self.add_user_permission("Department", departments[0])
		direct = frappe.get_list(
			"Expense Claim",
			filters={"name": ["in", [row.voucher_no for row in rows]]},
			pluck="name",
		)
		self.assertEqual(direct, [rows[0].voucher_no])
		gate = pcal_gate.entry(fx.company)
		self.assertNotIn("Expense Claim", gate.ledger_types)
		self.assertEqual(
			restricted.visible_rows(
				fx.company,
				"Payable",
				rows,
				None,
				voucher_doctypes=gate.voucher_doctypes,
				ledger_types=gate.ledger_types,
			),
			(rows[:1], False),
		)


class TestLedgerRepost(OracleBase, TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.open_company("reposthr", MaskFixtures)

	@major_only("16", pair="single:PR-F verifies the Expense Claim repost on v16")
	def test_repost_rewrites_the_account_type_and_releases_the_ledger_rule(self):
		from erpnext.accounts.doctype.repost_accounting_ledger.repost_accounting_ledger import repost

		from jarvis.tests.pcal_v2_hr_fixtures import employee, expense_claim_for

		fx = self.fx
		user = fx.mask_user("Accounts User")
		self.addCleanup(self.clean_created, "User", user)
		worker = employee(fx)
		claim = expense_claim_for(fx, worker, 100)
		control_account = fx._account("Other Creditors HR", "Liability", "Payable")
		control = expense_claim_for(fx, worker, 60, account=control_account)
		frappe.db.commit()
		_first_fill(self.company)
		frappe.db.set_value("Account", fx.payable, "account_type", "Receivable")
		frappe.set_user(user)
		self.assertEqual(pcal_gate.entry(self.company).ledger_withheld, ("Expense Claim",))
		frappe.set_user("Administrator")

		if not frappe.db.exists("Repost Allowed Types", {"document_type": "Expense Claim"}):
			allowed = frappe.get_doc(
				doctype="Repost Allowed Types",
				parent="Accounts Settings",
				parenttype="Accounts Settings",
				parentfield="repost_allowed_types",
				document_type="Expense Claim",
			)
			allowed.db_insert()
			self.addCleanup(self.clean_created, allowed.doctype, allowed.name)
		doc = frappe.get_doc(
			doctype="Repost Accounting Ledger",
			company=self.company,
			delete_cancelled_entries=1,
			vouchers=[{"voucher_type": "Expense Claim", "voucher_no": claim.name}],
		).insert(ignore_permissions=True)
		self.addCleanup(self.clean_created, doc.doctype, doc.name)
		with (
			patch.object(frappe, "publish_progress"),
			patch.dict(frappe.flags, through_repost_accounting_ledger=False),
		):
			repost(doc.name, commit=False)
		self.assertEqual(doc.reload().status, "Completed", doc.error_log)
		self.assertEqual(
			set(
				frappe.get_all(
					"Payment Ledger Entry",
					filters={"company": self.company, "voucher_no": claim.name, "delinked": 0},
					pluck="account_type",
				)
			),
			{"Receivable"},
		)
		frappe.db.commit()
		self.assertEqual(_run_delta(self.company)[-1], "done")
		for voucher, remains in ((claim, False), (control, True)):
			found = frappe.db.exists(
				DOCTYPE_OPEN_ITEM,
				{
					"company": self.company,
					"build_version": state.get(self.company).build_version,
					"voucher_no": voucher.name,
				},
			)
			self.assertEqual(bool(found), remains)
		self.alerts.reset_mock()
		frappe.set_user(user)
		with patch_local("request_cache", defaultdict(dict)):
			gate = pcal_gate.entry(self.company)
		self.assertEqual(gate.ledger_types, {"Expense Claim"}, gate)
		self.assertFalse(any(call.args[0].startswith("ledger_rule_") for call in self.alerts.call_args_list))

	def clean_created(self, doctype, name):
		frappe.set_user("Administrator")
		frappe.delete_doc(doctype, name, force=True, ignore_permissions=True)
		frappe.db.commit()
