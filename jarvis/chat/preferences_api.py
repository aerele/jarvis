"""SPA endpoints for personal preferences (Personalise > My Preferences).

Owner-scoped: a desk user reads and removes only their own preferences. Same
gate as the Personalise tab (``personalise_api._require_system_user``): Guest
and portal users are rejected, the caller must hold Jarvis access.

The in-chat suggestion endpoints (respond / undo / seen / pending) land here in
the next phase; the write logic lives in ``jarvis.chat.preferences``.
"""

from __future__ import annotations

import frappe
from frappe import _

from jarvis.chat import preferences

PREFERENCE = "Jarvis User Preference"


def _require_system_user() -> None:
	"""Self-contained copy of ``personalise_api._require_system_user``."""
	from jarvis.permissions import require_jarvis_access

	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Not permitted."), frappe.PermissionError)
	if user == "Administrator":
		return
	if frappe.db.get_value("User", user, "user_type") != "System User":
		frappe.throw(_("Not permitted."), frappe.PermissionError)
	require_jarvis_access(user)


@frappe.whitelist(methods=["POST"])
def list_my_preferences() -> dict:
	"""The caller's Active preferences, newest first."""
	_require_system_user()
	rows = frappe.get_all(
		PREFERENCE,
		filters={"user": frappe.session.user, "status": "Active"},
		fields=["name", "pref_type", "value", "source", "creation"],
		order_by="creation desc",
		ignore_permissions=True,
	)
	from jarvis.learning import preference_suggest

	return {
		"preferences": [preferences.serialize(r) for r in rows],
		"suggest_preferences": preference_suggest.user_enabled(frappe.session.user),
		# False when the admin turned chat preference learning off for everyone:
		# the page then greys out the personal switch.
		"suggestions_site_enabled": preference_suggest.site_enabled(),
	}


@frappe.whitelist(methods=["POST"])
def set_suggest_preferences(enabled: int) -> dict:
	"""The caller's own "Suggest preferences in chat" switch. Off stops the
	in-chat cards; saved preferences keep applying."""
	_require_system_user()
	from jarvis.chat import usage

	doc = usage.get_or_create_user_settings(frappe.session.user)
	doc.suggest_preferences = 1 if frappe.utils.cint(enabled) else 0
	doc.save(ignore_permissions=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- user-initiated write
	return {"ok": True, "suggest_preferences": bool(doc.suggest_preferences)}


@frappe.whitelist(methods=["POST"])
def remove_preference(name: str) -> dict:
	"""Remove one of the caller's preferences. Jarvis will not suggest it again."""
	_require_system_user()
	out = preferences.remove_preference(frappe.session.user, name, reason="user")
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- user-initiated write
	return out


# --------------------------------------------------------------------------- #
# in-chat suggestion card
# --------------------------------------------------------------------------- #
SUGGESTION = "Jarvis Preference Suggestion"
_ACTIONS = ("yes", "later", "no")


def _own_suggestion(name: str):
	doc = frappe.get_doc(SUGGESTION, name) if frappe.db.exists(SUGGESTION, name) else None
	if not doc:
		frappe.throw(_("Suggestion not found."))
	if doc.user != frappe.session.user:
		frappe.throw(_("Not your suggestion."), frappe.PermissionError)
	return doc


@frappe.whitelist(methods=["POST"])
def get_pending_suggestion(conversation: str) -> dict:
	"""The card currently shown in ``conversation`` for the caller, so it
	survives a reload. → ``{"suggestion": {...} | None}``."""
	_require_system_user()
	from jarvis.learning import preference_suggest

	name = frappe.db.get_value(
		SUGGESTION,
		{"user": frappe.session.user, "status": "Shown", "shown_conversation": conversation},
		"name",
	)
	return {"suggestion": preference_suggest.card_payload(name) if name else None}


@frappe.whitelist(methods=["POST"])
def respond_to_suggestion(name: str, action: str) -> dict:
	"""The card's buttons. ``yes`` saves the preference and returns it (for the
	receipt + Undo); ``later`` snoozes (14 days, then 60, then never); ``no``
	declines for good."""
	_require_system_user()
	if action not in _ACTIONS:
		frappe.throw(_("Unknown action."))
	from jarvis.learning import preference_suggest

	doc = _own_suggestion(name)
	if doc.status == "Accepted" and action == "yes" and doc.preference:
		row = frappe.db.get_value(
			PREFERENCE, doc.preference, ["name", "pref_type", "value", "source", "creation"], as_dict=True
		)
		return {"ok": True, "status": "Accepted", "preference": preferences.serialize(row) if row else None}
	if doc.status != "Shown":
		frappe.throw(_("This suggestion is no longer open."))

	out = {"ok": True}
	if action == "yes":
		pref = preferences.save_preference(doc.user, doc.pref_type, doc.value, suggestion=doc.name)
		doc.status = "Accepted"
		doc.preference = pref
		doc.decided_at = frappe.utils.now_datetime()
		row = frappe.db.get_value(
			PREFERENCE, pref, ["name", "pref_type", "value", "source", "creation"], as_dict=True
		)
		out["preference"] = preferences.serialize(row)
	elif action == "later":
		preference_suggest.snooze(doc)
	else:
		doc.status = "Declined"
		doc.decided_at = frappe.utils.now_datetime()
	doc.flags.ignore_permissions = True
	doc.save()
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- user-initiated write
	out["status"] = doc.status
	return out


@frappe.whitelist(methods=["POST"])
def undo_preference(name: str) -> dict:
	"""The card receipt's Undo: remove the just-saved preference without counting
	it as a "No" (the habit may be offered again after 30 days)."""
	_require_system_user()
	out = preferences.remove_preference(frappe.session.user, name, reason="undo")
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- user-initiated write
	return out


@frappe.whitelist(methods=["POST"])
def mark_suggestion_seen(name: str) -> dict:
	"""The card scrolled into view. A seen card the user ignores waits longer
	before it is offered again; one never seen goes straight back to Ready."""
	_require_system_user()
	doc = _own_suggestion(name)
	if doc.status == "Shown" and not doc.seen:
		frappe.db.set_value(SUGGESTION, name, "seen", 1, update_modified=False)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- user-initiated write
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def restore_preference(name: str) -> dict:
	"""Undo a Remove from My Preferences: make the removed value Active again."""
	_require_system_user()
	out = preferences.restore_preference(frappe.session.user, name)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- user-initiated write
	return out
