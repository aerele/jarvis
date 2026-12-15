"""Secrets that no caller may read through ``frappe.client.get_password``.

Frappe's generic reader hands any Password field to a System Manager. The private computer
keeps two secrets that only the server itself may use: each box's lease secret (``Jarvis
Computer Session.lease_secret``, it drives the box on its host) and the site's person salt
(``Jarvis Settings.computer_person_salt``, it keeps person ids opaque to admin and the hosts).
``hooks.override_whitelisted_methods`` sends the endpoint here: those two are refused for
every caller, everything else goes to Frappe's own method unchanged. The server reads them
with ``get_decrypted_password`` directly, never through this endpoint.
"""

from __future__ import annotations

import frappe

REFUSED = "This value cannot be read."

# (doctype, fieldname or None for every field), compared in lower case: the database matches
# names without regard to case.
_BLOCKED = (
	("jarvis computer session", None),
	("jarvis settings", "computer_person_salt"),
)


def blocked(doctype, fieldname) -> bool:
	"""``doctype`` / ``fieldname`` name one of the computer's secrets."""
	dt = str(doctype or "").strip().casefold()
	field = str(fieldname or "").strip().casefold()
	return any(dt == d and (f is None or field == f) for d, f in _BLOCKED)


@frappe.whitelist(methods=["POST"])
def get_password(doctype: str, name: str | int, fieldname: str):
	"""``frappe.client.get_password`` without the computer's secrets."""
	if blocked(doctype, fieldname):
		frappe.throw(REFUSED, frappe.PermissionError)
	from frappe.client import get_password as frappe_get_password

	return frappe_get_password(doctype, name, fieldname)
