"""Step handlers of routines and the context the runner hands each one.

A handler is ``fn(ctx: StepContext, params: dict) -> output``. It runs under the
run person's identity (the runner opens ``impersonate``), reads earlier outputs
through ``ctx``, calls ERP tools only through ``ctx.read`` and ``ctx.commit`` (never
direct DocType writes) and raises ``StepError`` with one plain sentence when it cannot
finish. ``ctx.commit`` is the only way a step writes: it checks the approval, skips an
item a run of this lineage already committed (``__committed__`` keys), and records the
key in the same transaction as the write.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import frappe

# Keys of a run's state_json that are not step outputs.
STEPS_KEY = "__steps__"
COMMITTED_KEY = "__committed__"
APPROVER_KEY = "__approved_by__"
ORIGIN_KEY = "__origin__"
LIMITS_KEY = "__limits__"
META_KEYS = (STEPS_KEY, COMMITTED_KEY, APPROVER_KEY, ORIGIN_KEY, LIMITS_KEY)
CONTEXT = "context"
# Waits before the second and third try of an ERP step that met a busy database.
BACKOFF_S = (5, 30)
MAX_MESSAGE = 200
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


class GateParked(Exception):
	"""The gate created an approval request; the run waits for it."""

	def __init__(self, request: str):
		super().__init__(request)
		self.request = request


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

	# reading earlier outputs

	def resolve(self, ref: str):
		"""The output ``out`` or the key ``out.key`` of it."""
		head, _, key = (ref or "").partition(".")
		value = self.state.get(head)
		if key:
			return value.get(key) if isinstance(value, dict) else None
		return value

	def items(self, ref: str) -> list:
		"""The output as a list of items, at most ``max_items``."""
		return as_items(self.resolve(ref))[: self.max_items]

	# model budget

	def charge_model_call(self) -> None:
		if self.model_calls >= self.max_model_calls:
			raise BudgetStop()
		from jarvis.agents import runner

		self.model_calls += 1
		# system context: the run row belongs to this run's person, checked at start
		frappe.db.set_value("Jarvis Routine Run", self.run, "model_calls", self.model_calls)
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

	def commit(self, index: int, tool: str, args: dict):
		"""Run a write tool for item ``index`` as the approver, once per run lineage.
		Returns the tool's data, or None when an earlier run already committed it."""
		from jarvis._session import impersonate
		from jarvis.agents import runner

		key = f"{self.step_no}:{index}"
		if key in self.state.setdefault(COMMITTED_KEY, []):
			return None
		approver = runner._check_approver(self)
		self.run_as = approver
		for attempt in range(len(BACKOFF_S) + 1):
			savepoint = f"routine_item_{frappe.generate_hash(length=8)}"
			frappe.db.savepoint(savepoint)
			try:
				with impersonate(approver):
					envelope = runner._write(tool, args, self.run)
			except Exception:
				_rollback_to(savepoint)
				raise
			if envelope.get("ok") and _inner_ok(envelope):
				self.state[COMMITTED_KEY].append(key)
				runner._persist_committed(self)
				return envelope.get("data")
			if _busy(envelope) and attempt < len(BACKOFF_S):
				runner._reload_committed(self)
				if key in self.state[COMMITTED_KEY]:
					return None
				runner._sleep(BACKOFF_S[attempt])
				continue
			raise tool_error(envelope)


def as_items(value) -> list:
	if value is None:
		return []
	if isinstance(value, list):
		return value
	return [value]


def tool_error(envelope: dict) -> StepError:
	error = envelope.get("error") if isinstance(envelope.get("error"), dict) else {}
	data = envelope.get("data")
	if not error and isinstance(data, dict) and isinstance(data.get("error"), dict):
		error = data["error"]  # a tool that answers its own {ok: false}
	code = _TOOL_CODES.get(error.get("code"), "step_failed")
	return StepError(code, error.get("message") or "The ERP refused this step.")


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
