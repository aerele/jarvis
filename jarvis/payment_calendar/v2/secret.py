"""Site secrets for Payment Calendar signatures."""

from hashlib import sha256

import frappe

from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable


def derive(label: str) -> bytes:
	"""Use the current site secret to sign new values."""
	conf = frappe.local.conf
	return _digest(label, conf.get("encryption_key") or conf.get("db_password"))


def candidates(label: str) -> list[bytes]:
	"""Check the current secret first, then the password used before key setup."""
	conf = frappe.local.conf
	encryption_key = conf.get("encryption_key")
	password = conf.get("db_password")
	secrets = [_digest(label, encryption_key or password)]
	if encryption_key and password:
		secrets.append(_digest(label, password))
	return secrets


def _digest(label: str, value: str | None) -> bytes:
	if not value:
		metrics.queue_alert("config_missing", "", "signing_secret_missing")
		raise TemporarilyUnavailable
	return sha256((label + value).encode()).digest()
