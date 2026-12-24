"""Document hooks that keep notices current."""

from __future__ import annotations

import frappe

from jarvis.notifications import trigger


def on_approval_change(doc, _method=None):
	"""``on_update`` (inserts too, and ``decide``'s ``run_method``) and ``on_trash``."""
	trigger.approval_changed(doc.name)


def on_user_change(doc, _method=None):
	"""A role lost or an account disabled takes that person's notices with it. Raw
	role writes skip hooks; the sweep catches those."""
	if not trigger.enabled():
		return
	try:
		from jarvis.notifications import channels

		if channels.items_of(doc.name):
			trigger.enqueue_after_commit("jarvis.notifications.sweep.resync_user", user=doc.name)
	except Exception:
		trigger.log("jarvis.notifications.user_hook_failed")
