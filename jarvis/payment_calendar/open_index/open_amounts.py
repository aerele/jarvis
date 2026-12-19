"""Build open-index rows from signed payment ledger amounts and payment schedules."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import TypedDict

from .constants import ADJUSTMENT_KINDS, INVOICE_DOCTYPE, KINDS

_TERM, _DUE, _ADJUSTMENT, _BREACH = KINDS
_ADVANCE, _UNALLOCATED_PAYMENT, _RETURN, _SURPLUS, _EXCHANGE, _JOURNAL, _OTHER = ADJUSTMENT_KINDS
_ZERO = Decimal(0)
_ONE = Decimal(1)
_ORDER_TYPES = {"Sales Order", "Purchase Order"}
_EXCHANGE_TYPES = {"Exchange Rate Revaluation", "Exchange Gain Or Loss"}
_PAYMENT_TYPES = {"Payment Entry", "Journal Entry"}


class _LedgerAmounts(TypedDict):
	"""Signed Decimal PLE values and their voucher and party keys."""

	voucher_type: str
	voucher_no: str
	account: str
	account_currency: str
	party_type: str
	party: str
	amount: Decimal
	amount_in_account_currency: Decimal


class _LedgerEntry(_LedgerAmounts, total=False):
	"""Optional PLE fields and facts from the matching Journal Entry Account."""

	against_voucher_type: str | None
	against_voucher_no: str | None
	due_date: date | None
	delinked: bool
	is_advance: str


@dataclass(frozen=True)
class TermInput:
	"""One Payment Schedule row, with billing and company amounts kept separate."""

	idx: int
	due_date: date | None
	base_payment_amount: Decimal
	paid_amount: Decimal = _ZERO
	base_paid_amount: Decimal | None = None
	discounted_amount: Decimal = _ZERO
	invoice_portion: Decimal = _ZERO


@dataclass(frozen=True)
class VoucherInput:
	"""One voucher on one company and side.

	Pass its PLE rows and incoming allocations, including the voucher's own rows.
	Amounts already have the PLE sign (positive is due on both sides).
	"""

	voucher_type: str
	voucher_no: str
	side: str
	posting_date: date
	ple_rows: Sequence[_LedgerEntry] = ()
	due_date: date | None = None
	is_opening: bool = False
	je_voucher_type: str | None = None


@dataclass(frozen=True)
class InvoiceInput(VoucherInput):
	"""An invoice with its schedules and the AR return-to-original map for its doctype.

	Pass the company currency to convert total_advance only for a foreign party account.
	Share precision can differ from AR's open precision.
	"""

	base_grand_total: Decimal = _ZERO
	base_rounded_total: Decimal = _ZERO
	base_rounding_adjustment: Decimal = _ZERO
	base_write_off_amount: Decimal = _ZERO
	total_advance: Decimal = _ZERO
	conversion_rate: Decimal = _ONE
	company_currency: str | None = None
	terms: Sequence[TermInput] = ()
	is_return: bool = False
	return_against: str | None = None
	update_outstanding_for_self: bool = False
	return_entries: Mapping[str, str] = field(default_factory=dict)
	share_precision: int | None = None


@dataclass(frozen=True)
class OpenRow:
	"""Computed fields of an Open Item before the caller adds company and build metadata."""

	side: str
	voucher_type: str
	voucher_no: str
	account: str
	party_type: str
	party: str
	account_currency: str
	posting_date: date
	due_date: date | None
	term_idx: int
	kind: str
	amount_company: Decimal
	amount_account: Decimal
	open_company: Decimal
	open_account: Decimal
	adjustment_kind: str | None = None
	is_opening: bool = False
	return_against: str | None = None


@dataclass(frozen=True)
class VoucherResult:
	"""Open rows and an optional reason to report a breach."""

	rows: tuple[OpenRow, ...]
	breach: str | None = None


def invoice_open_items(inv: InvoiceInput, precision: int) -> VoucherResult:
	"""Build the open terms and adjustments using the invoice's PLE balances."""
	total = (
		inv.base_rounded_total
		if inv.base_rounding_adjustment and inv.base_rounded_total
		else inv.base_grand_total
	)
	if not total:
		return VoucherResult(())

	open_groups = []
	for entries in _voucher_groups(inv, _return_targets(inv)).values():
		balance = _entry_totals(entries, precision)
		if is_open(*balance):
			open_groups.append((entries, balance))
	if not open_groups:
		return VoucherResult(())

	terms = sorted(inv.terms, key=lambda term: (-term.paid_amount, term.due_date or date.min, term.idx))
	share_precision = precision if inv.share_precision is None else inv.share_precision
	shares = term_shares(total, terms, share_precision)

	rows = []
	breach = None
	for entries, balance in open_groups:
		group = _InvoiceBalance(inv, entries, balance, precision).rows(total, terms, shares)
		rows.extend(group.rows)
		breach = group.breach or breach

	# F-7: a term may exceed its share by the negative basis residual, which is a surplus row of the voucher.
	net_open = sum((row.open_company for row in rows if _is_term_or_residual(row)), _ZERO)
	if not inv.is_return and net_open > total:
		row = replace(
			rows[0],
			kind=_BREACH,
			term_idx=0,
			due_date=None,
			amount_company=total,
			open_company=_ZERO,
			open_account=_ZERO,
			adjustment_kind=None,
		)
		return VoucherResult((row,), "open_gt_total")
	return VoucherResult(tuple(rows), breach)


def other_open_items(v: VoucherInput, precision: int) -> VoucherResult:
	"""Build dated dues and adjustments for a non-invoice voucher's own open part."""
	if v.voucher_type in INVOICE_DOCTYPE.values():
		return VoucherResult(())

	exchange = v.voucher_type == "Journal Entry" and v.je_voucher_type in _EXCHANGE_TYPES
	rows = []
	for entries in _voucher_groups(v, {}).values():
		company, account = _entry_totals(entries, precision)
		if not is_open(company, account, exchange=exchange):
			continue
		own = [entry for entry in entries if _origin(entry) == (v.voucher_type, v.voucher_no)]
		if not own:
			continue  # Only other vouchers' entries reach this party: no own row to date or to name the source.
		if company > 0 and not exchange:
			amount_company, amount_account = _entry_totals(own, precision)
			due_date = _voucher_due_date(own) or v.posting_date
			rows.append(
				_make_row(
					v, own[0], _DUE, amount_company, amount_account, company, account, due_date=due_date
				)
			)
		else:
			rows.extend(_other_adjustments(v, own, company, account, precision, exchange))
	return VoucherResult(tuple(rows))


def term_shares(total: Decimal, terms: Sequence[TermInput], p: int) -> dict[int, Decimal]:
	"""Split a full amount half-up and give the remainder to the highest idx."""
	if not terms:
		return {}

	with localcontext() as context:
		context.prec = 64  # Keep the product of the source DECIMAL amounts before division.
		context.rounding = ROUND_HALF_UP
		weights = {term.idx: term.base_payment_amount for term in terms}
		denominator = sum(weights.values(), _ZERO)
		if not denominator:
			weights = {term.idx: term.invoice_portion for term in terms}
			denominator = sum(weights.values(), _ZERO)

		last = max(weights)
		shares = {
			idx: round_amount(total * weight / denominator, p) if denominator else _ZERO
			for idx, weight in weights.items()
			if idx != last
		}
		shares[last] = total - sum(shares.values(), _ZERO)
		return shares


class _InvoiceBalance:
	"""AR ledger pools for a single invoice account and party."""

	def __init__(
		self,
		inv: InvoiceInput,
		entries: Sequence[_LedgerEntry],
		balance: tuple[Decimal, Decimal],
		precision: int,
	) -> None:
		"""Collect the invoice basis and settlement pools for the confirmed open balance."""
		self.inv = inv
		self.entry = entries[0]
		self.precision = precision
		self.company, self.account = balance
		self.invoiced = _ZERO
		self.invoiced_account = _ZERO
		self.paid = _ZERO
		self.credit = _ZERO

		key = (inv.voucher_type, inv.voucher_no)
		for entry in entries:
			amount = entry["amount"]
			source = _origin(entry)
			if amount > 0 and not (source[0] in _PAYMENT_TYPES and source != _against(entry)):
				self.invoiced += amount
				self.invoiced_account += entry["amount_in_account_currency"]
			elif (
				amount <= 0
				and source[0] in INVOICE_DOCTYPE.values()
				and (source != key or source != _against(entry) or inv.is_return)
			):
				self.credit -= amount
			else:
				self.paid -= amount
		if inv.is_return:
			self.invoiced_account = sum(
				(entry["amount_in_account_currency"] for entry in entries if _origin(entry) == key), _ZERO
			)

	def rows(
		self,
		total: Decimal,
		terms: Sequence[TermInput],
		shares: Mapping[int, Decimal],
	) -> VoucherResult:
		"""Split the account balance and check that all indexed rows preserve it."""
		inv = self.inv
		if inv.is_return:
			row = self._row(_ADJUSTMENT, total, self.company, self.account, adjustment_kind=_RETURN)
			return VoucherResult((row,))
		if not terms:
			if self.company < 0:
				return VoucherResult((self._surplus(self.company, self.account),))
			return VoucherResult(
				(self._row(_TERM, total, self.company, self.account, due_date=inv.due_date),)
			)

		opens, surplus = self._allocate(terms)
		company = _rounded_parts([*opens, surplus], self.precision)
		with localcontext() as context:
			context.prec = 64
			context.rounding = ROUND_HALF_UP
			account = [
				round_amount(amount * self.account / self.company, self.precision) for amount in company
			]

		last = next((index for index in reversed(range(len(terms))) if company[index] > 0), len(terms))
		account[last] += self.account - sum(account, _ZERO)
		rows = [
			self._row(_TERM, shares[term.idx], company[index], account[index], term.idx, term.due_date)
			for index, term in enumerate(terms)
			if company[index] > 0
		]
		if company[-1] or account[-1]:
			rows.append(self._surplus(company[-1], account[-1]))
		if (
			sum((row.open_company for row in rows), _ZERO) != self.company
			or sum((row.open_account for row in rows), _ZERO) != self.account
		):
			return VoucherResult((self._row(_TERM, total, self.company, self.account),), "invariant")
		return VoucherResult(tuple(rows))

	def _allocate(self, terms: Sequence[TermInput]) -> tuple[list[Decimal], Decimal]:
		"""Apply schedule settlements, then spread the other pools in AR order."""
		advance = self.inv.total_advance
		if self.inv.company_currency != self.entry["account_currency"]:
			advance *= self.inv.conversion_rate
		removed = advance + self.inv.base_write_off_amount
		paid = self.paid - removed
		credit = self.credit
		opens, scheduled, paid = _schedule_settlements(terms, paid, self.inv.conversion_rate)
		extra_open = max(_ZERO, -paid)
		paid = max(_ZERO, paid)

		for index, open_amount in enumerate(opens):
			payment = min(paid, open_amount) if open_amount > 0 and not scheduled[index] else _ZERO
			credit_note = min(credit, max(_ZERO, open_amount - payment))
			paid -= payment
			credit -= credit_note
			opens[index] -= payment + credit_note

		residual = self.invoiced - removed - sum((term.base_payment_amount for term in terms), _ZERO)
		opens[-1] += max(_ZERO, residual) + extra_open
		return opens, min(_ZERO, residual) - paid - credit

	def _row(
		self,
		kind: str,
		amount: Decimal,
		company: Decimal,
		account: Decimal,
		term_idx: int = 0,
		due_date: date | None = None,
		adjustment_kind: str | None = None,
	) -> OpenRow:
		"""Build an invoice row with the full account amount from the PLE."""
		return _make_row(
			self.inv,
			self.entry,
			kind,
			amount,
			self.invoiced_account,
			company,
			account,
			term_idx=term_idx,
			due_date=due_date,
			adjustment_kind=adjustment_kind,
			return_against=self.inv.return_against,
		)

	def _surplus(self, company: Decimal, account: Decimal) -> OpenRow:
		"""Put overpayments and negative basis residuals into Adjustments."""
		return _make_row(
			self.inv, self.entry, _ADJUSTMENT, company, account, company, account, adjustment_kind=_SURPLUS
		)


def _is_term_or_residual(row: OpenRow) -> bool:
	"""Tell a term row or a negative surplus row (the basis residual) from the other rows."""
	surplus = row.kind == _ADJUSTMENT and row.adjustment_kind == _SURPLUS
	return row.kind == _TERM or (surplus and row.open_company < 0)


def _return_targets(inv: InvoiceInput) -> Mapping[str, str]:
	"""Include this return in the map only when ERPNext folds its outstanding."""
	if inv.is_return and inv.return_against and not inv.update_outstanding_for_self:
		return {**inv.return_entries, inv.voucher_no: inv.return_against}
	return inv.return_entries


def _voucher_groups(
	voucher: VoucherInput,
	return_entries: Mapping[str, str],
) -> dict[tuple[str, str, str], list[_LedgerEntry]]:
	"""Collect active entries applied to the voucher by account and party."""
	key = (voucher.voucher_type, voucher.voucher_no)
	active = [entry for entry in voucher.ple_rows if not entry.get("delinked")]
	own = {_party_key(entry) for entry in active if _origin(entry) == key}
	groups: dict[tuple[str, str, str], list[_LedgerEntry]] = {}
	for entry in active:
		party = _party_key(entry)
		if party not in own:
			continue
		target = _against(entry)
		if target[0] == key[0]:
			target = (target[0], return_entries.get(target[1]) or target[1])
		if target == key or (target[0] in _ORDER_TYPES and _origin(entry) == key):
			groups.setdefault(party, []).append(entry)
	return groups


def _other_adjustments(
	voucher: VoucherInput,
	own: Sequence[_LedgerEntry],
	company: Decimal,
	account: Decimal,
	precision: int,
	exchange: bool,
) -> list[OpenRow]:
	"""Use the open order and JE advance amounts when classifying adjustments."""
	if exchange:
		kind = _EXCHANGE
	elif voucher.voucher_type == "Payment Entry":
		kind = _UNALLOCATED_PAYMENT
	elif voucher.voucher_type == "Journal Entry":
		kind = _JOURNAL
	else:
		kind = _OTHER

	rows = []
	if kind in (_UNALLOCATED_PAYMENT, _JOURNAL):
		advances = [
			entry
			for entry in own
			if _against(entry)[0] in _ORDER_TYPES or (kind == _JOURNAL and entry.get("is_advance") == "Yes")
		]
		if advances:
			advance_company, advance_account = _entry_totals(advances, precision)
			advance_company = max(company, min(_ZERO, advance_company))
			if advance_company:
				if advance_company == company:
					advance_account = account
				else:
					advance_account = min(abs(account), abs(advance_account)).copy_sign(account)
				rows.append(
					_make_row(
						voucher,
						advances[0],
						_ADJUSTMENT,
						advance_company,
						advance_account,
						advance_company,
						advance_account,
						adjustment_kind=_ADVANCE,
					)
				)
				company -= advance_company
				account -= advance_account
	if company or account:
		rows.append(
			_make_row(voucher, own[0], _ADJUSTMENT, company, account, company, account, adjustment_kind=kind)
		)
	return rows


def _schedule_settlements(
	terms: Sequence[TermInput],
	paid: Decimal,
	rate: Decimal,
) -> tuple[list[Decimal], list[Decimal], Decimal]:
	"""Limit stale paid and discount amounts to the term basis and live pool."""
	opens = []
	scheduled = []
	for term in terms:
		base_paid = term.base_paid_amount if term.base_paid_amount is not None else term.paid_amount * rate
		amount = min(
			max(_ZERO, term.base_payment_amount),
			max(_ZERO, base_paid + term.discounted_amount * rate),
			max(_ZERO, paid),
		)
		paid -= amount
		scheduled.append(amount)
		opens.append(term.base_payment_amount - amount)
	return opens, scheduled, paid


def _rounded_parts(amounts: Sequence[Decimal], precision: int) -> list[Decimal]:
	"""Round company amounts, keeping the sum at voucher precision."""
	rounded = [round_amount(amount, precision) for amount in amounts]
	remainder = round_amount(sum(amounts, _ZERO), precision) - sum(rounded, _ZERO)
	for index in reversed(range(len(amounts) - 1)):
		if amounts[index] > 0:
			if rounded[index] + remainder >= 0:
				rounded[index] += remainder
				return rounded
			remainder += rounded[index]
			rounded[index] = _ZERO
	rounded[-1] += remainder
	return rounded


def _entry_totals(entries: Sequence[_LedgerEntry], precision: int) -> tuple[Decimal, Decimal]:
	"""Round the two signed PLE sums once, before the open test."""
	return (
		round_amount(sum((entry["amount"] for entry in entries), _ZERO), precision),
		round_amount(sum((entry["amount_in_account_currency"] for entry in entries), _ZERO), precision),
	)


def is_open(company: Decimal, account: Decimal, *, exchange: bool = False) -> bool:
	"""At report precision, one nonzero unit is enough in each required currency."""
	return bool(company and (account or exchange))


def round_amount(amount: Decimal, precision: int) -> Decimal:
	"""Round money to the stated precision without consulting System Settings."""
	return amount.quantize(_ONE.scaleb(-precision), rounding=ROUND_HALF_UP)


def _voucher_due_date(entries: Sequence[_LedgerEntry]) -> date | None:
	"""Take the earliest due date from the originating PLE rows."""
	return min((entry["due_date"] for entry in entries if entry.get("due_date")), default=None)


def _party_key(entry: _LedgerEntry) -> tuple[str, str, str]:
	"""Identify one account and party balance."""
	return entry["account"], entry["party_type"], entry["party"]


def _origin(entry: _LedgerEntry) -> tuple[str, str]:
	"""Identify the source voucher of a PLE row."""
	return entry["voucher_type"], entry["voucher_no"]


def _against(entry: _LedgerEntry) -> tuple[str, str]:
	"""Identify the voucher against which the PLE row was posted."""
	return entry.get("against_voucher_type") or entry["voucher_type"], entry.get(
		"against_voucher_no"
	) or entry["voucher_no"]


def _make_row(
	voucher: VoucherInput,
	source: _LedgerEntry,
	kind: str,
	amount_company: Decimal,
	amount_account: Decimal,
	company: Decimal,
	account: Decimal,
	*,
	term_idx: int = 0,
	due_date: date | None = None,
	adjustment_kind: str | None = None,
	return_against: str | None = None,
) -> OpenRow:
	"""Build the common metadata and amount fields of an indexed row."""
	return OpenRow(
		side=voucher.side,
		voucher_type=voucher.voucher_type,
		voucher_no=voucher.voucher_no,
		account=source["account"],
		party_type=source["party_type"],
		party=source["party"],
		account_currency=source["account_currency"],
		posting_date=voucher.posting_date,
		due_date=due_date,
		term_idx=term_idx,
		kind=kind,
		amount_company=amount_company,
		amount_account=amount_account,
		open_company=company,
		open_account=account,
		adjustment_kind=adjustment_kind,
		is_opening=voucher.is_opening,
		return_against=return_against,
	)
