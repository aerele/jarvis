"""Template carry: what a template needs besides its text, put in place when it is used.

A template carries the stacks its agent used (``agent.stacks``: ``{id, version}``), the teammates
it works with as SLOTS (``agent.teammates``: ``{slot, role, team}``, a role word, never an agent)
and the settings its routines read (questions with ``setting: true``, ``builder_template_use``).
This module is the make side:

- ``stack_plan`` / ``apply_stacks``: pin each carried stack again for the person who uses the
  template, through ``stacks.pins.add`` as that person, so a stack they may not use never lands.
  One that cannot be pinned is skipped with a plain count; the make never fails for it.
- ``merge_stack_settings``: the settings the pinned stacks ask for, added beside the template's own.
- ``slot_questions`` / ``slot_agents``: one question per teammate slot, offering only the person's
  OWN agents that fit the slot (a teammate slot: an agent that may be asked; a slot a step hands a
  task to: a live agent), and "No one yet". The answer is a name, mapped back to a row here; a row
  name from a template never reaches an agent.

Nothing here widens what the person could set by hand: the new agent's teammates are agents they
own, an agent is never changed to make a slot fit, and an unfilled slot leaves its routines off.
"""

from __future__ import annotations

import json

import frappe
from frappe import _

from jarvis.agents import agent_settings, teamwork
from jarvis.agents.site_templates import strip
from jarvis.agents.stacks import aerele, model, pins, semver, sharing

STACK = sharing.STACK
VERSION = sharing.VERSION
NO_ONE = "No one yet"
SLOT_KEY = "slot_"
STACKS_LEFT_OUT = (
	"{count} stack(s) of the template were left out: not on this site, not shared with you, or no "
	"version that fits. Add them from the stacks tab."
)
SETTINGS_LEFT_OUT = "{count} stack setting(s) were left out: the agent has the most settings it can hold."
SHIPPED_SITE_STACK = "A shipped template carries no site stack."
SLOT_QUESTION = "Which of your agents should be the {role}?"
MAX_CHOICES = 19  # NO_ONE makes the twentieth: a question offers at most 20


# --------------------------------------------------------------------------- #
# stacks
# --------------------------------------------------------------------------- #
def stack_plan(user: str, stacks, shipped: bool) -> tuple[list[dict], int]:
	"""``(plan, left_out)``: for each carried ``{id, version}`` the stack row name and the version
	to pin for ``user`` (``[{stack, id, version}]``), and how many cannot be pinned. Writes nothing.
	``shipped``: a template of Aerele's carries Aerele stacks only."""
	plan, left = [], 0
	for item in stacks or []:
		found = _resolve(user, item.get("id"), item.get("version"), shipped)
		if found:
			plan.append(found)
		else:
			left += 1
	return plan, left


def _resolve(user: str, stack_id, version, shipped: bool) -> dict | None:
	if not model.split_id(stack_id) or (shipped and not aerele.is_id(stack_id)):
		return None
	name = stack_id if aerele.is_id(stack_id) else frappe.db.get_value(STACK, {"stack_id": stack_id}, "name")
	row = sharing.stack_row(name)
	if not row or not sharing.row_allows(row, user):
		return None
	chosen = _version_for(row, version)
	return {"stack": row.name, "id": stack_id, "version": chosen} if chosen else None


def _version_for(row, version) -> str | None:
	"""The version of the stack to pin: the carried one when the stack still has it, else the newest
	when that is a compatible one (same major, not older); a carried range takes the newest inside."""
	latest = frappe.db.get_value(VERSION, row.latest_version, "version") if row.latest_version else None
	if not latest:
		return None
	if aerele.is_id(row.name):
		return latest  # an Aerele pin always follows the newest; the carried version is only a note
	if semver.is_version(version):
		if frappe.db.exists(VERSION, {"stack": row.name, "version": version}):
			return version
		return latest if semver.satisfies(latest, f"^{version}") else None
	return latest if semver.is_range(version) and semver.satisfies(latest, version) else None


def apply_stacks(user: str, agent: str, plan: list[dict]) -> int:
	"""Pin each stack of ``plan`` on the new agent as ``user``; returns how many failed (rolled back
	one by one, the make goes on). A new agent has no pin and room for all."""
	failed = 0
	for n, item in enumerate(plan):
		point = f"jarvis_template_pin_{n}"
		frappe.db.savepoint(point)
		try:
			pins.add(user, agent, item["stack"], item["version"])
		except (frappe.ValidationError, frappe.PermissionError):
			frappe.db.rollback(save_point=point)
			frappe.clear_messages()
			failed += 1
	return failed


def merge_stack_settings(agent: str) -> int:
	"""Add the settings the agent's pinned stacks ask for to the agent's own declarations (a key it
	already has keeps its declaration and answer); returns how many did not fit. Run after the
	pins and the template's own ``agent_settings.declare``, which replaces what it does not list."""
	stack_rows = pins.pins_by_agent([agent]).get(agent, [])
	if not stack_rows:
		return 0
	have = agent_settings.declared(agent)
	keep = [{k: v for k, v in spec.items() if k in agent_settings.SPEC_KEYS} for spec in have]
	taken = {s["key"] for s in keep}
	wanted = []
	for pin in stack_rows:
		raw = frappe.db.get_value(VERSION, pin.stack_version, "snapshot_json")
		try:
			snapshot = json.loads(raw) if isinstance(raw, str) else raw
		except ValueError:
			continue
		for item in model.card_of(snapshot if isinstance(snapshot, dict) else {}).get("settings") or []:
			if isinstance(item, dict) and item.get("key") not in taken:
				taken.add(item.get("key"))
				wanted.append(item)
	added, left = [], 0
	for item in wanted:
		if len(keep) + len(added) >= agent_settings.MAX_SETTINGS:
			left += 1
			continue
		try:
			added += agent_settings.check_specs([item])
		except frappe.ValidationError:
			frappe.clear_messages()
			left += 1
	if added:
		agent_settings.declare(agent, [*keep, *added])
	return left


# --------------------------------------------------------------------------- #
# teammate slots
# --------------------------------------------------------------------------- #
def slot_agents(user: str, slots) -> dict[str, dict[str, str]]:
	"""``{slot key: {agent name: row name}}``: the agents of ``user`` that may fill each slot. A
	teammate slot takes an agent that may be asked; a slot only a task step names takes a live agent.
	The agent being made is not among them (it does not exist yet)."""
	if not slots:
		return {}
	rows = teamwork._owned_rows(user)
	live = [r for r in rows if _live(r)]
	out = {}
	for slot in slots:
		pool = [r for r in live if not slot.get("team") or teamwork.askable(r, user)]
		out[slot["slot"]] = {r.agent_name: r.name for r in pool if r.agent_name}
	return out


def _live(row) -> bool:
	return bool(row.get("enabled")) and not bool(row.get("is_draft"))


def slot_questions(slots, candidates: dict[str, dict[str, str]]) -> list[dict]:
	"""The questions a person answers for the slots they have an agent for. A slot with no agent to
	offer asks nothing: it stays empty (its routines stay off)."""
	out = []
	for slot in slots or []:
		names = sorted(candidates.get(slot["slot"]) or {})[:MAX_CHOICES]
		if not names:
			continue
		out.append(
			{
				"key": SLOT_KEY + slot["slot"],
				"text": _(SLOT_QUESTION).format(role=slot["role"]),
				"type": "choice",
				"choices": [*names, _(NO_ONE)],
				"slot": slot["slot"],
			}
		)
	return out


def slot_rows(slots, candidates: dict[str, dict[str, str]], answers: dict) -> dict[str, str | None]:
	"""``{slot key: agent row name or None}``: each slot's answer mapped to the person's own agent.
	An unanswered slot, "No one yet" or a name that is not on the list is None."""
	out = {}
	for slot in slots or []:
		picked = answers.get(SLOT_KEY + slot["slot"])
		out[slot["slot"]] = (
			(candidates.get(slot["slot"]) or {}).get(picked) if isinstance(picked, str) else None
		)
	return out


def verify_rows(user: str, slots, rows: dict[str, str | None]) -> dict[str, str | None]:
	"""The last gate before the rows are written: each filled slot is read again and kept only when
	the agent exists, is ``user``'s own, is live and fits the slot (a teammate slot: may be asked).
	Anything else empties the slot, whatever the answer or the earlier lookup said."""
	wanted = {r for r in rows.values() if r}
	if not wanted:
		return rows
	have = {r.name: r for r in teamwork._owned_rows(user) if r.name in wanted and r.owner == user}
	team = {s["slot"]: s.get("team") for s in slots or []}
	out = {}
	for key, row_name in rows.items():
		row = have.get(row_name)
		ok = bool(row) and _live(row) and (not team.get(key) or teamwork.askable(row, user))
		out[key] = row_name if ok else None
	return out


def team_rows(slots, rows: dict[str, str | None]) -> list[str]:
	"""The row names for the new agent's Teammates list: each filled teammate slot, once."""
	return list(dict.fromkeys(rows[s["slot"]] for s in slots or [] if s.get("team") and rows.get(s["slot"])))


def slot_param(reference, rows: dict[str, str | None], own: str | None) -> str | None:
	"""The agent a step's ``slot:<key>`` becomes: a teammate slot's row, or ``own`` (the new agent)
	for ``slot:self``; None when it cannot be resolved (an empty slot, or a reference that is no
	slot). Any other value is never an agent: a row name is never trusted from a template."""
	found = strip.SLOT_REF_RE.match(reference) if isinstance(reference, str) else None
	if not found:
		return None
	key = found.group(1)
	return own if key == strip.SLOT_SELF else rows.get(key)
