"""Unit tests for jarvis.chat.canvas — the pure reference-removal/classification helpers.
A canvas that a reply names is never fetched (OD-10-9); the persist path is covered by
``test_canvas_not_fetched``.
"""

import unittest

from jarvis.chat import canvas
from jarvis.tests._gateway_fixtures import install_synthetic_runtime_profile

FIXED_LINE = "(A canvas was not shown.)"


def setUpModule():
	install_synthetic_runtime_profile()


class TestCanvasReferenceRemoval(unittest.TestCase):
	def test_container_path_links_stay_text(self):
		# An absolute container path is never a runtime reference form (accepted residue).
		for text in (
			"Here's the chart: [x](/srv/test-gateway/canvas/sales-this-month.svg)",
			"created [r](/srv/test-gateway/canvas/report.html)",
			"[overdue](/srv/test-gateway/canvas/charts/sales-orders-overdue-june-2026.html)",
			"Chart: [c](/srv/test-gateway/canvas/charts/a.html)",
		):
			with self.subTest(text=text):
				self.assertEqual(canvas.remove_canvas_references(text), (text, 0))

	def test_subdir_token_is_removed(self):
		self.assertEqual(canvas.remove_canvas_references("see canvas/a/b/c/deep.svg"), ("see", 1))
		self.assertEqual(canvas.remove_canvas_references("see canvas/charts/a.html now"), ("see now", 1))

	def test_pdf_image_excel_tokens_are_removed(self):
		self.assertEqual(canvas.remove_canvas_references("canvas/invoice.pdf"), (FIXED_LINE, 1))
		self.assertEqual(canvas.remove_canvas_references("canvas/chart.png done"), ("done", 1))
		self.assertEqual(canvas.remove_canvas_references("canvas/report.jpeg"), (FIXED_LINE, 1))
		self.assertEqual(canvas.remove_canvas_references("canvas/export.xlsx"), (FIXED_LINE, 1))

	def test_none_and_boundary(self):
		for text in (
			"no charts, 32,000 INR",
			"see /var/www/index.html",
			"canvas/foo.htmlx",
			"mycanvas/a.html",
		):
			with self.subTest(text=text):
				self.assertEqual(canvas.remove_canvas_references(text), (text, 0))
		self.assertEqual(canvas.remove_canvas_references(""), ("", 0))

	def test_every_reference_is_removed_with_no_cap(self):
		self.assertEqual(canvas.remove_canvas_references("canvas/a.svg canvas/a.svg"), (FIXED_LINE, 2))
		many = "Charts: " + " ".join(f"canvas/c{i}.png" for i in range(12)) + " ready"
		self.assertEqual(canvas.remove_canvas_references(many), ("Charts: ready", 12))

	def test_type_classification(self):
		self.assertEqual(canvas._type_for("foo.html"), "html")
		self.assertEqual(canvas._type_for("foo.htm"), "html")
		self.assertEqual(canvas._type_for("foo.svg"), "svg")
		self.assertEqual(canvas._type_for("foo.pdf"), "pdf")
		self.assertEqual(canvas._type_for("charts/foo.png"), "image")
		self.assertEqual(canvas._type_for("foo.JPEG"), "image")
		self.assertEqual(canvas._type_for("foo.xlsx"), "file")
		self.assertEqual(canvas._type_for("foo.csv"), "file")

	def test_title_from_filename_and_title_tag(self):
		self.assertEqual(canvas._title_for("charts/sales-this-month.svg", b"", "svg"), "Sales This Month")
		self.assertEqual(canvas._title_for("invoice.pdf", b"%PDF-1.7", "pdf"), "Invoice")
		self.assertEqual(canvas._title_for("x.html", b"<title>My Chart</title>", "html"), "My Chart")

	def test_http_base(self):
		self.assertEqual(canvas._http_base("ws://127.0.0.1:19002"), "http://127.0.0.1:19002")
		self.assertEqual(canvas._http_base("wss://host:443/"), "https://host:443")
		self.assertEqual(canvas._http_base(""), "")


if __name__ == "__main__":
	unittest.main()
