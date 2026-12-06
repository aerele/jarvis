"""Webhook starts (SLC-T3; apps design 7.2, step library 1i-1, SQ14, gap G7).

A routine with ``trigger_type = "webhook"`` gets one web address and one secret
(``make_webhook_secret``, owner only; the secret is shown once, only its SHA-256 is
kept). A caller POSTs a JSON object to

    /api/method/jarvis.agents.trigger_webhook.receive?hook=<webhook_id>

with the header ``X-Jarvis-Secret: <secret>``. ``receive``:

* reads the body first (at most ``MAX_BODY_BYTES``), then refuses (429) an address that
  sent too many calls with a wrong hook or secret this minute, before it reads any secret
  (only wrong calls count, keyed on the address the proxy saw: ``client_address``), and answers every refusal before the secret check
  (unknown address, routine off, wrong secret, switch off) with the same 403 and the
  same words, so the endpoint tells a stranger nothing;
* keeps only the top-level fields the routine named at save (``trigger_config.fields``),
  plain values only, each cut to ``MAX_VALUE_CHARS``; everything else is dropped;
* starts at most ``MAX_CALLS_PER_HOUR`` runs per routine per hour, and never twice for
  the same call: the key is the caller's request id header, else a hash of the body
  (kept as the run's unique dedupe key, so a replay never starts a second run);
* starts the run AS THE OWNER through ``triggers._start`` (door, hourly cap, kept starts),
  with ``context = {"event": "webhook", "data": {named fields}}``.

SQ14 (find only): anyone who has the address and secret can send any values, so a
webhook routine may only make new records (``erp.create_draft``) and find records
(``erp.upsert`` with ``when_found: use``). A step that changes a record or sends an email
is refused at save and again at every call (``steps_refusal``), so a web call can at
worst make a record for the owner to review. The answer never holds a routine name, a
run name or any record value.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import triggers
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user

DOCTYPE = "Jarvis Routine"
KIND = "webhook"
HEADER = "X-Jarvis-Secret"
ID_HEADERS = ("X-Request-Id", "Idempotency-Key", "X-Jarvis-Delivery")
MAX_BODY_BYTES = 64 * 1024
MAX_FIELDS = 20
MAX_VALUE_CHARS = 1000
MAX_CALLS_PER_HOUR = 60  # per routine (ASSUMED in apps design 7.3)
IP_LIMIT_PER_MINUTE = 120  # calls with a wrong hook or secret, per address
HOOK_RE = re.compile(r"^[a-z0-9]{16,40}$")
FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
ID_RE = re.compile(r"^[\x21-\x7e]{1,128}$")
CALLS_KEY = "jarvis:agent_webhook_calls:{routine}:{hour}"
IP_KEY = "jarvis:agent_webhook_ip:{digest}"
CONFIG_KEYS = ("fields",)
FIND_ONLY = (
	"Step {0} changes a record or sends an email. A routine started by a web call may only "
	"make new records and find records, because anyone with its address could send it values."
)
NO_SECRET = "Make the web address and secret for this routine first, then switch it on."
NOT_YOURS = "This routine was not found."


# Save rules


def config_of(raw) -> dict:
	"""``trigger_config`` as a dict (empty when not set). Raises ``frappe.ValidationError``."""
	if raw in (None, ""):
		return {}
	try:
		value = json.loads(raw) if isinstance(raw, str) else raw
	except ValueError:
		frappe.throw(_("The start settings must be JSON."))
	if not isinstance(value, dict):
		frappe.throw(_("The start settings must be a JSON object."))
	return value


def validate(doc) -> None:
	"""Save rules: ``trigger_config`` = ``{"fields": [names]}``; find-only steps; on only
	with a secret."""
	config = config_of(doc.get("trigger_config"))
	unknown = sorted(set(config) - set(CONFIG_KEYS))
	if unknown:
		frappe.throw(_("These start settings are not known: {0}.").format(", ".join(unknown)))
	fields = config.get("fields") or []
	if not isinstance(fields, list) or len(fields) > MAX_FIELDS:
		frappe.throw(_("Name at most {0} fields the web call sends, as a list.").format(MAX_FIELDS))
	for field in fields:
		if not isinstance(field, str) or not FIELD_RE.match(field):
			frappe.throw(_("Field name not allowed: {0}").format(str(field)[:64]))
	if refusal := steps_refusal([row.as_dict() for row in doc.get("steps") or []]):
		frappe.throw(_(refusal))
	if cint(doc.enabled) and not doc.get("webhook_secret_hash"):
		frappe.throw(_(NO_SECRET))


def steps_refusal(steps) -> str | None:
	"""SQ14: the sentence for the first step a webhook routine may not have, else None."""
	from jarvis.agents import step_registry

	for row in step_registry.ordered(steps or []):
		spec = step_registry.spec(row.get("step"))
		if spec is None or not spec.writes:
			continue
		params = step_registry.params_of(row) or {}
		if spec.name == "erp.create_draft":
			continue
		if spec.name == "erp.upsert" and params.get("when_found") != "update":
			continue
		return FIND_ONLY.format(row.get("step_no"))
	return None


# The owner's address and secret


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def make_webhook_secret(routine: str) -> dict:
	"""A new secret for the caller's own webhook routine (the old one stops working at
	once) and its web address. ``data``: ``{url, header, secret}``; the secret is shown
	only here."""
	refuse_in_tool_dispatch()
	user = frappe.session.user
	row = frappe.db.get_value(
		DOCTYPE, routine, ["name", "routine_owner", "trigger_type", "webhook_id", "agent"], as_dict=True
	)
	if not row or row.routine_owner != user:
		frappe.throw(_(NOT_YOURS), frappe.PermissionError)
	if row.trigger_type != KIND:
		frappe.throw(_("This routine does not start from a web call."))
	from jarvis.agents import access

	if not access.may_use(row.agent, user):
		frappe.throw(_("You cannot use this agent any more."), frappe.PermissionError)
	hook = row.webhook_id or frappe.generate_hash(length=32).lower()
	secret = secrets.token_urlsafe(32)
	# system context: the caller owns the routine (checked above); these are server fields
	frappe.db.set_value(
		DOCTYPE, row.name, {"webhook_id": hook, "webhook_secret_hash": _digest(secret)}, update_modified=False
	)
	url = frappe.utils.get_url(f"/api/method/jarvis.agents.trigger_webhook.receive?hook={hook}")
	return {"ok": True, "data": {"url": url, "header": HEADER, "secret": secret}}


def _digest(secret: str) -> str:
	return hashlib.sha256(secret.encode()).hexdigest()


# The receiver


@frappe.whitelist(allow_guest=True, methods=["POST"])
def receive(hook: str | None = None):
	"""The web call (``hook`` is taken from the URL, see below). Answers ``{"ok": true}`` (202) when a run starts or is kept,
	``{"ok": true, "duplicate": true}`` for a replay, and ``{"ok": false}`` otherwise."""
	# Frappe builds the arguments from a JSON body and drops the query string, so the
	# address's ``hook`` is read from the URL itself (a ``hook`` key in the body is ignored).
	hook = _query("hook")
	raw = _body()
	if raw is None:
		return _refuse(413)
	if _ip_blocked():
		return _refuse(429)
	if triggers.triggers_off():
		return _refuse()
	if not isinstance(hook, str) or not HOOK_RE.match(hook):
		return _wrong_credentials()
	# system context: the hook id and the secret are the caller's only credentials
	row = frappe.db.get_value(
		DOCTYPE,
		{"webhook_id": hook},
		["name", "routine_owner", "enabled", "trigger_type", "webhook_secret_hash", "trigger_config"],
		as_dict=True,
	)
	given = _header(HEADER)
	if (
		not row
		or not row.webhook_secret_hash
		or not given
		or not hmac.compare_digest(_digest(given), row.webhook_secret_hash)
	):
		return _wrong_credentials()
	if not cint(row.enabled) or row.trigger_type != KIND:
		return _refuse()  # the right secret for a routine that is off: the same answer, not counted
	try:
		body = json.loads(raw or b"{}")
	except ValueError:
		return _refuse(400)
	if not isinstance(body, dict):
		return _refuse(400)
	event_id = _event_id(raw)
	key = f"{row.name}:wh:{hashlib.sha256(event_id.encode()).hexdigest()[:64]}"
	if _seen(row.name, key, event_id):
		return {"ok": True, "duplicate": True}
	if refusal := steps_refusal(_steps(row.name)):
		triggers.note_skipped(row.name, row.routine_owner, refusal.rstrip("."))
		return _refuse(409)
	if _over_hourly(row.name):
		triggers.note_skipped(row.name, row.routine_owner, "it got more than 60 web calls in an hour")
		return _refuse(429)
	data = pick(body, _fields(row.trigger_config))
	context = {"dedupe_key": key, "event": KIND, "data": data}
	from jarvis._session import impersonate

	with impersonate(row.routine_owner), triggers._keep_messages():
		outcome = triggers._start(row.name, KIND, row.routine_owner, context, pending_id=event_id)
	if outcome in (triggers.STARTED, triggers.HELD):
		frappe.local.response["http_status_code"] = 202
		return {"ok": True}
	return _refuse(503)


def pick(body: dict, fields: list) -> dict:
	"""Only the named top-level fields, plain values only (text cut to
	``MAX_VALUE_CHARS``, numbers, true/false, empty). Everything else is dropped."""
	out = {}
	for field in fields:
		if field not in body:
			continue
		value = body[field]
		if isinstance(value, str):
			out[field] = value[:MAX_VALUE_CHARS]
		elif value is None or isinstance(value, (bool, int, float)):
			out[field] = value
	return out


def _fields(raw) -> list:
	try:
		value = json.loads(raw) if isinstance(raw, str) and raw else {}
	except ValueError:
		return []
	fields = value.get("fields") if isinstance(value, dict) else None
	return (
		[f for f in fields if isinstance(f, str) and FIELD_RE.match(f)][:MAX_FIELDS]
		if isinstance(fields, list)
		else []
	)


def _steps(routine: str) -> list:
	# system context: the steps of the routine the secret opened
	return frappe.get_all(
		"Jarvis Routine Step",
		filters={"parent": routine, "parenttype": DOCTYPE},
		fields=["step_no", "step", "params_json"],
		order_by="step_no asc",
	)


def _seen(routine: str, key: str, event_id: str) -> bool:
	"""A replay: a run with this key exists, or the call is already kept."""
	from jarvis.agents import trigger_pending

	if frappe.db.exists("Jarvis Routine Run", {"dedupe_key": key}):
		return True
	return bool(
		frappe.db.exists(
			trigger_pending.PENDING, {"pending_key": trigger_pending.pending_key(routine, event_id)}
		)
	)


def _event_id(raw: bytes) -> str:
	for name in ID_HEADERS:
		value = _header(name)
		if value and ID_RE.match(value):
			return f"id:{value}"
	return f"body:{hashlib.sha256(raw).hexdigest()}"


def _body() -> bytes | None:
	"""The raw body, or None when it is larger than ``MAX_BODY_BYTES``."""
	request = getattr(frappe.local, "request", None)
	if request is None:
		return b""
	if cint(request.content_length) > MAX_BODY_BYTES:
		return None
	raw = request.get_data(cache=True) or b""
	return None if len(raw) > MAX_BODY_BYTES else raw


def _query(name: str) -> str:
	request = getattr(frappe.local, "request", None)
	value = request.args.get(name) if request is not None else None
	return value.strip() if isinstance(value, str) else ""


def _header(name: str) -> str:
	request = getattr(frappe.local, "request", None)
	value = request.headers.get(name) if request is not None else None
	return value.strip() if isinstance(value, str) else ""


def client_address() -> str:
	"""The address of the machine that called, as the site's own proxy saw it.

	ASSUMED proxy chain: one nginx in front of the bench sets ``X-Forwarded-For`` with
	``$proxy_add_x_forwarded_for``, which APPENDS the address it saw to whatever the caller
	sent. So the LAST element is the only one the caller cannot choose; the first one
	(Frappe's ``frappe.local.request_ip``) is whatever the caller wrote. With no header the
	request came straight to the bench: its socket address. A second proxy in front (a CDN)
	would make the last element that proxy's address; then every caller shares one key,
	which is safe here because only refused calls are counted (``_wrong_credentials``)."""
	request = getattr(frappe.local, "request", None)
	if request is None:
		return "unknown"
	forwarded = request.headers.get("X-Forwarded-For") or ""
	last = forwarded.rsplit(",", 1)[-1].strip()
	return last or str(getattr(request, "remote_addr", None) or "").strip() or "unknown"


def _ip_key() -> str:
	digest = hashlib.sha256(client_address().encode()).hexdigest()[:32]
	return frappe.cache.make_key(IP_KEY.format(digest=digest))


def _ip_blocked() -> bool:
	"""True once this address made more than ``IP_LIMIT_PER_MINUTE`` calls with a wrong hook
	or secret in the current minute. Read before the hook is looked up, so a flood of guesses
	costs one cache read each. Only wrong calls are counted, so a sender that holds the right
	secret never adds to it, and nobody can fill it for another address (the key is the
	address the proxy saw, ``client_address``). Fails open on cache trouble: the secret
	check still stands."""
	try:
		calls = frappe.cache.get(_ip_key())
		return int(calls or 0) > IP_LIMIT_PER_MINUTE
	except Exception:
		return False


def _wrong_credentials() -> dict:
	"""A call with an unknown hook or a wrong or missing secret: counted for its address
	(``incr`` and ``ttl`` in one pipeline, a counter without a TTL re-armed), then the same
	403 as every other refusal."""
	try:
		key = _ip_key()
		pipe = frappe.cache.pipeline()
		pipe.incr(key)
		pipe.ttl(key)
		_calls, ttl = pipe.execute()
		if ttl < 0:
			frappe.cache.expire(key, 60)
	except Exception:
		pass
	return _refuse()


def _over_hourly(routine: str) -> bool:
	"""``MAX_CALLS_PER_HOUR`` accepted calls per routine per clock hour. Fails closed."""
	try:
		hour = frappe.utils.now_datetime().strftime("%Y%m%d%H")
		key = frappe.cache.make_key(CALLS_KEY.format(routine=routine, hour=hour))
		pipe = frappe.cache.pipeline()
		pipe.set(key, 0, ex=3600, nx=True)
		pipe.incr(key)
		return pipe.execute()[-1] > MAX_CALLS_PER_HOUR
	except Exception:
		return True


def _refuse(status: int = 403) -> dict:
	frappe.local.response["http_status_code"] = status
	return {"ok": False}
