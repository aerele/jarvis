"""The Frappe side of the spec-compliant sign-in engine: the two DocTypes, the
in-flight auth state, and the translation between stored rows and the pure core
in ``jarvis.connectors.mcp_oauth`` (Phase B of MCP_OAUTH_CLIENT_DESIGN.md).

Everything here is an INTERNAL owned by the ``Jarvis Connector`` row the caller
already holds permissions on. Neither DocType grants the Jarvis User role
anything, so every read/write below runs ``ignore_permissions`` (or goes through
``frappe.db.*``, which never consults permissions) AFTER the caller-level gate
on the connector has run. ``connectors_api`` and ``broker`` are the only callers.

Three responsibilities, in the order they appear below:

  1. **In-flight auth state** - the ``state`` a browser carries to the provider
     and back. Deliberately NOT a DocType: it lives ~10 minutes, must be
     single-use, and must vanish on its own if the user abandons the flow. A
     cache entry does all three; a DocType would need a sweeper and would leave
     a row behind for every abandoned sign-in.
  2. **MCP OAuth Client** - the discovered, validated configuration for one
     connector, plus the client credentials we present to its sign-in service.
  3. **MCP OAuth Token** - one user's tokens for one connector.

``import frappe`` is lazy in every function, matching ``oauth.py``: this module
sits under ``jarvis.connectors``, where only ``broker`` imports frappe at load.
"""

from __future__ import annotations

import json

from jarvis.connectors.mcp_oauth import ClientCreds, Discovery

CLIENT_DT = "MCP OAuth Client"
TOKEN_DT = "MCP OAuth Token"

#: How long a started sign-in stays resumable. Long enough for a user to read a
#: consent screen and pick an account, short enough that an abandoned flow's
#: state is not sitting around.
STATE_TTL_S = 600

_STATE_PREFIX = "jarvis:mcp_oauth_state:"


# --------------------------------------------------------------------------- #
# 1. in-flight auth state (single-use, self-expiring)
# --------------------------------------------------------------------------- #
def put_state(state: str, record: dict) -> None:
	"""Bind ``state`` to the server-side record the callback will need. The
	record carries the code verifier, the issuer to validate the response
	against, and the user who started the flow - none of which may be taken from
	the callback's own query string, which is attacker-influenced."""
	import frappe

	frappe.cache().set_value(_state_key(state), dict(record), expires_in_sec=STATE_TTL_S)


def consume_state(state: str) -> dict | None:
	"""Read and destroy ``state``'s record, returning it only to the caller that
	actually removed the key. Returns ``None`` for an unknown, expired or
	already-consumed state.

	The removal is what makes a callback single-use, so it is an ATOMIC claim
	(redis ``UNLINK`` reports how many keys it actually removed) rather than a
	read-then-delete pair: two replays arriving together would both pass a
	read-then-delete, and only one can win an unlink. If the cache backend has no
	unlink, fall back to the plain delete - a degraded backend must not fail the
	sign-in open."""
	import frappe

	if not state:
		return None
	cache = frappe.cache()
	key = _state_key(state)
	record = cache.get_value(key, expires=True)
	if not _claim(cache, key):
		return None
	return record if isinstance(record, dict) else None


def _state_key(state: str) -> str:
	return _STATE_PREFIX + state


def _claim(cache, key: str) -> bool:
	import frappe

	try:
		made_key = cache.make_key(key)
		removed = cache.unlink(made_key)
		frappe.local.cache.pop(made_key, None)
		return bool(removed)
	except Exception:
		cache.delete_value(key)
		return True


# --------------------------------------------------------------------------- #
# 1b. parked sign-in error (one-shot, self-expiring)
# --------------------------------------------------------------------------- #
#: A failed sign-in callback lands in a NEW browser tab that closes itself, so the
#: original tab never sees why. The reason is parked here, keyed per (connector,
#: user), for the status poll to pick up ONCE and clear. Redis, not a DocType: it
#: is transient, single-read, and must vanish on its own if never polled. Set via
#: ``frappe.cache().set_value``, which namespaces the key per site exactly as
#: ``_state_key`` relies on for the auth state above.
_SIGNIN_ERROR_PREFIX = "jarvis:mcp_oauth_signin_error:"
SIGNIN_ERROR_TTL_S = 600
_SIGNIN_ERROR_MAX_CHARS = 300


def _signin_error_key(connector: str, user: str) -> str:
	return f"{_SIGNIN_ERROR_PREFIX}{connector}:{user}"


def park_signin_error(connector: str, user: str, message: str) -> None:
	"""Park the friendly reason a sign-in callback failed for ``(connector, user)``,
	so the status poll in the original tab can surface it after the callback tab has
	closed. Capped at 300 chars and self-expiring at 10 minutes. A blank connector or
	user is a no-op - there is nothing a poll could key on to read it back."""
	import frappe

	if not connector or not user:
		return
	frappe.cache().set_value(
		_signin_error_key(connector, user),
		(message or "")[:_SIGNIN_ERROR_MAX_CHARS],
		expires_in_sec=SIGNIN_ERROR_TTL_S,
	)


def take_signin_error(connector: str, user: str) -> str:
	"""Read and clear the parked sign-in error for ``(connector, user)``. ONE-SHOT:
	the second read returns ``""``, so a surfaced error never sticks to the pane
	after the user has seen it. ``""`` when nothing is parked."""
	import frappe

	if not connector or not user:
		return ""
	cache = frappe.cache()
	key = _signin_error_key(connector, user)
	message = cache.get_value(key, expires=True)
	cache.delete_value(key)
	return message if isinstance(message, str) else ""


# --------------------------------------------------------------------------- #
# 2. MCP OAuth Client
# --------------------------------------------------------------------------- #
def client_for(connector: str):
	"""This connector's client document, or ``None``. The client is NAMED after
	its connector, so this is a primary-key read, not a search."""
	import frappe

	if not connector or not frappe.db.exists(CLIENT_DT, connector):
		return None
	return frappe.get_doc(CLIENT_DT, connector)


def save_client(connector: str, discovery: Discovery, creds: ClientCreds, scope: str):
	"""Create or refresh ``connector``'s client from a validated discovery result.
	Only ever called with a :class:`Discovery` the core has already run its
	anti-phishing gates over - nothing here re-checks a URL, so nothing here may
	be handed an unvalidated one."""
	import frappe
	from frappe.utils import now_datetime

	fields = {
		"registration_mode": creds.mode,
		"fleet_app_key": creds.fleet_app_key or "",
		"client_id": creds.client_id or "",
		"auth_method": creds.auth_method or "",
		"issuer": discovery.issuer,
		"authorization_endpoint": discovery.authorization_endpoint,
		"token_endpoint": discovery.token_endpoint,
		"registration_endpoint": discovery.registration_endpoint or "",
		"resource": discovery.resource,
		"resource_indicator": discovery.resource_declared or discovery.resource,
		"scope": scope,
		"iss_param_supported": 1 if _iss_supported(discovery) else 0,
		"as_metadata": frappe.as_json(discovery.raw_as_metadata or {}),
		"discovered_at": now_datetime(),
	}
	doc = client_for(connector)
	is_new = doc is None
	if is_new:
		doc = frappe.get_doc({"doctype": CLIENT_DT, "connector": connector, **fields})
	else:
		doc.update(fields)
	# Password fields: only overwrite when this registration actually produced one,
	# so re-running discovery on a static client never wipes an admin's secret.
	if creds.client_secret:
		doc.client_secret = creds.client_secret
	if creds.registration_access_token:
		doc.registration_access_token = creds.registration_access_token
	if is_new:
		doc.insert(ignore_permissions=True)
	else:
		doc.save(ignore_permissions=True)
	return doc


def discovery_from_client(client) -> Discovery:
	"""Rebuild the core's :class:`Discovery` from the stored snapshot, so a token
	exchange or refresh never re-fetches metadata from a host the connector's own
	URL chose. Only ``authorization_endpoint`` and ``token_endpoint`` are read by
	the flow functions this feeds; ``scopes_supported`` is left empty because the
	scope actually being requested is stored on its own field."""
	return Discovery(
		resource=client.get("resource") or "",
		resource_declared=resource_indicator(client),
		authorization_servers=[client.get("issuer")] if client.get("issuer") else [],
		scopes_supported=[],
		issuer=client.get("issuer") or "",
		authorization_endpoint=client.get("authorization_endpoint") or "",
		token_endpoint=client.get("token_endpoint") or "",
		registration_endpoint=client.get("registration_endpoint") or None,
		raw_as_metadata=_parse_json(client.get("as_metadata")),
		challenge_scope=client.get("scope") or None,
	)


def resource_indicator(client) -> str:
	"""The ``resource`` value to put ON THE WIRE for this connector: the string
	the server declared for itself, verbatim.

	It is deliberately NOT the canonical ``resource``. The two differ by exactly
	the pedantry RFC 8707 canonicalization removes (a trailing slash, host case),
	and a server that names itself ``https://host/mcp/`` is entitled to compare
	the indicator it receives against its own declared string. The canonical form
	stays the value the anti-phishing gate and the per-token pin compare, so
	interop here never widens what a token may be used for. Falls back to the
	canonical form for a client stored before this field existed."""
	return (client.get("resource_indicator") or "").strip() or (client.get("resource") or "")


def creds_from_client(client) -> ClientCreds:
	"""The credentials presented to the token endpoint, INCLUDING how to present
	them (the sign-in service registered us for one of body / header / neither).
	The registration access token is deliberately NOT carried here: it
	authenticates management of the registration itself and must never ride along
	on a token request."""
	from jarvis.connectors.mcp_oauth import registration

	return ClientCreds(
		client_id=client.get("client_id") or "",
		client_secret=client.get_password("client_secret", raise_exception=False) or None,
		registration_access_token=None,
		mode=client.get("registration_mode") or "static",
		auth_method=registration.normalize_auth_method(client.get("auth_method")),
		fleet_app_key=client.get("fleet_app_key") or "",
	)


def _iss_supported(discovery: Discovery) -> bool:
	metadata = discovery.raw_as_metadata or {}
	return bool(metadata.get("authorization_response_iss_parameter_supported"))


# --------------------------------------------------------------------------- #
# 3. MCP OAuth Token
# --------------------------------------------------------------------------- #
def token_name(connector: str, user: str) -> str:
	"""The docname ``autoname: format:{connector}-{user}`` produces. Computing it
	rather than querying is the per-user isolation: the broker runs as the
	impersonated user and can only name that user's row."""
	return f"{connector}-{user}"


def load_token(connector: str, user: str):
	"""``(connector, user)``'s token row, or ``None``."""
	import frappe

	name = token_name(connector, user)
	if not frappe.db.exists(TOKEN_DT, name):
		return None
	return frappe.get_doc(TOKEN_DT, name)


def granted_scopes(connectors: list[str], user: str) -> dict[str, str]:
	"""``{connector: scopes the vendor granted}`` for ``user``'s sign-ins, by docname
	(the primary key), so one query serves a whole listing. A connector without a
	sign-in is absent."""
	import frappe

	if not connectors:
		return {}
	# System read: the token DocType grants the Jarvis User role nothing. Safe because
	# the names are built from ``user``, so only that user's own sign-ins are read.
	rows = frappe.get_all(
		TOKEN_DT,
		filters={"name": ["in", [token_name(c, user) for c in connectors]]},
		fields=["connector", "granted_scopes"],
	)
	return {row.connector: row.granted_scopes or "" for row in rows}


def is_signed_in(token) -> bool:
	"""Whether a token row holds a usable sign-in: an access token, or a Fleet connection."""
	return bool(
		token and (token.get("fleet_connection") or token.get_password("access_token", raise_exception=False))
	)


def save_token(connector: str, user: str, token_set, resource: str, requested_scope: str = ""):
	"""Upsert ``(connector, user)``'s tokens from a token response. ``resource``
	pins the row to the connector address the grant was issued for -
	``oauth.resolve_mcp_oauth_token`` refuses to use a token whose pin no longer
	matches the connector's address.

	A field the response OMITS keeps the value the row already had. That is the
	OAuth 2.1 reading (an absent ``expires_in``/``scope``/``token_type`` says
	nothing new, it does not say "none"), and treating absence as a clear-out
	breaks the next call rather than this one: a refresh response with no
	``expires_in`` would blank ``expires_at``, ``_expiring_soon`` would then read
	the row as never expiring, and the grant would be used until it died in the
	user's face instead of being refreshed again."""
	import frappe
	from frappe.utils import add_to_date, now_datetime

	doc = load_token(connector, user)
	is_new = doc is None
	if is_new:
		doc = frappe.get_doc({"doctype": TOKEN_DT, "connector": connector, "user": user})
	# A sign-in with the connector's own app replaces a Fleet one. Left set, the
	# Fleet connection would win (it is resolved first) and keep the old account.
	replaced_connection = doc.get("fleet_connection") or ""
	doc.fleet_connection = ""
	doc.access_token = token_set.access_token
	if token_set.refresh_token:
		# A rotating provider MAY omit refresh_token to mean "unchanged"; the core
		# already carries the old one forward, so an empty value here really is
		# "there is none" and must not clobber a stored one.
		doc.refresh_token = token_set.refresh_token
	if token_set.expires_in:
		doc.expires_at = add_to_date(now_datetime(), seconds=int(token_set.expires_in))
	elif is_new:
		doc.expires_at = None
	if token_set.scope:
		doc.granted_scopes = token_set.scope
	elif is_new:
		doc.granted_scopes = requested_scope or ""
	if token_set.token_type:
		doc.token_type = token_set.token_type
	elif is_new:
		doc.token_type = ""
	doc.resource = resource
	if is_new:
		doc.insert(ignore_permissions=True)
	else:
		doc.save(ignore_permissions=True)
	if replaced_connection:
		release_fleet_connection_after_commit(replaced_connection)
	return doc


def save_fleet_connection(connector: str, user: str, connection: str, resource: str, scope: str = ""):
	"""Upsert ``(connector, user)``'s row for a sign-in Fleet keeps: only the Fleet
	connection name, no tokens. ``resource`` pins it like :func:`save_token` does."""
	import frappe

	doc = load_token(connector, user) or frappe.get_doc(
		{"doctype": TOKEN_DT, "connector": connector, "user": user}
	)
	doc.fleet_connection = connection
	doc.access_token = ""
	doc.refresh_token = ""
	doc.expires_at = None
	doc.token_type = ""
	doc.granted_scopes = scope or ""
	doc.resource = resource
	if doc.is_new():
		doc.insert(ignore_permissions=True)
	else:
		doc.save(ignore_permissions=True)
	return doc


def delete_token(connector: str, user: str) -> bool:
	"""Drop ``(connector, user)``'s tokens. True when there was one to drop."""
	rows = _locked_token_rows({"name": token_name(connector, user)})
	_delete_token_rows(rows)
	return bool(rows)


#: What :func:`save_refreshed_token` did with a refreshed token.
SAVED, CHANGED, GONE = "saved", "changed", "gone"
_UNCHANGED = "unchanged"


def save_refreshed_token(connector: str, user: str, token_set, resource: str, loaded_modified) -> str:
	"""Save a refresh's tokens only if nobody saved the row since it was read at
	``loaded_modified``. Returns :data:`SAVED`, :data:`CHANGED` (another request
	saved or is saving a newer token: keep theirs) or :data:`GONE` (the user
	disconnected meanwhile: do not bring the sign-in back).

	Checked under the row lock first, because ``doc.save`` on an old copy raises a
	TimestampMismatchError whose message Frappe would also show to the user."""
	name = token_name(connector, user)
	state = _state_under_lock(name, loaded_modified)
	if state != _UNCHANGED:
		return state
	save_token(connector, user, token_set, resource)
	return SAVED


def delete_token_if_unchanged(connector: str, user: str, loaded_modified) -> bool:
	"""Drop ``(connector, user)``'s tokens only if nobody saved them since they were
	read at ``loaded_modified``. Two refreshes racing on one rotating refresh token:
	the loser is told ``invalid_grant`` and must not delete what the winner saved."""
	import frappe

	name = token_name(connector, user)
	if _state_under_lock(name, loaded_modified) != _UNCHANGED:
		return False
	frappe.delete_doc(TOKEN_DT, name, ignore_permissions=True, force=True, delete_permanently=True)
	return True


def _state_under_lock(name: str, loaded_modified) -> str:
	"""Lock the token row and say whether it is still as read at ``loaded_modified``
	(:data:`_UNCHANGED`), was saved since (:data:`CHANGED`) or is gone (:data:`GONE`).

	A locking read, because a plain one sees this transaction's old snapshot. It
	does not wait: the other writer holds the lock until its whole request ends,
	and a held lock already means someone is saving a newer token. Without a wait
	there is no deadlock to catch either."""
	import frappe
	from frappe.utils import get_datetime

	try:
		current = frappe.db.get_value(TOKEN_DT, name, "modified", for_update=True, wait=False)
	except frappe.QueryTimeoutError:
		return CHANGED
	if current is None:
		return GONE
	if get_datetime(current) != get_datetime(loaded_modified):
		return CHANGED
	return _UNCHANGED


def lock_registration_mode(connector: str) -> str | None:
	"""``connector``'s client registration mode, read with a row lock held to the end
	of the transaction. Switching a client off Fleet and recording a Fleet sign-in
	both take this lock first, so a sign-in never lands on a client that just left
	Fleet. ``None`` when there is no client."""
	import frappe

	return frappe.db.get_value(CLIENT_DT, connector, "registration_mode", for_update=True)


def drop_tokens(connector: str) -> None:
	"""Delete every user's sign-in on ``connector``. Fleet sign-ins are released."""
	_delete_token_rows(_locked_token_rows({"connector": connector}))


def drop_fleet_tokens(connector: str) -> None:
	"""Delete every user's Fleet sign-in on ``connector``, releasing each on Fleet."""
	_delete_token_rows(_locked_token_rows({"connector": connector, "fleet_connection": ("is", "set")}))


def _locked_token_rows(filters: dict) -> list[tuple[str, str | None]]:
	"""``(name, fleet_connection)`` of the matching token rows, locked to the end of the
	transaction. A locking read sees a row committed while this transaction waited,
	which a plain read in the same transaction would not (REPEATABLE READ snapshot)."""
	import frappe

	return [
		(name, connection)
		for name, connection in frappe.db.get_values(
			TOKEN_DT, filters, ["name", "fleet_connection"], for_update=True
		)
	]


def _delete_token_rows(rows: list[tuple[str, str | None]]) -> None:
	"""Delete the token rows a locking read returned. A Fleet sign-in is released on
	Fleet once the delete commits, so Fleet revokes the tokens it keeps rather than
	holding them for nobody."""
	import frappe
	from frappe.utils.password import delete_all_passwords_for

	for name, connection in rows:
		# A direct delete, not delete_doc: delete_doc first checks the row exists with a
		# plain read, which misses a row committed after this transaction's snapshot.
		frappe.db.delete(TOKEN_DT, {"name": name})
		delete_all_passwords_for(TOKEN_DT, name)
		if connection:
			release_fleet_connection_after_commit(connection)


def release_fleet_connection_after_commit(connection: str) -> None:
	"""Release ``connection`` on Fleet in a background job, once this transaction
	commits. A rollback cancels it, so the site never shows "Connected" on a
	connection Fleet already revoked, and a request that drops many sign-ins does
	not wait on one Fleet call per sign-in."""
	import frappe

	frappe.enqueue(
		"jarvis.connectors.mcp_oauth_store.release_fleet_connection",
		queue="short",
		enqueue_after_commit=True,
		connection=connection,
	)


def release_fleet_connection(connection: str) -> None:
	"""Ask Fleet to delete (and, when it can, revoke) a connection. A failure is
	retried by the hourly sweep (:mod:`jarvis.connectors.fleet_release`). Never raises."""
	from jarvis.connectors import fleet_release

	fleet_release.release(connection)


def release_fleet_connection_if_ours(connection: str, preset: str, user: str, state: str) -> None:
	"""Background job after a claim that timed out: Fleet may have claimed ``connection``
	for a sign-in no row records. Claim it again first (idempotent, and bound to this
	sign-in's ``state``), so only a connection Fleet confirms is ours is released.
	Never raises. A refusal leaves an unclaimed connection to Fleet's hourly purge."""
	import frappe

	from jarvis import admin_client

	try:
		admin_client.oauth_gateway_claim_connection(
			connection=connection, preset=preset, user=user, state=state
		)
	except Exception:
		frappe.logger("jarvis.connectors").warning(
			"re-claiming a timed-out Fleet sign-in failed", exc_info=True
		)
		return
	release_fleet_connection(connection)


def forget_fleet_connection(connection: str) -> None:
	"""Delete the rows holding a connection Fleet says is gone, without calling Fleet,
	so the person is asked to sign in again rather than shown "Connected"."""
	import frappe

	if not connection:
		return  # an empty name would match every sign-in this site holds itself
	# System read across users: a Fleet connection belongs to one user's sign-in, and
	# Fleet said it is gone, so every row holding it must go, whoever is signed in here.
	for name in frappe.get_all(TOKEN_DT, filters={"fleet_connection": connection}, pluck="name"):
		frappe.delete_doc(TOKEN_DT, name, ignore_permissions=True, force=True, delete_permanently=True)


def purge_connector(connector: str) -> None:
	"""Drop every sign-in internal for ``connector``. Called from the connector's
	own ``on_trash``: both DocTypes link back to it, so Frappe would refuse the
	delete otherwise, and a surviving token row would outlive the connector it
	authorizes."""
	import frappe

	_delete_token_rows(_locked_token_rows({"connector": connector}))
	if frappe.db.exists(CLIENT_DT, connector):
		frappe.delete_doc(CLIENT_DT, connector, ignore_permissions=True, force=True, delete_permanently=True)


def _parse_json(raw) -> dict:
	if isinstance(raw, dict):
		return raw
	if not raw:
		return {}
	try:
		parsed = json.loads(raw)
	except (TypeError, ValueError):
		return {}
	return parsed if isinstance(parsed, dict) else {}
