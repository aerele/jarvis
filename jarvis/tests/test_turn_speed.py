"""Turn speed (2026-12-16): idle linger of the pump hop, the memo surviving cache clears,
and the enriched event going out before the invisible finalize effects."""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis import hooks
from jarvis.chat import finalize, pump
from jarvis.chat import turn_state as ts
from jarvis.tests.test_pump import _PumpTestCase


class TestModelMemoSurvivesCacheClear(FrappeTestCase):
	def test_memo_prefix_is_a_persistent_cache_key(self):
		"""The watchdog runs a full clear_cache every 5 min; a memo key outside
		persistent_cache_keys is wiped and every turn after it patches the model again."""
		from jarvis.chat import session_model_memo

		self.assertIn(session_model_memo.PREFIX, hooks.persistent_cache_keys)


class TestIdleLinger(_PumpTestCase):
	def _linger(self, seconds):
		return patch.object(frappe.conf, "get", side_effect=lambda k, d=None: seconds if k == "jarvis_pump_idle_linger_s" else d)

	def test_default_releases_at_once(self):
		ctx = self._make_ctx(self._deps(), with_mux=False)
		self.assertTrue(pump._idle_exit(ctx))

	def test_linger_holds_the_lease_then_releases(self):
		"""An idle hop with a linger keeps its lease (the next turn skips hop start-up),
		and still releases once the linger has passed."""
		ctx = self._make_ctx(self._deps(), with_mux=False)
		ctx.soft_deadline = pump._monotonic() + 1000
		with self._linger(5):
			self.assertFalse(pump._idle_exit(ctx))
			self.assertTrue(ts.lease_renew(self._target, ctx.epoch))
			ctx.idle_since -= 6
			self.assertTrue(pump._idle_exit(ctx))

	def test_linger_never_runs_into_the_soft_budget(self):
		"""A linger that would reach the soft budget would end in a handoff successor for an
		idle shard; it must release instead."""
		ctx = self._make_ctx(self._deps(), with_mux=False)
		ctx.soft_deadline = pump._monotonic() + 3
		with self._linger(30):
			self.assertTrue(pump._idle_exit(ctx))


class TestEnrichedBeforeInvisibleEffects(_PumpTestCase):
	def test_enriched_published_before_usage_runs(self):
		"""The usage effect polls the gateway for seconds; message:enriched must already be out."""
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		asst = self._mk_msg(conv, role="assistant", content="hi")
		rid = "pmp_spd_" + frappe.generate_hash(length=6)
		self._mk_turn(conv, rid, seed, "finalizing", version=1)
		frappe.db.set_value("Jarvis Chat Turn", rid, "assistant_message", asst, update_modified=False)
		ts.insert_required_effects(rid, list(ts.EFFECT_NAMES))
		frappe.db.commit()
		order = []
		runners = {n: (lambda ctx: None) for n in ts.EFFECT_NAMES}
		runners["usage"] = lambda ctx: order.append("usage")
		with (
			patch.dict(finalize._RUNNERS, runners),
			patch.object(finalize, "_publish_enriched", side_effect=lambda *a, **k: order.append("enriched") or True),
		):
			finalize.run_finalize(rid, self._target)
		self.assertEqual(order, ["enriched", "usage"])
