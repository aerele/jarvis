"""Queue the legacy chat File owner repair after migrate commits the patch."""

from contextlib import suppress

import frappe

from jarvis.chat.file_owner_fix import PATCH_FAILED


def execute():
	if frappe.conf.get("jarvis_hold_chat_file_owner_fix"):
		return
	try:
		frappe.enqueue(
			"jarvis.chat.file_owner_fix.run_job",
			queue="long",
			enqueue_after_commit=True,
			job_id="jarvis_chat_file_owner_fix",
			deduplicate=True,
		)
	except Exception as error:
		message = f"{type(error).__name__}: {error}"
	else:
		return

	# Log outside the exception handler to omit the traceback and its context.
	# The hourly sweep still runs the repair if the queue is unavailable.
	with suppress(Exception):
		frappe.log_error(title=PATCH_FAILED, message=message)
