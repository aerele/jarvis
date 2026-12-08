"""App event starts by polling (SLC-T4; apps design 7.2 R-2, step library 1i-1, M-124
SQ15b A).

No connected app pushes events to us today (``connectors/mcp_client.py`` only asks and
answers), so a routine with ``trigger_type = "app_event"`` names, in ``trigger_config``,
one READ action of one app on its agent's list:

    {"app": "<connector key>", "action": "<read action>", "args": {...},
     "since_arg": "<arg that takes the cursor>", "items": "<path to the list>",
     "id": "<item id field>", "time": "<item time field>", "fields": ["<kept fields>"]}

Only ``app`` and ``action`` are required (the routine's screen sends ``app``, ``action`` and
``args``, wave 18). Without ``items`` the list is found in the answer (``_auto_items``:
the answer itself when it is a list, else its one top-level list of objects); without
``id`` each item's ``"id"`` is its id; without ``fields`` an event keeps the plain top-level
values of its item (at most ``MAX_FIELDS``).

Every ``EVERY_MINUTES`` the routine's source is polled (``EventSource.poll(cursor)``,
shaped like MCP Events: it returns ``[{"id", "data", "time"}]`` and the next cursor, so a
push source can replace it later). Rules:

* As the owner, through the broker, as a routine of the agent: the broker's agent gate
  then allows only a SAFE READ of an app on the agent's list (``_agent_action_denial``
  with ``routine=True``), with the owner's own connection.
* New activity only: the first poll records what is there and starts nothing.
* Once per event: ids seen are kept (the last ``MAX_SEEN``) and each run has the event id
  in its unique dedupe key.
* Bounded: at most ``MAX_ENABLED_PER_SITE`` such routines on a site (SQ15) and
  ``MAX_ENABLED_PER_OWNER`` per person,
  ``MAX_EVENTS_PER_POLL`` events a poll, ``MAX_PER_TICK`` routines a tick. A failing
  poll tells the owner once a day, in plain words, with no app text.
* Every start goes through ``triggers._start`` (door, hourly cap, kept starts) with
  ``context = {"event": "app_event", "app": key, "data": {kept fields}}``.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from jarvis.agents import triggers
from jarvis.agents.trigger_webhook import MAX_BODY_BYTES

DOCTYPE = "Jarvis Routine"
KIND = "app_event"
EVERY_MINUTES = 5
MAX_ENABLED_PER_SITE = 10
MAX_ENABLED_PER_OWNER = 3  # security review finding 5: one person cannot take every slot
MAX_PER_TICK = 10
MAX_EVENTS_PER_POLL = 50
MAX_SEEN = 500
MAX_ARGS_BYTES = 2048
MAX_FIELDS = 20
MAX_VALUE_CHARS = 1000
DEFAULT_ID = "id"
MAX_SETTING_CHARS = 140  # each text setting and each field name (security review finding 8)
MAX_TIME_CHARS = 200  # an event's time, as the app sent it
MAX_EVENT_BYTES = MAX_BODY_BYTES  # an event's data, as JSON: in line with a web call's body
CONFIG_KEYS = ("app", "action", "args", "since_arg", "items", "id", "time", "fields")
POLL_FAILED = "it could not read {0} for new events. {1}"
NOT_READY = "it cannot use that app now"
# "Check the watch" (wave 18 follow-up): one real read when the screen saves an app event and
# when it is switched on, so a watch that can never start a run is caught while the person is
# there. A person may ask for at most WATCH_CHECKS_PER_HOUR such reads (no poll budget existed).
WATCH_CHECKS_PER_HOUR = 20
WATCH_KEY = "jarvis:agent_app_watch_check:{owner}:{hour}"
WATCH_TTL_SEC = 3600
NO_LIST = "Jarvis could not find a list of items in what this app sends back. Pick another thing to watch."
UNREACHABLE = "Jarvis could not reach {0} just now. Try again in a few minutes."
TOO_OFTEN = "Jarvis checked your apps too often in the last hour. Try again later."
SEES = "Jarvis can see {0} items there now. New ones will start this routine."
SEES_ONE = "Jarvis can see 1 item there now. New ones will start this routine."
SEES_NONE = "There is nothing there now. New items will start this routine."
# A switch on that the read refused: the routine is left off and its caller says why.
OFF_NOTE = "{0} The routine is off."
# A poll whose answer has no usable list any more (the app changed it): the owner is told once
# after this many in a row; the routine stays on and keeps polling.
BAD_POLLS_BEFORE_NOTE = 3
CHANGED_ANSWER = "it can no longer find a list of items in what {0} sends back"


class SourceError(Exception):
	"""A poll that did not work; ``code`` is the broker's code, never app text. ``plain`` is the
	key of ``connectors.plain_errors`` that says what went wrong (a sign-in that ended, a missing
	permission), the code itself when the app's answer does not tell more."""

	def __init__(self, code: str, plain: str | None = None):
		super().__init__(code)
		self.code = code
		self.plain = plain or code


class ShapeError(SourceError):
	"""The app answered, but with no list of items that carry an id (``_verdict``)."""

	def __init__(self):
		super().__init__("no_list")


class EventSource:
	"""Where an app-event routine reads its events. ``poll(cursor)`` returns
	``(events, next_cursor)``; each event is ``{"id": str, "data": dict, "time": str|None}``,
	oldest first."""

	def poll(self, cursor: str | None) -> tuple[list[dict], str | None]:
		raise NotImplementedError


class ConnectorSource(EventSource):
	"""One read action of one connected app, called as the routine owner and as a routine
	of the agent, so the broker's agent gate allows only safe reads of a listed app."""

	def __init__(self, owner: str, agent: str, config: dict):
		self.owner, self.agent, self.config = owner, agent, config

	def poll(self, cursor):
		items, how = _locate(self.read(cursor), self.config.get("items"))
		verdict = _verdict(items, how, self.config, strict=False)
		if verdict == "bad":
			raise ShapeError()
		items = items if verdict == "ok" else []
		return events_of(items, self.config), _next_cursor(items, self.config, cursor)

	def read(self, cursor, run_id: str | None = None):
		"""The app's answer as data (``_payload``). Raises ``SourceError`` when it did not work.
		``run_id``: the routine run that asks (``app.read`` step), written on the audit row."""
		from jarvis.connectors import broker

		args = dict(self.config.get("args") or {})
		if cursor and self.config.get("since_arg"):
			args[self.config["since_arg"]] = cursor
		with as_routine_of(self.agent, self.owner):
			# Checked again at every poll, not only at switch-on: for a Custom agent the
			# broker's gate allows any picked action, read or not.
			try:
				row = broker._resolve_row(self.config["app"])
			except Exception:
				raise SourceError("not_connected") from None
			if not broker.is_safe_read(row, self.config["action"]):
				raise SourceError("not_a_read_action")
			extra = {"run_id": run_id} if run_id else {}
			answer = broker.call(self.config["app"], self.config["action"], args, **extra)
		if not answer.get("ok"):
			from jarvis.connectors import plain_errors

			error = answer.get("error") or {}
			code = str(error.get("code") or "failed")[:40]
			raise SourceError(code, plain_errors.code_of({**error, "code": code}))
		return _payload(answer.get("result"))


@contextmanager
def as_routine_of(agent: str, owner: str):
	"""Act as ``owner`` and as a routine step of ``agent`` (the flags ``agent_context`` reads)."""
	from jarvis._session import impersonate

	flags = frappe.flags
	previous = (flags.get("in_agent_routine"), flags.get("agent_routine_agent"))
	flags.in_agent_routine, flags.agent_routine_agent = True, agent
	try:
		with impersonate(owner):
			yield
	finally:
		flags.in_agent_routine, flags.agent_routine_agent = previous


def events_of(items, config: dict) -> list[dict]:
	"""Items as events: the id field (required), the kept fields (plain values only), the
	time field. Items without an id are skipped. The app's answer is untrusted: without
	``fields`` only text keys of at most ``MAX_SETTING_CHARS`` are kept, the time is cut to
	``MAX_TIME_CHARS``, and an event's data stays under ``MAX_EVENT_BYTES`` (the web call's
	body cap): fields past it are left out, the event itself is kept."""
	out = []
	id_field = config.get("id") or DEFAULT_ID
	for item in items if isinstance(items, list) else []:
		if not isinstance(item, dict):
			continue
		ident = item.get(id_field)
		if ident in (None, "") or isinstance(ident, (dict, list)):
			continue
		if "fields" in config:
			kept = config["fields"] or []
		else:
			kept = [k for k in item if isinstance(k, str) and len(k) <= MAX_SETTING_CHARS][:MAX_FIELDS]
		time = item.get(config.get("time")) if config.get("time") else None
		out.append(
			{
				"id": str(ident)[:200],
				"data": _event_data(item, kept),
				"time": str(time)[:MAX_TIME_CHARS] if time is not None else None,
			}
		)
	return out


def _event_data(item: dict, kept: list) -> dict:
	"""The plain values of ``kept`` fields, each text cut to ``MAX_VALUE_CHARS``, in all at
	most ``MAX_EVENT_BYTES`` as JSON (a field that does not fit is left out)."""
	data, size = {}, 2  # the braces of the whole
	for field in kept:
		value = item.get(field)
		if isinstance(value, str):
			value = value[:MAX_VALUE_CHARS]
		elif not isinstance(value, (bool, int, float)):
			continue
		try:
			# its own pair plus 2 bytes (the ", " between pairs), so the sum never falls short
			piece = len(json.dumps({field: value}).encode())
		except (TypeError, ValueError):
			continue  # a float that JSON cannot hold
		if size + piece > MAX_EVENT_BYTES:
			continue
		data[field] = value
		size += piece
	return data


def _next_cursor(items, config: dict, cursor):
	"""The largest item time when the routine names a time field, else the cursor as it was."""
	times = [e["time"] for e in events_of(items, config) if e["time"]]
	return max(times) if times else cursor


def _auto_items(payload):
	"""The list of items in an answer when the routine names no path: the answer itself when
	it is a list, else its only top-level list of objects (None when there is not exactly one)."""
	if isinstance(payload, list):
		return payload
	if not isinstance(payload, dict):
		return None
	lists = [v for v in payload.values() if isinstance(v, list) and v and all(isinstance(i, dict) for i in v)]
	if len(lists) == 1:
		return lists[0]
	others = [v for v in payload.values() if isinstance(v, list)]
	return [] if not lists and others and not any(others) else None


def _locate(payload, path) -> tuple[list | None, str]:
	"""``(items, how)``: ``how`` is ``list`` (found), ``missing`` (no list there and none
	deeper: an app may leave out an empty list), ``hidden`` (a list is in the answer but not
	where it can be used: deeper, more than one, or of plain values) or ``unreadable`` (not
	data)."""
	if not isinstance(payload, (dict, list)):
		return None, "unreadable"
	items = _at(payload, path) if path else _auto_items(payload)
	if isinstance(items, list):
		return items, "list"
	return None, "hidden" if _has_list(payload) else "missing"


def _has_list(value, depth: int = 0) -> bool:
	if isinstance(value, list):
		return bool(value)
	if isinstance(value, dict) and depth < 3:
		return any(_has_list(v, depth + 1) for v in value.values())
	return False


def _verdict(items, how: str, config: dict, *, strict: bool) -> str:
	"""``ok`` (a list whose items carry an id), ``empty`` (a list with nothing in it) or
	``bad``. ``strict`` (the check while the person is there) also calls an answer with no
	list at all bad; a poll takes it as empty, since apps often leave out an empty list."""
	if how == "list":
		if not items:
			return "empty"
		return "ok" if events_of(items, config) else "bad"
	if how == "missing" and not strict:
		return "empty"
	return "bad"


def _payload(result):
	"""The MCP ``tools/call`` result as data: ``structuredContent``, else the first text
	block read as JSON."""
	if not isinstance(result, dict):
		return None
	if isinstance(result.get("structuredContent"), (dict, list)):
		return result["structuredContent"]
	for block in result.get("content") or []:
		if isinstance(block, dict) and block.get("type") == "text":
			try:
				return json.loads(block.get("text") or "")
			except ValueError:
				return None
	return None


def _at(value, path):
	"""``value`` at a dot path (at most 3 keys); the value itself with no path."""
	for key in [p for p in str(path or "").split(".") if p][:3]:
		value = value.get(key) if isinstance(value, dict) else None
	return value


# Save rules


def config_of(raw) -> dict:
	from jarvis.agents import trigger_webhook

	return trigger_webhook.config_of(raw)


def validate(doc) -> None:
	"""Save rules for ``trigger_config``; when on: the app is on the agent's list, the action
	is a safe read for the owner, and the site has room (``MAX_ENABLED_PER_SITE``)."""
	config = config_of(doc.get("trigger_config"))
	unknown = sorted(set(config) - set(CONFIG_KEYS))
	if unknown:
		frappe.throw(_("These start settings are not known: {0}.").format(", ".join(unknown)))
	for key in ("app", "action"):
		if not isinstance(config.get(key), str) or not config[key].strip():
			frappe.throw(_("The app event needs {0}.").format(key))
	for key in ("items", "id", "since_arg", "time"):
		if config.get(key) is not None and not isinstance(config[key], str):
			frappe.throw(_("The start setting {0} must be text.").format(key))
	args = config.get("args") or {}
	if not isinstance(args, dict) or _json_size(args) > MAX_ARGS_BYTES:
		frappe.throw(_("The app event's arguments must be a JSON object of at most 2 KB."))
	fields = config.get("fields") or []
	if (
		not isinstance(fields, list)
		or len(fields) > MAX_FIELDS
		or not all(isinstance(f, str) for f in fields)
	):
		frappe.throw(_("Name at most {0} fields of each event, as a list.").format(MAX_FIELDS))
	for key in ("app", "action", "items", "id", "since_arg", "time"):
		if len(config.get(key) or "") > MAX_SETTING_CHARS:
			frappe.throw(
				_("The start setting {0} can be at most {1} characters.").format(key, MAX_SETTING_CHARS)
			)
	if any(len(f) > MAX_SETTING_CHARS for f in fields):
		frappe.throw(_("Each field name can be at most {0} characters.").format(MAX_SETTING_CHARS))
	if not cint(doc.enabled):
		return
	_check_app(doc.agent, doc.routine_owner, config)
	before = doc.get_doc_before_save()
	if before and cint(before.enabled) and before.trigger_type == KIND:
		return  # already on: a new watch is read after the save (``refresh``), like a switch on
	others = {"enabled": 1, "trigger_type": KIND, "name": ["!=", doc.name or ""]}
	if frappe.db.count(DOCTYPE, others) >= MAX_ENABLED_PER_SITE:
		frappe.throw(
			_(
				"This site already has {0} routines that check apps for new events. Switch one off first."
			).format(MAX_ENABLED_PER_SITE)
		)
	if frappe.db.count(DOCTYPE, {**others, "routine_owner": doc.routine_owner}) >= MAX_ENABLED_PER_OWNER:
		frappe.throw(
			_("You can have {0} routines on that check apps for new events. Switch one off first.").format(
				MAX_ENABLED_PER_OWNER
			)
		)
	# The real read of the app runs after the save (``refresh``), never here: see there.


def check_watch(agent: str, owner: str, config: dict) -> dict:
	"""One real read of the routine's action, as ``owner`` and as a routine of ``agent``,
	through the same broker path as the poll (its gate and timeouts). Starts no run and writes
	nothing. Returns ``{ok, code, count, text, state}``: ``code`` is ``ok`` (a list with ids;
	``count`` of them), ``empty``, ``no_list`` (no usable list or no ids), ``unreachable``
	(not connected, not a read, a failed or refused call) or ``too_often`` (over
	``WATCH_CHECKS_PER_HOUR`` for this person). ``state`` is the poll state of what it saw
	(``ok`` and ``empty`` only)."""
	label = _app_label(config.get("app"))
	if not _take_check(owner):
		return {"ok": False, "code": "too_often", "count": None, "text": _(TOO_OFTEN), "state": None}
	try:
		with triggers._keep_messages():
			payload = ConnectorSource(owner, agent, config).read(None)
			items, how = _locate(payload, config.get("items"))
	except Exception as e:
		# A failed call, or anything else: the save must not fail on the check, and a
		# switch on is refused with a sentence, never an error page.
		if not isinstance(e, SourceError):
			triggers._log_quietly("Routine app watch check failed", frappe.get_traceback())
		return {
			"ok": False,
			"code": "unreachable",
			"count": None,
			"text": _(UNREACHABLE).format(label),
			"state": None,
		}
	verdict = _verdict(items, how, config, strict=True)
	if verdict == "bad":
		return {"ok": False, "code": "no_list", "count": None, "text": _(NO_LIST), "state": None}
	events = events_of(items, config) if verdict == "ok" else []
	count = len(events)
	text = _(SEES_NONE) if not count else _(SEES_ONE) if count == 1 else _(SEES).format(count)
	state = {"cursor": _next_cursor(items, config, None), "seen": [e["id"] for e in events][-MAX_SEEN:]}
	return {"ok": True, "code": "ok" if count else "empty", "count": count, "text": text, "state": state}


def public_watch(verdict: dict | None) -> dict | None:
	"""The verdict as the screen gets it: ``{ok, code, count, text}`` (never the state)."""
	if not verdict:
		return None
	return {k: verdict.get(k) for k in ("ok", "code", "count", "text")}


def take_watch(routine: str) -> dict | None:
	"""The switch-on check of ``routine`` made in this request, once (``set_routine_enabled``)."""
	return (frappe.flags.get("agent_app_watch") or {}).pop(routine, None)


def _take_check(owner: str) -> bool:
	"""Count one check for ``owner`` this hour; False when over the limit (fails open when the
	cache cannot be reached: the broker's own limits still hold)."""
	try:
		key = frappe.cache.make_key(WATCH_KEY.format(owner=owner, hour=now_datetime().strftime("%Y%m%d%H")))
		used = frappe.cache.incr(key)
		if used == 1:
			frappe.cache.expire(key, WATCH_TTL_SEC)
		return used <= WATCH_CHECKS_PER_HOUR
	except Exception:
		return True


def _app_label(key) -> str:
	from jarvis.agents import agent_apps

	try:
		return agent_apps.labels([key]).get(key) or str(key or "the app")
	except Exception:
		return str(key or "the app")


def _json_size(value) -> int:
	"""Characters of ``value`` as JSON; one more than any limit when it cannot be written as
	JSON (nested too deep included), so it is refused with the size sentence."""
	try:
		return len(json.dumps(value))
	except (TypeError, ValueError, RecursionError):
		return MAX_ARGS_BYTES + 1


def _check_app(agent: str, owner: str, config: dict) -> None:
	from jarvis._session import impersonate
	from jarvis.agents import agent_apps
	from jarvis.connectors import broker

	if config["app"] not in agent_apps.keys(agent):
		frappe.throw(_("Add {0} to this agent's apps first.").format(config["app"]))
	try:
		with impersonate(owner):
			row = broker._resolve_row(config["app"])
	except Exception:
		frappe.throw(_("You have not connected {0} yet.").format(config["app"]))
	if not broker.is_safe_read(row, config["action"]):
		frappe.throw(
			_("A routine can only check an app with a read action. {0} is not one.").format(config["action"])
		)


def refresh(doc) -> None:
	"""After a save (``on_update``). Switched on, or a new watch or agent while on: the one real
	read (``check_watch``) is made HERE, after every save rule passed, and nothing after it
	raises. A refresh token the read rotated (``connectors.oauth._refresh_mcp_oauth_token``
	saves it without a commit) and the read's Connector Log row so ride the request's commit;
	a throw would roll both back and a rotating provider would need a new sign-in (F-B1).

	* Read refused (``no_list``, ``unreachable``, ``too_often``): the routine is put back off
	  in this same request, its failed run count as it was; the verdict is kept for the caller
	  (``take_watch``), and a save from the desk shows the sentence (``OFF_NOTE``).
	* Read good: what it saw becomes the first poll (no gap before it) and the next poll is in
	  ``EVERY_MINUTES``.
	* Off, or another kind: off the poll."""
	on = cint(doc.enabled) and doc.trigger_type == KIND
	before = doc.get_doc_before_save()
	fields = ("enabled", "trigger_type", "trigger_config", "agent")
	changed = not before or any(before.get(f) != doc.get(f) for f in fields)
	if not on:
		values = {"next_run_at": None, "trigger_state": None}
	elif not changed:
		return
	else:
		verdict = check_watch(doc.agent, doc.routine_owner, config_of(doc.trigger_config))
		frappe.flags.setdefault("agent_app_watch", {})[doc.name] = public_watch(verdict)
		values = _after_check(doc, before, verdict)
	frappe.db.set_value(DOCTYPE, doc.name, values, update_modified=False)
	doc.update(values)


def _after_check(doc, before, verdict: dict) -> dict:
	"""The columns to write after the switch-on read (``refresh``)."""
	if not verdict.get("ok"):
		if not doc.flags.get("from_agents_api"):
			# A save from the desk: the person sees why it is off. The API callers show the
			# verdict themselves (``take_watch``), so it is not said twice.
			frappe.msgprint(_(OFF_NOTE).format(verdict.get("text") or _(NO_LIST)))
		return {
			"enabled": 0,
			"next_run_at": None,
			"trigger_state": None,
			"failed_runs": cint(before.get("failed_runs")) if before else 0,
		}
	if verdict.get("state"):
		# The read just now: what it saw is old news, so the next poll starts runs only for
		# newer items (no gap between switching on and the first poll).
		return {
			"next_run_at": now_datetime() + timedelta(minutes=EVERY_MINUTES),
			"trigger_state": json.dumps(verdict["state"]),
		}
	return {"next_run_at": now_datetime(), "trigger_state": None}


# The poll


def poll_app_events() -> None:
	"""Scheduler job, every 5 minutes: poll the app-event routines that are due. The next
	poll time moves first."""
	if triggers.triggers_off():
		return
	# system context (scheduler): every person's enabled app-event routines; each polls as its owner
	rows = frappe.get_all(
		DOCTYPE,
		filters={"enabled": 1, "trigger_type": KIND, "next_run_at": ["<=", now_datetime()]},
		fields=["name", "agent", "routine_owner", "trigger_config", "trigger_state"],
		order_by="next_run_at asc",
		limit_page_length=MAX_PER_TICK,
	)
	with triggers._keep_messages():
		for row in rows:
			frappe.db.set_value(
				DOCTYPE,
				row.name,
				"next_run_at",
				now_datetime() + timedelta(minutes=EVERY_MINUTES),
				update_modified=False,
			)
			try:
				poll(row)
			except Exception:
				triggers._log_quietly(f"Routine app poll failed: {row.name}", frappe.get_traceback())


def source_for(row) -> EventSource:
	return ConnectorSource(row.routine_owner, row.agent, config_of(row.trigger_config))


def poll(row, source: EventSource | None = None) -> int:
	"""One routine: start a run per new event; returns how many starts were asked for."""
	from jarvis.agents import door

	owner = row.routine_owner
	try:
		door.check(row.agent, owner, kind="routine")  # paused, draft, access, budget
	except Exception as e:
		triggers.note_skipped(row.name, owner, triggers._plain(e))
		return 0
	config = config_of(row.trigger_config)
	state = _state(row.trigger_state)
	try:
		events, cursor = (source or source_for(row)).poll(state.get("cursor") if state else None)
	except ShapeError:
		_bad_answer(row, state, config)
		return 0
	except SourceError as e:
		from jarvis.connectors import plain_errors

		label = _app_label(config.get("app"))
		# The app's own words never go into the note: only the sentence written for the case.
		triggers.note_skipped(row.name, owner, POLL_FAILED.format(label, plain_errors.words(e.plain, label)))
		return 0
	whole = len(events) <= MAX_EVENTS_PER_POLL
	events = events[:MAX_EVENTS_PER_POLL]
	if state is None or state.get("unprimed"):
		_save(row.name, cursor, [e["id"] for e in events])
		return 0  # first poll: what is there now is old news
	seen = list(state.get("seen") or [])
	known = set(seen)
	done: list[dict] = []  # events dealt with, in order: seen before, or started or kept now
	asked = 0
	for event in events:
		if event["id"] not in known:
			digest = hashlib.sha256(event["id"].encode()).hexdigest()[:64]
			context = {
				"dedupe_key": f"{row.name}:ae:{digest}",
				"event": KIND,
				"app": config.get("app"),
				"data": event["data"],
			}
			outcome = triggers._start(row.name, KIND, owner, context, pending_id=f"ae:{event['id']}")
			if outcome not in (triggers.STARTED, triggers.HELD):
				break  # refused: this event and the rest wait for the next poll
			seen.append(event["id"])
			known.add(event["id"])
			asked += 1
		done.append(event)
	# The cursor moves only past what was dealt with, so nothing is skipped.
	finished = whole and len(done) == len(events)
	_save(row.name, cursor if finished else _last_time(done, state), seen[-MAX_SEEN:])
	return asked


def _bad_answer(row, state: dict | None, config: dict) -> None:
	"""A poll with no usable list: count it in the state (the cursor and seen ids stay as they
	were, so no event is lost) and, from the ``BAD_POLLS_BEFORE_NOTE``-th in a row, tell the
	owner (``note_skipped``: once a day at most, so a note taken by another skip that day is
	sent on a later day). A good poll clears the count (``_save``). The routine stays on."""
	kept = dict(state) if state else {"cursor": None, "seen": [], "unprimed": True}
	kept["bad"] = cint(kept.get("bad")) + 1
	frappe.db.set_value(DOCTYPE, row.name, "trigger_state", json.dumps(kept), update_modified=False)
	if kept["bad"] >= BAD_POLLS_BEFORE_NOTE:
		label = _app_label(config.get("app"))
		triggers.note_skipped(row.name, row.routine_owner, CHANGED_ANSWER.format(label))


def _last_time(events: list, state: dict | None):
	"""The newest time among ``events``, else the cursor the routine had."""
	times = [e["time"] for e in events if e.get("time")]
	return max(times) if times else (state or {}).get("cursor")


def _state(raw) -> dict | None:
	if not raw:
		return None
	try:
		value = json.loads(raw)
	except ValueError:
		return None
	return value if isinstance(value, dict) else None


def _save(routine: str, cursor, seen: list) -> None:
	frappe.db.set_value(
		DOCTYPE, routine, "trigger_state", json.dumps({"cursor": cursor, "seen": seen}), update_modified=False
	)
