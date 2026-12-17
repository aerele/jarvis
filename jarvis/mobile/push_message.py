"""What a push notification says, built from one realtime event.

Pure: no Frappe import, so it is tested without a site. ``jarvis.mobile.push`` decides
who gets it and sends it. The copy matches what the open app shows for the same event
(``pwa/src/App.vue`` ``onEvent`` and ``pwa/src/lib/macroFeed.js``), so a buzz from a
closed app reads the same as one from an open tab.
"""

from __future__ import annotations

# The events that may push, and the preference that gates each.
PREF_FOR_KIND = {
	"run:end": "notify_done",
	"macro:done": "notify_done",
	"action:pending": "notify_decision",
}

TAG_FOR_KIND = {"run:end": "done", "macro:done": "macro", "action:pending": "approval"}

APP_BASE = "/jarvis-mobile"
MAX_BODY_CHARS = 180


def wants_push(payload: dict) -> bool:
	"""Cheap check, run inline on every publish: may this event push at all?"""
	kind = payload.get("kind")
	if kind not in PREF_FOR_KIND:
		return False
	# A dashboard builder's run belongs to the desktop canvas, not a phone chat.
	if payload.get("origin_page") == "dashboards":
		return False
	if kind == "run:end":
		return not payload.get("stopped")
	if kind == "action:pending":
		# Only a card the owner may safely act on (pending_confirm's attestation).
		return payload.get("pending_card_safe") is True
	return payload.get("status") in ("completed", "failed")


def slim(payload: dict) -> dict:
	"""Only the fields a notification needs, so the queued job carries no card body."""
	# Not the card's token: it is the single-use confirmation secret, and has no
	# business in a queued job's arguments.
	keys = ("kind", "stopped", "status", "macro_name", "error", "summary", "tool")
	out = {k: payload[k] for k in keys if payload.get(k) not in (None, "")}
	conversation = payload.get("conversation_id") or payload.get("conversation")
	if conversation:
		out["conversation"] = conversation
	return out


def build_message(payload: dict, agent: str, conversation_title: str = "") -> dict | None:
	"""The notification for one slimmed event, or None when it should not buzz."""
	kind = payload.get("kind")
	conversation = payload.get("conversation") or ""
	if kind == "run:end":
		title, body = f"{agent} finished", conversation_title or "Your reply is ready."
	elif kind == "macro:done":
		name = f": {payload['macro_name']}" if payload.get("macro_name") else ""
		if payload.get("status") == "failed":
			title = f"Macro failed{name}"
			body = payload.get("error") or "Open the run to see what happened."
		elif payload.get("status") == "completed":
			title = f"Macro finished{name}"
			body = payload.get("error") or "Open the chat to see what it found or did."
		else:
			return None
	elif kind == "action:pending":
		title = f"{agent} needs your approval"
		body = payload.get("summary") or payload.get("tool") or "A change is waiting for you."
	else:
		return None
	return {
		"title": title,
		"body": _clip(body),
		"url": f"{APP_BASE}/c/{conversation}" if conversation else f"{APP_BASE}/notifications",
		# One per chat and kind: a newer reply replaces the last "finished", but never
		# the "needs your approval" that the same turn raised just before it ended.
		"tag": f"{TAG_FOR_KIND[kind]}:{conversation}" if conversation else TAG_FOR_KIND[kind],
		"kind": kind,
	}


def _clip(text: str) -> str:
	text = " ".join(str(text).split())
	return text if len(text) <= MAX_BODY_CHARS else text[: MAX_BODY_CHARS - 1] + "…"
