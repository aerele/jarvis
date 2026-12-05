"""Dry-run a document create: full ERP pipeline, nothing persisted.

Runs the same ``doc.insert()`` as create_doc inside the preview sandbox and
rolls back, returning the resolved header, what the server filled, and which
integrity fields stayed empty - so the agent reviews master-data gaps (e.g. a
supplier with no linked Address) BEFORE creating.
"""

import frappe

from jarvis import _failure_kind
from jarvis.exceptions import PreviewSandboxLost
from jarvis.tools._preview_sandbox import preview_sandbox
from jarvis.tools._write_risk import check
from jarvis.tools.create_doc import _validate_create_args, build_doc, is_comment

# Header fieldtypes worth echoing back (child tables + layout/HTML excluded).
_HEADER_TYPES = {
	"Data",
	"Link",
	"Dynamic Link",
	"Select",
	"Autocomplete",
	"Date",
	"Datetime",
	"Time",
	"Currency",
	"Float",
	"Int",
	"Check",
	"Percent",
	"Small Text",
}

# Exact allow-list of writable integrity fields. Substring matching swept in
# read-only mirrors (contact_display/_mobile/_email), turning one missing
# contact link into four reported gaps.
_INTEGRITY_FIELDS = {
	"supplier_address",
	"customer_address",
	"company_address",
	"shipping_address",
	"shipping_address_name",
	"dispatch_address",
	"billing_address",
	"contact_person",
	"payment_terms_template",
	"due_date",
	"place_of_supply",
	"tax_category",
	"taxes_and_charges",
}

# Doctypes whose preview also reports possible duplicates: the party field and,
# where the doctype has one, the supplier's own bill number. Add a doctype here
# to extend the check.
_DUPLICATE_CHECK = {
	"Purchase Invoice": {"party": "supplier", "bill_no": "bill_no"},
	"Sales Invoice": {"party": "customer", "bill_no": None},
}
_MAX_DUPLICATES = 5

_TOTAL_FIELDS = ("net_total", "total_taxes_and_charges", "grand_total", "rounded_total")


def _norm(v):
	# The insert pipeline writes 0 where a bare new_doc holds None; that
	# difference is not "the server filled this field".
	return 0 if v in (None, 0, 0.0, False) else v


def preview_doc(doctype: str, values: dict) -> dict:
	"""Validate + resolve a would-be document without creating it.

	Same guards, values shape and field type check as ``create_doc``: a value
	the check refuses raises naming the field, as it would on the create. Returns
	``{valid, resolved, server_filled, empty_fields, items_count, totals}``; a
	document its own validation rejects returns ``{valid: false, error}`` instead
	of raising. Use before ``create_doc`` on consequential documents (invoices,
	orders). This checks draft-save validation, not submit-only conditions. Use
	preview_landed_cost_voucher for source-backed LCV allocation reconciliation.
	"""
	# A structure change is refused before any dry run (round 2): it is set up in
	# Desk, and its trial would only reach Frappe's implicit-commit refusal.
	check("create_doc", {"doctype": doctype, "values": values})
	_validate_create_args(doctype, values)

	if is_comment(doctype):
		# Nothing to insert: a comment is made through the record's own read permission.
		return {
			"valid": True,
			"resolved": {k: v for k, v in values.items() if k != "comment_type"},
			"server_filled": [],
			"empty_fields": [],
			"items_count": None,
			"totals": {},
			"note": "dry run only - nothing was persisted; use create_doc to add the comment.",
		}

	doc = build_doc(doctype, values)  # same type check + numeric cast as create_doc

	try:
		with preview_sandbox():
			source_tax = None
			if doctype == "Landed Cost Voucher":
				from jarvis.tools._lcv_source_tax import gate_lcv

				source_tax = gate_lcv(doc)
			doc.insert()
	except PreviewSandboxLost:
		# Not "this document is invalid": the dry run could not be undone
		# cleanly. Propagates to the tool-layer refusal.
		raise
	except Exception as e:
		if _failure_kind.too_slow(e):
			# Not "this document is invalid" either: the dry run was cut at the
			# statement time limit (#707 B3).
			raise
		frappe.clear_messages()
		from jarvis.tools._lcv_source_tax import LCVSourceTaxNeedsInput

		if isinstance(e, LCVSourceTaxNeedsInput):
			return {"valid": False, **e.assessment}
		return {"valid": False, "error": _error_text(e)}
	# Outside the try: a summarization bug must never mislabel a document
	# that validated cleanly. The in-memory doc survives the rollback.
	result = _summarize(doc, values)
	if source_tax is not None:
		result["source_tax"] = source_tax
	return result


def _summarize(doc, caller_values: dict) -> dict:
	# server_filled = differs from a bare new_doc, so zero-defaults don't
	# masquerade as auto-fill.
	baseline = frappe.new_doc(doc.doctype)
	has_permlevel_read = doc.get_permlevel_access("read")
	resolved: dict = {}
	server_filled: list[str] = []
	empty_fields: list[str] = []
	for df in doc.meta.fields:
		if df.fieldtype not in _HEADER_TYPES:
			continue
		if df.permlevel and df.permlevel not in has_permlevel_read:
			# Caller can't read this field at its permlevel - never echo its
			# value (caller-supplied or server/hook-computed) back to them.
			continue
		name = df.fieldname
		val = doc.get(name)
		if val in (None, ""):
			if name in _INTEGRITY_FIELDS and not df.read_only:
				empty_fields.append(name)
			continue
		if name in _TOTAL_FIELDS or name.startswith("base_"):
			continue  # totals live in `totals`; base_* mirrors add no signal
		if name in caller_values:
			resolved[name] = val
		elif _norm(val) != _norm(baseline.get(name)):
			resolved[name] = val
			server_filled.append(name)
	# Same permlevel guard as the header loop above: a tenant can customize
	# any of these totals to permlevel>0, and its server-computed value must
	# not leak to a caller who can't read that permlevel.
	allowed_permlevels = (0, *has_permlevel_read)
	totals = {
		f: doc.get(f)
		for f in _TOTAL_FIELDS
		if doc.meta.has_field(f)
		and doc.get(f) is not None
		and doc.meta.get_field(f).permlevel in allowed_permlevels
	}
	out = {
		"valid": True,
		"resolved": resolved,
		"server_filled": sorted(server_filled),
		"empty_fields": empty_fields,
		"items_count": len(doc.get("items") or []) if doc.meta.has_field("items") else None,
		"totals": totals,
		"note": (
			"dry run only - nothing was persisted or queued; use create_doc "
			"to create. Side effects fired directly inside hooks (inline "
			"HTTP calls) are not sandboxed."
		),
	}
	if doc.doctype in _DUPLICATE_CHECK:
		# Key present (even as []) only where the check ran: a missing key means
		# "not checked", an empty list means "none found". A user who may create
		# but not read the doctype gets no key rather than a failed preview.
		try:
			out["possible_duplicates"] = _possible_duplicates(doc, caller_values)
		except frappe.PermissionError:
			pass
	return out


def _possible_duplicates(doc, caller_values: dict) -> list[dict]:
	"""Existing invoices (drafts and submitted, not cancelled) for the same party
	and company that match on posting date + grand total, or on bill number.
	Permission-checked, at most two indexed queries, capped at 5."""
	cfg = _DUPLICATE_CHECK[doc.doctype]
	base = {
		cfg["party"]: doc.get(cfg["party"]),
		"company": doc.company,
		"docstatus": ["<", 2],
	}
	if not base[cfg["party"]] or not base["company"]:
		return []
	fields = ["name", "posting_date", "grand_total", "docstatus", "status"]
	if cfg["bill_no"]:
		fields.append(cfg["bill_no"])
	# The caller's date wins: without set_posting_time the insert pipeline
	# overwrites posting_date with today, hiding the invoice date they meant.
	posting_date = caller_values.get("posting_date") or doc.posting_date
	queries = [{"posting_date": posting_date, "grand_total": doc.grand_total}]
	if cfg["bill_no"] and doc.get(cfg["bill_no"]):
		queries.append({cfg["bill_no"]: doc.get(cfg["bill_no"])})
	found: dict[str, dict] = {}
	for extra in queries:
		for row in frappe.get_list(
			doc.doctype,
			filters={**base, **extra},
			fields=fields,
			order_by="posting_date desc",
			limit_page_length=_MAX_DUPLICATES,
		):
			found.setdefault(row["name"], row)
	return list(found.values())[:_MAX_DUPLICATES]


def _error_text(e: Exception) -> str:
	from frappe.utils import strip_html_tags

	msg = str(e) or type(e).__name__
	try:
		return strip_html_tags(msg)
	except Exception:
		return msg
