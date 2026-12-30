"""Whitelisted calls for the WhatsApp assistant: its settings, who may use it, and the code
each of those people sends to prove their phone.

None of them asks admin for anything but the number list, so a manager can turn a number
off while admin is down.
"""

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.permissions import require_jarvis_access
from jarvis.whatsapp import assistant_settings, senders, verify
from jarvis.whatsapp.numbers import BadNumber, to_whatsapp_number

SETTINGS_DT = "Jarvis WhatsApp Settings"
USER_DT = "Jarvis WhatsApp User"
_SETUP_ROLES = ("System Manager", "Jarvis Admin")


@frappe.whitelist(methods=["POST"])
def get_assistant() -> dict:
	frappe.only_for(_SETUP_ROLES)
	return _assistant()


@frappe.whitelist(methods=["POST"])
def save_assistant(
	enabled: int | None = None, name: str = "", aliases: str = "", message_retention_days: int = 0
) -> dict:
	"""``enabled`` is left as it is unless it is sent: a form that was open while someone else
	turned the assistant off must not turn it on again."""
	frappe.only_for(_SETUP_ROLES)
	if message_retention_days < 1:  # `clean` reads 0 as "never set", and would store 90
		frappe.throw(_("Keep messages for at least 1 day."))
	if enabled is None:
		enabled = frappe.db.get_single_value(SETTINGS_DT, "assistant_enabled")
	values = assistant_settings.clean(enabled, name, aliases, message_retention_days)
	# Only these fields: saving the whole document could put back an old event cursor.
	frappe.db.set_single_value(SETTINGS_DT, values)
	return _assistant()


@frappe.whitelist(methods=["POST"])
def search_users(query: str = "") -> list[dict]:
	"""People a number can be linked to, for the picker."""
	frappe.only_for(_SETUP_ROLES)
	return senders.search_linkable(query)


@frappe.whitelist(methods=["POST"])
def add_sender(number: str, user: str) -> dict:
	frappe.only_for(_SETUP_ROLES)
	default_code = frappe.db.get_single_value(SETTINGS_DT, "default_country_code") or ""
	try:
		digits = to_whatsapp_number(number, default_code)
	except BadNumber as exc:
		frappe.throw(_(str(exc)))
	senders.add(digits, user)
	return _assistant()


@frappe.whitelist(methods=["POST"])
def set_sender_enabled(number: str, enabled: int) -> dict:
	frappe.only_for(_SETUP_ROLES)
	senders.update(number, enabled=1 if cint(enabled) else 0)
	return _assistant()


@frappe.whitelist(methods=["POST"])
def set_sender_user(number: str, user: str) -> dict:
	"""Link the number to another person, who must then verify it again."""
	frappe.only_for(_SETUP_ROLES)
	senders.update(number, user=user)
	return _assistant()


@frappe.whitelist(methods=["POST"])
def remove_sender(number: str) -> dict:
	frappe.only_for(_SETUP_ROLES)
	senders.remove(number)
	return _assistant()


@frappe.whitelist(methods=["POST"])
def retry_push() -> dict:
	frappe.only_for(_SETUP_ROLES)
	senders.push()
	return _assistant()


@frappe.whitelist(methods=["POST"])
def my_numbers() -> dict:
	"""The caller's own numbers and what is left to do for each. Never the code itself."""
	require_jarvis_access()
	rows = frappe.get_all(
		USER_DT,
		filters={"user": frappe.session.user, "enabled": 1},
		fields=["name", "verified", "code_hash", "code_expires_at", "code_attempts"],
		order_by="name asc",
	)
	settings = frappe.db.get_singles_dict(SETTINGS_DT)
	return {
		# Without a connection this site reads no messages, so a code sent now would be lost.
		"business_number": (cint(settings.connected) and settings.business_number) or "",
		"assistant_name": settings.assistant_name or "",
		"numbers": [
			{"number": row.name, "state": "verified" if row.verified else verify.code_state(row)}
			for row in rows
		],
	}


@frappe.whitelist(methods=["POST"])
def create_code(number: str) -> dict:
	"""A fresh code for one of the caller's own numbers. Managers get no one else's."""
	require_jarvis_access()
	return verify.new_code(number, frappe.session.user)


def _assistant() -> dict:
	settings = frappe.db.get_singles_dict(SETTINGS_DT)
	name, aliases = settings.assistant_name or "", settings.assistant_aliases or ""
	return {
		"enabled": bool(cint(settings.assistant_enabled)),
		"name": name,
		"aliases": aliases,
		"message_retention_days": assistant_settings.retention_days(),
		"name_clashes": assistant_settings.name_clashes(name, aliases),
		"senders": _senders(),
		"push": senders.push_state(),
	}


def _senders() -> list[dict]:
	# get_all on purpose: the caller's role was checked, and a Jarvis Admin may not read User.
	rows = frappe.get_all(
		USER_DT,
		fields=["name as number", "user", "user.full_name as full_name", "enabled", "verified"],
		# Named with its table: Frappe v15 leaves a bare "creation" ambiguous beside User's.
		order_by="`tabJarvis WhatsApp User`.creation asc",
	)
	usable = senders.linkable({row["user"] for row in rows})
	for row in rows:
		row["can_use"] = row["user"] in usable
	return rows
