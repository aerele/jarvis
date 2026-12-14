"""Whitelisted endpoints of the agent creation flow (the two page doors call these; the chat
door's builder tools call the same engine). Owner only: every call works on the session
person's own setup and work parts."""

import frappe

from jarvis.agents.creation import create as create_mod
from jarvis.agents.creation import dryrun, engine, gate
from jarvis.chat import user_agents
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user


def _begin() -> None:
	refuse_in_tool_dispatch()
	user_agents.require_enabled()


def _list(value) -> list:
	return frappe.parse_json(value) if isinstance(value, str) else (value or [])


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def start(door: str = "page") -> dict:
	_begin()
	return engine.view(engine.start(door))


@frappe.whitelist(methods=["GET"])
@require_jarvis_user
def get(name: str) -> dict:
	_begin()
	return engine.view(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def read_you(name: str, template_doctypes=None) -> dict:
	_begin()
	return engine.read_you(name, _list(template_doctypes))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def propose_parts(name: str, day_text: str = "") -> dict:
	_begin()
	return engine.propose_parts(name, day_text)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_parts(name: str, parts=None) -> dict:
	_begin()
	return engine.set_parts(name, _list(parts))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_flow(name: str, work_part: str, transitions=None) -> dict:
	_begin()
	return engine.set_flow(name, work_part, _list(transitions))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def match(name: str) -> dict:
	_begin()
	return engine.match(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def choose_template(name: str, template: str = "") -> dict:
	_begin()
	return engine.choose_template(name, template)


@frappe.whitelist(methods=["GET"])
@require_jarvis_user
def template_questions(name: str) -> list:
	_begin()
	return engine.template_questions(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def answer(name: str, answers=None) -> dict:
	_begin()
	return engine.answer(name, frappe.parse_json(answers) if isinstance(answers, str) else (answers or {}))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def run_gate(name: str) -> dict:
	_begin()
	doc = engine.load(name)
	result = gate.check(doc)
	doc.save()
	return {**engine.view(name), "gate": result}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def create(name: str) -> dict:
	_begin()
	return create_mod.create(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def dry_run(name: str) -> dict:
	_begin()
	return dryrun.run(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def mark_dry_run(name: str, work_part: str, verdict: str = "") -> dict:
	_begin()
	return dryrun.mark(name, work_part, verdict)
