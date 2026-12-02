"""The bot's text shortcuts, answered by the site with no model turn.

The plugin's ``before_dispatch`` matches the WHOLE current message (``/routines``, ``/start``,
``/help`` or a bare ``/link``, with an optional ``@BotName``) and calls
``jarvis.api.channel_command``, signed with the sender's own direct message key. The menu that
lists them is rendered by the fleet (``customCommands``). Every answer reads the link fresh.

- ``/routines``: the person's own routines on this agent (the list layout), with a Run now
  button for each of the first five (``telegram_buttons``); sent by the site, so the plugin
  shows nothing more.
- ``/start`` and ``/help``: three lines on what the agent does on Telegram.
- ``/link``: whether this Telegram is linked, to whom (a display name, never a login).

An unlinked sender gets the link hint and nothing else.
"""

from __future__ import annotations

import frappe
from frappe.utils import cint

from jarvis.agents import access, channels, telegram_buttons
from jarvis.agents import telegram_layouts as layout
from jarvis.chat import user_agents

COMMANDS = ("routines", "start", "help", "link")
MAX_RUN_NOW = 5
# ``self_routines._when`` of a routine with no schedule and no record trigger.
MANUAL = "Only when run by hand"
LIST_TITLE = "Your routines"
NONE_YET = "You have no routines on this agent yet. Ask me in Jarvis to make one."
NO_ROUTINES = "Routines are off for this agent. Its owner can switch them on in Jarvis."
NOT_SET_UP = "This agent is not set up for Telegram now."
NOT_SENT = "Your routines could not be sent. Try again in a minute."
LINKED = "Your Telegram is linked to Jarvis as {0}. To unlink it, open this agent in Jarvis."
HELP_ASK = "Ask me about your records in plain words. I answer here in a few lines."
HELP_CHANGES = "A change I make waits for your Approve tap."
HELP_READ_ONLY = "On Telegram I only read. Open Jarvis to make changes."
HELP_ROUTINES = "Send /routines to see your routines and run one."
HELP_NO_ROUTINES = "Send /link to check that your Telegram is linked."


def command(signed_key: str, req: dict) -> dict:
	"""``{ok, text}`` to show, or ``{ok, sent: True}`` when the site sent the answer itself."""
	account, sender, name = req.get("account"), req.get("sender_id"), req.get("command")
	if (
		not channels._ids_ok(req.get("channel"), account, sender)
		or signed_key != channels.session_key_for(account, sender)
		or name not in COMMANDS
		or req.get("is_group") not in (False, 0, "0", "false", None)
	):
		return _text(channels.HINT)
	user = frappe.db.get_value(
		channels.LINK,
		{"channel": channels.CHANNEL, "account": account, "sender_id": sender, "status": channels.ACTIVE},
		"user",
	)
	if not user:
		return _text(channels.HINT)
	agent_name = frappe.db.get_value(user_agents.DOCTYPE, {"agent_id": account}, "name")
	agent = telegram_buttons.agent_row(agent_name) if agent_name else None
	if (
		not agent
		or not cint(agent.enabled)
		or not cint(agent.telegram_enabled)
		or not access.may_use(agent.name, user)
	):
		return _text(NOT_SET_UP)
	if name == "link":
		from jarvis.chat.agent_persona import display_name

		return _text(LINKED.format(display_name(user, "you")))
	routines = set(user_agents.ROUTINE_TOOLS) <= set(user_agents.effective_tools(agent))
	if name in ("start", "help"):
		from jarvis.agents import telegram_groups

		lines = help_lines(agent, routines)
		if hint := telegram_groups.owner_hint(agent.name, user):
			lines.append(hint)
		return _text("\n".join(lines))
	if not routines:
		return _text(NO_ROUTINES)
	return _routines(agent, user, account, sender)


def help_lines(agent, routines: bool) -> list[str]:
	"""The three lines of ``/start`` and ``/help``, from the agent's real switches."""
	from jarvis.agents import telegram_cards

	changes = telegram_cards.site_on() and cint(agent.get(telegram_cards.AGENT_FIELD))
	return [
		HELP_ASK,
		HELP_CHANGES if changes else HELP_READ_ONLY,
		HELP_ROUTINES if routines else HELP_NO_ROUTINES,
	]


def _routines(agent, user: str, account: str, sender: str) -> dict:
	from jarvis._session import impersonate
	from jarvis.agents import self_routines

	with impersonate(user):
		rows = [r for r in self_routines.list_routines(agent.name, user) if r["yours"]]
	if not rows:
		return _text(NONE_YET)
	lines = layout.listing(LIST_TITLE, [(r["title"], _state(r)) for r in rows])
	who = {"user": user, "agent": agent.name, "account": account, "sender": sender}
	buttons = [
		[telegram_buttons.make("run_now", routine=r["routine"], label=f"Run {_short(r['title'])}", **who)]
		for r in rows[:MAX_RUN_NOW]
	]
	if not telegram_buttons.send_with(agent.name, sender, lines, buttons):
		return _text(NOT_SENT)
	return {"ok": True, "sent": True}


def _state(row: dict) -> str:
	"""When it runs, in the words ``self_routines`` uses; a switched off schedule says so (a
	routine run by hand has no switch that matters here: Run now works either way)."""
	when = row.get("when") or ""
	if row["on"] or when == MANUAL:
		return when
	return f"{when}, switched off" if when else "switched off"


def _short(title: str, limit: int = 40) -> str:
	title = " ".join(str(title or "").split())
	return title if len(title) <= limit else title[: limit - 3].rstrip() + "..."


def _text(message: str) -> dict:
	return {"ok": True, "text": message}
