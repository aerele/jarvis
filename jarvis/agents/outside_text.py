"""A routine that follows text from outside (routine app steps design 4, slice 2).

A web call or a message from an app can start a routine with text nobody on the site wrote
(``context.data``). The routine may read it with a think step and make a DRAFT from it, but never
by itself unless the owner said so. OD2: the record a record event (a document event or a state
event) started the run for is outside text too when its type takes text from outside people
(``OUTSIDE_DOCTYPES``, a mail target, a published Web Form): an ``erp.get`` of it counts
(``step_registry.reads_record_text``), and its card says "This came from Issue ISS-0001.":

- ``plan_source``: the words for where the text came from when a write step of the run follows it
  (``step_registry.outside_fed``), else None. Static, from the saved steps.
- ``LINE``: the taint line on the run's card, the same wording as the chat card
  (``chat.app_taint``): "This came from the web call. Check that you asked for it."
- ``by_itself``: the routine's ``apps_by_itself`` (set only by the owner's own answer,
  ``routine_store.set_apps_by_itself``). Off, such a plan always asks, even when the routine runs
  by itself. The money cap (``plan.over_cap``) asks on top of it, even when it is on.
- ``already`` / ``remember``: never twice, for every start. The same web call text must not make a
  second draft, even after the call's replay window, or under a new call id (key: the hash of
  ``context.data``; for a record event, the hash of the started record's type, name and fetched
  text, ``record_reads``). A plan that follows an ``app.read`` answer is keyed on each item of the
  kept answer (a schedule or a manual run reads the same mail again, ``content_keys``). The keys are
  kept as hashes with the run that first changed something, in the same transaction as that
  change, under the routine row lock. An app message without an app read is once per message id
  already (``trigger_apps``: the run's unique key), and runs are never pruned.
"""

from __future__ import annotations

import hashlib
import json

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import step_registry
from jarvis.agents import steps as S
from jarvis.agents.steps import plan
from jarvis.chat import txn

ROUTINE = "Jarvis Routine"
LINE = "This came from {0}. Check that you asked for it."
FROM_WORDS = "from {0}"
WEB_CALL = "the web call"
APP_MESSAGE = "an app message"
PLAIN_TEXT = "the text this run started with"
FILE_WORDS = "the file"
# OD2: record types whose text outside people write (inbound mail, public forms, portal tickets).
# ONE list: add a name here to cover another type. Beyond it, ``is_outside_doctype`` also counts a
# type that is a mail target (``email_append_to``) and a type with a published Web Form.
OUTSIDE_DOCTYPES = (
	"Issue",
	"Lead",
	"Opportunity",
	"Communication",
	"Contact",
	"HD Ticket",
)
RECORD_WORDS = "{0} {1}"
RECORD_WORD_CHARS = 60
ALREADY = "This text was already handled by an earlier run, so nothing was made again."
# The texts remembered, newest last: one short key each (a 32 character web call key, or a
# 16 character key for one item of an app answer), about 40 bytes with its run, so at most ~40 KB.
SEEN_MAX = 1000
KEY_CHARS = 32
ITEM_CHARS = 16
# Most item keys one run adds (3 app reads of up to ``max_items`` items), so one run never pushes
# its own keys out of ``SEEN_MAX``.
RUN_KEYS_MAX = 300


def is_outside_doctype(doctype: str) -> bool:
	"""OD2: True when the text of a ``doctype`` record may have been written by outside people:
	it is in ``OUTSIDE_DOCTYPES``, or it is a mail target (``email_append_to``: mail makes its
	records), or a published Web Form makes its records. A type that cannot be read fails closed
	(True), except one that does not exist."""
	if doctype in OUTSIDE_DOCTYPES:
		return True
	try:
		if frappe.get_meta(doctype).get("email_append_to"):
			return True
		return bool(frappe.db.exists("Web Form", {"doc_type": doctype, "published": 1}))
	except frappe.DoesNotExistError:
		return False
	except Exception:
		return True


def record_reads(state: dict) -> list[tuple[str, str, str]]:
	"""OD2: ``[(out, doctype, docname)]`` for each ``erp.get`` of the started record whose type
	takes outside text (``step_registry.reads_record_text``) and that ran (its answer is in the
	state). Empty for any start but a record event."""
	start = state.get(S.START_KEY)
	name = (state.get(S.CONTEXT) or {}).get("docname")
	if start not in step_registry.RECORD_STARTS or not isinstance(name, str) or not name:
		return []
	found = []
	for row in state.get(S.STEPS_KEY) or []:
		params = step_registry.params_of(row) or {}
		out = (row.get("out") or "").strip()
		if row.get("step") == "erp.get" and step_registry.reads_record_text(params, start):
			found.append((out, params["doctype"], name))
	return found


def plan_source(state: dict, routine: str, from_no: int = 0) -> str | None:
	"""Where the text came from, in words, when a write step from ``from_no`` on follows text from
	outside; None when none does."""
	rows = state.get(S.STEPS_KEY) or []
	for row in plan.write_rows(state, from_no):
		if step_registry.outside_fed(rows, plan.source_of(row), state.get(S.START_KEY)):
			return source_words(state, routine)
	return None


def raw_text(state: dict, source: str | None = None):
	"""The run's RAW text from outside, what ``found_in_text`` and the match judge a value against:
	``context.data`` (a web call's or an app message's data), and the answer of every ``app.read``
	step that ran (``step_registry.OUTSIDE_STEPS``). ``context.data`` alone when no app step ran,
	so a run without one is judged exactly as before. None when there is no text at all.

	``source``: where the step being judged read its text (``step_registry.text_source``). Then
	only that text is the pool: ``context.data``, or the answer of that one app read, so a value
	found only in another app's answer does not pass. A source that is unknown, or an answer
	that did not run, gives the whole pool."""
	data = (state.get(S.CONTEXT) or {}).get("data")
	if source == f"{S.CONTEXT}.data":
		return data
	if source and source != S.CONTEXT and source in state:
		return state[source]
	answers = []
	for row in state.get(S.STEPS_KEY) or []:
		out = (row.get("out") or "").strip()
		if row.get("step") in step_registry.OUTSIDE_STEPS and out and out in state:
			answers.append(state[out])
	if not answers:
		return data
	return [data, *answers] if data is not None else answers


def fed(state: dict, row: dict) -> bool:
	"""True when this write step follows text from outside."""
	return step_registry.outside_fed(
		state.get(S.STEPS_KEY) or [], plan.source_of(row), state.get(S.START_KEY)
	)


def source_words(state: dict, routine: str) -> str:
	"""What the text is called on the card: the web call, or the app's name for an app message,
	and the app each ``app.read`` step reads ("the web call and Gmail"). The run's own start
	words stand alone when no app is read, and the read apps alone for a start with no text."""
	start = state.get(S.START_KEY)
	names: list[str] = []
	if start == "webhook":
		names.append(_(WEB_CALL))
	elif start == "app_event":
		names.append(_app_label(routine) or _(APP_MESSAGE))
	for _out, doctype, name in record_reads(state):
		label = _(RECORD_WORDS).format(_words(doctype), _words(name))
		if label.casefold() not in (n.casefold() for n in names):
			names.append(label)
	for label in _read_labels(state):
		if label.casefold() not in (n.casefold() for n in names):
			names.append(label)
	return _join(names) if names else _(PLAIN_TEXT)


def _words(value) -> str:
	"""A record type or name as one short plain line (a name can come from outside)."""
	return " ".join(str(value).split())[:RECORD_WORD_CHARS]


def _join(names: list[str]) -> str:
	if len(names) == 1:
		return names[0]
	return _("{0} and {1}").format(", ".join(names[:-1]), names[-1])


def _read_labels(state: dict) -> list[str]:
	"""The names of the apps the routine's ``app.read`` steps read, in order, each once."""
	from jarvis.agents import agent_apps

	out: list[str] = []
	for row in state.get(S.STEPS_KEY) or []:
		if row.get("step") not in step_registry.OUTSIDE_STEPS:
			continue
		if row.get("step") == "file.read":
			if _(FILE_WORDS) not in out:
				out.append(_(FILE_WORDS))
			continue
		key = (step_registry.params_of(row) or {}).get("app")
		if isinstance(key, str) and key:
			label = " ".join(str(agent_apps.labels([key]).get(key) or key).split())[:60]
			if label and label not in out:
				out.append(label)
	return out


def _app_label(routine: str) -> str | None:
	from jarvis.agents import agent_apps

	config = frappe.db.get_value(ROUTINE, routine, "trigger_config")
	try:
		key = (json.loads(config) if config else {}).get("app")
	except ValueError:
		return None
	if not isinstance(key, str) or not key:
		return None
	return " ".join(str(agent_apps.labels([key]).get(key) or key).split())[:60] or None


def line(words: str) -> str:
	return _(LINE).format(words)


def from_words(words: str) -> str:
	return _(FROM_WORDS).format(words)


def by_itself(routine: str, state: dict | None = None) -> bool:
	"""The owner allowed outside text to change things with no question. Read fresh, and off when
	the column is not there yet (code before migrate: nobody could have allowed it). The owner's
	answer covers apps only: a run that reads a file (``file.read``) always asks (``state``)."""
	if state and any(r.get("step") == "file.read" for r in state.get(S.STEPS_KEY) or []):
		return False
	if not frappe.get_meta(ROUTINE).has_field("apps_by_itself"):
		return False
	return bool(cint(frappe.db.get_value(ROUTINE, routine, "apps_by_itself")))


# Never twice


def content_key(state: dict) -> str | None:
	"""The key of the run's ``context.data``: its hash, or None when there is none."""
	data = (state.get(S.CONTEXT) or {}).get("data")
	if data in (None, "", {}, []):
		return None
	return _hash(data, KEY_CHARS)


def content_keys(state: dict) -> list[str]:
	"""The keys of the outside text the run follows, for never twice. A web call: the hash of its
	``context.data`` (as always, even when the routine also reads an app, so a replayed call stays
	one call whatever the app says now). Any other start, or a web call with no data: one key for
	each non-empty item of the kept answer of each ``app.read`` step (what the plan actually
	followed). An app message with no app read has none: its run key is the message id. Empty when
	the run has no such text."""
	if state.get(S.START_KEY) == "webhook":
		key = content_key(state)
		if key:
			return [key]
	keys: list[str] = []
	# OD2: the text of the started record (what the ``erp.get`` fetched) is keyed per record, so
	# the same text never makes a second draft, as the body of a web call does not.
	for out, doctype, name in record_reads(state):
		if out and out in state:
			key = _hash({"doctype": doctype, "name": name, "text": _record_text(state[out])}, KEY_CHARS)
			if key not in keys:
				keys.append(key)
	for row in state.get(S.STEPS_KEY) or []:
		out = (row.get("out") or "").strip()
		if row.get("step") not in step_registry.OUTSIDE_STEPS or not out or out not in state:
			continue
		for item in S.as_items(state[out]):
			if item in (None, "", {}, []):
				continue
			key = _hash(item, ITEM_CHARS)
			if key not in keys:
				keys.append(key)
	return keys[:RUN_KEYS_MAX]


# What a save changes in a record without changing its text: left out of the record's key.
RECORD_META = frozenset(
	(
		"modified",
		"modified_by",
		"creation",
		"owner",
		"idx",
		"docstatus",
		"_user_tags",
		"_comments",
		"_assign",
		"_liked_by",
	)
)


def _record_text(value):
	"""OD2: the fetched record without the fields every save changes (``RECORD_META``), so an edit
	that leaves the text as it was keeps the key."""
	if isinstance(value, dict):
		return {k: v for k, v in value.items() if k not in RECORD_META}
	return value


def item_key(value) -> str:
	"""The never-twice key of one item of an app answer (what ``content_keys`` keeps for it)."""
	return _hash(value, ITEM_CHARS)


def handled_items(state: dict, routine: str, run: str) -> set[str]:
	"""SE3: the item keys another lineage already handled, for a run that keys each item of an app
	answer (``content_keys``). Empty for a web call with data (its body key stays the one key, as
	before) and for a run whose plan follows no outside text. ``plan.build`` leaves out an item
	whose own app text is in this set, so one new mail in a list makes only the new item."""
	if state.get(S.START_KEY) == "webhook" and content_key(state):
		return set()
	seen = _seen(routine)
	mine = _origin(state, run)
	return {key for key, first in seen.items() if first and first != mine}


def _fold(value):
	"""SE7: the text of a key folded as a person reads it: runs of white space (a trailing space,
	a line break, a tab, a no-break space) count as one space and the ends are trimmed. Case stays:
	a name or a code can differ by case."""
	if isinstance(value, str):
		return " ".join(value.split())
	if isinstance(value, dict):
		return {k: _fold(v) for k, v in value.items()}
	if isinstance(value, list | tuple):
		return [_fold(v) for v in value]
	return value


def _hash(value, chars: int) -> str:
	body = json.dumps(_fold(value), sort_keys=True, default=str, ensure_ascii=False, separators=(",", ":"))
	# ``backslashreplace``: an answer with a lone surrogate must not raise here (the bytes are the
	# same for any valid text, so the web call keys stay as they were)
	return hashlib.sha256(body.encode("utf-8", "backslashreplace")).hexdigest()[:chars]


def _origin(state: dict, run: str) -> str:
	return state.get(S.ORIGIN_KEY) or run


def _seen(routine: str, lock: bool = False) -> dict:
	"""The web calls handled, ``{key: first run}``. ``lock`` reads the routine row with a lock
	(``for_update``), which also reads the row as committed NOW: the way to decide anything."""
	if not frappe.get_meta(ROUTINE).has_field("outside_seen_json"):
		return {}
	if lock:
		# MariaDB snapshot isolation: a locking read of a row another connection changed after
		# this run's snapshot (a secret rotated, an owner edit) raises 1020 and drops the run's
		# transaction. ``current_reads`` reads the row as committed now, as ``runner._claim_start`` does.
		with txn.current_reads():
			raw = frappe.db.get_value(ROUTINE, routine, "outside_seen_json", for_update=True)
	else:
		raw = frappe.db.get_value(ROUTINE, routine, "outside_seen_json")
	try:
		got = json.loads(raw) if raw else {}
	except ValueError:
		return {}
	return got if isinstance(got, dict) else {}


def already(state: dict, routine: str, run: str, lock: bool = False) -> bool:
	"""True when a run of ANOTHER lineage (not this run, not its retries) already made a change
	from this same outside text: the web call's data, or every item the run read from an app
	(``content_keys``). A run with one new item is not blocked (the new item is a new text; the
	items already handled in the same answer are made again, see AR11).
	``lock``: take the routine row lock first, so a parallel run of the same text waits here until
	this one's change is committed (see ``blocked``)."""
	keys = content_keys(state)
	if not keys:
		return False
	seen = _seen(routine, lock)
	mine = _origin(state, run)
	return all(seen.get(key) and seen[key] != mine for key in keys)


def blocked(state: dict, routine: str, run: str) -> bool:
	"""``already`` for a run whose plan follows outside text: asked again right before each change,
	so two runs of the same text that both waited for the owner still make one draft.

	It takes the routine row lock (a locking read inside ``txn.current_reads``, so it sees the row
	as committed now and never fails with 1020 when the row changed after the run's snapshot) at the
	top of ``StepContext.commit``, before the run row is locked, so the lock order is the start's
	(routine, then run: ``runner._claim_start``). The lock stays until ``runner._persist_committed``
	commits the change and the mark together: a parallel run of the same text waits here, then
	reads the mark and stops. Without the lock two runs could both pass the check."""
	_no, snap = plan.snapshot(state)
	return bool((snap or {}).get("outside")) and already(state, routine, run, lock=True)


def remember(state: dict, routine: str, run: str) -> None:
	"""Keep this run's text as handled, in the transaction of the change just made. Called after a
	change was written, so a plan that was only asked or rejected leaves no mark. Does nothing for
	a run whose plan does not follow outside text."""
	_no, snap = plan.snapshot(state)
	keys = content_keys(state)
	if not keys or not (snap or {}).get("outside"):
		return
	if not frappe.get_meta(ROUTINE).has_field("outside_seen_json"):
		return
	seen = _seen(routine, lock=True)  # the row is held since ``blocked``; read the committed mark
	if all(key in seen for key in keys):
		return
	mine = _origin(state, run)
	for key in keys:  # newest last, and the first run that handled a text stays its origin
		seen[key] = seen.pop(key, mine)
	seen = dict(list(seen.items())[-SEEN_MAX:])
	# system context: the run's own routine, written in the run's transaction with the change.
	# The write acts on the row this run locked, which may be newer than its snapshot (1020).
	with txn.current_reads():
		frappe.db.set_value(ROUTINE, routine, "outside_seen_json", json.dumps(seen), update_modified=False)
