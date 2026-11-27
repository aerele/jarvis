"""The admission door: every run of a user agent passes ``admit`` first.

Every web chat turn, routine run and channel message calls ``admit`` before any
work (opening an empty chat calls ``check``, the same gates without a count). It
refuses, in this order: the site switch off, the person's plan or subscription (the
same gate a typed message passes), a person who may not use the agent
(``access.may_use``), and a person who has used their runs of the agent for today.
Only an admitted call counts, so a refused caller uses up nothing.

The daily budget is a counter in Redis per agent, per person and per site day,
shared by every worker, so a shared user never uses up the owner's or another
person's runs. A routine run counts under its run user. ``admit`` raises the counter
first and then compares, so two admits at the limit can never both pass.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass

import frappe
from frappe import _
from frappe.utils import cint, getdate, nowdate

from jarvis.agents import access
from jarvis.chat import user_agent_scheduler, user_agents

KINDS = ("chat", "routine", "channel")
DEFAULT_MAX_RUNS = 200
BUDGET_KEY = "jarvis:agent_runs:{agent}:{user}:{day}"
BUDGET_TTL_SEC = 2 * 24 * 3600
# The plan and subscription gate (``user_agent_scheduler.entitlement_code``) as sentences.
RUN_SENTENCES = {
	"usage_limit": "Your monthly usage limit is reached, so the agent cannot run now.",
	"subscription_suspended": "The subscription does not include chat right now, so the agent cannot run.",
	"llm_not_configured": "No AI model connection is set up. Connect a model first.",
	"overloaded": "Jarvis is too busy to start this run. Try again in a minute.",
	"release_update_required": "A Jarvis update is rolling out on this workspace. Try again shortly.",
	"workspace_resetting": "The workspace is being rebuilt. Try again shortly.",
	"maintenance": "This workspace is being upgraded. Try again shortly.",
}


@dataclass(frozen=True)
class AdmitReceipt:
	"""What an admitted call carries into its run.

	``agent`` is the row name, ``agent_id`` the runtime id (``agent-u-<10 hex>``),
	``user`` the person the run acts as, ``kind`` one of ``KINDS``.
	``run_slot_token`` is an opaque random id for this one admission; the caller
	stores it on its run log row so a run and its admission can be matched."""

	agent: str
	agent_id: str
	user: str
	kind: str
	run_slot_token: str


def admit(agent_name: str, user: str, *, kind: str, budget: dict | None = None) -> AdmitReceipt:
	"""Admit one run (one chat turn, one routine run, one channel message) of agent
	``agent_name`` as ``user``, or raise. Counts against ``user``'s budget on the agent.

	``budget`` may set ``max_runs`` (runs per person per agent per day, default 200).
	Raises ``frappe.PermissionError`` when the site switch is off or the person may
	not use the agent, and ``frappe.ValidationError`` for the plan gate or a used-up
	budget. It does not check the runtime sync: a caller that needs the agent on the
	runtime checks ``user_agents.refuse_unusable`` too."""
	row = _gate(agent_name, user, kind)
	_take_run(row.name, user, _max_runs(budget))
	return AdmitReceipt(
		agent=row.name,
		agent_id=row.agent_id,
		user=user,
		kind=kind,
		run_slot_token=secrets.token_urlsafe(16),
	)


def check(agent_name: str, user: str, *, kind: str, budget: dict | None = None) -> None:
	"""The same gates as ``admit`` without counting a run: for a step that only
	prepares work (opening an empty chat). Refuses when the budget is already used."""
	row = _gate(agent_name, user, kind)
	if runs_today(row.name, user) >= _max_runs(budget):
		_refuse_budget()


def budget_key(agent_name: str, user: str, day=None) -> str:
	"""The site-scoped Redis key of ``user``'s run counter on the agent for ``day``
	(default: today)."""
	stamp = getdate(day or nowdate()).strftime("%Y%m%d")
	return frappe.cache.make_key(BUDGET_KEY.format(agent=agent_name, user=user, day=stamp))


def runs_today(agent_name: str, user: str) -> int:
	raw = frappe.cache.get(budget_key(agent_name, user))
	return cint(raw.decode() if isinstance(raw, bytes) else raw)


def _gate(agent_name: str, user: str, kind: str):
	"""The site switch, the plan gate, then ``may_use``. Returns the agent row."""
	if kind not in KINDS:
		frappe.throw(_("Unknown run kind: {0}.").format(kind))
	user_agents.require_enabled()
	code = user_agent_scheduler.entitlement_code(user)
	if code:
		frappe.throw(RUN_SENTENCES.get(code) or _("This agent cannot run right now. Try again later."))
	row = frappe.db.get_value(
		user_agents.DOCTYPE, agent_name, ["name", "owner", "enabled", "visibility", "agent_id"], as_dict=True
	)
	if not access.row_allows(row, user):
		frappe.throw(
			_("You cannot use this agent. Ask its owner to share it with you."), frappe.PermissionError
		)
	return row


def _max_runs(budget: dict | None) -> int:
	value = cint((budget or {}).get("max_runs"))
	return value if value > 0 else DEFAULT_MAX_RUNS


def _take_run(agent_name: str, user: str, max_runs: int) -> None:
	"""Count one run, then refuse when the count is over the limit. One atomic
	increment, so concurrent admits at the limit cannot both pass."""
	key = budget_key(agent_name, user)
	count = frappe.cache.incrby(key, 1)
	if count == 1:
		frappe.cache.expire(key, BUDGET_TTL_SEC)
	if count > max_runs:
		_refuse_budget()


def _refuse_budget():
	frappe.throw(_("You have used your runs of this agent for today. Try again tomorrow."))
