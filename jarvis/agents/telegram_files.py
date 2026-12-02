"""The Telegram adapter for files out (Amendments 31): one file to one chat with the agent's own
bot, as a photo (shown inline) or a document, with a short caption the site built (escaped
Telegram HTML; when Telegram refuses the HTML the caption goes again as plain text). The bot
token is part of the URL, so nothing about a failed call is logged but the method and the error
kind. Never raises.

The Bot API takes up to 50 MB from a bot for a document and 10 MB for a photo (core.telegram.org
/bots/api#senddocument, #sendphoto); ``channel_files`` caps lower (20 MB by default), and a photo
Telegram refuses goes again as a document."""

from __future__ import annotations

import html

import frappe
import requests
from frappe.utils import strip_html

from jarvis.agents import channels, telegram_layouts, telegram_out

SEND_TIMEOUT_S = 60
PHOTO_MAX = 10 * 1024 * 1024
CAPTION_MAX = 1024
_PHOTO_KINDS = frozenset({"jpg", "png", "webp"})


def send(agent: str, chat_id: str, content: bytes, name: str, kind: str | None, caption: str) -> bool:
	"""Send ``content`` as ``name`` to ``chat_id``. ``caption`` is escaped Telegram HTML."""
	caption = caption[:CAPTION_MAX]
	if kind in _PHOTO_KINDS and len(content) <= PHOTO_MAX:
		if _upload(agent, "sendPhoto", "photo", chat_id, content, name, caption):
			return True
	return _upload(agent, "sendDocument", "document", chat_id, content, name, caption)


def say(agent: str, chat_id: str, text: str) -> bool:
	"""One plain line to the chat (a file too big to send, for example)."""
	return telegram_out.send(agent, chat_id, [telegram_layouts.text(text)]) is not None


def _upload(
	agent: str, method: str, field: str, chat_id: str, content: bytes, name: str, caption: str
) -> bool:
	data = {"chat_id": chat_id, "caption": caption, "parse_mode": "HTML"}
	ok, refused_html = _post(agent, method, data, {field: (name, content)})
	if refused_html:
		plain = {"chat_id": chat_id, "caption": html.unescape(strip_html(caption))}
		ok, _refused = _post(agent, method, plain, {field: (name, content)})
	return ok


def _post(agent: str, method: str, data: dict, files: dict) -> tuple[bool, bool]:
	"""``(sent, refused_html)``."""
	try:
		token = channels._token(agent)
		if not token:
			return False, False
		resp = requests.post(
			channels.BOT_API.format(token=token, method=method),
			data=data,
			files=files,
			timeout=SEND_TIMEOUT_S,
		)
		try:
			body = resp.json()
		except ValueError:
			body = None
		if resp.status_code == 200 and isinstance(body, dict) and body.get("ok"):
			return True, False
		description = str(body.get("description") or "").lower() if isinstance(body, dict) else ""
		refused = resp.status_code == 400 and "parse" in description and "parse_mode" in data
		if not refused:
			frappe.log_error(
				title="jarvis.telegram_files.bot_api", message=f"{method} http {resp.status_code}"
			)
		return False, refused
	except Exception as exc:
		frappe.log_error(title="jarvis.telegram_files.bot_api", message=f"{method} {type(exc).__name__}")
		return False, False
