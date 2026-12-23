"""BASE-3 moment 4: one fixed sentence per kind of failure, for the run report and Telegram.

A person never reads an exception, a class name or an app's own text. A failure has a KIND
(``denied``, ``not_found``, ``invalid``, ``limit``, ``unavailable``, ``failed``) and each kind has
ONE sentence that ends with a next step. The sentences hold safe slots only: a record type or an
app label the site itself wrote, never text a model, an app or an exception made.

Three maps feed it, none of them new: the step error codes (``steps.StepError.code``, and the
codes of a run's exceptions), the broker's own codes (``connectors.plain_errors``) and the
exception classes frappe raises (``kind_of_exception``). ``_failure_kind`` answers a different
question (may the model retry a write) and is left as it is.

Pure functions, no database. The words are translated at the call.
"""

from __future__ import annotations

import frappe
from frappe import _

DENIED = "denied"
NOT_FOUND = "not_found"
INVALID = "invalid"
LIMIT = "limit"
UNAVAILABLE = "unavailable"
FAILED = "failed"
KINDS = (DENIED, NOT_FOUND, INVALID, LIMIT, UNAVAILABLE, FAILED)

# The sentence of each kind; ``{0}`` is the slot (``SLOT_OF`` says the word when nothing is known). The "failed"
# sentence is the runner's own fallback (``runner.INTERNAL``) and has no slot.
WORDS = {
	DENIED: "You do not have access to {0}. Ask your admin for access.",
	NOT_FOUND: "I could not find {0}. Check the name, then run it again.",
	INVALID: "{0} is missing a value, or has one that does not fit. Check the step in the routine, then run it again.",
	LIMIT: "I hit a limit on {0}. Try again later, or ask for less.",
	UNAVAILABLE: "{0} is busy or not reachable right now. Try again in a few minutes.",
	FAILED: "This step stopped with an error. An administrator can read the Error Log.",
}
SLOT_OF = {
	DENIED: "what this step needs",
	NOT_FOUND: "that record",
	INVALID: "A record",
	LIMIT: "this step",
	UNAVAILABLE: "The site",
	FAILED: "",
}

# A step's own code (``StepError``) and a run exception's code, by kind. A code that is not here
# reads as ``failed`` (``kind_of_code``): add the new code here, a test fails until it is.
CODE_KIND = {
	# who may do it
	"not_owner": DENIED,
	"access_lost": DENIED,
	"not_approved": DENIED,
	"model_not_allowed": DENIED,
	"permission_denied": DENIED,
	"app_not_on_agent": DENIED,
	"action_not_on_agent": DENIED,
	"not_a_read_action": DENIED,
	"action_not_in_routine": DENIED,
	"action_needs_change_level": DENIED,
	"action_needs_web": DENIED,
	"action_denied": DENIED,
	"connector_disabled": DENIED,
	"not_connected": DENIED,
	"connector_not_ready": DENIED,
	"sign_in_ended": DENIED,
	"account_changed": DENIED,  # the app account is not the one the step was set up with (app_act)
	"agent_refused": DENIED,  # the other agent would not take it (agent_ask, agent_task)
	"scope": DENIED,
	"google_project": DENIED,
	# a record or a place that is not there
	"no_list": NOT_FOUND,
	"unreadable": NOT_FOUND,
	"action_unknown": NOT_FOUND,
	"not_prepared": NOT_FOUND,
	"no_file": NOT_FOUND,  # W76: the file read step (files.py)
	"no_record": NOT_FOUND,
	# what was given does not fit
	"invalid_input": INVALID,
	"invalid_arguments": INVALID,
	"differs": INVALID,
	"changed": INVALID,
	"precheck": INVALID,
	"readback": INVALID,
	"test_run": INVALID,
	"bad_type": INVALID,  # W76: the file read step
	"locked": INVALID,
	"no_text": INVALID,
	"outside_named": INVALID,
	"no_fields": INVALID,  # W76: the app read step
	# too much, or used up
	"too_much_data": LIMIT,
	"too_many": LIMIT,
	"too_big": LIMIT,
	"budget_used": LIMIT,
	# not reachable now
	"model_failed": UNAVAILABLE,
	"busy": UNAVAILABLE,
	"circuit_open": UNAVAILABLE,
	"at_capacity": UNAVAILABLE,
	"rate_limited": UNAVAILABLE,
	"tool_error": UNAVAILABLE,
	"rpc_error": UNAVAILABLE,
	"protocol_error": UNAVAILABLE,
	"run_ended": UNAVAILABLE,
	# the ERP tool envelope's codes as run step codes (``steps._TOOL_CODES``), and the codes an
	# agent's model reads (``chat.agent_errors.CODES``)
	"too_slow": LIMIT,
	"too_large": LIMIT,
	"email_not_set_up": UNAVAILABLE,
	"write_refused": DENIED,
	"not_allowed": DENIED,
	"switched_off": DENIED,
	"invalid_request": INVALID,
	"try_again": UNAVAILABLE,
	"step_failed": FAILED,
	# stopped on its own account, or a code that is for the log
	"already": FAILED,
	"duplicate": FAILED,  # C2 (run_checks): a second create of the same record in one run
	"chain_stopped": FAILED,
	"skipped": FAILED,
	"internal": FAILED,
	"internal_error": FAILED,  # app_act: a connector call that raised
	"bad_answer": FAILED,  # agent_task: the answer was not usable
	# a kind is its own code (the step row of an unexpected exception carries it)
	**{kind: kind for kind in KINDS},
}

# Codes whose kind's sentence would send the person the wrong way: their own sentence.
CODE_WORDS = {
	"email_not_set_up": "No email was sent: this site has no email account to send from. Ask your admin to add one, then run it again.",
}


def kind_of_code(code) -> str:
	"""The kind of a step or exception code; ``failed`` for a code nobody mapped."""
	return CODE_KIND.get(str(code or ""), FAILED)


def kind_of_exception(exc: BaseException) -> str:
	"""The kind of an exception a step did not expect. ``denied`` and ``not_found`` are frappe's
	own classes; ``invalid`` is only what ``_failure_kind`` says the request itself can fix (a bare
	``ValidationError`` is also a credit limit or a closed period, so it is ``failed``);
	``unavailable`` is a busy site. A class this does not know is ``failed``."""
	from jarvis import _failure_kind

	if isinstance(exc, frappe.PermissionError):
		return DENIED
	if isinstance(exc, frappe.DoesNotExistError):
		return NOT_FOUND
	if isinstance(exc, _failure_kind.NARROWABLE_CLASSES):
		return LIMIT
	if isinstance(exc, (*_failure_kind.RETRY_LATER_CLASSES, frappe.exceptions.TimestampMismatchError)):
		return UNAVAILABLE
	if isinstance(exc, _failure_kind.FIXABLE_CLASSES):
		return INVALID
	return FAILED


def sentence(kind: str, what: str | None = None) -> str:
	"""The fixed sentence of ``kind``. ``what`` (a record type or an app label the site wrote) fills
	the slot; none gives the kind's own generic word. An unknown kind reads as ``failed``."""
	kind = kind if kind in WORDS else FAILED
	if kind == FAILED:
		return _(WORDS[FAILED])
	slot = " ".join(str(what or "").split())[:60] or SLOT_OF[kind]
	return _(WORDS[kind]).format(slot)


def for_code(code, what: str | None = None) -> str:
	"""The fixed sentence for a step or exception code."""
	if str(code or "") in CODE_WORDS:
		return _(CODE_WORDS[code])
	return sentence(kind_of_code(code), what)


def for_exception(exc: BaseException, what: str | None = None) -> tuple[str, str]:
	"""``(kind, sentence)`` for an exception a step did not expect."""
	kind = kind_of_exception(exc)
	return kind, sentence(kind, what)
