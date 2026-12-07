"""The ``code.method`` step: one ready calculation (``jarvis.agents.calculations``, M-125).

A calculation reads and computes; it never writes. It runs as the run person (the runner opens
``impersonate``), and a lookup reads only through ``ctx.read`` (their permissions). The step
keeps the lineage of its items: a per-item calculation gives back the same items with one more
key, so a write after it still knows each item's record. A lookup (``records_of``) also notes,
per item, the records it found (``ctx.out_read``), so a write may link to them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from frappe import _

from jarvis.agents import calculations, checks
from jarvis.agents.steps import StepContext, StepError, plain, plan

LOOKUP_PAGE = 200
TOO_MANY = "There are too many {0} records with these codes. Narrow the items first."


def code_method(ctx: StepContext, params: dict):
	calc = calculations.get(params["method"])
	if calc is None:
		raise StepError("invalid_input", _("This routine uses a calculation Jarvis does not have."))
	ref = params["input_from"]
	inputs = params["inputs"]
	keep = params["keep"]
	items = ctx.items(ref)
	if not calc.per_item:
		return calculations.total_per(items, inputs["key"], inputs["value"], keep)
	if calc.from_text:
		return _match_text(ctx, calc, ref, items, inputs, keep)
	if calc.name == "match_items_by_code":
		return _match_items(ctx, ref, items, inputs["code"], keep)
	settings = settings_of(calc, params)
	out, kept = [], []
	for i, item in enumerate(items):
		try:
			if not isinstance(item, dict):
				raise calculations.Unanswerable(_("The item is not a record."))
			values = {name: item.get(key) for name, key in inputs.items()}
			result = calculations.answer(calc.name, values, settings)
		except calculations.Unanswerable as e:
			ctx.exceptions.append(
				{"step_no": ctx.step_no, "item": i, "input": plan._trimmed(item), "errors": [str(e)]}
			)
			continue
		out.append({**item, keep: result})
		kept.append(i)
	_keep_lineage(ctx, ref, kept)
	return out


def settings_of(calc: calculations.Calculation, params: dict) -> dict:
	"""The step's number settings, with the calculation's defaults for the ones it leaves out."""
	given = params.get("settings") or {}
	return {
		name: given.get(name, rule.get("default"))
		for name, rule in calc.settings.items()
		if name in given or "default" in rule
	}


def _match_items(ctx: StepContext, ref: str, items: list, code_key: str, keep: str) -> list:
	"""Each item's code to the Item with that ``item_code``, as the run person. An item with
	no code, or a code no Item has, goes to the exceptions."""
	codes = sorted(
		{
			str(item[code_key])
			for item in items
			if isinstance(item, dict) and item.get(code_key) not in (None, "")
		}
	)
	found = _items_by_code(ctx, codes) if codes else {}
	out, kept, read = [], [], []
	for i, item in enumerate(items):
		code = item.get(code_key) if isinstance(item, dict) else None
		name = found.get(str(code)) if code not in (None, "") else None
		if not name:
			reason = (
				_("No Item has the code {0}.").format(code)
				if code not in (None, "")
				else _("The item has no {0}.").format(code_key)
			)
			ctx.exceptions.append(
				{"step_no": ctx.step_no, "item": i, "input": plan._trimmed(item), "errors": [reason]}
			)
			continue
		out.append({**item, keep: name})
		kept.append(i)
		read.append({"Item": [name]})
	ctx.out_sources[""] = plan.pick(plan.sources(ctx, ref), kept)
	prior = plan.pick(plan.read_names(ctx, ref), kept)
	ctx.out_read = [plan.merge_read(before, mine) for before, mine in zip(prior, read, strict=True)]
	return out


def _items_by_code(ctx: StepContext, codes: list[str]) -> dict:
	data = ctx.read(
		"get_list",
		{
			"doctype": "Item",
			"fields": ["name", "item_code"],
			"filters": [["item_code", "in", codes]],
			"limit": LOOKUP_PAGE,
			"list_mode": "list-page-v1",
		},
	)
	coverage = data.get("coverage") if isinstance(data, dict) else None
	if not isinstance(coverage, dict) or coverage.get("has_more"):
		raise StepError("too_much_data", _(TOO_MANY).format("Item"))
	by_code: dict = {}
	for row in data.get("rows") or []:
		if isinstance(row, dict) and row.get("item_code") is not None:
			by_code.setdefault(str(row["item_code"]), row.get("name"))
	return by_code


def _keep_lineage(ctx: StepContext, ref: str, kept: list[int]) -> None:
	"""The items that came back are the same records as before (one more key each)."""
	ctx.out_sources[""] = plan.pick(plan.sources(ctx, ref), kept)
	plan.keep_read(ctx, ref, kept)


# The record match (routine app steps design 5): text from outside to ERP records. Exact or unique
# only, read as the run person (``ctx.read``: their permissions and User Permissions), so a record
# they cannot read is never found, named or counted: its answer reads like a record that does not
# exist. A text with no match, or with more than one, is not guessed: the item is set aside with a
# plain sentence in the run result (the exception and a note), and nothing is written for it.
#
# An exact match on "Acme" is also not enough when the outside text names a LONGER record that
# starts with it ("acme corporation"): in a lowercase text ``found_in_text`` cannot tell where a
# name ends. So after one exact match, the match asks (as the run person) for other records whose
# name starts with the matched one and a break, and when the run's own raw text (``context.data``)
# names one of them whole, the item is set aside as ambiguous, with the ordinary sentence that
# names only the matched record (never the longer one: no oracle for a record the person cannot read).

PARTIES = {"match_customer": ("Customer", "customer_name"), "match_supplier": ("Supplier", "supplier_name")}
MAX_TEXT = 140
MAX_CANDIDATES = 5
MAX_LONGER = 50
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass
class _Match:
	"""One item's answer: ``value`` with the records ``read``, or why it is set aside."""

	value: object = None
	read: dict | None = None
	code: str = ""
	sentence: str = ""


def _match_text(ctx: StepContext, calc, ref: str, items: list, inputs: dict, keep: str) -> list:
	if calc.name == "match_rows_to_items":
		results = _match_lines(ctx, items, inputs["lines"])
	else:
		results = _match_parties(ctx, calc.name, items, inputs["text"])
	out, kept, read = [], [], []
	for i, (item, result) in enumerate(zip(items, results, strict=True)):
		if result.code:
			sentence = plain(result.sentence)
			ctx.exceptions.append(
				{
					"step_no": ctx.step_no,
					"item": i,
					"code": result.code,
					"input": plan._trimmed(item),
					"errors": [sentence],
				}
			)
			plan.note(ctx.state, sentence)
			continue
		out.append({**item, keep: result.value})
		kept.append(i)
		read.append(result.read)
	ctx.out_sources[""] = plan.pick(plan.sources(ctx, ref), kept)
	prior = plan.pick(plan.read_names(ctx, ref), kept)
	ctx.out_read = [plan.merge_read(before, mine) for before, mine in zip(prior, read, strict=True)]
	return out


def _clean(text) -> str:
	from jarvis.agents.site_templates import strip

	return strip.plain_text(text) if isinstance(text, str) else ""


def _aside(code: str, sentence: str) -> _Match:
	return _Match(code=code, sentence=sentence)


def _read_page(ctx: StepContext, doctype: str, fields: list, filters: list, limit: int) -> tuple[list, bool]:
	"""``(rows, cut)`` of one page of ``get_list`` as the run person; ``cut`` when more rows exist."""
	data = ctx.read(
		"get_list",
		{
			"doctype": doctype,
			"fields": fields,
			"filters": [*filters, ["disabled", "=", 0]],
			"limit": limit,
			"list_mode": "list-page-v1",
		},
	)
	coverage = data.get("coverage") if isinstance(data, dict) else None
	cut = not isinstance(coverage, dict) or bool(coverage.get("has_more"))
	return [r for r in data.get("rows") or [] if isinstance(r, dict)], cut


def _list_rows(ctx: StepContext, doctype: str, fields: list, filters: list) -> list:
	"""The rows of one page of ``get_list`` as the run person; a page that may be cut is an error."""
	rows, cut = _read_page(ctx, doctype, fields, filters, LOOKUP_PAGE)
	if cut:
		raise StepError("too_much_data", _(TOO_MANY).format(doctype))
	return rows


def _starts_longer(value, wanted: str) -> bool:
	"""``value`` is longer than ``wanted`` and starts with it, then a break (a space or a mark)."""
	from jarvis.agents.site_templates import strip

	name = strip.fold(str(value or ""))
	return len(name) > len(wanted) and name.startswith(wanted) and not name[len(wanted)].isalnum()


def _longer_named(ctx: StepContext, doctype: str, fields: tuple, text: str, found: list, cache: dict) -> bool:
	"""True when the run's raw outside text names another record that starts with ``text`` and a
	break ("acme corporation" for "Acme"). Only records the run person can read are asked for (a
	``like`` on the name fields, at most ``MAX_LONGER``); a page that may be cut counts as a yes, so
	the item asks instead of guessing. No raw text (a start without outside text) means no."""
	from jarvis.agents.outside_text import raw_text
	from jarvis.agents.site_templates import strip

	outside = raw_text(ctx.state)
	stem = re.split(r"[%_\\]", text)[0]
	if outside is None or not stem:
		return False
	wanted = strip.fold(text)
	key = (doctype, wanted, fields)
	if key not in cache:
		rows, any_cut = {}, False
		for field in dict.fromkeys(("name", *fields)):
			page, cut = _read_page(ctx, doctype, ["name", *fields], [[field, "like", f"{stem}%"]], MAX_LONGER)
			any_cut = any_cut or cut
			rows.update({r["name"]: r for r in page if r.get("name")})
		cache[key] = (rows, any_cut)
	rows, cut = cache[key]
	if cut:
		return True
	for name, row in rows.items():
		if name in found:
			continue
		for value in (name, *(row.get(f) for f in fields)):
			if _starts_longer(value, wanted) and checks.names_in_text(outside, str(value)):
				return True
	return False


def _match_parties(ctx: StepContext, method: str, items: list, key: str) -> list[_Match]:
	from jarvis.agents.site_templates import strip

	doctype, name_field = PARTIES[method]
	texts = [_clean(item.get(key)) if isinstance(item, dict) else "" for item in items]
	emails = sorted({t for t in texts if _EMAIL_RE.match(t) and len(t) <= MAX_TEXT})
	names = sorted({t for t in texts if t and len(t) <= MAX_TEXT and not _EMAIL_RE.match(t)})
	by_email = _list_rows(ctx, doctype, ["name", "email_id"], [["email_id", "in", emails]]) if emails else []
	by_name = (
		[
			*_list_rows(ctx, doctype, ["name", name_field], [["name", "in", names]]),
			*_list_rows(ctx, doctype, ["name", name_field], [[name_field, "in", names]]),
		]
		if names
		else []
	)
	out, cache = [], {}
	for item, text in zip(items, texts, strict=True):
		if not isinstance(item, dict):
			out.append(_aside("no_match", _("The item is not a record.")))
			continue
		if not text or len(text) > MAX_TEXT:
			out.append(_aside("no_match", _("The item has no {0} to look up.").format(key)))
			continue
		wanted = strip.fold(text)
		if _EMAIL_RE.match(text):
			found = {r["name"] for r in by_email if strip.fold(str(r.get("email_id") or "")) == wanted}
			what = _("that email")
		else:
			found = {
				r["name"]
				for r in by_name
				if wanted in (strip.fold(str(r["name"])), strip.fold(str(r.get(name_field) or "")))
			}
			what = _("that name")
			if len(found) == 1 and _longer_named(ctx, doctype, (name_field,), text, sorted(found), cache):
				out.append(_ambiguous(doctype, what, sorted(found)))
				continue
		out.append(_one(doctype, what, sorted(found)))
	return out


def _one(doctype: str, what: str, found: list) -> _Match:
	"""The single record, or the plain reason it is set aside. ``found`` holds only records the run
	person can read, so neither sentence says anything about one they cannot."""
	if len(found) == 1:
		return _Match(value=found[0], read={doctype: [found[0]]})
	if not found:
		return _aside("no_match", _("No {0} has {1}.").format(doctype, what))
	return _ambiguous(doctype, what, found)


def _ambiguous(doctype: str, what: str, found: list) -> _Match:
	return _aside(
		"ambiguous",
		_("More than one {0} has {1}: {2}. Say which one.").format(
			doctype, what, ", ".join(found[:MAX_CANDIDATES])
		),
	)


def _match_lines(ctx: StepContext, items: list, key: str) -> list[_Match]:
	"""Each item's list of lines to Items. All or nothing per item: a quotation with one line
	left out would look right and be wrong, so one bad line sets the whole item aside and names it."""
	from jarvis.agents.site_templates import strip

	lines = [_lines_of(item, key) for item in items]
	texts = sorted(
		{
			part
			for got in lines
			if isinstance(got, list)
			for ln in got
			for part in _line_parts(_clean(ln["text"]))
		}
	)
	rows_by_code = (
		_list_rows(ctx, "Item", ["name", "item_code", "item_name"], [["item_code", "in", texts]])
		if texts
		else []
	)
	rows_by_name = (
		_list_rows(ctx, "Item", ["name", "item_code", "item_name"], [["item_name", "in", texts]])
		if texts
		else []
	)
	out, cache = [], {}
	for got in lines:
		if isinstance(got, _Match):
			out.append(got)
			continue
		rows, names, bad = [], [], None
		for n, line in enumerate(got, start=1):
			found, field, text = _pick_item(_clean(line["text"]), rows_by_code, rows_by_name)
			if len(found) == 1 and _longer_named(ctx, "Item", (field,), text, found, cache):
				one = _ambiguous("Item", _("that code or name"), found)
			else:
				one = _one("Item", _("that code or name"), found)
			if one.code:
				bad = _aside(one.code, _("Line {0}: {1}").format(n, one.sentence))
				break
			names.append(one.value)
			rows.append({**_plain_values(line), "item_code": one.value})
		out.append(bad or _Match(value=rows, read={"Item": sorted(set(names))}))
	return out


# "Coffee Mug (SKU006)" or "Coffee Mug [SKU006]": a name, then a code in brackets at the end.
_CODE_IN_BRACKETS = re.compile(r"(.*?)\s*[(\[]\s*([^()\[\]]{1,60}?)\s*[)\]]")


def _split_code(text: str) -> tuple[str, str] | None:
	"""``(name, code)`` when the line ends with a code in brackets, else None. ``name`` may be ""."""
	got = _CODE_IN_BRACKETS.fullmatch(text)
	return (got.group(1).strip(), got.group(2).strip()) if got else None


def _line_parts(text: str) -> list[str]:
	"""The texts to look up for one line: the whole text, and its name and bracketed code."""
	parts = [text]
	split = _split_code(text)
	if split:
		parts += [part for part in split if part]
	return parts


def _pick_item(text: str, rows_by_code: list, rows_by_name: list) -> tuple[list, str, str]:
	"""``(found, field, looked_up)`` for one line. The whole text first (code, then name). Else a line
	"Name (CODE)" matches when the code is one Item and the name points to that same Item or to
	none; when they point to different Items, both are found, so the line is ambiguous."""
	from jarvis.agents.site_templates import strip

	def by(rows, field, value):
		wanted = strip.fold(value)
		return {r["name"] for r in rows if strip.fold(str(r.get(field) or "")) == wanted}

	by_code, by_name = by(rows_by_code, "item_code", text), by(rows_by_name, "item_name", text)
	split = _split_code(text)
	if by_code or by_name or not split:
		return sorted(by_code or by_name), "item_code" if by_code else "item_name", text
	name, code = split
	code_found = by(rows_by_code, "item_code", code)
	name_found = by(rows_by_name, "item_name", name) if name else set()
	if not code_found:
		return sorted(name_found), "item_name", name or text
	if len(code_found) == 1 and name_found and name_found != code_found:
		return sorted(code_found | name_found), "item_code", code
	return sorted(code_found), "item_code", code


def _lines_of(item, key: str) -> list | _Match:
	"""The item's lines as ``[{text, qty, ...}]`` with a plain ``text`` and a ``qty`` above 0, or the
	reason the item is set aside."""
	if not isinstance(item, dict):
		return _aside("no_match", _("The item is not a record."))
	given = item.get(key)
	if not isinstance(given, list) or not given:
		return _aside("no_match", _("The item has no lines in {0}.").format(key))
	if len(given) > plan.MAX_ROWS:
		return _aside("no_match", _("The item has more than {0} lines.").format(plan.MAX_ROWS))
	lines = []
	for n, line in enumerate(given, start=1):
		text = _clean(line.get("text")) if isinstance(line, dict) else ""
		if not text or len(text) > MAX_TEXT:
			return _aside("no_match", _("Line {0} has no item text to look up.").format(n))
		try:
			qty = calculations.number(line.get("qty"), "qty")
			if qty <= 0:
				raise calculations.Unanswerable(_("qty must be more than 0."))
		except calculations.Unanswerable:
			return _aside("no_match", _("Line {0}: the quantity is not a number above 0.").format(n))
		lines.append({**line, "text": text, "qty": calculations.plain_number(qty)})
	return lines


def _plain_values(line: dict) -> dict:
	return {k: v for k, v in line.items() if isinstance(v, str | int | float | bool | type(None))}
