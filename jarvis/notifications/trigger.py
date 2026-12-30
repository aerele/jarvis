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
_RESYNC_USER = "jarvis.notifications.sweep.resync_user"
_HOLD = "jarvis_notice_hold"


def enabled() -> bool:
	"""On, unless the site config sets ``jarvis_approval_notices_enabled`` to 0. Off means
	no approval bell at all: there is no older one to fall back to."""
	value = frappe.conf.get("jarvis_approval_notices_enabled")
	return value is None or bool(cint(value))


def log(title: str, detail: str = "") -> None:
	"""One Error Log an hour per ``title`` and ``detail`` (the item, the user): the sweep
	retries a broken item every five minutes."""
	try:
		key = f"jarvis_notice_error:{title}:{detail}"
		if frappe.cache.get_value(key, expires=True):
			return
		frappe.log_error(title=title, message=f"{detail}\n{frappe.get_traceback()}".strip())
		frappe.cache.set_value(key, 1, expires_in_sec=3600)
	except Exception:
		pass


def _job_id(method: str, kwargs: dict) -> str:
	"""One id per item, so a burst of saves queues one job. Frappe drops a repeat while
	the job runs too, but a running job may have read the item before this change: the
	repeat then takes the next id."""
	from frappe.utils.background_jobs import get_job_status

	job_id = "|".join([method, *(str(value) for value in kwargs.values())])
	for candidate in (job_id, f"{job_id}|2"):
		if get_job_status(candidate) != "started":
			return candidate
	return f"{job_id}|{frappe.generate_hash(length=10)}"


def enqueue_after_commit(method: str, **kwargs) -> None:
	"""Queue ``method`` once the caller's writes are committed. An error escaping an
	after-commit callback escapes ``commit()`` itself on v15, so none may."""

	def queue():
		try:
			frappe.enqueue(
				method,
				queue="short",
				enqueue_after_commit=False,
				job_id=_job_id(method, kwargs),
				deduplicate=True,
				**kwargs,
			)
		except Exception:
			log("jarvis.notifications.enqueue_failed", str(kwargs))

	try:
		# With nothing uncommitted there may never be a next commit to wait for.
		if not frappe.db.transaction_writes:
			queue()
		else:
			frappe.db.after_commit.add(queue)
	except Exception:
		log("jarvis.notifications.request_failed", str(kwargs))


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


def user_changed(user: str) -> None:
	"""``user`` may have lost access to an item, or switched a group off: check again
	the notices they have."""
	try:
		if not enabled():
			return
		from jarvis.notifications import channels

		if channels.items_of(user):
			enqueue_after_commit(_RESYNC_USER, user=user)
	except Exception:
		log("jarvis.notifications.user_change_failed", user)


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
