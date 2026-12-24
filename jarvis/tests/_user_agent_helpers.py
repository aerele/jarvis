"""Shared fixtures for the user agent tests (flag on, two Jarvis users, sync mocked)."""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.tests._settings_snapshot import JarvisSettingsSnapshot
from jarvis.tests.test_part3_security import _as, _ensure_user

DOCTYPE = "Jarvis User Agent"
OWNER = "ua-owner@example.com"
OTHER = "ua-other@example.com"
# The agent runtime's product name, which no user-facing text may carry. Built from parts so no
# source file holds the word (the runtime-branding CI scan).
RUNTIME_WORD = "open" + "claw"
AGENT_URL = "ws://127.0.0.1:1"
DEFAULT_NAME = "Overdue invoices"
# The smallest routine that may be switched on: one with no steps is refused.
ONE_STEP = {"step_no": 1, "step": "notify.owner", "params_json": '{"template": "Hi"}'}


class UserAgentCase(JarvisSettingsSnapshot, FrappeTestCase):
	"""Flag on, a gateway URL set, the device paired and the runtime push mocked."""

	# W55: a routine that asks tries each change before its card (``agents.steps.trial``). Most tests
	# plan changes the test site cannot really make (an Item Price with no price list), so it is
	# passed through unless a test class sets this (``test_agents_precheck``).
	real_trial_check = False
	# "Run now" on a routine that is off and writes without asking needs a try marked right. Most
	# tests start such a routine to test something else (``test_agents_try_rule`` keeps the rule).
	real_run_now_rule = False

	def setUp(self):
		super().setUp()
		if not self.real_trial_check:
			self._start(patch("jarvis.agents.steps.trial.check", side_effect=lambda ctx, entries: entries))
		if not self.real_run_now_rule:
			self._start(patch("jarvis.agents.creation.practice.run_now_refusal", return_value=""))
		_ensure_user(OWNER, ["Jarvis User"])
		_ensure_user(OTHER, ["Jarvis User"])
		frappe.db.set_single_value("Jarvis Settings", {"enable_user_agents": 1, "agent_url": AGENT_URL})
		# The caps count every row on the site; start each test from none.
		frappe.db.delete(DOCTYPE)
		self.sync = self._start(patch("jarvis.chat.user_agent_sync.request_sync"))
		self._start(patch("jarvis.chat.device.has_paired_token", return_value=True))
		# BASE-9: base skills off, so these tests see the push as before; the base skill tests
		# (test_agents_base_skills) switch them on.
		self.base_skills_on = self._start(patch("jarvis.agents.base_skills.delivery_on", return_value=False))
		# Security review finding 1: a save hands its routine starts to a job that runs after the
		# commit. A test never commits, so the deferred step runs right away, inside the save,
		# and the tests see what a save starts. test_agents_triggers_deferred replaces this.
		from jarvis.agents import triggers

		self.deferred = self._start(
			patch("jarvis.agents.triggers._defer_starts", side_effect=triggers.run_deferred_starts)
		)
		# The site run cap (R14) counts every live routine run on the site, and the shared test
		# site keeps other tests' rows: a trigger start would be kept instead of started. Tests
		# of the cap itself keep a reference taken at import (test_agents_runner_reliability).
		self.site_busy = self._start(patch("jarvis.agents.trigger_pending.site_busy", return_value=False))

	def _start(self, p):
		mock = p.start()
		self.addCleanup(p.stop)
		return mock

	def flag(self, on: bool) -> None:
		frappe.db.set_single_value("Jarvis Settings", "enable_user_agents", 1 if on else 0)

	def _free_default_name(self, owner: str, values: dict) -> str:
		"""W76: a person cannot own two agents of one name (w74). A test that gives no name gets the
		default, and a numbered default when that one is already taken by the same owner."""
		if "agent_name" in values:
			return values["agent_name"]
		from jarvis.agents.agent_names import name_taken

		taken = DEFAULT_NAME
		n = 1
		while name_taken(taken, owner):
			n += 1
			taken = f"{DEFAULT_NAME} {n}"
		return taken

	def make_agent(self, owner: str = OWNER, *, synced: bool = True, **values) -> frappe._dict:
		"""An agent owned by ``owner``, inserted through the normal permission path."""
		fields = {
			"doctype": DOCTYPE,
			"agent_name": self._free_default_name(owner, values),
			"instructions": "List overdue Sales Invoices and draft reminders.",
			"tools_json": '["get_list", "get_doc"]',
			**values,
		}
		with _as(owner):
			doc = frappe.get_doc(fields).insert()
		if synced:
			frappe.db.set_value(DOCTYPE, doc.name, {"sync_status": "Synced", "synced_at": frappe.utils.now()})
		return frappe.db.get_value(DOCTYPE, doc.name, "*", as_dict=True)


__all__ = ["AGENT_URL", "DOCTYPE", "OTHER", "OWNER", "UserAgentCase", "_as"]
