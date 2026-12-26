"""A routine set to "Ask me first" (M-104, Amendments 35): one card for the whole run.

The run prepares all its changes (``steps.plan.build``), then stops and asks the routine's
owner ONCE, in every place they may be:

* the approvals page: one ``Jarvis Approval Request`` (source Routine) whose card lists every
  change in full (the request the retired gate used, so its page, list and rights stay);
* the agent's web chat: one message with a link (``run_reply``, the run's chat or the person's
  thread with the agent);
* the Jarvis bell: one notice with the same link;
* Telegram: one Approve / Reject card in the owner's private chat with the agent's bot, when the
  owner is linked and Telegram changes are on for the site and the agent. The whole change must
  fit the message, else the card has Reject and "Open in Jarvis" only.

One answer settles every place (``decide``): Approve queues the run, which rechecks every target
(``plan.recheck``) and writes exactly what the card showed; Reject ends the run with nothing
written. Only the person who saved the routine may answer. No answer: one reminder after
``REMIND_CONF`` hours (default 4), and after ``EXPIRE_CONF`` hours (default 24) the run ends with
nothing written and one line to the owner (``sweep``, every 10 minutes). A new run of the same
routine closes the waiting one first (``supersede``), so cards never stack. Only the owner's own
starts do that (Run now, a schedule slot). A start from outside (a web call, an app message, a record
event) waits instead (``runner.WaitingCard``, ``trigger_pending``) and the owner gets one notice per
card (``tell_held``): it starts when the card is answered or ends.
"""

from __future__ import annotations

import html
import secrets
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, get_datetime, now_datetime

from jarvis.agents import steps as S
from jarvis.agents import task_changes
from jarvis.agents.steps import plan

ROUTINE = "Jarvis Routine"
RUN = "Jarvis Routine Run"
RUN_STEP = "Jarvis Routine Run Step"
APPROVAL = "Jarvis Approval Request"
CARD = "Jarvis Channel Card"
EXPIRE_CONF = "jarvis_routine_ask_expire_hours"
REMIND_CONF = "jarvis_routine_ask_remind_hours"
EXPIRE_HOURS = 24
REMIND_HOURS = 4
SWEEP_LIMIT = 200
CARD_TOOL = "routine"
NOT_APPROVER = "Only the person who saved this routine can answer it."
ANSWERED = "This card was already answered."
NOT_WAITING = "This run is not waiting for an answer."
REJECTED = "Rejected. Nothing was written."
EXPIRED = "Expired. Nobody answered within {0} hours, so nothing was written."
SUPERSEDED = "A newer run of this routine replaced this one, so nothing was written."
APPROVED_TG = "Approved. Writing the changes now."
ANSWERED_WEB = "Answered in Jarvis: {0}"
CANNOT_NOW = "This agent cannot make this change now. Nothing was changed."
BAD_PICK = "That list of changes does not match this card. Reload the page and try again."
PICK_ONE = "Tick at least one change, or reject them all."
NO_MAIL = "Email is not set up on this site, so these emails cannot go out. Ask your admin to set it up."
APPROVED_PART = "Approved {0} of {1}"
TOO_MANY = "{0} wants to make {1} changes. They do not fit here. Open Jarvis to see them all."


def expire_hours() -> int:
	return max(1, cint(frappe.conf.get(EXPIRE_CONF)) or EXPIRE_HOURS)


def remind_hours() -> int:
	return max(1, cint(frappe.conf.get(REMIND_CONF)) or REMIND_HOURS)


# --- asking ------------------------------------------------------------------------------------


def ask(ctx: S.StepContext, snapshot: dict, skipped: int) -> None:
	"""Park the run: one approval request whose card shows every change of ``snapshot``, bound
	to it by digest. Raises ``GateParked``; the runner commits, then calls ``announce``."""
	entries, lines = snapshot["items"], snapshot["will"]
	card = plan.render(ctx.title, ctx.run, entries, lines, skipped)
	request = frappe.new_doc(APPROVAL)
	count = len(entries)
	request.update(
		{
			"title": _("Routine: {0}").format(ctx.title)[:140],
			"question": _("Approve {0} change(s) from the routine {1}?").format(count, ctx.title)[:500],
			"context_md": card,
			"source": "Routine",
			"routine_run": ctx.run,
		}
	)
	request.owner = ctx.run_user
	request.flags.jarvis_server_write = True  # Routine requests are server-only rows
	# system context: the run person is the routine owner (checked at start); a Routine request
	# has no conversation, so the row is created here and shared with that person only.
	request.insert(ignore_permissions=True)
	frappe.share.add(APPROVAL, request.name, ctx.run_user, read=1, flags={"ignore_share_permission": True})
	snapshot.update({"request": request.name, "digest": plan.digest(request.name, ctx.run, entries, card)})
	raise S.GateParked(request.name)


def announce(run: str) -> None:
	"""After the park is committed: the bell notice and the Telegram card. Never raises."""
	try:
		row, snap, routine = _waiting(run)
		if not row:
			return
		count = len(snap.get("items") or [])
		_bell(row.run_user, routine.title, count, row.approval_request)
		_telegram_card(run, row, snap, routine)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="Routine ask card failed")


def _ask_words(count: int) -> str:
	return (
		_("1 change needs your approval") if count == 1 else _("{0} changes need your approval").format(count)
	)


def _bell(user: str, title: str, count: int, request: str) -> None:
	from jarvis.agents import runner

	doc = frappe.new_doc("Notification Log")
	doc.update(
		{
			"for_user": user,
			"type": "Alert",
			"subject": frappe.utils.escape_html(_ask_words(count)[:140]),
			"email_content": frappe.utils.escape_html(
				_("Routine {0} waits for your answer. Nothing is changed yet.").format(title)
			),
			"link": f"/jarvis/approvals/{request}",
		}
	)
	doc.insert(ignore_permissions=True)  # system context: the owner's own notice
	runner._commit()


def _telegram_card(run: str, row, snap: dict, routine) -> None:
	"""The Approve / Reject card in the owner's private chat, when the owner is linked to the
	agent's bot and Telegram changes are on. Its id is single use; its life is the run's."""
	from jarvis.agents import runner, telegram_cards, telegram_out

	if not routine.ask_on_telegram or not telegram_cards.may_card(routine.agent, "save_routine"):
		return
	place = telegram_out.chat_of(routine.agent, row.run_user)
	if not place:
		return
	account, sender = place
	text, full = card_text(routine.title, snap)
	token = secrets.token_urlsafe(16)
	doc = frappe.new_doc(CARD)
	doc.update(
		{
			"token_hash": telegram_cards.token_hash(token),
			"pending_action": "",
			"status": "Sending",
			"user": row.run_user,
			"agent": routine.agent,
			"account": account,
			"sender_id": sender,
			"chat_id": sender,
			"tool": CARD_TOOL,
			"routine_run": run,
			"expires_at": _expires_at(row.approval_request),
		}
	)
	doc.insert(ignore_permissions=True)  # system context: card rows are server-written
	runner._commit()
	message_id = telegram_cards.send_card(routine.agent, sender, text, token, approve=full)
	values = {"status": "Pending", "message_id": str(message_id)} if message_id else {"status": "Not sent"}
	frappe.db.set_value(CARD, doc.name, values)
	runner._commit()


def _whole_on_telegram(run: str) -> bool:
	row, snap, routine = _waiting(run)
	return True if not row else card_text(routine.title, snap)[1]


def telegram_place(agent: str, user: str) -> dict:
	"""What Telegram can do for ``user``'s routines on ``agent`` now: ``state`` is ``ready``, ``not_linked``
	(the bot is there, this person did not link it), ``changes_off`` (the agent may not ask there),
	``no_bot``, or ``off`` (the site does not offer it); ``bot`` is the bot's name."""
	from jarvis.agents import telegram_cards, telegram_out

	if not telegram_cards.site_on():
		return {"state": "off", "bot": ""}
	row = frappe.db.get_value(
		"Jarvis User Agent",
		agent,
		["telegram_enabled", "telegram_bot_username", "telegram_changes"],
		as_dict=True,
	)
	bot = (row and row.telegram_bot_username) or ""
	if not row or not row.telegram_enabled or not bot:
		return {"state": "no_bot", "bot": ""}
	if not cint(row.telegram_changes):
		return {"state": "changes_off", "bot": bot}
	return {"state": "ready" if telegram_out.chat_of(agent, user) else "not_linked", "bot": bot}


def card_text(title: str, snap: dict) -> tuple[str, bool]:
	"""The Telegram text of the card and whether it shows every change in full (only then has it
	Approve). Built from the stored plan, every piece escaped."""
	from jarvis.agents.telegram_card_text import MAX_TEXT

	entries = snap.get("items") or []
	labels = plan.entry_labels(entries)
	lines = [f"<b>{html.escape(_('Routine {0} wants to make these changes. Approve?').format(title))}</b>"]
	lines += [html.escape(line) for line in snap.get("will") or []]
	for n, entry in enumerate(entries, start=1):
		shown = dict(entry.get("shown") or {})
		lines.append(f"\n{n}. {html.escape(str(shown.pop('change', '')))}")
		for key, value in shown.items():
			lines.append(f"{html.escape(str(labels.get(key) or key))}: {html.escape(_plain(value))}")
	text = "\n".join(lines)
	if len(text) <= MAX_TEXT and not any(e.get("partial") for e in entries):
		return text, True
	return html.escape(_(TOO_MANY).format(title, len(entries))), False


def _plain(value) -> str:
	if value is None:
		return _("(empty)")
	return value if isinstance(value, str) else frappe.as_json(value, indent=None)


def _expires_at(request: str):
	created = frappe.db.get_value(APPROVAL, request, "creation") or now_datetime()
	return add_to_date(get_datetime(created), hours=expire_hours())


# --- answering ---------------------------------------------------------------------------------


def decide(
	run: str,
	user: str,
	approve: bool,
	*,
	decision: str = "",
	via: str = "web",
	leave_out: list | None = None,
) -> dict:
	"""One answer from any place. Only the routine's owner (who is the run person), only while
	the run waits and its request is pending. Approve queues the run's resume; Reject ends it
	with nothing written. The other place's card is closed too. Commits nothing itself.
	``leave_out``: the changes (index in the card's list) an approval does not make; what is built on
	one of them stays out too. The stored plan never changes, so its digest still covers the card."""
	from jarvis.agents import runner

	if approve:
		# BASE-7: an approval queues the run again; nothing resumes while agents are paused.
		# The run keeps waiting, so the owner can approve once the agents are back on.
		from jarvis.chat import user_agents

		user_agents.require_not_paused()
	row = frappe.db.get_value(
		RUN, run, ["name", "run_user", "routine", "approval_request", "state_json"], as_dict=True
	)
	if not row or not row.approval_request:
		frappe.throw(_(NOT_WAITING))
	owner = frappe.db.get_value(ROUTINE, row.routine, "routine_owner")
	if not user or user != row.run_user or user != owner:
		frappe.throw(_(NOT_APPROVER), frappe.PermissionError)
	if frappe.db.get_value(APPROVAL, row.approval_request, "status", for_update=True) != "Pending":
		frappe.throw(_(ANSWERED))
	if frappe.db.get_value(RUN, run, "status", for_update=True) != "waiting_approval":
		frappe.throw(_(NOT_WAITING))
	status = "Approved" if approve else "Rejected"
	words = decision or ("Approve" if approve else "Reject")
	if approve and (part := _pick(row, user, leave_out)):
		words = part
	frappe.db.set_value(
		APPROVAL,
		row.approval_request,
		{"status": status, "decision": words[:140], "decided_by": user, "decided_at": now_datetime()},
	)
	if approve:
		frappe.db.set_value(RUN, run, "status", "queued")
		runner._enqueue("jarvis.agents.runner.resume", run=run, decided_by=user)
	else:
		frappe.db.set_value(RUN_STEP, {"run": run, "status": "waiting"}, "status", "skipped")
		# The person just answered: no extra notice.
		runner._finish(run, "stopped", _(REJECTED), commit=False, notify=False)
	if via != "telegram":
		close_card(run, status, _(ANSWERED_WEB).format(_("approved") if approve else _("rejected")))
	return {"ok": True, "status": status, "resumed": False, "queued": bool(approve)}


def _pick(row, user: str, leave_out: list | None) -> str:
	"""Check and store what an approval leaves out; the words for the answer ("" = all changes).
	Refuses an approval whose emails cannot go out. Under the run's row lock."""
	from jarvis._session import impersonate
	from jarvis.agents import runner

	state = runner._state(row)
	gate = _gate(state, row.approval_request)
	if not gate:
		if leave_out:
			frappe.throw(_(BAD_PICK))
		return ""
	items = gate.get("items") or []
	if leave_out is not None and not isinstance(leave_out, list):
		frappe.throw(_(BAD_PICK))
	left = set()
	for k in leave_out or []:
		if type(k) is not int or not 0 <= k < len(items):
			frappe.throw(_(BAD_PICK))
		left.add(k)
	if gate.get("kind") != "task":
		left = plan.with_dependents(state, items, left)
	kept = [e for k, e in enumerate(items) if k not in left]
	if items and not kept:
		frappe.throw(_(PICK_ONE))
	with impersonate(user):
		if runner.mail_blocked(kept):
			frappe.throw(_(NO_MAIL))
	if not left:
		return ""
	gate["left_out"] = sorted(left)
	gate["skipped"] = sorted(set(gate.get("skipped") or []) | left)
	frappe.db.set_value(RUN, row.name, "state_json", S.dumps(state))
	return _(APPROVED_PART).format(len(kept), len(items))


def _gate(state: dict, request: str | None) -> dict | None:
	"""The question ``request`` asked: an agent step's changes, or the run's plan. Part of ``state``."""
	if gate := task_changes.gate_of(state, request):
		return gate
	_no, snap = plan.snapshot(state)
	return snap if snap and snap.get("request") == request else None


def changed_since(gate: dict) -> bool:
	"""The stored changes are not the ones the card showed (its text and digest)."""
	card = frappe.db.get_value(APPROVAL, gate.get("request"), "context_md") or ""
	return plan.digest(gate["request"], gate["run"], gate.get("items") or [], card) != gate.get("digest")


def decide_telegram(card, user: str, approve: bool) -> dict:
	"""A press on a routine card, already checked by ``telegram_decide.decide`` (the owner's own
	link, chat and message; the card live). Returns the plugin answer."""
	from jarvis.agents import telegram_cards

	if not telegram_cards.may_card(card.agent, "save_routine"):
		frappe.db.set_value(CARD, card.name, "status", "Pending")
		return {"ok": False, "action": "reply", "text": CANNOT_NOW}
	if _too_old(card.routine_run):
		expire(card.routine_run)
		return {"ok": True, "action": "edit", "text": _(EXPIRED).format(expire_hours())}
	if approve and not _whole_on_telegram(card.routine_run):
		# The button is only sent with a card that shows everything; checked again at the press.
		frappe.db.set_value(CARD, card.name, "status", "Pending")
		return {"ok": False, "action": "reply", "text": CANNOT_NOW}
	# ``decide`` checks everything before its first write, so a refusal leaves nothing to undo.
	from jarvis.chat import user_agents

	try:
		decide(card.routine_run, user, approve, via="telegram")
	except user_agents.AgentsPausedError:
		# BASE-7: the card stays live, so it can be approved once the agents are back on.
		frappe.db.set_value(CARD, card.name, "status", "Pending")
		return {"ok": False, "action": "reply", "text": user_agents.PAUSED_SENTENCE}
	except frappe.PermissionError:
		frappe.db.set_value(CARD, card.name, "status", "Pending")
		return {"ok": False, "action": "reply", "text": NOT_APPROVER}
	except frappe.ValidationError as e:
		frappe.db.set_value(CARD, card.name, {"status": "Failed", "receipt": "answered"})
		return {"ok": True, "action": "edit", "text": frappe.utils.strip_html(str(e)) or ANSWERED}
	text = _(APPROVED_TG) if approve else _(REJECTED)
	frappe.db.set_value(
		CARD,
		card.name,
		{"status": "Approved" if approve else "Rejected", "decided_at": now_datetime(), "receipt": text},
	)
	return {"ok": True, "action": "edit", "text": text}


def record_apply(run: str, status: str, error: str | None, state: dict | None = None) -> None:
	"""How the approved write went, on the approval itself (``apply_status`` / ``apply_reason``,
	the fields the wiki landing fills: ``approvals_api._land_and_record``). Only an Approved request
	(a rejected, dismissed or never asked one is left as it is). Inside the caller's transaction.

	SE9: the committed items are counted against the planned ones, not read from the run's status.
	``Applied`` only when the run completed and every planned item landed. The select has no
	"partly" option, so anything less is ``Failed`` with the counts first in ``apply_reason``:
	"Partly applied (2 of 5)", "Nothing was written (0 of 5)", or, when the run failed or was
	stopped, "2 of 5 changes were written." then its plain error. A run that was approved but whose
	records changed since the card (``plan.recheck`` skips them) completes with fewer items, so it
	reads as partly or not applied instead of ``Applied``."""
	from jarvis.agents import runner

	if state is None:
		state = runner._loads(frappe.db.get_value(RUN, run, "state_json")) or {}
	for gate in (state.get(S.TASK_GATE_KEY) or {}).values():
		record_task(gate)
	request = frappe.db.get_value(RUN, run, "approval_request")
	if not request or task_changes.gate_of(state, request):
		# The last question was an agent step's. An earlier one of the run's own plan still counts.
		_no, snap = plan.snapshot(state)
		request = (snap or {}).get("request")
	if not request:
		return
	done, planned = _landed(run, state)
	whole = status == "completed" and planned > 0 and done == planned
	reason = None if whole else _apply_reason(status, error, done, planned)
	# system context: the request of this run, server-written like the rest of its row
	frappe.db.set_value(
		APPROVAL,
		{"name": request, "status": "Approved"},
		{"apply_status": "Applied" if whole else "Failed", "apply_reason": reason},
	)


def record_task(gate: dict) -> None:
	"""How the approved changes of an agent step went, on their own request (as ``record_apply``)."""
	if not gate.get("request"):
		return
	done, planned = task_changes.landed(gate)
	whole = planned > 0 and done == planned
	# system context: the request of this run, server-written like the rest of its row
	frappe.db.set_value(
		APPROVAL,
		{"name": gate["request"], "status": "Approved"},
		{
			"apply_status": "Applied" if whole else "Failed",
			"apply_reason": None if whole else _apply_reason("completed", None, done, planned),
		},
	)


def _landed(run: str, state: dict) -> tuple[int, int]:
	"""``(items written, items approved)`` of the run's plan: each planned change counts once, by the
	same key the write steps keep (``<step>:<item>``, ``S.COMMITTED_KEY``). One the owner left out
	counts in neither."""
	_no, snap = plan.snapshot(state)
	left = set((snap or {}).get("left_out") or [])
	items = [
		e for k, e in enumerate((snap or {}).get("items") or []) if isinstance(e, dict) and k not in left
	]
	committed = set(state.get(S.COMMITTED_KEY) or [])
	done = sum(1 for e in items if f"{e.get('step')}:{e.get('i')}" in committed)
	return done, len(items)


def _apply_reason(status: str, error: str | None, done: int, planned: int) -> str:
	if status == "completed":
		if not planned:
			text = _("Nothing was planned.")
		elif done:
			text = _("Partly applied ({0} of {1}).").format(done, planned)
		else:
			text = _("Nothing was written (0 of {0}).").format(planned)
		return text[:140]
	why = S.plain(error or _("The run did not finish."))
	if not planned:
		return why[:140]
	counts = _("{0} of {1} changes were written.").format(done, planned)
	return f"{counts} {why}"[:140]


def close_card(run: str, status: str, text: str) -> None:
	"""The run's live Telegram card leaves Pending now; its message is edited after the commit
	(no network call inside the caller's transaction)."""
	cards = frappe.get_all(  # system context: the card rows of one run, server-written
		CARD,
		filters={"routine_run": run, "status": ["in", ["Sending", "Pending", "Deciding"]]},
		fields=["name", "agent", "chat_id", "message_id"],
	)
	for card in cards:
		frappe.db.set_value(
			CARD, card.name, {"status": status, "decided_at": now_datetime(), "receipt": text}
		)
		if card.message_id:
			frappe.db.after_commit.add(lambda c=card: _edit(c, text))


def _edit(card, text: str) -> None:
	from jarvis.agents import telegram_cards

	try:
		telegram_cards.edit_message(card.agent, card.chat_id, card.message_id, text)
	except Exception:
		frappe.log_error(title="Routine ask card edit failed")


# --- no answer, a newer run --------------------------------------------------------------------


def supersede(run: str) -> None:
	"""A new run of the same routine starts: the waiting one ends first, nothing written, no
	notice (its card is closed; the new run brings its own). Inside the caller's transaction.
	Only a run that still waits (read under its row lock)."""
	if frappe.db.get_value(RUN, run, "status", for_update=True) != "waiting_approval":
		return
	request = frappe.db.get_value(RUN, run, "approval_request")
	if request:
		frappe.db.set_value(
			APPROVAL,
			{"name": request, "status": "Pending"},
			{"status": "Dismissed", "decision": _(SUPERSEDED)[:140], "decided_at": now_datetime()},
		)
	frappe.db.set_value(RUN_STEP, {"run": run, "status": "waiting"}, "status", "skipped")
	frappe.db.set_value(
		RUN, run, {"status": "stopped", "finished_at": now_datetime(), "error": _(SUPERSEDED)}
	)
	close_card(run, "Expired", _(SUPERSEDED))
	task_changes.close_run(run)


HELD_NOTICE = (
	"A new start of routine {0} is waiting. Answer its open card first. The new start runs "
	"when you answer, or when the card ends unanswered."
)
HELD_KEY = "jarvis:routine_held_notice:{run}"


def tell_held(routine: str, owner: str, waiting: str | None) -> None:
	"""SE2: a start from outside was kept because ``waiting`` still waits for its owner's answer.
	One notice per waiting card (bell, plus Telegram when the owner is linked), so a flood of
	calls sends one. Best effort; never raises. Call it after the caller's rollback."""
	from jarvis.agents import runner

	try:
		key = frappe.cache.make_key(HELD_KEY.format(run=waiting or routine))
		if not frappe.cache.set(key, 1, ex=expire_hours() * 3600, nx=True):
			return  # told already for this card
		row = frappe.db.get_value(ROUTINE, routine, ["title", "agent"], as_dict=True)
		if not row:
			return
		runner._notify(
			owner,
			row.agent,
			_("Routine {0} has a start waiting").format(row.title or routine),
			_(HELD_NOTICE).format(row.title or routine),
			link=(ROUTINE, routine),
		)
	except Exception:
		frappe.log_error(title="Routine held notice failed")


def expire(run: str) -> None:
	"""No answer in time: nothing written, the run ends with one line to the owner."""
	from jarvis.agents import runner

	if frappe.db.get_value(RUN, run, "status", for_update=True) != "waiting_approval":
		return
	request = frappe.db.get_value(RUN, run, "approval_request")
	line = _(EXPIRED).format(expire_hours())
	if request:
		frappe.db.set_value(
			APPROVAL,
			{"name": request, "status": "Pending"},
			{"status": "Dismissed", "decision": line[:140], "decided_at": now_datetime()},
		)
	frappe.db.set_value(RUN_STEP, {"run": run, "status": "waiting"}, "status", "skipped")
	close_card(run, "Expired", line)
	runner._finish(run, "stopped", line)


def remind(run: str) -> None:
	"""Once per run: the bell, and Telegram when the owner is linked."""
	from jarvis.agents import runner

	row, snap, routine = _waiting(run)
	if not row or snap.get("reminded"):
		return
	state = runner._state(row)
	_gate(state, row.approval_request)["reminded"] = 1
	# ``update_modified=False``: a reminder never moves the run's age.
	frappe.db.set_value(RUN, run, "state_json", S.dumps(state), update_modified=False)
	runner._commit()
	left = max(1, expire_hours() - remind_hours())
	text = _(
		"Routine {0} is still waiting for your answer. It ends with nothing written in about {1} hours."
	).format(routine.title, left)
	runner._notify(row.run_user, routine.agent, _("Reminder: {0}").format(routine.title), text)
	runner._commit()


def sweep() -> None:
	"""Scheduler: remind once, then end runs nobody answered. Ages come from the request's
	creation, which a reminder never moves."""
	run, request = frappe.qb.DocType(RUN), frappe.qb.DocType(APPROVAL)
	now = now_datetime()
	# system context: the scheduler sweeps every person's waiting runs
	rows = (
		frappe.qb.from_(run)
		.join(request)
		.on(request.name == run.approval_request)
		.select(run.name, request.creation)
		.where((run.status == "waiting_approval") & (request.status == "Pending"))
		.where(request.creation < now - timedelta(hours=min(remind_hours(), expire_hours())))
		.limit(SWEEP_LIMIT)
		.run(as_dict=True)
	)
	for row in rows:
		try:
			if row.creation <= now - timedelta(hours=expire_hours()):
				expire(row.name)
			else:
				remind(row.name)
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Routine ask sweep failed: {row.name}")


def _too_old(run: str) -> bool:
	request = frappe.db.get_value(RUN, run, "approval_request")
	created = frappe.db.get_value(APPROVAL, request, "creation") if request else None
	return bool(created) and get_datetime(created) <= now_datetime() - timedelta(hours=expire_hours())


def _waiting(run: str):
	"""``(run row, plan snapshot, routine)`` of a run that waits for its answer, else Nones."""
	from jarvis.agents import runner

	row = frappe.db.get_value(
		RUN, run, ["name", "run_user", "routine", "status", "approval_request", "state_json"], as_dict=True
	)
	if not row or row.status != "waiting_approval" or not row.approval_request:
		return None, None, None
	snap = _gate(runner._state(row), row.approval_request)
	routine = frappe.db.get_value(ROUTINE, row.routine, ["title", "agent", "ask_on_telegram"], as_dict=True)
	if not snap or not routine:
		return None, None, None
	return row, snap, routine
