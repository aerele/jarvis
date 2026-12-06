"""Flow steps: a code check per item, a check against stored records, and the owner notice."""

from __future__ import annotations

import frappe
from frappe import _

from jarvis.agents import checks
from jarvis.agents.steps import StepContext, StepError, plan


def check_rule(ctx: StepContext, params: dict) -> list:
	"""Items that pass the rule go on; the others go to the run's exceptions."""
	rule = params["rule"]
	fields = params.get("fields") or []
	schema = {"type": "object", "required": fields} if fields else {}
	passed, kept = [], []
	for i, item in enumerate(ctx.items(params["input_from"])):
		errors = checks.validate(item, schema, [rule], [item])
		if errors:
			ctx.exceptions.append({"step_no": ctx.step_no, "item": i, "input": item, "errors": errors[:5]})
		else:
			passed.append(item)
			kept.append(i)
	ctx.out_sources[""] = plan.pick(plan.sources(ctx, params["input_from"]), kept)
	plan.keep_read(ctx, params["input_from"], kept)
	return passed


# check.exists reads the matching records in pages; more than this many pages is refused,
# because a cut read would let an item through that should be skipped.
EXISTS_PAGE = 200
EXISTS_MAX_PAGES = 5
TOO_MANY_TO_CHECK = "There are too many {0} records to check. Narrow the filters of this step."


def check_exists(ctx: StepContext, params: dict) -> list:
	"""An anti-job as code (step library design 1d): skip (``when_found: skip``, the default)
	or keep (``keep``) each item when a ``doctype`` record matches it. A record matches when
	every pair of ``match_from`` (record field: item key) is equal and the step's ``filters``
	hold. One read for the whole run, as the run person (``get_list``, their permissions):
	an ``in`` filter per record field, the pairs then compared in full per item. The read is
	never cut: past ``EXISTS_MAX_PAGES`` pages the step fails, so a skip is never missed.
	An item without a value for a key matches nothing. The items set aside go to the run's
	exceptions with a plain reason; the output is the items that passed, with their lineage."""
	ref, doctype = params["input_from"], params["doctype"]
	pairs = list(params["match_from"].items())
	skip = (params.get("when_found") or "skip") == "skip"
	items = ctx.items(ref)
	keys = [_match_key(item, pairs) for item in items]
	found = _existing(ctx, doctype, params.get("filters"), pairs, [k for k in keys if k is not None])
	passed, kept = [], []
	for i, (item, key) in enumerate(zip(items, keys, strict=True)):
		has = key is not None and key in found
		if has == skip:
			ctx.exceptions.append(
				{
					"step_no": ctx.step_no,
					"item": i,
					"code": "skipped",
					"input": plan._trimmed(item),
					"errors": [_exists_reason(doctype, pairs, item, has)],
				}
			)
		else:
			passed.append(item)
			kept.append(i)
	ctx.out_sources[""] = plan.pick(plan.sources(ctx, ref), kept)
	plan.keep_read(ctx, ref, kept)
	return passed


def _match_key(item, pairs: list) -> tuple | None:
	"""The item's values for the pairs, in order, or None when it lacks one."""
	if not isinstance(item, dict):
		return None
	values = []
	for _field, key in pairs:
		value = item.get(key)
		if value is None or value == "" or isinstance(value, dict | list):
			return None
		values.append(_norm(value))
	return tuple(values)


def _norm(value) -> str:
	"""One form for an item value and a stored value: 5, 5.0 and "5" are equal."""
	if isinstance(value, bool):
		return str(int(value))
	if isinstance(value, float) and value.is_integer():
		value = int(value)
	return str(value)


def _existing(ctx: StepContext, doctype: str, filters, pairs: list, keys: list) -> set:
	"""The match keys that have a record, read as the run person."""
	if not keys:
		return set()
	conditions = _as_conditions(filters)
	for n, (field, _key) in enumerate(pairs):
		conditions.append([field, "in", sorted({k[n] for k in keys})])
	fields = sorted({field for field, _key in pairs} | {"name"})
	seen: set = set()
	for page in range(EXISTS_MAX_PAGES):
		data = ctx.read(
			"get_list",
			{
				"doctype": doctype,
				"fields": fields,
				"filters": conditions,
				"limit": EXISTS_PAGE,
				"list_mode": "list-page-v1",
				"start": page * EXISTS_PAGE,
			},
		)
		rows = data.get("rows") if isinstance(data, dict) else data
		for row in rows or []:
			if isinstance(row, dict):
				seen.add(tuple(_norm(row.get(field)) for field, _key in pairs))
		coverage = data.get("coverage") if isinstance(data, dict) else None
		if not isinstance(coverage, dict) or not coverage.get("has_more"):
			if not isinstance(coverage, dict):
				# No coverage means the read cannot prove it was whole: fail closed.
				raise StepError("too_much_data", _(TOO_MANY_TO_CHECK).format(doctype))
			return seen & set(keys)
	raise StepError("too_much_data", _(TOO_MANY_TO_CHECK).format(doctype))


def _as_conditions(filters) -> list:
	"""The step's own filters as a list of ``[field, op, value]``."""
	if isinstance(filters, list):
		return [list(c) if isinstance(c, list) else c for c in filters]
	out = []
	for field, value in (filters or {}).items():
		if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str):
			out.append([field, value[0], value[1]])
		else:
			out.append([field, "=", value])
	return out


def _exists_reason(doctype: str, pairs: list, item, has: bool) -> str:
	what = ", ".join(f"{field} {item.get(key)}" for field, key in pairs) if isinstance(item, dict) else ""
	if has:
		return _("Skipped: a {0} with {1} exists.").format(doctype, what)
	return _("Skipped: no {0} with {1} was found.").format(doctype, what)


MAX_NOTICE = 1500


def notify_owner(ctx: StepContext, params: dict) -> dict:
	"""Tell the run's own person: a notice in Jarvis and, when they linked Telegram to the
	agent, there too (``runner._notify``). The words are the ``template`` (``{title}`` and
	``{count}``), and/or the text an earlier step made (``body_from``, ``out.key``): plain text
	only, at most ``MAX_NOTICE`` characters. The person is always the run's person, never a
	value from the model."""
	from jarvis.agents import runner

	count = len(ctx.items(params["input_from"])) if params.get("input_from") else 0
	text = (params.get("template") or "").replace("{title}", ctx.title or "").replace("{count}", str(count))
	if params.get("body_from"):
		body = notice_text(ctx.resolve(params["body_from"]))
		if not body and not text:
			raise StepError("invalid_input", _("The summary step did not give any text to send."))
		text = f"{text}\n{body}".strip() if text and body else (body or text)
	if ctx.test:
		# "Try it" sends nothing: the text shows in the run (and the chat that tried it) instead.
		return {"sent_to": None, "text": text[:MAX_NOTICE], "test": True}
	group = runner._notify(
		ctx.run_user,
		ctx.agent,
		_("Routine {0}").format(ctx.title),
		text[:MAX_NOTICE],
		# A run a Telegram button started gets its whole result there at the end (``run_reply``).
		channel=not runner.from_telegram(ctx.run),
		routine=ctx.routine,
	)
	# the text is kept so a run started from the chat can show it in the chat (``run_reply``)
	out = {"sent_to": ctx.run_user, "text": text[:MAX_NOTICE]}
	if group:
		# The run log: the step's output says where the message went (Amendments 29, slice 2).
		from jarvis.agents import telegram_groups

		out["group"] = (
			"Also sent to the Telegram group." if group == "sent" else telegram_groups.GROUP_FELL_BACK
		)
	return out


def notice_text(value) -> str:
	"""A text a step made as plain notice text: markup stripped, line breaks kept, no control
	characters, at most ``MAX_NOTICE`` characters. Anything that is not text gives ""."""
	if not isinstance(value, str):
		return ""
	lines = [" ".join(line.split()) for line in frappe.utils.strip_html(value).splitlines()]
	text = "\n".join(line for line in lines if line)
	text = "".join(c for c in text if c == "\n" or c.isprintable())
	return text[:MAX_NOTICE].strip()
