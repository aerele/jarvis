"""In-chat preference suggestion card: the post-turn offer job + daily housekeeping.

``maybe_offer`` runs on the ``short`` queue after a completed turn (enqueued
best-effort from the same three post-turn sites as the wiki nudge: the finalize
``wiki_nudge`` effect, the legacy worker's clean exit and turn recovery). When
every gate passes, it picks ONE Ready suggestion relevant to this turn, marks it
Shown (anchored to the turn's assistant message) and publishes a
``preference:suggest`` realtime event; the SPA renders the card in the chat
column, above the composer. The card survives a reload through
``preferences_api.get_pending_suggestion``.

Anti-annoyance gates (all must pass, cheapest first):
  * feature on: site_config kill switch, Personalise master switch,
	``chat_preference_suggestions_enabled`` (NULL=ON), a daily cap > 0, and the
	user's own "Suggest preferences in chat" switch;
  * a normal private chat: not File Box, not shared, not a macro/agent run, sent
	by the conversation owner;
  * the turn finished cleanly (no error, not streaming) and is not the first;
  * the user is not moving fast (< ``FAST_PACE_MESSAGES`` in ``FAST_PACE_WINDOW_S``);
  * nothing else is waiting on the user: no parked confirmation card, no pending
	draft;
  * at most one card per conversation (``CONV_CARD_TTL_S``), one post-turn card (wiki nudge or
	this) per conversation per ``POSTTURN_CARD_TTL_S``, a ``GAP_HOURS`` gap after
	any card, and the admin's daily cap per user;
  * a Ready / Snoozed / Undone suggestion whose ``next_eligible_at`` has passed and
	whose topic fits this turn (``preference_types.TOPIC_WORDS``); an explicit
	instruction skips the topic match.

Never raises: a failure here must never affect the completed turn.
"""

from __future__ import annotations

import re

import frappe
from frappe import _
from frappe.utils import add_days, add_to_date, cint, now_datetime, nowdate

from jarvis._redis_lock import claim, release
from jarvis.learning import preference_types

CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
SETTINGS = "Jarvis Settings"
SUGGESTION = "Jarvis Preference Suggestion"
EVIDENCE = "Jarvis Preference Evidence"

EVENT_KIND = "preference:suggest"
OFFERABLE = ("Ready", "Snoozed", "Undone")

DEFAULT_DAILY_CAP = 1
GAP_HOURS = 4
FAST_PACE_MESSAGES = 3
FAST_PACE_WINDOW_S = 120
CONV_CARD_TTL_S = 30 * 86400
# Shared with jarvis.chat.wiki._maybe_nudge: only one post-turn card at a time.
POSTTURN_CARD_KEY = "jarvis:postturn_card:{conv}"
POSTTURN_CARD_TTL_S = 600
SNOOZE_DAYS = (14, 60)  # 1st and 2nd "Not now"; the 3rd declines for good
# A card the user saw but never answered is NOT a "Not now": it only waits longer
# each time (the last value repeats) and never declines the habit.
IGNORED_DAYS = (14, 30, 90)
MAX_CARD_EVIDENCE = 3

_CONV_KEY = "jarvis:pref_offer_conv:{conv}"
_GAP_KEY = "jarvis:pref_offer_gap:{user}"
_DAY_KEY = "jarvis:pref_offer_day:{user}:{day}"
_WORD_RE = re.compile(r"[a-z0-9]+")


# --------------------------------------------------------------------------- #
# enqueue (called from the post-turn sites)
# --------------------------------------------------------------------------- #
def enqueue_offer(conversation_id: str, user: str, run_id: str | None = None) -> None:
	"""Fire-and-forget. Cheap pre-gate so a disabled site never spawns the job;
	every gate re-checks inside it. Never raises."""
	try:
		if not _enabled():
			return
		frappe.enqueue(
			"jarvis.learning.preference_suggest.maybe_offer",
			queue="short",
			conversation_id=conversation_id,
			user=user,
			run_id=run_id,
		)
	except Exception:
		frappe.log_error(title="preference suggest: enqueue failed", message=frappe.get_traceback())


# --------------------------------------------------------------------------- #
# job
# --------------------------------------------------------------------------- #
def maybe_offer(conversation_id: str, user: str, run_id: str | None = None) -> None:
	try:
		_maybe_offer(conversation_id, user)
	except Exception:
		frappe.log_error(title="preference suggest: offer failed", message=frappe.get_traceback())


def _maybe_offer(conversation_id: str, user: str) -> str | None:
	"""Returns the suggestion name it offered, else None (handy for tests)."""
	if not user or user in ("Administrator", "Guest") or not _enabled() or not user_enabled(user):
		return None
	cap = daily_cap()
	if cap <= 0:
		return None
	conv = frappe.db.get_value(CONV, conversation_id, ["name", "owner", "file_box"], as_dict=True)
	if not conv or cint(conv.file_box) or conv.owner != user:
		return None
	if _is_shared(conversation_id) or _is_machine_conversation(conversation_id):
		return None

	cache = frappe.cache()
	if cache.exists(_CONV_KEY.format(conv=conversation_id)):  # claimed below (shared claim)
		return None
	if frappe.db.exists(SUGGESTION, {"shown_conversation": conversation_id}):
		return None
	if cache.exists(_GAP_KEY.format(user=user)):
		return None
	if _day_count(user) >= cap:
		return None

	anchor = _anchor_message(conversation_id)
	if not anchor:
		return None
	user_rows = frappe.get_all(
		MSG,
		filters={"conversation": conversation_id, "role": "user", "hidden": 0},
		fields=["content", "creation"],
		order_by="seq desc",
		limit=FAST_PACE_MESSAGES + 1,
	)
	if len(user_rows) < 2:
		return None  # first turn of the chat
	recent = add_to_date(now_datetime(), seconds=-FAST_PACE_WINDOW_S)
	if sum(1 for r in user_rows if r.creation >= recent) >= FAST_PACE_MESSAGES:
		return None  # moving fast: don't interrupt
	if _something_pending(user, conversation_id):
		return None

	suggestion = _pick(user, user_rows[0].content or "")
	if not suggestion:
		return None

	if not _claim_all(conversation_id, user):
		return None
	try:
		frappe.db.set_value(
			SUGGESTION,
			suggestion,
			{
				"status": "Shown",
				"shown_at": now_datetime(),
				"shown_conversation": conversation_id,
				"anchor_message": anchor,
				"seen": 0,
			},
			update_modified=False,
		)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- short-queue job
	except Exception:
		frappe.db.rollback()
		release(*_claim_keys(conversation_id, user))
		raise
	_count_day(user)

	from jarvis.chat.events import publish_to_user

	publish_to_user(
		user,
		{"kind": EVENT_KIND, "conversation_id": conversation_id, "suggestion": card_payload(suggestion)},
	)
	return suggestion


# --------------------------------------------------------------------------- #
# gates + selection
# --------------------------------------------------------------------------- #
def _enabled() -> bool:
	if frappe.conf.get("jarvis_preference_suggestions_disabled"):
		return False
	from jarvis.learning import questions, voice_facts

	return questions._enabled() and voice_facts._flag_on("chat_preference_suggestions_enabled")


def site_enabled() -> bool:
	"""Whether the in-chat cards are on for the site at all: the feature
	switches, habit learning (cards need something to suggest) and a cap > 0."""
	from jarvis.learning import voice_facts

	return _enabled() and voice_facts._flag_on("chat_question_mining_enabled") and daily_cap() > 0


def user_enabled(user: str) -> bool:
	"""The user's own switch (Jarvis User Settings.suggest_preferences). No row
	yet, or a site before the column arrived, reads as ON. Any other error
	propagates: chat mining uses this as the opt-out gate and must fail closed."""
	if not frappe.db.has_column("Jarvis User Settings", "suggest_preferences"):
		return True
	value = frappe.db.get_value("Jarvis User Settings", {"user": user}, "suggest_preferences")
	return True if value is None else bool(cint(value))


def daily_cap() -> int:
	"""``preference_suggestion_daily_cap``: absent row = default 1; 0 = no cards."""
	try:
		rows = frappe.db.sql(
			"select value from tabSingles where doctype=%s and field=%s",
			(SETTINGS, "preference_suggestion_daily_cap"),
		)
	except Exception:
		return DEFAULT_DAILY_CAP
	if not rows or rows[0][0] in (None, ""):
		return DEFAULT_DAILY_CAP
	return max(0, cint(rows[0][0]))


def _claim_keys(conversation_id: str, user: str) -> list[str]:
	"""In claim order. The post-turn slot comes first: the wiki nudge races for
	it, and losing it must not use up this chat's one card."""
	return [
		POSTTURN_CARD_KEY.format(conv=conversation_id),
		_CONV_KEY.format(conv=conversation_id),
		_GAP_KEY.format(user=user),
	]


def _claim_all(conversation_id: str, user: str) -> bool:
	"""Take every claim, or none: a failed claim gives back the ones before it."""
	ttls = (POSTTURN_CARD_TTL_S, CONV_CARD_TTL_S, GAP_HOURS * 3600)
	taken = []
	for key, ttl in zip(_claim_keys(conversation_id, user), ttls, strict=True):
		if not claim(key, ttl):
			release(*taken)
			return False
		taken.append(key)
	return True


def _is_shared(conversation_id: str) -> bool:
	try:
		from jarvis.chat.collaboration_realtime import is_shared

		return bool(is_shared(conversation_id))
	except Exception:
		return True  # unsure -> don't offer


def _is_machine_conversation(conversation_id: str) -> bool:
	from jarvis.whatsapp.assistant.chat import is_assistant_chat

	return bool(
		is_assistant_chat(conversation_id)
		or frappe.db.exists("Jarvis Macro Run", {"conversation": conversation_id})
		or frappe.db.exists("Jarvis Agent Run", {"conversation": conversation_id})
	)


def _anchor_message(conversation_id: str) -> str | None:
	"""The turn's final assistant message, if the conversation ends on a clean
	one (no error, not streaming)."""
	rows = frappe.get_all(
		MSG,
		filters={"conversation": conversation_id, "hidden": 0, "role": ["in", ["user", "assistant"]]},
		fields=["name", "role", "error", "streaming", "content"],
		order_by="seq desc",
		limit=1,
	)
	if not rows:
		return None
	r = rows[0]
	if r.role != "assistant" or r.error or cint(r.streaming) or not (r.content or "").strip():
		return None
	return r.name


def _something_pending(user: str, conversation_id: str) -> bool:
	"""A parked confirmation card or a pending draft is waiting on the user."""
	try:
		from jarvis.chat.turn_message_binding import _has_pending_card

		if _has_pending_card(user, conversation_id):
			return True
	except Exception:
		return True
	try:
		from jarvis.chat.live_draft import has_pending_draft

		if has_pending_draft(conversation_id):
			return True
	except Exception:
		return True
	return False


def _pick(user: str, latest_user_text: str) -> str | None:
	"""Oldest eligible suggestion whose topic fits this turn (explicit
	instructions need no topic match)."""
	rows = frappe.get_all(
		SUGGESTION,
		filters={
			"user": user,
			"status": ["in", OFFERABLE],
			"next_eligible_at": ["<=", now_datetime()],
		},
		fields=["name", "pref_type", "value", "explicit"],
		order_by="next_eligible_at asc",
		limit=20,
	)
	words = set(_WORD_RE.findall((latest_user_text or "").lower()))
	for r in rows:
		if not preference_types.is_valid(r.pref_type, r.value):
			continue
		if cint(r.explicit) or _topic_fits(r.pref_type, words):
			return r.name
	return None


def _topic_fits(pref_type: str, words: set[str]) -> bool:
	topic = preference_types.TOPIC_WORDS.get(pref_type)
	if not topic:
		return True  # about every answer (tone, layout, emoji...)
	return bool(words.intersection(topic))


# Cache access goes through set_value / get_value (site-scoped keys), never raw
# redis set / get: the Marketplace multitenancy check (frappe-cache-breaks-
# multitenancy) blocks raw calls.
def _day_count(user: str) -> int:
	return cint(frappe.cache().get_value(_DAY_KEY.format(user=user, day=nowdate()), expires=True))


def _count_day(user: str) -> None:
	"""+1 on the user's cards-shown-today counter (kept two days, then gone)."""
	key = _DAY_KEY.format(user=user, day=nowdate())
	with _count_lock(key) as locked:
		if not locked:
			return  # contention: undercount by one at worst, never block the card
		frappe.cache().set_value(key, _day_count(user) + 1, expires_in_sec=2 * 86400)


def _count_lock(key: str):
	from jarvis._redis_lock import redis_lock

	return redis_lock(f"jarvis_pref_claim::{key}", timeout_s=10, blocking_timeout_s=2)


# --------------------------------------------------------------------------- #
# card payload
# --------------------------------------------------------------------------- #
def card_payload(name: str) -> dict:
	doc = frappe.get_doc(SUGGESTION, name)
	evidence = sorted(doc.get("evidence") or [], key=lambda e: str(e.day), reverse=True)
	n_chats = len({e.conversation for e in evidence})
	label = preference_types.type_label(doc.pref_type)
	value_label = preference_types.value_label(doc.pref_type, doc.value)
	if cint(doc.explicit):
		text = _("You asked for {0}: {1}. Save it as your default?").format(label.lower(), value_label)
	else:
		text = _("You've asked for {0}: {1} in {2} different chats. Make it your default?").format(
			label.lower(), value_label, n_chats
		)
	replaces = preference_types.value_label(doc.pref_type, doc.replaces_value) if doc.replaces_value else None
	return {
		"name": doc.name,
		"pref_type": doc.pref_type,
		"type_label": label,
		"value": doc.value,
		"value_label": value_label,
		"text": text,
		"replaces_label": replaces,
		"anchor_message": doc.anchor_message,
		"conversation": doc.shown_conversation,
		"evidence": [{"day": str(e.day), "quote": e.quote} for e in evidence[:MAX_CARD_EVIDENCE]],
	}


# --------------------------------------------------------------------------- #
# responses (called by preferences_api)
# --------------------------------------------------------------------------- #
def snooze(doc) -> None:
	"""One "Not now": 14 days, then 60 days; the third declines for good."""
	doc.snooze_count = cint(doc.snooze_count) + 1
	doc.decided_at = now_datetime()
	if doc.snooze_count > len(SNOOZE_DAYS):
		doc.status = "Declined"
		return
	doc.status = "Snoozed"
	doc.next_eligible_at = add_days(now_datetime(), SNOOZE_DAYS[doc.snooze_count - 1])


# --------------------------------------------------------------------------- #
# conversation delete (doc_events on_trash)
# --------------------------------------------------------------------------- #
def on_conversation_trash(doc, method=None) -> None:
	"""Remove links to a deleted chat. Its evidence rows go (the chat no longer
	counts), and a card still shown in it goes back to Ready, as if never seen."""
	frappe.db.delete(EVIDENCE, {"parenttype": SUGGESTION, "conversation": doc.name})
	for name, status in frappe.get_all(
		SUGGESTION, filters={"shown_conversation": doc.name}, fields=["name", "status"], as_list=True
	):
		values = {"shown_conversation": None, "anchor_message": None}
		if status == "Shown":
			values.update(status="Ready", next_eligible_at=now_datetime())
		frappe.db.set_value(SUGGESTION, name, values, update_modified=False)


# --------------------------------------------------------------------------- #
# daily housekeeping (hooks daily)
# --------------------------------------------------------------------------- #
def wait_after_ignored(doc) -> None:
	"""A seen card left unanswered: wait 14, 30, then 90 days before offering it
	again. Ignoring a card never declines it: only "Don't ask again", the third
	"Not now", or removing the saved preference does."""
	doc.ignored_count = cint(doc.ignored_count) + 1
	doc.status = "Snoozed"
	doc.next_eligible_at = add_days(
		now_datetime(), IGNORED_DAYS[min(doc.ignored_count, len(IGNORED_DAYS)) - 1]
	)


def daily_housekeeping() -> None:
	"""Settle cards left unanswered for a day: a card the user saw waits longer
	before it is offered again (never declined); one they never scrolled to goes
	back to Ready (no penalty). One bad row is logged and skipped, so it cannot
	stop the rows after it."""
	cutoff = add_days(now_datetime(), -1)
	rows = frappe.get_all(
		SUGGESTION,
		filters={"status": "Shown", "shown_at": ["<", cutoff]},
		fields=["name", "seen"],
		limit=500,
	)
	for r in rows:
		try:
			_settle_unanswered(r.name, cint(r.seen))
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- scheduler batch, one row at a time
		except Exception:
			frappe.db.rollback()
			frappe.log_error(
				title="preference suggest: housekeeping failed",
				message=f"suggestion={r.name}\n{frappe.get_traceback()}",
			)


def _settle_unanswered(name: str, seen: bool) -> None:
	doc = frappe.get_doc(SUGGESTION, name)
	if seen:
		wait_after_ignored(doc)
	else:
		doc.status = "Ready"
		doc.next_eligible_at = now_datetime()
	doc.shown_conversation = None
	doc.anchor_message = None
	doc.flags.ignore_permissions = True
	doc.flags.ignore_links = True  # the card's chat or message may be gone
	doc.save()
