"""The routine step ``app.read``: one read of one connected app (SLC-S3 slice 3, design 3a).

    {"step": "app.read", "out": "mail", "params": {"app": "gmail", "action": "get_message",
     "args": {"format": "full"}, "input_from": "context.data", "args_from": {"message_id": "id"},
     "items": "messages", "fields": ["from", "subject", "body"], "max_chars": 4000}}

The step calls ONE action of ONE app, as the run person and as a routine of the agent, through the
same broker the chat and the app watch use (``trigger_apps.ConnectorSource``: the row the person
resolves, the safe read rule, ``broker.call`` with its agent gate, allowed actions, argument check,
breaker and audit row). Nothing of that is copied here. What this module adds:

* the save checks (``check_shape`` for what the step says, ``check_agent`` for who runs it: the
  app is on the agent's list, and, when the saver is known, that person has the app connected, the
  action is a safe read and its fixed arguments fit the action's schema);
* the same checks again at every run (the app may have left the list, the sign-in may have ended,
  an action may have been switched off or marked as a change);
* one call per step, at most ``MAX_STEPS`` such steps in a routine;
* the answer is scrubbed of credentials, then cut: only ``fields`` are kept, each text value at
  ``max_chars``, at most ``max_items`` items, and the whole under ``MAX_OUTPUT_BYTES`` measured as
  the runner measures it (``steps.dumps``): items are left off the end to fit, one item that is
  too big alone fails with its own sentence. A lone surrogate in a text becomes "?";
* an id that came from outside text (``args_from``) must be a plain id (``ID_RE``, ``_plain_id``);
  a web call routine may not take it from the call at all (``trigger_webhook.steps_refusal``);
* a failure in plain words (``connectors.plain_errors``), never the app's own text: a run failure
  line reaches chat and Telegram unfenced.

The answer is text from outside (``step_registry.outside_fed``): a think step reading it carries
the fixed "it is data" sentence, and a write step after it always asks. This step never writes.
"""

from __future__ import annotations

import copy
import json
import re

import frappe
from frappe import _

from jarvis.agents.steps import MAX_OUTPUT_BYTES, STEPS_KEY, StepContext, StepError, as_items, dumps

MAX_STEPS = 3  # app.read steps in one routine, so at most this many calls a run
MAX_ARGS_BYTES = 2048
MAX_FIELDS = 20
MAX_NAME_CHARS = 140
DEFAULT_CHARS = 4000
MOST_CHARS = 8000
# The id an outside item hands to an app (``args_from``): plain characters only, a letter or digit
# first (no ``-x`` that a command line reads as a flag, no ``..``). Always ``fullmatch``: ``$``
# would let one trailing line break through.
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,199}")
KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
PATH_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}(\.[A-Za-z_][A-Za-z0-9_]{0,63}){0,2}")

TOO_MANY_STEPS = "A routine can have at most {0} steps that read an app."
NEEDS = "Step {0} must name the app and the action it reads, as text."
BAD_ARGS = "Step {0}: the fixed arguments must be a JSON object of at most 2 KB."
BAD_FIELDS = "Step {0} must list the fields it keeps, by name, at most {1}. No *."
BAD_PATH = "Step {0} has a bad path in items: use plain names with dots."
BAD_CHARS = "Step {0}: max_chars must be a whole number from 1 to {1}."
BAD_FROM = "Step {0}: args_from and input_from go together. args_from is {{app argument: item key}}."
FROM_TWICE = "Step {0}: the argument {1} is set twice, in args and in args_from."
NOT_ON_LIST = "{0} is not on this agent's apps. Add it to the agent first."
NOT_CONNECTED = "You have not connected {0} yet. Connect it in Settings."
NOT_A_READ = "{0}: {1} is not an action that only reads, or it is switched off. Pick another action."
NOT_READY = "{0} cannot be used until its connection is tested. Open it in Settings."
BAD_ARG_VALUES = "Step {0}: the arguments do not fit {1}: {2}"
NOT_ONE_ITEM = "This step reads one item, but {0} came. Narrow the step before it first."
NOT_AN_ID = "A value for {0} is not a plain id, so nothing was asked of {1}."
NO_PLACE = "Jarvis could not find {0} in what {1} sent back."
UNREADABLE = "{0} sent back something Jarvis cannot read."
ONE = "Read 1 item from {0}."
MANY = "Read {0} items from {1}."
NOTHING = "{0} had nothing to read."
NO_FIELDS = "None of the fields this step keeps are in what {0} sent back. It has these keys: {1}. Change the fields of this step to some of them."
# Words a builder uses for a mail's parts, and the mail header or key that holds each. Gmail puts
# sender, subject and date in a list of {name, value} headers, not in keys of their own.
HEADER_WORDS = {"sender": "from", "from": "from", "subject": "subject", "date": "date", "to": "to"}
TEXT_WORDS = ("snippet", "body", "text")
MAX_KEYS_LISTED = 20
# A text value that holds JSON (Gmail sends a thread's messages as one JSON text) is read as data
# when it is at most this long. The parsed text is still outside text: nothing about the taint changes.
MAX_PARSE_CHARS = 262144
MAX_FLAT_ITEMS = 1000  # items a path that crosses lists may gather, before ``max_items`` cuts
_MISSING = object()
LISTED_KEY_RE = re.compile(r"[A-Za-z0-9_]{1,40}")
SECRET_WORDS = ("token", "key", "secret", "password", "passwd", "auth", "credential", "bearer")
# The sentences of a failure the broker or the app gave, by the key of ``connectors.plain_errors``
# (or the broker's own code). ``plain_errors.words`` says the rest.
NOT_ON_LIST_CODE = "app_not_on_agent"
NOT_A_READ_CODE = "not_a_read_action"
FIT_CODES = ("invalid_arguments", "action_unknown", "action_denied")
FIT = "{0} did not accept the settings of this step. Open the routine and check the app, the action and its arguments."
TURNED_OFF_CODE = "connector_disabled"
TURNED_OFF = "{0} is turned off. Turn it on in Settings, then run this again."
# The broker's own codes for an action an agent may not use: a Custom agent without the pick, or an
# action that changes things in a routine.
NOT_PICKED_CODE = "action_not_on_agent"
NOT_PICKED = "This agent may not use the {1} action of {0} yet. Add the action to the agent first."
NOT_A_READ_CODES = (NOT_A_READ_CODE, "action_not_in_routine", "action_needs_change_level", "action_needs_web")
BUSY = "{0} is busy. Try again in a few minutes."
ITEM_TOO_BIG = "One item from {0} is too big to keep. Keep fewer fields or lower max_chars."
LEFT_OUT = (
	"Only the first {0} of {1} items from {2} fit, so the rest were left out. "
	"Keep fewer fields or lower max_chars to fit more."
)
CUT_LINE = "Read {0} of {1} items from {2}. The rest did not fit."


# Save checks


def check_shape(n: int, params: dict, before: list[dict]) -> None:
	"""What the step says, with no agent or person needed (``step_registry.check_shape``)."""
	for key in ("app", "action"):
		value = params.get(key)
		if not isinstance(value, str) or not value.strip() or len(value) > MAX_NAME_CHARS:
			frappe.throw(_(NEEDS).format(n))
	args = params.get("args")
	if args is not None and (not isinstance(args, dict) or _size(args) > MAX_ARGS_BYTES):
		frappe.throw(_(BAD_ARGS).format(n))
	fields = params.get("fields")
	if (
		not isinstance(fields, list)
		or not fields
		or len(fields) > MAX_FIELDS
		or not all(isinstance(f, str) and KEY_RE.fullmatch(f) for f in fields)
	):
		frappe.throw(_(BAD_FIELDS).format(n, MAX_FIELDS))
	path = params.get("items")
	if path is not None and not (isinstance(path, str) and PATH_RE.fullmatch(path)):
		frappe.throw(_(BAD_PATH).format(n))
	chars = params.get("max_chars")
	if chars is not None and (
		isinstance(chars, bool) or not isinstance(chars, int) or not 1 <= chars <= MOST_CHARS
	):
		frappe.throw(_(BAD_CHARS).format(n, MOST_CHARS))
	_check_from(n, params)
	if sum(1 for row in before if row.get("step") == "app.read") >= MAX_STEPS:
		frappe.throw(_(TOO_MANY_STEPS).format(MAX_STEPS))


def _check_from(n: int, params: dict) -> None:
	args_from = params.get("args_from")
	if (args_from is None) != (params.get("input_from") is None):
		frappe.throw(_(BAD_FROM).format(n))
	if args_from is None:
		return
	if not isinstance(args_from, dict) or not args_from:
		frappe.throw(_(BAD_FROM).format(n))
	for arg, key in args_from.items():
		if not (
			isinstance(arg, str) and KEY_RE.fullmatch(arg) and isinstance(key, str) and KEY_RE.fullmatch(key)
		):
			frappe.throw(_(BAD_FROM).format(n))
		if arg in (params.get("args") or {}):
			frappe.throw(_(FROM_TWICE).format(n, arg))


def check_agent(n: int, params: dict, agent: str, owner: str | None = None) -> None:
	"""Who runs the step. Always: the app is on the agent's list (a legacy Custom agent has no
	list: its own picks decide, in the broker). With ``owner`` (the person who saves, never a
	run's start): that person has the app connected and tested, the action is a safe read, and the
	fixed arguments fit the action's schema (not checked when ``args_from`` fills some, which are
	not known until the run)."""
	from jarvis.agents import agent_apps

	app = params["app"]
	scope = agent_apps.agent_scope(agent)
	if scope is not None and app not in scope:
		frappe.throw(_(NOT_ON_LIST).format(_label(app)))
	if owner:
		_check_connection(n, params, owner)


def _check_connection(n: int, params: dict, owner: str) -> None:
	from jarvis._session import impersonate
	from jarvis.agents import agent_apps
	from jarvis.connectors import broker, policy

	app, action = params["app"], params["action"]
	label = _label(app)
	try:
		with impersonate(owner):
			row = broker._resolve_row(app)
	except Exception:
		frappe.throw(_(NOT_CONNECTED).format(label))
	if not broker.is_safe_read(row, action):
		frappe.throw(_(NOT_A_READ).format(_("Step {0}").format(n), action))
	if not broker.has_passed_test(row):
		frappe.throw(_(NOT_READY).format(label))
	# A shared sign-in app resolves for a person who never signed in: ``connected_apps`` is the
	# one readiness rule (tested, an allowed action, and the person's own sign-in).
	with impersonate(owner):
		ready = [a["key"] for a in agent_apps.connected_apps()]
	if app not in ready:
		frappe.throw(_(NOT_CONNECTED).format(label))
	if not params.get("args_from"):
		found = policy.argument_error(row, action, params.get("args") or {})
		if found:
			frappe.throw(_(BAD_ARG_VALUES).format(n, action, found[1]))


# The run


def app_read(ctx: StepContext, params: dict) -> list:
	"""One call, as the run person and as a routine of the agent. Returns the kept fields of each
	item as a list of dicts (``[]`` when there is nothing to read)."""
	from jarvis.agents import agent_apps, trigger_apps
	from jarvis.connectors import broker

	app, action = params["app"], params["action"]
	label = _label(app)
	args = _args(ctx, params, label)
	if args is None:
		return []
	scope = agent_apps.agent_scope(ctx.agent)
	if scope is not None and app not in scope:
		raise StepError(NOT_ON_LIST_CODE, _(NOT_ON_LIST).format(label))
	_ready(broker, app, label)
	source = trigger_apps.ConnectorSource(
		ctx.run_user, ctx.agent, {"app": app, "action": action, "args": args}
	)
	# The broker wrote its audit row, and may have renewed the sign-in token, before it answered.
	# A failed step rolls back to its savepoint: keep both (``trigger_apps.refresh``).
	try:
		payload = source.read(None, run_id=ctx.run)
	except trigger_apps.SourceError as e:
		_keep(failed=True)
		raise StepError(e.code, _failure(e, label, action)) from None
	except Exception:
		_keep(failed=True)
		raise
	_keep(failed=False)
	items = _items(payload, params, label)
	shaped = _shape(items[: ctx.max_items], params)
	if shaped and not any(shaped):
		raise StepError("no_fields", _(NO_FIELDS).format(label, _keys_of(items)))
	kept = _fit(shaped, label)
	if len(kept) < len(shaped):
		from jarvis.agents.steps import plan

		plan.note(ctx.state, _(LEFT_OUT).format(len(kept), len(shaped), label))
	ctx.summary_line = _result_line(ctx, label, len(kept), len(shaped))
	return kept


def _args(ctx: StepContext, params: dict, label: str) -> dict | None:
	"""The call's arguments: the fixed ones, plus each ``args_from`` value read from the ONE item
	of ``input_from``. None when that earlier step gave no item (nothing to read)."""
	args = copy.deepcopy(params.get("args") or {})
	args_from = params.get("args_from")
	if not args_from:
		return args
	items = as_items(ctx.resolve(params["input_from"]))
	if not items:
		return None
	if len(items) > 1:
		raise StepError("invalid_input", _(NOT_ONE_ITEM).format(len(items)))
	item = items[0] if isinstance(items[0], dict) else {}
	for arg, key in args_from.items():
		value = item.get(key)
		value = str(value) if isinstance(value, int) and not isinstance(value, bool) else value
		# The value is outside text: a plain id or nothing, and never echoed back.
		if not _plain_id(value):
			raise StepError("invalid_input", _(NOT_AN_ID).format(key, label))
		args[arg] = value
	return args


def _plain_id(value) -> bool:
	return isinstance(value, str) and bool(ID_RE.fullmatch(value)) and ".." not in value


def _ready(broker, app: str, label: str) -> None:
	"""The chat path's readiness rule (``tools.call_connector``): an enabled app whose connection
	has not passed a test is not called."""
	row = broker.resolve_for_status(app)
	if row is not None and row.get("enabled") and not broker.has_passed_test(row):
		raise StepError("connector_not_ready", _(NOT_READY).format(label))


def _failure(error, label: str, action: str) -> str:
	from jarvis.connectors import plain_errors

	if error.plain in NOT_A_READ_CODES:
		return _(NOT_A_READ).format(label, action)
	if error.plain == NOT_ON_LIST_CODE:
		return _(NOT_ON_LIST).format(label)
	if error.plain == NOT_PICKED_CODE:
		return _(NOT_PICKED).format(label, action)
	if error.plain == TURNED_OFF_CODE:
		return _(TURNED_OFF).format(label)
	if error.plain in FIT_CODES:
		return _(FIT).format(label)
	if error.plain == plain_errors.BUSY:
		return _(BUSY).format(label)  # a read: nothing was changed, so no "I will not repeat a change"
	return plain_errors.words(error.plain, label)


def _keep(failed: bool) -> None:
	"""Keep what the call wrote. When the step already failed, a failure of the keep itself must not
	hide that first error (it is the one the run reports)."""
	try:
		_keep_what_the_call_wrote()
	except Exception:
		if not failed:
			raise


def _keep_what_the_call_wrote() -> None:
	from jarvis.agents import runner

	runner._commit()


def _items(payload, params: dict, label: str) -> list:
	"""The list of items in the answer: the answer itself when it is a list, else the list at
	``items`` (a dot path), else the answer as ONE item. An answer that is not data is one item
	with the key ``text``."""
	path = params.get("items")
	if path:
		found = _walk(payload, [p for p in path.split(".") if p][:3])
		if found is _MISSING:
			raise StepError("no_list", _(NO_PLACE).format(path, label))
		if isinstance(found, dict):
			return [found]
		if not isinstance(found, list):
			raise StepError("no_list", _(NO_PLACE).format(path, label))
		return found
	if isinstance(payload, list):
		return payload
	if isinstance(payload, dict):
		return [payload]
	raise StepError("no_list", _(UNREADABLE).format(label))


def _loose(value):
	"""``value``, or what it holds when it is a short text that parses as a JSON object or list."""
	if not isinstance(value, str) or len(value) > MAX_PARSE_CHARS:
		return value
	text = value.strip()
	if text[:1] not in ("{", "["):
		return value
	try:
		parsed = json.loads(text)
	except (ValueError, RecursionError):
		return value
	return parsed if isinstance(parsed, (dict, list)) else value


def _walk(value, keys: list):
	"""``value`` at the dot path ``keys``, reading JSON text on the way and flattening lists: a
	path that crosses a list gives the matching values of every entry in one list (``threads.messages``
	is one item per message across all threads). ``_MISSING`` when no entry has the path."""
	value = _loose(value)
	if not keys:
		return value
	if isinstance(value, list):
		out, seen = [], False
		for entry in value:
			found = _walk(entry, keys)
			if found is _MISSING:
				continue
			seen = True
			out.extend(found if isinstance(found, list) else [found])
			if len(out) >= MAX_FLAT_ITEMS:
				return out[:MAX_FLAT_ITEMS]
		return out if seen else _MISSING
	if isinstance(value, dict) and keys[0] in value:
		return _walk(value[keys[0]], keys[1:])
	return _MISSING


def _shape(items: list, params: dict) -> list:
	"""Each item as ``{field: value}`` for the fields asked for and present: a text cut to
	``max_chars``, a number or a flag as it is, a list or an object as compact JSON text (cut the
	same). Credential-shaped values are masked before any cut, so no secret survives as a
	fragment."""
	from jarvis.connectors.secret_scrub import scrub_counted

	limit = params.get("max_chars") or DEFAULT_CHARS
	fields = params["fields"]
	try:
		scrubbed, _count = scrub_counted([i for i in items if isinstance(i, dict)])
	except Exception:
		raise StepError("unreadable", _(UNREADABLE).format(_label(params["app"]))) from None
	out = []
	for item in scrubbed:
		row = {}
		for field in fields:
			value = _value_of(item, field)
			if value is None:
				continue
			if isinstance(value, (dict, list)):
				value = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
			if isinstance(value, str):
				value = _clean(value[:limit])
			elif not isinstance(value, (bool, int, float)):
				continue
			row[field] = value
		out.append(row)
	return out


def _value_of(item: dict, field: str):
	"""The item's value for ``field``: the key itself, then the same key in other letter case, then
	(for a mail item) the common word mapped to a header or to the snippet."""
	if item.get(field) is not None:
		return _loose(item[field]) if field in ("payload", "headers") else item[field]
	low = field.lower()
	for key, value in item.items():
		if isinstance(key, str) and key.lower() == low and value is not None:
			return value
	header = HEADER_WORDS.get(low)
	if header:
		found = _header(item, header)
		if found is not None:
			return found
	if low in TEXT_WORDS:
		for key in ("snippet", "body", "text"):
			if isinstance(item.get(key), str):
				return item[key]
	return None


def _header(item: dict, name: str):
	"""The value of mail header ``name`` in ``item.headers`` or ``item.payload.headers`` (a list of
	{name, value}), or None."""
	payload = _loose(item.get("payload"))
	for headers in (
		_loose(item.get("headers")),
		_loose(payload.get("headers")) if isinstance(payload, dict) else None,
	):
		if not isinstance(headers, list):
			continue
		for h in headers:
			if isinstance(h, dict) and str(h.get("name", "")).lower() == name:
				return h.get("value")
	return None


def _keys_of(items: list) -> str:
	"""The key names of the first item (names only, never values), for the plain failure line.
	The names are text from outside: only plain short identifiers, none that looks like a
	credential, at most ``MAX_KEYS_LISTED``."""
	first = next((i for i in items if isinstance(i, dict)), {})
	keys = [k for k in first if isinstance(k, str) and LISTED_KEY_RE.fullmatch(k) and not _secretish(k)]
	return ", ".join(keys[:MAX_KEYS_LISTED]) or _("none")


def _secretish(key: str) -> bool:
	low = key.lower().replace("_", "").replace("-", "")  # pass_word, api-key and the like
	return any(word in low for word in SECRET_WORDS)


def _clean(text: str) -> str:
	"""``text`` with each lone surrogate (an app's broken JSON escape) turned into "?": it would
	not encode, so it would fail the hash, the model call and the write of the run."""
	return text.encode("utf-8", "replace").decode("utf-8")


def _fit(kept: list, label: str) -> list:
	"""The items that fit under ``MAX_OUTPUT_BYTES``, measured as the runner measures the step's
	output (``steps.dumps``: the escaped text, so a non-English text counts about 6 bytes a
	character): the first items, the rest left off. One item that is too big alone is an error."""
	size = 2  # the brackets
	for n, item in enumerate(kept):
		size += len(dumps(item).encode()) + (1 if n else 0)  # and the comma
		if size > MAX_OUTPUT_BYTES:
			if not n:
				raise StepError("too_much_data", _(ITEM_TOO_BIG).format(label))
			return kept[:n]
	return kept


def _result_line(ctx: StepContext, label: str, count: int, total: int | None = None) -> str | None:
	"""The run's result line for a routine that ends here ("Read 3 items from Gmail."). Not set when
	a step after this one writes or tells the person: that step ends the run in its own words, and
	a ping for every read is noise."""
	from jarvis.agents import step_registry

	for row in state_steps(ctx):
		if int(row.get("step_no") or 0) <= ctx.step_no:
			continue
		spec = step_registry.spec(row.get("step"))
		if spec is not None and (spec.writes or spec.kind == "notify"):
			return ctx.summary_line
	if not count:
		return _(NOTHING).format(label)
	if total is not None and total > count:
		return _(CUT_LINE).format(count, total, label)
	return _(ONE).format(label) if count == 1 else _(MANY).format(count, label)


def state_steps(ctx: StepContext) -> list:
	return ctx.state.get(STEPS_KEY) or []


# helpers


def _label(app) -> str:
	try:
		from jarvis.agents import agent_apps

		return agent_apps.labels([app]).get(app) or str(app)
	except Exception:
		return str(app)


def _size(value) -> int:
	try:
		return len(json.dumps(value))
	except (TypeError, ValueError, RecursionError):
		return MAX_ARGS_BYTES + 1
