"""BASE-4: a routine that switched itself off tells its owner on Telegram, with [Open] and
[Turn back on].

After 3 failed runs in a row a routine switches itself off (``runner._count_failures``). The bell
and the routine's group get their notice as before. ``send_notice`` (called by ``runner._finish``
after the run is committed, like ``run_reply.tell``) sends the routine's OWNER ONE message in their
private chat on the agent's bot: "<Routine> switched itself off after 3 failed runs. Last error:
...", with an Open link and a Turn back on button. Nothing when Telegram is off for the agent, the
person has no active link, or they may no longer use the agent (the plain notice of
``channels.send`` is the fall-back then, exactly as before this message existed).

The button is a ``Jarvis Channel Button`` row (``telegram_buttons.make``): the same signed press
(``jarvis.api.channel_press``, the presser's own direct message key), the same checks (the presser
is the person the button was made for, in their private chat, on that very message; the button is
live and in time; the agent is on and has Telegram on; the person may use it; the routine is the
person's own on this agent) and the same single use (used up before anything runs, given back when
the switch-on is refused). ``press`` then refuses while all agents are paused and otherwise
switches on through ``routine_store.set_enabled``, the only path that can: the save runs the
routine's own checks again (agent live and usable, trigger, steps), and an app event's switch-on
read is made as on the routine's screen (``trigger_apps.take_watch``).

At most one message per switch-off: only the run that took the routine from on to off gets here
(``_count_failures`` returns True once), and a cache key per run backs it. Never raises.
"""

from __future__ import annotations

from urllib.parse import quote

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from jarvis._session import impersonate
from jarvis.agents import access, channels, routine_store, telegram_buttons, telegram_out
from jarvis.agents import steps as S
from jarvis.agents import telegram_layouts as layout
from jarvis.chat import user_agents

RUN = "Jarvis Routine Run"
ROUTINE = "Jarvis Routine"
MAX_ERROR = 140
# The routine page may be opened days later: a longer life than the usual 24 hours.
BUTTON_MINUTES = 7 * 24 * 60
TOLD_KEY = "jarvis:tg_switched_off_told:{0}"
TOLD_TTL_SEC = 7 * 86400

SWITCHED_OFF = "{0} switched itself off after {1} failed runs. Last error: {2}"
NOT_KNOWN = "not known"
OPEN_IN_JARVIS = "Open it in Jarvis: {0}"
SWITCHED_ON = "Switched on."
ALREADY_ON = "It is already on."
NOT_OFF_AGAIN = "It could not be switched on. Open the routine to see why."
CHANGED_SINCE = "This routine was changed since. Open it in Jarvis."


# --- the message ---------------------------------------------------------------------------


def send_notice(run: str, error: str | None, max_failed: int) -> bool:
	"""Send the owner the switch-off message of ``run``'s routine. True when the owner was told:
	Telegram took the message, or an earlier call already sent it (never a second message).
	False only when nothing went out, and the caller falls back to the plain notice. Never raises
	(the run is already saved and committed): a failure is logged."""
	try:
		return _send(run, error, max_failed)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="Routine switch-off message failed")
		return False


def _send(run: str, error: str | None, max_failed: int) -> bool:
	routine_name = frappe.db.get_value(RUN, run, "routine")
	routine = (
		frappe.db.get_value(ROUTINE, routine_name, ["title", "agent", "routine_owner"], as_dict=True)
		if routine_name
		else None
	)
	if not routine or not routine.agent or not routine.routine_owner:
		return False
	owner = routine.routine_owner
	if not access.may_use(routine.agent, owner):
		return False
	chat = telegram_out.chat_of(routine.agent, owner)
	# The link is read fresh: a revoked link gets nothing.
	if not chat or channels.link_refusal(channels.session_key_for(*chat), owner):
		return False
	if not frappe.cache.set(frappe.cache.make_key(TOLD_KEY.format(run)), 1, ex=TOLD_TTL_SEC, nx=True):
		return True  # already told: the caller must not send the plain notice as a second message
	account, sender = chat
	who = {"user": owner, "agent": routine.agent, "account": account, "sender": sender}
	lines = [layout.text(words(routine.title or routine_name, max_failed, error))]
	path = open_path(routine.agent)
	link = telegram_out.url_button(_("Open"), path)
	row = [("", link)] if link else []
	if not link:
		lines.append(layout.text(_(OPEN_IN_JARVIS).format(path)))
	row.append(telegram_buttons.make("turn_on", routine=routine_name, run=run, minutes=BUTTON_MINUTES, **who))
	return bool(telegram_buttons.send_with(routine.agent, sender, lines, [row]))


def words(title: str, max_failed: int, error: str | None) -> str:
	""" "<Routine> switched itself off after 3 failed runs. Last error: <plain error>." The error
	is one plain line cut to ``MAX_ERROR`` characters."""
	last = S.plain(error or _(NOT_KNOWN)).rstrip(" .")
	if len(last) > MAX_ERROR:
		last = last[: MAX_ERROR - 3].rstrip() + "..."
	# a cut error ends in "..." and needs no full stop after it
	end = "" if last.endswith("...") else "."
	return _(SWITCHED_OFF).format(S.plain(title), max_failed, last) + end


def open_path(agent: str) -> str:
	"""The Agents page of the routine's agent, where its routines and their runs are (the page
	has no link of its own per routine)."""
	return f"/jarvis/agents?agent={quote(agent or '', safe='')}"


# --- a press -------------------------------------------------------------------------------


def press(row, user: str) -> dict:
	"""[Turn back on], after ``telegram_buttons.press`` checked the presser, the chat, the message,
	the button's life, the agent (on, Telegram on, usable) and that the routine is the person's own
	on this agent. ``{ok, action, text}``."""
	if user_agents.is_paused():
		return telegram_buttons._reply(_(user_agents.PAUSED_SENTENCE))
	if cint(frappe.db.get_value(ROUTINE, row.routine, "enabled")):
		telegram_buttons._set(row.name, status=telegram_buttons.USED, used_at=now_datetime())
		return {"ok": True, "action": "reply", "text": _(ALREADY_ON)}
	if not _still_switched_off(row.routine):
		# SEC F4: the button belongs to the switch-off by the 3-failure rule. The owner turned
		# it off by hand since (a switch-on starts ``failed_runs`` at 0): nothing runs.
		telegram_buttons._set(row.name, status=telegram_buttons.USED, used_at=now_datetime())
		return {"ok": True, "action": "reply", "text": _(CHANGED_SINCE)}
	# Single use: the row is used before anything runs; a refused switch-on gives it back.
	telegram_buttons._set(row.name, status=telegram_buttons.USED, used_at=now_datetime())
	try:
		watch = _switch_on(row, user)
	except (frappe.PermissionError, frappe.ValidationError, frappe.DoesNotExistError) as exc:
		frappe.clear_messages()
		return _give_back(row, telegram_buttons._plain(exc) or _(NOT_OFF_AGAIN))
	except Exception:
		frappe.log_error(title="jarvis.telegram_button.turn_on_failed", message=frappe.get_traceback())
		return _give_back(row, _(telegram_buttons.NOT_SENT_TEXT))
	if watch and not watch.get("ok"):
		# An app event whose switch-on read refused: it stays off (the request committed, so a
		# renewed sign-in is kept), and the person reads the read's sentence.
		from jarvis.agents import trigger_apps

		return _give_back(row, _(trigger_apps.OFF_NOTE).format(watch.get("text") or ""))
	if not cint(frappe.db.get_value(ROUTINE, row.routine, "enabled")):
		return _give_back(row, _(NOT_OFF_AGAIN))
	return {"ok": True, "action": "reply", "text": _(SWITCHED_ON)}


def _still_switched_off(routine: str) -> bool:
	"""True while the routine is off because it failed ``MAX_FAILED_RUNS`` runs in a row."""
	from jarvis.agents.runner import MAX_FAILED_RUNS

	return cint(frappe.db.get_value(ROUTINE, routine, "failed_runs")) >= MAX_FAILED_RUNS


def _switch_on(row, user: str) -> dict | None:
	"""The routine's own switch-on, as the person: the save checks run again. Only this step is
	undone on a refusal. Returns the app event's switch-on read (``None`` for other kinds)."""
	from jarvis.agents import trigger_apps

	savepoint = f"tg_turn_on_{frappe.generate_hash(length=8)}"
	frappe.db.savepoint(savepoint)
	try:
		with impersonate(user):
			routine_store.set_enabled(row.routine, True, owner=user)
			watch = trigger_apps.take_watch(row.routine)
			# The button row is already committed as Used (``_set``): commit the switch-on beside it, so
			# a later error in this request cannot roll the routine back to off under a used button,
			# and an app event's renewed sign-in (``take_watch``) is kept when its read refused.
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- see the comment above
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		raise
	return watch


def _give_back(row, message: str) -> dict:
	telegram_buttons._set(row.name, status=telegram_buttons.LIVE, used_at=None)
	return telegram_buttons._reply(message)
