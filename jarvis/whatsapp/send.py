"""Send a document to its customer or supplier as an approved template.

The message row is saved BEFORE admin is called, so a crash or timeout never loses
track of an attempt. A send whose answer never came back stays Queued: it may have
gone out, and sending it again could message the customer twice.
"""

import base64
import contextlib
import json
import re
import sys

import frappe
from frappe import _
from frappe.utils import escape_html

from jarvis.exceptions import (
	AdminAuthError,
	AdminRateLimitedError,
	AdminRejectedError,
	AdminValidationError,
)
from jarvis.whatsapp import client, consent, documents, facts, mapping, sync
from jarvis.whatsapp.db import committed
from jarvis.whatsapp.numbers import BadNumber, to_whatsapp_number

MESSAGE_DT = "Jarvis WhatsApp Message"
TEMPLATE_DT = "Jarvis WhatsApp Template"
SETTINGS_DT = "Jarvis WhatsApp Settings"
# Admin answered and did not send: safe to mark Failed. Anything else may have gone out.
_NOT_SENT = (AdminAuthError, AdminRateLimitedError, AdminRejectedError)
_UNCERTAIN_CODES = {"SendInFlight", "OutcomeUnknown", "Unavailable"}


class WhatsAppRefused(frappe.ValidationError):
	"""WhatsApp or admin answered and did not send. Nothing went out."""


class WhatsAppUnavailable(WhatsAppRefused):
	"""Admin refused before sending, for a reason the call cannot fix: the site's sign-in
	to admin, or a rate limit. Nothing was sent; it may work later."""


class WhatsAppOutcomeUnknown(frappe.ValidationError):
	"""The message may have gone out. The Desk dialog closes on it instead of offering Send
	again, because a second Send would be a new message with a new key."""


_MAX_PARAM_LEN = 1000
# A one-page PDF for test sends of templates with a document header.
SAMPLE_PDF = (
	b"%PDF-1.1\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
	b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
	b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n"
	b"trailer<</Root 1 0 R/Size 4>>\n%%EOF\n"
)


def send_document(
	doctype: str,
	name: str,
	*,
	template: str,
	language: str,
	to: str,
	params: list[str] | None = None,
	opt_in_confirmed: bool = False,
) -> dict:
	"""Send one of documents.DOCTYPES. Its PDF rides along when the template has a document header.

	The values come from the template's saved mapping and the document, never from the
	caller: `params`, when given, must match them, so a stale dialog is refused instead of
	sending text nobody checked. Opt-in belongs to the number messaged: it counts only when a
	Contact of the document or its customer holds that number and opted in. Any other number
	needs a manager's confirmation, and the message records that they gave it.
	"""
	check_access(doctype, name)
	doc = documents.load(doctype, name)
	tpl = _approved_template(template, language)
	values = _document_values(tpl, doc, params)
	number = _number(to)
	# Opt-in belongs to the number that gets the message: the Contact that holds it, the
	# document's own first, then the customer's. A number nobody holds has no opt-in.
	recipient = facts.contact_for(doc, to)
	no_opt_in = not recipient["opt_in"]
	if no_opt_in and not consent.can_override():
		frappe.throw(consent.refusal())
	if no_opt_in and not opt_in_confirmed:
		frappe.throw(_opt_in_message(recipient))
	# Made before the row is saved: a PDF that fails must not leave a message stuck as Queued.
	pdf = make_pdf(doctype, name) if _wants_pdf(tpl) else None
	message = _queue(
		template,
		language,
		number,
		reference=(doctype, name),
		contact=recipient["contact"],
		no_opt_in=no_opt_in,
	)
	return _deliver(message, values, pdf, f"{name}.pdf")


def send_test(*, template: str, language: str, params: list[str], to: str) -> dict:
	"""Send an approved template to any number, to see how it looks. A document header
	gets a one-page sample PDF instead of a real invoice."""
	tpl = _approved_template(template, language)
	values = _clean_params(params, _body_slots(tpl))
	pdf = SAMPLE_PDF if _wants_pdf(tpl) else None
	message = _queue(
		template,
		language,
		_number(to),
		reference=None,
		contact="",
		no_opt_in=False,
	)
	return _deliver(message, values, pdf, "sample.pdf")


def check_access(doctype: str, name: str) -> None:
	if doctype not in documents.DOCTYPES:
		frappe.throw(_("{0} cannot be sent on WhatsApp.").format(doctype))
	frappe.has_permission(doctype, "email", doc=name, throw=True)
	asked = {"Delivery Note": ["is_return"], "Payment Request": ["payment_request_type"]}.get(doctype, [])
	meta = frappe.get_meta(doctype)
	fields = ["docstatus", *(f for f in asked if meta.has_field(f))]
	row = frappe.db.get_value(doctype, name, fields, as_dict=True) or {}
	# A draft can still change after the customer has it, and a cancelled one is void.
	if row.get("docstatus") != 1:
		frappe.throw(_("Submit the {0} before you send it on WhatsApp.").format(_(doctype)))
	# Its template would tell the customer that goods are coming.
	if row.get("is_return"):
		frappe.throw(_("A returned delivery cannot be sent on WhatsApp."))
	# Money this company owes: the invoice templates would ask the supplier to pay.
	if row.get("payment_request_type") == "Outward":
		frappe.throw(_("A request to pay someone cannot be sent on WhatsApp."))


def _approved_template(template: str, language: str) -> dict:
	row = frappe.db.get_value(
		TEMPLATE_DT, f"{template}:{language}", ["status", "components", "fills", "use_for"], as_dict=True
	)
	if not row or row.status != "APPROVED":
		frappe.throw(_("That template is not approved by WhatsApp yet."))
	return {
		"components": json.loads(row.components or "[]"),
		"fills": mapping.stored_fills(row.fills),
		"use_for": row.use_for,
	}


def _document_values(tpl: dict, doc, params: list[str] | None) -> list[str]:
	"""The values the mapping gives this document. An unmapped template has no trusted
	values, so it cannot be sent to a customer until someone maps it."""
	if not mapping.fits(doc, tpl["use_for"]):
		frappe.throw(_("That template is not for a {0}.").format(_(documents.kind(doc))))
	if not mapping.is_ready(tpl["fills"], tpl["components"]):
		frappe.throw(_("Map this template's values in Jarvis Settings > WhatsApp before you send it."))
	filled = facts.values(doc, tpl["fills"])
	blank = [_(mapping.FACTS[fact]) for fact, value in zip(tpl["fills"], filled, strict=True) if not value]
	if blank:
		frappe.throw(
			_("{0} has no value for: {1}. Use a template that does not need it.").format(
				doc.name, ", ".join(blank)
			)
		)
	values = _clean_params(filled, _body_slots(tpl))
	if params is not None and _clean_params(params, len(values)) != values:
		frappe.throw(_("The values for this template have changed. Close the dialog and open it again."))
	return values


def _opt_in_message(recipient: dict) -> str:
	if recipient["contact"]:
		return _("This contact has not opted in to WhatsApp messages. Confirm to send anyway.")
	return _("No contact who opted in to WhatsApp holds this number. Confirm to send anyway.")


def _body_slots(tpl: dict) -> int:
	return mapping.slot_count(mapping.body_text(tpl["components"]))


def _wants_pdf(tpl: dict) -> bool:
	return any(c.get("type") == "HEADER" and c.get("format") == "DOCUMENT" for c in tpl["components"])


def _clean_params(params: list[str], slots: int) -> list[str]:
	if len(params) != slots:
		frappe.throw(_("This template needs {0} values.").format(slots))
	# WhatsApp rejects line breaks, tabs and long runs of spaces inside a value.
	cleaned = [re.sub(r"\s+", " ", str(p)).strip()[:_MAX_PARAM_LEN] for p in params]
	if not all(cleaned):
		frappe.throw(_("Every template value must be filled in."))
	return cleaned


def make_pdf(doctype: str, name: str) -> bytes:
	"""A PDF that fails is a refusal: nothing went out, so nobody is told to check first."""
	try:
		return frappe.get_print(doctype, name, as_pdf=True)
	except frappe.ValidationError:
		raise
	except Exception:
		_log("whatsapp send: PDF failed", "(none)", f"{doctype} {name}")
		frappe.throw(_("The PDF could not be made, so nothing was sent."), exc=WhatsAppRefused)


def _queue(template, language, number, *, reference, contact, no_opt_in) -> str:
	doctype, name = reference or (None, None)
	doc = frappe.get_doc(
		{
			"doctype": MESSAGE_DT,
			"idempotency_key": frappe.generate_hash(length=24),
			"status": "Queued",
			"to_number": number,
			"template": template,
			"language": language,
			"reference_doctype": doctype,
			"reference_name": name,
			"contact": contact or None,
			"sent_by": frappe.session.user,
			"opt_in_override": 1 if no_opt_in else 0,
		}
	)
	# This row is a log. It must still save if the invoice is deleted a moment later.
	doc.flags.ignore_links = True
	with committed():  # the attempt must be on record before admin is called
		doc.insert(ignore_permissions=True)
	return doc.name


def _deliver(message: str, values: list[str], pdf: bytes | None, filename: str) -> dict:
	row = frappe.db.get_value(MESSAGE_DT, message, ["template", "language"], as_dict=True)
	body = {
		"template": row.template,
		"language": row.language,
		"components": json.dumps(_components(values)),
	}
	if pdf:
		body.update(document_b64=_b64(pdf), document_filename=filename)
	return _send(message, client.send_template, **body)


def _send(message: str, call, **body) -> dict:
	"""``call`` is the admin method for the saved row ``message``. Never called twice for one row."""
	row = frappe.db.get_value(MESSAGE_DT, message, ["idempotency_key", "to_number"], as_dict=True)
	try:
		reply = call(idempotency_key=row.idempotency_key, to=row.to_number, **body)
	except AdminValidationError as exc:
		return _after_refusal(message, exc)
	except _NOT_SENT as exc:
		return _after_refusal(message, exc)
	except Exception:
		# No answer: the message may have gone out. Leave it Queued.
		_log("whatsapp send: no answer from admin", message)
		frappe.throw(
			_("WhatsApp did not confirm the message. Check its status before sending it again."),
			exc=WhatsAppOutcomeUnknown,
		)
	wamid = (reply or {}).get("wamid")
	if not wamid:
		# Admin said it was sent but gave no id: the message stays Queued, as for no answer.
		_log("whatsapp send: answer without a wamid", message, f"reply: {reply!r}"[:500])
		frappe.throw(
			_("WhatsApp did not confirm the message. Check its status before sending it again."),
			exc=WhatsAppOutcomeUnknown,
		)
	try:
		with committed():  # Meta accepted it: keep Sent even if a later step fails
			mark_sent(message, wamid)
	except Exception:
		# The message is out but not on record. The dialog must not offer Send again; the
		# recheck reads the key's result from admin and settles the row.
		_log("whatsapp send: sent but not recorded", message, f"wamid: {wamid}")
		frappe.throw(
			_("WhatsApp sent the message, but Jarvis could not record it. Do not send it again."),
			exc=WhatsAppOutcomeUnknown,
		)
	# The message is out. Nothing after this may fail the request, or the dialog would
	# offer Send again and the customer would get it twice.
	try:
		sync.apply_orphan(wamid)
	except Exception:
		_log("whatsapp send: early status not applied", message, f"wamid: {wamid}")
	return {"message": message, "wamid": wamid}


def _after_refusal(message: str, exc: Exception) -> dict:
	code = getattr(exc, "code", "")
	# Admin's text can quote Meta, and Desk shows a throw as HTML.
	text = escape_html(str(exc))
	if code in _UNCERTAIN_CODES:
		frappe.throw(text, exc=WhatsAppOutcomeUnknown)
	with committed():  # keep Failed: the throw below rolls back
		frappe.db.set_value(
			MESSAGE_DT, message, {"status": "Failed", "error_code": code, "error_message": str(exc)[:300]}
		)
	unavailable = isinstance(exc, (AdminAuthError, AdminRateLimitedError))
	frappe.throw(text, exc=WhatsAppUnavailable if unavailable else WhatsAppRefused)


def mark_sent(message: str, wamid: str) -> None:
	frappe.db.set_value(MESSAGE_DT, message, {"status": "Sent", "wamid": wamid})


def _components(values: list[str]) -> list[dict]:
	"""Meta refuses a body component with no parameters, so a template without variables
	sends none."""
	return [{"type": "body", "parameters": [{"type": "text", "text": v} for v in values]}] if values else []


def _log(title: str, message: str, detail: str = "") -> None:
	"""An Error Log that survives the throw that follows it (the throw rolls back). Only
	the log is pending here: the message row was committed before. It never raises: it
	runs when the message may be out, where a crash would read as "not sent"."""
	trace = frappe.get_traceback() if sys.exc_info()[0] else ""
	parts = [f"Jarvis WhatsApp Message {message}", detail, trace]
	with contextlib.suppress(Exception), committed():
		frappe.log_error(title=title, message="\n".join(part for part in parts if part))


def _number(raw: str) -> str:
	return to_whatsapp_number(raw, frappe.db.get_single_value(SETTINGS_DT, "default_country_code") or "")


def _b64(content: bytes) -> str:
	return base64.b64encode(content).decode("ascii")
