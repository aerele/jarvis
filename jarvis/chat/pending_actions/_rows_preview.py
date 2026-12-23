"""One card for many records: what a row will be once it is saved, for the side preview.

The card itself holds the call's arguments, so an invoice row has no tax and no total. The cheap
ways to work those out disagree with the save (``calculate_taxes_and_totals`` alone gives 0 when the
call left the rates out; ``set_taxes`` adds a default tax the insert does not), so each asked row is
saved in the preview sandbox and rolled back: the same trial a card is parked behind, about 0.1 s a
row. The answer is kept for a few minutes, so going back to a row does not try it again.

Read only. The values come from the SEALED call, never from the client. A row that is made, left out
or part of a live run is not tried, nor is a sensitive one: a made row is read back as it was saved,
the others are drawn from the call alone."""

from __future__ import annotations

import frappe
from frappe.utils import cstr, flt, fmt_money

from jarvis.chat.pending_actions import _seal
from jarvis.chat.pending_actions._rows import (
	_BAD_ROWS,
	CREATED,
	REMOVED,
	_indexes,
	is_rowwise,
	load,
	run_of,
)
from jarvis.chat.pending_actions._store import PENDING

# Rows one call tries: each trial holds its series lock only for itself.
MAX_ROWS = 5
CACHE_S = 600
_ERROR_CAP = 240


def _key(name: str, index: int) -> str:
	return f"jarvis-row-preview:{name}:{index}"


def _may_try(row, approver: str) -> bool:
	"""The checks Create makes before a row (``_rows._still_allowed``), read only: a closed card, an
	armed chat, a changed identity or paused agents never run a trial."""
	from jarvis.chat.agent_closure import confirmation_is_current
	from jarvis.chat.pending_actions._execute import _agents_paused, _preflight, _write_agent

	if not confirmation_is_current(row) or _preflight(row, approver, None):
		return False
	return not (_write_agent(row) and _agents_paused())


def preview(row, rows, approver: str) -> dict | None:
	"""``{"<index>": view}`` for the asked rows of a pending card, or None for bad row numbers.
	The caller has checked who asks."""
	wanted = _indexes(row, rows)
	if not wanted or len(wanted) > MAX_ROWS:
		return None
	docs = (_seal.unseal_call(row).get("args") or {}).get("docs") or []
	state = load(row)
	live = row.status != PENDING or bool(run_of(row, state)) or not _may_try(row, approver)
	out = {}
	for index in wanted:
		hit = frappe.cache.get_value(_key(row.name, index))
		if not hit:
			entry = state["rows"].get(str(index)) or {}
			saved = _saved(entry, approver) if entry.get("s") == CREATED else None
			done = entry.get("s") in (CREATED, REMOVED)
			hit = _view(row, docs[index], try_it=not (live or done), saved=saved)
			if hit["checked"]:
				frappe.cache.set_value(_key(row.name, index), hit, expires_in_sec=CACHE_S)
		out[str(index)] = hit
	return out


def _view(row, item: dict, *, try_it: bool, saved: dict | None = None) -> dict:
	from jarvis.chat import confirm_card

	args = {"doctype": item.get("doctype"), "values": item.get("values") or {}}
	would, error = _trial(row, args) if try_it else (saved, "")
	card = confirm_card._visible_all(confirm_card._create_card(args, would, draft=True))
	tables = card.get("tables") or []
	# the posting date row is the server's, not one of the call's values
	shown = sum(1 for r in card["rows"] if r["label"] in _labels(args))
	more = max(0, len(args["values"]) - shown - len(tables))
	totals = []
	if would:
		_money_cells(args["doctype"], tables, card, would)
		totals = _totals(args["doctype"], would)
		if len(totals) > 1:  # the tax rows are the lines above the grand total
			tables = [t for t in tables if "tax_amount" not in t["fieldnames"]]
	tables = [_said_columns(t, args) for t in tables]
	return {
		"doctype": args["doctype"],
		"fields": [{"label": r["label"], "value": r["value"]} for r in card["rows"]],
		"more": more,
		"tables": tables,
		"totals": totals,
		"total": totals[-1]["value"] if totals else "",
		"error": error,
		"checked": bool(would),
	}


def _saved(entry: dict, user: str) -> dict | None:
	"""A made row as it was saved, permission filtered; None when it is gone or not this person's to read."""
	doctype, name = entry.get("doctype"), entry.get("name")
	if not doctype or not name or not frappe.db.exists(doctype, name):
		return None
	doc = frappe.get_cached_doc(doctype, name)
	if not doc.has_permission("read", user=user):
		return None
	doc = frappe.get_doc(doc.as_dict())  # a copy: the filter below must not touch the cached document
	doc.apply_fieldlevel_read_permissions()
	return doc.as_dict()


def _labels(args: dict) -> set:
	meta = frappe.get_meta(args["doctype"])
	return {(df.label if (df := meta.get_field(f)) and df.label else f) for f in args["values"]}


def _said_columns(table: dict, args: dict) -> dict:
	"""The columns the call filled, plus the money the save worked out. A listed column ERPNext
	filled by itself (the default warehouse) only pushes the amounts out of the panel."""
	said = set()
	for rows in args["values"].values():
		if isinstance(rows, list):
			said.update(k for r in rows if isinstance(r, dict) for k in r)
	keep = [
		k
		for k, f in enumerate(table["fieldnames"])
		if (f in said or table["fieldtypes"][k] == "Currency") and any(r["cells"][k] for r in table["rows"])
	]
	out = {**table, "rows": [{"cells": [r["cells"][k] for k in keep]} for r in table["rows"]]}
	for key in ("columns", "fieldnames", "fieldtypes"):
		if key in table:
			out[key] = [table[key][k] for k in keep]
	return out


def _trial(row, args: dict) -> tuple[dict | None, str]:
	"""The record as a save would leave it (permission filtered), or None and why it would fail."""
	from jarvis import agent_audit, api
	from jarvis._session import impersonate
	from jarvis.chat.pending_actions._execute import _write_agent
	from jarvis.exceptions import JarvisError, PreviewSandboxLost, WriteRefusedError
	from jarvis.tools import _write_risk

	try:
		with agent_audit.agent_scope(_write_agent(row)), impersonate(row.exec_user):
			would = api._run_preview("create_doc", args)["would"]
		return (would, "") if isinstance(would, dict) else (None, "")
	except PreviewSandboxLost:
		raise  # not undone cleanly: fail the request so nothing is committed
	except WriteRefusedError:
		return None, ""  # a sensitive record is approved from its card, never tried here
	except (JarvisError, frappe.PermissionError, frappe.ValidationError, frappe.DuplicateEntryError) as e:
		if _write_risk.is_implicit_commit(e):
			return None, ""
		text = " ".join(frappe.utils.strip_html(cstr(e)).split())
		return None, text[:_ERROR_CAP] or "This record could not be checked."
	finally:
		frappe.clear_messages()


def _currency(df, would: dict) -> str | None:
	"""The currency of one money field: the record's own for a field that follows ``currency``,
	else its company's."""
	if (df.options or "") in ("currency", "party_account_currency") and would.get(df.options):
		return would[df.options]
	company = would.get("company")
	return (frappe.get_cached_value("Company", company, "default_currency") if company else None) or None


def _money(df, value, would: dict) -> str:
	text = fmt_money(flt(value), currency=_currency(df, would))
	return " ".join(text.split())


def _money_cells(doctype: str, tables: list, card: dict, would: dict) -> None:
	"""Money in a table row is in the RECORD's currency; the row alone does not name it."""
	meta = frappe.get_meta(doctype)
	by_label = {(df.label or df.fieldname): df for df in meta.get_table_fields()}
	for table in tables:
		parent = by_label.get(table.get("label"))
		rows = would.get(parent.fieldname) if parent else None
		if not isinstance(rows, list) or len(rows) != table.get("count"):
			continue
		child = frappe.get_meta(parent.options)
		for k, fieldname in enumerate(table["fieldnames"]):
			df = child.get_field(fieldname)
			if not df or df.fieldtype != "Currency":
				continue
			for shown, made in zip(table["rows"], rows, strict=False):
				if made.get(fieldname) is not None:
					shown["cells"][k] = _money(df, made[fieldname], would)


def _totals(doctype: str, would: dict) -> list[dict]:
	"""Net total, each tax, grand total, as the save works them out. Empty for a record
	ERPNext does not total, or whose total this person may not read."""
	meta = frappe.get_meta(doctype)
	grand = meta.get_field("grand_total")
	if not grand or would.get("grand_total") is None:
		return []
	out = []
	net = meta.get_field("net_total")
	taxes = [t for t in would.get("taxes") or [] if isinstance(t, dict) and flt(t.get("tax_amount"))]
	if net and would.get("net_total") is not None and taxes:
		out.append({"label": net.label, "value": _money(net, would["net_total"], would)})
	for tax in taxes:
		label = frappe.utils.strip_html(cstr(tax.get("description") or tax.get("account_head") or ""))
		out.append({"label": label[:60], "value": _money(net or grand, tax["tax_amount"], would)})
	out.append({"label": grand.label, "value": _money(grand, would["grand_total"], would)})
	return out


# ---- the columns of a card whose records ERPNext totals (invoices, orders, quotations) ------------
_PARTY = ("customer", "supplier", "party_name")
_DATES = ("due_date", "delivery_date", "schedule_date", "valid_till", "posting_date", "transaction_date")


def add_summary(card: dict, docs: list) -> None:
	"""Name the columns of a totalled card: who it is for, how many lines, the date, the total (the
	screen fills the total in from ``preview``). Every other card keeps its first fields."""
	types = {d.get("doctype") for d in docs if isinstance(d, dict)}
	if len(types) != 1 or len(docs) != len(card["records"]):
		return
	from jarvis.chat import confirm_card

	meta = confirm_card._meta(types.pop())
	grand = meta.get_field("grand_total") if meta else None
	if not grand:
		return  # not totalled, or a DocType that does not exist: the card is drawn as before
	values = [d.get("values") if isinstance(d.get("values"), dict) else {} for d in docs]

	def pick(names):
		return next((f for f in names if meta.get_field(f) and any(v.get(f) for v in values)), None)

	party = pick(_PARTY)
	lines = pick([df.fieldname for df in meta.get_table_fields()])
	if grand.fieldtype != "Currency" or not party or not lines:
		return
	date = pick(_DATES)
	from jarvis.chat._record_summary import value_row

	def shown(fieldname, v):
		if not fieldname or not v.get(fieldname):
			return ""
		return value_row(meta, fieldname, "", v[fieldname], meta.get_field(fieldname))["value"]

	card["summary"] = {
		"title": meta.get_field(party).label,
		"count": meta.get_field(lines).label,
		"date": ("Due Date" if date == "due_date" else meta.get_field(date).label) if date else "",
		"total": grand.label,
	}
	for record, v in zip(card["records"], values, strict=True):
		record["title"] = shown(party, v) or record.get("title") or ""
		record["summary"] = {
			"count": len(v[lines]) if isinstance(v.get(lines), list) else 0,
			"date": shown(date, v),
		}
