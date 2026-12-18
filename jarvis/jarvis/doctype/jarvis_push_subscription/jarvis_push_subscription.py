"""Jarvis Push Subscription DocType controller.

One row per browser that agreed to push notifications from the phone app. It holds
the browser's Web Push subscription (endpoint and keys) and which notifications the
person wants. Rows are written only by ``jarvis.mobile.push`` for the signed-in user,
so the doctype grants nothing to Jarvis User; System Manager may read and delete.
A row is deleted when its push service says the subscription is gone (404 or 410).
"""

import base64
import binascii
import hashlib
from urllib.parse import urlsplit

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

MAX_ENDPOINT_CHARS = 2000

# The server POSTs to the endpoint, so it must belong to a browser push service, or a
# user could point the site at any URL (an internal one included). Chrome, Edge on
# Android, Samsung and Opera use FCM; Firefox uses Mozilla's; Safari uses Apple's
# (Apple asks senders to allow *.push.apple.com); Edge on Windows uses WNS. A site can
# add hosts with the ``jarvis_push_hosts`` site config list.
PUSH_HOSTS = ("fcm.googleapis.com", "updates.push.services.mozilla.com")
PUSH_HOST_SUFFIXES = (".push.apple.com", ".notify.windows.com")


def endpoint_hash(endpoint: str) -> str:
	return hashlib.sha256(endpoint.encode()).hexdigest()


class JarvisPushSubscription(NotRenamable, Document):
	def validate(self) -> None:
		self.endpoint = (self.endpoint or "").strip()
		if not is_push_service(self.endpoint):
			frappe.throw("A push subscription needs an https endpoint on a browser push service.")
		if not valid_keys(self.p256dh, self.auth):
			frappe.throw("A push subscription needs the keys its browser made.")
		self.endpoint_hash = endpoint_hash(self.endpoint)
		self.user_agent = (self.user_agent or "").strip()[:140]


def is_push_service(endpoint: str) -> bool:
	if not endpoint or len(endpoint) > MAX_ENDPOINT_CHARS:
		return False
	parts = urlsplit(endpoint)
	host = (parts.hostname or "").lower()
	if parts.scheme != "https" or parts.port not in (None, 443) or parts.username or parts.password:
		return False
	extra = tuple(h.lower() for h in (frappe.conf.get("jarvis_push_hosts") or []))
	return host in PUSH_HOSTS + extra or host.endswith(PUSH_HOST_SUFFIXES)


def valid_keys(p256dh: str, auth: str) -> bool:
	"""The browser's P-256 public key and 16-byte auth secret, as PushManager gives them.

	Checked here, once, because a bad key fails inside the send (a ValueError or an
	IndexError from the encryption, not a push-service error) on every notification."""
	from cryptography.hazmat.primitives.asymmetric import ec

	public, secret = _b64url(p256dh), _b64url(auth)
	if public is None or secret is None or len(secret) != 16:
		return False
	try:
		ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), public)
	except ValueError:
		return False
	return len(public) == 65


def _b64url(text: str) -> bytes | None:
	if not text or not isinstance(text, str) or len(text) > 200:
		return None
	try:
		return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
	except (binascii.Error, ValueError):
		return None
