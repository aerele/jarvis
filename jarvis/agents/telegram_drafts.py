"""STEP-3 (M-122): Open, Submit and Submit all on Telegram, for the drafts a routine made.

A routine never submits. When a run that asked to ``review_drafts`` ends, ``send_notice`` (called
by ``run_reply.tell``) sends the person ONE message under the run's own notice: the drafts, an
Open link and a Submit button for each of the first ``MAX_ROWS``, and Submit all. The buttons are
``Jarvis Channel Button`` rows of ``telegram_buttons`` (the same signed press, ``channel_press``,
and the same checks: the presser is the person the button was made for, in their private chat, on
that very message). Nothing new is signed or trusted.

A press of Submit or Submit all asks once more ("Submit N drafts?", the total, Yes and No). Yes
submits exactly the records that question named, through ``draft_submit``: as the person, only
while still a draft and unchanged since the question, one sentence per record. The run must
belong to the presser, read fresh. The agent never submits anything.
"""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import now_datetime, strip_html

from jarvis._session import impersonate
from jarvis.agents import access, channels, draft_submit, telegram_buttons, telegram_out
from jarvis.agents import steps as S
from jarvis.agents import telegram_layouts as layout

RUN = "Jarvis Routine Run"
ROUTINE = "Jarvis Routine"
ROUTINE_STEP = "Jarvis Routine Step"
MAX_ROWS = 5
ASK_MINUTES = 10
LABEL_NAME = 20
PAIR = ("confirm_submit", "cancel_submit")
TOLD_KEY = "jarvis:tg_drafts_told:{0}"
TOLD_TTL_SEC = 86400

ASK_LOOK = "Check the question below."
NOT_SUBMITTED = "Not submitted. Nothing was changed."
ALL_SUBMITTED = "Submitted {0}."
SOME_SUBMITTED = "Submitted {0} of {1}. See the next message for the rest."
NONE_SUBMITTED = "Nothing was submitted. See the next message."


# --- under the run's notice --------------------------------------------------------------


def send_notice(run: str) -> None:
	"""The drafts message with its buttons, once per run, for a COMPLETED run whose routine
	asks to review its drafts, to the person's private chat on the agent's bot. Nothing when
	no draft is left, Telegram is off, or the link is gone. Raises nothing the caller must
	handle beyond what ``run_reply.tell`` already catches."""
	row = frappe.db.get_value(
		RUN, run, ["routine", "run_user", "state_json", "trigger", "status"], as_dict=True
	)
	if not row or row.status != "completed" or row.trigger == "dry_run":
		return
	state = _loads(row.state_json)
	if not isinstance(state, dict) or not state.get(S.DRAFTS_KEY):
		return
	routine = frappe.db.get_value(ROUTINE, row.routine, ["title", "agent"], as_dict=True)
	if not routine or not _asks_to_review(row.routine) or not access.may_use(routine.agent, row.run_user):
		return
	chat = telegram_out.chat_of(routine.agent, row.run_user)
	if not chat or channels.link_refusal(channels.session_key_for(*chat), row.run_user):
		return
	if not frappe.cache.set(frappe.cache.make_key(TOLD_KEY.format(run)), 1, ex=TOLD_TTL_SEC, nx=True):
		return
	with impersonate(row.run_user):
		found = draft_submit.current(run, row.run_user)
	if not found:
		return
	account, sender = chat
	who = {"user": row.run_user, "agent": routine.agent, "account": account, "sender": sender}
	lines = [
		layout.bold(_plain(routine.title or row.routine)),
		*layout.listing(_("Drafts to review"), [(d["name"], d["doctype"]) for d in found]),
	]
	if total := draft_submit.total_line(found):
		lines.append(layout.text(total))
	rows = [_draft_row(run, d, who) for d in found[:MAX_ROWS]]
	if len(found) > 1:
		label = _("Submit all {0}").format(len(found))
		rows.append([telegram_buttons.make("submit_all", label=label, run=run, **who)])
	telegram_buttons.send_with(routine.agent, sender, lines, rows)


def _draft_row(run: str, draft: dict, who: dict) -> list:
	"""``[Open X] [Submit X]`` for one draft (Open only on a public https site)."""
	short = _plain(draft["name"])[:LABEL_NAME]
	ref = json.dumps({"doctype": draft["doctype"], "name": draft["name"]})
	row = [
		telegram_buttons.make("submit_draft", label=_("Submit {0}").format(short), run=run, rest=ref, **who)
	]
	if link := telegram_out.url_button(_("Open {0}").format(short), draft["url"]):
		row.insert(0, ("", link))
	return row


def _asks_to_review(routine: str) -> bool:
	"""Whether a ``notify.owner`` step of the routine has ``review_drafts`` on."""
	step = frappe.qb.DocType(ROUTINE_STEP)
	# system context: the run just ended; the routine's own steps, read by its name
	raws = (
		frappe.qb.from_(step)
		.select(step.params_json)
		.where((step.parent == routine) & (step.step == "notify.owner"))
		.run(pluck=True)
	)
	return any(isinstance(p := _loads(raw), dict) and p.get("review_drafts") for raw in raws)


# --- a press -------------------------------------------------------------------------------


def press(row, user: str) -> dict:
	"""One press on a draft button, after ``telegram_buttons.press`` checked the presser, the
	chat, the message, the button's life and the agent. ``{ok, action, text}``."""
	if not _run_is_theirs(row, user):
		telegram_buttons._count_refusal(row.name, "run")
		return telegram_buttons._release(telegram_buttons._reply(telegram_buttons.NEUTRAL))
	if row.verb in PAIR:
		# Yes and No are ONE question: whichever is pressed first uses up both.
		_use_pair(row)
		return _confirm(row, user) if row.verb == "confirm_submit" else _edit(_(NOT_SUBMITTED))
	return _ask(row, user)


def _run_is_theirs(row, user: str) -> bool:
	"""The run belongs to the presser and to the routine of the agent this button came from."""
	run = frappe.db.get_value(RUN, row.run, ["run_user", "routine"], as_dict=True) if row.run else None
	if not run or run.run_user != user:
		return False
	return frappe.db.get_value(ROUTINE, run.routine, "agent") == row.agent


def _ask(row, user: str) -> dict:
	"""Submit or Submit all: ask once more, in a new message with Yes and No."""
	if draft_submit.over_limit(user):
		return telegram_buttons._reply(_(draft_submit.TOO_MANY))
	with impersonate(user):
		found = draft_submit.current(row.run, user)
	if row.verb == "submit_draft":
		want = _loads(row.rest) if row.rest else {}
		found = [
			d
			for d in found
			if isinstance(want, dict) and (d["doctype"], d["name"]) == (want.get("doctype"), want.get("name"))
		]
	if not found:
		return telegram_buttons._reply(_(draft_submit.NOTHING_TO_SUBMIT))
	who = {"user": row.user, "agent": row.agent, "account": row.account, "sender": row.sender_id}
	items = [{k: d[k] for k in ("doctype", "name", "modified")} for d in found]
	yes = telegram_buttons.make(
		"confirm_submit", run=row.run, rest=json.dumps(items), minutes=ASK_MINUTES, **who
	)
	no = telegram_buttons.make("cancel_submit", run=row.run, minutes=ASK_MINUTES, **who)
	if not telegram_buttons.send_with(row.agent, row.chat_id, _question(found), [[yes, no]]):
		return telegram_buttons._reply(telegram_buttons.NOT_SENT_TEXT)
	return {"ok": True, "action": "done", "text": _(ASK_LOOK)}


def _question(found: list[dict]) -> list[layout.Line]:
	if len(found) == 1:
		title = _("Submit {0} {1}?").format(found[0]["doctype"], found[0]["name"])
		lines = [layout.bold(title)]
	else:
		title = _("Submit {0} drafts?").format(len(found))
		lines = layout.listing(title, [(d["name"], d["doctype"]) for d in found])
	if total := draft_submit.total_line(found):
		lines.append(layout.text(total))
	return lines


def _confirm(row, user: str) -> dict:
	"""Yes: submit the records the question named, as the person."""
	try:
		items = draft_submit.clean_items(row.rest)
		results = draft_submit.submit(row.run, items, user)
	except frappe.TooManyRequestsError:
		_give_back(row)
		return telegram_buttons._reply(_(draft_submit.TOO_MANY))
	except (frappe.PermissionError, frappe.ValidationError):
		frappe.clear_messages()
		return telegram_buttons._reply(telegram_buttons.NEUTRAL)
	done = [r for r in results if r["ok"]]
	failed = [r for r in results if not r["ok"]]
	if failed:
		telegram_out.send_all(row.agent, row.chat_id, [layout.text(r["message"]) for r in failed])
	if not done:
		return _edit(_(NONE_SUBMITTED))
	if failed:
		return _edit(_(SOME_SUBMITTED).format(len(done), len(results)))
	what = f"{done[0]['doctype']} {done[0]['name']}" if len(done) == 1 else _("{0} drafts").format(len(done))
	return _edit(_(ALL_SUBMITTED).format(what))


def _use_pair(row) -> None:
	"""Use up the Yes and No rows of this question (same message), now."""
	table = frappe.qb.DocType(telegram_buttons.DOCTYPE)
	# system context: server-written button rows of this very message
	frappe.qb.update(table).set(table.status, telegram_buttons.USED).set(table.used_at, now_datetime()).where(
		(table.message_id == row.message_id)
		& (table.chat_id == row.chat_id)
		& (table.account == row.account)
		& (table.status == telegram_buttons.LIVE)
		& table.verb.isin(PAIR)
	).run()
	telegram_buttons._set(row.name, status=telegram_buttons.USED, used_at=now_datetime())


def _give_back(row) -> None:
	"""A refused answer (limit) leaves the question open: both buttons live again."""
	table = frappe.qb.DocType(telegram_buttons.DOCTYPE)
	frappe.qb.update(table).set(table.status, telegram_buttons.LIVE).set(table.used_at, None).where(
		(table.message_id == row.message_id)
		& (table.chat_id == row.chat_id)
		& (table.account == row.account)
		& table.verb.isin(PAIR)
	).run()
	telegram_buttons._set(row.name, status=telegram_buttons.LIVE, used_at=None)


# --- small helpers ---------------------------------------------------------------------------


def _edit(text: str) -> dict:
	return {"ok": True, "action": "edit", "text": text}


def _loads(raw):
	if not isinstance(raw, str):
		return raw
	try:
		return frappe.parse_json(raw)
	except Exception:
		return None


def _plain(value) -> str:
	return " ".join(strip_html(str(value or "")).split())
