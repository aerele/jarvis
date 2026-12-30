"""Who may message a number that has not opted in, and who may record an opt-in.

Meta lowers the rating of a business number when people complain, so both are for managers.
Anyone may take an opt-in back.
"""

import frappe
from frappe import _

from jarvis.whatsapp import install, numbers

SETTINGS_DT = "Jarvis WhatsApp Settings"
# Used while the "Opt-in Override Roles" table is empty.
DEFAULT_ROLES = ("System Manager", "Accounts Manager", "Sales Manager", "Purchase Manager")


def can_override() -> bool:
	"""Asked of the session user. A card runs as the person who asked for it, and nobody else
	can confirm a chat's card, so at Confirm this is still the person who clicks."""
	return bool(_roles().intersection(frappe.get_roles()))


def refusal() -> str:
	return _(
		"This number has no WhatsApp opt-in. Ask a manager to send it, or to record the opt-in on the Contact."
	)


def guard_contact(doc, method=None) -> None:
	"""Contact validate. A rule here and not permlevel 1 on the field: sends read the opt-in
	as the user, who would then see every contact as not opted in."""
	if not doc.get(install.FIELD) or doc.flags.ignore_permissions:
		return
	if can_override():
		return
	before = doc.get_doc_before_save()
	if not (before and before.get(install.FIELD)):
		frappe.throw(_("Only a manager can record a WhatsApp opt-in on a Contact."), frappe.PermissionError)
	if _numbers(doc) - _numbers(before):
		# The opt-in covers every number of the Contact, and nobody agreed for the new one.
		doc.set(install.FIELD, 0)
		frappe.msgprint(
			_("The number changed, so the WhatsApp opt-in was removed. Ask a manager to record it again."),
			title=_("WhatsApp"),
		)


def _numbers(contact) -> set[str]:
	"""Compared as WhatsApp numbers: new spaces or a country code do not make a new number."""
	code = frappe.db.get_single_value(SETTINGS_DT, "default_country_code") or ""
	raw = [contact.get("mobile_no"), contact.get("phone"), *(r.phone for r in contact.get("phone_nos") or [])]
	return {_normalised(n, code) for n in raw if n}


def _normalised(number: str, code: str) -> str:
	try:
		return numbers.to_whatsapp_number(number, code)
	except numbers.BadNumber:
		return number.strip()


def _roles() -> set[str]:
	rows = frappe.get_cached_doc(SETTINGS_DT).get("opt_in_override_roles") or []
	return {row.role for row in rows} or set(DEFAULT_ROLES)
