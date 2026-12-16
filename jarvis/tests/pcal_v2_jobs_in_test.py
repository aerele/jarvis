"""Opt Payment Calendar tests into RQ wrappers while request triggers stay closed."""

from unittest.mock import patch

import frappe

from jarvis.payment_calendar.v2 import constants


class JobsInTest:
	def setUp(self):
		super().setUp()
		self.enterContext(patch.object(constants, "TRIGGERS_ENABLED", True))
		self.enterContext(
			patch.dict(frappe.flags, in_test=True, pcal_v2_jobs_in_test=True, pcal_v2_triggers_in_test=False)
		)
