"""Submitted ERPNext vouchers for Payment Calendar v2 on disposable test sites."""

import re
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from itertools import count
from typing import Any
from unittest.mock import patch

import frappe
from frappe.model.document import Document
from frappe.utils import add_days, getdate, now_datetime

from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE
from jarvis.tests.payment_calendar_fixtures import (
	RawLedgerFixtures,
	ensure_gender,
	ensure_group_root,
	ensure_party_types,
	require_calendar_test_site,
)

_COMPANY_ROWS = (
	"Jarvis Payment Calendar Build Summary",  # shadow builds of fixture companies write these two (Fix B)
	"Jarvis Payment Calendar Open Candidate",
	"Advance Payment Ledger Entry",
	"Payment Ledger Entry",
	"GL Entry",
	"Unreconcile Payment",
	"POS Invoice Merge Log",
	"POS Invoice",
	"POS Opening Entry",
	"POS Profile",
	"Journal Entry",
	"Exchange Rate Revaluation",
	"Payment Entry",
	"Sales Invoice",
	"Purchase Invoice",
	"Sales Order",
	"Expense Claim",
	"Employee",
	"Party Account",
	"Warehouse",
	"Account",
	"Cost Center",
)
_PREFIXED_MASTERS = (
	"Mode of Payment",
	"Expense Claim Type",
	"Payment Terms Template",
	"Payment Term",
	"Item",
	"Customer",
	"Supplier",
	"Fiscal Year",
	"Price List",
	"UOM",
)
_GROUPS = ("Customer Group", "Supplier Group", "Item Group", "Territory")


class V2Fixtures(RawLedgerFixtures):
	"""Create one company and real vouchers. The caller owns the transaction."""

	def __init__(self, prefix: str) -> None:
		"""Accept a unique test prefix and set up INR accounting masters."""
		if not re.fullmatch(r"_JPC2_[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*", prefix):
			raise ValueError("Use a unique _JPC2_ prefix")
		require_calendar_test_site()
		ensure_party_types()
		self.created = []
		self.prefix = prefix
		self.today = getdate()
		self._serial = count(1)
		self.company = self._make_company(prefix)
		self._peer = f"{prefix}-Peer"
		self._setup_accounts()
		self._ensure_fiscal_year(self.today)
		self._groups = {doctype: self._group(doctype) for doctype in _GROUPS}
		self.uom = f"{prefix}-Unit"
		self._insert(frappe.new_doc("UOM", uom_name=self.uom), name=self.uom)
		self.price_list = self._make_price_list()
		self.customer = self._make_party("Customer", "Customer")
		self.supplier = self._make_party("Supplier", "Supplier")
		item = frappe.new_doc(
			"Item",
			item_code=f"{prefix}-Service",
			item_group=self._groups["Item Group"],
			stock_uom=self.uom,
			is_stock_item=0,
		)
		if frappe.get_meta("Item").has_field("gst_hsn_code"):
			item.gst_hsn_code = "01011010"  # india_compliance asks for it on any item
		self.item = self._insert(item, name=f"{prefix}-Service").name
		self.payment_terms_template = self._terms_template(2)

	def invoice(
		self,
		*,
		side: str = "Receivable",
		amount: Decimal = Decimal("100"),
		terms: int = 2,
		posting_date: date | str | None = None,
		**fields: Any,
	) -> Document:
		"""Submit an invoice with the requested number of terms and an early payment discount."""
		doctype = INVOICE_DOCTYPE[side]
		posting_date = getdate(posting_date or self.today)
		party_field, account_field, party, account = self._party_fields(side)
		amount = Decimal(str(amount))
		fields = {
			"company": self.company,
			party_field: party,
			account_field: account,
			"posting_date": posting_date,
			"set_posting_time": 1,
			"due_date": add_days(posting_date, 10 * max(1, terms)),
			"currency": "INR",
			"conversion_rate": 1,
			"disable_rounded_total": 1,
			"cost_center": self.cost_center,
			"ignore_pricing_rule": 1,
			"is_return": int(amount < 0),
			"selling_price_list" if side == "Receivable" else "buying_price_list": self.price_list,
			"price_list_currency": "INR",
			"plc_conversion_rate": 1,
			**fields,
		}
		if terms and not fields["is_return"]:
			fields["payment_terms_template"] = self._terms_template(terms)
		doc = frappe.new_doc(doctype, **fields)
		doc.append(
			"items",
			self._item_line(
				amount,
				opening=doc.is_opening == "Yes",
				qty=-1 if doc.is_return else 1,
			),
		)
		self._ensure_fiscal_year(posting_date)
		return self._submit(doc)

	def payment_entry(
		self,
		reference: Document | None = None,
		*,
		amount: Decimal = Decimal("25"),
		term: str | None = None,
		side: str = "Receivable",
		posting_date: date | str | None = None,
	) -> Document:
		"""Submit a payment with one allocation, or a payment without a reference."""
		side = self._side_of(reference) if reference else side
		party_field, account_field, party, account = self._party_fields(side)
		is_receive = side == "Receivable"
		amount = Decimal(str(amount))
		if reference:
			self._check_company(reference)
			party = reference.get(party_field)
			account = reference.get(account_field) or account
		party_currency = frappe.db.get_value("Account", account, "account_currency")
		rate = (
			Decimal(str(reference.conversion_rate)) if reference and party_currency != "INR" else Decimal(1)
		)
		base_amount = amount * rate
		payment = frappe.new_doc(
			"Payment Entry",
			company=self.company,
			cost_center=self.cost_center,
			payment_type="Receive" if is_receive else "Pay",
			party_type=party_field.title(),
			party=party,
			paid_from=account if is_receive else self.bank,
			paid_to=self.bank if is_receive else account,
			paid_amount=float(amount if is_receive else base_amount),
			received_amount=float(base_amount if is_receive else amount),
			source_exchange_rate=float(rate if is_receive else 1),
			target_exchange_rate=float(1 if is_receive else rate),
			posting_date=posting_date or self.today,
			reference_date=posting_date or self.today,
			reference_no=self._next_name("BankRef"),
		)
		if reference:
			payment.append(
				"references",
				{
					"reference_doctype": reference.doctype,
					"reference_name": reference.name,
					"payment_term": term,
					"allocated_amount": float(amount),
				},
			)
		self._ensure_fiscal_year(getdate(payment.posting_date))
		return self._submit(payment)

	def journal_entry(self, amount: Decimal = Decimal("100")) -> Document:
		"""Post a debit to the customer and a credit to the supplier in one journal."""
		self._ensure_fiscal_year(self.today)
		return self._submit(
			frappe.new_doc(
				"Journal Entry",
				company=self.company,
				posting_date=self.today,
				voucher_type="Journal Entry",
				accounts=[
					{
						"account": self.receivable,
						"party_type": "Customer",
						"party": self.customer,
						"debit_in_account_currency": amount,
					},
					{
						"account": self.payable,
						"party_type": "Supplier",
						"party": self.supplier,
						"credit_in_account_currency": amount,
					},
				],
			)
		)

	def credit_note(
		self,
		invoice: Document | None = None,
		*,
		side: str = "Receivable",
		amount: Decimal = Decimal("20"),
		update_outstanding_for_self: bool = False,
	) -> Document:
		"""Submit a credit or debit note with the specified outstanding reference."""
		if not invoice:
			return self.invoice(side=side, amount=-abs(amount), terms=0, is_return=1)
		self._check_company(invoice)
		return self._linked_return(invoice, amount, update_outstanding_for_self)

	def write_off_invoice(self, amount: Decimal = Decimal("5")) -> Document:
		"""Submit a purchase invoice with an expense write-off."""
		return self.invoice(
			side="Payable",
			write_off_amount=amount,
			write_off_account=self.expense,
			write_off_cost_center=self.cost_center,
		)

	def advance(self, amount: Decimal = Decimal("25")) -> tuple[Document, Document]:
		"""Submit an unbilled sales order and receive its advance."""
		self._ensure_fiscal_year(self.today)
		order = self._submit(
			frappe.new_doc(
				"Sales Order",
				company=self.company,
				customer=self.customer,
				order_type="Sales",
				transaction_date=self.today,
				delivery_date=add_days(self.today, 10),
				currency="INR",
				conversion_rate=1,
				disable_rounded_total=1,
				ignore_pricing_rule=1,
				selling_price_list=self.price_list,
				price_list_currency="INR",
				plc_conversion_rate=1,
				items=[self._item_line(Decimal("100"))],
			)
		)
		return order, self.payment_entry(order, amount=amount)

	def fx_revaluation(self) -> tuple[Document, Document, Document]:
		"""Post a USD invoice at INR 80 and revalue its ledger account at INR 85."""
		from erpnext.accounts.doctype.exchange_rate_revaluation import exchange_rate_revaluation

		account = self._account("USD Debtors", "Asset", "Receivable", currency="USD")
		customer = self._make_party("Customer", "USD-Customer", account=account, currency="USD")
		invoice = self.invoice(
			terms=0, currency="USD", conversion_rate=80, debit_to=account, customer=customer
		)
		revaluation = frappe.new_doc(
			"Exchange Rate Revaluation", company=self.company, posting_date=self.today
		)
		with patch.object(exchange_rate_revaluation, "get_exchange_rate", return_value=85):
			revaluation.extend("accounts", revaluation.get_accounts_data())
		self._submit(revaluation)
		with self._name_generated_doc("Journal Entry"):
			journal = revaluation.make_jv_for_revaluation()
		return invoice, revaluation, journal.submit().reload()

	def pos_consolidation(self) -> tuple[Document, Document]:
		"""Submit a paid POS invoice and its ERPNext-consolidated sales invoice."""
		mode, profile = self._pos_profile()
		# v15 has no such setting: its POS always creates a POS Invoice.
		pos_setting = (
			_setting("POS Settings", "invoice_type", "POS Invoice")
			if frappe.get_meta("POS Settings").has_field("invoice_type")
			else nullcontext()
		)
		with pos_setting:
			opening = self._open_pos(profile, mode)
			self._ensure_fiscal_year(self.today)
			pos_invoice = self._submit(
				frappe.new_doc(
					"POS Invoice",
					company=self.company,
					customer=self.customer,
					pos_profile=profile.name,
					posting_date=self.today,
					posting_time=now_datetime().time().isoformat(),
					set_posting_time=1,
					is_pos=1,
					update_stock=0,
					currency="INR",
					conversion_rate=1,
					debit_to=self.receivable,
					cost_center=self.cost_center,
					disable_rounded_total=1,
					ignore_pricing_rule=1,
					items=[self._item_line(Decimal("100"), warehouse=profile.warehouse)],
					payments=[{"mode_of_payment": mode.name, "account": self.bank, "amount": 100}],
				)
			)
			invoice = self._merge_pos_invoice(pos_invoice)
			opening.cancel()
		return pos_invoice.reload(), invoice

	def opening_invoice(self, *, side: str = "Receivable") -> Document:
		"""Submit an opening invoice against a balance sheet account."""
		return self.invoice(side=side, terms=0, is_opening="Yes")

	def paid_purchase_invoice(self) -> Document:
		"""Submit a purchase invoice that books its bank payment at submit time."""
		return self.invoice(
			side="Payable",
			terms=0,
			is_paid=1,
			cash_bank_account=self.bank,
			paid_amount=100,
			base_paid_amount=100,
		)

	def on_hold_purchase_invoice(self) -> Document:
		"""Block a submitted purchase invoice through the ERPNext hold action."""
		invoice = self.invoice(side="Payable")
		invoice.block_invoice(hold_comment=self.prefix, release_date=add_days(self.today, 10))
		return invoice.reload()

	def expense_claim(self) -> tuple[Document, Document] | None:
		"""Submit a claim for a new employee when HRMS is installed."""
		if "hrms" not in frappe.get_installed_apps():
			return None
		employee = self._insert(
			frappe.new_doc(
				"Employee",
				first_name=self._next_name("Employee"),
				company=self.company,
				status="Active",
				gender=ensure_gender(),
				date_of_birth=add_days(self.today, -10_000),
				date_of_joining=self.today,
			)
		)
		claim_type = self._next_name("Travel")
		self._insert(
			frappe.new_doc(
				"Expense Claim Type",
				expense_type=claim_type,
				accounts=[{"company": self.company, "default_account": self.expense}],
			),
			name=claim_type,
		)
		self._ensure_fiscal_year(self.today)
		claim = self._submit(
			frappe.new_doc(
				"Expense Claim",
				employee=employee.name,
				expense_approver="Administrator",
				company=self.company,
				posting_date=self.today,
				approval_status="Approved",
				payable_account=self.payable,
				cost_center=self.cost_center,
				currency="INR",
				exchange_rate=1,
				expenses=[
					{
						"expense_date": self.today,
						"expense_type": claim_type,
						"default_account": self.expense,
						"cost_center": self.cost_center,
						"amount": 100,
						"sanctioned_amount": 100,
						"currency": "INR",
					}
				],
			)
		)
		return employee, claim

	def unreconcile_payment(self, payment: Document) -> Document:
		"""Submit an Unreconcile Payment against the payment's current allocations."""
		self._check_company(payment)
		doc = frappe.new_doc(
			"Unreconcile Payment",
			company=self.company,
			voucher_type=payment.doctype,
			voucher_no=payment.name,
		)
		doc.add_references()
		return self._submit(doc)

	def cancel_with_payment_unlink(self, invoice: Document) -> Document:
		"""Cancel the invoice with ERPNext's payment unlink option enabled."""
		self._check_company(invoice)
		with _setting("Accounts Settings", "unlink_payment_on_cancellation_of_invoice", 1):
			return invoice.reload().cancel().reload()

	def k48_invoices(self, *, side: str = "Receivable") -> dict[str, Document]:
		"""Submit the six header cases used to check the K-44 exclusion."""
		if not frappe.db.exists("Company", self._peer):
			self._make_company(self._peer)
		flag = "is_internal_customer" if side == "Receivable" else "is_internal_supplier"
		cases = {}
		for key, represents in (
			("same_company", self.company),
			("other_company", self._peer),
			("null", None),
			("empty", ""),
		):
			invoice = self.invoice(side=side, terms=0)
			# Model stored legacy headers after submit. A same-company stock transfer needs its own workflow.
			frappe.db.set_value(invoice.doctype, invoice.name, {flag: 1, "represents_company": represents})
			cases[key] = invoice.reload()
		cases["zero"] = self.invoice(side=side, terms=0, amount=Decimal("0"))
		cases["zero_return"] = self.invoice(side=side, terms=0, amount=Decimal("0"), is_return=1)
		return cases

	@contextmanager
	def immutable_ledger(self, on: bool) -> Iterator[None]:
		"""Apply the setting read by ERPNext and restore it on exit."""
		require_calendar_test_site()
		with _setting("Accounts Settings", "enable_immutable_ledger", int(on)):
			yield

	def cleanup(self) -> None:
		"""Remove committed fixture rows by prefix and exact fixture company."""
		require_calendar_test_site()
		self.delete_raw_ledger_rows()
		companies = ("in", (self.company, self._peer))
		for doctype in _COMPANY_ROWS:
			if frappe.db.exists("DocType", doctype):
				_delete_rows(doctype, {"company": companies})
		_delete_rows("Item Price", {"price_list": self.price_list, "item_code": self.item})
		# Use an exact string check as SQL LIKE treats the underscores as wildcards.
		namespace = self.prefix + "-"
		for doctype in _PREFIXED_MASTERS:
			if not frappe.db.exists("DocType", doctype):
				continue
			candidates = frappe.get_all(doctype, filters={"name": ("like", namespace + "%")}, pluck="name")
			names = [name for name in candidates if name.startswith(namespace)]
			if names:
				_delete_rows(doctype, {"name": ("in", names)})
		for doctype in _GROUPS:
			name = f"{namespace}{frappe.scrub(doctype)}"
			if frappe.db.exists(doctype, name):
				frappe.delete_doc(doctype, name, delete_permanently=True)
		_delete_rows("Company", {"name": companies})
		for company in (self.company, self._peer):
			frappe.cache().hdel("fiscal_years", company)

	def delete_raw_ledger_rows(self, start=0):
		"""Delete only the named rows inserted by the raw ledger fixture helpers."""
		for doctype, name in reversed(self.created[start:]):
			frappe.db.delete(doctype, {"name": name})
		del self.created[start:]

	def _make_company(self, name: str) -> str:
		"""Let ERPNext create the cost center and supply a small chart for the fixtures."""
		doc = frappe.new_doc(
			"Company",
			company_name=name,
			abbr=name,
			default_currency="INR",
			country="United States",
			enable_perpetual_inventory=0,
			enable_provisional_accounting_for_non_stock_items=0,
		)
		with (
			patch.dict(frappe.flags, {"ignore_chart_of_accounts": True}),
			patch.object(doc, "create_default_departments"),
		):
			return self._insert(doc, name=name).name

	def _make_price_list(self) -> str:
		"""Create a price list without setting the site's defaults."""
		name = f"{self.prefix}-Prices"
		doc = frappe.new_doc("Price List", price_list_name=name, currency="INR", selling=1, buying=1)
		with patch.object(doc, "set_default_if_missing"):
			return self._insert(doc, name=name).name

	def _setup_accounts(self) -> None:
		"""Create the expense, bank and party accounts used by each voucher."""
		self.cost_center = frappe.db.get_value("Company", self.company, "cost_center")
		self.receivable = self._account("Debtors", "Asset", "Receivable")
		self.payable = self._account("Creditors", "Liability", "Payable")
		self.bank = self._account("Bank", "Asset", "Bank")
		cash = self._account("Cash", "Asset", "Cash")
		self.income = self._account("Fixture Sales", "Income")
		self.expense = self._account("Fixture Expense", "Expense")
		self.opening = self._account("Opening", "Equity", "Temporary")
		frappe.db.set_value(
			"Company",
			self.company,
			{
				"default_receivable_account": self.receivable,
				"default_payable_account": self.payable,
				"default_bank_account": self.bank,
				"default_cash_account": cash,
				"default_income_account": self.income,
				"default_expense_account": self.expense,
				"round_off_account": self.expense,
				"write_off_account": self.expense,
				"exchange_gain_loss_account": self.expense,
				"unrealized_exchange_gain_loss_account": self.expense,
			},
		)
		frappe.clear_document_cache("Company", self.company)

	def _account(self, label: str, root: str, account_type: str = "", *, currency: str = "INR") -> str:
		"""Create an account in its company-specific root group."""
		parent = f"{root} - {self.company}"
		if not frappe.db.exists("Account", parent):
			group = frappe.new_doc(
				"Account", account_name=root, root_type=root, company=self.company, is_group=1
			)
			group.flags.ignore_mandatory = True  # a root account has no parent (chart_of_accounts.py:59)
			self._insert(group, name=parent)
		name = f"{label} - {self.company}"
		if not frappe.db.exists("Account", name):
			self._insert(
				frappe.new_doc(
					"Account",
					account_name=label,
					parent_account=parent,
					company=self.company,
					account_type=account_type,
					account_currency=currency,
				),
				name=name,
			)
		return name

	def _make_party(
		self,
		doctype: str,
		label: str,
		*,
		account: str | None = None,
		currency: str = "INR",
	) -> str:
		"""Create a customer or supplier with optional company-specific currency."""
		name = f"{self.prefix}-{label}"
		fields = {
			f"{doctype.lower()}_name": name,
			f"{doctype.lower()}_type": "Company",
			"default_currency": currency,
		}
		if doctype == "Customer":
			fields.update(customer_group=self._groups["Customer Group"], territory=self._groups["Territory"])
		else:
			fields["supplier_group"] = self._groups["Supplier Group"]
		if account:
			fields["accounts"] = [{"company": self.company, "account": account}]
		return self._insert(frappe.new_doc(doctype, **fields), name=name).name

	def _group(self, doctype: str) -> str:
		"""Use a leaf from site setup or add one on a fresh schema."""
		name = frappe.db.get_value(doctype, {"is_group": 0}, "name")
		if name and not name.startswith("_JPC2_"):
			return name
		key = frappe.scrub(doctype)
		name = f"{self.prefix}-{key}"
		root = ensure_group_root(doctype)
		group = frappe.new_doc(doctype, **{f"{key}_name": name, f"parent_{key}": root})
		return self._insert(group, name=name).name

	def _terms_template(self, size: int) -> str:
		"""Create a term template once per size, with a discount on the first term."""
		name = f"{self.prefix}-Template-{size}"
		if frappe.db.exists("Payment Terms Template", name):
			return name
		portion = (Decimal(100) / size).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
		rows = []
		for index in range(size):
			term = f"{self.prefix}-Term-{index + 1}"
			if not frappe.db.exists("Payment Term", term):
				self._insert(frappe.new_doc("Payment Term", payment_term_name=term), name=term)
			rows.append(
				{
					"payment_term": term,
					"due_date_based_on": "Day(s) after invoice date",
					"credit_days": 10 * (index + 1),
					"invoice_portion": portion if index < size - 1 else Decimal(100) - portion * index,
					"discount_type": "Percentage",
					"discount": 10 if index == 0 else 0,
					"discount_validity_based_on": "Day(s) after invoice date",
					"discount_validity": 1,
				}
			)
		return self._insert(
			frappe.new_doc(
				"Payment Terms Template",
				template_name=name,
				allocate_payment_based_on_payment_terms=1,
				terms=rows,
			),
			name=name,
		).name

	def _ensure_fiscal_year(self, posting_date: date) -> None:
		"""Add a company-specific fiscal year if the test site has no matching year."""
		from erpnext.accounts.utils import get_fiscal_years

		matches = get_fiscal_years(posting_date, company=self.company, boolean=True)
		if matches:
			if frappe.db.exists("Fiscal Year", matches[0][0]):
				return
			# A test may have rolled back the year that ERPNext cached in Redis.
			frappe.cache().hdel("fiscal_years", self.company)
			if get_fiscal_years(posting_date, company=self.company, boolean=True):
				return
		year = posting_date.year
		name = f"{self.prefix}-FY-{year}"
		self._insert(
			frappe.new_doc(
				"Fiscal Year",
				year=name,
				year_start_date=date(year, 1, 1),
				year_end_date=date(year, 12, 31),
				companies=[{"company": self.company}],
			),
			name=name,
		)

	def _linked_return(self, invoice: Document, amount: Decimal, update_for_self: bool) -> Document:
		"""Use the appropriate ERPNext mapper to retain the source invoice item link."""
		from erpnext.accounts.doctype.purchase_invoice.purchase_invoice import make_debit_note
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		mapper = make_sales_return if invoice.doctype == "Sales Invoice" else make_debit_note
		note = mapper(invoice.name)
		note.update_outstanding_for_self = int(update_for_self)
		note.set("payment_schedule", [])
		note.items[0].rate = abs(amount)
		note.items[0].price_list_rate = abs(amount)
		note.items[0].discount_percentage = 0
		note.items[0].discount_amount = 0
		self._ensure_fiscal_year(getdate(note.posting_date))
		return self._submit(note)

	def _pos_profile(self) -> tuple[Document, Document]:
		"""Create a profile and a payment mode that only use this company's bank."""
		warehouse_name = self._next_name("Warehouse")
		warehouse = self._insert(
			frappe.new_doc(
				"Warehouse",
				warehouse_name=warehouse_name,
				company=self.company,
			),
			name=warehouse_name,
		)
		mode_name = self._next_name("POS-Bank")
		mode = self._insert(
			frappe.new_doc(
				"Mode of Payment",
				mode_of_payment=mode_name,
				type="Bank",
				accounts=[{"company": self.company, "default_account": self.bank}],
			),
			name=mode_name,
		)
		profile = self._insert(
			frappe.new_doc(
				"POS Profile",
				company=self.company,
				customer=self.customer,
				warehouse=warehouse.name,
				currency="INR",
				cost_center=self.cost_center,
				income_account=self.income,
				expense_account=self.expense,
				selling_price_list=self.price_list,
				write_off_account=self.expense,
				write_off_cost_center=self.cost_center,
				account_for_change_amount=self.bank,
				write_off_limit=1,
				payments=[{"mode_of_payment": mode.name, "default": 1}],
				applicable_for_users=[{"user": frappe.session.user, "default": 0}],
			)
		)
		return mode, profile

	def _open_pos(self, profile: Document, mode: Document) -> Document:
		"""Open a session for the fixture profile and current test user."""
		return self._submit(
			frappe.new_doc(
				"POS Opening Entry",
				company=self.company,
				pos_profile=profile.name,
				user=frappe.session.user,
				posting_date=self.today,
				period_start_date=now_datetime().replace(microsecond=0),
				balance_details=[{"mode_of_payment": mode.name, "opening_amount": 0}],
			)
		)

	def _merge_pos_invoice(self, pos_invoice: Document) -> Document:
		"""Submit the document that performs ERPNext's POS consolidation."""
		merge = frappe.new_doc(
			"POS Invoice Merge Log",
			company=self.company,
			customer=self.customer,
			posting_date=pos_invoice.posting_date,
			posting_time=pos_invoice.posting_time,
			merge_invoices_based_on="Customer",
			pos_invoices=[{"pos_invoice": pos_invoice.name, "customer": self.customer}],
		)
		with self._name_generated_doc("Sales Invoice"):
			self._submit(merge)
		return frappe.get_doc("Sales Invoice", merge.consolidated_invoice)

	def _item_line(self, amount: Decimal, *, opening: bool = False, **fields: Any) -> dict:
		"""Use one non-stock line for invoices, sales orders or POS."""
		return {
			"item_code": self.item,
			"qty": 1,
			"rate": abs(amount),
			"price_list_rate": abs(amount),
			"cost_center": self.cost_center,
			"income_account": self.opening if opening else self.income,
			"expense_account": self.opening if opening else self.expense,
			"uom": self.uom,
			"stock_uom": self.uom,
			"conversion_factor": 1,
			**fields,
		}

	def _party_fields(self, side: str) -> tuple[str, str, str, str]:
		"""Return the party and account fields and values for the requested side."""
		if INVOICE_DOCTYPE[side] == "Sales Invoice":
			return "customer", "debit_to", self.customer, self.receivable
		return "supplier", "credit_to", self.supplier, self.payable

	@staticmethod
	def _side_of(reference: Document) -> str:
		"""Choose the payment side from its invoice or order reference."""
		return "Receivable" if reference.doctype in ("Sales Invoice", "Sales Order") else "Payable"

	def _check_company(self, doc: Document) -> None:
		"""Keep operations on references within this fixture company."""
		if doc.company != self.company:
			raise ValueError("The reference must belong to this fixture company")

	def _next_name(self, label: str) -> str:
		"""Give each voucher its own name inside the prefix."""
		return f"{self.prefix}-{label}-{next(self._serial)}"

	def _insert(self, doc: Document, *, name: str | None = None) -> Document:
		"""Run ERPNext insert hooks with a unique fixture name."""
		return doc.insert(set_name=name or self._next_name(doc.doctype.replace(" ", "-")))

	def _submit(self, doc: Document) -> Document:
		"""Run ERPNext submit hooks and return the stored document."""
		return self._insert(doc).submit().reload()

	@contextmanager
	def _name_generated_doc(self, doctype: str) -> Iterator[None]:
		"""Name a controller-generated voucher inside the fixture namespace."""
		insert = Document.insert

		def named_insert(doc: Document, *args: Any, **kwargs: Any) -> Document:
			if doc.doctype == doctype and doc.company == self.company:
				kwargs.setdefault("set_name", self._next_name(doctype.replace(" ", "-")))
			return insert(doc, *args, **kwargs)

		with patch.object(Document, "insert", named_insert):
			yield


@contextmanager
def _setting(doctype: str, field: str, value: str | int) -> Iterator[None]:
	"""Restore a singleton field even when a voucher operation fails."""
	before = frappe.db.get_single_value(doctype, field)
	frappe.db.set_single_value(doctype, field, value, update_modified=False)
	try:
		yield
	finally:
		frappe.db.set_single_value(doctype, field, before, update_modified=False)


def _delete_rows(doctype: str, filters: dict) -> None:
	"""Delete owned rows and their child tables without making cancel reversals."""
	names = frappe.get_all(doctype, filters=filters, pluck="name")
	if not names:
		return
	owned = {"name": ("in", names)}
	for field in frappe.get_meta(doctype).get_table_fields():
		frappe.db.delete(field.options, {"parenttype": doctype, "parent": owned["name"]})
	frappe.db.delete("Version", {"ref_doctype": doctype, "docname": owned["name"]})
	frappe.db.delete("Comment", {"reference_doctype": doctype, "reference_name": owned["name"]})
	frappe.db.delete(doctype, owned)
	for name in names:
		frappe.clear_document_cache(doctype, name)
