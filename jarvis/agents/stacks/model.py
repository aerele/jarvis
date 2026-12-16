"""The one shape every stack takes in code: a card plus its files (design 2b).

A stack is ``{"card": <stack.json as a dict>, "files": {<path>: <text>}}``. An Aerele stack
comes from a folder (``from_folder``), a site stack from its ``Jarvis Agent Stack`` row
(``from_doc``); lint (``jarvis.agents.stacks.lint``) and the frozen ``Jarvis Agent Stack
Version`` snapshot both use this shape, so the checks and the copy an agent pins are the same
for both kinds. ``meta/`` is never read: it never ships to an agent.

Pure Python apart from ``from_doc``'s child rows, which the caller passes in.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

from jarvis.agents import contract
from jarvis.agents.stacks import semver

# G2 (inventory gap, ASSUMED by the orchestrator): stacks compare ``needs.jarvis`` against a
# framework version. Its home is ``jarvis/agents/contract.py`` (track D owns that file), so
# it lives here until the orchestrator moves it; keep the two equal when it does.
from jarvis.agents.contract import FRAMEWORK_VERSION  # noqa: F401 (one definition, in contract.py)

AERELE = "aerele"
SITE = "site"
KINDS = (AERELE, SITE)
# ``jarvis-`` is reserved for the base frame; ``aerele.`` only Aerele publishes.
RESERVED_NAME_PREFIX = "jarvis-"
STACK_ID_RE = re.compile(r"^(aerele|site)\.([a-z0-9]+(?:-[a-z0-9]+)*)$")
# The longest stack name part (``site.<name>``) a new site stack gets, so its skill slugs
# keep room for a skill name (ASSUMED: the design gives only the 64-character slug cap).
MAX_STACK_NAME = 24
STACK_SKILL_PREFIX = "stk-"

# Caps (M-123 SQ5, SQ6; design 2b, 2g).
MAX_SKILLS = 8
MAX_PRINCIPLES = 400
MAX_PRINCIPLES_PER_AGENT = 1200
MAX_SETTINGS = 3
MAX_DESCRIPTION = 200
MAX_NAME = 80
MAX_SKILL_DESCRIPTION = contract.MAX_OWN_SKILL_DESCRIPTION
MAX_SKILL_BODY = contract.MAX_OWN_SKILL_BODY
MAX_SKILL_LINES = 500
MAX_PLAYBOOKS = 20
MIN_GOLDEN = 3
SETTING_TYPES = ("number", "text", "boolean")
SETTING_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
PLAYBOOK_KEY_RE = re.compile(r"^[a-z0-9]+(?:[-_][a-z0-9]+)*$")

STACK_JSON = "stack.json"
PRINCIPLES = "principles.md"
SKILLS_DIR = "skills"
SKILL_FILE = "SKILL.md"
PLAYBOOKS_DIR = "playbooks"
GOLDEN = "evals/golden.jsonl"
META_DIR = "meta"
# A folder file bigger than this is not read (a stack is text, never data).
MAX_FILE_BYTES = 200_000
_TEXT_SUFFIXES = (".json", ".md", ".jsonl", ".txt")
# A leading YAML block: ``---`` up to the next ``---``.
_FRONT_MATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_YAML_LINE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*):[ \t]*(.*)$")


# --------------------------------------------------------------------------- #
# names
# --------------------------------------------------------------------------- #
def split_id(stack_id) -> tuple[str, str] | None:
	"""``(kind, name)`` of ``aerele.<name>`` or ``site.<name>``, or None."""
	match = STACK_ID_RE.match(stack_id) if isinstance(stack_id, str) else None
	return (match.group(1), match.group(2)) if match else None


def stack_key(stack_id) -> str:
	"""The stack's ONE-segment key on the wire (contract 1.70 ``STACK_KEY_RE``: lower-case
	letters and digits only): the name after ``aerele.`` or ``site.`` without its hyphens, so
	``site.collections-tone`` is ``collectionstone``. Fleet counts the 8-per-stack cap by this
	key, so it must not hold a hyphen. An Aerele stack and a site copy with the same name, or
	``site.a-b`` and ``site.ab``, share a key: one agent never gets both (``pins``)."""
	parts = split_id(stack_id)
	name = parts[1] if parts else str(stack_id or "")
	# An Aerele stack's key starts with ``aerele``, and ``store.new_stack_id`` never gives a site
	# stack such a key, so a site stack can never share a skill slug with (or shadow) an Aerele one.
	key = name.replace("-", "")
	return f"{AERELE}{key}" if parts and parts[0] == AERELE else key


def skill_slug(stack_id: str, skill: str) -> str:
	"""The file name an agent gets for a stack skill: ``stk-<key>-<skill>`` (``stack_key``)."""
	return f"{STACK_SKILL_PREFIX}{stack_key(stack_id)}-{skill}"


def slug_ok(slug: str) -> bool:
	return contract.skill_name_ok(slug)


# --------------------------------------------------------------------------- #
# skill files
# --------------------------------------------------------------------------- #
def skill_path(name: str) -> str:
	return f"{SKILLS_DIR}/{name}/{SKILL_FILE}"


def render_skill(name: str, description: str, body: str) -> str:
	"""A ``SKILL.md`` in the Agent Skills format: front matter ``name`` and ``description``."""
	return f"---\nname: {name}\ndescription: {json.dumps(description, ensure_ascii=False)}\n---\n{body}\n"


def parse_skill(text: str) -> tuple[dict, str] | None:
	"""``(front matter, body)`` of a ``SKILL.md``, or None when it has no readable front
	matter. Reads plain ``key: value`` lines (a quoted value is unquoted); anything else in
	the block is kept as text."""
	match = _FRONT_MATTER.match((text or "").lstrip("﻿"))
	if not match:
		return None
	meta: dict[str, str] = {}
	for line in match.group(1).splitlines():
		found = _YAML_LINE.match(line.rstrip())
		if not found:
			continue
		key, value = found.group(1), found.group(2).strip()
		if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
			try:
				value = json.loads(value) if value[0] == '"' else value[1:-1]
			except ValueError:
				value = value[1:-1]
		meta[key] = value
	return meta, text[match.end() :].strip()


# --------------------------------------------------------------------------- #
# loading
# --------------------------------------------------------------------------- #
def from_folder(root) -> dict:
	"""A stack read from a folder: ``stack.json`` as the card (``None`` when it is missing or
	not a JSON object) and every text file outside ``meta/``. Never follows a link out of
	the folder."""
	base = Path(root).resolve()
	files: dict[str, str] = {}
	for path in sorted(base.rglob("*")):
		if not path.is_file() or path.is_symlink() or path.suffix not in _TEXT_SUFFIXES:
			continue
		rel = path.relative_to(base).as_posix()
		if rel.split("/", 1)[0] == META_DIR or path.stat().st_size > MAX_FILE_BYTES:
			continue
		files[rel] = path.read_text(encoding="utf-8", errors="replace")
	card = None
	if STACK_JSON in files:
		try:
			card = json.loads(files.pop(STACK_JSON))
		except ValueError:
			card = None
	return {"card": card if isinstance(card, dict) else None, "files": files}


def from_doc(doc, *, version: str | None = None) -> dict:
	"""A site stack from its ``Jarvis Agent Stack`` row (a Document or a dict carrying the
	child rows ``skills`` and ``playbooks``). ``version`` is the number the card carries:
	the one being published, or the stored one."""
	skills = [dict(r.as_dict() if hasattr(r, "as_dict") else r) for r in doc.get("skills") or []]
	playbooks = [dict(r.as_dict() if hasattr(r, "as_dict") else r) for r in doc.get("playbooks") or []]
	files: dict[str, str] = {}
	for row in skills:
		files[skill_path(row.get("skill_name") or "")] = render_skill(
			row.get("skill_name") or "", row.get("description") or "", row.get("body") or ""
		)
	principles = (doc.get("principles") or "").strip()
	if principles:
		files[PRINCIPLES] = principles
	paths = []
	for row in playbooks:
		path = f"{PLAYBOOKS_DIR}/{row.get('playbook_key') or ''}.json"
		paths.append(path)
		files[path] = _as_text(row.get("playbook_json"))
	card = {
		"id": doc.get("stack_id"),
		"name": doc.get("stack_name"),
		"description": doc.get("description") or "",
		"version": version or doc.get("version") or semver.FIRST,
		"author": doc.get("owner"),
		"needs": _json(doc.get("needs_json"), {}),
		"tools": _json(doc.get("tools_json"), []),
		"skills": [r.get("skill_name") for r in skills],
		"playbooks": paths,
		"settings": _json(doc.get("settings_json"), []),
	}
	if principles:
		card["principles"] = PRINCIPLES
	if doc.get("forked_from"):
		card["forked_from"] = doc.get("forked_from")
	return {"card": card, "files": files}


def _json(raw, default):
	if raw is None or (isinstance(raw, str) and not raw.strip()):
		return default
	if isinstance(raw, str):
		try:
			return json.loads(raw)
		except ValueError:
			return raw  # lint reports the bad value
	return raw


def _as_text(raw) -> str:
	if isinstance(raw, str):
		return raw
	return json.dumps(raw if raw is not None else {}, indent=1, sort_keys=True, ensure_ascii=False)


# --------------------------------------------------------------------------- #
# reading parts of a stack
# --------------------------------------------------------------------------- #
def card_of(stack: dict) -> dict:
	card = stack.get("card") if isinstance(stack, dict) else None
	return card if isinstance(card, dict) else {}


def skills_of(stack: dict) -> list[dict]:
	"""``[{name, description, body, path}]`` for every skill the card lists whose file reads."""
	files = stack.get("files") or {}
	out = []
	for name in card_of(stack).get("skills") or []:
		if not isinstance(name, str):
			continue
		parsed = parse_skill(files.get(skill_path(name)) or "")
		if parsed is None:
			continue
		meta, body = parsed
		out.append(
			{
				"name": name,
				"description": meta.get("description") or "",
				"body": body,
				"path": skill_path(name),
			}
		)
	return out


def principles_of(stack: dict) -> str:
	path = card_of(stack).get("principles")
	if not isinstance(path, str):
		return ""
	return (stack.get("files") or {}).get(path, "").strip()


def playbooks_of(stack: dict) -> list[tuple[str, dict | None]]:
	"""``[(path, playbook or None when it is not a JSON object)]`` in card order."""
	files = stack.get("files") or {}
	out = []
	for path in card_of(stack).get("playbooks") or []:
		if not isinstance(path, str):
			continue
		try:
			value = json.loads(files.get(path) or "")
		except ValueError:
			value = None
		out.append((path, value if isinstance(value, dict) else None))
	return out


def cost_of(stack: dict) -> dict:
	"""What the stack adds to each chat turn (the card's ``cost``, design 2b). ASSUMED formula:
	the skill list costs one token per 4 characters of ``<slug>: <description>`` lines; the
	rules are counted in characters, as their cap is."""
	stack_id = card_of(stack).get("id") or ""
	chars = sum(len(skill_slug(stack_id, s["name"])) + len(s["description"]) + 4 for s in skills_of(stack))
	return {"skill_list_tokens": math.ceil(chars / 4), "principles_chars": len(principles_of(stack))}


def snapshot(stack: dict) -> dict:
	"""The frozen copy a ``Jarvis Agent Stack Version`` stores: the card (with its cost) and the
	files an agent may get."""
	card = dict(card_of(stack))
	card["cost"] = cost_of(stack)
	return {"card": card, "files": dict(stack.get("files") or {})}


def changes_between(old: dict | None, new: dict) -> list[str]:
	"""Plain lines that say what a new version changes, for "Update available" (M-126)."""
	if not old:
		return ["First version."]
	lines: list[str] = []
	before = {s["name"]: s for s in skills_of(old)}
	after = {s["name"]: s for s in skills_of(new)}
	for name in after:
		if name not in before:
			lines.append(f"New skill: {name}.")
		elif (before[name]["description"], before[name]["body"]) != (
			after[name]["description"],
			after[name]["body"],
		):
			lines.append(f"Changed skill: {name}.")
	lines += [f"Removed skill: {name}." for name in before if name not in after]
	if principles_of(old) != principles_of(new):
		lines.append("The rules changed." if principles_of(new) else "The rules were removed.")
	old_books, new_books = dict(playbooks_of(old)), dict(playbooks_of(new))
	for path, book in new_books.items():
		label = _playbook_label(path, book)
		if path not in old_books:
			lines.append(f"New routine: {label}.")
		elif old_books[path] != book:
			lines.append(f"Changed routine: {label}.")
	lines += [
		f"Removed routine: {_playbook_label(p, b)}." for p, b in old_books.items() if p not in new_books
	]
	old_card, new_card = card_of(old), card_of(new)
	tools_before, tools_after = set(old_card.get("tools") or []), set(new_card.get("tools") or [])
	if tools_after - tools_before:
		lines.append("New tools: {0}.".format(", ".join(sorted(tools_after - tools_before))))
	if tools_before - tools_after:
		lines.append("Tools no longer used: {0}.".format(", ".join(sorted(tools_before - tools_after))))
	if (old_card.get("settings") or []) != (new_card.get("settings") or []):
		lines.append("The install questions changed.")
	if (old_card.get("needs") or {}) != (new_card.get("needs") or {}):
		lines.append("What it needs changed.")
	if (old_card.get("description") or "") != (new_card.get("description") or ""):
		lines.append("The description changed.")
	return lines or ["No change to what the agent gets."]


def _playbook_label(path: str, book: dict | None) -> str:
	title = book.get("title") if isinstance(book, dict) else None
	return (
		title if isinstance(title, str) and title.strip() else path.rsplit("/", 1)[-1].removesuffix(".json")
	)
