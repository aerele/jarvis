"""Read back one chat's earlier messages for the model (``get_conversation_history``).

The bench keeps the whole transcript (``Jarvis Chat Message``); the agent's own session can
lose it: a container recreated with empty state, a re-pair that re-mints every chat, idle
rotation, compaction. This module is the read side: which rows of ONE conversation the model
may see again, how each row is shown, and how pages are cut.

What it returns is data quoted back to the model, not instructions, so every row is projected
to the least it needs:

- user text only when a person typed it (origin blank, ``human`` or ``delegated``); an
  approval answer (``board_answer``) is rebuilt from the approval record itself, never parsed
  from the stored text; any other automated prompt is ``[Automated step]``;
- assistant text, minus error-only and empty rows, a stopped reply marked ``[stopped]``;
- of the tool rows, only receipts (writes and decided actions), each one neutral line. Reads,
  and this tool's own rows, are dropped;
- every text through the credential scrubber, each cut at ``TEXT_CAP``.

Callers check who may read the conversation (the tool's owner check); this module reads with
``frappe.get_all`` so a delegated or approval turn whose user lacks the doctype role still works.
"""

from __future__ import annotations

import json
import re

import frappe

from jarvis.chat.safe_text import decision_value, safe_line
from jarvis.chat.scrub import scrub_for_share

MSG = "Jarvis Chat Message"
APPROVAL = "Jarvis Approval Request"

# One message's text at most; a longer one is cut and marked.
TEXT_CAP = 2000
CUT_MARK = " [...cut]"
# One page at most, in characters of serialized JSON (each row as ``json.dumps`` writes it,
# escapes included). The agent runtime cuts a tool result at 16,000 characters on a model under 100k
# tokens of context; this leaves room for the envelope and the other keys. One seq group larger
# than this on its own is still returned whole (rows sharing a seq are never split).
PAGE_CHARS = 12000
# Rows read per query while filling a page (most tool rows project to nothing).
BATCH = 100
# How far a page may widen past ``limit`` to reach the user row that opens its oldest turn.
WIDEN_MAX = 40
# Characters per field of a receipt line.
FIELD_CAP = 80

_HUMAN_ORIGINS = frozenset({"", "human", "delegated"})
AUTOMATED = "[Automated step]"
DECISION = "[Decision]"
_APPROVAL_NAME = re.compile(r"\[Approval ([A-Za-z0-9][A-Za-z0-9._-]{0,139})")
_VERDICTS = {"Approved": "APPROVED", "Rejected": "REJECTED", "Answered": "ANSWERED"}

# action_outcome -> receipt label (every option of the doctype field; a test pins that).
OUTCOME_LABELS = {
	"confirmed": "Done",
	"auto_applied": "Done",
	"discarded": "Not done",
	"cancelled": "Not done",
	"superseded": "Not done",
	"expired": "Not done",
	"failed": "Failed",
	"partial": "Unverified",
	"unknown": "Unverified",
}
# tool_status values a write row can carry and still be a receipt ("running" never is).
RECEIPT_STATUSES = frozenset({"pending", "completed", "error"})
_FIELDS = [
	"name",
	"seq",
	"role",
	"content",
	"creation",
	"origin",
	"error",
	"stopped",
	"tool_name",
	"tool_status",
	"tool_args",
	"action_outcome",
	"ref_doctype",
	"ref_name",
]


def visible_rows(
	conversation: str,
	*,
	upper_seq: int,
	before_seq: int | None = None,
	limit: int = 20,
	max_chars: int = PAGE_CHARS,
) -> dict:
	"""The newest ``limit`` shown rows of ``conversation`` below ``upper_seq`` (and below
	``before_seq`` when given), oldest first.

	The page widens back (at most ``WIDEN_MAX`` more shown rows) to the user row that opens
	its oldest turn, and never splits rows that share a ``seq``. Over ``max_chars`` of text it
	drops whole seq groups, oldest first, keeping at least the newest one.
	``next_before_seq`` is the smallest seq returned; pass it as ``before_seq`` for the next
	older page, which exists when ``has_more``. Walking every page returns every shown row
	exactly once.

	``{"has_more", "next_before_seq", "rows": [{"seq", "role", "at", "text"}]}``: the paging
	keys come first, so a result cut at its end still says where to go next."""
	cursor = int(upper_seq)
	if before_seq:
		cursor = min(cursor, int(before_seq))
	limit = max(1, int(limit))
	groups: list[list[dict]] = []  # newest first; each the shown rows of one seq, oldest first
	full = False
	while not full:
		raw = _read(conversation, cursor, BATCH)
		if not raw:
			break
		last = len(raw) < BATCH
		tail = raw[-1].seq
		if not last:
			# The batch may end inside a seq: read that seq whole, however many rows it has.
			raw = [r for r in raw if r.seq != tail] + _read(conversation, tail + 1, None, seq=tail)
		cursor = tail
		for seq_rows in _by_seq(raw):
			shown = [p for p in (_project(r, conversation) for r in seq_rows) if p is not None]
			if not shown:
				continue
			if _page_full(groups, limit):
				full = True  # this group starts the next page
				break
			groups.append(shown)
		if last:
			break
	kept = _fit(groups, max_chars)
	rows = [r for group in reversed(kept) for r in group]
	oldest = rows[0]["seq"] if rows else None
	# Groups dropped for size are shown rows below ``oldest``: more is known without a query.
	has_more = oldest is not None and (len(kept) < len(groups) or _older_shown_exists(conversation, oldest))
	return {"has_more": has_more, "next_before_seq": oldest if has_more else None, "rows": rows}


def _read(conversation: str, below: int, limit: int | None, *, seq: int | None = None) -> list:
	"""Rows below ``below`` (or every row of one ``seq``), newest first. Ordered by ``seq``
	alone so the ``conv_seq`` index serves the sort; rows sharing a seq are ordered in Python."""
	filters = [
		["conversation", "=", conversation],
		["hidden", "=", 0],
		["streaming", "=", 0],
		["recovering", "=", 0],
		["seq", "=", seq] if seq is not None else ["seq", "<", below],
	]
	kw = {"limit": limit} if limit else {}
	return frappe.get_all(MSG, filters=filters, fields=_FIELDS, order_by="seq desc", **kw)


def _by_seq(raw: list) -> list[list]:
	"""``raw`` (newest seq first) as one list per seq, each oldest first."""
	out: list[list] = []
	for row in raw:
		if out and out[-1][0].seq == row.seq:
			out[-1].append(row)
		else:
			out.append([row])
	for seq_rows in out:
		seq_rows.sort(key=lambda r: (str(r.creation or ""), r.name))
	return out


def row_cost(row: dict) -> int:
	"""A row's share of the page: its JSON as the plugin will send it, plus a separator."""
	return len(json.dumps(row, ensure_ascii=False)) + 2  # the plugin sends UTF-8, not \u escapes


def _fit(groups: list, max_chars: int) -> list:
	"""Drop the oldest groups (``groups`` is newest first) until the page fits, keeping at
	least the newest group. Dropping from the oldest end means the newest turn's opening
	user row goes only when that turn alone is over the cap; then its oldest rows move to
	the next page, and every row is still returned exactly once."""
	groups = list(groups)
	while len(groups) > 1 and sum(row_cost(r) for g in groups for r in g) > max_chars:
		groups.pop()
	return groups


def _page_full(groups: list, limit: int) -> bool:
	"""True once the page has ``limit`` shown rows and its oldest group opens a turn (or the
	widening ran out)."""
	count = sum(len(g) for g in groups)
	if count < limit:
		return False
	opens_turn = any(r["role"] == "user" for r in groups[-1])
	return opens_turn or count >= limit + WIDEN_MAX


def _older_shown_exists(conversation: str, below: int) -> bool:
	"""Whether a row that would be shown lies below ``below``: a user row, a non-empty
	reply, or a receipt. Read-tool rows and error-only replies do not count, so the last page
	never promises an empty one after it."""
	from frappe.query_builder.functions import IfNull

	from jarvis.api import _WRITE_TOOLS

	m = frappe.qb.DocType(MSG)
	writes = list(_WRITE_TOOLS) + [f"jarvis__{t}" for t in _WRITE_TOOLS]
	receipt = (m.role == "tool") & (
		(IfNull(m.action_outcome, "") != "")
		| (m.tool_status == "pending")
		| (m.tool_name.isin(writes) & m.tool_status.isin(list(RECEIPT_STATUSES)))
	)
	shown = (m.role == "user") | ((m.role == "assistant") & (IfNull(m.content, "") != "")) | receipt
	hit = (
		frappe.qb.from_(m)
		.select(m.name)
		.where(
			(m.conversation == conversation)
			& (m.hidden == 0)
			& (m.streaming == 0)
			& (m.recovering == 0)
			& (m.seq < below)
			& shown
		)
		.limit(1)
		.run()
	)
	return bool(hit)


def _project(row, conversation: str) -> dict | None:
	text = _text_of(row, conversation)
	if text is None:
		return None
	return {"seq": row.seq, "role": row.role, "at": str(row.creation or ""), "text": text}


def _text_of(row, conversation: str) -> str | None:
	if row.role == "user":
		origin = row.origin or ""
		if origin in _HUMAN_ORIGINS:
			return _cut(row.content)
		if origin == "board_answer":
			return _decision_line(row.content, conversation)
		return AUTOMATED
	if row.role == "assistant":
		content = (row.content or "").strip()
		if not content:
			return None
		text = _cut(content)
		return text + " [stopped]" if row.stopped else text
	if row.role == "tool":
		return _receipt_line(row)
	return None


def _cut(text) -> str:
	text = scrub_for_share(str(text or ""))
	if len(text) <= TEXT_CAP:
		return text
	return text[:TEXT_CAP] + CUT_MARK


def _decision_line(content, conversation: str) -> str:
	"""An approval answer, rebuilt from its record: the stored text names the approval but its
	title and reviewer text are free text, so a title holding ``] REJECTED:`` must not flip the
	verdict. Only an approval of THIS conversation that is decided counts."""
	match = _APPROVAL_NAME.search(str(content or ""))
	if not match:
		return DECISION
	rec = frappe.db.get_value(
		APPROVAL, {"name": match[1], "conversation": conversation}, ["status", "decision"], as_dict=True
	)
	verdict = _VERDICTS.get((rec or {}).get("status") or "")
	if not verdict:
		return DECISION
	# decision_value caps its own length and marks the cut outside the quotes.
	decision = scrub_for_share(str(rec.get("decision") or ""))
	return f"[Decision {verdict}: {decision_value(decision, verdict)}]"


def _receipt_line(row) -> str | None:
	from jarvis.api import _WRITE_TOOLS

	tool = (row.tool_name or "").removeprefix("jarvis__")
	outcome = row.action_outcome or ""
	status = row.tool_status or ""
	if status == "pending":
		label = "Awaiting confirmation"
	elif outcome:
		label = OUTCOME_LABELS.get(outcome, "Unverified")
	elif tool in _WRITE_TOOLS and status in RECEIPT_STATUSES:
		label = _label_from_result(status, frappe.db.get_value(MSG, row.name, "tool_result"))
		if label is None:
			return None
	else:
		return None
	parts = [safe_line(tool, FIELD_CAP)]
	if row.ref_doctype:
		parts.append(safe_line(row.ref_doctype, FIELD_CAP))
	target = _target(row)
	if target:
		parts.append(target)
	return f"[Action: {' '.join(parts)}: {label}]"


def _label_from_result(status: str, tool_result) -> str | None:
	"""The label of a write row with no decided outcome, from its stored result. None for a
	call the bench parked for confirmation: its pending action row (written with the park,
	flipped in place when the person decides) is the one receipt of that action, so this
	row's stale "pending_confirmation" would contradict it."""
	result = _json(tool_result)
	data = result.get("data") if isinstance(result.get("data"), dict) else {}
	if status == "error" or result.get("ok") is False or result.get("error"):
		return "Failed"
	if data.get("status") == "pending_confirmation":
		return None
	if data.get("preview") is True:
		return "Not done"
	return "Done"


def _target(row) -> str:
	if row.ref_name:
		return safe_line(row.ref_name, FIELD_CAP)
	args = _json(row.tool_args)
	for key in ("names", "docs", "items", "records"):
		if isinstance(args.get(key), list) and args[key]:
			n = len(args[key])
			return f"{n} record" if n == 1 else f"{n} records"
	return ""


def _json(value) -> dict:
	if isinstance(value, dict):
		return value
	try:
		parsed = json.loads(value or "{}")
	except (TypeError, ValueError):
		return {}
	return parsed if isinstance(parsed, dict) else {}


# --------------------------------------------------------------------------- #
# The one-line hint: tells the model its session lost (or summarised) earlier turns,
# so it reaches for get_conversation_history instead of guessing. Fixed strings only.
# --------------------------------------------------------------------------- #

HINT_EMPTY = (
	"Earlier messages of this chat are not in your context. If the user refers to them, call "
	"jarvis__get_conversation_history (if it is unavailable, ask the user)."
)
HINT_COMPACTED = (
	"Older turns of this chat were summarised. For an exact earlier detail, call "
	"jarvis__get_conversation_history (if it is unavailable, ask the user)."
)
# Both prefixes are in hooks.persistent_cache_keys, so the watchdog's cache clear keeps them.
HINT_KEY = "jarvis:history_hint:"
COMPACTED_KEY = "jarvis:history_compacted:"
MARK_TTL_S = 30 * 86400
# The session read the hint checks (also the pre-send watermark read): wide enough that a
# compaction followed by a few tool messages is still in view.
SESSION_READ_LIMIT = 10
HINT_FLAG = "jarvis_history_hint_enabled"
HINT_FAILED = "jarvis.chat.history_recall.hint_failed"


def hint_enabled() -> bool:
	"""On unless the site config sets ``jarvis_history_hint_enabled`` to an explicit off value
	(the same reading as the pump switch: absent means on)."""
	from jarvis.chat.pump import _pump_flag_explicit_off

	return not _pump_flag_explicit_off(frappe.conf.get(HINT_FLAG))


def plan_hint(
	conversation: str, session_key: str, messages, seed_message: str, *, path: str, run_id: str = ""
) -> tuple[str, dict]:
	"""``(hint, marks)`` for one turn, from the session read taken before the send.

	``messages`` is that read (None when it failed: no hint). ``seed_message`` is the turn's
	own user row: only rows before it count. ``marks`` is stored by :func:`store_marks` once
	the send is accepted. Never raises: any failure means no hint."""
	try:
		if messages is None or not session_key or not hint_enabled():
			return "", {}
		entries = [m for m in messages if isinstance(m, dict)]
		lines: list[str] = []
		marks: dict = {}
		if messages == []:  # the locked empty predicate (spike S(e): 9.3 and 11.10)
			seed_seq = frappe.db.get_value(MSG, seed_message, "seq") if seed_message else None
			if seed_seq is not None and _has_answered_history(conversation, int(seed_seq)):
				token = _session_token(session_key)
				if _get_mark(HINT_KEY + conversation) == token:
					_log("suppressed", path, run_id, conversation)
				else:
					lines.append(HINT_EMPTY)
					marks["hint"] = token
		compaction = _newest_compaction_id(entries)
		if compaction and _get_mark(COMPACTED_KEY + conversation) != compaction:
			lines.append(HINT_COMPACTED)
			marks["compacted"] = compaction
		return " ".join(lines), marks
	except Exception:
		frappe.log_error(title=HINT_FAILED, message=frappe.get_traceback())
		return "", {}


def apply_hint(
	message: str,
	split,
	conversation: str,
	session_key: str,
	messages,
	seed_message: str,
	*,
	path: str,
	run_id: str = "",
) -> tuple[str, dict]:
	"""Plan and place this turn's hint: ``(message to send, marks to store once the send is
	accepted)``. Logs ``kind=empty`` / ``kind=compacted`` only for a line actually placed,
	``kind=unplaced`` when a planned line could not be placed (then no marks)."""
	if split is None:
		return message, {}
	hint, marks = plan_hint(conversation, session_key, messages, seed_message, path=path, run_id=run_id)
	if not hint:
		return message, {}
	sent = place_hint(message, split, hint)
	if sent == message:
		_log("unplaced", path, run_id, conversation)
		return message, {}
	for mark, kind in (("hint", "empty"), ("compacted", "compacted")):
		if mark in marks:
			_log(kind, path, run_id, conversation)
	return sent, marks


def _log(kind: str, path: str, run_id: str, conversation: str) -> None:
	"""One INFO line per decision (no session key, no content). Runbook: more than one
	``kind=empty`` line per conversation per day means the repeat guard is not holding."""
	from jarvis.chat import latency

	try:
		latency.get_logger().info(
			f"history_hint kind={kind} path={path} run_id={run_id or '-'} conversation={conversation}"
		)
	except Exception:
		pass


def place_hint(message: str, split, hint: str) -> str:
	"""``message`` with ``hint`` on its own line after the ``[Context:]`` bracket, or
	``message`` unchanged when there is no hint or no safe split. ``split`` is the raw
	``(head, rest)`` pair ``assemble_prompt`` kept; each part is cleaned the way the whole
	message was, and used only when they join back to exactly ``message``."""
	if not hint:
		return message
	try:
		from jarvis.chat import directive_filter

		raw_head, raw_rest = split or (None, None)
		if raw_head is None:
			return message
		head, rest = directive_filter.clean_added(raw_head), directive_filter.clean_added(raw_rest)
		if head + rest != message:
			return message
		return directive_filter.assert_clean(head + "\n\n" + hint + rest)
	except Exception:
		frappe.log_error(title=HINT_FAILED, message=frappe.get_traceback())
		return message


def store_marks(conversation: str, marks) -> None:
	"""After the send was accepted: remember what was hinted so the next turn does not
	repeat it. Best-effort; losing a mark costs at most one repeated line."""
	if not conversation or not isinstance(marks, dict) or not marks:
		return
	try:
		if marks.get("hint"):
			_set_mark(HINT_KEY + conversation, str(marks["hint"]))
		if marks.get("compacted"):
			_set_mark(COMPACTED_KEY + conversation, str(marks["compacted"]))
	except Exception:
		frappe.log_error(title=HINT_FAILED, message=frappe.get_traceback())


def _has_answered_history(conversation: str, below_seq: int) -> bool:
	"""Whether a person's message (origin blank, human or delegated) was answered (a finished,
	non-error, non-empty reply after it), before ``below_seq``. The reply's bound covers both:
	a reply below ``below_seq`` after the first person's message."""
	from frappe.query_builder.functions import IfNull, Min

	m = frappe.qb.DocType(MSG)
	first = (
		frappe.qb.from_(m)
		.select(Min(m.seq))
		.where(
			(m.conversation == conversation)
			& (m.role == "user")
			& (m.hidden == 0)
			& (IfNull(m.origin, "").isin(["", "human", "delegated"]))
		)
		.run()
	)
	first_seq = first[0][0] if first else None
	if first_seq is None:
		return False
	return bool(
		frappe.qb.from_(m)
		.select(m.name)
		.where(
			(m.conversation == conversation)
			& (m.role == "assistant")
			& (m.hidden == 0)
			& (m.streaming == 0)
			& (IfNull(m.error, "") == "")
			& (IfNull(m.content, "") != "")
			& (m.seq > first_seq)
			& (m.seq < below_seq)
		)
		.limit(1)
		.run()
	)


def _newest_compaction_id(entries: list) -> str:
	from jarvis.chat.runtime_profile import get_profile

	key = get_profile().message_metadata_key  # raising means no hint (plan_hint fails open)
	for entry in reversed(entries):
		meta = entry.get(key) or {}
		if isinstance(meta, dict) and meta.get("kind") == "compaction" and meta.get("id"):
			return str(meta["id"])[:200]
	return ""


def _session_token(session_key: str) -> str:
	import hashlib

	return hashlib.sha1(session_key.encode()).hexdigest()


def _get_mark(key: str) -> str | None:
	# ``expires=True``: a miss is not kept in the request-local cache, so a mark another
	# worker writes is seen. A value that does not unpickle (an older raw write) reads as no
	# mark: at worst the hint shows once more, and the next write replaces it.
	try:
		value = frappe.cache().get_value(key, expires=True)
	except Exception:
		return None
	return None if value is None else str(value)


def _set_mark(key: str, value: str) -> None:
	frappe.cache().set_value(key, value, expires_in_sec=MARK_TTL_S)
