"""Approve a change from Telegram (Amendments 26; owner pick Option A, 2026-12-01).

A changing call in a user agent's Telegram session parks a ``Jarvis Pending Action`` of
kind ``telegram`` (never a chat card: the browser can neither list nor confirm it), and
the site sends the person's linked private chat one message, built here from the sealed
call, with Approve and Reject buttons. The buttons carry only ``jv:a:<id>`` /
``jv:r:<id>``: a random single-use id whose sha256 is the ``Jarvis Channel Card`` row.
The press goes to the plugin's interactive handler (no model turn), which calls
``jarvis.api.channel_decide`` (``telegram_decide``). Everything is off unless the site
config ``jarvis_telegram_changes`` and the agent's ``telegram_changes`` are both on.
"""

from __future__ import annotations

import hashlib
import re
import secrets

import frappe
import requests
from frappe.utils import add_to_date, cint, get_url, now_datetime, strip_html

from jarvis.agents import channels, chat_money_cap
from jarvis.agents.telegram_card_text import is_full, record_view, render, too_long
from jarvis.chat import app_taint, user_agents

__all__ = ["is_full", "park", "render", "send_card"]

SITE_FLAG = "jarvis_telegram_changes"
AGENT_FIELD = "telegram_changes"
KIND = "telegram"
CARD = "Jarvis Channel Card"
NAMESPACE = "jv"
TTL_MIN = 10
# T-3 (open): the changes a Telegram card may carry. Everything else stays read only there.
CARD_TOOLS = frozenset({"create_doc", "update_doc", "attach_to_doc"})
# The agent's own routines and settings (owner, 2026-12-02 "anything can be done via chat also"):
# a widening change parks a Telegram card whose text is built from the web card of the sealed call.
SELF_TOOLS = frozenset({"save_routine", "my_settings"})
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{22}\Z")
LIVE = ("Sending", "Pending", "Deciding")
WAITING = (
	"A card is waiting on Telegram. The person taps Approve or Reject there. "
	"End your turn now; do not call this again."
)
ONE_AT_A_TIME = (
	"A card is already waiting on Telegram. Ask the person to answer it first, then end your turn."
)
NOT_SENT = (
	"The card could not be sent to Telegram, so nothing was changed. Ask the person to try again in a minute."
)
NOT_HERE = "Open Jarvis to make this change. On Telegram this agent makes one simple change at a time."
NOT_FULL_NOTE = (
	"This change is too long to approve on Telegram. The person can only reject it there. "
	"Tell them to open Jarvis and ask this agent there. End your turn now."
)
EXPIRED_TEXT = "This card expired."


def site_on() -> bool:
	return bool(cint(frappe.conf.get(SITE_FLAG)))


def may_card(agent_name: str, tool: str) -> bool:
	"""For ``tool_refusal`` on a channel key: may this change park a Telegram card. The
	site switch is read first, so the agent column is read only once it is on."""
	if (tool not in CARD_TOOLS and tool not in SELF_TOOLS) or not site_on():
		return False
	return bool(cint(frappe.db.get_value(user_agents.DOCTYPE, agent_name, AGENT_FIELD)))


def session_parts() -> tuple[str, ...] | None:
	"""``(account, sender)`` when this call is a user agent's Telegram private session,
	``(account, sender, chat)`` for a group key (Amendments 29: the card goes to the group and
	only ``sender`` may press it), else None."""
	from jarvis.agents import telegram_groups
	from jarvis.tools._agent_run_ctx import get_session_key

	key = get_session_key() or ""
	return channels.sender_of_key(key) or telegram_groups.card_parts(key)


def token_hash(token: str) -> str:
	return hashlib.sha256(token.encode()).hexdigest()


def park(parts: tuple[str, str], tool: str, args: dict, preview, user: str, *, special: bool) -> dict:
	"""The gate's Telegram branch: park, send the card, and tell the model to wait.
	``special``: a bulk, sensitive or structure write (web only)."""
	from jarvis import api

	account, sender = parts[0], parts[1]
	# A private chat's id is the sender's own id; a group card goes to the group.
	chat = parts[2] if len(parts) > 2 else sender
	agent = frappe.db.get_value(user_agents.DOCTYPE, {"agent_id": account}, "name")
	key = channels.session_key_for(account, sender)
	if not agent or not may_card(agent, tool) or channels.link_refusal(key, user):
		return api._error("PermissionError", user_agents.TELEGRAM_READ_ONLY)
	if chat != sender:
		from jarvis.agents import telegram_groups

		if telegram_groups.group_refusal(account, chat):
			return api._error("PermissionError", user_agents.TELEGRAM_READ_ONLY)
	if tool not in SELF_TOOLS and (special or api._is_bulk_call(args)):
		return api._error("PermissionError", NOT_HERE)
	card_name = _reserve(agent, account, sender, user, tool, chat)
	if not card_name:
		return api._error("ConfirmationPendingError", ONE_AT_A_TIME)
	# Decided from the very call that is sealed below; checked again at the press.
	# The record as the person sees it now (update: title and old values), display only.
	if tool in SELF_TOOLS:
		web_card = (preview or {}).get("card") if isinstance(preview, dict) else None
		self_text = self_card_text(web_card)
		full = bool(self_text)
		# No Approve button on a card that cannot show everything here (``full`` is False).
		text = self_text or too_long_text(web_card)
	else:
		view = record_view(args.get("doctype"), args.get("name")) if tool == "update_doc" else None
		full = is_full(tool, args, view)
		text = render(tool, args, TTL_MIN, view=view) if full else too_long(tool, args)
		text, full = chat_money_cap.with_telegram_text(text, full, tool, args, preview)
		if full and tool != "attach_to_doc":
			# Amendments 31: a change made soon after the person sent a file names that file.
			from jarvis.agents import channel_files

			if source := channel_files.source_line(user, agent):
				text += "\n" + source
	# After an app read with no card (``chat.app_taint``): a routine or settings card says so too.
	text, full = app_taint.with_telegram_text(text, full, tool, args, preview)
	if chat != sender:
		# A card in a group (Amendments 29): the first line asks its person by a Telegram mention
		# (built by the site from their link), so Telegram notifies them.
		from jarvis.agents import telegram_groups

		name = telegram_groups.telegram_name(agent, chat, sender, user)
		text = f"{telegram_groups.ping(agent, chat, sender, name)}, approve this change?\n" + text
	try:
		pa_name = _park_action(tool, args, preview, user, text, full)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="jarvis.telegram_card.park_failed", message=frappe.get_traceback())
		_set(card_name, status="Not sent")
		return api._error("ConfirmationUnavailableError", NOT_SENT)
	token = secrets.token_urlsafe(16)
	_set(card_name, pending_action=pa_name, token_hash=token_hash(token))
	message_id = send_card(agent, chat, text, token, approve=full)
	if not message_id:
		_set(card_name, status="Not sent")
		close_action(pa_name, "not_sent")
		return api._error("ConfirmationUnavailableError", NOT_SENT)
	_set(card_name, status="Pending", message_id=str(message_id))
	note = WAITING if full else NOT_FULL_NOTE
	return {"ok": True, "data": {"status": "pending_confirmation", "tool": tool, "note": note}}


SELF_TOO_LONG = "This change is too long to show here. Open Jarvis to see it all."
# S3 review F1: an agent from a template whose text does not fit one message. Never cut.
TEMPLATE_TOO_LONG = (
	"This agent from a template has more text than one message can hold. Open the card in Jarvis "
	"on the web and read all of it before you confirm."
)


def too_long_text(card) -> str:
	"""What Telegram says instead of a card that does not fit (no Approve button with it)."""
	if isinstance(card, dict) and card.get("kind") == "agent" and isinstance(card.get("from_template"), dict):
		return TEMPLATE_TOO_LONG
	return SELF_TOO_LONG


def self_card_text(card) -> str:
	"""The Telegram text of a routine or settings card, built from the web card of the sealed
	call (never model text): the headline in bold, then each row "Label: value", each step, each
	"will" line; every piece escaped. "" when there is no card or it does not fit one message."""
	import html

	from jarvis.agents.telegram_card_text import MAX_TEXT

	if not isinstance(card, dict):
		return ""
	if card.get("kind") == "template":
		return _template_text(card)
	if card.get("kind") == "agent" and isinstance(card.get("from_template"), dict):
		return _from_template_text(card)
	update = card.get("kind") == "routine" and card.get("action") == "update"
	head = card.get("headline") or (
		f"Change routine {card.get('current_title')}"
		if update
		else f"New routine {card.get('title')}"
		if card.get("kind") == "routine"
		else ""
	)
	lines = [f"<b>{html.escape(str(head))}</b>"] if head else []
	diff = [d for d in card.get("diff") or [] if isinstance(d, dict)] if update else []
	if diff:
		# What the update changes, before and after, as the web card shows it.
		lines += [
			f"{html.escape(str(d.get('label') or ''))}: {html.escape(str(d.get('from') or ''))}"
			f" → {html.escape(str(d.get('to') or ''))}"
			for d in diff
		]
	elif update:
		# A main-chat update changes an existing routine (same id and runs): what it was, a new title.
		if card.get("title") != card.get("current_title"):
			lines.append(f"New title: {html.escape(str(card.get('title') or ''))}")
		if card.get("before"):
			lines.append(f"Now: {html.escape(str(card['before']))}")
	if card.get("kind") == "routine":
		trigger = card.get("trigger") or {}
		when = trigger.get("text") or ""
		# A label the diff already shows (before -> after) is not shown again (wave 31).
		if when and not any(d.get("label") == "When" for d in diff):
			lines.append(f"When: {html.escape(str(when))}")
		# Every trigger setting that changes when it runs, as on the web card.
		if trigger.get("schedule_custom") and trigger.get("cron"):
			# The custom words name no time zone, and there is no first-run line here: name it.
			zone = f" ({trigger['timezone']})" if trigger.get("timezone") else ""
			lines.append(f"Schedule: {html.escape(str(trigger['cron']) + zone)}")
		if trigger.get("holidays"):
			lines.append(html.escape(str(trigger["holidays"])))
		if trigger.get("condition"):
			lines.append(f"Only if: {html.escape(str(trigger['condition']))}")
		lines += [f"{i}. {html.escape(str(step))}" for i, step in enumerate(card.get("steps") or [], 1)]
		lines += [html.escape(str(w)) for w in card.get("will") or []]
		lines.append("Saved switched off.")
		if update and card.get("was_on"):
			lines.append("It is on now. Test it again, then switch it on.")
		if update and card.get("ask_first_off"):
			from jarvis.agents.builder import ASK_FIRST_OFF

			lines.append(html.escape(ASK_FIRST_OFF))
	for row in card.get("rows") or []:
		if isinstance(row, dict):
			lines.append(
				f"{html.escape(str(row.get('label') or ''))}: {html.escape(str(row.get('value') or ''))}"
			)
	if card.get("text"):
		lines.append(html.escape(str(card["text"])))
	needs = [
		str(c.get("label") or "")
		for c in card.get("connect") or []
		if isinstance(c, dict) and not c.get("ready")
	]
	if any(needs):
		# BLD-4: Telegram has no Connect button; the person connects the app in Jarvis.
		lines.append(f"Needs {html.escape(', '.join(n for n in needs if n))}: connect it in Jarvis.")
	text = "\n".join(line for line in lines if line)
	return text if text and len(text) <= MAX_TEXT else ""


def _template_text(card: dict) -> str:
	"""The Telegram text of a "Save as template" card (kind ``template``, TPL-2 S2), from the web
	card of the sealed call: the same parts and words as the web card. No live path parks it
	today (``save_agent`` is not a Telegram tool), so this only keeps the three surfaces in step."""
	import html

	from jarvis.agents.telegram_card_text import MAX_TEXT

	def esc(value) -> str:
		return html.escape(str(value or ""))

	if card.get("action") == "update":
		head = f"Save a new version of the template {esc(card.get('current_name'))}"
	else:
		head = f"Save as template {esc(card.get('name'))}"
	lines = [f"<b>{head}</b>"]
	if card.get("action") == "update" and card.get("name") != card.get("current_name"):
		lines.append(f"New name: {esc(card.get('name'))}")
	if card.get("action") == "update":
		lines.append(f"Version: {esc(card.get('version'))}")
	lines.append(f"From agent: {esc(card.get('agent_name'))}")
	if card.get("summary"):
		lines.append(f"Summary: {esc(card['summary'])}")
	lines.append("Brief: kept" if card.get("brief") else "Brief: none")
	skills = [s for s in card.get("skills") or [] if s]
	if skills:
		lines.append(f"Skills: {esc(', '.join(map(str, skills)))}")
	apps = [a for a in card.get("apps") or [] if a]
	if apps:
		lines.append(f"Apps: {esc(', '.join(map(str, apps)))}")
	actions = [a for a in card.get("connector_actions") or [] if a]
	if actions:
		lines.append(f"Connector actions (can change or send): {esc(', '.join(map(str, actions)))}")
	if card.get("money_cap"):
		lines.append(f"Money cap: {esc(card['money_cap'])}")
	for routine in card.get("routines") or []:
		if isinstance(routine, dict):
			when = f" ({esc(routine.get('when'))})" if routine.get("when") else ""
			lines.append(f"Routine: {esc(routine.get('title'))}{when}")
			steps = cint(routine.get("steps"))
			if steps:
				asks = "asks you first" if routine.get("ask_first") else "runs without asking"
				lines.append(f"  {steps} step{'' if steps == 1 else 's'}, {asks}")
	questions = [q for q in card.get("questions") or [] if isinstance(q, dict)]
	if questions:
		lines.append("Questions:")
		for q in questions:
			now = f" (now {esc(q.get('now'))})" if q.get("now") not in (None, "") else ""
			lines.append(f"- {esc(q.get('text'))}{now}")
			choices = [c for c in q.get("choices") or [] if c]
			if choices:
				lines.append(f"  Choices: {esc(', '.join(map(str, choices)))}")
			if q.get("range"):
				lines.append(f"  {esc(q['range'])}")
	stripped = [line for line in card.get("stripped") or [] if line]
	if stripped:
		lines.append("Left out:")
		lines += [f"- {esc(line)}" for line in stripped]
	if card.get("residual"):
		lines.append(esc(card["residual"]))
	if card.get("sharing"):
		lines.append(esc(card["sharing"]))
	text = "\n".join(lines)
	return text if len(text) <= MAX_TEXT else ""


def _from_template_text(card: dict) -> str:
	"""The Telegram text of an agent card made from a site template (TPL-2 S3), from the web
	card of the sealed call: the same parts and words as the web card. No live path parks it
	today (``save_agent`` is not a Telegram tool), so this only keeps the three surfaces in step."""
	import html

	from jarvis.agents.telegram_card_text import MAX_TEXT

	def esc(value) -> str:
		return html.escape(str(value or ""))

	source = card.get("from_template") or {}
	lines = [f"<b>Create agent {esc(card.get('name'))}</b>"]
	made = f"From template: {esc(source.get('name'))} (version {esc(source.get('version'))})"
	if source.get("by"):
		made += f" by {esc(source['by'])}"
	lines.append(made)
	lines.append("Draft: only you can chat with it")
	if card.get("description"):
		lines.append(f"Description: {esc(card['description'])}")
	if card.get("money_cap"):
		lines.append(f"Money cap: {esc(card['money_cap'])}")
	if card.get("routines_allowed") is not None:
		lines.append("Can run routines: " + ("yes" if card["routines_allowed"] else "no"))
	answers = [a for a in card.get("answers") or [] if isinstance(a, dict)]
	if answers:
		lines.append("Your answers:")
		lines += [f"- {esc(a.get('text'))}: {esc(a.get('answer'))}" for a in answers]
	apps = [
		a.get("label") or a.get("key")
		for a in (card.get("apps") or {}).get("items") or []
		if isinstance(a, dict)
	]
	if apps:
		lines.append(f"Apps: {esc(', '.join(map(str, apps)))}")
	actions = [a for a in (card.get("connector_actions") or {}).get("items") or [] if isinstance(a, dict)]
	if actions:
		shown = ", ".join(f"{a.get('label')}: {a.get('action')}" for a in actions)
		lines.append(f"Connector actions (can change or send): {esc(shown)}")
	skills = [s for s in (card.get("skills") or {}).get("items") or [] if s]
	if skills:
		lines.append(f"Skills: {esc(', '.join(map(str, skills)))}")
	# F1: every skill in full, as the web card shows it folded.
	texts = card.get("skill_texts") or {}
	for skill in texts.get("items") or []:
		if not isinstance(skill, dict):
			continue
		lines.append(f"Skill {esc(skill.get('name'))}: {esc(skill.get('description'))}")
		if skill.get("body"):
			lines.append(esc(skill["body"]))
	for routine in card.get("routines") or []:
		if not isinstance(routine, dict):
			continue
		when = f" ({esc(routine.get('when'))})" if routine.get("when") else ""
		lines.append(f"Routine: {esc(routine.get('title'))}{when}")
		lines += [f"  {esc(step)}" for step in routine.get("steps") or []]
		lines += [f"  {esc(line)}" for line in routine.get("details") or []]
		if routine.get("raw"):
			lines.append(f"  Other settings: {esc(routine['raw'])}")
		lines.append("  Asks you first" if routine.get("ask_first") else "  Runs without asking")
	if card.get("routines"):
		lines.append("Routines are saved switched off.")
	brief = (card.get("instructions") or {}).get("text")
	if brief:
		lines.append(f"Instructions: {esc(brief)}")
	text = "\n".join(lines)
	return text if len(text) <= MAX_TEXT else ""


def send_card(agent: str, chat_id: str, text: str, token: str, *, approve: bool = True) -> int | None:
	"""The new message id, or None. Without ``approve`` (a card that cannot show the whole
	call) only Reject and, on an https site, Open in Jarvis. The bot token is in the URL,
	so no error text of the call is ever logged."""
	row = [{"text": "Reject", "callback_data": f"{NAMESPACE}:r:{token}"}]
	if approve:
		row.insert(0, {"text": "Approve", "callback_data": f"{NAMESPACE}:a:{token}"})
	keyboard = [row]
	if not approve and (button := _open_button()):
		keyboard.append([button])
	body = {
		"chat_id": chat_id,
		"text": text,
		"parse_mode": "HTML",
		"reply_markup": {"inline_keyboard": keyboard},
	}
	result = _bot(agent, "sendMessage", body)
	message_id = result.get("message_id") if isinstance(result, dict) else None
	return message_id if isinstance(message_id, int) else None


def edit_message(agent: str, chat_id: str, message_id: str, text: str, link: dict | None = None) -> bool:
	"""Replace the card text (plain) and its buttons: none, or the one URL button ``link``
	(the cron's expiry; an approved card's "Open record")."""
	keyboard = [[link]] if link else []
	body = {
		"chat_id": chat_id,
		"message_id": cint(message_id),
		"text": text,
		"reply_markup": {"inline_keyboard": keyboard},
	}
	return _bot(agent, "editMessageText", body) is not None


def close_action(pa_name: str, reason_code: str) -> None:
	"""A card that will never be decided: its pending action leaves Pending, then settles."""
	from jarvis.chat.pending_actions import _settle, _store

	if pa_name and _store._terminal_update(
		pa_name, [_store.PENDING], _store.CANCELLED, reason_code=reason_code
	):
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist before settle
		_settle.settle(pa_name)
	else:
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- end the read


def expire_cards() -> int:
	"""Cron: cards past their time are closed and their message says so. Returns the count."""
	# system context (scheduler): card rows are server-written; nobody owns the sweep. A routine's
	# "Ask me first" card ends with its run (``routine_ask.sweep``), never here.
	names = frappe.get_all(
		CARD,
		filters={
			"status": ["in", LIVE[:2]],
			"expires_at": ["<", now_datetime()],
			"routine_run": ["is", "not set"],
		},
		pluck="name",
		limit=50,
	)
	done = 0
	for name in names:
		card = lock_card({"name": name}, skip_locked=True)
		if card and card.status in LIVE[:2]:
			done += expire(card)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release the row lock
	return done


def expire(card) -> int:
	"""Close one locked live card as expired (commits), then edit its message."""
	_set(card.name, status="Expired", decided_at=now_datetime())
	close_action(card.pending_action, "expired")
	if card.message_id:
		edit_message(card.agent, card.chat_id, card.message_id, EXPIRED_TEXT)
	return 1


def lock_card(filters: dict, *, skip_locked: bool = False):
	field, value = next(iter(filters.items()))
	suffix = " FOR UPDATE SKIP LOCKED" if skip_locked else " FOR UPDATE"
	rows = frappe.db.sql(
		f"SELECT * FROM `tab{CARD}` WHERE `{field}`=%(v)s LIMIT 1" + suffix, {"v": value}, as_dict=True
	)
	return rows[0] if rows else None


# --- internals ---------------------------------------------------------------------


def _reserve(
	agent: str, account: str, sender: str, user: str, tool: str, chat: str | None = None
) -> str | None:
	"""A new ``Sending`` card row, or None while this person has a live card on this bot.
	The link row lock serialises two calls of the same sender."""
	frappe.db.get_value(
		channels.LINK,
		{"channel": channels.CHANNEL, "account": account, "sender_id": sender},
		"name",
		for_update=True,
	)
	# A routine's "Ask me first" card waits up to a day and never blocks a chat change card.
	live = frappe.db.exists(
		CARD,
		{
			"account": account,
			"user": user,
			"status": ["in", LIVE],
			"expires_at": [">", now_datetime()],
			"routine_run": ["is", "not set"],
		},
	)
	if live:
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release the link lock
		return None
	doc = frappe.new_doc(CARD)
	doc.update(
		{
			# A placeholder until the id is drawn (unique column); never a pressable id.
			"token_hash": "reserved-" + secrets.token_hex(16),
			"pending_action": "",
			"status": "Sending",
			"user": user,
			"agent": agent,
			"account": account,
			"sender_id": sender,
			"chat_id": chat or sender,
			"tool": tool,
			"expires_at": add_to_date(now_datetime(), minutes=TTL_MIN),
		}
	)
	# system context: the signed plugin session decided who; card rows are server-written.
	doc.insert(ignore_permissions=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the card must exist before the park
	return doc.name


def _park_action(tool: str, args: dict, preview, user: str, text: str, full: bool) -> str:
	from jarvis.chat import pending_actions

	shown = {k: v for k, v in preview.items() if k != "card"} if isinstance(preview, dict) else None
	# The text the person sees rides in ``card``, so the seal's card hash covers it.
	return pending_actions.park(
		kind=KIND,
		owner_user=user,
		exec_user=user,
		tool=tool,
		args=args,
		# ``approve``: whether the card showed the whole call; sealed, checked at the press.
		card={"telegram_text": text, "approve": full},
		preview=shown,
		summary=strip_html(text).split("\n")[0][:140],
		conversation=None,
	)


def _set(name: str, **values) -> None:
	frappe.db.set_value(CARD, name, values, update_modified=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- each card step is its own fact


def _bot(agent: str, method: str, body: dict):
	"""The Bot API ``result``, or None on any failure (never raises, never logs the URL)."""
	try:
		token = channels._token(agent)
		if not token:
			return None
		resp = requests.post(
			channels.BOT_API.format(token=token, method=method), json=body, timeout=channels.BOT_API_TIMEOUT_S
		)
		data = resp.json() if resp.status_code == 200 else None
		return data.get("result") if isinstance(data, dict) and data.get("ok") else None
	except Exception as exc:
		frappe.log_error(title="jarvis.telegram_card.bot_api", message=f"{method} {type(exc).__name__}")
		return None


def _open_button() -> dict | None:
	"""A URL button to the person's agents in Jarvis; Telegram takes only a public https URL."""
	url = get_url("/jarvis/agents")
	return {"text": "Open in Jarvis", "url": url} if url.startswith("https://") else None
