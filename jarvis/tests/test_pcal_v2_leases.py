"""Lease rule L uses Redis to check and change ownership in one step."""

from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe
from redis.exceptions import ConnectionError

from jarvis.payment_calendar import redis_slots
from jarvis.payment_calendar.v2 import leases


class LeaseCase(TestCase):
	def setUp(self):
		prefix = f"jarvis:pcal2:test:lease:{uuid4().hex}"
		self.keys = tuple(frappe.cache.make_key(f"{prefix}:{index}").decode() for index in range(3))
		self.redis = frappe.cache.execute_command
		self.addCleanup(self.redis, "DEL", *self.keys)

	def test_hold_renews_own(self):
		key = self.keys[0]
		self.assertTrue(redis_slots.claim(key, "owner", 60))
		self.assertTrue(leases.hold(key, "owner", 300))
		self.assertEqual(self.redis("GET", key), b"owner")
		self.assertGreater(self.redis("TTL", key), 60)

	def test_hold_reclaims_absent(self):
		key = self.keys[0]
		self.assertTrue(redis_slots.claim(key, "owner", 60))
		self.redis("DEL", key)
		self.assertTrue(leases.hold(key, "owner", 300))
		self.assertEqual(self.redis("GET", key), b"owner")
		self.assertGreater(self.redis("TTL", key), 0)
		with patch.object(frappe.cache, "eval", side_effect=ConnectionError):
			with self.assertRaises(ConnectionError):
				leases.hold(key, "owner", 300)

	def test_hold_ends_on_other_token(self):
		key = self.keys[0]
		self.assertTrue(redis_slots.claim(key, "other", 60))
		self.assertFalse(leases.hold(key, "owner", 300))
		self.assertEqual(self.redis("GET", key), b"other")
		self.assertLessEqual(self.redis("TTL", key), 60)

	def test_hold_any_prefers_own_then_free(self):
		first, second, third = self.keys
		self.assertTrue(redis_slots.claim(second, "owner", 60))
		self.assertTrue(redis_slots.claim(third, "other", 60))
		with patch.object(frappe.cache, "eval", wraps=frappe.cache.eval) as evaluate:
			self.assertEqual(leases.hold_any(self.keys, "owner", 300), second)
			evaluate.assert_called_once()
		self.assertIsNone(self.redis("GET", first))
		self.assertGreater(self.redis("TTL", second), 60)
		self.redis("DEL", second)
		self.assertEqual(leases.hold_any(self.keys, "owner", 300), first)
		self.assertEqual(self.redis("GET", first), b"owner")
		self.assertIsNone(self.redis("GET", second))
		self.assertTrue(redis_slots.claim(second, "other", 60))
		self.assertIsNone(leases.hold_any(self.keys, "new", 300))
		self.assertIsNone(leases.hold_any((), "new", 300))
		with patch.object(frappe.cache, "eval", side_effect=ConnectionError):
			with self.assertRaises(ConnectionError):
				leases.hold_any(self.keys, "owner", 300)
