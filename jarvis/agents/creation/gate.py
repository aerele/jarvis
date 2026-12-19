"""The readiness gate (owner: "no agent with missing or misleading context", M-161 Q4).

HARD checks block Create until fixed. FIX checks never block: they correct a claim and say so
in plain words (the part is marked "not promised" or "helps in chat only"). The test questions
(G10) block Go live, not Create (M-159); see ``create.take_live_check``."""

import json

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents.creation import engine, plan

NEVER_DOS_MIN = 1


def check(setup_doc) -> dict:
	"""Run every check on a setup. Returns ``{passed, hard: [...], fix: [...], info: [...]}``; each
	hard and fix item is ``{id, code, ok, words, message, step}`` (``step`` is the setup step that
	fixes it; an app row also has ``app_connect``). Stores the result on the setup (caller saves)."""
	user = setup_doc.owner_user
	parts = engine.included_parts(setup_doc)
	rows = plan.refresh(setup_doc)  # parts can change outside the setup: judge the plan as it is now
	answers = engine._json(setup_doc.answers_json)
	identity = engine._json(setup_doc.identity_json)
	hard = [
		_g0_basic(user, identity, answers),
		_g6_never(answers),
		_g7_approver(parts),
		_g8_template(setup_doc, identity, answers),
		*_apps_connected(rows),
		*_something_new(setup_doc, parts, rows),
	]
	fix = [
		_g1_purpose(parts),
		_g2_rights(user, parts),
		_g3_data(parts),
		_g5_honest(parts),
		_g9_duplicate(user, parts, answers),
	]
	for item in (*hard, *fix):
		item["step"] = STEP_OF.get(item["id"].split(":")[0], engine.FINAL_STEP)
	passed = all(item["ok"] for item in hard)
	result = {"passed": passed, "hard": hard, "fix": fix, "info": _info(parts)}
	setup_doc.gate_json = json.dumps(result, default=str)
	setup_doc.status = "open" if passed else "gate_failed"
	engine._advance(setup_doc, engine.FINAL_STEP)
	return result


# The setup step (1 About you, 2 Your day, 3 Your workflows, 4 Start from, 5 Name and rules,
# 6 Final check) where a person fixes each check.
STEP_OF = {
	"NEW": 3,
	"G0": 5,
	"G1": 3,
	"G6": 5,
	"G7": 3,
	"G8": 4,
	"APPS": 6,
	"G2": 3,
	"G3": 2,
	"G5": 3,
	"G9": 2,
}


def _item(check_id: str, ok: bool, words: str, quiet: bool = False) -> dict:
	"""``quiet`` marks an ok row that says nothing worth showing: the screen hides it."""
	item = {"id": check_id, "code": check_id, "ok": bool(ok), "words": words, "message": words}
	if quiet:
		item["quiet"] = True
	return item


def _info(parts: list) -> list[dict]:
	"""What it will not do yet: work parts and steps that help in chat only, with the reason."""
	out = []
	for p in parts:
		if plan.chat_only(p):
			out.append(
				{
					"message": _("{0}: helps in chat only, because {1}.").format(
						p.title, plan.chat_only_reason(p)
					)
				}
			)
			continue
		for t in p.transitions:
			if t.agent_may == "prepare" and t.readiness == "gap":
				out.append(
					{
						"message": _("{0}: {1} helps in chat only, it has no routine step yet.").format(
							p.title, t.action
						)
					}
				)
			elif t.agent_may == "ask":
				out.append(
					{
						"message": _("{0}: {1} is only asked about in chat, not prepared.").format(
							p.title, t.action
						)
					}
				)
	return out


def _something_new(setup_doc, parts: list, rows: list) -> list[dict]:
	"""Add-to: at least one new routine, or a work part the agent does not have yet (hard)."""
	target = plan.existing_routines(setup_doc)
	if not target["agent_name"]:
		return []
	new_rows = [r for r in rows if not r.get("existing")]
	new_parts = [p for p in parts if p.name not in target["linked"]]
	if new_rows or new_parts:
		return []
	return [
		_item("NEW", False, _("Nothing new to add. {0} already does this work.").format(target["agent_name"]))
	]


def _apps_connected(rows: list) -> list[dict]:
	"""Every app an ENABLED plan row needs is signed in for the owner (hard)."""
	needed = plan.enabled_apps(rows)
	if not needed:
		return [_item("APPS", True, _("No app sign-in is needed."), quiet=True)]
	missing = plan.missing_apps(rows)
	if not missing:
		return [_item("APPS", True, _("Every app it needs is connected."))]
	out = []
	for app in missing:
		link = plan.app_connect(app)
		users = [r["title"] for r in rows if r.get("enabled") and app in (r.get("apps") or [])]
		words = (
			_("Connect {0}: {1} needs it.") if len(users) == 1 else _("Connect {0}: {1} need it.")
		).format(link["label"], ", ".join(users))
		item = _item(f"APPS:{app}", False, words)
		item["app_connect"] = link
		out.append(item)
	return out


# -- HARD ---------------------------------------------------------------------- #
def _g0_basic(user: str, identity: dict, answers: dict) -> dict:
	"""Name given and free, under the agent limit. Adding to her own agent makes no new one."""
	from jarvis.agents import agent_names
	from jarvis.chat import user_agents

	if answers.get("add_to"):
		return _item("G0", True, _("The work is added to an agent you already have."), quiet=True)

	name = (identity.get("agent_name") or "").strip()
	if not name:
		return _item("G0", False, _("Give the agent a name."))
	try:
		agent_names.require_free(name, user)
	except frappe.ValidationError as e:
		return _item("G0", False, str(e))
	owned = frappe.db.count("Jarvis User Agent", {"owner": user})
	if owned >= user_agents.MAX_PER_OWNER:
		return _item(
			"G0", False, _("You already have {0} agents, the most one person can have.").format(owned)
		)
	return _item("G0", True, _("Name and limit are fine."))


def _g1_purpose(parts: list) -> dict:
	helps = [p for p in parts if any(t.agent_may != "never" for t in p.transitions)]
	if not helps:
		# Never blocks: an agent with no step still works in chat (no routines).
		return _item("G1", False, _("Your agent has no step to help with yet."))
	return _item("G1", True, _("It helps with: {0}.").format(", ".join(p.title for p in helps)))


def _g6_never(answers: dict) -> dict:
	if answers.get("add_to"):
		return _item("G6", True, _("The agent keeps its own rules."), quiet=True)
	never = answers.get("never") or []
	if len(never) < NEVER_DOS_MIN or not answers.get("never_confirmed"):
		return _item("G6", False, _("Confirm what the agent must never do."))
	return _item("G6", True, _("Never rules confirmed"))


def _g7_approver(parts: list) -> dict:
	missing = [
		f"{p.title}: {t.action}"
		for p in parts
		for t in p.transitions
		if t.agent_may == "prepare" and not (t.approver or "").strip()
	]
	if missing:
		return _item("G7", False, _("Say who approves: {0}.").format("; ".join(missing[:5])))
	return _item("G7", True, _("Every step the agent prepares has an approver."))


def _g8_template(setup_doc, identity: dict, answers: dict) -> dict:
	"""Every template blank answered (``use.missing``) and no make problem (``use.problems``)."""
	if not setup_doc.template:
		return _item("G8", True, _("No template: nothing to fill."), quiet=True)
	from jarvis.agents import builder_template_use

	spec = {
		"agent_name": identity.get("agent_name") or "",
		"template": {"use": setup_doc.template, "answers": answers.get("template") or {}},
	}
	try:
		use = builder_template_use.Use.build(setup_doc.owner_user, spec, need_answers=True)
	except (frappe.ValidationError, frappe.PermissionError) as e:
		return _item("G8", False, str(e))
	if use.missing:
		return _item("G8", False, _("Answer the template questions: {0}.").format(", ".join(use.missing)))
	if use.problems:
		return _item("G8", False, "; ".join(p[1] for p in use.problems[:3]))
	return _item("G8", True, _("Every template question is answered."))


# -- FIX ----------------------------------------------------------------------- #
def _g2_rights(user: str, parts: list) -> dict:
	"""Her roles allow each step the agent helps with; the agent never has more rights (M-114)."""
	lacking = []
	for p in parts:
		for t in p.transitions:
			if t.agent_may == "never":
				continue
			ptype = (
				"create" if t.state in ("Draft", "Saved") else "submit" if t.action == "Submit" else "write"
			)
			if not frappe.has_permission(p.doctype_name, ptype, user=user):
				lacking.append(f"{p.title}: {t.action}")
	if lacking:
		return _item(
			"G2",
			False,
			_("You cannot do these, so the agent will not either: {0}.").format("; ".join(lacking[:5])),
		)
	return _item("G2", True, _("Your roles allow every step."))


def _g3_data(parts: list) -> dict:
	empty = [p.title for p in parts if cint((engine._json(p.evidence_json)).get("made")) == 0]
	if empty:
		return _item(
			"G3", False, _("No records of yours found, so not promised yet: {0}.").format(", ".join(empty))
		)
	return _item("G3", True, _("Your records back every work part."))


def _g5_honest(parts: list) -> dict:
	gaps = [
		f"{p.title}: {t.action}"
		for p in parts
		for t in p.transitions
		if t.agent_may != "never" and t.readiness == "gap"
	]
	if gaps:
		return _item(
			"G5", False, _("These steps help in chat only for now: {0}.").format("; ".join(gaps[:5]))
		)
	return _item("G5", True, _("Every step it helps with can run."))


def _g9_duplicate(user: str, parts: list, answers: dict) -> dict:
	if answers.get("add_to"):
		return _item("G9", True, _("The work is added to an agent you already have."), quiet=True)
	covering = engine._agents_covering(user, {p.doctype_name for p in parts})
	if covering:
		names = ", ".join(c["agent_name"] for c in covering)
		return _item("G9", False, _("You already have an agent for some of this work: {0}.").format(names))
	return _item("G9", True, _("No agent of yours does this yet."))
