"""``user``-keyed row scoping for ``Jarvis User Preference`` and
``Jarvis Preference Suggestion``.

Both are personal: a user sees only their own rows on every surface (SPA API and
generic REST alike). Keyed on the ``user`` field, not ``owner``, so the two
channels agree even if a future write path skips the controller's owner stamp.
Mirrors ``jarvis/chat/personalise_permissions.py``.

NOTE (hooks can only DENY): every allow path returns an explicit ``True`` so the
normal role-permission check still applies.
"""

from __future__ import annotations

import frappe

PREFERENCE = "Jarvis User Preference"
SUGGESTION = "Jarvis Preference Suggestion"


def _is_sm(user: str) -> bool:
	return user == "Administrator" or "System Manager" in frappe.get_roles(user)


def _conditions(doctype: str, user: str | None) -> str:
	user = user or frappe.session.user
	if _is_sm(user):
		return ""
	return f"`tab{doctype}`.`user` = {frappe.db.escape(user)}"


def _has_permission(doc, ptype: str, user: str | None) -> bool:
	user = user or frappe.session.user
	if _is_sm(user):
		return True
	target = doc.get("user")
	if ptype == "create":
		# Backend writers insert with ignore_permissions and skip this hook.
		return target is None or target == user
	return target == user


def preference_query_conditions(user: str | None = None) -> str:
	return _conditions(PREFERENCE, user)


def has_preference_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	return _has_permission(doc, ptype, user)


def suggestion_query_conditions(user: str | None = None) -> str:
	return _conditions(SUGGESTION, user)


def has_suggestion_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	return _has_permission(doc, ptype, user)
