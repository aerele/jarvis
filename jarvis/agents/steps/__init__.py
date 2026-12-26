"""Step handlers of routines and the context the runner hands each one.

A handler is ``fn(ctx: StepContext, params: dict) -> output``. It runs under the
run person's identity (the runner opens ``impersonate``), reads earlier outputs
through ``ctx``, calls ERP tools only through ``ctx.read`` and ``ctx.commit`` (never
direct DocType writes) and raises ``StepError`` with one plain sentence when it cannot
finish. ``ctx.commit`` is the only way a step writes: it checks the call against the saved
step (``plan.match_saved``) and who may write, skips an item a run of this lineage already
committed (``__committed__`` keys), and records the key in the same transaction as the write.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field

import frappe

from jarvis.agents import error_words

# Keys of a run's state_json that are not step outputs.
STEPS_KEY = "__steps__"
COMMITTED_KEY = "__committed__"
APPROVER_KEY = "__approved_by__"
ORIGIN_KEY = "__origin__"
LIMITS_KEY = "__limits__"
# The chat conversation a run was started from (``run_reply``); a retry does not keep it.
CHAT_KEY = "__chat__"
# The Telegram chat a run was started from by a button (``telegram_buttons``): ``{account,
# sender}``. Its result goes back to that chat (``run_reply``); a retry does not keep it.
TELEGRAM_KEY = "__telegram__"
# The run's write plan, at the step_no of its first write step (``steps.plan``). The key name
# is kept from the retired approval gate so stored runs and the run view read the same.
GATE_KEY = "__gate__"
# The question about the changes an agent step's agent left open, by step number
# (``agents.task_changes``). Never kept by a retry.
TASK_GATE_KEY = "__task_gates__"
# Plain lines for the run result: changes refused or skipped (``steps.plan.note``).
NOTES_KEY = "__notes__"
# A finished test run's own closing line ("Nothing to change."), kept for its note
# (``runner.test_line``): a test stores no error.
CLOSING_KEY = "__closing__"
# Items of an ``app.act`` step whose call was about to be made: ``["<step>:<item>"]``. Written and
# committed BEFORE the call. A key here that is not in ``COMMITTED_KEY`` is "unknown" (a crash, or an
# answer that does not say whether the app did it): reported and never repeated, also by a retry.
SENDING_KEY = "__sending__"
# Lineage of derived outputs: ``{ref: [[[fetched ref, index], ...] per item]}``.
SOURCES_KEY = "__sources__"
# Records a lookup step read for each item (``code.method`` with ``records_of``):
# ``{ref: [{doctype: [name, ...]} per item]}``. A write may link an item to them.
READ_KEY = "__read__"
# Outputs that come from a list with more records than a run reads: ``{out: 1}``. A total of one
# would be too low, so the calculation stops (``steps.code``).
CUT_KEY = "__cut__"
# The numbers of the steps that did nothing because no item was on their path (``steps.when``).
SKIPPED_KEY = "__skipped__"
# What each chainable write step made per item (1i-2): ``{out: {item index: {doctype, name,
# made}}}``. Written with the committed key, kept by a retry, read by ``plan.fill_chain``.
CHAIN_KEY = "__chain__"
# STEP-3 (M-122): the drafts of submittable record types this run lineage made, ``[{doctype,
# name}]``, for the owner to review and submit (``notify.owner`` with ``review_drafts``). A
# routine never submits. Written with the committed key, kept by a retry.
DRAFTS_KEY = "__drafts__"
# What started the run (the Run's ``trigger``); for a test run ("Try it"), how the routine
# starts for real (its ``trigger_type`` at the test's start), so the test can say what would
# have started it. Kept by a retry.
START_KEY = "__start__"
META_KEYS = (
	STEPS_KEY,
	COMMITTED_KEY,
	SENDING_KEY,
	APPROVER_KEY,
	ORIGIN_KEY,
	LIMITS_KEY,
	GATE_KEY,
	TASK_GATE_KEY,
	SOURCES_KEY,
	READ_KEY,
	CUT_KEY,
	SKIPPED_KEY,
	CHAIN_KEY,
	CHAT_KEY,
	TELEGRAM_KEY,
	NOTES_KEY,
	DRAFTS_KEY,
	START_KEY,
)
CONTEXT = "context"
# Waits before the second and third try of an ERP step that met a busy database.
BACKOFF_S = (5, 30)
MAX_MESSAGE = 200
# A step output kept in the run state, serialized, at most this many bytes.
MAX_OUTPUT_BYTES = 256 * 1024
TOO_MUCH = "This step returned too much data. Narrow the filters or the fields."
# Error codes of the ERP tool envelope, as run step codes.
_TOOL_CODES = {
	"PermissionDeniedError": "permission_denied",
	"PermissionError": "permission_denied",
	"InvalidArgumentError": "invalid_input",
	"RetryLaterError": "busy",
	"QueryTooSlowError": "too_slow",
	"OutgoingEmailError": "email_not_set_up",
	"structure_refused": "write_refused",
	"sensitive_refused": "write_refused",
}


class StepError(Exception):
	"""A step could not finish. ``message`` is one plain sentence for the person."""

	def __init__(self, code: str, message: str):
		super().__init__(message)
		self.code = code
		self.message = plain(message)


class BudgetStop(Exception):
	"""The run used its model calls."""


class ModelBusy(Exception):
	"""No model slot came free in time (``chat.admission.take_routine_model_slot``): the run
	stops with a plain note and is not counted as a failure. Not a ``StepError``, so a
	``for_each`` step never swallows it item by item."""


class RunLost(Exception):
	"""The run is no longer this job's (stopped, reaped or claimed by another job)."""


class GateParked(Exception):
	"""The run prepared its changes and asked the routine owner ("Ask me first"); it waits."""

	def __init__(self, request: str):
		super().__init__(request)
		self.request = request


class AgentParked(Exception):
	"""The step handed a task to an agent and the run waits for that agent's turn
	(``agent_wait``): the run frees its slot and enters ``waiting_agent``. ``task`` is the
	``Jarvis Routine Agent Task`` row that holds the turn."""

	def __init__(self, task: str):
		super().__init__(task)
		self.task = task


def a_type(doctype) -> str:
	"""A record type with its article: "an Event", "a ToDo", "a User" (said "yoo")."""
	name = str(doctype or "")
	vowel = name[:1].lower() in tuple("aeiou") and not re.match(r"U(?:[A-Z]|se|ni|ti)", name)
	return f"{'an' if vowel else 'a'} {name}"


def plain(text) -> str:
	"""One short line: no line breaks, no em or en dashes, at most 200 characters."""
	value = " ".join(frappe.utils.strip_html(str(text or "")).split())
	value = value.replace("\u2014", ", ").replace("\u2013", ", ")
	return value[:MAX_MESSAGE] or "This step failed."


@dataclass
class StepContext:
	run: str
	routine: str
	title: str
	agent: str
	run_user: str
	step_no: int
	label: str
	state: dict
	max_items: int
	max_model_calls: int
	model_calls: int
	exceptions: list = field(default_factory=list)
	model_used: str | None = None
	run_as: str | None = None
	job_token: str | None = None
	# Lineage of this step's output, ``{"" or key: [sources per item]}`` (``steps.plan``).
	out_sources: dict = field(default_factory=dict)
	# Records read for each item of this step's output (``READ_KEY``), or None.
	out_read: list | None = None
	# This step's read found more records than the run may read (``CUT_KEY``).
	out_cut: bool = False
	# This step's part of one earlier list: ``(ref, places kept)`` (``steps.when``), or None.
	view: tuple | None = None
	# ``(taken, of)`` when the step has a condition, for the run log.
	took: tuple | None = None
	# A plain line the run ends with (nothing to change, changes refused or skipped).
	summary_line: str | None = None
	# A dry run ("Try it", SLC-RC2): nothing is written and no notice is sent.
	test: bool = False

	# reading earlier outputs

	def resolve(self, ref: str):
		"""The output ``out`` or the key ``out.key`` of it; of the list the step has a condition
		on, only the items it takes."""
		value = self._stored(ref)
		if isinstance(value, list) and self.view and self.view[0] == ref:
			return [value[i] for i in self.view[1]]
		return value

	def place(self, index: int) -> int:
		"""Item ``index`` of this step's part, as its number in the full list a person sees."""
		return self.view[1][index] if self.view else index

	def _stored(self, ref: str):
		head, _, key = (ref or "").partition(".")
		value = self.state.get(head)
		if key:
			return value.get(key) if isinstance(value, dict) else None
		return value

	def items(self, ref: str) -> list:
		"""The output as a list of items, at most ``max_items``."""
		return as_items(self.resolve(ref))[: self.max_items]

	def is_cut(self, ref: str) -> bool:
		"""True when ``ref`` comes from a list the run could not read to its end."""
		return bool((self.state.get(CUT_KEY) or {}).get((ref or "").partition(".")[0]))

	# model budget

	def charge_model_call(self) -> None:
		if self.model_calls >= self.max_model_calls:
			raise BudgetStop()
		from jarvis.agents import runner

		self.model_calls += 1
		# system context: the run row belongs to this run's person, checked at start
		frappe.db.set_value(
			"Jarvis Routine Run",
			self.run,
			{"model_calls": self.model_calls, "heartbeat_at": frappe.utils.now_datetime()},
		)
		# The count is on disk before the call, and the row's ``modified`` is the
		# reaper's sign of progress during a long think step.
		runner._commit()

	# ERP tools

	def read(self, tool: str, args: dict):
		"""Run a read tool as the run person; retry a busy database twice."""
		from jarvis.agents import runner

		for attempt in range(len(BACKOFF_S) + 1):
			envelope = runner._read(tool, args)
			if envelope.get("ok"):
				return envelope.get("data")
			if _busy(envelope) and attempt < len(BACKOFF_S):
				runner._sleep(BACKOFF_S[attempt])
				continue
			raise tool_error(envelope)

	def commit(self, index: int, entry: dict, row: dict):
		"""Make one prepared change (``entry`` of the plan) for item ``index`` as the routine
		owner, once per run lineage. Returns the tool's data, or None when an earlier run already
		committed it, or when it was refused: a call that is not what the saved step ``row``
		allows (``plan.match_saved``) or one the owner has no permission for. A refused change
		goes to the exceptions and the run notes, and an audit row records it."""
		from jarvis._session import impersonate
		from jarvis.agents import outside_text, runner
		from jarvis.agents.steps import plan

		key = f"{self.step_no}:{index}"
		if key in self.state.setdefault(COMMITTED_KEY, []):
			return None
		if outside_text.blocked(self.state, self.routine, self.run):
			# The same outside text already made a change in another run: never twice.
			self.exceptions.append(
				{
					"step_no": self.step_no,
					"item": index,
					"code": "already",
					"errors": [plain(outside_text.ALREADY)],
				}
			)
			plan.note(self.state, plain(outside_text.ALREADY))
			return None
		entry, chained, missing = plan.fill_chain(self.state, row, index, entry)
		if missing:
			# The chain stopped for this item at an earlier write: nothing more for it (1i-2).
			self.exceptions.append(
				{"step_no": self.step_no, "item": index, "code": "chain_stopped", "errors": [plain(missing)]}
			)
			plan.note(self.state, plain(missing))
			return None
		tool, args = entry.get("tool"), entry.get("args") or {}
		if problem := plan.match_saved(row, entry, chained):
			self.refuse(index, entry, _differs(self.step_no, problem))
			return None
		writer = runner._check_writer(self)
		self.run_as = writer
		for attempt in range(len(BACKOFF_S) + 1):
			self.hold_run()
			savepoint = f"routine_item_{frappe.generate_hash(length=8)}"
			frappe.db.savepoint(savepoint)
			try:
				# The tool gets a copy: a save changes what it is given (Frappe adds ``doctype``
				# to each child row), and the stored plan must stay as approved (the digest).
				with impersonate(writer):
					envelope = runner._write(tool, copy.deepcopy(args), self.run, self.provenance())
			except Exception:
				_rollback_to(savepoint)
				raise
			if envelope.get("ok") and _inner_ok(envelope):
				data = envelope.get("data")
				_mark_touched(tool, args, data)
				self.state[COMMITTED_KEY].append(key)
				made = (
					(data.get("name") if isinstance(data, dict) else None)
					if tool == "create_doc"
					else args.get("name")
				)
				plan.record_made(
					self.state,
					row,
					index,
					args.get("doctype"),
					made,
					"new" if tool == "create_doc" else "updated",
				)
				if tool == "create_doc":
					keep_draft(self.state, args.get("doctype"), made)
				outside_text.remember(self.state, self.routine, self.run)
				runner._persist_committed(self)
				# SLC-RC2 (R13): after the key is on disk, so a failed check never repeats the write.
				self.read_back(index, tool, args, data)
				return data
			if _busy(envelope) and attempt < len(BACKOFF_S):
				runner._reload_committed(self)
				if key in self.state[COMMITTED_KEY]:
					return None
				runner._sleep(BACKOFF_S[attempt])
				continue
			error = tool_error(envelope)
			if error.code == "permission_denied":
				self.skip(index, entry, _no_permission(tool, args))
				return None
			raise error

	def read_back(self, index: int, tool: str, args: dict, data) -> None:
		"""Read the record this write stored and compare what it set (``steps.readback``). What
		did not hold goes to the exceptions and the run notes. Never raises."""
		from jarvis.agents.steps import plan, readback

		for line in readback.check(self.step_no, tool, args, data):
			self.exceptions.append(
				{"step_no": self.step_no, "item": index, "code": "readback", "errors": [line]}
			)
			plan.note(self.state, line)

	def keep_found(self, index: int, row: dict, doctype: str, name: str) -> None:
		"""An upsert item that found its record and changes nothing (``use``): no write, but the
		found record is kept for the chain and the item counts as done, once per run lineage."""
		from jarvis.agents import runner
		from jarvis.agents.steps import plan

		key = f"{self.step_no}:{index}"
		if key in self.state.setdefault(COMMITTED_KEY, []):
			return
		self.hold_run()
		self.state[COMMITTED_KEY].append(key)
		plan.record_made(self.state, row, index, doctype, name, "found")
		runner._persist_committed(self)

	def provenance(self) -> str:
		"""``approval`` for a run the owner approved ("Ask me first"), else ``auto_apply``."""
		from jarvis.agents.steps import plan

		_no, snap = plan.snapshot(self.state)
		return "approval" if (snap or {}).get("ask") else "auto_apply"

	def refuse(self, index: int, entry: dict, line: str) -> None:
		"""A change that differs from its saved step: never written, logged, listed."""
		from jarvis import agent_audit
		from jarvis.agents.steps import plan

		agent_audit.record_write(
			actor=self.run_user,
			tool=entry.get("tool") or "",
			args=entry.get("args") if isinstance(entry.get("args"), dict) else {},
			result=None,
			outcome="refused",
			provenance=self.provenance(),
			provenance_name=self.run,
		)
		self.exceptions.append({"step_no": self.step_no, "item": index, "code": "differs", "errors": [line]})
		plan.note(self.state, line)

	def skip(self, index: int, entry: dict, line: str) -> None:
		"""A change the owner may not make: not written, one plain line in the run result."""
		from jarvis.agents.steps import plan

		self.exceptions.append(
			{"step_no": self.step_no, "item": index, "code": "permission_denied", "errors": [line]}
		)
		plan.note(self.state, line)

	def hold_run(self) -> None:
		"""Lock the run row and require that it is still ``running`` and still this
		job's (``job_token`` set when the job claimed it). Called before every write: the
		lock is held until the write and its committed key are on disk, so the reaper or
		a stop cannot end the run between this check and the write. Raises ``RunLost``."""
		# system context: the run row of this job, checked at start
		row = frappe.db.get_value(
			"Jarvis Routine Run", self.run, ["status", "job_token"], as_dict=True, for_update=True
		)
		if not row or row.status != "running" or row.job_token != self.job_token:
			raise RunLost()


def keep_draft(state: dict, doctype, name) -> None:
	"""Keep a record this run created when it is a draft of a type that can be submitted: the
	owner reviews and submits it (STEP-3, M-122). Stored with the committed key, in one commit."""
	if not isinstance(doctype, str) or not isinstance(name, str) or not name:
		return
	if not frappe.get_meta(doctype).is_submittable:
		return  # a Customer or an Item is live at once: nothing to submit
	drafts = state.setdefault(DRAFTS_KEY, [])
	if not any(d.get("doctype") == doctype and d.get("name") == name for d in drafts):
		draft = {"doctype": doctype, "name": name}
		# The record's creation time goes with it: a name that is reused later by another
		# record is not this draft (``draft_submit``). Not known: stored without it.
		if creation := _creation_of(doctype, name):
			draft["creation"] = creation
		drafts.append(draft)


def _creation_of(doctype: str, name: str) -> str | None:
	"""The ``creation`` time of a record, as text; None when it cannot be read."""
	# system context: the record this run just made, read by its name
	value = frappe.db.get_value(doctype, name, "creation")
	return str(value) if value else None


def _differs(step_no: int, problem: str) -> str:
	return plain(f"Step {step_no}: a change was refused because {problem}.")


def _no_permission(tool: str, args: dict) -> str:
	doctype, name = args.get("doctype") or "", args.get("name") or ""
	if tool == "create_doc":
		return plain(f"You may not create {a_type(doctype)}, so it was not created.")
	if tool == "send_email":
		return plain(f"You may not send email about {doctype} {name}, so it was not sent.")
	return plain(f"You may not change {doctype} {name}, so it was not changed.")


def _mark_touched(tool: str, args: dict, data) -> None:
	"""Mark the records a committed write changed, so their document events do not
	start routines again (``triggers.mark_touched``)."""
	from jarvis.agents import triggers

	data = data if isinstance(data, dict) else {}
	doctype = args.get("doctype")
	names = [args.get("name"), data.get("name") if tool == "create_doc" else None]
	for name in names:
		if doctype and isinstance(name, str) and name:
			triggers.mark_touched(doctype, name)
	if tool == "send_email" and data.get("communication_name"):
		triggers.mark_touched("Communication", data["communication_name"])


def as_items(value) -> list:
	if value is None:
		return []
	if isinstance(value, list):
		return value
	return [value]


# A missing field, in the shapes Frappe and ERPNext word it: field labels and nothing else, so the
# sentence cannot carry a name, an amount or a login. ERPNext throws "Please enter Delivery Date" as
# a plain ``ValidationError`` (kind not_fixable), so the SHAPE of the sentence decides, not the kind.
# Frappe's ``MandatoryError`` reads "[Sales Order, new-sales-order-ab12]: delivery_date" (a new,
# unsaved record: its name is made up).
_MANDATORY = re.compile(
	r"^(?:(?:Error: )?(?:Please enter [A-Za-z][A-Za-z ,_()-]{0,80}|Value missing for:? [A-Za-z][A-Za-z :,_()-]{0,80})"
	r"|[A-Za-z][A-Za-z _()-]{0,80} is (?:mandatory|required)"
	r"|\[[A-Za-z ]{1,60}, new-[a-z0-9-]{1,80}\]: [a-z_][a-z0-9_, ]{0,160})\.?$"
)


def _mandatory_field(said: str) -> bool:
	"""True when ``said`` only asks for a missing field (its shape, see ``_MANDATORY``)."""
	return bool(said) and bool(_MANDATORY.match(said))


def tool_error(envelope: dict) -> StepError:
	error = envelope.get("error") if isinstance(envelope.get("error"), dict) else {}
	data = envelope.get("data")
	if not error and isinstance(data, dict) and isinstance(data.get("error"), dict):
		error = data["error"]  # a tool that answers its own {ok: false}
	code = _TOOL_CODES.get(error.get("code"), "step_failed")
	# BASE-3: the person reads the fixed words of the kind, never the ERP's own text (it can name
	# a customer, an amount or a login); the text stays on the error for the Error Log. ONE
	# exception: a mandatory-field request the person can fix ("Please enter Delivery Date")
	# keeps the ERP's sentence, because the field it names is the next step and the fixed words
	# cannot name it. Every other validation sentence (a credit limit, a closed period) is fixed
	# words: ``InvalidArgumentError`` is the code of EVERY ``frappe.ValidationError``.
	said = plain(error.get("message") or "")
	fixable = code == "invalid_input" and _mandatory_field(said)
	failure = StepError(code, said if fixable else error_words.for_code(code))
	failure.detail = said
	return failure


def summary(value) -> str:
	"""A one-line summary of an input or output for the run log."""
	if value is None:
		return ""
	if isinstance(value, list):
		return f"{len(value)} item" + ("" if len(value) == 1 else "s")
	if isinstance(value, dict):
		return plain(", ".join(f"{k}: {v}" for k, v in list(value.items())[:4]))
	return plain(value)


def dumps(value) -> str:
	return json.dumps(value, default=str, separators=(",", ":"))


def _busy(envelope: dict) -> bool:
	error = envelope.get("error") if isinstance(envelope.get("error"), dict) else {}
	return error.get("kind") == "retry_later" or error.get("code") == "RetryLaterError"


def _inner_ok(envelope: dict) -> bool:
	data = envelope.get("data")
	return not (isinstance(data, dict) and data.get("ok") is False)


def _rollback_to(savepoint: str) -> None:
	try:
		frappe.db.rollback(save_point=savepoint)
	except Exception:
		# The savepoint is gone when the database already rolled the transaction back.
		frappe.db.rollback()
