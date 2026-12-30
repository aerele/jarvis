"""Settle sends that never got an answer, so no message stays Queued forever.

A send whose reply was lost has no wamid, so its delivery statuses can never find it.
The recheck asks admin what became of the row's idempotency key (`send_status`). Admin
only reads its record: it never sends, so a lost reply can never become a second message,
even after the user sent the same document again with a new key. A key admin never
received is closed there, so the first attempt can no longer go out either.

A row admin still holds as Pending (in flight, or Meta never answered), and any row still
unsure after UNCONFIRMED_AFTER_MIN, becomes Unconfirmed: the user must check the chat
before sending again.
"""

import frappe
from frappe.query_builder import Criterion
from frappe.utils import add_to_date, now_datetime

from jarvis.exceptions import JarvisError
from jarvis.whatsapp import client, send, sync
from jarvis.whatsapp.assistant import reply as assistant_reply
from jarvis.whatsapp.db import committed

MESSAGE_DT = "Jarvis WhatsApp Message"
SETTINGS_DT = "Jarvis WhatsApp Settings"
# Admin's send call may take 150 s (a PDF upload first), so a younger row may still be in
# flight. Admin relies on this too: a key still unclaimed by then was never received.
RECHECK_AFTER_MIN = 3
UNCONFIRMED_AFTER_MIN = 10
_BATCH = 50
_NOTE = "WhatsApp never confirmed this message. Check the chat before you send it again."


def settle_queued() -> None:
	"""Cron entry, every 5 minutes. Costs one indexed query on a site with nothing Queued."""
	if frappe.db.get_single_value(SETTINGS_DT, "connected"):
		for name in _queued(older_than=RECHECK_AFTER_MIN):
			_recheck_or_log(name)
	_mark_unconfirmed()


def _recheck_or_log(message: str) -> None:
	"""One row that fails must not stop the rest, or the age limit below."""
	try:
		_recheck(message)
	except Exception:
		frappe.db.rollback()  # only this row's writes: settled rows and earlier logs are committed
		with committed():
			frappe.log_error(
				title="whatsapp recheck failed", reference_doctype=MESSAGE_DT, reference_name=message
			)


def _recheck(message: str) -> None:
	key = frappe.db.get_value(MESSAGE_DT, message, "idempotency_key")
	try:
		reply = client.send_status(idempotency_key=key) or {}
	except JarvisError:
		# Admin unreachable, or an admin without send_status: the age limit settles it.
		return
	state = reply.get("state")
	if state == "Sent" and reply.get("wamid"):
		with committed():  # one settled row must not wait on the next one
			send.mark_sent(message, reply["wamid"])
		sync.apply_orphan(reply["wamid"])
	elif state == "Failed":
		# Meta refused it, or admin never received it: nothing was sent.
		with committed():
			frappe.db.set_value(
				MESSAGE_DT,
				message,
				{
					"status": "Failed",
					"error_code": str(reply.get("error_code") or "")[:140],
					"error_message": str(reply.get("error_message") or "")[:300],
				},
			)
			assistant_reply.report_later(message)
	# Pending, or an answer this site does not know: still unsure, the age limit settles it.


def _mark_unconfirmed() -> None:
	names = _queued(older_than=UNCONFIRMED_AFTER_MIN)
	if not names:
		return
	msg = frappe.qb.DocType(MESSAGE_DT)
	# One statement. Still Queued: a row the recheck settled a moment ago keeps its status.
	(
		frappe.qb.update(msg)
		.set(msg.status, "Unconfirmed")
		.set(msg.error_message, _NOTE)
		.set(msg.modified, now_datetime())
		.where(msg.name.isin(names) & (msg.status == "Queued"))
	).run()
	for name in names:
		assistant_reply.report_later(name)


def _queued(older_than: int) -> list[str]:
	# A background job: no user is asking, so permissions do not apply.
	msg = frappe.qb.DocType(MESSAGE_DT)
	return (
		frappe.qb.from_(msg)
		.select(msg.name)
		.where((msg.status == "Queued") & (msg.wamid.isnull() | (msg.wamid == "")))
		.where(msg.creation < add_to_date(now_datetime(), minutes=-older_than))
		.where(_still_waits_for_its_job(msg).negate())  # here, or such rows could fill the batch
		.orderby(msg.creation)
		.limit(_BATCH)
	).run(pluck=True)


def _still_waits_for_its_job(msg):
	"""An assistant answer or notice is sent by a queued job, on the workers that run chat. Asking
	admin about its key before that job ran would close the key, and it could never go out.
	The job stamps the row when it starts. After 10 minutes the row counts as lost anyway."""
	return (
		Criterion.any([msg.idempotency_key.like(f"{key}%") for key in assistant_reply.JOB_KEYS])
		& (msg.modified == msg.creation)
		& (msg.creation > add_to_date(now_datetime(), minutes=-UNCONFIRMED_AFTER_MIN))
	)
