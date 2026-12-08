"""Suggest later (BASE-14, M-132, base design 6b, step library design 3b).

Creation stays short: Telegram, the browser, the computer, sharing, new routines and goals are
offered later by the agent itself, in its own chat, when the person's words give a cue. The rule
and the cue list are in the shared persona (``agent_persona.SUGGEST``). What depends on the person
is said per turn in the who-is-chatting note (``agent_persona.who_is_chatting``): whether they own
the agent (only the owner gets a settings link; a shared person is told to ask the owner) and
which suggestions they turned down in the last ``QUIET_DAYS`` days.

"Not now" is stored per person and agent as a user default (``frappe.defaults``, one key per
feature, the date it was said), so no new table: the person's own value, never shown to anyone
else. ASSUMED: one suggestion per chat is the model's rule; the app does not count them.

The "Not now" button (BASE-14, ASSUMED, owner to confirm). The server does not record offers:
the model says them in its own words. So each offer has ONE fixed opening line (``OFFERS``), named
in the per-turn note, and the server finds that line in the newest agent reply when the chat is read
(``offer_in`` / ``mark_offer``, called from ``chat.api._with_user_agent_name``). The reply row then
carries ``offer = {feature}`` and the chat shows one small "Not now" button under it. Nothing is
stored on the message and the browser never reads the model text. A reply that does not open with the
line gets no button (the offer still stands as plain text). The button goes away once the person
said "Not now" (the QUIET_DAYS rule above), also after a reload.

"Share as a stack" (STK-8, M-127 P2) is the same path with one more feature, ``stack``, per routine.
It stays OFF (``STACK_OFFER_READY``) until a share action exists for a person to land on: there is
none yet (the stack endpoints exist, no screen and no "made from this routine" record calls them).
"""

from __future__ import annotations

import datetime
import re

import frappe
from frappe import _
from frappe.query_builder import Order
from frappe.query_builder.functions import Count
from frappe.utils import getdate, nowdate

from jarvis.agents import access
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user

QUIET_DAYS = 7  # owner 2026-12-08 (was 30)
# The features an agent may suggest later, and their plain words in the per-turn note.
FEATURES = {
	"telegram": "Telegram",
	"browser": "the browser",
	"computer": "the computer",
	"sharing": "sharing",
	"goal": "a goal",
}
KEY = "jarvis_agent_not_now:{agent_id}:{feature}"
# What the person is told to expect, one fixed opening line per offer. The model may go on in its
# own words after it; matching is on the line alone (case, spacing and punctuation do not count).
OFFERS = {
	"telegram": "Want me on Telegram?",
	"computer": "Want me to use a computer?",
	"sharing": "Want to share me with your team?",
}
# STK-8. ASSUMED: "5 finished runs" = 5 runs with status completed; the offer is never made again
# after "Not now" (no 30 days, owner prompt 2026-12-07) and only to the routine's owner.
STACK = "stack"
STACK_RUNS = 5
STACK_LEAD = "This routine has run well 5 times. Share it as a stack?"
STACK_KEY = "jarvis_agent_not_now:{agent_id}:stack:{routine}"
STACK_OFFER_READY = False
ROUTINE = "Jarvis Routine"
RUN = "Jarvis Routine Run"


def is_quiet(said_on, today=None) -> bool:
	"""True while a "Not now" said on ``said_on`` (a date or ``YYYY-MM-DD``) still holds on
	``today``: for ``QUIET_DAYS`` days, the day it was said included. A value that is not a date
	holds nothing."""
	try:
		said = getdate(said_on) if said_on else None
	except Exception:
		return False
	if not isinstance(said, datetime.date):
		return False
	today = getdate(today or nowdate())
	return said <= today < said + datetime.timedelta(days=QUIET_DAYS)


def quiet_features(agent_id: str, user: str, today=None) -> list[str]:
	"""The features ``user`` turned down for agent ``agent_id`` in the last ``QUIET_DAYS`` days,
	in ``FEATURES`` order. Read from the person's cached defaults; any failure is ``[]`` so the
	turn still runs (a site before this change has no such key)."""
	if not agent_id or not user:
		return []
	try:
		saved = frappe.defaults.get_defaults_for(user) or {}
	except Exception:
		return []
	out = []
	for feature in FEATURES:
		value = saved.get(KEY.format(agent_id=agent_id, feature=feature))
		if isinstance(value, list | tuple):
			value = max((str(v) for v in value), default="")
		if is_quiet(value, today):
			out.append(feature)
	return out


def note(agent_id: str, user: str, shared: bool = False) -> str:
	"""The part of the who-is-chatting note about suggestions: "" when nothing is quiet. A shared
	agent is never offered sharing (the persona body does not know its visibility)."""
	quiet = quiet_features(agent_id, user)
	if shared and "sharing" not in quiet:
		quiet.append("sharing")
	if not quiet:
		return ""
	return "do not suggest " + ", ".join(FEATURES[f] for f in quiet) + " to them for now"


def _plain(text) -> str:
	"""Lower case, words only, one space: the form a line is matched in."""
	return " ".join(re.sub(r"[^\w\s]", " ", str(text or "").lower()).split())


def offer_in(text) -> str | None:
	"""The feature whose fixed line (``OFFERS``, ``STACK_LEAD``) the reply STARTS with, else None.
	The line must open the reply (after trimming): the same words inside the text, or in a mail
	the model quotes, make no offer."""
	plain = _plain(text)
	if not plain:
		return None
	for feature, line in OFFERS.items():
		if plain.startswith(_plain(line)):
			return feature
	if STACK_OFFER_READY and plain.startswith(_plain(STACK_LEAD)):
		return STACK
	return None


def offer_note(agent_id: str, user: str, row, shared: bool = False) -> str:
	"""The part of the who-is-chatting note that gives the opening lines: one per feature the
	person has not turned down. Sharing only for the owner of an agent that is not shared yet.
	"" when there is none."""
	quiet = set(quiet_features(agent_id, user))
	if shared or row.get("owner") != user:
		quiet.add("sharing")
	if row.get("telegram_enabled"):
		quiet.add("telegram")
	from jarvis.agents import computer
	from jarvis.chat import user_agents

	# as ``agent_persona.suggest_line``: the computer only where the site has one and the agent lacks it
	if user_agents.computer_on(row) or not computer.available():
		quiet.add("computer")
	lines = [f'{FEATURES[f]}, "{OFFERS[f]}"' for f in OFFERS if f not in quiet]
	routine = stack_candidate(agent_id, user, row.get("name"))
	if routine:
		lines.append(f'sharing this routine, "{STACK_LEAD}"')
	if not lines:
		return ""
	return "when you make one of these offers, open it with exactly these words: " + "; ".join(lines)


def stack_declined(agent_id: str, user: str, routine: str) -> bool:
	"""True once ``user`` said "Not now" to sharing ``routine`` as a stack (it is never offered again)."""
	try:
		saved = frappe.defaults.get_defaults_for(user) or {}
	except Exception:
		return False
	return bool(saved.get(STACK_KEY.format(agent_id=agent_id, routine=routine)))


def stack_candidate(agent_id: str, user: str, agent_row: str | None) -> str | None:
	"""The routine of agent row ``agent_row`` that ``user`` owns, has ``STACK_RUNS`` completed runs
	and was not turned down: the one with most runs. None while the offer is off, on no routine
	or any failure (the turn still runs)."""
	if not (STACK_OFFER_READY and agent_row and agent_id and user):
		return None
	try:
		rows = _routines_with_runs(agent_row, user)
	except Exception:
		return None
	for found in rows:
		if not stack_declined(agent_id, user, found.name):
			return found.name
	return None


def _routines_with_runs(agent_row: str, user: str) -> list:
	"""``user``'s routines of agent row ``agent_row`` with ``STACK_RUNS`` or more completed runs,
	most runs first: ``[{name, runs}]``."""
	routine, run = frappe.qb.DocType(ROUTINE), frappe.qb.DocType(RUN)
	runs = Count(run.name)
	return (
		frappe.qb.from_(routine)
		.join(run)
		.on(run.routine == routine.name)
		.select(routine.name, runs.as_("runs"))
		.where((routine.agent == agent_row) & (routine.routine_owner == user))
		.where(run.status == "completed")
		.groupby(routine.name)
		.having(runs >= STACK_RUNS)
		.orderby(runs, order=Order.desc)
		.run(as_dict=True)
	)


def mark_offer(messages: list, agent_id: str, agent_row: str, user: str) -> None:
	"""Set ``offer`` (``{feature}``, and ``routine`` for a stack) on the newest finished reply of
	``messages`` when it opens with an offer line the person has not turned down. Best-effort."""
	try:
		last = next((m for m in reversed(messages) if m.get("role") == "assistant"), None)
		if not last or last.get("streaming") or last.get("error"):
			return
		feature = offer_in(last.get("content"))
		if feature == STACK:
			routine = stack_candidate(agent_id, user, agent_row)
			if routine:
				last["offer"] = {"feature": STACK, "routine": routine}
		elif feature and feature not in quiet_features(agent_id, user):
			last["offer"] = {"feature": feature}
	except Exception:
		frappe.log_error(title="agent offer marker failed", message=frappe.get_traceback())


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def not_now(name: str, feature: str, routine: str | None = None) -> dict:
	"""The person taps "Not now" on a suggestion of agent ``name`` (the row name): the agent does
	not suggest ``feature`` to them again for ``QUIET_DAYS`` days. Anyone who may use the agent;
	the value is their own. ``data``: ``{feature, quiet_until}``."""
	refuse_in_tool_dispatch()
	user = frappe.session.user
	if feature not in FEATURES and feature != STACK:
		frappe.throw(_("This suggestion is not known."))
	if not access.may_use(name, user):
		frappe.throw(_("This agent was not found, or it is not shared with you."), frappe.PermissionError)
	from jarvis.chat import user_agents

	agent_id = frappe.db.get_value(user_agents.DOCTYPE, name, "agent_id")
	if feature == STACK:
		return _not_now_stack(name, agent_id, user, routine)
	today = getdate(nowdate())
	frappe.defaults.set_user_default(KEY.format(agent_id=agent_id, feature=feature), str(today), user)
	until = today + datetime.timedelta(days=QUIET_DAYS)
	return {"ok": True, "data": {"feature": feature, "quiet_until": str(until)}}


def _not_now_stack(agent_row: str, agent_id: str, user: str, routine: str | None) -> dict:
	"""Record "Not now" to sharing ``routine`` as a stack: never offered again for that routine."""
	owned = routine and frappe.db.get_value(ROUTINE, routine, ["agent", "routine_owner"], as_dict=True)
	if not owned or owned.agent != agent_row or owned.routine_owner != user:
		frappe.throw(_("This suggestion is not known."))
	frappe.defaults.set_user_default(
		STACK_KEY.format(agent_id=agent_id, routine=routine), str(getdate(nowdate())), user
	)
	return {"ok": True, "data": {"feature": STACK, "routine": routine, "quiet_until": None}}
