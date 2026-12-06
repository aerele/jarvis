"""A press on a Telegram change card (Amendments 26), called by ``jarvis.api.channel_decide``.

The plugin's interactive handler sends the runtime's own fields: the presser's Telegram
id, the bot account, the chat, the message and the opaque id. The request is signed
with the presser's own direct message key (like ``channel_link_claim``), so a plugin
can never press for another sender. Every check reads the tables fresh, never a cache:

1. the presser has an ACTIVE link on this bot, to the person who owns the card;
2. the press is in the chat the card was posted in (that person's private chat, or a
   registered group, Amendments 29), on the very message the site sent;
3. the card is live and not past its 10 minutes (single use: it moves to ``Deciding``
   under its row lock before anything runs, and the pending action's own claim backs it);
4. the agent may still make this change for this person (``user_agents.tool_refusal`` on
   the card's Telegram key: agent on, shared, the tool picked, both switches on), again
   under the pending action's row lock;
5. Approve runs exactly the sealed call (``pending_actions._execute``), as that person.

A press that fails 1 or 2 gets one neutral sentence and changes nothing. The answer is
``{ok, action: "done" | "edit" | "reply", text}``: "done" (the site already edited the
approved card, with its Open record button), or the plugin edits the card (and drops its
buttons) or replies, with plain text only.
"""

from __future__ import annotations

import frappe
from frappe.utils import cint, get_datetime, now_datetime

from jarvis.agents import channels, telegram_cards
from jarvis.chat import user_agents

NEUTRAL = "This button cannot be used here."
ONLY_PERSON = "Only {0} can answer this."
TRY_AGAIN = "This card is busy. Try again in a moment."
HANDLED = "This card was already answered."
CANNOT_NOW = "This agent cannot make this change now. Nothing was changed."
REJECTED = "Rejected."
APPROVED = "Approved. Done: {0}"
# A change of the agent's own (``telegram_cards.SELF_TOOLS``) whose result carries a sentence
# (``note``): the card shows it instead of the generic receipt.
APPROVED_NOTE = "Approved. {0}"
# A routine switch-on that ran but left the routine off (``self_routines.apply``, action "on":
# an app check refused); its note says why and ends "The routine is off."
APPROVED_STAYED_OFF = "Approved, but the routine was not switched on. {0}"
# Telegram's message limit is 4096; the note may carry an app's own words.
MAX_NOTE = 1000
STALE = "This card is out of date. Nothing was changed. Ask again for a new card."
TOO_LONG = "This change is too long to approve here. Nothing was changed. Open Jarvis to see it."
FAILED = "Approved, but the change could not be saved. Nothing was changed. Open Jarvis to see why."
_STALE_CODES = frozenset({"stale", "target_missing", "tampered", "unverifiable"})


class _Refused(Exception):
	def __init__(self, text: str):
		super().__init__(text)
		self.text = text


def decide(signed_key: str, press: dict) -> dict:
	"""One press. ``press``: channel, account, sender_id, chat_id, message_id, decision
	("a" | "r"), token, is_group."""
	account, sender = press.get("account"), press.get("sender_id")
	if not _shape_ok(press) or signed_key != channels.session_key_for(account, sender):
		return _reply(NEUTRAL)
	if not telegram_cards.site_on():
		return _reply(NEUTRAL)
	card = telegram_cards.lock_card({"token_hash": telegram_cards.token_hash(press["token"])})
	if not card:
		return _release(_reply(NEUTRAL))
	user = _presser_is_owner(card, press)
	if not user:
		if card.chat_id != card.sender_id and _same_place(card, press):
			# A card in a group (Amendments 29), its own message, the wrong person: say who may,
			# once per card (its first refused press while it is pending and not expired; security
			# review: no flood); every other wrong press is answered quietly.
			first = (
				card.status == "Pending"
				and get_datetime(card.expires_at) > now_datetime()
				and not cint(card.refused_presses)
			)
			_count_refusal(card.name, "presser")
			if not first:
				return _release({"ok": False, "action": "done", "text": NEUTRAL})
			from jarvis.agents import telegram_groups

			name = telegram_groups.telegram_name(card.agent, card.chat_id, card.sender_id, card.user)
			tagged = telegram_groups.ping(card.agent, card.chat_id, card.sender_id, name)
			return _release(
				telegram_groups.say_in_group(
					card.agent, card.chat_id, ONLY_PERSON.format(tagged), ONLY_PERSON.format(name)
				)
			)
		_count_refusal(card.name, "place")
		return _release(_reply(NEUTRAL))
	if card.chat_id != card.sender_id and _group_refusal(card):
		_count_refusal(card.name, "group")
		return _release(_reply(NEUTRAL))
	if card.status != "Pending":
		return _release(_reply(TRY_AGAIN if card.status in ("Sending", "Deciding") else HANDLED))
	if card.get("routine_run"):
		# Amendments 35: an "Ask me first" card of a routine run, one answer for the whole run.
		from jarvis.agents import routine_ask

		telegram_cards._set(card.name, status="Deciding", decided_at=now_datetime())
		return _release(routine_ask.decide_telegram(card, user, press["decision"] == "a"))
	if get_datetime(card.expires_at) <= now_datetime():
		telegram_cards.expire(card)
		return _edit(telegram_cards.EXPIRED_TEXT)
	if _agent_refusal(card, user):
		_count_refusal(card.name, "agent")
		return _release(_reply(CANNOT_NOW))
	telegram_cards._set(card.name, status="Deciding", decided_at=now_datetime())
	if card.get("file"):
		# Amendments 31: a send-a-file card in a group; the file goes to the card's own chat.
		from jarvis.agents import channel_files

		return _release(channel_files.decide_card(card, user, press["decision"] == "a"))
	return _approve(card, user) if press["decision"] == "a" else _reject(card, user)


# --- the two decisions ----------------------------------------------------------------


def _approve(card, user: str) -> dict:
	from jarvis.chat.pending_actions import _execute, _seal
	from jarvis.tools import _own_records

	sealed_args: dict = {}

	def recheck(row):
		# Under the pending action's row lock: the same person, still allowed now.
		if row.kind != telegram_cards.KIND or row.owner_user != user or row.exec_user != user:
			raise _Refused(NEUTRAL)
		if _agent_refusal(card, user, row.tool):
			raise _Refused(CANNOT_NOW)
		# Only a card that showed the whole call may run it: judged from the seal (the
		# card's own flag, covered by the card hash, and the sealed call itself).
		try:
			sealed = _seal.unseal_call(row).get("args")
		except _seal.SealError:
			return  # the executor fails it as tampered or unverifiable, nothing run
		if isinstance(sealed, dict):
			sealed_args.update(sealed)  # what ran: the card's text reads its action (``_noted``)
		shown = frappe.parse_json(row.card) if isinstance(row.card, str) else row.card
		if not (isinstance(shown, dict) and shown.get("approve") is True):
			raise _Refused(TOO_LONG)
		if row.tool not in telegram_cards.SELF_TOOLS and not telegram_cards.is_full(row.tool, sealed):
			raise _Refused(TOO_LONG)

	before = frappe.flags.get(_own_records.CONFIRM_FLAG)
	# The confirmed call is the agent's: the own-records refusal applies (Amendments 25).
	_own_records.mark_agent_confirm()
	try:
		out = _execute._execute_locked(
			card.pending_action,
			user,
			None,
			defer_continuation=False,
			batch_id=None,
			arm=None,
			row_authorizer=recheck,
		)
	except _Refused as e:
		frappe.db.rollback()
		telegram_cards._set(card.name, status="Pending")
		return _reply(e.text)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="jarvis.telegram_card.approve_crashed", message=frappe.get_traceback())
		telegram_cards._set(card.name, status="Failed")
		return _edit(FAILED)
	finally:
		frappe.flags[_own_records.CONFIRM_FLAG] = before
	return _approved(card, out, sealed_args)


def _approved(card, out: dict, args: dict | None = None) -> dict:
	code = out.get("reason_code") if isinstance(out, dict) else None
	if isinstance(out, dict) and out.get("ok") and not code:
		return _done(card, out.get("data"), args)
	if code == "busy":
		telegram_cards._set(card.name, status="Pending")
		return _reply(TRY_AGAIN)
	if code in ("already_handled", "executing"):
		telegram_cards._set(card.name, status="Failed", receipt=code)
		return _edit(HANDLED)
	telegram_cards._set(card.name, status="Failed", receipt=str(code or "failed"))
	return _edit(STALE if code in _STALE_CODES else FAILED)


def _reject(card, user: str) -> dict:
	from jarvis import agent_audit
	from jarvis.chat.pending_actions import _seal, _settle, _store

	row = _store.get_row(card.pending_action, lock="update")
	if not row or row.kind != telegram_cards.KIND or row.owner_user != user:
		frappe.db.rollback()
		telegram_cards._set(card.name, status="Pending")
		return _reply(NEUTRAL)
	if row.status != _store.PENDING or not _store._terminal_update(
		row.name, [_store.PENDING], _store.DISCARDED, reason_code="discarded", decided_by=user
	):
		frappe.db.rollback()
		telegram_cards._set(card.name, status="Failed", receipt="already_handled")
		return _edit(HANDLED)
	try:
		args = _seal.unseal_call(row).get("args") or {}
	except _seal.SealError:
		args = {}
	agent_audit.record_write(
		actor=user,
		tool=row.tool,
		args=args,
		result=None,
		outcome="discarded",
		provenance="chat",
		provenance_name=row.name,
	)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist before settle
	_settle.settle(row.name)
	telegram_cards._set(card.name, status="Rejected")
	return _edit(REJECTED)


# --- checks -----------------------------------------------------------------------------


def _shape_ok(press: dict) -> bool:
	return (
		press.get("channel") == channels.CHANNEL
		and channels._ids_ok(press.get("channel"), press.get("account"), press.get("sender_id"))
		and press.get("decision") in ("a", "r")
		and isinstance(press.get("token"), str)
		and bool(telegram_cards.TOKEN_RE.fullmatch(press["token"]))
		and _chat_ok(press)
		and cint(press.get("message_id")) > 0
	)


def _chat_ok(press: dict) -> bool:
	"""A private chat's id is the person's own Telegram id. A group press (Amendments 29) is
	in a group (a negative id); the card must have been posted in that very group, which is
	checked against the card row (``_presser_is_owner``) and the registration (``decide``)."""
	from jarvis.agents import telegram_groups

	chat = str(press.get("chat_id") or "")
	if press.get("is_group") in (False, 0, "0", "false", None):
		return chat == press.get("sender_id")
	return press.get("is_group") in (True, 1, "1", "true") and bool(telegram_groups.CHAT_RE.fullmatch(chat))


def _presser_is_owner(card, press: dict) -> str | None:
	"""The card's person when this press is theirs, in their chat, on this message."""
	user = frappe.db.get_value(
		channels.LINK,
		{
			"channel": channels.CHANNEL,
			"account": press["account"],
			"sender_id": press["sender_id"],
			"status": channels.ACTIVE,
		},
		"user",
	)
	same = (
		bool(user)
		and card.user == user
		and card.account == press["account"]
		and card.sender_id == press["sender_id"]
		and card.chat_id == str(press["chat_id"])
		and bool(card.message_id)
		and card.message_id == str(cint(press["message_id"]))
	)
	return user if same else None


def _group_refusal(card) -> bool:
	"""A card posted in a group: the group must still be registered and groups still on."""
	from jarvis.agents import telegram_groups

	return telegram_groups.group_refusal(card.account, card.chat_id)


def _same_place(card, press: dict) -> bool:
	"""The press is in the chat the card was posted in, on the card's own message, on its bot."""
	return (
		card.account == press["account"]
		and card.chat_id == str(press["chat_id"])
		and bool(card.message_id)
		and card.message_id == str(cint(press["message_id"]))
	)


def _agent_refusal(card, user: str, tool: str | None = None) -> str | None:
	key = channels.session_key_for(card.account, card.sender_id)
	return user_agents.tool_refusal(key, user, tool or card.tool)


def _done(card, data=None, args: dict | None = None) -> dict:
	"""The approved card: the receipt and one "Open record" URL button to the record in
	Desk, edited by the site itself (the plugin's edit takes callback buttons only). A site
	without a public https URL gets the Desk path in the text instead (Telegram refuses
	other URLs). When the site's edit fails, the plugin edits the text. ``data``: the tool's
	result and ``args`` the sealed call that ran; a change of the agent's own with a ``note``
	shows that note (``_noted``)."""
	from urllib.parse import urlparse

	from frappe.utils import get_url_to_form

	text = _noted(card, data, args or {})
	receipt = text
	if not text:
		receipt = _receipt(card)
		text = APPROVED.format(receipt)
	ref = frappe.db.get_value(
		"Jarvis Pending Action", card.pending_action, ["result_doctype", "result_name"], as_dict=True
	)
	link = None
	if ref and ref.result_doctype and ref.result_name:
		url = get_url_to_form(ref.result_doctype, ref.result_name)
		if url.startswith("https://"):
			link = {"text": "Open record", "url": url}
		else:
			text += f"\nOpen it in the ERP: {urlparse(url).path}"
	telegram_cards._set(card.name, status="Approved", receipt=receipt)
	if telegram_cards.edit_message(card.agent, card.chat_id, card.message_id, text, link):
		return {"ok": True, "action": "done", "text": text}
	return _edit(text)


def _noted(card, data, args: dict) -> str:
	"""The card text for a change of the agent's own whose result carries a ``note``, else "".
	For ``save_routine`` only a carded routine action (``self_routines.CARD``, read from the
	sealed ``args``): a plain save also answers a ``note``, written for the model. A switch-on
	(action "on") that ran but left the routine off (``enabled`` falsy) says so first, never
	"Done". The edit is plain text (``telegram_cards.edit_message`` sends no parse mode), so the
	note goes as it is, on one line and capped; no markup escaping applies."""
	from jarvis.agents import self_routines

	tool = card.get("tool")
	if tool not in telegram_cards.SELF_TOOLS or not isinstance(data, dict):
		return ""
	action = args.get("action")
	if tool == "save_routine" and action not in self_routines.CARD:
		return ""
	note = " ".join(str(data.get("note") or "").split())[:MAX_NOTE]
	if not note:
		return ""
	if action == "on" and "enabled" in data and not cint(data.get("enabled")):
		return APPROVED_STAYED_OFF.format(note)
	return APPROVED_NOTE.format(note)


def _receipt(card) -> str:
	row = frappe.db.get_value(
		"Jarvis Pending Action", card.pending_action, ["tool", "result_doctype", "result_name"], as_dict=True
	)
	verb = {"create_doc": "Created", "attach_to_doc": "Attached to"}.get((row or {}).get("tool"), "Updated")
	what = " ".join(x for x in ((row or {}).get("result_doctype"), (row or {}).get("result_name")) if x)
	return f"{verb} {what}." if what else f"{verb}."


def _count_refusal(name: str, why: str) -> None:
	frappe.db.sql(
		f"UPDATE `tab{telegram_cards.CARD}` SET refused_presses=refused_presses+1, last_refusal=%(w)s"
		" WHERE name=%(n)s",
		{"w": why, "n": name},
	)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the audit count outlives the refusal


def _release(out: dict) -> dict:
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release the card row lock
	return out


def _reply(text: str) -> dict:
	return {"ok": False, "action": "reply", "text": text}


def _edit(text: str) -> dict:
	return {"ok": True, "action": "edit", "text": text}
