"""A chat file downloads byte for byte, whatever Frappe's text guess makes of it (tracker #120)."""

import base64
import json

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat.api import get_canvas
from jarvis.chat.shared_files import download

FILES = {
	"legacy.csv": "Müller;12\n".encode("cp1252"),
	"excel.csv": b"\xef\xbb\xbf" + "Größe,₹\n".encode(),  # Excel needs the BOM
	"table.parquet": b"PAR1" + bytes([200, 150, 210, 9, 60, 170]) + b"PAR1",
	"plain.txt": "hello ✓\n".encode(),
}


class TestFileDownloadBytes(FrappeTestCase):
	def _file(self, name, content):
		doc = frappe.get_doc({"doctype": "File", "file_name": name, "content": content, "is_private": 1})
		doc.insert(ignore_permissions=True)
		return frappe.get_doc("File", doc.name)  # a new doc: no cached content

	def test_a_shared_chat_file(self):
		for name, content in FILES.items():
			with self.subTest(name):
				download(self._file(name, content))
				self.assertEqual(frappe.local.response.filecontent, content)

	def test_the_owners_chat_file(self):
		conv = frappe.get_doc({"doctype": "Jarvis Conversation", "title": "download bytes"}).insert()
		for name, content in FILES.items():
			with self.subTest(name):
				doc = self._file(name, content)
				canvas = [{"name": name, "type": "file", "file_url": doc.file_url}]
				msg = frappe.get_doc(
					{
						"doctype": "Jarvis Chat Message",
						"conversation": conv.name,
						"seq": 1 + len(frappe.get_all("Jarvis Chat Message", {"conversation": conv.name})),
						"role": "assistant",
						"content": "x",
						"canvas": json.dumps(canvas),
					}
				).insert(ignore_permissions=True)
				url = get_canvas(msg.name)["data_url"]
				self.assertEqual(base64.b64decode(url.split(",", 1)[1]), content)
