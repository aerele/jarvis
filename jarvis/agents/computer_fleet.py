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

from jarvis.chat import txn

SESSION = "Jarvis Computer Session"
SETTINGS = "Jarvis Settings"
SALT_FIELD = "computer_person_salt"
SECRET_FIELD = "lease_secret"

# User copy (plan task P1, word for word).
ALL_BUSY = "All computers are busy. Try again soon."
TENANT_LIMIT = "You have reached your computer limit. Close an open computer first."
# Admin answered ``disabled`` or ``not_running`` (the tenant is rolling), or a code this site
# does not know, to one open: this open only, never the stored switch.
NOT_AVAILABLE = "The computer is not available right now. Try again soon."
# The close reason of a computer its host no longer has (or that has no host on its row).
LOST = "The computer was restarted"

KIND_LIVE = "live"
ACQUIRE = "/v1/computer/acquire"
# What admin is told when an open did not go through (``computer_closed`` reason).
HOST_REFUSED = "host_refused"
OPEN_FAILED = "open_failed"
REPLACED = "replaced"  # a box with an old sites list, destroyed before a fresh open
# ``ComputerError.code`` of a request with no answer (status None).
NO_ANSWER = "no_answer"  # sent, then the answer was lost: the host may have done it
REFUSED = "refused"  # never reached the host

CACHE_PREFIX = "jarvis:computer_fleet:"  # in hooks.persistent_cache_keys
ENABLED_KEY = CACHE_PREFIX + "enabled"  # admin's answer, fresh for ENABLED_TTL_S
LAST_KEY = CACHE_PREFIX + "enabled_last"  # the last answer, no expiry
REFRESH_KEY = CACHE_PREFIX + "refresh"  # one admin call at a time
# The last answer in the database (a Frappe default), for when the cache server restarts empty.
REMEMBERED_KEY = "jarvis_computer_offered"
ENABLED_TTL_S = 300
MISS_TTL_S = 60
CONNECTION_TIMEOUT_S = 8
PLACE_TIMEOUT_S = 15
CLOSED_TIMEOUT_S = 10
RETRY_AFTER_S = 60  # the tick sends a missed close report after this long
REPORT_MAX_TRIES = 20  # then the report is given up (admin frees the slot from the host's word)
REPORT_MAX_AGE_S = 24 * 3600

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
	answered. Old site config keys are never read. A cache without the answer (its server
	restarted) falls back to the one in the database."""
	return bool(_last_answer())


def _last_answer() -> bool | None:
	"""The last answer of admin, from the cache, else from the database. None: never answered."""
	try:
		last = frappe.cache().get_value(LAST_KEY, use_local_cache=False)
	except Exception:
		last = None
	if last is None:
		last = frappe.db.get_default(REMEMBERED_KEY)
	return None if last in (None, "") else bool(cint(last))


def _remember() -> None:
	"""Write the last answer to the database when it changed. Only the tick's job calls this: a
	request that sees an answer may be a GET, which never commits."""
	last = _last_answer()
	stored = frappe.db.get_default(REMEMBERED_KEY)
	if last is not None and (stored in (None, "") or bool(cint(stored)) != last):
		frappe.db.set_default(REMEMBERED_KEY, int(last))


def refresh() -> None:
	"""The one-minute tick (a job): ask admin when the last answer is old, then keep in the
	database what this site needs when the cache is empty or at a first open. The second part
	runs every time: any other ``get_connection`` may have brought the answer. Never raises."""
	_ask_admin()
	try:
		_remember()
		if enabled():
			_salt()  # made here, so the first opens do not wait for each other on it
	except Exception as exc:
		frappe.logger("jarvis.computer").warning("computer switch not stored (%s)", type(exc).__name__)


def _ask_admin() -> None:
	"""When the last answer is older than ``ENABLED_TTL_S``, ask admin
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
	"""Keep admin's ``computer.enabled`` from a ``get_connection`` answer. Only an answer that
	carries ``computer: {enabled: <bool>}`` decides. Admin leaves the key out of its pending,
	suspended and repair answers (and an older admin never sends it): such an answer keeps the
	last value, and the next tick asks again in ``MISS_TTL_S``. Never raises."""
	try:
		value = _switch_of(payload)
		if value is None:
			cache = frappe.cache()
			cache.set_value(ENABLED_KEY, 1 if enabled() else 0, expires_in_sec=MISS_TTL_S)
			return
		_store(value)
	except Exception as exc:
		frappe.logger("jarvis.computer").warning("computer switch not kept (%s)", type(exc).__name__)


def _switch_of(payload) -> bool | None:
	"""``computer.enabled`` of a ``get_connection`` answer, None when the answer does not say."""
	block = payload.get("computer") if isinstance(payload, dict) else None
	value = block.get("enabled") if isinstance(block, dict) else None
	if isinstance(value, bool):
		return value
	if isinstance(value, int) and value in (0, 1):
		return bool(value)
	return None


def _store(value: bool) -> None:
	"""Keep ``value``; when it differs from the last one, every agent with the computer is
	pushed again (and every open computer closed, with its final save, when it went off)."""
	cache = frappe.cache()
	last = _last_answer()
	cache.set_value(ENABLED_KEY, int(value), expires_in_sec=ENABLED_TTL_S)
	cache.set_value(LAST_KEY, int(value))
	changed = last != value if last is not None else value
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
	field), made by the tick that learns admin offers the computer (``refresh``), else on first
	use. Never written over another value: first uses at once all end with the one stored first.
	ASSUMED: losing it (a restore without ``__Auth``) only gives every person a new id once."""
	from frappe.query_builder import Table
	from frappe.utils.password import encrypt

	from jarvis.agents import computer

	salt = _read_salt()
	if salt:
		return salt
	auth = Table("__Auth")
	new = secrets.token_hex(32)
	# Opens at once on a customer's first use: the upsert takes the row's write lock straight away
	# (a plain insert that meets the key keeps a shared lock, and two waiting opens then deadlock),
	# and ``current_reads`` lets the later ones read the salt that the first one stored.
	with txn.current_reads():
		(
			frappe.qb.into(auth)
			.columns(auth.doctype, auth.name, auth.fieldname, auth.password, auth.encrypted)
			.insert(SETTINGS, SETTINGS, SALT_FIELD, encrypt(new), 1)
			.on_duplicate_key_update(auth.password, auth.password)
			.run()
		)
		salt = _read_salt(lock=True)
		if not salt:  # an empty stored value: never an id without the secret
			raise computer.ComputerError(NOT_AVAILABLE, code="no_salt")
		if salt == new:
			# The column holds a mask only: a later save of the settings sees a dummy password and
			# keeps the stored one (an empty column would make that save delete it).
			frappe.db.set_single_value(SETTINGS, SALT_FIELD, "*" * 10, update_modified=False)
	return salt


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
	dev VM's loopback pools). Outside developer mode an IP address that is loopback,
	link-local, private or otherwise not public is refused (a host name passes). Never the
	site's own origin: the watch screen is framed with ``allow-same-origin``, which is safe only
	while the host is another origin. "" otherwise."""
	if not isinstance(url, str) or not url or len(url) > 500:
		return ""
	try:
		parts = urlsplit(url.strip())
		_port = parts.port  # raises ValueError on a bad port
	except ValueError:
		return ""
	dev = bool(cint(frappe.conf.get("developer_mode")))
	allowed = ("https", "http") if dev else ("https",)
	if parts.scheme not in allowed or not parts.hostname or parts.username or parts.password:
		return ""
	if parts.query or parts.fragment:
		return ""
	if not dev and _inner_address(parts.hostname):
		return ""
	if _origin_of(url) in _site_origins():
		return ""
	return url.strip().rstrip("/")


def _inner_address(hostname: str) -> bool:
	"""``hostname`` is an IP address (also a short or numeric IPv4 form such as ``127.1`` or
	``2130706433``) that is not a public one. A host name is False."""
	import ipaddress
	import socket

	text = hostname.strip("[]")
	try:
		ip = ipaddress.ip_address(text)
	except ValueError:
		if ":" in text or not re.fullmatch(r"[0-9a-fA-Fx.]+", text):
			return False
		try:
			ip = ipaddress.ip_address(socket.inet_aton(text))
		except OSError:
			return False
	mapped = getattr(ip, "ipv4_mapped", None)
	if mapped is not None:
		ip = mapped
	return bool(
		ip.is_loopback
		or ip.is_link_local
		or ip.is_private
		or ip.is_unspecified
		or ip.is_reserved
		or ip.is_multicast
	)


def _site_origins() -> set[str]:
	"""Every origin this site answers on that the code can know: its canonical URL, its
	configured host name and the host of the current request (both schemes: behind a TLS
	proxy the request's own scheme is not the browser's)."""
	origins = {_origin_of(_site_url())}
	for name in (*_configured_hosts(), _request_host()):
		if name:
			origins.update({_origin_of(f"https://{name}"), _origin_of(f"http://{name}")})
	origins.discard("")
	return origins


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
	from jarvis.chat import site_pin
	from jarvis.exceptions import AdminSiteIsCopyError

	try:
		# A restored copy of this site holds the live lease secrets: it must never reach a host
		# (it could close or drive the real site's boxes). The same guard as every admin call.
		site_pin.assert_not_copy(admin=True)
	except AdminSiteIsCopyError as exc:
		# Not None (an unreachable host: a new box would be placed) and not 404 (the row closed).
		raise computer.ComputerError(str(exc), status=403, code="site_copy") from None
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
		# No status either way. ``no_answer``: the request went out and its answer was lost (the
		# host may have done it); ``refused``: it never reached the host.
		code = NO_ANSWER if _answer_lost(exc) else REFUSED
		raise computer.ComputerError(computer.UNREACHABLE, code=code) from None
	if limit is not None:
		if status == 200 and raw is None:
			raise computer.ComputerError(computer.PREVIEW_TOO_BIG, status=413)
		if status == 200:
			return raw, masked
		_refuse(status, computer._code_of(raw), method, path)
	if status == 200 and isinstance(data, dict):
		return data
	code = str(data.get("error") or "")[:64] if isinstance(data, dict) else ""
	options = data.get("options") if isinstance(data, dict) else None
	_refuse(status, code, method, path, json_route=blob is None, options=options)


def _answer_lost(exc: Exception) -> bool:
	"""The request reached the host and no answer came in time (a read timeout). A connect
	timeout, a refused connection or a name that does not resolve never reached it."""
	import requests

	return isinstance(exc, requests.exceptions.ReadTimeout)


def _refuse(status: int, code: str, method: str, path: str, *, json_route: bool = False, options=None):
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
		if status == 400 or (status == 409 and code == "last_tab"):
			sentence = computer.box_error(code, options)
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

	The host's answer was lost (a read timeout): the host may have opened the box, so admin is
	asked again WITHOUT ``retry_of`` (its sticky placement names the same host and lease, and the
	host hands back the same box and secret) and the open is tried once more there. A clean
	refusal (busy, draining, a 5xx, a connection that never got through), or that second try
	failing too: admin is asked once with ``retry_of`` (it skips that host; admin honours one
	retry per chain and answers ``busy`` to a retry of a retry). A failure there is "All
	computers are busy. Try again soon.", never a loop. Admin's own refusals are their
	sentences. Raises ``ComputerError``."""
	from jarvis.agents import computer

	person = person_id(ctx.person)
	body = {"files": files, "allow": allow}
	place = _place(person, ctx.agent_id, None)
	data, failed = _try_acquire(place, body)
	if failed is not None and failed.code == NO_ANSWER:
		first, place = place, _place(person, ctx.agent_id, None)
		if place.placement != first.placement:
			_tell_closed(first.placement, HOST_REFUSED)  # admin moved it: the first is a hint now
		data, failed = _try_acquire(place, body)
	if failed is not None:
		if not _host_refused(failed):
			_tell_closed(place.placement, OPEN_FAILED)
			raise failed
		refused = place.placement
		try:
			place = _place(person, ctx.agent_id, refused)
		except computer.ComputerError:
			_tell_closed(refused, HOST_REFUSED)
			raise
		data, failed = _try_acquire(place, body)
		if failed is not None:
			busy = _host_refused(failed)
			_tell_closed(place.placement, HOST_REFUSED if busy else OPEN_FAILED)
			if busy:
				raise computer.ComputerError(ALL_BUSY, status=429, code="busy") from None
			raise failed
	if data.get("allow_ignored"):
		place, data = _replace_stale(ctx, person, place, data, body)
	return _keep(ctx, place, data)


def _try_acquire(place, body: dict) -> tuple[dict | None, Exception | None]:
	"""``(answer, None)`` or ``(None, the ComputerError)``."""
	from jarvis.agents import computer

	try:
		return _acquire(place, body), None
	except computer.ComputerError as exc:
		return None, exc


def _host_refused(exc) -> bool:
	"""The host said no to this open in a way another host may not: busy (429), draining or
	failing (5xx, for example 502 ``docker_failed``), or no answer at all. Not the site's own
	check of a 200 answer with a bad body (``bad_answer``): that box may be open."""
	if exc.code == "bad_answer":
		return False
	return exc.status is None or exc.status == 429 or exc.status >= 500


def _replace_stale(ctx, person: str, place, data: dict, body: dict):
	"""The host still holds a box from before the owner changed the sites list; it keeps its
	first list. Destroy it, then open a fresh one (a ticket is used once: place again). When the
	destroy fails, or the fresh open still says ``allow_ignored``, the old list would stay: no
	row is written and the open fails with the plain sentence."""
	from jarvis.agents import computer

	if not _destroy(place.host_url, data):
		_tell_closed(place.placement, OPEN_FAILED)
		raise computer.ComputerError(computer.UNREACHABLE, code="stale_box")
	_tell_closed(place.placement, REPLACED)
	place = _place(person, ctx.agent_id, None)
	try:
		data = _acquire(place, body)
	except computer.ComputerError:
		_tell_closed(place.placement, OPEN_FAILED)
		raise
	if data.get("allow_ignored"):
		_destroy(place.host_url, data)
		_tell_closed(place.placement, OPEN_FAILED)
		raise computer.ComputerError(computer.UNREACHABLE, code="stale_box")
	return place, data


def _destroy(host_url: str, data: dict) -> bool:
	"""DELETE the box of an acquire answer with its own secret. True when the host no longer
	has it (done, or 404 / 401: it does not know the lease)."""
	from jarvis.agents import computer

	try:
		_send(host_url, "DELETE", f"/v1/computer/{data['lease']}", data["lease_secret"], timeout=15)
	except computer.ComputerError as exc:
		return exc.status == 404
	return True


def _place(person: str, agent_id: str, retry_of: str | None) -> frappe._dict:
	"""Admin's placement ``{placement, host_url, ticket}``, or ``ComputerError`` with the
	sentence for the person."""
	from jarvis import admin_client
	from jarvis.agents import computer
	from jarvis.exceptions import AdminRateLimitedError

	try:
		answer = admin_client.computer_place(person, agent_id, KIND_LIVE, retry_of)
	except AdminRateLimitedError:
		# Admin's 429 (``_do_post`` raises it for the 429 status of every admin call): the same
		# as ``busy``. No wait, no second ask; ``retry_after_seconds`` is not used.
		raise computer.ComputerError(ALL_BUSY, status=429, code="busy") from None
	except Exception as exc:
		frappe.logger("jarvis.computer").warning("computer placement failed (%s)", type(exc).__name__)
		raise computer.ComputerError(computer.UNREACHABLE) from None
	if not isinstance(answer, dict):
		raise computer.ComputerError(computer.UNREACHABLE)
	error = answer.get("error")
	if error == "tenant_limit":
		raise computer.ComputerError(TENANT_LIMIT, status=409, code="tenant_limit")
	if error == "busy":
		# Also for a live open and for the answer to a ``retry_of`` call; ``retry_after_s``
		# is for routines, a live open never waits on it.
		raise computer.ComputerError(ALL_BUSY, status=429, code="busy")
	if error:
		# ``disabled`` / ``not_running`` (the tenant is rolling) or a code this site does not
		# know: only the ``get_connection`` answer moves the site's switch, never one refused open.
		raise computer.ComputerError(NOT_AVAILABLE, status=503, code="disabled")
	placement = answer.get("placement")
	if not isinstance(placement, str) or not _PLACEMENT_RE.match(placement):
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
	"""Write the open row. When a request at the same moment already wrote one (the unique
	``live_key``), that row is used as it is: its host, lease and secret, all read back from the
	database, so a row never pairs one box with another box's secret (the losing insert, its
	secret included, is rolled back with its savepoint). When this request got another box
	than the winner's, that box is destroyed with its own secret; this placement, if it is
	another one, is given back to admin."""
	from jarvis.agents import computer

	name = computer._insert_live(
		ctx,
		data["lease"],
		host_url=place.host_url,
		placement=place.placement,
		kind=KIND_LIVE,
		lease_secret=data["lease_secret"],
		expires_at=box_expiry(data.get("expires_at")),
	)
	row = frappe.db.get_value(
		SESSION, name, ["name", "lease", "host_url", "placement", "kind", "agent", "person"], as_dict=True
	)
	if (row.host_url, row.lease) != (place.host_url, data["lease"]):
		_destroy(place.host_url, data)  # best effort: the host's idle reaper is the backstop
	if row.placement != place.placement:
		_tell_closed(place.placement, OPEN_FAILED)
	row.reused = bool(data.get("reused"))
	row.saving_previous = bool(data.get("saving_previous"))
	return row


def box_expiry(value):
	"""The host's ``expires_at`` of a box (``2026-12-14T10:00:00Z``, UTC) as a naive datetime
	in the site's time zone, as Frappe stores a Datetime. None when it cannot be read."""
	from datetime import UTC, datetime

	from frappe.utils import convert_utc_to_system_timezone

	if not isinstance(value, str) or not value or len(value) > 40:
		return None
	try:
		moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
	except ValueError:
		return None
	if moment.tzinfo is None:
		moment = moment.replace(tzinfo=UTC)
	return convert_utc_to_system_timezone(moment.astimezone(UTC)).replace(tzinfo=None)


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
	from jarvis.exceptions import AdminRateLimitedError

	name = row if isinstance(row, str) else row.name
	data = frappe.db.get_value(
		SESSION, name, ["placement", "started_at", "closed_at", "close_tries"], as_dict=True
	)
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
	except AdminRateLimitedError:
		# Admin's 429: keep the report owed for the tick, but it is not one of the tries
		# (``REPORT_MAX_TRIES`` counts refusals; the day limit still ends a stuck row).
		frappe.logger("jarvis.computer").warning("computer close report rate limited")
		_set(name, close_pending=1)
		return
	except Exception as exc:
		frappe.logger("jarvis.computer").warning("computer close not reported (%s)", type(exc).__name__)
		_set(name, close_pending=1, close_tries=cint(data.close_tries) + 1)
		return
	_set(name, close_pending=0)


def _placement_live(placement: str, closed: str) -> bool:
	return bool(frappe.db.exists(SESSION, {"placement": placement, "state": "ready", "name": ["!=", closed]}))


def retry_reports() -> None:
	"""The one-minute tick: queue every close report that is still owed a minute after the
	close, oldest first. A report admin refused ``REPORT_MAX_TRIES`` times, or still owed a day
	after the close, is given up (logged once): admin frees the slot when the host confirms
	the box is gone, and a stuck row never starves newer ones. Runs also while the computer is
	off for the site (a slot must always be freed)."""
	now = now_datetime().timestamp()
	# system context: the scheduler looks at every person's closed computer.
	for row in frappe.get_all(
		SESSION,
		filters={"close_pending": 1},
		fields=["name", "closed_at", "close_tries"],
		order_by="closed_at asc",
		limit_page_length=500,
	):
		age = now - get_datetime(row.closed_at).timestamp() if row.closed_at else REPORT_MAX_AGE_S
		if cint(row.close_tries) >= REPORT_MAX_TRIES or age >= REPORT_MAX_AGE_S:
			_set(row.name, close_pending=0)
			frappe.logger("jarvis.computer").warning(
				"computer close report given up after %s tries: %s", cint(row.close_tries), row.name
			)
			continue
		if age < RETRY_AFTER_S:
			continue
		queue_report(row.name)


def drop_secret(session: str) -> None:
	"""Delete a closed row's stored lease secret once nothing calls its host again (after the
	box's destroy, or at a close that destroys nothing). Never raises."""
	from frappe.utils.password import remove_encrypted_password

	try:
		remove_encrypted_password(SESSION, session, SECRET_FIELD)
	except Exception as exc:
		frappe.logger("jarvis.computer").warning("computer secret not dropped (%s)", type(exc).__name__)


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
	"""The origin the person's browser uses for this site; the host lets only that origin
	frame the watch screen. The request's ``Origin`` header when its host is this site's (the
	request's own host, or the configured host name); else the site's canonical URL
	(``get_url``: the configured host name, or the request host with the scheme the TLS proxy
	reports). A caller-supplied origin for another host is never passed on. "" when none is a
	plain ``scheme://host[:port]``."""
	try:
		headers = frappe.request.headers or {}
	except Exception:  # no request (a job or the console)
		headers = {}
	sent = _origin_of(headers.get("Origin"))
	if sent and urlsplit(sent).hostname in _site_hostnames():
		return sent
	return _origin_of(_site_url())


def _site_url() -> str:
	try:
		return frappe.utils.get_url()
	except Exception:
		return ""


def _configured_hosts() -> list[str]:
	"""The ``host_name`` (or ``hostname``) of site config, as ``host[:port]``."""
	out = []
	for key in ("host_name", "hostname"):
		value = frappe.conf.get(key)
		if isinstance(value, str) and value.strip():
			text = value.strip()
			netloc = urlsplit(text if "//" in text else f"//{text}").netloc
			if netloc:
				out.append(netloc.lower())
	return out


def _request_host() -> str:
	"""The ``Host`` of the current request (``host[:port]``), "" outside a request."""
	try:
		host = frappe.request.host
	except Exception:
		return ""
	return host.strip().lower() if isinstance(host, str) else ""


def _site_hostnames() -> set[str]:
	"""Host names (no port) this site answers on: the request's own host, the configured host
	name and the canonical URL's host."""
	names = {urlsplit(f"//{netloc}").hostname for netloc in (*_configured_hosts(), _request_host()) if netloc}
	names.add(urlsplit(_site_url()).hostname)
	names.discard(None)
	names.discard("")
	return names


def _origin_of(value) -> str:
	"""``value`` reduced to exactly ``scheme://host[:port]``, lower case, without a default
	port (443 for https, 80 for http), as a browser sends ``Origin``. "" when it is not an http
	or https URL with a host, or carries a user or password."""
	if not isinstance(value, str) or not value or len(value) > 300:
		return ""
	try:
		parts = urlsplit(value.strip())
		port = parts.port
	except ValueError:
		return ""
	scheme = parts.scheme.lower()
	if scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
		return ""
	host = parts.hostname.lower()
	if ":" in host:
		host = f"[{host}]"
	if port == {"https": 443, "http": 80}[scheme]:
		port = None
	return f"{scheme}://{host}" + (f":{port}" if port else "")


def view_url(row, token: str) -> str:
	"""``{host_url}/view/{token}/`` of the row's host ("" when the row has no usable host)."""
	host = checked_host(row.get("host_url") if "host_url" in row else _host_of(row.name))
	return f"{host}/view/{token}/" if host else ""
