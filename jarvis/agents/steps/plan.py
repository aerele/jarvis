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

import copy
import hashlib
import json
import re

import frappe
from frappe import _

from jarvis.agents import run_checks
from jarvis.agents.steps import (
	APPROVER_KEY,
	CHAIN_KEY,
	COMMITTED_KEY,
	CONTEXT,
	GATE_KEY,
	NOTES_KEY,
	READ_KEY,
	SOURCES_KEY,
	STEPS_KEY,
	StepContext,
	StepError,
	a_type,
	as_items,
)
from jarvis.tools._preview_sandbox import preview_sandbox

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
WRITE_TOOLS = {
	"erp.create_draft": "create_doc",
	"erp.update": "update_doc",
	"erp.send_email": "send_email",
	# find by key, then create_doc (none found) or update_doc (one, ``when_found: update``)
	"erp.upsert": "create_doc",
	# one call of one connected app for each item (``steps.app_act``); sent by the step itself,
	# never by ``dispatch_confirmed``, so the broker's own checks and its audit rows apply
	"app.act": "call_connector",
}
# Write steps whose result (``{doctype, name, made}`` per item) a later write may use (1i-2).
CHAIN_STEPS = ("erp.create_draft", "erp.update", "erp.upsert")
# The most item rows one record may get (1i-3, SQ16).
MAX_ROWS = 100
# What a chained value is in a prepared change until it is filled, just before its write.
SLOT = "from_write"
FETCH_STEPS = ("erp.list", "erp.get")
# The steps whose answer is text from outside (``step_registry.OUTSIDE_STEPS``; not imported: that
# module imports this one). Their items are traced like fetched records, for never twice per item.
OUTSIDE_STEPS = ("app.read", "file.read")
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
	"""Per item of ``ctx.items(ref)``, the fetched records (and, SE3, the items of an app read)
	it came from as ``[ref, index]`` pointers; None when the lineage is unknown. ``build`` keeps
	the app read pointers apart: they only say which outside text an item follows."""
	recorded = (ctx.state.get(SOURCES_KEY) or {}).get(ref)
	if recorded is not None:
		return _viewed(ctx, ref, recorded[: ctx.max_items])
	if _producer(ctx.state, ref.split(".", 1)[0]) in (*FETCH_STEPS, *OUTSIDE_STEPS):
		full = as_items(_resolve(ctx.state, ref))[: ctx.max_items]
		return _viewed(ctx, ref, [[[ref, i]] for i in range(len(full))])
	return None


def _viewed(ctx: StepContext, ref: str, per_item: list) -> list:
	"""``per_item`` of the full list, for the items the step takes (``steps.when``). A pointer
	keeps the place in the full list, so it never names another record."""
	return pick(per_item, ctx.view[1]) if ctx.view and ctx.view[0] == ref else per_item


def pick(src: list | None, indexes) -> list:
	"""The sources of the kept items (``[]`` for each when the lineage is unknown)."""
	return [(src[i] if src and i < len(src) else []) for i in indexes]


def read_names(ctx: StepContext, ref: str) -> list | None:
	"""Per item of ``ref``, the records a lookup read for it (``{doctype: [names]}``), or None."""
	recorded = (ctx.state.get(READ_KEY) or {}).get(ref)
	return _viewed(ctx, ref, recorded[: ctx.max_items]) if isinstance(recorded, list) else None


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
	out = {
		"change": _("Change"),
		"subject": _("Subject"),
		"text": _("Text"),
		"from_outside": _("Came from outside text"),
	}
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
			df = meta.get_field(key) if meta else None
			if isinstance(value, list) and df and df.fieldtype == "Table":
				names |= _row_links(df.options, value)
				continue
			if not isinstance(value, str) or not value:
				continue
			if key == "name" or (df and df.fieldtype in LINK_TYPES):
				names.add(value)
	return names


def _row_links(child: str, rows: list) -> set:
	"""The Link values in the rows of a child table of a fetched record: records it names."""
	meta = frappe.get_meta(child) if child and frappe.db.exists("DocType", child) else None
	names = set()
	for row in rows:
		for key, value in row.items() if isinstance(row, dict) and meta else ():
			df = meta.get_field(key)
			if isinstance(value, str) and value and df and df.fieldtype in LINK_TYPES:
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
	return (
		params.get("input_from" if row.get("step") in ("erp.send_email", "app.act") else "values_from") or ""
	)


# Building the plan


def build(ctx: StepContext) -> list[dict]:
	"""The changes ``[{step, i, tool, args, shown, target, check}]`` of every write step from
	``ctx.step_no`` on, items already committed by this run's lineage left out, and (SE3) items
	of an app read whose own text an earlier run handled. An item that
	fails a check goes to ``ctx.exceptions``; one whose think answer names another target goes
	there as ``differs`` and to the run notes. Past ``MAX_CHANGES`` an item is left for the
	next run, with an exception and one note."""
	committed = set(ctx.state.get(COMMITTED_KEY) or [])
	metas: dict = {}
	entries: list[dict] = []
	over = 0
	chains = chain_outs(ctx.state)
	from jarvis.agents import outside_text
	from jarvis.agents.steps import when

	words = None  # where outside text came from, found once the first write step follows it
	handled: set | None = None  # item keys earlier runs handled, read once for the first outside step
	seen: dict = {}  # the creates kept so far, so a repeat is set aside (C2, ``run_checks``)
	for row in write_rows(ctx.state, ctx.step_no):
		no, params = int(row["step_no"]), _params(row)
		outside = None
		if outside_text.fed(ctx.state, row):
			words = words or outside_text.source_words(ctx.state, ctx.routine)
			outside = outside_text.from_words(words)
			if handled is None:
				# a test run never skips (it shows the whole plan, as its ``repeat`` check does)
				handled = set() if ctx.test else outside_text.handled_items(ctx.state, ctx.routine, ctx.run)
		source = source_of(row)
		src = sources(ctx, source)
		caps = _caps(row)
		path = when.kept(ctx, row)
		for i, item in enumerate(ctx.items(source)):
			if f"{no}:{i}" in committed or (path is not None and i not in path):
				continue
			pointers = src[i] if src and i < len(src) else []
			if outside and handled and _handled_before(ctx.state, pointers, handled):
				continue  # SE3: this item's own text was handled by an earlier run
			pointers = [p for p in pointers if not _outside_pointer(ctx.state, p)]
			plan = _Item(row["step"], no, params, item, _record_of(ctx, pointers), caps)
			plan.chains = chains
			plan.outside = outside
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
			elif earlier := run_checks.same_create(seen, {"step": no, "i": i, **entry}):
				_set_aside_repeat(ctx, no, i, entry, earlier)
			elif len(entries) < MAX_CHANGES:
				entries.append({"step": no, "i": i, **entry})
				run_checks.remember(seen, entries[-1])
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


def _outside_pointer(state: dict, pointer) -> bool:
	"""True for a ``[ref, index]`` pointer into the answer of an ``app.read`` step."""
	if not isinstance(pointer, list) or len(pointer) != 2 or not isinstance(pointer[0], str):
		return False
	return _producer(state, pointer[0].split(".", 1)[0]) in OUTSIDE_STEPS


def _handled_before(state: dict, pointers: list, handled: set) -> bool:
	"""SE3, never twice per item: True when the item follows app read text, and every app item it
	came from was already handled by an earlier run (``outside_text.handled_items``). An item with no
	traced app item (no lineage, or a web call's data) is never held back here."""
	from jarvis.agents import outside_text

	keys = []
	for pointer in pointers or []:
		if not _outside_pointer(state, pointer):
			continue
		items = as_items(_resolve(state, pointer[0]))
		index = pointer[1]
		if not isinstance(index, int) or not 0 <= index < len(items):
			return False
		if items[index] in (None, "", {}, []):
			continue
		keys.append(outside_text.item_key(items[index]))
	return bool(keys) and all(key in handled for key in keys)


def _set_aside_repeat(ctx: StepContext, no: int, i: int, entry: dict, earlier: dict) -> None:
	"""C2: a create that repeats one this run already planned is set aside, with a plain reason."""
	doctype = (entry.get("args") or {}).get("doctype")
	where = _("item {0}").format(earlier["i"] + 1)
	if earlier["step"] != no:
		where = _("item {0} of step {1}").format(earlier["i"] + 1, earlier["step"])
	reason = _("The same {0} is already planned in this run ({1}).").format(doctype, where)
	ctx.exceptions.append({"step_no": no, "item": i, "code": "duplicate", "errors": [reason]})
	note(
		ctx.state,
		_("Item {0}: the same {1} is already planned in this run ({2}).").format(i + 1, doctype, where),
	)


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
		# ``{out: doctype}`` of the write steps a value may be chained from (``chain_outs``).
		self.chains: dict = {}
		# "from the web call" when this step follows text from outside: the card marks each value.
		self.outside: str | None = None

	def build(self) -> dict | None:
		if not isinstance(self.item, dict):
			self.errors.append(_("The item is not a record."))
			return None
		if self.step == "erp.send_email":
			return self._email()
		if self.step == "app.act":
			from jarvis.agents.steps import app_act

			return app_act.build(self)
		values = self._values()
		if values is None:
			return None
		if self.step == "erp.upsert":
			return self._upsert(values)
		chained = self._chained()
		if self.step == "erp.create_draft":
			rows = self._rows()
			if rows is None:
				return None
			self.args = {"doctype": self.doctype, "values": {**values, **rows, **chained}}
			shown = {**values, **rows, **_chain_words(chained, self.chains)}
			return self._entry(_("Create {0}").format(a_type(self.doctype)), shown, None)
		target = self._target("name_from", "name")
		if target is None:
			return None
		changes = {k: v for k, v in values.items() if k != self.params.get("name_from")}
		if not changes and not chained:
			self.errors.append(_("The item has nothing to change."))
			return None
		self.args = {"doctype": self.doctype, "name": target, "changes": {**changes, **chained}}
		shown = {**changes, **_chain_words(chained, self.chains)}
		return self._entry(
			_("Update {0} {1}").format(self.doctype, _target_words(target, self.chains)), shown, target
		)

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

	def _chained(self) -> dict:
		"""``{field: slot}`` for each ``from_write`` field: the record an earlier write step made
		for this same item, filled just before the write (``fill_chain``)."""
		return {field: {SLOT: ref} for field, ref in (self.params.get("from_write") or {}).items()}

	def _rows(self) -> dict | None:
		"""``{table: [row, ...]}`` from the item's list ``rows_from`` (1i-3): only the step's row
		fields, plain values within the caps, every Link to a record this routine read, at most
		``MAX_ROWS``. ``{}`` when the step sets no rows."""
		spec = self.params.get("rows")
		if not isinstance(spec, dict):
			return {}
		table, key, fields = spec.get("table"), spec.get("rows_from"), spec.get("fields") or []
		given = self.item.get(key)
		if not isinstance(given, list) or not given:
			self.errors.append(_("The item has no rows in {0}.").format(key))
			return None
		if len(given) > MAX_ROWS:
			self.errors.append(_("The item has more than {0} rows.").format(MAX_ROWS))
			return None
		child = frappe.get_meta(self.doctype).get_field(table).options
		caps = _field_caps(child, fields)
		rows = []
		for n, row in enumerate(given, start=1):
			if not isinstance(row, dict):
				self.errors.append(_("Row {0} is not a record.").format(n))
				return None
			values = {f: row[f] for f in fields if f in row and not is_system_field(f)}
			bad = [f for f, v in values.items() if not isinstance(v, _PLAIN)]
			if bad:
				self.errors.append(_("Row {0}: {1} is not plain text or a number.").format(n, bad[0]))
				return None
			for field, value in values.items():
				self._cap(field, value, caps)
			_check_links(child, values, self.names, self.errors, where=_("Row {0}: ").format(n))
			rows.append(values)
		return None if self.errors else {table: rows}

	def _upsert(self, values: dict) -> dict | None:
		"""Find the one record whose ``key`` fields have the item's values, as the run person
		(1i-4): none, create it; one, use it as it is (``when_found: use``, or it is submitted)
		or set only ``fields`` (``when_found: update``); two or more, the item is set aside."""
		key = self._key_values()
		if key is None:
			return None
		found = _find(self.doctype, key, self.errors)
		if found is None:
			return None
		words = ", ".join(f"{k} {v}" for k, v in key.items())
		if len(found) > 1:
			self.errors.append(_("{0} {1} records have {2}.").format(len(found), self.doctype, words))
			return None
		chained = self._chained()
		if not found:
			rows = self._rows()
			if rows is None:
				return None
			made = {**values, **key}
			self.args = {"doctype": self.doctype, "values": {**made, **rows, **chained}}
			shown = {**made, **rows, **_chain_words(chained, self.chains)}
			entry = self._entry(_("Create {0} ({1})").format(a_type(self.doctype), words), shown, None)
			return {**entry, "action": "create", "key": key}
		name, docstatus = found[0]["name"], found[0]["docstatus"]
		if self.params.get("when_found") != "update" or docstatus:
			self.tool = None
			self.args = {"doctype": self.doctype, "name": name}
			entry = self._entry(_("Use {0} {1} ({2})").format(self.doctype, name, words), {}, name)
			return {**entry, "action": "use", "key": key}
		changes = {k: v for k, v in values.items() if k not in key}
		if not changes and not chained:
			self.tool = None
			self.args = {"doctype": self.doctype, "name": name}
			entry = self._entry(_("Use {0} {1} ({2})").format(self.doctype, name, words), {}, name)
			return {**entry, "action": "use", "key": key}
		self.tool = "update_doc"
		self.args = {"doctype": self.doctype, "name": name, "changes": {**changes, **chained}}
		shown = {**changes, **_chain_words(chained, self.chains)}
		entry = self._entry(_("Update {0} {1}").format(self.doctype, name), shown, name)
		return {**entry, "action": "update", "key": key}

	def _key_values(self) -> dict | None:
		"""``{record field: value}`` of the upsert key. With ``when_found: update`` the values come
		from the FETCHED record the item came from (a key that may pick a record to change must
		not come from the model); else from the item."""
		update = self.params.get("when_found") == "update"
		out = {}
		for field, item_key in (self.params.get("key") or {}).items():
			if update:
				if self.record is None:
					self.errors.append(_("The item has no record it came from, so its key is not known."))
					return None
				value = self.record.get(item_key)
				if item_key in self.item and self.item[item_key] != value:
					self.refused.append(
						_("Step {0}: the model gave {1} instead of {2}, so this change was refused.").format(
							self.no, _short(self.item[item_key]), _short(value)
						)
					)
					return None
			else:
				value = self.item.get(item_key)
			if value in (None, "") or not isinstance(value, _PLAIN) or isinstance(value, bool):
				self.errors.append(_("The item has no {0}.").format(item_key))
				return None
			self._cap(field, value)
			out[field] = value
		_check_links(self.doctype, out, self.names, self.errors)
		return None if self.errors else out

	def _target(self, param: str, fixed: str) -> str | dict | None:
		"""The fixed record name, or the field ``param`` of the fetched record. A think answer
		that carries the same key with another value is refused (``differs``). ``param`` may name
		an earlier write step's result (``so.name``): the record that step made for this item
		(a slot, filled just before the write)."""
		if isinstance(self.params.get(fixed), str) and self.params[fixed].strip():
			target = self.params[fixed].strip()
		else:
			key = self.params.get(param)
			if isinstance(key, str) and key.partition(".")[0] in self.chains:
				return {SLOT: key}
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
		if isinstance(to, dict) or not plain_address(to):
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
		head = _("Email {0} about {1} {2}").format(to, self.doctype, _target_words(about, self.chains))
		return self._entry(head, {"subject": subject, "text": body}, about)

	def _cap(self, field: str, value, caps: dict | None = None) -> None:
		limit = (self.caps if caps is None else caps).get(field, FIELD_MAX)
		if _length(value) > limit:
			self.errors.append(_("{0} is too long: at most {1} characters.").format(field, limit))
		elif not _showable(value):
			self.errors.append(
				_("{0} has < or > or a line starting with ```, which the card cannot show exactly.").format(
					field
				)
			)

	def _entry(self, head: str, values: dict, target) -> dict:
		# What the recheck compares: the target (update, the record an email is about), or for a
		# draft the fetched record it is made from. A target an earlier write makes in this run
		# does not exist yet: nothing to compare.
		if isinstance(target, dict):
			check = None
		elif target:
			check = {"doctype": self.doctype, "name": target, "modified": None}
		else:
			check = {**self.source, "modified": None} if self.source else None
		shown = {"change": head, **values}
		if self.outside:
			# Every value the item brings follows the outside text; only the step's fixed
			# ``defaults`` are the person's own. Named per value, so the card never says "all fine".
			fixed = self.params.get("defaults") or {}
			marked = [k for k in values if k not in fixed]
			if marked:
				shown["from_outside"] = f"{', '.join(marked)} ({self.outside})"
		return {
			"tool": self.tool,
			"args": self.args,
			"shown": shown,
			"target": target,
			"check": check,
		}


def chain_outs(state: dict) -> dict:
	"""``{out: doctype}`` of the run's write steps whose result a later write may use."""
	out = {}
	for row in state.get(STEPS_KEY) or []:
		name = (row.get("out") or "").strip()
		if name and row.get("step") in CHAIN_STEPS:
			out[name] = _params(row).get("doctype")
	return out


def _chain_words(chained: dict, chains: dict) -> dict:
	return {field: _target_words(slot, chains) for field, slot in chained.items()}


def _target_words(target, chains: dict) -> str:
	"""A target as the card shows it: the record name, or "(the new Sales Order from so)"."""
	if not isinstance(target, dict):
		return target
	out = str(target.get(SLOT) or "").partition(".")[0]
	return _("(the {0} made for this item as {1})").format(chains.get(out) or _("record"), out)


def _find(doctype: str, key: dict, errors: list) -> list | None:
	"""The records of ``doctype`` whose fields equal ``key``, as the session user (at most 3)."""
	try:
		return frappe.get_list(
			doctype, filters=key, fields=["name", "docstatus"], limit=3, order_by="name asc"
		)
	except frappe.PermissionError:
		frappe.clear_last_message()
		errors.append(_("You may not read {0} records, so the step cannot look one up.").format(doctype))
		return None


def _field_caps(doctype: str, fields) -> dict:
	meta = frappe.get_meta(doctype)
	caps = {}
	for field in fields or []:
		df = meta.get_field(field)
		caps[field] = BODY_MAX if df and df.fieldtype in LONG_TEXT_TYPES else FIELD_MAX
	return caps


def _short(value) -> str:
	text = value if isinstance(value, str) else json.dumps(value, default=str)
	return text[:80]


def _audit_refused(ctx: StepContext, step: str, plan: _Item) -> None:
	"""A change the model steered away from the saved step: one refused audit row."""
	from jarvis import agent_audit

	agent_audit.record_write(
		actor=ctx.run_user,
		tool=plan.tool or WRITE_TOOLS[step],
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
	if row["step"] == "app.act":
		return {}
	return _field_caps(params["doctype"], [*(params.get("fields") or []), *(params.get("key") or {})])


def _check_links(doctype: str, values: dict, names: set, errors: list, where: str = "") -> None:
	"""A Link value an item writes must name a record this routine read."""
	meta = frappe.get_meta(doctype)
	for field, value in values.items():
		df = meta.get_field(field)
		if df and df.fieldtype in LINK_TYPES and value not in (None, "") and value not in names:
			errors.append(
				where + _("{0} names {1}, which is not a record this routine read.").format(field, value)
			)


# Set aside before the model


def needed_fields(ctx: StepContext) -> list[str]:
	"""The fields of the FETCHED record that a later write step takes its target or recipient
	from (``name_from``, ``to_from``), when this think step's output feeds that write step. A write
	with a condition is left out: an item without the field may be on the other path, and ``build``
	sets aside the one that is not."""
	from jarvis.agents.steps import when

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
		if when.has(params):
			continue
		for param, fixed in (("to_from", "to"), ("name_from", "name")):
			key = params.get(param)
			if isinstance(key, str) and key and not params.get(fixed) and key not in fields:
				fields.append(key)
		for key in (params.get("args_from") or {}).values():
			if isinstance(key, str) and key and key not in fields:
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
	from jarvis.agents.steps import when

	lines = []
	rows = sorted(state.get(STEPS_KEY) or [], key=lambda r: int(r.get("step_no") or 0))
	for row in write_rows(state, from_no):
		count = sum(1 for e in entries if e["step"] == int(row["step_no"]))
		path = when.words(_params(row), [r for r in rows if int(r["step_no"]) < int(row["step_no"])])
		lines.append(" ".join(filter(None, (will_line(row["step"], _params(row), count), path))))
	return lines


def will_line(step: str, params: dict, count: int | None = None) -> str:
	"""The plain line for one write step. ``count`` is the number of changes; None (a routine
	being saved, nothing fetched yet) leaves the number out."""
	doctype = params.get("doctype") or ""
	if step == "app.act":
		from jarvis.agents.steps import app_act

		return app_act.will_line(params, count)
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
	if step == "erp.upsert":
		key = ", ".join((params.get("key") or {}).keys())
		if count is None:
			return _("Will find each {0} by {1}, or create it.").format(doctype, key)
		return _("Will find or create {0} {1} records by {2}.").format(count, doctype, key)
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


# The money cap (BASE-6)

# The amount of a record, in order (G11): its grand total, else its paid amount. Each is read in
# company currency first (``base_<field>``) when the record type has that field and it is set.
MONEY_FIELDS = ("grand_total", "paid_amount")
AGENT = "Jarvis User Agent"
CAP_FIELD = "money_cap"
OVER_CAP = "Above the money cap of {0} for this agent: {1}."
CAP_UNKNOWN = "The amount could not be worked out, so this change needs your answer (money cap {0})."


def money_cap(agent: str | None) -> float:
	"""The agent's money cap; 0 (off) when not set, not positive, or the field does not exist
	yet (code before migrate: nobody could have set one)."""
	if not agent or not frappe.get_meta(AGENT).has_field(CAP_FIELD):
		return 0.0
	cap = frappe.utils.flt(frappe.db.get_value(AGENT, agent, CAP_FIELD))
	return cap if cap > 0 else 0.0


def over_cap(entries: list[dict], cap: float) -> list[str]:
	"""One plain line per prepared change whose amount is above ``cap`` (or cannot be worked
	out, for a record type that carries an amount): such a change waits for the owner's answer,
	even in a routine set to "Run by itself". ``[]`` when the cap is off or nothing is over it.
	Run as the run person (each amount is read with their permissions); nothing is saved."""
	if not cap or cap <= 0:
		return []
	lines = []
	for n, entry in enumerate(entries, start=1):
		if line := cap_line(entry, cap):
			lines.append(_("Change {0}: {1}").format(n, line))
	return lines


def cap_line(entry: dict, cap: float, *, priceable: bool = True) -> str | None:
	"""The plain line for ONE prepared change that is above ``cap`` or whose amount cannot be
	worked out, else None. A routine's plan (``over_cap``) and a user agent's chat write
	(``agents.chat_money_cap``) both ask through this one rule. ``priceable=False``: the caller
	knows the amount cannot be told from the call (a record made from another one), so it counts
	as unknown without a calculation."""
	doctype = (entry.get("args") or {}).get("doctype")
	if entry.get("tool") not in ("create_doc", "update_doc") or not _has_money(doctype):
		return None
	# A submittable record type that carries money in another total (Journal Entry,
	# Stock Entry) is not priced: its amount is unknown, so it asks.
	amount, currency = amount_of(entry) if priceable and _known_total(doctype) else (None, None)
	if amount is None:
		return _(CAP_UNKNOWN).format(_money(cap, currency))
	if abs(amount) > cap:
		return _(OVER_CAP).format(_money(cap, currency), _money(abs(amount), currency))
	return None


def _has_money(doctype: str | None) -> bool:
	"""True for a record type the cap looks at: one with a total in ``MONEY_FIELDS``, or a
	submittable one with any Currency field (security review finding 5: its total is
	elsewhere, so its amount counts as unknown and the change asks)."""
	if not doctype or not frappe.db.exists("DocType", doctype):
		return False
	meta = frappe.get_meta(doctype)
	if any(meta.has_field(f) for f in MONEY_FIELDS):
		return True
	return bool(meta.is_submittable) and any(df.fieldtype == "Currency" for df in meta.fields)


def _known_total(doctype: str) -> bool:
	meta = frappe.get_meta(doctype)
	return any(meta.has_field(f) for f in MONEY_FIELDS)


def amount_of(entry: dict) -> tuple[float | None, str | None]:
	"""``(amount, currency)`` of one prepared create or update, worked out WITHOUT saving: a new
	record (``frappe.new_doc``) or the stored one with the change applied, then the record type's
	own ``set_missing_values`` and ``calculate_taxes_and_totals`` when it has them. In company
	currency when the record has a base total. ``(None, None)`` when it cannot be worked out (a
	read the run person may not make, a calculation that fails)."""
	args = entry.get("args") or {}
	doctype = args.get("doctype")
	try:
		# SE6: ``set_missing_values`` of some record types reads and writes (a counter, a lookup
		# cache, a job). The whole pricing runs inside the preview sandbox, which rolls the rows back
		# and drops jobs and after-commit callbacks; a bare savepoint did neither.
		with preview_sandbox():
			doc = _priced_doc(entry.get("tool"), doctype, args)
			return (None, None) if doc is None else _read_amount(doc)
	except Exception:
		frappe.clear_last_message()
		frappe.logger("jarvis.agents").info(f"money cap: no amount for a {doctype}", exc_info=True)
		return None, None


def _priced_doc(tool: str, doctype: str, args: dict):
	# A copy: Frappe adds keys (``doctype``) to the child rows it is given, and the plan must
	# stay exactly as prepared (it is the card and its digest).
	if tool == "create_doc":
		values = _without_slots(copy.deepcopy(args.get("values") or {}))
		doc = frappe.new_doc(doctype)
	else:
		values = _without_slots(copy.deepcopy(args.get("changes") or {}))
		if not frappe.db.exists(doctype, args.get("name")):
			return None
		# A Document, not a read: the totals are its own methods (``calculate_taxes_and_totals``).
		doc = frappe.get_doc(doctype, args.get("name"))
		if not frappe.has_permission(doctype, "read", doc=doc):
			return None
	doc.update(values)
	if hasattr(doc, "set_missing_values"):
		doc.set_missing_values()
	if hasattr(doc, "calculate_taxes_and_totals"):
		doc.calculate_taxes_and_totals()
	return doc


def _read_amount(doc) -> tuple[float | None, str | None]:
	"""The amount in company currency: the base total when the record has one and it is set,
	else the plain total when the record's own currency is the company's (or the record names
	no currency at all). A total in another currency with no base total, or in a currency
	when the company's is not known, is not compared: ``(None, None)``, so the change asks (a
	foreign amount must never pass the cap by its smaller number). The cap is a number in the
	company's currency."""
	meta = doc.meta
	company = _company_currency(doc)
	own = doc.get("currency") or doc.get("paid_from_account_currency")
	for field in MONEY_FIELDS:
		if not meta.has_field(field):
			continue
		base = f"base_{field}"
		if meta.has_field(base) and frappe.utils.flt(doc.get(base)):
			return frappe.utils.flt(doc.get(base)), company
		if doc.get(field) in (None, ""):
			continue
		if own and own != company:
			return None, None
		return frappe.utils.flt(doc.get(field)), company or own
	return None, None


def _company_currency(doc) -> str | None:
	company = doc.get("company")
	return frappe.get_cached_value("Company", company, "default_currency") if company else None


def _without_slots(values: dict) -> dict:
	"""A chained value (``{from_write: ...}``) is not filled before the plan: it is left out."""
	return {k: v for k, v in values.items() if not _has_slot(v)}


def _money(value: float, currency: str | None) -> str:
	return frappe.utils.fmt_money(value, currency=currency)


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


def parents(state: dict, entries: list[dict]) -> list[list[int]]:
	"""For each change, the indexes of the changes it is built on: the earlier write of the same item
	whose record it names (``from_write``, ``name_from``). A change left out takes these with it."""
	rows = {int(r.get("step_no") or 0): r for r in state.get(STEPS_KEY) or []}
	made_by = {(r.get("out") or "").strip(): no for no, r in rows.items() if (r.get("out") or "").strip()}
	at = {(e.get("step"), e.get("i")): k for k, e in enumerate(entries)}
	out = []
	for entry in entries:
		params = _params(rows.get(entry.get("step")) or {})
		refs = list((params.get("from_write") or {}).values())
		if isinstance(params.get("name_from"), str) and isinstance(entry.get("target"), dict):
			refs.append(params["name_from"])
		steps = {made_by.get(str(ref).partition(".")[0]) for ref in refs}
		found = {at.get((no, entry.get("i"))) for no in steps if no}
		out.append(sorted(k for k in found if k is not None))
	return out


def with_dependents(state: dict, entries: list[dict], left: set[int]) -> set[int]:
	"""``left`` plus every change that is built on one of them (entries are in step order)."""
	left = set(left)
	for k, needs in enumerate(parents(state, entries)):
		if left.intersection(needs):
			left.add(k)
	return left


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


def match_saved(row: dict, entry: dict, chained: dict | None = None) -> str | None:
	"""None when ``entry``'s call is exactly what the saved step ``row`` allows: its tool, its
	record type, its target and only its fields (item rows: only its table, at most ``MAX_ROWS``
	rows, only its row fields, plain values). Else the plain reason it is refused. ``chained`` is
	``{field or "__target__": name}``: what each chained value must be for this item (the record
	the earlier write made), after ``fill_chain``; a value still unfilled is refused."""
	params, step = _params(row), row.get("step")
	tool, args = entry.get("tool"), entry.get("args") if isinstance(entry.get("args"), dict) else {}
	chained = chained or {}
	if step not in WRITE_TOOLS or tool != _tool_of(step, entry):
		return _("it is another action than the saved step")
	if step == "app.act":
		from jarvis.agents.steps import app_act

		return app_act.problem(params, entry)
	if args.get("doctype") != params.get("doctype"):
		return _("it changes another kind of record than the saved step")
	if _has_slot(args):
		return _("it has a value that was not filled")
	name_from = params.get("name_from")
	if isinstance(name_from, str) and "." in name_from and not params.get("name"):
		# The target is the record an earlier write made for this item: required, and exact.
		if "__target__" not in chained or args.get("name") != chained["__target__"]:
			return _("it changes another record than the one the chain made")
	key = params.get("key") or {}
	allowed = {f for f in params.get("fields") or [] if f != params.get("name_from")} | set(
		params.get("defaults") or {}
	)
	chain_fields = set(params.get("from_write") or {})
	if step == "erp.send_email":
		extra = set(args) - EMAIL_KEYS
		if extra:
			return _("it sets {0}, which the saved step does not").format(sorted(extra)[0])
		if params.get("to") and args.get("recipients") != params["to"]:
			return _("it sends to another address than the saved step")
		return _target_problem(params, args, entry)
	creates = tool == "create_doc"
	values = args.get("values") if creates else args.get("changes")
	if not isinstance(values, dict):
		return _("it has no values")
	table = (params.get("rows") or {}).get("table") if creates else None
	extra = sorted(set(values) - allowed - chain_fields - (set(key) if creates else set()) - {table})
	if extra:
		return _("it sets {0}, which the saved step does not").format(extra[0])
	for field in chain_fields & set(values):
		if field not in chained or values[field] != chained[field]:
			return _("it sets {0} to another record than the one the chain made").format(field)
	if table and table in values and (problem := _rows_problem(params["rows"], values[table])):
		return problem
	if step == "erp.upsert":
		return _upsert_problem(params, entry, values, key)
	if step == "erp.update":
		return _target_problem(params, args, entry)
	return None


def _tool_of(step: str, entry: dict) -> str | None:
	"""The tool a prepared change of ``step`` may call: an upsert creates or updates."""
	if step == "erp.upsert":
		return {"create": "create_doc", "update": "update_doc"}.get(entry.get("action"))
	return WRITE_TOOLS[step]


def _upsert_problem(params: dict, entry: dict, values: dict, key: dict) -> str | None:
	if entry.get("action") == "update":
		if params.get("when_found") != "update":
			return _("it changes a found record, which the saved step does not")
		if set(values) & set(key):
			return _("it changes the fields it finds the record by")
		if entry.get("target") and (entry.get("args") or {}).get("name") != entry["target"]:
			return _("it changes another record than the one prepared")
		return None
	recorded = entry.get("key") or {}
	if set(recorded) != set(key) or any(values.get(f) != v for f, v in recorded.items()):
		return _("it creates a record with other key values than the ones it looked for")
	return None


def _rows_problem(spec: dict, rows) -> str | None:
	if not isinstance(rows, list) or not rows:
		return _("its rows are not a list")
	if len(rows) > MAX_ROWS:
		return _("it has more than {0} rows").format(MAX_ROWS)
	fields = set(spec.get("fields") or [])
	for row in rows:
		if not isinstance(row, dict):
			return _("a row is not a record")
		extra = sorted(set(row) - fields)
		if extra:
			return _("a row sets {0}, which the saved step does not").format(extra[0])
		if any(not isinstance(v, _PLAIN) for v in row.values()):
			return _("a row has a value that is not plain")
	return None


def _has_slot(node) -> bool:
	if isinstance(node, dict):
		return SLOT in node or any(_has_slot(v) for v in node.values())
	if isinstance(node, list):
		return any(_has_slot(v) for v in node)
	return False


def _target_problem(params: dict, args: dict, entry: dict) -> str | None:
	if params.get("name") and args.get("name") != params["name"]:
		return _("it changes another record than the saved step")
	if isinstance(entry.get("target"), str) and entry["target"] and args.get("name") != entry["target"]:
		return _("it changes another record than the one prepared")
	return None


# Chained writes (1i-2)


def fill_chain(state: dict, row: dict, index: int, entry: dict) -> tuple[dict, dict, str | None]:
	"""``(a filled copy of entry, the chained values, problem)``. Each slot becomes the name of
	the record an earlier write step made for this same item (``CHAIN_KEY``). The stored plan is
	never changed (the approval digest covers it as prepared). ``problem``: a plain line when an
	earlier write made nothing for this item, so this change must not be written."""
	params = _params(row)
	refs = dict(params.get("from_write") or {})
	if isinstance(params.get("name_from"), str) and isinstance(entry.get("target"), dict):
		refs["__target__"] = params["name_from"]
	if not refs:
		return entry, {}, None
	made = state.get(CHAIN_KEY) or {}
	chained = {}
	for field, ref in refs.items():
		out = ref.partition(".")[0]
		result = (made.get(out) or {}).get(str(index))
		if not isinstance(result, dict) or not result.get("name"):
			return (
				entry,
				{},
				_(
					"Step {0}: no record was made for this item by the step {1}, so this change was skipped."
				).format(row.get("step_no"), out),
			)
		chained[field] = result["name"]
	filled = json.loads(json.dumps(entry, default=str))
	args = filled.get("args") or {}
	if "__target__" in chained:
		args["name"] = chained["__target__"]
		filled["target"] = chained["__target__"]
	values = args.get("values") if isinstance(args.get("values"), dict) else args.get("changes")
	for field in params.get("from_write") or {}:
		if isinstance(values, dict) and field in values:
			values[field] = chained[field]
	return filled, chained, None


def record_made(state: dict, row: dict, index: int, doctype: str, name, made: str) -> None:
	"""Keep what a write step made for item ``index`` (``{doctype, name, made}``) under its
	``out``, for the chained writes after it. Stored with the committed key, in one commit."""
	out = (row.get("out") or "").strip()
	if not out or row.get("step") not in CHAIN_STEPS or not isinstance(name, str) or not name:
		return
	state.setdefault(CHAIN_KEY, {}).setdefault(out, {})[str(index)] = {
		"doctype": doctype,
		"name": name,
		"made": made,
	}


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
