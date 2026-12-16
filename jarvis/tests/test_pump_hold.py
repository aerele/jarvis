"""The relay pump holds new turns back while an image update holds the workspace.

The roll stops the gateway shortly after it sets the hold. A turn dispatched in that
window is cut off mid-answer; one held back goes out after the update."""

from unittest.mock import patch

import frappe

from jarvis.chat import pump
from jarvis.chat import turn_state as ts
from jarvis.tests.test_pump import MSG, TURN, _PumpTestCase


class TestPumpHoldDeferral(_PumpTestCase):
	def setUp(self):
		super().setUp()
		frappe.cache().delete_value(pump._HOLD_SEEN_KEY)

	def tearDown(self):
		frappe.cache().delete_value(pump._HOLD_SEEN_KEY)
		super().tearDown()

	def test_promote_reads_the_settings_hold_fresh(self):
		# The pump job outlives many slices: a cached read would miss a hold set after it.
		conv = self._mk_conv()
		self._mk_turn(conv, "pmp_hold_real", self._mk_msg(conv), "queued", version=0)
		deps = self._deps()
		ctx = self._make_ctx(deps, with_mux=False)
		# Prime both caches with "not held"; the hold below is written behind their back.
		frappe.db.get_single_value("Jarvis Settings", "maintenance_active")
		frappe.get_cached_value("Jarvis Settings", "Jarvis Settings", "maintenance_active")
		frappe.db.sql(
			"UPDATE `tabSingles` SET value='1' WHERE doctype='Jarvis Settings' AND field='maintenance_active'"
		)
		if not frappe.db.sql(
			"SELECT 1 FROM `tabSingles` WHERE doctype='Jarvis Settings' AND field='maintenance_active'"
		):
			frappe.db.sql(
				"INSERT INTO `tabSingles` (doctype, field, value) VALUES ('Jarvis Settings', 'maintenance_active', '1')"
			)
		frappe.db.commit()
		try:
			with patch("jarvis.maintenance_notice.enqueue_refresh"):
				self.assertEqual(pump._promote_queued(ctx), 0)
		finally:
			frappe.db.sql(
				"UPDATE `tabSingles` SET value='0' WHERE doctype='Jarvis Settings' AND field='maintenance_active'"
			)
			frappe.db.commit()
			frappe.clear_cache(doctype="Jarvis Settings")
		self.assertEqual(deps.dispatch_prepare.count, 0)
		self.assertEqual(self._state("pmp_hold_real"), "queued")

	def test_held_reserved_winner_is_left_alone(self):
		conv = self._mk_conv()
		self._mk_turn(conv, "pmp_hold_win", self._mk_msg(conv), "queued", version=1, reserved=1)
		deps = self._deps()
		ctx = self._make_ctx(deps, with_mux=False)
		with (
			patch.object(pump, "_hold_active", return_value=True),
			patch("jarvis.maintenance_notice.enqueue_refresh"),
		):
			self.assertEqual(pump._promote_queued(ctx), 0)
		self.assertEqual(deps.dispatch_prepare.count, 0, "no prepare for a held winner")
		self.assertEqual(self._state("pmp_hold_win"), "queued")
		self.assertEqual(int(self._val("pmp_hold_win", "reserved")), 1, "its credit is kept for the watchdog")

	def test_held_queued_turn_waits_then_goes_out_when_the_hold_lifts(self):
		conv = self._mk_conv()
		self._mk_turn(conv, "pmp_hold_q", self._mk_msg(conv), "queued", version=0)
		deps = self._deps()
		ctx = self._make_ctx(deps, with_mux=False)
		with (
			patch.object(pump, "_hold_active", return_value=True),
			patch("jarvis.maintenance_notice.enqueue_refresh") as refresh,
		):
			self.assertEqual(pump._promote_queued(ctx), 0)
			pump._promote_queued(ctx)
		self.assertEqual(deps.dispatch_prepare.count, 0, "no prepare while held")
		self.assertEqual(self._state("pmp_hold_q"), "queued")
		self.assertEqual(int(self._val("pmp_hold_q", "reserved")), 0, "no credit taken while held")
		self.assertEqual(refresh.call_count, 1, "one hold refresh per HOLD_REFRESH_S, off the slice")

		with patch.object(pump, "_hold_active", return_value=False):
			self.assertEqual(pump._promote_queued(ctx), 1)
		self.assertEqual(deps.dispatch_prepare.count, 1, "promoted once the hold lifts")

	def test_held_ready_turn_is_not_dispatched(self):
		conv = self._mk_conv()
		self._mk_turn(conv, "pmp_hold_r", self._mk_msg(conv), "ready", version=2)
		ctx = self._make_ctx(self._deps(), with_mux=False)
		ctx.hold_active = True
		with patch.object(pump, "_dispatch_one") as one:
			self.assertEqual(pump._dispatch_ready(ctx), 0)
		one.assert_not_called()
		self.assertEqual(self._state("pmp_hold_r"), "ready")

	def test_a_held_slice_counts_as_progress(self):
		# Otherwise the wedge detector flags a pump that waits out a hold as stuck.
		conv = self._mk_conv()
		self._mk_turn(conv, "pmp_hold_p", self._mk_msg(conv), "queued", version=0)
		ctx = self._make_ctx(self._deps(), with_mux=False)
		ctx.last_snapshot_mono = pump._monotonic()  # no capacity refresh due this slice
		seen = []
		with (
			patch.object(pump, "_hold_active", return_value=True),
			patch("jarvis.maintenance_notice.enqueue_refresh"),
			patch.object(pump, "_heartbeat_and_renew", side_effect=lambda c, p: seen.append(p)),
			patch.object(pump, "_cancel_sweep"),
			patch.object(pump, "_yield_wait_sweep"),
		):
			pump.drain_slice(ctx)
			ctx.runs["lane"] = object()  # an in-flight lane must still read stuck when nothing moves
			pump.drain_slice(ctx)
		self.assertEqual(seen, [True, False])

	def _watchdog(self):
		deps = pump.PumpDeps()
		deps.enqueue_pump_job = lambda *a, **k: None
		with patch.object(pump, "pump_configured", return_value=True):
			return pump.watchdog(deps=deps)

	def _old_ready(self, conv, run_id):
		amsg = self._mk_msg(conv, role="assistant", content="", streaming=1)
		self._mk_turn(conv, run_id, self._mk_msg(conv), "ready", version=2, assistant_message=amsg)
		frappe.db.set_value(
			TURN,
			run_id,
			"ready_at",
			frappe.utils.add_to_date(None, seconds=-(ts.QUEUED_MAX_AGE_S + 60)),
			update_modified=False,
		)
		frappe.db.commit()
		return amsg

	def _markers(self, conv):
		return frappe.get_all(MSG, filters={"conversation": conv, "error": ["is", "set"]}, pluck="error")

	def test_watchdog_cancels_a_ready_turn_held_too_long_with_the_update_copy(self):
		conv = self._mk_conv()
		amsg = self._old_ready(conv, "pmp_hold_old")
		old = frappe.utils.add_to_date(None, seconds=-(ts.QUEUED_MAX_AGE_S + 60))
		frappe.cache().set_value(pump._HOLD_SEEN_KEY, frappe.utils.get_datetime(old).isoformat())
		with patch.object(pump, "_hold_active", return_value=True):
			self._watchdog()
		self.assertEqual(self._state("pmp_hold_old"), "cancelled")
		self.assertEqual(int(frappe.db.get_value(MSG, amsg, "streaming")), 0, "spinner ended")
		self.assertIn(pump._HOLD_AGE_OUT_REASON, self._markers(conv))

	def test_a_new_hold_does_not_cancel_an_old_ready_turn_at_its_first_look(self):
		# A re-sent turn keeps its first ready_at: the wait counts from the hold's start.
		conv = self._mk_conv()
		self._old_ready(conv, "pmp_hold_fresh")
		with patch.object(pump, "_hold_active", return_value=True):
			self._watchdog()
		self.assertEqual(self._state("pmp_hold_fresh"), "ready")

	def test_the_hold_clock_keeps_its_first_look_across_looks(self):
		# The watchdog lives across many looks in one process: the first stamp must stick.
		first = pump._hold_seen_since(True)
		later = frappe.utils.add_to_date(first, seconds=600)
		with patch.object(frappe.utils, "now_datetime", return_value=later):
			self.assertEqual(pump._hold_seen_since(True), first)

	def test_watchdog_leaves_an_old_ready_turn_alone_without_a_hold(self):
		conv = self._mk_conv()
		self._old_ready(conv, "pmp_hold_nohold")
		with patch.object(pump, "_hold_active", return_value=False):
			self._watchdog()
		self.assertEqual(self._state("pmp_hold_nohold"), "ready")

	def test_queued_age_out_during_a_hold_says_why(self):
		conv = self._mk_conv()
		self._mk_turn(conv, "pmp_hold_age", self._mk_msg(conv), "queued", version=0)
		frappe.db.set_value(
			TURN,
			"pmp_hold_age",
			"enqueued_at",
			frappe.utils.add_to_date(None, seconds=-(ts.QUEUED_MAX_AGE_S + 60)),
			update_modified=False,
		)
		frappe.db.commit()
		with patch.object(pump, "_hold_active", return_value=True):
			self._watchdog()
		self.assertEqual(self._state("pmp_hold_age"), "cancelled")
		self.assertIn(pump._HOLD_AGE_OUT_REASON, self._markers(conv))
		self.assertNotIn(pump._AGE_OUT_REASON, self._markers(conv))
