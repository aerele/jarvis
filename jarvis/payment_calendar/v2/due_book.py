"""Read invoice terms by Due Date and read non-invoice dues from the open index."""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import ClassVar

from jarvis.payment_calendar.open_index import change_sources, metrics, rebuild, voucher_build
from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE, ITEM_TABLE, OUTLIER_TABLE
from jarvis.payment_calendar.v2 import constants, month_book, snapshot, sql_hints
from jarvis.payment_calendar.v2.errors import InvalidRequest
from jarvis.payment_calendar.v2.money import dec, nadd
from jarvis.payment_calendar.v2.updating import UpdatingSet

_AMOUNTS = ("net", "grand", "total")
_PARTY_AMOUNTS = ("party_net", "party_grand", "party_total")
_DUE_RANGE = "due_date >= %(start)s AND due_date < %(end)s"


@dataclass(frozen=True)
class Window:
	lmin: int
	lmax: int
	build_version: int

	EMPTY: ClassVar["Window"]


Window.EMPTY = Window(0, 0, 0)


def window_for(state, side, snap) -> Window | None:
	"""Get the current window or the first-fill window once its outliers are available."""
	window = _stored_window(state, side)
	if window is Window.EMPTY:
		return window if side_is_empty(state, side, snap) else None
	return window


def side_is_empty(state, side, snap) -> bool:
	"""Check for a new invoice, any index row of this side, or a rebuild in flight."""
	if state is None or not state.build_version or snap.state.building_version:
		return False
	pending = snap.updating
	if not isinstance(pending, UpdatingSet) or pending.rows_capped:
		return False
	if any(doctype == INVOICE_DOCTYPE[side] for doctype, _ in pending.vouchers):
		return False

	where = "WHERE company = %(company)s AND build_version = %(build)s AND side = %(side)s"
	query = f"""
		SELECT 1 FROM (
			(SELECT 1 FROM `{ITEM_TABLE}` FORCE INDEX (company_build_side_kind_open) {where} LIMIT 1)
			UNION ALL
			(SELECT 1 FROM `{OUTLIER_TABLE}` FORCE INDEX (company_build_side_due) {where} LIMIT 1)
		) AS active_rows LIMIT 1
	""".strip()
	params = {"company": state.company, "build": state.build_version, "side": side}
	conn = getattr(snap, "conn", None)
	if conn is not None:
		return not snapshot.select(query, params, conn=conn)
	return not month_book._select(query, params)


def examined_bound(company, state, side, start, end, limit) -> int:
	"""Count the posting range, outliers, recent ledger rows and joined schedule rows."""
	window = _stored_window(state, side)
	if window is Window.EMPTY:
		return 0
	if window is None:
		return limit + 1

	read = _DueRead(company, side, start, end)
	post_start, post_end = read.set_window(window, state)
	examined = month_book.examined_bound(company, side, post_start, post_end, limit)
	if examined > limit:
		return limit + 1
	recent_cap = min(limit - examined, constants.UPDATING_READ_CAP)
	recent = read_set_size(company, state, side, recent_cap)
	if recent > recent_cap:
		return limit + 1
	examined += recent
	outlier_table, outlier_where = read.outlier_scope()
	examined += _bounded_count(f"FROM {outlier_table} WHERE {outlier_where}", read.params, limit - examined)
	if examined > limit:
		return limit + 1
	source = read.invoice_source(read.candidates(), inner=True)
	return examined + _bounded_count(source, read.params, limit - examined)


def read_set_size(company, state, side, cap) -> int:
	"""Count ledger candidates up to one more than the applicable cap."""
	cap = min(cap, constants.UPDATING_READ_CAP)
	watermark = _invoice_watermark(state)
	if watermark is None and (state is None or not state.build_version):
		return cap + 1
	read = _DueRead(company, side)
	read.set_floor(watermark)
	table, where = read.recent_scope()
	return _bounded_count(f"FROM {table} WHERE {where}", read.params, cap)


def due_days(company, side, start, end, window, state, *, names=None) -> dict[date, month_book.BookSums]:
	"""Sum invoice terms on their due dates. The open index is a separate live read."""
	days = {}
	excess = False
	columns = ", ".join(
		f"CAST(SUM({field}) AS CHAR) AS {field}, SUM({field} != ROUND({field}, %(p)s)) AS {field}_excess"
		for field in _AMOUNTS
	)
	for query, params in _term_queries(company, side, start, end, window, state, names=names):
		rows = month_book._select(
			f"SELECT due_date, COUNT(*) AS count, {columns} FROM ({query}) AS terms GROUP BY due_date",
			params,
			as_dict=True,
		)
		for row in rows:
			current = month_book.BookSums(row.count, *(dec(row[field]) for field in _AMOUNTS))
			previous = days.get(row.due_date)
			if previous is not None:
				current = month_book.BookSums(
					previous.count + current.count,
					nadd(previous.net, current.net),
					nadd(previous.grand, current.grand),
					nadd(previous.total, current.total),
				)
			days[row.due_date] = current
			excess = excess or any(row[f"{field}_excess"] for field in _AMOUNTS)
	if excess:
		metrics.queue_alert("precision_excess", company, "basis=due")
	return days


def due_term_rows(company, side, start, end, window, state, *, names=None):
	"""Read the same invoice shares as the book, with money returned as text."""
	columns = ", ".join(f"CAST({field} AS CHAR) AS {field}" for field in (*_AMOUNTS, *_PARTY_AMOUNTS))
	rows = []
	for query, params in _term_queries(company, side, start, end, window, state, names=names, detail=True):
		rows.extend(
			month_book._select(
				f"SELECT 'term' AS row_kind, {_TERM_FIELDS}, {columns} FROM ({query}) AS terms",
				params,
				as_dict=True,
			)
		)
	return rows


def index_due_rows(company, build, side, start, end):
	"""Read the full company and account amounts of current non-invoice dues."""
	if not build:
		return []
	query = f"""
		SELECT 'due' AS row_kind, voucher_type, voucher_no, posting_date, due_date, term_idx,
			account, party_type, party, account_currency, is_opening, return_against,
			CAST(amount_company AS CHAR) AS amount_company, CAST(amount_account AS CHAR) AS amount_account,
			CAST(amount_company AS CHAR) AS net, CAST(amount_company AS CHAR) AS grand,
			CAST(amount_company AS CHAR) AS total,
			CAST(amount_account AS CHAR) AS party_net, CAST(amount_account AS CHAR) AS party_grand,
			CAST(amount_account AS CHAR) AS party_total,
			CAST(open_company AS CHAR) AS open_company, CAST(open_account AS CHAR) AS open_account
		FROM `{ITEM_TABLE}` FORCE INDEX (company_build_side_due)
		WHERE company = %(company)s AND build_version = %(build)s AND side = %(side)s
			AND kind = 'due' AND {_DUE_RANGE}
	""".strip()
	params = {"company": company, "build": build, "side": side, "start": start, "end": end}
	return month_book._select(query, params, as_dict=True)


_TERM_FIELDS = (
	"voucher_type, voucher_no, posting_date, due_date, term_idx, term_count, "
	"party_type, party, party_name, party_account_currency, is_return, return_against, on_hold, is_opening"
)


class _DueRead:
	def __init__(self, company, side, start=None, end=None):
		self.company = company
		self.side = side
		self.doctype = INVOICE_DOCTYPE[side]
		self.invoice = f"`tab{self.doctype}`"
		self.party, party_type, self.on_hold = month_book._PARTY_FIELDS[side]
		self.params = {
			"company": company,
			"side": side,
			"doctype": self.doctype,
			"start": start,
			"end": end,
			"party_type": party_type,
		}

	def set_window(self, window, state):
		try:
			post_start = self.params["start"] - timedelta(days=window.lmax)
			post_end = self.params["end"] - timedelta(days=window.lmin)
		except OverflowError:
			raise InvalidRequest from None
		self.params.update(build=window.build_version, post_start=post_start, post_end=post_end)
		self.set_floor(_invoice_watermark(state))
		return post_start, post_end

	def set_floor(self, watermark):
		if watermark is not None:
			self.params["floor"] = change_sources.run_from(watermark)

	def outlier_scope(self):
		return (
			f"`{OUTLIER_TABLE}` outlier FORCE INDEX (company_build_side_due)",
			"outlier.company = %(company)s AND outlier.build_version = %(build)s "
			"AND outlier.side = %(side)s AND outlier.due_date >= %(start)s AND outlier.due_date < %(end)s",
		)

	def recent_scope(self):
		doctype = change_sources.PLE
		table = f"`tab{doctype}` ple"
		where = "ple.company = %(company)s AND ple.voucher_type = %(doctype)s"
		if "floor" in self.params:
			column = change_sources.change_column(doctype)
			table += sql_hints.index_for(self.company, doctype, column)
			where += f" AND ple.`{column}` >= %(floor)s"
		return table, where

	def candidates(self, partition=""):
		"""Union (a), (b) and (c) with the same live posting date for each invoice."""
		hint = sql_hints.index_for(self.company, self.doctype, "posting_date")
		outliers, outlier_where = self.outlier_scope()
		recent, recent_where = self.recent_scope()
		scope = "inv.company = %(company)s AND inv.docstatus = 1"
		return f"""
			SELECT inv.name, inv.posting_date FROM {self.invoice} inv{hint}
			WHERE {scope} AND inv.posting_date >= %(post_start)s AND inv.posting_date < %(post_end)s{partition}
			UNION
			SELECT inv.name, inv.posting_date FROM {outliers}
			STRAIGHT_JOIN {self.invoice} inv ON inv.name = outlier.invoice
			WHERE {outlier_where} AND {scope}{partition}
			UNION
			SELECT inv.name, inv.posting_date FROM {recent}
			STRAIGHT_JOIN {self.invoice} inv ON inv.name = ple.voucher_no
			WHERE {recent_where} AND {scope}{partition}
		"""

	def invoice_source(self, candidates=None, *, inner=False):
		if candidates is None:
			source = f"FROM {self.invoice} inv FORCE INDEX (PRIMARY)"
			names = " AND inv.name IN %(names)s"
		else:
			source = f"FROM ({candidates}) AS candidates STRAIGHT_JOIN {self.invoice} inv ON inv.name = candidates.name"
			names = ""
		hint = sql_hints.index_for(self.company, "Payment Schedule", "parent")
		join = "STRAIGHT_JOIN" if inner else "LEFT JOIN"
		return (
			f"{source} {join} `tabPayment Schedule` ps{hint}ON ps.parent = inv.name "
			"AND ps.parenttype = %(doctype)s AND inv.is_return = 0"
			" WHERE inv.company = %(company)s AND inv.docstatus = 1"
			f" AND {month_book.ledger_writing_sql('inv', self.side)}{names}"
		)


def _stored_window(state, side):
	if state is None:
		return None
	building = not state.build_version
	if side in rebuild.empty_sides(state, building=building):
		return Window.EMPTY
	bounds = voucher_build.window_of(state, building=building).get(side)
	if bounds is None or None in bounds:
		return None
	if building and _invoice_watermark(state) is None:
		return None
	return Window(*bounds, state.building_version if building else state.build_version)


def _invoice_watermark(state):
	if state is None:
		return None
	return state.invoice_wm if state.build_version else rebuild.start_watermark(state, "invoice")


def _bounded_count(source, params, limit):
	query = f"SELECT COUNT(*) FROM (SELECT 1 {source} LIMIT %(cap)s) AS examined"
	return month_book._select(query, dict(params, cap=limit + 1))[0][0]


def _term_queries(company, side, start, end, window, state, *, names, detail=False):
	if names is None and (window is None or window is Window.EMPTY):
		return
	read = _DueRead(company, side, start, end)
	read.params["p"] = voucher_build.precisions(company)[1]
	if names is not None:
		source = read.invoice_source()
		for chunk in month_book._name_chunks(tuple(dict.fromkeys(names))):
			yield _term_query(read, source, detail), dict(read.params, names=chunk)
		return

	read.set_window(window, state)
	span = f"SELECT MIN(posting_date), MAX(posting_date) FROM ({read.candidates()}) AS candidates"
	[dates] = month_book._select(span, read.params)
	for low, high in _posting_chunks(*dates):
		params = dict(read.params, low=low, high=high)
		partition = ""
		if low is not None:
			partition += " AND inv.posting_date >= %(low)s"
		if high is not None:
			partition += " AND inv.posting_date < %(high)s"
		source = read.invoice_source(read.candidates(partition))
		yield _term_query(read, source, detail), params


def _posting_chunks(first, last):
	if first is None:
		return
	step = timedelta(days=constants.DUE_CHUNK_DAYS)
	low = None
	while last - first >= step:
		first += step
		yield low, first
		low = first
	yield low, None


def _term_query(read, source, detail):
	net, grand, total = "inv.base_net_total", "inv.base_grand_total", month_book.total_amount_sql("inv")
	amounts = dict(zip(_AMOUNTS, (net, grand, total), strict=True))
	fields = "IF(inv.is_return, inv.posting_date, IF(ps.name IS NULL, inv.due_date, ps.due_date)) AS due_date"
	if detail:
		fields += (
			f", %(doctype)s AS voucher_type, inv.name AS voucher_no, inv.posting_date, "
			f"%(party_type)s AS party_type, inv.{read.party} AS party, inv.{read.party}_name AS party_name, "
			f"inv.party_account_currency, inv.is_return, inv.return_against, inv.is_opening, {read.on_hold} AS on_hold, "
			"COALESCE(ps.idx, 0) AS term_idx, COUNT(*) OVER (PARTITION BY inv.name) AS term_count"
		)
		transaction = ("inv.net_total", "inv.grand_total", month_book._effective_total_sql("inv", ""))
		amounts.update(
			{
				field: f"IF(inv.currency = inv.party_account_currency, {own}, {base})"
				for field, own, base in zip(_PARTY_AMOUNTS, transaction, (net, grand, total), strict=True)
			}
		)

	weights = "COALESCE(ps.base_payment_amount, 0)"
	portions = "COALESCE(ps.invoice_portion, 0)"
	header = ", ".join(f"{value} AS full_{field}" for field, value in amounts.items())
	first = f"""
		SELECT inv.name AS invoice, {fields}, {header},
			{weights} AS bpa, {portions} AS weight_portion,
			SUM({weights}) OVER (PARTITION BY inv.name) AS sum_bpa,
			SUM({portions}) OVER (PARTITION BY inv.name) AS sum_portion,
			ROW_NUMBER() OVER (PARTITION BY inv.name ORDER BY ps.idx DESC, ps.name DESC) AS last_rank
		{source}
	"""
	shares = ", ".join(f"{_non_last_share(field)} AS share_{field}" for field in amounts)
	project = _TERM_FIELDS if detail else "due_date"
	final = ", ".join(
		f"IF(last_rank = 1, full_{field} - SUM(share_{field}) OVER (PARTITION BY invoice), share_{field}) AS {field}"
		for field in amounts
	)
	return f"""
		SELECT * FROM (
			SELECT {project}, {final}
			FROM (SELECT weighted.*, {shares} FROM ({first}) AS weighted) AS split
		) AS allocated WHERE {_DUE_RANGE}
	"""


def _non_last_share(field):
	weight = "IF(sum_bpa = 0, weight_portion, bpa)"
	denominator = "IF(sum_bpa = 0, sum_portion, sum_bpa)"
	return (
		f"IF(last_rank = 1 OR {denominator} = 0, 0, "
		f"ROUND(CAST(full_{field} * {weight} AS DECIMAL(65,30)) / {denominator}, %(p)s))"
	)
