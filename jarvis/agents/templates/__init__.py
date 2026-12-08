"""Starter routine templates for the root agent's builder.

Each ``*.json`` file next to this module is one template: a title, the roles it
suits, the tools the agent needs, a few questions and the trigger and steps of a
routine, written with the real step registry (``jarvis.agents.step_registry``).
A step param takes the answer to a question (or its default) through ``{{ask.<key>}}``
(``steps.placeholders``): as the whole value it keeps the answer's type, inside text it becomes
text. The old form, a whole value ``"@<key>"``, is still filled for one release. Templates only describe; saving still goes through the
builder tools and every normal check."""

from __future__ import annotations

import copy
import json
from functools import lru_cache
from pathlib import Path

import frappe
from frappe import _

from jarvis.agents.steps import placeholders

_DIR = Path(__file__).parent


@lru_cache(maxsize=1)
def _load() -> dict[str, dict]:
	items = (json.loads(path.read_text(encoding="utf-8")) for path in sorted(_DIR.glob("*.json")))
	return {item["key"]: item for item in items}


def list_templates() -> list[dict]:
	"""Every starter template, as copies the caller may change."""
	return [copy.deepcopy(t) for t in _load().values()]


def get_template(key: str) -> dict:
	"""The template ``key``. Throws a plain sentence for an unknown key."""
	template = _load().get(key) if isinstance(key, str) else None
	if template is None:
		frappe.throw(_("There is no routine template named {0}.").format(frappe.bold(str(key))))
	return copy.deepcopy(template)


def render(template: dict, answers: dict | None = None) -> dict:
	"""``{title, trigger, steps, ask_first}`` of ``template`` with the answers filled in.

	Each ``steps`` entry is ``{step, label, out, params}``. A question with no answer uses
	its default; an answer of the wrong kind is refused."""
	values, answered = {}, {}
	given = answers if isinstance(answers, dict) else {}
	for question in template.get("questions") or []:
		value = given.get(question["key"], question.get("default"))
		answered[question["key"]] = values[f"@{question['key']}"] = _coerce(value, question)
	# {{ask.x}} is the one syntax (design 1f); "@x" is still filled for one release.
	steps = [
		{**step, "params": placeholders.fill_ask(_fill(step.get("params") or {}, values), answered)}
		for step in copy.deepcopy(template["steps"])
	]
	return {
		"title": template["title"],
		"trigger": copy.deepcopy(template.get("trigger") or {}),
		"steps": steps,
		"ask_first": bool(template.get("ask_first")),
	}


def _coerce(value, question: dict):
	"""A number question's answer as a whole number within the question's ``min`` and
	``max``. Anything else (a yes/no, a fraction, an endless or huge number, text that is
	not a number) is a plain refusal, never a server error."""
	default = question.get("default")
	if not isinstance(default, int) or isinstance(default, bool):
		return value
	low, high = question.get("min"), question.get("max")
	number = _whole(value)
	if number is None or (low is not None and number < low) or (high is not None and number > high):
		if low is not None and high is not None:
			frappe.throw(
				_("The answer to '{0}' must be a whole number from {1} to {2}.").format(
					question["text"], low, high
				)
			)
		frappe.throw(_("The answer to '{0}' must be a whole number.").format(question["text"]))
	return number


def _whole(value) -> int | None:
	if isinstance(value, bool):
		return None
	if isinstance(value, float):
		try:
			return int(value) if value.is_integer() else None
		except (OverflowError, ValueError):
			return None
	try:
		return int(value)
	except (TypeError, ValueError, OverflowError):
		return None


def _fill(node, values: dict):
	if isinstance(node, str):
		return values.get(node, node)
	if isinstance(node, list):
		return [_fill(item, values) for item in node]
	if isinstance(node, dict):
		return {key: _fill(item, values) for key, item in node.items()}
	return node
