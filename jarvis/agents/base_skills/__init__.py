"""The J-Stack core base skills (BASE-9): short how-to files every user agent gets beside its
own skills, pushed as ``base-<name>`` (contract 1.72, capability ``user_agent_skill_prefixes``).

Each skill is ``<name>/SKILL.md`` in this folder: a front matter block with ``name``,
``description`` (one line: WHEN to use it) and ``tools`` (the Jarvis tools its text names,
comma separated, may be empty), then the Markdown body. The body is what the push sends;
fleet writes its own front matter.

Gating rule (base design section 6, "a skill follows its tools"): an agent gets a skill only
when every tool in its ``tools`` line is in the agent's effective tool list. So a skill never
tells an agent to use a tool it lacks: a narrowed or Custom agent simply does not get it, and
``teamwork`` comes with ``ask_agent`` (BASE-12), which an agent has while its Teammates setting
names someone to ask. The tests scan every body for tool names and check each one is declared.

The site switch ``jarvis_agent_base_skills`` in site config turns delivery off without a
deploy (default on). This module imports no Frappe at load, so the files can be checked
without a site.
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass
from pathlib import Path

from jarvis.agents import contract

DIR = Path(__file__).parent
CONF_KEY = "jarvis_agent_base_skills"
PREFIX = contract.BASE_SKILL_PREFIX
# The order of the push, and the order of priority when an agent has no room for them all
# (the always-on skills first, then reading, then changing, then the add-on ones).
ORDER = (
	"missing-facts",
	"handle-errors",
	"money-and-dates",
	"find-erp-data",
	"document-state",
	"drafting",
	"workflow",
	"chat-blocks",
	"company-knowledge",
	"teamwork",
)
# A soft size for a base skill; the wire cap is ``contract.MAX_OWN_SKILL_BODY``.
TARGET_BODY = 3000
_FRONT_MATTER = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*\n", re.DOTALL)
_TOOL_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_OFF = {"0", "false", "no", "off"}


@dataclass(frozen=True)
class BaseSkill:
	name: str
	description: str
	tools: tuple[str, ...]
	body: str

	@property
	def slug(self) -> str:
		return PREFIX + self.name

	def wire(self) -> dict:
		"""The push shape (``merge_skill_files``)."""
		return {"slug": self.slug, "description": self.description, "body": self.body}


def parse(text: str, folder: str) -> BaseSkill:
	"""One SKILL.md, checked. Raises ValueError naming the folder when a rule is broken."""
	m = _FRONT_MATTER.match(text.replace("\r\n", "\n"))
	if not m:
		raise ValueError(f"base skill {folder}: needs a front matter block")
	meta: dict[str, str] = {}
	for line in m.group(1).splitlines():
		key, sep, value = line.partition(":")
		if not sep or not key.strip():
			raise ValueError(f"base skill {folder}: bad front matter line {line!r}")
		meta[key.strip()] = value.strip()
	name = meta.get("name", "")
	if name != folder:
		raise ValueError(f"base skill {folder}: name {name!r} must match its folder")
	if not contract.skill_name_ok(PREFIX + name):
		raise ValueError(f"base skill {folder}: {PREFIX + name!r} is not a valid skill name")
	description = meta.get("description", "")
	if not description or len(description) > contract.MAX_OWN_SKILL_DESCRIPTION:
		raise ValueError(
			f"base skill {folder}: needs a one-line description of at most "
			f"{contract.MAX_OWN_SKILL_DESCRIPTION} characters"
		)
	tools = tuple(t.strip() for t in meta.get("tools", "").split(",") if t.strip())
	bad = [t for t in tools if not _TOOL_RE.fullmatch(t)]
	if bad or len(set(tools)) != len(tools):
		raise ValueError(f"base skill {folder}: bad or repeated tools {bad or tools}")
	body = text.replace("\r\n", "\n")[m.end() :].strip() + "\n"
	if not body.strip() or len(body) > contract.MAX_OWN_SKILL_BODY:
		raise ValueError(f"base skill {folder}: body must hold 1 to {contract.MAX_OWN_SKILL_BODY} characters")
	return BaseSkill(name=name, description=description, tools=tools, body=body)


def load() -> tuple[BaseSkill, ...]:
	"""Every base skill, in order. From the ``jarvis-agent-base`` folder when the site names one
	(``content_bundle``) and every file in it passes ``parse``; otherwise, and on ANY problem
	with the folder, the copy this app ships (``_load_app``): an agent never loses its base
	skills to a bad bundle. Raises ValueError / OSError only when the app's own copy is broken."""
	from jarvis.agents import content_bundle

	folder = content_bundle.base_dir()
	if folder is not None:
		try:
			return _load_bundle(str(folder), content_bundle.signature(folder))
		except (OSError, ValueError, KeyError, TypeError) as exc:
			import frappe

			frappe.logger("jarvis").warning(f"base bundle {folder} not used, the app's copy is: {exc}")
	return _load_app()


def source() -> tuple[str, str | None]:
	"""``("bundle", version)`` when ``load`` reads the base folder, else ``("app", None)``."""
	from jarvis.agents import content_bundle

	folder = content_bundle.base_dir()
	if folder is not None:
		try:
			_load_bundle(str(folder), content_bundle.signature(folder))
			return "bundle", _bundle_card(folder)["version"]
		except (OSError, ValueError, KeyError, TypeError):
			pass
	return "app", None


def _bundle_card(folder) -> dict:
	import json

	card = json.loads((Path(folder) / "base.json").read_text(encoding="utf-8"))
	order, version = card.get("order"), card.get("version")
	if not isinstance(order, list) or not all(isinstance(n, str) for n in order):
		raise ValueError("base.json needs an order list")
	if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
		raise ValueError("base.json needs a version like 1.0.0")
	return card


@functools.lru_cache(maxsize=4)
def _load_bundle(folder: str, _signature: tuple) -> tuple[BaseSkill, ...]:
	"""The skills of a base folder, all or nothing: the folders and the card's order must be
	the same set, and every file must pass ``parse``. Kept until a file in the folder changes."""
	root = Path(folder)
	order = _bundle_card(root)["order"]
	folders = sorted(p.parent.name for p in (root / "skills").glob("*/SKILL.md"))
	if sorted(order) != folders or len(set(order)) != len(order):
		raise ValueError(f"base skills on disk {folders} do not match the order {sorted(order)}")
	return tuple(
		parse((root / "skills" / name / "SKILL.md").read_text(encoding="utf-8"), name) for name in order
	)


@functools.cache
def _load_app() -> tuple[BaseSkill, ...]:
	"""The skills this app ships, in ``ORDER``, read once per process. Raises ValueError when a
	file breaks a rule or the folder and ``ORDER`` disagree, OSError when a file cannot be read.
	(That 20 own skills still leave room for all of them is a test, not a runtime check.)"""
	folders = sorted(p.parent.name for p in DIR.glob("*/SKILL.md"))
	if sorted(ORDER) != folders:
		raise ValueError(f"base skills on disk {folders} do not match ORDER {sorted(ORDER)}")
	return tuple(parse((DIR / name / "SKILL.md").read_text(encoding="utf-8"), name) for name in ORDER)


def delivery_on() -> bool:
	"""The site switch ``jarvis_agent_base_skills`` (site config). Missing means on; ``0``,
	``false``, ``no`` or ``off`` means off."""
	import frappe

	value = frappe.conf.get(CONF_KEY)
	if value is None:
		return True
	return str(value).strip().lower() not in _OFF


def for_tools(tools) -> list[dict]:
	"""The wire files of the base skills an agent with ``tools`` (bare tool names, as
	``user_agents.effective_tools`` returns them) gets: each skill whose ``tools`` all are in
	the list, in ``ORDER``."""
	have = set(tools or ())
	return [s.wire() for s in load() if set(s.tools) <= have]


def fit(keys: dict, files: list[dict]) -> tuple[list[dict], list[str]]:
	"""``(kept, left_out)``: ``files`` cut to what still fits beside ``keys`` (the skills the
	agent already carries, as ``own_skills.push_keys`` returns them) under the wire caps:
	``contract.MAX_SKILLS`` names and ``contract.MAX_SKILLS_BODY_TOTAL`` characters. The
	carried skills always win; files are kept in their order while they fit, and the slugs
	of the ones that do not are returned so the caller can say so."""
	names = len(keys.get("skills") or [])
	chars = sum(len(f.get("body") or "") for f in keys.get("skill_files") or [])
	kept: list[dict] = []
	left_out: list[str] = []
	for f in files:
		size = len(f["body"])
		if names + 1 <= contract.MAX_SKILLS and chars + size <= contract.MAX_SKILLS_BODY_TOTAL:
			kept.append(f)
			names += 1
			chars += size
		else:
			left_out.append(f["slug"])
	return kept, left_out
