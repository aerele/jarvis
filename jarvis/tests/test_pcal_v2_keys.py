"""R1a-K0: the site-namespaced Redis key prefix of the open-item index (plan BN-17, BN-23).

Run: bench --site test_jarvis run-tests --module jarvis.tests.test_pcal_v2_keys
"""

import fnmatch
import re
from unittest import TestCase
from unittest.mock import patch

import frappe

from jarvis.payment_calendar.open_index import keys
from jarvis.payment_calendar.open_index.constants import REDIS_PREFIX

SAFE_KEY = re.compile(r"^[A-Za-z0-9_|:.\-]+$")
GLOB_CHARS = "*?[]\\"


class CompanyPrefixCase(TestCase):
	def test_same_company_same_prefix(self):
		self.assertEqual(keys.company_prefix("Acme Ltd"), keys.company_prefix("Acme Ltd"))

	def test_two_companies_differ(self):
		self.assertNotEqual(keys.company_prefix("Acme Ltd"), keys.company_prefix("Acme Ltd 2"))

	def test_two_sites_differ(self):
		first = keys.company_prefix("Acme Ltd")
		with patch.dict(frappe.local.conf, {"db_name": "_other_site_db"}):
			second = keys.company_prefix("Acme Ltd")
		self.assertNotEqual(first, second)

	def test_prefix_is_text_under_the_jarvis_namespace(self):
		prefix = keys.company_prefix("Acme Ltd")
		self.assertIsInstance(prefix, str)
		self.assertIn(REDIS_PREFIX, prefix)

	def test_works_without_encryption_key_and_never_writes_site_config(self):
		conf = {k: v for k, v in frappe.local.conf.items() if k != "encryption_key"}
		with (
			patch.object(frappe.local, "conf", frappe._dict(conf)),
			patch("frappe.installer.update_site_config") as update,
			patch("frappe.utils.password.get_encryption_key") as get_key,
		):
			prefix = keys.company_prefix("Acme Ltd")
			keys.key("Acme Ltd", "book", "2026-12")
		self.assertTrue(prefix)
		update.assert_not_called()
		get_key.assert_not_called()

	def test_hostile_company_name_gives_safe_prefix(self):
		for name in ("Ünï Ço 公司", "A B", "a:b", "a*", "a?[b]\\", "*", "a\nb", "a\x00b"):
			prefix = keys.company_prefix(name)
			self.assertRegex(prefix, SAFE_KEY, name)
			for char in GLOB_CHARS:
				self.assertNotIn(char, prefix, name)

	def test_scan_pattern_cannot_match_another_company(self):
		hostile = keys.company_prefix("*")
		victim = keys.key("Acme Ltd", "book", "2026-12")
		self.assertFalse(fnmatch.fnmatchcase(victim, hostile + ":*"))
		# One company's prefix is never the start of another company's prefix.
		names = ["a", "a:b", "a*", "A", "a b", "ab"]
		for one in names:
			for other in names:
				if one != other:
					self.assertFalse(
						keys.company_prefix(other).startswith(keys.company_prefix(one) + ":"), (one, other)
					)

	def test_empty_or_non_text_company_refused(self):
		for bad in ("", None, 5):
			with self.assertRaises(ValueError):
				keys.company_prefix(bad)


class KeyCase(TestCase):
	def test_joins_parts_under_prefix_with_colon(self):
		self.assertEqual(
			keys.key("Acme Ltd", "book", "2026-12"), keys.company_prefix("Acme Ltd") + ":book:2026-12"
		)

	def test_no_parts_is_the_prefix(self):
		self.assertEqual(keys.key("Acme Ltd"), keys.company_prefix("Acme Ltd"))

	def test_int_part_allowed(self):
		self.assertEqual(keys.key("Acme Ltd", "v", 42), keys.company_prefix("Acme Ltd") + ":v:42")

	def test_empty_part_refused(self):
		with self.assertRaises(ValueError):
			keys.key("Acme Ltd", "book", "")

	def test_separator_in_part_refused(self):
		with self.assertRaises(ValueError):
			keys.key("Acme Ltd", "book:other")

	def test_glob_whitespace_and_non_ascii_parts_refused(self):
		for bad in ("a*", "a?", "a[b]", "a\\b", "a b", "a\n", "é", "a|b", None, 1.5, True, b"x", -1):
			with self.assertRaises(ValueError, msg=repr(bad)):
				keys.key("Acme Ltd", bad)

	def test_key_is_safe(self):
		self.assertRegex(keys.key("Ünï:*", "a", "b-1.2_3"), SAFE_KEY)
