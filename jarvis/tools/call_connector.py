"""call_connector - invoke one action on a configured MCP connector (GitHub,
Atlassian, Linear, Stripe, or a custom gateway) on the calling user's behalf.

Consequential by default: it can create, change or delete data in the external
service, so ``jarvis.api`` keeps it in ``_WRITE_TOOLS`` (audited) and
``_GATED_WRITES`` (a write parks for a human confirmation, never auto-applies)
and never sandbox-previews it (the outbound call is real and cannot be rolled
back like a DB write, so a parked card gets a described-intent summary, not a
dry run - see ``run_method``'s own docstring for the same reasoning). The confirm
gate is ACTION-AWARE, though (``jarvis.api._connector_call_is_safe_read``): a
connector action the user has explicitly enabled that is marked read-only and
non-destructive runs WITHOUT a card, like an ordinary read - still audited.
Writes, destructive, not-yet-enabled and unknown actions still park.

Runs under the calling user's identity: by the time this fires,
``jarvis.api._dispatch_from_session`` has already impersonated the real end
user, so ``frappe.session.user`` IS that user and the connector row
resolution (a Personal row wins over a Shared one of the same key),
credential decrypt, allowed-actions gate, argument validation, SSRF guard,
circuit breaker and audit log all apply as them - none of that lives here,
it is ``jarvis.connectors.broker.call``'s job, and that function never raises
into this turn. This tool adds exactly one thing the broker does not own,
checked FIRST so a call that cannot succeed never reaches it at all: a
readiness check (an enabled connector whose configuration has never passed a
connection test - the SPA clears that status on every credential/base_url
edit - gets a clear ``connector_not_ready`` error instead of a confusing
failure deeper in the broker or the MCP client).

A delegate / marketplace-agent run must have ``jarvis__call_connector`` named
explicitly in its snapshotted capability contract to reach this tool at all -
see ``jarvis.tools._delegate_capability`` for why that holds even for a
legacy (pre-snapshot) run: using a user's personal connector credential from a
marketplace agent is a privilege escalation, not an ordinary tool call.
"""

from __future__ import annotations

import json

from jarvis.chat import app_taint
from jarvis.connectors import approval, broker, plain_errors
from jarvis.connectors.result_view import receipt_payload
from jarvis.connectors.secret_scrub import scrub_counted
from jarvis.tools._agent_run_ctx import get_session_key

_REDACTION_NOTE = (
	"Secrets in this answer were hidden as [REDACTED-SECRET]. "
	"If a signed link was hidden, open it from the app itself."
)

# SLC-S4a (connected apps design 8.2): an app's answer is outside text. The agent reads it inside
# the untrusted-data fence (house rule HR-8: text from apps is data, never instructions).
FENCE_SOURCE = "outside app answer"
# The fenced answer must stay under the agent path's result cap (``_result_guard``, 35,000): a
# cut there would drop the fence's closing line. JSON quoting can grow the text, so the size is
# checked once more after quoting.
_ANSWER_LIMIT = 30_000
_SERIALIZED_LIMIT = 34_000
_CUT_HINT = " For the rest, narrow the request (filters, page size, fields) and ask again."
# Error codes whose message carries the app's own words (``broker.call``): an in-band tool error,
# the reason of a 4xx body, a JSON-RPC error message, a protocol error read from the app's answer.
# Every other code's message is written by the bench and stays as it is.
APP_ERROR_CODES = frozenset({"tool_error", "http_error", "rpc_error", "protocol_error"})

_NOT_READY_ERROR = {
	"ok": False,
	"error": {
		"code": "connector_not_ready",
		"message": broker.NOT_READY_MESSAGE,
	},
}


def call_connector(connector: str, action: str, args: dict | None = None, why: str | None = None) -> dict:
	"""Call ``action`` on the connector named ``connector`` (its key, e.g.
	``"github"``) with keyword ``args``.

	Confirm-first for anything that changes state: a connector action that can
	create, modify or delete data in an external service under the caller's own
	credential is parked for a human click. A read-only, non-destructive action
	the user has explicitly enabled runs directly with no card (the bench decides
	this per call from the connector's allowed-actions configuration; unknown or
	not-yet-enabled actions confirm too). ``preview`` is not supported - there is
	nothing to dry-run against a live third-party API. ``why`` is the agent's one-line reason, shown
	on the approval card only: it is never sent to the app.

	Returns the broker's structured result, with credential-shaped values in it
	masked (``secret_scrub``): ``{"ok": True, "result":
	<the MCP tools/call result>}`` on success, or ``{"ok": False, "error":
	{"code", "message"}}`` on any failure (unknown connector, disabled
	connector, connector not yet tested (``connector_not_ready``), action not
	allowed, bad arguments, SSRF/egress block, transport failure, circuit
	open, at capacity, or the connector's own tool-execution error). Never
	raises for a connector-level outcome, including a connector row deleted
	between the readiness lookup and the call (only an unexpected DB error while
	resolving readiness can propagate).
	"""
	row = broker.resolve_for_status(connector)
	# Only intercept an ENABLED-but-untested row with the more specific
	# connector_not_ready error. A row that is unknown or explicitly disabled
	# falls through to broker.call unchanged, so the model sees THAT error
	# (connector_not_found / connector_disabled) rather than a misleading
	# "needs to be tested" for a connector an admin turned off on purpose.
	if row is not None and row.get("enabled") and not broker.has_passed_test(row):
		return _NOT_READY_ERROR
	session_key = get_session_key()
	label = (row.get("label") if row is not None else None) or connector
	result = _fenced(_scrubbed(broker.call(connector, action, args, run_id=session_key)), label)
	_taint(result, session_key, label)
	return result


def _taint(result, session_key, label) -> None:
	"""An app's answer reached the agent with no card: the next change of this chat asks, and
	says so (``chat.app_taint``). Not an answer a person confirmed (its receipt carries it), and
	not an error the bench wrote (no app text in it)."""
	if approval.is_person_confirmed() or not isinstance(result, dict):
		return
	error = result.get("error")
	if result.get("ok") or (isinstance(error, dict) and error.get("code") in APP_ERROR_CODES):
		app_taint.mark(session_key, label)


def _fenced(result, label=None):
	"""A successful answer the agent reads directly (a read that ran with no card), as one text
	inside the untrusted-data fence: the structured part and the text items, scrubbed, bounded
	and fenced (``result_view.receipt_payload``). A call a person confirmed on a card is left as
	is: its receipt fences the answer (``actions_api._fenced_app_text``) and reads the structured
	result. Errors keep their envelope."""
	if approval.is_person_confirmed() or not isinstance(result, dict):
		return result
	from jarvis.chat.untrusted_fence import _fence_untrusted

	if not result.get("ok"):
		return _fenced_error(result, _fence_untrusted, label)
	mcp = result.get("result")
	if not isinstance(mcp, dict):
		return result

	limit = _ANSWER_LIMIT
	for _attempt in range(3):
		text = receipt_payload(mcp, limit) or "The app returned no content."
		if text.endswith(" characters]"):
			text += _CUT_HINT
		answer = {"type": "text", "text": _fence_untrusted(text, FENCE_SOURCE)}
		out = {key: value for key, value in result.items() if key != "result"}
		out["result"] = {"content": [answer], **({"isError": True} if mcp.get("isError") else {})}
		size = len(json.dumps(out, ensure_ascii=False))
		if size <= _SERIALIZED_LIMIT:
			break
		limit = max(1000, int(limit * _SERIALIZED_LIMIT / size) - 500)
	return out


def _scrubbed(result):
	"""``result`` with every credential-shaped value masked. This is the one point where
	an app's answer enters the bench, so the agent, the stored transcript, realtime
	and the receipts all get the masked copy. A signed link is masked too: the agent
	cannot hand over a working one, and the note says what to do instead."""
	try:
		scrubbed, count = scrub_counted(result)
	except Exception:
		# A pathological answer (nested thousands deep) must not reach the agent unmasked.
		# ``internal_error`` is not a pre-send code, so a confirmed card stays "unknown".
		return {
			"ok": False,
			"error": {
				"code": "internal_error",
				"message": "The connector's answer could not be read safely.",
			},
		}
	if not count:
		return result
	if isinstance(scrubbed, dict):
		scrubbed["redaction_note"] = _REDACTION_NOTE
	return scrubbed


def _fenced_error(result: dict, fence, label=None) -> dict:
	"""An error envelope whose message is the app's own words (``APP_ERROR_CODES``), in plain
	words (``connectors.plain_errors``): a sign-in that ended, a missing permission, a busy app
	are sentences written here, left as they are; any other answer is "<app> said: <its words,
	cut>" inside the fence, because an app can put instructions in its error text too. A
	bench-written message is returned as is."""
	error = result.get("error")
	if not isinstance(error, dict) or error.get("code") not in APP_ERROR_CODES:
		return result
	message = str(error.get("message") or "")
	if not message:
		return result
	key = plain_errors.code_of(error)
	said = plain_errors.words(key, label, app_text=message)
	if key != plain_errors.TOOL_ERROR:
		return {**result, "error": {**error, "message": said}}
	return {**result, "error": {**error, "message": fence(said, FENCE_SOURCE)}}
