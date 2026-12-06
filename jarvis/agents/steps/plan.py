"""The write plan of a run: what the saved write steps will do, built once, before any write.

A routine's writes come last (``step_registry.check_shape``). When a run reaches its first
write step, ``build`` turns every write step from there on into the exact tool calls, one
per item, from the step's saved params alone (M-102, Amendments 35):

* the record type is the step's ``doctype``;
* the target is the step's fixed ``name``, or the field ``name_from`` of the FETCHED record
  the item came from (lineage, ``__sources__``), never a value the model wrote;
* the recipient is the step's fixed ``to``, or the field ``to_from`` of that fetched record;
* only the step's ``fields`` (values from the item: the fetched record or a think answer)
  and its fixed ``defaults`` are written.

A think answer that names another target or recipient than the fetched record is refused
(``differs``): the item goes to the exceptions and the run result lists it. The checks the
old approval gate made live here too: caps (an email subject at most ``SUBJECT_MAX``
characters, an email body or a long text at most ``BODY_MAX``, any other value at most
``FIELD_MAX``), plain values, one plain address (or at most ``MAX_RECIPIENTS``), a Link
value only to a record the routine read, and no ``<``, ``>`` or fence line (the card shows
every value exactly).

The plan is the run's snapshot, kept in the run state under ``__gate__`` at the number of
the first write step: ``{run, ask, request, items, digest, will, skipped}``. With "Ask me
first" (``ask``) the snapshot is bound to its approval request by ``digest`` and the write
steps replay it only after that request is Approved by the routine owner. With "Run by
itself" the write steps replay it at once. ``StepContext.commit`` checks every call against
its saved step once more (``match_saved``) right before it writes.
"""

from __future__ import annotations

import hashlib
import json
import re

import frappe
from frappe import _

from jarvis.agents.steps import (
	APPROVER_KEY,
	COMMITTED_KEY,
	CONTEXT,
	GATE_KEY,
	NOTES_KEY,
	READ_KEY,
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
# The most changes one card offers (every write step of a run together).
MAX_CHANGES = 150
MAX_NOTES = 20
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
EMAIL_KEYS = frozenset(("recipients", "subject", "content", "doctype", "name"))
NOT_PREPARED = "The changes of this run were not prepared, so nothing was written."
TOO_MANY = "This run has more changes than one run may make. This one waits for the next run."
NO_APPROVAL = "This run needs your answer first."
CHANGED = "What you approved does not match what this step would write, so nothing was written."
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


def note(state: dict, line: str) -> None:
	"""One plain line for the run result (refused and skipped changes), at most ``MAX_NOTES``."""
	notes = state.setdefault(NOTES_KEY, [])
	if len(notes) < MAX_NOTES:
		notes.append(line)


# Lineage


def sources(ctx: StepContext, ref: str) -> list | None:
	"""Per item of ``ctx.items(ref)``, the fetched records it came from as ``[ref,
	index]`` pointers; None when the lineage is unknown."""
	recorded = (ctx.state.get(SOURCES_KEY) or {}).get(ref)
	if recorded is not None:
		return recorded[: ctx.max_items]
	if _producer(ctx.state, ref.split(".", 1)[0]) in FETCH_STEPS:
		return [[[ref, i]] for i in range(len(ctx.items(ref)))]
	return None


def pick(src: list | None, indexes) -> list:
	"""The sources of the kept items (``[]`` for each when the lineage is unknown)."""
	return [(src[i] if src and i < len(src) else []) for i in indexes]


def read_names(ctx: StepContext, ref: str) -> list | None:
	"""Per item of ``ref``, the records a lookup read for it (``{doctype: [names]}``), or None."""
	recorded = (ctx.state.get(READ_KEY) or {}).get(ref)
	return recorded[: ctx.max_items] if isinstance(recorded, list) else None


def keep_read(ctx: StepContext, ref: str, kept: list[int]) -> None:
	"""A step whose output is some items of ``ref`` (a check, a calculation) keeps their reads."""
	before = read_names(ctx, ref)
	if before is not None:
		ctx.out_read = pick(before, kept)


def merge_read(first, second) -> dict:
	out: dict = {}
	for part in (first, second):
		for doctype, names in (part or {}).items() if isinstance(part, dict) else ():
			out.setdefault(doctype, [])
			out[doctype] += [n for n in names or [] if isinstance(n, str) and n not in out[doctype]]
	return out


def _read_of(ctx: StepContext, ref: str, index: int) -> set:
	"""The record names a lookup read for item ``index`` of ``ref``."""
	recorded = read_names(ctx, ref) or []
	found = recorded[index] if index < len(recorded) and isinstance(recorded[index], dict) else {}
	return {n for names in found.values() for n in names or [] if isinstance(n, str)}


def _producer(state: dict, out: str) -> str | None:
	if out == CONTEXT:
		return None
	for row in state.get(STEPS_KEY) or []:
		if (row.get("out") or "").strip() == out:
			return row.get("step")
	return None


def _fetch_doctype(state: dict, ref: str) -> str | None:
	head, _sep, key = ref.partition(".")
	if key:
		return None  # rows of a child table or a nested key: no known DocType
	for row in state.get(STEPS_KEY) or []:
		if (row.get("out") or "").strip() == head and row.get("step") in FETCH_STEPS:
			return _params(row).get("doctype")
	return None


def field_labels(doctype: str | None, keys) -> dict:
	"""``{fieldname: label}`` so the run view reads like the form. Display only."""
	meta = frappe.get_meta(doctype) if doctype and frappe.db.exists("DocType", doctype) else None
	out = {}
	for key in keys:
		if key == "name":
			out[key] = doctype or "Name"
			continue
		df = meta.get_field(key) if meta else None
		out[key] = (df.label if df and df.label else None) or _humanise(key)
	return out


def entry_labels(entries: list[dict]) -> dict:
	"""Labels for every key the changes show (``shown``), from each change's record type."""
	out = {"change": _("Change"), "subject": _("Subject"), "text": _("Text")}
	for entry in entries:
		doctype = (entry.get("args") or {}).get("doctype")
		keys = [k for k in entry.get("shown") or {} if k not in out]
		out.update(field_labels(doctype, keys))
	return out


def _humanise(key: str) -> str:
	text = (key or "").replace("_", " ").strip()
	return text[:1].upper() + text[1:]


def _origin(ctx: StepContext, pointers: list, metas: dict) -> set:
	"""The record names (``name`` and Link values) of the fetched records ``pointers`` point
	at. ``metas`` caches the DocType meta per ref across items."""
	names = set()
	for pointer in pointers or []:
		record = _pointed(ctx, pointer)
		if record is None:
			continue
		ref = pointer[0]
		if ref not in metas:
			doctype = _fetch_doctype(ctx.state, ref)
			metas[ref] = (
				frappe.get_meta(doctype) if doctype and frappe.db.exists("DocType", doctype) else None
			)
		meta = metas[ref]
		for key, value in record.items():
			if not isinstance(value, str) or not value:
				continue
			df = meta.get_field(key) if meta else None
			if key == "name" or (df and df.fieldtype in LINK_TYPES):
				names.add(value)
	return names


def _pointed(ctx: StepContext, pointer) -> dict | None:
	if not isinstance(pointer, list) or len(pointer) != 2:
		return None
	ref, index = pointer
	records = as_items(_resolve(ctx.state, ref))
	if not isinstance(index, int) or index >= len(records) or not isinstance(records[index], dict):
		return None
	return records[index]


def _record_of(ctx: StepContext, pointers: list) -> dict | None:
	"""The one fetched record an item came from, else None (no lineage, or more than one)."""
	if not isinstance(pointers, list) or len(pointers) != 1:
		return None
	return _pointed(ctx, pointers[0])


def _resolve(state: dict, ref: str):
	head, _sep, key = (ref or "").partition(".")
	value = state.get(head)
	if key:
		return value.get(key) if isinstance(value, dict) else None
	return value


# The write steps


def write_rows(state: dict, from_no: int = 0) -> list[dict]:
	"""The write steps of the run, in order, from step ``from_no`` on."""
	rows = sorted(state.get(STEPS_KEY) or [], key=lambda r: int(r.get("step_no") or 0))
	return [r for r in rows if r.get("step") in WRITE_TOOLS and int(r.get("step_no") or 0) >= from_no]


def source_of(row: dict) -> str:
	params = _params(row)
	return params.get("input_from" if row.get("step") == "erp.send_email" else "values_from") or ""


# Building the plan


def build(ctx: StepContext) -> list[dict]:
	"""The changes ``[{step, i, tool, args, shown, target, check}]`` of every write step from
	``ctx.step_no`` on, items already committed by this run's lineage left out. An item that
	fails a check goes to ``ctx.exceptions``; one whose think answer names another target goes
	there as ``differs`` and to the run notes. Past ``MAX_CHANGES`` an item is left for the
	next run, with an exception and one note."""
	committed = set(ctx.state.get(COMMITTED_KEY) or [])
	metas: dict = {}
	entries: list[dict] = []
	over = 0
	for row in write_rows(ctx.state, ctx.step_no):
		no, params = int(row["step_no"]), _params(row)
		source = source_of(row)
		src = sources(ctx, source)
		caps = _caps(row)
		for i, item in enumerate(ctx.items(source)):
			if f"{no}:{i}" in committed:
				continue
			pointers = src[i] if src and i < len(src) else []
			plan = _Item(row["step"], no, params, item, _record_of(ctx, pointers), caps)
			plan.names = _origin(ctx, pointers, metas) | _read_of(ctx, source, i)
			plan.source = _source_check(ctx, pointers, plan.record)
			entry = plan.build()
			if plan.refused:
				ctx.exceptions.append(
					{
						"step_no": no,
						"item": i,
						"code": "differs",
						"input": _trimmed(item),
						"errors": plan.refused,
					}
				)
				note(ctx.state, plan.refused[0])
				_audit_refused(ctx, row["step"], plan)
			elif plan.errors:
				ctx.exceptions.append(
					{"step_no": no, "item": i, "input": _trimmed(item), "errors": plan.errors[:5]}
				)
			elif len(entries) < MAX_CHANGES:
				entries.append({"step": no, "i": i, **entry})
			else:
				over += 1
				ctx.exceptions.append({"step_no": no, "item": i, "code": "too_many", "errors": [_(TOO_MANY)]})
	if over:
		note(
			ctx.state,
			_("{0} more change(s) were over the limit of {1} per run and wait for the next run.").format(
				over, MAX_CHANGES
			),
		)
	_fingerprint(entries)
	return entries


def _source_check(ctx: StepContext, pointers: list, record: dict | None) -> dict | None:
	"""The fetched record an item came from, as ``{doctype, name}``, so a draft made from it is
	rechecked too; None when unknown."""
	if not record or not isinstance(record.get("name"), str) or len(pointers or []) != 1:
		return None
	doctype = _fetch_doctype(ctx.state, pointers[0][0])
	return {"doctype": doctype, "name": record["name"]} if doctype else None


class _Item:
	"""One item of one write step: its exact call, or why it cannot be made."""

	def __init__(self, step: str, no: int, params: dict, item, record: dict | None, caps: dict):
		self.step, self.no, self.params, self.item, self.record, self.caps = (
			step,
			no,
			params,
			item,
			record,
			caps,
		)
		self.doctype = params.get("doctype")
		self.errors: list[str] = []
		self.refused: list[str] = []
		self.names: set = set()
		self.source: dict | None = None
		self.tool = WRITE_TOOLS[step]
		self.args: dict = {}

	def build(self) -> dict | None:
		if not isinstance(self.item, dict):
			self.errors.append(_("The item is not a record."))
			return None
		if self.step == "erp.send_email":
			return self._email()
		values = self._values()
		if values is None:
			return None
		if self.step == "erp.create_draft":
			self.args = {"doctype": self.doctype, "values": values}
			return self._entry(_("Create a {0}").format(self.doctype), values, None)
		target = self._target("name_from", "name")
		if target is None:
			return None
		changes = {k: v for k, v in values.items() if k != self.params.get("name_from")}
		if not changes:
			self.errors.append(_("The item has nothing to change."))
			return None
		self.args = {"doctype": self.doctype, "name": target, "changes": changes}
		return self._entry(_("Update {0} {1}").format(self.doctype, target), changes, target)

	def _values(self) -> dict | None:
		key = self.params.get("name_from")
		fields = [
			f
			for f in self.params.get("fields") or []
			if f != key and f in self.item and not is_system_field(f)
		]
		values = {f: self.item[f] for f in fields}
		bad = [f for f, v in values.items() if not isinstance(v, _PLAIN)]
		if bad:
			self.errors.append(_("{0} is not plain text or a number.").format(bad[0]))
			return None
		for field, value in values.items():
			self._cap(field, value)
		_check_links(self.doctype, values, self.names, self.errors)
		defaults = {k: v for k, v in (self.params.get("defaults") or {}).items() if not is_system_field(k)}
		return None if self.errors else {**defaults, **values}

	def _target(self, param: str, fixed: str) -> str | None:
		"""The fixed record name, or the field ``param`` of the fetched record. A think answer
		that carries the same key with another value is refused (``differs``)."""
		if isinstance(self.params.get(fixed), str) and self.params[fixed].strip():
			target = self.params[fixed].strip()
		else:
			key = self.params.get(param)
			if self.record is None:
				self.errors.append(_("The item has no record it came from, so its target is not known."))
				return None
			target = self.record.get(key)
			if not isinstance(target, str) or not target.strip():
				self.errors.append(_("The record has no {0}.").format(key))
				return None
			if key in self.item and self.item[key] != target:
				self.refused.append(
					_("Step {0}: the model gave {1} instead of {2}, so this change was refused.").format(
						self.no, _short(self.item[key]), target
					)
				)
				self.args = {"doctype": self.doctype, param: self.item[key]}
				return None
		return target

	def _email(self) -> dict | None:
		to = self._target("to_from", "to")
		if to is None:
			return None
		if not plain_address(to):
			self.errors.append(_("The address is not one plain email address."))
			return None
		about = self._target("name_from", "name")
		if about is None:
			return None
		subject = self.item.get(self.params.get("subject_from"))
		body = self.item.get(self.params.get("body_from"))
		if not isinstance(subject, str) or not subject or not isinstance(body, str) or not body:
			self.errors.append(_("The item has no subject or text."))
			return None
		self._cap(self.params["subject_from"], subject)
		self._cap(self.params["body_from"], body)
		if self.errors:
			return None
		self.args = {
			"recipients": to,
			"subject": subject,
			"content": body,
			"doctype": self.doctype,
			"name": about,
		}
		head = _("Email {0} about {1} {2}").format(to, self.doctype, about)
		return self._entry(head, {"subject": subject, "text": body}, about)

	def _cap(self, field: str, value) -> None:
		limit = self.caps.get(field, FIELD_MAX)
		if _length(value) > limit:
			self.errors.append(_("{0} is too long: at most {1} characters.").format(field, limit))
		elif not _showable(value):
			self.errors.append(
				_("{0} has < or > or a line starting with ```, which the card cannot show exactly.").format(
					field
				)
			)

	def _entry(self, head: str, values: dict, target: str | None) -> dict:
		# What the recheck compares: the target (update, the record an email is about), or for a
		# draft the fetched record it is made from.
		if target:
			check = {"doctype": self.doctype, "name": target, "modified": None}
		else:
			check = {**self.source, "modified": None} if self.source else None
		return {
			"tool": self.tool,
			"args": self.args,
			"shown": {"change": head, **values},
			"target": target,
			"check": check,
		}


def _short(value) -> str:
	text = value if isinstance(value, str) else json.dumps(value, default=str)
	return text[:80]


def _audit_refused(ctx: StepContext, step: str, plan: _Item) -> None:
	"""A change the model steered away from the saved step: one refused audit row."""
	from jarvis import agent_audit

	agent_audit.record_write(
		actor=ctx.run_user,
		tool=WRITE_TOOLS[step],
		args=plan.args or {"doctype": plan.doctype},
		result=None,
		outcome="refused",
		provenance="approval",
		provenance_name=ctx.run,
	)


def _fingerprint(entries: list[dict]) -> None:
	"""The ``modified`` of every target as the run person sees it now: one read per DocType."""
	by_type: dict[str, set] = {}
	for entry in entries:
		if entry.get("check"):
			by_type.setdefault(entry["check"]["doctype"], set()).add(entry["check"]["name"])
	seen = _modified(by_type)
	for entry in entries:
		if entry.get("check"):
			check = entry["check"]
			check["modified"] = seen.get((check["doctype"], check["name"]))


def _modified(by_type: dict) -> dict:
	"""``{(doctype, name): modified}`` as the run person sees them: one read per DocType. A type
	they may not read gives nothing (the write itself is then refused for them, plainly)."""
	out = {}
	for doctype, names in by_type.items():
		try:
			rows = frappe.get_list(
				doctype,
				filters={"name": ["in", sorted(names)]},
				fields=["name", "modified"],
				limit=len(names),
			)
		except frappe.PermissionError:
			frappe.clear_last_message()
			continue
		out.update({(doctype, r.name): str(r.modified) for r in rows})
	return out


def _caps(row: dict) -> dict:
	"""``{field: max characters}`` for the values one write step writes."""
	params = _params(row)
	if row["step"] == "erp.send_email":
		return {params.get("subject_from"): SUBJECT_MAX, params.get("body_from"): BODY_MAX}
	meta = frappe.get_meta(params["doctype"])
	caps = {}
	for field in params.get("fields") or []:
		df = meta.get_field(field)
		caps[field] = BODY_MAX if df and df.fieldtype in LONG_TEXT_TYPES else FIELD_MAX
	return caps


def _check_links(doctype: str, values: dict, names: set, errors: list) -> None:
	"""A Link value an item writes must name a record this routine read."""
	meta = frappe.get_meta(doctype)
	for field, value in values.items():
		df = meta.get_field(field)
		if df and df.fieldtype in LINK_TYPES and value not in (None, "") and value not in names:
			errors.append(_("{0} names {1}, which is not a record this routine read.").format(field, value))


# Set aside before the model


def needed_fields(ctx: StepContext) -> list[str]:
	"""The fields of the FETCHED record that a later write step takes its target or recipient
	from (``name_from``, ``to_from``), when this think step's output feeds that write step."""
	state = ctx.state
	rows = sorted(state.get(STEPS_KEY) or [], key=lambda r: int(r.get("step_no") or 0))
	me = next((r for r in rows if int(r.get("step_no") or 0) == ctx.step_no), None)
	out = ((me or {}).get("out") or "").strip()
	if not out:
		return []
	fields: list[str] = []
	for row in write_rows(state, ctx.step_no + 1):
		if not _feeds(rows, source_of(row), out, int(row.get("step_no") or 0)):
			continue
		params = _params(row)
		for param, fixed in (("to_from", "to"), ("name_from", "name")):
			key = params.get(param)
			if isinstance(key, str) and key and not params.get(fixed) and key not in fields:
				fields.append(key)
	return fields


def _feeds(rows: list, ref, out: str, before: int) -> bool:
	"""True when ``ref`` is ``out`` or comes from it through check steps."""
	for _hop in range(len(rows) + 1):
		head = (ref or "").partition(".")[0]
		if head == out:
			return True
		producer = next(
			(r for r in rows if (r.get("out") or "").strip() == head and int(r.get("step_no") or 0) < before),
			None,
		)
		if not producer or producer.get("step") not in ("check.rule", "check.exists"):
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


def _showable(value) -> bool:
	"""True when the card shows ``value`` byte for byte: no ``<`` or ``>`` (Frappe's HTML
	filter would rewrite them) and no value line closes the card's code fence."""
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


# The words


def will(state: dict, entries: list[dict], from_no: int) -> list[str]:
	"""One plain line per write step: what the run is about to do."""
	lines = []
	for row in write_rows(state, from_no):
		count = sum(1 for e in entries if e["step"] == int(row["step_no"]))
		lines.append(will_line(row["step"], _params(row), count))
	return lines


def will_line(step: str, params: dict, count: int | None = None) -> str:
	"""The plain line for one write step. ``count`` is the number of changes; None (a routine
	being saved, nothing fetched yet) leaves the number out."""
	doctype = params.get("doctype") or ""
	fixed = ", ".join(
		f"{k} = {json.dumps(v, default=str)}" for k, v in (params.get("defaults") or {}).items()
	)
	if step == "erp.send_email":
		to = params.get("to") or ""
		if count is None:
			return (
				_("Will send emails about {0} records.").format(doctype)
				if not to
				else _("Will send emails to {0} about {1} records.").format(to, doctype)
			)
		noun = _("email") if count == 1 else _("emails")
		return _("Will send {0} {1} about {2} records.").format(count, noun, doctype)
	if step == "erp.update":
		fields = [f for f in params.get("fields") or [] if f != params.get("name_from")]
		what = ", ".join([*fields, *(params.get("defaults") or {})])
		if count is None:
			return _("Will update {0} records: {1}.").format(doctype, what)
		noun = _("record") if count == 1 else _("records")
		return _("Will update {0} {1} {2}: {3}.").format(count, doctype, noun, what)
	if count is None:
		if fixed:
			return _("Will create {0} drafts with these fixed values: {1}.").format(doctype, fixed)
		return _("Will create {0} drafts.").format(doctype)
	noun = _("draft") if count == 1 else _("drafts")
	if fixed:
		return _("Will create {0} {1} {2} with these fixed values: {3}.").format(count, doctype, noun, fixed)
	return _("Will create {0} {1} {2}.").format(count, doctype, noun)


def render(title: str, run: str, entries: list[dict], lines: list[str], skipped: int) -> str:
	"""The web card: what happens, then every change's values in full, each in a fenced block,
	so Markdown in a value is shown as text and never hides or changes what is written."""
	out = [_("Routine {0}, run {1}.").format(_md(title), run), ""]
	out += [f"- {_md(line)}" for line in lines]
	if skipped:
		out.append(
			f"- {_('{0} item(s) failed a check and are not here. See the run exceptions.').format(skipped)}"
		)
	for n, entry in enumerate(entries, start=1):
		out += ["", f"**{_('Change {0}').format(n)}**"]
		for field, value in entry["shown"].items():
			out += ["", f"{_md(field)}:", _fenced(value)]
	return "\n".join(out)


def _fenced(value) -> str:
	if value is None:
		text = "(empty)"
	elif isinstance(value, str):
		text = value
	else:
		text = json.dumps(value, default=str, ensure_ascii=False)
	return f"```text\n{text}\n```"


def _md(text) -> str:
	"""One line of label text with Markdown punctuation escaped and ``<`` ``>`` shown as single
	angle quotes, so the HTML filter leaves the card as built. Labels are never written."""
	value = " ".join(str(text or "").split()).replace("<", "‹").replace(">", "›")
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


def snapshot(state: dict) -> tuple[int | None, dict | None]:
	"""``(step_no, snapshot)`` of the run's plan, or ``(None, None)``."""
	plans = state.get(GATE_KEY) or {}
	if not plans:
		return None, None
	no = max(int(k) for k in plans)
	snap = plans.get(str(no))
	return (no, snap) if isinstance(snap, dict) else (None, None)


def planned(ctx: StepContext, step: str) -> list[dict]:
	"""The changes this write step makes: its entries of the plan, minus the ones the recheck
	skipped. With "Ask me first" only after the request is Approved by the approver and the
	plan is the one the card showed."""
	_no, snap = snapshot(ctx.state)
	if not isinstance(snap, dict):
		raise StepError("not_prepared", NOT_PREPARED)
	skipped = set(snap.get("skipped") or [])
	entries = [
		e for k, e in enumerate(snap.get("items") or []) if e.get("step") == ctx.step_no and k not in skipped
	]
	if not entries or not snap.get("ask"):
		return entries
	# system context: the request of this run, read to bind the plan to it
	request = frappe.db.get_value(
		APPROVAL, snap.get("request"), ["status", "decided_by", "routine_run", "context_md"], as_dict=True
	)
	if not request or request.status != "Approved" or request.routine_run != snap.get("run"):
		raise StepError("not_approved", NO_APPROVAL)
	if request.decided_by != ctx.state.get(APPROVER_KEY):
		raise StepError("not_approved", NO_APPROVAL)
	expected = digest(snap["request"], snap["run"], snap.get("items") or [], request.context_md or "")
	if expected != snap.get("digest"):
		raise StepError("not_approved", CHANGED)
	return entries


def match_saved(row: dict, entry: dict) -> str | None:
	"""None when ``entry``'s call is exactly what the saved step ``row`` allows: its tool, its
	record type, its target and only its fields. Else the plain reason it is refused."""
	params, step = _params(row), row.get("step")
	tool, args = entry.get("tool"), entry.get("args") if isinstance(entry.get("args"), dict) else {}
	if step not in WRITE_TOOLS or tool != WRITE_TOOLS[step]:
		return _("it is another action than the saved step")
	if args.get("doctype") != params.get("doctype"):
		return _("it changes another kind of record than the saved step")
	allowed = {f for f in params.get("fields") or [] if f != params.get("name_from")} | set(
		params.get("defaults") or {}
	)
	if step == "erp.send_email":
		extra = set(args) - EMAIL_KEYS
		if extra:
			return _("it sets {0}, which the saved step does not").format(sorted(extra)[0])
		if params.get("to") and args.get("recipients") != params["to"]:
			return _("it sends to another address than the saved step")
		return _target_problem(params, args, entry)
	values = args.get("values") if step == "erp.create_draft" else args.get("changes")
	if not isinstance(values, dict):
		return _("it has no values")
	extra = sorted(set(values) - allowed)
	if extra:
		return _("it sets {0}, which the saved step does not").format(extra[0])
	if step == "erp.update":
		return _target_problem(params, args, entry)
	return None


def _target_problem(params: dict, args: dict, entry: dict) -> str | None:
	if params.get("name") and args.get("name") != params["name"]:
		return _("it changes another record than the saved step")
	if entry.get("target") and args.get("name") != entry["target"]:
		return _("it changes another record than the one prepared")
	return None


def recheck(state: dict) -> list[str]:
	"""Before an approved plan is written: each target must still be as it was when the card
	was made (same ``modified``, still there for the run person). A change whose record moved
	on is skipped (``skipped`` of the snapshot) and gets one plain line, which is returned.
	Run as the routine owner."""
	_no, snap = snapshot(state)
	if not isinstance(snap, dict):
		return []
	entries = snap.get("items") or []
	by_type: dict[str, set] = {}
	for entry in entries:
		if entry.get("check"):
			by_type.setdefault(entry["check"]["doctype"], set()).add(entry["check"]["name"])
	now = _modified(by_type)
	skipped, lines = set(snap.get("skipped") or []), []
	for k, entry in enumerate(entries):
		check = entry.get("check")
		if not check or k in skipped:
			continue
		if now.get((check["doctype"], check["name"])) != check.get("modified"):
			skipped.add(k)
			lines.append(
				_("{0} {1} changed after the card was sent, so its change was skipped.").format(
					check["doctype"], check["name"]
				)
			)
	snap["skipped"] = sorted(skipped)
	return lines
