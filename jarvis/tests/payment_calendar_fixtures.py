"""Synthetic accounting inputs, confined to the disposable test site.

Raw inserts intentionally exercise ERPNext's real report/ledger allocation without
requiring an unrelated purchase/stock workflow. Nothing is committed by these helpers.
"""

import os
from unittest import SkipTest
from uuid import uuid4

import frappe
from frappe.model.meta import get_field_precision
from frappe.utils import add_days, flt, nowdate
from frappe.utils.nestedset import get_root_of

from jarvis.payment_calendar.compatibility import source_profile


def is_calendar_test_site() -> bool:
	"""The disposable sites: `test_jarvis`, or `jarvis-ci.test` when the CI environment variable is set."""
	return frappe.local.site == "test_jarvis" or bool(
		os.environ.get("CI") and frappe.local.site == "jarvis-ci.test"
	)


def require_calendar_test_site():
	assert is_calendar_test_site(), "Calendar fixtures require the disposable local or CI test site"
	if "erpnext" not in frappe.get_installed_apps():
		raise SkipTest("Payment Calendar requires ERPNext")
	source_profile()


def ensure_party_types(*party_types: str) -> list[tuple[str, str]]:
	"""Insert missing ledger party types and return the rows added for cleanup."""
	account_types = {"Supplier": "Payable", "Customer": "Receivable", "Employee": "Payable"}
	created = []
	for party_type in party_types or account_types:
		if not frappe.db.exists("Party Type", party_type):
			frappe.get_doc(
				{"doctype": "Party Type", "party_type": party_type, "account_type": account_types[party_type]}
			).insert(ignore_permissions=True)
			created.append(("Party Type", party_type))
	# ERPNext can cache a missing account type before the fixture creates the row.
	frappe.local.party_account_types = {}
	return created


def ensure_gender() -> str:
	"""Return a Gender for the mandatory Employee link on sites without wizard data."""
	name = frappe.db.get_value("Gender", {}, "name")
	if name:
		return name
	return frappe.get_doc({"doctype": "Gender", "gender": "Other"}).insert(ignore_permissions=True).name


def ensure_group_root(doctype: str) -> str:
	"""Return the tree root or create the root that the setup wizard usually adds."""
	root = get_root_of(doctype)
	if root:
		return root
	name = {
		"Customer Group": "All Customer Groups",
		"Supplier Group": "All Supplier Groups",
		"Item Group": "All Item Groups",
		"Territory": "All Territories",
	}[doctype]
	key = frappe.scrub(doctype)
	return (
		frappe.get_doc({"doctype": doctype, f"{key}_name": name, f"parent_{key}": "", "is_group": 1})
		.insert(ignore_permissions=True)
		.name
	)


def clear_error_throttle():
	"""The API writes one Error Log row per (operation, exception class) in 300 s; start with none written."""
	frappe.cache.delete_keys("jarvis:pcal:errlog:")


# doctype -> (party fieldname, party type, ledger account fieldname) of the two invoice kinds
_INVOICE_HEADERS = {
	"Sales Invoice": ("customer", "Customer", "debit_to"),
	"Purchase Invoice": ("supplier", "Supplier", "credit_to"),
}


def sync_outstanding(company: str) -> int:
	"""Bring the stored ``outstanding_amount`` of every submitted Sales/Purchase Invoice of ``company``
	in step with the ledger, the way ERPNext's ``update_voucher_outstanding`` does.

	The value is ERPNext's own ``QueryPaymentLedger.get_voucher_outstandings`` figure for the
	invoice (party and account filter, no posting-date filter: later-dated lines count), rounded
	to the precision of the field in the invoice's own party account currency. Fixtures raw-insert
	invoices without a header, and tests edit ledger rows after the insert, so the reader (which
	discovers open invoices from the header) needs this step; today's read never reads the header.
	Status, dunning and notify steps are omitted.

	An invoice with no ledger row gives an empty outstanding list, and ERPNext then leaves the
	header unchanged (erpnext/accounts/utils.py:2205): so does this helper. Invoices without a
	party are skipped, as ERPNext skips them. Returns the number of headers that changed.
	"""
	from erpnext.accounts.utils import QueryPaymentLedger

	ple = frappe.qb.DocType("Payment Ledger Entry")
	changed = 0
	company_currency = frappe.get_cached_value("Company", company, "default_currency")
	for doctype, (party_field, party_type, account_field) in _INVOICE_HEADERS.items():
		field = frappe.get_meta(doctype).get_field("outstanding_amount")
		invoices = frappe.get_all(
			doctype,
			filters={"company": company, "docstatus": 1},
			fields=["name", "outstanding_amount", "party_account_currency", party_field, account_field],
			order_by="name",
			ignore_permissions=True,
		)
		groups = {}
		for invoice in invoices:
			if invoice[party_field]:
				groups.setdefault((invoice[party_field], invoice[account_field]), []).append(invoice)
		# One ERPNext call per (party, account): same filter as the per-invoice call, fewer queries.
		for (party, account), members in groups.items():
			common_filter = [ple.party_type == party_type, ple.party == party]
			if account:
				common_filter.append(ple.account == account)
			outstandings = QueryPaymentLedger().get_voucher_outstandings(
				[frappe._dict(voucher_type=doctype, voucher_no=m["name"]) for m in members],
				common_filter=common_filter,
			)
			# The (party, account) filter leaves one row per invoice, which ERPNext takes as outstanding[0];
			# summing keeps a dropped filter visible instead of depending on row order.
			by_voucher = {}
			for row in outstandings:
				by_voucher[row["voucher_no"]] = by_voucher.get(row["voucher_no"], 0) + flt(
					row["outstanding_in_account_currency"]
				)
			for member in members:
				if member["name"] not in by_voucher:
					continue
				# ERPNext rounds with ref_doc.precision("outstanding_amount"): the field's currency is the
				# invoice's own party_account_currency (a doc without one falls back to the company's).
				precision = get_field_precision(
					field, currency=member["party_account_currency"] or company_currency
				)
				value = flt(by_voucher[member["name"]], precision)
				if flt(member["outstanding_amount"], precision) == value:
					continue
				frappe.db.set_value(
					doctype, member["name"], "outstanding_amount", value, update_modified=False
				)
				changed += 1
	return changed


class RawLedgerFixtures:
	"""Insert voucher headers and ledger rows by name for an existing fixture company."""

	def insert(self, doctype, suffix, **fields):
		name = self.prefix + suffix
		# Raw standalone ledger fixtures need submitted voucher headers so real
		# source/delivery document permissions can be checked consistently.
		voucher_type, voucher = fields.get("voucher_type"), fields.get("voucher_no")
		if (
			doctype == "Payment Ledger Entry"
			and voucher_type in ("Payment Entry", "Journal Entry")
			and voucher
			and not frappe.db.exists(voucher_type, voucher)
		):
			frappe.get_doc(
				{
					"doctype": voucher_type,
					"name": voucher,
					"company": fields.get("company"),
					"posting_date": fields.get("posting_date"),
					"docstatus": 1,
					"party_type": fields.get("party_type"),
					"party": fields.get("party"),
				}
			).db_insert()
			self.created.append((voucher_type, voucher))
		frappe.get_doc({"doctype": doctype, "name": name, **fields}).db_insert()
		self.created.append((doctype, name))
		return name

	def voucher_lines(
		self, voucher_type: str, voucher_no: str, lines: list[dict], *, header: dict | None = None
	) -> str:
		"""Insert the ledger ``lines`` of one voucher, preceded by a minimal submitted header.

		The header is inserted only when ``voucher_type`` is a DocType of the site and no such document
		exists, and carries only the company and posting date fields the DocType has (a raw ``db_insert``,
		like ``insert`` does for Payment and Journal Entries); ``header`` adds more fields (for example
		``voucher_type`` of a Journal Entry), again only those the DocType has. Each line is a dict of
		Payment Ledger Entry values and needs ``suffix`` and ``amount``; the others default to a Payable
		line of the fixture supplier against the voucher itself, dated today.

		A line may carry ``advance_voucher=(doctype, name)``: the advance link of an advance payment. ERPNext
		writes it to an Advance Payment Ledger Entry (erpnext/accounts/utils.py:2100-2141), never to the
		Payment Ledger Entry, which keeps the voucher's own reference (a Payment Entry against itself,
		payment_entry.py:1597-1610). That row is inserted when the DocType exists on the site.
		"""
		if frappe.db.exists("DocType", voucher_type) and not frappe.db.exists(voucher_type, voucher_no):
			meta = frappe.get_meta(voucher_type)
			values = {"company": self.company, "posting_date": self.today, **(header or {})}
			doc = {"doctype": voucher_type, "name": voucher_no, "docstatus": 1}
			doc.update({key: value for key, value in values.items() if meta.has_field(key)})
			frappe.get_doc(doc).db_insert()
			self.created.append((voucher_type, voucher_no))
		for line in lines:
			values = {
				"company": self.company,
				"posting_date": self.today,
				"account_type": "Payable",
				"account": self.payable,
				"account_currency": "INR",
				"party_type": "Supplier",
				"party": self.supplier,
				"voucher_type": voucher_type,
				"voucher_no": voucher_no,
				"against_voucher_type": voucher_type,
				"against_voucher_no": voucher_no,
				"delinked": 0,
				**{key: value for key, value in line.items() if key not in ("suffix", "advance_voucher")},
			}
			values.setdefault("amount_in_account_currency", values["amount"])
			self.insert("Payment Ledger Entry", line["suffix"], **values)
			if line.get("advance_voucher"):
				self.advance_ledger_entry(line["suffix"], values, *line["advance_voucher"])
		return voucher_no

	def advance_ledger_entry(self, suffix, line, advance_type, advance_no):
		"""The Advance Payment Ledger Entry ERPNext writes next to a line that settles an advance document."""
		if not frappe.db.exists("DocType", "Advance Payment Ledger Entry"):
			return
		own = (line["against_voucher_type"], line["against_voucher_no"]) == (
			line["voucher_type"],
			line["voucher_no"],
		)
		extra = {}
		if advance_type == "Employee Advance":
			# erpnext utils.py (get_payment_ledger_entries, `if gle.advance_voucher_no`): only an Employee Advance
			# also carries the company-currency amount and the transaction exchange rate of its GL line.
			in_account = line["amount_in_account_currency"]
			extra = {
				"base_amount": line["amount"],
				"exchange_rate": line.get("exchange_rate")
				or (line["amount"] / in_account if in_account else 1),
			}
		self.insert(
			"Advance Payment Ledger Entry",
			suffix + "Advance",
			company=line["company"],
			voucher_type=line["voucher_type"],
			voucher_no=line["voucher_no"],
			against_voucher_type=advance_type,
			against_voucher_no=advance_no,
			amount=line["amount_in_account_currency"],
			currency=line["account_currency"],
			event="Submit" if own else "Adjustment",
			delinked=0,
			**extra,
		)


class CalendarFixtures(RawLedgerFixtures):
	def __init__(self, prefix: str | None = None):
		"""`prefix` names every record of the fixture (the F1 seed passes its fixed `pcal-f1-<date>-` prefix);
		without one a random `_JPC_` prefix is used."""
		require_calendar_test_site()
		self.prefix = prefix or "_JPC_" + uuid4().hex[:10]
		clear_error_throttle()
		self.today = nowdate()
		self.created = ensure_party_types("Supplier", "Customer")
		self.company = self.insert(
			"Company",
			"Company",
			company_name=self.prefix,
			abbr=self.prefix[-5:],
			default_currency="INR",
			country="India",
		)
		self.supplier = self.insert(
			"Supplier", "Supplier", supplier_name=self.prefix, supplier_type="Company", disabled=0
		)
		self.customer = self.insert(
			"Customer", "Customer", customer_name=self.prefix, customer_type="Company", disabled=0
		)
		self.payable = self.account("Payable", "Payable", "Liability")
		self.receivable = self.account("Receivable", "Receivable", "Asset")
		self.bank = self.account("Bank", "Bank", "Asset")
		self.serial = 0

	def account(self, suffix, account_type, root_type, **fields):
		return self.insert(
			"Account",
			suffix,
			account_name=self.prefix + suffix,
			company=self.company,
			account_type=account_type,
			account_currency="INR",
			is_group=0,
			disabled=0,
			report_type="Balance Sheet",
			root_type=root_type,
			lft=1,
			rgt=2,
			**fields,
		)

	def invoice(
		self,
		amounts=(40, 60),
		*,
		paid=0,
		side="Payable",
		schedules=True,
		supplier=None,
		credit=0,
		advance=0,
		account=None,
		offset=0,
		schedule_paid=None,
		discounts=None,
		gross_total=None,
	):
		self.serial += 1
		suffix = str(self.serial)
		doctype = "Purchase Invoice" if side == "Payable" else "Sales Invoice"
		party_type = "Supplier" if side == "Payable" else "Customer"
		party = supplier or (self.supplier if side == "Payable" else self.customer)
		account = account or (self.payable if side == "Payable" else self.receivable)
		total = gross_total if gross_total is not None else sum(amounts)
		name = self.insert(
			doctype,
			"Invoice" + suffix,
			company=self.company,
			**{party_type.lower(): party},
			posting_date=add_days(self.today, offset),
			due_date=add_days(self.today, 20),
			docstatus=1,
			currency="INR",
			party_account_currency="INR",
			conversion_rate=1,
			grand_total=total,
			base_grand_total=total,
			total_advance=advance,
			is_return=0,
			**{"credit_to" if side == "Payable" else "debit_to": account},
		)
		if schedules:
			for index, amount in enumerate(amounts):
				term_paid = (schedule_paid or {}).get(index, 0)
				self.insert(
					"Payment Schedule",
					"Term" + suffix + "_" + str(index),
					parent=name,
					parenttype=doctype,
					parentfield="payment_schedule",
					due_date=add_days(self.today, 10 + index * 10),
					payment_amount=amount,
					base_payment_amount=amount,
					paid_amount=term_paid,
					base_paid_amount=term_paid,
					discounted_amount=(discounts or {}).get(index, 0),
					idx=index + 1,
				)
		self.ple("InvoicePLE" + suffix, doctype, name, total, side, party, account, posting_offset=offset)
		if paid:
			self.ple("PaymentPLE" + suffix, "Payment Entry", name, -paid, side, party, account)
		if credit:
			returned = self.insert(
				doctype,
				"Return" + suffix,
				company=self.company,
				**{party_type.lower(): party},
				posting_date=self.today,
				docstatus=1,
				is_return=1,
				return_against=name,
				update_outstanding_for_self=0,
			)
			self.ple("CreditPLE" + suffix, doctype, name, -credit, side, party, account, voucher_no=returned)
		return name

	def ple(
		self,
		suffix,
		voucher_type,
		invoice,
		amount,
		side="Payable",
		party=None,
		account=None,
		posting_offset=0,
		voucher_no=None,
		finance_book=None,
	):
		voucher = voucher_no or (
			invoice if voucher_type in ("Purchase Invoice", "Sales Invoice") else self.prefix + suffix
		)
		return self.insert(
			"Payment Ledger Entry",
			suffix,
			company=self.company,
			posting_date=add_days(self.today, posting_offset),
			account_type=side,
			account=account or self.payable,
			account_currency="INR",
			party_type="Supplier" if side == "Payable" else "Customer",
			party=party or self.supplier,
			voucher_type=voucher_type,
			voucher_no=voucher,
			against_voucher_type="Purchase Invoice" if side == "Payable" else "Sales Invoice",
			against_voucher_no=invoice,
			amount=amount,
			amount_in_account_currency=amount,
			delinked=0,
			finance_book=finance_book,
		)

	def missing_party_case(self, side, kind, *, alone=False):
		"""A ledger line with no party, next to a named-party row of the same party type.

		`fx.ple` and `fx.invoice` replace a missing party with the default party, so these lines go through
		`voucher_lines` (and `insert` for the invoice headers). `kind` is one of:

		- `payment` (F1): a Payment Entry line with the side's party type and no party, against itself, -20.
		- `journal` (F2): a Journal Entry line, the same, +40.
		- `payroll` (F3): a Journal Entry line with no party type and no party, +25.
		- `settled` (F4): a fully paid invoice whose invoice and payment lines both have no party and whose
		  one term is due in the window; the named row beside it is a settled named invoice with a term in
		  the window (the settled overlay path).
		- `empty` (F5): a Journal Entry line with the party type and `party = ''`, +35.
		- `against_named` (F6): a Payment Entry line with the party type and no party, -30, against a named
		  open invoice (the named row), which stays fully unpaid.

		`alone` leaves out the named row. Returns `_dict(named, missing)`: the named invoice (None when
		`alone`, or for `against_named` the invoice the line points at) and the voucher of the missing line
		(for `settled` the invoice).
		"""
		self.serial += 1
		tag = "MP" + str(self.serial)
		party_type = "Supplier" if side == "Payable" else "Customer"
		account = self.payable if side == "Payable" else self.receivable
		invoice_type = "Purchase Invoice" if side == "Payable" else "Sales Invoice"
		base = {"account_type": side, "account": account, "party_type": party_type, "party": None}

		def named_open():
			return None if alone else self.invoice((100,), side=side)

		def line(voucher_type, amount, **extra):
			voucher = self.prefix + tag + "Voucher"
			self.voucher_lines(
				voucher_type, voucher, [{"suffix": tag + "Line", "amount": amount, **base, **extra}]
			)
			return voucher

		if kind == "payment":
			named = named_open()
			return frappe._dict(named=named, missing=line("Payment Entry", -20))
		if kind == "journal":
			named = named_open()
			return frappe._dict(named=named, missing=line("Journal Entry", 40))
		if kind == "payroll":
			named = named_open()
			return frappe._dict(named=named, missing=line("Journal Entry", 25, party_type=None))
		if kind == "empty":
			named = named_open()
			return frappe._dict(named=named, missing=line("Journal Entry", 35, party=""))
		if kind == "against_named":
			named = self.invoice((100,), side=side)
			return frappe._dict(
				named=named,
				missing=line(
					"Payment Entry", -30, against_voucher_type=invoice_type, against_voucher_no=named
				),
			)
		assert kind == "settled", kind
		named = None if alone else self.invoice((100,), side=side, paid=100)
		self.serial += 1
		suffix = str(self.serial)
		party_field = party_type.lower()
		credit_field = "credit_to" if side == "Payable" else "debit_to"
		invoice = self.insert(
			invoice_type,
			"Invoice" + suffix,
			company=self.company,
			**{party_field: getattr(self, party_field), credit_field: account},
			posting_date=add_days(self.today, -30),
			due_date=add_days(self.today, 20),
			docstatus=1,
			currency="INR",
			party_account_currency="INR",
			conversion_rate=1,
			grand_total=100,
			base_grand_total=100,
			total_advance=0,
			is_return=0,
			outstanding_amount=0,
		)
		self.insert(
			"Payment Schedule",
			"Term" + suffix + "_0",
			parent=invoice,
			parenttype=invoice_type,
			parentfield="payment_schedule",
			due_date=add_days(self.today, 10),
			payment_amount=100,
			base_payment_amount=100,
			paid_amount=100,
			base_paid_amount=100,
			discounted_amount=0,
			idx=1,
		)
		own = {"against_voucher_type": invoice_type, "against_voucher_no": invoice}
		self.voucher_lines(
			invoice_type,
			invoice,
			[{"suffix": tag + "Invoice", "amount": 100, "posting_date": add_days(self.today, -30), **base}],
		)
		self.voucher_lines(
			"Payment Entry",
			self.prefix + tag + "Payment",
			[
				{
					"suffix": tag + "Payment",
					"amount": -100,
					"posting_date": add_days(self.today, -5),
					**base,
					**own,
				}
			],
		)
		return frappe._dict(named=named, missing=invoice)

	def user(self, role="Accounts Manager"):
		self.serial += 1
		email = self.prefix.lower() + str(self.serial) + "@example.com"
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Calendar fixture",
				"send_welcome_email": 0,
				"enabled": 1,
				"user_type": "System User",
				"roles": [{"role": role}],
			}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=email)
		return email

	def fiscal_year(self):
		year = int(self.today[:4])
		return self.insert(
			"Fiscal Year",
			"FY",
			year=self.prefix,
			year_start_date=f"{year}-01-01",
			year_end_date=f"{year}-12-31",
			disabled=0,
		)

	def gl(self, amount, *, account=None, finance_book=None):
		self.serial += 1
		return self.insert(
			"GL Entry",
			"GL" + str(self.serial),
			company=self.company,
			account=account or self.bank,
			posting_date=self.today,
			debit=max(amount, 0),
			credit=max(-amount, 0),
			debit_in_account_currency=max(amount, 0),
			credit_in_account_currency=max(-amount, 0),
			account_currency="INR",
			is_cancelled=0,
			is_opening="No",
			finance_book=finance_book,
			voucher_type="Journal Entry",
			voucher_no=self.prefix + "BankOpening",
		)
