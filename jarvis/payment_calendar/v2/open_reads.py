"""Read the current Open Day and Open Item rows, excluding updating vouchers."""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from frappe.utils import getdate

from jarvis.payment_calendar.open_index import rebuild, state
from jarvis.payment_calendar.open_index.constants import (
	DOCTYPE_OPEN_DAY,
	DOCTYPE_OPEN_ITEM,
	INVOICE_DOCTYPE,
	PS_PARENT_CHUNK,
	SIDES,
	UNDATED,
)
from jarvis.payment_calendar.v2 import constants, jobs
from jarvis.payment_calendar.v2 import snapshot as read_snapshot
from jarvis.payment_calendar.v2 import updating as updates

_DAY = f"tab{DOCTYPE_OPEN_DAY}"
_ITEM = f"tab{DOCTYPE_OPEN_ITEM}"
_ZERO = Decimal(0)
_OPEN_KINDS = ("term", "due")
_ITEM_MONEY = ("amount_company", "amount_account", "open_company", "open_account")
_MONEY_COLUMNS = ", ".join(f"CAST({column} AS CHAR) AS {column}" for column in _ITEM_MONEY)


@dataclass
class OpenSnapshot:
	company: str
	state: state.IndexState | None
	seen: state.SeenSet
	today: date
	updating: updates.UpdatingSet | updates.TooLarge | None = None
	job: str | None = None
	conn: object = field(default=None, repr=False)

	@property
	def build_version(self):
		return (self.state.build_version or 0) if self.state else 0

	@property
	def open_state(self):
		return (
			"ready" if self.build_version and isinstance(self.updating, updates.UpdatingSet) else "preparing"
		)


@dataclass(frozen=True)
class OpenTotal:
	amount: Decimal = _ZERO
	count: int = 0
	start: date | None = None
	end: date | None = None


@dataclass(frozen=True)
class OpenDay:
	amount: Decimal = _ZERO
	count: int = 0
	updating: int = 0


@dataclass(frozen=True)
class OpenFigures:
	overdue: Decimal
	due_today: Decimal
	buckets: dict[str, OpenTotal]
	total: OpenTotal
	adjustments: OpenTotal
	updating_count: int
	is_empty: bool


def snapshot(company, *, conn=None) -> OpenSnapshot:
	"""Read state and U. Wrap related figure and book reads in the same consistent() call."""
	if conn is None:
		read_snapshot.isolation_ok()

	def read():
		current, seen = read_snapshot.index_state(company, conn=conn)
		today = getdate() if conn is None else read_snapshot.system_date(conn=conn)
		snap = OpenSnapshot(company, current, seen, today, conn=conn)
		if current is not None:
			snap.updating = updates.resolved(company, current, seen, snap, conn=conn)
			if snap.updating is None:
				snap.updating = updates.inline(snap, constants.UPDATING_READ_CAP, conn=conn)
		return snap

	snap = read_snapshot.consistent(company, read, conn=conn)
	if conn is None and snap.state is not None and snap.updating is None:
		snap.job = jobs.enqueue_updating(company, snap.build_version)
	return snap


def overview(snap, *, conn=None) -> dict[str, OpenFigures]:
	"""An empty mapping means the open figures are preparing."""
	if snap.open_state != "ready":
		return {}
	return {side: _overview_side(snap, side, conn) for side in SIDES}


def open_by_day(snap, side, basis, start, end, *, conn=None):
	"""Return dated open amounts, row counts and updating counts in [start, end)."""
	if snap.open_state != "ready":
		return {}
	kinds = _OPEN_KINDS if basis == "due" else ("term",)
	figures = _day_figures(snap, side, basis, kinds, start, min(end, UNDATED), conn=conn)
	days = {}
	for (day, _), value in figures.items():
		previous = days.get(day, OpenDay())
		days[day] = OpenDay(
			previous.amount + value.amount, previous.count + value.count, previous.updating + value.updating
		)
	return days


def open_rows(snap, side, kind, bucket, order, limit, after, *, conn=None):
	"""Read a date-sorted page. Each row's position can be used as the next page's key."""
	if snap.open_state != "ready":
		return None
	if order not in ("asc", "desc"):
		raise ValueError("Invalid open row order")
	where, params = _list_scope(snap, side, kind, bucket)
	day = "posting_date" if kind == "adjustments" else "due_date"
	index = "company_build_side_kind_open" if kind == "adjustments" else "company_build_side_due"
	if after is not None:
		where += _after_clause(day, order, after, params)
	params["limit"] = limit
	rows = _select(
		snap,
		f"SELECT name, side, voucher_type, voucher_no, term_idx, kind, adjustment_kind, "
		f"posting_date, due_date, account, account_currency, party_type, party, is_opening, return_against, "
		f"{_MONEY_COLUMNS} "
		f"FROM `{_ITEM}` FORCE INDEX ({index}) WHERE {where} "
		f"ORDER BY {day} IS NULL, {day} {order}, voucher_no {order}, term_idx {order}, name {order} "
		"LIMIT %(limit)s",
		params,
		conn,
	)
	for row in rows:
		for column in _ITEM_MONEY:
			if row[column] is not None:
				row[column] = Decimal(row[column])
		row.position = (row[day], row.voucher_no, row.term_idx, row.name)
	return rows


def open_totals(snap, side, kind, bucket, *, conn=None):
	if snap.open_state != "ready":
		return None
	where, params = _list_scope(snap, side, kind, bucket)
	row = _select(
		snap,
		f"SELECT CAST(COALESCE(SUM(open_company), 0) AS CHAR) AS amount, COUNT(*) AS item_count "
		f"FROM `{_ITEM}` WHERE {where}",
		params,
		conn,
	)[0]
	return OpenTotal(Decimal(row.amount), row.item_count)


def _overview_side(snap, side, conn):
	figures = _day_figures(snap, side, "due", (*_OPEN_KINDS, "adjustment"), None, None, conn=conn)
	ranges = _bucket_ranges(snap.today)
	due = {bucket: [] for bucket in ranges}
	due_today = _ZERO
	for (day, kind), value in figures.items():
		if kind not in _OPEN_KINDS:
			continue
		if day == snap.today:
			due_today += value.amount
		due[_bucket(day, snap.today, ranges["after_this_month"][0])].append(value)
	buckets = {}
	for bucket, (start, end) in ranges.items():
		values = due[bucket]
		buckets[bucket] = OpenTotal(
			sum((row.amount for row in values), _ZERO), sum(row.count for row in values), start, end
		)
	total = OpenTotal(
		sum((row.amount for row in buckets.values()), _ZERO), sum(row.count for row in buckets.values())
	)
	adjustments = figures.get((UNDATED, "adjustment"), OpenDay())
	updating_count = sum(row.updating for row in figures.values())
	return OpenFigures(
		buckets["overdue"].amount,
		due_today,
		buckets,
		total,
		OpenTotal(adjustments.amount, adjustments.count),
		updating_count,
		side in rebuild.empty_sides(snap.state)
		and not (
			total.count
			or adjustments.count
			or updating_count
			or snap.state.building_version
			or any(doctype == INVOICE_DOCTYPE[side] for doctype, _ in snap.updating.vouchers)
		),
	)


def _day_figures(snap, side, basis, kinds, start, end, *, conn):
	params = _scope(snap, side)
	params.update(basis=basis, kinds=kinds)
	where = "company = %(company)s AND build_version = %(build)s AND side = %(side)s AND kind IN %(kinds)s"
	day_range = _date_range("day", start, end, params)
	rows = _select(
		snap,
		f"SELECT day, kind, CAST(open_company AS CHAR) AS amount, item_count FROM `{_DAY}` "
		f"WHERE {where} AND date_basis = %(basis)s{day_range}",
		params,
		conn,
	)
	figures = {(row.day, row.kind): OpenDay(Decimal(row.amount), row.item_count) for row in rows}
	for row in _updating_days(snap, params, basis, start, end, conn=conn):
		key = (row.day, row.kind)
		value = figures.get(key, OpenDay())
		if row.kind == "breach":
			figures[key] = OpenDay(updating=value.updating + row.item_count)
		else:
			figures[key] = OpenDay(
				value.amount - Decimal(row.amount),
				value.count - row.item_count,
				value.updating + row.item_count,
			)
	return figures


def _updating_days(snap, params, basis, start, end, *, conn):
	keys = tuple(sorted(snap.updating.vouchers))
	if not keys:
		return
	params = dict(params, undated=UNDATED)
	where = "company = %(company)s AND build_version = %(build)s AND side = %(side)s"
	if basis == "posting":
		column = "posting_date"
		where += " AND kind = 'term' AND is_opening = 0 AND voucher_type = %(invoice)s"
		params["invoice"] = INVOICE_DOCTYPE[params["side"]]
	else:
		column = "CAST(CASE WHEN kind IN ('adjustment', 'breach') THEN %(undated)s ELSE IFNULL(due_date, %(undated)s) END AS DATE)"
		kinds = params["kinds"]
		params["kinds"] = (*kinds, "breach") if "adjustment" in kinds else kinds
		where += " AND kind IN %(kinds)s"
	where += _date_range(column, start, end, params)
	for i in range(0, len(keys), PS_PARENT_CHUNK):
		params["keys"] = keys[i : i + PS_PARENT_CHUNK]
		yield from _select(
			snap,
			f"SELECT {column} AS day, kind, CAST(SUM(open_company) AS CHAR) AS amount, COUNT(*) AS item_count "
			f"FROM `{_ITEM}` FORCE INDEX (company_build_voucher) "
			f"WHERE {where} AND (voucher_type, voucher_no) IN %(keys)s GROUP BY day, kind",
			params,
			conn,
		)


def _list_scope(snap, side, kind, bucket, *, exclude_updating=True):
	params = _scope(snap, side)
	where = "company = %(company)s AND build_version = %(build)s AND side = %(side)s"
	if kind == "adjustments":
		where += " AND kind = 'adjustment'"
	elif kind == "overdue_and_today":
		params.update(kinds=_OPEN_KINDS, today=snap.today)
		where += " AND kind IN %(kinds)s AND due_date <= %(today)s"
	elif kind == "open_bucket":
		params.update(kinds=_OPEN_KINDS, undated=UNDATED)
		where += " AND kind IN %(kinds)s"
		if bucket == "no_due_date":
			where += " AND (due_date IS NULL OR due_date = %(undated)s)"
		else:
			start, end = _bucket_ranges(snap.today)[bucket]
			stop = end + timedelta(days=1) if end else UNDATED
			where += _date_range("due_date", start, stop, params)
	else:
		raise ValueError("Invalid open list kind")
	if exclude_updating and snap.updating.vouchers:
		params["updating"] = tuple(sorted(snap.updating.vouchers))
		where += " AND (voucher_type, voucher_no) NOT IN %(updating)s"
	return where, params


def _after_clause(day, order, after, params):
	last_day, params["voucher"], params["term"], params["name"] = after
	op = ">" if order == "asc" else "<"
	ties = (
		f"(voucher_no {op} %(voucher)s OR (voucher_no = %(voucher)s "
		f"AND (term_idx {op} %(term)s OR (term_idx = %(term)s AND name {op} %(name)s))))"
	)
	if last_day is None:
		return f" AND {day} IS NULL AND {ties}"
	params["day"] = last_day
	return f" AND ({day} {op} %(day)s OR ({day} = %(day)s AND {ties}) OR {day} IS NULL)"


def _bucket_ranges(today):
	end = today.replace(day=monthrange(today.year, today.month)[1])
	return {
		"overdue": (None, today - timedelta(days=1)),
		"this_month": (today, end),
		"after_this_month": (end + timedelta(days=1), None),
		"no_due_date": (None, None),
	}


def _bucket(day, today, next_month):
	if day == UNDATED:
		return "no_due_date"
	if day < today:
		return "overdue"
	return "this_month" if day < next_month else "after_this_month"


def _date_range(column, start, end, params):
	where = ""
	if start is not None:
		params["start"] = start
		where += f" AND {column} >= %(start)s"
	if end is not None:
		params["end"] = end
		where += f" AND {column} < %(end)s"
	return where


def _scope(snap, side):
	return {"company": snap.company, "build": snap.build_version, "side": side}


def _select(snap, query, params, conn):
	return read_snapshot.select(query, params, conn=snap.conn if conn is None else conn)
