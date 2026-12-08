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

from collections.abc import Mapping
from dataclasses import dataclass
from typing import NamedTuple

import frappe
from frappe import _
from frappe.core.doctype.server_script.server_script_utils import get_server_script_map
from frappe.core.doctype.user_permission.user_permission import get_user_permissions
from frappe.permissions import get_allowed_docs_for_doctype, get_role_permissions
from rq.timeouts import JobTimeoutException

from jarvis import permission_hooks
from jarvis.payment_calendar import access, batch_permission, compatibility, eligibility, permissions, routing
from jarvis.payment_calendar.errors import CalendarSourceUnavailable
from jarvis.payment_calendar.open_index import metrics, state
from jarvis.payment_calendar.open_index.constants import DOCTYPE_OPEN_ITEM, INVOICE_DOCTYPE, SIDES

PAYMENT_SCHEDULE = "Payment Schedule"
OPEN = "ok"
FORBIDDEN = "forbidden"
DRIFT = "drift"
EVALUATOR_ERROR = "evaluator_error"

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
# Condition (3): the voucher and party doctypes that are always read. The build's types are added.
_READ_DOCTYPES = (
	"Sales Invoice",
	"Purchase Invoice",
	"Journal Entry",
	"Payment Entry",
	"Customer",
	"Supplier",
)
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
_VOUCHER_DOCTYPES = ("Payment Entry", "Journal Entry")
_PARTY_DOCTYPE_FIELDS = {
	"Receivable": ("Customer", ("customer_name",)),
	"Payable": ("Supplier", ("supplier_name",)),
}


class MaskedField(NamedTuple):
	doctype: str  # the field's own doctype
	fieldname: str
	parent_doctype: str  # the voucher doctype whose rows it hides: the invoice for a Payment Schedule field
	label: str  # the translated field label


@dataclass(frozen=True)
class Gate:
	company: str
	actor: str
	status: dict  # side -> "ok" | "forbidden"
	masked: dict  # side -> tuple[MaskedField, ...]; empty for a forbidden side
	sales_person_rowgate: bool  # a Sales Person User Permission narrows the Receivable rows (B2)
	voucher_doctypes: tuple = ()  # the E-l voucher doctypes of the current build that `masked` was read for

	@property
	def allowed_sides(self) -> tuple:
		return tuple(side for side in SIDES if self.status[side] == OPEN)


def entry(company: str) -> Gate:
	"""The §5 entry gate. Raises `frappe.PermissionError` for a user who may not use the calendar or the
	company, and when no side is open (contract `get_context` -> `forbidden`)."""
	actor = access.refresh_actor_access()
	permissions.require_company(company)
	status = {side: _side_status(company, side) for side in SIDES}
	if OPEN not in status.values():
		raise frappe.PermissionError("No Payment Calendar report is available to you.")
	vouchers = _current_voucher_types(company)
	return Gate(
		company=company,
		actor=actor,
		status=status,
		masked={
			side: tuple(masked_fields(side, voucher_doctypes=_extra_vouchers(vouchers)))
			if status[side] == OPEN
			else ()
			for side in SIDES
		},
		sales_person_rowgate=status["Receivable"] == OPEN and _has_sales_person_permission(),
		voucher_doctypes=tuple(sorted(vouchers)),
	)


def masked_fields(side: str, *, voucher_doctypes=()) -> list[MaskedField]:
	"""The mask-list fields of `side` that the session user cannot see, each under its own doctype: every field of
	a voucher doctype the user cannot `read` (a user with `select` only gets the parent's search fields and has the
	child-table fields dropped by Frappe, so they count as hidden), a native mask at a permlevel the user lacks,
	or a permlevel above 0 without read.

	`voucher_doctypes` adds the E-l doctypes of the company's index to the fixed Payment Entry / Journal Entry."""
	readable: dict[str, bool] = {}
	return [
		field for field in mask_list(side, voucher_doctypes=voucher_doctypes) if _is_hidden(field, readable)
	]


def mask_list(side: str, *, voucher_doctypes=()) -> list[MaskedField]:
	"""Every mask-list field of `side`, visible or not."""
	invoice = _invoice_doctype(side)
	party_doctype, party_doctype_fields = _PARTY_DOCTYPE_FIELDS[side]
	vouchers = dict.fromkeys((*_VOUCHER_DOCTYPES, *voucher_doctypes))
	fields = [
		(invoice, invoice, _INVOICE_FIELDS + _PARTY_FIELDS[side]),
		(PAYMENT_SCHEDULE, invoice, _SCHEDULE_FIELDS),
		*((doctype, doctype, _VOUCHER_FIELDS) for doctype in vouchers),
		(party_doctype, party_doctype, party_doctype_fields),
	]
	return [
		MaskedField(doctype, df.fieldname, parent, _(df.label or df.fieldname))
		for doctype, parent, names in fields
		if frappe.db.exists("DocType", doctype)
		for df in _fields_of(doctype, names)
	]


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


def _is_hidden(field: MaskedField, readable: dict[str, bool]) -> bool:
	# Frappe drops what a `select`-only user may not read (v16 `query.py` skips child fields and child queries,
	# v15 `db_query.apply_fieldlevel_read_permissions` removes them): the figure must see "hidden", never zero.
	root = field.parent_doctype
	if root not in readable:
		readable[root] = _role_read(root)
	if not readable[root]:
		return True
	meta = frappe.get_meta(field.doctype)
	if meta.istable and _table_unreadable(root, meta):
		return True
	df = meta.get_field(field.fieldname)
	parenttype = field.parent_doctype if meta.istable else None
	permlevel = df.permlevel or 0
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
	return bool(frappe.has_permission(doctype, "read", user=user, ignore_share_permissions=True))


def _side_status(company: str, side: str) -> str:
	"""`ok` when the user has the side's report and may `read` its voucher doctypes: the invoice, Payment Entry and
	Journal Entry. `select` is not enough (a `select`-only user sees no amount fields): that side is forbidden."""
	try:
		permissions.require_company(company)
		available = permissions.can_run_standard_report(permissions.REPORTS[side])
	except frappe.PermissionError:
		return FORBIDDEN
	if not available:
		return FORBIDDEN
	if not all(_role_read(doctype) for doctype in (INVOICE_DOCTYPE[side], *_VOUCHER_DOCTYPES)):
		return FORBIDDEN
	return OPEN


def _has_sales_person_permission() -> bool:
	"""v16 Accounts Receivable filters by a Sales Person User Permission, v15 does not: both get a row gate."""
	return bool(get_user_permissions().get("Sales Person"))


def unrestricted(company: str, build_version: int) -> tuple[bool, list[str]]:
	"""(True, []) when the session user may take the index-aggregate path, else (False, sorted reasons).

	All five conditions of design 5 must hold (K-31, B1): (1) no User Permission on a doctype other than Company,
	and the company is one the user's Company permissions allow, unscoped; (2) no counted permission hook and no
	Permission Query Server Script on the fixed doctypes and every voucher and party type of `build_version`;
	(3) role-level read on every voucher and party doctype: not owner-only, not shared-only; (4) no hidden mask-list
	field on an open side; (5) no Sales Person row gate. A hook counts unless it is audited, the audited sources
	have not drifted, and the user has no Company permission under a configured Company Restriction.

	Any error, and any permission source it cannot classify, restricts and adds `drift` to the reasons and one
	`permission_drift` alert to the run's queue (the caller flushes it). A job deadline and an error that may have
	rolled the transaction back are not swallowed.
	"""
	try:
		reasons = _restriction_reasons(company, build_version)
		failed = False
	except Exception as exc:
		if _must_propagate(exc):
			raise
		reasons, failed = {EVALUATOR_ERROR, DRIFT}, True
		message = f"unrestricted test failed class={type(exc).__name__}"
	if DRIFT in reasons:
		if not failed:
			message = "permission source changed or unknown"
		metrics.queue_alert("permission_drift", company, message)
	return not reasons, sorted(reasons)


def visible(doctype: str, names) -> tuple[set, bool]:
	"""(names the session user may read, partial). The row gate of the restricted path: `permissions.visible_names`.

	A refused batch gate (`CalendarSourceUnavailable`) is never a refusal: the query gate and the per-document
	check run instead, and one site-wide `permission_drift` alert is queued. Any other error removes the rows
	and sets `partial` (design 5, "Fail closed"). A user without `read` on the doctype (`select` only included:
	Frappe's query gate lets a `select`-only user's names through) gets no rows and `partial`.
	"""
	names = {name for name in names if name}
	if not names:
		return set(), False
	try:
		if not _role_read(doctype):
			# `select` only, or nothing: Frappe's row gate would pass the names, but the user may not read their
			# fields. The rows are removed and the side is partial.
			return set(), True
		return permissions.visible_names(doctype, names), False
	except CalendarSourceUnavailable:
		return _visible_per_document(doctype, names)
	except Exception as exc:
		return _gate_failed(exc)


def _visible_per_document(doctype: str, names: set) -> tuple[set, bool]:
	# No company here: the empty name is the site-wide alert bucket, as the batch gate counts its events.
	metrics.queue_alert("permission_drift", "", "row gate batch refused, per document check used")
	try:
		allowed = _query_allowed(doctype, names)
		ptype = "select" if frappe.only_has_select_perm(doctype) else "read"
		return permissions._visible_names_per_doc(doctype, allowed, ptype), False
	except (frappe.PermissionError, frappe.DoesNotExistError):
		return set(), False
	except Exception as exc:
		return _gate_failed(exc)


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


def _gate_failed(exc: Exception) -> tuple[set, bool]:
	if _must_propagate(exc):
		raise exc
	frappe.logger("payment_calendar").warning("pcal2 row gate failed class=%s", type(exc).__name__)
	return set(), True


def _must_propagate(exc: BaseException) -> bool:
	"""A job deadline, or a database error that may have rolled the transaction back, is not a gate result."""
	return isinstance(exc, JobTimeoutException) or routing.may_have_rolled_back(exc)


def _restriction_reasons(company: str, build_version: int) -> set[str]:
	user = frappe.session.user
	user_permissions = get_user_permissions(user)
	if not isinstance(user_permissions, Mapping):
		raise TypeError("User Permissions of an unknown shape")
	vouchers, parties = _index_doctypes(company, build_version)
	indexed = vouchers | parties
	sides = [side for side in SIDES if _side_status(company, side) == OPEN]
	reasons = _user_permission_reasons(company, user_permissions)
	reasons |= _hook_reasons(indexed, user_permissions)
	if set(get_server_script_map()["permission_query"]) & ({*_HOOK_DOCTYPES, *indexed} - {"*"}):
		reasons.add("server_script_query")
	reasons |= _read_reasons({*_READ_DOCTYPES, *indexed}, user)
	reasons |= _mask_reasons(sides, vouchers)
	if not sides:
		reasons.add("no_open_side")
	if "Receivable" in sides and _has_sales_person_permission():
		reasons.add("sales_person_rowgate")
	return reasons


def _index_doctypes(company: str, build_version: int) -> tuple[frozenset, frozenset]:
	"""The DISTINCT voucher types and party types of one build (indexes `company_build_voucher` / `_party`)."""
	if not build_version:
		return frozenset(), frozenset()
	return (
		_distinct_types("voucher_type", company, build_version),
		_distinct_types("party_type", company, build_version),
	)


_DISTINCT_COLUMNS = frozenset({"voucher_type", "party_type"})


def _distinct_types(column: str, company: str, build_version: int) -> frozenset:
	if column not in _DISTINCT_COLUMNS:
		raise ValueError("Unknown open item column.")
	values = frappe.db.sql_list(
		f"SELECT DISTINCT {column} FROM `tab{DOCTYPE_OPEN_ITEM}` "  # nosemgrep: frappe-sql-format-injection -- column is allowlisted, table is a constant; values are bound
		"WHERE company = %s AND build_version = %s",
		(company, build_version),
	)
	return frozenset(values) - {None, ""}


def _current_voucher_types(company: str) -> frozenset:
	"""The voucher types (E-l and custom ones included) of the company's current build; none without a build.

	Both sides use the same set: the voucher index has no side, and a distinct read by side would scan the rows."""
	current = state.get(company)
	build_version = current.build_version if current else 0
	return _distinct_types("voucher_type", company, build_version) if build_version else frozenset()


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


def _read_reasons(doctypes, user: str) -> set[str]:
	"""Condition 3: role-level read, no owner limit, shares not needed, on every voucher and party doctype.

	A doctype the user cannot read at role level is `unreadable`; when the user can read it only through a
	share, `shared_only` is added too. The rule is applied inline to each doctype of the test, and not only to
	the header doctypes of `eligibility` (S4)."""
	reasons = set()
	for doctype in sorted(doctypes):
		limited = (get_role_permissions(frappe.get_meta(doctype), user) or {}).get("if_owner") or {}
		if _OWNER_LIMITED & set(limited):
			reasons.add("owner_only")
		if not _role_read(doctype, user):
			reasons.add("unreadable")
			# the doctype is readable only through shares (`eligibility._shared_only`, for every doctype of the test)
			if frappe.has_permission(doctype, "read", user=user):
				reasons.add("shared_only")
	return reasons


def _mask_reasons(sides, vouchers) -> set[str]:
	"""Condition 4. A forbidden side never enters a figure, so its fields are not read."""
	return {
		"masked_field" for side in sides if masked_fields(side, voucher_doctypes=_extra_vouchers(vouchers))
	}
