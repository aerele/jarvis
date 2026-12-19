"""Warm a fresh chat's agent session while the new-chat loader shows.

A new chat's first reply pays a cold start: the gateway creates the session, starts
one Claude CLI process for it and writes the prompt cache (measured 12-13 s to the
first reply, 4.5 s once warm; ~/jarvis-storage/reports/2026-12-16-chat-latency-why-slow.md).
When the SPA opens an empty chat it calls ``start``; a job mints that chat's REAL
session (the same ``_ensure_session_key`` call prepare makes), then sends one tiny
hidden turn and waits for its final event. The first real turn then reuses the live
process and the warm cache.

Only on the Claude plan: there the warm process IS the one the real turn reuses, so the
cost is one short turn. On API-key models nothing is reused, so it stays off. Off by
default per site (``jarvis_chat_warmup`` in site_config).

State lives in Redis only: nothing a user sees depends on it surviving a flush.
"""

import time
import uuid

import frappe

from jarvis.permissions import require_jarvis_access

CONV = "Jarvis Conversation"
CONF_FLAG = "jarvis_chat_warmup"
CONF_MAX = "jarvis_chat_warmup_max"
DEFAULT_MAX = 3  # warm-but-unused chats per site; each holds a ~290 MB Claude process
FRESH_S = 600  # measured: warmth is gone after ~10 min idle
STATE_TTL_S = 1800  # the gateway closes an idle Claude process after 30 min
WARM_TIMEOUT_S = 45
JOB_TIMEOUT_S = WARM_TIMEOUT_S + 30
# A lost or killed job never writes "failed"; this TTL ends "warming" on its own,
# so a first message is never skipped by prepare for longer than this.
WARMING_TTL_S = JOB_TIMEOUT_S + 15
ACTIVE_KEY = "jarvis:chat:warmup:active"
WARM_MESSAGE = "(Automatic session start, not from the user.) Reply with only: ok"

OFF, WARMING, READY, STALE, FAILED = "off", "warming", "ready", "stale", "failed"
# An agent's first chat opened while the agent is still being sent to the runtime: nothing to
# warm yet. The sync job starts the warm-up the moment the agent is Synced (user_agent_sync).
SYNCING = "syncing"


@frappe.whitelist(methods=["POST"])
def start(conversation: str) -> dict:
	"""Begin warming the caller's empty chat. Returns ``{"state": off|warming|ready}``.
	``off`` means: no loader, chat as usual."""
	require_jarvis_access()
	warm = Warmup.owned(conversation)
	return _answer(warm, warm.start())


@frappe.whitelist(methods=["POST"])
def status(conversation: str) -> dict:
	require_jarvis_access()
	warm = Warmup.owned(conversation)
	state = warm.state()
	# Read here, not in ``state()``: the prepare hook asks that on every offer and tool receipt.
	return _answer(warm, SYNCING if state == OFF and warm._syncing() else state)


def _answer(warm: "Warmup", state: str) -> dict:
	"""``pushed`` (while syncing): the push job has started, for the loader's stage lines."""
	out = {"state": state}
	if state == SYNCING:
		from jarvis.chat.user_agent_sync import push_started

		out["pushed"] = push_started()
	return out


def run(conversation: str, user: str) -> None:
	"""RQ job body (queue ``long``)."""
	Warmup(conversation).warm(user)


def is_warming(conversation: str) -> bool:
	"""Prepare hook: a first message sent mid-warm is left for the pump to offer again."""
	return bool(conversation) and Warmup(conversation).state() == WARMING


class Warmup:
	def __init__(self, conversation: str):
		self.conversation = conversation
		self.cache = frappe.cache()
		self.key = f"jarvis:chat:warmup:{conversation}"

	@classmethod
	def owned(cls, conversation: str) -> "Warmup":
		owner = frappe.db.get_value(CONV, conversation, "owner")
		if owner != frappe.session.user:
			raise frappe.PermissionError
		return cls(conversation)

	def state(self) -> str:
		# expires=True skips frappe.local.cache, so a poll loop sees fresh values.
		rec = self.cache.get_value(self.key, expires=True) or {}
		st = rec.get("state") or OFF
		if st == READY and time.time() - rec.get("at", 0) > FRESH_S:
			return STALE
		return st

	def _syncing(self) -> bool:
		"""The thread's agent has never reached the runtime and is being sent now."""
		from jarvis.chat import user_agents

		agent_id = (self._conv() or {}).get("user_agent")
		return bool(agent_id and user_agents.first_sync_pending_id(agent_id))

	def start(self, user: str | None = None, after_commit: bool = True) -> str:
		if self._syncing():
			return SYNCING
		if not _enabled():
			return OFF
		current = self.state()
		if current in (WARMING, READY):
			return current
		if not self._is_blank_chat() or not _runs_on_claude_plan(self._conv()) or _at_cap():
			return OFF
		# One warm per chat even under a burst of tabs: SET NX is the claim.
		claim = self.cache.make_key(f"{self.key}:claim")
		if not self.cache.set(claim, "1", ex=WARM_TIMEOUT_S + 15, nx=True):
			return WARMING
		self._set(WARMING)
		# Counted at claim time, so a burst of new chats cannot all pass the cap.
		self.cache.hset(ACTIVE_KEY, self.conversation, time.time())
		frappe.enqueue(
			"jarvis.chat.new_chat_warmup.run",
			queue="long",
			timeout=JOB_TIMEOUT_S,
			job_id=f"jarvis-chat-warmup::{self.conversation}",
			deduplicate=True,
			# An agent thread is warmed in the request that inserts it: the job must see the row.
			enqueue_after_commit=after_commit,
			conversation=self.conversation,
			user=user or frappe.session.user,
		)
		return WARMING

	def warm(self, user: str) -> None:
		try:
			ok = self._send_warm_turn(user)
		except Exception:
			frappe.log_error(title="jarvis.chat.new_chat_warmup", message=frappe.get_traceback())
			ok = False
		self._set(READY if ok else FAILED)
		if not ok:
			self.cache.hdel(ACTIVE_KEY, self.conversation)
		self.cache.delete_value(f"{self.key}:claim")

	def _send_warm_turn(self, user: str) -> bool:
		from jarvis.chat import agent_session_pool, session_model_memo, turn_handler
		from jarvis.chat.api import _ensure_session_key

		conv = self._conv()
		with agent_session_pool.checkout(_gateway_url()) as sess:
			key = conv.session_key or _ensure_session_key(
				user, sess=sess, profile=True, user_agent=conv.user_agent or None
			)
			if not conv.session_key:
				self._store_session_key(key)
				conv.session_key = key
			patch, ref = turn_handler._session_model_patch(conv)
			if patch:
				turn_handler.set_session_model_refreshing(sess, key, conv, ref)
				session_model_memo.note_applied(key, ref)
			sess.subscribe_session(key)
			run_id = f"jarvis-warm-{uuid.uuid4().hex[:12]}"
			sess.chat_send(key, WARM_MESSAGE, run_id)
			last = {}
			for event in sess.relay_turn_events(key, run_id, soft_deadline_s=WARM_TIMEOUT_S):
				last = event
			return last.get("kind") == "relay:final"

	def _store_session_key(self, key: str) -> None:
		# Commit mid-job: prepare runs in another worker and must see this key before the
		# warm turn ends, or it mints a twin session.
		try:
			frappe.db.set_value(CONV, self.conversation, "session_key", key)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- key visible to prepare mid-job
		except Exception:
			frappe.db.rollback()
			raise

	def _conv(self):
		return frappe.db.get_value(
			CONV,
			self.conversation,
			[
				"name",
				"owner",
				"status",
				"session_key",
				"model_override",
				"thinking_override",
				"user_agent",
				"file_box",
			],
			as_dict=True,
		)

	def _is_blank_chat(self) -> bool:
		conv = self._conv()
		return bool(
			conv
			and conv.status == "Active"
			and not conv.file_box
			and not frappe.db.exists("Jarvis Chat Message", {"conversation": self.conversation})
		)

	def _set(self, state: str) -> None:
		ttl = WARMING_TTL_S if state == WARMING else STATE_TTL_S
		self.cache.set_value(self.key, {"state": state, "at": time.time()}, expires_in_sec=ttl)


def _enabled() -> bool:
	return str(frappe.conf.get(CONF_FLAG) or "").strip().lower() in ("1", "true", "yes", "on")


def _gateway_url() -> str:
	url = frappe.db.get_single_value("Jarvis Settings", "agent_url") or ""
	return url.replace("http://", "ws://").replace("https://", "wss://")


def _runs_on_claude_plan(conv) -> bool:
	from jarvis.chat.turn_handler import _resolve_model_and_provider, one_shot_runs_on_claude_plan

	model, provider = _resolve_model_and_provider(conv)
	return one_shot_runs_on_claude_plan(frappe.get_cached_doc("Jarvis Settings"), model, provider)


def _at_cap() -> bool:
	"""Count warming and warm chats nobody has used yet. A used one is a normal chat now;
	an old one has lost its process. Both drop out of the count."""
	cache = frappe.cache()
	# hgetall hands back the raw (bytes) field names.
	warm = {_text(c): float(t) for c, t in (cache.hgetall(ACTIVE_KEY) or {}).items()}
	now = time.time()
	old = [c for c, t in warm.items() if now - t > STATE_TTL_S]
	# get_all: site-wide bookkeeping over every user's warm chats, not a user read.
	used = frappe.get_all(
		"Jarvis Chat Message",
		filters={"conversation": ["in", list(warm) or [""]]},
		pluck="conversation",
		distinct=True,
	)
	for c in set(old) | set(used):
		cache.hdel(ACTIVE_KEY, c)
		warm.pop(c, None)
	return len(warm) >= int(frappe.conf.get(CONF_MAX) or DEFAULT_MAX)


def _text(value) -> str:
	return value.decode() if isinstance(value, bytes) else value
