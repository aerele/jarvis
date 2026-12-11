"""Whitelisted calls behind the /jarvis WhatsApp pane and the Desk "Send on WhatsApp" button."""

import json

import frappe
from frappe.utils import cint

from jarvis.whatsapp import client, facts, presets, send, sync

SETTINGS_DT = "Jarvis WhatsApp Settings"
MESSAGE_DT = "Jarvis WhatsApp Message"
TEMPLATE_DT = "Jarvis WhatsApp Template"
_SETUP_ROLES = ("System Manager", "Jarvis Admin")


@frappe.whitelist(methods=["POST"])
def get_status() -> dict:
	"""Status of the connected numbers from admin, and the templates this site knows.

	Templates come from the local copy, which Meta's approval events keep current.
	Meta itself is only asked when the user presses Refresh.
	"""
	frappe.only_for(_SETUP_ROLES)
	data = sync.refresh_status()
	return {
		**data,
		"templates": _templates(),
		"presets": presets.for_form(),
		"default_country_code": frappe.db.get_single_value(SETTINGS_DT, "default_country_code") or "",
		"last_error": _last_error(),
	}


@frappe.whitelist(methods=["POST"])
def refresh_templates() -> dict:
	frappe.only_for(_SETUP_ROLES)
	sync.refresh_templates()
	return {"templates": _templates()}


@frappe.whitelist(methods=["POST"])
def create_template(spec: str) -> dict:
	"""Submit a new template to Meta for review. Admin checks it against Meta's rules first."""
	frappe.only_for(_SETUP_ROLES)
	result = client.create_template(json.loads(spec))
	sync.refresh_templates()
	return {**result, "templates": _templates()}


@frappe.whitelist(methods=["POST"])
def send_test(template: str, language: str, params: str, to: str) -> dict:
	"""Send an approved template to a number, to see how it looks before using it with customers."""
	frappe.only_for(_SETUP_ROLES)
	return send.send_test(template=template, language=language, params=json.loads(params), to=to)


@frappe.whitelist(methods=["POST"])
def connect() -> dict:
	frappe.only_for(_SETUP_ROLES)
	return client.create_ticket()


@frappe.whitelist(methods=["POST"])
def retry_setup(phone_number_id: str) -> dict:
	frappe.only_for(_SETUP_ROLES)
	result = client.retry_setup(phone_number_id)
	sync.refresh_status()
	return result


@frappe.whitelist(methods=["POST"])
def disconnect(phone_number_id: str) -> dict:
	frappe.only_for(_SETUP_ROLES)
	result = client.disconnect(phone_number_id)
	sync.refresh_status()
	return result


@frappe.whitelist(methods=["POST"])
def set_default_country_code(code: str = "") -> dict:
	frappe.only_for(_SETUP_ROLES)
	digits = "".join(ch for ch in str(code) if ch.isdigit())[:4]
	frappe.db.set_single_value(SETTINGS_DT, "default_country_code", digits)
	return {"default_country_code": digits}


@frappe.whitelist(methods=["GET", "POST"])
def prepare_send(doctype: str, name: str) -> dict:
	"""Everything the Send dialog needs: who to message, which templates, suggested values."""
	send.check_access(doctype, name)
	doc = frappe.get_doc(doctype, name)
	approved = [t for t in _templates() if t["status"] == "APPROVED"]
	return {
		"connected": bool(frappe.db.get_single_value(SETTINGS_DT, "connected")),
		**facts.contact_for(doc),
		"templates": [{**t, "prefill": facts.prefill(doctype, name, t["name"])} for t in approved],
		"history": _history(doctype, name),
	}


@frappe.whitelist(methods=["POST"])
def send_document(
	doctype: str,
	name: str,
	template: str,
	language: str,
	params: str,
	to: str,
	contact: str = "",
	opt_in_confirmed: int = 0,
) -> dict:
	return send.send_document(
		doctype,
		name,
		template=template,
		language=language,
		params=json.loads(params),
		to=to,
		contact=contact,
		opt_in_confirmed=bool(cint(opt_in_confirmed)),
	)


def _templates() -> list[dict]:
	rows = frappe.get_all(
		TEMPLATE_DT,
		fields=["template_name as name", "language", "category", "status", "reason", "components"],
		order_by="template_name asc",
	)
	for row in rows:
		row["components"] = json.loads(row["components"] or "[]")
	return rows


def _history(doctype: str, name: str) -> list[dict]:
	return frappe.get_all(
		MESSAGE_DT,
		filters={"reference_doctype": doctype, "reference_name": name},
		fields=["name", "to_number", "template", "status", "status_at", "error_message", "creation"],
		order_by="creation desc",
		limit=10,
	)


def _last_error() -> str:
	return frappe.db.get_single_value(SETTINGS_DT, "last_error") or ""
