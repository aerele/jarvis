"""The routine step ``app.act``: one change in one connected app, for each item (step library 1d,
connected apps design 6.1 and 6.2).

    {"step": "app.act", "params": {"app": "gmail", "action": "create_draft", "input_from": "mails",
     "args": {"cc": "accounts@example.com"},           fixed values, typed by the person
     "args_from": {"to": "contact_email"},             a field of the FETCHED record (lineage)
     "fields": ["subject", "body"]}}                   model values, only these

Every item of ``input_from`` is one call. The model never fills an address or a target: each
``args_from`` value is read from the record the item came from (``plan._Item._act``), and a model
that gives another value for it is refused. ``fields`` are the values the model may write; a field
whose name looks like an address or a target (``to``, ``channel``, ``sheet_id`` and so on) may not
be one of them. Nothing else leaves: the run builds the call from these parts alone and
``plan.match_saved`` checks it once more just before it is made.

What this module adds to the write steps' machinery (``steps.plan``, ``steps.erp``):

* the save checks (``check_shape`` for what the step says, ``vague`` for the questions, ``check_agent``
  for who runs it: the app is on the agent's list, the action is known
  from the app's own list of tools (a missing list is a refusal), is allowed by the company, is not a
  delete, every argument name is in the action's schema and a required address is given);
* the run: ``act`` replays the prepared calls. Each goes through ``broker.call`` as the routine owner
  and as a routine of the agent, with ONE narrow grant for this exact app and action
  (``broker.granted_act``: the gate refuses every change in a routine otherwise);
* never twice: the item's key is written as "sending" and committed BEFORE the call, and as done after
  it. A key that is "sending" and not done (a crash, or an answer that does not say whether the app
  did it) is "unknown": reported, never repeated, also by a retry (``SENDING_KEY``);
* the account the connection was saved with must still be the one in use;
* one ``Jarvis Agent Write`` row per call (the app and the action only, never the text).

A test run and "Try it" never call: ``runner._check_writer`` refuses a write in a test, and a trial
(``steps.trial``) only tries ``create_doc`` and ``update_doc``.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re

import frappe
from frappe import _

from jarvis.agents.steps import COMMITTED_KEY, SENDING_KEY, StepContext, StepError, plain, plan
from jarvis.agents.steps.app import (
	KEY_RE,
	MAX_ARGS_BYTES,
	MAX_FIELDS,
	MAX_NAME_CHARS,
	NOT_CONNECTED,
	NOT_ON_LIST,
	NOT_READY,
	_label,
	_size,
)

MAX_STEPS = 2  # app.act steps in one routine
MAX_BOUND = 80
# An argument name that holds an address or a target: who gets it, which sheet, which channel.
# The model never writes one (design 1d): it is fixed, or read from a fetched record.
ADDRESS_RE = re.compile(
	r"(^|_)(to|cc|bcc|from|recipients?|emails?|address(es)?|phone|urls?|channels?|chat|sheets?|"
	r"spreadsheets?|folders?|calendars?|threads?|parents?|targets?|destinations?|accounts?|boards?|"
	r"projects?|repos?|owners?|assignees?|users?|rooms?|groups?|paths?|ranges?|ids?)(_|$)",
	re.IGNORECASE,
)
CAMEL_RE = re.compile(r"[a-z](Id|Ids|Email|Url|Uri)$")  # threadId, userEmail; not "paid" or "valid"


def is_target(name: str) -> bool:
	"""True for an argument name that holds an address or a target (``to``, ``thread_id``, ``sheetId``).
	A plain body word such as ``message``, ``text``, ``subject`` or ``name`` is not one."""
	return bool(ADDRESS_RE.search(name) or CAMEL_RE.search(name))


# What the broker answers BEFORE anything is sent (so the item may be tried again later).
BEFORE_SEND = frozenset(
	{
		"connector_not_found",
		"connector_disabled",
		"connector_not_ready",
		"action_denied",
		"action_unknown",
		"invalid_arguments",
		"ssrf_blocked",
		"egress_denied",
		"action_not_in_routine",
		"action_needs_change_level",
		"action_needs_web",
		"action_not_on_agent",
		"app_not_on_agent",
		"confirmation_required",
	}
)

NEEDS = "Step {0} must name the app and the action it makes, as text."
BAD_ARGS = "Step {0}: the fixed arguments must be a JSON object of at most 2 KB."
BAD_FIELDS = "Step {0}: fields must list, by name, the values the model writes (at most {1})."
BAD_FROM = "Step {0}: args_from is {{app argument: field of the records}}."
TWICE = "Step {0}: the argument {1} is set more than once (in args, args_from or fields)."
NEEDS_ITEMS = "Step {0} needs input_from: the earlier step whose items it acts for."
ONE_LIST = "Step {0}: values_from must be the same output as input_from."
TOO_MANY_STEPS = "A routine can have at most {0} steps that change an app."
ASK_APP = "Step {0}: which app should it change, for example gmail?"
ASK_ACTION = "Step {0}: which action of {1} should it make?"
ASK_TARGET_FROM_MODEL = (
	"Step {0}: {1} of {2} is an address or a target, so it must not come from what the model writes. "
	"Give it as a fixed value, or name the field of the records from {3} that holds it."
)
ASK_TARGET_FIELD = (
	"Step {0}: which field of the records from {1} holds {2}? It must be a field that step reads."
)
ASK_NOT_GIVEN = "Step {0}: {2} does not give {1}. Where should {1} come from?"
NOT_A_CHANGE_TOOL = "{0}: the action {1} is not known to Jarvis yet. Open the app in Settings and test it."
NOT_ALLOWED = "{0}: the action {1} is not switched on for your company. Switch it on in Settings first."
DESTROYS = "{0}: {1} deletes things. A routine does not delete in an app."
UNKNOWN_ARG = "Step {0}: {1} does not take the argument {2}."
MISSING_ARG = (
	"Step {0}: {1} needs {2}, which the step does not give. Give it as a fixed value, or from a record."
)
NO_RECORD = "The item has no record it came from, so its {0} is not known."
NOT_PLAIN = "{0} is not plain text or a number."
TOO_LONG = "{0} is too long: at most {1} characters."
WRONG = "Step {0}: the model gave {1} instead of {2}, so this change was refused."
NOT_ACTED = "{0} did not make the change {1}. Nothing was changed for this item."
UNKNOWN_SENT = (
	"Step {0}: Jarvis does not know whether {1} made this change, so it did not try again. "
	"Look in {1} before you run this again."
)
ACCOUNT_CHANGED = "Your {0} account changed. Open the routine and save it again."
DONE = "Made {0} in {1}."
DONE_MANY = "Made {0} changes in {1}."
VALUE_MAX = 5000
FIELD_MAX = 5000


# Save checks


def check_shape(n: int, params: dict, before: list[dict]) -> None:
	"""What the step says, with no agent or person needed (``step_registry.check_shape``)."""
	for key in ("app", "action"):
		value = params.get(key)
		if not isinstance(value, str) or not value.strip() or len(value) > MAX_NAME_CHARS:
			frappe.throw(_(NEEDS).format(n))
	source = params.get("input_from")
	if not isinstance(source, str) or not source.strip():
		frappe.throw(_(NEEDS_ITEMS).format(n))
	if params.get("values_from") not in (None, source):
		frappe.throw(_(ONE_LIST).format(n))
	args = params.get("args")
	if args is not None and (not isinstance(args, dict) or _size(args) > MAX_ARGS_BYTES):
		frappe.throw(_(BAD_ARGS).format(n))
	fields = params.get("fields")
	if fields is not None and (
		not isinstance(fields, list)
		or len(fields) > MAX_FIELDS
		or not all(isinstance(f, str) and KEY_RE.fullmatch(f) for f in fields)
	):
		frappe.throw(_(BAD_FIELDS).format(n, MAX_FIELDS))
	_check_from(n, params)
	if sum(1 for row in before if row.get("step") == "app.act") >= MAX_STEPS:
		frappe.throw(_(TOO_MANY_STEPS).format(MAX_STEPS))
	bound = params.get("bound")
	if bound is not None and not (isinstance(bound, str) and len(bound) <= MAX_BOUND):
		frappe.throw(_(NEEDS).format(n))


def _check_from(n: int, params: dict) -> None:
	args_from = params.get("args_from")
	if args_from is not None:
		if not isinstance(args_from, dict):
			frappe.throw(_(BAD_FROM).format(n))
		for arg, key in args_from.items():
			if not (
				isinstance(arg, str)
				and KEY_RE.fullmatch(arg)
				and isinstance(key, str)
				and KEY_RE.fullmatch(key)
			):
				frappe.throw(_(BAD_FROM).format(n))
	seen: set = set()
	for part in (params.get("args") or {}, args_from or {}, dict.fromkeys(params.get("fields") or [])):
		if isinstance(part, dict):
			for name in part:
				if name in seen:
					frappe.throw(_(TWICE).format(n, name))
				seen.add(name)


def vague(step, found: dict) -> None:
	"""The questions for a step that is not explicit yet (``step_registry._Vague``): the app, the
	action and the target. ``step`` is the ``_Vague`` of this step, ``found`` the source of its
	items (``item_source``)."""
	params, n = step.params, step.n
	app, action = params.get("app"), params.get("action")
	if not isinstance(app, str) or not app.strip():
		step.ask("app", _(ASK_APP).format(n))
		return
	if not isinstance(action, str) or not action.strip():
		step.ask("action", _(ASK_ACTION).format(n, app))
		return
	root = found.get("root")
	where = _("step {0}").format(root["no"]) if root else (found.get("label") or _("an earlier step"))
	for arg, key in (params.get("args_from") or {}).items():
		if root is None or "." in key:
			step.ask("target", _(ASK_TARGET_FROM_MODEL).format(n, arg, app, where))
		elif key not in root["fields"]:
			step.ask("target", _(ASK_TARGET_FIELD).format(n, root["no"], arg))
	for field in params.get("fields") or []:
		if is_target(field):
			step.ask("target", _(ASK_TARGET_FROM_MODEL).format(n, field, app, where))
		elif found.get("keys") is not None and field not in found["keys"]:
			step.ask("fields", _(ASK_NOT_GIVEN).format(n, field, found.get("label")))


def check_agent(n: int, params: dict, agent: str, owner: str | None = None) -> None:
	"""Who runs the step. Always: the app is on the agent's list
	(there is one level now; a Custom agent's own pick of the action decides, in the broker). With ``owner`` (the person
	who saves, never a run's start): the connection is theirs and tested, and the action is known,
	allowed by the company, not a delete, its arguments are in the app's own schema and every
	address it requires is given."""
	from jarvis.agents import agent_apps

	app = params["app"]
	scope = agent_apps.agent_scope(agent)
	if scope is not None and app not in scope:
		frappe.throw(_(NOT_ON_LIST).format(_label(app)))
	if owner:
		_check_connection(n, params, owner)


def _check_connection(n: int, params: dict, owner: str) -> None:
	from jarvis._session import impersonate
	from jarvis.agents import agent_apps
	from jarvis.connectors import broker, policy

	app, action = params["app"], params["action"]
	label = _label(app)
	try:
		with impersonate(owner):
			row = broker._resolve_row(app)
	except Exception:
		frappe.throw(_(NOT_CONNECTED).format(label))
	if not broker.has_passed_test(row):
		frappe.throw(_(NOT_READY).format(label))
	with impersonate(owner):
		ready = [a["key"] for a in agent_apps.connected_apps()]
	if app not in ready:
		frappe.throw(_(NOT_CONNECTED).format(label))
	decided = policy.action_decision(row, action)
	if decided and decided[0] == "action_unknown":
		frappe.throw(_(NOT_A_CHANGE_TOOL).format(label, action))
	if decided:
		frappe.throw(_(NOT_ALLOWED).format(label, action))
	child = next((c for c in row.get("allowed_actions") or [] if c.get("action") == action), None)
	if child and child.get("destructive"):
		frappe.throw(_(DESTROYS).format(label, action))
	schema = policy.input_schema(row, action)
	if not isinstance(schema, dict):
		# Fail closed: an action with no schema on file cannot have its arguments checked.
		frappe.throw(_(NOT_A_CHANGE_TOOL).format(label, action))
	_check_arguments(n, params, label, action, schema)


def _check_arguments(n: int, params: dict, label: str, action: str, schema: dict) -> None:
	"""Every argument name the step sets is in the action's schema, and every required argument
	that looks like an address or a target is given (a fixed value or a record's field)."""
	properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
	given = [*(params.get("args") or {}), *(params.get("args_from") or {}), *(params.get("fields") or [])]
	for name in given:
		if name not in properties:  # no properties at all: nothing is known, so nothing is allowed
			frappe.throw(_(UNKNOWN_ARG).format(n, f"{label} {action}", name))
	required = [r for r in schema.get("required") or [] if isinstance(r, str)]
	for name in required:
		if name not in given and is_target(name):
			frappe.throw(_(MISSING_ARG).format(n, f"{label} {action}", name))


# Words


def words(params: dict, source: str) -> str:
	"""The plain line of the step (``step_words``)."""
	fixed = ", ".join(f"{k} = {json.dumps(v, default=str)}" for k, v in (params.get("args") or {}).items())
	from_record = ", ".join(f"{a} from {k}" for a, k in (params.get("args_from") or {}).items())
	model = ", ".join(params.get("fields") or [])
	parts = [
		p
		for p in (
			_("fixed: {0}").format(fixed) if fixed else "",
			_("from the record: {0}").format(from_record) if from_record else "",
			_("written by the model: {0}").format(model) if model else "",
		)
		if p
	]
	tail = f" ({'; '.join(parts)})" if parts else ""
	return _("In {0}, make {1} for each item of {2}{3}.").format(
		params.get("app") or "?", params.get("action") or "?", source, tail
	)


def will_line(params: dict, count: int | None = None) -> str:
	app, action = params.get("app") or "?", params.get("action") or "?"
	if count is None:
		return _("Will make {0} in {1} for each item.").format(action, app)
	noun = _("change") if count == 1 else _("changes")
	return _("Will make {0} {1} in {2}: {3}.").format(count, noun, app, action)


# The plan: one prepared call per item (``plan._Item``)


def build(item) -> dict | None:
	"""The entry of one item (``item`` is the ``plan._Item``): the fixed arguments, each
	``args_from`` value read from the FETCHED record, and the model's ``fields``. A value the
	model gave for a record's argument is refused, never used."""
	params = item.params
	if not isinstance(item.item, dict):
		item.errors.append(_("The item is not a record."))
		return None
	args = copy.deepcopy(params.get("args") or {})
	shown: dict = {}
	for arg, key in (params.get("args_from") or {}).items():
		if item.record is None:
			item.errors.append(_(NO_RECORD).format(arg))
			return None
		value = item.record.get(key)
		if isinstance(value, int) and not isinstance(value, bool):
			value = str(value)
		if not isinstance(value, str) or not value.strip():
			item.errors.append(_("The record has no {0}.").format(key))
			return None
		if key in item.item and item.item[key] != item.record.get(key):
			item.refused.append(_(WRONG).format(item.no, plan._short(item.item[key]), plan._short(value)))
			return None
		args[arg] = value
		shown[arg] = value
	for field in params.get("fields") or []:
		value = item.item.get(field)
		if value is None or isinstance(value, bool) or not isinstance(value, plan._PLAIN):
			item.errors.append(_(NOT_PLAIN).format(field))
			return None
		if plan._length(value) > FIELD_MAX:
			item.errors.append(_(TOO_LONG).format(field, FIELD_MAX))
			return None
		if not plan._showable(value):
			item.errors.append(
				_("{0} has < or > or a line starting with ```, which the card cannot show exactly.").format(
					field
				)
			)
			return None
		args[field] = value
		shown[field] = value
	item.args = {"connector": params["app"], "action": params["action"], "args": args}
	head = _("{0} in {1}").format(params["action"], params["app"])
	return item._entry(head, shown, None)


def problem(params: dict, entry: dict) -> str | None:
	"""None when the prepared call is exactly what the saved step allows, else the plain reason
	(``plan.match_saved``): the app, the action, no other argument than the step's, every fixed
	value as saved, and no value still waiting to be filled."""
	args = entry.get("args") if isinstance(entry.get("args"), dict) else {}
	if args.get("connector") != params.get("app") or args.get("action") != params.get("action"):
		return _("it is another app or action than the saved step")
	call = args.get("args") if isinstance(args.get("args"), dict) else None
	if call is None:
		return _("it has no arguments")
	allowed = {*(params.get("args") or {}), *(params.get("args_from") or {}), *(params.get("fields") or [])}
	extra = sorted(set(call) - allowed)
	if extra:
		return _("it sets {0}, which the saved step does not").format(extra[0])
	for name, value in (params.get("args") or {}).items():
		if call.get(name) != value:
			return _("it sets {0} to another value than the saved step").format(name)
	for name in params.get("args_from") or {}:
		if not isinstance(call.get(name), str) or not call[name]:
			return _("it has no {0} from the record").format(name)
	if plan._has_slot(call):
		return _("it has a value that was not filled")
	return None


# The run


def act(ctx: StepContext, params: dict) -> list:
	"""Make the prepared calls of this step, once each per run lineage. Returns ``{app, action,
	item}`` per call made."""
	entries = plan.planned(ctx, "app.act")
	if not entries:
		return []
	_check_account(ctx, params)
	row = next(
		r for r in plan.write_rows(ctx.state, ctx.step_no) if int(r.get("step_no") or 0) == ctx.step_no
	)
	made = []
	for entry in entries:
		if _one(ctx, entry["i"], entry, row, params):
			made.append({"app": params["app"], "action": params["action"], "item": entry["i"]})
	if made:
		label = _label(params["app"])
		ctx.summary_line = (
			_(DONE).format(params["action"], label)
			if len(made) == 1
			else _(DONE_MANY).format(len(made), label)
		)
	return made


def _one(ctx: StepContext, index: int, entry: dict, row: dict, params: dict) -> bool:
	"""One call. True when it was made and the app said so."""
	from jarvis.agents import outside_text, runner

	key = f"{ctx.step_no}:{index}"
	if key in ctx.state.setdefault(COMMITTED_KEY, []):
		return False
	sending = ctx.state.setdefault(SENDING_KEY, [])
	label = _label(params["app"])
	if key in sending:
		_set_aside(ctx, index, "unknown", _(UNKNOWN_SENT).format(ctx.step_no, label))
		return False
	if outside_text.blocked(ctx.state, ctx.routine, ctx.run):
		ctx.exceptions.append(
			{
				"step_no": ctx.step_no,
				"item": index,
				"code": "already",
				"errors": [plain(outside_text.ALREADY)],
			}
		)
		plan.note(ctx.state, plain(outside_text.ALREADY))
		return False
	if reason := problem(params, entry):
		ctx.refuse(
			index, {"tool": "call_connector", "args": _audit_args(entry)}, _differs(ctx.step_no, reason)
		)
		return False
	writer = runner._check_writer(ctx)
	ctx.run_as = writer
	# Before the call, on disk: a crash after the app did it must never make it happen twice.
	ctx.hold_run()
	sending.append(key)
	runner._persist_committed(ctx)
	ctx.hold_run()
	answer = _call(ctx, writer, entry, params)
	if answer.get("ok"):
		sending.remove(key)
		ctx.state[COMMITTED_KEY].append(key)
		_audit(ctx, entry, "applied")
		outside_text.remember(ctx.state, ctx.routine, ctx.run)
		runner._persist_committed(ctx)
		return True
	code = str((answer.get("error") or {}).get("code") or "failed")
	if code in BEFORE_SEND:
		sending.remove(key)  # nothing was sent: a later run may try it
		line = _failure(code, label, params["action"])
		_set_aside(ctx, index, "not_made", line)
	else:
		line = _(UNKNOWN_SENT).format(ctx.step_no, label)
		_set_aside(ctx, index, "unknown", line)
	_audit(ctx, entry, "failed")
	runner._persist_committed(ctx)
	return False


def _call(ctx: StepContext, writer: str, entry: dict, params: dict) -> dict:
	from jarvis.agents import trigger_apps
	from jarvis.connectors import approval, broker

	args = copy.deepcopy((entry.get("args") or {}).get("args") or {})
	# The owner's own answer to the card is that app's per-call approval (Gmail sends): only
	# when the owner approved this run; a run that applies by itself never has it.
	approved = approval.person_confirmed() if ctx.provenance() == "approval" else _nothing()
	with (
		trigger_apps.as_routine_of(ctx.agent, writer),
		broker.granted_act(params["app"], params["action"]),
		approved,
	):
		try:
			return broker.call(params["app"], params["action"], args, run_id=ctx.run)
		except Exception:
			frappe.logger("jarvis.agents").warning("app.act call failed", exc_info=True)
			return {"ok": False, "error": {"code": "internal_error"}}


class _nothing:
	def __enter__(self):
		return self

	def __exit__(self, *exc):
		return False


def _failure(code: str, label: str, action: str) -> str:
	from jarvis.connectors import plain_errors

	if code == "confirmation_required":
		return _("{0} asks you to approve this in the app itself, so Jarvis did not make it.").format(label)
	if code in (
		"action_not_in_routine",
		"action_needs_change_level",
		"action_needs_web",
		"action_not_on_agent",
	):
		return _("This agent may not make {1} in {0} yet. Add the action to the agent first.").format(
			label, action
		)
	return plain(_(NOT_ACTED).format(label, action) + " " + plain_errors.words(code, label))


def _set_aside(ctx: StepContext, index: int, code: str, line: str) -> None:
	ctx.exceptions.append({"step_no": ctx.step_no, "item": index, "code": code, "errors": [plain(line)]})
	plan.note(ctx.state, plain(line))


def _differs(step_no: int, reason: str) -> str:
	return plain(f"Step {step_no}: a change was refused because {reason}.")


def _audit_args(entry: dict) -> dict:
	"""The app and the action only: never the text of a mail or an address."""
	args = entry.get("args") if isinstance(entry.get("args"), dict) else {}
	return {"connector": args.get("connector"), "action": args.get("action")}


def _audit(ctx: StepContext, entry: dict, outcome: str) -> None:
	from jarvis import agent_audit

	agent_audit.record_write(
		actor=ctx.run_user,
		tool="call_connector",
		args=_audit_args(entry),
		result=None,
		outcome=outcome,
		provenance=ctx.provenance(),
		provenance_name=ctx.run,
	)


# The account (design 6.2)


def stamp(owner: str, app: str) -> str | None:
	"""What the owner's connection of ``app`` is now: the row in use and when it last passed its
	test (a new sign-in or a new credential is tested again). The provider's own account id is not
	kept by the sign-in yet, so this is the nearest thing there is. None when it cannot be told."""
	from jarvis._session import impersonate
	from jarvis.connectors import broker

	try:
		with impersonate(owner):
			row = broker._resolve_row(app)
	except Exception:
		return None
	text = f"{row.get('name')}|{row.get('last_test_at')}"
	return hashlib.sha256(text.encode()).hexdigest()[:16]


def _check_account(ctx: StepContext, params: dict) -> None:
	"""The run stops before any call when the connection is not the one the routine was saved
	with. A step saved before the stamp existed (no ``bound``) is not compared."""
	bound = params.get("bound")
	if not bound:
		return
	owner = frappe.db.get_value("Jarvis Routine", ctx.routine, "routine_owner")
	if stamp(owner, params["app"]) != bound:
		raise StepError("account_changed", _(ACCOUNT_CHANGED).format(_label(params["app"])))
