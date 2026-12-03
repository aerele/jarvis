"""Repair legacy chat File owners during migrate."""

import traceback
from contextlib import suppress

import frappe


def execute():
	try:
		if frappe.conf.get("jarvis_hold_chat_file_owner_fix"):
			print("Chat file owner fix: held")
			return
		from jarvis.chat.file_owner_fix import apply

		report = apply(budget_s=240)
		print(f"Chat file owner fix: {report}")
		if report["stopped"] == "done":
			return
	except Exception:
		message = traceback.format_exc()
		with suppress(Exception):
			frappe.db.rollback()
		with suppress(Exception):
			frappe.log_error(title="Chat file owner fix: patch failed", message=message)
			frappe.db.commit()
		with suppress(Exception):
			print(message)
	with suppress(Exception):
		print("Chat file owner fix: INCOMPLETE — the hourly sweep continues; see status()")
