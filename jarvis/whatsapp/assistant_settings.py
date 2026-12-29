"""The assistant's name and how long messages are kept: checked the same in Desk and in Jarvis."""

import unicodedata

import frappe
from frappe import _
from frappe.utils import cint

SETTINGS_DT = "Jarvis WhatsApp Settings"
DEFAULT_RETENTION_DAYS = 90
MAX_RETENTION_DAYS = 3650
MIN_NAME, MAX_NAME = 2, 40
MAX_ALIASES = 10
# Joiners shape letters in several Indian and Arabic scripts.
_NAME_EXTRA = " -'.\u200c\u200d"


def clean(enabled, name, aliases, retention_days) -> dict:
	"""The four settings as stored, or a throw that says what to change."""
	name = _clean_name(name)
	if cint(enabled) and not name:
		frappe.throw(_("Give the assistant a name before you turn it on."))
	return {
		"assistant_enabled": 1 if cint(enabled) else 0,
		"assistant_name": name,
		"assistant_aliases": "\n".join(_clean_aliases(aliases, name)),
		"message_retention_days": _clean_days(retention_days),
	}


def name_clashes(name: str, aliases: str) -> list[dict]:
	"""Names that are also a customer's or a colleague's first name. A message about that
	person would call the assistant."""
	clashes = []
	for word in [name, *(aliases or "").splitlines()]:
		if not word:
			continue
		if _is_first_name("Customer", "customer_name", word):
			clashes.append({"name": word, "with": "Customer"})
		if _is_first_name("User", "first_name", word):
			clashes.append({"name": word, "with": "User"})
	return clashes


def retention_days() -> int:
	# A site that had these settings before this field existed has no value: never read it as 0.
	return cint(frappe.db.get_single_value(SETTINGS_DT, "message_retention_days")) or DEFAULT_RETENTION_DAYS


def _clean_name(raw) -> str:
	name = " ".join(unicodedata.normalize("NFC", str(raw or "")).split())
	if not name:
		return ""
	if not MIN_NAME <= len(name) <= MAX_NAME:
		frappe.throw(_("A name must have {0} to {1} characters.").format(MIN_NAME, MAX_NAME))
	# Marks (M) are the vowel signs of Tamil, Hindi and others, which str.isalpha() refuses.
	if unicodedata.category(name[0])[0] != "L" or not all(
		unicodedata.category(ch)[0] in "LM" or ch.isdecimal() or ch in _NAME_EXTRA for ch in name
	):
		frappe.throw(_("A name must start with a letter and use only letters, digits and spaces."))
	return name


def _clean_aliases(raw, name: str) -> list[str]:
	aliases = {}
	for line in str(raw or "").splitlines():
		alias = _clean_name(line)
		if alias and alias.casefold() != name.casefold():
			aliases.setdefault(alias.casefold(), alias)
	if len(aliases) > MAX_ALIASES:
		frappe.throw(_("Use at most {0} other names.").format(MAX_ALIASES))
	return list(aliases.values())


def _clean_days(raw) -> int:
	days = cint(raw) or DEFAULT_RETENTION_DAYS
	if not 1 <= days <= MAX_RETENTION_DAYS:
		frappe.throw(_("Keep messages for 1 to {0} days.").format(MAX_RETENTION_DAYS))
	return days


def _is_first_name(doctype: str, field: str, word: str) -> bool:
	if not frappe.db.table_exists(doctype):
		return False  # a site without ERPNext has no Customer
	table = frappe.qb.DocType(doctype)
	rows = (
		frappe.qb.from_(table)
		.select(table[field])
		.where((table[field] == word) | table[field].like(f"{word} %"))
		.limit(50)
	).run()
	# The database compares loosely (accents, some vowel signs), so check again here.
	first = word.casefold()
	return any(f"{value} ".casefold().startswith(f"{first} ") for (value,) in rows)
