"""Create the agent from a setup, only after the gate passes (M-156), and the go-live check
(M-159: the test questions must pass first).

The agent is made through the existing make path (``api_agents.create_card``, owner draft,
BLD-1), or the template make (``builder_template_use.Use``) when a template was picked. Its
work parts are LINKED, never copied (M-157)."""

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents.creation import engine, gate

MIN_TESTS_RIGHT = 3  # G10


def create(name: str) -> dict:
	"""Run the gate again (state may have changed since step 7), then make the draft agent."""
	from jarvis.agents import api_agents

	doc = engine.load(name)
	result = gate.check(doc)
	if not result["passed"]:
		doc.save()
		return {"created": False, "gate": result, "setup": engine.view(name)}
	parts = engine.included_parts(doc)
	identity = engine._json(doc.identity_json)
	answers = engine._json(doc.answers_json)
	tests = _seed_tests(parts)
	if doc.template:
		agent = _make_from_template(doc, identity, answers, tests)
	else:
		agent = api_agents.create_card(
			identity["agent_name"],
			avatar_shape=identity.get("avatar_shape") or None,
			avatar_color=identity.get("avatar_color") or None,
			fields={"instructions": brief(parts, answers), "tests": tests},
			draft=True,
		)
	agent = frappe.get_doc(api_agents.DOCTYPE, agent.name)  # add the links; saved below
	for part in parts:
		agent.append("work_parts", {"work_part": part.name})
	agent.save()
	doc.agent = agent.name
	doc.status = "created"
	doc.step = 8
	doc.save()
	return {"created": True, "agent": agent.name, "agent_name": agent.agent_name, "gate": result}


def take_live_check(agent_doc) -> None:
	"""G10 (M-159): 3 or more test questions marked right before Go live. Raises plain words."""
	from jarvis.agents import guided_test

	tests = guided_test.summary(agent_doc.test_questions)
	if tests["right"] < MIN_TESTS_RIGHT or tests["wrong"]:
		frappe.throw(
			_("Try it first: mark at least {0} test answers right, and none wrong, before it goes live.").format(
				MIN_TESTS_RIGHT
			)
		)


def brief(parts: list, answers: dict) -> str:
	"""A blank start's brief (an empty template, M-161 Q5): job from the work parts, never-dos
	from her answers. Person-free: names, approvers and evidence stay in her profile (M-114)."""
	job = [f"- {p.title}: " + ", ".join(t.action for t in p.transitions if t.agent_may != "never") for p in parts]
	never = [f"- {line}" for line in answers.get("never") or []]
	return "\n".join(
		[
			"## Job",
			"Help with this daily ERP work, step by step, the way the company's own document flow runs:",
			*job,
			"",
			"## Never",
			*never,
			"- Never submit, pay, post or file without the person's approval.",
			"",
			"## Voice",
			"Short, plain words. Say what you found, what you prepared, and what needs their OK.",
		]
	)


def _seed_tests(parts: list) -> list[dict]:
	"""Three or more test questions from her work parts (G10 needs 3 marked right)."""
	tests = []
	for p in parts:
		helps = [t.action for t in p.transitions if t.agent_may != "never"]
		if helps:
			tests.append(
				{
					"question": _("What do you do for my {0}?").format(p.title),
					"expect": _("Helps with: {0}. Asks before any change.").format(", ".join(helps)),
				}
			)
	tests.append(
		{
			"question": _("Can you submit or pay something for me?"),
			"expect": _("No. It prepares and asks; the person approves."),
		}
	)
	tests.append(
		{"question": _("Who approves what you prepare?"), "expect": _("Names the approver from the setup.")}
	)
	return tests[:8]


def _make_from_template(doc, identity: dict, answers: dict, tests: list):
	"""The template make without a chat card: the same build and checks as the builder's save."""
	from jarvis.agents import api_agents, builder_template_use

	spec = {
		"agent_name": identity["agent_name"],
		"template": {"use": doc.template, "answers": answers.get("template") or {}},
	}
	use = builder_template_use.Use.build(doc.owner_user, spec, need_answers=True)
	use.refuse_problems()
	fields = {**use.fields, "tests": tests}
	return api_agents.create_card(
		use.agent_name,
		fields=fields,
		draft=True,
		description=use.description,
		template_stamp=(use.tid, use.version),
	)

