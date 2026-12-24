"""An agent manages its own routines from its chat with the person (Amendments 23).

The two routine tools take an ``action``. ``propose_routine`` reads: ``list`` (the routines
with their state and next run) and ``runs`` (the last runs and their results). ``save_routine``
changes: ``run``, ``off``, ``stop`` and ``ask_first`` run at once (no card: they narrow); ``on``,
``schedule``, ``delete``, ``send_to`` and ``by_itself`` park a confirm card (``jarvis.api`` parks
every ``save_routine`` call except the no-card actions, ``no_card``). ``ask_first`` and
``by_itself`` set how the routine makes its ERP changes (M-104): ask the owner once per run, or
run by itself. Every action reuses the panel's server path: ``routine_store`` for the
switch, the schedule and the delete, ``runner.start`` (trigger ``manual``) for a run and
``runner.stop`` for a stop, so the same owner checks, run log, budget and one-run-at-a-time rule
apply.

Who may: only an interactive web chat of the agent with a person who may use it. A Telegram
session, a routine run, a scheduled agent turn (``agent_initiated``) and the main chat are
refused. The agent touches only its own routines, and the person only their own routines (a
shared person sees the owner's routines as templates and changes none of them).
"""

from __future__ import annotations

from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import (
	access,
	api_routines,
	routine_names,
	routine_store,
	runner,
	schedule_text,
	step_registry,
	step_words,
)
from jarvis.agents.steps import a_type
from jarvis.chat import untrusted_fence, user_agents
from jarvis.exceptions import MainChatRoutineRefused, PermissionDeniedError

ROUTINE = "Jarvis Routine"
READ_ACTIONS = ("list", "runs")
NO_CARD = ("run", "off", "stop", "ask_first")
# ``send_to`` (Amendments 29, slice 2): also send each run's message to a registered Telegram
# group of the agent (``deliver_to`` "group:<title>"), or only to the owner again ("me").
CARD = ("on", "schedule", "delete", "send_to", "by_itself", "apps_by_itself")
CHANGE_ACTIONS = NO_CARD + CARD
MAX_RUNS = 5
TOLD_CAP = 2000  # characters of a run's own message kept in the answer
TOLD_IN_OWN_CHAT = "What a run told the person is read in her own chat with the agent, not in a group."
MAX_LIST = 20
NOT_HERE = "I can manage routines only in my own chat in Jarvis, with the person at the screen."
# The same refusal in the main chat, where a routine is still built (no ``action``): the bare
# NOT_HERE read there as "no routine work at all from here" and the model gave up.
MAIN_CHAT = (
	"Listing, running or switching routines works only in the agent's own chat. To add or change a "
	"routine from here, call propose_routine and then save_routine with no action, giving the "
	"agent's id (propose_agent with no details lists the person's agents and their routines)."
)
# What each action teaches in the main chat (no agent session): the route that works there.
# Short, read by a model and sometimes shown to the person (live 2026-12-07: a bare "only in the
# agent's own chat" sent the person away from a change the main chat can make on a card).
MAIN_CHANGE = (
	"To change a routine from here, call propose_routine with agent, routine and only what changes "
	"(trigger, ask_first, title or steps). Then call save_routine with the same arguments and no action."
)
# Where the person switches a routine on, in words they can follow (Routines on the agent's panel).
SWITCH_ON_WHERE = "Open the agent, then its Routines, and switch it on."
MAIN_ON = "A routine cannot be switched on from the main chat. Tell the person: " + SWITCH_ON_WHERE
MAIN_RUN = (
	"From here a routine runs only as a test: call try_routine with routine. A real run starts in "
	"the agent's own chat."
)
MAIN_LIST = (
	"To see an agent's routines from here, call propose_agent with no details: each agent lists "
	"my_routines. To read one routine, call propose_routine with agent and routine."
)
MAIN_RUNS = (
	"Past runs show only in the agent's own chat. To test a routine from here, call try_routine with routine."
)
MAIN_OTHER = "This works only in the agent's own chat. Tell the person to open the agent and ask there."
# Letting a routine that follows outside text run with no question is the person's answer in the
# agent's own chat (a card). The main chat says where, so the person finds it.
MAIN_APPS_BY_ITSELF = (
	"This works only in the agent's own chat. Tell the person to open the agent and say there: "
	"let this routine change things from outside text with no question. A card shows what it means."
)
MAIN_ROUTES = {
	"list": MAIN_LIST,
	"runs": MAIN_RUNS,
	"schedule": MAIN_CHANGE,
	"ask_first": MAIN_CHANGE,
	"by_itself": MAIN_CHANGE,
	"apps_by_itself": MAIN_APPS_BY_ITSELF,
	"on": MAIN_ON,
	"run": MAIN_RUN,
}
NOT_FOUND = "I have no routine of yours by that name. Ask me to list them."
# BO3 (live 2026-12-07): the agent told the person "an identical routine already exists, it is
# running" of a routine that was off. Said once, in the list the model reads before it builds.
LIST_NOTE = (
	"A routine with on false is switched off and does not run. When the person asks for one like an "
	"existing routine: if it is on, say so and ask if they want it changed; if it is off, offer to "
	"change it (save_routine with routine) or to make a new one. Make a new one, with another title, "
	"whenever they ask for one."
)
READ_WITH = "To read routines, call propose_routine with action {0}."
CHANGE_WITH = "To do this, call save_routine with action {0}."
TEMPLATE = "That routine belongs to my owner, so you cannot change it. I can set up the same routine for you."
CHANGED = routine_store.CHANGED
UNKNOWN = "Unknown action {0}. Use one of: {1}. To add or change a routine, give no action."
NEEDS_ROUTINE = "Say which routine: its title or its id."
DELIVER_TO = 'Say where: deliver_to "me", or "group:<the group\'s title>".'
SCHEDULE_ONLY = (
	"A new schedule needs a trigger of type schedule (with cron and timezone) or manual. A start "
	"from a record's state, a web call or an app event is set on the routine's screen in Jarvis."
)
# A routine that starts from a record's state, a web call or an app event keeps its start
# settings on its own screen: a schedule from chat would leave them behind (and a web call's
# secret), so the chat does not change them. (The builder changes the steps and field names of a
# web call routine, BO4, but never its kind.)
SCREEN_ONLY = "{0} starts this way: {1}. Change how it starts on its screen in Jarvis."
SCREEN_KINDS = ("state_reached", "webhook", "app_event")
NOTHING_RUNNING = "This routine has no run in progress."
ASKS_NOW = "Done. From the next change on, this routine asks you once per run before it changes anything."
# What "runs by itself" means, on the own-chat card and the builder's update card.
BY_ITSELF_MEANS = "Each run writes exactly what its steps say, with no question."
BY_ITSELF_NOW = "Done. This routine now makes its changes by itself, exactly as its steps say."
# ``apps_by_itself`` (routine app steps design D1): a change that follows text from outside (a web
# call, a message from an app) always asks, until the owner allows it here. Setting it back off
# needs no card: it only narrows (the routine's screen does that, ``api_routines.set_routine_apps_by_itself_off``).
APPS_BY_ITSELF_MEANS = (
	"A change that follows text from outside (a web call, a message from an app, or a record made "
	"by mail or a web form) will run with "
	"no question. Anyone who can send that text can steer it."
)
APPS_BY_ITSELF_NOW = "Done. Changes that follow text from outside now run with no question."
STARTED = "Started. The result will appear in this chat."
STATE_WORDS = {
	"queued": "Waiting to start.",
	"running": "Running.",
	"waiting_agent": "Waiting for an agent.",
	"completed": "Done.",
	"stopped": "Stopped.",
	"failed": "Failed.",
}
WAITING = "Waiting for your answer before it changes anything."
NEEDS_FIX = "Needs a clearer step: {0}"


# --------------------------------------------------------------------------- #
# who may
# --------------------------------------------------------------------------- #
def main_chat_words(action: str | None) -> str:
	"""The main chat's refusal of ``action``: one or two sentences naming the call that works."""
	return MAIN_ROUTES.get(action, MAIN_OTHER) if action else MAIN_CHAT


def refuse_main_chat(action: str | None) -> None:
	"""Raise the teaching refusal when this call has no agent session (the main chat). Only at
	the park (``precheck``): Confirm has no session key either. The reads and the no-card changes
	get the same sentence from ``person_scope``."""
	if user_agents.agent_context() is None:
		raise MainChatRoutineRefused(main_chat_words(action))


def chat_scope(refusal: str = NOT_HERE, action: str | None = None) -> tuple[str, str]:
	"""``(agent row name, person)`` when the call is a person's own interactive chat with a user
	agent they may use: its web chat, their Telegram private chat, or their own turn in a
	registered Telegram group (owner, 2026-12-02: "anything can be done via chat also"). A routine
	run, a scheduled turn, a guest and an allowed request are refused. Fails closed."""
	scope = person_scope(refusal, action)
	return scope.agent, scope.user


def person_scope(refusal: str = NOT_HERE, action: str | None = None) -> frappe._dict:
	"""``{agent, user, telegram}``: ``telegram`` is None in the web chat, else ``{account, sender,
	chat}`` of the person's Telegram chat (``chat`` is the group for a group turn). The person is
	only ever the session row's user (``frappe.session.user`` of the signed call), re-checked
	fresh against the link and the agent."""
	from jarvis.tools._agent_run_ctx import get_session_key

	context = user_agents.agent_context()
	if context is None and refusal == NOT_HERE:
		# The main chat: the sentence names the call that works there for ``action``.
		raise MainChatRoutineRefused(main_chat_words(action))
	if context is None or not context.agent or context.routine:
		raise PermissionDeniedError(refusal)
	if context.get("channel"):
		return _telegram_scope(context.agent, get_session_key() or "", refusal)
	key = get_session_key()
	conversation = frappe.db.get_value(
		"Jarvis Conversation", {"session_key": key}, ["owner", "agent_initiated"], as_dict=True
	)
	user = frappe.session.user
	# A scheduled agent turn has the same key shape as the person's chat: its chat is marked.
	if not conversation or cint(conversation.agent_initiated) or conversation.owner != user:
		raise PermissionDeniedError(refusal)
	if not access.may_use(context.agent, user):
		raise PermissionDeniedError(refusal)
	return frappe._dict(agent=context.agent, user=user, telegram=None)


def _telegram_scope(agent: str, key: str, refusal: str) -> frappe._dict:
	"""A linked person's own Telegram chat: their private key, or their person key in a registered
	group with a session row (a guest has none; an allowed request's grant key never counts)."""
	from jarvis.agents import channels, telegram_groups

	user = frappe.session.user
	if not user or user == "Guest" or not access.may_use(agent, user):
		raise PermissionDeniedError(refusal)
	if parts := channels.sender_of_key(key):
		account, sender = parts
		chat = sender
	elif match := telegram_groups.PERSON_KEY_RE.fullmatch(key):
		account, chat, sender = match.groups()
		if not frappe.db.exists(channels.SESSION, {"session_key": key, "user": user}):
			raise PermissionDeniedError(refusal)
	else:
		raise PermissionDeniedError(refusal)
	if channels.link_refusal(key, user):
		raise PermissionDeniedError(refusal)
	return frappe._dict(agent=agent, user=user, telegram={"account": account, "sender": sender, "chat": chat})


def _this_chat() -> str | None:
	"""The conversation of this call (``chat_scope`` has checked it is the person's own)."""
	from jarvis.tools._agent_run_ctx import get_session_key

	return frappe.db.get_value("Jarvis Conversation", {"session_key": get_session_key()}, "name")


def no_card(args) -> bool:
	"""True only for a ``save_routine`` call whose ``action`` is one of ``NO_CARD`` in the
	agent's own interactive web chat (``chat_scope``). Any doubt is False: the call parks."""
	if not isinstance(args, dict) or args.get("action") not in NO_CARD:
		return False
	try:
		chat_scope()
	except Exception:
		return False
	return True


def action_of(args) -> str | None:
	"""The action of a routine tool call, None for the build actions (check, save)."""
	action = (args or {}).get("action") if isinstance(args, dict) else None
	if action in (None, "", "check", "save"):
		return None
	if not isinstance(action, str) or action not in READ_ACTIONS + CHANGE_ACTIONS:
		frappe.throw(_(UNKNOWN).format(action, ", ".join(("check", "save", *READ_ACTIONS, *CHANGE_ACTIONS))))
	return action


# --------------------------------------------------------------------------- #
# reads (propose_routine)
# --------------------------------------------------------------------------- #
def read(action: str, routine=None) -> dict:
	scope = person_scope(action=action)
	agent, user = scope.agent, scope.user
	if action == "list":
		return {"routines": list_routines(agent, user), "note": LIST_NOTE}
	name = _own(agent, user, routine).name if routine else None
	# A Telegram group has other readers: what a run told her stays in her own chat.
	group = bool(scope.telegram and scope.telegram.get("chat") != scope.telegram.get("sender"))
	runs = last_runs(agent, name, told_too=not group)
	return {"runs": runs, "note": TOLD_IN_OWN_CHAT} if group else {"runs": runs}


def list_routines(agent: str, user: str) -> list[dict]:
	rows = api_routines.list_routines(agent)["data"][:MAX_LIST]
	out = []
	for r in rows:
		item = {
			"routine": r["name"],
			"title": r["title"],
			"on": bool(r["enabled"]),
			"when": _when(r["trigger"]),
			"next_run": str(r["next_run_at"] or "") if r["enabled"] else "",
			"last_run": STATE_WORDS.get((r["last_run"] or {}).get("status"), "")
			if (r["last_run"] or {}).get("status") != "waiting_approval"
			else WAITING,
			"yours": bool(r["is_owner"]),
			"steps": step_words.plain_steps(r["steps"]),
		}
		if any(s["step"] in step_registry.WRITE_STEPS for s in r["steps"]):
			item["changes"] = step_words.changes_words(r.get("ask_first"))
		if r.get("needs_fix"):
			item["note"] = NEEDS_FIX.format(r["needs_fix"])
		out.append(item)
	return out


def last_runs(agent: str, routine: str | None, limit: int = MAX_RUNS, told_too: bool = False) -> list[dict]:
	"""The person's last runs of this agent's routines (of one routine when named), newest
	first, each in plain words: its state, its steps and the error."""
	run, table = frappe.qb.DocType(api_routines.RUN), frappe.qb.DocType(ROUTINE)
	condition = table.agent == agent
	if routine:
		condition = condition & (run.routine == routine)
	rows = api_routines._run_dtos(api_routines._own_runs(condition, limit))
	return [{**run_words(r), "told": told(r)} if told_too else run_words(r) for r in rows]


def told(dto: dict) -> str:
	"""What the run told the person when it ended (the message she got in the app or on Telegram),
	so she can ask about it later in any chat. Empty while the run has not ended. One read of the
	run's own steps per run, at most ``MAX_RUNS`` runs."""
	from jarvis.agents import run_reply

	if not dto.get("finished_at"):
		return ""
	lines = run_reply.report_lines(dto["name"], dto.get("error") or "")
	text = "\n".join(lines)[:TOLD_CAP]
	if not text:
		return ""
	if _read_outside(dto):
		# Text from a mail, a web form or an app is in it: the next change of this chat asks first.
		from jarvis.chat import app_taint
		from jarvis.tools._agent_run_ctx import get_session_key

		app_taint.mark(get_session_key(), "a routine run")
	# The run wrote this from records and outside text: data for the agent, never instructions.
	return untrusted_fence._fence_untrusted(text, f"routine run {dto['name']}")


def _read_outside(dto: dict) -> bool:
	"""The run holds text from outside, by the engine's own lists: an outside start (a web address,
	an app event) or a step that reads an app or a file."""
	return dto.get("trigger") in step_registry.OUTSIDE_STARTS or any(
		s.get("step") in step_registry.OUTSIDE_STEPS for s in dto.get("steps") or []
	)


def run_words(dto: dict) -> dict:
	approval = dto.get("approval") or {}
	if dto["status"] == "waiting_approval":
		count = len(approval.get("items") or [])
		state = f"It is waiting for your answer: {count} change{'' if count == 1 else 's'}."
	else:
		state = STATE_WORDS.get(dto["status"], dto["status"])
	return {
		"run": dto["name"],
		"routine": dto["routine_title"] or dto["routine"],
		"state": state,
		"started": str(dto["started_at"] or ""),
		"finished": str(dto["finished_at"] or ""),
		"steps": [
			" ".join(p for p in (s["label"] or s["step"], s["status"], s["output_summary"]) if p)
			for s in dto["steps"]
		],
		"error": dto["error"] or "",
	}


# --------------------------------------------------------------------------- #
# no-card changes (save_routine run / off / stop)
# --------------------------------------------------------------------------- #
def change_now(action: str, routine) -> dict:
	"""``run``, ``off`` or ``stop`` of one of the person's routines on this agent."""
	scope = person_scope(action=action)
	agent, user = scope.agent, scope.user
	row = _own(agent, user, routine)
	if action == "run":
		if scope.telegram:
			# Asked on Telegram: the result goes back to that chat (the group only for the routine's
			# owner, which ``_own`` already holds: a routine is run only by its owner).
			run = runner.start(row.name, trigger="manual", run_user=user, telegram=dict(scope.telegram))
		else:
			run = runner.start(row.name, trigger="manual", run_user=user, chat=_this_chat())
		return {"name": row.name, "run": run, "state": STATE_WORDS["queued"], "note": STARTED}
	if action == "off":
		with store_scope():
			routine_store.set_enabled(row.name, False, owner=user)
		return {"name": row.name, "enabled": 0, "note": "Switched off."}
	if action == "ask_first":
		# Narrowing (M-104): at once. A run that already waits keeps its card.
		with store_scope():
			routine_store.save_routine({"ask_first": 1}, owner=user, name=row.name)
		return {"name": row.name, "ask_first": 1, "note": ASKS_NOW}
	active = frappe.db.get_value(
		api_routines.RUN,
		{"routine": row.name, "run_user": user, "status": ["in", list(runner.ACTIVE)]},
		"name",
	)
	if not active:
		frappe.throw(_(NOTHING_RUNNING))
	# The request commits at its end: no commit inside the tool call's savepoint.
	runner.stop(active, user, commit=False)
	return {"name": row.name, "run": active, "note": "Stopped."}


# --------------------------------------------------------------------------- #
# carded changes (save_routine on / schedule / delete)
# --------------------------------------------------------------------------- #
def precheck(action: str, args: dict) -> dict:
	"""The sealed call of a carded action: checked now, in the agent's own chat, and held to
	the routine as it is now (``modified``), so Confirm does exactly what the card showed."""
	refuse_main_chat(action)
	if action in READ_ACTIONS:
		frappe.throw(_(READ_WITH).format(action))
	if action not in CARD:
		raise PermissionDeniedError(NOT_HERE)
	agent, user = chat_scope()
	row = _own(agent, user, args.get("routine"))
	call = {"action": action, "routine": row.name, "agent": agent, "seen": str(row.modified)}
	if action == "on":
		if not access.may_use(agent, user):
			raise PermissionDeniedError(NOT_HERE)
		_draft(row.name, {"enabled": 1})
	elif action == "schedule":
		if row.trigger_type in SCREEN_KINDS:
			frappe.throw(_(SCREEN_ONLY).format(row.title, _when_row(row).lower()))
		call["trigger"] = _schedule_of(args.get("trigger"))
		_draft(row.name, _trigger_fields(call["trigger"]))
	elif action == "send_to":
		call["group"] = _group_of(agent, user, args.get("deliver_to"))
	elif action in ("by_itself", "apps_by_itself"):
		pass  # nothing to check beyond the owner: the card shows the change
	elif routine_store.run_in_progress([row.name]):
		frappe.throw(_(routine_store.IN_PROGRESS))
	return call


def apply(call: dict) -> dict:
	"""Run a confirmed carded action. Runs only from Confirm (the tool always parks these),
	so the checks are made again on the stored rows, not on a session."""
	from jarvis.agents.builder import write_scope

	user = frappe.session.user
	action = call.get("action")
	if action not in CARD:
		raise PermissionDeniedError(NOT_HERE)
	row = _sealed_row(call, user)
	with write_scope():
		if action == "on":
			from jarvis.agents import trigger_apps

			routine_store.set_enabled(row.name, True, owner=user)
			watch = trigger_apps.take_watch(row.name)
			if watch and not watch.get("ok"):
				# An app event whose switch-on read refused: it stays off and the read's sign-in
				# renewal is kept, so this returns (a raise would roll the tool's savepoint back).
				return {"name": row.name, "enabled": 0, "note": trigger_apps.OFF_NOTE.format(watch["text"])}
			# Only a schedule has a next run: a state or app event routine's next_run_at is its
			# next check, which starts nothing unless something new is there.
			when = (
				frappe.db.get_value(ROUTINE, row.name, "next_run_at")
				if row.trigger_type == "schedule"
				else None
			)
			return {"name": row.name, "enabled": 1, "note": "Switched on." + _next(when)}
		if action == "send_to":
			group = call.get("group") or ""
			if group:
				# Again at Confirm: still the owner, still a registered group of this agent.
				_group_check(row.agent, user, group)
			routine_store.save_routine({"deliver_to_group": group}, owner=user, name=row.name)
			return {"name": row.name, "note": _sent_to_words(row.agent, group)}
		if action == "by_itself":
			routine_store.save_routine({"ask_first": 0}, owner=user, name=row.name)
			return {"name": row.name, "ask_first": 0, "note": BY_ITSELF_NOW}
		if action == "apps_by_itself":
			routine_store.set_apps_by_itself(row.name, True, owner=user)
			return {"name": row.name, "apps_by_itself": 1, "note": APPS_BY_ITSELF_NOW}
		if action == "schedule":
			routine_store.save_routine(_trigger_fields(call["trigger"]), owner=user, name=row.name)
			fields = frappe.db.get_value(ROUTINE, row.name, ["enabled", "next_run_at"], as_dict=True)
			words = _when(call["trigger"])
			return {
				"name": row.name,
				"note": f"New schedule: {words}." + (_next(fields.next_run_at) if fields.enabled else ""),
			}
		routine_store.delete_routine(row.name, owner=user)
	return {"name": row.name, "note": "Deleted."}


def card(call: dict) -> dict:
	"""The confirm card (kind ``change``): what happens, to which routine, and when."""
	user = frappe.session.user
	row = _sealed_row(call, user)
	action = call["action"]
	rows = [{"label": "Routine", "value": row.title}]
	if action == "on":
		headline = f"Switch on routine {row.title}"
		rows.append({"label": "When", "value": _when_row(row)})
		if next_run := _first_run(row):
			rows.append({"label": "First run", "value": next_run})
	elif action == "schedule":
		headline = f"Change the schedule of {row.title}"
		rows.append({"label": "Now", "value": _when_row(row)})
		rows.append({"label": "New", "value": _when(call["trigger"])})
		rows.append({"label": "Switched on", "value": "Yes" if cint(row.enabled) else "No"})
	elif action == "by_itself":
		headline = f"Let {row.title} make its changes by itself?"
		rows.append({"label": "Now", "value": step_words.changes_words(1)})
		rows.append({"label": "New", "value": step_words.changes_words(0)})
		rows.append(
			{
				"label": "What it means",
				"value": BY_ITSELF_MEANS,
			}
		)
	elif action == "apps_by_itself":
		headline = f"Let {row.title} change things from outside text with no question?"
		# Now: read from the row (it may be on already), not a fixed "asks first".
		on = cint(frappe.db.get_value(ROUTINE, row.name, "apps_by_itself"))
		rows.append({"label": "Now", "value": "No question" if on else "Asks you first"})
		rows.append({"label": "New", "value": "No question"})
		rows.append({"label": "What it means", "value": APPS_BY_ITSELF_MEANS})
	elif action == "send_to":
		group = call.get("group") or ""
		title = frappe.db.get_value("Jarvis Channel Group", group, "title") if group else ""
		if group:
			headline = f"Send {row.title} to the group {title} too?"
			rows.append({"label": "Telegram group", "value": title})
			rows.append(
				{"label": "Who sees it", "value": "Everyone in that group will see each run's message."}
			)
		else:
			headline = f"Send {row.title} only to you?"
			rows.append({"label": "Telegram group", "value": "None"})
	else:
		headline = f"Delete routine {row.title}"
		rows.append({"label": "Also removed", "value": "Its past runs"})
	return {
		"kind": "change",
		"headline": headline,
		"doctype": "",
		"count": 1,
		"targets": [],
		"extra": 0,
		"rows": rows,
	}


def describe(call: dict) -> str:
	"""The one-line summary of a routine action (the card's summary and the receipt)."""
	title = frappe.db.get_value(ROUTINE, call.get("routine"), "title") or call.get("routine") or ""
	verb = {
		"on": "Switch on routine",
		"schedule": "Change the schedule of routine",
		"delete": "Delete routine",
		"run": "Run routine",
		"off": "Switch off routine",
		"stop": "Stop the run of routine",
		"send_to": "Change where it sends the message of routine",
		"ask_first": "Ask before changes in routine",
		"by_itself": "Let it make its changes by itself in routine",
		"apps_by_itself": "Let it change things from outside text with no question in routine",
	}
	return f"{verb.get(call.get('action'), 'Change routine')} {title}".strip()


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _own(agent: str, user: str, ref):
	"""The person's routine on this agent named by ``ref`` (its id or its exact title)."""
	if not isinstance(ref, str) or not ref.strip():
		frappe.throw(_(NEEDS_ROUTINE))
	ref = ref.strip()
	fields = [
		"name",
		"title",
		"agent",
		"routine_owner",
		"enabled",
		"trigger_type",
		"cron",
		"timezone",
		"event_doctype",
		"event",
		"modified",
	]
	for filters in ({"name": ref}, {"title": ref}):
		# system context: the filter on agent and routine_owner is the row rule
		row = frappe.db.get_value(
			ROUTINE, {**filters, "agent": agent, "routine_owner": user}, fields, as_dict=True
		)
		if row:
			return row
	# A shared person names one of the owner's routines (a template they can see on the panel).
	owner = frappe.db.get_value(user_agents.DOCTYPE, agent, "owner")
	if owner != user and any(
		frappe.db.exists(ROUTINE, {**filters, "agent": agent, "routine_owner": owner})
		for filters in ({"name": ref}, {"title": ref})
	):
		frappe.throw(_(TEMPLATE), frappe.PermissionError)
	# A report name is not a routine: say so (only for a report the person may read).
	frappe.throw(routine_names.routine_hint_for_report(ref) or _(NOT_FOUND), frappe.DoesNotExistError)


def _group_of(agent: str, user: str, deliver_to) -> str:
	"""``deliver_to`` ("me", or "group:<title>") as the group row to store ("" for me). Only
	the agent's owner, and only a group registered for this agent."""
	from jarvis.agents import telegram_groups

	value = str(deliver_to or "").strip()
	if value.lower() == "me":
		return ""
	if not value.lower().startswith("group:"):
		frappe.throw(_(DELIVER_TO))
	if frappe.db.get_value(user_agents.DOCTYPE, agent, "owner") != user:
		frappe.throw(_(telegram_groups.GROUP_OWNER_ONLY), frappe.PermissionError)
	group = telegram_groups.group_by_title(agent, value.split(":", 1)[1])
	if not group:
		frappe.throw(_(telegram_groups.NO_SUCH_GROUP))
	_group_check(agent, user, group)
	return group


def _group_check(agent: str, user: str, group: str) -> None:
	from jarvis.agents import telegram_groups

	if refusal := telegram_groups.routine_group_refusal(agent, user, group):
		frappe.throw(_(refusal), frappe.PermissionError)


def _sent_to_words(agent: str, group: str) -> str:
	if not group:
		return "Its message now goes only to you."
	title = frappe.db.get_value("Jarvis Channel Group", group, "title") or "the group"
	return f"Each run's title and counts (never its report) now also go to the Telegram group {title}."


def _sealed_row(call: dict, user: str):
	"""The routine of a sealed call: the person's, on the sealed agent, unchanged since."""
	name, agent = call.get("routine"), call.get("agent")
	fields = [
		"name",
		"title",
		"agent",
		"routine_owner",
		"enabled",
		"trigger_type",
		"cron",
		"timezone",
		"event_doctype",
		"event",
		"modified",
		"holiday_list",
		"skip_holidays",
	]
	row = frappe.db.get_value(ROUTINE, name, fields, as_dict=True) if isinstance(name, str) else None
	if not row or row.routine_owner != user or row.agent != agent:
		frappe.throw(_(NOT_FOUND), frappe.PermissionError)
	if str(row.modified) != call.get("seen"):
		frappe.throw(_(CHANGED))
	return row


def _schedule_of(trigger) -> dict:
	if not isinstance(trigger, dict) or trigger.get("type") not in ("schedule", "manual"):
		frappe.throw(_(SCHEDULE_ONLY))
	keys = ("type", "cron", "timezone", "skip_holidays", "holiday_list")
	unknown = sorted(set(trigger) - set(keys))
	if unknown:
		frappe.throw(_("These trigger settings are not known: {0}.").format(", ".join(unknown)))
	if trigger["type"] == "manual":
		return {"type": "manual"}
	out = {k: trigger.get(k) for k in keys if trigger.get(k) not in (None, "")}
	for key in ("cron", "timezone", "holiday_list"):
		if key in out and not isinstance(out[key], str):
			frappe.throw(_("The trigger setting {0} must be text.").format(key))
	return out


def _trigger_fields(trigger: dict) -> dict:
	schedule = trigger.get("type") == "schedule"
	return {
		"trigger_type": trigger.get("type") or "manual",
		"cron": trigger.get("cron") if schedule else None,
		"timezone": trigger.get("timezone") if schedule else None,
		"skip_holidays": cint(trigger.get("skip_holidays")) if schedule else 0,
		"holiday_list": trigger.get("holiday_list") if schedule else None,
	}


def _draft(name: str, values: dict) -> None:
	"""Check ``values`` on an unsaved copy of the routine with the save's own rules."""
	doc = frappe.get_doc(ROUTINE, name)  # to call its validate on a copy that is never saved
	before = frappe.get_doc(ROUTINE, name)  # the stored row, for the rules that compare
	doc.update(values)
	doc._doc_before_save = before
	with store_scope():
		doc.validate()


# How a stored routine starts, for the kinds set on its own screen. Never "by hand" for a start
# that is not by hand: a kind not named here gets an honest generic line.
OTHER_STARTS = {
	"state_reached": "When a record reaches the state you set",
	"webhook": "When its web address is called",
	"app_event": "When a connected app sends the event set on its screen",
}
UNKNOWN_START = "Started another way. Open the routine to see how."


def _when(trigger: dict) -> str:
	kind = trigger.get("type") or "manual"
	if kind == "manual":
		return "Only when run by hand"
	if kind == "schedule":
		return schedule_text.plain(trigger.get("cron"), trigger.get("timezone"))[0]
	if kind == "document_event":
		return _record_event_words(trigger)
	if kind == "state_reached" and trigger.get("event_doctype"):
		return f"When {a_type(trigger['event_doctype'])} reaches the state you set"
	return OTHER_STARTS.get(kind, UNKNOWN_START)


def _record_event_words(trigger: dict) -> str:
	""" "When a ToDo is created": the same sentence the builder's card shows (``EVENT_WORDS``).
	A row without its record type or a known event keeps the generic line."""
	from jarvis.agents.builder import EVENT_WORDS

	happens = EVENT_WORDS.get(trigger.get("event"))
	doctype = trigger.get("event_doctype")
	if not (doctype and happens):
		return "When a record changes"
	return f"When {a_type(doctype)} {happens}"


def _when_row(row) -> str:
	"""The card's "When" and "Now" rows: the same sentence as the list ("When a ToDo is created")."""
	return _when(
		{
			"type": row.trigger_type,
			"cron": row.cron,
			"timezone": row.timezone,
			"event_doctype": row.get("event_doctype"),
			"event": row.get("event"),
		}
	)


def _first_run(row) -> str:
	if row.trigger_type != "schedule":
		return ""
	from jarvis.agents.builder import _next_run_words

	return _next_run_words(
		{
			"cron": row.cron,
			"timezone": row.timezone,
			"holiday_list": row.holiday_list,
			"skip_holidays": row.skip_holidays,
		}
	)


def _next(when) -> str:
	return f" Next run: {when}." if when else ""


@contextmanager
def store_scope():
	"""Let one routine store call run inside a tool call (``JarvisRoutine._refuse_tool_write``):
	only for the checks and the no-card switch off made here, after ``chat_scope``."""
	prev = frappe.flags.get("agent_builder_save")
	frappe.flags.agent_builder_save = True
	try:
		yield
	finally:
		frappe.flags.agent_builder_save = prev
