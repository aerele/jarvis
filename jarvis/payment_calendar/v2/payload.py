"""Assemble Payment Calendar v2 read payloads from one snapshot."""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Collection, Mapping, Set
from dataclasses import dataclass, field
from datetime import date as Date
from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

import frappe

from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE
from jarvis.payment_calendar.v2 import constants, masks
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable
from jarvis.payment_calendar.v2.money import money, nadd, nsub

if TYPE_CHECKING:
	from jarvis.payment_calendar.v2.month_book import BookSums
	from jarvis.payment_calendar.v2.open_reads import OpenDay, OpenFigures

_SIDES = ("payable", "receivable")
_SOURCES = ("due", "posting", "open", "el_placement")
_BOOK_LISTS = ("day", "month")
_COUNTS = ("count", "updating")
_FIGURES = ("count", "net", "tax", "grand", "rounding", "total", "outstanding", "updating")
_ROW_AMOUNTS = ("net", "tax", "rounding", "total", "outstanding")
_FORMAT_KEYS = (
	"currency",
	"symbol",
	"symbol_on_right",
	"show_symbol",
	"number_format",
	"decimal_mark",
	"group_mark",
	"group_sizes",
	"decimals",
	"compact",
)


@dataclass(frozen=True)
class CalendarSide:
	"""Day reads for one side. Supply per-day types when a value mask applies to a mixed source."""

	book_days: Mapping[Date, BookSums]
	open_days: Mapping[Date, OpenDay]
	doctypes_by_day: Mapping[Date, Collection[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class ListTotals:
	"""Raw company amounts and voucher types from the whole ordered list."""

	count: int
	net: Decimal | None
	grand: Decimal | None
	total: Decimal
	outstanding: Decimal | None
	voucher_types: Collection[str]


def header(company, state, *, access, today, as_of, job=None, refresh_overdue=False) -> dict:
	at = _iso(as_of)
	return {
		"company": company,
		"state": state,
		"job": (
			_pick(job, ("progress", "queued", "retry_after_ms"))
			if job is not None and state in ("calculating", "preparing")
			else None
		),
		"as_of": {"at": at, "is_today": at is not None and at[:10] == _iso(today)},
		"refresh_overdue": state == "refreshing" and bool(refresh_overdue),
		"access": _access(access),
	}


def side_figures(sums: BookSums | None, open: OpenDay | None, p: int, nulls: Set[str]) -> dict:
	"""Format one day. Nulls holds the active figure ids for the day."""
	return _display_figures(_raw_side_figures(sums, open, nulls), p)


def difference(rec, pay) -> dict[str, Decimal | None]:
	"""Return raw differences so callers can round once at the display precision."""
	return {basis: nsub((rec or {}).get(basis), (pay or {}).get(basis)) for basis in ("net", "grand")}


def context_payload(company, currency, today, access, can_export, formats) -> dict:
	access = _access(access)
	return {
		"schema": constants.SCHEMA,
		"company": {"name": company, "currency": currency},
		"today": _iso(today),
		"access": access,
		"can_export": {side: _visible(access[side]) and bool(can_export.get(side)) for side in _SIDES},
		"formats": {
			**_pick(formats, ("precision",)),
			"currency": _currency_formats(formats["currency"], formats["currency"]),
			"date": _pick(formats["date"], ("date_format", "time_format", "time_zone", "first_weekday")),
			"language": _pick(formats["language"], ("code", "intl_chain")),
		},
		"nav": {"min_ym": None, "max_ym": None},
	}


def overview_payload(head, *, today, currency, p, figures: Mapping[str, OpenFigures], candidates) -> dict:
	result = _read_payload(head, "get_overview", today=_iso(today), currency=currency)
	if head["state"] in ("calculating", "preparing"):
		return {**result, "updating_count": None, "cards": None, "outstanding": None}

	cards = dict.fromkeys(_SIDES)
	outstanding = dict.fromkeys(_SIDES)
	updating_counts = []
	for side, access in result["access"].items():
		if not _visible(access):
			continue
		hidden, sources = _scope(access, candidates, side)
		open_figures = figures[side]
		dated_null = masks.set_is_null(hidden, "dated_open", sources)
		adjustments_null = masks.set_is_null(hidden, "adjustments", sources)
		cards[side] = _cards(open_figures, dated_null, p)
		outstanding[side] = _outstanding(open_figures, today, dated_null, adjustments_null, p)
		updating_counts.append(
			None if masks.set_is_null(hidden, "updating_count", sources) else open_figures.updating_count
		)
	updating_count = None if None in updating_counts else sum(updating_counts)
	return {**result, "updating_count": updating_count, "cards": cards, "outstanding": outstanding}


def calendar_payload(
	head, *, view, ym, currency, p, open_state, sides: Mapping[str, CalendarSide], candidates
):
	"""Assemble the month with candidate types from the whole visible sources.

	The optional `due_returns` set gives the invoice types of returns in the
	whole due source. Omit it when the reader cannot prove which types have returns.
	"""
	first = Date.fromisoformat(f"{ym}-01")
	last = _month_end(first)
	result = _read_payload(
		head,
		"get_calendar",
		view=view,
		ym=ym,
		currency=currency,
		open_state=open_state,
		period={"from": first.isoformat(), "to": last.isoformat()},
	)
	if head["state"] == "calculating":
		return {**result, "is_empty": None, "month": None, "days": None}

	dates = [first.replace(day=day) for day in range(1, last.day + 1)]
	raw = dict.fromkeys(_SIDES)
	for side, access in result["access"].items():
		if _visible(access):
			hidden, sources = _scope(access, candidates, side, view=view)
			raw[side] = _calendar_side(sides[side], dates, view, open_state, hidden, sources)

	month = {side: _sum_days(raw[side]) for side in _SIDES}
	counts = [figures["count"] for figures in month.values() if figures is not None]
	is_empty = None if not counts or None in counts else not any(counts)
	days = [
		{
			"date": day.isoformat(),
			**_calendar_entry(
				{side: raw[side][day] if raw[side] is not None else None for side in _SIDES}, p
			),
		}
		for day in dates
	]
	return {**result, "is_empty": is_empty, "month": _calendar_entry(month, p), "days": days}


def list_payload(
	head,
	*,
	kind,
	side,
	currency,
	p,
	open_state,
	counts,
	totals: ListTotals | None,
	rows,
	formats,
	candidates,
	sort,
	order,
	page,
	page_size,
	view=None,
	date=None,
	ym=None,
	bucket=None,
	prev_cursor=None,
	next_cursor=None,
) -> dict:
	"""Assemble gated rows with the effective sort and cursor from the list reader.

	Set `party_amounts_from_base` on each row to False only when its party set
	comes from the transaction fields.
	"""
	book = kind in _BOOK_LISTS
	date_field = "posting_date" if kind == "adjustments" or view == "posting" else "due_date"
	result = _read_payload(
		head,
		"get_list",
		kind=kind,
		side=side,
		view=view,
		date=_iso(date),
		ym=ym,
		bucket=bucket,
		sort=sort,
		order=order,
		date_field=date_field,
		currency=currency,
		open_state=open_state,
		page=page,
		page_size=page_size,
	)
	access = result["access"]
	hidden, sources = _scope(access[side], candidates, side, view=view)
	masks.refuse(kind, view, side.capitalize(), hidden if _visible(access[side]) else None, sources)
	if head["state"] == "calculating" or (not book and open_state == "preparing"):
		return {
			**result,
			"counts": None,
			"total": None,
			"pages": None,
			"prev_cursor": None,
			"next_cursor": None,
			"list_total": None,
			"formats": {},
			"rows": None,
		}
	if totals is None:
		raise ValueError("List totals are required when rows are available")

	entry = access[side]
	party_masks = masks.party_field_masks(entry["masked"])
	row_masks = masks.row_master_masks(side.capitalize(), rows, party_masks[0])
	if row_masks:
		if sort == "party":
			# The page order could expose a party value that the row must hide.
			raise TemporarilyUnavailable
		entry["masked"].extend(masks.field_payload(row_masks))
		party_masks[0].update(field.doctype for field in row_masks)
		hidden["party"] = sorted(
			set(hidden.get("party", ()))
			| {row["voucher_type"] for row in rows if row["party_type"] in party_masks[0]}
		)
	page_rows = [_row_payload(row, hidden, open_state, p, party_masks=party_masks) for row in rows]
	doctypes = set(totals.voucher_types) or (_masked_types(hidden) if totals.count else set())
	doctypes.update(row["voucher_type"] for row in page_rows)
	footer = _list_total(totals, hidden, doctypes, kind, open_state, p)
	row_currencies = {
		row["party_currency"]["currency"]
		for row in page_rows
		if row["party_currency"] is not None and row["party_currency"]["currency"] != currency
	}
	if masks.set_is_null(hidden, "party_currency", doctypes):
		row_currencies.clear()
	pages = max(1, (totals.count + page_size - 1) // page_size)
	return {
		**result,
		"counts": _list_counts(counts, access, view, candidates) if book else None,
		"total": totals.count,
		"pages": pages,
		"prev_cursor": prev_cursor if page > 1 else None,
		"next_cursor": next_cursor if page < pages else None,
		"list_total": footer,
		"formats": _currency_formats(formats, row_currencies),
		"rows": page_rows,
	}


def _read_payload(head, method, **fields):
	return {
		**_pick(head, ("company", "state", "job", "as_of", "refresh_overdue")),
		**({"schema": constants.SCHEMA} if method in constants.SCHEMA_METHODS else {}),
		"access": _access(head["access"]),
		**fields,
	}


def _access(access):
	result = {}
	for side in _SIDES:
		source = access.get(side, {})
		status = source.get("status", "forbidden")
		result[side] = {
			"status": status,
			"masked": [_pick(item, ("doctype", "fieldname", "label")) for item in source.get("masked", ())]
			if _visible(source)
			else [],
			"hidden": {key: list(doctypes) for key, doctypes in source.get("hidden", {}).items()}
			if _visible(source)
			else {},
		}
	return result


def _visible(access):
	return access.get("status") in ("ok", "partial")


def _scope(access, candidates, side, *, view=None):
	hidden = access["hidden"]
	sources = candidates.get(side, {})
	# An absent candidate set means the read cannot prove that the masked type is absent.
	unknown = _masked_types(hidden)
	types = {source: sources.get(source, unknown) for source in _SOURCES}
	if view == "due" and "posting_basis" in hidden:
		# Returns use their posting date in the Due view. When return candidates
		# are unknown, any invoice of the due source could be a return.
		invoice_types = {INVOICE_DOCTYPE[side.capitalize()]}.intersection(types["due"])
		return_types = sources.get("due_returns", invoice_types)
		types["el_placement"] = set(types["el_placement"]).union(return_types)
	return hidden, types


def _masked_types(hidden):
	return {doctype for doctypes in hidden.values() for doctype in doctypes}


def _cards(figures, null, p):
	overdue = figures.overdue
	due_today = figures.due_today
	return {
		"overdue": money(None if null else overdue, p),
		"due_today": money(None if null else due_today, p),
		"total": money(None if null else nadd(overdue, due_today), p),
	}


def _outstanding(figures, today, null, adjustments_null, p):
	end = _month_end(today)
	bounds = {
		"overdue": (None, today - timedelta(days=1)),
		"this_month": (today, end),
		"after_this_month": (end + timedelta(days=1), None),
		"no_due_date": (None, None),
	}
	buckets = figures.buckets
	result = {
		name: {
			**_open_total(buckets[name].amount, buckets[name].count, null, p),
			"from": _iso(start),
			"to": _iso(stop),
		}
		for name, (start, stop) in bounds.items()
	}
	result["total"] = _open_total(
		nadd(*(buckets[name].amount for name in bounds)),
		sum(buckets[name].count for name in bounds),
		null,
		p,
	)
	result["adjustments"] = _open_total(
		figures.adjustments.amount, figures.adjustments.count, adjustments_null, p
	)
	return result


def _open_total(amount, count, null, p):
	return {"amount": money(None if null else amount, p), "count": None if null else count}


def _calendar_side(side, dates, view, open_state, hidden, sources):
	basis_null = masks.set_is_null(hidden, view, sources)
	open_null = open_state == "preparing" or masks.set_is_null(hidden, "calendar_open", sources)
	nulls = {"outstanding"} if open_null else set()

	figures = {}
	for day in dates:
		if basis_null:
			figures[day] = dict.fromkeys(_FIGURES)
			continue
		book = side.book_days.get(day)
		doctypes = ()
		if book is not None and book.count:
			doctypes = side.doctypes_by_day.get(day) or sources[view] or _masked_types(hidden)
		day_nulls = nulls | {
			key for key in ("net", "tax", "grand") if masks.set_is_null(hidden, key, doctypes)
		}
		figures[day] = _raw_side_figures(book, side.open_days.get(day), day_nulls)
	return figures


def _raw_side_figures(sums, open_day, nulls):
	if nulls.intersection(("due_basis", "posting_basis")):
		return dict.fromkeys(_FIGURES)
	net, grand, total = (sums.net, sums.grand, sums.total) if sums is not None else (0, 0, 0)
	outstanding, updating = (open_day.amount, open_day.updating) if open_day is not None else (0, 0)
	if "outstanding" in nulls:
		outstanding = updating = None
	return {
		"count": sums.count if sums is not None else 0,
		**_raw_amounts(net, grand, total, nulls),
		"outstanding": outstanding,
		"updating": updating,
	}


def _sum_days(days):
	if days is None:
		return None
	result = {}
	for key in _FIGURES:
		values = [figures[key] for figures in days.values()]
		result[key] = (None if None in values else sum(values)) if key in _COUNTS else nadd(*values)
	return result


def _calendar_entry(figures, p):
	return {
		**{side: _display_figures(values, p) for side, values in figures.items()},
		"difference": {
			key: money(value, p)
			for key, value in difference(figures["receivable"], figures["payable"]).items()
		},
	}


def _display_figures(figures, p):
	if figures is None:
		return None
	return {key: value if key in _COUNTS else money(value, p) for key, value in figures.items()}


def _list_counts(counts, access, view, candidates):
	result = dict.fromkeys(_SIDES)
	for side, entry in access.items():
		hidden, sources = _scope(entry, candidates, side, view=view)
		if _visible(entry) and not masks.set_is_null(hidden, view, sources):
			result[side] = counts.get(side)
	return result


def _list_total(totals, hidden, doctypes, kind, open_state, p):
	nulls = {key for key in ("net", "tax", "grand") if masks.set_is_null(hidden, key, doctypes)}
	open_null = open_state == "preparing" or masks.set_is_null(hidden, "calendar_open", {"open": doctypes})
	figures = _raw_amounts(totals.net, totals.grand, totals.total, nulls, adjustment=kind == "adjustments")
	return {
		**{key: money(figures[key], p) for key in ("net", "tax", "total")},
		"outstanding": money(None if open_null else totals.outstanding, p),
	}


def _row_payload(row, hidden, open_state, p, *, party_masks=(frozenset(), frozenset()), mask_metrics=None):
	doctype = row["voucher_type"]
	nulls = {key for key, doctypes in hidden.items() if doctype in doctypes}
	master_masks, voucher_masks = party_masks
	party_hidden = "party" in nulls
	if master_masks:
		party_hidden = row["party_type"] in master_masks or doctype in voucher_masks
	if party_hidden and (row.get("party") or row.get("party_name")):
		_note_masked_party(mask_metrics)
	kind = row["row_kind"]
	term_count = row.get("term_count") or 1
	term_idx = row.get("term_idx")
	posting = _iso(row.get("posting_date"))
	due = _iso(row.get("due_date"))
	updating = _flag(row.get("updating"))
	open_null = open_state == "preparing" or "outstanding" in nulls or "is_return" in nulls
	due_uses_posting = due == posting and (kind == "due" or (kind == "term" and _flag(row.get("is_return"))))
	return {
		"row_kind": kind,
		"voucher_type": doctype,
		"voucher_no": row["voucher_no"],
		"term": {"idx": term_idx, "count": term_count} if kind == "term" and term_count > 1 else None,
		"term_count": term_count if kind == "invoice" and term_count > 1 else None,
		"party_type": row["party_type"],
		"party": None if party_hidden else row.get("party"),
		"party_name": None if party_hidden else row.get("party_name"),
		"posting_date": None if "posting_basis" in nulls else posting,
		"due_date": None if "due_basis" in nulls or ("posting_basis" in nulls and due_uses_posting) else due,
		**{
			key: None if key in nulls else _flag(row.get(key))
			for key in ("is_return", "on_hold", "is_opening")
		},
		"adjustment_kind": row.get("adjustment_kind")
		if kind == "adjustment" and "is_return" not in nulls
		else None,
		"updating": None if open_null else updating,
		"company": _row_amounts(row["company"], kind, nulls, open_null or updating, p),
		"party_currency": _party_amounts(row, nulls, open_null or updating, p),
	}


def _note_masked_party(fields):
	if fields is None:
		fields = getattr(frappe.local, "pcal_v2_metrics", None)
	if fields is not None:
		reasons = fields.get("route_reasons", ())
		if "masked_field" not in reasons:
			fields["route_reasons"] = sorted((*reasons, "masked_field"))


def _party_amounts(row, nulls, open_null, p):
	party = row.get("party_currency")
	if party is None or "party_currency" in nulls:
		return None
	party_nulls = {key.removeprefix("party_") for key in nulls if key.startswith("party_")}
	# The reader can fall back to base fields. Preserve their masks through that fallback.
	if row.get("party_amounts_from_base") is not False:
		party_nulls.update(nulls.intersection(("net", "tax", "grand")))
	return {
		"currency": party["currency"],
		**_row_amounts(party, row["row_kind"], party_nulls, open_null, p),
	}


def _row_amounts(amounts, kind, nulls, open_null, p):
	total = amounts.get("total")
	net, grand = (total, total) if kind == "due" else (amounts.get("net"), amounts.get("grand"))
	result = _raw_amounts(net, grand, total, nulls, adjustment=kind == "adjustment")
	result["outstanding"] = None if open_null else amounts.get("outstanding")
	return {key: money(result[key], p) for key in _ROW_AMOUNTS}


def _raw_amounts(net, grand, total, nulls, *, adjustment=False):
	if "grand" in nulls:
		grand = total = None
	if adjustment or "net" in nulls:
		net = None
	return {
		"net": net,
		"tax": None if "tax" in nulls else nsub(grand, net),
		"grand": grand,
		"rounding": (None if "grand" in nulls else 0) if adjustment else nsub(total, grand),
		"total": total,
	}


def _currency_formats(formats, codes):
	return {code: _pick(formats[code], _FORMAT_KEYS) for code in formats if code in codes}


def _flag(value):
	return None if value is None else value in (True, "1", "Yes")


def _pick(mapping, keys):
	return {key: mapping[key] for key in keys if key in mapping}


def _iso(value):
	return value if value is None or isinstance(value, str) else value.isoformat()


def _month_end(day):
	return day.replace(day=monthrange(day.year, day.month)[1])
