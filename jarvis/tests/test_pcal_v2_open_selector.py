"""The open-voucher selector core (`open_index/open_selector.py`).

The selector decides which vouchers can still have index rows. Its rules are the superset table of the plan: a
voucher is a candidate when its target group is open, when it writes to an owner-less target (any sum), when a ledger
row of it has a NULL/'' against key, and when it is the credit-note partner of another candidate.

The tests read nothing from the index: they build ledger rows on a fixture company and compare the company path and
the walk path with each other and with a plain-Python oracle that applies the builder rule.
"""

import hashlib
import json
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from itertools import count
from random import Random
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.utils import get_datetime, now_datetime

from jarvis.payment_calendar import read_log
from jarvis.payment_calendar.open_index import build_summary, ledger_reads, metrics
from jarvis.payment_calendar.open_index import constants as c
from jarvis.payment_calendar.open_index import open_selector as selector
from jarvis.tests.payment_calendar_fixtures import CalendarFixtures, require_calendar_test_site

SI, PI, JE, PE = "Sales Invoice", "Purchase Invoice", "Journal Entry", "Payment Entry"
AGAINST_INDEX = "against_voucher_no_against_voucher_type_index"
D = Decimal
ORDER_TYPES = ("Sales Order", "Purchase Order")


def r(vt, vno, at, ano, amount, *, account="ACC", party_type="Customer", party="P", acc_amount=None):
	"""A row as `group_rows` takes it (a tuple of the selector's columns)."""
	acc = amount if acc_amount is None else acc_amount
	return (vt, vno, at, ano, account, party_type, party, amount, acc)


class GroupRowsCase(TestCase):
	"""`group_rows` is pure: no database."""

	def open_of(self, *rows):
		return selector.group_rows(rows)[0]

	def test_open_when_company_sum_nonzero(self):
		rows = [r(SI, "I1", SI, "I1", D(100)), r(PE, "P1", SI, "I1", D(-60))]
		self.assertEqual(self.open_of(*rows), {(SI, "I1")})

	def test_open_when_only_account_sum_nonzero(self):
		rows = [
			r(SI, "I1", SI, "I1", D(100), acc_amount=D(100)),
			r(PE, "P1", SI, "I1", D(-100), acc_amount=D(-90)),
		]
		self.assertEqual(self.open_of(*rows), {(SI, "I1")})

	def test_closed_group_not_selected(self):
		rows = [r(SI, "I1", SI, "I1", D(100)), r(PE, "P1", SI, "I1", D(-100))]
		self.assertEqual(self.open_of(*rows), set())

	def test_near_zero_group_selected(self):
		rows = [r(SI, "I1", SI, "I1", D("100")), r(PE, "P1", SI, "I1", D("-99.999999999"))]
		self.assertEqual(self.open_of(*rows), {(SI, "I1")})

	def test_amounts_may_be_text(self):
		"""The reads give money as text (G-7): the sums are exact decimals, never floats."""
		rows = [r(SI, "I1", SI, "I1", "0.1"), r(PE, "P1", SI, "I1", "0.2"), r(PE, "P2", SI, "I1", "-0.3")]
		self.assertEqual(self.open_of(*rows), set())

	def test_group_key_includes_party_and_account(self):
		by_party = [r(SI, "I1", SI, "I1", D(100), party="A"), r(PE, "P1", SI, "I1", D(-100), party="B")]
		by_account = [r(SI, "I2", SI, "I2", D(100), account="X"), r(PE, "P2", SI, "I2", D(-100), account="Y")]
		self.assertEqual(self.open_of(*by_party), {(SI, "I1")})
		self.assertEqual(self.open_of(*by_account), {(SI, "I2")})

	def test_null_against_row_in_no_group(self):
		"""A row with a NULL/'' against no joins no group: its writer is `null_wri`, whatever the sum (C3-COR-1)."""
		for empty in (None, "", " "):
			with self.subTest(no=empty):
				rows = [r(JE, "W1", None, empty, D(-100)), r(JE, "W2", JE, "W2", D(100))]
				open_targets, detail = selector.group_rows(rows)
				self.assertEqual(open_targets, {(JE, "W2")})
				self.assertEqual(detail["null_writers"], {(JE, "W1")})
				self.assertNotIn((JE, "W1"), detail["own_seen"])

	def test_null_type_row_in_no_group(self):
		"""A row with a NULL/'' against type and a no X joins no group, not even X's (C3-COR-1, C4-COR-d)."""
		for empty in (None, "", " "):
			with self.subTest(type=empty):
				rows = [r(JE, "W", empty, "X", D(-50)), r(JE, "V", JE, "X", D(50))]
				open_targets, detail = selector.group_rows(rows)
				self.assertEqual(open_targets, {(JE, "X")})
				self.assertEqual(detail["null_writers"], {(JE, "W")})
				self.assertEqual(detail["writers"][(JE, "X")], {(JE, "V")})

	def test_writers_and_own_seen_per_target(self):
		rows = [
			r(SI, "I1", SI, "I1", D(100)),
			r(PE, "P1", SI, "I1", D(-30)),
			r(PE, "P2", SI, "I1", D(-30)),
			r(JE, "J1", "Exchange Rate Revaluation", "E1", D(5)),
		]
		_, detail = selector.group_rows(rows)
		self.assertEqual(detail["writers"][(SI, "I1")], {(SI, "I1"), (PE, "P1"), (PE, "P2")})
		self.assertEqual(detail["own_seen"], {(SI, "I1")})
		self.assertEqual(detail["writers"][("Exchange Rate Revaluation", "E1")], {(JE, "J1")})
		self.assertEqual(detail["groups"], 2)

	def test_case_variants_are_distinct_targets(self):
		rows = [r(SI, "INV-1", SI, "INV-1", D(100)), r(SI, "inv-1 ", SI, "inv-1 ", D(-100))]
		self.assertEqual(self.open_of(*rows), {(SI, "INV-1"), (SI, "inv-1 ")})


class SelectorCase(TestCase):
	"""Ledger rows on a fixture company, rolled back after each test."""

	def setUp(self):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		self.fx = CalendarFixtures()
		self.company = self.fx.company
		self.serial = count(1)
		ledger_reads._INDEX_PRESENT.clear()
		self.addCleanup(ledger_reads._INDEX_PRESENT.clear)
		self.addCleanup(patch.stopall)
		metrics._reset_queue()
		self.addCleanup(metrics._reset_queue)
		self.clock = count(1)
		self.base = now_datetime() - timedelta(days=2)

	def tearDown(self):
		frappe.db.rollback()

	def summary(self, verdict, *, mode="shadow", version=None, company=None, **counters):
		company = company or self.company
		build = next(self.serial)
		frappe.get_doc(
			{
				"doctype": c.DOCTYPE_BUILD_SUMMARY,
				"name": hashlib.sha1(f"{company}\0{build}".encode()).hexdigest(),
				"company": company,
				"build_version": build,
				"selector_version": c.SELECTOR_VERSION if version is None else version,
				"flipped_at": self.base + timedelta(minutes=next(self.clock)),
				"mode_frozen": mode,
				"mode_effective": mode,
				"verdict": verdict,
				"counters": json.dumps(counters),
				"sample": "[]",
			}
		).db_insert()

	# -- builders -------------------------------------------------------------------

	def nm(self, name):
		return self.fx.prefix + name

	def ple(self, vt, vno, at, ano, amount, *, fx=None, delinked=0, acc_amount=None, side="Payable", **extra):
		fx = fx or self.fx
		receivable = side == "Receivable"
		values = {
			"company": fx.company,
			"posting_date": fx.today,
			"account_type": side,
			"account": fx.receivable if receivable else fx.payable,
			"account_currency": "INR",
			"party_type": "Customer" if receivable else "Supplier",
			"party": fx.customer if receivable else fx.supplier,
			"voucher_type": vt,
			"voucher_no": vno,
			"against_voucher_type": at,
			"against_voucher_no": ano,
			"amount": amount,
			"amount_in_account_currency": amount if acc_amount is None else acc_amount,
			"delinked": delinked,
			**extra,
		}
		return fx.insert("Payment Ledger Entry", f"Row{next(self.serial)}", **values)

	def own(self, vt, vno, amount, **kw):
		return self.ple(vt, vno, vt, vno, amount, **kw)

	def invoice(self, name, *, is_return=0, return_against=None, doctype=SI):
		"""A submitted invoice header named `name` (the selector reads `return_against` of it)."""
		party = "customer" if doctype == SI else "supplier"
		frappe.get_doc(
			{
				"doctype": doctype,
				"name": name,
				"company": self.company,
				party: self.fx.customer if doctype == SI else self.fx.supplier,
				"posting_date": self.fx.today,
				"docstatus": 1,
				"is_return": is_return,
				"return_against": return_against,
				"update_outstanding_for_self": 0,
			}
		).db_insert()
		self.fx.created.append((doctype, name))
		return name

	# -- runners --------------------------------------------------------------------

	def run_path(self, path, company=None, limit=50, scan=100_000, **extra):
		"""Run `select_unit` to its end on `path`; return (candidates, units)."""
		cursor = {"path": path, "limit": limit, "scan": scan, **extra}
		candidates, units = {}, []
		while not cursor.get("done"):
			unit = selector.select_unit(company or self.company, cursor)
			units.append(unit)
			for key, reason in unit.candidates.items():
				candidates.setdefault(key, reason)
			cursor = unit.cursor
			self.assertLess(len(units), 300, "the selector does not end")
		return candidates, units

	def both_paths(self, **kw):
		walk, _ = self.run_path("walk", **kw)
		company, _ = self.run_path("company", **kw)
		self.assertEqual(set(walk), set(company))
		return company

	def record(self):
		"""The ledger reads that return tuples, as [(sql, values, rows)]: every `frappe.qb` and raw read of the selector."""
		seen = []
		real = frappe.db.sql

		def wrapper(sql, *args, **kwargs):
			rows = real(sql, *args, **kwargs)
			if (
				"tabPayment Ledger Entry" in sql
				and not kwargs.get("as_dict")
				and not sql.startswith("EXPLAIN")
			):
				seen.append((sql, args[0] if args else None, rows))
			return rows

		patch.object(frappe.db, "sql", wrapper).start()
		return seen

	def explain(self, sql, values):
		if sql.startswith("SET STATEMENT"):  # the company-path reads run under max_statement_time
			sql = sql.split(" FOR ", 1)[1]
		return frappe.db.sql("EXPLAIN " + sql, values or (), as_dict=True)

	def build_shapes(self):
		"""One row set per way a voucher gets an Open Item row (the superset table of the plan)."""
		n, own, ple = self.nm, self.own, self.ple
		own(SI, n("A1"), 100)  # open invoice
		own(SI, n("A2"), 100)  # closed invoice
		ple(PE, n("P2"), SI, n("A2"), -100)
		own(SI, n("A3"), 100)  # partly paid
		ple(PE, n("P3"), SI, n("A3"), -40)
		own(SI, n("A4"), 100, acc_amount=100)  # company sum 0, account sum not 0
		ple(PE, n("P4"), SI, n("A4"), -100, acc_amount=-90)
		own(PE, n("P5"), -50)  # unallocated payment
		ple(JE, n("J6a"), "Exchange Rate Revaluation", n("ERR-6"), 10)  # owner-less target, sums to 0
		ple(JE, n("J6b"), "Exchange Rate Revaluation", n("ERR-6"), -10)
		ple(PE, n("P7"), "Sales Order", n("SO-7"), -30)  # advance against an order
		ple(JE, n("J8a"), "Payroll Entry", n("PAY-8"), 5)  # a Payroll Entry that has no row of its own
		ple(JE, n("J8b"), "Payroll Entry", n("PAY-8"), -5)
		ple(JE, n("J9a"), None, None, -100)  # NULL against, cancels with the own row of J9b
		own(JE, n("J9b"), 100)
		ple(JE, n("J10a"), None, n("X10"), -50)  # NULL type, a no that a foreign row settles
		ple(JE, n("J10b"), JE, n("X10"), 50)
		own(SI, n("A11"), 100, delinked=1)  # delinked: only the payment counts
		ple(PE, n("P11"), SI, n("A11"), -100)
		own(SI, n("A12"), 100, side="Receivable", party_type="Employee")  # a report drops the row
		own(SI, n("INV-1"), 100)  # case and trailing-space variants are distinct targets
		own(SI, n("inv-1 "), -100)
		a14 = self.invoice(n("A14"))  # a credit note folded onto an open original
		cn14 = self.invoice(n("CN14"), is_return=1, return_against=a14)
		own(SI, a14, 100)
		ple(SI, cn14, SI, a14, -30)
		a15 = self.invoice(n("A15"))  # an original that its credit note closes
		cn15 = self.invoice(n("CN15"), is_return=1, return_against=a15)
		own(SI, a15, 100)
		ple(SI, cn15, SI, a15, -100)
		a16 = self.invoice(n("A16"))  # a credit note that is a candidate by a NULL row brings its original
		cn16 = self.invoice(n("CN16"), is_return=1, return_against=a16)
		own(SI, a16, 100)
		ple(PE, n("P16"), SI, a16, -100)
		ple(SI, cn16, None, None, -20)
		own(SI, n("A17"), 100, party=n("PartyX"))  # two parties whose sums cancel in total
		ple(PE, n("P17"), SI, n("A17"), -100, party=n("PartyY"))

	def build_random(self, seed=11, rows=60):
		rnd = Random(seed)
		n = self.nm
		self.invoice(n("V1"))
		self.invoice(n("V2"), is_return=1, return_against=n("V1"))
		self.invoice(n("V3"))
		for _ in range(rows):
			vt = rnd.choice((SI, SI, PE, JE))
			vno = n(f"V{rnd.randint(1, 8)}")
			kind = rnd.random()
			if kind < 0.4:
				at, ano = vt, vno
			elif kind < 0.75:
				at, ano = rnd.choice((SI, JE)), n(f"V{rnd.randint(1, 8)}")
			elif kind < 0.85:
				at, ano = rnd.choice((None, "", SI)), rnd.choice((None, "", n("V4")))
			else:
				at, ano = rnd.choice(("Sales Order", "Payroll Entry", "Exchange Rate Revaluation")), n("T9")
			amount = rnd.choice((100, -100, 40, -40, 0))
			side = rnd.choice(("Payable", "Receivable"))
			base_party = self.fx.customer if side == "Receivable" else self.fx.supplier
			base_account = self.fx.receivable if side == "Receivable" else self.fx.payable
			self.ple(
				vt,
				vno,
				at,
				ano,
				amount,
				delinked=int(rnd.random() < 0.1),
				side=side,
				# case and trailing-space variants: exact groups for the builder, one group for the collation
				party=rnd.choice((base_party, base_party.upper(), base_party + " ")),
				account=rnd.choice((base_account, base_account.upper(), base_account + " ")),
			)


# the plain-Python rule of the builder (not the spike's `TARGET_T`/`TARGET_N`, not `_against`): the oracle of the parity tests
def oracle(company):
	rows = frappe.db.sql(
		"SELECT voucher_type, voucher_no, against_voucher_type, against_voucher_no, account, account_type, "
		"party_type, party, CAST(amount AS CHAR), CAST(amount_in_account_currency AS CHAR), delinked "
		"FROM `tabPayment Ledger Entry` WHERE company = %s",
		company,
	)
	sums, writers, owners_any, nulls = defaultdict(lambda: [D(0), D(0)]), defaultdict(set), set(), set()
	for vt, vno, at, ano, account, atype, ptype, party, amount, acc, delinked in rows:
		report = not (
			(atype or "") == "Receivable" and (ptype if ptype is not None else "Employee") == "Employee"
		)
		if report:
			owners_any.add((vt, vno))
		if delinked or not report:
			continue
		if not (at or "").rstrip(" ") or not (ano or "").rstrip(" "):
			nulls.add((vt, vno))
			continue
		cell = sums[((at, ano), account, ptype, party)]
		cell[0] += D(amount)
		cell[1] += D(acc)
		writers[(at, ano)].add((vt, vno))
	chosen = {key[0] for key, cell in sums.items() if cell[0] or cell[1]}
	owner_less = {target for target in writers if target not in owners_any}
	chosen |= owner_less | {key for target in owner_less for key in writers[target]} | nulls
	chosen = {key for key in chosen if key[0] not in ORDER_TYPES}
	return oracle_closure(company, chosen)


def oracle_closure(company, keys):
	closed = set(keys)
	while True:
		added = set()
		for doctype in (SI, PI):
			names = tuple(name for kind, name in closed if kind == doctype)
			if not names:
				continue
			query = (
				f"SELECT name, return_against FROM `tab{doctype}` WHERE {{column}} IN %s AND company = %s "
				"AND docstatus = 1 AND is_return = 1 AND update_outstanding_for_self = 0"
			)
			for _, original in frappe.db.sql(query.format(column="name"), (names, company)):
				if original:
					added.add((doctype, original))
			for credit_note, _ in frappe.db.sql(query.format(column="return_against"), (names, company)):
				added.add((doctype, credit_note))
		if not added - closed:
			return closed
		closed |= added


def ledger_reads_cases():
	"""(name, account_type, party_type, kept by REPORT_LINES) of `test_pcal_v2_ledger_reads`."""
	from jarvis.tests.test_pcal_v2_ledger_reads import REPORT_LINE_CASES

	return REPORT_LINE_CASES


class OddCompanyNameCase(SelectorCase):
	"""A company name is user text: `%`, a quote and a backslash in it must reach the database as a bound value.

	A statement that holds the name as a literal fails under the driver (`sql % values`), and a build then falls back
	to the full pass on every run. The fixture of each name gets the same rows as the plain company; the candidates,
	named without the fixture prefix, must be the same on both paths.
	"""

	NAMES = ("Acme 100% Ltd", "O'Brien \\ Sons", "50%s %(company)s {0} Co")

	def candidates(self, path):
		found = self.run_path(path, limit=7)[0]
		prefix = self.fx.prefix
		return {(kind, no.removeprefix(prefix)): reason for (kind, no), reason in found.items()}

	def use_company(self, name):
		"""Switch the fixture to a new company named after `name` (rolled back with the test)."""
		self.fx = CalendarFixtures(prefix=f"{name} {uuid4().hex[:8]}")
		self.company = self.fx.company
		self.assertIn(name, self.company)

	def test_candidates_equal_those_of_a_plain_name_on_both_paths(self):
		self.build_shapes()
		plain = {path: self.candidates(path) for path in ("company", "walk")}
		self.assertGreater(len(plain["company"]), 15)
		self.assertEqual(plain["company"].keys(), plain["walk"].keys())
		for name in self.NAMES:
			self.use_company(name)
			self.build_shapes()
			for path in ("company", "walk"):
				with self.subTest(name=name, path=path):
					self.assertEqual(self.candidates(path), plain[path])
			with self.subTest(name=name, rule="oracle"):
				self.assertEqual(set(self.both_paths(limit=7)), oracle(self.company))

	def test_the_counts_and_the_path_choice_read_the_company(self):
		for name in self.NAMES:
			self.use_company(name)
			for _ in range(3):
				self.own(SI, self.nm(f"R{next(self.serial)}"), 1)
			with self.subTest(name=name):
				self.assertEqual(selector.choose_path(self.company), ("company", 3))
				self.assertEqual(selector.company_entries(self.company), 3)
				self.assertFalse(selector.walk_after_dead_company(self.company))

	def test_an_against_no_with_odd_characters_is_bound_too(self):
		"""The walk reads one `no` by an aggregate (and lists its spellings): the no is user text as well."""
		odd = self.nm("INV-100% O'B \\ {0}")
		for number in range(5):
			self.ple(PE, self.nm(f"P{number}"), SI, odd, -20)
		self.own(SI, odd, 100)
		self.own(SI, odd.upper(), -100)
		seen = self.record()
		for limit in (1, 2):
			with self.subTest(limit=limit):
				found, units = self.run_path("walk", limit=limit)
				self.assertTrue(any(unit.aggregated for unit in units))
				self.assertEqual(
					found, {(SI, odd.upper()): "open"}
				)  # the own row of `odd` is paid, its case variant is not
		self.assertEqual({row[3] for row in selector.target_aggregate(self.company, odd)}, {odd})
		for sql, _, _ in seen:
			self.assertNotIn(odd, sql)

	def test_no_statement_holds_the_name_as_text(self):
		"""Every ledger statement of both paths binds the company: its text holds the name nowhere."""
		for name in self.NAMES:
			self.use_company(name)
			self.build_shapes()
			seen = self.record()
			selector.choose_path(self.company)
			selector.company_entries(self.company)
			self.run_path("company", limit=7)
			self.run_path("walk", limit=7)
			self.assertTrue(seen)
			for sql, _, _ in seen:
				with self.subTest(name=name, sql=sql[:70]):
					self.assertNotIn(name, sql)
					self.assertNotIn(self.company, sql)


class PathChoiceCase(SelectorCase):
	def rows_of_company(self, how_many):
		for _ in range(how_many):
			self.own(SI, self.nm(f"R{next(self.serial)}"), 1)

	def test_company_entries_is_not_capped_by_the_company_path(self):
		"""N2: the budget of the walk is sized by the real row count, up to `ENTRIES_COUNT_MAX` only."""
		with patch.object(selector, "SELECT_COMPANY_READ_MAX", 2):
			self.rows_of_company(7)
			self.assertEqual(selector.choose_path(self.company), ("walk", 3))
			self.assertEqual(selector.company_entries(self.company), 7)
			with patch.object(selector, "ENTRIES_COUNT_MAX", 4):
				self.assertEqual(selector.company_entries(self.company), 4)

	def test_company_entries_runs_under_a_statement_time(self):
		"""m-2: the count runs under the writer lock, so it is capped; a stopped count is None, not an error."""
		self.rows_of_company(3)
		seen = self.record()
		with patch.object(selector, "SELECT_ENTRIES_STATEMENT_S", 7):
			self.assertEqual(selector.company_entries(self.company), 3)
		timed = [sql for sql, _, _ in seen if sql.startswith("SET STATEMENT max_statement_time=7 FOR SELECT")]
		self.assertEqual(len(timed), 1)
		with patch.object(selector, "_query", side_effect=Exception(1969, "Query execution was interrupted")):
			self.assertIsNone(selector.company_entries(self.company))
		with patch.object(selector, "_query", side_effect=ValueError("not a timeout")):
			with self.assertRaises(ValueError):
				selector.company_entries(self.company)

	def test_path_chosen_by_bounded_count(self):
		"""The count is bounded by the cap (+1): 5 rows take the company path, 6 or more the walk."""
		seen = self.record()
		with patch.object(selector, "SELECT_COMPANY_READ_MAX", 5):
			self.rows_of_company(5)
			self.assertEqual(selector.choose_path(self.company), ("company", 5))
			self.rows_of_company(1)
			self.assertEqual(selector.choose_path(self.company), ("walk", 6))
			self.rows_of_company(3)
			self.assertEqual(selector.choose_path(self.company), ("walk", 6))
		sql, values, _ = next(entry for entry in seen if "COUNT(" in entry[0])
		derived = [row for row in self.explain(sql, values) if row["table"] == "tabPayment Ledger Entry"]
		self.assertEqual([row["key"] for row in derived], ["company"])
		self.assertIn("Using index", derived[0]["Extra"])

	def test_select_unit_chooses_path_when_none_is_set(self):
		self.rows_of_company(2)
		unit = selector.select_unit(self.company, {})
		self.assertEqual(unit.cursor["path"], "company")
		self.assertTrue(unit.cursor["done"])
		self.assertEqual(unit.cursor["company_rows"], 2)
		with patch.object(selector, "SELECT_COMPANY_READ_MAX", 1):
			unit = selector.select_unit(self.company, {})
		self.assertEqual(unit.cursor["path"], "walk")
		self.assertFalse(unit.cursor["done"])

	def test_company_path_reads_company_index(self):
		self.build_shapes()
		seen = self.record()
		selector.select_unit(self.company, {"path": "company"})
		grouped = [
			(sql, values)
			for sql, values, _ in seen
			if "FORCE INDEX (`company`)" in sql or "FORCE INDEX (company)" in sql
		]
		self.assertTrue(grouped)
		for sql, values in grouped:
			with self.subTest(sql=sql[:60]):
				plan = [row for row in self.explain(sql, values) if row["table"] == "tabPayment Ledger Entry"]
				self.assertEqual({row["key"] for row in plan}, {"company"})

	def test_company_path_equals_walk(self):
		"""Every shape of the superset table, NULL/'' rows and case variants: both paths give one set (C3-COR-2)."""
		self.build_shapes()
		for limit in (3, 7, 1000):
			with self.subTest(limit=limit):
				self.assertEqual(set(self.both_paths(limit=limit)), oracle(self.company))

	def test_select_equals_spike_rule(self):
		"""The union of the units is the builder rule applied in plain Python (C2-SWP-11, C3-COR-1)."""
		self.build_shapes()
		self.build_random()
		expected = oracle(self.company)
		self.assertGreater(len(expected), 15)
		for limit in (2, 5, 100):
			with self.subTest(limit=limit):
				self.assertEqual(set(self.both_paths(limit=limit)), expected)

	def test_shape_reasons(self):
		self.build_shapes()
		found = self.both_paths()
		n = self.nm
		expected = {
			(SI, n("A1")): "open",
			(SI, n("A3")): "open",
			(SI, n("A4")): "open",
			(PE, n("P5")): "open",
			(JE, n("J6a")): "orphan_wri",
			(JE, n("J6b")): "orphan_wri",
			("Exchange Rate Revaluation", n("ERR-6")): "orphan_tgt",
			(PE, n("P7")): "orphan_wri",
			("Payroll Entry", n("PAY-8")): "orphan_tgt",
			(JE, n("J9a")): "null_wri",
			(JE, n("J9b")): "open",
			(JE, n("J10a")): "null_wri",
			(JE, n("J10b")): "orphan_wri",
			(JE, n("X10")): "open",
			(SI, n("A11")): "open",
			(SI, n("INV-1")): "open",
			(SI, n("inv-1 ")): "open",
			(SI, n("A14")): "open",
			(SI, n("CN14")): "return",
			(SI, n("CN16")): "null_wri",
			(SI, n("A16")): "return",
			(SI, n("A17")): "open",
		}
		for key, reason in expected.items():
			with self.subTest(key=key):
				self.assertEqual(found.get(key), reason)
		for name in ("A2", "A12", "A15", "CN15", "P2"):
			with self.subTest(closed=name):
				self.assertNotIn(name, {key[1].removeprefix(self.fx.prefix) for key in found})
		self.assertNotIn(("Sales Order", n("SO-7")), found)

	def test_null_rows_cancel_on_purpose(self):
		"""The two shapes where a NULL row cancels a real group: both writers stay candidates (C3-COR-1)."""
		n = self.nm
		self.ple(JE, n("W1"), None, "", -100)
		self.own(JE, n("W2"), 100)
		self.own(SI, n("S1"), 100)
		self.ple(SI, n("S1"), None, None, -100)
		for path in ("company", "walk"):
			with self.subTest(path=path):
				found, _ = self.run_path(path)
				self.assertEqual(found[(JE, n("W1"))], "null_wri")
				self.assertEqual(found[(JE, n("W2"))], "open")
				self.assertIn((SI, n("S1")), found)

	def test_company_filter(self):
		other = CalendarFixtures()
		self.own(SI, self.nm("Mine"), 100)
		self.own(SI, self.nm("Theirs"), 100, fx=other)
		self.ple(JE, self.nm("JTheirs"), None, None, 5, fx=other)
		self.ple(JE, self.nm("ErrTheirs"), "Exchange Rate Revaluation", self.nm("ERR"), 5, fx=other)
		for path in ("company", "walk"):
			with self.subTest(path=path):
				found, _ = self.run_path(path)
				self.assertEqual(set(found), {(SI, self.nm("Mine"))})

	def test_delinked_and_employee_rows_ignored(self):
		n = self.nm
		self.own(SI, n("D1"), 100, delinked=1)
		self.own(SI, n("E1"), 100, side="Receivable", party_type="Employee")
		self.own(SI, n("E2"), 100, side="Payable", party_type="Employee")
		for path in ("company", "walk"):
			with self.subTest(path=path):
				found, _ = self.run_path(path)
				self.assertEqual(set(found), {(SI, n("E2"))})

	def test_broad_r2_any_sum(self):
		"""Every active writer of an owner-less target is a candidate whatever the sums (the spike's 60 JEs)."""
		n = self.nm
		for number in range(6):
			sign = 1 if number % 2 else -1
			self.ple(JE, n(f"J{number}"), "Exchange Rate Revaluation", n("ERR"), sign * 7)
		for path in ("company", "walk"):
			with self.subTest(path=path):
				found, _ = self.run_path(path)
				self.assertEqual({key for key in found if key[0] == JE}, {(JE, n(f"J{i}")) for i in range(6)})
				self.assertEqual(found[("Exchange Rate Revaluation", n("ERR"))], "orphan_tgt")

	def test_owned_target_has_no_broad_r2(self):
		"""A target with an own row (any `delinked` state) is not owner-less: its closed payments stay out."""
		n = self.nm
		self.own(SI, n("S"), 100, delinked=1)
		self.ple(PE, n("P"), SI, n("S"), -100, delinked=1)
		self.ple(PE, n("Q"), SI, n("S"), 40)
		self.ple(PE, n("R"), SI, n("S"), -40)
		for path in ("company", "walk"):
			with self.subTest(path=path):
				self.assertEqual(self.run_path(path)[0], {})

	def test_order_target_writers(self):
		n = self.nm
		self.ple(PE, n("P"), "Purchase Order", n("PO-1"), -30)
		self.ple(PE, n("Q"), "Purchase Order", n("PO-1"), 30)
		for path in ("company", "walk"):
			with self.subTest(path=path):
				self.assertEqual(
					self.run_path(path)[0], {(PE, n("P")): "orphan_wri", (PE, n("Q")): "orphan_wri"}
				)

	def test_payroll_target_stored(self):
		n = self.nm
		self.ple(JE, n("J"), "Payroll Entry", n("PAY"), 5)
		self.ple(JE, n("K"), "Payroll Entry", n("PAY"), -5)
		for path in ("company", "walk"):
			with self.subTest(path=path):
				found, _ = self.run_path(path)
				self.assertEqual(
					found,
					{
						("Payroll Entry", n("PAY")): "orphan_tgt",
						(JE, n("J")): "orphan_wri",
						(JE, n("K")): "orphan_wri",
					},
				)

	def test_return_partners_both_directions(self):
		n = self.nm
		original = self.invoice(n("O1"))  # the original is open: its credit note comes with it
		credit = self.invoice(n("C1"), is_return=1, return_against=original)
		self.own(SI, original, 100)
		self.ple(SI, credit, SI, original, -30)
		closed = self.invoice(n("O2"))  # the credit note is a candidate: its original comes with it
		note = self.invoice(n("C2"), is_return=1, return_against=closed)
		self.own(SI, closed, 100)
		self.ple(PE, n("Pay"), SI, closed, -100)
		self.ple(SI, note, None, None, -5)
		for path in ("company", "walk"):
			with self.subTest(path=path):
				found, _ = self.run_path(path)
				self.assertEqual(found[(SI, credit)], "return")
				self.assertEqual(found[(SI, closed)], "return")
				self.assertEqual(found[(SI, original)], "open")
				self.assertEqual(found[(SI, note)], "null_wri")

	def test_return_with_own_settlement_is_not_folded(self):
		n = self.nm
		original = self.invoice(n("O1"))
		credit = self.invoice(n("C1"), is_return=1, return_against=original)
		frappe.db.set_value(SI, credit, "update_outstanding_for_self", 1)
		self.own(SI, original, 100)
		self.ple(PE, n("Pay"), SI, original, -100)
		self.ple(SI, credit, None, None, 5)
		found, _ = self.run_path("company")
		self.assertEqual(set(found), {(SI, credit)})

	def test_party_and_account_case_variants_are_distinct_groups(self):
		"""'Acme' +100 and 'acme' -100 are two open groups, not one closed one: both paths and the oracle agree."""
		n = self.nm
		for kind, party_a, party_b, account_a, account_b in (
			("party-case", n("Acme"), n("acme"), None, None),
			("party-space", n("Acme"), n("Acme "), None, None),
			("account-case", None, None, self.fx.payable, self.fx.payable.upper()),
			("account-space", None, None, self.fx.payable, self.fx.payable + " "),
		):
			with self.subTest(kind=kind):
				target = n(f"T-{kind}")
				first = {"party": party_a} if party_a else {"account": account_a}
				second = {"party": party_b} if party_b else {"account": account_b}
				writer = n(f"W-{kind}")  # one writer: only the group key tells the two rows apart
				self.own(SI, target, 0, **first)
				self.ple(JE, writer, SI, target, 100, **first)
				self.ple(JE, writer, SI, target, -100, **second)
				self.assertIn((SI, target), self.run_path("company")[0])
				self.assertIn((SI, target), self.run_path("walk", limit=2)[0])  # one no, 2 rows: doubles
				self.assertIn((SI, target), self.run_path("walk", limit=1)[0])  # aggregated by SQL
				self.assertEqual(set(self.both_paths()), oracle(self.company))

	def test_report_lines_criterion_matches_the_report_filter(self):
		"""The qb criterion of the walk keeps the rows that `REPORT_LINES` keeps (the cases of the ledger reads test)."""
		expected = set()
		for suffix, side, party_type, kept in ledger_reads_cases():
			self.own(JE, self.nm(suffix), 10, account_type=side, party_type=party_type)
			self.ple(JE, self.nm(suffix + "N"), None, None, 5, account_type=side, party_type=party_type)
			if kept:
				expected |= {(JE, self.nm(suffix)), (JE, self.nm(suffix + "N"))}
		for path in ("company", "walk"):
			with self.subTest(path=path):
				self.assertEqual(set(self.run_path(path)[0]), expected)

	def test_unit_counters(self):
		self.build_shapes()
		for path in ("company", "walk"):
			with self.subTest(path=path):
				self.assert_counters(self.run_path(path, nulls={"done": True})[1][0], path)

	def assert_counters(self, unit, path):
		self.assertGreater(unit.rows, 0)
		self.assertGreaterEqual(unit.groups, unit.open_groups)
		if path == "walk":
			self.assertGreater(
				unit.groups, unit.open_groups
			)  # the company path drops the closed groups in SQL
		self.assertGreater(unit.open_groups, 0)
		self.assertGreater(unit.orphans, 0)
		self.assertGreater(unit.candidate_rows, 0)
		self.assertEqual((unit.doubled, unit.aggregated), (False, 0))


class WalkCase(SelectorCase):
	def test_page_never_splits_a_no(self):
		"""Each `no` is read whole: a closed group of 3 rows never shows as an open half (page limits 2-5)."""
		n = self.nm
		for number in range(6):
			name = n(f"I{number}")
			self.own(SI, name, 100)
			self.ple(PE, n(f"Pa{number}"), SI, name, -60)
			self.ple(PE, n(f"Pb{number}"), SI, name, -40)
		self.own(SI, n("I9"), 100)
		for limit in (2, 3, 4, 5):
			with self.subTest(limit=limit):
				found, _ = self.run_path("walk", limit=limit)
				self.assertEqual(found, {(SI, n("I9")): "open"})

	def test_null_type_row_at_page_edge_is_read(self):
		"""A row with a NULL type and a no is read by the main walk at any page edge (C1-EDG-1)."""
		n = self.nm
		for number in range(4):
			name = n(f"X{number}")
			self.own(SI, name, 100)
			self.ple(PE, n(f"P{number}"), SI, name, -100)
		self.ple(JE, n("W"), None, n("X2"), -5)
		self.ple(JE, n("W2"), "", n("X1"), -5)
		for limit in (1, 2, 3, 4, 6):
			with self.subTest(limit=limit):
				found, _ = self.run_path("walk", limit=limit, nulls={"done": True})
				self.assertEqual(found, {(JE, n("W")): "null_wri", (JE, n("W2")): "null_wri"})

	def test_null_type_row_not_in_foreign_group(self):
		"""W's NULL-type row against X is not in X's group: V's row settles X alone, as the builder reads it."""
		n = self.nm
		self.ple(JE, n("W"), None, n("X"), -100)
		self.ple(JE, n("V"), JE, n("X"), 100)
		for path in ("company", "walk"):
			with self.subTest(path=path):
				found, _ = self.run_path(path)
				self.assertEqual(found[(JE, n("X"))], "open")  # +100 alone: -100 of W is in no group
				self.assertEqual(found[(JE, n("W"))], "null_wri")
				self.assertEqual(found[(JE, n("V"))], "orphan_wri")

	def test_no_case_variants_at_page_edge(self):
		"""`INV-1` and `inv-1 ` are one `no` for the database and two targets for the builder (C2-COR-2, C3-COR-2)."""
		n = self.nm
		self.own(SI, n("INV-0"), 100)
		self.ple(PE, n("P0"), SI, n("INV-0"), -100)
		self.own(SI, n("INV-1"), 100)
		self.own(SI, n("inv-1 "), -100)
		self.own(SI, n("INV-2"), 100)
		self.ple(PE, n("P2"), SI, n("INV-2"), -100)
		for limit in (1, 2, 3, 4, 5, 10):
			with self.subTest(limit=limit):
				found, _ = self.run_path("walk", limit=limit)
				self.assertEqual(found, {(SI, n("INV-1")): "open", (SI, n("inv-1 ")): "open"})

	def test_target_aggregate_keeps_case_variants(self):
		"""One `no` over the doubling cap: the aggregate keeps the exact keys apart (C4-SWP-2)."""
		n = self.nm
		for number in range(5):
			self.ple(PE, n(f"P{number}"), SI, n("INV-1"), -20)
		self.own(SI, n("INV-1"), 100)
		self.own(SI, n("inv-1 "), -100)
		self.ple(PE, n("Q"), SI, n("INV-1 "), 100)
		self.ple(PE, n("PW"), SI, n("INV-1"), -1)  # two writers that differ in case and a trailing space
		self.ple(PE, n("pw "), SI, n("INV-1"), 1)
		rows = selector.target_aggregate(self.company, n("INV-1"))
		self.assertEqual({row[3] for row in rows}, {n("INV-1")})
		self.assertTrue(all(isinstance(value, str) for row in rows for value in row[:7]))
		writers = {(row[0], row[1]) for row in rows}
		self.assertEqual(
			writers, {(SI, n("INV-1")), (PE, n("PW")), (PE, n("pw "))} | {(PE, n(f"P{i}")) for i in range(5)}
		)
		for limit in (1, 2):
			with self.subTest(limit=limit):
				found, units = self.run_path("walk", limit=limit)
				self.assertIn((SI, n("inv-1 ")), found)
				self.assertTrue(any(unit.aggregated for unit in units))

	def test_null_walk_uses_against_index(self):
		self.ple(JE, self.nm("W"), None, None, 5)
		seen = self.record()
		found, _ = self.run_path("walk")
		self.assertEqual(found, {(JE, self.nm("W")): "null_wri"})
		walk = [(sql, values) for sql, values, _ in seen if sql.startswith("SELECT DISTINCT `voucher_type`")]
		self.assertEqual(len(walk), 1)
		plan = [row for row in self.explain(*walk[0]) if row["table"] == "tabPayment Ledger Entry"]
		self.assertEqual([row["key"] for row in plan], [AGAINST_INDEX])
		self.assertIn(plan[0]["type"], ("ref_or_null", "range"))

	def test_null_probe_index_only_without_company(self):
		"""The probe counts the whole site on the against index, no company (C2-PRF-6): another company counts."""
		other = CalendarFixtures()
		for number in range(3):
			self.ple(JE, self.nm(f"W{number}"), None, None, 1, fx=other)
		seen = self.record()
		with patch.object(selector, "NULL_WALK_MAX_ROWS", 2):
			with self.assertRaises(selector.NullRowsOver):
				selector.select_unit(self.company, {"path": "walk"})
		probe = [(sql, values) for sql, values, _ in seen if "COUNT(" in sql]
		self.assertEqual(len(probe), 1)
		sql, values = probe[0]
		self.assertNotIn("company", sql.split("WHERE")[1])
		plan = [row for row in self.explain(sql, values) if row["table"] == "tabPayment Ledger Entry"]
		self.assertEqual([row["key"] for row in plan], [AGAINST_INDEX])
		self.assertIn("Using index", plan[0]["Extra"])

	def test_null_walk_under_cap_goes_on(self):
		self.ple(JE, self.nm("W"), None, None, 5)
		with patch.object(selector, "NULL_WALK_MAX_ROWS", 10**6):
			found, _ = self.run_path("walk")
		self.assertEqual(found, {(JE, self.nm("W")): "null_wri"})

	def test_main_walk_skips_null_and_empty(self):
		n = self.nm
		self.own(SI, n("I1"), 100)
		self.ple(JE, n("W1"), None, None, 5)
		self.ple(JE, n("W2"), JE, "", 5)
		self.ple(JE, n("W3"), JE, " ", 5)
		found, units = self.run_path("walk", nulls={"done": True})
		self.assertEqual(found, {(SI, n("I1")): "open"})
		self.assertEqual(sum(unit.rows for unit in units), 1)
		found, _ = self.run_path("walk")
		self.assertEqual({key[1] for key in found}, {n("I1"), n("W1"), n("W2"), n("W3")})

	def test_scan_upper_bounds_examined(self):
		"""Rows of another company between two of this one do not make a unit scan more than `scan` (+ the upper no)."""
		other = CalendarFixtures()
		n = self.nm
		for number in range(12):
			self.own(SI, n(f"I{number:02d}"), 100)
		for number in range(10):
			self.own(SI, n(f"I05x{number}"), 1, fx=other)
		seen, uppers = self.record(), []
		real = selector.scan_upper

		def recording(after, scan, company=""):
			uppers.append((after, real(after, scan, company)))
			return uppers[-1][1]

		patch.object(selector, "scan_upper", recording).start()
		found, units = self.run_path("walk", limit=1000, scan=4, nulls={"done": True})
		self.assertEqual(set(found), {(SI, n(f"I{number:02d}")) for number in range(12)})
		self.assertGreater(len(units), 2)
		reads = [rows for sql, _, rows in seen if "CAST(" in sql and "ORDER BY `against_voucher_no`" in sql]
		self.assertEqual(len(reads), len(units))
		self.assertEqual(len(uppers), len(units))
		for (after, upper), rows in zip(uppers, reads, strict=True):
			if upper is None:
				continue
			bounds = {"company": self.company, "no": after, "upper": upper}
			in_range = frappe.db.sql(  # the rows of this company in (no, upper], read once
				"SELECT COUNT(*) FROM `tabPayment Ledger Entry` WHERE company = %(company)s AND delinked = 0 "
				"AND against_voucher_no > %(no)s AND against_voucher_no <= %(upper)s",
				bounds,
			)[0][0]
			self.assertEqual(len(rows), in_range)  # without the bound a unit reads on to its limit
			entries = frappe.db.sql(
				"SELECT COUNT(*) FROM `tabPayment Ledger Entry` "
				"WHERE against_voucher_no > %(no)s AND against_voucher_no <= %(upper)s",
				bounds,
			)[0][0]
			same = frappe.db.sql(
				"SELECT COUNT(*) FROM `tabPayment Ledger Entry` WHERE against_voucher_no = %(upper)s", bounds
			)[0][0]
			self.assertLessEqual(entries, 4 + same)
		self.assertEqual(set(found), set(self.run_path("company")[0]))

	def test_examined_of_a_cut_page_is_the_rows_it_read(self):
		"""A page cut by `limit` passed fewer entries than `scan`: `examined` is not `scan + 1` then."""
		for number in range(12):
			self.own(SI, self.nm(f"I{number:02d}"), 100)
		cursor = {"path": "walk", "limit": 3, "scan": 8, "nulls": {"done": True}, "no": self.fx.prefix}
		first = selector.select_unit(self.company, cursor)
		self.assertLess(first.rows, 8)
		self.assertEqual(first.examined, first.rows)
		whole = selector.select_unit(self.company, {**cursor, "limit": 100, "scan": 4})
		self.assertEqual(whole.examined, 5)  # the page reached its `upper` no: scan + 1

	def test_scan_upper_function(self):
		n = self.nm
		for number in range(5):
			self.own(SI, n(f"I{number}"), 1)
		start = n("I")
		self.assertEqual(selector.scan_upper(start, 2), n("I2"))
		top = frappe.db.sql("SELECT MAX(against_voucher_no) FROM `tabPayment Ledger Entry`")[0][0]
		self.assertIsNone(selector.scan_upper(top, 0))

	def test_single_no_doubles_once_then_aggregates(self):
		n = self.nm
		self.own(SI, n("BIG"), 100)
		for number in range(5):
			self.ple(PE, n(f"P{number}"), SI, n("BIG"), -20)
		self.own(SI, n("OPEN"), 10)
		found, units = self.run_path("walk", limit=2, nulls={"done": True})
		self.assertEqual(found, {(SI, n("OPEN")): "open"})
		first = units[0]
		self.assertTrue(first.doubled)
		self.assertEqual(first.aggregated, 1)
		found, units = self.run_path("walk", limit=4, nulls={"done": True})  # 6 rows: one doubling is enough
		self.assertEqual(found, {(SI, n("OPEN")): "open"})
		self.assertTrue(units[0].doubled)
		self.assertEqual(units[0].aggregated, 0)

	def test_rows_are_tuples(self):
		self.build_shapes()
		seen = self.record()
		self.both_paths(limit=5)
		self.assertTrue(seen)
		for _, _, rows in seen:
			for row in rows:
				self.assertIsInstance(row, tuple)

	def test_aggregate_equals_rows(self):
		"""The SQL aggregate and the row read of a `no` give the same groups (open or closed)."""
		n = self.nm
		for number in range(4):
			self.ple(PE, n(f"P{number}"), SI, n("T"), -25)
		self.own(SI, n("T"), 99)
		self.own(SI, n("Z"), 1)
		for limit in (1, 2, 50):
			with self.subTest(limit=limit):
				found, _ = self.run_path("walk", limit=limit, nulls={"done": True})
				self.assertEqual(found, {(SI, n("T")): "open", (SI, n("Z")): "open"})


class CandidateTableCase(SelectorCase):
	"""The candidate table: store, read by primary key, the miss rows and the keyset page."""

	BUILD = 7

	def setUp(self):
		super().setUp()
		self.table = c.CANDIDATE_TABLE

	def rows(self):
		query = (
			f"SELECT voucher_type, voucher_no, reason FROM `{self.table}` "  # nosemgrep: frappe-sql-format-injection -- test table constant
			"WHERE company = %s AND build_version = %s ORDER BY voucher_type, voucher_no"
		)
		return frappe.db.sql(query, (self.company, self.BUILD))

	def keys(self, count_of, kind=JE):
		return [(kind, self.nm(f"K{number}")) for number in range(count_of)]

	def test_store_idempotent(self):
		found = {(SI, "A"): "open", (JE, "B"): "null_wri"}
		self.assertEqual(selector.store(self.company, self.BUILD, found), 2)
		self.assertEqual(selector.store(self.company, self.BUILD, found), 0)
		self.assertEqual(
			selector.store(self.company, self.BUILD, {(SI, "A"): "return", (SI, "C"): "open"}), 1
		)
		self.assertEqual(
			self.rows(),
			(
				("Journal Entry", "B", "null_wri"),
				("Sales Invoice", "A", "open"),
				("Sales Invoice", "C", "open"),
			),
		)
		self.assertEqual(selector.store(self.company, self.BUILD, {}), 0)

	def test_store_names_are_sha1_of_the_key(self):
		selector.store(self.company, self.BUILD, {(SI, "A"): "open"})
		names = frappe.db.sql(
			f"SELECT name FROM `{self.table}`"
		)  # nosemgrep: frappe-sql-format-injection -- constant
		self.assertIn((selector.candidate_name(self.company, self.BUILD, SI, "A"),), names)

	def test_is_candidate_reads_by_primary_key(self):
		keys = self.keys(3)
		selector.store(self.company, self.BUILD, {keys[0]: "open", keys[1]: "return"})
		self.assertEqual(selector.is_candidate(self.company, self.BUILD + 1, keys), set())
		self.assertEqual(selector.is_candidate("Other Company", self.BUILD, keys), set())
		self.assertEqual(selector.is_candidate(self.company, self.BUILD, []), set())
		self.assertEqual(selector.is_candidate(self.company, self.BUILD, keys), set(keys[:2]))
		plan = frappe.db.sql("EXPLAIN " + frappe.db.last_query, as_dict=True)  # the call above ran its query
		self.assertEqual({row["key"] for row in plan}, {"PRIMARY"})

	def test_is_candidate_ignores_miss_late_deferred(self):
		keys = self.keys(3)
		selector.record_missing(self.company, self.BUILD, keys)
		self.assertEqual(selector.is_candidate(self.company, self.BUILD, keys), set())

	def test_record_missing_caps_and_counts(self):
		"""(stored, overflow): a key stored already is neither a new row nor an overflow."""
		keys = self.keys(5)
		with patch.object(selector, "MISS_KEYS_MAX", 3):
			self.assertEqual(selector.record_missing(self.company, self.BUILD, keys[:2]), (2, 0))
			self.assertEqual(selector.record_missing(self.company, self.BUILD, keys[:2]), (0, 0))
			self.assertEqual(selector.record_missing(self.company, self.BUILD, keys[:4]), (1, 1))
			self.assertEqual(selector.record_missing(self.company, self.BUILD, keys[2:]), (0, 2))
			self.assertEqual(selector.record_missing(self.company, self.BUILD, []), (0, 0))
		self.assertEqual(
			selector.miss_counts(self.company, self.BUILD), {"miss": 3, "late": 0, "deferred": 0}
		)

	def test_record_missing_does_not_count_a_candidate_as_overflow(self):
		keys = self.keys(3)
		selector.store(self.company, self.BUILD, {keys[0]: "open"})
		with patch.object(selector, "MISS_KEYS_MAX", 1):
			self.assertEqual(selector.record_missing(self.company, self.BUILD, keys[:2]), (1, 0))

	def test_mark_replayed_moves_miss_to_late_only(self):
		keys = self.keys(4)
		selector.store(self.company, self.BUILD, {keys[0]: "open"})
		selector.record_missing(self.company, self.BUILD, keys[1:])
		moved = selector.mark_replayed(self.company, self.BUILD, [keys[0], keys[1], (JE, "unknown")])
		self.assertEqual(moved, 1)
		self.assertEqual(
			selector.miss_counts(self.company, self.BUILD), {"miss": 2, "late": 1, "deferred": 0}
		)
		self.assertEqual(dict(((kind, name), reason) for kind, name, reason in self.rows())[keys[0]], "open")
		self.assertEqual(selector.mark_replayed(self.company, self.BUILD, []), 0)
		self.assertEqual(selector.mark_replayed(self.company, self.BUILD + 1, keys), 0)

	def test_mark_deferred_moves_miss_of_party_only(self):
		keys = self.keys(3)
		mine, theirs = self.fx.supplier, self.nm("OtherSupplier")
		self.ple(JE, keys[0][1], JE, keys[0][1], 5)
		self.ple(JE, keys[1][1], JE, keys[1][1], 5, party=theirs)
		self.ple(JE, keys[2][1], JE, keys[2][1], 5)
		selector.record_missing(self.company, self.BUILD, keys)
		selector.mark_replayed(self.company, self.BUILD, [keys[2]])
		self.assertEqual(selector.mark_deferred(self.company, self.BUILD, []), 0)
		self.assertEqual(selector.mark_deferred(self.company, self.BUILD, {("Supplier", mine)}), 1)
		self.assertEqual(
			selector.miss_counts(self.company, self.BUILD), {"miss": 1, "late": 1, "deferred": 1}
		)
		self.assertEqual(
			selector.mark_deferred(self.company, self.BUILD, [["Supplier", theirs]]), 1
		)  # a JSON list
		self.assertEqual(
			selector.miss_counts(self.company, self.BUILD), {"miss": 0, "late": 1, "deferred": 2}
		)

	def test_held_count_sets_the_room(self):
		"""m11: the caller's running count replaces the per-chunk recount."""
		keys = self.keys(5, SI)
		with patch.object(selector, "MISS_KEYS_MAX", 3):
			self.assertEqual(selector.record_missing(self.company, self.BUILD, keys[:1], held=2), (1, 0))
			self.assertEqual(selector.record_missing(self.company, self.BUILD, keys[1:], held=3), (0, 4))

	def test_held_count_reads_no_row_count(self):
		seen = self.record()
		selector.record_missing(self.company, self.BUILD, self.keys(1), held=0)
		self.assertEqual([sql for sql, _, _ in seen if "COUNT(" in sql], [])

	def test_without_held_the_table_is_counted(self):
		keys = self.keys(3)
		with patch.object(selector, "MISS_KEYS_MAX", 2):
			self.assertEqual(selector.record_missing(self.company, self.BUILD, keys[:2]), (2, 0))
			self.assertEqual(selector.record_missing(self.company, self.BUILD, keys[2:]), (0, 1))

	def test_mark_deferred_stops_at_its_own_budget(self):
		keys = self.keys(1)
		self.ple(JE, keys[0][1], JE, keys[0][1], 5)
		selector.record_missing(self.company, self.BUILD, keys)
		party = {("Supplier", self.fx.supplier)}
		self.assertEqual(selector.mark_deferred(self.company, self.BUILD, party, max_s=0), 0)
		self.assertEqual(selector.mark_deferred(self.company, self.BUILD, party, max_s=30), 1)

	def test_candidate_page_keyset_excludes_miss_rows(self):
		found = {
			(SI, "S1"): "open",
			(SI, "S2"): "return",
			(JE, "J1"): "orphan_wri",
			(JE, "J2"): "null_wri",
			(PE, "P1"): "orphan_tgt",
			(PE, "P2"): "open",
			("Payroll Entry", "R1"): "open",
		}
		selector.store(self.company, self.BUILD, found)
		selector.record_missing(self.company, self.BUILD, [(JE, "J0"), (SI, "S0")])
		selector.store("Other Company", self.BUILD, {(SI, "S1"): "open"})
		self.assertEqual(selector.count(self.company, self.BUILD), 7)
		pages, after = [], ("", "")
		while True:
			page = selector.candidate_page(self.company, self.BUILD, after, 3)
			if not page:
				break
			pages.append(page)
			after = page[-1]
		self.assertEqual([len(page) for page in pages], [3, 3, 1])
		flat = [key for page in pages for key in page]
		self.assertEqual(flat, sorted(found))
		self.assertEqual(selector.candidate_page(self.company, self.BUILD, flat[-1], 3), [])

	def test_candidate_page_keeps_the_variants_of_its_last_key(self):
		"""Two keys equal for the database stay in one page: the next keyset step skips both (C3-COR-2)."""
		found = {(SI, "INV-1"): "open", (SI, "inv-1 "): "return", (SI, "INV-2"): "open"}
		selector.store(self.company, self.BUILD, found)
		first = selector.candidate_page(self.company, self.BUILD, ("", ""), 1)
		self.assertEqual(set(first), {(SI, "INV-1"), (SI, "inv-1 ")})
		second = selector.candidate_page(self.company, self.BUILD, first[-1], 5)
		self.assertEqual(second, [(SI, "INV-2")])

	def test_miss_counts_empty(self):
		self.assertEqual(
			selector.miss_counts(self.company, self.BUILD), {"miss": 0, "late": 0, "deferred": 0}
		)


class HoldReasonCase(SelectorCase):
	"""The hold: a miss holds the company until a clean `shadow` build, read from the Build Summary rows of the version."""

	def test_no_row_is_not_held(self):
		self.assertIsNone(selector.hold_reason(self.company))

	def test_a_reconcile_miss_holds(self):
		self.summary("clean", mode="on")
		self.summary("miss", mode=c.RECONCILE_MODE, reason="reconcile", vouchers=1)
		self.assertEqual(selector.hold_reason(self.company), "reconcile_miss")

	def test_a_canary_miss_holds(self):
		self.summary("miss", mode="on", outlier_diff=1)
		self.assertEqual(selector.hold_reason(self.company), "canary_miss")

	def test_a_shadow_miss_stays_held(self):
		self.summary("miss", mode=c.RECONCILE_MODE)
		self.summary("miss", mode="shadow", misses=2)
		self.assertEqual(selector.hold_reason(self.company), "shadow_miss")

	def test_a_miss_then_a_clean_shadow_build_is_not_held(self):
		self.summary("miss", mode=c.RECONCILE_MODE)
		self.summary("clean", mode="shadow")
		self.assertIsNone(selector.hold_reason(self.company))

	def test_a_clean_re_proof_row_is_not_held(self):
		self.summary("clean", mode="on")
		self.summary("clean", mode=c.RECONCILE_MODE)
		self.assertIsNone(selector.hold_reason(self.company))

	def test_a_clean_shadow_build_ends_the_hold_and_later_rows_do_not_bring_it_back(self):
		self.summary("miss", mode="on", outlier_diff=1)
		self.summary("clean", mode="shadow")
		self.summary("failed", mode="on")
		self.assertIsNone(selector.hold_reason(self.company))

	def test_only_a_clean_shadow_build_ends_the_hold(self):
		"""A later row of any other kind keeps the hold: the check build must be clean (the owner rule)."""
		for verdict in ("no_evidence", "failed", "incomplete", "unsupported", "no_select"):
			with self.subTest(verdict=verdict):
				company = CalendarFixtures().company
				self.summary("miss", mode=c.RECONCILE_MODE, company=company)
				self.summary(verdict, mode="shadow", company=company)
				self.assertEqual(selector.hold_reason(company), "reconcile_miss")

	def test_an_off_build_keeps_the_hold(self):
		self.summary("miss", mode="on", outlier_diff=1)
		self.summary("incomplete", mode="off")
		self.assertEqual(selector.hold_reason(self.company), "canary_miss")

	def test_a_full_pass_build_that_asked_for_on_keeps_the_hold(self):
		self.summary("miss", mode="on", outlier_diff=1)
		self.summary("clean", mode="on", open_fallback="error")
		self.assertEqual(selector.hold_reason(self.company), "canary_miss")

	def test_a_clean_re_proof_row_does_not_end_the_hold(self):
		self.summary("miss", mode="on", outlier_diff=1)
		self.summary("clean", mode=c.RECONCILE_MODE)
		self.assertEqual(selector.hold_reason(self.company), "canary_miss")

	def test_a_new_miss_after_a_clean_check_holds_again(self):
		self.summary("miss", mode=c.RECONCILE_MODE)
		self.summary("clean", mode="shadow")
		self.summary("miss", mode=c.RECONCILE_MODE)
		self.assertEqual(selector.hold_reason(self.company), "reconcile_miss")

	def test_a_selector_version_bump_clears_the_hold(self):
		self.summary("miss", mode="on", outlier_diff=1)
		self.assertEqual(selector.hold_reason(self.company), "canary_miss")
		with patch.object(selector, "SELECTOR_VERSION", c.SELECTOR_VERSION + 1):
			self.assertIsNone(selector.hold_reason(self.company))

	def test_a_miss_of_an_older_version_does_not_hold(self):
		self.summary("miss", mode="on", version=c.SELECTOR_VERSION - 1)
		self.assertIsNone(selector.hold_reason(self.company))

	def test_the_hold_is_per_company(self):
		other = CalendarFixtures().company
		self.summary("miss", mode=c.RECONCILE_MODE, company=other)
		self.assertIsNone(selector.hold_reason(self.company))
		self.assertEqual(selector.hold_reason(other), "reconcile_miss")

	def test_a_site_without_the_summary_table_is_not_held(self):
		with patch.object(frappe.db, "table_exists", return_value=False):
			self.assertIsNone(selector.hold_reason(self.company))

	def test_a_database_error_raises(self):
		"""The caller (the build start) isolates the read and decides: the function does not swallow the error."""
		with (
			patch.object(frappe.db, "table_exists", return_value=True),
			patch.object(frappe.db, "sql", side_effect=ValueError("x")),
			self.assertRaises(ValueError),
		):
			selector.hold_reason(self.company)

	def test_the_read_is_one_indexed_query(self):
		self.summary("miss", mode="on")
		real, seen = frappe.db.sql, []

		def spy(query, *args, **kwargs):
			seen.append(str(query))
			return real(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", spy):
			selector.hold_reason(self.company)
		reads = [t for t in seen if f"`tab{c.DOCTYPE_BUILD_SUMMARY}`" in t and "SELECT" in t.upper()]
		self.assertEqual(len(reads), 1)
		self.assertIn("LIMIT 1", reads[0].upper())


class SelectorCountsCase(SelectorCase):
	"""`selector_counts` (the health report): company counts of the newest rows, no names."""

	def counts(self, companies=None):
		return selector.selector_counts([self.company] if companies is None else companies)

	def test_counts_on_fell_back_and_held(self):
		fell, held, released, on = (CalendarFixtures().company for _ in range(4))
		self.summary("clean", mode="on", company=on, open_units=3)
		self.summary("no_evidence", mode="on", company=fell, open_fallback="error")
		self.summary("miss", mode=c.RECONCILE_MODE, company=held)
		self.summary("miss", mode="on", company=released, outlier_diff=1)
		self.summary("clean", mode="shadow", company=released, held_by="canary_miss")  # the hold ended
		self.summary("miss", mode="on", outlier_diff=1)  # self.company: held by a canary miss
		report = selector.selector_counts([self.company, on, fell, held, released])
		# `on`: the two companies whose newest build ran the open pass (the canary-miss one is held for its NEXT build)
		self.assertEqual(report, {"on": 2, "fell_back": 1, "failed": 0, "held": 2})

	def test_a_company_stays_held_until_a_clean_shadow_build(self):
		"""The held count follows `hold_reason`: a later no_evidence or failed row does not release the company."""
		kept, freed = CalendarFixtures().company, CalendarFixtures().company
		self.summary("miss", mode=c.RECONCILE_MODE, company=kept)
		self.summary("no_evidence", mode="shadow", company=kept)
		self.summary("miss", mode=c.RECONCILE_MODE, company=freed)
		self.summary("clean", mode="shadow", company=freed)
		self.assertEqual(selector.selector_counts([kept, freed])["held"], 1)

	def test_failed_count_is_the_newest_build_verdict(self):
		failed, recovered = CalendarFixtures().company, CalendarFixtures().company
		self.summary("failed", mode="on", company=failed, open_units=1)
		self.summary("failed", mode="on", company=recovered)
		self.summary("clean", mode="on", company=recovered, open_units=1)
		self.assertEqual(selector.selector_counts([failed, recovered])["failed"], 1)

	def test_a_re_proof_row_is_not_a_build_for_the_on_count(self):
		self.summary("clean", mode="on", open_units=3)
		self.summary("clean", mode=c.RECONCILE_MODE)
		self.assertEqual(self.counts(), {"on": 1, "fell_back": 0, "failed": 0, "held": 0})

	def test_a_held_build_is_not_counted_as_on(self):
		self.summary("miss", mode=c.RECONCILE_MODE)
		self.summary("miss", mode="shadow", held_by="reconcile")
		self.assertEqual(self.counts(), {"on": 0, "fell_back": 0, "failed": 0, "held": 1})

	def test_other_versions_and_unlisted_companies_do_not_count(self):
		self.summary("clean", mode="on", version=c.SELECTOR_VERSION - 1)
		self.summary("clean", mode="on", company=CalendarFixtures().company)
		self.assertEqual(self.counts(), {"on": 0, "fell_back": 0, "failed": 0, "held": 0})
		self.assertEqual(selector.selector_counts([]), {"on": 0, "fell_back": 0, "failed": 0, "held": 0})

	def test_default_asks_the_active_companies(self):
		self.summary("clean", mode="on")
		with patch.object(selector, "_active_companies", return_value=[self.company]):
			self.assertEqual(selector.selector_counts()["on"], 1)

	def test_without_the_summary_table_the_counts_are_zero(self):
		with patch.object(frappe.db, "table_exists", return_value=False):
			self.assertEqual(self.counts(), {"on": 0, "fell_back": 0, "failed": 0, "held": 0})


class OpenPassRanCase(TestCase):
	"""`build_summary.open_pass_ran`: one definition for a checkpoint `select` block and for Build Summary counters."""

	def test_a_select_block_and_the_counters_of_the_same_build_agree(self):
		ran = {"mode": "on", "effective": "on", "open_units": 2}
		counters = {"mode_effective": "on", "open_units": 2, "open_fallback": "", "select_error": ""}
		self.assertTrue(build_summary.open_pass_ran(ran))
		self.assertTrue(build_summary.open_pass_ran(counters))
		cases = {
			"no open unit": ({"open_units": 0}, {"open_units": 0}),
			"fallback": ({"open_fallback": "error"}, {"open_fallback": "error"}),
			"select error": ({"error": "Budget"}, {"select_error": "Budget"}),
			"key lowered the mode": ({"effective": "off"}, {"mode_effective": "off"}),
			"a shadow build": ({"mode": "shadow", "effective": "shadow"}, {"mode_effective": "shadow"}),
			"a re-proof row": ({"mode": "on", "effective": "reconcile"}, {"mode_effective": "reconcile"}),
		}
		for name, (block, numbers) in cases.items():
			with self.subTest(name):
				self.assertFalse(build_summary.open_pass_ran({**ran, **block}))
				self.assertFalse(build_summary.open_pass_ran({**counters, **numbers}))

	def test_nothing_is_no_open_pass(self):
		for empty in (None, {}):
			self.assertFalse(build_summary.open_pass_ran(empty))

	def test_a_frozen_mode_without_an_effective_one_counts(self):
		self.assertTrue(build_summary.open_pass_ran({"mode": "on", "open_units": 1}))


class ReproofTargetCase(SelectorCase):
	"""Which full reconcile re-proves the newest build: the first that started after its flip."""

	def flip_time(self):
		"""The flip time of the newest row `summary` wrote (it stamps `base` plus a counter of minutes)."""
		return self.base + timedelta(minutes=self.clock_value())

	def clock_value(self):
		return next(self.clock) - 1

	def test_a_run_after_the_flip_is_the_reproof_and_owes_nothing(self):
		self.summary("clean", mode="on", mode_effective="on", open_units=2)
		started = self.flip_time() + timedelta(minutes=1)
		self.assertEqual(build_summary.reproof_target(self.company, started).verdict, "clean")
		self.assertFalse(build_summary.reproof_owed(self.company, started))

	def test_a_run_before_the_flip_is_no_reproof_and_owes_one(self):
		self.summary("clean", mode="on", mode_effective="on", open_units=2)
		started = self.flip_time() - timedelta(minutes=1)
		self.assertIsNone(build_summary.reproof_target(self.company, started))
		self.assertTrue(build_summary.reproof_owed(self.company, started))

	def test_a_build_that_is_no_open_pass_is_no_target_and_owes_nothing(self):
		for name, mode, counters in (
			("shadow", "shadow", {"mode_effective": "shadow"}),
			("no open unit", "on", {"mode_effective": "on", "open_units": 0}),
			("fell back", "on", {"mode_effective": "on", "open_units": 1, "open_fallback": "error"}),
		):
			with self.subTest(name):
				company = CalendarFixtures().company
				self.summary("clean", mode=mode, company=company, **counters)
				for started in (self.base - timedelta(days=1), self.base + timedelta(days=1)):
					self.assertIsNone(build_summary.reproof_target(company, started))
					self.assertFalse(build_summary.reproof_owed(company, started))

	def test_the_late_watermark_is_read_from_the_target_row(self):
		self.summary("clean", mode="on", mode_effective="on", open_units=2, ple_start="2026-12-01T10:00:00")
		flipped = self.flip_time()
		after = build_summary.late_after(self.company, flipped + timedelta(minutes=1))
		self.assertEqual(after, get_datetime("2026-12-01T10:00:00"))
		self.assertIsNone(build_summary.late_after(self.company, flipped - timedelta(minutes=1)))


class SelectorCompaniesCase(SelectorCase):
	"""`selector_companies`: the operator's map from the digest of an alert to a company (bench only)."""

	# A digest needs the site's key, and a fresh site has none until some other code makes one.
	@patch.dict(frappe.conf, {"encryption_key": "selector-test-key"})
	def test_lists_held_fell_back_and_failed_companies_with_their_digest(self):
		held, fell, failed, plain = (CalendarFixtures().company for _ in range(4))
		self.summary("miss", mode=c.RECONCILE_MODE, company=held)
		self.summary("no_evidence", mode="on", company=fell, open_fallback="error")
		self.summary("failed", mode="shadow", company=failed)
		self.summary("clean", mode="on", company=plain, open_units=2)
		found = {
			entry["company"]: entry for entry in selector.selector_companies([held, fell, failed, plain])
		}
		self.assertEqual(set(found), {held, fell, failed})
		self.assertEqual(found[held]["held_by"], "reconcile_miss")
		self.assertEqual(found[fell]["open_fallback"], "error")
		self.assertEqual(found[failed]["verdict"], "failed")
		for company, entry in found.items():
			self.assertEqual(entry["digest"], read_log.company_digest(company))
		self.assertEqual(selector.selector_companies([plain]), [])

	def test_an_entry_has_the_newest_build_mode_and_the_hold_word(self):
		self.summary("miss", mode="on", outlier_diff=1, open_units=1)
		(entry,) = selector.selector_companies([self.company])
		self.assertEqual(
			(entry["mode"], entry["verdict"], entry["held_by"], entry["open_fallback"]),
			("on", "miss", "canary_miss", ""),
		)

	def test_is_not_whitelisted(self):
		self.assertFalse(getattr(selector.selector_companies, "whitelisted", False))

	def test_without_the_summary_table_the_list_is_empty(self):
		with patch.object(frappe.db, "table_exists", return_value=False):
			self.assertEqual(selector.selector_companies([self.company]), [])


class HeldByCounterCase(SelectorCase):
	"""`held_by` (`select.held_by`): why a build that asked for `on` ran `shadow`."""

	def counters(self, checkpoint):
		row = frappe._dict(
			company=self.company, building_version=700 + next(self.serial), building_started=None
		)
		build_summary.record(row, checkpoint)
		text = frappe.db.get_value(
			c.DOCTYPE_BUILD_SUMMARY,
			build_summary.summary_name(self.company, row.building_version),
			"counters",
		)
		return json.loads(text)

	def test_held_by_counter(self):
		for reason in ("reconcile_miss", "canary_miss", "shadow_miss"):
			with self.subTest(reason=reason):
				select = {"mode": "shadow", "effective": "shadow", "done": True, "held_by": reason}
				found = self.counters({"select": select})
				self.assertEqual(found["held_by"], reason)

	def test_the_row_keeps_the_ledger_watermark_of_the_start_of_the_build(self):
		"""The re-proof reads it: a repaired voucher with a ledger change after it is no selector miss."""
		started = now_datetime() - timedelta(hours=3)
		row = frappe._dict(
			company=self.company,
			building_version=800 + next(self.serial),
			building_started=None,
			rebuild_start={"ple": started.isoformat(), "invoice": started.isoformat()},
		)
		build_summary.record(row, {"select": {"mode": "on", "effective": "on", "done": True}})
		text = frappe.db.get_value(
			c.DOCTYPE_BUILD_SUMMARY,
			build_summary.summary_name(self.company, row.building_version),
			"counters",
		)
		self.assertEqual(json.loads(text)[build_summary.PLE_START], started.isoformat())
		row.building_version += 1
		row.rebuild_start = None
		build_summary.record(row, {"select": {"mode": "on", "effective": "on", "done": True}})
		text = frappe.db.get_value(
			c.DOCTYPE_BUILD_SUMMARY,
			build_summary.summary_name(self.company, row.building_version),
			"counters",
		)
		self.assertEqual(json.loads(text)[build_summary.PLE_START], "")

	def test_held_by_is_empty_for_a_build_that_was_not_held(self):
		select = {"mode": "on", "effective": "on", "done": True}
		self.assertEqual(self.counters({"select": select})["held_by"], "")


class AlertKindCase(SelectorCase):
	"""A1: the alert of a `miss` build has the kind of its mode, so the two cannot hide each other (one per kind a day)."""

	def flip(self, mode: str):
		row = frappe._dict(
			company=self.company, building_version=900 + next(self.serial), building_started=None
		)
		checkpoint = {"select": {"mode": mode, "effective": mode, "done": True, "outlier_diff": 1}}
		with patch.object(metrics, "queue_alert") as alert:
			verdict = build_summary.record(row, checkpoint)
		self.assertEqual(verdict, "miss")
		return [call.args for call in alert.call_args_list]

	def test_canary_miss_of_an_on_build_has_its_own_kind(self):
		(sent,) = self.flip("on")
		self.assertEqual(sent[0], "open_selector_canary_miss")
		self.assertTrue(sent[2].startswith("canary_miss "), sent[2])
		self.assertRegex(sent[2], metrics._MESSAGE)

	def test_shadow_miss_keeps_the_miss_kind(self):
		(sent,) = self.flip("shadow")
		self.assertEqual(sent[0], "open_selector_miss")
		self.assertTrue(sent[2].startswith("shadow_miss "), sent[2])

	def test_the_row_carries_the_selector_version_the_build_froze(self):
		"""A4: a build that began under older rules must not count as evidence of the rules that replaced them."""
		row = frappe._dict(company=self.company, building_version=990, building_started=None)
		select = {"mode": "shadow", "effective": "shadow", "done": True, "version": c.SELECTOR_VERSION - 1}
		build_summary.record(row, {"select": select})
		stamped = frappe.db.get_value(
			c.DOCTYPE_BUILD_SUMMARY, build_summary.summary_name(self.company, 990), "selector_version"
		)
		self.assertEqual(stamped, c.SELECTOR_VERSION - 1)
		self.assertIsNone(
			selector.newest_row(self.company)
		)  # the old row is no evidence of the current rules
		row.building_version = 991
		build_summary.record(row, {"select": {**select, "version": c.SELECTOR_VERSION}})
		self.assertEqual(
			frappe.db.get_value(
				c.DOCTYPE_BUILD_SUMMARY, build_summary.summary_name(self.company, 991), "selector_version"
			),
			c.SELECTOR_VERSION,
		)

	def test_both_kinds_are_registered(self):
		for kind in ("open_selector_canary_miss", "open_selector_reconcile_miss"):
			self.assertIn(kind, metrics.ALERT_KINDS)


class FallbackCase(SelectorCase):
	"""C3-SWP-d: a company path that died (or timed out) makes the next build take the walk (review cycle 1, M5)."""

	def seed_company_rows(self):
		self.own(SI, self.nm("F1"), 100)

	def test_force_walk_overrides_the_count(self):
		self.seed_company_rows()
		self.assertEqual(selector.choose_path(self.company), ("company", 1))
		self.assertEqual(selector.choose_path(self.company, force_walk=True), ("walk", 1))
		self.assertEqual(selector.choose_path(self.company, force_walk=False), ("company", 1))

	def test_cursor_force_walk_decides_without_the_summary(self):
		self.seed_company_rows()
		self.summary("no_evidence", select_error="DeadResume", path="company")
		unit = selector.select_unit(self.company, {"force_walk": True})
		self.assertEqual((unit.cursor["path"], unit.cursor.get("fallback")), ("walk", None))
		unit = selector.select_unit(self.company, {"force_walk": False})
		self.assertEqual((unit.cursor["path"], unit.cursor.get("fallback")), ("company", None))

	def test_dead_company_unit_makes_the_next_build_walk(self):
		self.seed_company_rows()
		self.assertFalse(selector.walk_after_dead_company(self.company))
		self.assertEqual(selector.select_unit(self.company, {}).cursor["path"], "company")
		self.summary("no_evidence", select_error="DeadResume", path="company")
		self.assertTrue(selector.walk_after_dead_company(self.company))
		unit = selector.select_unit(self.company, {})
		self.assertEqual(unit.cursor["path"], "walk")
		self.assertEqual(unit.cursor["fallback"], "walk_after_dead_company")
		self.assertEqual(unit.cursor["company_rows"], 1)  # the count is still taken

	def test_a_timeout_on_the_company_path_falls_back_too(self):
		self.summary("failed", select_error="CompanyReadTimeout", path="company")
		self.assertTrue(selector.walk_after_dead_company(self.company))

	def test_the_walk_stays_for_three_builds_after_a_dead_company_unit(self):
		"""m-3: the walk build writes no error, so one row back would send build 3 to the company path again."""
		self.summary("failed", select_error="CompanyReadTimeout", path="company")
		self.summary("clean", path="walk")  # build 2 walked
		self.assertTrue(selector.walk_after_dead_company(self.company))  # build 3 walks too
		self.summary("clean", path="walk")
		self.assertTrue(selector.walk_after_dead_company(self.company))  # build 4 walks (3 rows back)
		self.summary("clean", path="walk")
		self.assertFalse(selector.walk_after_dead_company(self.company))  # the window has passed

	def test_re_proof_rows_do_not_use_up_the_walk_window(self):
		"""A re-proof row of a reconcile is no build: two of them must not push the dead company unit out of the window."""
		self.summary("failed", select_error="CompanyReadTimeout", path="company")
		self.summary("clean", mode=c.RECONCILE_MODE, reason="reconcile")
		self.summary("clean", mode=c.RECONCILE_MODE, reason="reconcile")
		self.summary("clean", mode=c.RECONCILE_MODE, reason="reconcile")
		self.assertTrue(selector.walk_after_dead_company(self.company))

	def test_only_rows_of_this_company_count(self):
		self.summary("no_evidence", select_error="DeadResume", path="company")
		other = CalendarFixtures().company
		self.summary("no_evidence", select_error="DeadResume", path="company", company=other)
		self.assertTrue(selector.walk_after_dead_company(self.company))
		self.assertTrue(selector.walk_after_dead_company(other))
		third = CalendarFixtures().company
		self.assertFalse(selector.walk_after_dead_company(third))

	def test_a_dead_walk_or_another_error_does_not_force_the_walk(self):
		self.summary("no_evidence", select_error="DeadResume", path="walk")
		self.assertFalse(selector.walk_after_dead_company(self.company))
		self.summary("failed", select_error="OperationalError", path="company")
		self.assertFalse(selector.walk_after_dead_company(self.company))

	def test_a_row_of_another_selector_version_is_ignored(self):
		self.summary("no_evidence", select_error="DeadResume", path="company", version=c.SELECTOR_VERSION - 1)
		self.assertFalse(selector.walk_after_dead_company(self.company))

	def test_without_the_summary_table(self):
		with patch.object(frappe.db, "table_exists", return_value=False):
			self.assertFalse(selector.walk_after_dead_company(self.company))


def _timed_text(sql):
	"""A statement text under the statement time of the company path."""
	return selector._statement_timed(sql, {}, selector.SELECT_COMPANY_STATEMENT_S)


class CompanyReadBoundsCase(SelectorCase):
	"""M6: the company path reads at most `SELECT_COMPANY_READ_MAX` rows, each read under `max_statement_time`."""

	def test_the_cap_stays_at_100k_until_the_rig_measures_it(self):
		self.assertEqual(c.SELECT_COMPANY_READ_MAX, 100_000)

	def test_every_big_read_runs_under_a_statement_time(self):
		self.build_shapes()
		seen = self.record()
		with patch.object(selector, "SELECT_COMPANY_STATEMENT_S", 7):
			selector.select_unit(self.company, {"path": "company"})
		timed = [sql for sql, _, _ in seen if sql.startswith("SET STATEMENT max_statement_time=7 FOR SELECT")]
		self.assertEqual(len(timed), 3)  # the open groups, the targets, the null writers

	def test_a_read_over_its_statement_time_is_a_select_error(self):
		"""A real MariaDB stop (errno 1969) becomes `CompanyReadTimeout`; other errors pass unchanged."""
		with patch.object(selector, "SELECT_COMPANY_STATEMENT_S", 0.05):
			with self.assertRaises(selector.CompanyReadTimeout):
				_timed_text("SELECT SLEEP(3)")
		with patch.object(selector, "SELECT_COMPANY_STATEMENT_S", 60):
			self.assertEqual(_timed_text("SELECT 1"), ((1,),))
			with self.assertRaises(Exception) as caught:
				_timed_text("SELECT * FROM `tabNoSuchTable`")
		self.assertNotIsInstance(caught.exception, selector.CompanyReadTimeout)

	def test_the_timeout_leaves_the_transaction_usable(self):
		self.own(SI, self.nm("T1"), 100)
		with patch.object(selector, "SELECT_COMPANY_STATEMENT_S", 0.05):
			with self.assertRaises(selector.CompanyReadTimeout):
				_timed_text("SELECT SLEEP(3)")
		self.assertEqual(
			set(selector.select_unit(self.company, {"path": "company"}).candidates), {(SI, self.nm("T1"))}
		)


class NullWalkCase(SelectorCase):
	"""m12: the null walk reads the DISTINCT writers once, not once per page."""

	def test_the_null_writers_come_in_one_read(self):
		for number in range(5):
			self.ple(JE, self.nm(f"W{number}"), None, None, 1)
			self.ple(JE, self.nm(f"W{number}"), "", "", 1)  # a second row of the same writer: one entry
		seen = self.record()
		found, units = self.run_path("walk", limit=2)
		self.assertEqual(
			{key for key, reason in found.items() if reason == "null_wri"},
			{(JE, self.nm(f"W{n}")) for n in range(5)},
		)
		reads = [sql for sql, _, _ in seen if sql.startswith("SELECT DISTINCT `voucher_type`")]
		self.assertEqual(len(reads), 1)
		self.assertEqual(units[0].rows, 5)
		self.assertTrue(units[0].cursor["nulls"]["done"])


class IsolatedShapesCase(SelectorCase):
	"""m15: companies that hold one shape only, and a collation that the database folds and the builder does not."""

	def both_equal_oracle(self, expect_empty=False):
		found = self.both_paths(limit=3)
		self.assertEqual(set(found), oracle(self.company))
		if expect_empty:
			self.assertEqual(found, {})
		return found

	def test_empty_company_both_paths(self):
		self.both_equal_oracle(expect_empty=True)
		for path in ("company", "walk"):
			with self.subTest(path=path):
				found, units = self.run_path(path)
				self.assertEqual(found, {})
				self.assertTrue(units[-1].cursor["done"])
				self.assertEqual(sum(unit.open_groups for unit in units), 0)

	def test_empty_company_chooses_the_company_path(self):
		unit = selector.select_unit(self.company, {})
		self.assertEqual(
			(unit.cursor["path"], unit.cursor["company_rows"], unit.candidates), ("company", 0, {})
		)

	def test_only_orders(self):
		"""An advance against an order: the order is never built, the payment that wrote it is `orphan_wri`."""
		n = self.nm
		self.ple(PE, n("P1"), "Sales Order", n("SO1"), -30, side="Receivable")
		self.ple(PE, n("P2"), "Purchase Order", n("PO1"), 30)
		found = self.both_equal_oracle()
		self.assertEqual(found, {(PE, n("P1")): "orphan_wri", (PE, n("P2")): "orphan_wri"})

	def test_only_journal_entries(self):
		n = self.nm
		self.own(JE, n("J1"), 100)
		self.own(JE, n("J2"), 100)
		self.ple(JE, n("J3"), JE, n("J2"), -100)
		self.ple(JE, n("J4"), None, None, 5)
		found = self.both_equal_oracle()
		self.assertEqual(found[(JE, n("J1"))], "open")
		self.assertNotIn((JE, n("J2")), found)  # closed by J3 whose own row is a separate closed group
		self.assertEqual(found[(JE, n("J4"))], "null_wri")

	def test_only_returns(self):
		"""A credit note and its original, both written by their own rows: the pair is found from either side."""
		n = self.nm
		original = self.invoice(n("O1"))
		credit = self.invoice(n("C1"), is_return=1, return_against=original)
		self.own(SI, original, 100)
		self.own(SI, credit, -30)
		found = self.both_equal_oracle()
		self.assertEqual(set(found), {(SI, original), (SI, credit)})
		self.assertEqual(found[(SI, credit)], "open")

	def test_return_partner_of_a_closed_original_is_a_return_candidate(self):
		n = self.nm
		original = self.invoice(n("O2"))
		credit = self.invoice(n("C2"), is_return=1, return_against=original)
		self.own(SI, original, 100)
		self.ple(PE, n("P3"), SI, original, -100)
		self.ple(SI, credit, None, None, -5)  # a null writer: a candidate that brings its original
		found = self.both_equal_oracle()
		self.assertEqual(found[(SI, original)], "return")

	def test_non_ascii_names_the_collation_folds(self):
		"""`Fé-1` and `Fe-1` are one `no` for the database (utf8mb4_unicode_ci) and two targets for the builder."""
		n = self.nm
		self.own(SI, n("Fé-1"), 100)
		self.own(SI, n("Fe-1"), -100)
		self.own(SI, n("Ge-2"), 100)
		self.ple(PE, n("PG"), SI, n("Ge-2"), -100)
		for limit in (1, 2, 5):
			with self.subTest(limit=limit):
				found = self.both_paths(limit=limit)
				self.assertEqual(set(found), oracle(self.company))
				self.assertEqual(set(found), {(SI, n("Fé-1")), (SI, n("Fe-1"))})
