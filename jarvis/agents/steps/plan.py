"""The gate's write plan: what the approver sees is exactly what is written.

At the gate, for every item and every write step after the gate (up to the next
gate), this module builds the exact tool arguments once, from the item's shown values
plus the step's fixed params. It checks them before anyone is asked:

* caps: an email subject at most ``SUBJECT_MAX`` characters, an email body or a long
  text field at most ``BODY_MAX``, every other value at most ``FIELD_MAX``; a written
  value is text, a number, a yes/no or empty (a list only for recipients);
* recipients: one address, or a list of at most ``MAX_RECIPIENTS``, each a plain
  address (no comma, semicolon, line break, space or display name);
* provenance: every recipient is an address found in the record(s) this item was
  fetched from, and every record name a write targets (``name_from``, a Link value) is
  the name or a Link value of those records. A value that first appears in a think
  step's answer is never a recipient or a target.

An item that fails goes to the run's exceptions and is not offered. The rest is the
snapshot, stored in the run state under ``__gate__`` with a digest bound to the
approval request (its name and the hash of the card it shows). The card is rendered
from the snapshot in full. Write steps replay the snapshot after checking the request
is Approved by the approver and the digest still holds; they never read the items.

Lineage: an item of a fetch output (``erp.list``, ``erp.get``) is its own source. A
think or check output records, per item, the sources of the input item(s) it came from
(``__sources__``). Trigger ``context`` values carry no provenance.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import get_datetime, now_datetime

from jarvis.agents.steps import (
	APPROVER_KEY,
	CONTEXT,
	GATE_KEY,
	SOURCES_KEY,
	STEPS_KEY,
	StepContext,
	StepError,
	as_items,
)

APPROVAL = "Jarvis Approval Request"
SUBJECT_MAX = 200
BODY_MAX = 5000
FIELD_MAX = 500
MAX_RECIPIENTS = 10
LONG_TEXT_TYPES = frozenset(
	("Small Text", "Text", "Long Text", "Text Editor", "Markdown Editor", "HTML Editor")
)
LINK_TYPES = frozenset(("Link", "Dynamic Link"))
# Fields a routine never sets (``parent*`` and ``_*`` too); ``naming_series`` is allowed.
SYSTEM_FIELDS = frozenset(
	("name", "owner", "docstatus", "creation", "modified", "modified_by", "idx", "doctype")
)
WRITE_TOOLS = {"erp.create_draft": "create_doc", "erp.update": "update_doc", "erp.send_email": "send_email"}
FETCH_STEPS = ("erp.list", "erp.get")
NO_APPROVAL = "This step needs an approval first."
# An approval is good for 24 hours from the moment it was given.
APPROVAL_MAX_AGE = timedelta(hours=24)
APPROVAL_OLD = "This approval is more than 24 hours old. Approve again."
CHANGED = "What was approved does not match what this step would write, so nothing was written."
_ADDRESS_RE = re.compile(
	r"^[^@\s,;<>\"'()\[\]\\]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9-]+)+$"
)
_PLAIN = (str, int, float, bool, type(None))
# A line the approvals card's Markdown would read as a fence (it opens or closes a block).
_FENCE_LINE = re.compile(r"^\s*```", re.MULTILINE)


def is_system_field(key: str) -> bool:
	return key in SYSTEM_FIELDS or key.startswith("parent") or key.startswith("_")


def plain_address(value) -> bool:
	"""One plain address: no separator, space, line break or display name."""
	if not isinstance(value, str) or not value or len(value) > FIELD_MAX:
		return False
	if not _ADDRESS_RE.match(value):
		return False
	return frappe.utils.validate_email_address(value) == value


# Lineage


def sources(ctx: StepContext, ref: str) -> list | None:
	"""Per item of ``ctx.items(ref)``, the fetched records it came from as ``[ref,
	index]`` pointers; None when the lineage is unknown (nothing from it may name a
	recipient or a target)."""
	recorded = (ctx.state.get(SOURCES_KEY) or {}).get(ref)
	if recorded is not None:
		return recorded[: ctx.max_items]
	if _producer(ctx.state, ref.split(".", 1)[0]) in FETCH_STEPS:
		return [[[ref, i]] for i in range(len(ctx.items(ref)))]
	return None


def pick(src: list | None, indexes) -> list:
	"""The sources of the kept items (``[]`` for each when the lineage is unknown)."""
	return [(src[i] if src and i < len(src) else []) for i in indexes]


def _producer(state: dict, out: str) -> str | None:
	if out == CONTEXT:
		return None
	for row in state.get(STEPS_KEY) or []:
		if (row.get("out") or "").strip() == out:
			return row.get("step")
	return None


def _fetch_doctype(state: dict, ref: str) -> str | None:
	head, _, key = ref.partition(".")
	if key:
		return None  # rows of a child table or a nested key: no known DocType
	for row in state.get(STEPS_KEY) or []:
		if (row.get("out") or "").strip() == head and row.get("step") in FETCH_STEPS:
			params = _params(row)
			return params.get("doctype")
	return None


def items_doctype(state: dict, gate_no: int) -> str | None:
	"""The DocType of the records the gate at ``gate_no`` approves: the fetch step its
	``input_from`` comes from, through any ``check.rule`` steps. None when unknown."""
	rows = state.get(STEPS_KEY) or []
	gate = next((r for r in rows if int(r.get("step_no") or 0) == int(gate_no or 0)), None)
	ref = _params(gate).get("input_from") if gate else None
	for _hop in range(len(rows) + 1):
		head = (ref or "").partition(".")[0]
		producer = next(
			(
				r
				for r in rows
				if (r.get("out") or "").strip() == head and int(r.get("step_no") or 0) < int(gate_no or 0)
			),
			None,
		)
		if not producer:
			return None
		if producer.get("step") in FETCH_STEPS:
			return _params(producer).get("doctype")
		if producer.get("step") != "check.rule":
			return None
		ref = _params(producer).get("input_from")
	return None


def field_labels(doctype: str | None, keys) -> dict:
	"""``{fieldname: label}`` for the keys of an approved item, so the run view reads like
	the form. A field the DocType does not have gets its name made readable; ``name`` is
	the DocType's own name. Display only: the item keys themselves never change."""
	meta = frappe.get_meta(doctype) if doctype and frappe.db.exists("DocType", doctype) else None
	out = {}
	for key in keys:
		if key == "name":
			out[key] = doctype or "Name"
			continue
		df = meta.get_field(key) if meta else None
		out[key] = (df.label if df and df.label else None) or _humanise(key)
	return out


def _humanise(key: str) -> str:
	text = (key or "").replace("_", " ").strip()
	return text[:1].upper() + text[1:]


def _origin(ctx: StepContext, pointers: list, metas: dict) -> tuple[set, set]:
	"""(record names, addresses) of the fetched records ``pointers`` point at. ``metas``
	caches the DocType meta per ref across items."""
	names, addresses = set(), set()
	for pointer in pointers or []:
		if not isinstance(pointer, list) or len(pointer) != 2:
			continue
		ref, index = pointer
		records = as_items(_resolve(ctx.state, ref))
		if not isinstance(index, int) or index >= len(records) or not isinstance(records[index], dict):
			continue
		record = records[index]
		if ref not in metas:
			doctype = _fetch_doctype(ctx.state, ref)
			metas[ref] = (
				frappe.get_meta(doctype) if doctype and frappe.db.exists("DocType", doctype) else None
			)
		meta = metas[ref]
		for key, value in record.items():
			if not isinstance(value, str) or not value:
				continue
			if plain_address(value):
				addresses.add(value)
			df = meta.get_field(key) if meta else None
			if key == "name" or (df and df.fieldtype in LINK_TYPES):
				names.add(value)
	return names, addresses


def _resolve(state: dict, ref: str):
	head, _, key = (ref or "").partition(".")
	value = state.get(head)
	if key:
		return value.get(key) if isinstance(value, dict) else None
	return value


# Building the plan at the gate


def write_steps(state: dict, gate_no: int) -> list[dict]:
	"""The write steps a gate approves: after it, up to the next gate."""
	out = []
	for row in sorted(state.get(STEPS_KEY) or [], key=lambda r: int(r.get("step_no") or 0)):
		no = int(row.get("step_no") or 0)
		if no <= gate_no:
			continue
		if row.get("step") == "gate.approval":
			break
		if row.get("step") in WRITE_TOOLS:
			out.append(row)
	return out


def build(ctx: StepContext, gate_params: dict, items: list) -> list[dict]:
	"""The snapshot entries ``[{shown, writes: {step_no: {tool, args}}}]``. An item that
	fails a check goes to ``ctx.exceptions`` and is left out."""
	show = list(gate_params.get("show") or [])
	writes = write_steps(ctx.state, ctx.step_no)
	src = sources(ctx, gate_params["input_from"])
	caps = _caps(writes)
	metas: dict = {}
	entries = []
	for i, item in enumerate(items):
		errors: list[str] = []
		shown = {f: item[f] for f in show if f in item} if isinstance(item, dict) else {}
		if not isinstance(item, dict):
			if writes:
				errors.append(_("The item is not a record."))
			shown = {"value": item}
		for field, value in shown.items():
			limit = caps.get(field, FIELD_MAX)
			if _length(value) > limit:
				errors.append(_("{0} is too long: at most {1} characters.").format(field, limit))
			elif not _showable(value):
				errors.append(
					_(
						"{0} has < or > or a line starting with ```, which the approval card cannot show exactly."
					).format(field)
				)
		planned = {}
		if not errors:
			names, addresses = _origin(ctx, src[i] if src and i < len(src) else [], metas)
			for row in writes:
				args = _args(row, shown, names, addresses, errors)
				if args is not None:
					planned[str(row["step_no"])] = {"tool": WRITE_TOOLS[row["step"]], "args": args}
		if errors:
			ctx.exceptions.append(
				{"step_no": ctx.step_no, "item": i, "input": _trimmed(item), "errors": errors[:5]}
			)
			continue
		entries.append({"shown": shown, "writes": planned})
	return entries


def _caps(writes: list[dict]) -> dict:
	"""``{field: max characters}``: the smallest cap any write step puts on it."""
	caps: dict = {}

	def put(field, limit):
		if field:
			caps[field] = min(caps.get(field, limit), limit)

	for row in writes:
		params = _params(row)
		if row["step"] == "erp.send_email":
			put(params.get("subject_from"), SUBJECT_MAX)
			put(params.get("body_from"), BODY_MAX)
			continue
		meta = frappe.get_meta(params["doctype"])
		for field in params.get("fields") or []:
			df = meta.get_field(field)
			put(field, BODY_MAX if df and df.fieldtype in LONG_TEXT_TYPES else FIELD_MAX)
	return caps


# Set aside before the model


def needed_fields(ctx: StepContext) -> list[str]:
	"""The fields of the FETCHED record that the write steps after this step's gate need to
	be filled: the recipient source of an ``erp.send_email`` (``to_from``) and the target
	name of an ``erp.update`` (``name_from``). Empty when this step's output does not reach
	a gate and a write step."""
	state = ctx.state
	rows = sorted(state.get(STEPS_KEY) or [], key=lambda r: int(r.get("step_no") or 0))
	me = next((r for r in rows if int(r.get("step_no") or 0) == ctx.step_no), None)
	out = ((me or {}).get("out") or "").strip()
	gate = next(
		(r for r in rows if int(r.get("step_no") or 0) > ctx.step_no and r.get("step") == "gate.approval"),
		None,
	)
	if not out or not gate or not _feeds(rows, _params(gate).get("input_from"), out, ctx.step_no):
		return []
	fields: list[str] = []
	for row in write_steps(state, int(gate.get("step_no") or 0)):
		params = _params(row)
		key = params.get("to_from") if row["step"] == "erp.send_email" else None
		key = key or (params.get("name_from") if row["step"] == "erp.update" else None)
		if isinstance(key, str) and key and key not in fields:
			fields.append(key)
	return fields


def _feeds(rows: list, ref, out: str, before: int) -> bool:
	"""True when ``ref`` is ``out`` or comes from it through ``check.rule`` steps."""
	for _hop in range(len(rows) + 1):
		head = (ref or "").partition(".")[0]
		if head == out:
			return True
		producer = next(
			(r for r in rows if (r.get("out") or "").strip() == head and int(r.get("step_no") or 0) < before),
			None,
		)
		if not producer or producer.get("step") != "check.rule":
			return False
		ref = _params(producer).get("input_from")
	return False


def missing_field(ctx: StepContext, ref: str, item, index: int, fields: list[str]) -> str | None:
	"""A plain sentence when a field of the fetched record ``item`` that a later write
	needs is empty, else None. Only a key the record has counts."""
	if not isinstance(item, dict):
		return None
	key = next((f for f in fields if f in item and _empty(item[f])), None)
	if key is None:
		return None
	doctype = _fetch_doctype(ctx.state, ref)
	meta = frappe.get_meta(doctype) if doctype and frappe.db.exists("DocType", doctype) else None
	df = meta.get_field(key) if meta else None
	label = ((df.label if df else None) or key.replace("_", " ")).lower()
	name = item.get("name")
	who = (
		f"{doctype or _('Item')} {name}"
		if isinstance(name, str) and name
		else _("Item {0}").format(index + 1)
	)
	noun = (doctype or _("record")).lower()
	return _("{0} has no {1}. Add one to the {2}, then run again.").format(who, label, noun)


def _empty(value) -> bool:
	if isinstance(value, str):
		return not value.strip()
	return value is None or value == [] or value == {}


def _args(row: dict, shown: dict, names: set, addresses: set, errors: list) -> dict | None:
	params = _params(row)
	step = row["step"]
	if step == "erp.send_email":
		return _email_args(params, shown, names, addresses, errors)
	# System fields are refused at save; dropped here too for a run started before that rule.
	fields = [f for f in params.get("fields") or [] if f in shown and not is_system_field(f)]
	values = {f: shown[f] for f in fields}
	bad = [f for f, v in values.items() if not isinstance(v, _PLAIN)]
	if bad:
		errors.append(_("{0} is not plain text or a number.").format(bad[0]))
		return None
	_check_links(params["doctype"], values, names, errors)
	if step == "erp.create_draft":
		defaults = {k: v for k, v in (params.get("defaults") or {}).items() if not is_system_field(k)}
		return {"doctype": params["doctype"], "values": {**defaults, **values}}
	key = params["name_from"]
	target = shown.get(key)
	if not isinstance(target, str) or not target:
		errors.append(_("The item has no record name in {0}.").format(key))
		return None
	if target not in names:
		errors.append(_("The record {0} is not one this routine read, so it is not updated.").format(target))
		return None
	changes = {f: v for f, v in values.items() if f != key}
	if not changes:
		errors.append(_("The item has nothing to change."))
		return None
	return {"doctype": params["doctype"], "name": target, "changes": changes}


def _email_args(params: dict, shown: dict, names: set, addresses: set, errors: list) -> dict | None:
	to, subject, body, name = (
		shown.get(params[k]) for k in ("to_from", "subject_from", "body_from", "name_from")
	)
	if not to or not isinstance(subject, str) or not subject or not isinstance(body, str) or not body:
		errors.append(_("The item has no address, subject or text."))
		return None
	listed = to if isinstance(to, list) else [to]
	if not listed or len(listed) > MAX_RECIPIENTS or not all(plain_address(a) for a in listed):
		errors.append(_("The address is not one plain email address."))
		return None
	foreign = [a for a in listed if a not in addresses]
	if foreign:
		errors.append(_("The address {0} is not in the records this routine read.").format(foreign[0]))
		return None
	if not isinstance(name, str) or name not in names:
		errors.append(_("The record the email is about is not one this routine read."))
		return None
	return {"recipients": to, "subject": subject, "content": body, "doctype": params["doctype"], "name": name}


def _check_links(doctype: str, values: dict, names: set, errors: list) -> None:
	"""A Link value an item writes must name a record this routine read."""
	meta = frappe.get_meta(doctype)
	for field, value in values.items():
		df = meta.get_field(field)
		if df and df.fieldtype in LINK_TYPES and value not in (None, "") and value not in names:
			errors.append(_("{0} names {1}, which is not a record this routine read.").format(field, value))


def _showable(value) -> bool:
	"""True when the card shows ``value`` byte for byte: the stored card has no ``<`` or
	``>`` (Frappe's HTML filter would rewrite them on insert) and no value line closes
	the card's code fence."""
	text = value if isinstance(value, str) else json.dumps(value, default=str, ensure_ascii=False)
	return "<" not in text and ">" not in text and not _FENCE_LINE.search(text)


def _length(value) -> int:
	if isinstance(value, str):
		return len(value)
	if isinstance(value, _PLAIN):
		return 0
	return len(json.dumps(value, default=str))


def _trimmed(item):
	if isinstance(item, dict):
		return {k: (v[:FIELD_MAX] if isinstance(v, str) else v) for k, v in item.items()}
	return item[:FIELD_MAX] if isinstance(item, str) else item


def _params(row: dict) -> dict:
	from jarvis.agents import step_registry

	return step_registry.params_of(row) or {}


# The card


def will(ctx: StepContext, entries: list[dict]) -> list[str]:
	"""One plain line per write step: what approving makes happen."""
	lines = []
	for row in write_steps(ctx.state, ctx.step_no):
		count = sum(1 for e in entries if str(row["step_no"]) in e["writes"])
		lines.append(will_line(row["step"], _params(row), count))
	return lines


def will_line(step: str, params: dict, count: int | None = None) -> str:
	"""The plain line for one write step. ``count`` is the number of items approved; None
	(a routine being saved, nothing fetched yet) leaves the number out."""
	doctype = params.get("doctype") or ""
	if step == "erp.send_email":
		if count is None:
			return _("Will send emails about {0} records.").format(doctype)
		noun = _("email") if count == 1 else _("emails")
		return _("Will send {0} {1} about {2} records.").format(count, noun, doctype)
	if step == "erp.update":
		fields = ", ".join(f for f in params.get("fields") or [] if f != params.get("name_from"))
		if count is None:
			return _("Will update {0} records: {1}.").format(doctype, fields)
		noun = _("record") if count == 1 else _("records")
		return _("Will update {0} {1} {2}: {3}.").format(count, doctype, noun, fields)
	defaults = params.get("defaults") or {}
	fixed = ", ".join(f"{k} = {json.dumps(v, default=str)}" for k, v in defaults.items())
	if count is None:
		if fixed:
			return _("Will create {0} drafts with these fixed values: {1}.").format(doctype, fixed)
		return _("Will create {0} drafts.").format(doctype)
	noun = _("draft") if count == 1 else _("drafts")
	if fixed:
		return _("Will create {0} {1} {2} with these fixed values: {3}.").format(count, doctype, noun, fixed)
	return _("Will create {0} {1} {2}.").format(count, doctype, noun)


def render(ctx: StepContext, entries: list[dict], lines: list[str], skipped: int) -> str:
	"""The card: what happens, then every item's shown values in full, each in a fenced
	block (a fence longer than any backtick run in it), so Markdown in a value is shown
	as text and never hides or changes what is written."""
	out = [_("Routine {0}, run {1}.").format(_md(ctx.title), ctx.run), ""]
	out += [f"- {_md(line)}" for line in lines]
	if skipped:
		out.append(
			f"- {_('{0} item(s) failed a check and are not here. See the run exceptions.').format(skipped)}"
		)
	for n, entry in enumerate(entries, start=1):
		out += ["", f"**{_('Item {0}').format(n)}**"]
		for field, value in entry["shown"].items():
			out += ["", f"{_md(field)}:", _fenced(value)]
	return "\n".join(out)


def _fenced(value) -> str:
	"""A code block the approvals card shows as literal text (its renderer escapes the
	block's HTML). ``_showable`` keeps fence lines out of the value."""
	if value is None:
		text = "(empty)"
	elif isinstance(value, str):
		text = value
	else:
		text = json.dumps(value, default=str, ensure_ascii=False)
	return f"```text\n{text}\n```"


def _md(text) -> str:
	"""One line of label text (title, field name, doctype) with Markdown punctuation
	escaped and ``<`` ``>`` shown as single angle quotes, so the HTML filter leaves the
	card as built. Labels are never written."""
	value = " ".join(str(text or "").split()).replace("<", "\u2039").replace(">", "\u203a")
	return re.sub(r"([\\`*_\[\]()!|~#])", r"\\\1", value)


# Binding and replay


def digest(request: str, run: str, entries: list[dict], card: str) -> str:
	body = json.dumps(
		{
			"request": request,
			"run": run,
			"entries": entries,
			"card": hashlib.sha256(card.encode()).hexdigest(),
		},
		sort_keys=True,
		default=str,
		separators=(",", ":"),
	)
	return hashlib.sha256(body.encode()).hexdigest()


def gate_before(state: dict, step_no: int) -> int | None:
	before = [
		int(r.get("step_no") or 0)
		for r in state.get(STEPS_KEY) or []
		if r.get("step") == "gate.approval" and int(r.get("step_no") or 0) < step_no
	]
	return max(before) if before else None


def approval_fresh(decided_at) -> bool:
	"""True when an approval given at ``decided_at`` is at most ``APPROVAL_MAX_AGE`` old.
	No time on the request means not fresh."""
	return bool(decided_at) and now_datetime() - get_datetime(decided_at) <= APPROVAL_MAX_AGE


def approved(ctx: StepContext, step: str) -> list[tuple[int, dict]]:
	"""``[(index, args)]`` this write step may write: the approved snapshot of its gate,
	after checking the request is Approved by the approver and nothing changed."""
	gate_no = gate_before(ctx.state, ctx.step_no)
	snap = (ctx.state.get(GATE_KEY) or {}).get(str(gate_no)) if gate_no is not None else None
	if not isinstance(snap, dict):
		raise StepError("not_approved", NO_APPROVAL)
	key, tool = str(ctx.step_no), WRITE_TOOLS[step]
	writes = [
		(i, e["writes"][key]) for i, e in enumerate(snap.get("items") or []) if key in e.get("writes", {})
	]
	if not writes:
		return []
	# system context: the gate request of this run, read to bind the snapshot to it
	request = frappe.db.get_value(
		APPROVAL,
		snap.get("request"),
		["status", "decided_by", "routine_run", "context_md", "decided_at"],
		as_dict=True,
	)
	if not request or request.status != "Approved" or request.routine_run != snap.get("run"):
		raise StepError("not_approved", NO_APPROVAL)
	if not approval_fresh(request.decided_at):
		raise StepError("not_approved", APPROVAL_OLD)
	if request.decided_by != ctx.state.get(APPROVER_KEY):
		raise StepError("not_approved", NO_APPROVAL)
	expected = digest(snap["request"], snap["run"], snap.get("items") or [], request.context_md or "")
	if expected != snap.get("digest") or any(w.get("tool") != tool for _i, w in writes):
		raise StepError("not_approved", CHANGED)
	return [(i, w["args"]) for i, w in writes]
