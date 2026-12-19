"""Which Aerele stacks an agent gets from the work it is made for (picked at Create).

A stack names the record types it covers in its card (``doctypes``). The creation flow takes the
record types of the work parts the person kept, and every Aerele stack that covers one of them is
pinned (at most ``pins.MAX_PINS`` in all, template stacks kept). A stack whose card has no
``doctypes`` is never picked; a record type no stack covers picks nothing."""

from __future__ import annotations

from jarvis.agents.stacks import aerele, model, pins


def for_doctypes(doctypes, skip=()) -> list[dict]:
	"""``[{id, title}]`` of the Aerele stacks this site offers that cover one of ``doctypes``,
	the ones covering most of them first, then by id. Stacks in ``skip`` (ids) are left out.
	Reads the stacks folder only; writes nothing."""
	wanted = {d for d in doctypes or [] if isinstance(d, str) and d}
	if not wanted:
		return []
	found = []
	for stack_id, stack in aerele.available().items():
		card = model.card_of(stack)
		listed = card.get("doctypes")
		if stack_id in skip or not isinstance(listed, list):
			continue
		hits = wanted & {d for d in listed if isinstance(d, str)}
		if hits:
			found.append((-len(hits), stack_id, card.get("name") or stack_id))
	return [{"id": i, "title": t} for _n, i, t in sorted(found)]


def planned(doctypes, pinned_ids=()) -> list[dict]:
	"""The stacks Create would add: ``for_doctypes`` minus the ones already pinned, cut to the
	room left under the per-agent cap."""
	room = max(pins.MAX_PINS - len(pinned_ids), 0)
	return for_doctypes(doctypes, skip=set(pinned_ids))[:room]
