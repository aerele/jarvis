"""Security review of the routine start code (w12): the fixes, on the real start path.

Built on ``KindsCase``: the real receiver, ``triggers._start``, ``runner.start`` and the Run
rows; only the job's commit and enqueue and the entitlement lookup are patched, and the site
run cap is held off (``UserAgentCase``)."""

from __future__ import annotations

import frappe

from jarvis.agents import api_routines, trigger_pending, trigger_webhook
from jarvis.tests._user_agent_helpers import OWNER, _as
from jarvis.tests.test_agents_trigger_kinds import KindsCase

ROUTINE = "Jarvis Routine"
RUN = "Jarvis Routine Run"
PENDING = "Jarvis Routine Pending"


class TestNewSecretDropsWaitingCalls(KindsCase):
	"""Finding 1: a call the old secret let in never starts after the owner made a new one."""

	def busy_with_a_kept_call(self) -> tuple[str, str, str]:
		"""A web call routine with one queued run (its job not begun) and one kept call."""
		name, secret = self.webhook_routine()
		self.assertEqual(self.call(name, secret, {"email": "first@x.y"})[1], 202)
		self.assertEqual(self.call(name, secret, {"email": "second@x.y"})[1], 202)  # kept: busy
		runs = self.runs(name)
		self.assertEqual([r.status for r in runs], ["queued"])
		self.assertEqual(trigger_pending.count(name), 1)
		return name, secret, runs[0].name

	def test_a_new_secret_drops_the_kept_call_and_stops_the_queued_run(self):
		name, _old, queued = self.busy_with_a_kept_call()
		with _as(OWNER):
			api_routines.make_routine_secret(name)
		self.assertEqual(trigger_pending.count(name), 0)
		self.assertEqual(frappe.db.get_value(RUN, queued, "status"), "stopped")
		# The job of the stopped run starts nothing, and the drain has nothing to start.
		self.finish(queued)
		trigger_pending.drain()
		self.assertEqual([r.status for r in self.runs(name)], ["stopped"])

	def test_another_routines_kept_call_is_untouched(self):
		name, _old, _queued = self.busy_with_a_kept_call()
		other, _other_old, other_queued = self.busy_with_a_kept_call()
		with _as(OWNER):
			trigger_webhook.make_webhook_secret(name)
		self.assertEqual(trigger_pending.count(name), 0)
		self.assertEqual(trigger_pending.count(other), 1)
		self.assertEqual(frappe.db.get_value(RUN, other_queued, "status"), "queued")
