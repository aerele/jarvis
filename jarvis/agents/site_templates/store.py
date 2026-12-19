"""Site templates: save, share, delete, export (design 2c, 3a, 3b, section 7).

The ONLY writer of a ``Jarvis Agent Template`` row: the controller refuses any other save
(Desk, REST, a tool). Each function takes the acting person and checks them first; nothing
here trusts the caller.

- ``save``: build the snapshot from the agent's STORED rows (``strip.build``), let the caller
  put its questions in (``fill``, the builder's S2), pass the allow-list (``strip.clean``), then
  every save check of design 3b. Any problem or portable finding blocks it (strict, D13).
- ``set_access``: Private, or Shared with users or roles. Owner only.
- ``delete``: owner only, permanently (no ``Deleted Document`` copy). Agents made from it stay
  as they are (copy only, D4).
- ``remove``: a Jarvis admin takes any template down (design OPEN 2, ASSUMED pick B).
- ``export``: the portable form only (no owner, sharing, source agent or findings).

S1 is storage only: nothing in the app calls ``save`` yet. The builder's "Save as template"
(S2) calls ``save``; "Make from template" (S3) calls ``read_snapshot`` and ``record_made``.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import math
import re
import secrets
import unicodedata
from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import cint, escape_html

from jarvis.agents import access as agent_access
from jarvis.agents import contract, own_skills
from jarvis.agents.site_templates import sharing, strip
from jarvis.permissions import has_jarvis_admin_access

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
QUESTION_TYPES = strip.QUESTION_TYPES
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
# F8 / F9: a save that met another save of the same template (a stale copy, or the same new
# id twice) gets one plain sentence, not the framework's.
CHANGED = "This template changed while you were saving. Try again."
# F12: a stored snapshot whose checksum does not match is never used.
DAMAGED = "This template is damaged and cannot be used."
REMOVE_REFUSED = "Only a Jarvis admin can take a template down."
# M3: a save again writes over what every sharee reads, so only from the agent it came from.
OTHER_SOURCE = "This template was saved from another agent. Save this agent as a new template."
# M4: a label a person reads (name, summary, a question's words and choices) is plain text.
NO_ANGLES = "{0} cannot contain angle brackets."
PLAIN_WORDS = "{0} must be plain words, with no hidden characters."
# H2, M2 (the fill of S2): each names the question and the place, never the value.
PART_OF_NAME = "The question {key} covers only part of a name in {where}. Use the whole name."
STILL_STANDS = "The question {key} still stands in {where}: change it first."
# H3: a question at a record place keeps no default (the new owner picks their own record).
RECORD_DEFAULT = "The question {0} stands where a record of this site goes, so it keeps no default."
FILL_RULE = "FILL"
# M2: number leaves that never count as a question's value standing (a switch, the format, the
# run caps: a number there is a setting, not a value a person chose for a question).
NOT_A_VALUE = ("format", "*_enabled", "skip_holidays", "max_items", "max_model_calls")
# F10: ``site.<slug>-<4 hex>``. The suffix is random, so an id never tells whether another
# person has a template of that name, and a deleted template's id is not given again on
# purpose (a 1 in 65,536 chance per name; the unique index refuses a clash and the save tries
# one new suffix).
ID_SUFFIX_BYTES = 2
# S3 review F3: a stored text holds none of these Unicode categories (control, format, surrogate,
# private use, unassigned), except a line break, a tab or a carriage return in long text. Format
# (Cf) includes the zero-width joiners some scripts and emoji use: refused too, on purpose
# (strict, one place to relax). Checked at save and on every read of a template (S3).
HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn"})
ALLOWED_CONTROLS = frozenset("\n\t\r")
HIDDEN_TEXT = "The template holds hidden characters at {0}. Take them out, then save it again."
# A one-line text of the template (no line break there either): titles, names, a start setting.
ONE_LINE_PLACES = (
	"agent.agent_name",
	"skills.*.name",
	"routines.*.title",
	"routines.*.trigger.type",
	"routines.*.trigger.cron",
	"routines.*.trigger.timezone",
	"routines.*.trigger.holiday_list",
	"routines.*.trigger.event_doctype",
	"routines.*.trigger.event",
	"routines.*.steps.*.step",
	"routines.*.steps.*.out",
	"routines.*.steps.*.label",
	"questions.*.default",
)
# S3 review F5: places where only text fits. A number or yes or no question that stands there as
# the WHOLE value would put a number or a boolean into a text field when an agent is made.
TEXT_ONLY_PLACES = (
	"agent.agent_name",
	"agent.description",
	"agent.instructions",
	"skills.*.name",
	"skills.*.description",
	"skills.*.body",
	"routines.*.title",
	"routines.*.trigger.cron",
	"routines.*.trigger.timezone",
	"routines.*.trigger.holiday_list",
	"routines.*.trigger.event_doctype",
	"routines.*.trigger.event",
	"routines.*.steps.*.label",
)
NOT_TEXT_QUESTION = (
	"The question {key} is a {kind} question, but it stands alone in {where}, where only text "
	"fits. Make it a text question, or put words around it."
)
# S3 review F9: at most this many app actions on a template's agent.
MAX_CONNECTOR_ACTIONS = 50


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
	"""``site.<slug>-<4 hex>``. No other template is read: the unique index on
	``template_id`` refuses a clash and ``save`` tries once more (F10). Only the shipped
	import writes ``aerele.`` (S5)."""
	slug = own_skills.slugify(template_name)[:MAX_ID_SLUG].strip("-") or "template"
	return f"{origin}.{slug}-{id_suffix()}"


def id_suffix() -> str:
	return secrets.token_hex(ID_SUFFIX_BYTES)


def tidy(doc) -> None:
	"""The name and summary, tidied and capped."""
	doc.template_name = strip.label_text(str(doc.template_name or ""))
	if not doc.template_name:
		frappe.throw(_("Give the template a name."))
	if len(doc.template_name) > MAX_NAME:
		frappe.throw(_("The name can be at most {0} characters.").format(MAX_NAME))
	doc.summary = strip.label_text(str(doc.summary or ""))
	for value, label in ((doc.template_name, _("The name")), (doc.summary, _("The summary"))):
		if "<" in value or ">" in value:
			frappe.throw(_(NO_ANGLES).format(label))
	if len(doc.summary) > MAX_SUMMARY:
		frappe.throw(_("The summary can be at most {0} characters.").format(MAX_SUMMARY))


# --------------------------------------------------------------------------- #
# reads
# --------------------------------------------------------------------------- #
def not_found():
	frappe.throw(_(sharing.NOT_FOUND), frappe.PermissionError)


def owned_doc(name, user: str):
	"""The owner's row, locked, to change it (F8). Anyone else, and a missing row, get
	``NOT_FOUND``."""
	if not sharing.may_edit(name, user):
		not_found()
	return locked_doc(name)


def locked_doc(name: str):
	"""A write path: the row is locked until the transaction ends, then loaded, so a save
	never writes back a ``made_count`` (or anything) older than what is stored, and two saves
	of one template run one after the other."""
	lock_template(name)
	return frappe.get_doc(TEMPLATE, name)  # to change it, under the lock above


def lock_template(name: str) -> None:
	frappe.db.get_value(TEMPLATE, name, "name", for_update=True)


def lock_owner(user: str) -> None:
	"""F9: one person's new templates are counted and inserted one at a time (their User row
	is the lock), so two saves at once cannot both pass the per-owner cap."""
	frappe.db.get_value("User", user, "name", for_update=True)


def readable_row(name, user: str) -> frappe._dict:
	"""``sharing.ROW_FIELDS`` of a template ``user`` may read, else ``NOT_FOUND``."""
	row = sharing.template_row(name)
	if not sharing.row_allows(row, user):
		not_found()
	return row


def read_snapshot(name: str) -> dict:
	"""The stored portable form, after its checksum is checked (a mismatch, or text that is
	not a snapshot, is ``DAMAGED``). The caller has checked who may read it."""
	row = frappe.db.get_value(TEMPLATE, name, ["snapshot_json", "checksum"], as_dict=True)
	if not row:
		not_found()
	try:
		snapshot = json.loads(row.snapshot_json) if isinstance(row.snapshot_json, str) else row.snapshot_json
	except ValueError:
		snapshot = None
	if not isinstance(snapshot, dict) or not row.checksum or checksum(snapshot) != row.checksum:
		frappe.throw(_(DAMAGED))
	return snapshot


# Security review of S3 F2: how far a chain of templates and agents is followed; a longer one
# reads as another person's text (fail closed).
MAX_ORIGIN_HOPS = 25


def foreign_agents(agents, user: str) -> set[str]:
	"""The agents among ``agents`` owned by ``user`` whose text may be another person's: stamped
	with a template that is not ``user``'s own text (``foreign_templates``). A hand-built agent
	(no stamp) is not. Worked out live from the stored stamps every time (no stored mark), so an
	old row fails closed too.

	System context (``get_all``): the filters are the rule. The agent rows are the person's own
	(``owner``); the template rows are read by their stamp only."""
	names = [a for a in agents or () if isinstance(a, str) and a]
	if not names:
		return set()
	stamped = frappe.get_all(
		AGENT,
		filters={"name": ["in", names], "owner": user, "template_id": ["is", "set"]},
		fields=["name", "template_id"],
	)
	if not stamped:
		return set()
	foreign = foreign_templates({r.template_id for r in stamped}, user)
	return {r.name for r in stamped if r.template_id in foreign}


def foreign_templates(template_ids, user: str) -> set[str]:
	"""The ``template_id`` s among ``template_ids`` whose text is not ``user``'s own. A template
	is the person's own text only when it exists, ``user`` owns it, and the agent it was saved
	from (``source_agent``) still exists, is ``user``'s, and is hand-built or itself made from a
	template that is the person's own text, along the whole chain. Anything else (another
	owner, a deleted template or source agent, no source agent, a chain too long) is foreign:
	unknown origin fails closed. One read per hop for the whole set, never one per row.

	System context (``get_all``): the template and agent rows are read for their owner, source
	and stamp only; nothing of them is returned."""
	wanted = {t for t in template_ids or () if isinstance(t, str) and t}
	templates: dict[str, frappe._dict] = {}
	agents: dict[str, frappe._dict] = {}
	todo_t, todo_a = set(wanted), set()
	for _hop in range(MAX_ORIGIN_HOPS):
		if todo_t:
			for row in frappe.get_all(
				TEMPLATE,
				filters={"template_id": ["in", sorted(todo_t)]},
				fields=["template_id", "owner", "source_agent", "origin"],
			):
				templates[row.template_id] = row
			for tid in todo_t:
				templates.setdefault(tid, None)
			todo_a = {
				r.source_agent
				for r in templates.values()
				if r and r.owner == user and r.source_agent and r.source_agent not in agents
			}
			todo_t = set()
		if not todo_a:
			break
		for row in frappe.get_all(
			AGENT, filters={"agent_id": ["in", sorted(todo_a)]}, fields=["agent_id", "owner", "template_id"]
		):
			agents[row.agent_id] = row
		for aid in todo_a:
			agents.setdefault(aid, None)
		todo_t = {
			a.template_id for a in agents.values() if a and a.template_id and a.template_id not in templates
		}
		todo_a = set()
	# A chain that did not end within MAX_ORIGIN_HOPS leaves rows unread: they read as foreign.

	memo: dict[str, bool] = {}

	def own(tid: str, seen: frozenset) -> bool:
		if tid in memo:
			return memo[tid]
		if tid in seen:
			return True  # a loop adds nothing foreign; the rest of the chain decides
		row = templates.get(tid)
		# A shipped (Aerele) template is never a person's own text, whoever owns the row: only
		# a row stored as a Site template can be (an empty or unknown origin fails closed).
		ok = bool(row) and row.origin == ORIGIN_SITE and row.owner == user and bool(row.source_agent)
		if ok:
			source = agents.get(row.source_agent)
			ok = bool(source) and source.owner == user
			if ok and source.template_id:
				ok = source.template_id in templates and own(source.template_id, seen | {tid})
		memo[tid] = ok
		return ok

	return {t for t in wanted if not own(t, frozenset())}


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
	values: dict | None = None,
):
	"""Save the owner's live agent ``agent`` (with its routines ``routines``, names) as a
	template, Private; or save again into the owner's template ``name`` (version + 1).

	``fill(snapshot) -> snapshot`` is the builder's step that puts ``{{ask.key}}`` where a chosen
	value was (S2); ``questions`` the questions it made; ``values`` = ``{key: the value the person
	chose}`` (never stored), so ``fill_findings`` can refuse a fill that left a value or part of
	a name behind. A caller with a ``fill`` must pass ``values``. The snapshot is always built here
	from the stored rows; ``fill`` only edits it, and ``strip.clean`` runs after it."""
	if user != frappe.session.user:
		frappe.throw(_("Save a template as yourself."), frappe.PermissionError)
	_check_source(user, agent, routines)
	if name:
		doc = owned_doc(name, user)
		source = frappe.db.get_value(AGENT, agent, "agent_id") or ""
		if not source or (doc.source_agent or "") != source:
			frappe.throw(_(OTHER_SOURCE))
	else:
		lock_owner(user)
		if frappe.db.count(TEMPLATE, {"owner": user}) >= MAX_PER_OWNER:
			frappe.throw(
				_("You can have at most {0} templates. Delete one to make room.").format(MAX_PER_OWNER)
			)
		doc = frappe.new_doc(TEMPLATE)
	built = strip.build(agent, user, routines)
	snapshot = fill(built.snapshot) if fill else built.snapshot
	snapshot = strip.clean({**(snapshot or {}), "questions": list(questions or [])})
	doc.template_name, doc.summary = template_name, summary
	tidy(doc)
	check_snapshot(snapshot, doc.template_name, doc.summary)
	if fill:
		left = fill_findings(built.snapshot, snapshot, values or {})
		if left:
			frappe.throw(
				_("Fix the template before you save it ({0} to fix). First: {1}").format(
					len(left), escape_html(left[0]["message"])
				)
			)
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
		with plain_conflicts():
			doc.save(ignore_permissions=True)
		return doc
	return _insert(doc)


def _insert(doc):
	"""Insert a new template; on a clash of the random id (the unique index), once more with
	a new id (F10). A second clash is ``CHANGED``. Each try has its own savepoint, so a clash
	never spoils the transaction."""
	values = {
		k: v
		for k, v in doc.as_dict(no_default_fields=True).items()
		if k not in ("name", "template_id") and not k.startswith("__")
	}
	for attempt in range(2):
		if attempt:
			doc = frappe.new_doc(TEMPLATE)
			doc.update(values)
			doc.flags.from_template_store = True
		frappe.db.savepoint("template_insert")
		try:
			with plain_conflicts_but_unique():
				doc.insert(ignore_permissions=True)
			return doc
		except frappe.UniqueValidationError:
			frappe.db.rollback(save_point="template_insert")
			_drop_framework_message()
	frappe.throw(_(CHANGED))


_CONFLICTS = (frappe.TimestampMismatchError, frappe.DuplicateEntryError, frappe.UniqueValidationError)


@contextmanager
def plain_conflicts(kinds=_CONFLICTS):
	"""Turn the framework's save conflicts (a stale copy, a duplicate) into ``CHANGED``."""
	try:
		yield
	except kinds:
		_drop_framework_message()
		frappe.throw(_(CHANGED))


def plain_conflicts_but_unique():
	"""``plain_conflicts`` that lets the unique index clash through, for ``_insert`` to retry."""
	return plain_conflicts((frappe.TimestampMismatchError, frappe.DuplicateEntryError))


def _drop_framework_message() -> None:
	# The framework put its own words on the message log before it raised; the person gets ours.
	from frappe.utils.messages import clear_last_message

	clear_last_message()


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


def check_snapshot(snapshot: dict, template_name: str = "", summary: str = "", private_names=None) -> None:
	"""Refuse a snapshot that breaks a cap, a shape or a placeholder rule, or that has any
	finding (strict). ``snapshot`` has passed ``strip.clean``. ``private_names``: the real names
	of the site for the portable check (None = read them from the site; the shipped import
	passes ``[]``, as Aerele's text holds no name of the site it lands on)."""
	size = len(strip.canonical(snapshot).encode())
	if size > MAX_SNAPSHOT_BYTES:
		frappe.throw(
			_("This template is too big: at most {0} KB, now {1} KB.").format(
				MAX_SNAPSHOT_BYTES // 1024, -(-size // 1024)
			)
		)
	check_numbers(snapshot)
	check_hidden(snapshot)
	_check_agent(snapshot.get("agent") or {})
	_check_skills(snapshot.get("skills") or [])
	_check_questions(snapshot.get("questions") or [])
	_check_slots(snapshot)
	_check_placeholders(snapshot)
	_check_question_places(snapshot)
	_check_text_slots(snapshot)
	_check_routines(snapshot.get("routines") or [], snapshot.get("questions") or [])
	found = findings(snapshot, template_name, summary, private_names)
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
	# F4: the values the portable check skips must be the shapes it skips them for.
	for key in ("avatar_shape", "avatar_color"):
		if agent.get(key) not in (None, "") and not strip.shape_ok(("agent", key), agent[key]):
			frappe.throw(_("The agent's look must be a shape and a hex color."))
	for key, place in (("apps", ("agent", "apps", "*")), ("tools", ("agent", "tools", "*"))):
		values = agent.get(key)
		if values is not None and (
			not isinstance(values, list) or not all(strip.shape_ok(place, v) for v in values)
		):
			frappe.throw(_("The agent's {0} must be a list of plain keys.").format(key))
	_check_carried(agent)
	actions = agent.get("connector_actions")
	if actions is not None and (not isinstance(actions, list) or len(actions) > MAX_CONNECTOR_ACTIONS):
		frappe.throw(_("A template can hold at most {0} app actions.").format(MAX_CONNECTOR_ACTIONS))
	for row in actions or []:
		if not (
			strip.shape_ok(("agent", "connector_actions", "*", "app"), row.get("app"))
			and strip.shape_ok(("agent", "connector_actions", "*", "action"), row.get("action"))
		):
			frappe.throw(_("Each app action must name an app key and an action."))


def _check_carried(agent: dict) -> None:
	"""The stacks, the teammate slots and "can be asked" a template carries (template carry)."""
	stacks = agent.get("stacks")
	if stacks is not None:
		if not isinstance(stacks, list) or len(stacks) > strip.MAX_STACKS:
			frappe.throw(_("A template can carry at most {0} stacks.").format(strip.MAX_STACKS))
		ids = [s.get("id") for s in stacks if isinstance(s, dict)]
		if len(ids) != len(stacks) or len(set(ids)) != len(ids):
			frappe.throw(_("Each stack of a template needs its own id and a version."))
		for item in stacks:
			if not (
				strip.shape_ok(("agent", "stacks", "*", "id"), item.get("id"))
				and strip.shape_ok(("agent", "stacks", "*", "version"), item.get("version"))
			):
				frappe.throw(_("Each stack of a template needs its own id and a version."))
	slots = agent.get("teammates")
	if slots is not None:
		if not isinstance(slots, list) or len(slots) > strip.MAX_SLOTS:
			frappe.throw(_("A template can have at most {0} teammate slots.").format(strip.MAX_SLOTS))
		keys = [s.get("slot") for s in slots if isinstance(s, dict)]
		if len(keys) != len(slots) or len(set(keys)) != len(keys):
			frappe.throw(_("Every teammate slot needs its own key."))
		for item in slots:
			role = item.get("role")
			if (
				not strip.shape_ok(("agent", "teammates", "*", "slot"), item.get("slot"))
				or item["slot"] == strip.SLOT_SELF
				or not isinstance(role, str)
				or not role.strip()
				or len(role) > strip.MAX_ROLE
				or not isinstance(item.get("team"), bool)
			):
				frappe.throw(_("Every teammate slot needs a key, a role and a team flag."))
			_check_label(role, _("A teammate role"))
	if agent.get("can_be_asked") not in (None, 0, 1):
		frappe.throw(_("Can be asked is yes or no."))


def _check_slots(snapshot: dict) -> None:
	"""Slots count toward the question cap, every agent step names a slot (never a row name), and
	a slot is used: an ask step needs a teammate slot, ``self`` fits a task step only."""
	agent = snapshot.get("agent") or {}
	slots = {s["slot"]: s for s in agent.get("teammates") or []}
	if len(snapshot.get("questions") or []) + len(slots) > MAX_QUESTIONS:
		frappe.throw(_("Questions and teammate slots together can be at most {0}.").format(MAX_QUESTIONS))
	used = set()
	for routine in snapshot.get("routines") or []:
		for step in routine.get("steps") or []:
			if step.get("step") not in strip.AGENT_STEPS:
				continue
			found = strip.SLOT_REF_RE.match((step.get("params") or {}).get("agent") or "")
			key = found.group(1) if found else None
			ok = key in slots or (key == strip.SLOT_SELF and step["step"] == "agent.task")
			if not ok or (step["step"] == "agent.ask" and not slots[key]["team"]):
				frappe.throw(
					_("An agent step must name a teammate slot of the template (slot:key), never an agent.")
				)
			used.add(key)
	unused = [k for k, s in slots.items() if not s["team"] and k not in used]
	if unused:
		frappe.throw(_("A teammate slot is not used by any step or teammate list."))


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
		if not strip.shape_ok(("questions", "*", "key"), key) or key in seen:
			frappe.throw(_("Every question needs its own key, in lowercase letters, digits and _."))
		seen.add(key)
		text = q.get("text")
		if not isinstance(text, str) or not text.strip() or len(text) > MAX_QUESTION_TEXT:
			frappe.throw(
				_("Each question needs its words, at most {0} characters.").format(MAX_QUESTION_TEXT)
			)
		_check_label(text, _("A question's words"))
		if q.get("type") not in QUESTION_TYPES:
			frappe.throw(_("A question is a number, text, choice, yes or no, or a record."))
		choices = q.get("choices")
		if choices is not None and (
			not isinstance(choices, list)
			or len(choices) > MAX_CHOICES
			or any(not isinstance(c, str) or not c.strip() or len(c) > MAX_CHOICE_TEXT for c in choices)
		):
			frappe.throw(_("A question can offer at most {0} short choices.").format(MAX_CHOICES))
		if q["type"] == "choice" and not choices:
			frappe.throw(_("A choice question needs its choices."))
		if q["type"] != "choice" and choices not in (None, []):
			# H1: choices are shown only for a choice question; elsewhere they would be stored unseen.
			frappe.throw(_("Only a choice question has choices."))
		for choice in choices or []:
			_check_label(choice, _("A choice"))
		if q["type"] == "link" and not strip.shape_ok(("questions", "*", "doctype"), q.get("doctype")):
			frappe.throw(_("A record question needs a record type that exists on this site."))
		if q["type"] != "link" and q.get("doctype") not in (None, ""):
			frappe.throw(_("Only a record question has a record type."))
		_check_answer_shapes(q)
		_check_setting_flag(q)
		used_in = q.get("used_in")
		if used_in is not None and (
			not isinstance(used_in, list)
			or len(used_in) > strip.MAX_USED_IN
			or not all(strip.shape_ok(("questions", "*", "used_in", "*"), u) for u in used_in)
		):
			frappe.throw(_("A question says where it is used as a short list of places."))


def _check_setting_flag(q: dict) -> None:
	"""A question with ``setting: true`` is not baked into the routines: its answer is kept as a
	setting of the new agent that routines read at run time (``{{settings.key}}``, step library
	1f). It needs a default (a record question has none), as a setting does."""
	flag = q.get("setting")
	if flag is None or flag is False:
		return
	if flag is not True:
		frappe.throw(_("A question's setting flag is yes or no."))
	if q["type"] != "link" and q.get("default") in (None, ""):
		frappe.throw(_("A question that becomes a setting needs a default."))


def setting_questions(questions: list) -> list[dict]:
	"""The questions of a template that become settings of the made agent, as the declarations
	``agent_settings`` stores."""
	out = []
	for q in questions or []:
		if q.get("setting") is not True:
			continue
		spec = {"key": q["key"], "label": q.get("text"), "type": q.get("type")}
		for key in ("default", "choices", "doctype", "min", "max"):
			if q.get(key) not in (None, ""):
				spec[key] = q[key]
		out.append(spec)
	return out


def _check_label(value: str, label: str) -> None:
	"""M4: a label is stored as written only when it is already plain: no hidden or format
	character, no line break, no < or >. Refused, never changed here (a change would make the
	stored snapshot differ from the one the card sealed)."""
	if strip.label_text(value) != value:
		frappe.throw(_(PLAIN_WORDS).format(label))
	if "<" in value or ">" in value:
		frappe.throw(_(NO_ANGLES).format(label))


def check_hidden(snapshot: dict) -> None:
	"""F3: no hidden character in any text of the template (every string and every dict key):
	no control, format, surrogate, private-use or unassigned character, and no line break in a
	one-line place. Refused, never changed: a change would break the checksum and the seal."""
	for where, value in strip.leaves(snapshot):
		if isinstance(value, str) and hidden_in(value, one_line=_one_line_place(where)):
			frappe.throw(_(HIDDEN_TEXT).format(escape_html(where)))


def hidden_in(text: str, *, one_line: bool = False) -> bool:
	"""Whether ``text`` holds a character a person cannot see (``HIDDEN_CATEGORIES``); a line
	break, tab or carriage return counts too when ``one_line``."""
	for ch in text:
		if ch in ALLOWED_CONTROLS:
			if one_line:
				return True
			continue
		if unicodedata.category(ch) in HIDDEN_CATEGORIES:
			return True
	return False


def _one_line_place(where: str) -> bool:
	return any(place_is(where, p) for p in ONE_LINE_PLACES)


def place_is(where: str, pattern: str) -> bool:
	"""Whether the dotted place ``where`` is ``pattern``, one segment per ``*`` (a ``*`` never
	crosses a dot, so ``routines.*.title`` is not a step setting called title)."""
	parts, wanted = where.split("."), pattern.split(".")
	return len(parts) == len(wanted) and all(
		fnmatch.fnmatchcase(a, b) for a, b in zip(parts, wanted, strict=True)
	)


def _check_text_slots(snapshot: dict) -> None:
	"""F5: a number or yes or no question never stands alone where only text fits."""
	kinds = {q.get("key"): q.get("type") for q in snapshot.get("questions") or []}
	asks = strip.ask_places(strip.texts_of(snapshot))
	for key, places in asks.items():
		kind = kinds.get(key)
		if kind not in ("number", "yesno"):
			continue
		for where, whole in places:
			if whole and any(place_is(where, p) for p in TEXT_ONLY_PLACES):
				frappe.throw(
					_(NOT_TEXT_QUESTION).format(
						key=escape_html(key),
						kind=_("number") if kind == "number" else _("yes or no"),
						where=escape_html(where),
					)
				)


def check_numbers(snapshot: dict) -> None:
	"""Every number is finite and below ``strip.MAX_NUMBER`` (NaN, infinity and a huge number
	cannot be read by the portable check, and NaN is not JSON)."""
	for _where, value in strip.leaves(snapshot):
		if isinstance(value, str):
			continue
		if (isinstance(value, float) and not math.isfinite(value)) or abs(value) >= strip.MAX_NUMBER:
			frappe.throw(_("A number in the template is too big, or not a number."))


def _check_question_places(snapshot: dict) -> None:
	"""H3: a question whose ``{{ask.key}}`` stands where a record of this site goes (from the
	snapshot itself, never ``used_in``) has no default."""
	records = strip.record_places(snapshot)
	if not records:
		return
	asks = strip.ask_places(strip.texts_of(snapshot))
	for q in snapshot.get("questions") or []:
		if q.get("default") in (None, ""):
			continue
		if any(strip.under(where, records) for where, _whole in asks.get(q.get("key"), [])):
			frappe.throw(_(RECORD_DEFAULT).format(escape_html(q.get("key"))))


def fill_findings(before: dict, after: dict, values: dict, private_names=None) -> list[dict]:
	"""What a fill left behind (S2), as ``{rule: "FILL", key, where, message}``:

	- H2: a real name of the site in the stored text (``before``) that a question's value covers
	  only in part ("Jane" of "Jane Doe"): the rest of the name would stay in the template.
	- M2: a question's value still standing anywhere in the filled snapshot (``after``, not its
	  questions): every string and dict key, casefold and NFKC, as a substring (a number as a
	  whole number, "5,000" and "5000.00" too, never in a cron or a date), outside every ``{{...}}``;
	  and every number leaf equal to a number value, except the switches, the format and the run
	  caps (``NOT_A_VALUE``).

	Each message names the question and the dotted place, never the value."""
	values = {k: v for k, v in (values or {}).items() if not isinstance(v, bool) and v not in (None, "")}
	if not values:
		return []
	found: list[dict] = []
	texts = {k: strip.fold(v) for k, v in values.items() if isinstance(v, str)}
	if texts:
		if private_names is None:
			from jarvis.agents.stacks import env

			private_names = env.site_names()
		pattern = strip.names_pattern(private_names)
		for where, text in strip.texts_of(before):
			for name in strip.name_hits(text, pattern):
				folded = strip.fold(name)
				if any(folded in v for v in texts.values()):
					continue  # a value holds the whole name: it became the question
				part = next((k for k, v in texts.items() if _word_in(v, folded)), None)
				if part:
					found.append(_fill_finding(PART_OF_NAME, part, where))
	body = {k: v for k, v in after.items() if k != "questions"}
	for where, leaf in strip.leaves(body):
		for key, value in values.items():
			if _stands(value, leaf, where):
				found.append(_fill_finding(STILL_STANDS, key, where))
	seen, out = set(), []
	for f in found:
		if (f["message"], f["where"]) not in seen:
			seen.add((f["message"], f["where"]))
			out.append(f)
	return out


def _fill_finding(words: str, key: str, where: str) -> dict:
	return {
		"rule": FILL_RULE,
		"key": key,
		"where": where,
		"words": words,
		"message": words.format(key=key, where=where),
	}


def _word_in(part: str, text: str) -> bool:
	return bool(re.search(r"(?<!\w)" + re.escape(part) + r"(?!\w)", text))


def _stands(value, leaf, where: str) -> bool:
	"""Whether the question's ``value`` still stands in one leaf of the filled snapshot."""
	last = where.rsplit(".", 1)[-1]
	if not isinstance(leaf, str):
		if any(fnmatch.fnmatchcase(last, p) for p in NOT_A_VALUE):
			return False
		if isinstance(value, str):
			return strip.fold(value) in _shown_number(leaf)
		return leaf == value
	text = strip.fold(strip.blank_placeholders(leaf))
	if isinstance(value, str):
		return strip.fold(value) in text
	if last == "cron" or strip._DATE_RE.match(leaf.strip()):
		# A schedule ("0 9 * * 1-5") and a date ("2026-12-07") are made of small numbers that are
		# no value a person chose for a number question.
		return False
	try:
		if isinstance(value, int):
			needle = str(abs(value))
		else:
			needle = str(int(abs(value))) if value.is_integer() else repr(abs(value))
	except (OverflowError, ValueError):
		return False
	# "5,000" and "1,00,000" are read as whole numbers; a number is a whole token, so a colour
	# like "#2f80ed" never holds 80.
	text = re.sub(r"(?<=\d)[,_](?=\d{2,3}(?!\d))", "", text)
	return bool(re.search(r"(?<![\w.])" + re.escape(needle) + r"(?:\.0+)?(?![\w]|\.\d)", text))


def _shown_number(value) -> str:
	try:
		return str(int(value)) if float(value).is_integer() else str(value)
	except (OverflowError, ValueError):
		return str(value)


def _check_answer_shapes(q: dict) -> None:
	"""F4: ``default``, ``min`` and ``max`` have the question's type. A record question has
	no default: a default there would be a record name of this site."""
	kind, default = q["type"], q.get("default")

	def number(value) -> bool:
		return value is None or (isinstance(value, int | float) and not isinstance(value, bool))

	if not (number(q.get("min")) and number(q.get("max"))) or (
		kind != "number" and (q.get("min") is not None or q.get("max") is not None)
	):
		frappe.throw(_("Only a number question has a lowest and a highest value."))
	ok = {
		"number": number(default),
		"text": default is None or (isinstance(default, str) and len(default) <= MAX_QUESTION_TEXT),
		"yesno": default is None or isinstance(default, bool),
		"choice": default is None or default in (q.get("choices") or []),
		"link": default in (None, ""),
	}[kind]
	if not ok:
		frappe.throw(_("A question's default must be an answer of its own type."))


def _check_placeholders(snapshot: dict) -> None:
	"""Every ``{{ask.key}}`` has its question, and every question is used. A question that is a
	setting is used by ``{{settings.key}}`` (never ``{{ask.key}}``: its answer is not baked in)."""
	body = {k: v for k, v in snapshot.items() if k != "questions"}
	text = json.dumps(body, ensure_ascii=False)
	used = set(strip.ASK_RE.findall(text))
	settings = {q["key"] for q in setting_questions(snapshot.get("questions") or [])}
	used_settings = {m for m in _SETTING_RE.findall(text) if m in settings}
	baked = sorted(used & settings)
	if baked:
		frappe.throw(
			_("The question {0} is a setting: use {1} where it is read.").format(
				escape_html(baked[0]), escape_html("{{settings." + baked[0] + "}}")
			)
		)
	used |= used_settings
	keys = {q.get("key") for q in snapshot.get("questions") or []}
	missing = sorted(used - keys)
	if missing:
		frappe.throw(
			_("The template asks {0}, but has no such question.").format(
				escape_html("{{ask." + missing[0] + "}}")
			)
		)
	unused = sorted(keys - used)
	if unused:
		frappe.throw(_("The question {0} is not used in the template.").format(escape_html(unused[0])))


_SETTING_RE = re.compile(r"\{\{\s*settings\.([A-Za-z0-9_]+)\s*\}\}")


def _check_routines(routines: list, questions: list) -> None:
	"""Each routine's key, start and steps, checked as a saved routine would be, with each
	question's default (or a sample) in place of its ``{{ask.key}}``."""
	from jarvis.agents.stacks import env
	from jarvis.agents.steps import placeholders

	if len(routines) > MAX_ROUTINES:
		frappe.throw(_("A template can hold at most {0} routines.").format(MAX_ROUTINES))
	samples = {q["key"]: _sample(q) for q in questions}
	keys = set()
	for routine in routines:
		title = routine.get("title")
		if not isinstance(title, str) or not title.strip() or len(title) > MAX_NAME:
			frappe.throw(_("Every routine needs a title of at most {0} characters.").format(MAX_NAME))
		key = routine.get("key")
		if not strip.shape_ok(("routines", "*", "key"), key) or key in keys:
			frappe.throw(_("Every routine needs its own key, r1 to r5."))
		keys.add(key)
		_check_trigger(routine.get("trigger") or {}, escape_html(title))
		steps = routine.get("steps") or []
		for answers in _answer_sets(steps, questions, samples):
			env.check_playbook_steps(
				placeholders.fill_ask(steps, answers), [q["key"] for q in setting_questions(questions)]
			)


def _check_trigger(trigger: dict, title: str) -> None:
	"""F4: the start kind, and the time zone, event and record type when set."""
	if trigger.get("type") not in strip.TRIGGER_KINDS:
		frappe.throw(_("{0} must start by hand, on a schedule or on a record change.").format(title))
	for key, words in (
		("timezone", _("{0} has a time zone that does not exist.")),
		("event", _("{0} starts on an event that does not exist.")),
		("event_doctype", _("{0} watches a record type that does not exist on this site.")),
	):
		value = trigger.get(key)
		if value not in (None, "") and not strip.shape_ok(("routines", "*", "trigger", key), value):
			frappe.throw(words.format(title))


# ``{{today-{{ask.days}}}}``: the person's answer becomes the day count of a date.
_NESTED_DATE_RE = re.compile(r"\{\{\s*today\s*[+-]\s*\{\{\s*ask\.([A-Za-z0-9_]+)\s*\}\}")
MAX_DATE_DAYS = 3650
MAX_EXTREMES = 50


def _answer_sets(steps: list, questions: list, samples: dict):
	"""The answers a routine's steps are checked with: the sample of each question, and then, for
	a question that sits inside a date form, each answer the person may give (a number question's
	min and max, or 0 and 3650 when not set; every choice), one question at a time."""
	yield samples
	nested = set(_NESTED_DATE_RE.findall(json.dumps(steps, ensure_ascii=False)))
	for question in questions:
		if question.get("key") in nested:
			for value in _extremes(question):
				yield {**samples, question["key"]: value}


def _extremes(question: dict) -> list:
	if question.get("type") == "choice":
		return [c for c in (question.get("choices") or []) if isinstance(c, str)][:MAX_EXTREMES]
	if question.get("type") == "number":
		low, high = question.get("min"), question.get("max")
		return [
			low if isinstance(low, int | float) and not isinstance(low, bool) else 0,
			high if isinstance(high, int | float) and not isinstance(high, bool) else MAX_DATE_DAYS,
		]
	return []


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
	"""Private, or Shared with ``access`` = ``[{principal_type, principal}]``. Owner only. Each
	principal is resolved to its stored name, and a new one must be a share target
	(``sharing.resolve_access``); the cap and the audience rule are checked by the controller."""
	doc = owned_doc(name, user)
	if visibility not in (sharing.PRIVATE, sharing.SHARED):
		frappe.throw(_("Choose Private or Shared."))
	rows = sharing.resolve_access(doc.get("access"), access)
	doc.visibility = visibility
	doc.set("access", [])
	for row in rows:
		doc.append("access", row)
	doc.flags.from_template_store = True
	with plain_conflicts():
		doc.save(ignore_permissions=True)
	return doc


def rename(user: str, name: str, template_name: str):
	"""The owner gives their template a new name (a shipped one is read only). The snapshot, the
	checksum and the version stay as they are: only the name changes, after the same tidy and the
	same portable check a save runs on it."""
	doc = owned_doc(name, user)
	if doc.origin != ORIGIN_SITE:
		not_found()
	doc.template_name = template_name
	tidy(doc)
	found = findings(read_snapshot(name), doc.template_name, doc.summary)
	if found:
		frappe.throw(
			_("Fix the name first ({0} to fix). First: {1}").format(
				len(found), escape_html(found[0]["message"])
			)
		)
	doc.flags.from_template_store = True
	with plain_conflicts():
		doc.save(ignore_permissions=True)
	return doc


def delete(user: str, name: str) -> None:
	"""Delete the owner's template for good (F7): no ``Deleted Document`` copy, and no
	``Version`` rows exist (``track_changes`` is off). Agents made from it are not touched."""
	doc = owned_doc(name, user)
	doc.flags.from_template_store = True
	doc.delete(ignore_permissions=True, delete_permanently=True)


def remove(user: str, name: str) -> None:
	"""A Jarvis admin (System Manager, Jarvis Admin, Administrator) takes any template down:
	its sharing goes with the row, and the row is deleted for good, as ``delete`` (F12;
	design OPEN 2, ASSUMED pick B). The owner is not told who did it; the Activity log keeps
	the admin's action. Anyone else gets ``REMOVE_REFUSED`` before the name is looked at."""
	if not has_jarvis_admin_access(user):
		frappe.throw(_(REMOVE_REFUSED), frappe.PermissionError)
	if not sharing.template_row(name):
		not_found()
	doc = locked_doc(name)
	doc.flags.from_template_store = True
	doc.flags.template_admin_removal = True
	doc.delete(ignore_permissions=True, delete_permanently=True)


def can_export(user: str) -> bool:
	"""The role half of ``may_export``, for the ``may_export`` flag on a TemplateCard."""
	return EXPORT_ROLE in frappe.get_roles(user)


def may_export(name, user: str) -> frappe._dict:
	"""The template's row when ``user`` may export it: they can read it (else ``NOT_FOUND``)
	and hold ``EXPORT_ROLE``. One function to change the rule."""
	row = readable_row(name, user)
	if not can_export(user):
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
		"snapshot": read_snapshot(name),
	}
