"""Shared fixtures of the bucket build tests (Payment Calendar S4 B5): one company, the §5 named cases, and the harness.

A `BucketCase` builds ledger cases in the open test transaction (nothing commits) and gives the one-pass reference
and the bucketed build of the same data, so a test compares their identity checksums. The view is a plain
context (the fixtures are uncommitted, and `consistent_read` would roll them back): `hits` is None and the two
snapshot contract checks are patched for the reference.
"""

import contextlib
import functools
import hashlib
import random
from collections import Counter
from datetime import date, datetime
from unittest.mock import patch

import frappe
from frappe.utils import add_days, getdate

from jarvis.payment_calendar import cache_refresh, cache_store, refresh_reader, snapshot, sources
from jarvis.payment_calendar.errors import ReaderFallback
from jarvis.tests.payment_calendar_fixtures import CalendarFixtures, sync_outstanding

CREATION = datetime(2026, 1, 1)
# The seeded random partitions of the equality sweeps (the plan asks for 20).
SEEDS = tuple(range(20))
BUILD = "bucket-test"


@functools.cache
def _probe_class():
	"""The reader's engine that hands over after `_discover` (no estimate guard, no generic-line cap)."""

	class Probe(cache_refresh._READER_CLASS()):
		memo = None

		def _check_line_caps(self, control):
			"""The generic cap is the bucket driver's to lift; the whole-side total stays a refusal."""
			generic = cache_refresh.generic_lines(self.account_type, control.pairs)
			total = sum(control.pairs.values())
			self.reader_stats["counts"].update(ledger_lines=total, generic_lines=generic)
			if total > refresh_reader.builtin_reader.TOTAL_LINE_CAP:
				raise ReaderFallback("too_many_lines")

		def _discover(self, control):
			discovery = super()._discover(control)
			raise refresh_reader.HandOver(
				refresh_reader.Handover.from_engine(self, control, discovery, self.memo)
			)

	return Probe


def capture_handover(company: str, side: str, anchor: date) -> refresh_reader.Handover:
	"""Run the single-pass prefix (inputs, books, the engine up to `_discover`) and take the hand-over.

	Use this fixture to inspect the hand-over in isolation. Production enters through `cache_refresh._read_side`.
	"""
	memo = refresh_reader.ViewMemo()
	with memo.installed():
		start, end, anchor_ = sources._require_inputs(
			company, side, anchor.isoformat(), cache_store.OPEN_SET_WINDOW, cache_store.OPEN_SET_WINDOW
		)[1:4]
		refresh_reader.builtin_reader.validate_obligation_books(company, side, anchor_)

		def factory(filters, window_start, window_end):
			engine = _probe_class()(filters, window_start, window_end)
			engine.memo = memo
			return engine

		try:
			sources._run_engine(factory, sources._engine_filters(company, anchor_), side, start, end)
		except refresh_reader.HandOver as handed:
			return handed.handover
	raise ReaderFallback("reader_error", ("no_handover",))


class BucketCase:
	"""One test company on one side, helpers for the named cases, the reference and the bucketed build."""

	def __init__(self, side: str = "Receivable"):
		self.side = side
		self.fx = CalendarFixtures()
		self.fx.fiscal_year()
		frappe.cache().hdel("fiscal_years", self.fx.company)
		self.today = getdate(self.fx.today)
		self.party_type = "Customer" if side == "Receivable" else "Supplier"
		self.account = self.fx.receivable if side == "Receivable" else self.fx.payable
		self.invoice_type = "Sales Invoice" if side == "Receivable" else "Purchase Invoice"
		self.clock = cache_refresh.ViewClock(10_000, None, "t", False)
		self.patches = [
			patch.object(snapshot, name) for name in ("require_defaults_cache_hit", "check_source_contract")
		]
		for patcher in self.patches:
			patcher.start()

	def close(self):
		for patcher in self.patches:
			patcher.stop()
		# Company and fiscal-year inserts fill caches that the savepoint rollback does not undo.
		frappe.clear_cache()

	# ----------------------------------------------------------------------------------- building

	def party(self, tag: str) -> str:
		doctype = self.party_type
		self.parties = getattr(self, "parties", {})
		fields = {
			f"{doctype.lower()}_name": self.fx.prefix + tag,
			f"{doctype.lower()}_type": "Company",
			"disabled": 0,
		}
		name = self.fx.insert(doctype, doctype + tag, **fields)
		self.parties[tag] = name
		return name

	def invoice(self, amounts=(100,), *, party, **kwargs):
		return self.fx.invoice(amounts, supplier=party, side=self.side, **kwargs)

	def line(
		self,
		suffix,
		voucher_type,
		voucher_no,
		against_no,
		amount,
		party,
		*,
		against_type=None,
		offset=0,
		party_type=None,
		account=None,
	):
		"""One raw ledger line: `against_type` defaults to the side's invoice type."""
		return self.fx.insert(
			"Payment Ledger Entry",
			suffix,
			company=self.fx.company,
			posting_date=add_days(self.fx.today, offset),
			account_type=self.side,
			account=account or self.account,
			account_currency="INR",
			party_type=party_type or self.party_type,
			party=party,
			voucher_type=voucher_type,
			voucher_no=voucher_no,
			against_voucher_type=against_type or self.invoice_type,
			against_voucher_no=against_no,
			amount=amount,
			amount_in_account_currency=amount,
			delinked=0,
		)

	def generic(self, suffix, party, amount=-70, voucher_type="Payment Entry", header=None):
		"""A line against its own voucher (an unallocated payment or a journal line): a generic read."""
		return self.fx.voucher_lines(
			voucher_type,
			self.fx.prefix + suffix,
			[
				dict(
					suffix=suffix + "L",
					amount=amount,
					account_type=self.side,
					account=self.account,
					party_type=self.party_type,
					party=party,
				)
			],
			header=header,
		)

	def sync(self):
		sync_outstanding(self.fx.company)

	def basic(self):
		"""Plain parties: partly paid, a credit note, settled and open, an own invoice, a payment of another party."""
		a, b, c, d = (self.party(tag) for tag in "ABCD")
		self.invoice((40, 60), paid=30, party=a)
		self.invoice((100,), credit=20, party=a)
		self.invoice((100,), paid=100, party=b)
		self.invoice((50,), party=b)
		cross = self.invoice((200,), party=c)
		self.line("CrossPay", "Payment Entry", self.fx.prefix + "XPE", cross, -50, d)
		self.invoice((75,), party=d)
		return a, b, c, d

	def generics(self):
		"""Unallocated payments, two exact strings of one class (case), an empty-string party."""
		e, f = self.party("E"), self.party("F")
		self.generic("GenE", e)
		self.generic("GenF1", f, -5)
		self.generic("GenF2", f.upper(), -5)
		self.generic("GenN", "", -9, voucher_type="Journal Entry")
		return e, f

	def sub_precision(self):
		"""A residue below the currency precision, a negative one (-0.00) and a settled candidate (zero rows)."""
		g, h, i = self.party("G"), self.party("H"), self.party("I")
		self.invoice((100,), paid=99.999, party=g)
		self.invoice((100,), paid=100.004, party=h)
		settled = self.invoice((40, 60), paid=100, party=i)
		return settled

	def je_two_parties(self):
		"""A journal entry with a line for party A and one for party B, against their own invoices."""
		a, b = self.party("JA"), self.party("JB")
		inv_a, inv_b = self.invoice((90,), party=a), self.invoice((60,), party=b)
		name = self.fx.prefix + "JE2"
		self.fx.voucher_lines(
			"Journal Entry",
			name,
			[
				dict(
					suffix="JE2A",
					amount=-30,
					account_type=self.side,
					account=self.account,
					party_type=self.party_type,
					party=a,
					against_voucher_type=self.invoice_type,
					against_voucher_no=inv_a,
				),
				dict(
					suffix="JE2B",
					amount=-20,
					account_type=self.side,
					account=self.account,
					party_type=self.party_type,
					party=b,
					against_voucher_type=self.invoice_type,
					against_voucher_no=inv_b,
				),
			],
		)
		return name

	def invoice_name_shared_with_null(self):
		"""Two positive keys share a name that the receivable routing pass does not visit."""
		party = self.party("NamedKey")
		name = self.fx.prefix + "SharedNull"
		self.line("SharedNamed", "Purchase Invoice", name, name, 60, party, against_type="Purchase Invoice")
		self.line("SharedNull", "Purchase Invoice", name, name, 40, None, against_type="Purchase Invoice")
		return party

	def name_collision_1(self):
		"""BL-2 (1): a Payment Entry 'X' of A and a Journal Entry 'X' (with bill_no) of B."""
		a, b = self.party("NA"), self.party("NB")
		inv_a, inv_b = self.invoice((100,), party=a), self.invoice((100,), party=b)
		x = self.fx.prefix + "NX1"
		self.fx.voucher_lines(
			"Journal Entry",
			x,
			[
				dict(
					suffix="NX1J",
					amount=-10,
					account_type=self.side,
					account=self.account,
					party_type=self.party_type,
					party=b,
					against_voucher_type=self.invoice_type,
					against_voucher_no=inv_b,
				)
			],
			header={"bill_no": "B1"},
		)
		# the Payment Entry of A has the same name string
		self.line("NX1P", "Payment Entry", x, inv_a, -25, a)
		return x

	def name_collision_2(self):
		"""BL-2 (2): a Journal Entry 'X' of A (with bill_no) and a payment of B against the invoice 'X' (a header, no own line)."""
		a, b = self.party("MA"), self.party("MB")
		x = self.fx.prefix + "NX2"
		self.fx.voucher_lines(
			"Journal Entry",
			x,
			[
				dict(
					suffix="NX2J",
					amount=30,
					account_type=self.side,
					account=self.account,
					party_type=self.party_type,
					party=a,
				)
			],
			header={"bill_no": "B2"},
		)
		# the Sales or Purchase Invoice 'X' has a header (open, discovered) and no ledger line of its own
		self.fx.insert(
			self.invoice_type,
			"NX2",
			company=self.fx.company,
			**{self.party_type.lower(): a},
			posting_date=self.fx.today,
			due_date=add_days(self.fx.today, 20),
			docstatus=1,
			currency="INR",
			party_account_currency="INR",
			conversion_rate=1,
			grand_total=30,
			base_grand_total=30,
			total_advance=0,
			is_return=0,
			outstanding_amount=30,
			**{"debit_to" if self.side == "Receivable" else "credit_to": self.account},
		)
		self.line("NX2P", "Payment Entry", self.fx.prefix + "NX2PE", x, -30, b)
		return x

	def name_collision_cross(self):
		"""BL-2 (2) across columns: the name 'X' is `voucher_no` of A's Journal Entry only and `against_voucher_no` of B's payment only."""
		a, b = self.party("CA"), self.party("CB")
		inv_a = self.invoice((30,), party=a)
		x = self.fx.prefix + "NXC"
		self.fx.voucher_lines(
			"Journal Entry",
			x,
			[
				dict(
					suffix="NXCJ",
					amount=-5,
					account_type=self.side,
					account=self.account,
					party_type=self.party_type,
					party=a,
					against_voucher_type=self.invoice_type,
					against_voucher_no=inv_a,
				)
			],
			header={"bill_no": "BC"},
		)
		self.line("NXCP", "Payment Entry", self.fx.prefix + "NXCPE", x, -30, b)
		return a, b

	def future_payer(self):
		"""AC-B3 (a): a party with no line on or before the anchor pays a discovered open invoice after the anchor."""
		a, z = self.party("FA"), self.party("FZ")
		inv = self.invoice((100,), party=a)
		self.line("FutZ", "Payment Entry", self.fx.prefix + "FPE", inv, -20, z, offset=5)
		return a, z

	def orphan_after_anchor(self):
		"""AC-B3 (b): an invoice posted after the anchor (an orphan) is paid by a party with lines before it."""
		y, z = self.party("OY"), self.party("OZ")
		inv = self.invoice((100,), party=y, offset=5)
		self.line("OrpZ", "Payment Entry", self.fx.prefix + "OPE", inv, -20, z)
		return y, z

	def case_variant_names(self):
		"""AC-B3 (c): a payment of B against 'inv' in lower case, next to the invoice of A (names equal under the collation)."""
		a, b = self.party("VA"), self.party("VB")
		inv = self.invoice((100,), party=a)
		self.line("VarB", "Payment Entry", self.fx.prefix + "VPE", inv.lower(), -10, b)
		return a, b

	def je_variant(self):
		"""AC-B3 (f): a payment of B against Journal Entry 'jv' next to Journal Entry 'JV' (with bill_no) of A."""
		a, b = self.party("YA"), self.party("YB")
		name = self.fx.prefix + "JVX"
		self.fx.voucher_lines(
			"Journal Entry",
			name,
			[
				dict(
					suffix="JVXL",
					amount=40,
					account_type=self.side,
					account=self.account,
					party_type=self.party_type,
					party=a,
				)
			],
			header={"bill_no": "B7"},
		)
		self.line(
			"JVXP",
			"Payment Entry",
			self.fx.prefix + "JVPE",
			name.lower(),
			-40,
			b,
			against_type="Journal Entry",
		)
		return a, b

	def return_group(self, own_line=True):
		"""U2: an original of E, its return (own line of E unless `own_line` is False) and a payment of G against the RETURN."""
		e, g = self.party("RE"), self.party("RG")
		original = self.invoice((100,), party=e)
		returned = self.fx.insert(
			self.invoice_type,
			"RetInv",
			company=self.fx.company,
			**{self.party_type.lower(): e},
			posting_date=self.fx.today,
			docstatus=1,
			is_return=1,
			return_against=original,
			update_outstanding_for_self=0,
		)
		if own_line:
			self.line("RetOwn", self.invoice_type, returned, original, -20, e)
		self.line("RetG", "Payment Entry", self.fx.prefix + "RGPE", returned, -5, g)
		return e, g

	def ghost_invoice(self):
		"""Routing and U1 only: an invoice name with no header and no own line, paid by two parties."""
		p, q = self.party("GP"), self.party("GQ")
		ghost = self.fx.prefix + "GHOST"
		self.line("GhostP", "Payment Entry", self.fx.prefix + "GPE1", ghost, -10, p)
		self.line("GhostQ", "Payment Entry", self.fx.prefix + "GPE2", ghost, -12, q)
		return p, q

	def twin_rows(self):
		"""Two rows that differ in the party only: one journal entry, two generic lines of equal amounts."""
		a, b = self.party("TA"), self.party("TB")
		name = self.fx.prefix + "TWIN"
		common = dict(amount=-10, account_type=self.side, account=self.account, party_type=self.party_type)
		self.fx.voucher_lines(
			"Journal Entry",
			name,
			[dict(suffix="TwinA", party=a, **common), dict(suffix="TwinB", party=b, **common)],
		)
		return a, b

	# ------------------------------------------------------------- the named cases of the plan (section 5)

	def variant_name_only(self):
		"""AC-B3 (d): the discovered name is a variant ('inv' in lower case) of the name its exact lines carry, and those net to 0."""
		a, b = self.party("DA"), self.party("DB")
		inv = self.invoice((100,), paid=100, party=a)
		self.line("DVarB", "Payment Entry", self.fx.prefix + "DVPE", inv.lower(), -10, b)
		self.line("DVarB2", "Payment Entry", self.fx.prefix + "DVPE2", inv.lower(), 10, b)
		return a, b, inv

	def other_invoice_type_same_name(self):
		"""AC-B3 (e): a line of party B against the OTHER invoice type with the name of A's invoice (adds no routing weight)."""
		a, b = self.party("EA"), self.party("EB")
		inv = self.invoice((100,), party=a)
		other = "Purchase Invoice" if self.side == "Receivable" else "Sales Invoice"
		self.line("OtherType", "Payment Entry", self.fx.prefix + "OTPE", inv, -10, b, against_type=other)
		return a, b, inv

	def probe_return_group(self):
		"""AC-B3 (g): a closed invoice Y that no discovery names, found by the re-key probe, whose return R is paid by C.

		A payment line of A aims at Journal Entry V, whose lines (read by the probe) are against Y; the closure then
		adds R and reads its lines, among them the payment of C. Y and R are in no routing row and no name string.
		"""
		a, c = self.party("GA"), self.party("GC")
		y = self.invoice((100,), paid=99, party=a)
		returned = self.fx.insert(
			self.invoice_type,
			"GRet",
			company=self.fx.company,
			**{self.party_type.lower(): a},
			posting_date=self.fx.today,
			docstatus=1,
			is_return=1,
			return_against=y,
			update_outstanding_for_self=0,
		)
		journal = self.fx.prefix + "GJV"
		self.fx.voucher_lines(
			"Journal Entry",
			journal,
			[
				dict(
					suffix="GJVA",
					amount=-1,
					account_type=self.side,
					account=self.account,
					party_type=self.party_type,
					party=a,
					against_voucher_type=self.invoice_type,
					against_voucher_no=y,
				)
			],
			header={"bill_no": "G1"},
		)
		self.line(
			"GAim", "Payment Entry", self.fx.prefix + "GAIMPE", journal, -3, a, against_type="Journal Entry"
		)
		self.line("GRetC", "Payment Entry", self.fx.prefix + "GRPE", returned, -5, c)
		return a, c, y, returned

	def header(self, tag, party, *, amount=100, outstanding=None, account=None):
		"""A submitted invoice header named `<prefix><tag>` with no ledger line of its own."""
		return self.fx.insert(
			self.invoice_type,
			tag,
			company=self.fx.company,
			**{self.party_type.lower(): party},
			posting_date=self.fx.today,
			due_date=add_days(self.fx.today, 20),
			docstatus=1,
			currency="INR",
			party_account_currency="INR",
			conversion_rate=1,
			grand_total=amount,
			base_grand_total=amount,
			total_advance=0,
			is_return=0,
			outstanding_amount=amount if outstanding is None else outstanding,
			**{"debit_to" if self.side == "Receivable" else "credit_to": account or self.account},
		)

	def advance_lines(self):
		"""An unallocated payment that settles an advance document (an Advance Payment Ledger Entry), and a plain one."""
		a, b = self.party("AA"), self.party("AB")
		self.fx.voucher_lines(
			"Payment Entry",
			self.fx.prefix + "ADVPE",
			[
				dict(
					suffix="ADVL",
					amount=-55,
					account_type=self.side,
					account=self.account,
					party_type=self.party_type,
					party=a,
					advance_voucher=(
						"Sales Order" if self.side == "Receivable" else "Purchase Order",
						"ORD-ADV",
					),
				)
			],
		)
		self.generic("ADVPLAIN", b, -8)
		return a, b

	def exchange_rate_journal(self):
		"""A journal entry of voucher type Exchange Gain Or Loss with a line of its own party, and an invoice of another."""
		a, b = self.party("XA"), self.party("XB")
		self.invoice((100,), party=b)
		self.fx.voucher_lines(
			"Journal Entry",
			self.fx.prefix + "XRJ",
			[
				dict(
					suffix="XRJL",
					amount=12,
					account_type=self.side,
					account=self.account,
					party_type=self.party_type,
					party=a,
				)
			],
			header={"voucher_type": "Exchange Gain Or Loss"},
		)
		return a, b

	def payroll_created_key(self):
		"""BL-2 (3): lines of party P1 against a Payroll Entry 'X' and an invoice 'X' of party P2 (a created key)."""
		p1, p2 = self.party("PRA"), self.party("PRB")
		x = self.header("PRX", p2, outstanding=60)
		self.line("PRXown", self.invoice_type, x, x, 60, p2)
		self.line(
			"PRXpay", "Payment Entry", self.fx.prefix + "PRXPE", x, -30, p1, against_type="Payroll Entry"
		)
		return p1, p2

	def same_name_employee(self):
		"""Payable only: an Employee line whose party string is also a Supplier's (the key carries no party type)."""
		supplier = self.party("EMP")
		self.invoice((100,), party=supplier)
		self.line(
			"EmpLine",
			"Payment Entry",
			self.fx.prefix + "EMPPE",
			supplier,
			-10,
			supplier,
			party_type="Employee",
			against_type="Payment Entry",
		)
		return supplier

	def foreign_invoice(self, *, gross=8000.15, paid=8000, rate=80):
		"""A foreign-currency invoice on an account of its own, settled in its own currency: an excluded FX row."""
		party = self.party("FX")
		account = self.fx.account(
			"FXAccount", self.side, "Asset" if self.side == "Receivable" else "Liability"
		)
		frappe.db.set_value("Account", account, "account_currency", "USD")
		name = self.fx.invoice((gross,), supplier=party, side=self.side, gross_total=gross, account=account)
		serial = str(self.fx.serial)
		frappe.db.set_value(
			self.invoice_type,
			name,
			{
				"currency": "USD",
				"party_account_currency": "USD",
				"conversion_rate": rate,
				"grand_total": gross / rate,
				"base_grand_total": gross,
			},
		)
		doc = frappe.get_doc(self.invoice_type, name)
		doc.payment_schedule[0].invoice_portion = 100
		doc.set_payment_schedule()
		for term in doc.payment_schedule:
			term.db_update()
		frappe.db.set_value(
			"Payment Ledger Entry",
			self.fx.prefix + "InvoicePLE" + serial,
			{"account_currency": "USD", "amount_in_account_currency": gross / rate},
		)
		self.fx.ple("FXPay" + serial, "Payment Entry", name, -paid, self.side, party, account)
		frappe.db.set_value(
			"Payment Ledger Entry",
			self.fx.prefix + "FXPay" + serial,
			{"account_currency": "USD", "amount_in_account_currency": -(gross / rate)},
		)
		return party

	def foreign_unreconciled(self):
		"""A foreign invoice whose account-currency line is half paid while the company currency nets to 0: a refusal."""
		party = self.foreign_invoice(gross=8000, paid=8000)
		serial = str(self.fx.serial)
		frappe.db.set_value(
			"Payment Ledger Entry",
			self.fx.prefix + "FXPay" + serial,
			{"amount_in_account_currency": -50},
		)
		self.pinned_header = (self.invoice_type, self.fx.prefix + "Invoice" + serial)
		return party

	def pin_header_to_zero(self):
		"""After `sync`: the stale header that says 0 although the account-currency line is open."""
		frappe.db.set_value(*self.pinned_header, "outstanding_amount", 0)

	def marker_and_residue(self):
		"""A settled candidate whose schedule outruns the ledger (a window-refusal marker row) and a float residue, apart."""
		m, r = self.party("MK"), self.party("RS")
		self.marker_invoice = self.invoice((80, 70), gross_total=100, paid=100, party=m)
		self.invoice((0.8, 1.2), paid=0.1, party=r)
		self.line(
			"ResSecond",
			"Payment Entry",
			self.fx.prefix + "RESPE",
			self.fx.prefix + f"Invoice{self.fx.serial}",
			-0.7,
			r,
		)
		return m, r

	def open_marker_header(self):
		"""After `sync`: the header of the marker invoice says open although its ledger is settled (a settled candidate)."""
		frappe.db.set_value(self.invoice_type, self.marker_invoice, "outstanding_amount", 50)

	def concentrated_party(self, invoices=30):
		"""One party with many invoices and payments: one component of a big weight."""
		party = self.party("BIG")
		for number in range(invoices):
			self.invoice((100 + number,), paid=10 + number % 7, party=party)
		return party

	def plan_named_cases(self):
		"""Every case the plan names for the equality sweep that raw ledger lines can build (both sides)."""
		self.basic()
		self.generics()
		settled = self.sub_precision()
		self.je_two_parties()
		self.name_collision_1()
		self.name_collision_2()
		self.future_payer()
		self.orphan_after_anchor()
		self.case_variant_names()
		self.je_variant()
		self.return_group()
		self.ghost_invoice()
		self.twin_rows()
		self.variant_name_only()
		self.other_invoice_type_same_name()
		self.probe_return_group()
		self.advance_lines()
		self.exchange_rate_journal()
		self.payroll_created_key()
		if self.side == "Payable":
			self.same_name_employee()
		self.foreign_invoice()
		self.marker_and_residue()
		self.concentrated_party()
		self.sync()
		frappe.db.set_value(self.invoice_type, settled, "outstanding_amount", 50)
		self.open_marker_header()
		return settled

	# ------------------------------------------------------------------------------------ harness

	def reference(self):
		"""The one-pass build exactly as `_read_side`, and its identity checksum with the order-free digest."""
		with cache_refresh.refresh_caps(self.clock):
			build = cache_refresh._read_side(self.fx.company, self.side, self.today, set(), self.clock)
		digest = cache_store.RowDigest()
		for encoded in cache_store.encode_rows(self.side, build.rows):
			digest.add(encoded)
		return Reference(build, digest, self.checksum(digest, build.payload), self.side)

	def checksum(self, digest, payload) -> str:
		return cache_store.identity_checksum(
			digest,
			payload=payload,
			anchor=self.today,
			cache_build=BUILD,
			company_creation=CREATION,
			side=self.side,
		)

	def handover(self):
		return capture_handover(self.fx.company, self.side, self.today)

	def bucketed(self, options=None, handover=None, *, production=False):
		"""One bucketed build in the plain view; returns `(checksum, BucketedSide)`. The spill is closed on return."""
		options = options or refresh_reader.Options(check_memory=False)
		with cache_refresh.refresh_caps(self.clock):
			if production:
				merged = self._production_bucketed(options)
			else:
				handover = handover or self.handover()
				merged = refresh_reader.build_buckets(handover, self.clock, options)
		try:
			merged.row_hashes = Counter(_hash(values) for _, values in merged.spill.stored_rows())
			return self.checksum(merged.spill.digest, merged.payload), merged
		finally:
			merged.spill.close()

	def _production_bucketed(self, options):
		"""Use the production hand-over and retain the bucket driver's result for test assertions."""
		build_buckets = refresh_reader.build_buckets
		merged = []

		def build(handover, clock, _options, *, hits):
			merged.append(build_buckets(handover, clock, options, hits=hits))
			return merged[0]

		with patch.object(refresh_reader, "build_buckets", build):
			cache_refresh._read_side(
				self.fx.company, self.side, self.today, set(), self.clock, force_buckets=1
			)
		return merged[0]

	def all_partitions(self, handover=None, seeds=SEEDS, counts=(1, 2, 7)):
		"""Option sets for the equality sweeps: K in `counts`, every component alone, seeded random partitions."""
		yield from (refresh_reader.Options(force_count=k, check_memory=False) for k in counts)
		yield refresh_reader.Options(
			partition=lambda pre: [[comp.root] for comp in pre.components()], check_memory=False
		)
		for seed in seeds:
			yield refresh_reader.Options(partition=random_partition(seed), check_memory=False)


class Reference:
	def __init__(self, build, digest, checksum, side):
		self.build, self.digest, self.checksum = build, digest, checksum
		self.row_hashes = Counter(
			_hash(encoded["values"]) for encoded in cache_store.encode_rows(side, build.rows)
		)


def _hash(values) -> str:
	return hashlib.sha256(repr(list(values)).encode()).hexdigest()[:12]


def explain_difference(reference, merged) -> str:
	"""A failure message for an unequal checksum: the multiset diff of the row hashes and the payload keys. No names."""
	only_one = reference.row_hashes - merged.row_hashes
	only_buckets = merged.row_hashes - reference.row_hashes
	keys = sorted(
		key
		for key in {*reference.build.payload, *merged.payload}
		if reference.build.payload.get(key) != merged.payload.get(key)
	)
	return (
		f"rows only in the one pass: {sorted(only_one.elements())[:10]}; "
		f"rows only in the buckets: {sorted(only_buckets.elements())[:10]}; payload keys that differ: {keys}"
	)


def random_partition(seed: int):
	"""A valid random partition: the components dealt into 1..n buckets by a seeded generator."""

	def partition(pre):
		rng = random.Random(seed)
		parts = [comp.root for comp in pre.components()]
		rng.shuffle(parts)
		count = rng.randint(1, max(1, min(len(parts), 6)))
		bins = [[] for _ in range(count)]
		for part in parts:
			bins[rng.randrange(count)].append(part)
		return [one for one in bins if one]

	return partition


@contextlib.contextmanager
def bucket_case(side: str = "Receivable"):
	case = BucketCase(side)
	try:
		yield case
	finally:
		case.close()
