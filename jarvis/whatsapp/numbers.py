"""Turn what a user typed into the digits WhatsApp wants (country code, no plus sign)."""

import re

import frappe

_MIN_DIGITS, _MAX_DIGITS = 8, 15


class BadNumber(frappe.ValidationError):
	pass


def to_whatsapp_number(raw: str, default_country_code: str = "") -> str:
	"""`+91 99999-00000` -> `919999900000`. A number with no country code needs the
	site's default; without one it is refused rather than guessed."""
	text = str(raw or "").strip()
	digits = re.sub(r"[^0-9]", "", text)  # ASCII only: \D keeps digits such as "٩"
	if text.startswith("+"):
		pass
	elif digits.startswith("00"):
		digits = digits[2:]
	elif default_country_code:
		digits = default_country_code + digits.lstrip("0")
	else:
		raise BadNumber("Write the number with its country code, for example +91 99999 00000.")
	if not _MIN_DIGITS <= len(digits) <= _MAX_DIGITS:
		raise BadNumber("That does not look like a phone number.")
	return digits
