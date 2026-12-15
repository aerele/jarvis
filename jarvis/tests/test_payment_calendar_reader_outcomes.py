"""Check the shared Payment Calendar operational digests and Error Log window."""

from unittest import TestCase
from unittest.mock import patch

import frappe

from jarvis.payment_calendar import read_log
from jarvis.payment_calendar.errors import TIMEOUTS

COMPANY = "Outcome Test Company"
KEY = "k" * 44


class TestErrorLogWindow(TestCase):
	def setUp(self):
		self.operation = "r3-test-" + frappe.generate_hash(length=12)
		patcher = patch.object(frappe, "log_error")
		self.log_error = patcher.start()
		self.addCleanup(patcher.stop)
		key = frappe.cache.make_key(f"jarvis:pcal:errlog:{self.operation}:reader")
		self.addCleanup(frappe.cache.execute_command, "DEL", key)

	def test_a_job_timeout_while_claiming_the_window_stops_before_the_insert(self):
		for timeout in TIMEOUTS:
			with self.subTest(timeout.__name__):
				with patch.object(frappe.cache, "execute_command", side_effect=timeout("job deadline")):
					with self.assertRaises(timeout):
						read_log.error_log_once("T", "m", self.operation, "reader", when_cache_down=False)
		self.log_error.assert_not_called()

	def test_a_job_timeout_while_freeing_the_window_propagates(self):
		self.log_error.side_effect = RuntimeError("db blip")
		for timeout in TIMEOUTS:
			with self.subTest(timeout.__name__):

				def command(operation, *args):
					if operation == "DEL":
						raise timeout("job deadline")
					return True

				with patch.object(frappe.cache, "execute_command", side_effect=command):
					with self.assertRaises(timeout):
						read_log.error_log_once("T", "m", self.operation, "reader", when_cache_down=False)

	def test_a_failed_insert_frees_the_window_so_the_next_failure_writes_the_row(self):
		self.log_error.side_effect = RuntimeError("db blip")
		with self.assertRaises(RuntimeError):
			read_log.error_log_once("T", "m", self.operation, "reader", window=86_400, when_cache_down=False)
		self.log_error.side_effect = None
		read_log.error_log_once("T", "m", self.operation, "reader", window=86_400, when_cache_down=False)
		self.assertEqual(self.log_error.call_count, 2)
		# And now the window is closed again.
		read_log.error_log_once("T", "m", self.operation, "reader", window=86_400, when_cache_down=False)
		self.assertEqual(self.log_error.call_count, 2)


class TestOpsDigest(TestCase):
	def test_it_is_keyed_by_a_subkey_never_by_the_site_key_itself(self):
		import hashlib
		import hmac

		with patch.dict(frappe.conf, {"encryption_key": KEY}):
			subkey = hmac.new(KEY.encode(), b"pcal-ops", hashlib.sha256).digest()
			expected = hmac.new(subkey, COMPANY.encode(), hashlib.sha256).hexdigest()[:16]
			self.assertEqual(read_log.ops_digest(COMPANY), expected)
			self.assertEqual(read_log.company_digest(COMPANY), expected)
			direct = hmac.new(KEY.encode(), COMPANY.encode(), hashlib.sha256).hexdigest()[:16]
			self.assertNotEqual(read_log.ops_digest(COMPANY), direct)


class TestErrorLogOnceExtension(TestCase):
	def setUp(self):
		self.operation = "r3-test-" + frappe.generate_hash(length=12)
		patcher = patch.object(frappe, "log_error")
		self.log_error = patcher.start()
		self.addCleanup(patcher.stop)
		self.key = frappe.cache.make_key(f"jarvis:pcal:errlog:{self.operation}:Cls")
		self.addCleanup(frappe.cache.execute_command, "DEL", self.key)

	def test_the_window_is_the_key_ttl(self):
		read_log.error_log_once("t", "m", self.operation, "Cls", window=86_400)
		ttl = frappe.cache.execute_command("TTL", self.key)
		self.assertTrue(86_000 < ttl <= 86_400, ttl)

	def test_the_default_window_and_cache_down_rule_are_unchanged(self):
		with patch.object(frappe.cache, "execute_command", side_effect=ConnectionError):
			read_log.error_log_once("t", "m", self.operation, "Cls")
		self.assertEqual(self.log_error.call_count, 1)

	def test_the_digest_needs_a_key_and_never_makes_one(self):
		with patch.dict(frappe.conf, {"encryption_key": ""}), self.assertRaises(RuntimeError):
			read_log.ops_digest("x")
