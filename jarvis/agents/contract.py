"""Frozen value grammars of the agents framework. The admin control plane checks the
same grammars on the sync payload, so both planes agree (docs/agents-framework-contract.md)."""

import re

AVATAR_SHAPES = ("circle", "square", "hexagon", "star")
AVATAR_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
# provider/model: one provider segment, then one or more model segments (an id such as
# openrouter/vendor/name has more than one slash). Every segment starts with a letter or
# digit, so no segment is empty or "..".
MODEL_REF_RE = re.compile(
	r"^[a-z0-9][a-z0-9_-]{0,39}/[A-Za-z0-9][A-Za-z0-9._:@-]*(?:/[A-Za-z0-9][A-Za-z0-9._:@-]*)*$"
)
MAX_MODEL_ID = 128  # the model part after the provider
# Skill names become paths downstream: the strict skill slug (Jarvis Custom Skill SLUG_RE).
SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_SKILL_NAME = 64
# Skill caps per agent, the same in admin and fleet (contract 1.70, M-123 SQ5): 32 names in
# total, of which at most 20 are the agent's own and at most 8 come from one stack.
MAX_SKILLS = 32
MAX_OWN_SKILLS = 20
MAX_STACK_SKILLS = 8
# An agent's own skills: pushed as files named ``own-<name>`` (the wire contract
# plans/2026-12-05-own-skills-wire-contract.md; fleet is the final authority).
OWN_SKILL_PREFIX = "own-"
MAX_OWN_SKILL_DESCRIPTION = 300
MAX_OWN_SKILL_BODY = 20000
# The own skills' share of the text; admin and fleet allow 400,000 characters per agent
# for every source together (own, base and stack skills).
MAX_OWN_SKILLS_BODY_TOTAL = 200000
MAX_SKILLS_BODY_TOTAL = 400000


def model_ref_ok(value) -> bool:
	return (
		isinstance(value, str)
		and bool(MODEL_REF_RE.fullmatch(value))
		and len(value.split("/", 1)[1]) <= MAX_MODEL_ID
	)


def skill_name_ok(value) -> bool:
	return isinstance(value, str) and len(value) <= MAX_SKILL_NAME and bool(SKILL_NAME_RE.fullmatch(value))
