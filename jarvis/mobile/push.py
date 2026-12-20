"""Web Push for the phone app (PWA): a notification when a reply or a macro run
finishes, or a change waits for approval, even when the app is closed.

Standard Web Push, signed with this site's own VAPID key pair (``pywebpush``). No relay
and no third-party account: the browser's push service (Google, Apple, Mozilla) only
carries the encrypted message. Works on Android and on iOS 16.4+ once the app is on the
home screen.

Flow:
- The app asks ``get_push_config`` for the public key, subscribes in the browser, and
  hands the subscription to ``subscribe``, with which notifications the person wants.
- ``events.publish_to_user`` calls ``queue_push`` for every realtime event. It filters
  inline (cheap), then enqueues ``send_push``. The HTTP calls never run in the request
  or the run pump.
- ``send_push`` sends to each of the user's subscribed browsers, and deletes a
  subscription its push service reports as gone (404 or 410).

The private key lives in site config (``jarvis_vapid_private_key``), generated on first
use, never in the repo or the database.
"""

from __future__ import annotations

import base64
import json

import frappe
from frappe.installer import update_site_config
from frappe.utils import now_datetime

from jarvis._redis_lock import redis_lock
from jarvis.jarvis.doctype.jarvis_push_subscription.jarvis_push_subscription import endpoint_hash
from jarvis.mobile import push_message

DOCTYPE = "Jarvis Push Subscription"
PRIVATE_KEY_CONF = "jarvis_vapid_private_key"
PUBLIC_KEY_CONF = "jarvis_vapid_public_key"
SUBJECT_CONF = "jarvis_vapid_subject"
# A push service keeps an undelivered message this long (the phone may be off).
TTL_SECONDS = 6 * 60 * 60
# A subscription that keeps failing (not 404/410) is dropped after this many in a row.
MAX_FAILURES = 5


@frappe.whitelist(methods=["POST"])
def get_push_config() -> dict:
	"""The public key the browser subscribes with."""
	_require_user()
	return {"public_key": _vapid_keys()[1]}


@frappe.whitelist(methods=["POST"])
def subscribe(
	subscription: dict | str, notify_done: int = 1, notify_decision: int = 1, user_agent: str = ""
) -> dict:
	"""Save (or update) this browser's subscription for the session user.

	Called again whenever a preference changes, and on app start: browsers rotate
	endpoints, and the call is idempotent. A browser that was subscribed by another
	person moves to whoever is signed in now."""
	user = _require_user()
	sub = json.loads(subscription) if isinstance(subscription, str) else (subscription or {})
	endpoint = str(sub.get("endpoint") or "").strip()
	keys = sub.get("keys") or {}
	values = {
		"user": user,
		"endpoint": endpoint,
		"p256dh": str(keys.get("p256dh") or ""),
		"auth": str(keys.get("auth") or ""),
		"notify_done": 1 if frappe.utils.cint(notify_done) else 0,
		"notify_decision": 1 if frappe.utils.cint(notify_decision) else 0,
		"user_agent": user_agent or "",
		"failures": 0,
	}
	name = endpoint_hash(endpoint)
	if not frappe.db.exists(DOCTYPE, name):
		try:
			frappe.get_doc({"doctype": DOCTYPE, "endpoint_hash": name, **values}).insert(
				ignore_permissions=True
			)
			return {"ok": True}
		except frappe.DuplicateEntryError:
			# App start and a Settings switch raced on the same browser: the other call
			# made the row, so update it like any later call would.
			pass
	doc = frappe.get_doc(DOCTYPE, name)
	doc.update(values)
	doc.save(ignore_permissions=True)
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def unsubscribe(endpoint: str) -> dict:
	"""Forget this browser's subscription. Only the session user's own row."""
	user = _require_user()
	name = endpoint_hash(str(endpoint or "").strip())
	if frappe.db.get_value(DOCTYPE, name, "user") == user:
		frappe.delete_doc(DOCTYPE, name, ignore_permissions=True, force=True)
	return {"ok": True}


def forget_user(user: str) -> int:
	"""Delete every push subscription of ``user``: "sign out everywhere" and a deleted
	user. Returns how many rows went. A row is not tied to one paired device (the phone
	app signs in with a session), so only the all-devices sign-out can clear them."""
	if not user or not isinstance(user, str):
		raise ValueError("forget_user needs a user")
	names = frappe.get_all(DOCTYPE, filters={"user": user}, pluck="name")
	for name in names:
		frappe.delete_doc(DOCTYPE, name, ignore_permissions=True, force=True)
	return len(names)


def on_user_trash(doc, method=None) -> None:
	"""User ``on_trash``: the rows link to the User, so they would block the delete."""
	forget_user(doc.name)


def queue_push(user: str, payload: dict) -> None:
	"""Hook for ``events.publish_to_user``. Best-effort: never breaks realtime."""
	if not user or user == "Guest" or not push_message.wants_push(payload):
		return
	try:
		if not frappe.db.exists(DOCTYPE, {"user": user}):
			return
		frappe.enqueue(
			"jarvis.mobile.push.send_push",
			queue="short",
			# Not after commit: like publish_realtime, the event is already final, and a
			# caller that never commits (a rolled-back request) must not lose the buzz.
			user=user,
			payload=push_message.slim(payload),
		)
	except Exception:
		frappe.log_error(title="Push queue failed", message=frappe.get_traceback())


def send_push(user: str, payload: dict) -> None:
	"""Background job: send one event to every browser the user subscribed."""
	conversation = payload.get("conversation") or ""
	# A macro run's chat ends with macro:done; its run:end would buzz twice.
	if payload.get("kind") == "run:end" and conversation:
		if frappe.db.exists("Jarvis Macro Run", {"conversation": conversation}):
			return
	title = frappe.db.get_value("Jarvis Conversation", conversation, "title") if conversation else ""
	message = push_message.build_message(payload, _agent_name(), title or "")
	if not message:
		return
	pref = push_message.PREF_FOR_KIND[payload["kind"]]
	rows = frappe.get_all(
		DOCTYPE,
		filters={"user": user, pref: 1},
		fields=["name", "endpoint", "p256dh", "auth", "failures"],
	)
	if not rows:
		return
	# Once per send, outside the per-browser error handling: a broken key or config is
	# the site's fault, and must fail the job loudly rather than count against (and
	# eventually delete) every subscription.
	private_key, subject = _vapid_keys()[0], _subject()
	for row in rows:
		_send_one(row, message, private_key, subject)


def _send_one(row, message: dict, private_key: str, subject: str) -> None:
	from pywebpush import WebPushException, webpush

	try:
		webpush(
			subscription_info={"endpoint": row.endpoint, "keys": {"p256dh": row.p256dh, "auth": row.auth}},
			data=json.dumps(message),
			vapid_private_key=private_key,
			# A fresh dict each call: pywebpush writes aud/exp into it.
			vapid_claims={"sub": subject},
			ttl=TTL_SECONDS,
			timeout=10,
		)
	except (WebPushException, OSError) as e:
		# pywebpush wraps only an HTTP error status. A timeout or a refused connection is
		# a requests error (an OSError): count it the same way, or one dead browser would
		# stop the loop and the user's other browsers would get nothing.
		status = getattr(getattr(e, "response", None), "status_code", None)
		failures = (row.failures or 0) + 1
		if (isinstance(e, WebPushException) and status in (404, 410)) or failures >= MAX_FAILURES:
			frappe.delete_doc(DOCTYPE, row.name, ignore_permissions=True, force=True)
		else:
			frappe.db.set_value(DOCTYPE, row.name, "failures", failures, update_modified=False)
			frappe.log_error(title="Push send failed", message=f"HTTP {status}: {e!r}")
		return
	frappe.db.set_value(
		DOCTYPE, row.name, {"last_sent": now_datetime(), "failures": 0}, update_modified=False
	)


def _require_user() -> str:
	user = frappe.session.user
	if not user or user == "Guest":
		raise frappe.AuthenticationError
	return user


def _agent_name() -> str:
	return frappe.get_cached_value("Jarvis Settings", "Jarvis Settings", "agent_name") or "Jarvis"


def _subject() -> str:
	"""VAPID ``sub``: who a push service contacts about this sender. Apple rejects
	pushes without one; an https site URL or a mailto: address is accepted."""
	configured = frappe.conf.get(SUBJECT_CONF)
	if configured:
		return configured
	url = frappe.utils.get_url()
	return url if url.startswith("https://") else "mailto:noreply@jarvis.invalid"


def _vapid_keys() -> tuple[str, str]:
	"""(private, public) as base64url, made once per site and kept in site config.

	Made under a lock and re-read inside it: two workers racing on first use must not
	each write a different pair, or the subscriptions made with the losing public key
	would never deliver."""
	conf = frappe.get_site_config()
	if conf.get(PRIVATE_KEY_CONF) and conf.get(PUBLIC_KEY_CONF):
		return conf[PRIVATE_KEY_CONF], conf[PUBLIC_KEY_CONF]
	with redis_lock(f"vapid-keygen:{frappe.local.site}", timeout_s=30, blocking_timeout_s=10) as held:
		conf = frappe.get_site_config()
		if conf.get(PRIVATE_KEY_CONF) and conf.get(PUBLIC_KEY_CONF):
			return conf[PRIVATE_KEY_CONF], conf[PUBLIC_KEY_CONF]
		if not held:
			frappe.throw("Notifications are being set up. Try again in a moment.")
		private, public = _new_key_pair()
		update_site_config(PRIVATE_KEY_CONF, private)
		update_site_config(PUBLIC_KEY_CONF, public)
		frappe.local.conf[PRIVATE_KEY_CONF] = private
		frappe.local.conf[PUBLIC_KEY_CONF] = public
		return private, public


def _new_key_pair() -> tuple[str, str]:
	"""A P-256 key pair: the raw 32-byte private value and the uncompressed public
	point, the two forms pywebpush and PushManager.subscribe take."""
	from cryptography.hazmat.primitives import serialization
	from cryptography.hazmat.primitives.asymmetric import ec

	key = ec.generate_private_key(ec.SECP256R1())
	private = key.private_numbers().private_value.to_bytes(32, "big")
	public = key.public_key().public_bytes(
		serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
	)
	return _b64url(private), _b64url(public)


def _b64url(raw: bytes) -> str:
	return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
