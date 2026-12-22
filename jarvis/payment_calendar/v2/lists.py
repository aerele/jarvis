"""Read and page payment calendar lists from the gated snapshot."""

from calendar import monthrange
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from functools import cached_property
from hashlib import sha256

import frappe
from frappe.utils import now_datetime
from pymysql.cursors import SSDictCursor
from redis.exceptions import RedisError

from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE, ITEM_TABLE, UNDATED
from jarvis.payment_calendar.open_index.keys import key as company_key
from jarvis.payment_calendar.v2 import (
	book_cache,
	constants,
	cursor,
	due_book,
	formats,
	key_lists,
	key_records,
	masks,
	month_book,
	open_reads,
	overview,
	payload,
	snapshot,
	states,
)
from jarvis.payment_calendar.v2.args import _canonical_json
from jarvis.payment_calendar.v2.errors import (
	CursorStale,
	InvalidRequest,
	PartySortMasked,
	SideForbidden,
	TemporarilyUnavailable,
)
from jarvis.payment_calendar.v2.money import nadd

_BOOK_KINDS = ("day", "month")
_NON_PARTY_SORTS = ("outstanding", "date", "voucher")
_SORTS = (*_NON_PARTY_SORTS, "party")
_AMOUNTS = ("net", "grand", "total")
_PARTY_AMOUNTS = ("party_net", "party_grand", "party_total")
_MONEY = (*_AMOUNTS, *_PARTY_AMOUNTS, "open_company", "open_account")
_ITEM_RANGE_INDEX = {
	"posting_date": "company_build_side_posting",
	"due_date": "company_build_side_due",
}
_ITEM_INDEXES = frozenset({"PRIMARY", *_ITEM_RANGE_INDEX.values()})
_COLUMNS = {
	"row_id": "''",
	"row_kind": "NULL",
	"voucher_type": "NULL",
	"voucher_no": "NULL",
	"posting_date": "NULL",
	"due_date": "NULL",
	"term_idx": "0",
	"term_count": "1",
	"party_type": "NULL",
	"party": "NULL",
	"party_name": "NULL",
	"account_currency": "NULL",
	"party_amounts_from_base": "1",
	"is_return": "0",
	"is_opening": "0",
	"on_hold": "0",
	"return_against": "NULL",
	"adjustment_kind": "NULL",
	"updating": "0",
	**dict.fromkeys(_MONEY, "NULL"),
}
_ITEM_FIELDS = (
	"name, kind, voucher_type, voucher_no, posting_date, due_date, term_idx, party_type, party, "
	"account_currency, is_opening, return_against, adjustment_kind, "
	"amount_company, amount_account, open_company, open_account"
)
_ORDER = {"asc": "ASC", "desc": "DESC"}
_REVERSE = {"ASC": "DESC", "DESC": "ASC"}


@dataclass(frozen=True)
class ListSource:
	sql: str
	params: dict | tuple
	list_kind: str
	voucher_types_sql: str

	def execute(self, conn, chunk):
		"""Yield buffered request rows or stream from the dedicated export connection."""
		if conn is None or conn is frappe.db:
			rows = month_book._select(self.sql, self.params, as_dict=True)
			for offset in range(0, len(rows), chunk):
				yield rows[offset : offset + chunk]
			return

		with conn.cursor(SSDictCursor) as stream:
			stream.execute(self.sql, self.params)
			while rows := stream.fetchmany(chunk):
				yield rows


def list_source(gate, args, snap):
	"""Return the ordered SQL and its distinct-doctype query for the selected list."""
	if (
		args.company != gate.company
		or args.company != snap.company
		or args.side.capitalize() not in gate.allowed_sides
	):
		raise SideForbidden
	read = _ListRead(args, snap)
	return read.source(args.sort, args.order)


def build_list(gate, args):
	data, _, snap = overview.routed_read(
		gate, "get_list", args, lambda active, snap: _read_list(active, args, snap)
	)
	if snap is not None:
		overview.note_metrics(
			snap,
			source="job"
			if data["state"] == "calculating"
			else ("live" if args.kind in _BOOK_KINDS else "index"),
			rows=len(data.get("rows") or ()),
		)
	return data


@dataclass
class _Page:
	totals: payload.ListTotals | None = None
	rows: tuple = ()
	number: int = 1
	previous: str | None = None
	next: str | None = None
	job: dict | None = None


def _read_list(gate, args, snap):
	read = _ListRead(args, snap)
	side = args.side
	if read.side not in gate.allowed_sides:
		raise SideForbidden
	access = overview.read_access(gate, snap.build_version)
	candidates = overview.read_candidates(gate, snap, access, ("due", "posting", "open", "el_placement"))
	# Use the same membership sets for the refusal, side counts, and payload.
	hidden, sets = payload._scope(access[side], candidates, side, view=args.view)
	masks.refuse(args.kind, args.view, read.side, hidden, sets)

	if read.book and args.view == "due" and read.window is None:
		now = now_datetime()
		info = states.calendar_state(snap, read.side, read.ym, now, window_known=False)
		sort, order = read.sort(hidden, set().union(*sets.values()))
		return _response(read, access, candidates, sort, order, _Page(job=info.job))
	if not read.book and snap.open_state != "ready":
		sort, order = read.sort(hidden, sets["open"])
		job = states.check_progress(snap.company, now_datetime(), job_id=snap.job)
		return _response(read, access, candidates, sort, order, _Page(job=job))

	budget = constants.SYNC_ROWS_MAX
	spent, query, params, totals = _sync_totals(read, budget)
	if totals is not None:
		doctypes = totals.voucher_types
	elif args.view == "posting":
		doctypes = {read.invoice}
	else:
		doctypes = set().union(*sets.values()) | set(gate.voucher_doctypes) | {read.invoice}
	sort, order = read.sort(hidden, doctypes)
	foreign = None
	if args.view != "posting" and (args.sort == "party" or sort == "party"):
		masked = access[side]["masked"]
		foreign = masks.masked_foreign_master(read.side, masked)
		if foreign is not None:
			if args.sort == "party":
				sort, order = read.sort(masks.party_sort_hidden(hidden, masked, foreign), doctypes)
			else:
				sort, order = read.sort(hidden, doctypes, _NON_PARTY_SORTS)
				foreign = None
	if foreign is not None:
		if totals is None or totals.count > constants.DIRECT_LIST_MAX:
			raise PartySortMasked
		page = _direct_page(
			read, query, params, totals, sort, order, _binding(read, sort, order), masked_master=foreign
		)
	elif totals is None:
		page = _key_list_page(read, sort, order)
	elif totals.count > constants.DIRECT_LIST_MAX and key_lists.over_capacity(totals.count):
		page = _Capacity(totals)
	else:
		page = _page_rows(read, query, params, totals, sort, order)
	if isinstance(page, _Capacity):
		fallback_totals = totals if totals is not None else page.totals
		if fallback_totals is None:
			raise TemporarilyUnavailable
		sort, order, page = _capacity_page(read, hidden, fallback_totals)

	counts = {}
	if read.book and page.totals is not None:
		counts[side] = page.totals.count
		counts.update(_other_counts(read, access, candidates, budget - spent))
	return _response(read, access, candidates, sort, order, page, counts=counts)


@dataclass(frozen=True)
class _Capacity:
	totals: payload.ListTotals | None


def _sync_totals(read, budget):
	if _over_budget(read):
		return budget + 1, None, None, None
	try:
		spent = read.examined_bound(budget)
		if spent <= budget:
			query, params = read.query()
			return spent, query, params, _totals(query, params)
	except Exception as exc:
		if not statement_timeout(exc):
			raise
		spent = budget + 1
	_remember_over_budget(read)
	return spent, None, None, None


def _over_budget(read):
	try:
		marker = frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- site-prefixed budget key
			read.budget_key,
		)
		return bool(marker)
	except RedisError:
		return False


def _remember_over_budget(read):
	try:
		frappe.cache.set(  # nosemgrep: frappe-cache-breaks-multitenancy -- budget_key uses a site-prefixed company key, set the TTL marker
			read.budget_key,
			"1",
			ex=constants.OVER_BUDGET_TTL_S,
		)
	except RedisError:
		pass


def statement_timeout(exc):
	return isinstance(exc, frappe.QueryTimeoutError) or frappe.db.is_statement_timeout(exc)


def _other_counts(read, access, candidates, budget):
	counts = {}
	if budget <= 0:
		return counts
	for side, entry in access.items():
		if side == read.args.side:
			continue
		hidden, sets = payload._scope(entry, candidates, side, view=read.args.view)
		if masks.set_is_null(hidden, read.args.view, sets):
			continue
		other = _ListRead(replace(read.args, side=side), read.snap)
		if _over_budget(other) or (other.args.view == "due" and other.window is None):
			continue
		try:
			if other.examined_bound(budget) > budget:
				continue
			query, params = other.query()
			[count] = month_book._select(
				f"SELECT COUNT(*) AS count FROM ({query}) AS list_rows", params, as_dict=True
			)
		except Exception as exc:
			if not statement_timeout(exc):
				raise
			_remember_over_budget(other)
			continue
		counts[side] = count["count"]
	return counts


def _response(read, access, candidates, sort, order, page, *, counts=None):
	snap, args = read.snap, read.args
	now = now_datetime()
	state = "ready"
	if page.totals is None:
		if args.cursor:
			raise CursorStale
		state = "calculating"
	elif read.book and snap.state:
		state = states.calendar_state(snap, read.side, read.ym, now).state
	rows = [_row_input(row) for row in page.rows]
	currency = frappe.db.get_value("Company", snap.company, "default_currency")
	currency_formats = _currency_formats(rows, access[args.side]["hidden"], currency)
	head = payload.header(
		snap.company,
		state,
		access=access,
		today=snap.today,
		as_of=states.as_of(snap.state, now, live=read.book and page.totals is not None)["at"],
		job=page.job,
	)
	return payload.list_payload(
		head,
		kind=args.kind,
		side=args.side,
		currency=currency,
		p=read.precision,
		open_state=snap.open_state,
		counts=counts or {},
		totals=page.totals,
		rows=rows,
		formats=currency_formats,
		candidates=candidates,
		sort=sort,
		order=order,
		page=page.number,
		page_size=args.page_size,
		view=args.view,
		date=args.date,
		ym=args.ym,
		bucket=args.bucket,
		prev_cursor=page.previous,
		next_cursor=page.next,
	)


def _totals(query, params, *, statement_seconds=None):
	amounts = ", ".join(
		f"CAST(COALESCE(SUM({field}), 0) AS CHAR) AS {field}" for field in (*_AMOUNTS, "open_company")
	)
	sql = f"""
		SELECT voucher_type, COUNT(*) AS count, {amounts}
		FROM ({query}) AS list_rows GROUP BY voucher_type
	"""
	if statement_seconds is not None:
		rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- list builders use fixed SQL and schema index hints, values bound
			f"SET STATEMENT max_statement_time = %(list_seconds)s FOR {sql}",
			dict(params, list_seconds=statement_seconds),
			as_dict=True,
		)
	else:
		rows = month_book._select(sql, params, as_dict=True)
	return payload.ListTotals(
		sum(row["count"] for row in rows),
		*(nadd(*(row[field] for row in rows)) for field in (*_AMOUNTS, "open_company")),
		frozenset(row["voucher_type"] for row in rows),
	)


def _page_rows(read, query, params, totals, sort, order):
	binding = _binding(read, sort, order)
	date_keyset = not read.book and sort == "date"
	if date_keyset:
		keyset = {**binding, "mode": "keyset"}
		position = _keyset_position(read.args.cursor, keyset)
		if position is not None or totals.count > constants.DIRECT_LIST_MAX:
			return _keyset_page(read, totals, order, keyset, position)
	if totals.count > constants.DIRECT_LIST_MAX:
		return _key_list_page(read, sort, order)
	return _direct_page(read, query, params, totals, sort, order, binding)


def _binding(read, sort, order):
	args, snap = read.args, read.snap
	return {
		"user": frappe.session.user,
		"company": snap.company,
		"op": "get_list",
		"args": replace(args, sort=sort, order=order).digest(paging=False),
		"page_size": args.page_size,
		"cache_token": snap.state.cache_token if snap.state else None,
		"build_version": snap.build_version,
	}


def _direct_page(read, query, params, totals, sort, order, binding, *, masked_master=None):
	size = read.args.page_size
	ordered = read.ordered(sort, order)
	fields = (*key_records.FIELDS, *_sort_values(sort, read.day_field))
	sql = (
		_project(query, ordered)
		if masked_master
		else f"SELECT {', '.join(fields)} FROM ({query}) AS list_rows ORDER BY {ordered}"
	)
	limit = constants.DIRECT_LIST_MAX
	try:
		keys = month_book._select(
			f"{sql} LIMIT %(direct_limit)s", dict(params, direct_limit=limit + 1), as_dict=True
		)
	except Exception as exc:
		if masked_master and statement_timeout(exc):
			raise PartySortMasked from None
		raise
	if masked_master:
		# The sorted rows and their party types come from the same statement.
		types = frozenset(row["voucher_type"] for row in keys)
		if (
			len(keys) > limit
			or not types.issubset(totals.voucher_types)
			or any(row["party_type"] == masked_master for row in keys)
		):
			raise PartySortMasked
		totals = payload.ListTotals(
			len(keys),
			*(
				nadd(*(row[field] for row in keys if row[field] is not None))
				for field in (*_AMOUNTS, "open_company")
			),
			types,
		)
	elif len(keys) != totals.count:
		raise TemporarilyUnavailable
	digest = sha256(_canonical_json([[_stable(row[field]) for field in fields] for row in keys])).hexdigest()
	binding = {**binding, "mode": "direct", "digest": digest}
	number = _page_number(read.args.cursor, binding, totals.count, size)
	offset = (number - 1) * size
	selected = keys[offset : offset + size]
	if masked_master:
		rows = tuple(selected)
	else:
		rows = _rows_for_keys(read, [_row_key(row) for row in selected]) if selected else ()
	return _numbered_page(totals, rows, number, size, binding)


def _capacity_page(read, hidden, totals):
	sort, order = read.sort(hidden, totals.voucher_types, ("date",))
	binding = {**_binding(read, sort, order), "mode": "keyset"}
	if read.book:
		binding.update(mode="book-keyset", selection=read.selection_digest)
	position = _keyset_position(read.args.cursor, binding)
	page = _keyset_page(read, totals, order, binding, position)
	return sort, order, page


def _keyset_position(token, binding):
	if not token:
		return None
	try:
		return cursor.verify(token, binding)
	except CursorStale:
		return None


def _keyset_page(read, totals, order, binding, position):
	if position is None and read.args.cursor:
		raise CursorStale
	size = read.args.page_size
	reverse = bool(position and position["reverse"])
	anchor = position["anchor"] if position else None
	if read.book:
		query, params = read.query()
		order_by = read.ordered("date", order, reverse=reverse)
		where = key_lists.seek_clause(read, "date", order, anchor, params, reverse=reverse)
		sql = f"{_project(query)}{where} ORDER BY {order_by} LIMIT %(keyset_limit)s"
		params["keyset_limit"] = size + 1
	else:
		query, params = read.query(date_page=(order, reverse, anchor, size + 1))
		sql = _project(query, read.ordered("date", order, reverse=reverse))
	rows = month_book._select(sql, params, as_dict=True)
	extra = len(rows) > size
	rows = rows[:size]
	if position and not rows:
		raise CursorStale
	if reverse:
		rows.reverse()
	has_previous = bool(rows and (extra if reverse else position is not None))
	has_next = bool(rows and (position is not None if reverse else extra))
	pages = _page_count(totals.count, size)
	# Deletion before the anchor can shrink the list without invalidating the cursor.
	number = max(1, min(position["page"], pages - has_next)) if position else 1
	previous = (
		cursor.sign(binding, _anchor(read, rows[0], number - 1, True))
		if has_previous and number > 1
		else None
	)
	following = cursor.sign(binding, _anchor(read, rows[-1], number + 1, False)) if has_next else None

	return _Page(totals, rows, number, previous, following)


def _key_list_page(read, sort, order):
	selection = key_lists.bind(read, sort, order)
	result = key_lists.lookup(selection, sort)
	if result is None:
		return _Page(
			job={"progress": None, "queued": True, "retry_after_ms": constants.RETRY_AFTER_MS["queued"]}
		)

	if getattr(result, "too_large", False):
		return _Capacity(getattr(result, "totals", None))

	binding = {
		**selection.cursor_fields,
		"mode": "keys",
		"stamp": result.stamp,
		"page_size": read.args.page_size,
	}
	totals, size = result.totals, read.args.page_size
	number = _page_number(read.args.cursor, binding, totals.count, size)
	selected = key_lists.page(result, number, size)
	if not selected:
		if totals.count:
			raise CursorStale
		return _numbered_page(totals, (), number, size, binding)
	rows = _rows_for_keys(read, selected)
	return _numbered_page(totals, rows, number, size, binding)


def _rows_for_keys(read, selected, *, allow_missing=False):
	query, params = read.query(keys=selected, index="PRIMARY")
	columns = ", ".join(key_records.FIELDS)
	select = frappe.db.sql if allow_missing else month_book._select
	rows = select(
		f"{_project(query)} WHERE ({columns}) IN %(page_keys)s",
		dict(params, page_keys=tuple(selected)),
		as_dict=True,
	)
	by_key = {_row_key(row): row for row in rows}
	ordered = [by_key[tuple(key)] for key in selected if tuple(key) in by_key]
	if not allow_missing and len(ordered) != len(selected):
		raise CursorStale
	return ordered if allow_missing else tuple(ordered)


def _page_number(token, binding, count, size):
	number = cursor.verify(token, binding).get("page") if token else 1
	if type(number) is not int or not 1 <= number <= _page_count(count, size):
		raise CursorStale
	return number


def _page_count(count, size):
	return max(1, (count + size - 1) // size)


def _numbered_page(totals, rows, number, size, binding):
	previous = cursor.sign(binding, {"page": number - 1}) if number > 1 else None
	following = cursor.sign(binding, {"page": number + 1}) if number * size < totals.count else None
	return _Page(totals, rows, number, previous, following)


def _anchor(read, row, page, reverse):
	if read.book:
		return {"page": page, "reverse": reverse, "anchor": key_lists.position(read, "date", row)}
	return {
		"page": page,
		"reverse": reverse,
		"anchor": [_stable(row[read.day_field]), row["voucher_no"], row["term_idx"], row["row_id"]],
	}


class _ListRead:
	def __init__(self, args, snap):
		self.args = args
		self.snap = snap
		self.side = args.side.capitalize()
		self.invoice = INVOICE_DOCTYPE[self.side]
		self.book = args.kind in _BOOK_KINDS
		self.day_field = (
			"posting_date" if args.kind == "adjustments" or args.view == "posting" else "due_date"
		)
		self.ym = args.ym or (args.date or snap.today.isoformat())[:7]
		self.company = snap.company

	@cached_property
	def precision(self):
		return formats.share_precision(self.company)

	@cached_property
	def window(self):
		return due_book.window_for(self.snap.state, self.side, self.snap)

	@cached_property
	def _selection_fields(self):
		args = replace(self.args, sort=None, order=None)
		stamp = snapshot.stamp(self.company)
		generation = book_cache.generation_for(self.company, self.snap, self.ym) if self.book else None
		return (
			args.digest(paging=False),
			frappe.session.user,
			self.snap.today.isoformat(),
			tuple(_stable(value) for value in stamp or ()),
			generation,
			self.snap.open_state,
			sorted(getattr(self.snap.updating, "vouchers", ())),
		)

	@cached_property
	def selection_digest(self):
		fields = (*self._selection_fields, formats.settings_fp(self.company))
		return sha256(_canonical_json(fields)).hexdigest()

	@cached_property
	def budget_key(self):
		digest = sha256(_canonical_json(self._selection_fields)).hexdigest()
		return company_key(self.company, "list-over-budget", digest)

	@property
	def capacity_key(self):
		return company_key(self.company, "list-capacity", self.selection_digest)

	def examined_bound(self, budget):
		if budget <= 0:
			return 1
		if not self.book:
			if self.snap.open_state != "ready":
				return 0
			where, params = open_reads._list_scope(
				self.snap, self.side, self.args.kind, self.args.bucket, exclude_updating=False
			)
			index = _ITEM_RANGE_INDEX[self.day_field]
			[row] = month_book._select(
				f"SELECT COUNT(*) AS count FROM (SELECT 1 FROM `{ITEM_TABLE}` FORCE INDEX ({index}) "
				f"WHERE {where} LIMIT %(bound)s) AS list_bound",
				dict(params, bound=budget + 1),
				as_dict=True,
			)
			return row["count"]
		start, end = self._range()
		if self.args.view == "posting":
			return month_book.examined_bound(self.company, self.side, start, end, budget)
		return due_book.examined_bound(self.company, self.snap.state, self.side, start, end, budget)

	def sort(self, hidden, doctypes, allowed_sorts=_SORTS):
		hidden = dict(hidden)
		# Posting lists and adjustments always display their stored posting date.
		if self.day_field == "posting_date":
			hidden.pop("due_basis", None)
		elif self.args.view is None:
			# Dated open lists have already applied the membership refusal.
			hidden.pop("posting_basis", None)
		return masks.effective_sort(
			self.args.sort, self.args.order, hidden, doctypes, self.snap.open_state, allowed_sorts
		)

	def source(self, sort, order):
		query, params = self.query()
		kind = self.args.view if self.book else ("adjustments" if self.args.kind == "adjustments" else "open")
		return ListSource(
			_project(query, self.ordered(sort, order)),
			params,
			kind,
			f"SELECT DISTINCT voucher_type FROM ({query}) AS list_rows",
		)

	def ordered(self, sort, order, *, reverse=False):
		return _order_sql(sort, order, self.day_field, reverse=reverse)

	def query(self, *, keys=None, date_page=None, index=None):
		if index is not None and index not in _ITEM_INDEXES:
			raise ValueError("Invalid Open Item index")
		if self.book:
			return self._book_query(keys, index)
		if self.snap.open_state != "ready":
			raise TemporarilyUnavailable
		return self._open_query(keys, date_page, index)

	def _range(self):
		try:
			start = date.fromisoformat(self.args.date or f"{self.ym}-01")
			last = start if self.args.date else start.replace(day=monthrange(start.year, start.month)[1])
			return start, last + timedelta(days=1)
		except (OverflowError, ValueError):
			raise InvalidRequest from None

	def _book_query(self, keys, index, *, include_items=True):
		start, end = self._range()
		read = due_book._DueRead(self.company, self.side, start, end)
		params = read.params
		params.update(
			build=self.snap.build_version,
			open_build=self.snap.build_version,
			p=self.precision,
			undated=UNDATED,
		)
		if self.snap.open_state == "ready" and self.snap.updating.vouchers:
			params["pending"] = tuple(sorted(self.snap.updating.vouchers))

		if self.args.view == "posting":
			names = _key_names(keys, "invoice")
			query = _posting_query(self, read, names)
			return query, params

		window = self.window
		if window is None:
			raise TemporarilyUnavailable
		names = _key_names(keys, "term")
		terms = None
		if window is not due_book.Window.EMPTY and names != ():
			if names is None:
				read.set_window(window, self.snap.state)
				invoice_source = read.invoice_source(read.candidates())
			else:
				params["names"] = names
				invoice_source = read.invoice_source()
			term_query = due_book._term_query(read, invoice_source, detail=True)
			terms = _due_invoice_query(self, read, term_query)
		if not include_items:
			return terms, params

		scope = "company = %(company)s AND build_version = %(open_build)s AND side = %(side)s"
		where = f"{scope} AND kind = 'due' AND {due_book._DUE_RANGE}"
		if keys is not None:
			item_names = tuple(key[4] for key in keys if key[0] == "due")
			params["item_names"] = item_names or ("",)
			where += " AND name IN %(item_names)s"
		index = index or _ITEM_RANGE_INDEX["due_date"]
		item_selection = f"SELECT {_ITEM_FIELDS} FROM `{ITEM_TABLE}` FORCE INDEX ({index}) WHERE {where}"
		items = _item_query(self, read, item_selection)
		return (f"{terms} UNION ALL {items}" if terms else items), params

	def restricted_item_query(self, batch_query, fields):
		read = due_book._DueRead(self.company, self.side)
		params = read.params
		params["p"] = self.precision
		if self.book:
			params["start"], params["end"] = self._range()
			if self.snap.open_state == "ready" and self.snap.updating.vouchers:
				params["pending"] = tuple(sorted(self.snap.updating.vouchers))
			selected = f"kind = 'due' AND {due_book._DUE_RANGE}"
		else:
			selected, values = open_reads._list_scope(self.snap, self.side, self.args.kind, self.args.bucket)
			params.update(values)
		items = batch_query(f"{_ITEM_FIELDS}, ({selected}) AS selected")
		query = _item_query(self, read, items, with_selection=True)
		return _project(query, "due_date, row_id", fields=(*fields, "selected")), params

	def restricted_term_amounts(self, keys):
		read = due_book._DueRead(self.company, self.side)
		read.params.update(p=self.precision, names=tuple(sorted({key[0] for key in keys})), keys=tuple(keys))
		terms = _open_term_query(read, read.invoice_source())
		amounts = ", ".join(f"CAST({field} AS CHAR) AS {field}" for field in _AMOUNTS)
		return frappe.db.sql(
			f"SELECT voucher_no, term_idx, {amounts} FROM ({terms}) AS terms "
			"WHERE (voucher_no, term_idx) IN %(keys)s",
			read.params,
			as_dict=True,
		)

	def _open_query(self, keys, date_page, index):
		where, params = open_reads._list_scope(self.snap, self.side, self.args.kind, self.args.bucket)
		read = due_book._DueRead(self.company, self.side)
		params = {**read.params, **params, "undated": UNDATED, "p": self.precision}
		index = index or ("PRIMARY" if keys is not None else _ITEM_RANGE_INDEX[self.day_field])
		if keys is not None:
			where += " AND name IN %(item_names)s"
			params["item_names"] = tuple(key[4] for key in keys)
		selection = f"SELECT {_ITEM_FIELDS} FROM `{ITEM_TABLE}` FORCE INDEX ({index}) WHERE {where}"
		if date_page is not None:
			selection += _date_page_clause(self.day_field, params, *date_page)
		open_items = _item_query(self, read, selection, open_list=True)
		return open_items, params


def _posting_query(selection, read, names):
	side = selection.side
	party, _, on_hold = month_book._PARTY_FIELDS[side]
	source = month_book._posting_source(selection.company, side, by_name=names is not None)
	if names is not None:
		read.params["names"] = names or ("",)
	base = ("inv.base_net_total", "inv.base_grand_total", month_book.total_amount_sql("inv"))
	transaction = ("inv.net_total", "inv.grand_total", month_book._effective_total_sql("inv", ""))
	party_amounts = {
		field: f"IF(inv.currency = inv.party_account_currency, {a}, {b})"
		for field, a, b in zip(_PARTY_AMOUNTS, transaction, base, strict=True)
	}
	from_base = "NOT (inv.currency <=> inv.party_account_currency) OR inv.currency IS NULL"
	term_count = """IF(inv.is_return, 1, GREATEST(1, (
		SELECT COUNT(*) FROM `tabPayment Schedule` ps WHERE ps.parent = inv.name AND ps.parenttype = %(doctype)s
	)))"""
	return f"""SELECT {
		_columns(
			row_kind="'invoice'",
			voucher_type="%(doctype)s",
			voucher_no="inv.name",
			posting_date="inv.posting_date",
			due_date="inv.due_date",
			term_count=term_count,
			party_type="%(party_type)s",
			party=f"inv.{party}",
			party_name=f"inv.{party}_name",
			account_currency="inv.party_account_currency",
			party_amounts_from_base=from_base,
			is_return="inv.is_return",
			is_opening="inv.is_opening = 'Yes'",
			on_hold=on_hold,
			return_against="inv.return_against",
			updating=_pending(read.params, "%(doctype)s", "inv.name"),
			open_company=_invoice_open(selection, "inv", "name", "open_company", read.params),
			open_account=_invoice_open(selection, "inv", "name", "open_account", read.params),
			**dict(zip(_AMOUNTS, base, strict=True)),
			**party_amounts,
		)
	} {source}"""


def _due_invoice_query(selection, read, query):
	fields = {
		field: f"term.{field}"
		for field in (
			"voucher_type",
			"voucher_no",
			"posting_date",
			"due_date",
			"term_idx",
			"term_count",
			"party_type",
			"party",
			"party_name",
			"is_return",
			"on_hold",
			"return_against",
			*_AMOUNTS,
			*_PARTY_AMOUNTS,
		)
	}
	return f"""SELECT {
		_columns(
			row_kind="'term'",
			**fields,
			is_opening="term.is_opening = 'Yes'",
			account_currency="term.party_account_currency",
			party_amounts_from_base="NOT COALESCE(inv.currency = term.party_account_currency, 0)",
			updating=_pending(read.params, "term.voucher_type", "term.voucher_no"),
			open_company=_invoice_open(
				selection, "term", "voucher_no", "open_company", read.params, term=True
			),
			open_account=_invoice_open(
				selection, "term", "voucher_no", "open_account", read.params, term=True
			),
		)
	} FROM ({query}) AS term
	LEFT JOIN {read.invoice} inv ON inv.name = term.voucher_no AND inv.company = %(company)s"""


def _invoice_open(selection, alias, name, field, params, *, term=False):
	if selection.snap.open_state != "ready":
		return "NULL"
	build = "open_build" if term else "build"
	term_scope = f" AND oi.term_idx = {alias}.term_idx" if term else ""
	pending = _pending(params, "%(doctype)s", f"{alias}.{name}")
	return f"""CASE WHEN {pending} THEN NULL WHEN {alias}.is_return THEN 0 ELSE COALESCE((
		SELECT SUM(oi.{field}) FROM `{ITEM_TABLE}` oi FORCE INDEX (company_build_voucher)
		WHERE oi.company = %(company)s AND oi.build_version = %({build})s AND oi.side = %(side)s
			AND oi.voucher_type = %(doctype)s AND oi.voucher_no = {alias}.{name} AND oi.kind = 'term'{term_scope}
	), 0) END"""


def _item_query(selection, read, item_selection, *, open_list=False, with_selection=False):
	company_amount = "oi.amount_company"
	party_amount = "oi.amount_account"
	joins = """
		LEFT JOIN `tabCustomer` c ON oi.party_type = 'Customer' AND c.name = oi.party
		LEFT JOIN `tabSupplier` s ON oi.party_type = 'Supplier' AND s.name = oi.party
	"""
	prefix = ""
	amounts = dict.fromkeys(_AMOUNTS, company_amount)
	party_amounts = dict.fromkeys(_PARTY_AMOUNTS, party_amount)
	on_hold, term_count, from_base = "0", "1", "0"
	is_return = "COALESCE(oi.adjustment_kind = 'return', 0)"
	if open_list and selection.args.kind != "adjustments":
		# Take invoice terms by name, then match the stored Open Item term index.
		params_source = read.invoice_source(
			"SELECT DISTINCT voucher_no AS name FROM items WHERE kind = 'term' AND voucher_type = %(doctype)s"
		)
		term_query = _open_term_query(read, params_source)
		prefix = f"WITH items AS ({item_selection}) "
		item_selection = f"SELECT {_ITEM_FIELDS} FROM items"
		joins += f"""
			LEFT JOIN ({term_query}) term ON oi.kind = 'term' AND oi.voucher_type = term.voucher_type
				AND oi.voucher_no = term.voucher_no AND oi.term_idx = term.term_idx
			LEFT JOIN {read.invoice} inv ON inv.name = term.voucher_no AND inv.company = %(company)s
		"""
		amounts = {field: f"IF(oi.kind = 'term', term.{field}, {value})" for field, value in amounts.items()}
		party_amounts = {
			field: f"IF(oi.kind = 'term', term.{field}, {value})" for field, value in party_amounts.items()
		}
		on_hold, term_count = "COALESCE(term.on_hold, 0)", "COALESCE(term.term_count, 1)"
		from_base = "oi.kind = 'term' AND NOT COALESCE(inv.currency = oi.account_currency, 0)"
		is_return = "COALESCE(term.is_return, 0)"

	if selection.args.kind == "adjustments":
		amounts.update(net="NULL", grand="NULL")
		party_amounts.update(party_net="NULL", party_grand="NULL")
	pending = _pending(read.params, "oi.voucher_type", "oi.voucher_no")
	ready = selection.snap.open_state == "ready"
	selected = ", oi.selected" if with_selection else ""
	return f"""{prefix}SELECT {
		_columns(
			row_id="oi.name",
			row_kind="oi.kind",
			voucher_type="oi.voucher_type",
			voucher_no="oi.voucher_no",
			posting_date="oi.posting_date",
			due_date="oi.due_date",
			term_idx="oi.term_idx",
			term_count=term_count,
			party_type="oi.party_type",
			party="oi.party",
			party_name="COALESCE(c.customer_name, s.supplier_name, oi.party)",
			account_currency="oi.account_currency",
			party_amounts_from_base=from_base,
			is_return=is_return,
			is_opening="oi.is_opening",
			on_hold=on_hold,
			return_against="oi.return_against",
			adjustment_kind="oi.adjustment_kind",
			updating=pending if ready and not open_list else "0",
			open_company=f"IF({pending}, NULL, oi.open_company)" if ready else "NULL",
			open_account=f"IF({pending}, NULL, oi.open_account)" if ready else "NULL",
			**amounts,
			**party_amounts,
		)
	}{selected} FROM ({item_selection}) oi {joins}"""


def _open_term_query(read, source):
	# The open-item selection already used the stored date.
	return (
		due_book._term_query(read, source, detail=True).strip().removesuffix(f" WHERE {due_book._DUE_RANGE}")
	)


def _columns(**overrides):
	return ", ".join(f"{expression} AS {name}" for name, expression in {**_COLUMNS, **overrides}.items())


def _project(query, order=None, *, fields=_COLUMNS):
	columns = ", ".join(f"CAST({field} AS CHAR) AS {field}" if field in _MONEY else field for field in fields)
	return f"SELECT {columns} FROM ({query}) AS list_rows" + (f" ORDER BY {order}" if order else "")


def _pending(values, doctype, name):
	return f"({doctype}, {name}) IN %(pending)s" if "pending" in values else "0"


def _key_names(keys, kind):
	if keys is None:
		return None
	return tuple(dict.fromkeys(key[2] for key in keys if key[0] == kind))


def _sort_values(sort, day):
	return {
		"date": (day,),
		"outstanding": ("updating", "open_company"),
		"party": ("party_name", "party"),
		"voucher": (),
	}[sort]


def _order_sql(sort, order, day, *, reverse=False, raw=False):
	direction = _ORDER[order]
	ascending = "DESC" if reverse else "ASC"
	if reverse:
		direction = _REVERSE[direction]
	date_rank = f"({day} IS NULL OR {day} = %(undated)s)"
	date_value = f"CASE WHEN {date_rank} THEN NULL ELSE {day} END"
	value = {
		"date": f"{date_rank} {ascending}, {date_value} {direction}, ",
		"outstanding": f"updating ASC, ABS(list_rows.open_company) {direction}, ",
		"party": f"party_name {direction}, party {direction}, ",
		"voucher": "",
	}[sort]
	row_id = "name" if raw else "row_id"
	return (
		f"{value}voucher_no {ascending}, term_idx {ascending}, {row_id} {ascending}, voucher_type {ascending}"
	)


def _date_page_clause(day, params, order, reverse, anchor, limit):
	condition = ""
	if anchor is not None:
		last, params["after_voucher"], params["after_term"], params["after_name"] = anchor
		tie_op = "<" if reverse else ">"
		date_op = ">" if (order == "asc") != reverse else "<"
		tie = (
			f"(voucher_no {tie_op} %(after_voucher)s OR (voucher_no = %(after_voucher)s "
			f"AND (term_idx {tie_op} %(after_term)s OR (term_idx = %(after_term)s AND name {tie_op} %(after_name)s))))"
		)
		undated = f"({day} IS NULL OR {day} = %(undated)s)"
		dated = f"({day} IS NOT NULL AND {day} != %(undated)s)"
		if last is None or last == UNDATED.isoformat():
			condition = f" AND (({undated} AND {tie})" + (f" OR {dated})" if reverse else ")")
		else:
			params["after_day"] = last
			condition = (
				f" AND (({dated} AND ({day} {date_op} %(after_day)s OR ({day} = %(after_day)s AND {tie})))"
				+ (")" if reverse else f" OR {undated})")
			)
	params["keyset_limit"] = limit
	return f"{condition} ORDER BY {_order_sql('date', order, day, reverse=reverse, raw=True)} LIMIT %(keyset_limit)s"


def _row_key(row):
	return key_records.row_key(row)


def _stable(value):
	if hasattr(value, "isoformat"):
		return value.isoformat()
	if isinstance(value, Decimal):
		return format(value, "f")
	return value


def _row_input(row):
	due = row["due_date"]
	currency = row["account_currency"]
	return {
		**row,
		"due_date": None if due == UNDATED else due,
		"party_amounts_from_base": bool(row["party_amounts_from_base"]),
		"company": {**{field: row[field] for field in _AMOUNTS}, "outstanding": row["open_company"]},
		"party_currency": {
			"currency": currency,
			**{field: row[f"party_{field}"] for field in _AMOUNTS},
			"outstanding": row["open_account"],
		}
		if currency
		else None,
	}


def _currency_formats(rows, hidden, company_currency):
	codes = {
		row["party_currency"]["currency"]
		for row in rows
		if row["party_currency"]
		and row["party_currency"]["currency"] != company_currency
		and row["voucher_type"] not in hidden.get("party_currency", ())
	}
	return {code: formats.currency_block(code) for code in sorted(codes)}
