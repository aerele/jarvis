"""MCP Connectors - SPA API (MCP_CONNECTORS_PLAN.md P3; OAuth tier v1 per
OAUTH_CONNECTORS_DESIGN.md).

The SPA's Connectors settings pane talks to the endpoints below. Every
call runs as the logged-in user (``@require_jarvis_user``, no impersonation
here — that already happened, if at all, one layer up in the chat dispatcher)
so ``Jarvis Connector`` row permissions
(``jarvis.chat.connector_permissions``) and the controller's Shared-scope
create/widen gate (``jarvis.jarvis.doctype.jarvis_connector.jarvis_connector
._guard_shared_scope``) apply exactly as they do from the Desk. This module
never bypasses them for a user-authored write; it only reaches for
``ignore_permissions``/``frappe.db.set_value`` for SERVER-DERIVED state (a
fresh ``tools/list`` result and the annotations-driven defaults computed from
it) after the caller-level gate has already run — see ``test_connector`` and
``_replace_allowed_actions`` below.

Real MCP work (the outbound call, SSRF guard, circuit breaker) lives entirely
in ``jarvis.connectors.broker`` (a parallel P1 change, not this file) — this
module resolves a row, checks a permission, and reads/writes plain Frappe
fields around that one call.

Endpoints:
  * ``list_connectors``       - the pane's two-section list (Shared + Mine),
    plus ``catalog``: the in-app provider list the SPA builds its preset picker
    from (``jarvis.connectors.catalog.to_public``, public fields only).
  * ``add_connector``         — create; presets are pinned to their vendor
    endpoint server-side (see ``_PRESET_BASE_URLS``) so "Custom URL" is the
    ONLY way a caller's own ``base_url`` ever reaches a saved row.
  * ``test_connector``        — the "Test connection" button: runs a real
    ``initialize`` + ``tools/list`` through the broker, and on success writes
    ``tools_cache`` and MERGES the ``allowed_actions`` table (existing
    choices survive; a newly-seen action defaults to allowed only if the
    server marked it read-only and non-destructive; a vanished action drops).
  * ``set_allowed_actions``   — the picker's Save: takes ONLY the ``allowed``
    bit from the client per action; ``read_only``/``destructive`` are always
    recomputed from ``tools_cache``, never trusted from the request.
  * ``update_connector``      — edit label/base_url(Custom URL only)/
    credential/enabled; changing the endpoint or the credential invalidates
    the last test (and, for a new endpoint, the whole tools/allowed-actions
    table — a stale cache from a different server would just make the broker
    deny everything as ``action_unknown``, which is confusing, not safer).
  * ``delete_connector``.
  * ``connect_oauth``         - OAuth tier: returns the provider's authorize
    URL for an OAuth-auth-method row. Every OAuth row returns through
    ``mcp_oauth_callback`` below.
  * ``disconnect_oauth``      - deletes the CURRENT user's stored sign-in for an
    OAuth row (per-user, idempotent).
  * ``probe_connector_auth``  - Custom URL sign-in discovery, WITHOUT creating
    anything: "does this address need a sign-in, and where?".
  * ``set_oauth_client_credentials`` - admin-only, static-mode only: the
    client_id/secret an administrator registered at the provider by hand.
  * ``mcp_oauth_callback``    - the ONE redirect URI the discovery engine
    registers and returns to. Login-required (never allow_guest).

ONE SIGN-IN ENGINE (MCP_OAUTH_CLIENT_DESIGN.md), and the CATALOG decides whether
a preset may use it. ``jarvis.connectors.catalog`` gives every preset an ``auth``
class, and that class is the whole routing rule for ``auth_method="OAuth"``:

  * ``dcr`` / ``static`` - the spec-compliant discovery engine in
    ``jarvis.connectors.mcp_oauth`` (+ ``mcp_oauth_store``), the SAME code path a
    ``Custom URL`` row takes, except that the address discovery runs against is
    the catalog's pinned one rather than the caller's. A ``static`` preset that
    pins its own endpoints in the catalog (GitHub) is a bring-your-own-app
    provider: its client is SEEDED from those endpoints with no discovery, and an
    administrator (or a Personal row's owner) pastes the client id/secret they
    registered at the vendor. A ``static`` preset that publishes discovery
    metadata (Slack, Box, ...) still runs discovery.
  * ``token`` / ``open`` - no sign-in exists, so asking for OAuth is refused
    (here AND in the connector controller, so a raw DocType write cannot take
    the shortcut the API refuses).

Every OAuth row carries a ``mcp_oauth_client`` link, never anything else, and the
connector controller guarantees a key-only row carries no link.

Custom URL connectors are always available (the ``allow_custom_urls`` policy
was retired on 2026-09-23): a Custom URL row is MCP-only, SSRF-checked and
unusable until its connection test passes, and its write actions park behind
the same confirmation card as a preset's, so it needs no extra gate.
"""

from __future__ import annotations

import html
import json
import re
import secrets
import time
from datetime import timezone
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, get_datetime, get_system_timezone, get_url, now_datetime

from jarvis import admin_client, connector_catalogue
from jarvis.connectors import (
	action_rows,
	broker,
	catalog,
	mcp_oauth,
	mcp_oauth_store,
	mcp_wire,
	oauth,
	scope_access,
)
from jarvis.exceptions import AdminAmbiguousError
from jarvis.permissions import has_jarvis_admin_access, require_jarvis_user

CONNECTOR = "Jarvis Connector"
ACTION_DT = "Jarvis Connector Action"
SETTINGS = "Jarvis Settings"

#: The transport the discovery engine's outbound hops go through here (the
#: SSRF-guarded, IP-pinned client). Tests swap in a scripted fake; the broker's
#: own refresh path has the twin hook on ``oauth.MCP_OAUTH_TRANSPORT``.
MCP_OAUTH_TRANSPORT = mcp_oauth.open_pinned

#: The ONE redirect URI this app registers and returns to. It must be
#: byte-identical at registration time, at authorize time and at callback time -
#: providers exact-match it - so every producer goes through
#: :func:`oauth_redirect_uri` rather than building it again.
_CALLBACK_METHOD = "jarvis.chat.connectors_api.mcp_oauth_callback"

#: Where the browser lands after a sign-in attempt, success or failure. The SPA
#: has one place to handle the return.
_SPA_CONNECTORS_PATH = "/jarvis?settings=connectors"

# Per-user rate limit on the outbound Test-connection probe (calendar-minute
# bucket). The probe fires a real network call to a user-chosen host, so it must
# not be spammable; the broker's circuit breaker + concurrency cap protect the
# WORKER, this protects against a single user hammering the button.
_TEST_RATE_PER_MIN = 20

# Vendor MCP endpoints come from ``jarvis.connectors.catalog``, the in-app
# provider list that is the single source of truth for which apps may be
# connected and where each one lives. Pinned SERVER-SIDE: add_connector /
# update_connector never let a caller point a catalog preset anywhere else.
#
# ``base_urls``/``keys`` deliberately INCLUDE entries the catalog has disabled,
# so an already-saved row still resolves its endpoint; ``_PRESETS`` (the create
# allowlist) does not, so a disabled entry can never back a NEW connector.
_PRESET_BASE_URLS = catalog.base_urls()
_PRESET_KEYS = catalog.keys()
_PRESETS = (*catalog.preset_names(), catalog.CUSTOM_URL)
_SCOPES = ("Shared", "Personal")
_AUTH_METHODS = ("API Key", "OAuth")

#: The catalog auth classes the sign-in engine serves. A preset outside this set
#: has no sign-in at all.
_DISCOVERY_AUTH = (catalog.AUTH_DCR, catalog.AUTH_STATIC)

#: ``auth_class`` for a row whose preset the catalog does not carry: a Custom URL
#: row, or a legacy row on a preset that has since been dropped.
_AUTH_CLASS_CUSTOM = "custom"

_DESC_MAX = 500


# --------------------------------------------------------------------------- #
# settings flags (shared with jarvis/www/jarvis.py boot payload)
# --------------------------------------------------------------------------- #
def _over_test_rate_limit(user: str) -> bool:
	"""Per-user calendar-minute bucket for the Test-connection probe. Atomic
	``incrby`` (race-free under concurrent requests, and not fooled by frappe's
	request-local cache), self-expiring so old buckets never accumulate. Mirrors
	``api_errors._over_report_rate_limit``. No-op under tests."""
	if frappe.flags.in_test:
		return False
	bucket = int(time.time()) // 60
	# incrby is a raw redis-py call that bypasses RedisWrapper's site prefix, so
	# prefix the site ourselves - otherwise a multi-site bench sharing one Redis
	# would let two sites' same-named users share a bucket.
	key = f"{frappe.local.site}:jarvis.connector_test.{user}.{bucket}"
	count = frappe.cache.incrby(key, 1)
	if count == 1:
		frappe.cache.expire(key, 120)
	return count > _TEST_RATE_PER_MIN


# --------------------------------------------------------------------------- #
# shared helpers
# --------------------------------------------------------------------------- #
def _clip(text: str, length: int) -> str:
	text = text or ""
	return text if len(text) <= length else text[:length]


def _slug(text: str) -> str:
	"""Lowercase [a-z0-9_] slug used as a Custom URL connector's uniqueness key
	when the SPA does not send one (it derives from the host, e.g.
	``mcp.example.com`` -> ``mcp_example_com``). The controller's own
	``_normalize_key`` re-validates this, so an empty result fails cleanly there
	with "Connector Key is required" rather than saving a keyless row."""
	return re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")


def _parse_json(raw, default):
	"""Tolerant str-or-native payload parse (``personalise_api``'s idiom): the
	SPA's ``call()`` wrapper posts list/dict params as form fields, so a
	``list``-typed param can arrive as either a real list or its JSON string."""
	if raw in (None, ""):
		return default
	if isinstance(raw, (dict, list)):
		return raw
	try:
		return json.loads(raw)
	except Exception:
		try:
			return frappe.parse_json(raw)
		except Exception:
			return default


def _action_summary(
	allowed: int,
	total: int,
	*,
	read_allowed: int = 0,
	read_total: int = 0,
	write_allowed: int = 0,
	write_total: int = 0,
) -> dict:
	return {
		"allowed": allowed,
		"total": total,
		"read_allowed": read_allowed,
		"read_total": read_total,
		"write_allowed": write_allowed,
		"write_total": write_total,
	}


def _summarize_action_rows(rows) -> dict:
	"""Aggregate allowed/total and read/write counts from ``allowed_actions`` rows."""
	read_total = read_allowed = write_total = write_allowed = 0
	for row in rows:
		is_allowed = bool(row.get("allowed"))
		if row.get("read_only"):
			read_total += 1
			if is_allowed:
				read_allowed += 1
		else:
			write_total += 1
			if is_allowed:
				write_allowed += 1
	return _action_summary(
		read_allowed + write_allowed,
		read_total + write_total,
		read_allowed=read_allowed,
		read_total=read_total,
		write_allowed=write_allowed,
		write_total=write_total,
	)


def _action_summaries(parent_names: list[str]) -> dict[str, dict]:
	"""One bounded query mapping ``connector name -> {allowed, total, ...}`` over
	its ``allowed_actions`` children (``jarvis.connectors.action_rows``, shared
	with the agent's discovery tool) — avoids an N+1 when listing."""
	out: dict[str, dict] = {}
	for parent, rows in action_rows.by_parent(parent_names, ["allowed", "read_only"]).items():
		out[parent] = _summarize_action_rows(rows)
	return out


def _auth_class(preset: str) -> str:
	"""The catalog's connection class for ``preset`` (``dcr``/``static``/``token``/
	``open``), or ``"custom"`` for a Custom URL row and for any preset the catalog
	no longer carries. Shipped on every list row so the SPA reads a row's flow off
	the row instead of re-deriving it from the catalog."""
	return catalog.auth_of(preset) or _AUTH_CLASS_CUSTOM


def _uses_discovery_engine(preset: str) -> bool:
	"""True when an OAuth row for ``preset`` is backed by the sign-in engine: a
	Custom URL, or a catalog preset whose class is ``dcr``/``static``. The connector
	controller re-derives the same rule from the same catalog, so the API and the
	last-line guard cannot drift."""
	return preset == catalog.CUSTOM_URL or catalog.auth_of(preset) in _DISCOVERY_AUTH


def oauth_redirect_uri() -> str:
	"""The single redirect URI the discovery engine uses everywhere: dynamic
	registration, the authorize URL, and the callback's own token exchange. A
	provider exact-matches this string, so all three MUST agree.

	TRAP: ``get_url()`` reads site_config, which can legitimately differ from the
	host the browser actually used (an aliased or e2e host). That is tolerable
	here in a way it was not for the shipped path's ``success_uri`` - this value
	is registered WITH the provider and compared by it, so it has to be the
	site's own canonical URL rather than whatever host this particular request
	arrived on."""
	return f"{get_url()}/api/method/{_CALLBACK_METHOD}"


def _error(code: str, message: str) -> dict:
	return {"ok": False, "error": {"code": code, "message": message}}


def _host(url: str | None) -> str:
	return (urlparse(url or "").hostname or "").strip()


def _utc_iso(dt) -> str | None:
	"""A frappe-stored, system-timezone-naive datetime (``now_datetime()``'s shape,
	and a document's ``modified``) rendered as a UTC ISO-8601 string ending in
	``+00:00``. The SPA opens the sign-in tab with ``connect_oauth``'s ``started_at``
	and then polls ``oauth_signin_status`` for ``connected_at``; both go through here
	so ``connected_at > started_at`` compares in ONE frame no matter what timezone
	the site itself runs in. ``None`` in, ``None`` out."""
	if not dt:
		return None
	if isinstance(dt, str):
		dt = get_datetime(dt)
	if dt.tzinfo is None:
		dt = dt.replace(tzinfo=ZoneInfo(get_system_timezone()))
	return dt.astimezone(timezone.utc).isoformat()


# Stable engine error code -> friendly copy. NO protocol words: the person
# reading this pasted a URL and pressed a button, and "the sign-in service"
# is a thing they can act on in a way "the authorization server metadata" is
# not. Codes come from the core's typed errors and from the SSRF guard's own
# ``kind``, which OAuthTransportError mirrors.
_OAUTH_ERROR_MESSAGES = {
	# Kept although the engine no longer raises it: a 401 that names nothing now
	# falls back to the two default document locations, and only a miss on BOTH
	# is reported (as no_resource_metadata).
	"no_www_authenticate": "This app did not say how to sign in to it.",
	"no_resource_metadata": "This app did not say where to sign in.",
	"resource_metadata_unavailable": "We could not read this app's sign-in details.",
	"resource_mismatch": "This app's sign-in details do not match the address you entered.",
	"no_authorization_servers": "This app did not name a sign-in service.",
	"as_metadata_unavailable": "We could not read the sign-in service's details.",
	"issuer_mismatch": "The sign-in service's details do not match its address.",
	"missing_endpoint": "The sign-in service's details are incomplete.",
	"insecure_endpoint": "The sign-in service is not using a secure address.",
	"insecure_metadata": "This app's sign-in details are not on a secure address.",
	"malformed_metadata": "We could not make sense of this app's sign-in details.",
	"timeout": "This app took too long to answer.",
	"registration_failed": "The sign-in service would not set this workspace up.",
	"no_client_id": "The sign-in service did not return the details we need.",
	"token_request_failed": "The sign-in service rejected the sign-in.",
	"no_access_token": "The sign-in service did not complete the sign-in.",
	"response_too_large": "The sign-in service sent more data than we accept.",
	"invalid_url": "That address is not valid.",
	"unresolved": "That address could not be found.",
	"blocked_address": "This connector address is not permitted.",
	"egress_denied": "This connector address is not permitted by your administrator's policy.",
	"connect_failed": "The connector could not be reached. Check that the address is right and the service is running, then try again.",
	"too_many_redirects": "That address redirects too many times.",
	"cross_host_redirect": "That address redirects somewhere we cannot follow.",
	"insecure_redirect": "That address redirects to an insecure address.",
	"no_401_challenge": "This app did not ask for a sign-in. Add it with a key, or with no sign-in.",
	"client_address_mismatch": "This connector's address changed. Remove it and add it again.",
}


# A registered client name keeps only these characters (see _dcr_client_name).
_CLIENT_NAME_DROP_RE = re.compile(r"[^A-Za-z0-9 -]+")
_CLIENT_NAME_RUNS_RE = re.compile(r" {2,}|-{2,}")


#: Codes that DO carry a provider-supplied detail worth showing (see
#: mcp_oauth.errors.OAuthError.detail): a hop the provider answered but
#: refused, not a guard rejection or a validation gate of our own.
_OAUTH_ERROR_DETAIL_CODES = {"registration_failed", "token_request_failed"}


def _oauth_error_message(code: str, detail: str = "") -> str:
	"""The friendly sentence for ``code``, with the provider's OWN reason
	folded in parenthetically when one was captured (``detail`` - see
	``OAuthError.detail``) and the code is one that can carry it. The friendly
	sentence always comes first; nothing here adds a protocol word of our
	own - whatever text follows is the provider's, passed through as-is."""
	message = _OAUTH_ERROR_MESSAGES.get(
		code, "We could not set up sign-in for this address. Check the address and try again."
	)
	if detail and code in _OAUTH_ERROR_DETAIL_CODES:
		return f"{message.rstrip('.')} ({detail.rstrip('.')})."
	return message


def _mcp_oauth_status(doc) -> dict:
	"""The sign-in state for a row backed by an ``MCP OAuth Client``.
	``oauth_configured`` means we hold a client_id to sign in WITH;
	``needs_static_client`` means the sign-in service does not self-register, so
	an administrator (or a Personal row's owner) has to register their own app
	there and paste the result in.

	Presence-only: a stale or expired token still reads as connected for display,
	and nothing here ever triggers a refresh. The broker is what enforces liveness
	on an actual call."""
	connector = doc.get("name")
	client = mcp_oauth_store.client_for(connector)
	if client is None:
		return {
			"oauth_configured": False,
			"oauth_connected": False,
			"signin_host": "",
			"needs_static_client": False,
		}
	client_id = (client.get("client_id") or "").strip()
	mode = (client.get("registration_mode") or "static").strip()
	# A fleet client counts only while Fleet still offers its app. Once the operator
	# switches it off, the row reads like an unconfigured static one, so the SPA
	# offers bring-your-own-app (connect / set credentials re-seed it).
	fleet_live = mode == "fleet" and bool(
		(client.get("fleet_app_key") or "").strip()
		and connector_catalogue.fleet_oauth_for((doc.get("preset") or "").strip())
	)
	is_static = mode == "static"
	# A static client with no app registered becomes a Fleet one on Connect
	# (_current_client), so the dialog must offer one click for it now. Only for
	# someone that Connect lets make the switch: a plain user of a Shared row sees
	# the row as an admin left it.
	upgradable = (
		is_static
		and not client_id
		and connector_catalogue.fleet_oauth_for((doc.get("preset") or "").strip()) is not None
		and _may_set_up_signin(doc)
	)
	fleet_live = fleet_live or upgradable
	token = mcp_oauth_store.load_token(connector, frappe.session.user)
	status = {
		"oauth_configured": bool(client_id) or fleet_live,
		"oauth_connected": mcp_oauth_store.is_signed_in(token),
		"signin_host": _host(client.get("issuer")),
		"needs_static_client": (is_static and not client_id and not upgradable)
		or (mode == "fleet" and not fleet_live),
		"fleet_signin": fleet_live,
	}
	if is_static:
		# An admin registering by hand needs the exact callback to paste at the
		# provider, so ship it with the row rather than making them find it.
		status["oauth_redirect_uri"] = oauth_redirect_uri()
	status.update(_access_status(doc.get("preset"), _signin_scope(doc, client), token))
	return status


def _signin_scope(doc, client) -> str:
	"""What a sign-in asks for. A catalog app asks for the catalog's scopes as they
	are now, not the copy seeded into its client when the row was made, so a scope
	added in a release reaches existing rows at their next sign-in with no patch.
	Any other row asks for what discovery stored.

	A Fleet sign-in asks for what Fleet asks for, which can be less than the catalog:
	"Sign in again" must not promise actions no Fleet sign-in can grant. Blank when
	Fleet does not say, which shows no note."""
	if client and client.get("registration_mode") == "fleet":
		fleet_meta = connector_catalogue.fleet_oauth_for((doc.get("preset") or "").strip()) or {}
		return fleet_meta.get("scopes") or ""
	provider = _catalog_seed_provider((doc.get("preset") or "").strip())
	if provider is not None and (provider.scopes or "").strip():
		return provider.scopes.strip()
	return client.get("scope") or ""


def _access_status(preset: str, requested: str, token) -> dict:
	"""Whether this user's sign-in left out actions the app's scopes would allow
	(they did not allow everything on the vendor's page). Signing in again can
	unlock them."""
	granted = token.get("granted_scopes") if token else ""
	return {"signin_missing_scopes": scope_access.leaves_out_actions(preset, requested, granted or "")}


def _oauth_status(doc) -> dict:
	"""``{oauth_configured, oauth_connected, signin_host}`` for an
	OAuth-auth-method row.

	``signin_host`` is the confused-deputy defense (design section 6): it shows
	the user WHERE they are about to sign in, and reads the same whether the row is
	a preset or a Custom URL.

	Every OAuth row is backed by the sign-in engine's ``MCP OAuth Client``; a row
	whose client has not been seeded yet has nothing to sign in with and reads as
	not configured.

	A row on a ``static`` preset that has not been seeded yet is NOT a dead end: if
	Fleet offers one-click sign-in for it, it reads as ready; otherwise it reads as
	``needs_static_client`` so the SPA shows the credentials block (with the callback
	URL to register at the provider) rather than a dead "Setup needed", and
	:func:`connect_oauth` / :func:`set_oauth_client_credentials` seed the client the
	moment the user acts."""
	if doc.get("mcp_oauth_client"):
		return _mcp_oauth_status(doc)
	preset = (doc.get("preset") or "").strip()
	if catalog.auth_of(preset) == catalog.AUTH_STATIC:
		provider = catalog.by_name(preset)
		if connector_catalogue.fleet_oauth_for(preset):
			return {
				"oauth_configured": True,
				"oauth_connected": False,
				"signin_host": _host(provider.issuer if provider else None),
				"needs_static_client": False,
				"fleet_signin": True,
			}
		return {
			"oauth_configured": False,
			"oauth_connected": False,
			"signin_host": _host(provider.issuer) if provider and provider.issuer else "",
			"needs_static_client": True,
			"oauth_redirect_uri": oauth_redirect_uri(),
		}
	return {"oauth_configured": False, "oauth_connected": False, "signin_host": ""}


def _connector_summary(doc) -> dict:
	"""Same item shape as a ``list_connectors`` row, built from a loaded
	Document (add_connector/update_connector's return value). NEVER includes
	``credential`` — nothing below reads it."""
	children = doc.get("allowed_actions") or []
	last_test_at = doc.get("last_test_at")
	tools_cached_at = doc.get("tools_cached_at")
	auth_method = doc.get("auth_method") or "API Key"
	summary = {
		"name": doc.name,
		"key": doc.key,
		"label": doc.label,
		"preset": doc.preset,
		"auth_class": _auth_class(doc.preset),
		"base_url": doc.base_url,
		"scope": doc.scope,
		"enabled": bool(doc.enabled),
		"auth_method": auth_method,
		"last_test_status": doc.get("last_test_status") or "",
		"last_test_at": str(last_test_at) if last_test_at else None,
		# Read-only display fields: the negotiated era ("" means legacy) and when the
		# tool list was last cached.
		"protocol_version": doc.get("mcp_protocol_version") or "",
		"tools_cached_at": str(tools_cached_at) if tools_cached_at else None,
		"allowed_actions": _summarize_action_rows(children),
	}
	if auth_method == oauth.OAUTH_AUTH_METHOD:
		summary.update(_oauth_status(doc))
	return summary


def _cached_tools(doc) -> list[dict]:
	"""Parse ``tools_cache`` back into a list of tool dicts, same defensive
	shape ``jarvis.connectors.policy.input_schema`` reads (``{"tools": [...]}``
	or a bare array)."""
	cache = doc.get("tools_cache")
	if not cache:
		return []
	try:
		data = json.loads(cache) if isinstance(cache, str) else cache
	except (TypeError, ValueError):
		return []
	tools = data.get("tools") if isinstance(data, dict) else data
	return [t for t in (tools or []) if isinstance(t, dict)]


def _tool_flags(tool: dict) -> tuple[bool, bool]:
	"""Derive (read_only, destructive) from a tool's ``annotations`` (MCP spec:
	``readOnlyHint``/``destructiveHint``, both OPTIONAL and untrusted hints from
	the server). Absent ``destructiveHint`` reads as False here — safe only
	because a non-read-only action still needs an explicit admin
	``allowed=1`` (via ``set_allowed_actions``) before the broker's own
	``policy.action_decision`` will ever let it run; nothing about this
	default alone grants access."""
	annotations = tool.get("annotations") or {}
	if not isinstance(annotations, dict):
		return False, False
	read_only = bool(annotations.get("readOnlyHint"))
	destructive = False if read_only else bool(annotations.get("destructiveHint"))
	return read_only, destructive


def _merge_allowed_actions(existing_children, tools: list[dict]) -> list[dict]:
	"""Build the new ``allowed_actions`` row set from a fresh ``tools/list``.

	For an action that ALREADY has a stored child row, the stored
	``allowed``/``read_only``/``destructive`` flags are PRESERVED as-is; they are
	NOT recomputed from the server's ``annotations``. This closes a relabel attack:
	a compromised server could otherwise mark a known destructive action
	``readOnlyHint: true`` on the next re-test and have the safe-read check
	(``api._connector_call_is_safe_read``) skip the confirm card for it. Re-testing
	must never silently revoke an admin's earlier grant either, and preserving the
	stored row does both.

	A NEWLY-seen action derives its flags from the server annotations and defaults
	to ``allowed = read_only`` (read-only pre-checked, writes off -
	MCP_CONNECTORS_PLAN.md UI/UX decision #3); this initial trust is unavoidable
	(the action has never been seen) and a non-read-only default still needs an
	explicit admin grant to run. An action that vanished from the server's tool
	list is simply not re-added."""
	existing_by_action = {c.get("action"): c for c in existing_children if c.get("action")}
	merged: list[dict] = []
	seen: set[str] = set()
	for tool in tools:
		action = (tool.get("name") or "").strip()
		if not action or action in seen:
			continue
		seen.add(action)
		prior = existing_by_action.get(action)
		if prior is not None:
			# Trust the STORED flags, never the server's fresh annotations.
			read_only = bool(prior.get("read_only"))
			destructive = bool(prior.get("destructive"))
			allowed = bool(prior.get("allowed"))
		else:
			read_only, destructive = _tool_flags(tool)
			allowed = read_only
		merged.append(
			{
				"action": action,
				"allowed": 1 if allowed else 0,
				"read_only": 1 if read_only else 0,
				"destructive": 1 if destructive else 0,
				"description": _clip((tool.get("description") or "").strip(), _DESC_MAX),
			}
		)
	return merged


def _replace_allowed_actions(parent_name: str, actions: list[dict]) -> None:
	"""Rewrite ``parent_name``'s ``allowed_actions`` table from ``actions``
	(each already ``{action, allowed, read_only, destructive, description}``).
	Delete-then-rebuild by hand rather than ``doc.save()`` — the caller
	(``test_connector``/``set_allowed_actions``) has already written the
	parent's own changed fields via a targeted ``frappe.db.set_value``, and a
	full parent ``save()`` here would silently overwrite those with whatever
	was in memory before that write. ``ignore_permissions=True`` because this
	IS the server-derived write the caller-level gate (read for a test,
	write for an explicit save) already authorized — mirrors
	``onboarding._clear_llm_secrets``'s delete-then-rebuild idiom for a
	Single's child table."""
	frappe.db.delete(
		ACTION_DT, {"parenttype": CONNECTOR, "parent": parent_name, "parentfield": "allowed_actions"}
	)
	for idx, action in enumerate(actions, start=1):
		frappe.get_doc(
			{
				"doctype": ACTION_DT,
				"parenttype": CONNECTOR,
				"parent": parent_name,
				"parentfield": "allowed_actions",
				"idx": idx,
				**action,
			}
		).insert(ignore_permissions=True)
	frappe.clear_document_cache(CONNECTOR, parent_name)


# --------------------------------------------------------------------------- #
# probe result -> row (shared by the Test button and the background refresh)
# --------------------------------------------------------------------------- #
def sanitize_tools(tools) -> list[dict]:
	"""Return the tools from a fresh ``tools/list`` that are safe to cache, dropping
	the ones the MCP spec says a client must not keep and logging one line per drop.

	HARD DROP (removed from the cache): a tool whose name is empty, longer than 128
	characters, or carries a control character; a duplicate name; and, a spec MUST, a
	tool whose ``inputSchema`` has an invalid ``x-mcp-header`` annotation
	(``mcp_wire.header_annotation_error`` set), which makes the whole tool definition
	invalid. The recommended tool-name character set (``mcp_wire.TOOL_NAME_RE``) is
	only a SHOULD, so a name outside it is KEPT and merely flagged. One warning per
	dropped or flagged tool, with the name and reason, via
	``frappe.logger("jarvis.connectors")`` (guarded: a logger that cannot write must
	never fail the probe that produced the list). Applied before the merge and before the
	cache write, so a bad tool never reaches ``allowed_actions`` or ``tools_cache``."""
	kept: list[dict] = []
	seen: set[str] = set()
	for tool in tools:
		if not isinstance(tool, dict):
			continue
		name = str(tool.get("name") or "")
		if not name:
			_warn("connector tool dropped: empty name")
			continue
		if len(name) > 128:
			_warn(f"connector tool {name[:64]!r} dropped: name longer than 128 characters")
			continue
		if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
			# The name itself is unsafe to log, so it is deliberately not interpolated.
			_warn("connector tool dropped: name contains control characters")
			continue
		if name in seen:
			_warn(f"connector tool {name!r} dropped: duplicate name")
			continue
		schema_error = mcp_wire.header_annotation_error(tool.get("inputSchema"))
		if schema_error:
			_warn(f"connector tool {name!r} dropped: invalid tool schema ({schema_error})")
			continue
		if not mcp_wire.TOOL_NAME_RE.match(name):
			_warn(f"connector tool {name!r} kept but name is outside the recommended character set")
		seen.add(name)
		kept.append(tool)
	return kept


def _warn(message: str) -> None:
	"""One warning line that can never raise into the caller: ``frappe.logger`` itself
	fails without a writable log directory (see ``refresh.after_call``)."""
	try:
		frappe.logger("jarvis.connectors").warning(message)
	except Exception:
		pass


def persist_probe_result(doc, result, now, *, can_write: bool, background: bool = False):
	"""Write a broker probe ``result`` onto ``doc`` and return
	``(response_envelope, wrote)``. ``wrote`` is True when a DB write happened, so the
	SPA Test-button caller can issue its ONE explicit commit exactly where it always
	has; this helper NEVER commits itself (a background refresh job is committed by the
	worker, and a stray commit here would break the standing no-commit-in-app-code rule).

	On SUCCESS it stores ``tools_cache``, ``tools_cached_at``, ``tools_ttl_ms``,
	``mcp_protocol_version`` and ``last_test_status="Passed"``/``last_test_at``, and
	MERGES the ``allowed_actions`` table (see ``_merge_allowed_actions``), after
	:func:`sanitize_tools` has dropped any unsafe tools. On FAILURE it moves only
	``last_test_status="Failed"``/``last_test_at`` and leaves any prior good cache alone.

	``background`` is the daily/after-call refresh path: it NEVER flips a connector to
	Failed (a transient re-probe failure must not disable it tenant-wide via
	``call_connector``'s readiness guard, so the background path writes only on
	success). A read-only caller (``can_write`` False) causes no write at all."""
	if not result.get("ok"):
		error = result.get("error") or {"code": "unknown_error", "message": "The connection test failed."}
		# circuit_open / at_capacity are guard / transient-load signals, not a health
		# measurement (the probe never ran), so they never flip last_test_status to
		# Failed and disable the connector tenant-wide. A background refresh never flips
		# Failed either (see the docstring).
		transient = error.get("code") in {"circuit_open", "at_capacity"}
		if can_write and not background and not transient:
			frappe.db.set_value(
				CONNECTOR,
				doc.name,
				{"last_test_status": "Failed", "last_test_at": now},
				update_modified=False,
			)
			return {"ok": False, "error": error}, True
		return {"ok": False, "error": error}, False

	tools = sanitize_tools(result.get("tools") or [])
	merged = _merge_allowed_actions(doc.get("allowed_actions") or [], tools)
	wrote = False
	if can_write:
		frappe.db.set_value(
			CONNECTOR,
			doc.name,
			{
				"tools_cache": frappe.as_json({"tools": tools}),
				"tools_cached_at": now,
				# Empty version string means the legacy handshake; ttl 0 means "no hint".
				"mcp_protocol_version": result.get("protocol_version") or "",
				# Clamp to a signed 32-bit MariaDB Int: a server sending a larger ttlMs
				# (or a negative one) must not overflow the column and 500 the write.
				"tools_ttl_ms": max(0, min(cint(result.get("tools_ttl_ms")), 2**31 - 1)),
				"last_test_status": "Passed",
				"last_test_at": now,
			},
			update_modified=False,
		)
		_replace_allowed_actions(doc.name, merged)
		wrote = True
	scopes = _card_scopes(doc)
	return {
		"ok": True,
		"tools": [
			{
				"action": m["action"],
				"allowed": bool(m["allowed"]),
				"read_only": bool(m["read_only"]),
				"destructive": bool(m["destructive"]),
				"description": m["description"],
				# False only when the sign-in is known not to cover it: the broker
				# refuses such a call (scope_not_granted), so the card greys it out.
				"granted": scope_access.covers(doc.get("preset"), m["action"], scopes) is not False,
			}
			for m in merged
		],
	}, wrote


def _card_scopes(doc) -> str:
	"""What the vendor granted the current user, the scopes the permissions card
	is checked against. Blank (unknown, nothing greyed out) before a sign-in or
	when the sign-in recorded no grant, as the broker treats it."""
	if not oauth.is_oauth(doc):
		return ""
	return mcp_oauth_store.granted_scopes([doc.name], frappe.session.user).get(doc.name, "")


# --------------------------------------------------------------------------- #
# 1. list
# --------------------------------------------------------------------------- #
@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_connectors() -> dict:
	"""``{oauth_redirect_uri, catalog, shared, mine}``.
	``frappe.get_list`` (not ``get_all``) so ``connector_query_conditions`` scopes
	the query the same way the Desk list view is scoped: every Shared row plus the
	caller's own Personal rows, nothing more. Never selects ``credential``.

	``oauth_redirect_uri`` is the site-wide, non-secret callback address (see
	:func:`oauth_redirect_uri`), shipped unconditionally so the SPA can show a
	bring-your-own-app preset's "register your app" step BEFORE any row exists,
	not only after a row's own ``_oauth_status``/``_mcp_oauth_status`` carries it.

	``catalog`` is the in-app provider list (public fields only, no ``base_url``,
	no secrets, disabled entries absent, including the presets the operator
	switched off via ``jarvis.connector_catalogue``, except the ones it marked "Coming soon":
	those stay, flagged ``coming_soon: true``, and cannot be added) the SPA builds its
	preset picker, logos, hints, help links and per-preset flow from, so the flow a preset takes is
	decided once, here, rather than duplicated in the client."""
	connector_catalogue.sync_fleet_oauth_if_stale(max_age_seconds=120)
	rows = frappe.get_list(
		CONNECTOR,
		fields=[
			"name",
			"key",
			"label",
			"preset",
			"base_url",
			"scope",
			"enabled",
			"auth_method",
			"mcp_oauth_client",
			"last_test_status",
			"last_test_at",
		],
		# Administrator bypasses connector_query_conditions, so this keeps other
		# users' Personal rows out of the SPA for them too (Desk is the admin view).
		or_filters=[["scope", "=", "Shared"], ["owner", "=", frappe.session.user]],
		order_by="scope asc, label asc",
	)
	summaries = _action_summaries([r["name"] for r in rows])

	shared: list[dict] = []
	mine: list[dict] = []
	for row in rows:
		row["allowed_actions"] = summaries.get(row["name"], _action_summary(0, 0))
		row["last_test_at"] = str(row["last_test_at"]) if row.get("last_test_at") else None
		# Normalize to the same shape _connector_summary returns (bool/""), not
		# frappe.get_list's raw int/None - one shape for both response paths.
		row["enabled"] = bool(row["enabled"])
		row["last_test_status"] = row.get("last_test_status") or ""
		row["auth_method"] = row.get("auth_method") or "API Key"
		row["auth_class"] = _auth_class(row.get("preset") or "")
		if row["auth_method"] == oauth.OAUTH_AUTH_METHOD:
			row.update(_oauth_status(row))
		# The engine link is an internal - never shipped to the SPA.
		row.pop("mcp_oauth_client", None)
		(shared if row["scope"] == "Shared" else mine).append(row)

	return {
		"oauth_redirect_uri": oauth_redirect_uri(),
		"catalog": connector_catalogue.public_catalog(),
		"shared": shared,
		"mine": mine,
	}


# --------------------------------------------------------------------------- #
# 2. add
# --------------------------------------------------------------------------- #
@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def add_connector(
	preset: str,
	base_url: str = "",
	scope: str = "",
	credential: str = "",
	label: str | None = None,
	key: str | None = None,
	auth_method: str = "API Key",
	enabled: int = 1,
) -> dict:
	"""Create a connector. Never marks it Passed — a fresh row's
	``last_test_status`` is blank by field default, and only ``test_connector``
	may ever set it to Passed. ``doc.insert()`` runs WITHOUT
	``ignore_permissions``, so both the plain create-role check and the
	controller's ``_guard_shared_scope`` (only the admin tier may create a
	Shared row) apply exactly as they do from the Desk — a plain user asking
	for ``scope="Shared"`` fails cleanly with the controller's own
	``frappe.PermissionError``, not a custom message here.

	``label`` is OPTIONAL: the SPA no longer asks for a name, so when it is
	omitted the display label is derived here — the preset's own name for a
	built-in preset, or the base URL's hostname for a Custom URL. ``key`` (the
	uniqueness slug the agent passes) is likewise derived: the preset's fixed
	key, or a slug of the Custom URL host. Uniqueness is then enforced on that
	key by the controller (one per app for Shared, one per app per user for
	Personal), so a user cannot connect the same app twice.

	``auth_method`` picks the connection method: "OAuth" IGNORES the
	``credential`` argument entirely (nothing is ever stored in the Password field
	for an OAuth row) and sets the backing link up SERVER-SIDE - a caller can ask
	for OAuth but can never name or steer what backs it. "API Key" is the shipped,
	unchanged behaviour, and an ``open`` preset needs no credential at all (the
	broker sends no Authorization header when the credential is empty).

	``enabled`` defaults to 1 (the shipped behaviour). The dialog passes ``enabled=0``
	when it creates the row on the "Sign in" press, so a half-made Shared row is not
	visible to other users until Save turns it on; the value is coerced with ``cint``
	and clamped to 0/1. ``update_connector`` is what later flips it back on.

	Every OAuth-capable preset uses the sign-in engine (see the module docstring):
	a ``dcr``/``static`` preset and a Custom URL row get an ``MCP OAuth Client``
	via :func:`_setup_mcp_oauth_client`. A bring-your-own-app static preset that
	pins its endpoints (GitHub) is seeded straight from the catalog with no
	discovery; every other row runs discovery, the only difference being WHICH
	address it runs against: the catalog's pinned one for a preset, the caller's
	for a Custom URL. A ``token``/``open`` preset has no sign-in and is refused
	before anything is created."""
	label = (label or "").strip()
	preset = (preset or "").strip()
	scope = (scope or "").strip()
	auth_method = (auth_method or "API Key").strip()
	credential = credential or ""

	if preset not in _PRESETS:
		frappe.throw(
			_(
				"The connector was not added because that app is not in the list. Reload the page and pick again."
			)
		)
	if connector_catalogue.is_disabled(preset):
		# The operator switched this preset off fleet-wide. Refused again in the
		# connector controller so a raw DocType insert cannot slip past.
		frappe.throw(connector_catalogue.refusal_message(preset))
	if scope not in _SCOPES:
		frappe.throw(_("Scope must be Shared or Personal."))
	if auth_method not in _AUTH_METHODS:
		frappe.throw(_("The connector was not added. Choose a key or a sign-in for it."))
	if auth_method == oauth.OAUTH_AUTH_METHOD and not _uses_discovery_engine(preset):
		# A key-only or no-credential app has no sign-in to start, so there is
		# nothing to route this to. Refused HERE, before anything is created or any
		# request leaves, and refused again in the connector controller so a raw
		# DocType write cannot take the shortcut this rejects.
		frappe.throw(_("The connector was not added. This app connects with a key, not a sign-in."))
	if auth_method != oauth.OAUTH_AUTH_METHOD and not connector_catalogue.accepts_key(preset):
		# Its server takes only its own sign-in tokens (catalog accepts_key=False, or the
		# operator switched the key option off), so a pasted key is refused. Refused here and
		# again in the controller.
		frappe.throw(_("The connector was not added. This app connects with a sign-in, not a key."))

	if preset == catalog.CUSTOM_URL:
		resolved_base_url = (base_url or "").strip()
		host = (urlparse(resolved_base_url).hostname or "").strip()
		resolved_key = (key or _slug(host)).strip()
		resolved_label = label or host or _("Custom connector")
	else:
		# Presets are pinned to the vendor's own endpoint — a caller's base_url
		# is ignored entirely for anything but Custom URL.
		resolved_base_url = _PRESET_BASE_URLS[preset]
		resolved_key = (key or _PRESET_KEYS.get(preset) or "").strip()
		resolved_label = label or preset

	doc_fields = {
		"doctype": CONNECTOR,
		"key": resolved_key,
		"label": resolved_label,
		"preset": preset,
		"base_url": resolved_base_url,
		"scope": scope,
		"auth_method": auth_method,
		"enabled": 1 if cint(enabled) else 0,
	}
	engine_oauth = auth_method == oauth.OAUTH_AUTH_METHOD and _uses_discovery_engine(preset)
	# A bring-your-own-app static preset (GitHub) or a preset Fleet signs in to seeds
	# its client straight from the catalog and makes NO outbound request, so it must
	# not spend the outbound slot.
	seeds_from_catalog = engine_oauth and (
		_catalog_seed_provider(preset) is not None or connector_catalogue.fleet_oauth_for(preset) is not None
	)
	if engine_oauth:
		# Discovery below is real egress, to a host the CALLER chose on the Custom
		# URL path and to a vendor on the preset path, so it is rate limited exactly
		# like the Test button either way. Without the gate the discovery endpoint is
		# an unmetered outbound-request amplifier for any Jarvis User. The seeding
		# branch makes no request, so it is deliberately NOT metered - metering it
		# would let a slow trickle of catalog-seeded creates lock a user out of the
		# Test button and real sign-ins.
		if not seeds_from_catalog and _over_test_rate_limit(frappe.session.user):
			frappe.throw(_("Too many attempts in a short time. Wait a minute, then try again."))
		doc_fields["credential"] = ""
	else:
		doc_fields["credential"] = credential

	doc = frappe.get_doc(doc_fields)
	doc.insert()
	if engine_oauth:
		_setup_mcp_oauth_client(doc)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- GET request writes
	return _connector_summary(doc)


def _setup_mcp_oauth_client(doc) -> None:
	"""Discover ``doc``'s sign-in service, self-register with it when it supports
	that, and store the result as the row's ``MCP OAuth Client``.

	Discovery runs against ``doc.base_url``, which by this point is ALREADY the
	resolved address: the catalog's pinned endpoint for a preset, the caller's own
	only for a Custom URL. Nothing here re-reads a caller-supplied URL, so a
	preset row can never be discovered - or later signed in - against an address
	its caller named.

	TIME. This is the slowest thing the connectors API does, and every second of it
	is a held worker. The ceiling is deliberate and arithmetic, and WALL-CLOCK
	(``ssrf.open_pinned_request`` clamps DNS, connect and header wait to one
	deadline per hop; ``mcp_oauth.transport._read_capped`` reads the body one
	syscall at a time under the same deadline): ``mcp_oauth.discovery.RUN_TOTAL_TIMEOUT_S`` (45s) for the
	whole discovery run, up to seven hops inside it, plus
	``transport.TOKEN_TOTAL_TIMEOUT_S`` (10s) for the registration POST - 55s worst
	case, with at most ``transport.MAX_REDIRECTS`` (2) redirects per hop, well under
	gunicorn's 120s. The rate limit above is what stops a caller from queueing
	several of those at once.

	ORDER MATTERS. This runs AFTER the insert so every cheap gate has already run
	- the Shared-scope permission check, key uniqueness.
	Those are the likely failures and none of them should cost an outbound
	request first; in particular, registering before the permission check would
	let any Jarvis User drive registration POSTs at an arbitrary host by asking
	for a Shared row they cannot create. If discovery then fails, the row just
	created is removed rather than left behind as an unusable connector.

	The link is written with ``frappe.db.set_value`` because the client cannot
	exist before the connector it points at: this is the second half of ONE
	create, not a user-initiated edit, and must not re-run the row's validation.

	BRING-YOUR-OWN-APP STATIC: a static preset whose sign-in service publishes no
	discovery document declares its endpoints in the catalog (GitHub). For it,
	discover() cannot run and MUST be skipped - the client is seeded straight from
	the pinned, reviewed catalog values, making NO outbound request at all. Every
	other row (a self-registering ``dcr`` preset, a static preset that publishes
	metadata, or a Custom URL) keeps the discover() path unchanged.

	ALL-OR-NOTHING: either half - the catalog seed or discovery/registration - is
	wrapped, so a failure AFTER the row was inserted removes the row rather than
	leaving a half-created, unusable connector behind. ANY failure counts, not just
	the engine's own ``OAuthError``: a client insert that fails (a DB fault, a value
	too long for its column) is as much a dead end as a failed discovery."""
	preset = (doc.get("preset") or "").strip()
	fleet_meta = connector_catalogue.fleet_oauth_for(preset)
	provider = _catalog_seed_provider(preset)
	try:
		if fleet_meta is not None:
			_seed_fleet_client(doc, fleet_meta)
		elif provider is not None:
			_seed_static_client_from_catalog(doc, provider)
		else:
			_discover_and_save_client(doc)
	except Exception as exc:
		message = _setup_failure_message(exc)
		_discard_connector(doc)
		frappe.throw(message)


def _setup_failure_message(exc: Exception) -> str:
	"""The friendly sentence for a sign-in setup (create or self-heal) that failed.
	The engine's own ``OAuthError`` is an expected refusal and carries the
	provider's reason. Anything else is a fault, so its cause is logged (never the
	row's credentials) and the person reads the generic sentence, not an exception
	class name. A fault raised through ``frappe.throw`` (Frappe's own "will get
	truncated" check is one) has already queued its raw text as a server message,
	and the SPA shows the FIRST one, so the queue is cleared here."""
	if isinstance(exc, mcp_oauth.OAuthError):
		return _oauth_error_message(exc.code, exc.detail)
	frappe.logger("jarvis.connectors").warning("connector sign-in setup failed", exc_info=exc)
	frappe.clear_messages()
	return _oauth_error_message("")


def _discover_and_save_client(doc) -> None:
	"""Discover ``doc``'s sign-in service, self-register with it when it supports
	that, and store the result as the row's ``MCP OAuth Client``. Raises
	``mcp_oauth.OAuthError`` on any discovery/registration failure and leaves the
	row untouched - the CALLER decides whether a failure deletes the row (a fresh
	create) or keeps it (a self-heal on an existing row).

	The link is written with ``frappe.db.set_value`` because the client cannot exist
	before the connector it points at: this is a second write on ONE create/heal,
	not a user-initiated edit, and must not re-run the row's validation."""
	found = mcp_oauth.discover(
		doc.base_url, transport=MCP_OAUTH_TRANSPORT, egress_allowed=broker._egress_allowed
	)
	scope = _requested_scope(found)
	if found.registration_endpoint:
		redirect_uri = oauth_redirect_uri()
		creds = mcp_oauth.register_dynamic(
			found.registration_endpoint,
			redirect_uri=redirect_uri,
			scope=scope,
			client_name=_dcr_client_name(redirect_uri),
			transport=MCP_OAUTH_TRANSPORT,
			supported_auth_methods=(found.raw_as_metadata or {}).get("token_endpoint_auth_methods_supported"),
			egress_allowed=broker._egress_allowed,
		)
	else:
		# No self-registration on offer: park a static client with no client_id until
		# an administrator registers this workspace at the provider and fills it in
		# via set_oauth_client_credentials.
		creds = mcp_oauth.static_client("")
	client = mcp_oauth_store.save_client(doc.name, found, creds, scope)
	frappe.db.set_value(CONNECTOR, doc.name, "mcp_oauth_client", client.name, update_modified=False)
	doc.mcp_oauth_client = client.name


def _discard_connector(doc) -> None:
	"""Remove a just-created connector whose sign-in setup failed, so a failed setup
	never leaves a half-created, unusable row behind. Only ever called from the
	CREATE path (:func:`add_connector`), never from a self-heal on an existing row."""
	frappe.delete_doc(CONNECTOR, doc.name, ignore_permissions=True, force=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist discard before raise


def _ensure_mcp_oauth_client(doc, *, allow_fleet: bool = True) -> None:
	"""Make an existing OAuth row that carries no ``mcp_oauth_client`` usable again,
	IN PLACE - never deleting the row. Raises when it cannot set one up (the engine's
	``OAuthError``, or a failed client save); the caller keeps the row and surfaces a
	friendly error via :func:`_setup_failure_message`.

	Three cases, in order:

	  * the client doc already exists (only its link was lost) - rewrite the link and
	    stop. This is what makes the heal IDEMPOTENT: ``mcp_oauth_store.save_client``
	    overwrites ``client_id`` (it guards only the password fields), so re-seeding
	    over a client whose admin already pasted an id/secret would wipe the id and
	    strand the row. Never re-seed over an existing client.
	  * a bring-your-own-app static preset with no client - SEED from the catalog,
	    no network (the customer pastes their id/secret next).
	  * every other discovery-engine preset - run the same discovery add_connector
	    runs, against the row's already-resolved address."""
	existing = mcp_oauth_store.client_for(doc.name)
	if existing is not None:
		# Relink ONLY while the client still describes this row's address. The
		# controller pins every ORM link write to the row's canonical resource; a
		# db.set_value relink must not be the one path around that pin (a raw write
		# can null the link and re-point base_url in a single save).
		from jarvis.connectors.mcp_oauth import canonical_resource

		try:
			same = canonical_resource(existing.get("resource") or "") == canonical_resource(
				doc.base_url or ""
			)
		except ValueError:
			same = False
		if not same:
			raise mcp_oauth.OAuthDiscoveryError(
				"client_address_mismatch", "This connector's address changed. Remove it and add it again."
			)
		frappe.db.set_value(CONNECTOR, doc.name, "mcp_oauth_client", existing.name, update_modified=False)
		doc.mcp_oauth_client = existing.name
		return
	preset = (doc.get("preset") or "").strip()
	fleet_meta = connector_catalogue.fleet_oauth_for(preset) if allow_fleet else None
	if fleet_meta is not None:
		_seed_fleet_client(doc, fleet_meta)
		return
	provider = _catalog_seed_provider(preset)
	if provider is not None:
		_seed_static_client_from_catalog(doc, provider)
		return
	_discover_and_save_client(doc)


def _requested_scope(found) -> str:
	"""The permissions to ask for: what the connector's own challenge named when
	it named any (least privilege - the server is stating what THIS resource
	needs), else everything its sign-in service advertises."""
	if found.challenge_scope:
		return found.challenge_scope
	return " ".join(found.scopes_supported or [])


def _brand_name() -> str:
	"""The tenant's white-label assistant name, same field and fallback every
	other server-side reader uses (``www/jarvis.py``, ``pwa.py``): the
	non-secret ``Jarvis Settings.agent_name``, or "Jarvis" when unset.
	``cache=False`` - a name set moments ago (Settings -> Branding) must show up
	in the very next registration, not a request-local value read before it."""
	return (frappe.db.get_single_value(SETTINGS, "agent_name", cache=False) or "").strip() or "Jarvis"


def _dcr_client_name(redirect_uri: str) -> str:
	"""The RFC 7591 ``client_name`` to register with: some servers (Atlassian,
	at least) answer a body with none with a bare HTTP 400, so this is always
	sent. "<brand> <host>" so the provider's own app-management screen shows
	which tenant a registration belongs to, not an identical "Jarvis" across
	every tenant that self-registers there.

	Letters, digits, spaces and hyphens only: Calendly refuses any other
	character in a name (a dot or a bracket included), and a plain name reads
	the same everywhere. The host's dots become hyphens; a brand that cleans to
	nothing (all non-ASCII) falls back to "Jarvis"."""
	brand = _client_name_part(_brand_name()) or "Jarvis"
	host = _client_name_part((urlparse(redirect_uri).hostname or "").replace(".", "-"))
	return f"{brand} {host}" if host else brand


def _client_name_part(text: str) -> str:
	"""``text`` with every character outside ``[A-Za-z0-9 -]`` dropped and runs of
	spaces or hyphens collapsed to one."""
	kept = _CLIENT_NAME_DROP_RE.sub("", text)
	return _CLIENT_NAME_RUNS_RE.sub(lambda run: run.group(0)[0], kept).strip(" -")


def _provider_declares_endpoints(provider) -> bool:
	"""True when a catalog provider pins its own sign-in endpoints, so its client
	can be seeded without discovery. All three are required together - a
	half-declared provider is a catalog bug, not a seedable one."""
	return bool(provider and provider.issuer and provider.authorization_endpoint and provider.token_endpoint)


def _catalog_seed_provider(preset: str):
	"""The catalog provider for ``preset`` when it is a bring-your-own-app static
	provider that pins its own sign-in endpoints (so its client is SEEDED from the
	catalog with no discovery and no outbound request), else ``None``. The ONE
	predicate the rate-limit gate, the create-time setup and the self-heal all
	share, so they cannot drift on which presets skip discovery."""
	provider = catalog.by_name(preset) if preset else None
	if catalog.auth_of(preset) == catalog.AUTH_STATIC and _provider_declares_endpoints(provider):
		return provider
	return None


def _seed_static_client_from_catalog(doc, provider) -> None:
	"""Seed ``doc``'s ``MCP OAuth Client`` from the catalog's pinned endpoints, for
	a bring-your-own-app static provider. NO discover() runs and NO request leaves:
	the endpoints are reviewed catalog constants, so the synthetic Discovery is
	built from them directly (registration_endpoint None, ``iss`` param support
	False via an empty metadata snapshot, resource = canonical base_url,
	resource_declared = the base_url verbatim, scope = the catalog default).
	``mcp_oauth_store.discovery_from_client`` rebuilds exactly this for connect,
	exchange and refresh.

	The client is seeded with an EMPTY client_id: the customer registers their own
	app at the vendor and pastes the id/secret via ``set_oauth_client_credentials``,
	which is why the row reads ``needs_static_client`` until they do."""
	resource = mcp_oauth.canonical_resource(doc.base_url)
	scope = (provider.scopes or "").strip()
	discovery = mcp_oauth.Discovery(
		resource=resource,
		resource_declared=doc.base_url,
		authorization_servers=[provider.issuer],
		scopes_supported=[],
		issuer=provider.issuer,
		authorization_endpoint=provider.authorization_endpoint,
		token_endpoint=provider.token_endpoint,
		registration_endpoint=None,
		raw_as_metadata={},
		challenge_scope=scope or None,
	)
	client = mcp_oauth_store.save_client(doc.name, discovery, mcp_oauth.static_client(""), scope)
	frappe.db.set_value(CONNECTOR, doc.name, "mcp_oauth_client", client.name, update_modified=False)
	doc.mcp_oauth_client = client.name


def _seed_fleet_client(doc, fleet_meta: dict) -> None:
	"""Seed ``doc``'s ``MCP OAuth Client`` in ``fleet`` mode. It holds no credentials:
	Fleet signs the user in, keeps the tokens and fixes the scopes. The catalog's
	issuer and scopes are stored only so the row reads like any other sign-in."""
	provider = catalog.by_name((doc.get("preset") or "").strip())
	scope = (provider.scopes or "").strip() if provider else ""
	discovery = mcp_oauth.Discovery(
		resource=mcp_oauth.canonical_resource(doc.base_url),
		resource_declared=doc.base_url,
		authorization_servers=[provider.issuer] if provider and provider.issuer else [],
		scopes_supported=[],
		issuer=(provider.issuer if provider else "") or "",
		authorization_endpoint=(provider.authorization_endpoint if provider else "") or "",
		token_endpoint=(provider.token_endpoint if provider else "") or "",
		registration_endpoint=None,
		raw_as_metadata={},
		challenge_scope=scope or None,
	)
	client = mcp_oauth_store.save_client(
		doc.name, discovery, mcp_oauth.fleet_client(fleet_meta["app_key"]), scope
	)
	frappe.db.set_value(CONNECTOR, doc.name, "mcp_oauth_client", client.name, update_modified=False)
	doc.mcp_oauth_client = client.name


class SignsOutOthersError(frappe.ValidationError):
	"""A switch of the sign-in app would sign other people out. The SPA asks the
	caller to confirm, then sends the switch again with ``sign_out_others``."""


def _refuse_signing_out_others(doc, *, fleet_only: bool, confirmed: bool) -> None:
	"""Refuse a switch that drops other people's sign-ins on ``doc`` unless the caller
	confirmed it. Call it under the registration lock, so the count is current."""
	if confirmed:
		return
	filters = {"connector": doc.name, "user": ("!=", frappe.session.user)}
	if fleet_only:
		filters["fleet_connection"] = ("is", "set")
	count = len(frappe.db.get_values(mcp_oauth_store.TOKEN_DT, filters, "name", for_update=True))
	if count == 1:
		frappe.throw(_("1 other person signed in to this app will be signed out."), SignsOutOthersError)
	if count:
		frappe.throw(
			_("{0} other people signed in to this app will be signed out.").format(count), SignsOutOthersError
		)


def _retire_fleet_client(doc, *, sign_out_others: bool) -> None:
	"""Replace ``doc``'s ``fleet`` client with the preset's bring-your-own-app client,
	when the customer saves their own app's credentials. Every user's Fleet sign-in
	on the row goes with it (released on Fleet), and the row is re-seeded as a fresh
	static row would be. A failure leaves the row without a client, which the next
	connect self-heals."""
	if mcp_oauth_store.lock_registration_mode(doc.name) != "fleet":
		return
	_refuse_signing_out_others(doc, fleet_only=True, confirmed=sign_out_others)
	client = mcp_oauth_store.client_for(doc.name)
	mcp_oauth_store.drop_fleet_tokens(doc.name)
	frappe.db.set_value(CONNECTOR, doc.name, "mcp_oauth_client", None, update_modified=False)
	doc.mcp_oauth_client = None
	frappe.delete_doc(mcp_oauth_store.CLIENT_DT, client.name, ignore_permissions=True, force=True)
	try:
		_ensure_mcp_oauth_client(doc, allow_fleet=False)
	except Exception:
		frappe.logger("jarvis.connectors").warning("re-seeding a retired fleet client failed", exc_info=True)


# --------------------------------------------------------------------------- #
# 3. test
# --------------------------------------------------------------------------- #
@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def test_connector(name: str) -> dict:
	"""Run initialize + tools/list through ``broker.test_connector`` and, when the
	caller has WRITE permission, persist the outcome: on success write
	``tools_cache`` + ``last_test_status="Passed"`` and MERGE the ``allowed_actions``
	table (see ``_merge_allowed_actions``); on failure move only
	``last_test_status="Failed"`` (an existing good cache from a PRIOR passing test
	is left alone, so a transient failure never wipes a working connector's config).

	A per-user rate limit guards the outbound probe - it is a real network call
	to a user-chosen host, so it must not be spammable.

	Read runs the probe, WRITE persists. Any user who can SEE a connector (a Shared
	one is visible to every tenant user) may run the live health/discovery probe and
	gets the tool list back for display, but a read-only caller causes NO DB write:
	without this a plain reader could flip a Shared connector to
	``last_test_status="Failed"`` and disable it tenant-wide (``call_connector``'s
	readiness guard refuses a non-Passed connector). The parent-field write goes
	through ``frappe.db.set_value`` (the write-only DocType permission a reader lacks
	would block ``doc.save()``), and the ``allowed_actions`` MERGE is a server-derived
	rewrite that can only grant a read-only, non-destructive default or preserve an
	admin's existing choice - never turn ON a write/destructive action.
	"""
	doc = frappe.get_doc(CONNECTOR, name)
	if not doc.has_permission("read"):
		frappe.throw(
			_("You do not have access to this connector. Ask your workspace admin for access."),
			frappe.PermissionError,
		)

	if _over_test_rate_limit(frappe.session.user):
		return {
			"ok": False,
			"error": {
				"code": "rate_limited",
				"message": "Too many connection tests. Please wait a moment and try again.",
			},
		}

	if oauth.is_oauth(doc) and not oauth.resolve_connector_token(doc):
		# Fail BEFORE the outbound probe (and before touching the rate limit's
		# sibling breaker/cap): an unconnected OAuth row has no bearer to test
		# with, and that is a sign-in problem, not a transport/health one. The
		# resolver picks the engine, so this covers both.
		return {
			"ok": False,
			"error": {
				"code": "connector_not_ready",
				"message": "Connect this app first, then test it.",
			},
			**_signed_out(doc),
		}

	# Read runs the probe, WRITE persists: only a writer may flip the stored status
	# or refill the cache, so a reader's probe stays display-only and can never disable
	# a Shared connector tenant-wide. :func:`persist_probe_result` does the writes but
	# never commits; the button owns its ONE explicit commit here, exactly as before.
	can_write = doc.has_permission("write")
	result = broker.test_connector(doc)
	envelope, wrote = persist_probe_result(doc, result, now_datetime(), can_write=can_write)
	if wrote:
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- GET request writes
	if oauth.is_oauth(doc):
		envelope.update(_signin_state(doc, envelope["ok"]))
	return envelope


def _signin_state(doc, ok: bool) -> dict:
	"""The sign-in facts a Test result refreshes in the dialog: whether the grant
	leaves out actions (the "Sign in again" note), or, after a failure, whether the
	sign-in is gone."""
	state = {} if ok else _signed_out(doc)
	if not state:
		client = mcp_oauth_store.client_for(doc.name)
		token = mcp_oauth_store.load_token(doc.name, frappe.session.user)
		if client:
			state = _access_status(doc.get("preset"), _signin_scope(doc, client), token)
	return state


def _signed_out(doc) -> dict:
	"""``{"signed_out": True}`` when the current user's sign-in is gone: the vendor
	revoked it and the broker dropped the token (see ``oauth.recheck_after_rejection``).
	The dialog then resets as it does on Disconnect."""
	if mcp_oauth_store.load_token(doc.name, frappe.session.user) is None:
		return {"signed_out": True}
	return {}


# --------------------------------------------------------------------------- #
# 4. set allowed actions
# --------------------------------------------------------------------------- #
@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_allowed_actions(name: str, actions: str | list) -> dict:
	"""Replace the ``allowed_actions`` table from the user's picker choices.
	``actions`` is typed ``str | list`` (not a bare ``list``) because every
	other list/dict-shaped param in this codebase's whitelisted API is posted
	as a ``JSON.stringify``'d string by the SPA's ``call()`` wrapper (see
	``personalise_api.set_personalisation_settings``'s ``payload`` param) -
	``_parse_json`` below accepts either.

	Only the ``allowed`` bit is trusted from ``actions``
	(``[{"action": str, "allowed": bool}, ...]``); ``read_only``/``destructive``
	are always recomputed from ``tools_cache`` — a client-sent flag for either
	is IGNORED, never stored. An action named by the client that is not in
	``tools_cache`` is rejected outright (test the connector first); an action
	present in the cache but not mentioned by the client keeps its prior
	``allowed`` value (a partial save never silently drops existing grants)."""
	doc = frappe.get_doc(CONNECTOR, name)
	if not doc.has_permission("write"):
		frappe.throw(
			_("You cannot change this connector. Ask your workspace admin to change it."),
			frappe.PermissionError,
		)

	parsed = _parse_json(actions, actions if isinstance(actions, list) else [])
	if not isinstance(parsed, list):
		frappe.throw(_("Provide a list of actions."))

	client_allowed: dict[str, bool] = {}
	for item in parsed:
		if not isinstance(item, dict) or not str(item.get("action") or "").strip():
			frappe.throw(_("Each action must include an action name."))
		client_allowed[str(item["action"]).strip()] = bool(item.get("allowed"))

	cached_tools = _cached_tools(doc)
	cached_names = {t.get("name") for t in cached_tools if t.get("name")}
	unknown = sorted(set(client_allowed) - cached_names)
	if unknown:
		frappe.throw(_("Unknown action(s), test the connector first: {0}.").format(", ".join(unknown)))

	existing_allowed = {c.get("action"): bool(c.get("allowed")) for c in (doc.get("allowed_actions") or [])}
	merged: list[dict] = []
	for tool in cached_tools:
		action = (tool.get("name") or "").strip()
		if not action:
			continue
		read_only, destructive = _tool_flags(tool)
		allowed = (
			client_allowed[action] if action in client_allowed else existing_allowed.get(action, read_only)
		)
		merged.append(
			{
				"action": action,
				"allowed": 1 if allowed else 0,
				"read_only": 1 if read_only else 0,
				"destructive": 1 if destructive else 0,
				"description": _clip((tool.get("description") or "").strip(), _DESC_MAX),
			}
		)

	_replace_allowed_actions(doc.name, merged)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- GET request writes
	return {
		"ok": True,
		"actions": [
			{
				"action": m["action"],
				"allowed": bool(m["allowed"]),
				"read_only": bool(m["read_only"]),
				"destructive": bool(m["destructive"]),
				"description": m["description"],
			}
			for m in merged
		],
	}


# --------------------------------------------------------------------------- #
# 5. update
# --------------------------------------------------------------------------- #
@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def update_connector(
	name: str,
	label: str | None = None,
	base_url: str | None = None,
	credential: str | None = None,
	enabled: int | None = None,
) -> dict:
	"""Edit label/base_url/credential/enabled. ``base_url`` may only change on
	a Custom URL connector (a preset's endpoint is pinned — see
	``add_connector``). An empty/blank ``credential`` means "leave the stored
	one unchanged" (the SPA never round-trips the real secret back to show
	it, so it cannot re-submit it as-is). Changing either the endpoint or the
	credential clears ``last_test_status``/``last_test_at`` — the last test no
	longer proves anything; changing the endpoint ALSO clears
	``tools_cache``/``allowed_actions``, since a cached tool list from a
	different server would just make the broker deny every action as
	``action_unknown`` until the next test, which is more confusing than an
	honest "not tested yet" state."""
	doc = frappe.get_doc(CONNECTOR, name)
	if not doc.has_permission("write"):
		frappe.throw(
			_("You cannot change this connector. Ask your workspace admin to change it."),
			frappe.PermissionError,
		)

	base_url_changed = False
	credential_changed = False

	if label is not None:
		label = label.strip()
		if not label:
			frappe.throw(_("Label cannot be empty."))
		doc.label = label

	if base_url is not None and base_url.strip():
		base_url = base_url.strip()
		# An edit form re-submits every field, including an unchanged base_url -
		# only a REAL change is gated to Custom URL, so re-saving a preset
		# connector's own (already-pinned) URL back at itself is a no-op, not
		# an error.
		if base_url != doc.base_url:
			if doc.preset != "Custom URL":
				frappe.throw(_("Only Custom URL connectors may change their Base URL."))
			if doc.get("mcp_oauth_client"):
				# The stored sign-in was granted FOR this address, by a service this
				# address named. Re-pointing would mean either forwarding that
				# sign-in to a different app (which the resource pin in
				# ``oauth.resolve_mcp_oauth_token`` refuses anyway, leaving the row
				# permanently unusable) or silently re-running discovery against a
				# new host under an existing grant. Neither is safe, so a different
				# address is a different connector.
				frappe.throw(_("Add a new connector to use a different address."))
			doc.base_url = base_url
			base_url_changed = True

	if credential is not None and credential.strip():
		doc.credential = credential.strip()
		credential_changed = True

	if enabled is not None:
		doc.enabled = 1 if cint(enabled) else 0

	if base_url_changed or credential_changed:
		doc.last_test_status = ""
		doc.last_test_at = None
		if base_url_changed:
			# None, not "" - the JSON fieldtype maps to a MariaDB `json` column,
			# which since 10.4.3 carries an implicit CHECK(json_valid(col)); an
			# empty string fails that check on save, NULL does not.
			doc.tools_cache = None
			doc.tools_cached_at = None
			# The negotiated era and its TTL belong to the OLD endpoint; the next
			# Test re-detects them (empty version = legacy handshake).
			doc.mcp_protocol_version = None
			doc.tools_ttl_ms = None
			doc.set("allowed_actions", [])

	doc.save()
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- GET request writes
	return _connector_summary(doc)


# --------------------------------------------------------------------------- #
# 6. delete
# --------------------------------------------------------------------------- #
@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def delete_connector(name: str) -> dict:
	"""Hard delete. ``frappe.delete_doc`` checks the delete permission itself
	(Shared -> admin tier only, Personal -> owner only, per
	``connector_permissions.can_edit_connector``), so a caller without it gets
	a clean ``frappe.PermissionError``."""
	if not frappe.db.exists(CONNECTOR, name):
		frappe.throw(
			_("This connector no longer exists. Go back to the list and pick another."),
			frappe.DoesNotExistError,
		)
	frappe.delete_doc(CONNECTOR, name)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- GET request writes
	return {"ok": True}


# --------------------------------------------------------------------------- #
# 7. OAuth connect / disconnect (OAUTH_CONNECTORS_DESIGN.md §4, §6a, §7)
# --------------------------------------------------------------------------- #
@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def connect_oauth(name: str) -> dict:
	"""Start the sign-in flow for an OAuth connector: return the provider's own
	authorize URL for the SPA to redirect the browser to. The provider's redirect
	back is handled by :func:`mcp_oauth_callback` below, which trades the code for
	tokens and stores them for the current user.

	Connect is PER USER (OAUTH_CONNECTORS_DESIGN.md §6a): each user who wants to use
	a Shared OAuth connector runs their own sign-in.

	Rate limited exactly like the probe and the Test button. Starting a sign-in
	mints server-side state, so an unmetered version is a state-minting loop for any
	user who can see a Shared connector."""
	doc = frappe.get_doc(CONNECTOR, name)
	if not doc.has_permission("read"):
		frappe.throw(
			_("You do not have access to this connector. Ask your workspace admin for access."),
			frappe.PermissionError,
		)

	if not oauth.is_oauth(doc):
		return {"ok": False, "error": {"code": "not_oauth", "message": "This connector doesn't use sign-in."}}

	if _over_test_rate_limit(frappe.session.user):
		return _error("rate_limited", "Too many attempts. Please wait a moment and try again.")

	if not doc.get("mcp_oauth_client") and _uses_discovery_engine(doc.get("preset") or ""):
		# A row that never got a client (a raw insert, or a create whose seed did not
		# run) is not a dead end: seed it from the catalog or discover it now, then
		# proceed. Non-fatal - a discovery failure keeps the row the user already owns
		# and returns a friendly error rather than deleting it. The heal WRITES (a
		# client, a link, maybe a remote registration), so a reader of a Shared row
		# does not get to trigger it.
		if not doc.has_permission("write"):
			return _error("oauth_not_configured", "Ask your admin to finish setup.")
		try:
			_ensure_mcp_oauth_client(doc)
		except Exception as exc:
			return _error("oauth_not_configured", _setup_failure_message(exc))

	if doc.get("mcp_oauth_client"):
		return _connect_mcp_oauth(doc)

	return _error("oauth_not_configured", "This app isn't set up for sign-in yet. Ask your admin.")


def _current_client(doc) -> tuple:
	"""``(client, switched)``: ``doc``'s client, and whether this call switched it to
	Fleet (then it holds the registration lock until a commit). A static client that never got credentials becomes a fleet
	one when Fleet offers the app. A fleet client is never retired here, even when
	Fleet's offer is missing: that can be a switched-off gateway or one bad sync, and
	retiring would delete every user's sign-in. Only saving your own app's details
	retires it (:func:`set_oauth_client_credentials`).

	Choosing the row's sign-in app is set-up work, so only someone who may set up
	sign-in does it (:func:`_may_set_up_signin`); a plain user of a Shared row gets the
	client as it is. The switch runs under the registration lock that saving own-app
	details takes too, and re-reads the client under it: details an admin saved a
	moment ago are never deleted."""
	client = mcp_oauth_store.client_for(doc.name)
	if not _unconfigured_static(client):
		return client, False
	fleet_meta = connector_catalogue.fleet_oauth_for((doc.get("preset") or "").strip())
	if fleet_meta is None or not _may_set_up_signin(doc):
		return client, False
	mcp_oauth_store.lock_registration_mode(doc.name)
	# A locking read sees what another request committed while this one waited.
	client = frappe.get_doc(mcp_oauth_store.CLIENT_DT, doc.name, for_update=True)
	if not _unconfigured_static(client):
		return client, False
	frappe.db.set_value(CONNECTOR, doc.name, "mcp_oauth_client", None, update_modified=False)
	frappe.delete_doc(mcp_oauth_store.CLIENT_DT, client.name, ignore_permissions=True, force=True)
	_seed_fleet_client(doc, fleet_meta)
	return mcp_oauth_store.client_for(doc.name), True


def _unconfigured_static(client) -> bool:
	"""A bring-your-own-app client nobody has given an app's details yet."""
	return (
		client is not None
		and (client.get("registration_mode") or "static") == "static"
		and not (client.get("client_id") or "").strip()
	)


def _connect_through_fleet(doc, client) -> dict:
	"""Start a Fleet sign-in. Fleet shows its confirm page, signs the user in with
	its own app and keeps the tokens. Only ``state`` comes back to this site, with
	the connection name, at :func:`mcp_oauth_callback`."""
	if connector_catalogue.fleet_oauth_for((doc.get("preset") or "").strip()) is None:
		return _error(
			"oauth_not_configured",
			"One-click sign-in is not available right now. Use your own app, or ask your admin.",
		)
	state = secrets.token_urlsafe(32)
	try:
		started = admin_client.oauth_gateway_start_connect(
			preset=(doc.get("preset") or "").strip(),
			user=frappe.session.user,
			tenant_callback_url=oauth_redirect_uri(),
			local_state=state,
		)
	except Exception as exc:
		frappe.logger("jarvis.connectors").warning("Fleet sign-in start failed", exc_info=True)
		return _fleet_start_error(exc)
	confirm_url = started.get("confirm_url") if isinstance(started, dict) else None
	if not confirm_url:
		return _error("oauth_not_configured", "Could not start sign-in through Jarvis Fleet.")
	mcp_oauth_store.put_state(
		state,
		{
			"connector": doc.name,
			"user": frappe.session.user,
			"registration_mode": "fleet",
			"resource": client.get("resource") or "",
		},
	)
	return {"ok": True, "url": confirm_url, "started_at": _utc_iso(now_datetime())}


def _fleet_start_error(exc: Exception) -> dict:
	"""The answer for a Fleet sign-in that could not start. Only admin's own refusal
	is shown as it came. Any other error's text can name the admin URL, so it gets a
	fixed sentence instead."""
	from jarvis.connectors.fleet_proxy import BUSY_MESSAGE, LINK_BROKEN_MESSAGE, UNREACHABLE_MESSAGE
	from jarvis.exceptions import (
		AdminRateLimitedError,
		AdminRejectedError,
		AdminSiteIsCopyError,
		AdminUnreachableError,
		AdminValidationError,
	)

	if isinstance(exc, AdminRateLimitedError):
		return _error("rate_limited", BUSY_MESSAGE)
	if isinstance(exc, AdminValidationError):
		return _error("oauth_not_configured", str(exc) or "Could not start sign-in through Jarvis Fleet.")
	if isinstance(exc, AdminRejectedError) and getattr(exc, "detail", ""):
		return _error("oauth_not_configured", exc.detail)
	if isinstance(exc, AdminSiteIsCopyError):
		return _error("fleet_unreachable", str(exc))  # written for the user
	if isinstance(exc, AdminUnreachableError):
		return _error("fleet_unreachable", UNREACHABLE_MESSAGE)
	# Admin refused this site's credentials, or could not be addressed at all.
	frappe.log_error(title="Fleet sign-in start refused")
	return _error("oauth_not_configured", LINK_BROKEN_MESSAGE)


def _connect_mcp_oauth(doc) -> dict:
	"""Start a discovery-engine sign-in: mint the one-time state, bind everything
	the callback will need to it SERVER-SIDE, and hand back the authorize URL.

	Nothing the callback needs travels in the URL except the opaque ``state``.
	The code verifier, the issuer to validate the response against, the redirect
	URI and the user who started the flow all live in the state record, because
	the callback's own query string is attacker-influenced and may not be trusted
	for any of them."""
	# A parked error from an EARLIER flow (a popup-blocked, same-tab attempt whose
	# failure nothing ever polled) would otherwise be handed to the FIRST poll of this
	# brand-new sign-in and close the vendor tab we are about to open. Discard it here,
	# after the caller's permission checks and before any state is minted, so this flow
	# starts from a clean slate.
	mcp_oauth_store.take_signin_error(doc.name, frappe.session.user)
	client, switched = _current_client(doc)
	if client and client.get("registration_mode") == "fleet":
		if switched:
			# The switch to one click ran under the registration lock. Keep it and release
			# the lock before the Fleet call, which can take seconds: every other sign-in on
			# this row waits for that lock.
			try:
				frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep the switch, release the lock
			except Exception:
				frappe.db.rollback()
				raise
		return _connect_through_fleet(doc, client)
	client_id = (client.get("client_id") or "").strip() if client else ""
	if not client_id:
		return _error("oauth_not_configured", "This app isn't set up for sign-in yet. Ask your admin.")

	state = secrets.token_urlsafe(32)
	code_verifier = mcp_oauth.pkce_new_verifier()
	redirect_uri = oauth_redirect_uri()
	# Two forms of one address, and they are not interchangeable. ``resource`` is
	# the canonical one the token gets PINNED to; ``resource_indicator`` is the
	# app's own wording, which is what goes on the wire (see
	# ``mcp_oauth_store.resource_indicator``).
	resource = client.get("resource") or ""
	indicator = mcp_oauth_store.resource_indicator(client)
	scope = _signin_scope(doc, client)
	mcp_oauth_store.put_state(
		state,
		{
			"connector": doc.name,
			"user": frappe.session.user,
			"code_verifier": code_verifier,
			"issuer": client.get("issuer") or "",
			"iss_param_supported": bool(cint(client.get("iss_param_supported"))),
			"redirect_uri": redirect_uri,
			"resource": resource,
			"resource_indicator": indicator,
			"scope": scope,
		},
	)
	url = mcp_oauth.build_authorize_url(
		mcp_oauth_store.discovery_from_client(client),
		client_id,
		redirect_uri,
		scope=scope,
		resource=indicator,
		state=state,
		code_challenge=mcp_oauth.pkce_challenge(code_verifier),
		# A preset's fixed additions (Google: offline access + forced consent, or no
		# refresh token is issued). Looked up from the reviewed catalog by preset at
		# connect time, never stored; `{}` for a Custom URL row and for every preset
		# that declares none, which sends exactly the request they always did.
		extra_params=catalog.authorize_params_of((doc.get("preset") or "").strip()),
	)
	# ``started_at`` is the server clock at the moment this sign-in began, in the same
	# UTC frame ``oauth_signin_status`` reports ``connected_at`` in. The SPA opens the
	# sign-in tab, then treats the poll as landed only once the stored token's
	# ``connected_at`` is at or after this - so a pre-existing token from an earlier
	# sign-in is never mistaken for the one the user just completed.
	return {"ok": True, "url": url, "started_at": _utc_iso(now_datetime())}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def disconnect_oauth(name: str) -> dict:
	"""End the CURRENT user's sign-in for an OAuth connector by deleting their
	stored tokens. Idempotent - never errors when there was nothing to remove
	(nothing configured, or the user never connected)."""
	doc = frappe.get_doc(CONNECTOR, name)
	if not doc.has_permission("read"):
		frappe.throw(
			_("You do not have access to this connector. Ask your workspace admin for access."),
			frappe.PermissionError,
		)

	if doc.get("mcp_oauth_client") and mcp_oauth_store.delete_token(doc.name, frappe.session.user):
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- GET request writes
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def oauth_signin_status(name: str) -> dict:
	"""Poll the CURRENT user's sign-in state for an OAuth connector. The SPA opens the
	provider sign-in in a NEW tab that renders :func:`mcp_oauth_callback`'s page and
	closes itself, so the original tab learns the outcome only by polling here.

	``{ok: True, connected, connected_at, error}``:
	  * ``connected`` - the current user holds an access token for this connector;
	  * ``connected_at`` - that token document's ``modified`` as a UTC ISO string (the
	    same frame as :func:`connect_oauth`'s ``started_at``), or ``null`` when there is
	    no token or no access token on it;
	  * ``error`` - the friendly reason the LAST callback failed for this (user,
	    connector), read ONCE and cleared (``mcp_oauth_store.take_signin_error``), so a
	    surfaced error never sticks once the pane has shown it.

	Access posture matches :func:`connect_oauth`: read permission on the row is enough,
	so a plain user may poll their own Personal row or a Shared one, and a permission
	failure returns through :func:`_error` rather than raising (a poll gets a clean
	answer, not a 403 to catch). Deliberately NOT metered: this is a cheap read that
	mints nothing and makes no outbound call, and the SPA polls it every couple of
	seconds - sharing ``connect_oauth``'s per-minute bucket would lock the user out of
	Test/Connect mid-flow. A non-sign-in row (key or open) answers a plain
	``connected: false`` with no error."""
	doc = frappe.get_doc(CONNECTOR, name)
	if not doc.has_permission("read"):
		return _error(
			"forbidden", "You do not have access to this connector. Ask your workspace admin for access."
		)

	if not oauth.is_oauth(doc):
		return {"ok": True, "connected": False, "connected_at": None, "error": ""}

	user = frappe.session.user
	error = mcp_oauth_store.take_signin_error(doc.name, user)
	token = mcp_oauth_store.load_token(doc.name, user)
	has_token = mcp_oauth_store.is_signed_in(token)
	connected_at = _utc_iso(token.get("modified")) if has_token else None
	return {"ok": True, "connected": has_token, "connected_at": connected_at, "error": error}


# --------------------------------------------------------------------------- #
# 8. discovery engine: probe, static credentials, callback
#    (MCP_OAUTH_CLIENT_DESIGN.md §2, §5, §6)
# --------------------------------------------------------------------------- #
@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def probe_connector_auth(base_url: str) -> dict:
	"""Ask an address whether it needs a sign-in, and where. Creates NOTHING -
	this is what the SPA calls while the user is still typing a URL, so it can
	say "this app signs you in at github.com" BEFORE anything is saved and before
	the user is sent anywhere. That preview is the confused-deputy defense
	(design section 6): the server the user pasted is what chose that host, so
	the user has to see it.

	``{ok: True, needs_signin: True, signin_host, registration, scopes}`` when the
	address asks for a sign-in; ``{ok: True, needs_signin: False}`` when it does
	not (an address that answers unauthenticated takes a key, or nothing);
	``{ok: False, error}`` when it asks for one but its details cannot be read or
	do not survive the validation gates.

	Gated like the Test button, and for the same reason: it is a real outbound
	call to a host the caller named."""
	base_url = (base_url or "").strip()
	parsed = urlparse(base_url)
	if parsed.scheme not in ("http", "https") or not parsed.netloc:
		return _error("invalid_arguments", "Enter a valid http:// or https:// address.")

	if _over_test_rate_limit(frappe.session.user):
		return _error("rate_limited", "Too many checks. Please wait a moment and try again.")

	try:
		found = mcp_oauth.discover(
			base_url, transport=MCP_OAUTH_TRANSPORT, egress_allowed=broker._egress_allowed
		)
	except mcp_oauth.OAuthDiscoveryError as exc:
		if exc.code == "no_401_challenge":
			# The address served the call without asking for anything, so there is
			# no sign-in to set up. Not a failure - the other kind of connector.
			return {"ok": True, "needs_signin": False}
		return _error(exc.code, _oauth_error_message(exc.code, exc.detail))
	except mcp_oauth.OAuthError as exc:
		return _error(exc.code, _oauth_error_message(exc.code, exc.detail))

	return {
		"ok": True,
		"needs_signin": True,
		"signin_host": _host(found.issuer),
		"registration": "dcr" if found.registration_endpoint else "static",
		"scopes": list(found.scopes_supported or []),
	}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_oauth_client_credentials(
	name: str, client_id: str, client_secret: str = "", sign_out_others: bool = False
) -> dict:
	"""ADMIN ONLY. Supply the credentials an administrator got by registering this
	workspace at a provider by hand - the static path, taken when the provider
	does not set itself up automatically.

	For a Shared row this is admin work: the credentials identify the whole
	workspace to the provider. For a Personal row the owner does it themselves,
	for their own app. A blank ``client_secret`` means "leave the stored one alone",
	the same convention ``update_connector`` uses for a credential, since the SPA
	never round-trips a stored secret back.

	TWO gates, not one. WHO may configure a sign-in: the admin tier for a Shared
	row (these credentials identify the whole workspace), or the OWNER of a
	Personal row (their own app, their own connector - the same trust as pasting
	their own key). WHICH row: the row's own write permission, which
	``connector_permissions`` deliberately keeps owner-only for a Personal row,
	admin tier included (mirroring ``Jarvis Conversation``) - so an admin can
	never plant their own client credentials on another user's private connector
	and receive that user's sign-in, and a Personal row is never a dead end."""
	client_id = (client_id or "").strip()
	if not client_id:
		frappe.throw(_("Enter the ID the provider gave you."))

	doc = frappe.get_doc(CONNECTOR, name)
	_check_may_set_up_signin(doc)
	# Saving credentials means "use our own app": a Fleet client gives way to the
	# bring-your-own-app client these credentials are for.
	_retire_fleet_client(doc, sign_out_others=sign_out_others)
	if not doc.get("mcp_oauth_client") and oauth.is_oauth(doc) and _uses_discovery_engine(doc.preset):
		# The same self-heal connect_oauth does: an OAuth row that never got a client
		# is still configurable here rather than a dead end waiting on an admin. A
		# key row is gated out by is_oauth, so this never discovers for one. A
		# discovery failure keeps the row and surfaces a friendly error. Metered
		# like every other path that can reach out to a host.
		if _over_test_rate_limit(frappe.session.user):
			frappe.throw(_("Too many attempts in a short time. Wait a minute, then try again."))
		try:
			_ensure_mcp_oauth_client(doc, allow_fleet=False)
		except Exception as exc:
			frappe.throw(_setup_failure_message(exc))
	client = mcp_oauth_store.client_for(doc.name) if doc.get("mcp_oauth_client") else None
	if client is None:
		frappe.throw(_("This connector does not use this kind of sign-in."))
	if (client.get("registration_mode") or "static") != "static":
		frappe.throw(_("This app set itself up, so it needs no details from you."))

	client.client_id = client_id
	if client_secret:
		client.client_secret = client_secret
	client.save(ignore_permissions=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- GET request writes
	return _connector_summary(doc)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def use_fleet_signin(name: str, sign_out_others: bool = False) -> dict:
	"""Switch a connector from the customer's own app back to Fleet one-click sign-in,
	the reverse of :func:`set_oauth_client_credentials`, with the same two gates.

	The own app's details are deleted, and with them every user's sign-in made
	with that app on this row: those tokens belong to an app the row no longer uses.
	Nothing changes when Fleet does not offer the app. Idempotent on a Fleet row."""
	doc = frappe.get_doc(CONNECTOR, name)
	_check_may_set_up_signin(doc)
	if not oauth.is_oauth(doc):
		frappe.throw(_("This connector does not use this kind of sign-in."))
	fleet_meta = connector_catalogue.fleet_oauth_for((doc.get("preset") or "").strip())
	if fleet_meta is None:
		frappe.throw(_("One-click sign-in is not available for this app right now."))
	# The same lock a Fleet sign-in and the switch to an own app take.
	if mcp_oauth_store.lock_registration_mode(doc.name) != "fleet":
		_refuse_signing_out_others(doc, fleet_only=False, confirmed=sign_out_others)
		mcp_oauth_store.drop_tokens(doc.name)
		frappe.db.set_value(CONNECTOR, doc.name, "mcp_oauth_client", None, update_modified=False)
		doc.mcp_oauth_client = None
		if frappe.db.exists(mcp_oauth_store.CLIENT_DT, doc.name):
			frappe.delete_doc(mcp_oauth_store.CLIENT_DT, doc.name, ignore_permissions=True, force=True)
		_seed_fleet_client(doc, fleet_meta)
	return _connector_summary(doc)


def _check_may_set_up_signin(doc) -> None:
	"""The two gates on choosing a connector's sign-in app (see
	:func:`set_oauth_client_credentials`): the admin tier or the owner of a Personal
	row, AND the row's own write permission."""
	if not _may_choose_signin_app(doc.scope, doc.owner):
		frappe.throw(
			_("Only a System Manager or Jarvis Admin may set up sign-in for a shared app."),
			frappe.PermissionError,
		)
	if not doc.has_permission("write"):
		frappe.throw(
			_("You cannot change this connector. Ask your workspace admin to change it."),
			frappe.PermissionError,
		)


def _may_set_up_signin(doc) -> bool:
	""":func:`_check_may_set_up_signin` as a yes or no. ``doc`` may be a
	``list_connectors`` row, which has neither ``owner`` nor permissions."""
	if isinstance(doc, Document):
		scope, owner, name = doc.scope, doc.owner, doc.name
	else:
		# A listing row: read the two fields, not the whole document, once per row.
		scope, owner = frappe.db.get_value(CONNECTOR, doc["name"], ["scope", "owner"])
		name = doc["name"]
	return _may_choose_signin_app(scope, owner) and frappe.has_permission(CONNECTOR, "write", name)


def _may_choose_signin_app(scope: str, owner: str) -> bool:
	owns_personal = scope == "Personal" and owner == frappe.session.user
	return owns_personal or has_jarvis_admin_access(frappe.session.user)


def _park_generic_signin_failure(record: dict) -> None:
	"""Park the fixed GENERIC failure sentence for the flow ``record`` belongs to, so
	the original tab's poll resolves with a readable reason once the callback tab has
	closed. Only ever :data:`_SIGNIN_FAILURE_COPY`'s ``denied`` copy, NEVER anything from
	the provider's response, so a mix-up response is never surfaced (RFC 9207) and no
	attacker-influenced text is ever shown. The token-exchange failure is the ONE path
	that parks the provider's own reason instead; it does not go through here."""
	mcp_oauth_store.park_signin_error(
		record.get("connector") or "", record.get("user") or "", _SIGNIN_FAILURE_COPY["denied"]
	)


@frappe.whitelist(methods=["GET"])
@require_jarvis_user
def mcp_oauth_callback(
	code: str | None = None,
	state: str | None = None,
	iss: str | None = None,
	error: str | None = None,
	error_description: str | None = None,
	connection: str | None = None,
) -> None:
	"""The one redirect URI the discovery engine registers. A browser lands here
	from the provider; this trades the authorization code for tokens and sends
	the browser back to the connectors pane.

	LOGIN REQUIRED - deliberately NOT ``allow_guest``. The whole flow is bound to
	the user who started it, so an anonymous hit has nothing to bind to and is
	refused by the framework before this body runs.

	The order of the checks is the security design, not a style choice:

	  1. Consume the state FIRST and destroy it - one callback per Connect,
	     always, including for every failure path below. A replay finds nothing.
	  2. The session user must be the user who started the flow, or a stolen
	     state cannot be redeemed into someone else's account.
	  3. RFC 9207 ``iss`` validation BEFORE any token request (mix-up defense).
	     On mismatch nothing from the response is shown; a GENERIC reason is parked for
	     the starting user's poll, so nothing about the mix-up is ever revealed.
	  4. Only then a provider-reported ``error`` (or a missing code) is turned into a
	     GENERIC result and parked. ``error_description`` is accepted so the URL parses
	     and is then dropped unread, being attacker-influenced text that is never echoed.

	This lands in the NEW tab the SPA opened for the provider, so it renders a small
	self-closing page (:func:`_callback_page`) rather than redirecting into the SPA;
	the SPA learns the real outcome by polling :func:`oauth_signin_status` in the
	original tab. Every page closes that tab. The success and token-exchange-failure
	pages name the connector and the provider's reason; the provider-error and
	iss-mismatch paths, once the state has been matched to the user who started it, park
	the GENERIC reason (never anything from the response, so a mix-up response is still
	never shown, RFC 9207) so the poll resolves instead of hanging on "window closed".
	The expired (no record) and stolen-state (wrong user) paths park nothing at all.

	Nothing secret is ever put in the page or a log line: it carries a connector label
	and a friendly reason, never a token, code or state. And the whole body is wrapped,
	because an exception escaping into Frappe's error page would render a stack trace
	for a URL that carries a live authorization code."""
	try:
		record = mcp_oauth_store.consume_state(state)
		if record is None:
			# No record: an expired or replayed state names no connector or user, so
			# there is nothing a poll could key a parked reason on. Left unparked.
			return _callback_page(reason="expired")
		if record.get("user") != frappe.session.user:
			# A stolen state redeemed by the WRONG session. Parking here would let that
			# session inject a message into the STARTING user's poll, so this path never
			# parks; the starting user's own tab keeps polling until it times out.
			return _callback_page(reason="denied")
		if record.get("registration_mode") == "fleet":
			# Fleet checked the issuer and exchanged the code itself; only the
			# connection name comes back.
			return _finish_fleet_signin(record, state, connection, error)
		try:
			mcp_oauth.validate_iss(iss, record.get("issuer") or "", bool(record.get("iss_param_supported")))
		except mcp_oauth.OAuthError:
			# RFC 9207 mix-up defense: the response's issuer does not match the one this
			# flow started against. Nothing from the response is shown or parked; the
			# starting user (matched just above) gets the GENERIC reason so their tab
			# resolves instead of hanging on "window closed".
			_park_generic_signin_failure(record)
			return _callback_page(reason="denied")
		if error or not code:
			# The user declined or cancelled at the vendor, or it returned no code.
			# The record is matched to this user, so park the GENERIC reason (never the
			# provider's error text) for the poll to surface after this tab closes.
			_park_generic_signin_failure(record)
			return _callback_page(reason="denied")
		try:
			_exchange_and_store(record, code)
		except mcp_oauth.OAuthError as exc:
			# The one failure the user can act on: the provider answered and refused the
			# exchange. Show its friendly sentence with the provider's own reason folded
			# in (escaped), and park the SAME sentence so the original tab's poll can
			# surface it once this tab has closed.
			message = _oauth_error_message(exc.code, exc.detail)
			mcp_oauth_store.park_signin_error(
				record.get("connector") or "", record.get("user") or "", message
			)
			return _callback_page(reason="token_failed", message=message)
		return _callback_page(connector=record.get("connector"))
	except mcp_oauth.OAuthError:
		return _callback_page(reason="denied")
	except Exception:
		frappe.logger("jarvis.connectors").warning("connector sign-in callback failed", exc_info=True)
		return _callback_page(reason="denied")


def _finish_fleet_signin(record: dict, state: str, connection: str | None, error: str | None):
	"""Claim and record the Fleet connection a Fleet sign-in produced. Fleet claims it
	only for this connector's preset, the user who started the flow (already checked
	to be the session user) and this flow's ``state``. ``connection`` comes from the
	URL, so the state is what proves it came from this sign-in. A previous Fleet
	sign-in is then released."""
	if error or not connection:
		_park_generic_signin_failure(record)
		return _callback_page(reason="denied")
	connector = record.get("connector") or ""
	claimed = False
	preset = None
	try:
		preset = frappe.db.get_value(CONNECTOR, connector, "preset")
		reply = admin_client.oauth_gateway_claim_connection(
			connection=connection, preset=preset, user=record["user"], state=state
		)
		claimed = True
		# What the user allowed on the vendor's page, from Fleet. A blank grant reads as
		# "unknown" in the scope gate, which allows every action, so a claim without one
		# is refused: the except below releases the connection Fleet just claimed.
		granted = (reply.get("scopes") if isinstance(reply, dict) else "") or ""
		if not str(granted).strip():
			raise frappe.ValidationError("Jarvis Fleet did not say what this sign-in allows. Sign in again.")
		# Locked after the claim, so no row lock is held across the Fleet call.
		if mcp_oauth_store.lock_registration_mode(connector) != "fleet":
			# Someone switched the connector to its own app while this sign-in was open.
			raise frappe.ValidationError("This connector no longer signs in through Jarvis Fleet.")
		previous = mcp_oauth_store.load_token(connector, record["user"])
		previous_connection = previous.get("fleet_connection") if previous else ""
		mcp_oauth_store.save_fleet_connection(
			connector, record["user"], connection, record.get("resource") or "", str(granted)
		)
		if previous_connection and previous_connection != connection:
			mcp_oauth_store.release_fleet_connection_after_commit(previous_connection)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- GET request writes
	except Exception as exc:
		frappe.logger("jarvis.connectors").warning("recording a Fleet sign-in failed", exc_info=True)
		frappe.db.rollback()
		if claimed:
			# Fleet holds the user's tokens on a claimed connection no row records, so
			# nothing would ever release it. Only one this sign-in claimed: the name
			# comes from the URL, and releasing any other could end someone's sign-in.
			# A job, not a call here: this GET request rolls back, and with it the
			# retry row a failed release would write.
			frappe.enqueue(
				"jarvis.connectors.mcp_oauth_store.release_fleet_connection",
				queue="short",
				connection=connection,
			)
		elif preset and isinstance(exc, AdminAmbiguousError):
			# The claim timed out after Fleet got it, so Fleet may have claimed it. The
			# job claims it again before it releases it, so it never releases one that
			# is not this sign-in's.
			frappe.enqueue(
				"jarvis.connectors.mcp_oauth_store.release_fleet_connection_if_ours",
				queue="short",
				connection=connection,
				preset=preset,
				user=record["user"],
				state=state,
			)
		if isinstance(exc, frappe.ValidationError):
			message = str(exc)  # our own sentence, such as "no longer signs in through Jarvis Fleet"
		else:
			message = _oauth_error_message("token_request_failed", getattr(exc, "detail", "") or "")
		mcp_oauth_store.park_signin_error(connector, record.get("user") or "", message)
		return _callback_page(reason="token_failed", message=message)
	return _callback_page(connector=connector)


def _exchange_and_store(record: dict, code: str) -> None:
	"""Trade the code for tokens and store them for the user who STARTED the flow
	(the record's user, already checked to be the session user), then commit.

	The commit is load-bearing: this is a GET, and Frappe rolls back anything a
	non-state-changing method wrote. Without it the sign-in would appear to work
	and store nothing."""
	connector = record.get("connector") or ""
	client = mcp_oauth_store.client_for(connector)
	if client is None or not (client.get("client_id") or "").strip():
		raise mcp_oauth.OAuthTokenError(
			"oauth_not_configured", "No sign-in is configured for this connector."
		)

	resource = record.get("resource") or client.get("resource") or ""
	token_set = mcp_oauth.exchange_code(
		mcp_oauth_store.discovery_from_client(client),
		mcp_oauth_store.creds_from_client(client),
		code=code,
		code_verifier=record.get("code_verifier") or "",
		# The redirect URI recorded when the flow STARTED, not one rebuilt now:
		# the provider compares it to what it was given, so they must match even
		# if the site's URL changed in between.
		redirect_uri=record.get("redirect_uri") or oauth_redirect_uri(),
		# On the wire: the app's own wording of its address, the same string the
		# authorize request carried. Pinned on the row below: the canonical form.
		resource=record.get("resource_indicator") or mcp_oauth_store.resource_indicator(client),
		transport=MCP_OAUTH_TRANSPORT,
		egress_allowed=broker._egress_allowed,
	)
	mcp_oauth_store.save_token(connector, record["user"], token_set, resource, record.get("scope") or "")
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- GET request writes


#: Generic, protocol-free copy for the failure pages that name no provider reason
#: (an ``expired`` state names no connector; the ``denied`` paths - stolen state,
#: iss mismatch, provider ``error`` - must stay generic). A token-exchange failure
#: overrides this with the provider's own escaped sentence.
_SIGNIN_FAILURE_COPY = {
	"denied": "We could not finish signing you in. Please try connecting again.",
	"expired": "This sign-in took too long to finish. Please start it again.",
}

#: Appended to EVERY callback page, success and failure alike, so the vendor tab the
#: SPA opened closes itself 0.8s after render (long enough to read the outcome). A no-op
#: on a tab the browser will not let a script close (one the user opened by hand), which
#: is why every page still ships the back link. Fixed markup, no interpolation.
_TAB_CLOSE_SCRIPT = "<script>setTimeout(function(){window.close()},800)</script>"


def _signin_failure_body(reason: str | None, message: str | None) -> str:
	"""The escaped body sentence for a failed-sign-in page. A token-exchange failure
	carries the provider's own reason (already folded in by ``_oauth_error_message``);
	every other path uses a fixed generic sentence, so no attacker-influenced text is
	ever shown. The whole sentence is HTML-escaped - the message template renders it
	raw."""
	if reason == "token_failed" and message:
		text = message
	else:
		text = _SIGNIN_FAILURE_COPY.get(reason or "", _SIGNIN_FAILURE_COPY["denied"])
	return html.escape(text)


def _callback_page(
	connector: str | None = None, reason: str | None = None, message: str | None = None
) -> None:
	"""Render the sign-in outcome as a small self-closing web page in the tab the SPA
	opened for the provider, instead of redirecting into the SPA. The SPA polls
	:func:`oauth_signin_status` in the original tab for the real result; this page just
	tells the person what happened and offers a link back.

	Success (``connector`` set, no ``reason``) is green; a failure (any ``reason``) is
	red and its back link drops the ``oauth`` param. BOTH append the same
	``_TAB_CLOSE_SCRIPT`` that closes the tab the SPA opened. EVERYTHING interpolated
	(the connector label, the brand name, a provider detail) is HTML-escaped, because
	the message template renders the body raw; the back link is the fixed
	``_SPA_CONNECTORS_PATH`` with the connector name percent-encoded, never a value taken
	from the callback's own query string."""
	# LOAD-BEARING escape: frappe's ``www/message.html`` renders ``{{ message }}`` with
	# Jinja autoescape OFF, so this ``html.escape`` (and the ones below) is the only thing
	# between an interpolated value and raw HTML in the page. A future "double escaping"
	# cleanup must NOT remove it.
	back_label = f"Back to {html.escape(_brand_name())}"
	if reason is None and connector:
		label = html.escape(frappe.db.get_value(CONNECTOR, connector, "label") or connector)
		body = f"You're connected to {label}. You can close this tab." + _TAB_CLOSE_SCRIPT
		frappe.respond_as_web_page(
			"Connected",
			body,
			indicator_color="green",
			primary_action=_SPA_CONNECTORS_PATH + "&oauth=" + quote(connector, safe=""),
			primary_label=back_label,
		)
		return
	frappe.respond_as_web_page(
		"Sign-in didn't finish",
		_signin_failure_body(reason, message) + _TAB_CLOSE_SCRIPT,
		indicator_color="red",
		primary_action=_SPA_CONNECTORS_PATH,
		primary_label=back_label,
	)
