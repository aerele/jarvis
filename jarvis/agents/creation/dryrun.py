"""Light dry run before creation (gate G11, plan sec 15, build spec B10).

For each work part the agent will PREPARE, rehearse its fixed nodes (read, match, check, the
draft it would prepare) on the person's own last 1-3 real records of that DocType, AS the person,
writing nothing. She sees each node's result in plain words and the draft next to her real record,
then marks the part right or wrong. A purpose card made from data (not model text) says what the
agent will do, never do, ask before, and who approves. Deterministic: no model call here."""

import json

import frappe
from frappe import _
from frappe.utils import cint, fmt_money

from jarvis.agents.creation import engine

MAX_CASES = 3
VERDICTS = ("right", "wrong", "")
PARTY_FIELDS = ("supplier", "customer", "party")
VALUE_FIELDS = ("grand_total", "paid_amount", "total_debit", "deposit", "withdrawal")
DATE_FIELDS = ("posting_date", "transaction_date", "date")
DUPLICATE_KEYS = {"Purchase Invoice": ("supplier", "bill_no"), "Sales Invoice": ("customer", "po_no")}
PARTY_DOCTYPE = {"supplier": "Supplier", "customer": "Customer"}


def run(name: str) -> dict:
	"""Rehearse every preparing part of the setup. Keeps earlier verdicts of unchanged cases."""
	doc = engine.load(name)
	user = doc.owner_user
	before = (engine._json(doc.dry_run_json).get("parts")) or {}
	out = {}
	for part in engine.included_parts(doc):
		if not any(t.agent_may == "prepare" for t in part.transitions):
			continue
		out[part.name] = _rehearse(part, user, before.get(part.name) or {})
	result = {"parts": out, "purpose": purpose_card(doc)}
	doc.dry_run_json = json.dumps(result, default=str)
	engine._advance(doc, 6)
	doc.save()
	return {**engine.view(name), "dry_run": result}


def mark(name: str, work_part: str, verdict: str) -> dict:
	"""She marks one rehearsed part right or wrong ("" clears)."""
	if verdict not in VERDICTS:
		frappe.throw(_("Mark it right or wrong."))
	doc = engine.load(name)
	data = engine._json(doc.dry_run_json)
	part = (data.get("parts") or {}).get(work_part)
	if not part:
		frappe.throw(_("Run the dry run for this work part first."))
	if not part.get("rehearsable"):
		frappe.throw(_("This work part could not be rehearsed, so it cannot be marked."))
	part["verdict"] = verdict
	doc.dry_run_json = json.dumps(data, default=str)
	doc.save()
	return engine.view(name)


def purpose_card(doc) -> dict:
	"""What the agent will do, never do, ask before, and who approves: from the setup's data."""
	answers = engine._json(doc.answers_json)
	will, asks, approvers = [], [], []
	for part in engine.included_parts(doc):
		for t in part.transitions:
			if t.agent_may == "prepare":
				will.append(_("{0}: prepare {1}").format(part.title, t.action))
			elif t.agent_may == "ask":
				asks.append(_("{0}: {1}").format(part.title, t.action))
			if t.agent_may != "never" and t.approver and t.approver not in approvers:
				approvers.append(t.approver)
	never = list(answers.get("never") or []) + [_("Submit, pay, post or file anything without your approval")]
	return {"will": will, "never": never, "asks_before": asks, "approvers": approvers}


def _rehearse(part, user: str, before: dict) -> dict:
	recent = (engine._json(part.evidence_json).get("recent") or [])[:MAX_CASES]
	if not recent:
		return {
			"title": part.title,
			"rehearsable": False,
			"words": _("No recent records of yours to rehearse on, so this part helps in chat only."),
			"cases": [],
			"verdict": "",
		}
	cases = [_case(part.doctype_name, rec, user) for rec in recent]
	cases = [c for c in cases if c]
	same = [c["record"] for c in cases] == [c.get("record") for c in before.get("cases") or []]
	return {
		"title": part.title,
		"rehearsable": bool(cases),
		"words": "" if cases else _("Your recent records could not be read, so this part helps in chat only."),
		"cases": cases,
		"verdict": before.get("verdict", "") if same else "",
	}


def _case(doctype: str, record: str, user: str) -> dict | None:
	"""One rehearsal on her real record, read as her. ``None`` when she cannot read it."""
	meta = frappe.get_meta(doctype)
	party_field = next((f for f in PARTY_FIELDS if meta.has_field(f)), None)
	value_field = next((f for f in VALUE_FIELDS if meta.has_field(f)), None)
	date_field = next((f for f in DATE_FIELDS if meta.has_field(f)), None)
	dup = DUPLICATE_KEYS.get(doctype)
	fields = ["name", "docstatus", *(f for f in (party_field, value_field, date_field) if f)]
	if dup and meta.has_field(dup[1]):
		fields.append(dup[1])
	if meta.has_field("currency"):
		fields.append("currency")
	rows = frappe.get_list(doctype, filters={"name": record}, fields=list(dict.fromkeys(fields)), limit=1)
	if not rows:
		return None
	r = rows[0]
	party = r.get(party_field) if party_field else None
	nodes = [{"node": "READ", "ok": True, "words": _("Read your {0} {1}.").format(_(doctype), r.name)}]
	nodes.append(_match_node(party_field, party))
	nodes.append(_duplicate_node(doctype, dup, r))
	draft = {
		"party": party or "",
		"amount": _money(r.get(value_field), r.get("currency")) if value_field else "",
		"date": str(r.get(date_field) or "") if date_field else "",
	}
	nodes.append(
		{
			"node": "CREATE",
			"ok": True,
			"words": _("Would prepare a draft {0}{1}. Nothing is saved.").format(
				_(doctype), _(" for {0}").format(party) if party else ""
			),
		}
	)
	nodes.append({"node": "NOTIFY", "ok": True, "words": _("Would tell you it is ready for your OK.")})
	return {
		"record": r.name,
		"nodes": nodes,
		"draft": draft,
		"yours": {**draft, "record": r.name, "submitted": cint(r.docstatus) == 1},
	}


def _match_node(party_field: str | None, party: str | None) -> dict:
	if not party_field:
		return {"node": "MATCH", "ok": True, "words": _("No party to match on this document.")}
	doctype = PARTY_DOCTYPE.get(party_field)
	found = bool(party) and (not doctype or bool(frappe.get_list(doctype, filters={"name": party}, limit=1)))
	if found:
		return {"node": "MATCH", "ok": True, "words": _("Found {0} in your ERP.").format(party)}
	return {"node": "MATCH", "ok": False, "words": _("Could not find the party: I would ask you.")}


def _duplicate_node(doctype: str, dup, r) -> dict:
	if not dup or not r.get(dup[1]):
		return {"node": "CHECK", "ok": True, "words": _("No duplicate rule for this document.")}
	others = frappe.get_list(
		doctype,
		filters={dup[0]: r.get(dup[0]), dup[1]: r.get(dup[1]), "name": ("!=", r.name), "docstatus": ("<", 2)},
		limit=1,
	)
	if others:
		return {"node": "CHECK", "ok": False, "words": _("Same number already used on {0}: I would stop and tell you.").format(others[0].name)}
	return {"node": "CHECK", "ok": True, "words": _("Number {0} is not used twice.").format(r.get(dup[1]))}


def _money(value, currency) -> str:
	return fmt_money(value or 0, currency=currency)
