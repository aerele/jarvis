"""Flow steps: a code check per item and the owner notice."""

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
	return passed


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
