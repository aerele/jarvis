"""Behavioural Learning fills for a document being drafted in Jarvis chat.

Behavioural Learning keeps finding patterns exactly as before (nightly, over the
past 12-24 months, with each detector's own gates). This module USES those
findings at the moment of work: given a draft (doctype + field values, item rows
included) and the user drafting it, ``compute_fills`` returns the values the
findings give for its fields.

A fill targets a header field (``payment_terms_template``) or a field of an item
row (``items.0.warehouse``: table, row index, field). Each fill is either:
  * ``auto``: filled straight into the draft, marked "Used on N of the last M"; or
  * ``suggest``: offered, never filled on its own (price list, tax template,
	update stock, UOM, billing rate: a wrong value changes the amount or stock).

Rules:
  * ERP wins for party defaults: no fill when the Customer / Supplier (or its
	group) already has that default, since ERP fills it itself. Company-wide
	findings are only made when the habit differs from the configured default,
	so they fill.
  * The user must be able to read the party the finding names and to create the
	document. "Save as default" is offered only when the user can write the
	master record.
  * Only live findings: Proposed / Approved / Active, plus party findings an
	admin merely acknowledged (stored as Rejected with ``ACK_NOTE``). Not
	really-rejected, stale, snoozed or superseded rows, not rows an admin turned
	off (``autofill_off``), not while the finding's value is the one users kept
	changing (``autofill_forgotten_value``), and not when the nightly scan saw
	recent behaviour move away from it (``evidence.recency``).
  * A more specific finding beats a less specific one for the same field (a
	customer's finding beats its group's). When the more specific one is off,
	forgotten or out of date, the less specific one does not fill in for it.
  * A value already in the draft:
	  - equal to the finding's: ``matched``, shown and tracked like a fill;
	  - different, and the user's own chat messages name it, or the ERP mapped it
		from a source document: it stays, nothing is said;
	  - different, and copied from the past record the agent read
		(``copy_source``): the finding's value replaces it in the spec's own mode
		(``auto`` fills, ``suggest`` offers), carrying ``copied_from``; a due date
		someone chose keeps it only offered;
	  - different otherwise: the finding's value is only offered (``suggest``),
		since someone may have chosen the draft's value.
	A replacing fill carries ``replaces`` (the value it replaces).

No admin approval is needed: the person drafting sees the marked value and
confirms or changes it. ``compute_fills`` never raises: it logs and returns [].
"""

from __future__ import annotations

import contextlib
import json
import re

import frappe
from frappe import _
from frappe.query_builder.functions import Count, IfNull

from jarvis.learning.copy_source import CopySource

JLP = "Jarvis Learned Pattern"
ACK_NOTE = "Acknowledged - insight only"  # jarvis.chat.learned_api.ACK_NOTE
LIVE_STATUSES = ("Proposed", "Approved", "Active")
STRONG_BANDS = ("High",)

# The party of each party document: (party doctype, draft field holding it).
PARTY = {
	"Sales Invoice": ("Customer", "customer"),
	"Sales Order": ("Customer", "customer"),
	"Delivery Note": ("Customer", "customer"),
	"Quotation": ("Customer", "party_name"),
	"Purchase Invoice": ("Supplier", "supplier"),
	"Purchase Order": ("Supplier", "supplier"),
	"Purchase Receipt": ("Supplier", "supplier"),
}
_GROUP_FIELD = {"Customer": "customer_group", "Supplier": "supplier_group"}
_GROUP_DOCTYPE = {"Customer": "Customer Group", "Supplier": "Supplier Group"}

_SELL = ("Sales Invoice", "Sales Order", "Quotation")
_SELL_ROWS = {dt: "items" for dt in ("Sales Invoice", "Sales Order", "Delivery Note", "Quotation")}
_BUY = ("Purchase Invoice", "Purchase Order")

# One entry per fill. Keys are detector ids; a detector whose findings fill two
# fields has one entry per field, named "<detector>:<part>" with "detector" set.
#   targets:     {draft doctype: header field}, or "*" (every doctype with the field)
#   rows:        {draft doctype: table field} + "row_field" (a fill per item row)
#   key:         how the finding's antecedent is read from the draft:
#                  "party" / "party_group"   the draft's customer or supplier / its group
#                  "const:<text>"            a fixed antecedent ("org")
#                  "field:<name>"            a header field of the draft
#                  "doctype"                 the draft's doctype
#                  "segment"                 a party segment ("Customer.gst_category=X")
#                  "row:<name>[::<name>]"    item-row field(s), "item_group" read from
#                                            the row's item when the row lacks it
#   party:       the party doctype the finding names (key party / party_group / segment)
#   master:      ERP defaults that already cover this field, checked in order;
#                the first entry is where "Save as default" writes.
#   link:        doctype the value must exist in (or None)
#   value:       how the finding's consequent becomes the field value:
#                  None (as is), "check", "float", "series",
#                  "days_after:<date field>", "route_from" / "route_to"
#   mode:        "auto" or "suggest"
#   specificity: higher wins when two findings fill the same field
FILL_SPECS: dict[str, dict] = {
	# -- selling, header -------------------------------------------------------
	"sell-customer-payment-terms": {
		"label": "Payment Terms",
		"targets": {dt: "payment_terms_template" for dt in _SELL},
		"key": "party",
		"party": "Customer",
		"link": "Payment Terms Template",
		"master": [("Customer", "payment_terms"), ("Customer Group", "payment_terms")],
		"mode": "auto",
		"specificity": 2,
	},
	"sell-group-payment-terms": {
		"label": "Payment Terms",
		"targets": {dt: "payment_terms_template" for dt in _SELL},
		"key": "party_group",
		"party": "Customer",
		"link": "Payment Terms Template",
		"master": [("Customer Group", "payment_terms"), ("Customer", "payment_terms")],
		"mode": "auto",
		"specificity": 1,
	},
	"sell-customer-price-list": {
		"label": "Price List",
		"targets": {dt: "selling_price_list" for dt in (*_SELL, "Delivery Note")},
		"key": "party",
		"party": "Customer",
		"link": "Price List",
		"master": [("Customer", "default_price_list"), ("Customer Group", "default_price_list")],
		"mode": "suggest",  # changes prices
		"specificity": 2,
	},
	"acct-party-tax-template:customer": {
		"detector": "acct-party-tax-template",
		"label": "Taxes and Charges Template",
		"targets": {dt: "taxes_and_charges" for dt in _SELL},
		"key": "segment",
		"party": "Customer",
		"link": "Sales Taxes and Charges Template",
		"master": [],
		"mode": "suggest",  # changes tax
		"specificity": 1,
	},
	"acct-party-tax-template:supplier": {
		"detector": "acct-party-tax-template",
		"label": "Taxes and Charges Template",
		"targets": {dt: "taxes_and_charges" for dt in _BUY},
		"key": "segment",
		"party": "Supplier",
		"link": "Purchase Taxes and Charges Template",
		"master": [],
		"mode": "suggest",  # changes tax
		"specificity": 1,
	},
	"sell-quotation-validity": {
		"label": "Valid Till",
		"targets": {"Quotation": "valid_till"},
		"key": "const:org",
		"link": None,
		"value": "days_after:transaction_date",
		"master": [],
		"mode": "auto",
		"specificity": 1,
	},
	"sell-tc-letterhead:letter_head": {
		"detector": "sell-tc-letterhead",
		"label": "Letter Head",
		"targets": {"Sales Invoice": "letter_head"},
		"key": "const:org:letter_head",
		"link": "Letter Head",
		"master": [],
		"mode": "auto",
		"specificity": 1,
	},
	"sell-tc-letterhead:tc_name": {
		"detector": "sell-tc-letterhead",
		"label": "Terms",
		"targets": {"Sales Invoice": "tc_name"},
		"key": "const:org:tc_name",
		"link": "Terms and Conditions",
		"master": [],
		"mode": "auto",
		"specificity": 1,
	},
	# -- buying, header --------------------------------------------------------
	"buy-supplier-payment-terms-realized": {
		"label": "Payment Terms",
		"targets": {dt: "payment_terms_template" for dt in _BUY},
		"key": "party",
		"party": "Supplier",
		"link": "Payment Terms Template",
		"master": [("Supplier", "payment_terms"), ("Supplier Group", "payment_terms")],
		"mode": "auto",
		"specificity": 2,
	},
	"buy-supplier-tax-template": {
		"label": "Taxes and Charges Template",
		"targets": {dt: "taxes_and_charges" for dt in _BUY},
		"key": "party",
		"party": "Supplier",
		"link": "Purchase Taxes and Charges Template",
		"master": [],
		"mode": "suggest",  # changes tax
		"specificity": 2,
	},
	"buy-pi-update-stock": {
		"label": "Update Stock",
		"targets": {"Purchase Invoice": "update_stock"},
		"key": "const:org",
		"link": None,
		"value": "check",
		"master": [],
		"mode": "suggest",  # moves stock
		"specificity": 1,
	},
	# -- other header ----------------------------------------------------------
	"acct-mode-of-payment": {
		"label": "Mode of Payment",
		"targets": {"Payment Entry": "mode_of_payment"},
		"key": "field:payment_type",
		"link": "Mode of Payment",
		"master": [],
		"mode": "auto",
		"specificity": 1,
	},
	"mfg-default-bom-usage": {
		"label": "BOM",
		"targets": {"Work Order": "bom_no"},
		"key": "field:production_item",
		"link": "BOM",
		"master": [],
		"mode": "auto",
		"specificity": 1,
	},
	"stock-entry-purpose-mix:from": {
		"detector": "stock-entry-purpose-mix",
		"label": "Default Source Warehouse",
		"targets": {"Stock Entry": "from_warehouse"},
		"key": "field:purpose",
		"link": "Warehouse",
		"value": "route_from",
		"master": [],
		"mode": "auto",
		"specificity": 1,
	},
	"stock-entry-purpose-mix:to": {
		"detector": "stock-entry-purpose-mix",
		"label": "Default Target Warehouse",
		"targets": {"Stock Entry": "to_warehouse"},
		"key": "field:purpose",
		"link": "Warehouse",
		"value": "route_to",
		"master": [],
		"mode": "auto",
		"specificity": 1,
	},
	"cfg-naming-series": {
		"label": "Series",
		"targets": "*",
		"field": "naming_series",
		"key": "doctype",
		"link": None,
		"value": "series",
		"master": [],
		"mode": "auto",
		"specificity": 1,
	},
	# -- item rows -------------------------------------------------------------
	"stock-itemgroup-warehouse-dimensioned": {
		"label": "Warehouse",
		"rows": _SELL_ROWS,
		"row_field": "warehouse",
		"key": "row:item_group::cost_center",
		"link": "Warehouse",
		"master": [],
		"mode": "auto",
		"specificity": 2,
	},
	"stock-itemgroup-warehouse": {
		"label": "Warehouse",
		"rows": _SELL_ROWS,
		"row_field": "warehouse",
		"key": "row:item_group",
		"link": "Warehouse",
		"master": [],
		"mode": "auto",
		"specificity": 1,
	},
	"acct-cost-center-dimension": {
		"label": "Cost Center",
		"rows": _SELL_ROWS,
		"row_field": "cost_center",
		"key": "row:warehouse",
		"link": "Cost Center",
		"master": [],
		"mode": "auto",
		"specificity": 1,
	},
	"stock-uom-conversion": {
		"label": "UOM",
		"rows": _SELL_ROWS,
		"row_field": "uom",
		"key": "row:item_group",
		"link": "UOM",
		"master": [],
		"mode": "suggest",  # changes the stock quantity
		"specificity": 1,
	},
	"proj-timesheet-rate-defaults": {
		"label": "Billing Rate",
		"rows": {"Timesheet": "time_logs"},
		"row_field": "billing_rate",
		"key": "row:activity_type",
		"link": None,
		"value": "float",
		"master": [],
		"mode": "suggest",  # changes the amount
		"specificity": 1,
	},
}
# Consequents that are not a value ("mixed", "the item's stock UOM").
_NOT_A_VALUE = ("__mixed__", "__stock_uom__", "__manual__")


def detector_of(spec_id: str) -> str:
	return FILL_SPECS[spec_id].get("detector", spec_id)


def fill_detectors() -> set[str]:
	"""The detector ids whose findings fill drafts (or are offered on them)."""
	return {detector_of(s) for s in FILL_SPECS}


def auto_fill_detectors() -> set[str]:
	"""The detector ids every fill spec of which is ``auto`` (filled straight
	into the draft). A detector with any suggest-only spec is not one."""
	suggest = {detector_of(sid) for sid, s in FILL_SPECS.items() if s["mode"] != "auto"}
	return fill_detectors() - suggest


def _specs_of_detector(detector_id: str) -> list[tuple[str, dict]]:
	return [(sid, s) for sid, s in FILL_SPECS.items() if detector_of(sid) == detector_id]


def spec_for(detector_id: str, antecedent: str | None = None) -> tuple[str, dict] | tuple[None, None]:
	"""The fill spec of a finding (a detector with two parts is told apart by the
	finding's antecedent)."""
	specs = _specs_of_detector(detector_id)
	if antecedent is not None:
		for sid, s in specs:
			if s["key"].startswith("const:") and s["key"][len("const:") :] == antecedent:
				return sid, s
			if s["key"] == "segment" and s.get("party") and antecedent.startswith(f"{s['party']}."):
				return sid, s
	return specs[0] if specs else (None, None)


def _header_field(spec: dict, doctype: str) -> str | None:
	targets = spec.get("targets")
	if targets == "*":
		field = spec["field"]
		try:
			return field if frappe.get_meta(doctype).has_field(field) else None
		except frappe.DoesNotExistError:
			return None
	if isinstance(targets, dict):
		field = targets.get(doctype)
		if field and _meta_has(doctype, field):
			return field
	return None


def header_labels(doctype: str) -> dict[str, str]:
	"""``{fill label: header field}`` for the fields a fill can target on
	``doctype``: the agent may label a field the way the fill note does
	("Payment Terms" for payment_terms_template, labelled "Payment Terms Template")."""
	out: dict[str, str] = {}
	for spec in FILL_SPECS.values():
		field = _header_field(spec, doctype)
		if field:
			out.setdefault(spec["label"], field)
	return out


def _row_table(spec: dict, doctype: str) -> tuple[str, str] | None:
	"""(table field, row doctype) when this spec fills rows of ``doctype``."""
	table = (spec.get("rows") or {}).get(doctype)
	if not table:
		return None
	try:
		df = frappe.get_meta(doctype).get_field(table)
	except frappe.DoesNotExistError:
		return None
	if not df or not df.options or not _meta_has(df.options, spec["row_field"]):
		return None
	return table, df.options


def _meta_has(doctype: str, field: str) -> bool:
	try:
		return bool(frappe.get_meta(doctype).has_field(field))
	except frappe.DoesNotExistError:
		return False


def supported_doctypes() -> set[str]:
	"""The doctypes a fill names. Naming series fills every doctype that has the
	field, so ``supports`` is the real test."""
	out: set[str] = set()
	for spec in FILL_SPECS.values():
		if isinstance(spec.get("targets"), dict):
			out.update(spec["targets"])
		out.update(spec.get("rows") or {})
	return out


def supports(doctype: str) -> bool:
	if not isinstance(doctype, str) or not doctype:
		return False
	if doctype in supported_doctypes():
		return True
	return _meta_has(doctype, "naming_series")


def enabled() -> bool:
	if frappe.conf.get("jarvis_draft_fills_disabled"):
		return False
	return autofill_switch_on()


def autofill_switch_on() -> bool:
	"""The site's ``pattern_autofill_enabled`` switch. Ships OFF: an unset value
	reads as off, so a deploy changes nothing until an admin turns it on."""
	try:
		return bool(
			frappe.utils.cint(frappe.db.get_single_value("Jarvis Settings", "pattern_autofill_enabled"))
		)
	except Exception:
		return False


# --------------------------------------------------------------------------- #
# keys: "payment_terms_template" or "items.0.warehouse"
# --------------------------------------------------------------------------- #
def row_key(table: str, idx: int, field: str) -> str:
	return f"{table}.{idx}.{field}"


def split_key(key: str) -> tuple[str, int, str] | None:
	parts = key.split(".") if isinstance(key, str) else []
	if len(parts) == 3 and parts[1].isdigit():
		return parts[0], int(parts[1]), parts[2]
	return None


def get_key(values: dict, key: str):
	parts = split_key(key)
	if not parts:
		return values.get(key)
	table, idx, field = parts
	rows = values.get(table)
	if isinstance(rows, list) and 0 <= idx < len(rows) and isinstance(rows[idx], dict):
		return rows[idx].get(field)
	return None


def set_key(values: dict, key: str, value) -> dict:
	"""A copy of ``values`` with ``key`` set (``None`` removes it). Rows are copied."""
	out = dict(values)
	parts = split_key(key)
	if not parts:
		if value is None:
			out.pop(key, None)
		else:
			out[key] = value
		return out
	table, idx, field = parts
	rows = out.get(table)
	if not isinstance(rows, list) or not (0 <= idx < len(rows)) or not isinstance(rows[idx], dict):
		return out
	rows = [dict(r) if isinstance(r, dict) else r for r in rows]
	if value is None:
		rows[idx].pop(field, None)
	else:
		rows[idx][field] = value
	out[table] = rows
	return out


def doc_value(doc, key: str):
	parts = split_key(key)
	if not parts:
		return doc.get(key)
	table, idx, field = parts
	rows = doc.get(table) or []
	return rows[idx].get(field) if 0 <= idx < len(rows) else None


# --------------------------------------------------------------------------- #
# public
# --------------------------------------------------------------------------- #
def compute_fills(
	doctype: str, values: dict | None, user: str | None = None, conversation: str | None = None
) -> list[dict]:
	"""Fills for a draft of ``doctype`` with ``values`` (item rows as lists).

	``mode`` is ``auto`` (fill it), ``suggest`` (offer it) or ``matched`` (the
	draft already has this value: only show where it comes from). A fill that
	would replace a value the draft has carries ``replaces``. ``conversation``
	lets a value the user named in their own messages stay.
	Each fill: ``{field, label, value, mode, pattern, detector_id, level,
	strong, evidence, can_save_default, master, replaces, copied_from,
	drop_due_date}`` (the last three only when set) where ``field`` is a
	header field or ``<table>.<row>.<field>`` and ``master`` is
	``{doctype, name, field}`` (where "Save as default" would write) or None.
	"""
	try:
		return _Compute(doctype, values or {}, user or frappe.session.user, conversation).run()
	except Exception:
		frappe.log_error(
			title="draft fills: compute failed",
			message=f"doctype={doctype} user={user} conversation={conversation}\n{frappe.get_traceback()}",
		)
		return []


# --------------------------------------------------------------------------- #
# internals
# --------------------------------------------------------------------------- #
class _Compute:
	def __init__(self, doctype: str, values: dict, user: str, conversation: str | None):
		self.doctype = doctype
		self.values = values if isinstance(values, dict) else {}
		self.user = user
		self.conversation = conversation
		self.company = self.values.get("company") or _default_company(user)
		self._party: dict | bool | None = False  # False = not read yet
		self._said: str | None = None
		self._items: dict[str, str | None] = {}
		self._segments: list[dict] | None = None
		# Per-compute caches: a 50-row draft asks the same questions per row, per
		# spec and per pass (finding lookups, Item Defaults, the Company row).
		self._patterns: dict[tuple, tuple[dict | None, bool]] = {}
		self._item_defaults: dict[tuple, str | None] = {}
		self._item_brands: dict[str, str | None] = {}
		# (parenttype, parent) -> its Item Default row for this company; None until first
		# needed, then loaded for every item of the draft at once.
		self._default_rows: dict[tuple, dict] | None = None
		self._user_uses: dict[str, list] = {}  # pattern -> this user's settled uses (batched)
		self._company_row: dict | None = None
		self._stock_settings_warehouse: str | None | bool = False  # False = not read yet
		self._changed_by_user: dict[tuple, bool] = {}
		self._readable_cache: dict[tuple, bool] = {}
		self.source = CopySource.load(conversation, user, doctype, self.values)

	def run(self) -> list[dict]:
		if not enabled() or not supports(self.doctype):
			return []
		if _special_invoice(self.values):
			return []
		if not frappe.has_permission(self.doctype, "create", user=self.user):
			return []
		best: dict[str, dict] = {}
		blocked: set[str] = set()
		specs = sorted(FILL_SPECS.items(), key=lambda item: -item[1]["specificity"])
		self._prefetch_item_groups()
		# Two passes so an auto-filled field (e.g. item warehouse) can feed a
		# dependent rule (e.g. warehouse -> cost_center) in the same compute.
		for _pass in range(2):
			progressed = False
			self._prefetch_patterns(specs, best)  # one query for every field this pass looks up
			for spec_id, spec in specs:
				for key, antecedent, ctx in self._targets(spec_id, spec, best):
					if key in blocked or key in best:
						continue  # a more specific finding already decided this field
					fill = self._one(spec_id, spec, key, antecedent, ctx, blocked)
					if fill:
						best[key] = fill
						if fill["mode"] == "auto":
							progressed = True
			if not progressed:
				break
		return list(best.values())

	# -- where each spec applies ------------------------------------------- #
	def _targets(self, spec_id: str, spec: dict, best: dict | None = None):
		"""(key, antecedent, ctx) for every field ``spec`` can fill on this draft."""
		field = _header_field(spec, self.doctype)
		if field:
			antecedent, ctx = self._header_antecedent(spec, best)
			if antecedent:
				yield field, antecedent, ctx
			return
		table = _row_table(spec, self.doctype)
		if not table:
			return
		table_field, _row_doctype = table
		rows = self.values.get(table_field)
		if not isinstance(rows, list):
			return
		for idx, row in enumerate(rows):
			if not isinstance(row, dict):
				continue
			antecedent = self._row_antecedent(spec, row, table_field, idx, best)
			if antecedent:
				yield row_key(table_field, idx, spec["row_field"]), antecedent, {"row": row, "idx": idx}

	def _header_antecedent(self, spec: dict, best: dict | None = None) -> tuple[str | None, dict]:
		key = spec["key"]
		if key.startswith("const:"):
			return key[len("const:") :], {}
		if key == "doctype":
			return self.doctype, {}
		if key.startswith("field:"):
			fname = key[len("field:") :]
			value = self.values.get(fname)
			filled = (best or {}).get(fname)
			if filled and filled.get("mode") == "auto":
				value = filled.get("value")  # pass 1 filled (or replaced) it: that is the draft's value
			return (value if isinstance(value, str) and value else None), {}
		party = self.party(spec)
		if not party:
			return None, {}
		if key == "party":
			return party["name"], {"party": party}
		if key == "party_group":
			return party.get("group"), {"party": party}
		if key == "segment":
			return self._segment(party), {"party": party}
		return None, {}

	def _row_antecedent(
		self,
		spec: dict,
		row: dict,
		table_field: str | None = None,
		idx: int | None = None,
		best: dict | None = None,
	) -> str | None:
		names = spec["key"][len("row:") :].split("::")
		parts = []
		for name in names:
			value = row.get(name)
			if best and table_field is not None and idx is not None:
				filled = best.get(row_key(table_field, idx, name))
				if filled and filled.get("mode") == "auto":
					value = filled.get("value")  # pass 1 filled (or replaced) it
			if not value and name == "item_group":
				value = self._item_group(row.get("item_code"))
			if not value and name in ("warehouse", "cost_center"):
				hfield = "set_warehouse" if name == "warehouse" else "cost_center"
				value = self.values.get(hfield)
				filled = (best or {}).get(hfield)
				if filled and filled.get("mode") == "auto":
					value = filled.get("value")
			if not isinstance(value, str) or not value:
				return None
			parts.append(value)
		return " :: ".join(parts)

	# -- one field --------------------------------------------------------- #
	def _one(self, spec_id, spec, key, antecedent, ctx, blocked) -> dict | None:
		preset = get_key(self.values, key)
		preset = preset if _filled(preset) else None
		parts = split_key(key)
		field = parts[2] if parts else key
		terms = field == "payment_terms_template"
		due_chosen = terms and _due_date_chosen(self.values, self.source, self.said())
		if preset is None and due_chosen:
			return None  # someone set a due date or schedule: payment terms would change it
		if self._erp_default(spec, ctx):
			return None  # ERP wins
		pattern, suppressed = self._pattern(detector_of(spec_id), antecedent)
		if not pattern:
			if suppressed:
				blocked.add(key)  # off / forgotten / out of date: nothing less specific fills in
			return None
		value = _value(spec, pattern["consequent"], self.values, self.doctype)
		if value is None:
			return None
		if not self._readable(spec, value):
			return None
		fill = _fill(spec_id, spec, key, value, pattern, ctx, self.user, antecedent)
		if fill["mode"] == "auto" and self._user_keeps_changing(
			pattern["name"], value, bool(spec.get("value"))
		):
			# This user changed this value again and again: offer it to them only,
			# the pattern still fills for everyone else.
			fill["mode"] = "suggest"
		if terms and not due_chosen and _has_other_due_date(self.values):
			fill["drop_due_date"] = True  # copied from the past record: ERPNext recomputes it
		if preset is None:
			return fill
		if _same(preset, value):
			fill["mode"] = "matched"
			return fill
		if _named(preset, self.said()) or self._mapped(key, preset):
			blocked.add(key)  # asked for, or from the source document: say nothing
			return None
		fill["replaces"] = str(preset)
		if self.source and self.source.has(self.values, key, preset) and not due_chosen:
			fill["copied_from"] = self.source.name
		else:
			fill["mode"] = "suggest"  # someone may have chosen it: only offer
		return fill

	def _mapped(self, key: str, value) -> bool:
		return bool(self.source and self.source.mapped and self.source.has(self.values, key, value))

	def _erp_default(self, spec: dict, ctx: dict) -> bool:
		if spec["master"] and ctx.get("party"):
			party = ctx["party"]
			for master_doctype, master_field in spec["master"]:
				source = party["defaults"] if master_doctype == party["doctype"] else party["group_defaults"]
				if source.get(master_field):
					return True
			# ERPNext's own payment-terms lookup (party.get_payment_terms_template)
			# falls back to Company.payment_terms after the party and its group:
			# that default wins too, the same as the party and group ones above.
			if _header_field(spec, self.doctype) == "payment_terms_template" and self._company_value(
				"payment_terms"
			):
				return True
		row = ctx.get("row")
		if row is not None and spec.get("row_field") == "warehouse":
			if self.values.get("set_warehouse"):
				return True  # the draft chose one warehouse for every row
			item = row.get("item_code")
			if item and self.company and self._item_default(item, "default_warehouse"):
				return True
			if self._company_warehouse():
				return True  # ERPNext's own last resort (get_item_warehouse_)
		if row is not None and spec.get("row_field") == "cost_center":
			# All the doctypes this detector targets are sell-side (_SELL_ROWS), so
			# ERPNext's own lookup (get_default_cost_center) only ever reads the
			# SELLING cost center, never the buying one.
			item = row.get("item_code")
			if item and self.company and self._item_default(item, "selling_cost_center"):
				return True
			if self._company_value("cost_center"):
				return True  # ERPNext's own last resort, skipping a header Project's
				# own cost center (rarer here, and not read elsewhere in this module)
		return False

	def _prefetch_patterns(self, specs: list, best: dict) -> None:
		"""Load every finding this pass will ask for in one query, into ``_patterns``."""
		need = set()
		for spec_id, spec in specs:
			detector_id = detector_of(spec_id)
			for _key, antecedent, _ctx in self._targets(spec_id, spec, best):
				if (detector_id, antecedent, self.company) not in self._patterns:
					need.add((detector_id, antecedent))
		if need:
			for (detector_id, antecedent), found in _find_patterns(need, self.company).items():
				self._patterns[(detector_id, antecedent, self.company)] = found
		self._prefetch_user_uses()

	def _prefetch_user_uses(self) -> None:
		"""This user's settled uses of every finding found so far, in one query
		(``_user_keeps_changing`` then counts in memory instead of one query per field)."""
		names = {p["name"] for p, _suppressed in self._patterns.values() if p} - set(self._user_uses)
		if not names:
			return
		try:
			rows = _user_use_rows(sorted(names), self.user)
		except Exception:
			frappe.log_error(title="draft fills: user change count failed", message=frappe.get_traceback())
			return  # not loaded: _user_keeps_changing asks per field instead
		for name in names:
			self._user_uses[name] = []
		for pattern, filled_value, outcome, n in rows:
			self._user_uses[pattern].append((filled_value, outcome, n))

	def _prefetch_item_groups(self) -> None:
		"""Item groups of every item on the draft in one query (``_item_group`` reads the cache)."""
		codes = set()
		for rows in self.values.values():
			if isinstance(rows, list):
				for r in rows:
					code = r.get("item_code") if isinstance(r, dict) else None
					if isinstance(code, str) and code:
						codes.add(code)
		codes -= set(self._items)
		if not codes:
			return
		found = {
			r.name: r
			for r in frappe.get_all(
				"Item", filters={"name": ["in", sorted(codes)]}, fields=["name", "item_group", "brand"]
			)
		}
		for code in codes:
			row = found.get(code)
			self._items[code] = row.item_group if row else None
			self._item_brands[code] = row.brand if row else None

	def _pattern(self, detector_id: str, antecedent: str) -> tuple[dict | None, bool]:
		key = (detector_id, antecedent, self.company)
		if key not in self._patterns:
			self._patterns[key] = _find_pattern(detector_id, antecedent, self.company)
		return self._patterns[key]

	def _user_keeps_changing(self, pattern: str, value, computed: bool) -> bool:
		key = (pattern, str(value), computed)
		if key not in self._changed_by_user:
			if pattern in self._user_uses:
				self._changed_by_user[key] = _changed_often(self._user_uses[pattern], value, computed)
			else:
				self._changed_by_user[key] = _user_changed_often(pattern, value, self.user, computed)
		return self._changed_by_user[key]

	def _company_value(self, fieldname: str):
		"""A field of this draft's Company, read once per compute (only fields
		every supported ERPNext version has, plus ``default_warehouse`` when the
		installed one has it)."""
		if not self.company:
			return None
		if self._company_row is None:
			fields = ["payment_terms", "cost_center"]
			if _meta_has("Company", "default_warehouse"):
				fields.append("default_warehouse")
			self._company_row = (
				frappe.db.get_value("Company", self.company, fields, as_dict=True) or frappe._dict()
			)
		return self._company_row.get(fieldname)

	def _company_warehouse(self) -> str | None:
		"""ERPNext's last-resort row warehouse: ``Company.default_warehouse`` on the
		builds that have it (v16 from 2026-10-08); before that (v15 and older v16)
		``Stock Settings.default_warehouse`` when it belongs to the draft's company."""
		if not self.company:
			return None
		if _meta_has("Company", "default_warehouse"):
			return self._company_value("default_warehouse")
		if self._stock_settings_warehouse is False:
			warehouse = frappe.db.get_single_value("Stock Settings", "default_warehouse")
			if warehouse and frappe.db.get_value("Warehouse", warehouse, "company") != self.company:
				warehouse = None
			self._stock_settings_warehouse = warehouse
		return self._stock_settings_warehouse

	def _item_default(self, item: str, fieldname: str) -> str | None:
		key = (item, fieldname)
		if key not in self._item_defaults:
			self._item_defaults[key] = self._read_item_default(item, fieldname)
		return self._item_defaults[key]

	def _load_default_rows(self) -> None:
		"""This company's Item Default row of every item, item group and brand on the
		draft, in one query. The first row per parent wins, as ``db.get_value`` took it."""
		parents = {
			"Item": set(self._items),
			"Item Group": {g for g in self._items.values() if g},
			"Brand": {b for b in self._item_brands.values() if b},
		}
		self._default_rows = {}
		names = sorted(set().union(*parents.values()))
		if not names or not self.company:
			return
		for r in frappe.get_all(
			"Item Default",
			filters={"parent": ["in", names], "parenttype": ["in", list(parents)], "company": self.company},
			fields=["parent", "parenttype", *_BATCHED_DEFAULT_FIELDS],
		):
			if r.parent in parents.get(r.parenttype, ()):
				self._default_rows.setdefault((r.parenttype, r.parent), r)

	def _read_item_default(self, item: str, fieldname: str) -> str | None:
		"""``fieldname``'s value from Item Default, read Item -> Item Group -> Brand
		(each scoped to ``self.company``), the order ERPNext itself uses
		(erpnext.stock.get_item_details.get_item_warehouse_ / get_default_cost_center).
		Items of the draft are answered from one batched read of every Item Default
		the draft can need (``_load_default_rows``)."""
		if item in self._items and fieldname in _BATCHED_DEFAULT_FIELDS:
			if self._default_rows is None:
				self._load_default_rows()
			for parenttype, parent in (
				("Item", item),
				("Item Group", self._items[item]),
				("Brand", self._item_brands.get(item)),
			):
				row = self._default_rows.get((parenttype, parent)) if parent else None
				if row and row.get(fieldname):
					return row[fieldname]
			return None
		value = frappe.db.get_value(
			"Item Default", {"parent": item, "parenttype": "Item", "company": self.company}, fieldname
		)
		if value:
			return value
		item_group, brand = frappe.db.get_value("Item", item, ["item_group", "brand"]) or (None, None)
		if item_group:
			value = frappe.db.get_value(
				"Item Default",
				{"parent": item_group, "parenttype": "Item Group", "company": self.company},
				fieldname,
			)
			if value:
				return value
		if brand:
			value = frappe.db.get_value(
				"Item Default", {"parent": brand, "parenttype": "Brand", "company": self.company}, fieldname
			)
			if value:
				return value
		return None

	def _readable(self, spec: dict, value) -> bool:
		link = spec.get("link")
		if not link:
			return True
		key = (link, str(value))
		if key not in self._readable_cache:
			self._readable_cache[key] = bool(
				frappe.db.exists(link, value)
				and frappe.has_permission(link, "read", doc=value, user=self.user)
			)
		return self._readable_cache[key]

	# -- lookups ----------------------------------------------------------- #
	def party(self, spec: dict) -> dict | None:
		if self._party is False:
			self._party = self._read_party()
		party = self._party
		if not party or party["doctype"] != spec.get("party"):
			return None
		return party

	def _read_party(self) -> dict | None:
		party_doctype, party_field = PARTY.get(self.doctype, (None, None))
		if not party_doctype:
			return None
		if self.doctype == "Quotation" and (self.values.get("quotation_to") or "Customer") != "Customer":
			return None
		name = self.values.get(party_field)
		if not isinstance(name, str) or not name or not frappe.db.exists(party_doctype, name):
			return None
		if not frappe.has_permission(party_doctype, "read", doc=name, user=self.user):
			return None
		group_field = _GROUP_FIELD[party_doctype]
		row = frappe.db.get_value(party_doctype, name, ["*"], as_dict=True) or {}
		group = row.get(group_field)
		group_row = {}
		if group:
			group_row = frappe.db.get_value(_GROUP_DOCTYPE[party_doctype], group, ["*"], as_dict=True) or {}
		return {
			"doctype": party_doctype,
			"name": name,
			"group": group,
			"defaults": row,
			"group_defaults": group_row,
		}

	def _segment(self, party: dict) -> str | None:
		"""The party-segment antecedent a live tax finding names for this party,
		e.g. ``Customer.gst_category=Registered Regular``."""
		prefix = f"{party['doctype']}."
		if self._segments is None:
			self._segments = _live_evidence("acct-party-tax-template", self.company)
		for ev in self._segments:
			seg_field = str(ev.get("segment_field") or "")
			if not seg_field.startswith(prefix):
				continue
			fieldname = seg_field[len(prefix) :]
			value = party["defaults"].get(fieldname)
			if value not in (None, ""):
				antecedent = f"{seg_field}={value}"
				if str(ev.get("antecedent") or "") == antecedent:
					return antecedent
		return None

	def _item_group(self, item_code) -> str | None:
		if not isinstance(item_code, str) or not item_code:
			return None
		if item_code not in self._items:
			self._items[item_code] = frappe.db.get_value("Item", item_code, "item_group")
		return self._items[item_code]

	def said(self) -> str:
		if self._said is None:
			self._said = _user_text(self.conversation, self.user)
		return self._said


def _norm(value) -> str:
	return re.sub(r"\s+", " ", str(value or "")).strip().lower()


def _named(value, said: str) -> bool:
	"""Did the user's messages name ``value``? Also by its short forms, since people
	say "Net 30" for "LRP Net 30" and "Stores" for "Stores - LRP"."""
	full = _norm(value)
	if len(full) < 2 or not said:
		return False
	short = full.rsplit(" - ", 1)[0]
	forms = {full, short, *re.findall(r"[a-z]+ \d+", short)}
	return any(re.search(rf"(?<!\w){re.escape(f)}(?!\w)", said) for f in forms if len(f) >= 3 or f == full)


def _user_text(conversation: str | None, user: str) -> str:
	"""The user's own recent messages in ``conversation`` (lower case), when the
	user owns it. Empty for no conversation or no such conversation; anything else
	(a DB fault) raises, since treating it as "the user said nothing" would let a
	fill overwrite a value the user actually typed. Every caller is already inside
	a fail-safe try/except of its own."""
	if not conversation:
		return ""
	if frappe.db.get_value("Jarvis Conversation", conversation, "owner") != user:
		return ""  # no such conversation (owner None), or a different owner
	rows = frappe.get_all(
		"Jarvis Chat Message",
		filters={"conversation": conversation, "role": "user", "hidden": 0},
		pluck="content",
		order_by="creation desc",
		limit=30,
	)
	return _norm(" \n ".join(r or "" for r in rows))


def _same(a, b) -> bool:
	if isinstance(b, (int, float)) and not isinstance(b, bool):
		try:
			return abs(float(a) - float(b)) < 0.005
		except (TypeError, ValueError):
			return False
	return str(a) == str(b)


_NUMBER_FIELDTYPES = ("Float", "Currency", "Int", "Percent")


def _is_number_field(doctype: str, key: str) -> bool:
	"""Is the field ``key`` names (a header field or ``<table>.<row>.<field>``) a number?"""
	try:
		meta = frappe.get_meta(doctype)
		parts = split_key(key)
		if parts:
			table = meta.get_field(parts[0])
			meta, field = frappe.get_meta(table.options), parts[2]
		else:
			field = key
		df = meta.get_field(field)
		return bool(df and df.fieldtype in _NUMBER_FIELDTYPES)
	except Exception:
		return False


def _same_saved(doctype: str, key: str, saved, filled) -> bool:
	"""Does the saved document hold what was filled? A number field is compared as a
	number (a filled "100.0" is kept as 100 or "100.00"), anything else as text."""
	if _same(saved, filled):
		return True
	if saved in (None, "") or filled in (None, ""):
		return False
	if _is_number_field(doctype, key):
		try:
			return abs(float(saved) - float(filled)) < 0.005
		except (TypeError, ValueError):
			return False
	return False


def _value(spec: dict, consequent, values: dict, doctype: str):
	"""The field value a finding's consequent gives, or None when it gives none."""
	if not isinstance(consequent, str) or not consequent or consequent in _NOT_A_VALUE:
		return None
	how = spec.get("value")
	if not how:
		return consequent
	if how == "check":
		return 1 if consequent.strip() in ("1", "update_stock==1") else None
	if how == "float":
		try:
			return round(float(consequent), 2)
		except ValueError:
			return None
	if how == "series":
		try:
			options = (frappe.get_meta(doctype).get_field("naming_series").options or "").split("\n")
		except Exception:
			return None
		return consequent if consequent in [o.strip() for o in options] else None
	if how.startswith("days_after:"):
		try:
			days = int(consequent)
		except ValueError:
			return None
		base = values.get(how[len("days_after:") :]) or frappe.utils.today()
		try:
			return str(frappe.utils.add_days(frappe.utils.getdate(base), days))
		except Exception:
			return None
	if how in ("route_from", "route_to"):
		source, _sep, target = consequent.partition(" to ")
		part = (source if how == "route_from" else target).strip()
		return part or None
	return None


def _live_evidence(detector_id: str, company: str | None = None) -> list[dict]:
	rows = frappe.get_all(
		JLP,
		filters={"detector_id": detector_id, "status": ["in", (*LIVE_STATUSES, "Rejected")]},
		fields=["status", "review_note", "company", "evidence"],
		order_by="modified desc",
		limit=500,
	)
	out = []
	for r in rows:
		if r.status == "Rejected" and (r.review_note or "") != ACK_NOTE:
			continue
		if r.company and company and r.company != company:
			continue
		out.append(_evidence(r.evidence))
	return out


def _special_invoice(values: dict) -> bool:
	"""POS, opening and return invoices take no pattern fills: their values come
	from the POS profile, the migration or the original."""
	if frappe.utils.cint(values.get("is_pos")) or frappe.utils.cint(values.get("is_return")):
		return True
	return str(values.get("is_opening") or "").strip().lower() in ("yes", "1", "true")


def _filled(value) -> bool:
	return value not in (None, "", [], {})


def _due_date_chosen(values: dict, source: CopySource | None = None, said: str = "") -> bool:
	"""Did someone choose the due date (or payment schedule)? Payment terms would
	overwrite it. Not a choice: the bill or posting date (ERPNext's own default),
	and a date copied from the past record that the user did not name. A value that
	is not a date counts as chosen."""
	dates = _due_dates(values)
	if dates is None:
		return True
	copied = source.due_dates() if source and not source.mapped else set()
	return any(str(d) not in copied or _date_named(d, said) for d in dates)


def _has_other_due_date(values: dict) -> bool:
	return bool(_due_dates(values))


def _due_dates(values: dict) -> list | None:
	"""The draft's due dates that differ from ERPNext's default; None when one
	cannot be read."""
	dates = [values["due_date"]] if _filled(values.get("due_date")) else []
	schedule = values.get("payment_schedule")
	if _filled(schedule):
		if not isinstance(schedule, list):
			return None
		for row in schedule:
			due = row.get("due_date") if isinstance(row, dict) else None
			if not _filled(due):
				return None
			dates.append(due)
	base = values.get("bill_date") or values.get("posting_date") or frappe.utils.today()
	try:
		default = frappe.utils.getdate(base)
		return [d for d in (frappe.utils.getdate(v) for v in dates) if d != default]
	except Exception:
		return None


def _date_named(date, said: str) -> bool:
	forms = (
		f"{date:%Y-%m-%d}",
		f"{date:%d-%m}",
		f"{date:%d/%m}",
		f"{date.day} {date:%b}",
		f"{date:%b} {date.day}",
	)
	return any(f.lower() in said for f in forms)


def _default_company(user: str) -> str | None:
	try:
		return frappe.defaults.get_user_default("Company", user=user) or frappe.db.get_single_value(
			"Global Defaults", "default_company"
		)
	except Exception:
		# No company: only company-less findings are looked up, so say why.
		frappe.log_error(title="draft fills: default company failed", message=frappe.get_traceback())
		return None


# Item Default fields the batched read answers (anything else is read one by one).
_BATCHED_DEFAULT_FIELDS = ("default_warehouse", "selling_cost_center")

_PATTERN_FIELDS = [
	"name",
	"status",
	"review_note",
	"company",
	"evidence",
	"strength_band",
	"effective_sensitivity",
	"autofill_off",
	"autofill_forgotten_value",
	"pattern_key",
]


def _pattern_keys(detector_id: str, antecedent: str, company: str | None) -> set[str]:
	from jarvis.learning.executor import _pattern_key

	keys = {_pattern_key(detector_id, antecedent, None)}
	if company:
		keys.add(_pattern_key(detector_id, antecedent, company))
	return keys


def _find_patterns(
	pairs: set[tuple[str, str]], company: str | None
) -> dict[tuple[str, str], tuple[dict | None, bool]]:
	"""``_find_pattern`` for many ``(detector_id, antecedent)`` pairs in ONE query.

	The pattern engine keys each finding on (detector, antecedent, company)
	(jarvis.learning.executor._pattern_key), so ``pattern_key IN (...)`` reads at
	most two rows per pair, whatever the table size. Every pair is in the result
	(``(None, False)`` when nothing matches)."""
	if not pairs:
		return {}
	owner: dict[str, tuple[str, str]] = {}
	for detector_id, antecedent in pairs:
		for key in _pattern_keys(detector_id, antecedent, company):
			owner[key] = (detector_id, antecedent)
	rows = frappe.get_all(
		JLP,
		filters={
			"pattern_key": ["in", list(owner)],
			"detector_id": ["in", sorted({d for d, _a in pairs})],
			"status": ["in", (*LIVE_STATUSES, "Rejected")],
		},
		fields=_PATTERN_FIELDS,
	)
	grouped: dict[tuple[str, str], list] = {pair: [] for pair in pairs}
	for r in rows:
		pair = owner.get(r.pattern_key)
		if pair:
			grouped[pair].append(r)
	return {pair: _pick_pattern(rs, pair[1], company) for pair, rs in grouped.items()}


def _find_pattern(detector_id: str, antecedent: str, company: str | None) -> tuple[dict | None, bool]:
	"""The live finding of ``detector_id`` naming ``antecedent`` for this company
	(or a company-less one). Returns ``(match, suppressed)``: ``suppressed`` is
	True when the deciding finding exists but is off, forgotten, or out of date."""
	return _find_patterns({(detector_id, antecedent)}, company)[(detector_id, antecedent)]


def _pick_pattern(rows: list, antecedent: str, company: str | None) -> tuple[dict | None, bool]:
	# The company-specific finding decides before a company-less one. When the
	# deciding finding is off, forgotten or out of date, nothing less specific
	# fills in for it: the caller gets ``suppressed`` and stops.
	rows = sorted(rows, key=lambda r: 0 if r.company else 1)
	for r in rows:
		if r.status == "Rejected" and (r.review_note or "") != ACK_NOTE:
			continue  # really rejected by a reviewer
		if r.company and company and r.company != company:
			continue
		ev = _evidence(r.evidence)
		if str(ev.get("antecedent") or "") != antecedent:
			continue
		consequent = ev.get("consequent")
		if not isinstance(consequent, str) or not consequent:
			continue
		if frappe.utils.cint(r.autofill_off):
			return None, True  # an admin turned it off
		if r.autofill_forgotten_value and r.autofill_forgotten_value == consequent:
			return None, True  # users kept changing this value: silently forgotten
		if ev.get("recency"):
			return None, True  # the last 90 days moved away from this value
		return {
			"name": r.name,
			"consequent": consequent,
			"k": ev.get("k"),
			"n": ev.get("n_rows") or ev.get("n_units"),
			"strong": (r.strength_band or ev.get("band")) in STRONG_BANDS,
			"level": r.effective_sensitivity or "",
			"company": r.company,
		}, False
	return None, False


def _evidence(raw) -> dict:
	if isinstance(raw, dict):
		return raw
	try:
		out = json.loads(raw or "{}")
		return out if isinstance(out, dict) else {}
	except Exception:
		return {}


def _unit(detector_id: str) -> str:
	try:
		from jarvis.learning import registry

		return (registry.get_detector(detector_id) or {}).get("unit_doctype") or "documents"
	except Exception:
		return "documents"


def _evidence_text(spec_id: str, spec: dict, pattern: dict, antecedent: str, ctx: dict) -> str:
	"""Why this value, in plain words: "Used on 30 of the last 30 Sales Invoices
	for ABC". The count covers every user's documents, so it never says "your"."""
	k, n = pattern.get("k"), pattern.get("n")
	unit = _(_unit(detector_of(spec_id)))
	if not (k and n):
		return _("Learned from past {0}").format(unit)
	key = spec["key"]
	if spec.get("value", "") and str(spec.get("value")).startswith("days_after:"):
		return _("Valid for {0} days on {1} of the last {2} {3}").format(pattern["consequent"], k, n, unit)
	if key == "party":
		return _("Used on {0} of the last {1} {2} for {3}").format(k, n, unit, antecedent)
	if key == "party_group":
		kind = _("customers") if spec.get("party") == "Customer" else _("suppliers")
		return _("Used on {0} of the last {1} {2} for {3} in {4}").format(k, n, unit, kind, antecedent)
	if key == "segment":
		_dt_field, _eq, value = antecedent.partition("=")
		return _("Used on {0} of the last {1} {2} for parties with {3}").format(k, n, unit, value)
	if key.startswith("field:") or key.startswith("row:"):
		return _("Used on {0} of the last {1} {2} for {3}").format(k, n, unit, antecedent)
	return _("Used on {0} of the last {1} {2}").format(k, n, unit)


def _fill(spec_id, spec, key, value, pattern, ctx, user, antecedent) -> dict:
	label = _(spec["label"])
	row = ctx.get("row")
	if row is not None:
		item = row.get("item_code") or row.get("activity_type") or ""
		label = _("{0} (row {1}{2})").format(label, ctx["idx"] + 1, f", {item}" if item else "")
	master = None
	can_save = False
	party = ctx.get("party")
	if spec["master"] and party:
		master_doctype, master_field = spec["master"][0]
		master_name = party["name"] if master_doctype == party["doctype"] else party.get("group")
		if master_name:
			master = {"doctype": master_doctype, "name": master_name, "field": master_field}
			can_save = frappe.has_permission(master_doctype, "write", doc=master_name, user=user)
	return {
		"field": key,
		"label": label,
		"value": value,
		"mode": spec["mode"],
		"pattern": pattern["name"],
		"detector_id": detector_of(spec_id),
		"level": pattern["level"],
		"strong": pattern["strong"],
		"evidence": _evidence_text(spec_id, spec, pattern, antecedent, ctx),
		"can_save_default": bool(can_save),
		"master": master,
	}


# --------------------------------------------------------------------------- #
# the create_doc hook (jarvis.api._run_tool, before the trial run and the seal)
# --------------------------------------------------------------------------- #
# Fields ERPNext works out from the payment terms: dropped when a fill replaces
# the terms the agent copied, so ERPNext recomputes them from the new terms.
_TERMS_DERIVED = ("due_date", "payment_schedule")


def _apply(values: dict, fills: list) -> dict:
	for f in fills:
		values = set_key(values, f["field"], f["value"])
		if f["field"] == "payment_terms_template":
			values = _without_terms_derived(values)
	return values


def _without_terms_derived(values: dict) -> dict:
	for derived in _TERMS_DERIVED:
		values = set_key(values, derived, None)
	return values


def apply_to_create(
	args: dict,
	conversation: str | None,
	user: str | None = None,
	only_fields: set[str] | None = None,
) -> tuple[dict, list, list, list]:
	"""For a proposed ``create_doc``: return ``(args, filled, suggested, matched)``.

	``args`` is a NEW dict whose ``values`` carry the ``auto`` fills (the caller's
	dict is left untouched), so the trial run validates them, the seal covers
	them and Confirm writes them. ``auto`` fills empty fields and also replaces a
	value the agent copied from the past record (``copied_from``); any other
	different value already in the call is only suggested. ``filled`` /
	``suggested`` / ``matched`` are the card's marker lists (``matched``: values
	the call already had that equal a finding's; shown and tracked, never
	changed). ``only_fields`` (the in-chat draft's Create) limits the fills to the
	auto fields the draft showed and the user kept, plus the suggested fields the
	user chose with "Use it": a field the user cleared or turned off is never
	filled again. Skipped in machine flows (File Box, macro and agent runs: there
	the printed / scripted values win and nobody is asked). Never raises: on any
	failure the call is returned unchanged with no fills."""
	try:
		if not isinstance(args, dict) or not isinstance(args.get("values"), dict):
			return args, [], [], []
		doctype = args.get("doctype")
		if not supports(doctype) or _machine_conversation(conversation):
			return args, [], [], []
		fills = compute_fills(doctype, args["values"], user, conversation)
		if not fills:
			return args, [], [], []
		auto = [f for f in fills if f["mode"] == "auto"]
		if only_fields is not None:
			# The in-chat draft's Create: the auto fills the user kept, plus the
			# suggestions they chose with "Use it".
			auto = [f for f in fills if f["mode"] in ("auto", "suggest") and f["field"] in only_fields]
		chosen = {f["field"] for f in auto}
		suggested = [f for f in fills if f["mode"] == "suggest" and f["field"] not in chosen]
		matched = [f for f in fills if f["mode"] == "matched"]
		values = _apply(dict(args["values"]), auto)
		if any(f.get("drop_due_date") for f in matched):
			values = _without_terms_derived(values)
		if values != args["values"]:
			args = {**args, "values": values}
		return (
			args,
			[_marker(f) for f in auto],
			[_marker(f) for f in suggested],
			[_marker(f) for f in matched],
		)
	except Exception:
		frappe.log_error(
			title="draft fills: apply failed",
			message=f"doctype={args.get('doctype') if isinstance(args, dict) else None} "
			f"conversation={conversation}\n{frappe.get_traceback()}",
		)
		return args, [], [], []


def _offered_fields(pattern_fields) -> dict[str, dict]:
	"""``{field: {pattern?, value?}}`` from the draft's ``pattern_fields``: each entry
	is the field name, or ``{field, pattern, value}`` (the pattern and value the
	draft showed for it)."""
	out: dict[str, dict] = {}
	for entry in pattern_fields or []:
		if isinstance(entry, str) and entry:
			out.setdefault(entry, {})
		elif isinstance(entry, dict) and isinstance(entry.get("field"), str) and entry["field"]:
			shown = {}
			if isinstance(entry.get("pattern"), str) and entry["pattern"]:
				shown["pattern"] = entry["pattern"]
			if "value" in entry and not isinstance(entry["value"], (dict, list)):
				shown["value"] = entry["value"]
			out[entry["field"]] = shown
	return out


def apply_draft_pattern_fields(
	doctype: str, values: dict, pattern_fields: list, conversation: str | None, user: str | None = None
) -> tuple[dict, list]:
	"""The in-chat draft's Create: return ``(values, filled)``.

	``pattern_fields`` are the fields (header or ``<table>.<row>.<field>``) the
	draft showed with a pattern value (an auto fill the user kept, or a suggestion
	chosen with "Use it"), each a field name or ``{field, pattern, value}``; the
	draft sends them as its own values. Each is re-derived from the SUBMITTED
	values, so a field with no live pattern behind it is never tracked:
	  * the same pattern still applies: the draft's value is saved (an edit made in
		the panel wins, and the tracked fill later counts as changed);
	  * no pattern, or a different one, applies now (e.g. the user changed the
		customer in the panel): the field is not tracked, and when it still holds
		the value the draft showed, that stale value is dropped (left blank for
		ERPNext's own default) rather than saved on the wrong record.
	A field the user cleared stays blank and is not tracked. ``filled`` are the
	markers to track. Never raises."""
	try:
		offered = _offered_fields(pattern_fields)
		if not offered or not isinstance(values, dict):
			return values, []
		base = dict(values)
		for key in offered:
			base = set_key(base, key, None)
		if "payment_terms_template" in offered:
			# The draft shows the pattern's terms: a due date nobody chose belongs to them.
			user = user or frappe.session.user
			source = CopySource.load(conversation, user, doctype, values)
			if not _due_date_chosen(values, source, _user_text(conversation, user)):
				base = _without_terms_derived(base)
		args, filled, _suggested, _matched = apply_to_create(
			{"doctype": doctype, "values": base}, conversation, user, only_fields=set(offered)
		)
		derived = {m["field"]: m for m in filled}
		final = dict(args["values"])
		tracked = []
		for key, shown in offered.items():
			own = get_key(values, key)
			marker = derived.get(key)
			current = marker is not None and shown.get("pattern", marker["pattern"]) == marker["pattern"]
			if not current and "value" in shown and _filled(own) and _same(own, shown["value"]):
				own = None  # shown from a pattern that no longer applies to this draft
			# The draft's own value for each shown field wins (a cleared one stays blank).
			final = set_key(final, key, own if _filled(own) else None)
			if current and _filled(own):
				tracked.append(marker)
		return final, tracked
	except Exception:
		frappe.log_error(
			title="draft fills: draft fields failed",
			message=f"doctype={doctype} fields={pattern_fields} conversation={conversation}\n"
			f"{frappe.get_traceback()}",
		)
		return values, []


def _marker(fill: dict) -> dict:
	"""What the card carries for one fill (sealed with it)."""
	out = {
		"field": fill["field"],
		"label": fill["label"],
		"value": fill["value"],
		"evidence": fill["evidence"],
		"pattern": fill["pattern"],
		"strong": bool(fill["strong"]),
		"can_save_default": bool(fill["can_save_default"]),
		"master": fill["master"],
	}
	for optional in ("replaces", "copied_from", "drop_due_date"):
		if fill.get(optional) is not None:
			out[optional] = fill[optional]
	return out


def _machine_conversation(conversation: str | None) -> bool:
	if not conversation:
		return False
	if frappe.utils.cint(frappe.db.get_value("Jarvis Conversation", conversation, "file_box")):
		return True
	from jarvis.whatsapp.assistant.chat import is_assistant_chat

	return bool(
		is_assistant_chat(conversation)
		or frappe.db.exists("Jarvis Macro Run", {"conversation": conversation})
		or frappe.db.exists("Jarvis Agent Run", {"conversation": conversation})
	)


def copied_note(doctype: str, values: dict, conversation: str | None, user: str, fills: list) -> dict | None:
	"""``{source, fields}``: the draft values copied from the past record that no
	pattern speaks for. Shown with its own label, never tracked. Never raises."""
	try:
		if not isinstance(values, dict) or _machine_conversation(conversation):
			return None
		source = CopySource.load(conversation, user, doctype, values)
		if not source or source.mapped:
			return None
		skip = {f["field"] for f in fills}
		if any(f["field"] == "payment_terms_template" and f.get("mode") != "suggest" for f in fills):
			skip.update(_TERMS_DERIVED)
		said = _user_text(conversation, user)
		labels = [
			label
			for key, label, value in source.copied(doctype, values)
			if key not in skip and not _named(value, said)
		]
		return {"source": source.name, "doctype": doctype, "fields": labels} if labels else None
	except Exception:
		frappe.log_error(
			title="draft fills: copied note failed",
			message=f"doctype={doctype} user={user} conversation={conversation}\n{frappe.get_traceback()}",
		)
		return None


# --------------------------------------------------------------------------- #
# "Save as default" (the marker's button)
# --------------------------------------------------------------------------- #
def save_default(pattern: str, user: str | None = None) -> dict:
	"""Write the finding's value into the ERP master default it maps to. The
	permission check is made for ``user``; the save runs as the session user
	(callers pass the session user). Everything is re-derived on the
	server from the finding, never taken from the client: which master, which
	field, which value. Refused when the finding is not live / not fillable, has
	no master (company-wide findings), the user cannot edit the master, or the
	master already has a different default (ERP wins: never overwrite one; the same
	value returns ``{"already": True}``)."""
	user = user or frappe.session.user
	row = frappe.db.get_value(
		JLP,
		pattern,
		["detector_id", "status", "review_note", "evidence", "autofill_off"],
		as_dict=True,
	)
	ev = _evidence(row.evidence) if row else {}
	_sid, spec = spec_for(row.detector_id, ev.get("antecedent")) if row else (None, None)
	if not row or not spec or not spec["master"] or spec["key"] not in ("party", "party_group"):
		frappe.throw(frappe._("This pattern cannot set a default."))
	live = row.status in LIVE_STATUSES or (row.status == "Rejected" and (row.review_note or "") == ACK_NOTE)
	if not live or frappe.utils.cint(row.autofill_off):
		frappe.throw(frappe._("This pattern is no longer in use."))
	antecedent, value = ev.get("antecedent"), ev.get("consequent")
	if not antecedent or not value or not frappe.db.exists(spec["link"], value):
		frappe.throw(frappe._("This pattern has no usable value."))
	master_doctype, master_field = spec["master"][0]
	# The finding names the master record directly: the party, or its group.
	master_name = antecedent
	if not frappe.db.exists(master_doctype, master_name):
		frappe.throw(frappe._("The record for this pattern no longer exists."))
	if not frappe.has_permission(master_doctype, "write", doc=master_name, user=user):
		frappe.throw(
			frappe._("You cannot edit {0} {1}.").format(frappe._(master_doctype), master_name),
			frappe.PermissionError,
		)
	current = frappe.db.get_value(master_doctype, master_name, master_field)
	if current:
		if current == value:
			return {
				"ok": True,
				"already": True,
				"doctype": master_doctype,
				"name": master_name,
				"field": master_field,
				"value": value,
			}
		frappe.throw(
			frappe._("{0} {1} already has a default. Change it on the record itself.").format(
				frappe._(master_doctype), master_name
			)
		)
	doc = frappe.get_doc(master_doctype, master_name)
	doc.set(master_field, value)
	doc.save()  # as the session user: normal permission + validation apply
	return {"ok": True, "doctype": master_doctype, "name": master_name, "field": master_field, "value": value}


# --------------------------------------------------------------------------- #
# tracking + silent forgetting
# --------------------------------------------------------------------------- #
USE = "Jarvis Pattern Use"
# A document Jarvis saves from a confirmed card settles that card's open fills (same
# user, doctype, party and conversation): made no earlier than the card was parked
# (confirmed_fills_context's own parked_at, since a parked card never expires on its
# own), or within this window when there was no parking to time it from (an immediate
# apply, e.g. the draft panel's own Create). Anything else (the ERPNext form, a card
# never confirmed) settles nothing, so an unrelated document can never "change" a
# pattern. ``daily_housekeeping`` expires unsettled rows after a day, except those of
# a card still parked (it can be confirmed later and must still settle them).
MATCH_WINDOW_HOURS = 6
# A pattern is silently forgotten only when BOTH hold within FORGET_WINDOW_DAYS:
#   * enough distinct users changed its value (weak: 2, strong: 3), so one user's
#     change never stops a pattern for everyone; and
#   * the change rate (changed / (kept + changed)) reaches FORGET_CHANGE_RATE, so a
#     few changes on a busy site, where the value is mostly kept, forget nothing.
USERS_TO_FORGET = {False: 2, True: 3}
FORGET_CHANGE_RATE = 0.3
FORGET_WINDOW_DAYS = 30
# One user who keeps changing the same filled value (at least this many changes in
# FORGET_WINDOW_DAYS, and more often changed than kept) gets it offered, not filled.
# Only for that user: the pattern still fills for everyone else.
USER_CHANGES_TO_SUGGEST = 3


def _party_value(doctype: str, values) -> str | None:
	_party_doctype, field = PARTY.get(doctype, (None, None))
	if not field:
		return None
	value = values.get(field) if values is not None else None
	return value if isinstance(value, str) and value else None


def _row_item(values, key: str) -> str | None:
	"""The item (or activity) of the row a row-fill key names in ``values``: a
	row fill is settled against the row holding that item, never its position."""
	parts = split_key(key)
	if not parts or values is None:
		return None
	table, idx, _field = parts
	rows = values.get(table) if isinstance(values, dict) else getattr(values, table, None)
	if not isinstance(rows, list) or not (0 <= idx < len(rows)):
		return None
	row = rows[idx]
	for match in ("item_code", "activity_type"):
		value = row.get(match) if hasattr(row, "get") else None
		if isinstance(value, str) and value:
			return value
	return None


def _final_values(source, key: str, row_item: str | None) -> list | None:
	"""The values ``source`` (a saved document or the submitted values) holds for
	a fill at ``key``: ``[value]`` for a header field; for a row field, the field's
	value in every row with ``row_item`` (rows added, deleted or reordered do not
	matter). None when no row holds that item any more (the row was removed)."""
	parts = split_key(key)
	if not parts:
		return [source.get(key) if source is not None else None]
	if not row_item:
		return [doc_value(source, key)]
	table, _idx, field = parts
	rows = source.get(table) or []
	found = []
	for row in rows:
		if not hasattr(row, "get"):
			continue
		if row.get("item_code") == row_item or row.get("activity_type") == row_item:
			found.append(row.get(field))
	return found or None


def record_uses(
	doctype: str, values: dict, filled: list, conversation: str | None, user: str | None = None
) -> None:
	"""One ``Jarvis Pattern Use`` row per filled value on a parked card.
	All or nothing (one failed insert must not leave some fills tracked and
	others not, which would misread as "the user changed it"): a savepoint
	around the whole loop. Best-effort: never raises."""
	sp = f"draft_fills_record_uses_{frappe.generate_hash(length=8)}"
	frappe.db.savepoint(sp)
	try:
		user = user or frappe.session.user
		party = _party_value(doctype, values or {})
		for f in filled or []:
			frappe.get_doc(
				{
					"doctype": USE,
					"user": user,
					"pattern": f["pattern"],
					"ref_doctype": doctype,
					"party": party,
					"field": f["field"],
					"row_item": _row_item(values or {}, f["field"]),
					"filled_value": str(f["value"]),
					"strong": 1 if f.get("strong") else 0,
					"outcome": "Pending",
					"conversation": conversation or None,
				}
			).insert(ignore_permissions=True)
	except frappe.QueryDeadlockError:
		# InnoDB's own rollback already dropped the WHOLE transaction and this
		# savepoint with it: rolling back to it would only raise a second error.
		raise
	except Exception:
		frappe.db.rollback(save_point=sp)  # all-or-nothing; recover the outer txn
		frappe.log_error(
			title="draft fills: record uses failed",
			message=f"doctype={doctype} conversation={conversation} "
			f"patterns={[f.get('pattern') for f in filled or [] if isinstance(f, dict)]}\n"
			f"{frappe.get_traceback()}",
		)
	else:
		try:
			frappe.db.release_savepoint(sp)
		except Exception:
			pass


def card_fills(card) -> list:
	"""The tracked markers of a parked card (a dict or its JSON): the filled values
	and the ones that already matched."""
	if isinstance(card, str):
		try:
			card = json.loads(card or "{}")
		except ValueError:
			frappe.log_error(
				title="draft fills: card JSON unreadable",
				message="A confirmed card's JSON could not be read: its fills settle nothing.",
			)
			return []
	if not isinstance(card, dict):
		return []
	lists = (card.get("pattern_fills"), card.get("pattern_matches"))
	return [f for fills in lists if isinstance(fills, list) for f in fills]


@contextlib.contextmanager
def confirmed_fills_context(
	fills,
	conversation: str | None = None,
	submitted_values: dict | None = None,
	parked_at=None,
):
	"""Run a confirmed write: a document created inside this block settles only
	the open fills of THIS card (its pattern + field pairs), so a document whose
	fill did not run never marks a pattern "Changed".

	``parked_at``: when this card was parked (a Jarvis Pending Action's own
	``creation``, essentially the same instant ``record_uses`` wrote its rows).
	A parked card never expires on its own, so confirming it a day or a week
	later must still find those rows: passed, it replaces MATCH_WINDOW_HOURS'
	"recently" with "no earlier than the card itself". Omitted (an immediate
	apply with no parking in between, e.g. the draft panel's own Create) keeps
	the MATCH_WINDOW_HOURS bound, since there "now" already is the right time."""
	pairs = {
		(f.get("pattern"), f.get("field"))
		for f in fills or []
		if isinstance(f, dict) and f.get("pattern") and f.get("field")
	}
	if not pairs:
		yield
		return
	prev = getattr(frappe.flags, "jarvis_confirmed_fills", None)
	frappe.flags.jarvis_confirmed_fills = {
		"pairs": pairs,
		"conversation": conversation or None,
		"submitted_values": submitted_values if isinstance(submitted_values, dict) else None,
		"parked_at": parked_at,
	}
	try:
		yield
	finally:
		frappe.flags.jarvis_confirmed_fills = prev


def on_document_created(doc, method=None) -> None:
	"""doc_events ``after_insert`` (every doctype): settle the user's open fills
	when Jarvis made the document from a confirmed card or draft
	(``flags.jarvis_created`` inside ``confirmed_fills_context``). The same value
	-> Kept; anything else -> Changed, which may silently forget the pattern.
	Never raises into the save."""
	if not (getattr(doc, "flags", None) or {}).get("jarvis_created"):
		return
	confirmed = getattr(frappe.flags, "jarvis_confirmed_fills", None)
	if not isinstance(confirmed, dict) or not confirmed.get("pairs"):
		return
	try:
		_settle(
			doc,
			confirmed["pairs"],
			confirmed.get("conversation"),
			confirmed.get("submitted_values"),
			confirmed.get("parked_at"),
		)
	except frappe.QueryDeadlockError:
		# InnoDB's own rollback already dropped the WHOLE transaction, including
		# this document's own insert (jarvis.chat.pending_actions._execute makes
		# the same distinction): swallowing this would let the save appear to
		# have gone through on a transaction that no longer exists.
		raise
	except Exception:
		frappe.log_error(
			title="draft fills: settle failed",
			message=f"doctype={doc.doctype} document={doc.name} "
			f"conversation={confirmed.get('conversation')}\n{frappe.get_traceback()}",
		)


def _settle(
	doc,
	pairs: set,
	conversation: str | None,
	submitted_values: dict | None = None,
	parked_at=None,
) -> None:
	# A savepoint, not the bare writes below: this runs inside the document's own
	# after_insert, so an error partway through the loop must undo only ITS own
	# writes (a half-settled card, worse than an unsettled one) and never the
	# document's own insert, already flushed earlier in the same transaction.
	sp = f"draft_fills_settle_{frappe.generate_hash(length=8)}"
	frappe.db.savepoint(sp)
	try:
		_settle_rows(doc, pairs, conversation, submitted_values, parked_at)
	except Exception:
		frappe.db.rollback(save_point=sp)
		raise
	try:
		frappe.db.release_savepoint(sp)
	except Exception:
		pass


def _settle_rows(
	doc,
	pairs: set,
	conversation: str | None,
	submitted_values: dict | None = None,
	parked_at=None,
) -> None:
	if parked_at:
		# record_uses wrote its rows just BEFORE the card's own park (jarvis.api,
		# in the same request): a short margin for that gap, not MATCH_WINDOW_HOURS
		# from now, since a parked card can sit for days before it is confirmed.
		since = frappe.utils.add_to_date(frappe.utils.get_datetime(parked_at), minutes=-10)
	else:
		since = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-MATCH_WINDOW_HOURS)
	filters = {
		"user": doc.owner,
		"ref_doctype": doc.doctype,
		"outcome": "Pending",
		"creation": [">=", since],
		"pattern": ["in", sorted({p for p, _f in pairs})],
	}
	party = _party_value(doc.doctype, doc)
	if party:
		filters["party"] = party
	if conversation:
		filters["conversation"] = conversation
	rows = frappe.get_all(
		USE,
		filters=filters,
		fields=["name", "pattern", "field", "row_item", "filled_value", "strong"],
		order_by="creation desc",
	)
	seen: set[tuple] = set()
	for r in rows:
		if (r.pattern, r.field) not in pairs:
			continue
		slot = (r.field, r.row_item or "")
		if slot in seen:
			# An older card for the same field: superseded by the newer one.
			frappe.db.set_value(USE, r.name, "outcome", "Expired", update_modified=False)
			continue
		seen.add(slot)
		finals = _final_values(doc, r.field, r.row_item)
		if finals is None:
			# The row the value was filled into is gone: nothing was kept or changed.
			frappe.db.set_value(
				USE, r.name, {"outcome": "Expired", "document": doc.name}, update_modified=False
			)
			continue
		finals = ["" if v is None else str(v) for v in finals]
		final = next((v for v in finals if _same(v, r.filled_value)), finals[0])
		if _same_saved(doc.doctype, r.field, final, r.filled_value):
			outcome = "Kept"
		elif isinstance(submitted_values, dict):
			subs = _final_values(submitted_values, r.field, r.row_item) or []
			# User submitted the filled value unchanged, so ERPNext's own
			# validate/before_insert hook overrode it — not a user rejection.
			kept_on_submit = any(
				_same_saved(doc.doctype, r.field, "" if v is None else str(v), r.filled_value) for v in subs
			)
			outcome = "Expired" if kept_on_submit else "Changed"
		else:
			outcome = "Changed"
		frappe.db.set_value(
			USE,
			r.name,
			{"outcome": outcome, "final_value": final, "document": doc.name},
			update_modified=False,
		)
		if outcome == "Changed":
			_maybe_forget(r.pattern, r.filled_value, bool(frappe.utils.cint(r.strong)))


def _use_counts(pattern: str, value: str | None, user: str | None = None) -> tuple[int, int, int]:
	"""``(kept, changed, distinct users who changed)`` of ``pattern``'s settled uses
	(a settled row names its ``document``) within FORGET_WINDOW_DAYS; only the uses
	that filled ``value`` when given, only ``user``'s when given."""
	use = frappe.qb.DocType(USE)
	since = frappe.utils.add_days(frappe.utils.now_datetime(), -FORGET_WINDOW_DAYS)
	query = (
		frappe.qb.from_(use)
		.select(use.outcome, use.user, Count("*").as_("n"))
		.where(use.pattern == pattern)
		.where(use.outcome.isin(["Kept", "Changed"]))
		.where(IfNull(use.document, "") != "")
		.where(use.creation >= since)
		.groupby(use.outcome, use.user)
	)
	if value is not None:
		query = query.where(use.filled_value == value)
	if user:
		query = query.where(use.user == user)
	kept = changed = 0
	changers: set[str] = set()
	for outcome, who, n in query.run():
		if outcome == "Kept":
			kept += n
		else:
			changed += n
			changers.add(who)
	return kept, changed, len(changers)


def _maybe_forget(pattern: str, value: str, strong: bool) -> bool:
	"""Silently stop filling ``value`` from ``pattern`` once enough distinct users
	changed it on confirmed documents within ``FORGET_WINDOW_DAYS`` AND it was
	changed on at least ``FORGET_CHANGE_RATE`` of those documents (a value kept on
	most documents is not forgotten for a few changes). Does not touch the
	finding's status (the nightly scan keeps refreshing it; a move to a different
	value re-enables filling). Returns True when it forgot."""
	row = frappe.db.get_value(JLP, pattern, ["detector_id", "evidence"], as_dict=True)
	if not row:
		return False
	ev = _evidence(row.evidence)
	consequent = ev.get("consequent")
	_sid, spec = spec_for(row.detector_id, ev.get("antecedent"))
	if not spec or not isinstance(consequent, str):
		return False
	# A computed value (a date, a number, one side of a route) differs from the
	# finding's consequent and, for a date, from one fill to the next: count the
	# pattern's changes. A plain value must still be the finding's value.
	computed = bool(spec.get("value"))
	if not computed and consequent != value:
		return False  # the finding already moved on
	kept, changed, changers = _use_counts(pattern, None if computed else value)
	if changers < USERS_TO_FORGET[strong]:
		return False
	if not changed or changed / (kept + changed) < FORGET_CHANGE_RATE:
		return False
	frappe.db.set_value(JLP, pattern, "autofill_forgotten_value", consequent, update_modified=False)
	return True


def _user_use_rows(patterns: list[str], user: str) -> list[tuple]:
	"""``(pattern, filled_value, outcome, n)`` of ``user``'s settled Kept / Changed uses of
	``patterns`` within FORGET_WINDOW_DAYS: ``_use_counts`` for many patterns in one query."""
	use = frappe.qb.DocType(USE)
	since = frappe.utils.add_days(frappe.utils.now_datetime(), -FORGET_WINDOW_DAYS)
	return (
		frappe.qb.from_(use)
		.select(use.pattern, use.filled_value, use.outcome, Count("*").as_("n"))
		.where(use.pattern.isin(patterns))
		.where(use.outcome.isin(["Kept", "Changed"]))
		.where(IfNull(use.document, "") != "")
		.where(use.creation >= since)
		.where(use.user == user)
		.groupby(use.pattern, use.filled_value, use.outcome)
	).run()


def _changed_often(uses: list, value, computed: bool = False) -> bool:
	"""``_user_changed_often`` over ``uses`` (``(filled_value, outcome, n)``) already read."""
	wanted = None if computed else str(value)
	kept = sum(n for v, o, n in uses if o == "Kept" and (wanted is None or v == wanted))
	changed = sum(n for v, o, n in uses if o == "Changed" and (wanted is None or v == wanted))
	return changed >= USER_CHANGES_TO_SUGGEST and changed > kept


def _user_changed_often(pattern: str, value, user: str, computed: bool = False) -> bool:
	"""Did ``user`` change ``value`` from ``pattern`` at least USER_CHANGES_TO_SUGGEST
	times within FORGET_WINDOW_DAYS, and more often than they kept it? Then the
	fill is only offered to them. Never raises (False on a fault)."""
	try:
		kept, changed, _users = _use_counts(pattern, None if computed else str(value), user)
	except Exception:
		frappe.log_error(title="draft fills: user change count failed", message=frappe.get_traceback())
		return False
	return changed >= USER_CHANGES_TO_SUGGEST and changed > kept


# Settled rows are kept this long for the Kept / Changed counts in ``autofill_overview``
# (forgetting itself only looks back FORGET_WINDOW_DAYS).
KEEP_USES_DAYS = 90


def _parked_slots(conversations: set) -> set[tuple]:
	"""``(conversation, pattern, field)`` of the fills on cards still parked
	(waiting for Confirm) in ``conversations``: their rows must stay Pending."""
	if not conversations:
		return set()
	out: set[tuple] = set()
	for pa in frappe.get_all(
		"Jarvis Pending Action",
		filters={"status": "Pending", "conversation": ["in", sorted(conversations)]},
		fields=["conversation", "card"],
	):
		for f in card_fills(pa.card):
			if isinstance(f, dict) and f.get("pattern") and f.get("field"):
				out.add((pa.conversation, f["pattern"], f["field"]))
	return out


def daily_housekeeping() -> None:
	"""Expire Pending fills older than a day (their card was never confirmed: no effect
	on the pattern), except those of a card still parked (it can be confirmed later,
	see ``confirmed_fills_context``), and delete rows older than KEEP_USES_DAYS.
	The scheduler commits the job; a failure rolls back both steps."""
	try:
		cutoff = frappe.utils.add_days(frappe.utils.now_datetime(), -1)
		stale = frappe.get_all(
			USE,
			filters={"outcome": "Pending", "creation": ["<", cutoff]},
			fields=["name", "conversation", "pattern", "field"],
		)
		parked = _parked_slots({r.conversation for r in stale if r.conversation})
		expire = [r.name for r in stale if (r.conversation, r.pattern, r.field) not in parked]
		use = frappe.qb.DocType(USE)
		for i in range(0, len(expire), 500):
			(
				frappe.qb.update(use)
				.set(use.outcome, "Expired")
				.where(use.name.isin(expire[i : i + 500]))
				.where(use.outcome == "Pending")
			).run()
		old = frappe.utils.add_days(frappe.utils.now_datetime(), -KEEP_USES_DAYS)
		frappe.db.delete(USE, {"creation": ["<", old]})
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="draft fills: housekeeping failed", message=frappe.get_traceback())


# --------------------------------------------------------------------------- #
# admin view: what is auto-filling, and the on/off switch
# --------------------------------------------------------------------------- #
def autofill_overview() -> list[dict]:
	"""Every finding of a fillable detector that is (or could be) used for fills,
	with its use counts (at most 500 findings). For the reviewers' "Auto-filling" list.
	``state``: on, off (an admin turned it off), stale (not live), forgotten (users
	kept changing it) or changed_recently (the nightly scan saw behaviour move away)."""
	rows = frappe.get_all(
		JLP,
		filters={
			"detector_id": ["in", sorted(fill_detectors())],
			"status": ["in", (*LIVE_STATUSES, "Stale", "Rejected")],
		},
		fields=[
			"name",
			"detector_id",
			"status",
			"review_note",
			"company",
			"evidence",
			"strength_band",
			"autofill_off",
			"autofill_forgotten_value",
		],
		order_by="modified desc",
		limit_page_length=500,
	)
	counts = _overview_counts([r.name for r in rows])
	out = []
	for r in rows:
		if r.status == "Rejected" and (r.review_note or "") != ACK_NOTE:
			continue
		ev = _evidence(r.evidence)
		spec_id, spec = spec_for(r.detector_id, ev.get("antecedent"))
		if not spec:
			continue
		value = ev.get("consequent") or ""
		if value in _NOT_A_VALUE:
			continue
		if frappe.utils.cint(r.autofill_off):
			state = "off"
		elif r.status == "Stale":
			state = "stale"
		elif r.autofill_forgotten_value and r.autofill_forgotten_value == value:
			state = "forgotten"
		elif ev.get("recency"):
			state = "changed_recently"
		else:
			state = "on"
		kept, changed = counts.get((r.name, "Kept"), 0), counts.get((r.name, "Changed"), 0)
		out.append(
			{
				**_describe_fill(spec_id, spec, ev),
				"name": r.name,
				"for": _for_text(spec, ev),
				"for_kind": _for_kind(spec),
				"field": _(spec["label"]),
				"value": value,
				"mode": spec["mode"],
				"evidence": f"{ev.get('k')} of {ev.get('n_rows') or ev.get('n_units')}"
				if ev.get("k")
				else "",
				"strong": (r.strength_band or ev.get("band")) in STRONG_BANDS,
				"company": r.company,
				"state": state,
				"filled": kept + changed,
				"kept": kept,
				"changed": changed,
			}
		)
	return out


def _overview_counts(patterns: list[str]) -> dict[tuple, int]:
	"""``{(pattern, outcome): count}`` of the Kept / Changed uses of ``patterns``."""
	counts: dict[tuple, int] = {}
	if not patterns:
		return counts
	use = frappe.qb.DocType(USE)
	for i in range(0, len(patterns), 500):
		for pattern, outcome, n in (
			frappe.qb.from_(use)
			.select(use.pattern, use.outcome, Count("*"))
			.where(use.pattern.isin(patterns[i : i + 500]))
			.where(use.outcome.isin(["Kept", "Changed"]))
			.groupby(use.pattern, use.outcome)
		).run():
			counts[(pattern, outcome)] = n
	return counts


def set_autofill(pattern: str, on: bool) -> dict:
	"""Turn a pattern's auto-fill off, or back on. On also clears a silent forget.
	It never changes the finding's review status: a Stale finding stays Stale (and
	does not fill) until the nightly scan or a reviewer makes it live again; the
	returned ``state`` says so. Who did it, and when, is kept as a Comment on the
	finding."""
	row = frappe.db.get_value(JLP, pattern, ["detector_id", "status", "evidence"], as_dict=True)
	if not row or row.detector_id not in fill_detectors():
		frappe.throw(frappe._("This pattern does not auto-fill."))
	fields: dict = {"autofill_off": 0 if on else 1}
	if on:
		fields["autofill_forgotten_value"] = None
	frappe.db.set_value(JLP, pattern, fields, update_modified=False)
	_note_autofill_change(pattern, on)
	ev = _evidence(row.evidence)
	if not on:
		state = "off"
	elif row.status == "Stale":
		state = "stale"
	elif ev.get("recency"):
		state = "changed_recently"
	else:
		state = "on"
	return {"ok": True, "on": bool(on), "state": state}


def _note_autofill_change(pattern: str, on: bool) -> None:
	"""A Comment on the finding: who turned its auto-fill on or off (the Comment's
	own ``creation`` is when)."""
	user = frappe.session.user
	text = (
		frappe._("Auto-fill turned on by {0}").format(user)
		if on
		else frappe._("Auto-fill turned off by {0}").format(user)
	)
	frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Info",
			"reference_doctype": JLP,
			"reference_name": pattern,
			"comment_email": user,
			"content": text,
		}
	).insert(ignore_permissions=True)


def _for_kind(spec: dict) -> str:
	key = spec["key"]
	if key == "party":
		return spec.get("party") or ""
	if key == "party_group":
		return _GROUP_DOCTYPE.get(spec.get("party"), "")
	if key == "segment":
		return _("Party segment")
	if key.startswith("row:"):
		return " / ".join(frappe.unscrub(p) for p in key[len("row:") :].split("::"))
	if key.startswith("field:"):
		return frappe.unscrub(key[len("field:") :])
	if key == "doctype":
		return _("Document type")
	return _("Company")


def _for_text(spec: dict, ev: dict) -> str:
	antecedent = str(ev.get("antecedent") or "")
	if spec["key"].startswith("const:"):
		return _("Everyone")
	if spec["key"] == "segment":
		return antecedent.partition("=")[2] or antecedent
	return antecedent


def _target_docs(spec: dict) -> str:
	if spec.get("targets") == "*":
		return _("document")
	names = [_(dt) for dt in (spec.get("targets") or spec.get("rows") or {})]
	if not names:
		return _("document")
	return names[0] if len(names) == 1 else _("{0} or {1}").format(", ".join(names[:-1]), names[-1])


def _describe_fill(spec_id: str, spec: dict, ev: dict) -> dict:
	"""Plain-language lines for the admin "Auto-filling" list: where the fill
	applies, how it fills, and what it was learned from."""
	docs = _target_docs(spec)
	value = ev.get("consequent") or ""
	label = _(spec["label"])
	key = spec["key"]
	who = _for_text(spec, ev)
	if key == "party":
		target = _("for {0} {1}").format(_(spec.get("party") or "").lower(), who)
	elif key == "party_group":
		kind = _("a customer") if spec.get("party") == "Customer" else _("a supplier")
		target = _("for {0} in group {1}").format(kind, who)
	elif key == "segment":
		target = _("for a party with {0}").format(who)
	elif key.startswith("row:"):
		target = _("with an item row for {0} {1}").format(_for_kind(spec).lower(), who)
	elif key.startswith("field:"):
		target = _("with {0} {1}").format(_for_kind(spec).lower(), who)
	else:
		target = ""
	if spec.get("value", "") and str(spec.get("value")).startswith("days_after:"):
		value = _("{0} days after the quotation date").format(value)
	elif spec.get("value") in ("route_from", "route_to"):
		source, _sep, dest = str(value).partition(" to ")
		value = source if spec["value"] == "route_from" else dest
	where = f"{docs} {target}".strip()
	if spec["mode"] == "auto":
		applies = _("When anyone creates a {0}, {1} is filled with {2}.").format(where, label, value)
		how = _(
			"Filled in automatically, with a note that says how often it was used. People can change it before saving."
		)
	else:
		applies = _("When anyone creates a {0}, {1} is suggested for {2}.").format(where, value, label)
		how = _("Only suggested, never filled on its own, because it changes the amount or stock.")
	learned = ""
	try:
		from jarvis.learning import registry

		det = registry.get_detector(detector_of(spec_id)) or {}
		k, n = ev.get("k"), ev.get("n_rows") or ev.get("n_units")
		source_dt = _(det.get("doctype") or "documents")
		months = det.get("window_months")
		if k and n and months:
			learned = _("Learned from {0} of {1} past {2} documents in the last {3} months.").format(
				k, n, source_dt, months
			)
		elif k and n:
			learned = _("Learned from {0} of {1} past {2} documents.").format(k, n, source_dt)
	except Exception:
		pass
	return {"applies_to": applies, "how": how, "learned_from": learned}
