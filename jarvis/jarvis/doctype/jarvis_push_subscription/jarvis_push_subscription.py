"""Jarvis Push Subscription DocType controller.

One row per browser that agreed to push notifications from the phone app. It holds
the browser's Web Push subscription (endpoint and keys) and which notifications the
person wants. Rows are written only by ``jarvis.mobile.push`` for the signed-in user,
so the doctype grants nothing to Jarvis User; System Manager may read and delete.
A row is deleted when its push service says the subscription is gone (404 or 410).
"""

import hashlib

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

MAX_ENDPOINT_CHARS = 2000


def endpoint_hash(endpoint: str) -> str:
	return hashlib.sha256(endpoint.encode()).hexdigest()


class JarvisPushSubscription(NotRenamable, Document):
	def validate(self) -> None:
		self.endpoint = (self.endpoint or "").strip()
		if not self.endpoint.startswith("https://") or len(self.endpoint) > MAX_ENDPOINT_CHARS:
			frappe.throw("A push subscription needs an https endpoint.")
		if not self.p256dh or not self.auth:
			frappe.throw("A push subscription needs its keys.")
		self.endpoint_hash = endpoint_hash(self.endpoint)
		self.user_agent = (self.user_agent or "").strip()[:140]
