"""A routine offer when the person keeps asking an agent the same kind of thing (owner, 2026-12-23).

The KIND of an ask is the record type and the action the agent's own tools took in that turn,
read from the turn's tool rows (``Jarvis Chat Message`` role=tool: ``tool_name``, ``tool_args``),
with no model call. One kind per turn: a write beats a list read, which beats a single read.

``Jarvis Ask Count`` keeps one row per agent, person and kind: the last 3 ask dates and the offer
state. No words asked and no record names. When the owner of a live agent asks the same kind 3
times in 14 days in the agent's Jarvis chat, one offer is marked and the chat is pinged; the chat
reads it through ``api_routine_suggest.get_repeat_offer`` and shows a card under the answer.

Limits: one offer per agent and person in 7 days; "Not now" ends offers of that kind for good, and
so does "Set it up". No offer while the first-routine card would show or a routine proposal waits.

``enqueue`` runs where the other after-turn cards are queued (``finalize._effect_wiki_nudge``, the
legacy worker exit, turn recovery); the job never raises. Behind ``Jarvis Settings``
``agent_repeat_offer`` (off by default): off, nothing is counted."""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta

import frappe
from frappe.utils import cint, get_datetime, now_datetime

from jarvis._redis_lock import claim, release
from jarvis.chat import txn

DOCTYPE = "Jarvis Ask Count"
AGENT = "Jarvis User Agent"
CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
ROUTINE = "Jarvis Routine"
PENDING = "Jarvis Pending Action"
SETTINGS = "Jarvis Settings"
FIELD = "agent_repeat_offer"
EVENT_KIND = "routine:offer"

ASKS = 3
WINDOW = timedelta(days=14)
GAP = timedelta(days=7)
CLAIM_TTL_S = 86400
HUMAN_ORIGINS = ("", "human")

# Tool to action. Schema, memory, report and builder tools are not an ask of a kind.
ACTIONS = {
	"get_doc": "read",
	"get_list": "read_list",
	"query": "read_list",
	"update_doc": "update",
	"create_doc": "create",
	"submit_doc": "submit",
}
# Which action names the turn when it did several (later wins).
RANK = ("read", "read_list", "update", "create", "submit")
WORDS = {
	"read": "look up a {0}",
	"read_list": "list {0} records",
	"update": "update a {0}",
	"create": "create a {0}",
	"submit": "submit a {0}",
}
# A parked card whose write may still run counts; a card that ran nothing does not.
COUNTED_STATUS = ("completed", "pending")
NO_WRITE = ("discarded", "cancelled", "superseded", "expired")


def enabled() -> bool:
	# A site not migrated yet has no such field (reading it would throw).
	if not frappe.get_meta(SETTINGS).has_field(FIELD):
		return False
	return bool(cint(frappe.db.get_single_value(SETTINGS, FIELD)))


# --------------------------------------------------------------------------- #
# after the turn
# --------------------------------------------------------------------------- #
def enqueue(conversation: str, user: str, assistant_message: str | None) -> None:
	"""Fire and forget. Only an agent chat with the switch on queues the job. Never raises."""
	try:
		if not assistant_message or not enabled():
			return
		if not frappe.db.get_value(CONV, conversation, "user_agent"):
			return
		frappe.enqueue(
			"jarvis.agents.routine_offer.note_turn",
			queue="short",
			enqueue_after_commit=True,
			conversation=conversation,
			user=user,
			assistant_message=assistant_message,
		)
	except Exception:
		frappe.log_error(title="routine offer: enqueue failed", message=frappe.get_traceback())


def note_turn(conversation: str, user: str, assistant_message: str) -> None:
	"""The job: count the turn's kind and offer once it is due. Never raises."""
	try:
		_note_turn(conversation, user, assistant_message)
	except Exception:
		frappe.log_error(title="routine offer: count failed", message=frappe.get_traceback())


def _note_turn(conversation: str, user: str, assistant_message: str) -> str | None:
	"""Returns the offered row's name, else None."""
	if not enabled():
		return None
	agent = counted_agent(conversation, user)
	if not agent:
		return None
	kind = turn_kind(conversation, assistant_message)
	if not kind:
		return None
	# A finalize effect can run again and recovery can repeat the hook: one count per turn.
	key = f"jarvis:ask_count:{assistant_message}"
	if not claim(key, CLAIM_TTL_S):
		return None
	now = now_datetime()
	try:
		# Other turns' jobs write the same rows: count on a snapshot taken now, and replay the
		# unit if it still loses the race (MariaDB 1020), so a count is never dropped.
		offered = txn.replay_on_conflict(
			lambda: _count(agent, user, kind, conversation, now),
			label="routine offer count",
			attempts=3,
			fresh=True,
		)
	except Exception:
		release(key)
		raise
	if offered:
		payload = {"kind": EVENT_KIND, "conversation_id": conversation, "agent": agent}
		frappe.db.after_commit.add(lambda: _ping(user, payload))
	return offered


def _count(agent: str, user: str, kind: tuple[str, str], conversation: str, now) -> str | None:
	"""One replayable unit: add the ask, then mark the offer when it is due. The offered row's name."""
	row = store.bump(agent, user, kind, now)
	if not due(row, now) or store.offered_since(agent, user, now - GAP):
		return None
	if first_card_shows(agent, user) or proposal_waits(conversation):
		return None
	store.mark(row["name"], {"offer_state": "offered", "offered_at": now, **_no_dates()})
	return row["name"]


def _ping(user: str, payload: dict) -> None:
	from jarvis.chat.events import publish_to_user

	publish_to_user(user, payload)


def counted_agent(conversation: str, user: str) -> str | None:
	"""The agent's name when this is its owner's own Jarvis chat with a live agent, else None:
	not the main chat, a shared person, a run's or an asked agent's chat, Telegram or a draft."""
	from jarvis.agents import channels

	conv = frappe.db.get_value(
		CONV,
		conversation,
		["owner", "user_agent", "agent_initiated", "routine_task", "answering_ask", "session_key"],
		as_dict=True,
	)
	if not conv or not conv.user_agent or conv.owner != user:
		return None
	if cint(conv.agent_initiated) or cint(conv.routine_task) or conv.answering_ask:
		return None
	if channels.sender_of_key(conv.session_key or ""):
		return None
	row = frappe.db.get_value(
		AGENT, {"agent_id": conv.user_agent}, ["name", "owner", "is_draft", "enabled"], as_dict=True
	)
	if not row or row.owner != user or cint(row.is_draft) or not cint(row.enabled):
		return None
	return row.name


def turn_kind(conversation: str, assistant_message: str) -> tuple[str, str] | None:
	"""``(doctype, action)`` of the turn that ``assistant_message`` answered, or None."""
	reply_seq = frappe.db.get_value(MSG, assistant_message, "seq")
	if reply_seq is None:
		return None
	# System context: the job reads its own turn's rows in the owner's chat.
	asks = frappe.get_all(
		MSG,
		filters={"conversation": conversation, "role": "user", "seq": ["<", reply_seq]},
		fields=["seq", "origin", "hidden"],
		order_by="seq desc",
		limit=1,
	)
	if not asks or cint(asks[0].hidden) or (asks[0].origin or "") not in HUMAN_ORIGINS:
		return None
	after = frappe.get_all(
		MSG,
		filters={"conversation": conversation, "role": "user", "seq": [">", reply_seq]},
		fields=["seq"],
		order_by="seq asc",
		limit=1,
	)
	seq = [[">", asks[0].seq]] + ([["<", after[0].seq]] if after else [])
	rows = frappe.get_all(
		MSG,
		filters=[
			["conversation", "=", conversation],
			["role", "=", "tool"],
			["tool_name", "in", [*ACTIONS, *(f"jarvis__{t}" for t in ACTIONS)]],
			*(["seq", op, value] for op, value in seq),
		],
		fields=["tool_name", "tool_args", "pending_card", "tool_status", "action_outcome"],
		order_by="seq asc",
	)
	return kind_of(rows)


def kind_of(rows) -> tuple[str, str] | None:
	"""The turn's one kind from its tool rows: the highest ranked action, its first record type.
	Only a record type that is a real DocType counts (the args are the model's own text)."""
	named = []
	for r in rows:
		if (r.get("tool_status") or "") not in COUNTED_STATUS or r.get("action_outcome") in NO_WRITE:
			continue
		action = ACTIONS.get((r.get("tool_name") or "").removeprefix("jarvis__"))
		name = _named_doctype(r)
		if action and name:
			named.append((name, action))
	real = _real_doctypes({n for n, _ in named})
	best = None
	for name, action in named:
		doctype = real.get(name.casefold())
		if doctype and (best is None or RANK.index(action) > RANK.index(best[1])):
			best = (doctype, action)
	return best


def _named_doctype(row) -> str | None:
	"""The record type a tool row names: its args (``doctype``, or a query's ``spec.from``), or for
	a parked card that has no args yet, the card's ``doctype``."""
	for raw in (row.get("tool_args"), row.get("pending_card")):
		try:
			data = json.loads(raw) if isinstance(raw, str) else raw
		except ValueError:
			continue
		if not isinstance(data, dict):
			continue
		spec = data.get("spec") if isinstance(data.get("spec"), dict) else data
		name = data.get("doctype") or spec.get("from")
		if isinstance(name, str) and name.strip() and len(name) <= 140:
			return name.strip()
	return None


def _real_doctypes(names: set) -> dict:
	"""``{casefolded name: DocType name}`` for the names that are DocTypes, in one read."""
	if not names:
		return {}
	# System context: DocType names only.
	found = frappe.get_all("DocType", filters={"name": ["in", sorted(names)]}, pluck="name")
	return {n.casefold(): n for n in found}


# --------------------------------------------------------------------------- #
# the rule (pure)
# --------------------------------------------------------------------------- #
def window(dates: list, now) -> list:
	"""The ask dates still inside the window, the new one added, at most the last 3."""
	since = now - WINDOW
	kept = [get_datetime(d) for d in dates if d and get_datetime(d) > since]
	return [*kept, now][-ASKS:]


def due(row: dict, now) -> bool:
	"""3 asks inside the window, and the kind was never answered."""
	if row.get("offer_state") in ("started", "declined"):
		return False
	since = now - WINDOW
	return sum(1 for d in _dates(row) if d and get_datetime(d) > since) >= ASKS


def _dates(row: dict) -> list:
	return [row.get(f"asked_{i}") for i in range(1, ASKS + 1)]


def _no_dates() -> dict:
	# An offer starts the count again: a kind is offered again only after 3 new asks.
	return {f"asked_{i}": None for i in range(1, ASKS + 1)}


def ask_key(agent: str, user: str, kind: tuple[str, str]) -> str:
	return hashlib.sha256("\n".join((agent, user, *kind)).encode()).hexdigest()[:32]


# --------------------------------------------------------------------------- #
# what the chat reads
# --------------------------------------------------------------------------- #
def first_card_shows(agent: str, user: str) -> bool:
	"""The first-routine card would show: no routine yet, and its offer not answered."""
	if frappe.db.exists(ROUTINE, {"agent": agent, "routine_owner": user}):
		return False
	state = frappe.db.get_value(AGENT, agent, "routine_suggestion_state") or ""
	return state not in ("dismissed", "started")


def proposal_waits(conversation: str | None) -> bool:
	"""A routine card the agent made in this chat still waits for the person."""
	if not conversation:
		return False
	return bool(
		frappe.db.exists(PENDING, {"conversation": conversation, "tool": "save_routine", "status": "Pending"})
	)


def pending(agent: str, user: str) -> dict | None:
	"""The open offer for ``user`` on ``agent`` (the caller checked the owner), or None. It shows
	only until the person sends again, and never beside the other routine cards."""
	if not enabled():
		return None
	row = store.open_offer(agent, user)
	if not row:
		return None
	live = frappe.db.get_value(AGENT, agent, ["agent_id", "is_draft", "enabled"], as_dict=True)
	if not live or cint(live.is_draft) or not cint(live.enabled):
		return None
	from jarvis.chat import user_agents

	thread = user_agents.thread_of(live.agent_id, user)
	if not thread or first_card_shows(agent, user) or proposal_waits(thread):
		return None
	last_ask = frappe.db.get_value(
		MSG, {"conversation": thread, "role": "user", "hidden": 0}, "creation", order_by="seq desc"
	)
	if last_ask and get_datetime(last_ask) > get_datetime(row["offered_at"]):
		return None
	return row


def answer(agent: str, user: str, state: str) -> dict:
	"""Mark the open offer ``started`` or ``declined`` (both final for its kind)."""
	row = pending(agent, user)
	if not row:
		frappe.throw(frappe._("This offer is not open any more."))
	store.mark(row["name"], {"offer_state": state})
	return row


def start_message(row: dict) -> str:
	"""What the chat sends as the person: the kind in plain words, built step by step, asks first."""
	words = WORDS.get(row.get("ask_action"), WORDS["read_list"]).format(row.get("ask_doctype") or "")
	return (
		f"I keep asking you to {words}. Set up a routine with me step by step that does this on its "
		"own and brings me the result. Ask me what it should look at and when it should run. The "
		"routine must ask me first before any change. Then propose the routine with your routine "
		"tools: I check the steps on its steps page and save it there, switched off."
	)


def forget_agent(agent: str) -> None:
	"""A deleted agent's counts go with it. Never blocks the delete."""
	try:
		frappe.db.delete(DOCTYPE, {"agent": agent})
	except Exception as e:
		if not frappe.db.is_table_missing(e):
			frappe.log_error(title="routine offer: forget failed", message=frappe.get_traceback())


# --------------------------------------------------------------------------- #
# the store
# --------------------------------------------------------------------------- #
FIELDS = ["name", "agent", "user", "ask_doctype", "ask_action", "asked_1", "asked_2", "asked_3"]
FIELDS += ["offer_state", "offered_at"]


class _Store:
	"""``Jarvis Ask Count`` rows. Read in system context: the rows are Administrator only, and
	every caller has checked the agent's owner first."""

	def bump(self, agent: str, user: str, kind: tuple[str, str], now) -> dict:
		"""Add one ask of ``kind``. The row is locked before it is changed, so two turns that end
		together both count; a first insert that loses the race counts on the winner's row. A
		missing row is checked with a plain read, not a locked one: two locked reads of the same
		missing key would deadlock their inserts."""
		key = ask_key(agent, user, kind)
		if not frappe.db.exists(DOCTYPE, key):
			frappe.db.savepoint("ask_count")
			try:
				doc = frappe.get_doc(
					{
						"doctype": DOCTYPE,
						"ask_key": key,
						"agent": agent,
						"user": user,
						"ask_doctype": kind[0],
						"ask_action": kind[1],
						"asked_1": now,
					}
				)
				doc.flags.from_routine_offer = True
				doc.insert(ignore_permissions=True)
				return self._locked(key)
			except frappe.DuplicateEntryError:
				frappe.db.rollback(save_point="ask_count")
		row = self._locked(key)
		dates = window(_dates(row), now)
		values = {**_no_dates(), **{f"asked_{i}": d for i, d in enumerate(dates, 1)}}
		self.mark(key, values)
		return {**row, **values}

	def _locked(self, key: str) -> dict | None:
		return frappe.db.get_value(DOCTYPE, key, FIELDS, as_dict=True, for_update=True)

	def offered_since(self, agent: str, user: str, since) -> bool:
		return bool(frappe.db.exists(DOCTYPE, {"agent": agent, "user": user, "offered_at": [">", since]}))

	def open_offer(self, agent: str, user: str) -> dict | None:
		# System context: Administrator-only rows; the caller checked the owner.
		rows = frappe.get_all(
			DOCTYPE,
			filters={"agent": agent, "user": user, "offer_state": "offered"},
			fields=FIELDS,
			order_by="offered_at desc",
			limit=1,
		)
		return rows[0] if rows else None

	def mark(self, name: str, values: dict) -> None:
		frappe.db.set_value(DOCTYPE, name, values, update_modified=False)


store = _Store()
