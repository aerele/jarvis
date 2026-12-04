"""Canvas references in chat replies, and the canvas helpers that tool receipts use.

The agent can write a file under the canvas directory of its container and name it in the reply
(``canvas/<path>.<ext>``, or an ``[embed ...]`` marker for a hosted document). The canvas
directory is ONE directory for every user and every session of a tenant, so a name in a reply
proves nothing about who made the file. A canvas that the model names is therefore never fetched
(OD-10-9): ``persist_canvases`` removes the runtime reference forms from the stored reply and
nothing else, and the plugin canvas route answers 404 for every name.

``_type_for`` and ``_title_for`` classify the Files that the site's own tools produce (tool
receipts); ``strip_saved_host_client`` sanitizes saved dashboard HTML.
"""

from __future__ import annotations

import logging
import re
from bisect import bisect_right
from functools import lru_cache

import frappe

from jarvis.chat.runtime_profile import RuntimeProfileError, get_profile

MSG = "Jarvis Chat Message"

# Supported artifact extension -> render type.
#   html/svg -> sandboxed iframe srcdoc
#   pdf      -> iframe/embed (browser PDF viewer)
#   image    -> <img>
#   file     -> download card (no inline render)
_EXT_TYPE = {
	"html": "html",
	"htm": "html",
	"svg": "svg",
	"pdf": "pdf",
	"png": "image",
	"jpg": "image",
	"jpeg": "image",
	"gif": "image",
	"webp": "image",
	"xlsx": "file",
	"xls": "file",
	"csv": "file",
	"json": "file",
	"txt": "file",
	"md": "file",
}
# Longest-first so the alternation matches "html" before "htm", "jpeg" before "jpg".
_EXTS = "|".join(sorted(_EXT_TYPE, key=len, reverse=True))

# A canvas path: "<dir>/<dir>/<file>.<ext>"; ``(?![\w])`` stops "foo.htmlx" from matching "foo.html".
_PATH = r"(?:[\w.\-]+/)*[\w.\-]+"
_TARGET = rf"{_PATH}\.(?:{_EXTS})"

# The reply that replaces one which held nothing but references.
_NOT_SHOWN = "(A canvas was not shown.)"

# A hosted-embed marker ``[embed ref="<id>" title="..." /]``. The body is at most 512 characters,
# on one line; a quoted value may hold ``]``. The body is matched inside a window of that size
# (so every attempt is bounded), and the pieces of the pattern exclude each other by their first
# character (so a failed attempt is linear).
_EMBED_OPEN = re.compile(r"\[embed(?=[\s\]])")
_EMBED_BODY = re.compile(r"""(?:[^\]"'\n]|"[^"\n]*"|'[^'\n]*')*\]""")
_EMBED_BODY_MAX = 512
_LINK_TEXT_MAX = 512

# Code, as the chat renderer sees it (``frontend/src/markdown.js``): a fence opens on a line of
# "```" with an optional language and closes on a line of "```"; an unclosed fence runs to the end
# of the text; "~~~" is not a fence. Inline code is ``...`` outside the fences.
_FENCE_LANG = re.compile(r"[A-Za-z0-9_-]*")
_INLINE_CODE = re.compile(r"`[^`]+`")

# Script blocks that the canvas host adds to a hosted document (live-reload socket).
_SCRIPT_BLOCK = re.compile(r"<script\b.*?</script>", re.IGNORECASE | re.DOTALL)


def strip_saved_host_client(text: str) -> str:
	"""Sanitize authorized historical HTML using its validated local profile."""
	from jarvis.chat.runtime_profile import get_saved_content_profile

	profile = get_saved_content_profile()
	marker = profile.live_reload_route[1:]
	return _SCRIPT_BLOCK.sub(lambda m: "" if marker in m.group(0) else m.group(0), text or "")


def _type_for(name: str) -> str:
	ext = name.rsplit(".", 1)[-1].lower()
	return _EXT_TYPE.get(ext, "file")


def _http_base(agent_url: str) -> str:
	"""ws://host:port → http://host:port (gateway HTTP shares the WS port)."""
	base = (agent_url or "").strip().rstrip("/")
	if base.startswith("ws://"):
		return "http://" + base[len("ws://") :]
	if base.startswith("wss://"):
		return "https://" + base[len("wss://") :]
	return base


def _title_for(name: str, content: bytes | None, typ: str) -> str:
	"""Prefer the artifact's own <title> (text types); else prettify the
	filename (charts/sales-this-month.svg → "Sales This Month")."""
	base = name.rsplit("/", 1)[-1]
	if typ in ("html", "svg") and content:
		try:
			text = content.decode("utf-8", "ignore")
			m = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
			if m and m.group(1).strip():
				return m.group(1).strip()[:120]
		except Exception:
			pass
	stem = re.sub(r"\.\w+$", "", base).replace("-", " ").replace("_", " ").strip()
	return stem.title() or base


def _canvas_route() -> str:
	try:
		return get_profile().canvas_route
	except RuntimeProfileError:
		from jarvis.legacy_compatibility import _embedded

		# The legacy canvas and live-reload routes share the same gateway prefix.
		gateway_prefix, _ = _embedded()[1].live_reload_route.rsplit("/", 1)
		return f"{gateway_prefix}/canvas/"


@lru_cache(maxsize=8)
def _token_patterns(route: str) -> tuple[re.Pattern, re.Pattern]:
	"""(markdown link, bare token) for the canvas prefixes: ``canvas/``, ``./canvas/`` and the
	profile's route. Both are case-sensitive and start-anchored: a bare token starts at the start
	of the text or after whitespace, ``(``, ``"`` or ``'``; so ``https://x/canvas/a.pdf``,
	``/srv/x/canvas/a.html`` and ``Canvas/README.md`` never match."""
	prefix = "|".join(re.escape(p) for p in ("canvas/", "./canvas/", route))
	link = re.compile(rf"\[[^\[\]\n]{{0,{_LINK_TEXT_MAX}}}\]\(\s{{0,16}}(?:{prefix}){_TARGET}\s{{0,16}}\)")
	bare = re.compile(rf"""(?<![^\s("'])(?:{prefix}){_TARGET}(?![\w])""")
	return link, bare


def _code_spans(text: str) -> list[tuple[int, int]]:
	"""Sorted, disjoint (start, end) spans of fenced and inline code."""
	spans: list[tuple[int, int]] = []
	plain: list[tuple[int, int]] = []  # text outside the fences
	fence_start: int | None = None
	plain_start = 0
	pos = 0
	for line in text.split("\n"):
		line_end = pos + len(line)
		stripped = line.strip()
		if fence_start is None:
			if stripped.startswith("```") and _FENCE_LANG.fullmatch(stripped[3:].strip()):
				plain.append((plain_start, pos))
				fence_start = pos
		elif stripped == "```":
			spans.append((fence_start, min(line_end + 1, len(text))))
			fence_start = None
			plain_start = min(line_end + 1, len(text))
		pos = line_end + 1
	if fence_start is not None:
		spans.append((fence_start, len(text)))
	else:
		plain.append((plain_start, len(text)))
	for start, end in plain:
		spans.extend(m.span() for m in _INLINE_CODE.finditer(text, start, end))
	spans.sort()
	return spans


def _embed_spans(text: str):
	for opening in _EMBED_OPEN.finditer(text):
		window = text[opening.end() : opening.end() + _EMBED_BODY_MAX + 1]
		if "]" not in window:
			continue
		body = _EMBED_BODY.match(window)
		if body:
			yield opening.start(), opening.end() + body.end()


def _reference_spans(text: str) -> list[tuple[int, int]]:
	"""Sorted, disjoint (start, end) spans of the runtime reference forms outside code."""
	link, bare = _token_patterns(_canvas_route())
	found = list(_embed_spans(text))
	found.extend(m.span() for m in link.finditer(text))
	found.extend(m.span() for m in bare.finditer(text))
	if not found:
		return []
	code = _code_spans(text)
	code_starts = [start for start, _end in code]
	kept: list[tuple[int, int]] = []
	last_end = 0
	for start, end in sorted(found, key=lambda span: (span[0], -span[1])):
		if start < last_end:
			continue  # inside an earlier reference
		i = bisect_right(code_starts, start)
		if i and code[i - 1][1] > start:
			continue  # starts inside code
		if i < len(code) and code[i][0] < end:
			continue  # runs into code
		kept.append((start, end))
		last_end = end
	return kept


def remove_canvas_references(text: str) -> tuple[str, int]:
	"""``(text, count)``: ``text`` without its runtime canvas references, and how many were removed.

	Removed, outside code: a single-line ``[embed ...]`` marker; a markdown link whose target is a
	scheme-less canvas path; a token that starts with ``canvas/``, ``./canvas/`` or the profile's
	canvas route and ends in a known extension. Never removed: anything with a scheme or a host
	(``https://x/canvas/a.pdf``), absolute container paths, words that only contain ``canvas`` and
	everything inside code. The rest of the text is not changed, except one space next to a removed
	reference. A reply that is empty after a removal becomes one fixed line."""
	if not text:
		return text or "", 0
	spans = _reference_spans(text)
	if not spans:
		return text, 0
	out: list[str] = []
	pos = 0
	for start, end in spans:
		if start > pos and text[start - 1] in " \t":
			start -= 1
		elif end < len(text) and text[end] in " \t":
			end += 1
		out.append(text[pos:start])
		pos = end
	out.append(text[pos:])
	cleaned = "".join(out)
	return (cleaned if cleaned.strip() else _NOT_SHOWN), len(spans)


def _logger() -> logging.Logger:
	"""The ``jarvis.chat.canvas`` logger, level pinned to INFO.

	``frappe.logger`` defaults to ERROR (WARNING on a dev server), which would drop the one line
	``persist_canvases`` writes. Same pattern as ``jarvis.chat.latency``; the logger has its own
	file (``logs/jarvis.chat.canvas.log``), so no other logger gets chattier."""
	logger = frappe.logger("jarvis.chat.canvas", allow_site=True)
	if logger.level == 0 or logger.level > logging.INFO:
		logger.setLevel(logging.INFO)
	return logger


def _log_removed(assistant_msg_name: str, count: int) -> None:
	"""One INFO line: the message and a count, never a name, id, URL or key. Never raises: a
	broken log file must not stop the write."""
	try:
		_logger().info("canvas references removed, not fetched msg=%s count=%d", assistant_msg_name, count)
	except Exception:
		pass


def persist_canvases(assistant_msg_name: str, content: str) -> list:
	"""Remove the canvas references from the assistant reply; fetch nothing (OD-10-9).

	A canvas name in model text proves nothing about who made the file, so no canvas is fetched,
	attached or stamped on the message. The runtime reference forms are removed from the stored
	reply and one INFO line records the count. Returns ``[]`` (the caller publishes only a
	non-empty list)."""
	# A FEFO delegate can name a canvas before writeback. The Run association and opaque
	# visibility proof are resolved by server data first, so an invalid proof cannot cause a write.
	from jarvis.chat.agent_scope import assert_fefo_message_artifact_scope

	assert_fefo_message_artifact_scope(assistant_msg_name)
	cleaned, count = remove_canvas_references(content)
	if not count:
		return []
	_log_removed(assistant_msg_name, count)
	try:
		frappe.db.set_value(MSG, assistant_msg_name, "content", cleaned)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the cleaned reply survives a later failure
	except Exception:
		frappe.db.rollback()
		raise
	return []
