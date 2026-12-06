"""Site templates: save, share, delete, export (design 2c, 3a, 3b, section 7).

The ONLY writer of a ``Jarvis Agent Template`` row: the controller refuses any other save
(Desk, REST, a tool). Each function takes the acting person and checks them first; nothing
here trusts the caller.

- ``save``: build the snapshot from the agent's STORED rows (``strip.build``), let the caller
  put its questions in (``fill``, the builder's S2), pass the allow-list (``strip.clean``), then
  every save check of design 3b. Any problem or portable finding blocks it (strict, D13).
- ``set_access``: Private, or Shared with users or roles. Owner only.
- ``delete``: owner only. Agents made from it stay as they are (copy only, D4).
- ``export``: the portable form only (no owner, sharing, source agent or findings).

S1 is storage only: nothing in the app calls ``save`` yet. The builder's "Save as template"
(S2) calls ``save``; "Make from template" (S3) calls ``read_snapshot`` and ``record_made``.
"""

from __future__ import annotations

import hashlib
import json

import frappe
from frappe import _
from frappe.utils import cint, escape_html

from jarvis.agents import access as agent_access
from jarvis.agents import contract, own_skills
from jarvis.agents.site_templates import sharing, strip

TEMPLATE = sharing.TEMPLATE
AGENT = "Jarvis User Agent"
RUN = "Jarvis Routine Run"
SITE = "site"
AERELE = "aerele"
ORIGIN_SITE = "Site"
ORIGIN_AERELE = "Aerele"
# Caps (design 2c and 3b).
MAX_NAME = 140
MAX_SUMMARY = 200
MAX_SKILLS = contract.MAX_OWN_SKILLS  # 20
MAX_ROUTINES = 5
MAX_QUESTIONS = 5
MAX_SNAPSHOT_BYTES = 200 * 1024  # "snapshot under 200 KB" (3b)
MAX_PER_OWNER = 20  # ASSUMED in 3b
MAX_ID_SLUG = 60
# Caps the design does not give, kept to the sizes the agent itself takes (ASSUMED).
MAX_QUESTION_TEXT = 200
MAX_CHOICES = 20
MAX_CHOICE_TEXT = 140
QUESTION_TYPES = ("number", "text", "choice", "yesno", "link")
QUESTION_KEY_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789_"
MAX_QUESTION_KEY = 40
# A routine goes into a template only after a run that finished after its last change (3a,
# ASSUMED). ``completed`` is the one finished-well status of a run (test or real).
TRIED_STATUSES = ("completed",)
# Who may export a template (design 5a step 4: "System Manager only"). ASSUMED: they must also
# be able to read it (its owner, or a person it is shared with).
EXPORT_ROLE = "System Manager"
EXPORT_REFUSED = "Only a System Manager can export a template."
AGENT_NOT_FOUND = "This agent was not found, or it belongs to someone else."
NOT_LIVE = "Only a live agent can be saved as a template. Try it and take it live first."
NOT_TRIED = "{title} has not finished a run since its last change. Try it first."


# --------------------------------------------------------------------------- #
# controller helpers
# --------------------------------------------------------------------------- #
def refuse_tool_write() -> None:
	from jarvis.tools.registry import in_tool_dispatch

	# The one exception: the root agent's save tools, after the person confirmed the card
	# (``jarvis.agents.builder.write_scope``), as for agents, routines and stacks (S2).
	if in_tool_dispatch() and not frappe.flags.get("agent_builder_save"):
		frappe.throw(
			_("Templates can only be changed on the Agents page, not from a chat."), frappe.PermissionError
		)


def new_template_id(template_name, origin: str = SITE) -> str:
	"""``site.<name>``, unique on the site. Only the shipped import writes ``aerele.`` (S5)."""
	slug = own_skills.slugify(template_name)[:MAX_ID_SLUG].strip("-") or "template"
	# system context: ids of every owner's templates, so two never share one.
	taken = set(frappe.get_all(TEMPLATE, pluck="template_id"))
	candidate, n = f"{origin}.{slug}", 1
	while candidate in taken:
		n += 1
		tail = f"-{n}"
		candidate = f"{origin}.{slug[: MAX_ID_SLUG - len(tail)].strip('-')}{tail}"
	return candidate


def tidy(doc) -> None:
	"""The name and summary, tidied and capped."""
	doc.template_name = " ".join(str(doc.template_name or "").split())
	if not doc.template_name:
		frappe.throw(_("Give the template a name."))
	if len(doc.template_name) > MAX_NAME:
		frappe.throw(_("The name can be at most {0} characters.").format(MAX_NAME))
	doc.summary = " ".join(str(doc.summary or "").split())
	if len(doc.summary) > MAX_SUMMARY:
		frappe.throw(_("The summary can be at most {0} characters.").format(MAX_SUMMARY))


# --------------------------------------------------------------------------- #
# reads
# --------------------------------------------------------------------------- #
def not_found():
	frappe.throw(_(sharing.NOT_FOUND), frappe.PermissionError)


def owned_doc(name, user: str):
	"""The owner's row, to change it. Anyone else, and a missing row, get ``NOT_FOUND``."""
	if not sharing.may_edit(name, user):
		not_found()
	return frappe.get_doc(TEMPLATE, name)  # to change it


def readable_row(name, user: str) -> frappe._dict:
	"""``sharing.ROW_FIELDS`` of a template ``user`` may read, else ``NOT_FOUND``."""
	row = sharing.template_row(name)
	if not sharing.row_allows(row, user):
		not_found()
	return row


def read_snapshot(name: str) -> dict:
	"""The stored portable form. The caller has checked who may read it."""
	return _json(frappe.db.get_value(TEMPLATE, name, "snapshot_json"), {})


def record_made(name: str) -> None:
	"""One more agent made from the template (S3). A recorded number only."""
	table = frappe.qb.DocType(TEMPLATE)
	frappe.qb.update(table).set(table.made_count, table.made_count + 1).where(table.name == name).run()


# --------------------------------------------------------------------------- #
# save (storage side of "Save as template", S2)
# --------------------------------------------------------------------------- #
def prepare(user: str, agent: str, routines=()) -> strip.Built:
	"""What "Save as template" would store now, before any question: the snapshot, the
	stripped lines, the question candidates and the problems. Changes nothing."""
	_check_source(user, agent, routines)
	return strip.build(agent, user, routines)


def save(
	user: str,
	agent: str,
	*,
	template_name: str,
	summary: str = "",
	routines=(),
	questions=(),
	fill=None,
	name: str | None = None,
):
	"""Save the owner's live agent ``agent`` (with its routines ``routines``, names) as a
	template, Private; or save again into the owner's template ``name`` (version + 1).

	``fill(snapshot) -> snapshot`` is the builder's step that puts ``{{ask.key}}`` where a chosen
	value was (S2); ``questions`` the questions it made. The snapshot is always built here
	from the stored rows; ``fill`` only edits it, and ``strip.clean`` runs after it."""
	if user != frappe.session.user:
		frappe.throw(_("Save a template as yourself."), frappe.PermissionError)
	_check_source(user, agent, routines)
	doc = owned_doc(name, user) if name else frappe.new_doc(TEMPLATE)
	if not name and frappe.db.count(TEMPLATE, {"owner": user}) >= MAX_PER_OWNER:
		frappe.throw(_("You can have at most {0} templates. Delete one to make room.").format(MAX_PER_OWNER))
	built = strip.build(agent, user, routines)
	snapshot = fill(built.snapshot) if fill else built.snapshot
	snapshot = strip.clean({**(snapshot or {}), "questions": list(questions or [])})
	doc.template_name, doc.summary = template_name, summary
	tidy(doc)
	check_snapshot(snapshot, doc.template_name, doc.summary)
	doc.update(
		{
			"snapshot_json": strip.canonical(snapshot),
			"stripped_json": json.dumps(built.stripped, ensure_ascii=False),
			"lint_json": "[]",  # strict: a save with any finding was refused above
			"checksum": checksum(snapshot),
			"framework_version": contract.FRAMEWORK_VERSION,
			"source_agent": frappe.db.get_value(AGENT, agent, "agent_id"),
			"version": cint(doc.version) + 1 if name else 1,
		}
	)
	doc.flags.from_template_store = True
	if name:
		doc.save(ignore_permissions=True)
	else:
		doc.insert(ignore_permissions=True)
	return doc


def _check_source(user: str, agent: str, routines) -> None:
	"""The owner's own LIVE agent, at most 5 of their routines on it, each tried since its last
	change (design 3a)."""
	if not agent_access.may_edit(agent, user):
		frappe.throw(_(AGENT_NOT_FOUND), frappe.PermissionError)
	if cint(frappe.db.get_value(AGENT, agent, "is_draft")):
		frappe.throw(_(NOT_LIVE))
	names = [n for n in dict.fromkeys(routines or ()) if isinstance(n, str) and n]
	if len(names) > MAX_ROUTINES:
		frappe.throw(_("A template can hold at most {0} routines.").format(MAX_ROUTINES))
	if not names:
		return
	routine, run = frappe.qb.DocType("Jarvis Routine"), frappe.qb.DocType(RUN)
	rows = (
		frappe.qb.from_(routine)
		.left_join(run)
		.on(
			(run.routine == routine.name)
			& (run.routine_version == routine.version)
			& run.status.isin(TRIED_STATUSES)
		)
		.select(routine.name, routine.title, run.name.as_("run"))
		.where(routine.name.isin(names))
		.where((routine.agent == agent) & (routine.routine_owner == user))
		.run(as_dict=True)
	)
	if {r.name for r in rows} != set(names):
		frappe.throw(_("A routine was not found on this agent."), frappe.PermissionError)
	tried = {r.name for r in rows if r.run}
	for row in rows:
		if row.name not in tried:
			frappe.throw(_(NOT_TRIED).format(title=frappe.bold(escape_html(row.title or row.name))))


def checksum(snapshot: dict) -> str:
	return hashlib.sha256(strip.canonical(snapshot).encode()).hexdigest()


# --------------------------------------------------------------------------- #
# the save checks (design 3b)
# --------------------------------------------------------------------------- #
def findings(snapshot: dict, template_name: str = "", summary: str = "", private_names=None) -> list[dict]:
	"""Everything that must be fixed before the snapshot can be stored, as ``{where,
	message}``: the PROBLEM rows of the strip table and the portable check L6 on every text."""
	if private_names is None:
		from jarvis.agents.stacks import env

		private_names = env.site_names()
	texts = strip.texts_of(snapshot, name=template_name, summary=summary)
	return strip.problems_of(snapshot) + strip.portable_findings(texts, private_names)


def check_snapshot(snapshot: dict, template_name: str = "", summary: str = "") -> None:
	"""Refuse a snapshot that breaks a cap, a shape or a placeholder rule, or that has any
	finding (strict). ``snapshot`` has passed ``strip.clean``."""
	size = len(strip.canonical(snapshot).encode())
	if size > MAX_SNAPSHOT_BYTES:
		frappe.throw(
			_("This template is too big: at most {0} KB, now {1} KB.").format(
				MAX_SNAPSHOT_BYTES // 1024, -(-size // 1024)
			)
		)
	_check_agent(snapshot.get("agent") or {})
	_check_skills(snapshot.get("skills") or [])
	_check_questions(snapshot.get("questions") or [])
	_check_placeholders(snapshot)
	_check_routines(snapshot.get("routines") or [], snapshot.get("questions") or [])
	found = findings(snapshot, template_name, summary)
	if found:
		frappe.throw(
			_("Fix the template before you save it ({0} to fix). First: {1}").format(
				len(found), escape_html(found[0]["message"])
			)
		)


def _check_agent(agent: dict) -> None:
	from jarvis.chat import agent_persona
	from jarvis.jarvis.doctype.jarvis_user_agent import jarvis_user_agent as ua

	if not isinstance(agent.get("agent_name"), str) or not agent["agent_name"].strip():
		frappe.throw(_("The agent in a template needs a name."))
	for key, cap, label in (
		("agent_name", ua.MAX_NAME, _("The agent's name")),
		("description", ua.MAX_DESCRIPTION, _("The description")),
		("instructions", ua.MAX_INSTRUCTIONS, _("The instructions")),
	):
		value = agent.get(key) or ""
		if not isinstance(value, str) or len(value) > cap:
			frappe.throw(_("{0} can be at most {1} characters.").format(label, cap))
	problems = agent_persona.owner_part_problems(agent.get("instructions") or "")
	if problems:
		frappe.throw(_(problems[0]))


def _check_skills(skills: list) -> None:
	if len(skills) > MAX_SKILLS:
		frappe.throw(_("A template can hold at most {0} skills.").format(MAX_SKILLS))
	seen = set()
	for skill in skills:
		name = skill.get("name")
		if not isinstance(name, str) or not name or own_skills.slugify(name) != name or name in seen:
			frappe.throw(_("Every skill needs its own name, in lowercase letters, digits and hyphens."))
		seen.add(name)
		if (
			len(str(skill.get("description") or "")) > contract.MAX_OWN_SKILL_DESCRIPTION
			or len(str(skill.get("body") or "")) > contract.MAX_OWN_SKILL_BODY
		):
			frappe.throw(_("The skill {0} is too long.").format(frappe.bold(escape_html(name))))


def _check_questions(questions: list) -> None:
	if len(questions) > MAX_QUESTIONS:
		frappe.throw(_("A template can ask at most {0} questions.").format(MAX_QUESTIONS))
	seen = set()
	for q in questions:
		key = q.get("key")
		if (
			not isinstance(key, str)
			or not key
			or len(key) > MAX_QUESTION_KEY
			or any(c not in QUESTION_KEY_CHARS for c in key)
			or key in seen
		):
			frappe.throw(_("Every question needs its own key, in lowercase letters, digits and _."))
		seen.add(key)
		text = q.get("text")
		if not isinstance(text, str) or not text.strip() or len(text) > MAX_QUESTION_TEXT:
			frappe.throw(
				_("Each question needs its words, at most {0} characters.").format(MAX_QUESTION_TEXT)
			)
		if q.get("type") not in QUESTION_TYPES:
			frappe.throw(_("A question is a number, text, choice, yes or no, or a record."))
		choices = q.get("choices")
		if choices is not None and (
			not isinstance(choices, list)
			or len(choices) > MAX_CHOICES
			or any(not isinstance(c, str) or len(c) > MAX_CHOICE_TEXT for c in choices)
		):
			frappe.throw(_("A question can offer at most {0} short choices.").format(MAX_CHOICES))
		if q["type"] == "choice" and not choices:
			frappe.throw(_("A choice question needs its choices."))
		if q["type"] == "link" and not (isinstance(q.get("doctype"), str) and q["doctype"]):
			frappe.throw(_("A record question needs its record type."))


def _check_placeholders(snapshot: dict) -> None:
	"""Every ``{{ask.key}}`` has its question, and every question is used."""
	body = {k: v for k, v in snapshot.items() if k != "questions"}
	used = set(strip.ASK_RE.findall(json.dumps(body, ensure_ascii=False)))
	keys = {q.get("key") for q in snapshot.get("questions") or []}
	missing = sorted(used - keys)
	if missing:
		frappe.throw(
			_("The template asks {0}, but has no such question.").format("{{ask." + missing[0] + "}}")
		)
	unused = sorted(keys - used)
	if unused:
		frappe.throw(_("The question {0} is not used in the template.").format(unused[0]))


def _check_routines(routines: list, questions: list) -> None:
	"""Each routine's start kind and steps, checked as a saved routine would be, with each
	question's default (or a sample) in place of its ``{{ask.key}}``."""
	from jarvis.agents.stacks import env
	from jarvis.agents.steps import placeholders

	if len(routines) > MAX_ROUTINES:
		frappe.throw(_("A template can hold at most {0} routines.").format(MAX_ROUTINES))
	samples = {q["key"]: _sample(q) for q in questions}
	for routine in routines:
		title = routine.get("title")
		if not isinstance(title, str) or not title.strip() or len(title) > MAX_NAME:
			frappe.throw(_("Every routine needs a title of at most {0} characters.").format(MAX_NAME))
		if (routine.get("trigger") or {}).get("type") not in strip.TRIGGER_KINDS:
			frappe.throw(_("{0} must start by hand, on a schedule or on a record change.").format(title))
		env.check_playbook_steps(placeholders.fill_ask(routine.get("steps") or [], samples))


def _sample(question: dict):
	"""A stand-in answer for the step check: the default, else one of the right type."""
	if question.get("default") not in (None, ""):
		return question["default"]
	return {
		"number": question.get("min") if isinstance(question.get("min"), int | float) else 1,
		"yesno": True,
		"choice": (question.get("choices") or ["x"])[0],
	}.get(question.get("type"), "x")


# --------------------------------------------------------------------------- #
# share, delete, export
# --------------------------------------------------------------------------- #
def set_access(user: str, name: str, visibility: str, access: list):
	"""Private, or Shared with ``access`` = ``[{principal_type, principal}]``. Owner only; a
	site-wide role needs a Jarvis admin (``sharing.SITE_WIDE_ROLES``, checked by the controller)."""
	doc = owned_doc(name, user)
	if visibility not in (sharing.PRIVATE, sharing.SHARED):
		frappe.throw(_("Choose Private or Shared."))
	if not isinstance(access, list) or any(not isinstance(r, dict) for r in access):
		frappe.throw(_("The people to share with must be a list of objects."))
	doc.visibility = visibility
	doc.set("access", [])
	for row in access:
		doc.append("access", {"principal_type": row.get("principal_type"), "principal": row.get("principal")})
	doc.flags.from_template_store = True
	doc.save(ignore_permissions=True)
	return doc


def delete(user: str, name: str) -> None:
	"""Delete the owner's template. Agents made from it are not touched (copy only)."""
	doc = owned_doc(name, user)
	doc.flags.from_template_store = True
	doc.delete(ignore_permissions=True)


def may_export(name, user: str) -> frappe._dict:
	"""The template's row when ``user`` may export it: they can read it (else ``NOT_FOUND``)
	and hold ``EXPORT_ROLE``. One function to change the rule."""
	row = readable_row(name, user)
	if user != "Administrator" and EXPORT_ROLE not in frappe.get_roles(user):
		frappe.throw(_(EXPORT_REFUSED), frappe.PermissionError)
	return row


def export(user: str, name: str) -> dict:
	"""The portable form: what another site needs to import it, and nothing about who made
	it, who it is shared with or which agent it came from."""
	may_export(name, user)
	row = frappe.db.get_value(
		TEMPLATE,
		name,
		[
			"template_id",
			"template_name",
			"summary",
			"version",
			"framework_version",
			"checksum",
			"snapshot_json",
		],
		as_dict=True,
	)
	return {
		"format": strip.FORMAT,
		"template_id": row.template_id,
		"template_name": row.template_name,
		"summary": row.summary or "",
		"version": cint(row.version),
		"framework_version": row.framework_version,
		"checksum": row.checksum,
		"snapshot": _json(row.snapshot_json, {}),
	}


def _json(raw, default):
	if not raw:
		return default
	try:
		return json.loads(raw) if isinstance(raw, str) else raw
	except ValueError:
		return default
