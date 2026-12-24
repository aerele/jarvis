"""Make an item's notices equal to who can answer it right now.

One idempotent job for every change (created, tagged, answered, deleted, role
lost): it re-reads the item, adds what is missing and removes the rest. It never
locks the item, and nothing here may fail the approval that asked for it."""

from __future__ import annotations

import frappe

from jarvis.notifications import channels, sources
from jarvis.notifications.trigger import enabled
from jarvis.notifications.trigger import log as _log


def _commit() -> None:
	"""Each person's notice is saved on its own. Without it, the rollback after the next
	person's failure would undo it, and its live event would announce a missing row."""
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- one person's notice, durable before its event


def _for_one_user(action, user: str, doctype: str, name: str, *args) -> None:
	"""One person's failure must not stop the others."""
	try:
		action(user, doctype, name, *args)
	except Exception:
		frappe.db.rollback()
		_log("jarvis.notifications.user_failed", f"{doctype} {name} {user}")


def _close(user: str, doctype: str, name: str) -> None:
	was_unread = channels.remove_bell(user, doctype, name)
	_commit()
	channels.close_in_app(user, doctype, name, was_unread=was_unread)


def _notify(user: str, doctype: str, name: str, source, doc, toast: bool) -> None:
	title, link = source.title(doc), source.link(doc, user)
	if not channels.add_bell(user, doctype, name, title, link):
		return
	_commit()
	toast = toast and not source.already_popped(doc, user)
	channels.show_in_app(user, doctype, name, title, link, toast=toast)


def _read(doctype: str, name: str) -> tuple | None:
	"""``(source, doc, is_open)``. None when the read broke: that says nothing about the
	item, so its notices must stay as they are."""
	try:
		source, doc = sources.resolve(doctype, name) or (None, None)
		return source, doc, bool(source) and source.is_open(doc)
	except Exception:
		_log("jarvis.notifications.open_check_failed", f"{doctype} {name}")
		return None


def sync(item_doctype: str, item_name: str, toast: bool = True) -> None:
	if not enabled():
		return
	read = _read(item_doctype, item_name)
	if not read:
		return
	source, doc, is_open = read

	recipients, unsure = set(), set()
	for user in sources.candidates(source, doc) if is_open else ():
		try:
			if sources.may_answer(source, doc, user) and channels.wants(user, source.group(doc, user)):
				recipients.add(user)
		except Exception:
			# A check that broke says nothing; leave this person's notice as it is.
			unsure.add(user)
			_log("jarvis.notifications.access_check_failed", f"{item_doctype} {item_name} {user}")

	have = channels.notified_users(item_doctype, item_name)
	for user in sorted(have - recipients - unsure):
		_for_one_user(_close, user, item_doctype, item_name)

	if not is_open or not source.is_due(doc):
		return
	for user in sorted(recipients - have):
		_for_one_user(_notify, user, item_doctype, item_name, source, doc, toast)

	# Answered while we were writing: the job that answer queued may have run first. The
	# commit ends our snapshot, or the read below would still see the item as waiting.
	_commit()
	read = _read(item_doctype, item_name)
	if read and not read[2]:
		for user in sorted(channels.notified_users(item_doctype, item_name)):
			_for_one_user(_close, user, item_doctype, item_name)
