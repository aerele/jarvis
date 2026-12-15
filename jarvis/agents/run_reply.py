"""The result of a run the person asked for in the agent's chat comes back to that chat.

``save_routine`` with ``run`` starts a run with ``chat`` (``runner.start``), which keeps the
conversation in the run's state (``steps.CHAT_KEY``). When the run ends or waits for the owner's
answer ("Ask me first", ``routine_ask``), ``tell`` writes ONE assistant message into that
conversation. The app writes it: no model turn, no cost, no delay. A run that waits for an answer
and carries no chat (a schedule, a document trigger) posts its one message into the owner's
thread with the agent, so the card is in the agent's web chat too. Other panel runs, schedules,
document triggers and retries stay silent here.

A run started by a Telegram button (Run again, Run now; ``telegram_buttons``) carries that chat
instead (``steps.TELEGRAM_KEY``): the result goes there as ONE message built by the app (title,
state, the report one line each), with Run again, Show more (the rest of a long report) and,
on a public https site, Open in Jarvis. The link is read fresh first: a revoked link gets nothing.

The agent's own session never sees app-written messages (the bench does not replay the
transcript to the model), so ``tell`` also queues one short note for the next turn
(``chat.agent_notes``). One message per state that matters: the natural key is the run plus the
approval request (waiting) or the run alone (the end), checked under the conversation lock.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import access, run_checks
from jarvis.agents import steps as S

RUN = "Jarvis Routine Run"
RUN_STEP = "Jarvis Routine Run Step"
ROUTINE = "Jarvis Routine"
CONVERSATION = "Jarvis Conversation"
MAX_CHARS = 600
MAX_REPORT = 4000
REST = "Open the run for the rest."
TELLING = ("waiting", "completed", "failed", "stopped")
# The chat clients re-read the open conversation on this event (and mark an other one unread).
EVENT = "import:finished"


def tell(run: str, status: str, label: str | None = None) -> None:
	"""Post the result of ``run`` into the chat that started it. Never raises: the run is
	already saved and committed."""
	if status not in TELLING:
		return
	try:
		_tell(run, status, label)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="Routine result for the chat failed")
	if status == "completed":
		# STEP-3: the drafts the run made, with Open / Submit / Submit all, under that result.
		try:
			from jarvis.agents import telegram_drafts

			telegram_drafts.send_notice(run)
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="Routine drafts message failed")


def mark_stopped(run: str, request: str | None) -> None:
	"""A run stopped while it waited: its "waiting for your approval ... Review" line in the chat
	now reads "<title>: stopped." with no link, so the person cannot open a dead card. The
	message is the one ``_post`` made under the key run + approval request; none, no change."""
	if not request:
		return
	routine = frappe.db.get_value(RUN, run, "routine")
	title = _plain(frappe.db.get_value(ROUTINE, routine, "title") or routine or "") if routine else ""
	# system context: the app's own line about the person's own run (stopped by that person)
	frappe.db.set_value(
		"Jarvis Chat Message",
		{"ref_doctype": RUN, "ref_name": f"{run}:{request}"},
		"content",
		_cap(_("{0}: stopped.").format(title)),
		update_modified=False,
	)


def _tell(run: str, status: str, label: str | None) -> None:
	row = frappe.db.get_value(
		RUN, run, ["routine", "run_user", "state_json", "error", "approval_request", "trigger"], as_dict=True
	)
	state = _state(row.state_json) if row else {}
	if row and state.get(S.TELEGRAM_KEY):
		_tell_telegram(run, row, state, status, label)
		return
	conversation = state.get(S.CHAT_KEY) if row else None
	if not conversation and row and status == "waiting":
		conversation = _thread(row)
	if not conversation:
		return
	conv = frappe.db.get_value(CONVERSATION, conversation, ["owner", "status"], as_dict=True)
	# Never another person's chat, a deleted one or an archived one.
	if not conv or conv.owner != row.run_user or conv.status == "Archived":
		return
	routine = frappe.db.get_value(ROUTINE, row.routine, ["title", "agent"], as_dict=True)
	if not routine or not access.may_use(routine.agent, row.run_user):
		return
	title = _plain(routine.title or row.routine)
	if status == "waiting":
		content, key = _waiting(row, state, title), f"{run}:{row.approval_request}"
	else:
		row.name = run
		content, key = _ended(row, state, status, title, label), f"{run}:end"
	_post(conversation, conv.owner, content, key, title, status)


def _thread(row) -> str | None:
	"""The run person's thread with the routine's agent (one thread per agent per person)."""
	from jarvis.chat import user_agents

	agent = frappe.db.get_value(ROUTINE, row.routine, "agent")
	agent_id = frappe.db.get_value(user_agents.DOCTYPE, agent, "agent_id") if agent else None
	return user_agents.thread_of(agent_id, row.run_user) if agent_id else None


def _waiting(row, state: dict, title: str) -> str:
	"""BASE-3 moment 2: one line and one button, "<title>: waiting for your approval: 2 changes
	[Review]". Nothing is changed before the answer."""
	gate = (state.get(S.GATE_KEY) or {}).get(str(_gate_no(row, state))) or {}
	count = len(gate.get("items") or [])
	head = _("{0}: waiting for your approval: {1}.").format(title, _changes(count))
	url = frappe.utils.get_url(f"/jarvis/approvals/{row.approval_request}")
	return f"{_cap(head)} [{_('Review')}]({url})"


def _changes(count: int) -> str:
	return _("1 change") if count == 1 else _("{0} changes").format(count)


def _gate_no(row, state: dict) -> int:
	"""The step number of the gate the run waits at: the last one with a request."""
	gates = [
		k
		for k, v in (state.get(S.GATE_KEY) or {}).items()
		if (v or {}).get("request") == row.approval_request
	]
	return max((cint(k) for k in gates), default=0)


def _closing(row, state: dict, status: str) -> str:
	"""What the run says at its end: its error text, or for a finished test run the note built
	from the plan it prepared (a test stores no error)."""
	if status == "completed" and row.trigger == "dry_run":
		from jarvis.agents import runner

		return _plain(runner.test_line(state))
	return _plain(row.error or "")


def _ended(row, state: dict, status: str, title: str, label: str | None) -> str:
	words = {"completed": _("finished"), "failed": _("did not finish"), "stopped": _("stopped")}[status]
	detail = _closing(row, state, status)
	if label and status != "completed" and detail:
		detail = f"{_plain(label)}: {detail}"
	if status == "completed":
		return _report(row.name, f"{title} {words}.", detail)
	# A run that stopped part way still says what it did (BASE-3: true counts).
	return _cap("\n".join([f"{title} {words}. {detail}".strip(), *count_lines(row.name)]))


def _report(run: str, head: str, summary: str) -> str:
	"""The finished line and the count lines (``count_lines``), then what the run told the
	person: the text of each ``notify.owner`` step in step order (stored in the step's output),
	else the run's summary, else the text output of the last step that has one."""
	head = "\n".join([head, *count_lines(run)])
	text = "\n\n".join(report_lines(run, summary))
	if not text:
		return head
	text = f"{head}\n\n{text}"
	if len(text) <= MAX_REPORT:
		return text
	return text[: MAX_REPORT - len(REST) - 2].rstrip() + "\n\n" + REST


def report_lines(run: str, summary: str) -> list[str]:
	"""What the run told the person, as plain lines: the text of each ``notify.owner`` step in
	step order (stored in the step's output), else the run's summary, else the text output of
	the last step that has one."""
	# system context: the worker's own run (``tell``, after the run ended); the steps are the run's own
	steps = frappe.get_all(
		RUN_STEP,
		filters={"run": run, "status": "ok"},
		fields=["step", "step_no", "output_json"],
		order_by="step_no asc, creation asc",
	)
	texts = [_text_of(r.output_json) for r in steps if r.step == "notify.owner"]
	body = [t for t in texts if t]
	notes = _notes(run)
	if not body and summary:
		body = [summary]
		notes = []  # the summary already carries them (``runner._with_notes``)
	if not body:
		later = [_text_of(r.output_json) for r in steps]
		body = [t for t in later[-1:] if t]
		if body:
			body = [*body, *_number_warning(run, steps[-1].step_no, body[0])]
	return [line for t in [*body, *notes] for line in _plain(t).splitlines() if line.strip()]


def _number_warning(run: str, step_no, text: str) -> list[str]:
	"""C4 (``run_checks``): the warning line for the numbers of a think step's text that are not in
	the run's data, as a list of zero or one line. The text is sent either way."""
	state = _state(frappe.db.get_value(RUN, run, "state_json"))
	return [
		line
		for line in [run_checks.warning_line(run_checks.unfound_numbers(state, text, step_no=step_no))]
		if line
	]


# BASE-3 (base design section 4 "Run report", Q6, Q6b): what a write step did, counted by the app
# from the run's own records, never by the model.
DONE_KINDS = ("erp.send_email", "erp.create_draft", "erp.update", "erp.upsert")


def _done_words(kind: str, n: int) -> str:
	if kind == "erp.send_email":
		return _("1 email sent") if n == 1 else _("{0} emails sent").format(n)
	if kind == "erp.create_draft":
		return _("1 draft made") if n == 1 else _("{0} drafts made").format(n)
	if kind == "erp.update":
		return _("1 record updated") if n == 1 else _("{0} records updated").format(n)
	return _("1 record saved") if n == 1 else _("{0} records saved").format(n)


def count_lines(run: str) -> list[str]:
	"""The count lines of a run report: "Done: 12 emails sent, 1 draft made" and "Skipped: 3",
	each left out when it is empty. Done counts the changes the run (or an earlier try of the
	same run) really committed (``steps.COMMITTED_KEY``, one key per step and item), by the kind
	of the saved write step that made them (``plan.write_rows``: the run's own copy of its steps,
	so the ``prepare`` record on the same step number never hides it); Skipped counts the run
	notes (``steps.plan.note``: one line per refused or skipped change, one line for the changes
	left for the next run). "Needs you" is the waiting message (``_waiting``): a finished run
	waits for nothing. Never raises: a report without counts is still a report."""
	from jarvis.agents.steps import plan

	try:
		state = _state(frappe.db.get_value(RUN, run, "state_json"))
		kinds = {cint(r.get("step_no")): r.get("step") for r in plan.write_rows(state)}
	except Exception:
		return []
	return counts_of(state.get(S.COMMITTED_KEY) or [], kinds, state.get(S.NOTES_KEY) or [])


def counts_of(committed: list, kinds: dict, notes: list) -> list[str]:
	"""``count_lines`` without the database: ``committed`` holds ``"<step_no>:<item>"`` keys,
	``kinds`` maps a step number to its step (``erp.send_email``), ``notes`` the skipped lines."""
	done, skipped = count_parts(committed, kinds, notes)
	lines = [_("Done: {0}").format(", ".join(done))] if done else []
	if skipped:
		lines.append(_("Skipped: {0}").format(skipped))
	return lines


def count_parts(committed: list, kinds: dict, notes: list) -> tuple[list[str], int]:
	"""The numbers of ``counts_of``: the done phrases ("3 drafts made") and how many changes were
	skipped. Counts and fixed words only, never a value of the run."""
	per_step: dict[int, set] = {}
	for key in committed:
		no, sep, item = str(key).partition(":")
		if sep and no.isdigit():
			per_step.setdefault(int(no), set()).add(item)
	totals: dict[str, int] = {}
	for no in sorted(per_step):
		kind = kinds.get(no)
		if kind in DONE_KINDS:
			totals[kind] = totals.get(kind, 0) + len(per_step[no])
	done = [_done_words(kind, n) for kind, n in totals.items() if n]
	skipped = len([n for n in notes if isinstance(n, str) and n.strip()])
	return done, skipped


# OD1: what a Telegram group may see of a run. The group has people the owner did not pick one
# by one, so it gets the run's state in FIXED words and counts, never report text, record names
# or values. The whole report goes to the asker's own chat.
GROUP_DONE = "Done."
GROUP_NOTHING = "Nothing to change."
GROUP_FAILED = "Failed. Open it in Jarvis."
GROUP_STOPPED = "Stopped. Open it in Jarvis."
GROUP_WAITING = "Waiting for the owner's OK."


def group_counts(state: dict) -> str:
	"""The counts of a run for a group: "3 drafts made. Skipped 2." ; empty when nothing was
	written or skipped. From the run's own state (``COMMITTED_KEY``, ``NOTES_KEY``) only."""
	from jarvis.agents.steps import plan

	try:
		kinds = {cint(r.get("step_no")): r.get("step") for r in plan.write_rows(state)}
		done, skipped = count_parts(state.get(S.COMMITTED_KEY) or [], kinds, state.get(S.NOTES_KEY) or [])
	except Exception:
		return ""
	parts = []
	if done:
		parts.append(_("{0}.").format(", ".join(done)))
	if skipped:
		parts.append(_("Skipped {0}.").format(skipped))
	return " ".join(parts)


def group_line(state: dict, status: str) -> str:
	"""The one line a group gets for a run that ended: "Done. 3 drafts made." / "Done. Nothing
	to change." / "Failed. Open it in Jarvis." The state words are fixed; only counts follow."""
	counts = group_counts(state)
	if status == "completed":
		return f"{_(GROUP_DONE)} {counts or _(GROUP_NOTHING)}"
	words = _(GROUP_STOPPED) if status == "stopped" else _(GROUP_FAILED)
	return f"{words} {counts}".strip()


def _notes(run: str) -> list[str]:
	"""The changes the run refused or skipped, one plain line each (``steps.plan.note``)."""
	state = _state(frappe.db.get_value(RUN, run, "state_json"))
	return [n for n in state.get(S.NOTES_KEY) or [] if isinstance(n, str)]


def _text_of(raw) -> str:
	"""The text of a step output: a text, or the ``text`` of an object. Nothing else."""
	try:
		out = frappe.parse_json(raw) if raw else None
	except Exception:
		return ""
	if isinstance(out, dict):
		out = out.get("text")
	return out if isinstance(out, str) else ""


def _cap(text: str) -> str:
	if len(text) <= MAX_CHARS:
		return text
	return text[: MAX_CHARS - len(REST) - 1].rstrip() + " " + REST


def _plain(value: str) -> str:
	"""Text a step made, as plain text for a chat line: no markup, no control characters."""
	from jarvis.agents.steps import flow

	text = flow.notice_text(value)
	return "".join(c for c in text if c not in "*_`[]<>")


def _state(raw) -> dict:
	try:
		state = frappe.parse_json(raw) if raw else {}
	except Exception:
		return {}
	return state if isinstance(state, dict) else {}


def _post(conversation: str, owner: str, content: str, key: str, title: str, status: str) -> None:
	from jarvis._session import impersonate
	from jarvis.api import _locked_insert_chat_message
	from jarvis.chat import agent_notes, events

	ref = {"conversation": conversation, "role": "assistant", "ref_doctype": RUN, "ref_name": key}
	with impersonate(owner):
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- end snapshot before lock
		message = _locked_insert_chat_message(
			conversation,
			{"role": "assistant", "content": content, "hidden": 0, **_ref(key)},
			dedupe_filters=ref,
		)
		if message:
			frappe.db.set_value(
				CONVERSATION, conversation, "last_active_at", frappe.utils.now(), update_modified=False
			)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist before publish
	if not message:
		return
	state_word = "is waiting for the person's answer" if status == "waiting" else f"ended: {status}"
	agent_notes.append(
		conversation,
		f"the routine {title} {state_word}; the person was already shown the result in this chat.",
	)
	events.publish_to_user(owner, {"kind": EVENT, "conversation_id": conversation, "message_id": message})


def _ref(key: str) -> dict:
	return {"ref_doctype": RUN, "ref_name": key}


# --- a run a Telegram button started ---------------------------------------------------------

# The first message stays phone short; Show more sends the rest.
TELEGRAM_FIRST = 1500
TELEGRAM_STATE = {
	"completed": "Finished.",
	"failed": "Did not finish.",
	"stopped": "Stopped.",
}
TOLD_KEY = "jarvis:tg_run_told:{0}"
TOLD_TTL_SEC = 86400


def _tell_telegram(run: str, row, state: dict, status: str, label: str | None) -> None:
	from jarvis.agents import channels, telegram_buttons, telegram_out
	from jarvis.agents import telegram_layouts as layout

	origin = state.get(S.TELEGRAM_KEY) or {}
	account, sender = origin.get("account"), origin.get("sender")
	# A run asked for in a registered group goes back to that group (Amendments 29), else the
	# person's private chat; a group that is no longer registered falls back to the private chat.
	chat = origin.get("chat") if isinstance(origin.get("chat"), str) else sender
	routine = frappe.db.get_value(ROUTINE, row.routine, ["title", "agent"], as_dict=True)
	if not routine or not isinstance(account, str) or not isinstance(sender, str):
		return
	agent = frappe.db.get_value(channels.AGENT, routine.agent, "agent_id")
	# The chat must still be this person's linked chat on this agent's bot, read fresh.
	if agent != account or channels.link_refusal(channels.session_key_for(account, sender), row.run_user):
		return
	if not access.may_use(routine.agent, row.run_user):
		return
	in_group = chat != sender
	if in_group:
		from jarvis.agents import telegram_groups

		if telegram_groups.group_refusal(account, chat):
			chat, in_group = sender, False
	key = f"{run}:{row.approval_request}" if status == "waiting" else f"{run}:end"
	if not frappe.cache.set(frappe.cache.make_key(TOLD_KEY.format(key)), 1, ex=TOLD_TTL_SEC, nx=True):
		return
	title = _plain(routine.title or row.routine)
	if status == "waiting":
		if frappe.db.exists(
			"Jarvis Channel Card", {"routine_run": run, "status": ["in", ["Sending", "Pending"]]}
		):
			return  # the "Ask me first" card itself is in this chat (``routine_ask``)
		gate = (state.get(S.GATE_KEY) or {}).get(str(_gate_no(row, state))) or {}
		count = len(gate.get("items") or [])
		path = f"/jarvis/approvals/{row.approval_request}"
		link = telegram_out.url_button(_("Open the approval"), path)
		lines = layout.routine_result(title, _("Waiting for your approval: {0}.").format(_changes(count)))
		if not link:
			lines.append(layout.text(_("Open it in Jarvis: {0}").format(path)))
		if in_group:
			# OD1: fixed words and the count only
			line = f"{_(GROUP_WAITING)} {_changes(count)}."
			lines, _more = layout.group_cut(layout.group_result(title, line))
		telegram_buttons.send_with(routine.agent, chat, lines, [], links=[link])
		return
	detail = _closing(row, state, status)
	if label and status != "completed" and detail:
		detail = f"{_plain(label)}: {detail}"
	body = [*count_lines(run), *(report_lines(run, detail) if status == "completed" else [detail])]
	state_words = _(TELEGRAM_STATE[status])
	link = telegram_out.url_button(_("Open in Jarvis"), "/jarvis/agents")
	if in_group:
		# BASE-3: a group gets two lines. OD1: the second is fixed words and counts, never report
		# text. Buttons in a group could be pressed by anyone and are refused there, so the whole
		# report (with Run again and Show more) goes to the person's own chat only.
		short, _more = layout.group_cut(layout.group_result(title, group_line(state, status)))
		telegram_buttons.send_with(routine.agent, chat, short, [], links=[link])
	lines = layout.routine_result(title, state_words, body)
	first, rest = layout.first_and_rest(lines, TELEGRAM_FIRST)
	who = {"user": row.run_user, "agent": routine.agent, "account": account, "sender": sender}
	buttons = [telegram_buttons.make("run_again", routine=row.routine, run=run, **who)]
	if rest:
		more = "\n".join(line.plain for line in rest)
		buttons.append(telegram_buttons.make("show_more", run=run, rest=more, **who))
	telegram_buttons.send_with(routine.agent, sender, first, [buttons], links=[link])
