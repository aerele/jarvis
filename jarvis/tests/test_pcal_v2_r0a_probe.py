"""R1a-AC70 and R1a-AC71: the R0a S3 and S6 probes are read only on every path (design 9 S3, S6, B5).

The real run is by hand on the playground. Here each guard is proven on `test_jarvis`: a wrong site, an
output path inside a git work tree, an enqueue and a write all stop the probe before they do harm. The S6
probe is also run on a small `_JPC2_` company with a full, a User Permission, and a no-read user.
"""

import json
import re
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe

from jarvis.tests import pcal_v2_r0a_probe as probe
from jarvis.tests.payment_calendar_acceptance_support import REPO, SIDES
from jarvis.tests.payment_calendar_fixtures import CalendarFixtures, require_calendar_test_site
from jarvis.tests.payment_calendar_test_keys import use_test_key
from jarvis.tests.pcal_v2_majors import current_major

WRITE_VERBS = (
	"INSERT",
	"UPDATE",
	"DELETE",
	"REPLACE",
	"CREATE",
	"ALTER",
	"DROP",
	"TRUNCATE",
	"ANALYZE TABLE",
)


class SqlSpy:
	"""Records every statement `frappe.db.sql` gets while it is installed."""

	def __init__(self, case):
		self.queries = []
		real = frappe.db.sql

		def spy(query, *args, **kwargs):
			self.queries.append(str(query))
			return real(query, *args, **kwargs)

		patcher = patch.object(frappe.db, "sql", spy)
		patcher.start()
		case.addCleanup(patcher.stop)


class TestProbeGuards(TestCase):
	def setUp(self):
		use_test_key(self)
		require_calendar_test_site()
		self.out = Path(tempfile.mkdtemp()) / "out.json"

	def run_here(self, **kwargs):
		"""The probe on this test site: only the name checks of the site and the company are bypassed."""
		with (
			patch.object(probe, "PLAYGROUND_SITE", frappe.local.site),
			patch.object(probe, "_require_company"),
		):
			return probe.s3_change_sources("X", str(kwargs.pop("out", self.out)), **kwargs)

	def test_probe_refuses_test_site(self):
		spy = SqlSpy(self)
		with self.assertRaises(RuntimeError) as raised:
			probe.s3_change_sources("X", str(self.out))
		self.assertIn("only", str(raised.exception))
		self.assertEqual(spy.queries, [])
		self.assertFalse(self.out.exists())

	def test_probe_output_outside_git(self):
		spy = SqlSpy(self)
		inside = REPO / "jarvis" / "out.json"
		with self.assertRaises(RuntimeError):
			self.run_here(out=inside)
		self.assertEqual(spy.queries, [])
		self.assertFalse(inside.exists())
		root = Path(tempfile.mkdtemp())
		(root / ".git").write_text("gitdir: elsewhere\n")  # a linked worktree has a file
		with self.assertRaises(RuntimeError):
			self.run_here(out=root / "out.json")
		self.assertEqual(spy.queries, [])

	def test_output_path_outside_repo(self):
		"""Controller rule (B5): no output path inside the repository, however it is spelled; nothing is written."""
		import os

		spy = SqlSpy(self)
		link = Path(tempfile.mkdtemp()) / "link"
		os.symlink(REPO / "jarvis", link)  # a path that looks outside but resolves inside
		for inside in (
			REPO / "jarvis" / "out.json",
			REPO / "out.json",
			REPO / "jarvis" / "tests" / "out.json",
			link / "out.json",
		):
			with self.subTest(str(inside)), self.assertRaises(RuntimeError) as raised:
				self.run_here(out=inside)
			self.assertIn("outside the repository", str(raised.exception))
			self.assertFalse(inside.exists())
		self.assertEqual(spy.queries, [])

	def test_probe_refuses_enqueue(self):
		seen = []

		def measure(*args, **kwargs):
			for call in (
				lambda: frappe.enqueue("frappe.ping"),
				lambda: frappe.utils.background_jobs.enqueue("frappe.ping"),
				lambda: frappe.enqueue_doc("User", "Administrator", "save"),
			):
				with self.assertRaises(probe.EnqueueRefused):
					call()
				seen.append(1)
			return {"checks": [], "details": {}}

		real = frappe.enqueue
		with patch.object(probe, "_measure", measure):
			self.run_here()
		self.assertEqual(len(seen), 3)
		self.assertIs(frappe.enqueue, real, "the patch is undone afterwards")

	def test_probe_session_read_only(self):
		seen = {}

		def measure(*args, **kwargs):
			with self.assertRaises(Exception):
				frappe.db.sql("UPDATE tabSeries SET current = current WHERE name = '_none_'")
			seen["read_only"] = frappe.db.sql("SELECT @@session.tx_read_only")[0][0]
			return {"checks": [], "details": {}}

		with patch.object(probe, "_measure", measure):
			self.run_here()
		self.assertEqual(int(seen["read_only"]), 1)
		# The session is writable again afterwards.
		frappe.db.sql("UPDATE tabSeries SET current = current WHERE name = '_none_'")

	def test_sql_guard_only_lets_reads_through(self):
		for allowed in (
			"SELECT 1",
			"  select name FROM `tabPayment Ledger Entry` WHERE company = %s",
			"EXPLAIN FORMAT=JSON SELECT 1",
			"ANALYZE FORMAT=JSON SELECT 1",
			"SHOW SESSION STATUS LIKE 'Handler_read%'",
			"SHOW INDEX FROM `tabPayment Ledger Entry`",
		):
			with self.subTest(allowed):
				probe.assert_read_statement(allowed)
		for refused in (
			"UPDATE tabSeries SET current = 1",
			"DELETE FROM tabSeries",
			"INSERT INTO tabSeries (name) VALUES ('x')",
			"ANALYZE TABLE `tabPayment Ledger Entry`",
			"OPTIMIZE TABLE `tabPayment Ledger Entry`",
			"FLUSH STATUS",
			"SET GLOBAL slow_query_log = 1",
			"SELECT 1; DROP TABLE tabSeries",
			"SELECT 1 FOR UPDATE",
			"SELECT 1 INTO OUTFILE '/tmp/x'",
			"",
		):
			with self.subTest(refused), self.assertRaises(RuntimeError):
				probe.assert_read_statement(refused)

	def test_a_refused_statement_never_reaches_the_database(self):
		spy = SqlSpy(self)
		with self.assertRaises(RuntimeError):
			probe.read_sql("UPDATE tabSeries SET current = 1")
		self.assertEqual(spy.queries, [])


class TestProbeRun(TestCase):
	"""A tiny company, committed (the read-only session rolls back first), removed afterwards."""

	def setUp(self):
		use_test_key(self)
		require_calendar_test_site()
		frappe.set_user("Administrator")
		self.out = Path(tempfile.mkdtemp()) / "out.json"
		self.fx = CalendarFixtures()
		for side in SIDES:
			self.fx.invoice((40, 60), side=side, paid=30, credit=5)
			self.fx.invoice((100,), side=side, paid=100)
		frappe.db.commit()
		self.addCleanup(self.clean_up)

	def clean_up(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		for doctype, name in reversed(self.fx.created):
			frappe.db.delete(doctype, {"name": name})
		frappe.db.commit()
		frappe.clear_cache()

	def run_here(self, **kwargs):
		with patch.object(probe, "PLAYGROUND_SITE", frappe.local.site):
			return probe.s3_change_sources(self.fx.company, str(self.out), **kwargs)

	def table_counts(self):
		return {
			table: frappe.db.sql(f"SELECT COUNT(*) FROM `tab{table}`")[0][0]
			for table in ("Payment Ledger Entry", "Sales Invoice", "Purchase Invoice", "Error Log")
		}

	def test_the_run_reports_each_read_and_writes_nothing(self):
		before = self.table_counts()
		spy = SqlSpy(self)
		summary = self.run_here(quiet_company="_JPC2_no_such_company")
		self.assertEqual(self.table_counts(), before)
		for query in spy.queries:  # no statement of the run, Frappe's own included, is a write
			self.assertFalse(query.strip().upper().startswith(WRITE_VERBS), query)
		ids = {check["id"] for check in summary["checks"]}
		for expected in (
			"source1_keyset",
			"source1_row_constructor",
			"invoice_watermark",
			"source2_unreconcile",
			"source6_repost",
			"reconcile_party_enumeration",
			"read_ple_for_invoices",
			"read_ple_for_vouchers",
			"read_ple_keys_any_state",
			"read_invoice_headers",
			"read_schedules",
			"read_returns_against",
			"read_party_balances",
			"quiet_company",
			"finance_book",
		):
			self.assertIn(expected, ids)
		for check in summary["checks"]:
			self.assertIn(check["result"], ("PASS", "FAIL", "EXEMPT", "INFO", "SKIPPED"))
		self.assertEqual(summary["failed"], sum(c["result"] == "FAIL" for c in summary["checks"]))

	def test_the_output_has_digests_and_counts_but_no_company_name(self):
		summary = self.run_here()
		text = self.out.read_text()
		self.assertNotIn(self.fx.company, text)
		self.assertNotIn(self.fx.company, json.dumps(summary))
		self.assertEqual(self.out.stat().st_mode & 0o777, 0o600)
		data = json.loads(text)
		self.assertEqual(data["summary"]["company"], summary["company"])
		self.assertIn("details", data)
		# The in-tree lines carry pass/fail and index names only: no digit run that could be a count.
		for line in summary["lines"]:
			self.assertRegex(line, r"^(PASS|FAIL|EXEMPT|INFO|SKIPPED) ")

	def test_the_quiet_company_read_returns_no_row_and_records_handler_counters(self):
		summary = self.run_here(quiet_company="_JPC2_no_such_company")
		details = json.loads(self.out.read_text())["details"]["quiet_company"]
		self.assertEqual(details["rows_returned"], 0)
		self.assertIn("Handler_read_next", details["handler"])
		self.assertEqual(next(c for c in summary["checks"] if c["id"] == "quiet_company")["result"], "PASS")

	def test_finance_book_count_is_in_the_details_only(self):
		self.run_here()
		details = json.loads(self.out.read_text())["details"]["finance_book"]
		self.assertEqual(details["rows_with_finance_book"], 0)
		self.assertGreater(details["rows_total"], 0)


# ---- S6: get_list child fields (R1a-AC71) ------------------------------------------------------------


class TestS6Guards(TestCase):
	"""Every guard of S3 holds for S6: site, output path, enqueue, read-only session, SQL, user."""

	def setUp(self):
		use_test_key(self)
		require_calendar_test_site()
		self.out = Path(tempfile.mkdtemp()) / "out.json"

	def run_here(self, **kwargs):
		with (
			patch.object(probe, "PLAYGROUND_SITE", frappe.local.site),
			patch.object(probe, "_require_company"),
			patch.object(probe, "_s6_users", lambda *args: [("unrestricted", "Administrator")]),
		):
			return probe.s6_child_fields("X", str(kwargs.pop("out", self.out)), "Administrator", **kwargs)

	def test_s6_refuses_test_site(self):
		spy = SqlSpy(self)
		with self.assertRaises(RuntimeError) as raised:
			probe.s6_child_fields("X", str(self.out), "Administrator")
		self.assertIn("only", str(raised.exception))
		self.assertEqual(spy.queries, [])
		self.assertFalse(self.out.exists())

	def test_s6_output_outside_git(self):
		spy = SqlSpy(self)
		with self.assertRaises(RuntimeError) as raised:
			self.run_here(out=REPO / "jarvis" / "out.json")
		self.assertIn("outside the repository", str(raised.exception))
		self.assertEqual(spy.queries, [])

	def test_s6_guards_are_active_during_the_measurement(self):
		seen = {}

		def measure(*args, **kwargs):
			with self.assertRaises(probe.EnqueueRefused):
				frappe.enqueue("frappe.ping")
			seen["read_only"] = int(frappe.db.sql("SELECT @@session.tx_read_only")[0][0])
			with self.assertRaises(probe.WriteRefused):
				frappe.db.sql("UPDATE tabSeries SET current = current WHERE name = '_none_'")
			return {"checks": [], "details": {}}

		before = frappe.session.user
		spy = SqlSpy(self)  # installed first, so the guard of the probe sits in front of it
		with patch.object(probe, "_s6_measure", measure):
			self.run_here()
		self.assertEqual(seen["read_only"], 1)
		self.assertFalse(
			[q for q in spy.queries if q.startswith("UPDATE")], "a refused write never reaches the database"
		)
		self.assertEqual(frappe.session.user, before)
		frappe.db.sql("UPDATE tabSeries SET current = current WHERE name = '_none_'")  # writable again

	def test_s6_user_is_restored_after_an_error(self):
		def measure(*args, **kwargs):
			frappe.set_user("Guest")
			raise ValueError("boom")

		before = frappe.session.user
		with patch.object(probe, "_s6_measure", measure), self.assertRaises(ValueError):
			self.run_here()
		self.assertEqual(frappe.session.user, before)

	def test_acting_as_restores_the_user(self):
		before = frappe.session.user
		with self.assertRaises(ValueError), probe.acting_as("Guest"):
			self.assertEqual(frappe.session.user, "Guest")
			raise ValueError
		self.assertEqual(frappe.session.user, before)

	def test_s6_users_refuse_guest_missing_and_duplicate_users(self):
		for unrestricted, restricted in (
			("Guest", ()),
			("_jpc2_no_such_user@example.com", ()),
			("Administrator", ("Administrator",)),
			("Administrator", ("Guest",)),
		):
			with (
				self.subTest(unrestricted=unrestricted, restricted=restricted),
				self.assertRaises(RuntimeError),
			):
				probe._s6_users(unrestricted, restricted)
		self.assertEqual(probe._s6_users("Administrator", ()), [("unrestricted", "Administrator")])


class TestS6Run(TestCase):
	"""A `_JPC2_` company with two customers, committed (the read-only session rolls back first), removed afterwards."""

	def setUp(self):
		use_test_key(self)
		require_calendar_test_site()
		frappe.set_user("Administrator")
		self.out = Path(tempfile.mkdtemp()) / "out.json"
		self.fx = CalendarFixtures(prefix="_JPC2_" + uuid4().hex[:8])
		self.other_customer = self.fx.insert(
			"Customer",
			"OtherCustomer",
			customer_name=self.fx.prefix + "Other",
			customer_type="Company",
			disabled=0,
		)
		self.other_supplier = self.fx.insert(
			"Supplier",
			"OtherSupplier",
			supplier_name=self.fx.prefix + "Other",
			supplier_type="Company",
			disabled=0,
		)
		for side, own, other in (
			("Receivable", self.fx.customer, self.other_customer),
			("Payable", self.fx.supplier, self.other_supplier),
		):
			self.fx.invoice((40, 60), side=side, paid=30, supplier=own)
			self.fx.invoice((100,), side=side, supplier=own)
			self.fx.invoice((25, 25, 50), side=side, supplier=other)
			self.fx.invoice(
				(10,), side=side, schedules=False, supplier=other
			)  # no schedule row: the left join keeps it
		self.full = self.fx.user("Accounts Manager")
		self.restricted = self.fx.user("Accounts Manager")
		self.no_read = self.fx.user("Desk User")
		self.users = [self.full, self.restricted, self.no_read]
		for allow, value in (("Customer", self.fx.customer), ("Supplier", self.fx.supplier)):
			frappe.get_doc(
				{"doctype": "User Permission", "user": self.restricted, "allow": allow, "for_value": value}
			).insert(ignore_permissions=True)
		frappe.db.commit()
		self.addCleanup(self.clean_up)

	def clean_up(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.db.delete("User Permission", {"user": ("in", self.users)})
		for doctype, name in reversed(self.fx.created):
			frappe.db.delete(doctype, {"name": name})
		for user in self.users:
			frappe.delete_doc("User", user, force=True, ignore_permissions=True)
		frappe.db.commit()
		frappe.clear_cache()

	def run_here(self, restricted=None, **kwargs):
		restricted = [self.restricted, self.no_read] if restricted is None else restricted
		with patch.object(probe, "PLAYGROUND_SITE", frappe.local.site):
			return probe.s6_child_fields(self.fx.company, str(self.out), self.full, restricted, **kwargs)

	def results(self, summary):
		return {check["id"]: check["result"] for check in summary["checks"]}

	def details(self):
		return json.loads(self.out.read_text())["details"]

	def test_the_full_user_reads_every_child_field_and_the_rows_match_sql(self):
		summary = self.run_here()
		results = self.results(summary)
		details = self.details()
		unrestricted = {k: v for k, v in results.items() if k.startswith("s6_unrestricted_")}
		self.assertIn("s6_unrestricted_si_all_dotted", unrestricted)
		self.assertIn("s6_unrestricted_pi_child_query", unrestricted)
		for field in probe.CHILD_FIELDS:
			self.assertIn(f"s6_unrestricted_si_each_{field}", unrestricted)
		if current_major() == "15":
			# v15 get_list only supports string fields. The nested form uses a dict.
			for invoice in ("si", "pi"):
				check = f"s6_unrestricted_{invoice}_child_query"
				self.assertEqual(unrestricted.pop(check), "FAIL")
				self.assertEqual(details[check]["outcome"], "error")
				self.assertIn("AttributeError: 'dict' object has no attribute", details[check]["error"])
		self.assertEqual(set(unrestricted.values()), {"PASS"}, unrestricted)
		detail = details["s6_unrestricted_si_all_dotted"]
		self.assertEqual(detail["outcome"], "allowed")
		self.assertTrue(detail["match"])
		# 2 + 1 + 3 schedule rows and one invoice with none (a left join row): 7 rows, 4 invoices
		self.assertEqual((detail["rows"], detail["rows_expected"]), (7, 7))
		self.assertEqual(details["s6_unrestricted_si_parent_only"]["rows"], 4)

	def test_the_user_permission_user_gets_only_the_rows_of_the_parent_list(self):
		summary = self.run_here()
		results = self.results(summary)
		details = self.details()
		detail = details["s6_restricted_si_all_dotted"]
		self.assertEqual(detail["outcome"], "allowed")
		self.assertEqual((detail["rows"], detail["rows_expected"], detail["leak"]), (3, 3, 0))
		self.assertTrue(detail["match"])
		self.assertEqual(details["s6_restricted_pi_all_dotted"]["rows"], 3)
		self.assertEqual(results["s6_restricted_si_all_dotted"], "INFO")
		self.assertNotIn("FAIL", [v for k, v in results.items() if k.startswith("s6_restricted_")])

	def test_a_user_without_read_gets_no_row_and_no_purchase_invoice_form(self):
		"""A shared invoice of another test can make a read allowed with zero rows: the rule is no row, never a leak."""
		summary = self.run_here()
		details = self.details()
		forms = [key for key in details if key.startswith("s6_restricted_b_") and "outcome" in details[key]]
		self.assertEqual(len(forms), 2 * len(probe._s6_forms("X")))
		for key in forms:
			with self.subTest(key):
				self.assertEqual((details[key]["rows"], details[key]["leak"]), (0, 0))
				if "_pi_" in key:
					self.assertEqual(details[key]["outcome"], "refused")
		self.assertIn("PermissionError", details["s6_restricted_b_pi_all_dotted"]["error"])
		self.assertIn(
			"no read", " ".join(c["note"] for c in summary["checks"] if c["id"] == "s6_restricted_b_user")
		)
		self.assertNotIn(
			"FAIL", [c["result"] for c in summary["checks"] if c["id"].startswith("s6_restricted_b_")]
		)

	def test_a_wrong_row_count_or_value_for_the_full_user_fails(self):
		real = frappe.get_list

		def short(doctype, *args, **kwargs):
			rows = real(doctype, *args, **kwargs)
			return rows[:-1] if kwargs.get("fields") != ["name"] and rows else rows

		with patch.object(frappe, "get_list", short):
			summary = self.run_here()
		self.assertEqual(self.results(summary)["s6_unrestricted_si_all_dotted"], "FAIL")
		self.assertGreater(summary["failed"], 0)

		def wrong(doctype, *args, **kwargs):
			rows = real(doctype, *args, **kwargs)
			for row in rows:
				if "ps_base_payment_amount" in row and row["ps_base_payment_amount"] is not None:
					row["ps_base_payment_amount"] += 1
			return rows

		with patch.object(frappe, "get_list", wrong):
			summary = self.run_here()
		self.assertEqual(self.results(summary)["s6_unrestricted_si_each_base_payment_amount"], "FAIL")

	def test_a_child_read_that_leaks_a_parent_the_parent_list_refuses_fails(self):
		real = frappe.get_list
		other_parent = real(
			"Sales Invoice",
			fields=["name"],
			filters=[["customer", "=", self.other_customer]],
			limit_page_length=1,
		)

		def leaky(doctype, *args, **kwargs):
			rows = real(doctype, *args, **kwargs)
			if (
				frappe.session.user == self.restricted
				and doctype == "Sales Invoice"
				and kwargs["fields"][0] == "name"
				and len(kwargs["fields"]) > 1
			):
				return rows + [{"name": other_parent[0]["name"], "ps_due_date": None}]
			return rows

		with patch.object(frappe, "get_list", leaky):
			summary = self.run_here()
		self.assertEqual(self.results(summary)["s6_restricted_si_all_dotted"], "FAIL")
		note = next(c["note"] for c in summary["checks"] if c["id"] == "s6_restricted_si_all_dotted")
		self.assertIn("refuses", note, "the leak is named, not hidden behind a row-count difference")
		self.assertEqual(self.details()["s6_restricted_si_all_dotted"]["leak"], 1)

	def test_a_dropped_field_is_recorded_not_failed_for_a_restricted_user(self):
		real = frappe.get_list

		def masked(doctype, *args, **kwargs):
			rows = real(doctype, *args, **kwargs)
			if frappe.session.user == self.restricted:
				for row in rows:
					row.pop("ps_paid_amount", None)
			return rows

		with patch.object(frappe, "get_list", masked):
			summary = self.run_here()
		details = self.details()
		self.assertEqual(details["s6_restricted_si_each_paid_amount"]["outcome"], "dropped")
		self.assertEqual(details["s6_restricted_si_all_dotted"]["outcome"], "partial")
		self.assertEqual(self.results(summary)["s6_restricted_si_each_paid_amount"], "INFO")

	def test_nothing_is_written_and_the_user_is_restored(self):
		tables = (
			"Payment Schedule",
			"Sales Invoice",
			"Purchase Invoice",
			"Error Log",
			"Version",
			"Access Log",
		)
		count = lambda: {t: frappe.db.sql(f"SELECT COUNT(*) FROM `tab{t}`")[0][0] for t in tables}  # noqa: E731
		before, user = count(), frappe.session.user
		spy = SqlSpy(self)
		self.run_here()
		self.assertEqual(count(), before)
		self.assertEqual(frappe.session.user, user)
		for query in spy.queries:
			self.assertFalse(query.strip().upper().startswith(WRITE_VERBS), query)

	def test_the_output_has_no_names_and_the_lines_no_counts(self):
		summary = self.run_here()
		text = self.out.read_text()
		for name in (self.fx.company, self.full, self.restricted, self.no_read, self.fx.customer):
			self.assertNotIn(name, text)
			self.assertNotIn(name, json.dumps(summary))
		self.assertEqual(self.out.stat().st_mode & 0o777, 0o600)
		for line in summary["lines"]:
			self.assertRegex(line, r"^(PASS|FAIL|EXEMPT|INFO|SKIPPED) ")
			self.assertNotRegex(re.sub(r"\bs6\b|s6_", "", line), r"\d")

	def test_the_unrestricted_user_must_be_unrestricted(self):
		summary = self.run_here(restricted=[])
		self.assertEqual(self.results(summary)["s6_unrestricted_user"], "PASS")
		with patch.object(probe, "PLAYGROUND_SITE", frappe.local.site):
			summary = probe.s6_child_fields(self.fx.company, str(self.out), self.restricted, [])
		self.assertEqual(self.results(summary)["s6_unrestricted_user"], "FAIL")
		with patch.object(probe, "PLAYGROUND_SITE", frappe.local.site):
			summary = probe.s6_child_fields(self.fx.company, str(self.out), self.no_read, [])
		self.assertEqual(self.results(summary)["s6_unrestricted_user"], "FAIL")

	def test_a_company_without_invoices_is_skipped(self):
		empty = CalendarFixtures(prefix="_JPC2_" + uuid4().hex[:8])
		frappe.db.commit()
		self.addCleanup(self.remove_company, empty)
		with patch.object(probe, "PLAYGROUND_SITE", frappe.local.site):
			summary = probe.s6_child_fields(empty.company, str(self.out), self.full, [])
		forms = [c for c in summary["checks"] if c["id"].startswith("s6_unrestricted_")]
		self.assertEqual({c["result"] for c in forms} - {"PASS"}, {"SKIPPED"})
		self.assertEqual(summary["failed"], 0)

	@staticmethod
	def remove_company(fixture):
		frappe.db.rollback()
		for doctype, name in reversed(fixture.created):
			frappe.db.delete(doctype, {"name": name})
		frappe.db.commit()
