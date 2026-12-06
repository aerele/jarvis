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
"""

from __future__ import annotations

import datetime

import frappe
from frappe import _
from frappe.utils import getdate, nowdate

from jarvis.agents import access
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user

QUIET_DAYS = 30
# The features an agent may suggest later, and their plain words in the per-turn note.
FEATURES = {
	"telegram": "Telegram",
	"browser": "the browser",
	"computer": "the computer",
	"sharing": "sharing",
	"goal": "a goal",
}
KEY = "jarvis_agent_not_now:{agent_id}:{feature}"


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


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def not_now(name: str, feature: str) -> dict:
	"""The person taps "Not now" on a suggestion of agent ``name`` (the row name): the agent does
	not suggest ``feature`` to them again for ``QUIET_DAYS`` days. Anyone who may use the agent;
	the value is their own. ``data``: ``{feature, quiet_until}``."""
	refuse_in_tool_dispatch()
	user = frappe.session.user
	if feature not in FEATURES:
		frappe.throw(_("This suggestion is not known."))
	if not access.may_use(name, user):
		frappe.throw(_("This agent was not found, or it is not shared with you."), frappe.PermissionError)
	from jarvis.chat import user_agents

	agent_id = frappe.db.get_value(user_agents.DOCTYPE, name, "agent_id")
	today = getdate(nowdate())
	frappe.defaults.set_user_default(KEY.format(agent_id=agent_id, feature=feature), str(today), user)
	until = today + datetime.timedelta(days=QUIET_DAYS)
	return {"ok": True, "data": {"feature": feature, "quiet_until": str(until)}}
