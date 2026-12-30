"""HTTPS client for the Jarvis admin (jarvis_admin) app.

Authenticated calls prefer a short-lived OAuth bearer token: the bench
exchanges the customer's password (Jarvis Settings.jarvis_admin_customer_password,
username = jarvis_admin_customer_email) for an access token at admin's native
Frappe OAuth endpoint using the shared public client id `jarvis-bench`, caches
it in Redis, and sends `Authorization: Bearer <access_token>`. Customers
onboarded before OAuth (no password stored) fall back to the legacy native
api_key:api_secret (`Authorization: token <api_key>:<api_secret>`) - admin
accepts both during the migration window.

Guest calls (signup, get_plans) skip the header entirely; their admin
endpoints are @frappe.whitelist(allow_guest=True).
"""

import ipaddress
import json
import os
import re
import shutil
import ssl
import tempfile
import time

import frappe
import requests

from jarvis.chat import site_pin
from jarvis.exceptions import (
	AdminAmbiguousError,
	AdminAuthError,
	AdminContractError,
	AdminRateLimitedError,
	AdminRejectedError,
	AdminUnreachableError,
	AdminValidationError,
)

# Outer bench->admin HTTP budget. It MUST sit strictly ABOVE the admin's own
# admin->agent leg (now 100s) so the bench never hangs up on an apply the admin
# is still driving and writes a spurious "failed" over creds that land seconds
# later (the onboarding livelock, audit F1/F2). 150s = the 100s admin->agent
# budget + headroom for the HTTPS round-trip and admin's handler/response
# serialization. Increase both together if the admin->agent leg grows.
DEFAULT_TIMEOUT_S = 150

# OAuth password-grant config. The bench exchanges the customer's password
# (Jarvis Settings.jarvis_admin_customer_password) for short-lived bearer
# tokens against admin's native Frappe OAuth token endpoint, using the shared
# public client id. Authenticated calls prefer the bearer; calls fall back to
# the legacy api_key:api_secret when no password is stored (pre-OAuth
# customers, dual-auth migration window).
_OAUTH_CLIENT_ID = "jarvis-bench"
_OAUTH_TOKEN_PATH = "/api/method/frappe.integrations.oauth2.get_token"
_OAUTH_SCOPE = "all openid"
# Site-scoped Redis cache for the access/refresh tokens (frappe.cache() is
# per-site). Admin credentials are a per-site singleton, so one key suffices.
_OAUTH_CACHE_KEY = "jarvis:admin_oauth_token"
# Re-mint this many seconds before the cached access token's stated expiry so
# a request can't race past the boundary.
_OAUTH_EXPIRY_SKEW_S = 60
# Upper bound the cache entry lives, so the refresh token outlives the
# (~15min) access token; on entry expiry we re-mint with the password grant.
_OAUTH_CACHE_TTL_S = 24 * 60 * 60
# Frappe 16.35+ refuses the password grant outright (invalid_grant). After the
# admin refuses it, skip the token endpoint for this long and use api_key:api_secret
# directly, so each admin call does not pay a doomed round trip and an Error Log row.
_OAUTH_REFUSED_KEY = "jarvis:admin_oauth_grant_refused"
_OAUTH_REFUSED_TTL_S = 60 * 60
# OAuth error codes that mean "this grant will not work here", as opposed to a blip.
_OAUTH_REFUSAL_ERRORS = frozenset(
	{"invalid_grant", "unsupported_grant_type", "unauthorized_client", "invalid_client"}
)

# The admin control-plane app namespace. SWITCH TO V2: v2 is now the default
# control plane. Every admin /api/method path is built under this namespace via
# _m(). Pin a bench back to v1 with `set-config jarvis_admin_app jarvis_admin`.
# Read fresh via frappe.conf each call so a config change is honored without a
# worker restart — same rationale as _admin_url()'s fresh frappe.conf read.
# (Deliberately does NOT cover _OAUTH_TOKEN_PATH, which is Frappe-native and
# un-namespaced.)
_DEFAULT_ADMIN_APP = "jarvis_admin_v2"


def _admin_app() -> str:
	return (frappe.conf.get("jarvis_admin_app") or "").strip() or _DEFAULT_ADMIN_APP


def _m(dotted: str) -> str:
	"""Build an admin /api/method path under the configured admin-app namespace.
	e.g. _m("api.tenant.renew") -> "/api/method/jarvis_admin_v2.api.tenant.renew"."""
	return f"/api/method/{_admin_app()}.{dotted}"


# Cap on the cross-boundary message length. Long messages (e.g. a Frappe
# 500 with a 10KB traceback that happens to embed a token mid-frame) get
# truncated at the admin_client edge so they can't blow up
# ``last_sync_status`` (a Data field) or burn Error Log rows. Anything
# longer than this lands in Error Log only.
_MAX_MESSAGE_CHARS = 500

# Patterns to redact before any admin response text is allowed to cross
# the boundary into an Admin*Error message (which then becomes the body of
# ``last_sync_status`` via jarvis_settings.py and the Error Log via
# frappe.log_error). Even though admin's whitelisted endpoints are not
# supposed to echo secrets, defense-in-depth: a future admin handler
# raising ``frappe.throw("body was %s" % body)`` would otherwise reflect
# the request's api_key / api_secret / refresh_token straight back into
# the bench's status field. Punch-list "secret values can leak to
# last_sync_status/Error Log via upstream passthrough" from the
# 2026-06-16 cross-repo review.
# Each entry is (pattern, replacement). The replacement keeps whatever names
# the credential (the keyword, the URL up to its "?", the JSON key) so an
# operator can still tell what kind of error it was; only the value goes.
#
# This scrub also serves text that is not an admin envelope (a macro run's
# stored reason, the voice errors): the text of an HTTP library's exception,
# which carries the request's URL and headers, and an upstream's raw body.
#
# Three rules the patterns are written to, each pinned by a test:
#   - LINEAR, and capped as well. No pattern may rescan a run of characters from
#     more than one starting point: every unbounded class is anchored on a
#     literal that the class itself cannot contain ("://", "?", a quote, a
#     keyword followed by whitespace), a class that could overlap its anchor is
#     bounded ({0,40}), and a lookahead reads each character once. The JWT
#     pattern was the exception until it was rewritten (see its entry). The test
#     times every pattern on 200 KB of the shapes that were slow; that is a
#     sample, not a proof, so _scrub_secrets also cuts its input to
#     _MAX_SCRUB_INPUT_CHARS before any pattern runs.
#   - IDEMPOTENT. Scrubbing scrubbed text changes nothing (one shape is known
#     to redact more on a second pass, see the limits below). The ORDER carries
#     this: a pattern never produces text that an EARLIER pattern would match on
#     a second pass. The named parameter goes first because it can remove a "/"
#     or "?" that kept the userinfo pattern off; the query string goes last
#     ("x?Authorization: v" becomes "x?Authorization=[REDACTED]", which is a
#     query string); the keyword pattern, now after the quoted-key one, keeps a
#     line break it matched across, so it cannot join two lines into a quoted
#     value. Pinned by the hand-written cases and a seeded run of generated text.
#   - An unlabelled value with no known shape still passes: nothing tells it
#     from an ordinary id.
#
# Known limits (each one is a choice, not an oversight):
#   - a userinfo password holding a raw "/", "?", "#", ",", '"', "<" or ">" is
#     not redacted ("https://u:pa?ss@host"); see the userinfo entry for why
#   - a raw '"', "<", ">" or backtick inside a query string ends the redaction
#     there, so a parameter after it is only caught if its name is on the named
#     list (HTTP libraries percent-encode all four):
#     'https://h/x?a="1"&session=abc' keeps '"1"&session=abc'
#   - a quoted key's value that is a number, a list or a nested object is left
#     ({"password": 73519462}, {"api_key": ["..."]}), as is JSON escaped twice
#   - a quoted value left open at the end of a LINE, not of the text, is left:
#     '{"api_key": "abc\nmore'. So are an escaped value holding a backslash
#     ('{\"password\": \"pa\\\\ss\"}'), a string prefix other than b
#     ("{'api_key': rb'abc'}"), a bytes key ("{b'X-Jarvis-Token': b'abc'}") and
#     an unquoted value ('{"api_key": abc}')
#   - keys that do not name a credential are not matched ("key", "sig", "auth",
#     "session_id"), nor a key holding a space or longer than 40 + 40 characters
#   - an unquoted label the keyword list lacks is not matched: "Cookie: sid=abc",
#     "token: abc", "passwd=abc", and a FIRST form-body parameter ("token=abc&a=1").
#     A header is matched when it is named X-...-Token, X-...-Key or X-...-Secret
#     ("X-Jarvis-Token: abc"), with at most three words between
#   - Authorization: Digest loses its first parameter only ('Authorization: Digest
#     username="bob", response="abc"' keeps 'response="abc"'), and a scheme other
#     than Bearer, Basic, Digest or token loses only its scheme word
#   - a bare Bearer value stops at the first character outside its set ("Bearer
#     abc1defg,abc" keeps ",abc") and a quoted one is not matched ('Bearer "abc"')
#   - "token KEY:SECRET" needs 6+ characters each side, letters and digits only
#     ("token abcdef_123456:abc" is left), and either a digit somewhere or 8+
#     characters on one side ("token abcdefg:hijklmn" is left)
#   - a keyword's unquoted value ends at the first space: "password: hunter2 abc"
#     keeps " abc"
#   - a userinfo with no "://" before it is left ("curl -u admin:abc https://h"),
#     as are key shapes with no pattern ("ghp_...", "AKIA...", a bare Basic value)
#   - a JWT glued to a non-ASCII letter IS redacted ("cl\u00e9" + JWT gives
#     "cl\u00e9[REDACTED]"), which the word-boundary form of the pattern left alone
#   - scrubbing twice can redact MORE than scrubbing once in one shape, an escaped
#     key whose value the pattern cannot close: '\"api_key\": \"password:-\'
#     gives '\"api_key\": \"password=[REDACTED]', then '\"api_key\":
#     \"[REDACTED]\"'. Nothing is ever un-redacted by a second pass
#   - the other way round, text that holds no secret is still redacted when it
#     has the shape of one: "password: must be 8 characters", {"max_tokens":
#     "4096"}, "Bearer https://host/api", "cond?a=1:b", "ssh://git@host",
#     "a=1&key=name&order=asc", "url='https://h/x?a=1',status=500" (a URL with no
#     space after its closing quote loses what is glued to it)
#
# Characters a quoted value may hold: anything but its own quote and a newline,
# with a backslash escape taken whole.
_DQ = r'"(?:[^"\\\n]|\\.)*"'
_SQ = r"'(?:[^'\\\n]|\\.)*'"
# The same value with no closing quote before the END OF THE TEXT: what is left
# when a caller, or the input cap, cut the text in the middle of it.
_DQ_CUT = r'"(?:[^"\\\n]|\\.)*\\?\Z'
_SQ_CUT = r"'(?:[^'\\\n]|\\.)*\\?\Z"
_QUOTED = _DQ + "|" + _SQ
_QUOTED_CUT = _DQ_CUT + "|" + _SQ_CUT
# A value in JSON that is itself inside a JSON string: \"value\" (or cut short).
_ESCAPED_DQ = r'\\"[^"\\\n]*(?:\\"|\Z)'
_JWT_CHAR = r"[A-Za-z0-9_\-]"

# Where a query string ends: at whitespace, a double quote, an angle bracket or
# a backtick, and nowhere else. A ")", "]", "," or "'" does NOT end it: all four
# are legal inside a query, and stopping at them left the parameters after
# "?ids=[1],[2]" in the clear. When the scrubber cannot tell, it redacts.
_URL_END = r"""\s"<>`"""
# What is handed back from the END of a redacted value: the punctuation that
# closes whatever the URL sat in, and a backslash (the escape of the quote that
# stopped the match). It is only ever the run right before the end, so
#   [the docs](https://h/docs?page=2). Then   keeps  ). Then
#   url='https://h/x?a=1', status=500         keeps  ', status=500
# while "?filter=(a),(b)&sig=..." and "?a=1),sig=..." go whole. No "?" here: it
# starts a query string, and one handed back by the named-parameter pattern was
# redacted by the query-string pattern and read as a value on a second pass.
_URL_TRAILING = ")]',.;:!\\"


def _url_value_gone(m: re.Match) -> str:
	"""What stood before the value, then [REDACTED], then the closing punctuation
	the value ended in. A value that is nothing but punctuation is left as it is,
	and a marker another pattern left at the end keeps its own "]"."""
	value = m["value"]
	kept = len(value.rstrip(_URL_TRAILING))
	if value.endswith("[REDACTED]", 0, kept + 1):
		kept += 1
	if not kept:
		return m[0]
	return f"{m['lead']}[REDACTED]{value[kept:]}"


def _quoted_value_gone(m: re.Match) -> str:
	"""The key as written, the value replaced inside its own kind of quote, so the
	text stays balanced (a bytes prefix goes, a cut value gets its quote back)."""
	value = m["value"]
	quote = '\\"' if value.startswith("\\") else value.lstrip("bB")[0]
	return f"{m[1]}{m[2]}{m[1]}: {quote}[REDACTED]{quote}"


def _keyword_value_gone(m: re.Match) -> str:
	"""keyword=[REDACTED], keeping a line break that stood between the keyword and
	its value. Dropping it would join two lines, and a quoted value the quoted-key
	pattern left alone (it does not cross lines) would match on a second pass."""
	before = "\n" if "\n" in m["before"] else ""
	after = "\n" if "\n" in m["after"] else ""
	return f"{m[1]}{before}={after}[REDACTED]"


_SECRET_PATTERNS = (
	# A NAMED credential parameter with no "?" before it: a form body, a fragment,
	# a matrix parameter. (After a "?" the whole query string goes, last entry.)
	# The parameter's name survives and so do the other parameters.
	#   grant_type=client&token=abc&scope=all -> grant_type=client&token=[REDACTED]&scope=all
	#   https://h/cb#id_token=abc             -> https://h/cb#id_token=[REDACTED]
	(
		re.compile(
			r"(?i)(?P<lead>[&#;](?:access[_-]?token|id[_-]?token|api[_-]?key|token|key|signature|sig|secret)=)"
			r"(?P<value>[^&#" + _URL_END + r"]+)"
		),
		_url_value_gone,
	),
	# URL userinfo: everything between "://" and the last "@" before the path.
	#   redis://:hunter2@host:6379/0      -> redis://[REDACTED]@host:6379/0
	#   https://ghp_token@github.com/x    -> https://[REDACTED]@github.com/x
	#   https://user:p@ss@host/x          -> https://[REDACTED]@host/x
	# The userinfo cannot hold "/", "?", "#" or a space, so "https://host:8443/x",
	# "https://host:8443?x=a@b" and an e-mail address beside a URL are left alone.
	# Nor a comma, a double quote or an angle bracket: a URL followed by an e-mail
	# address with no space between ('{"url":"https://h","email":"a@b.c"}',
	# "https://h,a@b.c") was read as a userinfo, and the host was replaced by the
	# mail domain. A password with one of those raw in it is the price.
	# A bare user name goes too ("ssh://git@host"): it cannot be told from a token.
	(re.compile(r"""://[^/\s?#,"<>]*@"""), "://[REDACTED]@"),
	# Authorization: <scheme> VALUE. The scheme word is part of the match, so the
	# token after it goes too.
	#   Authorization: Bearer abc123      -> Authorization=[REDACTED]
	#   Authorization: token key:secret   -> Authorization=[REDACTED]
	(
		re.compile(r"(?i)\b((?:proxy-)?authorization)\s*[=:]\s*(?:(?:bearer|basic|digest|token)\s+)?\S+"),
		r"\1=[REDACTED]",
	),
	# Bearer VALUE with no "Authorization:" in front. The value must look like a
	# token (8+ token characters with a digit among them, or 20+ of them), so
	# prose such as "Bearer authentication failed" is not eaten. ":" is a token
	# character: a "key:secret" value used to keep everything after the colon.
	#   Bearer abc123tokenvalue was refused -> Bearer [REDACTED] was refused
	#   Bearer abcdef123456:s3cr3t          -> Bearer [REDACTED]
	(
		re.compile(
			r"(?i)\b(bearer)\s+"
			r"(?=[A-Za-z0-9._~+/:\-]*\d|[A-Za-z0-9._~+/:\-]{20,})"
			r"[A-Za-z0-9._~+/:\-]{8,}=*"
		),
		r"\1 [REDACTED]",
	),
	# token KEY:SECRET, Frappe's own API-key scheme (the header this client sends
	# when it has no OAuth token), with no "Authorization:" in front. Six or more
	# characters each side, and either a digit somewhere or eight or more on one
	# side. Short words with no digit are a sentence ("token refresh:failed");
	# anything longer could be a credential, so it goes.
	#   token 1a2b3c4d5e:f6g7h8i9j0           -> token [REDACTED]
	#   token abcdefabcdefabc:fedcbafedcbafed -> token [REDACTED]
	(
		re.compile(
			r"(?i)\b(token)\s+"
			r"(?=[A-Za-z]*\d|[A-Za-z0-9]{8}|[A-Za-z0-9]+:(?:[A-Za-z]*\d|[A-Za-z0-9]{8}))"
			r"[A-Za-z0-9]{6,}:[A-Za-z0-9]{6,}"
		),
		r"\1 [REDACTED]",
	),
	# A QUOTED key with a quoted value: JSON, or the repr of a dict (a request
	# body or a headers dict echoed in an error). The keyword pattern below needs
	# "=" or ":" right after the keyword, so the closing quote of a key hides it.
	# Any key that NAMES a credential counts, whatever else is in it.
	#   {"api_key": "sk-abc"}                -> {"api_key": "[REDACTED]"}
	#   {'Authorization': 'token key:secret'} -> {'Authorization': '[REDACTED]'}
	#   {"X-Jarvis-Token": "abc"}            -> {"X-Jarvis-Token": "[REDACTED]"}
	#   {\"api_key\": \"abc\"}               -> {\"api_key\": \"[REDACTED]\"}
	#   {"api_key": "abc   (cut there)       -> {"api_key": "[REDACTED]"
	# A value that is not a string is left: {'password': ['This field is required']}.
	# So is "token_type", which names the scheme ("Bearer") and never holds a
	# credential. The key's quote must open a key (start of text, or after a space
	# or one of "{,([" ), never close something else.
	# BEFORE the keyword pattern: in {"error": "bad password:", "api_key": "abc"}
	# that one reads '", "' as the quoted value of "password:" and takes the next
	# key with it, which left "abc" behind when it ran first.
	(
		re.compile(
			r"(?i)(?<![^\s{,(\[])(\\?[\"'])(?!token_type\1)([\w.\-]{0,40}"
			r"(?:token|secret|passw(?:or)?d|api[_-]?key|private[_-]?key|authorization|cookie)"
			r"[\w.\-]{0,40})\1\s*:\s*"
			r"(?P<value>[bB]?(?:" + _QUOTED + r"|" + _QUOTED_CUT + r")|" + _ESCAPED_DQ + r")"
		),
		_quoted_value_gone,
	),
	# api_key=VALUE / api_secret=VALUE / password: VALUE / etc. The keyword
	# survives, the value goes: a quoted value whole (spaces included, and
	# whatever is glued to its closing quote; to the end of the text when a cut
	# left it open), anything else up to whitespace.
	#   api_key=sk-abc is invalid        -> api_key=[REDACTED] is invalid
	#   password: "correct horse" failed -> password=[REDACTED] failed
	#   X-Jarvis-Token: abc was sent     -> X-Jarvis-Token=[REDACTED] was sent
	# The last keyword is any header named X-...-Token, X-...-Key or X-...-Secret
	# (the plugin's own X-Jarvis-Token, X-Auth-Token, X-Amz-Security-Token). At
	# most three words between: each word is anchored on the "-" that ends it, so
	# a long run of them is read once from each "x" that starts a word.
	(
		re.compile(
			r"(?i)\b("
			r"api[_-]?key|api[_-]?secret|client[_-]?secret|"
			r"access[_-]?token|refresh[_-]?token|"
			r"authorization|bearer|password|secret|"
			r"x-(?:[a-z0-9]+-){0,3}(?:token|key|secret)"
			r")(?P<before>\s*)[=:](?P<after>\s*)"
			r"(?:" + _DQ + r"\S*|" + _SQ + r"\S*|" + _DQ_CUT + r"|" + _SQ_CUT + r"|\S+)"
		),
		_keyword_value_gone,
	),
	# OpenAI / Anthropic-style key prefixes (sk-..., sk-ant-..., etc.)
	# without an explicit keyword. Conservative threshold (20+ chars)
	# so we don't false-positive on short literals like "sk-1".
	#   key sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUV rejected -> key [REDACTED] rejected
	(re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b"), "[REDACTED]"),
	# RFC 7519 JWTs (id_token / access_token shapes): eyJ<10+>.<segment>.<segment>
	#   id_token rejected: eyJ0eXAiOiJKV1QifQ.abcde123.sig456 -> id_token rejected: [REDACTED]
	#   tok-eyJ0eXAiOiJKV1QifQ.abcde123.sig456                -> tok-[REDACTED]
	# It matches what r"\beyJ<10+>\.<segment>\.<segment>\b" matches (a test holds
	# the two equal on generated text). That shorter form was quadratic: "-" is a
	# segment character AND a word boundary, so every "-eyJ" in one long run was
	# a fresh start that read to the end of the run (10 s on 200 KB of "-eyJ").
	# Here a match can only START at the start of a run, the lookahead proves the
	# two dots and a last segment are there before anything is tried, and group 1
	# is the part of the run in front of "eyJ" ("tok-"), which is kept.
	(
		re.compile(
			r"(?<!" + _JWT_CHAR + r")"
			r"(?=" + _JWT_CHAR + r"*\." + _JWT_CHAR + r"+\.-*[A-Za-z0-9_])"
			r"((?:[A-Za-z0-9_]*-)*?)"
			r"eyJ" + _JWT_CHAR + r"{10,}\." + _JWT_CHAR + r"+\." + _JWT_CHAR + r"+\b"
		),
		r"\1[REDACTED]",
	),
	# The WHOLE query string of a URL or path, whatever its parameters are called.
	# A list of credential names (token, key, sig, ...) missed the ones nobody
	# listed: an S3 presigned URL carries X-Amz-Signature and X-Amz-Security-Token.
	#   https://h/x?page=2&token=abc returned 403 -> https://h/x?[REDACTED] returned 403
	#   with url: /b/k?X-Amz-Signature=9f8a (Caused -> with url: /b/k?[REDACTED] (Caused
	#   {"url":"https://h/x?a=1","status":"failed"} -> {"url":"https://h/x?[REDACTED]","status":"failed"}
	#   https://h/x?ids=[1],[2]&session=abc failed -> https://h/x?[REDACTED] failed
	# It ends where the URL has certainly ended (_URL_END), and the punctuation
	# it ends in is handed back (_URL_TRAILING). The "?" must be followed by
	# name=value with no space, so "Did it work? key=value" and "Invalid field
	# ?token= in filter" are left alone. The name may hold anything a value may:
	# "?a,b=..." and "?a(1)=2&..." were skipped when it could not.
	(
		re.compile(r"(?P<lead>\?)[^?=" + _URL_END + r"]+=(?P<value>[^" + _URL_END + r"]+)"),
		_url_value_gone,
	),
)

# The most text the patterns are ever run on. No caller shows more than
# _MAX_MESSAGE_CHARS of the result (a macro run's reason is cut to 2,000 before
# it gets here), so 40 times that loses nothing unless more than 19,500
# characters of redacted material come first. It bounds the cost of a pattern
# that turns out slower than its test shows: the old JWT pattern took about
# 100 ms on its worst 20,000 characters, against 10 s on 200,000 (measured locally).
_MAX_SCRUB_INPUT_CHARS = 20_000
# How far back from the cap the cut may go to land on whitespace.
_MAX_CUT_BACKOFF_CHARS = 200
# Starts with a space, so it is not glued to the last word. No pattern ever
# sees it: _scrub_secrets takes it off before the patterns run and puts it back
# after ("password= ...[truncated]" was read as a keyword and its value).
_TRUNCATED = " ...[truncated]"


def _apply_patterns(text: str) -> str:
	for pat, repl in _SECRET_PATTERNS:
		text = pat.sub(repl, text)
	return text


def _scrub_secrets(text: str) -> str:
	"""Strip token-shaped substrings from text crossing the admin_client
	boundary. Truncate to ``_MAX_MESSAGE_CHARS`` so a 10KB Frappe traceback
	can't pollute ``last_sync_status``.

	Text longer than ``_MAX_SCRUB_INPUT_CHARS`` is cut BEFORE the patterns run,
	and the result always carries the truncation marker: the part that was not
	scrubbed is never returned. The cut goes back to the last whitespace when
	there is one within ``_MAX_CUT_BACKOFF_CHARS``, so a credential is not left
	as a prefix no pattern knows. Further back than that it stays at the cap: a
	minified body with one early space was cut down to its first word.

	The patterns run a second time on the text as cut for the message, so a
	value that cut left open is redacted here and not on some later pass. The
	result is cut to the same length again: it is never longer than
	``_MAX_MESSAGE_CHARS`` plus the marker.

	Idempotent: scrubbing already-scrubbed text leaves [REDACTED] markers
	intact (a pattern that matches one again rewrites it to itself), and the
	truncation marker stays where it is.
	"""
	if not text:
		return text
	cut = text.endswith(_TRUNCATED)
	if cut:
		text = text[: -len(_TRUNCATED)]
	if len(text) > _MAX_SCRUB_INPUT_CHARS:
		cut = True
		text = text[:_MAX_SCRUB_INPUT_CHARS]
		floor = _MAX_SCRUB_INPUT_CHARS - _MAX_CUT_BACKOFF_CHARS
		last_space = max(text.rfind(space, floor) for space in " \n\t")
		if last_space > 0:
			text = text[:last_space]
	out = _apply_patterns(text)
	if len(out) > _MAX_MESSAGE_CHARS:
		cut = True
		out = _apply_patterns(out[:_MAX_MESSAGE_CHARS])[:_MAX_MESSAGE_CHARS]
	return out + _TRUNCATED if cut else out


# DEFAULT_ADMIN_URL lives in hooks.py as a single source of truth for
# deployment-level constants; re-exported here so existing
# ``from jarvis.admin_client import DEFAULT_ADMIN_URL`` callers keep working.
# Override per-customer via ``Jarvis Settings.jarvis_admin_url``.
from jarvis.hooks import DEFAULT_ADMIN_URL


def _admin_url(settings) -> str:
	# A deliberately-set site/common config ``jarvis_admin_url`` is the
	# deployment's source of truth and WINS over the ``Jarvis Settings`` field.
	# A reinstall / re-provision can leave a stale dev value (e.g.
	# "http://127.0.0.1:8000") in the doctype field; letting that mask a
	# correctly-configured site config made the admin unreachable. Resolution
	# order: site/common config -> Jarvis Settings override -> hardcoded
	# fallback. Read FRESH via frappe.conf / get_default_admin_url() so a config
	# value added after worker start is honored without a restart (the
	# module-level DEFAULT_ADMIN_URL import binds once and would miss it).
	from jarvis.hooks import get_default_admin_url

	conf_url = (frappe.conf.get("jarvis_admin_url") or "").strip().rstrip("/")
	if conf_url:
		return conf_url
	return ((settings.jarvis_admin_url or "").rstrip("/")) or get_default_admin_url().rstrip("/")


# Payment gateways this bench build can launch in the wizard. Advertised to
# admin so it never returns a provider the SPA/desk checkout can't render
# (an older bench omits this, and admin falls back to razorpay).
SUPPORTED_PROVIDERS = ("razorpay", "cashfree")

# Plan-09 WS2 capability advert (frozen contract). Tells admin, in the
# signup-payment envelope, that this bench understands the admin-hosted pay page
# (``admin_pay_page_v1``) and which provider checkout SHAPES it can render. This
# is BEHAVIOR-NEUTRAL predeployment: today's admin ignores keys it does not
# declare as arguments (Frappe drops unknown form_dict entries — the same
# mechanism that lets ``supported_providers``/``jarvis_version`` ride an old
# admin), so nothing changes now. A later admin negotiates a token-only response
# for capable benches off this advert and hard-fails incapable ones
# pre-provider-object (plan-09 §R P0-4). The names here are the frozen contract —
# keep them in lockstep with the admin side; do NOT rename without a coordinated
# admin change. ``_client_capabilities()`` hands each caller a fresh dict so a
# body mutation can never corrupt the shared template.
PAY_PAGE_CAPABILITY = "admin_pay_page_v1"
PROVIDER_SHAPES = ("razorpay_order", "razorpay_mandate", "cashfree_order", "cashfree_mandate")


def _client_capabilities() -> dict:
	return {"pay_page": PAY_PAGE_CAPABILITY, "provider_shapes": list(PROVIDER_SHAPES)}


def _is_production_bench() -> bool:
	"""True on a bench booted in production mode (supervisor/systemd managed). Used
	only to decide whether an ``http://`` public origin is a misconfiguration worth
	warning about — the injection fix below is identical everywhere. Mirrors the
	admin-side ``origin._is_production_site`` (jarvis_admin_v2 WS5)."""
	return bool(
		frappe.conf.get("restart_supervisor_on_update") or frappe.conf.get("restart_systemd_on_update")
	)


_RESERVED_TLDS = frozenset(
	{
		"local",
		"localhost",
		"test",
		"example",
		"invalid",
		"internal",
		"corp",
		"home",
		"lan",
		"mail",
		"intranet",
	}
)


def _is_real_public_host(host: str) -> bool:
	"""A routable public domain (safe to force https on) vs a dev/internal host to leave as-is:
	dotted, not localhost, not an IP literal, alphabetic non-reserved TLD. Rejects jarvis.local
	(reserved), staging.v15 (non-alpha TLD), IPs, bare hosts; IDN xn-- reads non-public (keeps its scheme)."""
	if not host or "." not in host:
		return False
	if host == "localhost" or host.endswith(".localhost"):
		return False
	try:
		ipaddress.ip_address(host)
		return False
	except ValueError:
		pass
	tld = host.rsplit(".", 1)[-1]
	return tld.isalpha() and tld not in _RESERVED_TLDS


# Advertised in the signup body only when this bench is in Private mode (contract 4.2).
PRIVATE_NETWORK_CAPABILITY = "v1"


def _private_network_settings() -> tuple[str, str]:
	"""``(network_mode, public_address)`` from Jarvis Settings, blank when unset.

	Read with get_single_value (no document load). ``cache=False`` so a value written
	earlier in the same process is seen. Never raises: between a code deploy and its
	``bench migrate`` the fields do not exist and get_single_value throws, and a bench in
	that state is simply not private."""
	try:
		mode = (frappe.db.get_single_value("Jarvis Settings", "network_mode", cache=False) or "").strip()
		address = (frappe.db.get_single_value("Jarvis Settings", "public_address", cache=False) or "").strip()
	except Exception:
		return "", ""
	return mode, address


def private_public_address() -> str:
	"""The canonical public address when this bench finished the private setup (mode is
	Private AND the address passes the rules), else ``""``. Reads stored settings only -
	never the request Host, which is spoofable."""
	from jarvis.network_address import check_public_address, private_test_mode

	mode, address = _private_network_settings()
	if mode != "Private":
		return ""
	normalized, problem = check_public_address(address, test_mode=private_test_mode())
	return "" if problem else normalized


def is_private_mode() -> bool:
	"""True when the private setup is complete (see ``private_public_address``)."""
	return bool(private_public_address())


def _public_origin(trust_host: bool = False) -> str:
	"""The public origin the bench sends admin as ``frappe_site_url``. A configured ``host_name``
	(https) always wins; else ``get_url`` derives it from the request Host only when
	``allow_header_override`` is on.

	Only ``signup`` passes ``trust_host=True`` - a NEW account, so trusting the authenticated
	admin's own Host is self-scoped. Reconnect / replacement / lead keep it OFF: they target an
	EXISTING account by email, so a spoofed Host must not choose its URL. A real public domain
	reached over http is normalized to https.

	In Private mode (a completed private-network setup) the customer's confirmed public
	address wins over everything else: it is the only address the Jarvis server can use to
	call this site, and ``host_name`` keeps pointing at the private address for the links
	Frappe builds for staff (design 5.2)."""
	private = private_public_address()
	if private:
		return private
	from urllib.parse import urlsplit

	host_name = (frappe.conf.get("host_name") or frappe.conf.get("hostname") or "").strip()
	if host_name:
		if not host_name.startswith(("http://", "https://")):
			host_name = "https://" + host_name
		parts = urlsplit(host_name)
		if parts.scheme == "https" and parts.hostname and "." in parts.hostname:
			return f"https://{parts.hostname.lower()}"

	base = (frappe.utils.get_url(allow_header_override=trust_host) or "").rstrip("/")
	if trust_host:
		try:
			host = (urlsplit(base).hostname or "").lower().rstrip(".")
			if _is_real_public_host(host):
				return f"https://{host}"
		except Exception:
			pass  # never break signup; fall through to the raw base
	if base.startswith("http://") and _is_production_bench():
		frappe.logger("jarvis.onboarding").warning(
			"frappe_site_url resolved to an http base on a production bench; "
			"set host_name to an https origin (deploy readiness gates this)"
		)
	return base


def _request_origin() -> str:
	"""``scheme://host[:port]`` of the CURRENT browser request, as Frappe's own
	``get_host_name_from_request`` reads it: the first ``X-Forwarded-Proto`` token when it is
	http or https, else the request scheme; the request host. Lowercase, user info and default
	port dropped, no path. Blank when there is no request or the scheme is not http or https."""
	from urllib.parse import urlsplit

	request = getattr(frappe.local, "request", None)
	if request is None:
		return ""
	forwarded = (frappe.get_request_header("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
	scheme = forwarded if forwarded in ("http", "https") else (request.scheme or "").lower()
	try:
		parts = urlsplit(f"{scheme}://{request.host or ''}")
		host, port = (parts.hostname or "").lower(), parts.port
	except ValueError:
		return ""
	if scheme not in ("http", "https") or not host:
		return ""
	if ":" in host:
		host = f"[{host}]"
	default = 443 if scheme == "https" else 80
	return f"{scheme}://{host}" + (f":{port}" if port and port != default else "")


def _public_host_configured() -> bool:
	"""True only when this bench has a CONFIGURED public https host. Reads only
	site_config ``host_name`` (never the request Host header, which is
	spoofable). Accepts public domains and globally routable IPv4 addresses.
	No ``host_name``, a non-https scheme, or a local/reserved host blocks. Drives
	the localhost onboarding hard-block.

	Dev/e2e benches that need onboarding to work set a public-looking
	``host_name`` (e.g. ``https://jarvis-e2e.aerele.in``) in site_config - not
	a backdoor flag.

	CI runs on a fresh site with no configured host, so - like
	policy._llm_not_configured - the gate is inert under test unless a test opts
	in via ``frappe.flags.test_host_guard``. Otherwise every existing test that
	calls start_signup would fail on CI's fresh DB.

	Fails OPEN on any error: a probe failure must never block a legitimate
	signup - only a CONFIDENT non-public host reading blocks."""
	if frappe.flags.in_test and not frappe.flags.get("test_host_guard"):
		return True
	try:
		host_name = (frappe.conf.get("host_name") or frappe.conf.get("hostname") or "").strip()
		if not host_name:
			return False
		from urllib.parse import urlsplit

		if not host_name.startswith(("http://", "https://")):
			host_name = "https://" + host_name
		parts = urlsplit(host_name)
		if parts.scheme != "https":
			# Match _public_origin: a non-https host_name is not used there
			# either (it falls back to the spoofable request Host), so it must
			# not pass the guard.
			return False
		host = (parts.hostname or "").lower().rstrip(".")
		try:
			address = ipaddress.ip_address(host)
		except ValueError:
			return _is_real_public_host(host)
		# _public_origin does not yet preserve bracketed IPv6 authorities.
		return address.version == 4 and address.is_global and not address.is_multicast
	except Exception:
		return True


def _onboarding_host_ok() -> bool:
	"""May this bench onboard? True with a configured public host (the original rule,
	``_public_host_configured``) OR a completed private-network setup (design 5.3). Drives
	``assert_public_onboarding_host`` in ``start_signup``. The boot flag
	``jarvis_public_host_ok`` deliberately does NOT use this: it keeps meaning "a public
	host is configured", and the SPA reads ``jarvis_network_mode`` for the private case."""
	if _public_host_configured():
		return True
	return is_private_mode()


def assert_public_onboarding_host() -> None:
	"""Hard-block onboarding on a local/non-public bench (magic links + agent
	callbacks would silently fail). Purely host-based: dev/e2e benches need a
	public-looking ``host_name`` in site_config, not a bypass flag. Raises a
	user-facing ValidationError."""
	if _onboarding_host_ok():
		return
	frappe.throw(
		frappe._(
			"This site is running on a local or non-public address, so sign-in "
			"links and agent connections cannot reach it. Set a public host_name "
			"for this site and try again."
		),
		title=frappe._("Onboarding is not available here"),
	)


def signup(
	email: str,
	company_name: str,
	plan: str,
	coupon: str | None = None,
	provider: str | None = None,
	billing: dict | None = None,
	partner_code: str | None = None,
	terms_accepted=None,
	contact_consent=0,
) -> dict:
	"""Guest signup against admin. Returns admin's data dict, which carries a
	``payment_provider`` discriminator plus that gateway's checkout handles:
	Razorpay -> {api_key, api_secret, razorpay_key_id, amount_inr}; Cashfree ->
	{..., cashfree_app_id, cashfree_env, amount_inr}.

	The order handles depend on the plan, NOT on the gateway. Annual (and any
	non-autopay) plan is a one-shot order and comes back with
	``razorpay_order_id`` / ``cashfree_order_id`` + ``payment_session_id``. A
	paid MONTHLY plan is an autopay mandate instead and comes back with
	``razorpay_subscription_id`` / ``cashfree_subscription_id`` +
	``subscription_session_id``. Do not assume one-shot: an earlier version of
	this docstring did, and it was wrong for every monthly plan.

	When the admin's ``Jarvis Admin Settings.require_email_verification``
	flag is ON, the response is {..., pending_verification: True} with no order
	handles - deferred until the customer clicks the magic link and the bench
	polls ``get_signup_payment_state``.

	``provider`` (optional) requests a specific gateway; admin defaults to
	razorpay when omitted or unsupported.

	``billing`` (optional, Plan 01) is a typed snapshot admin normalizes and
	stores on the Customer in the signup transaction; the response echoes
	``billing_saved: true`` only when a NEW admin persisted it (an older admin
	drops the unknown kwarg and never echoes it).

	``partner_code`` (optional) is an opaque string admin resolves to a Partner
	and attributes the customer to. Sent verbatim, unvalidated - admin raises on
	an unknown code, and that error surfaces through the normal AdminValidationError
	path like any other signup rejection. An older admin that does not know the
	kwarg drops it silently.

	``terms_accepted`` / ``contact_consent`` (lead-capture + T&C, frozen contract):
	sent UNCONDITIONALLY, never omitted - unlike ``coupon``/``billing``/
	``partner_code`` above. Admin hard-rejects a signup with no truthy
	``terms_accepted`` (the only caller is the jarvis mirror, which always sends
	one), so there is no "omit when absent" case to preserve; an older admin that
	does not declare either kwarg drops it silently, same as any unknown kwarg.
	"""
	# Read once: two reads could straddle a settings change and send a Private-mode body
	# with a non-private URL (or the reverse).
	private_address = private_public_address()
	body = {
		"email": email,
		"company_name": company_name,
		"plan": plan,
		# signup is the only trust_host=True caller (new account, self-scoped).
		"frappe_site_url": private_address or _public_origin(trust_host=True),
		"supported_providers": list(SUPPORTED_PROVIDERS),
		"client_capabilities": _client_capabilities(),
		"terms_accepted": terms_accepted,
		"contact_consent": contact_consent,
	}
	if coupon:
		body["coupon"] = coupon
	if provider:
		body["provider"] = provider
	if billing:
		body["billing"] = billing
	if partner_code:
		body["partner_code"] = partner_code
	if private_address:
		# Contract 4.2: network_mode only in Private mode, with the capability that admin
		# requires for it (CLIENT_UPGRADE_REQUIRED otherwise). frappe_site_url above is
		# the customer's ``private_address``, not the browser origin.
		body["network_mode"] = "private"
		body["client_capabilities"] = {
			**_client_capabilities(),
			"private_network": PRIVATE_NETWORK_CAPABILITY,
		}
		# Where this customer's staff open the bench: admin returns the browser there after
		# payment, as the public address is often unreachable from the customer's own network.
		staff_origin = _request_origin()
		if staff_origin:
			body["staff_origin"] = staff_origin
	return _post_guest(path=_m("billing.signup.signup"), body=body)


def resume_pending_signup(
	plan: str,
	provider: str | None = None,
	*,
	billing: dict | None = None,
	partner_code: str | None = None,
	idempotency_key: str | None = None,
) -> dict:
	"""Authenticated failed-payment resume: re-issues checkout handles for the
	caller's own Pending Payment signup, optionally on a different plan/provider.
	Returns the same checkout-fields shape as signup's sync path (no credentials
	— the bench already holds them; that's how this call authenticates).

	``idempotency_key`` makes the retry safe to repeat: admin hashes it onto the
	subscription with the handles it mints, so a replay of the SAME key returns
	the intent that key already created instead of opening a second gateway
	object. A double-submitted wizard, a retried POST and a refreshed pay screen
	converge on one order. A key admin has not seen is a NEW intent, which is
	what a genuine second attempt after a decline needs - so the bench mints per
	attempt, not per lifetime (jarvis.onboarding_contract.next_idempotency_key).
	Omitted when None, exactly as an older bench sends nothing.

	Raises AdminContractError carrying admin's ``code`` on a coded conflict
	(PAYMENT_ALREADY_ACTIVE, SIGNUP_TERMINAL, ...); a plain AdminValidationError
	from an admin too old to send one."""
	body: dict = {"plan": plan, "client_capabilities": _client_capabilities()}
	if provider:
		body["provider"] = provider
	if billing:
		body["billing"] = billing
	if partner_code:
		body["partner_code"] = partner_code
	if idempotency_key:
		body["idempotency_key"] = idempotency_key
	return _post(path=_m("billing.signup.resume_pending_signup"), body=body)


def update_pending_billing(billing: dict) -> dict:
	"""Authenticated billing-only edit: update the caller's owned Pending Payment
	Customer WITHOUT re-issuing a payment intent (the post-intent Review & Pay
	"Edit" path). Returns admin's data (``billing_saved`` + normalized ``billing``
	summary). Raises AdminValidationError on a rejected payload or a non-resumable
	status."""
	return _post(path=_m("billing.signup.update_pending_billing"), body={"billing": billing})


def reconnect_eligibility(email: str, company_name: str = "") -> dict:
	"""Guest: would a reconnect for this (email, company) find anything? Read-only
	precursor to request_account_reconnect, so the wizard can offer the reconnect
	path only when it works. Short timeout - it gates a hint, never a decision:
	the caller treats any failure as "don't offer"."""
	return _post_guest(
		path=_m("billing.reconnect.can_reconnect"),
		body={"email": email, "company_name": company_name},
		timeout_s=8,
	)


def site_replacement() -> dict:
	"""Guest: was THIS site's account reconnected somewhere else?

	The only question a site whose credentials were rotated away can still ask -
	it can no longer authenticate, so it cannot be told over any other call.
	Returns ``{replaced, at, moved_to}``; treat any failure as "not replaced"."""
	return _post_guest(
		path=_m("billing.reconnect.check_site_replaced"),
		body={"frappe_site_url": _public_origin()},
		timeout_s=8,
	)


def request_account_reconnect(email: str, company_name: str = "") -> dict:
	"""Guest: start a fresh-bench reconnect to an EXISTING paid account (wiped
	site recovery). Admin emails a CODE to the registered address and returns an
	opaque request_id to poll — the response is identical whether or not the
	email matches an account. Nothing is re-paid. ``company_name`` disambiguates
	when one email owns several company accounts (multi-company identity)."""
	return _post_guest(
		path=_m("billing.reconnect.request_account_reconnect"),
		body={"email": email, "company_name": company_name, "frappe_site_url": _public_origin()},
	)


def get_reconnect_state(request_id: str, code: str = "") -> dict:
	"""Guest poll for the reconnect. Statuses: ``pending``, ``awaiting_code``
	(the customer must type the code mailed to them, or one support issued),
	``ready`` (+ api_key, api_secret, customer, customer_password), ``expired``.
	The code is what releases the credentials - request_id alone never does."""
	return _post_guest(
		path=_m("billing.reconnect.get_reconnect_state"),
		body={"request_id": request_id, "code": code},
	)


def redeem_reconnect_code(code: str, email: str = "") -> dict:
	"""Guest: redeem an OPERATOR-ISSUED reconnect code on this fresh bench — the
	request-less counterpart to get_reconnect_state. Admin verifies (code, email)
	together (the email is the second factor), rotates credentials NOW and re-points
	the account HERE, returning the SAME ready bundle get_reconnect_state does
	(status/api_key/api_secret/customer/customer_password/subscription_status). The
	site URL is server-derived via _public_origin() so the customer can't hand admin
	a different site's URL. Every failure is an identical generic ``{status:"invalid"}``
	(no code/account oracle)."""
	return _post_guest(
		path=_m("billing.reconnect.redeem_reconnect_code"),
		body={"code": code, "email": email, "frappe_site_url": _public_origin()},
	)


def get_signup_payment_state() -> dict:
	"""Authenticated poll. Returns one of:
	    {pending_verification: True}
	      - customer hasn't clicked the magic link yet
	    {pending_verification: False, razorpay_order_id, razorpay_key_id,
	     amount_inr}
	      - verification done; wizard can advance to Razorpay Checkout
	    {pending_verification: False, subscription_status: <other>}
	      - signup already completed (verification + payment both done)

	Uses the authenticated _post path with the api_key + api_secret the
	bench stashed at signup time. Only meaningful between the verification-
	on signup() return and the customer's click of the magic link; the
	wizard polls this on a "I've verified my email" button click.
	"""
	return _post(
		path=_m("billing.signup.get_signup_payment_state"),
		body={},
	)


def check_signup_payment_status() -> dict:
	"""Authenticated PROVIDER-TRUTH check on this signup's payment.

	The authoritative half of the payment surface, and the difference from
	``get_signup_payment_state`` is where the answer comes from: the poll reads
	admin's own subscription row and never asks a gateway whether money moved,
	while this asks the GATEWAY and converges a verified payment through the
	same activation seam a callback or a webhook would have used. It is what a
	customer whose checkout redirect died and whose webhook was lost can click -
	their money is captured at the gateway and nothing else in the flow will
	ever notice.

	Takes no arguments by contract: admin resolves the customer from the
	authentication this call carries and every remote identifier off their own
	row, so there is nothing a caller can substitute to aim a check at somebody
	else's payment.

	Same envelope as the poll (``code`` + the ``can_*`` capability flags), plus
	two facts only a check can state: ``gateway_consulted`` (whether a provider
	was really reached in THIS call - false when it failed and false when the
	answer came from the short cache) and ``awaiting_manual_reconciliation``
	(present only when true: the gateway holds money we could not credit to this
	exact subscription and generation, an operator is placing it, and a Pay
	affordance must be suppressed - the code stays the ordinary pending one
	because a decline here would invite a SECOND payment).

	Never creates or replaces an intent. A decline or a dead handle is a REPORT;
	opening the replacement is ``resume_pending_signup``'s job, on an explicit
	customer action. Rate-limited per customer: a 429 carrying
	``PAYMENT_CHECK_RATE_LIMITED`` is "wait and ask again", NOT a decline."""
	return _post(
		path=_m("billing.signup.check_signup_payment_status"),
		body={},
	)


def private_setup_info(*, timeout_s: int = 8) -> dict:
	"""Guest: is private-network onboarding on offer, and which public address does admin
	see this bench calling from? Returns ``{"enabled": bool, "caller_ip": str}`` (contract
	4.1). ``caller_ip`` is what the PublicAddress screen pre-fills. Short timeout: the
	callers run on a network that may DROP traffic to admin, and a long wait would freeze
	the first screen the customer sees."""
	return _post_guest(path=_m("api.network.private_setup_info"), body={}, timeout_s=timeout_s)


def reserve_private_host(*, timeout_s: int = 60) -> dict:
	"""Authenticated: the fleet host admin holds for this private-network customer, as
	``{"host_ip", "reach_url", "hold_until"}`` (contract 4.3). Admin makes the hold when the
	email link is clicked; this call makes it synchronously if the job has not yet. For a
	customer who already has a tenant it returns that tenant's host with ``hold_until`` null.
	Refusals arrive as ``AdminContractError`` carrying ``NOT_PRIVATE_CUSTOMER``,
	``EMAIL_NOT_CONFIRMED``, ``PRIVATE_HOLD_UNAVAILABLE`` or ``RATE_LIMITED_PRIVATE_NETWORK``.
	The 60 s budget covers admin probing candidate hosts."""
	return _post(path=_m("api.network.reserve_private_host"), body={}, timeout_s=timeout_s)


def start_connection_check(site_name: str, *, timeout_s: int = 30) -> dict:
	"""Authenticated: start the inbound half of the connection test. ``site_name`` is this
	bench's own ``frappe.local.site`` - the owner's claim about which Frappe site must
	answer, which admin binds to the customer's credentials. Returns ``{"check":
	"JCC-000123"}`` to poll with ``get_connection_check``."""
	return _post(
		path=_m("api.network.start_connection_check"), body={"site_name": site_name}, timeout_s=timeout_s
	)


def get_connection_check(check: str, *, timeout_s: int = 15) -> dict:
	"""Authenticated: the state of one test as ``{"status", "reason", "checked_at"}``.
	``status`` is Checking, Verified, Failed, Unreachable or Unsupported; a customer can read
	only their own checks."""
	return _post(path=_m("api.network.get_connection_check"), body={"check": check}, timeout_s=timeout_s)


def get_billing_payment_state() -> dict:
	"""Passive read of the current BILLING checkout (renew / plan change), the
	signup poll's sibling. A live attempt re-echoes its pay-page token, so a lost
	redirect resumes the same pay page instead of minting a second one."""
	return _post(path=_m("api.account.get_billing_payment_state"), body={})


def get_invoices() -> list:
	"""The customer's own submitted GST invoices for the billing page (Phase 3b)."""
	return _post(path=_m("api.invoices.get_invoices"), body={})


def download_invoice(erp_name: str) -> dict:
	"""Base64 PDF of one of the customer's invoices; admin re-verifies ownership."""
	return _post(path=_m("api.invoices.get_invoice_pdf"), body={"erp_name": erp_name})


def get_billing_profile() -> dict:
	"""The billing-details card: an editable party for a direct customer, or a
	read-only 'billed through <partner>' notice for a reseller-billed customer."""
	return _post(path=_m("api.invoices.get_billing_profile"), body={})


def update_billing_details(billing) -> dict:
	"""Save a direct customer's billing party (validated admin-side)."""
	return _post(path=_m("api.invoices.update_billing_details"), body={"billing": billing})


def check_billing_payment_status() -> dict:
	"""Provider-truth check on the current BILLING checkout, converged through the
	same apply seam as the browser confirm and the webhook. Never creates or
	replaces an intent: a decline is a report."""
	return _post(path=_m("api.account.check_billing_payment_status"), body={})


def get_plans() -> list:
	return _post_guest(path=_m("billing.signup.get_plans"), body={})


def get_payment_providers() -> dict:
	"""Which gateways the control plane will actually charge on right now, and
	which to preselect: ``{providers: [...], default: "..."}``.

	Guest-safe like get_plans - the wizard needs it before the customer has any
	credentials. Returns only enabled keys and the default, never gateway
	configuration.

	The caller intersects the result with SUPPORTED_PROVIDERS: admin may enable a
	gateway this bench build cannot render, and offering it would strand the
	customer at a checkout step that never opens."""
	return _post_guest(path=_m("billing.signup.get_payment_providers"), body={})


# Short guest timeout for the lead-capture fire-and-forget call - it fires on
# every Plan-step render and must never make the wizard wait on it (mirrors
# reconnect_eligibility's 8s "gates a hint, never a decision" budget).
_LEAD_CAPTURE_TIMEOUT_S = 8


def capture_onboarding_lead(
	email: str,
	company: str | None = None,
	billing: dict | None = None,
	plan: str | None = None,
	step: str | None = None,
	contact_consent=0,
	site_origin: str | None = None,
	partner_code: str | None = None,
) -> dict:
	"""Guest, best-effort upsert of a ``Jarvis Lead`` from an in-progress
	onboarding. NEVER raises - swallows every failure and returns
	``{"ok": False}`` instead, mirroring get_preset_catalog's "Never raises"
	guard: a scheme-less ``jarvis_admin_url`` raises ``requests.MissingSchema``,
	which is not in the Admin* family _post_guest converts, so the whole body is
	guarded rather than just the HTTP call.

	``site_origin`` is ALWAYS overwritten with this bench's own server-derived
	public origin (_public_origin), never the caller-supplied value - the same
	Host-header injection guard ``signup``/``redeem_reconnect_code`` already
	apply to ``frappe_site_url``. A guest POST could otherwise spoof which site
	a lead is attributed to.
	"""
	try:
		body = {
			"email": email,
			"company": company,
			"billing": billing,
			"plan": plan,
			"step": step,
			"contact_consent": contact_consent,
			"site_origin": _public_origin(),
			"partner_code": partner_code,
		}
		return _post_guest(
			path=_m("billing.signup.capture_onboarding_lead"),
			body=body,
			timeout_s=_LEAD_CAPTURE_TIMEOUT_S,
		)
	except Exception:
		return {"ok": False}


# The Terms of Service moved from the backend to the public marketing site
# (jarvis_frappe_cloud); linking it directly skips admin's compatibility 301.
MARKETING_TERMS_URL = "https://jarvis.aerele.in/terms"
# Aerele's own stock admin origin. Deliberately a literal, NOT imported from
# hooks: rebranding is documented as either a jarvis_admin_url override OR
# editing hooks' fallback constant, and a rebrand of the second kind must not
# compare equal to "stock" here. The flip side of that independence: if Aerele
# ever migrates its admin domain, update this literal alongside hooks'
# fallback. Drift in either direction is benign - the link falls back to
# <admin>/terms, whose compatibility 301 still lands on the right document.
_AERELE_STOCK_ADMIN_URL = "https://fleet.klerk.in"
# MP3.5 J-2: Aerele's admin also answers on a second name, outside the ``*.klerk.in``
# wildcard, that the server-to-server transport calls (see _admin_api_url). Both names are
# stock: a bench that names either one is not a rebrand.
_AERELE_JOIN_ADMIN_URL = "https://join.fleet.klerk.in"
_AERELE_STOCK_ADMIN_URLS = frozenset({_AERELE_STOCK_ADMIN_URL, _AERELE_JOIN_ADMIN_URL})


def terms_url() -> str:
	"""The public Terms & Conditions page for the Details-step checkbox link.

	Aerele's stock deployment links the marketing site directly - its admin
	plane only 301s ``/terms`` there anyway, so the hop is pure latency. A
	rebranded deployment (admin base resolving anywhere other than Aerele's
	stock admin, whichever documented rebrand path set it) keeps
	``<its admin>/terms`` so its own legal page stays authoritative.
	Best-effort like before: any failure falls back to the marketing URL
	rather than blanking the checkout's T&C link."""
	try:
		settings = frappe.get_single("Jarvis Settings")
		base = _admin_url(settings)
		# Case-insensitive: scheme and host are case-insensitive per RFC 3986,
		# and a differently-cased stock URL must not read as a rebrand.
		if base and not _is_stock_admin_url(base):
			return f"{base}/terms"
	except Exception:
		pass
	return MARKETING_TERMS_URL


def _is_stock_admin_url(url: str) -> bool:
	"""True for either of Aerele's own admin names. Case-insensitive and blind to a trailing
	slash: scheme and host are case-insensitive per RFC 3986."""
	return (url or "").strip().rstrip("/").lower() in _AERELE_STOCK_ADMIN_URLS


# ---- Admin API base URL and its sticky pre-TLS fallback (MP3.5 J-2) -----------------------
#
# The server-to-server transport (_do_post, _authenticated_raw, _oauth_token_request) calls
# ``_admin_api_url``. Everything a person sees or the pay page attests keeps ``_admin_url``:
# the pay origin (onboarding_contract._resolved_pay_origin), the human links, the
# private-network targets and ``Jarvis Settings.jarvis_admin_url``.
#
# While the base is the built-in new name, a failure BEFORE a TLS session exists on it falls
# back once to the old name. It never falls back on a certificate-verify failure, and it stops
# for good after the first successful admin answer on the new name. That marker is a
# site_config key, written under Frappe's own ``site_config`` file lock by replacing the file
# whole (a reader never sees it truncated). It lives OUTSIDE the database transaction of the
# caller, so a rollback cannot reopen the fallback, and it needs neither a DocType field nor a
# migrate. A process also remembers its own first success, so a failed write cannot reopen
# the fallback in that process. A worker whose cached config is stale re-reads the file
# under the lock and keeps the first marker. J-3 deletes this block.
_ADMIN_API_OK_KEY = "jarvis_admin_api_new_name_ok_at"
_FALLBACK_LOG_KEY = "jarvis:admin_api_fallback_logged"  # persistent_cache_keys in hooks.py
# After a pre-TLS failure on the new name, later calls go straight to the old name for
# this long, so a silent-drop network does not make every call wait for a timeout first.
# This also holds after ONE slow read on a verified join session (an idempotent call is
# allowed to fall back on a read timeout, plan section 18 note 2): every call then uses the
# old name for these ten minutes.
_NEW_NAME_DOWN_KEY = "jarvis:admin_api_new_name_down"  # persistent_cache_keys in hooks.py
_NEW_NAME_DOWN_TTL_S = 600
# Before the first success the connect (and TLS handshake) on the new name gets this long.
_NEW_NAME_CONNECT_TIMEOUT_S = 5
_ONE_DAY_S = 24 * 3600
# When the marker cannot be written (site_config.json or its lock not writable), do not try
# again, nor log, on every call.
_MARKER_RETRY_S = 600
_marker_retry_after = 0.0  # time.monotonic() before which no write is attempted
# Sites that had a successful answer on the new name in THIS process: closes the fallback
# even when the site_config write fails (AC28: never after a first success).
_new_name_ok_sites: set = set()
# Admin methods that only read, or that re-running cannot harm. Only these may be sent a
# second time after an answer that may already have arrived (a read timeout, a reset).
_IDEMPOTENT_ADMIN_METHODS = frozenset(
	{
		"get_connection",
		"ingest_bench_heartbeat",
		"get_plans",
		"get_payment_providers",
		"get_stt_config",
		"private_setup_info",
		"get_billing_payment_state",
		"get_invoices",
		"get_invoice_pdf",
		"get_billing_profile",
		"get_llm_usage",
		"get_request_state",
		"get_connection_check",
		"support_status",
	}
)


def _admin_api_url(settings) -> str:
	"""The base URL for server-to-server calls to admin. Resolution: site config
	``jarvis_admin_api_url``; else the admin URL as ``_admin_url`` resolves it when that is
	NOT one of Aerele's stock names (a rebranded or dev bench keeps its own admin); else
	``https://join.fleet.klerk.in``. Read fresh on every call, like ``_admin_url``."""
	explicit = (frappe.conf.get("jarvis_admin_api_url") or "").strip().rstrip("/")
	if explicit:
		return explicit
	base = _admin_url(settings)
	if base and not _is_stock_admin_url(base):
		return base
	return _AERELE_JOIN_ADMIN_URL


def admin_outbound_urls(settings) -> list[str]:
	"""Every admin base URL this bench may call, the human one (``_admin_url``) first, without
	duplicates. The private setup screen lists them all so the customer's firewall allows each
	one: the API name, and the old name the fallback may still use."""
	urls = [_admin_url(settings), _admin_api_url(settings)]
	if urls[1] == _AERELE_JOIN_ADMIN_URL and not (frappe.conf.get("jarvis_admin_api_url") or "").strip():
		urls.append(_AERELE_STOCK_ADMIN_URL)
	seen: set[str] = set()
	out = []
	for url in urls:
		key = url.lower()
		if url and key not in seen:
			seen.add(key)
			out.append(url)
	return out


def _marker_in_config() -> bool:
	return bool(str(frappe.conf.get(_ADMIN_API_OK_KEY) or "").strip())


def _new_name_confirmed() -> bool:
	"""True once this bench has had a successful admin answer on the new name: the
	site_config marker, or this process's own record of a success on this site (it holds
	when the marker could not be written). No database access, no per-call cost."""
	return _marker_in_config() or frappe.local.site in _new_name_ok_sites


def _write_new_name_ok_at(when: str) -> None:
	"""Set the marker in site_config.json. Under Frappe's own ``site_config`` file lock; the
	file is replaced whole (temp file in the same directory, mode kept, ``os.replace``), so a
	reader in another process never sees it truncated. An existing marker is kept."""
	from frappe.installer import get_site_config_path
	from frappe.utils.synchronization import filelock

	try:
		from frappe.config import clear_site_config_cache
	except ImportError:  # Frappe v15 has no site_config cache: every init reads the file afresh.
		clear_site_config_cache = None

	path = get_site_config_path()
	with filelock("site_config"):
		with open(path) as f:
			config = json.load(f)
		if not str(config.get(_ADMIN_API_OK_KEY) or "").strip():
			config[_ADMIN_API_OK_KEY] = when
			fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".site_config.", suffix=".tmp")
			try:
				with os.fdopen(fd, "w") as f:
					f.write(json.dumps(config, indent=1, sort_keys=True))
				shutil.copymode(path, tmp)
				os.replace(tmp, path)
			except BaseException:
				if os.path.exists(tmp):
					os.unlink(tmp)
				raise
			if clear_site_config_cache:
				clear_site_config_cache()
	frappe.local.conf[_ADMIN_API_OK_KEY] = config[_ADMIN_API_OK_KEY]


def _record_new_name_ok() -> None:
	"""Record the first successful answer on the new name. Never raises. The in-process
	record is set first, so the fallback stays closed even if the file write fails; the write
	is retried on later successes, but only every ``_MARKER_RETRY_S`` after a failure."""
	global _marker_retry_after
	_new_name_ok_sites.add(frappe.local.site)
	if _marker_in_config() or time.monotonic() < _marker_retry_after:
		return
	try:
		_write_new_name_ok_at(frappe.utils.now_datetime().isoformat())
	except Exception:
		_marker_retry_after = time.monotonic() + _MARKER_RETRY_S
		frappe.logger("jarvis").warning("admin_client: could not store %s", _ADMIN_API_OK_KEY)


def _is_admin_api_answer(resp, kwargs) -> bool:
	"""A real answer of the admin API: 2xx with a JSON object that is a Frappe method reply
	(``message``) or an OAuth token reply. A 404 or 5xx from a front proxy is not one. A
	streamed reply is never read here."""
	if kwargs.get("stream"):
		return False
	try:
		if not 200 <= resp.status_code < 300:
			return False
		body = resp.json()
	except Exception:
		return False
	return isinstance(body, dict) and ("message" in body or "access_token" in body)


def _new_name_recently_down() -> bool:
	try:
		return bool(frappe.cache().get_value(_NEW_NAME_DOWN_KEY))
	except Exception:
		return False


def _mark_new_name_down() -> None:
	try:
		frappe.cache().set_value(_NEW_NAME_DOWN_KEY, 1, expires_in_sec=_NEW_NAME_DOWN_TTL_S)
	except Exception:
		pass


def _log_fallback_once(error: BaseException) -> None:
	"""Log, at most once a day, that the old name is in use. Never raises."""
	try:
		cache = frappe.cache()
		if cache.get_value(_FALLBACK_LOG_KEY):
			return
		cache.set_value(_FALLBACK_LOG_KEY, 1, expires_in_sec=_ONE_DAY_S)
		frappe.log_error(
			title="admin_client: join name unreachable, using the old admin name",
			message=f"error={error!r}",
		)
	except Exception:
		pass


def _fallback_url(url: str) -> str | None:
	"""The old-name twin of ``url`` while a fallback is still allowed, else None. Allowed only
	for a URL on the built-in new name, with no explicit ``jarvis_admin_api_url``, before the
	first answer on the new name."""
	if not url.startswith(_AERELE_JOIN_ADMIN_URL + "/"):
		return None
	if (frappe.conf.get("jarvis_admin_api_url") or "").strip():
		return None
	if _new_name_confirmed():
		return None
	return _AERELE_STOCK_ADMIN_URL + url[len(_AERELE_JOIN_ADMIN_URL) :]


def _is_idempotent_admin_call(url: str) -> bool:
	return url.rsplit("/", 1)[-1].rsplit(".", 1)[-1] in _IDEMPOTENT_ADMIN_METHODS


def _exception_chain(error: BaseException, limit: int = 20) -> tuple[list, bool]:
	"""``(nodes, truncated)``: ``error`` and what it wraps (__cause__, __context__, the
	requests/urllib3 ``reason`` and exception args), at most ``limit`` nodes. ``truncated`` is
	True when the walk stopped with nodes left unvisited."""
	seen: list[int] = []
	out: list = []
	stack: list = [error]
	while stack and len(seen) < limit:
		cur = stack.pop()
		if cur is None or id(cur) in seen:
			continue
		seen.append(id(cur))
		out.append(cur)
		stack.append(getattr(cur, "__cause__", None))
		stack.append(getattr(cur, "__context__", None))
		stack.append(getattr(cur, "reason", None))
		stack.extend(a for a in (getattr(cur, "args", None) or ()) if isinstance(a, BaseException))
	truncated = any(n is not None and id(n) not in seen for n in stack)
	return out, truncated


def _is_ssl_error(node) -> bool:
	return isinstance(node, ssl.SSLError) or type(node).__name__ == "SSLError"


_CERTIFICATE_TEXT = ("certificate_verify_failed", "certificate verify failed")
# Text of a TLS failure that happens while the session is being set up, before any request
# byte is sent. A TLS error without one of these (a bad record, a policy refusal) may also
# come after the request was sent.
_HANDSHAKE_TEXT = (
	"eof occurred",
	"unexpected_eof",
	"wrong_version_number",
	"handshake",
	"tlsv1 alert",
	"sslv3 alert",
	"unrecognized_name",
	"unrecognized name",
	"unsupported protocol",
	"protocol_version",
	"no_protocol_selected",
)


def _is_certificate_failure(node) -> bool:
	"""A certificate-verify failure: ssl.SSLCertVerificationError, urllib3's CertificateError,
	an SSL error whose text names the certificate, or ANY node whose text carries the verify
	failure (a wrapper rebuilt from the message alone)."""
	if isinstance(node, ssl.SSLCertVerificationError):
		return True
	if any(cls.__name__ == "CertificateError" for cls in type(node).__mro__):
		return True
	text = str(node).lower()
	if any(marker in text for marker in _CERTIFICATE_TEXT):
		return True
	return _is_ssl_error(node) and "certificate" in text


def _is_handshake_error(node) -> bool:
	if type(node).__name__ == "ProxyError":
		return True  # the CONNECT was refused: nothing reached the server
	return _is_ssl_error(node) and any(marker in str(node).lower() for marker in _HANDSHAKE_TEXT)


def _failed_before_tls(error: BaseException, *, idempotent: bool) -> bool:
	"""True when ``error`` happened before a TLS session was established on the new name, so
	trying the old name is safe. Never True for a certificate-verify failure; a chain too long
	to read in full counts as one (fails closed).

	  * nothing sent (DNS, refused, connect timeout): falls back for every call.
	  * a TLS handshake failure (SNI reset / SSLEOFError) or a proxy CONNECT refusal: falls
	    back for every call.
	  * anything else (a reset, a read timeout, a TLS error that does not name a handshake
	    step): the request MAY have crossed (in urllib3 2.x a handshake timeout is a
	    ReadTimeout, the same as a post-send timeout), so only an idempotent call may run again.
	"""
	chain, truncated = _exception_chain(error)
	if truncated or any(_is_certificate_failure(node) for node in chain):
		return False
	if not _request_maybe_delivered(error):
		return True
	if any(_is_handshake_error(node) for node in chain):
		return True
	return idempotent


def _with_short_connect(timeout):
	"""``timeout`` with the connect phase capped, for the first attempt on the new name."""
	if isinstance(timeout, tuple):
		return timeout
	if timeout is None:
		return (_NEW_NAME_CONNECT_TIMEOUT_S, None)
	return (min(_NEW_NAME_CONNECT_TIMEOUT_S, timeout), timeout)


def _post_on_old_name(url: str, **kwargs):
	try:
		return requests.post(url, **kwargs)
	except (requests.ConnectionError, requests.Timeout) as e:
		e.admin_url_tried = url  # for the log: the failure is on the old name
		raise


def _admin_http_post(url: str, *, idempotent: bool, **kwargs):
	"""``requests.post`` for every server-to-server admin call, with the J-2 fallback."""
	fallback = _fallback_url(url)
	if not fallback:
		return requests.post(url, **kwargs)
	if _new_name_recently_down():
		return _post_on_old_name(fallback, **kwargs)
	try:
		resp = requests.post(url, **{**kwargs, "timeout": _with_short_connect(kwargs.get("timeout"))})
	except (requests.ConnectionError, requests.Timeout) as e:
		if not _failed_before_tls(e, idempotent=idempotent):
			raise
		_mark_new_name_down()
		_log_fallback_once(e)
		return _post_on_old_name(fallback, **kwargs)
	if _is_admin_api_answer(resp, kwargs):
		_record_new_name_ok()
	return resp


# Admin-owned preset and model catalogs. The admin is the only source; this
# site keeps a last-known-good snapshot for outages (jarvis.catalog_store).
# These two names stay because many callers and tests use them: both are
# hot-path reads that never call the admin, never write, and never raise. They
# return [] only on a site that has never reached the admin.


def get_preset_catalog() -> list:
	from jarvis.catalog_store import PRESETS

	return PRESETS.read()


def get_model_catalog() -> list:
	from jarvis.catalog_store import MODELS

	return MODELS.read()


# Admin-owned speech-to-text config (voice features). Authenticated tenant
# fetch, cached in per-site Redis so chat-UI loads / transcribe calls don't
# pay an admin round-trip each time. The path is built per-call via _m() so the
# admin-app namespace override is honored (a module-level constant binds at
# import and can't read config).
_STT_CONFIG_CACHE_KEY = "jarvis:stt_config"
# No bench-side bust on admin key rotation/disable: the success TTL is the
# propagation lag bound, so keep it short.
_STT_CONFIG_TTL_S = 300
_STT_CONFIG_MISS_TTL_S = 60
_STT_CONFIG_MISS = {"__stt_unavailable__": True}


def get_stt_config() -> dict | None:
	"""Fetch the tenant's speech-to-text config from admin
	(``{"enabled": bool, "api_key": str, "model": str}``), cache it, and
	return None on ANY failure — voice features must degrade to
	"not configured" rather than break callers (``get_chat_ui_settings``
	runs on every SPA load). Failures are negative-cached briefly so a
	slow/down admin can't make every SPA load pay a fresh round-trip.
	Never raises."""
	cache = frappe.cache()
	cached = cache.get_value(_STT_CONFIG_CACHE_KEY, expires=True)
	if cached == _STT_CONFIG_MISS:
		return None
	if cached:
		return cached
	try:
		# Short timeout: this is best-effort config on a hot endpoint; a
		# slow admin must degrade to "not configured", not block the SPA.
		cfg = _post(path=_m("api.tenant.get_stt_config"), body={}, timeout_s=5)
	except Exception:
		cache.set_value(_STT_CONFIG_CACHE_KEY, _STT_CONFIG_MISS, expires_in_sec=_STT_CONFIG_MISS_TTL_S)
		return None
	if not isinstance(cfg, dict):
		cache.set_value(_STT_CONFIG_CACHE_KEY, _STT_CONFIG_MISS, expires_in_sec=_STT_CONFIG_MISS_TTL_S)
		return None
	out = {
		"enabled": bool(cfg.get("enabled")),
		"api_key": cfg.get("api_key") or "",
		"model": cfg.get("model") or "",
	}
	cache.set_value(_STT_CONFIG_CACHE_KEY, out, expires_in_sec=_STT_CONFIG_TTL_S)
	return out


def confirm_payment(payload: dict) -> dict:
	"""POST Razorpay Checkout result; returns {agent_url, agent_token, tenant_status}."""
	return _post(path=_m("api.tenant.confirm_payment"), body=payload)


def get_integration_status(*, deep: bool = False, timeout_s: int = 20) -> dict:
	"""Plugin + persona wiring tri-states for this bench's own container
	(jarvis#840 preflight). Admin relays the fleet's integration probe and
	answers {"tri_state": {"plugin": ..., "persona": ...}, "source":
	"live|cached|none", "checked_at": ...} with only customer-safe fields.

	``deep`` asks for the ~3s in-container probe (the boot-log truth about
	registered tools) instead of the sub-second static one. The 20s budget
	covers admin's own relay with headroom; callers treat EVERY failure of
	this call as "unchecked", never as an error - an admin without the method
	yet (deploy window) surfaces as Frappe's method-not-found rejection (see
	``is_method_not_found``)."""
	body = {"deep": 1} if deep else {}
	return _post(
		path=_m("api.tenant.integration_status"),
		body=body,
		timeout_s=timeout_s,
	)


def get_connection(*, timeout_s: int = DEFAULT_TIMEOUT_S, proof_nonce: str | None = None) -> dict:
	"""Fetch the assigned container connection (fallback / scheduled sync).

	``timeout_s`` is keyword-only and defaults to DEFAULT_TIMEOUT_S so existing
	callers are unaffected. The chat-readiness gate (jarvis.account) passes a
	short 8s budget so a slow admin can't stall the SPA/boot path.

	The response carries ``chat_readiness`` ("Provisioning" | "Configuring" |
	"Ready") + ``chat_readiness_reason`` - the convergence signal the bench polls
	after an "applying"/timeout apply outcome to learn the admin reconcile
	finished the apply (F2). Pass a short ``timeout_s`` for those hot status
	probes so a slow admin can't stretch a convergence loop past its job budget.

	Also reports this bench's Jarvis version, checked-out branch and exact release
	tag. The control plane uses the version to close release rollouts and exposes
	the source details to support; an older admin ignores the extra keys.
	"""
	from jarvis import __version__
	from jarvis.source_version import source_details

	# connection_heal: this site picks up a moved container's address by itself
	# (jarvis.connection_heal). Sent on every call: a call without it reads as an older site.
	body = {"jarvis_version": __version__, "client_capabilities": {"connection_heal": True}}
	if proof_nonce:
		body["proof_nonce"] = proof_nonce
	source = source_details()
	# A value Git confirmed is sent even when empty, so a checkout that moved off a
	# branch or tag clears stale metadata upstream. A value Git could not give in
	# time is left out, and the control plane keeps what it already has.
	for key, value in (("jarvis_branch", source["branch"]), ("jarvis_tag", source["tag"])):
		if value is not None:
			body[key] = value

	from jarvis.chat.runtime_profile import RuntimeProfileError, get_profile, ingest_current

	data = _post(path=_m("api.tenant.get_connection"), body=body, timeout_s=timeout_s)
	from jarvis import connection_heal

	connection_heal.note_admin_pull()
	try:
		ingest_current(data)
		if data.get("chat_readiness") == "Ready":
			get_profile()
	except RuntimeProfileError as exc:
		# Keep the last valid profile, but do not report this poll as ready.
		data["chat_readiness"] = "Unavailable"
		data["chat_readiness_reason"] = str(exc)
	return data


def get_role_profile_config(*, timeout_s: int = DEFAULT_TIMEOUT_S) -> dict:
	"""Fetch the admin-owned role-profile config (skill sets, ERPNext role ->
	set-key mappings, the ``standard`` tool tier's allow/core lists, and the
	admin-decided ``enabled`` flag) for the daily bench pull
	(``jarvis.chat.role_profiles.sync_role_profile_config``).

	Wire envelope: the admin answers ``{"ok": True, "data": {version, enabled,
	sets, shared_core, mappings, tool_tiers}}`` - but ``_post`` (via
	``_do_post``) already unwraps that envelope on the way out
	(``envelope.get("data", envelope)``), so what THIS FUNCTION RETURNS to its
	caller is the bare data dict itself - ``{version, enabled, sets,
	shared_core, mappings, tool_tiers}`` directly, not the ``{"ok", "data"}``
	wrapper. Raises the same ``AdminAuthError`` / ``AdminUnreachableError`` /
	``AdminValidationError`` family as every other admin_client call; an admin
	predating this endpoint answers Frappe's method-not-found rejection
	(``is_method_not_found``), which the caller treats identically to any
	other pull failure - never as an error into the daily scheduler.
	"""
	return _post(
		path=_m("api.tenant.get_role_profile_config"),
		body={},
		timeout_s=timeout_s,
	)


def get_release_notes(track: str, since_version: str, *, timeout_s: int = 8) -> dict:
	"""Fetch the cumulative changelog notes newer than ``since_version`` for a
	release ``track`` (the tenant's major line, e.g. "16").

	Fetched on demand when the customer opens the What's-new panel, so it carries a
	short 8s budget by default - a slow control plane must not stall the click.
	``_post`` (via ``_do_post``) unwraps the ``{"ok", "data"}`` envelope, so this
	returns the bare ``{"notes": [...]}`` payload. Raises the usual
	``AdminAuthError`` / ``AdminUnreachableError`` family, which the caller
	(``jarvis.release_notice.notes``) degrades to an empty list.
	"""
	return _post(
		path=_m("api.tenant.get_release_notes"),
		body={"track": track, "since_version": since_version},
		timeout_s=timeout_s,
	)


def oauth_gateway_start_connect(
	*, preset: str, user: str, tenant_callback_url: str, local_state: str, timeout_s: int = 15
) -> dict:
	"""Start a Fleet one-click sign-in for ``user``. Returns ``{confirm_url}``, the
	Fleet page the browser opens. Fleet keeps the tokens (``jarvis_admin_v2.oauth_gateway``)."""
	return _post(
		path=_m("oauth_gateway.start_connect"),
		body={
			"preset": preset,
			"user": user,
			"tenant_callback_url": tenant_callback_url,
			"local_state": local_state,
		},
		timeout_s=timeout_s,
	)


def oauth_gateway_claim_connection(
	*, connection: str, preset: str, user: str, state: str, timeout_s: int = 10
) -> dict:
	"""Claim a Fleet connection for ``user`` and ``preset``. Fleet refuses unless the
	connection came from the sign-in this site started with ``state``, for exactly that
	preset and user, within the hour."""
	return _post(
		path=_m("oauth_gateway.claim_connection"),
		body={"connection": connection, "preset": preset, "user": user, "state": state},
		timeout_s=timeout_s,
	)


def oauth_gateway_disconnect(*, connection: str, timeout_s: int = 10) -> dict:
	"""Ask Fleet to revoke and delete a Fleet connection. Idempotent."""
	return _post(path=_m("oauth_gateway.disconnect"), body={"connection": connection}, timeout_s=timeout_s)


def oauth_gateway_mcp_proxy(*, connection: str, http_method: str, headers: dict, body: str, timeout_s: float):
	"""Send one MCP HTTP request through a Fleet connection. Returns the streamed
	``requests.Response``; the vendor's status is in its ``X-Jarvis-Upstream-Status``
	header (see ``jarvis.connectors.fleet_proxy``)."""
	return _authenticated_raw(
		_m("oauth_gateway.mcp_proxy"),
		{"connection": connection, "http_method": http_method, "headers": headers, "body": body},
		timeout_s=timeout_s,
	)


# --------------------------------------------------------------------------- #
# Support panel proxies (Plan 3 B2). The customer bench forwards requesting_user +
# scope to the control-plane support endpoints, which re-derive the customer from the
# API key. JSON calls ride _post; only download needs raw bytes (see _authenticated_raw).
# --------------------------------------------------------------------------- #

_SUPPORT_TIMEOUT_S = 30


def support_status(*, timeout_s: int = 8) -> dict:
	return _post(path=_m("support.api.support_status"), body={}, timeout_s=timeout_s)


def support_list_tickets(*, requesting_user: str, scope: str) -> dict:
	return _post(
		path=_m("support.api.list_tickets"),
		body={"requesting_user": requesting_user, "scope": scope},
		timeout_s=_SUPPORT_TIMEOUT_S,
	)


def support_create_ticket(
	*, subject: str, body: str, requesting_user: str, scope: str, tenant_id=None
) -> dict:
	return _post(
		path=_m("support.api.create_ticket"),
		body={
			"subject": subject,
			"body": body,
			"requesting_user": requesting_user,
			"scope": scope,
			"tenant_id": tenant_id,
		},
		timeout_s=_SUPPORT_TIMEOUT_S,
	)


def support_get_thread(*, ticket: str, requesting_user: str, scope: str) -> dict:
	return _post(
		path=_m("support.api.get_thread"),
		body={"ticket": ticket, "requesting_user": requesting_user, "scope": scope},
		timeout_s=_SUPPORT_TIMEOUT_S,
	)


def support_reply(*, ticket: str, body: str, requesting_user: str, scope: str) -> dict:
	return _post(
		path=_m("support.api.reply"),
		body={"ticket": ticket, "body": body, "requesting_user": requesting_user, "scope": scope},
		timeout_s=_SUPPORT_TIMEOUT_S,
	)


def support_close_ticket(*, ticket: str, requesting_user: str, scope: str) -> dict:
	return _post(
		path=_m("support.api.close_ticket"),
		body={"ticket": ticket, "requesting_user": requesting_user, "scope": scope},
		timeout_s=_SUPPORT_TIMEOUT_S,
	)


def support_awaiting_count(*, requesting_user: str, scope: str) -> dict:
	return _post(
		path=_m("support.api.awaiting_count"),
		body={"requesting_user": requesting_user, "scope": scope},
		timeout_s=_SUPPORT_TIMEOUT_S,
	)


def support_upload(
	*,
	ticket: str,
	filename: str,
	content_b64: str,
	requesting_user: str,
	scope: str,
	comm: str | None = None,
) -> dict:
	# Bytes ride b64-in-JSON (the backend's media.upload decodes) -> plain _post, no binary helper.
	# comm (optional): the reply Communication to attach the File to so it renders inline; the backend
	# re-checks it belongs to the ticket before honoring it.
	return _post(
		path=_m("support.media.upload"),
		body={
			"ticket": ticket,
			"filename": filename,
			"content_b64": content_b64,
			"requesting_user": requesting_user,
			"scope": scope,
			"comm": comm,
		},
		timeout_s=DEFAULT_TIMEOUT_S,
	)


def support_download(*, ticket: str, file_url: str, requesting_user: str, scope: str):
	"""Raw streamed fetch of a Helpdesk file via the backend proxy. Returns
	(content_bytes, content_type, content_disposition)."""
	resp = _authenticated_raw(
		_m("support.media.download"),
		{"ticket": ticket, "file_url": file_url, "requesting_user": requesting_user, "scope": scope},
		timeout_s=DEFAULT_TIMEOUT_S,
	)
	return (
		resp.content,
		resp.headers.get("Content-Type", "application/octet-stream"),
		resp.headers.get("Content-Disposition"),
	)


def _raise_for_admin_raw(resp):
	"""Status routing for a RAW Response, mirroring _do_post's envelope routing (R1-3): 2xx returns
	the Response; 401/403 -> AdminAuthError (drives the ladder); 429 -> AdminRateLimitedError; other
	4xx -> AdminValidationError; 5xx -> AdminUnreachableError. DRIFT-GUARD: keep in sync with
	_do_post's status branches - mirror any change there in both places.

	One branch deliberately has NO mirror: _do_post's AdminRejectedError needs admin's
	structured ``error.code``, and this path streams raw bytes (media download) with no
	envelope to read it from. A rejection here stays an AdminUnreachableError, which is
	right - no media caller waits on a reconcile."""
	if resp.status_code < 400:
		return resp
	if resp.status_code in (401, 403):
		raise AdminAuthError(f"admin returned {resp.status_code}", status_code=resp.status_code)
	if resp.status_code == 429:
		raise AdminRateLimitedError("rate_limited")
	if resp.status_code < 500:
		raise AdminValidationError(
			# The whole body: _scrub_secrets bounds it. Cut to the message length FIRST,
			# a key that straddled the cut kept a prefix too short for its pattern.
			_scrub_secrets(resp.text or "") or f"admin returned {resp.status_code}"
		)
	raise AdminUnreachableError(f"admin returned {resp.status_code}")


def _authenticated_raw(path: str, body: dict, *, timeout_s: int):
	"""Auth ladder (bearer -> 401 re-mint -> 403-terminal -> legacy fallback) around a RAW POST,
	returning the requests.Response so the caller can read bytes (P3 — _do_post is JSON-only, so it
	can't be reused for streamed media). DRIFT-GUARD: this replicates _post's ladder; mirror any
	change to _post's auth ladder here too. Error status routing is in _raise_for_admin_raw."""
	settings = frappe.get_single("Jarvis Settings")
	site_pin.assert_not_copy(admin=True)  # a copied site must not act as the tenant
	admin_url = _admin_api_url(settings)
	url = admin_url + path

	def _send(headers):
		try:
			return _admin_http_post(
				url, idempotent=True, json=body, headers=headers, timeout=timeout_s, stream=True
			)
		except (requests.ConnectionError, requests.Timeout) as e:
			# Deliberately NOT the AdminAmbiguousError split _do_post makes (#743): nothing
			# here re-sends after a connection error. The only re-send is after a 401,
			# which admin returns before it runs the request (media reads, and the Fleet
			# MCP proxy, whose tool calls must never run twice).
			raise AdminUnreachableError("admin is unreachable; check network / service status") from e

	bearer = {"Content-Type": "application/json"}
	access_token = _admin_access_token(settings, admin_url)
	if access_token:
		try:
			return _raise_for_admin_raw(_send({**bearer, "Authorization": f"Bearer {access_token}"}))
		except AdminAuthError as e:
			if e.status_code == 403:
				raise  # authorization denial, not a stale token — terminal
			access_token = _admin_access_token(settings, admin_url, force_refresh=True)
			if access_token:
				try:
					return _raise_for_admin_raw(_send({**bearer, "Authorization": f"Bearer {access_token}"}))
				except AdminAuthError as retry_err:
					if retry_err.status_code == 403:
						raise
			frappe.cache().delete_value(_OAUTH_CACHE_KEY)

	api_key, api_secret = _legacy_credentials(settings)
	if not api_key or not api_secret:
		raise AdminAuthError("not onboarded (no OAuth password and no api_key/secret)")
	return _raise_for_admin_raw(_send({**bearer, "Authorization": f"token {api_key}:{api_secret}"}))


def renew(provider: str | None = None, target_plan: str | None = None) -> dict:
	"""Existing customer pays again to extend (manual one-shot). Returns admin's
	data dict with the ``payment_provider`` discriminator + that gateway's
	checkout handles. A sub renews on the gateway it was created with unless
	``provider`` overrides."""
	body: dict = {
		"supported_providers": list(SUPPORTED_PROVIDERS),
		# plan-09 §R P0-4: the billing facades now gate on this advert too (not just
		# signup/resume). Send it so admin serves a token-only pay page instead of
		# refusing this capable bench with CLIENT_UPGRADE_REQUIRED. MUST ship before
		# admin hard-gates billing (bench-first deploy order).
		"client_capabilities": _client_capabilities(),
	}
	if provider:
		body["provider"] = provider
	# A lapsed subscription may renew ONTO another plan (up or down) at full price.
	# Sent whenever the caller supplied one AT ALL: dropping an empty string here
	# made admin's InvalidArgument branch unreachable, so a blank target silently
	# became a plain renewal that superseded the customer's real attempt.
	if target_plan is not None:
		body["target_plan"] = target_plan
	return _post(path=_m("api.tenant.renew"), body=body)


def stop_autopay_to_pay(requesting_user: str | None = None, timeout_s: int = DEFAULT_TIMEOUT_S) -> dict:
	"""Past-Due pay-now, step one of two: ask admin to neutralize the customer's
	still-live Razorpay mandate so the account's EXISTING reactivation grid
	(``can_reactivate``) can take over for a fresh, one-shot payment through the
	SAME renew/reactivate flow the billing page already runs. Never charges
	anything itself - it only kills the auto-retry.

	``requesting_user`` is the real human clicking the button (the bench's own
	caller forwards ``frappe.session.user``) - admin's audit trail for who asked.

	Returns admin's envelope verbatim: ``{"ok": true, "outcome":
	"neutralized"|"already_dead"|"already_active"}``. A refusal (admin flag off,
	no longer eligible, money under review, or no subscription) arrives as the
	usual AdminAuthError/AdminContractError through _do_post's status routing."""
	return _post(
		path=_m("api.tenant.stop_autopay_to_pay"),
		body={"requesting_user": requesting_user},
		timeout_s=timeout_s,
	)


def post_update_llm_creds(
	provider: str,
	model: str,
	base_url: str,
	api_key: str,
	auth_mode: str = "api_key",
	idempotency_key: str | None = None,
) -> dict:
	"""POST customer's new LLM creds to admin's /tenant/update-llm-creds.

	``auth_mode`` defaults to ``"api_key"`` to keep existing call sites
	source-compatible. Subscription-mode callers pass ``"subscription"`` and
	pass the OAuth access token as ``api_key``.

	``idempotency_key``: opaque, one per Apply attempt (the same key is reused only
	when that attempt is retried after a lost response). Admin resolves a repeat of
	the same key to the operation it already created instead of re-rendering the
	config and restarting the container a second time. Omitted when None, exactly
	as before, and an older admin ignores the extra field.
	"""
	# Ship the site's installed apps so admin persists them and the fleet-agent
	# scopes the tenant's persona skill families (e.g. no hrms app -> no hrms-*).
	body = {
		"provider": provider,
		"model": model,
		"base_url": base_url,
		"api_key": api_key,
		"auth_mode": auth_mode,
		"installed_apps": frappe.get_installed_apps(),
	}
	if idempotency_key:
		body["idempotency_key"] = idempotency_key
	return _post(path=_m("api.tenant.update_llm_creds"), body=body)


def post_rotate_llm_secret(secret: str) -> dict:
	"""POST a rotated LLM secret to admin's /tenant/rotate-llm-secret.

	Used by the bench-side OAuth refresh cron via _sync_via_admin("reload").
	Hot-rotates /secrets/llm.key on the container without restart.

	Raises:
		AdminRateLimitedError on HTTP 429.
		AdminAuthError, AdminUnreachableError, AdminValidationError as usual.
	"""
	return _post(
		path=_m("api.tenant.rotate_llm_secret"),
		body={"secret": secret},
	)


def post_rotate_agent_token(new_token: str, proof_nonce: str | None = None) -> dict:
	"""POST a rotated plugin agent_token to admin's /tenant/rotate-agent-token.

	C2 PR-3C orchestrator. Called from rotate_agent_token (this module's
	whitelisted bench endpoint, gated to System Manager). The bench
	generates fresh randomness, calls here, and ONLY persists locally
	when this returns success - so a partial-failure mid-rotation leaves
	the on-disk token in lockstep with what the container knows.

	Default 180s timeout matches push_oauth_blob: admin chains to
	fleet-agent's PUT /rotate-agent-token, which does a ``compose up -d``
	(container recreate) + healthz poll. Admin's bound is healthz+30s
	(default 90s); 180s gives HTTPS round-trip + response headroom.

	Raises:
	    AdminAuthError, AdminUnreachableError, AdminValidationError
	    (shares the rotate-secret 20/h bucket).
	"""
	return _post(
		path=_m("api.tenant.rotate_agent_token"),
		body=_with_proof({"new_token": new_token}, proof_nonce),
		timeout_s=180,
	)


def post_push_oauth_blob(provider: str, blob: dict) -> dict:
	"""POST an agent OAuthCredential blob to admin → fleet-agent → container.

	Called after a successful device-code poll. The container's agent
	codex/gemini-cli provider reads the blob from auth-profiles.json and
	refreshes internally via pi-ai going forward.

	Timeout is bumped above the default 90s because the admin handler
	chains to fleet-agent's PUT /auth-profile, which now runs
	the runtime configuration migration command (see workspace integration
	reference). It takes up to 60s and migrates the legacy JSON store to SQLite
	on agent 2026.6.5+, followed by
	``docker compose restart`` + healthz poll. Admin's own bound is 150s;
	we give bench 180s to allow for the HTTPS round-trip and admin's
	response serialization on top of that. The earlier 90s default ran
	out at the doctor step, surfacing as the same
	"AdminUnreachableError: read timeout" we hit 2026-06-12.

	Raises:
		AdminAuthError, AdminUnreachableError, AdminValidationError
		(rate-limit shares rotate-secret's 20/h bucket).
	"""
	return _post(
		path=_m("api.tenant.push_oauth_blob"),
		body={"provider": provider, "blob": blob},
		timeout_s=180,
	)


def post_subscription_connect(
	provider: str,
	blob: dict,
	llm_provider: str,
	*,
	model: str,
	base_url: str,
	installed_apps: list[str] | None = None,
	idempotency_key: str | None = None,
) -> dict:
	"""POST one combined subscription-connect to admin's
	``api.tenant.subscription_connect``.

	Collapses what used to be two round trips out of ``jarvis_settings.py``'s
	subscription "restart" leg - ``post_push_oauth_blob`` (the auth-profile
	write) THEN ``post_update_llm_creds`` (the agent configuration render + restart)
	- into one call, so the doctor+healthz work behind it runs once instead of
	twice.

	``provider`` is the agent auth-profile id baked into the oauth blob itself
	(``blob["provider"]`` - "openai", "google-gemini-cli", ...; the same
	identifier ``post_push_oauth_blob`` took). ``llm_provider`` is the
	customer-facing catalog label ``post_update_llm_creds`` takes as its own
	``provider`` argument (e.g. "OpenAI"). Admin REQUIRES both and derives the
	auth-profile id it expects from ``llm_provider``, 400ing
	(``ProviderMismatch``) when the two disagree - so a caller must never send
	a blank or mismatched ``llm_provider``; see
	``jarvis_settings._sync_subscription_connect_restart`` for the local guard
	that refuses a blank one before this is ever called. ``blob`` is the oauth
	blob with ``id_token`` already stripped (fleet's ``PUT /auth-profile``
	schema is ``extra_forbidden``).

	``model``/``base_url``/``installed_apps`` mirror ``post_update_llm_creds``'s
	creds fields for parity with the two-call shape this replaces. Admin's
	``subscription_connect`` does not declare ``api_key`` or ``auth_mode`` (an
	oauth-only endpoint has no other mode to name), so neither is sent - a
	kwarg Frappe's whitelist handler does not declare is silently dropped, so
	sending them would be dead weight, not a hidden bug.

	``idempotency_key``: opaque, one per Apply attempt (the same key is reused
	only when that attempt is retried after a lost response). Admin resolves a
	repeat of the same key to the operation it already created instead of
	connecting the subscription and restarting the container a second time.
	Omitted when None or empty, exactly as before; an older admin ignores the
	extra field.

	Timeout is 240s - strictly above the admin->fleet leg's own 210s budget
	(same each-layer-exceeds-the-one-below rule as PR#826): this outer
	bench->admin leg must never hang up on an apply admin is still driving.
	Past ~180s admin's own gunicorn worker can time out before the merged
	fleet round trip returns (rare, but this leg's work is strictly more than
	either old call did alone); the HTTP response is then lost, but admin
	already persisted the desired state before dispatching to fleet, so the
	existing reconcile path (``_confirm_apply_via_admin`` / the periodic
	reconcile) converges the tenant without this leg retrying - a stray
	"failed: admin unreachable" on a slow connect is transient and
	self-corrects, not lost work.

	Raises:
		AdminAuthError, AdminUnreachableError, AdminValidationError,
		AdminRateLimitedError, AdminRejectedError as usual. A caller that needs
		to detect "admin has not deployed this dotted path yet" (a deploy-order
		gap between the jarvis and admin legs) checks ``is_method_not_found``
		on a caught ``AdminValidationError``.
	"""
	body = {
		"provider": provider,
		"blob": blob,
		"llm_provider": llm_provider,
		"model": model,
		"base_url": base_url,
		"installed_apps": installed_apps if installed_apps is not None else frappe.get_installed_apps(),
	}
	if idempotency_key:
		body["idempotency_key"] = idempotency_key
	return _post(path=_m("api.tenant.subscription_connect"), body=body, timeout_s=240)


def post_subscription_handover(
	provider: str,
	blob: dict,
	llm_provider: str,
	*,
	model: str,
	base_url: str,
	installed_apps: list[str] | None = None,
) -> dict:
	"""POST admin's ``api.tenant.subscription_handover`` (jarvis#1425): move a
	proxied ChatGPT-only workspace to the direct leg. Same arguments as
	``post_subscription_connect``; ``blob`` has ``id_token`` stripped. 270 s,
	above admin's 240 s fleet leg. A lost response is safe to retry: the fleet
	route is a no-op once the tenant is direct."""
	return _post(
		path=_m(_SUBSCRIPTION_HANDOVER_METHOD),
		body={
			"provider": provider,
			"blob": blob,
			"llm_provider": llm_provider,
			"model": model,
			"base_url": base_url,
			"installed_apps": installed_apps if installed_apps is not None else frappe.get_installed_apps(),
		},
		timeout_s=270,
	)


# --- Claude browser sign-in relay (CLAUDE-LOGIN-CONTRACT.md) ---------------
#
# Jarvis never runs an OAuth exchange for Anthropic itself: the official
# Claude Code CLI inside the tenant container does its own `claude auth
# login`, and these three calls only relay the authorize URL out and the
# pasted code back. No token ever crosses this boundary - admin's
# claude_login_submit hands back an account_email (maybe blank) and a
# subscription_type, never a credential.


def post_claude_login_start(model: str) -> dict:
	"""POST to admin's ``api.tenant.claude_login_start``, which resolves the
	tenant's running container and relays to fleet-agent's
	``POST /claude-login/start``: installs/enables the pinned Claude CLI if
	needed and starts a detached, headless ``claude auth login`` inside the
	container, returning the authorize URL it printed.

	``model`` is the subscription model the customer picked (may be blank;
	the caller coerces it against the catalog before this is called) - it is
	only carried through for the login's own bookkeeping, not used to run the
	CLI differently.

	Raises:
		AdminAuthError, AdminUnreachableError, AdminValidationError,
		AdminRateLimitedError as usual.
	"""
	return _post(
		path=_m("api.tenant.claude_login_start"),
		body={"model": model},
	)


def post_claude_login_submit(login_id: str, code: str) -> dict:
	"""POST the customer's pasted code to admin's
	``api.tenant.claude_login_submit``, relayed to fleet-agent's
	``POST /claude-login/submit``: appends the code to the CLI's waiting
	stdin and waits for it to confirm the sign-in.

	``code`` is the only secret this call carries. It is sent as a JSON
	body field (never a query string or a logged header), and
	``_do_post``/``_extract_frappe_message`` never log request bodies - only
	the URL and a truncated RESPONSE body reach ``frappe.log_error`` on a
	transport failure, so the code itself is never written to Error Log.

	Raises:
		AdminAuthError, AdminUnreachableError, AdminValidationError,
		AdminRateLimitedError as usual. A wrong code is an
		``AdminContractError`` carrying admin's ``invalid_code`` (or
		equivalent) ``error.code`` - the caller keeps the login alive for a
		retry rather than treating this like every other terminal rejection.
	"""
	return _post(
		path=_m("api.tenant.claude_login_submit"),
		body={"login_id": login_id, "code": code},
	)


def post_claude_login_cancel(login_id: str) -> dict:
	"""POST to admin's ``api.tenant.claude_login_cancel``, relayed to
	fleet-agent's ``POST /claude-login/cancel``: kills the detached CLI
	process for this login and removes its transcript/stdin directory.

	Best-effort from the caller's point of view (an already-expired or
	already-cancelled login_id is not an error) - raises only on a genuine
	transport/auth failure.

	Raises:
		AdminAuthError, AdminUnreachableError, AdminValidationError,
		AdminRateLimitedError as usual.
	"""
	return _post(
		path=_m("api.tenant.claude_login_cancel"),
		body={"login_id": login_id},
	)


def post_push_custom_skills(skills: list[dict]) -> dict:
	"""POST the customer's rendered custom skills to admin → fleet → container.

	``skills`` is the list built by ``jarvis.chat.custom_skills.build_push_payload``
	(each ``{slug, description, user_invocable, body}``). The fleet-agent does a
	FULL RECONCILE (writes the desired set, removes the rest) then restarts the
	container so agent re-scans ``workspace/skills``. An empty list is a valid
	"remove all custom skills" reconcile.

	Timeout matches ``post_push_oauth_blob``: the admin handler chains to the
	fleet-agent's ``PUT /custom-skills`` which re-renders the entrypoint, writes
	the files and runs ``docker compose restart`` + healthz poll.

	Raises:
		AdminAuthError, AdminUnreachableError, AdminValidationError
		(rate-limit shares the rotate-secret bucket).
	"""
	return _post(
		path=_m("api.tenant.push_custom_skills"),
		body={"skills": skills},
		timeout_s=180,
	)


def post_push_agent_skills(agent_skills: list[dict]) -> dict:
	"""POST the customer's ENABLED marketplace-agent bundles to admin -> fleet ->
	container, into the SEPARATE ``agent_skills`` reconcile namespace (adversarial
	S4: never let it evict the customer's own custom skills).

	``agent_skills`` is the list built by
	``jarvis.chat.agent_catalog.build_agent_push_payload`` (each
	``{slug, description, body}`` where ``slug`` is ``agent-<agent_slug>``). The
	fleet-agent does a FULL RECONCILE of the agent_skills dir (writes the desired
	set, removes the rest), unions ``agent-*`` into the skill allowlist, then
	restarts the container so agent re-scans ``workspace/skills``. An empty
	list is a valid "remove all agent skills" reconcile.

	Raises:
		AdminAuthError, AdminUnreachableError, AdminValidationError
		(rate-limit shares the rotate-secret bucket).
	"""
	return _post(
		path=_m("api.tenant.push_agent_skills"),
		body={"agent_skills": agent_skills},
		timeout_s=180,
	)


def post_push_learned_skills(learned_skills: list[dict]) -> dict:
	"""POST the customer's compiled learned skills to admin -> fleet -> container,
	into the SEPARATE ``learned_skills`` reconcile namespace (Behavioural Pattern
	Learning Phase 2; adversarial S4: never let compiled behaviour bundles evict
	the customer's own custom skills or the marketplace-agent bundles).

	``learned_skills`` is the list built by
	``jarvis.learning.compiler.build_learned_push_payload`` (each
	``{slug, description, body}`` where ``slug`` is ``learned-<domain>``, matching
	the agent- item shape). The fleet-agent does a FULL RECONCILE of the
	learned_skills dir (writes the desired set, removes the rest), unions
	``learned-*`` into the skill allowlist, then restarts the container so
	agent re-scans ``workspace/skills``. An empty list is a valid "remove all
	learned skills" reconcile.

	Raises:
		AdminAuthError, AdminUnreachableError, AdminValidationError
		(rate-limit shares the rotate-secret bucket).
	"""
	return _post(
		path=_m("api.tenant.push_learned_skills"),
		body={"learned_skills": learned_skills},
		timeout_s=180,
	)


def post_push_role_profiles(role_profiles: list[dict]) -> dict:
	"""POST the tenant's computed role-based agent profiles to admin -> fleet ->
	container render (role-profile-agents design, spec §7).

	``role_profiles`` is the list built by
	``jarvis.chat.role_profiles.needed_profiles`` (each
	``{slug, skills, tools_allow}`` where ``slug`` is ``role-<set-keys>``). The
	fleet-agent renders one agent entry per profile into ``agents.list[]`` (the
	main agent, ``agent_id=None``, is never included here and always renders
	regardless). An empty list is a valid "no role-based profiles needed"
	reconcile - every enabled user maps to main.

	Raises:
		AdminAuthError, AdminUnreachableError, AdminValidationError
		(rate-limit shares the rotate-secret bucket).
	"""
	return _post(
		path=_m("api.tenant.push_role_profiles"),
		body={"role_profiles": role_profiles},
		timeout_s=180,
	)


def post_agent_run(run_id: str, agent_id: str, session_key: str, message: str, timeout_s: int = 600) -> dict:
	"""Dispatch ONE marketplace-agent delegate turn: bench → admin → fleet → the
	customer's container (Phase 2C run relay).

	The agent scheduler (``jarvis.chat.agent_scheduler._launch_audit``) mints the
	Jarvis Agent Run + the per-run ``session_key`` (Phase 1), then calls here.
	Admin resolves the customer's own running container and forwards to the fleet
	agent-run verb, which dispatches the turn DETACHED on the cron lane and returns
	the 202 run-state (``{run_id, status:"queued", ...}``) immediately. The run
	completes later on the fleet worker; poll ``get_agent_run_status`` for the
	result (Phase 3 ``record_agent_run`` will be the completion/writeback path).

	``session_key`` is passed VERBATIM end-to-end (the only user resolver — the
	fleet never touches the Chat Session row). Idempotent on ``run_id`` at the
	fleet boundary: a re-dispatch of a seen run returns the existing state.

	Raises:
		AdminAuthError, AdminUnreachableError, AdminValidationError. The dispatch
		is NON-idempotent from the bench's view (a fresh run_id would not dedupe),
		so a transport failure where admin MAY already have received the turn
		raises AdminAmbiguousError (an AdminUnreachableError subclass) rather than
		the base class - the scheduler branches on it to leave the run running
		instead of retrying under a new id (#743).
	"""
	return _post(
		path=_m("api.tenant.agent_run"),
		body={
			"run_id": run_id,
			"agent_id": agent_id,
			"session_key": session_key,
			"message": message,
			"timeout_s": timeout_s,
		},
	)


def get_agent_run_status(run_id: str) -> dict:
	"""Poll a delegate run's state via admin → fleet (Phase 2C run relay).

	Returns ``{status, result:{reply, canvas_ref, gateway_session_id, ...}, error}``.
	Used by the Phase-3 completion path to learn when a dispatched delegate run has
	finished and to pull its result. Raises AdminAuthError / AdminUnreachableError /
	AdminValidationError (an unknown run surfaces as a downstream error)."""
	return _post(
		path=_m("api.tenant.agent_run_status"),
		body={"run_id": run_id},
	)


def push_wiki_files(
	files: list[dict], delete: list | None = None, known_paths: list | None = None
) -> dict | None:
	"""POST one batch of rendered org-wiki mirror files to admin → fleet →
	container workspace ``wiki/`` (wiki v2 mirror; see jarvis.chat.wiki_mirror).

	``files``: ``[{path, content_b64}]`` with paths RELATIVE under the wiki
	dir (e.g. ``customers/customer--acme.md``, ``index.md``); the caller keeps
	each batch under the fleet-agent's 256KB body cap. ``delete``: relative
	paths to remove. ``known_paths``: full-sync reconcile — fleet prunes wiki
	files not in the list.

	NO restart (the workspace is a live RW bind mount), so admin gives this
	relay its OWN rate bucket — it never burns the rotate-secret 20/h bucket
	the skill pushes share.

	Returns the parsed response dict (``{ok, written, deleted, pruned}``) or
	None on ANY failure: the mirror is a derived, rebuildable copy and the
	sync must degrade to "retry next sync" — never raise into the wiki save
	paths or the sync worker (which also means: no negative cache; the next
	sync should probe again immediately).
	"""
	try:
		return _post(
			path=_m("api.tenant.post_push_wiki_files"),
			body={"files": files, "delete": delete, "known_paths": known_paths},
			timeout_s=60,
		)
	except Exception:
		frappe.log_error(
			title="admin_client: push_wiki_files failed",
			message=frappe.get_traceback(),
		)
		return None


def push_wiki_graph(payload: dict) -> dict | None:
	"""POST the computed User/Role/Org wiki-utilization graph to admin, which
	re-validates and upserts it into ``Jarvis Wiki Graph Snapshot`` (see
	jarvis.chat.wiki_graph). Own rate bucket admin-side; NOT a container op.

	Returns the parsed response dict or None on ANY failure — the graph is a
	derived, rebuildable analytics copy and the sync must degrade to "retry next
	sync", never raise into the wiki save paths or the sync worker.
	"""
	try:
		return _post(
			path=_m("api.tenant.post_push_wiki_graph"),
			body={"graph": payload},
			timeout_s=60,
		)
	except Exception:
		frappe.log_error(
			title="admin_client: push_wiki_graph failed",
			message=frappe.get_traceback(),
		)
		return None


def get_generated_media(since_ms: int = 0) -> list[dict]:
	"""Pull recent codex ``imagegen`` output for this customer's running tenant
	container (admin → fleet → container disk). Returns a list of
	``{filename, mime, size, mtime_ms, b64}`` (capped by the fleet agent).

	Tenant-wide and unscoped: never attach its items to a user's chat (jarvis OD-7). Only an
	Admin that carries the OD-7 change (``fetch_generated_media`` answers an empty list) returns
	``[]``; an older Admin still returns the real listing. The bench no longer calls this
	function (``generated_media.persist_generated_images`` is a no-op).

	Best-effort: the caller swallows failures - a missing generated image must
	never fail a chat turn. Read-only on the container (no restart).
	"""
	# _post already unwraps the admin's ``data`` envelope, so the response here
	# is the ``{"media": [...]}`` dict itself (not ``{"data": {"media": ...}}``).
	resp = _post(
		path=_m("api.tenant.fetch_generated_media"),
		body={"since_ms": int(since_ms or 0)},
		timeout_s=60,
	)
	return (resp or {}).get("media") or []


def post_subscription_disconnect() -> dict:
	"""POST to admin to clear the customer's OAuth profile on the container.

	Idempotent - a tenant in api_key mode is a no-op success.

	Carries the same 180s as post_push_oauth_blob, and for the same reason: this
	lands on admin's DELETE /auth-profile, whose own agent bound is 150s
	(``agent_client.delete_auth_profile``) and which runs doctor + restart inside
	it. Riding the shared DEFAULT_TIMEOUT_S of 150 left ZERO headroom for the
	HTTPS round trip on top of that, so the bench could give up on a call admin
	was still serving -- the same shape as the disconnect defect below.
	"""
	return _post(
		path=_m("api.tenant.subscription_disconnect"),
		body={},
		timeout_s=180,
	)


#: The disconnect's own HTTP budget. Deliberately NOT the shared 150s.
#:
#: admin's interactive-apply ladder hands the agent ``provision_healthz_timeout_s``
#: to come back healthy and then waits ``+30s`` on top of that itself
#: (``agent_client._interactive_apply_timeouts``). At the shipped 180s healthz
#: budget admin is therefore entitled to spend 210s answering, while this call
#: gave up at DEFAULT_TIMEOUT_S = 150 -- SIXTY SECONDS before admin could reply.
#: So any disconnect that actually needed its healthz budget (i.e. exactly the
#: slow container the budget exists for) raised AdminUnreachableError on a call
#: that was still succeeding server-side.
#:
#: That false failure is not cosmetic. ``onboarding.disconnect_llm`` aborts
#: BEFORE ``_clear_llm_secrets`` when this raises, by design, so the customer was
#: left advertising a live model while admin and the host had already destroyed
#: the credentials -- the exact inversion of the ordering guarantee that abort
#: exists to provide. Observed end-to-end on a live pool tenant.
#:
#: INVARIANT: keep this ABOVE admin's ``provision_healthz_timeout_s`` + 30.
#:
#: AND BELOW the web worker's own ceiling, which this file cannot enforce. The
#: call is synchronous inside a whitelisted request, so gunicorn's ``-t``
#: (bench's ``http_timeout``, unset here and so defaulting to 120 in a
#: supervisor deployment) bounds the whole thing. If that ceiling is lower than
#: the budget admin needs, the worker is killed mid-call and the caller never
#: reaches ``_clear_llm_secrets`` -- the same split state this constant exists
#: to prevent, just triggered a layer up. Raising this without also raising
#: ``http_timeout`` therefore fixes dev and leaves that deployment exposed;
#: the durable fix is to stop depending on the response (converge from admin's
#: own state on a later pass) rather than to keep widening timeouts.
_DISCONNECT_TIMEOUT_S = 240


def post_disconnect_llm() -> dict:
	"""POST to admin to delete EVERY LLM credential from the customer's container:
	the pool spec and its sidecar keys, /secrets/llm.key, and any auth profile.

	Wider than post_subscription_disconnect above, which only drops the DIRECT
	chat-subscription auth profile and leaves an api-key pool serving. This is the
	whole connection coming down, so nothing is left that could answer a turn.

	Idempotent - a tenant with nothing configured is a no-op success, so a repeat
	call (or a retry after a read timeout) is safe.

	Runs on _DISCONNECT_TIMEOUT_S, NOT the shared DEFAULT_TIMEOUT_S: see that
	constant for why 150s was strictly below what admin is allowed to spend, and
	what the resulting false "admin is unreachable" did to the customer's row.

	Raises:
		AdminAuthError, AdminUnreachableError, AdminValidationError
	"""
	return _post(
		path=_m("api.tenant.disconnect_llm"),
		body={},
		timeout_s=_DISCONNECT_TIMEOUT_S,
	)


def unpair_chat_devices(proof_nonce: str | None = None) -> dict:
	"""Drop the container's paired devices. Idempotent; a file op on the agent,
	so it needs none of the disconnect budget above."""
	return _post(path=_m("api.tenant.unpair_chat_devices"), body=_with_proof({}, proof_nonce), timeout_s=60)


# --------------------------------------------------------------------------- #
# Workspace reset proxies. The customer bench forwards to the control plane,
# which re-derives the customer from the api_key. ``_post`` already unwraps the
# admin's {ok, data} envelope to the inner data dict (see _do_post), so these
# return it directly — do NOT ``.get("data")`` again (that double-unwraps to {}).
# --------------------------------------------------------------------------- #
def reset_workspace(reason: str = "") -> dict:
	"""Self-serve container rebuild (keeps customer + subscription + site data).
	Container-recreate class op — destroy + spare-capacity claim happen inline."""
	return _post(path=_m("api.tenant_request.reset_workspace"), body={"reason": reason}, timeout_s=180)


def reset_workspace_state() -> dict:
	"""Latest workspace-reset request state (for the SPA poll)."""
	return _post(path=_m("api.tenant_request.get_request_state"), body={}, timeout_s=8)


def post_update_llm_pool(
	*,
	spec: dict,
	api_keys: dict,
	oauth_blobs: dict,
	idempotency_key: str | None = None,
	timeout_s: int | None = None,
	force_probe: bool = False,
) -> dict:
	"""POST a PoolSpec + separated secrets to admin → fleet-agent → agent.

	``spec``        : secret-free PoolSpec dict (name, routing_mode, models).
	``api_keys``    : mapping ref → plaintext key (e.g. {"POOL_KEY_0": "sk-..."}).
	``oauth_blobs`` : mapping account_ref → parsed OAuth blob dict.
	``idempotency_key`` (plan-05 D2): opaque per-Start-chatting-attempt key. Admin
	    dedupes a retry carrying the same key to the SAME durable apply operation
	    (no new desired version, refunds the rate token, does not re-drive the
	    push), so a double-click / lost-response resume converges on one operation.
	    Omitted (None) preserves the pre-plan05 behaviour for internal callers.
	``timeout_s`` (plan-05 D2, F2/F3): a SHORT bound for the synchronous
	    descriptor-obtain from ``sync_pool_now`` - well under the gunicorn budget.
	    A timeout here is not a lost apply: admin commits desired + operation before
	    the fleet push, so the operation exists and the caller resumes via the same
	    idempotency key. None keeps the long DEFAULT_TIMEOUT_S for the async worker.
	``force_probe`` (jarvis_admin_v2#297): asks admin to run a real probe even
	    against a byte-identical config, instead of its byte-identical no-op path
	    answering from the last verdict on record. Admin allowlist-coerces the
	    wire value; only a real ``true`` counts, so this is sent ONLY when the
	    caller passed a truthy value - an ordinary (False) call posts a body with
	    no ``force_probe`` key at all, byte-identical to before this parameter
	    existed. Not part of admin's idempotency fingerprint: a caller that wants
	    a fresh probe on every press must also mint a fresh ``idempotency_key``,
	    since a reused key resolves through admin's idempotent-reuse path
	    regardless of this flag.

	The admin endpoint merges the secrets with the spec before forwarding to
	fleet-agent. Implemented in T3 (jarvis_admin); this stub is the bench-side
	caller so the controller and tests can reference it before that lands.

	Raises:
		AdminAuthError, AdminUnreachableError, AdminValidationError
	"""
	# Rides the shared DEFAULT_TIMEOUT_S (150s) like post_update_llm_creds so
	# both interactive apply legs sit above the admin's 100s admin->agent budget
	# (ladder fix F1). The pool apply is the same class of restart-render op; a
	# read-timeout here is now absorbed as an "applying"/pending outcome and
	# reconciled via get_connection, not written as a terminal failure.
	#
	# installed_apps: the pool-safe leg of the migrate-time resync (mirrors
	# post_update_llm_creds). A new admin persists it before the fleet forward
	# and echoes installed_apps_persisted; an old admin ignores the extra field.
	body = {
		"spec": spec,
		"api_keys": api_keys,
		"oauth_blobs": oauth_blobs,
		"installed_apps": frappe.get_installed_apps(),
	}
	if idempotency_key:
		body["idempotency_key"] = idempotency_key
	# Omitted (not merely False) on an ordinary call: admin allowlist-coerces
	# anything but a real `true` to false anyway, but leaving the key out
	# entirely on the common path keeps this body byte-identical to the one
	# sent before force_probe existed.
	if force_probe:
		body["force_probe"] = True
	kw = {"timeout_s": timeout_s} if timeout_s is not None else {}
	return _post(path=_m("api.tenant.update_llm_pool"), body=body, **kw)


def get_llm_apply_operation(operation_id: str, *, timeout_s: int = 8) -> dict:
	"""Read-only status of a durable LLM-apply operation (plan-05 D2).

	Wraps admin's ``api.tenant.get_llm_apply_operation``, which never mutates and
	never spends the 20/hour apply bucket, so the SPA may poll it freely. ``_post``
	unwraps the admin ``data`` envelope, so this returns the §8.4 status dict
	directly:

	    {operation_id, state, code, message, tenant (opaque), desired_version,
	     applied_version, tenant_authority_generation, chat_readiness,
	     chat_readiness_reason, retryable, retry_after_seconds}

	Short default timeout: this is a hot poll on a converging apply, so a slow
	admin must not stretch the SPA's follow loop past a beat. UnknownOperation
	surfaces as AdminValidationError (404); a transport error surfaces as
	AdminUnreachableError, which the client seam treats as "keep polling", not a
	verdict.

	Raises:
		AdminAuthError, AdminUnreachableError, AdminValidationError
	"""
	return _post(
		path=_m("api.tenant.get_llm_apply_operation"),
		body={"operation_id": operation_id},
		timeout_s=timeout_s,
	)


def post_llm_auth_status() -> dict:
	"""Ask admin (and via admin, fleet-agent) whether the customer's
	container actually holds a usable OAuth profile right now.

	Used by the wizard / account page to gate the "Connected" UI state
	on the runtime contract rather than on the bench having sent the
	push. The on-disk file can be present without the running gateway
	seeing it (that's the bug class fleet-agent Task 1.2's restart
	closed), and the bench's last_sync_status only reflects whether the
	admin call returned 2xx - neither tells you "agent resolved the
	profile."

	Returns:
	    ``_post`` already unwraps the admin's ``data`` envelope, so this is
	    the inner dict itself (not ``{"ok": ..., "data": ...}``):
	    {"auth_profile_present": bool,
	     "profile_ids": [...],
	     "default_model": str,
	     "openai_profile_expires_ms": int | None}
	    Never includes token material.

	    ``auth_profile_present`` is provider-aware: admin recomputes it from
	    the tenant's llm_provider rather than trusting the fleet-agent's
	    OpenAI-only flag.

	Raises AdminAuthError / AdminUnreachableError / AdminValidationError
	in the same shape as the other admin_client methods.
	"""
	return _post(
		path=_m("api.tenant.llm_auth_status"),
		body={},
	)


def post_subscription_usage() -> dict:
	"""Plan limits of the tenant's Claude and ChatGPT subscriptions: how much of the
	5-hour and weekly windows is used, and when each resets.
	Chain: fleet-agent ``GET /subscription-usage`` -> admin
	``api.tenant.subscription_usage`` -> here.

	The fleet agent reads the sign-in it already holds in the container and asks the
	provider itself. No token crosses this boundary: the answer is only
	``{"providers": [{"provider", "plan", "windows": {"five_hour", "weekly"}}]}``
	with each window ``{"used_pct", "resets_at"}``.

	Raises AdminAuthError / AdminUnreachableError / AdminValidationError."""
	return _post(path=_m("api.tenant.subscription_usage"), body={}, timeout_s=20)


def get_llm_usage() -> dict:
	"""Curated real Bifrost usage for the customer's tenant (monitor tab).
	Chain: fleet-agent /llm-usage -> admin api.tenant.get_llm_usage -> here.
	Raises AdminAuthError / AdminUnreachableError / AdminValidationError."""
	return _post(path=_m("api.tenant.get_llm_usage"), body={})


def push_usage_rollup(rollup: dict) -> dict:
	"""Push the bench's month-to-date per-user + per-model usage rollup to admin
	(Architecture A, fleet usage spec §3). Idempotent snapshot; admin upserts on
	(tenant, user, month). Called best-effort from the usage_push daily cron.
	Raises AdminAuthError / AdminUnreachableError / AdminValidationError."""
	return _post(path=_m("api.tenant.ingest_usage_rollup"), body={"rollup": rollup})


def push_error_rollup(errors: list, *, timeout_s: int = DEFAULT_TIMEOUT_S) -> dict:
	"""Push a batch of scrubbed tenant errors (UI + code-level) to admin for the
	per-tenant Errors feed. Called best-effort from the error_push */5 cron, which
	passes a short ``timeout_s`` (it holds a lock while the call is out).
	Raises AdminAuthError / AdminUnreachableError / AdminValidationError."""
	return _post(path=_m("api.tenant.ingest_error_rollup"), body={"errors": errors}, timeout_s=timeout_s)


def push_bench_heartbeat(heartbeat: dict) -> dict:
	"""Push the bench liveness vector (watchdog + oldest-turn ages) to admin's GAP 1
	dead-man's-switch. Called best-effort from the heartbeat */5 cron.
	Raises AdminAuthError / AdminUnreachableError / AdminValidationError."""
	return _post(path=_m("api.tenant.ingest_bench_heartbeat"), body={"heartbeat": heartbeat})


def report_foreign_session(count: int, last_seen_at: str, *, instance_mismatch: bool = False) -> dict:
	"""Tell admin how many plugin sessions this site never started. Count and time only,
	never a session key. ``instance_mismatch`` (a known chat sent by a plugin pinned to
	another site id) is the only flag that makes admin email ops. It is sent only when
	True: an admin older than the flag rejects any extra key, so a weak report stays
	accepted there. Raises AdminAuthError / AdminUnreachableError / AdminValidationError /
	AdminRateLimitedError."""
	report = {"count": count, "last_seen_at": last_seen_at}
	if instance_mismatch:
		report["instance_mismatch"] = True
	return _post(path=_m("api.tenant.ingest_foreign_session"), body={"report": report})


# Short timeout for the three feedback pushes below. Admin's ingest is a single
# upsert; 10s is generous for it. All three are sent by the feedback outbox's
# delivery job and retry sweep (jarvis.chat.feedback_outbox), never inside a
# customer web request; at the DEFAULT_TIMEOUT_S = 150 an admin that hangs
# rather than refuses would hold a short-queue worker, and the sweep's whole
# batch, for 2.5 minutes per row. A timeout is one failed attempt the outbox
# retries.
_FEEDBACK_TIMEOUT_S = 10


def push_chat_feedback(item: dict) -> dict:
	"""Push one chat-reply rating (thumbs up/down + optional note) to admin for the
	tenant-wise Feedback dashboard. Admin upserts on (tenant, message), so a re-send
	folds onto the same row. Called from jarvis.chat.feedback_outbox (the delivery
	job and the retry sweep), which records the failure and retries.
	Raises AdminAuthError / AdminUnreachableError / AdminValidationError /
	AdminRateLimitedError."""
	return _post(
		path=_m("api.tenant.ingest_chat_feedback"),
		body={"item": item},
		timeout_s=_FEEDBACK_TIMEOUT_S,
	)


def push_session_feedback(item: dict) -> dict:
	"""Push one once-per-session popup response to admin, which upserts on
	(tenant, session_ref). Called from jarvis.chat.feedback_outbox, which records
	the failure and retries.
	Raises AdminAuthError / AdminUnreachableError / AdminValidationError /
	AdminRateLimitedError."""
	return _post(
		path=_m("api.tenant.ingest_session_feedback"),
		body={"item": item},
		timeout_s=_FEEDBACK_TIMEOUT_S,
	)


def push_pulse_feedback(item: dict) -> dict:
	"""Push one periodic business-pulse response to admin, which upserts on
	(tenant, period_key, user_ref). Same outbox contract as push_session_feedback."""
	return _post(
		path=_m("api.tenant.ingest_pulse_feedback"),
		body={"item": item},
		timeout_s=_FEEDBACK_TIMEOUT_S,
	)


def pair_chat_device(
	public_key: str, device_id: str, *, request_timeout_s: int = 30, proof_nonce: str | None = None
) -> dict:
	"""POST customer's chat device pubkey to admin; admin asks the fleet-agent
	to write a PairedDevice record into the customer's agent container and
	returns the issued bearer device-token. Customer keeps the private key.

	Sprint-2 plumb-through (2026-06-16 review): ``request_timeout_s`` is
	the budget the bench asks admin to allow for its admin -> fleet-agent
	leg. Defaults to 30s (matches admin's prior hardcoded value). Admin
	clamps to [5, 90] on its side so an over-large value can't push the
	overall HTTPS round-trip past the bench's outer DEFAULT_TIMEOUT_S.

	The outer HTTPS round-trip timeout (bench -> admin) stays at
	DEFAULT_TIMEOUT_S; that's the absolute upper bound on this call.
	"""
	return _post(
		path=_m("api.tenant.pair_chat_device"),
		body=_with_proof(
			{
				"public_key": public_key,
				"device_id": device_id,
				"request_timeout_s": request_timeout_s,
			},
			proof_nonce,
		),
	)


def request_chat_pairing(
	public_key: str, device_id: str, *, request_timeout_s: int = 30, proof_nonce: str | None = None
) -> dict:
	"""Additive successor to ``pair_chat_device`` for the agent 9.3
	device-pairing fix (Mechanism A). POSTs the customer's chat device pubkey to
	the CP, which decides - per its own per-tenant gate - HOW this tenant pairs
	and returns an ACK describing the ``mode`` (NOT necessarily a token):

	  - ``{"mode": "legacy", "device_token": "..."}`` - un-upgraded / 6.8 tenant:
	    the CP forged a device token synchronously (identical to what
	    ``pair_chat_device`` returns today). The bench presents that token
	    (steady-state connect, unchanged).
	  - ``{"mode": "mechanism_a", "accepted": true}`` - 9.x tenant: NO token yet.
	    The CP has told the fleet-agent to poll + approve this deviceId; the
	    gateway issues the device token on the bench's approved connect. The bench
	    connects token-less (gateway-token bootstrap) and adopts the reissued token
	    (see ``jarvis.chat.device._pair_mechanism_a`` / ``agent_client``).

	Additive on purpose (plan-check gap #1 / D-b): ``pair_chat_device`` is left
	intact for old/6.8 benches so a CP deploy never flips pairing semantics under
	a not-yet-upgraded bench. Authenticates the caller as the tenant exactly like
	``pair_chat_device`` (same signed ``_post`` transport). ``request_timeout_s``
	is the budget the bench asks the CP to allow for its CP -> fleet-agent leg
	(the CP clamps it), same contract as ``pair_chat_device``."""
	return _post(
		path=_m("api.tenant.request_chat_pairing"),
		body=_with_proof(
			{
				"public_key": public_key,
				"device_id": device_id,
				"request_timeout_s": request_timeout_s,
			},
			proof_nonce,
		),
	)


def get_account_summary(*, timeout_s: int = DEFAULT_TIMEOUT_S) -> dict:
	"""Fetch the customer's plan + validity + upgrade-eligible plans. Used by
	the /jarvis/billing SPA page to render the plan cards and the settings
	dialog's Plan and billing summary.

	``timeout_s`` is keyword-only and defaults to DEFAULT_TIMEOUT_S so existing
	callers are unaffected; the fast subscription-status read (jarvis.account.
	get_subscription_status, for the chat agent's 'what's my plan?' answer) passes
	a short 8s budget so a slow admin can't stretch a chat turn to the full ladder."""
	return _post(
		path=_m("api.account.get_account_summary"),
		body={},
		timeout_s=timeout_s,
	)


def preview_upgrade(target_plan: str) -> dict:
	"""Get the prorated amount for upgrading to ``target_plan`` (no order
	created). Used by the upgrade plan picker so each plan card shows the
	live-computed amount before the customer commits."""
	return _post(
		path=_m("api.account.preview_upgrade"),
		body={"target_plan": target_plan},
	)


def start_upgrade(target_plan: str, provider: str | None = None) -> dict:
	"""Create a prorated order for the upgrade and return the provider
	discriminator + that gateway's checkout handles (+ target_plan). The order
	stashes the upgrade intent for confirm_payment to apply after Checkout. A
	sub upgrades on the gateway it was created with unless ``provider`` overrides."""
	body: dict = {
		"target_plan": target_plan,
		"supported_providers": list(SUPPORTED_PROVIDERS),
		"client_capabilities": _client_capabilities(),  # plan-09 §R P0-4 (see renew)
	}
	if provider:
		body["provider"] = provider
	return _post(path=_m("api.account.start_upgrade"), body=body)


def cancel_plan_at_period_end() -> dict:
	"""Schedule a period-end cancellation of the BILLING plan.

	Not the LLM provider subscription - that is post_subscription_disconnect.
	Service runs until current_period_end; resume_plan undoes it until then.
	Returns {cancel_at_period_end, cancelled_at, access_ends_on,
	days_remaining, has_mandate}."""
	return _post(path=_m("api.account.cancel_plan_at_period_end"), body={})


def resume_plan() -> dict:
	"""Undo a scheduled cancellation while the paid period still has time.
	Returns the same shape plus ``requires_reauthorization`` - true when the
	sub had an autopay mandate, which cancelling released and which cannot be
	re-armed without a fresh payment authorization."""
	return _post(path=_m("api.account.resume_plan"), body={})


def reauthorize_autopay() -> dict:
	"""Mint a replacement Razorpay mandate for a sub whose autopay is off.

	Returns the subscription id for a mandate-auth Checkout. Nothing is charged
	now - the first cycle fires at the current period end.
	"""
	return _post(
		path=_m("api.account.reauthorize_autopay"),
		body={"client_capabilities": _client_capabilities()},  # plan-09 §R P0-4 (see renew)
	)


def preview_downgrade(target_plan: str) -> dict:
	"""Describe a downgrade before starting it. Returns {target_plan,
	target_price_inr, effective_on, requires_checkout}. No Razorpay object."""
	return _post(path=_m("api.account.preview_downgrade"), body={"target_plan": target_plan})


def start_downgrade(target_plan: str) -> dict:
	"""Schedule a downgrade for the next cycle. Monthly autopay returns a
	razorpay_subscription_id for a (₹0) mandate-auth Checkout; Annual/manual
	returns {scheduled: 1} with no checkout."""
	return _post(
		path=_m("api.account.start_downgrade"),
		body={
			"target_plan": target_plan,
			"client_capabilities": _client_capabilities(),  # plan-09 §R P0-4 (see renew)
		},
	)


def cancel_scheduled_downgrade() -> dict:
	"""Revoke a scheduled (revocable) downgrade - stay on the current plan."""
	return _post(
		path=_m("api.account.cancel_scheduled_downgrade"),
		body={"client_capabilities": _client_capabilities()},  # plan-09 §R P0-4 (see renew)
	)


def _oauth_token_request(admin_url: str, grant: dict) -> tuple[dict | None, str | None]:
	"""POST a form-encoded grant to admin's OAuth token endpoint. Returns
	``(token, None)`` on success, ``(None, error_code)`` when the admin definitively
	refused the grant (4xx with an OAuth refusal code), and ``(None, None)`` on any
	other failure (network, non-JSON, 5xx, missing access_token) so the caller can
	fall back. Never raises; never logs token material.

	Form-encoded (not JSON): Frappe's get_token reads ``request.form``.
	"""
	payload = {**grant, "client_id": _OAUTH_CLIENT_ID, "scope": _OAUTH_SCOPE}
	url = admin_url + _OAUTH_TOKEN_PATH
	try:
		resp = _admin_http_post(
			url,
			# A password grant can be sent twice; a refresh grant may rotate its token.
			idempotent=grant.get("grant_type") == "password",
			data=payload,
			headers={"Content-Type": "application/x-www-form-urlencoded"},
			timeout=DEFAULT_TIMEOUT_S,
		)
	except requests.RequestException as e:
		# Broad catch (not just ConnectionError/Timeout) so SSL errors, redirect
		# loops, etc. return None and the caller falls back rather than crashing.
		# A requests exception repr carries url/host, never the POST body.
		frappe.log_error(
			title="admin_client: oauth token network error",
			message=f"url={url!r} grant={grant.get('grant_type')!r} error={e!r}",
		)
		return None, None
	try:
		token = resp.json()
	except ValueError:
		frappe.log_error(
			title="admin_client: oauth token non-JSON response",
			message=f"grant={grant.get('grant_type')!r} status={resp.status_code}",
		)
		return None, None
	if resp.status_code != 200 or not isinstance(token, dict) or not token.get("access_token"):
		# invalid_grant / invalid_client / expired-or-revoked refresh, etc.
		# Log the error code only (never the credentials) for triage.
		err = token.get("error") if isinstance(token, dict) else None
		frappe.log_error(
			title="admin_client: oauth token request rejected",
			message=(f"grant={grant.get('grant_type')!r} status={resp.status_code} error={err!r}"),
		)
		refused = 400 <= resp.status_code < 500 and err in _OAUTH_REFUSAL_ERRORS
		return None, (err if refused else None)
	return token, None


def clear_cached_token() -> None:
	"""Drop the cached bearer. Anything that rotates this bench's admin credentials
	MUST call it: the cached token was minted from the old ones, stays valid for its
	full TTL, and keeps authenticating as the PREVIOUS account - so a reconnected
	bench asks about a customer it no longer is and sits on "still being set up".
	New credentials also deserve a fresh try at the grant, so the refusal goes too."""
	frappe.cache().delete_value(_OAUTH_CACHE_KEY)
	frappe.cache().delete_value(_OAUTH_REFUSED_KEY)


def _cache_oauth_token(token: dict) -> None:
	ttl = int(token.get("expires_in") or 0)
	if ttl <= 0:
		# No usable lifetime advertised. Don't cache an instantly-stale token:
		# the freshness check would always miss and re-mint on every call,
		# storming the token endpoint. The caller still uses this token once.
		return
	frappe.cache().set_value(
		_OAUTH_CACHE_KEY,
		{
			"access_token": token["access_token"],
			"refresh_token": token.get("refresh_token"),
			"access_expires_at": time.time() + ttl,
		},
		expires_in_sec=_OAUTH_CACHE_TTL_S,
	)


def _admin_access_token(settings, admin_url: str, *, force_refresh: bool = False) -> str | None:
	"""Return a valid OAuth bearer access token for admin, or None when the
	bench has no OAuth credentials stored (pre-OAuth customer -> caller falls
	back to api_key:api_secret).

	Serves a cached access token until shortly before expiry. On a miss, tries
	the refresh token (best-effort), then the password grant (the durable
	bootstrap). ``force_refresh`` skips the cached access token to re-mint after a 401.

	Once the admin refuses the password grant (Frappe 16.35+), that grant is not
	retried for ``_OAUTH_REFUSED_TTL_S`` and the caller uses api_key:api_secret,
	which every signup and reconnect issues. The refusal is only remembered when
	that fallback exists, and it never blocks a cached refresh token.
	"""
	username = (settings.jarvis_admin_customer_email or "").strip()
	# Password field -> get_password decrypts the real value out of __Auth.
	password = (settings.get_password("jarvis_admin_customer_password", raise_exception=False) or "").strip()
	if not username or not password:
		return None

	cache = frappe.cache()
	cached = cache.get_value(_OAUTH_CACHE_KEY, expires=True) or {}
	access = cached.get("access_token")
	# force_refresh (after a 401) distrusts the access token only. Its refresh token
	# is still tried first: on Frappe 16.35+ it is the only grant left.
	if (
		not force_refresh
		and access
		and (cached.get("access_expires_at", 0) - _OAUTH_EXPIRY_SKEW_S) > time.time()
	):
		return access

	token = None
	refresh = cached.get("refresh_token")
	if refresh:
		token, refusal = _oauth_token_request(
			admin_url,
			{
				"grant_type": "refresh_token",
				"refresh_token": refresh,
			},
		)
		if refusal == "invalid_grant":
			# invalid_grant on a refresh means the token itself is dead (expired /
			# revoked, RFC 6749 5.2): drop it so later calls do not replay it. A blip
			# or a client-level refusal keeps it for the next try.
			cache.delete_value(_OAUTH_CACHE_KEY)
	if not token and not cache.get_value(_OAUTH_REFUSED_KEY, expires=True):
		token, refusal = _oauth_token_request(
			admin_url,
			{
				"grant_type": "password",
				"username": username,
				"password": password,
			},
		)
		# Remember it only when api_key:api_secret can take over. Without that
		# fallback, retrying on the next call is the bench's only way back in (a
		# refusal mid-onboarding can be a race that clears seconds later).
		if refusal and _has_legacy_credentials(settings):
			cache.set_value(_OAUTH_REFUSED_KEY, refusal, expires_in_sec=_OAUTH_REFUSED_TTL_S)
	if not token:
		return None
	_cache_oauth_token(token)
	return token["access_token"]


def _legacy_credentials(settings) -> tuple[str, str]:
	"""The native api_key and api_secret, blank when missing. Both are Password
	fields: attribute access returns the masked "*****" placeholder, so
	get_password decrypts the real value out of __Auth."""
	return (
		(settings.get_password("jarvis_admin_api_key", raise_exception=False) or "").strip(),
		(settings.get_password("jarvis_admin_api_secret", raise_exception=False) or "").strip(),
	)


def _has_legacy_credentials(settings) -> bool:
	return all(_legacy_credentials(settings))


def has_credentials() -> bool:
	"""True when this bench holds a credential set ``_post`` can sign in with: the
	OAuth customer email and password, or the legacy api_key and api_secret.
	Without either, ``_post`` raises AdminAuthError("not onboarded"). A local read,
	no network: background senders use it to skip a push rather than fail it."""
	settings = frappe.get_cached_doc("Jarvis Settings")
	username = (settings.jarvis_admin_customer_email or "").strip()
	password = (settings.get_password("jarvis_admin_customer_password", raise_exception=False) or "").strip()
	return bool(username and password) or _has_legacy_credentials(settings)


def _with_proof(body: dict, proof_nonce: str | None) -> dict:
	"""The body with ``proof_nonce`` added only when one was passed."""
	if proof_nonce:
		body["proof_nonce"] = proof_nonce
	return body


def verify_site(proof_nonce: str, instance_id: str | None = None) -> dict:
	"""Ask admin to prove, through the tenant container, that this is the registered
	site. Allowed on a blocked site: it is the way back from a false block.

	``instance_id`` is this site's own id (``""`` when it cannot be read). Admin that
	supports it rebinds the agent's pinned id to it once the proof passes and answers
	``pin_rebound``. An older admin drops the argument (Frappe ignores kwargs a
	whitelisted method does not declare) and answers ``proved`` alone."""
	body = {"proof_nonce": proof_nonce}
	if instance_id is not None:
		body["instance_id"] = instance_id
	return _post(path=_m("api.tenant.verify_site"), body=body, allow_copy=True)


def confirm_callback_key(key_digest: str) -> dict:
	"""Tell admin this site stored the callback key, by digest (see
	``onboarding.callback_key_digest``). Not allowed on a flagged copy: only the real
	site confirms. An admin without the endpoint answers Frappe's missing-method 417
	(``is_method_not_found``); the caller treats that as "not supported yet"."""
	return _post(
		path=_m("api.tenant.confirm_callback_key"),
		body={"key_digest": key_digest},
	)


def _post(path: str, body: dict, *, timeout_s: int = DEFAULT_TIMEOUT_S, allow_copy: bool = False) -> dict:
	"""Authenticated POST. Prefers a short-lived OAuth bearer token (password
	grant, cached in Redis) and falls back to the legacy native
	api_key:api_secret for customers onboarded before OAuth. Raises
	AdminAuthError when neither credential set is available.

	Folds the Settings + admin-URL read here so public wrappers stay one-liners
	(one Settings load per call).

	DRIFT-GUARD: _authenticated_raw (media, raw/streamed responses) replicates this
	bearer->401-remint->403-terminal->legacy ladder; mirror any change here there too.
	"""
	settings = frappe.get_single("Jarvis Settings")
	if not allow_copy:
		site_pin.assert_not_copy(admin=True)  # a copied site must not act as the tenant
	admin_url = _admin_api_url(settings)

	# Preferred path: OAuth bearer. Retry once on a token rejection (revoked,
	# or raced past the ~15min cap) by re-minting. If the retry is still
	# rejected, drop the cached token so the next call re-mints cleanly
	# instead of replaying the poisoned one, then fall through to the legacy
	# credential below.
	access_token = _admin_access_token(settings, admin_url)
	if access_token:
		headers = {
			"Authorization": f"Bearer {access_token}",
			"Content-Type": "application/json",
		}
		try:
			return _do_post(admin_url + path, body, headers, timeout_s, admin_url)
		except AdminAuthError as token_err:
			# A 403 is an authorization denial, not a stale token. Re-minting
			# would yield a token for the same customer principal (which backs
			# both the bearer and the legacy api_key:api_secret), so the retry
			# and the legacy fallback would just replay into the same 403 while
			# storming the token endpoint and evicting the cache on every call.
			# Surface it as-is; only a 401 (revoked / over-cap token) re-mints.
			if token_err.status_code == 403:
				raise
			access_token = _admin_access_token(settings, admin_url, force_refresh=True)
			if access_token:
				headers["Authorization"] = f"Bearer {access_token}"
				try:
					return _do_post(admin_url + path, body, headers, timeout_s, admin_url)
				except AdminAuthError as retry_err:
					# Same rule on the retry: a 403 is terminal; a 401 falls
					# through to the legacy credential below.
					if retry_err.status_code == 403:
						raise
			# Both bearer attempts rejected (or re-mint failed) - clear the
			# cache and fall through to legacy.
			frappe.cache().delete_value(_OAUTH_CACHE_KEY)

	# Legacy native api_key:api_secret (pre-OAuth customers / OAuth fallback).
	api_key, api_secret = _legacy_credentials(settings)
	if not api_key or not api_secret:
		raise AdminAuthError("not onboarded (Jarvis Settings: no OAuth password and no api_key/secret)")
	headers = {
		"Authorization": f"token {api_key}:{api_secret}",
		"Content-Type": "application/json",
	}
	return _do_post(admin_url + path, body, headers, timeout_s, admin_url)


def _post_guest(path: str, body: dict, *, timeout_s: int = DEFAULT_TIMEOUT_S) -> dict:
	"""Unauthenticated POST (signup, get_plans). No Authorization header.
	Fetches the admin URL override from Settings internally so callers
	don't have to."""
	settings = frappe.get_single("Jarvis Settings")
	admin_url = _admin_api_url(settings)
	headers = {"Content-Type": "application/json"}
	return _do_post(admin_url + path, body, headers, timeout_s, admin_url)


def _extract_frappe_message(payload: dict) -> str:
	"""Pull the user-facing message out of a Frappe exception envelope.

	Frappe encodes user-visible alerts under `_server_messages` (a JSON-encoded
	list of JSON-encoded dicts with a `message` key). When that's empty, fall
	back to the `exception` string and strip the leading `module.path.ClassName: `
	prefix so we don't leak Python internals to the operator.

	The return value is always scrubbed for token-shaped substrings before it
	crosses the admin_client boundary - see _scrub_secrets for the patterns.
	Punch-list "secret values can leak to last_sync_status/Error Log via
	upstream passthrough" from the 2026-06-16 cross-repo review.
	"""
	import json as _json

	raw = (payload.get("_server_messages") or "").strip()
	if raw:
		try:
			messages = _json.loads(raw)
			if messages:
				first = _json.loads(messages[0]) if isinstance(messages[0], str) else messages[0]
				msg = (first or {}).get("message") or ""
				if msg:
					return _scrub_secrets(msg)
		except (ValueError, TypeError):
			pass
	exc = (payload.get("exception") or "").strip()
	if ":" in exc:
		return _scrub_secrets(exc.split(":", 1)[1].strip())
	return _scrub_secrets(exc or payload.get("exc_type") or "unknown admin error")


def _envelope_error_message(envelope) -> str:
	"""Pull ``error.message`` out of an admin envelope and run it through
	_scrub_secrets. Single bottleneck for the err.get('message') paths -
	every Admin*Error message we construct from upstream-controlled text
	flows through here."""
	if not isinstance(envelope, dict):
		return ""
	err = envelope.get("error", {}) or {}
	return _scrub_secrets(err.get("message") or "")


def _contract_error(payload) -> dict:
	"""The onboarding contract's machine-readable ``error`` object, or ``{}``.

	ONE reader for the contract's TWO wire shapes. A whitelisted method's RETURN
	value and a RAISED exception do not serialize the same way, so the identical
	``error`` object sits at two different depths::

	    returned   {"message": {"ok": false, "error": {"code": ...}}}
	    thrown     {"exc_type": "DuplicateEntryError", "error": {"code": ...}}

	Unifying them admin-side is a coordinated release against benches already in
	the field, so the contract's answer is a reader that accepts both: top level
	first, then under ``message``. (See the admin repo's
	``tests/billing/fixtures/README.md``; the vendored copy of that corpus in
	``jarvis/tests/fixtures/admin_contract/`` is what pins this function.)

	FAIL CLOSED on anything else. An admin older than the contract emits no
	``error`` object at all - only Frappe's ``exc_type`` and a sentence - and the
	answer to that is the generic path plus ``exc_type``, NEVER a prose parse.
	Requiring ``code`` is what makes "unknown shape" and "no contract" the same
	branch, so a future shape cannot be half-read.

	The message is scrubbed here (the single bottleneck every upstream-controlled
	string crosses); the rest of the object is admin's, verbatim - contract rule
	3 keeps internal document names out of it, and a facade needs the extras
	(``retry_after_seconds``, ``subscription_status``, ``attempt_id``) intact."""
	if not isinstance(payload, dict):
		return {}
	err = payload.get("error")
	if not (isinstance(err, dict) and err.get("code")):
		# Fall THROUGH rather than give up: a top-level ``error`` that carries no
		# code does not mean there is no contract, only that this depth is not
		# where it is. A response can legitimately hold both (a framework-shaped
		# hint at the top, admin's coded envelope under ``message``), and the
		# earlier shape - which stopped at the first ``error`` object it saw -
		# would have read the codeless one and reported "no contract".
		inner = payload.get("message")
		err = inner.get("error") if isinstance(inner, dict) else None
	if not isinstance(err, dict) or not err.get("code"):
		return {}
	out = dict(err)
	out["message"] = _scrub_secrets(str(err.get("message") or ""))
	return out


# Frappe's OWN "no such whitelisted method" rejection (frappe/handler.py
# execute_cmd: get_attr() raises when the dotted path doesn't resolve, caught
# and re-thrown via frappe.throw(_("Failed to get method for command {0} with
# {1}").format(cmd, str(e))) - default exc class ValidationError,
# http_status_code 417). It reaches _do_post as an AdminValidationError with
# exc_type "ValidationError" - the SAME exc_type an ordinary business
# rejection carries, so exc_type alone can't tell the two apart.
#
# The marker string is framework-owned (frappe/handler.py's literal format
# string), not admin_app-owned prose, so - unlike a hand-authored admin
# business message (AdminValidationError's own docstring warns never to
# string-match one; an admin release reworded such a sentence once and broke
# a substring match silently) - it is not going to be reworded out from under
# this check by an admin deploy. The interpolated dotted path IS still
# translation-proof even if a non-English admin locale translates the format
# string's fixed text, so the check below accepts either half - the fixed
# English marker OR the interpolated dotted method path (checked WITHOUT the
# admin-app namespace prefix, since _admin_app() is a deployment override and
# the method name after it is the constant part).
_METHOD_NOT_FOUND_MARKER = "Failed to get method for command"
_SUBSCRIPTION_CONNECT_METHOD = "api.tenant.subscription_connect"
_SUBSCRIPTION_HANDOVER_METHOD = "api.tenant.subscription_handover"


def is_method_not_found(exc: AdminValidationError) -> bool:
	"""True when ``exc`` is Frappe's own missing-whitelisted-method rejection
	(the dotted path this bench build calls does not exist on admin yet)
	rather than the target endpoint's own business validation.

	Callers use this to detect a deploy-order gap - this leg shipped ahead of
	the admin endpoint it calls - and fall back to an older call sequence,
	without keying off business-message text an admin release can reword (see
	the marker comment above).

	The landed ``subscription_connect``'s own 400/409 business rejections
	(InvalidBlob, UnknownProvider, ProviderMismatch, NoRunningTenant,
	InvalidIdempotencyKey) all route through ``@fleet_endpoint``'s
	``EndpointError`` family, which ALWAYS sets a structured ``error.code`` -
	that arrives here as an ``AdminContractError`` (an AdminValidationError
	subclass) with a non-empty ``code``, whereas Frappe's OWN missing-method
	rejection is a bare ``AdminValidationError`` with no ``code`` at all.
	Checking that first is a stronger signal than the message text below: it
	excludes every CURRENT admin business rejection outright, by shape rather
	than by wording, so a future admin release is free to reword any of those
	messages without this silently drifting. (RateLimitExceeded's 429 never
	reaches here at all - ``_do_post`` special-cases 429 into
	``AdminRateLimitedError``, a sibling exception this function is never
	called with.)

	The message check is what is left to guard against an admin business
	rejection that (now or later) uses a bare ``frappe.throw`` with no code -
	the asymmetry in what it accepts is deliberate: a false positive here just
	runs the old two-call sequence (harmless - it is today's production
	path), while a false negative would leave subscription connects broken
	until admin deploys, so it matches broadly rather than narrowly.
	"""
	if getattr(exc, "code", ""):
		return False
	if getattr(exc, "exc_type", None) not in (None, "ValidationError"):
		return False
	text = str(exc)
	return _METHOD_NOT_FOUND_MARKER in text or _SUBSCRIPTION_CONNECT_METHOD in text


HANDOVER_UNSUPPORTED_CODE = "HandoverUnsupported"


def is_handover_unsupported(exc: Exception) -> bool:
	"""Admin or its fleet host cannot do the handover yet: fall back to the pool push.

	CR-4 (2026-09-25 review): deliberately does NOT delegate to is_method_not_found.
	That function's own code-less text fallback also matches _SUBSCRIPTION_CONNECT_METHOD
	("api.tenant.subscription_connect") - an unrelated dotted path - so a stale admin
	rejection naming THAT endpoint (present, subscription_handover missing) used to be
	misread as "handover unsupported" too. The code-less + exc_type gate is the same one
	is_method_not_found uses (a coded or re-typed rejection can never be a bare missing-
	method answer), computed inline here and checked only against the markers this
	function actually cares about: Frappe's own fixed English marker
	(_METHOD_NOT_FOUND_MARKER) or subscription_handover's own dotted path
	(_SUBSCRIPTION_HANDOVER_METHOD) - the latter for a translated admin locale that
	leaves only the interpolated method name intact."""
	if getattr(exc, "code", "") == HANDOVER_UNSUPPORTED_CODE:
		return True
	if not isinstance(exc, AdminValidationError):
		return False
	if getattr(exc, "code", ""):
		return False
	if getattr(exc, "exc_type", None) not in (None, "ValidationError"):
		return False
	text = str(exc)
	return _METHOD_NOT_FOUND_MARKER in text or _SUBSCRIPTION_HANDOVER_METHOD in text


# Admin's private-network refusal codes (contract 4.3), plus the generic INVALID_REQUEST it
# raises for a malformed argument on the same endpoints. ``_do_post`` reads these BEFORE the
# HTTP-status / exc_type routing: admin sends them as 403 PermissionError, 409
# DuplicateEntryError, 400 InvalidRequestError and 429, and the status routing alone would
# turn the 403s into AdminAuthError (code lost) and a 503 into AdminUnreachableError.
PRIVATE_NETWORK_CODES = frozenset(
	{
		"PRIVATE_NETWORK_DISABLED",
		"PRIVATE_ADDRESS_INVALID",
		"PRIVATE_ADDRESS_TAKEN",
		"NOT_PRIVATE_CUSTOMER",
		"EMAIL_NOT_CONFIRMED",
		"PRIVATE_HOLD_UNAVAILABLE",
		"CONNECTION_CHECK_BUSY",
		"RATE_LIMITED_PRIVATE_NETWORK",
		"INVALID_REQUEST",
	}
)
_PRIVATE_NETWORK_CODES = PRIVATE_NETWORK_CODES  # old private name, kept for any importer


def _rejection(message: str, *, payload, status: int, exc_type: str = "") -> AdminValidationError:
	"""Build the known-4xx rejection, preserving admin's contract when it sent
	one (returned for the caller to ``raise``).

	AdminContractError is a SUBCLASS of AdminValidationError, so this is a strict
	widening: every caller that only knows the parent - the whole non-onboarding
	surface - sees the same class and the same ``str(e)`` it saw before, and only
	a caller that asks for ``code`` notices the difference."""
	err = _contract_error(payload)
	if not err:
		return AdminValidationError(message, exc_type=exc_type or None)
	# The contract's own display copy wins over Frappe's generic extraction: on
	# the THROWN shape the latter degrades to the bare exception class name when
	# the body carries no _server_messages, and "DuplicateEntryError" is not a
	# sentence to put in front of a customer.
	return AdminContractError(
		err.get("message") or message or f"admin returned {status}",
		code=str(err.get("code") or ""),
		contract_code=str(err.get("contract_code") or ""),
		recovery=str(err.get("recovery") or ""),
		error=err,
		exc_type=exc_type or None,
		http_status=status,
	)


# Admin ``error.code`` values that name a PERMANENT rejection: the admin was
# reached, validated the request and refused it, so re-sending the SAME payload
# can never converge. jarvis_admin_v2's @fleet_endpoint answers a FleetError
# with HTTP 502 and ``error.code`` = the raising class's name, so a config
# refusal arrives on the wire wearing the same status as a gateway fault - which
# is how a rejected creds push came to be recorded as "pending: admin applying
# config" forever (jarvis #542).
#
# An ALLOWLIST, not a denylist: an unrecognised code keeps today's optimistic
# "admin may still be reconciling" handling, so a fleet error class we have not
# classified yet can only ever be too patient, never wrongly terminal.
_PERMANENT_REJECTION_CODES = frozenset(
	{
		# Bad provider slug, a provider with no resolvable base_url, an
		# unusable agent-config render - deterministic in the request itself.
		"FleetConfigError",
		# A pool apply the fleet-agent permanently rejected (its invalid_spec
		# envelope class). admin's own docstring: retrying the same desired
		# spec against a healthy fleet-agent can never converge.
		"PoolSpecRejected",
	}
)


def _permanent_rejection_code(envelope) -> str:
	"""admin's ``error.code`` when it names a permanent rejection, else "".

	Only ever consulted on a response the admin actually shaped (an ``ok:
	false`` envelope) - a proxy's HTML 502 has no envelope and never reaches
	here, so a genuine gateway fault cannot be mistaken for a refusal."""
	if not isinstance(envelope, dict):
		return ""
	err = envelope.get("error")
	if not isinstance(err, dict):
		return ""
	code = err.get("code") or ""
	return code if code in _PERMANENT_REJECTION_CODES else ""


def _request_maybe_delivered(e: BaseException) -> bool:
	"""True when a transport-level failure leaves it UNKNOWN whether admin received
	the request, so re-sending a NON-idempotent call could double its side effect
	(jarvis #743). False only when nothing was sent: a connect timeout, or a
	connection that was REFUSED / never established.

	Fails toward ``maybe`` on purpose. A wrong ``maybe`` costs one agent-run slot a
	3h wait for the stale-run reaper; a wrong ``not-delivered`` costs the customer a
	duplicate audit they pay for. Only the second is unrecoverable.

	  * ConnectTimeout       - the TCP handshake did not complete, nothing was sent.
	  * refused / DNS-failed  - urllib3 raises NewConnectionError / the OS raises
	    ConnectionRefusedError while OPENING the socket, so nothing was sent.
	  * a bare/read Timeout   - the request WAS sent, admin may be running it now.
	  * a reset / broken pipe - the request may already have crossed before the peer
	    dropped it.
	"""
	from urllib3.exceptions import NewConnectionError

	# A connect timeout is a Timeout AND a ConnectionError; check it first so it is
	# classified as not-delivered rather than swept up by the Timeout branch below.
	if isinstance(e, requests.ConnectTimeout):
		return False
	if isinstance(e, requests.Timeout):
		return True
	# A ConnectionError. Walk the (bounded) cause/reason chain for a definitive
	# "the socket never opened" marker; if we find one, nothing was sent. requests
	# wraps a refusal as ConnectionError(MaxRetryError(reason=NewConnectionError)),
	# so ``reason`` is followed alongside __cause__ / __context__ / exception args.
	chain, _truncated = _exception_chain(e)
	if any(isinstance(node, (ConnectionRefusedError, NewConnectionError)) for node in chain):
		return False
	# No not-delivered marker found (a reset, a broken pipe, an unknown wrap): the
	# request may already have been received.
	return True


def _do_post(url: str, body: dict, headers: dict, timeout_s: int, admin_url: str) -> dict:
	# Opt in only after this client can remove the private profile from JSON
	# responses. Older Admin versions safely ignore this additive header.
	headers = {**headers, "X-Jarvis-Runtime-Profile": "1"}
	try:
		resp = _admin_http_post(
			url, idempotent=_is_idempotent_admin_call(url), json=body, headers=headers, timeout=timeout_s
		)
	except (requests.ConnectionError, requests.Timeout) as e:
		# Log the raw network detail to Error Log for operator triage;
		# surface only the bench-friendly summary on the exception (the
		# UI renders this verbatim). Punch-list item from the 2026-06-16
		# review: error bodies were re-raised verbatim, leaking
		# internal exception strings (paths, urllib internals) into
		# the customer-facing toast.
		frappe.log_error(
			title="admin_client: network error",
			message=f"url={getattr(e, 'admin_url_tried', url)!r} error={e!r}",
		)
		# jarvis #743: a transport failure where admin MAY already have received the
		# request (a read timeout, a mid-flight reset) is distinct from one where
		# nothing was sent (connect timeout, connection refused). AdminAmbiguousError
		# is an AdminUnreachableError SUBCLASS, so every existing catcher is
		# unaffected; only a caller dispatching a non-idempotent turn branches on it
		# to avoid re-sending a call admin may already be running.
		if _request_maybe_delivered(e):
			raise AdminAmbiguousError(
				"admin did not answer in time; the request may already be running"
			) from e
		raise AdminUnreachableError("admin is unreachable; check network / service status") from e

	try:
		payload = resp.json()
	except ValueError:
		# Non-JSON response usually = Frappe 5xx HTML error page or an
		# upstream proxy 502/504. The body could include internal
		# paths/tracebacks; log it but don't surface to the bench UI.
		frappe.log_error(
			title="admin_client: non-JSON response",
			message=f"url={url!r} status={resp.status_code} body={resp.text[:1000]!r}",
		)
		raise AdminUnreachableError(
			f"admin returned non-JSON response (status {resp.status_code})", status_code=resp.status_code
		)

	envelope = payload.get("message", payload) if isinstance(payload, dict) else payload

	# Pre-extract the clean message + exc_type if Frappe wrapped a raised
	# exception. The status-based branches below prefer this clean text
	# over the raw envelope when available.
	exc_type = payload.get("exc_type", "") if isinstance(payload, dict) else ""
	clean = (
		_extract_frappe_message(payload)
		if (isinstance(payload, dict) and (exc_type or payload.get("_server_messages")))
		else ""
	)

	def _envelope_message() -> str:
		# _envelope_error_message already scrubs; clean is already scrubbed
		# (it came from _extract_frappe_message). Falling back to "" is fine.
		return _envelope_error_message(envelope) or clean or ""

	# Code first: a private-network refusal carries its machine code whatever status or
	# exception class admin used. A 429 keeps the rate-limit path below (it carries the
	# code and retry_after_seconds itself).
	if resp.status_code != 429:
		contract = _contract_error(payload)
		code = contract.get("code")
		if isinstance(code, str) and code in PRIVATE_NETWORK_CODES:
			raise _rejection(
				_envelope_message() or f"admin returned {resp.status_code}",
				payload=payload,
				status=resp.status_code,
				exc_type=exc_type,
			)

	# Status-based routing for the three unambiguous wire signals.
	# The 2026-06-16 review caught that the previous shape ran the
	# exc_type allowlist BEFORE the status check, so a 429 admin
	# response with exc_type="RateLimitedError" (not in the allowlist)
	# fell through to AdminUnreachableError - losing the rate-limit
	# category entirely. 401/403/429 always win.
	if resp.status_code in (401, 403):
		# Carry admin's structured ``error.code`` when the refusal envelope has one,
		# so callers branch on a stable token rather than the human sentence a
		# hardened control plane may omit (jarvis.account._is_never_paid_403).
		err_obj = (envelope or {}).get("error", {}) if isinstance(envelope, dict) else {}
		raise AdminAuthError(
			_envelope_message() or f"admin returned {resp.status_code}",
			status_code=resp.status_code,
			code=(err_obj.get("code") or "") if isinstance(err_obj, dict) else "",
		)
	if resp.status_code == 429:
		err = (envelope or {}).get("error", {}) if isinstance(envelope, dict) else {}
		# A CODED 429 (PAYMENT_CHECK_RATE_LIMITED) is "wait and ask again" and
		# must never be rendered as a decline; carry its code so a caller can
		# tell it from the stock per-IP limiter's bare status.
		contract = _contract_error(payload)
		raise AdminRateLimitedError(
			_envelope_error_message(envelope) or clean or "rate_limited",
			retry_after_seconds=int(err.get("retry_after_seconds") or 0),
			code=str(contract.get("code") or ""),
			recovery=str(contract.get("recovery") or ""),
			error=contract,
		)

	# Frappe-wrapped raised exception with no unambiguous status. Route
	# by exc_type allowlist; default to AdminUnreachableError when the
	# class isn't recognised.
	if exc_type:
		if exc_type in (
			"ValidationError",
			"DuplicateEntryError",
			"DoesNotExistError",
			# A ValidationError SUBCLASS admin raises when the customer's own billing
			# metadata is unusable. This list matches the exc_type STRING, not the
			# class hierarchy, so a subclass is invisible here unless it is named:
			# BillingMetadataRejected was therefore falling through to the unknown-
			# exc_type branch below and being logged as a surprise on every bad
			# GSTIN. It is a plain rejection with a precise, customer-safe message,
			# which is exactly what this allowlist is for.
			"BillingMetadataRejected",
			# Another ValidationError subclass, raised when the customer's partner
			# code is unknown or inactive. Same shape as BillingMetadataRejected: a
			# precise, customer-safe message that was falling through to the
			# unknown-exc_type branch and logging a spurious error on every rejected
			# partner code.
			"PartnerCodeRejected",
			# Admin's 400 for a malformed argument (private-network address, site_name).
			# A plain refusal; unlisted it logged an Error Log row per rejection.
			"InvalidRequestError",
		):
			# The THROWN wire shape: admin's contract ``error`` object rides at
			# the top level next to exc_type. Both survive here - the code for a
			# reader that has one, exc_type for the pre-contract admin that
			# sends nothing else.
			raise _rejection(clean, payload=payload, status=resp.status_code, exc_type=exc_type)
		# AuthenticationError ~ a token/credential failure (retry-eligible, 401);
		# PermissionError ~ an authorization denial (terminal, 403). Tag the
		# status so _post re-mints on the former but surfaces the latter as-is.
		if exc_type == "AuthenticationError":
			raise AdminAuthError(clean, status_code=401)
		if exc_type == "PermissionError":
			raise AdminAuthError(clean, status_code=403)
		# Unknown exc_type. Log it (so we learn what other admin error
		# classes to add to the allowlist) but don't embed admin_url +
		# raw exception class in the user-facing message.
		frappe.log_error(
			title=f"admin_client: unrecognised exc_type={exc_type!r}",
			message=f"url={url!r} clean={clean!r}",
		)
		# A response carrying an exc_type means the admin was REACHED and raised
		# an exception, so route by status exactly like the enveloped path below -
		# NOT as "unreachable". A 4xx is a rejected request (e.g. Helpdesk's
		# InvalidEmailAddressError, a ValidationError subclass that isn't on the
		# allowlist above) and must surface its clean message; only a 5xx is a
		# genuine admin fault.
		if 400 <= resp.status_code < 500:
			raise _rejection(
				clean or f"admin returned {resp.status_code}",
				payload=payload,
				status=resp.status_code,
				exc_type=exc_type,
			)
		raise AdminUnreachableError(
			clean or f"admin returned an unrecognised error: {exc_type}", status_code=resp.status_code
		)
	# Sprint-3 PR-8 (2026-06-16 review): a 4xx response with the
	# structured envelope ({"ok": false, "error": {...}}) is a
	# user-input / business-rule error, NOT an "admin is unreachable"
	# condition. The previous shape raised AdminUnreachableError for
	# both 4xx envelopes AND genuine 5xx / network failures, which
	# made _surface() in onboarding.py show "admin is unreachable;
	# try again" for things like "no subscription found" or
	# "downgrade not supported" - misleading and unhelpful.
	#
	# Route by HTTP status:
	#   4xx + envelope -> AdminValidationError (clean text to UI)
	#   5xx + envelope -> AdminUnreachableError (network / admin-down)
	#   200 with ok:false (rare; some endpoints inline failure) -> AdminUnreachableError
	#
	# jarvis #542 refines the last two: a 5xx (or an inlined ok:false) whose
	# ``error.code`` is on _PERMANENT_REJECTION_CODES is admin REFUSING the
	# request, not admin being unwell, so it raises the AdminRejectedError
	# subclass carrying that code + admin's own message. Callers that retry or
	# wait for a reconcile branch on it; everything else keeps catching the
	# base class exactly as before.
	if resp.status_code >= 400:
		msg = _envelope_error_message(envelope)
		if not msg:
			# No structured ``error.message`` -> log the raw body but
			# don't include it in the user-facing exception.
			frappe.log_error(
				title=f"admin_client: {resp.status_code} with no error.message",
				message=f"url={url!r} body={resp.text[:1000]!r}",
			)
			msg = f"admin returned {resp.status_code}"
		if 400 <= resp.status_code < 500:
			# The RETURNED wire shape: {"message": {"ok": false, "error": {...}}}
			# under a deliberate 4xx. Same error object as the thrown form, one
			# depth lower, and the same class comes out of here.
			raise _rejection(msg, payload=payload, status=resp.status_code)
		rejected = _permanent_rejection_code(envelope)
		if rejected:
			raise AdminRejectedError(
				f"admin returned a {resp.status_code} error: {msg}",
				code=rejected,
				detail=msg,
			)
		raise AdminUnreachableError(
			f"admin returned a {resp.status_code} error: {msg}", status_code=resp.status_code
		)
	if isinstance(envelope, dict) and not envelope.get("ok", True):
		err = envelope.get("error", {}) or {}
		code = err.get("code") or "?"
		msg = _envelope_error_message(envelope)
		if not msg:
			frappe.log_error(
				title="admin_client: 200 with ok:false but no error.message",
				message=f"url={url!r} body={resp.text[:1000]!r}",
			)
			msg = "admin returned an error envelope with no message"
		# Keep code in the message (stable identifier admin_client
		# callers + ops can grep for). admin_url is intentionally
		# omitted - the bench knows where it's pointing.
		if _permanent_rejection_code(envelope):
			raise AdminRejectedError(f"{code}: {msg}", code=code, detail=msg)
		raise AdminUnreachableError(f"{code}: {msg}", status_code=resp.status_code)
	from jarvis.chat.runtime_profile import private_connection

	return private_connection(envelope.get("data", envelope) if isinstance(envelope, dict) else envelope)
