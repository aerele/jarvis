"""Routine suggestions drawn from the person's own "day text" (agent creation).

After Create, one background job asks the tenant's model for at most 2 routines the new agent
could run, using only what the agent may do. The answer is clamped and stored on the agent
(``suggested_routines``). Nothing is created from it: the agent offers it in its first chat and
the person says yes or no. Any failure stores nothing and is only logged."""

import json
import re

import frappe
from frappe import _

from jarvis.triggers import llm_task_client

MAX_ROUTINES = 2
MAX_TITLE = 60
MAX_WHEN = 60
MIN_STEPS, MAX_STEPS = 2, 5
MAX_STEP = 160
MAX_OUTCOME = 200
MAX_NEEDS = 3
MAX_NEED = 40
MAX_DAY = 1500
STATES = ("", "shown", "dismissed", "started")

PROMPT = (
	"You help a person set up routines for their work agent. The input is JSON with the person's "
	"own description of their day (day_text), the work the agent may do (job), and its rules (rules). "
	f"Suggest at most {MAX_ROUTINES} routines drawn from the day text. Use only what the agent may do "
	"(the job list); an action marked ask first needs the person's OK. Never suggest anything "
	"that submits, pays or files without approval. Use plain words, no jargon, and never invent "
	"numbers, names or amounts. Reply with a JSON object only: "
	'{"routines": [{"name": "short title, at most 60 characters", '
	'"when": "plain schedule words, for example Every weekday at 9:00", '
	f'"steps": ["{MIN_STEPS} to {MAX_STEPS} short plain steps"], '
	'"outcome": "one sentence on what the person gets", '
	'"needs": ["outside apps it needs such as Gmail, never an ERPNext record type, or an empty list"]}]}. '
	'If nothing in the day text fits, reply {"routines": []}.'
)


def enqueue(agent_name: str, day_text: str, parts: list, answers: dict) -> None:
	"""Queue the draft. An empty day text queues nothing."""
	day = _clean(day_text, MAX_DAY)
	if not day:
		return
	frappe.enqueue(
		"jarvis.agents.creation.routine_suggest.run",
		queue="short",
		enqueue_after_commit=True,
		job_id=f"routine_suggest:{agent_name}",
		agent_name=agent_name,
		day_text=day,
		job=job_lines(parts),
		never=[_clean(n, 200) for n in (answers.get("never") or [])[:10] if isinstance(n, str)],
	)


def job_lines(parts: list) -> list[str]:
	"""What the agent may do, per work part, in plain words (never-steps left out)."""
	lines = []
	for p in parts:
		helps = [
			f"{t.action} (ask first)" if t.agent_may == "ask" else t.action
			for t in p.transitions
			if t.agent_may != "never"
		]
		lines.append(f"{p.title} ({p.doctype_name}): " + (", ".join(helps) or "read and explain only"))
	return lines


def run(agent_name: str, day_text: str, job: list, never: list) -> None:
	"""The background job: one model call, then store the clamped answer. Never raises."""
	try:
		payload = json.dumps(
			{
				"day_text": day_text,
				"job": job,
				"rules": ["Read only unless a step says otherwise", "Ask first before any change", *never],
			}
		)
		answer = llm_task_client.llm_task_complete(PROMPT, payload, timeout=60, expect_object=True)
		routines = clamp(answer)
		if routines:
			_store(agent_name, routines)
	except Exception:
		frappe.log_error(title="Routine suggestions failed")


def _store(agent_name: str, routines: list[dict]) -> None:
	values = {"suggested_routines": json.dumps(routines), "routine_suggestion_state": ""}
	try:
		frappe.db.set_value("Jarvis User Agent", agent_name, values, update_modified=False)
	except frappe.QueryDeadlockError:
		# The model call takes ~15 s and the agent row changes meanwhile (sync status right
		# after Create), so a write on the job's old read view fails with MariaDB 1020.
		# Nothing else is written yet: end the read view and write once on a fresh one.
		frappe.db.rollback()
		frappe.db.set_value("Jarvis User Agent", agent_name, values, update_modified=False)


def starters(agent_name: str) -> list[dict]:
	"""Read-only routine ideas from the record types of the agent's work parts, for an agent with no
	stored suggestion. No model call."""
	from jarvis.agents.creation.create import _plural_title  # create imports this module

	link = frappe.qb.DocType("Jarvis User Agent Work Part")
	part = frappe.qb.DocType("Jarvis Work Part")
	# Work parts are System Manager only; the caller has already checked the agent's owner.
	names = (
		frappe.qb.from_(link)
		.inner_join(part)
		.on(part.name == link.work_part)
		.select(part.doctype_name)
		.where((link.parent == agent_name) & (link.parenttype == "Jarvis User Agent"))
		.orderby(link.idx)
	).run(pluck=True)
	return [
		{
			"title": _("Morning list of {0}").format(dt if dt.endswith("s") else _plural_title(dt)),
			"when": _("Every day at 8:30 AM"),
			"steps": [_("Read {0} that need attention").format(dt), _("Send you one short list")],
			"outcome": "",
			"needs": [],
			"starter": True,
		}
		for dt in list(dict.fromkeys(n for n in names if n))[:MAX_ROUTINES]
	]


def clamp(answer) -> list[dict]:
	"""Valid routines only: at most 2, text capped and stripped of markup, 2 to 5 steps."""
	items = answer.get("routines") if isinstance(answer, dict) else None
	if not isinstance(items, list):
		return []
	out = []
	for item in items:
		if not isinstance(item, dict):
			continue
		title = _clean(item.get("name"), MAX_TITLE)
		steps = [s for s in (_clean(s, MAX_STEP) for s in _list(item.get("steps"))) if s][:MAX_STEPS]
		if not title or len(steps) < MIN_STEPS:
			continue
		needs = [n for n in (_clean(n, MAX_NEED) for n in _list(item.get("needs"))) if n][:MAX_NEEDS]
		out.append(
			{
				"title": title,
				"when": _clean(item.get("when"), MAX_WHEN),
				"steps": steps,
				"outcome": _clean(item.get("outcome"), MAX_OUTCOME),
				"needs": needs,
			}
		)
		if len(out) == MAX_ROUTINES:
			break
	return only_apps(out)


def only_apps(routines: list[dict]) -> list[dict]:
	"""``routines`` without the needs that are record types: the agent reads "Task" already, so
	there is nothing to connect. Also for the suggestions stored before this rule."""
	names = {n for r in routines for n in r.get("needs") or []}
	if not names:
		return routines
	# System read of type names only; the person's rights do not matter here.
	types = set(frappe.get_all("DocType", filters={"name": ["in", list(names)]}, pluck="name"))
	return [{**r, "needs": [n for n in r.get("needs") or [] if n not in types]} for r in routines]


def _list(value) -> list:
	return value if isinstance(value, list) else []


def _clean(value, cap: int) -> str:
	"""Plain one-line text: tags and angle brackets removed, spaces folded, cut to ``cap``."""
	if not isinstance(value, str):
		return ""
	text = re.sub(r"<[^>]*>", " ", value).replace("<", " ").replace(">", " ")
	return " ".join(text.split())[:cap].rstrip()
