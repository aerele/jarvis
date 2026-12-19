"""Connector broker - the orchestrator the connector tools call.

The agent container hands the bench a (connector_key, action, args) triple over
``call_tool``; by the time this runs, ``jarvis.api._dispatch_from_session`` has
already ``impersonate``-d the real end user, so ``frappe.session.user`` IS that
user. Note that ``frappe.get_all`` ignores permissions and ``frappe.get_doc``
does not check them on load, so tenant isolation here rests on the EXPLICIT
``owner``/``scope`` filters in :func:`_resolve_row`, not on row permissions.
This module:

  1. Resolves the ``Jarvis Connector`` row for the user (a PERSONAL row wins over
     a SHARED one of the same key), honouring ``enabled``.
  2. Reads the encrypted credential.
  3. Gates the action against the row's ``Jarvis Connector Action`` children
     (deny unknown; allow only when ``allowed`` is set; else deny).
  4. Validates the arguments against the tool's cached ``inputSchema``.
  5. Runs the outbound MCP call under a per-connector circuit breaker and a
     per-(tenant, connector) concurrency cap, through the SSRF-guarded, IP-pinned
     client with a hard sub-30s time budget.
  6. Writes a ``Jarvis Connector Log`` audit row (args summary truncated +
     redacted) and returns a structured ``{ok: False, error: {code, message}}``
     on ANY failure - it never raises into the chat turn.

``tools_cache`` CONTRACT (written by the P3 ``test_connector`` SPA path, read by
step 4): a JSON object ``{"tools": [ {"name", "description", "inputSchema",
"annotations"?}, ... ]}``. A bare JSON array of the same tool objects is also
accepted defensively. ``inputSchema`` is the tool's MCP JSON Schema.

This and ``jarvis.connectors.refresh`` (the background tool-cache refresher this
module calls on every outcome) are the modules under ``jarvis.connectors`` that
import frappe.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from contextlib import contextmanager
from typing import TYPE_CHECKING

import frappe

from jarvis.connectors import (
	approval,
	catalog,
	mcp_client,
	mcp_oauth_store,
	mcp_wire,
	oauth,
	policy,
	refresh,
	scope_access,
	ssrf,
)
from jarvis.connectors.limits import AtCapacityError, CircuitBreaker, ConcurrencyCap
from jarvis.connectors.result_view import scrubbed_window
from jarvis.connectors.secret_scrub import is_secret_key
from jarvis.jarvis.doctype.jarvis_connector_log.jarvis_connector_log import log_call

if TYPE_CHECKING:
	from jarvis.connectors.fleet_proxy import FleetCredential

CONNECTOR_DOCTYPE = "Jarvis Connector"
SETTINGS_DOCTYPE = "Jarvis Settings"

# Time budget for one outbound MCP session - kept strictly under the plugin's 30s
# AbortController so the agent never sees a transport timeout it would classify
# differently from a clean ``{ok: false}`` tool error (see MCP_CONNECTORS_PLAN.md).
CONNECT_TIMEOUT_S = 5.0
TOTAL_TIMEOUT_S = 20.0

# An OAuth row may have to REFRESH its token before the call, and that refresh is
# outbound time too. The arithmetic that keeps the plugin's 30s abort safe:
#
#   refresh (<= REFRESH_BUDGET_S wall-clock: DNS, connect and header wait are
#   clamped to one deadline in ssrf.open_pinned_request, and the body is read one
#   syscall at a time with the socket re-armed to the remaining budget, see
#   mcp_oauth.transport._read_capped)  +  call (TOTAL_TIMEOUT_S - refresh
#   elapsed, floored at MIN_CALL_TIMEOUT_S)  =  20s while the refresh stays in
#   budget, never past REFRESH_BUDGET_S + MIN_CALL_TIMEOUT_S + TOTAL_TIMEOUT_S
#   - REFRESH_BUDGET_S = 25s.
#
# The MCP call's OWN body loop (mcp_client) now reads the same way - one syscall
# per iteration with the socket re-armed to the remaining budget before each read
# (see mcp_client._read_capped / _iter_body) - so a byte-dripping server cannot
# loop recvs past the deadline there either, and this arithmetic holds for both.
#
# The floor is what keeps a refresh that spends its whole budget from leaving the
# call a guaranteed instant timeout. An API-key row spends none of this and keeps
# the full 20s.
REFRESH_BUDGET_S = 10.0
MIN_CALL_TIMEOUT_S = 5.0

# A 401 rechecks the sign-in AFTER the concurrency slot is released, in what is
# left of the same 25s ceiling, so a chat turn still ends before the plugin's 30s
# abort. A call that used the whole ceiling skips the refresh; the next call, or
# the token's expiry, checks the sign-in instead.
CALL_CEILING_S = TOTAL_TIMEOUT_S + MIN_CALL_TIMEOUT_S

# Circuit breaker + concurrency tunables.
CB_THRESHOLD = 5
CB_WINDOW_S = 60
CB_OPEN_S = 30
CC_LIMIT = 4
CC_TTL_S = int(TOTAL_TIMEOUT_S) + 20  # comfortably longer than one call

NOT_READY_MESSAGE = "This connector needs to be tested in Settings before it can be used."
# The user's sign-in did not grant a scope this action needs (scope_access).
SCOPE_NOT_GRANTED_MESSAGE = (
	"Your sign-in to this app does not allow this action. Sign in again in Settings > "
	"Connectors and allow it on the provider's page."
)
# The app wants a person to approve this exact call (Gmail: every send / reply /
# forward). Only a card the person confirmed can give that approval
# (``jarvis.connectors.approval``); nothing ran.
CONFIRMATION_REQUIRED_CODE = "confirmation_required"
# A call nobody confirmed (a read that runs without a card): the same call made
# again parks a card instead (``approval_requested``), and its Confirm approves it.
CONFIRMATION_REQUIRED_MESSAGE = (
	"This app needs the user to approve this call before it runs. Call call_connector again "
	"with exactly the same connector, action and args: the user gets a confirmation card, and "
	"confirming it approves the call. Nothing was read, sent or changed yet."
)
# A confirmed call the app still would not run: it asked for more than a plain
# approval, which Jarvis does not answer on the person's behalf.
CONFIRMATION_UNANSWERED_MESSAGE = (
	"This app asked for an approval Jarvis cannot give on the user's behalf, so it did not run "
	"the call. Nothing was sent or changed."
)
#: How long a call that needed approval keeps parking a card when made again.
APPROVAL_REQUEST_TTL_S = 600
_APPROVAL_KEY = "jarvis:connector_needs_approval:"
# The in-band refusal Google's Workspace servers return to a client that did not
# declare elicitation. Kept as a fallback should one still arrive.
_CONFIRMATION_REQUIRED_MARKER = "CONFIRMATION_REQUIRED"

_ARGS_SUMMARY_MAX = 2000
_ARG_STRING_MAX = 200
_MESSAGE_MAX = 1000

# The Connector Log masks by key name deny-by-default: ``secret_scrub.is_secret_key``
# (whole words) OR any of these fragments in the name with separators and case removed,
# so ``clientsecret``, ``xapikeyheader`` and ``authToken2`` are masked too. The audit
# showed ids being masked by a bare ``key``; only these names (separators removed) are
# exempt, and values are scrubbed whatever the key.
_LOG_SECRET_FRAGMENTS = (
	"token",
	"secret",
	"passw",
	"credential",
	"authoriz",
	"bearer",
	"apikey",
	"privatekey",
	"accesskey",
	"signingkey",
	"encryptionkey",
)
_LOG_HARMLESS_KEYS = frozenset(
	{"key", "issuekey", "projectkey", "teamkey", "idempotencykey", "pagetoken", "nextpagetoken", "cursor"}
)


# --------------------------------------------------------------------------- #
# structured error
# --------------------------------------------------------------------------- #
class _BrokerError(Exception):
	"""Carries a stable ``code`` + human ``message`` for the ``{ok: False}``
	envelope. Codes are part of the tool contract the plugin relays to the
	model, so keep them stable."""

	def __init__(self, code: str, message: str):
		super().__init__(message)
		self.code = code
		self.message = message

	def as_dict(self) -> dict:
		return {"ok": False, "error": {"code": self.code, "message": self.message}}


class _SignInRejected(_BrokerError):
	"""The connector answered 401. ``auth_error`` is its challenge's ``error``."""

	def __init__(self, code: str, message: str, auth_error: str):
		super().__init__(code, message)
		self.auth_error = auth_error


# --------------------------------------------------------------------------- #
# egress policy hook - operator allow/deny for connector hosts
# --------------------------------------------------------------------------- #
#: An optional in-process override for tests / bespoke wiring: set
#: ``broker.egress_hook = fn`` (``fn(host: str) -> bool``). When ``None`` (the
#: default) the policy is read from ``Jarvis Settings.connector_egress_rules``.
egress_hook: Callable[[str], bool] | None = None


def _egress_allowed(host: str) -> bool:
	"""Consult the operator's egress policy for ``host`` before any outbound
	connection. An empty/unset policy allows the host (allow-all is the design
	default; the SSRF guard still blocks private/metadata addresses regardless),
	but a READ ERROR now fails CLOSED rather than open: we cannot tell an
	unconfigured (allow-all) field from a configured allow/deny list when the read
	itself fails, and a configured egress policy must never be silently bypassed by
	a transient error. A hard read error here also means the DB is unreachable, so
	the surrounding broker call (row resolution, credential decrypt) is failing
	anyway - denying egress is the safe outcome, not a regression.

	POLICY GRAMMAR (``Jarvis Settings.connector_egress_rules``, one rule per line;
	blank lines and ``#`` comments ignored). A rule is a name (also matching its
	subdomains), an ASCII glob, an IP or a CIDR range; hosts and rules share one
	normal form (the full grammar is in ``jarvis.connectors.egress``). A line
	beginning with ``!`` is a DENY rule, otherwise it is an ALLOW rule:

	  * any DENY rule matching the host        -> deny
	  * ALLOW rules exist but none match       -> deny (allow-list mode)
	  * no ALLOW rules (deny-list or empty)    -> allow

	NOTE: this grammar is the broker's interpretation of the free-text field; the
	admin/data-model layer owns the field and should confirm it (open question in
	the P1 report)."""
	if egress_hook is not None:
		try:
			return bool(egress_hook(host))
		except Exception:
			# Fail CLOSED for consistency with the settings-read path below: an egress
			# hook that errors must not be read as "allow".
			frappe.logger("jarvis.connectors").warning("connector egress hook failed", exc_info=True)
			return False
	try:
		raw = frappe.db.get_single_value(SETTINGS_DOCTYPE, "connector_egress_rules")
	except Exception:
		frappe.logger("jarvis.connectors").warning("connector egress rules read failed", exc_info=True)
		return False
	return policy.egress_match(host, raw)


def _egress_address_allowed(address: str) -> bool:
	"""Same policy, applied to a RESOLVED address: only deny rules that name an IP
	count (see ``policy.egress_address_match``). Fails closed on a read error, like
	``_egress_allowed``. An ``egress_hook`` override is host-level only, so it is
	not consulted here."""
	if egress_hook is not None:
		return True
	try:
		raw = frappe.db.get_single_value(SETTINGS_DOCTYPE, "connector_egress_rules")
	except Exception:
		frappe.logger("jarvis.connectors").warning("connector egress rules read failed", exc_info=True)
		return False
	return policy.egress_address_match(address, raw)


# ``ssrf`` looks this up on the hook it is given, so the one-argument hook
# signature stays unchanged for every caller.
_egress_allowed.address_allowed = _egress_address_allowed


# --------------------------------------------------------------------------- #
# row resolution + credential
# --------------------------------------------------------------------------- #
def _load_row(name: str):
	"""Load a resolved row by name, treating a row deleted between the name lookup
	and this load as "not found" (``None``) - the same outcome an empty lookup
	takes. Any OTHER exception (a DB outage is not "not found") propagates."""
	try:
		return frappe.get_doc(CONNECTOR_DOCTYPE, name)
	except frappe.DoesNotExistError:
		return None


def _resolve_row(connector_key: str):
	"""Personal row (owned by the current user) wins over a shared row of the
	same key. The ``owner``/``scope`` filters ARE the tenant isolation: neither
	``frappe.get_all`` (ignores permissions) nor ``frappe.get_doc`` (no check on
	load) enforces it for us, so the filters must stay explicit."""
	if not connector_key:
		raise _BrokerError("connector_not_found", "No connector was named.")
	user = frappe.session.user
	personal = frappe.get_all(
		CONNECTOR_DOCTYPE,
		filters={"key": connector_key, "scope": "Personal", "owner": user},
		pluck="name",
		limit=1,
	)
	if personal:
		row = _load_row(personal[0])
		if row is not None:
			return row
	shared = frappe.get_all(
		CONNECTOR_DOCTYPE,
		filters={"key": connector_key, "scope": "Shared"},
		pluck="name",
		limit=1,
	)
	if shared:
		row = _load_row(shared[0])
		if row is not None:
			return row
	raise _BrokerError("connector_not_found", f"No connector named {connector_key!r} is available to you.")


def resolve_for_status(connector_key: str):
	"""The same row :func:`_resolve_row` would use (Personal wins over Shared),
	for a caller that needs to inspect a connector's readiness BEFORE deciding
	whether to call :func:`call` at all - ``call_connector`` uses this to
	fast-fail with a ``connector_not_ready`` error when a connector has never
	passed a connection test (or lost that pass on a credential/URL edit -
	the SPA's ``update_connector`` clears ``last_test_status``/``tools_cache``
	on either), instead of a less legible failure surfacing deeper in the
	broker or the MCP client.

	Returns the resolved row, or ``None`` when it cannot be resolved (unknown
	key, none visible to the caller, or a row deleted between the name lookup and
	the load) - the caller should fall through to :func:`call` in that case so the
	ORDINARY ``connector_not_found`` error (with its own wording) is what the model
	sees, not a second one invented here. Never raises for a missing or
	inaccessible row (an unexpected error - a DB outage - still propagates)."""
	try:
		return _resolve_row(connector_key)
	except _BrokerError:
		return None


def _credential(row) -> str:
	"""Resolve the connector's bearer credential. An OAuth row (see
	``oauth.is_oauth``) resolves a live access token for the CURRENT
	impersonated user from the sign-in engine's own token store; no ``credential``
	field is ever read for it - and raises ``connector_not_ready`` when the user has
	not connected (or the token could not be refreshed), rather than handing
	the MCP call a blank/broken bearer. ``oauth.resolve_connector_token`` owns
	that resolution so this module never has to know how a row signs in.

	A refresh, when one happens, happens HERE: before the concurrency slot below,
	inside the time budget, and never feeding the circuit breaker.

	Otherwise: decrypt the stored ``credential`` (the shipped API-key path,
	unchanged). Every caller resolves a SAVED row (the Test button loads the doc by
	name before probing), so ``get_password`` can always read ``__Auth`` by name."""
	if oauth.is_oauth(row):
		token = oauth.resolve_connector_token(row, total_timeout=REFRESH_BUDGET_S)
		if not token:
			raise _BrokerError("connector_not_ready", "Connect this app in Settings before it can be used.")
		return token
	try:
		return row.get_password("credential", raise_exception=False) or ""
	except Exception:
		return ""


# --------------------------------------------------------------------------- #
# action gate + arg validation (pure decisions live in jarvis.connectors.policy)
# --------------------------------------------------------------------------- #
def _gate(row, action: str) -> None:
	denied = policy.action_decision(row, action) or _agent_denial(row, action)
	if denied:
		raise _BrokerError(*denied)


@contextmanager
def granted_act(connector_key: str, action: str):
	"""Inside this block a routine of an agent that "Can make changes" may use ``action`` of the
	connector ``connector_key``, and nothing else. Only ``steps.app_act`` opens it, around its one
	call (the routine's own change step, after the owner's card or the routine's own say-so);
	every other call in a routine still gets "A routine can only read". The grant is the exact
	pair and is taken away when the block ends, however it ends."""
	previous = frappe.flags.get("app_act_grant")
	frappe.flags.app_act_grant = (connector_key, action)
	try:
		yield
	finally:
		frappe.flags.app_act_grant = previous


def _app_act_granted(row, action: str) -> bool:
	return frappe.flags.get("app_act_grant") == (row.get("key"), action)


def is_safe_read(row, action: str) -> bool:
	"""The one safe-read rule (also ``jarvis.api._connector_call_is_safe_read``): the
	resolved row has a child row for ``action`` that is allowed, read only and not
	destructive. The flags are stamped server side at Test time; the person sets only
	``allowed``."""
	for child in row.get("allowed_actions") or []:
		if child.get("action") != action:
			continue
		return bool(child.get("allowed")) and bool(child.get("read_only")) and not child.get("destructive")
	return False


def _agent_denial(row, action: str) -> tuple[str, str] | None:
	"""For a call made for a user agent (a web or channel session, or a routine run): a
	refusal unless the agent may use ``action`` of the connector ROW ``_resolve_row`` chose
	for the calling person (``_agent_action_denial``). Fails closed when the agent cannot
	be found. Other calls: None."""
	from jarvis.chat import user_agents

	context = user_agents.agent_context()
	if context is None:
		return None
	return _agent_action_denial(
		context.agent, row, action, routine=bool(context.routine), channel=bool(context.get("channel"))
	)


def _agent_action_denial(
	agent: str | None, row, action: str, *, routine: bool = False, channel: bool = False
) -> tuple[str, str] | None:
	"""``(code, message)`` unless the agent may use ``action`` of the connector ``row``.

	``row`` is the one ``_resolve_row`` resolved for the calling PERSON: their own
	Personal connector, else a Shared one they can read. Another person's Personal
	connector is never resolved, so a shared user always uses their own connections.

	By level (Amendments 13): a Custom agent (or a blank level) allows only the actions
	its owner picked on THIS row, as before. Any other agent uses only the apps on its own
	list (M-098, Amendments 34), matched by the connector KEY, so a shared person's own row
	of a listed app counts; an app not on the list is refused in one plain sentence, reads
	too. On the list: a safe read (``is_safe_read``) always; any other action only at "Can
	make changes", and never in a routine run or a channel session (neither has a confirm
	card; a routine writes through its gate steps). The connector's own allow bit is
	checked before this (``policy.action_decision``). A missing agent fails closed."""
	from jarvis.agents import agent_apps
	from jarvis.chat import user_agents

	level_row = (
		frappe.db.get_value(user_agents.DOCTYPE, agent, ["name", "ability_level"], as_dict=True)
		if agent
		else None
	)
	level = user_agents.level_of(level_row) if level_row else user_agents.LEVEL_CUSTOM
	if level_row and level != user_agents.LEVEL_CUSTOM:
		if row.get("key") not in agent_apps.keys(agent):
			return agent_apps.not_on_list(row.get("label") or row.get("key") or "This app")
		if is_safe_read(row, action):
			return None
		if level == user_agents.LEVEL_CHANGE and not routine and not channel:
			return None
		if level == user_agents.LEVEL_CHANGE and routine and not channel and _app_act_granted(row, action):
			return None
		if channel:
			return ("action_needs_web", user_agents.TELEGRAM_READ_ONLY)
		if routine:
			return (
				"action_not_in_routine",
				f"A routine can only read from connected apps, so it cannot use the {action} action.",
			)
		return (
			"action_needs_change_level",
			f"This agent can only read, so it cannot use the {action} action. "
			"Its owner can set it to Can make changes on the Agents page.",
		)
	if level_row and frappe.db.exists(
		"Jarvis User Agent Connector Action",
		{
			"parent": agent,
			"parenttype": "Jarvis User Agent",
			"parentfield": "connector_actions",
			"connector": row.get("name"),
			"action": action,
		},
	):
		return None
	return (
		"action_not_on_agent",
		f"This agent is not allowed to use the {action} action on this connector. "
		"Its owner can add it on the Agents page.",
	)


def confirm_denial(agent: str, person: str, connector_key: str, action: str) -> dict | None:
	"""The refusal envelope for a CONFIRMED ``call_connector`` card of a chat bound to the
	user agent ``agent``, or None. A confirm runs from the browser, with no plugin session
	key, so the per-agent gate in ``_gate`` does not see it: the same checks run here.
	The person must still be allowed to use the agent, and the agent must still be allowed
	the action (its level now, or its list for a Custom agent). An unknown connector is
	left to the call itself."""
	from jarvis.agents import access

	if not access.may_use(agent, person):
		return {
			"ok": False,
			"error": {
				"code": "agent_not_usable",
				"message": "You cannot use this agent any more, so this connector call was not made.",
			},
		}
	try:
		row = _resolve_row(connector_key)
	except _BrokerError:
		return None
	denied = _agent_action_denial(agent, row, action)
	return _BrokerError(*denied).as_dict() if denied else None


def _scope_gate(row, action: str) -> None:
	"""Refuse an action the current user's own sign-in did not grant a scope for.
	Unknown coverage (no map, no recorded grant) is never a refusal: the vendor's
	own ``insufficient_scope`` answer still applies."""
	if not oauth.is_oauth(row):
		return
	granted = mcp_oauth_store.granted_scopes([row.name], frappe.session.user).get(row.name, "")
	if scope_access.covers(row.get("preset"), action, granted) is False:
		raise _BrokerError("scope_not_granted", SCOPE_NOT_GRANTED_MESSAGE)


def _validate_args(row, action: str, args, schema_obj) -> None:
	err = policy.argument_error(row, action, args, schema_obj)
	if err:
		raise _BrokerError(*err)


# --------------------------------------------------------------------------- #
# outbound call under breaker + concurrency cap
# --------------------------------------------------------------------------- #
def _store():
	return _RedisStore(frappe.cache(), frappe.local.site)


def _guard_key(row) -> str:
	# Concurrency is per (tenant, connector): the site scoping is baked into the
	# store's key prefix, so the row name alone is enough here.
	return row.name


def _execute(row, action: str, args: dict, schema_obj=None, timeout: float | None = None) -> dict:
	store = _store()
	breaker = CircuitBreaker(
		store, _guard_key(row), threshold=CB_THRESHOLD, window_s=CB_WINDOW_S, open_s=CB_OPEN_S
	)
	if not breaker.allow():
		raise _BrokerError(
			"circuit_open",
			"This connector is temporarily paused after repeated failures. Please try again shortly.",
		)
	cap = ConcurrencyCap(store, _guard_key(row), limit=CC_LIMIT, ttl_s=CC_TTL_S)
	started = time.monotonic()
	credential = _credential(row)
	# Whatever the credential cost (an OAuth refresh is a real outbound hop) comes
	# out of the CALL's budget, not on top of it - see REFRESH_BUDGET_S.
	total_timeout = max(MIN_CALL_TIMEOUT_S, TOTAL_TIMEOUT_S - (time.monotonic() - started))
	if timeout is not None:
		total_timeout = max(0.5, min(total_timeout, timeout))
	try:
		with cap.slot():
			return _do_call(row, action, args, credential, breaker, total_timeout, schema_obj)
	except AtCapacityError as exc:
		raise _BrokerError(
			"at_capacity",
			"This connector is handling too many requests right now. Please try again shortly.",
		) from exc
	except _SignInRejected as exc:
		_recheck_sign_in(row, credential, exc, started)
		raise


def _do_call(
	row,
	action: str,
	args: dict,
	credential: str | FleetCredential,
	breaker: CircuitBreaker,
	total_timeout: float = TOTAL_TIMEOUT_S,
	schema_obj=None,
) -> dict:
	if schema_obj is None:
		schema_obj = policy.input_schema(row, action)
	try:
		result = mcp_client.run_tool(
			row.base_url,
			credential or None,
			action,
			args,
			# The era/version stored at Test time: a chat turn never pays the
			# server/discover probe. Empty (a row tested before this field existed)
			# means the legacy initialize path, exactly as shipped; the field is
			# filled by the next Test click or daily re-probe (which do detect).
			protocol_version=row.get("mcp_protocol_version") or mcp_client.DEFAULT_PROTOCOL_VERSION,
			# Mcp-Param-* mirrors for x-mcp-header parameters (spec MUST; the
			# client only sends them to a modern server).
			header_params=mcp_wire.header_params(schema_obj, args),
			# The app's own per-call approval is answered ("allow once") only for a
			# call a person confirmed on its card; any other call is refused.
			input_responder=approval.allow_once_responses if approval.is_person_confirmed() else None,
			connect_timeout=CONNECT_TIMEOUT_S,
			total_timeout=total_timeout,
			egress_allowed=_egress_allowed,
			**_header_kwargs(row),
		)
	except ssrf.SsrfError as exc:
		if exc.kind == ssrf.ERR_CONNECT_FAILED:
			# A real transport failure - count it toward the breaker.
			breaker.record_failure()
			raise _BrokerError("transport_error", "The connector could not be reached.") from exc
		# Guard rejections (blocked/unresolved address, egress policy, cross-host
		# redirect) are policy/config, NOT endpoint health - never open the circuit.
		code = "egress_denied" if exc.kind == ssrf.ERR_EGRESS_DENIED else "ssrf_blocked"
		raise _BrokerError(code, _ssrf_message(exc.kind)) from exc
	except mcp_client.McpError as exc:
		if exc.kind == mcp_client.ERR_INPUT_REQUIRED:
			raise _confirmation_required() from exc
		if _is_transport_failure(exc):
			breaker.record_failure()
		raise _call_error(exc) from exc
	breaker.record_success()
	return result


def _call_error(exc: mcp_client.McpError) -> _BrokerError:
	"""A 401 is a :class:`_SignInRejected`, so the caller can recheck the sign-in
	once it has released the concurrency slot."""
	if exc.kind == mcp_client.ERR_HTTP and exc.code == 401:
		return _SignInRejected(_mcp_code(exc), _clean(str(exc)), exc.auth_error)
	return _BrokerError(_mcp_code(exc), _clean(str(exc)))


def _recheck_sign_in(row, credential: str | FleetCredential, exc: _SignInRejected, started: float) -> None:
	"""A 401 may mean the vendor no longer accepts this user's sign-in. Check it now
	rather than at token expiry: a revoked grant is dropped, as on Disconnect."""
	oauth.recheck_after_rejection(
		row,
		credential,
		auth_error=exc.auth_error,
		total_timeout=CALL_CEILING_S - (time.monotonic() - started),
	)


def _header_kwargs(row) -> dict:
	"""``{"request_headers": {...}}`` for a row whose preset sends extra headers on every
	request (GitHub's toolsets), else ``{}``. Read at call time from the catalog, so a header
	added to a preset reaches rows saved before it existed with no reconnect."""
	headers = catalog.request_headers_for(row.get("preset"), row.get("base_url"))
	return {"request_headers": headers} if headers else {}


def _is_transport_failure(exc: mcp_client.McpError) -> bool:
	"""Only genuine endpoint-health signals feed the breaker: connect/timeout/
	malformed (ERR_TRANSPORT) and 5xx. A 4xx (auth, bad request), a JSON-RPC
	error, a protocol mismatch, or an expired session say nothing about health."""
	if exc.kind == mcp_client.ERR_TRANSPORT:
		return True
	if exc.kind == mcp_client.ERR_HTTP and exc.code and exc.code >= 500:
		return True
	return False


def _mcp_code(exc: mcp_client.McpError) -> str:
	# A modern server rejects a header/body mismatch with a 4xx carrying JSON-RPC
	# -32020 (spec 2026-07-28: Streamable HTTP Request Metadata). Classify that as a
	# protocol_error, not a generic http_error, so refresh.after_call re-lists the
	# tools: the cached inputSchema's x-mcp-header annotations are the likely drift.
	if exc.kind == mcp_client.ERR_HTTP and isinstance(exc.rpc, dict):
		if exc.rpc.get("code") == mcp_wire.RPC_HEADER_MISMATCH:
			return "protocol_error"
	return {
		mcp_client.ERR_TRANSPORT: "transport_error",
		mcp_client.ERR_HTTP: "http_error",
		mcp_client.ERR_RPC: "rpc_error",
		mcp_client.ERR_PROTOCOL: "protocol_error",
		mcp_client.ERR_SESSION_EXPIRED: "session_expired",
	}.get(exc.kind, "transport_error")


def _ssrf_message(kind: str) -> str:
	if kind == ssrf.ERR_EGRESS_DENIED:
		return "This connector address is not permitted by your administrator's policy."
	return "This connector address is not permitted."


def _confirmation_required() -> _BrokerError:
	message = (
		CONFIRMATION_UNANSWERED_MESSAGE if approval.is_person_confirmed() else CONFIRMATION_REQUIRED_MESSAGE
	)
	return _BrokerError(CONFIRMATION_REQUIRED_CODE, message)


def _approval_key(connector_key, action, args) -> str:
	"""One exact call by the current user: connector, action and arguments."""
	try:
		body = json.dumps([connector_key, action, args or {}], sort_keys=True, default=str)
	except (TypeError, ValueError):
		body = repr([connector_key, action, args])
	digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
	return f"{_APPROVAL_KEY}{frappe.session.user}:{digest}"


def _request_approval(connector_key, action, args) -> None:
	"""Remember that this exact call needs the user's approval, so the same call
	made again parks a card (``approval_requested``) whose Confirm approves it.
	Best-effort: without it the call still never runs unapproved."""
	try:
		frappe.cache().set_value(
			_approval_key(connector_key, action, args), 1, expires_in_sec=APPROVAL_REQUEST_TTL_S
		)
	except Exception:
		frappe.logger("jarvis.connectors").warning("could not remember an approval request", exc_info=True)


def approval_requested(connector_key, action, args) -> bool:
	"""True when this exact call came back needing the user's approval in the last
	``APPROVAL_REQUEST_TTL_S`` seconds: the confirm gate then parks it as a card
	instead of running it as a read. Fails closed to False (the read runs and is
	refused again, never approved)."""
	try:
		return bool(frappe.cache().get_value(_approval_key(connector_key, action, args)))
	except Exception:
		return False


# --------------------------------------------------------------------------- #
# public entry point
# --------------------------------------------------------------------------- #
def call(
	connector_key: str,
	action: str,
	args: dict | None = None,
	*,
	run_id: str | None = None,
	timeout: float | None = None,
) -> dict:
	"""Run ``action`` on ``connector_key`` with ``args`` as the current
	(impersonated) user. ``timeout`` (seconds) only ever shortens the call's budget. Returns ``{ok: True, result: <tools/call result>}`` or
	``{ok: False, error: {code, message}}``. NEVER raises into the chat turn."""
	started = time.monotonic()
	row = None
	try:
		row = _resolve_row(connector_key)
		if not row.get("enabled"):
			raise _BrokerError("connector_disabled", "This connector is turned off.")
		_gate(row, action)
		_scope_gate(row, action)
		# Parsed once here: argument validation and the header mirrors both read it.
		schema_obj = policy.input_schema(row, action)
		_validate_args(row, action, args, schema_obj)
		result = _execute(row, action, args or {}, schema_obj, timeout)

		if isinstance(result, dict) and result.get("isError"):
			# In-band tool-execution error (spec: isError:true) - a clean tool
			# error, not a broker/transport failure.
			message = mcp_wire.first_text(result) or "The connector reported an error."
			if _CONFIRMATION_REQUIRED_MARKER in message:
				raise _confirmation_required()
			_log(row, action, "tool_error", message, started, run_id, args, result)
			refresh.after_call(row, "tool_error")
			return {"ok": False, "error": {"code": "tool_error", "message": _clean(message)}}

		_log(row, action, "", "", started, run_id, args, result)
		refresh.after_call(row, "")
		return {"ok": True, "result": result}
	except _BrokerError as exc:
		if row is not None:
			_log(row, action, exc.code, exc.message, started, run_id, args, None)
			refresh.after_call(row, exc.code)
		if exc.code == CONFIRMATION_REQUIRED_CODE and not approval.is_person_confirmed():
			_request_approval(connector_key, action, args)
		return exc.as_dict()
	except Exception as exc:  # never let anything reach the turn as a 500
		frappe.logger("jarvis.connectors").warning("connector broker unexpected error", exc_info=True)
		if row is not None:
			_log(row, action, "internal_error", str(exc), started, run_id, args, None)
		return {
			"ok": False,
			"error": {"code": "internal_error", "message": "The connector call failed unexpectedly."},
		}


def precheck(connector_key: str, action: str, args: dict | None = None, *, run_id: str | None = None):
	"""The checks :func:`call` runs BEFORE it sends anything, run now and alone: row,
	enabled, a passed connection test, action allowed, arguments against the cached
	schema. ``None`` when the call may go on; else the ``{ok: False, error}`` envelope
	:func:`call` would answer, with the same Connector Log row. Nothing is ever sent.

	Used to refuse a call before a confirmation card is parked for it. A check that
	itself fails unexpectedly returns ``None``: the real call still runs all of them."""
	started = time.monotonic()
	row = None
	try:
		row = _resolve_row(connector_key)
		if not row.get("enabled"):
			raise _BrokerError("connector_disabled", "This connector is turned off.")
		if not has_passed_test(row):
			raise _BrokerError("connector_not_ready", NOT_READY_MESSAGE)
		_gate(row, action)
		_scope_gate(row, action)
		_validate_args(row, action, args, policy.input_schema(row, action))
		return None
	except _BrokerError as exc:
		if row is not None:
			_log(row, action, exc.code, exc.message, started, run_id, args, None)
			refresh.after_call(row, exc.code)
		return exc.as_dict()
	except Exception:
		frappe.logger("jarvis.connectors").warning("connector precheck unexpected error", exc_info=True)
		return None


def has_passed_test(row) -> bool:
	"""An enabled connector may only be called once it has an actual PASSING
	connection test on file: ``last_test_status`` and ``tools_cache`` both go
	blank the moment the SPA's ``update_connector`` sees a credential/base_url
	edit (a stale cache would otherwise validate arguments - or not - against
	a schema that no longer describes what is actually listening at that
	URL), so either being empty means the connector's current configuration
	has never been proven to work."""
	if (row.get("last_test_status") or "") != "Passed":
		return False
	return bool(row.get("tools_cache"))


# --------------------------------------------------------------------------- #
# test path (SPA test button + tools_cache fill)
# --------------------------------------------------------------------------- #
class _NullBreaker:
	"""No-op breaker for the bare :func:`test_endpoint` seam, which has no connector
	row to key a real breaker/cap on. Satisfies the record_* contract only."""

	def record_failure(self) -> None:
		pass

	def record_success(self) -> None:
		pass


def _test_probe(
	base_url: str,
	credential: str | FleetCredential | None,
	breaker,
	total_timeout: float = TOTAL_TIMEOUT_S,
	request_headers: dict | None = None,
	*,
	row=None,
) -> dict:
	"""Run connect (era detection) + tools/list against ``base_url`` and return
	``{ok: True, tools, protocol_version, tools_ttl_ms}`` or ``{ok: False, error: {code, message}}``,
	feeding transport-class failures to ``breaker`` exactly as :func:`_do_call`
	does for a real call. The SPA saves nothing until this passes and writes the
	tool list to ``tools_cache``."""
	if not base_url:
		return {
			"ok": False,
			"error": {"code": "invalid_arguments", "message": "A connector URL is required."},
		}
	try:
		probed = mcp_client.probe(
			base_url,
			credential or None,
			connect_timeout=CONNECT_TIMEOUT_S,
			total_timeout=total_timeout,
			egress_allowed=_egress_allowed,
			**({"request_headers": request_headers} if request_headers else {}),
		)
	except ssrf.SsrfError as exc:
		if exc.kind == ssrf.ERR_CONNECT_FAILED:
			breaker.record_failure()
			return {
				"ok": False,
				"error": {"code": "transport_error", "message": "The connector could not be reached."},
			}
		code = "egress_denied" if exc.kind == ssrf.ERR_EGRESS_DENIED else "ssrf_blocked"
		return {"ok": False, "error": {"code": code, "message": _ssrf_message(exc.kind)}}
	except mcp_client.McpError as exc:
		if _is_transport_failure(exc):
			breaker.record_failure()
		error = _call_error(exc)
		if row is not None and isinstance(error, _SignInRejected):
			# The caller rechecks the sign-in after it releases the slot.
			raise error from exc
		return error.as_dict()
	breaker.record_success()
	return {
		"ok": True,
		"tools": probed["tools"],
		# What the row stores so later calls skip era detection and know how
		# long the tool list stays fresh (spec: caching utility ttlMs).
		"protocol_version": probed["protocol_version"],
		"tools_ttl_ms": probed["tools_ttl_ms"],
	}


def test_endpoint(base_url: str, credential: str | None) -> dict:
	"""Bare, UNGUARDED initialize + tools/list probe by URL. :func:`test_connector`
	is the guarded entry point the SPA uses; this form has no connector row to key a
	breaker/cap on and so runs without them (kept for callers that only have a URL)."""
	return _test_probe(base_url, credential or None, _NullBreaker())


def test_connector(row) -> dict:
	"""Guarded row wrapper: runs the initialize + tools/list probe through the SAME
	per-connector circuit breaker and per-(tenant, connector) concurrency cap as a
	real :func:`call`, so the Test button cannot bypass the worker protection or
	hammer a flapping endpoint.

	The breaker/cap key is the connector row, shared with :func:`call`: 5 test-probe
	transport failures in the window open the circuit for chat calls too, which is
	the intent (the endpoint is unhealthy for either path).

	The credential is resolved BEFORE the slot is taken, exactly as :func:`_execute`
	does it. Resolving inside would hold one of the four slots for the whole of a
	token refresh - an outbound hop to a different host that has nothing to do with
	this connector's capacity - and would count a slow sign-in service against the
	cap that exists to protect the worker from this endpoint."""
	store = _store()
	guard_key = _guard_key(row)
	breaker = CircuitBreaker(store, guard_key, threshold=CB_THRESHOLD, window_s=CB_WINDOW_S, open_s=CB_OPEN_S)
	if not breaker.allow():
		return {
			"ok": False,
			"error": {
				"code": "circuit_open",
				"message": "This connector is temporarily paused after repeated failures. Please try again shortly.",
			},
		}
	cap = ConcurrencyCap(store, guard_key, limit=CC_LIMIT, ttl_s=CC_TTL_S)
	started = time.monotonic()
	try:
		credential = _credential(row)
	except _BrokerError as exc:
		# An OAuth row with no live token - never a health/transport signal, so it
		# does not touch the breaker (mirrors _do_call's own split between auth
		# problems and endpoint-health signals).
		return exc.as_dict()
	total_timeout = max(MIN_CALL_TIMEOUT_S, TOTAL_TIMEOUT_S - (time.monotonic() - started))
	try:
		with cap.slot():
			return _test_probe(
				row.get("base_url"), credential, breaker, total_timeout, row=row, **_header_kwargs(row)
			)
	except _SignInRejected as exc:
		_recheck_sign_in(row, credential, exc, started)
		return exc.as_dict()
	except AtCapacityError:
		return {
			"ok": False,
			"error": {
				"code": "at_capacity",
				"message": "This connector is handling too many requests right now. Please try again shortly.",
			},
		}


# --------------------------------------------------------------------------- #
# audit log + helpers
# --------------------------------------------------------------------------- #
def _log(row, action, error_code, message, started, run_id, args, result) -> None:
	"""Write one audit row via the DocType's own ``log_call`` (it truncates
	defensively, swallows its own errors, and does not commit). ``error_code``
	empty means success. Args are redacted HERE - ``log_call`` only truncates, it
	does not scrub secret-shaped keys."""
	log_call(
		connector=getattr(row, "name", None) or "",
		action=action,
		status=_status_for(error_code),
		error_code=error_code or "",
		message=_clean(message or ""),
		duration_ms=int((time.monotonic() - started) * 1000),
		run_id=run_id or "",
		args_summary=_redact_args(args),
		response_bytes=_response_bytes(result),
	)


# Map a broker error code (empty == success) to the DocType's status vocabulary
# (Success / Failed / Denied / Blocked - see Jarvis Connector Log.validate).
_DENIED_CODES = frozenset(
	{"action_denied", "action_unknown", "connector_disabled", "scope_not_granted", CONFIRMATION_REQUIRED_CODE}
)
_BLOCKED_CODES = frozenset({"ssrf_blocked", "egress_denied"})


def _status_for(error_code: str) -> str:
	if not error_code:
		return "Success"
	if error_code in _DENIED_CODES:
		return "Denied"
	if error_code in _BLOCKED_CODES:
		return "Blocked"
	return "Failed"


def _redact_value(value):
	"""Recursively redact, at any depth: a value under a credential-named key
	(``secret_scrub.is_secret_key``: a bare ``key`` is an id, not a secret) and any
	credential-shaped value inside a string. A long string is scrubbed first and then
	clipped, so a secret never survives as a fragment. A top-level-only scrub let a
	nested token (e.g. ``{"config": {"token": ...}}``) reach the audit table."""
	if isinstance(value, dict):
		return {k: "***" if _masks_in_log(k) else _redact_value(v) for k, v in value.items()}
	if isinstance(value, (list, tuple)):
		return [_redact_value(v) for v in value]
	if isinstance(value, str):
		text, total = scrubbed_window(value, _ARG_STRING_MAX)
		return text + "..." if total > _ARG_STRING_MAX else text
	return value


def redact_for_display(value):
	"""``value`` as the Connector Log stores it (secret-named keys hidden, credential-shaped
	text masked, long strings clipped), for a card that shows a call's arguments."""
	return _redact_value(value)


def _masks_in_log(key) -> bool:
	"""True when the value under ``key`` must not be written to the Connector Log."""
	squashed = "".join(ch for ch in str(key).lower() if ch.isalnum())
	if squashed in _LOG_HARMLESS_KEYS:
		return False
	return is_secret_key(key) or any(fragment in squashed for fragment in _LOG_SECRET_FRAGMENTS)


def _redact_args(args) -> str:
	"""Redact (recursively), then truncate the whole summary. Never let a per-call
	token land in the audit table."""
	try:
		return "" if args is None else _clip(frappe.as_json(_redact_value(args)), _ARGS_SUMMARY_MAX)
	except Exception:
		return ""


def _response_bytes(result) -> int:
	if result is None:
		return 0
	try:
		return len(frappe.as_json(result).encode("utf-8"))
	except Exception:
		return 0


def _clean(text: str) -> str:
	"""``text`` scrubbed of credential-shaped values, then clipped. An app's error text
	reaches the agent and the log through here."""
	return scrubbed_window(text or "", _MESSAGE_MAX)[0]


def _clip(text: str, length: int) -> str:
	text = text or ""
	return text if len(text) <= length else text[:length]


# --------------------------------------------------------------------------- #
# Redis store adapter for the breaker + concurrency cap
# --------------------------------------------------------------------------- #
class _RedisStore:
	"""Thin adapter over ``frappe.cache()`` implementing the ``limits`` store
	contract. Raw redis-py ``incr``/``decr``/``expire``/``get``/``set``/``delete``
	are NOT site-prefixed by RedisWrapper (only its ``*_value`` helpers are - see
	``api_errors._over_report_rate_limit``), so a multi-site bench sharing one
	Redis would collide; we prefix with the site ourselves."""

	def __init__(self, cache, site: str):
		self._c = cache
		self._prefix = f"{site}:jarvis:connector:"

	def _k(self, key: str) -> str:
		return self._prefix + key

	def incr(self, key: str) -> int:
		return int(self._c.incr(self._k(key)))

	def decr(self, key: str) -> int:
		return int(self._c.decr(self._k(key)))

	def expire(self, key: str, ttl_s: int) -> None:
		self._c.expire(self._k(key), int(ttl_s))

	def get(self, key: str):
		val = self._c.get(self._k(key))
		if val is None:
			return None
		return val.decode() if isinstance(val, bytes) else str(val)

	def set(self, key: str, value, ttl_s: int) -> None:
		self._c.set(self._k(key), str(value), ex=int(ttl_s))

	def delete(self, key: str) -> None:
		self._c.delete(self._k(key))
