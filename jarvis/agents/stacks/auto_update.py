"""Aerele content follows each release by itself (owner decision 2026-12-17).

Aerele stacks (``aerele.*``) are maintained only by Aerele and shipped from the content folder,
so an agent that pins one is moved to the newest valid version in the folder, any version, with
no Accept step. ``run`` does it after a migrate and on an hourly schedule (the folder can change
without a migrate):

- a stack the folder holds in a newer valid version is frozen (``aerele.freeze``), every pin of
  it moves to that version, and the agents are marked for a push again (``pins.resync``, the
  path a pin change takes) so the skills in the containers update;
- a new version that fails lint or shape, or needs an app this site lacks, is not offered by
  ``aerele``: the agents stay on their version and ONE line is logged for it;
- when the base skills (what ``base_skills.load`` returns: the bundle or the app's copy)
  differ from what was last pushed, every enabled agent is marked for a push again.

Idempotent: a second run finds nothing to move and logs nothing. Site stacks are not touched.
System context (scheduler or migrate): the pins of every owner's agents.
"""

from __future__ import annotations

import hashlib
import json

import frappe
from frappe.utils import cint, now_datetime

from jarvis.agents.stacks import aerele, pins, semver

BATCH = 500
SEEN_KEY = "jarvis_aerele_auto:"
BASE_KEY = "jarvis_agent_base_pushed"


def after_migrate() -> None:
	"""Hook: a fault is logged, never raised (a migrate must not stop for this)."""
	try:
		run()
	except Exception:
		frappe.log_error(title="Aerele auto update after migrate", message=frappe.get_traceback())


def run() -> dict:
	"""Move Aerele pins to the newest valid version and re-push on a base change. Returns
	``{"moved": pins moved, "stacks": ids moved, "base": bool}`` (what the tests read)."""
	if not pins.table_ready():
		return {"moved": 0, "stacks": [], "base": False}
	moved, stacks = 0, []
	refused = aerele.refusals()
	available = aerele.available()
	for stack_id in _pinned_aerele():
		stack = available.get(stack_id)
		if stack is None:
			_note(
				stack_id,
				f"refused:{refused[stack_id][0]}" if stack_id in refused else "absent",
				refused.get(stack_id),
			)
			continue
		count = _move(stack_id, stack)
		if count:
			moved += count
			stacks.append(stack_id)
	return {"moved": moved, "stacks": stacks, "base": _base_changed()}


def _pinned_aerele() -> list[str]:
	# system context: every owner's agents that pin an Aerele stack
	found = frappe.get_all(
		pins.PIN,
		filters={"parenttype": pins.AGENT, "parentfield": pins.FIELD, "stack": ["like", f"{aerele.PREFIX}%"]},
		pluck="stack",
		distinct=True,
	)
	return sorted(s for s in found if aerele.is_id(s))


def _move(stack_id: str, stack: dict) -> int:
	"""Move the pins of ``stack_id`` that are older than the folder's version; the number moved."""
	target = frappe.db.get_value(pins.VERSION, aerele.freeze(stack), ["name", "version"], as_dict=True)
	if not target:
		return 0
	total, agents = 0, set()
	while True:
		# system context: the pins of every owner's agents, one bounded batch at a time
		batch = frappe.get_all(
			pins.PIN,
			filters={
				"parenttype": pins.AGENT,
				"parentfield": pins.FIELD,
				"stack": stack_id,
				"stack_version": ["!=", target.name],
			},
			fields=["name", "parent", "version", "enabled"],
			limit=BATCH,
		)
		older = [p for p in batch if pins._newer(target.version, p.version)]
		if not older:
			break
		table = frappe.qb.DocType(pins.PIN)
		(
			frappe.qb.update(table)
			.set(table.version, target.version)
			.set(table.stack_version, target.name)
			.set(table.pinned_on, now_datetime())
			.where(table.name.isin([p.name for p in older]))
			.run()
		)
		total += len(older)
		agents.update(p.parent for p in older if cint(p.enabled))
		if len(older) < len(batch):
			break  # the rest of this batch is newer than the folder: leave it
	if agents:
		for start in range(0, len(agents), BATCH):
			pins.resync(sorted(agents)[start : start + BATCH])
	if total:
		_note(stack_id, f"ok:{target.version}", None, moved=total)
	return total


def _note(stack_id: str, state: str, why: tuple | None, moved: int = 0) -> None:
	"""One log line when a stack's state changed since the last run (never an Error Log row)."""
	key = SEEN_KEY + stack_id
	if frappe.db.get_default(key) == state:
		return
	frappe.db.set_default(key, state)
	log = frappe.logger("jarvis")
	if state.startswith("ok:"):
		log.info(f"Aerele stack {stack_id} updated to {state[3:]}: {moved} pin(s) moved")
	elif why:
		log.warning(f"Aerele stack {stack_id} {why[0]} not used, agents stay on their version: {why[1]}")


def _base_changed() -> bool:
	"""True when the base skills differ from the last pushed ones and every enabled agent was
	marked for a push again. The first run only records what is there."""
	from jarvis.agents import base_skills

	try:
		wire = [s.wire() for s in base_skills.load()]
	except (OSError, ValueError):
		return False
	seen = hashlib.sha1(json.dumps(wire, sort_keys=True).encode()).hexdigest()
	before = frappe.db.get_default(BASE_KEY)
	if before == seen:
		return False
	frappe.db.set_default(BASE_KEY, seen)
	if not before:
		return False
	# system context (scheduler or migrate): every owner's enabled agents
	names = frappe.get_all(pins.AGENT, filters={"enabled": 1}, pluck="name")
	for start in range(0, len(names), BATCH):
		pins.resync(names[start : start + BATCH])
	frappe.logger("jarvis").info(f"Agent base skills changed: {len(names)} agent(s) marked for a push")
	return True
