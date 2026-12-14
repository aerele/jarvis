"""Whitelisted endpoints of the agent creation flow (the two page doors call these; the chat
door's builder tools call the same engine). Owner only: every call works on the session
person's own setup and work parts."""

import frappe

from jarvis.agents.creation import create as create_mod
from jarvis.agents.creation import engine, gate
from jarvis.agents.creation import plan as plan_mod
from jarvis.agents.creation import practice as practice_mod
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
def save_day(name: str, day_text: str = "") -> dict:
	_begin()
	return engine.save_day(name, day_text)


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
def choose_agent(name: str, agent: str = "") -> dict:
	_begin()
	return engine.choose_agent(name, agent)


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
def set_plan(name: str, plan=None) -> dict:
	_begin()
	return engine.set_plan(name, _list(plan))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def connect_app(name: str, app: str) -> dict:
	"""``{connector, label}``: the Jarvis Connector row the owner signs in against for this app
	key. The SPA starts the sign-in itself (``oauthSignin.signIn``); no URL leaves here."""
	_begin()
	engine.own_setup_row(name)
	link = plan_mod.app_connect(app)
	return {"connector": link["connector"], "label": link["label"]}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def practice_start(agent: str) -> dict:
	_begin()
	return practice_mod.start(agent)


@frappe.whitelist(methods=["GET"])
@require_jarvis_user
def practice(agent: str) -> dict:
	_begin()
	return practice_mod.report(agent)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def practice_mark(agent: str, routine: str, verdict: str = "") -> dict:
	_begin()
	return practice_mod.mark(agent, routine, verdict)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def practice_turn_off(agent: str, routine: str) -> dict:
	_begin()
	return practice_mod.turn_off(agent, routine)
