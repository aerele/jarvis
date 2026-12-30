"""What the assistant sends on WhatsApp: the reply of an approved card, and answers.

Same rules as a template send (``whatsapp.send``): the row is saved before admin is called,
a refusal is Failed, and no answer stays Queued. Only ``recheck`` settles a Queued row, by
reading admin's record. Nothing ever sends a second time.
"""

import frappe
from frappe.utils import cint, now_datetime

from jarvis.exceptions import AdminValidationError, JarvisError
from jarvis.whatsapp import client, send, sync
from jarvis.whatsapp.assistant import chat
from jarvis.whatsapp.db import committed

MESSAGE_DT = "Jarvis WhatsApp Message"
USER_DT = "Jarvis WhatsApp User"
PA = "Jarvis Pending Action"
_PREFIX = "wa-reply-"
_ANSWER = "wa-answer-"
_NOTICE = "wa-notice-"
JOB_KEYS = (_ANSWER, _NOTICE)  # sent by a queued job
_NOT_ALLOWED = "NotAllowedSender"
_REASONS = {
	"OutsideWindow": "WhatsApp allows a free reply only within 24 hours of the person's last message.",
	"131047": "WhatsApp allows a free reply only within 24 hours of the person's last message.",
	"NotAllowedSender": "WhatsApp does not have this number on the allowed list.",
	"NumberRemoved": "The number is no longer verified for this user.",
	"AssistantOff": "The assistant was turned off.",
}


def queue(item: dict, part: dict) -> str | None:
	"""Save the attempt. Does not commit. None when it was saved before."""
	key = _PREFIX + item["name"]
	if not (part.get("to") and part.get("reply")) or frappe.db.exists(MESSAGE_DT, {"idempotency_key": key}):
		return None
	return _save(key, part["to"], item["owner_user"], item["result_doctype"], item["result_name"])


def queue_answer(asked: str, *, conversation: str, to: str, owner: str) -> str:
	"""Save the attempt to answer one user message. The unique key allows only one. Does not
	commit."""
	return _save(_ANSWER + asked, to, owner, chat.CONV, conversation)


def queue_notice(inbound: str, *, to: str, owner: str) -> str | None:
	"""Save the attempt to say that the request starting with ``inbound`` did not start. Does not
	commit. None when it was saved before."""
	key = _NOTICE + inbound
	if frappe.db.exists(MESSAGE_DT, {"idempotency_key": key}):
		return None
	return _save(key, to, owner, None, None)


def answered(asked: str) -> bool:
	return bool(frappe.db.exists(MESSAGE_DT, {"idempotency_key": _ANSWER + asked}))


def chats_of(wamids: list[str], number: str) -> dict:
	"""``{wamid: chat}`` for the assistant's own messages to ``number``."""
	if not wamids:
		return {}
	rows = frappe.get_all(
		MESSAGE_DT,
		filters={"wamid": ("in", wamids), "to_number": number},
		fields=["wamid", "idempotency_key", "reference_name"],
	)
	chats = {}
	for row in rows:
		if row.idempotency_key.startswith(_ANSWER):
			chats[row.wamid] = row.reference_name
		elif row.idempotency_key.startswith(_PREFIX):
			action = row.idempotency_key.removeprefix(_PREFIX)
			chats[row.wamid] = frappe.db.get_value(PA, action, "conversation")
	return chats


def sent_since(number: str, since) -> list:
	"""When the assistant wrote to ``number``. A message without a wamid never went out."""
	rows = frappe.get_all(
		MESSAGE_DT,
		filters={"to_number": number, "creation": (">=", since), "wamid": ("is", "set")},
		fields=["idempotency_key", "creation"],
	)
	return [r.creation for r in rows if (r.idempotency_key or "").startswith((*JOB_KEYS, _PREFIX))]


def deliver(message: str, text: str, buttons: list[dict] | None = None) -> None:
	"""Send it once. Never raises: the draft is already saved."""
	try:
		_deliver(message, text, buttons)
	except Exception:
		# The reply may be out. The row stays Queued and the recheck settles it.
		frappe.db.rollback()
		send._log("whatsapp assistant: reply outcome unknown", message)


def status_of(action: str) -> str:
	return frappe.db.get_value(MESSAGE_DT, {"idempotency_key": _PREFIX + action}, "status") or ""


def report_later(message: str) -> None:
	"""``on_outcome`` once the caller's change is saved: it commits, and the caller may be
	half way through a page of events."""
	frappe.enqueue("jarvis.whatsapp.assistant.reply.on_outcome", message=message, enqueue_after_commit=True)


def on_outcome(message: str) -> None:
	"""Tell the user about a reply that did not go out. A no-op for every other message."""
	row = frappe.db.get_value(
		MESSAGE_DT,
		message,
		["idempotency_key", "status", "sent_by", "error_code", "reference_doctype", "reference_name"],
		as_dict=True,
	)
	if not row or row.status not in ("Failed", "Unconfirmed"):
		return
	if row.idempotency_key.startswith(_ANSWER):
		return _answer_not_out(row)
	if not row.idempotency_key.startswith(_PREFIX):
		return
	draft = f"The draft {row.reference_doctype or ''} {row.reference_name or ''} was saved".replace("  ", " ")
	if row.status == "Unconfirmed":
		text = f"{draft}, but WhatsApp never confirmed the reply. Check the chat before you write again."
	else:
		text = f"{draft}, but the WhatsApp reply was not sent. {_REASONS.get(row.error_code, '')}".strip()
	action = row.idempotency_key.removeprefix(_PREFIX)
	tell(row.sent_by, frappe.db.get_value(PA, action, "conversation"), text)


def _answer_not_out(row) -> None:
	if row.status == "Unconfirmed":
		text = "WhatsApp never confirmed the answer to this. It may not have reached your phone."
	else:
		text = f"The answer to this was not sent on WhatsApp. {_REASONS.get(row.error_code, '')}".strip()
	tell(row.sent_by, row.reference_name, text)


def tell(owner: str, conversation: str | None, text: str) -> None:
	with committed():
		chat.note(conversation, text)
	chat.notify(owner, "WhatsApp reply needs your attention", text, conversation)


def fail(message: str, code: str, text: str = "") -> None:
	"""It did not go out. Recorded, and told to the user."""
	with committed():
		frappe.db.set_value(
			MESSAGE_DT,
			message,
			{"status": "Failed", "error_code": code[:140], "error_message": text[:300]},
		)
	on_outcome(message)


def still_theirs(number: str, user: str) -> bool:
	row = frappe.db.get_value(USER_DT, number, ["user", "enabled", "verified"], as_dict=True)
	return bool(row and cint(row.enabled) and cint(row.verified) and row.user == user)


def _save(key: str, to: str, owner: str, doctype: str | None, name: str | None) -> str:
	doc = frappe.get_doc(
		{
			"doctype": MESSAGE_DT,
			"idempotency_key": key,
			"status": "Queued",
			"to_number": to,
			"reference_doctype": doctype or None,
			"reference_name": name or None,
			"sent_by": owner,
		}
	)
	doc.flags.ignore_links = True  # a log: it must save even if the draft is deleted at once
	return doc.insert(ignore_permissions=True).name


def _deliver(message: str, text: str, buttons: list[dict] | None) -> None:
	fields = ["idempotency_key", "to_number", "sent_by", "status"]
	row = frappe.db.get_value(MESSAGE_DT, message, fields, as_dict=True)
	if row.status != "Queued":
		return  # this job waited so long that the recheck closed the row, and told the user
	if not still_theirs(row.to_number, row.sent_by):
		return fail(message, "NumberRemoved")
	with committed():
		# The recheck asks admin about a row only after its send has started (``recheck._queued``).
		frappe.db.set_value(MESSAGE_DT, message, "modified", now_datetime(), update_modified=False)
	try:
		answer = client.send_text(
			idempotency_key=row.idempotency_key, to=row.to_number, text=text, buttons=buttons
		)
	except JarvisError as exc:
		code = getattr(exc, "code", "") or type(exc).__name__
		if not _refused(exc, code):
			raise
		if code == _NOT_ALLOWED:
			return _settle_not_allowed(message, row.idempotency_key, str(exc))
		return fail(message, code, str(exc))
	wamid = (answer or {}).get("wamid")
	if not wamid:
		raise ValueError("admin answered without a wamid")
	_sent(message, wamid)


def _settle_not_allowed(message: str, key: str, text: str) -> None:
	"""Admin checks its list before it looks at the key, so this refusal alone does not
	prove that nothing went out. Its record of the key does. Pending: the recheck asks again."""
	answer = client.send_status(idempotency_key=key) or {}
	if answer.get("state") == "Sent" and answer.get("wamid"):
		return _sent(message, answer["wamid"])
	if answer.get("state") == "Failed":
		fail(message, _NOT_ALLOWED, text)


def _sent(message: str, wamid: str) -> None:
	with committed():
		send.mark_sent(message, wamid)
	sync.apply_orphan(wamid)


def _refused(exc: Exception, code: str) -> bool:
	"""Admin answered and did not send."""
	return isinstance(exc, (AdminValidationError, *send._NOT_SENT)) and code not in send._UNCERTAIN_CODES
