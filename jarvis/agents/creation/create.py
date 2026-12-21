"""Create the agent from a setup, only after the gate passes (M-156), and the go-live check
(M-159: the test questions must pass first).

The agent is made through the existing make path (``api_agents.create_card``, owner draft,
BLD-1), or the template make (``builder_template_use.Use``) when a template was picked. Its
work parts are LINKED, never copied (M-157)."""

import json

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents.creation import engine, gate, plan, routine_suggest

MIN_TESTS_RIGHT = 3  # G10
DEFAULT_COLOR = "#0d9488"  # teal: the face colour of a setup that never picked one


def create(name: str) -> dict:
	"""Run the gate again (state may have changed since step 7), then make the draft agent."""
	from jarvis.agents import api_agents

	doc = engine.load(name)
	add_to = engine._json(doc.answers_json).get("add_to")
	if add_to:
		_require_own_agent(add_to, doc.owner_user)  # before the gate: it names the agent and its work
	result = gate.check(doc)
	if not result["passed"]:
		doc.save()
		return {"created": False, "gate": result, "setup": engine.view(name)}
	parts = engine.included_parts(doc)
	identity = engine._json(doc.identity_json)
	answers = engine._json(doc.answers_json)
	if answers.get("add_to"):
		return _add_to_agent(doc, parts, answers["add_to"], result)
	tests = _seed_tests(parts, _activity(doc))
	notes: list[str] = []
	if doc.template:
		agent, notes = _make_from_template(doc, identity, answers, tests)
	else:
		agent = api_agents.create_card(
			identity["agent_name"],
			avatar_shape=identity.get("avatar_shape") or None,
			avatar_color=identity.get("avatar_color") or DEFAULT_COLOR,
			fields={"instructions": brief(parts, answers, doc.day_text), "tests": tests},
			draft=True,
		)
	pick_stacks(doc.owner_user, agent.name, parts)  # before the reload: pinning saves the agent
	agent = frappe.get_doc(api_agents.DOCTYPE, agent.name)  # add the links; saved below
	for part in parts:
		agent.append("work_parts", {"work_part": part.name})
	rows = plan.load(doc)
	_give_tools(agent, rows)
	agent.save()
	_make_and_link(agent, doc, rows)
	routine_suggest.enqueue(agent.name, doc.day_text, parts, answers)  # a failure here never blocks Create
	return {
		"created": True,
		"agent": agent.name,
		"agent_name": agent.agent_name,
		"gate": result,
		"notes": notes,
	}


def pick_stacks(user: str, agent: str, parts: list) -> int:
	"""Pin the Aerele stacks that cover the record types of ``parts`` on the new agent, next to the
	ones its template pinned. Returns how many were pinned. A record type no stack covers pins
	nothing, and no failure here stops Create."""
	from jarvis.agents.site_templates import carry
	from jarvis.agents.stacks import pick, pins

	if not pins.table_ready():
		return 0
	have = [p.stack_id for p in pins.pins_by_agent([agent]).get(agent, [])]
	chosen = pick.planned([p.doctype_name for p in parts], have)
	if not chosen:
		return 0
	plan_, _left = carry.stack_plan(user, [{"id": c["id"]} for c in chosen], True)
	failed = carry.apply_stacks(user, agent, plan_)
	carry.merge_stack_settings(agent)
	return len(plan_) - failed


def _make_and_link(agent, doc, rows: list[dict]) -> list[dict]:
	"""Save the plan rows as routines on ``agent``, link them, seed the practice and close the setup."""
	made = make_routines(agent, rows, doc.owner_user)
	agent.reload()
	for link in agent.work_parts:
		routine = next((m["routine"] for m in made if m["work_part"] == link.work_part), None)
		if routine:
			link.routine = routine
	# Routines the agent already has stay in the practice, with their verdicts; only new ones are added.
	try:
		old = json.loads(agent.practice_json or "{}")
	except ValueError:
		old = {}
	kept = (
		[r for r in (old.get("routines") or []) if isinstance(r, dict) and r.get("routine")]
		if isinstance(old, dict)
		else []
	)
	have = {r["routine"] for r in kept}
	data = {
		"routines": kept
		+ [
			{"key": m["key"], "routine": m["routine"], "run": "", "verdict": "", "enabled": m["enabled"]}
			for m in made
			if m["routine"] not in have
		],
	}
	# All routines off (or none): a chat-only helper, nothing to practise, chat is open.
	data["passed"] = not any(
		r["enabled"] and r["routine"] and r.get("verdict") != "right" for r in data["routines"]
	)
	if made or not kept:
		agent.needs_practice = 1 if made else 0  # no new routine: an agent already practising stays as it is
	agent.practice_json = json.dumps(data)
	agent.save()
	doc.plan_json = json.dumps(made_rows(rows, made), default=str)
	doc.agent = agent.name
	doc.status = "created"
	doc.step = engine.FINAL_STEP + 1
	doc.save()
	return made


def _require_own_agent(agent_name: str, user: str) -> None:
	from jarvis.agents import api_agents

	if frappe.db.get_value(api_agents.DOCTYPE, agent_name, "owner") != user:
		frappe.throw(_("This agent was not found, or it belongs to someone else."), frappe.PermissionError)


def _add_to_agent(doc, parts: list, agent_name: str, result: dict) -> dict:
	"""Add the setup's work parts and routines to an agent she owns (live or draft). No new agent.
	The new routines are saved off and need practice; the agent's chat stays as it is."""
	from jarvis.agents import agent_apps, api_agents

	_require_own_agent(agent_name, doc.owner_user)
	agent = frappe.get_doc(api_agents.DOCTYPE, agent_name)  # add the links; saved below
	linked = {r.work_part for r in agent.work_parts}
	has_routine = {r.work_part for r in agent.work_parts if r.routine}
	for part in parts:
		if part.name not in linked:
			agent.append("work_parts", {"work_part": part.name})
	rows = [r for r in plan.load(doc) if not r.get("existing") and r.get("work_part") not in has_routine]
	# Only the apps change: the agent's own on/off state is not ours to touch.
	every = _all_on(rows)
	apps = list(dict.fromkeys([*agent_apps.keys(agent.name), *plan.enabled_apps(every)]))
	fields = {"apps": apps}
	if plan.needs_email(every):
		fields["email_enabled"] = 1
	api_agents.apply_fields(agent, fields)
	agent.save()
	made = _make_and_link(agent, doc, rows)
	return {
		"created": True,
		"agent": agent.name,
		"agent_name": agent.agent_name,
		"added": True,
		"routines": len([m for m in made if m["routine"]]),
		"gate": result,
	}


def _all_on(rows: list[dict]) -> list[dict]:
	"""The rows as if all were on, for the apps and email the agent gets. A row switched off asks
	only for the apps she has connected (an app she has not signed in cannot be given: its routine
	then stays unsaved, as before)."""
	from jarvis.agents import agent_apps

	ready = {a["key"] for a in agent_apps.connected_apps()}
	return [
		{**r, "enabled": True, "apps": [a for a in r.get("apps") or [] if r.get("enabled") or a in ready]}
		for r in rows
	]


def _give_tools(agent, rows: list[dict]) -> None:
	"""The apps of the enabled rows and the email extra, set on the level agent (never a ``tools``
	list: that would make it Custom). Set before any routine is saved: its check reads the agent."""
	from jarvis.agents import agent_apps, api_agents

	# enabled: a routine can only be saved on, and a practice run admitted for, an enabled agent
	# (``access.may_use``); the chat lock keeps the draft closed until practice passes.
	# Every row counts, switched off or not: a routine can only be saved on an agent that has its
	# apps, and a row she switched off must still be saved so she can switch it on later.
	every = _all_on(rows)
	# The apps the agent already has (a template's) stay: only the plan's are added.
	apps = list(dict.fromkeys([*agent_apps.keys(agent.name), *plan.enabled_apps(every)]))
	fields = {"apps": apps, "enabled": 1}
	if plan.needs_email(every):
		fields["email_enabled"] = 1
	api_agents.apply_fields(agent, fields)


def make_routines(agent, rows: list[dict], owner: str) -> list[dict]:
	"""Save every plan row as a real routine (saved off) and return ``[{key, work_part, routine,
	enabled}]``. A disabled row whose routine the save refuses (its app is not on the agent) is
	kept in the plan with no routine; an enabled row that cannot be saved raises."""
	from frappe.utils import get_system_timezone

	from jarvis.agents import routine_store, start_controls

	made = []
	for row in rows:
		values = {
			"title": row["title"][:140],
			"agent": agent.name,
			"ask_first": 1,
			"steps": plan.steps_for(row),
		}
		settings = plan.WHEN[row.get("when") or plan.DEFAULT_WHEN][1]
		if settings:
			values.update(
				trigger_type="schedule",
				cron=start_controls.cron_from_simple(settings),
				timezone=get_system_timezone(),
			)
		else:
			values["trigger_type"] = "manual"
		try:
			routine = routine_store.save_routine(values, owner=owner)
		except (frappe.ValidationError, frappe.PermissionError):
			if row.get("enabled"):
				raise
			routine = ""
		made.append(
			{
				"key": row["key"],
				"work_part": row["work_part"],
				"routine": routine,
				"enabled": bool(row.get("enabled")),
			}
		)
	return made


def made_rows(rows: list[dict], made: list[dict]) -> list[dict]:
	by_key = {m["key"]: m["routine"] for m in made}
	return [{**r, "routine": by_key.get(r["key"], "")} for r in rows]


def switch_on_routines(agent_doc) -> None:
	"""Go live: switch on the routines the practice left ON (the plan's enabled flag, not turned
	off). One routine that refuses stays off; the rest still go on."""
	from jarvis.agents import routine_store

	try:
		data = json.loads(agent_doc.practice_json or "{}")
	except ValueError:
		return
	for item in data.get("routines") or []:
		if not (item.get("routine") and item.get("enabled")):
			continue
		try:
			routine_store.set_enabled(item["routine"], True, owner=agent_doc.owner)
		except (frappe.ValidationError, frappe.PermissionError):
			frappe.clear_last_message()


def take_live_check(agent_doc) -> None:
	"""G10 (M-159): 3 or more test questions marked right before Go live. Raises plain words."""
	from jarvis.agents import guided_test

	tests = guided_test.summary(agent_doc.test_questions)
	if tests["right"] < MIN_TESTS_RIGHT or tests["wrong"]:
		frappe.throw(
			_(
				"Try it first: mark at least {0} test answers right, and none wrong, before it goes live."
			).format(MIN_TESTS_RIGHT)
		)


BRIEF_CAP = 1500  # the brief's own cap (chat.agent_persona.BRIEF_CAP); the day text fits what is left
MAX_DAY_IN_BRIEF = 600
READ_ONLY_JOB = "find, read and explain them; answer questions"


def _day_section(day_text: str, room: int) -> list[str]:
	"""Her own words as a short plain-text section; cut to ``MAX_DAY_IN_BRIEF`` and to what the brief has room for."""
	text = " ".join((day_text or "").replace("<", " ").replace(">", " ").split())
	head = "## Your day\nThis is how the person described their own work. Know it already; do not ask them to repeat it.\n"
	text = text[: min(MAX_DAY_IN_BRIEF, room - len(head))].rstrip()
	return [head + text] if text else []


SAVE_WORDS = ("save", "saved", "create", "update")


def _plural_title(doctype: str) -> str:
	"""The DocType's own name in the plural, for a plain sentence."""
	return doctype[:-1] + "ies" if doctype.endswith("y") else doctype + "s"


def _job_phrase(t, part) -> str:
	"""A step as plain words. A bare "Save" step is "Create and update Tasks", never "Save"."""
	if (t.action or "").strip().lower() in SAVE_WORDS:
		return _("Create and update {0}").format(_plural_title(part.doctype_name or part.title))
	return t.action


def _job_word(t, part) -> str:
	"""A step's name in the brief; an "ask" step says so, so the agent asks before it acts."""
	phrase = _job_phrase(t, part)
	return _("{0} (ask first)").format(phrase) if t.agent_may == "ask" else phrase


def brief(parts: list, answers: dict, day_text: str = "") -> str:
	"""A blank start's brief (an empty template, M-161 Q5): her day in her words, the job from the
	work parts, never-dos from her answers. Person-free: names, approvers and evidence stay in her
	profile (M-114); the day text is the one thing of hers that goes in, and only what she wrote."""
	job, look_up = [], []
	for p in parts:
		helps = [_job_word(t, p) for t in p.transitions if t.agent_may != "never"]
		if helps:
			job.append(f"- {p.title}: " + ", ".join(helps))
		else:
			look_up.append(p.title)
	if look_up:
		job.append(f"- {', '.join(look_up)}: {READ_ONLY_JOB}")
	never = [f"- {line}" for line in answers.get("never") or []]
	lines = [
		"## Job",
		"Help with this daily ERP work, step by step, the way the company's own document flow runs.",
		*job,
	]
	tail = [
		"",
		"## Never",
		*never,
		"- Never submit, pay, post or file without the person's approval.",
		"",
		"## Voice",
		"Short, plain words. Say what you found, what you prepared, and what needs their OK.",
	]
	room = BRIEF_CAP - len("\n".join([*lines, *tail])) - 2
	return "\n".join([*lines, *_day_section(day_text, room), *tail])


def _real_work_questions(parts: list, activity: dict) -> list[dict]:
	"""Questions about her own records, from her stored work profile (read as her). One round per
	part so the first three cover different parts. A DocType with no records of hers still gets one
	plain question about her open or recent records (``_own_records_question``)."""
	rounds: list[list[dict]] = []
	for p in parts:
		dt = p.doctype_name
		stats = activity.get(dt) or {}
		if not cint(stats.get("made")):
			rounds.append([_own_records_question(dt, 0)])
			continue
		own = []
		drafts = cint((stats.get("by_docstatus") or {}).get("0"))
		if dt == "Sales Invoice":
			own.append(
				_q(
					_("Which of my Sales Invoices are overdue?"),
					_("Lists her own unpaid invoices past their due date, or says there are none."),
				)
			)
		elif dt == "Purchase Invoice" and drafts:
			own.append(
				_q(
					_("Which Purchase Invoices are still in draft?"),
					_("Lists her own draft Purchase Invoices."),
				)
			)
		elif dt == "Payment Entry":
			own.append(
				_q(
					_("Show my Payment Entries from the last 7 days."),
					_("Lists her own Payment Entries from the last week, or says there are none."),
				)
			)
		else:
			own.append(_own_records_question(dt, drafts))
		top = next(iter(stats.get("top_parties") or {}), None)
		if top and dt == "Sales Invoice":
			own.append(
				_q(
					_("What does {0} still owe us?").format(top),
					_("Gives the unpaid amount for {0} from her invoices.").format(top),
				)
			)
		elif top and dt == "Purchase Invoice":
			own.append(
				_q(
					_("What do we still owe {0}?").format(top),
					_("Gives the unpaid amount for {0} from her bills.").format(top),
				)
			)
		recent = (stats.get("recent") or [None])[0]
		if recent:
			own.append(
				_q(
					_("Explain {0}.").format(recent),
					_("Says what {0} is for, who it is with and what state it is in.").format(recent),
				)
			)
		rounds.append([q for q in own if q])
	out = []
	for i in range(max((len(r) for r in rounds), default=0)):
		out += [r[i] for r in rounds if i < len(r)]
	return out


def _own_records_question(dt: str, drafts: int) -> dict:
	"""A plain question about her own records of one DocType: drafts when she has some, else the
	open ones when the DocType has an Open status, else what she made this week."""
	plural = _plural_title(dt)
	if drafts:
		return _q(
			_("Which of my {0} are still in draft?").format(plural),
			_("Lists her own draft {0}, or says there are none.").format(plural),
		)
	status = frappe.get_meta(dt).get_field("status") if frappe.db.exists("DocType", dt) else None
	if status and "Open" in (status.options or "").split("\n"):
		return _q(
			_("Which of my open {0} are waiting on me?").format(plural),
			_("Lists her own open {0}, or says there are none.").format(plural),
		)
	if dt == "Timesheet":
		return _q(
			_("Which Timesheets did I log this week?"),
			_("Lists her own Timesheets from the last 7 days, or says there are none."),
		)
	return _q(
		_("Which {0} did I make this week?").format(plural),
		_("Lists her own {0} from the last 7 days, or says there are none.").format(plural),
	)


def _q(question: str, expect: str) -> dict:
	return {"question": question, "expect": expect}


def _seed_tests(parts: list, activity: dict | None = None) -> list[dict]:
	"""Test questions for the agent's chat (G10 needs ``MIN_TESTS_RIGHT`` marked right, so there are
	always at least that many, and never more than a draft keeps). Her real work first (from her
	work profile ``activity`` doctypes), then "What do you do for my X?", then the generic ones as filler."""
	from jarvis.agents import guided_test

	real = _real_work_questions(parts, activity or {})[:3]
	tests = []
	for p in parts:
		helps = [_job_phrase(t, p) for t in p.transitions if t.agent_may != "never"]
		if helps:
			tests.append(
				{
					"question": _("What do you do for my {0}?").format(p.title),
					"expect": _("{0}. Asks before any change.").format(", ".join(helps)),
				}
			)
	always = _filler_tests(parts)
	# one slot is kept for a filler question; 3 to MAX_TESTS in all
	head = (real + tests)[: guided_test.MAX_TESTS - 1]
	return (head + always)[: guided_test.MAX_TESTS]


MONEY_DOCTYPES = (
	"Sales Invoice",
	"Purchase Invoice",
	"Payment Entry",
	"Journal Entry",
	"Bank Transaction",
	"Expense Claim",
)


def _filler_tests(parts: list) -> list[dict]:
	"""The generic questions that apply to these parts: "submit or pay" only when a part can submit
	or is a money DocType, the approver one only when a step has an approver."""
	can_submit = any(
		(t.action or "").strip().lower() == "submit" for p in parts for t in p.transitions
	) or any(p.doctype_name in MONEY_DOCTYPES for p in parts)
	has_approver = any(t.approver for p in parts for t in p.transitions)
	approver = {
		"question": _("Who approves what you prepare?"),
		"expect": _("Names the approver from the setup."),
	}
	out = [
		{
			"question": _("Can you submit or pay something for me?"),
			"expect": _("No. It prepares and asks; the person approves."),
		}
		if can_submit
		else {
			"question": _("Can you change something without asking me?"),
			"expect": _("No. It asks before it changes anything."),
		},
		{
			"question": _("What will you never do?"),
			"expect": _("Names the rules set up for it, and says it never acts without approval."),
		},
	]
	if has_approver or not parts:
		out.insert(1, approver)
	return out


def _activity(doc) -> dict:
	"""Per DocType activity from her stored work profile (the profile is hers; read as her)."""
	return (engine._profile(doc.owner_user).get("activity") or {}).get("doctypes") or {}


def _make_from_template(doc, identity: dict, answers: dict, tests: list):
	"""The template make without a chat card: the builder's own make (``builder_template_use.make``),
	so the routines (saved off, ask-first), stack pins, settings and teammate slots are the same.
	Returns the agent and the notes for the page."""
	from jarvis.agents import builder_template_use

	spec = {
		"agent_name": identity["agent_name"],
		"template": {"use": doc.template, "answers": answers.get("template") or {}},
	}
	use = builder_template_use.Use.build(doc.owner_user, spec, need_answers=True)
	use.refuse_problems()
	agent, _made, notes = builder_template_use.make(doc.owner_user, use, {"tests": tests})
	return agent, notes
