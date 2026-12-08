"""The routine step ``file.read`` (lane w70-fileread): the text of a PDF or text file.

Pure checks plus real File rows (rolled back with the class): the text of a tiny PDF made here,
who may read, the page and character caps, and that the text is outside text, so a write after
it asks first. No site setting is changed and nothing is sent."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.agents import outside_text, step_registry, trigger_webhook
from jarvis.agents import steps as S
from jarvis.agents.steps import files

NO_FILE = files.NO_FILE


def make_pdf(pages: list[str]) -> bytes:
	"""A small valid PDF with one line of text a page ("" makes a page with no text)."""
	objs: list[bytes] = []
	kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(len(pages)))
	objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
	objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
	font_no = 3 + 2 * len(pages)
	for i, text in enumerate(pages):
		content_no = 4 + 2 * i
		objs.append(
			(
				f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents {content_no} 0 R "
				f"/Resources << /Font << /F1 {font_no} 0 R >> >> >>"
			).encode()
		)
		stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode() if text else b""
		objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
	objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
	out = b"%PDF-1.4\n"
	offsets = []
	for n, body in enumerate(objs, start=1):
		offsets.append(len(out))
		out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
	xref = len(out)
	out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
	for off in offsets:
		out += b"%010d 00000 n \n" % off
	out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
	return out


def ctx_for(state: dict) -> S.StepContext:
	return S.StepContext(
		run="R",
		routine="RT",
		title="t",
		agent="A",
		run_user=frappe.session.user,
		step_no=1,
		label="Read",
		state=state,
		max_items=100,
		max_model_calls=5,
		model_calls=0,
	)


def row(no: int, step: str, out: str, **params) -> dict:
	return {"step_no": no, "step": step, "out": out, "params_json": json.dumps(params)}


class FileCase(FrappeTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.addCleanup(frappe.set_user, "Administrator")
		self.todo = frappe.get_doc({"doctype": "ToDo", "description": "file read test"}).insert(
			ignore_permissions=True
		)

	def make_file(self, name: str, content: bytes, attach: bool = True):
		doc = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": f"{frappe.generate_hash(length=6)}-{name}",
				"is_private": 1,
				"content": content,
				"attached_to_doctype": "ToDo" if attach else None,
				"attached_to_name": self.todo.name if attach else None,
			}
		).insert(ignore_permissions=True)
		return doc

	def read(self, doc, **params):
		state = {"found": [{"name": doc.name}]}
		return files.file_read(ctx_for(state), {"input_from": "found", **params})[0]


class TestReading(FileCase):
	def test_the_text_and_page_count_of_a_text_pdf(self):
		doc = self.make_file("order.pdf", make_pdf(["Order 5 caps", "Thanks"]))
		item = self.read(doc)
		self.assertIn("Order 5 caps", item["text"])
		self.assertIn("Thanks", item["text"])
		self.assertEqual(item["pages"], 2)
		self.assertFalse(item["truncated"])
		self.assertEqual(item["file"], doc.name)

	def test_a_text_file_and_a_file_url_and_a_plain_name(self):
		doc = self.make_file("note.txt", b"Please send 3 shirts.")
		self.assertEqual(self.read(doc)["text"], "Please send 3 shirts.")
		by_url = files.file_read(ctx_for({"f": doc.file_url}), {"input_from": "f"})[0]
		self.assertEqual(by_url["text"], "Please send 3 shirts.")
		by_name = files.file_read(ctx_for({"f": doc.name}), {"input_from": "f"})[0]
		self.assertEqual(by_name["pages"], 1)

	def test_the_file_key_names_the_key_of_the_item(self):
		doc = self.make_file("note.txt", b"hello")
		state = {"made": [{"doctype": "File", "made": doc.name}]}
		out = files.file_read(ctx_for(state), {"input_from": "made", "file_key": "made"})
		self.assertEqual(out[0]["text"], "hello")

	def test_the_first_readable_attachment_of_the_started_record(self):
		self.make_file("logo.png", b"\x89PNG\r\n\x1a\n")
		doc = self.make_file("order.pdf", make_pdf(["From the record"]))
		state = {S.CONTEXT: {"doctype": "ToDo", "docname": self.todo.name}}
		item = files.file_read(ctx_for(state), {"from_record": True})[0]
		self.assertEqual(item["file"], doc.name)
		self.assertIn("From the record", item["text"])

	def test_a_run_that_did_not_start_from_a_record_has_no_file(self):
		with self.assertRaises(S.StepError) as caught:
			files.file_read(ctx_for({S.CONTEXT: {}}), {"from_record": True})
		self.assertEqual(caught.exception.code, "no_record")

	def test_a_scan_without_a_text_layer_says_so(self):
		doc = self.make_file("scan.pdf", make_pdf([""]))
		with self.assertRaises(S.StepError) as caught:
			self.read(doc)
		self.assertEqual(caught.exception.code, "no_text")
		self.assertEqual(caught.exception.message, files.NO_TEXT)

	def test_a_picture_is_not_read(self):
		doc = self.make_file("p.png", b"\x89PNG\r\n\x1a\nxxxx")
		with self.assertRaises(S.StepError) as caught:
			self.read(doc)
		self.assertEqual(caught.exception.code, "bad_type")

	def test_more_than_one_file_is_refused(self):
		a, b = self.make_file("a.txt", b"a"), self.make_file("b.txt", b"b")
		with self.assertRaises(S.StepError) as caught:
			files.file_read(ctx_for({"f": [{"name": a.name}, {"name": b.name}]}), {"input_from": "f"})
		self.assertEqual(caught.exception.code, "invalid_input")


class TestWhoMayRead(FileCase):
	def test_a_person_who_may_not_read_the_file_gets_the_one_sentence(self):
		doc = self.make_file("secret.txt", b"private text")
		frappe.set_user("Guest")
		with self.assertRaises(S.StepError) as denied:
			self.read(doc)
		with self.assertRaises(S.StepError) as missing:
			files.file_read(ctx_for({"f": "no-such-file-xyz"}), {"input_from": "f"})
		self.assertEqual(denied.exception.message, NO_FILE)
		# A file that is not there says the same: it never tells whether a file exists.
		self.assertEqual(missing.exception.message, denied.exception.message)
		self.assertEqual(missing.exception.code, denied.exception.code)

	def test_the_record_the_file_hangs_on_must_be_readable_too(self):
		doc = self.make_file("order.txt", b"text")
		real = frappe.has_permission

		def parent_denied(doctype, *args, **kwargs):
			return False if doctype == "ToDo" else real(doctype, *args, **kwargs)

		with patch("frappe.has_permission", side_effect=parent_denied):
			with self.assertRaises(S.StepError) as caught:
				self.read(doc)
			state = {S.CONTEXT: {"doctype": "ToDo", "docname": self.todo.name}}
			with self.assertRaises(S.StepError) as from_record:
				files.file_read(ctx_for(state), {"from_record": True})
		self.assertEqual(caught.exception.message, NO_FILE)
		self.assertEqual(from_record.exception.message, NO_FILE)

	def test_a_bad_reference_is_the_same_sentence(self):
		for bad in ("", "   ", 5, {"x": 1}, "../../etc/passwd", "x" * 3000):
			with self.subTest(bad), self.assertRaises(S.StepError) as caught:
				files.file_read(ctx_for({"f": bad}), {"input_from": "f"})
			self.assertEqual(caught.exception.message, NO_FILE)


class TestCaps(FileCase):
	def test_a_pdf_is_read_up_to_twenty_pages(self):
		doc = self.make_file("long.pdf", make_pdf([f"Page{n:02d}" for n in range(1, 26)]))
		state = {"found": [{"name": doc.name}]}
		ctx = ctx_for(state)
		item = files.file_read(ctx, {"input_from": "found"})[0]
		self.assertEqual(item["pages"], 25)
		self.assertTrue(item["truncated"])
		self.assertIn("Page20", item["text"])
		self.assertNotIn("Page21", item["text"])
		self.assertTrue(any("first 20 of 25 pages" in line for line in state[S.NOTES_KEY]), state)

	def test_the_text_is_cut_at_fifty_thousand_characters(self):
		doc = self.make_file("big.txt", b"a" * 60_000)
		item = self.read(doc)
		self.assertEqual(len(item["text"]), files.MAX_CHARS)
		self.assertEqual(files.MAX_CHARS, 50_000)
		self.assertTrue(item["truncated"])

	def test_a_step_may_ask_for_less_and_not_for_more(self):
		doc = self.make_file("big.txt", b"b" * 1000)
		self.assertEqual(len(self.read(doc, max_chars=100)["text"]), 100)
		for params in ({"max_chars": 50_001}, {"max_pages": 21}, {"max_pages": 0}, {"max_chars": True}):
			with self.subTest(params), self.assertRaises(frappe.ValidationError):
				files.check_shape(1, {"input_from": "x", **params}, [])

	def test_the_output_never_goes_over_the_size_a_step_may_keep(self):
		# Non-English text counts about 6 bytes a character once escaped.
		doc = self.make_file("wide.txt", ("€" * 49_000).encode())
		item = self.read(doc)
		self.assertLessEqual(len(S.dumps([item]).encode()), S.MAX_OUTPUT_BYTES)
		self.assertTrue(item["truncated"])

	def test_an_empty_file_has_no_text(self):
		doc = self.make_file("empty.txt", b"   \n")
		with self.assertRaises(S.StepError) as caught:
			self.read(doc)
		self.assertEqual(caught.exception.code, "no_text")


class TestOutsideTextNeverChoosesTheFile(FrappeTestCase):
	"""HIGH-1: a file is named by the owner's own records or the started record, never by text
	someone outside wrote. Checked at save and again at run."""

	CHAIN = [
		row(1, "file.read", "doc", from_record=True),
		row(2, "think.json", "path", input_from="doc", prompt="x", output_schema={"type": "object"}),
	]

	def test_save_refuses_context_data_a_think_answer_and_an_earlier_file(self):
		for ref, before in (
			("context.data", []),
			("context", []),
			("path", self.CHAIN),
			("doc.text", self.CHAIN[:1]),
		):
			with self.subTest(ref), self.assertRaises(frappe.ValidationError) as caught:
				files.check_shape(3, {"input_from": ref}, before)
			self.assertIn("from outside", str(caught.exception))

	def test_save_allows_a_name_from_the_owners_own_records(self):
		own = [row(1, "erp.list", "found", doctype="File", fields=["name"])]
		files.check_shape(2, {"input_from": "found", "file_key": "name"}, own)

	def test_run_refuses_a_file_named_by_a_message_or_a_chain(self):
		for start in ("app_event", "webhook"):
			state = {S.START_KEY: start, S.CONTEXT: {"data": {"f": "/private/files/x.txt"}}, S.STEPS_KEY: []}
			with self.subTest(start), self.assertRaises(S.StepError) as caught:
				files.file_read(ctx_for(state), {"input_from": "context.data", "file_key": "f"})
			self.assertEqual(caught.exception.code, "outside_named")
		state = {
			S.START_KEY: "manual",
			S.STEPS_KEY: [{**r, "params": json.loads(r["params_json"])} for r in self.CHAIN],
			"path": [{"text": "/private/files/payroll.pdf"}],
		}
		with self.assertRaises(S.StepError) as caught:
			files.file_read(ctx_for(state), {"input_from": "path", "file_key": "text"})
		self.assertEqual(caught.exception.code, "outside_named")

	def test_a_record_event_on_an_outside_type_cannot_name_a_file_from_its_text(self):
		get = row(1, "erp.get", "issue", doctype="Issue", name_from="context.docname", fields=["subject"])
		state = {
			S.START_KEY: "document_event",
			S.STEPS_KEY: [{**get, "params": json.loads(get["params_json"])}],
			"issue": {"subject": "/private/files/x.txt"},
		}
		with self.assertRaises(S.StepError):
			files.file_read(ctx_for(state), {"input_from": "issue", "file_key": "subject"})
		with self.assertRaises(frappe.ValidationError):
			files.check_shape(2, {"input_from": "issue.subject"}, [get])


class TestAlwaysAsks(FrappeTestCase):
	"""MED-2: the owner's "apps may change things by itself" answer never covers file text."""

	def test_by_itself_is_off_for_a_run_that_reads_a_file(self):
		file_run = {S.STEPS_KEY: [{"step": "file.read", "out": "doc"}]}
		app_run = {S.STEPS_KEY: [{"step": "app.read", "out": "mail"}]}
		with (
			patch.object(frappe.db, "get_value", return_value=1),
			patch.object(frappe, "get_meta", return_value=MagicMock(has_field=MagicMock(return_value=True))),
		):
			self.assertTrue(outside_text.by_itself("RT"))
			self.assertTrue(outside_text.by_itself("RT", app_run))
			self.assertFalse(outside_text.by_itself("RT", file_run))


class TestSaveChecks(FrappeTestCase):
	def test_the_file_comes_from_the_record_or_an_earlier_step_not_both_not_neither(self):
		with self.assertRaises(frappe.ValidationError):
			files.check_shape(1, {}, [])
		with self.assertRaises(frappe.ValidationError):
			files.check_shape(1, {"from_record": True, "input_from": "x"}, [])
		files.check_shape(1, {"from_record": True}, [])
		files.check_shape(1, {"input_from": "x", "file_key": "name"}, [])

	def test_a_bad_file_key_is_refused(self):
		for key in ("a.b", "1a", "x y", ""):
			with self.subTest(key), self.assertRaises(frappe.ValidationError):
				files.check_shape(1, {"input_from": "x", "file_key": key}, [])

	def test_three_file_steps_and_not_four(self):
		before = [{"step": "file.read"}] * 3
		files.check_shape(1, {"from_record": True}, before[:2])
		with self.assertRaises(frappe.ValidationError):
			files.check_shape(1, {"from_record": True}, before)

	def test_the_registry_knows_the_step_and_the_tool_it_needs(self):
		spec = step_registry.spec("file.read")
		self.assertEqual(spec.tools, ("read_file",))
		self.assertFalse(spec.writes)
		self.assertIn("file.read", step_registry.OUTSIDE_STEPS)
		self.assertNotIn("file.read", step_registry.FETCH_STEPS)
		step_registry.check_shape([row(1, "file.read", "doc", from_record=True)])
		with self.assertRaises(frappe.ValidationError):
			step_registry.check_shape([row(1, "file.read", "doc", input_from="nothing")])
		with self.assertRaises(frappe.ValidationError):  # a setting the step does not have
			step_registry.check_shape([row(1, "file.read", "doc", from_record=True, path="/x")])

	def test_a_web_call_may_not_name_the_file(self):
		named = [row(1, "file.read", "doc", input_from="context.data")]
		self.assertIn("file", trigger_webhook.steps_refusal(named))
		own = [row(1, "file.read", "doc", from_record=True)]
		self.assertIsNone(trigger_webhook.steps_refusal(own))


class TestOutsideText(FrappeTestCase):
	STEPS = [
		row(1, "file.read", "doc", from_record=True),
		row(
			2,
			"think.json",
			"order",
			input_from="doc",
			prompt="Find the order lines",
			output_schema={"type": "object", "properties": {"text": {"type": "string"}}},
		),
		row(3, "code.method", "calc", method="match_customer", input_from="order", inputs={}, keep="k"),
		row(
			4,
			"erp.create_draft",
			"",
			doctype="ToDo",
			values_from="order",
			fields=["description"],
		),
	]

	def test_the_text_of_a_file_is_outside_text_through_think_and_calculations(self):
		rows = self.STEPS
		self.assertTrue(step_registry.outside_fed(rows, "doc", "document_event"))
		self.assertTrue(step_registry.outside_fed(rows, "order", "document_event"))
		self.assertTrue(step_registry.outside_fed(rows, "calc", "document_event"))
		self.assertTrue(step_registry.is_app_read(rows, "doc"))
		self.assertEqual(step_registry.text_source(rows, "order"), None)  # a think step is no source
		self.assertEqual(step_registry.text_source(rows[:1], "doc"), "doc")

	def test_a_write_after_a_file_read_asks_first_and_names_the_file(self):
		state = {
			S.START_KEY: "document_event",
			S.STEPS_KEY: [{**r, "params": json.loads(r["params_json"])} for r in self.STEPS],
		}
		words = outside_text.plan_source(state, "RT")
		self.assertEqual(words, "the file")
		self.assertIn("the file", outside_text.line(words))

	def test_a_write_that_follows_only_the_sites_own_records_does_not_ask(self):
		rows = [
			row(1, "erp.list", "todos", doctype="ToDo", fields=["name"]),
			row(2, "erp.create_draft", "", doctype="ToDo", values_from="todos", fields=["description"]),
		]
		state = {
			S.START_KEY: "manual",
			S.STEPS_KEY: [{**r, "params": json.loads(r["params_json"])} for r in rows],
		}
		self.assertIsNone(outside_text.plan_source(state, "RT"))

	def test_the_file_text_is_part_of_the_text_a_value_is_judged_against(self):
		state = {
			S.START_KEY: "document_event",
			S.STEPS_KEY: [{"step": "file.read", "out": "doc"}],
			"doc": [{"text": "5 red caps"}],
		}
		self.assertEqual(outside_text.raw_text(state), [[{"text": "5 red caps"}]])
		self.assertEqual(len(outside_text.content_keys(state)), 1)
