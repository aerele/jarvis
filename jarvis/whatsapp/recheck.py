"""Settle sends that never got an answer, so no message stays Queued forever.

A send whose reply was lost has no wamid, so its delivery statuses can never find it.
For a message without a PDF this site kept the exact request, and asking admin again with
the same idempotency key returns the earlier result (`duplicate: true` and the wamid)
instead of sending twice. A PDF is made fresh on each send, so that request cannot be
repeated byte for byte; those rows, and any row still unsure after UNCONFIRMED_AFTER_MIN,
become Unconfirmed: the user must check the chat before sending again.
If admin never received the first call, the repeat sends it now: still one message per key.
"""

import frappe
from frappe.utils import add_to_date, now_datetime

from jarvis.exceptions import JarvisError
from jarvis.whatsapp import client, send, sync
from jarvis.whatsapp.db import committed

MESSAGE_DT = "Jarvis WhatsApp Message"
SETTINGS_DT = "Jarvis WhatsApp Settings"
# Admin's send call may take 150 s (a PDF upload first), so a younger row may still be in flight.
RECHECK_AFTER_MIN = 3
UNCONFIRMED_AFTER_MIN = 10
_BATCH = 50
_NOTE = "WhatsApp never confirmed this message. Check the chat before you send it again."
# Refusals from Meta, which admin gets only after it claimed the key: had the first attempt
# gone out, admin would have replayed it instead. Admin's own checks (the account, the
# request, the key's digest) run before that lookup, so their refusals prove nothing:
# NoAccount after a disconnect, say, while the first attempt did go out.
_META_REFUSED = {
	"ReconnectNeeded",
	"PaymentMethodMissing",
	"TemplateMissing",
	"Undeliverable",
	"OutsideWindow",
	"Rejected",
	"UploadFailed",
}


def settle_queued() -> None:
	"""Cron entry, every 5 minutes. Costs one indexed query on a site with nothing Queued."""
	if frappe.db.get_single_value(SETTINGS_DT, "connected"):
		for name in _queued(older_than=RECHECK_AFTER_MIN, replayable=True):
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
	row = frappe.db.get_value(
		MESSAGE_DT,
		message,
		["idempotency_key", "to_number", "template", "language", "request_components"],
		as_dict=True,
	)
	try:
		reply = client.send_template(
			idempotency_key=row.idempotency_key,
			to=row.to_number,
			template=row.template,
			language=row.language,
			components=row.request_components,
		)
	except JarvisError as exc:
		code = getattr(exc, "code", "")
		if code in _META_REFUSED:
			with committed():  # one settled row must not wait on the next one
				frappe.db.set_value(
					MESSAGE_DT,
					message,
					{"status": "Failed", "error_code": code, "error_message": str(exc)[:300]},
				)
		# Otherwise still in flight, unknown or unreachable: the age limit settles it.
		return
	wamid = (reply or {}).get("wamid")
	if wamid:
		with committed():  # one settled row must not wait on the next one
			send.mark_sent(message, wamid)
		sync.apply_orphan(wamid)


def _mark_unconfirmed() -> None:
	names = _queued(older_than=UNCONFIRMED_AFTER_MIN, replayable=False)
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


def _queued(older_than: int, replayable: bool) -> list[str]:
	filters = {
		"status": "Queued",
		"wamid": ("is", "not set"),
		"creation": ("<", add_to_date(now_datetime(), minutes=-older_than)),
	}
	if replayable:
		filters["request_components"] = ("is", "set")
	# A background job: no user is asking, so permissions do not apply.
	return frappe.get_all(MESSAGE_DT, filters=filters, pluck="name", order_by="creation asc", limit=_BATCH)
