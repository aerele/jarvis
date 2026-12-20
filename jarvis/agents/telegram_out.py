"""The one sender of the site's own Telegram messages (layouts of ``telegram_layouts``).

Every message goes with ``parse_mode`` HTML; the HTML is built only from escaped lines. When
Telegram refuses the HTML (400 "can't parse entities"), the same lines go again as plain text,
with the same buttons. The bot token is part of the URL, so nothing about a failed call is
logged but the method and the error kind. Never raises.
"""

from __future__ import annotations

import frappe
import requests
from frappe.utils import get_url

from jarvis.agents import channels
from jarvis.agents.telegram_layouts import Line, joined, split
from jarvis.chat import egress_rules

MAX_PIECES = 5


def send(agent: str, chat_id: str, lines: list[Line], keyboard: list | None = None) -> int | None:
	"""Send ``lines`` as ONE message (cut to the first piece that fits) with ``keyboard``
	(rows of Bot API buttons). The new message id, or None."""
	pieces = split(lines)
	if not pieces:
		return None
	return _send_one(agent, chat_id, pieces[0], keyboard)


def send_all(agent: str, chat_id: str, lines: list[Line], keyboard: list | None = None) -> list[int]:
	"""Send ``lines`` as up to ``MAX_PIECES`` messages, the buttons on the last one. The ids
	of the messages Telegram took (it stops at the first that fails)."""
	pieces = split(lines)[:MAX_PIECES]
	ids: list[int] = []
	for i, piece in enumerate(pieces):
		message_id = _send_one(agent, chat_id, piece, keyboard if i == len(pieces) - 1 else None)
		if not message_id:
			break
		ids.append(message_id)
	return ids


def url_button(label: str, path: str) -> dict | None:
	"""A URL button to ``path`` on this site, only when the site URL is public https
	(Telegram refuses any other URL in a button)."""
	url = get_url(path)
	return {"text": label, "url": url} if url.startswith("https://") else None


def chat_of(agent: str, user: str) -> tuple[str, str] | None:
	"""``(account, chat id)`` of ``user``'s ACTIVE link to agent ``agent``'s bot, read fresh,
	when the agent has Telegram on; else None."""
	row = frappe.db.get_value(channels.AGENT, agent, ["agent_id", "telegram_enabled"], as_dict=True)
	if not row or not row.telegram_enabled or not row.agent_id:
		return None
	sender = frappe.db.get_value(
		channels.LINK,
		{"channel": channels.CHANNEL, "account": row.agent_id, "user": user, "status": channels.ACTIVE},
		"sender_id",
		order_by="linked_at desc",
	)
	return (row.agent_id, sender) if sender else None


# --- internals -----------------------------------------------------------------------------


def _send_one(agent: str, chat_id: str, piece: list[Line], keyboard: list | None) -> int | None:
	markup, plain = joined(piece)
	markup, plain = egress_rules.redact(markup), egress_rules.redact(plain)
	body: dict = {
		"chat_id": chat_id,
		"text": markup,
		"parse_mode": "HTML",
		"link_preview_options": {"is_disabled": True},
	}
	if keyboard:
		body["reply_markup"] = {"inline_keyboard": keyboard}
	result, refused_html = _post(agent, "sendMessage", body)
	if refused_html:
		retry = {k: v for k, v in body.items() if k != "parse_mode"}
		result, _refused = _post(agent, "sendMessage", {**retry, "text": plain})
	message_id = result.get("message_id") if isinstance(result, dict) else None
	return message_id if isinstance(message_id, int) else None


def _post(agent: str, method: str, body: dict) -> tuple[dict | None, bool]:
	"""``(result, refused_html)``: the Bot API ``result`` or None, and whether Telegram
	refused the message's HTML (so a plain retry may pass)."""
	try:
		token = channels._token(agent)
		if not token:
			return None, False
		resp = requests.post(
			channels.BOT_API.format(token=token, method=method), json=body, timeout=channels.BOT_API_TIMEOUT_S
		)
		try:
			data = resp.json()
		except ValueError:
			data = None
		if resp.status_code == 200 and isinstance(data, dict) and data.get("ok"):
			return data.get("result"), False
		description = str(data.get("description") or "").lower() if isinstance(data, dict) else ""
		refused = resp.status_code == 400 and "parse" in description and "parse_mode" in body
		if not refused:
			frappe.log_error(title="jarvis.telegram_out.bot_api", message=f"{method} http {resp.status_code}")
		return None, refused
	except Exception as exc:
		frappe.log_error(title="jarvis.telegram_out.bot_api", message=f"{method} {type(exc).__name__}")
		return None, False
