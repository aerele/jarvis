"""Personal presentation preferences: the store's write helpers and the per-turn
``[Context:]`` clause.

Storage is ``Jarvis User Preference``: one row per (user, pref_type), with at
most one Active row per type. Only types on the closed list in
``jarvis.learning.preference_types`` exist. Those cover how Jarvis presents
answers (format, length, period, tone...), never ERP, company or transaction
values.

Retrieval: ``user_preferences_clause`` runs on every chat turn
(``turn_handler``). It reads the user's Active (type, value) pairs from a Redis
hash and falls back to one indexed query on a miss. It renders the model text
from the registry, never from a stored string, so the trusted bracket only ever
carries code-owned phrases. Every write clears that user's cache entry.

The clause is "" when the user has no preferences, so their turn is
byte-identical to before this feature.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_days, now_datetime

from jarvis.learning import preference_types

PREFERENCE = "Jarvis User Preference"
SUGGESTION = "Jarvis Preference Suggestion"

_CACHE_HASH = "jarvis_user_preferences"
# Room for EVERY preference: the list is closed (15 types, one value each, fixed
# wording), so the longest possible line is known (~545 chars, ~140 tokens with all
# 15 set). The cap is only a guard against a future registry growing unnoticed;
# test_every_preference_fits keeps it above the real worst case.
MAX_CLAUSE_CHARS = 700
UNDO_QUIET_DAYS = 30
_CLAUSE_PREFIX = "; user preferences (defaults only, the user's message wins): "


# --------------------------------------------------------------------------- #
# read path (hot: every chat turn)
# --------------------------------------------------------------------------- #
def active_pairs(user: str) -> list[tuple[str, str]]:
	"""The user's Active (pref_type, value) pairs, cached per user."""
	if not user:
		return []
	cache = frappe.cache()
	cached = cache.hget(_CACHE_HASH, user)
	if cached is not None:
		return [tuple(p) for p in cached]
	rows = frappe.get_all(
		PREFERENCE,
		filters={"user": user, "status": "Active"},
		fields=["pref_type", "value"],
		ignore_permissions=True,
	)
	pairs = [(r.pref_type, r.value) for r in rows if preference_types.is_valid(r.pref_type, r.value)]
	cache.hset(_CACHE_HASH, user, [list(p) for p in pairs])
	return pairs


def clear_cache(user: str | None) -> None:
	if user:
		frappe.cache().hdel(_CACHE_HASH, user)


def _enabled() -> bool:
	if frappe.conf.get("jarvis_user_preferences_disabled"):
		return False
	from jarvis.learning import questions

	# Preferences are part of Personalise: the admin's master switch turns them off.
	return questions._enabled()


def user_preferences_clause(user: str) -> str:
	"""``"; user preferences (...): reports and exports as PDF | short answers"``,
	or "" when there are none, the feature is off, or anything fails. Never
	raises (a clause bug must never break a turn)."""
	try:
		if not _enabled():
			return ""
		pairs = dict(active_pairs(user))
		phrases = []
		budget = MAX_CLAUSE_CHARS - len(_CLAUSE_PREFIX)
		# Registry order, so the clause is stable turn to turn (prompt caching).
		for pref_type in preference_types.TYPES:
			if pref_type not in pairs:
				continue
			text = preference_types.phrase(pref_type, pairs[pref_type])
			if not text:
				continue
			cost = len(text) + (3 if phrases else 0)
			if cost > budget:
				break
			phrases.append(text)
			budget -= cost
		if not phrases:
			return ""
		return _CLAUSE_PREFIX + " | ".join(phrases)
	except Exception:
		# Every turn calls this, so log at most once an hour per site: enough to
		# see that saved preferences stopped applying, without flooding Error Log.
		_log_clause_failure(user)
		return ""


def _log_clause_failure(user: str) -> None:
	try:
		from jarvis._redis_lock import claim

		if not claim("jarvis:prefs_clause_error_logged", 3600):
			frappe.logger("jarvis").exception("user_preferences_clause failed for %s", user)
			return
	except Exception:
		pass  # Redis is down too: still log below
	frappe.log_error(title="preferences: clause failed", message=f"user={user}\n{frappe.get_traceback()}")


# --------------------------------------------------------------------------- #
# write path
# --------------------------------------------------------------------------- #
def save_preference(
	user: str,
	pref_type: str,
	value: str,
	source: str = "Chat suggestion",
	suggestion: str | None = None,
) -> str:
	"""Make (pref_type, value) the user's Active preference and return the row
	name. An Active row of the same type with a different value is marked
	Removed (reason ``replaced``). Saving the value that is already Active
	returns the existing row (a double-click is harmless)."""
	if not preference_types.is_valid(pref_type, value):
		frappe.throw(_("This preference type or value is not allowed."))
	# Row lock on the user, held until this transaction commits: two saves of
	# the same type (two tabs) run one after the other, so the second sees the
	# first's row and only one Active row is left. A Redis lock is released
	# before commit and cannot give that.
	frappe.db.get_value("User", user, "name", for_update=True)
	current = frappe.db.get_value(
		PREFERENCE,
		{"user": user, "pref_type": pref_type, "status": "Active"},
		["name", "value"],
		as_dict=True,
		for_update=True,  # a locking read sees the latest commit, not this transaction's snapshot
	)
	if current and current.value == value:
		return current.name
	if current:
		_mark_removed(current.name, "replaced")
	doc = frappe.get_doc(
		{
			"doctype": PREFERENCE,
			"user": user,
			"pref_type": pref_type,
			"value": value,
			"status": "Active",
			"source": source,
			"suggestion": suggestion,
		}
	)
	doc.insert(ignore_permissions=True)
	clear_cache(user)
	return doc.name


def remove_preference(user: str, name: str, reason: str = "user") -> dict:
	"""Owner-only remove. ``reason="user"`` (My Preferences > Remove) means "don't
	suggest this again": the matching suggestion becomes Declined.
	``reason="undo"`` (the in-chat Undo) is neutral: the suggestion becomes
	Undone and may be offered again after ``UNDO_QUIET_DAYS``."""
	row = frappe.db.get_value(
		PREFERENCE, name, ["user", "status", "pref_type", "value", "suggestion"], as_dict=True
	)
	if not row:
		frappe.throw(_("Preference not found."))
	if row.user != user:
		frappe.throw(_("Not your preference."), frappe.PermissionError)
	if row.status != "Active":
		return {"ok": True, "already": True}
	_mark_removed(name, reason)

	suggestion = row.suggestion or frappe.db.get_value(
		SUGGESTION, {"user": user, "pref_type": row.pref_type, "value": row.value}, "name"
	)
	if suggestion:
		if reason == "undo":
			fields = {"status": "Undone", "next_eligible_at": add_days(now_datetime(), UNDO_QUIET_DAYS)}
		else:
			fields = {"status": "Declined", "decided_at": now_datetime()}
		frappe.db.set_value(SUGGESTION, suggestion, fields, update_modified=False)
	clear_cache(user)
	return {"ok": True}


def restore_preference(user: str, name: str) -> dict:
	"""Owner-only undo of a My Preferences Remove: re-activate the same value
	(via ``save_preference``, so it still replaces whatever is Active now) and
	put a Declined suggestion back to Accepted."""
	row = frappe.db.get_value(
		PREFERENCE, name, ["user", "status", "pref_type", "value", "source", "suggestion"], as_dict=True
	)
	if not row:
		frappe.throw(_("Preference not found."))
	if row.user != user:
		frappe.throw(_("Not your preference."), frappe.PermissionError)
	if row.status == "Active":
		return {"ok": True, "name": name}
	new_name = save_preference(
		user, row.pref_type, row.value, source=row.source or "Manual", suggestion=row.suggestion
	)
	suggestion = row.suggestion or frappe.db.get_value(
		SUGGESTION, {"user": user, "pref_type": row.pref_type, "value": row.value}, "name"
	)
	if suggestion:
		frappe.db.set_value(
			SUGGESTION, suggestion, {"status": "Accepted", "preference": new_name}, update_modified=False
		)
	return {"ok": True, "name": new_name}


def _mark_removed(name: str, reason: str) -> None:
	frappe.db.set_value(
		PREFERENCE,
		name,
		{"status": "Removed", "removed_reason": reason, "removed_at": now_datetime()},
	)


def serialize(row) -> dict:
	return {
		"name": row.name,
		"pref_type": row.pref_type,
		"type_label": preference_types.type_label(row.pref_type),
		"value": row.value,
		"value_label": preference_types.value_label(row.pref_type, row.value),
		"statement": preference_types.statement(row.pref_type, row.value),
		# What it makes Jarvis do, and where it came from (My Preferences shows both).
		"description": preference_types.describe(row.pref_type, row.value),
		"source": row.get("source"),
		"source_label": "Saved from a chat suggestion"
		if row.get("source") == "Chat suggestion"
		else "Added by you",
		"saved_at": str(row.creation) if row.get("creation") else None,
	}
