"""Files in and out on Telegram (Amendments 31 of docs/agents-framework-contract.md).

Every actor (a linked person in a private chat, a linked person's own turn in a group, a guest,
an allowed request, a routine or the web chat) times both ways (in, out); every refusal; the
caps; the group's card for a file out; content sniffing and name cleaning; and that the web
chat's own export keeps its link. No model is called and no message leaves: the Bot API is a
fake. The code under test commits, so rows are wiped at the end."""

from __future__ import annotations

import base64
import io
import zipfile
from unittest.mock import patch

import frappe

from jarvis import api
from jarvis.agents import channel_files as cf
from jarvis.agents import channels, telegram_card_text, telegram_cards, telegram_decide, telegram_files
from jarvis.agents import telegram_groups as tg
from jarvis.chat import user_agents
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_telegram_approve import SENDER, _resp
from jarvis.tests.test_agents_telegram_groups import CHAT, GUEST, GroupCase
from jarvis.tools import _agent_run_ctx


def _jpg() -> bytes:
	from PIL import Image

	buf = io.BytesIO()
	Image.new("RGB", (8, 8), (200, 10, 10)).save(buf, "JPEG")
	return buf.getvalue()


def _zip(members: dict) -> bytes:
	buf = io.BytesIO()
	with zipfile.ZipFile(buf, "w") as zf:
		for name, data in members.items():
			zf.writestr(name, data)
	return buf.getvalue()


def _xlsx() -> bytes:
	from openpyxl import Workbook

	wb = Workbook()
	wb.active.append(["Item", "Qty"])
	wb.active.append(["Bolt", 3])
	buf = io.BytesIO()
	wb.save(buf)
	return buf.getvalue()


def _pdf() -> bytes:
	from pypdf import PdfWriter

	writer = PdfWriter()
	writer.add_blank_page(width=72, height=72)
	buf = io.BytesIO()
	writer.write(buf)
	return buf.getvalue()


PDF = _pdf()
DOCX = _zip({"[Content_Types].xml": "<x/>", "word/document.xml": "<w/>"})
EXE = b"MZ\x90\x00\x03\x00\x00\x00" + b"\x00" * 64
OGG = b"OggS\x00\x02" + b"\x00" * 64
HEIC = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 32
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64


class FilesCase(GroupCase):
	def setUp(self):
		super().setUp()
		self.addCleanup(self._wipe_files)
		frappe.db.set_value(DOCTYPE, self.agent.name, user_agents.ADDON_FILES, 1, update_modified=False)
		self.sent_files: list[tuple[str, dict, dict]] = []
		# One fake for every Bot API call: ``requests.post`` is one object, patched once by the base.
		self.group_key = tg.person_key(self.account, CHAT, SENDER)
		self.errors: list = []
		# The files tests never depend on the site's speech-to-text setup.
		self._start(patch("jarvis.agents.channel_files.voice_ready", return_value=False))
		self._start(
			patch(
				"jarvis.agents.channel_files.frappe.log_error", side_effect=lambda **k: self.errors.append(k)
			)
		)

	def _wipe_files(self):
		frappe.db.rollback()
		frappe.db.delete(cf.DOCTYPE)
		for name in frappe.get_all(
			"File", filters={"owner": ["in", (OWNER, OTHER)], "is_folder": 0}, pluck="name"
		):
			frappe.delete_doc("File", name, ignore_permissions=True, force=True)
		frappe.db.commit()

	def _bot_api(self, url, json=None, timeout=None, data=None, files=None):
		if files is None:
			return super()._bot_api(url, json=json, timeout=timeout)
		method = url.rsplit("/", 1)[-1]
		self.sent_files.append((method, dict(data or {}), dict(files or {})))
		return _resp({"message_id": 900})

	# helpers

	def file_in(self, data, name="invoice.jpg", key=None, caption="what is the total?", **over):
		key = key or self.key
		group = key != self.key and ":tgroup:" in key
		body = {
			"channel": "telegram",
			"account": self.account,
			"sender_id": SENDER,
			"chat_id": CHAT if group else SENDER,
			"file_name": name,
			"size": len(data),
			"content": base64.b64encode(data).decode(),
			"caption": caption,
			"images": "1" if group else "0",
			**over,
		}
		frappe.set_user("Guest")
		try:
			return cf.take_in(key, body)
		finally:
			frappe.set_user("Administrator")

	def audit(self):
		return frappe.get_all(cf.DOCTYPE, fields=["*"], order_by="creation asc")

	def own_file(self, name="Sales Orders.xlsx", content=None, user=OWNER):
		from frappe.utils.file_manager import save_file

		with _as(user):
			return save_file(fname=name, content=content or _xlsx(), dt=None, dn=None, is_private=1)

	def export(self, key, user=OWNER, tool="export_excel", fdoc=None):
		fdoc = fdoc or self.own_file()
		result = {
			"ok": True,
			"data": {
				"file_url": fdoc.file_url,
				"filename": fdoc.file_name,
				"name": fdoc.name,
				"title": "Sales Orders",
			},
		}
		return cf.after_tool(key, user, tool, result)

	def in_group(self):
		self.register()
		return self.group_key


class TestSniffAndNames(FilesCase):
	def test_kinds_come_from_the_bytes_not_the_name(self):
		self.assertEqual(cf.sniff(_jpg(), "a.pdf"), "jpg")
		self.assertEqual(cf.sniff(PDF, "a.jpg"), "pdf")
		self.assertEqual(cf.sniff(_xlsx(), "a.txt"), "xlsx")
		self.assertEqual(cf.sniff(DOCX, "a"), "docx")
		self.assertEqual(cf.sniff(WEBP, "x"), "webp")
		self.assertEqual(cf.sniff(HEIC, "x"), "heic")
		self.assertEqual(cf.sniff(OLE, "old.xls"), "xls")
		self.assertIsNone(cf.sniff(OLE, "old.doc"))
		self.assertEqual(cf.sniff(b"a,b\n1,2\n", "list.csv"), "csv")
		self.assertEqual(cf.sniff(b"hello", "note.txt"), "txt")
		self.assertIsNone(cf.sniff(b"<script>x</script>", "page.html"))
		self.assertIsNone(cf.sniff(EXE, "invoice.pdf"))
		self.assertIsNone(cf.sniff(_zip({"a.txt": "x"}), "book.xlsx"))
		self.assertEqual(cf.sniff(OGG, "voice.ogg"), cf.AUDIO)

	def test_names_are_cleaned(self):
		self.assertEqual(cf.clean_name("../../etc/passwd.pdf", "pdf"), "passwd.pdf")
		self.assertEqual(cf.clean_name("C:\\Users\\x\\bill.PDF", "pdf"), "bill.pdf")
		self.assertEqual(cf.clean_name("in\u202evoice\u200b <b>.jpg", "jpg"), "invoice _b.jpg")
		self.assertEqual(cf.clean_name("..", "pdf"), "file.pdf")
		self.assertEqual(cf.clean_name("photo.exe", "jpg"), "photo.jpg")
		self.assertEqual(cf.clean_name("x" * 300 + ".csv", "csv"), "x" * cf.NAME_MAX + ".csv")
		self.assertEqual(cf.clean_name("report.weird-ext!"), "report")
		self.assertEqual(cf.clean_name("stock.XLSX"), "stock.xlsx")


class TestFilesInPrivate(FilesCase):
	def test_a_linked_person_sends_a_photo(self):
		out = self.file_in(_jpg())
		self.assertTrue(out["ok"], out)
		f = frappe.db.get_value(
			"File",
			out["file_id"],
			["owner", "is_private", "attached_to_doctype", "folder", "file_name"],
			as_dict=True,
		)
		self.assertEqual((f.owner, f.is_private, f.attached_to_doctype), (OWNER, 1, None))
		self.assertEqual(f.folder, "Home/Telegram")
		self.assertRegex(f.file_name, r"^invoice[0-9a-f]{0,6}\.jpg$")
		self.assertEqual(out["file_name"], f.file_name)
		self.assertTrue(out["note"].startswith("what is the total?"))
		self.assertIn(out["file_id"], out["note"])
		self.assertIn("is shown to you in this message", out["note"])
		self.assertNotIn("/private/files/", out["note"])
		self.assertEqual(out["images"], [])
		row = self.audit()[0]
		self.assertEqual(
			(row.user, row.direction, row.status, row.chat_kind, row.kind, row.file),
			(OWNER, "in", "allowed", "private", "jpg", out["file_id"]),
		)

	def test_no_caption_gets_the_neutral_line_and_the_same_web_note(self):
		out = self.file_in(PDF, name="bill.pdf", caption="")
		self.assertTrue(out["ok"], out)
		self.assertTrue(out["note"].startswith(cf.NEUTRAL_PROMPT))
		self.assertIn("Attachment reference", out["note"])

	def test_a_spreadsheet_and_a_word_file_are_kept(self):
		for content, name, kind in (
			(_xlsx(), "stock.xlsx", "xlsx"),
			(DOCX, "terms.docx", "docx"),
			(b"a,b\n", "l.csv", "csv"),
		):
			out = self.file_in(content, name=name)
			self.assertTrue(out["ok"], out)
			self.assertEqual(out["kind"], kind)

	def test_a_file_is_accepted_whatever_the_stored_files_value(self):
		# OWNER 2026-12-02: files are always on; the old column value changes nothing.
		frappe.db.set_value(DOCTYPE, self.agent.name, user_agents.ADDON_FILES, 0, update_modified=False)
		out = self.file_in(_jpg())
		self.assertTrue(out["ok"], out)
		self.assertNotEqual(self.audit()[0].reason, "files_off")

	def test_too_big_is_refused_by_the_size_alone(self):
		with patch.dict(frappe.conf, {cf.CONF_IN_MB: 1}):
			out = self.file_in(b"", name="big.pdf", size=2 * cf.MB, content=None)
		self.assertEqual(out, {"ok": False, "text": cf.TOO_BIG_IN.format(1)})
		self.assertEqual(self.audit()[0].reason, "too_big")

	def test_the_cap_never_passes_the_sites_own_upload_limit(self):
		with patch.dict(frappe.conf, {cf.CONF_IN_MB: 50, "max_file_size": 5 * cf.MB}):
			# The request limit is max_file_size too, and the bytes go base64.
			self.assertEqual(cf.in_cap_bytes(), int(5 * cf.MB * 0.72))

	def test_bad_types_are_refused_plainly_and_audio_follows_the_voice_rules(self):
		# Amendments 33: audio is a voice note now; with speech-to-text off it gets the voice line.
		self.assertEqual(self.file_in(EXE, name="invoice.pdf"), {"ok": False, "text": cf.BAD_TYPE})
		with patch("jarvis.chat.voice.stt_state", return_value="unconfigured"):
			self.assertEqual(self.file_in(OGG, name="voice.ogg"), {"ok": False, "text": cf.VOICE_OFF})
		self.assertEqual([r.reason for r in self.audit()], ["bad_type", "stt_off"])

	def test_a_pdf_named_jpg_is_stored_as_pdf(self):
		out = self.file_in(PDF, name="scan.jpg")
		self.assertEqual(out["kind"], "pdf")
		self.assertRegex(out["file_name"], r"^scan[0-9a-f]{0,6}\.pdf$")

	def test_daily_cap(self):
		with patch.dict(frappe.conf, {cf.CONF_IN_DAY: 1}):
			self.assertTrue(self.file_in(_jpg())["ok"])
			out = self.file_in(_jpg())
		self.assertEqual(out, {"ok": False, "text": cf.DAY_CAP_IN.format(1)})

	def test_a_body_for_another_sender_is_refused(self):
		out = self.file_in(_jpg(), sender_id="5550102")
		self.assertEqual(out, {"ok": False, "text": cf.NOT_TAKEN})
		self.assertFalse(self.audit())

	def test_an_unlinked_sender_cannot_send(self):
		frappe.db.delete(channels.LINK)
		self._clear_cache()
		out = self.file_in(_jpg())
		self.assertEqual(out, {"ok": False, "text": cf.GUEST_IN})

	def test_bad_base64_is_not_taken(self):
		out = self.file_in(_jpg(), content="!!not base64!!")
		self.assertEqual(out, {"ok": False, "text": cf.NOT_TAKEN})


class TestFilesInGroups(FilesCase):
	def test_a_linked_person_in_a_group_gets_the_picture_as_an_attachment(self):
		key = self.in_group()
		frappe.set_user("Guest")
		try:
			tg.handle_message(self.native(), self._group_body("@f0_sales_bot read this", files=1))
		finally:
			frappe.set_user("Administrator")
		out = self.file_in(_jpg(), key=key)
		self.assertTrue(out["ok"], out)
		self.assertEqual(out["images"][0]["type"], "image")
		self.assertEqual(self.audit()[0].chat_kind, "group")

	def _group_body(self, text, sender=SENDER, **over):
		return {
			"channel": "telegram",
			"account": self.account,
			"chat_id": CHAT,
			"sender_id": sender,
			"message_id": 11,
			"text": text,
			**over,
		}

	def test_a_guest_with_a_file_gets_one_plain_line_and_no_turn(self):
		self.in_group()
		frappe.set_user("Guest")
		try:
			out = tg.handle_message(
				self.native(), self._group_body("@f0_sales_bot read", sender=GUEST, files=1)
			)
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(out, {"action": "reply", "text": cf.GUEST_IN})
		self.assertFalse(frappe.get_all(tg.ASK))

	def test_a_linked_run_says_whether_files_are_on(self):
		self.in_group()
		frappe.set_user("Guest")
		try:
			out = tg.handle_message(self.native(), self._group_body("@f0_sales_bot hi"))
		finally:
			frappe.set_user("Administrator")
		self.assertEqual((out["action"], out["files"]), ("run", True))

	def test_a_guest_key_cannot_store_a_file(self):
		self.in_group()
		key = tg.person_key(self.account, CHAT, GUEST)
		out = self.file_in(_jpg(), key=key, sender_id=GUEST)
		self.assertEqual(out, {"ok": False, "text": cf.GUEST_IN})
		self.assertEqual(self.audit()[0].reason, "guest")

	def test_an_allowed_request_cannot_carry_a_file(self):
		self.in_group()
		key = tg.grant_key(self.account, CHAT, "abcdefghij")
		out = self.file_in(_jpg(), key=key)
		self.assertEqual(out, {"ok": False, "text": cf.GUEST_IN})
		self.assertEqual(self.audit()[0].reason, "request")

	def test_a_group_that_is_not_registered_refuses(self):
		out = self.file_in(_jpg(), key=self.group_key)
		self.assertEqual(out, {"ok": False, "text": cf.GUEST_IN})


class TestFilesOut(FilesCase):
	def test_private_chat_gets_the_file_at_once_and_no_link(self):
		out = self.export(self.key)
		self.assertTrue(out["data"]["sent_to_chat"], self.errors)
		self.assertNotIn("file_url", out["data"])
		self.assertEqual(out["data"]["note"], cf.NOTE_SENT)
		method, data, files = self.sent_files[0]
		self.assertEqual((method, data["chat_id"], data["caption"]), ("sendDocument", SENDER, "Sales Orders"))
		self.assertRegex(files["document"][0], r"^Sales Orders[0-9a-f]{0,6}\.xlsx$")
		row = self.audit()[0]
		self.assertEqual((row.direction, row.status, row.tool), ("out", "allowed", "export_excel"))

	def test_a_picture_goes_as_a_photo_and_the_caption_is_escaped(self):
		fdoc = self.own_file("chart.jpg", _jpg())
		result = {
			"ok": True,
			"data": {"file_url": fdoc.file_url, "name": fdoc.name, "title": "<b>Q1</b> & co"},
		}
		cf.after_tool(self.key, OWNER, "download_pdf", result)
		method, data, _files = self.sent_files[0]
		self.assertEqual((method, data["caption"]), ("sendPhoto", "&lt;b&gt;Q1&lt;/b&gt; &amp; co"))

	def test_the_web_chat_keeps_its_link(self):
		web = f"agent:{self.account}:dashboard:abc"
		result = {"ok": True, "data": {"file_url": "/private/files/x.xlsx", "name": "x"}}
		self.assertIs(cf.after_tool(web, OWNER, "export_excel", result), result)
		self.assertFalse(self.sent_files)

	def test_a_routine_or_other_key_is_untouched(self):
		result = {"ok": True, "data": {"file_url": "/private/files/x.xlsx", "name": "x"}}
		self.assertIs(cf.after_tool("agent:main:routine:1", OWNER, "export_excel", result), result)
		self.assertIs(cf.after_tool(self.key, OWNER, "get_list", result), result)

	def test_too_big_sends_a_plain_line_instead(self):
		with patch.dict(frappe.conf, {cf.CONF_OUT_MB: 0}):
			out = self.export(self.key)
		self.assertFalse(out["data"]["sent_to_chat"])
		self.assertFalse(self.sent_files)
		lines = [b["text"] for m, b in self.bot_calls if m == "sendMessage"]
		self.assertEqual(lines, [cf.TOO_BIG_OUT.format(0)])

	def test_daily_cap_out(self):
		with patch.dict(frappe.conf, {cf.CONF_OUT_DAY: 1}):
			self.export(self.key)
			out = self.export(self.key)
		self.assertIn(cf.DAY_CAP_OUT.format(1), out["data"]["note"])
		self.assertEqual(len(self.sent_files), 1)

	def test_a_file_the_person_may_not_read_is_never_sent(self):
		other = self.own_file("secret.xlsx", user=OTHER)
		out = self.export(self.key, fdoc=other)
		self.assertFalse(out["data"]["sent_to_chat"])
		self.assertFalse(self.sent_files)
		self.assertEqual(self.audit()[0].reason, "not_allowed")

	def test_an_unlinked_sender_gets_nothing(self):
		frappe.db.delete(channels.LINK)
		out = self.export(self.key)
		self.assertFalse(out["data"]["sent_to_chat"])
		self.assertFalse(self.sent_files)

	def test_an_allowed_request_never_gets_a_file(self):
		self.register()
		grant = tg.grant_key(self.account, CHAT, "abcdefghij")
		self.assertTrue(user_agents.tool_refusal(grant, OWNER, "export_excel"))
		out = self.export(grant)
		self.assertFalse(out["data"]["sent_to_chat"])
		self.assertFalse(self.sent_files)


class TestFilesOutGroup(FilesCase):
	def card_and_token(self):
		key = self.in_group()
		out = self.export(key)
		self.assertTrue(out["data"]["waiting_for_approval"], out)
		self.assertEqual(out["data"]["note"], cf.NOTE_CARD)
		self.assertFalse(self.sent_files)
		sent = [b for m, b in self.bot_calls if m == "sendMessage" and "reply_markup" in b]
		self.assertEqual(len(sent), 1)
		self.assertEqual(sent[0]["chat_id"], CHAT)
		self.assertIn("Everyone there will see it.", sent[0]["text"])
		card = frappe.get_all(telegram_cards.CARD, fields=["*"])[0]
		token = sent[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"].split(":", 2)[2]
		return card, token

	def press(self, card, token, decision="a", sender=SENDER, chat=CHAT):
		press = {
			"channel": "telegram",
			"account": self.account,
			"sender_id": sender,
			"chat_id": chat,
			"message_id": int(card.message_id),
			"decision": decision,
			"token": token,
			"is_group": True,
		}
		frappe.set_user("Guest")
		try:
			return telegram_decide.decide(channels.session_key_for(self.account, sender), press)
		finally:
			frappe.set_user("Administrator")

	def test_approve_sends_to_the_group_only(self):
		card, token = self.card_and_token()
		out = self.press(card, token)
		self.assertTrue(out["ok"], out)
		self.assertEqual(len(self.sent_files), 1)
		self.assertEqual(self.sent_files[0][1]["chat_id"], CHAT)
		self.assertEqual(frappe.db.get_value(telegram_cards.CARD, card.name, "status"), "Approved")
		self.assertEqual([r.status for r in self.audit()], ["carded", "allowed"])

	def test_someone_else_cannot_press_it(self):
		card, token = self.card_and_token()
		self.press(card, token, sender=GUEST)
		self.assertFalse(self.sent_files)
		self.assertEqual(frappe.db.get_value(telegram_cards.CARD, card.name, "status"), "Pending")

	def test_reject_sends_nothing(self):
		card, token = self.card_and_token()
		out = self.press(card, token, decision="r")
		self.assertEqual(out["text"], cf.CARD_NOT_SENT)
		self.assertFalse(self.sent_files)

	def test_a_press_from_another_chat_sends_nothing(self):
		card, token = self.card_and_token()
		self.press(card, token, chat="-1009999999999")
		self.assertFalse(self.sent_files)


class TestToolGateAndTools(FilesCase):
	def test_exports_open_on_a_linked_telegram_key_with_files_on(self):
		for tool in ("export_excel", "download_pdf"):
			self.assertIsNone(user_agents.tool_refusal(self.key, OWNER, tool))

	def test_the_file_tools_stay_open_on_telegram_with_a_stored_files_value_of_zero(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, user_agents.ADDON_FILES, 0, update_modified=False)
		for tool in ("export_excel", "download_pdf", "read_file"):
			self.assertIsNone(user_agents.tool_refusal(self.key, OWNER, tool))

	def test_download_pdf_hands_back_an_existing_readable_file(self):
		fdoc = self.own_file("terms.pdf", PDF)
		_agent_run_ctx.set_session_key(self.key)
		try:
			with _as(OWNER):
				out = api._run_tool("download_pdf", {"doctype": "File", "name": fdoc.name})
		finally:
			_agent_run_ctx.clear_session_key()
		self.assertTrue(out["ok"], out)
		self.assertEqual(out["data"]["name"], fdoc.name)

	def test_download_pdf_never_hands_back_someone_elses_file(self):
		fdoc = self.own_file("secret.pdf", PDF, user=OTHER)
		with _as(OWNER):
			out = api._run_tool("download_pdf", {"doctype": "File", "name": fdoc.name})
		self.assertFalse(out["ok"], out)

	def test_the_attach_card_names_the_file_and_the_record(self):
		fdoc = self.own_file("bill.pdf", PDF)
		text = self._attach_text(fdoc.file_url)
		self.assertRegex(text, r"Attach bill[0-9a-f]{0,6}\.pdf to ToDo T-1\?")
		with self.assertRaises(telegram_card_text.NotFull):
			telegram_card_text.render("attach_to_doc", {"file_url": fdoc.file_url, "target_doctype": "ToDo"})

	def _attach_text(self, ref, user=OWNER):
		with _as(user):
			return telegram_card_text.render(
				"attach_to_doc", {"file_url": ref, "target_doctype": "ToDo", "target_name": "T-1"}
			)

	def test_the_attach_card_never_names_a_file_the_person_may_not_read(self):
		other = self.own_file("salaries 2026.pdf", PDF, user=OTHER)
		for ref in (other.file_url, other.name):
			text = self._attach_text(ref)
			self.assertIn("Attach a file to ToDo T-1?", text)
			self.assertNotIn("salaries", text)
		# A missing file reads exactly like a file they may not read: no probing.
		self.assertEqual(
			self._attach_text("/private/files/nothing-here.pdf"), self._attach_text(other.file_url)
		)
		self.assertEqual(self._attach_text("no-such-file-id"), self._attach_text(other.name))

	def test_the_attach_card_shows_a_readable_name_cleaned_and_escaped(self):
		mine = self.own_file("bill\u202e & co.pdf", PDF)
		text = self._attach_text(mine.name)
		self.assertNotIn("<b>&", text)
		self.assertNotIn("\u202e", text)
		shown = text.split("Attach ", 1)[1].split(" to ToDo T-1?", 1)[0]
		self.assertTrue(shown.startswith("bill") and shown.endswith(".pdf"), shown)
		self.assertNotIn("<", shown)
		self.assertNotRegex(shown, r"&(?!amp;)")

	def test_a_change_soon_after_a_file_names_the_file(self):
		self.file_in(PDF, name="bill.pdf")
		self.assertRegex(cf.source_line(OWNER, self.agent.name), r"^Source file: bill[0-9a-f]{0,6}\.pdf$")

	def test_channel_session_says_whether_files_are_on(self):
		frappe.set_user("Guest")
		try:
			out = channels.channel_session(self.key, "telegram", self.account, SENDER)
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(out, {"linked": True, "files": True, "voice": False})

	def test_the_sender_retries_plain_when_html_is_refused(self):
		calls = []

		def api_call(url, data=None, files=None, timeout=None):
			calls.append(dict(data))
			if len(calls) == 1:
				resp = _resp(None)
				resp.status_code = 400
				resp.json.return_value = {"ok": False, "description": "Bad Request: can't parse entities"}
				return resp
			return _resp({"message_id": 1})

		with patch("jarvis.agents.telegram_files.requests.post", side_effect=api_call):
			ok = telegram_files.send(self.agent.name, SENDER, PDF, "a.pdf", "pdf", "a &amp; b")
		self.assertTrue(ok)
		self.assertEqual(calls[1], {"chat_id": SENDER, "caption": "a & b"})


class TestFileCards(FilesCase):
	def test_a_change_card_after_a_file_names_the_source_file(self):
		self.file_in(PDF, name="bill.pdf")
		self.bot_calls.clear()
		out = self.park()
		self.assertTrue(out["ok"], out)
		self.assertRegex(self.sent()["text"], r"Source file: bill[0-9a-f]{0,6}\.pdf")

	def test_attach_parks_a_card_and_approve_attaches(self):
		# A level agent has no attach tool (an open decision, Amendments 31 F3); one that picked it.
		frappe.db.set_value(
			DOCTYPE,
			self.agent.name,
			{"ability_level": user_agents.LEVEL_CUSTOM, "tools_json": '["attach_to_doc", "get_list"]'},
			update_modified=False,
		)
		fdoc = self.own_file("bill.pdf", PDF)
		with _as(OWNER):
			todo = frappe.get_doc(
				{"doctype": "ToDo", "description": "tg-approve attach", "allocated_to": OWNER}
			).insert()
		frappe.db.commit()
		args = {"file_url": fdoc.file_url, "target_doctype": "ToDo", "target_name": todo.name}
		out = self.park(tool="attach_to_doc", args=args)
		self.assertTrue(out["ok"], out)
		self.assertIn(f"Attach {fdoc.file_name} to ToDo {todo.name}?", self.sent()["text"])
		decided = self.press(message_id=int(self.card().message_id))
		self.assertTrue(decided["ok"], decided)
		self.assertTrue(
			frappe.db.exists("File", {"attached_to_doctype": "ToDo", "attached_to_name": todo.name}),
			(decided, self.pa_status()),
		)


class TestReviewFixes(FilesCase):
	def test_old_excel_and_heic_are_refused_with_what_to_do(self):
		self.assertEqual(self.file_in(OLE, name="old.xls"), {"ok": False, "text": cf.OLD_EXCEL})
		self.assertEqual(self.file_in(HEIC, name="p.heic"), {"ok": False, "text": cf.HEIC_IN})
		self.assertNotIn("HEIC", cf.ALLOWED_LINE)
		self.assertNotIn("XLS)", cf.ALLOWED_LINE)

	def test_the_in_cap_fits_the_request_as_base64(self):
		with patch.dict(frappe.conf, {cf.CONF_IN_MB: 50, "max_file_size": 20 * cf.MB}):
			self.assertLessEqual(cf.in_cap_bytes() * 4 / 3, 20 * cf.MB)

	def test_a_group_file_out_counts_once_against_the_day(self):
		key = self.in_group()
		self.export(key)
		self.assertEqual(cf._count_today(OWNER, self.agent.name, "out"), 1)
		card = frappe.get_all(telegram_cards.CARD, fields=["*"])[0]
		sent = [b for m, b in self.bot_calls if m == "sendMessage" and "reply_markup" in b][0]
		token = sent["reply_markup"]["inline_keyboard"][0][0]["callback_data"].split(":", 2)[2]
		frappe.set_user("Guest")
		try:
			telegram_decide.decide(
				channels.session_key_for(self.account, SENDER),
				{
					"channel": "telegram",
					"account": self.account,
					"sender_id": SENDER,
					"chat_id": CHAT,
					"message_id": int(card.message_id),
					"decision": "a",
					"token": token,
					"is_group": True,
				},
			)
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(len(self.sent_files), 1)
		self.assertEqual(cf._count_today(OWNER, self.agent.name, "out"), 1)

	def test_a_second_file_while_a_card_waits_says_answer_it_first(self):
		key = self.in_group()
		self.export(key)
		out = self.export(key)
		self.assertEqual(out["data"]["note"], cf.NOTE_BUSY)

	def test_the_signed_endpoint_stores_a_file_for_the_signed_key_only(self):
		frappe.set_user("Guest")
		try:
			with patch("jarvis.api.validate_plugin_request", return_value=self.key):
				out = api.channel_file_in(
					channel="telegram",
					account=self.account,
					sender_id=SENDER,
					chat_id=SENDER,
					file_name="bill.pdf",
					size=len(PDF),
					content=base64.b64encode(PDF).decode(),
					caption="read",
				)
				other = api.channel_file_in(
					channel="telegram",
					account=self.account,
					sender_id="5550102",
					chat_id="5550102",
					file_name="bill.pdf",
					size=len(PDF),
					content=base64.b64encode(PDF).decode(),
				)
		finally:
			frappe.set_user("Administrator")
		self.assertTrue(out["ok"], out)
		self.assertEqual(other, {"ok": False, "text": cf.NOT_TAKEN})

	def test_call_tool_sends_an_export_on_a_telegram_key(self):
		frappe.set_user("Guest")
		try:
			channels.channel_session(self.key, "telegram", self.account, SENDER)
		finally:
			frappe.set_user("Administrator")
		fdoc = self.own_file()
		result = {"ok": True, "data": {"file_url": fdoc.file_url, "name": fdoc.name, "title": "Orders"}}
		headers = {"X-Jarvis-Token": "plugin-token"}
		frappe.set_user("Guest")
		try:
			with (
				patch("jarvis.api._get_header", side_effect=lambda name: headers.get(name, "")),
				patch("jarvis.api._request_body_bytes", return_value=b"{}"),
				patch("jarvis.api.validate_plugin_request", return_value=self.key),
				patch("jarvis.api._dispatch_from_session", return_value=result),
			):
				out = api._call_tool("export_excel", {})
		finally:
			frappe.set_user("Administrator")
		self.assertTrue(out["data"]["sent_to_chat"], out)
		self.assertNotIn("file_url", out["data"])
		self.assertEqual(self.sent_files[0][1]["chat_id"], SENDER)
