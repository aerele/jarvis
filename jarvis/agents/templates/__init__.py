"""Starter routine templates for the root agent's builder.

Each ``*.json`` file next to this module is one template: a title, the roles it
suits, the tools the agent needs, a few questions and the trigger and steps of a
routine, written with the real step registry (``jarvis.agents.step_registry``).
A step param whose whole value is ``"@<question key>"`` takes the answer to that
question (or its default). Templates only describe; saving still goes through the
builder tools and every normal check."""

from __future__ import annotations

import copy
import json
from functools import lru_cache
from pathlib import Path

import frappe
from frappe import _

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
	"""``{title, trigger, steps}`` of ``template`` with the answers filled in.

	Each ``steps`` entry is ``{step, label, out, params}``. A question with no answer uses
	its default; an answer of the wrong kind is refused."""
	values = {}
	given = answers if isinstance(answers, dict) else {}
	for question in template.get("questions") or []:
		value = given.get(question["key"], question.get("default"))
		values[f"@{question['key']}"] = _coerce(value, question)
	steps = [
		{**step, "params": _fill(step.get("params") or {}, values)}
		for step in copy.deepcopy(template["steps"])
	]
	return {
		"title": template["title"],
		"trigger": copy.deepcopy(template.get("trigger") or {}),
		"steps": steps,
	}


def _coerce(value, question: dict):
	default = question.get("default")
	if isinstance(default, int) and not isinstance(default, bool):
		try:
			return int(value)
		except (TypeError, ValueError):
			frappe.throw(_("The answer to '{0}' must be a number.").format(question["text"]))
	return value


def _fill(node, values: dict):
	if isinstance(node, str):
		return values.get(node, node)
	if isinstance(node, list):
		return [_fill(item, values) for item in node]
	if isinstance(node, dict):
		return {key: _fill(item, values) for key, item in node.items()}
	return node
