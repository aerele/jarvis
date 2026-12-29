"""Which messages mention the assistant."""

import unicodedata

from frappe.tests.utils import FrappeTestCase

from jarvis.whatsapp.assistant.names import mentions


class TestMentions(FrappeTestCase):
	def _check(self, name, texts, expected):
		for text in texts:
			with self.subTest(name=name, text=text):
				self.assertIs(mentions(text, [name]), expected)

	def test_the_name_as_a_word(self):
		hits = (
			"Priya, draft this",
			"draft this priya",
			"PRIYA!",
			"@Priya: hi",
			"ok (priya)",
			"hi\nPriya\n",
			"Priya's",
		)
		self._check("Priya", hits, True)

	def test_the_name_inside_another_word(self):
		self._check(
			"Priya", ("Priyanka called", "Supriya paid", "priya_2", "priya2", "Priyá", "", None), False
		)

	def test_a_later_match_counts_after_one_inside_a_word(self):
		self.assertTrue(mentions("Priyanka and Priya", ["Priya"]))

	def test_tamil(self):
		self._check("பிரியா", ("பிரியா, இதை செய்", "வணக்கம் பிரியா!"), True)
		# Ends in a vowel sign (a combining mark), which must not count as the end of the word.
		self._check("பிரிய", ("பிரியா வந்தாள்",), False)
		self._check("பிரியா", ("பிரியாவிடம் கேள்",), False)

	def test_other_combining_scripts(self):
		self._check("प्रिय", ("प्रिया आई",), False)
		self._check("प्रिया", ("प्रिया, बिल बनाओ",), True)
		self._check("क", ("क\u200dष",), False)

	def test_composed_and_decomposed_text_are_equal(self):
		self.assertTrue(mentions(unicodedata.normalize("NFD", "Hi José!"), ["josé"]))
		self.assertTrue(mentions("STRASSE bill", ["straße"]))

	def test_names_with_spaces_and_symbols(self):
		self._check("Priya R.", ("ask priya  r. now",), True)
		self.assertFalse(mentions("anything", ["", "  "]))
		self.assertFalse(mentions("anything", []))
