"""Agent stack pins (M-126) and what a pinned stack gives the agent (STK-3).

An agent's owner adds a site stack to the agent at one PUBLISHED version (an exact pin). The
agent keeps that version: when the stack's owner publishes a newer one, the agent's owner sees
"Update available" with the changed lines and Accepts it (``change`` to the newest version).
Pins are rows of the child table ``Jarvis User Agent Stack Pin`` (``stack_pins``), written only
here, straight to the table: no agent save runs, so an older agent with settings that no longer
pass today's checks can still take a stack.

The pin names the stack and the version as plain names, not links, so a stack's owner can still
delete or unshare it. Delivery (``delivery``) therefore checks each pin again on every push,
against the AGENT OWNER (not the session user): the stack still exists, it is published and
the agent owner may still use it (``sharing.row_allows``), and the pinned version row is the
stack's. A pin that fails any of these gives the agent nothing and is reported per agent with
a plain code. Desk or REST could write a pin row past this module's checks; this re-check is
the gate that holds.

ASSUMED (not owner-decided):
- Pins are at an exact version. A site stack waits for its owner's Accept. An Aerele stack
  (``aerele``, STK-4) never does (owner decision 2026-12-17): ``stacks.auto_update`` moves every
  Aerele pin to the newest valid version of the folder and pushes the agent again.
- At most ``MAX_PINS`` stacks per agent (the design caps skills, not stacks).
- A role taken away, or a disabled stack owner, is seen at the next push only (no hook fires);
  ``resync_pinned_daily`` pushes every pinned agent once a day, so that is within a day.
"""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from jarvis.agents import access as agent_access
from jarvis.agents import contract
from jarvis.agents.stacks import aerele, model, semver, sharing

AGENT = "Jarvis User Agent"
PIN = "Jarvis User Agent Stack Pin"
FIELD = "stack_pins"
STACK = sharing.STACK
VERSION = sharing.VERSION
# ASSUMED: 32 skills per agent, 8 per stack and 1,200 characters of stack rules (M-123 SQ5,
# SQ6) leave room for about three full stacks next to the base and own skills.
MAX_PINS = 6
LATEST = "latest"

# Why a pin gives the agent nothing. Shown per pin on the Abilities tab (``view``).
STACK_DELETED = "stack_deleted"
STACK_NOT_SHARED = "stack_not_shared"
STACK_VERSION_GONE = "stack_version_gone"
STACK_NAME_CLASH = "stack_name_clash"
PROBLEMS = {
	STACK_DELETED: "This stack was deleted by its owner, so the agent no longer gets it. Remove it.",
	STACK_NOT_SHARED: "This stack is no longer shared with you, so the agent no longer gets it. "
	"Ask its owner, or remove it.",
	STACK_VERSION_GONE: "The version this agent uses is gone, so the agent no longer gets the "
	"stack. Accept the newest version, or remove it.",
	STACK_NAME_CLASH: "Another stack on this agent has the same short name, so the agent gets "
	"only the first one. Remove one of them.",
}
# The one code per agent the push records (``user_agent_sync``): Synced, with a sentence.
UNAVAILABLE = "stack_unavailable"
LEFT_OUT = "stack_skills_left_out"
STATE_OK = "ok"
STATE_OFF = "off"
STATE_UNAVAILABLE = "unavailable"

# Rules a stack adds to AGENTS.md (M-123 SQ6): 400 characters per stack, 1,200 in all.
MAX_PRINCIPLES = model.MAX_PRINCIPLES
MAX_PRINCIPLES_TOTAL = model.MAX_PRINCIPLES_PER_AGENT


def empty_delivery() -> dict:
	"""What an agent with no usable pin gets (see ``delivery``)."""
	return {
		"sources": [],
		"unavailable": [],
		"left_out": [],
		"stacks": [],
		"principles": [],
		"tools": [],
	}


# --------------------------------------------------------------------------- #
# reading pins
# --------------------------------------------------------------------------- #
def table_ready() -> bool:
	"""False on a bench that runs this code before its migrate: no pins yet, push as before."""
	return bool(frappe.db.table_exists(PIN))


def pins_by_agent(agents: list[str]) -> dict[str, list[frappe._dict]]:
	"""``{agent docname: [pin row]}`` in row order, one query. System context: the caller has
	already decided the person may see these agents (or it is the sync job)."""
	agents = [a for a in agents or [] if a]
	if not agents or not table_ready():
		return {}
	table = frappe.qb.DocType(PIN)
	rows = (
		frappe.qb.from_(table)
		.select(
			table.name,
			table.parent,
			table.stack,
			table.stack_id,
			table.version,
			table.stack_version,
			table.enabled,
			table.pinned_on,
			table.idx,
		)
		.where((table.parent.isin(agents)) & (table.parenttype == AGENT) & (table.parentfield == FIELD))
		.orderby(table.parent)
		.orderby(table.idx)
		.run(as_dict=True)
	)
	grouped: dict[str, list] = {}
	for row in rows:
		grouped.setdefault(row.parent, []).append(row)
	return grouped


def _stack_rows(names) -> dict[str, frappe._dict]:
	names = sorted({n for n in names if n})
	if not names:
		return {}
	# system context: other owners' stacks; ``sharing.row_allows`` decides on each one.
	own = [n for n in names if not aerele.is_id(n)]
	rows = (
		frappe.get_all(
			STACK,
			filters={"name": ["in", own]},
			fields=[*sharing.ROW_FIELDS, "stack_id", "stack_name", "description"],
		)
		if own
		else []
	)
	return {**{r.name: r for r in rows}, **aerele.rows(names)}


def _version_rows(names) -> dict[str, frappe._dict]:
	names = sorted({n for n in names if n})
	if not names:
		return {}
	# system context: frozen versions of stacks; the pin's stack row decides who gets them.
	rows = frappe.get_all(
		VERSION,
		filters={"name": ["in", names]},
		fields=["name", "stack", "version", "snapshot_json"],
	)
	return {r.name: r for r in rows}


def _snapshot(version_row) -> dict:
	raw = version_row.get("snapshot_json") if version_row else None
	try:
		value = json.loads(raw) if isinstance(raw, str) else raw
	except ValueError:
		value = None
	return value if isinstance(value, dict) else {}


def problem_of(pin, stack_row, version_row, owner: str) -> str | None:
	"""Why ``pin`` gives the agent of ``owner`` nothing, or None when it is usable."""
	if not stack_row:
		return STACK_DELETED
	if not sharing.row_allows(stack_row, owner):
		return STACK_NOT_SHARED
	if not version_row or version_row.stack != pin.stack:
		return STACK_VERSION_GONE
	return None


# --------------------------------------------------------------------------- #
# delivery (the push)
# --------------------------------------------------------------------------- #
def delivery(rows: list) -> dict[str, dict]:
	"""``{agent docname: delivery}`` for agent rows (``name`` and ``owner``), a fixed number of
	queries plus the per-pin share check. Never raises on a bad stack: what cannot go is left
	out and named. ``delivery``:

	- ``sources``: ``[(prefix, [{slug, description, body}])]`` per usable stack, in pin order,
	  each at most ``contract.MAX_STACK_SKILLS`` files that pass the wire rules (contract 1.72);
	- ``unavailable``: stack names (or ids) whose pin fails ``problem_of``;
	- ``left_out``: skill slugs that could not go (over 8, a bad file, a short-name clash);
	- ``stacks``: ``[{name, version}]`` delivered, for the persona's stack line;
	- ``principles``: ``[(stack name, rules)]`` within the AGENTS.md caps;
	- ``tools``: tool names the delivered stacks declare (not yet added to the allowlist).
	"""
	rows = [r for r in rows or [] if r and r.get("name")]
	pins = pins_by_agent([r.get("name") for r in rows])
	if not pins:
		return {}
	every = [p for group in pins.values() for p in group if cint(p.enabled)]
	stacks = _stack_rows(p.stack for p in every)
	versions = _version_rows(p.stack_version for p in every)
	out: dict[str, dict] = {}
	for row in rows:
		group = [p for p in pins.get(row.get("name"), []) if cint(p.enabled)]
		if not group:
			continue
		owner = row.get("owner") or frappe.db.get_value(AGENT, row.get("name"), "owner")
		out[row.get("name")] = _deliver(group, stacks, versions, owner)
	return out


def _deliver(group: list, stacks: dict, versions: dict, owner: str) -> dict:
	got = empty_delivery()
	keys: set[str] = set()
	principles_used = 0
	for pin in group:
		stack_row, version_row = stacks.get(pin.stack), versions.get(pin.stack_version)
		if problem_of(pin, stack_row, version_row, owner):
			got["unavailable"].append((stack_row or {}).get("stack_name") or pin.stack_id or pin.stack)
			continue
		snapshot = _snapshot(version_row)
		key = model.stack_key(stack_row.stack_id)
		files = [_file(stack_row.stack_id, s) for s in model.skills_of(snapshot)]
		if key in keys or not contract.STACK_KEY_RE.fullmatch(key or ""):
			got["left_out"] += [f["slug"] for f in files]
			continue
		keys.add(key)
		good = [f for f in files if file_ok(f)]
		got["left_out"] += [f["slug"] for f in files if not file_ok(f)]
		got["left_out"] += [f["slug"] for f in good[contract.MAX_STACK_SKILLS :]]
		good = good[: contract.MAX_STACK_SKILLS]
		if good:
			got["sources"].append((contract.stack_skill_prefix(key), good))
		# The name the pinned version was published with, never the live one: the stack's owner
		# can rename it without publishing, and a rename must not reach AGENTS.md past Accept.
		pinned_name = _pinned_name(snapshot) or stack_row.stack_id
		got["stacks"].append({"name": pinned_name, "version": version_row.version})
		rules = model.principles_of(snapshot)
		if rules and len(rules) <= MAX_PRINCIPLES and principles_used + len(rules) <= MAX_PRINCIPLES_TOTAL:
			got["principles"].append((pinned_name, rules))
			principles_used += len(rules)
		for tool in model.card_of(snapshot).get("tools") or []:
			if isinstance(tool, str) and tool not in got["tools"]:
				got["tools"].append(tool)
	return got


def _pinned_name(snapshot: dict) -> str:
	name = model.card_of(snapshot).get("name")
	return " ".join(name.split()) if isinstance(name, str) else ""


def _file(stack_id: str, skill: dict) -> dict:
	return {
		"slug": model.skill_slug(stack_id, skill.get("name") or ""),
		"description": skill.get("description") or "",
		"body": skill.get("body") or "",
	}


def file_ok(f: dict) -> bool:
	"""The wire rules (contract 1.72) one stack skill file must pass, checked here so a bad
	file is left out instead of refusing the whole push."""
	slug, description, body = f.get("slug"), f.get("description"), f.get("body")
	return (
		bool(contract.STACK_SKILL_RE.fullmatch(slug or ""))
		and contract.skill_name_ok(slug)
		and isinstance(description, str)
		and bool(description.strip())
		and len(description) <= contract.MAX_OWN_SKILL_DESCRIPTION
		and "\n" not in description
		and "\r" not in description
		and isinstance(body, str)
		and bool(body.strip())
		and len(body) <= contract.MAX_OWN_SKILL_BODY
	)


def persona_part(got: dict | None) -> str:
	"""The AGENTS.md part for the delivered stacks: one stack line, then each stack's rules
	under its name (the name of the PINNED version, from its snapshot: ``_deliver``). "" with
	none. For ``agent_persona.compose`` (track A hooks it in)."""
	got = got or {}
	names = [f"{s['name']} ({s['version']})" for s in got.get("stacks") or []]
	if not names:
		return ""
	lines = ["Stacks added by your owner: " + ", ".join(names) + ". Their skills start with stk-."]
	for name, rules in got.get("principles") or []:
		lines += ["", f"Rules from {name}:", rules]
	return "\n".join(lines)


# --------------------------------------------------------------------------- #
# the owner's actions
# --------------------------------------------------------------------------- #
def _require_owner(agent: str, user: str) -> None:
	if not agent_access.may_edit(agent, user):
		frappe.throw(_("This agent was not found, or it belongs to someone else."), frappe.PermissionError)
	if not table_ready():
		frappe.throw(_("Stacks are not set up on this site yet. Ask your Jarvis admin to update it."))


def _usable_stack(stack: str, user: str) -> frappe._dict:
	row = sharing.stack_row(stack)
	if not row or not sharing.row_allows(row, user):
		frappe.throw(
			_("This stack was not found, it is not published, or it is not shared with you."),
			frappe.PermissionError,
		)
	if aerele.is_id(stack):
		return row
	return frappe.db.get_value(STACK, stack, [*sharing.ROW_FIELDS, "stack_id", "stack_name"], as_dict=True)


def _version_of(stack_row, version: str | None) -> frappe._dict:
	"""The version row to pin: the newest published one (``None`` or ``"latest"``), or the
	published version ``version`` of this stack."""
	if not version or version == LATEST:
		name = stack_row.latest_version
		row = frappe.db.get_value(VERSION, name, ["name", "stack", "version"], as_dict=True) if name else None
	else:
		if not semver.is_version(version):
			frappe.throw(_("The version must look like 1.2.0."))
		row = frappe.db.get_value(
			VERSION, {"stack": stack_row.name, "version": version}, ["name", "stack", "version"], as_dict=True
		)
	if not row or row.stack != stack_row.name:
		frappe.throw(_("This stack has no version {0}.").format(frappe.bold(str(version or LATEST)[:20])))
	return row


def _pin_of(agent: str, stack: str):
	return next((p for p in pins_by_agent([agent]).get(agent, []) if p.stack == stack), None)


def add(user: str, agent: str, stack: str, version: str | None = None) -> None:
	"""Add the stack to the owner's agent at ``version`` (default: the newest published)."""
	_require_owner(agent, user)
	stack_row = _usable_stack(stack, user)
	current = pins_by_agent([agent]).get(agent, [])
	if any(p.stack == stack for p in current):
		frappe.throw(_("This agent already uses this stack. Accept an update instead."))
	if len(current) >= MAX_PINS:
		frappe.throw(_("An agent can use at most {0} stacks. Remove one to make room.").format(MAX_PINS))
	key = model.stack_key(stack_row.stack_id)
	clash = [p for p in current if model.stack_key(p.stack_id) == key]
	if clash:
		frappe.throw(
			_("This agent already uses a stack with the same short name ({0}). Remove it first.").format(
				frappe.bold(clash[0].stack_id)
			)
		)
	row = _version_of(stack_row, None if aerele.is_id(stack) else version)
	pin = frappe.new_doc(PIN)
	pin.update(
		{
			"parent": agent,
			"parenttype": AGENT,
			"parentfield": FIELD,
			"idx": max([cint(p.idx) for p in current] or [0]) + 1,
			"stack": stack,
			"stack_id": stack_row.stack_id,
			"version": row.version,
			"stack_version": row.name,
			"enabled": 1,
			"pinned_on": now_datetime(),
		}
	)
	pin.db_insert()
	resync([agent])


def change(user: str, agent: str, stack: str, version: str | None = None, enabled=None) -> None:
	"""Accept a version (``version``: ``"latest"`` or ``"1.2.0"``) and/or switch the stack
	on or off for the agent (``enabled``). Moving to a version needs the stack to be usable by
	the owner now; switching off never does."""
	_require_owner(agent, user)
	pin = _pin_of(agent, stack)
	if not pin:
		frappe.throw(_("This agent does not use this stack."))
	if version is None and enabled is None:
		frappe.throw(_("Say which version to use, or whether the stack is on."))
	values: dict = {}
	if version is not None and aerele.is_id(stack):
		frappe.throw(_("Aerele stacks update by themselves. There is nothing to accept."))
	if version is not None:
		row = _version_of(_usable_stack(stack, user), version)
		values.update({"version": row.version, "stack_version": row.name, "pinned_on": now_datetime()})
	if enabled is not None:
		values["enabled"] = 1 if _truthy(enabled) else 0
	frappe.db.set_value(PIN, pin.name, values, update_modified=False)
	resync([agent])


def remove(user: str, agent: str, stack: str) -> None:
	"""Take the stack off the owner's agent (allowed even when the stack is gone)."""
	_require_owner(agent, user)
	pin = _pin_of(agent, stack)
	if not pin:
		frappe.throw(_("This agent does not use this stack."))
	frappe.db.delete(PIN, {"name": pin.name})
	resync([agent])


def _truthy(value) -> bool:
	if isinstance(value, str):
		return value.strip().lower() in ("1", "true", "yes", "on")
	return bool(cint(value))


# --------------------------------------------------------------------------- #
# pushing again
# --------------------------------------------------------------------------- #
def resync(agents: list[str]) -> None:
	"""The enabled agents of ``agents`` wait for a push again (Pending), and one is queued."""
	from jarvis.chat import user_agent_sync

	agents = [a for a in agents or [] if a]
	if not agents:
		return
	# system context: the sync state of agents whose stack changed, whoever owns them.
	names = frappe.get_all(AGENT, filters={"name": ["in", agents], "enabled": 1}, pluck="name")
	if not names:
		return
	user_agent_sync._set(names, "Pending", "")
	user_agent_sync.request_sync()


def resync_pinned_daily() -> None:
	"""Scheduler job, daily (security review finding 11): push again every enabled agent with a
	switched-on pin. A stack shared through a role the agent owner lost, or with a user who was
	disabled, starts no push by itself; ``delivery`` checks every pin again against the agent
	owner on each push, so this takes such a stack away within a day. One query for the pinned
	agents, then ``resync`` (one more read and one push of the site, which carries every agent)."""
	if not table_ready():
		return
	# system context (scheduler): every owner's agents that pin a stack
	agents = frappe.get_all(
		PIN,
		filters={"parenttype": AGENT, "parentfield": FIELD, "enabled": 1},
		pluck="parent",
		distinct=True,
	)
	resync(agents)


def agents_pinning(stack: str) -> list[str]:
	"""Agents with a switched-on pin of ``stack``. System context: every owner's agents."""
	if not stack or not table_ready():
		return []
	return frappe.get_all(
		PIN,
		filters={"stack": stack, "parenttype": AGENT, "parentfield": FIELD, "enabled": 1},
		pluck="parent",
		distinct=True,
	)


def on_stack_changed(stack: str) -> None:
	"""The stack was deleted or its sharing changed: what its pins deliver may have changed,
	so the agents that pin it are pushed again (a lost share takes the files away)."""
	resync(agents_pinning(stack))


# --------------------------------------------------------------------------- #
# what the Abilities tab shows
# --------------------------------------------------------------------------- #
def views_by_agent(agents: list[str], user: str) -> dict[str, list[dict]]:
	"""``{agent docname: [StackPin]}`` for the agents ``user`` OWNS (others get nothing: the
	stacks of an agent are its owner's settings). One query per table, plus the share check
	and the snapshots of pins with an update. ``StackPin``:

	``{stack, stack_id, stack_name, description, version, enabled, state, problem,
	problem_message, latest_version, update_available, changes, skills, mine, aerele}``

	``state``: ``ok``, ``off`` (switched off) or ``unavailable`` (``problem`` says why).
	``latest_version`` / ``changes``: only while the stack is usable by ``user``; ``changes``
	lists what Accept would change (from the pinned version to the newest). ``skills``:
	``[{slug, name, description}]`` of the pinned version (empty when unavailable)."""
	if not agents:
		return {}
	# system context: the caller's own agents only (the owner filter is the rule).
	owned = frappe.get_all(AGENT, filters={"name": ["in", agents], "owner": user}, pluck="name")
	pins = pins_by_agent(owned)
	every = [p for group in pins.values() for p in group]
	stacks = _stack_rows(p.stack for p in every)
	versions = _version_rows(p.stack_version for p in every)
	latest = _version_rows(s.latest_version for s in stacks.values())
	out = {name: [] for name in owned}
	for agent in owned:
		keys: set[str] = set()
		for pin in pins.get(agent, []):
			out[agent].append(_view(pin, stacks, versions, latest, user, keys))
	return out


def view(agent: str, user: str) -> list[dict]:
	return views_by_agent([agent], user).get(agent, [])


def _view(pin, stacks: dict, versions: dict, latest: dict, user: str, keys: set) -> dict:
	stack_row, version_row = stacks.get(pin.stack), versions.get(pin.stack_version)
	problem = problem_of(pin, stack_row, version_row, user)
	if not problem and cint(pin.enabled):
		key = model.stack_key(stack_row.stack_id)
		problem = STACK_NAME_CLASH if key in keys else None
		keys.add(key)
	readable = bool(stack_row) and sharing.row_allows(stack_row, user)
	item = {
		"stack": pin.stack,
		"stack_id": pin.stack_id,
		"stack_name": (stack_row.stack_name if readable else None) or pin.stack_id,
		"description": (stack_row.description if readable else "") or "",
		"version": pin.version,
		"enabled": bool(cint(pin.enabled)),
		"state": STATE_UNAVAILABLE if problem else (STATE_OK if cint(pin.enabled) else STATE_OFF),
		"problem": problem,
		"problem_message": _(PROBLEMS[problem]) if problem else "",
		"latest_version": None,
		"update_available": False,
		"changes": [],
		"skills": [],
		"mine": bool(stack_row) and stack_row.owner == user,
		"aerele": aerele.is_id(pin.stack),
	}
	if readable and version_row and version_row.stack == pin.stack:
		snapshot = _snapshot(version_row)
		item["skills"] = [
			{
				"slug": model.skill_slug(stack_row.stack_id, s["name"]),
				"name": s["name"],
				"description": s["description"],
			}
			for s in model.skills_of(snapshot)
		]
	if readable:
		newest = latest.get(stack_row.latest_version)
		if newest and newest.stack == pin.stack:
			item["latest_version"] = newest.version
			# An Aerele stack never waits for Accept: ``auto_update`` moves the pin.
			item["update_available"] = not item["aerele"] and _newer(newest.version, pin.version)
			if item["update_available"]:
				before = _snapshot(version_row) if version_row and version_row.stack == pin.stack else None
				item["changes"] = model.changes_between(before, _snapshot(newest))
	return item


def _newer(candidate: str, current: str) -> bool:
	a, b = semver.parse(candidate), semver.parse(current)
	return bool(a) and (not b or a > b)
