"""Payment Calendar v2 gate: the entry gate, the per-doctype masks, the unrestricted test and the row gate
(design 5, O30-1, K-31).

`entry` replaces `access.authorize_scope` for v2. It refuses a user who may not use the calendar and says,
per side, whether the side is open. `masked_fields` lists the mask-list fields the user cannot see, each one
under its OWN doctype, so `Sales Invoice.due_date` and `Payment Schedule.due_date` stay two entries.
`by_voucher_doctype` is the second step: it groups the entries under the voucher doctype whose rows they
hide, so a Payment Schedule field lands under its parent invoice doctype (contract `access.<side>.hidden`).

`unrestricted` says whether the session user may read the index aggregate (K-5, K-31). It fails closed: a test
that cannot decide restricts and queues a `permission_drift` alert. `visible` is the row gate of the restricted
path: a refused batch gate falls back to the per-document check, and any other error removes the rows.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from secrets import token_hex
from typing import NamedTuple

import frappe
from frappe import _
from frappe.core.doctype.server_script.server_script_utils import get_server_script_map
from frappe.core.doctype.user_permission.user_permission import get_user_permissions
from frappe.desk.query_report import has_unrestricted_read_access
from frappe.permissions import get_allowed_docs_for_doctype, get_role_permissions
from pypika.terms import Parameter
from rq.timeouts import JobTimeoutException

from jarvis import permission_hooks
from jarvis.payment_calendar import (
	access,
	batch_permission,
	compatibility,
	eligibility,
	permissions,
	redis_slots,
	routing,
)
from jarvis.payment_calendar.errors import TIMEOUTS, CalendarSourceUnavailable, TemporarilyUnavailable
from jarvis.payment_calendar.open_index import metrics, state
from jarvis.payment_calendar.open_index.constants import (
	DOCTYPE_OPEN_ITEM,
	DOCTYPE_STATE,
	INDEX_FORMAT,
	INVOICE_DOCTYPE,
	SIDES,
)
from jarvis.payment_calendar.open_index.keys import key as company_key
from jarvis.payment_calendar.v2.constants import STATEMENT_MAX_S, SYNC_STATEMENT_S
from jarvis.payment_calendar.v2.errors import LedgerScoped

PAYMENT_SCHEDULE = "Payment Schedule"
_PAYMENT_LEDGER = "Payment Ledger Entry"
OPEN = "ok"
FORBIDDEN = "forbidden"
DRIFT = "drift"
EVALUATOR_ERROR = "evaluator_error"
_PARTY_COMPANIES_TTL_S = 300
_LEDGER_GUARD_TTL_S = 300
_LEDGER_GUARD_ERROR_TTL_S = 5
_LEDGER_GUARD_LEASE_S = 2 * SYNC_STATEMENT_S
_GUARD_NONE = "none"
_GUARD_OK = "ok"
_GUARD_CACHED = "cached"
_GUARD_ERROR = "error"
_GUARD_REF_OWNER_ONLY = "ref_owner_only"
_GUARD_REF_MASKED = "ref_masked"
_CACHED_GUARD_ERROR = b'"error"'

# Design 5 "Unrestricted test" (2): the doctypes the index read touches, and "*". Customer and Supplier carry the
# v16 Company Restriction hooks (ERPNext v16 hooks.py:355-356, 376-377). Every voucher_type and party_type of the
# company's current build is added (E-l and custom ones).
_HOOK_KINDS = ("permission_query_conditions", "has_permission")
_HOOK_DOCTYPES = (
	"Account",
	"Sales Invoice",
	"Purchase Invoice",
	"Journal Entry",
	"Payment Entry",
	"Payment Ledger Entry",
	"GL Entry",
	"*",
	"Customer",
	"Supplier",
)
_VOUCHER_DOCTYPES = ("Payment Entry", "Journal Entry")
VOUCHER_READ_DOCTYPES = frozenset((*INVOICE_DOCTYPE.values(), *_VOUCHER_DOCTYPES))
_PARTY_DOCTYPES = frozenset(("Customer", "Supplier"))
# The rule of `cache_eligibility._owner_only`: an owner limit on any of these narrows the rows.
_OWNER_LIMITED = frozenset({"read", "report", "select"})

# Mask list (design 5 + P-1 + P-2a + U-27 + contract 4.2). A field the doctype does not have is left out.
_INVOICE_FIELDS = (
	"posting_date",
	"due_date",
	"base_net_total",
	"net_total",
	"base_total_taxes_and_charges",
	"total_taxes_and_charges",
	"base_grand_total",
	"grand_total",
	"base_rounded_total",
	"rounded_total",
	"base_rounding_adjustment",
	"rounding_adjustment",
	"outstanding_amount",
	"currency",
	"party_account_currency",
	"is_return",
	"return_against",
	"is_opening",
	"on_hold",
)
_PARTY_FIELDS = {
	"Receivable": ("customer", "customer_name"),
	"Payable": ("supplier", "supplier_name"),
}
_SCHEDULE_FIELDS = (
	"due_date",
	"invoice_portion",
	"payment_amount",
	"base_payment_amount",
	"paid_amount",
	"discounted_amount",
	"outstanding",
	"base_outstanding",
)
# The non-invoice vouchers E-l can place as a due. The doctypes of the company's index are added by the caller.
_VOUCHER_FIELDS = ("posting_date", "due_date", "is_opening", "party", "party_type")
# The ledger row shares the voucher dates and opening flag and also shows currency.
_LEDGER_SHOWN_FIELDS = ("posting_date", "due_date", "currency", "is_opening")
_PARTY_DOCTYPE_FIELDS = {
	"Customer": ("customer_name",),
	"Supplier": ("supplier_name",),
}
_PARTY_NAME_LABELS = {"Customer": "Customer Name", "Supplier": "Supplier Name"}
PARTY_MASTER = {"Receivable": "Customer", "Payable": "Supplier"}


class MaskedField(NamedTuple):
	doctype: str  # the field's own doctype
	fieldname: str
	parent_doctype: str  # the voucher doctype whose rows it hides: the invoice for a Payment Schedule field
	label: str  # the translated field label


class LedgerSet(NamedTuple):
	allowed: frozenset
	withheld: tuple
	guard: str


class _Withheld(NamedTuple):
	employee: bool
	side_changed: bool
	account: str | None


@dataclass(frozen=True)
class Gate:
	company: str
	actor: str
	status: dict  # side -> "ok" | "forbidden"
	masked: dict  # side -> tuple[MaskedField, ...]; empty for a forbidden side
	sales_person_rowgate: bool  # a Sales Person User Permission narrows the Receivable rows (B2)
	voucher_doctypes: tuple = ()  # the E-l voucher doctypes of the current build that `masked` was read for
	build_version: int = 0
	ledger_types: frozenset = frozenset()
	ledger_withheld: tuple = ()
	ledger_guard: str = _GUARD_NONE

	@property
	def allowed_sides(self) -> tuple:
		return tuple(side for side in SIDES if self.status[side] == OPEN)


def entry(company: str) -> Gate:
	"""The §5 entry gate. Raises `frappe.PermissionError` for a user who may not use the calendar or the
	company, and when no side is open (contract `get_context` -> `forbidden`)."""
	actor = access.refresh_actor_access()
	# A fresh access check can change the field permissions.
	frappe.local.pcal_indexed_master_masks = {}
	permissions.require_company(company)
	require_ledger(company, actor)
	status = {side: _side_status(company, side) for side in SIDES}
	if OPEN not in status.values():
		raise frappe.PermissionError("No Payment Calendar report is available to you.")
	current = state.get(company)
	build = (current.build_version or 0) if current else 0
	vouchers, parties = _index_doctypes(company, build, parties_for_ledger_only=True)
	sides = tuple(side for side in SIDES if status[side] == OPEN)
	ledger = ledger_types(company, build, vouchers, parties, sides, actor)
	gate = Gate(
		company=company,
		actor=actor,
		status=status,
		masked={
			side: tuple(
				masked_fields(
					side,
					voucher_doctypes=_extra_vouchers(vouchers),
					indexed_masks=indexed_master_masks(company, side, build),
					ledger_types=ledger.allowed,
				)
			)
			if status[side] == OPEN
			else ()
			for side in SIDES
		},
		sales_person_rowgate=status["Receivable"] == OPEN and _has_sales_person_permission(),
		voucher_doctypes=tuple(sorted(vouchers)),
		build_version=build,
		ledger_types=ledger.allowed,
		ledger_withheld=ledger.withheld,
		ledger_guard=ledger.guard,
	)
	record_ledger_metrics(gate)
	if ledger.allowed:
		frappe.logger("payment_calendar").debug("pcal2 ledger rule types=%s", sorted(ledger.allowed))
	return gate


def ledger_only(doctype: str, parties: frozenset, user: str | None = None) -> bool:
	"""Apply the report's ledger rule to non-readers of a ledger-only voucher type."""
	# Core vouchers and build parties keep their gates without reading site Party Types.
	if doctype in VOUCHER_READ_DOCTYPES or doctype in parties or doctype in _party_types():
		return False
	# Check the DocType before role access, which loads its metadata.
	if not _doctype_exists(doctype):
		return False
	return not _role_read(doctype, user)


def ledger_types(company, build_version, vouchers, parties, sides, user=None, *, conn=None) -> LedgerSet:
	"""Find voucher types that can follow the AR/AP report and queue any guard alerts."""
	candidates = frozenset(doctype for doctype in vouchers if ledger_only(doctype, parties, user))
	if not candidates:
		return LedgerSet(frozenset(), (), _GUARD_NONE)
	user = user or frappe.session.user
	if not all(has_unrestricted_read_access(INVOICE_DOCTYPE[side], user) for side in sides):
		return _ref_restricted(_GUARD_REF_OWNER_ONLY)
	if any(_ref_masked(INVOICE_DOCTYPE[side], user) for side in sides):
		return _ref_restricted(_GUARD_REF_MASKED)
	withheld, guard = _report_guard(company, build_version, candidates, conn=conn)
	return LedgerSet(candidates.difference(withheld), tuple(sorted(withheld)), guard)


def _ref_restricted(reason):
	frappe.logger("payment_calendar").debug("pcal2 ledger rule withheld ledger_guard=%s", reason)
	return LedgerSet(frozenset(), (), reason)


def record_ledger_metrics(gate):
	fields = getattr(frappe.local, "pcal_v2_metrics", None)
	if fields is not None:
		fields.update(ledger_metrics(gate))


def ledger_metrics(gate):
	return {
		"ledger_types": tuple(name.replace(" ", "_") for name in sorted(gate.ledger_types)),
		"ledger_withheld": tuple(name.replace(" ", "_") for name in gate.ledger_withheld),
		"ledger_guard": gate.ledger_guard,
	}


@frappe.request_cache
def _party_types() -> frozenset:
	# The gate needs all Party Type names regardless of user permissions.
	return frozenset(frappe.get_all("Party Type", pluck="name"))


@frappe.request_cache
def _doctype_exists(doctype: str) -> bool:
	return bool(frappe.db.exists("DocType", doctype))


@frappe.request_cache
def _ref_masked(invoice_doctype: str, user: str) -> bool:
	"""The report applies the invoice DocType's masks to every row on v16."""
	if user == "Administrator" or not compatibility.has_native_field_masks():
		return False
	meta = frappe.get_meta(invoice_doctype)
	return compatibility.masked_at_unreadable_level(meta, _LEDGER_SHOWN_FIELDS, user=user)


def require_ledger(company: str, actor: str, *, lock: bool = False) -> None:
	"""Refuse access when User Permissions limit the ledger lines."""
	try:
		scoped = ledger_scoped(company, actor, lock=lock)
	except Exception as exc:
		if _must_propagate(exc) or isinstance(exc, TIMEOUTS):
			raise
		metrics.queue_alert("ledger_scope_failed", company, f"rule_read_failed class={type(exc).__name__}")
		raise TemporarilyUnavailable from None
	if scoped:
		raise LedgerScoped


def ledger_scoped(company: str | None, actor: str, *, lock: bool = False) -> bool:
	"""Check ledger and party filters. An empty company is an export of unknown origin."""
	if actor == "Administrator":
		return False
	if company is None and not lock:
		# Boot needs the party type on each permission row, without a second query.
		permission = frappe.qb.DocType("User Permission")
		party_type = frappe.qb.DocType("Party Type")
		query = (
			frappe.qb.from_(permission)
			.left_join(party_type)
			.on((party_type.name == permission.allow) & party_type.account_type.isin(SIDES))
			.select(permission.allow, permission.applicable_for, party_type.name.as_("ledger_party_type"))
			.where(permission.user == Parameter("%s"))
		).get_sql()
	else:
		query = """
			SELECT `allow`, for_value, applicable_for, hide_descendants
			FROM `tabUser Permission` WHERE user = %s
		"""
		if lock:
			query += " LOCK IN SHARE MODE"
	rows = frappe.db.sql(query, (actor,), as_dict=True)
	if not rows:
		return False

	from erpnext.accounts.utils import get_link_fields_grouped_by_option, get_party_types_from_account_type

	link_map = get_link_fields_grouped_by_option(_PAYMENT_LEDGER)
	link_map[_PAYMENT_LEDGER] = ["name"]

	company_rows = []
	for row in rows:
		if row.allow not in link_map or row.applicable_for not in (None, "", _PAYMENT_LEDGER):
			continue
		if row.allow == "Company" and link_map["Company"] == ["company"]:
			company_rows.append(row)
		else:
			return True
	# Legacy exports and exports from renamed or deleted companies have an empty source.
	# Revoke them when a Company permission applies because the source cannot be verified.
	if (
		company is not None
		and company_rows
		and (not company or not _ledger_company_allowed(company, company_rows))
	):
		return True

	# A party permission for another document type gives the report an empty allow-list.
	parties = (
		{row.ledger_party_type for row in rows if row.ledger_party_type}
		if company is None and not lock
		else get_party_types_from_account_type(("in", SIDES))
	)
	party_permissions = {row.allow for row in rows}
	allowed_parties = {row.allow for row in rows if row.applicable_for in (None, "", row.allow)}
	return bool((party_permissions - allowed_parties).intersection(parties))


def _ledger_company_allowed(company: str, rows) -> bool:
	if any(row.for_value == company for row in rows):
		return True
	ancestors = tuple({row.for_value for row in rows if not row.hide_descendants})
	if not ancestors:
		return False
	matches = frappe.db.sql(
		"""
		SELECT 1 FROM `tabCompany` AS child JOIN `tabCompany` AS parent
		  ON child.lft > parent.lft AND child.rgt < parent.rgt
		WHERE child.name = %s AND parent.name IN %s
		LIMIT 1
		""",
		(company, ancestors),
	)
	return bool(matches)


def masked_fields(
	side: str, *, voucher_doctypes=(), indexed_masks=(), ledger_types=frozenset()
) -> list[MaskedField]:
	"""The mask-list fields of `side` that the session user cannot see, each under its own doctype: every field of
	a voucher doctype the user cannot `read` (a user with `select` only gets the parent's search fields and has the
	child-table fields dropped by Frappe, so they count as hidden), a native mask at a permlevel the user lacks,
	or a permlevel above 0 without read.

	`voucher_doctypes` adds the E-l doctypes of the company's index to the fixed Payment Entry / Journal Entry.
	`indexed_masks` adds party master masks already read on the caller's snapshot."""
	readable: dict[str, bool] = {}
	fields = [
		field
		for field in mask_list(side, voucher_doctypes=voucher_doctypes)
		if _is_hidden(field, readable, ledger_types=ledger_types)
	]
	if indexed_masks:
		masked = {(field.doctype, field.fieldname) for field in fields}
		fields.extend(field for field in indexed_masks if (field.doctype, field.fieldname) not in masked)
	return fields


def mask_list(side: str, *, voucher_doctypes=()) -> list[MaskedField]:
	"""Every mask-list field of `side`, visible or not."""
	invoice = _invoice_doctype(side)
	vouchers = dict.fromkeys((*_VOUCHER_DOCTYPES, *voucher_doctypes))
	parties = _side_party_types(side)
	fields = [
		(invoice, invoice, _INVOICE_FIELDS + _PARTY_FIELDS[side]),
		(PAYMENT_SCHEDULE, invoice, _SCHEDULE_FIELDS),
		*((doctype, doctype, _VOUCHER_FIELDS) for doctype in vouchers),
		*(
			(doctype, doctype, names)
			for doctype, names in _PARTY_DOCTYPE_FIELDS.items()
			if doctype in parties
		),
	]
	return [
		MaskedField(doctype, df.fieldname, parent, _(df.label or df.fieldname))
		for doctype, parent, names in fields
		if frappe.db.exists("DocType", doctype)
		for df in _fields_of(doctype, names)
	]


@frappe.request_cache
def _side_party_types(side):
	from erpnext.accounts.utils import get_party_types_from_account_type

	return frozenset((PARTY_MASTER[side], *get_party_types_from_account_type(side)))


def indexed_master_masks(
	company: str, side: str, build_version: int, *, conn=None
) -> tuple[MaskedField, ...]:
	"""Read party masks once on each request's gated build and connection."""
	if not build_version:
		return ()
	cache = getattr(frappe.local, "pcal_indexed_master_masks", None)
	if cache is None:
		return _read_indexed_master_masks(company, side, build_version, conn)
	actor = getattr(getattr(frappe.local, "session", None), "user", None)
	key = (actor, company, side, build_version, conn)
	if key not in cache:
		cache[key] = _read_indexed_master_masks(company, side, build_version, conn)
	return cache[key]


def clear_indexed_master_masks():
	"""Discard masks when a read must use a new snapshot."""
	cache = getattr(frappe.local, "pcal_indexed_master_masks", None)
	if cache is not None:
		cache.clear()


def _read_indexed_master_masks(company, side, build_version, conn):
	try:
		return _foreign_master_masks(company, side, build_version, conn)
	except Exception as exc:
		if _must_propagate(exc):
			raise
		frappe.logger("payment_calendar").warning("pcal2 party mask failed class=%s", type(exc).__name__)
		return tuple(
			MaskedField(doctype, name, doctype, _(_PARTY_NAME_LABELS[doctype]))
			for doctype, names in _PARTY_DOCTYPE_FIELDS.items()
			for name in names
		)


def _foreign_master_masks(company, side, build_version, conn):
	foreign = PARTY_MASTER["Payable" if side == "Receivable" else "Receivable"]
	if foreign in _side_party_types(side):
		return ()
	hidden = party_master_masks(foreign)
	if not hidden:
		return ()
	item = frappe.qb.DocType(DOCTYPE_OPEN_ITEM)
	bind = Parameter("%s")
	query = (
		frappe.qb.from_(item)
		.force_index("company_build_party")
		.select(1)
		.where(
			(item.company == bind)
			& (item.build_version == bind)
			& (item.party_type == bind)
			& (item.side == bind)
		)
		.limit(1)
	)
	rows = select(query.get_sql(), (company, build_version, foreign, side), conn=conn)
	return hidden if rows else ()


def party_master_masks(doctype: str) -> tuple[MaskedField, ...]:
	"""Check the name fields of a party master without consulting the index."""
	names = _PARTY_DOCTYPE_FIELDS.get(doctype)
	if not names or not frappe.db.exists("DocType", doctype):
		return ()
	fields = (
		MaskedField(doctype, df.fieldname, doctype, _(df.label or df.fieldname))
		for df in _fields_of(doctype, names)
	)
	readable: dict[str, bool] = {}
	return tuple(field for field in fields if _is_hidden(field, readable))


def by_voucher_doctype(masked) -> dict[str, frozenset]:
	"""voucher doctype -> {(doctype, fieldname)} of the entries that hide its rows."""
	grouped: dict[str, set] = {}
	for field in masked:
		grouped.setdefault(field.parent_doctype, set()).add((field.doctype, field.fieldname))
	return {doctype: frozenset(pairs) for doctype, pairs in grouped.items()}


def _invoice_doctype(side: str) -> str:
	if side not in INVOICE_DOCTYPE:
		raise frappe.ValidationError("Choose payables or receivables.")
	return INVOICE_DOCTYPE[side]


def _fields_of(doctype: str, names):
	meta = frappe.get_meta(doctype)
	return [df for name in names if (df := meta.get_field(name))]


def _is_hidden(field: MaskedField, readable: dict[str, bool], *, ledger_types=frozenset()) -> bool:
	# Frappe drops what a `select`-only user may not read (v16 `query.py` skips child fields and child queries,
	# v15 `db_query.apply_fieldlevel_read_permissions` removes them): the figure must see "hidden", never zero.
	root = field.parent_doctype
	if root not in readable:
		readable[root] = _role_read(root)
	if not readable[root]:
		return root not in ledger_types
	meta = frappe.get_meta(field.doctype)
	if meta.istable and _table_unreadable(root, meta):
		return True
	df = meta.get_field(field.fieldname)
	parenttype = field.parent_doctype if meta.istable else None
	permlevel = df.permlevel or 0
	# The voucher gate also covers child tables and treats a blank permlevel as level zero.
	if df.get("mask") and permlevel not in set(meta.get_permlevel_access("mask", parenttype)):
		return True
	return permlevel > 0 and permlevel not in set(meta.get_permlevel_access("read", parenttype))


def _table_unreadable(parent: str, child_meta) -> bool:
	"""True when the parent's own field for this child table sits on a permlevel the user cannot read.

	Frappe then removes the whole table from the document (v16 `document.py` apply_fieldlevel_read_permissions,
	v15 the same), so every child field is hidden whatever its own permlevel (CDX-1).
	"""
	parent_meta = frappe.get_meta(parent)
	for table_field in parent_meta.get_table_fields():
		if table_field.options != child_meta.name:
			continue
		permlevel = table_field.permlevel or 0
		if permlevel > 0 and permlevel not in set(parent_meta.get_permlevel_access("read")):
			return True
	return False


def _role_read(doctype: str, user: str | None = None) -> bool:
	"""Role-level `read` of the doctype, shares ignored. `select` does not count: Frappe lets a `select`-only user
	through its row gate, but drops the child-table fields it may not read (`frappe.only_has_select_perm`)."""
	return _role_access(doctype, need_read=True, user=user)


def _role_access(doctype: str, *, need_read: bool, user: str | None = None) -> bool:
	permission = "read" if need_read else "select"
	return bool(frappe.has_permission(doctype, permission, user=user, ignore_share_permissions=True))


def side_open_for_role(side: str) -> bool:
	"""Check report access and voucher read access. An ordinary permission refusal is quiet."""
	try:
		return permissions.can_run_standard_report(permissions.REPORTS[side]) and all(
			_role_read(doctype) for doctype in (INVOICE_DOCTYPE[side], *_VOUCHER_DOCTYPES)
		)
	except frappe.PermissionError:
		return False


def _side_status(company: str, side: str) -> str:
	"""`ok` when the user has the side's report and may `read` its voucher doctypes: the invoice, Payment Entry and
	Journal Entry. `select` is not enough (a `select`-only user sees no amount fields): that side is forbidden."""
	try:
		permissions.require_company(company)
	except frappe.PermissionError:
		return FORBIDDEN
	return OPEN if side_open_for_role(side) else FORBIDDEN


def _has_sales_person_permission() -> bool:
	"""v16 Accounts Receivable filters by a Sales Person User Permission, v15 does not: both get a row gate."""
	return bool(get_user_permissions().get("Sales Person"))


def unrestricted(company: str, build_version: int, *, conn=None, actor=None) -> tuple[bool, list[str]]:
	"""(True, []) when the session user may take the index-aggregate path, else (False, sorted reasons).

	All five conditions of design 5 must hold (K-31, B1): (1) no User Permission on a doctype other than Company,
	and unscoped Company permissions allow the company and its indexed parties; (2) no counted permission hook and no
	Permission Query Server Script on the fixed doctypes and every voucher and party type of `build_version`;
	(3) role-level read on every voucher and party doctype: not owner-only, not shared-only; (4) no hidden mask-list
	field on an open side; (5) no Sales Person row gate. A hook counts unless it is audited, the audited sources
	have not drifted, and the user has no Company permission under a configured Company Restriction.

	An unclassified permission source or evaluator error restricts and queues a `permission_drift` alert.
	An index change raises TemporarilyUnavailable. Job deadlines and rollback errors also propagate.
	With a dedicated snapshot, use its build version and read its indexed types and company links on that connection.
	"""
	require_ledger(company, actor or frappe.session.user)
	try:
		reasons = _restriction_reasons(company, build_version, conn=conn, actor=actor)
		failed = False
	except TemporarilyUnavailable:
		raise
	except Exception as exc:
		if _must_propagate(exc) or isinstance(exc, TIMEOUTS):
			raise
		reasons, failed = {EVALUATOR_ERROR, DRIFT}, True
		message = f"unrestricted test failed class={type(exc).__name__}"
	if DRIFT in reasons:
		if not failed:
			message = "permission source changed or unknown"
		metrics.queue_alert("permission_drift", company, message)
	return not reasons, sorted(reasons)


class IndexStamp(NamedTuple):
	writer_epoch: int
	build_version: int
	modified: datetime
	last_delta_at: datetime | None
	building_version: int


def index_stamp(company, *, conn=None) -> IndexStamp | None:
	"""Read the open-index stamp on the connection that reads the index."""
	rows = select(
		f"SELECT writer_epoch, build_version, modified, last_delta_at, building_version "
		f"FROM `{state.TABLE}` WHERE name = %s",
		(company,),
		conn=conn,
	)
	if not rows:
		return None
	return IndexStamp(**rows[0])


def select(query, params=(), *, conn=None):
	"""Run a buffered read on the caller's connection."""
	if conn is None:
		return frappe.db.sql(query, params, as_dict=True)
	with conn.cursor() as cursor:
		cursor.execute(query, params)
		columns = [column[0] for column in cursor.description]
		return [frappe._dict(zip(columns, row, strict=True)) for row in cursor]


def visible(
	doctype: str, names, *, need_read: bool = True, raise_on_failure: bool = False, ledger_types=frozenset()
) -> tuple[set, bool]:
	"""Return names the session user may see and whether the gate was partial.

	On `CalendarSourceUnavailable`, use the query and per-document checks and queue a site-wide
	`permission_drift` alert. A failed gate removes the rows and sets `partial`, or raises
	`TemporarilyUnavailable` for exports. Vouchers need Read access. Party IDs can use Select access.
	"""
	names = {name for name in names if name}
	if not names:
		return set(), False
	if doctype in ledger_types:
		return names, False
	try:
		if not _role_access(doctype, need_read=need_read):
			return set(), True
		return permissions.visible_names(doctype, names), False
	except CalendarSourceUnavailable:
		return _visible_per_document(doctype, names, raise_on_failure=raise_on_failure)
	except Exception as exc:
		return _gate_failed(exc, raise_on_failure=raise_on_failure)


def _visible_per_document(doctype: str, names: set, *, raise_on_failure: bool) -> tuple[set, bool]:
	# No company here: the empty name is the site-wide alert bucket, as the batch gate counts its events.
	metrics.queue_alert("permission_drift", "", "row gate batch refused, per document check used")
	try:
		allowed = _query_allowed(doctype, names)
		ptype = "select" if frappe.only_has_select_perm(doctype) else "read"
		return permissions._visible_names_per_doc(doctype, allowed, ptype), False
	except (frappe.PermissionError, frappe.DoesNotExistError):
		return set(), False
	except Exception as exc:
		return _gate_failed(exc, raise_on_failure=raise_on_failure)


def _query_allowed(doctype: str, names: set) -> set:
	"""The names Frappe's query gate lets through (get_list: permission_query_conditions, User Permissions)."""
	ordered = sorted(names)
	allowed = set()
	for offset in range(0, len(ordered), 500):
		batch_permission.check_permission_stop()
		allowed.update(
			frappe.get_list(
				doctype,
				filters={"name": ["in", ordered[offset : offset + 500]]},
				pluck="name",
				limit_page_length=0,
			)
		)
	return allowed


def _gate_failed(exc: Exception, *, raise_on_failure: bool = False) -> tuple[set, bool]:
	# Exports abort the read on a failed check, including a lost database connection.
	if isinstance(exc, JobTimeoutException) or (not raise_on_failure and _must_propagate(exc)):
		raise exc
	frappe.logger("payment_calendar").warning("pcal2 row gate failed class=%s", type(exc).__name__)
	if raise_on_failure:
		raise TemporarilyUnavailable from exc
	return set(), True


def _must_propagate(exc: BaseException) -> bool:
	"""A job deadline, or a database error that may have rolled the transaction back, is not a gate result."""
	return isinstance(exc, JobTimeoutException) or routing.may_have_rolled_back(exc)


def _restriction_reasons(company: str, build_version: int, *, conn, actor) -> set[str]:
	user = actor if actor is not None else frappe.session.user
	user_permissions = get_user_permissions(user)
	if not isinstance(user_permissions, Mapping):
		raise TypeError("User Permissions of an unknown shape")
	vouchers, parties = _index_doctypes(company, build_version, conn=conn)
	indexed = vouchers | parties
	sides = [side for side in SIDES if _side_status(company, side) == OPEN]
	ledger = ledger_types(company, build_version, vouchers, parties, sides, user, conn=conn).allowed
	reasons = _user_permission_reasons(company, user_permissions)
	if _company_party_restricted(company, build_version, user_permissions.get("Company"), parties, conn=conn):
		reasons.add("company_party")
	reasons |= _hook_reasons(indexed, user_permissions)
	if set(get_server_script_map()["permission_query"]) & ({*_HOOK_DOCTYPES, *indexed} - {"*"}):
		reasons.add("server_script_query")
	voucher_types = VOUCHER_READ_DOCTYPES | vouchers
	reasons |= _read_reasons(voucher_types - ledger, user)
	reasons |= _read_reasons((_PARTY_DOCTYPES | parties) - voucher_types, user, need_read=False)
	reasons |= _mask_reasons(sides, vouchers, company, build_version, conn=conn, ledger_types=ledger)
	if not sides:
		reasons.add("no_open_side")
	if "Receivable" in sides and _has_sales_person_permission():
		reasons.add("sales_person_rowgate")
	return reasons


def _company_party_restricted(company, build_version, company_permissions, parties, *, conn) -> bool:
	if not company_permissions:
		return False
	# The month book also contains settled invoices, whose parties can be absent from the open index.
	if any(_company_link_fields(doctype) for doctype in _PARTY_DOCTYPE_FIELDS):
		return True
	fields = {doctype: _company_link_fields(doctype) for doctype in sorted(parties)}
	if not any(fields.values()):
		return False
	stamp = None
	if conn is None:
		stamp = index_stamp(company)
		if not stamp or stamp.build_version != build_version:
			raise TemporarilyUnavailable
	strict = frappe.get_system_settings("apply_strict_user_permissions")
	empty_allowed = set() if strict else {""}
	for doctype, fieldnames in fields.items():
		allowed = set(get_allowed_docs_for_doctype(company_permissions, doctype))
		for fieldname in fieldnames:
			values = (
				party_companies(company, stamp, doctype, fieldname)
				if conn is None
				else _read_party_companies(company, build_version, doctype, fieldname, conn=conn)
			)
			if None in values or (allowed and values - allowed - empty_allowed):
				return True
	return False


@frappe.request_cache
def _company_link_fields(doctype):
	return tuple(
		df.fieldname
		for df in frappe.get_meta(doctype).get_link_fields()
		if df.options == "Company" and not df.get("ignore_user_permissions")
	)


def _index_doctypes(
	company: str, build_version: int, *, conn=None, parties_for_ledger_only=False
) -> tuple[frozenset, frozenset]:
	"""The DISTINCT voucher types and party types of one build (indexes `company_build_voucher` / `_party`)."""
	vouchers = indexed_voucher_types(company, build_version, conn=conn)
	if not build_version or (parties_for_ledger_only and not vouchers - VOUCHER_READ_DOCTYPES):
		return vouchers, frozenset()
	return vouchers, _distinct_types("party_type", company, build_version, conn=conn)


_DISTINCT_COLUMNS = frozenset({"voucher_type", "party_type"})


def indexed_voucher_types(company, build_version, *, conn=None) -> frozenset:
	return (
		_distinct_types("voucher_type", company, build_version, conn=conn) if build_version else frozenset()
	)


def _distinct_types(column: str, company: str, build_version: int, *, conn=None) -> frozenset:
	if column not in _DISTINCT_COLUMNS:
		raise ValueError("Unknown open item column.")
	query = (
		f"SELECT DISTINCT {column} FROM `tab{DOCTYPE_OPEN_ITEM}` "  # nosemgrep: frappe-sql-format-injection -- column is allowlisted, table is a constant; values are bound
		"WHERE company = %s AND build_version = %s"
	)
	rows = select(query, (company, build_version), conn=conn)
	return frozenset(row[column] for row in rows) - {None, ""}


@frappe.request_cache
def party_companies(company, stamp, party_doctype, field):
	"""Cache the party companies by the whole open-index stamp, including same-build delta changes."""
	digest = sha256(repr((stamp, party_doctype, field)).encode()).hexdigest()
	key = company_key(company, "party-companies", digest)
	raw = frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- company_key adds the site prefix
		key,
	)
	if raw is not None:
		values = json.loads(raw)
		if not isinstance(values, list) or any(
			value is not None and not isinstance(value, str) for value in values
		):
			raise ValueError("Party company cache has an unknown shape.")
		return frozenset(values)
	values = _read_party_companies(company, stamp.build_version, party_doctype, field)
	# At READ COMMITTED, a delta can publish between the stamp and this read.
	if index_stamp(company) != stamp:
		raise TemporarilyUnavailable
	frappe.cache.set(  # nosemgrep: frappe-cache-breaks-multitenancy -- company_key adds the site prefix, store raw JSON with a TTL
		key,
		json.dumps(list(values)),
		ex=_PARTY_COMPANIES_TTL_S,
	)
	return values


def _read_party_companies(company, build_version, party_doctype, field, *, conn=None):
	# Both identifiers come from DocType meta. Quote them even for custom party types.
	# A missing party fails the row gate. Keep it distinct from a blank Company link.
	table = party_doctype.replace("`", "``")
	column = field.replace("`", "``")
	rows = select(
		f"""SELECT DISTINCT CASE WHEN p.name IS NULL THEN NULL ELSE COALESCE(p.`{column}`, '') END AS value
		FROM (
			SELECT DISTINCT party FROM `tab{DOCTYPE_OPEN_ITEM}` FORCE INDEX (company_build_party)
			WHERE company = %s AND build_version = %s AND party_type = %s
		) oi LEFT JOIN `tab{table}` p ON p.name = oi.party""",  # nosemgrep: frappe-sql-format-injection
		(company, build_version, party_doctype),
		conn=conn,
	)
	return frozenset(row.value for row in rows)


def _report_guard(company, build_version, candidates, *, conn=None):
	"""Withhold types if the build contains rows excluded by the current AR/AP account rules."""
	if conn is None:
		candidates = frozenset(candidates)
		memo = _report_guard_errors()
		key = (company, build_version, candidates)
		if key in memo:
			return memo[key]
		result = _guard_result(company, build_version, candidates, conn=None)
		if result[1] == _GUARD_ERROR:
			memo[key] = result
		return result
	return _guard_result(company, build_version, candidates, conn=conn)


@frappe.request_cache
def _report_guard_errors() -> dict:
	# Only denials can be reused when the build has no matching cache stamp.
	return {}


def _guard_result(company, build_version, candidates, *, conn):
	try:
		stamp = _guard_stamp(company) if conn is None else None
		if stamp is not None and stamp.build_version == build_version:
			return _cached_report_guard(company, stamp, candidates, _account_digest(company))
		withheld = _read_report_guard(company, build_version, candidates, conn=conn)
		_alert_ledger_rows(company, withheld, conn=conn)
		return withheld, _GUARD_OK
	except Exception as exc:
		if _must_propagate(exc) or isinstance(exc, TIMEOUTS):
			raise
		return _guard_error(candidates, exc)


def _guard_error(candidates, exc=None):
	if exc is not None:
		frappe.logger("payment_calendar").warning("pcal2 ledger guard failed class=%s", type(exc).__name__)
	return dict.fromkeys(candidates, _Withheld(False, False, None)), _GUARD_ERROR


@frappe.request_cache
def _guard_stamp(company):
	return index_stamp(company)


@frappe.request_cache
def _account_digest(company):
	account = frappe.qb.DocType("Account")
	query = (
		frappe.qb.from_(account)
		.select(account.name, account.account_type)
		.where((account.company == company) & account.account_type.isin(("Receivable", "Payable")))
		.orderby(account.name)
	)
	rows = select(*query.walk())
	return sha256(repr([(row.name, row.account_type) for row in rows]).encode()).hexdigest()


@frappe.request_cache
def _cached_report_guard(company, stamp, candidates, account_digest):
	digest = sha256(repr((stamp, sorted(candidates), account_digest)).encode()).hexdigest()
	key = company_key(company, "ledger-guard", digest)
	raw = frappe.cache.get(key)  # nosemgrep: frappe-cache-breaks-multitenancy -- company_key is site-prefixed
	if raw is not None:
		return _load_guard(company, key, raw, candidates)
	# One request reads a cold key. Requests that overlap it withhold the exemptions immediately.
	lease = company_key(company, "ledger-guard-read", digest)
	token = token_hex(16)
	if not redis_slots.claim(lease, token, _LEDGER_GUARD_LEASE_S):
		return _guard_error(candidates)
	try:
		raw = frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- company_key is site-prefixed
			key
		)
		if raw is not None:
			return _load_guard(company, key, raw, candidates)
		return _fill_guard(company, key, stamp, candidates)
	finally:
		redis_slots.release(lease, token)


def _load_guard(company, key, raw, candidates):
	if raw == _CACHED_GUARD_ERROR:
		return _guard_error(candidates)
	try:
		withheld = _decode_guard(raw, candidates)
	except ValueError:
		frappe.cache.delete(  # nosemgrep: frappe-cache-breaks-multitenancy -- company_key is site-prefixed
			key
		)
		raise
	_alert_ledger_rows(company, withheld, conn=None)
	return withheld, _GUARD_CACHED


def _fill_guard(company, key, stamp, candidates):
	try:
		withheld = _read_report_guard(company, stamp.build_version, candidates)
		_alert_ledger_rows(company, withheld, conn=None)
	except Exception as exc:
		if _must_propagate(exc) or isinstance(exc, TIMEOUTS):
			raise
		frappe.cache.set(  # nosemgrep: frappe-cache-breaks-multitenancy -- company_key is site-prefixed
			key, _CACHED_GUARD_ERROR, ex=_LEDGER_GUARD_ERROR_TTL_S
		)
		return _guard_error(candidates, exc)
	# A writer can publish between the stamp and the query at READ COMMITTED.
	if index_stamp(company) == stamp:
		frappe.cache.set(  # nosemgrep: frappe-cache-breaks-multitenancy -- company_key is site-prefixed
			key, json.dumps(withheld), ex=_LEDGER_GUARD_TTL_S
		)
	return withheld, _GUARD_OK


def _decode_guard(raw, candidates):
	rows = json.loads(raw)
	if not isinstance(rows, dict) or not candidates.issuperset(rows):
		raise ValueError("Ledger guard cache has an unknown shape.")
	withheld = {}
	for doctype, row in rows.items():
		if (
			not isinstance(row, list)
			or len(row) != 3
			or not all(isinstance(value, bool) for value in row[:2])
			or not any(row[:2])
			or (row[2] is not None and not isinstance(row[2], str))
		):
			raise ValueError("Ledger guard cache has an unknown shape.")
		withheld[doctype] = _Withheld(*row)
	return withheld


def _read_report_guard(company, build_version, candidates, *, conn=None):
	# Old builds can contain Receivable Employee rows. A missing account also fails the current side check.
	# This read needs SET STATEMENT for its time limit and FORCE INDEX for the voucher lookup.
	rows = select(
		f"""SET STATEMENT max_statement_time = %(seconds)s FOR
		SELECT oi.voucher_type,
			MAX(oi.side = 'Receivable' AND IFNULL(oi.party_type, 'Employee') = 'Employee') AS employee,
			MAX(IFNULL(acc.account_type, '') <> oi.side) AS side_changed,
			MIN(CASE WHEN IFNULL(acc.account_type, '') <> oi.side THEN oi.account END) AS account
		FROM `tab{DOCTYPE_OPEN_ITEM}` oi FORCE INDEX (company_build_voucher)
		LEFT JOIN `tabAccount` acc ON acc.name = oi.account
		WHERE oi.company = %(company)s AND oi.build_version = %(build)s AND oi.voucher_type IN %(candidates)s
		GROUP BY oi.voucher_type
		HAVING employee OR side_changed""",
		{
			"seconds": SYNC_STATEMENT_S if conn is None else STATEMENT_MAX_S,
			"company": company,
			"build": build_version,
			"candidates": tuple(sorted(candidates)),
		},
		conn=conn,
	)
	return {
		row.voucher_type: _Withheld(bool(row.employee), bool(row.side_changed), row.account) for row in rows
	}


def _alert_ledger_rows(company, withheld, *, conn):
	if any(row.employee for row in withheld.values()) and _current_format(company, conn=conn):
		metrics.queue_alert(
			"ledger_rule_stale_rows", company, "Receivable Employee rows in a current-format build"
		)
	changed = sorted((doctype, row.account) for doctype, row in withheld.items() if row.side_changed)
	if changed:
		doctype, account = changed[0]
		metrics.queue_alert(
			"ledger_rule_withheld",
			company,
			f"type={_alert_name(doctype, company)} account={_alert_name(account, company)} types={len(changed)}",
		)


def _current_format(company, *, conn):
	index_state = frappe.qb.DocType(DOCTYPE_STATE)
	query = frappe.qb.from_(index_state).select(index_state.index_format).where(index_state.name == company)
	rows = select(*query.walk(), conn=conn)
	return bool(rows and rows[0].index_format == INDEX_FORMAT)


def _alert_name(value, company) -> str:
	text = str(value or "")
	if not text or len(text) > 80 or not metrics._MESSAGE.fullmatch(text) or (company and company in text):
		return "unknown"
	return text


def _extra_vouchers(vouchers) -> tuple[str, ...]:
	"""The voucher doctypes `masked_fields` adds on either side: the build's, without the invoice doctypes.

	A side's own invoice doctype is already in its mask list. The other side's invoice doctype is left out: a
	hidden Sales Invoice field must not mask the Payable side (no Sales Invoice is a payable)."""
	return tuple(sorted(set(vouchers) - set(INVOICE_DOCTYPE.values())))


def _user_permission_reasons(company: str, user_permissions: Mapping) -> set[str]:
	reasons = set()
	if any(doctype != "Company" for doctype in user_permissions):
		reasons.add("user_permission")
	company_permissions = user_permissions.get("Company")
	if company_permissions:
		# A permission scoped to one doctype narrows that doctype for the company it names, not Company itself.
		if any(permission.get("applicable_for") for permission in company_permissions):
			reasons.add("scoped_company_permission")
		if company not in set(get_allowed_docs_for_doctype(company_permissions, "Company")):
			reasons.add("company_permission")
	return reasons


def _hook_reasons(indexed, user_permissions: Mapping) -> set[str]:
	"""Counted hooks of both kinds on the fixed doctypes and the build's types (design 5 condition 2)."""
	doctypes = tuple(dict.fromkeys((*_HOOK_DOCTYPES, *sorted(indexed))))
	reasons = set()
	audited_state = None
	for kind in _HOOK_KINDS:
		registered = frappe.get_hooks(kind, {})
		if not isinstance(registered, Mapping):
			reasons |= {"permission_hook", DRIFT}
			continue
		audited = eligibility.AUDITED_HOOKS.get(kind, frozenset())
		for doctype in doctypes:
			paths = _hook_paths(registered.get(doctype, []))
			if paths is None:
				reasons |= {"permission_hook", DRIFT}
			if paths and not set(paths) <= audited:
				reasons.add("permission_hook")
			if paths and set(paths) & audited:
				audited_state = (
					audited_state if audited_state is not None else _audited_reasons(user_permissions)
				)
				reasons |= audited_state
	return reasons


def _hook_paths(registered) -> list[str] | None:
	"""The paths of one hook entry; None when the shape is unknown."""
	if isinstance(registered, str):
		return [registered]
	if isinstance(registered, (list, tuple)) and all(isinstance(path, str) for path in registered):
		return list(registered)
	return None


def _audited_reasons(user_permissions: Mapping) -> set[str]:
	"""An audited Company Restriction hook is inert only while its source is the audited one (pin) and no
	Company restriction can apply to a user with a Company permission (`permission_hooks._restriction_configured`)."""
	reasons = set()
	if compatibility.reader_pin_drift(eligibility.AUDITED_SOURCE_NAMES):
		reasons |= {"permission_hook", DRIFT}
	if "Company" in user_permissions and permission_hooks._restriction_configured():
		reasons.add("permission_hook")
	return reasons


def _read_reasons(doctypes, user: str, *, need_read: bool = True) -> set[str]:
	"""Condition 3: role access, no owner limit and no reliance on shares.

	A doctype the user cannot read at role level is `unreadable`; when the user can read it only through a
	share, `shared_only` is added too. The rule is applied inline to each doctype of the test, and not only to
	the header doctypes of `eligibility` (S4)."""
	reasons = set()
	permission = "read" if need_read else "select"
	for doctype in sorted(doctypes):
		limited = (get_role_permissions(frappe.get_meta(doctype), user) or {}).get("if_owner") or {}
		if _OWNER_LIMITED & set(limited):
			reasons.add("owner_only")
		if not _role_access(doctype, need_read=need_read, user=user):
			reasons.add("unreadable")
			# the doctype is readable only through shares (`eligibility._shared_only`, for every doctype of the test)
			if frappe.has_permission(doctype, permission, user=user):
				reasons.add("shared_only")
	return reasons


def _mask_reasons(
	sides, vouchers, company, build_version, *, conn=None, ledger_types=frozenset()
) -> set[str]:
	"""Condition 4. A forbidden side never enters a figure, so its fields are not read."""
	return {
		"masked_field"
		for side in sides
		if masked_fields(side, voucher_doctypes=_extra_vouchers(vouchers), ledger_types=ledger_types)
		or indexed_master_masks(company, side, build_version, conn=conn)
	}
