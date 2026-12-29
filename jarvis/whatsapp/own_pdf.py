"""A document as a PDF to the user's own WhatsApp: ``send_whatsapp`` with ``to`` "me".

It needs no template, because the user wrote to the business number within the last 24 hours. It
goes only to a verified number of the user who asks, never to one the model names. The PDF is
whole: what is hidden in the assistant's texts can be in it, so the card says who can open it.
"""

import frappe
from frappe.utils import add_to_date, now_datetime

from jarvis.exceptions import InvalidArgumentError
from jarvis.whatsapp import client, send
from jarvis.whatsapp.assistant import intake, privacy

ME = "me"
_MARK = ME + ":+"  # with the number, as the card and Confirm hold it
_WINDOW_H = 24
_WHO = "you. Whoever holds the business phone can open it too"


def is_own(to) -> bool:
	return isinstance(to, str) and (to.strip().lower() == ME or to.startswith(_MARK))


def resolve(doctype: str, name: str, to: str) -> dict:
	"""What the card shows and Confirm sends, in the shape of ``send_whatsapp.resolve_send``."""
	_check_document(doctype, name)
	number = _number(to.removeprefix(_MARK) if to.startswith(_MARK) else None)
	return {
		"own": True,
		"doctype": doctype,
		"name": name,
		"to": number,
		"contact": _WHO,
		"opt_in": True,
		"opt_in_confirmed": False,
		"template": "",
		"language": "",
		"has_pdf": True,
		"rendered_body": f"{doctype} {name}",
	}


def parked_call(resolved: dict) -> dict:
	return {"doctype": resolved["doctype"], "name": resolved["name"], "to": _MARK + resolved["to"]}


def deliver(resolved: dict) -> dict:
	doctype, name = resolved["doctype"], resolved["name"]
	# Made before the row is saved: a PDF that fails must not leave a message stuck as Queued.
	pdf = frappe.get_print(doctype, name, as_pdf=True)
	message = send._queue(None, None, resolved["to"], reference=(doctype, name), contact="", no_opt_in=False)
	sent = send._send(
		message,
		client.send_document,
		caption=resolved["rendered_body"],
		document_b64=send._b64(pdf),
		document_filename=f"{name}.pdf",
	)
	return {"doctype": doctype, "name": name, "to": ME, "has_pdf": True, **sent}


def _check_document(doctype: str, name: str) -> None:
	if privacy.is_pay(doctype):
		raise InvalidArgumentError("Pay documents are never sent on WhatsApp. Open it in Jarvis.")
	if not frappe.get_meta(doctype).is_submittable:
		raise InvalidArgumentError(f"{doctype} cannot be sent as a PDF, only documents such as invoices.")
	frappe.has_permission(doctype, "print", doc=name, throw=True)
	docstatus = frappe.db.get_value(doctype, name, "docstatus")
	if docstatus == 2:
		raise InvalidArgumentError(f"{name} is cancelled, so its PDF is not sent.")
	if docstatus == 0 and not frappe.db.get_single_value("Print Settings", "allow_print_for_draft"):
		raise InvalidArgumentError(f"{name} is a draft, and Print Settings do not allow printing drafts.")


def _number(shown: str | None) -> str:
	"""The user's number that wrote last. ``shown``: the one on the card, checked again."""
	user = frappe.session.user
	filters = {
		"user": user,
		"received_at": (">", add_to_date(now_datetime(), hours=-_WINDOW_H)),
		**({"whatsapp_user": shown} if shown else {}),
	}
	number = frappe.db.get_value(intake.INBOUND_DT, filters, "whatsapp_user", order_by="received_at desc")
	if not number or intake.usable_user(number) != user:
		raise InvalidArgumentError(
			"WhatsApp allows this only within 24 hours of the user's own message to the business number, "
			"from a number verified for them in Jarvis. Ask them to write there first."
		)
	return number
