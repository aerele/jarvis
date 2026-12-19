"""Build and deliver actor-scoped Payment Calendar results."""

import json
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from functools import cached_property
from hashlib import sha256
from time import monotonic
from types import SimpleNamespace
from typing import NamedTuple

import frappe
from frappe.core.doctype.server_script.server_script_utils import get_server_script_map
from frappe.core.doctype.user_permission.user_permission import get_user_permissions
from frappe.permissions import get_allowed_docs_for_doctype
from frappe.utils import getdate, now_datetime
from frappe.utils.background_jobs import get_job_status
from frappe.utils.safe_exec import is_safe_exec_enabled
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from jarvis.exceptions import PermissionDeniedError
from jarvis.payment_calendar import access, pcal_gate, redis_slots
from jarvis.payment_calendar.access import refresh_actor_access
from jarvis.payment_calendar.compatibility import has_native_field_masks
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import metrics, rebuild, state
from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE, ITEM_TABLE, PS_PARENT_CHUNK, UNDATED
from jarvis.payment_calendar.v2 import (
	book_cache,
	constants,
	due_book,
	errors,
	formats,
	jobs,
	key_records,
	keys,
	leases,
	masks,
	month_book,
	open_reads,
	payload,
	snapshot,
	states,
	updating,
)
from jarvis.payment_calendar.v2.args import Args, _canonical_json
from jarvis.payment_calendar.v2.money import dec

_OPS = ("get_overview", "get_calendar", "get_list")
_REPORTS = ("Accounts Payable", "Accounts Receivable")
_SALES_TYPES = ("Customer", "Sales Invoice")
_REDIS_ERRORS = (RedisConnectionError, RedisTimeoutError)
_REFUSALS = (frappe.PermissionError, frappe.DoesNotExistError, PermissionDeniedError, errors.LedgerScoped)
_CACHED_ERRORS = {
	"forbidden": frappe.PermissionError,
	"ledger_scope": errors.LedgerScoped,
	"side_forbidden": errors.SideForbidden,
	"hidden_by_mask": errors.HiddenByMask,
	"party_sort_masked": errors.PartySortMasked,
	"invalid_request": errors.InvalidRequest,
}
_READ_FIELDS = (
	*key_records.FIELDS,
	"party_type",
	"party",
	"party_name",
	"posting_date",
	"due_date",
	"is_opening",
	"is_return",
	"updating",
	"net",
	"grand",
	"total",
	"open_company",
)
_STORE = """
if redis.call('GET', KEYS[4]) ~= ARGV[4] then return 0 end
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[3])
redis.call('SADD', KEYS[2], KEYS[1])
if ARGV[2] ~= '' then
	redis.call('SET', KEYS[3], ARGV[2], 'EX', ARGV[3])
	redis.call('SADD', KEYS[2], KEYS[3])
else
	redis.call('DEL', KEYS[3])
	redis.call('SREM', KEYS[2], KEYS[3])
end
return redis.call('EXPIRE', KEYS[2], ARGV[3])
"""
_PURGE = """
for _, key in ipairs(redis.call('SMEMBERS', KEYS[1])) do
	redis.call('DEL', key)
end
return redis.call('DEL', KEYS[1])
"""
_PAGE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
	return redis.call('GETRANGE', KEYS[2], ARGV[2], ARGV[3])
end
return nil
"""


def fingerprint(user, company, gate) -> str:
	"""Hash current access inputs. Pass immutable values to Frappe's request cache."""
	if user != gate.actor or company != gate.company or user != frappe.session.user:
		raise frappe.PermissionError
	mask_ids = tuple(
		(side, tuple(sorted(tuple(field[:3]) for field in fields)))
		for side, fields in sorted(gate.masked.items())
	)
	return _fingerprint(
		user,
		company,
		tuple(sorted(gate.status.items())),
		mask_ids,
		tuple(sorted(gate.voucher_doctypes)),
		tuple(sorted(gate.ledger_types)),
	)


@frappe.request_cache
def _fingerprint(user, company, sides, masked, voucher_doctypes, ledger_types):
	return access.fingerprint_hash(
		{
			"format": constants.RESTRICTED_FORMAT,
			"user": user,
			"company": company,
			"sides": sides,
			"masked": masked,
			"voucher_doctypes": voucher_doctypes,
			"ledger_types": ledger_types,
			"policy": _permission_data(user, voucher_doctypes),
			"settings": formats.settings_fp(company),
		}
	)


def answer(gate, op, args):
	"""Read only the actor's result, or admit a job for that result."""
	_check_request(gate.actor, gate.company, op, args)
	_check_side(gate, args)
	today = getdate()
	try:
		key = _result_key(gate, op, args, today)
		return snapshot.consistent(gate.company, lambda: _answer(gate, op, args, today, key))
	except _REDIS_ERRORS:
		raise errors.TemporarilyUnavailable from None


def run(user, company, op, args, key):
	"""Read one snapshot as the requesting actor and store only gated data."""
	start = monotonic()
	rows = 0
	fields = {}
	token = _slot_token(key)
	slot = None
	failure = _failure_key(company, key)
	previous = frappe.session.user
	timeout = None
	try:
		try:
			args = jobs.from_job_value(Args, args)
		except (TypeError, ValueError) as exc:
			jobs.read_job_failed(company, "restricted", failure, exc)
			frappe.logger("payment_calendar").warning("pcal2_restricted_invalid_job_args")
			return
		today = getdate()
		if not _valid_job_key(company, user, op, args, key, today):
			return
		slot = leases.hold_any(keys.restricted_slot_keys(), token, constants.RESTRICTED_SLOT_TTL_S)
		if slot is None:
			return
		frappe.set_user(user)  # nosemgrep: frappe-setuser -- verified job actor, restored in finally
		timeout = frappe.db.sql("SELECT @@SESSION.max_statement_time")[0][0]
		frappe.db.sql("SET SESSION max_statement_time = %s", (constants.STATEMENT_MAX_S,))
		refresh_actor_access()

		def read():
			gate = pcal_gate.entry(company)
			fields.update(pcal_gate.ledger_metrics(gate))
			version = snapshot.build_version(snapshot.stamp(company))
			if gate.build_version != version:
				raise errors.TemporarilyUnavailable
			allowed, reasons = pcal_gate.unrestricted(company, version)
			if not allowed:
				fields["route_reasons"] = reasons
			if not allowed and pcal_gate.EVALUATOR_ERROR in reasons:
				raise errors.TemporarilyUnavailable
			if _result_key(gate, op, args, today) != key:
				return None
			stamp = _data_stamp(company, op, args)
			if stamp[0] != version:
				raise errors.TemporarilyUnavailable
			try:
				data, records = _build_result(gate, op, args, today, version)
			except (
				errors.SideForbidden,
				errors.HiddenByMask,
				errors.PartySortMasked,
				errors.InvalidRequest,
			) as exc:
				data, records = {"error": errors.envelope(exc)}, None
			return {"stamp": stamp, **data}, records

		result = snapshot.consistent(company, read)
		if result is not None and getdate() == today:
			data, records = result
			rows = data.pop("rows_read", 0)
			if _store(user, key, data, records, slot, token):
				jobs.clear_read_job_failure(failure)
	except _REFUSALS as exc:
		frappe.db.rollback()
		try:
			if _store(user, key, {"error": errors.envelope(exc)}, None, slot, token):
				jobs.clear_read_job_failure(failure)
		except _REDIS_ERRORS:
			pass
	except Exception as exc:
		jobs.read_job_failed(company, "restricted", failure, exc)
		if isinstance(exc, (frappe.QueryDeadlockError, frappe.QueryTimeoutError)):
			raise type(exc) from None
		if isinstance(exc, TIMEOUTS):
			raise
	finally:
		try:
			if slot is not None:
				try:
					frappe.db.rollback()
				finally:
					if timeout is not None:
						frappe.db.sql("SET SESSION max_statement_time = %s", (timeout,))
		finally:
			try:
				frappe.set_user(previous)  # nosemgrep: frappe-setuser -- restore the worker user in finally
				if slot is not None:
					redis_slots.release(slot, token)
			finally:
				try:
					metrics.flush_alerts()
				finally:
					metrics.metrics_line(
						"restricted", company, rows=rows, ms=int((monotonic() - start) * 1000), **fields
					)


def purge_user(user):
	"""Remove this actor's results and the index that points to them."""
	frappe.cache.eval(_PURGE, 1, keys.restricted_index_key(user))


@dataclass(frozen=True)
class SalesPersonScope:
	customers: frozenset[str]
	invoices: frozenset[str]


def sales_person_scope(user) -> SalesPersonScope | None:
	"""Load the two Sales Team scopes for the current actor."""
	if user != frappe.session.user:
		raise frappe.PermissionError
	permissions = get_user_permissions(user).get("Sales Person")
	if not permissions:
		return None
	parents = []
	for parenttype in _SALES_TYPES:
		people = tuple(person for person in get_allowed_docs_for_doctype(permissions, parenttype) if person)
		parents.append(
			frozenset(
				name
				for (name,) in frappe.db.sql(
					"SELECT DISTINCT parent FROM `tabSales Team` WHERE parenttype = %s "
					"AND sales_person != '' AND sales_person IN %s",
					(parenttype, people or ("",)),
				)
			)
		)
	return SalesPersonScope(*parents)


def _sales_scope(user):
	try:
		return sales_person_scope(user), False
	except Exception as exc:
		_, partial = pcal_gate._gate_failed(exc)
		return SalesPersonScope(frozenset(), frozenset()), partial


def visible_rows(
	company, side, rows, scope, *, voucher_doctypes, raise_on_failure=False, ledger_types=frozenset()
):
	"""Apply voucher, party and Sales Person gates to a company-scoped batch."""
	voucher_types = pcal_gate.VOUCHER_READ_DOCTYPES.union(
		voucher_doctypes, (row.get("voucher_type") for row in rows)
	)
	visible, partial = _filter_visible(
		rows, "voucher_type", "voucher_no", raise_on_failure=raise_on_failure, ledger_types=ledger_types
	)
	visible, party_partial = _filter_visible(
		visible, "party_type", "party", read_types=voucher_types, raise_on_failure=raise_on_failure
	)
	if side == "Receivable" and scope is not None:
		try:
			visible = _filter_sales(company, visible, scope)
		except Exception as exc:
			_, failed = pcal_gate._gate_failed(exc, raise_on_failure=raise_on_failure)
			return [], failed
	return visible, partial or party_partial


def _answer(gate, op, args, today, key):
	stamp = _data_stamp(gate.company, op, args)
	raw = frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- restricted_key is site-prefixed
		key,
	)
	if raw is not None:
		result = json.loads(raw)
		stored = result.get("stamp")
		error = result.get("error")
		if stored is None and error and error["code"] in _CACHED_ERRORS:
			raise _CACHED_ERRORS[error["code"]]
		if (
			stored is not None
			and stored[0] == stamp[0]
			and (stamp[0] or stored[-1] == stamp[-1])
			and _updating_cache_current(gate.company, stamp[0], result)
		):
			if stored == stamp and "error" in result:
				raise _CACHED_ERRORS[result["error"]["code"]]
			older = stored != stamp and all(
				old <= current for old, current in zip(stored[1:-1], stamp[1:-1], strict=True)
			)
			if "error" not in result and (stored == stamp or older):
				data = (
					_deliver_list(gate, args, today, key, raw, result, stamp, older)
					if op == "get_list"
					else result["data"]
				)
				if data is not None:
					if older:
						job = _admit(gate, op, args, key, has_older=True)
						if (op != "get_calendar" or data.get("month") is not None) and (
							job is None or data["state"] == "ready"
						):
							data.update(state="refreshing", job=None)
					return data

	job = _admit(gate, op, args, key)
	return _pending_payload(gate, op, args, today, job, stamp[0])


def _admit(gate, op, args, key, *, has_older=False):
	try:
		jobs.require_read_job_available(_failure_key(gate.company, key))
	except errors.TemporarilyUnavailable:
		if has_older:
			return None
		raise
	token = _slot_token(key)
	status = get_job_status(token)
	if status not in ("queued", "started"):
		slot = leases.hold_any(keys.restricted_slot_keys(), token, constants.RESTRICTED_SLOT_TTL_S)
		if slot is not None:
			jobs.enqueue_restricted(gate.actor, gate.company, op, _job_args(args), key, token)
	running = status == "started"
	return {
		"progress": None,
		"queued": not running,
		"retry_after_ms": constants.RETRY_AFTER_MS["running" if running else "queued"],
	}


def _job_args(args):
	return replace(args, cursor=None, page_size=None)


def _check_request(user, company, op, args):
	if user != frappe.session.user or op not in _OPS or args.company != company:
		raise frappe.PermissionError


def _check_side(gate, args):
	if args.side and args.side.capitalize() not in gate.allowed_sides:
		raise errors.SideForbidden


def _result_key(gate, op, args, today):
	return keys.restricted_key(
		gate.company,
		gate.actor,
		fingerprint(gate.actor, gate.company, gate),
		op,
		_job_args(args).digest(paging=False),
		today.isoformat(),
	)


def _valid_job_key(company, user, op, args, key, today):
	if args.company != company or op not in _OPS:
		return False
	parts = key.split(":")
	if len(parts) < 6:
		return False
	proof = parts[-4]
	return (
		proof.isascii()
		and proof.isalnum()
		and key
		== keys.restricted_key(
			company, user, proof, op, _job_args(args).digest(paging=False), today.isoformat()
		)
	)


def _slot_token(key):
	return "pcal2:restricted:" + sha256(key.encode()).hexdigest()


def _failure_key(company, key):
	return jobs.read_job_failure_key(company, "restricted", sha256(key.encode()).hexdigest())


def _store(user, key, result, records, slot, token):
	if slot is not None:
		return frappe.cache.eval(
			_STORE,
			4,
			key,
			keys.restricted_index_key(user),
			_rows_key(key),
			slot,
			_canonical_json(result),
			records or b"",
			constants.RESTRICTED_TTL_S,
			token,
		)


def _rows_key(key):
	return key + ":rows"


def _permission_data(user, voucher_doctypes):
	types = ("in", sorted(set(access._doctypes()) | set(voucher_doctypes)))
	report_filter = ("in", _REPORTS)
	custom_roles = access._rows("Custom Role", {"report": report_filter})
	custom_reports = tuple(row["name"] for row in custom_roles)
	return {
		"roles": sorted(frappe.get_roles(user)),
		"direct_roles": access._rows("Has Role", {"parent": user, "parenttype": "User"}),
		"role_definitions": access._rows(
			"Role", fields=["name", "modified", "disabled", "restrict_to_domain"]
		),
		"user_permissions": access._rows("User Permission", {"user": user}),
		"doc_permissions": access._rows("DocPerm", {"parent": types}),
		"custom_permissions": access._rows("Custom DocPerm", {"parent": types}),
		"properties": access._rows("Property Setter", {"doc_type": types}),
		"custom_fields": access._rows("Custom Field", {"dt": types}),
		"field_permissions": access._rows(
			"DocField",
			{"parent": types},
			[
				"name",
				"parent",
				"fieldname",
				"permlevel",
				"ignore_user_permissions",
				*(["mask"] if has_native_field_masks() else []),
			],
		),
		"shares": access._rows(
			"DocShare", {"share_doctype": types}, or_filters={"user": user, "everyone": 1}
		),
		"reports": access._rows("Report", {"name": report_filter}),
		"report_roles": access._rows("Has Role", {"parenttype": "Report", "parent": report_filter}),
		"custom_report_roles": custom_roles,
		"custom_report_role_children": access._rows(
			"Has Role", {"parenttype": "Custom Role", "parent": ("in", custom_reports)}
		)
		if custom_reports
		else [],
		"script_map": (get_server_script_map() or {}).get("permission_query", {}),
		"scripts": access._rows(
			"Server Script", {"script_type": "Permission Query", "reference_doctype": types}
		),
		"script_enabled": is_safe_exec_enabled(),
		"hooks": {
			kind: access._hook_identity(frappe.get_hooks(kind))
			for kind in ("permission_query_conditions", "has_permission")
		},
		"strict": frappe.db.get_single_value("System Settings", "apply_strict_user_permissions", cache=False),
	}


def _filter_visible(
	rows, type_field, name_field, *, raise_on_failure, read_types=None, ledger_types=frozenset()
):
	names_by_type = defaultdict(set)
	for row in rows:
		if row.get(type_field) and row.get(name_field):
			names_by_type[row[type_field]].add(row[name_field])
	partial = False
	# Preserve the existing permission-call signature when there is no ledger exemption.
	ledger_options = {"ledger_types": ledger_types} if ledger_types else {}
	for doctype, names in names_by_type.items():
		names_by_type[doctype], failed = pcal_gate.visible(
			doctype,
			names,
			need_read=read_types is None or doctype in read_types,
			raise_on_failure=raise_on_failure,
			**ledger_options,
		)
		partial |= failed
	return [row for row in rows if row.get(name_field) in names_by_type.get(row.get(type_field), ())], partial


def _filter_sales(company, rows, scope):
	candidates = [
		row
		for row in rows
		if row.get("voucher_type") != "Sales Invoice"
		and "against_voucher_no" not in row
		and not (row.get("party_type") == "Customer" and row.get("party") in scope.customers)
	]
	links = _sales_links(company, candidates, scope.invoices) if candidates and scope.invoices else set()
	return [
		row
		for row in rows
		if (row.get("party_type") == "Customer" and row.get("party") in scope.customers)
		or _sales_invoice_matches(row, scope.invoices, links)
	]


def _sales_invoice_matches(row, invoices, links):
	if row.get("voucher_type") == "Sales Invoice":
		return row.get("voucher_no") in invoices
	if "against_voucher_no" in row:
		return (
			row.get("against_voucher_type", "Sales Invoice") == "Sales Invoice"
			and row.get("against_voucher_no") in invoices
		)
	return _sales_link_key(row) in links


def _sales_link_key(row):
	return tuple(row.get(field) for field in ("voucher_type", "voucher_no", "party_type", "party"))


def _sales_links(company, rows, invoices):
	vouchers = sorted({(row["voucher_type"], row["voucher_no"]) for row in rows})
	matched = set()
	for start in range(0, len(vouchers), PS_PARENT_CHUNK):
		links = frappe.db.sql(
			"""SELECT DISTINCT ple.voucher_type, ple.voucher_no, ple.party_type, ple.party, ple.against_voucher_no
			FROM `tabPayment Ledger Entry` ple
			INNER JOIN `tabSales Invoice` inv ON inv.name = ple.against_voucher_no AND inv.company = ple.company
			WHERE ple.company = %s AND ple.account_type = 'Receivable' AND COALESCE(ple.delinked, 0) = 0
			  AND ple.against_voucher_type = 'Sales Invoice' AND (ple.voucher_type, ple.voucher_no) IN %s""",
			(company, tuple(vouchers[start : start + PS_PARENT_CHUNK])),
		)
		matched.update(tuple(row[:4]) for row in links if row[4] in invoices)
	return matched


def _data_stamp(company, op, args):
	current = snapshot.select(
		f"SELECT build_version, building_version, modified, last_delta_at "
		f"FROM `{state.TABLE}` WHERE name = %s",
		(company,),
	)
	if not current:
		return [0, 0, "", "", 0]
	index = current[0]
	build = index.build_version or 0
	month = (args.ym or (args.date[:7] if args.date else None)) if op != "get_overview" else None
	generation = 0
	if month:
		generation = book_cache.generation_for(
			company, SimpleNamespace(build_version=build, conn=None), month
		)
	delta = index.last_delta_at.isoformat() if index.last_delta_at else ""
	modified = index.modified.isoformat() if index.modified else ""
	return [build, generation or 0, delta, modified, int(index.building_version or 0) if not build else 0]


def _company_currency(company):
	return frappe.db.get_value("Company", company, "default_currency")


def _pending_payload(gate, op, args, today, job, build_version):
	from jarvis.payment_calendar.v2.overview import read_access

	head = payload.header(
		gate.company, "calculating", access=read_access(gate, build_version), today=today, as_of=None, job=job
	)
	currency = _company_currency(gate.company)
	if op == "get_overview":
		return payload.overview_payload(head, today=today, currency=currency, p=0, figures={}, candidates={})
	if op == "get_calendar":
		return payload.calendar_payload(
			head,
			view=args.view,
			ym=args.ym,
			currency=currency,
			p=0,
			open_state="preparing",
			sides={},
			candidates={},
		)
	candidates = {args.side: dict.fromkeys(payload._SOURCES, ())}
	return _list_payload(
		args,
		head,
		currency,
		0,
		"preparing",
		candidates,
		{},
		None,
		(),
		args.sort,
		args.order,
		1,
		None,
		None,
	)


def _build_result(gate, op, args, today, version):
	_check_side(gate, args)
	revision = updating.revision(gate.company, version) if version else None
	snap = _open_snapshot(gate.company, today)
	if snap.build_version != version:
		raise errors.TemporarilyUnavailable
	if snap.state is not None and snap.updating is None:
		snap.job = jobs.enqueue_updating(gate.company, version)
	read = _RestrictedRead(gate, snap)
	if op == "get_overview":
		result, records = {"data": read.overview()}, None
	elif op == "get_calendar":
		result, records = {"data": read.calendar(args)}, None
	else:
		result, records = read.build_list(args)
	if version and snap.open_state != "ready":
		result.update(updating_revision=revision, updating_pending=snap.updating is None)
	return {**result, "rows_read": read.rows_read}, records


def _updating_cache_current(company, version, result):
	if "updating_revision" not in result:
		return True
	if updating.revision(company, version) != result["updating_revision"]:
		return False
	if result["updating_pending"]:
		job = jobs.updating_job_id(company, version)
		if get_job_status(job) not in ("queued", "started"):
			jobs.enqueue_updating(company, version)
	return True


def _open_snapshot(company, today):
	current, seen = snapshot.index_state(company)
	snap = open_reads.OpenSnapshot(company, current, seen, today)
	if current is not None:
		snap.updating = updating.resolved(company, current, seen, snap)
		if snap.updating is None:
			snap.updating = updating.inline(snap, constants.UPDATING_READ_CAP)
	return snap


class _RestrictedRead:
	def __init__(self, gate, snap):
		from jarvis.payment_calendar.v2.overview import read_access

		self.gate = gate
		self.snap = snap
		self.access = read_access(gate, snap.build_version)
		self.candidates = {}
		self.now = now_datetime()
		self.currency = _company_currency(gate.company)
		self.precision = formats.share_precision(gate.company)
		self.rows_read = 0

	@cached_property
	def sales_scope(self):
		return _sales_scope(self.gate.actor)

	def _filter_batch(self, side, rows):
		scope, failed = self.sales_scope if side == "Receivable" else (None, False)
		if failed:
			self.access[side.lower()]["status"] = "partial"
			return []
		visible, partial = visible_rows(
			self.gate.company,
			side,
			rows,
			scope,
			voucher_doctypes=self.gate.voucher_doctypes,
			ledger_types=self.gate.ledger_types,
		)
		if partial:
			self.access[side.lower()]["status"] = "partial"
		return visible

	def candidate_types(self, side, source, rows):
		result = masks.candidates(
			self.gate.company,
			side,
			masks.VisibleRows(source, rows),
			self.snap.build_version,
			self.gate,
		)
		candidates = self.candidates.setdefault(side.lower(), {})
		candidates[source] = sorted(result.union(candidates.get(source, ())))

	def open_items(self, side, selection=None):
		candidates = self.candidates.setdefault(side.lower(), {})
		for source in ("open", "el_placement", "due"):
			candidates.setdefault(source, [])
		for batch in self._open_item_batches(side, selection):
			visible = self._filter_batch(side, batch)
			for row in visible:
				row.kind = row.row_kind
			self.candidate_types(side, "open", visible)
			self.candidate_types(side, "el_placement", visible)
			self.candidate_types(side, "due", (row for row in visible if row.kind in ("term", "due")))
			if selection is not None and not selection.book and selection.args.kind != "adjustments":
				yield from _with_term_amounts(selection, visible)
			else:
				yield from visible

	def _open_item_batches(self, side, selection):
		if not self.snap.build_version:
			return
		params = {"company": self.snap.company, "build": self.snap.build_version, "side": side}
		where = "company = %(company)s AND build_version = %(build)s AND side = %(side)s"
		after = ""
		remaining = constants.RESTRICTED_READ_MAX_ROWS

		def batch_query(fields):
			return (
				f"SELECT {fields} FROM `{ITEM_TABLE}` FORCE INDEX (company_build_side_due) "
				f"WHERE {where}{after} ORDER BY due_date, name LIMIT %(batch)s"
			)

		while True:
			if selection is None:
				query = batch_query(
					"name AS row_id, kind AS row_kind, voucher_type, voucher_no, party_type, party, "
					"posting_date, due_date, is_opening, CAST(open_company AS CHAR) AS open_company"
				)
			else:
				query, values = selection.restricted_item_query(batch_query, _READ_FIELDS)
				params.update(values)
			params["batch"] = min(PS_PARENT_CHUNK, remaining + 1)
			batch = frappe.db.sql(query, params, as_dict=True)
			count = len(batch)
			self.count_rows(count, remaining)
			remaining -= count
			if batch:
				yield batch
			if count < params["batch"]:
				return
			last = batch[-1]
			params.update(after_date=last.due_date, after_name=last.row_id)
			if last.due_date is None:
				after = " AND (due_date IS NOT NULL OR (due_date IS NULL AND name > %(after_name)s))"
			else:
				after = " AND (due_date > %(after_date)s OR (due_date = %(after_date)s AND name > %(after_name)s))"

	def overview(self):
		info = states.overview_state(
			self.snap.state, self.now, updating=self.snap.updating, job_id=self.snap.job
		)
		figures = {}
		if info.state == "ready":
			for side in self.gate.allowed_sides:
				if states.empty_side_state(self.snap, side) == "calculating":
					info = states.calendar_state(
						self.snap, side, self.snap.today.strftime("%Y-%m"), self.now, window_known=False
					)
					break
				figures[side.lower()] = _open_figures(self.snap, side, self.open_items(side))
		return payload.overview_payload(
			self.head(info.state, job=info.job),
			today=self.snap.today,
			currency=self.currency,
			p=self.precision,
			figures=figures,
			candidates=self.candidates,
		)

	def calendar(self, args):
		from jarvis.payment_calendar.v2.book_sources import month_range
		from jarvis.payment_calendar.v2.lists import _ListRead

		start, end = month_range(args.ym)
		sides = {}
		info = states.StateInfo("ready")
		for side in self.gate.allowed_sides:
			selection = replace(args, kind="month", side=side.lower())
			side_info = self.book_state(selection)
			if side_info.state == "calculating":
				info = side_info
				break
			if side_info.state == "refreshing":
				info = side_info
			read = _ListRead(selection, self.snap)
			items = self.open_items(side, read if args.view == "due" else None)
			rows = self.invoice_rows(read)
			sides[side.lower()] = _calendar_side(self.snap, side, args.view, start, end, rows, items)
		return payload.calendar_payload(
			self.head(info.state, job=info.job, live=info.state != "calculating"),
			view=args.view,
			ym=args.ym,
			currency=self.currency,
			p=self.precision,
			open_state=self.snap.open_state,
			sides=sides,
			candidates=self.candidates,
		)

	def build_list(self, args):
		from jarvis.payment_calendar.v2 import lists

		read = lists._ListRead(args, self.snap)
		info = (
			self.book_state(args)
			if read.book
			else states.StateInfo("ready" if self.snap.open_state == "ready" else "calculating")
		)
		if info.state == "calculating":
			job = info.job or {
				"progress": None,
				"queued": True,
				"retry_after_ms": constants.RETRY_AFTER_MS["queued"],
			}
			data = _pending_payload(
				self.gate,
				"get_list",
				replace(args, page_size=constants.PAGE_SIZE),
				self.snap.today,
				job,
				self.snap.build_version,
			)
			return {"data": data}, None

		entries, totals, party_types = _list_entries(self.list_rows(read), read.day_field, args.kind)
		hidden, candidates = payload._scope(
			self.access[args.side], self.candidates, args.side, view=args.view
		)
		masks.refuse(args.kind, args.view, read.side, hidden, candidates)
		doctypes = totals["voucher_types"]
		sort, order = read.sort(hidden, doctypes)
		if args.view != "posting" and (args.sort == "party" or sort == "party"):
			masked = self.access[args.side]["masked"]
			foreign = masks.masked_foreign_master(read.side, masked)
			if foreign is not None:
				if foreign in party_types:
					if args.sort == "party":
						raise errors.PartySortMasked
					sort, order = read.sort(hidden, doctypes, lists._NON_PARTY_SORTS)
				else:
					hidden = masks.party_sort_hidden(hidden, masked, foreign)
					sort, order = read.sort(hidden, doctypes)
		counts = {}
		if read.book:
			counts[args.side] = totals["count"]
			for side in self.gate.allowed_sides:
				if side == read.side:
					continue
				other = replace(args, side=side.lower())
				if self.book_state(other).state != "calculating":
					counts[other.side] = sum(1 for _ in self.list_rows(lists._ListRead(other, self.snap)))

		compressed = len(entries) * constants.KEY_RECORD_BYTES > constants.KEY_LIST_MAX_BYTES
		if compressed:
			sort, order = read.sort(hidden, doctypes, ("date", "voucher"))
		ordered = _ordered_keys(entries, sort, order)
		records, offsets = _pack_keys(ordered, compressed=compressed)
		return {
			"head": self.head(info.state, live=read.book),
			"open_state": self.snap.open_state,
			"candidates": self.candidates,
			"counts": counts,
			"totals": totals,
			"party_types": sorted(party_types),
			"sort": sort,
			"order": order,
			"list_digest": sha256(records).hexdigest(),
			"offsets": offsets,
		}, records

	def book_state(self, args):
		side = args.side.capitalize()
		month = args.ym or args.date[:7]
		window_known = args.view != "due" or due_book.window_for(self.snap.state, side, self.snap) is not None
		return states.calendar_state(self.snap, side, month, self.now, window_known=window_known)

	def list_rows(self, read):
		include_items = not read.book or read.args.view == "due"
		for item in self.open_items(read.side, read if include_items else None):
			if include_items and item.selected:
				yield item
		if read.book:
			yield from self.invoice_rows(read)

	def invoice_rows(self, read):
		from jarvis.payment_calendar.v2 import lists

		args = read.args
		query, params = read._book_query(None, None, include_items=False)
		rows = self.read_rows(lists._project(query, fields=_READ_FIELDS), params) if query else []
		candidates = self.candidates.setdefault(args.side, {})
		returns = set()
		for start in range(0, len(rows), PS_PARENT_CHUNK):
			visible = self._filter_batch(read.side, rows[start : start + PS_PARENT_CHUNK])
			self.candidate_types(read.side, args.view, visible)
			returns.update(row.voucher_type for row in visible if row.is_return)
			yield from visible

		types = set(candidates.get(args.view, ()))
		hidden = self.access[args.side]["hidden"]
		membership_ids = ("posting_basis",) if args.view == "posting" else ("due_basis", "posting_basis")
		invoice_types = {read.invoice}
		if any(invoice_types.intersection(hidden.get(field, ())) for field in membership_ids):
			present, has_return = self.invoice_memberships(read.side, args.view)
			if present:
				types.add(read.invoice)
			if has_return:
				returns.add(read.invoice)
		candidates[args.view] = sorted(types)
		if args.view == "due":
			candidates["due_returns"] = sorted(returns)

	def invoice_memberships(self, side, basis):
		# A hidden date cannot be tested by polling different months.
		doctype = INVOICE_DOCTYPE[side]
		party_field, party_type, _ = month_book._PARTY_FIELDS[side]
		opening = "AND inv.is_opening != 'Yes'" if basis == "posting" else ""
		ledger_writing = month_book.ledger_writing_sql("inv", side)
		params = {
			"doctype": doctype,
			"party_type": party_type,
			"company": self.gate.company,
			"after": "",
			"batch": PS_PARENT_CHUNK,
		}
		present = False
		remaining = constants.RESTRICTED_READ_MAX_ROWS
		while True:
			params["batch"] = min(PS_PARENT_CHUNK, remaining + 1)
			batch = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- fixed invoice table, party column and filters, all values bound
				f"""SELECT %(doctype)s AS voucher_type, inv.name AS voucher_no,
					%(party_type)s AS party_type, inv.{party_field} AS party, inv.is_return
				FROM `tab{doctype}` inv
				WHERE inv.company = %(company)s AND inv.docstatus = 1 AND inv.name > %(after)s
				  {opening} AND {ledger_writing}
				ORDER BY inv.name LIMIT %(batch)s""",
				params,
				as_dict=True,
			)
			self.count_rows(len(batch), remaining)
			remaining -= len(batch)
			visible = self._filter_batch(side, batch)
			present |= bool(visible)
			has_return = any(row.is_return for row in visible)
			if has_return or (basis == "posting" and present) or len(batch) < params["batch"]:
				return present, has_return
			params["after"] = batch[-1].voucher_no

	def read_rows(self, query, params):
		cap = constants.RESTRICTED_READ_MAX_ROWS
		rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- invoice book and projection SQL use fixed clauses and schema hints, values bound
			f"{query} LIMIT %(restricted_limit)s",
			dict(params, restricted_limit=cap + 1),
			as_dict=True,
		)
		self.count_rows(len(rows), cap)
		return rows

	def count_rows(self, count, remaining):
		self.rows_read += count
		if count > remaining:
			raise errors.InvalidRequest

	def head(self, state, *, job=None, live=False):
		return payload.header(
			self.gate.company,
			state,
			access=self.access,
			today=self.snap.today,
			as_of=states.as_of(self.snap.state, self.now, live=live)["at"],
			job=job,
		)


def _with_term_amounts(read, rows):
	# The batch already holds the stored Open Items. Only fetch the live term shares.
	keys = {
		(row.voucher_no, row.term_idx)
		for row in rows
		if row.selected and row.kind == "term" and row.voucher_type == read.invoice
	}
	matches = defaultdict(list)
	if keys:
		for row in read.restricted_term_amounts(keys):
			matches[row.voucher_no, row.term_idx].append(row)
	for row in rows:
		if row.selected and row.kind == "term":
			terms = matches.get((row.voucher_no, row.term_idx)) if row.voucher_type == read.invoice else None
			for term in terms or (None,):
				yield frappe._dict(
					row,
					net=term.net if term else None,
					grand=term.grand if term else None,
					total=term.total if term else None,
				)
		else:
			yield row


def _open_figures(snap, side, rows):
	ranges = open_reads._bucket_ranges(snap.today)
	buckets = {bucket: open_reads.OpenTotal(start=start, end=end) for bucket, (start, end) in ranges.items()}
	today = adjustments = Decimal(0)
	adjustment_count = pending = 0
	has_rows = False
	for row in rows:
		has_rows = True
		if (row.voucher_type, row.voucher_no) in snap.updating.vouchers or row.kind == "breach":
			pending += 1
			continue
		amount = dec(row.open_company)
		if row.kind == "adjustment":
			adjustments += amount
			adjustment_count += 1
			continue
		bucket = open_reads._bucket(row.due_date or UNDATED, snap.today, ranges["after_this_month"][0])
		previous = buckets[bucket]
		buckets[bucket] = replace(previous, amount=previous.amount + amount, count=previous.count + 1)
		if row.due_date == snap.today:
			today += amount
	total = open_reads.OpenTotal(
		sum((row.amount for row in buckets.values()), Decimal(0)),
		sum(row.count for row in buckets.values()),
	)
	return open_reads.OpenFigures(
		buckets["overdue"].amount,
		today,
		buckets,
		total,
		open_reads.OpenTotal(adjustments, adjustment_count),
		pending,
		side in rebuild.empty_sides(snap.state) and not has_rows,
	)


def _calendar_side(snap, side, basis, start, end, rows, items):
	books = {}
	opens = {}
	types = defaultdict(set)
	zero = month_book.BookSums(0, Decimal(0), Decimal(0), Decimal(0))
	field = basis + "_date"

	def add_book_row(row):
		day = row[field]
		old = books.get(day, zero)
		books[day] = month_book.BookSums(
			old.count + 1,
			old.net + dec(row.net),
			old.grand + dec(row.grand),
			old.total + dec(row.total),
		)
		types[day].add(row.voucher_type)

	for item in items:
		if basis == "due" and item.selected:
			add_book_row(item)
		day = item[field]
		if snap.open_state != "ready" or day is None or day == UNDATED or not start <= day < end:
			continue
		if basis == "posting" and (
			item.kind != "term" or item.voucher_type != INVOICE_DOCTYPE[side] or item.is_opening
		):
			continue
		if basis == "due" and item.kind not in ("term", "due", "breach"):
			continue
		old = opens.get(day, open_reads.OpenDay())
		pending = item.kind == "breach" or (item.voucher_type, item.voucher_no) in snap.updating.vouchers
		opens[day] = (
			replace(old, updating=old.updating + 1)
			if pending
			else open_reads.OpenDay(old.amount + dec(item.open_company), old.count + 1, old.updating)
		)
	for row in rows:
		add_book_row(row)
	return payload.CalendarSide(books, opens, types)


class _ListEntry(NamedTuple):
	key: tuple
	day: date | None
	party: tuple[str, str]
	updating: bool
	amount: Decimal


def _list_entries(rows, day_field, kind):
	totals = dict.fromkeys(("net", "grand", "total", "open_company"), Decimal(0))
	doctypes = set()
	party_types = set()
	entries = []
	for row in rows:
		for field in totals:
			if row[field] is not None:
				totals[field] += dec(row[field])
		doctypes.add(row.voucher_type)
		if row.party_type:
			party_types.add(row.party_type)
		entries.append(
			_ListEntry(
				key_records.row_key(row),
				row[day_field],
				((row.party_name or "").casefold(), (row.party or "").casefold()),
				bool(row.updating),
				abs(dec(row.open_company)) if row.open_company is not None else Decimal(0),
			)
		)
	if kind == "adjustments":
		totals.update(net=None, grand=None)
	stored_totals = {
		"count": len(entries),
		**{field: str(value) if value is not None else None for field, value in totals.items()},
		"voucher_types": sorted(doctypes),
	}
	return entries, stored_totals, party_types


def _ordered_keys(entries, sort, order):
	# A stable second sort keeps the voucher and term tie breaks ascending.
	def tie_break(entry):
		_, doctype, voucher, term, row_id = entry.key
		return voucher, term, row_id, doctype

	ordered = sorted(entries, key=tie_break)
	if sort == "party":
		ordered.sort(key=lambda entry: entry.party, reverse=order == "desc")
	elif sort == "outstanding":

		def outstanding(entry):
			return entry.updating, -entry.amount if order == "desc" else entry.amount

		ordered.sort(key=outstanding)
	elif sort == "date":
		dated = [entry for entry in ordered if entry.day not in (None, UNDATED)]
		undated = [entry for entry in ordered if entry.day in (None, UNDATED)]
		ordered = sorted(dated, key=lambda entry: entry.day, reverse=order == "desc") + undated
	return [entry.key for entry in ordered]


def _pack_keys(ordered, *, compressed):
	records, offsets = key_records.pack_blocks(ordered, compressed=compressed)
	if records is None:
		raise errors.InvalidRequest
	return records, offsets


def _deliver_list(gate, args, today, key, raw, result, stamp, older):
	from jarvis.payment_calendar.v2 import cursor, lists
	from jarvis.payment_calendar.v2.overview import read_access

	if "data" in result:
		if args.cursor:
			raise errors.CursorStale
		return {**result["data"], "page_size": args.page_size}

	party_types = result.get("party_types")
	if party_types is None:
		return None

	access = read_access(gate, stamp[0])
	if args.view != "posting" and (args.sort == "party" or result["sort"] == "party"):
		foreign = masks.masked_foreign_master(args.side.capitalize(), access[args.side]["masked"])
		if foreign is not None:
			# A delta can change the party types in the filtered list.
			if older:
				return None
			if foreign in party_types:
				if args.sort == "party":
					raise errors.PartySortMasked
				return None

	stored = result["totals"]
	count = stored["count"]
	size = args.page_size
	binding = {
		"key": key,
		"stamp": result["stamp"],
		"digest": result["list_digest"],
		"sort": result["sort"],
		"order": result["order"],
		"page_size": size,
	}
	number = lists._page_number(args.cursor, binding, count, size)
	selected = _page_keys(key, raw, number, size, count, result.get("offsets"))
	rows = []
	partial = False
	open_state = result["open_state"]
	if selected:
		snap = _open_snapshot(gate.company, today)
		if snap.build_version != stamp[0]:
			raise errors.TemporarilyUnavailable
		read = lists._ListRead(args, snap)
		if not read.book and snap.open_state != "ready":
			raise errors.TemporarilyUnavailable
		rows = _find_page_rows(read, selected)
		scope, failed = _sales_scope(gate.actor) if read.side == "Receivable" else (None, False)
		if failed:
			rows, partial = [], True
		else:
			rows, partial = visible_rows(
				gate.company,
				read.side,
				rows,
				scope,
				voucher_doctypes=gate.voucher_doctypes,
				ledger_types=gate.ledger_types,
			)
		partial |= len(rows) != len(selected)
		open_state = snap.open_state

	head = result["head"]
	for side, entry in access.items():
		if head["access"][side]["status"] == "partial":
			entry["status"] = "partial"
	if partial:
		access[args.side]["status"] = "partial"
	head["access"] = access
	if older:
		head.update(state="refreshing", job=None)
	totals = payload.ListTotals(
		count,
		*(
			dec(stored[name]) if stored[name] is not None else None
			for name in ("net", "grand", "total", "open_company")
		),
		stored["voucher_types"],
	)
	page = lists._numbered_page(totals, (), number, size, binding)
	data = _list_payload(
		args,
		head,
		_company_currency(gate.company),
		formats.share_precision(gate.company),
		open_state,
		result["candidates"],
		result["counts"],
		totals,
		rows,
		result["sort"],
		result["order"],
		number,
		page.previous,
		page.next,
	)
	if partial:
		data.update(counts=None, total=None, pages=None, list_total=None, prev_cursor=None, next_cursor=None)
	return data


def _page_keys(key, raw, number, size, count, offsets):
	def fetch(start, end):
		return frappe.cache.eval(_PAGE, 2, key, _rows_key(key), raw, start, end)

	return key_records.page(number, size, count, fetch, offsets=offsets)


def _find_page_rows(read, selected):
	from jarvis.payment_calendar.v2 import lists

	return lists._rows_for_keys(read, selected, allow_missing=True)


def _list_payload(
	args,
	head,
	currency,
	precision,
	open_state,
	candidates,
	counts,
	totals,
	rows,
	sort,
	order,
	number,
	previous,
	following,
):
	from jarvis.payment_calendar.v2 import lists

	rows = [lists._row_input(row) for row in rows]
	currency_formats = lists._currency_formats(rows, head["access"][args.side]["hidden"], currency)
	return payload.list_payload(
		head,
		kind=args.kind,
		side=args.side,
		currency=currency,
		p=precision,
		open_state=open_state,
		counts=counts,
		totals=totals,
		rows=rows,
		formats=currency_formats,
		candidates=candidates,
		sort=sort,
		order=order,
		page=number,
		page_size=args.page_size,
		view=args.view,
		date=args.date,
		ym=args.ym,
		bucket=args.bucket,
		prev_cursor=previous,
		next_cursor=following,
	)
