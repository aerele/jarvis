"""Channel identity: which Jarvis user a Telegram sender is, per agent bot (F6).

Each user agent may have its own Telegram bot. The agent server routes a direct
message to the agent with the session key ``agent:<agent_id>:telegram:direct:<sender>``
and, before the model reads the message, asks this site (plugin-signed, see
``jarvis.api.channel_session``) who the sender is. Only a sender with an active
``Jarvis Channel Link`` who may use the agent and passes the admission door gets a
``Jarvis Chat Session`` row for that key, so every tool call runs as that person. Any
other sender gets the link hint and no row: ``call_tool`` then refuses the key.

A person links a Telegram account with a one-time code: ``start_link`` makes an
8 character code (stored only as its sha256, 10 minutes, single use) and the person
sends ``/link <code>`` to the agent's bot. ``channel_link_claim`` counts the try in
Redis BEFORE it compares the hash (at most 5 per sender per hour, and at most 50 failed claims per bot per hour).

The sender to user lookup is cached in Redis for at most 5 minutes; the link table
stays the source of truth. The cache never decides access on its own: every message
passes ``door.admit`` (fresh ``may_use``, plan gate, budget), and every tool call
passes ``tool_refusal`` (fresh ``may_use`` plus a fresh read of the link row and the
agent's ``telegram_enabled``; never the cache). Unlink, a revoked link, a
disabled user, an unshare and a switched off or deleted agent delete the sender's
session rows and the cache entry at once.
"""

from __future__ import annotations

import hashlib
import re
import secrets

import frappe
import requests
from frappe import _
from frappe.utils import add_to_date, cint, get_datetime, now_datetime, strip_html
from redis.exceptions import RedisError

from jarvis.agents import access
from jarvis.chat import user_agents

CHANNEL = "telegram"
LINK = "Jarvis Channel Link"
CODE = "Jarvis Channel Link Code"
SESSION = "Jarvis Chat Session"
AGENT = user_agents.DOCTYPE
ACTIVE = "active"
REVOKED = "revoked"

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LEN = 8
CODE_TTL_MIN = 10
MAX_TRIES = 5
TRIES_TTL_SEC = 3600
# Failed claims per bot (account) per hour: a flood guard only, far above what real people
# do (each sender has its own limit of MAX_TRIES). Past it every claim on that bot is
# refused for the rest of the hour, so a few strangers can never reach it by themselves.
MAX_ACCOUNT_TRIES = 500
MAX_HINT = 200
LINK_CACHE_TTL_SEC = 300
# The link lookup may be cleared at any time (the table is the truth). The try counter
# is listed in ``persistent_cache_keys`` so the 5-minute full cache clear keeps it.
LINK_CACHE = "jarvis:chlink:{channel}:{account}:{sender}"
TRIES_KEY = "jarvis:chlink_tries:{channel}:{account}:{sender}"
# Same persistent prefix as the sender counter, so the 5-minute clear keeps it too.
ACCOUNT_TRIES_KEY = "jarvis:chlink_tries:{channel}:{account}"

TOKEN_RE = re.compile(r"^[0-9]{1,20}:[A-Za-z0-9_-]{20,100}\Z")
# A Telegram user id is a positive number.
SENDER_RE = re.compile(r"^[1-9][0-9]{0,19}\Z")
# The one shape of a Telegram direct message key (use ``fullmatch``). Id regexes end in
# ``\Z``: ``$`` would accept a trailing newline.
TELEGRAM_KEY_RE = re.compile(r"agent:(agent-u-[0-9a-f]{10}):telegram:direct:([1-9][0-9]{0,19})")
BOT_API = "https://api.telegram.org/bot{token}/{method}"
BOT_API_TIMEOUT_S = 10
MAX_TEXT = 4096

HINT = (
	"Link your Telegram to Jarvis first. In Jarvis, open this agent, choose Link Telegram, "
	"and send the code here."
)
BAD_CODE = "This code is not valid or has expired. In Jarvis, choose Link Telegram again to get a new code."
TOO_MANY = "Too many tries. Try again in {0} minutes, then get a new code in Jarvis."
LINKED = "Your Telegram is linked to Jarvis. Send your message again."
NOT_LINKED = (
	"This Telegram account is not linked to Jarvis now, so this agent cannot act. Link it again in Jarvis."
)


# --- keys and lookups -----------------------------------------------------------


def session_key_for(account: str, sender_id: str) -> str:
	"""The agent server's direct message key for one sender of one agent bot."""
	return f"agent:{account}:{CHANNEL}:direct:{sender_id}"


def link_cache_key(channel: str, account: str, sender_id: str) -> str:
	return frappe.cache.make_key(LINK_CACHE.format(channel=channel, account=account, sender=sender_id))


def tries_key(channel: str, account: str, sender_id: str) -> str:
	return frappe.cache.make_key(TRIES_KEY.format(channel=channel, account=account, sender=sender_id))


def account_tries_key(channel: str, account: str) -> str:
	return frappe.cache.make_key(ACCOUNT_TRIES_KEY.format(channel=channel, account=account))


def linked_user(channel: str, account: str, sender_id: str) -> str | None:
	"""The user an active link maps this sender to, or None. Cached in Redis."""
	if not _ids_ok(channel, account, sender_id):
		return None
	key = link_cache_key(channel, account, sender_id)
	cached = frappe.cache.get(key)
	if cached:
		return cached.decode() if isinstance(cached, bytes) else str(cached)
	user = frappe.db.get_value(
		LINK, {"channel": channel, "account": account, "sender_id": sender_id, "status": ACTIVE}, "user"
	)
	if user:
		frappe.cache.set(key, user, ex=LINK_CACHE_TTL_SEC)
	return user or None


def forget(channel: str, account: str, sender_id: str) -> None:
	frappe.cache.delete(link_cache_key(channel, account, sender_id))


def sender_of_key(session_key: str) -> tuple[str, str] | None:
	"""``(account, sender_id)`` of a Telegram direct message key, else None."""
	match = TELEGRAM_KEY_RE.fullmatch(session_key) if isinstance(session_key, str) else None
	return (match.group(1), match.group(2)) if match else None


def linked_user_fresh(account: str, sender_id: str) -> str | None:
	"""The user of the ACTIVE link of this sender on this bot, read fresh (never the cache)."""
	if not _ids_ok(CHANNEL, account, sender_id):
		return None
	return frappe.db.get_value(
		LINK, {"channel": CHANNEL, "account": account, "sender_id": sender_id, "status": ACTIVE}, "user"
	)


def link_refusal(session_key: str, user: str) -> str | None:
	"""For ``tool_refusal``, on a channel key: a sentence unless the key is a valid
	Telegram key, the agent has Telegram on, and the sender has an ACTIVE link to ``user``
	now. Both are read fresh (two indexed reads), never from the 5-minute cache, so a link
	revoked or deleted in Desk, or Telegram switched off, stops the very next tool call.
	A group key (Amendments 29) is checked by ``telegram_groups.key_refusal``."""
	parts = sender_of_key(session_key)
	if parts is None:
		from jarvis.agents import telegram_groups

		if telegram_groups.is_group_key(session_key):
			return telegram_groups.key_refusal(session_key, user)
		return NOT_LINKED
	account, sender_id = parts
	if not cint(frappe.db.get_value(AGENT, {"agent_id": account}, "telegram_enabled")):
		return NOT_LINKED
	linked = frappe.db.get_value(
		LINK, {"channel": CHANNEL, "account": account, "sender_id": sender_id, "status": ACTIVE}, "user"
	)
	return None if linked == user else NOT_LINKED


# --- the plugin's two calls -------------------------------------------------------


def channel_session(session_key: str, channel: str, account: str, sender_id: str) -> dict:
	"""``{linked: True}`` after writing the session row for ``session_key``, or
	``{linked: False, hint}`` with no row. ``session_key`` comes from the signed request
	and must be this sender's own key, so a sender can never claim another key."""
	if not _ids_ok(channel, account, sender_id) or session_key != session_key_for(account, sender_id):
		return {"linked": False, "hint": HINT}
	user = linked_user(channel, account, sender_id)
	if not user:
		_drop_rows([session_key])
		return {"linked": False, "hint": HINT}
	agent = frappe.db.get_value(
		AGENT, {"agent_id": account}, ["name", "telegram_enabled", user_agents.ADDON_FILES], as_dict=True
	)
	if not agent or not cint(agent.telegram_enabled):
		_drop_rows([session_key])
		return {"linked": False, "hint": _("This agent is not set up for Telegram now.")}
	refusal = _admit(agent.name, user)
	if refusal and refusal.not_ready:
		# F6: the row stays (a turn of this sender may still be running on it). The plugin
		# answers every refused message with ``hint``; ``silent`` asks it to say nothing for
		# the messages after the first within ``NOT_READY_TELL_S`` (a plugin that does not
		# know the key still sends the hint).
		return {"linked": False, "hint": str(refusal), "silent": not tell_not_ready(agent.name, sender_id)}
	if refusal:
		_drop_rows([session_key])
		return {"linked": False, "hint": str(refusal)}
	_write_row(session_key, user)
	# Amendments 31: whether files may come and go in this chat (the plugin's per-turn line).
	from jarvis.agents import channel_files

	return {
		"linked": True,
		"files": user_agents.addon_on(agent, user_agents.ADDON_FILES),
		# Amendments 33: the site can turn a voice message into text now.
		"voice": channel_files.voice_ready(),
	}


def channel_link_claim(code: str, channel: str, account: str, sender_id: str) -> dict:
	"""Link this sender to the person who made ``code``. ``{ok, message}``; the message
	is shown to the sender. The try is counted before any compare."""
	if not _ids_ok(channel, account, sender_id):
		return {"ok": False, "message": BAD_CODE}
	if _account_blocked(channel, account):
		return {"ok": False, "message": _too_many(account_tries_key(channel, account))}
	if _count_try(channel, account, sender_id) > MAX_TRIES:
		return {"ok": False, "message": _too_many(tries_key(channel, account, sender_id))}
	out = _claim(code, channel, account, sender_id)
	if not out["ok"] and out["message"] == BAD_CODE:
		_count_account_failure(channel, account)
	return out


def _claim(code: str, channel: str, account: str, sender_id: str) -> dict:
	value = str(code or "").strip().upper()
	if len(value) != CODE_LEN or not set(value) <= set(CODE_ALPHABET):
		return {"ok": False, "message": BAD_CODE}
	# system context: the code row is System Manager only; the hash is the proof.
	row = frappe.db.get_value(
		CODE,
		{"code_hash": _hash(value)},
		["name", "user", "agent", "expires_at", "used_at"],
		as_dict=True,
		for_update=True,
	)
	if not row or row.used_at or get_datetime(row.expires_at) < now_datetime():
		return {"ok": False, "message": BAD_CODE}
	agent = frappe.db.get_value(AGENT, row.agent, ["name", "agent_id", "telegram_enabled"], as_dict=True)
	if not agent or agent.agent_id != account or not cint(agent.telegram_enabled):
		return {"ok": False, "message": BAD_CODE}
	if not access.may_use(agent.name, row.user):
		return {"ok": False, "message": _("You cannot use this agent. Ask its owner to share it with you.")}
	frappe.db.set_value(CODE, row.name, "used_at", now_datetime(), update_modified=False)
	_upsert_link(channel, account, sender_id, row.user)
	frappe.cache.delete(tries_key(channel, account, sender_id))
	return {"ok": True, "message": LINKED}


# --- the person's own endpoints ----------------------------------------------------


def start_link(agent_name: str, user: str) -> dict:
	"""A fresh link code for ``user`` on agent ``agent_name``: ``{code, expires_at,
	bot_username}``. Older unused codes of the same person and agent are dropped."""
	user_agents.require_enabled()
	if not access.may_use(agent_name, user):
		frappe.throw(
			_("You cannot use this agent. Ask its owner to share it with you."), frappe.PermissionError
		)
	row = frappe.db.get_value(
		AGENT, agent_name, ["name", "telegram_enabled", "telegram_bot_username"], as_dict=True
	)
	token = _token(agent_name)
	if not cint(row.telegram_enabled) or not token:
		frappe.throw(_("Telegram is not turned on for this agent. Its owner can turn it on."))
	# system context: codes are System Manager only; the caller passed may_use above.
	frappe.db.delete(CODE, {"user": user, "agent": agent_name, "used_at": ("is", "not set")})
	code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))
	expires = add_to_date(now_datetime(), minutes=CODE_TTL_MIN)
	doc = frappe.new_doc(CODE)
	doc.update({"code_hash": _hash(code), "user": user, "agent": agent_name, "expires_at": expires})
	doc.insert(ignore_permissions=True)
	return {
		"code": code,
		"expires_at": str(expires),
		"bot_username": row.telegram_bot_username or _bot_username(agent_name, token),
	}


def unlink(agent_name: str, user: str) -> dict:
	"""Revoke ``user``'s links to this agent's bot; their next message gets the hint."""
	agent_id = frappe.db.get_value(AGENT, agent_name, "agent_id")
	if not agent_id:
		frappe.throw(_("This agent was not found."), frappe.PermissionError)
	revoke(_links({"account": agent_id, "user": user}))
	return {"agent": agent_name, "linked": False}


def is_linked(agent_id: str, user: str) -> bool:
	"""For the agent card: does ``user`` have an active link to this agent's bot."""
	return bool(
		frappe.db.exists(LINK, {"channel": CHANNEL, "account": agent_id, "user": user, "status": ACTIVE})
	)


# --- outbound ----------------------------------------------------------------------


def send(user: str, agent: str, text: str, *, subject: str | None = None) -> bool:
	"""Send ``text`` to ``user``'s linked Telegram chat through agent ``agent``'s bot, as the
	site's own notice: ``subject`` in bold, then the text one line each (HTML, escaped, plain
	text when Telegram refuses it; ``telegram_out``). True when Telegram accepted it. False
	(never raises) when the person may not use the agent, has no link, the bot is off, or the
	call failed. The token is part of the URL, so no error text or traceback of the call is
	ever logged."""
	from jarvis.agents import telegram_layouts as layout
	from jarvis.agents import telegram_out

	try:
		row = frappe.db.get_value(AGENT, agent, ["name", "agent_id", "telegram_enabled"], as_dict=True)
		if not row or not cint(row.telegram_enabled) or not access.may_use(row.name, user):
			return False
		chat = telegram_out.chat_of(row.name, user)
		body = [layout.text(line) for line in str(text or "").splitlines() if line.strip()]
		if not chat or not body:
			return False
		lines = ([layout.bold(subject)] if subject and subject.strip() else []) + body
		return bool(telegram_out.send(row.name, chat[1], lines))
	except Exception as exc:
		frappe.log_error(
			title="Jarvis: Telegram send failed",
			message=f"agent={agent} kind={type(exc).__name__}",
		)
		return False


# --- the card ----------------------------------------------------------------------


def validate_card(doc) -> None:
	"""``Jarvis User Agent.validate``: a new bot token has the BotFather shape and is
	not another agent's; Telegram on needs a token. The token never enters a message."""
	new = doc.get("telegram_bot_token")
	if new and not doc.is_dummy_password(new):
		if not TOKEN_RE.fullmatch(str(new).strip()):
			frappe.throw(_("The Telegram bot token is not valid. Copy it again from BotFather."))
		doc.telegram_bot_token = str(new).strip()
		if _token_in_use(doc.telegram_bot_token, doc.name):
			frappe.throw(_("Another agent uses this Telegram bot. Each agent needs its own bot."))
		doc.flags.telegram_token_changed = True
	if cint(doc.get("telegram_enabled")) and not new and not (not doc.is_new() and _token(doc.name)):
		frappe.throw(_("Add the Telegram bot token from BotFather first."))


def telegram_payload(row) -> dict | None:
	"""The sync ``telegram`` key for an enabled agent row, or None (key left out)."""
	if not cint(row.get("enabled")) or not cint(row.get("telegram_enabled")):
		return None
	token = _token(row.get("name"))
	if not token or not TOKEN_RE.fullmatch(token):
		return None
	return {"token": token, "account": row.get("agent_id")}


# --- doc_events (cleanup; access is still checked fresh on every call) --------------


def on_link_change(doc, method=None) -> None:
	"""``Jarvis Channel Link`` on_update / on_trash: whatever changed the row (Desk edit,
	status set to revoked, delete), drop the session rows and the cached lookup of its
	sender, and of the sender it had before an edit. The cache is also read-through only
	for the plugin's session call; the per tool call check reads the row fresh."""
	pairs = {(doc.channel, doc.account, doc.sender_id)}
	before = doc.get_doc_before_save() if not doc.is_new() else None
	if before:
		pairs.add((before.channel, before.account, before.sender_id))
	_drop_rows([session_key_for(account, sender) for _channel, account, sender in pairs])
	for channel, account, sender in pairs:
		forget(channel, account, sender)
	if doc.status != ACTIVE or method == "on_trash" or (before and before.user != doc.user):
		# Amendments 29: the owner's asks and grants in groups end with the link.
		_close_group_asks({(before or doc).account, doc.account}, {(before or doc).user, doc.user})


def purge_link_codes() -> None:
	"""Daily: delete link codes used, or expired, more than a day ago."""
	cutoff = add_to_date(now_datetime(), days=-1)
	table = frappe.qb.DocType(CODE)
	# system context (scheduler): code rows are System Manager only and no person owns the purge.
	frappe.qb.from_(table).delete().where((table.used_at < cutoff) | (table.expires_at < cutoff)).run()


def on_user_update(doc, method=None) -> None:
	"""A disabled user: drop their channel session rows and cached lookups."""
	if cint(doc.get("enabled")):
		return
	# system context: every link row of this person, whoever reads them.
	revoke(_links({"user": doc.name}), keep_links=True)


def on_agent_update(doc, method=None) -> None:
	"""An agent change (unshare, switched off, Telegram off, new token): drop the
	sessions and cached lookups of every linked person who may not use it now."""
	if doc.flags.get("telegram_token_changed"):
		frappe.db.set_value(AGENT, doc.name, "telegram_bot_username", None, update_modified=False)
	changed = getattr(doc, "has_value_changed", None)
	if cint(doc.get("telegram_enabled")) and (
		doc.flags.get("telegram_token_changed")
		or (callable(changed) and (changed("agent_name") or changed("telegram_enabled")))
	):
		# The bot's display name follows the agent's name (owner, 2026-12-02), best effort, after commit.
		frappe.enqueue(
			"jarvis.agents.channels.sync_bot_name", agent=doc.name, queue="short", enqueue_after_commit=True
		)
	if (
		not cint(doc.get("enabled"))
		or not cint(doc.get("telegram_enabled"))
		or not cint(doc.get("telegram_groups"))
	):
		# Amendments 29: no group asks or grants outlive the agent's switches.
		from jarvis.agents import telegram_groups

		telegram_groups.close_for(doc.agent_id)
	links = _links({"account": doc.agent_id})
	if not links:
		return
	off = not cint(doc.get("enabled")) or not cint(doc.get("telegram_enabled"))
	for link in links:
		forget(link.channel, link.account, link.sender_id)
	revoke([lk for lk in links if off or not access.may_use(doc.name, lk.user)], keep_links=True)


def on_agent_trash(doc, method=None) -> None:
	"""A deleted agent: revoke its links and drop its codes (they link to the row)."""
	revoke(_links({"account": doc.agent_id}))
	frappe.db.delete(CODE, {"agent": doc.name})


def revoke(links: list, *, keep_links: bool = False) -> None:
	"""Delete the session rows of these links' senders and their cached lookups; mark
	the links revoked unless ``keep_links`` (a disabled user keeps a link that works
	again once re-enabled, still behind the door)."""
	if not links:
		return
	_drop_rows([session_key_for(lk.account, lk.sender_id) for lk in links])
	for lk in links:
		forget(lk.channel, lk.account, lk.sender_id)
	_close_group_asks({lk.account for lk in links}, {lk.user for lk in links})
	if not keep_links:
		table = frappe.qb.DocType(LINK)
		frappe.qb.update(table).set(table.status, REVOKED).where(
			table.name.isin([lk.name for lk in links])
		).run()


# --- internals ---------------------------------------------------------------------


def _ids_ok(channel, account, sender_id) -> bool:
	return (
		channel == CHANNEL
		and isinstance(account, str)
		and bool(user_agents.ID_RE.fullmatch(account))
		and isinstance(sender_id, str)
		and bool(SENDER_RE.fullmatch(sender_id))
	)


def _hash(code: str) -> str:
	return hashlib.sha256(code.encode()).hexdigest()


def _bump(key: str) -> int:
	"""Count one event under ``key`` for ``TRIES_TTL_SEC``. The TTL is set with the key in
	one MULTI/EXEC block (``SET key 0 EX ttl NX``, then ``INCR``), so a crash cannot leave a
	counter without a TTL, as in ``door.py``. Redis down: fail closed (over every limit)."""
	try:
		pipe = frappe.cache.pipeline()
		pipe.set(key, 0, ex=TRIES_TTL_SEC, nx=True)
		pipe.incr(key)
		return pipe.execute()[-1]
	except RedisError:
		return MAX_ACCOUNT_TRIES + MAX_TRIES + 1


def _count_try(channel, account, sender_id) -> int:
	return _bump(tries_key(channel, account, sender_id))


def _account_blocked(channel, account) -> bool:
	"""True once this bot has had ``MAX_ACCOUNT_TRIES`` failed claims in the hour (the flood
	guard; one sender is limited by its own counter, ``MAX_TRIES``)."""
	try:
		raw = frappe.cache.get(account_tries_key(channel, account))
		raw = raw.decode() if isinstance(raw, bytes) else raw
		return cint(raw) >= MAX_ACCOUNT_TRIES
	except RedisError:
		return True


def _too_many(key: str) -> str:
	"""The refusal sentence, with the minutes left on the counter ``key`` (a full hour
	when Redis cannot say)."""
	try:
		left = cint(frappe.cache.ttl(key))
	except RedisError:
		left = 0
	minutes = -(-left // 60) if left > 0 else TRIES_TTL_SEC // 60
	return _(TOO_MANY).format(minutes)


def _count_account_failure(channel, account) -> None:
	_bump(account_tries_key(channel, account))


class Refusal(str):
	"""A refusal sentence. ``not_ready``: the agent is not on the runtime now (Pending or
	Failed), a state that passes by itself or by the owner's Retry sync: the sender's session
	row stays (a turn already running on it keeps its tools, F6) and the words are said once
	per chat per ``NOT_READY_TELL_S`` (``tell_not_ready``)."""

	not_ready = False


# Owner-facing words (ASSUMED, round 2): a Telegram person cannot press Retry sync.
UPDATING = "This agent is updating. Try again in a minute."
NOT_AVAILABLE = "This agent cannot answer right now. Try again later."
NOT_READY_TELL_S = 600


def _admit(agent_name: str, user: str) -> Refusal | None:
	"""``door.admit`` as one channel message; the refusal sentence, or None.

	Then the web chat's sync check (``user_agents.refuse_unusable``, as ``refuse_send``): an
	agent whose current settings are not on the runtime (Pending or Failed) takes no message,
	so a Telegram turn never runs on a tool list the site has taken back (a pool change that
	removed the goal tools, say). The run it counted is given back. Pending reads ``UPDATING``;
	Failed reads the web chat's sentence for the owner (who can press Retry sync) and
	``NOT_AVAILABLE`` for anyone else."""
	from jarvis.agents import door

	try:
		receipt = door.admit(agent_name, user, kind="channel")
	except (frappe.PermissionError, frappe.ValidationError) as exc:
		return Refusal(_refusal(exc))
	# The counted run is given back on every way out but admission (F7: a DB error too).
	admitted = False
	try:
		row = frappe.db.get_value(AGENT, agent_name, ["enabled", "sync_status", "owner"], as_dict=True)
		user_agents.refuse_unusable(row or frappe._dict())
		admitted = True
	except user_agents.UserAgentNotReadyError:
		frappe.clear_messages()
		return _not_ready(_(UPDATING))
	except user_agents.UserAgentOffError as exc:
		return Refusal(_refusal(exc))
	except user_agents.UserAgentUnavailableError as exc:
		text = _refusal(exc) if row and row.owner == user else _(NOT_AVAILABLE)
		return _not_ready(text)
	finally:
		if not admitted:
			door.refund(receipt)
	return None


def _not_ready(text: str) -> Refusal:
	out = Refusal(text)
	out.not_ready = True
	return out


def tell_not_ready(agent_name: str, chat: str) -> bool:
	"""Whether a not-ready refusal is said in this chat now: once per ``NOT_READY_TELL_S``
	per agent and chat. Redis down: said."""
	key = frappe.cache.make_key(f"jarvis:tg_not_ready:{agent_name}:{chat}")
	try:
		return bool(frappe.cache.set(key, 1, ex=NOT_READY_TELL_S, nx=True))
	except RedisError:
		return True


def _refusal(exc: Exception) -> str:
	frappe.clear_messages()
	# The text may hold HTML (frappe.throw): send plain, short words only.
	text = " ".join(strip_html(str(exc)).split())[:MAX_HINT]
	return text or _("This agent cannot run right now. Try again later.")


def _write_row(session_key: str, user: str) -> None:
	"""Create or refresh the key -> user row ``call_tool`` resolves. The device id is
	the site's current pairing, so the stale-pairing check passes; a relink to another
	person rewrites ``user``."""
	device = (frappe.db.get_single_value("Jarvis Settings", "chat_device_id") or "").strip()
	name = frappe.db.get_value(SESSION, {"session_key": session_key}, "name")
	if name:
		frappe.db.set_value(
			SESSION, name, {"user": user, "chat_device_id": device, "last_seen_at": now_datetime()}
		)
		return
	# system context: the signed plugin call has no Frappe user; the link decided who.
	doc = frappe.new_doc(SESSION)
	doc.update(
		{
			"session_key": session_key,
			"user": user,
			"chat_device_id": device,
			"created_at": now_datetime(),
			"last_seen_at": now_datetime(),
		}
	)
	doc.insert(ignore_permissions=True)


def _close_group_asks(accounts: set, users: set) -> None:
	from jarvis.agents import telegram_groups

	for account in accounts:
		for user in users:
			telegram_groups.close_for(account, user=user)


def _drop_rows(keys: list[str]) -> None:
	if keys:
		frappe.db.delete(SESSION, {"session_key": ("in", keys)})


def _upsert_link(channel, account, sender_id, user) -> None:
	"""One link per sender (the unique index), one active link per person and bot."""
	others = [lk for lk in _links({"account": account, "user": user}) if lk.sender_id != sender_id]
	revoke(others)
	name = frappe.db.get_value(LINK, {"channel": channel, "account": account, "sender_id": sender_id}, "name")
	values = {"user": user, "status": ACTIVE, "linked_at": now_datetime()}
	if name:
		frappe.db.set_value(LINK, name, values)
	else:
		# system context: link rows are System Manager only; the code proved the person.
		doc = frappe.new_doc(LINK)
		doc.update({"channel": channel, "account": account, "sender_id": sender_id, **values})
		doc.insert(ignore_permissions=True)
	# A relink to another person must not keep the old person's session row.
	_drop_rows([session_key_for(account, sender_id)])
	forget(channel, account, sender_id)


def _links(filters: dict) -> list:
	# system context: link rows are System Manager only; the callers decide who may act.
	return frappe.get_all(
		LINK,
		filters={"channel": CHANNEL, "status": ACTIVE, **filters},
		fields=["name", "channel", "account", "sender_id", "user"],
	)


def _token(agent_name) -> str:
	if not agent_name:
		return ""
	from frappe.utils.password import get_decrypted_password

	return (
		get_decrypted_password(AGENT, agent_name, "telegram_bot_token", raise_exception=False) or ""
	).strip()


def _token_in_use(token: str, own_name: str | None) -> bool:
	# system context: a bot token may serve one agent only, whoever owns the others.
	for name in frappe.get_all(AGENT, filters={"name": ("!=", own_name or "")}, pluck="name"):
		if _token(name) == token:
			return True
	return False


BOT_NAME_MAX = 64
BOT_SHORT_MAX = 120


def sync_bot_name(agent: str) -> str | None:
	"""Background job: set the agent's bot display name to the agent's name (Bot API ``setMyName``,
	at most 64 characters) and its short description to "<name>, a Jarvis agent." Best effort:
	Telegram limits how often a name may change; on any refusal the old name stays and one Error
	Log line says so (never the token). Stores the name Telegram now shows (``getMyName``). The
	@username never changes (BotFather owns it). Returns the stored name, or None."""
	row = frappe.db.get_value(AGENT, agent, ["name", "agent_name", "telegram_enabled"], as_dict=True)
	if not row or not cint(row.telegram_enabled):
		return None
	token = _token(agent)
	if not token or not TOKEN_RE.fullmatch(token):
		return None
	name = " ".join(str(row.agent_name or "").split())[:BOT_NAME_MAX]
	if not name:
		return None
	ok = _bot_call(token, "setMyName", {"name": name})
	_bot_call(
		token, "setMyShortDescription", {"short_description": f"{name}, a Jarvis agent."[:BOT_SHORT_MAX]}
	)
	if ok is None:
		frappe.log_error(title="Jarvis: Telegram bot name not changed", message=f"agent={agent}")
	shown = _bot_call(token, "getMyName", {})
	current = shown.get("name") if isinstance(shown, dict) else None
	if isinstance(current, str):
		current = current[:BOT_NAME_MAX]
		frappe.db.set_value(AGENT, agent, "telegram_bot_name", current, update_modified=False)
		return current
	return None


def _bot_call(token: str, method: str, body: dict):
	"""The Bot API ``result`` or None (never raises, never logs the URL or the token)."""
	try:
		resp = requests.post(BOT_API.format(token=token, method=method), json=body, timeout=BOT_API_TIMEOUT_S)
		data = resp.json() if resp.status_code == 200 else None
		return data.get("result") if isinstance(data, dict) and data.get("ok") else None
	except Exception:
		return None


def _bot_username(agent_name: str, token: str) -> str:
	"""The bot's @username from the Bot API ``getMe``, stored on the card. "" when the
	call fails (the link still works; the page then shows no bot name)."""
	try:
		resp = requests.get(BOT_API.format(token=token, method="getMe"), timeout=BOT_API_TIMEOUT_S)
		username = (
			((resp.json() or {}).get("result") or {}).get("username") if resp.status_code == 200 else ""
		)
	except Exception:
		return ""
	username = username if isinstance(username, str) and re.fullmatch(r"[A-Za-z0-9_]{5,64}", username) else ""
	if username:
		frappe.db.set_value(AGENT, agent_name, "telegram_bot_username", username, update_modified=False)
	return username
