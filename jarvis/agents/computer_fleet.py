"""Where each private computer runs (computer fleet stage 1, design section 9).

The site no longer knows one pool. For every new computer it asks the admin app where to
open it (``admin_client.computer_place``): admin answers a host address and a short, signed,
one-use ticket. The site opens the computer on that host with the ticket and gets the box's
own lease secret back. Every later call for that computer goes to the same host with the
lease secret, both kept on the ``Jarvis Computer Session`` row (the secret in a Password
field). When the row closes, admin is told (``computer_closed``) so the slot is free again.

Nothing about the computer is read from site config. Whether the site offers the computer
at all comes from admin too: the ``computer.enabled`` flag of the ``get_connection`` answer,
kept in the cache (``enabled``).

Secrets: the ticket lives only in ``open_box``; the lease secret is read from the database
only inside ``call``. Neither, nor a view token, is ever logged.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from urllib.parse import urlsplit

import frappe
from frappe.utils import cint, get_datetime, now_datetime

SESSION = "Jarvis Computer Session"
SETTINGS = "Jarvis Settings"
SALT_FIELD = "computer_person_salt"
SECRET_FIELD = "lease_secret"

# User copy (plan task P1, word for word).
ALL_BUSY = "All computers are busy. Try again soon."
TENANT_LIMIT = "Your plan allows one computer at a time. Close the open one first."
# The close reason of a computer its host no longer has (or that has no host on its row).
LOST = "The computer was restarted"

KIND_LIVE = "live"
ACQUIRE = "/v1/computer/acquire"
# What admin is told when an open did not go through (``computer_closed`` reason).
HOST_REFUSED = "host_refused"
OPEN_FAILED = "open_failed"
REPLACED = "replaced"  # a box with an old sites list, destroyed before a fresh open

CACHE_PREFIX = "jarvis:computer_fleet:"  # in hooks.persistent_cache_keys
ENABLED_KEY = CACHE_PREFIX + "enabled"  # admin's answer, fresh for ENABLED_TTL_S
LAST_KEY = CACHE_PREFIX + "enabled_last"  # the last answer, no expiry
REFRESH_KEY = CACHE_PREFIX + "refresh"  # one admin call at a time
ENABLED_TTL_S = 300
MISS_TTL_S = 60
CONNECTION_TIMEOUT_S = 8
PLACE_TIMEOUT_S = 15
CLOSED_TIMEOUT_S = 10
RETRY_AFTER_S = 60  # the tick sends a missed close report after this long

_SECRET_RE = re.compile(r"^[A-Za-z0-9_.~+/=-]{16,512}\Z")
_PLACEMENT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,140}\Z")


# --------------------------------------------------------------------------- #
# on or off (admin decides)
# --------------------------------------------------------------------------- #
def enabled() -> bool:
	"""Admin offers this site the computer: ``computer.enabled`` of the last ``get_connection``
	answer this site saw (``note_connection``). A cache read only, never a call to admin (it
	sits on hot paths); ``refresh`` keeps it fresh from the one-minute tick, and every other
	``get_connection`` (the connection heal, onboarding) updates it too. False when admin never
	answered. Old site config keys are never read. False on any cache failure."""
	try:
		last = frappe.cache().get_value(LAST_KEY, use_local_cache=False)
	except Exception:
		return False
	return bool(cint(last)) if last is not None else False


def refresh() -> None:
	"""The one-minute tick: when the last answer is older than ``ENABLED_TTL_S``, ask admin
	(``get_connection``; one worker at a time). When admin does not answer, the last answer
	stays and the next try waits ``MISS_TTL_S``. Never raises."""
	from jarvis import _redis_lock, admin_client

	try:
		cache = frappe.cache()
		if cache.get_value(ENABLED_KEY, expires=True) is not None:
			return
		if not _redis_lock.claim(REFRESH_KEY, MISS_TTL_S):
			return
	except Exception:
		return
	try:
		# ``get_connection`` hands its answer to ``note_connection``, which fills the cache.
		admin_client.get_connection(timeout_s=CONNECTION_TIMEOUT_S)
	except Exception as exc:
		frappe.logger("jarvis.computer").warning(
			"computer switch not read from admin (%s)", type(exc).__name__
		)
		cache.set_value(ENABLED_KEY, 1 if enabled() else 0, expires_in_sec=MISS_TTL_S)
	finally:
		_redis_lock.release(REFRESH_KEY)


def note_connection(payload) -> None:
	"""Keep admin's ``computer.enabled`` from a ``get_connection`` answer. An answer without
	the key (an older admin) reads as off. Never raises."""
	try:
		block = payload.get("computer") if isinstance(payload, dict) else None
		_store(bool(isinstance(block, dict) and cint(block.get("enabled"))))
	except Exception as exc:
		frappe.logger("jarvis.computer").warning("computer switch not kept (%s)", type(exc).__name__)


def _store(value: bool) -> None:
	"""Keep ``value``; when it differs from the last one, every agent with the computer is
	pushed again (and every open computer closed when it went off)."""
	cache = frappe.cache()
	last = cache.get_value(LAST_KEY, use_local_cache=False)
	cache.set_value(ENABLED_KEY, int(value), expires_in_sec=ENABLED_TTL_S)
	cache.set_value(LAST_KEY, int(value))
	changed = bool(cint(last)) != value if last is not None else value
	if not changed:
		return
	try:
		# Not after commit: nothing here writes the database, and a GET request never commits.
		frappe.enqueue(
			"jarvis.chat.user_agent_sync.on_computer_switch_changed",
			queue="short",
			job_id="jarvis-computer-switch-changed",
			deduplicate=True,
		)
	except Exception as exc:
		frappe.logger("jarvis.computer").warning("computer switch change not queued (%s)", type(exc).__name__)


# --------------------------------------------------------------------------- #
# the person
# --------------------------------------------------------------------------- #
def person_id(user: str) -> str:
	"""The id admin and the host know a person by: sha256 hex of this site's secret salt, the
	user id and the User row's creation time. Admin never learns the email; a user deleted and
	created again with the same id gets another id, so it never reaches the old account's
	computer. The salt is made once and never leaves this site."""
	created = frappe.db.get_value("User", user, "creation")
	return hashlib.sha256(f"{_salt()}:{user}:{created}".encode()).hexdigest()


def _salt() -> str:
	"""The site's person salt (``Jarvis Settings.computer_person_salt``, a hidden Password
	field), made on first use. Written with a plain insert, never over another value: two
	first uses at once both end with the one that was stored first. ASSUMED: losing it (a
	restore without ``__Auth``) only gives every person a new id once."""
	from frappe.query_builder import Table
	from frappe.utils.password import encrypt

	salt = _read_salt()
	if salt:
		return salt
	auth = Table("__Auth")
	new = secrets.token_hex(32)
	frappe.db.savepoint("jarvis_computer_salt")
	try:
		(
			frappe.qb.into(auth)
			.columns(auth.doctype, auth.name, auth.fieldname, auth.password, auth.encrypted)
			.insert(SETTINGS, SETTINGS, SALT_FIELD, encrypt(new), 1)
			.run()
		)
	except Exception as exc:
		if not frappe.db.is_duplicate_entry(exc):
			raise
		frappe.db.rollback(save_point="jarvis_computer_salt")
		salt = _read_salt(lock=True)
		if not salt:
			raise
		return salt
	# The column holds a mask only: a later save of the settings sees a dummy password and keeps
	# the stored one (an empty column would make that save delete it).
	frappe.db.set_single_value(SETTINGS, SALT_FIELD, "*" * 10, update_modified=False)
	return new


def _read_salt(lock: bool = False) -> str:
	from frappe.query_builder import Table
	from frappe.utils.password import decrypt

	auth = Table("__Auth")
	query = (
		frappe.qb.from_(auth)
		.select(auth.password)
		.where((auth.doctype == SETTINGS) & (auth.name == SETTINGS) & (auth.fieldname == SALT_FIELD))
		.limit(1)
	)
	if lock:
		query = query.for_update()  # a locking read sees the value another request just stored
	rows = query.run()
	return decrypt(rows[0][0]) if rows and rows[0][0] else ""


# --------------------------------------------------------------------------- #
# hosts
# --------------------------------------------------------------------------- #
def checked_host(url) -> str:
	"""``url`` without a trailing slash when the site may talk to it: https with a host, no
	user, query or fragment (a path prefix is fine). http only with developer mode on (the
	dev VM's loopback pools). "" otherwise."""
	if not isinstance(url, str) or not url or len(url) > 500:
		return ""
	try:
		parts = urlsplit(url.strip())
		_port = parts.port  # raises ValueError on a bad port
	except ValueError:
		return ""
	allowed = ("https", "http") if cint(frappe.conf.get("developer_mode")) else ("https",)
	if parts.scheme not in allowed or not parts.hostname or parts.username or parts.password:
		return ""
	if parts.query or parts.fragment:
		return ""
	return url.strip().rstrip("/")


def call(row, method: str, path: str, body: dict | None = None, *, timeout: int, blob=None, limit=None):
	"""Send one request for the computer of ``row`` (a session row with ``name``) to the host
	on that row, with the row's lease secret. The only function that reads the secret.

	JSON by default (returns the answer); ``limit``: a GET that answers bytes (returns
	``(bytes, masked)``); ``blob``: a PUT of raw bytes (returns the answer). Raises
	``ComputerError`` with the plain sentence. A row with no host or no secret (a computer
	opened before this site used the fleet) and a host that does not know the lease (401)
	both read as a computer that is gone (status 404)."""
	from frappe.utils.password import get_decrypted_password

	from jarvis.agents import computer

	host = checked_host(row.get("host_url") if "host_url" in row else _host_of(row.name))
	secret = ""
	if host:
		secret = get_decrypted_password(SESSION, row.name, SECRET_FIELD, raise_exception=False) or ""
	if not host or not secret:
		raise computer.ComputerError(computer.GONE, status=404, code="no_host")
	return _send(host, method, path, secret, body, timeout=timeout, blob=blob, limit=limit)


def _host_of(session: str) -> str:
	return frappe.db.get_value(SESSION, session, "host_url") or ""


def _send(host: str, method: str, path: str, bearer: str, body=None, *, timeout: int, blob=None, limit=None):
	"""One request to a host. ``computer._transport`` and its two siblings do the HTTP (tests
	replace them). Logged: the method, the route without the lease, the error class."""
	from jarvis.agents import computer

	url = host + path
	auth = {"Authorization": f"Bearer {bearer}"}
	route = computer._route(path.split("?", 1)[0])
	try:
		if limit is not None:
			status, raw, masked = computer._fetch_bytes(url, auth, timeout, limit)
		elif blob is not None:
			headers = {**auth, "Content-Type": "application/octet-stream"}
			status, data = computer._put_bytes(url, blob, headers, timeout)
		else:
			headers = {**auth, "Content-Type": "application/json"}
			status, data = computer._transport(method, url, body, headers, timeout)
	except Exception as exc:
		frappe.logger("jarvis.computer").warning(
			"computer host unreachable: %s %s (%s)", method, route, type(exc).__name__
		)
		raise computer.ComputerError(computer.UNREACHABLE) from None
	if limit is not None:
		if status == 200 and raw is None:
			raise computer.ComputerError(computer.PREVIEW_TOO_BIG, status=413)
		if status == 200:
			return raw, masked
		_refuse(status, computer._code_of(raw), method, path)
	if status == 200 and isinstance(data, dict):
		return data
	code = str(data.get("error") or "")[:64] if isinstance(data, dict) else ""
	_refuse(status, code, method, path, json_route=blob is None)


def _refuse(status: int, code: str, method: str, path: str, *, json_route: bool = False):
	"""Raise the ``ComputerError`` for a host's refusal (the sentences of ``computer``)."""
	from jarvis.agents import computer

	if status == 401:
		if path == ACQUIRE:
			# The ticket was refused (expired, used, for another host): this open failed.
			raise computer.ComputerError(computer.UNREACHABLE, status=401, code="bad_ticket")
		# Unknown lease and wrong secret answer the same: the host no longer has this computer.
		raise computer.ComputerError(computer.GONE, status=404, code="bad_lease")
	if json_route:
		if status in (409, 503) and code in computer._CODE_SENTENCES:
			raise computer.ComputerError(computer._CODE_SENTENCES[code], status=status, code=code)
		if status == 400:
			sentence = computer.REF_GONE if code == "ref_not_found" else computer.INVALID
			raise computer.ComputerError(sentence, status=400, code=code)
		if status not in computer._SENTENCES:
			frappe.logger("jarvis.computer").warning(
				"computer host refused: %s %s -> %s", method, computer._route(path.split("?", 1)[0]), status
			)
	raise computer.ComputerError(
		computer._SENTENCES.get(status, computer.UNREACHABLE), status=status, code=code
	)


# --------------------------------------------------------------------------- #
# open
# --------------------------------------------------------------------------- #
def open_box(ctx, files: list, allow: list) -> frappe._dict:
	"""Open a new computer for ``ctx`` (agent, agent_id, person): admin places it, the host
	opens it with the ticket, the row keeps the host and the lease secret. Returns the row
	(``name``, ``lease``, ``host_url``, ``placement``, ``kind``) with ``reused`` and
	``saving_previous`` from the host's answer.

	A host that is busy, draining or does not answer: admin is told (``host_refused``) and
	asked once more, skipping that host; a second failure is "All computers are busy. Try
	again soon.". Admin's own refusals are their sentences. Raises ``ComputerError``."""
	from jarvis.agents import computer

	person = person_id(ctx.person)
	body = {"files": files, "allow": allow}
	retry_of = None
	for attempt in (1, 2):
		place = _place(person, ctx.agent_id, retry_of)
		try:
			data = _acquire(place, body)
		except computer.ComputerError as exc:
			busy = exc.status in (None, 429, 503)
			_tell_closed(place.placement, HOST_REFUSED if busy else OPEN_FAILED)
			if not busy:
				raise
			if attempt == 2:
				raise computer.ComputerError(ALL_BUSY, status=429, code="busy") from None
			retry_of = place.placement
			continue
		if data.get("allow_ignored"):
			# A box the host still holds from before the owner changed the sites list keeps its
			# first list: destroy it, then open a fresh one (a ticket is used once: place again).
			try:
				_send(
					place.host_url,
					"DELETE",
					f"/v1/computer/{data['lease']}",
					data["lease_secret"],
					timeout=15,
				)
			except computer.ComputerError:
				pass  # the host's idle reaper is the backstop
			_tell_closed(place.placement, REPLACED)
			place = _place(person, ctx.agent_id, None)
			try:
				data = _acquire(place, body)
			except computer.ComputerError:
				_tell_closed(place.placement, OPEN_FAILED)
				raise
		return _keep(ctx, place, data)
	raise computer.ComputerError(ALL_BUSY, status=429, code="busy")  # not reached


def _place(person: str, agent_id: str, retry_of: str | None) -> frappe._dict:
	"""Admin's placement ``{placement, host_url, ticket}``, or ``ComputerError`` with the
	sentence for the person."""
	from jarvis import admin_client
	from jarvis.agents import computer

	try:
		answer = admin_client.computer_place(person, agent_id, KIND_LIVE, retry_of)
	except Exception as exc:
		frappe.logger("jarvis.computer").warning("computer placement failed (%s)", type(exc).__name__)
		raise computer.ComputerError(computer.UNREACHABLE) from None
	if not isinstance(answer, dict):
		raise computer.ComputerError(computer.UNREACHABLE)
	error = answer.get("error")
	if error == "tenant_limit":
		raise computer.ComputerError(TENANT_LIMIT, status=409, code="tenant_limit")
	if error == "busy":
		raise computer.ComputerError(ALL_BUSY, status=429, code="busy")
	if error == "disabled":
		_store(False)
		raise computer.ComputerError(computer.SITE_OFF, status=403, code="disabled")
	placement = answer.get("placement")
	if error or not isinstance(placement, str) or not _PLACEMENT_RE.match(placement):
		raise computer.ComputerError(computer.UNREACHABLE)
	host = checked_host(answer.get("host_url"))
	ticket = answer.get("ticket")
	if not host or not isinstance(ticket, str) or not ticket:
		# Never send a ticket to an address this site may not use (https only).
		_tell_closed(placement, OPEN_FAILED)
		raise computer.ComputerError(computer.UNREACHABLE)
	return frappe._dict(placement=placement, host_url=host, ticket=ticket)


def _acquire(place, body: dict) -> dict:
	"""Open the box on the placed host with the ticket. The answer has a lease and a secret,
	else ``ComputerError`` (UNREACHABLE)."""
	from jarvis.agents import computer

	data = _send(place.host_url, "POST", ACQUIRE, place.ticket, body, timeout=computer.ACQUIRE_TIMEOUT_S)
	lease, secret = data.get("lease"), data.get("lease_secret")
	if not isinstance(lease, str) or not computer._LEASE_RE.match(lease):
		raise computer.ComputerError(computer.UNREACHABLE, status=502, code="bad_answer")
	if not isinstance(secret, str) or not _SECRET_RE.match(secret):
		raise computer.ComputerError(computer.UNREACHABLE, status=502, code="bad_answer")
	return data


def _keep(ctx, place, data: dict) -> frappe._dict:
	"""Write the open row. When a request at the same moment already wrote one, that row is
	used; this placement, if it is another one, is given back to admin."""
	from jarvis.agents import computer

	name = computer._insert_live(
		ctx,
		data["lease"],
		host_url=place.host_url,
		placement=place.placement,
		kind=KIND_LIVE,
		lease_secret=data["lease_secret"],
	)
	row = frappe.db.get_value(
		SESSION, name, ["name", "lease", "host_url", "placement", "kind", "agent", "person"], as_dict=True
	)
	if row.placement != place.placement:
		_tell_closed(place.placement, OPEN_FAILED)
	row.reused = bool(data.get("reused"))
	row.saving_previous = bool(data.get("saving_previous"))
	return row


# --------------------------------------------------------------------------- #
# close (admin counts the boxes; the site tells it)
# --------------------------------------------------------------------------- #
def queue_report(session: str) -> None:
	"""Tell admin about a closed row after the commit (``report_closed_job``)."""
	try:
		frappe.enqueue(
			"jarvis.agents.computer_fleet.report_closed_job",
			queue="short",
			job_id=f"jarvis-computer-closed-{session}",
			deduplicate=True,
			enqueue_after_commit=True,
			session=session,
		)
	except Exception as exc:
		frappe.logger("jarvis.computer").warning("computer close report not queued (%s)", type(exc).__name__)


def report_closed_job(session: str) -> None:
	"""Background job: send a close report that is still owed."""
	row = frappe.db.get_value(SESSION, session, ["name", "close_pending", "close_reason"], as_dict=True)
	if row and cint(row.close_pending):
		report_closed(row, row.close_reason or "closed")


def report_closed(row, reason: str) -> None:
	"""Tell admin the computer of ``row`` (a row or its name) is closed, so its slot is free.
	A failure leaves ``close_pending`` set and the one-minute tick tries again
	(``retry_reports``). A row with no placement (opened before the fleet) owes nothing."""
	from jarvis import admin_client

	name = row if isinstance(row, str) else row.name
	data = frappe.db.get_value(SESSION, name, ["placement", "started_at", "closed_at"], as_dict=True)
	if not data:
		return
	if not data.placement or _placement_live(data.placement, name):
		# Nothing placed; or admin placed the next box under the same placement (a sticky
		# re-place after a lost box): a late report would free the slot of a live computer.
		_set(name, close_pending=0)
		return
	seconds = 0
	if data.started_at:
		end = get_datetime(data.closed_at) if data.closed_at else now_datetime()
		seconds = max(0, int((end - get_datetime(data.started_at)).total_seconds()))
	try:
		admin_client.computer_closed(data.placement, str(reason or "closed")[:140], seconds)
	except Exception as exc:
		frappe.logger("jarvis.computer").warning("computer close not reported (%s)", type(exc).__name__)
		_set(name, close_pending=1)
		return
	_set(name, close_pending=0)


def _placement_live(placement: str, closed: str) -> bool:
	return bool(frappe.db.exists(SESSION, {"placement": placement, "state": "ready", "name": ["!=", closed]}))


def retry_reports() -> None:
	"""The one-minute tick: queue every close report that is still owed a minute after the
	close. Runs also while the computer is off for the site (a slot must always be freed)."""
	cutoff = now_datetime().timestamp() - RETRY_AFTER_S
	# system context: the scheduler looks at every person's closed computer.
	for row in frappe.get_all(
		SESSION, filters={"close_pending": 1}, fields=["name", "closed_at"], limit_page_length=500
	):
		if row.closed_at and get_datetime(row.closed_at).timestamp() > cutoff:
			continue
		queue_report(row.name)


def _tell_closed(placement: str, reason: str) -> None:
	"""Give a placement that never became a row back to admin. Best effort: when it fails,
	admin frees it when the host never shows the box."""
	from jarvis import admin_client

	try:
		admin_client.computer_closed(placement, reason, 0)
	except Exception as exc:
		frappe.logger("jarvis.computer").warning("computer placement not given back (%s)", type(exc).__name__)


def _set(name: str, **values) -> None:
	frappe.db.set_value(SESSION, name, values, update_modified=False)


# --------------------------------------------------------------------------- #
# the watch screen
# --------------------------------------------------------------------------- #
def view_origin() -> str:
	"""The origin the person's browser uses for this site (the watch screen may be framed by
	it only): the request's ``Origin`` header, else the scheme and host of the request, else
	the site's own URL. "" when none is a plain ``scheme://host[:port]``."""
	try:
		request = frappe.request
		headers = request.headers or {}
	except Exception:  # no request (a job or the console)
		request, headers = None, {}
	candidates = [headers.get("Origin")]
	host_url = getattr(request, "host_url", None)
	if isinstance(host_url, str):
		candidates.append(host_url)
	try:
		candidates.append(frappe.utils.get_url())
	except Exception:
		pass
	for value in candidates:
		origin = _origin_of(value)
		if origin:
			return origin
	return ""


def _origin_of(value) -> str:
	if not isinstance(value, str) or not value or len(value) > 300:
		return ""
	try:
		parts = urlsplit(value.strip())
		port = parts.port
	except ValueError:
		return ""
	if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
		return ""
	if parts.path not in ("", "/") or parts.query or parts.fragment:
		return ""
	host = parts.hostname
	if ":" in host:
		host = f"[{host}]"
	return f"{parts.scheme}://{host}" + (f":{port}" if port else "")


def view_url(row, token: str) -> str:
	"""``{host_url}/view/{token}/`` of the row's host ("" when the row has no usable host)."""
	host = checked_host(row.get("host_url") if "host_url" in row else _host_of(row.name))
	return f"{host}/view/{token}/" if host else ""
