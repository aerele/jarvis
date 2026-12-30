"""Messages that listed people write to the business number.

Admin forwards only messages from the numbers this site listed. This side checks again,
because a number may have been removed or turned off since: nothing is stored unless the
number is on, verified, and linked to an active Jarvis user, and the assistant is on.
"""

import re

import frappe
from frappe.utils import add_to_date, now_datetime

from jarvis.whatsapp import assistant_settings, senders, verify
from jarvis.whatsapp.db import committed
from jarvis.whatsapp.times import local_time

SETTINGS_DT = "Jarvis WhatsApp Settings"
USER_DT = "Jarvis WhatsApp User"
INBOUND_DT = "Jarvis WhatsApp Inbound"
_NUMBER = re.compile(r"[0-9]{8,15}")
_SENDER_FIELDS = ["name", "user", "enabled", "verified", "code_hash", "code_expires_at", "code_attempts"]
_PURGE_BATCH = 500


def record(item: dict) -> str | None:
	"""Store one message and return its row name, or None when it must not be stored.

	A verification code is used up here and never stored.

	Safe to call again with the same message. Never commits: the pull saves the row together
	with its cursor. Raises KeyError or ValueError for a malformed item.
	"""
	wamid, number = item["wamid"], str(item["from"])
	if not (wamid and isinstance(wamid, str)) or not _NUMBER.fullmatch(number):
		raise ValueError("bad message id or sender")
	sender = _sender(number)
	if not sender or verify.take_code(sender, str(item.get("text") or ""), local_time(item.get("timestamp"))):
		return None
	if not (sender.verified and _assistant_enabled()):
		return None
	existing = frappe.db.get_value(INBOUND_DT, {"wamid": wamid})
	return existing or _insert(wamid, sender, item)


def purge_old() -> None:
	"""Daily. Deletes for good: a Deleted Document copy would keep the text."""
	# Left waiting when the assistant was turned off: nothing else would erase these sooner.
	stale = add_to_date(now_datetime(), days=-1)
	with committed():
		frappe.db.set_value(INBOUND_DT, {"state": "New", "received_at": ("<", stale)}, senders.IGNORED)
	cutoff = add_to_date(now_datetime(), days=-assistant_settings.retention_days())
	while names := frappe.get_all(
		INBOUND_DT, filters={"received_at": ("<", cutoff)}, pluck="name", limit=_PURGE_BATCH
	):
		with committed():
			frappe.db.delete(INBOUND_DT, {"name": ("in", names)})


def _sender(number: str) -> frappe._dict | None:
	# Locked: a plain read would miss a number turned off after this pull began.
	sender = frappe.db.get_value(USER_DT, number, _SENDER_FIELDS, as_dict=True, for_update=True)
	if sender and sender.enabled and senders.is_linkable(sender.user):
		return sender
	return None


def _assistant_enabled() -> bool:
	return bool(frappe.db.get_single_value(SETTINGS_DT, "assistant_enabled"))


def _insert(wamid: str, sender: frappe._dict, item: dict) -> str:
	from jarvis.whatsapp.assistant import taps

	button = str(item.get("button_id") or "")
	doc = frappe.get_doc(
		{
			"doctype": INBOUND_DT,
			"wamid": wamid,
			"from_number": sender.name,
			"whatsapp_user": sender.name,
			"user": sender.user,
			"received_at": local_time(item.get("timestamp")),
			"message_type": taps.TYPE if button else str(item.get("type") or ""),
			"text": button or str(item.get("text") or ""),
			"forwarded": 1 if item.get("forwarded") else 0,
			"reply_to": str(item.get("reply_to") or ""),
			"state": "New",
		}
	)
	return doc.insert(ignore_permissions=True).name
