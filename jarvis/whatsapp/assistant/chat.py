"""The chat a WhatsApp request runs in: its marker, and notes to its owner.

The marker is permanent. A forwarded text stays in the model's context for the whole chat,
so the server can never tell which text caused a later call, also when the owner types.
Other work belongs in another chat.
"""

import frappe
from frappe.utils import cint, escape_html

CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
SESSION = "Jarvis Chat Session"
FLAG = "whatsapp_assistant"
ORIGIN = "whatsapp"


def flag_ready() -> bool:
	"""False when this code runs before its migrate."""
	return frappe.get_meta(CONV).has_field(FLAG)


def is_assistant_chat(conversation: str | None) -> bool:
	if not (conversation and flag_ready()):
		return False
	return bool(cint(frappe.db.get_value(CONV, conversation, FLAG)))


def assistant_chats(conversations: list[str]) -> list[str]:
	"""Those of ``conversations`` that came from WhatsApp."""
	if not flag_ready():
		return []
	return frappe.get_all(CONV, filters={"name": ("in", conversations), FLAG: 1}, pluck="name")


def create(owner: str, title: str) -> str:
	"""An empty marked chat owned by ``owner``. The marker lands with the row, so the chat
	never exists without its limits. Commits."""
	from jarvis._session import impersonate

	with impersonate(owner):
		doc = frappe.get_doc({"doctype": CONV, "title": title[:140], "status": "Active", FLAG: 1})
		doc.flags.jarvis_server_write = True
		doc.insert()
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the send opens its own transaction
	return doc.name


def drop(conversation: str) -> None:
	"""Remove a chat that never got its first message, so retries leave none behind. Commits."""
	frappe.delete_doc(CONV, conversation, force=True, ignore_permissions=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- a job, nothing else is pending


def note(conversation: str | None, text: str) -> None:
	"""Add a line from Jarvis to the chat. Does not commit."""
	from jarvis.chat.api import _next_seq

	if not (conversation and frappe.db.exists(CONV, conversation)):
		return
	doc = frappe.get_doc(
		{
			"doctype": MSG,
			"conversation": conversation,
			"seq": _next_seq(conversation),
			"role": "assistant",
			"content": text,
			"streaming": 0,
		}
	)
	doc.flags.jarvis_server_write = True
	doc.insert(ignore_permissions=True)


def notify(owner: str, subject: str, body: str, conversation: str | None = None) -> None:
	"""The bell, and a refresh of an open board. Commits; never raises."""
	from jarvis.chat import events, macros

	try:
		events.publish_to_user(
			owner, {"kind": "approval:new", "conversation_id": conversation or "", "question": subject}
		)
	except Exception:
		log("whatsapp assistant: notify failed")
	macros.notify_owner(
		owner,
		subject=escape_html(subject),
		body=escape_html(body),
		link=f"/jarvis/c/{conversation}" if conversation else None,
	)


def log(title: str) -> None:
	"""The traceback alone: Frappe's own adds local variables, which hold people's messages."""
	frappe.log_error(title=title, message=frappe.get_traceback())


def on_trash(doc, method=None) -> None:
	"""A run still going in a deleted chat loses its sign-in: without its chat the server
	could no longer tell that the limits apply."""
	if doc.get(FLAG) and doc.get("session_key"):
		frappe.db.delete(SESSION, {"session_key": doc.session_key})
