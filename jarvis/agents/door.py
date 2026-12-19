"""The admission door: every run of a user agent passes ``admit`` first.

Every web chat turn, routine run and channel message calls ``admit`` before any
work (opening an empty chat calls ``check``, the same gates without a count). It
refuses, in this order: the site switch off, the site's "Pause all agents" switch on
(BASE-7; an unreadable switch counts as on), the person's plan or subscription (the
same gate a typed message passes), a person who may not use the agent
(``access.may_use``), a routine or channel run of a draft agent (BLD-1: a draft runs
only in its owner's web chat), and a person who has used their runs of the agent for today.
Only an admitted call counts, so a refused caller uses up nothing.

The daily budget is a counter in Redis per agent, per person and per site day,
shared by every worker, so a shared user never uses up the owner's or another
person's runs. A routine run counts under its run user. ``admit`` raises the counter
first and then compares, so two admits at the limit can never both pass; an admit over
the limit gives its increment back, so only admitted calls count. A caller whose work
is rejected after ``admit`` hands the receipt to ``refund``. When Redis is down the
budget fails closed with one plain sentence.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass

import frappe
from frappe import _
from frappe.utils import cint, getdate, nowdate
from redis.exceptions import RedisError

from jarvis.agents import access
from jarvis.chat import user_agent_scheduler, user_agents

# "try": a test run of a routine that changes nothing (the runner's ``dry_run``). It counts
# as a routine run, and it is the one routine run a draft agent allows (BLD-1).
KINDS = ("chat", "routine", "channel", "try")
# BLD-1: why a draft agent does not run, per kind of run (a chat and a try are the owner's tests).
DRAFT_SENTENCES = {
	"routine": "This agent is still a draft, so its routines do not run. Take it live first.",
	"channel": "This agent is still a draft. Test it in Jarvis, then take it live to use it here.",
}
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


class RunBudgetUsedError(frappe.ValidationError):
	"""The person used all their runs of the agent for today."""


class PracticeNeededError(frappe.ValidationError):
	"""A draft agent made by the creation flow: its chat is closed until every routine that is
	ON has been practised and marked right (M-164)."""

	code = "practice_needed"


# The reason a refused chat send carries, one per cause (docs/agents-framework-contract.md,
# Amendments 18). The thread is locked only for the first two.
REFUSAL_CODES = (
	(user_agents.UserAgentNotReadyError, "agent_not_ready"),
	(user_agents.UserAgentDeletedError, "agent_deleted"),
	(user_agents.UserAgentOffError, "agent_off"),
	(user_agents.UserAgentsSwitchedOffError, "agent_off"),
	(user_agents.UserAgentUnsharedError, "agent_unshared"),
	(RunBudgetUsedError, "budget_used"),
	(PracticeNeededError, "practice_needed"),
)


def refusal_code(error: BaseException) -> str:
	"""The reason code for a refused send: see ``REFUSAL_CODES``. Any other refusal
	(the plan gate, Redis down, a failed sync) is ``busy``: say it, keep the panel."""
	for kind, code in REFUSAL_CODES:
		if isinstance(error, kind):
			return code
	return "busy"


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
	budget_key: str = ""


def admit(agent_name: str, user: str, *, kind: str, budget: dict | None = None) -> AdmitReceipt:
	"""Admit one run (one chat turn, one routine run, one channel message) of agent
	``agent_name`` as ``user``, or raise. Counts against ``user``'s budget on the agent.

	``budget`` may set ``max_runs`` (runs per person per agent per day, default 200).
	Raises ``frappe.PermissionError`` when the site switch is off, all agents are paused
	(``user_agents.AgentsPausedError``) or the person may not use the agent, and
	``frappe.ValidationError`` for the plan gate or a used-up budget. It does not check the runtime sync: a caller that needs the agent on the
	runtime checks ``user_agents.refuse_unusable`` too."""
	row = _gate(agent_name, user, kind)
	key = budget_key(row.name, user)
	_take_run(key, _max_runs(budget))
	return AdmitReceipt(
		agent=row.name,
		agent_id=row.agent_id,
		user=user,
		kind=kind,
		run_slot_token=secrets.token_urlsafe(16),
		budget_key=key,
	)


def refund(receipt: AdmitReceipt | None) -> None:
	"""Give back the run ``receipt`` counted, for work rejected after ``admit``. Never
	raises (a failed refund only leaves the person one run short for the day) and
	never takes the counter below zero."""
	if not receipt or not receipt.budget_key:
		return
	try:
		if frappe.cache.decr(receipt.budget_key) < 0:
			frappe.cache.incr(receipt.budget_key)
	except RedisError:
		frappe.log_error(title="agent run refund failed", message=frappe.get_traceback())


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
	try:
		raw = frappe.cache.get(budget_key(agent_name, user))
	except RedisError:
		_refuse_budget_unavailable()
	return cint(raw.decode() if isinstance(raw, bytes) else raw)


def _gate(agent_name: str, user: str, kind: str):
	"""The site switch, the pause switch, the plan gate, then ``may_use``. Returns the
	agent row."""
	if kind not in KINDS:
		frappe.throw(_("Unknown run kind: {0}.").format(kind))
	user_agents.require_enabled()
	# BASE-7: every kind, before any count. Raises ``user_agents.AgentsPausedError``.
	user_agents.require_not_paused()
	code = user_agent_scheduler.entitlement_code(user)
	if code:
		frappe.throw(RUN_SENTENCES.get(code) or _("This agent cannot run right now. Try again later."))
	row = frappe.db.get_value(
		user_agents.DOCTYPE,
		agent_name,
		["name", "owner", "enabled", "visibility", "agent_id", "is_draft", *_practice_fields()],
		as_dict=True,
	)
	if not access.row_allows(row, user):
		frappe.throw(
			_("You cannot use this agent. Ask its owner to share it with you."),
			user_agents.UserAgentUnsharedError,
		)
	if kind in DRAFT_SENTENCES and access.is_draft(row):
		# BLD-1: a draft is tested in its owner's web chat only; no routine or channel runs it.
		frappe.throw(_(DRAFT_SENTENCES[kind]), frappe.PermissionError)
	if kind == "chat" and access.is_draft(row) and cint(row.get("needs_practice")):
		from jarvis.agents.creation import practice

		if not practice.is_passed(row.get("practice_json")):
			frappe.throw(
				_("Run the practice first. The chat opens when every routine is right."), PracticeNeededError
			)
	return row


def _practice_fields() -> list[str]:
	"""The practice columns once the site has them (a bench on this code before its migrate reads none)."""
	return [f for f in ("needs_practice", "practice_json") if frappe.db.has_column(user_agents.DOCTYPE, f)]


def _max_runs(budget: dict | None) -> int:
	value = cint((budget or {}).get("max_runs"))
	return value if value > 0 else DEFAULT_MAX_RUNS


def _take_run(key: str, max_runs: int) -> None:
	"""Count one run, then refuse when the count is over the limit and give the
	increment back, so only admitted calls count. The counter is created with its TTL
	and raised in one MULTI/EXEC block (a crash cannot leave a key without a TTL), and
	the increment is atomic, so concurrent admits at the limit cannot both pass."""
	try:
		pipe = frappe.cache.pipeline()
		pipe.set(key, 0, ex=BUDGET_TTL_SEC, nx=True)
		pipe.incr(key)
		count = pipe.execute()[-1]
		if count > max_runs:
			frappe.cache.decr(key)
	except RedisError:
		_refuse_budget_unavailable()
	if count > max_runs:
		_refuse_budget()


def _refuse_budget():
	frappe.throw(
		_("You have used your runs of this agent for today. Try again tomorrow."), RunBudgetUsedError
	)


def _refuse_budget_unavailable():
	frappe.throw(_("Jarvis cannot check your runs right now. Try again in a minute."))
