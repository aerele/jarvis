"""Send an invoice or payment request to a customer as an approved template.

The message row is saved BEFORE admin is called, so a crash or timeout never loses
track of an attempt. A send whose answer never came back stays Queued: it may have
gone out, and sending it again could message the customer twice.
"""

import base64
import json
import re

import frappe
from frappe import _

from jarvis.exceptions import (
	AdminAuthError,
	AdminRateLimitedError,
	AdminRejectedError,
	AdminValidationError,
)
from jarvis.whatsapp import client, install, sync
from jarvis.whatsapp.facts import DOCTYPES
from jarvis.whatsapp.numbers import to_whatsapp_number

MESSAGE_DT = "Jarvis WhatsApp Message"
TEMPLATE_DT = "Jarvis WhatsApp Template"
SETTINGS_DT = "Jarvis WhatsApp Settings"
# Admin answered and did not send: safe to mark Failed. Anything else may have gone out.
_NOT_SENT = (AdminAuthError, AdminRateLimitedError, AdminRejectedError)
_UNCERTAIN_CODES = {"SendInFlight", "OutcomeUnknown", "Unavailable"}
_PLACEHOLDER = re.compile(r"\{\{(\d+)\}\}")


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
	params: list[str],
	to: str,
	contact: str = "",
	opt_in_confirmed: bool = False,
) -> dict:
	"""Send an invoice or payment request. Its PDF rides along when the template has a document header."""
	check_access(doctype, name)
	tpl = _approved_template(template, language)
	values = _clean_params(params, _body_slots(tpl))
	number = _number(to)
	no_opt_in = bool(contact) and not (
		install.has_opt_in_field() and frappe.db.get_value("Contact", contact, install.FIELD)
	)
	if no_opt_in and not opt_in_confirmed:
		frappe.throw(_("This contact has not opted in to WhatsApp messages. Confirm to send anyway."))
	# Made before the row is saved: a PDF that fails must not leave a message stuck as Queued.
	pdf = frappe.get_print(doctype, name, as_pdf=True) if _wants_pdf(tpl) else None
	message = _queue(template, language, number, reference=(doctype, name), contact=contact, no_opt_in=no_opt_in)
	return _deliver(message, values, pdf, f"{name}.pdf")


def send_test(*, template: str, language: str, params: list[str], to: str) -> dict:
	"""Send an approved template to any number, to see how it looks. A document header
	gets a one-page sample PDF instead of a real invoice."""
	tpl = _approved_template(template, language)
	values = _clean_params(params, _body_slots(tpl))
	message = _queue(template, language, _number(to), reference=None, contact="", no_opt_in=False)
	return _deliver(message, values, SAMPLE_PDF if _wants_pdf(tpl) else None, "sample.pdf")


def check_access(doctype: str, name: str) -> None:
	if doctype not in DOCTYPES:
		frappe.throw(_("{0} cannot be sent on WhatsApp.").format(doctype))
	frappe.has_permission(doctype, "email", doc=name, throw=True)


def _approved_template(template: str, language: str) -> dict:
	row = frappe.db.get_value(
		TEMPLATE_DT, f"{template}:{language}", ["status", "components"], as_dict=True
	)
	if not row or row.status != "APPROVED":
		frappe.throw(_("That template is not approved by WhatsApp yet."))
	return {"components": json.loads(row.components or "[]")}


def _body_slots(tpl: dict) -> int:
	body = next((c for c in tpl["components"] if c.get("type") == "BODY"), {})
	return len(set(_PLACEHOLDER.findall(body.get("text", ""))))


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
	doc.insert(ignore_permissions=True)
	frappe.db.commit()  # the attempt must be on record before admin is called
	return doc.name


def _deliver(message: str, values: list[str], pdf: bytes | None, filename: str) -> dict:
	row = frappe.db.get_value(
		MESSAGE_DT, message, ["idempotency_key", "to_number", "template", "language"], as_dict=True
	)
	body = {
		"idempotency_key": row.idempotency_key,
		"to": row.to_number,
		"template": row.template,
		"language": row.language,
		"components": json.dumps(
			[{"type": "body", "parameters": [{"type": "text", "text": v} for v in values]}]
		),
	}
	if pdf:
		body.update(document_b64=_b64(pdf), document_filename=filename)
	try:
		reply = client.send_template(**body)
	except AdminValidationError as exc:
		return _after_refusal(message, exc)
	except _NOT_SENT as exc:
		return _after_refusal(message, exc)
	except Exception:
		# No answer: the message may have gone out. Leave it Queued.
		frappe.log_error(title="whatsapp send: no answer from admin")
		frappe.throw(
			_("WhatsApp did not confirm the message. Check its status before sending it again."),
			exc=WhatsAppOutcomeUnknown,
		)
	frappe.db.set_value(MESSAGE_DT, message, {"status": "Sent", "wamid": reply["wamid"]})
	frappe.db.commit()
	sync.apply_orphan(reply["wamid"])
	return {"message": message, "wamid": reply["wamid"]}


def _after_refusal(message: str, exc: Exception) -> dict:
	code = getattr(exc, "code", "")
	if code in _UNCERTAIN_CODES:
		frappe.throw(str(exc), exc=WhatsAppOutcomeUnknown)
	frappe.db.set_value(MESSAGE_DT, message, {"status": "Failed", "error_code": code, "error_message": str(exc)[:300]})
	frappe.db.commit()
	frappe.throw(str(exc))


def _number(raw: str) -> str:
	return to_whatsapp_number(raw, frappe.db.get_single_value(SETTINGS_DT, "default_country_code") or "")


def _b64(content: bytes) -> str:
	return base64.b64encode(content).decode("ascii")
