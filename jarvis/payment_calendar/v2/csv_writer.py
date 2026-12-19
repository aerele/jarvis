"""Serialize payment calendar rows as CSV bytes."""

import re
from codecs import BOM_UTF8
from decimal import ROUND_HALF_UP, Decimal
from io import BytesIO

from frappe import N_, _


class _HeaderRow(tuple):
	"""Column labels to translate in the export language."""


_VOUCHER_HEADERS = (N_("Voucher No"), N_("Voucher Type"))
_AMOUNT_HEADERS = (
	N_("Net Total"),
	N_("Taxes and Charges"),
	N_("Total Amount"),
	N_("Outstanding Amount"),
	N_("Currency"),
)
_TERM_HEADERS = (*_VOUCHER_HEADERS, N_("Term"), N_("Party"))
_DUE_HEADERS = _HeaderRow((*_TERM_HEADERS, N_("Due Date"), *_AMOUNT_HEADERS))
HEADERS = {
	"due": _DUE_HEADERS,
	"overdue_and_today": _DUE_HEADERS,
	"open_bucket": _DUE_HEADERS,
	"adjustments": _HeaderRow((*_TERM_HEADERS, N_("Posting Date"), *_AMOUNT_HEADERS)),
	"posting": _HeaderRow((*_VOUCHER_HEADERS, N_("Party"), N_("Posting Date"), *_AMOUNT_HEADERS)),
}

_ADJUSTMENT_LABELS = {
	"advance": N_("Advance"),
	"unallocated_payment": N_("Unallocated Payment"),
	"surplus": N_("Overpayment"),
	"exchange_adjustment": N_("Exchange Gain/Loss"),
	"journal_entry": N_("Journal Entry"),
}
_RETURN_LABELS = {"Sales Invoice": N_("Credit Note"), "Purchase Invoice": N_("Debit Note")}
_OVERDUE_SLUGS = {"payable": "overdue-payables", "receivable": "overdue-receivables"}
_SLUG = re.compile(r"[a-z0-9-]{1,80}")


class _EncodedCell(str):
	"""A cell whose CSV formatting is complete."""


def row_cells(row, list_kind, currency_mode, p) -> list:
	"""Build cells from a masked list row with company_currency and any open-state flags."""
	posting = list_kind == "posting"
	adjustments = list_kind == "adjustments"
	cells = [row.get("voucher_no"), row.get("voucher_type")]
	if adjustments:
		cells.append(_adjustment_term(row))
	elif not posting:
		cells.append(_term(row.get("term")))
	date_field = "posting_date" if posting or adjustments else "due_date"
	cells.extend((row.get("party_name"), row.get(date_field)))

	amount_key = "party_currency" if currency_mode == "party" else "company"
	amounts = row.get(amount_key) or {}
	currency = amounts.get("currency") if currency_mode == "party" else row.get("company_currency")
	if adjustments:
		cells.extend((None, None))
	else:
		cells.extend((_money(amounts.get("net"), p), _money(amounts.get("tax"), p)))
	cells.extend((_money(amounts.get("total"), p), _outstanding(row, amounts, p), currency))
	return cells


def encode(rows_cells) -> bytes:
	"""Encode an iterable of rows, including the header row when supplied."""
	buffer = BytesIO()
	buffer.write(BOM_UTF8)
	for row in rows_cells:
		if isinstance(row, _HeaderRow):
			row = (_(label) for label in row)
		line = ",".join(_encode_cell(cell) for cell in row)
		buffer.write((line + "\r\n").encode())
	return buffer.getvalue()


def escape_text(s: str) -> str:
	"""Prefix text that a spreadsheet can interpret as a formula."""
	return "'" + s if s.startswith(("=", "+", "-", "@", "\t", "\r")) else s


def file_slug(args, stamp) -> str:
	"""Build the file name stem from normalized selection arguments and a local datetime."""
	kind, side = args.kind, args.side
	if side not in _OVERDUE_SLUGS:
		raise ValueError("Invalid CSV slug")
	if kind in ("day", "month"):
		basis = "posted" if args.view == "posting" else "due"
		base = f"{basis}-on-{args.date}-{side}" if kind == "day" else f"{basis}-in-{args.ym}-{side}"
	elif kind == "overdue_and_today":
		base = _OVERDUE_SLUGS[side]
	elif kind == "open_bucket":
		bucket = args.bucket.replace("_", "-")
		base = f"outstanding-{side}-{bucket}"
	elif kind == "adjustments":
		base = f"adjustments-{side}"
	else:
		raise ValueError("Invalid CSV slug")
	slug = f"{base}-{stamp:%Y%m%d-%H%M}"
	if not _SLUG.fullmatch(slug):
		raise ValueError("Invalid CSV slug")
	return slug


def _term(term):
	if not term or term["count"] == 1:
		return ""
	return _("Term {0} of {1}").format(term["idx"], term["count"])


def _adjustment_term(row):
	kind = row.get("adjustment_kind")
	if kind == "other":
		return row.get("voucher_type")
	if kind == "return":
		label = _RETURN_LABELS.get(row.get("voucher_type"))
	else:
		label = _ADJUSTMENT_LABELS.get(kind)
	return _(label) if label else None


def _outstanding(row, amounts, p):
	if not amounts or row.get("outstanding_hidden"):
		return None
	if row.get("open_state") == "preparing":
		return _("preparing")
	if row.get("updating"):
		return _("updating")
	return _money(amounts.get("outstanding"), p)


def _money(value, p):
	if value is None:
		return None
	if isinstance(value, bool) or not isinstance(value, (str, Decimal, int)):
		raise TypeError("Invalid CSV amount type")
	amount = Decimal(value)
	if not amount.is_finite():
		raise ValueError("Invalid CSV amount")
	amount = amount.quantize(Decimal(1).scaleb(-p), rounding=ROUND_HALF_UP)
	if amount.is_zero():
		amount = amount.copy_abs()
	return _EncodedCell(format(amount, "f"))


def _encode_cell(cell) -> str:
	if cell is None:
		return ""
	if isinstance(cell, _EncodedCell):
		return cell
	return _quote_text(str(cell))


def _quote_text(s: str) -> str:
	escaped = escape_text(s).replace('"', '""')
	return f'"{escaped}"'
