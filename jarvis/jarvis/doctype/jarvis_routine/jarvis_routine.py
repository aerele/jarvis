"""Jarvis Routine: a stored list of steps an agent runs as a person.

Jarvis User may only READ their own routines (``if_owner`` plus the query hook and
``has_permission`` below on ``routine_owner``). Every write goes through
``jarvis.agents.routine_store``, which sets ``flags.from_agents_api``. System
Manager gets no access to other people's routines, from Desk or from an agent's
tools; only Administrator sees them all. ``validate`` fails closed on every other
path: the run-as person is the caller, a new routine is off, and the server
fields keep their stored values."""

import json
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Routine"
AGENT = "Jarvis User Agent"
MAX_ITEMS = 50
MAX_MODEL_CALLS = 60
TRIGGERS = ("manual", "schedule", "document_event", "state_reached", "webhook", "app_event")
EVENTS = ("after_insert", "on_update", "on_submit", "on_cancel")
# ``needs_fix``: the migration's note on a routine whose step is not clear (Amendments 35); it
# clears itself when the steps pass the checks again. ``failed_runs``: failed runs in a row
# (``runner``, M-114); switching the routine on starts the count again.
# ``trigger_state``: what a state start saw last (SLC-T2); ``webhook_id`` and
# ``webhook_secret_hash``: the web address and secret (SLC-T3). Kept by the trigger code only.
_SERVER_FIELDS = (
	"version",
	"next_run_at",
	"needs_fix",
	"failed_runs",
	"trigger_state",
	"webhook_id",
	"webhook_secret_hash",
	"outside_seen_json",
)


class JarvisRoutine(NotRenamable, Document):
	def validate(self):
		self._refuse_tool_write()
		self._validate_owner()
		self._validate_agent()
		self._keep_server_fields()
		self._keep_apps_by_itself()
		self._bump_version()
		self._clamp_limits()
		self._validate_trigger()
		self._validate_steps()
		self._validate_group()
		# last: a step or start that cannot work says so before the try is asked for
		self._validate_tried()

	def _validate_group(self):
		"""Amendments 29, slice 2: a routine may also send its message to a REGISTERED group of
		its own agent, and only when the routine's owner owns the agent."""
		if not self.get("deliver_to_group"):
			return
		from jarvis.agents import telegram_groups

		if refusal := telegram_groups.routine_group_refusal(
			self.agent, self.routine_owner, self.deliver_to_group
		):
			frappe.throw(_(refusal), frappe.PermissionError)

	def on_update(self):
		from jarvis.agents import triggers

		triggers.clear_cache()
		triggers.refresh_schedule(self)

	def on_trash(self):
		self._refuse_tool_write()
		from jarvis.agents import trigger_pending, triggers

		triggers.clear_cache()
		trigger_pending.forget(self.name)

	def _trusted(self) -> bool:
		"""The routines API or a System Manager may set the run-as person."""
		return bool(self.flags.from_agents_api) or "System Manager" in frappe.get_roles()

	def _refuse_tool_write(self):
		from jarvis.tools.registry import in_tool_dispatch

		# The one exception: the root agent's save tools, after the person confirmed
		# the card (``jarvis.agents.builder.write_scope``).
		if in_tool_dispatch() and not frappe.flags.get("agent_builder_save"):
			frappe.throw(
				_("Routines can only be changed on the Agents page, not from a chat."), frappe.PermissionError
			)

	def _validate_owner(self):
		before = self.get_doc_before_save()
		if self.is_new() or not before:
			if not self._trusted() or not self.routine_owner:
				self.routine_owner = frappe.session.user
			# The role row reads with if_owner, so the run-as person is also the row owner.
			self.owner = self.routine_owner
			self.enabled = 0
		elif before.routine_owner != self.routine_owner:
			frappe.throw(_("A routine cannot be handed to another person."), frappe.PermissionError)
		if self.routine_owner in ("Administrator", "Guest"):
			frappe.throw(
				_("Sign in as your own user to own a routine. Administrator and Guest cannot own one."),
				frappe.PermissionError,
			)

	def _validate_agent(self):
		"""The run-as person must own the agent or may use it (``access.may_use``). Checked
		when a routine is added, moved to another agent or switched on, so a person who
		lost access can still switch their routine off or delete it."""
		from jarvis.agents import access

		if not self.agent or not frappe.db.exists(AGENT, self.agent):
			frappe.throw(_("Pick an agent for this routine."))
		before = self.get_doc_before_save()
		switching_on = cint(self.enabled) and not (before and cint(before.enabled))
		if before and before.agent == self.agent and not switching_on:
			return
		if not access.may_use(self.agent, self.routine_owner):
			frappe.throw(
				_("You can add routines only to agents you own or that are shared with you."),
				frappe.PermissionError,
			)
		if switching_on and cint(frappe.db.get_value(AGENT, self.agent, "is_draft")):
			# BLD-1: a draft agent runs no routine; it can hold them, switched off.
			frappe.throw(_("This agent is still a draft. Take it live first, then switch the routine on."))

	def _validate_tried(self):
		"""A routine that acts by itself goes on only after a try marked right (the owner's rule of
		2026-12-23). Here, in the save, so every switch-on path meets it."""
		from jarvis.agents.creation import practice

		if refusal := practice.switch_on_refusal(self):
			frappe.throw(_(refusal))

	def _keep_server_fields(self):
		"""``version``, ``next_run_at`` and ``needs_fix`` are written by the server with
		``db.set_value``."""
		before = self.get_doc_before_save()
		for field in _SERVER_FIELDS:
			if before:
				self.set(field, before.get(field))
			else:
				self.set(field, 1 if field == "version" else None)
		if before and cint(self.enabled) and not cint(before.enabled):
			# Turned back on (after 3 failed runs, or by hand): the count starts again.
			self.failed_runs = 0

	def _keep_apps_by_itself(self):
		"""``apps_by_itself`` (a change that follows text from outside runs with no question) is
		raised only by the owner's own answer (``routine_store.set_apps_by_itself`` sets
		``flags.apps_by_itself_confirmed``). A new routine has it off, any other save keeps the
		stored value, and a change of the steps, of how the routine starts (the trigger and its
		settings: other senders) or of the agent (other limits) puts it off again: what the person
		allowed was what they saw."""
		before = self.get_doc_before_save()
		if not before:
			self.apps_by_itself = 0
			return
		self.apps_by_itself = 1 if cint(self.apps_by_itself) else 0
		if self.apps_by_itself and not cint(before.get("apps_by_itself")):
			if not self.flags.apps_by_itself_confirmed:
				self.apps_by_itself = 0
		was, now = _behaviour_of(before), _behaviour_of(self)
		if any(was[part] != now[part] for part in ("steps", "start", "agent")):
			self.apps_by_itself = 0

	def _bump_version(self):
		"""W14: ``version`` goes up by 1 when what the routine does changes: its steps, how it
		starts or ``ask_first``. Compared as parsed content, so key order, spacing, a title,
		on/off and a web call secret never count. Runs inside the save, so under the routine
		lock the caller already holds, and in the same transaction."""
		before = self.get_doc_before_save()
		if before and _behaviour_of(before) != _behaviour_of(self):
			self.version = cint(before.get("version")) + 1

	def _clamp_limits(self):
		self.max_items = _clamp(self.max_items, MAX_ITEMS)
		self.max_model_calls = _clamp(self.max_model_calls, MAX_MODEL_CALLS)

	def _validate_trigger(self):
		self.trigger_type = self.trigger_type or "manual"
		if self.trigger_type not in TRIGGERS:
			frappe.throw(
				_(
					"Pick how the routine starts: manual, schedule, document event, state reached, web call or app event."
				)
			)
		if self.trigger_type == "schedule":
			self._validate_schedule()
		if self.trigger_type == "document_event":
			self._validate_event()
		if self.trigger_type == "state_reached":
			from jarvis.agents import trigger_state

			trigger_state.validate(self)
		if self.trigger_type == "webhook":
			from jarvis.agents import trigger_webhook

			trigger_webhook.validate(self)
		if self.trigger_type == "app_event":
			from jarvis.agents import trigger_apps

			trigger_apps.validate(self)
		if self.event_condition and str(self.event_condition).strip():
			self._validate_condition_shape()
		from jarvis.agents import step_registry

		refusal = step_registry.agent_outside_refusal(
			[r.as_dict() for r in self.get("steps") or []], self.trigger_type
		)
		if refusal:
			frappe.throw(_(refusal))

	def _validate_condition_shape(self):
		"""A JSON object within the size, list and nesting limits (``triggers.parse_condition``)."""
		from jarvis.agents import triggers

		try:
			triggers.parse_condition(self.event_condition)
		except triggers.ConditionError as e:
			frappe.throw(
				_(
					'The condition must be a JSON object of field filters, like {{"status": "Open"}}. {0}'
				).format(str(e))
			)

	def _validate_schedule(self):
		from croniter import croniter

		if not self.cron or not croniter.is_valid(self.cron):
			frappe.throw(_("Write when the routine runs as a cron line, for example 0 9 * * 1-5."))
		if self.timezone:
			try:
				ZoneInfo(self.timezone)
			except (ValueError, ZoneInfoNotFoundError):
				frappe.throw(_("The time zone is not known. Use a name like Asia/Kolkata."))
		if cint(self.skip_holidays) and not self.holiday_list:
			frappe.throw(_("Pick the holiday list to skip, or turn off Skip holidays."))

	def _validate_event(self):
		if not self.event_doctype:
			frappe.throw(_("Pick the document type that starts the routine."))
		if self.event not in EVENTS:
			frappe.throw(
				_("Pick the event that starts the routine: after insert, on update, on submit or on cancel.")
			)
		if cint(self.enabled):
			from jarvis.agents import triggers

			triggers.validate_condition(self.event_doctype, self.event_condition, self.routine_owner)
			steps = [row.as_dict() for row in self.steps or []]
			if loop := triggers.own_write_loop(self.event_doctype, self.event, self.event_condition, steps):
				frappe.throw(_(loop))
			self._check_event_routine_cap()

	def _check_event_routine_cap(self):
		"""At most ``MAX_ENABLED_EVENT_ROUTINES`` enabled document-event routines per owner:
		every save on the site weighs each one. Counted when this routine starts to count."""
		from jarvis.agents import triggers

		before = self.get_doc_before_save()
		if before and cint(before.enabled) and before.trigger_type == "document_event":
			return
		others = frappe.db.count(
			DOCTYPE,
			{
				"routine_owner": self.routine_owner,
				"enabled": 1,
				"trigger_type": "document_event",
				"name": ["!=", self.name or ""],
			},
		)
		if others >= triggers.MAX_ENABLED_EVENT_ROUTINES:
			frappe.throw(
				_(
					"You can have {0} routines on that start from a document event. Switch one off first."
				).format(triggers.MAX_ENABLED_EVENT_ROUTINES)
			)

	def _validate_steps(self):
		"""Each step names a registry step with good params, reads only outputs made
		before it, every write step is explicit and comes last, and only tools on the
		agent's list are called (``step_registry.check_steps``). Checked when the steps or
		the agent change or the routine is switched on, so a routine whose agent later lost
		a tool can still be switched off or saved; the runner checks the tools again on
		every run. Steps that pass clear the ``needs_fix`` note."""
		from jarvis.agents import step_registry

		for row in self.steps or []:
			if not isinstance(row.step, str) or not row.step.strip():
				frappe.throw(_("Step {0} needs a step type.").format(row.idx))
			row.step = row.step.strip()
		before = self.get_doc_before_save()
		# A routine made from a template whose agent step has no agent yet is kept off; only that
		# missing agent is let through, every other step check runs on this first save
		# (``routine_store.save_routine``, server code only). Switching on checks the agent too.
		open_agents = bool(self.flags.get("template_slots_open") and not before and not cint(self.enabled))
		switching_on = cint(self.enabled) and not (before and cint(before.enabled))
		if (
			before
			and before.agent == self.agent
			and not switching_on
			and _steps_of(before) == _steps_of(self)
		):
			self._bind_app_acts(force=False)
			return
		step_registry.check_steps(
			[row.as_dict() for row in self.steps or []],
			agent=self.agent,
			owner=self.routine_owner,
			open_agents=open_agents,
		)
		self._bind_app_acts(force=True)
		self.needs_fix = None

	def _bind_app_acts(self, force: bool) -> None:
		"""Each ``app.act`` step keeps which connection it was saved with (``bound``, written here,
		never by the person): a run stops when the connection is another one now (design 6.2, "account
		changed"). Set again whenever the steps are saved or switched on; a step with none gets one."""
		from jarvis.agents.steps import app_act

		for row in self.steps or []:
			if row.step != "app.act":
				continue
			params = _parsed(row.params_json)
			if not isinstance(params, dict) or (params.get("bound") and not force):
				continue
			value = app_act.stamp(self.routine_owner, params.get("app"))
			if value and params.get("bound") != value:
				row.params_json = json.dumps({**params, "bound": value}, sort_keys=True)


# Start columns; an empty one and a missing one are the same (see ``_behaviour_of``).
_START_FIELDS = (
	"cron",
	"timezone",
	"holiday_list",
	"event_doctype",
	"event",
	"event_condition",
	"trigger_config",
)


def _behaviour_of(doc) -> dict:
	"""What a run does, in a form that compares by content (W14)."""
	steps = sorted(doc.steps or [], key=lambda r: (cint(r.step_no), cint(r.idx)))
	start = {field: _parsed(doc.get(field)) for field in _START_FIELDS}
	start["trigger_type"] = (doc.get("trigger_type") or "manual").strip()
	start["skip_holidays"] = cint(doc.get("skip_holidays"))
	return {
		"steps": [
			(cint(r.step_no), (r.step or "").strip(), _parsed(r.params_json), (r.out or "").strip())
			for r in steps
		],
		"start": start,
		"ask_first": cint(doc.get("ask_first")),
		"apps_by_itself": cint(doc.get("apps_by_itself")),
		# Who runs it, how far it may go and where it reports: compared as stored (limits
		# clamped as ``_clamp_limits`` will, so an empty limit and its default are the same).
		"agent": (doc.get("agent") or "").strip(),
		"max_items": _clamp(doc.get("max_items"), MAX_ITEMS),
		"max_model_calls": _clamp(doc.get("max_model_calls"), MAX_MODEL_CALLS),
		"deliver_to_group": (doc.get("deliver_to_group") or "").strip(),
	}


def _parsed(value):
	"""JSON text as its value (key order and spacing gone); other text trimmed; empty as None."""
	if isinstance(value, str):
		value = value.strip()
		try:
			value = json.loads(value) if value else None
		except ValueError:
			pass
	return value if value not in ("", {}, []) else None


def _steps_of(doc) -> list[tuple]:
	return [(r.step_no, r.step, r.params_json or "", r.out or "") for r in doc.steps or []]


def _clamp(value, high: int) -> int:
	"""Empty or 0 is the default (``high``); anything else is held to 1 to ``high``."""
	number = cint(value)
	if not number:
		return high
	return max(1, min(number, high))


def get_permission_query_conditions(user=None, doctype=None) -> str:
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return f"`tab{DOCTYPE}`.`routine_owner` = {frappe.db.escape(user)}"


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	"""Owner-scoped, every ptype. A create names the caller (or no one yet: validate
	sets the caller); only System Manager may create for another person."""
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	owner = doc.get("routine_owner")
	if ptype == "create":
		return not owner or owner == user or "System Manager" in frappe.get_roles(user)
	return owner == user
