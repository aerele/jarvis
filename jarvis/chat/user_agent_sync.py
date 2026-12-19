"""Push the site's user agents to the runtime (admin ``push_user_agents``).

Every save, delete or switch of an agent asks for ONE deduplicated background
job, which sends the FULL enabled set of the site (fleet removes what is not
listed) and writes the outcome on every row it concerns. The job sends again
while the set keeps changing under it, so a save landing mid-push is not lost.
Admin allows 30 pushes per workspace per hour, so pushes are per job, never per row.

Outcomes, written with ``db.set_value`` so they never re-trigger a sync:

* success: every row Synced; enabled rows get ``synced_at``.
* a retryable refusal (``apply_in_progress``, 429, 502, admin unreachable): the
  changed rows stay Pending with a code and a sentence; Retry sync sends again.
* anything else: the changed rows become Failed with a code and a sentence.

Rows that were already Synced keep that state on a failure: the runtime still
has them as they were.
"""

from __future__ import annotations

import re
import time

import frappe
from frappe.utils import cint, now_datetime

from jarvis.agents import base_skills, card, contract, own_skills
from jarvis.agents.stacks import pins
from jarvis.chat import user_agents

DOCTYPE = user_agents.DOCTYPE
JOB_ID = "jarvis_user_agents_sync"
# The one follow-up push a job queues for rows marked while it ran (``run_sync``). Its own id:
# a ``request_sync`` from inside the job is dropped, as the job is still running.
JOB_ID_AGAIN = "jarvis_user_agents_sync_again"
# The sweep's back-off (``retry_pending``); listed in ``persistent_cache_keys``. After a sweep
# asks for a push, the next sweep may ask again only after these minutes (the last one repeats),
# so a refusal that keeps coming (admin's 30 pushes an hour among them) costs at most one push
# an hour. It starts over once nothing waits.
SWEEP_KEY = "jarvis:user_agents_sweep:backoff"
# Set while a push job runs: the chat loader's "Sent to your Jarvis" line (``push_started``).
PUSHING_KEY = "jarvis:user_agents_sync:pushing"
# Realtime event to an owner when agents of theirs go from Pending to Synced.
SYNCED_EVENT = "jarvis_user_agent_synced"
SWEEP_STEPS_MIN = (10, 20, 40, 60)
# L1: whether the last push admin took carried the goal tools (1 or 0; absent: not known), for
# ``goals_verdict`` and the sweep. Under the sweep's persistent prefix.
GOALS_SENT_KEY = "jarvis:user_agents_sweep:goals_sent"
# F-A1: the state of the sweep's asks for a pool apply that writes the goal gate record
# (``_recover_goal_gate``), under the sweep's persistent prefix: ``{"tries": n, "at": t}``, the
# asks made since the gate was last seen settled and the earliest time of the next one.
# ``tries`` 0 is written whenever nothing needs help, so a missing key means a lost one (or the
# deploy); it is then read as the late stage: one ask at once, then the slowest pace, so a lost
# key costs one extra ask (and one more log line), nothing more.
GATE_RECOVERY_KEY = "jarvis:user_agents_sweep:goal_gate_recovery"
# The wait after each ask: 30 minutes after the 1st, 2 hours after the 2nd, then 24 hours (the
# last one repeats).
GATE_RECOVERY_STEPS_S = (30 * 60, 2 * 3600, 24 * 3600)
# After this many asks without a record, one Error Log line for the operator (``GATE_STUCK_TITLE``).
GATE_RECOVERY_LOG_AFTER = 3
# Kept well past the longest wait and renewed on each write.
GATE_RECOVERY_KEEP_S = 7 * 24 * 3600
GATE_STUCK_TITLE = "Jarvis: goal tools held back, pool apply not confirmed"
GATE_STUCK_MESSAGE = (
	"The agent sweep asked {tries} times for a pool apply that records that the runtime holds"
	" this site's all Claude plan pool, and no apply confirmed it. User agents get no goal tools"
	" until one does. Check: the pool sync status in Jarvis Settings (last_sync_status), the"
	" admin push log of this site's pool (did admin apply it, did its answer come back), and"
	" that admin answers pool pushes in time. Then run: bench --site <site> execute"
	" jarvis.chat.user_agent_sync.refresh_goal_gate. The sweep keeps asking once every 24 hours."
)
# F-A3: an add of the goal tools waits while a pool push is in flight, at most this long after
# it was asked (``last_sync_requested_at``); after that the add goes anyway.
POOL_PUSH_WAIT_S = 30 * 60
_LOCK = "jarvis:user_agents_sync"
TIMEOUT_S = 900
_MAX_SENDS = 3
MAX_BODY = 20000  # ``agent_persona.MAX_BODY``

# Codes after which the same push can work a minute later: the row stays Pending and
# Retry sync is offered. Every other code, known or not, marks the row Failed.
RETRYABLE = frozenset(
	{
		"apply_in_progress",
		"job_running",
		"overloaded",
		"healthz_timeout",
		"user_agents_not_loaded",
		"browser_start_failed",
		"RateLimitExceeded",
		"FleetError",
		"admin_unreachable",
		"changed_during_sync",
		"settings_changed",
	}
)
# The code ``push_all_again`` marks rows with: a site change that every agent must get. The job
# clears it from every row before each build (``_take_marks``), so a row that still carries it
# when the outcome is written was marked after the job read what it sent: the outcome skips
# that row (it stays Pending) and one more push follows (``run_sync``).
PUSH_AGAIN = "settings_changed"
# Failures on the workspace side that only support can fix. They, and any code this
# bench does not know, get the support sentence with the code in it.
NEEDS_SUPPORT = frozenset(
	{
		"roster_shape_ambiguous",
		"sandbox_registry_unreadable",
		"user_agents_unreadable",
		"sandbox_keygen_failed",
		"sandbox_users_failed",
		"sandbox_workspace_refresh_failed",
		"browser_guard_missing",
	}
)
_SUPPORT_SENTENCE = (
	"Jarvis could not set up this agent on your workspace. Contact support and share this code: {code}."
)
# The site cannot ask a host what it supports before it pushes, so it reads the typed refusal:
# a 409 with one of these codes means the host lacks the feature these entry keys need. Only
# the agents that carry such a key are affected: they are sent again without it.
UNSUPPORTED_KEYS = {
	"user_agents_unsupported_fleet": ("model", "skills", "skill_files"),
	"user_agent_telegram_unsupported": ("telegram",),
}
# A host that cannot take skills of other sources (base-, stk-) answers one of these, depending
# on how old it is (admin checks ``user_agent_model``, then ``user_agent_skill_files``, then
# ``user_agent_skill_prefixes``). The first answer to any of them drops the other sources from
# every agent that carries some (own skills kept) and sends again; only a refusal after that
# falls through to ``UNSUPPORTED_KEYS``. ``SKILL_SOURCES`` is the marker in ``strip``: not a
# payload key, it tells ``build_payload`` to build the agent without other sources.
SKILL_SOURCE_CODES = frozenset(
	{
		"user_agents_unsupported_fleet",
		"user_agent_skill_files_unsupported",
		"user_agent_skill_prefixes_unsupported",
	}
)
SKILL_SOURCES = "skill_sources"
SKILL_SOURCES_OFF = "_skill_sources_off"  # the row flag ``build_payload`` sets from the marker
SKILL_SOURCES_DROPPED = "user_agent_skill_prefixes_unsupported"
# An agent whose own skills leave no room for every base skill (the wire caps): own skills win.
SKILLS_LEFT_OUT = "base_skills_left_out"
# STK-3: a pinned stack that cannot go (deleted, no longer shared, its version gone), and stack
# skills with no room or that break the wire rules. Own and base skills win over stack skills.
STACK_UNAVAILABLE = "stack_unavailable"
STACK_SKILLS_LEFT_OUT = "stack_skills_left_out"
# Row keys ``build_payload`` sets: the agent's stack delivery (``pins.delivery``), and the stack
# skills ``_framework_keys`` had no room for.
STACK_DELIVERY = "_stack_delivery"
STACK_LEFT_OUT = "_stack_skills_left_out"
# The row key ``build_payload`` sets: the goal runtime verdict (``user_agents.goals_runtime_ok``),
# read once per push. A row without it (a single entry built elsewhere) reads it itself.
GOALS_RUNTIME_OK = "_goals_runtime_ok"
# Notes after which the agent still runs as sent: Synced with the sentence, never Failed.
SYNCED_NOTES = frozenset(
	{"model_not_offered", SKILL_SOURCES_DROPPED, SKILLS_LEFT_OUT, STACK_UNAVAILABLE, STACK_SKILLS_LEFT_OUT}
)
_MAX_ATTEMPTS = 6
_CODE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_SENTENCES = {
	"InvalidUserAgents": "The runtime refused this agent's settings. Check its instructions and tools, then save again.",
	"NoRunningTenant": "Your Jarvis workspace is not running right now. Use Retry sync once it is back.",
	"user_agents_disabled": "Custom agents are not switched on for this workspace yet. Ask your Jarvis admin to contact support.",
	"user_agents_unsupported_fleet": "This workspace's host is too old for custom agents. Ask support to update it, then use Retry sync.",
	"user_agents_unsupported_image": "This workspace runs an older Jarvis runtime that cannot host custom agents. Ask support to update it, then use Retry sync.",
	"sandbox_image_unconfigured": "Shell access is not set up on this workspace yet. Turn off Allow shell, or ask support to set it up.",
	"browser_limit": user_agents.BROWSER_LIMIT_SENTENCE,
	"browser_image_unconfigured": "Web browsing is not set up on this workspace yet. Turn off the browser option, or ask support to set it up.",
	"browser_start_failed": "The agent's browser did not start. Use Retry sync in a minute.",
	"apply_in_progress": "Another change is being applied to your workspace. Use Retry sync in a minute.",
	"job_running": "Your workspace is busy with another job right now. Use Retry sync in a minute.",
	"overloaded": "Your workspace is too busy to apply this agent right now. Use Retry sync in a minute.",
	"healthz_timeout": "Your workspace restarted to apply this agent and did not come back in time. Use Retry sync in a minute.",
	"user_agents_not_loaded": "Your workspace has not loaded this agent yet. Use Retry sync in a minute.",
	"RateLimitExceeded": "Too many agent changes in the last hour. Use Retry sync in a few minutes.",
	"FleetError": "Jarvis could not apply this agent to your workspace. Use Retry sync in a minute.",
	"admin_unreachable": "Jarvis could not reach your workspace to apply this agent. Use Retry sync in a minute.",
	"admin_auth": "This site is not connected to Jarvis. Ask your Jarvis admin to reconnect it, then use Retry sync.",
	"admin_outdated": "This workspace's control plane cannot apply custom agents yet. Ask support to update it, then use Retry sync.",
	"changed_during_sync": "This agent changed while it was being applied. Use Retry sync to send the latest version.",
	"settings_changed": "A workspace setting changed, so Jarvis is applying this agent again. This takes a minute.",
	"telegram_guard_missing": "This workspace's runtime cannot check Telegram senders safely yet. Turn off Telegram for this agent, or ask support to update it.",
	"telegram_policy_unreadable": "The saved Telegram settings on your workspace could not be read. Contact support.",
	"user_agent_telegram_unsupported": "This workspace's server cannot run Telegram bots for agents yet. Turn off Telegram for this agent, or ask support to update the server.",
	"user_agent_skill_prefixes_unsupported": "This workspace's server cannot load Jarvis's built-in skills yet, so this agent runs without them. Ask support to update it, then use Retry sync.",
	"base_skills_left_out": "This agent has too many skills of its own to also get all of Jarvis's built-in skills, so some were left out. Remove a skill to make room.",
	"stack_unavailable": "A stack this agent uses was deleted or is no longer shared with you, so the agent runs without it. See the agent's Abilities tab.",
	"stack_skills_left_out": "Some skills of this agent's stacks did not fit, so they were left out. Remove a skill or a stack to make room.",
	"model_not_offered": "The model this agent was set to is no longer offered on this workspace, so it uses the workspace default. Pick a model again on the agent.",
	"runtime_missing": "The runtime did not confirm this agent. Use Retry sync, and contact support if it keeps failing.",
	"unexpected": "Something went wrong while applying this agent. Use Retry sync, and contact support if it keeps failing.",
}


def on_browser_switch_changed() -> None:
	"""The site's browser switch decides whether pushes carry ``browser``, so every
	enabled agent with a browser waits for a push again (Pending, so not ready until
	the runtime matches) and one push is queued."""
	if not user_agents.is_enabled():
		return
	# System context: a settings change concerns every owner's agents.
	names = frappe.get_all(DOCTYPE, filters={"enabled": 1, "allow_browser": 1}, pluck="name")
	if not names:
		return
	_set(names, "Pending", "")
	request_sync()


def on_computer_switch_changed() -> None:
	"""The site's computer switch (admin's, ``computer_fleet.enabled``) decides whether an
	agent with the computer gets the computer tools and the computer line, so those agents wait for a push
	again and one push is queued. When the site stops offering the computer, no computer
	opens any more and every open one gets the normal close: its final save, then its destroy
	(``computer.release_everything``)."""
	from jarvis.agents import computer

	if not computer.available():
		computer.safely(lambda: computer.release_everything("the computer was switched off for this site"))
	if not user_agents.is_enabled():
		return
	# System context: a settings change concerns every owner's agents.
	names = frappe.get_all(DOCTYPE, filters={"enabled": 1, "computer": 1}, pluck="name")
	if not names:
		return
	_set(names, "Pending", "")
	request_sync()


def on_goal_runtime_changed(before, after) -> None:
	"""BASE-11: the goal tools (and HR-13) go only to the agents of an all Claude plan pool
	(``user_agents.goals_runtime_ok``). When a Jarvis Settings save flips that verdict, every
	enabled agent waits for a push again and one push is queued, so an agent never keeps the
	goal tools on a pool whose failover leg would continue a goal by itself."""
	# Only when the tools go away (L1): the pool is applied by its own job after this save, so a
	# push now could hand out the tools before an all Claude pool is on the runtime. The other
	# way, ``goals_verdict`` waits for the applied pool and the sweep sends them then.
	if not user_agents.goals_runtime_ok(before) or user_agents.goals_runtime_ok(after):
		return
	# The runtime's pool is no longer known to be all Claude plan until its apply says so.
	user_agents.forget_pool_applied()
	if not user_agents.goals_on():
		return
	push_all_again()


def push_all_again() -> list[str]:
	"""Mark every enabled agent Pending with ``PUSH_AGAIN`` (its sentence replaces any old one;
	a Failed row keeps its own) and queue one push, as a save of each would. Returns the names
	marked. The push goes whenever any enabled agent exists, Failed ones included: the payload
	carries every enabled agent, so a removal is never skipped because of a status. Nothing
	while user agents are off (the runtime then has none). Used by the hooks above that change
	what every agent gets, the deploy patches and ``repush_all``."""
	names = _mark_all()
	if _any_enabled():
		request_sync()
	return names


def _any_enabled() -> bool:
	"""Whether a push has anything to carry (every enabled agent, whatever its status)."""
	return user_agents.is_enabled() and bool(frappe.db.exists(DOCTYPE, {"enabled": 1}))


def _mark_all() -> list[str]:
	"""``push_all_again`` without the push (the sweep asks for it behind its back-off)."""
	if not user_agents.is_enabled():
		return []
	# System context: a site change concerns every owner's agents. A Failed row keeps its
	# status and its sentence (what the owner has to do); the push carries it anyway, as it
	# carries every enabled agent, and records what comes of it.
	names = frappe.get_all(DOCTYPE, filters={"enabled": 1, "sync_status": ["!=", "Failed"]}, pluck="name")
	_set(names, "Pending", PUSH_AGAIN)
	return names


def goals_verdict() -> bool:
	"""The goal verdict a push is built with (``user_agents.goal_tools``' ``runtime_ok``): the
	pool, read fresh, is all Claude plan (``goals_runtime_ok``) AND the runtime is known to hold
	this very pool (``user_agents.pool_applied_ok``: the applied pool's fingerprint, stored on
	Jarvis Settings by the pool stamps, equals the current pool's, so a record left by an older
	apply never counts for a newer pool). Not known is no. So the tools never go out before an
	all Claude pool reaches the runtime (a pool save is applied by a job of its own); an unrelated save that keeps the
	pool all Claude plan does not take them back."""
	return bool(user_agents.goals_runtime_ok(fresh=True) and user_agents.pool_applied_ok())


def goals_sent() -> bool | None:
	"""Whether the last push admin took carried the goal tools; None when not known (a caller
	that would take tools away counts that as "may be on the runtime")."""
	got = frappe.cache.get_value(GOALS_SENT_KEY, expires=True)
	return None if got is None else bool(cint(got))


def repush_all() -> int:
	"""Bench helper: send every enabled agent to the runtime again, for a change that no save
	triggers (the site config switch ``jarvis_agent_goals``, for one). Run it with
	``bench --site <site> execute jarvis.chat.user_agent_sync.repush_all``; returns how many
	agents wait for the push. ``bench execute`` commits, and the push runs after the commit."""
	return len(push_all_again())


def refresh_goal_gate() -> str:
	"""Bench helper, rarely needed: the goal tools need a record that the runtime holds the
	current, all Claude plan pool (``user_agents.pool_applied_ok``), written by the pool stamps
	and, on the release, by patch ``v2_39_goal_pool_record``. A push whose answer never came
	back leaves none; the sweep then calls this behind its own back-off (``_recover_goal_gate``).
	This asks for that apply now (``jarvis_settings.request_resync``, the Resync button's verb;
	an unchanged pool is a no-op apply) when the pool is all Claude plan and goals are on; its
	stamp writes the record, and the sweep then pushes the agents with the tools. Run it with
	``bench --site <site> execute jarvis.chat.user_agent_sync.refresh_goal_gate``; returns the
	leg queued, or "" when nothing is asked."""
	from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import request_resync

	if not (user_agents.is_enabled() and user_agents.goals_on() and user_agents.goals_runtime_ok(fresh=True)):
		return ""
	# get_single to call request_resync, which calls the doc's own enqueue methods.
	return request_resync(frappe.get_single(user_agents.SETTINGS))


def on_connector_changed(doc, method=None) -> None:
	"""A connector was added, removed or switched on or off. Whether a level agent has the
	connected-app tools depends on the site having an enabled connector
	(``user_agents.addon_tools``), so those agents wait for a push again and one is queued.
	An edit that leaves ``enabled`` alone changes nothing here."""
	if method == "on_update" and not doc.has_value_changed("enabled"):
		return
	if not user_agents.is_enabled():
		return
	# System context: a connector change concerns every owner's agents.
	names = frappe.get_all(
		DOCTYPE,
		filters={
			"enabled": 1,
			"ability_level": ["in", [user_agents.LEVEL_READ, user_agents.LEVEL_CHANGE]],
			"apps_enabled": 1,
		},
		pluck="name",
	)
	if not names:
		return
	_set(names, "Pending", "")
	request_sync()


def request_sync() -> None:
	"""Ask for one push after the current transaction commits (inline in tests).

	The dedupe check runs at COMMIT time, not at the call: with ``enqueue_after_commit`` the
	check ran when each call was made, so two calls in one transaction (a create saves the
	agent and asks again from a child save) both passed it and both queued the job."""
	if frappe.flags.in_test or frappe.flags.run_admin_sync_inline:
		_enqueue_sync(now=True)
		return
	frappe.db.after_commit.add(_enqueue_sync)


def _enqueue_sync(now: bool = False) -> None:
	frappe.enqueue(
		"jarvis.chat.user_agent_sync.run_sync",
		queue="long",
		timeout=TIMEOUT_S,
		now=now,
		job_id=JOB_ID,
		deduplicate=True,
	)


def build_payload(
	strip: dict | None = None,
	dropped_models: set | None = None,
	left_out: dict | None = None,
	stack_notes: dict | None = None,
	seen: dict | None = None,
) -> list[dict]:
	"""The fleet ``user_agents`` list: every enabled agent of the site. An agent's
	``browser`` key is present only while the site's browser switch is on and the
	agent has the browser; otherwise it is left out (an older control plane refuses
	unknown keys). ``strip`` maps an agent id to entry keys to leave out (a host that
	refused them). A ``model`` the pool no longer offers is always left out, and its
	agent id is added to ``dropped_models`` when the caller passes a set. ``strip`` may also
	hold ``SKILL_SOURCES`` for an agent: it is then built without base and stack skills (body
	line included). ``left_out`` (agent id to slugs): the base skills an agent had no room for.
	``stack_notes`` (agent id to code): ``STACK_UNAVAILABLE`` for an agent with a pinned stack
	that cannot go, else ``STACK_SKILLS_LEFT_OUT`` when some stack skills were left out.
	``seen["goals"]``: whether the goal tools went out (``goals_on`` and ``goals_verdict``)."""
	# System context: the sync covers every owner's agents, not the caller's.
	rows = frappe.get_all(
		DOCTYPE,
		filters={"enabled": 1},
		fields=[
			"name",
			"owner",
			"agent_id",
			"agent_name",
			"description",
			"instructions",
			"tools_json",
			"ability_level",
			"allow_shell",
			"enabled",
			"allow_browser",
			"browser_mode",
			"browser_sites",
			"model_ref",
			"memory_enabled",
			"routines_enabled",
			"apps_enabled",
			"files_enabled",
			# W70: the email extra; absent on a bench that has not migrated yet (reads as off)
			*(["email_enabled"] if frappe.db.has_column("Jarvis User Agent", "email_enabled") else []),
			"telegram_enabled",
			"computer",
			"computer_sites_mode",
			# the persona's routine line reads it; absent on a bench that has not migrated yet
			*(
				["computer_in_routines"]
				if frappe.db.has_column("Jarvis User Agent", "computer_in_routines")
				else []
			),
			*_web_field(),
			# Teamwork: the Teammates setting decides whether the agent gets ask_agent
			*user_agents.team_fields(),
			# the persona's Telegram line reads it; absent on a bench that has not migrated yet
			*(["telegram_changes"] if frappe.db.has_column("Jarvis User Agent", "telegram_changes") else []),
			# TPL-1: the owner's company notes, after the brief; absent before the migrate
			*(["company_notes"] if frappe.db.has_column("Jarvis User Agent", "company_notes") else []),
		],
		order_by="creation asc",
	)
	browser_on = user_agents.browser_switch_on()
	rows = [row for row in rows if user_agents.ID_RE.match(row.agent_id or "")]
	own = own_skills.files_by_agent([row.name for row in rows])
	stacks = _stack_deliveries(rows)
	for row in rows:
		row["own_skills"] = own.get(row.name, [])
		row[STACK_DELIVERY] = stacks.get(row.name) or pins.empty_delivery()
		if SKILL_SOURCES in (strip or {}).get(row.agent_id, ()):
			row[SKILL_SOURCES_OFF] = True
	# BASE-11: one read of the pool for the whole push, not one per agent; fresh, never the copy
	# this job cached at its start (a save of the pool may have landed since).
	goals_ok = goals_verdict()
	if seen is not None:
		seen["goals"] = bool(goals_ok and user_agents.goals_on())
	for row in rows:
		row[GOALS_RUNTIME_OK] = goals_ok
	gone = _unoffered_models(rows)
	if dropped_models is not None:
		dropped_models.update(gone)
	entries = []
	for row in rows:
		entry = _entry(row, browser_on, drop_model=row.agent_id in gone)
		for key in (strip or {}).get(row.agent_id, ()):
			entry.pop(key, None)
		if left_out is not None and row.get(SKILLS_LEFT_OUT):
			left_out[row.agent_id] = list(row[SKILLS_LEFT_OUT])
		if stack_notes is not None:
			code = _stack_note(row)
			if code:
				stack_notes[row.agent_id] = code
		entries.append(entry)
	return entries


def _stack_deliveries(rows: list) -> dict:
	"""``pins.delivery`` for the rows; a failure to read the pins fails no push: it is logged
	and every agent goes without stacks."""
	try:
		return pins.delivery(rows)
	except Exception:
		frappe.log_error(title="Jarvis: agent stacks unreadable", message=frappe.get_traceback())
		return {}


def _stack_note(row) -> str:
	"""The stack code to record for an agent after ``_entry`` built it, or ""."""
	if row.get(SKILL_SOURCES_OFF):
		return ""
	if (row.get(STACK_DELIVERY) or {}).get("unavailable"):
		return STACK_UNAVAILABLE
	return STACK_SKILLS_LEFT_OUT if row.get(STACK_LEFT_OUT) else ""


def stack_delivery(row) -> dict:
	"""The agent's stack delivery (``pins.delivery``): the one ``build_payload`` stored on the
	row, else read now for a row with a ``name`` (and stored on it when it is a dict)."""
	got = row.get(STACK_DELIVERY)
	if got is not None:
		return got
	got = pins.empty_delivery()
	if row.get("name"):
		owner = row.get("owner") or frappe.db.get_value(DOCTYPE, row.get("name"), "owner")
		got = _stack_deliveries([frappe._dict(name=row.get("name"), owner=owner)]).get(row.get("name")) or got
	if isinstance(row, dict):
		row[STACK_DELIVERY] = got
	return got


def _web_field() -> list[str]:
	"""``web_enabled`` once the site has the column: a bench that runs this code before its
	migrate keeps pushing (the switch then reads as its default)."""
	from jarvis.agents import web

	return [web.FIELD] if frappe.db.has_column(DOCTYPE, web.FIELD) else []


def _unoffered_models(rows: list) -> set:
	"""Agent ids whose ``model_ref`` the workspace pool does not offer now. An unreadable
	pool drops nothing: that is no proof the model is gone."""
	picked = [row for row in rows if (row.get("model_ref") or "").strip()]
	if not picked:
		return set()
	offered = {m["ref"] for m in card.models_offered()}
	if not offered:
		return set()
	return {row.agent_id for row in picked if row.model_ref.strip() not in offered}


def body_for(
	row, *, browser: bool = False, computer: bool = False, web: str = "", goals: bool = False
) -> str:
	"""The agent's AGENTS.md: the framework sections (``agent_persona``) plus the owner's
	instructions. ``web``: ``search``, ``read`` or "" (``web.mode_of``). ``goals``: the goal
	tools reach this agent (``user_agents.goal_tools``), so the house rules carry HR-13."""
	from jarvis.chat import agent_persona

	return agent_persona.compose(
		row,
		tools=user_agents.effective_tools(row),
		browser=browser,
		computer=computer,
		web=web,
		goals=goals,
		skills=bool(row.get("own_skills")) or any(files for _prefix, files in _extra_skill_sources(row)),
	)


def run_sync(again: bool = False) -> None:
	"""Background job: push the set, again while it changes, and record the outcome. Rows
	marked ``PUSH_AGAIN`` while it ran stay Pending and get one follow-up job (``again``),
	which queues none itself: the sweep (``retry_pending``) takes what is left."""
	from jarvis._redis_lock import redis_lock

	with redis_lock(_LOCK, timeout_s=TIMEOUT_S, blocking_timeout_s=60.0) as acquired:
		if not acquired:
			_record_failure("apply_in_progress")
			return
		landed: list = []
		frappe.cache.set_value(PUSHING_KEY, time.time(), expires_in_sec=TIMEOUT_S)
		try:
			try:
				sent = _send_until_settled()
				# The guarded updates (``_set``) touch rows a save may have changed after this
				# transaction's snapshot; with snapshot isolation that is a 1020, so the record
				# starts on a fresh snapshot and is replayed once from a new one if it loses.
				landed = _replayed(lambda: _record_success(*sent), "user agents sync: record the push")
				# Before the commit, so a chat waiting on the agent sees "warming" the moment the
				# row reads Synced, and the event goes out only with the commit.
				_announce_synced(landed)
			except Exception as exc:
				frappe.db.rollback()
				code = classify(exc)
				if code == "unexpected":
					frappe.log_error(title="Jarvis: user agents sync failed", message=frappe.get_traceback())
				_replayed(lambda: _record_failure(code), "user agents sync: record the failure")
			# The outcome is committed before the check, so the check sees every mark committed since.
			# A row left changed (a save during the push, F9) gets the follow-up push too.
			_commit()
		finally:
			frappe.cache.delete_value(PUSHING_KEY)
		marked = bool(
			frappe.db.exists(
				DOCTYPE,
				{"sync_status": "Pending", "sync_error": ["in", (PUSH_AGAIN, "changed_during_sync")]},
			)
		)
	if marked and not again:
		_push_again()


def retry_pending() -> None:
	"""Scheduler, every 5 minutes: ask for one push while an agent waits for one that nobody
	will send. A row is waiting when it is Pending with a retryable code, a site change mark
	(``PUSH_AGAIN``) or no code, and is enabled or was on the runtime (to remove). That covers
	a busy or unreachable control plane after a pool change, a mark left after the follow-up
	job, and a push lost with its job. Nothing while a sync job is queued or running, and the
	back-off (``SWEEP_STEPS_MIN``) bounds the asks; one small read when nothing waits. It also
	settles the goal tools (``_goals_drift``) and asks for a pool apply when the goal gate has
	no record of an applied all Claude pool (``_recover_goal_gate``, its own back-off)."""
	if not user_agents.is_enabled():
		# No agent on the runtime: no goal gate episode can be going on.
		_gate_settled()
		return
	from frappe.utils.background_jobs import is_job_enqueued

	if is_job_enqueued(JOB_ID) or is_job_enqueued(JOB_ID_AGAIN):
		return
	# System context: the sweep concerns every owner's agents.
	rows = frappe.get_all(
		DOCTYPE, filters={"sync_status": "Pending"}, fields=["enabled", "synced_at", "sync_error"]
	)
	waiting = [
		r
		for r in rows
		if (cint(r.enabled) or r.synced_at) and (not r.sync_error or is_retryable(r.sync_error))
	]
	drift = "" if waiting else _goals_drift()
	if drift == MARK:
		# L1 and L2: the runtime may hold goal tools the site no longer gives (the pool left
		# all Claude plan, or the goals switch went off): every agent waits for a push. Which
		# rows change status (not Failed ones) is not whether a push is needed: any enabled
		# agent, Failed included, is carried by it.
		_mark_all()
		waiting = [MARK] if _any_enabled() else []
	elif drift == ASK:
		# F8: not known what went out: one push settles it, no row changes status.
		waiting = [ASK]
	elif drift == ADD:
		# F-A3: the tools are to be added (an all Claude pool finished applying). Missing tools
		# is the safe side, so no row is marked: every agent stays usable and one push brings
		# them. The drift is read again on every sweep, so a push that fails is asked again.
		waiting = [ADD] if _any_enabled() else []
	# F-A1: never raises; its own back-off.
	_recover_goal_gate()
	if not waiting:
		frappe.cache.delete_value(SWEEP_KEY)
		return
	if _sweep_due(drift or ROWS):
		request_sync()


MARK = "mark"
ASK = "ask"
ADD = "add"
# The sweep's reason when rows wait (no drift is read then), kept in ``SWEEP_KEY`` beside the
# drift kinds.
ROWS = "rows"


def _goals_drift() -> str:
	"""What the sweep does about the goal tools: the last push admin took (``sent``) against
	what the site gives now (``given``: the goals switch AND ``goals_verdict``). The truth
	table (F-A3); a lost record always means "tools may be live", a removal never waits:

	=========  =======  ===================  =========================================
	sent       given    pool push in flight  result
	=========  =======  ===================  =========================================
	not known  any      any                  ``ASK``: one push, no row marked (F8)
	1          0        any                  ``MARK``: every agent Pending, push now
	0          1        no                   ``ADD``: one push, no row marked
	0          1        yes (``_pool_push_   "": wait; a later sweep adds them once
	                    in_flight``)
	1          1        any                  "": nothing to do
	0          0        any                  "": nothing to do
	=========  =======  ===================  =========================================

	An add waits for the pool apply: its stamp moves ``given`` or settles the pool, so the
	agents are pushed once, after it. A removal never waits: after a pool push starts, the
	stored record cannot tell "the runtime is moving between two all Claude pools" from "it
	may hold a mixed pool after a removal push failed". So a change from one all Claude pool
	to another (a new fingerprint) still pushes twice: without the tools at once, with them
	after the stamp. Only the first marks the agents."""
	sent = goals_sent()
	if sent is None:
		return ASK
	given = bool(user_agents.goals_on() and goals_verdict())
	if sent == given:
		return ""
	if sent:
		return MARK
	return "" if _pool_push_in_flight() else ADD


def _pool_push_in_flight() -> bool:
	"""A pool push was asked and has not finished: ``last_sync_status`` is "pending..." and it
	was asked less than ``POOL_PUSH_WAIT_S`` ago (a pending state left behind does not hold
	an add for ever). Not readable: False (the add goes now, as before)."""
	from frappe.utils import get_datetime, time_diff_in_seconds

	try:
		status = frappe.db.get_single_value(user_agents.SETTINGS, "last_sync_status", cache=False)
		asked = frappe.db.get_single_value(user_agents.SETTINGS, "last_sync_requested_at", cache=False)
		if not str(status or "").startswith("pending") or not asked:
			return False
		return time_diff_in_seconds(now_datetime(), get_datetime(asked)) < POOL_PUSH_WAIT_S
	except Exception:
		return False


def _recover_goal_gate() -> None:
	"""F-A1: a pool POST that admin applied but whose answer timed out converges to "ok"
	without the goal gate record (the converge stamp may not record a pool admin never
	answered for, security review F3), so the goal tools would stay off until the next pool
	change. When goals are on, the pool is all Claude plan, its apply finished ("ok"), the
	record does not name it and an enabled agent exists, this asks for one pool apply
	(``refresh_goal_gate``). It also covers a site whose user agents were off at the release
	patch (item 6): its first sweep after the switch-on asks.

	The asks are capped (``GATE_RECOVERY_STEPS_S``): when every answer is lost (or the worker
	is killed), the record can never be written, and each ask sets the pool status to pending,
	re-syncs the custom and learned skills and, when admin refuses it, turns "ok" into
	"failed". So: an ask at once, then after 30 minutes, after 2 hours, then once a day; after
	the 3rd, one Error Log line (``GATE_STUCK_TITLE``). The count starts over once the gate
	needs no help (``_gate_settled``): the record names the pool, the pool is not all Claude
	plan, or goals are off.

	Why this cannot record a pool the runtime does not hold: the asked apply is an ordinary
	pool push. Its worker re-reads the current settings, blanks ``PUSHED_FP`` before the POST
	(``goal_push_starting``), and writes ``APPLIED_FP`` only for the doc it pushed and only
	once admin answered (``_stamp_pool_applied_ok`` / a converge with ``pushed=True``). A POST
	that times out again leaves the record empty, and the next ask waits for its step.
	It never takes tools away, so it never delays a removal. Never raises."""
	try:
		if (
			not user_agents.goals_on()
			or user_agents.pool_applied_ok()
			or not user_agents.goals_runtime_ok(fresh=True)
		):
			_gate_settled()
			return
		got = _gate_state()
		if got is not None and time.time() < float(got.get("at") or 0):
			return
		status = frappe.db.get_single_value(user_agents.SETTINGS, "last_sync_status", cache=False)
		if not str(status or "").startswith("ok") or not _any_enabled():
			return
		# A lost state (None) is read as the late stage: this ask counts as the one that logs.
		tries = (GATE_RECOVERY_LOG_AFTER - 1 if got is None else cint(got.get("tries"))) + 1
		wait_s = GATE_RECOVERY_STEPS_S[min(tries, len(GATE_RECOVERY_STEPS_S)) - 1]
		_set_gate_state(tries, time.time() + wait_s)
		if tries == GATE_RECOVERY_LOG_AFTER:
			frappe.log_error(title=GATE_STUCK_TITLE, message=GATE_STUCK_MESSAGE.format(tries=tries))
		refresh_goal_gate()
	except Exception:
		frappe.log_error(title="Jarvis: goal gate recovery failed")


def _gate_state() -> dict | None:
	"""The stored ``{"tries", "at"}``, or None when there is none (lost) or it has an older
	shape (the plain 1 an earlier back-off wrote)."""
	got = frappe.cache.get_value(GATE_RECOVERY_KEY, expires=True)
	return got if isinstance(got, dict) else None


def _set_gate_state(tries: int, at: float) -> None:
	frappe.cache.set_value(GATE_RECOVERY_KEY, {"tries": tries, "at": at}, expires_in_sec=GATE_RECOVERY_KEEP_S)


def _gate_settled() -> None:
	"""The goal gate needs no help now: the count starts over (written only when it changes,
	so a quiet site costs one read a sweep)."""
	got = _gate_state()
	if got is None or cint(got.get("tries")) or float(got.get("at") or 0):
		_set_gate_state(0, 0)


def _sweep_due(kind: str = ROWS) -> bool:
	"""True when the back-off lets this sweep ask for a push, and then moves it one step on.

	``kind``: why the sweep asks (``ROWS``, ``MARK``, ``ASK`` or ``ADD``), kept in the key. A
	new kind starts the back-off over, so an add that follows a removal push (or the other
	way) is not held 10 to 60 minutes behind the wait the other one left. No storm: the sweep
	runs every 5 minutes, an add still waits for a pool push in flight (``_goals_drift``), and
	a kind changes only when the state behind it does; a refusal that keeps coming keeps its
	kind and climbs the steps. A key without a kind (older code) counts as ``ROWS``."""
	now = time.time()
	got = frappe.cache.get_value(SWEEP_KEY, expires=True) or {}
	if (got.get("kind") or ROWS) != kind:
		got = {}
	if now < float(got.get("at") or 0):
		return False
	step = cint(got.get("step"))
	wait_s = SWEEP_STEPS_MIN[min(step, len(SWEEP_STEPS_MIN) - 1)] * 60
	# Kept a while past the longest wait, so a quiet site starts over.
	frappe.cache.set_value(
		SWEEP_KEY, {"step": step + 1, "at": now + wait_s, "kind": kind}, expires_in_sec=6 * 3600
	)
	return True


def _push_again() -> None:
	"""Queue the follow-up job, after this job let go of the lock (inline in tests)."""
	run_inline = bool(frappe.flags.in_test or frappe.flags.run_admin_sync_inline)
	frappe.enqueue(
		"jarvis.chat.user_agent_sync.run_sync",
		queue="long",
		timeout=TIMEOUT_S,
		now=run_inline,
		job_id=JOB_ID_AGAIN,
		deduplicate=True,
		again=True,
	)


def _replayed(fn, label: str) -> None:
	from jarvis.chat import txn

	return txn.replay_on_conflict(fn, label=label, fresh=True)


def _commit() -> None:
	"""Commit inside the sync job: it releases the row locks of the last write and gives the
	next read a new snapshot, so a build sees every save committed before it. Not in tests,
	which run in one transaction they roll back. ``run_sync`` rolls back on any error."""
	if not frappe.flags.in_test:
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- see the docstring


def _take_marks() -> None:
	"""Before a build: clear ``PUSH_AGAIN`` from every row that carries it (the build covers
	what it was marked for), then commit. The update waits for a save that is still writing a
	mark, and the commit makes the build read after it."""
	table = frappe.qb.DocType(DOCTYPE)
	(
		frappe.qb.update(table)
		.set(table.sync_error, "")
		.set(table.sync_error_message, "")
		.where(table.sync_error == PUSH_AGAIN)
	).run()
	_commit()


def classify(exc: BaseException) -> str:
	"""A stable code for a failed push. Reads admin's machine code, never its prose."""
	from jarvis.exceptions import (
		AdminAuthError,
		AdminRateLimitedError,
		AdminUnreachableError,
		AdminValidationError,
	)

	if isinstance(exc, AdminRateLimitedError):
		return "RateLimitExceeded"
	if isinstance(exc, AdminAuthError):
		return "admin_auth"
	code = _safe_code(getattr(exc, "code", ""))
	if isinstance(exc, AdminValidationError):
		from jarvis.admin_client import is_method_not_found

		# An admin without push_user_agents yet answers Frappe's own "no such
		# method", which carries no code.
		if not code and is_method_not_found(exc):
			return "admin_outdated"
		return code or "InvalidUserAgents"
	if isinstance(exc, AdminUnreachableError):
		return code or _safe_code(getattr(exc, "admin_code", "")) or "admin_unreachable"
	return "unexpected"


def is_retryable(code: str) -> bool:
	return code in RETRYABLE


def _safe_code(value) -> str:
	"""An admin code fit to store and show: a short identifier, else ""."""
	code = str(value or "").strip()
	return code if _CODE_RE.fullmatch(code) else ""


def sentence_for(code: str) -> str:
	"""The sentence stored beside ``code``. A code that needs support, or one this
	bench does not know, names the code so support can act on it."""
	return _SENTENCES.get(code) or _SUPPORT_SENTENCE.format(code=code or "unknown")


def _entry(row, browser_on: bool = False, drop_model: bool = False) -> dict:
	from jarvis.agents import web

	browser = user_agents.browser_payload(row) if browser_on else None
	tools = user_agents.effective_tools(row)
	# The computer line only when the computer tools really reach the agent (Amendments 17).
	computer = set(user_agents.COMPUTER_TOOLS) <= set(tools)
	# The runtime's own web names, never prefixed: they are not Jarvis tools (step 1 of the web).
	web_tools = web.tools_for(row, tools)
	others = [user_agents.TOOL_PREFIX + t for t in tools] + web_tools
	# BASE-11 (wave 15): the runtime's goal names, only on an all Claude plan pool (claude-cli);
	# the persona's goals rule (HR-13) goes out exactly when they do.
	goals = user_agents.goal_tools(row, others, runtime_ok=row.get(GOALS_RUNTIME_OK))
	entry = {
		"id": row.agent_id,
		"body": body_for(
			row, browser=browser is not None, computer=computer, web=web.mode_of(web_tools), goals=bool(goals)
		),
		"tools_allow": others + goals,
		"sandbox": bool(cint(row.allow_shell)),
		"timeout_s": TIMEOUT_S,
	}
	if browser is not None:
		entry["browser"] = browser
	entry.update(_framework_keys(row, drop_model))
	return entry


def _framework_keys(row, drop_model: bool = False) -> dict:
	"""The frozen agents framework keys: ``model`` (provider/model or None),
	``skills`` (``own-`` names) with ``skill_files`` (the agent's own skills) and
	``telegram`` ({token, account} or None).
	Model and skills come from the validated card, ``telegram`` is the agent's own bot
	(``channels.telegram_payload``): the token is read from the Password field here and
	goes nowhere else. Like ``browser``, a key goes out only when it has a value: a
	control plane without the matching change refuses unknown keys."""
	from jarvis.agents import channels

	model: str | None = None if drop_model else (row.get("model_ref") or "").strip() or None
	telegram: dict | None = channels.telegram_payload(row)
	skill_keys = own_skills.push_keys(row)
	left_out: list[str] = []
	stack_left_out: list[str] = []
	if not row.get(SKILL_SOURCES_OFF):
		stack_left_out += list(stack_delivery(row).get("left_out") or [])
	for prefix, files in _extra_skill_sources(row):
		# The carried skills win: what has no room is left out and noted, never a refused push.
		files, dropped = base_skills.fit(skill_keys, files)
		is_stack = prefix.startswith(contract.STACK_SKILL_PREFIX)
		(stack_left_out if is_stack else left_out).extend(dropped)
		if not is_stack:
			skill_keys = merge_skill_files(skill_keys, prefix, files)
			continue
		try:
			skill_keys = merge_skill_files(skill_keys, prefix, files)
		except ValueError:
			# ``pins.delivery`` checked each file; a stack that still breaks a wire rule is left
			# out whole, never a refused push for every agent of the site.
			frappe.log_error(title="Jarvis: stack skills left out", message=frappe.get_traceback())
			stack_left_out += [f["slug"] for f in files]
	if isinstance(row, dict):
		row[SKILLS_LEFT_OUT] = left_out  # read by build_payload; a fresh list on every build
		row[STACK_LEFT_OUT] = stack_left_out
	keys = {"model": model, **skill_keys, "telegram": telegram}
	return {key: value for key, value in keys.items() if value}


def _extra_skill_sources(row) -> list[tuple[str, list[dict]]]:
	"""``[(prefix, [{slug, description, body}])]``: the skills of other sources that this agent
	gets beside its own, in push order: the base skills, then each pinned stack's. None for an
	agent whose host refused other sources (``SKILL_SOURCES_OFF``)."""
	if row.get(SKILL_SOURCES_OFF):
		return []
	return _base_skill_sources(row) + list(stack_delivery(row).get("sources") or [])


def _base_skill_sources(row) -> list[tuple[str, list[dict]]]:
	"""The base skills (BASE-9): each one whose tools the agent has (``base_skills.for_tools``).
	None while the site switch ``jarvis_agent_base_skills`` is off.

	A base skill file that cannot be read fails no push: it is logged and the agent goes
	without base skills."""
	if not base_skills.delivery_on():
		return []
	try:
		files = base_skills.for_tools(user_agents.effective_tools(row))
	except (ValueError, OSError):
		frappe.log_error(title="Jarvis: base skills unreadable", message=frappe.get_traceback())
		return []
	return [(contract.BASE_SKILL_PREFIX, files)] if files else []


def merge_skill_files(keys: dict, prefix: str, files: list[dict]) -> dict:
	"""``keys`` (``{"skills": [...], "skill_files": [...]}`` or ``{}``, as
	``own_skills.push_keys`` returns) with ``files`` of one more source appended, each slug
	already carrying ``prefix`` (``base-`` or ``stk-<stack>-``). With no files, ``keys`` comes
	back unchanged, so the push is byte for byte what it was. Raises ValueError when a file
	breaks the wire rules (contract 1.71): a wrong prefix or slug, a repeat, an empty or
	over-long text, or over the caps (32 names, 8 per stack, 400,000 characters)."""
	if not files:
		return keys
	if not contract.skill_source_prefix_ok(prefix):
		raise ValueError(f"skill source prefix {prefix!r} must be base- or stk-<stack>-")
	skills = list(keys.get("skills") or [])
	skill_files = list(keys.get("skill_files") or [])
	for f in files:
		slug, description, body = f.get("slug"), f.get("description"), f.get("body")
		if not (
			isinstance(slug, str)
			and slug.startswith(prefix)
			and len(slug) > len(prefix)
			and contract.skill_name_ok(slug)
		):
			raise ValueError(
				f"skill slug {slug!r} must be {prefix}<name> in lower-case letters, digits and dashes"
			)
		if slug in skills:
			raise ValueError(f"skill {slug!r} is listed twice")
		if not (
			isinstance(description, str)
			and description.strip()
			and len(description) <= contract.MAX_OWN_SKILL_DESCRIPTION
			and "\n" not in description
			and "\r" not in description
		):
			raise ValueError(f"skill {slug!r} needs a one-line description")
		if not (isinstance(body, str) and body.strip() and len(body) <= contract.MAX_OWN_SKILL_BODY):
			raise ValueError(
				f"skill {slug!r} needs a body of at most {contract.MAX_OWN_SKILL_BODY} characters"
			)
		skills.append(slug)
		skill_files.append({"slug": slug, "description": description, "body": body})
	_check_skill_caps(skills, skill_files)
	return {**keys, "skills": skills, "skill_files": skill_files}


def _check_skill_caps(skills: list[str], skill_files: list[dict]) -> None:
	if len(skills) > contract.MAX_SKILLS:
		raise ValueError(f"an agent can have at most {contract.MAX_SKILLS} skills")
	per_stack: dict[str, int] = {}
	for slug in skills:
		m = contract.STACK_SKILL_RE.fullmatch(slug)
		if m:
			per_stack[m.group(1)] = per_stack.get(m.group(1), 0) + 1
	if any(n > contract.MAX_STACK_SKILLS for n in per_stack.values()):
		raise ValueError(f"an agent can have at most {contract.MAX_STACK_SKILLS} skills of one stack")
	if sum(len(f["body"]) for f in skill_files) > contract.MAX_SKILLS_BODY_TOTAL:
		raise ValueError(
			f"the skills of one agent can hold at most {contract.MAX_SKILLS_BODY_TOTAL} characters"
		)


def _send_until_settled() -> tuple[list, dict, list, dict]:
	"""Send, and send again while the set changed during the send. At most
	_MAX_SENDS sends of up to 180 s each, inside the job's TIMEOUT_S. Returns
	``(last sent, admin's answer, the set as it stands after that send, notes, row stamps)``; a set
	still changing after the last send is recorded per row (``_record_success``).

	A host that refuses ``model``, ``skills`` or ``telegram`` (a typed 409) refuses the
	whole push, so every agent carrying that key is sent again without it and noted
	(``notes``: agent id to code), and the rest go through. Such a retry is not a send of
	a changed set. Each send admin takes records at once whether it carried the goal tools
	(``GOALS_SENT_KEY``), so a later error cannot leave a wrong belief; a send with no answer
	leaves it not known (``_goals_sent_unknown_unless``)."""
	from jarvis import admin_client

	strip: dict = {}
	notes: dict = {}
	gone: set = set()
	left_out: dict = {}
	stack_notes: dict = {}
	_take_marks()
	seen: dict = {}
	payload = build_payload(strip, gone, left_out, stack_notes, seen)
	stamps = _row_stamps()
	result: dict = {}
	current = payload
	sends = attempts = 0
	while sends < _MAX_SENDS:
		attempts += 1
		_goals_sent_unknown_unless(bool(seen.get("goals")))
		try:
			result = admin_client.post_push_user_agents(user_agents=payload) or {}
		except Exception as exc:
			code = classify(exc)
			if attempts >= _MAX_ATTEMPTS or not _strip_offenders(code, payload, strip, notes):
				raise
			gone, left_out, stack_notes = set(), {}, {}
			_take_marks()
			seen = {}
			payload = build_payload(strip, gone, left_out, stack_notes, seen)
			stamps = _row_stamps()
			continue
		sends += 1
		frappe.cache.set_value(GOALS_SENT_KEY, int(bool(seen.get("goals"))))
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- see rows saved during the send
		gone, left_out, stack_notes = set(), {}, {}
		_take_marks()
		seen = {}
		current = build_payload(strip, gone, left_out, stack_notes, seen)
		stamps = _row_stamps()
		if current == payload or sends == _MAX_SENDS:
			break
		payload = current
	# One note per agent, the first that applies: a dropped model, a stack that cannot go,
	# base skills with no room, then stack skills with no room.
	for agent_id in gone:
		notes.setdefault(agent_id, "model_not_offered")
	for agent_id, code in stack_notes.items():
		if code == STACK_UNAVAILABLE:
			notes.setdefault(agent_id, code)
	for agent_id in left_out:
		notes.setdefault(agent_id, SKILLS_LEFT_OUT)
	for agent_id, code in stack_notes.items():
		notes.setdefault(agent_id, code)
	return payload, result, current, notes, stamps


def _goals_sent_unknown_unless(carried: bool) -> None:
	"""Before each POST: the record of what went out (``GOALS_SENT_KEY``) becomes not known
	unless it already equals what this send carries (``carried``). Admin's answer writes it
	again; an error, a timeout, an answer lost on the way or a worker killed mid-POST leaves it
	not known, and the sweep then asks one push (``ASK``), since admin may have applied the
	send. Done before the POST, not in the error branch, so a killed worker is covered too
	(as ``goal_push_starting`` does for the pool).

	=======  =======  ============================================================
	record   carried  record while the POST has no answer
	=======  =======  ============================================================
	0        no       0: nothing with tools went out, the runtime had none
	0        yes      not known: the tools may be on the runtime now
	1        no       not known: the tools may or may not still be there
	1        yes      1: tools on the runtime whether or not this send applied
	unknown  any      not known
	=======  =======  ============================================================
	"""
	if goals_sent() is not carried:
		frappe.cache.delete_value(GOALS_SENT_KEY)


def _row_stamps() -> dict:
	"""Each agent row's ``modified`` as the build just read it (same transaction, so the same
	snapshot): the record compares against it (F9)."""
	# System context: the sync covers every owner's agents.
	return {r.name: str(r.modified) for r in frappe.get_all(DOCTYPE, fields=["name", "modified"])}


def _strip_offenders(code: str, payload: list, strip: dict, notes: dict) -> bool:
	"""Mark the agents of ``payload`` that carry a key the host refused. False when the
	code is not a capability refusal or no agent carries the key (nothing to retry).

	A skills refusal (``SKILL_SOURCE_CODES``) first drops the base and stack skills of every
	agent that carries some, own skills kept, noted ``SKILL_SOURCES_DROPPED`` (the agent
	runs without them). Only when no agent carries such a skill any more do the keys of
	``UNSUPPORTED_KEYS`` go, and their note replaces this one."""
	if code in SKILL_SOURCE_CODES:
		found = False
		for entry in payload:
			if _has_skill_sources(entry):
				strip.setdefault(entry["id"], set()).add(SKILL_SOURCES)
				notes.setdefault(entry["id"], SKILL_SOURCES_DROPPED)
				found = True
		if found:
			return True
	keys = UNSUPPORTED_KEYS.get(code)
	found = False
	for entry in payload if keys else []:
		offending = [k for k in keys if k in entry]
		if offending:
			strip.setdefault(entry["id"], set()).update(offending)
			notes[entry["id"]] = code
			found = True
	return found


def _has_skill_sources(entry: dict) -> bool:
	"""The entry carries a skill of another source (``base-`` or ``stk-``)."""
	other = (contract.BASE_SKILL_PREFIX, contract.STACK_SKILL_PREFIX)
	return any(str(slug).startswith(other) for slug in entry.get("skills") or [])


def _record_success(
	payload: list, result: dict, current: list, notes: dict | None = None, stamps: dict | None = None
) -> list:
	"""Each row against what was SENT, not what it holds now: a row saved after the
	last send is not on the runtime yet, so it stays Pending with a retryable code.

	F9, a compare and set on content: the rows are read locked (the latest committed, and no
	save can land before this write commits), and a row whose ``modified`` is not the one the
	last build read (``stamps``, from ``_row_stamps``), or that did not exist then, counts as
	changed. So a save between the last build and this record is never written Synced; the
	follow-up job (``run_sync``) or the sweep pushes it.
	One grouped update per outcome. ``notes`` (agent id to code): an agent sent without a
	key its host refuses is Failed with that code's sentence (it runs without the key);
	one with a ``SYNCED_NOTES`` code (a model no longer offered, base skills its host cannot
	take or has no room for) is Synced with the sentence: it runs as sent.

	Returns ``[(row name, owner)]`` of the new agents (never synced) that just became Synced."""
	notes = notes or {}
	sent = {entry["id"]: entry for entry in payload}
	now_held = {entry["id"]: entry for entry in current}
	confirmed = result.get("user_agents") if isinstance(result, dict) else None
	confirmed = set(confirmed) if isinstance(confirmed, list) else set(sent)
	changed, removed, missing, synced = [], [], [], []
	noted: dict[str, list] = {}
	was_pending: dict[str, str] = {}  # new agents waiting for their first push
	table = frappe.qb.DocType(DOCTYPE)
	# System context: the outcome lands on every owner's rows. Locked in primary key order, as
	# the grouped updates (``_set``) take them, so two writers never wait on each other in a
	# circle (F-A4).
	rows = (
		frappe.qb.from_(table)
		.select(table.name, table.agent_id, table.modified, table.sync_status, table.synced_at, table.owner)
		.orderby(table.name)
		.for_update()
		.run(as_dict=True)
	)
	for row in rows:
		# A NEW agent only (never synced): an edit catching up takes no event and no warm slot.
		if row.sync_status == "Pending" and not row.synced_at:
			was_pending[row.name] = row.owner
		moved = stamps is not None and stamps.get(row.name) != str(row.modified)
		if moved or sent.get(row.agent_id) != now_held.get(row.agent_id):
			changed.append(row.name)
		elif row.agent_id not in sent:
			removed.append(row.name)
		elif row.agent_id not in confirmed:
			missing.append(row.name)
		elif row.agent_id in notes:
			noted.setdefault(notes[row.agent_id], []).append(row.name)
		else:
			synced.append(row.name)
	# A row marked PUSH_AGAIN after the last build keeps its mark (``_set`` with ``keep_marked``).
	_set(changed, "Pending", "changed_during_sync", keep_marked=True)
	_set(removed, "Synced", "", keep_marked=True)
	_set(missing, "Failed", "runtime_missing", keep_marked=True)
	_set(synced, "Synced", "", keep_marked=True, synced_at=now_datetime())
	landed = list(synced)
	for code, names in noted.items():
		status = "Synced" if code in SYNCED_NOTES else "Failed"
		_set(names, status, code, keep_marked=True, synced_at=now_datetime())
		if status == "Synced":
			landed += names
	# Only the rows that were waiting: every push rewrites every row as Synced.
	return [(name, was_pending[name]) for name in landed if name in was_pending]


def _announce_synced(landed: list) -> None:
	"""Rows that just became Synced: start the warm-up of their owner's blank thread (it was
	opened while the agent synced), and tell each owner's open pages. Never raises: the push
	is already recorded, and the pages fall back to polling."""
	by_owner: dict[str, list] = {}
	for name, owner in landed:
		by_owner.setdefault(owner, []).append(name)
	for owner, names in by_owner.items():
		try:
			_warm_waiting_threads(names, owner)
			frappe.publish_realtime(SYNCED_EVENT, {"agents": names}, user=owner, after_commit=True)
		except Exception:
			frappe.log_error(title="Jarvis: user agents sync announce", message=frappe.get_traceback())


def _warm_waiting_threads(names: list, owner: str) -> None:
	"""One warm-up per blank thread of the owner's agents that just synced. ``Warmup.start``
	checks the site switch, the Claude plan, the cap and that the thread is blank, and claims
	once. Not after commit: the job is queued now, the thread rows are long committed."""
	from jarvis.chat.new_chat_warmup import Warmup

	# System context: the sync job runs as Administrator; the thread is the owner's.
	agent_ids = frappe.get_all(DOCTYPE, filters={"name": ["in", names]}, pluck="agent_id")
	for agent_id in agent_ids:
		conversation = user_agents.thread_of(agent_id, owner)
		if conversation:
			Warmup(conversation).start(user=owner, after_commit=False)


def push_started() -> bool:
	"""A push job is running now (the chat loader's "Sent to your Jarvis" line)."""
	return bool(frappe.cache.get_value(PUSHING_KEY, expires=True))


def _record_failure(code: str) -> None:
	"""Only the rows this push carried a change for: Pending rows that are enabled
	(to add or update) or were on the runtime before (to remove). A row Synced
	before (the runtime still holds it as it was), Failed for a reason of its own,
	or switched off without ever reaching the runtime keeps its state and message."""
	# System context, as in _record_success.
	rows = frappe.get_all(
		DOCTYPE, filters={"sync_status": "Pending"}, fields=["name", "enabled", "synced_at"]
	)
	carried = [r.name for r in rows if cint(r.enabled) or r.synced_at]
	_set(carried, "Pending" if is_retryable(code) else "Failed", code, keep_marked=True)


def _set(names: list, status: str, code: str, *, keep_marked: bool = False, **extra) -> None:
	"""One grouped update. ``keep_marked``: leave a row that carries ``PUSH_AGAIN`` as it is
	(a compare and set: the update reads the row as committed, so a mark that lands after the
	job's last build is never overwritten). Where snapshot isolation is on, a row changed
	after this transaction's snapshot makes the update fail with 1020 instead: the callers
	run inside ``_replayed``, which starts again from a fresh snapshot."""
	if not names:
		return
	table = frappe.qb.DocType(DOCTYPE)
	query = (
		frappe.qb.update(table)
		.set(table.sync_status, status)
		.set(table.sync_error, code)
		.set(table.sync_error_message, sentence_for(code) if code else "")
	)
	for field, value in extra.items():
		query = query.set(getattr(table, field), value)
	query = query.where(table.name.isin(names))
	if keep_marked:
		query = query.where(table.sync_error.isnull() | (table.sync_error != PUSH_AGAIN))
	query.run()
