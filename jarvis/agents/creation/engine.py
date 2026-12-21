"""Agent creation engine (M-155, M-156): one builder for every door.

Every step reads and writes one ``Jarvis Agent Setup`` row, so a person can stop and go on
later from Jarvis chat, the Agents page or the Agents home. No agent exists until ``create``,
and ``create`` runs only when the gate passes (``gate.check``).

Steps: 1 about you, 2 your day, 3 workflows, 4 start from (template), 5 name and rules, 6 final check.
Create comes after step 6; practice (``practice.py``) comes after create.
Everything runs AS the session person: the work parts and profile are theirs (M-157)."""

import difflib
import json
import re

import frappe
from frappe import _
from frappe.query_builder import Order
from frappe.query_builder.functions import Count
from frappe.utils import cint, get_fullname

from jarvis.agents import contract
from jarvis.agents.creation import edit, flows, lookup, plan

SETUP = "Jarvis Agent Setup"
PART = "Jarvis Work Part"
PROFILE = "Jarvis Work Profile"
DOORS = ("page", "home", "chat")
AGENT_MAY = ("never", "ask", "prepare")
OPEN = ("open", "gate_failed")
MAX_PARTS = 5  # one agent keeps a short, checkable list (build spec B10 budget)
MAX_DAY_TEXT = 4000
MAX_OFFERED = 3  # fitting agents / templates shown on Start from
FINAL_STEP = 6  # the final check; create follows it

# Everyday words a person may type for a DocType in "your day" (accounts first, M-154). Only for
# matching her text: every screen shows the DocType's own name (owner rule 12-14).
DAY_WORDS = {
	"Purchase Invoice": "Supplier bills",
	"Sales Invoice": "Customer invoices",
	"Payment Entry": "Payments",
	"Journal Entry": "Journal entries",
	"Bank Transaction": "Bank matching",
	"Purchase Order": "Purchase orders",
	"Sales Order": "Sales orders",
	"Task": "Tasks",
	"Timesheet": "Timesheets",
	"Issue": "Support tickets",
}

# How the agent prepares a Draft of a DocType: typed nodes (M-158), each backed by a step type
# of the step library (N2). An empty step type is a gap: that step "helps in chat only".
PREPARE_NODES = (
	("READ", "erp.list"),
	("MATCH", "check.exists"),
	("CHECK", "check.rule"),
	("CREATE", "erp.create_draft"),
	("NOTIFY", "notify.owner"),
)


# --------------------------------------------------------------------------- #
# setup row
# --------------------------------------------------------------------------- #
def start(door: str) -> str:
	"""Resume the person's newest open setup, or start one. Returns its name."""
	user = _user()
	if door not in DOORS:
		frappe.throw(_("Unknown door: {0}.").format(door))
	# system context: the DocType is System Manager-only; the owner filter is the gate (like Agent Memory)
	open_rows = frappe.get_all(
		SETUP,
		filters={"owner_user": user, "status": ("in", OPEN)},
		fields=["name", "answers_json"],
		order_by="modified desc",
	)
	# an edit of one agent's rules is not a setup to go on with
	open_rows = [r.name for r in open_rows if not _json(r.answers_json).get("edit_agent")]
	if open_rows:
		return open_rows[0]
	doc = frappe.get_doc({"doctype": SETUP, "owner_user": user, "door": door, "step": 1, "status": "open"})
	doc.flags.ignore_permissions = True  # the person's own row; ownership is the gate
	doc.insert()
	return doc.name


def load(name: str):
	"""The person's own open setup, for a change. Raises the same words for missing and not yours."""
	user = _user()
	owner = frappe.db.get_value(SETUP, name, "owner_user") if name else None
	if owner != user:
		frappe.throw(_("This setup was not found."), frappe.PermissionError)
	doc = frappe.get_doc(SETUP, name)  # mutated by the step that loads it
	doc.flags.ignore_permissions = True  # owner checked above
	if doc.status not in OPEN:
		frappe.throw(_("This setup is closed. Start a new one."))
	return doc


def abandon(name: str) -> dict:
	"""She gives up an unfinished setup: it is closed and the next start makes a fresh one."""
	doc = load(name)  # owner only, open setups only
	doc.status = "abandoned"
	doc.save()
	return {"name": doc.name, "status": doc.status}


def set_step(name: str, step: int) -> dict:
	"""The step the person is on now (it can go back), so a resume opens where she left off."""
	doc = load(name)
	doc.step = min(max(cint(step), 1), FINAL_STEP)
	doc.save()
	return {"name": doc.name, "step": cint(doc.step)}


def own_setup_row(name: str) -> None:
	"""Raise the not-found words unless the setup is the session person's own (any status)."""
	if not name or frappe.db.get_value(SETUP, name, "owner_user") != _user():
		frappe.throw(_("This setup was not found."), frappe.PermissionError)


def view(name: str) -> dict:
	"""What a door shows: the step, the work parts with their flows, answers and last results."""
	user = _user()
	row = frappe.db.get_value(SETUP, name, ["owner_user", "name"], as_dict=True) if name else None
	if not row or row.owner_user != user:
		frappe.throw(_("This setup was not found."), frappe.PermissionError)
	doc = frappe.get_doc(SETUP, name)  # read with child rows; nothing saved
	marks = _marks(_json(doc.answers_json))
	parts = [
		{
			**_part_view(r.work_part, cint(r.included), user),
			"source": (marks.get(r.work_part) or {}).get("source", ""),
		}
		for r in doc.work_parts
	]
	return {
		"name": doc.name,
		"door": doc.door,
		"modified": str(doc.modified),
		"created": str(doc.creation),
		"step": cint(doc.step),
		"status": doc.status,
		"template": doc.template or "",
		"identity": _json(doc.identity_json),
		"day_text": doc.day_text or "",
		"answers": _json(doc.answers_json),
		"parts": parts,
		"routine_plan": plan.load(doc),
		"gate": _json(doc.gate_json),
		"profile": _profile_view(user),
		"agent": doc.agent or "",
		"edit": edit.preview(doc),
		"stacks": planned_stacks(doc),
	}


# --------------------------------------------------------------------------- #
# 1 read you
# --------------------------------------------------------------------------- #
def read_you(name: str, template_doctypes: list[str] | None = None) -> dict:
	"""ONE lookup of the person's ERP work and org context (M-158 PP2, owner comment 12-14)."""
	doc = load(name)
	user = doc.owner_user
	doctypes = lookup.candidate_doctypes(user, list(template_doctypes or []))
	lookup.build_profile(user, doctypes)
	_advance(doc, 2)
	doc.save()
	return view(name)


# --------------------------------------------------------------------------- #
# 2 your day
# --------------------------------------------------------------------------- #
def propose_parts(name: str, day_text: str = "", ticks: list[dict] | None = None) -> dict:
	"""Work parts from her activity (what she really does) + her words. She ticks them next.

	Deterministic first: a DocType becomes a proposed part when the lookup found records she
	made, or her words name it. The page calls this again after she stops typing, so the list
	follows her words: a part this function added earlier, that she never ticked, edited or set
	flows on, goes again when the words and her activity no longer propose it. ``ticks`` are the
	ticks she made on the page since the last list (``[{work_part, included}]``): they save and
	count as touched. The work part record is one per person and DocType, reused; one nobody
	uses any more is deleted so changing her words does not pile up drafts."""
	doc = load(name)
	user = doc.owner_user
	text = (day_text or "").strip()[:MAX_DAY_TEXT]
	doc.day_text = text
	stored = _json(doc.answers_json)
	marks = _marks(stored)
	_apply_ticks(doc, marks, ticks)
	lookup.refresh_if_stale(user)
	activity = (_profile(user).get("activity") or {}).get("doctypes") or {}
	ranked = sorted(activity.items(), key=lambda kv: -cint((kv[1] or {}).get("made")))
	named = _named_doctypes(user, text, activity)
	wanted = (named + [dt for dt, a in ranked if cint((a or {}).get("made")) > 0 and dt not in named])[
		:MAX_PARTS
	]
	have = {r.work_part for r in doc.work_parts}
	ensured = _ensure_parts(user, wanted, activity, have)
	for dt in wanted:
		part = ensured[dt]
		source = "words" if dt in named else "activity"
		if part not in have:
			doc.append("work_parts", {"work_part": part, "included": 1})
			have.add(part)
			marks[part] = {"source": source, "auto": 1}
		else:
			marks.setdefault(part, {"auto": 0})["source"] = source
	keep = {ensured[dt] for dt in wanted}
	gone = [
		r for r in doc.work_parts if (marks.get(r.work_part) or {}).get("auto") and r.work_part not in keep
	]
	for row in gone:
		doc.remove(row)
		marks.pop(row.work_part, None)
	doc.answers_json = json.dumps({**stored, "day_parts": marks})
	_advance(doc, 3 if doc.work_parts else 2)
	plan.refresh(doc)
	doc.save()
	for row in gone:
		_drop_if_unused(row.work_part)
	return view(name)


def _marks(stored: dict) -> dict:
	"""``{work_part: {source, auto}}``: where each listed part came from (``words`` or
	``activity``) and whether it is still auto-added and untouched (``auto`` 1)."""
	marks = stored.get("day_parts")
	return {k: dict(v) for k, v in marks.items() if isinstance(v, dict)} if isinstance(marks, dict) else {}


def _apply_ticks(doc, marks: dict, ticks) -> None:
	"""Her ticks on the page: saved, and the parts no longer auto-added and untouched."""
	by_part = {r.work_part: r for r in doc.work_parts}
	for item in ticks if isinstance(ticks, list) else []:
		row = by_part.get((item or {}).get("work_part"))
		if row:
			row.included = 1 if item.get("included") else 0
			marks.setdefault(row.work_part, {})["auto"] = 0


def _touch(doc, work_parts) -> None:
	"""She ticked, edited or set flows on these: they stay, whatever her words say later."""
	stored = _json(doc.answers_json)
	marks = _marks(stored)
	for work_part in work_parts:
		if work_part in marks:
			marks[work_part]["auto"] = 0
	doc.answers_json = json.dumps({**stored, "day_parts": marks})


def _ensure_parts(user: str, doctypes: list[str], activity: dict, have: set) -> dict:
	"""``{doctype: work part name}``. A part already in the setup is left as it is (no re-save on
	every list update); any other is her existing one or a new draft (``_ensure_part``)."""
	keys = {frappe.scrub(dt)[:60]: dt for dt in doctypes}
	rows = (
		frappe.get_list(  # System Manager-only DocType; the person filter is the gate
			PART,
			filters={"person": user, "part_key": ["in", list(keys)]},
			fields=["name", "part_key"],
			ignore_permissions=True,
		)
		if keys
		else []
	)
	existing = {keys[r.part_key]: r.name for r in rows if r.part_key in keys}
	return {
		dt: existing[dt] if existing.get(dt) in have else _ensure_part(user, dt, activity.get(dt) or {})
		for dt in doctypes
	}


def _drop_if_unused(work_part: str) -> None:
	"""Delete a draft work part that no setup and no agent uses (one she never confirmed)."""
	if frappe.db.get_value(PART, work_part, "status") not in ("draft", "not_backed"):
		return
	for child in ("Jarvis Agent Setup Part", "Jarvis User Agent Work Part"):
		if frappe.db.exists(child, {"work_part": work_part}):
			return
	frappe.delete_doc(PART, work_part, ignore_permissions=True)


def _plural(word: str) -> str:
	return word[:-1] + "ies" if word.endswith("y") else word + "s"


TYPO_MIN_LETTERS = 5
TYPO_CUTOFF = 0.8


def _typo_of(typed: list[str], spoken: tuple) -> bool:
	"""A word she typed is a near miss of a one-word term of the DocType ("timehseets" for
	"timesheets"). Whole words only, 5+ letters, so short words never match by chance."""
	terms = [t for t in spoken if t and " " not in t and len(t) >= TYPO_MIN_LETTERS]
	return any(difflib.get_close_matches(w, terms, n=1, cutoff=TYPO_CUTOFF) for w in typed)


def _named_doctypes(user: str, text: str, activity: dict) -> list[str]:
	"""DocTypes her day text names (the DocType's own name, its plural, or its everyday word, a small typo too),
	even with no records of hers. Without records she needs the right to create one."""
	words = text.lower()
	if not words:
		return []
	known = [*activity, *DAY_WORDS, *lookup.candidate_doctypes(user, [])]
	typed = [w for w in re.findall(r"[a-z]+", words) if len(w) >= TYPO_MIN_LETTERS]
	out: list[str] = []
	for dt in dict.fromkeys(known):
		singular = dt.lower()
		spoken = (singular, _plural(singular), (DAY_WORDS.get(dt) or "").lower())
		if dt in out or not (any(w and w in words for w in spoken) or _typo_of(typed, spoken)):
			continue
		if cint((activity.get(dt) or {}).get("made")) or (
			frappe.db.exists("DocType", dt) and frappe.has_permission(dt, "create", user=user)
		):
			out.append(dt)
	return out


def save_day(name: str, day_text: str = "") -> dict:
	"""Keep what she typed about her day, nothing else, so a resume brings it back."""
	doc = load(name)
	doc.day_text = (day_text or "").strip()[:MAX_DAY_TEXT]
	doc.save()
	return view(name)


def set_parts(name: str, parts: list[dict]) -> dict:
	"""She ticks or unticks parts; optional title and cadence edits on her own parts."""
	doc = load(name)
	by_part = {r.work_part: r for r in doc.work_parts}
	for item in parts or []:
		row = by_part.get((item or {}).get("work_part"))
		if not row:
			continue
		row.included = 1 if item.get("included") else 0
		edits = {k: item[k] for k in ("title", "cadence") if isinstance(item.get(k), str) and item[k].strip()}
		if edits:
			_edit_part(row.work_part, edits)
	_touch(doc, [r.work_part for r in doc.work_parts])
	if sum(cint(r.included) for r in doc.work_parts) > MAX_PARTS:
		frappe.throw(_("Pick at most {0} work parts for one agent.").format(MAX_PARTS))
	plan.refresh(doc)
	doc.save()
	return view(name)


# --------------------------------------------------------------------------- #
# 3 flows
# --------------------------------------------------------------------------- #
def set_flow(name: str, work_part: str, transitions: list[dict]) -> dict:
	"""For one part: re-read the site's flow (Workflow or docstatus, M-160), keep her overlay,
	and apply her answers: who does each step, what the agent may do, her condition, approver.
	Approvers are pre-filled from the org lookup; she confirms or changes them."""
	doc = load(name)
	if work_part not in {r.work_part for r in doc.work_parts}:
		frappe.throw(_("This work part is not in this setup."))
	part = own_part(work_part)
	flow = flows.read_flow(part.doctype_name)
	flows.overlay_transitions(part, flow)
	approvers = _approver_words(doc.owner_user, part.doctype_name)
	given = {(t or {}).get("key"): t for t in transitions or [] if isinstance(t, dict)}
	for row in part.transitions:
		t = given.get(row.transition_key) or {}
		if t.get("agent_may") in AGENT_MAY:
			row.agent_may = t["agent_may"]
		for field in ("who", "condition", "approver"):
			if isinstance(t.get(field), str):
				row.set(field, t[field].strip()[:280])
		if row.agent_may != "never" and not row.approver:
			row.approver = approvers or _own_approver(doc.owner_user, row)
	_ensure_nodes(part)
	part.status = "confirmed" if part.status in ("draft", "confirmed") else part.status
	part.save()
	_touch(doc, [work_part])
	if _all_flows_set(doc):
		_advance(doc, 4)
	plan.refresh(doc)
	doc.save()
	return view(name)


# --------------------------------------------------------------------------- #
# 4 match
# --------------------------------------------------------------------------- #
def match(name: str) -> dict:
	"""Offers before making a new agent, only those that fit her work: her own agents that already
	cover one of the chosen DocTypes, and templates whose routines work on one of them (at most
	``MAX_OFFERED`` of each, the template she already picked is kept even if it does not fit).
	Nothing fits: both lists are empty and the screen skips this step (a blank start)."""
	from jarvis.agents import builder_template_use

	doc = load(name)
	user = doc.owner_user
	doctypes = {_part_doctype(r.work_part) for r in doc.work_parts if cint(r.included)}
	doctypes.discard("")
	listed = builder_template_use.listed_for_screen(user)
	return {
		**view(name),
		"offers": {
			"agents": [a for a in _owned_agents(user, doctypes) if a["fits"]][:MAX_OFFERED],
			"templates": _fitting_templates(listed, doctypes, doc.template),
			"has_templates": bool(listed),
		},
	}


def _fitting_templates(listed: list[dict], doctypes: set, picked: str = "") -> list[dict]:
	"""Templates where at least half the routines start from one of ``doctypes`` (the same job,
	not one side routine), in list order, at most ``MAX_OFFERED``; then the ``picked`` one when
	it is not among them."""
	fit = [t for t in listed if _same_job(t.get("doctypes") or (), doctypes)][:MAX_OFFERED]
	if picked and not any(t["template"] == picked for t in fit):
		fit += [t for t in listed if t["template"] == picked]
	return fit


def _same_job(mains, doctypes: set) -> bool:
	"""At least half of a template's routines start from one of her ticked record types."""
	mains = list(mains)
	return bool(mains) and 2 * sum(1 for d in mains if d in doctypes) >= len(mains)


def choose_agent(name: str, agent: str = "") -> dict:
	""" "Add to an existing agent": her own agent that gets these work parts and routines instead of
	a new one. An empty ``agent`` clears the choice. Picking one drops any template."""
	doc = load(name)
	user = doc.owner_user
	answers = _json(doc.answers_json)
	if agent:
		if frappe.db.get_value("Jarvis User Agent", agent, "owner") != user:
			frappe.throw(
				_("This agent was not found, or it belongs to someone else."), frappe.PermissionError
			)
		answers["add_to"] = agent
		doc.template = ""
	else:
		answers.pop("add_to", None)
	doc.answers_json = json.dumps(answers)
	_advance(doc, 6 if agent else 5)  # adding to an agent keeps its name, look and rules: no step 5
	doc.save()
	return view(name)


def choose_template(name: str, template: str = "") -> dict:
	doc = load(name)
	doc.template = (template or "").strip()[:200]
	if doc.template:
		answers = _json(doc.answers_json)
		if answers.pop("add_to", None):
			doc.answers_json = json.dumps(answers)
	_advance(doc, 5)
	doc.save()
	return view(name)


# --------------------------------------------------------------------------- #
# 5 questions
# --------------------------------------------------------------------------- #
def answer(name: str, answers: dict) -> dict:
	"""Store answers: name and look, never-dos (confirmed), template answers, gate gaps."""
	doc = load(name)
	if not isinstance(answers, dict):
		frappe.throw(_("Answers must be a list of key and value."))
	stored = _json(doc.answers_json)
	identity = _json(doc.identity_json)
	for key, value in answers.items():
		if key in ("agent_name", "avatar_shape", "avatar_color"):
			identity[key] = str(value or "").strip()[:140]
			if (
				key == "avatar_color"
				and identity[key]
				and not contract.AVATAR_COLOR_RE.fullmatch(identity[key])
			):
				frappe.throw(_("Write the avatar color as a hex color, for example #2f80ed."))
		elif key == "never":
			stored["never"] = [str(v).strip()[:200] for v in (value or []) if str(v).strip()][:12]
		elif key == "never_confirmed":
			stored["never_confirmed"] = bool(value)
		else:
			stored.setdefault("template", {})[str(key)[:80]] = value
	doc.answers_json = json.dumps(stored)
	doc.identity_json = json.dumps(identity)
	_advance(doc, 6)
	doc.save()
	return view(name)


def set_plan(name: str, changes: list[dict]) -> dict:
	"""She changes when a routine runs, or switches it off (``[{key, when, enabled}]``)."""
	doc = load(name)
	plan.edit(doc, changes)
	_advance(doc, 6)
	doc.save()
	return view(name)


def template_questions(name: str) -> list[dict]:
	"""The chosen template's questions (max 5), as the template-use code reads them."""
	from jarvis.agents import builder_template_use

	doc = load(name)
	if not doc.template:
		return []
	spec = {"agent_name": _json(doc.identity_json).get("agent_name") or "", "template": {"use": doc.template}}
	use = builder_template_use.Use.build(doc.owner_user, spec, need_answers=False)
	return [builder_template_use._question_out(q) for q in use.questions]


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def planned_stacks(doc) -> list[dict]:
	"""``[{name, title}]``: the Aerele stacks Create will pin from the included work parts (the
	same pick as ``create.pick_stacks``), shown on the Final check. Template stacks are not here."""
	from jarvis.agents.stacks import pick

	names = [r.work_part for r in doc.work_parts if cint(r.included)]
	if not names:
		return []
	# system context: Jarvis Work Part is System Manager-only; the setup's own rows are the gate
	doctypes = frappe.get_all(PART, filters={"name": ["in", names]}, pluck="doctype_name")
	return [{"name": c["id"], "title": c["title"]} for c in pick.planned(doctypes)]


def included_parts(doc) -> list:
	"""The included work part documents of a setup (read only)."""
	names = [r.work_part for r in doc.work_parts if cint(r.included)]
	return [frappe.get_doc(PART, n) for n in names]  # child rows needed; nothing saved


def own_part(name: str):
	"""The session person's own work part, loaded for a change. Same words for missing and not yours."""
	user = _user()
	if not name or frappe.db.get_value(PART, name, "person") != user:
		frappe.throw(_("This work part was not found."), frappe.PermissionError)
	doc = frappe.get_doc(PART, name)  # mutated by the caller
	doc.flags.ignore_permissions = True  # System Manager-only DocType; the person check above is the gate
	return doc


def approver_roles(work_part: str) -> list[str]:
	"""The roles that may do the steps the agent prepares for one of the caller's own work parts,
	read from the site's flow here (never from the client). A part that is not the caller's is
	refused; [] (no narrowing) when there is none or the flow cannot be read."""
	if not work_part:
		return []
	user = _user()
	row = frappe.db.get_value(PART, work_part, ["person", "doctype_name"], as_dict=True)
	if not row or row.person != user:
		frappe.throw(_("This work part was not found."), frappe.PermissionError)
	# system context: Jarvis Work Part is System Manager-only; the person check above is the gate
	keys = frappe.get_all(
		"Jarvis Work Part Transition",
		filters={"parent": work_part, "parenttype": PART, "agent_may": "prepare"},
		pluck="transition_key",
	)
	try:
		flow = flows.read_flow(row.doctype_name)
	except Exception:
		return []
	return sorted({t["allowed"] for t in flow["transitions"] if t["key"] in keys and t["allowed"]})


def _user() -> str:
	user = frappe.session.user
	if user in ("Guest", "Administrator"):
		frappe.throw(_("Sign in as yourself to make an agent."), frappe.PermissionError)
	return user


def _advance(doc, step: int) -> None:
	doc.step = max(cint(doc.step), step)
	if doc.status == "gate_failed" and step < FINAL_STEP:
		doc.status = "open"


def _json(value) -> dict:
	if isinstance(value, dict):
		return dict(value)
	try:
		out = json.loads(value or "{}")
	except ValueError:
		return {}
	return out if isinstance(out, dict) else {}


def _profile(user: str) -> dict:
	row = frappe.db.get_value(
		PROFILE, {"user": user}, ["org_json", "activity_json", "looked_up_at"], as_dict=True
	)
	if not row:
		return {}
	return {
		"org": _json(row.org_json),
		"activity": _json(row.activity_json),
		"looked_up_at": row.looked_up_at,
	}


def _profile_view(user: str) -> dict:
	p = _profile(user)
	org = p.get("org") or {}
	activity = p.get("activity") or {}
	roles = own_roles(user)
	return {
		"org": {"roles": roles, "areas": own_areas(roles)},
		"activity": {
			"days": activity.get("days") or lookup.WINDOW_DAYS,
			"doctypes": {
				dt: {
					k: (a or {}).get(k) or ({} if k == "top_parties" else 0)
					for k in ("made", "changed", "top_parties")
				}
				for dt, a in (activity.get("doctypes") or {}).items()
			},
			"time": activity.get("time") or {},
		},
		"full_name": get_fullname(user),
		"employee": org.get("employee") or {},
		"managers": org.get("managers") or [],
		"looked_up_at": str(p.get("looked_up_at") or ""),
	}


def own_roles(user: str) -> list[str]:
	"""Her roles without the automatic ones (everyone has those)."""
	from frappe.permissions import AUTOMATIC_ROLES

	return sorted(r for r in frappe.get_roles(user) if r not in AUTOMATIC_ROLES)


def own_areas(roles: list[str]) -> list[str]:
	"""The ERPNext areas (modules) her roles reach, most record types first: for each module of an
	app other than Frappe's own, the record types her roles may read. Names come from Module Def."""
	if not roles:
		return []
	perm, dt, mod = (
		frappe.qb.DocType("DocPerm"),
		frappe.qb.DocType("DocType"),
		frappe.qb.DocType("Module Def"),
	)
	count = Count(dt.name).distinct()
	rows = (
		frappe.qb.from_(perm)
		.join(dt)
		.on(dt.name == perm.parent)
		.join(mod)
		.on(mod.name == dt.module)
		.select(dt.module, count.as_("n"))
		.where((perm.role.isin(roles)) & (perm.read == 1) & (perm.permlevel == 0))
		.where((dt.istable == 0) & (mod.app_name != "frappe"))
		.groupby(dt.module)
		.orderby(count, order=Order.desc)
		.orderby(dt.module)
		.run()
	)
	return [r[0] for r in rows]


def _ensure_part(user: str, doctype: str, activity: dict) -> str:
	"""Her personal work part for ``doctype``: the existing one, or a new draft with evidence.
	Either way it carries its flow (Workflow or docstatus) with defaults, so step 3 has its
	timeline before she answers anything."""
	key = frappe.scrub(doctype)[:60]
	existing = frappe.db.get_value(PART, {"person": user, "part_key": key}, "name")
	evidence = {
		"made": cint(activity.get("made")),
		"changed": cint(activity.get("changed")),
		"top_parties": activity.get("top_parties") or [],
		"recent": activity.get("recent") or [],
	}
	if existing:
		frappe.db.set_value(PART, existing, "evidence_json", json.dumps(evidence))
		_prime_flow(own_part(existing), user)
		return existing
	doc = frappe.get_doc(
		{
			"doctype": PART,
			"person": user,
			"kind": "personal",
			"title": doctype,
			"part_key": key,
			"doctype_name": doctype,
			"status": "draft" if evidence["made"] else "not_backed",
			"evidence_json": json.dumps(evidence),
		}
	)
	doc.flags.ignore_permissions = True  # System Manager-only DocType; the row is the session person's own
	doc.insert()
	_prime_flow(doc, user)
	return doc.name


def _prime_flow(part, user: str) -> None:
	"""Read the DocType's flow into the part. Every step starts as "never" (the agent does
	nothing until she says so), except submit, cancel and approve, which start as "ask" and shows in the timeline with its chooser. Rows she already
	answered stay as they are."""
	flows.overlay_transitions(part, flows.read_flow(part.doctype_name))
	_ensure_nodes(part)
	part.flags.ignore_permissions = True
	part.save()


def _edit_part(work_part: str, edits: dict) -> None:
	part = own_part(work_part)
	part.update({k: v.strip()[:140] for k, v in edits.items()})
	part.save()


def _ensure_nodes(part) -> None:
	"""Default how nodes for each transition the agent prepares (a Draft), when none are set.
	Readiness: ready when every node has a step type, gap when one has none (G5)."""
	have = {n.transition_key for n in part.nodes}
	for row in part.transitions:
		if row.agent_may == "prepare" and row.transition_key not in have and row.state in ("Draft", "Saved"):
			for node_type, step_type in PREPARE_NODES:
				part.append(
					"nodes",
					{"transition_key": row.transition_key, "node_type": node_type, "step_type": step_type},
				)
	for row in part.transitions:
		nodes = [n for n in part.nodes if n.transition_key == row.transition_key]
		if row.agent_may == "never":
			row.readiness = "ready"
		elif not nodes:
			row.readiness = "missing" if row.agent_may == "prepare" else "ready"
		else:
			row.readiness = "ready" if all(n.step_type for n in nodes) else "gap"


def _approver_words(user: str, doctype: str) -> str:
	approvers = ((_profile(user).get("org") or {}).get("approvers") or {}).get(doctype) or {}
	roles = list(approvers.get("workflow") or [])
	for rule in (approvers.get("authorization_rules") or {}).get("rules") or []:
		who = rule.get("approving_user") or rule.get("approving_role")
		if who and who not in roles:
			roles.append(who)
	for approver in approvers.get("department") or []:
		if approver not in roles:
			roles.append(approver)
	return ", ".join(roles)[:280]


def _own_approver(user: str, row) -> str:
	"""Who approves a step the site names no approver for: she does, when the step is hers
	(a plain Draft, Submit, Cancel flow has no "who", or says "You"). "" when it is someone else's."""
	who = (row.who or "").strip().lower()
	if who and who not in ("you", user.lower(), (frappe.utils.get_fullname(user) or "").lower()):
		return ""
	return user


def approver_label(approver: str) -> str:
	"""An allowed person's id shown as their name; any other text stays as it is (never a lookup
	of a user she may not name)."""
	if not approver:
		return ""
	from jarvis.agents import api_agents

	if approver != frappe.session.user and not api_agents.is_user_target(approver):
		return approver
	return frappe.db.get_value("User", approver, "full_name") or approver


def _all_flows_set(doc) -> bool:
	for r in doc.work_parts:
		if not cint(r.included):
			continue
		status = frappe.db.get_value(PART, r.work_part, "status")
		if status not in ("confirmed", "not_backed", "changed"):
			return False
	return True


def _part_doctype(work_part: str) -> str:
	return frappe.db.get_value(PART, work_part, "doctype_name") or ""


def _is_custom(doctype: str) -> bool:
	"""A DocType made on this site (Customize / DocType "custom"), shown with a Custom tag."""
	return bool(frappe.db.exists("DocType", doctype) and frappe.get_meta(doctype).custom)


def _approver_source(user: str, part, approver: str) -> str:
	"""``erpnext`` when the approver is what the site's own Workflow, Authorization Rule or
	Department Approver gave, ``person`` when she typed something else, "" when none."""
	if not (approver or "").strip():
		return ""
	return "erpnext" if approver == _approver_words(user, part.doctype_name) else "person"


def _part_view(work_part: str, included: int, user: str = "") -> dict:
	part = frappe.get_doc(PART, work_part)  # child rows needed; nothing saved
	who = _step_owners(part, user)
	return {
		"chat_only": plan.chat_only(part),
		"work_part": part.name,
		"included": bool(included),
		"title": part.title,
		"kind": part.kind,
		"doctype": part.doctype_name,
		"is_custom": _is_custom(part.doctype_name),
		"status": part.status,
		"flow_source": part.flow_source,
		"workflow": part.workflow or "",
		"evidence": _json(part.evidence_json),
		"transitions": [
			{
				"key": t.transition_key,
				"state": t.state,
				"action": t.action,
				"next_state": t.next_state,
				"who": t.who or "",
				"agent_may": t.agent_may,
				"condition": t.condition or "",
				"approver": t.approver or "",
				"approver_label": approver_label(t.approver or ""),
				"approver_source": _approver_source(user, part, t.approver or ""),
				"readiness": t.readiness,
				**who.get(t.transition_key, _NOT_MINE),
			}
			for t in part.transitions
		],
	}


_NOT_MINE = {"mine": False, "role": "", "back": False, "hidden": True, "revise": False, "words": ""}


def _step_owners(part, user: str) -> dict:
	"""Who does each step of the part, read from the site's flow as it is now (see flows.classify_steps)."""
	if not user:
		return {}
	flow = flows.read_flow(part.doctype_name)
	can_submit = (
		bool(frappe.has_permission(part.doctype_name, "submit", user=user)) if flow["submittable"] else False
	)
	return flows.classify_steps(flow, frappe.get_roles(user), can_submit)


def _agents_covering(user: str, doctypes: set) -> list[dict]:
	"""Her own agents that already link a work part on one of these DocTypes (G9 input)."""
	if not doctypes:
		return []
	mine = frappe.get_list("Jarvis User Agent", filters={"owner": user}, fields=["name", "agent_name"])
	if not mine:
		return []
	part = frappe.qb.DocType(PART)
	link = frappe.qb.DocType("Jarvis User Agent Work Part")
	rows = (
		frappe.qb.from_(link)
		.join(part)
		.on(part.name == link.work_part)
		.select(link.parent, part.doctype_name)
		.where(link.parent.isin([a.name for a in mine]))
		.where(link.parenttype == "Jarvis User Agent")
		.where(part.doctype_name.isin(list(doctypes)))
		.run(as_dict=True)
	)
	hit: dict[str, set] = {}
	for r in rows:
		hit.setdefault(r.parent, set()).add(r.doctype_name)
	names = {a.name: a.agent_name for a in mine}
	return [{"agent": a, "agent_name": names[a], "doctypes": sorted(d)} for a, d in hit.items()]


def _owned_agents(user: str, doctypes: set) -> list[dict]:
	"""Every agent she owns with the DocTypes its linked work parts cover. Those that cover
	this setup's DocTypes come first (``fits``)."""
	mine = frappe.get_list(
		"Jarvis User Agent", filters={"owner": user}, fields=["name", "agent_name"], order_by="creation asc"
	)
	if not mine:
		return []
	part = frappe.qb.DocType(PART)
	link = frappe.qb.DocType("Jarvis User Agent Work Part")
	step = frappe.qb.DocType("Jarvis Work Part Transition")
	rows = (
		frappe.qb.from_(link)
		.join(part)
		.on(part.name == link.work_part)
		.left_join(step)
		.on((step.parent == part.name) & (step.parenttype == PART) & (step.agent_may == "prepare"))
		.select(link.parent, link.routine, part.doctype_name, step.name.as_("prepares"))
		.where(link.parent.isin([a.name for a in mine]))
		.where(link.parenttype == "Jarvis User Agent")
		.run(as_dict=True)
	)
	# covers: DocTypes the agent has a routine or a preparing step for; also: the chat-only rest
	covers: dict[str, set] = {}
	seen: dict[str, set] = {}
	for r in rows:
		seen.setdefault(r.parent, set()).add(r.doctype_name)
		if r.routine or r.prepares:
			covers.setdefault(r.parent, set()).add(r.doctype_name)
	out = [
		{
			"name": a.name,
			"agent_name": a.agent_name,
			"covers": sorted(covers.get(a.name, ())),
			"also": sorted(seen.get(a.name, set()) - covers.get(a.name, set())),
			"fits": bool(seen.get(a.name, set()) & doctypes),
		}
		for a in mine
	]
	return sorted(out, key=lambda o: not o["fits"])
