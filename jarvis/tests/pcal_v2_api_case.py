"""Shared setup for Payment Calendar v2 API tests."""

from unittest.mock import patch

import frappe

from jarvis.payment_calendar import read_log
from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.v2 import constants
from jarvis.tests.pcal_v2_jobs_in_test import JobsInTest


class V2ApiCase(JobsInTest):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.enterClassContext(patch.object(constants, "API_ENABLED", True))

	def setUp(self):
		super().setUp()
		self._pcal_actor = frappe.session.user
		metrics._reset_queue()
		self.addCleanup(metrics._reset_queue)

	def clear_alert_windows(self, kinds, company):
		digest = (
			read_log.company_digest_or(company, read_log.SITE_DIGEST) if company else read_log.SITE_DIGEST
		)
		for kind in kinds:
			frappe.cache.execute_command("DEL", read_log._window_key(f"pcal2:{kind}", digest))

	def assert_user_restored(self):
		self.assertEqual(frappe.session.user, self._pcal_actor)
