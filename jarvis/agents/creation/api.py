"""Whitelisted endpoints of the agent creation flow (the two page doors call these; the chat
door's builder tools call the same engine). Owner only: every call works on the session
person's own setup and work parts."""

import functools

import frappe

from jarvis.agents.creation import create as create_mod
from jarvis.agents.creation import edit as edit_mod
from jarvis.agents.creation import engine, gate
from jarvis.agents.creation import plan as plan_mod
from jarvis.agents.creation import practice as practice_mod
from jarvis.chat import user_agents
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user


def _begin() -> None:
	refuse_in_tool_dispatch()
	user_agents.require_enabled()


def _settled(fn):
	"""Two requests that save the same setup row at once (the dialog saves the day text while the
	next step reads) make MariaDB refuse the second ("record has changed since last read", the
	deadlock error). Nothing of it was kept, so run it once more on a fresh read."""

	@functools.wraps(fn)
	def run(*args, **kwargs):
		try:
			return fn(*args, **kwargs)
		except frappe.QueryDeadlockError:
			frappe.db.rollback()  # the refused write left nothing; start the request again
			return fn(*args, **kwargs)

	return run


def _list(value) -> list:
	return frappe.parse_json(value) if isinstance(value, str) else (value or [])


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def start(door: str = "page") -> dict:
	_begin()
	return engine.view(engine.start(door))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def start_edit(agent: str) -> dict:
	"""Open the Name and rules step for one of her own agents."""
	_begin()
	return engine.view(edit_mod.start(agent))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def save_edit(name: str) -> dict:
	_begin()
	return edit_mod.apply(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
@_settled
def abandon(name: str) -> dict:
	_begin()
	return engine.abandon(name)


@frappe.whitelist(methods=["GET", "POST"])  # read only; the SPA calls with POST
@require_jarvis_user
def get(name: str) -> dict:
	_begin()
	return engine.view(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
@_settled
def read_you(name: str, template_doctypes: list | str | None = None) -> dict:
	_begin()
	return engine.read_you(name, _list(template_doctypes))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
@_settled
def propose_parts(name: str, day_text: str = "", ticks: list | str | None = None) -> dict:
	_begin()
	return engine.propose_parts(name, day_text, _list(ticks))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
@_settled
def save_day(name: str, day_text: str = "") -> dict:
	_begin()
	return engine.save_day(name, day_text)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
@_settled
def set_parts(name: str, parts: list | str | None = None) -> dict:
	_begin()
	return engine.set_parts(name, _list(parts))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
@_settled
def set_flow(name: str, work_part: str, transitions: list | str | None = None) -> dict:
	_begin()
	return engine.set_flow(name, work_part, _list(transitions))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
@_settled
def set_step(name: str, step: int = 1) -> dict:
	"""The step the dialog is on, so closing and coming back opens on the same one."""
	_begin()
	return engine.set_step(name, step)


@frappe.whitelist(methods=["GET", "POST"])
@require_jarvis_user
def search_approvers(txt: str = "", work_part: str = "") -> list:
	"""``[{name, full_name}]``: up to 20 enabled people with Jarvis access, for the "Approved by"
	picker. The same people an agent owner may share an agent with. ``work_part`` (the caller's own)
	narrows it to people holding a role that may do the steps the agent prepares; the roles are
	read on the server, never taken from the client."""
	from jarvis.agents import api_agents

	_begin()
	api_agents._rate_limit(frappe.session.user)
	rows = api_agents._user_targets((txt or "").strip()[:100], 20, roles=engine.approver_roles(work_part))
	return [{"name": r["principal"], "full_name": r["label"]} for r in rows]


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def match(name: str) -> dict:
	_begin()
	return engine.match(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
@_settled
def choose_agent(name: str, agent: str = "") -> dict:
	_begin()
	return engine.choose_agent(name, agent)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
@_settled
def choose_template(name: str, template: str = "") -> dict:
	_begin()
	return engine.choose_template(name, template)


@frappe.whitelist(methods=["GET", "POST"])  # read only; the SPA calls with POST
@require_jarvis_user
def template_questions(name: str) -> list:
	_begin()
	return engine.template_questions(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
@_settled
def answer(name: str, answers: list | dict | str | None = None) -> dict:
	_begin()
	return engine.answer(name, frappe.parse_json(answers) if isinstance(answers, str) else (answers or {}))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
@_settled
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
@_settled
def set_plan(name: str, plan: list | dict | str | None = None) -> dict:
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


@frappe.whitelist(methods=["GET", "POST"])  # read only; the SPA calls with POST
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
