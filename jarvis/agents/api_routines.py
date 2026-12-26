"""Routines API: routines, runs, run steps, copies and the step registry.

Frozen contract (docs/agents-framework-contract.md). Every endpoint returns
``{"ok": True, "data": ...}`` or throws.

Who sees what: a routine belongs to its ``routine_owner``; a person the agent is
shared with also sees the agent owner's routines as read-only templates and may copy
one (their copy runs as them). Runs and run steps are shown ONLY to the run person,
for every role (System Manager included). Routine rows are written only through
``jarvis.agents.routine_store``; runs only through ``jarvis.agents.runner``."""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import (
	access,
	agent_settings,
	agent_wait,
	draft_submit,
	outcome_table,
	routine_ask,
	routine_store,
	runner,
	schedule_text,
	start_controls,
	step_registry,
	step_words,
	task_changes,
)
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user

ROUTINE = "Jarvis Routine"
ROUTINE_STEP = "Jarvis Routine Step"
RUN = "Jarvis Routine Run"
RUN_STEP = "Jarvis Routine Run Step"
AGENT = "Jarvis User Agent"
MAX_LIMIT = 200
MAX_GATE_ITEMS = 50
MAX_DRAFTS = 50
APPROVAL_REQUEST = "Jarvis Approval Request"
# A test run ("Try it") says what starts the routine for real, by the routine's kind at the
# test's start (``steps.START_KEY``). A kind that brings values says the test had none.
TRY_STARTS = {
	"manual": "For real, it runs when you run it.",
	"schedule": "For real, it runs on its schedule.",
	"document_event": "For real, a record change starts it. This test had no record, so steps that read it found none.",
	"state_reached": "For real, a record that reaches its state starts it. This test had no record, so steps that read it found none.",
	"webhook": "For real, a call to its web address starts it. This test had no call, so steps that read the call found nothing.",
	"app_event": "For real, a new event in the app starts it. This test had no event, so steps that read it found nothing.",
}
_ROUTINE_FIELDS = (
	"name",
	"agent",
	"routine_owner",
	"title",
	"enabled",
	"version",
	"trigger_type",
	"cron",
	"timezone",
	"skip_holidays",
	"holiday_list",
	"event_doctype",
	"event",
	"event_condition",
	# read for the owner's own copy only (an app event's settings); the RoutineDTO does not
	# carry it
	"trigger_config",
	"max_items",
	"max_model_calls",
	"next_run_at",
	"ask_first",
	"ask_on_telegram",
	"apps_by_itself",
	"needs_fix",
)
# What a copy takes from the template (never the owner, the switch or server fields).
_COPY_FIELDS = (
	"agent",
	"title",
	"trigger_type",
	"cron",
	"timezone",
	"skip_holidays",
	"holiday_list",
	"event_doctype",
	"event",
	"event_condition",
	# An app event's or a web call's settings (never the web address or its secret: a copy
	# makes its own). Only the owner's own copy keeps the start (``copy_routine``).
	"trigger_config",
	"max_items",
	"max_model_calls",
	# A copy keeps "Ask me first": a copy never asks less than its template.
	"ask_first",
	"ask_on_telegram",
)
_RUN_FIELDS = (
	"name",
	"routine",
	"status",
	"current_step",
	"trigger",
	"run_user",
	"started_at",
	"finished_at",
	"error",
	"exceptions_json",
	"approval_request",
	"creation",
)
_STEP_FIELDS = (
	"run",
	"step_no",
	"step",
	"label",
	"status",
	"model_used",
	"run_as",
	"duration_ms",
	"input_json",
	"output_json",
	"error_message",
	"creation",
)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_routines(agent: str) -> dict:
	"""``data``: [RoutineDTO], the caller's own routines plus the owner's routine
	templates when the agent is shared with the caller."""
	user = frappe.session.user
	owner = frappe.db.get_value(AGENT, agent, "owner")
	own = frappe.get_list(
		ROUTINE,
		filters={"agent": agent, "routine_owner": user},
		fields=list(_ROUTINE_FIELDS),
		order_by="creation asc",
	)
	shared = owner is not None and (owner == user or access.may_use(agent, user))
	# the same answer for a missing agent and one not shared with the caller; a person who
	# lost access still sees (and can delete) the routines they already have there
	if owner is None or not (shared or own):
		raise frappe.DoesNotExistError(_("Agent not found."))
	templates = []
	if owner != user and shared:
		# system context: the agent owner's routines, shown read only to a person the
		# owner shared the agent with (may_use checked just above)
		templates = frappe.get_all(
			ROUTINE,
			filters={"agent": agent, "routine_owner": owner},
			fields=list(_ROUTINE_FIELDS),
			order_by="creation asc",
		)
	return {"ok": True, "data": _routine_dtos([*own, *templates], user)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_routine(name: str) -> dict:
	"""``data``: RoutineDTO."""
	user = frappe.session.user
	return {"ok": True, "data": _routine_dtos([_readable_routine(name, user)], user)[0]}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def copy_routine(name: str) -> dict:
	"""A shared user's own disabled copy. ``data``: RoutineDTO of the copy.

	Security review finding 6: a copy made by a person the agent is shared with starts by
	hand and takes none of the template's start settings (an app event's ``args``,
	``fields``, ``items`` and ``id``, a web call's ``fields``, a schedule, a record filter);
	that person sets the start on their own copy. The owner's copy of their own routine keeps
	its start settings (never the web address or its secret: a copy makes its own)."""
	user = frappe.session.user
	row = _readable_routine(name, user)
	values = {field: row.get(field) for field in _COPY_FIELDS}
	if row.routine_owner != user:
		values.update(dict.fromkeys(_START_COLUMNS))
		values.update({"trigger_type": "manual", "skip_holidays": 0})
	values["steps"] = [
		{k: step[k] for k in ("step_no", "step", "params_json", "out", "label")}
		for step in _steps_of([name])[name]
	]
	copy = routine_store.save_routine(values, owner=user)
	return get_routine(copy)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_routine_enabled(name: str, enabled: int | str | bool) -> dict:
	"""Routine owner only. ``data``: RoutineDTO plus ``watch``.

	``watch``: an app event's switch-on read (``trigger_apps.check_watch``, made after the
	save, ``trigger_apps.refresh``) as ``{ok, code, count, text}``, or None when no read ran
	(switched off, another kind). A read that refused (``ok`` false) is NOT an error: the
	routine stays off (``enabled`` 0 in the DTO), the request commits, so a sign-in token the
	read renewed is kept, and the screen shows ``watch.text``. Refusals made before any read
	(the app is not on the agent or not connected, the caps) still raise as before."""
	from jarvis.agents import trigger_apps
	from jarvis.agents.creation import practice

	user = frappe.session.user
	agent, owner, now_on = frappe.db.get_value(ROUTINE, name, ["agent", "routine_owner", "enabled"]) or (
		None,
		None,
		0,
	)
	hold = practice.hold_of(practice.held_state(agent), name, now_on) if agent and owner == user else None
	if hold is not None:
		# A draft agent: the switch says "include it in what goes on at go live". The routine itself
		# stays off, so nothing runs before the agent is live. Never refused for a missing try.
		practice.set_included(agent, name, _truthy(enabled))
		out = get_routine(name)
		out["data"]["watch"] = None
		return out
	routine_store.set_enabled(name, _truthy(enabled), owner=user)
	watch = trigger_apps.take_watch(name)
	out = get_routine(name)
	out["data"]["watch"] = watch
	return out


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_routine_apps_by_itself_off(name: str) -> dict:
	"""Routine owner only. Put "Acts on its own" off: changes that follow text from outside ask
	again. Off only and never on, so no card is needed (switching on stays the card's answer,
	``self_routines``). ``data``: RoutineDTO."""
	routine_store.set_apps_by_itself(name, False, owner=frappe.session.user)
	return get_routine(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def delete_routine(name: str) -> dict:
	"""Routine owner only. ``data``: ``{"name": name}``."""
	routine_store.delete_routine(name, owner=frappe.session.user)
	return {"ok": True, "data": {"name": name}}


# What a person reads when "Run now" or "Try it" meets steps that cannot work. The technical
# sentence (which step, which setting) is for the model: it stays in the response as ``detail``.
STEP_REFUSAL = "This routine has a step that cannot work. Ask Jarvis to fix it, then try again."


def _start_for_person(name: str, trigger: str) -> str:
	"""``runner.start`` for a person's own button. A step that fails the save checks is refused
	with ``STEP_REFUSAL`` and the checker's sentence under ``detail`` in the response. The
	builder tools call ``runner.start`` directly and keep the detailed sentence; a vague step
	(``VagueSteps``, a plain question for the person) and every other refusal pass through."""
	try:
		return runner.start(name, trigger=trigger, run_user=frappe.session.user)
	except step_registry.VagueSteps:
		raise
	except frappe.ValidationError as e:
		try:
			step_registry.check_shape(
				runner._routine_steps(name),
				agent_settings.keys_of(frappe.db.get_value("Jarvis Routine", name, "agent")),
			)
		except step_registry.VagueSteps:
			raise e
		except frappe.ValidationError as shape:
			detail = str(shape)
		else:
			raise e  # not a step-shape refusal (a tool the agent lacks, a budget, a busy start)
		frappe.clear_messages()
		frappe.local.response["detail"] = detail
		frappe.throw(_(STEP_REFUSAL))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def run_routine_now(name: str) -> dict:
	"""Routine owner only. ``data``: RunDTO of the queued run."""
	refuse_in_tool_dispatch()  # security review finding 9: a person's own action, never a tool's
	run = _start_for_person(name, "manual")
	return get_run(run)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def try_routine(name: str) -> dict:
	"""SLC-RC2 "Try it": a test run of the routine. It reads and thinks for real, stops before
	its first change, sends no notice and changes nothing; it counts as one run of the day's
	budget. Routine owner only, like ``run_routine_now``; a draft agent's routine is open to its
	owner only (the door's ``try`` kind). ``data``: RunDTO of the queued test run; follow it with
	``get_run``: its ``test`` key carries the result once the run ends."""
	refuse_in_tool_dispatch()  # security review finding 9: a person's own action, never a tool's
	run = _start_for_person(name, runner.DRY_RUN)
	return get_run(run)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def mark_try(name: str, run: str, verdict: str) -> dict:
	"""Routine owner only: mark her try ``run`` (a test run of the routine ``name``) "right" or
	"wrong". A routine that acts by itself switches on only after a try of what it does now is
	marked right. Nothing switches on here. ``data``: RoutineDTO (its ``try`` key is fresh)."""
	from jarvis.agents.creation import practice

	refuse_in_tool_dispatch()  # a person's own verdict, never a tool's
	practice.mark_try(name, run, verdict)
	return get_routine(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_try_detail(name: str, run: str) -> dict:
	"""Routine owner only, her own try ``run`` of the routine ``name``: what to look at before Right.
	``data``: ``{compare: [{label, value, yours, differs}], yours_ref, would_send: {to, subject,
	body} | None}``."""
	from jarvis.agents.creation import practice

	return {"ok": True, "data": practice.try_detail(name, run)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_approval_card(request: str | None = None, conversation: str | None = None) -> dict:
	"""``data``: the approval card of the caller's own routine run (``routine_card``), by its request or
	by the chat its agent worked in; None when there is none."""
	from jarvis.agents import routine_card

	if request:
		return {"ok": True, "data": routine_card.of_request(request)}
	return {"ok": True, "data": routine_card.of_chat(conversation) if conversation else None}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_runs(routine: str, limit: int = 20) -> dict:
	"""``data``: [RunDTO] of one routine, newest first: the caller's own runs only."""
	run = frappe.qb.DocType(RUN)
	return {"ok": True, "data": _run_dtos(_own_runs(run.routine == routine, limit))}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_agent_runs(agent: str, limit: int = 50) -> dict:
	"""``data``: [RunDTO] of the caller's runs of every routine of one agent, newest first."""
	routine = frappe.qb.DocType(ROUTINE)
	return {"ok": True, "data": _run_dtos(_own_runs(routine.agent == agent, limit))}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_run(name: str) -> dict:
	"""``data``: RunDTO. The run person only."""
	return {"ok": True, "data": run_dto(name)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def retry_run(name: str) -> dict:
	"""A failed or stopped run starts again as a new run. ``data``: RunDTO of the new run."""
	refuse_in_tool_dispatch()  # security review finding 9: a person's own action, never a tool's
	return get_run(runner.retry(name, frappe.session.user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def stop_run(name: str) -> dict:
	"""The run person stops a queued, running or waiting run; a waiting gate request is
	closed and no later step runs. ``data``: RunDTO."""
	refuse_in_tool_dispatch()  # security review finding 9: a person's own action, never a tool's
	runner.stop(name, frappe.session.user)
	return get_run(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def submit_run_drafts(run: str, items: list | str | None = None) -> dict:
	"""The run person submits drafts their routine run made (STEP-3, M-122: a routine never
	submits). ``items``: ``[{doctype, name, modified}]`` (at most 50; ``modified`` is the stamp the
	run view showed). Each is submitted as the person, with their own submit right, only while it
	is still a draft and unchanged since it was shown; a record that is not one of this run's
	drafts is refused. One record failing never stops or undoes the others. ``data``: ``{results:
	[{doctype, name, ok, message}], submitted, run: RunDTO}``. Past 20 calls a minute: 429."""
	refuse_in_tool_dispatch()  # a person's own act, never a tool's
	results = draft_submit.submit(run, draft_submit.clean_items(items), frappe.session.user)
	return {
		"ok": True,
		"data": {
			"results": results,
			"submitted": sum(1 for r in results if r["ok"]),
			"run": run_dto(run),
		},
	}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_steps() -> dict:
	"""``data``: the step registry, [{step, label, kind, params_schema}]."""
	return {"ok": True, "data": step_registry.describe()}


# How a routine starts (its screen, U11). Owner only: a shared person sees a template's kind,
# and for a schedule or a record start its cron and filter, in the RoutineDTO; never its web
# address, its secret or its ``trigger_config`` (an app event's or a web call's settings), and
# a copy they make starts by hand (``copy_routine``).

START_KINDS = ("manual", "schedule", "document_event", "state_reached", "webhook", "app_event")
# The settings each kind takes in ``set_routine_start`` (and shows in ``get_routine_start``).
# ``repeat, time, days, day_of_month`` (a simple schedule) and ``rows`` (a simple condition)
# are the screen's shapes (wave 18, ``start_controls``); ``cron`` and ``condition`` the raw ones.
START_SETTINGS = {
	"manual": (),
	"schedule": ("cron", "timezone", "skip_holidays", "holiday_list", *start_controls.SCHEDULE_KEYS),
	"document_event": ("doctype", "event", "condition", "rows"),
	"state_reached": ("doctype", "condition", "rows"),
	"webhook": ("fields",),
	"app_event": (
		"app",
		"action",
		"args",
		"since_arg",
		"items",
		"id",
		"time",
		"fields",
	),
}
# Every stored column a start writes; a kind writes its own and clears the rest.
_START_COLUMNS = (
	"trigger_type",
	"cron",
	"timezone",
	"skip_holidays",
	"holiday_list",
	"event_doctype",
	"event",
	"event_condition",
	"trigger_config",
)
_START_ROW = (
	"name",
	"agent",
	"routine_owner",
	"enabled",
	"next_run_at",
	"webhook_id",
	"webhook_secret_hash",
	*_START_COLUMNS,
)
NO_KIND = "Pick how the routine starts: {0}."
NOT_A_SETTING = "These settings do not fit this start: {0}."
NOT_TEXT = "The setting {0} must be text."
LOST_AGENT = "You cannot use this agent any more."
BOTH_WHEN = "Send the schedule either as cron or as the simple schedule, not both."
BOTH_CONDITION = "Send the condition either as rows or as condition, not both."
NO_HOLIDAY_LIST = "The holiday list {0} was not found."
MAX_ECHO = 140  # a name the person sent, said back in a refusal


class _Keep:
	"""A start column the save keeps as stored (filled in under the lock, ``_settle``)."""

	def __repr__(self) -> str:
		return "KEEP"


KEEP = _Keep()


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_routine_start(name: str) -> dict:
	"""How the caller's own routine starts, for its screen. ``data``: StartDTO (see
	``_start_dto``). Never the web call's secret: only whether one is set."""
	return {"ok": True, "data": _start_dto(_own_start_row(name, frappe.session.user))}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_routine_start(name: str, kind: str, settings: dict | str | None = None) -> dict:
	"""Change how the caller's own routine starts: ``kind`` is one of ``START_KINDS`` and
	``settings`` the kind's keys (``START_SETTINGS``). The routine's own save rules check it
	(``trigger_webhook.validate``, ``trigger_state.validate``, ``trigger_apps.validate``),
	and the read and app checks of switching on run now too. A change saves the routine
	SWITCHED OFF in the same locked save (as the builder's update does), so the person tries
	it and switches it on again; the same settings again change nothing. Refused while a run
	is queued, running or waiting. ``data``: StartDTO plus ``watch``, always None now: no app
	is read here, under the routine's lock (F-B2); the screen calls ``check_routine_watch``
	after the save.

	Screen shapes (wave 18): a schedule as ``repeat, time, days, day_of_month`` (instead of
	``cron``), a condition as ``rows`` ``[{field, op, value}]`` (instead of ``condition``),
	an app event as ``app, action, args``. A schedule with neither ``cron`` nor the simple
	keys keeps its stored cron, and a record start with neither ``condition`` nor ``rows``
	keeps its stored condition, when the routine already starts that way (the same record
	type for a condition): so a custom value the screen cannot show survives a save of the
	other settings. ``rows: []`` clears the condition."""
	refuse_in_tool_dispatch()  # a person's own action, never a tool's
	user = frappe.session.user
	row = _own_start_row(name, user)
	if not access.may_use(row.agent, user):
		frappe.throw(_(LOST_AGENT), frappe.PermissionError)
	if kind not in START_KINDS:
		frappe.throw(_(NO_KIND).format(", ".join(START_KINDS)))
	values = _start_values(kind, _settings_of(settings), user)
	from jarvis.chat import txn

	# The same order as a start (``runner._claim_start``): the routine row first, then its runs
	# as committed now, so a start that comes in parallel waits for this save.
	with txn.current_reads():
		runner._lock_routine(name)
		busy = runner._active_run(name)
		# Security review finding 9: compare against the row as committed now, under the lock,
		# not the one read before it (a change saved in between would be missed).
		row = frappe.db.get_value(ROUTINE, name, list(_START_ROW), as_dict=True, for_update=True)
	if not row or row.routine_owner != user:
		frappe.throw(_(runner.NOT_FOUND), frappe.PermissionError)  # deleted in between
	if busy:
		frappe.throw(_(routine_store.IN_PROGRESS))
	_settle(kind, values, row)
	_check_start(kind, values, row.agent, user)
	if all(_same(row.get(column), values[column]) for column in _START_COLUMNS):
		return _with_watch(get_routine_start(name), None)
	routine_store.save_routine(values, owner=user, name=name, switch_off=True)
	if kind != "webhook" and row.webhook_secret_hash:
		# A routine that no longer starts from a web call keeps no secret: a later switch back
		# needs a new one, so an old secret never opens it again.
		# webhook_id stays on purpose: the web address is the same if the routine comes back.
		frappe.db.set_value(ROUTINE, name, "webhook_secret_hash", None, update_modified=False)
	from jarvis.agents import trigger_pending

	trigger_pending.forget(name)  # starts kept for the old way are not replayed
	return _with_watch(get_routine_start(name), None)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def check_routine_watch(name: str) -> dict:
	"""Check the watch of the caller's own app event routine as it is stored: ONE real read
	(``trigger_apps.check_watch``), for its screen right after ``set_routine_start`` saved it.
	``data``: ``{"watch": WatchDTO}``, ``watch`` None when the routine does not start from an
	app event. A refused read is an answer, never an error.

	Separate from the save on purpose (F-B1, F-B2): it takes no lock, so a start of the routine
	never waits for the app (up to 20 s, and 10 s more to renew a sign-in), and nothing after
	the read raises, so the request commits a sign-in token the read renewed and the read's
	Connector Log row. Counts against the person's hourly checks (``WATCH_CHECKS_PER_HOUR``)."""
	refuse_in_tool_dispatch()  # a person's own action, never a tool's
	user = frappe.session.user
	row = _own_start_row(name, user)
	if not access.may_use(row.agent, user):
		frappe.throw(_(LOST_AGENT), frappe.PermissionError)
	return {"ok": True, "data": {"watch": _watch(row.trigger_type, row.trigger_config, row.agent, user)}}


def _watch(kind: str, raw_config, agent: str, user: str) -> dict | None:
	"""An app event's check (``trigger_apps.check_watch``): one real read, never a refusal."""
	if kind != "app_event":
		return None
	from jarvis.agents import trigger_apps

	config = trigger_apps.config_of(raw_config)
	if not all(isinstance(config.get(k), str) and config[k].strip() for k in ("app", "action")):
		return None
	return trigger_apps.public_watch(trigger_apps.check_watch(agent, user, config))


def _with_watch(answer: dict, watch: dict | None) -> dict:
	answer["data"]["watch"] = watch
	return answer


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def make_routine_secret(name: str) -> dict:
	"""Make, or replace, the secret of the caller's own web call routine. The old secret stops
	working at once; the web address stays. ``data``: ``{url, header, secret}``. The secret
	is in this answer only: it is kept as a hash and no later call returns it."""
	refuse_in_tool_dispatch()  # a person's own action, never a tool's
	from jarvis.agents import trigger_webhook

	user = frappe.session.user
	_own_start_row(name, user)  # the same words as every owner-only routine endpoint
	return {"ok": True, "data": trigger_webhook.rotate_secret(name, user)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_start_fields(name: str, doctype: str) -> dict:
	"""The fields of record type ``doctype`` a simple condition of the caller's own routine
	may use: ``data``: ``{doctype, label, submittable, fields: [{fieldname, label, kind,
	options?, link_doctype?}], operators: [{op, label, value, kinds, starts}], max_rows,
	max_list_values, max_text}``. Only the shape, never a value of any record. A type the
	caller cannot read, a missing one and one a routine may not start from get the same
	words."""
	user = frappe.session.user
	_own_start_row(name, user)
	return {"ok": True, "data": start_controls.fields_view(doctype, user)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_start_apps(name: str) -> dict:
	"""The apps that can start the caller's own routine: ``data``: ``{apps: [{key, label,
	actions: [{id, label, description, args: [{name, label, kind, required, help,
	options?}]}]}], every_minutes, max_on_per_person}``. The agent's apps the caller has
	connected and ready, each with its safe read actions (``start_controls.apps_view``)."""
	user = frappe.session.user
	row = _own_start_row(name, user)
	if not access.may_use(row.agent, user):
		frappe.throw(_(LOST_AGENT), frappe.PermissionError)
	return {"ok": True, "data": start_controls.apps_view(row.agent, user)}


def _own_start_row(name: str, user: str):
	"""The routine's start columns when ``user`` owns it. A missing routine and another
	person's (a template shared with ``user`` included) get the same words."""
	# system context: the owner check is right here
	row = frappe.db.get_value(ROUTINE, name, list(_START_ROW), as_dict=True) if name else None
	if not row or row.routine_owner != user:
		frappe.throw(_(runner.NOT_FOUND), frappe.PermissionError)
	return row


def _start_dto(row) -> dict:
	"""StartDTO: ``{name, kind, enabled, when, busy, schedule, record_event, state, app_event,
	webhook}``. Each section holds the stored values when the routine starts that way, else
	empty values. ``webhook.url`` is the full address once a secret was made; the secret itself
	is never here. The screen's shapes (wave 18): ``schedule.simple`` and ``filter`` of
	``record_event`` and ``state`` (``start_controls.schedule_view`` / ``condition_view``),
	``schedule.site_timezone``."""
	from jarvis.agents import trigger_state, trigger_webhook

	kind = row.trigger_type or "manual"
	user = frappe.session.user
	config = _config(row.trigger_config)
	condition = _condition(row.event_condition)
	schedule = kind == "schedule"
	url = trigger_webhook.hook_url(row.webhook_id) if kind == "webhook" and row.webhook_id else None
	return {
		"name": row.name,
		"kind": kind,
		"enabled": cint(row.enabled),
		"when": _when_words(row),
		"busy": int(routine_store.run_in_progress([row.name])),
		"schedule": {
			"cron": row.cron if schedule else None,
			"timezone": row.timezone if schedule else None,
			"skip_holidays": cint(row.skip_holidays) if schedule else 0,
			"holiday_list": row.holiday_list if schedule else None,
			"text": _schedule_words(row),
			"next_run_at": row.next_run_at if schedule else None,
			"simple": start_controls.schedule_view(row.cron, row.timezone) if schedule else None,
			"site_timezone": schedule_text.own_timezone(),
		},
		"record_event": {
			"doctype": row.event_doctype if kind == "document_event" else None,
			"event": row.event if kind == "document_event" else None,
			"condition": condition if kind == "document_event" else None,
			"filter": _filter(row, kind, "document_event", user),
		},
		"state": {
			"doctype": row.event_doctype if kind == "state_reached" else None,
			"condition": condition if kind == "state_reached" else None,
			"filter": _filter(row, kind, "state_reached", user),
			"every_minutes": trigger_state.EVERY_MINUTES,
		},
		"app_event": {k: config.get(k) for k in START_SETTINGS["app_event"]} if kind == "app_event" else {},
		"webhook": {
			"url": url,
			"header": trigger_webhook.HEADER,
			"has_secret": int(kind == "webhook" and bool(row.webhook_secret_hash)),
			"fields": list(config.get("fields") or []) if kind == "webhook" else [],
		},
	}


def _filter(row, kind: str, section: str, user: str) -> dict | None:
	if kind != section:
		return None
	return start_controls.condition_view(row.event_doctype, row.event_condition, kind, user)


def _settings_of(raw) -> dict:
	if raw in (None, ""):
		return {}
	try:
		value = json.loads(raw) if isinstance(raw, str) else raw
	except (ValueError, RecursionError):  # finding 3: nested too deep is not JSON we take
		frappe.throw(_("The start settings must be JSON."))
	if isinstance(raw, str) and _nested_deeper_than(value, MAX_SETTINGS_DEPTH):
		# Not left to the parser's recursion limit, which differs between Python builds. A value
		# that arrives already parsed is judged by the field that holds it (a condition, say).
		frappe.throw(_("The start settings must be JSON."))
	if not isinstance(value, dict):
		frappe.throw(_("The start settings must be a JSON object."))
	return value


# Real start settings are a few levels deep (a condition is {field: {operator: [values]}}).
MAX_SETTINGS_DEPTH = 10


def _nested_deeper_than(value, limit: int) -> bool:
	"""Whether ``value`` nests dicts or lists more than ``limit`` levels deep. Walks with a
	stack, so a very deep value cannot overflow the call stack."""
	stack = [(value, 1)]
	while stack:
		item, depth = stack.pop()
		if isinstance(item, dict | list):
			if depth > limit:
				return True
			children = item.values() if isinstance(item, dict) else item
			stack.extend((child, depth + 1) for child in children)
	return False


def _start_values(kind: str, settings: dict, user: str) -> dict:
	"""Every start column for ``kind``: its own from ``settings``, the rest cleared, so a
	setting of the old kind never stays behind to trip the new kind's rules. A column the
	settings leave to keep is ``KEEP`` until ``_settle``."""
	unknown = sorted(set(settings) - set(START_SETTINGS[kind]))
	if unknown:
		frappe.throw(_(NOT_A_SETTING).format(", ".join(unknown)))
	values = dict.fromkeys(_START_COLUMNS)
	values.update({"trigger_type": kind, "skip_holidays": 0})
	if kind == "schedule":
		simple = [k for k in start_controls.SCHEDULE_KEYS if k in settings]
		if simple and "cron" in settings:
			frappe.throw(_(BOTH_WHEN))
		if simple:
			cron = start_controls.cron_from_simple(settings)
		else:
			cron = _text(settings, "cron") if "cron" in settings else KEEP
		raw_cron = "cron" in settings
		values.update(
			{
				"cron": cron,
				# The raw cron path stays as it was (no zone means the site's); the screen's
				# paths keep the stored zone when none is sent.
				"timezone": _text(settings, "timezone") if "timezone" in settings or raw_cron else KEEP,
				"holiday_list": _text(settings, "holiday_list"),
				"skip_holidays": 1 if _truthy(settings.get("skip_holidays") or 0) else 0,
			}
		)
	elif kind in ("document_event", "state_reached"):
		values["event_doctype"] = _text(settings, "doctype")
		if "rows" in settings and "condition" in settings:
			frappe.throw(_(BOTH_CONDITION))
		if "rows" in settings:
			if settings["rows"] and not values["event_doctype"]:
				frappe.throw(_("Pick the kind of record first."))
			values["event_condition"] = start_controls.condition_from_rows(
				values["event_doctype"], settings["rows"], kind, user
			)
		elif "condition" in settings:
			values["event_condition"] = _condition_text(settings.get("condition"))
		else:
			values["event_condition"] = KEEP
		if kind == "document_event":
			values["event"] = _text(settings, "event")
	elif kind == "webhook":
		values["trigger_config"] = _settings_text({"fields": settings.get("fields") or []})
	elif kind == "app_event":
		values["trigger_config"] = _settings_text({k: v for k, v in settings.items() if v is not None})
	return values


def _settle(kind: str, values: dict, row) -> None:
	"""Fill the kept columns from ``row`` (the routine as committed, read under the lock), and
	keep the stored text when the new value tests the same thing, so an unchanged save
	changes nothing (no switch off, no new version)."""
	same_kind = (row.trigger_type or "manual") == kind
	if kind == "schedule":
		if values["cron"] is KEEP:
			if not (same_kind and row.cron):
				frappe.throw(_("Pick when the routine runs."))
			values["cron"] = row.cron
		elif same_kind and row.cron and " ".join(str(row.cron).split()) == values["cron"]:
			values["cron"] = row.cron
		if values["timezone"] is KEEP:
			values["timezone"] = row.timezone if same_kind else None
	if kind in ("document_event", "state_reached"):
		same_type = same_kind and row.event_doctype == values["event_doctype"]
		if values["event_condition"] is KEEP:
			values["event_condition"] = row.event_condition if same_type else None
		elif same_type and start_controls.same_condition(row.event_condition, values["event_condition"]):
			values["event_condition"] = row.event_condition


def _settings_text(value: dict) -> str:
	"""The start settings as stored JSON text; a value that cannot be written as JSON (one
	nested too deep included) gets the usual sentence, never an error page."""
	try:
		return json.dumps(value)
	except (TypeError, ValueError, RecursionError):
		frappe.throw(_("The start settings must be JSON."))


def _check_start(kind: str, values: dict, agent: str, user: str) -> None:
	"""The checks that would refuse switching the routine on, made now, so the person learns
	at once: the owner reads the record type and every field of the condition, and an app
	event's app is on the agent's list, connected, and its action a read."""
	if kind in ("document_event", "state_reached") and values["event_doctype"]:
		from jarvis.agents import triggers

		triggers.validate_condition(values["event_doctype"], values["event_condition"], user)
		if (
			kind == "document_event"
			and values.get("event") in ("on_submit", "on_cancel")
			and not cint(frappe.get_meta(values["event_doctype"]).is_submittable)
		):
			frappe.throw(
				_("{0} records cannot be submitted, so pick another event.").format(
					_(values["event_doctype"])
				)
			)
	if kind == "schedule" and values["skip_holidays"] and values["holiday_list"]:
		_check_holiday_list(values["holiday_list"], user)
	if kind == "app_event":
		from jarvis.agents import trigger_apps

		config = trigger_apps.config_of(values["trigger_config"])
		if all(isinstance(config.get(k), str) and config[k].strip() for k in ("app", "action")):
			trigger_apps._check_app(agent, user, config)
			start_controls.check_app_args(user, config)


def _check_holiday_list(holiday_list: str, user: str) -> None:
	"""The list exists and ``user`` may read it. The engine reads its dates as the system,
	so a list the person cannot open would show them its dates through when runs skip. A
	missing list and an unreadable one get the same sentence, with the name cut short."""
	known = frappe.db.exists("DocType", "Holiday List") and frappe.db.exists("Holiday List", holiday_list)
	if not (known and frappe.has_permission("Holiday List", "read", doc=holiday_list, user=user)):
		frappe.throw(_(NO_HOLIDAY_LIST).format(start_controls._short(holiday_list, MAX_ECHO)))


def _text(settings: dict, key: str) -> str | None:
	value = settings.get(key)
	if value in (None, ""):
		return None
	if not isinstance(value, str):
		frappe.throw(_(NOT_TEXT).format(key))
	return value.strip() or None


def _condition_text(value) -> str | None:
	"""A condition given as a JSON object or as its text, kept as text."""
	if value in (None, "", {}):
		return None
	if isinstance(value, str):
		return value.strip() or None
	try:
		return json.dumps(value)
	except (TypeError, ValueError, RecursionError):
		frappe.throw(_("The condition must be a JSON object of field filters."))


def _condition(raw):
	"""The stored condition as JSON for the screen (its text when it does not parse)."""
	if not raw:
		return None
	parsed = _loads(raw)
	return parsed if isinstance(parsed, dict) else raw


def _config(raw) -> dict:
	parsed = _loads(raw)
	return parsed if isinstance(parsed, dict) else {}


def _same(stored, new) -> bool:
	"""One start column unchanged: empty is empty, JSON text compares by its value."""
	if stored in (None, "", 0) and new in (None, "", 0):
		return True
	if isinstance(stored, str) and isinstance(new, str) and stored.lstrip().startswith(("{", "[")):
		return _loads(stored) == _loads(new)
	return str(stored) == str(new)


# Routines


def _readable_routine(name: str, user: str):
	"""The routine when ``user`` owns it, or when it is the agent owner's routine and
	``user`` may use the agent (a template). Raises ``frappe.PermissionError`` else."""
	# system context: the rule below decides who may read the row
	row = frappe.db.get_value(ROUTINE, name, list(_ROUTINE_FIELDS), as_dict=True)
	if row and row.routine_owner == user:
		return row
	if row and frappe.db.get_value(AGENT, row.agent, "owner") == row.routine_owner:
		if access.may_use(row.agent, user):
			return row
	frappe.throw(_("You cannot open this routine."), frappe.PermissionError)


def _routine_dtos(rows: list, user: str) -> list[dict]:
	names = [r.name for r in rows]
	steps = _steps_of(names)
	last = _last_runs(names, user)
	from jarvis.agents.creation import practice

	own = {r.agent for r in rows if r.routine_owner == user}
	states = {a: practice.held_state(a) for a in own}
	items = practice.items_of(own)
	out = [_routine_dto(r, steps.get(r.name, []), last.get(r.name), user) for r in rows]
	for dto, row in zip(out, rows, strict=True):
		# "practice": {included, right} while a draft's routine is held for go live, else None
		dto["practice"] = (
			practice.hold_of(states.get(dto["agent"]), dto["name"], dto["enabled"])
			if dto["is_owner"]
			else None
		)
		# "try": {must, tried, right}; must = it acts by itself and needs a try marked right first
		dto["try"] = (
			practice.try_state(
				items.get(dto["agent"], {}).get(dto["name"]),
				dto["name"],
				frappe._dict(version=row.version, ask_first=row.ask_first, steps=steps.get(row.name, [])),
			)
			if dto["is_owner"]
			else None
		)
	return out


def _schedule_words(row) -> str:
	"""The plain words of a schedule (empty for any other trigger), in the site's clock."""
	if (row.trigger_type or "manual") != "schedule":
		return ""
	return schedule_text.plain(row.cron, row.timezone)[0]


def _when_words(row) -> str:
	from jarvis.agents import self_routines

	return self_routines._when(
		{
			"type": row.trigger_type or "manual",
			"cron": row.cron,
			"timezone": row.timezone,
			"event_doctype": row.event_doctype,
			"event": row.event,
		}
	)


def _routine_dto(row, steps: list, last_run, user: str) -> dict:
	is_owner = row.routine_owner == user
	cards = step_words.step_cards(steps)
	return {
		"name": row.name,
		"agent": row.agent,
		"title": row.title,
		"enabled": cint(row.enabled),
		"version": cint(row.version),
		"trigger": {
			"type": row.trigger_type or "manual",
			"cron": row.cron,
			"timezone": row.timezone,
			"schedule_text": _schedule_words(row),
			"skip_holidays": cint(row.skip_holidays),
			"event_doctype": row.event_doctype,
			"event": row.event,
			"event_condition": row.event_condition,
			# How it starts, in plain words, for every kind (the SPA's own table knows only
			# manual, schedule and record events).
			"when": _when_words(row),
		},
		"steps": [
			{
				"step_no": s["step_no"],
				"step": s["step"],
				"label": s["label"],
				"out": s.get("out") or "",
				"params": step_registry.params_of(s) or {},
				# STEP-7: the step in plain words (never made in the SPA) and, for a calculation,
				# its card {name, sentence, settings: [{label, value}], example}.
				"words": cards.get(s["step_no"], {}).get("words") or "",
				"calc": cards.get(s["step_no"], {}).get("calc"),
			}
			for s in steps
		],
		"last_run": last_run,
		# Only a schedule has a next run: for a state or app event routine the stored time is
		# its next check, which starts nothing unless something new is there.
		"next_run_at": row.next_run_at if (row.trigger_type or "manual") == "schedule" else None,
		"routine_owner": row.routine_owner,
		"is_owner": is_owner,
		"is_template": not is_owner,
		# M-104: "Run by itself" (0) or "Ask me first" (1) for ERP changes.
		"ask_first": cint(row.get("ask_first")),
		# Where a question goes besides Jarvis: the owner's choice, and what Telegram can do now.
		"ask_on_telegram": cint(row.get("ask_on_telegram")) if is_owner else 0,
		"telegram_place": routine_ask.telegram_place(row.agent, user) if is_owner else None,
		# 1 when the owner let changes that follow text from outside (a web call, an app message)
		# run with no question (MT6); only the owner sees it, a template shows 0.
		"apps_by_itself": cint(row.get("apps_by_itself")) if is_owner else 0,
		# A plain note when the routine was switched off for a step that is not clear.
		"needs_fix": row.get("needs_fix") or "",
	}


def _steps_of(names: list) -> dict[str, list]:
	if not names:
		return {}
	# system context: child rows of routines the caller may read (filtered above)
	rows = frappe.get_all(
		ROUTINE_STEP,
		filters={"parent": ["in", names], "parenttype": ROUTINE, "parentfield": "steps"},
		fields=["parent", "step_no", "step", "params_json", "out", "label", "idx"],
		order_by="idx asc",
	)
	out: dict[str, list] = {}
	for r in rows:
		params = r.params_json if isinstance(r.params_json, str) else json.dumps(r.params_json or {})
		out.setdefault(r.parent, []).append(
			{
				"step_no": cint(r.step_no) or cint(r.idx),
				"step": r.step,
				"params_json": params,
				"out": r.out or "",
				"label": r.label or "",
			}
		)
	return out


def _last_runs(names: list, user: str) -> dict:
	if not names:
		return {}
	run = frappe.qb.DocType(RUN)
	# system context: the caller's own runs only (run_user = session user)
	rows = (
		frappe.qb.from_(run)
		.select(run.name, run.routine, run.status, run.finished_at, run.trigger, run.approval_request)
		.where(run.routine.isin(names) & (run.run_user == user))
		.orderby(run.creation, order=frappe.qb.desc)
		.run(as_dict=True)
	)
	last: dict = {}
	for r in rows:
		# ``trigger`` tells a test run ("dry_run") from a real one.
		last.setdefault(
			r.routine,
			{
				"name": r.name,
				"status": r.status,
				"finished_at": r.finished_at,
				"trigger": r.trigger,
				"approval_request": r.approval_request or "",
			},
		)
	return last


# Runs


def run_dto(name: str) -> dict:
	"""The RunDTO of one of the session user's own runs (``get_run`` and the builder's
	``try_routine``). Raises ``frappe.PermissionError`` for any other run."""
	rows = _own_runs(frappe.qb.DocType(RUN).name == name, 1)
	if not rows:
		frappe.throw(_("You can only open your own runs."), frappe.PermissionError)
	return _run_dtos(rows)[0]


def _own_runs(condition, limit) -> list:
	"""The caller's runs (``run_user`` = session user, every role) matching
	``condition``, newest first, with the routine title."""
	run, routine = frappe.qb.DocType(RUN), frappe.qb.DocType(ROUTINE)
	limit = max(1, min(cint(limit) or 20, MAX_LIMIT))
	# system context: Jarvis User has no role read on runs; the filter on run_user is
	# the row rule ("Row access")
	return (
		frappe.qb.from_(run)
		.left_join(routine)
		.on(routine.name == run.routine)
		.select(*[run[f] for f in _RUN_FIELDS], routine.title.as_("routine_title"))
		.where((run.run_user == frappe.session.user) & condition)
		.orderby(run.creation, order=frappe.qb.desc)
		.limit(limit)
		.run(as_dict=True)
	)


def _run_dtos(rows: list) -> list[dict]:
	names = [r.name for r in rows]
	steps: dict[str, list] = {}
	notices: dict[str, list] = {}
	if names:
		step = frappe.qb.DocType(RUN_STEP)
		# system context: steps of the caller's own runs (names filtered above)
		for s in (
			frappe.qb.from_(step)
			.select(*[step[f] for f in _STEP_FIELDS])
			.where(step.run.isin(names))
			.orderby(step.step_no)
			.orderby(step.creation)
			.run(as_dict=True)
		):
			steps.setdefault(s.run, []).append(_step_dto(s))
			if text := _unsent_notice(s):
				notices.setdefault(s.run, []).append(text)
	gates = _gates(rows)
	tries = _try_results(rows, notices)
	drafts = _run_drafts(names)
	return [
		{
			"name": r.name,
			"routine": r.routine,
			"routine_title": r.routine_title,
			"status": r.status,
			"current_step": cint(r.current_step),
			"trigger": r.trigger,
			"run_user": r.run_user,
			"started_at": r.started_at,
			"finished_at": r.finished_at,
			"error": r.error,
			"steps": steps.get(r.name, []),
			"exceptions": _loads(r.exceptions_json) or [],
			"approval_request": r.approval_request,
			"approval": gates.get(r.name),
			# An agent task the run waits for: ``{agent, note, deadline, chat}`` ("Waiting for your
			# approval" while a card of the task waits), None for any other run.
			"agent_wait": agent_wait.wait_words(r.name) if r.status == "waiting_agent" else None,
			# SLC-RC2: the result of a test run ("Try it"), None for every other run.
			"test": tries.get(r.name),
			# STEP-3: the drafts this run made that are still drafts and that the caller may read.
			"drafts": drafts.get(r.name, []),
			# STEP-3: one sentence with the money in those drafts, "" when they carry none.
			# (only the ones Submit all would submit: Open-only drafts are not in it)
			"drafts_total": draft_submit.total_line(
				[d for d in drafts.get(r.name, []) if d.get("can_submit")]
			),
		}
		for r in rows
	]


_DRAFT_KEYS = ("doctype", "name", "url", "modified", "total", "currency", "priced", "workflow", "can_submit")


def _run_drafts(names: list) -> dict:
	"""``{run name: [{doctype, name, url, modified, total, currency, priced, workflow, can_submit}]}`` for the runs of
	``names`` that kept drafts (STEP-3):
	only the ones still in draft that the session user may read (the same list the review notice
	makes), at most ``MAX_DRAFTS`` per run. A run with none, or any error, gives no entry."""
	if not names:
		return {}
	from jarvis.agents.steps import DRAFTS_KEY, flow

	run = frappe.qb.DocType(RUN)
	# system context: the state of the caller's own runs (names filtered by the caller); only
	# runs that kept a draft are loaded
	states = (
		frappe.qb.from_(run)
		.select(run.name, run.state_json)
		.where(run.name.isin(names) & run.state_json.like(f"%{DRAFTS_KEY}%"))
		.run(as_dict=True)
	)
	out: dict[str, list] = {}
	for r in states:
		try:
			state = _loads(r.state_json)
			ctx = frappe._dict(state=state if isinstance(state, dict) else {})
			if found := draft_submit.with_facts(flow.review_drafts(ctx)[:MAX_DRAFTS]):
				out[r.name] = [{k: d.get(k) for k in _DRAFT_KEYS} for d in found]
		except Exception:
			frappe.clear_last_message()
	return out


def _try_results(rows: list, notices: dict) -> dict:
	"""``{run name: TestDTO}`` for the test runs among ``rows`` (``trigger`` "dry_run")."""
	names = [r.name for r in rows if r.trigger == runner.DRY_RUN]
	if not names:
		return {}
	run = frappe.qb.DocType(RUN)
	# system context: the state of the caller's own runs (rows filtered above); read only for
	# test runs, so a list of real runs never loads their state
	states = {
		r.name: r.state_json
		for r in frappe.qb.from_(run)
		.select(run.name, run.state_json)
		.where(run.name.isin(names))
		.run(as_dict=True)
	}
	return {
		r.name: try_result(
			r.status, _loads(states.get(r.name)) or {}, notices.get(r.name, []), _loads(r.exceptions_json)
		)
		for r in rows
		if r.name in states
	}


def try_result(status: str, state: dict, notices: list, exceptions: list | None = None) -> dict:
	"""TestDTO, what a "Try it" screen shows (U5): ``finished`` (the run ended), ``sentence``
	("This was a test. Nothing was changed.", once it completed), ``will`` (one plain line per
	change step), ``changes`` (each change as the approval card shows it, at most
	``MAX_GATE_ITEMS``) with ``changes_total`` and ``labels``, ``notes`` (changes it refused or
	skipped) and ``notices`` (the text a notice step would have sent). The plan exists only once
	the run reached its first change step; a routine with no change step has none. ``start`` is
	the routine's kind when the test started and ``start_words`` what starts it for real ("" for
	a test run from before the kind was kept). ``outcome`` is the table of every item the run
	planned or set aside (``outcome_table.build``: ``{rows, total}``, SLC-RC2)."""
	from jarvis.agents import steps as S
	from jarvis.agents.steps import plan

	state = state if isinstance(state, dict) else {}
	kind = state.get(S.START_KEY)
	kind = kind if kind in TRY_STARTS else ""
	_no, snap = plan.snapshot(state)
	snap = snap or {}
	entries = [e for e in snap.get("items") or [] if isinstance(e, dict)]
	shown = entries[:MAX_GATE_ITEMS]
	return {
		"finished": int(status not in runner.ACTIVE),
		"sentence": _(runner.TEST_DONE) if status == "completed" else "",
		"will": [w for w in snap.get("will") or [] if isinstance(w, str)],
		"changes": [e.get("shown") or {} for e in shown],
		"changes_total": len(entries),
		"labels": plan.entry_labels(shown),
		"notes": [n for n in state.get(S.NOTES_KEY) or [] if isinstance(n, str)],
		"notices": list(notices),
		"start": kind,
		"start_words": _(TRY_STARTS[kind]) if kind else "",
		"outcome": outcome_table.build(state, exceptions if isinstance(exceptions, list) else []),
	}


def _unsent_notice(step) -> str:
	"""The text a notice step of a test run kept instead of sending it, or ""."""
	if step.step != "notify.owner":
		return ""
	out = _loads(step.output_json)
	if not isinstance(out, dict) or not out.get("test"):
		return ""
	text = out.get("text")
	return text if isinstance(text, str) else ""


def _gates(rows: list) -> dict:
	"""``{run name: {name, status, can_act, items, labels, will, total, since, outcome}}`` for the runs waiting for
	their owner's answer ("Ask me first"). ``items`` are the changes exactly as the card shows
	them (``shown`` of the run's plan, the same plan the write steps replay, at most
	``MAX_GATE_ITEMS``); ``will`` is the plain words of what approving does; ``labels`` maps
	each key to the field label (display only)."""
	waiting = {
		r.approval_request: r.name for r in rows if r.status == "waiting_approval" and r.approval_request
	}
	if not waiting:
		return {}
	request, run = frappe.qb.DocType(APPROVAL_REQUEST), frappe.qb.DocType(RUN)
	# system context: the requests of the caller's own waiting runs (rows filtered above)
	found = (
		frappe.qb.from_(request)
		.join(run)
		.on(run.name == request.routine_run)
		.select(request.name, request.status, request.creation, run.state_json, run.exceptions_json)
		.where(request.name.isin(list(waiting)) & (run.name.isin(list(waiting.values()))))
		.run(as_dict=True)
	)
	out = {}
	for g in found:
		from jarvis.agents.steps import plan

		snapshot = _snapshot(g.state_json, g.name)
		entries = (snapshot.get("items") or [])[:MAX_GATE_ITEMS]
		out[waiting[g.name]] = {
			"name": g.name,
			"status": g.status,
			"can_act": 1,  # the run person is the routine owner: _own_runs only returns their runs
			"items": [e.get("shown") or {} for e in entries],
			"labels": plan.entry_labels(entries),
			"will": list(snapshot.get("will") or []),
			# STEP-7 waiting card: how many changes it waits on and since when it has waited.
			"total": len(snapshot.get("items") or []),
			"since": g.creation,
			# The table of the plan (SLC-RC2): only for a plan that belongs to this request.
			"outcome": outcome_table.build(_loads(g.state_json), _loads(g.exceptions_json) or [])
			if snapshot and snapshot.get("kind") != "task"
			else None,
		}
	return out


def _snapshot(state_json, request: str) -> dict:
	"""The run's plan when it belongs to ``request``, else empty."""
	from jarvis.agents.steps import plan

	state = _loads(state_json) or {}
	if gate := task_changes.gate_of(state, request):
		return gate
	_no, snapshot = plan.snapshot(state)
	return snapshot if snapshot and snapshot.get("request") == request else {}


def _output_summary(s) -> str:
	"""The run log line of a step's output. A notice a test run kept instead of sending says
	who the real run would tell (older test rows hold ``sent_to: None``, so ``run_as`` stands in)."""
	out = _loads(s.output_json)
	if s.status == "skipped" and out == []:
		return _("Skipped, nothing was left for it")
	if s.step == "notify.owner" and isinstance(out, dict) and out.get("test"):
		who = out.get("would_notify") or s.run_as
		return _("Would notify: {0}").format(who) if who else _("Would notify")
	return _summary(out)


def _step_dto(s) -> dict:
	inp = _loads(s.input_json) or {}
	return {
		"step_no": cint(s.step_no),
		"step": s.step,
		"label": s.label or "",
		"status": s.status,
		"model_used": s.model_used,
		"run_as": s.run_as,
		"duration_ms": cint(s.duration_ms),
		"output_summary": _output_summary(s),
		"input_summary": _input_summary(inp),
		"error": s.error_message or None,
	}


def _input_summary(inp) -> str:
	took = inp.get("took") if isinstance(inp, dict) else None
	if took:
		return _("{0} of {1} matched").format(*took)
	return inp.get("input") if isinstance(inp, dict) else ""


def _summary(value) -> str:
	from jarvis.agents.steps import summary

	return summary(value)


def _loads(raw):
	if not raw:
		return None
	if isinstance(raw, dict | list):
		return raw
	try:
		return json.loads(raw)
	except (TypeError, ValueError, RecursionError):
		return None


def _truthy(value) -> bool:
	if isinstance(value, str):
		return value.strip().lower() in ("1", "true", "yes", "on")
	return bool(cint(value))
