"""Hosted-embed marker support in the chat canvas reference removal.

agent 2026.6+ teaches the model to publish rich HTML as hosted canvas documents referenced by
``[embed ref="<id>" /]`` markers (or an explicit canvas url). A canvas that a reply names is never
fetched (OD-10-9), so these markers are removed from the stored reply and nothing else changes.
"""

from frappe.tests.utils import FrappeTestCase

from jarvis.chat.canvas import remove_canvas_references
from jarvis.tests._gateway_fixtures import install_synthetic_runtime_profile


def setUpModule():
	install_synthetic_runtime_profile()


class TestCanvasEmbedRemoval(FrappeTestCase):
	def test_embed_ref_marker_removed(self):
		text = 'Done.\n\n[embed ref="sales-dash-abc123" title="Sales" height="720" /]'
		self.assertEqual(remove_canvas_references(text), ("Done.\n\n", 1))

	def test_embed_url_form_removed_without_residue(self):
		text = 'Done [embed url="/__test_gateway__/canvas/documents/cv_9/index.html" title="X" /] end'
		out, count = remove_canvas_references(text)
		self.assertEqual((out, count), ("Done end", 1))
		self.assertNotIn("cv_9", out)

	def test_plain_path_and_embed_in_one_reply(self):
		text = 'See canvas/charts/foo.html and again canvas/charts/foo.html plus [embed ref="bar" /]'
		self.assertEqual(remove_canvas_references(text), ("See and again plus", 3))

	def test_single_quoted_ref(self):
		self.assertEqual(remove_canvas_references("[embed ref='q-1' /]"), ("(A canvas was not shown.)", 1))

	def test_no_cap(self):
		text = "\n".join(f'[embed ref="d{i}" /]' for i in range(12)) + "\nend"
		self.assertEqual(remove_canvas_references(text), ("\n" * 11 + "\nend", 12))

	def test_unrelated_brackets_stay(self):
		text = "[link](https://example.com) and [note] and [embedded]"
		self.assertEqual(remove_canvas_references(text), (text, 0))


class TestCanvasPathTraversal(FrappeTestCase):
	def test_dotdot_names_are_removed_not_fetched(self):
		# Nothing is fetched any more, so a traversal name is only text that is removed.
		self.assertEqual(remove_canvas_references("see canvas/../../etc/passwd.html now"), ("see now", 1))
		self.assertEqual(remove_canvas_references("canvas/charts/../../secret.html done"), ("done", 1))

	def test_legit_subdir_is_removed(self):
		self.assertEqual(
			remove_canvas_references("canvas/charts/sales.html"), ("(A canvas was not shown.)", 1)
		)
