"""Files in and out through a channel (Amendments 31). Channel-neutral rules; the Telegram
specific parts (who a key is, how bytes are sent, the card in a group) sit behind small calls
(``_place``, ``telegram_files.send``, ``_park_card``) so a second channel adds an adapter only.

IN: the agent server already downloads a file a person sends (the Bot API gives the plugin no
file id, so the site cannot fetch it). The plugin reads those bytes and posts them, signed with
the turn's own key, to ``jarvis.api.channel_file_in``. ``take_in`` decides who is sending (a
linked person in a private chat, or in their own turn in a registered group; never a guest or
an allowed request), checks the agent's "Files and exports" extra, the size cap, the daily cap
and the content (sniffed from the bytes, never trusted from the name), then stores it as a
PRIVATE, unattached File of that person in ``Home/Telegram`` (the same File rules as a web chat
upload: extension allow list, JPEG metadata strip when the site has it on, intake hooks) and
returns the note a web chat attachment gets (``turn_handler._prepare_attachments``), so the same
file tools read it. Every file in, allowed or refused, writes one ``Jarvis Channel File`` row.

OUT: the export tools (Excel, PDF of a record's print format, a report, an existing File the
person may read) run as in the web chat. On a Telegram key ``after_tool`` then delivers the
file to the chat the turn came from (never another chat; the model never names a chat): in a
private chat at once, in a group only after the person who asked approves a card, because the
whole group receives it. The private file URL is dropped from what the model sees, so it is
never posted; only the bytes go. Caps: size (``agents_channel_file_out_mb``) and a daily count.
"""

from __future__ import annotations

import base64
import binascii
import html
import io
import re
import secrets
import unicodedata
import zipfile
from dataclasses import dataclass

import frappe
from frappe.utils import add_to_date, cint, now_datetime, today

from jarvis.agents import access, channels
from jarvis.chat import user_agents

DOCTYPE = "Jarvis Channel File"
FOLDER = "Telegram"
MB = 1024 * 1024

CONF_IN_MB = "agents_channel_file_in_mb"
CONF_OUT_MB = "agents_channel_file_out_mb"
CONF_IN_DAY = "agents_channel_files_in_per_day"
CONF_OUT_DAY = "agents_channel_files_out_per_day"
CONF_VOICE_DAY = "agents_channel_voice_per_day"
DEFAULTS = {CONF_IN_MB: 20, CONF_OUT_MB: 20, CONF_IN_DAY: 30, CONF_OUT_DAY: 30, CONF_VOICE_DAY: 30}
# Voice notes (Amendments 33): at most two minutes, and the transcript shown back is cut here.
VOICE = "voice"
VOICE_MAX_S = 120
HEARD_MAX = 200
VOICE_MIN_CHARS = 2
# The provider call must end before the plugin's own wait for the answer (40 s) does.
VOICE_STT_TIMEOUT_S = 25
# A provider call was made (so it counts against the day) although no usable text came back.
VOICE_SPENT_REASONS = ("empty_transcript", "stt_failed")
# How long a file sent in names itself on the next change card ("Source file: ...").
SOURCE_MIN = 30
NAME_MAX = 80
AUDIO = "audio"

_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
# What a person may send in: kind -> (extension, mime). Anything else is refused.
KINDS = {
	"jpg": ("jpg", "image/jpeg"),
	"png": ("png", "image/png"),
	"webp": ("webp", "image/webp"),
	"heic": ("heic", "image/heic"),
	"pdf": ("pdf", "application/pdf"),
	"xlsx": ("xlsx", _XLSX),
	"xls": ("xls", "application/vnd.ms-excel"),
	"csv": ("csv", "text/csv"),
	"docx": ("docx", _DOCX),
	"txt": ("txt", "text/plain"),
}
# Sent back as a photo (Telegram shows it inline); everything else as a document.
PHOTO_KINDS = frozenset({"jpg", "png", "webp"})
_HEIC_BRANDS = frozenset({b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1"})
_AUDIO_BRANDS = frozenset({b"M4A ", b"M4B ", b"M4P "})
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_TEXT_PROBE = 65536

# --- the words a person sees (plain, short; never a tool name) ------------------------------

ALLOWED_LINE = "I can read photos (JPG, PNG, WEBP), PDF, Excel (XLSX), CSV, Word (DOCX) and text files."
GUEST_IN = "Only people linked to Jarvis can send me files here."
TOO_BIG_IN = "That file is too big (limit {0} MB)."
BAD_TYPE = "I cannot read that kind of file. " + ALLOWED_LINE
# Kinds the gate knows but the readers cannot read yet: refused with what to do instead.
OLD_EXCEL = "I cannot read old Excel files (.xls). Save it as .xlsx and send it again."
HEIC_IN = "I cannot read HEIC photos sent as a file. Send it as a photo instead."
UNREADABLE = {"xls": ("old_excel", OLD_EXCEL), "heic": ("heic", HEIC_IN)}
VOICE_OFF = "I cannot listen to voice messages right now. Please type your message."
VOICE_EMPTY = "I could not make out that voice message. Please try again or type it."
VOICE_TOO_LONG = "That voice message is too long (limit {0} minutes). Please send a shorter one or type it."
DAY_CAP_VOICE = "You have sent me {0} voice messages today, which is the daily limit. Try again tomorrow."
HEARD = 'I heard: "{0}"'
EMPTY_IN = "That file is empty."
NOT_TAKEN = "I could not take that file right now. Try again in a minute."
DAY_CAP_IN = "You have sent me {0} files today, which is the daily limit. Try again tomorrow."
NEUTRAL_PROMPT = "The person sent this file."
# What the model reads for a voice note: their words, as text (same trust as typed text).
VOICE_NOTE = "The person sent a voice message. What they said: {0}"
TOO_BIG_OUT = "That file is too big to send here (limit {0} MB). Open it in Jarvis."
DAY_CAP_OUT = "I have sent you {0} files today, which is the daily limit. Open them in Jarvis."
GROUP_CARD = "{who}, send <b>{file}</b> to the group <b>{title}</b>? Everyone there will see it."
CARD_SENT = "Sent: {0}"
CARD_NOT_SENT = "Not sent."
CARD_FAILED = "The file could not be sent. Open it in Jarvis."
SOURCE_LINE = "Source file: {0}"

# What the model is told after an export on Telegram (it repeats the gist, never a link).
NOTE_SENT = "The file was sent to the person in this chat. Do not paste a link; just say it is sent."
NOTE_CARD = (
	"A card in this group asks the person to approve sending the file to everyone here. Do not say it "
	"was sent: tell them to press Approve on the card."
)
NOTE_NOT_SENT = "The file could not be sent here. Say exactly: '{0}'"
NOTE_BUSY = (
	"A card for an earlier file or change is still waiting in this group. Tell them to answer it "
	"first, then ask again."
)
NOTE_FAILED = (
	"The file was made but could not be sent to this chat. Say it could not be sent and to open it in Jarvis."
)


@dataclass(frozen=True)
class Place:
	"""Where a turn came from: ``kind`` private | group | request (an allowed request)."""

	kind: str
	account: str
	sender: str
	chat: str


# --- the channel adapter (Telegram today) ---------------------------------------------------


def _place(key: str) -> Place | None:
	"""The chat a Telegram key speaks for, or None for any other key (the web chat, a routine)."""
	from jarvis.agents import telegram_groups

	if parts := channels.sender_of_key(key):
		return Place("private", parts[0], parts[1], parts[1])
	if match := telegram_groups.PERSON_KEY_RE.fullmatch(key or ""):
		return Place("group", match.group(1), match.group(3), match.group(2))
	if match := telegram_groups.GRANT_KEY_RE.fullmatch(key or ""):
		return Place("request", match.group(1), "", match.group(2))
	return None


def _place_refusal(place: Place, user: str | None, key: str) -> str | None:
	"""None while ``user`` is the linked person this key speaks for now (fresh reads)."""
	if place.kind == "request" or not user:
		return GUEST_IN
	return channels.link_refusal(key, user)


# --- IN -------------------------------------------------------------------------------------


def take_in(signed_key: str, body: dict) -> dict:
	"""One file a person sent. ``body``: channel, account, sender_id, chat_id, file_name, size,
	content (base64; absent when the plugin did not send the bytes, e.g. over its own cap),
	caption, images ("1": hand the model the picture as an attachment, a group turn).
	``{ok: True, file_id, file_name, kind, note, images}`` or ``{ok: False, text}`` (the line the
	person sees)."""
	place = _place(signed_key) if isinstance(signed_key, str) else None
	raw_name = body.get("file_name") if isinstance(body.get("file_name"), str) else ""
	size = max(0, cint(body.get("size")))
	if place is None or not _body_matches(place, body):
		return {"ok": False, "text": NOT_TAKEN}
	row = _agent(place.account)
	user = channels.linked_user_fresh(place.account, place.sender) if place.kind != "request" else None
	log = _Audit(row, user, place, "in", raw_name, size)
	if not row:
		return log.refused("no_agent", NOT_TAKEN)
	if place.kind == "request" or not user or not access.may_use(row.name, user):
		return log.refused("guest" if place.kind != "request" else "request", GUEST_IN)
	if _place_refusal(place, user, signed_key):
		return log.refused("not_linked", GUEST_IN)
	cap = in_cap_bytes()
	if size > cap:
		return log.refused("too_big", TOO_BIG_IN.format(cap // MB))
	content = _decode(body.get("content"))
	if content is None:
		return log.refused("no_content", NOT_TAKEN)
	log.size = len(content)
	if not content:
		return log.refused("empty", EMPTY_IN)
	if len(content) > cap:
		return log.refused("too_big", TOO_BIG_IN.format(cap // MB))
	kind = sniff(content, raw_name)
	if kind == AUDIO:
		return _voice_in(log, place, user, row, content, raw_name)
	if kind is None:
		return log.refused("bad_type", BAD_TYPE)
	if kind in UNREADABLE:
		return log.refused(*UNREADABLE[kind])
	log.kind = kind
	name = clean_name(raw_name, kind)
	log.file_name = name
	_lock_person(place, user)
	if _count_today(user, row.name, "in") >= limit(CONF_IN_DAY):
		return log.refused("day_cap", DAY_CAP_IN.format(limit(CONF_IN_DAY)))
	try:
		fdoc = _store(user, name, content)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="jarvis.channel_files.store_failed", message=frappe.get_traceback())
		return log.refused("store_failed", NOT_TAKEN, status="failed")
	log.file, log.file_name = fdoc.name, fdoc.file_name
	log.write("allowed")
	note, images = turn_note(user, fdoc, kind, body.get("caption"), images=cint(body.get("images")) == 1)
	return {
		"ok": True,
		"file_id": fdoc.name,
		"file_name": fdoc.file_name,
		"kind": kind,
		"note": note,
		"images": images,
	}


def in_cap_bytes() -> int:
	"""The size cap for a file sent in: the site's setting, never above what this site accepts as
	one file (``max_file_size``, the web chat upload's own limit), and never above what fits the
	request as base64 (4/3 larger) under the site's request limit."""
	from frappe.utils.file_manager import get_max_file_size

	request = cint(frappe.conf.get("max_file_size")) or 25 * MB
	return max(0, min(limit(CONF_IN_MB) * MB, cint(get_max_file_size()), int(request * 0.72)))


def limit(key: str) -> int:
	"""A site config number; 0 is a real limit, only a missing key is the default."""
	value = frappe.conf.get(key)
	return DEFAULTS[key] if value is None or value == "" else max(0, cint(value))


def sniff(content: bytes, name: str = "") -> str | None:
	"""The kind of ``content`` from its own bytes (a ``KINDS`` key, ``AUDIO``, or None). The name's
	extension only picks between kinds the bytes cannot tell apart (text: CSV or plain; OLE: XLS)."""
	ext = _ext(name)
	head = content[:16]
	if head.startswith(b"\xff\xd8\xff"):
		return "jpg"
	if head.startswith(b"\x89PNG\r\n\x1a\n"):
		return "png"
	if head[:4] == b"RIFF" and content[8:12] == b"WEBP":
		return "webp"
	if head[:4] == b"RIFF" and content[8:12] == b"WAVE":
		return AUDIO
	if content[4:8] == b"ftyp":
		brand = content[8:12]
		if brand in _HEIC_BRANDS:
			return "heic"
		return AUDIO if brand in _AUDIO_BRANDS else None
	if head.startswith(b"%PDF-"):
		return "pdf"
	if head.startswith(b"PK\x03\x04"):
		return _zip_kind(content)
	if head.startswith(_OLE):
		return "xls" if ext == "xls" else None
	if head.startswith((b"OggS", b"ID3", b"fLaC")) or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
		return AUDIO
	if _is_text(content):
		if ext in ("csv", "tsv"):
			return "csv"
		return "txt" if ext in ("txt", "") else None
	return None


_INVISIBLE = re.compile(r"[\x00-\x1f\x7f­​-‏‪-‮⁠-⁩﻿]")
_UNSAFE = re.compile(r"[^\w .()+,-]")


def clean_name(raw, kind: str | None = None) -> str:
	"""A file name safe to store and to show: the last path part only (no traversal), no control,
	invisible or direction characters, only word characters and ``.()+,-`` and spaces, at most
	``NAME_MAX`` characters, and the extension of the sniffed ``kind`` (or its own short one)."""
	text = unicodedata.normalize("NFC", raw if isinstance(raw, str) else "")
	text = re.split(r"[\\/]", text)[-1]
	text = _INVISIBLE.sub("", text)
	text = _UNSAFE.sub("_", text)
	text = " ".join(text.split()).strip(" ._")
	stem, _dot, own = text.rpartition(".") if "." in text else (text, "", "")
	stem = stem.strip(" ._")[:NAME_MAX].strip(" ._") or "file"
	if kind in KINDS:
		ext = KINDS[kind][0]
	else:
		ext = own.lower() if re.fullmatch(r"[a-z0-9]{1,8}", own.lower() or "-") else ""
	return f"{stem}.{ext}" if ext else stem


def turn_note(user: str, fdoc, kind: str, caption, *, images: bool) -> tuple[str, list]:
	"""What the model reads with the file: the person's caption (or a neutral line), then the
	SAME attachment note a web chat upload gets (``_prepare_attachments``, read as the person),
	without the private file URL. ``images``: hand pictures and PDF pages over as attachments (a
	group turn the plugin starts); else a picture is named as shown in the message itself (the
	private chat's own turn already carries it)."""
	from jarvis._session import impersonate
	from jarvis.chat import turn_handler

	text = caption.strip() if isinstance(caption, str) and caption.strip() else NEUTRAL_PROMPT
	attachment = {"file_url": fdoc.file_url, "file_name": fdoc.file_name, "file_id": fdoc.name}
	if kind in PHOTO_KINDS and not images:
		with impersonate(user):
			note, _parts = turn_handler._prepare_attachments("", [attachment], False)
		note = note.replace(
			f"[Attached image `{turn_handler._safe_label_name(fdoc.file_name)}` couldn't be viewed (image input unavailable here).]",
			f"[Attached image `{turn_handler._safe_label_name(fdoc.file_name)}` is shown to you in this message.]",
		)
		return _without_url(text + note, fdoc), []
	with impersonate(user):
		note, parts = turn_handler._prepare_attachments("", [attachment], images)
	managed = turn_handler._to_managed_attachments(parts) if parts else []
	return _without_url(text + note, fdoc), managed


def source_line(user: str, agent: str) -> str:
	""" "Source file: <name>" (escaped) for a change card made soon after this person sent a file
	to this agent, else ""."""
	name = frappe.db.get_value(
		DOCTYPE,
		{
			"user": user,
			"agent": agent,
			"direction": "in",
			"status": "allowed",
			"kind": ["!=", VOICE],
			"creation": [">=", add_to_date(now_datetime(), minutes=-SOURCE_MIN)],
		},
		"file_name",
		order_by="creation desc",
	)
	return SOURCE_LINE.format(html.escape(name)) if name else ""


# --- voice notes in (Amendments 33) ---------------------------------------------------------


def voice_ready() -> bool:
	"""True while the site can turn speech into text (the web chat's own check: voice features on
	and a key resolvable). Never raises; the plugin's "you can understand voice" line follows it."""
	from jarvis.chat import voice

	try:
		return voice.stt_state() == voice.STT_OK
	except Exception:
		return False


def _voice_in(log: _Audit, place: Place, user: str, row, content: bytes, raw_name: str) -> dict:
	"""A linked person's voice note or audio file: transcribe it from memory and drop it (no File,
	no stored audio, no transcript in the audit row). ``{ok, voice, transcript, note, heard}``, or
	``{ok: False, text}``. Caps: two minutes (read from the container when cheap, else by size) and
	``agents_channel_voice_per_day`` provider calls per person and agent."""
	from jarvis.chat import voice

	log.kind, log.file_name = VOICE, ""  # the sender's file name is not kept for a voice note
	log.duration = audio_seconds(content) or 0
	if not voice_ready():
		_voice_log("stt_off", row)
		return log.refused("stt_off", VOICE_OFF)
	if not _voice_fits(content, log.duration):
		return log.refused("too_long", VOICE_TOO_LONG.format(VOICE_MAX_S // 60))
	_lock_person(place, user)
	if _voice_count_today(user, row.name) >= limit(CONF_VOICE_DAY):
		return log.refused("day_cap", DAY_CAP_VOICE.format(limit(CONF_VOICE_DAY)))
	cfg = voice.stt_config()
	fmt = audio_format(content)
	try:
		if not cfg or not fmt:
			raise ValueError("no_config")
		text = voice._openrouter_transcribe(
			content, fmt, cfg["model"], cfg["api_key"], read_timeout=VOICE_STT_TIMEOUT_S
		)
	except Exception as exc:
		# The provider's own words stay out of the person's reply and of the response's messages.
		frappe.local.message_log = []
		_voice_log("stt_failed", row, type(exc).__name__)
		return log.refused("stt_failed", VOICE_OFF, status="failed")
	transcript = clean_transcript(text)
	if sum(ch.isalnum() for ch in transcript) < VOICE_MIN_CHARS:
		return log.refused("empty_transcript", VOICE_EMPTY)
	log.write("allowed")
	_say_heard(row, place, transcript)
	return {
		"ok": True,
		"voice": True,
		"kind": VOICE,
		"transcript": transcript,
		"note": VOICE_NOTE.format(transcript),
	}


def audio_format(content: bytes) -> str | None:
	"""The provider's audio format name for ``content`` (from its bytes), or None."""
	head = content[:16]
	if head.startswith(b"OggS"):
		return "ogg"
	if head[:4] == b"RIFF" and content[8:12] == b"WAVE":
		return "wav"
	if head.startswith(b"fLaC"):
		return "flac"
	if content[4:8] == b"ftyp":
		return "m4a"
	if head.startswith(b"ID3") or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
		return "mp3"
	return None


def audio_seconds(content: bytes) -> int:
	"""The length in whole seconds, read from the container when that is cheap (Ogg Opus and
	Vorbis: the last page's position; WAV: the header; M4A: the movie header), else 0 (unknown:
	MP3, FLAC). The sender controls these fields, so ``_voice_fits`` also bounds the bytes."""
	try:
		fmt = audio_format(content)
		seconds = {"ogg": _ogg_seconds, "wav": _wav_seconds, "m4a": _m4a_seconds}.get(fmt or "")
		return max(0, int(seconds(content) + 0.999)) if seconds else 0
	except Exception:
		return 0


def _ogg_seconds(content: bytes) -> float:
	head = content[:512]
	if b"OpusHead" in head:
		at = head.index(b"OpusHead")
		rate, skip = 48000, int.from_bytes(head[at + 10 : at + 12], "little")
	elif b"\x01vorbis" in head:
		at = head.index(b"\x01vorbis")
		rate, skip = int.from_bytes(head[at + 12 : at + 16], "little"), 0
	else:
		return 0
	tail = content[-65536:]
	page = tail.rfind(b"OggS")
	if page < 0 or rate <= 0:
		return 0
	granule = int.from_bytes(tail[page + 6 : page + 14], "little", signed=True)
	return max(0, granule - skip) / rate if granule > 0 else 0


def _wav_seconds(content: bytes) -> float:
	pos, byte_rate = 12, 0
	while pos + 8 <= len(content):
		chunk, size = content[pos : pos + 4], int.from_bytes(content[pos + 4 : pos + 8], "little")
		if chunk == b"fmt ":
			byte_rate = int.from_bytes(content[pos + 16 : pos + 20], "little")
		elif chunk == b"data":
			return min(size, len(content) - pos - 8) / byte_rate if byte_rate else 0
		pos += 8 + size + (size & 1)
	return 0


def _m4a_seconds(content: bytes) -> float:
	def boxes(start: int, end: int):
		pos = start
		while pos + 8 <= end:
			size, kind = int.from_bytes(content[pos : pos + 4], "big"), content[pos + 4 : pos + 8]
			if size < 8 or pos + size > end:
				return
			yield kind, pos + 8, pos + size
			pos += size

	for kind, start, end in boxes(0, len(content)):
		if kind != b"moov":
			continue
		for inner, istart, _iend in boxes(start, end):
			if inner == b"mvhd":
				version = content[istart]
				if version == 1:
					scale = int.from_bytes(content[istart + 20 : istart + 24], "big")
					length = int.from_bytes(content[istart + 24 : istart + 32], "big")
				else:
					scale = int.from_bytes(content[istart + 12 : istart + 16], "big")
					length = int.from_bytes(content[istart + 16 : istart + 20], "big")
				return length / scale if scale else 0
	return 0


def _voice_fits(content: bytes, seconds: int) -> bool:
	"""At most two minutes. A known length is checked as given AND against the bytes it can hold
	(the web chat's bitrate ceiling); an unknown length is charged at the full two minutes, so a
	file with no readable length still has to be small enough to be two minutes at most."""
	from jarvis.chat import voice

	if seconds > VOICE_MAX_S:
		return False
	claimed = seconds or VOICE_MAX_S
	room = claimed * (voice._MAX_AUDIO_BITRATE_BPS // 8) + voice._AUDIO_SIZE_HEADROOM_BYTES
	return len(content) <= room


def _voice_count_today(user: str, agent: str) -> int:
	"""Provider calls this person made today: every transcript taken, and every call that came back
	empty or failed (those cost too). A note refused before the call is not counted."""
	base = {"user": user, "agent": agent, "direction": "in", "kind": VOICE, "creation": [">=", today()]}
	return frappe.db.count(DOCTYPE, {**base, "status": "allowed"}) + frappe.db.count(
		DOCTYPE, {**base, "status": ["!=", "allowed"], "reason": ["in", list(VOICE_SPENT_REASONS)]}
	)


def clean_transcript(text) -> str:
	"""The transcript as one plain line: no control, invisible or direction characters, spaces
	collapsed. Not cut here (the model gets all of it); ``heard_line`` cuts the shown part."""
	return " ".join(_INVISIBLE.sub(" ", text if isinstance(text, str) else "").split())


def heard_line(transcript: str) -> str:
	"""``I heard: "<transcript>"``, the transcript cut at ``HEARD_MAX`` characters (an ellipsis marks
	a cut). Plain text; the sender (``telegram_files.say``) escapes it for Telegram."""
	shown = transcript if len(transcript) <= HEARD_MAX else transcript[: HEARD_MAX - 3].rstrip() + "..."
	return HEARD.format(shown)


def _say_heard(row, place: Place, transcript: str) -> None:
	"""Show the person what was understood, before the answer (sent by the site, not the model)."""
	from jarvis.agents import telegram_files

	try:
		telegram_files.say(row.name, place.chat, heard_line(transcript))
	except Exception:
		_voice_log("heard_not_sent", row)


def _voice_log(reason: str, row, detail: str = "") -> None:
	"""One log line with a reason code; never the audio, the transcript or the provider's words."""
	frappe.logger("jarvis.channel_voice").warning(
		"voice_in reason=%s agent=%s%s",
		reason,
		(row or {}).get("name") or "-",
		f" error={detail}" if detail else "",
	)


# --- OUT ------------------------------------------------------------------------------------


def after_tool(session_key, user: str, tool: str, result):
	"""After an export tool on a Telegram key: deliver its file to the chat (or park the group
	card) and tell the model what happened, without the private URL. Any other key or tool:
	``result`` untouched (the web chat keeps its download link). Never raises."""
	name = user_agents.normalize_tool(tool)
	if name not in user_agents.EXPORT_TOOLS or not isinstance(session_key, str):
		return result
	place = _place(session_key)
	if place is None or not isinstance(result, dict) or not result.get("ok"):
		return result
	data = result.get("data")
	if not isinstance(data, dict) or not isinstance(data.get("name"), str):
		return result
	shown = {k: v for k, v in data.items() if k != "file_url"}
	try:
		shown.update(send_out(place, session_key, user, data["name"], tool=name, title=data.get("title")))
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="jarvis.channel_files.send_failed", message=frappe.get_traceback())
		shown.update({"sent_to_chat": False, "note": NOTE_FAILED})
	return {**result, "data": shown}


def send_out(place: Place, key: str, user: str, file_id: str, *, tool: str, title=None) -> dict:
	"""Send File ``file_id`` to ``place``'s chat as ``user`` (who must be allowed to read it).
	Returns ``{sent_to_chat, note}`` for the model."""
	from jarvis.agents import telegram_files

	row = _agent(place.account)
	fdoc = frappe.db.get_value(
		"File", file_id, ["name", "file_name", "file_size", "file_url", "is_folder"], as_dict=True
	)
	# The name and size are recorded only once the person may read the file.
	log = _Audit(row, user, place, "out", "", 0)
	log.tool = tool
	log.file = file_id
	if not row or not fdoc or cint(fdoc.is_folder):
		log.refused("no_file", NOT_TAKEN)
		return {"sent_to_chat": False, "note": NOTE_FAILED}
	if _place_refusal(place, user, key) or not frappe.has_permission("File", "read", doc=file_id, user=user):
		log.refused("not_allowed", GUEST_IN)
		return {"sent_to_chat": False, "note": NOTE_NOT_SENT.format(GUEST_IN)}
	log.file_name, log.size = clean_name(fdoc.file_name), cint(fdoc.file_size)
	cap = limit(CONF_OUT_MB) * MB
	if cint(fdoc.file_size) > cap:
		text = TOO_BIG_OUT.format(cap // MB)
		telegram_files.say(row.name, place.chat, text)
		log.refused("too_big", text)
		return {"sent_to_chat": False, "note": NOTE_NOT_SENT.format(text)}
	_lock_person(place, user)
	if _count_today(user, row.name, "out") >= limit(CONF_OUT_DAY):
		text = DAY_CAP_OUT.format(limit(CONF_OUT_DAY))
		log.refused("day_cap", text)
		return {"sent_to_chat": False, "note": NOTE_NOT_SENT.format(text)}
	content = _bytes(fdoc)
	if len(content) > cap:
		text = TOO_BIG_OUT.format(cap // MB)
		telegram_files.say(row.name, place.chat, text)
		log.refused("too_big", text)
		return {"sent_to_chat": False, "note": NOTE_NOT_SENT.format(text)}
	kind = sniff(content, fdoc.file_name)
	name = clean_name(fdoc.file_name, kind if kind in KINDS else None)
	log.file_name, log.size, log.kind = name, len(content), kind or ""
	if place.kind == "group":
		parked = _park_card(row, place, user, file_id, name, tool)
		if parked != "sent":
			log.refused(f"card_{parked}", NOT_TAKEN, status="failed")
			return {"sent_to_chat": False, "note": NOTE_BUSY if parked == "busy" else NOTE_FAILED}
		log.write("carded")
		return {"sent_to_chat": False, "waiting_for_approval": True, "note": NOTE_CARD}
	caption = _caption(title, name)
	if not telegram_files.send(row.name, place.chat, content, name, kind, caption):
		log.refused("send_failed", NOT_TAKEN, status="failed")
		return {"sent_to_chat": False, "note": NOTE_FAILED}
	log.write("allowed")
	return {"sent_to_chat": True, "note": NOTE_SENT}


def decide_card(card, user: str, approve: bool) -> dict:
	"""A press on a send-a-file card in a group, already checked by ``telegram_decide.decide``
	(the right person, the right message, still pending, the agent and the link fine now). The
	file goes only to the card's own chat. Returns the plugin answer."""
	from jarvis.agents import telegram_cards, telegram_files

	place = Place("group", card.account, card.sender_id, card.chat_id)
	row = _agent(card.account)
	fdoc = frappe.db.get_value("File", card.file, ["name", "file_name", "file_size"], as_dict=True)
	log = _Audit(row, user, place, "out", "", 0)
	log.file, log.tool = card.file, card.tool
	if not approve:
		telegram_cards._set(card.name, status="Rejected", receipt="rejected")
		log.refused("rejected", CARD_NOT_SENT)
		return _card_done(card, CARD_NOT_SENT)
	if not row or not fdoc or not frappe.has_permission("File", "read", doc=card.file, user=user):
		telegram_cards._set(card.name, status="Failed", receipt="not_allowed")
		log.refused("not_allowed", CARD_FAILED)
		return _card_done(card, CARD_FAILED)
	content = _bytes(fdoc)
	cap = limit(CONF_OUT_MB) * MB
	kind = sniff(content, fdoc.file_name)
	name = clean_name(fdoc.file_name, kind if kind in KINDS else None)
	log.file_name, log.size, log.kind = name, len(content), kind or ""
	if len(content) > cap or not telegram_files.send(
		card.agent, card.chat_id, content, name, kind, _caption(None, name)
	):
		telegram_cards._set(card.name, status="Failed", receipt="send_failed")
		log.refused("send_failed", CARD_FAILED, status="failed")
		return _card_done(card, CARD_FAILED)
	text = CARD_SENT.format(name)
	telegram_cards._set(card.name, status="Approved", receipt=text)
	log.write("allowed")
	return _card_done(card, text)


# --- internals ------------------------------------------------------------------------------


class _Audit:
	"""One ``Jarvis Channel File`` row per file, written once (allowed, carded, refused or failed)."""

	def __init__(self, row, user, place: Place, direction: str, name: str, size: int):
		self.row, self.user, self.place, self.direction = row, user, place, direction
		self.file_name = clean_name(name) if name else ""
		self.size, self.kind, self.file, self.tool, self.duration = size, "", "", "", 0

	def refused(self, reason: str, text: str, *, status: str = "refused") -> dict:
		self.write(status, reason)
		return {"ok": False, "text": text}

	def write(self, status: str, reason: str = "") -> None:
		try:
			doc = frappe.new_doc(DOCTYPE)
			doc.update(
				{
					"user": self.user or None,
					"sender_id": self.place.sender,
					"agent": (self.row or {}).get("name") or self.place.account,
					"channel": channels.CHANNEL,
					"chat_kind": "private" if self.place.kind == "private" else "group",
					"direction": self.direction,
					"status": status,
					"reason": reason,
					"file_name": self.file_name[:140],
					"size": self.size,
					"duration_s": self.duration,
					"kind": self.kind,
					"file": self.file,
					"tool": self.tool,
				}
			)
			# system context: a server-written audit row; the signed plugin call has no user.
			# The request's own commit keeps it (a POST commits at its end).
			doc.insert(ignore_permissions=True)
		except Exception:
			frappe.log_error(title="jarvis.channel_files.audit_failed", message=frappe.get_traceback())


def _body_matches(place: Place, body: dict) -> bool:
	"""The body's own ids must be the signed key's (a sender can never speak for another)."""
	if body.get("channel") not in (None, "", channels.CHANNEL):
		return False
	if place.kind == "request":
		return body.get("account") == place.account
	if body.get("account") != place.account or str(body.get("sender_id") or "") != place.sender:
		return False
	return place.kind == "private" or str(body.get("chat_id") or "") == place.chat


def _agent(account: str):
	if not isinstance(account, str) or not user_agents.ID_RE.fullmatch(account):
		return None
	return frappe.db.get_value(
		user_agents.DOCTYPE,
		{"agent_id": account},
		["name", "owner", "enabled", "telegram_enabled", user_agents.ADDON_FILES],
		as_dict=True,
	)


def _decode(value) -> bytes | None:
	if not isinstance(value, str):
		return None
	try:
		return base64.b64decode(value, validate=True)
	except (binascii.Error, ValueError):
		return None


def _ext(name) -> str:
	name = name if isinstance(name, str) else ""
	return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def _zip_kind(content: bytes) -> str | None:
	try:
		with zipfile.ZipFile(io.BytesIO(content)) as zf:
			names = set(zf.namelist())
	except (zipfile.BadZipFile, ValueError, OSError):
		return None
	if "[Content_Types].xml" not in names:
		return None
	if "xl/workbook.xml" in names:
		return "xlsx"
	if "word/document.xml" in names:
		return "docx"
	return None


def _is_text(content: bytes) -> bool:
	probe = content[:_TEXT_PROBE]
	if b"\x00" in probe:
		return False
	try:
		probe.decode("utf-8")
	except UnicodeDecodeError as exc:
		# A multi-byte character cut by the probe's end is still text.
		return len(content) > _TEXT_PROBE and exc.start >= len(probe) - 4
	return True


def _store(user: str, name: str, content: bytes):
	"""A private, unattached File of ``user`` in ``Home/Telegram`` (created once)."""
	from frappe.utils.file_manager import save_file

	from jarvis._session import impersonate

	folder = f"Home/{FOLDER}"
	if not frappe.db.exists("File", {"name": folder, "is_folder": 1}):
		doc = frappe.new_doc("File")
		doc.update({"file_name": FOLDER, "is_folder": 1, "folder": "Home"})
		# system context: a shared folder like Home/Attachments; its files stay private per owner.
		doc.insert(ignore_permissions=True)
	with impersonate(user):
		fdoc = save_file(fname=name, content=content, dt=None, dn=None, folder=folder, is_private=1)
	return fdoc


def _without_url(note: str, fdoc) -> str:
	"""The note with the private file URL taken out (the file id stays: the tools take it)."""
	return note.replace(fdoc.file_url, "") if fdoc.file_url else note


def _lock_person(place: Place, user: str) -> None:
	"""Serialise one person's files on one bot (the daily count below is then exact)."""
	frappe.db.get_value(
		channels.LINK,
		{"channel": channels.CHANNEL, "account": place.account, "sender_id": place.sender, "user": user},
		"name",
		for_update=True,
	)


def _count_today(user: str, agent: str, direction: str) -> int:
	"""Files this person moved this way today. A group file out counts once: its card
	(``carded``); the send after the approve is not counted again."""
	base = {"user": user, "agent": agent, "direction": direction, "creation": [">=", today()]}
	if direction == "in":
		# A voice note has its own daily count; it never eats the file allowance.
		return frappe.db.count(DOCTYPE, {**base, "status": "allowed", "kind": ["!=", VOICE]})
	return frappe.db.count(DOCTYPE, {**base, "status": "carded"}) + frappe.db.count(
		DOCTYPE, {**base, "status": "allowed", "chat_kind": "private"}
	)


def _bytes(fdoc) -> bytes:
	from jarvis import compat

	return compat.file_bytes(frappe.get_cached_doc("File", fdoc.name))


def _caption(title, name: str) -> str:
	"""The short caption under a file: the record's title from the tool, else the file name;
	invisible characters dropped, one line, escaped for Telegram HTML."""
	shown = title if isinstance(title, str) and title.strip() else name
	return html.escape(" ".join(_INVISIBLE.sub("", shown).split())[:200])


def _park_card(row, place: Place, user: str, file_id: str, name: str, tool: str) -> str:
	"""The group's send-a-file card: only the person who asked may press it (Amendments 29)."""
	from jarvis.agents import telegram_cards, telegram_groups

	card = telegram_cards._reserve(row.name, place.account, place.sender, user, tool, place.chat)
	if not card:
		return "busy"
	token = secrets.token_urlsafe(16)
	telegram_cards._set(card, file=file_id, token_hash=telegram_cards.token_hash(token))
	who = telegram_groups.ping(
		row.name,
		place.chat,
		place.sender,
		telegram_groups.telegram_name(row.name, place.chat, place.sender, user),
	)
	title = (
		frappe.db.get_value(telegram_groups.GROUP, {"account": place.account, "chat_id": place.chat}, "title")
		or "this group"
	)
	text = (
		GROUP_CARD.format(who=who, file=html.escape(name), title=html.escape(title))
		+ f"\n\nApprove within {telegram_cards.TTL_MIN} minutes."
	)
	message_id = telegram_cards.send_card(row.name, place.chat, text, token)
	if not message_id:
		telegram_cards._set(card, status="Not sent")
		return "not_sent"
	telegram_cards._set(card, status="Pending", message_id=str(message_id))
	return "sent"


def _card_done(card, text: str) -> dict:
	from jarvis.agents import telegram_cards

	if card.message_id and telegram_cards.edit_message(card.agent, card.chat_id, card.message_id, text):
		return {"ok": True, "action": "done", "text": text}
	return {"ok": True, "action": "edit", "text": text}
