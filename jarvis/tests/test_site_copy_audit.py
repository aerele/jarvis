"""Tracker #8: a site-copy block, a failed Re-verify and an identity mismatch each leave
one row in the User activity report."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import foreign_session, policy, site_pin
from jarvis.exceptions import (
	AdminAuthError,
	AdminSiteIsCopyError,
	AdminUnreachableError,
	AdminValidationError,
	SiteIsCopyError,
)

SETTINGS = "Jarvis Settings"
EVENT = "Jarvis Activity Event"
KEY = "agent:main:dashboard:site-copy-audit"
VERIFY = "jarvis.admin_client.verify_site"


class TestSiteCopyAudit(FrappeTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.delete(EVENT)
		self._pin(paired_site="", pairing_blocked=0, pairing_blocked_reason="")

	def _pin(self, **values):
		frappe.db.set_single_value(SETTINGS, values, update_modified=False)

	def _drop_latch(self, user):
		latch = f"jarvis:site_copy_refused:{user}"
		frappe.cache().delete_value(latch)
		self.addCleanup(frappe.cache().delete_value, latch)

	def _rows(self):
		fields = ["event", "method", "label", "outcome", "code", "actor", "ref_name"]
		return frappe.get_all(EVENT, fields=fields, order_by="creation")

	def test_a_block_is_logged_once_and_never_names_the_other_site(self):
		self._pin(paired_site="erp.example.com")
		with self.assertRaises(SiteIsCopyError):
			site_pin.assert_not_copy()
		with self.assertRaises(AdminSiteIsCopyError):
			site_pin.assert_not_copy(admin=True)
		rows = self._rows()
		self.assertEqual(
			[(r.event, r.outcome, r.code, r.actor) for r in rows],
			[("denied_call", "denied", "site_is_copy", frappe.session.user)],
		)
		self.assertNotIn("erp.example.com", frappe.as_json(rows))

	def test_a_refused_message_is_logged_once_a_day_for_each_user(self):
		self._pin(paired_site="erp.example.com")
		for user in ("Administrator", "copy@example.com"):
			self._drop_latch(user)
			for _send in range(2):
				self.assertEqual(policy.validate_can_send(user), (False, "site_is_copy"))
		self.assertEqual(
			[(r.event, r.code, r.actor) for r in self._rows()],
			[
				("denied_call", "site_is_copy", "Administrator"),
				("denied_call", "site_is_copy", "copy@example.com"),
			],
		)

	def test_a_cache_error_still_refuses_the_message(self):
		self._pin(paired_site="erp.example.com")
		with patch("jarvis._cache_latch.claim_once", side_effect=ConnectionError):
			self.assertEqual(policy.validate_can_send("Administrator"), (False, "site_is_copy"))

	def test_the_paired_site_logs_nothing(self):
		self._pin(paired_site=frappe.local.site)
		site_pin.assert_not_copy()
		policy.validate_can_send("Administrator")
		self.assertEqual(self._rows(), [])

	def test_a_failed_activity_row_does_not_change_the_block(self):
		self._pin(paired_site="erp.example.com")
		with patch("frappe.db.savepoint", side_effect=RuntimeError), self.assertRaises(SiteIsCopyError):
			site_pin.assert_not_copy()
		self.assertEqual(frappe.db.get_single_value(SETTINGS, "pairing_blocked"), 1)
		self.assertEqual(self._rows(), [])

	def test_logging_without_a_session_does_not_raise(self):
		with patch.object(frappe.local, "session", None):
			site_pin.log_refusal("label", "site_is_copy")

	def test_the_daily_limit_survives_a_full_cache_clear(self):
		self._pin(paired_site="erp.example.com")
		self._drop_latch("Administrator")
		policy.validate_can_send("Administrator")
		frappe.clear_cache()
		policy.validate_can_send("Administrator")
		self.assertEqual(len(self._rows()), 1)

	def test_a_row_that_was_not_written_does_not_use_up_the_day(self):
		self._pin(paired_site="erp.example.com")
		self._drop_latch("Administrator")
		with patch("jarvis.activity_log.record", return_value=None):
			policy.validate_can_send("Administrator")
		policy.validate_can_send("Administrator")
		self.assertEqual(len(self._rows()), 1)

	def test_a_reverify_that_does_not_pass_says_why(self):
		cases = (
			({"return_value": {"proved": False}}, "denied", "not_verified"),
			({"side_effect": AdminAuthError("x")}, "denied", "not_verified"),
			({"side_effect": AdminValidationError("x")}, "denied", "not_verified"),
			({"side_effect": AdminUnreachableError("x")}, "failed", "unreachable"),
		)
		for answer, outcome, code in cases:
			frappe.db.delete(EVENT)
			with self.subTest(answer=answer), patch(VERIFY, **answer):
				self.assertFalse(site_pin.reverify()["proved"])
				self.assertEqual(
					[(r.method, r.outcome, r.code) for r in self._rows()],
					[("jarvis.chat.site_pin.reverify", outcome, code)],
				)

	def test_a_reverify_that_passes_adds_no_refusal(self):
		with patch(VERIFY, return_value={"proved": True}):
			self.assertTrue(site_pin.reverify()["proved"])
		self.assertEqual(self._rows(), [])

	def test_an_identity_mismatch_is_logged_once_a_day_without_the_session_key(self):
		throttle = f"{foreign_session._KEY_PREFIX}mismatch:{foreign_session._digest(KEY)}"
		frappe.cache().delete_value(throttle)
		self.addCleanup(frappe.cache().delete_value, throttle)
		with patch("frappe.enqueue"):
			self.assertTrue(foreign_session.record_instance_mismatch(KEY))
			self.assertFalse(foreign_session.record_instance_mismatch(KEY))
		rows = self._rows()
		self.assertEqual(
			[(r.event, r.outcome, r.code) for r in rows], [("foreign_session", "denied", "instance_mismatch")]
		)
		self.assertNotIn(KEY, frappe.as_json(rows))
