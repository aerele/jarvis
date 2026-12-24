"""What the board's own code calls when an item changes. Imports only ``frappe``,
so any module can use it without an import cycle. Nothing here ever raises: a
notice must never fail an approval."""

from __future__ import annotations

from contextlib import contextmanager

import frappe
from frappe.utils import cint

AR = "Jarvis Approval Request"
PA = "Jarvis Pending Action"
_SYNC = "jarvis.notifications.sync.sync"
_HOLD = "jarvis_notice_hold"


def enabled() -> bool:
	return bool(cint(frappe.conf.get("jarvis_approval_notices_enabled")))


def log(title: str) -> None:
	try:
		frappe.log_error(title=title, message=frappe.get_traceback())
	except Exception:
		pass


def enqueue_after_commit(method: str, **kwargs) -> None:
	"""Queue ``method`` once the caller's writes are committed. An error escaping an
	after-commit callback escapes ``commit()`` itself on v15, so none may."""

	def queue():
		try:
			frappe.enqueue(method, queue="short", enqueue_after_commit=False, **kwargs)
		except Exception:
			log("jarvis.notifications.enqueue_failed")

	try:
		# With nothing uncommitted there may never be a next commit to wait for.
		if not frappe.db.transaction_writes:
			queue()
		else:
			frappe.db.after_commit.add(queue)
	except Exception:
		log("jarvis.notifications.request_failed")


def request_sync(doctype: str, name: str) -> None:
	if not enabled() or not name:
		return
	held = getattr(frappe.local, _HOLD, None)
	if held is not None:
		held[(doctype, name)] = None
		return
	enqueue_after_commit(_SYNC, item_doctype=doctype, item_name=name)


def approval_changed(name: str) -> None:
	request_sync(AR, name)


def action_changed(name: str) -> None:
	request_sync(PA, name)


@contextmanager
def hold():
	"""Make the requests raised inside only on exit: for a write that commits an item
	before it is in its final shape (a question committed, then linked to a sheet)."""
	if getattr(frappe.local, _HOLD, None) is not None:
		yield
		return
	items: dict = {}
	setattr(frappe.local, _HOLD, items)
	try:
		yield
	finally:
		setattr(frappe.local, _HOLD, None)
		for doctype, name in items:
			request_sync(doctype, name)
