"""Tests for jarvis.chat.admission - Phase-0 durable admission control (WP-0).

Covers every acceptance check in the WP-0 direction brief:

* Two simultaneous sends at cap 1 -> exactly one dispatching, one queued
  (threaded, barrier-synchronized, real DB row locks).
* Promotion on terminal within the same request cycle (no sweep).
* Burst of 6 at cap 4 -> 4 dispatch / 2 queue; cancel renumbers positions.
* Continuation (confirm path) at cap queues, does NOT bypass admission (R-7).
* All four _dispatch_turn callers gated (send / retry / orphan / macro).
* Reservation expiry: a lost enqueue is returned to dispatchable by the sweep.
* Dual-signal coexistence: a legacy fresh-streaming Message counts as inflight.
* Flag OFF -> byte-identical legacy behavior (no Turn rows, no gating).
* Background floor: interactive holds at most ceiling-1 when background queued.

Tests run as a dedicated fixture user and clean up their own Turn / Pump /
Conversation rows. Cap is controlled by patching admission._max_inflight
(process-wide, so child threads see it too); real dispatch is stubbed by
patching jarvis.chat.api._dispatch_turn so no RQ jobs are enqueued.
"""

import json
import re
import threading
import time
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import admission, pump
from jarvis.chat import api as chat_api
from jarvis.tests._write_conflicts import set_value_conflict

CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
TURN = "Jarvis Chat Turn"
PUMP = "Jarvis Relay Pump"
TEST_USER = "jarvis-admission-test@example.com"


def _logged(logger, level: str = "info") -> dict:
	"""The fields of the last log line at ``level``, as {key: value}."""
	call = getattr(logger.return_value, level).call_args
	return dict(zip(re.findall(r"(\w+)=%s", call.args[0]), call.args[1:], strict=True))


def _ensure_test_user(user: str = TEST_USER) -> None:
	if frappe.db.exists("User", user):
		return
	doc = frappe.get_doc(
		{
			"doctype": "User",
			"email": user,
			"first_name": "Admission",
			"last_name": "Test",
			"enabled": 1,
			"send_welcome_email": 0,
			"user_type": "System User",
		}
	)
	doc.insert(ignore_permissions=True)
	doc.add_roles("System Manager", "Jarvis User")
	frappe.db.commit()


def _cleanup(user: str = TEST_USER) -> None:
	for name in frappe.get_all(CONV, filters={"owner": user}, pluck="name"):
		frappe.db.delete(TURN, {"conversation": name})
		frappe.db.delete(MSG, {"conversation": name})
		frappe.delete_doc(CONV, name, ignore_permissions=True, force=True)
	# Phase-0 admission is a SITE-WIDE single-shard mechanism, so its counts see
	# ALL non-terminal Turn rows and ALL fresh-streaming placeholders on the whole
	# site - not just this test user's. A stray abandoned `dispatching` row from
	# real dev traffic, or a fresh-streaming placeholder left by another test
	# module within the 180s window, would inflate _shard_inflight /
	# _shard_queued_depth (and the sweep summaries) and make the cap-sensitive
	# tests flaky (turns that should dispatch stay queued). Establish a clean shard
	# baseline: drop stray non-terminal Turn rows and age stray fresh-streaming
	# placeholders out of the freshness window. Safe on the dedicated test site -
	# these are abandoned rows the sweep would settle anyway; no conversation or
	# message CONTENT is touched (only a streaming placeholder's `modified` stamp).
	frappe.db.delete(TURN, {"state": ["in", ("queued", "dispatching")]})
	stale = frappe.utils.add_to_date(None, seconds=-(admission._INFLIGHT_FRESH_SECONDS + 600))
	frappe.db.sql(
		"""UPDATE `tabJarvis Chat Message`
		SET modified=%(old)s
		WHERE role='assistant' AND streaming=1 AND recovering=0 AND modified > %(fresh)s""",
		{"old": stale, "fresh": admission._fresh_cutoff()},
	)
	frappe.db.commit()


class _AdmissionTestCase(FrappeTestCase):
	def setUp(self):
		_ensure_test_user()
		self._orig_user = frappe.session.user
		frappe.set_user(TEST_USER)
		_cleanup()
		# Force the flag ON for THIS suite regardless of the site's setting, so
		# the ON-behavior tests are deterministic even when run on a flag-OFF site.
		self._flag_patch = patch.dict(frappe.local.conf, {admission.FLAG: 1})
		self._flag_patch.start()
		self.assertTrue(admission.admission_enabled())
		# Pin the Relay Pump OFF at the FUNCTION seam for the whole Phase-0 suite. Since
		# the default-ON pump inversion, an ABSENT `jarvis_pump_enabled` means the pump
		# OWNS dispatch (accept_or_queue takes the pump branch — turns stay `queued`,
		# promote/sweep step back), which would break these legacy-admission assertions.
		# We patch the flag FUNCTIONS (module-level, so the value is visible in the
		# worker THREADS the concurrency tests spawn — a patch.dict on the thread-local
		# `frappe.local.conf` would not be), not the conf key.
		self._pump_off_patches = [
			patch.object(pump, "pump_mode_active", return_value=False),
			patch.object(pump, "pump_configured", return_value=False),
			# CDX-21 (Residual A): promote_next/sweep/cancel-wake now gate on the row-authoritative
			# ``pump_lifecycle_configured`` (not the config-based ``pump_configured``). Pin it OFF for
			# the whole Phase-0 suite so those owner decisions run as legacy/Phase-0 here.
			patch.object(pump, "pump_lifecycle_configured", return_value=False),
			patch.object(pump, "pump_draining", return_value=False),
			# CDX-21 sweep note: accept_or_queue now derives pump_mode + machine_active from ONE
			# row read via transport_predicates_from_row (instead of pump_mode_active/pump_configured
			# each re-reading the row). Pin it to the pump-OFF / phase-0 shape for this suite so the
			# row's real value (patterntest ships transport_mode='pump') doesn't flip these
			# legacy-admission tests into the pump branch.
			patch.object(
				pump,
				"transport_predicates_from_row",
				return_value={"mode": "legacy", "pump_active": False, "configured": False},
			),
		]
		for p in self._pump_off_patches:
			p.start()
		admission._ensure_control_row(admission.DEFAULT_RELAY_TARGET)

	def tearDown(self):
		for p in self._pump_off_patches:
			p.stop()
		self._flag_patch.stop()
		_cleanup()
		frappe.set_user(self._orig_user)

	# ---- helpers ----------------------------------------------------------- #

	def _mk_conv(self) -> str:
		doc = frappe.get_doc({"doctype": CONV, "title": "New chat", "status": "Active"})
		doc.flags.ignore_permissions = True
		doc.insert()
		frappe.db.commit()
		return doc.name

	def _mk_msg(self, conv: str, seq: int, role: str = "user", content: str = "hi", **extra) -> str:
		doc = frappe.get_doc(
			{"doctype": MSG, "conversation": conv, "seq": seq, "role": role, "content": content, **extra}
		)
		doc.flags.ignore_permissions = True
		doc.insert()
		frappe.db.commit()
		return doc.name

	def _accept(self, conv: str, run_id: str, seed: str, turn_class: str = "interactive", calls=None):
		return admission.accept_or_queue(
			conversation=conv,
			run_id=run_id,
			seed_message=seed,
			turn_class=turn_class,
			dispatch=(lambda: calls.append(run_id)) if calls is not None else (lambda: None),
		)

	def _state(self, run_id: str) -> str:
		return frappe.db.get_value(TURN, run_id, "state")

	def _insert_turn(self, conv: str, run_id: str, seed: str, state: str, **extra) -> None:
		row = {
			"doctype": TURN,
			"run_id": run_id,
			"conversation": conv,
			"relay_target_id": admission.DEFAULT_RELAY_TARGET,
			"turn_class": "interactive",
			"state": state,
			"version": 1 if state != "queued" else 0,
			"seed_message": seed,
			"enqueued_at": frappe.utils.now(),
		}
		row.update(extra)
		frappe.get_doc(row).insert(ignore_permissions=True)
		frappe.db.commit()


# --------------------------------------------------------------------------- #


class TestAcceptOrQueueBasics(_AdmissionTestCase):
	def test_single_send_dispatches(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		calls = []
		with patch.object(admission, "_max_inflight", return_value=4):
			res = self._accept(conv, "run1", seed, calls=calls)
		self.assertTrue(res["ok"])
		self.assertTrue(res["dispatched"])
		self.assertEqual(self._state("run1"), "dispatching")
		self.assertEqual(calls, ["run1"])  # dispatch fired exactly once
		row = frappe.db.get_value(TURN, "run1", ["reserved", "seed_message"], as_dict=True)
		self.assertEqual(row["reserved"], 1)
		self.assertEqual(row["seed_message"], seed)

	def test_second_send_same_conversation_queues(self):
		conv = self._mk_conv()
		s1 = self._mk_msg(conv, 1)
		s2 = self._mk_msg(conv, 2)
		with patch.object(admission, "_max_inflight", return_value=4):
			self._accept(conv, "run1", s1)
			res = self._accept(conv, "run2", s2)
		# Single-flight: even with shard capacity, a second turn on the SAME
		# conversation queues behind the first.
		self.assertFalse(res["dispatched"])
		self.assertEqual(self._state("run2"), "queued")
		self.assertEqual(res["queued_position"], 1)

	def test_duplicate_run_id_is_idempotent(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		with patch.object(admission, "_max_inflight", return_value=4):
			self._accept(conv, "dup", seed)
			res = self._accept(conv, "dup", seed)
		self.assertTrue(res.get("duplicate"))
		self.assertEqual(frappe.db.count(TURN, {"run_id": "dup"}), 1)

	def test_seed_insert_branch_writes_the_callers_origin(self):
		"""P0a: the WP-1 seed branch is a guarded server writer stamping the caller's origin."""
		conv = self._mk_conv()
		with patch.object(admission, "_max_inflight", return_value=4):
			res = admission.accept_or_queue(
				conversation=conv,
				run_id="seedrun",
				seed_message=None,
				seed_content="seeded",
				seed_origin="system",
				dispatch=lambda: None,
			)
		self.assertTrue(res["ok"])
		seed = frappe.db.get_value(TURN, "seedrun", "seed_message")
		row = frappe.db.get_value(MSG, seed, ["content", "origin"], as_dict=True)
		self.assertEqual((row.content, row.origin), ("seeded", "system"))

	def test_seed_insert_branch_requires_an_origin(self):
		conv = self._mk_conv()
		with self.assertRaises(ValueError):
			admission.accept_or_queue(
				conversation=conv,
				run_id="seedrun-noorigin",
				seed_message=None,
				seed_content="seeded",
				dispatch=lambda: None,
			)
		self.assertFalse(frappe.db.exists(TURN, "seedrun-noorigin"))
		self.assertFalse(frappe.db.exists(MSG, {"conversation": conv}))


class TestCompactionQueuesInsteadOfRejects(_AdmissionTestCase):
	"""A compacting conversation is not a hard reject in admission - it is the
	same "busy" signal a live turn or a recovering turn already is:
	``_conv_legacy_busy`` -> ``api._conversation_busy`` returns True while
	``compaction.is_compacting`` (see api.py), so accept queues instead of
	dispatching and ``_pick_next``'s ``eligible()`` skips it on promotion until
	the lock clears. The front door (send_message / retry_message) is what
	actually refuses a compacting send to the user; this class covers the
	machine's own queue-then-promote-later behavior."""

	def test_accept_or_queue_queues_while_compacting(self):
		conv = self._mk_conv()
		frappe.db.set_value(
			CONV, conv, "compacting_since", frappe.utils.now_datetime(), update_modified=False
		)
		seed = self._mk_msg(conv, 1)
		calls = []
		with patch.object(admission, "_max_inflight", return_value=4):
			res = self._accept(conv, "compact-run", seed, calls=calls)
		self.assertTrue(res["ok"])
		self.assertFalse(res["dispatched"], "must not dispatch onto the transcript a compaction is rewriting")
		self.assertIsNotNone(res["queued_position"])
		self.assertEqual(self._state("compact-run"), "queued")
		self.assertEqual(calls, [], "no dispatch fired for a queued (not rejected) turn")

	def test_promote_next_skips_while_compacting_then_promotes_once_cleared(self):
		conv = self._mk_conv()
		frappe.db.set_value(
			CONV, conv, "compacting_since", frappe.utils.now_datetime(), update_modified=False
		)
		seed = self._mk_msg(conv, 1)
		self._insert_turn(conv, "queued1", seed, "queued")
		dispatched = []
		with (
			patch.object(admission, "_max_inflight", return_value=4),
			patch.object(
				chat_api, "_dispatch_turn", side_effect=lambda *a, **k: dispatched.append(a[0]["run_id"])
			),
		):
			# Blocked while the lock is fresh.
			admission.promote_next(admission.DEFAULT_RELAY_TARGET)
			self.assertEqual(self._state("queued1"), "queued", "not promoted while compacting")
			self.assertEqual(dispatched, [])
			# The lock clears (compaction finished) - the next sweep promotes it.
			frappe.db.set_value(CONV, conv, "compacting_since", None, update_modified=False)
			frappe.db.commit()
			admission.promote_next(admission.DEFAULT_RELAY_TARGET)
		self.assertEqual(self._state("queued1"), "dispatching", "promoted once the lock cleared")
		self.assertEqual(dispatched, ["queued1"], "dispatched exactly once")


class TestSimultaneousSendsCASRace(_AdmissionTestCase):
	def test_two_simultaneous_sends_cap_one(self):
		"""Barrier-synchronized threads, real separate DB connections, cap 1:
		exactly one dispatching + one queued position 1 (no double-admit)."""
		conv = self._mk_conv()
		s1 = self._mk_msg(conv, 1)
		s2 = self._mk_msg(conv, 2)
		site = frappe.local.site
		barrier = threading.Barrier(2)
		results: dict[str, dict] = {}
		errors: list = []

		def worker(run_id: str, seed: str):
			frappe.init(site=site)
			frappe.connect()
			frappe.set_user(TEST_USER)
			# The main-thread setUp pins admission ON with a patch.dict on
			# ``frappe.local.conf``, but that is THREAD-LOCAL and does NOT reach this
			# freshly ``frappe.init``'d worker (the pump-off patches DO — they are
			# module-level function patches). patterntest's site_config ambiently ships
			# ``jarvis_phase0_admission_enabled=1`` so the thread still saw admission ON;
			# a fresh CI ``test_site`` does not, so the thread took the legacy fallback
			# (no Turn row) and the state sort hit two Nones. Set the flag in-thread —
			# mirrors ``TestCutoverDbAuthoritativeMode.sender_worker`` — so
			# ``admission_enabled()`` is ON here regardless of the site's config.
			frappe.local.conf[admission.FLAG] = 1
			try:
				barrier.wait(timeout=10)
				results[run_id] = admission.accept_or_queue(
					conversation=conv,
					run_id=run_id,
					seed_message=seed,
					turn_class="interactive",
					dispatch=lambda: None,
				)
			except Exception as e:
				errors.append(e)
			finally:
				try:
					frappe.db.commit()
				finally:
					frappe.destroy()

		with patch.object(admission, "_max_inflight", return_value=1):
			t1 = threading.Thread(target=worker, args=("A", s1))
			t2 = threading.Thread(target=worker, args=("B", s2))
			t1.start()
			t2.start()
			t1.join(timeout=20)
			t2.join(timeout=20)

		self.assertEqual(errors, [], f"worker error: {errors}")
		states = sorted(frappe.db.get_value(TURN, r, "state") for r in ("A", "B"))
		self.assertEqual(states, ["dispatching", "queued"], "exactly one dispatching, one queued")
		# The queued one reports position 1.
		queued = next(r for r in ("A", "B") if frappe.db.get_value(TURN, r, "state") == "queued")
		self.assertEqual(admission._position_of(queued, admission.DEFAULT_RELAY_TARGET), 1)


class TestPromotionOnTerminal(_AdmissionTestCase):
	def test_terminal_promotes_next_in_same_cycle(self):
		conv_a = self._mk_conv()
		conv_b = self._mk_conv()
		sa = self._mk_msg(conv_a, 1)
		sb = self._mk_msg(conv_b, 1)
		dispatched = []
		with (
			patch.object(admission, "_max_inflight", return_value=1),
			patch.object(
				chat_api, "_dispatch_turn", side_effect=lambda *a, **k: dispatched.append(a[0]["run_id"])
			),
		):
			self._accept(conv_a, "A", sa)  # dispatches (cap 1)
			res_b = self._accept(conv_b, "B", sb)  # queues (shard full)
			self.assertFalse(res_b["dispatched"])
			self.assertEqual(self._state("B"), "queued")
			# Terminal on A -> B promoted within THIS call (no sweep).
			admission.settle_turn("A", "done")
		self.assertEqual(self._state("A"), "done")
		self.assertEqual(self._state("B"), "dispatching")
		self.assertIn("B", dispatched)


class TestBurstAndCancel(_AdmissionTestCase):
	def test_burst_six_at_cap_four_positions_and_cancel(self):
		convs = [self._mk_conv() for _ in range(6)]
		seeds = [self._mk_msg(c, 1) for c in convs]
		runs = [f"r{i}" for i in range(6)]
		with patch.object(admission, "_max_inflight", return_value=4):
			results = [self._accept(convs[i], runs[i], seeds[i]) for i in range(6)]
		dispatched = [runs[i] for i in range(6) if results[i]["dispatched"]]
		queued = [runs[i] for i in range(6) if not results[i]["dispatched"]]
		self.assertEqual(len(dispatched), 4, "4 dispatch at cap 4")
		self.assertEqual(len(queued), 2, "2 queue")
		# Positions 1 and 2 (FIFO).
		self.assertEqual(results[4]["queued_position"], 1)
		self.assertEqual(results[5]["queued_position"], 2)
		# Cancel the position-1 queued turn -> the other becomes position 1.
		with patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None):
			out = admission.cancel_queued_turn(runs[4])
		self.assertTrue(out["ok"])
		self.assertEqual(self._state(runs[4]), "cancelled")
		self.assertEqual(admission._position_of(runs[5], admission.DEFAULT_RELAY_TARGET), 1)


class TestContinuationNoBypass(_AdmissionTestCase):
	def test_continuation_queues_at_cap_and_does_not_bypass(self):
		"""R-7: enqueue_continuation routes through admission. At cap, the
		continuation becomes a durable queued turn instead of a privileged
		bypass that runs concurrently."""
		conv = self._mk_conv()
		s1 = self._mk_msg(conv, 1)
		dispatched = []
		with (
			patch.object(admission, "_max_inflight", return_value=1),
			patch.object(
				chat_api, "_dispatch_turn", side_effect=lambda *a, **k: dispatched.append(a[0]["run_id"])
			),
		):
			# Occupy the single credit with a live turn on this conversation.
			self._accept(conv, "live", s1)
			self.assertEqual(self._state("live"), "dispatching")
			# A confirm continuation now must queue (not bypass).
			out = chat_api.enqueue_continuation(conv, "created ORD-001")
		run_id = out["run_id"]
		self.assertEqual(self._state(run_id), "queued")
		# It never dispatched while the live turn holds the credit.
		self.assertNotIn(run_id, dispatched)


class TestFourCallersGated(_AdmissionTestCase):
	def test_send_message_creates_turn(self):
		conv = self._mk_conv()
		with patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None):
			res = chat_api.send_message(conversation=conv, message="hello there")
		self.assertTrue(res["ok"])
		self.assertTrue(frappe.db.exists(TURN, res["run_id"]))
		self.assertEqual(frappe.db.get_value(TURN, res["run_id"], "turn_class"), "interactive")

	def test_retry_message_creates_turn_reusing_seed(self):
		conv = self._mk_conv()
		u = self._mk_msg(conv, 1, role="user", content="do it")
		a = self._mk_msg(conv, 2, role="assistant", content="", error="boom")
		with patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None):
			res = chat_api.retry_message(a)
		self.assertTrue(res["ok"])
		self.assertTrue(frappe.db.exists(TURN, res["run_id"]))
		# OAR-3: retry reuses the EXISTING user message; no new user row.
		self.assertEqual(frappe.db.get_value(TURN, res["run_id"], "seed_message"), u)
		self.assertEqual(frappe.db.count(MSG, {"conversation": conv, "role": "user"}), 1)

	def test_redispatch_orphan_creates_background_turn(self):
		conv = self._mk_conv()
		u = self._mk_msg(conv, 1)
		with patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None):
			chat_api._redispatch_orphan(conv, u)
		row = frappe.db.get_value(
			TURN, {"conversation": conv, "seed_message": u}, ["turn_class", "state"], as_dict=True
		)
		self.assertIsNotNone(row)
		self.assertEqual(row["turn_class"], "background")

	def test_enqueue_turn_macro_caller_creates_turn(self):
		conv = self._mk_conv()
		with patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None):
			out = chat_api._enqueue_turn(conv, "macro step", hidden=True, origin="macro")
		self.assertTrue(frappe.db.exists(TURN, out["run_id"]))


class TestRetryErroredTurn(_AdmissionTestCase):
	"""A retry runs the failed turn again with its own context and attachments. The
	refusal codes are in docs/chat-errors.md."""

	RAW = [{"file_url": "/private/files/invoice.png", "file_name": "invoice.png"}]
	DASHBOARD = {"page": "dashboards", "theme": "midnight", "data_mode": "live"}
	EMPTY_REPLY = "Agent couldn't generate a response."

	def _failed(self, conv: str, payload=None, state: str = "errored") -> tuple[str, str]:
		"""The user message, then its turn, then the failed reply: the order a real turn has."""
		u = self._mk_msg(conv, 1, role="user", content="build it")
		run_id = "failed-" + conv[-6:]
		stored = payload if isinstance(payload, str) or payload is None else json.dumps(payload)
		self._insert_turn(conv, run_id, u, state, dispatch_payload=stored)
		a = self._mk_msg(conv, 2, role="assistant", content="", error=self.EMPTY_REPLY)
		frappe.db.set_value(TURN, run_id, "assistant_message", a)
		frappe.db.commit()
		return u, a

	def _retry(self, message: str):
		calls = []
		with patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: calls.append(a[0])):
			res = chat_api.retry_message(message)
		return res, calls

	def _payload(self, run_id: str) -> dict:
		return json.loads(frappe.db.get_value(TURN, run_id, "dispatch_payload") or "{}")

	def _refused(self, res, calls, conv, words, turns=1):
		self.assertFalse(res["ok"])
		self.assertIn(words, res["reason"])
		self.assertEqual(calls, [])
		self.assertEqual(frappe.db.count(TURN, {"conversation": conv}), turns, "no new turn")

	def test_retry_keeps_the_dashboard_context(self):
		conv = self._mk_conv()
		_u, a = self._failed(conv, {"context": self.DASHBOARD})
		res, calls = self._retry(a)
		self.assertTrue(res["ok"], res)
		self.assertEqual(self._payload(res["run_id"])["context"], self.DASHBOARD)
		self.assertEqual(calls[0]["context"], self.DASHBOARD)

	def test_prepared_attachments_retry_from_the_originals(self):
		from jarvis.chat import prepare

		conv = self._mk_conv()
		managed = [{"type": "image", "mimeType": "image/png", "content": "aGk="}]
		_u, a = self._failed(
			conv,
			{"session_key": "sess-x", "attachments": managed, "attachments_raw": self.RAW, "message": "x"},
		)
		res, calls = self._retry(a)
		self.assertTrue(res["ok"], res)
		self.assertEqual(self._payload(res["run_id"]), {"attachments": self.RAW})
		self.assertEqual(prepare._load_attachments(res["run_id"]), self.RAW)
		self.assertEqual(calls[0]["attachments"], self.RAW)

	def test_attachments_of_a_turn_that_failed_before_prepare_are_kept(self):
		conv = self._mk_conv()
		_u, a = self._failed(conv, {"attachments": self.RAW})
		res, _calls = self._retry(a)
		self.assertEqual(self._payload(res["run_id"])["attachments"], self.RAW)

	def test_the_inputs_of_a_failed_turn_in_every_stored_form(self):
		managed = [{"type": "image", "content": "aGk="}]
		for label, payload, expected in (
			("malformed JSON", "{not json", {}),
			("not a dict", json.dumps(["x"]), {}),
			("no payload", None, {}),
			(
				"prepared, empty session_key",
				{"session_key": "", "attachments": managed, "attachments_raw": self.RAW},
				{"attachments": self.RAW},
			),
		):
			with self.subTest(label=label):
				conv = self._mk_conv()
				u, a = self._failed(conv, payload)
				self.assertEqual(chat_api._failed_turn(conv, message=a, prev_user=u).inputs, expected)

	def test_an_unreadable_payload_is_logged(self):
		for payload in ("{not json", json.dumps(["x"])):
			with self.subTest(payload=payload):
				conv = self._mk_conv()
				u, a = self._failed(conv, payload)
				with patch("jarvis.chat.latency.get_logger") as logger:
					chat_api._failed_turn(conv, message=a, prev_user=u)
				self.assertIn("retry_inputs_unreadable", logger.return_value.warning.call_args.args[0])

	def test_the_newest_turn_of_the_seed_is_used_when_none_names_the_reply(self):
		# Only the pump binds a reply to its turn; Phase-0 turns have no assistant_message.
		conv = self._mk_conv()
		u, a = self._failed(conv, {"context": self.DASHBOARD})
		self._unbind(conv)
		failed = chat_api._failed_turn(conv, message=a, prev_user=u)
		self.assertEqual(failed, (None, u, {"context": self.DASHBOARD}))
		frappe.db.delete(TURN, {"conversation": conv})
		self.assertEqual(chat_api._failed_turn(conv, message=a, prev_user=u).inputs, {})

	def test_the_turn_that_wrote_the_reply_wins_over_a_newer_turn_of_the_seed(self):
		conv = self._mk_conv()
		u, a = self._failed(conv, {"context": self.DASHBOARD})
		self._insert_turn(
			conv, "newer-" + conv[-6:], u, "done", dispatch_payload=json.dumps({"context": {"page": "x"}})
		)
		failed = chat_api._failed_turn(conv, message=a, prev_user=u)
		self.assertEqual(failed.inputs, {"context": self.DASHBOARD})
		self.assertEqual(failed.run_id, "failed-" + conv[-6:])

	def _two_sends_then_failure(self, conv, later_state):
		"""uA's turn, then uB's turn, then uA's placeholder fails: prev_user is uB."""
		ua = self._mk_msg(conv, 1, role="user", content="first")
		self._insert_turn(conv, "a-" + conv[-6:], ua, "errored")
		ub = self._mk_msg(conv, 2, role="user", content="second")
		self._insert_turn(conv, "b-" + conv[-6:], ub, later_state)
		a = self._mk_msg(conv, 3, role="assistant", content="", error=self.EMPTY_REPLY)
		frappe.db.set_value(TURN, "a-" + conv[-6:], "assistant_message", a)
		frappe.db.commit()
		return ua, ub, a

	def test_an_older_unfinished_turn_blocks_the_retry_of_a_bound_reply(self):
		for state in ("queued", "preparing", "dispatching"):
			with self.subTest(state=state):
				conv = self._mk_conv()
				_ua, _ub, a = self._two_sends_then_failure(conv, state)
				res, calls = self._retry(a)
				self._refused(res, calls, conv, "in progress", turns=2)

	def test_the_seed_comes_from_the_bound_turn_not_the_previous_user_row(self):
		conv = self._mk_conv()
		ua, _ub, a = self._two_sends_then_failure(conv, "done")
		res, _calls = self._retry(a)
		self.assertTrue(res["ok"], res)
		self.assertEqual(frappe.db.get_value(TURN, res["run_id"], "seed_message"), ua)

	def test_retry_of_a_reply_that_is_not_the_newest_is_refused(self):
		conv = self._mk_conv()
		_u, a = self._failed(conv)
		self._mk_msg(conv, 3, role="user", content="next question")
		res, calls = self._retry(a)
		self._refused(res, calls, conv, "latest")

	def test_only_visible_user_and_assistant_rows_count_as_newer(self):
		for label, extra, allowed in (
			("a tool row", {"role": "tool", "content": "receipt"}, True),
			("a hidden user row", {"role": "user", "content": "internal", "hidden": 1}, True),
			("a visible assistant row", {"role": "assistant", "content": "a later reply"}, False),
		):
			with self.subTest(after=label):
				conv = self._mk_conv()
				_u, a = self._failed(conv)
				self._mk_msg(conv, 3, **extra)
				res, _calls = self._retry(a)
				self.assertEqual(bool(res["ok"]), allowed, res)

	def test_retry_this_step_before_a_macro_closing_row_still_works(self):
		conv = self._mk_conv()
		_u, a = self._failed(conv)
		self._mk_msg(
			conv, 3, role="assistant", content="Macro failed. Step 1 failed.", ref_doctype="Jarvis Macro Run"
		)
		res, _calls = self._retry(a)
		self.assertTrue(res["ok"], res)

	def test_retry_while_a_later_turn_for_the_same_message_is_live_is_refused(self):
		conv = self._mk_conv()
		u, a = self._failed(conv)
		for state in admission._CONV_BLOCKING_STATES:
			with self.subTest(state=state):
				self._insert_turn(conv, "live-" + state, u, state)
				res, calls = self._retry(a)
				self._refused(res, calls, conv, "in progress", turns=2)
				frappe.db.delete(TURN, "live-" + state)
				frappe.db.commit()

	def test_the_failed_turn_left_unfinished_does_not_block_its_retry(self):
		# A kill switch or a lost settle can leave the failed reply's own turn open.
		for state in ("recovering", "dispatching"):
			with self.subTest(state=state):
				conv = self._mk_conv()
				_u, a = self._failed(conv, state=state)
				res, _calls = self._retry(a)
				self.assertTrue(res["ok"], res)

	def _unbind(self, conv):
		"""Phase-0 and cut-back turns: no reply is bound to its turn."""
		frappe.db.set_value(TURN, {"conversation": conv}, "assistant_message", None)
		frappe.db.commit()

	def test_an_unbound_failed_turn_left_unfinished_does_not_block_its_retry(self):
		for state in ("recovering", "dispatching"):
			with self.subTest(state=state):
				conv = self._mk_conv()
				_u, a = self._failed(conv, state=state)
				self._unbind(conv)
				res, _calls = self._retry(a)
				self.assertTrue(res["ok"], res)

	def test_an_unbound_reply_is_refused_while_a_later_turn_runs(self):
		conv = self._mk_conv()
		u, a = self._failed(conv)
		self._unbind(conv)
		self._insert_turn(conv, "later-" + conv[-6:], u, "queued")
		res, calls = self._retry(a)
		self._refused(res, calls, conv, "in progress", turns=2)

	def test_an_older_finalizing_turn_does_not_block_retry_this_step(self):
		# The previous macro step still runs its effects (finalizing); sends do not wait for it.
		conv = self._mk_conv()
		s1 = self._mk_msg(conv, 1, role="user", content="step 1")
		self._insert_turn(conv, "step1-" + conv[-6:], s1, "finalizing")
		self._mk_msg(conv, 2, role="assistant", content="step 1 done")
		s2 = self._mk_msg(conv, 3, role="user", content="step 2")
		self._insert_turn(conv, "step2-" + conv[-6:], s2, "errored")
		a = self._mk_msg(conv, 4, role="assistant", content="", error=self.EMPTY_REPLY)
		frappe.db.set_value(TURN, "step2-" + conv[-6:], "assistant_message", a)
		self._mk_msg(conv, 5, role="assistant", content="Macro failed.", ref_doctype="Jarvis Macro Run")
		res, _calls = self._retry(a)
		self.assertTrue(res["ok"], res)

	def test_a_turn_that_does_not_block_a_send_does_not_block_the_retry(self):
		for bound, state in ((True, "cancelled"), (False, "cancelled"), (False, "done")):
			with self.subTest(bound=bound, state=state):
				conv = self._mk_conv()
				u, a = self._failed(conv)
				if not bound:
					self._unbind(conv)
				self._insert_turn(conv, "other-" + conv[-6:], u, state)
				res, _calls = self._retry(a)
				self.assertTrue(res["ok"], res)

	def test_a_reply_with_no_user_message_before_it_is_refused_and_logged(self):
		conv = self._mk_conv()
		a = self._mk_msg(conv, 1, role="assistant", content="", error=self.EMPTY_REPLY)
		with patch("jarvis.chat.latency.get_logger") as logger:
			res, calls = self._retry(a)
		self._refused(res, calls, conv, "We couldn't find the message to retry", turns=0)
		self.assertEqual(_logged(logger)["reason"], "no_seed")

	def test_a_later_hidden_continuation_blocks_the_retry(self):
		conv = self._mk_conv()
		_u, a = self._failed(conv)
		hidden = self._mk_msg(conv, 3, role="user", content="continue", hidden=1)
		self._insert_turn(conv, "cont-" + conv[-6:], hidden, "queued")
		with patch("jarvis.chat.latency.get_logger") as logger:
			res, calls = self._retry(a)
		self._refused(res, calls, conv, "in progress", turns=2)
		self.assertEqual(_logged(logger)["blocker"], f"cont-{conv[-6:]}:queued")

	def test_a_turn_in_progress_is_named_before_a_newer_message(self):
		conv = self._mk_conv()
		_u, a = self._failed(conv)
		newer = self._mk_msg(conv, 3, role="user", content="next question")
		self._insert_turn(conv, "next-" + conv[-6:], newer, "queued")
		res, _calls = self._retry(a)
		self.assertIn("in progress", res["reason"])

	def test_a_seed_owned_by_another_user_is_refused(self):
		for owner in ("Administrator", "", None):
			with self.subTest(owner=owner):
				conv = self._mk_conv()
				u, a = self._failed(conv, {"attachments": self.RAW})
				frappe.db.set_value(MSG, u, "owner", owner, update_modified=False)
				frappe.db.commit()
				with patch("jarvis.chat.latency.get_logger") as logger:
					res, calls = self._retry(a)
				self._refused(res, calls, conv, "Send your message again")
				logger.return_value.warning.assert_called_once_with(
					"retry_refused conversation=%s message=%s reason=%s seed=%s blocker=%s",
					conv,
					a,
					"owner_mismatch",
					u,
					"",
				)

	def test_the_bound_seed_is_the_one_checked_for_its_owner(self):
		conv = self._mk_conv()
		ua, _ub, a = self._two_sends_then_failure(conv, "done")
		frappe.db.set_value(MSG, ua, "owner", "Administrator", update_modified=False)
		frappe.db.commit()
		with patch("jarvis.chat.latency.get_logger") as logger:
			res, calls = self._retry(a)
		self._refused(res, calls, conv, "cannot be retried", turns=2)
		logged = _logged(logger, "warning")
		self.assertEqual((logged["reason"], logged["seed"]), ("owner_mismatch", ua))

	def test_a_hidden_seed_of_another_owner_is_refused_without_a_resend_hint(self):
		# Hidden seeds (enqueue_continuation) have no message the user could send again.
		conv = self._mk_conv()
		u, a = self._failed(conv)
		frappe.db.set_value(MSG, u, {"owner": "Administrator", "hidden": 1}, update_modified=False)
		frappe.db.commit()
		res, calls = self._retry(a)
		self._refused(res, calls, conv, "cannot be retried")
		self.assertEqual(res["reason"], "This reply cannot be retried. Send a new message instead.")

	def test_a_deleted_bound_seed_is_refused_as_missing(self):
		conv = self._mk_conv()
		u, a = self._failed(conv)
		frappe.db.delete(MSG, u)
		frappe.db.commit()
		with patch("jarvis.chat.latency.get_logger") as logger:
			res, calls = self._retry(a)
		self._refused(res, calls, conv, "cannot be retried")
		self.assertEqual(_logged(logger, "warning")["reason"], "seed_missing")

	def test_a_refusal_is_logged_with_its_reason_code_and_changes_nothing(self):
		conv = self._mk_conv()
		u, a = self._failed(conv)
		self._mk_msg(conv, 3, role="user", content="next question")
		before = frappe.db.get_value(CONV, conv, "last_active_at")
		with patch("jarvis.chat.latency.get_logger") as logger:
			self._retry(a)
		logger.return_value.info.assert_called_once_with(
			"retry_refused conversation=%s message=%s reason=%s seed=%s blocker=%s",
			conv,
			a,
			"not_latest",
			u,
			"",
		)
		self.assertEqual(frappe.db.get_value(CONV, conv, "last_active_at"), before)

	def test_a_logger_failure_never_fails_a_refusal(self):
		conv = self._mk_conv()
		_u, a = self._failed(conv)
		self._mk_msg(conv, 3, role="user", content="next question")
		with patch("jarvis.chat.latency.get_logger", side_effect=RuntimeError("log down")):
			res, _calls = self._retry(a)
		self.assertIn("latest", res["reason"])

	def test_an_overloaded_site_refuses_and_changes_nothing(self):
		conv = self._mk_conv()
		_u, a = self._failed(conv)
		frappe.db.set_value(
			CONV,
			conv,
			{"skill_autorun": 1, "skill_autorun_at": frappe.utils.now_datetime()},
			update_modified=False,
		)
		frappe.db.commit()
		overloaded = {"ok": False, "overloaded": True, "reason": "The site is busy."}
		with patch.object(admission, "accept_or_queue", return_value=overloaded):
			res, _calls = self._retry(a)
		self.assertEqual(res, {"ok": False, "reason": "The site is busy."})
		self.assertEqual(int(frappe.db.get_value(CONV, conv, "skill_autorun") or 0), 1, "the run stays open")

	def test_a_failed_post_acceptance_write_keeps_the_retry_and_its_publish(self):
		# The turn is committed before these writes. A raise there must not fail the
		# request, and must not roll back: the Phase-0 python backend publishes the turn
		# after the request's commit.
		for skill_run in (0, 1):
			with self.subTest(skill_run=skill_run):
				conv = self._mk_conv()
				_u, a = self._failed(conv)
				frappe.db.set_value(
					CONV,
					conv,
					{"skill_autorun": skill_run, "skill_autorun_at": frappe.utils.now_datetime()},
					update_modified=False,
				)
				frappe.db.commit()
				published = []
				with (
					patch.dict(frappe.local.conf, {"socketio_backend": "python"}),
					patch("jarvis.chat.dispatch.subscriber_count", return_value=1),
					patch(
						"jarvis.chat.dispatch.publish_chat_send",
						side_effect=lambda kw: published.append(kw["run_id"]),
					),
					set_value_conflict(CONV, "last_active_at"),
					patch("jarvis.chat.latency.get_logger") as logger,
					patch.object(admission, "_max_inflight", return_value=4),
				):
					res = chat_api.retry_message(a)
					frappe.db.commit()  # the request's own commit
				self.assertTrue(res["ok"], res)
				self.assertEqual(published, [res["run_id"]], "the turn was still published")
				self.assertEqual(int(frappe.db.get_value(CONV, conv, "skill_autorun") or 0), 0)
				logger.return_value.warning.assert_called_once_with(
					"retry_accepted_write_failed conversation=%s write=%s",
					conv,
					"last_active_at",
					exc_info=True,
				)

	def test_a_failed_skill_run_end_still_bumps_the_chat(self):
		conv = self._mk_conv()
		_u, a = self._failed(conv)
		before = frappe.db.get_value(CONV, conv, "last_active_at")
		with (
			patch(
				"jarvis.chat.turn_message_binding.end_skill_autorun_if_open", side_effect=RuntimeError("down")
			),
			patch("jarvis.chat.latency.get_logger") as logger,
			patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None),
		):
			res = chat_api.retry_message(a)
		self.assertTrue(res["ok"], res)
		self.assertEqual(_logged(logger, "warning")["write"], "skill_run")
		self.assertNotEqual(frappe.db.get_value(CONV, conv, "last_active_at"), before)

	def test_a_second_retry_of_the_same_reply_is_refused(self):
		conv = self._mk_conv()
		u, a = self._failed(conv)
		first, _ = self._retry(a)
		second, calls = self._retry(a)
		self.assertTrue(first["ok"], first)
		self.assertFalse(second["ok"])
		self.assertEqual(calls, [])
		self.assertEqual(frappe.db.count(TURN, {"seed_message": u}), 2, "the failed turn + one retry")

	def test_two_simultaneous_retries_start_one_turn(self):
		# Real threads and connections. Thread 1 holds the locks inside the checks until
		# thread 2 is seen blocked on the shard lock, so the two calls overlap.
		conv = self._mk_conv()
		u, a = self._failed(conv)
		site = frappe.local.site
		real_refusal = chat_api._retry_refusal
		real_lock = admission._lock_shard
		inside, arrived = threading.Event(), threading.Event()
		results, errors, waited = [], [], []

		second_connection = []

		def lock_shard(target):
			if inside.is_set():  # thread 2, just before it asks for the lock thread 1 holds
				second_connection.append(frappe.db.sql("SELECT CONNECTION_ID()")[0][0])
				arrived.set()
			return real_lock(target)

		def blocked_on_the_shard_lock() -> bool:
			# The site user cannot read INNODB_TRX (no PROCESS privilege), but sees its own
			# connections in PROCESSLIST: thread 2 there, running the FOR UPDATE, is waiting.
			deadline = time.monotonic() + 5
			while time.monotonic() < deadline:
				if frappe.db.sql(
					"""SELECT 1 FROM information_schema.PROCESSLIST
					WHERE ID = %s AND INFO LIKE %s""",
					(second_connection[0], "%`tabJarvis Relay Pump`%FOR UPDATE%"),
				):
					return True
				time.sleep(0.02)
			return False

		def held(*args, **kwargs):
			if not inside.is_set():
				inside.set()
				waited.append(arrived.wait(10) and blocked_on_the_shard_lock())
			return real_refusal(*args, **kwargs)

		def worker():
			frappe.init(site=site)
			frappe.connect()
			frappe.set_user(TEST_USER)
			frappe.local.conf[admission.FLAG] = 1
			# Frappe 15's init sets flags.in_test False in a new thread (16 copies it), and
			# validate_can_send then refuses on the CI site: no LLM is configured there.
			frappe.flags.in_test = True
			try:
				results.append(chat_api.retry_message(a))
			except Exception as e:
				errors.append(e)
			finally:
				try:
					frappe.db.commit()
				finally:
					frappe.destroy()

		with (
			patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None),
			patch.object(chat_api, "_retry_refusal", side_effect=held),
			patch.object(admission, "_lock_shard", side_effect=lock_shard),
			patch.object(admission, "_max_inflight", return_value=4),
		):
			first = threading.Thread(target=worker)
			first.start()
			self.assertTrue(inside.wait(timeout=10))
			second = threading.Thread(target=worker)
			second.start()
			for t in (first, second):
				t.join(timeout=30)
				self.assertFalse(t.is_alive())
		self.assertEqual(errors, [], f"worker error: {errors}")
		self.assertEqual(waited, [True], "thread 2 waited on the lock thread 1 held")
		self.assertEqual(sorted(bool(r["ok"]) for r in results), [False, True])
		refused = next(r for r in results if not r["ok"])
		self.assertEqual(
			refused["reason"], "A reply is already in progress. Wait for it to finish, then try again."
		)
		self.assertEqual(frappe.db.count(TURN, {"seed_message": u}), 2, "the failed turn + one retry")


class TestAcceptRefuseIf(_AdmissionTestCase):
	"""accept_or_queue's ``refuse_if``: checked under both locks, before any write."""

	def _accept(self, conv, run_id, seed, refuse_if, calls):
		return admission.accept_or_queue(
			conversation=conv,
			run_id=run_id,
			seed_message=seed,
			dispatch=lambda: calls.append(run_id),
			refuse_if=refuse_if,
		)

	def test_a_refusal_writes_nothing_and_comes_back_as_refused(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		calls = []
		with patch.object(frappe.db, "rollback", wraps=frappe.db.rollback) as rollback:
			res = self._accept(conv, "ri-refused", seed, lambda: ("code", "why"), calls)
		self.assertEqual(res, {"ok": False, "refused": ("code", "why")})
		rollback.assert_called_once()  # releases both locks
		self.assertEqual(calls, [])
		self.assertFalse(frappe.db.exists(TURN, "ri-refused"))

	def test_the_legacy_fallback_is_refused_too(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		calls = []
		legacy = {"mode": "legacy", "pump_active": False, "configured": True}
		with patch.object(pump, "transport_predicates_from_row", return_value=legacy):
			res = self._accept(conv, "ri-legacy", seed, lambda: ("code", "why"), calls)
		self.assertEqual(res, {"ok": False, "refused": ("code", "why")})
		self.assertEqual(calls, [], "no legacy job was enqueued")

	def test_a_duplicate_run_id_is_answered_without_the_check(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		calls = []
		with patch.object(admission, "_max_inflight", return_value=4):
			self._accept(conv, "ri-dup", seed, None, calls)
			check = MagicMock(return_value=("code", "why"))
			res = self._accept(conv, "ri-dup", seed, check, calls)
		self.assertTrue(res.get("duplicate"))
		check.assert_not_called()

	def test_a_check_that_raises_rolls_back_and_raises(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)

		def boom():
			raise RuntimeError("check failed")

		with patch.object(frappe.db, "rollback", wraps=frappe.db.rollback) as rollback:
			with self.assertRaises(RuntimeError):
				self._accept(conv, "ri-raise", seed, boom, [])
		rollback.assert_called()
		self.assertFalse(frappe.db.exists(TURN, "ri-raise"))


class TestSiblingTurnBlocksASend(_AdmissionTestCase):
	"""_conv_has_other_active_turn counts the states a send waits for."""

	def test_a_finalizing_sibling_does_not_block_and_a_queued_one_does(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		self._insert_turn(conv, "sib-" + conv[-6:], seed, "finalizing")
		self.assertFalse(admission._conv_has_other_active_turn(conv, "me"))
		frappe.db.set_value(TURN, "sib-" + conv[-6:], "state", "queued")
		self.assertTrue(admission._conv_has_other_active_turn(conv, "me"))
		self.assertFalse(admission._conv_has_other_active_turn(conv, "sib-" + conv[-6:]), "its own turn")


class TestReservationExpiry(_AdmissionTestCase):
	def _mk_dispatching_turn(self, conv, seed, run_id, *, reservation_at, **extra):
		row = {
			"doctype": TURN,
			"run_id": run_id,
			"conversation": conv,
			"relay_target_id": admission.DEFAULT_RELAY_TARGET,
			"turn_class": "interactive",
			"state": "dispatching",
			"version": 1,
			"seed_message": seed,
			"reserved": 1,
			"reservation_expires_at": reservation_at,
			"dispatching_at": reservation_at,
			"enqueued_at": reservation_at,
		}
		row.update(extra)
		frappe.get_doc(row).insert(ignore_permissions=True)
		frappe.db.commit()

	def test_sweep_reclaims_lost_dispatch(self):
		"""A turn dispatched (reserved) whose enqueue was lost - no assistant
		activity OF ITS OWN, reservation expired - is returned to queued by the
		sweep. OARI-1: this now uses a NON-first-turn conversation (a PRIOR turn
		settled before it) - the reviewer showed the old first-turn-only fixture
		hid the reconcile/reclaim scoping bug (a first turn has no prior assistant
		so `if not latest: continue` masked it)."""
		conv = self._mk_conv()
		# Prior turn 1: settled (user seq1 + assistant seq2, no error).
		self._mk_msg(conv, 1, role="user", content="first")
		self._mk_msg(conv, 2, role="assistant", content="reply one", streaming=0)
		# Turn 2: this turn's seed (user seq3); its enqueue was lost - NO assistant
		# row of its OWN (nothing with seq > 3).
		seed = self._mk_msg(conv, 3, role="user", content="second")
		past = frappe.utils.add_to_date(None, seconds=-60)
		self._mk_dispatching_turn(conv, seed, "lost", reservation_at=past)
		with patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None):
			summary = admission.sweep()
		self.assertGreaterEqual(summary["reclaimed"], 1)
		# It must be RECLAIMED (queued, or re-promoted to dispatching by the same
		# sweep) - NEVER closed 'done' on the strength of turn 1's assistant row.
		self.assertIn(self._state("lost"), ("queued", "dispatching"))
		self.assertNotEqual(self._state("lost"), "done")
		self.assertEqual(summary["reconciled"], 0, "must reclaim, not reconcile-close")
		row = frappe.db.get_value(TURN, "lost", ["was_recovered"], as_dict=True)
		self.assertEqual(row["was_recovered"], 1)

	def test_sweep_does_not_close_turn_on_prior_settled_assistant(self):
		"""OARI-1 narrow-window / probe B: a dispatching turn whose latest assistant
		on the conversation is a PRIOR settled turn - and whose OWN placeholder has
		not been written yet - must NOT be reconcile-closed 'done' (silent turn
		loss + over-promotion). With a FRESH reservation it also isn't reclaimed:
		it stays dispatching, untouched, waiting for its worker."""
		conv = self._mk_conv()
		self._mk_msg(conv, 1, role="user", content="first")
		self._mk_msg(conv, 2, role="assistant", content="reply one", streaming=0)
		seed = self._mk_msg(conv, 3, role="user", content="second")
		future = frappe.utils.add_to_date(None, seconds=admission.RESERVE_TTL_S)
		self._mk_dispatching_turn(conv, seed, "live2", reservation_at=future)
		with patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None):
			summary = admission.sweep()
		self.assertEqual(self._state("live2"), "dispatching", "live turn must not be closed")
		self.assertEqual(summary["reconciled"], 0)
		self.assertEqual(summary["reclaimed"], 0)

	def test_sweep_closes_orphaned_stale_streaming_turn(self):
		"""OARI-3: a dispatching turn whose OWN placeholder is a stale streaming
		row past a lost worker (reservation expired >> the worker cap) is closed
		errored so a post-deploy orphan frees its shard credit instead of pinning
		it. A live turn (fresh) is covered by the sibling test below."""
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1, role="user", content="q")
		# This turn's OWN placeholder: streaming, but stale (modified far in the
		# past, past the freshness window).
		stale = frappe.utils.add_to_date(None, seconds=-(admission._INFLIGHT_FRESH_SECONDS + 120))
		amsg = self._mk_msg(conv, 2, role="assistant", content="", streaming=1, recovering=0)
		frappe.db.set_value(MSG, amsg, "modified", stale, update_modified=False)
		frappe.db.commit()
		self._mk_dispatching_turn(
			conv, seed, "orphan", reservation_at=frappe.utils.add_to_date(None, seconds=-60)
		)
		with patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None):
			summary = admission.sweep()
		self.assertGreaterEqual(summary["reconciled"], 1)
		self.assertEqual(self._state("orphan"), "errored")

	def test_sweep_leaves_live_streaming_turn(self):
		"""OARI-3 safety: a dispatching turn whose OWN placeholder is FRESH
		streaming (worker actively producing) is NEVER closed - closing it would
		free the credit and promote a second turn onto the same live session."""
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1, role="user", content="q")
		self._mk_msg(conv, 2, role="assistant", content="thinking", streaming=1, recovering=0)
		# Even with an expired reservation, a FRESH placeholder means live.
		self._mk_dispatching_turn(
			conv, seed, "livestream", reservation_at=frappe.utils.add_to_date(None, seconds=-60)
		)
		with patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None):
			admission.sweep()
		self.assertEqual(self._state("livestream"), "dispatching")

	def test_sweep_reservation_honors_cancel_requested(self):
		"""OARI-6: a stopped turn (cancel_requested) whose worker died before a
		placeholder must be CANCELLED by the reclaim sweep, never re-dispatched."""
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1, role="user", content="q")
		past = frappe.utils.add_to_date(None, seconds=-60)
		self._mk_dispatching_turn(conv, seed, "stopped", reservation_at=past, cancel_requested=1)
		with patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None):
			admission.sweep()
		self.assertEqual(self._state("stopped"), "cancelled")


class TestTurnMessageReconcile(_AdmissionTestCase):
	def test_sweep_closes_dispatching_turn_when_message_settled(self):
		"""Message truth wins: an assistant Message already settled but the Turn
		still dispatching (missed terminal hook / flag flipped off mid-turn) is
		closed by the reconcile sweep."""
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		self._mk_msg(conv, 2, role="assistant", content="done", streaming=0)
		frappe.get_doc(
			{
				"doctype": TURN,
				"run_id": "stuck",
				"conversation": conv,
				"relay_target_id": admission.DEFAULT_RELAY_TARGET,
				"turn_class": "interactive",
				"state": "dispatching",
				"version": 1,
				"seed_message": seed,
				"reserved": 1,
				"dispatching_at": frappe.utils.now(),
				"enqueued_at": frappe.utils.now(),
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
		with patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None):
			summary = admission.sweep()
		self.assertGreaterEqual(summary["reconciled"], 1)
		self.assertEqual(self._state("stuck"), "done")


class TestDualSignalCoexistence(_AdmissionTestCase):
	def test_legacy_streaming_counts_as_inflight(self):
		"""OAR-11: a legacy fresh-streaming assistant Message with no owning
		Turn row counts toward shard inflight, so a new send at cap 1 queues."""
		legacy_conv = self._mk_conv()
		self._mk_msg(legacy_conv, 1, role="user")
		# Fresh streaming assistant, no Turn row -> the legacy signal.
		self._mk_msg(legacy_conv, 2, role="assistant", content="...", streaming=1, recovering=0)
		self.assertGreaterEqual(admission._legacy_streaming_count(admission.DEFAULT_RELAY_TARGET), 1)

		other = self._mk_conv()
		seed = self._mk_msg(other, 1)
		with patch.object(admission, "_max_inflight", return_value=1):
			res = self._accept(other, "newrun", seed)
		self.assertFalse(res["dispatched"], "legacy inflight fills cap 1 -> new send queues")
		self.assertEqual(self._state("newrun"), "queued")

	def test_legacy_streaming_count_only_counts_each_chats_newest_assistant_row(self):
		"""The count reads only a chat's newest assistant row. Pins the exact number so a
		faster form of the query cannot drift: older rows, recovering, stale rows and an
		owning in-flight Turn do not count; a tied newest seq counts each row; a queued
		Turn owns no stream, so its chat still counts."""
		target = admission.DEFAULT_RELAY_TARGET
		wide = frappe.utils.add_to_date(None, seconds=-900)
		before = admission._legacy_streaming_count(target)
		before_wide = admission._legacy_streaming_count(target, fresh_cutoff=wide)

		def chat(*rows, turn_state=None):
			conv = self._mk_conv()
			seed = self._mk_msg(conv, 0)
			for seq, role, streaming, recovering in rows:
				self._mk_msg(conv, seq, role=role, streaming=streaming, recovering=recovering)
			if turn_state:
				frappe.get_doc(
					{
						"doctype": TURN,
						"run_id": f"lsc-{conv}",
						"conversation": conv,
						"seed_message": seed,
						"relay_target_id": target,
						"state": turn_state,
						"version": 1,
					}
				).insert(ignore_permissions=True)
			return conv

		chat((1, "assistant", 1, 0), (3, "assistant", 0, 0))  # newer assistant row: 0
		chat((2, "assistant", 1, 0))  # 1
		chat((5, "assistant", 1, 0), (5, "assistant", 1, 0))  # tied newest seq: 2
		chat((4, "assistant", 1, 1))  # recovering: 0
		chat((4, "assistant", 1, 0), turn_state="queued")  # queued owns no stream: 1
		chat((4, "assistant", 1, 0), turn_state="dispatching")  # owned by a Turn: 0
		chat((4, "assistant", 1, 0), (6, "user", 0, 0))  # newer user row is ignored: 1
		stale_conv = chat((4, "assistant", 1, 0))  # stale: 0, but 1 with the 900 s window
		frappe.db.sql(
			"UPDATE `tabJarvis Chat Message` SET modified=%s WHERE conversation=%s",
			(frappe.utils.add_to_date(None, seconds=-400), stale_conv),
		)

		self.assertEqual(admission._legacy_streaming_count(target) - before, 5)
		self.assertEqual(admission._legacy_streaming_count(target, fresh_cutoff=wide) - before_wide, 6)


class TestBackgroundFloor(_AdmissionTestCase):
	def test_background_gets_floor_when_interactive_would_take_last_credit(self):
		"""SUX-4a: with background queued, interactive holds at most cap-1
		credits - promote_next gives the last credit to background."""
		# cap 2. Fill one credit with an interactive dispatching turn, then queue
		# one interactive + one background; promotion of the last credit must go
		# to background (interactive capped at cap-1 = 1).
		c_live = self._mk_conv()
		c_int = self._mk_conv()
		c_bg = self._mk_conv()
		s_live = self._mk_msg(c_live, 1)
		s_int = self._mk_msg(c_int, 1)
		s_bg = self._mk_msg(c_bg, 1)
		dispatched = []
		with (
			patch.object(admission, "_max_inflight", return_value=2),
			patch.object(
				chat_api, "_dispatch_turn", side_effect=lambda *a, **k: dispatched.append(a[0]["run_id"])
			),
		):
			self._accept(c_live, "live", s_live, turn_class="interactive")  # dispatches (1/2)
			# Force both to queue by accepting while a credit is free but making
			# them queue via direct insert at queued, then promote.
			self._accept(c_int, "qi", s_int, turn_class="interactive")  # dispatches (2/2)
			self._accept(c_bg, "qb", s_bg, turn_class="background")  # queues (full)
			self.assertEqual(self._state("qb"), "queued")
			# Free one credit; the queued background turn should win it over any
			# future interactive because interactive already holds cap-1.
			admission.settle_turn("qi", "done")
		# qb (background) promoted into the freed credit.
		self.assertEqual(self._state("qb"), "dispatching")


class TestFlagOffByteIdentical(_AdmissionTestCase):
	def test_flag_off_creates_no_turn_rows_and_dispatches_legacy(self):
		conv = self._mk_conv()
		dispatched = []
		with (
			patch.dict(frappe.local.conf, {admission.FLAG: 0}),
			patch.object(
				chat_api, "_dispatch_turn", side_effect=lambda *a, **k: dispatched.append(a[0]["run_id"])
			),
		):
			self.assertFalse(admission.admission_enabled())
			res = chat_api.send_message(conversation=conv, message="hi there")
		self.assertTrue(res["ok"])
		# No Turn row written, and NOT queued: byte-identical legacy dispatch.
		self.assertNotIn("queued", res)
		self.assertEqual(frappe.db.count(TURN, {"conversation": conv}), 0)
		self.assertEqual(dispatched, [res["run_id"]])


class TestLegacyCoexistenceGuard(_AdmissionTestCase):
	def test_same_conversation_legacy_stream_blocks_new_send(self):
		"""OARI-2 / OAR-11: a legacy fresh-streaming turn (no Turn row, dispatched
		before the flag flipped on) on conversation X must block a NEW send on the
		SAME X from dispatching - it queues instead. The old _conv_legacy_busy was
		dead (run_id='' sentinel counted the caller's own just-inserted row), so
		this double-admitted onto one agent session."""
		conv = self._mk_conv()
		self._mk_msg(conv, 1, role="user")
		# Legacy fresh streaming assistant, NO owning Turn row.
		self._mk_msg(conv, 2, role="assistant", content="...", streaming=1, recovering=0)
		# The legacy-busy signal must now FIRE for this conversation.
		self.assertTrue(admission._conv_legacy_busy(conv))
		seed = self._mk_msg(conv, 3, role="user")
		with patch.object(admission, "_max_inflight", return_value=4):
			res = self._accept(conv, "newrun", seed)
		self.assertFalse(res["dispatched"], "must not double-admit onto the legacy session")
		self.assertEqual(self._state("newrun"), "queued")

	def test_queued_row_does_not_hide_legacy_from_shard_count(self):
		"""OARI-2 shard undercount: a merely QUEUED Turn row on a conversation must
		not zero out that conversation's coexisting legacy stream in
		_legacy_streaming_count (the NOT EXISTS now matches only 'dispatching')."""
		conv = self._mk_conv()
		self._mk_msg(conv, 1, role="user")
		self._mk_msg(conv, 2, role="assistant", content="...", streaming=1, recovering=0)
		self._insert_turn(conv, "q_on_legacy", self._mk_msg(conv, 3, role="user"), "queued")
		self.assertGreaterEqual(
			admission._legacy_streaming_count(admission.DEFAULT_RELAY_TARGET),
			1,
			"a queued row must not hide the legacy stream from the shard count",
		)


class TestRecoveringSingleFlightCDX24(_AdmissionTestCase):
	"""CDX-24: a turn parked ``recovering`` (its old gateway run may still be live,
	owned by turn_recovery) keeps its conversation single-flight-blocked. A new send is
	accepted-QUEUED and CANNOT dispatch, and a queued turn behind it is NOT promoted,
	until the parked turn reaches a genuine terminal. The parked turn holds NO shard
	credit, so OTHER conversations keep dispatching."""

	def _mk_recovering_turn(self, conv: str, run_id: str, seed: str) -> None:
		# A parked in-flight turn: dispatching_at set (it WAS in flight), recovering=1.
		self._insert_turn(conv, run_id, seed, "recovering", recovering=1, dispatching_at=frappe.utils.now())

	def test_recovering_turn_blocks_new_send_accepts_queued(self):
		"""Codex #1: a parked-recovering turn (old run still ACTIVE) => a new send on the
		SAME conversation is accepted-QUEUED and CANNOT dispatch (no dispatch call, state
		stays queued, position returned)."""
		conv = self._mk_conv()
		s1 = self._mk_msg(conv, 1)
		# The parked assistant message (Reconnecting banner) + its owning recovering Turn.
		self._mk_msg(conv, 2, role="assistant", content="partial", streaming=1, recovering=1)
		self._mk_recovering_turn(conv, "parked", s1)
		s3 = self._mk_msg(conv, 3)
		calls = []
		with patch.object(admission, "_max_inflight", return_value=4):
			res = self._accept(conv, "newrun", s3, calls=calls)
		self.assertTrue(res["ok"])
		self.assertFalse(res["dispatched"], "must not dispatch a 2nd run while the old one recovers")
		self.assertEqual(self._state("newrun"), "queued")
		self.assertEqual(res["queued_position"], 1)
		self.assertEqual(calls, [], "no legacy dispatch fired for the blocked send")

	def test_recovery_resolves_done_then_promotes_once(self):
		"""Codex #2a: while parked-recovering the queued turn is NOT promoted; once the
		parked turn settles to ``done`` (snapshot recovery) it dispatches exactly once."""
		self._assert_promotes_after_terminal("done")

	def test_recovery_resolves_errored_then_promotes_once(self):
		"""Codex #2b: same as #2a but the parked turn resolves to ``errored``."""
		self._assert_promotes_after_terminal("errored")

	def _assert_promotes_after_terminal(self, terminal: str) -> None:
		conv = self._mk_conv()
		s1 = self._mk_msg(conv, 1)
		s2 = self._mk_msg(conv, 2)
		self._mk_recovering_turn(conv, "parked", s1)
		self._insert_turn(conv, "queued1", s2, "queued")
		dispatched = []
		with (
			patch.object(admission, "_max_inflight", return_value=4),
			patch.object(
				chat_api, "_dispatch_turn", side_effect=lambda *a, **k: dispatched.append(a[0]["run_id"])
			),
		):
			# Blocked while the sibling recovers.
			admission.promote_next(admission.DEFAULT_RELAY_TARGET)
			self.assertEqual(self._state("queued1"), "queued", "not promoted while the sibling recovers")
			self.assertEqual(dispatched, [])
			# Recovery resolves to a genuine terminal — the parked turn settles.
			frappe.db.set_value(
				TURN, "parked", {"state": terminal, "recovering": 0, "reserved": 0}, update_modified=False
			)
			frappe.db.commit()
			admission.promote_next(admission.DEFAULT_RELAY_TARGET)
		self.assertEqual(self._state("queued1"), "dispatching", "promoted once the sibling settled")
		self.assertEqual(dispatched, ["queued1"], "dispatched exactly once")

	def test_other_conversation_dispatches_credit_conserved(self):
		"""Codex #4: while conversation A has a recovering turn + a queued turn behind it,
		conversation B can still dispatch — A's parked/queued turns hold no shard credit,
		so B is neither blocked nor starved."""
		conv_a = self._mk_conv()
		conv_b = self._mk_conv()
		sa1 = self._mk_msg(conv_a, 1)
		sa2 = self._mk_msg(conv_a, 2)
		self._mk_recovering_turn(conv_a, "a_parked", sa1)
		self._insert_turn(conv_a, "a_queued", sa2, "queued")
		sb = self._mk_msg(conv_b, 1)
		calls = []
		with patch.object(admission, "_max_inflight", return_value=4):
			res = self._accept(conv_b, "b_run", sb, calls=calls)
		self.assertTrue(res["dispatched"], "B dispatches — A's recovering+queued hold no credit")
		self.assertEqual(self._state("b_run"), "dispatching")
		self.assertEqual(calls, ["b_run"])
		# A stays blocked (single-flight) — its queued turn did not sneak out.
		self.assertEqual(self._state("a_queued"), "queued")

	def test_legacy_recovering_message_blocks_promotion(self):
		"""Codex #5 (legacy dual-signal): a fresh ``recovering=1`` assistant Message with
		NO owning Turn row blocks promotion of a queued turn on that conversation, then
		releases when recovery clears ``streaming`` (turn_recovery._finalize/_error)."""
		conv = self._mk_conv()
		self._mk_msg(conv, 1, role="user")
		amsg = self._mk_msg(conv, 2, role="assistant", content="partial", streaming=1, recovering=1)
		seed = self._mk_msg(conv, 3, role="user")
		self._insert_turn(conv, "q_on_legacy_rec", seed, "queued")
		# The legacy-busy signal must FIRE for a recovering message (mirrors the Turn-row block).
		self.assertTrue(admission._conv_legacy_busy(conv))
		dispatched = []
		with (
			patch.object(admission, "_max_inflight", return_value=4),
			patch.object(
				chat_api, "_dispatch_turn", side_effect=lambda *a, **k: dispatched.append(a[0]["run_id"])
			),
		):
			admission.promote_next(admission.DEFAULT_RELAY_TARGET)
			self.assertEqual(
				self._state("q_on_legacy_rec"), "queued", "blocked by the recovering legacy message"
			)
			self.assertEqual(dispatched, [])
			# turn_recovery resolves: streaming cleared -> the block lifts.
			frappe.db.set_value(MSG, amsg, {"streaming": 0, "recovering": 0}, update_modified=False)
			frappe.db.commit()
			self.assertFalse(admission._conv_legacy_busy(conv))
			admission.promote_next(admission.DEFAULT_RELAY_TARGET)
		self.assertEqual(self._state("q_on_legacy_rec"), "dispatching", "promoted after recovery cleared")
		self.assertEqual(dispatched, ["q_on_legacy_rec"])


class TestFlagOffDrainInertia(_AdmissionTestCase):
	def test_flag_off_sweep_drains_existing_but_dispatches_nothing(self):
		"""OARI-4: with the flag OFF and residual rows present, the sweep may still
		SETTLE/reconcile existing rows (drain-to-empty) but must dispatch NOTHING
		new (promote_next is flag-gated), and accept_or_queue never runs."""
		# A dispatching turn whose OWN message settled -> reconcile drains it.
		conv_a = self._mk_conv()
		seed_a = self._mk_msg(conv_a, 1, role="user")
		self._mk_msg(conv_a, 2, role="assistant", content="done", streaming=0)
		self._insert_turn(
			conv_a, "resid", seed_a, "dispatching", reserved=1, dispatching_at=frappe.utils.now()
		)
		# A queued turn on another conversation -> must NOT be promoted/dispatched.
		conv_b = self._mk_conv()
		seed_b = self._mk_msg(conv_b, 1, role="user")
		self._insert_turn(conv_b, "qidle", seed_b, "queued")
		dispatched = []
		with (
			patch.dict(frappe.local.conf, {admission.FLAG: 0}),
			patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: dispatched.append(1)),
		):
			self.assertFalse(admission.admission_enabled())
			summary = admission.sweep()
		self.assertEqual(dispatched, [], "flag OFF issues NO fresh dispatch")
		self.assertEqual(summary["promoted"], 0)
		# Existing rows drain: the settled dispatching turn reconciles to done...
		self.assertEqual(self._state("resid"), "done")
		# ...the queued turn is NOT promoted (stays queued).
		self.assertEqual(self._state("qidle"), "queued")


class TestOverloadSeedCleanup(_AdmissionTestCase):
	def test_send_overload_after_commit_deletes_seed(self):
		"""OARI-7 / SUXI-5: when the cheap pre-check passes but the authoritative
		locked check rejects on overload, the already-committed user Message is
		DELETED - no dangling unanswered send reappears on reload."""
		conv_fill = self._mk_conv()
		self._insert_turn(conv_fill, "fill", self._mk_msg(conv_fill, 1, role="user"), "queued")
		conv = self._mk_conv()
		with (
			patch.object(admission, "MAX_QUEUE_DEPTH", 1),
			patch.object(admission, "shard_overloaded", return_value=False),
			patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None),
		):
			res = chat_api.send_message(conversation=conv, message="hello there")
		self.assertFalse(res["ok"])
		self.assertIn("busy", res["reason"].lower())
		# The orphan user Message was cleaned up, and no Turn row leaked.
		self.assertEqual(frappe.db.count(MSG, {"conversation": conv, "role": "user"}), 0)
		self.assertEqual(frappe.db.count(TURN, {"conversation": conv}), 0)


class TestCapOneFairness(_AdmissionTestCase):
	def test_cap_one_interactive_not_starved_by_background(self):
		"""OARI-8: at cap 1 the sole credit must go to a waiting INTERACTIVE turn,
		not always to background. The old floor 'int_inflight >= cap-1' degenerated
		to '>= 0' (always true) and handed the single credit to background."""
		c_int = self._mk_conv()
		c_bg = self._mk_conv()
		self._insert_turn(c_int, "i1", self._mk_msg(c_int, 1), "queued", turn_class="interactive")
		self._insert_turn(c_bg, "b1", self._mk_msg(c_bg, 1), "queued", turn_class="background")
		with (
			patch.object(admission, "_max_inflight", return_value=1),
			patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None),
		):
			admission.promote_next(admission.DEFAULT_RELAY_TARGET)
		self.assertEqual(self._state("i1"), "dispatching", "interactive wins the sole credit")
		self.assertEqual(self._state("b1"), "queued")


class TestActiveTurnResync(_AdmissionTestCase):
	def test_active_turn_returns_queued(self):
		"""SUXI-1: the resync endpoint returns the conversation's own queued turn
		(run_id + position) so a client that lost the chip rebuilds it."""
		conv = self._mk_conv()
		s1 = self._mk_msg(conv, 1)
		s2 = self._mk_msg(conv, 2)
		with patch.object(admission, "_max_inflight", return_value=4):
			self._accept(conv, "live", s1)  # dispatches
			self._accept(conv, "q1", s2)  # queues (single-flight)
		out = admission.active_turn_for_conversation(conv)
		self.assertTrue(out["ok"])
		self.assertIsNotNone(out["active"])
		self.assertEqual(out["active"]["run_id"], "q1")
		self.assertEqual(out["active"]["state"], "queued")
		self.assertEqual(out["active"]["position"], 1)
		self.assertEqual(out["active"]["message_id"], s2)

	def test_active_turn_none_when_idle(self):
		conv = self._mk_conv()
		out = admission.active_turn_for_conversation(conv)
		self.assertTrue(out["ok"])
		self.assertIsNone(out["active"])


class TestContinuationChip(_AdmissionTestCase):
	def test_continuation_queues_at_cap_returns_position(self):
		"""SUXI-2: a confirm continuation that queues at cap RETURNS its queued
		position so apply_action/confirm_tool can render the chip (not silence)."""
		conv = self._mk_conv()
		s1 = self._mk_msg(conv, 1)
		with (
			patch.object(admission, "_max_inflight", return_value=1),
			patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None),
		):
			self._accept(conv, "live", s1)  # occupies the single credit
			out = chat_api.enqueue_continuation(conv, "created ORD-001")
		self.assertTrue(out.get("queued"))
		self.assertEqual(out.get("queued_position"), 1)
		self.assertEqual(self._state(out["run_id"]), "queued")

	def test_continuation_exempt_from_overload(self):
		"""SUXI-2 ruling: a continuation is EXEMPT from the depth-25 overload
		rejection - it ALWAYS queues (never silently dropped), even when the shard
		queue is at/over the cap. A fresh send at that depth would be rejected."""
		# Fill the shard queue to the (patched) cap on OTHER conversations so the
		# overload guard WOULD reject a fresh send.
		fill_conv = self._mk_conv()
		self._insert_turn(fill_conv, "fillA", self._mk_msg(fill_conv, 1, role="user"), "queued")
		# Occupy the continuation's own conversation with a live turn so it
		# single-flights (queues rather than dispatching into a free credit).
		conv = self._mk_conv()
		self._insert_turn(
			conv,
			"convlive",
			self._mk_msg(conv, 1, role="user"),
			"dispatching",
			reserved=1,
			dispatching_at=frappe.utils.now(),
		)
		with (
			patch.object(admission, "MAX_QUEUE_DEPTH", 1),
			patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None),
		):
			out = chat_api.enqueue_continuation(conv, "created ORD-002")
		# Not rejected (a fresh send at this depth would be): a durable queued Turn
		# row exists for the continuation.
		self.assertTrue(frappe.db.exists(TURN, out["run_id"]))
		self.assertEqual(self._state(out["run_id"]), "queued")
		self.assertTrue(out.get("queued"))


class TestCancelDurableMarker(_AdmissionTestCase):
	def test_user_cancel_writes_durable_marker(self):
		"""SUXI-4: cancelling a queued turn leaves a durable assistant marker
		(error-card pattern) so a later reload shows the send was cancelled - not
		indistinguishable from a silently dropped message."""
		conv = self._mk_conv()
		s1 = self._mk_msg(conv, 1)
		s2 = self._mk_msg(conv, 2)
		with (
			patch.object(admission, "_max_inflight", return_value=1),
			patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None),
		):
			self._accept(conv, "live", s1)
			self._accept(conv, "q1", s2)
			self.assertEqual(self._state("q1"), "queued")
			admission.cancel_queued_turn("q1")
		self.assertEqual(self._state("q1"), "cancelled")
		markers = frappe.get_all(
			MSG,
			filters={"conversation": conv, "role": "assistant", "error": admission.USER_CANCEL_REASON},
			pluck="name",
		)
		self.assertEqual(len(markers), 1, "one durable cancel marker on the transcript")

	def test_age_out_writes_durable_marker(self):
		"""SUXI-4 + SUX-5: a system age-out records its reason both on the Turn row
		and as a durable transcript marker."""
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		self._insert_turn(conv, "old", seed, "queued")
		# Age the queued row past the max-age threshold.
		past = frappe.utils.add_to_date(None, seconds=-(admission.QUEUED_MAX_AGE_S + 120))
		frappe.db.set_value(TURN, "old", {"enqueued_at": past, "reserved": 1}, update_modified=False)
		frappe.db.commit()
		with patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None):
			summary = admission.sweep()
		self.assertGreaterEqual(summary["aged_out"], 1)
		self.assertEqual(self._state("old"), "cancelled")
		self.assertEqual(frappe.db.get_value(TURN, "old", "reserved"), 0)
		markers = frappe.get_all(
			MSG,
			filters={"conversation": conv, "role": "assistant", "error": admission.AGE_OUT_REASON},
			pluck="name",
		)
		self.assertEqual(len(markers), 1, "age-out leaves a durable transcript marker")


# --------------------------------------------------------------------------- #
# CDX-8 — cancel routes by state, clears the reserved credit
# --------------------------------------------------------------------------- #


class TestCancelCreditLeak(_AdmissionTestCase):
	def test_reserved_queued_cancel_frees_credit_immediately(self):
		# CDX-8: a reserved-but-unclaimed queued turn cancelled must CLEAR reserved +
		# expiry atomically, freeing the shard credit at once (not leaking it until the
		# ~900s reservation TTL).
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		rid = "adm_cancel_rsv"
		self._insert_turn(
			conv,
			rid,
			seed,
			"queued",
			version=0,
			reserved=1,
			reservation_expires_at=frappe.utils.add_to_date(None, seconds=900),
		)
		target = admission.DEFAULT_RELAY_TARGET
		self.assertEqual(pump._pump_local_reservations(target), 1, "credit reserved before cancel")
		res = admission.cancel_queued_turn(rid)
		self.assertTrue(res["ok"])
		self.assertEqual(res["path"], "queued")
		self.assertEqual(self._state(rid), "cancelled")
		self.assertEqual(int(frappe.db.get_value(TURN, rid, "reserved")), 0, "reserved cleared")
		self.assertIsNone(frappe.db.get_value(TURN, rid, "reservation_expires_at"), "expiry cleared")
		self.assertEqual(pump._pump_local_reservations(target), 0, "credit freed immediately")

	def test_preparing_cancel_end_to_end(self):
		# CDX-8: a preparing/ready turn cancel routes to cancel_preparing_or_ready
		# (release credit) + cleans the assistant placeholder (no stuck spinner).
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		amsg = self._mk_msg(conv, 2, role="assistant", content="", streaming=1)
		rid = "adm_cancel_prep"
		self._insert_turn(
			conv,
			rid,
			seed,
			"preparing",
			version=2,
			reserved=1,
			assistant_message=amsg,
			reservation_expires_at=None,
		)
		res = admission.cancel_queued_turn(rid)
		self.assertTrue(res["ok"])
		self.assertEqual(res["path"], "preparing_ready")
		self.assertEqual(self._state(rid), "cancelled")
		self.assertEqual(int(frappe.db.get_value(TURN, rid, "reserved")), 0, "credit released")
		self.assertEqual(int(frappe.db.get_value(MSG, amsg, "streaming")), 0, "placeholder cleaned")

	def test_cancel_dispatched_turn_reports_not_cancelled(self):
		# A turn that already advanced past preparing/ready cannot be cancelled here —
		# the endpoint returns ok=False so the UI keeps its chip.
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		rid = "adm_cancel_disp"
		self._insert_turn(conv, rid, seed, "dispatching", version=3, reserved=1)
		res = admission.cancel_queued_turn(rid)
		self.assertFalse(res["ok"])
		self.assertEqual(self._state(rid), "dispatching", "dispatched turn untouched")


class TestFileBoxHasItsOwnQueue(_AdmissionTestCase):
	"""#1567: File Box drops (background turns) wait in their own line. A big batch no
	longer fills the queue that typed messages use, and it is not cancelled after the
	15 minutes a typed message may wait."""

	def _queue(self, count, turn_class, minutes_ago=0):
		conv = self._mk_conv()
		at = frappe.utils.add_to_date(None, minutes=-minutes_ago)
		runs = []
		for i in range(count):
			rid = f"adm_fb_{turn_class[:2]}_{minutes_ago}_{i}"
			self._insert_turn(
				conv,
				rid,
				self._mk_msg(conv, i + 1),
				"queued",
				version=0,
				turn_class=turn_class,
				enqueued_at=at,
			)
			runs.append(rid)
		return runs

	def test_a_full_file_box_line_does_not_refuse_typed_chat(self):
		self._queue(admission.MAX_QUEUE_DEPTH, "background")
		conv = self._mk_conv()
		self.assertFalse(admission.shard_overloaded(conv))
		self.assertTrue(self._accept(conv, "adm_fb_typed", self._mk_msg(conv, 1))["ok"])

	def test_typed_chat_keeps_its_limit_of_25(self):
		self._queue(admission.MAX_QUEUE_DEPTH, "interactive")
		conv = self._mk_conv()
		self.assertTrue(admission.shard_overloaded(conv))
		res = self._accept(conv, "adm_fb_typed_full", self._mk_msg(conv, 1))
		self.assertTrue(res.get("overloaded"))

	def test_the_file_box_line_has_its_own_limit(self):
		self._queue(3, "background")
		conv = self._mk_conv()
		with patch.object(admission, "MAX_BACKGROUND_QUEUE_DEPTH", 3):
			self.assertTrue(admission.shard_overloaded(conv, background=True))
			res = self._accept(conv, "adm_fb_drop_full", self._mk_msg(conv, 1), turn_class="background")
			self.assertTrue(res.get("overloaded"))
			self.assertFalse(admission.shard_overloaded(conv))

	def test_a_queued_file_drop_outlives_the_typed_age_out(self):
		typed = self._queue(1, "interactive", minutes_ago=20)
		drop = self._queue(1, "background", minutes_ago=20)
		old_drop = self._queue(1, "background", minutes_ago=5 * 60)
		admission._sweep_age_out(set())
		self.assertEqual(self._state(typed[0]), "cancelled")
		self.assertEqual(self._state(drop[0]), "queued")
		self.assertEqual(self._state(old_drop[0]), "cancelled")

	def test_the_age_out_guard_reads_the_turn_class(self):
		from jarvis.chat import turn_state as ts

		drop = self._queue(1, "background", minutes_ago=20)
		old_drop = self._queue(1, "background", minutes_ago=5 * 60)
		self.assertFalse(ts.cancel_queued_max_age(drop[0], 0, "aged"))
		self.assertTrue(ts.cancel_queued_max_age(old_drop[0], 0, "aged"))

	def test_a_browser_cannot_pick_the_background_line(self):
		# background=1 from a request is ignored: only a server-set origin makes a send
		# unattended, so a user cannot skip the typed limit of 25.
		from jarvis.permissions import message_origin

		def send(conv):
			with patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None):
				return chat_api.send_message(conversation=conv, message="hello there", background=1)

		browser = self._mk_conv()
		self.assertTrue(send(browser)["ok"])
		self.assertEqual(frappe.db.get_value(TURN, {"conversation": browser}, "turn_class"), "interactive")
		drop = self._mk_conv()
		with message_origin("file_box"):
			self.assertTrue(send(drop)["ok"])
		self.assertEqual(frappe.db.get_value(TURN, {"conversation": drop}, "turn_class"), "background")


class TestStopForAFinishedRun(_AdmissionTestCase):
	"""#448: a Stop for run A that arrives after A ended, while turn B of the same chat is
	unfinished (a continuation, a macro step, a queued follow-up), must leave B alone:
	no cancel, no card or approval sweep, and an honest ``ok`` False."""

	def _cancel_requested(self, run_id):
		return int(frappe.db.get_value(TURN, run_id, "cancel_requested") or 0)

	def test_a_late_stop_leaves_the_running_turn_alone(self):
		conv = self._mk_conv()
		self._insert_turn(conv, "adm_448_a", self._mk_msg(conv, 1), "done", version=5)
		self._insert_turn(conv, "adm_448_b", self._mk_msg(conv, 2), "dispatching", version=3)
		with patch("jarvis.api._request_autorun_clear") as autorun_clear:
			res = chat_api.stop_run(conv, "adm_448_a")
		self.assertFalse(res["ok"])
		self.assertEqual(self._cancel_requested("adm_448_b"), 0)
		autorun_clear.assert_not_called()

	def test_a_late_stop_leaves_a_queued_follow_up_alone(self):
		conv = self._mk_conv()
		self._insert_turn(conv, "adm_448_c", self._mk_msg(conv, 1), "done", version=5)
		self._insert_turn(conv, "adm_448_d", self._mk_msg(conv, 2), "queued", version=0)
		self.assertFalse(chat_api.stop_run(conv, "adm_448_c")["ok"])
		self.assertEqual(self._state("adm_448_d"), "queued")

	def test_a_stop_naming_the_running_turn_still_marks_it(self):
		conv = self._mk_conv()
		self._insert_turn(conv, "adm_448_e", self._mk_msg(conv, 1), "dispatching", version=3)
		chat_api.stop_run(conv, "adm_448_e")
		self.assertEqual(self._cancel_requested("adm_448_e"), 1)

	def test_a_stop_naming_another_run_does_not_mark_the_running_turn(self):
		conv = self._mk_conv()
		self._insert_turn(conv, "adm_448_f", self._mk_msg(conv, 1), "dispatching", version=3)
		chat_api.stop_run(conv, "not-a-turn-of-this-chat")
		self.assertEqual(self._cancel_requested("adm_448_f"), 0)


class TestStopOnAWaitingReply(_AdmissionTestCase):
	"""The composer's Stop calls ``stop_run``. A reply still queued for a slot was never
	cancelled by it: Stop said "Stopped." and the reply ran later. The composer sends
	no run id until run:start, so both shapes are covered."""

	def test_stop_with_the_waiting_run_id_cancels_it(self):
		conv = self._mk_conv()
		self._insert_turn(conv, "adm_stop_q1", self._mk_msg(conv, 1), "queued", version=0)
		self.assertTrue(chat_api.stop_run(conv, "adm_stop_q1")["ok"])
		self.assertEqual(self._state("adm_stop_q1"), "cancelled")

	def test_stop_without_a_run_id_cancels_the_waiting_reply(self):
		conv = self._mk_conv()
		self._insert_turn(conv, "adm_stop_q2", self._mk_msg(conv, 1), "queued", version=0)
		self.assertTrue(chat_api.stop_run(conv)["ok"])
		self.assertEqual(self._state("adm_stop_q2"), "cancelled")

	def test_stop_cancels_every_waiting_turn_and_still_sweeps(self):
		# Stop means nothing more runs, and its card and approval sweeps still apply.
		conv = self._mk_conv()
		self._insert_turn(conv, "adm_stop_q3", self._mk_msg(conv, 1), "queued", version=0)
		self._insert_turn(conv, "adm_stop_q4", self._mk_msg(conv, 2), "queued", version=0)
		with patch("jarvis.api._request_autorun_clear") as autorun_clear:
			chat_api.stop_run(conv)
		self.assertEqual([self._state(r) for r in ("adm_stop_q3", "adm_stop_q4")], ["cancelled"] * 2)
		autorun_clear.assert_called_once_with(conv)

	def test_stop_on_a_running_reply_leaves_a_waiting_follow_up(self):
		conv = self._mk_conv()
		self._insert_turn(conv, "adm_stop_run", self._mk_msg(conv, 1), "dispatching", version=3)
		self._insert_turn(conv, "adm_stop_next", self._mk_msg(conv, 2), "queued", version=0)
		chat_api.stop_run(conv)
		chat_api.stop_run(conv, "adm_stop_run")
		self.assertEqual(self._state("adm_stop_next"), "queued")

	def test_stop_for_another_run_leaves_a_queued_reply(self):
		conv = self._mk_conv()
		self._insert_turn(conv, "adm_stop_q5", self._mk_msg(conv, 1), "queued", version=0)
		chat_api.stop_run(conv, "some-other-run")
		self.assertEqual(self._state("adm_stop_q5"), "queued")

	def test_a_failing_queued_cancel_does_not_fail_stop_or_its_sweeps(self):
		conv = self._mk_conv()
		with (
			patch.object(admission, "cancel_queued_on_stop", side_effect=RuntimeError("db hiccup")),
			patch("jarvis.api._request_autorun_clear") as autorun_clear,
		):
			self.assertTrue(chat_api.stop_run(conv)["ok"])
		autorun_clear.assert_called_once_with(conv)

	def test_one_failing_hand_over_does_not_skip_the_others(self):
		conv = self._mk_conv()
		self._insert_turn(conv, "adm_stop_q6", self._mk_msg(conv, 1), "queued", version=0)
		self._insert_turn(conv, "adm_stop_q7", self._mk_msg(conv, 2), "queued", version=0)
		finished = []

		def finish(run_id, *args, **kwargs):
			finished.append(run_id)
			if run_id == "adm_stop_q6":
				raise RuntimeError("publish down")

		with patch.object(admission, "_finish_pre_dispatch_cancel", side_effect=finish):
			self.assertTrue(admission.cancel_queued_on_stop(conv, None))
		self.assertEqual(finished, ["adm_stop_q6", "adm_stop_q7"])
		self.assertEqual([self._state(r) for r in ("adm_stop_q6", "adm_stop_q7")], ["cancelled"] * 2)


# --------------------------------------------------------------------------- #
# CDX-9 — enqueue-failure compensation (both admit + promote paths)
# --------------------------------------------------------------------------- #


class TestEnqueueCompensation(_AdmissionTestCase):
	def test_accept_enqueue_failure_compensates_to_queued(self):
		# CDX-9: dispatch() (the RQ enqueue) fails AFTER the admission commit — the
		# credit must not strand; compensate CAS dispatching->queued + release.
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		rid = "adm_enq_fail"

		def boom():
			raise RuntimeError("redis down")

		with patch.object(admission, "_max_inflight", return_value=4):
			res = admission.accept_or_queue(
				conversation=conv, run_id=rid, seed_message=seed, turn_class="interactive", dispatch=boom
			)
		self.assertTrue(res["ok"])
		self.assertFalse(res["dispatched"], "not a false 'dispatched' on enqueue failure")
		self.assertTrue(res.get("dispatch_failed"))
		self.assertEqual(self._state(rid), "queued", "compensated back to queued")
		self.assertEqual(int(frappe.db.get_value(TURN, rid, "reserved")), 0, "reservation released")
		self.assertIsNone(frappe.db.get_value(TURN, rid, "reservation_expires_at"))

	def test_promote_enqueue_failure_compensates_to_queued(self):
		# CDX-9: the same compensation for the promotion path (_dispatch_promoted raises).
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		rid = "adm_promote_fail"
		self._insert_turn(conv, rid, seed, "queued", version=0)
		target = admission.DEFAULT_RELAY_TARGET
		with (
			patch.object(admission, "_max_inflight", return_value=4),
			patch.object(admission, "_dispatch_promoted", side_effect=RuntimeError("redis down")),
		):
			admission.promote_next(target)
		self.assertEqual(self._state(rid), "queued", "compensated back to queued after failed promote")
		self.assertEqual(int(frappe.db.get_value(TURN, rid, "reserved")), 0)
		self.assertIsNone(frappe.db.get_value(TURN, rid, "reservation_expires_at"))


# --------------------------------------------------------------------------- #
# CDX-10 — cutover preflight (legacy-overlap detector)
# --------------------------------------------------------------------------- #


class TestCutoverPreflight(_AdmissionTestCase):
	class _FakeReg:
		def __init__(self, *a, **k):
			pass

		def get_job_ids(self):
			return []

	def test_detects_legacy_turn_job(self):
		site = frappe.local.site
		legacy_id = f"{site}||jarvis-turn|msgX|a0"

		class _FakeQ:
			def get_job_ids(self_inner):
				return [legacy_id, f"{site}||other|job"]

		with (
			patch("frappe.utils.background_jobs.get_queues", return_value=[_FakeQ()]),
			patch("rq.registry.StartedJobRegistry", self._FakeReg),
		):
			n, ids, scan_ok = admission._legacy_turn_jobs()
		self.assertEqual(n, 1, "only the jarvis-turn::* job matched")
		self.assertIn(legacy_id, ids)
		self.assertTrue(scan_ok, "a clean scan reports scan_ok=True")

	def test_preflight_verdict_drain_first_with_legacy_job(self):
		legacy_id = f"{frappe.local.site}||jarvis-turn|msgY|a0"

		class _FakeQ:
			def get_job_ids(self_inner):
				return [legacy_id]

		with (
			patch("frappe.utils.background_jobs.get_queues", return_value=[_FakeQ()]),
			patch("rq.registry.StartedJobRegistry", self._FakeReg),
			patch.object(admission, "_legacy_streaming_count", return_value=0),
		):
			res = admission.pump_cutover_preflight()
		self.assertFalse(res["clear"])
		self.assertEqual(res["verdict"], "drain_first")
		self.assertEqual(res["legacy_jobs"], 1)

	def test_preflight_clear_when_no_legacy_activity(self):
		with (
			patch("frappe.utils.background_jobs.get_queues", return_value=[]),
			patch("rq.registry.StartedJobRegistry", self._FakeReg),
			patch.object(admission, "_legacy_streaming_count", return_value=0),
		):
			res = admission.pump_cutover_preflight()
		self.assertTrue(res["clear"])
		self.assertEqual(res["verdict"], "clear")
		self.assertEqual(res["legacy_jobs"], 0)

	def test_preflight_fails_closed_on_scan_exception(self):
		# CDX-10: a queue/registry probe exception must NOT be swallowed into clear=True.
		# The scan is incomplete => scan_ok=False => verdict "scan_failed", clear=False.
		def _boom():
			raise RuntimeError("redis down")

		with (
			patch("frappe.utils.background_jobs.get_queues", side_effect=_boom),
			patch.object(admission, "_legacy_streaming_count", return_value=0),
		):
			res = admission.pump_cutover_preflight()
		self.assertFalse(res["clear"], "a faulted scan can NEVER report clear")
		self.assertEqual(res["verdict"], "scan_failed")
		self.assertFalse(res["scan_ok"])
		self.assertIn("error", res)

	def test_cutover_execute_recheck_catches_straggler(self):
		# CDX-10/CDX-21: pump_cutover_execute is ONE pass — preflight clear -> flip the ROW
		# (uncommitted) -> IMMEDIATE re-check. A legacy job that raced into that window flips the
		# re-check to drain_first, so execute ROLLS BACK the uncommitted row flip and reports RETRY.
		# Under the CDX-21 ordering NO config mirror is written on the revert path (the mirror is
		# written only AFTER a successful commit), so cfg_writes stays empty.
		clear = {"clear": True, "verdict": "clear", "scan_ok": True, "legacy_jobs": 0, "legacy_streaming": 0}
		straggler = {
			"clear": False,
			"verdict": "drain_first",
			"scan_ok": True,
			"legacy_jobs": 1,
			"legacy_streaming": 0,
		}
		cfg_writes = []
		with (
			patch.object(admission, "pump_cutover_preflight", side_effect=[dict(clear), dict(straggler)]),
			patch(
				"frappe.installer.update_site_config",
				side_effect=lambda k, v, *a, **kw: cfg_writes.append((k, v)),
			),
		):
			res = admission.pump_cutover_execute()
		self.assertFalse(res["done"], "a straggler in the window blocks the cutover")
		self.assertEqual(res["verdict"], "retry")
		self.assertEqual(res["action"], "reverted")
		# CDX-21: the row flip was uncommitted (rolled back), and the mirror is only written after
		# a successful commit — so nothing was mirrored on the revert.
		self.assertEqual(cfg_writes, [], "CDX-21: nothing mirrored on the revert path")

	def test_cutover_execute_commits_when_recheck_still_clear(self):
		# CDX-10/CDX-21: both passes clear => commit the ROW flip, THEN mirror the config ONCE
		# (absent = ON) AFTER the commit. done=True.
		clear = {"clear": True, "verdict": "clear", "scan_ok": True, "legacy_jobs": 0, "legacy_streaming": 0}
		cfg_writes = []
		with (
			patch.object(admission, "pump_cutover_preflight", side_effect=[dict(clear), dict(clear)]),
			patch(
				"frappe.installer.update_site_config",
				side_effect=lambda k, v, *a, **kw: cfg_writes.append((k, v)),
			),
		):
			res = admission.pump_cutover_execute()
		self.assertTrue(res["done"])
		self.assertEqual(res["action"], "cutover")
		self.assertEqual(cfg_writes, [("jarvis_pump_enabled", "None")], "mirror written once, after commit")

	def test_legacy_gate_reroutes_instead_of_enqueue_when_pump_flipped(self):
		# CDX-10 (forward, deterministic): a PURE-LEGACY sender reaches the enqueue boundary
		# and its under-lock gate re-check observes pump-ON (the cutover flipped it). It must
		# NOT enqueue an invisible legacy job — it reroutes to the pump accept path.
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		run_id = "cutover_gate_logic"
		kwargs = {"conversation_id": conv, "message_id": seed, "run_id": run_id, "enqueued_at_ms": 1}
		enqueued, rerouted = [], []
		with (
			patch.object(admission, "turn_machine_enabled", return_value=True),  # flipped to pump-ON
			patch("frappe.enqueue", side_effect=lambda *a, **k: enqueued.append(k.get("job_id"))),
			patch.object(
				admission,
				"accept_or_queue",
				side_effect=lambda **k: (
					rerouted.append(k["run_id"]) or {"ok": True, "dispatched": False, "run_id": k["run_id"]}
				),
			),
		):
			chat_api._dispatch_turn(kwargs, cutover_gate=True)
		self.assertEqual(enqueued, [], "CDX-10: no legacy RQ job enqueued after the flip")
		self.assertEqual(rerouted, [run_id], "the turn rerouted to the pump accept path")

	def test_legacy_gate_still_enqueues_when_site_stays_legacy(self):
		# CDX-10: the gate is transparent on a genuinely-legacy site — under the held lock it
		# re-checks, sees legacy, and enqueues exactly as before (no behavior change off the
		# cutover window).
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		run_id = "cutover_gate_legacy"
		kwargs = {"conversation_id": conv, "message_id": seed, "run_id": run_id, "enqueued_at_ms": 1}
		enqueued, rerouted = [], []
		with (
			patch.object(admission, "turn_machine_enabled", return_value=False),  # still legacy
			patch.dict(frappe.local.conf, {"socketio_backend": ""}),  # node backend -> the RQ path
			patch("frappe.enqueue", side_effect=lambda *a, **k: enqueued.append(k.get("job_id"))),
			patch.object(admission, "accept_or_queue", side_effect=lambda **k: rerouted.append(k["run_id"])),
		):
			chat_api._dispatch_turn(kwargs, cutover_gate=True)
		self.assertEqual(len(enqueued), 1, "still-legacy: the RQ job enqueues under the held lock")
		self.assertEqual(rerouted, [], "no reroute when the site stays legacy")

	def test_accept_reads_pump_mode_under_the_shard_lock(self):
		# CDX-10 (reverse direction): accept_or_queue reads pump-vs-legacy mode AFTER acquiring
		# the shard lock (the cutover gate), so a flip-back cutover_execute commits under that
		# lock cannot interleave between the branch decision and the durable insert — a pump
		# sender never strands a pump-style Turn the draining pump won't promote.
		order = []
		real_lock = admission._lock_shard

		def rec_lock(t):
			order.append("lock")
			return real_lock(t)

		def rec_mode(*a, **k):
			order.append("mode")
			# legacy branch — avoids pump ensure/wake side effects (CDX-21 sweep note: accept_or_queue
			# now derives both decisions from this ONE row-predicate read).
			return {"mode": "legacy", "pump_active": False, "configured": False}

		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		with (
			patch.object(admission, "_lock_shard", side_effect=rec_lock),
			patch.object(pump, "transport_predicates_from_row", side_effect=rec_mode),
			patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None),
		):
			admission.accept_or_queue(
				conversation=conv, run_id="rev_mode", seed_message=seed, dispatch=lambda: None
			)
		self.assertEqual(order[:1], ["lock"], "the shard lock is taken FIRST")
		self.assertIn("mode", order, "pump mode is read")
		self.assertLess(order.index("lock"), order.index("mode"), "pump mode read UNDER the shard lock")


# --------------------------------------------------------------------------- #
# CDX-10 — DB-authoritative transport mode (honest real-config-snapshot tests)
# --------------------------------------------------------------------------- #


class TestCutoverDbAuthoritativeMode(FrappeTestCase):
	"""CDX-10 — the transport decision is DB-AUTHORITATIVE: every dispatch-deciding read takes
	the shard control row's ``transport_mode`` under the lock it holds, NOT the request-local
	``frappe.conf`` snapshot (which frappe.init froze at request start and a cutover's
	update_site_config never refreshes for an already-initialized request). These tests
	initialize requests with GENUINELY DIFFERENT frappe.local.conf snapshots + a REAL committed
	row — no patched turn_machine_enabled / pump_mode_active shared flag — so they exercise the
	exact Frappe request-local-config behavior codex flagged."""

	def setUp(self):
		_ensure_test_user()
		self._orig_user = frappe.session.user
		frappe.set_user(TEST_USER)
		_cleanup()
		admission._ensure_control_row(admission.DEFAULT_RELAY_TARGET)

	def tearDown(self):
		# Reset the fenced ROW so other suites fall back to config (patterntest: pump ABSENT).
		try:
			frappe.db.set_value(
				PUMP, admission.DEFAULT_RELAY_TARGET, "transport_mode", None, update_modified=False
			)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
		_cleanup()
		frappe.set_user(self._orig_user)

	# ---- helpers ---------------------------------------------------------- #

	def _mk_conv(self):
		doc = frappe.get_doc({"doctype": CONV, "title": "New chat", "status": "Active"})
		doc.flags.ignore_permissions = True
		doc.insert()
		frappe.db.commit()
		return doc.name

	def _mk_msg(self, conv, seq, role="user", content="hi", **extra):
		doc = frappe.get_doc(
			{"doctype": MSG, "conversation": conv, "seq": seq, "role": role, "content": content, **extra}
		)
		doc.flags.ignore_permissions = True
		doc.insert()
		frappe.db.commit()
		return doc.name

	def _set_row_mode(self, mode):
		frappe.db.set_value(
			PUMP, admission.DEFAULT_RELAY_TARGET, "transport_mode", mode, update_modified=False
		)
		frappe.db.commit()

	# ---- forward (a): a paused legacy sender routes per the ROW after cutover ---- #

	def _run_forward_paused_sender(self, phase0):
		# A REAL legacy sender (its frappe.local.conf pinned to the explicit kill switch = 0) is
		# paused at the enqueue boundary while a REAL pump_cutover_execute flips the DB-authoritative
		# transport_mode ROW to 'pump' on a SEPARATE connection. Released, the sender re-checks under
		# the shard lock and — because it reads the ROW, not its stale conf — reroutes: NO legacy job.
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		run_id = f"cdx10_fwd_p{phase0}"
		self._set_row_mode(pump._MODE_LEGACY)  # pre-cutover committed state
		site = frappe.local.site
		c_done = threading.Event()
		enqueued, rerouted, errors = [], [], []

		def fake_scan(*a, **k):
			return {
				"clear": True,
				"verdict": "clear",
				"scan_ok": True,
				"legacy_jobs": 0,
				"legacy_streaming": 0,
			}

		def cutover_worker():
			frappe.init(site=site)
			frappe.connect()
			frappe.set_user(TEST_USER)
			try:
				with (
					patch.object(admission, "pump_cutover_preflight", side_effect=fake_scan),
					patch("frappe.installer.update_site_config", side_effect=lambda *a, **k: None),
				):
					res = admission.pump_cutover_execute()
					if not res.get("done"):
						errors.append(("C", res))
			except Exception as e:
				errors.append(("C", repr(e)))
			finally:
				try:
					frappe.db.commit()
				finally:
					c_done.set()
					frappe.destroy()

		def sender_worker():
			frappe.init(site=site)
			frappe.connect()
			frappe.set_user(TEST_USER)
			try:
				# GENUINE stale snapshot: this request initialized while the kill switch was ON.
				frappe.local.conf["jarvis_pump_enabled"] = 0
				frappe.local.conf[admission.FLAG] = phase0
				c_done.wait(timeout=20)  # paused at the boundary until the cutover committed
				kwargs = {"conversation_id": conv, "message_id": seed, "run_id": run_id, "enqueued_at_ms": 1}
				with (
					patch("frappe.enqueue", side_effect=lambda *a, **k: enqueued.append(k.get("job_id"))),
					patch.object(
						admission,
						"accept_or_queue",
						side_effect=lambda **k: (
							rerouted.append(k["run_id"])
							or {"ok": True, "dispatched": False, "run_id": k["run_id"]}
						),
					),
				):
					chat_api._dispatch_turn(kwargs, cutover_gate=True)
			except Exception as e:
				errors.append(("S", repr(e)))
			finally:
				try:
					frappe.db.commit()
				finally:
					frappe.destroy()

		tC = threading.Thread(target=cutover_worker)
		tS = threading.Thread(target=sender_worker)
		tC.start()
		tS.start()
		tC.join(timeout=30)
		tS.join(timeout=30)
		self.assertEqual(errors, [], f"worker error: {errors}")
		self.assertEqual(
			frappe.db.get_value(PUMP, admission.DEFAULT_RELAY_TARGET, "transport_mode"),
			pump._MODE_PUMP,
			"the cutover committed transport_mode=pump on the ROW",
		)
		self.assertEqual(
			enqueued, [], "CDX-10: NO legacy job landed — the sender routed per the ROW, not its stale conf=0"
		)
		self.assertEqual(rerouted, [run_id], "the paused legacy sender rerouted to the pump accept path")

	def test_paused_legacy_sender_routes_per_row_phase0_on(self):
		self._run_forward_paused_sender(phase0=1)

	def test_paused_legacy_sender_routes_per_row_phase0_off(self):
		self._run_forward_paused_sender(phase0=0)

	# ---- reverse (b): a sender with a stale ON conf, ROW reverted to legacy ---- #

	def _run_reverse_reverted_sender(self, phase0):
		# A sender whose frappe.local.conf initialized in the brief absent/ON window (pump ON) reaches
		# accept_or_queue AFTER the executor reverted the ROW to legacy. Because accept reads the ROW
		# under the lock (not its stale ON conf), it must NOT create a pump-owned Turn.
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		run_id = f"cdx10_rev_p{phase0}"
		self._set_row_mode(pump._MODE_LEGACY)  # the executor reverted here (committed)
		dispatched = []
		with (
			patch.dict(frappe.local.conf, {"jarvis_pump_enabled": None, admission.FLAG: phase0}),
			patch.object(admission, "_max_inflight", return_value=4),
		):
			# Sanity: the STALE conf snapshot genuinely says pump-ON (what a conf-based decision
			# would wrongly follow).
			self.assertTrue(pump.pump_mode_active(), "the request's conf snapshot says pump-ON")
			res = admission.accept_or_queue(
				conversation=conv,
				run_id=run_id,
				seed_message=seed,
				dispatch=lambda: dispatched.append(run_id),
			)
		# The decision followed the ROW (legacy), NOT the conf (ON): never a pump-owned Turn.
		self.assertFalse(
			res.get("pump"), "CDX-10: no pump-owned turn — the ROW (legacy) decided, not the stale ON conf"
		)
		turn_state = frappe.db.get_value(TURN, run_id, "state")
		if phase0:
			# Phase-0 still owns it (admission on, pump legacy) → a legacy-driven phase-0 Turn.
			self.assertIsNotNone(turn_state, "phase-0 admits/queues the turn (legacy-driven, not pump-owned)")
		else:
			# Both pump and Phase-0 off → NO machine Turn (would strand); legacy fallback dispatches.
			self.assertIsNone(turn_state, "no stranded machine Turn row is created when the machine is off")
			self.assertTrue(res.get("legacy_fallback"), "reverts to a pure-legacy dispatch")
			self.assertEqual(dispatched, [run_id], "the legacy job is dispatched exactly once")

	def test_reverted_sender_no_pump_turn_phase0_on(self):
		self._run_reverse_reverted_sender(phase0=1)

	def test_reverted_sender_no_pump_turn_phase0_off(self):
		self._run_reverse_reverted_sender(phase0=0)


class TestRerouteResultPropagation(_AdmissionTestCase):
	"""CDX-19 — the legacy->pump reroute must PROPAGATE accept_or_queue's result (queued
	position / honest overload rejection) back through _dispatch_turn to the caller, exactly
	like the machine branch. Under _AdmissionTestCase the pump predicates are pinned off and
	Phase-0 admission is on, so turn_machine_enabled(from_db=True) is True and _dispatch_turn's
	cutover gate reroutes into the (real) Phase-0 accept path."""

	def test_reroute_returns_queued_result_with_position(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		# Occupy the conversation with a live dispatching turn (single-flight → the new turn queues).
		self._insert_turn(conv, "occupier", seed, "dispatching")
		seed2 = self._mk_msg(conv, 2)
		run_id = "reroute_queued"
		kwargs = {"conversation_id": conv, "message_id": seed2, "run_id": run_id, "enqueued_at_ms": 1}
		with patch.object(admission, "_max_inflight", return_value=4):
			res = chat_api._dispatch_turn(kwargs, cutover_gate=True)
		self.assertIsInstance(res, dict, "CDX-19: the reroute result propagates through _dispatch_turn")
		self.assertFalse(res.get("dispatched"), "the rerouted turn is queued behind the occupier")
		self.assertIsNotNone(res.get("queued_position"), "the queued reroute carries a position (chip works)")
		self.assertEqual(self._state(run_id), "queued", "a durable queued Turn row exists (no orphan)")

	def test_full_queue_reroute_rejects_no_orphan_no_silent_ok(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		run_id = "reroute_overload"
		kwargs = {"conversation_id": conv, "message_id": seed, "run_id": run_id, "enqueued_at_ms": 1}
		with patch.object(admission, "MAX_QUEUE_DEPTH", 0):
			res = chat_api._dispatch_turn(kwargs, cutover_gate=True)
		self.assertIsInstance(res, dict)
		self.assertFalse(res.get("ok"), "CDX-19: a full-queue reroute is an HONEST rejection, not ok:true")
		self.assertTrue(res.get("overloaded"))
		self.assertIsNone(self._state(run_id), "no orphan Turn row created on overload rejection")

	def test_continuation_reroute_at_overload_still_queues(self):
		# R-7: a confirm CONTINUATION keeps its overload EXEMPTION through the reroute — it must
		# QUEUE (never reject) even at MAX_QUEUE_DEPTH. exempt_overload must survive the handoff:
		# _dispatch_turn -> _reroute_legacy_to_pump -> accept_or_queue.
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		run_id = "reroute_cont"
		kwargs = {"conversation_id": conv, "message_id": seed, "run_id": run_id, "enqueued_at_ms": 1}
		with (
			patch.object(admission, "MAX_QUEUE_DEPTH", 0),
			patch.object(admission, "_max_inflight", return_value=0),
		):
			res = chat_api._dispatch_turn(kwargs, cutover_gate=True, exempt_overload=True)
		self.assertIsInstance(res, dict)
		self.assertTrue(res.get("ok"), "the continuation is accepted (never rejected)")
		self.assertFalse(
			res.get("overloaded"), "R-7: the exemption survived the reroute — no overload rejection"
		)
		self.assertEqual(self._state(run_id), "queued", "the continuation is durably queued with a position")


class TestEnqueueOverloadFourCallers(_AdmissionTestCase):
	"""CDX-19 (residual) — an accept-gate OVERLOAD (MAX_QUEUE_DEPTH=0) must be handled HONESTLY
	at ALL FOUR real callers, not just the reroute helper: the seed is disposed of, NO Turn row
	is created, and the caller returns/defers correctly. Under _AdmissionTestCase the pump is
	pinned off + phase-0 on, so every caller takes the machine branch and accept_or_queue's
	overload guard fires deterministically at depth 0."""

	def test_send_message_at_depth0_rejects_deletes_seed_no_turn(self):
		conv = self._mk_conv()
		with (
			patch.object(admission, "MAX_QUEUE_DEPTH", 0),
			patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None),
		):
			res = chat_api.send_message(conversation=conv, message="hello there")
		self.assertFalse(res["ok"], "send is an honest rejection at overload")
		self.assertIn("busy", res["reason"].lower())
		self.assertEqual(frappe.db.count(MSG, {"conversation": conv, "role": "user"}), 0, "seed deleted")
		self.assertEqual(frappe.db.count(TURN, {"conversation": conv}), 0, "no Turn leaked")

	def test_retry_message_at_depth0_rejects_no_turn_keeps_seed(self):
		conv = self._mk_conv()
		u = self._mk_msg(conv, 1, role="user", content="do it")
		a = self._mk_msg(conv, 2, role="assistant", content="", error="boom")
		with (
			patch.object(admission, "MAX_QUEUE_DEPTH", 0),
			patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None),
		):
			res = chat_api.retry_message(a)
		self.assertFalse(res["ok"], "retry is an honest rejection at overload")
		self.assertIn("busy", (res.get("reason") or "").lower())
		self.assertEqual(frappe.db.count(TURN, {"conversation": conv}), 0, "no Turn leaked")
		# retry REUSES the existing user row (OAR-3) — it is NOT deleted on overload.
		self.assertTrue(frappe.db.exists(MSG, u), "retry keeps its reused historical seed")

	def test_enqueue_turn_macro_caller_at_depth0_deletes_seed_returns_rejection(self):
		# The macro/app-learning seam. hidden=True skips the session-key gateway handshake.
		conv = self._mk_conv()
		with patch.object(admission, "MAX_QUEUE_DEPTH", 0):
			out = chat_api._enqueue_turn(conv, "macro step", hidden=True, origin="macro")
		self.assertFalse(out.get("ok"), "typed rejection, never a silent ok:true")
		self.assertTrue(out.get("overloaded"))
		self.assertEqual(frappe.db.count(MSG, {"conversation": conv, "role": "user"}), 0, "seed deleted")
		self.assertEqual(frappe.db.count(TURN, {"conversation": conv}), 0, "no Turn leaked")

	def test_send_message_held_resume_is_exempt_at_depth0(self):
		# PR-2c: a held File Box resume (frappe.flags.jarvis_resume_exempt, server-set)
		# continues an already-decided approval, so it QUEUES at depth 0 - neither the
		# send_message pre-check nor accept_or_queue's locked check may bounce it.
		conv = self._mk_conv()
		frappe.flags.jarvis_resume_exempt = True
		try:
			with (
				patch.object(admission, "MAX_QUEUE_DEPTH", 0),
				patch.object(admission, "_max_inflight", return_value=0),
			):
				res = chat_api.send_message(conversation=conv, message="resume after approval")
		finally:
			frappe.flags.jarvis_resume_exempt = None
		self.assertTrue(res["ok"], res)
		self.assertEqual(frappe.db.count(MSG, {"conversation": conv, "role": "user"}), 1, "seed kept")
		self.assertEqual(frappe.db.count(TURN, {"conversation": conv}), 1, "a durable queued Turn exists")

	def test_enqueue_turn_continuation_exempt_never_rejected_at_depth0(self):
		# R-7: a confirm CONTINUATION (exempt_overload=True) always QUEUES, never rejects — even
		# at depth 0. Its seed is kept (a durable queued Turn owns it).
		conv = self._mk_conv()
		with (
			patch.object(admission, "MAX_QUEUE_DEPTH", 0),
			patch.object(admission, "_max_inflight", return_value=0),
		):
			out = chat_api._enqueue_turn(
				conv, "continue", hidden=True, exempt_overload=True, origin="continuation"
			)
		self.assertNotIn("overloaded", out, "the exemption survived — no rejection")
		self.assertEqual(frappe.db.count(TURN, {"conversation": conv}), 1, "a durable queued Turn exists")
		self.assertTrue(out.get("queued"))

	def test_redispatch_orphan_at_depth0_returns_overload_no_turn(self):
		conv = self._mk_conv()
		u = self._mk_msg(conv, 1, role="user")
		with (
			patch.object(admission, "MAX_BACKGROUND_QUEUE_DEPTH", 0),  # the re-dispatch is background
			patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None),
		):
			res = chat_api._redispatch_orphan(conv, u)
		self.assertIsInstance(res, dict, "the orphan redispatch returns the admission result")
		self.assertTrue(res.get("overloaded"), "a full queue yields an overload result, not a silent heal")
		self.assertEqual(frappe.db.count(TURN, {"conversation": conv}), 0, "no replacement Turn on overload")

	def test_redispatch_orphan_later_retry_succeeds_once_depth_frees(self):
		# First attempt overloads (no Turn); once depth frees the SAME re-dispatch heals.
		conv = self._mk_conv()
		u = self._mk_msg(conv, 1, role="user")
		with (
			patch.object(admission, "MAX_BACKGROUND_QUEUE_DEPTH", 0),  # the re-dispatch is background
			patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None),
		):
			res1 = chat_api._redispatch_orphan(conv, u)
		self.assertTrue(res1.get("overloaded"))
		self.assertEqual(frappe.db.count(TURN, {"conversation": conv}), 0)
		# Depth frees (default cap): the re-dispatch now creates a durable background Turn.
		with (
			patch.object(admission, "_max_inflight", return_value=4),
			patch.object(chat_api, "_dispatch_turn", side_effect=lambda *a, **k: None),
		):
			res2 = chat_api._redispatch_orphan(conv, u)
		self.assertFalse(bool(isinstance(res2, dict) and res2.get("overloaded")), "heals once capacity frees")
		row = frappe.db.get_value(
			TURN, {"conversation": conv, "seed_message": u}, ["turn_class", "state"], as_dict=True
		)
		self.assertIsNotNone(row, "a replacement Turn now exists")
		self.assertEqual(row["turn_class"], "background")


class TestTransportModeCommandCDX21(FrappeTestCase):
	"""CDX-21 — ONE operational source of truth. The transport commands COMMIT the row first, then
	best-effort mirror the config; a mirror failure NEVER unwinds the row, the mismatch is flagged
	+ telemetried, and the watchdog reconciles the mirror from the row. Both the fenced accept
	(transport_predicates_from_row) AND the lifecycle gate (pump_lifecycle_configured) read the
	ROW — so NO combination of row/mirror can admit pump work while suppressing its pump owner."""

	def setUp(self):
		_ensure_test_user()
		self._orig_user = frappe.session.user
		frappe.set_user(TEST_USER)  # System Manager (gate for the operator commands)
		self.target = f"cdx21-{frappe.generate_hash(length=8)}"
		from jarvis.chat import turn_state as ts

		ts._ensure_control_row(self.target)
		frappe.db.set_value(PUMP, self.target, "transport_mode", "pump", update_modified=False)
		frappe.db.commit()
		pump._LIFECYCLE_MODE_CACHE.pop(self.target, None)

	def tearDown(self):
		if frappe.db.exists(PUMP, self.target):
			frappe.delete_doc(PUMP, self.target, force=True, ignore_permissions=True)
		frappe.db.commit()
		pump._LIFECYCLE_MODE_CACHE.pop(self.target, None)
		frappe.set_user(self._orig_user)

	def _assert_no_split(self, target):
		"""The core CDX-21 invariant: the fenced accept predicate and the lifecycle gate NEVER
		disagree, because both read the authoritative ROW (whatever the config mirror says)."""
		pump._LIFECYCLE_MODE_CACHE.pop(target, None)
		accept_configured = pump.transport_predicates_from_row(target)["configured"]
		gate_configured = pump.pump_lifecycle_configured(target)
		self.assertEqual(
			accept_configured, gate_configured, "accept and lifecycle gate agree (both read the row)"
		)

	def test_mirror_write_failure_keeps_row_flags_mismatch(self):
		# Config-write failure (codex-named): the mirror write raises; the row commit stands, the
		# mismatch is flagged + telemetried, and accept/gate stay coherent (both read the row).
		events = []
		with (
			patch("frappe.installer.update_site_config", side_effect=RuntimeError("disk full")),
			patch.object(pump, "_telemetry", side_effect=lambda ev, **k: events.append(ev)),
		):
			res = admission.pump_set_transport_mode("legacy", relay_target=self.target)
		self.assertTrue(res["ok"])
		self.assertTrue(res["mirror_mismatch"], "the command reports the mirror failure")
		self.assertEqual(
			frappe.db.get_value(PUMP, self.target, "transport_mode"), "legacy", "the ROW committed"
		)
		self.assertEqual(int(frappe.db.get_value(PUMP, self.target, "mirror_mismatch") or 0), 1, "flag set")
		self.assertIn("transport_mode_mismatch", events, "mismatch telemetry fired")
		# No split: the gate reads row=legacy (suppresses the pump) — coherent with the fenced accept.
		self._assert_no_split(self.target)
		self.assertFalse(pump.pump_lifecycle_configured(self.target), "row=legacy ⇒ lifecycle inert")

	def test_watchdog_reconcile_repairs_mirror_from_row_both_directions(self):
		# Crash-cut / commit-ack ambiguity converge here: the ROW is durable truth but the config
		# mirror was left stale. reconcile_config_mirror (the default-shard watchdog step) rewrites
		# the config FROM the row, flags the mismatch WHILE they differ, and clears it once they agree.
		# Direction 1: row=legacy, config says pump (absent). Repair -> write 0, mismatch, telemetry.
		frappe.db.set_value(PUMP, self.target, "transport_mode", "legacy", update_modified=False)
		frappe.db.commit()
		writes, events = [], []
		with (
			patch(
				"frappe.installer.update_site_config",
				side_effect=lambda k, v, *a, **kw: writes.append((k, v)),
			),
			patch.object(pump, "_config_transport_mode", return_value="pump"),  # stale mirror
			patch.object(pump, "_telemetry", side_effect=lambda ev, **k: events.append(ev)),
		):
			mismatch = pump.reconcile_config_mirror(self.target)
		self.assertTrue(mismatch, "a divergence was found + repaired")
		self.assertEqual(writes, [("jarvis_pump_enabled", 0)], "config rewritten to the row's legacy mirror")
		self.assertIn("transport_mode_mismatch", events)
		self.assertEqual(
			int(frappe.db.get_value(PUMP, self.target, "mirror_mismatch") or 0), 1, "flag raised"
		)
		# Once the mirror agrees with the row, the reconcile clears the flag (idempotent, no write).
		writes2 = []
		with (
			patch(
				"frappe.installer.update_site_config",
				side_effect=lambda k, v, *a, **kw: writes2.append((k, v)),
			),
			patch.object(pump, "_config_transport_mode", return_value="legacy"),  # now agrees
		):
			mismatch2 = pump.reconcile_config_mirror(self.target)
		self.assertFalse(mismatch2, "no divergence once they agree")
		self.assertEqual(writes2, [], "no repair write when already consistent")
		self.assertEqual(
			int(frappe.db.get_value(PUMP, self.target, "mirror_mismatch") or 0), 0, "flag cleared"
		)

	def test_no_row_mirror_combination_admits_pump_while_suppressing_owner(self):
		# Exhaustive coherence: for EACH row mode, whatever the config mirror says, the fenced
		# accept and the lifecycle gate ALWAYS agree — so pump work can never be admitted while its
		# pump owner is suppressed (or vice versa). Config is patched to the OPPOSITE of the row.
		for row_mode, opp_conf in (("pump", "legacy"), ("legacy", "pump"), ("draining", "legacy")):
			frappe.db.set_value(PUMP, self.target, "transport_mode", row_mode, update_modified=False)
			frappe.db.commit()
			with patch.object(pump, "_config_transport_mode", return_value=opp_conf):
				self._assert_no_split(self.target)


class TestPhase0OwnerDecisionsReadRow(FrappeTestCase):
	"""CDX-21 (Residual A): the ACTUAL Phase-0 owner functions — promote_next, sweep, and the
	queued-cancel wake — decide OWNERSHIP from the AUTHORITATIVE shard ROW
	(``pump_lifecycle_configured``), NEVER the ``site_config`` mirror. Exercised through the real
	functions in BOTH mismatch directions on the site-wide default shard. (The prior 'exhaustive'
	test only compared predicates; codex flagged that it never called these functions.)"""

	TARGET = admission.DEFAULT_RELAY_TARGET

	def setUp(self):
		_ensure_test_user()
		self._orig_user = frappe.session.user
		frappe.set_user(TEST_USER)
		_cleanup()
		self._flag_patch = patch.dict(frappe.local.conf, {admission.FLAG: 1})
		self._flag_patch.start()
		from jarvis.chat import turn_state as ts

		ts._ensure_control_row(self.TARGET)
		self._prev_mode = frappe.db.get_value(PUMP, self.TARGET, "transport_mode")
		pump._LIFECYCLE_MODE_CACHE.pop(self.TARGET, None)

	def tearDown(self):
		frappe.db.set_value(PUMP, self.TARGET, "transport_mode", self._prev_mode, update_modified=False)
		frappe.db.commit()
		pump._LIFECYCLE_MODE_CACHE.pop(self.TARGET, None)
		self._flag_patch.stop()
		_cleanup()
		frappe.set_user(self._orig_user)

	def _set_row_mode(self, mode):
		frappe.db.set_value(PUMP, self.TARGET, "transport_mode", mode, update_modified=False)
		frappe.db.commit()
		pump._LIFECYCLE_MODE_CACHE.pop(self.TARGET, None)

	def _mk_conv(self):
		doc = frappe.get_doc({"doctype": CONV, "title": "New chat", "status": "Active"})
		doc.flags.ignore_permissions = True
		doc.insert()
		frappe.db.commit()
		return doc.name

	def _mk_msg(self, conv, seq):
		doc = frappe.get_doc(
			{
				"doctype": MSG,
				"conversation": conv,
				"seq": seq,
				"role": "user",
				"content": "hi",
				"streaming": 0,
			}
		)
		doc.flags.ignore_permissions = True
		doc.insert()
		frappe.db.commit()
		return doc.name

	def _queued_turn(self, conv, run_id, seed):
		frappe.get_doc(
			{
				"doctype": TURN,
				"run_id": run_id,
				"conversation": conv,
				"relay_target_id": self.TARGET,
				"turn_class": "interactive",
				"state": "queued",
				"version": 0,
				"seed_message": seed,
				"enqueued_at": frappe.utils.now(),
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()

	def test_sweep_steps_back_on_row_pump_config_legacy(self):
		# row=pump (authoritative) but config=legacy (stale/failed mirror). The sweep MUST step back —
		# the ROW says the pump owns the rows. The OLD code read config=legacy and would have
		# legacy-dispatched a pump-owned queued row (the exact two-engine collision codex walked).
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		self._queued_turn(conv, "q_sb", seed)
		self._set_row_mode("pump")
		with (
			patch.object(pump, "_config_transport_mode", return_value="legacy"),
			patch.object(admission, "_dispatch_promoted") as disp,
		):
			summary = admission.sweep()
		self.assertEqual(summary["promoted"], 0, "row=pump ⇒ sweep steps back regardless of config")
		disp.assert_not_called()
		self.assertEqual(frappe.db.get_value(TURN, "q_sb", "state"), "queued", "pump-owned row untouched")

	def test_promote_next_operates_on_row_legacy_config_pump(self):
		# row=legacy (kill switch) but config=pump. Phase-0 promote MUST run — the ROW says
		# Phase-0/legacy owns. The OLD code read config=pump and would have stepped back, stranding
		# the queued row until age-out.
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		self._queued_turn(conv, "q_op", seed)
		self._set_row_mode("legacy")
		with (
			patch.object(pump, "_config_transport_mode", return_value="pump"),
			patch.object(admission, "_dispatch_promoted") as disp,
			patch.object(admission, "_max_inflight", return_value=4),
		):
			n = admission.promote_next()
		self.assertEqual(n, 1, "row=legacy ⇒ Phase-0 promotes its own queued row")
		disp.assert_called_once()
		self.assertEqual(frappe.db.get_value(TURN, "q_op", "state"), "dispatching")

	def test_sweep_operates_on_row_legacy_config_pump(self):
		# Symmetric to promote: row=legacy ⇒ the sweep RUNS (and promotes) even if config=pump.
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		self._queued_turn(conv, "q_sw", seed)
		self._set_row_mode("legacy")
		with (
			patch.object(pump, "_config_transport_mode", return_value="pump"),
			patch.object(admission, "_dispatch_promoted") as disp,
			patch.object(admission, "_max_inflight", return_value=4),
		):
			summary = admission.sweep()
		self.assertEqual(summary["promoted"], 1, "row=legacy ⇒ sweep promotes Phase-0's own row")
		disp.assert_called_once()

	def test_cancel_wake_routes_by_row_not_config(self):
		# The queued-cancel wake reads the row: row=legacy ⇒ the legacy promote_next path, NOT the
		# pump ensure_pump/lpush wake — even though config=pump.
		conv = self._mk_conv()
		seed = self._mk_msg(conv, 1)
		self._queued_turn(conv, "q_cw", seed)
		self._set_row_mode("legacy")
		with (
			patch.object(pump, "_config_transport_mode", return_value="pump"),
			patch.object(pump, "ensure_pump") as ep,
			patch.object(admission, "promote_next") as pn,
		):
			res = admission.cancel_queued_turn("q_cw")
		self.assertTrue(res["ok"])
		ep.assert_not_called()
		pn.assert_called_once_with(self.TARGET)
