"""Read and save the current user's Payment Calendar v2 preferences."""

import json

import frappe

from jarvis.chat import txn
from jarvis.payment_calendar import permissions, preferences
from jarvis.payment_calendar.v2.args import validate
from jarvis.payment_calendar.v2.errors import InvalidRequest

_LEGACY_FIELDS = {"company", "accounts"}
_STORED_FIELDS = {"company", "basis", "amountBasis", "currency", "accounts"}


def normalize(value) -> dict | None:
	"""Normalize v2 selections with defaults for older settings."""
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
	# The access checks leave cache callbacks pending, so a replay is refused (#3324). With no write of this
	# request to lose, end the transaction: the callbacks run, and the two reads below see the present. This
	# also releases the savepoint of `api_v2`, so its error path then rolls back the whole transaction.
	if frappe.db.transaction_writes == 0:
		txn.fresh_snapshot(owned=True)
	name = get_or_create_user_settings(frappe.session.user).name
	# Read the current row under the lock before carrying over the legacy accounts.
	doc = txn.replay_on_conflict(
		lambda: frappe.get_doc(preferences.DOCTYPE, name, for_update=True),
		label="payment_calendar.v2.save_preferences",
		# Eight covers a few concurrent saves to this user's row (tabs or quick clicks) and caps replays.
		attempts=8,
	)
	value["accounts"] = legacy_accounts(doc.get(preferences.FIELD), value["company"])
	doc.set(preferences.FIELD, json.dumps(value, separators=(",", ":")))
	doc.save()
	return _wire(value)


def legacy_accounts(value, company) -> list[str]:
	"""Keep the stored v1 accounts for the selected company."""
	try:
		stored = decode(value)
	except frappe.ValidationError:
		return []
	accounts = stored.get("accounts") if stored and stored.get("company") == company else None
	if isinstance(accounts, list) and len(accounts) <= 50 and all(isinstance(item, str) for item in accounts):
		return accounts
	return []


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
