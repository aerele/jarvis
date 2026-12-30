"""The Desk boot flag for WhatsApp.

Forms read it to decide whether to offer "Send on WhatsApp". It is one cached single
value, and an exception here would fail the whole Desk load, so this never raises.
"""

import frappe

KEY = "jarvis_whatsapp_connected"


def extend_bootinfo(bootinfo) -> None:
	try:
		if frappe.session.user != "Guest":
			bootinfo[KEY] = bool(
				frappe.db.get_single_value("Jarvis WhatsApp Settings", "connected", cache=True)
			)
	except Exception:
		bootinfo[KEY] = False
