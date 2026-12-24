"""Make an item's notices equal to who can answer it right now.

One idempotent job for every change (created, tagged, answered, deleted, role
lost): it re-reads the item, adds what is missing and removes the rest. It never
locks the item, and nothing here may fail the approval that asked for it."""

from __future__ import annotations

import frappe

from jarvis.notifications import channels, sources
from jarvis.notifications.trigger import enabled, request_sync
from jarvis.notifications.trigger import log as _log

__all__ = ["enabled", "request_sync", "sync"]


def _commit() -> None:
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- one person's notice, durable before its event


def _for_one_user(action, *args) -> None:
	"""One person's failure must not stop the others."""
	try:
		action(*args)
	except Exception:
		frappe.db.rollback()
		_log("jarvis.notifications.user_failed")


def _close(user: str, doctype: str, name: str) -> None:
	channels.remove_bell(user, doctype, name)
	_commit()
	channels.close_in_app(user, doctype, name)


def _notify(user: str, doctype: str, name: str, source, doc, toast: bool) -> None:
	if not channels.wants(user, source.group(doc, user)):
		return
	title, link = source.title(doc), source.link(doc, user)
	if not channels.add_bell(user, doctype, name, title, link):
		return
	_commit()
	toast = toast and not source.already_popped(doc, user)
	channels.show_in_app(user, doctype, name, title, link, toast=toast)


def _is_open(doctype: str, name: str) -> bool:
	found = sources.resolve(doctype, name)
	return bool(found) and found[0].is_open(found[1])


def sync(item_doctype: str, item_name: str, toast: bool = True) -> None:
	if not enabled():
		return
	found = sources.resolve(item_doctype, item_name)
	source, doc = found if found else (None, None)
	is_open = bool(source) and source.is_open(doc)

	answerers, unsure = set(), set()
	for user in source.candidates(doc) if is_open else ():
		try:
			if sources.may_answer(source, doc, user):
				answerers.add(user)
		except Exception:
			# A check that broke says nothing; leave this person's notice as it is.
			unsure.add(user)
			_log("jarvis.notifications.access_check_failed")

	have = channels.notified_users(item_doctype, item_name)
	for user in sorted(have - answerers - unsure):
		_for_one_user(_close, user, item_doctype, item_name)

	if not is_open or not source.is_due(doc):
		return
	for user in sorted(answerers - have):
		_for_one_user(_notify, user, item_doctype, item_name, source, doc, toast)

	# Answered while we were writing: the job that answer queued may have run first.
	_commit()
	if not _is_open(item_doctype, item_name):
		for user in sorted(channels.notified_users(item_doctype, item_name)):
			_for_one_user(_close, user, item_doctype, item_name)
