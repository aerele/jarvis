"""Build the invoice rows for the DuckDB totals file."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import NamedTuple

from jarvis.payment_calendar.open_index.open_amounts import TermInput, term_shares


@dataclass(frozen=True)
class DuckHeader:
	"""Invoice dates, base amounts and flags from the invoice reader."""

	side: str
	voucher: str
	posting_date: date
	due_date: date | None
	base_net_total: Decimal
	base_grand_total: Decimal
	base_rounded_total: Decimal
	base_rounding_adjustment: Decimal
	is_opening: bool
	is_return: bool


class DueRow(NamedTuple):
	side: str
	voucher: str
	posting_date: date
	due_date: date | None
	term_idx: int
	n: Decimal
	g: Decimal
	t: Decimal
	is_opening: bool
	is_return: bool


class PostingRow(NamedTuple):
	side: str
	voucher: str
	posting_date: date
	n: Decimal
	g: Decimal
	t: Decimal
	is_opening: bool
	is_return: bool


def invoice_rows(header: DuckHeader, terms: list[TermInput], p: int) -> tuple[list[DueRow], PostingRow]:
	"""Return due shares and the raw posting amounts in table column order."""
	total = (
		header.base_rounded_total
		if header.base_rounding_adjustment and header.base_rounded_total
		else header.base_grand_total
	)
	key = (header.side, header.voucher, header.posting_date)
	amounts = (header.base_net_total, header.base_grand_total, total)
	flags = (header.is_opening, header.is_return)
	posting = PostingRow(*key, *amounts, *flags)

	if header.is_return or not terms:
		due_date = header.posting_date if header.is_return else header.due_date
		return [DueRow(*key, due_date, 0, *amounts, *flags)], posting

	net, grand, total_shares = (term_shares(amount, terms, p) for amount in amounts)
	due = [
		DueRow(*key, term.due_date, term.idx, net[term.idx], grand[term.idx], total_shares[term.idx], *flags)
		for term in terms
	]
	return due, posting
