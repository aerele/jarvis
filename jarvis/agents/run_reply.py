"""The result of a run the person asked for in the agent's chat comes back to that chat.

``save_routine`` with ``run`` starts a run with ``chat`` (``runner.start``), which keeps the
conversation in the run's state (``steps.CHAT_KEY``). When the run ends or waits for approval,
``tell`` writes ONE assistant message into that conversation. The app writes it: no model turn,
no cost, no delay. Panel runs, schedules, document triggers and retries carry no chat and
stay silent here.

The agent's own session never sees app-written messages (the bench does not replay the
transcript to the model), so ``tell`` also queues one short note for the next turn
(``chat.agent_notes``). One message per state that matters: the natural key is the run plus the
approval request (waiting) or the run alone (the end), checked under the conversation lock.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import access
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


def _tell(run: str, status: str, label: str | None) -> None:
	row = frappe.db.get_value(
		RUN, run, ["routine", "run_user", "state_json", "error", "approval_request"], as_dict=True
	)
	state = _state(row.state_json) if row else {}
	conversation = state.get(S.CHAT_KEY) if row else None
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
		content, key = _ended(row, status, title, label), f"{run}:end"
	_post(conversation, conv.owner, content, key, title, status)


def _waiting(row, state: dict, title: str) -> str:
	gate = (state.get(S.GATE_KEY) or {}).get(str(_gate_no(row, state))) or {}
	count = len(gate.get("items") or [])
	head = _("{0} is waiting for your approval: {1} item(s).").format(title, count)
	url = frappe.utils.get_url(f"/jarvis/approvals/{row.approval_request}")
	return f"{_cap(head)} [{_('Open the approval')}]({url})"


def _gate_no(row, state: dict) -> int:
	"""The step number of the gate the run waits at: the last one with a request."""
	gates = [
		k
		for k, v in (state.get(S.GATE_KEY) or {}).items()
		if (v or {}).get("request") == row.approval_request
	]
	return max((cint(k) for k in gates), default=0)


def _ended(row, status: str, title: str, label: str | None) -> str:
	words = {"completed": _("finished"), "failed": _("did not finish"), "stopped": _("stopped")}[status]
	detail = _plain(row.error or "")
	if label and status != "completed" and detail:
		detail = f"{_plain(label)}: {detail}"
	if status == "completed":
		return _report(row.name, f"{title} {words}.", detail)
	return _cap(f"{title} {words}. {detail}".strip())


def _report(run: str, head: str, summary: str) -> str:
	"""The finished line, then what the run told the person: the text of each ``notify.owner``
	step in step order (stored in the step's output), else the run's summary, else the text
	output of the last step that has one."""
	steps = frappe.get_all(
		RUN_STEP,
		filters={"run": run, "status": "ok"},
		fields=["step", "output_json"],
		order_by="step_no asc, creation asc",
	)
	texts = [_text_of(r.output_json) for r in steps if r.step == "notify.owner"]
	body = [t for t in texts if t]
	if not body and summary:
		body = [summary]
	if not body:
		later = [_text_of(r.output_json) for r in steps]
		body = [t for t in later[-1:] if t]
	text = "\n\n".join(_lines(t) for t in body)
	if not text:
		return head
	text = f"{head}\n\n{text}"
	if len(text) <= MAX_REPORT:
		return text
	return text[: MAX_REPORT - len(REST) - 2].rstrip() + "\n\n" + REST


def _text_of(raw) -> str:
	"""The text of a step output: a text, or the ``text`` of an object. Nothing else."""
	try:
		out = frappe.parse_json(raw) if raw else None
	except Exception:
		return ""
	if isinstance(out, dict):
		out = out.get("text")
	return out if isinstance(out, str) else ""


def _lines(text: str) -> str:
	"""Plain text with its line breaks kept: one chat paragraph per line, so a list stays readable."""
	return "\n\n".join(line for line in _plain(text).splitlines() if line.strip())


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
	state_word = "is waiting for approval" if status == "waiting" else f"ended: {status}"
	agent_notes.append(
		conversation,
		f"the routine {title} {state_word}; the person was already shown the result in this chat.",
	)
	events.publish_to_user(owner, {"kind": EVENT, "conversation_id": conversation, "message_id": message})


def _ref(key: str) -> dict:
	return {"ref_doctype": RUN, "ref_name": key}
