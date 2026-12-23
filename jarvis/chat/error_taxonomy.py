"""Chat failure classification, using the same ordered rules as all chat UIs.

Rules are deliberately conservative: unrecognized text retains the legacy
``gateway`` code, whose copy no longer claims a transient or local cause.

Matching is ASCII-only (``re.ASCII``) on purpose: the JavaScript side runs the
same patterns without the ``u`` flag, so ``\\b`` and case folding must agree on
both engines or a reload could classify a turn differently from the live event.
"""

import json
import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)

# The JS side slices to the same length before matching.
MAX_CLASSIFY_CHARS = 8192
# A rules file that parses but lost most of its entries would silently turn
# every failure into ``gateway``; refuse to load fewer than this.
MIN_RULES = 20

# A JSON literal exported as an ES module works with Frappe's esbuild 0.14
# and Node without JSON import attributes. Parse data only; never execute JS.
_RULES_PATH = Path(__file__).parents[1] / "public/js/turn_error_rules.mjs"
# Anchored on the export and the closing "];" so a stray trailing comment or
# a reworded prefix fails loudly here (import time) with a clear message,
# instead of raising IndexError inside the turn's own error-reporting path.
_RULE_LITERAL = re.compile(r"^export default\s*(\[.*\])\s*;?\s*$", re.DOTALL | re.MULTILINE)


class RulesFileError(RuntimeError):
	"""The shared rules file could not be turned into a usable rule table."""


def _read_rule_data(path: Path) -> list[dict]:
	"""The raw rule objects of ``turn_error_rules.mjs``, in order."""
	match = _RULE_LITERAL.search(path.read_text(encoding="utf-8"))
	if not match:
		raise RulesFileError(f"{path.name}: expected 'export default [ ... ];' holding a JSON array")
	try:
		return json.loads(match.group(1))
	except json.JSONDecodeError as exc:
		raise RulesFileError(f"{path.name}: rules literal is not valid JSON: {exc}") from exc


def _load_rules(path: Path) -> list[tuple[str, re.Pattern, str]]:
	"""Parse ``turn_error_rules.mjs`` into ``[(code, compiled_pattern, headline), ...]``.

	Every malformed case names the offending rule, so a bad edit is caught at
	deploy time with a message that says what to fix.
	"""
	raw_rules = _read_rule_data(path)
	rules: list[tuple[str, re.Pattern, str]] = []
	for index, rule in enumerate(raw_rules):
		code = rule.get("code") if isinstance(rule, dict) else None
		pattern = rule.get("pattern") if isinstance(rule, dict) else None
		if not code or pattern is None:
			raise RulesFileError(f"{path.name}: rule #{index} needs both 'code' and 'pattern'")
		try:
			rules.append(
				(code, re.compile(pattern, re.IGNORECASE | re.ASCII), str(rule.get("headline") or ""))
			)
		except re.error as exc:
			raise RulesFileError(f"{path.name}: rule {code!r} has an invalid pattern: {exc}") from exc
	codes = {code for code, _, _ in rules}
	if len(rules) < MIN_RULES or "gateway" not in codes or "internal" not in codes:
		raise RulesFileError(
			f"{path.name}: only {len(rules)} rules loaded; expected at least {MIN_RULES} incl. gateway/internal"
		)
	logger.info("chat error taxonomy: loaded %d rules from %s", len(rules), path.name)
	return rules


_RULES = _load_rules(_RULES_PATH)

# Chat-subscription sign-ins. The labels and upstream patterns are the
# subscription-expired rule's own data, read from the same file as turn_errors.mjs;
# only the short algorithm below is mirrored (fixtures/subscription_upstreams.json pins both).
_FLAGS = re.IGNORECASE | re.ASCII
_SUBSCRIPTION = next(rule for rule in _read_rule_data(_RULES_PATH) if rule["code"] == "subscription-expired")[
	"upstreams"
]
SUBSCRIPTION_LABELS: dict[str, str] = _SUBSCRIPTION["labels"]
_PROVIDER_TOKEN_IDS: dict[str, str] = _SUBSCRIPTION["providerTokens"]
_PROVIDERS_TOKEN = re.compile(r"providers=([a-z]+)", _FLAGS)
_SIGNAL = re.compile(_SUBSCRIPTION["signal"], _FLAGS)
_MENTIONS = tuple((upstream, re.compile(p, _FLAGS)) for upstream, p in _SUBSCRIPTION["mentions"].items())
_IMPLIED_OPENAI = re.compile(r"refresh_token_", _FLAGS)
_IMPLIED_ANTHROPIC = re.compile(
	r"/login|\bnot logged in\b|oauth session expired and could not be refreshed", _FLAGS
)


def _text_of(raw) -> str:
	return (json.dumps(raw, default=str) if isinstance(raw, (dict, list)) else str(raw or ""))[
		:MAX_CLASSIFY_CHARS
	]


def subscription_upstream_from_error(raw) -> str:
	"""Which chat-subscription upstream an error text is about (``openai`` / ``anthropic`` /
	``xai`` / ``kimi``), or ``""`` when it cannot be told. Same algorithm as
	``subscriptionUpstreamFromError`` in turn_errors.mjs: a ``providers=<id>`` token wins, else
	the upstream named nearest BEFORE the first sign-in-dead signal, else the first one after
	it, else the upstream the signal itself implies."""
	text = _text_of(raw)
	named = _PROVIDERS_TOKEN.search(text)
	if named and named.group(1).lower() in _PROVIDER_TOKEN_IDS:
		return _PROVIDER_TOKEN_IDS[named.group(1).lower()]
	signal = _SIGNAL.search(text)
	signal_at = signal.start() if signal else len(text)
	before = after = None
	for upstream, pattern in _MENTIONS:
		for match in pattern.finditer(text):
			if match.start() < signal_at:
				if before is None or match.start() > before[1]:
					before = (upstream, match.start())
			elif after is None or match.start() < after[1]:
				after = (upstream, match.start())
	nearest = before or after
	if nearest:
		return nearest[0]
	if _IMPLIED_OPENAI.search(text):
		return "openai"
	if _IMPLIED_ANTHROPIC.search(text):
		return "anthropic"
	return ""


def _fill_provider(headline: str, text: str) -> str:
	"""Replace the ``{provider}`` placeholder; with no upstream to name, drop it entirely."""
	if "{provider}" not in headline:
		return headline
	label = SUBSCRIPTION_LABELS.get(subscription_upstream_from_error(text))
	return headline.replace("{provider}", label) if label else "Sign-in expired"


def classify_error_text(raw) -> str:
	"""Return the first matching rule code for ``raw`` (any shape), else ``gateway``."""
	text = _text_of(raw)
	return next((code for code, pattern, _ in _RULES if pattern.search(text)), "gateway")


def headline_for(raw) -> str | None:
	"""The user-facing headline of the first rule that matches ``raw``, or None when
	no rule does. The same text the chat shows above a failed turn, for callers that
	must say why something failed away from the chat (a macro run row)."""
	text = _text_of(raw)
	# A failover in which every model failed for ONE cause is that cause, not "all models
	# are unavailable" (#125): the chat card names it the same way.
	causes = {part["code"] for part in model_failures(text) if part["code"]}
	if len(causes) == 1:
		code = causes.pop()
		for rule_code, _pattern, headline in _RULES:
			if rule_code == code and headline:
				return _fill_provider(headline, text)
	for _, pattern, headline in _RULES:
		if headline and pattern.search(text):
			return _fill_provider(headline, text)
	return None


# "All models failed (2): <provider>/<model>: <reason> | <provider>/<model>: <reason>": the agent
# runtime's report of a failover run in which every model failed, one cause per model.
# KEEP IN SYNC with modelFailures in turn_errors.mjs (fixtures/model_failures.json pins both).
_FAILOVER_HEAD = re.compile(r"\bAll models failed \((\d+)\):\s*", _FLAGS)
_FAILOVER_SPLIT = re.compile(r"\s+\|\s+")
_FAILOVER_PART = re.compile(r"^([\w.-]+)/([^\s:]+):\s*\S", _FLAGS)
# A part stored cut before its colon still names its provider ("anthropic/claude-...").
_CLIPPED_PROVIDER = re.compile(r"^([\w.-]+)/", _FLAGS)
# A pool proxy answers under its own alias; the model it was asked for is named in the reason.
_NAMED_MODEL = re.compile(r"\bfor model ([\w.:+-]+)", _FLAGS)
_RETRY_AFTER = re.compile(r"\bretry-after:\s*(\d+)\s*s", _FLAGS)
# "Try again in ~29 min", "resets in 2 hours", "retry in 3 days".
_WAIT_IN = re.compile(
	r"\b(?:try again|retry|resets?)\s+in\s+(?:about\s+|~\s*)?(\d{1,7})\s*"
	r"(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h|days?|d)\b",
	_FLAGS,
)
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
# "Provider openai is in cooldown" / "... has auth issue (skipping all models)" are the effect of an
# earlier failure of that provider, not causes of their own.
_COOLDOWN = re.compile(r"\bis in cooldown\b", _FLAGS)
_AUTH_EFFECT = re.compile(r"\bhas auth issue\b", _FLAGS)


def _is_effect(code: str, text: str) -> bool:
	return (code == "rate-limit" and bool(_COOLDOWN.search(text))) or (
		code == "authentication" and bool(_AUTH_EFFECT.search(text))
	)


# Older rows were stored cut at 240 characters ("... | anthropic/claude-...").
_CUT_TAIL = re.compile(r"(?:\.\.\.|\u2026)\s*$")


def _wait_seconds(text: str) -> int | None:
	"""The wait a text states, in seconds: ``Retry-After: Ns`` first, else "try again in ~29 min"."""
	retry = _RETRY_AFTER.search(text)
	if retry:
		return int(retry.group(1))
	wait = _WAIT_IN.search(text)
	return int(wait.group(1)) * _UNIT_SECONDS[wait.group(2)[0].lower()] if wait else None


def _failover_part(segment: str, is_last: bool) -> dict:
	cut = is_last and bool(_CUT_TAIL.search(segment))
	named = _FAILOVER_PART.match(segment)
	if not named:
		clipped = _CLIPPED_PROVIDER.match(segment)
		return {
			"model": "",
			"provider": clipped.group(1).lower() if clipped else "",
			"cause_text": segment,
			"code": "",
			"cooldown": False,
			"retry_after_s": None,
		}
	code = classify_error_text(segment)
	if cut and code == "gateway":
		code = ""  # a reason cut mid-sentence that no rule recognises says nothing
	model = _NAMED_MODEL.search(segment)
	return {
		"model": model.group(1) if model else named.group(2),
		"provider": named.group(1).lower(),
		"segment": segment,
		"cause_text": segment,
		"code": code,
		"cooldown": _is_effect(code, segment),
		"retry_after_s": _wait_seconds(segment),
	}


def _inherit_cooldown_cause(parts: list[dict]) -> None:
	"""A cooling-down model takes the cause a sibling of the same provider names."""
	for part in parts:
		if not part["cooldown"]:
			continue
		cause = next(
			(
				other
				for other in parts
				if other["provider"] == part["provider"]
				and not other["cooldown"]
				and other["code"] not in ("", "gateway")
			),
			None,
		)
		if cause:
			part.update(
				code=cause["code"],
				cooldown=False,
				cause_text=cause["cause_text"],
				retry_after_s=cause["retry_after_s"],
			)


def model_failures(raw) -> list[dict]:
	"""One entry per failed model of a failover error, ``[]`` for any other text. Each entry:
	``model`` (the id the customer picked), ``code`` (that part's rule code, ``""`` when the part
	was cut off before its reason), ``upstream`` (for a dead sign-in) and ``retry_after_s``.
	A model in cooldown (or skipped for its provider's auth issue) takes the cause a sibling of
	the same provider names."""
	text = _text_of(raw)
	head = _FAILOVER_HEAD.search(text)
	if not head:
		return []
	count = int(head.group(1))
	pieces = [piece.strip() for piece in _FAILOVER_SPLIT.split(text[head.end() :])]
	# After the N parts the head announces, a piece with no "provider/model:" prefix is the run's
	# own summary of the last failure: it adds to that model's cause and is never a model.
	summary, parts = [], []
	for i, segment in enumerate(pieces):
		if i >= count and not _FAILOVER_PART.match(segment):
			summary.append(segment)
		else:
			parts.append(_failover_part(segment, i == len(pieces) - 1))
	last = next((part for part in reversed(parts) if part["model"]), None)
	if last and summary:
		last["cause_text"] = " | ".join([last["segment"], *summary])
		last["code"] = classify_error_text(last["cause_text"])
		last["cooldown"] = _is_effect(last["code"], last["segment"])
		last["retry_after_s"] = _wait_seconds(last["cause_text"])
	_inherit_cooldown_cause(parts)
	return [
		{
			"model": part["model"],
			"code": part["code"],
			"upstream": subscription_upstream_from_error(part["cause_text"])
			if part["code"] == "subscription-expired"
			else "",
			"retry_after_s": part["retry_after_s"],
		}
		for part in parts
	]


def model_wait(raw) -> tuple[str, int | None]:
	"""``(model, seconds)`` from a single model's usage-cap text ("... for model gpt-5.6-terra ...
	Retry-After: 169907 seconds", "... Try again in ~29 min"), ``("", None)`` for what it does not name."""
	text = _text_of(raw)
	model = _NAMED_MODEL.search(text)
	return (model.group(1) if model else "", _wait_seconds(text))
