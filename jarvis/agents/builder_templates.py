"""Save an agent as a site template from the builder chat (TPL-2 slice S2; design
plans/2026-12-07-templates-via-builder-design.md section 3).

No new tool: ``propose_agent`` and ``save_agent`` take one more argument, ``template``, an
object. This module is its ``save`` mode:

    template = {"save": true, "name", "summary", "routines": [id], "again": <template>,
                "questions": [{key, text, value, type, choices, doctype, min, max}]}

1. ``propose_agent(agent=<id>, template={"save": true})`` builds the template from the STORED
   agent and routines (``strip.build`` after the owner, live and tried checks of
   ``store._check_source``, never model text) and answers what is left out
   (``stripped``), the values the person chose (``candidates``) and every ``problem``.
2. The model makes at most 5 candidates into ``questions``: it names the VALUE, the server
   puts ``{{ask.<key>}}`` at every place the value stands (``FILL_*``), and says where
   (``used_in``). A value that stands nowhere is a problem.
3. ``save_agent(agent=<id>, template={...})`` parks ONE card of kind ``template``. The sealed
   call is the full call, with ``seal``: a hash of the snapshot, the left-out lines, the name,
   the summary and the version the card shows. Confirm builds it all again from the stored
   rows and refuses when the seal differs (``CHANGED_SINCE_CARD``); then it saves through
   ``store.save`` (every store check again, as the person), never around it.

What the model gives (``name``, ``summary``, ``questions``) is untrusted: only the keys read
here are kept, every value passes ``strip.clean`` and the store checks, and every text passes
the strict portable check (L6). Every refusal on this path names the next call, because the
model often never loads the builder guide.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re

import frappe
from frappe import _
from frappe.utils import cint
from frappe.utils.messages import clear_last_message

from jarvis.agents import access, api_agents
from jarvis.agents.site_templates import sharing, store, strip
from jarvis.agents.site_templates.api import RESIDUAL
from jarvis.exceptions import PermissionDeniedError

ROUTINE = "Jarvis Routine"
TEMPLATE = sharing.TEMPLATE
# The keys of ``template`` in save mode. Any other key is dropped, never sealed.
SAVE_KEYS = ("save", "name", "summary", "routines", "questions", "again", "seal")
# The keys of one question the model may give. ``default`` and ``used_in`` are the server's.
QUESTION_IN_KEYS = ("key", "text", "type", "value", "choices", "doctype", "min", "max")
# ASSUMED (design 3b leaves it open): with no ``routines``, every routine the person owns on the
# agent goes in, oldest first. ``routines`` names the ones to keep (ids or exact titles).
DEFAULT_ROUTINES = "all_own"
# ASSUMED (design 3b leaves it open): a save again names the template with ``again`` (its
# ``template_id`` or row name). Without it a new template is made; the answer lists the person's
# templates from this agent (``saved_before``) so the model can offer a new version.
AGAIN_KEY = "again"
# Where a question's value may stand (design 3c: the ASK and PROBLEM rows, the brief and the
# skills; the step texts the portable check reads). An allow-list: nothing else is touched.
FILL_AGENT_TEXT = ("instructions", "description")
FILL_AGENT_VALUE = ("money_cap",)
FILL_SKILL_TEXT = ("body", "description")
FILL_TRIGGER_VALUE = ("cron", "holiday_list")
FILL_TRIGGER_TEXT = ("event_condition",)
FILL_PARAM_VALUE = ("limit", "settings", "filters", "to", "name", "defaults")
FILL_PARAM_TEXT = ("prompt", "template")
MAX_PROBLEMS = 20
QUESTION_TYPES = strip.QUESTION_TYPES

# The words of this path. Each refusal says the next call.
LIST_AGENTS = " propose_agent with no details lists your agents."
AGAIN_CALL = 'propose_agent(agent={agent}, template={{"save": true}})'
NEEDS_AGENT = 'template={"save": true} needs agent: the id of the person\'s live agent.' + LIST_AGENTS
NOT_AN_OBJECT = (
	'template must be an object, like {"save": true}. Call propose_agent(agent=ID, template={"save": true}).'
)
USE_LATER = (
	"Making an agent from a template is not ready yet. Build the agent with propose_agent and "
	"save_agent instead."
)
NOT_SAVE = (
	'On propose_agent and save_agent, template is {"save": true, ...}: it saves the agent as a '
	"template. A starter routine (a template key) goes on propose_routine."
)
ONLY_TEMPLATE = (
	"Save as template takes only agent and template. Change the agent first with save_agent(agent={agent}, ...), "
	"then call " + AGAIN_CALL + " again."
)
NOT_LIVE = store.NOT_LIVE + " When its test passes, save_agent(agent={agent}, live=true) takes it live."
NOT_TRIED = store.NOT_TRIED + " Call try_routine(routine={routine}), or leave it out of template.routines."
ROUTINE_MISSING = (
	"The routine {ref} was not found on this agent. " + AGAIN_CALL + " lists the agent's routines."
)
TOO_MANY_ROUTINES = (
	"This agent has {count} routines; a template holds at most {cap}. Give template.routines: the ids "
	"or titles of at most {cap} of them (propose_agent with no details lists them as my_routines)."
)
AGAIN_MISSING = sharing.NOT_FOUND + " " + AGAIN_CALL + " lists your templates from this agent (saved_before)."
TOO_MANY_TEMPLATES = (
	"You have {cap} templates, the most you can have. Delete one on the Agents page, or save a new "
	"version of one with template.again."
)
NOT_IN_AGENT = (
	"The question {key}: the value {value} is not in the agent. Use a value from candidates, or "
	"leave the question out."
)
CANNOT_YET = "This agent cannot be saved as a template yet ({count} to fix): {problems}"
FIX_THEN = (
	" Fix them with the person: a value they chose goes in template.questions as {{key, text, value}}; "
	"a name, address or number in the brief or a skill is changed with save_agent(agent={agent}, ...) "
	"first. Then call propose_agent(agent={agent}, template={{...}}) again."
)
CHANGED_SINCE_CARD = (
	"This agent or its routines changed after the card. Nothing was saved. Call propose_agent(agent={agent}, "
	"template={{...}}) again, then save_agent for a new card."
)
NOT_CARDED = (
	"Saving a template always asks you first. Call save_agent(agent={agent}, template={{...}}) for the card."
)
STORE_REFUSED = " Nothing was saved. Call propose_agent(agent={agent}, template={{...}}) again."
PROPOSED = (
	"Nothing is saved. Show the person what is left out and the questions, then call "
	"save_agent(agent={agent}, template=...) with the same template: the person confirms on a card."
)
ASK_CANDIDATES = (
	" Make at most 5 candidates the person chose into template.questions as {key, text, value, type}; "
	"the server puts each in its place (used_in)."
)
SHARE_NOTE = "Only you see it. Share it on the Agents page."
SHARED_NOTE = "It is shared with {count} people or roles. They see this new version."
SAVED = "Saved as a template. Only the person sees it until they share it on the Agents page."
SAVED_AGAIN = "Saved as version {version} of the template. Anyone it is shared with sees this version."
# A finding's kind, from the portable check's own sentence (``strip.portable_findings``).
_SECRET_RE = re.compile(r"^This looks like a password, key or token")
_HOLDS_RE = re.compile(r"^This holds (.+?)\. ")
_NAMES_RE = re.compile(r"^This names (.+), a real name on this site\.")
# The record types the site names come from (``stacks.env``), in plain words.
NAME_KINDS = {
	"Company": "a company",
	"Customer": "a customer",
	"Supplier": "a supplier",
	"Employee": "a person",
}


# --------------------------------------------------------------------------- #
# the tool paths (called by ``builder``)
# --------------------------------------------------------------------------- #
def wanted(spec: dict) -> bool:
	"""Whether a ``propose_agent`` / ``save_agent`` call is in template mode."""
	return spec.get("template") is not None


def propose(user: str, spec: dict) -> dict:
	"""The answer of ``propose_agent(agent=..., template={"save": true, ...})``. Never writes."""
	try:
		plan = Plan.build(user, spec)
	except (frappe.ValidationError, frappe.PermissionError) as e:
		clear_last_message()
		return {"valid": False, "problems": [_plain(e)], "note": _("Nothing is saved.")}
	out = {
		"valid": not plan.problems,
		"problems": plan.problems,
		"agent": plan.agent,
		"agent_name": plan.agent_name,
		"template": {
			"name": plan.name,
			"summary": plan.summary,
			"version": plan.version,
			AGAIN_KEY: plan.again or None,
		},
		"routines": plan.routine_lines(),
		"candidates": plan.open_candidates(),
		"questions": plan.questions,
		"stripped": plan.built.stripped,
		"residual": _(RESIDUAL),
	}
	if not plan.again:
		out["saved_before"] = plan.saved_before()
	if plan.problems:
		note = _("Nothing is saved.") + _(FIX_THEN).format(agent=plan.agent)
	else:
		note = _(PROPOSED).format(agent=plan.agent)
	if not plan.questions and out["candidates"]:
		note += _(ASK_CANDIDATES)
	out["note"] = note
	return out


def precheck(user: str, spec: dict) -> dict:
	"""The sealed call of a ``save_agent`` in template mode, or a refusal that lists each
	problem and the next call. Run again on the sealed call it gives the same call."""
	plan = Plan.build(user, spec)
	plan.refuse_problems()
	return plan.call()


def card(user: str, call: dict) -> dict:
	"""The confirm card (kind ``template``) of a sealed call, built again from the stored rows."""
	plan = Plan.build(user, call)
	plan.refuse_problems()
	shared = plan.shared_with()
	return {
		"kind": "template",
		# Never the key ``draft`` (see ``builder._agent_card``).
		"action": "update" if plan.again else "create",
		"agent": plan.agent,
		"agent_name": plan.agent_name,
		"name": plan.name,
		"current_name": plan.again_row.template_name if plan.again else "",
		"summary": plan.summary,
		"version": plan.version,
		"brief": bool((plan.snapshot.get("agent") or {}).get("instructions")),
		"skills": [s.get("name") for s in plan.snapshot.get("skills") or []],
		"routines": plan.routine_lines(),
		"questions": [
			{
				"key": q["key"],
				"text": q["text"],
				# A record question keeps no default: the new owner picks their own.
				"now": "" if q["type"] == "link" else _shown_value(q.get("value")),
				"where": plan.used_words(q),
			}
			for q in plan.questions
		],
		"stripped": list(plan.built.stripped),
		"residual": _(RESIDUAL),
		"shared_with": shared,
		"sharing": _(SHARED_NOTE).format(count=shared) if shared else _(SHARE_NOTE),
	}


def save(user: str, spec: dict) -> dict:
	"""Confirm of the sealed call: build everything again, refuse when it differs from the card,
	then save through ``store.save``."""
	from jarvis.agents import builder

	tpl = _template_of(spec)
	agent = _agent_ref(spec)
	if not isinstance(tpl.get("seal"), str) or not tpl["seal"]:
		# The gate seals every template card: without a seal this is no confirmed call.
		raise PermissionDeniedError(_(NOT_CARDED).format(agent=agent or "ID"))
	plan = Plan.build(user, spec)
	plan.refuse_problems()
	if plan.seal() != tpl["seal"]:
		frappe.throw(_(CHANGED_SINCE_CARD).format(agent=plan.agent))
	stored = plan.snapshot

	def fill(snapshot: dict) -> dict:
		# ``store.save`` builds the snapshot from the rows once more; it must be the card's.
		filled = plan.fill(snapshot)[0]
		if store.checksum(strip.clean({**filled, "questions": plan.stored_questions()})) != store.checksum(
			stored
		):
			frappe.throw(_(CHANGED_SINCE_CARD).format(agent=plan.agent))
		return filled

	try:
		with builder.write_scope():
			doc = store.save(
				user,
				plan.agent,
				template_name=plan.name,
				summary=plan.summary,
				routines=plan.routines,
				questions=plan.stored_questions(),
				fill=fill,
				name=plan.again or None,
			)
	except (frappe.ValidationError, frappe.PermissionError) as e:
		message = _plain(e)
		clear_last_message()
		if "propose_agent(" not in message:
			message += _(STORE_REFUSED).format(agent=plan.agent)
		raise type(e)(message) from e
	return {
		"doctype": TEMPLATE,
		"name": doc.name,
		"template": doc.name,
		"template_id": doc.template_id,
		"template_name": doc.template_name,
		"version": cint(doc.version),
		"created": not plan.again,
		# The receipt names the agent it came from and opens it (the Templates list is S4).
		"agent": plan.agent,
		"agent_name": plan.agent_name,
		"spa_route": builder.spa_route(plan.agent),
		"note": _(SAVED_AGAIN).format(version=cint(doc.version)) if plan.again else _(SAVED),
	}


def describe(args: dict) -> str:
	"""The summary line of a parked template save. Only the owner learns names from ids; an
	old client that does not know the card kind shows this line."""
	from jarvis.agents import builder

	tpl = args.get("template") if isinstance(args.get("template"), dict) else {}
	target = args.get("agent") if isinstance(args.get("agent"), str) else ""
	user = frappe.session.user
	mine = bool(target) and access.may_edit(target, user)
	agent_name = frappe.db.get_value(api_agents.DOCTYPE, target, "agent_name") if mine else None
	agent = builder._shown(agent_name or target, builder.MAX_NAME)
	name = builder._shown(tpl.get("name"), store.MAX_NAME)
	again = tpl.get(AGAIN_KEY) if isinstance(tpl.get(AGAIN_KEY), str) else ""
	if again:
		row = _own_template(again, user)
		current = builder._shown((row and row.template_name) or name, store.MAX_NAME)
		version = cint(row.version) + 1 if row else 0
		line = f"Save a new version of the template {current}"
		if version:
			line += f" (version {version})"
		return f"{line} from agent {agent}".strip()
	return f"Save agent {agent} as the template {name}, private".strip()


# --------------------------------------------------------------------------- #
# the plan: everything the answer, the card and the save show, from the stored rows
# --------------------------------------------------------------------------- #
class Plan:
	"""One template save, built from the stored agent and routines and the model's call."""

	def __init__(self):
		self.problems: list[str] = []
		self.questions: list[dict] = []
		self.again = ""
		self.again_row = None

	@classmethod
	def build(cls, user: str, spec: dict) -> Plan:
		plan = cls()
		plan.user = user
		tpl = _template_of(spec)
		plan.agent = _check_agent(user, spec)
		row = frappe.db.get_value(
			api_agents.DOCTYPE, plan.agent, ["agent_name", "agent_id", "description"], as_dict=True
		)
		plan.agent_name, plan.agent_id = row.agent_name, row.agent_id
		plan._pick_routines(tpl.get("routines"))
		plan._pick_again(tpl.get(AGAIN_KEY))
		plan._pick_texts(tpl, row)
		# The snapshot from the stored rows: ``store.prepare`` without its first-refusal check,
		# which ``_pick_routines`` ran routine by routine so each untried one is named.
		plan.built = strip.build(plan.agent, user, plan.routines)
		plan._take_questions(tpl.get("questions"))
		plan._private_defaults()
		filled, used = plan.fill(plan.built.snapshot)
		for q in plan.questions:
			q["used_in"] = used.get(q["key"], [])
			if not q["used_in"]:
				plan.problems.append(_(NOT_IN_AGENT).format(key=q["key"], value=_shown_value(q.get("value"))))
		plan.snapshot = strip.clean({**filled, "questions": plan.stored_questions()})
		plan._check()
		return plan

	# -- the parts of the call ------------------------------------------------ #
	def _pick_routines(self, given) -> None:
		mine = frappe.get_list(
			ROUTINE,
			filters={"agent": self.agent, "routine_owner": self.user},
			fields=["name", "title"],
			order_by="creation asc",
			limit_page_length=0,
		)
		if given is None:
			names = [r.name for r in mine]  # DEFAULT_ROUTINES
			if len(names) > store.MAX_ROUTINES:
				self.problems.append(_(TOO_MANY_ROUTINES).format(count=len(names), cap=store.MAX_ROUTINES))
				names = names[: store.MAX_ROUTINES]
		else:
			if isinstance(given, str):
				given = [given]
			if not isinstance(given, list):
				frappe.throw(_("template.routines must be a list of routine ids."))
			names = []
			for ref in given:
				hit = next(
					(r.name for r in mine if isinstance(ref, str) and ref.strip() in (r.name, r.title)), None
				)
				if not hit:
					frappe.throw(
						_(ROUTINE_MISSING).format(ref=_shown_value(ref), agent=self.agent),
						frappe.PermissionError,
					)
				if hit not in names:
					names.append(hit)
			if len(names) > store.MAX_ROUTINES:
				frappe.throw(_(TOO_MANY_ROUTINES).format(count=len(names), cap=store.MAX_ROUTINES))
		self.routines = names
		self.titles = {r.name: r.title for r in mine}
		for name in names:
			# The store's own rule (a finished run of the current version), one routine at a time
			# so each untried one is named.
			try:
				store._check_source(self.user, self.agent, [name])
			except frappe.ValidationError:
				clear_last_message()
				self.problems.append(_(NOT_TRIED).format(title=self.titles.get(name) or name, routine=name))

	def _pick_again(self, given) -> None:
		if given in (None, ""):
			return
		row = _own_template(given, self.user) if isinstance(given, str) else None
		if not row:
			frappe.throw(_(AGAIN_MISSING).format(agent=self.agent), frappe.PermissionError)
		self.again, self.again_row = row.name, row

	def _pick_texts(self, tpl: dict, row) -> None:
		from jarvis.agents import builder

		name = tpl.get("name")
		if name in (None, ""):
			name = self.again_row.template_name if self.again else row.agent_name
		self.name = builder.clean_label(name, store.MAX_NAME + 1, _("The template name"))
		summary = tpl.get("summary")
		if summary in (None, ""):
			summary = (self.again_row.summary if self.again else row.description) or ""
		if not isinstance(summary, str):
			frappe.throw(_("The summary must be text."))
		self.summary = " ".join(summary.split())
		if not self.name:
			self.problems.append(_("Give the template a name in template.name."))
		elif len(self.name) > store.MAX_NAME:
			self.problems.append(_("The template name can be at most {0} characters.").format(store.MAX_NAME))
		if len(self.summary) > store.MAX_SUMMARY:
			self.problems.append(
				_("The summary can be at most {0} characters. Give a shorter template.summary.").format(
					store.MAX_SUMMARY
				)
			)
		self.version = cint(self.again_row.version) + 1 if self.again else 1
		if not self.again and frappe.db.count(TEMPLATE, {"owner": self.user}) >= store.MAX_PER_OWNER:
			self.problems.append(_(TOO_MANY_TEMPLATES).format(cap=store.MAX_PER_OWNER))

	def _take_questions(self, given) -> None:
		if given in (None, ""):
			return
		if isinstance(given, str):
			try:
				given = json.loads(given)
			except ValueError:
				given = None
		if not isinstance(given, list):
			self.problems.append(_("template.questions must be a list of {key, text, value}."))
			return
		if len(given) > store.MAX_QUESTIONS:
			self.problems.append(
				_("A template can ask at most {0} questions. Keep the {0} that matter most.").format(
					store.MAX_QUESTIONS
				)
			)
			given = given[: store.MAX_QUESTIONS]
		seen = set()
		for n, item in enumerate(given, start=1):
			q = _question(n, item, seen, self.problems)
			if q is not None:
				self.questions.append(q)

	def _private_defaults(self) -> None:
		"""A text or choice question whose value is a name, an address or a secret keeps no
		default: the value becomes the question, and the new owner answers it. (A number default
		that reads as a phone or account number still blocks: ``_check``.)"""
		texts = [(q["key"], q["default"]) for q in self.questions if isinstance(q.get("default"), str)]
		if not texts:
			return
		from jarvis.agents.stacks import env

		flagged = {f["where"] for f in strip.portable_findings(texts, env.site_names())}
		for q in self.questions:
			if q["key"] in flagged:
				q.pop("default", None)

	# -- fill: each question's value becomes {{ask.key}} where it stands ---- #
	def fill(self, snapshot: dict) -> tuple[dict, dict[str, list[str]]]:
		"""``(snapshot with {{ask.key}} in place of each question's value, {key: used_in})``."""
		snap = copy.deepcopy(snapshot)
		used: dict[str, list[str]] = {}
		for q in self.questions:
			hits = used.setdefault(q["key"], [])
			_fill_one(snap, q["value"], "{{ask." + q["key"] + "}}", hits)
		return snap, {k: _used_in(v) for k, v in used.items()}

	def stored_questions(self) -> list[dict]:
		"""The questions as the template stores them (``strip.QUESTION_KEYS``; no ``value``)."""
		return [{k: q[k] for k in strip.QUESTION_KEYS if k in q} for q in self.questions]

	# -- the checks ----------------------------------------------------------- #
	def _check(self) -> None:
		"""Every problem and every portable finding, each in words a person can act on, then
		the store's own checks (caps, shapes, steps) when nothing else is wrong."""
		for finding in store.findings(self.snapshot, self.name, self.summary):
			self.problems.append(_finding_words(finding, self.snapshot))
		# The portable check reads only strings (``strip.texts_of``). A number can carry a phone,
		# card, account, chat or record number too: a question's default, min or max from the
		# model, or a number in a step setting of the stored routine. Each is checked as text.
		for finding in strip.portable_findings(_number_texts(self.snapshot), ()):
			self.problems.append(_finding_words(finding, self.snapshot))
		if self.problems:
			return
		try:
			store.check_snapshot(self.snapshot, self.name, self.summary)
		except frappe.ValidationError as e:
			clear_last_message()
			self.problems.append(_plain(e))

	def refuse_problems(self) -> None:
		if not self.problems:
			return
		shown = self.problems[:MAX_PROBLEMS]
		frappe.throw(
			_(CANNOT_YET).format(count=len(self.problems), problems=" ".join(shown))
			+ _(FIX_THEN).format(agent=self.agent)
		)

	# -- what is sealed, shown and answered ------------------------------------ #
	def call(self) -> dict:
		"""The sealed call: every value the card shows, resolved; ``seal`` last."""
		tpl = {
			"save": True,
			"name": self.name,
			"summary": self.summary,
			"routines": list(self.routines),
			"questions": [dict(q) for q in self.questions],
		}
		if self.again:
			tpl[AGAIN_KEY] = self.again
		tpl["seal"] = self.seal()
		return {"agent": self.agent, "template": tpl}

	def seal(self) -> str:
		"""A hash of what the card shows and the save stores: the snapshot, the left-out lines,
		the name, the summary, the version, the target template and each question's value."""
		body = {
			"snapshot": self.snapshot,
			"stripped": self.built.stripped,
			"name": self.name,
			"summary": self.summary,
			"version": self.version,
			"again": self.again,
			"values": [[q["key"], q.get("value")] for q in self.questions],
		}
		return hashlib.sha256(strip.canonical(body).encode()).hexdigest()

	def routine_lines(self) -> list[dict]:
		by_key = {r.get("key"): r for r in self.built.snapshot.get("routines") or []}
		lines = []
		for n, name in enumerate(self.routines, start=1):
			routine = by_key.get(f"r{n}") or {}
			lines.append(
				{"routine": name, "title": routine.get("title") or "", "when": _when(routine.get("trigger"))}
			)
		return lines

	def open_candidates(self) -> list[dict]:
		"""The values the person chose that are not a question yet, each with where it stands."""
		taken = {_value_key(q.get("value")) for q in self.questions}
		out = []
		for c in self.built.candidates:
			if _value_key(c.get("value")) in taken:
				continue
			out.append(
				{
					"value": c.get("value"),
					"where": c.get("where"),
					"place": _place(c.get("where"), self.snapshot)[0],
				}
			)
		return out

	def used_words(self, q: dict) -> str:
		return ", ".join(dict.fromkeys(_place(w, self.snapshot)[0] for w in q.get("used_in") or []))

	def saved_before(self) -> list[dict]:
		"""The person's own templates from this agent, for a save again (``again``)."""
		if not self.agent_id:
			return []
		# system context: ``source_agent`` is permlevel 1 (no role reads it on Desk); the owner
		# filter is the row rule, so only the caller's own templates are read.
		rows = frappe.get_all(
			TEMPLATE,
			filters={"owner": self.user, "source_agent": self.agent_id},
			fields=["template_id", "template_name", "version"],
			order_by="creation asc",
		)
		return [
			{"template": r.template_id, "template_name": r.template_name, "version": cint(r.version)}
			for r in rows
		]

	def shared_with(self) -> int:
		if not self.again or self.again_row.visibility != sharing.SHARED:
			return 0
		return frappe.db.count(sharing.ACCESS, {"parent": self.again, "parenttype": TEMPLATE})


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _template_of(spec: dict) -> dict:
	"""The ``template`` argument in save mode, with only ``SAVE_KEYS``. Anything else refuses
	with the next call."""
	tpl = spec.get("template")
	if isinstance(tpl, str):
		try:
			tpl = json.loads(tpl)
		except ValueError:
			frappe.throw(_(NOT_SAVE))
	if not isinstance(tpl, dict):
		frappe.throw(_(NOT_AN_OBJECT))
	if "use" in tpl:
		frappe.throw(_(USE_LATER))
	if tpl.get("save") is not True:
		frappe.throw(_(NOT_SAVE))
	return {k: tpl[k] for k in SAVE_KEYS if k in tpl}


def _agent_ref(spec: dict) -> str:
	agent = spec.get("agent")
	return agent.strip() if isinstance(agent, str) else ""


def _check_agent(user: str, spec: dict) -> str:
	"""The person's own live agent named by ``agent`` (its id, or the exact name of one of their
	agents). A missing agent and another person's read the same."""
	from jarvis.agents import builder

	_template_of(spec)
	ref = _agent_ref(spec)
	if not ref:
		frappe.throw(_(NEEDS_AGENT))
	others = [
		k
		for k in (*builder.CARD_KEYS, builder.TEST_KEY, "agent_name", "enabled", "live")
		if spec.get(k) is not None
	]
	if others:
		frappe.throw(_(ONLY_TEMPLATE).format(agent=ref))
	name = ref if frappe.db.exists(api_agents.DOCTYPE, ref) else builder._own_agent_by_name(ref, user)
	if not name or not access.may_edit(name, user):
		frappe.throw(_(store.AGENT_NOT_FOUND) + _(LIST_AGENTS), frappe.PermissionError)
	if cint(frappe.db.get_value(api_agents.DOCTYPE, name, "is_draft")):
		frappe.throw(_(NOT_LIVE).format(agent=name))
	return name


def _own_template(ref: str, user: str):
	"""The caller's own template named by its ``template_id`` or row name, else None."""
	ref = ref.strip()
	if not ref:
		return None
	name = frappe.db.get_value(TEMPLATE, {"template_id": ref}, "name") or ref
	if not sharing.may_edit(name, user):
		return None
	return frappe.db.get_value(
		TEMPLATE, name, ["name", "template_name", "summary", "version", "visibility"], as_dict=True
	)


def _question(n: int, item, seen: set, problems: list) -> dict | None:
	"""One question from the model, read key by key (``QUESTION_IN_KEYS``; any other key is
	dropped), with its type filled in and its default made from its value."""
	if not isinstance(item, dict):
		problems.append(_("Question {0} must be an object: {{key, text, value}}.").format(n))
		return None
	q = {k: item[k] for k in QUESTION_IN_KEYS if k in item and item[k] is not None}
	key = q.get("key")
	if not isinstance(key, str) or not strip.QUESTION_KEY_RE.fullmatch(key) or key in seen:
		problems.append(
			_(
				"Question {0} needs its own key in template.questions: lowercase letters, digits and _."
			).format(n)
		)
		return None
	seen.add(key)
	if "value" not in q:
		problems.append(_("The question {0} needs the value the person chose now (value).").format(key))
		return None
	value = q["value"]
	kind = q.get("type") or _kind_of(value)
	if kind not in QUESTION_TYPES:
		problems.append(_("The question {0}: type is number, text, choice, yesno or link.").format(key))
		return None
	if kind == "number" and isinstance(value, str):
		value = _number(value)
	if kind == "number" and (not isinstance(value, int | float) or isinstance(value, bool)):
		problems.append(_("The question {0} is a number: its value must be a number.").format(key))
		return None
	if kind == "yesno" and not isinstance(value, bool):
		problems.append(_("The question {0} is yes or no: its value must be true or false.").format(key))
		return None
	if kind in ("text", "choice", "link") and not isinstance(value, str):
		problems.append(
			_("The question {0} is {1}: its value must be text. For a number use type number.").format(
				key, kind
			)
		)
		return None
	q["type"], q["value"] = kind, value
	if kind != "link":
		q["default"] = value
	if not isinstance(q.get("text"), str) or not q["text"].strip():
		problems.append(
			_("The question {0} needs its words (text), as the person will read them.").format(key)
		)
		return None
	q["text"] = " ".join(q["text"].split())
	return q


def _kind_of(value) -> str:
	if isinstance(value, bool):
		return "yesno"
	if isinstance(value, int | float):
		return "number"
	return "text"


def _number(text: str):
	try:
		number = float(text.strip())
	except ValueError:
		return text
	return int(number) if number.is_integer() else number


def _same(leaf, value) -> bool:
	"""Whether a whole value in the snapshot is the question's value (``True`` is never 1)."""
	if isinstance(value, bool) or isinstance(leaf, bool):
		return isinstance(value, bool) and isinstance(leaf, bool) and leaf is value
	if isinstance(value, int | float):
		if isinstance(leaf, int | float):
			return leaf == value
		return isinstance(leaf, str) and leaf.strip() == _number_text(value)
	return isinstance(leaf, str) and isinstance(value, str) and leaf == value


def _number_text(value) -> str:
	return str(int(value)) if float(value).is_integer() else str(value)


def _in_text(text: str, value, token: str) -> tuple[str, int]:
	"""``text`` with each whole-word ``value`` made ``token``; text already inside a
	``{{ask.*}}`` is never touched."""
	if isinstance(value, bool) or not isinstance(value, str | int | float):
		return text, 0
	needle = _number_text(value) if isinstance(value, int | float) else value
	if not needle.strip():
		return text, 0
	if isinstance(value, int | float):
		pattern = re.compile(r"(?<![\w.,])" + re.escape(needle) + r"(?![\w]|[.,]\d)")
	else:
		pattern = re.compile(r"(?<!\w)" + re.escape(needle) + r"(?!\w)")
	parts, count, last = [], 0, 0
	for match in strip.ASK_RE.finditer(text):
		piece, n = pattern.subn(token, text[last : match.start()])
		parts += [piece, match.group(0)]
		count += n
		last = match.end()
	piece, n = pattern.subn(token, text[last:])
	parts.append(piece)
	return "".join(parts), count + n


def _fill_one(snap: dict, value, token: str, hits: list) -> None:
	"""Put ``token`` where ``value`` stands, at the allowed places only (``FILL_*``)."""
	agent = snap.get("agent") or {}
	for field in FILL_AGENT_TEXT:
		if isinstance(agent.get(field), str):
			agent[field], n = _in_text(agent[field], value, token)
			if n:
				hits.append(f"agent.{field}")
	for field in FILL_AGENT_VALUE:
		if field in agent and _same(agent[field], value):
			agent[field] = token
			hits.append(f"agent.{field}")
	for i, skill in enumerate(snap.get("skills") or [], start=1):
		for field in FILL_SKILL_TEXT:
			if isinstance(skill.get(field), str):
				skill[field], n = _in_text(skill[field], value, token)
				if n:
					hits.append(f"skills.{i}.{field}")
	for routine in snap.get("routines") or []:
		where = f"routines.{routine.get('key')}"
		trigger = routine.get("trigger") or {}
		for field in FILL_TRIGGER_VALUE:
			if field in trigger and _same(trigger[field], value):
				trigger[field] = token
				hits.append(f"{where}.trigger.{field}")
		for field in FILL_TRIGGER_TEXT:
			if isinstance(trigger.get(field), str):
				trigger[field], n = _in_text(trigger[field], value, token)
				if n:
					hits.append(f"{where}.trigger.{field}")
		for n, step in enumerate(routine.get("steps") or [], start=1):
			params = step.get("params") if isinstance(step.get("params"), dict) else {}
			base = f"{where}.steps.{n}.params"
			for name in FILL_PARAM_TEXT:
				if isinstance(params.get(name), str):
					params[name], count = _in_text(params[name], value, token)
					if count:
						hits.append(f"{base}.{name}")
			for name in FILL_PARAM_VALUE:
				if name in params:
					params[name] = _walk(
						params[name], value, token, f"{base}.{name}", hits, name == "filters"
					)


def _walk(node, value, token: str, where: str, hits: list, filters: bool = False):
	"""``node`` with each whole value equal to ``value`` made ``token``. In ``filters`` only the
	compared values change, never a field name or an operator."""
	if filters and isinstance(node, list):
		out = []
		for i, f in enumerate(node, start=1):
			if isinstance(f, list) and len(f) in (3, 4):
				f = [*f[:-1], _walk(f[-1], value, token, f"{where}.{i}.{len(f)}", hits)]
			out.append(f)
		return out
	if filters and isinstance(node, dict):
		out = {}
		for field, item in node.items():
			if isinstance(item, list) and len(item) == 2 and isinstance(item[0], str):
				out[field] = [item[0], _walk(item[1], value, token, f"{where}.{field}.2", hits)]
			else:
				out[field] = _walk(item, value, token, f"{where}.{field}", hits)
		return out
	if isinstance(node, dict):
		return {k: _walk(v, value, token, f"{where}.{k}", hits) for k, v in node.items()}
	if isinstance(node, list):
		return [_walk(v, value, token, f"{where}.{i}", hits) for i, v in enumerate(node, start=1)]
	if _same(node, value):
		hits.append(where)
		return token
	return node


def _number_texts(node, where: str = "") -> list[tuple[str, str]]:
	"""``(where, text)`` for every number in ``node`` (not a boolean: ``True`` / ``False`` carry
	nothing), named the way ``strip.texts_of`` names places (a list item by its key, else from 1).
	Every other value a template holds is a string (scanned by the store's check) or a boolean."""
	out: list[tuple[str, str]] = []
	if isinstance(node, dict):
		for key, value in node.items():
			out += _number_texts(value, f"{where}.{key}" if where else str(key))
	elif isinstance(node, list):
		for n, value in enumerate(node, start=1):
			key = value.get("key") if isinstance(value, dict) else None
			out += _number_texts(value, f"{where}.{key if isinstance(key, str) and key else n}")
	elif isinstance(node, int | float) and not isinstance(node, bool):
		out.append((where, _number_text(node)))
	return out


_USED_IN_BAD = re.compile(r"[^A-Za-z0-9_.]")


def _used_in(places: list[str]) -> list[str]:
	"""The places as the store takes them: plain dotted words, at most ``strip.MAX_USED_IN``."""
	out = []
	for place in places:
		place = _USED_IN_BAD.sub("_", place)[:160]
		if place and place not in out:
			out.append(place)
	return out[: strip.MAX_USED_IN]


def _value_key(value) -> str:
	if isinstance(value, bool):
		return f"b:{value}"
	if isinstance(value, int | float):
		return f"n:{_number_text(value)}"
	return f"s:{value}"


def _shown_value(value) -> str:
	if isinstance(value, bool):
		return "Yes" if value else "No"
	if isinstance(value, int | float):
		return _number_text(value)
	return " ".join(str(value if value is not None else "").split())[:140]


def _when(trigger) -> str:
	"""When a routine of the snapshot starts, in plain words ("" when it cannot be said)."""
	from jarvis.agents import builder

	trigger = trigger if isinstance(trigger, dict) else {}
	values = {
		"trigger_type": trigger.get("type") or "manual",
		"cron": trigger.get("cron"),
		"timezone": trigger.get("timezone"),
		"event_doctype": trigger.get("event_doctype"),
		"event": trigger.get("event"),
	}
	try:
		return builder._when_words(values)
	except Exception:
		clear_last_message()
		return ""


def _place(where, snapshot: dict) -> tuple[str, bool]:
	"""``(words, plural)`` for a dotted place of the template. A routine and a skill are named
	by their title and name, unless a finding sits in that title or name: then by number, so a
	finding's value is never shown through its place."""
	parts = str(where or "").split(".")
	head = parts[0] if parts else ""
	if head == "template_name":
		return _("The template name"), False
	if head == "summary":
		return _("The summary"), False
	if head == "agent":
		field = parts[1] if len(parts) > 1 else ""
		return {
			"instructions": (_("The instructions"), True),
			"description": (_("The description"), False),
			"agent_name": (_("The agent's name"), False),
			"money_cap": (_("The money cap"), False),
		}.get(field, (_("The agent's settings"), True))
	if head == "skills" and len(parts) > 1:
		n = cint(parts[1])
		skills = snapshot.get("skills") or []
		name = skills[n - 1].get("name") if 0 < n <= len(skills) else ""
		label = f"skill {n}" if (len(parts) > 2 and parts[2] == "name") or not name else f"skill {name}"
		if len(parts) > 2 and parts[2] == "description":
			return _("The description of {0}").format(label), False
		return _("The {0}").format(label), False
	if head == "routines" and len(parts) > 1:
		key = parts[1]
		routine = next((r for r in snapshot.get("routines") or [] if r.get("key") == key), {})
		title = routine.get("title") or ""
		label = title if title and not (len(parts) > 2 and parts[2] == "title") else f"routine {key[1:]}"
		if len(parts) > 2 and parts[2] == "trigger":
			return _("The start of {0}").format(label), False
		if len(parts) > 3 and parts[2] == "steps":
			return _("Step {0} of {1}").format(parts[3], label), False
		if len(parts) > 2 and parts[2] == "title":
			return _("The title of {0}").format(label), False
		return _("The routine {0}").format(label), False
	if head == "questions" and len(parts) > 1:
		return _("The question {0}").format(parts[1]), False
	return _("The template"), False


def _finding_words(finding: dict, snapshot: dict) -> str:
	"""One problem or portable finding in words a person can act on: the place and the kind.
	Only a real name is shown (the person typed it, and must find it); an email, a number or a
	secret is never repeated."""
	message = str(finding.get("message") or "")
	if finding.get("rule") != "L6":
		# A strip-table problem ("Step 2 sends to a fixed address..."): named by its routine.
		where = str(finding.get("where") or "")
		if where.startswith("routines."):
			place = _place(".".join(where.split(".")[:2]), snapshot)[0]
			routine = next(
				(r for r in snapshot.get("routines") or [] if r.get("key") == where.split(".")[1]), {}
			)
			if routine.get("title") and routine["title"] in message:
				return message  # the sentence already names its routine
			return f"{place}: {message}"
		return message
	place, plural = _place(finding.get("where"), snapshot)
	if _SECRET_RE.match(message):
		verb = "hold" if plural else "holds"
		return _("{0} {1} what looks like a password, key or token. Take it out.").format(place, verb)
	if match := _HOLDS_RE.match(message):
		verb = "hold" if plural else "holds"
		return _("{0} {1} {2}. Take it out: a template must work for anyone.").format(
			place, verb, match.group(1)
		)
	if match := _NAMES_RE.match(message):
		verb = "name" if plural else "names"
		name = match.group(1)
		kind = _name_kind(name)
		if kind:
			return _("{0} {1} {2}: {3}. Take the name out, or turn it into a question.").format(
				place, verb, kind, name
			)
		return _(
			"{0} {1} {2}, a real name on this site. Take the name out, or turn it into a question."
		).format(place, verb, name)
	return f"{place}: {message}"


def _name_kind(name: str) -> str:
	"""What a real name of the site is ("a customer"), from the record types the names come
	from (``stacks.env``); "" when none matches."""
	from jarvis.agents.stacks import env

	for doctype, field in env._NAME_SOURCES:
		# system context: one exists check per finding, on a name already in the owner's text
		if frappe.db.table_exists(doctype) and frappe.db.exists(doctype, {field: name}):
			return _(NAME_KINDS.get(doctype, ""))
	return ""


def _plain(error: Exception) -> str:
	text = frappe.utils.strip_html_tags(str(error)).strip()
	return text or _("This could not be saved.")
