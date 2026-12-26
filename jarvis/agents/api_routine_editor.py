"""The routine page (routine builder UI, 2026-12-23): make a routine and change its steps by hand.

Every endpoint returns ``{"ok": True, "data": ...}`` or throws. Owner only: a missing routine and
another person's get the same words. A person's own action: refused inside a tool call. Rows are
written only through ``routine_store``, so ``Jarvis Routine.validate`` judges every save exactly as
it judges the chat's. How a routine starts, runs and is switched on stays in ``api_routines``."""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import (
	access,
	api_routines,
	report_forms,
	routine_forms,
	routine_store,
	runner,
	step_registry,
)
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user

ROUTINE = api_routines.ROUTINE
NEW_TITLE = "New routine"
MAX_TITLE = 140
MAX_LABEL = 140
MAX_STEPS_TEXT = 200_000
NO_TITLE = "Give the routine a name."
LONG_TITLE = "Give the routine a shorter name: at most {0} characters."
BAD_STEPS = "The steps did not arrive in a form Jarvis can read. Reload the page and try again."
MOVED = "This routine changed since you opened it. Reload the page to see the new version."
_ROW = ("name", "agent", "routine_owner", "title", "ask_first", "modified")


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def create_routine(agent: str, title: str | None = None) -> dict:
	"""Make an empty routine of the caller on ``agent``: started by hand, switched off, no steps.
	It cannot be switched on before it has a step. ``data``: EditorDTO."""
	refuse_in_tool_dispatch()
	user = frappe.session.user
	if not isinstance(agent, str) or not access.may_use(agent, user):
		frappe.throw(_(api_routines.LOST_AGENT), frappe.PermissionError)
	values = {"agent": agent, "title": _title(title or _(NEW_TITLE)), "trigger_type": "manual"}
	return {"ok": True, "data": _editor(routine_store.save_routine(values, owner=user))}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_routine_editor(name: str) -> dict:
	"""``data``: EditorDTO ``{routine: RoutineDTO, seen, busy}``. ``seen`` goes back with a save."""
	_own(name)
	return {"ok": True, "data": _editor(name)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def save_routine_steps(
	name: str,
	seen: str,
	title: str,
	steps: list | str,
	ask_first: int | str | bool = 0,
	ask_on_telegram: int | str | bool | None = None,
) -> dict:
	"""Save the name, the steps and "Ask me first" together. ``data``: EditorDTO plus ``saved`` and
	``problems``. Steps the engine refuses are an answer, not an error: ``saved`` is 0, nothing is
	written, and ``problems`` holds ``[{step, missing, text}]`` with the number of the step.

	New steps are untested behaviour, so a change of the steps or of ``ask_first`` saves the
	routine switched off, as a changed start does. A new name alone leaves it on. Refused while a
	run is queued, running or waiting, and when the routine changed since ``seen``."""
	refuse_in_tool_dispatch()
	user = frappe.session.user
	row = _own(name)
	if not access.may_use(row.agent, user):
		frappe.throw(_(api_routines.LOST_AGENT), frappe.PermissionError)
	values = {
		"title": _title(title),
		"steps": _rows(steps),
		"ask_first": int(api_routines._truthy(ask_first)),
	}
	if ask_on_telegram is not None:
		# Only where it asks: it never changes what the routine does, so it does not switch it off.
		values["ask_on_telegram"] = int(api_routines._truthy(ask_on_telegram))
	from jarvis.chat import txn

	# The lock order of ``set_routine_start``: the routine row first, then its runs.
	with txn.current_reads():
		runner._lock_routine(name)
		busy = runner._active_run(name)
		row = frappe.db.get_value(ROUTINE, name, list(_ROW), as_dict=True, for_update=True)
	if not row or row.routine_owner != user:
		frappe.throw(_(runner.NOT_FOUND), frappe.PermissionError)  # deleted in between
	if busy:
		frappe.throw(_(routine_store.IN_PROGRESS))
	if str(row.modified) != seen:
		frappe.throw(_(MOVED))
	changed = cint(row.ask_first) != values["ask_first"] or _compared(values["steps"]) != _compared(
		api_routines._steps_of([name]).get(name, [])
	)
	if changed and (problems := problems_of(values["steps"], row.agent, user)):
		return {"ok": True, "data": {**_editor(name), "saved": 0, "problems": problems}}
	routine_store.save_routine(values, owner=user, name=name, switch_off=changed)
	return {"ok": True, "data": {**_editor(name), "saved": 1, "problems": []}}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_step_lists(name: str) -> dict:
	"""What the step forms offer for the caller's own routine (``routine_forms.lists_for``)."""
	return {"ok": True, "data": routine_forms.lists_for(_own(name).agent, frappe.session.user)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_record_fields(name: str, doctype: str) -> dict:
	"""The fields of ``doctype`` a step of the caller's own routine may read, set or test."""
	_own(name)
	return {"ok": True, "data": routine_forms.record_fields(doctype, frappe.session.user)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def search_reports(name: str | None = None, proposal: str | None = None, query: str = "") -> dict:
	"""The reports a "Run a report" step may name: ``[{name, about}]``. This and the next two are
	for the caller's own routine ``name``, or the ``proposal`` the agent made for them."""
	_page(name, proposal)
	return {"ok": True, "data": report_forms.search(query, frappe.session.user)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_report_settings(report: str, name: str | None = None, proposal: str | None = None) -> dict:
	"""The filters of ``report`` and how it runs (``report_forms.settings``)."""
	_page(name, proposal)
	return {"ok": True, "data": report_forms.settings(report, frappe.session.user)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_report_columns(
	report: str, filters: dict | str | None = None, name: str | None = None, proposal: str | None = None
) -> dict:
	"""The columns of ``report``: runs it once as the caller, with ``filters`` (``report_forms.columns``)."""
	_page(name, proposal)
	return {
		"ok": True,
		"data": report_forms.columns(report, frappe.parse_json(filters or {}), frappe.session.user),
	}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_routine_proposal(proposal: str) -> dict:
	"""A new routine the agent proposed in chat, not made yet (``routine_proposal``). ``data``:
	``{editor: EditorDTO, lists, start: StartDTO, saved_as}``; ``saved_as`` names the routine a
	used proposal made, and the other keys are then None."""
	from jarvis.agents import routine_proposal

	refuse_in_tool_dispatch()
	return {"ok": True, "data": routine_proposal.view(proposal)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_proposal_record_fields(proposal: str, doctype: str) -> dict:
	"""``get_record_fields`` for a step of a routine the agent proposed, not made yet."""
	from jarvis.agents import routine_proposal

	refuse_in_tool_dispatch()
	return {"ok": True, "data": routine_proposal.record_fields(proposal, doctype)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def save_routine_proposal(
	proposal: str,
	title: str,
	steps: list | str,
	ask_first: int | str | bool = 0,
	ask_on_telegram: int | str | bool | None = None,
) -> dict:
	"""Make the proposed routine, switched off, with the page's name, steps and "Ask me first",
	and mark the proposal used, in one transaction. ``data``: as ``save_routine_steps`` (refused
	steps are ``saved`` 0 with ``problems``), plus ``start`` (StartDTO). Saving a used proposal
	again answers with the routine it made."""
	from jarvis.agents import routine_proposal

	refuse_in_tool_dispatch()
	return {"ok": True, "data": routine_proposal.save(proposal, title, steps, ask_first, ask_on_telegram)}


def problems_of(rows: list[dict], agent: str, owner: str) -> list[dict]:
	"""Why the engine refuses ``rows``, or ``[]``. The checks read the steps in order, so the first
	``n`` steps that are refused name step ``n``; its sentence is the engine's own."""
	if _refused(rows, agent, owner) is None:
		return []
	for n in range(1, len(rows) + 1):
		error = _refused(rows[:n], agent, owner)
		if isinstance(error, step_registry.VagueSteps):
			return [{"step": a["step"], "missing": a["missing"], "text": a["ask"]} for a in error.asks]
		if error is not None:
			return [{"step": n, "missing": "", "text": str(error)}]
	return [{"step": 0, "missing": "", "text": str(_refused(rows, agent, owner))}]


def _refused(rows: list[dict], agent: str, owner: str) -> Exception | None:
	said = list(frappe.local.message_log or [])
	try:
		step_registry.check_steps(rows, agent=agent, owner=owner)
	except (frappe.ValidationError, frappe.PermissionError) as e:
		frappe.local.message_log = said  # the answer carries the sentence; no second pop-up
		return e
	return None


def _editor(name: str) -> dict:
	routine = api_routines.get_routine(name)["data"]
	return {
		"routine": routine,
		"seen": str(frappe.db.get_value(ROUTINE, name, "modified")),
		"busy": int(routine_store.run_in_progress([name])),
	}


def _page(name, proposal) -> None:
	"""Refuses a page that is not the caller's: a saved routine, or an open proposal."""
	refuse_in_tool_dispatch()
	if not proposal:
		_own(name)
		return
	from jarvis.agents import routine_proposal

	routine_proposal.check_open(proposal)


def _own(name: str):
	# system context: the owner check is right here
	row = frappe.db.get_value(ROUTINE, name, list(_ROW), as_dict=True) if isinstance(name, str) else None
	if not row or row.routine_owner != frappe.session.user:
		frappe.throw(_(runner.NOT_FOUND), frappe.PermissionError)
	return row


def _title(value) -> str:
	title = value.strip() if isinstance(value, str) else ""
	if not title:
		frappe.throw(_(NO_TITLE))
	if len(title) > MAX_TITLE:
		frappe.throw(_(LONG_TITLE).format(MAX_TITLE))
	return title


def _rows(steps) -> list[dict]:
	"""The steps the page sent as ``Jarvis Routine Step`` rows, numbered in the order sent. Only the
	shape is judged here; what a step may do is the engine's to say."""
	if isinstance(steps, str):
		if len(steps) > MAX_STEPS_TEXT:
			frappe.throw(_(BAD_STEPS))
		try:
			steps = json.loads(steps)
		except (ValueError, RecursionError):
			frappe.throw(_(BAD_STEPS))
	if not isinstance(steps, list) or len(steps) > step_registry.MAX_STEPS:
		frappe.throw(_(BAD_STEPS))
	return [_row(n, step) for n, step in enumerate(steps, start=1)]


def _row(n: int, step) -> dict:
	if not isinstance(step, dict) or not isinstance(step.get("params"), dict):
		frappe.throw(_(BAD_STEPS))
	texts = {key: step.get(key) or "" for key in ("step", "label", "out")}
	if not all(isinstance(t, str) for t in texts.values()):
		frappe.throw(_(BAD_STEPS))
	return {
		"step_no": n,
		"step": texts["step"].strip(),
		"label": texts["label"].strip()[:MAX_LABEL],
		"out": texts["out"].strip(),
		"params_json": json.dumps(step["params"], sort_keys=True),
	}


def _compared(rows: list[dict]) -> list[tuple]:
	return [
		(r["step"], r["label"] or "", r["out"] or "", step_registry.params_of(r))
		for r in step_registry.ordered(rows)
	]
