"""Flow steps: a code check per item, the approval gate and the owner notice."""

from __future__ import annotations

import frappe
from frappe import _

from jarvis.agents import checks
from jarvis.agents.steps import GateParked, StepContext

APPROVAL = "Jarvis Approval Request"
MAX_GATE_ITEMS = 50
_CELL = 120


def check_rule(ctx: StepContext, params: dict) -> list:
	"""Items that pass the rule go on; the others go to the run's exceptions."""
	rule = params["rule"]
	fields = params.get("fields") or []
	schema = {"type": "object", "required": fields} if fields else {}
	passed = []
	for i, item in enumerate(ctx.items(params["input_from"])):
		errors = checks.validate(item, schema, [rule], [item])
		if errors:
			ctx.exceptions.append({"step_no": ctx.step_no, "item": i, "input": item, "errors": errors[:5]})
		else:
			passed.append(item)
	return passed


def gate(ctx: StepContext, params: dict) -> list:
	"""Ask the routine owner to approve the items. Nothing to approve: the step passes
	with no items, and a later write step then has nothing to write."""
	items = ctx.items(params["input_from"])[:MAX_GATE_ITEMS]
	if not items:
		return []
	show = params.get("show") or []
	request = frappe.new_doc(APPROVAL)
	request.update(
		{
			"title": _("Routine: {0}").format(ctx.title)[:140],
			"question": _("Approve {0} item(s) from the routine {1}?").format(len(items), ctx.title)[:500],
			"context_md": _table(items, show, ctx),
			"source": "Routine",
			"routine_run": ctx.run,
		}
	)
	request.owner = ctx.run_user
	request.flags.jarvis_server_write = True  # Routine requests are server-only rows
	# system context: the gate runs as the run person (the routine owner, checked at
	# start); Routine requests have no conversation, so the row is created here.
	request.insert(ignore_permissions=True)
	# A request with no conversation is readable through a share only.
	frappe.share.add(APPROVAL, request.name, ctx.run_user, read=1, flags={"ignore_share_permission": True})
	raise GateParked(request.name)


def notify_owner(ctx: StepContext, params: dict) -> dict:
	from jarvis.agents import runner

	count = len(ctx.items(params["input_from"])) if params.get("input_from") else 0
	text = params["template"].replace("{title}", ctx.title or "").replace("{count}", str(count))
	runner._notify(ctx.run_user, ctx.agent, _("Routine {0}").format(ctx.title), text)
	return {"sent_to": ctx.run_user}


def _table(items: list, show: list, ctx: StepContext) -> str:
	head = "| # | " + " | ".join(_cell(f) for f in show) + " |"
	rule = "|---|" + "---|" * len(show)
	rows = [
		f"| {i} | " + " | ".join(_cell(item.get(f) if isinstance(item, dict) else item) for f in show) + " |"
		for i, item in enumerate(items, start=1)
	]
	return "\n".join([_("Routine {0}, run {1}.").format(ctx.title, ctx.run), "", head, rule, *rows])


def _cell(value) -> str:
	text = " ".join(str("" if value is None else value).split()).replace("|", "/")
	return text[:_CELL]
