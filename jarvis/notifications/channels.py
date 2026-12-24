"""Deliver and remove one person's notice. The bell is a Notification Log row; the
in-app channel is a realtime event.

A notice that no longer applies is DELETED, never marked read, so ``read`` only
ever means the person read it."""

from __future__ import annotations

import hashlib

import frappe
from frappe.utils import cint, escape_html

from jarvis.chat import events

LOG = "Notification Log"
SETTINGS = "Jarvis User Settings"
PREFIX = "jarvis-appr-"
SUBJECT_PREFIX = "Approval needed: "


def _digest(value: str, length: int) -> str:
	return hashlib.sha256(value.encode()).hexdigest()[:length]


def _item_prefix(doctype: str, name: str) -> str:
	return f"{PREFIX}{_digest(f'{doctype}/{name}', 24)}-"


def notice_name(doctype: str, name: str, user: str) -> str:
	"""Fixed per item and user: the primary key is what makes a notice one-time."""
	return _item_prefix(doctype, name) + _digest(user, 16)


def wants(user: str, group: str) -> bool:
	"""The person's own switches. No settings row, or an unmigrated column, is on."""
	from frappe.desk.doctype.notification_settings.notification_settings import (
		is_notifications_enabled,
	)

	if not is_notifications_enabled(user):
		return False
	if not frappe.db.has_column(SETTINGS, group):
		return True
	value = frappe.db.get_value(SETTINGS, {"user": user}, group)
	return value is None or bool(cint(value))


def notified_users(doctype: str, name: str) -> set[str]:
	# Skips permissions, as ``_items`` does: it decides who to notify and shows nothing.
	return set(
		frappe.get_all(LOG, filters={"name": ["like", _item_prefix(doctype, name) + "%"]}, pluck="for_user")
	)


def _items(filters: dict) -> set[tuple[str, str]]:
	rows = frappe.get_all(LOG, filters=filters, fields=["document_type", "document_name"])
	return {(row.document_type, row.document_name) for row in rows}


def notified_items() -> set[tuple[str, str]]:
	return _items({"name": ["like", PREFIX + "%"]})


def items_of(user: str) -> set[tuple[str, str]]:
	return _items({"name": ["like", PREFIX + "%"], "for_user": user})


def add_bell(user: str, doctype: str, name: str, title: str, link: str) -> bool:
	"""False when this person already has the notice. ``Alert`` sends no email and
	is kept even when the recipient is the one who caused it."""
	try:
		frappe.get_doc(
			{
				"doctype": LOG,
				"for_user": user,
				"type": "Alert",
				# Both desks render the title as HTML.
				"subject": escape_html(f"{SUBJECT_PREFIX}{title}"[:140]),
				"document_type": doctype,
				"document_name": name,
				"link": link,
			}
		).insert(ignore_permissions=True, set_name=notice_name(doctype, name, user))
	except frappe.DuplicateEntryError:
		frappe.clear_last_message()
		return False
	return True


def remove_bell(user: str, doctype: str, name: str) -> bool:
	"""True when the notice was still unread: an open desk tab counts those itself."""
	row = notice_name(doctype, name, user)
	unread = frappe.db.get_value(LOG, row, "read") == 0
	frappe.db.delete(LOG, {"name": row})
	return unread


def show_in_app(user: str, doctype: str, name: str, title: str, link: str, *, toast: bool) -> None:
	# No conversation id: a shared chat would replace the whole payload.
	events.publish_to_user(
		user,
		{
			"kind": "notice:new",
			"notice": notice_name(doctype, name, user),
			"item_doctype": doctype,
			"item_name": name,
			"title": title[:140],
			"link": link,
			"toast": toast,
		},
	)


def close_in_app(user: str, doctype: str, name: str, *, was_unread: bool) -> None:
	events.publish_to_user(
		user,
		{
			"kind": "notice:closed",
			"notice": notice_name(doctype, name, user),
			"item_doctype": doctype,
			"item_name": name,
			"was_unread": was_unread,
		},
	)
