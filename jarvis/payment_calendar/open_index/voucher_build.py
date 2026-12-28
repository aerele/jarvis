"""Re-read one voucher set and compute its index rows (design 4.2 sources 4-5, 4.3, 4.4; plan T6, A10).

`closure` grows a key set to every voucher whose open amount can change with it. `build` reads the ledger,
runs `open_amounts` and returns the Open Item and Outlier Term rows. Nothing is written: the writer replaces,
for each voucher in `voucher_keys` (and each invoice in `outlier_keys`), the old rows by the new ones.

Reads are bounded by key lists, filter `company`, and run in the caller's (fenced) transaction.
"""

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import NamedTuple

import frappe

from jarvis.payment_calendar.compatibility import source_profile
from jarvis.payment_calendar.open_index import ledger_reads
from jarvis.payment_calendar.open_index.constants import (
	DOCTYPE_OPEN_ITEM,
	INVOICE_DOCTYPE,
	PS_PARENT_CHUNK,
	SIDES,
	VOUCHERS_PER_TXN,
)
from jarvis.payment_calendar.open_index.open_amounts import (
	InvoiceInput,
	OpenRow,
	TermInput,
	VoucherInput,
	VoucherResult,
	invoice_open_items,
	other_open_items,
)
from jarvis.payment_calendar.open_index.window import is_outlier

_ORDER_TYPES = frozenset({"Sales Order", "Purchase Order"})
_PAYROLL_ENTRY = "Payroll Entry"
_INVOICE_TYPES = frozenset(INVOICE_DOCTYPE.values())
_SIDE_OF = {doctype: side for side, doctype in INVOICE_DOCTYPE.items()}
_OPEN_ITEM_TABLE = f"tab{DOCTYPE_OPEN_ITEM}"
_NANO = Decimal("0.000000001")  # Currency columns are decimal(21,9): the hash sees the stored scale


class Closure(NamedTuple):
	"""`batch`: the keys to build now (at most `VOUCHERS_PER_TXN`). `overflow`: the rest, for the next one."""

	batch: list
	overflow: list


@dataclass(frozen=True)
class BuildResult:
	"""What the writer needs to replace the rows of one voucher set.

	- `voucher_keys`: every voucher read. Its old Open Item rows go, `items` come (a voucher may have none).
	- `outlier_keys`: the invoices whose Outlier Term rows are replaced by `outliers`. A side without a window
	  is left out (its rows stay as they are) and named in `window_unknown`.
	- `breaches`: ((voucher_type, voucher_no), reason) of vouchers whose rows are a breach.
	"""

	voucher_keys: tuple
	items: tuple
	outlier_keys: tuple
	outliers: tuple
	breaches: tuple
	window_unknown: tuple


# -- closure ----------------------------------------------------------------------------------


def closure(company: str, build_version: int, keys) -> Closure:
	"""`keys` plus every voucher a change in them can move, repeated to a fixed point.

	Related vouchers are: the invoice a credit note returns against (source 4); the against vouchers of the
	keys' ledger rows of ANY `delinked` value, so a cancelled payment still pulls its old invoice (A10); the
	vouchers their current Open Item rows point to (source 5). Past `VOUCHERS_PER_TXN` a voucher goes to
	`overflow`: it is neither dropped nor expanded here, the caller passes it as a key of the next batch.
	Orders carry no ledger rows of their own and are never built.
	"""
	batch: dict = {}
	overflow: dict = {}
	frontier = _clean(keys)
	while frontier:
		admitted = []
		for key in frontier:
			if key in batch or key in overflow:
				continue
			if len(batch) < VOUCHERS_PER_TXN:
				batch[key] = None
				admitted.append(key)
			else:
				overflow[key] = None
		frontier = _clean(_related(company, build_version, admitted)) if admitted else []
	return Closure(list(batch), list(overflow))


def _related(company, build_version, keys) -> set:
	return (
		_returned_originals(company, keys)
		| _ledger_targets(company, keys)
		| _index_targets(company, build_version, keys)
	)


def _returned_originals(company, keys) -> set:
	related = set()
	for doctype in _INVOICE_TYPES:
		names = [name for voucher_type, name in keys if voucher_type == doctype]
		originals = ledger_reads.returns_against(company, doctype, names).values()
		related.update((doctype, original) for original in originals)
	return related


def _ledger_targets(company, keys) -> set:
	rows = ledger_reads.ple_keys_any_state(company, list(keys))
	return {(row[2], row[3]) for row in rows if row[2] and row[3]}


def _index_targets(company, build_version, keys) -> set:
	wanted = set(keys)
	related = set()
	for chunk in _chunks(list(wanted)):
		rows = frappe.db.sql(
			"SELECT DISTINCT voucher_type, voucher_no, return_against "
			f"FROM `{_OPEN_ITEM_TABLE}` "  # nosemgrep: frappe-sql-format-injection -- constant table name
			"WHERE company = %(company)s AND build_version = %(build_version)s "
			"AND voucher_type IN %(types)s AND voucher_no IN %(nos)s AND IFNULL(return_against, '') != ''",
			{
				"company": company,
				"build_version": build_version,
				"types": tuple({voucher_type for voucher_type, _ in chunk}),
				"nos": tuple({name for _, name in chunk}),
			},
			as_dict=True,
		)
		for row in rows:
			if (row.voucher_type, row.voucher_no) in wanted:
				related.add((row.voucher_type, row.return_against))
	return related


# -- build ------------------------------------------------------------------------------------


def build(company: str, build_version: int, keys, window) -> BuildResult:
	"""Compute the Open Item and Outlier Term rows of `keys`.

	`window` is {side: (lmin, lmax)}; a missing, empty or None side has no window yet (see `window_of`): its
	invoices get no outlier rows and are not in `outlier_keys`.
	"""
	keys = _clean(keys)
	window = window or {}
	open_precision, share_precision = precisions(company)
	results = {}  # key -> VoucherResult
	outliers = []
	outlier_keys = []
	invoice_sides = set()

	for doctype in sorted(_INVOICE_TYPES):
		names = [name for voucher_type, name in keys if voucher_type == doctype]
		if not names:
			continue
		side = _SIDE_OF[doctype]
		invoice_sides.add(side)
		bounds = window.get(side)
		read = _read_invoices(company, doctype, names)
		for name in names:
			if name in read.headers:
				inputs = _invoice_input(company, doctype, name, read, share_precision)
				results[(doctype, name)] = invoice_open_items(inputs, open_precision)
		if bounds:
			outlier_keys.extend((doctype, name) for name in names)
			for name in names:
				outliers.extend(_outlier_rows(company, build_version, side, name, read, bounds))

	others = [key for key in keys if key[0] not in _INVOICE_TYPES]
	for key, voucher_result in _other_results(company, others, open_precision).items():
		results[key] = voucher_result

	items = []
	breaches = []
	for key in sorted(results):
		items.extend(_item(company, build_version, row) for row in results[key].rows)
		if results[key].breach:
			breaches.append((key, results[key].breach))
	return BuildResult(
		voucher_keys=tuple(keys),
		items=tuple(items),
		outlier_keys=tuple(sorted(outlier_keys)),
		outliers=tuple(outliers),
		breaches=tuple(breaches),
		window_unknown=tuple(side for side in SIDES if side in invoice_sides and not window.get(side)),
	)


def window_of(state, *, building: bool = False) -> dict:
	"""{side: (lmin, lmax)} of an Index State row, or {} until its window is set (never L = 0, 4.4)."""
	prefix = "building_" if building else ""
	if not getattr(state, f"{prefix}window_set"):
		return {}
	return {
		side: (
			getattr(state, f"{prefix}lmin_{side.lower()}"),
			getattr(state, f"{prefix}lmax_{side.lower()}"),
		)
		for side in SIDES
	}


def precisions(company: str | None = None) -> tuple[int, int]:
	"""(open precision, share precision) under rule D-1 (K-37, BN-26).

	The open precision is exactly Accounts Receivable's `get_currency_precision() or 2` (v15 and v16): System
	Settings `currency_precision` when set, else the site number-format precision, and 2 when that is 0. It
	never reads the company currency, so a residual AR rounds to zero is not open here either (COR-m6).

	The share precision splits a term amount. It is System Settings `currency_precision` when set (v15 reads
	"0" as unset), else the larger of the site number-format precision and the company currency's
	number-format precision, so a 3-decimal company keeps its third decimal. It is site and company level,
	never per user. Without a company only the site rule applies.
	"""
	from erpnext.accounts.utils import get_currency_precision

	share = _configured_precision()
	if share is None:
		share = _format_precision(frappe.db.get_default("number_format"))
		if company:
			currency = frappe.db.get_value("Company", company, "default_currency", cache=True)
			currency_format = currency and frappe.db.get_value(
				"Currency", currency, "number_format", cache=True
			)
			if currency_format:
				share = max(share, _format_precision(currency_format))
	return get_currency_precision() or 2, share


def _configured_precision() -> int | None:
	"""System Settings `currency_precision` as Frappe reads it, None when unset (v15: "0" is unset too)."""
	try:
		from frappe.utils.data import get_currency_precision  # v16: None when unset
	except ImportError:
		return frappe.cint(frappe.db.get_default("currency_precision")) or None  # v15 `get_field_precision`
	return get_currency_precision()


def _format_precision(number_format: str | None) -> int:
	"""Decimals of a number-format string; an unknown or empty one reads as "#,###.##" (2), as Frappe does."""
	try:
		from frappe.utils.number_format import NUMBER_FORMAT_MAP as formats  # v16
	except ImportError:
		from frappe.utils.data import number_format_info as formats  # v15
	return formats.get(number_format or "#,###.##", (".", ",", 2))[2]


# -- invoices ---------------------------------------------------------------------------------


@dataclass
class _InvoiceReads:
	headers: dict
	schedules: dict
	returns: dict  # {credit note: original}, for the originals read
	ple: dict  # {voucher name: ledger rows against it}, originals and credit notes alike
	company_currency: str


def _read_invoices(company, doctype, names) -> _InvoiceReads:
	headers = ledger_reads.invoice_headers(company, doctype, names)
	live = [name for name in names if name in headers]
	returns = ledger_reads.returns_against(company, doctype, live, by="original") if live else {}
	# AR folds the rows against a credit note onto its original: they are read with the original.
	ple = ledger_reads.ple_for_invoices(company, _SIDE_OF[doctype], [*live, *returns]) if live else {}
	return _InvoiceReads(
		headers=headers,
		schedules=ledger_reads.schedules(company, doctype, live) if live else {},
		returns=returns,
		ple=ple,
		company_currency=frappe.get_cached_value("Company", company, "default_currency"),
	)


def _invoice_input(company, doctype, name, read: _InvoiceReads, share_precision) -> InvoiceInput:
	header = read.headers[name]
	notes = sorted(note for note, original in read.returns.items() if original == name)
	rows = [*read.ple.get(name, ()), *(row for note in notes for row in read.ple.get(note, ()))]
	return InvoiceInput(
		voucher_type=doctype,
		voucher_no=name,
		side=_SIDE_OF[doctype],
		posting_date=header.posting_date,
		ple_rows=tuple(rows),
		due_date=header.due_date,
		is_opening=header.is_opening == "Yes",
		base_grand_total=header.base_grand_total,
		base_rounded_total=header.base_rounded_total,
		base_rounding_adjustment=header.base_rounding_adjustment,
		base_write_off_amount=header.base_write_off_amount,
		total_advance=header.total_advance,
		conversion_rate=header.conversion_rate,
		company_currency=read.company_currency,
		terms=tuple(
			TermInput(
				idx=term.idx,
				due_date=term.due_date,
				base_payment_amount=term.base_payment_amount,
				paid_amount=term.paid_amount,
				base_paid_amount=term.base_paid_amount,
				discounted_amount=term.discounted_amount,
				invoice_portion=term.invoice_portion,
			)
			for term in read.schedules.get(name, ())
		),
		is_return=bool(header.is_return),
		return_against=header.return_against or None,
		update_outstanding_for_self=bool(header.update_outstanding_for_self),
		return_entries={note: name for note in notes},
		share_precision=share_precision,
	)


def writes_ledger(header, company) -> bool:
	"""K-44: the exact ERPNext rule for an invoice that writes party-ledger rows (public: delta and rebuild use it)."""
	rounded = header.rounding_adjustment != 0 and header.rounded_total != 0
	total = header.rounded_total if rounded else header.grand_total
	internal_within_company = bool(header.is_internal) and (header.represents_company or "") == company
	return total != 0 and not internal_within_company


def _outlier_rows(company, build_version, side, name, read: _InvoiceReads, bounds) -> list:
	"""Terms of one K-44 invoice whose lag (due date - posting date, in days) is outside the window."""
	header = read.headers.get(name)
	if header is None or not writes_ledger(header, company):
		return []
	lmin, lmax = bounds
	rows = []
	for idx, due_date in _terms(header, read.schedules.get(name, ())):
		if is_outlier((due_date - header.posting_date).days, lmin, lmax):
			rows.append(
				{
					"name": _sha1(company, build_version, side, name, idx),
					"company": company,
					"build_version": build_version,
					"side": side,
					"invoice": name,
					"term_idx": idx,
					"due_date": due_date,
					"posting_date": header.posting_date,
				}
			)
	return rows


def _terms(header, schedule) -> list[tuple[int, date]]:
	"""(idx, due date) per term. No schedule: one term 0, on the due date (posting date for a return)."""
	if schedule:
		return [(term.idx, term.due_date) for term in schedule if term.due_date]
	return [(0, header.posting_date if header.is_return else (header.due_date or header.posting_date))]


# -- other vouchers ---------------------------------------------------------------------------


def _other_results(company, keys, precision) -> dict:
	if not keys:
		return {}
	# BN-1: the open part of a voucher is the ledger rows AGAINST it, as the report groups them.
	against = ledger_reads.ple_for_vouchers(company, keys, by="against")
	written = ledger_reads.ple_for_vouchers(company, keys)
	absent = _targets_without_rows(company, written)
	netted = _netted_targets(company, keys, absent)
	journals = _journal_facts(company, _names(keys, "Journal Entry"))
	order_refs = _payment_order_refs(company, _names(keys, "Payment Entry"))

	results = {}
	for key in keys:
		own = []
		for row in written.get(key, ()):
			if _target(row) == key or row.against_voucher_type in _ORDER_TYPES:
				own.append(row)
			elif _target(row) is None:
				own.append(_stand_alone(row, key))
			elif _target(row) in netted:
				continue  # settled on the target's own row, below
			elif _target(row) in absent:
				own.append(_stand_alone(row, key))
		others = [row for row in against.get(key, ()) if (row.voucher_type, row.voucher_no) != key]
		if key in netted:
			own, others = [_as_target_row(row, key) for row in others], []
		rows = [*own, *others]
		journal = journals.get(key[1]) if key[0] == "Journal Entry" else None
		if journal:
			_tag_journal_rows(own, journal["accounts"])
		elif key[0] == "Payment Entry":
			_tag_order_rows(own, order_refs.get(key[1], ()))
		voucher_results = []
		for side in SIDES:
			side_rows = [row for row in rows if row.account_type == side]
			own_rows = [row for row in own if row.account_type == side]
			if not own_rows:
				continue
			voucher = VoucherInput(
				voucher_type=key[0],
				voucher_no=key[1],
				side=side,
				posting_date=min(row.posting_date for row in own_rows),
				ple_rows=tuple(side_rows),
				is_opening=bool(journal and journal["is_opening"] == "Yes"),
				je_voucher_type=journal["voucher_type"] if journal else None,
			)
			voucher_results.append(other_open_items(voucher, precision))
		if voucher_results:
			results[key] = _merge(voucher_results)
	return results


def _target(row) -> tuple[str, str] | None:
	"""The voucher the row settles; None when it has no against type or no against no (it counts on its writer)."""
	return ledger_reads.against_target(row.against_voucher_type, row.against_voucher_no)


def _targets_without_rows(company, written) -> set:
	"""Against vouchers no ledger row has as its own voucher: an Exchange Rate Revaluation, a Payroll Entry.

	The report finds no balance row for such a target and keeps the row on the voucher that wrote it (AR
	`get_voucher_balance`). Invoices and orders are not asked: an invoice has rows, an order never does and
	its rows keep their order target (advance).
	"""
	candidates = {
		_target(row)
		for rows in written.values()
		for row in rows
		if _target(row) not in (None, (row.voucher_type, row.voucher_no))
		and row.against_voucher_type not in _INVOICE_TYPES | _ORDER_TYPES
	}
	if not candidates:
		return set()
	found = ledger_reads.ple_keys_any_state(company, list(candidates))
	return candidates - {(voucher_type, name) for voucher_type, name, *_ in found}


def _netted_targets(company, keys, absent) -> set:
	"""The Payroll Entry targets that the report gives a balance row of their own (ERPNext 16 only).

	`get_voucher_balance` (v16 accounts_receivable.py:254-294; the payable report is the same class) takes a
	row against a target that has no balance row of its own and, for `against_voucher_type == "Payroll Entry"`
	whatever the filters, builds that row for the target and sums every such row into it: the accrual journal
	(positive) and the bank entry that pays it (negative) net to the entry's open amount, usually zero. The
	rows no longer count on the voucher that wrote them. The v15 body has no such arm (v15
	accounts_receivable.py:249-288): there the rows stay on their writer. The other two arms, `Employee
	Advance` and `Exchange Rate Revaluation`, are off under the fixed filters of the engine
	(`handle_employee_advances` unset, `for_revaluation_journals` 0), so those targets stay stand-alone (BN-20).

	The result holds every Payroll Entry that has no ledger row of its own, in any `delinked` state, among the
	`keys` and the targets of their rows. A journal row that points at one is skipped even when the entry is
	not in the batch (the closure always adds it, and its row comes from the entry's key).
	"""
	asked = {key for key in keys if key[0] == _PAYROLL_ENTRY}
	candidates = asked | {target for target in absent if target[0] == _PAYROLL_ENTRY}
	if not candidates or source_profile().major != "16":
		return set()
	unknown = list(asked - absent)  # `absent` already holds the ones a journal row of the batch pointed at
	owned = {
		(voucher_type, name) for voucher_type, name, *_ in ledger_reads.ple_keys_any_state(company, unknown)
	}
	return candidates - owned


def _as_target_row(row, key):
	"""A copy of a row against `key` that counts as written by it: the target's own balance row."""
	row = frappe._dict(row)
	row.voucher_type, row.voucher_no = key
	return row


def _stand_alone(row, key):
	"""A copy of `row` that counts on the voucher that wrote it."""
	row = frappe._dict(row)
	row.against_voucher_type, row.against_voucher_no = key
	return row


def _merge(results) -> VoucherResult:
	rows = tuple(row for result in results for row in result.rows)
	return VoucherResult(rows, next((result.breach for result in results if result.breach), None))


def _journal_facts(company, names) -> dict:
	"""{name: {voucher_type, is_opening, accounts: [account rows with their order reference and flag]}}."""
	facts: dict = {}
	for chunk in _chunks(names):
		rows = frappe.db.sql(
			"SELECT je.name, je.voucher_type, je.is_opening, jea.account, jea.party_type, jea.party, "
			"jea.reference_type, jea.reference_name, jea.is_advance, "
			"CAST(jea.debit_in_account_currency AS CHAR) AS debit, "
			"CAST(jea.credit_in_account_currency AS CHAR) AS credit "
			"FROM `tabJournal Entry` je LEFT JOIN `tabJournal Entry Account` jea "
			"ON jea.parent = je.name AND jea.parenttype = 'Journal Entry' "
			"WHERE je.name IN %(names)s AND je.company = %(company)s AND je.docstatus = 1",
			{"names": tuple(chunk), "company": company},
			as_dict=True,
		)
		for row in rows:
			fact = facts.setdefault(
				row.name, {"voucher_type": row.voucher_type, "is_opening": row.is_opening, "accounts": []}
			)
			if row.account:
				fact["accounts"].append(row)
	return facts


def _payment_order_refs(company, names) -> dict:
	"""{payment: [allocated amount in account currency]} of its references to Sales and Purchase Orders."""
	refs = defaultdict(list)
	for chunk in _chunks(names):
		rows = frappe.db.sql(
			"SELECT per.parent, CAST(per.allocated_amount AS CHAR) AS allocated, per.reference_doctype, "
			"per.reference_name "
			"FROM `tabPayment Entry Reference` per JOIN `tabPayment Entry` pe ON pe.name = per.parent "
			"WHERE per.parenttype = 'Payment Entry' AND per.parent IN %(names)s AND pe.company = %(company)s "
			"AND pe.docstatus = 1 AND per.reference_doctype IN %(orders)s",
			{"names": tuple(chunk), "company": company, "orders": tuple(_ORDER_TYPES)},
			as_dict=True,
		)
		for row in rows:
			refs[row.parent].append((Decimal(row.allocated), row.reference_doctype, row.reference_name))
	return refs


def _tag_order_rows(own, refs) -> None:
	"""v16 books an advance row against the payment itself: point each order reference's row at its order."""
	tagged: set = set()
	for allocated, order_type, order_name in refs:
		row = _untagged(own, tagged, abs(allocated))
		if row is not None:
			row["against_voucher_type"], row["against_voucher_no"] = order_type, order_name


def _tag_journal_rows(own, accounts) -> None:
	"""Carry a journal row's order reference and `is_advance` flag onto its ledger row (same amount)."""
	tagged: set = set()
	for account in accounts:
		order = account.reference_type in _ORDER_TYPES
		if not (order or account.is_advance == "Yes"):
			continue
		amount = abs(Decimal(account.debit or 0) - Decimal(account.credit or 0))
		row = _untagged(own, tagged, amount, (account.account, account.party_type, account.party))
		if row is None:
			continue
		if order:
			row["against_voucher_type"] = account.reference_type
			row["against_voucher_no"] = account.reference_name
		if account.is_advance == "Yes":
			row["is_advance"] = "Yes"


def _untagged(own, tagged, amount, party_key=None):
	"""The first own ledger row of that account-currency amount (and party) not yet tagged."""
	for row in own:
		if row.name in tagged or abs(row.amount_in_account_currency) != amount:
			continue
		if party_key and (row.account, row.party_type, row.party) != party_key:
			continue
		tagged.add(row.name)
		return row
	return None


# -- rows -------------------------------------------------------------------------------------


def _item(company, build_version, row: OpenRow) -> dict:
	item = {
		"company": company,
		"build_version": build_version,
		"side": row.side,
		"voucher_type": row.voucher_type,
		"voucher_no": row.voucher_no,
		"account": row.account,
		"party_type": row.party_type,
		"party": row.party,
		"term_idx": row.term_idx,
		"due_date": row.due_date,
		"posting_date": row.posting_date,
		"kind": row.kind,
		"adjustment_kind": row.adjustment_kind,
		"amount_company": row.amount_company,
		"open_company": row.open_company,
		"open_account": row.open_account,
		"account_currency": row.account_currency,
		"amount_account": row.amount_account,
		"is_opening": int(row.is_opening),
		"return_against": row.return_against or None,
	}
	item["name"] = _sha1(
		company,
		build_version,
		row.voucher_type,
		row.voucher_no,
		row.account,
		row.party_type,
		row.party,
		row.term_idx,
		row.kind,
		row.adjustment_kind or "",
	)
	item["row_hash"] = _sha1(
		*(
			_text(item[field])
			for field in (
				"side",
				"due_date",
				"posting_date",
				"amount_company",
				"open_company",
				"open_account",
				"account_currency",
				"amount_account",
				"is_opening",
				"return_against",
			)
		)
	)
	return item


def _text(value) -> str:
	if isinstance(value, Decimal):
		return format(value.quantize(_NANO), "f")
	return "" if value is None else str(value)


def _sha1(*parts) -> str:
	return hashlib.sha1("\0".join(str(part) for part in parts).encode()).hexdigest()


def _clean(keys) -> list:
	"""Distinct, sorted (voucher_type, voucher_no) keys, without orders."""
	return sorted({(vtype, name) for vtype, name in keys if vtype and name and vtype not in _ORDER_TYPES})


def _names(keys, voucher_type) -> list:
	return [name for key_type, name in keys if key_type == voucher_type]


def _chunks(items):
	items = list(dict.fromkeys(items))
	for start in range(0, len(items), PS_PARENT_CHUNK):
		yield items[start : start + PS_PARENT_CHUNK]
