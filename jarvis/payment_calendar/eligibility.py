"""Who may use the built-in reader (OC2): only users for whom ERPNext's report narrows nothing.

The reader reads the ledger without the report's per-user narrowing (match conditions, permission
aware invoice details, Sales Person scope). It is correct only when that narrowing removes nothing
for the user, so every rule here fails closed: any doubt, error or unknown input is ineligible.

Invariant I1: `has_permission` hooks are NOT an eligibility rule. The reader's rows reach a user only
through `sources._assemble` -> `visible_names`, which runs every `has_permission` hook per voucher and party
in that user's own session (the snapshot job runs as the actor). Any path that skips that step (cache
rows, shared generations, a stored snapshot served to other users) must bring the `has_permission` rule back.
Query hooks, Server Script queries, User Permissions and the other rules stay: nothing after the reader
re-applies them.
"""

import frappe
from frappe.core.doctype.server_script.server_script_utils import get_server_script_map
from frappe.core.doctype.user_permission.user_permission import get_user_permissions
from frappe.model import get_permitted_fields
from frappe.permissions import get_allowed_docs_for_doctype, get_role_permissions

from jarvis import permission_hooks
from jarvis.payment_calendar import compatibility, permissions
from jarvis.payment_calendar.errors import TIMEOUTS, ReaderFallback
from jarvis.tools._ledger_access import gl_dimension_doctypes

GUARDED_DOCTYPES = (
	"Sales Invoice",
	"Purchase Invoice",
	"Payment Entry",
	"Journal Entry",
	"Payment Ledger Entry",
	"GL Entry",
	"Account",
	"Customer",
	"Supplier",
	"Employee",
	"*",
)

_COMPANY_RESTRICTION = "erpnext.stock.doctype.company_restriction.company_restriction."

# The same ERPNext functions as permission_hooks.AUDITED_WILDCARD_HOOKS, plus the doctype-specific pair.
# Both kinds are pinned against drift; only the query kind makes a user ineligible (I1, see above).
AUDITED_HOOKS = {
	"permission_query_conditions": frozenset(
		{
			_COMPANY_RESTRICTION + "get_permission_query_conditions",
			_COMPANY_RESTRICTION + "get_inherited_permission_query_conditions",
		}
	),
	"has_permission": frozenset(
		{
			_COMPANY_RESTRICTION + "has_permission",
			_COMPANY_RESTRICTION + "has_inherited_permission",
		}
	),
}

COUNTED_HOOK_KINDS = ("permission_query_conditions",)

AUDITED_SOURCE_NAMES = tuple(sorted(path for paths in AUDITED_HOOKS.values() for path in paths))

_HEADER_DOCTYPES = ("Sales Invoice", "Purchase Invoice", "Journal Entry", "Payment Entry")
LEDGER_DOCTYPE = "Payment Ledger Entry"

# Every field the reader reads on the four voucher doctypes: discovery, invoice details, the
# reconciler's header read and future payments (accounts_receivable.py:472-533, :691-765).
_PARTY_INVOICE_FIELDS = {
	"name",
	"docstatus",
	"company",
	"posting_date",
	"due_date",
	"is_return",
	"return_against",
	"update_outstanding_for_self",
	"outstanding_amount",
	"currency",
	"party_account_currency",
	"conversion_rate",
	"grand_total",
	"rounded_total",
	"base_grand_total",
	"base_rounded_total",
	"total_advance",
	"write_off_amount",
}
READER_FIELDS = {
	"Sales Invoice": _PARTY_INVOICE_FIELDS | {"customer", "debit_to", "po_no", "sales_partner"},
	"Purchase Invoice": _PARTY_INVOICE_FIELDS | {"supplier", "credit_to", "bill_no", "bill_date"},
	"Journal Entry": {
		"name",
		"docstatus",
		"company",
		"posting_date",
		"voucher_type",
		"due_date",
		"bill_no",
		"bill_date",
		"cheque_no",
	},
	"Payment Entry": {
		"name",
		"docstatus",
		"posting_date",
		"party",
		"party_type",
		"payment_type",
		"reference_no",
		"source_exchange_rate",
		"target_exchange_rate",
	},
}


def ineligibility_reasons(
	*,
	company: str,
	scope_reasons: list[str],
	user_permissions: dict[str, list],
	allowed_companies: set[str] | None,
	restriction_configured: bool,
	hooks: dict[str, dict[str, list[str]]],
	server_script_queries: frozenset[str],
	audited_sources_ok: bool,
	linked_doctypes: frozenset[str],
	column_match_filters: dict,
	masked_report_fields: bool,
	shared_only: bool,
	ledger_unreadable: bool,
) -> list[str]:
	"""Sorted reasons the reader must not serve this user; an empty list means eligible.

	Pure: no frappe calls. A `has_permission` hook in `hooks` is ignored (invariant I1, module docstring).
	`masked_report_fields` is True when any field the reader reads on the
	four voucher doctypes is masked or permlevel-restricted for the user. `server_script_queries` is the
	set of doctypes that have an enabled Server Script permission query: one on a guarded doctype
	narrows what the report reads, and nothing audits its code. `shared_only` is True when the user reads a
	voucher doctype only through documents shared with them (`_shared_only`). `ledger_unreadable` is True when
	today's read would refuse the user, or narrow their ledger lines by ownership, because their roles give
	no unrestricted read on the Payment Ledger Entry (`_ledger_unreadable`). Both are required inputs: a
	caller that forgets one must fail, not be eligible.
	"""
	reasons = set()
	if scope_reasons:
		reasons.add("incomplete_scope")
	# A User Permission on a doctype nothing links to narrows nothing; Company is judged below.
	if any(doctype != "Company" and doctype in linked_doctypes for doctype in user_permissions):
		reasons.add("user_permission")
	# Scoped Company permissions can narrow today's reads differently from the reader's reads.
	if any(permission.get("applicable_for") for permission in user_permissions.get("Company", [])):
		reasons.add("scoped_company_permission")
	if allowed_companies is not None:
		if company not in allowed_companies:
			reasons.add("company_permission")
		# A Company permission that allows this company narrows nothing, unless a restriction applies.
		if restriction_configured:
			reasons.add("company_restriction")
	if _has_unaudited_hook(hooks) or (not audited_sources_ok and _has_audited_hook(hooks)):
		reasons.add("permission_hook")
	if server_script_queries & set(GUARDED_DOCTYPES):
		reasons.add("permission_hook")
	if column_match_filters or masked_report_fields:
		reasons.add("column_filter")
	if shared_only:
		reasons.add("shared_only")
	if ledger_unreadable:
		reasons.add("ledger_unreadable")
	return sorted(reasons)


def _registered(hooks: dict, kind: str, doctype: str) -> list[str] | None:
	"""Hook paths for one kind and doctype; None when the shape is unknown."""
	by_doctype = hooks.get(kind, {})
	if not isinstance(by_doctype, dict):
		return None
	paths = by_doctype.get(doctype, [])
	if isinstance(paths, str):
		return [paths]
	if isinstance(paths, (list, tuple)) and all(isinstance(path, str) for path in paths):
		return list(paths)
	return None


def _hook_paths(hooks):
	"""Every registered path on a guarded doctype as (kind, path); a bad shape yields (kind, None)."""
	if not isinstance(hooks, dict):
		yield "unknown", None
		return
	for kind in COUNTED_HOOK_KINDS:
		for doctype in GUARDED_DOCTYPES:
			paths = _registered(hooks, kind, doctype)
			if paths is None:
				yield kind, None
				continue
			for path in paths:
				yield kind, path


def _has_unaudited_hook(hooks) -> bool:
	return any(path is None or path not in AUDITED_HOOKS.get(kind, ()) for kind, path in _hook_paths(hooks))


def _has_audited_hook(hooks) -> bool:
	return any(path is not None and path in AUDITED_HOOKS.get(kind, ()) for kind, path in _hook_paths(hooks))


def linked_doctypes(columns: list[dict], party_types: list[str]) -> frozenset[str]:
	"""Doctypes whose User Permissions can narrow what the reader reads.

	Link targets of the report columns, of the Payment Ledger Entry fields and of the header
	fields of the four voucher doctypes (Warehouse is linked from Sales Invoice), the party
	types, the voucher doctypes themselves (a Dynamic Link target), Payment Ledger Entry itself
	(build_qb_match_conditions narrows by a User Permission on a ledger entry name), Sales Person
	(the report's Sales Person scope) and the GL dimensions.
	"""
	linked = {
		column["options"] for column in permissions.report_filter_columns(columns) if _is_link_column(column)
	}
	for doctype in ("Payment Ledger Entry", *_HEADER_DOCTYPES):
		linked.update(df.options for df in frappe.get_meta(doctype).get_link_fields() if df.options)
	linked.update(party_types)
	linked.update(_HEADER_DOCTYPES)
	linked.update(("Payment Ledger Entry", "Sales Person"))
	linked.update(gl_dimension_doctypes())
	return frozenset(linked)


def _is_link_column(column) -> bool:
	return column.get("fieldtype") == "Link" and isinstance(column.get("options"), str)


def reader_fields_restricted() -> bool:
	"""True when any field the reader reads is masked or permlevel-restricted for the session user.

	Frappe filters these for the session user in query.py:1448 (permlevel) and db_query.py:250
	(mask), and Meta.get_masked_fields() has no user argument, so this checks the session user
	only. The reader serves the requesting user, who is the session user.
	"""
	# Frappe 15 has no field masks: nothing to ask there. The permlevel check below applies on both majors.
	masks = compatibility.has_native_field_masks()
	for doctype, fields in READER_FIELDS.items():
		if masks:
			masked = {df.fieldname for df in frappe.get_meta(doctype).get_masked_fields()}
			if masked & fields:
				return True
		if not fields <= set(get_permitted_fields(doctype, permission_type="read")):
			return True
	return False


def _shared_only() -> bool:
	"""True when a voucher doctype is readable only through shares: the doctype-level read check passes with
	shares counted and fails without them.

	The reader and the report run per-document checks the shares can satisfy for one document and not for
	another, so a user in this state is not served (reason `shared_only`); today's read serves them.
	"""
	return any(
		frappe.has_permission(doctype, "read")
		and not frappe.has_permission(doctype, "read", ignore_share_permissions=True)
		for doctype in _HEADER_DOCTYPES
	)


def _ledger_unreadable() -> bool:
	"""Frappe 15 only: True when the user's roles do not give an unrestricted read on the Payment Ledger Entry.

	Today's v15 read runs `build_qb_match_conditions("Payment Ledger Entry")`, and Frappe 15's
	`DatabaseQuery.build_match_conditions` raises "No permission to read" for a user with neither `read` nor
	`select` on it (no user permission on a linked doctype, no share), and narrows the lines to the user's own
	for an owner-only role. The reader reads the ledger by plain queries and never asks, so it must not serve
	such a user. Frappe 16 does not raise there, so nothing changes on 16. Conservative: any role gap counts.
	"""
	if frappe.__version__.split(".")[0] != "15":
		return False
	role_permissions = get_role_permissions(frappe.get_meta(LEDGER_DOCTYPE), frappe.session.user)
	if not (role_permissions.get("read") or role_permissions.get("select")):
		return True
	return bool({"read", "select"}.intersection(role_permissions.get("if_owner", {})))


def reader_ineligibility(
	company: str, account_type: str, columns: list[dict], *, audited_sources_ok: bool | None = None
) -> list[str]:
	"""Live inputs for `ineligibility_reasons`; any error makes the user ineligible (fail closed).

	`audited_sources_ok` is True when the caller has already proved that the four audited hook sources are
	pinned on this major and unchanged (`compatibility.reader_pins_cover` after `require_supported_source`);
	None checks the four here, so a major without those pins (Frappe 15) gets False.

	An error is `ReaderFallback("eligibility_unknown")` with the error as `__cause__`, so the class of the
	failure stays recoverable. A job deadline is not an eligibility failure and passes through untouched.
	"""
	try:
		user = frappe.session.user
		user_permissions = get_user_permissions(user)
		company_permissions = user_permissions.get("Company")
		allowed = (
			set(get_allowed_docs_for_doctype(company_permissions, "Company")) if company_permissions else None
		)
		party_types = frappe.get_all("Party Type", filters={"account_type": account_type}, pluck="name")
		link_doctypes = sorted(
			{c["options"] for c in permissions.report_filter_columns(columns) if _is_link_column(c)}
		)
		return ineligibility_reasons(
			company=company,
			scope_reasons=permissions.incomplete_scope_reasons(),
			user_permissions=user_permissions,
			allowed_companies=allowed,
			restriction_configured=permission_hooks._restriction_configured(),
			hooks={kind: frappe.get_hooks(kind, {}) for kind in COUNTED_HOOK_KINDS},
			server_script_queries=frozenset(get_server_script_map()["permission_query"]),
			audited_sources_ok=(
				compatibility.reader_pin_drift(AUDITED_SOURCE_NAMES) == []
				if audited_sources_ok is None
				else audited_sources_ok
			),
			linked_doctypes=linked_doctypes(columns, party_types),
			column_match_filters=_column_match_filters(link_doctypes, user),
			masked_report_fields=reader_fields_restricted(),
			shared_only=_shared_only(),
			ledger_unreadable=_ledger_unreadable(),
		)
	except TIMEOUTS:
		raise
	except Exception as exc:
		raise ReaderFallback("eligibility_unknown") from exc


def _column_match_filters(doctypes: list[str], user: str) -> dict:
	"""The user's match filters of the report's column doctypes (`get_user_match_filters`).

	Frappe 15 raises `PermissionError` for a doctype the user cannot read (no role, no user permission, no
	share), where Frappe 16 does not. Today's read asks only for the columns that hold a value
	(`get_linked_doctypes` drops empty ones), so a user without read on, say, Supplier Group is served today
	while that column is empty. The doctype is therefore skipped here, on Frappe 15 only: it has no filter to
	apply. A column that does hold a value raises in `sources._visible_rows`, which the reader runs on the same
	rows as today's read, so the user is refused exactly as today: the router takes the `PermissionError` as a
	refusal of this user alone (`routing._run_reader`), with no memo, so every other user is still served.
	"""
	from frappe.desk.query_report import get_user_match_filters

	if frappe.__version__.split(".")[0] != "15":
		return get_user_match_filters(doctypes, user)
	filters = {}
	for doctype in doctypes:
		try:
			filters.update(get_user_match_filters([doctype], user))
		except frappe.PermissionError:
			continue
	return filters
