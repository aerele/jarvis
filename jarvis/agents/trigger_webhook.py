"""Webhook starts (SLC-T3; apps design 7.2, step library 1i-1, SQ14, gap G7).

A routine with ``trigger_type = "webhook"`` gets one web address and one secret
(``make_webhook_secret``, owner only; the secret is shown once, only its SHA-256 is
kept). A caller POSTs a JSON object to

    /api/method/jarvis.agents.trigger_webhook.receive?hook=<webhook_id>

with the header ``X-Jarvis-Secret: <secret>``. ``receive``:

* reads the body first (at most ``MAX_BODY_BYTES``), checks the hook and secret, and
  limits only calls that fail that check, per caller address (``client_address``; 429 past
  ``IP_LIMIT_PER_MINUTE`` a minute), so a call with the right secret is never limited by
  its address; it answers every refusal before the secret check
  (unknown address, routine off, wrong secret, switch off) with the same 403 and the
  same words, so the endpoint tells a stranger nothing;
* keeps only the top-level fields the routine named at save (``trigger_config.fields``),
  plain values only, each cut to ``MAX_VALUE_CHARS``; everything else is dropped;
* starts at most ``MAX_CALLS_PER_HOUR`` runs per routine per hour, and never twice for
  the same call within a window (security review finding 2): the key is the caller's
  request id header (a replay within ``ID_WINDOW_HOURS`` is a duplicate), else a hash of
  the body (a repeat within ``BODY_WINDOW_MINUTES`` is a duplicate, so a retry storm starts
  one run and a daily identical call, a heartbeat or ``{}``, starts each day). The key is the
  run's unique dedupe key, so two identical calls at the same moment still start one run
  (``runner._claim_start``); once the window has passed, the old run's key is retired
  (``_replayed``) so the next call can start;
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
from datetime import timedelta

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
# How long a call counts as a replay of an earlier one (by the earlier run's ``creation``, or
# the kept start's ``event_at``): a caller's own id for a day; a call with no id, keyed on its
# body, only for a few minutes (a retry storm, not a heartbeat or a daily identical call).
ID_WINDOW_HOURS = 24
BODY_WINDOW_MINUTES = 5
IP_LIMIT_PER_MINUTE = 120  # calls with a wrong hook or secret, per caller address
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
FROM_THE_CALL = (
	"Step {0} reads an app with an id taken from the web call. Anyone with the web address could "
	"choose what it reads. Use fixed arguments, or start this routine another way."
)
FILE_FROM_THE_CALL = (
	"Step {0} reads a file that the web call names. Anyone with the web address could choose which "
	"file it reads. Start this routine another way."
)
AGENT_FROM_THE_CALL = (
	"Step {0} gives an agent what the web call sent. Anyone with the web address could write the "
	"agent's task data. Give the agent a fixed task, or start this routine another way."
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
	except (ValueError, RecursionError):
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


def _id_from_the_call(row: dict, before: list) -> bool:
	"""An ``app.read`` whose ``args_from`` takes its values from the web call's own text (AR14): the
	sender would choose which item of the owner's app is read."""
	from jarvis.agents import step_registry

	params = step_registry.params_of(row) or {}
	return bool(params.get("args_from")) and step_registry.web_fed(before, params.get("input_from"))


def _file_from_the_call(row: dict, before: list) -> bool:
	"""A ``file.read`` whose file is named by the web call's own text: the sender would choose which
	file of the owner is read."""
	from jarvis.agents import step_registry

	params = step_registry.params_of(row) or {}
	return params.get("input_from") is not None and step_registry.web_fed(before, params.get("input_from"))


def _agent_gets_the_call(row: dict, before: list) -> bool:
	"""An agent step whose data follows what the web call sent (``step_registry.outside_fed``)."""
	from jarvis.agents import step_registry

	ref = (step_registry.params_of(row) or {}).get("input_from")
	return bool(ref) and step_registry.outside_fed(before, ref, "webhook")


def steps_refusal(steps) -> str | None:
	"""SQ14: the sentence for the first step a webhook routine may not have, else None."""
	from jarvis.agents import step_registry

	rows = step_registry.ordered(steps or [])
	for index, row in enumerate(rows):
		if row.get("step") == "app.read" and _id_from_the_call(row, rows[:index]):
			return FROM_THE_CALL.format(row.get("step_no"))
		if row.get("step") == "file.read" and _file_from_the_call(row, rows[:index]):
			return FILE_FROM_THE_CALL.format(row.get("step_no"))
		if row.get("step") == step_registry.AGENT_STEP and _agent_gets_the_call(row, rows[:index]):
			return AGENT_FROM_THE_CALL.format(row.get("step_no"))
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
	only here. The routine's screen uses ``api_routines.make_routine_secret``."""
	refuse_in_tool_dispatch()
	return {"ok": True, "data": rotate_secret(routine, frappe.session.user)}


def rotate_secret(routine: str, user: str) -> dict:
	"""Make or replace the secret of ``user``'s own webhook routine and return
	``{url, header, secret}``. Only the secret's SHA-256 is kept (a 256-bit random secret
	needs no salt: nobody can guess it to test a hash), so the secret is in this answer
	and nowhere else. The address (``webhook_id``) is kept, so a new secret does not move it.

	Security review finding 1: calls the old secret let in but that have not started yet
	never start after this. In the same transaction as the new hash, with the routine row
	locked (the lock every start takes first, ``runner._claim_start``), the starts kept for
	the routine (``trigger_pending``) are dropped and a web call run that is still queued
	(its job not begun, no answer of the owner on it) is stopped. A run already running or
	waiting for the owner's answer is left: the owner sees it and can stop or reject it."""
	row = frappe.db.get_value(DOCTYPE, routine, ["name", "routine_owner", "agent"], as_dict=True)
	if not row or row.routine_owner != user:
		frappe.throw(_(NOT_YOURS), frappe.PermissionError)
	from jarvis.agents import access, runner, trigger_pending
	from jarvis.chat import txn

	if not access.may_use(row.agent, user):
		frappe.throw(_("You cannot use this agent any more."), frappe.PermissionError)
	with txn.current_reads():
		runner._lock_routine(row.name)
		# read again under the lock (a locking read sees the row as committed now)
		fresh = frappe.db.get_value(
			DOCTYPE, row.name, ["trigger_type", "webhook_id"], as_dict=True, for_update=True
		)
		if fresh.trigger_type != KIND:
			frappe.throw(_("This routine does not start from a web call."))
		hook = fresh.webhook_id or frappe.generate_hash(length=32).lower()
		secret = secrets.token_urlsafe(32)
		# system context: the caller owns the routine (checked above); these are server fields
		frappe.db.set_value(
			DOCTYPE,
			row.name,
			{"webhook_id": hook, "webhook_secret_hash": _digest(secret)},
			update_modified=False,
		)
		trigger_pending.forget(row.name)
		_stop_queued_calls(row.name, user)
	return {"url": hook_url(hook), "header": HEADER, "secret": secret}


def _stop_queued_calls(routine: str, owner: str) -> None:
	"""Stop the web call runs of ``routine`` that are queued and not begun (at most one: a
	routine runs one run at a time). A queued run with an approval request is an "Ask me
	first" run the owner already approved: it is left. Locking read, inside the caller's
	``txn.current_reads`` and routine lock, so a job that is claiming the run either got it
	first (it is ``running`` here and left) or finds it stopped."""
	from jarvis.agents import runner

	Run = frappe.qb.DocType(runner.RUN)
	queued = (
		frappe.qb.from_(Run)
		.force_index("routine")
		.select(Run.name)
		.where(
			(Run.routine == routine)
			& (Run.status == "queued")
			& (Run.trigger == KIND)
			& (Run.approval_request.isnull() | (Run.approval_request == ""))
		)
		.for_update()
		.run(pluck=True)
	)
	for run in queued:
		runner.stop(run, owner, commit=False)


def hook_url(hook: str) -> str:
	"""The full web address a caller POSTs to, from the site's own URL (``get_url``)."""
	return frappe.utils.get_url(f"/api/method/jarvis.agents.trigger_webhook.receive?hook={hook}")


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
	if not row or not _secret_matches(row.webhook_secret_hash):
		return _wrong_credentials()
	if not cint(row.enabled) or row.trigger_type != KIND:
		return _refuse()  # the right secret for a routine that is off: the same answer, not counted
	if status := _lock_current(row):
		return _refuse(status)
	try:
		body = json.loads(raw or b"{}")
	except (ValueError, RecursionError):  # finding 3: a body nested too deep is a plain 400
		return _refuse(400)
	if not isinstance(body, dict):
		return _refuse(400)
	event_id = _event_id(raw)
	key = f"{row.name}:wh:{hashlib.sha256(event_id.encode()).hexdigest()[:64]}"
	if _replayed(row.name, key, event_id):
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


_NO_HASH = "0" * 64


def _lock_current(row) -> int | None:
	"""Hold the routine row, as every start does (``runner._claim_start``), and check that the
	secret this call was checked against is still the routine's own, read as committed now.
	None when it is; else the status to answer (403, the same as any refusal; 503 when the
	row stays locked past the wait). Only a call with the right secret gets here.

	A new secret (``rotate_secret``) takes the same lock: a call that passed the old secret
	before the new one was written either finishes its start or keep first, and the rotation
	then drops it (kept starts, a queued run), or sees the new hash here and starts nothing."""
	from jarvis.agents import runner
	from jarvis.chat import txn

	try:
		with txn.current_reads():
			runner._lock_routine(row.name)
			now = frappe.db.get_value(
				DOCTYPE,
				row.name,
				["webhook_secret_hash", "enabled", "trigger_type"],
				as_dict=True,
				for_update=True,
			)
	except frappe.QueryTimeoutError:
		return 503
	if (
		not now
		or not now.webhook_secret_hash
		or now.webhook_secret_hash != row.webhook_secret_hash
		or not cint(now.enabled)
		or now.trigger_type != KIND
	):
		return 403
	return None


def _secret_matches(stored_hash) -> bool:
	"""The caller's secret header against the kept hash, in constant time. The header is read
	here and never held by ``receive``, so no frame that runs on (and could reach an Error Log
	with its variables, as Frappe's log does in developer mode) holds the secret."""
	given = _header(HEADER)
	# The same work for an unknown address as for a known one: the time taken tells nothing.
	same = hmac.compare_digest(_digest(given), str(stored_hash or _NO_HASH))
	return bool(stored_hash and given and same)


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
	except (ValueError, RecursionError):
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


def _replayed(routine: str, key: str, event_id: str) -> bool:
	"""A replay: a run with this key started within the call's window (``_window``), or the
	call is kept and was kept within it.

	A run with this key that is older than the window is no replay: its key is retired (the
	run's own name added, so it stays unique and still tells which call started it), so the
	unique key is free and ``runner._claim_start`` starts a new run with it. Two identical
	calls at the same moment both retire the same old key and then share the new one, so
	they still start one run. A call whose kept start is older than the window joins that
	kept start (one row per routine and call: ``trigger_pending.hold``), which starts once."""
	from jarvis.agents import runner, trigger_pending
	from jarvis.chat import txn

	cutoff = frappe.utils.now_datetime() - _window(event_id)
	# system context: runs of the routine the secret opened, looked up by their unique key
	old = frappe.db.get_value(runner.RUN, {"dedupe_key": key}, ["name", "creation"], as_dict=True)
	if old and frappe.utils.get_datetime(old.creation) >= cutoff:
		return True
	if old:
		# Locking write inside ``current_reads``: the old run may still be writing its heartbeat.
		with txn.current_reads():
			frappe.db.set_value(
				runner.RUN, old.name, "dedupe_key", f"{key}:{old.name}"[:140], update_modified=False
			)
	return bool(
		frappe.db.exists(
			trigger_pending.PENDING,
			{
				"pending_key": trigger_pending.pending_key(routine, event_id),
				"event_at": [">=", cutoff],
			},
		)
	)


def _window(event_id: str) -> timedelta:
	"""How long a call is a replay of an earlier one: a day for the caller's own id, a few
	minutes for a call keyed on its body."""
	if event_id.startswith("id:"):
		return timedelta(hours=ID_WINDOW_HOURS)
	return timedelta(minutes=BODY_WINDOW_MINUTES)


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


LOOPBACK = ("127.0.0.1", "::1")


def client_address() -> str:
	"""The address of the machine that called.

	``X-Forwarded-For`` is used only when the socket peer is a proxy this site trusts: a
	loopback address (the nginx in front of the bench on the same host) or one listed in the
	site config ``jarvis_trusted_proxies``. Frappe itself has no trusted-proxy setting (its
	``frappe.local.request_ip`` is the FIRST element, which the caller writes), so this follows
	the proxy chain ASSUMED here: that nginx sets the header with ``$proxy_add_x_forwarded_for``,
	which APPENDS the address it saw, so the LAST element is the one the caller cannot choose.
	A peer that is not a trusted proxy is keyed on its own socket address, whatever it sends."""
	request = getattr(frappe.local, "request", None)
	if request is None:
		return "unknown"
	peer = str(getattr(request, "remote_addr", None) or "").strip()
	if not _trusted_proxy(peer):
		return peer or "unknown"
	forwarded = request.headers.get("X-Forwarded-For") or ""
	last = forwarded.rsplit(",", 1)[-1].strip()
	return last or peer or "unknown"


def _trusted_proxy(peer: str) -> bool:
	extra = frappe.conf.get("jarvis_trusted_proxies") or []
	if isinstance(extra, str):
		extra = [extra]
	return peer in LOOPBACK or peer in {str(x).strip() for x in extra}


def _ip_key() -> str:
	digest = hashlib.sha256(client_address().encode()).hexdigest()[:32]
	return frappe.cache.make_key(IP_KEY.format(digest=digest))


def _wrong_credentials() -> dict:
	"""A call with an unknown hook or a wrong or missing secret. Counted for its address
	(``incr`` and ``ttl`` in one pipeline, a counter without a TTL re-armed); past
	``IP_LIMIT_PER_MINUTE`` in the minute the answer is 429, else the same 403 as every other
	refusal. Only these calls are counted and only these are limited: the hook and secret are
	checked first, so a call that holds them is never refused by the address limit, however
	many wrong calls share its address. The 429 does not depend on the hook existing. Fails
	open on cache trouble (403): the secret check still stands."""
	try:
		key = _ip_key()
		pipe = frappe.cache.pipeline()
		pipe.incr(key)
		pipe.ttl(key)
		calls, ttl = pipe.execute()
		if ttl < 0:
			frappe.cache.expire(key, 60)
		if int(calls) > IP_LIMIT_PER_MINUTE:
			return _refuse(429)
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
