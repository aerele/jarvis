"""Check Payment Calendar export requests and return CSV or queue work."""

import json
from dataclasses import replace
from datetime import timedelta
from hmac import compare_digest
from secrets import token_hex

import frappe
from frappe.core.doctype.access_log.access_log import make_access_log
from frappe.email.doctype.email_account.email_account import EmailAccount
from frappe.utils import now_datetime
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError

from jarvis.payment_calendar import pcal_gate
from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE
from jarvis.payment_calendar.open_index.jobs import company_hash
from jarvis.payment_calendar.v2 import (
	constants,
	csv_writer,
	export_job,
	http,
	jobs,
	keys,
	lists,
	masks,
	month_book,
	open_reads,
	payload,
	restricted,
	snapshot,
	switches,
)
from jarvis.payment_calendar.v2.args import _METHOD_FIELDS, _canonical_json
from jarvis.payment_calendar.v2.errors import (
	ExportNotPermitted,
	HiddenByMask,
	NotFoundOrExpired,
	PcalExportRateLimited,
	SideForbidden,
	TemporarilyUnavailable,
)

# Same atomic counter as chat/export.py. Keep chat's rendering imports off this path.
_RATE_COUNTER = """
local count = redis.call('INCR', KEYS[1])
if count == 1 or redis.call('TTL', KEYS[1]) < 0 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return count
"""
_CREATE_REQUEST = """
local holder = redis.call('GET', KEYS[1])
if holder then
	local status = redis.call('HGET', ARGV[1] .. holder, 'state')
	if status and status ~= 'complete' and status ~= 'failed' then
		return 0
	end
	redis.call('DEL', KEYS[1])
end
if redis.call('EXISTS', KEYS[2]) == 1 then
	return -1
end
redis.call('SET', KEYS[1], ARGV[2], 'NX', 'EX', ARGV[3])
redis.call('HSET', KEYS[2], unpack(ARGV, 5))
redis.call('EXPIRE', KEYS[2], ARGV[4])
return 1
"""
_REDIS_ERRORS = (RedisConnectionError, RedisTimeoutError)


def rate_limit(user):
	"""Count an admitted request before the list source reads."""
	try:
		count = frappe.cache.eval(_RATE_COUNTER, 1, keys.export_rl_key(user), constants.EXPORT_RL_WINDOW_S)
	except _REDIS_ERRORS:
		raise TemporarilyUnavailable from None
	if count > constants.EXPORT_RL_COUNT:
		raise PcalExportRateLimited


def export_list(gate, args):
	"""Export the whole selected list for the current actor."""
	side = args.side.capitalize()
	invoice = INVOICE_DOCTYPE[side]

	stamp = now_datetime()
	slug = csv_writer.file_slug(args, stamp)
	csv, rows = _read_export(gate, args, side, invoice)
	filters = {field: getattr(args, field) for field in _METHOD_FIELDS["export_list"]}
	args_json = _canonical_json(filters).decode()
	if csv is None:
		data = _background(gate.actor, filters, args_json, rows, stamp)
		source = "job"
	else:
		frappe.response.update(type="csv", doctype=slug, result=csv)
		http.mark_csv(slug)
		data = None
		source = "live" if args.kind in ("day", "month") else "index"
	fields = getattr(frappe.local, "pcal_v2_metrics", None)
	if fields is not None:
		fields.update(source=source, rows=rows)
	audit = {key: value for key, value in filters.items() if key != "company"}
	audit["company_hash"] = company_hash(gate.company)
	make_access_log(
		doctype=invoice,
		report_name=slug,
		file_type="CSV",
		method="Export",
		filters=_canonical_json(audit).decode(),
	)
	return data


def export_status(export_id) -> dict:
	raw = _owned_export(export_id)
	try:
		selection = json.loads(raw[b"args"])
		company = selection["company"]
		side = selection["side"]
	except (KeyError, TypeError, ValueError):
		raise frappe.PermissionError from None
	if not isinstance(company, str) or not company.strip() or "\x00" in company:
		raise frappe.PermissionError
	if side not in ("receivable", "payable"):
		raise frappe.PermissionError
	if side.capitalize() not in pcal_gate.entry(company).allowed_sides:
		raise SideForbidden
	export_job.kick(export_id)
	raw = _owned_export(export_id)
	state = raw[b"state"].decode()
	complete = state == "complete"
	file_url = _status_text(raw, b"file_url") if complete else None
	if complete and not export_job.retained_export_file(file_url, owner=frappe.session.user):
		raise NotFoundOrExpired
	cause = _status_text(raw, b"cause") if state == "failed" else None
	return {
		"export_id": export_id,
		"state": state,
		"progress": int(raw[b"progress"])
		if state in ("running", "complete") and b"progress" in raw
		else None,
		"rows": int(raw[b"rows"]),
		"file_name": _status_text(raw, b"file_name") if complete else None,
		"file_url": file_url,
		"expires_at": _status_text(raw, b"expires_at") if complete else None,
		"code": _status_text(raw, b"code") if state == "failed" else None,
		**({"cause": cause} if cause else {}),
	}


def _owned_export(export_id):
	try:
		raw = frappe.cache.execute_command("HGETALL", keys.export_status_key(export_id))
	except _REDIS_ERRORS:
		raise TemporarilyUnavailable from None
	owner = raw.get(b"owner", b"")
	if not compare_digest(owner, keys.user_hash(frappe.session.user).encode()):
		raise NotFoundOrExpired
	return raw


def _read_export(gate, args, side, invoice):
	company = gate.company
	stamp = snapshot.stamp(company)
	for attempt in range(2):
		if side not in gate.allowed_sides:
			raise SideForbidden
		_check_invoice_export(invoice)
		allowed, _reasons = pcal_gate.unrestricted(company, snapshot.build_version(stamp))
		csv, rows, current = snapshot.consistent(
			company, lambda: _read_current(gate, args, side, allowed, stamp)
		)
		if current == stamp:
			return csv, rows
		if attempt == 0:
			stamp = current
			gate = pcal_gate.entry(company)
	raise TemporarilyUnavailable


def _read_current(gate, args, side, allowed, stamp):
	current = snapshot.stamp(gate.company)
	if current != stamp:
		return None, 0, current
	snap = open_reads.snapshot(gate.company)
	if snap.build_version != snapshot.build_version(stamp):
		return None, 0, snapshot.changed_stamp(gate.company, stamp)

	source = lists.list_source(gate, args, snap)
	if not allowed:
		# The job checks export rights and counts rows after applying the row gates.
		return None, 0, stamp

	read = lists._ListRead(args, snap)
	budget = constants.SYNC_ROWS_MAX
	try:
		if read.examined_bound(budget) > budget:
			return None, 0, stamp
	except Exception as exc:
		if not lists.statement_timeout(exc):
			raise
		return None, 0, stamp

	voucher_types = _select_for_inline_export(source.voucher_types_sql, source.params)
	if voucher_types is None:
		return None, 0, stamp
	doctypes = {doctype for (doctype,) in voucher_types}
	indexed_masks = pcal_gate.indexed_master_masks(gate.company, side, snap.build_version)
	hidden = _hidden_map(gate, side, doctypes, indexed_masks=indexed_masks)
	_refuse_mask(gate, args, side, snap, hidden)

	count = _select_for_inline_export(f"SELECT COUNT(*) FROM ({source.sql}) AS export_rows", source.params)
	if count is None:
		return None, 0, stamp
	rows = count[0][0]
	if rows > constants.LARGE_EXPORT_ROWS:
		return None, rows, stamp

	sort, order = read.sort(hidden, doctypes)
	if (sort, order) != (args.sort, args.order):
		source = lists.list_source(gate, replace(args, sort=sort, order=order), snap)
	body, written = _small_csv(gate, args, snap, source, doctypes, hidden, read, (sort, order), indexed_masks)
	return body, written, stamp


def _select_for_inline_export(sql, params):
	"""Return None on a statement timeout so the caller can queue the export."""
	try:
		return month_book._select(sql, params)
	except Exception as exc:
		if not frappe.db.is_statement_timeout(exc):
			raise
		return None


def _small_csv(gate, args, snap, source, checked_types, hidden, read, sort, indexed_masks):
	p = read.precision
	company_currency = _company_currency(gate.company) if args.currency == "company" else None
	list_kind = source.list_kind
	headers = csv_writer.HEADERS["due" if list_kind == "open" else list_kind]
	rows = [headers]
	party_masks = _party_masks(gate, read.side, checked_types, hidden, indexed_masks=indexed_masks)
	limit = constants.LARGE_EXPORT_ROWS
	# The count can change at READ COMMITTED. Cap the buffered read itself.
	if isinstance(source.params, dict):
		bounded = replace(
			source,
			sql=f"{source.sql} LIMIT %(export_limit)s",
			params={**source.params, "export_limit": limit + 1},
		)
	else:
		bounded = replace(source, sql=f"{source.sql} LIMIT %s", params=(*source.params, limit + 1))
	for chunk in bounded.execute(frappe.db, constants.EXPORT_CHUNK):
		new_types = {row["voucher_type"] for row in chunk} - checked_types
		if new_types:
			new_rows = [row for row in chunk if row["voucher_type"] in new_types]
			hidden = _check_new_types(
				gate, args, snap, read, sort, checked_types, new_types, new_rows, indexed_masks
			)
			party_masks = _party_masks(gate, read.side, checked_types, hidden, indexed_masks=indexed_masks)
		if len(rows) - 1 + len(chunk) > limit:
			return None, len(rows) - 1 + len(chunk)
		chunk_masks = _check_row_party_masks(read.side, chunk, party_masks, sort)
		for row in chunk:
			shown = payload._row_payload(
				lists._row_input(row), hidden, snap.open_state, p, party_masks=chunk_masks
			)
			shown.update(
				company_currency=company_currency,
				open_state=snap.open_state,
				outstanding_hidden=_outstanding_hidden(hidden, row["voucher_type"]),
			)
			rows.append(csv_writer.row_cells(shown, list_kind, args.currency, p))
	return csv_writer.encode(rows), len(rows) - 1


def _check_new_types(gate, args, snap, read, sort, checked_types, new_types, rows, indexed_masks):
	checked_types.update(new_types)
	hidden = _hidden_map(gate, read.side, checked_types, indexed_masks=indexed_masks)
	try:
		_refuse_mask(gate, args, read.side, snap, hidden)
	except HiddenByMask:
		raise ExportNotPermitted("mask") from None
	if read.sort(hidden, checked_types) != sort:
		raise ExportNotPermitted("mask")
	# A type that was absent from the routing gate has no unrestricted-read guarantee.
	unchecked = new_types - set(gate.voucher_doctypes) - set(INVOICE_DOCTYPE.values())
	extra = [row for row in rows if row["voucher_type"] in unchecked]
	if extra:
		visible, partial = restricted.visible_rows(
			gate.company,
			read.side,
			extra,
			None,
			voucher_doctypes=gate.voucher_doctypes,
			raise_on_failure=True,
		)
		if partial or len(visible) != len(extra):
			raise ExportNotPermitted("row_gate")
	return hidden


def _hidden_map(gate, side, doctypes, *, indexed_masks):
	return masks.hidden_map(
		gate, side, sorted(set(gate.voucher_doctypes) | doctypes), indexed_masks=indexed_masks
	)


def _party_masks(gate, side, doctypes, hidden, *, indexed_masks):
	if "party" not in hidden:
		return frozenset(), frozenset()
	fields = masks.masked_payload(
		gate, side, sorted(set(gate.voucher_doctypes) | doctypes), indexed_masks=indexed_masks
	)
	return masks.party_field_masks(fields)


def _check_row_party_masks(side, rows, party_masks, sort):
	masters, vouchers = party_masks
	row_masks = masks.row_master_masks(side, rows, masters)
	if row_masks and sort[0] == "party":
		raise ExportNotPermitted("mask")
	return masters | {field.doctype for field in row_masks}, vouchers


def _refuse_mask(gate, args, side, snap, hidden):
	if not hidden.keys() & masks.MEMBERSHIP_IDS:
		return
	candidates = {
		source: masks.candidates(gate.company, side, source, snap.build_version, gate)
		for source in ("due", "posting", "open", "el_placement")
	}
	_, sources = payload._scope({"hidden": hidden}, {args.side: candidates}, args.side, view=args.view)
	masks.refuse(args.kind, args.view, side, hidden, sources)


def _check_invoice_export(invoice):
	try:
		allowed = frappe.permissions.can_export(invoice)
	except (frappe.PermissionError, frappe.DoesNotExistError):
		raise ExportNotPermitted("invoice_export") from None
	if not allowed:
		raise ExportNotPermitted("invoice_export")


def _outstanding_hidden(hidden, doctype):
	return doctype in hidden.get("outstanding", ()) or doctype in hidden.get("is_return", ())


def _company_currency(company):
	return frappe.get_cached_value("Company", company, "default_currency")


def _background(user, args, args_json, rows, stamp):
	expiry = retention()
	notify = {"notification": True, "email": outgoing_email()}
	export_id = f"pcx-{token_hex(8)}"
	status_key = keys.export_status_key(export_id)
	created = None
	try:
		created = frappe.cache.eval(
			_CREATE_REQUEST,
			2,
			keys.export_user_key(user),
			status_key,
			status_key.removesuffix(export_id),
			export_id,
			constants.EXPORT_USER_TTL_S,
			int(expiry.total_seconds()),
			"owner",
			keys.user_hash(user),
			"user",
			user,
			"args",
			args_json,
			"state",
			"queued",
			"rows",
			rows,
			"queued_at",
			stamp.isoformat(),
			"expires_at",
			(stamp + expiry).isoformat(),
			"attempt",
			0,
		)
		if created == 0:
			raise PcalExportRateLimited
		if created != 1:
			raise TemporarilyUnavailable
		state, attempt = export_job.admit(user, export_id)
		if state == "running":
			if switches.maintenance_on():
				# Park the slot admit granted: dispatch_next or kick restarts it after maintenance.
				export_job.unhand(export_id, attempt=attempt, for_maintenance=True)
				metrics.metrics_line("export", args["company"], outcome="parked", reason="maintenance")
			else:
				_enqueue(user, export_id, args, attempt)
	except (RedisError, TemporarilyUnavailable):
		# Redis may have applied the command before the response was lost.
		if created in (None, 1):
			export_job.cancel_admission(user, export_id)
		raise TemporarilyUnavailable from None
	return {"mode": "background", "export_id": export_id, "rows": rows, "notify": notify}


def _enqueue(user, export_id, args, attempt):
	renewed = export_job._renew_handoff(export_id, attempt)
	try:
		if renewed and jobs.enqueue_export(user, export_id, args, attempt):
			return
	except Exception as exc:
		frappe.logger("payment_calendar").warning(
			"pcal2_enqueue failed op=export class=%s", type(exc).__name__
		)
	export_job.unhand(export_id, attempt=attempt)


def outgoing_email():
	return not frappe.are_emails_muted() and bool(
		EmailAccount.find_one_by_filters(enable_outgoing=1, default_outgoing=1)
		or EmailAccount.find_from_config()
	)


def retention():
	hours = int(frappe.get_system_settings("delete_background_exported_reports_after") or 0)
	return timedelta(hours=hours if hours > 0 else constants.RETENTION_DEFAULT_H)


def _status_text(record, field):
	value = record.get(field)
	return value.decode() if value else None
