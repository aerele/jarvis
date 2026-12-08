"""An agent's own skills: the rows of ``Jarvis User Agent.own_skills``.

Each row is the agent's own COPY of a skill (name, one-line description, Markdown body).
A copy of a Jarvis skill is made once, from a skill the person may read; later edits to
the Jarvis skill do not change it. The push sends the rows as ``skills`` (``own-<name>``)
and ``skill_files`` (wire contract plans/2026-12-05-own-skills-wire-contract.md).
"""

import re

import frappe
from frappe import _

from jarvis.agents import card, contract

AGENT = "Jarvis User Agent"
CHILD = "Jarvis User Agent Skill"
SKILL = "Jarvis Custom Skill"
FIELD = "own_skills"

# The longest name (the wire slug is ``own-`` + name, at most MAX_SKILL_NAME).
MAX_NAME = contract.MAX_SKILL_NAME - len(contract.OWN_SKILL_PREFIX)
_SEPARATORS = re.compile(r"[\s_]+")
_STRAY = re.compile(r"[^a-z0-9-]")
_DASHES = re.compile(r"-{2,}")
# A leading YAML block: a first line of ``---`` up to the next line of ``---``.
_FRONT_MATTER = re.compile(r"\A---[ \t]*\r?\n.*?\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


def strip_front_matter(text: str) -> str:
	"""``text`` without a leading YAML front matter block (fleet writes its own)."""
	return _FRONT_MATTER.sub("", text.lstrip(), count=1)


def slugify(name) -> str:
	"""Lowercase, spaces and ``_`` to ``-``, every other stray character dropped."""
	text = _SEPARATORS.sub("-", str(name or "").strip().lower())
	return _DASHES.sub("-", _STRAY.sub("", text)).strip("-")


def slug_of(name: str) -> str:
	return contract.OWN_SKILL_PREFIX + name


def clean_row(item: dict) -> dict:
	"""``{skill_name, description, body, copied_from}`` for one skill, checked and tidied.
	Raises a plain sentence naming the skill when something is wrong."""
	raw_name = item.get("skill_name") or item.get("name") or ""
	name = slugify(raw_name)
	if not name:
		frappe.throw(_("Every skill needs a name, with letters or digits."))
	if len(name) > MAX_NAME:
		frappe.throw(_("The skill name {0} is too long: at most {1} characters.").format(name, MAX_NAME))
	description = " ".join(str(item.get("description") or "").split())
	if not description:
		frappe.throw(_("The skill {0} needs a one-line description.").format(name))
	if len(description) > contract.MAX_OWN_SKILL_DESCRIPTION:
		frappe.throw(
			_("The description of the skill {0} is too long: at most {1} characters.").format(
				name, contract.MAX_OWN_SKILL_DESCRIPTION
			)
		)
	body = strip_front_matter(str(item.get("body") or "")).strip()
	if not body:
		frappe.throw(_("The skill {0} needs its instructions.").format(name))
	if len(body) > contract.MAX_OWN_SKILL_BODY:
		frappe.throw(
			_("The instructions of the skill {0} are too long: at most {1} characters.").format(
				name, contract.MAX_OWN_SKILL_BODY
			)
		)
	return {
		"skill_name": name,
		"description": description,
		"body": body,
		"copied_from": item.get("copied_from") or None,
	}


def check_set(rows: list[dict]) -> None:
	"""The rules on the whole list: no duplicate, at most 20 (``MAX_OWN_SKILLS``), a bounded total."""
	names = [r["skill_name"] for r in rows]
	dupes = sorted({n for n in names if names.count(n) > 1})
	if dupes:
		frappe.throw(_("Two skills are named {0}. Give each skill its own name.").format(", ".join(dupes)))
	if len(rows) > contract.MAX_OWN_SKILLS:
		frappe.throw(_("An agent can have at most {0} skills.").format(contract.MAX_OWN_SKILLS))
	if sum(len(r["body"]) for r in rows) > contract.MAX_OWN_SKILLS_BODY_TOTAL:
		frappe.throw(
			_("The skills of one agent can hold at most {0} characters in all.").format(
				contract.MAX_OWN_SKILLS_BODY_TOTAL
			)
		)


def rows_from(value: list, kept: list | None = None) -> list[dict]:
	"""The checked rows for the ``skills`` card value (a list the person confirmed).

	An item is ``{name, description, body, copied_from?}``. A plain name (the older card
	shape) means: keep the agent's skill of that name, else copy the Jarvis skill of that
	name. An object that names ``copied_from`` and leaves out the text copies the text
	from that Jarvis skill. Reading a Jarvis skill goes through ``frappe.get_list``, so
	only skills the session user may read can be copied. ``kept``: the agent's rows now."""
	have = {
		r.get("skill_name"): (r.as_dict() if hasattr(r, "as_dict") else dict(r)) for r in kept or []
	}
	rows = [clean_row(_row_for(item, have)) for item in value]
	rows = _drop_exact_repeats(rows)
	check_set(rows)
	return rows


def _drop_exact_repeats(rows: list[dict]) -> list[dict]:
	"""A model may name the same skill twice: an exact repeat is dropped, while two
	different skills under one name still fail ``check_set``."""
	seen: set[tuple] = set()
	out = []
	for r in rows:
		key = (r.get("skill_name"), r.get("description"), r.get("body"))
		if key not in seen:
			seen.add(key)
			out.append(r)
	return out


def _row_for(item, have: dict) -> dict:
	if isinstance(item, str):
		name = slugify(item)
		if name in have:
			return dict(have[name])
		return copy_of(name=item)
	if not isinstance(item, dict):
		frappe.throw(_("Each skill needs a name, a description and its instructions."))
	name = item.get("name") or item.get("skill_name")
	stored = have.get(slugify(name)) or {}
	row = {
		"skill_name": name,
		"description": item.get("description") or stored.get("description"),
		"body": item.get("body") or stored.get("body"),
		"copied_from": item.get("copied_from") or stored.get("copied_from"),
	}
	if not row["copied_from"] or row["copied_from"] == stored.get("copied_from"):
		return row  # nothing to read: typed by the person, or the copy the agent already holds
	copy = copy_of(docname=row["copied_from"])  # the person must be able to read it
	return {
		**row,
		"description": row["description"] or copy["description"],
		"body": row["body"] or copy["body"],
		"copied_from": copy["copied_from"],
	}


def copy_of(*, name: str | None = None, docname: str | None = None) -> dict:
	"""A copy of the enabled Jarvis skill the session user may read (not one an admin holds).

	``docname``: the skill's DocType name, else its ``skill_name`` (``find_skills`` and
	``get_skill`` show the model only that, so ``copied_from`` usually carries it). ``name``: a
	``skill_name``. The stored ``copied_from`` is always the DocType name. Missing, unreadable
	and held skills get the same sentence."""
	skill = (_readable_skill({"name": docname}) if docname else None) or _readable_skill(
		{"skill_name": slugify(name or docname)}
	)
	if not skill:
		frappe.throw(_("The skill {0} is not on this site, or you cannot read it.").format(docname or name))
	return {
		"skill_name": skill.skill_name,
		"description": " ".join((skill.description or "").split())[: contract.MAX_OWN_SKILL_DESCRIPTION],
		"body": (skill.instructions or "").strip(),
		"copied_from": skill.name,
	}


def _readable_skill(match: dict):
	"""The enabled skill matching ``match`` that the session user may read (``get_list``),
	or None; None too when an admin holds it.

	By ``skill_name`` more than one can be readable (shared names are unique, but a person's own
	skill may share its name with a shared one, and a System Manager reads everyone's): the
	person's own comes first, then the oldest by ``creation`` and ``name``, a stable order, so
	the same request always copies the same skill. The hold is checked on the skill picked
	(``card.held_skill_names`` by its name, as everywhere a skill is offered): a held name is
	refused, never swapped for another skill of that name."""
	slug = match.get("skill_name")
	if "skill_name" in match and not slug:
		return None
	found = frappe.get_list(
		SKILL,
		filters={"enabled": 1, **match},
		fields=["name", "owner", "skill_name", "description", "instructions"],
		order_by="creation asc, name asc",
		limit_page_length=20,
	)
	if not found:
		return None
	skill = next((s for s in found if s.owner == frappe.session.user), found[0])
	if card.held_skill_names([skill.skill_name]):
		return None
	return skill


def validate_rows(doc) -> None:
	"""Controller check: tidy every row in place, then the rules on the whole list."""
	rows = [clean_row(r.as_dict()) for r in doc.get(FIELD) or []]
	check_set(rows)
	for row, clean in zip(doc.get(FIELD) or [], rows, strict=True):
		row.update({k: clean[k] for k in ("skill_name", "description", "body")})


def signature(rows) -> list[tuple]:
	"""What a push of ``rows`` would carry, to tell whether the skills changed."""
	return [(r.get("skill_name"), r.get("description"), r.get("body")) for r in rows or []]


def names_of(doc) -> list[str]:
	return [r.skill_name for r in doc.get(FIELD) or []]


def files_by_agent(parents: list[str]) -> dict[str, list[dict]]:
	"""``{agent docname: [{skill_name, description, body}]}`` in row order, one query."""
	if not parents:
		return {}
	table = frappe.qb.DocType(CHILD)
	rows = (
		frappe.qb.from_(table)
		.select(table.parent, table.skill_name, table.description, table.body)
		.where((table.parent.isin(parents)) & (table.parenttype == AGENT) & (table.parentfield == FIELD))
		.orderby(table.parent)
		.orderby(table.idx)
		.run(as_dict=True)
	)
	grouped: dict[str, list[dict]] = {}
	for row in rows:
		grouped.setdefault(row.parent, []).append(
			{"skill_name": row.skill_name, "description": row.description, "body": row.body}
		)
	return grouped


def push_keys(row) -> dict:
	"""``skills`` (``own-`` names) and ``skill_files`` for the push, or ``{}`` for an agent
	with none. ``row``: a stored row carrying ``own_skills`` (``files_by_agent``) or a document."""
	skills = list(row.get(FIELD) or [])
	if not skills:
		return {}
	return {
		"skills": [slug_of(r.get("skill_name")) for r in skills],
		"skill_files": [
			{"slug": slug_of(r.get("skill_name")), "description": r.get("description"), "body": r.get("body")}
			for r in skills
		],
	}
