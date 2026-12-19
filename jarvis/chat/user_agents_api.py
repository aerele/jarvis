"""SPA endpoints for "My agents" (user agents v1).

Every endpoint is POST and needs Jarvis access. The edit endpoints act only on
the CALLER's own agents (System Managers included). ``start_user_agent_chat`` and
``run_user_agent_now`` also work on an agent shared with the caller
(``jarvis.agents.access.may_use``); the chat then runs as the caller. Every endpoint but
``list_user_agents`` refuses while ``Jarvis Settings.enable_user_agents`` is off;
``list_user_agents`` answers ``enabled: False`` instead, so the SPA can hide the page.

BASE-11 (wave 15): ``get_chat_goal`` and ``end_chat_goal`` take a CONVERSATION, not an agent:
the goal of an agent chat, read from (and cleared on) the gateway. They check the chat's own
read rights (owner, or a person it is shared with for the read) and answer ``{"goal": None}``
or ``{"ok": True}`` for a normal chat, even while user agents are off.

The ``Agent`` shape every write returns (and ``list_user_agents`` lists)::

    {
        "name": str,  # row id, pass it back to the other endpoints
        "agent_id": str,  # "agent-u-<10 hex>"
        "agent_name": str,
        "description": str,
        "instructions": str,
        "enabled": bool,
        "allow_shell": bool,
        "tools": [str],  # picked tool ids, see list_pickable_tools
        "browser": {
            "enabled": bool,  # the agent has a web browser
            "mode": "listed" | "public",  # listed sites only, or any public site
            "sites": [str],  # normalised host names, [] when none are stored
        },
        "sync": {
            "status": "Pending" | "Synced" | "Failed",
            "error": str,  # machine code, "" when fine
            "message": str,  # sentence for the user, "" when fine
            "synced_at": str | None,
        },
        "schedule": {
            "enabled": bool,
            "frequency": "daily" | "weekly" | "monthly",
            "weekday": str,
            "day_of_month": int | None,
            "time": str | None,  # "HH:MM:SS"
            "prompt": str,
            "next_run_at": str | None,
        },
        "last_run": {
            "at": str | None,
            "status": "" | "Started" | "Failed",
            "error": str,
            "message": str,
            "conversation": str | None,
        },
        "ready": bool,  # enabled and sync.status Synced: Chat / Run now work
    }
"""

from __future__ import annotations

import time

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import cint, now_datetime

from jarvis.agents import door
from jarvis.chat import user_agent_scheduler, user_agent_sync, user_agents
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user

DOCTYPE = user_agents.DOCTYPE
_RETRY_LIMIT_KEY = "jarvis_user_agent_retry:{}"
_RUN_SENTENCES = door.RUN_SENTENCES


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_user_agents() -> dict:
	"""The caller's agents, oldest first.

	Returns ``{"enabled": bool, "max_agents": int, "browser_enabled": bool,
	"max_browser_agents": int, "browser_agents_in_use": int, "agents": [Agent]}``.
	``browser_enabled`` is the site's browser switch (hide the option while False);
	``max_browser_agents`` (3) caps ENABLED agents with a browser across the whole
	workspace, every owner included, and ``browser_agents_in_use`` is how many there
	are now. With the site flag off: ``enabled`` and ``browser_enabled`` False,
	``agents`` [] and ``browser_agents_in_use`` 0."""
	out = {
		"enabled": False,
		"max_agents": user_agents.MAX_PER_OWNER,
		"browser_enabled": False,
		"max_browser_agents": user_agents.MAX_BROWSER_PER_SITE,
		"browser_agents_in_use": 0,
		"agents": [],
	}
	if not user_agents.is_enabled():
		return out
	rows = frappe.get_list(
		DOCTYPE, filters={"owner": frappe.session.user}, fields=["*"], order_by="creation asc"
	)
	# A count across owners reveals no row; the editor needs it to cap the option.
	in_use = frappe.db.count(DOCTYPE, {"enabled": 1, "allow_browser": 1})
	return {
		**out,
		"enabled": True,
		"browser_enabled": user_agents.browser_switch_on(),
		"browser_agents_in_use": in_use,
		"agents": [_shape(r) for r in rows],
	}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_user_agent(name: str) -> dict:
	"""One of the caller's agents. Args: ``name`` (row id). Returns ``Agent``."""
	user_agents.require_enabled()
	return _shape(user_agents.get_owned(name))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def create_user_agent(
	agent_name: str,
	instructions: str,
	tools: list | str | None = None,
	description: str | None = None,
	allow_shell: int | str | bool = 0,
	enabled: int | str | bool = 1,
	allow_browser: int | str | bool = 0,
	browser_mode: str | None = None,
	browser_sites: list | str | None = None,
) -> dict:
	"""Create an agent owned by the caller and start its sync.

	Args: ``agent_name`` (max 140), ``instructions`` (max 12,000), ``tools`` (list of
	tool ids, or its JSON string), ``description`` (max 1,000), ``allow_shell`` and
	``enabled`` (0/1). At most 5 agents per user. Returns ``Agent`` (sync Pending).

	Browser (only while ``list_user_agents().browser_enabled``): ``allow_browser``
	(0/1); ``browser_mode`` ``"listed"`` (default) or ``"public"``; ``browser_sites``
	as a list of strings (or that list as a JSON string) or one text with one site
	per line. Sites are normalised
	(scheme, path, query and port dropped, lower-cased, repeats dropped); "listed"
	needs 1 to 30. Refused: the switch off, a line that is not a host (the message
	quotes it), more than 3 enabled browser agents on the workspace."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	doc = frappe.get_doc(
		{
			"doctype": DOCTYPE,
			"agent_name": agent_name,
			"instructions": instructions,
			"description": description or "",
			# This endpoint takes an explicit tool list, so the agent is Custom.
			"ability_level": user_agents.LEVEL_CUSTOM,
			"tools_json": _tools_value(tools),
			"allow_shell": cint(allow_shell),
			"enabled": cint(enabled),
			"allow_browser": cint(allow_browser),
			"browser_mode": _browser_mode(browser_mode or "listed"),
			"browser_sites": _sites_text(browser_sites),
		}
	)
	doc.insert()
	return _fresh(doc.name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def update_user_agent(
	name: str,
	agent_name: str | None = None,
	instructions: str | None = None,
	tools: list | str | None = None,
	description: str | None = None,
	allow_shell: int | str | bool | None = None,
	allow_browser: int | str | bool | None = None,
	browser_mode: str | None = None,
	browser_sites: list | str | None = None,
) -> dict:
	"""Change an agent's definition. Only the arguments passed change; any change
	starts a sync and makes the agent not ready until it lands. Args: ``name`` plus
	any of ``agent_name``, ``instructions``, ``tools``, ``description``,
	``allow_shell``, ``allow_browser``, ``browser_mode``, ``browser_sites`` (same
	forms and rules as ``create_user_agent``). Returns ``Agent``."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	doc = _owned_doc(name)
	for field, value in (
		("agent_name", agent_name),
		("instructions", instructions),
		("description", description),
	):
		if value is not None:
			doc.set(field, value)
	if tools is not None:
		doc.tools_json = _tools_value(tools)
		doc.ability_level = user_agents.LEVEL_CUSTOM
	if allow_shell is not None:
		doc.allow_shell = cint(allow_shell)
	if allow_browser is not None:
		doc.allow_browser = cint(allow_browser)
	if browser_mode is not None:
		doc.browser_mode = _browser_mode(browser_mode)
	if browser_sites is not None:
		doc.browser_sites = _sites_text(browser_sites)
	doc.save()
	return _fresh(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def delete_user_agent(name: str) -> dict:
	"""Delete an agent and remove it from the runtime. Its past chats stay but
	can no longer send. Args: ``name``. Returns ``{"ok": True, "name": str}``."""
	from jarvis.agents import api_agents

	# One code path with the agent panel: it clears the agent's routines first.
	api_agents.delete_agent(name)
	return {"ok": True, "name": name}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_user_agent_enabled(name: str, enabled: int | str | bool) -> dict:
	"""Switch an agent on or off (off removes it from the runtime and stops its
	schedule). Args: ``name``, ``enabled`` (0/1). Returns ``Agent``."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	doc = _owned_doc(name)
	doc.enabled = cint(enabled)
	doc.save()
	return _fresh(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_user_agent_schedule(
	name: str,
	schedule_enabled: int | str | bool,
	schedule_frequency: str | None = None,
	schedule_time: str | None = None,
	schedule_weekday: str | None = None,
	schedule_day_of_month: int | None = None,
	schedule_prompt: str | None = None,
) -> dict:
	"""Set when the agent runs on its own. Args: ``name``, ``schedule_enabled`` (0/1),
	``schedule_frequency`` (daily / weekly / monthly), ``schedule_time`` ("HH:MM[:SS]"),
	``schedule_weekday`` (Monday..Sunday, weekly), ``schedule_day_of_month`` (1..31,
	monthly), ``schedule_prompt`` (the message each run sends, required when on, max
	4,000). Omitted arguments keep their value. No sync. Returns ``Agent`` with
	``schedule.next_run_at`` recomputed (None when off)."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	doc = _owned_doc(name)
	doc.schedule_enabled = cint(schedule_enabled)
	for field, value in (
		("schedule_frequency", schedule_frequency),
		("schedule_time", schedule_time),
		("schedule_weekday", schedule_weekday),
		("schedule_day_of_month", schedule_day_of_month),
		("schedule_prompt", schedule_prompt),
	):
		if value is not None:
			doc.set(field, value)
	doc.save()
	return _fresh(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_pickable_tools() -> dict:
	"""The tools the caller may give an agent on this site, grouped by app.

	Returns ``{"max_tools": 64, "groups": [{"app": str, "label": str, "tools":
	[{"id": str, "label": str, "kind": "read" | "write"}]}]}``. ``app`` is one of
	frappe, erpnext, hrms, india_compliance, connectors; a group whose app is not
	installed is left out. Pass the ``id`` values as ``tools``."""
	user_agents.require_enabled()
	return {"max_tools": user_agents.MAX_TOOLS, "groups": user_agents.pickable_groups()}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def start_user_agent_chat(name: str) -> dict:
	"""Open the caller's chat with the agent. An agent has ONE chat thread per person:
	this returns the caller's existing thread, or creates it on the first call (two
	tabs at once still end with one). The SPA routes to the conversation and sends
	messages with the normal ``jarvis.chat.api.send_message``; the chat stays bound
	to the agent and runs as the caller. The caller owns the agent or may use it
	(shared). Refused while the agent is off or not yet synced.

	Args: ``name``. Returns ``{"conversation": str, "agent_id": str, "agent_name": str,
	"agent": str (the agent row name), "created": bool}``."""
	row = _gated_agent(name)
	conversation, created = user_agents.get_or_open_thread(row)
	return _thread_reply(row, conversation, created)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def reset_user_agent_chat(name: str) -> dict:
	"""Start over: archive the caller's current thread with the agent and open a fresh
	one. Same gates and reply as ``start_user_agent_chat``, with ``created`` true.
	The archived chat is kept; it is only no longer the thread."""
	row = _gated_agent(name)
	user = frappe.session.user
	# Lock first, as get_or_open_thread does, so a start from another tab waits.
	frappe.db.get_value(user_agents.DOCTYPE, row.name, "name", for_update=True)
	old = user_agents.thread_of(row.agent_id, user)
	if old:
		user_agents.archive_thread(old)
	from jarvis.agents import computer

	# Owner 2026-12-02 (Amendments 30, K9): Start over is a fresh chat and a fresh browser, NOT a
	# lost work folder: the open computer closes WITH its final save, the kept folder stays, and
	# the next computer gets it back.
	computer.safely(lambda: computer.close_for_person_agent(row.name, user, "the person started over"))
	conversation = user_agents.open_conversation(row)
	return _thread_reply(row, conversation, True)


def _gated_agent(name: str):
	"""The agent row ``name`` once every gate to chat with it has passed."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	row = user_agents.get_usable(name, frappe.session.user)
	# A new agent's owner may open its chat before the first push lands (the turn waits for it).
	user_agents.refuse_unusable(row, user=frappe.session.user)
	# The same gates as a turn (plan, budget), without counting: each message counts.
	door.check(row.name, frappe.session.user, kind="chat")
	return row


def _thread_reply(row, conversation: str, created: bool) -> dict:
	return {
		"conversation": conversation,
		"agent_id": row.agent_id,
		"agent_name": row.agent_name,
		"agent": row.name,
		"created": created,
	}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def run_user_agent_now(name: str, prompt: str | None = None) -> dict:
	"""Run the agent now, as a scheduled run would: a new chat with ``prompt`` (or the
	scheduled prompt when omitted) as its first message. Does not move the schedule.
	A person the agent is shared with runs it as themselves and must pass ``prompt``
	(the scheduled prompt is the owner's); their run is not stamped on the agent.
	The run passes the admission door (plan gate and the agent's daily budget).

	Args: ``name``, ``prompt`` (optional, max 4,000). Returns ``{"conversation": str,
	"run_id": str | None}``; the reply streams into that conversation."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	user = frappe.session.user
	row = user_agents.get_usable(name, user)
	user_agents.refuse_unusable(row)
	is_owner = row.owner == user
	text = (prompt or (row.schedule_prompt if is_owner else "") or "").strip()
	if not text:
		frappe.throw(_("Write what the agent should do on this run, or set a scheduled prompt first."))
	if len(text) > 4000:
		frappe.throw(_("The prompt can be at most 4,000 characters. Shorten it and try again."))
	receipt = door.admit(row.name, user, kind="chat")
	out = user_agent_scheduler.start_run(row, text, scheduled=False)
	if not out.get("ok"):
		# A run that never started does not use one of the person's runs.
		door.refund(receipt)
		# The removal of the chat opened for this run must outlive the refusal's
		# rollback of the request.
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep the cleanup before the refusal
		frappe.throw(_RUN_SENTENCES["overloaded"])
	if is_owner:
		# The card's last run is the owner's; a shared user's chat never shows there.
		user_agent_scheduler.stamp_started(row.name, now_datetime(), out["conversation"])
	return {"conversation": out["conversation"], "run_id": out.get("run_id")}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def retry_user_agent_sync(name: str) -> dict:
	"""Send the site's agents to the runtime again after a failed or stuck sync.
	Args: ``name`` (the agent the user is looking at). Returns ``Agent``, sync Pending."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	row = user_agents.get_owned(name)
	key = _RETRY_LIMIT_KEY.format(frappe.session.user)
	if not frappe.flags.in_test and frappe.cache().get_value(key, expires=True):
		frappe.throw(_("A sync was just started. Wait a moment before trying again."))
	frappe.cache().set_value(key, "1", expires_in_sec=10)
	frappe.db.set_value(
		DOCTYPE, row.name, {"sync_status": "Pending", "sync_error": "", "sync_error_message": ""}
	)
	user_agent_sync.request_sync()
	return _fresh(row.name)


# --------------------------------------------------------------------------- #
# BASE-11 (wave 15): the goal of an agent chat, read from the gateway (one source of truth: it
# sees a Stop that paused the goal and the agent's own update). No storage in the app.
# --------------------------------------------------------------------------- #
# The gateway's goal words, as the chat shows them. A limited goal is no longer pursued until an
# operator resumes it, which this app does not offer: it reads as paused, so End goal shows.
GOAL_STATUS = {
	"active": "active",
	"paused": "paused",
	"blocked": "blocked",
	"budget_limited": "paused",
	"usage_limited": "paused",
	"complete": "complete",
}
GOAL_TEXT_MAX = 300
GOAL_READ_TIMEOUT_S = 3.0
GOAL_CLEAR_TIMEOUT_S = 5.0
# ONE deadline for the whole read: the wait for a free connection, a connect it opens
# (``AgentSession.connect``'s ``deadline``) and the answer. A second try only after a pooled
# connection failed on use (the gateway closed it while it sat idle: it is dropped); never
# after a connect that failed.
GOAL_READ_BUDGET_S = 8.0
# Per chat: a goal is kept 5 s (``end_chat_goal`` drops it); "no goal" only 1 s, since a turn
# that ends just after the read may have made one; "could not read" 8 s, so a gateway that is
# down is not asked by every open tab and loop.
GOAL_CACHE_KEY = "jarvis:agent_chat_goal:{0}"
GOAL_CACHE_S = 5
GOAL_EMPTY_CACHE_S = 1
GOAL_UNKNOWN_CACHE_S = 8
# ``end_chat_goal``: ONE deadline for its read and its clear together; the read gets at most
# ``GOAL_END_READ_S`` of it, so the clear keeps time.
GOAL_END_BUDGET_S = 10.0
GOAL_END_READ_S = 5.0
# At most this many goal reads at once per person, and this many ends (each holds a web worker
# up to its budget). An end has its own counter, so slow reads never refuse it. Each counter
# lives a little longer than the longest budget, so a worker killed in the middle frees its slot.
GOAL_READS_AT_ONCE = 2
GOAL_ENDS_AT_ONCE = 1
GOAL_BUSY_KEY = "jarvis:agent_chat_goal_busy:{0}"
GOAL_END_BUSY_KEY = "jarvis:agent_chat_goal_end_busy:{0}"
GOAL_BUSY_TTL_S = int(max(GOAL_READ_BUDGET_S, GOAL_END_BUDGET_S)) + 5
UNKNOWN_GOAL = {"goal": None, "unknown": True}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
@rate_limit(key="conversation", limit=60, seconds=60)
def get_chat_goal(conversation: str) -> dict:
	"""The goal of an agent chat, for the pill above the composer. Read on chat open and when a
	turn ends (a goal only moves during a turn or on Stop). Works while agents are paused.

	The owner of the chat and a person it is shared with may read it; anyone else gets the
	not-found error of a missing chat. A normal Jarvis chat, an unreachable agent and any
	gateway error or timeout answer ``{"goal": None}``: the chat load never breaks.

	Returns ``{"goal": None}`` (the gateway said there is no goal, or this is no agent chat),
	``{"goal": {"text": str (at most 300 characters), "status": "active" | "paused" | "blocked"
	| "complete"}}``, or ``{"goal": None, "unknown": True}`` when the gateway could not be read
	in ``GOAL_READ_BUDGET_S``: the chat keeps the pill it shows and reads again later.

	At most 60 calls a minute per chat and caller address (``rate_limit`` keys on the request
	IP and ``conversation``), and ``GOAL_READS_AT_ONCE`` reads at once per person (more answer
	"unknown" at once). Answers are kept per chat after the access check: a goal
	``GOAL_CACHE_S``, no goal ``GOAL_EMPTY_CACHE_S``, could not read ``GOAL_UNKNOWN_CACHE_S``."""
	refuse_in_tool_dispatch()
	deadline = time.monotonic() + GOAL_READ_BUDGET_S
	conv, _role = _readable_chat(conversation)
	key = _agent_session_key(conv)
	if not key:
		return {"goal": None}
	cache_key = GOAL_CACHE_KEY.format(conv.name)
	kept = frappe.cache.get_value(cache_key, expires=True)
	if isinstance(kept, dict):
		return kept
	busy = frappe.cache.make_key(GOAL_BUSY_KEY.format(frappe.session.user))
	if not _take_read_slot(busy):
		return dict(UNKNOWN_GOAL)
	try:
		goal, _session_id = _read_goal(key, quiet=False, deadline=deadline)
	finally:
		_give_read_slot(busy)
	if goal is False:
		frappe.cache.set_value(cache_key, UNKNOWN_GOAL, expires_in_sec=GOAL_UNKNOWN_CACHE_S)
		return dict(UNKNOWN_GOAL)
	out = {"goal": _goal_view(goal)}
	keep = GOAL_CACHE_S if out["goal"] else GOAL_EMPTY_CACHE_S
	frappe.cache.set_value(cache_key, out, expires_in_sec=keep)
	return out


def _take_read_slot(busy: str, cap: int = GOAL_READS_AT_ONCE) -> bool:
	"""One of the person's ``cap`` slots of the counter ``busy`` (``GOAL_READS_AT_ONCE`` reads,
	or ``GOAL_ENDS_AT_ONCE`` ends), a counter with a TTL a little over the longest budget,
	``GOAL_BUSY_TTL_S``, so a worker killed mid-read frees its slot. Redis down: no cap.

	F-A5: the TTL is set only when the counter is created, in the same MULTI as the count
	(``SET NX EX`` then ``INCR``; any Redis version), so a refused try never renews a count that
	leaked and a new counter never exists without a TTL. A counter found without one (left by
	older code) gets it back."""
	try:
		pipe = frappe.cache.pipeline()
		pipe.set(busy, 0, ex=GOAL_BUSY_TTL_S, nx=True)
		pipe.incr(busy)
		pipe.ttl(busy)
		_created, taken, ttl = pipe.execute()
		if ttl is not None and ttl < 0:
			frappe.cache.expire(busy, GOAL_BUSY_TTL_S)
	except Exception:
		return True
	if taken > cap:
		_give_read_slot(busy)
		return False
	return True


def _give_read_slot(busy: str) -> None:
	try:
		if frappe.cache.decr(busy) < 0:
			# The TTL lapsed under a long read: never below 0 (that would raise the cap).
			frappe.cache.delete(busy)
	except Exception:
		pass


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
@rate_limit(key="conversation", limit=20, seconds=60)
def end_chat_goal(conversation: str) -> dict:
	"""End the goal of an agent chat: the gateway clears it (``sessions.goal.clear``); the chat
	history keeps what was done. Only the owner of the chat, not a person it is shared with.
	Works while agents are paused (no turn starts). No goal to end is fine.

	There is no resume: the gateway refuses Resume on the Claude runtime, and its Resume would
	start a turn outside Jarvis's own checks. The person ends the goal and asks again.

	Returns ``{"ok": True}``, or ``{"ok": False, "reason": str}`` when the agent cannot be
	reached in ``GOAL_END_BUDGET_S`` (the read and the clear together), or the person already
	has ``GOAL_ENDS_AT_ONCE`` end running (its own counter: goal reads never refuse an end).

	At most 20 calls a minute per chat and caller address (``rate_limit``, as ``get_chat_goal``;
	only the owner may end, so per chat is per person)."""
	refuse_in_tool_dispatch()
	deadline = time.monotonic() + GOAL_END_BUDGET_S
	conv, role = _readable_chat(conversation)
	if role != "owner":
		frappe.throw(_("Only the person who owns this chat can end its goal."), frappe.PermissionError)
	key = _agent_session_key(conv)
	if not key:
		return {"ok": True}
	busy = frappe.cache.make_key(GOAL_END_BUSY_KEY.format(frappe.session.user))
	if not _take_read_slot(busy, GOAL_ENDS_AT_ONCE):
		return {"ok": False, "reason": _goal_unreachable()}
	try:
		return _end_goal(conv, key, deadline)
	finally:
		_give_read_slot(busy)


def _end_goal(conv, key: str, deadline: float) -> dict:
	"""``end_chat_goal`` once the caller holds a slot: read the goal (at most
	``GOAL_END_READ_S``), then clear it, all by ``deadline``."""
	read_by = min(deadline, time.monotonic() + GOAL_END_READ_S)
	goal, session_id = _read_goal(key, quiet=False, deadline=read_by)
	if goal is False:
		return {"ok": False, "reason": _goal_unreachable()}
	# Whatever was kept (a goal, "no goal" or "could not read") is old after an end.
	frappe.cache.delete_value(GOAL_CACHE_KEY.format(conv.name))
	goal_id = goal.get("id") if isinstance(goal, dict) else None
	if not isinstance(goal_id, str) or not goal_id:
		return {"ok": True}
	from jarvis.chat import agent_session_pool

	left = deadline - time.monotonic()
	if left <= 0.5:
		return {"ok": False, "reason": _goal_unreachable()}
	try:
		with agent_session_pool.checkout(_gateway_url(), wait_s=left, connect_deadline=deadline) as sess:
			left = deadline - time.monotonic()
			if left <= 0:
				raise TimeoutError("goal clear out of time")
			sess.clear_session_goal(
				key, goal_id, session_id=session_id, timeout_s=max(min(GOAL_CLEAR_TIMEOUT_S, left), 0.5)
			)
	except Exception:
		frappe.log_error(title="Jarvis: agent chat goal could not be ended", message=frappe.get_traceback())
		return {"ok": False, "reason": _goal_unreachable()}
	# The pill's next read asks the gateway again (``get_chat_goal`` keeps an answer 5 s).
	frappe.cache.delete_value(GOAL_CACHE_KEY.format(conv.name))
	return {"ok": True}


def _readable_chat(conversation: str):
	"""``(conversation, role)`` when the caller may read the chat: role ``owner``, or ``shared``
	for a person it is shared with (``sharing._visible_share``, the shared chat read's own
	check). Anyone else, and a missing chat, get the same not-found error."""
	from jarvis.chat import sharing

	if not isinstance(conversation, str) or not conversation:
		_chat_not_found()
	doc, _share, reason = sharing._visible_share(conversation)
	if doc is None or reason not in ("owner", None):
		_chat_not_found()
	return doc, "owner" if reason == "owner" else "shared"


def _chat_not_found():
	# One sentence for a chat that does not exist and for one the caller may not read.
	frappe.throw(_("This chat was not found."), frappe.DoesNotExistError)


def _goal_unreachable() -> str:
	return _("We couldn't reach the agent to end the goal. Try again in a moment.")


def _agent_session_key(conv) -> str | None:
	"""The gateway session key of an agent chat whose owner still reaches the agent, or None
	(a normal Jarvis chat, agents switched off, a deleted or unshared agent, a key that is not
	this agent's)."""
	agent_id = user_agents.bound_agent(conv)
	key = conv.get("session_key")
	if not agent_id or not isinstance(key, str) or not user_agents.is_enabled():
		return None
	match = user_agents.SESSION_RE.match(key)
	if not match or match.group(1) != agent_id:
		return None
	if agent_id not in user_agents.usable_agents([agent_id], conv.owner):
		return None
	return key


def _gateway_url() -> str:
	settings = frappe.get_cached_doc("Jarvis Settings")
	return (settings.agent_url or "").replace("http://", "ws://").replace("https://", "wss://")


def _read_goal(key: str, *, quiet: bool = True, deadline: float | None = None):
	"""``(goal, session_id)`` from the gateway's ``sessions.describe`` row of ``key``. ``goal`` is
	the raw goal dict or None (no goal, no session). A read that fails gives None when ``quiet``
	(the pill just hides), else False ("could not read", never "no goal").

	``deadline`` (``time.monotonic()``): everything (the wait for a connection, a connect, the
	answer) ends by then, and a second try is made only after a pooled connection failed on
	use (stale: it is dropped) with at least a second left; never after a connect that failed.
	Without it, one try that waits for a connection as long as it takes. A failure is one
	debug line in the app log."""
	failed = None if quiet else False
	gateway_url = _gateway_url()
	if not gateway_url:
		return failed, None
	tries = 1 if deadline is None else 2
	for attempt in range(tries):
		try:
			row = _describe(gateway_url, key, deadline)
			break
		except Exception as exc:
			stale = bool(getattr(exc, "jarvis_stale_session", False))
			if stale and attempt + 1 < tries and deadline - time.monotonic() > 1.0:
				continue
			frappe.logger("jarvis.agents").debug("agent chat goal: gateway read failed", exc_info=True)
			return failed, None
	if not isinstance(row, dict):
		return None, None
	goal = row.get("goal")
	if isinstance(goal, str):
		try:
			goal = frappe.parse_json(goal)
		except Exception:
			goal = None
	session_id = row.get("sessionId")
	return (goal if isinstance(goal, dict) else None), (
		session_id if isinstance(session_id, str) and session_id else None
	)


def _describe(gateway_url: str, key: str, deadline: float | None):
	from jarvis.chat import agent_session_pool

	if deadline is None:
		with agent_session_pool.checkout(gateway_url) as sess:
			return sess.describe_session(key, timeout_s=GOAL_READ_TIMEOUT_S)
	left = deadline - time.monotonic()
	if left <= 0:
		raise TimeoutError("goal read out of time")
	with agent_session_pool.checkout(gateway_url, wait_s=left, connect_deadline=deadline) as sess:
		left = deadline - time.monotonic()
		try:
			return sess.describe_session(key, timeout_s=max(min(GOAL_READ_TIMEOUT_S, left), 0.5))
		except Exception as exc:
			# The same exception goes on (the pool drops a session that failed this way); a
			# pooled one reused as it was may only have gone stale, so it is worth one retry.
			exc.jarvis_stale_session = getattr(sess, "pool_hit", False) is True
			raise


def _goal_view(goal) -> dict | None:
	"""``{text, status}`` for the chat, or None for no goal, an unknown status or no text. Only
	these two fields leave the app, the text cut to ``GOAL_TEXT_MAX``."""
	if not isinstance(goal, dict):
		return None
	status = GOAL_STATUS.get(goal.get("status")) if isinstance(goal.get("status"), str) else None
	text = goal.get("objective")
	text = text.strip() if isinstance(text, str) else ""
	if not status or not text:
		return None
	if len(text) > GOAL_TEXT_MAX:
		text = text[: GOAL_TEXT_MAX - 3].rstrip() + "..."
	return {"text": text, "status": status}


def _owned_doc(name: str):
	"""The caller's agent as a Document, for a write. Owner checked before loading."""
	user_agents.get_owned(name)
	return frappe.get_doc(DOCTYPE, name)


def _fresh(name: str) -> dict:
	return _shape(user_agents.get_owned(name))


def _browser_mode(value: str) -> str:
	mode = user_agents.BROWSER_MODES.get(str(value or "").strip().lower())
	if not mode:
		frappe.throw(_('The browser mode must be "listed" or "public".'))
	return mode


def _sites_text(sites) -> str:
	"""The stored form: one site per line. A JSON list string counts as a list."""
	if sites is None:
		return ""
	if isinstance(sites, str) and sites.strip().startswith("["):
		try:
			sites = frappe.parse_json(sites)
		except Exception:
			pass
	if isinstance(sites, list | tuple):
		return "\n".join(str(s or "") for s in sites)
	return str(sites)


def _tools_value(tools) -> str:
	if tools is None:
		return "[]"
	return tools if isinstance(tools, str) else frappe.as_json(tools)


def _shape(row) -> dict:
	return {
		"name": row.name,
		"agent_id": row.agent_id,
		"agent_name": row.agent_name,
		"description": row.description or "",
		"instructions": row.instructions or "",
		"enabled": bool(cint(row.enabled)),
		"allow_shell": bool(cint(row.allow_shell)),
		"tools": user_agents.ability_tools(row),
		"browser": user_agents.browser_view(row),
		"sync": {
			"status": row.sync_status or "Pending",
			"error": row.sync_error or "",
			"message": row.sync_error_message or "",
			"synced_at": _iso(row.synced_at),
		},
		"schedule": {
			"enabled": bool(cint(row.schedule_enabled)),
			"frequency": row.schedule_frequency or "daily",
			"weekday": row.schedule_weekday or "",
			"day_of_month": row.schedule_day_of_month or None,
			"time": _time_str(row.schedule_time),
			"prompt": row.schedule_prompt or "",
			"next_run_at": _iso(row.next_run_at),
		},
		"last_run": {
			"at": _iso(row.last_run_at),
			"status": row.last_run_status or "",
			"error": row.last_run_error or "",
			"message": row.last_run_message or "",
			"conversation": row.last_run_conversation or None,
		},
		"ready": user_agents.is_ready(row),
	}


def _time_str(value) -> str | None:
	"""A Time field as "HH:MM:SS" (the database hands back a timedelta)."""
	if not value:
		return None
	seconds = int(frappe.utils.get_timedelta(value).total_seconds())
	return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def _iso(value) -> str | None:
	return str(value) if value else None
