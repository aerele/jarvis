"""Make an item's notices equal to who can answer it right now.

One idempotent job for every change (created, tagged, answered, deleted, role
lost): it re-reads the item, adds what is missing and removes the rest. It never
locks the item, and nothing here may fail the approval that asked for it."""

from __future__ import annotations

import frappe
from frappe.utils import cint

from jarvis.notifications import channels, sources

_JOB = "jarvis.notifications.sync.sync"


def enabled() -> bool:
	return bool(cint(frappe.conf.get("jarvis_approval_notices_enabled")))


def _log(title: str) -> None:
	try:
		frappe.log_error(title=title, message=frappe.get_traceback())
	except Exception:
		pass


def request_sync(doctype: str, name: str) -> None:
	"""Queue the job once the caller's writes are committed. Never raises: an error
	escaping an after-commit callback escapes ``commit()`` itself on v15."""

	def queue():
		try:
			frappe.enqueue(
				_JOB, queue="short", enqueue_after_commit=False, item_doctype=doctype, item_name=name
			)
		except Exception:
			_log("jarvis.notifications.enqueue_failed")

	try:
		if not enabled() or not name:
			return
		# With nothing uncommitted there may never be a next commit to wait for.
		if not frappe.db.transaction_writes:
			queue()
		else:
			frappe.db.after_commit.add(queue)
	except Exception:
		_log("jarvis.notifications.request_failed")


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


def _notify(user: str, doctype: str, name: str, source, doc) -> None:
	if not channels.wants(user, source.group(doc, user)):
		return
	title, link = source.title(doc), source.link(doc, user)
	if not channels.add_bell(user, doctype, name, title, link):
		return
	_commit()
	channels.show_in_app(user, doctype, name, title, link, toast=not source.already_popped(doc, user))


def _is_open(doctype: str, name: str) -> bool:
	found = sources.resolve(doctype, name)
	return bool(found) and found[0].is_open(found[1])


def sync(item_doctype: str, item_name: str) -> None:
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
		_for_one_user(_notify, user, item_doctype, item_name, source, doc)

	# Answered while we were writing: the job that answer queued may have run first.
	_commit()
	if not _is_open(item_doctype, item_name):
		for user in sorted(channels.notified_users(item_doctype, item_name)):
			_for_one_user(_close, user, item_doctype, item_name)
