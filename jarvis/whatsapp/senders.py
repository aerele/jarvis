"""The people who may write to the business number, and admin's copy of their numbers.

Each change is saved here first and then sent to admin as the whole list. A number removed
or turned off therefore stops working on this site at once, even when admin cannot be
reached. The list counts as sent only when admin accepted exactly this list; until then the
cron sends it again.
"""

import hashlib

import frappe
from frappe import _

from jarvis._redis_lock import redis_lock
from jarvis.exceptions import JarvisError
from jarvis.permissions import JARVIS_ACCESS_ROLES, has_jarvis_access, is_valid_unattended_owner
from jarvis.whatsapp import client
from jarvis.whatsapp.db import committed

SETTINGS_DT = "Jarvis WhatsApp Settings"
USER_DT = "Jarvis WhatsApp User"
INBOUND_DT = "Jarvis WhatsApp Inbound"
# What a message nobody acts on is left with. The row stays, so it is never taken in twice.
IGNORED = {"state": "Ignored", "text": ""}
MAX_SENDERS = 200  # admin's limit
# Stored in place of the fingerprint while nobody knows which list admin holds.
UNKNOWN = "unknown"
_LOCK = "jarvis_whatsapp_senders"


def add(number: str, user: str) -> None:
	if frappe.db.exists(USER_DT, number):
		frappe.throw(_("This number is already on the list."))
	_refuse_when_full()
	doc = frappe.get_doc({"doctype": USER_DT, "number": number, "user": user, "enabled": 1})
	_save_and_push(lambda: doc.insert(ignore_permissions=True))


def update(number: str, **changes) -> None:
	"""Change `enabled` or `user`. A new user starts unverified (see the controller)."""
	doc = _get(number)
	if changes.get("enabled") and not doc.enabled:
		_refuse_when_full()
	doc.update(changes)
	_save_and_push(lambda: doc.save(ignore_permissions=True))


def remove(number: str) -> None:
	_get(number)
	_save_and_push(lambda: _delete(number))


def push() -> bool:
	"""Send admin the list unless it already has it. True when admin has the current list.

	Also the cron entry, every 5 minutes. A site that never listed a number makes no call.
	"""
	with redis_lock(_LOCK, timeout_s=180, blocking_timeout_s=5) as got:
		if not got:
			return False  # another push is running; the cron checks again
		numbers = allowed_numbers()
		if _is_pushed(numbers):
			return True
		with committed():
			# A call that times out may still have reached admin. Going back to the old list
			# must then not look as if admin had it.
			frappe.db.set_single_value(SETTINGS_DT, "senders_pushed_hash", UNKNOWN)
		try:
			client.set_allowed_senders(numbers)
		except JarvisError as exc:
			with committed():
				frappe.db.set_single_value(
					SETTINGS_DT, "senders_push_error", f"{type(exc).__name__}: {exc}"[:300]
				)
			return False
		with committed():
			frappe.db.set_single_value(
				SETTINGS_DT, {"senders_pushed_hash": _fingerprint(numbers), "senders_push_error": ""}
			)
		return True


def push_state() -> dict:
	pending = not _is_pushed(allowed_numbers())
	error = frappe.db.get_single_value(SETTINGS_DT, "senders_push_error") or ""
	return {"pending": pending, "error": error if pending else ""}


def allowed_numbers() -> list[str]:
	"""Numbers admin may accept messages from. Unverified ones too: their code must arrive. Not
	those of a user who lost access to Jarvis: admin must not keep that person's messages."""
	sender, user, role = (frappe.qb.DocType(dt) for dt in (USER_DT, "User", "Has Role"))
	rows = (
		frappe.qb.from_(sender)
		.join(user)
		.on(user.name == sender.user)
		.join(role)
		.on((role.parent == user.name) & (role.parenttype == "User"))
		.select(sender.name)
		.distinct()
		.where((sender.enabled == 1) & _may_use_jarvis(user, role))
		.orderby(sender.name)
	).run()
	return [row[0] for row in rows]


def is_linkable(user: str) -> bool:
	"""A real, active person who can open Jarvis. Never Administrator or Guest."""
	return is_valid_unattended_owner(user) and has_jarvis_access(user)


def linkable(users: set[str]) -> set[str]:
	"""The ones of ``users`` that `is_linkable` accepts, in one query."""
	if not users:
		return set()
	user, role = frappe.qb.DocType("User"), frappe.qb.DocType("Has Role")
	rows = (
		frappe.qb.from_(user)
		.join(role)
		.on((role.parent == user.name) & (role.parenttype == "User"))
		.select(user.name)
		.distinct()
		.where(_may_use_jarvis(user, role) & user.name.isin(list(users)))
	).run()
	return {row[0] for row in rows}


def search_linkable(query: str, limit: int = 20) -> list[dict]:
	"""The same people `is_linkable` accepts, found by name or email."""
	user, role = frappe.qb.DocType("User"), frappe.qb.DocType("Has Role")
	like = f"%{query.strip()}%"
	return (
		frappe.qb.from_(user)
		.join(role)
		.on((role.parent == user.name) & (role.parenttype == "User"))
		.select(user.name, user.full_name)
		.distinct()
		.where(_may_use_jarvis(user, role))
		.where(user.name.like(like) | user.full_name.like(like))
		.orderby(user.full_name)
		.limit(limit)
	).run(as_dict=True)


def ignore_waiting(number: str) -> None:
	"""Messages not acted on yet must not reach the number's next user, or come back to life
	when it is turned on again."""
	frappe.db.set_value(INBOUND_DT, {"from_number": number, "state": "New"}, IGNORED)


def on_user_trash(doc, method=None) -> None:
	"""User ``on_trash``: the number rows link to the User and would block the delete."""
	for number in frappe.get_all(USER_DT, filters={"user": doc.name}, pluck="name"):
		_delete(number)
	frappe.db.delete(INBOUND_DT, {"user": doc.name})


# -- small helpers -------------------------------------------------------------------------


def _may_use_jarvis(user, role):
	"""`is_linkable` as a condition on User joined to its roles."""
	return (
		(user.enabled == 1)
		& (user.user_type == "System User")
		& user.name.notin(["Administrator", "Guest"])
		& role.role.isin(JARVIS_ACCESS_ROLES)
	)


def _save_and_push(save) -> None:
	with committed():
		save()
	push()


def _get(number: str):
	if not frappe.db.exists(USER_DT, number):
		frappe.throw(_("This number is no longer on the list. Refresh the page."), frappe.DoesNotExistError)
	return frappe.get_doc(USER_DT, number)


def _delete(number: str) -> None:
	frappe.delete_doc(USER_DT, number, ignore_permissions=True, delete_permanently=True)


def _refuse_when_full() -> None:
	if frappe.db.count(USER_DT, {"enabled": 1}) >= MAX_SENDERS:
		frappe.throw(_("You can list at most {0} numbers.").format(MAX_SENDERS))


def _is_pushed(numbers: list[str]) -> bool:
	pushed = frappe.db.get_single_value(SETTINGS_DT, "senders_pushed_hash") or ""
	return pushed == (_fingerprint(numbers) if numbers or pushed else "")


def _fingerprint(numbers: list[str]) -> str:
	return hashlib.sha256(",".join(numbers).encode()).hexdigest()
