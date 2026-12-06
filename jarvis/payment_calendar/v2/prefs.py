"""Read and save the current user's Payment Calendar v2 preferences."""

import json

import frappe

from jarvis.payment_calendar import permissions, preferences
from jarvis.payment_calendar.v2.args import validate
from jarvis.payment_calendar.v2.errors import InvalidRequest

_LEGACY_FIELDS = {"company", "accounts"}
_STORED_FIELDS = {"company", "basis", "amountBasis", "currency"}


def normalize(value) -> dict | None:
	"""Return the canonical storage shape, with defaults for older settings."""
	value = decode(value)
	if value is None:
		return None
	if "company" not in value:
		raise frappe.ValidationError("Invalid Payment Calendar preferences.")
	if value.keys() == _LEGACY_FIELDS:
		value = {"company": value["company"], "basis": "due"}
	if "basis" not in value or value.keys() - _STORED_FIELDS:
		raise frappe.ValidationError("Invalid Payment Calendar preferences.")
	try:
		args = validate(
			"set_preferences",
			company=value["company"],
			view=value["basis"],
			amount_basis=value.get("amountBasis", "grand"),
			currency=value.get("currency", "company"),
		)
	except InvalidRequest:
		raise frappe.ValidationError("Invalid Payment Calendar preferences.") from None
	return {
		"company": args.company,
		"basis": args.view,
		"amountBasis": args.amount_basis,
		"currency": args.currency,
	}


def get() -> dict | None:
	raw = frappe.db.get_value(preferences.DOCTYPE, {"user": frappe.session.user}, preferences.FIELD)
	try:
		value = normalize(raw)
	except frappe.ValidationError:
		return None
	if value is None:
		return None
	try:
		permissions.require_company(value["company"])
	except (frappe.PermissionError, frappe.DoesNotExistError):
		value["company"] = None
	return _wire(value)


def save(company, view, amount_basis, currency) -> dict:
	from jarvis.chat.usage import get_or_create_user_settings

	permissions.require_company(company)
	value = normalize({"company": company, "basis": view, "amountBasis": amount_basis, "currency": currency})
	doc = get_or_create_user_settings(frappe.session.user)
	doc.set(preferences.FIELD, json.dumps(value, separators=(",", ":")))
	doc.save()
	return _wire(value)


def decode(value):
	"""Decode a bounded JSON value before dispatching to the legacy or v2 validator."""
	if value in (None, ""):
		return None
	if isinstance(value, str):
		if len(value) > 8192:
			raise frappe.ValidationError("Invalid Payment Calendar preferences.")
		try:
			value = json.loads(value)
		except (ValueError, RecursionError):
			raise frappe.ValidationError("Invalid Payment Calendar preferences.") from None
	if value is not None and not isinstance(value, dict):
		raise frappe.ValidationError("Invalid Payment Calendar preferences.")
	return value


def _wire(value):
	return {
		"company": value["company"],
		"view": value["basis"],
		"amount_basis": value["amountBasis"],
		"currency": value["currency"],
	}
