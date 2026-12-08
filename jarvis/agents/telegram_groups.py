"""Telegram groups, slice 1 (Amendments 29; owner decision 2026-12-02).

The agent server keeps ONE session per Telegram group, so a turn there would see every
earlier turn of the group, tool results included. No model turn ever runs in it: the
plugin answers every group message itself (``before_dispatch``) after asking this site
(``channel_group``), and starts the turn on a key of its own, with delivery to the group:

* ``agent:<agent>:tgroup:<chat>:<sender>``: one key per person per group. A linked person
  gets a session row mapped to their own ERP user (their private chat's powers, cards in
  the group); a guest gets NO row, so ``call_tool`` refuses every tool of the key.
* ``agent:<agent>:tgroup:<chat>:g-<ask>``: one key per request the agent's OWNER allowed
  once from the ask card, mapped to the owner, bound to the ``Jarvis Channel Ask`` row:
  reads only (a change parks its own card), at most ``GRANT_MAX_CALLS`` tool calls, for
  ``GRANT_MIN`` minutes; memory, routines, settings and the computer stay closed.

A group answers only after its owner registered it (``/group on``) while the site switch
``jarvis_telegram_groups``, the agent's ``telegram_groups`` and ``telegram_enabled`` are on.
Anything else in a group gets no reply at all. Everything posted in a group is built
here and escaped; names from Telegram are untrusted (``clean_name``).
"""

from __future__ import annotations

import hashlib
import html
import re
import secrets
import unicodedata

import frappe
from frappe.utils import add_to_date, cint, get_datetime, getdate, now_datetime

from jarvis.agents import access, channels
from jarvis.chat import user_agents

SITE_FLAG = "jarvis_telegram_groups"
AGENT_FIELD = "telegram_groups"
GROUP = "Jarvis Channel Group"
ASK = "Jarvis Channel Ask"
ACTIVE = "active"
REMOVED = "removed"

# The runtime's own group key (what the plugin signs a group message with). A Telegram
# group or supergroup id is negative. A forum topic adds ``:topic:<n>`` and never matches.
NATIVE_KEY_RE = re.compile(r"agent:(agent-u-[0-9a-f]{10}):telegram:group:(-[1-9][0-9]{0,19})")
PERSON_KEY_RE = re.compile(r"agent:(agent-u-[0-9a-f]{10}):tgroup:(-[1-9][0-9]{0,19}):([1-9][0-9]{0,19})")
GRANT_KEY_RE = re.compile(r"agent:(agent-u-[0-9a-f]{10}):tgroup:(-[1-9][0-9]{0,19}):g-([0-9a-z]{10})")
CHAT_RE = re.compile(r"-[1-9][0-9]{0,19}\Z")
# The whole message: an optional leading mention, the command (optionally @bot), on or off.
GROUP_COMMAND = re.compile(
	r"^\s*(?:@([A-Za-z0-9_]{1,64})\s+)?/group(?:@([A-Za-z0-9_]{1,64}))?\s+(on|off)\s*$", re.IGNORECASE
)
LINK_COMMAND = re.compile(
	r"^\s*(?:@[A-Za-z0-9_]{1,64}\s+)?/link(?:@[A-Za-z0-9_]{1,64})?(?:\s+\S+)?\s*$", re.I
)
SHORTCUT = re.compile(
	r"^\s*(?:@[A-Za-z0-9_]{1,64}\s+)?/(routines|start|help)(?:@[A-Za-z0-9_]{1,64})?\s*$", re.I
)

MAX_TEXT = 4000
# The card shows the guest's whole question or there is no card (consent: what runs is
# exactly what the owner saw). Lead's pick after the security review.
QUESTION_MAX = 600
QUESTION_LINES = 8
NAME_MAX = 40
ASK_TTL_MIN = 10
GRANT_MIN = 15
GRANT_MAX_CALLS = 12
# An ask belongs to the guest's turn that is still running: a turn older than this asks nothing.
TURN_MIN = 30
# Limits (R4), site config, ASSUMED.
GUEST_TURNS_KEY, GUEST_TURNS = "agents_group_guest_turns_per_day", 20
GROUP_TURNS_KEY, GROUP_TURNS = "agents_group_turns_per_day", 100
ASKS_KEY, ASKS = "agents_group_asks_per_day", 10
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{22}\Z")
NAMESPACE = "jv"
ALLOW, REJECT = "o", "x"
WAITING_STATES = ("Sending", "Waiting", "Deciding")

GROUP_ON = "Groups are on here. Mention me ({0}) to ask something."
# The runtime admits a group message only when it mentions the bot or replies to it, and a bare
# "/group on" is neither (it is not one of the runtime's own commands, and nobody is authorized
# for those): the owner sends the command WITH the mention (live, 2026-12-02).
GROUP_ON_HINT = "To use me in a group, add me there and send: {0} /group on"
GROUP_OFF = "Groups are off here. I will stay quiet."
LINK_PRIVATE = "Link me in a private chat."
PRIVATE_ONLY = "Use this in a private chat with me."
# Three parts, nothing from the guest on a line with the site's words (security review): a
# header built by the site, the guest's text alone in a blockquote, the site's question.
# The bot IS the agent in the group (owner, 2026-12-02): it speaks as "me", never its own name.
# ``owner_mention`` is a Telegram mention by id built here from the owner's link (it notifies him).
ASK_TEXT = (
	"<b>{guest}</b> asks:\n{quoted}\n"
	"{owner_mention}, allow me to use your ERP data for this request?\n<i>Only {owner} can answer.</i>"
)
EARLIER_MIN = 10
# A press by someone the card is not for, in the card's own chat on the card's own message (the
# name is already on the card, so nothing new is shown). Elsewhere: the neutral line.
ONLY_OWNER = "Only {owner} can answer this."
RESET_DONE = "Done. We start fresh in this group."
RESET_GUEST = "Only people linked to Jarvis can start over here."
RESET_FAILED = "I could not start over right now. Try again in a minute."
RESET_COMMAND = re.compile(r"^\s*(?:@[A-Za-z0-9_]{1,64}\s+)?/(reset|new)(?:@[A-Za-z0-9_]{1,64})?\s*$", re.I)
# Live round 2: a "tell them" note made the model post a waiting line after the card. The card
# says everything; the plugin also drops the text of a turn that parked a card.
WAITING = (
	"A card for {owner} is now in the group and says everything. "
	"Reply with exactly NO_REPLY and nothing else."
)
NO_HELP = (
	"This group is not set up for that now (groups are off, or this group was removed). "
	"Say exactly: 'I cannot help with that in this group right now.'"
)
NO_HELP_LINE = "I cannot help with that here."
ALLOWED = "Allowed once. Working on it."
REJECTED = "Not allowed."
EXPIRED = "This request expired."
NOT_IN_GROUP = "That does not work in a group. Answer without it."
# Live 2026-12-02: one vague sentence for every refusal ("you cannot use that here") made the model
# invent "that needs my own chat". Each refusal now says its real reason and the line to repeat.
SAY = "Say exactly: '{0}'"
COMPUTER_IN_GROUP = "I cannot use my computer in a group."
BUILD_IN_GROUP = "I cannot build or change agents."
GRANT_ONLY_ERP = "{owner} allowed me to read ERP records for this request only, so I cannot use that for it."
ASK_CAP = "This person has asked for ERP data {n} times today, which is the daily limit here. " + SAY.format(
	"I have reached today's limit of requests to {owner}. Try again tomorrow."
)
ASKED_ALREADY = "This message was already put to {owner}. " + SAY.format(
	"I already asked {owner} about this."
)
CANNOT_ASK = "The owner cannot be asked about this right now. " + SAY.format(
	"I cannot ask {owner} about this right now."
)
GUEST_TURN_CAP = "You have reached today's limit of questions to me here. Try again tomorrow."
GROUP_TURN_CAP = "This group has reached today's limit of questions to me. Try again tomorrow."
LAST_ASK = "<i>This was {guest}'s last request for today.</i>"
GRANT_DONE = "This request used all it may. Answer with what you have."
TOO_LONG_LINE = "That is too long to ask here. Ask in fewer words."
TOO_LONG_NOTE = (
	"The site told this person their question is too long to ask the owner. End your turn now "
	"without another reply."
)
SOMEONE = "Someone"

# Never in a group turn, linked people included (R6). The agent's own routines and settings are
# open to a linked person's own turn (owner, 2026-12-02), never to a guest or an allowed request.
GROUP_CLOSED = frozenset({*user_agents.COMPUTER_TOOLS, *user_agents.AGENT_BUILDER_TOOLS})
OWN_AFFAIRS = frozenset({*user_agents.ROUTINE_TOOLS, *user_agents.SETTINGS_TOOLS})
OWNER_AFFAIRS = "Only {owner} can ask me about my routines and settings."
# A guest's allowed request opens ERP reads only (R3): never memory, connected apps, files or
# exports, or the web (those are the owner's own, or outside the ERP).
GRANT_CLOSED = frozenset(
	{
		*user_agents.MEMORY_TOOLS,
		*user_agents._CONNECTOR_TOOLS,
		*user_agents.FILES_TOOLS,
		"web_search",
	}
)


# --- switches and keys --------------------------------------------------------------


def conf_limit(key: str, default: int) -> int:
	"""A site config limit; 0 is a real limit (nothing allowed), only a missing key is the default."""
	value = frappe.conf.get(key)
	return default if value is None or value == "" else max(0, cint(value))


def site_on() -> bool:
	return bool(cint(frappe.conf.get(SITE_FLAG)))


def agent_row(account: str):
	"""The agent row by its id with the fields a group check needs, or None."""
	if not isinstance(account, str) or not user_agents.ID_RE.fullmatch(account):
		return None
	fields = ["name", "owner", "agent_name", "enabled", "telegram_enabled", "telegram_bot_username"]
	if frappe.db.has_column(user_agents.DOCTYPE, AGENT_FIELD):
		fields.append(AGENT_FIELD)
	return frappe.db.get_value(user_agents.DOCTYPE, {"agent_id": account}, fields, as_dict=True)


def groups_on(row) -> bool:
	"""The site switch first (no agent read while it is off), then the agent's three switches."""
	return bool(
		site_on()
		and row
		and cint(row.get("enabled"))
		and cint(row.get("telegram_enabled"))
		and cint(row.get(AGENT_FIELD))
	)


def is_group_key(key) -> bool:
	return isinstance(key, str) and bool(PERSON_KEY_RE.fullmatch(key) or GRANT_KEY_RE.fullmatch(key))


def person_key(account: str, chat: str, sender: str) -> str:
	return f"agent:{account}:tgroup:{chat}:{sender}"


def grant_key(account: str, chat: str, ask: str) -> str:
	return f"agent:{account}:tgroup:{chat}:g-{ask}"


def active_group(account: str, chat: str, *, for_update: bool = False):
	return frappe.db.get_value(
		GROUP,
		{"account": account, "chat_id": chat, "status": ACTIVE},
		["name", "title", "bot_name", "agent"],
		as_dict=True,
		for_update=for_update,
	)


# Markup is neutralised, never stored: "<" and ">" become look-alikes, so no value filled from
# Telegram is ever HTML in Desk, and Frappe's sanitizer (which acts only on "<" or ">") leaves
# the stored text exactly as cleaned (what the card shows is what an allowed run sends).
_LOOK_ALIKES = str.maketrans({"<": "\u2039", ">": "\u203a"})


def bot_mention(username) -> str:
	"""``@<bot username>`` (Telegram's own name rule), or "@your bot" when it is not known."""
	name = str(username or "").strip().lstrip("@")
	return f"@{name}" if re.fullmatch(r"[A-Za-z0-9_]{5,64}", name) else "@your bot"


def owner_hint(agent_name: str, user: str) -> str | None:
	"""The ``/start`` line for the agent's owner while groups are on for it, else None."""
	row = frappe.db.get_value(
		user_agents.DOCTYPE, agent_name, ["agent_id", "telegram_bot_username"], as_dict=True
	)
	full = agent_row(row.agent_id) if row else None
	if not full or full.owner != user or not groups_on(full):
		return None
	return GROUP_ON_HINT.format(bot_mention(row.telegram_bot_username))


def clean_name(raw, limit: int = NAME_MAX) -> str:
	"""An untrusted name or text from Telegram, safe to store and show (R7): control, format
	(bidi, zero-width), private-use and unassigned characters dropped, every space run (line
	breaks included) folded to one space, "<" and ">" replaced by look-alikes, cut to
	``limit``. Idempotent. Still HTML-escaped wherever it is sent with markup."""
	text = str(raw or "")
	kept = "".join(" " if ch.isspace() else ch for ch in text if unicodedata.category(ch)[0] != "C")
	return " ".join(kept.translate(_LOOK_ALIKES).split())[:limit].strip()


def token_hash(token: str) -> str:
	return hashlib.sha256(token.encode()).hexdigest()


# --- the plugin's call for every group message (``channel_group``) ------------------


def handle_message(signed_key: str, msg: dict) -> dict:
	"""What to do with one group message: ``{action: "ignore"}`` (no reply at all),
	``{action: "reply", text}``, or ``{action: "run", session_key, prompt, kind}``."""
	ignore = {"action": "ignore"}
	parts = _message_parts(signed_key, msg)
	if parts is None:
		return ignore
	account, chat, sender, text = parts
	row = agent_row(account)
	if not groups_on(row):
		return ignore
	command = GROUP_COMMAND.fullmatch(text)
	if command:
		return _group_command(row, account, chat, sender, command)
	group = active_group(account, chat)
	if not group:
		return ignore
	if LINK_COMMAND.fullmatch(text):
		return {"action": "reply", "text": LINK_PRIVATE}
	if RESET_COMMAND.fullmatch(text):
		# The sender's own group conversation only (their own key), for a linked person.
		user = channels.linked_user(channels.CHANNEL, account, sender)
		if not user or not access.may_use(row.name, user):
			return {"action": "reply", "text": RESET_GUEST}
		return {"action": "reset", "session_key": person_key(account, chat, sender), "text": RESET_DONE}
	if SHORTCUT.fullmatch(text):
		return {"action": "reply", "text": PRIVATE_ONLY}
	user = channels.linked_user(channels.CHANNEL, account, sender)
	if user and access.may_use(row.name, user):
		out = _admit_linked(row, account, chat, sender, user, text)
		if out.get("action") == "run":
			# Amendments 31: files may come and go in this person's turn (the extra is on).
			full = frappe.db.get_value(user_agents.DOCTYPE, row.name, user_agents.ADDON_FILES)
			out["files"] = user_agents.addon_on({user_agents.ADDON_FILES: full}, user_agents.ADDON_FILES)
			from jarvis.agents import channel_files

			out["voice"] = channel_files.voice_ready()
		return out
	if cint(msg.get("files")) > 0:
		# Amendments 31: a guest never sends the agent a file; no turn, no ask.
		from jarvis.agents import channel_files

		return {"action": "reply", "text": channel_files.GUEST_IN}
	return _admit_guest(row, account, chat, sender, str(cint(msg.get("message_id"))), text)


def _message_parts(signed_key: str, msg: dict) -> tuple[str, str, str, str] | None:
	match = NATIVE_KEY_RE.fullmatch(signed_key or "")
	if not match or msg.get("channel") != channels.CHANNEL:
		return None
	account, chat = match.group(1), match.group(2)
	sender = msg.get("sender_id")
	text = msg.get("text")
	if (
		msg.get("account") != account
		or str(msg.get("chat_id") or "") != chat
		or not isinstance(sender, str)
		or not channels.SENDER_RE.fullmatch(sender)
		or not isinstance(text, str)
		or not text.strip()
		or len(text) > MAX_TEXT
		or cint(msg.get("message_id")) <= 0
	):
		return None
	return account, chat, sender, text


def _group_command(row, account: str, chat: str, sender: str, command) -> dict:
	"""``/group on|off``: only the agent's OWNER, linked to this bot. Anyone else: silence."""
	ignore = {"action": "ignore"}
	username = (
		row.get("telegram_bot_username") or channels._bot_username(row.name, channels._token(row.name)) or ""
	).lower()
	named = {n.lower() for n in command.groups()[:2] if n}
	if named and named != {username}:
		return ignore
	user = channels.linked_user(channels.CHANNEL, account, sender)
	if not user or user != row.owner or not access.may_use(row.name, user):
		return ignore
	on = command.group(3).lower() == "on"
	name = frappe.db.get_value(GROUP, {"account": account, "chat_id": chat}, "name", for_update=True)
	if on:
		values = {
			"status": ACTIVE,
			"agent": row.name,
			"registered_by": user,
			"registered_at": now_datetime(),
			"removed_at": None,
			"title": clean_name(_chat_title(row.name, chat)),
			"bot_name": clean_name(_bot_first_name(row.name)),
		}
		if name:
			frappe.db.set_value(GROUP, name, values)
		else:
			doc = frappe.new_doc(GROUP)
			doc.update({"account": account, "chat_id": chat, **values})
			# system context: the signed plugin call has no Frappe user; the link proved the owner.
			doc.insert(ignore_permissions=True)
		return {"action": "reply", "text": GROUP_ON.format(bot_mention(username))}
	if name:
		frappe.db.set_value(GROUP, name, {"status": REMOVED, "removed_at": now_datetime()})
		close_for(account, chat=chat)
	return {"action": "reply", "text": GROUP_OFF}


def _admit_linked(row, account: str, chat: str, sender: str, user: str, text: str) -> dict:
	key = person_key(account, chat, sender)
	refusal = channels._admit(row.name, user)
	if refusal and refusal.not_ready:
		# Not on the runtime now: nothing said in a group (no flood), and the person's row
		# stays for a turn of theirs that may still run (F6).
		return {"action": "ignore"}
	if refusal:
		channels._drop_rows([key])
		return {"action": "reply", "text": str(refusal)}
	channels._write_row(key, user)
	return {"action": "run", "session_key": key, "prompt": text, "kind": "linked"}


def _admit_guest(row, account: str, chat: str, sender: str, message_id: str, text: str) -> dict:
	"""A guest's turn: no session row (every tool closed by absence), only a claim so the
	session gate admits the run; one ``Open`` ask row (the limits count them, and an ask
	later shows and re-runs exactly this text). Over a limit: silence. The turn is charged
	to the agent's owner (the door), as every run of the agent is theirs."""
	key = person_key(account, chat, sender)
	# Serialise this group's admissions so two messages cannot both pass a limit.
	active_group(account, chat, for_update=True)
	if over := _over_limits(row.name, chat, sender):
		_refused_log(over, row.name)
		# Said once per guest per day (no flood); later messages over the cap get no reply.
		text = GUEST_TURN_CAP if over == "guest_turn_cap" else GROUP_TURN_CAP
		return (
			{"action": "reply", "text": text}
			if _first_today(f"{over}:{row.name}:{chat}:{sender}")
			else {"action": "ignore"}
		)
	if channels._admit(row.name, row.owner):
		return {"action": "ignore"}
	channels._drop_rows([key])
	from jarvis.chat import session_claims

	session_claims.claim(key)
	doc = frappe.new_doc(ASK)
	doc.update(
		{
			"agent": row.name,
			"account": account,
			"chat_id": chat,
			"guest_sender_id": sender,
			"message_id": message_id,
			# Cleaned once here (one character over the card's limit is kept, so an ask can
			# still tell "too long"); the ask stores the shown text, byte for byte.
			"question": clean_question(text, QUESTION_MAX + 1),
			"status": "Open",
		}
	)
	# system context: server-written audit row; the signed plugin call has no Frappe user.
	doc.insert(ignore_permissions=True)
	return {"action": "run", "session_key": key, "prompt": text, "kind": "guest"}


def _over_limits(agent: str, chat: str, sender: str) -> str:
	"""The cap this guest turn hits (``guest_turn_cap`` / ``group_turn_cap``), or ""."""
	today = getdate(now_datetime())
	guest = frappe.db.count(ASK, {"agent": agent, "guest_sender_id": sender, "creation": [">=", today]})
	if guest >= conf_limit(GUEST_TURNS_KEY, GUEST_TURNS):
		return "guest_turn_cap"
	group = frappe.db.count(ASK, {"agent": agent, "chat_id": chat, "creation": [">=", today]})
	return "group_turn_cap" if group >= conf_limit(GROUP_TURNS_KEY, GROUP_TURNS) else ""


def _first_today(what: str) -> bool:
	key = frappe.cache.make_key(f"jarvis:tgcap:{what}")
	try:
		return bool(frappe.cache.set(key, 1, ex=86400, nx=True))
	except Exception:
		return False


def _refused_log(code: str, agent: str) -> None:
	"""One log line per refusal: its code and the agent, never any content."""
	frappe.logger("jarvis.telegram_groups").info(f"group refusal code={code} agent={agent}")


# --- a guest turn tries a tool (``channel_ask``) --------------------------------------


def owner_affairs(account: str, chat: str) -> str:
	"""The honest sentence for a guest or an allowed request asking about the agent's own
	routines or settings (no card: they are the owner's own affairs)."""
	row = agent_row(account)
	if not row:
		return OWNER_AFFAIRS.format(owner="the owner")
	sender = owner_sender(account, row.owner)
	name = telegram_name(row.name, chat, sender, row.owner) if sender else display_name(row.owner)
	return OWNER_AFFAIRS.format(owner=clean_name(name) or "the owner")


def ask(signed_key: str, tool: str | None = None) -> dict:
	"""``{ok: True, kind}`` for a linked person's or a grant key (the tool goes on to
	``call_tool``), else ``{ok: False, kind: "guest", text}``: the note the model reads. The
	first closed tool of a guest turn parks ONE ask card in the group, addressed to the owner."""
	if GRANT_KEY_RE.fullmatch(signed_key or ""):
		return {"ok": True, "kind": "grant"}
	match = PERSON_KEY_RE.fullmatch(signed_key or "")
	if not match:
		return {"ok": False, "kind": "guest", "text": NO_HELP}
	if frappe.db.exists(channels.SESSION, {"session_key": signed_key}):
		return {"ok": True, "kind": "linked"}
	account, chat, sender = match.groups()
	row = agent_row(account)
	if not groups_on(row) or not active_group(account, chat):
		_refused_log("group_off", account)
		return {"ok": False, "kind": "guest", "text": NO_HELP}
	owner = clean_name(_owner_name(row, account, chat)) or "the owner"
	name = user_agents.normalize_tool(str(tool or ""))
	if name in OWN_AFFAIRS:
		# The owner's own affairs: an honest line, no ask card.
		_refused_log("owner_affairs", row.name)
		return {"ok": False, "kind": "guest", "text": SAY.format(owner_affairs(account, chat))}
	if closed := _closed_sentence(name):
		_refused_log("closed_in_group", row.name)
		return {"ok": False, "kind": "guest", "text": SAY.format(closed)}
	turn = _latest_turn(row.name, chat, sender)
	if not turn:
		_refused_log("no_turn", row.name)
		return {"ok": False, "kind": "guest", "text": CANNOT_ASK.format(owner=owner)}
	waiting = WAITING.format(owner=owner)
	if turn.status in WAITING_STATES or _has_waiting(row.name, sender):
		# One card at a time per guest: a later turn waits on the card already out.
		return {"ok": False, "kind": "guest", "text": waiting, "waiting": True}
	if turn.status != "Open":
		_refused_log("asked_already", row.name)
		return {"ok": False, "kind": "guest", "text": ASKED_ALREADY.format(owner=owner)}
	if not _under_daily_asks(row.name, sender):
		_set(turn.name, last_refusal="ask_cap")
		_refused_log("ask_cap", row.name)
		n = conf_limit(ASKS_KEY, ASKS)
		return {"ok": False, "kind": "guest", "text": ASK_CAP.format(n=n, owner=owner)}
	shown = shown_question(turn.question)
	if shown is None:
		_set(turn.name, status="Rejected", last_refusal="too_long")
		_post(row.name, turn.chat_id, TOO_LONG_LINE)
		return {"ok": False, "kind": "guest", "text": TOO_LONG_NOTE}
	turn.question = shown
	turn.earlier = _earlier(turn)
	if not _send_ask(row, turn):
		_refused_log("not_sent", row.name)
		return {"ok": False, "kind": "guest", "text": CANNOT_ASK.format(owner=owner)}
	return {"ok": False, "kind": "guest", "text": waiting, "waiting": True}


def _owner_name(row, account: str, chat: str) -> str:
	sender = owner_sender(account, row.owner)
	return telegram_name(row.name, chat, sender, row.owner) if sender else display_name(row.owner)


def _closed_sentence(tool: str) -> str:
	"""The plain reason a tool is closed in every group turn, or ""."""
	if tool in user_agents.COMPUTER_TOOLS:
		return COMPUTER_IN_GROUP
	if tool in user_agents.AGENT_BUILDER_TOOLS:
		return BUILD_IN_GROUP
	return ""


def _latest_turn(agent: str, chat: str, sender: str):
	rows = frappe.db.get_values(
		ASK,
		{
			"agent": agent,
			"chat_id": chat,
			"guest_sender_id": sender,
			"creation": [">=", add_to_date(now_datetime(), minutes=-TURN_MIN)],
		},
		[
			"name",
			"status",
			"question",
			"message_id",
			"agent",
			"account",
			"chat_id",
			"guest_sender_id",
			"creation",
		],
		as_dict=True,
		order_by="creation desc",
		limit=1,
		for_update=True,
	)
	return rows[0] if rows else None


def _has_waiting(agent: str, sender: str) -> bool:
	return bool(
		frappe.db.exists(ASK, {"agent": agent, "guest_sender_id": sender, "status": ["in", WAITING_STATES]})
	)


def _under_daily_asks(agent: str, sender: str) -> bool:
	"""At most ``ASKS`` cards per guest per agent per day."""
	today = getdate(now_datetime())
	asked = frappe.db.count(ASK, {"agent": agent, "guest_sender_id": sender, "asked_at": [">=", today]})
	return asked < conf_limit(ASKS_KEY, ASKS)


def clean_question(raw, limit: int = MAX_TEXT + 1) -> str:
	"""A guest's question, cleaned once: NFKC-normalised (full-width and compatibility forms
	fold to plain ones), then line by line as ``clean_name`` (controls, format, bidi and
	private-use characters dropped, spaces folded, "<" and ">" to look-alikes); empty lines
	dropped; lines joined by one line break; cut to ``limit`` (callers keep one character over
	their own limit to tell "too long"). Idempotent."""
	text = unicodedata.normalize("NFKC", str(raw or "")).replace("\r\n", "\n").replace("\r", "\n")
	lines = [clean_name(line, MAX_TEXT + 1) for line in text.split("\n")]
	return "\n".join(line for line in lines if line)[:limit].strip()


def shown_question(raw) -> str | None:
	"""The guest's question exactly as the card shows it, as it is stored and as an allowed
	run sends it (byte for byte), or None when it cannot be shown whole: more than
	``QUESTION_MAX`` characters or ``QUESTION_LINES`` lines after cleaning, or nothing left.
	Never cut."""
	text = clean_question(raw)
	if not text or len(text) > QUESTION_MAX or text.count("\n") >= QUESTION_LINES:
		return None
	return text


def ask_text(
	guest: str, question: str, owner: str = "the owner", owner_mention: str | None = None, earlier: str = ""
) -> str:
	"""The card, built here only: the header line, the guest's earlier message (when the question
	follows it) and the question, each alone in its blockquote (line breaks kept), the site's
	question to the owner (``owner_mention``: HTML built by ``mention``; else the escaped name),
	and a last small line saying only they can answer. Every piece of text is HTML-escaped, so no
	guest text can leave a blockquote or share a line with the site's words."""
	name = html.escape(clean_name(owner) or "the owner")
	if earlier:
		quoted = (
			f"<i>Earlier:</i>\n<blockquote>{html.escape(earlier)}</blockquote>\n"
			f"<i>Now:</i>\n<blockquote>{html.escape(question)}</blockquote>"
		)
	else:
		quoted = f"<blockquote>{html.escape(question)}</blockquote>"
	return ASK_TEXT.format(
		guest=html.escape(clean_name(guest) or SOMEONE),
		quoted=quoted,
		owner=name,
		owner_mention=owner_mention or name,
	)


def run_prompt(question: str, earlier: str = "") -> str:
	"""What an allowed run sends: exactly the shown text(s), labelled as the card labels them."""
	return f"Earlier: {earlier}\nNow: {question}" if earlier else question


def mention(sender, name: str) -> str:
	"""A Telegram mention by user id (``<a href="tg://user?id=...">``), so the person is notified;
	``sender`` comes only from a link record. The name is escaped; a bad id gives the plain name."""
	shown = html.escape(clean_name(name) or "the owner")
	return (
		f'<a href="tg://user?id={sender}">{shown}</a>'
		if channels.SENDER_RE.fullmatch(str(sender or ""))
		else shown
	)


def telegram_name(agent: str, chat: str, sender, user: str | None = None) -> str:
	"""A person's Telegram name in this group (first name, and the last name when short), read
	once from the Bot API and kept 10 minutes; else their ERP full name; never a login id."""
	key = frappe.cache.make_key(f"jarvis:tgname:{agent}:{chat}:{sender}")
	try:
		cached = frappe.cache.get(key)
	except Exception:
		cached = None
	if cached:
		return cached.decode() if isinstance(cached, bytes) else str(cached)
	name = ""
	if channels.SENDER_RE.fullmatch(str(sender or "")):
		from jarvis.agents import telegram_cards

		result = telegram_cards._bot(agent, "getChatMember", {"chat_id": chat, "user_id": cint(sender)})
		member = result.get("user") if isinstance(result, dict) else None
		if isinstance(member, dict):
			first = clean_name(member.get("first_name"))
			last = clean_name(member.get("last_name"))
			name = clean_name(f"{first} {last}" if last and len(last) <= 20 else first)
	if name:
		try:
			frappe.cache.set(key, name, ex=600)
		except Exception:
			pass
		return name
	return display_name(user) if user else "the owner"


def owner_sender(account: str, owner: str) -> str | None:
	"""The owner's Telegram id on this bot, from their ACTIVE link (never from text)."""
	return frappe.db.get_value(
		channels.LINK,
		{"channel": channels.CHANNEL, "account": account, "user": owner, "status": channels.ACTIVE},
		"sender_id",
	)


MENTIONS_PER_HOUR = 6
MENTIONS_KEY = "agents_group_mentions_per_hour"


def mention_budget(agent: str, chat: str) -> bool:
	"""One owner ping spent in this group; False once ``MENTIONS_PER_HOUR`` (site config) were
	spent this hour (then the plain name is shown, no notification). Redis down: no ping."""
	key = frappe.cache.make_key(f"jarvis:tgmention:{agent}:{chat}")
	try:
		pipe = frappe.cache.pipeline()
		pipe.set(key, 0, ex=3600, nx=True)
		pipe.incr(key)
		count = pipe.execute()[-1]
	except Exception:
		return False
	return count <= conf_limit(MENTIONS_KEY, MENTIONS_PER_HOUR)


def ping(agent: str, chat: str, sender, name: str) -> str:
	"""A mention of ``sender`` when this group's hourly budget allows one, else the escaped name."""
	if channels.SENDER_RE.fullmatch(str(sender or "")) and mention_budget(agent, chat):
		return mention(sender, name)
	return html.escape(clean_name(name) or "the owner")


def owner_mention(row, account: str, chat: str) -> tuple[str, str]:
	"""``(plain name, mention HTML or the escaped name)`` of the agent's owner in this group."""
	sender = owner_sender(account, row.owner)
	name = telegram_name(row.name, chat, sender, row.owner) if sender else display_name(row.owner)
	return name, ping(row.name, chat, sender, name) if sender else html.escape(name)


def _earlier(turn) -> str:
	"""The guest's one previous message in this group in the last ``EARLIER_MIN`` minutes, when it
	fits on the card with the question (shown whole, else left out)."""
	rows = frappe.db.get_values(
		ASK,
		{
			"agent": turn.agent,
			"chat_id": turn.chat_id,
			"guest_sender_id": turn.guest_sender_id,
			"name": ["!=", turn.name],
			"creation": ["between", [add_to_date(now_datetime(), minutes=-EARLIER_MIN), now_datetime()]],
		},
		["question"],
		as_dict=True,
		order_by="creation desc",
		limit=1,
	)
	earlier = shown_question(rows[0].question) if rows else None
	if not earlier:
		return ""
	both = f"{earlier}\n{turn.question}"
	return earlier if len(both) <= QUESTION_MAX and both.count("\n") < QUESTION_LINES else ""


def _last_ask_line(agent: str, sender: str, guest: str) -> str:
	""" "This was <guest>'s last request for today." when this card uses the guest's last ask."""
	today = getdate(now_datetime())
	asked = frappe.db.count(ASK, {"agent": agent, "guest_sender_id": sender, "asked_at": [">=", today]})
	if asked + 1 >= conf_limit(ASKS_KEY, ASKS):
		return "\n" + LAST_ASK.format(guest=html.escape(clean_name(guest) or SOMEONE))
	return ""


def _send_ask(row, turn) -> bool:
	from jarvis.agents import telegram_cards

	guest = _guest_name(row.name, turn.chat_id, turn.guest_sender_id)
	token = secrets.token_urlsafe(16)
	now = now_datetime()
	_set(
		turn.name,
		status="Sending",
		guest_name=guest,
		# What the card shows is what an allowed run sends, byte for byte.
		question=turn.question,
		earlier=turn.earlier or "",
		token_hash=token_hash(token),
		asked_at=now,
		expires_at=add_to_date(now, minutes=ASK_TTL_MIN),
	)
	body = {
		"chat_id": turn.chat_id,
		"text": ask_text(
			guest,
			turn.question,
			*owner_mention(row, row.get("agent_id") or turn.account, turn.chat_id),
			earlier=turn.earlier,
		)
		+ _last_ask_line(row.name, turn.guest_sender_id, guest),
		"parse_mode": "HTML",
		"reply_markup": {
			"inline_keyboard": [
				[
					{"text": "Allow once", "callback_data": f"{NAMESPACE}:{ALLOW}:{token}"},
					{"text": "Reject", "callback_data": f"{NAMESPACE}:{REJECT}:{token}"},
				]
			]
		},
	}
	result = telegram_cards._bot(row.name, "sendMessage", body)
	message_id = result.get("message_id") if isinstance(result, dict) else None
	if not isinstance(message_id, int):
		_set(turn.name, status="Not sent")
		return False
	_set(turn.name, status="Waiting", card_message_id=str(message_id))
	return True


# --- the owner presses Allow once / Reject (``channel_allow``) -------------------------


def allow(signed_key: str, press: dict) -> dict:
	"""``{ok, action: "edit" | "reply" | "rerun", text, run?}``. ``run`` (Allow once):
	``{session_key, prompt, chat_id}`` for the plugin's turn with the grant."""
	from jarvis.agents.telegram_decide import NEUTRAL

	account, sender = press.get("account"), press.get("sender_id")
	if not _press_ok(press) or signed_key != channels.session_key_for(account, sender):
		return _reply(NEUTRAL)
	if not site_on():
		return _reply(NEUTRAL)
	ask_row = _lock_ask(token_hash(press["token"]))
	if not ask_row:
		return _release(_reply(NEUTRAL))
	row = agent_row(account)
	user = channels.linked_user_fresh(account, sender)
	here = (
		row is not None
		and ask_row.account == account
		and ask_row.chat_id == str(press["chat_id"])
		and bool(ask_row.card_message_id)
		and ask_row.card_message_id == str(cint(press["message_id"]))
	)
	if not here:
		# Another chat, a forwarded copy, another bot: the neutral line, nothing named.
		_count_refusal(ask_row.name, "place")
		return _release(_reply(NEUTRAL))
	if not (user is not None and user == row.owner and access.may_use(row.name, user)):
		# Security review: a wrong presser must not flood the group. One public line (with the
		# owner's mention) per card, only for its first refused press while it still waits and is
		# not expired; every other wrong press is answered quietly (nothing posted).
		first = (
			ask_row.status == "Waiting"
			and get_datetime(ask_row.expires_at) > now_datetime()
			and not cint(ask_row.refused_presses)
		)
		_count_refusal(ask_row.name, "presser")
		if not first:
			return _quiet()
		name, tagged = owner_mention(row, account, ask_row.chat_id)
		return _release(
			say_in_group(
				row.name, ask_row.chat_id, ONLY_OWNER.format(owner=tagged), ONLY_OWNER.format(owner=name)
			)
		)
	if ask_row.status != "Waiting":
		busy = ask_row.status in ("Sending", "Deciding")
		return _release(
			_reply("This card is busy. Try again in a moment." if busy else "This card was already answered.")
		)
	if get_datetime(ask_row.expires_at) <= now_datetime():
		_expire(ask_row)
		return _edit(EXPIRED)
	if not groups_on(row) or not active_group(account, ask_row.chat_id):
		_count_refusal(ask_row.name, "group")
		return _release(_reply(NEUTRAL))
	decided = {"decided_at": now_datetime(), "decided_by_sender": sender, "decided_by_user": user}
	if press["decision"] == REJECT:
		_set(ask_row.name, status="Rejected", **decided)
		_post(row.name, ask_row.chat_id, NO_HELP_LINE)
		return _edit(REJECTED)
	key = grant_key(account, ask_row.chat_id, ask_row.name)
	channels._write_row(key, row.owner)
	_set(
		ask_row.name,
		status="Allowed",
		grant_key=key,
		grant_expires_at=add_to_date(now_datetime(), minutes=GRANT_MIN),
		tool_calls=0,
		**decided,
	)
	return {
		"ok": True,
		"action": "rerun",
		"text": ALLOWED,
		"run": {
			"session_key": key,
			"prompt": run_prompt(ask_row.question, ask_row.get("earlier") or ""),
			"chat_id": ask_row.chat_id,
			# For the grant turn's one system line: whose access it acts with (plain, cleaned).
			"owner_name": _owner_first_name(row.owner),
		},
	}


def _press_ok(press: dict) -> bool:
	chat = str(press.get("chat_id") or "")
	return (
		press.get("channel") == channels.CHANNEL
		and channels._ids_ok(press.get("channel"), press.get("account"), press.get("sender_id"))
		and press.get("decision") in (ALLOW, REJECT)
		and isinstance(press.get("token"), str)
		and bool(TOKEN_RE.fullmatch(press["token"]))
		and press.get("is_group") in (True, 1, "1", "true")
		and bool(CHAT_RE.fullmatch(chat))
		and cint(press.get("message_id")) > 0
	)


def _lock_ask(digest: str):
	rows = frappe.db.get_values(ASK, {"token_hash": digest}, "*", as_dict=True, for_update=True, limit=1)
	return rows[0] if rows else None


# --- a guest's web search and page reads (slice 2, item 3) --------------------------------


def guest_context(key: str):
	"""``{row, owner, group, chat, sender, name}`` when ``key`` is a guest's group key now: a
	person key with NO session row (so not a linked person's), the switches on, the group
	registered, and a guest turn of this sender admitted in the last ``TURN_MIN`` minutes (the
	plugin signs with the key ``channel_group`` gave that turn). Else None. The guest's name is
	read once from the Bot API, cleaned, and kept on the turn row."""
	match = PERSON_KEY_RE.fullmatch(key or "") if isinstance(key, str) else None
	if not match or frappe.db.exists(channels.SESSION, {"session_key": key}):
		return None
	account, chat, sender = match.groups()
	row = agent_row(account)
	group = active_group(account, chat) if groups_on(row) else None
	if not group:
		return None
	turns = frappe.db.get_values(
		ASK,
		{
			"agent": row.name,
			"chat_id": chat,
			"guest_sender_id": sender,
			"creation": [">=", add_to_date(now_datetime(), minutes=-TURN_MIN)],
		},
		["name", "guest_name"],
		as_dict=True,
		order_by="creation desc",
		limit=1,
	)
	if not turns:
		return None
	name = turns[0].guest_name
	if not name:
		name = _guest_name(row.name, chat, sender)
		frappe.db.set_value(ASK, turns[0].name, "guest_name", name, update_modified=False)
	full = frappe.db.get_value(user_agents.DOCTYPE, row.name, "*", as_dict=True)
	return frappe._dict(row=full, owner=row.owner, group=group.name, chat=chat, sender=sender, name=name)


# --- the tool gate for group keys (``user_agents.tool_refusal``) ------------------------


def key_refusal(key: str, user: str) -> str | None:
	"""For ``channels.link_refusal`` on a group key: None only while the agent's switches are
	on, the group is registered, and the key still maps to ``user``: a person key's sender
	has an ACTIVE link to ``user``; a grant key is a live grant of the agent's owner. Fresh
	reads, never the cache."""
	match = PERSON_KEY_RE.fullmatch(key or "")
	grant = GRANT_KEY_RE.fullmatch(key or "") if not match else None
	if not match and not grant:
		return channels.NOT_LINKED
	account, chat = (match or grant).group(1), (match or grant).group(2)
	row = agent_row(account)
	if not groups_on(row) or not active_group(account, chat):
		return channels.NOT_LINKED
	if match:
		return None if channels.linked_user_fresh(account, match.group(3)) == user else channels.NOT_LINKED
	live = frappe.db.get_value(
		ASK,
		{
			"name": grant.group(3),
			"grant_key": key,
			"status": "Allowed",
			"grant_expires_at": [">", now_datetime()],
		},
		["name", "decided_by_sender"],
		as_dict=True,
	)
	# The owner who allowed it must still be the owner, enabled, and linked to this bot by the
	# very Telegram id that pressed Allow (fresh reads).
	ok = (
		live is not None
		and user == row.owner
		and channels.linked_user_fresh(account, live.decided_by_sender or "") == row.owner
		and cint(frappe.db.get_value("User", row.owner, "enabled"))
	)
	return None if ok else channels.NOT_LINKED


def tool_refusal(key: str, user: str, tool: str) -> str | None:
	"""The group rules on top of the channel rules (R3, R6): what never runs in a group, and
	a grant's limits (reads with the owner's rights; memory closed; ``GRANT_MAX_CALLS``
	calls, counted under the ask row lock)."""
	if tool in GROUP_CLOSED:
		return SAY.format(_closed_sentence(tool) or NOT_IN_GROUP)
	grant = GRANT_KEY_RE.fullmatch(key)
	if grant and tool in OWN_AFFAIRS:
		return SAY.format(owner_affairs(grant.group(1), grant.group(2)))
	if refusal := key_refusal(key, user):
		return refusal
	if not grant:
		return None
	if tool in GRANT_CLOSED:
		row = agent_row(grant.group(1))
		owner = clean_name(_owner_name(row, grant.group(1), grant.group(2))) if row else "The owner"
		return SAY.format(GRANT_ONLY_ERP.format(owner=owner))
	row = frappe.db.get_value(
		ASK, grant.group(3), ["name", "tool_calls", "tools_used"], as_dict=True, for_update=True
	)
	if not row or cint(row.tool_calls) >= GRANT_MAX_CALLS:
		return GRANT_DONE
	used = ((row.tools_used or "") + "\n" + tool).strip()[-2000:]
	frappe.db.set_value(
		ASK, row.name, {"tool_calls": cint(row.tool_calls) + 1, "tools_used": used}, update_modified=False
	)
	return None


def card_parts(key: str) -> tuple[str, str, str] | None:
	"""``(account, sender, chat)`` for an Approve card parked from a group key: the card goes
	to the group, and only ``sender`` may press it (a person key: that person; a grant key:
	the owner's linked Telegram id on this bot)."""
	match = PERSON_KEY_RE.fullmatch(key or "")
	if match:
		return match.group(1), match.group(3), match.group(2)
	grant = GRANT_KEY_RE.fullmatch(key or "")
	if not grant:
		return None
	account, chat = grant.group(1), grant.group(2)
	row = agent_row(account)
	if not row:
		return None
	sender = frappe.db.get_value(
		channels.LINK,
		{"channel": channels.CHANNEL, "account": account, "user": row.owner, "status": channels.ACTIVE},
		"sender_id",
	)
	return (account, sender, chat) if sender else None


def group_refusal(account: str, chat: str) -> bool:
	"""True when a card may NOT go to (or be pressed in) this group now."""
	return not (groups_on(agent_row(account)) and active_group(account, chat))


# --- closing on revoke ---------------------------------------------------------------------


def close_for(account: str, *, user: str | None = None, chat: str | None = None) -> None:
	"""A link revoked, a user disabled, the agent or its group switch off, or a group removed:
	waiting asks of this bot (of ``chat`` only, when given) are closed and live grants are
	dropped with their session rows. ``user``: only when that user owns the agent. No
	Telegram call here (a doc event); the waiting cards answer "already answered" if pressed."""
	if not account or not frappe.db.table_exists(ASK):
		return
	if user is not None:
		row = agent_row(account)
		if not row or row.owner != user:
			return
	filters = {"account": account, "status": ["in", (*WAITING_STATES, "Allowed")]}
	if chat:
		filters["chat_id"] = chat
	# system context: ask rows are server-written; the caller is a doc event or the owner's command.
	rows = frappe.get_all(ASK, filters=filters, fields=["name", "grant_key"])
	if not rows:
		return
	channels._drop_rows([r.grant_key for r in rows if r.grant_key])
	table = frappe.qb.DocType(ASK)
	frappe.qb.update(table).set(table.status, "Expired").set(table.last_refusal, "closed").where(
		table.name.isin([r.name for r in rows])
	).run()


# --- routine messages to a group (slice 2, item 1) ----------------------------------------

GROUP_OWNER_ONLY = "Only this agent's owner can send a routine to a Telegram group."
NO_SUCH_GROUP = (
	"This agent has no Telegram group by that name. Its owner turns a group on by sending /group on in it."
)
GROUP_FELL_BACK = "The Telegram group is not available now, so the message went to the owner only."


def remove_group(agent: str, group: str, user: str) -> None:
	"""The owner's Remove in the settings dialog: the group row of this agent goes ``removed``
	and its asks and grants close. Anyone else: PermissionError."""
	if not access.may_edit(agent, user):
		frappe.throw(
			frappe._("This agent was not found, or it belongs to someone else."), frappe.PermissionError
		)
	row = frappe.db.get_value(
		GROUP, {"name": group, "agent": agent}, ["name", "account", "chat_id"], as_dict=True
	)
	if not row:
		frappe.throw(frappe._("This group was not found."), frappe.DoesNotExistError)
	frappe.db.set_value(GROUP, row.name, {"status": REMOVED, "removed_at": now_datetime()})
	close_for(row.account, chat=row.chat_id)


def agent_groups(agent: str) -> list[dict]:
	"""The agent's registered groups, ``{name, title}``, newest first."""
	# system context: group rows are server-written; the caller checked who may see them.
	return frappe.get_all(
		GROUP,
		filters={"agent": agent, "status": ACTIVE},
		fields=["name", "title"],
		order_by="registered_at desc",
	)


def group_by_title(agent: str, title: str) -> str | None:
	"""The registered group of ``agent`` whose title is ``title`` (case and spaces folded)."""
	want = " ".join(str(title or "").split()).lower()
	for row in agent_groups(agent):
		if " ".join((row.title or "").split()).lower() == want and want:
			return row.name
	return None


def routine_group_refusal(agent: str, routine_owner: str, group: str) -> str | None:
	"""None when ``group`` may get ``agent``'s routine messages now: the routine's owner owns
	the agent, the switches are on, and the group is registered for this very agent."""
	row = frappe.db.get_value(user_agents.DOCTYPE, agent, ["agent_id"], as_dict=True) if agent else None
	full = agent_row(row.agent_id) if row else None
	if not full or full.owner != routine_owner:
		return GROUP_OWNER_ONLY
	if not groups_on(full):
		return NO_SUCH_GROUP
	ok = frappe.db.get_value(GROUP, {"name": group, "agent": agent, "status": ACTIVE}, "name")
	return None if ok else NO_SUCH_GROUP


def send_routine_message(routine: str, subject: str, counts: str = "") -> str | None:
	"""Also send a routine's message to its group, when it has one: ``None`` when it has none,
	``"sent"``, or ``GROUP_FELL_BACK`` (re-checked now: a removed group, a switch off or a new
	owner sends nothing to the group). OD1: the group gets the subject (the routine's title, which
	the owner set) in bold and ``counts`` (``run_reply.group_counts``: "3 drafts made.") on one
	line, never the routine's report text, record names or values; those go to the owner's bell
	and own chat. At most two lines (``telegram_layouts.group_cut``), escaped; no buttons (a press
	in a group is refused)."""
	from jarvis.agents import telegram_layouts as layout
	from jarvis.agents import telegram_out

	row = frappe.db.get_value(
		"Jarvis Routine", routine, ["agent", "routine_owner", "deliver_to_group"], as_dict=True
	)
	if not row or not row.get("deliver_to_group"):
		return None
	if routine_group_refusal(row.agent, row.routine_owner, row.deliver_to_group):
		return GROUP_FELL_BACK
	chat = frappe.db.get_value(GROUP, row.deliver_to_group, "chat_id")
	line = " ".join(str(counts or "").split())
	body = [layout.text(line)] if line else []
	lines, _more = layout.group_cut(([layout.bold(subject)] if subject and subject.strip() else []) + body)
	if not chat or not lines or not telegram_out.send(row.agent, chat, lines):
		return GROUP_FELL_BACK
	return "sent"


# --- cron -------------------------------------------------------------------------------


def expire_asks() -> int:
	"""Every 5 minutes: waiting asks past their time are closed, the card says so and the
	group gets one plain line. Returns the count."""
	# system context (scheduler): ask rows are server-written; nobody owns the sweep.
	names = frappe.get_all(
		ASK, filters={"status": "Waiting", "expires_at": ["<", now_datetime()]}, pluck="name", limit=50
	)
	done = 0
	for name in names:
		rows = frappe.db.get_values(
			ASK, {"name": name, "status": "Waiting"}, "*", as_dict=True, for_update=True
		)
		if rows:
			_expire(rows[0])
			done += 1
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release the row lock per ask
	return done


RETAIN_DAYS = 30


def purge_asks() -> int:
	"""Daily: delete ask rows older than ``RETAIN_DAYS`` that are settled (never a waiting card
	or a live grant), with the session rows of their grants. Returns the count."""
	cutoff = add_to_date(now_datetime(), days=-RETAIN_DAYS)
	# system context (scheduler): ask rows are server-written; nobody owns the purge.
	rows = frappe.get_all(
		ASK,
		filters={"creation": ["<", cutoff], "status": ["not in", (*WAITING_STATES, "Allowed")]},
		fields=["name", "grant_key"],
		limit=5000,
	)
	if not rows:
		return 0
	channels._drop_rows([r.grant_key for r in rows if r.grant_key])
	frappe.db.delete(ASK, {"name": ("in", [r.name for r in rows])})
	return len(rows)


def _expire(ask_row) -> None:
	from jarvis.agents import telegram_cards

	_set(ask_row.name, status="Expired", decided_at=now_datetime())
	if ask_row.card_message_id:
		telegram_cards.edit_message(ask_row.agent, ask_row.chat_id, ask_row.card_message_id, EXPIRED)
	_post(ask_row.agent, ask_row.chat_id, NO_HELP_LINE)


# --- Bot API and small helpers -----------------------------------------------------------


def _post(agent: str, chat: str, text: str) -> None:
	from jarvis.agents import telegram_cards

	telegram_cards._bot(agent, "sendMessage", {"chat_id": chat, "text": text})


def _chat_title(agent: str, chat: str) -> str:
	from jarvis.agents import telegram_cards

	result = telegram_cards._bot(agent, "getChat", {"chat_id": chat})
	return (result.get("title") or "") if isinstance(result, dict) else ""


def _bot_first_name(agent: str) -> str:
	from jarvis.agents import telegram_cards

	result = telegram_cards._bot(agent, "getMe", {})
	return (result.get("first_name") or "") if isinstance(result, dict) else ""


def _guest_name(agent: str, chat: str, sender: str) -> str:
	from jarvis.agents import telegram_cards

	result = telegram_cards._bot(agent, "getChatMember", {"chat_id": chat, "user_id": cint(sender)})
	member = result.get("user") if isinstance(result, dict) else None
	if not isinstance(member, dict):
		return SOMEONE
	name = " ".join(str(member.get(k) or "") for k in ("first_name", "last_name"))
	return clean_name(name) or SOMEONE


def display_name(user: str) -> str:
	"""A user's full name, cleaned (plain text, at most 40 characters)."""
	name = frappe.db.get_value("User", user, "full_name") or ""
	return clean_name(name) or "the owner"


def _owner_first_name(owner: str) -> str:
	name = frappe.db.get_value("User", owner, "first_name") or "the owner"
	return clean_name(name) or "the owner"


def _set(name: str, **values) -> None:
	frappe.db.set_value(ASK, name, values, update_modified=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- each ask step is its own fact (Telegram is outside the transaction)


def _count_refusal(name: str, why: str) -> None:
	row = frappe.db.get_value(ASK, name, "refused_presses")
	frappe.db.set_value(
		ASK, name, {"refused_presses": cint(row) + 1, "last_refusal": why}, update_modified=False
	)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the audit count outlives the refusal


def _release(out: dict) -> dict:
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release the ask row lock
	return out


def say_in_group(agent: str, chat: str, html_text: str, plain: str) -> dict:
	"""Post ``html_text`` (with a mention) in the group as the site's own message and answer the
	press with "done"; when Telegram refuses it, the plugin shows ``plain`` instead."""
	from jarvis.agents import telegram_cards

	sent = telegram_cards._bot(
		agent, "sendMessage", {"chat_id": chat, "text": html_text, "parse_mode": "HTML"}
	)
	return {"ok": False, "action": "done", "text": plain} if sent else _reply(plain)


def _quiet() -> dict:
	"""A press answered with nothing posted (the presser sees no change)."""
	return _release({"ok": False, "action": "done", "text": "This button cannot be used here."})


def _reply(text: str) -> dict:
	return {"ok": False, "action": "reply", "text": text}


def _edit(text: str) -> dict:
	return {"ok": True, "action": "edit", "text": text}
