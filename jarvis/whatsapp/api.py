"""Whitelisted calls behind the /jarvis WhatsApp pane and the Desk "Send on WhatsApp" button."""

import json
from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import cint, escape_html, now_datetime

from jarvis.exceptions import (
	AdminAuthError,
	AdminRateLimitedError,
	AdminUnreachableError,
	AdminValidationError,
)
from jarvis.whatsapp import client, consent, documents, facts, mapping, presets, send, sync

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
	with _admin_errors():
		data = sync.refresh_status()
	return {
		**data,
		"templates": _templates(),
		"presets": presets.for_form(),
		"facts": [
			{
				"value": key,
				"label": label,
				"purposes": [p for p, known in mapping.FACTS_FOR.items() if key in known],
			}
			for key, label in mapping.FACTS.items()
		],
		"purposes": list(mapping.PURPOSES),
		"default_country_code": frappe.db.get_single_value(SETTINGS_DT, "default_country_code") or "",
		"country_codes": _country_codes(),
		"last_error": _last_error(),
	}


@frappe.whitelist(methods=["POST"])
def refresh_templates() -> dict:
	frappe.only_for(_SETUP_ROLES)
	with _admin_errors():
		sync.refresh_templates()
	return {"templates": _templates()}


@frappe.whitelist(methods=["POST"])
def create_template(spec: str) -> dict:
	"""Submit a new template to Meta for review. Admin checks it against Meta's rules first."""
	frappe.only_for(_SETUP_ROLES)
	with _admin_errors():
		result = client.create_template(_json(spec, dict, "spec"))
		sync.refresh_templates()
	return {**result, "templates": _templates()}


@frappe.whitelist(methods=["POST"])
def delete_template(template_key: str) -> dict:
	"""Delete one template from WhatsApp, then from this site's copy.

	Gone from Meta already counts as done, so a stale row can always be cleared.
	"""
	frappe.only_for(_SETUP_ROLES)
	row = frappe.db.get_value(TEMPLATE_DT, template_key, ["template_name", "language"], as_dict=True)
	if not row:
		frappe.throw(
			_("This template is no longer on this site. Refresh the list."), frappe.DoesNotExistError
		)
	with _admin_errors():
		client.delete_template(row.template_name, row.language)
	frappe.delete_doc(TEMPLATE_DT, template_key, force=True, ignore_permissions=True)
	return {"templates": _templates()}


@frappe.whitelist(methods=["POST"])
def set_template_mapping(template_key: str, use_for: str = "", fills: str = "[]") -> dict:
	"""Save which fact fills each {{n}} of a template, and which documents it is for."""
	frappe.only_for(_SETUP_ROLES)
	components = frappe.db.get_value(TEMPLATE_DT, template_key, "components")
	if components is None:
		frappe.throw(_("That template is not on this site. Refresh the templates."))
	chosen = mapping.stored_fills(fills)
	if use_for and use_for not in mapping.PURPOSES:
		frappe.throw(_("Choose what this template is for from the list."))
	known = mapping.FACTS_FOR[use_for or ""]
	if not mapping.is_ready(chosen, json.loads(components or "[]")) or not set(chosen) <= set(known):
		frappe.throw(_("Choose a value for every variable in the template."))
	frappe.db.set_value(TEMPLATE_DT, template_key, {"use_for": use_for, "fills": json.dumps(chosen)})
	return {"templates": _templates()}


@frappe.whitelist(methods=["POST"])
def send_test(template: str, language: str, params: str, to: str) -> dict:
	"""Send an approved template to a number, to see how it looks before using it with customers."""
	frappe.only_for(_SETUP_ROLES)
	with _admin_errors():
		return send.send_test(
			template=template, language=language, params=_json(params, list, "params"), to=to
		)


@frappe.whitelist(methods=["POST"])
def connect() -> dict:
	frappe.only_for(_SETUP_ROLES)
	with _admin_errors():
		ticket = client.create_ticket()
	# The number turns Active on Meta's side, maybe after this pane is closed: the status
	# cron watches for it (sync.refresh_status_if_due).
	frappe.db.set_single_value(SETTINGS_DT, "connect_pending_since", now_datetime())
	return ticket


@frappe.whitelist(methods=["POST"])
def retry_setup(phone_number_id: str) -> dict:
	frappe.only_for(_SETUP_ROLES)
	with _admin_errors():
		result = client.retry_setup(phone_number_id)
		sync.refresh_status()
	return result


@frappe.whitelist(methods=["POST"])
def disconnect(phone_number_id: str) -> dict:
	frappe.only_for(_SETUP_ROLES)
	with _admin_errors():
		result = client.disconnect(phone_number_id)
		sync.refresh_status()
	return result


@frappe.whitelist(methods=["POST"])
def set_default_country_code(code: str = "") -> dict:
	frappe.only_for(_SETUP_ROLES)
	digits = _ascii_digits(code)
	frappe.db.set_single_value(SETTINGS_DT, "default_country_code", digits)
	return {"default_country_code": digits}


@frappe.whitelist(methods=["POST"])
def prepare_send(doctype: str, name: str) -> dict:
	"""Everything the Send dialog needs: who to message, which templates, suggested values."""
	send.check_access(doctype, name)
	doc = documents.load(doctype, name)
	approved = [t for t in _templates() if t["status"] == "APPROVED" and mapping.fits(doc, t["use_for"])]
	suggested = mapping.suggest(doc, approved)
	approved.sort(key=lambda t: t["key"] != suggested)  # the suggestion first, then by name
	for t in approved:
		t["prefill"] = facts.values(doc, t["fills"]) if t["ready"] else []
	return {
		"connected": bool(frappe.db.get_single_value(SETTINGS_DT, "connected")),
		# The dialog compares numbers as the server does: national ones get this code.
		"default_country_code": frappe.db.get_single_value(SETTINGS_DT, "default_country_code") or "",
		**facts.contact_for(doc),
		"can_override": consent.can_override(),
		"templates": approved,
		"suggested": suggested,
		"kind": documents.kind(doc),
		"history": _history(doctype, name),
	}


@frappe.whitelist(methods=["POST"])
def send_document(
	doctype: str,
	name: str,
	template: str,
	language: str,
	to: str,
	params: str | None = None,
	opt_in_confirmed: int = 0,
) -> dict:
	"""`params`, when sent, must be the values the dialog showed: the server makes the real
	ones from the template's mapping, and refuses a dialog that has gone stale."""
	return send.send_document(
		doctype,
		name,
		template=template,
		language=language,
		to=to,
		params=_json(params, list, "params") if params else None,
		opt_in_confirmed=bool(cint(opt_in_confirmed)),
	)


def _templates() -> list[dict]:
	# get_all on purpose: the Send dialog lists templates for users who may send an invoice
	# (Sales User) but hold no role on this settings-only doctype.
	rows = frappe.get_all(
		TEMPLATE_DT,
		fields=[
			"template_key",
			"template_name",
			"language",
			"category",
			"status",
			"reason",
			"components",
			"use_for",
			"fills",
		],
		order_by="template_name asc",
	)
	for row in rows:
		# Renamed here, not with "as key" in fields: Frappe v15 does not quote the alias, and
		# key is a reserved word in MariaDB.
		row["key"] = row.pop("template_key")
		row["name"] = row.pop("template_name")
		row["components"] = json.loads(row["components"] or "[]")
		row["fills"] = mapping.stored_fills(row["fills"])
		row["ready"] = mapping.is_ready(row["fills"], row["components"])
	return rows


def _history(doctype: str, name: str) -> list[dict]:
	# get_all on purpose: the caller passed check_access for this document, and the message
	# log has no roles of its own for the users who send invoices.
	return frappe.get_all(
		MESSAGE_DT,
		# Only sends to the party: a PDF to oneself and the assistant's replies have no template.
		filters={"reference_doctype": doctype, "reference_name": name, "template": ("is", "set")},
		fields=["name", "to_number", "template", "status", "status_at", "error_message", "creation"],
		order_by="creation desc",
		limit=10,
	)


@contextmanager
def _admin_errors():
	"""Show admin's refusal to the user instead of a bare server error.

	Admin explains what to change, for example a template variable without an example.
	Those exceptions are not Frappe's own, so without this the pane gets a 500 and no text.
	"""
	try:
		yield
	except AdminValidationError as exc:
		# Admin's text can quote Meta, and Desk shows a throw as HTML.
		frappe.throw(escape_html(str(exc)), title=_("WhatsApp"))
	except AdminUnreachableError:
		frappe.throw(_("Could not reach the Jarvis server. Try again in a minute."), title=_("WhatsApp"))
	except AdminRateLimitedError:
		frappe.throw(_("Too many WhatsApp requests at once. Try again in a minute."), title=_("WhatsApp"))
	except AdminAuthError:
		frappe.throw(
			_("The Jarvis server refused this site. Check that your Jarvis plan is active, then try again."),
			title=_("WhatsApp"),
		)


def _country_codes() -> list[dict]:
	"""Countries with their dialing code, for the default country code dropdown.

	Several countries share a code (+1, +7), so the country name is the choice the user
	sees and the digits are what is stored.
	"""
	from frappe.geo.country_info import get_all

	rows = []
	for country, info in get_all().items():
		digits = _ascii_digits(info.get("isd"))
		if digits:
			rows.append({"country": country, "code": digits})
	return sorted(rows, key=lambda row: row["country"])


def _ascii_digits(value) -> str:
	"""The 0-9 digits of a dialling code, at most 4. str.isdigit() would also keep "٩"."""
	return "".join(ch for ch in str(value or "") if ch in "0123456789")[:4]


def _json(raw: str, kind: type, name: str):
	"""Parse a JSON form field. Bad input is the caller's mistake, not a server error."""
	try:
		value = json.loads(raw)
	except (TypeError, ValueError):
		value = None
	if not isinstance(value, kind):
		frappe.throw(_("{0} must be a JSON {1}.").format(name, "list" if kind is list else "object"))
	return value


def _last_error() -> str:
	return frappe.db.get_single_value(SETTINGS_DT, "last_error") or ""
