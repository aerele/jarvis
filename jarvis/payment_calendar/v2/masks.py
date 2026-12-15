"""Map field masks to figure ids and apply the candidate rules of contract sections 4.2 and 4.3."""

import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from hashlib import sha256

import frappe
from redis.exceptions import RedisError

from jarvis.payment_calendar import pcal_gate
from jarvis.payment_calendar.open_index.constants import DOCTYPE_OPEN_ITEM, INVOICE_DOCTYPE
from jarvis.payment_calendar.open_index.keys import key as company_key
from jarvis.payment_calendar.v2 import constants, snapshot
from jarvis.payment_calendar.v2.errors import (
	HiddenByMask,
	SideForbidden,
	TemporarilyUnavailable,
)

FIELD_IDS = {
	"due_date": ("due_basis",),
	"invoice_portion": ("due_basis",),
	"payment_amount": ("due_basis",),
	"base_payment_amount": ("due_basis",),
	"paid_amount": ("due_basis",),
	"discounted_amount": ("due_basis",),
	"outstanding": ("due_basis",),
	"base_outstanding": ("due_basis",),
	"posting_date": ("posting_basis",),
	"base_net_total": ("net",),
	"base_total_taxes_and_charges": ("tax",),
	"base_grand_total": ("grand",),
	"base_rounded_total": ("grand",),
	"base_rounding_adjustment": ("grand",),
	"net_total": ("party_net",),
	"total_taxes_and_charges": ("party_tax",),
	"grand_total": ("party_grand",),
	"rounded_total": ("party_grand",),
	"rounding_adjustment": ("party_grand",),
	"outstanding_amount": ("outstanding",),
	"return_against": ("outstanding",),
	"is_return": ("is_return", "outstanding"),
	"currency": ("party_currency",),
	"party_account_currency": ("party_currency",),
	"customer": ("party",),
	"customer_name": ("party",),
	"supplier": ("party",),
	"supplier_name": ("party",),
	"party": ("party",),
	"party_name": ("party",),
	"party_type": ("party",),
	"on_hold": ("on_hold",),
	"is_opening": ("is_opening",),
}
MEMBERSHIP_IDS = frozenset({"due_basis", "posting_basis", "outstanding", "is_return"})
VALUE_IDS = frozenset(id_ for ids in FIELD_IDS.values() for id_ in ids) - MEMBERSHIP_IDS

_INVOICE_TYPES = frozenset(INVOICE_DOCTYPE.values())
_SOURCE_NAMES = frozenset({"posting", "due", "open", "el_placement"})
_DUE_DATE = (("due_basis", "due"), ("posting_basis", "el_placement"))
_OUTSTANDING = (("outstanding", "open"),)
_ADJUSTMENTS = (*_OUTSTANDING, ("is_return", "open"))
_SET_MASKS = {
	"posting": (("posting_basis", "posting"),),
	"due": _DUE_DATE,
	"dated_open": (*_DUE_DATE, ("due_basis", "open"), *_OUTSTANDING),
	"open": _OUTSTANDING,
	"adjustments": _ADJUSTMENTS,
	"calendar_open": _OUTSTANDING,
	"updating_count": _OUTSTANDING,
}
_SORT_ORDERS = {"outstanding": "desc", "date": "asc", "party": "asc", "voucher": "asc"}
_SORT_MASKS = {
	"outstanding": ("outstanding",),
	"date": ("due_basis", "posting_basis"),
	"party": ("party",),
	"voucher": (),
}


@dataclass(frozen=True)
class VisibleRows:
	"""The full source of a side after the restricted path applies its row gates."""

	source: str
	rows: Iterable[Mapping]


def hidden_map(gate, side, voucher_doctypes, *, indexed_masks=()) -> dict[str, list[str]]:
	"""Map figure ids to voucher doctypes of the side."""
	fields = _masked_fields(gate, side, voucher_doctypes, indexed_masks)
	hidden = defaultdict(set)
	for field in fields:
		if _is_party_master_field(field.doctype, field.fieldname):
			types = _party_voucher_types(side, voucher_doctypes)
			if field.doctype != pcal_gate.PARTY_MASTER[side]:
				# Book rows always use the side's own party type.
				types.discard(INVOICE_DOCTYPE[side])
			hidden["party"].update(types)
			continue
		ids = (
			("due_basis",)
			if field.doctype == pcal_gate.PAYMENT_SCHEDULE
			else FIELD_IDS.get(field.fieldname, ())
		)
		for figure_id in ids:
			hidden[figure_id].add(field.parent_doctype)
	return {figure_id: sorted(doctypes) for figure_id, doctypes in sorted(hidden.items())}


def masked_payload(gate, side, voucher_doctypes, *, indexed_masks=()) -> list[dict]:
	"""Keep the field's own doctype and its translated label for the mask banner."""
	return field_payload(_masked_fields(gate, side, voucher_doctypes, indexed_masks))


def field_payload(fields) -> list[dict]:
	return [
		{"doctype": field.doctype, "fieldname": field.fieldname, "label": field.label} for field in fields
	]


def row_master_masks(side, rows, known_masters) -> tuple[pcal_gate.MaskedField, ...]:
	"""Check for a foreign party master that the up-front mask list missed."""
	foreign = _foreign_party_master(side)
	if foreign in known_masters or not any(
		row["party_type"] == foreign and (row.get("party") or row.get("party_name")) for row in rows
	):
		return ()
	return pcal_gate.party_master_masks(foreign)


def masked_foreign_master(side, masked) -> str | None:
	"""Check field access even if the entry gate saw no rows for this master."""
	foreign = _foreign_party_master(side)
	masters, _ = party_field_masks(masked)
	try:
		if foreign in masters or pcal_gate.party_master_masks(foreign):
			return foreign
	except Exception as exc:
		if pcal_gate._must_propagate(exc):
			raise
		# Treat an unknown permission as a mask.
		return foreign
	return None


def party_sort_hidden(hidden, masked, foreign):
	"""Use the remaining party masks when the full list has no foreign party."""
	masters, vouchers = party_field_masks(masked)
	if foreign not in masters or masters - {foreign}:
		return hidden
	return {**hidden, "party": vouchers}


def party_field_masks(masked) -> tuple[set[str], set[str]]:
	"""Separate party master name masks from the voucher's own party field masks."""
	masters = set()
	vouchers = set()
	for field in masked:
		doctype, name = field["doctype"], field["fieldname"]
		if _is_party_master_field(doctype, name):
			masters.add(doctype)
		elif "party" in FIELD_IDS.get(name, ()):
			vouchers.add(doctype)
	return masters, vouchers


def _foreign_party_master(side):
	return pcal_gate.PARTY_MASTER["Payable" if side == "Receivable" else "Receivable"]


def _is_party_master_field(doctype, name):
	return name in pcal_gate._PARTY_DOCTYPE_FIELDS.get(doctype, ())


def candidates(company, side, source, build, gate) -> frozenset[str]:
	"""Return distinct voucher types of a whole source.

	Use a source name on the unrestricted path. The restricted path supplies VisibleRows
	for the source of the same name. The E-l source also accepts the gated open rows.
	"""
	if gate.company != company or gate.actor != frappe.session.user or side not in gate.allowed_sides:
		raise SideForbidden
	name = source.source if isinstance(source, VisibleRows) else source
	if name not in _SOURCE_NAMES:
		raise ValueError("Unknown candidate source.")
	if isinstance(source, VisibleRows):
		return _visible_types(source)
	allowed, _ = pcal_gate.unrestricted(company, build)
	if not allowed:
		raise TemporarilyUnavailable
	return _read_candidates(company, side, name, build)


def set_is_null(hidden, set_name, candidates) -> bool:
	"""Test a membership set against its whole sources, or a value id against the rows it sums."""
	if set_name in VALUE_IDS:
		return _matches(hidden, set_name, candidates)
	return any(
		_matches(hidden, figure_id, candidates.get(source, ())) for figure_id, source in _SET_MASKS[set_name]
	)


def refuse(kind, view, side, hidden, candidates):
	"""Apply contract section 4.3 to the requested side. Pass None for a forbidden side."""
	if side not in INVOICE_DOCTYPE or hidden is None:
		raise SideForbidden
	if kind in ("day", "month"):
		set_name = view
	else:
		set_name = {
			"overdue_and_today": "dated_open",
			"open_bucket": "dated_open",
			"adjustments": "adjustments",
		}[kind]
	if set_is_null(hidden, set_name, candidates):
		raise HiddenByMask


def effective_sort(sort, order, hidden, list_doctypes, open_state, allowed_sorts) -> tuple[str, str]:
	"""Return the requested safe sort, or the first available fallback and its default order.

	Callers can omit date masks unrelated to the list's date field. For a due date taken
	from a masked posting date, keep posting_basis as a date mask.
	"""
	available = set(allowed_sorts) & _SORT_ORDERS.keys()
	if open_state == "preparing":
		available.discard("outstanding")
	available = {
		key for key in available if not any(_matches(hidden, id_, list_doctypes) for id_ in _SORT_MASKS[key])
	}
	if sort in available:
		return sort, order or _SORT_ORDERS[sort]
	for key, default in _SORT_ORDERS.items():
		if key in available:
			return key, default
	raise TemporarilyUnavailable


def _masked_fields(gate, side, voucher_doctypes, indexed_masks):
	if side not in gate.allowed_sides:
		return ()
	other_invoice_types = _INVOICE_TYPES - {INVOICE_DOCTYPE[side]}
	# Preserve the existing mask-call signature when there is no ledger exemption.
	ledger_options = {"ledger_types": gate.ledger_types} if gate.ledger_types else {}
	return tuple(
		field
		for field in pcal_gate.masked_fields(
			side, voucher_doctypes=voucher_doctypes, indexed_masks=indexed_masks, **ledger_options
		)
		if field.parent_doctype not in other_invoice_types
	)


def _party_voucher_types(side, voucher_doctypes):
	return {INVOICE_DOCTYPE[side], "Payment Entry", "Journal Entry"} | (
		set(voucher_doctypes) - _INVOICE_TYPES
	)


def _matches(hidden, figure_id, doctypes):
	return not set(hidden.get(figure_id, ())).isdisjoint(doctypes)


def _visible_types(source):
	rows = source.rows
	if source.source == "el_placement":
		rows = (
			row
			for row in rows
			if row["kind"] == "due" and row["due_date"] and row["due_date"] == row["posting_date"]
		)
	return frozenset(row["voucher_type"] for row in rows if row["voucher_type"])


def _read_candidates(company, side, source, build):
	doctypes = frozenset()
	if source in ("posting", "due") and _has_book_invoice(company, side, source):
		doctypes = frozenset({INVOICE_DOCTYPE[side]})
	if source != "posting" and build:
		doctypes |= _index_types(company, side, source, build)
	return doctypes


def _has_book_invoice(company, side, source):
	from jarvis.payment_calendar.v2.month_book import ledger_writing_sql

	doctype = INVOICE_DOCTYPE[side]
	opening = "AND invoice.is_opening != 'Yes' " if source == "posting" else ""
	ledger_writing = ledger_writing_sql("invoice", side)
	return bool(
		frappe.db.sql(
			f"SELECT 1 FROM `tab{doctype}` invoice "  # nosemgrep: frappe-sql-format-injection -- doctype is allowlisted
			"WHERE invoice.company = %s AND invoice.docstatus = 1 "
			f"{opening}AND {ledger_writing} LIMIT 1",
			(company,),
		)
	)


def _index_types(company, side, source, build):
	stamp = snapshot.stamp(company)
	if stamp is None or snapshot.build_version(stamp) != build:
		return _read_index_types(company, side, source, build)
	generation = sha256(repr(stamp).encode()).hexdigest()
	key = company_key(company, "candidate-types", side, source, build, generation)
	try:
		cached = frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- company_key adds the site prefix
			key,
		)
	except RedisError:
		cached = None
	if cached is not None:
		return frozenset(json.loads(cached))

	doctypes = _read_index_types(company, side, source, build)
	if snapshot.stamp(company) == stamp:
		try:
			frappe.cache.set(  # nosemgrep: frappe-cache-breaks-multitenancy -- company_key adds the site prefix, store raw JSON with a TTL
				key,
				json.dumps(sorted(doctypes)),
				ex=constants.CANDIDATE_TYPES_TTL_S,
			)
		except RedisError:
			pass
	return doctypes


def _read_index_types(company, side, source, build):
	clause = {
		"open": "",
		"due": "AND kind = 'due'",
		"el_placement": "AND kind = 'due' AND due_date = posting_date",
	}[source]
	hint = "FORCE INDEX (company_build_voucher)" if source == "open" else ""
	doctypes = frappe.db.sql_list(
		f"SELECT DISTINCT voucher_type FROM `tab{DOCTYPE_OPEN_ITEM}` {hint} "
		"WHERE company = %s AND build_version = %s AND side = %s "
		f"{clause}",  # nosemgrep: frappe-sql-format-injection -- SQL fragments are fixed
		(company, build, side),
	)
	return frozenset(doctypes) - {None, ""}
