"""Next-step buttons on the site's own Telegram messages: no model turn.

Three verbs ride the change cards' namespace ``jv`` (``jv:<letter>:<id>``, at most 27 bytes):
``g`` Run again (on a routine result), ``n`` Run now (per routine in the ``/routines`` list)
and ``m`` Show more (the rest of a long result). The draft buttons of STEP-3 (Submit, Submit all,
Yes, No; ``telegram_drafts``) ride the letter ``n`` too. The id is random and single use, except
that a Submit or Submit all is asked again with a new Yes and No (it is used up when its record is
submitted, not by the question); its sha256 is the ``Jarvis Channel Button`` row, which holds everything the press needs (the routine, the
rest of the text), so callback data carries nothing else.

BASE-4: ``turn_on`` ([Turn back on] under the message a routine sends when it switches itself off
after 3 failed runs, ``telegram_turn_on``) rides the letter ``n`` too.

A press reaches the plugin's interactive handler, which calls ``jarvis.api.channel_press``,
signed with the presser's own direct message key. Every check reads the tables fresh:

1. the presser has an ACTIVE link on this bot, to the person the button was made for;
2. the press is in that person's private chat, on the very message the site sent;
3. the button is live and not past its time; it is used up under its row lock before
   anything runs (a racing double tap finds it used; the run's dedupe key backs that);
4. the agent is on, has Telegram on, and the person may still use it; for a run, the
   agent has its routines and the routine is the person's own routine on this agent;
5. a run starts exactly as "run" in the agent's chat: ``runner.start`` (manual, no card),
   with its result sent back to this chat (``run_reply``).

A press that fails 1 or 2 gets one neutral sentence and changes nothing.
"""

from __future__ import annotations

import hashlib
import re
import secrets

import frappe
from frappe.utils import add_to_date, cint, get_datetime, now_datetime, strip_html

from jarvis.agents import access, channels, error_words, telegram_out
from jarvis.agents.telegram_layouts import Line, text
from jarvis.chat import user_agents

DOCTYPE = "Jarvis Channel Button"
NAMESPACE = "jv"
VERBS = {"g": "run_again", "n": "run_now", "m": "show_more"}
# STEP-3: the draft buttons (``telegram_drafts``) ride the letter ``n`` (the plugin's callback
# pattern accepts only ``argnmox``, and a, r, o, x are the cards' and asks' own): the letter is
# a family, the verb is the button row's. ``n`` is checked against its family, never alone.
DRAFT_LETTER = "n"
DRAFT_VERBS = ("submit_draft", "submit_all", "confirm_submit", "cancel_submit")
# Yes and No of one question: one press uses up both, so a press locks both (``_lock_for_press``).
PAIR_VERBS = ("confirm_submit", "cancel_submit")
# BASE-4: [Turn back on] on the message of a routine that switched itself off.
TURN_ON = "turn_on"
LETTERS = (
	{verb: letter for letter, verb in VERBS.items()}
	| {v: DRAFT_LETTER for v in DRAFT_VERBS}
	| {TURN_ON: DRAFT_LETTER}
)
LABELS = {
	"run_again": "Run again",
	"run_now": "Run now",
	"show_more": "Show more",
	"submit_draft": "Submit",
	"submit_all": "Submit all",
	"confirm_submit": "Yes, submit",
	"cancel_submit": "No",
	"turn_on": "Turn back on",
}
RUNS = ("run_again", "run_now")
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{22}\Z")
TTL_HOURS = 24
LIVE, USED, SENDING, NOT_SENT = "Live", "Used", "Sending", "Not sent"

NEUTRAL = "This button cannot be used here."
USED_TEXT = "This button was already used."
EXPIRED = "This button has expired. Send /routines for fresh buttons."
CANNOT = "This agent cannot run routines for you now."
NOT_YOURS = "This routine is not yours to run here."
STARTED = "Started {0}. The result will come here."
NOT_SENT_TEXT = "That could not be sent. Try again in a minute."
MAX_REFUSAL = 200


# --- making buttons ----------------------------------------------------------------------


def make(
	verb: str,
	*,
	user: str,
	agent: str,
	account: str,
	sender: str,
	label: str | None = None,
	minutes: int | None = None,
	**ref,
) -> tuple[str, dict]:
	"""A new ``Sending`` button row and its Bot API button. ``ref``: ``routine``, ``run``,
	``rest`` (the text Show more sends; the draft the Submit button names). ``minutes``: a life
	shorter than ``TTL_HOURS`` (a question the person must answer soon)."""
	token = secrets.token_urlsafe(16)
	life = {"minutes": minutes} if minutes else {"hours": TTL_HOURS}
	doc = frappe.new_doc(DOCTYPE)
	doc.update(
		{
			"token_hash": token_hash(token),
			"verb": verb,
			"status": SENDING,
			"user": user,
			"agent": agent,
			"account": account,
			"sender_id": sender,
			"chat_id": sender,
			"routine": ref.get("routine") or "",
			"run": ref.get("run") or "",
			"rest": ref.get("rest") or "",
			"expires_at": add_to_date(now_datetime(), **life),
		}
	)
	# system context: the site writes button rows for a person it already checked.
	doc.insert(ignore_permissions=True)
	return doc.name, {"text": label or LABELS[verb], "callback_data": f"{NAMESPACE}:{LETTERS[verb]}:{token}"}


def send_with(
	agent: str, sender: str, lines: list[Line], rows: list[list[tuple[str, dict]]], links=()
) -> int | None:
	"""Send ``lines`` with button ``rows`` (from ``make``) and URL buttons ``links`` (one row
	each); the made rows go Live with the message id, or Not sent. The message id, or None."""
	# a URL button inside a row (Open) has no row of its own: its name is ""
	names = [name for row in rows for name, _button in row if name]
	keyboard = [[button for _name, button in row] for row in rows if row]
	keyboard += [[link] for link in links if link]
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the rows exist before a press can come
	message_id = telegram_out.send(agent, sender, lines, keyboard or None)
	if names:
		try:
			_mark_sent(names, message_id)
		except Exception:
			# Telegram has the message: the caller must hear its id, not an error (a caller that
			# falls back to a second message on an error would send twice). The rows stay as
			# they are; a press on them is refused as not live.
			frappe.db.rollback()
			frappe.log_error(title="Telegram button rows not marked sent")
	return message_id


def _mark_sent(names: list, message_id) -> None:
	values = {"status": LIVE, "message_id": str(message_id)} if message_id else {"status": NOT_SENT}
	table = frappe.qb.DocType(DOCTYPE)
	query = frappe.qb.update(table).where(table.name.isin(names))
	for key, value in values.items():
		query = query.set(table[key], value)
	query.run()
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the press reads the row in another request


def purge() -> None:
	"""Daily: delete button rows that expired more than a day ago (used or not)."""
	table = frappe.qb.DocType(DOCTYPE)
	cutoff = add_to_date(now_datetime(), days=-1)
	# system context (scheduler): button rows are server-written; nobody owns the purge.
	frappe.qb.from_(table).delete().where(table.expires_at < cutoff).run()


def token_hash(token: str) -> str:
	return hashlib.sha256(token.encode()).hexdigest()


# --- a press -------------------------------------------------------------------------------


def press(signed_key: str, req: dict) -> dict:
	"""One press. ``req``: channel, account, sender_id, chat_id, message_id, verb (a letter),
	token, is_group. ``{ok, action: "reply" | "done", text}``."""
	account, sender = req.get("account"), req.get("sender_id")
	if not _shape_ok(req) or signed_key != channels.session_key_for(account, sender):
		return _reply(NEUTRAL)
	row = _lock_for_press(token_hash(req["token"]))
	if not row or not _letter_ok(row.verb, req["verb"]):
		return _release(_reply(NEUTRAL))
	user = _presser_is_owner(row, req)
	if not user:
		_count_refusal(row.name, "presser")
		return _release(_reply(NEUTRAL))
	if row.status != LIVE:
		return _release(_reply(USED_TEXT))
	if get_datetime(row.expires_at) <= now_datetime():
		_set(row.name, status=USED, used_at=now_datetime())
		return _reply(EXPIRED)
	refusal = _agent_refusal(row, user)
	if refusal:
		_count_refusal(row.name, "agent")
		return _release(_reply(refusal))
	if row.verb == TURN_ON:
		# BASE-4: single use inside (used up before the switch-on, given back on a refusal).
		from jarvis.agents import telegram_turn_on

		return telegram_turn_on.press(row, user)
	if row.verb in DRAFT_VERBS:
		# STEP-3: asks, confirms and cancels; each decides for itself what is used up.
		from jarvis.agents import telegram_drafts

		return telegram_drafts.press(row, user)
	# Single use: the row is used before anything runs; a refused start gives it back.
	_set(row.name, status=USED, used_at=now_datetime())
	if row.verb == "show_more":
		return _show_more(row)
	return _run(row, user)


def _run(row, user: str) -> dict:
	from jarvis._session import impersonate
	from jarvis.agents import runner

	title = frappe.db.get_value("Jarvis Routine", row.routine, "title") or row.routine
	origin = {"account": row.account, "sender": row.sender_id}
	savepoint = f"tg_button_{frappe.generate_hash(length=8)}"
	frappe.db.savepoint(savepoint)
	try:
		with impersonate(user):
			runner.start(
				row.routine,
				trigger="manual",
				run_user=user,
				context={"dedupe_key": f"tgbutton:{row.name}"},
				telegram=origin,
			)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the run is queued for the worker
	except (frappe.PermissionError, frappe.ValidationError, frappe.DoesNotExistError) as exc:
		# Only the start is undone: a refused start creates no run (``runner.start``).
		frappe.db.rollback(save_point=savepoint)
		frappe.clear_messages()
		_set(row.name, status=LIVE, used_at=None)
		return _reply(_refusal_words(exc))
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		frappe.log_error(title="jarvis.telegram_button.run_failed", message=frappe.get_traceback())
		_set(row.name, status=LIVE, used_at=None)
		return _reply(NOT_SENT_TEXT)
	return {"ok": True, "action": "reply", "text": STARTED.format(_plain(title) or "the routine")}


def _refusal_words(exc: BaseException) -> str:
	"""What a refused start says. A permission or a missing-record error is frappe's own text and
	reads as its fixed words (BASE-3); a refusal the runner wrote itself is already a sentence."""
	if isinstance(exc, (frappe.PermissionError, frappe.DoesNotExistError)):
		return error_words.for_exception(exc, "this routine")[1]
	return _plain(exc) or CANNOT


def _show_more(row) -> dict:
	lines = [text(line) for line in (row.rest or "").splitlines()]
	if not telegram_out.send_all(row.agent, row.chat_id, lines):
		_set(row.name, status=LIVE, used_at=None)
		return _reply(NOT_SENT_TEXT)
	return {"ok": True, "action": "done", "text": "Sent."}


# --- checks --------------------------------------------------------------------------------


def _letter_ok(verb: str, letter: str) -> bool:
	"""The row's verb is the one this letter stands for (``n`` also stands for the draft verbs
	and ``turn_on``)."""
	return verb == VERBS[letter] or (letter == DRAFT_LETTER and verb in (*DRAFT_VERBS, TURN_ON))


def _shape_ok(req: dict) -> bool:
	return (
		req.get("channel") == channels.CHANNEL
		and channels._ids_ok(req.get("channel"), req.get("account"), req.get("sender_id"))
		and req.get("verb") in VERBS
		and isinstance(req.get("token"), str)
		and bool(TOKEN_RE.fullmatch(req["token"]))
		and req.get("is_group") in (False, 0, "0", "false", None)
		# A private chat's id is the person's own Telegram id.
		and str(req.get("chat_id") or "") == req.get("sender_id")
		and cint(req.get("message_id")) > 0
	)


def _presser_is_owner(row, req: dict) -> str | None:
	"""The button's person when this press is theirs, in their chat, on this message."""
	user = frappe.db.get_value(
		channels.LINK,
		{
			"channel": channels.CHANNEL,
			"account": req["account"],
			"sender_id": req["sender_id"],
			"status": channels.ACTIVE,
		},
		"user",
	)
	same = (
		bool(user)
		and row.user == user
		and row.account == req["account"]
		and row.sender_id == req["sender_id"]
		and row.chat_id == str(req["chat_id"])
		and bool(row.message_id)
		and row.message_id == str(cint(req["message_id"]))
	)
	return user if same else None


def _agent_refusal(row, user: str) -> str | None:
	"""A sentence unless the agent is on, Telegram is on, this person may use it and the
	bot is this agent's; for a run also its routines and this person's own routine."""
	agent = frappe.db.get_value(
		user_agents.DOCTYPE, row.agent, ["name", "agent_id", "enabled", "telegram_enabled"], as_dict=True
	)
	if not agent or agent.agent_id != row.account or not cint(agent.enabled):
		return CANNOT
	if channels.link_refusal(channels.session_key_for(row.account, row.sender_id), user):
		return NEUTRAL
	if not access.may_use(agent.name, user):
		return CANNOT
	if row.verb not in (*RUNS, TURN_ON):
		return None
	# switching a routine on needs no routine tools on the agent: it is the person's own switch
	if row.verb in RUNS and not set(user_agents.ROUTINE_TOOLS) <= set(
		user_agents.effective_tools(agent_row(agent.name))
	):
		return CANNOT
	owner = frappe.db.get_value("Jarvis Routine", row.routine, ["agent", "routine_owner"], as_dict=True)
	if not owner or owner.agent != agent.name or owner.routine_owner != user:
		return NOT_YOURS
	return None


def agent_row(name: str):
	return frappe.db.get_value(user_agents.DOCTYPE, name, "*", as_dict=True)


def _lock_for_press(hashed: str):
	"""The row of this token, locked. Yes and No of one question are locked together, in one
	statement in a fixed order (by name): two presses that race (Yes on one connection, No on
	the other) each wait for the other's row otherwise, and InnoDB kills one of them."""
	# unlocked read: the token hash is unique, and the lock below is the one that counts
	peek = frappe.db.get_value(
		DOCTYPE, {"token_hash": hashed}, ["name", "verb", "message_id", "chat_id", "account"], as_dict=True
	)
	if not peek or peek.verb not in PAIR_VERBS or not peek.message_id:
		return _lock({"token_hash": hashed})
	table = frappe.qb.DocType(DOCTYPE)
	# system context: server-written button rows of this very message
	rows = (
		frappe.qb.from_(table)
		.select("*")
		.where(
			(table.message_id == peek.message_id)
			& (table.chat_id == peek.chat_id)
			& (table.account == peek.account)
			& table.verb.isin(PAIR_VERBS)
		)
		.orderby(table.name)
		.for_update()
		.run(as_dict=True)
	)
	return next((r for r in rows if r.name == peek.name), None)


def _lock(filters: dict):
	field, value = next(iter(filters.items()))
	rows = frappe.db.sql(
		f"SELECT * FROM `tab{DOCTYPE}` WHERE `{field}`=%(v)s LIMIT 1 FOR UPDATE", {"v": value}, as_dict=True
	)
	return rows[0] if rows else None


def _set(name: str, **values) -> None:
	frappe.db.set_value(DOCTYPE, name, values, update_modified=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- each button step is its own fact


def _count_refusal(name: str, why: str) -> None:
	frappe.db.sql(
		f"UPDATE `tab{DOCTYPE}` SET refused_presses=refused_presses+1, last_refusal=%(w)s WHERE name=%(n)s",
		{"w": why, "n": name},
	)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the audit count outlives the refusal


def _release(out: dict) -> dict:
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release the button row lock
	return out


def _plain(value) -> str:
	return " ".join(strip_html(str(value or "")).split())[:MAX_REFUSAL]


def _reply(message: str) -> dict:
	return {"ok": False, "action": "reply", "text": message}
