"""Check the site-wide batch permission day counters."""

from unittest import TestCase
from unittest.mock import patch

import frappe

from jarvis.payment_calendar import read_log

DATE = "2031-05-01"
KLASS = "permission_batch:wiring"


def redis(*command):
	return frappe.cache.execute_command(*command)


class TestSiteCount(TestCase):
	def setUp(self):
		self.key = frappe.cache.make_key(f"jarvis:pcal:site:day:{DATE}:{KLASS}")
		redis("DEL", self.key)
		self.addCleanup(redis, "DEL", self.key)

	def test_it_returns_the_new_value_of_the_day_counter(self):
		self.assertEqual(
			[read_log.site_count(KLASS, DATE) for _ in range(3)],
			[1, 2, 3],
		)

	def test_the_counter_expires_with_the_company_day_counters(self):
		read_log.site_count(KLASS, DATE)
		self.assertEqual(redis("TTL", self.key), read_log.COUNTER_TTL_S)

	def test_every_call_renews_the_expiry(self):
		read_log.site_count(KLASS, DATE)
		redis("EXPIRE", self.key, 100)
		read_log.site_count(KLASS, DATE)
		self.assertEqual(redis("TTL", self.key), read_log.COUNTER_TTL_S)

	def test_a_class_and_a_day_each_have_their_own_counter(self):
		other_day, other_class = "2031-05-02", "permission_mismatch"
		keys = [
			frappe.cache.make_key(f"jarvis:pcal:site:day:{other_day}:{KLASS}"),
			frappe.cache.make_key(f"jarvis:pcal:site:day:{DATE}:{other_class}"),
		]
		for key in keys:
			redis("DEL", key)
			self.addCleanup(redis, "DEL", key)
		read_log.site_count(KLASS, DATE)
		self.assertEqual(read_log.site_count(KLASS, other_day), 1)
		self.assertEqual(read_log.site_count(other_class, DATE), 1)

	def test_the_key_is_site_level_under_the_calendar_prefix(self):
		read_log.site_count(KLASS, DATE)
		self.assertTrue(self.key.decode().split("jarvis:pcal:", 1)[1].startswith("site:day:"))
		self.assertEqual(redis("EXISTS", self.key), 1)

	def test_a_redis_error_propagates_to_the_caller(self):
		with (
			patch.object(frappe.cache, "execute_command", side_effect=ConnectionError("down")),
			self.assertRaises(ConnectionError),
		):
			read_log.site_count(KLASS, DATE)
