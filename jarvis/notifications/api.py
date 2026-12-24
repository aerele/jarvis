"""The web app's bell: the caller's own Approval Board notices, and marking them read.

Only rows this package wrote are ever listed or changed, and only the session
user's own: v15's Notification Log does not filter by user for Administrator."""

from __future__ import annotations

import html

import frappe

from jarvis.chat import events
from jarvis.notifications.channels import LOG, PREFIX, SUBJECT_PREFIX
from jarvis.notifications.trigger import enabled
from jarvis.permissions import require_jarvis_user

LIMIT = 50


def _mine(**extra) -> dict:
	return {"for_user": frappe.session.user, "name": ["like", PREFIX + "%"], **extra}


def _title(subject: str | None) -> str:
	"""Plain text: the stored subject is escaped for the desk, which renders HTML."""
	return html.unescape(subject or "").removeprefix(SUBJECT_PREFIX)


@frappe.whitelist()
@require_jarvis_user
def list_notices() -> dict:
	"""``{rows, unread}``: the newest notices, and how many are unread in all."""
	if not enabled():
		return {"rows": [], "unread": 0}
	rows = frappe.get_all(
		LOG,
		filters=_mine(),
		fields=["name", "subject", "link", "read", "document_type", "document_name", "creation"],
		order_by="creation desc, name asc",
		limit=LIMIT,
	)
	return {
		"rows": [
			{
				"name": row.name,
				"title": _title(row.subject),
				"link": row.link,
				"read": bool(row.read),
				"item_doctype": row.document_type,
				"item_name": row.document_name,
				"created_at": str(row.creation),
			}
			for row in rows
		],
		"unread": frappe.db.count(LOG, _mine(read=0)),
	}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def mark_notices_read(name: str | None = None) -> dict:
	"""Mark one of the caller's notices read, or all of them. Reading one never
	answers it: the item stays on the board."""
	unread = frappe.get_all(LOG, filters=_mine(read=0), pluck="name")
	names = [row for row in unread if not name or row == name]
	if names:
		frappe.db.set_value(LOG, {"name": ["in", names]}, "read", 1, update_modified=False)
		user = frappe.session.user
		# The caller's other tabs, web app and desk, show the same list.
		payload = {"kind": "notice:read", "notices": names}
		frappe.db.after_commit.add(lambda: events.publish_to_user(user, payload))
	return {"ok": True}
