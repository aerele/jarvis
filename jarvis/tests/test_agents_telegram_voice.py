"""Voice notes in on Telegram (Amendments 33 of docs/agents-framework-contract.md).

Every actor (linked private, linked group, guest, allowed request) and every refusal: speech
to text off, provider error, too long, too big, daily cap, empty transcript. No speech-to-text
call is made (the provider function is a fake), no message leaves (the Bot API is a fake), and
no File row is made. The code under test commits, so rows are wiped at the end."""

from __future__ import annotations

import struct
from unittest.mock import patch

import frappe

from jarvis.agents import channel_files as cf
from jarvis.agents import telegram_groups as tg
from jarvis.chat import voice
from jarvis.tests._user_agent_helpers import OWNER
from jarvis.tests.test_agents_telegram_approve import SENDER
from jarvis.tests.test_agents_telegram_files import FilesCase, _jpg
from jarvis.tests.test_agents_telegram_groups import CHAT, GUEST


def _ogg(seconds: int = 5, extra: int = 2000) -> bytes:
	"""A tiny Ogg Opus stream: an OpusHead page, then a last page whose position says ``seconds``."""
	head = b"OggS\x00\x02" + b"\x00" * 8 + b"\x00" * 12 + b"OpusHead\x01\x02" + struct.pack("<H", 312)
	last = b"OggS\x00\x04" + struct.pack("<q", seconds * 48000 + 312) + b"\x00" * 12
	return head + b"\x00" * extra + last + b"\x00" * 40


def _wav(seconds: int = 3) -> bytes:
	rate = 16000 * 2
	return (
		b"RIFF"
		+ struct.pack("<I", 36 + rate * seconds)
		+ b"WAVEfmt "
		+ struct.pack("<IHHIIHH", 16, 1, 1, 16000, rate, 2, 16)
		+ b"data"
		+ struct.pack("<I", rate * seconds)
		+ b"\x00" * (rate * seconds)
	)


def _m4a(seconds: int = 7) -> bytes:
	mvhd = b"\x00\x00\x00\x00" + b"\x00" * 8 + struct.pack(">II", 1000, seconds * 1000) + b"\x00" * 80
	moov = struct.pack(">I", 8 + 8 + len(mvhd)) + b"moov" + struct.pack(">I", 8 + len(mvhd)) + b"mvhd" + mvhd
	return b"\x00\x00\x00\x14ftypM4A \x00\x00\x00\x00M4A " + moov


class VoiceCase(FilesCase):
	def setUp(self):
		super().setUp()
		self.heard: list[str] = []
		self.stt_calls: list[tuple] = []
		self.transcript = "please create a sales order for Acme"
		self._start(patch("jarvis.chat.voice.stt_state", return_value=voice.STT_OK))
		# The real check, on the fake state (the files base case pins it off).
		self._start(
			patch(
				"jarvis.agents.channel_files.voice_ready",
				side_effect=lambda: voice.stt_state() == voice.STT_OK,
			)
		)
		self._start(patch("jarvis.chat.voice.stt_config", return_value={"api_key": "k", "model": "m"}))
		self._start(patch("jarvis.chat.voice._openrouter_transcribe", side_effect=self._stt))
		self._start(patch("jarvis.agents.telegram_files.say", side_effect=self._say))

	def _stt(self, content, fmt, model, key, read_timeout=None):
		self.stt_calls.append((len(content), fmt, read_timeout))
		if isinstance(self.transcript, Exception):
			raise self.transcript
		return self.transcript

	def _say(self, agent, chat, text):
		self.heard.append(text)
		return True

	def voice_in(self, data=None, name="voice.ogg", **over):
		return self.file_in(data if data is not None else _ogg(), name=name, caption="", **over)

	def files_made(self):
		return frappe.db.count("File", {"owner": OWNER, "folder": "Home/Telegram"})


class TestVoicePrivate(VoiceCase):
	def test_a_linked_person_is_understood(self):
		before = self.files_made()
		out = self.voice_in()
		self.assertTrue(out["ok"], out)
		self.assertEqual((out["voice"], out["kind"], out["transcript"]), (True, "voice", self.transcript))
		self.assertIn(self.transcript, out["note"])
		self.assertNotIn("file_id", out)
		self.assertEqual(self.heard, [f'I heard: "{self.transcript}"'])
		self.assertEqual(self.stt_calls, [(len(_ogg()), "ogg", cf.VOICE_STT_TIMEOUT_S)])
		self.assertEqual(self.files_made(), before)

	def test_the_audit_row_has_no_content_and_no_transcript(self):
		self.voice_in()
		row = self.audit()[0]
		self.assertEqual(
			(
				row.user,
				row.direction,
				row.status,
				row.kind,
				row.chat_kind,
				row.duration_s,
				row.file,
				row.file_name,
			),
			(OWNER, "in", "allowed", "voice", "private", 5, "", ""),
		)
		self.assertEqual(row.size, len(_ogg()))
		for value in row.values():
			self.assertNotIn(self.transcript, str(value))

	def test_mp3_m4a_and_wav_are_taken_and_durations_read(self):
		for data, name, fmt, secs in (
			(_wav(3), "a.wav", "wav", 3),
			(_m4a(7), "a.m4a", "m4a", 7),
			(b"ID3\x04" + b"\x00" * 600, "a.mp3", "mp3", 0),
		):
			out = self.voice_in(data, name=name)
			self.assertTrue(out["ok"], (name, out))
			self.assertEqual(self.stt_calls[-1][1], fmt)
			self.assertEqual(self.audit()[-1].duration_s, secs)

	def test_the_heard_line_is_one_short_plain_line(self):
		self.transcript = "a‮b\nc\x00d " + "x" * 400
		out = self.voice_in()
		line = self.heard[0]
		self.assertTrue(line.startswith('I heard: "a b c d x'))
		self.assertTrue(line.endswith('..."'))
		self.assertLessEqual(len(line), len('I heard: ""') + cf.HEARD_MAX)
		self.assertNotRegex(line, r"[\n\x00‮]")
		self.assertNotIn("\n", out["transcript"])

	def test_markup_in_the_transcript_is_escaped_by_the_sender(self):
		self.transcript = "<b>pay</b> & go"
		self.voice_in()
		self.assertEqual(self.heard, ['I heard: "<b>pay</b> & go"'])  # raw here; say() escapes for Telegram
		from jarvis.agents import telegram_layouts

		self.assertEqual(
			telegram_layouts.text(self.heard[0]).html, 'I heard: "&lt;b&gt;pay&lt;/b&gt; &amp; go"'
		)

	def test_empty_or_too_short_transcript(self):
		for text in ("", "   ", "<<NO_SPEECH>>".replace("<<NO_SPEECH>>", ""), ".", "a"):
			self.transcript = text
			self.assertEqual(self.voice_in(), {"ok": False, "text": cf.VOICE_EMPTY})
		self.assertEqual(self.heard, [])
		self.assertEqual({r.reason for r in self.audit()}, {"empty_transcript"})

	def test_stt_not_ready(self):
		for state in ("unconfigured", "off", "error"):
			with patch("jarvis.chat.voice.stt_state", return_value=state):
				self.assertEqual(self.voice_in(), {"ok": False, "text": cf.VOICE_OFF})
		self.assertFalse(self.stt_calls)
		self.assertEqual({r.reason for r in self.audit()}, {"stt_off"})

	def test_provider_error_is_one_plain_line_and_no_leak(self):
		self.transcript = frappe.ValidationError("OpenRouter rejected sk-secret-123 for Acme")
		out = self.voice_in()
		self.assertEqual(out, {"ok": False, "text": cf.VOICE_OFF})
		self.assertEqual(self.audit()[0].status, "failed")
		self.assertEqual(self.audit()[0].reason, "stt_failed")
		self.assertFalse(frappe.local.message_log)
		self.assertEqual(self.heard, [])

	def test_too_long_by_the_container(self):
		self.assertEqual(self.voice_in(_ogg(121)), {"ok": False, "text": cf.VOICE_TOO_LONG.format(2)})
		self.assertTrue(self.voice_in(_ogg(120))["ok"])
		self.assertEqual(self.audit()[0].reason, "too_long")

	def test_too_long_by_size_when_the_length_is_unknown_or_forged(self):
		unknown = b"ID3\x04" + b"\x00" * (3 * cf.MB)
		self.assertEqual(self.voice_in(unknown, name="a.mp3")["text"], cf.VOICE_TOO_LONG.format(2))
		forged = _ogg(5, extra=3 * cf.MB)  # says 5 seconds, carries 3 MB
		self.assertEqual(self.voice_in(forged)["text"], cf.VOICE_TOO_LONG.format(2))
		self.assertFalse(self.stt_calls)

	def test_too_big_by_the_file_cap(self):
		with patch.dict(frappe.conf, {cf.CONF_IN_MB: 1}):
			out = self.voice_in(_ogg(5, extra=2 * cf.MB))
		self.assertEqual(out, {"ok": False, "text": cf.TOO_BIG_IN.format(1)})
		self.assertFalse(self.stt_calls)

	def test_daily_cap_counts_every_provider_call_and_has_its_own_key(self):
		with patch.dict(frappe.conf, {cf.CONF_VOICE_DAY: 3}):
			self.assertTrue(self.voice_in()["ok"])
			self.transcript = ""
			self.assertEqual(self.voice_in()["text"], cf.VOICE_EMPTY)
			self.transcript = RuntimeError("boom")
			self.assertEqual(self.voice_in()["text"], cf.VOICE_OFF)
			out = self.voice_in()
		self.assertEqual(out, {"ok": False, "text": cf.DAY_CAP_VOICE.format(3)})
		self.assertEqual(len(self.stt_calls), 3)

	def test_a_refusal_before_the_call_does_not_use_the_day(self):
		with patch.dict(frappe.conf, {cf.CONF_VOICE_DAY: 1}):
			self.voice_in(_ogg(500))
			self.assertTrue(self.voice_in()["ok"])

	def test_voice_and_files_do_not_share_a_day_or_a_source_line(self):
		with patch.dict(frappe.conf, {cf.CONF_IN_DAY: 1}):
			self.assertTrue(self.voice_in()["ok"])
			self.assertTrue(self.file_in(_jpg())["ok"])
		with patch.dict(frappe.conf, {cf.CONF_VOICE_DAY: 1}):
			self.assertEqual(self.voice_in()["text"], cf.DAY_CAP_VOICE.format(1))
		self.assertIn("invoice", cf.source_line(OWNER, self.agent.name))

	def test_an_unlinked_sender_gets_the_guest_line_and_no_call(self):
		from jarvis.agents import channels

		frappe.db.delete(channels.LINK)
		self._clear_cache()
		self.assertEqual(self.voice_in(), {"ok": False, "text": cf.GUEST_IN})
		self.assertFalse(self.stt_calls)

	def test_session_says_whether_voice_is_ready(self):
		from jarvis.agents import channels

		frappe.set_user("Guest")
		try:
			on = channels.channel_session(self.key, "telegram", self.account, SENDER)
			with patch("jarvis.chat.voice.stt_state", return_value="unconfigured"):
				off = channels.channel_session(self.key, "telegram", self.account, SENDER)
		finally:
			frappe.set_user("Administrator")
		self.assertEqual((on["voice"], off["voice"]), (True, False))


class TestVoiceGroups(VoiceCase):
	def body(self, sender, text="<media:audio>", **over):
		return {
			"channel": "telegram",
			"account": self.account,
			"chat_id": CHAT,
			"sender_id": sender,
			"message_id": 11,
			"text": text,
			**over,
		}

	def run_group(self, sender=SENDER, **over):
		frappe.set_user("Guest")
		try:
			return tg.handle_message(self.native(), self.body(sender, **over))
		finally:
			frappe.set_user("Administrator")

	def test_a_linked_persons_own_turn_is_understood(self):
		key = self.in_group()
		run = self.run_group(files=1)
		self.assertEqual((run["action"], run["voice"]), ("run", True))
		out = self.voice_in(key=key)
		self.assertTrue(out["ok"], out)
		self.assertEqual(out["transcript"], self.transcript)
		self.assertEqual(self.audit()[0].chat_kind, "group")

	def test_a_run_says_voice_is_off_when_stt_is_not_ready(self):
		self.in_group()
		with patch("jarvis.chat.voice.stt_state", return_value="unconfigured"):
			self.assertFalse(self.run_group()["voice"])

	def test_a_guest_voice_note_gets_the_guest_line_and_no_turn(self):
		self.in_group()
		self.assertEqual(self.run_group(GUEST, files=1), {"action": "reply", "text": cf.GUEST_IN})
		self.assertFalse(frappe.get_all(tg.ASK))

	def test_a_guest_key_and_an_allowed_request_cannot_send_voice(self):
		self.in_group()
		out = self.voice_in(key=tg.person_key(self.account, CHAT, GUEST), sender_id=GUEST)
		self.assertEqual(out, {"ok": False, "text": cf.GUEST_IN})
		out = self.voice_in(key=tg.grant_key(self.account, CHAT, "abcdefghij"))
		self.assertEqual(out, {"ok": False, "text": cf.GUEST_IN})
		self.assertFalse(self.stt_calls)
		self.assertEqual([r.reason for r in self.audit()], ["guest", "request"])
