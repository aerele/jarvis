"""POST methods for Payment Calendar v2."""

# Keep request values intact for args.validate and the API's error envelope.
from __future__ import annotations

from collections import deque
from functools import wraps
from hashlib import sha256
from inspect import signature
from resource import RUSAGE_SELF, getrusage
from time import monotonic
from traceback import walk_tb

import frappe
from frappe.utils import nowdate
from pymysql.constants.ER import NO_SUCH_TABLE
from pymysql.err import OperationalError, ProgrammingError
from redis import exceptions as redis_errors

from jarvis.payment_calendar import pcal_gate, read_log
from jarvis.payment_calendar.access import refresh_actor_access
from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE
from jarvis.payment_calendar.v2 import (
	args,
	calendar,
	constants,
	errors,
	export,
	formats,
	lists,
	masks,
	overview,
	payload,
	prefs,
)
from jarvis.payment_calendar.v2 import cursor as signed_cursor

_SAVEPOINT = "payment_calendar_v2_preferences"
_RETRYABLE_DB_CODES = (1205, 1213, 2006, 2013)
_SIDES = ("payable", "receivable")
_VIEWS = ("due", "posting")
_FRAPPE_ESCAPES_LIKE = int(frappe.__version__.split(".", 1)[0]) < 16


def _safe(fn):
	op = fn.__name__
	params = signature(fn)

	@wraps(fn)
	def call(*positional, **kwargs):
		enabled = constants.API_ENABLED
		started = monotonic()
		rss_before = getrusage(RUSAGE_SELF).ru_maxrss
		company = ""
		fields = {"side": "-", "view": "-", "source": "-", "rows": 0, "updating": 0, "ple_since": 0}
		reason = "ready"
		saved = False
		previous = getattr(frappe.local, "pcal_v2_metrics", None)
		frappe.local.pcal_v2_metrics = fields
		try:
			if not enabled:
				reason = "forbidden"
				_clear_error_response()
				return errors.envelope(frappe.PermissionError())
			refresh_actor_access()
			if op == "set_preferences":
				frappe.db.savepoint(_SAVEPOINT)
				saved = True
			try:
				values = params.bind(*positional, **kwargs).arguments
			except TypeError:
				raise errors.InvalidRequest from None
			value = values.get("company")
			if isinstance(value, str):
				company = value
			for name, choices in (("side", _SIDES), ("view", _VIEWS)):
				if values.get(name) in choices:
					fields[name] = values[name]

			data = fn(*positional, **kwargs)
			if isinstance(data, dict) and op in constants.SCHEMA_METHODS:
				data = {**data, "schema": constants.SCHEMA}
			return {"ok": True, "data": data}
		except Exception as exc:
			_rollback(saved)
			result = _error_result(exc)
			reason = result["code"]
			if reason == "internal_error":
				fields["class"] = type(exc).__name__
				_log_internal_error(op, exc)
			_clear_error_response()
			return result
		finally:
			if enabled:
				_flush_alerts()
			frappe.local.pcal_v2_metrics = previous
			frappe.local.message_log = []
			fields.update(
				reason=reason,
				ms=int((monotonic() - started) * 1000),
				rss_delta_kb=getrusage(RUSAGE_SELF).ru_maxrss - rss_before,
			)
			metrics.metrics_line(f"api_v2.{op}", company, **fields)

	return call


@frappe.whitelist(methods=["POST"])
@_safe
def list_companies(txt: str = "", cursor: str | None = None, page_size: int | str = 20):
	request = args.validate("list_companies", txt=txt, cursor=cursor, page_size=page_size)
	binding = {
		"user": frappe.session.user,
		"op": "list_companies",
		"txt": request.txt,
		"page_size": request.page_size,
	}
	filters = []
	if request.cursor is not None:
		position = signed_cursor.verify(request.cursor, binding)
		name = position.get("name")
		if not isinstance(name, str) or not name:
			raise errors.CursorStale
		filters.append(["name", ">", name])
	rows = _company_search_rows(request.txt, filters, request.page_size + 1)
	page = rows[: request.page_size]
	next_cursor = None
	if len(rows) > request.page_size:
		next_cursor = signed_cursor.sign(binding, {"name": page[-1]["name"]})
	frappe.local.pcal_v2_metrics.update(source="live", rows=len(rows))
	return {"rows": page, "next_cursor": next_cursor}


@frappe.whitelist(methods=["POST"])
@_safe
def get_context(company: str):
	request = args.validate("get_context", company=company)
	gate = pcal_gate.entry(request.company)
	access = {}
	can_export = {}
	# The gate supplies one set of indexed types for the whole build.
	extra_types = sorted(set(gate.voucher_doctypes) - set(INVOICE_DOCTYPE.values()))
	for side, invoice in INVOICE_DOCTYPE.items():
		key = side.lower()
		status = gate.status[side]
		if status == pcal_gate.FORBIDDEN:
			access[key] = {"status": status, "masked": [], "hidden": {}}
			can_export[key] = False
			continue
		access[key] = {
			"status": status,
			"masked": masks.masked_payload(gate, side, gate.voucher_doctypes),
			"hidden": masks.hidden_map(gate, side, gate.voucher_doctypes),
		}
		can_export[key] = all(frappe.permissions.can_export(doctype) for doctype in (invoice, *extra_types))

	display = formats.context_formats(gate.company)
	currency = next(iter(display["currency"]))
	frappe.local.pcal_v2_metrics["source"] = "live"
	return payload.context_payload(gate.company, currency, nowdate(), access, can_export, display)


@frappe.whitelist(methods=["POST"])
@_safe
def get_overview(company: str, refresh: int | str = 0):
	request = args.validate("get_overview", company=company, refresh=refresh)
	return overview.build_overview(pcal_gate.entry(request.company), request.refresh)


@frappe.whitelist(methods=["POST"])
@_safe
def get_calendar(company: str, view: str, ym: str):
	request = args.validate("get_calendar", company=company, view=view, ym=ym)
	return calendar.build_calendar(pcal_gate.entry(request.company), request.view, request.ym)


@frappe.whitelist(methods=["POST"])
@_safe
def get_list(
	company: str,
	kind: str,
	side: str,
	view: str | None = None,
	date: str | None = None,
	ym: str | None = None,
	bucket: str | None = None,
	sort: str | None = None,
	order: str | None = None,
	cursor: str | None = None,
	page_size: int | str = 25,
):
	request = args.validate(
		"get_list",
		company=company,
		kind=kind,
		side=side,
		view=view,
		date=date,
		ym=ym,
		bucket=bucket,
		sort=sort,
		order=order,
		cursor=cursor,
		page_size=page_size,
	)
	return lists.build_list(pcal_gate.entry(request.company), request)


@frappe.whitelist(methods=["POST"])
@_safe
def export_list(
	company: str,
	kind: str,
	side: str,
	view: str | None = None,
	date: str | None = None,
	ym: str | None = None,
	bucket: str | None = None,
	sort: str | None = None,
	order: str | None = None,
	currency: str = "company",
):
	request = args.validate(
		"export_list",
		company=company,
		kind=kind,
		side=side,
		view=view,
		date=date,
		ym=ym,
		bucket=bucket,
		sort=sort,
		order=order,
		currency=currency,
	)
	gate = pcal_gate.entry(request.company)
	export.rate_limit(frappe.session.user)
	return export.export_list(gate, request)


@frappe.whitelist(methods=["POST"])
@_safe
def get_export_status(export_id: str):
	request = args.validate("get_export_status", export_id=export_id)
	return export.export_status(request.export_id)


@frappe.whitelist(methods=["POST"])
@_safe
def get_preferences():
	value = prefs.get()
	frappe.local.pcal_v2_metrics["source"] = "live"
	return value


@frappe.whitelist(methods=["POST"])
@_safe
def set_preferences(company: str, view: str, amount_basis: str, currency: str):
	request = args.validate(
		"set_preferences", company=company, view=view, amount_basis=amount_basis, currency=currency
	)
	value = prefs.save(request.company, request.view, request.amount_basis, request.currency)
	frappe.local.pcal_v2_metrics["source"] = "live"
	return value


def _company_search_rows(txt: str, filters: list, limit: int):
	fields = ["name", "default_currency as currency"]
	if _FRAPPE_ESCAPES_LIKE and any(char in txt for char in "\\%_"):
		# v15 rewrites LIKE backslashes, so use a literal match on its permission query.
		permitted = frappe.get_list("Company", fields=fields, filters=filters, run=False)
		if not permitted:
			return []
		# Preserve percent signs in Frappe's query when binding our parameters.
		permitted = permitted.replace("%", "%%")
		return frappe.db.sql(
			f"select permitted_companies.* from ({permitted}) as permitted_companies "
			"where locate(%s, name) > 0 order by name asc limit %s",
			(txt, limit),
			as_dict=True,
		)

	if not _FRAPPE_ESCAPES_LIKE:
		txt = txt.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
	return frappe.get_list(
		"Company",
		fields=fields,
		filters=[["name", "like", f"%{txt}%"], *filters],
		order_by="name asc",
		limit_page_length=limit,
	)


def _rollback(saved):
	if saved:
		try:
			frappe.db.rollback(save_point=_SAVEPOINT)
			return
		except Exception:
			# A deadlock can remove the savepoint.
			pass
	try:
		frappe.db.rollback()
	except Exception:
		# A lost connection can also fail the rollback. Drop it before flushing alerts.
		frappe.db.close()


def _error_result(exc):
	result = errors.envelope(exc)
	if (
		result["code"] in ("internal_error", "forbidden", "invalid_request")
		and not isinstance(exc, errors.InvalidRequest)
		and _service_unavailable(exc)
	):
		return errors.envelope(errors.TemporarilyUnavailable())
	return result


def _service_unavailable(exc):
	if isinstance(exc, (redis_errors.ConnectionError, redis_errors.TimeoutError)):
		return True
	if isinstance(exc, (OperationalError, frappe.db.OperationalError)) and exc.args:
		if exc.args[0] in _RETRYABLE_DB_CODES:
			return True
	if frappe.db.is_table_missing(exc) or (
		isinstance(exc, (ProgrammingError, frappe.db.ProgrammingError))
		and exc.args
		and exc.args[0] == NO_SUCH_TABLE
	):
		return True
	return frappe.db.is_statement_timeout(exc)


def _log_internal_error(op, exc):
	exception_class = type(exc).__name__
	try:
		frames = deque(maxlen=5)
		for frame, line in walk_tb(exc.__traceback__):
			module = frame.f_globals.get("__name__", "")
			code = frame.f_code
			if module.startswith(("jarvis.", "frappe.", "erpnext.")) and not code.co_filename.startswith("<"):
				frames.append(f"{module}:{line}:{code.co_name}")
		stack = "\n".join(frames)
		location = sha256(stack.encode()).hexdigest()[:16]
		read_log.error_log_once(
			metrics.error_title(op),
			"\n".join((exception_class, *frames)),
			f"api_v2.{op}.{location}",
			exception_class,
		)
	except Exception:
		frappe.logger("payment_calendar").warning("pcal2_error_log_unavailable")


def _flush_alerts():
	try:
		metrics.flush_alerts()
	except Exception as exc:
		frappe.logger("payment_calendar").warning("pcal2_alert_flush_failed class=%s", type(exc).__name__)


def _clear_error_response():
	response = getattr(frappe.local, "response", None)
	if response is not None:
		for key in ("type", "result", "doctype", "filecontent"):
			response.pop(key, None)
	frappe.local.pcal_v2_csv = None
