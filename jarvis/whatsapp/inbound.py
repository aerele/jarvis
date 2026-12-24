"""Messages that listed people write to the business number.

Admin forwards only messages from the numbers this site listed. This side checks again,
because a number may have been removed or turned off since: nothing is stored unless the
number is on, verified, and linked to an active user, and the assistant is on.
"""

import re

import frappe

from jarvis.permissions import is_valid_unattended_owner
from jarvis.whatsapp.times import local_time

SETTINGS_DT = "Jarvis WhatsApp Settings"
USER_DT = "Jarvis WhatsApp User"
INBOUND_DT = "Jarvis WhatsApp Inbound"
_NUMBER = re.compile(r"[0-9]{8,15}")


def record(item: dict) -> str | None:
	"""Store one message and return its row name, or None when it must not be stored.

	Safe to call again with the same message. Never commits: the pull saves the row together
	with its cursor. Raises KeyError or ValueError for a malformed item.
	"""
	wamid, number = str(item["wamid"]), str(item["from"])
	if not wamid or not _NUMBER.fullmatch(number):
		raise ValueError("bad message id or sender")
	sender = _sender(number)
	if not (sender and sender.verified and _assistant_enabled()):
		return None
	existing = frappe.db.get_value(INBOUND_DT, {"wamid": wamid})
	return existing or _insert(wamid, sender, item)


def _sender(number: str) -> frappe._dict | None:
	# Locked: a plain read would miss a number turned off after this pull began.
	sender = frappe.db.get_value(
		USER_DT, number, ["name", "user", "enabled", "verified"], as_dict=True, for_update=True
	)
	if sender and sender.enabled and is_valid_unattended_owner(sender.user):
		return sender
	return None


def _assistant_enabled() -> bool:
	return bool(frappe.db.get_single_value(SETTINGS_DT, "assistant_enabled"))


def _insert(wamid: str, sender: frappe._dict, item: dict) -> str:
	doc = frappe.get_doc(
		{
			"doctype": INBOUND_DT,
			"wamid": wamid,
			"from_number": sender.name,
			"whatsapp_user": sender.name,
			"user": sender.user,
			"received_at": local_time(item.get("timestamp")),
			"message_type": str(item.get("type") or ""),
			"text": str(item.get("text") or ""),
			"forwarded": 1 if item.get("forwarded") else 0,
			"reply_to": str(item.get("reply_to") or ""),
			"state": "New",
		}
	)
	return doc.insert(ignore_permissions=True).name
