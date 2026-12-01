"""Behavioural Learning fills for a document being drafted in Jarvis chat.

Behavioural Learning keeps finding patterns exactly as before (nightly, over the
past 12-24 months, with each detector's own gates). This module USES those
findings at the moment of work: given a draft (doctype + field values) and the
user drafting it, ``compute_fills`` returns the values the findings suggest for
fields the draft left empty.

Each fill is either:
  * ``auto``: filled straight into the draft, shown with a "From pattern" marker
	(payment terms: a wrong value does not change the amount and is easy to
	spot); or
  * ``suggest``: offered, never filled on its own (price list, and later tax
	template and discount: a wrong value changes prices or tax).

Rules (in order):
  * ERP wins: no fill when the ERP master (Customer / Customer Group) already
	has that default, since ERP fills it itself.
  * The user must be able to read the party the finding names, and to create
	the document. "Save as default" is offered only when the user can write the
	master record.
  * Only live findings: Proposed / Approved / Active, plus customer findings an
	admin merely acknowledged (stored as Rejected with ``ACK_NOTE``). Not
	really-rejected, stale, snoozed or superseded rows, not rows an admin turned
	off (``autofill_off``), not while the finding's value is the one users kept
	changing (``autofill_forgotten_value``; a nightly refresh to a new value
	re-enables it), and not when the nightly scan saw recent behaviour move away
	from it (``evidence.recency``, "behavior changed around <date>").
  * A customer-level finding beats a customer-group one for the same field.

No admin approval is needed: the person drafting sees the marked value and
confirms or changes it. Never raises: returns [] on any failure.
"""

from __future__ import annotations

import json

import frappe
from frappe import _

JLP = "Jarvis Learned Pattern"
ACK_NOTE = "Acknowledged - insight only"  # jarvis.chat.learned_api.ACK_NOTE
LIVE_STATUSES = ("Proposed", "Approved", "Active")
STRONG_BANDS = ("High",)

# One entry per detector this module can turn into a fill.
#   doctypes:    {draft doctype: field the finding fills}
#   party:       ("Customer", draft field holding it)
#   antecedent:  "party" (the finding names the customer) or
#                "customer_group" (the finding names the customer's group)
#   master:      ERP defaults that already cover this field, checked in order;
#                the first entry is where "Save as default" writes.
#   mode:        "auto" or "suggest"
#   specificity: higher wins when two findings fill the same field
FILL_SPECS: dict[str, dict] = {
	"sell-customer-payment-terms": {
		"label": "Payment Terms",
		"doctypes": {"Sales Invoice": "payment_terms_template", "Sales Order": "payment_terms_template"},
		"party": ("Customer", "customer"),
		"antecedent": "party",
		"link_doctype": "Payment Terms Template",
		"master": [("Customer", "payment_terms"), ("Customer Group", "payment_terms")],
		"mode": "auto",
		"specificity": 2,
		"unit": "invoices",
	},
	"sell-group-payment-terms": {
		"label": "Payment Terms",
		"doctypes": {"Sales Invoice": "payment_terms_template", "Sales Order": "payment_terms_template"},
		"party": ("Customer", "customer"),
		"antecedent": "customer_group",
		"link_doctype": "Payment Terms Template",
		"master": [("Customer Group", "payment_terms"), ("Customer", "payment_terms")],
		"mode": "auto",
		"specificity": 1,
		"unit": "invoices",
	},
	"sell-customer-price-list": {
		"label": "Price List",
		"doctypes": {"Sales Invoice": "selling_price_list", "Sales Order": "selling_price_list"},
		"party": ("Customer", "customer"),
		"antecedent": "party",
		"link_doctype": "Price List",
		"master": [("Customer", "default_price_list"), ("Customer Group", "default_price_list")],
		# Changes prices: offered, never filled on its own.
		"mode": "suggest",
		"specificity": 2,
		"unit": "invoices",
	},
}


def supported_doctypes() -> set[str]:
	return {dt for spec in FILL_SPECS.values() for dt in spec["doctypes"]}


def enabled() -> bool:
	if frappe.conf.get("jarvis_draft_fills_disabled"):
		return False
	from jarvis.learning import voice_facts

	return voice_facts._flag_on("pattern_autofill_enabled")


# --------------------------------------------------------------------------- #
# public
# --------------------------------------------------------------------------- #
def compute_fills(doctype: str, values: dict | None, user: str | None = None) -> list[dict]:
	"""Fills for the empty fields of a draft of ``doctype`` with ``values``.

	Each fill: ``{field, label, value, mode, pattern, detector_id, level,
	strong, evidence, can_save_default, master}`` where ``master`` is
	``{doctype, name, field}`` (where "Save as default" would write) or None.
	"""
	try:
		return _compute(doctype, values or {}, user or frappe.session.user)
	except Exception:
		frappe.log_error(title="draft fills: compute failed", message=frappe.get_traceback())
		return []


# --------------------------------------------------------------------------- #
# internals
# --------------------------------------------------------------------------- #
def _compute(doctype: str, values: dict, user: str) -> list[dict]:
	if not enabled() or doctype not in supported_doctypes() or not isinstance(values, dict):
		return []
	if not frappe.has_permission(doctype, "create", user=user):
		return []
	company = values.get("company") or _default_company(user)

	best: dict[str, dict] = {}
	party_cache: dict[tuple, dict | None] = {}
	for detector_id, spec in FILL_SPECS.items():
		field = spec["doctypes"].get(doctype)
		if not field or _filled(values.get(field)):
			continue  # the draft already has a value: never overwrite it
		party_doctype, party_field = spec["party"]
		party = values.get(party_field)
		if not isinstance(party, str) or not party:
			continue
		key = (party_doctype, party)
		if key not in party_cache:
			party_cache[key] = _party_row(party_doctype, party, user)
		row = party_cache[key]
		if row is None:
			continue  # party missing or not readable by this user
		if _master_has_default(spec, row):
			continue  # ERP wins
		antecedent = party if spec["antecedent"] == "party" else row.get("customer_group")
		if not antecedent:
			continue
		pattern = _find_pattern(detector_id, antecedent, company)
		if not pattern:
			continue
		value = pattern["consequent"]
		if not frappe.db.exists(spec["link_doctype"], value):
			continue
		fill = _fill(spec, field, pattern, row, party, user)
		current = best.get(field)
		if current is None or spec["specificity"] > current["_specificity"]:
			fill["_specificity"] = spec["specificity"]
			best[field] = fill
	out = []
	for fill in best.values():
		fill.pop("_specificity", None)
		out.append(fill)
	return out


def _filled(value) -> bool:
	return value not in (None, "", [], {})


def _default_company(user: str) -> str | None:
	try:
		return frappe.defaults.get_user_default("Company", user=user) or frappe.db.get_single_value(
			"Global Defaults", "default_company"
		)
	except Exception:
		return None


def _party_row(party_doctype: str, party: str, user: str) -> dict | None:
	if not frappe.db.exists(party_doctype, party):
		return None
	if not frappe.has_permission(party_doctype, "read", doc=party, user=user):
		return None
	row = frappe.db.get_value(
		party_doctype, party, ["name", "customer_group", "payment_terms", "default_price_list"], as_dict=True
	)
	if row and row.get("customer_group"):
		group = frappe.db.get_value(
			"Customer Group", row.customer_group, ["payment_terms", "default_price_list"], as_dict=True
		)
		row["group_defaults"] = group or {}
	else:
		row["group_defaults"] = {}
	return row


def _master_has_default(spec: dict, row: dict) -> bool:
	for master_doctype, master_field in spec["master"]:
		source = row if master_doctype == spec["party"][0] else row.get("group_defaults") or {}
		if source.get(master_field):
			return True
	return False


def _find_pattern(detector_id: str, antecedent: str, company: str | None) -> dict | None:
	"""The live finding of ``detector_id`` naming ``antecedent`` for this company
	(or a company-less one). Looked up by ``pattern_key`` (unique, indexed): the
	pattern engine keys each finding on (detector, antecedent, company)
	(jarvis.learning.executor._pattern_key), so this reads at most two rows
	whatever the table size."""
	from jarvis.learning.executor import _pattern_key

	keys = {_pattern_key(detector_id, antecedent, None)}
	if company:
		keys.add(_pattern_key(detector_id, antecedent, company))
	rows = frappe.get_all(
		JLP,
		filters={
			"pattern_key": ["in", list(keys)],
			"detector_id": detector_id,
			"status": ["in", (*LIVE_STATUSES, "Rejected")],
		},
		fields=[
			"name",
			"status",
			"review_note",
			"company",
			"evidence",
			"strength_band",
			"effective_sensitivity",
			"autofill_off",
			"autofill_forgotten_value",
		],
	)
	match = None
	for r in rows:
		if r.status == "Rejected" and (r.review_note or "") != ACK_NOTE:
			continue  # really rejected by a reviewer
		if r.company and company and r.company != company:
			continue
		if frappe.utils.cint(r.autofill_off):
			continue
		ev = _evidence(r.evidence)
		if str(ev.get("antecedent") or "") != antecedent:
			continue
		consequent = ev.get("consequent")
		if not isinstance(consequent, str) or not consequent:
			continue
		if r.autofill_forgotten_value and r.autofill_forgotten_value == consequent:
			continue  # users kept changing this value: silently forgotten
		if ev.get("recency"):
			continue  # the last 90 days moved away from this value: never fill from memory
		candidate = {
			"name": r.name,
			"consequent": consequent,
			"k": ev.get("k"),
			"n": ev.get("n_rows") or ev.get("n_units"),
			"strong": (r.strength_band or ev.get("band")) in STRONG_BANDS,
			"level": r.effective_sensitivity or "",
			"company": r.company,
		}
		# Prefer the company-specific finding over a company-less one.
		if match is None or (candidate["company"] and not match["company"]):
			match = candidate
	return match


def _evidence(raw) -> dict:
	if isinstance(raw, dict):
		return raw
	try:
		out = json.loads(raw or "{}")
		return out if isinstance(out, dict) else {}
	except Exception:
		return {}


def _fill(spec: dict, field: str, pattern: dict, row: dict, party: str, user: str) -> dict:
	k, n = pattern.get("k"), pattern.get("n")
	evidence = _("{0} of {1} {2}").format(k, n, _(spec["unit"])) if k and n else _("from past documents")
	master_doctype, master_field = spec["master"][0]
	master_name = party if master_doctype == spec["party"][0] else row.get("customer_group")
	can_save = bool(
		master_name and frappe.has_permission(master_doctype, "write", doc=master_name, user=user)
	)
	return {
		"field": field,
		"label": _(spec["label"]),
		"value": pattern["consequent"],
		"mode": spec["mode"],
		"pattern": pattern["name"],
		"detector_id": next(d for d, s in FILL_SPECS.items() if s is spec),
		"level": pattern["level"],
		"strong": pattern["strong"],
		"evidence": evidence,
		"can_save_default": can_save,
		"master": {"doctype": master_doctype, "name": master_name, "field": master_field}
		if master_name
		else None,
	}


# --------------------------------------------------------------------------- #
# the create_doc hook (jarvis.api._run_tool, before the trial run and the seal)
# --------------------------------------------------------------------------- #
def apply_to_create(
	args: dict,
	conversation: str | None,
	user: str | None = None,
	only_fields: set[str] | None = None,
) -> tuple[dict, list, list]:
	"""For a proposed ``create_doc``: return ``(args, filled, suggested)``.

	``args`` is a NEW dict whose ``values`` carry the ``auto`` fills (the caller's
	dict is left untouched), so the trial run validates them, the seal covers
	them and Confirm writes them. ``filled`` / ``suggested`` are the card's
	marker lists. ``only_fields`` (the in-chat draft's Create) limits the ``auto``
	fills to the fields the draft showed and the user kept: a field the user
	cleared or turned off is never filled again. Skipped in machine flows (File Box, macro and agent runs: there
	the printed / scripted values win and nobody is asked). Never raises: on any
	failure the call is returned unchanged with no fills."""
	try:
		if not isinstance(args, dict) or not isinstance(args.get("values"), dict):
			return args, [], []
		doctype = args.get("doctype")
		if doctype not in supported_doctypes() or _machine_conversation(conversation):
			return args, [], []
		fills = compute_fills(doctype, args["values"], user)
		if not fills:
			return args, [], []
		auto = [f for f in fills if f["mode"] == "auto"]
		if only_fields is not None:
			auto = [f for f in auto if f["field"] in only_fields]
		suggested = [f for f in fills if f["mode"] == "suggest"]
		if auto:
			values = dict(args["values"])
			for f in auto:
				values[f["field"]] = f["value"]
			args = {**args, "values": values}
		return args, [_marker(f) for f in auto], [_marker(f) for f in suggested]
	except Exception:
		frappe.log_error(title="draft fills: apply failed", message=frappe.get_traceback())
		return args, [], []


def _marker(fill: dict) -> dict:
	"""What the card carries for one fill (sealed with it)."""
	return {
		"field": fill["field"],
		"label": fill["label"],
		"value": fill["value"],
		"evidence": fill["evidence"],
		"pattern": fill["pattern"],
		"strong": bool(fill["strong"]),
		"can_save_default": bool(fill["can_save_default"]),
		"master": fill["master"],
	}


def _machine_conversation(conversation: str | None) -> bool:
	if not conversation:
		return False
	if frappe.utils.cint(frappe.db.get_value("Jarvis Conversation", conversation, "file_box")):
		return True
	return bool(
		frappe.db.exists("Jarvis Macro Run", {"conversation": conversation})
		or frappe.db.exists("Jarvis Agent Run", {"conversation": conversation})
	)


# --------------------------------------------------------------------------- #
# "Save as default" (the marker's button)
# --------------------------------------------------------------------------- #
def save_default(pattern: str, user: str | None = None) -> dict:
	"""Write the finding's value into the ERP master default it maps to, as
	``user`` (Frappe permission checks apply). Everything is re-derived on the
	server from the finding, never taken from the client: which master, which
	field, which value. Refused when the finding is not live / not fillable, the
	user cannot edit the master, or the master already has a default (ERP wins:
	never overwrite one)."""
	user = user or frappe.session.user
	row = frappe.db.get_value(
		JLP,
		pattern,
		["detector_id", "status", "review_note", "evidence", "autofill_off"],
		as_dict=True,
	)
	spec = FILL_SPECS.get(row.detector_id) if row else None
	if not row or not spec:
		frappe.throw(frappe._("This pattern cannot set a default."))
	live = row.status in LIVE_STATUSES or (row.status == "Rejected" and (row.review_note or "") == ACK_NOTE)
	if not live or frappe.utils.cint(row.autofill_off):
		frappe.throw(frappe._("This pattern is no longer in use."))
	ev = _evidence(row.evidence)
	antecedent, value = ev.get("antecedent"), ev.get("consequent")
	if not antecedent or not value or not frappe.db.exists(spec["link_doctype"], value):
		frappe.throw(frappe._("This pattern has no usable value."))
	master_doctype, master_field = spec["master"][0]
	# The finding names the master record directly: the customer, or the group.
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
# A document saved through Jarvis is matched to the user's open fills for the
# same party made within this window (the card was confirmed, or edited then
# created). A document saved anywhere else (the ERPNext form) settles nothing:
# its fills just expire, so an unrelated invoice can never "change" a pattern.
MATCH_WINDOW_HOURS = 6
# Changes that make a pattern's value forgotten: weak patterns at once, strong
# ones on the second change.
CHANGES_TO_FORGET = {False: 1, True: 2}


def record_uses(
	doctype: str, values: dict, filled: list, conversation: str | None, user: str | None = None
) -> None:
	"""One ``Jarvis Pattern Use`` row per auto-filled value on a parked card.
	Best-effort: never raises."""
	try:
		user = user or frappe.session.user
		party_field = _party_field(doctype)
		party = (values or {}).get(party_field) if party_field else None
		for f in filled or []:
			frappe.get_doc(
				{
					"doctype": USE,
					"user": user,
					"pattern": f["pattern"],
					"ref_doctype": doctype,
					"party": party,
					"field": f["field"],
					"filled_value": f["value"],
					"strong": 1 if f.get("strong") else 0,
					"outcome": "Pending",
					"conversation": conversation or None,
				}
			).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(title="draft fills: record uses failed", message=frappe.get_traceback())


def _party_field(doctype: str) -> str | None:
	for spec in FILL_SPECS.values():
		if doctype in spec["doctypes"]:
			return spec["party"][1]
	return None


def on_document_created(doc, method=None) -> None:
	"""doc_events ``after_insert`` for the fillable doctypes: settle the user's open
	fills for this party when Jarvis made the document (``flags.jarvis_created``,
	set by jarvis.tools.create_doc). The same value -> Kept; anything else ->
	Changed, which may silently forget the pattern. Never raises into the save."""
	if not (getattr(doc, "flags", None) or {}).get("jarvis_created"):
		return
	try:
		_settle(doc)
	except Exception:
		frappe.log_error(title="draft fills: settle failed", message=frappe.get_traceback())


def _settle(doc) -> None:
	party_field = _party_field(doc.doctype)
	party = doc.get(party_field) if party_field else None
	if not party:
		return
	since = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-MATCH_WINDOW_HOURS)
	rows = frappe.get_all(
		USE,
		filters={
			"user": doc.owner,
			"ref_doctype": doc.doctype,
			"party": party,
			"outcome": "Pending",
			"creation": [">=", since],
		},
		fields=["name", "pattern", "field", "filled_value", "strong"],
		order_by="creation desc",
	)
	seen: set[str] = set()
	for r in rows:
		if r.field in seen:
			# An older card for the same field: superseded by the newer one.
			frappe.db.set_value(USE, r.name, "outcome", "Expired", update_modified=False)
			continue
		seen.add(r.field)
		final = doc.get(r.field)
		final = "" if final is None else str(final)
		outcome = "Kept" if final == r.filled_value else "Changed"
		frappe.db.set_value(
			USE,
			r.name,
			{"outcome": outcome, "final_value": final, "document": doc.name},
			update_modified=False,
		)
		if outcome == "Changed":
			_maybe_forget(r.pattern, r.filled_value, bool(frappe.utils.cint(r.strong)))


def _maybe_forget(pattern: str, value: str, strong: bool) -> bool:
	"""Silently stop filling ``value`` from ``pattern`` once enough saved documents
	changed it. Does not touch the finding's status (the nightly scan keeps
	refreshing it; a move to a different value re-enables filling). Returns True
	when it forgot."""
	changes = frappe.db.count(USE, {"pattern": pattern, "filled_value": value, "outcome": "Changed"})
	if changes < CHANGES_TO_FORGET[strong]:
		return False
	current = _evidence(frappe.db.get_value(JLP, pattern, "evidence")).get("consequent")
	if current != value:
		return False  # the finding already moved on
	frappe.db.set_value(JLP, pattern, "autofill_forgotten_value", value, update_modified=False)
	return True


def daily_housekeeping() -> None:
	"""Close fills whose card was never confirmed (no effect on the pattern)."""
	try:
		cutoff = frappe.utils.add_days(frappe.utils.now_datetime(), -1)
		frappe.db.sql(
			"update `tabJarvis Pattern Use` set outcome='Expired' where outcome='Pending' and creation < %s",
			(cutoff,),
		)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- scheduler batch
	except Exception:
		frappe.log_error(title="draft fills: housekeeping failed", message=frappe.get_traceback())


# --------------------------------------------------------------------------- #
# admin view: what is auto-filling, and the on/off switch
# --------------------------------------------------------------------------- #
def autofill_overview() -> list[dict]:
	"""Every finding of a fillable detector that is (or could be) used for fills,
	with its use counts. For the reviewers' "Auto-filling" list."""
	rows = frappe.get_all(
		JLP,
		filters={"detector_id": ["in", list(FILL_SPECS)], "status": ["in", (*LIVE_STATUSES, "Rejected")]},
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
	counts: dict[tuple, int] = {}
	for c in frappe.db.sql(
		"select pattern, outcome, count(*) from `tabJarvis Pattern Use` group by pattern, outcome"
	):
		counts[(c[0], c[1])] = c[2]
	out = []
	for r in rows:
		if r.status == "Rejected" and (r.review_note or "") != ACK_NOTE:
			continue
		spec = FILL_SPECS[r.detector_id]
		ev = _evidence(r.evidence)
		value = ev.get("consequent") or ""
		if frappe.utils.cint(r.autofill_off):
			state = "off"
		elif r.autofill_forgotten_value and r.autofill_forgotten_value == value:
			state = "forgotten"
		elif ev.get("recency"):
			state = "changed_recently"
		else:
			state = "on"
		kept, changed = counts.get((r.name, "Kept"), 0), counts.get((r.name, "Changed"), 0)
		out.append(
			{
				**_describe_fill(r.detector_id, spec, ev),
				"name": r.name,
				"for": ev.get("antecedent") or "",
				"for_kind": "Customer Group" if spec["antecedent"] == "customer_group" else spec["party"][0],
				"field": spec["label"],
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


def set_autofill(pattern: str, on: bool) -> dict:
	"""Turn a pattern's auto-fill off, or back on. On also clears a silent
	forget, so the pattern fills its current value again."""
	if (
		not frappe.db.exists(JLP, pattern)
		or frappe.db.get_value(JLP, pattern, "detector_id") not in FILL_SPECS
	):
		frappe.throw(frappe._("This pattern does not auto-fill."))
	fields = {"autofill_off": 0 if on else 1}
	if on:
		fields["autofill_forgotten_value"] = None
	frappe.db.set_value(JLP, pattern, fields, update_modified=False)
	return {"ok": True, "on": bool(on)}


def _describe_fill(detector_id: str, spec: dict, ev: dict) -> dict:
	"""Plain-language lines for the admin "Auto-filling" list: where the fill
	applies, how it fills, and what it was learned from."""
	who = ev.get("antecedent") or ""
	docs = _(" or ").join(_(dt) for dt in spec["doctypes"])
	value = ev.get("consequent") or ""
	label = _(spec["label"])
	if spec["antecedent"] == "customer_group":
		target = _("a customer in group {0}").format(who)
	else:
		target = _("customer {0}").format(who)
	if spec["mode"] == "auto":
		applies = _("When anyone creates a {0} for {1}, {2} is filled with {3}.").format(
			docs, target, label, value
		)
		how = _('Filled in automatically and marked "From pattern". People can change it before saving.')
	else:
		applies = _("When anyone creates a {0} for {1}, {2} is suggested for {3}.").format(
			docs, target, value, label
		)
		how = _("Only suggested, never filled on its own, because it changes prices.")
	learned = ""
	try:
		from jarvis.learning import registry

		det = registry.get_detector(detector_id) or {}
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
