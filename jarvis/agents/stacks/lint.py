"""Stack lint: the checks L1 to L9 (design 2d), one checker for two places.

- Aerele CI runs it STRICT: any finding, warning or error, fails.
- The platform (site stacks, the builder) runs it SOFT: warnings are shown, errors block
  Publish.

``lint(stack, ctx)`` reads one stack in the shape of ``jarvis.agents.stacks.model`` (card +
files) and returns a ``Result``. Every rule is a function over that shape and a ``Context``
that carries what the rule needs to know about the platform (tools, base skills, ready
calculations, the routine step check). No rule reads the database, so the module runs in CI
without a site; ``jarvis.agents.stacks.env.site_context`` builds the Context on a site.

Run on a folder: ``python -m jarvis.agents.stacks.lint <folder> [--strict]``.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field

from jarvis.agents import contract, date_forms
from jarvis.agents.stacks import model, semver

ERROR = "error"
WARNING = "warning"

# The first list of ready calculations (M-125) and the framework version each arrived in.
# ASSUMED: track B builds ``jarvis/agents/calculations.py`` (STEP-4); until then this is the
# list L9 knows. ``env.site_context`` prefers the app's own registry when it exists.
CALCULATIONS = {
	"reorder_qty": "1.0.0",
	"round_up_to_pack": "1.0.0",
	"total_per": "1.0.0",
	"days_overdue": "1.0.0",
	"percent_change": "1.0.0",
	"match_items_by_code": "1.0.0",
}
CODE_METHOD_STEP = "code.method"
# The param of a ``code.method`` step that names the calculation (ASSUMED until STEP-4 lands:
# the first of these that is set).
CALCULATION_PARAMS = ("method", "calculation", "name")

CARD_KEYS = frozenset(
	{
		"id",
		"name",
		"description",
		"version",
		"author",
		"domain",
		"base",
		"needs",
		"tools",
		"skills",
		"principles",
		"playbooks",
		"checks",
		"settings",
		"cost",
		"forked_from",
		"doctypes",
	}
)
REQUIRED = ("id", "name", "description", "version", "tools", "skills")
REQUIRED_AERELE = ("author", "base", "needs")
NEEDS_KEYS = frozenset({"apps", "jarvis", "modules", "roles"})
FORKED_FROM_RE = re.compile(r"^aerele\.[a-z0-9]+(?:-[a-z0-9]+)*@\d+\.\d+\.\d+$")
# The date forms are the ones ``jarvis.agents.date_forms`` knows (``{{today}}``, ``{{today-7}}``,
# ``{{today+7}}``, ``{{week_start}}``, ``{{month_start}}``): the scope is ``today`` / ``week_start`` /
# ``month_start`` and the offset (1 to 4 digits) belongs to ``today`` only. ``_l5_dates`` refuses an
# offset over 3650 and every other date-like form.
_NAME = (
	r"\{\{\s*([a-z_]+)(?:(?<=today)[+-](?:0|[1-9][0-9]{0,3}))?"
	r"(?:(?<!today)(?<!week_start)(?<!month_start)\.([A-Za-z0-9_]+))?\s*\}\}"
)
PLACEHOLDER_RE = re.compile(_NAME)
WHOLE_PLACEHOLDER_RE = re.compile(r"\A" + _NAME + r"\Z")
DATE_FORMS = "The date forms are {{today}}, {{today-7}}, {{today+7}}, {{week_start}} and {{month_start}} (days 0 to 3650, no spaces)."
RUN_TIME = ("settings", "person", "today", "week_start", "month_start")
# Step params a run-time value may never fill (design 1f): it would pick a target or a field.
TARGET_PARAMS = ("doctype", "name", "to", "fields", "app", "action")
# A description says what AND when (Agent Skills spec); a "when" clue is one of these.
_WHEN_RE = re.compile(r"\b(use (it |this )?(when|for|to|if|on)|when|whenever|for)\b", re.IGNORECASE)

# L6: secrets (errors). Built by concatenation so this file holds no literal token prefix.
_SECRET_RES = (
	re.compile(
		"(?:"
		+ "|".join(("github" + "_pat_", "gh" + "p_", "gh" + "o_", "gh" + "s_", "gh" + "u_"))
		+ r")[A-Za-z0-9_]{16,}"
	),
	re.compile(r"-----BEGIN [A-Z ]*PRIVATE " + "KEY-----"),
	re.compile(r"\b" + "AK" + r"IA[0-9A-Z]{16}\b"),
	re.compile(r"\b" + "xo" + r"x[abposr]-[A-Za-z0-9-]{10,}"),
	re.compile(r"\b" + "s" + r"k-[A-Za-z0-9_-]{20,}"),
	re.compile(
		r"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token)\b\s*[:=]\s*['\"]?(?!\{\{)[^\s'\"]{8,}"
	),
	re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{20,}"),
	# Added for site templates (TPL-2 review F5); each one only adds matches.
	# A Telegram bot token: <bot id>:AA<35 characters>.
	re.compile(r"\b\d{6,12}:" + "A" + r"A[A-Za-z0-9_-]{30,}"),
	# Stripe and Razorpay secret keys.
	re.compile(r"\b[sr]" + "k_" + r"(?:live|test)_[A-Za-z0-9]{10,}"),
	re.compile(r"\b" + "rz" + r"p_(?:live|test)_[A-Za-z0-9]{8,}"),
	# A Google API key.
	re.compile(r"\b" + "AI" + r"za[0-9A-Za-z_-]{35}"),
	# A JSON web token: header and payload both start with {" (base64 "eyJ").
	re.compile(r"\b" + "ey" + r"J[A-Za-z0-9_-]{8,}\.ey" + r"J[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
	# A Slack incoming webhook.
	re.compile(r"hooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9/_-]{16,}"),
	# ``client_secret=``, ``my_api_key:``, ``**password**:``: the name may carry a prefix and
	# Markdown marks; the value must hold a letter AND a digit before any bracket, so
	# "password: required" is left to the pattern above, a word such as "Settings" never
	# matches here, and code such as ``client_secret = make_hash(length=10)`` does not either.
	re.compile(
		r"(?i)[a-z0-9_]*(?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token"
		r"|private[_-]?key)[*_`'\"]*\s*[:=]\s*[*_`'\"]*(?!\{\{)"
		r"(?=[^\s'\"`*()]*\d)(?=[^\s'\"`*()]*[A-Za-z])[^\s'\"`*()]{8,}"
	),
	# A key or token in a web address: ``?token=...``, ``&api_key=...`` (letters and a digit).
	re.compile(
		r"(?i)[?&][a-z0-9_]*(?:token|key|secret|password|signature|sig)=(?!\{\{)"
		r"(?=[^&\s#'\"]*\d)[^&\s#'\"]{8,}"
	),
)
# L6: private data (warnings).
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(
	"|".join(
		(
			r"(?<![\w.-])\+?\d(?:[ -]?\d){9,13}(?![\w-]|\.\d)",
			# Added (TPL-2 F5): dotted (555.123.4567) and bracketed ((555) 123-4567) numbers.
			r"(?<![\w.])\+?\d{2,4}\.\d{3,4}\.\d{4}(?!\w|\.\d)",
			r"\(\+?\d{1,4}\)[ .-]?\d{3,5}[ .-]?\d{3,5}(?!\w)",
		)
	)
)
# Added (TPL-2 F5): 15 or more digits in a row (a card or bank account) and a Telegram group
# chat id (-100 and 9 or more digits).
_ID_NUMBER_RE = re.compile(r"(?<![\w.-])\d{15,}(?!\w|\.\d)|(?<![\w-])-100\d{9,}(?!\w)")
_HANDLE_RE = re.compile(
	r"(?<![\w@\"'])@[A-Za-z][A-Za-z0-9_]{3,}\b|\bt\.me/[A-Za-z0-9_]+|(?<![\w#&])#[a-z][a-z0-9_-]{2,}\b"
)
# A record number from a naming series: SINV-2026-00012, ACC-SINV-2026-00001, SO-00012.
_RECORD_ID_RE = re.compile(r"\b[A-Z]{2,}(?:-[A-Z]{2,})*-(?:(?:19|20)\d{2}-\d{3,}|\d{5,})\b")


@dataclass(frozen=True)
class Finding:
	rule: str
	level: str
	where: str
	message: str

	def as_dict(self) -> dict:
		return {"rule": self.rule, "level": self.level, "where": self.where, "message": self.message}


@dataclass
class Result:
	findings: list[Finding] = field(default_factory=list)

	@property
	def errors(self) -> list[Finding]:
		return [f for f in self.findings if f.level == ERROR]

	@property
	def warnings(self) -> list[Finding]:
		return [f for f in self.findings if f.level == WARNING]

	def passed(self, strict: bool = False) -> bool:
		"""Strict (Aerele CI): no finding at all. Soft (the platform): no error."""
		return not self.findings if strict else not self.errors

	def as_list(self) -> list[dict]:
		return [f.as_dict() for f in self.findings]


@dataclass
class Context:
	"""What the rules know about the platform. A value left as None skips the check that
	needs it (CI without a site); the site fills every one (``env.site_context``)."""

	# The kind the stack must be (``site`` on a site, ``aerele`` in the Aerele repo); None = either.
	kind: str | None = None
	framework_version: str = model.FRAMEWORK_VERSION
	# Every tool a user agent may be given (``user_agents.pickable_tools``).
	platform_tools: frozenset | None = None
	# The tools every agent has without a stack (the base).
	base_tools: frozenset = frozenset()
	# Skill slugs an agent already has: base skills, its own and its other stacks' skills.
	taken_slugs: frozenset = frozenset()
	calculations: dict = field(default_factory=lambda: dict(CALCULATIONS))
	# ``step_tools("erp.list")`` -> the tools that step calls, or None for an unknown step.
	step_tools: Callable[[str], tuple | None] | None = None
	# Raises with a plain sentence when a routine's steps are not valid (``check_shape``).
	check_shape: Callable[[list], None] | None = None
	# ``module_of("Sales Invoice")`` -> "Accounts", or None for a record type the site lacks.
	module_of: Callable[[str], str | None] | None = None
	# Names that must not appear in a stack: companies, customers, suppliers, people.
	private_names: frozenset = frozenset()


def lint(stack: dict, ctx: Context | None = None) -> Result:
	"""Every finding of L1 to L9 on ``stack``. A stack with no readable card stops at L1."""
	ctx = ctx or Context()
	out: list[Finding] = []
	card = model.card_of(stack)
	if not card:
		out.append(Finding("L1", ERROR, model.STACK_JSON, "stack.json is missing or is not a JSON object."))
		return Result(out)
	for rule in (_l1, _l2, _l3, _l4, _l5, _l6, _l7, _l8, _l9):
		rule(stack, card, ctx, out)
	return Result(out)


def _kind(card: dict) -> str | None:
	parts = model.split_id(card.get("id"))
	return parts[0] if parts else None


def _strs(value) -> bool:
	return isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)


def _path_ok(path) -> bool:
	return (
		isinstance(path, str)
		and bool(path.strip())
		and not path.startswith(("/", "./", "~"))
		and "\\" not in path
		and ".." not in path.split("/")
		and path.split("/", 1)[0] != model.META_DIR
	)


# --------------------------------------------------------------------------- #
# L1: the card
# --------------------------------------------------------------------------- #
def _l1(stack, card, ctx, out):
	add = lambda where, msg, level=ERROR: out.append(Finding("L1", level, where, msg))  # noqa: E731
	kind = _kind(card)
	required = REQUIRED + (REQUIRED_AERELE if kind == model.AERELE else ())
	for key in required:
		if key not in card:
			add("stack.json", f"The card needs {key}.")
	for key in sorted(set(card) - CARD_KEYS):
		add("stack.json", f"The card has a field nobody reads: {key}.", WARNING)
	_l1_id(card, ctx, add)
	name = card.get("name")
	if not isinstance(name, str) or not name.strip() or len(name) > model.MAX_NAME:
		add("name", f"Give the stack a name of 1 to {model.MAX_NAME} characters.")
	description = card.get("description")
	if not isinstance(description, str) or not description.strip():
		add("description", "Say in one line what the stack is for and when to use it.")
	elif len(description) > model.MAX_DESCRIPTION:
		add("description", f"The description can be at most {model.MAX_DESCRIPTION} characters.")
	if "version" in card and not semver.is_version(card.get("version")):
		add("version", "The version must look like 1.2.0.")
	if "base" in card and not semver.is_range(card.get("base")):
		add("base", "base must be a version range, like >=1.0 <2.")
	if "forked_from" in card and not (
		isinstance(card["forked_from"], str) and FORKED_FROM_RE.match(card["forked_from"])
	):
		add("forked_from", "forked_from must look like aerele.finance@1.2.0.")
	_l1_needs(card, add)
	_l1_lists(card, ctx, add)
	_l1_settings(card, add)
	_l1_paths(stack, card, add)


def _l1_id(card, ctx, add):
	stack_id = card.get("id")
	parts = model.split_id(stack_id)
	if parts is None:
		add("id", "The id must be aerele.<name> or site.<name>, in lowercase letters, digits and hyphens.")
		return
	kind, name = parts
	if name.startswith(model.RESERVED_NAME_PREFIX):
		add("id", f"A stack name cannot start with {model.RESERVED_NAME_PREFIX}: it is kept for Jarvis.")
	if ctx.kind and kind != ctx.kind:
		add("id", f"This stack must use the {ctx.kind}. prefix; {kind}. is kept for other stacks.")


def _l1_needs(card, add):
	needs = card.get("needs")
	if needs is None:
		return
	if not isinstance(needs, dict):
		add("needs", "needs must be an object with apps, jarvis, modules and roles.")
		return
	for key in sorted(set(needs) - NEEDS_KEYS):
		add("needs", f"needs has a field nobody reads: {key}.", WARNING)
	for key in ("apps", "modules", "roles"):
		if key in needs and not _strs(needs[key]):
			add(f"needs.{key}", f"needs.{key} must be a list of names.")
	if "jarvis" in needs and not semver.is_range(needs["jarvis"]):
		add("needs.jarvis", "needs.jarvis must be a version range, like >=1.0.")


def _l1_lists(card, ctx, add):
	tools = card.get("tools")
	if "tools" in card and not (isinstance(tools, list) and all(isinstance(t, str) for t in tools)):
		add("tools", "tools must be a list of tool names.")
	elif isinstance(tools, list):
		if len(set(tools)) != len(tools):
			add("tools", "A tool is listed twice.")
		if ctx.platform_tools is not None:
			for tool in tools:
				if tool not in ctx.platform_tools and tool not in ctx.base_tools:
					add("tools", f"{tool} is not a tool Jarvis offers agents. A stack can only pick tools.")
	skills = card.get("skills")
	if "skills" in card and not _strs(skills):
		add("skills", "skills must be a list of skill names.")
	elif isinstance(skills, list) and len(set(skills)) != len(skills):
		add("skills", "A skill is listed twice.")
	doctypes = card.get("doctypes")
	if "doctypes" in card and not (_strs(doctypes) and len(set(doctypes)) == len(doctypes)):
		add("doctypes", "doctypes must be a list of record type names, each once.")
	if "playbooks" in card and not _strs(card.get("playbooks")):
		add("playbooks", "playbooks must be a list of file paths.")
	checks = card.get("checks")
	if checks is not None and not (
		isinstance(checks, dict) and set(checks) <= {"exists"} and _strs(checks.get("exists") or [])
	):
		add("checks", 'checks must look like {"exists": ["checks/<name>.json"]}.')


def _l1_settings(card, add):
	settings = card.get("settings")
	if settings is None:
		return
	if not isinstance(settings, list):
		add("settings", "settings must be a list of install questions.")
		return
	if len(settings) > model.MAX_SETTINGS:
		add("settings", f"A stack can ask at most {model.MAX_SETTINGS} install questions.")
	seen = set()
	for n, item in enumerate(settings, start=1):
		where = f"settings[{n}]"
		if not isinstance(item, dict):
			add(where, "Each install question needs key, type, label and default.")
			continue
		key = item.get("key")
		if not isinstance(key, str) or not model.SETTING_KEY_RE.match(key):
			add(where, "The key must be lowercase letters, digits and _, starting with a letter.")
		elif key in seen:
			add(where, f"The key {key} is used twice.")
		seen.add(key)
		if item.get("type") not in model.SETTING_TYPES:
			add(where, "The type must be number, text or boolean.")
		if not isinstance(item.get("label"), str) or not item["label"].strip():
			add(where, "Each install question needs a label.")
		if "default" not in item:
			add(where, "Each install question needs a default.")
		elif not _default_fits(item.get("type"), item.get("default")):
			add(where, "The default does not match the type.")


def _default_fits(kind, value) -> bool:
	if kind == "number":
		return isinstance(value, int | float) and not isinstance(value, bool)
	if kind == "boolean":
		return isinstance(value, bool)
	if kind == "text":
		return isinstance(value, str)
	return True


def _l1_paths(stack, card, add):
	files = stack.get("files") or {}
	paths: list[tuple[str, object]] = []
	if "principles" in card:
		paths.append(("principles", card.get("principles")))
	paths += [
		("playbooks", p) for p in card.get("playbooks") or [] if isinstance(card.get("playbooks"), list)
	]
	checks = card.get("checks") if isinstance(card.get("checks"), dict) else {}
	paths += [("checks", p) for p in checks.get("exists") or [] if isinstance(checks.get("exists"), list)]
	for where, path in paths:
		if not _path_ok(path):
			add(where, f"{path} must be a path inside the stack folder (not meta/).")
		elif path not in files:
			add(where, f"{path} is named on the card but the file is missing.")
	for name in card.get("skills") or [] if isinstance(card.get("skills"), list) else []:
		if isinstance(name, str) and model.skill_path(name) not in files:
			add("skills", f"The skill {name} has no {model.skill_path(name)}.")
	for path, text in files.items():
		if path.startswith(model.PLAYBOOKS_DIR + "/") or path.startswith("checks/"):
			try:
				json.loads(text)
			except ValueError:
				add(path, f"{path} is not valid JSON.")


# --------------------------------------------------------------------------- #
# L2: skills
# --------------------------------------------------------------------------- #
def _l2(stack, card, ctx, out):
	add = lambda where, msg, level=ERROR: out.append(Finding("L2", level, where, msg))  # noqa: E731
	files = stack.get("files") or {}
	listed = (
		[n for n in card.get("skills") or [] if isinstance(n, str)]
		if isinstance(card.get("skills"), list)
		else []
	)
	for name in listed:
		where = model.skill_path(name)
		if not model.slug_ok(name):
			add(where, f"The skill name {name} must be lowercase letters, digits and single hyphens.")
		slug = model.skill_slug(card.get("id") or "", name)
		if model.split_id(card.get("id")) and not model.slug_ok(slug):
			add(
				where,
				f"The skill file name {slug} is too long or not allowed: at most "
				f"{contract.MAX_SKILL_NAME} characters in all.",
			)
		if where not in files:
			continue
		parsed = model.parse_skill(files[where])
		if parsed is None:
			add(where, "SKILL.md must start with a front matter block (--- name, description ---).")
			continue
		meta, body = parsed
		if meta.get("name") != name:
			add(where, f"The skill's name in SKILL.md must be {name}, the same as its folder.")
		_l2_description(where, meta.get("description"), add)
		if not body:
			add(where, "The skill has no instructions.")
		elif len(body) > model.MAX_SKILL_BODY:
			add(where, f"The instructions can be at most {model.MAX_SKILL_BODY} characters.")
		elif len(body.splitlines()) > model.MAX_SKILL_LINES:
			add(where, f"The instructions can be at most {model.MAX_SKILL_LINES} lines.")
	for path in files:
		parts = path.split("/")
		if (
			len(parts) == 3
			and parts[0] == model.SKILLS_DIR
			and parts[2] == model.SKILL_FILE
			and parts[1] not in listed
		):
			add(path, f"The skill {parts[1]} is not on the card, so no agent gets it.", WARNING)


def _l2_description(where, description, add):
	if not isinstance(description, str) or not description.strip():
		add(where, "The skill needs a one-line description: what it does and when to use it.")
		return
	if len(description) > model.MAX_SKILL_DESCRIPTION:
		add(where, f"The skill's description can be at most {model.MAX_SKILL_DESCRIPTION} characters.")
	if not _WHEN_RE.search(description):
		add(where, 'The description should also say when to use the skill ("Use when ...").', WARNING)


# --------------------------------------------------------------------------- #
# L3: name clashes
# --------------------------------------------------------------------------- #
def _l3(stack, card, ctx, out):
	if not isinstance(card.get("skills"), list):
		return
	for name in card["skills"]:
		if not isinstance(name, str):
			continue
		slug = model.skill_slug(card.get("id") or "", name)
		if slug in ctx.taken_slugs:
			out.append(
				Finding(
					"L3",
					ERROR,
					model.skill_path(name),
					f"The agent already has a skill named {slug}. Only one would be used: rename this one.",
				)
			)


# --------------------------------------------------------------------------- #
# L4: declared against used
# --------------------------------------------------------------------------- #
def _texts(stack) -> dict[str, str]:
	"""Every text an agent or a routine reads: skills, rules, playbooks."""
	files = stack.get("files") or {}
	card = model.card_of(stack)
	keep = {model.skill_path(n) for n in card.get("skills") or [] if isinstance(n, str)}
	if isinstance(card.get("principles"), str):
		keep.add(card["principles"])
	keep |= {p for p in card.get("playbooks") or [] if isinstance(p, str)}
	checks = card.get("checks") if isinstance(card.get("checks"), dict) else {}
	keep |= {p for p in checks.get("exists") or [] if isinstance(p, str)}
	return {p: files[p] for p in sorted(keep) if p in files}


def _l4(stack, card, ctx, out):
	add = lambda where, msg, level=ERROR: out.append(Finding("L4", level, where, msg))  # noqa: E731
	texts = _texts(stack)
	declared = set(card.get("tools") or []) if isinstance(card.get("tools"), list) else set()
	usable = declared | set(ctx.base_tools)
	known = set(ctx.platform_tools or ()) | set(ctx.base_tools) | declared
	used_tools: set[str] = set()
	# Tools a skill or a rule names.
	for path, text in texts.items():
		if path.startswith(model.PLAYBOOKS_DIR + "/"):
			continue
		for tool in sorted(known):
			if _names_tool(text, tool):
				used_tools.add(tool)
				if tool not in usable:
					add(path, f"This names the tool {tool}, which the card does not list. Add it to tools.")
	# Tools the playbook steps call (L5 refuses a missing one).
	for _path, book in model.playbooks_of(stack):
		for step in _steps(book):
			used_tools |= set(_step_tools(ctx, step.get("step")) or ())
	for tool in sorted(declared - used_tools):
		add("tools", f"The tool {tool} is listed but no skill, rule or routine uses it.", WARNING)
	_l4_settings(card, texts, add)
	_l4_modules(stack, card, ctx, add)
	_l4_doctypes(card, ctx, add)


def _l4_doctypes(card, ctx, add):
	"""The record types the card maps (they pick the stack at agent creation) must exist here."""
	listed = card.get("doctypes")
	if ctx.module_of is None or not _strs(listed):
		return
	for doctype in sorted(set(listed)):
		if ctx.module_of(doctype) is None:
			add("doctypes", f"There is no record type {doctype} on this site.", WARNING)


def _l4_settings(card, texts, add):
	declared = (
		{
			s.get("key")
			for s in card.get("settings") or []
			if isinstance(s, dict) and isinstance(s.get("key"), str)
		}
		if isinstance(card.get("settings"), list)
		else set()
	)
	used = set()
	for path, text in texts.items():
		for scope, key in PLACEHOLDER_RE.findall(text):
			if scope != "settings" or not key:
				continue
			used.add(key)
			if key not in declared:
				add(path, f"{{{{settings.{key}}}}} is used but there is no install question named {key}.")
	for key in sorted(declared - used):
		add("settings", f"The install question {key} is never used.", WARNING)


def _l4_modules(stack, card, ctx, add):
	if ctx.module_of is None:
		return
	needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
	modules = set(needs.get("modules") or []) if _strs(needs.get("modules") or []) else set()
	for path, book in model.playbooks_of(stack):
		for doctype in sorted({d for step in _steps(book) for d in _doctypes(step)}):
			module = ctx.module_of(doctype)
			if module is None:
				add(path, f"There is no record type {doctype} on this site.", WARNING)
			elif module not in modules:
				add(path, f"This reads {doctype} (module {module}). Add {module} to needs.modules.")


def _names_tool(text: str, tool: str) -> bool:
	"""A tool name counts as named in prose when it has an underscore (``get_list``) or sits in
	backticks, so a plain word such as "compute" or "query" in a sentence is not a tool."""
	if f"`{tool}`" in text:
		return True
	return "_" in tool and re.search(rf"(?<![\w.]){re.escape(tool)}(?![\w])", text) is not None


def _doctypes(step: dict) -> list[str]:
	params = step.get("params") if isinstance(step.get("params"), dict) else {}
	doctype = params.get("doctype")
	return [doctype] if isinstance(doctype, str) and doctype and not PLACEHOLDER_RE.search(doctype) else []


def _steps(book) -> list[dict]:
	steps = book.get("steps") if isinstance(book, dict) else None
	return [s for s in steps if isinstance(s, dict)] if isinstance(steps, list) else []


def _step_tools(ctx, step_name):
	return ctx.step_tools(step_name) if ctx.step_tools and isinstance(step_name, str) else None


# --------------------------------------------------------------------------- #
# L5: playbooks pass the routine checks
# --------------------------------------------------------------------------- #
def _l5(stack, card, ctx, out):
	add = lambda where, msg, level=ERROR: out.append(Finding("L5", level, where, msg))  # noqa: E731
	defaults = (
		{
			s["key"]: s.get("default")
			for s in card.get("settings") or []
			if isinstance(s, dict) and isinstance(s.get("key"), str)
		}
		if isinstance(card.get("settings"), list)
		else {}
	)
	usable = (set(card.get("tools") or []) if isinstance(card.get("tools"), list) else set()) | set(
		ctx.base_tools
	)
	for path, book in model.playbooks_of(stack):
		if book is None:
			add(path, "The routine is not a JSON object.")
			continue
		key, title, steps = book.get("key"), book.get("title"), book.get("steps")
		if not isinstance(key, str) or not model.PLAYBOOK_KEY_RE.match(key):
			add(path, "The routine needs a key of lowercase letters, digits, - and _.")
		if not isinstance(title, str) or not title.strip():
			add(path, "The routine needs a title.")
		if not isinstance(steps, list) or not steps:
			add(path, "The routine needs a list of steps.")
			continue
		_l5_targets(path, steps, add)
		_l5_dates(path, steps, add)
		_l5_check_reads(path, steps, add)
		for n, step in enumerate(_steps(book), start=1):
			tools = _step_tools(ctx, step.get("step"))
			for tool in tools or ():
				if tool not in usable:
					add(path, f"Step {n} needs the tool {tool}. Add it to the card's tools.")
		if ctx.check_shape is not None:
			filled = _fill(steps, defaults, _question_defaults(book))
			try:
				ctx.check_shape(filled)
			except Exception as exc:  # the step check speaks in plain sentences; keep its words
				add(path, _plain(exc))


def _question_defaults(book: dict) -> dict:
	return {
		q["key"]: q.get("default")
		for q in book.get("questions") or []
		if isinstance(q, dict) and isinstance(q.get("key"), str)
	}


def _fill(value, settings: dict, asks: dict):
	"""A copy of the steps with each WHOLE-value ``{{settings.x}}`` / ``{{ask.x}}`` set to its
	default (it keeps its type, design 1f), so a number param passes the schema check. Other
	placeholders stay as text."""
	if isinstance(value, dict):
		return {k: _fill(v, settings, asks) for k, v in value.items()}
	if isinstance(value, list):
		return [_fill(v, settings, asks) for v in value]
	if isinstance(value, str):
		match = WHOLE_PLACEHOLDER_RE.match(value.strip())
		if match and match.group(1) == "settings" and match.group(2) in settings:
			return settings[match.group(2)]
		if match and match.group(1) == "ask" and match.group(2) in asks:
			return asks[match.group(2)]
	return value


def _l5_targets(path, steps, add):
	"""A run-time placeholder never picks a target or a field (design 1f)."""
	for n, step in enumerate(steps, start=1):
		params = step.get("params") if isinstance(step, dict) and isinstance(step.get("params"), dict) else {}
		for name, value in params.items():
			if name not in TARGET_PARAMS and not name.endswith("_from"):
				continue
			found = [s for s, _k in PLACEHOLDER_RE.findall(json.dumps(value)) if s in RUN_TIME]
			if found:
				add(path, f"Step {n}: {name} cannot come from a {{{{{found[0]}}}}} value. Name it outright.")


_DATE_SPAN_RE = re.compile(r"\{\{\s*(" + date_forms.DATE_LIKE + r")\}\}")


def _l5_dates(path, steps, add):
	"""A date placeholder that is not exactly one of the date forms would be refused when the
	routine is saved, so the stack is refused here (``{{today-9999}}``, ``{{week_start+1}}``)."""
	for n, step in enumerate(steps, start=1):
		params = step.get("params") if isinstance(step, dict) and isinstance(step.get("params"), dict) else {}
		for match in _DATE_SPAN_RE.finditer(json.dumps(params)):
			name = match.group(1).strip()
			if not date_forms.is_date(name):
				add(
					path,
					f"Step {n} has a date placeholder Jarvis does not know: {{{{{name}}}}}. {DATE_FORMS}",
				)


def _l5_check_reads(path, steps, add):
	"""Design 1d: after a check step, later steps read the check's output, not its input."""
	replaced: dict[str, str] = {}
	for n, step in enumerate(steps, start=1):
		if not isinstance(step, dict):
			continue
		params = step.get("params") if isinstance(step.get("params"), dict) else {}
		for ref in ("input_from", "values_from"):
			source = str(params.get(ref) or "").split(".", 1)[0]
			if source in replaced:
				add(
					path,
					f"Step {n} reads {source}, but a check step already filtered it into {replaced[source]}. "
					f"Read {replaced[source]}, or nothing is skipped.",
					WARNING,
				)
		if str(step.get("step") or "").startswith("check.") and step.get("out"):
			source = str(params.get("input_from") or "").split(".", 1)[0]
			if source:
				replaced[source] = step["out"]


def _plain(exc: Exception) -> str:
	text = str(getattr(exc, "message", None) or exc or "").strip()
	return re.sub(r"<[^>]+>", "", text) or "A step is not valid."


# --------------------------------------------------------------------------- #
# L6: portable, no secrets
# --------------------------------------------------------------------------- #
def _l6(stack, card, ctx, out):
	texts = dict(_texts(stack))
	texts["stack.json"] = json.dumps(
		{k: card.get(k) for k in ("name", "description", "settings")}, ensure_ascii=False
	)
	names = [n for n in ctx.private_names if isinstance(n, str) and len(n.strip()) >= 3]
	names_re = (
		re.compile(
			r"(?<![\w])("
			+ "|".join(re.escape(n.strip()) for n in sorted(names, key=len, reverse=True))
			+ r")(?![\w])",
			re.IGNORECASE,
		)
		if names
		else None
	)
	for path, text in texts.items():
		if any(r.search(text) for r in _SECRET_RES):
			out.append(Finding("L6", ERROR, path, "This looks like a password, key or token. Remove it."))
		for regex, what in (
			(_EMAIL_RE, "an email address"),
			(_PHONE_RE, "a phone number"),
			(_HANDLE_RE, "a chat handle or channel"),
			(_RECORD_ID_RE, "a record number"),
			(_ID_NUMBER_RE, "an account, card or chat number"),
		):
			if regex.search(_without_placeholders(text)):
				out.append(
					Finding(
						"L6", WARNING, path, f"This holds {what}. A stack must work for anyone: remove it."
					)
				)
		match = names_re.search(text) if names_re else None
		if match:
			out.append(
				Finding(
					"L6", WARNING, path, f"This names {match.group(1)}, a real name on this site. Remove it."
				)
			)


def _without_placeholders(text: str) -> str:
	return PLACEHOLDER_RE.sub(" ", text)


# --------------------------------------------------------------------------- #
# L7: sizes and cost
# --------------------------------------------------------------------------- #
def _l7(stack, card, ctx, out):
	principles = model.principles_of(stack)
	if len(principles) > model.MAX_PRINCIPLES:
		out.append(
			Finding(
				"L7",
				ERROR,
				"principles",
				f"The rules can be at most {model.MAX_PRINCIPLES} characters (now {len(principles)}).",
			)
		)
	skills = card.get("skills")
	if isinstance(skills, list) and len(skills) > model.MAX_SKILLS:
		out.append(Finding("L7", ERROR, "skills", f"A stack can have at most {model.MAX_SKILLS} skills."))
	# The platform writes the cost of a site stack itself; an Aerele card carries it and CI
	# checks it is current (generated files must not be stale).
	if _kind(card) == model.AERELE:
		cost = model.cost_of(stack)
		if card.get("cost") != cost:
			out.append(
				Finding(
					"L7",
					ERROR,
					"cost",
					f"cost is missing or stale. Write: {json.dumps(cost, sort_keys=True)}.",
				)
			)


# --------------------------------------------------------------------------- #
# L8: test cases (Aerele only)
# --------------------------------------------------------------------------- #
def _l8(stack, card, ctx, out):
	"""At least ``MIN_GOLDEN`` cases. Running them on the two models customers use most is a
	CI job, not this module."""
	if _kind(card) != model.AERELE:
		return
	text = (stack.get("files") or {}).get(model.GOLDEN, "")
	cases = 0
	for line in text.splitlines():
		if not line.strip():
			continue
		try:
			cases += isinstance(json.loads(line), dict)
		except ValueError:
			out.append(
				Finding("L8", ERROR, model.GOLDEN, "Each line of golden.jsonl must be one JSON object.")
			)
			return
	if cases < model.MIN_GOLDEN:
		out.append(
			Finding(
				"L8",
				ERROR,
				model.GOLDEN,
				f"An Aerele stack needs at least {model.MIN_GOLDEN} test cases (has {cases}).",
			)
		)


# --------------------------------------------------------------------------- #
# L9: ready calculations exist in the Jarvis version the card needs
# --------------------------------------------------------------------------- #
def calculation_names(stack: dict) -> list[tuple[str, int, str]]:
	"""``[(playbook path, step number, calculation name)]`` for every ``code.method`` step."""
	found = []
	for path, book in model.playbooks_of(stack):
		for n, step in enumerate(_steps(book), start=1):
			if step.get("step") != CODE_METHOD_STEP:
				continue
			params = step.get("params") if isinstance(step.get("params"), dict) else {}
			name = next((params[k] for k in CALCULATION_PARAMS if params.get(k)), "")
			found.append((path, n, name if isinstance(name, str) else ""))
	return found


def _l9(stack, card, ctx, out):
	add = lambda where, msg: out.append(Finding("L9", ERROR, where, msg))  # noqa: E731
	needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
	spec = needs.get("jarvis")
	if isinstance(spec, str) and semver.is_range(spec) and not semver.satisfies(ctx.framework_version, spec):
		add("needs.jarvis", f"This stack needs Jarvis {spec}; this Jarvis is {ctx.framework_version}.")
	used = calculation_names(stack)
	if not used:
		return
	if not (isinstance(spec, str) and semver.is_range(spec)):
		add(
			"needs.jarvis",
			"A routine uses a ready calculation, so needs.jarvis must say which Jarvis has it.",
		)
		return
	low = semver.lowest(spec)
	for path, n, name in used:
		since = ctx.calculations.get(name) if name else None
		if since is None:
			add(
				path,
				f"Step {n} uses {name or 'a calculation with no name'}, which is not a ready calculation in Jarvis.",
			)
		elif low is not None and semver.parse(since) and low < semver.parse(since):
			add(
				path,
				f"Step {n} uses {name}, which arrived in Jarvis {since}, but needs.jarvis lets in older versions. "
				f"Use >={since}.",
			)


# --------------------------------------------------------------------------- #
# command line (Aerele CI)
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
	args = list(sys.argv[1:] if argv is None else argv)
	strict = "--strict" in args
	folders = [a for a in args if not a.startswith("--")]
	if not folders:
		print("usage: python -m jarvis.agents.stacks.lint <stack folder> [...] [--strict]")
		return 2
	failed = False
	for folder in folders:
		result = lint(model.from_folder(folder), Context(kind=model.AERELE))
		for f in result.findings:
			print(f"{folder}: {f.rule} {f.level} {f.where}: {f.message}")
		failed = failed or not result.passed(strict)
	return 1 if failed else 0


if __name__ == "__main__":
	raise SystemExit(main())
