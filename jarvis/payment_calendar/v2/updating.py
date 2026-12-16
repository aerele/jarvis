"""Voucher changes that the current open index has not applied (I-3)."""

import json
from dataclasses import dataclass
from datetime import date, datetime
from time import monotonic
from uuid import uuid4

import frappe

from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import book_month, change_sources, ledger_reads, metrics, state
from jarvis.payment_calendar.open_index.constants import DOCTYPE_OPEN_ITEM, INVOICE_DOCTYPE, PS_PARENT_CHUNK
from jarvis.payment_calendar.open_index.jobs import major
from jarvis.payment_calendar.v2 import constants, jobs, snapshot
from jarvis.payment_calendar.v2.keys import updating_key

_PLE_TABLE = "tabPayment Ledger Entry"
_ITEM_TABLE = f"tab{DOCTYPE_OPEN_ITEM}"
_INVOICES = tuple(INVOICE_DOCTYPE.values())
_FIRST_CHANGE = datetime(1000, 1, 1)
_FIELDS = ("name", "change", "voucher_type", "voucher_no", "against_voucher_type", "against_voucher_no")
_REVISION_PREFIX = b'{"revision":"'


@dataclass(frozen=True)
class UpdatingSet:
	vouchers: frozenset[tuple[str, str]]
	months: frozenset[date]
	high_water: tuple[datetime, str] | None
	rows_capped: bool


@dataclass(frozen=True)
class TooLarge:
	ple_wm: datetime | None


@dataclass(frozen=True)
class _StoredRows:
	rows: tuple[dict, ...]
	high_water: tuple[datetime, str] | None
	ple_wm: datetime | None


def resolved(company, state, seen, snap, *, conn=None):
	stored = _load(company, snap.build_version)
	if isinstance(stored, TooLarge):
		return None if _older(stored.ple_wm, state.ple_wm) else stored
	if stored is None or _older(state.ple_wm, stored.ple_wm):
		return None
	floor = _tail_floor(state, stored.high_water)
	return _bounded(company, state, seen, floor, constants.UPDATING_READ_CAP, stored=stored, conn=conn)


def inline(snap, cap, *, conn=None):
	if snap.state is None:
		return None
	return _bounded(snap.company, snap.state, snap.seen, _floor(snap.state), cap, conn=conn)


def revision(company, build_version):
	"""Read the resolver's revision without fetching the stored PLE rows."""
	end = len(_REVISION_PREFIX) + 32
	header = frappe.cache.getrange(updating_key(company, build_version), 0, end - 1)
	return header[len(_REVISION_PREFIX) :].decode() if header.startswith(_REVISION_PREFIX) else None


def resolve(company, build_version):
	"""Read bounded pages and publish only a complete result for the requested build."""
	start = monotonic()
	failure = jobs.read_job_failure_key(company, "updating", build_version)
	stored_bytes = 0

	def scan():
		current, seen = snapshot.index_state(company)
		if current is None or current.build_version != build_version:
			return None
		return _scan(company, current, seen)

	try:
		result = _scan_in_transaction(lambda: snapshot.consistent(company, scan))
		if result is not None:
			payload, too_large = result
			value = _REVISION_PREFIX + uuid4().hex.encode() + b'",' + payload[1:]
			frappe.cache.set(  # nosemgrep: frappe-cache-breaks-multitenancy -- updating_key adds the site prefix, store raw revision and payload with a TTL
				updating_key(company, build_version),
				value,
				ex=constants.UPDATING_KEY_TTL_S,
			)
			stored_bytes = len(value)
			jobs.clear_read_job_failure(failure)
			if too_large:
				metrics.queue_alert("updating_cap", company, "stored_rows_over_byte_cap")
	except Exception as exc:
		jobs.read_job_failed(company, "updating", failure, exc)
		if isinstance(exc, TIMEOUTS):
			raise
	finally:
		try:
			metrics.flush_alerts()
		finally:
			metrics.metrics_line(
				"updating", company, ms=int((monotonic() - start) * 1000), bytes=stored_bytes
			)


def _scan_in_transaction(read):
	db = frappe.db
	statement_timeout = db.get_execution_timeout()
	try:
		db.set_execution_timeout(constants.STATEMENT_MAX_S)
		return read()
	finally:
		db.rollback()
		db.set_execution_timeout(statement_timeout)


def _bounded(company, current, seen, floor, cap, *, stored=None, conn=None):
	if _count_rows(company, floor, cap + 1, conn=conn) > cap:
		return None

	kept = _unapplied_by_name(current, seen, stored.rows) if stored else {}
	high_water = stored.high_water if stored else None
	read = 0
	for page in _pages(company, floor, conn=conn, cap=cap + 1):
		read += len(page.rows)
		if read > cap:
			return None  # READ COMMITTED can see inserts after the count.
		_merge(kept, current, seen, page.rows)
		high_water = _latest(high_water, page.last)

	keys = {
		(row[type_field], row[name_field])
		for row in kept.values()
		for type_field, name_field in (
			("voucher_type", "voucher_no"),
			("against_voucher_type", "against_voucher_no"),
		)
		if row[type_field] and row[name_field]
	}
	keys.update(_other_vouchers(company, current, conn=conn))
	keys.update(_originals(company, keys, conn=conn))
	return UpdatingSet(frozenset(keys), frozenset(_months(company, keys, conn=conn)), high_water, False)


def _scan(company, current, seen):
	stored = _load(company, current.build_version)
	if isinstance(stored, TooLarge) and not _older(stored.ple_wm, current.ple_wm):
		return None
	if not isinstance(stored, _StoredRows) or _older(current.ple_wm, stored.ple_wm):
		stored = _StoredRows((), None, None)
	rows = _unapplied_by_name(current, seen, stored.rows)
	encoded_stored = {name: _encode_row(row) for name, row in rows.items()}
	encoded_tail = {}
	tail_bytes = 0
	high_water = stored.high_water
	wm = _iso(current.ple_wm)
	for page in _pages(company, _tail_floor(current, high_water)):
		high_water = _latest(high_water, page.last)
		for row in page.rows:
			name = row["name"]
			encoded_stored.pop(name, None)
			if previous := encoded_tail.pop(name, None):
				tail_bytes -= len(previous) + 1
		for row in state.unapplied(current, seen, page.rows):
			value = _encode_row(row)
			encoded_tail[row["name"]] = value
			tail_bytes += len(value) + 1
		if tail_bytes > constants.UPDATING_STORE_MAX_BYTES:
			return _json({"too_large": True, "ple_wm": wm}), True
	header = _json({"high_water": (_iso(high_water[0]), high_water[1]) if high_water else None, "ple_wm": wm})
	payload = (
		header[:-1] + b',"rows":[' + b",".join((*encoded_stored.values(), *encoded_tail.values())) + b"]}"
	)
	if len(payload) + len(_REVISION_PREFIX) + 33 > constants.UPDATING_STORE_MAX_BYTES:
		return _json({"too_large": True, "ple_wm": wm}), True
	return payload, False


def _pages(company, floor, *, conn=None, cap=None):
	after = None
	change_index = _change_index(conn) if conn is not None else None
	while cap is None or cap > 0:
		limit = change_sources.PAGE_LIMIT if cap is None else min(cap, change_sources.PAGE_LIMIT)
		page = (
			change_sources.read_ple(company, floor, after=after, limit=limit)
			if conn is None
			else _dedicated_ple(company, floor, after, limit, conn, change_index)
		)
		if page.rows:
			yield page
		if not page.more:
			return
		after = page.last
		if cap is not None:
			cap -= len(page.rows)


def _count_rows(company, floor, limit, *, conn):
	column, index = _change_index(conn)
	rows = snapshot.select(
		f"SET STATEMENT max_statement_time = {constants.SYNC_STATEMENT_S} FOR "
		f"SELECT COUNT(*) AS row_count FROM (SELECT 1 FROM `{_PLE_TABLE}` FORCE INDEX (`{index}`) "
		f"WHERE company = %s AND `{column}` >= %s LIMIT %s) AS capped_ple",
		(company, floor, limit),
		conn=conn,
	)
	return rows[0].row_count


def _dedicated_ple(company, floor, after, limit, conn, change_index):
	column, index = change_index
	where = f"company = %(company)s AND `{column}` >= %(floor)s"
	params = {"company": company, "floor": floor, "limit": limit}
	if after:
		params["change"], params["name"] = after
		where += f" AND (`{column}` > %(change)s OR (`{column}` = %(change)s AND name > %(name)s))"
	rows = snapshot.select(
		f"SELECT name, `{column}` AS `change`, voucher_type, voucher_no, "
		f"against_voucher_type, against_voucher_no FROM `{_PLE_TABLE}` FORCE INDEX (`{index}`) "
		f"WHERE {where} ORDER BY `{column}`, name LIMIT %(limit)s",
		params,
		conn=conn,
	)
	last = (rows[-1]["change"], rows[-1].name) if rows else None
	return change_sources.ChangePage(rows=rows, last=last, more=len(rows) == limit)


def _change_index(conn):
	if conn is None:
		column = change_sources.change_column(change_sources.PLE)
		return column, change_sources._COLUMN_OK[(frappe.local.site, column)].replace("`", "``")

	column = "modified" if major() == "15" else "creation"
	indexes = snapshot.select(
		f"SHOW INDEX FROM `{_PLE_TABLE}` WHERE Column_name = %s AND Seq_in_index = 1",
		(column,),
		conn=conn,
	)
	if not indexes:
		raise change_sources.SourceContractUnavailable("The PLE change index is missing")
	return column, indexes[0].Key_name.replace("`", "``")


def _other_vouchers(company, current, *, conn):
	floor = _floor(current)
	if conn is None:
		keys = change_sources.read_unreconcile(company, floor).keys
	else:
		rows = snapshot.select(
			"SELECT u.voucher_type, u.voucher_no FROM `tabUnreconcile Payment` u "
			"WHERE u.company = %(company)s AND u.docstatus = 1 AND u.modified >= %(floor)s "
			"UNION ALL SELECT e.reference_doctype, e.reference_name FROM `tabUnreconcile Payment` u "
			"JOIN `tabUnreconcile Payment Entries` e ON e.parent = u.name AND e.parenttype = 'Unreconcile Payment' "
			"WHERE u.company = %(company)s AND u.docstatus = 1 AND u.modified >= %(floor)s",
			{"company": company, "floor": floor},
			conn=conn,
		)
		keys = {(row.voucher_type, row.voucher_no) for row in rows}
	vouchers = {(doctype, name) for doctype, name in keys if doctype in _INVOICES and name}
	if current.build_version:
		rows = snapshot.select(
			f"SELECT DISTINCT voucher_type, voucher_no FROM `{_ITEM_TABLE}` "
			"FORCE INDEX (company_build_side_kind_open) "
			"WHERE company = %s AND build_version = %s AND side IN %s AND kind = 'breach'",
			(company, current.build_version, tuple(INVOICE_DOCTYPE)),
			conn=conn,
		)
		vouchers.update((row.voucher_type, row.voucher_no) for row in rows)
	return vouchers


def _originals(company, keys, *, conn):
	originals = set()
	for doctype, params in _invoice_batches(company, keys):
		if conn is None:
			folded = ledger_reads.returns_against(company, doctype, params["names"])
			originals.update((doctype, name) for name in folded.values())
			continue
		rows = snapshot.select(
			f"SELECT return_against FROM `tab{doctype}` "
			"WHERE name IN %(names)s AND company = %(company)s AND docstatus = 1 AND is_return = 1 "
			"AND update_outstanding_for_self = 0 AND IFNULL(return_against, '') != ''",
			params,
			conn=conn,
		)
		originals.update((doctype, row.return_against) for row in rows)
	return originals


def _months(company, keys, *, conn):
	if conn is None:
		return book_month.months_of(company, keys)
	months = set()
	for doctype, params in _invoice_batches(company, keys):
		rows = snapshot.select(
			f"SELECT inv.posting_date, inv.due_date FROM `tab{doctype}` inv "
			"WHERE inv.name IN %(names)s AND inv.company = %(company)s AND inv.docstatus IN (1, 2) "
			f"UNION ALL SELECT NULL, ps.due_date FROM `tab{doctype}` inv JOIN `tabPayment Schedule` ps "
			"ON ps.parent = inv.name AND ps.parenttype = %(doctype)s "
			"WHERE inv.name IN %(names)s AND inv.company = %(company)s AND inv.docstatus IN (1, 2)",
			params,
			conn=conn,
		)
		for row in rows:
			months.update(day.replace(day=1) for day in (row.posting_date, row.due_date) if day)
	return months


def _invoice_batches(company, keys):
	for doctype in _INVOICES:
		names = sorted(name for kind, name in keys if kind == doctype)
		for start in range(0, len(names), PS_PARENT_CHUNK):
			yield (
				doctype,
				{"company": company, "doctype": doctype, "names": names[start : start + PS_PARENT_CHUNK]},
			)


def _load(company, build_version):
	value = frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- updating_key adds the site prefix, read the raw revision and payload
		updating_key(company, build_version),
	)
	if value is None:
		return None
	try:
		doc = json.loads(value)
		wm = _parse(doc["ple_wm"])
		if doc.get("too_large") is True:
			return TooLarge(wm)
		water = doc["high_water"]
		high_water = (datetime.fromisoformat(water[0]), water[1]) if water else None
		rows = tuple(dict(zip(_FIELDS, fields, strict=True)) for fields in doc["rows"])
		for row in rows:
			row["change"] = datetime.fromisoformat(row["change"])
		return _StoredRows(rows, high_water, wm)
	except (KeyError, ValueError, TypeError):
		return None


def _unapplied_by_name(current, seen, rows):
	return {row["name"]: row for row in state.unapplied(current, seen, rows)}


def _merge(kept, current, seen, rows):
	for row in rows:
		kept.pop(row["name"], None)
	kept.update(_unapplied_by_name(current, seen, rows))


def _floor(current):
	return change_sources.run_from(current.ple_wm) if current.ple_wm else _FIRST_CHANGE


def _tail_floor(current, high_water):
	floor = _floor(current)
	return max(floor, high_water[0] - constants.UPDATING_TAIL_SLACK) if high_water else floor


def _latest(a, b):
	return max(a, b) if a and b else a or b


def _older(a, b):
	return b is not None and (a is None or a < b)


def _iso(value):
	return value.isoformat() if value is not None else None


def _parse(value):
	return datetime.fromisoformat(value) if value is not None else None


def _encode_row(row):
	return _json([_iso(row[key]) if key == "change" else row[key] for key in _FIELDS])


def _json(value):
	return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()
