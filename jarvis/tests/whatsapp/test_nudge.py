"""Admin's nudge: a message is fetched at once, and a call that comes late is never lost."""

import threading
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from jarvis._redis_lock import LOCK_PREFIX
from jarvis.tests.whatsapp._real_site import skip_on_a_real_site
from jarvis.whatsapp import queue, sync
from jarvis.whatsapp.assistant import intake

SETTINGS_DT = "Jarvis WhatsApp Settings"
EMPTY = {"items": [], "next_seq": 0}


class TestNudge(IntegrationTestCase):
	def setUp(self):
		skip_on_a_real_site()
		self._forget()
		self.addCleanup(self._forget)
		self.addCleanup(self._disconnect)
		frappe.db.set_single_value(SETTINGS_DT, {"connected": 1, "cursor": 0})
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the job under test starts a new transaction

	def _disconnect(self):
		frappe.db.set_single_value(SETTINGS_DT, {"connected": 0, "cursor": 0})
		frappe.db.commit()  # the pull under test commits, so a rollback does not undo setUp

	def _forget(self):
		frappe.set_user("Administrator")
		queue.started(sync._NUDGED)
		frappe.cache().delete_value(sync._NUDGES_KEY)

	def _nudge(self) -> int:
		"""Jobs that one call from outside queues."""
		frappe.set_user("Guest")
		with patch("frappe.enqueue") as enqueue:
			self.assertEqual(sync.nudge(), {"ok": True})
		return enqueue.call_count

	def test_anyone_may_post_and_nothing_else(self):
		self.assertIn(sync.nudge, frappe.guest_methods)
		self.assertEqual(list(frappe.allowed_http_methods_for_whitelisted_func[sync.nudge]), ["POST"])

	def test_one_job_waits_and_the_next_call_after_it_starts_counts(self):
		self.assertEqual([self._nudge(), self._nudge()], [1, 0])
		with patch.object(sync.client, "pull_events", side_effect=lambda _c: self._during() or EMPTY):
			sync.pull_now()
		self.assertEqual(self.during, 1)

	def _during(self):
		self.during = self._nudge()

	def test_the_job_pulls_then_hands_the_messages_on(self):
		frappe.set_user("Guest")
		with (
			patch.object(sync.client, "pull_events", return_value=EMPTY) as pull,
			patch.object(intake, "queue_waiting") as hand_on,
		):
			sync.pull_now()
		self.assertEqual((pull.call_count, hand_on.call_count), (1, 1))
		self.assertEqual(frappe.session.user, "Administrator")

	def test_it_waits_for_a_running_pull_which_may_have_read_too_early(self):
		running = frappe.cache().lock(LOCK_PREFIX + sync._lock_name(), timeout=20, thread_local=False)
		self.assertTrue(running.acquire(blocking=False))
		with patch.object(sync.client, "pull_events", return_value=EMPTY) as pull:
			sync.pull()  # the cron does not wait
			self.assertEqual(pull.call_count, 0)
			threading.Timer(0.5, running.release).start()
			sync.pull(wait_s=10)
		self.assertEqual(pull.call_count, 1)

	def test_only_one_job_waits_behind_a_slow_pull(self):
		self.assertEqual(self._nudge(), 1)
		running = frappe.cache().lock(LOCK_PREFIX + sync._lock_name(), timeout=20, thread_local=False)
		self.assertTrue(running.acquire(blocking=False))
		self.addCleanup(frappe.cache().delete, LOCK_PREFIX + sync._lock_name())
		during = []

		def while_it_waits(name, **kwargs):
			during.append(self._nudge())
			return real(name, **{**kwargs, "blocking_timeout_s": 0.2})

		real = sync.redis_lock
		with (
			patch.object(sync, "redis_lock", side_effect=while_it_waits),
			patch.object(sync.client, "pull_events", return_value=EMPTY) as pull,
		):
			sync.pull_now()
		self.assertEqual((during, pull.call_count), ([0], 0))
		self.assertEqual(self._nudge(), 1)  # it gave up, so the next one counts again

	def test_after_the_wait_it_goes_on_from_the_cursor_the_other_pull_left(self):
		def other_pull_ends(name, **kwargs):
			with self.secondary_connection():
				frappe.db.set_single_value(SETTINGS_DT, "cursor", 7)
				frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the other pull's own save
			return real(name, **kwargs)

		real = sync.redis_lock
		with (
			patch.object(sync, "redis_lock", side_effect=other_pull_ends),
			patch.object(sync.client, "pull_events", return_value=EMPTY) as pull,
		):
			sync.pull_now()
		pull.assert_called_once_with(7)

	def test_a_site_that_was_disconnected_gives_the_mark_back(self):
		self.assertEqual(self._nudge(), 1)
		frappe.db.set_single_value(SETTINGS_DT, "connected", 0)
		sync.pull_now()
		frappe.db.set_single_value(SETTINGS_DT, "connected", 1)
		self.assertEqual(self._nudge(), 1)

	def test_a_flood_is_bounded(self):
		queued = 0
		for _ in range(sync.MAX_NUDGES_PER_MIN + 5):
			queued += self._nudge()
			queue.started(sync._NUDGED)
		self.assertEqual(queued, sync.MAX_NUDGES_PER_MIN)

	def test_no_job_without_a_number_or_without_redis_and_the_answer_is_the_same(self):
		frappe.db.set_single_value(SETTINGS_DT, "connected", 0)
		self.assertEqual(self._nudge(), 0)
		frappe.db.set_single_value(SETTINGS_DT, "connected", 1)
		with patch.object(sync, "_too_many_nudges", side_effect=ConnectionError("redis")):
			self.assertEqual(self._nudge(), 0)

	def test_a_job_that_could_not_be_queued_does_not_block_the_next(self):
		with patch("frappe.enqueue", side_effect=ConnectionError("redis")):
			self.assertEqual(sync.nudge(), {"ok": True})
		self.assertEqual(self._nudge(), 1)
