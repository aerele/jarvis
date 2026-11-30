"""Pick up a moved container's address by itself.

A container's address names its fleet host, so when admin moves the container to another host the
address changes. The site used to pull it only once a day (``onboarding.scheduled_sync_connection``),
and chat dialled the old, destroyed container until then. Now the site heals itself when admin
reports a newer assignment:

- the chat gate (``account._admin_chat_gate``) already holds admin's ``get_connection`` answer;
- the */5 heartbeat reply carries admin's view (``connection``) for a site nobody is using;
- admin can ask (``nudge``: a data-free POST, after a move);
- an operator can press *Sync connection* in Jarvis Settings (``diagnostics.sync_connection_now``).

Every trigger runs the same ``heal``: pull ``get_connection`` WITHOUT a site proof (the device
pairing carries its own proof, so a proof is never needed here), write the connection only when
admin's assignment is newer than the one held and the new container reads Ready, then wake the
dispatcher so queued turns go out. At most one heal a minute per site (claimed before anything is
queued, failing closed), and a payload that changed nothing is not written again for ten minutes.
Admin can switch it off (``connection_heal: false``). The wire contract is in jarvis-admin-v2
``docs/fleet-operations.md``, "Site connection sync".
"""

import hashlib
import json

import frappe

from jarvis import tenant_authority
from jarvis._cache_latch import claim_once

CAPABILITY = "connection_heal"
# Every key below starts with this prefix, which hooks.persistent_cache_keys keeps through the
# pump watchdog's 5-minute full cache clear.
PREFIX = "jarvis:connection_heal:"
LATCH_KEY = PREFIX + "latch"
LATCH_S = 60
NO_PROGRESS_S = 600
# Keys written with an expiry are read with ``get_value(..., expires=True)``: without it Frappe 15
# keeps the first answer (even "none") in the request-local cache and never sees a later write.
PULL_TIMEOUT_S = 15
# A redis_lock key is raw (no site prefix), so the site goes in the name: sites on one bench
# must never block each other's heal. Longer than a worst-case heal.
LOCK_NAME = "jarvis_connection_heal"
LOCK_S = 180


def _lock_name() -> str:
	return f"{LOCK_NAME}:{frappe.local.site}"


ADMIN_PULLED_KEY = PREFIX + "admin_pulled_at"
CONTAINER_KEY = PREFIX + "container"
HEALTH_TTL_S = 7 * 24 * 3600


def url_digest(agent_url: str | None) -> str:
	"""First 16 hex of SHA-256 over the stripped address; empty for none (same as admin)."""
	url = (agent_url or "").strip()
	return hashlib.sha256(url.encode()).hexdigest()[:16] if url else ""


def llm_digest(settings) -> str:
	"""A one-way digest of the LLM settings this site saved (provider, model, base URL, auth
	mode), so admin can tell whether its copy matches without seeing any value."""
	body = {
		k: str(settings.get(f"llm_{k}") or "").strip() for k in ("provider", "model", "base_url", "auth_mode")
	}
	return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


def _held() -> tuple:
	"""(generation, handle, agent_url) this site holds now."""

	def single(field):
		return frappe.db.get_single_value("Jarvis Settings", field)

	return (
		single(tenant_authority.GEN_FIELD),
		single(tenant_authority.HANDLE_FIELD) or None,
		(single("agent_url") or "").strip(),
	)


def admin_is_newer(generation, handle, *, url: str = "", digest: str = "") -> bool:
	"""Whether admin's assignment (generation, handle and an address, given as the URL or its
	digest) is newer than the one this site holds, by the same rules ``write_connection``'s guard
	applies: a higher generation, or the same generation with the same (or an unknown) handle and a
	different address. Never true without an address and a handle: a payload with none (a
	suspended or destroyed tenant) must not trigger a heal at all."""
	incoming_digest = url_digest(url) if url else (digest or "")
	if not incoming_digest or not handle or generation is None:
		return False
	held_gen, held_handle, held_url = _held()
	try:
		decision = tenant_authority.decide(held_gen, held_handle, generation, handle)
	except tenant_authority.AuthorityInvariantError:
		return False
	if decision == tenant_authority.REJECT:
		return False
	stored = tenant_authority._norm_generation(held_gen)
	# A higher generation counts only against a real stored one: with none stored yet (0 before
	# admin's backfill), the address alone decides, or every check would read as "newer".
	if stored is not None and int(generation) > stored:
		return True
	return incoming_digest != url_digest(held_url)


def request_heal(trigger: str) -> bool:
	"""Queue one heal if none ran in the last minute. The latch is claimed HERE, before anything
	is queued, so a flood of triggers (or of forged pings) queues at most one job a minute; a cache
	error counts as claimed (fail closed). The job is queued immediately, not after commit: a
	trigger from a GET request (the desk's boot) must not lose it to the rollback. Never raises."""
	try:
		if not claim_once(LATCH_KEY, LATCH_S):
			return False
		frappe.enqueue("jarvis.connection_heal.run_heal", queue="short", trigger=trigger)
		return True
	except Exception:
		return False


def consider(payload: dict, trigger: str) -> bool:
	"""A trigger with admin's full ``get_connection`` answer in hand (the chat gate): heal when it
	names a newer assignment, admin has not switched healing off, and the new container is Ready.
	Never raises."""
	try:
		if not isinstance(payload, dict) or payload.get(CAPABILITY) is False:
			return False
		if payload.get("chat_readiness") != "Ready":
			return False
		if not admin_is_newer(
			payload.get(tenant_authority.GEN_FIELD),
			payload.get(tenant_authority.HANDLE_FIELD),
			url=payload.get("agent_url") or "",
		):
			return False
		return request_heal(trigger)
	except Exception:
		return False


def consider_heartbeat(view) -> bool:
	"""The heartbeat reply's ``connection`` (admin's view: generation, handle, address digest,
	ready, connection_heal). Never raises; an older admin sends no such key."""
	try:
		if not isinstance(view, dict) or view.get(CAPABILITY) is False or view.get("ready") is not True:
			return False
		if not admin_is_newer(
			view.get("generation"), view.get("handle"), digest=view.get("url_digest") or ""
		):
			return False
		return request_heal("heartbeat")
	except Exception:
		return False


def run_heal(trigger: str = "") -> None:
	"""The queued job. Runs as Administrator (it writes Jarvis Settings); logs, never raises."""
	# nosemgrep: frappe-setuser -- background job has no session user; the heal writes Jarvis Settings
	frappe.set_user("Administrator")
	try:
		heal(trigger)
	except Exception:
		frappe.log_error(title="connection heal failed", message=frappe.get_traceback())


def heal(trigger: str, *, manual: bool = False) -> dict:
	"""Pull the connection and write it when admin's assignment is newer. Returns
	``{"outcome": ..., "changed": bool}``; ``outcome`` is one of ``changed``, ``unchanged``,
	``rejected``, ``held``, ``no_url``, ``not_ready``, ``disabled``, ``backoff``, ``busy``,
	``unreachable``, ``error``. ``manual`` (the Settings button) ignores admin's switch and the backoff."""
	from jarvis import admin_client
	from jarvis._redis_lock import redis_lock
	from jarvis.exceptions import (
		AdminAuthError,
		AdminRateLimitedError,
		AdminUnreachableError,
		AdminValidationError,
	)
	from jarvis.onboarding import write_connection

	with redis_lock(_lock_name(), timeout_s=LOCK_S) as got:
		if not got:
			return {"outcome": "busy", "changed": False}
		try:
			data = admin_client.get_connection(timeout_s=PULL_TIMEOUT_S) or {}
		except (AdminUnreachableError, AdminAuthError, AdminValidationError, AdminRateLimitedError):
			# Admin down, not onboarded, refused: an expected answer, not a bug to log (anyone can
			# trigger a heal once a minute through the ping).
			return _done(trigger, "unreachable")
		if not manual and data.get(CAPABILITY) is False:
			return _done(trigger, "disabled")
		if not data.get("agent_url"):
			return _done(trigger, "no_url")
		if data.get("chat_readiness") != "Ready":
			return _done(trigger, "not_ready")
		key = PREFIX + "no_progress:" + _payload_key(data)
		if not manual and frappe.cache().get_value(key, expires=True):
			return _done(trigger, "backoff")
		try:
			outcome = write_connection(data) or "no_url"
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.cache().set_value(key, 1, expires_in_sec=NO_PROGRESS_S)
			frappe.log_error(title="connection heal: write failed", message=frappe.get_traceback())
			return _done(trigger, "error")
		if outcome == "changed":
			_wake_dispatcher()
		elif not manual:
			# This exact payload changed nothing: do not write it again for a while. A real later
			# move has another (generation, handle, address), so it is never held back.
			frappe.cache().set_value(key, 1, expires_in_sec=NO_PROGRESS_S)
		return _done(trigger, outcome)


def _payload_key(data: dict) -> str:
	raw = "|".join(
		str(data.get(k) or "")
		for k in (tenant_authority.GEN_FIELD, tenant_authority.HANDLE_FIELD, "agent_url")
	)
	return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _wake_dispatcher() -> None:
	"""Queued turns wait for the next send or the */5 watchdog otherwise: start the pump now
	that the address is fixed. Best effort."""
	try:
		from jarvis.chat import admission, pump

		pump.ensure_pump(admission.DEFAULT_RELAY_TARGET)
	except Exception:
		frappe.logger("jarvis.connection_heal").warning("pump wake after heal failed", exc_info=True)


def _done(trigger: str, outcome: str) -> dict:
	frappe.logger("jarvis.connection_heal").info(f"connection heal ({trigger or '-'}): {outcome}")
	return {"outcome": outcome, "changed": outcome == "changed"}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def nudge() -> dict:
	"""Admin's "sync now" after a move. Carries no data and changes nothing itself: it only queues
	the same heal the other triggers do (at most one a minute), which pulls from this site's own
	configured admin with its own credentials. Every caller gets the same answer."""
	request_heal("nudge")
	return {"ok": True}


# -- health report (read-only, sent with the heartbeat) -------------------------------------


def note_admin_pull() -> None:
	"""Remember when this site last reached admin. Never raises."""
	try:
		frappe.cache().set_value(ADMIN_PULLED_KEY, frappe.utils.now(), expires_in_sec=HEALTH_TTL_S)
	except Exception:
		pass


def note_container_connect(ok: bool, error: BaseException | None = None) -> None:
	"""Remember the last container connection result (ok, or a short error code). Never raises."""
	try:
		frappe.cache().set_value(
			CONTAINER_KEY,
			{"ok": bool(ok), "error": "" if ok else _error_code(error), "at": frappe.utils.now()},
			expires_in_sec=HEALTH_TTL_S,
		)
	except Exception:
		pass


def _error_code(error: BaseException | None) -> str:
	"""A short code for why the container could not be reached, from the cause chain."""
	import socket
	import ssl

	cause = error
	for _ in range(4):
		if cause is None:
			break
		if isinstance(cause, socket.gaierror):
			return "dns"
		if isinstance(cause, ConnectionRefusedError):
			return "refused"
		if isinstance(cause, ssl.SSLError):
			return "tls"
		if isinstance(cause, TimeoutError | socket.timeout):
			return "timeout"
		status = getattr(cause, "status_code", None)
		if isinstance(status, int):
			return f"http_{status}"
		cause = cause.__cause__ or cause.__context__
	return "unreachable"


def site_report() -> dict:
	"""The heartbeat's ``site_connection``: this site heals itself, the assignment and address
	digest it holds, and a read-only health report. No address, token or secret."""
	from jarvis.chat import device

	held_gen, _handle, held_url = _held()
	settings = frappe.get_cached_doc("Jarvis Settings")
	health = {"paired": bool(device.has_paired_token(settings)), "llm_digest": llm_digest(settings)}
	pulled = frappe.cache().get_value(ADMIN_PULLED_KEY, expires=True)
	if pulled:
		health["admin_pulled_at"] = str(pulled)[:19]
	container = frappe.cache().get_value(CONTAINER_KEY, expires=True)
	if isinstance(container, dict):
		entry = {"ok": bool(container.get("ok")), "at": str(container.get("at") or "")[:19]}
		if container.get("error"):
			entry["error"] = container["error"]
		health["container"] = entry
	report = {"self_heal": True, "url_digest": url_digest(held_url), "health": health}
	gen = tenant_authority._norm_generation(held_gen)
	if gen is not None:
		report["generation"] = gen
	return report
