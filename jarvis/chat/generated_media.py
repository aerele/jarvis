"""Generated-image handling for chat turns: native ``MEDIA:`` markers and gateway media blocks.

The codex ``imagegen`` skill writes images onto the container's disk under
``codex-home/generated_images/``. The fleet listing of that directory is tenant-wide: one
``codex-home`` serves every user and session of the tenant, and the wire carries no session, turn
or user id. The bench must not attach its items to a chat turn (jarvis OD-7), so
``persist_generated_images`` is a deliberate no-op until the OD-5 clean-up removes its call site in
``turn_handler.persist_rich_outputs``. A codex image still reaches the chat through the gateway as an
``image`` content block (``seed_media_urls``).
"""

from __future__ import annotations

import logging
import mimetypes
import os
import re

import frappe

# Kept until the OD-5 clean-up: no code here uses it, but the PF-3 test helper (``gateway()`` in
# ``test_chat_file_owner``) patches ``generated_media.admin_client`` and fails if the name is gone.
from jarvis import admin_client
from jarvis.chat.runtime_profile import get_profile

MSG = "Jarvis Chat Message"
CONV = "Jarvis Conversation"
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


def _append_canvas_items(assistant_msg_name: str, new_items: list[dict]) -> None:
	"""Append canvas items to a message's ``canvas`` JSON in one read-modify-write.
	Shared by the native-media and media-block seeders.

	NOTE: the read-append-write is not atomic (accepted pre-existing pattern); both
	callers dedup by ``source`` first, so a finalize-effect retry re-appends nothing.
	MUST run after ``canvas.persist_canvases`` (which overwrites the field wholesale),
	which the worker guarantees by block order."""
	existing = frappe.db.get_value(MSG, assistant_msg_name, "canvas")
	items = (frappe.parse_json(existing) if existing else []) or []
	items.extend(new_items)
	frappe.db.set_value(MSG, assistant_msg_name, "canvas", frappe.as_json(items))
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- seen by other workers


def _logger() -> logging.Logger:
	"""The ``jarvis.chat.generated_media`` logger, level pinned to INFO.

	``frappe.logger`` defaults to ERROR (WARNING on a dev server), which would drop the one
	line ``persist_generated_images`` writes. Same pattern as ``jarvis.chat.latency``; the logger
	has its own file (``logs/jarvis.chat.generated_media.log``), so no other logger gets chattier.
	"""
	logger = frappe.logger("jarvis.chat.generated_media", allow_site=True)
	if logger.level == 0 or logger.level > logging.INFO:
		logger.setLevel(logging.INFO)
	return logger


def _log_skip(assistant_msg_name: str, conversation_id: str) -> None:
	"""One INFO line for each call. Never raises: a broken log file must not change the result."""
	try:
		_logger().info(
			"imagegen pull skipped: no per-turn key message=%s conversation=%s",
			assistant_msg_name,
			conversation_id,
		)
	except Exception:
		pass


def persist_generated_images(assistant_msg_name: str, conversation_id: str, turn_start_ms: int) -> list[dict]:
	"""Deliberate no-op (jarvis OD-7): attaches nothing and returns ``[]``.

	The fleet pull behind ``admin_client.get_generated_media`` is tenant-wide and carries no
	session or turn id, so any image it returns may belong to another user's chat. It is not
	called, and nothing is saved, appended to the canvas, or committed. One INFO line records the
	call. The signature stays so ``turn_handler.persist_rich_outputs`` is unchanged; the OD-5
	clean-up removes the call site and this function. A codex image still arrives through the
	gateway media block (``seed_media_urls``).

	TODO(OD-5), after the PF-3 PR merges:
	- remove the ``imagegen`` block and its comment in ``turn_handler.persist_rich_outputs``;
	- remove this function and the ``admin_client`` import above;
	- remove ``admin_client.get_generated_media``;
	- fix the ``_turn_start_ms`` docstring in ``finalize.py``;
	- change the patch targets ``jarvis.admin_client.get_generated_media`` in the OD-7 and PF-3 tests.
	"""
	_log_skip(assistant_msg_name, conversation_id)
	return []


# --------------------------------------------------------------------------- #
# Native media markers and gateway blocks.
#
# OD-10: the bench no longer FETCHES a path the model wrote. The media store is
# ONE directory for every session and user of the tenant, and a path carries no
# session, so a path the model names can point at another user's image. The
# lines are still stripped; the conversation's own image arrives as a gateway
# media block (below), which is compared with the conversation's session key.
# --------------------------------------------------------------------------- #

# A ``MEDIA:`` directive = a line that, after leading whitespace, starts with
# ``MEDIA:`` (the agent runtime's contract: ``line.trimStart().toUpperCase().startsWith``).
# ``\s*`` (not ``[ \t]*``) also catches NBSP / ideographic-space indentation like
# the agent runtime's ``trimStart``. The payload is everything after ``MEDIA:``
# (surrounding backticks trimmed). NOT fence-aware: an unbalanced/unterminated code
# fence earlier in the reply must never let a real trailing marker survive — D2
# already favours leak-safety over preserving a fenced example, so every such line
# is consumed.
_MEDIA_PREFIX = re.compile(r"^\s*MEDIA:\s*(.*?)\s*$", re.IGNORECASE)


def _media_lines(text: str):
	"""Yield ``(line_index, payload)`` for each line that is a ``MEDIA:`` directive.
	The payload has its surrounding backticks stripped. The marker gate and
	``strip_media_lines`` use the line regardless of its payload. Two markers on
	one line are stripped together. A non-string input yields nothing."""
	if not isinstance(text, str):
		return
	for i, line in enumerate(text.splitlines()):
		m = _MEDIA_PREFIX.match(line)
		if m:
			yield i, m.group(1).strip().strip("`").strip()


def _valid_media_path(path: str) -> bool:
	"""Check whether an embedded path qualifies for stripping from the reply."""
	if not path.startswith(get_profile().media_root):
		return False
	rel = path[len(get_profile().media_root) :]
	if not rel or rel.startswith("/") or ".." in rel.split("/"):
		return False
	return path.lower().endswith(tuple(_IMAGE_EXTS))


def detect_media_paths(text: str) -> list[str]:
	"""OD-10: always ``[]``. A path the model wrote is never fetched: the media
	store is shared by every session of the tenant and a path has no session.

	Returning ``[]`` is load-bearing: ``persist_rich_outputs`` runs the post-yield
	harvest only when ``media_rels`` is empty, and the harvest delivers this
	session's own media block. ``_media_lines`` / ``_embedded_media_lines`` still
	drive the stripping (``strip_media_lines``) and the marker gates
	(``has_media_marker`` / ``has_embedded_media_path``), so the line never reaches
	the user. Kept for its call sites until the clean-up."""
	return []


def strip_media_lines(text: str) -> str:
	"""Remove EVERY line-anchored ``MEDIA:`` line from the visible reply — handled,
	external, malformed, even a ``MEDIA:``-prefixed prose/fenced line — PLUS any
	line carrying a qualifying embedded media path (see ``_embedded_media_lines``).

	Deliberately broader than the agent runtime for ``MEDIA:`` (which keeps a
	``MEDIA:``-prefixed line whose payload is not a path, and preserves fenced
	examples): we favour leak-safety over that fidelity (Q3 decision D2). Being
	fence-UNAWARE is load-bearing — an unbalanced fence must never leave a real
	trailing marker. An embedded-path line is the OPPOSITE: only stripped when its
	path actually qualifies — it is ordinary prose otherwise (e.g. a path outside
	the media root, a traversal attempt, or a non-image extension), never leak-
	safety-first, since it is not a dedicated protocol marker."""
	return strip_media_lines_with_count(text)[0]


def strip_media_lines_with_count(text: str) -> tuple[str, int]:
	"""Strip media marker lines and return the number of lines removed."""
	if not text:
		return text, 0
	drop = {i for i, _ in _media_lines(text)}
	drop |= {i for i, _ in _embedded_media_lines(text)}
	if not drop:
		return text, 0
	kept = [ln for i, ln in enumerate(text.splitlines()) if i not in drop]
	return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip(), len(drop)


# --------------------------------------------------------------------------- #
# Embedded-path media detection (image/video/music tool deferred replies).
#
# The agent runtime's image/video/music generation tools detach into a
# background task and, ~25-30s later, restart the session with a model-authored reply that
# NAMES the generated file's path in free text - "Attachment: <path>",
# `path="<path>"`, or a markdown image `![alt](<path>)` - not a ``MEDIA:``
# marker line (that is a distinct protocol the runtime uses for its own
# "automatic" delivery fallback). The wording is model-authored and unstable;
# the absolute path under the agent media root is the only stable anchor.
# --------------------------------------------------------------------------- #

# A path token: the media root followed by everything up to the first
# whitespace / quote / paren / angle-bracket / comma / semicolon - the usual
# terminators of "Attachment: <path>", 'path="<path>"' and markdown
# "![alt](<path>)". Matched on ANY line, not just a dedicated marker line.
_EMBEDDED_MEDIA_SUFFIX = r"[^\s\"'()<>,;]+"


def _embedded_media_lines(text: str):
	"""Yield ``(line_index, path)`` for lines carrying a QUALIFYING embedded
	media path outside a ``MEDIA:`` marker. A line whose only candidate path is
	NOT qualifying (outside the root, a traversal attempt, a non-image
	extension) yields nothing for that line - it is ordinary prose and stays
	completely untouched, never partially stripped. A line already claimed by a
	``MEDIA:`` marker is skipped (that marker already owns the line)."""
	if not isinstance(text, str):
		return
	pattern = re.compile(re.escape(get_profile().media_root) + _EMBEDDED_MEDIA_SUFFIX)
	marker_lines = {i for i, _ in _media_lines(text)}
	for i, line in enumerate(text.splitlines()):
		if i in marker_lines:
			continue
		for m in pattern.finditer(line):
			path = m.group(0)
			if _valid_media_path(path):
				yield i, path
				break  # one image per line is all the tool ever emits


def has_media_marker(text: str) -> bool:
	"""True for any line-anchored ``MEDIA:`` directive. The flag forces a
	stored-content overwrite even when stripping the line leaves empty text.
	See ``has_embedded_media_path`` for the separate embedded-path check."""
	return next(_media_lines(text), None) is not None


def has_embedded_media_path(text: str) -> bool:
	"""True if the reply has any line ``strip_media_lines`` will remove for a
	QUALIFYING embedded media path (outside a ``MEDIA:`` marker - see
	``_embedded_media_lines``). Kept separate from ``has_media_marker``: an
	embedded path is ordinary prose unless it fully qualifies, never a leak-
	safety-first signal, so a caller must opt in explicitly rather than getting
	it folded into the marker gate."""
	return next(_embedded_media_lines(text), None) is not None


def _message_canvas(assistant_msg_name: str) -> list[dict]:
	"""Read the canvas items already on this message."""
	canvas_json = frappe.db.get_value(MSG, assistant_msg_name, "canvas")
	if not canvas_json:
		return []
	try:
		items = frappe.parse_json(canvas_json)
	except (TypeError, ValueError):
		return []
	return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def seed_media(assistant_msg_name: str, agent_url: str, token: str, sources: list[str]) -> list[dict]:
	"""OD-10: fetches nothing and saves nothing; always returns ``[]``.

	A path the model wrote is never fetched (see the OD-10 note above). The only
	callers that still pass ``sources`` are Turn rows stored BEFORE the deploy
	(``terminal_payload.media_rels``): they get ONE Error Log with the count and
	the message id, never a path. The log has its own ``try/except``: a failing
	logger never reaches the caller. ``agent_url`` and ``token`` are kept for the
	signature until the clean-up."""
	if sources:
		_log_media_error(
			"chat media: stored media path not fetched",
			f"{len(sources)} stored media path(s) not fetched for {assistant_msg_name}",
			assistant_msg_name,
			count=len(sources),
		)
	return []


# --------------------------------------------------------------------------- #
# Gateway-attached content blocks (image/video/audio/document on the final
# chat message itself - the runtime's own buildManagedMediaBlock). Distinct
# delivery mechanism from the MEDIA:/embedded-path text markers above: the
# gateway serves these at a relative URL of its own, not a container path.
# --------------------------------------------------------------------------- #

_ATTACHMENT_ID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_MAX_MEDIA_URLS_PER_TURN = 8
_MAX_MEDIA_URL_BYTES = 8 * 1024 * 1024
_BLOCK_REFUSED_TITLE = "chat media: block refused"
_FORMAT_DRIFT_TITLE = "chat media: block refused (format drift)"
_FORMAT_DRIFT_REASONS = {"bad_shape", "bad_escape"}
_REFUSAL_REASONS = _FORMAT_DRIFT_REASONS | {"empty_key", "other_session"}
_REFUSAL_WATCH_TITLE = "chat media: block refusals need attention"
_REFUSAL_WATCH_LIMIT = 10
_MARKER_NO_BLOCK_TITLE = "chat media: marker stripped without block"


def fetch_media_url(
	agent_url: str,
	token: str,
	url: str,
	*,
	mime_type: str | None = None,
	failure_counts: dict[str, int] | None = None,
	ticketed: bool = False,
) -> bytes | None:
	"""GET one gateway-attached media block from the tenant's own gateway
	(binary-safe, redirect-disabled, size-bounded). Validate the relative URL
	again before sending the request. Accept image responses or responses that
	match the block's declared MIME type."""
	from jarvis.chat.canvas import _http_base

	base = _http_base(agent_url)
	path = url.partition("?")[0] if ticketed else url
	if not base or not (token or ticketed) or isinstance(_parse_outgoing_url(path), str):
		content, reason = None, "invalid_request"
	else:
		# SVG can carry script. A native tenant (and a gateway known to be 2026.11+) refuses it,
		# and so does the ticket fetch; a tenant on an older runtime keeps its old behaviour.
		from jarvis import native_runtime

		refuse_svg = ticketed or native_runtime.is_native_pool() or native_runtime.gateway_is_v11()
		content, reason = _read_media_url(
			base, "" if ticketed else token, url, mime_type, refuse_svg=refuse_svg
		)
	if reason and failure_counts is not None:
		failure_counts[reason] = failure_counts.get(reason, 0) + 1
	return content


_IMAGE_MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")


def _looks_like_image(head: bytes) -> bool:
	"""PNG, JPEG, GIF, or WebP (RIFF....WEBP) by its first bytes."""
	return head.startswith(_IMAGE_MAGIC) or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")


def _read_media_url(
	base: str, token: str, url: str, mime_type: str | None, *, refuse_svg: bool = False
) -> tuple[bytes | None, str]:
	import requests

	try:
		with requests.get(
			f"{base}{url}",
			headers={"Authorization": f"Bearer {token}"} if token else {},
			timeout=15,
			stream=True,
			allow_redirects=False,
		) as r:
			if r.status_code != 200:
				return None, "http_status"
			ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
			if refuse_svg and ("svg" in ctype or "svg" in (mime_type or "").lower()):
				return None, "content_type"
			generic = ctype in ("application/octet-stream", "binary/octet-stream", "")
			declared_image = (mime_type or "").lower().startswith("image/")
			if not (ctype.startswith("image/") or (mime_type and ctype == mime_type.lower())) and not (
				generic and declared_image
			):
				return None, "content_type"
			buf = bytearray()
			for chunk in r.iter_content(64 * 1024):
				buf += chunk
				if len(buf) > _MAX_MEDIA_URL_BYTES:
					return None, "size_limit"
	except requests.Timeout:
		return None, "timeout"
	except Exception:
		return None, "request_error"
	if not buf:
		return None, "empty_body"
	if generic and not _looks_like_image(bytes(buf[:16])):
		# A generic content-type is taken only for a declared image whose bytes ARE an image.
		return None, "content_type"
	return bytes(buf), ""


def fetch_media_by_ticket(
	agent_url: str, session_key: str, artifact_id: str, *, mime_type: str | None = None
) -> bytes | None:
	"""Download a managed media artifact with a one-time ticket. From 2026.11 the agent
	runtime's media route refuses the paired device's bearer; it serves a ``mediaTicket``
	that ``artifacts.download`` issues to a connected client instead (read scope, no owner
	token). The ticket is asked for with the conversation's own session key, and the URL it
	returns must parse as that same session's media path. The ticket is bound to the issuing
	connection, so the download happens while the pooled session is still checked out.
	Best-effort: None on any failure."""
	from jarvis.chat import agent_session_pool

	if not (agent_url and session_key and artifact_id):
		return None
	ws_url = agent_url.replace("http://", "ws://").replace("https://", "wss://")
	try:
		with agent_session_pool.checkout(ws_url) as sess:
			res = sess._request(
				"artifacts.download",
				{"sessionKey": session_key, "artifactId": artifact_id, "transport": "http"},
				timeout_s=20,
			)
			url = ((res or {}).get("payload") or {}).get("url") or ""
			path, _, query = url.partition("?")
			if not isinstance(_parse_session_media_url(path, session_key), tuple):
				return None
			if not query.startswith("mediaTicket="):
				return None
			return fetch_media_url(agent_url, "", url, mime_type=mime_type, ticketed=True)
	except Exception:
		return None


def _media_url_filename(attachment_id: str, mime_type: str | None) -> str:
	ext = (mimetypes.guess_extension(mime_type or "") or "").lower() if mime_type else ""
	if ext not in _IMAGE_EXTS and ext not in (".mp4", ".webm", ".mp3", ".wav", ".pdf"):
		ext = ext or ".bin"
	return "jarvis-media-" + attachment_id + ext


def _canvas_type_for_mime(mime_type: str | None) -> str:
	m = (mime_type or "").lower()
	if m.startswith("image/"):
		return "image"
	if m.startswith("video/"):
		return "video"
	if m.startswith("audio/"):
		return "audio"
	return "file"


# OD-10: the ONE parser for the shape of a gateway media block url. The session part is
# compared with the conversation's session key, so the parser is strict: every ``%`` must
# start a valid escape (like the gateway's ``decodeURIComponent``), and the part is decoded
# ONCE.
_OUTGOING_URL_RE = re.compile(rf"/api/chat/media/outgoing/([^/?#]+)/({_ATTACHMENT_ID_PATTERN})/full")
_OUTGOING_SESSION_PART_RE = re.compile(r"(?:[A-Za-z0-9._~:@!$&'()*+,;=-]|%[0-9A-Fa-f]{2})+")
_BAD_ESCAPE_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")


def _parse_outgoing_url(url) -> tuple[str, str] | str:
	"""``(decoded_session_key, attachment_id)`` for a well-formed outgoing media url, else a
	reason string: ``bad_shape`` (no full match, or a character the gateway never emits) or
	``bad_escape`` (a ``%`` that starts no valid escape, or bytes that are not UTF-8)."""
	from urllib.parse import unquote

	m = _OUTGOING_URL_RE.fullmatch(url) if isinstance(url, str) else None
	if not m:
		return "bad_shape"
	part, att = m.groups()
	if _BAD_ESCAPE_RE.search(part):
		return "bad_escape"
	if not _OUTGOING_SESSION_PART_RE.fullmatch(part):
		return "bad_shape"
	try:
		return unquote(part, errors="strict"), att
	except UnicodeDecodeError:
		return "bad_escape"


def _refused_attachment_id(url) -> str | None:
	"""The attachment id of a refused url, only when the whole url has the outgoing shape and
	the id passed the UUID check; else ``None`` (never URL text)."""
	m = _OUTGOING_URL_RE.fullmatch(url) if isinstance(url, str) else None
	return m.group(2) if m else None


def _parse_session_media_url(url, session_key: str) -> tuple[str, str] | str:
	"""Parse an outgoing block URL and require an exact session match."""
	parsed = _parse_outgoing_url(url)
	if isinstance(parsed, str):
		return parsed
	if not session_key:
		return "empty_key"
	if parsed[0] != session_key:
		return "other_session"
	return parsed


def limit_terminal_media_urls(items: list[dict], session_key: str) -> list[dict]:
	"""Fit candidates into the pump terminal. Give distinct matching IDs priority."""
	if len(items) <= _MAX_MEDIA_URLS_PER_TURN:
		return items
	matching: dict[str, dict] = {}
	refused: list[dict] = []
	for item in items:
		parsed = _parse_session_media_url(item["url"], session_key)
		if isinstance(parsed, tuple):
			matching.setdefault(parsed[1], item)
			if len(matching) == _MAX_MEDIA_URLS_PER_TURN:
				return list(matching.values())
		elif len(refused) < _MAX_MEDIA_URLS_PER_TURN:
			refused.append(item)
	return [*matching.values(), *refused[: _MAX_MEDIA_URLS_PER_TURN - len(matching)]]


def _warn_media_log_failure(title: str, count: int | str, *, rolled_back: bool = False) -> None:
	try:
		action = "rolled back" if rolled_back else "write failed"
		frappe.logger("jarvis.chat.media").warning("%s: Error Log %s (count=%s)", title, action, count)
	except Exception:
		pass  # A log failure must not stop media or text delivery.


def _log_media_error(title: str, message: str, assistant_msg_name: str, *, count: int | str) -> bool:
	try:
		frappe.log_error(
			title=title, message=message, reference_doctype=MSG, reference_name=assistant_msg_name
		)
	except Exception:
		_warn_media_log_failure(title, count)
		return False
	return True


def _log_refused_blocks(
	title: str, assistant_msg_name: str, conversation, counts: dict[str, int], ids: list[str]
) -> None:
	"""Log one refusal group using reason counts and validated IDs."""
	reasons = ", ".join(f"{reason}={n}" for reason, n in sorted(counts.items()))
	count = sum(counts.values())
	logged = _log_media_error(
		title,
		f"reasons: {reasons}\nmessage: {assistant_msg_name}\n"
		f"conversation: {conversation}\nattachments: {', '.join(ids)}",
		assistant_msg_name,
		count=count,
	)
	if logged:
		frappe.db.after_rollback.add(lambda: _warn_media_log_failure(title, count, rolled_back=True))


def _file_urls_with_bytes_on_message(assistant_msg_name: str, content_hash: str) -> list[str]:
	"""Get matching File URLs on this message. Scope the lookup to the message
	so a File from another user cannot hide this user's attachment."""
	try:
		urls = frappe.get_all(  # system context: deduplication needs every matching File on this message
			"File",
			filters={
				"attached_to_doctype": MSG,
				"attached_to_name": assistant_msg_name,
				"content_hash": content_hash,
			},
			pluck="file_url",
		)
	except Exception:
		return []
	return [url for url in urls if url]


def seed_media_urls(assistant_msg_name: str, agent_url: str, token: str, items: list[dict]) -> list[dict]:
	"""Fetch each gateway-attached media block (``items`` = ``[{"url", "mime_type"},
	...]``, from ``agent_client._chat_final_media_urls``), save it as a private
	File on the assistant message, append to its ``canvas`` JSON, and return the
	new canvas items. Same idempotent-dedup / best-effort shape as before (dedup key =
	the attachment id, never the full session-key-bearing url) - safe to call again on a
	retry. MUST run AFTER ``canvas.persist_canvases`` (wholesale overwrite).

	OD-10: this is the ONE seam for every caller, and it binds the block to the
	conversation. A block is fetched only when ``_parse_outgoing_url`` accepts the url and
	its decoded session part EQUALS the conversation's ``session_key``. Otherwise nothing is
	fetched and Error Logs group format drift and session refusals separately.
	The fetch cap applies to matching blocks with distinct attachment IDs.
	Reuse Files with matching bytes on this message and add a canvas item if needed."""
	from frappe.core.doctype.file.utils import get_content_hash
	from frappe.utils.file_manager import save_file

	if not items:
		return []
	conversation = frappe.db.get_value(MSG, assistant_msg_name, "conversation")
	session_key = (frappe.db.get_value(CONV, conversation, "session_key") if conversation else "") or ""
	canvas = _message_canvas(assistant_msg_name)
	seen = {item["source"] for item in canvas if isinstance(item.get("source"), str)}
	canvas_urls = {item["file_url"] for item in canvas if isinstance(item.get("file_url"), str)}
	eligible_ids: set[str] = set()
	seen_hashes: set[str] = set()
	new_items: list[dict] = []
	attempts = 0
	failed_ids: list[str] = []
	failure_counts: dict[str, int] = {}
	refusals: dict[str, dict[str, int]] = {}
	refused_ids: dict[str, list[str]] = {}
	for item in items:
		url = item.get("url") if isinstance(item, dict) else None
		if not url:
			continue
		parsed = _parse_session_media_url(url, session_key)
		if isinstance(parsed, str):
			title = _FORMAT_DRIFT_TITLE if parsed in _FORMAT_DRIFT_REASONS else _BLOCK_REFUSED_TITLE
			counts = refusals.setdefault(title, {})
			counts[parsed] = counts.get(parsed, 0) + 1
			ids = refused_ids.setdefault(title, [])
			if len(ids) < _MAX_MEDIA_URLS_PER_TURN:
				att = _refused_attachment_id(url)
				if att and att not in ids:
					ids.append(att)
			continue
		key = parsed[1]
		if key in eligible_ids or len(eligible_ids) >= _MAX_MEDIA_URLS_PER_TURN:
			continue
		eligible_ids.add(key)
		if key in seen:
			continue
		mime_type = item.get("mime_type")
		if not isinstance(mime_type, str):
			mime_type = None
		attempts += 1
		content = fetch_media_url(agent_url, token, url, mime_type=mime_type, failure_counts=failure_counts)
		if not content and isinstance(item.get("artifact_id"), str) and item["artifact_id"]:
			# 2026.11 refuses the device bearer: ask for a one-time ticket, only for a block
			# that already passed the session check above.
			content = fetch_media_by_ticket(agent_url, session_key, item["artifact_id"], mime_type=mime_type)
			if not content:
				failure_counts["ticket_failed"] = failure_counts.get("ticket_failed", 0) + 1
		if not content:
			failed_ids.append(key)
			continue
		content_hash = get_content_hash(content)
		if content_hash in seen_hashes:
			continue
		existing_urls = _file_urls_with_bytes_on_message(assistant_msg_name, content_hash)
		if canvas_urls.intersection(existing_urls):
			seen_hashes.add(content_hash)
			continue
		if existing_urls:
			file_url = existing_urls[0]
		else:
			try:
				f = save_file(
					_media_url_filename(key, mime_type), content, MSG, assistant_msg_name, is_private=1
				)
			except Exception:
				_log_media_error(
					"chat worker: save gateway media block failed",
					f"message: {assistant_msg_name}\nconversation: {conversation}\nattachment: {key}",
					assistant_msg_name,
					count=1,
				)
				continue
			file_url = f.file_url
		new_items.append(
			{
				"name": file_url,
				"title": "Generated attachment",
				"type": _canvas_type_for_mime(mime_type),
				"file_url": file_url,
				"source": key,  # attachment id - dedup key, never the session-bearing url
			}
		)
		canvas_urls.add(file_url)
		seen_hashes.add(content_hash)

	for title, counts in refusals.items():
		_log_refused_blocks(title, assistant_msg_name, conversation, counts, refused_ids[title])
	if failed_ids:
		reasons = ", ".join(f"{reason}={n}" for reason, n in sorted(failure_counts.items()))
		_log_media_error(
			"chat worker: gateway media block fetch returned no content",
			f"failed: {len(failed_ids)}\nattempts: {attempts}\nreasons: {reasons}\nmessage: {assistant_msg_name}\n"
			f"conversation: {conversation}\nattachments: {', '.join(failed_ids)}",
			assistant_msg_name,
			count=len(failed_ids),
		)
	if new_items:
		_append_canvas_items(assistant_msg_name, new_items)
	return new_items


def log_marker_without_block(assistant_msg_name: str, marker_count: int | None) -> None:
	"""Record one stripped-marker message with no delivered gateway block."""
	count = marker_count if marker_count is not None else "unknown"
	try:
		if any(
			item.get("file_url")
			and isinstance(item.get("source"), str)
			and re.fullmatch(_ATTACHMENT_ID_PATTERN, item["source"])
			for item in _message_canvas(assistant_msg_name)
		):
			return
		if not frappe.db.exists(
			"Error Log",
			{
				"method": _MARKER_NO_BLOCK_TITLE,
				"reference_doctype": MSG,
				"reference_name": assistant_msg_name,
			},
		):
			_log_media_error(
				_MARKER_NO_BLOCK_TITLE,
				f"message={assistant_msg_name} count={count}",
				assistant_msg_name,
				count=count,
			)
	except Exception:
		_warn_media_log_failure(_MARKER_NO_BLOCK_TITLE, count)


def media_refusal_watch() -> None:
	"""Hourly check for format drift or a refusal spike, with one alert per 24 hours."""
	since = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-24)
	filters = {"method": ["in", [_BLOCK_REFUSED_TITLE, _FORMAT_DRIFT_TITLE]], "creation": [">=", since]}
	counts = dict.fromkeys(sorted(_REFUSAL_REASONS), 0)
	page_size = 100
	start = 0
	while True:
		errors = frappe.get_all(  # system context: the hourly job counts refusals across the site
			"Error Log",
			filters=filters,
			pluck="error",
			order_by="name asc",
			limit_start=start,
			limit_page_length=page_size,
		)
		for error in errors:
			first_line = (error or "").partition("\n")[0]
			if not first_line.startswith("reasons: "):
				continue
			for entry in first_line.removeprefix("reasons: ").split(", "):
				reason, _, count = entry.partition("=")
				if reason in counts and count.isascii() and count.isdecimal():
					counts[reason] += int(count)
		if len(errors) < page_size:
			break
		start += page_size
	if sum(counts.values()) <= _REFUSAL_WATCH_LIMIT and not any(counts[r] for r in _FORMAT_DRIFT_REASONS):
		return
	if frappe.db.exists("Error Log", {"method": _REFUSAL_WATCH_TITLE, "creation": [">=", since]}):
		return
	reasons = ", ".join(f"{reason}={count}" for reason, count in counts.items())
	frappe.log_error(
		title=_REFUSAL_WATCH_TITLE, message=f"Media block refusals in the last 24 hours: {reasons}"
	)
