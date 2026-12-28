"""The safety net, every five minutes: closes notices a missed change left behind,
raises the ones an item never got, and gives an old chat card its bell. It shows
no pop-up."""

from __future__ import annotations

import frappe
from frappe.utils import now_datetime

from jarvis.notifications import channels, sync, trigger

# Items created before the first enabled run are never raised by the sweep.
SINCE = "jarvis_approval_notices_since"
BATCH = 200


def run() -> None:
	if not trigger.enabled():
		# Switched off again: a later switch-on starts from that day.
		if frappe.db.get_default(SINCE):
			frappe.defaults.clear_default(key=SINCE, parent="__default")
		return
	since = frappe.db.get_default(SINCE)
	if not since:
		since = str(now_datetime())
		frappe.db.set_default(SINCE, since)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- a failed item rolls back; the cutoff must stay
	notified = channels.notified_items()
	for key, items in (("notified", notified), ("waiting", _open_items(since) - notified)):
		for doctype, name in _window(items, key):
			_sync_one(doctype, name)


def resync_user(user: str) -> None:
	for doctype, name in sorted(channels.items_of(user)):
		_sync_one(doctype, name)


def _sync_one(doctype: str, name: str) -> None:
	try:
		sync.sync(doctype, name, toast=False)
	except Exception:
		frappe.db.rollback()
		trigger.log("jarvis.notifications.sweep_failed", f"{doctype} {name}")


def _open_items(since: str) -> set[tuple[str, str]]:
	"""A superset: ``sync`` decides what is really waiting."""
	from jarvis.chat.approvals_api import FILE_BOX_WIKI_SOURCE

	def names(doctype, **filters):
		filters["creation"] = [">=", since]
		# Skips permissions: a system job, and ``sync`` checks each person's access.
		return {(doctype, n) for n in frappe.get_all(doctype, filters=filters, pluck="name")}

	return (
		names(trigger.PA, status=["in", ["Pending", "Executing"]])
		| names(trigger.AR, status="Pending")
		| names(trigger.AR, source=FILE_BOX_WIKI_SOURCE, status="Approved", apply_status=["!=", "Applied"])
	)


def _window(items: set, key: str) -> list:
	"""At most ``BATCH``, carrying on where the last run stopped, so none is starved."""
	ordered = sorted(items)
	cache_key = f"jarvis_approval_notices_cursor:{key}"
	last = tuple(frappe.cache.get_value(cache_key) or ())
	chosen = [item for item in ordered if item > last][:BATCH] or ordered[:BATCH]
	frappe.cache.set_value(cache_key, list(chosen[-1]) if chosen else [])
	return chosen
