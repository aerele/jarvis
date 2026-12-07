"""A routine that follows text from outside (routine app steps design 4, slice 2).

A web call or a message from an app can start a routine with text nobody on the site wrote
(``context.data``). The routine may read it with a think step and make a DRAFT from it, but never
by itself unless the owner said so:

- ``plan_source``: the words for where the text came from when a write step of the run follows it
  (``step_registry.outside_fed``), else None. Static, from the saved steps.
- ``LINE``: the taint line on the run's card, the same wording as the chat card
  (``chat.app_taint``): "This came from the web call. Check that you asked for it."
- ``by_itself``: the routine's ``apps_by_itself`` (set only by the owner's own answer,
  ``routine_store.set_apps_by_itself``). Off, such a plan always asks, even when the routine runs
  by itself. The money cap (``plan.over_cap``) asks on top of it, even when it is on.
- ``already`` / ``remember``: never twice. The same web call text must not make a second draft,
  even after the call's replay window, or under a new call id. The text is kept as a hash with the
  run that first changed something, in the same transaction as that change. An app message is once
  per message id already (``trigger_apps``: the run's unique key), and runs are never pruned.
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
ALREADY = "This text was already handled by an earlier run, so nothing was made again."
# The web calls remembered, newest last: one 32 character key each.
SEEN_MAX = 200
KEY_CHARS = 32


def plan_source(state: dict, routine: str, from_no: int = 0) -> str | None:
	"""Where the text came from, in words, when a write step from ``from_no`` on follows text from
	outside; None when none does."""
	rows = state.get(S.STEPS_KEY) or []
	for row in plan.write_rows(state, from_no):
		if step_registry.outside_fed(rows, plan.source_of(row), state.get(S.START_KEY)):
			return source_words(state, routine)
	return None


def raw_text(state: dict):
	"""The run's RAW text from outside, what ``found_in_text`` and the match judge a value against:
	``context.data`` (a web call's or an app message's data), and the answer of every ``app.read``
	step that ran (``step_registry.OUTSIDE_STEPS``). ``context.data`` alone when no app step ran,
	so a run without one is judged exactly as before. None when there is no text at all."""
	data = (state.get(S.CONTEXT) or {}).get("data")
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
	"""What the text is called on the card: the web call, or the app's name for an app message."""
	start = state.get(S.START_KEY)
	if start == "webhook":
		return _(WEB_CALL)
	if start == "app_event":
		return _app_label(routine) or _(APP_MESSAGE)
	return _read_label(state) or _(PLAIN_TEXT)


def _read_label(state: dict) -> str | None:
	"""The name of the app a routine's ``app.read`` step reads, for the first one."""
	from jarvis.agents import agent_apps

	for row in state.get(S.STEPS_KEY) or []:
		if row.get("step") in step_registry.OUTSIDE_STEPS:
			key = (step_registry.params_of(row) or {}).get("app")
			if isinstance(key, str) and key:
				return " ".join(str(agent_apps.labels([key]).get(key) or key).split())[:60] or None
	return None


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


def by_itself(routine: str) -> bool:
	"""The owner allowed outside text to change things with no question. Read fresh, and off when
	the column is not there yet (code before migrate: nobody could have allowed it)."""
	if not frappe.get_meta(ROUTINE).has_field("apps_by_itself"):
		return False
	return bool(cint(frappe.db.get_value(ROUTINE, routine, "apps_by_itself")))


# Never twice


def content_key(state: dict) -> str | None:
	"""The key of the run's outside text: its hash, or None when the run has none."""
	data = (state.get(S.CONTEXT) or {}).get("data")
	if data in (None, "", {}, []):
		return None
	body = json.dumps(data, sort_keys=True, default=str, ensure_ascii=False, separators=(",", ":"))
	return hashlib.sha256(body.encode()).hexdigest()[:KEY_CHARS]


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
	"""True when a web call run of ANOTHER lineage (not this run, not its retries) already made a
	change from this same text. Only a web call: an app message has its own once per id.
	``lock``: take the routine row lock first, so a parallel run of the same text waits here until
	this one's change is committed (see ``blocked``)."""
	key = content_key(state)
	if state.get(S.START_KEY) != "webhook" or key is None:
		return False
	first = _seen(routine, lock).get(key)
	return bool(first) and first != _origin(state, run)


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
	key = content_key(state)
	if state.get(S.START_KEY) != "webhook" or key is None or not (snap or {}).get("outside"):
		return
	if not frappe.get_meta(ROUTINE).has_field("outside_seen_json"):
		return
	seen = _seen(routine, lock=True)  # the row is held since ``blocked``; read the committed mark
	if key in seen:
		return
	seen[key] = _origin(state, run)
	seen = dict(list(seen.items())[-SEEN_MAX:])
	# system context: the run's own routine, written in the run's transaction with the change.
	# The write acts on the row this run locked, which may be newer than its snapshot (1020).
	with txn.current_reads():
		frappe.db.set_value(ROUTINE, routine, "outside_seen_json", json.dumps(seen), update_modified=False)
