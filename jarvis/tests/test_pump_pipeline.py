"""WP-1d — end-to-end pump-pipeline tests (accept -> prepare -> dispatch ->
settle -> finalize) + the PANEL matrix rows WP-1d owns.

These drive the REAL prepare / settlement / finalize jobs in-process against the
real ``turn_state`` CAS library + WP-1b's transport double (only the gateway
socket + the agent pool checkout are faked). The two enrichment side effects
that do real HTTP/gateway work (rich outputs, usage poll) are mocked at their
boundary so the LEDGER machinery (claim/complete/force-done/finalize_done) runs
for real.

Coverage:
  * full pipeline: accept(pump) -> promote+prepare(REAL) -> ready -> pump dispatch
    -> frames -> terminal -> REAL settlement -> REAL finalize -> done, asserting
    every D1 spot-check owner ran its effect exactly once;
  * PANEL 4 (retry/orphan through the chokepoint: no duplicate user row, seq
    monotonic under the conv lock);
  * PANEL 5 (kill during preparing -> recovering -> queued -> fresh prepare;
    session at-most-once, OAR-4);
  * PANEL 8 (unfinishable enrichment -> force-done at 3 -> turn reaches done ->
    watchdog stops);
  * PANEL 10 (draining coexistence: new turns go legacy, dual-signal sees pump
    in-flight, promote/sweep step back);
  * two-writer settlement (pump terminal + racing recovery, both orders, side
    effects exactly once);
  * SUX-11 error-payload contract preserved through Turn.error/terminal_payload;
  * usage (turn_id) idempotency under finalize replay.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import frappe

from jarvis.chat import (
	admission,
	connector_focus,
	empty_reply_recovery,
	finalize,
	prepare,
	pump,
	settlement,
	turn_handler,
	txn,
)
from jarvis.chat import api as chat_api
from jarvis.chat import turn_state as ts
from jarvis.chat.error_taxonomy import classify_error_text
from jarvis.exceptions import AgentUnreachableError
from jarvis.tests._empty_reply_fixtures import MARKER_ONLY, ResendOn
from jarvis.tests._gateway_fixtures import install_synthetic_runtime_profile, transcript_message
from jarvis.tests._write_conflicts import set_value_conflict
from jarvis.tests.harness import transcripts
from jarvis.tests.harness.transcripts import EMPTY_REPLY
from jarvis.tests.race_harness import other_connection, snapshot_isolation_off, snapshot_isolation_on
from jarvis.tests.test_pump import TEST_USER, _PumpTestCase, _Recorder

CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
TURN = "Jarvis Chat Turn"
EFFECT = "Jarvis Turn Effect"
SESSION = "Jarvis Chat Session"


def _second_connection():
	"""A SEPARATE DB connection, so a write commits while the pump's transaction is
	open (a same-connection write would always be visible to it)."""
	from frappe.database import get_db

	conf = frappe.conf
	return get_db(
		socket=conf.db_socket,
		host=conf.db_host,
		port=conf.db_port,
		user=conf.db_user or conf.db_name,
		password=conf.db_password,
		cur_db_name=conf.db_name,
	)


def setUpModule():
	install_synthetic_runtime_profile()


class _FakeSess:
	"""In-process stand-in for a pooled AgentSession — the bootstrap RPCs
	(prepare) + the usage poll (finalize) with NO real socket."""

	def __init__(self):
		self._key = None
		self.model_patches: list = []
		self.created = 0
		# jarvis-admin-v2#753 self-repair surface. ``calls`` is the ordered gateway log;
		# describe defaults to a HEALTHY row so every existing test stays a plain probe.
		self.calls: list = []
		self.describe_result: object = {"sessionId": "s1", "archived": False}
		self.restore_error: BaseException | None = None

	def create_session(self, label: str = "x") -> str:
		self.created += 1
		self.calls.append(("create",))
		self._key = "sess-" + frappe.generate_hash(length=8)
		return self._key

	def set_session_model(self, key, ref):
		self.calls.append(("patch", key))
		self.model_patches.append((key, ref))

	def describe_session(self, key, *, timeout_s=5):
		self.calls.append(("describe", key))
		if isinstance(self.describe_result, BaseException):
			raise self.describe_result
		return self.describe_result

	def restore_session(self, key, session_id, *, timeout_s=5):
		self.calls.append(("restore", key, session_id))
		if self.restore_error is not None:
			raise self.restore_error
		return {}

	def get_session_messages(self, key, limit=5):
		return []

	def list_sessions(self):
		return [
			{
				"key": self._key,
				"totalTokensFresh": True,
				"inputTokens": 120,
				"outputTokens": 30,
				"totalTokens": 900,
				"model": "test-model",
			}
		]

	def close(self):
		pass


class _PipelineCase(_PumpTestCase):
	def setUp(self):
		super().setUp()
		self._pubs: list = []
		# Capture every fenced publish (turn_state routes them through
		# events.publish_to_user, imported into turn_state at module load).
		self._pub_patch = patch.object(
			ts, "publish_to_user", lambda user, payload: self._pubs.append(payload)
		)
		self._pub_patch.start()

	def tearDown(self):
		self._pub_patch.stop()
		# Clean the Jarvis Chat Session rows prepare created for this test's convs
		# (owned by TEST_USER — the seed-message sender / chat_user).
		try:
			frappe.db.delete(SESSION, {"user": TEST_USER})
		except Exception:
			pass
		super().tearDown()

	def _acquire_fresh(self, holder="pipe"):
		"""Force the shard lease vacant, then acquire — so repeated acquires within
		one test (subtests) never fail on a still-live 30s lease."""
		frappe.db.set_value(
			"Jarvis Relay Pump",
			self._target,
			"lease_expires_at",
			frappe.utils.add_to_date(None, seconds=-5),
			update_modified=False,
		)
		frappe.db.commit()
		won, epoch = ts.lease_acquire(self._target, holder)
		self.assertTrue(won, "fresh lease acquire failed")
		return epoch

	# ---- pump-on context + gateway mock ---------------------------------- #

	@contextmanager
	def _pump_on(self, *, ensure=None):
		"""Force pump-mode active + configured and stub the wake so accept/prepare
		never enqueue a real hop."""
		with (
			patch.object(pump, "pump_mode_active", return_value=True),
			patch.object(pump, "pump_configured", return_value=True),
			patch.object(pump, "ensure_pump", ensure or (lambda *a, **k: {"enqueued": False})),
			patch.object(pump, "lpush_wake", lambda *a, **k: None),
		):
			yield

	@contextmanager
	def _gateway(self, fake: _FakeSess):
		@contextmanager
		def _co(url):
			yield fake

		with patch("jarvis.chat.agent_session_pool.checkout", _co):
			yield

	@contextmanager
	def _mock_enrichment(self):
		"""Mock the enrichment effect BOUNDARIES (real HTTP/gateway/macro) with
		recorders; the finalize ledger loop itself stays real. The USAGE effect is mocked
		at the whole-effect boundary (``finalize._effect_usage``) rather than only its
		inner ``record_turn_usage`` — since CDX-6 a no-session-key/unmapped turn RETRIES
		inside ``_effect_usage`` (never a silent no-op), so a lifecycle test that just
		needs a turn to reach ``done`` mocks the effect to a clean success that mirrors the
		real R-4 ``usage_recorded`` guard (the real usage retry/attribution behaviour is
		covered end-to-end by TestUsageHonesty / TestUsageIdempotency)."""
		recs = {
			"rich": _Recorder(),
			"macro": _Recorder(),
			"applearn": _Recorder(),
			"title": _Recorder(),
			"usage": _Recorder(),
		}

		def _usage_effect_noop(ctx):
			recs["usage"](ctx)
			# Mirror the real effect's at-most-once R-4 guard so lifecycle tests both reach
			# `done` AND satisfy the guard-set assertion, without a live gateway poll.
			ts._run_cas(
				"UPDATE `tabJarvis Chat Turn` SET usage_recorded=1 WHERE name=%(r)s AND usage_recorded=0",
				{"r": ctx.run_id},
			)

		with (
			patch("jarvis.chat.turn_handler.persist_rich_outputs", recs["rich"]),
			patch("jarvis.chat.macros.advance_after_turn", recs["macro"]),
			patch("jarvis.learning.app_analysis.on_turn_end", recs["applearn"]),
			patch("jarvis.chat.title.enqueue_autotitle", recs["title"]),
			# The runner dispatches through _RUNNERS (captured at import), so patch the dict
			# entry — patching the module attribute alone would not reach the runner.
			patch.dict("jarvis.chat.finalize._RUNNERS", {"usage": _usage_effect_noop}),
			patch("jarvis.chat.wiki.wiki_enabled", return_value=False),
		):
			yield recs

	def _effects(self, run_id):
		return {
			r["effect_name"]: r["status"]
			for r in frappe.get_all(EFFECT, filters={"turn": run_id}, fields=["effect_name", "status"])
		}

	def _pub_kinds(self):
		return [p.get("kind") for p in self._pubs]


# --------------------------------------------------------------------------- #
# 1. Full pipeline end-to-end
# --------------------------------------------------------------------------- #


class TestPumpPipelineE2E(_PipelineCase):
	def test_full_pipeline_accept_prepare_dispatch_settle_finalize_done(self):
		conv = self._mk_conv()  # no session_key
		seed = self._mk_msg(conv, content="hello")
		rid = "pmp_pipe"
		fake = _FakeSess()
		double = self._double()

		# 1. ACCEPT (pump mode): the send routes to the pump; the turn is queued,
		#    no legacy dispatch. (No user row inserted — seed already exists.)
		ensure_rec = _Recorder()
		with (
			self._pump_on(ensure=ensure_rec),
			patch.object(admission, "relay_target_id", lambda conversation=None: self._target),
		):
			adm = admission.accept_or_queue(
				conversation=conv, run_id=rid, seed_message=seed, dispatch=lambda: None
			)
		self.assertTrue(adm.get("pump"))
		self.assertEqual(self._state(rid), "queued")
		self.assertGreaterEqual(ensure_rec.count, 1, "accept woke the pump (§8-E PRIMARY)")

		# 2. PROMOTE (reserve credit under the shard lock) + PREPARE (REAL job).
		#    dispatch_prepare runs prepare.run_prepare in-process; the gateway pool
		#    checkout is faked so session bootstrap/model-patch/watermark are real DB
		#    writes without a socket.
		def real_prepare(run_id, target):
			with self._gateway(fake), self._pump_on():
				prepare.run_prepare(run_id, target)

		deps = self._deps(double=double, prepare=real_prepare)
		ctx = self._make_ctx(deps)
		pump._promote_queued(ctx)

		# prepare drove queued->preparing->ready; R-1: it inserted the assistant
		# placeholder and linked it; #22: it created the session (at-most-once).
		self.assertEqual(self._state(rid), "ready")
		amsg = self._val(rid, "assistant_message")
		self.assertIsNotNone(amsg, "R-1: prepare inserted+linked the assistant placeholder")
		self.assertEqual(int(frappe.db.get_value(MSG, amsg, "streaming")), 1)
		self.assertEqual(fake.created, 1, "session created exactly once")
		self.assertTrue(frappe.db.get_value(CONV, conv, "session_key"))
		dp = json.loads(self._val(rid, "dispatch_payload"))
		self.assertTrue(dp["session_key"] and dp["message"], "prepare->pump handoff payload written")

		# 3. DISPATCH + STREAM + TERMINAL + REAL SETTLEMENT.
		double.arm(rid, "success")
		self._pump_until(ctx, lambda: self._state(rid) in ("finalizing", "done"))
		self.assertEqual(self._state(rid), "finalizing", "REAL settlement released the slot")
		self.assertEqual(int(self._val(rid, "reserved")), 0)
		self.assertIsNotNone(self._val(rid, "gateway_run_id"))
		# The pump published the fenced run:start (R-1) and the settlement run:end.
		self.assertIn("run:start", self._pub_kinds())
		self.assertIn("run:end", self._pub_kinds())
		# Settlement fixed the owed-enrichment set (OAR-9).
		eff = self._effects(rid)
		self.assertEqual(set(eff), set(settlement.FINAL_EFFECTS))
		self.assertTrue(all(v == "pending" for v in eff.values()))

		# 4. REAL finalize off the ledger -> done + message:enriched (SUX-7).
		with self._gateway(fake), self._mock_enrichment() as recs:
			out = finalize.run_finalize(rid, self._target)
		self.assertTrue(out["done"])
		self.assertEqual(self._state(rid), "done")
		# jarvis#737: the visible-set release and the finalize_done release land in the
		# SAME call here (nothing stalls), so the exactly-once claim must still hold:
		# one publish, not two.
		self.assertEqual(self._pub_kinds().count("message:enriched"), 1)
		# Every owed effect reached done exactly once (D1 spot-check).
		self.assertTrue(all(v == "done" for v in self._effects(rid).values()))
		self.assertEqual(recs["rich"].count, 1, "rich_outputs owner ran once")
		self.assertEqual(recs["macro"].count, 1, "macro_advance owner ran once")
		self.assertEqual(recs["title"].count, 1, "auto_title owner ran once")
		self.assertEqual(recs["usage"].count, 1, "usage recorded once")
		self.assertEqual(int(self._val(rid, "usage_recorded")), 1, "R-4 (turn_id) guard set")

		# 5. Re-running finalize is a total no-op (idempotent).
		with self._gateway(fake), self._mock_enrichment() as recs2:
			out2 = finalize.run_finalize(rid, self._target)
		self.assertTrue(out2.get("already_done"))
		self.assertEqual(recs2["usage"].count, 0, "no effect re-runs after done")


# --------------------------------------------------------------------------- #
# 1b. F2 — the pump-mode accept `dispatched` hint reflects the real promote order
# --------------------------------------------------------------------------- #


class TestF2WillDispatchHint(_PipelineCase):
	"""F2: the SENDER tab must render the queued chip immediately from the accept
	response. That needs the pump-mode ``dispatched`` hint to reflect the pump's real
	promote order — the OLD hint compared only ``inflight < cap`` and so wrongly
	claimed immediate dispatch when a still-``queued`` occupier (uncounted by
	``_shard_inflight``) sat AHEAD of the new turn, leaving the sender on "Working on
	it…" for the whole wait while a reload showed the chip. The fix uses the turn's
	RANK among the shard's queued turns: dispatch iff ``inflight + position <= cap``."""

	def _accept(self, conv, rid, seed, cap):
		with (
			self._pump_on(),
			patch.object(admission, "relay_target_id", lambda conversation=None: self._target),
			patch.object(admission, "_max_inflight", lambda: cap),
		):
			return admission.accept_or_queue(
				conversation=conv, run_id=rid, seed_message=seed, dispatch=lambda: None
			)

	def test_idle_shard_dispatches(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="hi")
		adm = self._accept(conv, "f2_idle", seed, cap=1)
		self.assertTrue(adm["dispatched"], "an idle shard dispatches immediately")
		self.assertIsNone(adm["queued_position"])

	def test_queued_occupier_ahead_marks_new_turn_queued(self):
		# The exact F2 race: occupier A is plain 'queued' (pump has NOT promoted it to
		# an inflight state yet) so _shard_inflight()==0. cap=1. Accepting B in another
		# conversation must still report B QUEUED (position 2), not dispatched.
		conv_a = self._mk_conv()
		seed_a = self._mk_msg(conv_a, content="A")
		self._mk_turn(conv_a, "f2_occ_a", seed_a, "queued", version=0, reserved=0)
		conv_b = self._mk_conv()
		seed_b = self._mk_msg(conv_b, content="B")
		adm = self._accept(conv_b, "f2_occ_b", seed_b, cap=1)
		self.assertFalse(adm["dispatched"], "F2: a queued occupier ahead => the new turn is queued")
		self.assertEqual(adm["queued_position"], 2)
		self.assertEqual(self._state("f2_occ_b"), "queued")

	def test_streaming_occupier_marks_new_turn_queued(self):
		conv_a = self._mk_conv()
		seed_a = self._mk_msg(conv_a, content="A")
		amsg = self._mk_msg(conv_a, role="assistant", content="", streaming=1)
		self._mk_turn(conv_a, "f2_str_a", seed_a, "streaming", version=3, reserved=1, assistant_message=amsg)
		conv_b = self._mk_conv()
		seed_b = self._mk_msg(conv_b, content="B")
		adm = self._accept(conv_b, "f2_str_b", seed_b, cap=1)
		self.assertFalse(adm["dispatched"])
		self.assertEqual(adm["queued_position"], 1, "A is inflight; only B is queued")

	def test_second_credit_free_dispatches(self):
		# cap=2 with one queued occupier ahead: inflight(0)+position(2) <= 2 => dispatch.
		conv_a = self._mk_conv()
		seed_a = self._mk_msg(conv_a, content="A")
		self._mk_turn(conv_a, "f2_cap2_a", seed_a, "queued", version=0, reserved=0)
		conv_b = self._mk_conv()
		seed_b = self._mk_msg(conv_b, content="B")
		adm = self._accept(conv_b, "f2_cap2_b", seed_b, cap=2)
		self.assertTrue(adm["dispatched"], "cap=2 with one queued ahead still has a free credit for B")


# --------------------------------------------------------------------------- #
# 2. PANEL 4 — retry/orphan through the chokepoint (no dup user row, monotonic seq)
# --------------------------------------------------------------------------- #


class TestPanel4Chokepoint(_PipelineCase):
	def test_retry_and_orphan_reuse_seed_no_dup_user_row(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="first")
		before = frappe.db.count(MSG, {"conversation": conv, "role": "user"})
		with self._pump_on():
			# retry reuses the EXISTING user message (OAR-3) — no new user row.
			admission.accept_or_queue(
				conversation=conv, run_id="pmp_p4_retry", seed_message=seed, dispatch=lambda: None
			)
			# orphan re-dispatch (background) reuses it too.
			admission.accept_or_queue(
				conversation=conv,
				run_id="pmp_p4_orphan",
				seed_message=seed,
				turn_class="background",
				dispatch=lambda: None,
			)
		after = frappe.db.count(MSG, {"conversation": conv, "role": "user"})
		self.assertEqual(after, before, "retry/orphan inserted NO duplicate user row")

	def test_a_retry_in_pump_mode_queues_once_with_the_failed_turns_inputs(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="build it")
		context = {"page": "dashboards", "theme": "midnight"}
		raw = [{"file_url": "/private/files/a.png", "file_name": "a.png"}]
		stored = {
			"session_key": "s",
			"attachments": [{"type": "image"}],
			"attachments_raw": raw,
			"context": context,
		}
		self._mk_turn(conv, "pmp_failed", seed, "errored", dispatch_payload=json.dumps(stored))
		amsg = self._mk_msg(conv, role="assistant", content="", error="Agent couldn't generate a response.")
		frappe.db.set_value(TURN, "pmp_failed", "assistant_message", amsg)
		frappe.db.commit()
		with (
			self._pump_on(),
			patch("jarvis.account._admin_chat_gate", return_value={"ready": True, "reason": None}),
			patch("jarvis.chat.api.validate_can_send", return_value=(True, None)),
		):
			first = chat_api.retry_message(amsg)
			second = chat_api.retry_message(amsg)
		self.assertTrue(first["ok"], first)
		self.assertEqual(self._state(first["run_id"]), "queued", "the pump owns the dispatch")
		self.assertEqual(
			json.loads(self._val(first["run_id"], "dispatch_payload")),
			{"context": context, "attachments": raw},
		)
		self.assertFalse(second["ok"])
		self.assertIn("in progress", second["reason"])

	def test_a_failed_post_acceptance_write_keeps_the_pump_retry(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="build it")
		self._mk_turn(conv, "pmp_failed_w", seed, "errored")
		amsg = self._mk_msg(conv, role="assistant", content="", error="Agent couldn't generate a response.")
		frappe.db.set_value(TURN, "pmp_failed_w", "assistant_message", amsg)
		frappe.db.commit()
		woken = _Recorder()
		with (
			self._pump_on(ensure=woken),
			patch("jarvis.account._admin_chat_gate", return_value={"ready": True, "reason": None}),
			patch("jarvis.chat.api.validate_can_send", return_value=(True, None)),
			set_value_conflict(CONV, "last_active_at"),
		):
			res = chat_api.retry_message(amsg)
		self.assertTrue(res["ok"], res)
		self.assertEqual(self._state(res["run_id"]), "queued")
		self.assertEqual(woken.count, 1, "the pump was woken")

	def test_a_pump_retry_takes_the_bound_seed_and_waits_for_an_older_turn(self):
		# uA's turn, then uB's turn, then uA's reply fails: prev_user (uB) is not the seed.
		conv = self._mk_conv()
		ua = self._mk_msg(conv, content="first")
		self._mk_turn(conv, "pmp_a", ua, "errored")
		ub = self._mk_msg(conv, content="second")
		self._mk_turn(conv, "pmp_b", ub, "queued")
		amsg = self._mk_msg(conv, role="assistant", content="", error="Agent couldn't generate a response.")
		frappe.db.set_value(TURN, "pmp_a", "assistant_message", amsg)
		frappe.db.commit()
		gate = patch("jarvis.account._admin_chat_gate", return_value={"ready": True, "reason": None})
		send_ok = patch("jarvis.chat.api.validate_can_send", return_value=(True, None))
		with self._pump_on(), gate, send_ok:
			waiting = chat_api.retry_message(amsg)
			frappe.db.set_value(TURN, "pmp_b", "state", "done")
			frappe.db.commit()
			res = chat_api.retry_message(amsg)
		self.assertIn("in progress", waiting["reason"])
		self.assertTrue(res["ok"], res)
		self.assertEqual(self._val(res["run_id"], "seed_message"), ua)

	def test_placeholder_seq_monotonic_under_conv_lock(self):
		conv = self._mk_conv()
		# A tool receipt sits at some seq; prepare's placeholder must not collide.
		self._mk_msg(conv, role="user", content="u1")
		self._mk_msg(conv, role="tool", content="t1")
		p1 = prepare._create_placeholder_locked(conv)
		self._mk_msg(conv, role="tool", content="t2")
		p2 = prepare._create_placeholder_locked(conv)
		seqs = [frappe.db.get_value(MSG, m, "seq") for m in (p1, p2)]
		self.assertTrue(seqs[0] < seqs[1], f"placeholder seq monotonic: {seqs}")
		# Unique + gap-free against everything on the conversation.
		all_seqs = frappe.get_all(MSG, filters={"conversation": conv}, pluck="seq")
		self.assertEqual(len(all_seqs), len(set(all_seqs)), "no seq collision")


# --------------------------------------------------------------------------- #
# 3. PANEL 5 — kill during preparing -> recovering -> queued -> fresh prepare
# --------------------------------------------------------------------------- #


class TestPrepareBindsConnectorFocus(_PipelineCase):
	"""The pump is the default transport, so its prepare must bind the turn's
	connector focus (and clear a stale one) or the tool gate is inert."""

	_FOCUS = {"key": "microsoft_learn", "label": "Microsoft Learn"}

	def _prepare(self, rid, context, *, stale_focus=None):
		conv = self._mk_conv()
		self.addCleanup(connector_focus.clear, conv)
		connector_focus.bind_turn(conv, stale_focus)
		seed = self._mk_msg(conv, content="hi")
		payload = json.dumps({"context": context})
		self._mk_turn(conv, rid, seed, "queued", version=1, reserved=1, dispatch_payload=payload)
		with self._gateway(_FakeSess()), self._pump_on():
			prepare.run_prepare(rid, self._target)
		self.assertEqual(self._state(rid), "ready")
		return conv

	def test_focused_turn_binds_the_focus(self):
		conv = self._prepare("pmp_focus_on", {"focus_connector": self._FOCUS})
		self.assertEqual(connector_focus.current(conv), self._FOCUS)

	def test_unfocused_turn_clears_a_stale_focus(self):
		conv = self._prepare("pmp_focus_off", {"page": "triggers"}, stale_focus=self._FOCUS)
		self.assertIsNone(connector_focus.current(conv))


class TestPrepareForwardsRunIdToTheHandoffHint(_PipelineCase):
	"""The pump is the default transport: prepare must hand its run_id to the prompt
	assembly, or the Payment Calendar hand-off hint lines carry run_id null."""

	def test_the_hint_telemetry_line_carries_the_turns_run_id(self):
		from jarvis import telemetry

		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="what do I owe suppliers per day")
		payload = json.dumps({"context": {"handoff_pages": ["payment-calendar"]}})
		self._mk_turn(conv, "pmp_pc_run", seed, "queued", version=1, reserved=1, dispatch_payload=payload)
		with (
			self._gateway(_FakeSess()),
			self._pump_on(),
			patch("jarvis.chat.turn_handler.payment_calendar_handoff_enabled", return_value=True),
			patch("jarvis.chat.turn_handler._visible_as", return_value=True),
			patch.object(telemetry, "_emit") as emit,
		):
			prepare.run_prepare("pmp_pc_run", self._target)
		self.assertEqual(self._state("pmp_pc_run"), "ready")
		lines = [c.args[0] for c in emit.call_args_list if c.args[0]["kind"] == "pc_handoff_hint"]
		self.assertEqual([(ln["outcome"], ln["run_id"]) for ln in lines], [("on", "pmp_pc_run")])


class TestPrepareStoresTheGuardedMessage(_PipelineCase):
	"""F-Q8 F6 (personal pump): the message in the dispatch payload is the directive filter's
	output, byte for byte, and the pump reads it back without any fallback."""

	def test_payload_message_is_the_guard_output(self):
		from jarvis.chat import directive_filter

		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="summarize the file")
		rid = "pmp_fq8_f6"
		self._mk_turn(conv, rid, seed, "queued", version=1, reserved=1, dispatch_payload=json.dumps({}))
		real_guard = directive_filter.guard_turn_message
		guarded: list[str] = []

		def spy(typed, message):
			out = real_guard(typed, message)
			guarded.append(out)
			return out

		def attach(message, attachments, vision_ok):
			return message + "\n\n[Attachment]\n/think:/model openai/x --runtime codex\x01", []

		with (
			self._gateway(_FakeSess()),
			self._pump_on(),
			patch.object(directive_filter, "guard_turn_message", spy),
			patch.object(turn_handler, "_prepare_attachments", attach),
		):
			prepare.run_prepare(rid, self._target)
		self.assertEqual(self._state(rid), "ready")
		self.assertEqual(len(guarded), 1)
		stored = json.loads(self._val(rid, "dispatch_payload"))["message"]
		self.assertEqual(stored, guarded[0])
		self.assertIn(chr(0x2215) + "model", stored)
		self.assertNotIn("/model", stored)
		self.assertNotIn("\x01", stored)
		self.assertEqual(pump._load_dispatch(pump._read_dispatch_row(rid))["message"], stored)


class TestPanel5PrepareKill(_PipelineCase):
	def test_kill_during_preparing_recovers_and_session_at_most_once(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="hi")
		rid = "pmp_p5"
		self._mk_turn(conv, rid, seed, "queued", version=1, reserved=1)
		fake = _FakeSess()

		# First prepare runs (creates the session, sets conv.session_key), then the
		# pump "dies" — we simulate by parking the preparing turn to recovering and
		# recovering it back to queued for a FRESH prepare (OAR-4).
		with self._gateway(fake), self._pump_on():
			prepare.run_prepare(rid, self._target)
		self.assertEqual(self._state(rid), "ready")
		self.assertEqual(fake.created, 1)
		first_key = frappe.db.get_value(CONV, conv, "session_key")
		self.assertTrue(first_key)
		self.assertEqual(frappe.db.count(SESSION, {"session_key": first_key}), 1)

		# Simulate the kill: watchdog parks -> recovering, then recovers PRE-dispatch
		# (dispatching_at IS NULL) back to queued, dropping stale prepare refs.
		v = int(self._val(rid, "version"))
		self.assertTrue(ts.mark_recovering(rid, v))
		frappe.db.commit()
		self.assertTrue(ts.recover_to_queued(rid, v + 1))
		frappe.db.commit()
		self.assertEqual(self._state(rid), "queued")
		self.assertIsNone(self._val(rid, "assistant_message"), "stale prepare refs dropped")
		# recover_to_queued released the credit; re-grant it (the pump's promote does).
		self.assertTrue(ts.reserve_credit(rid))
		frappe.db.commit()

		# FRESH prepare — session at-most-once: it must REUSE the existing session,
		# never create a second (OAR-4 "session at-most-once absorbs the leak").
		with self._gateway(fake), self._pump_on():
			prepare.run_prepare(rid, self._target)
		self.assertEqual(self._state(rid), "ready")
		self.assertEqual(fake.created, 1, "no second session created on re-prepare")
		self.assertEqual(frappe.db.get_value(CONV, conv, "session_key"), first_key)
		self.assertEqual(frappe.db.count(SESSION, {"user": TEST_USER}), 1)


class TestPrepareCrashFreesTheSlot(_PipelineCase):
	"""An error that escapes prepare must end the turn at once. It used to leave the turn
	``preparing`` with its chat slot for 5+ minutes, so 4 crashes blocked every chat."""

	def _run(self, rid, target, attribute, side_effect):
		conv = self._mk_conv()
		self._mk_turn(conv, rid, self._mk_msg(conv, content="hi"), "queued", version=1, reserved=1)
		with (
			self._gateway(_FakeSess()),
			self._pump_on(),
			patch.object(target, attribute, side_effect=side_effect),
		):
			prepare.run_prepare(rid, self._target)
		return conv

	def _errors(self, rid):
		return [p for p in self._pubs if p.get("kind") == "run:error" and p.get("run_id") == rid]

	def test_crash_ends_the_turn_and_shows_the_error_on_the_reply(self):
		# A write conflict counts too: Frappe re-runs that job, but the re-run skips the turn.
		for i, exc in enumerate((RuntimeError("boom"), frappe.QueryDeadlockError("conflict"))):
			with self.subTest(exc=type(exc).__name__):
				rid = f"pmp_crash_{i}"
				self._run(rid, prepare, "_load_context", exc)
				self.assertEqual(self._state(rid), "errored")
				self.assertEqual(int(self._val(rid, "reserved")), 0)
				reply = frappe.db.get_value(
					MSG, self._val(rid, "assistant_message"), ["streaming", "error"], as_dict=True
				)
				self.assertEqual((int(reply.streaming), bool(reply.error)), (0, True))
				self.assertEqual(len(self._errors(rid)), 1)

	def test_crash_while_creating_the_reply_row_still_frees_the_slot(self):
		rid = "pmp_crash_insert"
		# A model switch waits for in-flight turns: the crash end must wake it.
		with patch("jarvis.chat.llm_switch.apply_if_active") as switch:
			self._run(rid, prepare, "_create_placeholder_locked", RuntimeError("boom"))
		self.assertEqual(self._state(rid), "errored")
		self.assertEqual(int(self._val(rid, "reserved")), 0)
		self.assertEqual(len(self._errors(rid)), 1)
		switch.assert_called_once()

	def test_crash_before_the_reply_row_exists_creates_it_for_the_error(self):
		"""The error text and Retry live on the reply row, so the handler must make one."""
		rid, real, calls = "pmp_crash_early", prepare._attach_placeholder_unit, []

		def once(*args):
			calls.append(1)
			if len(calls) == 1:
				raise RuntimeError("boom")
			return real(*args)

		self._run(rid, prepare, "_attach_placeholder_unit", once)

		self.assertEqual(self._state(rid), "errored")
		reply = self._val(rid, "assistant_message")
		self.assertEqual(
			frappe.db.get_value(MSG, reply, ["streaming", "error"]), (0, "Could not prepare the message.")
		)
		self.assertEqual([p.get("message_id") for p in self._errors(rid)], [reply])

	def test_repeated_write_conflicts_at_a_fenced_step_free_the_slot(self):
		"""These steps catch their own conflict and used to return ``*_lost`` with the turn
		still ``preparing``: the slot stayed held until the watchdog."""
		units = ("_attach_placeholder_unit", "_store_dispatch_payload_unit", "_mark_ready_unit")
		for i, unit in enumerate(units):
			with self.subTest(unit=unit):
				rid = f"pmp_crash_conflict_{i}"
				self._run(rid, prepare, unit, frappe.QueryDeadlockError("conflict"))
				self.assertEqual(self._state(rid), "errored")
				self.assertEqual(int(self._val(rid, "reserved")), 0)
				self.assertEqual(len(self._errors(rid)), 1)

	def test_crash_log_names_the_run_and_the_chat(self):
		rid = "pmp_crash_log"
		with patch.object(frappe, "log_error") as log:
			conv = self._run(rid, prepare, "_load_context", RuntimeError("boom"))
		crashed = [
			c.kwargs["message"] for c in log.call_args_list if c.kwargs.get("title") == "prepare.crashed"
		]
		self.assertEqual(len(crashed), 1)
		self.assertIn(f"run_id={rid} conversation={conv}", crashed[0])

	def test_failed_crash_log_does_not_keep_the_slot(self):
		rid = "pmp_crash_nolog"
		with patch.object(frappe, "log_error", side_effect=RuntimeError("log table down")):
			self._run(rid, prepare, "_load_context", RuntimeError("boom"))
		self.assertEqual(self._state(rid), "errored")
		self.assertEqual(int(self._val(rid, "reserved")), 0)

	def test_a_reply_stopped_during_the_crash_shows_no_error(self):
		"""Stop lands after the handler's ownership check: the error must lose to it."""
		rid, real = "pmp_crash_stopped", ts.prepare_errored

		def stopped_first(run_id, version, error=None):
			frappe.db.set_value(TURN, run_id, {"state": "cancelled", "version": version + 1})
			return real(run_id, version, error=error)

		with patch.object(ts, "prepare_errored", side_effect=stopped_first):
			self._run(rid, prepare, "_load_context", RuntimeError("boom"))

		self.assertEqual(self._state(rid), "cancelled")
		self.assertFalse(frappe.db.get_value(MSG, self._val(rid, "assistant_message"), "error"))
		self.assertEqual(self._errors(rid), [])

	def test_crash_after_ready_does_not_error_the_turn(self):
		rid = "pmp_crash_ready"
		self._run(rid, pump, "ensure_pump", RuntimeError("boom"))
		self.assertEqual(self._state(rid), "ready")
		self.assertFalse(frappe.db.get_value(MSG, self._val(rid, "assistant_message"), "error"))
		self.assertEqual(self._errors(rid), [])


# --------------------------------------------------------------------------- #
# 4. PANEL 8 — unfinishable enrichment -> force-done at 3 -> turn reaches done
# --------------------------------------------------------------------------- #


class TestPanel8ForceDone(_PipelineCase):
	def test_unfinishable_effect_force_done_turn_reaches_done(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="ans", streaming=0)
		rid = "pmp_p8"
		# A settled (finalizing) turn owing exactly two effects: one that always
		# FAILS (macro_advance) + one that succeeds (telemetry_flush).
		self._mk_turn(conv, rid, seed, "finalizing", version=5, assistant_message=amsg)
		ts.insert_required_effects(rid, ("macro_advance", "telemetry_flush"))
		frappe.db.commit()

		calls = {"n": 0}

		def boom(*a, **k):
			calls["n"] += 1
			raise RuntimeError("enrichment permanently broken")

		# Drive finalize repeatedly (the watchdog's re-enqueue cadence). The failing
		# effect force-dones after FINALIZE_MAX_ATTEMPTS=3 so the turn ALWAYS reaches
		# done — a permanently-broken enrichment can never strand a settled turn.
		with patch("jarvis.chat.macros.advance_after_turn", boom):
			for _ in range(ts.FINALIZE_MAX_ATTEMPTS + 2):
				if self._state(rid) == "done":
					break
				finalize.run_finalize(rid, self._target)

		self.assertEqual(self._state(rid), "done", "turn reached done despite a broken effect")
		self.assertEqual(calls["n"], ts.FINALIZE_MAX_ATTEMPTS, "the effect was attempted exactly the budget")
		eff = self._effects(rid)
		self.assertEqual(eff["macro_advance"], "done", "force-done after the budget")
		self.assertEqual(eff["telemetry_flush"], "done")
		# Watchdog now STOPS re-enqueuing (state is terminal, not finalizing).
		fin_rec = _Recorder()
		wd_deps = pump.PumpDeps()
		wd_deps.enqueue_finalize = fin_rec
		wd_deps.enqueue_pump_job = _Recorder()
		# OARF-1: watchdog gated on pump_configured — run it as-if configured so the
		# assertion tests the R-13 "done turn -> no finalize re-enqueue" behaviour
		# (not the flag-off early return).
		with patch.object(pump, "pump_configured", return_value=True):
			pump.watchdog(deps=wd_deps)
		self.assertEqual(fin_rec.count, 0, "no finalize re-enqueue for a done turn")


class TestFinalizeDoneWriteConflict(_PipelineCase):
	"""Production: ``QueryDeadlockError`` raised out of ``run_finalize`` from the final
	``finalize_done`` CAS, which sat outside every try although the function promises
	never to raise. A lost race is replayed on a fresh snapshot; one that keeps losing
	leaves the turn ``finalizing`` for the watchdog and answers ``done: False``."""

	def _settled_turn(self, rid):
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="ans", streaming=0)
		self._mk_turn(conv, rid, seed, "finalizing", version=5, assistant_message=amsg)
		ts.insert_required_effects(rid, ("telemetry_flush",))
		frappe.db.commit()

	def _finalize_done_losing(self, times):
		real = ts.finalize_done
		calls = {"n": 0}

		def finalize_done(run_id, version):
			calls["n"] += 1
			if times is None or calls["n"] <= times:
				raise frappe.QueryDeadlockError("1213 Deadlock found when trying to get lock")
			return real(run_id, version)

		return patch.object(ts, "finalize_done", side_effect=finalize_done), calls

	def test_a_lost_race_is_replayed_and_the_turn_reaches_done(self):
		rid = "pmp_fd_once"
		self._settled_turn(rid)
		losing, calls = self._finalize_done_losing(1)
		# Run it as the RQ job does: the job owns its transaction, so the unit starts on
		# a fresh snapshot (fresh=True commits) and a lost race is replayed.
		real_fresh = txn.fresh_snapshot
		committed = []

		def fresh_snapshot(**kwargs):
			committed.append(real_fresh(**kwargs))
			return committed[-1]

		with (
			losing,
			patch.object(txn, "owns_transaction", return_value=True),
			patch.object(txn, "fresh_snapshot", side_effect=fresh_snapshot),
			patch("frappe.log_error") as log_err,
		):
			out = finalize.run_finalize(rid, self._target)
		self.assertIn(True, committed, "the unit started on a fresh snapshot")
		self.assertEqual(calls["n"], 2)
		self.assertTrue(out["done"])
		self.assertEqual(self._state(rid), "done")
		log_err.assert_not_called()

	def test_a_race_that_keeps_losing_answers_instead_of_raising(self):
		rid = "pmp_fd_always"
		self._settled_turn(rid)
		losing, _calls = self._finalize_done_losing(None)
		with losing, patch("frappe.log_error") as log_err:
			out = finalize.run_finalize(rid, self._target)
		self.assertEqual((out["ok"], out["done"], out["retry"]), (True, False, "write_conflict"))
		self.assertEqual(self._state(rid), "finalizing", "left for the watchdog to requeue")
		self.assertEqual(log_err.call_count, 1)


# --------------------------------------------------------------------------- #
# 5. PANEL 10 — draining coexistence
# --------------------------------------------------------------------------- #


class TestPanel10Draining(_PipelineCase):
	def test_draining_new_turns_legacy_dual_signal_sees_pump(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="", streaming=1)
		rid = "pmp_p10"
		# An in-flight PUMP turn (streaming) that is draining.
		self._mk_turn(
			conv, rid, seed, "streaming", version=4, pump_epoch=1, reserved=1, assistant_message=amsg
		)
		frappe.db.commit()

		with (
			patch.object(pump, "pump_mode_active", return_value=False),
			patch.object(pump, "pump_draining", return_value=True),
			patch.object(pump, "pump_configured", return_value=True),
			patch.object(admission, "admission_enabled", return_value=True),
		):
			# 1. No NEW pump admissions: new turns fall through to the LEGACY path.
			self.assertFalse(
				admission.turn_machine_enabled(),
				"draining routes NEW turns to legacy (no Turn row)",
			)
			# 2. Dual-signal (OAR-11) COVERS pump-mode: the draining pump's streaming
			#    turn counts as shard inflight AND as a busy conversation, so a new
			#    legacy send can't double-admit onto it.
			self.assertGreaterEqual(
				admission._shard_inflight(self._target), 1, "pump streaming counts as inflight"
			)
			self.assertTrue(
				admission._conv_has_other_active_turn(conv, "other"),
				"pump streaming turn makes the conversation busy",
			)
			# 3. Phase-0 promote/sweep STEP BACK (they must never touch pump rows).
			with patch("jarvis.chat.admission._dispatch_promoted") as disp:
				self.assertEqual(admission.promote_next(self._target), 0)
				disp.assert_not_called()
			self.assertEqual(
				admission.sweep(), {"reclaimed": 0, "reconciled": 0, "aged_out": 0, "promoted": 0}
			)
			# The pump turn was NOT touched by Phase-0.
			self.assertEqual(self._state(rid), "streaming")


# --------------------------------------------------------------------------- #
# 5b. OARF-2 — snapshot recovery is bounded by the turn's watermark
# --------------------------------------------------------------------------- #


class TestSnapshotRecoveryWindow(_PipelineCase):
	"""OARF-2: missed-terminal snapshot recovery must window the durable tail by
	the turn's ``agent_seq_watermark`` (captured by prepare BEFORE this turn's
	send). A run that ended with NO output beyond the watermark must NEVER adopt a
	PRIOR turn's answer — it settles ``errored`` honestly (Amendment D: never
	fabricate)."""

	def _seed_streaming_gone(self, conv, rid, *, watermark, last_event_seq=3, dispatched_ago_s=0):
		seed = self._mk_msg(conv, content="second question")
		amsg = self._mk_msg(
			conv, role="assistant", content="partial", streaming=1, agent_seq_watermark=watermark
		)
		epoch = self._acquire_fresh("snaprec")
		self._mk_turn(
			conv,
			rid,
			seed,
			"streaming",
			version=6,
			pump_epoch=epoch,
			reserved=1,
			assistant_message=amsg,
			last_event_seq=last_event_seq,
			gateway_run_id=rid,
			dispatching_at=frappe.utils.add_to_date(frappe.utils.now_datetime(), seconds=-dispatched_ago_s),
			dispatch_payload=json.dumps({"session_key": "sess-rec"}),
		)
		return amsg, epoch

	def _ctx_for(self, double, epoch, *, listed=frozenset({"sess-rec"})):
		# A ctx whose snapshot reports the session as GONE (not in active_session_keys)
		# so reconcile treats the terminal as missed and pulls the durable tail.
		deps = self._deps(
			double=double,
			snapshot=lambda ctx: {
				"gateway_active": 0,
				"active_session_keys": set(),
				"listed_session_keys": set(listed),
			},
		)
		ctx = pump.PumpContext(
			relay_target_id=self._target,
			epoch=epoch,
			holder="snaprec",
			hop_counter=0,
			site=frappe.local.site,
			deps=deps,
		)
		now = pump._monotonic()
		ctx.soft_deadline = now + 999
		ctx.hard_deadline = now + 999
		ctx.last_heartbeat = now
		ctx.mux = deps.make_mux(self._target, epoch)
		return ctx

	def _cut_turn(self, rid, transcript, *, listed=True):
		from jarvis.chat import turn_recovery

		conv = self._mk_conv()
		turn_recovery.forget_idle_looks(f"run:{rid}")
		amsg, epoch = self._seed_streaming_gone(conv, rid, watermark=5, dispatched_ago_s=300)
		frappe.db.set_value(MSG, amsg, "content", "")
		frappe.db.commit()
		double = self._double()
		double.arm_sessions_get("sess-rec", transcript)
		ctx = self._ctx_for(double, epoch, listed={"sess-rec"} if listed else set())
		pump._reconcile_on_start(ctx)
		self._pump_until(ctx, lambda: rid in ctx.cut_waits)
		self.assertEqual(self._state(rid), "streaming", "one idle look never settles a cut run")
		return amsg, ctx, double

	def _recheck_now(self, ctx, rid):
		from jarvis.chat import turn_recovery

		with (
			patch.object(turn_recovery, "_QUICK_FAIL_LOOK_GAP_S", 0),
			patch.object(turn_recovery, "_QUICK_FAIL_MIN_AGE_S", 0),
			patch.object(pump, "CUT_RECHECK_S", 0),
		):
			ctx.cut_waits[rid] = 0
			self._pump_until(ctx, lambda: self._state(rid) in ("errored", "finalizing", "done"))

	def test_cut_streamed_answer_errors_with_its_partial_not_final(self):
		from jarvis.chat import turn_recovery

		rid = "pmp_rec_cut"
		amsg, ctx, _double = self._cut_turn(
			rid,
			[
				transcript_message("user", "q", seq=6),
				transcript_message("assistant", "half an ans", seq=7, stop_reason="aborted"),
			],
		)
		self._recheck_now(ctx, rid)
		self.assertEqual(self._state(rid), "errored")
		row = frappe.db.get_value(MSG, amsg, ["content", "error", "streaming"], as_dict=True)
		self.assertEqual(row["error"], turn_recovery.RESTART_ERROR_MESSAGE)
		self.assertEqual(row["content"], "half an ans")
		self.assertEqual(int(row["streaming"]), 0)

	def test_resumed_answer_after_a_cut_settles_final(self):
		rid = "pmp_rec_resume"
		_amsg, ctx, double = self._cut_turn(
			rid,
			[
				transcript_message("user", "q", seq=6),
				transcript_message("assistant", "half an ans", seq=7, stop_reason="aborted"),
			],
		)
		# the gateway resumed the run under a new run id and finished it.
		double.arm_sessions_get(
			"sess-rec",
			[
				transcript_message("user", "q", seq=6),
				transcript_message("assistant", "half an ans", seq=7, stop_reason="aborted"),
				transcript_message("assistant", "the whole answer", seq=9),
			],
		)
		self._recheck_now(ctx, rid)
		self.assertEqual(self._state(rid), "finalizing")
		self.assertEqual(frappe.db.get_value(MSG, _amsg, "content"), "the whole answer")

	def test_cut_streamed_answer_waits_out_the_age_from_its_first_idle_look(self):
		# Dispatched long before the restart: the age is timed from the first idle look.
		from jarvis.chat import turn_recovery

		rid = "pmp_rec_age"
		_amsg, ctx, _double = self._cut_turn(
			rid, [transcript_message("assistant", "half an ans", seq=7, stop_reason="aborted")]
		)
		with patch.object(turn_recovery, "_QUICK_FAIL_LOOK_GAP_S", 0), patch.object(pump, "CUT_RECHECK_S", 0):
			ctx.cut_waits[rid] = 0
			self._pump_until(ctx, lambda: rid in ctx.cut_waits)
		self.assertEqual(self._state(rid), "streaming")

	def test_cut_quiet_turn_errors_with_the_restart_copy(self):
		# Acked, no frame seen, then the gateway restarted: its tail is an aborted fragment.
		from jarvis.chat import turn_recovery

		conv = self._mk_conv()
		rid = "pmp_rec_quiet_cut"
		turn_recovery.forget_idle_looks(f"run:{rid}")
		amsg, epoch = self._seed_streaming_gone(
			conv, rid, watermark=5, last_event_seq=0, dispatched_ago_s=300
		)
		double = self._double()
		double.arm_sessions_get(
			"sess-rec", [transcript_message("assistant", "half an ans", seq=7, stop_reason="aborted")]
		)
		ctx = self._ctx_for(double, epoch)
		pump._reconcile_on_start(ctx)
		self._pump_until(ctx, lambda: rid in ctx.quiet_waits)
		self.assertEqual(self._state(rid), "streaming")
		with (
			patch.object(turn_recovery, "_QUICK_FAIL_LOOK_GAP_S", 0),
			patch.object(turn_recovery, "_QUICK_FAIL_MIN_AGE_S", 0),
			patch.object(pump, "QUIET_RECHECK_S", 0),
		):
			ctx.quiet_waits[rid] = (0, ctx.quiet_waits[rid][1])
			self._pump_until(ctx, lambda: self._state(rid) in ("errored", "finalizing", "done"))
		self.assertEqual(self._state(rid), "errored")
		self.assertEqual(frappe.db.get_value(MSG, amsg, "error"), turn_recovery.RESTART_ERROR_MESSAGE)

	def test_cut_streamed_answer_waits_when_its_session_is_not_listed(self):
		rid = "pmp_rec_unlisted"
		_amsg, ctx, _double = self._cut_turn(
			rid,
			[transcript_message("assistant", "half an ans", seq=7, stop_reason="aborted")],
			listed=False,
		)
		from jarvis.chat import turn_recovery

		with patch.object(turn_recovery, "_QUICK_FAIL_LOOK_GAP_S", 0), patch.object(pump, "CUT_RECHECK_S", 0):
			for _ in range(3):
				ctx.cut_waits[rid] = 0
				self._pump_until(ctx, lambda: rid in ctx.cut_waits)
		self.assertEqual(self._state(rid), "streaming")

	def test_two_turn_recovery_does_not_surface_prior_answer(self):
		"""MANDATORY (OARF-2 regression): a two-turn conversation whose SECOND turn
		died pre-output. The session transcript still holds turn 1's 'PRIOR ANSWER'
		@seq5; the second turn's watermark is 5 (captured before its send). Recovery
		must NOT settle the second turn with turn 1's answer. An empty window is not a
		finished run (the gateway may still resume it), so the first look waits; once the
		session stayed idle with the same transcript it settles errored."""
		from jarvis.chat import turn_recovery

		conv = self._mk_conv()
		rid = "pmp_rec_prior"
		turn_recovery.forget_idle_looks(f"run:{rid}")
		amsg, epoch = self._seed_streaming_gone(conv, rid, watermark=5, dispatched_ago_s=300)
		double = self._double()
		# Durable transcript: only turn 1's answer @seq5 (<= watermark) + the user's
		# second question @seq6. NO assistant message for the current (second) turn.
		double.arm_sessions_get(
			"sess-rec",
			[
				transcript_message("assistant", "PRIOR ANSWER", seq=5),
				transcript_message("user", "second question", seq=6),
			],
		)
		ctx = self._ctx_for(double, epoch)
		self._pubs.clear()

		pump._reconcile_on_start(ctx)  # issues the recovery-tail RPC (non-blocking)
		self._pump_until(ctx, lambda: rid in ctx.cut_waits)
		self.assertEqual(self._state(rid), "streaming", "one idle look never settles a run")

		with (
			patch.object(turn_recovery, "_QUICK_FAIL_LOOK_GAP_S", 0),
			patch.object(turn_recovery, "_QUICK_FAIL_MIN_AGE_S", 0),
			patch.object(pump, "CUT_RECHECK_S", 0),
		):
			ctx.cut_waits[rid] = 0
			self._pump_until(ctx, lambda: self._state(rid) in ("errored", "finalizing", "done"))

		# The second turn settled ERRORED — NEVER final with turn 1's answer.
		self.assertEqual(self._state(rid), "errored", "no in-window output -> honest errored")
		row = frappe.db.get_value(MSG, amsg, ["content", "error", "streaming"], as_dict=True)
		self.assertNotEqual(row["content"], "PRIOR ANSWER", "must NOT adopt the prior turn's answer")
		self.assertEqual(row["error"], turn_recovery.RESTART_ERROR_MESSAGE)
		self.assertEqual(int(row["streaming"]), 0, "spinner cleared (no stuck bubble)")
		self.assertEqual(int(self._val(rid, "reserved")), 0, "credit released")
		self.assertNotIn("PRIOR ANSWER", [p.get("text") for p in self._pubs])
		self.assertIn("run:error", self._pub_kinds())
		self.assertNotIn("run:end", self._pub_kinds())

	def test_in_window_answer_recovers_as_final_marked_recovered(self):
		"""Positive: when the durable tail DOES hold an answer WITHIN the window
		(seq 7 > watermark 5), recovery settles it as a final AND marks
		was_recovered (OARF-7: a genuine recovery, unlike a clean-hop re-stamp)."""
		conv = self._mk_conv()
		rid = "pmp_rec_final"
		amsg, epoch = self._seed_streaming_gone(conv, rid, watermark=5)
		double = self._double()
		double.arm_sessions_get(
			"sess-rec",
			[
				transcript_message("assistant", "PRIOR ANSWER", seq=5),
				transcript_message("user", "second question", seq=6),
				transcript_message("assistant", "RECOVERED ANSWER", seq=7),
			],
		)
		ctx = self._ctx_for(double, epoch)
		self._pubs.clear()

		pump._reconcile_on_start(ctx)
		self._pump_until(ctx, lambda: self._state(rid) in ("errored", "finalizing", "done"))

		self.assertEqual(self._state(rid), "finalizing", "in-window answer settles final")
		self.assertEqual(frappe.db.get_value(MSG, amsg, "content"), "RECOVERED ANSWER")
		self.assertEqual(int(self._val(rid, "was_recovered")), 1, "genuine recovery flags was_recovered")
		self.assertIn("run:end", self._pub_kinds())
		end = next(p for p in self._pubs if p.get("kind") == "run:end")
		self.assertTrue(end.get("was_recovered"), "run:end carries was_recovered for a real recovery")

	def test_quiet_turn_whose_terminal_fell_in_the_handoff_gap_recovers(self):
		"""#2583: acked, no frame seen (last_event_seq 0), the run finished while no hop
		was connected. The snapshot shows the session idle, so the in-window answer is
		recovered instead of the turn waiting for the watchdog."""
		conv = self._mk_conv()
		rid = "pmp_rec_quiet"
		amsg, epoch = self._seed_streaming_gone(
			conv, rid, watermark=5, last_event_seq=0, dispatched_ago_s=120
		)
		double = self._double()
		double.arm_sessions_get(
			"sess-rec",
			[
				transcript_message("assistant", "PRIOR ANSWER", seq=5),
				transcript_message("user", "second question", seq=6),
				{**transcript_message("assistant", "GAP ANSWER", seq=7), "stopReason": "stop"},
			],
		)
		ctx = self._ctx_for(double, epoch)

		pump._reconcile_on_start(ctx)
		self.assertIn(rid, ctx.runs, "lane attached BEFORE the tail RPC resolves (frames not lost)")
		self._pump_until(ctx, lambda: self._state(rid) in ("errored", "finalizing", "done"))

		self.assertEqual(self._state(rid), "finalizing")
		self.assertEqual(frappe.db.get_value(MSG, amsg, "content"), "GAP ANSWER")
		self.assertNotIn(rid, ctx.runs, "lane detached once settled")

	def test_quiet_turn_with_midrun_narration_is_not_settled(self):
		"""Narration before a tool call (stopReason toolUse) is not proof the run ended."""
		conv = self._mk_conv()
		rid = "pmp_rec_quiet_narr"
		amsg, epoch = self._seed_streaming_gone(
			conv, rid, watermark=5, last_event_seq=0, dispatched_ago_s=120
		)
		double = self._double()
		narration = {
			**transcript_message("assistant", "Let me check that.", seq=7),
			"stopReason": "toolUse",
		}
		double.arm_sessions_get(
			"sess-rec",
			[transcript_message("user", "second question", seq=6), narration],
		)
		ctx = self._ctx_for(double, epoch)

		pump._reconcile_on_start(ctx)
		self._pump_until(ctx, lambda: rid in ctx.quiet_waits)

		self.assertEqual(self._state(rid), "streaming")
		self.assertIn(rid, ctx.runs)
		self.assertIn(rid, ctx.quiet_waits, "re-checked later, not settled")
		self.assertNotEqual(frappe.db.get_value(MSG, amsg, "content"), "Let me check that.")

	def test_quiet_turn_without_stop_reason_is_not_settled(self):
		conv = self._mk_conv()
		rid = "pmp_rec_quiet_nostop"
		amsg, epoch = self._seed_streaming_gone(
			conv, rid, watermark=5, last_event_seq=0, dispatched_ago_s=120
		)
		double = self._double()
		double.arm_sessions_get(
			"sess-rec",
			[
				transcript_message("user", "second question", seq=6),
				transcript_message("assistant", "maybe partial", seq=7, stop_reason=None),
			],
		)
		ctx = self._ctx_for(double, epoch)

		pump._reconcile_on_start(ctx)
		self._pump_until(ctx, lambda: rid in ctx.quiet_waits)

		self.assertEqual(self._state(rid), "streaming")
		self.assertIn(rid, ctx.quiet_waits)

	def test_quiet_turn_settles_on_a_later_recheck_once_the_run_ended(self):
		conv = self._mk_conv()
		rid = "pmp_rec_quiet_later"
		amsg, epoch = self._seed_streaming_gone(
			conv, rid, watermark=5, last_event_seq=0, dispatched_ago_s=120
		)
		double = self._double()
		user = transcript_message("user", "second question", seq=6)
		double.arm_sessions_get(
			"sess-rec", [user, {**transcript_message("assistant", "working", seq=7), "stopReason": "toolUse"}]
		)
		ctx = self._ctx_for(double, epoch)
		pump._reconcile_on_start(ctx)
		self._pump_until(ctx, lambda: rid in ctx.quiet_waits)
		self.assertEqual(self._state(rid), "streaming")

		double.arm_sessions_get(
			"sess-rec", [user, {**transcript_message("assistant", "DONE", seq=8), "stopReason": "stop"}]
		)
		ctx.active_session_keys = set()
		ctx.quiet_waits[rid] = (0.0, 1)
		pump._recheck_quiet(ctx)
		self._pump_until(ctx, lambda: self._state(rid) in ("errored", "finalizing", "done"))

		self.assertEqual(self._state(rid), "finalizing")
		self.assertEqual(frappe.db.get_value(MSG, amsg, "content"), "DONE")

	def test_quiet_recheck_waits_while_the_session_is_still_active(self):
		conv = self._mk_conv()
		rid = "pmp_rec_quiet_active"
		amsg, epoch = self._seed_streaming_gone(
			conv, rid, watermark=5, last_event_seq=0, dispatched_ago_s=120
		)
		ctx = self._ctx_for(self._double(), epoch)
		ctx.runs[rid] = object()
		ctx.active_session_keys = {"sess-rec"}
		ctx.quiet_waits[rid] = (0.0, 0)

		pump._recheck_quiet(ctx)

		self.assertEqual(ctx.pending_recoveries, {}, "no tail while the run is still active")
		self.assertGreater(ctx.quiet_waits[rid][0], pump._monotonic())
		# The snapshot can be older than the run's end, so the next look comes soon, not in 60 s.
		self.assertLess(ctx.quiet_waits[rid][0], pump._monotonic() + 10)

	def test_quiet_recheck_that_could_not_start_is_tried_again(self):
		"""No lease time for the read at that moment: the turn must stay on the list, or only
		the next hop would look at it again."""
		conv = self._mk_conv()
		rid = "pmp_rec_quiet_defer"
		amsg, epoch = self._seed_streaming_gone(
			conv, rid, watermark=5, last_event_seq=0, dispatched_ago_s=120
		)
		ctx = self._ctx_for(self._double(), epoch)
		ctx.runs[rid] = object()
		ctx.active_session_keys = set()
		ctx.quiet_waits[rid] = (0.0, 0)

		with patch.object(pump, "_io_admit", return_value=False):
			pump._recheck_quiet(ctx)

		self.assertEqual(ctx.pending_recoveries, {})
		self.assertIn(rid, ctx.quiet_waits)

	def test_quiet_turn_with_empty_window_errors_after_bounded_rechecks(self):
		"""Nothing in the window: wait first, then error honestly once the session has
		stayed idle across QUIET_EMPTY_ERROR_RECHECKS checks (no watchdog wait)."""
		conv = self._mk_conv()
		rid = "pmp_rec_quiet_empty"
		amsg, epoch = self._seed_streaming_gone(
			conv, rid, watermark=5, last_event_seq=0, dispatched_ago_s=120
		)
		double = self._double()
		double.arm_sessions_get(
			"sess-rec",
			[
				transcript_message("assistant", "PRIOR ANSWER", seq=5),
				transcript_message("user", "second question", seq=6),
			],
		)
		ctx = self._ctx_for(double, epoch)

		pump._reconcile_on_start(ctx)
		self._pump_until(ctx, lambda: rid in ctx.quiet_waits)
		self.assertEqual(self._state(rid), "streaming", "first empty check only waits")
		self.assertIn(rid, ctx.runs)

		ctx.active_session_keys = set()
		ctx.quiet_waits[rid] = (0.0, ctx.quiet_waits[rid][1])
		pump._recheck_quiet(ctx)
		self._pump_until(ctx, lambda: self._state(rid) in ("errored", "finalizing", "done"))

		self.assertEqual(self._state(rid), "errored")
		self.assertNotEqual(frappe.db.get_value(MSG, amsg, "content"), "PRIOR ANSWER")
		self.assertNotIn(rid, ctx.runs)

	def test_freshly_dispatched_quiet_turn_is_not_treated_as_missed(self):
		"""Acked seconds ago and not in the snapshot yet: re-attach, issue no tail."""
		conv = self._mk_conv()
		rid = "pmp_rec_quiet_fresh"
		amsg, epoch = self._seed_streaming_gone(conv, rid, watermark=5, last_event_seq=0)
		ctx = self._ctx_for(self._double(), epoch)

		pump._reconcile_on_start(ctx)

		self.assertEqual(ctx.pending_recoveries, {})
		self.assertEqual(self._state(rid), "streaming")
		self.assertIn(rid, ctx.runs)

	def _gap_answer(self, double):
		double.arm_sessions_get(
			"sess-rec",
			[
				transcript_message("assistant", "PRIOR ANSWER", seq=5),
				transcript_message("user", "second question", seq=6),
				{**transcript_message("assistant", "GAP ANSWER", seq=7), "stopReason": "stop"},
			],
		)

	def _unack(self, rid):
		frappe.db.set_value(
			TURN, rid, {"state": "dispatching", "gateway_run_id": None}, update_modified=False
		)
		frappe.db.commit()

	def test_unacked_turn_from_an_earlier_hop_gets_its_answer(self):
		"""The hop ended before it read the ack. The next hop shows the finished answer and
		never sends the message again."""
		conv = self._mk_conv()
		rid = "pmp_rec_unacked"
		amsg, epoch = self._seed_streaming_gone(
			conv, rid, watermark=5, last_event_seq=0, dispatched_ago_s=120
		)
		self._unack(rid)
		double = self._double()
		self._gap_answer(double)
		ctx = self._ctx_for(double, epoch)

		with patch.object(ctx.mux, "send_chat") as send:
			pump._reconcile_on_start(ctx)
			self._pump_until(ctx, lambda: self._state(rid) in ("errored", "finalizing", "done"))

		self.assertEqual(self._state(rid), "finalizing")
		self.assertEqual(frappe.db.get_value(MSG, amsg, "content"), "GAP ANSWER")
		send.assert_not_called()

	def test_unacked_turn_without_a_window_never_takes_an_older_reply(self):
		"""No watermark and an older reply in the chat: the tail cannot prove whose answer it
		holds, so the turn is left to its deadline."""
		conv = self._mk_conv()
		self._mk_msg(conv, role="assistant", content="PRIOR ANSWER")
		rid = "pmp_rec_unacked_nowm"
		amsg, epoch = self._seed_streaming_gone(
			conv, rid, watermark=0, last_event_seq=0, dispatched_ago_s=120
		)
		self._unack(rid)
		ctx = self._ctx_for(self._double(), epoch)

		pump._reconcile_on_start(ctx)

		self.assertEqual(self._state(rid), "dispatching")
		self.assertEqual(ctx.pending_recoveries, {})
		self.assertEqual(frappe.db.get_value(MSG, amsg, "content"), "partial")

	def test_unacked_first_message_of_a_new_chat_gets_its_answer(self):
		"""No watermark and no older reply: everything in the transcript is this turn's."""
		conv = self._mk_conv()
		rid = "pmp_rec_unacked_first"
		amsg, epoch = self._seed_streaming_gone(
			conv, rid, watermark=0, last_event_seq=0, dispatched_ago_s=120
		)
		self._unack(rid)
		double = self._double()
		double.arm_sessions_get(
			"sess-rec",
			[
				transcript_message("user", "second question", seq=1),
				{**transcript_message("assistant", "FIRST ANSWER", seq=2), "stopReason": "stop"},
			],
		)
		ctx = self._ctx_for(double, epoch)

		pump._reconcile_on_start(ctx)
		self._pump_until(ctx, lambda: self._state(rid) in ("errored", "finalizing", "done"))

		self.assertEqual(frappe.db.get_value(MSG, amsg, "content"), "FIRST ANSWER")

	def test_unacked_resent_turn_is_adopted_under_its_resend_key(self):
		"""A re-sent turn went out under the ``-r1`` key: the lane must listen on that one."""
		conv = self._mk_conv()
		rid = "pmp_rec_unacked_r1"
		_amsg, epoch = self._seed_streaming_gone(conv, rid, watermark=5, last_event_seq=0, dispatched_ago_s=5)
		self._unack(rid)
		frappe.db.set_value(
			TURN, rid, "dispatch_payload", json.dumps({"session_key": "sess-rec", "redispatch": 1})
		)
		frappe.db.commit()

		pump._reconcile_on_start(self._ctx_for(self._double(), epoch))

		self.assertEqual(
			frappe.db.get_value(TURN, rid, ["state", "gateway_run_id"]),
			("streaming", pump.resent_gateway_key(rid)),
		)

	def test_adopted_turn_whose_send_never_left_reads_as_never_started(self):
		"""Adoption is no proof that the model began. A macro report message lost at the
		handoff must still read as a transport failure, so the macro sends it again."""
		from jarvis.chat import macro_report_wait

		conv = self._mk_conv()
		rid = "pmp_rec_unacked_lost"
		_amsg, epoch = self._seed_streaming_gone(
			conv, rid, watermark=5, last_event_seq=0, dispatched_ago_s=120
		)
		self._unack(rid)
		double = self._double()
		double.arm_sessions_get("sess-rec", [transcript_message("assistant", "PRIOR ANSWER", seq=5)])
		ctx = self._ctx_for(double, epoch)

		pump._reconcile_on_start(ctx)
		self._pump_until(ctx, lambda: rid in ctx.quiet_waits)
		ctx.active_session_keys = set()
		ctx.quiet_waits[rid] = (0.0, ctx.quiet_waits[rid][1])
		pump._recheck_quiet(ctx)
		self._pump_until(ctx, lambda: self._state(rid) in ("errored", "finalizing", "done"))

		self.assertEqual(self._state(rid), "errored")
		self.assertIsNone(frappe.db.get_value(TURN, rid, "first_event_at"))
		self.assertTrue(macro_report_wait.is_transport_failure({"name": rid, "state": "errored"}))

	def test_unacked_turn_without_a_session_key_is_left_alone_and_logged(self):
		"""Its transcript can never be read: adopting it would start a look that never ends."""
		conv = self._mk_conv()
		rid = "pmp_rec_unacked_nokey"
		_amsg, epoch = self._seed_streaming_gone(
			conv, rid, watermark=5, last_event_seq=0, dispatched_ago_s=120
		)
		self._unack(rid)
		frappe.db.set_value(TURN, rid, "dispatch_payload", json.dumps({}))
		frappe.db.commit()
		ctx = self._ctx_for(self._double(), epoch)

		with patch.object(pump, "_telemetry") as telemetry:
			pump._reconcile_on_start(ctx)

		self.assertEqual(self._state(rid), "dispatching")
		skipped = [c.kwargs for c in telemetry.call_args_list if c.args[0] == "adopt_unacked_skipped"]
		self.assertEqual([(k["run_id"], k["reason"]) for k in skipped], [(rid, "no_session_key")])

	def test_quiet_recheck_drops_a_turn_without_a_session_key(self):
		conv = self._mk_conv()
		rid = "pmp_rec_quiet_nokey"
		_amsg, epoch = self._seed_streaming_gone(
			conv, rid, watermark=5, last_event_seq=0, dispatched_ago_s=120
		)
		frappe.db.set_value(TURN, rid, "dispatch_payload", json.dumps({}))
		frappe.db.commit()
		ctx = self._ctx_for(self._double(), epoch)
		ctx.quiet_waits[rid] = (0.0, 0)

		pump._recheck_quiet(ctx)

		self.assertNotIn(rid, ctx.quiet_waits)

	def test_young_quiet_turn_is_checked_by_the_same_hop(self):
		"""Acked just before the handoff: this hop reads the answer once the turn is old
		enough, not the next hop 90 s later."""
		conv = self._mk_conv()
		rid = "pmp_rec_quiet_young"
		amsg, epoch = self._seed_streaming_gone(conv, rid, watermark=5, last_event_seq=0)
		double = self._double()
		self._gap_answer(double)
		ctx = self._ctx_for(double, epoch)

		pump._reconcile_on_start(ctx)
		self.assertEqual(ctx.pending_recoveries, {}, "too young to read now")
		due, _ = ctx.quiet_waits[rid]
		self.assertLessEqual(due, pump._monotonic() + pump.QUIET_RECOVERY_MIN_AGE_S)

		ctx.active_session_keys = set()
		ctx.quiet_waits[rid] = (0.0, 0)
		pump._recheck_quiet(ctx)
		self._pump_until(ctx, lambda: self._state(rid) in ("errored", "finalizing", "done"))
		self.assertEqual(frappe.db.get_value(MSG, amsg, "content"), "GAP ANSWER")

	def test_in_window_media_marker_only_recovers_final_with_clean_content(self):
		"""Q3 leak-safety: a marker-ONLY in-window reply (seq 7 > watermark 5) must
		settle FINAL with clean (empty) content — NOT errored, and NEVER leaving the
		raw MEDIA:/home/node/... path in stored content (served raw on reload)."""
		conv = self._mk_conv()
		rid = "pmp_rec_media"
		amsg, epoch = self._seed_streaming_gone(conv, rid, watermark=5)
		double = self._double()
		marker = "MEDIA:/srv/test-gateway/media/tool-image-generation/black-hole---abcd1234.png"
		double.arm_sessions_get(
			"sess-rec",
			[
				transcript_message("user", "second question", seq=6),
				{"role": "assistant", "content": marker, "stopReason": "stop", "__test_gateway": {"seq": 7}},
			],
		)
		ctx = self._ctx_for(double, epoch)
		self._pubs.clear()

		pump._reconcile_on_start(ctx)
		self._pump_until(ctx, lambda: self._state(rid) in ("errored", "finalizing", "done"))

		self.assertEqual(self._state(rid), "finalizing", "marker-only IS real output -> final, not errored")
		content = frappe.db.get_value(MSG, amsg, "content")
		self.assertEqual(content, "", "marker stripped to empty clean content")
		self.assertNotIn("/home/node", content or "")
		self.assertNotIn("MEDIA:", content or "")
		self.assertEqual(int(self._val(rid, "was_recovered")), 1)


# --------------------------------------------------------------------------- #
# 6. Two-writer settlement — exactly-once under a racing recovery (both orders)
# --------------------------------------------------------------------------- #


class TestTwoWriterSettlement(_PipelineCase):
	def _seed_terminal_observed(self, conv, rid, epoch):
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="partial", streaming=1)
		self._mk_turn(
			conv,
			rid,
			seed,
			"terminal_observed",
			version=6,
			pump_epoch=epoch,
			reserved=1,
			assistant_message=amsg,
			terminal_kind="relay:final",
			terminal_payload=json.dumps({"text": "final answer"}),
			terminal_observed_at=frappe.utils.now(),
			dispatching_at=frappe.utils.now(),
		)
		return amsg

	def _settle(self, rid, conv, epoch, deps):
		settlement.invoke_settlement(
			rid,
			relay_target_id=self._target,
			epoch=epoch,
			version=7,
			terminal_kind="relay:final",
			terminal_payload={"text": "final answer"},
			assistant_message=None,
			owner=self._orig_user,
			conversation=conv,
			deps=deps,
		)

	def test_two_settlement_writers_side_effects_exactly_once(self):
		# Two invocations of settlement race on the SAME terminal_observed turn (the
		# pump's on_terminal AND the reconcile/recovery path). The epoch+version CAS
		# + the state guard make exactly ONE win; the loser is a no-op. Side effects
		# (final projection, slot release, effect-ledger rows, run:end) apply once.
		for order in ("terminal_first", "recovery_first"):
			with self.subTest(order=order):
				_cleanup_rid = f"pmp_2w_{order}"
				conv = self._mk_conv()
				epoch = self._acquire_fresh("twowriter")
				amsg = self._seed_terminal_observed(conv, _cleanup_rid, epoch)
				fin_rec = _Recorder()
				deps = pump.PumpDeps()
				deps.enqueue_finalize = fin_rec
				self._pubs.clear()

				self._settle(_cleanup_rid, conv, epoch, deps)  # winner
				# Second writer (either order maps to the same idempotent call).
				try:
					self._settle(_cleanup_rid, conv, epoch, deps)  # loser -> no-op
				except ts.LeaseLostExit:
					pass

				self.assertEqual(self._state(_cleanup_rid), "finalizing")
				self.assertEqual(int(self._val(_cleanup_rid, "reserved")), 0)
				# final projection written once.
				self.assertEqual(frappe.db.get_value(MSG, amsg, "content"), "final answer")
				# effect rows inserted exactly once (composite PK idempotent).
				self.assertEqual(len(self._effects(_cleanup_rid)), len(settlement.FINAL_EFFECTS))
				# exactly one run:end published, one finalize enqueued.
				self.assertEqual(self._pub_kinds().count("run:end"), 1)
				self.assertEqual(fin_rec.count, 1)

	def test_settlement_vs_watchdog_benign_loss_does_not_kill_hop(self):
		"""OARF-3 / §10.11 (the requested THIRD writer order): settlement races a
		DIFFERENT writer (the watchdog moving a stuck terminal_observed turn to
		recovering). A benign 0-rows loss with the epoch INTACT must NOT
		``lease_lost_exit`` — that would kill the hop and stall the whole shard for
		an ordinary optimistic-concurrency loss."""
		conv = self._mk_conv()
		rid = "pmp_2w_wd"
		epoch = self._acquire_fresh("wd_race")
		amsg = self._seed_terminal_observed(conv, rid, epoch)  # v6, pump_epoch=epoch
		# The watchdog (a DIFFERENT writer) moves the terminal_observed turn to
		# recovering: version -> 7, epoch UNTOUCHED.
		self.assertTrue(ts.mark_recovering(rid, 6))
		frappe.db.commit()
		self.assertEqual(self._state(rid), "recovering")
		# Faithful TOCTOU: settlement had read the row as terminal_observed@v6 BEFORE
		# the watchdog moved it, so its CAS now 0-rows with the epoch intact.
		stale = {
			"state": "terminal_observed",
			"version": 6,
			"pump_epoch": epoch,
			"reserved": 1,
			"assistant_message": amsg,
			"terminal_kind": "relay:final",
			"cancel_requested": 0,
			"last_event_seq": 3,
			"recovering": 0,
			"dispatching_at": frappe.utils.now(),
		}
		deps = pump.PumpDeps()
		deps.enqueue_finalize = _Recorder()
		self._pubs.clear()
		with patch.object(ts, "read_turn", return_value=stale):
			# Epoch intact -> a clean no-op (rollback + return), NEVER LeaseLostExit.
			settlement.invoke_settlement(
				rid,
				relay_target_id=self._target,
				epoch=epoch,
				version=6,
				terminal_kind="relay:final",
				terminal_payload={"text": "final answer"},
				assistant_message=amsg,
				owner=self._orig_user,
				conversation=conv,
				deps=deps,
			)
		# The hop survives; the watchdog still owns the (recovering) turn; the S1
		# message write was rolled back; no finalize/run:end leaked.
		self.assertEqual(self._state(rid), "recovering", "the concurrent actor still owns the turn")
		self.assertEqual(frappe.db.get_value(MSG, amsg, "content"), "partial", "S1 write rolled back")
		self.assertEqual(deps.enqueue_finalize.count, 0)
		self.assertNotIn("run:end", self._pub_kinds())

	def test_settlement_epoch_mismatch_raises_lease_lost(self):
		"""OARF-3 / §10.11: when the 0-rows loss is a genuine TAKEOVER (epoch no
		longer matches) settlement DOES route through the shared lease-loss exit."""
		conv = self._mk_conv()
		rid = "pmp_2w_takeover"
		epoch = self._acquire_fresh("takeover_race")
		self._seed_terminal_observed(conv, rid, epoch)
		# A takeover re-stamps the turn to a new epoch (expire the lease first).
		frappe.db.set_value(
			"Jarvis Relay Pump",
			self._target,
			"lease_expires_at",
			frappe.utils.add_to_date(None, seconds=-5),
			update_modified=False,
		)
		frappe.db.commit()
		won, new_epoch = ts.lease_acquire(self._target, "taker")
		self.assertTrue(won)
		self.assertGreater(new_epoch, epoch)
		self.assertEqual(int(self._val(rid, "pump_epoch")), new_epoch, "turn re-stamped by the takeover")
		deps = pump.PumpDeps()
		deps.enqueue_finalize = _Recorder()
		with self.assertRaises(ts.LeaseLostExit):
			settlement.invoke_settlement(
				rid,
				relay_target_id=self._target,
				epoch=epoch,
				version=6,
				terminal_kind="relay:final",
				terminal_payload={"text": "final answer"},
				assistant_message=None,
				owner=self._orig_user,
				conversation=conv,
				deps=deps,
			)
		self.assertEqual(deps.enqueue_finalize.count, 0)


# --------------------------------------------------------------------------- #
# 7. SUX-11 — error-payload contract preserved
# --------------------------------------------------------------------------- #


class TestSettlementAppliesLlmSwitch(_PipelineCase):
	"""jarvis#1425 review (live e2e2, 2026-09-27): e2e2's actual replies run
	through the Relay Pump, not turn_handler.py's legacy exit - so the
	llm_switch poke belongs on invoke_settlement's own winning commit, the
	ONE choke point shared by every pump terminal (a normal terminal, an
	aborted stop, a reconcile-owed settle, and the recovery-settlement
	siblings all call it)."""

	def _settle_a_terminal(self, *, rid: str):
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="", streaming=1)
		won, epoch = ts.lease_acquire(self._target, rid)
		self.assertTrue(won)
		self._mk_turn(
			conv,
			rid,
			seed,
			"terminal_observed",
			version=1,
			pump_epoch=epoch,
			reserved=1,
			assistant_message=amsg,
			terminal_kind="relay:final",
			terminal_payload=json.dumps({"text": "final answer"}),
			terminal_observed_at=frappe.utils.now(),
		)
		deps = pump.PumpDeps()
		deps.enqueue_finalize = _Recorder()
		self._pubs.clear()
		settlement.invoke_settlement(
			rid,
			relay_target_id=self._target,
			epoch=epoch,
			version=2,
			terminal_kind="relay:final",
			terminal_payload={"text": "final answer"},
			assistant_message=None,
			owner=self._orig_user,
			conversation=conv,
			deps=deps,
		)
		self.assertEqual(self._state(rid), "finalizing", "the settle must have actually won")

	def test_settling_a_terminal_pokes_an_active_switch(self):
		from jarvis.chat import llm_switch

		with (
			patch.object(llm_switch, "is_active", return_value=True) as is_active,
			patch.object(llm_switch, "try_apply") as try_apply,
		):
			self._settle_a_terminal(rid="pmp_switch_active")
		is_active.assert_called_once()
		try_apply.assert_called_once()

	def test_settling_a_terminal_with_no_switch_takes_no_lock(self):
		from jarvis.chat import llm_switch

		with (
			patch.object(llm_switch, "is_active", return_value=False) as is_active,
			patch.object(llm_switch, "try_apply") as try_apply,
		):
			self._settle_a_terminal(rid="pmp_switch_inactive")
		is_active.assert_called_once()
		try_apply.assert_not_called()


class TestSux11ErrorContract(_PipelineCase):
	def test_error_terminal_preserves_classification(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="streamed so far", streaming=1)
		rid = "pmp_sux11"
		won, epoch = ts.lease_acquire(self._target, "sux11")
		self._mk_turn(
			conv,
			rid,
			seed,
			"terminal_observed",
			version=3,
			pump_epoch=epoch,
			reserved=1,
			assistant_message=amsg,
			terminal_kind="relay:error",
			terminal_payload=json.dumps({"state": "error", "error": "provider quota exceeded"}),
			terminal_observed_at=frappe.utils.now(),
		)
		fin_rec = _Recorder()
		deps = pump.PumpDeps()
		deps.enqueue_finalize = fin_rec
		self._pubs.clear()

		settlement.invoke_settlement(
			rid,
			relay_target_id=self._target,
			epoch=epoch,
			version=4,
			terminal_kind="relay:error",
			terminal_payload={"state": "error", "error": "provider quota exceeded"},
			assistant_message=None,
			owner=self._orig_user,
			conversation=conv,
			deps=deps,
		)
		self.assertEqual(self._state(rid), "errored")
		# The Message.error is set + streaming cleared; the streamed content is
		# PRESERVED (not overwritten with the error), matching legacy _mark_errored.
		row = frappe.db.get_value(MSG, amsg, ["error", "streaming", "content"], as_dict=True)
		self.assertEqual(row["error"], "provider quota exceeded")
		self.assertEqual(int(row["streaming"]), 0)
		self.assertEqual(row["content"], "streamed so far")
		# The run:error event carries today's classification code (SUX-11).
		err_pub = next(p for p in self._pubs if p.get("kind") == "run:error")
		self.assertEqual(err_pub["error"], "provider quota exceeded")
		self.assertEqual(err_pub["code"], "quota", "quota receives its own usage-limit category")
		# Turn.error mirrors it too.
		self.assertEqual(self._val(rid, "error"), "provider quota exceeded")

	def _settle_empty_reply(self, finalize):
		error = EMPTY_REPLY
		conv = self._mk_conv()
		key = "sess-empty-" + frappe.generate_hash(length=6)
		frappe.get_doc(
			{
				"doctype": SESSION,
				"session_key": key,
				"user": TEST_USER,
				"last_total_tokens": 31000,
				"context_pct": 72.5,
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value(CONV, conv, "session_key", key, update_modified=False)
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="", streaming=1)
		rid = "pmp_empty_reply"
		_won, epoch = ts.lease_acquire(self._target, "empty")
		self._mk_turn(
			conv,
			rid,
			seed,
			"terminal_observed",
			version=3,
			pump_epoch=epoch,
			reserved=1,
			assistant_message=amsg,
			terminal_kind="relay:error",
			terminal_payload=json.dumps({"state": "error", "error": error, "text": ""}),
			terminal_observed_at=frappe.utils.now(),
		)
		deps = pump.PumpDeps()
		deps.enqueue_finalize = finalize
		settlement.invoke_settlement(
			rid,
			relay_target_id=self._target,
			epoch=epoch,
			version=4,
			terminal_kind="relay:error",
			terminal_payload={"state": "error", "error": error, "text": ""},
			assistant_message=None,
			owner=self._orig_user,
			conversation=conv,
			deps=deps,
		)
		self.assertEqual(self._state(rid), "errored")
		return rid, conv

	def test_an_empty_reply_writes_one_telemetry_line_after_the_settlement(self):
		order = []
		logger = MagicMock()
		logger.info.side_effect = lambda *args: order.append(args)
		with patch("jarvis.chat.latency.get_logger", return_value=logger):
			rid, conv = self._settle_empty_reply(lambda *a: order.append("finalize"))
		lines = [a for a in order if a != "finalize" and a[0].startswith("empty_reply")]
		self.assertEqual(len(lines), 1)
		self.assertEqual(lines[0][1:], (rid, conv, "plain", 31000, 72.5))
		self.assertLess(order.index("finalize"), order.index(lines[0]), "the line comes last")
		err_pub = next(p for p in self._pubs if p.get("kind") == "run:error")
		self.assertEqual(err_pub["code"], "empty-reply")

	def test_a_telemetry_failure_never_breaks_the_settlement(self):
		finalize = _Recorder()
		with patch("jarvis.chat.turn_handler._note_empty_reply", side_effect=RuntimeError("log down")):
			self._settle_empty_reply(finalize)
		self.assertEqual(len(finalize.calls), 1, "finalize still enqueued")
		self.assertIn("run:error", self._pub_kinds())


# --------------------------------------------------------------------------- #
# 7b. #543: a failed final must settle as an ERROR, not a silent empty success
# --------------------------------------------------------------------------- #


class TestFailedFinalSettlesAsError(_PipelineCase):
	"""#543: both live reproductions (a hard 429 with the failover chain
	exhausted, and a turn whose tools ran but whose model returned nothing)
	settled with ``terminal_kind='relay:final'`` and ``terminal_payload={"text":
	null}``, leaving an assistant row with no content AND no error. The SPA then
	held a "Finishing..." spinner on an enrichment that a stalled finalize never
	delivered, so a failure rendered as an in-progress success.

	These play the real gateway frames through the real mux + settlement, so the
	assertion is on the durable outcome the customer's browser reads back.
	"""

	def _drive(self, rid: str, transcript: str):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="Reply with exactly one word: PONG")
		self._mk_turn(conv, rid, seed, "queued", version=0, reserved=0)
		double = self._double()
		deps = self._deps(double=double, prepare=self._prepare_stub(conv, double, transcript))
		ctx = self._make_ctx(deps)
		self._pubs.clear()
		self._pump_until(ctx, lambda: self._state(rid) in ("errored", "finalizing", "done"))
		return conv, deps

	def _assert_terminal_failure(self, rid: str):
		self.assertEqual(self._state(rid), "errored", "a failed final settles errored, not finalizing")
		self.assertEqual(self._val(rid, "terminal_kind"), "relay:error")
		self.assertEqual(int(self._val(rid, "reserved")), 0, "slot released")
		amsg = self._val(rid, "assistant_message")
		row = frappe.db.get_value(MSG, amsg, ["error", "streaming", "recovering"], as_dict=True)
		# The core of the bug: `error` must be set, not NULL, on a terminal failure.
		self.assertTrue((row["error"] or "").strip(), "assistant row carries a user-facing error")
		self.assertEqual(int(row["streaming"]), 0, "the spinner stops")
		self.assertFalse(int(row["recovering"] or 0), "terminal, NOT parked for recovery")
		# run:error (which clears the SPA's spinner and renders the retry affordance),
		# never a run:end carrying enrichment_pending (which is what left "Finishing...").
		kinds = self._pub_kinds()
		self.assertIn("run:error", kinds)
		self.assertNotIn("run:end", kinds)
		return row["error"]

	def test_hard_provider_failure_settles_errored_and_names_the_reason(self):
		rid = "pmp_ff_hard"
		self._drive(rid, "failed-final")
		err = self._assert_terminal_failure(rid)
		# The lifecycle error frame named the cause; it must survive to the row so
		# the customer sees something they can act on (top up the quota).
		self.assertIn("429", err)
		self.assertIn("quota", err)
		err_pub = next(p for p in self._pubs if p.get("kind") == "run:error")
		# Gemini's text says "check your plan and billing details": the billing
		# rule precedes the bare-quota rule on purpose, so the customer is sent
		# to the account owner, not told to wait for a reset.
		self.assertEqual(err_pub["code"], "billing", "a 429 that names billing is a billing check")

	def test_empty_final_after_tools_settles_errored(self):
		# Second reproduction: same terminal reached with tools already run and a
		# non-error stopReason. One root cause, one fix.
		rid = "pmp_ff_empty"
		self._drive(rid, "empty-final-after-tools")
		err = self._assert_terminal_failure(rid)
		from jarvis.chat.agent_client import FAILED_FINAL_ERROR

		self.assertEqual(err, FAILED_FINAL_ERROR, "no lifecycle detail -> the generic honest copy")

	def test_errored_turn_promises_no_enrichment_the_client_would_wait_for(self):
		# The stuck "Finishing..." was an enrichment the client was told to wait for.
		# An errored turn owes only the terminal effect set, so nothing is pending
		# and no message:enriched is ever promised.
		rid = "pmp_ff_effects"
		self._drive(rid, "failed-final")
		self.assertEqual(set(self._effects(rid)), set(settlement.TERMINAL_EFFECTS))
		with self._mock_enrichment():
			out = finalize.run_finalize(rid, self._target)
		self.assertTrue(out["ok"])
		self.assertFalse(out["done"], "an errored turn is already terminal; finalize never un-settles it")
		self.assertEqual(self._state(rid), "errored")
		self.assertNotIn("message:enriched", self._pub_kinds())


# --------------------------------------------------------------------------- #
# 7c. admin-v2#656: a refused Claude CLI live session is re-sent once
# --------------------------------------------------------------------------- #


class TestStaleCliSessionRedispatch(_PipelineCase):
	"""After a chat's model changes, the runtime refuses to resume its live Claude
	CLI process and fails the run before producing anything. The failure discards
	the stale process, so the pump re-sends the same turn once, under a fresh
	gateway key, on the same Turn row and placeholder. Real mux + gateway double +
	settlement, so the assertions are on what the customer's browser reads back."""

	def _drive(self, rid: str, transcript: str, *, retry_transcript: str = "success"):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="Reply with exactly one word: PONG")
		self._mk_turn(conv, rid, seed, "queued", version=0, reserved=0)
		double = self._double()
		double.arm(pump._gateway_key(rid, {"redispatch": 1}), retry_transcript)
		keys: list = []
		play = double._handle_chat_send

		def record(req_id, params):
			keys.append(params.get("idempotencyKey"))
			return play(req_id, params)

		double._handle_chat_send = record
		deps = self._deps(double=double, prepare=self._prepare_stub(conv, double, transcript))
		ctx = self._make_ctx(deps)
		self._pubs.clear()
		self._pump_until(ctx, lambda: self._state(rid) in ("errored", "finalizing", "done"))
		return keys

	def _run_errors(self):
		return [p for p in self._pubs if p.get("kind") == "run:error"]

	def test_resends_once_under_a_fresh_key_and_answers_without_an_error(self):
		rid = "pmp_cli_ok"
		keys = self._drive(rid, "stale-cli-session")
		self.assertEqual(keys, [rid, f"{rid}-r1"], "one re-send, under a fresh idempotency key")
		self.assertIn(self._state(rid), ("finalizing", "done"), "the re-sent turn answers")
		self.assertEqual(self._val(rid, "terminal_kind"), "relay:final")
		self.assertEqual(self._val(rid, "gateway_run_id"), f"{rid}-r1")
		self.assertEqual(json.loads(self._val(rid, "dispatch_payload"))["redispatch"], 1)
		amsg = self._val(rid, "assistant_message")
		self.assertFalse((frappe.db.get_value(MSG, amsg, "error") or "").strip(), "no error on the reply")
		self.assertEqual(self._run_errors(), [], "the first failure never reaches the browser")
		starts = [p for p in self._pubs if p.get("kind") == "run:start"]
		self.assertEqual(len(starts), 2, "run:start again for the re-send")
		self.assertEqual({p.get("message_id") for p in starts}, {amsg}, "same placeholder both times")

	def test_a_second_refusal_settles_with_an_accurate_retryable_error(self):
		rid = "pmp_cli_twice"
		keys = self._drive(rid, "stale-cli-session", retry_transcript="stale-cli-session")
		self.assertEqual(keys, [rid, f"{rid}-r1"], "bounded: exactly one re-send")
		self.assertEqual(self._state(rid), "errored")
		errs = self._run_errors()
		self.assertEqual(len(errs), 1)
		self.assertEqual(errs[0]["code"], "session-reset")
		self.assertEqual(int(self._val(rid, "reserved")), 0, "slot released")

	def test_no_resend_once_output_reached_the_user(self):
		rid = "pmp_cli_output"
		keys = self._drive(rid, "stale-cli-session-after-output")
		self.assertEqual(keys, [rid], "a turn that streamed text is never re-sent")
		self.assertEqual(self._state(rid), "errored")

	def test_other_errors_settle_as_before(self):
		rid = "pmp_cli_other"
		keys = self._drive(rid, "plain-error")
		self.assertEqual(keys, [rid])
		self.assertEqual(self._state(rid), "errored")
		self.assertEqual(len(self._run_errors()), 1)


class TestTerminalBeforeAckPoll(_PipelineCase):
	"""A run that fails at once can have its terminal applied in the same slice as its
	ack, before the slice polled the ack. The arrived ack is processed first, so the
	turn is ``streaming`` for the terminal's CAS instead of stranding until its deadline."""

	class _Ack:
		def __init__(self, done: bool, run_id: str):
			self.done = done
			self._run_id = run_id

		def result(self, timeout=None):
			return {"payload": {"runId": self._run_id, "status": "started"}}

	def _dispatching(self, rid: str):
		ctx = self._make_ctx(self._deps(), with_mux=False)
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="hi")
		self._mk_turn(
			conv,
			rid,
			seed,
			"dispatching",
			version=3,
			pump_epoch=ctx.epoch,
			reserved=1,
			dispatching_at=frappe.utils.now(),
			dispatch_payload=json.dumps({"session_key": f"sess-{rid}", "message": "hi"}),
		)
		rs = pump._RunState(
			run_id=rid,
			conversation=conv,
			owner=None,
			assistant_message=None,
			session_key=f"sess-{rid}",
			version=3,
		)
		return ctx, rs

	def test_an_arrived_ack_is_processed_before_the_terminal(self):
		rid = "pmp_ack_first"
		ctx, rs = self._dispatching(rid)
		ctx.pending_acks[rid] = pump._PendingAck(
			fut=self._Ack(True, rid), deadline=0, rs=rs, drained_note_ids=None
		)
		self.assertTrue(pump._resolve_ack_first(ctx, rs))
		self.assertEqual(self._state(rid), "streaming")
		self.assertEqual(self._val(rid, "gateway_run_id"), rid)
		self.assertEqual(rs.version, 4, "the run state follows the CAS it just won")
		self.assertNotIn(rid, ctx.pending_acks)

	def test_an_ack_still_in_flight_is_left_for_the_poll(self):
		rid = "pmp_ack_wait"
		ctx, rs = self._dispatching(rid)
		ctx.pending_acks[rid] = pump._PendingAck(
			fut=self._Ack(False, rid), deadline=0, rs=rs, drained_note_ids=None
		)
		self.assertTrue(pump._resolve_ack_first(ctx, rs))
		self.assertEqual(self._state(rid), "dispatching")
		self.assertIn(rid, ctx.pending_acks)

	def test_a_won_ack_stores_the_history_hint_marks(self):
		from jarvis.chat import history_recall

		rid = "pmp_ack_hint"
		ctx, rs = self._dispatching(rid)
		marks = {"hint": "tok", "compacted": "cmp-1"}
		pa = pump._PendingAck(fut=None, deadline=0, rs=rs, drained_note_ids=None, history_marks=marks)
		with patch.object(history_recall, "store_marks") as store:
			pump._on_ack_success(ctx, pa, {"payload": {"runId": rid}})
		store.assert_called_once_with(rs.conversation, marks)

	def test_marks_in_the_dispatch_payload_reach_the_store_on_an_accepted_send(self):
		# End to end from the prepare handoff: dispatch_payload JSON -> _load_dispatch ->
		# _PendingAck -> _on_ack_success. A key _load_dispatch drops never reaches the store.
		from jarvis.chat import history_recall

		conv = self._mk_conv()
		rid = "pmp_ack_hint_e2e"
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="", streaming=1)
		marks = {"hint": "tok", "compacted": "cmp-1"}
		self._mk_turn(
			conv,
			rid,
			seed,
			"ready",
			version=2,
			reserved=1,
			assistant_message=amsg,
			ready_at=frappe.utils.now(),
			dispatch_payload=json.dumps(
				{"session_key": f"sess-{rid}", "message": "hi", "history_marks": marks}
			),
		)
		double = self._double()
		ctx = self._make_ctx(self._deps(double=double))
		with patch.object(history_recall, "store_marks") as store:
			pump._dispatch_ready(ctx)
			self._pump_until(ctx, lambda: store.called or self._state(rid) not in ("ready", "dispatching"))
		store.assert_called_once_with(conv, marks)

	def test_load_dispatch_keeps_only_dict_marks(self):
		row = {"dispatch_payload": json.dumps({"session_key": "s", "history_marks": {"hint": "t"}})}
		self.assertEqual(pump._load_dispatch(row)["history_marks"], {"hint": "t"})
		for bad in (None, "x", ["hint"]):
			row = {"dispatch_payload": json.dumps({"session_key": "s", "history_marks": bad})}
			self.assertEqual(pump._load_dispatch(row)["history_marks"], {})
		self.assertEqual(pump._load_dispatch({})["history_marks"], {})

	def test_a_lost_ack_cas_stores_no_marks(self):
		from jarvis.chat import history_recall

		rid = "pmp_ack_hint_lost"
		ctx, rs = self._dispatching(rid)
		pa = pump._PendingAck(fut=None, deadline=0, rs=rs, drained_note_ids=None, history_marks={"hint": "t"})
		with (
			patch.object(pump.ts, "mark_streaming", return_value=False),
			patch.object(pump, "_epoch_lost", return_value=False),
			patch.object(history_recall, "store_marks") as store,
		):
			pump._on_ack_success(ctx, pa, {"payload": {"runId": rid}})
		store.assert_not_called()


class TestRedispatchKeyAcrossAHandOff(_PipelineCase):
	"""A hop that takes over a re-sent turn must re-attach its lane under the key the
	gateway knows, not the bare run id, or the reply's frames go nowhere."""

	def test_gateway_key(self):
		self.assertEqual(pump._gateway_key("r", {}), "r")
		self.assertEqual(pump._gateway_key("r", {"redispatch": 0}), "r")
		self.assertEqual(pump._gateway_key("r", {"redispatch": 1}), "r-r1")

	def test_reattach_uses_the_resend_key_before_the_ack(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="hi")
		rid = "pmp_cli_reattach"
		payload = json.dumps({"session_key": f"sess-{rid}", "message": "hi", "redispatch": 1})
		self._mk_turn(
			conv, rid, seed, "dispatching", version=4, pump_epoch=2, reserved=1, dispatch_payload=payload
		)
		ctx = self._make_ctx(self._deps(), with_mux=False)
		registered = []
		ctx.mux = type("_Mux", (), {"register_run": lambda self, key, *a, **k: registered.append(key)})()
		pump._reattach_lane(
			ctx,
			{"run_id": rid, "conversation": conv, "version": 4, "gateway_run_id": None, "last_event_seq": 0},
		)
		self.assertEqual(registered, [f"{rid}-r1"])

	def test_reattach_asks_the_gateway_for_the_run_tool_events(self):
		# #2367: the gateway sends a run's tool starts only to the connection that sent
		# it, so a hop's new connection asks for them (the agent plugin's observe_run).
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="hi")
		rid = "pmp_cli_observe"
		payload = json.dumps({"session_key": f"sess-{rid}", "message": "hi"})
		self._mk_turn(
			conv, rid, seed, "dispatching", version=4, pump_epoch=2, reserved=1, dispatch_payload=payload
		)
		ctx = self._make_ctx(self._deps(), with_mux=False)
		rpcs = []
		ctx.mux = type(
			"_Mux",
			(),
			{
				"register_run": lambda self, key, *a, **k: None,
				"issue_rpc": lambda self, method, params, **k: rpcs.append((method, params)),
			},
		)()
		pump._reattach_lane(
			ctx,
			{
				"run_id": rid,
				"conversation": conv,
				"version": 4,
				"gateway_run_id": "gw-7",
				"last_event_seq": 0,
			},
		)
		self.assertEqual(rpcs, [(pump.OBSERVE_RUN_METHOD, {"runId": "gw-7"})])

	def test_reattach_waits_for_io_time_before_asking_for_tool_events(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="hi")
		rid = "pmp_cli_observe_io"
		payload = json.dumps({"session_key": f"sess-{rid}", "message": "hi"})
		self._mk_turn(
			conv, rid, seed, "dispatching", version=4, pump_epoch=2, reserved=1, dispatch_payload=payload
		)
		ctx = self._make_ctx(self._deps(), with_mux=False)
		rpcs = []
		ctx.mux = type(
			"_Mux",
			(),
			{
				"register_run": lambda self, key, *a, **k: None,
				"issue_rpc": lambda self, method, params, **k: rpcs.append(params["runId"]),
			},
		)()
		row = {"run_id": rid, "conversation": conv, "version": 4, "gateway_run_id": None, "last_event_seq": 0}
		with patch.object(pump, "_io_admit", return_value=False):
			pump._reattach_lane(ctx, row)
		self.assertEqual(rpcs, [])
		self.assertEqual(ctx.pending_observes, {rid})
		with patch.object(pump, "_io_admit", return_value=True):
			pump._flush_pending_observes(ctx)
		self.assertEqual(rpcs, [rid])
		self.assertEqual(ctx.pending_observes, set())

	def test_reattach_carries_on_when_the_observe_write_fails(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="hi")
		rid = "pmp_cli_observe_fail"
		payload = json.dumps({"session_key": f"sess-{rid}", "message": "hi"})
		self._mk_turn(
			conv, rid, seed, "dispatching", version=4, pump_epoch=2, reserved=1, dispatch_payload=payload
		)
		ctx = self._make_ctx(self._deps(), with_mux=False)
		registered = []

		def refuse(self, method, params, **k):
			raise RuntimeError("relay connection is closed")

		ctx.mux = type(
			"_Mux",
			(),
			{"register_run": lambda self, key, *a, **k: registered.append(key), "issue_rpc": refuse},
		)()
		pump._reattach_lane(
			ctx,
			{"run_id": rid, "conversation": conv, "version": 4, "gateway_run_id": None, "last_event_seq": 0},
		)
		self.assertEqual(registered, [rid])
		self.assertIn(rid, ctx.runs)


# --------------------------------------------------------------------------- #
# 7c. jarvis#681: a SUCCESSFUL turn whose follow-up enrichment lane keeps failing
# --------------------------------------------------------------------------- #


class TestStuckFinishingAfterAFailingLane(_PipelineCase):
	"""jarvis#681 (e2e finding F26). A turn answered, ran its tools and settled. A
	background lane then died on stale credentials, roughly a minute after an API-key
	apply the main lane had already picked up. The SPA kept "Finishing..." up forever,
	which claims the answer is incomplete when it is not.

	The failing shape is driven for real, at the layer that actually breaks: the
	gateway reports NO row for this turn's session (what a live credential change
	produces), so the REAL usage effect gets ``USAGE_RETRY`` from the REAL
	``record_turn_usage`` and raises, exactly as it does in production. Nothing is
	mocked at the effect boundary, so the test cannot be satisfied by a fixture
	handing the code a healthy row.

	What that proves, and what the fix adds:
	  * jarvis#737: usage is INVISIBLE ledger work (turn_state.INVISIBLE_EFFECT_NAMES).
	    Everything the user can actually perceive (rich_outputs, auto_title, ...) is
	    the VISIBLE set, and it is already done by the time the dead lane is hit, so
	    ``message:enriched`` publishes right away and the turn STAYS ``finalizing``:
	    the state transition, the force-done budget, and the usage soft-cap guard are
	    all unchanged, only WHEN the client is told to stop waiting moves earlier.
	  * the usage retry budget still eventually force-dones the effect and the turn
	    reaches ``done``, but that does NOT publish a second time; the exactly-once
	    claim (turn_state.claim_enrichment_publish) was already spent by the early
	    visible-set publish.
	  * separately, jarvis#681's redelivery is untouched: a finalize that arrives
	    AFTER the turn is done still RE-DELIVERS ``message:enriched`` unconditionally
	    (the counterpart of the CDX-12 terminal backstop), instead of returning
	    ``already_done`` in silence and leaving a client that missed the original
	    push stuck.
	The client-side half of the fix, the deadline that bounds the affordance whatever
	the server does, is covered by frontend/src/lib/enrichmentPending.test.js.
	"""

	@contextmanager
	def _mock_enrichment_except_usage(self):
		"""``_mock_enrichment`` with the USAGE effect left REAL: this test's whole
		subject is the real usage retry, and mocking it away would test nothing. The
		poll's own sleeps are stubbed so the bounded retry costs no wall clock."""
		recs = {"rich": _Recorder(), "macro": _Recorder(), "applearn": _Recorder(), "title": _Recorder()}
		with (
			patch("jarvis.chat.turn_handler.persist_rich_outputs", recs["rich"]),
			patch("jarvis.chat.macros.advance_after_turn", recs["macro"]),
			patch("jarvis.learning.app_analysis.on_turn_end", recs["applearn"]),
			patch("jarvis.chat.title.enqueue_autotitle", recs["title"]),
			patch("jarvis.chat.wiki.wiki_enabled", return_value=False),
			patch("jarvis.chat.usage.time.sleep", lambda *a, **k: None),
		):
			yield recs

	def _settle_a_successful_turn(self, rid: str) -> str:
		"""Drive the REAL pipeline to a settled success: prepare -> stream -> terminal
		-> settlement. Returns the conversation."""
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="how many sales invoices are open?")
		self._mk_turn(conv, rid, seed, "queued", version=0, reserved=0)
		double = self._double()
		deps = self._deps(double=double, prepare=self._prepare_stub(conv, double, "success"))
		ctx = self._make_ctx(deps)
		self._pubs.clear()
		self._pump_until(ctx, lambda: self._state(rid) in ("finalizing", "done"))
		self.assertEqual(self._state(rid), "finalizing", "the answer settled; only enrichment is owed")
		return conv

	def test_a_dead_lane_holds_the_turn_then_the_budget_frees_it_and_the_event_redelivers(self):
		rid = "pmp_681"
		self._settle_a_successful_turn(rid)
		# The gateway has no row for this turn's session: the F26 shape.
		blind = _FakeSess()
		blind.list_sessions = lambda: []

		# ---- 1. jarvis#737: the VISIBLE set is already done, so the affordance
		#         releases even though the dead lane holds the STATE open. ----
		with self._gateway(blind), self._mock_enrichment_except_usage():
			out = finalize.run_finalize(rid, self._target)
		self.assertTrue(out["ok"], "finalize never errors a settled turn")
		self.assertFalse(out["done"], "usage/telemetry are still owed; the turn stays finalizing")
		self.assertTrue(out["published"], "the visible set is done, so THIS call published the clear")
		self.assertEqual(
			self._state(rid), "finalizing", "the failing lane holds the state, not the affordance"
		)
		self.assertEqual(self._effects(rid)["usage"], "pending", "released for the next cycle")
		self.assertEqual(int(self._val(rid, "usage_recorded")), 0, "the guard CAS rolled back")
		self.assertEqual(
			self._pub_kinds().count("message:enriched"),
			1,
			"the client is told to stop showing Finishing... as soon as everything it can "
			"perceive has landed, without waiting on the invisible usage lane",
		)
		# Everything the USER can see did land: the answer is complete, which is why a
		# permanent "Finishing..." is a lie rather than merely pessimistic.
		self.assertEqual(self._effects(rid)["rich_outputs"], "done")
		self.assertEqual(self._effects(rid)["auto_title"], "done")

		# ---- 2. the retry budget eventually frees the STATE too, but does NOT
		#         publish a second time; the exactly-once claim was already spent
		#         by the early visible-set publish above. ----
		for _ in range(ts.FINALIZE_MAX_ATTEMPTS):
			if self._state(rid) == "done":
				break
			with self._gateway(blind), self._mock_enrichment_except_usage():
				finalize.run_finalize(rid, self._target)
		self.assertEqual(self._state(rid), "done", "a broken lane can never strand a settled turn")
		self.assertEqual(
			self._pub_kinds().count("message:enriched"),
			1,
			"still exactly one publish: the ledger reaching done does not re-clear an "
			"affordance the visible set already cleared",
		)

		# ---- 3. THE FIX: that single publish is best-effort, so a later finalize
		#         re-delivers it instead of returning already_done in silence. ----
		amsg = self._val(rid, "assistant_message")
		self._pubs.clear()
		with self._gateway(blind), self._mock_enrichment_except_usage() as recs:
			again = finalize.run_finalize(rid, self._target)
		self.assertEqual(
			self._pub_kinds(),
			["message:enriched"],
			"a finalize on a done turn re-delivers the clear the client is waiting on, "
			"and nothing else. Before jarvis#681 this was silent, so a client that missed "
			"the one publish above stayed on Finishing... with the answer already complete",
		)
		self.assertEqual(self._pubs[0]["message_id"], amsg, "addressed to the reply on screen")
		self.assertEqual(self._pubs[0]["run_id"], rid)
		self.assertTrue(again["already_done"])
		self.assertTrue(again.get("republished"), "the re-delivery is reported to the caller")
		self.assertEqual(recs["rich"].count, 0, "re-delivery runs NO effects; it is a publish, not a redo")

	def test_a_done_turn_with_no_assistant_row_publishes_nothing(self):
		# The re-delivery is addressed to a message. A turn that never got an assistant
		# row (settled before prepare inserted one) has nothing to enrich, and must not
		# emit a message:enriched carrying a null message_id for the client to index on.
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		rid = "pmp_681_noamsg"
		self._mk_turn(conv, rid, seed, "done", version=9)
		frappe.db.commit()
		self._pubs.clear()
		out = finalize.run_finalize(rid, self._target)
		self.assertEqual(self._pubs, [], "no message:enriched with a null message_id to index on")
		self.assertTrue(out["already_done"])
		# assertIs, not assertFalse: before jarvis#681 this branch reported no outcome at
		# all, and a missing key must not read the same as a considered "nothing to send".
		self.assertIs(out.get("republished"), False, "the skipped re-delivery is reported honestly")


# --------------------------------------------------------------------------- #
# 8. Usage (turn_id) idempotency under finalize replay
# --------------------------------------------------------------------------- #


class TestUsageIdempotency(_PipelineCase):
	def test_usage_recorded_once_under_replay(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="ans", streaming=0)
		rid = "pmp_usage"
		frappe.db.set_value(CONV, conv, "session_key", "sess-usage-x")
		self._mk_turn(conv, rid, seed, "finalizing", version=5, assistant_message=amsg)
		ts.insert_required_effects(rid, ("usage",))
		frappe.db.commit()
		fake = _FakeSess()
		fake._key = "sess-usage-x"
		rec = _Recorder()

		# Two finalize passes (a replay) — record_turn_usage must fire AT MOST ONCE
		# (the usage_recorded (turn_id) CAS guard, R-4). The soft cap is never
		# double-counted.
		with self._gateway(fake), patch("jarvis.chat.usage.record_turn_usage", rec):
			finalize.run_finalize(rid, self._target)
			finalize.run_finalize(rid, self._target)

		self.assertEqual(rec.count, 1, "usage recorded exactly once across the replay")
		self.assertEqual(int(self._val(rid, "usage_recorded")), 1)
		self.assertEqual(self._state(rid), "done")

	def test_usage_guard_rolls_back_on_poll_failure_and_retries(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="ans", streaming=0)
		rid = "pmp_usage_fail"
		frappe.db.set_value(CONV, conv, "session_key", "sess-usage-y")
		self._mk_turn(conv, rid, seed, "finalizing", version=5, assistant_message=amsg)
		ts.insert_required_effects(rid, ("usage",))
		frappe.db.commit()
		fake = _FakeSess()
		fake._key = "sess-usage-y"

		# A transient poll failure must ROLL BACK the guard so usage retries next
		# cycle (never a silent permanent loss on a hiccup).
		with (
			self._gateway(fake),
			patch("jarvis.chat.usage.fetch_fresh_session_row", side_effect=RuntimeError("gateway hiccup")),
		):
			finalize.run_finalize(rid, self._target)
		self.assertEqual(int(self._val(rid, "usage_recorded")), 0, "guard rolled back on failure")
		self.assertEqual(self._effects(rid)["usage"], "pending", "usage effect stays pending for retry")

		# The retry succeeds and records once.
		rec = _Recorder()
		with self._gateway(fake), patch("jarvis.chat.usage.record_turn_usage", rec):
			finalize.run_finalize(rid, self._target)
		self.assertEqual(rec.count, 1)
		self.assertEqual(self._state(rid), "done")


# --------------------------------------------------------------------------- #
# 9. SUXF-2 — dispatch-time definite rejection carries changed_data=False
# --------------------------------------------------------------------------- #


class TestSuxf2AckFailureContract(_PipelineCase):
	def test_definite_rejection_carries_changed_data_false(self):
		"""SUXF-2: the pump's own pre-ack definite-rejection surface
		(_handle_ack_failure) must publish run:error with changed_data=False — the
		run never started, so 'No changes were made to your data' is honest (parity
		with prepare._prepare_error + legacy)."""
		from jarvis.tests.test_pump import _RejectGateway

		conv = self._mk_conv()
		rid = "pmp_suxf2"
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="", streaming=1)
		self._mk_turn(
			conv,
			rid,
			seed,
			"ready",
			version=2,
			reserved=1,
			assistant_message=amsg,
			ready_at=frappe.utils.now(),
			dispatch_payload=json.dumps({"session_key": f"sess-{rid}", "message": "hi"}),
		)
		double = _RejectGateway()
		self.addCleanup(double.stop)
		deps = self._deps(double=double)
		ctx = self._make_ctx(deps)
		self._pubs.clear()
		pump._dispatch_ready(ctx)  # OARF-5: non-blocking issue
		self._pump_until(ctx, lambda: self._state(rid) in ("errored", "recovering"))
		self.assertEqual(self._state(rid), "errored")
		err = next(p for p in self._pubs if p.get("kind") == "run:error")
		self.assertIs(err.get("changed_data"), False, "SUXF-2: pre-ack rejection => changed_data False")
		# #702 review: a definite pre-ack rejection ("policy_denied", no keyword
		# match) must classify like turn_handler's own equivalent pre-ack path
		# ("unreachable"), not fall into the mid-run "gateway" default and tell
		# the customer a rejection is a brief hiccup worth retrying.
		self.assertEqual(err.get("code"), "unreachable")

	def test_definite_rejection_pokes_an_active_switch(self):
		"""jarvis#1425 review (scoped re-review, 2026-09-27): a definite pre-ack
		rejection moves the Turn out of dispatching without going through
		invoke_settlement or turn_handler - poke it directly."""
		from jarvis.chat import llm_switch
		from jarvis.tests.test_pump import _RejectGateway

		conv = self._mk_conv()
		rid = "pmp_suxf2_switch"
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="", streaming=1)
		self._mk_turn(
			conv,
			rid,
			seed,
			"ready",
			version=2,
			reserved=1,
			assistant_message=amsg,
			ready_at=frappe.utils.now(),
			dispatch_payload=json.dumps({"session_key": f"sess-{rid}", "message": "hi"}),
		)
		double = _RejectGateway()
		self.addCleanup(double.stop)
		deps = self._deps(double=double)
		ctx = self._make_ctx(deps)
		self._pubs.clear()
		with (
			patch.object(llm_switch, "is_active", return_value=True) as is_active,
			patch.object(llm_switch, "try_apply") as try_apply,
		):
			pump._dispatch_ready(ctx)
			self._pump_until(ctx, lambda: self._state(rid) in ("errored", "recovering"))
		self.assertEqual(self._state(rid), "errored")
		is_active.assert_called_once()
		try_apply.assert_called_once()


# --------------------------------------------------------------------------- #
# 10. SUXF-1 — every recovering/errored transition mirrors the Message row
# --------------------------------------------------------------------------- #


class TestSuxf1RecoveringMirror(_PipelineCase):
	def test_watchdog_deadline_park_writes_message_mirror_and_publishes(self):
		conv = self._mk_conv()
		rid = "pmp_suxf1_park"
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="partial", streaming=1)
		epoch = self._acquire_fresh("suxf1a")
		self._mk_turn(
			conv,
			rid,
			seed,
			"streaming",
			version=4,
			pump_epoch=epoch,
			reserved=1,
			assistant_message=amsg,
			dispatching_at=frappe.utils.now(),
			deadline_at=frappe.utils.add_to_date(None, seconds=-5),  # soft deadline passed
		)
		self._pubs.clear()
		wd_deps = pump.PumpDeps()
		wd_deps.enqueue_pump_job = _Recorder()
		with patch.object(pump, "pump_configured", return_value=True):
			pump.watchdog(deps=wd_deps)
		self.assertEqual(self._state(rid), "recovering")
		# SUXF-1: the Message row mirrors the recovering state so a reload / 2nd tab
		# reconstructs the 'Reconnecting' banner (not a plain locked composer).
		row = frappe.db.get_value(MSG, amsg, ["recovering", "recovery_started_at"], as_dict=True)
		self.assertEqual(int(row["recovering"]), 1)
		self.assertIsNotNone(row["recovery_started_at"])
		self.assertIn("run:recovering", self._pub_kinds())

	def test_watchdog_budget_exhausted_errors_message_and_publishes(self):
		conv = self._mk_conv()
		rid = "pmp_suxf1_err"
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="partial", streaming=1, recovering=1)
		epoch = self._acquire_fresh("suxf1b")
		self._mk_turn(
			conv,
			rid,
			seed,
			"recovering",
			version=4,
			pump_epoch=epoch,
			reserved=1,
			assistant_message=amsg,
			recovering=1,
			dispatching_at=frappe.utils.now(),
			recovery_started_at=frappe.utils.add_to_date(None, seconds=-(pump.RECOVERY_BUDGET_S + 60)),
		)
		self._pubs.clear()
		wd_deps = pump.PumpDeps()
		wd_deps.enqueue_pump_job = _Recorder()
		with patch.object(pump, "pump_configured", return_value=True):
			pump.watchdog(deps=wd_deps)
		self.assertEqual(self._state(rid), "errored")
		# SUXF-1: a budget-exhausted turn reaches the terminal error UX — the Message
		# never sits forever at streaming=1 with an empty spinner and no backstop.
		row = frappe.db.get_value(MSG, amsg, ["streaming", "error"], as_dict=True)
		self.assertEqual(int(row["streaming"]), 0)
		self.assertTrue(row["error"])
		self.assertIn("run:error", self._pub_kinds())
		self.assertEqual(int(self._val(rid, "reserved")), 0, "credit released")

	def test_repark_after_adopt_still_reaches_terminal_error(self):
		"""SUXF-2: the streaming/recovering oscillation must still hit the budget.

		The customer-visible hang. The tenant's gateway container is bounced under a
		live turn, so every hop re-adopts the turn to ``streaming`` and cannot reach the
		run; the watchdog re-parks it each cycle on the (never re-stamped) expired
		``deadline_at``. Because the watchdog cron period is SHORTER than
		RECOVERY_BUDGET_S, a park that re-stamped ``recovery_started_at`` reset the
		budget every cycle, so ``_recovery_budget_exhausted`` could never fire: the turn
		never reached ``errored``, no ``run:error`` was ever published, and the SPA held
		the reconnecting banner forever with no error and no timeout.
		"""
		conv = self._mk_conv()
		rid = "pmp_suxf2_osc"
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="partial", streaming=1)
		epoch = self._acquire_fresh("suxf2a")
		episode_start = frappe.utils.add_to_date(None, seconds=-30)
		self._mk_turn(
			conv,
			rid,
			seed,
			"streaming",
			version=4,
			pump_epoch=epoch,
			reserved=1,
			assistant_message=amsg,
			dispatching_at=frappe.utils.now(),
			deadline_at=frappe.utils.add_to_date(None, seconds=-5),  # soft deadline passed
			recovery_started_at=episode_start,  # an episode is already under way
		)
		wd_deps = pump.PumpDeps()
		wd_deps.enqueue_pump_job = _Recorder()

		# Cycle 1: 60s budget is not spent yet (episode is 30s old), so the watchdog
		# re-parks on the expired deadline rather than erroring.
		with (
			patch.object(pump, "RECOVERY_BUDGET_S", 60),
			patch.object(pump, "pump_configured", return_value=True),
		):
			pump.watchdog(deps=wd_deps)
		self.assertEqual(self._state(rid), "recovering")
		self.assertEqual(
			frappe.utils.get_datetime(self._val(rid, "recovery_started_at")),
			frappe.utils.get_datetime(episode_start),
			"the re-park must not restart the budget clock",
		)

		# The next hop adopts the turn back to streaming (recover_adopt keeps the
		# episode clock, because this is the SAME in-flight run continuing).
		self.assertTrue(ts.recover_adopt(rid, int(self._val(rid, "version")), epoch, "streaming"))
		frappe.db.commit()
		self.assertEqual(self._state(rid), "streaming")

		# Cycle 2: the episode has now outlived the budget, so the turn must reach the
		# terminal error UX instead of oscillating forever.
		self._pubs.clear()
		with (
			patch.object(pump, "RECOVERY_BUDGET_S", 10),
			patch.object(pump, "pump_configured", return_value=True),
		):
			pump.watchdog(deps=wd_deps)
		self.assertEqual(self._state(rid), "errored")
		row = frappe.db.get_value(MSG, amsg, ["streaming", "error"], as_dict=True)
		self.assertEqual(int(row["streaming"]), 0, "the spinner must be taken down")
		self.assertTrue(row["error"], "the user must get a visible error")
		self.assertIn("run:error", self._pub_kinds())

	def test_transport_budget_exhausted_parks_and_publishes_recovering(self):
		"""SUXF-3: when the fast-retry budget proves the gateway is unreachable, park
		the shard's in-flight turns AT ONCE instead of leaving a locked spinner with no
		feedback until the per-turn deadline plus a watchdog tick."""
		conv = self._mk_conv()
		rid = "pmp_suxf3_park"
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="partial", streaming=1)
		epoch = self._acquire_fresh("suxf3a")
		self._mk_turn(
			conv,
			rid,
			seed,
			"streaming",
			version=4,
			pump_epoch=epoch,
			reserved=1,
			assistant_message=amsg,
			dispatching_at=frappe.utils.now(),
			# Deliberately NOT expired: today only the deadline park would fire, so a
			# fresh turn stays a silent spinner for the whole soft-deadline window.
			deadline_at=frappe.utils.add_to_date(None, seconds=600),
		)
		ctx = pump.PumpContext(
			relay_target_id=self._target,
			epoch=epoch,
			holder="suxf3-holder",
			hop_counter=1,
			site=frappe.local.site,
			deps=pump.PumpDeps(),
		)
		self._pubs.clear()
		pump._schedule_successor_on_exit(ctx, transport_retry=pump.TRANSPORT_RETRY_MAX)
		self.assertEqual(self._state(rid), "recovering")
		self.assertIn("run:recovering", self._pub_kinds())
		self.assertEqual(
			int(frappe.db.get_value(MSG, amsg, "recovering")),
			1,
			"the Message mirror lets a reload rebuild the banner instead of a locked composer",
		)

	def test_db_disconnect_park_writes_mirror_and_publishes(self):
		conv = self._mk_conv()
		rid = "pmp_suxf1_db"
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="partial", streaming=1)
		epoch = self._acquire_fresh("suxf1c")
		self._mk_turn(
			conv,
			rid,
			seed,
			"streaming",
			version=4,
			pump_epoch=epoch,
			reserved=1,
			assistant_message=amsg,
			dispatching_at=frappe.utils.now(),
		)
		ctx = pump.PumpContext(
			relay_target_id=self._target,
			epoch=epoch,
			holder="db",
			hop_counter=0,
			site=frappe.local.site,
			deps=self._deps(),
		)
		self._pubs.clear()
		pump._park_affected_recovering(ctx)
		self.assertEqual(self._state(rid), "recovering")
		self.assertEqual(int(frappe.db.get_value(MSG, amsg, "recovering") or 0), 1)
		self.assertIn("run:recovering", self._pub_kinds())


# --------------------------------------------------------------------------- #
# 11. OARF-6 — the bench-side delta batcher relocated into the lane handler
# --------------------------------------------------------------------------- #


class TestDeltaBatcher(_PipelineCase):
	def test_delta_publishes_are_batched_not_per_frame(self):
		"""OARF-6: the 'success' transcript streams many cumulative delta frames at a
		1ms cadence (< the 250ms batch interval), so the relocated batcher must
		coalesce them into FEW commits+publishes (N=10/250ms) — a bounded gap count,
		not one publish per frame."""
		import math

		from jarvis.tests.harness import transcripts as _t

		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="hello")
		rid = "pmp_batch"
		fake = _FakeSess()
		double = self._double()

		def real_prepare(run_id, target):
			with self._gateway(fake), self._pump_on():
				prepare.run_prepare(run_id, target)

		self._mk_turn(conv, rid, seed, "queued", version=0, reserved=0)
		deps = self._deps(double=double, prepare=real_prepare)
		ctx = self._make_ctx(deps)
		pump._promote_queued(ctx)
		double.arm(rid, "success")
		self._pubs.clear()
		self._pump_until(ctx, lambda: self._state(rid) in ("finalizing", "done"))

		deltas = [p for p in self._pubs if p.get("kind") == "assistant:delta"]
		frames = [f for f in _t.get("success")["frames"] if f.get("op") == "assistant"]
		self.assertGreater(len(frames), 15, "the success transcript streams many delta frames")
		self.assertGreaterEqual(len(deltas), 1, "at least one delta published (first token flushes now)")
		self.assertLess(len(deltas), len(frames), "batcher coalesced deltas (fewer publishes than frames)")
		# Cadence bound (size-triggered under the fast cadence): ceil(frames/N) + a
		# small slop for the immediate first-token flush + the terminal tail flush.
		self.assertLessEqual(
			len(deltas),
			math.ceil(len(frames) / pump._DELTA_BATCH_SIZE) + 3,
			"publish count within the N=10 batch cadence",
		)


# --------------------------------------------------------------------------- #
# 11. CDX-5 — the PRODUCTION tool applier (no recorder injection)
# --------------------------------------------------------------------------- #


class TestToolApplierEquivalence(_PipelineCase):
	"""CDX-5 equivalence RE-RUN: the tool-heavy transcript through the pump with the
	DEFAULT (production) ``apply_tool`` — NOT the recorder the Stage-B evidence used.
	Built-in agent tools (browser) must produce their durable role=tool receipt +
	tool-end update + start/end publishes; ``jarvis__*`` callback-owned tools must
	publish lifecycle ONLY (no pump-owned receipt row)."""

	def test_production_applier_tool_heavy_equivalence(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="how much do we owe?")
		rid = "pmp_toolheavy"
		self._mk_turn(conv, rid, seed, "queued", version=0, reserved=0)
		double = self._double()
		deps = self._deps(double=double, prepare=self._prepare_stub(conv, double, "tool-heavy"))
		# The whole point of CDX-5: use the REAL applier, not a recorder.
		deps.apply_tool = pump.PumpDeps().apply_tool
		ctx = self._make_ctx(deps)
		self._pubs.clear()
		self._pump_until(ctx, lambda: self._state(rid) in ("finalizing", "done"))

		# Built-in tool (browser, t3): durable receipt row inserted + closed.
		row = frappe.db.get_value(
			MSG,
			{"conversation": conv, "tool_call_id": "t3", "role": "tool"},
			["name", "tool_name", "tool_status", "streaming"],
			as_dict=True,
		)
		self.assertIsNotNone(row, "built-in browser tool got a durable role=tool receipt")
		self.assertEqual(row["tool_name"], "browser")
		self.assertEqual(row["tool_status"], "completed")
		self.assertEqual(int(row["streaming"]), 0, "tool-end closed the receipt")

		# jarvis__* tools (t1/t2): NO pump-owned receipt row (callback owns it, R-6).
		self.assertFalse(
			frappe.db.exists(MSG, {"conversation": conv, "tool_call_id": "t1", "role": "tool"}),
			"jarvis__* tool receipt is NOT pump-owned",
		)
		self.assertFalse(frappe.db.exists(MSG, {"conversation": conv, "tool_call_id": "t2", "role": "tool"}))

		assistant = frappe.db.get_value(TURN, rid, "assistant_message")
		owned = frappe.db.get_value(MSG, assistant, "tool_call_ids")
		self.assertEqual(set(json.loads(owned)), {"t1", "t2", "t3"})

		# Lifecycle publishes fired for ALL three tools (3 start + 3 end), epoch-fenced.
		starts = [p for p in self._pubs if p.get("kind") == "tool:start"]
		ends = [p for p in self._pubs if p.get("kind") == "tool:end"]
		self.assertEqual(len(starts), 3, "a tool:start per tool")
		self.assertEqual(len(ends), 3, "a tool:end per tool")
		for p in starts + ends:
			# CDX-3: EVERY pump tool event (built-in AND jarvis__*) carries the run-scoped
			# fence keys — run_id + pump_epoch + event_seq — so the client can fence a stale
			# writer's tool straggler even though jarvis__* events have no message_id.
			self.assertEqual(p.get("pump_epoch"), ctx.epoch, "tool events epoch-fenced (P0-3 contract)")
			self.assertEqual(p.get("run_id"), rid, "tool events carry run_id (CDX-3 run-scoped fence)")
			self.assertIsNotNone(p.get("event_seq"), "tool events carry event_seq (CDX-3)")
		# The built-in tool's publishes carry the receipt message_id; jarvis__ ones None.
		bstart = next(p for p in starts if p.get("tool_call_id") == "t3")
		self.assertEqual(bstart.get("message_id"), row["name"])
		jstart = next(p for p in starts if p.get("tool_call_id") == "t1")
		self.assertIsNone(jstart.get("message_id"))

	def test_builtin_tool_row_idempotent_on_replay(self):
		# CDX-5: a re-applied start (hop re-attach / replayed frame) reuses the durable
		# (conversation, tool_call_id) row instead of doubling it.
		conv = self._mk_conv()
		rid = "pmp_toolidem"
		self._mk_msg(conv, content="x")
		self._mk_turn(conv, rid, self._mk_msg(conv), "streaming", version=3, pump_epoch=1)
		ctx = self._make_ctx(self._deps(), with_mux=False)
		ctx.epoch = int(frappe.db.get_value("Jarvis Relay Pump", self._target, "pump_epoch"))
		rs = pump._RunState(
			run_id=rid,
			conversation=conv,
			owner=TEST_USER,
			assistant_message=None,
			session_key="s",
			version=int(frappe.db.get_value(TURN, rid, "version")),
		)
		ev = {"event_seq": 1, "phase": "start", "tool_name": "browser", "tool_call_id": "tz", "title": "t"}
		pump._default_apply_tool(ctx, rs, ev)
		pump._default_apply_tool(ctx, rs, ev)  # replay
		rows = frappe.get_all(MSG, filters={"conversation": conv, "tool_call_id": "tz", "role": "tool"})
		self.assertEqual(len(rows), 1, "replayed tool start reuses the durable row (idempotent)")

	def test_stale_pump_tool_application_after_takeover_writes_nothing(self):
		# CDX-15: pause A immediately before its tool application; B takes over (epoch E+1)
		# and SETTLES the turn; A resumes and applies a tool-start. The fence CAS affects
		# 0 rows, so A inserts NO durable tool row into the already-settled conversation
		# and publishes NOTHING — the LeaseLostExit routes A through the shared exit.
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="q")
		amsg = self._mk_msg(conv, role="assistant", content="partial", streaming=1)
		rid = "pmp_tool_takeover"
		# A owns a streaming turn. _make_ctx acquires the lease (epoch EA) and re-stamps
		# this turn to EA — so A is the legit owner at EA with the turn's current version.
		self._mk_turn(conv, rid, seed, "streaming", version=5, reserved=1, assistant_message=amsg)
		frappe.db.commit()
		ctx_a = self._make_ctx(self._deps(), with_mux=False)
		EA = ctx_a.epoch
		self.assertEqual(int(frappe.db.get_value(TURN, rid, "pump_epoch")), EA, "turn owned by A at EA")
		rs_a = pump._RunState(
			run_id=rid,
			conversation=conv,
			owner=TEST_USER,
			assistant_message=amsg,
			session_key="s",
			version=int(frappe.db.get_value(TURN, rid, "version")),
		)
		# --- A pauses here. Make the lease stale so B can take over (epoch EA+1, re-stamps
		# the turn) and SETTLES it. ---
		frappe.db.set_value(
			"Jarvis Relay Pump",
			self._target,
			"lease_expires_at",
			frappe.utils.add_to_date(None, seconds=-5),
			update_modified=False,
		)
		frappe.db.commit()
		won, e2 = ts.lease_acquire(self._target, "hopB")
		self.assertTrue(won)
		self.assertEqual(e2, EA + 1)
		vB = int(frappe.db.get_value(TURN, rid, "version"))
		self.assertTrue(ts.mark_terminal_observed(rid, vB, e2, "relay:final", {"text": "final"}))
		frappe.db.commit()
		self.assertTrue(ts.settle_finalizing(rid, vB + 1, e2, required_effects=("terminal_publish",)))
		frappe.db.commit()
		self.assertEqual(self._state(rid), "finalizing")
		# --- A resumes and applies the buffered tool-start. It must write/publish nothing. ---
		self._pubs.clear()
		ev = {
			"event_seq": 9,
			"phase": "start",
			"tool_name": "browser",
			"tool_call_id": "tk_stale",
			"title": "t",
		}
		with self.assertRaises(ts.LeaseLostExit):
			pump._default_apply_tool(ctx_a, rs_a, ev)
		self.assertFalse(
			frappe.db.exists(MSG, {"conversation": conv, "tool_call_id": "tk_stale", "role": "tool"}),
			"stale pump inserted NO durable tool row into the settled conversation",
		)
		self.assertEqual(
			[p for p in self._pubs if p.get("kind") in ("tool:start", "tool:end")],
			[],
			"stale pump published NO tool lifecycle event",
		)

	def test_tool_apply_failure_after_fence_rolls_back_before_quarantine(self):
		# CDX-18: an exception AFTER the apply_tool_fenced CAS wins (the durable tool-row write
		# or the atomic commit raises) must roll the partial txn back BEFORE it propagates to
		# the mux, else quarantine's recovery CAS would COMMIT this half-done txn (Turn version
		# + watermark advanced, tool row MISSING => replay skips the precious event). Inject a
		# failure right after the fence CAS and assert codex's four conditions.
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="q")
		amsg = self._mk_msg(conv, role="assistant", content="partial", streaming=1)
		rid = "pmp_tool_cdx18"
		self._mk_turn(
			conv, rid, seed, "streaming", version=5, reserved=1, last_event_seq=3, assistant_message=amsg
		)
		frappe.db.commit()
		ctx = self._make_ctx(self._deps(), with_mux=False)  # acquires the lease + re-stamps the turn to E
		V = int(frappe.db.get_value(TURN, rid, "version"))
		W = int(frappe.db.get_value(TURN, rid, "last_event_seq") or 0)
		rs = pump._RunState(
			run_id=rid,
			conversation=conv,
			owner=TEST_USER,
			assistant_message=amsg,
			session_key="s",
			version=V,
		)
		self._pubs.clear()
		ev = {
			"event_seq": 9,
			"phase": "start",
			"tool_name": "browser",
			"tool_call_id": "tk_boom",
			"title": "t",
		}
		# The fence CAS wins first; the durable row insert then raises (disk full / lock wait).
		with patch.object(pump, "_insert_tool_start_row", side_effect=RuntimeError("disk full")):
			with self.assertRaises(RuntimeError):
				pump._default_apply_tool(ctx, rs, ev)
		# (1) Turn version + watermark are back at their pre-event values (the CAS rolled back).
		self.assertEqual(
			int(frappe.db.get_value(TURN, rid, "version")), V, "Turn version restored — no leaked advance"
		)
		self.assertEqual(
			int(frappe.db.get_value(TURN, rid, "last_event_seq") or 0),
			W,
			"watermark restored — no leaked advance",
		)
		self.assertEqual(rs.version, V, "in-memory rs.version re-synced from the durable row after rollback")
		# (2) No durable tool row was written.
		self.assertFalse(
			frappe.db.exists(MSG, {"conversation": conv, "tool_call_id": "tk_boom", "role": "tool"}),
			"no tool receipt row inserted on the failed apply",
		)
		# (3) No lifecycle event published.
		self.assertEqual(
			[p for p in self._pubs if p.get("kind") in ("tool:start", "tool:end")],
			[],
			"no tool lifecycle event published on the failed apply",
		)
		# (4) Quarantine/recovery proceeds from a FRESH transaction: _park_recovering marks the
		#     turn recovering against the CLEAN pre-event version (V -> V+1), NOT a leaked V+1.
		pump._park_recovering(ctx, rid, reason="precious_fault")
		self.assertEqual(self._state(rid), "recovering", "recovery proceeded from a fresh, consistent txn")
		self.assertEqual(
			int(frappe.db.get_value(TURN, rid, "version")),
			V + 1,
			"recovery CAS bumped the CLEAN version exactly once",
		)

	# --------------------------------------------------------------------------- #
	# 12. CDX-6 — usage honesty (no permanent 'recorded' on stale/missing data)
	# --------------------------------------------------------------------------- #

	def test_jarvis_tool_owner_lock_sees_a_concurrent_reply_write(self):
		# Export hang: the web worker attached a file card to the reply ~27 ms before the
		# pump recorded a jarvis__ tool id on the same row. The jarvis__ path skipped the
		# commit-first, so record_tool_owner's FOR UPDATE ran on an older read view; with
		# innodb_snapshot_isolation that raises 1020 "Record has changed", the lane is
		# quarantined and the answer waits ~80-90 s for the next hop. Reproduced here with
		# a real second connection, not a mock.
		try:
			frappe.db.sql("SET SESSION innodb_snapshot_isolation = ON")
		except Exception:
			self.skipTest("this database has no innodb_snapshot_isolation")
		self.addCleanup(frappe.db.sql, "SET SESSION innodb_snapshot_isolation = OFF")
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="export it")
		amsg = self._mk_msg(conv, role="assistant", content="partial", streaming=1)
		rid = "pmp_tool_snapshot"
		self._mk_turn(conv, rid, seed, "streaming", version=3, reserved=1, assistant_message=amsg)
		frappe.db.commit()
		ctx = self._make_ctx(self._deps(), with_mux=False)
		rs = pump._RunState(
			run_id=rid,
			conversation=conv,
			owner=TEST_USER,
			assistant_message=amsg,
			session_key="s",
			version=int(frappe.db.get_value(TURN, rid, "version")),
		)
		frappe.db.commit()
		# The pump's transaction reads the reply: its read view is taken here.
		frappe.db.sql("SELECT content FROM `tabJarvis Chat Message` WHERE name=%s", amsg)
		# The web worker saves the file card onto the same reply and commits.
		other = _second_connection()
		try:
			other.sql(
				"UPDATE `tabJarvis Chat Message` SET content=%s WHERE name=%s",
				("partial [file card]", amsg),
			)
			other.commit()
		finally:
			other.close()
		ev = {"event_seq": 1, "phase": "start", "tool_name": "jarvis__export", "tool_call_id": "tj1"}
		pump._default_apply_tool(ctx, rs, ev)  # raised 1020 before the fix
		row = frappe.db.sql(
			"SELECT content, tool_call_ids FROM `tabJarvis Chat Message` WHERE name=%s", amsg, as_dict=True
		)[0]
		self.assertEqual(row.content, "partial [file card]", "the web worker's file card is kept")
		self.assertEqual(json.loads(row.tool_call_ids), ["tj1"], "the jarvis__ tool id is recorded")


class TestUsageHonesty(_PipelineCase):
	def _finalizing_usage_turn(self, rid, session_key):
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="ans", streaming=0)
		frappe.db.set_value(CONV, conv, "session_key", session_key)
		self._mk_turn(conv, rid, seed, "finalizing", version=5, assistant_message=amsg)
		ts.insert_required_effects(rid, ("usage",))
		frappe.db.commit()

	def test_stale_row_does_not_mark_recorded(self):
		# CDX-6: a fresh=False row is a `retry` — the usage effect must NOT commit the
		# guard; it stays pending for a later cycle (never a silent permanent loss).
		self._finalizing_usage_turn("pmp_usage_stale", "sess-stale")
		fake = _FakeSess()
		fake._key = "sess-stale"
		stale_row = {"key": "sess-stale", "totalTokensFresh": False, "inputTokens": 10, "outputTokens": 5}
		with self._gateway(fake), patch("jarvis.chat.usage.fetch_fresh_session_row", return_value=stale_row):
			finalize.run_finalize("pmp_usage_stale", self._target)
		self.assertEqual(int(self._val("pmp_usage_stale", "usage_recorded")), 0, "guard NOT set on stale")
		self.assertEqual(self._effects("pmp_usage_stale")["usage"], "pending", "usage stays pending")

	def test_no_row_does_not_mark_recorded(self):
		# CDX-6: no row at all (None) is a `retry`.
		self._finalizing_usage_turn("pmp_usage_none", "sess-none")
		fake = _FakeSess()
		fake._key = "sess-none"
		with self._gateway(fake), patch("jarvis.chat.usage.fetch_fresh_session_row", return_value=None):
			finalize.run_finalize("pmp_usage_none", self._target)
		self.assertEqual(int(self._val("pmp_usage_none", "usage_recorded")), 0)
		self.assertEqual(self._effects("pmp_usage_none")["usage"], "pending")

	def test_delayed_fresh_row_records_on_retry(self):
		# CDX-6: stale on the first cycle (pending), fresh on the next (recorded once).
		self._finalizing_usage_turn("pmp_usage_delay", "sess-delay")
		fake = _FakeSess()
		fake._key = "sess-delay"
		stale = {"key": "sess-delay", "totalTokensFresh": False}
		fresh = {"key": "sess-delay", "totalTokensFresh": True, "inputTokens": 40, "outputTokens": 10}
		with self._gateway(fake), patch("jarvis.chat.usage.fetch_fresh_session_row", return_value=stale):
			finalize.run_finalize("pmp_usage_delay", self._target)
		self.assertEqual(self._effects("pmp_usage_delay")["usage"], "pending")
		rec = _Recorder()
		with (
			self._gateway(fake),
			patch("jarvis.chat.usage.fetch_fresh_session_row", return_value=fresh),
			patch("jarvis.chat.usage.record_turn_usage", rec),
		):
			finalize.run_finalize("pmp_usage_delay", self._target)
		self.assertEqual(rec.count, 1, "recorded exactly once on the fresh retry")
		self.assertEqual(int(self._val("pmp_usage_delay", "usage_recorded")), 1)
		self.assertEqual(self._state("pmp_usage_delay"), "done")

	def test_reply_chars_passed_for_claude_cli_row_only(self):
		# jarvis-admin-v2#631: the reply length is looked up once, only for a claude-cli row.
		cli_row = {
			"key": "sess-cli",
			"totalTokensFresh": True,
			"inputTokens": 2,
			"outputTokens": 2,
			"agentRuntime": {"id": "claude-cli", "source": "model"},
		}
		gpt_row = {
			"key": "sess-gpt",
			"totalTokensFresh": True,
			"inputTokens": 2,
			"outputTokens": 2,
			"agentRuntime": {"id": "default", "source": "provider"},
		}
		for rid, key, row, expected in (
			("pmp_usage_cli", "sess-cli", cli_row, 3),
			("pmp_usage_gpt", "sess-gpt", gpt_row, None),
		):
			self._finalizing_usage_turn(rid, key)
			fake = _FakeSess()
			fake._key = key
			rec = _Recorder()
			with (
				self._gateway(fake),
				patch("jarvis.chat.usage.fetch_fresh_session_row", return_value=row),
				patch("jarvis.chat.usage.record_turn_usage", rec),
				patch("jarvis.chat.usage.reply_char_count", return_value=3) as lookup,
			):
				finalize.run_finalize(rid, self._target)
			self.assertEqual(rec.count, 1)
			self.assertEqual(rec.calls[0][1].get("reply_chars"), expected)
			self.assertEqual(lookup.call_count, 0 if expected is None else 1)

	def test_no_session_key_does_not_mark_recorded(self):
		# CDX-6: a SUCCESSFUL turn with NO session key is unattributed real usage, NOT
		# legitimate zero — it must NOT permanently mark usage recorded; it retries (and
		# the force-done budget logs the undercount if the key never materializes).
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="ans", streaming=0)
		# Deliberately DO NOT set conv.session_key and no dispatch_payload session_key.
		self._mk_turn(conv, "pmp_usage_nokey", seed, "finalizing", version=5, assistant_message=amsg)
		ts.insert_required_effects("pmp_usage_nokey", ("usage",))
		frappe.db.commit()
		finalize.run_finalize("pmp_usage_nokey", self._target)
		self.assertEqual(
			int(self._val("pmp_usage_nokey", "usage_recorded")), 0, "no-session-key does NOT mark recorded"
		)
		self.assertEqual(self._effects("pmp_usage_nokey")["usage"], "pending", "usage stays pending to retry")

	def test_unmapped_user_positive_delta_retries(self):
		# CDX-6: a FRESH POSITIVE token delta whose session_key has no `Jarvis Chat
		# Session` user mapping is unattributed real usage => USAGE_RETRY, never VALID_ZERO.
		from jarvis.chat import usage as _usage

		row = {"key": "sess-unmapped", "totalTokensFresh": True, "inputTokens": 30, "outputTokens": 12}
		# Ensure there is no mapping row for this session key.
		frappe.db.delete(SESSION, {"session_key": "sess-unmapped"})
		frappe.db.commit()
		self.assertEqual(
			_usage.record_turn_usage("sess-unmapped", row),
			_usage.USAGE_RETRY,
			"positive delta + unmapped user => RETRY (not VALID_ZERO)",
		)


# --------------------------------------------------------------------------- #
# 13. CDX-12 — terminal_publish backstop
# --------------------------------------------------------------------------- #


class TestTerminalPublishBackstop(_PipelineCase):
	def test_suppressed_settlement_terminal_delivered_by_finalize(self):
		# CDX-12: settlement's terminal publish is LOST (belt-skip / socket hiccup) but
		# the DB settled; finalize's terminal_publish effect re-delivers run:end so the
		# client can clear its spinner from durable truth.
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="final answer", streaming=0)
		rid = "pmp_termpub"
		self._mk_turn(
			conv,
			rid,
			seed,
			"finalizing",
			version=5,
			pump_epoch=1,
			last_event_seq=7,
			assistant_message=amsg,
			terminal_kind="relay:final",
			terminal_payload=json.dumps({"text": "final answer"}),
		)
		# The owed set includes terminal_publish (CDX-12).
		ts.insert_required_effects(rid, settlement.FINAL_EFFECTS)
		frappe.db.commit()
		self.assertIn("terminal_publish", self._effects(rid))
		self._pubs.clear()
		with self._mock_enrichment():
			finalize.run_finalize(rid, self._target)
		ends = [p for p in self._pubs if p.get("kind") == "run:end"]
		self.assertGreaterEqual(len(ends), 1, "finalize re-published the terminal run:end")
		self.assertEqual(ends[0].get("run_id"), rid)
		# CDX-12: the re-publish carries a STABLE terminal identity (run_id + epoch +
		# terminal seq = the durable watermark) so the client one-shot fence dedupes it.
		self.assertEqual(ends[0].get("pump_epoch"), 1)
		self.assertEqual(ends[0].get("event_seq"), 7, "terminal seq = the durable watermark")
		self.assertEqual(self._effects(rid)["terminal_publish"], "done")

	def test_settlement_and_finalize_terminals_share_identity(self):
		# CDX-12: settlement's authoritative terminal AND finalize's backstop re-publish
		# carry the SAME (run_id, pump_epoch, event_seq) so the client one-shot fence
		# recognises the backstop as a duplicate of the settled terminal (no repeated
		# announcement / reload) — while still clearing a spinner on a genuine miss.
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="hello", streaming=1)
		rid = "pmp_term_identity"
		E = self._acquire_fresh("hopT")
		self._mk_turn(
			conv,
			rid,
			seed,
			"terminal_observed",
			version=4,
			pump_epoch=E,
			last_event_seq=11,
			assistant_message=amsg,
			terminal_kind="relay:final",
			terminal_payload=json.dumps({"text": "hello"}),
		)
		frappe.db.commit()
		self._pubs.clear()
		# Settlement emits the authoritative terminal.
		settlement.invoke_settlement(
			rid,
			relay_target_id=self._target,
			epoch=E,
			version=4,
			terminal_kind="relay:final",
			terminal_payload={"text": "hello"},
			assistant_message=amsg,
			owner=TEST_USER,
			conversation=conv,
			deps=self._deps(),
		)
		settle_end = next(p for p in self._pubs if p.get("kind") == "run:end")
		# Finalize's backstop re-publish.
		self._pubs.clear()
		with self._mock_enrichment():
			finalize.run_finalize(rid, self._target)
		fin_end = next(p for p in self._pubs if p.get("kind") == "run:end")
		self.assertEqual(
			(settle_end.get("run_id"), settle_end.get("pump_epoch"), settle_end.get("event_seq")),
			(fin_end.get("run_id"), fin_end.get("pump_epoch"), fin_end.get("event_seq")),
			"settlement + finalize terminals share a stable identity (one-shot dedup)",
		)
		self.assertEqual(settle_end.get("event_seq"), 11)

	def test_completed_pump_turn_persists_real_duration(self):
		# CDX-20 / F4: the pump projects the assistant row via raw SQL (and the streaming batcher
		# writes deltas with update_modified=False), so `modified` never advanced past the
		# placeholder insert — a reload's duration read 0.0s. Settlement now stamps a dedicated
		# `reply_duration_ms` on ONE baseline SHARED with the live timer: run:start (dispatching_at,
		# stamped immediately before run:start is published) -> settlement (now). It must NOT rewrite
		# the `creation` audit field, and must anchor on dispatching_at (run:start ~15s ago), NOT
		# first_event_at (the chat.send ACK ~12s ago, which undercounts the span the user watched).
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="hi", streaming=1)
		creation_before = frappe.db.get_value(MSG, amsg, "creation")
		rid = "pmp_duration"
		E = self._acquire_fresh("hopDur")
		self._mk_turn(
			conv,
			rid,
			seed,
			"terminal_observed",
			version=4,
			pump_epoch=E,
			last_event_seq=7,
			assistant_message=amsg,
			terminal_kind="relay:final",
			terminal_payload=json.dumps({"text": "hi"}),
			# run:start (dispatching_at) ~15s ago; first token (first_event_at) ~12s ago. The live
			# timer measured run:start->run:end, so the persisted value must anchor on dispatching_at.
			dispatching_at=frappe.utils.add_to_date(None, seconds=-15),
			first_event_at=frappe.utils.add_to_date(None, seconds=-12),
		)
		frappe.db.commit()
		settlement.invoke_settlement(
			rid,
			relay_target_id=self._target,
			epoch=E,
			version=4,
			terminal_kind="relay:final",
			terminal_payload={"text": "hi"},
			assistant_message=amsg,
			owner=TEST_USER,
			conversation=conv,
			deps=self._deps(),
		)
		row = frappe.db.get_value(MSG, amsg, ["creation", "reply_duration_ms"], as_dict=True)
		# CDX-20: the `creation` audit field is UNTOUCHED (no longer repurposed as a metric).
		self.assertEqual(row.creation, creation_before, "creation (the audit field) must not be rewritten")
		# Live-definition equality within tolerance: the persisted span == now - dispatching_at
		# (run:start->settlement) ≈ 15s. This distinguishes the correct dispatching_at anchor from
		# the round-3 first_event_at anchor, which would read ~12s.
		self.assertIsNotNone(row.reply_duration_ms, "a dedicated reply_duration_ms is persisted")
		secs = row.reply_duration_ms / 1000
		self.assertGreaterEqual(
			secs,
			14,
			f"duration anchors on dispatching_at (run:start ~15s), not first_event_at (~12s); got {secs}s",
		)
		self.assertLess(
			secs, 30, "duration stays within the UI's sane window (test-timing tolerance around 15s)"
		)

	def test_terminal_publish_for_errored_turn_republishes_run_error(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="", streaming=0, error="boom")
		rid = "pmp_termpub_err"
		self._mk_turn(
			conv,
			rid,
			seed,
			"errored",
			version=6,
			pump_epoch=1,
			assistant_message=amsg,
			terminal_kind="relay:error",
			terminal_payload=json.dumps({"state": "error", "error": "boom"}),
			error="boom",
		)
		ts.insert_required_effects(rid, settlement.TERMINAL_EFFECTS)
		frappe.db.commit()
		self._pubs.clear()
		with self._mock_enrichment():
			finalize.run_finalize(rid, self._target)
		errs = [p for p in self._pubs if p.get("kind") == "run:error"]
		self.assertGreaterEqual(len(errs), 1, "errored terminal re-published as run:error")
		self.assertEqual(self._effects(rid)["terminal_publish"], "done")


# --------------------------------------------------------------------------- #
# 14. CDX-7 — prepare writes are actor-fenced (no orphan on a lost claim)
# --------------------------------------------------------------------------- #


class TestPrepareActorFencing(_PipelineCase):
	def test_stale_prepare_after_reclaim_leaves_no_orphan(self):
		# CDX-7: pause a prepare AFTER it creates its placeholder; a watchdog reclaim
		# bumps the version (preparing->recovering->queued); the stale prepare then
		# resumes, LOSES the actor-fenced attach, and cleans its orphan placeholder —
		# the turn is left cleanly queued with assistant_message NULL and no dangling
		# streaming row.
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="hi")
		rid = "pmp_prep_fence"
		self._mk_turn(conv, rid, seed, "queued", version=1, reserved=1)
		fake = _FakeSess()

		created = {}
		orig = prepare._create_placeholder_locked

		def _capture_then_reclaim(conversation):
			# Create the placeholder exactly as prepare would...
			name = orig(conversation)
			created["msg"] = name
			# ...then simulate a watchdog reclaim landing in the pause window: bump the
			# turn's version out from under this prepare (preparing->recovering->queued).
			row = ts.read_turn(rid)
			self.assertTrue(ts.mark_recovering(rid, int(row["version"])))
			frappe.db.commit()
			self.assertTrue(ts.recover_to_queued(rid, int(row["version"]) + 1))
			frappe.db.commit()
			return name

		with (
			self._gateway(fake),
			self._pump_on(),
			patch.object(prepare, "_create_placeholder_locked", _capture_then_reclaim),
		):
			# claim_preparing runs FIRST (version 1->2); then our patched placeholder
			# creator reclaims (2->recovering->queued, version 3+); the attach CAS at
			# version 2 then affects 0 rows and prepare cleans its orphan.
			res = prepare.run_prepare(rid, self._target)

		self.assertEqual(res.get("skipped"), "attach_lost", "the stale prepare lost the actor-fenced attach")
		# The orphan placeholder was cleaned (deleted).
		self.assertFalse(frappe.db.exists(MSG, created["msg"]), "orphan placeholder deleted")
		# The turn is cleanly re-queued with NO stale prepare refs.
		self.assertEqual(self._state(rid), "queued")
		self.assertIsNone(self._val(rid, "assistant_message"), "no orphan placeholder attached")


# --------------------------------------------------------------------------- #
# 16. jarvis#560: per-MESSAGE model attribution
# --------------------------------------------------------------------------- #


class _ModelRowSess(_FakeSess):
	"""``_FakeSess`` whose ``sessions.list`` returns a caller-supplied row.

	The row is the REAL agent payload shape, not a convenience dict: the field
	names and their casing are what ``buildGatewaySessionRow`` emits in
	gateway image version 2026.6.8 (``key``, ``model``, ``modelProvider``,
	``totalTokensFresh``, ``inputTokens``, ``outputTokens``, ``totalTokens``), so
	``fetch_fresh_session_row`` and ``resolved_model_identity`` run for real
	against the shape the gateway actually sends. A gateway rename would fail
	these tests the same way it would break production."""

	def __init__(self, session_key: str, **row):
		super().__init__()
		self._key = session_key
		self._row = {"key": session_key, **row}

	def list_sessions(self):
		return [self._row]


class TestReplyModelAttribution(_PipelineCase):
	"""A reply must be able to name the model that wrote it (jarvis#560).

	Jarvis writes to the customer's ERP, so "which model proposed this journal
	entry" is a per-MESSAGE question. Every assertion here reads the durable
	``Jarvis Chat Message`` row (what an auditor or support would read months
	later), never an in-memory return value.

	Token counters are deliberately zero: that is ``record_turn_usage``'s
	VALID_ZERO path, which does NOT commit user/monthly counters, so these tests
	leave no committed state behind a FrappeTestCase rollback cannot undo. The
	attribution write itself is exercised end to end regardless, because it happens
	before the counter arithmetic."""

	def _finalizing_turn(self, rid, session_key, *, model_override=""):
		"""A settled turn with a real assistant row and its usage effect owed."""
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="ans", streaming=0)
		frappe.db.set_value(CONV, conv, "session_key", session_key)
		if model_override:
			frappe.db.set_value(CONV, conv, "model_override", model_override)
		self._mk_turn(conv, rid, seed, "finalizing", version=5, assistant_message=amsg)
		ts.insert_required_effects(rid, ("usage",))
		frappe.db.commit()
		return conv, amsg

	def _msg(self, name):
		return frappe.db.get_value(MSG, name, ["model", "provider", "role"], as_dict=True)

	def _row_sess(self, session_key, **over):
		row = {"totalTokensFresh": True, "inputTokens": 0, "outputTokens": 0, "totalTokens": 900}
		row.update(over)
		return _ModelRowSess(session_key, **row)

	def test_resolved_model_is_stamped_on_the_assistant_row(self):
		# The happy path: the model the gateway attributes to this turn's session
		# lands on the assistant row, paired with its provider (two providers can
		# serve the same model id, so the PAIR is the identity).
		rid = "pmp_model_stamp"
		_conv, amsg = self._finalizing_turn(rid, "sess-model-stamp", model_override="glm-4.7")
		sess = self._row_sess("sess-model-stamp", model="glm-4.7", modelProvider="openai_compat")
		with self._gateway(sess):
			finalize.run_finalize(rid, self._target)
		row = self._msg(amsg)
		self.assertEqual(row.model, "glm-4.7", "the resolved model is stamped on the reply")
		self.assertEqual(row.provider, "openai_compat", "paired with the provider that served it")
		self.assertEqual(self._effects(rid)["usage"], "done")

	def test_failover_records_the_model_that_answered_not_the_requested_one(self):
		# The case the issue exists for. The conversation asked for
		# gemini-3.6-flash; the chain fell over and glm-4.7 actually answered.
		# Nothing else in the system records the substitution, so the row MUST name
		# the answerer. A stamp that echoed the REQUEST would be worse than no
		# stamp, because it would look like corroboration.
		rid = "pmp_model_failover"
		_conv, amsg = self._finalizing_turn(rid, "sess-model-failover", model_override="gemini-3.6-flash")
		sess = self._row_sess("sess-model-failover", model="glm-4.7", modelProvider="openai_compat")
		with self._gateway(sess):
			finalize.run_finalize(rid, self._target)
		row = self._msg(amsg)
		self.assertEqual(row.model, "glm-4.7", "the model that ANSWERED is recorded")
		self.assertNotEqual(
			row.model,
			"gemini-3.6-flash",
			"the requested model must not be echoed onto a failed-over reply",
		)
		self.assertEqual(row.provider, "openai_compat", "the substitute provider is recorded too")
		self.assertEqual(
			frappe.db.get_value(CONV, _conv, "model_override"),
			"gemini-3.6-flash",
			"the conversation still asks for the model the user picked; only the "
			"reply knows it was answered by another",
		)

	def test_row_without_a_model_leaves_the_stamp_blank(self):
		# An agent-direct pool that never resolved a model reports no model at
		# all. Writing "" over the field would be indistinguishable from a real
		# answer of "unknown"; leave it blank and let the UI say nothing.
		rid = "pmp_model_absent"
		_conv, amsg = self._finalizing_turn(rid, "sess-model-absent")
		with self._gateway(self._row_sess("sess-model-absent")):
			finalize.run_finalize(rid, self._target)
		row = self._msg(amsg)
		self.assertFalse(row.model, "no model on the gateway row => nothing stamped")
		self.assertEqual(self._effects(rid)["usage"], "done", "usage still settles normally")

	def test_stale_token_counters_do_not_cost_the_attribution(self):
		# The gateway names the model whether or not its token counters have gone
		# fresh yet, but a stale row makes the usage effect RETRY (CDX-6), which
		# rolls its transaction back. This pins the recovery: the next cycle
		# attributes the reply rather than the audit trail being lost to a slow
		# counter.
		rid = "pmp_model_stale"
		_conv, amsg = self._finalizing_turn(rid, "sess-model-stale")
		stale = self._row_sess(
			"sess-model-stale",
			model="gemini-3.6-flash",
			modelProvider="gemini",
			totalTokensFresh=False,
			inputTokens=None,
			outputTokens=None,
		)
		# The freshness poll's own backoff is not under test; skip its sleeps.
		with self._gateway(stale), patch("jarvis.chat.usage.time.sleep", lambda *_a: None):
			finalize.run_finalize(rid, self._target)
		self.assertEqual(self._effects(rid)["usage"], "pending", "stale row leaves usage owed")
		self.assertFalse(self._msg(amsg).model, "the rolled-back cycle stamped nothing")
		fresh = self._row_sess("sess-model-stale", model="gemini-3.6-flash", modelProvider="gemini")
		with self._gateway(fresh):
			finalize.run_finalize(rid, self._target)
		row = self._msg(amsg)
		self.assertEqual(row.model, "gemini-3.6-flash", "the retry cycle attributes the reply")
		self.assertEqual(row.provider, "gemini")

	def test_only_the_assistant_row_is_stamped(self):
		# The field is meaningless on a user or tool row, and a mislinked turn must
		# not be able to write one: the UPDATE carries role='assistant' in its WHERE
		# clause rather than trusting turn.assistant_message to point at a reply.
		rid = "pmp_model_role"
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="hi")
		frappe.db.set_value(CONV, conv, "session_key", "sess-model-role")
		# assistant_message deliberately points at the USER row.
		self._mk_turn(conv, rid, seed, "finalizing", version=5, assistant_message=seed)
		ts.insert_required_effects(rid, ("usage",))
		frappe.db.commit()
		sess = self._row_sess("sess-model-role", model="glm-4.7", modelProvider="openai_compat")
		with self._gateway(sess):
			finalize.run_finalize(rid, self._target)
		row = self._msg(seed)
		self.assertEqual(row.role, "user")
		self.assertFalse(row.model, "a non-assistant row is never attributed")

	def test_get_conversation_hands_the_attribution_to_the_spa(self):
		# The chip cannot render off a field the transcript endpoint does not
		# return; that omission would be invisible server-side.
		from jarvis.chat import api as chat_api

		conv = self._mk_conv()
		amsg = self._mk_msg(conv, role="assistant", content="ans", streaming=0)
		frappe.db.set_value(MSG, amsg, {"model": "glm-4.7", "provider": "openai_compat"})
		frappe.db.commit()
		out = chat_api.get_conversation(conv)
		row = next(m for m in out["messages"] if m["name"] == amsg)
		self.assertEqual(row["model"], "glm-4.7")
		self.assertEqual(row["provider"], "openai_compat")


# --------------------------------------------------------------------------- #
# 7d. the empty-reply re-send (empty_reply_recovery), switched on
# --------------------------------------------------------------------------- #

_SETTLED = ("errored", "finalizing", "done", "cancelled")
# B1's empty_reply line, which settlement writes whatever the switch.
_B1_LINE = "empty_reply run_id=%s conversation=%s variant=%s last_total_tokens=%s context_pct=%s"
_REATTACH_FIELDS = [
	"run_id",
	"state",
	"version",
	"conversation",
	"assistant_message",
	"last_event_seq",
	"gateway_run_id",
]


class _EmptyReplyCase(ResendOn, _PipelineCase):
	"""The re-send switched on; every latency line in ``self.lines``."""

	OUTCOME = "empty_reply outcome=%s code=%s run_id=%s conversation=%s target=%s"

	def _decisions(self):
		return [a[1:3] for a in self.lines if a and str(a[0]).startswith("empty_reply decision=")]

	def _empty_reply_lines(self):
		"""B1's line: (run_id, conversation, variant)."""
		return [a[1:4] for a in self.lines if a and str(a[0]).startswith("empty_reply run_id=")]

	def _outcomes(self):
		return self.lines_of(self.OUTCOME)

	def _human_msg(self, conv, content="hi"):
		return self._mk_msg(conv, content=content, server=True, origin="human")

	@staticmethod
	def _stored(rid, resent=empty_reply_recovery.REASON):
		"""The dispatch payload of a fresh turn (``resent`` None), of a turn with the marker
		alone (``MARKER_ONLY``) or of a turn sent again for an empty reply."""
		stored = {"session_key": f"sess-{rid}", "message": "hi"}
		if resent:
			stored["redispatch"] = 1
		if resent == empty_reply_recovery.REASON:
			stored["redispatch_reason"] = resent
		return json.dumps(stored)

	def _resent_turn(self, rid, state, *, resent=empty_reply_recovery.REASON, **extra):
		"""A chat (with a session key) of a person's message and one turn in ``state``;
		returns (conversation, reply placeholder)."""
		conv = self._mk_conv()
		frappe.db.set_value(CONV, conv, "session_key", f"sess-{rid}", update_modified=False)
		seed = self._human_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="", streaming=1)
		self._mk_turn(
			conv,
			rid,
			seed,
			state,
			assistant_message=amsg,
			dispatch_payload=self._stored(rid, resent),
			**extra,
		)
		return conv, amsg

	def _ready(self, rid, resent=empty_reply_recovery.REASON, state="ready"):
		return self._resent_turn(rid, state, resent=resent, version=6, pump_epoch=7, reserved=1)

	def _streaming(self, rid, *, resent=None, **extra):
		"""A streaming first attempt and its lane; returns (ctx, rs)."""
		ctx = self._make_ctx(self._deps(), with_mux=False)
		conv, amsg = self._resent_turn(
			rid,
			"streaming",
			resent=resent,
			version=5,
			pump_epoch=ctx.epoch,
			reserved=1,
			dispatching_at=frappe.utils.now(),
			**extra,
		)
		rs = pump._RunState(
			run_id=rid,
			conversation=conv,
			owner=TEST_USER,
			assistant_message=amsg,
			session_key=f"sess-{rid}",
			version=5,
		)
		ctx.runs[rid] = rs
		return ctx, rs

	@staticmethod
	def _terminal(ctx, rs, error=EMPTY_REPLY):
		pump._make_handler(ctx, rs).on_terminal("relay:error", {"state": "error", "error": error, "text": ""})

	@staticmethod
	def _record_sends(double, on_send=None) -> list:
		"""The idempotency key of every chat.send the double gets, in order. ``on_send(n)``
		runs on the pump thread before the n-th send plays."""
		keys: list = []
		play = double._handle_chat_send

		def record(req_id, params):
			keys.append(params.get("idempotencyKey"))
			if on_send is not None:
				on_send(len(keys))
			return play(req_id, params)

		double._handle_chat_send = record
		return keys


class TestEmptyReplyRedispatch(_EmptyReplyCase):
	"""The agent runtime's plain empty reply, before anything ran, is sent again once under
	a fresh gateway key on the same Turn row and placeholder. Real mux + gateway double +
	settlement, so the assertions are on what the customer's browser reads back."""

	def _drive(self, rid, transcript, *, retry_transcript="success", on_send=None):
		conv = self._mk_conv()
		seed = self._human_msg(conv, "Reply with exactly one word: PONG")
		self._mk_turn(conv, rid, seed, "queued", version=0, reserved=0)
		double = self._double()
		double.arm(pump.resent_gateway_key(rid), retry_transcript)
		keys = self._record_sends(double, on_send and (lambda n: on_send(conv, rid, n)))
		deps = self._deps(double=double, prepare=self._prepare_stub(conv, double, transcript))
		deps.apply_tool = pump.PumpDeps().apply_tool
		self._ctx = self._make_ctx(deps)
		self._pubs.clear()
		self._pump_until(self._ctx, lambda: self._state(rid) in _SETTLED)
		return conv, keys

	def _run_errors(self):
		return [p for p in self._pubs if p.get("kind") == "run:error"]

	def _receipt(self, name):
		"""A receipt row the bench writes during the first attempt, after the placeholder."""

		def on_send(conv, rid, n):
			if n == 1:
				self._mk_msg(conv, "tool", "", server=True, tool_name=name, tool_status="completed")

		return on_send

	def test_resends_once_and_answers_without_an_error(self):
		rid = "pmp_er_ok"
		conv, keys = self._drive(rid, "empty-reply")
		self.assertEqual(keys, [rid, f"{rid}-r1"], "one re-send, under a fresh idempotency key")
		self.assertIn(self._state(rid), ("finalizing", "done"), "the re-sent turn answers")
		self.assertEqual(self._val(rid, "terminal_kind"), "relay:final")
		stored = json.loads(self._val(rid, "dispatch_payload"))
		self.assertEqual(
			(stored["redispatch"], stored["redispatch_reason"]), (1, empty_reply_recovery.REASON)
		)
		amsg = self._val(rid, "assistant_message")
		self.assertFalse((frappe.db.get_value(MSG, amsg, "error") or "").strip(), "no error on the reply")
		self.assertEqual(self._run_errors(), [], "the empty reply never reaches the browser")
		starts = [p for p in self._pubs if p.get("kind") == "run:start"]
		self.assertEqual({p.get("message_id") for p in starts}, {amsg}, "same placeholder both times")
		self.assertEqual(self._decisions(), [("resent", "plain")])
		self.assertEqual(self._empty_reply_lines(), [(rid, conv, "plain")], "the first attempt is counted")

	def test_a_second_empty_reply_settles_with_the_empty_reply_error(self):
		rid = "pmp_er_twice"
		conv, keys = self._drive(rid, "empty-reply", retry_transcript="empty-reply")
		self.assertEqual(keys, [rid, f"{rid}-r1"], "bounded: exactly one re-send")
		self.assertEqual(self._state(rid), "errored")
		self.assertEqual([e["code"] for e in self._run_errors()], ["empty-reply"])
		self.assertEqual(int(self._val(rid, "reserved")), 0, "slot released")
		self.assertEqual(self._decisions(), [("resent", "plain"), ("skip", "used")])
		self.assertEqual(self._empty_reply_lines(), [(rid, conv, "plain")] * 2, "one line per empty reply")

	def test_another_empty_reply_on_the_second_attempt_settles_with_it(self):
		for variant in ("tools", "bare", "other"):
			with self.subTest(variant=variant):
				self.lines.clear()
				rid = f"pmp_er_2nd_{variant}"
				_conv, keys = self._drive(rid, "empty-reply", retry_transcript=f"empty-reply-{variant}")
				self.assertEqual(keys, [rid, f"{rid}-r1"], "never a third attempt")
				self.assertEqual(self._state(rid), "errored")
				text = transcripts.get(f"empty-reply-{variant}")["terminal"]["errorMessage"]
				codes = [e["code"] for e in self._run_errors() if e["run_id"] == rid]
				self.assertEqual(codes, [classify_error_text(text)])
				self.assertEqual(self._decisions(), [("resent", "plain"), ("skip", "variant")])

	def test_the_tools_variant_is_never_sent_again(self):
		rid = "pmp_er_tools"
		_conv, keys = self._drive(rid, "empty-reply-tools")
		self.assertEqual(keys, [rid])
		self.assertEqual([e["code"] for e in self._run_errors()], ["empty-reply-tools"])
		self.assertEqual(self._decisions(), [("skip", "variant")])

	def test_a_relayed_tool_event_refuses_the_resend(self):
		rid = "pmp_er_toolev"
		with patch.object(frappe, "log_error"):
			_conv, keys = self._drive(rid, "empty-reply-after-tool-event")
		self.assertEqual(keys, [rid], "last_event_seq moved: the CAS refuses")
		self.assertGreater(int(self._val(rid, "last_event_seq") or 0), 0)
		self.assertEqual(self._state(rid), "errored")
		self.assertEqual(self._decisions(), [("skip", "cas_lost")])

	def test_the_memory_hook_recall_does_not_block(self):
		_conv, keys = self._drive("pmp_er_recall", "empty-reply", on_send=self._receipt("recall"))
		self.assertEqual(len(keys), 2, "recall with no call id is the bench's memory hook")
		self.assertEqual(self._decisions(), [("resent", "plain")])

	def test_a_model_tool_receipt_blocks(self):
		rid = "pmp_er_getlist"
		_conv, keys = self._drive(rid, "empty-reply", on_send=self._receipt("get_list"))
		self.assertEqual(keys, [rid])
		self.assertEqual(self._state(rid), "errored")
		self.assertEqual(self._decisions(), [("skip", "tool:get_list")])

	def test_off_by_default_and_when_switched_off_with_no_line(self):
		for value, rid in ((None, "pmp_er_absent"), (0, "pmp_er_off")):
			with self.subTest(switch=value):
				self.lines.clear()
				frappe.local.conf.pop(empty_reply_recovery.SWITCH, None)
				if value is not None:
					frappe.local.conf[empty_reply_recovery.SWITCH] = value
				conv, keys = self._drive(rid, "empty-reply")
				self.assertEqual(keys, [rid], "today's behaviour: one attempt, then the error card")
				self.assertEqual(
					[e["code"] for e in self._run_errors() if e["run_id"] == rid], ["empty-reply"]
				)
				b2 = [a for a in self.lines if str(a[0]).startswith("empty_reply ") and a[0] != _B1_LINE]
				self.assertEqual(b2, [], "no line of the re-send")
				self.assertEqual(self._empty_reply_lines(), [(rid, conv, "plain")], "B1's line, as before")

	def test_a_turn_resent_for_a_refused_session_is_not_sent_again(self):
		rid = "pmp_er_shared"
		_conv, keys = self._drive(rid, "stale-cli-session", retry_transcript="empty-reply")
		self.assertEqual(keys, [rid, f"{rid}-r1"], "one re-send per turn, whatever the cause")
		self.assertEqual(self._state(rid), "errored")
		self.assertNotIn("redispatch_reason", json.loads(self._val(rid, "dispatch_payload")))
		self.assertEqual(self._decisions(), [("skip", "used")])

	def test_an_open_breaker_keeps_todays_behaviour(self):
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="earlier")
		for n in range(empty_reply_recovery.BREAKER_FAILURES):
			self._mk_turn(
				conv,
				f"pmp_er_brk{n}",
				seed,
				"errored",
				error=EMPTY_REPLY,
				finalizing_at=frappe.utils.now(),
				dispatch_payload=self._stored(f"pmp_er_brk{n}"),
			)
		rid = "pmp_er_next"
		with patch.object(frappe, "log_error"):
			_conv, keys = self._drive(rid, "empty-reply")
		self.assertEqual(keys, [rid], "the breaker is open: no re-send")
		self.assertEqual(self._state(rid), "errored")
		self.assertEqual(self._decisions(), [("skip", "breaker")])

	def test_a_retry_after_a_failed_resend_is_sent_once(self):
		rid = "pmp_er_retry"
		_conv, keys = self._drive(rid, "empty-reply", retry_transcript="empty-reply")
		self.assertEqual(self._state(rid), "errored", "premise: the re-send failed too")
		with (
			self._pump_on(),
			patch.object(admission, "relay_target_id", lambda conversation=None: self._target),
			patch("jarvis.account._admin_chat_gate", return_value={"ready": True, "reason": None}),
			patch("jarvis.chat.api.validate_can_send", return_value=(True, None)),
		):
			res = chat_api.retry_message(self._val(rid, "assistant_message"))
		self.assertTrue(res["ok"], res)
		retry = res["run_id"]
		self._pump_until(self._ctx, lambda: self._state(retry) in _SETTLED)
		self.assertEqual(keys, [rid, f"{rid}-r1", retry], "the user's retry goes out once")
		self.assertEqual(self._state(retry), "errored")
		self.assertEqual(self._decisions(), [("resent", "plain"), ("skip", "used"), ("skip", "retried")])


class TestEmptyReplyTerminalFallback(_EmptyReplyCase):
	"""``on_terminal`` with a plain empty reply on a streaming row: every refusal and every
	failure settles the turn errored, exactly as before."""

	def test_the_requeue_commits_first_then_the_lines_then_the_snapshot_ends(self):
		ctx, rs = self._streaming("pmp_erf_ok")
		order: list = []
		real_commit = frappe.db.commit
		with (
			patch.object(frappe.db, "commit", side_effect=lambda: (order.append("commit"), real_commit())),
			patch.object(empty_reply_recovery, "log_decision", side_effect=lambda *a, **k: order.append(a)),
			patch("jarvis.chat.turn_handler._note_empty_reply", side_effect=lambda *a: order.append(a)),
			patch.object(txn, "fresh_snapshot", side_effect=lambda **k: order.append("snapshot")),
		):
			self._terminal(ctx, rs)
		self.assertEqual(self._state(rs.run_id), "ready")
		self.assertEqual(int(self._val(rs.run_id, "last_event_seq") or 0), 0, "last_event_seq is unchanged")
		self.assertNotIn(rs.run_id, ctx.runs, "the lane is retired; the next dispatch builds a new one")
		line = (rs.run_id, rs.conversation, EMPTY_REPLY, "empty-reply")
		self.assertEqual(order[-4:], ["commit", ("resent", "plain"), line, "snapshot"])
		stored = json.loads(self._val(rs.run_id, "dispatch_payload"))
		self.assertEqual(
			(stored["redispatch"], stored["redispatch_reason"]), (1, empty_reply_recovery.REASON)
		)

	def test_a_failing_first_attempt_line_still_resends(self):
		ctx, rs = self._streaming("pmp_erf_b1fail")
		with patch("jarvis.chat.turn_handler._note_empty_reply", side_effect=RuntimeError("log down")):
			self._terminal(ctx, rs)
		self.assertEqual(self._state(rs.run_id), "ready")
		self.assertEqual(self._decisions(), [("resent", "plain")])

	def test_a_failing_snapshot_end_after_the_line_still_resends(self):
		ctx, rs = self._streaming("pmp_erf_snap")
		noted: list = []
		real = txn.fresh_snapshot

		def snapshot(**kw):
			if noted:
				raise RuntimeError("connection lost")
			return real(**kw)

		with (
			patch("jarvis.chat.turn_handler._note_empty_reply", side_effect=lambda *a: noted.append(a)),
			patch.object(txn, "fresh_snapshot", side_effect=snapshot),
		):
			self._terminal(ctx, rs)
		self.assertEqual(len(noted), 1)
		self.assertEqual(self._state(rs.run_id), "ready")
		self.assertNotIn(rs.run_id, ctx.runs)

	def test_the_second_attempt_gets_a_fresh_recovery_budget(self):
		ctx, rs = self._streaming(
			"pmp_erf_budget", recovery_started_at=frappe.utils.add_to_date(None, seconds=-500)
		)
		self._terminal(ctx, rs)
		self.assertEqual(self._state(rs.run_id), "ready")
		self.assertIsNone(self._val(rs.run_id, "recovery_started_at"))

	def test_a_resent_turn_whose_session_is_not_active_is_reattached(self):
		ctx, rs = self._streaming("pmp_erf_lane")
		self._terminal(ctx, rs)
		frappe.db.set_value(TURN, rs.run_id, "state", "streaming", update_modified=False)
		frappe.db.commit()
		row = frappe.db.get_value(TURN, rs.run_id, _REATTACH_FIELDS, as_dict=True)
		with (
			patch.object(pump, "_reattach_lane") as reattach,
			patch.object(pump, "_issue_recovery_tail") as tail,
		):
			pump._reattach_or_recover(ctx, row, set())
		reattach.assert_called_once()
		tail.assert_not_called()

	def test_a_reattached_turn_is_never_sent_again(self):
		ctx, rs = self._streaming("pmp_erf_hop")
		ctx.runs.clear()
		pump._reattach_lane(ctx, frappe.db.get_value(TURN, rs.run_id, _REATTACH_FIELDS, as_dict=True))
		again = ctx.runs[rs.run_id]
		self.assertTrue(again.stepped, "its earlier steps are unknown")
		self._terminal(ctx, again)
		self.assertEqual(self._state(rs.run_id), "errored")
		self.assertEqual(self._decisions(), [("skip", "steps")])

	def test_a_stopped_turn_is_not_sent_again(self):
		ctx, rs = self._streaming("pmp_erf_stop", cancel_requested=1)
		self._terminal(ctx, rs)
		self.assertEqual(self._state(rs.run_id), "errored")
		self.assertEqual(self._decisions(), [("skip", "cas_lost")])

	def test_a_turn_that_streamed_is_not_sent_again(self):
		ctx, rs = self._streaming("pmp_erf_seq", last_event_seq=3)
		self._terminal(ctx, rs)
		self.assertEqual(self._state(rs.run_id), "errored")
		self.assertEqual(self._decisions(), [("skip", "cas_lost")])

	def test_a_second_attempt_is_known_from_its_gateway_key(self):
		ctx, rs = self._streaming("pmp_erf_key")
		rs.send_key = pump.resent_gateway_key(rs.run_id)
		self._terminal(ctx, rs)
		self.assertEqual(self._state(rs.run_id), "errored")
		self.assertEqual(self._decisions(), [("skip", "used")])

	def test_a_turn_with_the_stored_marker_is_not_sent_a_third_time(self):
		ctx, rs = self._streaming("pmp_erf_used", resent=MARKER_ONLY)
		self._terminal(ctx, rs)
		self.assertEqual(self._state(rs.run_id), "errored")
		self.assertEqual(self._decisions(), [("skip", "used")])

	def test_a_turn_with_no_stored_payload_is_not_sent_again(self):
		ctx, rs = self._streaming("pmp_erf_payload")
		frappe.db.set_value(TURN, rs.run_id, "dispatch_payload", None, update_modified=False)
		frappe.db.commit()
		self._terminal(ctx, rs)
		self.assertEqual(self._state(rs.run_id), "errored")
		self.assertEqual(self._decisions(), [("skip", "no_payload")])

	def test_a_step_line_in_the_cache_skips(self):
		ctx, rs = self._streaming("pmp_erf_step_cache")
		pump._append_run_step_line(rs.run_id, "Looking up the invoices")
		self._terminal(ctx, rs)
		self.assertEqual(self._state(rs.run_id), "errored")
		self.assertEqual(self._decisions(), [("skip", "steps")])

	def test_a_step_offered_skips_when_its_cache_write_failed(self):
		ctx, rs = self._streaming("pmp_erf_step_flag")
		with patch.object(pump, "_append_run_step_line"):
			pump._make_handler(ctx, rs).on_step(1, "Looking up the invoices")
		self.assertEqual(pump._read_run_step_lines(rs.run_id), [], "premise: nothing cached")
		self._terminal(ctx, rs)
		self.assertEqual(self._state(rs.run_id), "errored")
		self.assertEqual(self._decisions(), [("skip", "steps")])

	def test_a_status_frame_alone_does_not_skip(self):
		ctx, rs = self._streaming("pmp_erf_status")
		pump._make_handler(ctx, rs).on_status(1, "compacting")
		self._terminal(ctx, rs)
		self.assertEqual(self._state(rs.run_id), "ready")
		self.assertEqual(self._decisions(), [("resent", "plain")])

	def test_a_failing_decision_settles_as_before(self):
		ctx, rs = self._streaming("pmp_erf_raise")
		with patch.object(empty_reply_recovery, "resend_decision", side_effect=RuntimeError("db hiccup")):
			self._terminal(ctx, rs)
		self.assertEqual(self._state(rs.run_id), "errored")
		self.assertEqual(self._decisions(), [("skip", "error")])

	def test_a_raise_between_the_requeue_and_its_commit_settles_as_before(self):
		ctx, rs = self._streaming("pmp_erf_half")
		real = ts.requeue_for_redispatch

		def requeue_then_fail(*args, **kwargs):
			self.assertTrue(real(*args, **kwargs))
			raise RuntimeError("connection lost before the commit")

		with patch.object(ts, "requeue_for_redispatch", side_effect=requeue_then_fail):
			self._terminal(ctx, rs)
		self.assertEqual(self._state(rs.run_id), "errored", "the half-done requeue was rolled back")
		self.assertIsNone(json.loads(self._val(rs.run_id, "dispatch_payload")).get("redispatch"))
		self.assertIn("run:error", self._pub_kinds())
		self.assertEqual(self._decisions(), [("skip", "error")])

	def test_a_lost_lease_is_not_turned_into_a_skip(self):
		ctx, rs = self._streaming("pmp_erf_lease")
		with patch.object(empty_reply_recovery, "resend_decision", side_effect=ts.LeaseLostExit(rs.run_id)):
			self._terminal(ctx, rs)
		self.assertEqual(ctx.lease_lost, rs.run_id)
		self.assertEqual(self._state(rs.run_id), "streaming", "a lost lease settles nothing")
		self.assertEqual(self._decisions(), [])


class TestRefusedSessionResendUnchanged(_EmptyReplyCase):
	"""The refused-session re-send shares ``_resend_once`` and behaves as before: the marker
	alone, the recovery budget and the step lines kept, its own telemetry line."""

	def test_the_refused_session_resend_writes_what_it_wrote_before(self):
		ctx, rs = self._streaming(
			"pmp_rs_same", recovery_started_at=frappe.utils.add_to_date(None, seconds=-500)
		)
		rid = rs.run_id
		pump._append_run_step_line(rid, "Checking the model")
		self._terminal(ctx, rs, "Managed CLI live session is no longer reusable. | cli_live_session_changed")
		self.assertEqual(self._state(rid), "ready")
		self.assertEqual(
			json.loads(self._val(rid, "dispatch_payload")),
			{"session_key": f"sess-{rid}", "message": "hi", "redispatch": 1},
		)
		self.assertIsNotNone(self._val(rid, "recovery_started_at"), "the budget is kept, as before")
		self.assertEqual([line["text"] for line in pump._read_run_step_lines(rid)], ["Checking the model"])
		self.assertIn(("pump %s %s", "redispatch_refused_session", f"run_id={rid}"), self.lines)
		self.assertEqual(self._decisions(), [], "no empty-reply decision")


class TestStopAResentTurn(_EmptyReplyCase):
	"""Stop on a turn the empty-reply re-send put back to ``ready``: cancelled there, never
	sent, and the reply stops spinning in every tab. Every other turn, and every turn while
	the re-send is off, is handled as before."""

	@contextmanager
	def _no_wake(self):
		woken: list = []
		with (
			patch.object(pump, "ensure_pump", lambda target: woken.append(target)),
			patch.object(pump, "lpush_wake", lambda target, run_id: woken.append(run_id)),
		):
			yield woken

	@staticmethod
	def _once(real, before):
		"""``real`` with ``before()`` run ahead of its FIRST call only (a replay or the
		re-read passes straight through, so a regression fails fast, not on a lock wait)."""
		fired: list = []

		def wrapper(*args):
			if not fired:
				fired.append(1)
				before(*args)
			return real(*args)

		return wrapper

	@staticmethod
	def _commit_elsewhere(sql, params):
		with other_connection() as other:
			other.sql("SET SESSION innodb_lock_wait_timeout=3")
			other.sql(sql, params)
			other.commit()

	def test_stop_cancels_a_resent_ready_turn_and_ends_the_spinner(self):
		rid = "pmp_stop_ready"
		conv, amsg = self._ready(rid)
		with (
			self._no_wake() as woken,
			patch("jarvis.chat.llm_switch.apply_if_active") as switch,
		):
			self.assertTrue(pump.request_cancel_conversation(conv))
		switch.assert_called_once_with(source="pump.request_cancel_conversation")
		row = frappe.db.get_value(TURN, rid, ["state", "reserved", "cancel_requested"], as_dict=True)
		self.assertEqual((row.state, int(row.reserved), int(row.cancel_requested)), ("cancelled", 0, 1))
		msg = frappe.db.get_value(MSG, amsg, ["streaming", "stopped"], as_dict=True)
		self.assertEqual((int(msg.streaming), int(msg.stopped)), (0, 1), "the reply shows as stopped")
		ends = [p for p in self._pubs if p.get("kind") == "run:end"]
		self.assertEqual(len(ends), 1, "other tabs end their spinner")
		self.assertEqual(
			(ends[0]["run_id"], ends[0]["message_id"], ends[0]["pump_epoch"], ends[0]["stopped"]),
			(rid, amsg, 7, True),
		)
		self.assertNotIn("event_seq", ends[0], "no seq: the client fence takes it")
		self.assertEqual(woken, [self._target, rid], "the freed credit wakes the pump")

	def test_any_other_ready_turn_is_left_to_the_pump(self):
		for resent in (None, MARKER_ONLY):
			with self.subTest(resent=resent):
				rid = f"pmp_stop_left_{resent or 'fresh'}"
				conv, amsg = self._ready(rid, resent)
				self._pubs.clear()
				with self._no_wake() as woken:
					self.assertFalse(pump.request_cancel_conversation(conv))
				self.assertEqual(self._state(rid), "ready")
				self.assertEqual(int(frappe.db.get_value(MSG, amsg, "streaming")), 1)
				self.assertEqual((woken, self._pub_kinds()), ([], []))

	def test_with_the_resend_off_stop_is_as_before(self):
		rid = "pmp_stop_off"
		conv, _amsg = self._ready(rid)
		frappe.local.conf[empty_reply_recovery.SWITCH] = 0
		reads: list = []
		real = frappe.db.get_value
		with (
			self._no_wake(),
			patch.object(
				frappe.db, "get_value", side_effect=lambda *a, **k: (reads.append(a), real(*a, **k))[1]
			),
		):
			self.assertFalse(pump.request_cancel_conversation(conv, rid))
		self.assertEqual(self._state(rid), "ready")
		self.assertEqual(
			reads,
			[
				(
					TURN,
					{"conversation": conv, "state": ["in", ("dispatching", "streaming")]},
					["run_id", "version", "relay_target_id"],
				)
			],
		)

	def test_a_stop_for_another_run_is_left_alone(self):
		rid = "pmp_stop_other"
		conv, _amsg = self._ready(rid)
		with self._no_wake():
			self.assertFalse(pump.request_cancel_conversation(conv, "some-other-run"))
			self.assertEqual(self._state(rid), "ready")
			self.assertTrue(
				pump.request_cancel_conversation(conv, f"{rid}-r1"), "the gateway key names it too"
			)
		self.assertEqual(self._state(rid), "cancelled")

	def test_a_turn_the_pump_sends_meanwhile_is_flagged_instead(self):
		"""``ready`` at the read, ``dispatching`` at the cancel: Stop reads again and flags
		it for the cancel sweep, with or without the engine's snapshot check."""
		sent = "UPDATE `tabJarvis Chat Turn` SET state='dispatching', version=version+1 WHERE name=%s"
		for label, isolation in (("off", snapshot_isolation_off), ("on", snapshot_isolation_on)):
			with self.subTest(snapshot_isolation=label):
				rid = f"pmp_stop_race_{label}"
				conv, amsg = self._ready(rid)
				self._pubs.clear()
				wrapper = self._once(
					ts.cancel_preparing_or_ready,
					lambda run_id, version: self._commit_elsewhere(sent, (run_id,)),
				)
				with (
					self._no_wake(),
					isolation(),
					patch.object(ts, "cancel_preparing_or_ready", side_effect=wrapper),
				):
					self.assertTrue(pump.request_cancel_conversation(conv))
				row = frappe.db.get_value(TURN, rid, ["state", "cancel_requested"], as_dict=True)
				self.assertEqual((row.state, int(row.cancel_requested)), ("dispatching", 1))
				self.assertEqual(int(frappe.db.get_value(MSG, amsg, "streaming")), 1, "the sweep ends it")
				self.assertNotIn("run:end", self._pub_kinds())

	def test_a_requeue_between_the_read_and_the_flag_is_cancelled(self):
		"""Stop reads the first attempt ``streaming``; the requeue commits before its flag:
		the lost CAS reads again and cancels the re-sent turn in ``ready``."""
		requeue = (
			"UPDATE `tabJarvis Chat Turn` SET state='ready', version=version+1, dispatch_payload=%s"
			" WHERE name=%s"
		)
		for label, isolation in (("off", snapshot_isolation_off), ("on", snapshot_isolation_on)):
			with self.subTest(snapshot_isolation=label):
				rid = f"pmp_stop_rq_{label}"
				conv, amsg = self._ready(rid, None, "streaming")
				stored = self._stored(rid)
				wrapper = self._once(
					ts.request_cancel,
					lambda run_id, version: self._commit_elsewhere(requeue, (stored, run_id)),
				)
				with self._no_wake(), isolation(), patch.object(ts, "request_cancel", side_effect=wrapper):
					self.assertTrue(pump.request_cancel_conversation(conv))
				self.assertEqual(self._state(rid), "cancelled", "Stop wins: the re-send never goes out")
				self.assertEqual(int(frappe.db.get_value(MSG, amsg, "stopped")), 1)

	def test_a_lost_cas_on_any_other_turn_is_not_tried_again(self):
		rid = "pmp_stop_lost"
		conv, _amsg = self._ready(rid, None, "streaming")
		calls: list = []
		bump = "UPDATE `tabJarvis Chat Turn` SET version=version+1 WHERE name=%s"
		wrapper = self._once(
			ts.request_cancel, lambda run_id, version: self._commit_elsewhere(bump, (run_id,))
		)
		with (
			self._no_wake(),
			snapshot_isolation_off(),
			patch.object(ts, "request_cancel", side_effect=lambda *a: (calls.append(a), wrapper(*a))[1]),
		):
			self.assertFalse(pump.request_cancel_conversation(conv), "as before: the lost CAS is the answer")
		self.assertEqual(len(calls), 1)

	def test_a_failing_wake_still_ends_the_spinner(self):
		rid = "pmp_stop_wakefail"
		conv, _amsg = self._ready(rid)
		with patch.object(pump, "ensure_pump", side_effect=RuntimeError("redis down")):
			self.assertRaises(RuntimeError, pump.request_cancel_conversation, conv)
		self.assertEqual(self._state(rid), "cancelled")
		self.assertIn("run:end", self._pub_kinds(), "the run:end went out before the wake")

	def test_stop_while_the_resend_waits_sends_nothing(self):
		rid = "pmp_stop_pipe"
		conv = self._mk_conv()
		seed = self._human_msg(conv, "Reply with exactly one word: PONG")
		self._mk_turn(conv, rid, seed, "queued", version=0, reserved=0)
		double = self._double()
		double.arm(pump.resent_gateway_key(rid), "success")
		keys = self._record_sends(double)
		ctx = self._make_ctx(
			self._deps(double=double, prepare=self._prepare_stub(conv, double, "empty-reply"))
		)

		def requeued():
			stored = json.loads(self._val(rid, "dispatch_payload") or "{}")
			return self._state(rid) == "ready" and stored.get("redispatch") == 1

		self._pump_until(ctx, requeued)
		self.assertTrue(requeued(), "the empty reply put the turn back to ready")
		with self._no_wake():
			self.assertTrue(pump.request_cancel_conversation(conv, rid))
		self._pump_until(ctx, lambda: False, max_slices=5)
		self.assertEqual(keys, [rid], "the re-send never goes out")
		self.assertEqual(self._state(rid), "cancelled")
		self.assertTrue(any(p.get("kind") == "run:end" and p.get("stopped") for p in self._pubs))

	def _row(self, rid):
		return frappe.db.get_value(
			TURN, rid, ["run_id", "relay_target_id", "assistant_message", "pump_epoch"], as_dict=True
		)

	def test_a_missing_owner_skips_only_the_publish(self):
		rid = "pmp_stop_noowner"
		self._ready(rid)
		with patch("jarvis.chat.llm_switch.apply_if_active") as switch:
			pump._finish_stop_before_dispatch("no-such-conversation", self._row(rid))
		switch.assert_called_once()
		self.assertNotIn("run:end", self._pub_kinds())

	def test_a_failing_owner_read_skips_only_the_publish(self):
		rid = "pmp_stop_ownerfail"
		conv, _amsg = self._ready(rid)
		row = self._row(rid)
		with (
			patch("jarvis.chat.llm_switch.apply_if_active") as switch,
			patch.object(frappe.db, "get_value", side_effect=RuntimeError("db hiccup")),
		):
			pump._finish_stop_before_dispatch(conv, row)
		switch.assert_called_once()
		self.assertNotIn("run:end", self._pub_kinds())

	@staticmethod
	def _placeholder_fails(exc):
		real = ts._run_cas

		def run_cas(sql, params):
			if f"`tab{MSG}`" in sql:
				raise exc
			return real(sql, params)

		return patch.object(ts, "_run_cas", side_effect=run_cas)

	def _cancel_row(self, rid):
		return frappe.db.get_value(TURN, rid, ["run_id", "version", "assistant_message"], as_dict=True)

	def test_a_failing_placeholder_update_is_logged_and_the_cancel_kept(self):
		rid = "pmp_stop_phfail"
		self._ready(rid)
		with (
			self._placeholder_fails(frappe.QueryTimeoutError("lock wait timeout")),
			patch.object(frappe, "log_error") as log,
		):
			self.assertTrue(pump._cancel_ready_turn(self._cancel_row(rid)))
		log.assert_called_once()
		self.assertEqual(self._state(rid), "cancelled")

	def test_a_write_conflict_on_the_placeholder_update_is_raised(self):
		rid = "pmp_stop_phconflict"
		self._ready(rid)
		with (
			self._placeholder_fails(frappe.QueryDeadlockError("1020 record has changed")),
			patch.object(frappe, "log_error") as log,
			self.assertRaises(frappe.QueryDeadlockError),
		):
			pump._cancel_ready_turn(self._cancel_row(rid))
		log.assert_not_called()


class TestStopRunOnAResentTurn(_EmptyReplyCase):
	"""``stop_run``, the endpoint: a turn of this chat the empty-reply re-send put back is
	stopped and the direct abort names its ``-r1`` run; any other turn as before."""

	def _stop(self, conv, rid):
		from jarvis.chat.turn_message_binding import clear_run_cancel

		sess = MagicMock()

		@contextmanager
		def checkout(_url):
			yield sess

		try:
			with (
				patch.object(pump, "pump_lifecycle_configured", return_value=True),
				patch.object(pump, "ensure_pump"),
				patch.object(pump, "lpush_wake"),
				patch("jarvis.chat.agent_session_pool.checkout", checkout),
			):
				out = chat_api.stop_run(conv, rid)
		finally:
			clear_run_cancel(conv)
		self.assertTrue(out["ok"])
		return sess

	def test_a_resent_ready_turn_is_cancelled_and_its_r1_run_aborted(self):
		rid = "pmp_sr_resent"
		conv, _amsg = self._ready(rid)
		sess = self._stop(conv, rid)
		self.assertEqual(self._state(rid), "cancelled")
		sess.chat_abort.assert_called_once_with(f"sess-{rid}", f"{rid}-r1")

	def test_a_resent_streaming_turn_is_flagged_and_its_r1_run_aborted(self):
		rid = "pmp_sr_streaming"
		conv, _amsg = self._ready(rid, state="streaming")
		sess = self._stop(conv, rid)
		self.assertEqual(int(self._val(rid, "cancel_requested")), 1)
		sess.chat_abort.assert_called_once_with(f"sess-{rid}", f"{rid}-r1")

	def test_any_other_turn_is_left_and_aborted_by_its_run_id_as_before(self):
		for resent in (None, MARKER_ONLY):
			with self.subTest(resent=resent):
				rid = f"pmp_sr_{resent or 'fresh'}"
				conv, _amsg = self._ready(rid, resent)
				sess = self._stop(conv, rid)
				self.assertEqual(self._state(rid), "ready", "today's behaviour: the pump still sends it")
				sess.chat_abort.assert_called_once_with(f"sess-{rid}", rid)

	def test_with_the_resend_off_a_resent_turn_is_as_before(self):
		rid = "pmp_sr_off"
		conv, _amsg = self._ready(rid)
		frappe.local.conf[empty_reply_recovery.SWITCH] = 0
		sess = self._stop(conv, rid)
		self.assertEqual(self._state(rid), "ready")
		sess.chat_abort.assert_called_once_with(f"sess-{rid}", rid)

	def test_a_stop_for_another_run_leaves_it(self):
		rid = "pmp_sr_other"
		conv, _amsg = self._ready(rid)
		self._stop(conv, "some-other-run")
		self.assertEqual(self._state(rid), "ready")

	def test_a_resent_run_of_another_chat_is_aborted_by_its_raw_id(self):
		conv_a, _amsg = self._ready("pmp_sr_a", None, "done")
		conv_b, _amsg = self._ready("pmp_sr_b")
		sess = self._stop(conv_a, "pmp_sr_b")
		sess.chat_abort.assert_called_once_with("sess-pmp_sr_a", "pmp_sr_b")
		self.assertEqual(self._state("pmp_sr_b"), "ready", f"{conv_b} is not touched")

	def test_a_failing_resent_read_aborts_by_the_raw_id(self):
		rid = "pmp_sr_readfail"
		conv, _amsg = self._ready(rid, state="streaming")
		with patch.object(empty_reply_recovery, "resent_turn", side_effect=RuntimeError("db hiccup")):
			sess = self._stop(conv, rid)
		sess.chat_abort.assert_called_once_with(f"sess-{rid}", rid)

	def test_a_late_stop_leaves_the_next_running_turn_alone(self):
		# #448: a Stop for run A that arrives after A ended must not flag or abort turn B,
		# the continuation now streaming in the same chat.
		from jarvis.chat.turn_message_binding import clear_run_cancel

		conv, _amsg = self._ready("pmp_448_a", None, "done")
		seed = self._human_msg(conv, "and the next one")
		amsg = self._mk_msg(conv, role="assistant", content="", streaming=1)
		self._mk_turn(conv, "pmp_448_b", seed, "streaming", assistant_message=amsg, version=6, pump_epoch=7)
		sess = MagicMock()

		@contextmanager
		def checkout(_url):
			yield sess

		try:
			with (
				patch.object(pump, "pump_lifecycle_configured", return_value=True),
				patch.object(pump, "ensure_pump"),
				patch.object(pump, "lpush_wake"),
				patch("jarvis.chat.agent_session_pool.checkout", checkout),
			):
				out = chat_api.stop_run(conv, "pmp_448_a")
		finally:
			clear_run_cancel(conv)
		self.assertFalse(out["ok"])
		self.assertEqual(int(self._val("pmp_448_b", "cancel_requested")), 0)
		sess.chat_abort.assert_not_called()


class TestEmptyReplyOutcome(_EmptyReplyCase):
	"""When a turn sent again for an empty reply settles, finalize writes its outcome with
	the code the user saw; ``pump turn_finalized`` names the re-send."""

	def _settled(self, rid, state, *, resent=empty_reply_recovery.REASON, error=None):
		conv, _amsg = self._resent_turn(
			rid, state, resent=resent, version=9, error=error, finalizing_at=frappe.utils.now()
		)
		ts.insert_required_effects(rid, ("telemetry_flush",))
		frappe.db.commit()
		with self._mock_enrichment():
			finalize.run_finalize(rid, self._target)
		return conv

	def _finalized(self):
		return [a[1:] for a in self.lines if a and str(a[0]).startswith("pump turn_finalized")]

	def test_each_outcome_is_logged_with_its_code(self):
		t = self._target
		conv_ok = self._settled("pmp_ero_ok", "finalizing")
		conv_stop = self._settled("pmp_ero_stop", "cancelled")
		conv_fail = self._settled("pmp_ero_fail", "errored", error=EMPTY_REPLY)
		conv_other = self._settled("pmp_ero_other", "errored", error="429 rate_limit_error")
		self.assertEqual(
			self._outcomes(),
			[
				("ok", "", "pmp_ero_ok", conv_ok, t),
				("stopped", "", "pmp_ero_stop", conv_stop, t),
				("failed", "empty-reply", "pmp_ero_fail", conv_fail, t),
				("failed", "rate-limit", "pmp_ero_other", conv_other, t),
			],
		)
		reason = empty_reply_recovery.REASON
		self.assertEqual(
			self._finalized(),
			[
				("pmp_ero_ok", 0, reason),
				("pmp_ero_stop", 1, reason),
				("pmp_ero_fail", 1, reason),
				("pmp_ero_other", 1, reason),
			],
		)

	def test_a_turn_not_sent_again_for_an_empty_reply_keeps_b1s_line(self):
		self._settled("pmp_ero_none", "errored", resent=None, error=EMPTY_REPLY)
		self._settled("pmp_ero_cli", "errored", resent=MARKER_ONLY, error=EMPTY_REPLY)
		self.assertEqual(self._outcomes(), [])
		self.assertEqual(
			[a for a in self.lines if str(a[0]).startswith("pump turn_finalized")],
			[
				("pump turn_finalized run_id=%s errored=%d", "pmp_ero_none", 1),
				("pump turn_finalized run_id=%s errored=%d", "pmp_ero_cli", 1),
			],
			"the line B1 writes, with no reason",
		)

	def test_a_failing_outcome_line_still_finalizes(self):
		with patch.object(empty_reply_recovery, "note_outcome", side_effect=RuntimeError("log down")):
			self._settled("pmp_ero_raise", "errored", error=EMPTY_REPLY)
		self.assertEqual(self._finalized(), [("pmp_ero_raise", 1, empty_reply_recovery.REASON)])
		status = frappe.db.get_value(
			"Jarvis Turn Effect", {"turn": "pmp_ero_raise", "effect_name": "telemetry_flush"}, "status"
		)
		self.assertEqual(status, "done")

	def test_a_replayed_finalize_does_not_count_twice(self):
		replays = empty_reply_recovery.BREAKER_FAILURES - 1
		for n in range(replays):
			rid = f"pmp_ero_rep{n}"
			self._settled(rid, "errored", error=EMPTY_REPLY)
			frappe.db.set_value(
				"Jarvis Turn Effect", {"turn": rid, "effect_name": "telemetry_flush"}, "status", "pending"
			)
			frappe.db.commit()
			with self._mock_enrichment():
				finalize.run_finalize(rid, self._target)
		self.assertEqual(len(self._outcomes()), 2 * replays, "the line can repeat")
		ctx, rs = self._streaming("pmp_ero_next")
		self._terminal(ctx, rs)
		self.assertEqual(self._decisions(), [("resent", "plain")], "the breaker counts the rows")


# --------------------------------------------------------------------------- #
# jarvis-admin-v2#753: pre-send gateway-session self-repair (pump call site)
# --------------------------------------------------------------------------- #


def _repair_refusal(method="sessions.patch") -> AgentUnreachableError:
	return AgentUnreachableError(
		f"{method} rejected: INVALID_REQUEST: nope", code="INVALID_REQUEST", rejected_method=method
	)


_UNSET = object()


class TestPrepareSessionRepair(_PipelineCase):
	KEY = "agent:main:dashboard:repair-key"

	def setUp(self):
		super().setUp()
		self.info_lines: list[str] = []
		self.logger = MagicMock()
		self.logger.info.side_effect = lambda *a, **k: self.info_lines.append(a[0] % a[1:] if a[1:] else a[0])
		p = patch("jarvis.chat.latency.get_logger", return_value=self.logger)
		p.start()
		self.addCleanup(p.stop)
		self._conf_prev = frappe.local.conf.get("jarvis_session_repair_enabled", "<absent>")
		frappe.local.conf.pop("jarvis_session_repair_enabled", None)
		self.addCleanup(self._restore_conf)
		frappe.db.delete("Error Log", {"method": ["like", "jarvis.chat.session_repair.%"]})
		frappe.db.commit()

	def _restore_conf(self):
		if self._conf_prev == "<absent>":
			frappe.local.conf.pop("jarvis_session_repair_enabled", None)
		else:
			frappe.local.conf["jarvis_session_repair_enabled"] = self._conf_prev
		frappe.db.delete("Error Log", {"method": ["like", "jarvis.chat.session_repair.%"]})
		frappe.db.commit()

	def _repair_lines(self):
		return [ln for ln in self.info_lines if ln.startswith("session_repair ")]

	def _rows(self, title="probe_failed"):
		return frappe.db.count("Error Log", {"method": f"jarvis.chat.session_repair.{title}"})

	def _prepare(
		self,
		*,
		key=_UNSET,
		describe=_UNSET,
		restore_error=None,
		message="hello",
		row_device=None,
	):
		conv = self._mk_conv()
		# Conversation.session_key is unique, so every call gets its own key.
		self.key = f"{self.KEY}-{frappe.generate_hash(length=6)}" if key is _UNSET else key
		if self.key:
			frappe.db.set_value(CONV, conv, "session_key", self.key, update_modified=False)
			if row_device is not None:
				# The Chat Session row, stamped with the pairing the key was minted under.
				frappe.get_doc(
					{
						"doctype": SESSION,
						"session_key": self.key,
						"user": TEST_USER,
						"chat_device_id": row_device,
					}
				).insert(ignore_permissions=True)
			frappe.db.commit()
		seed = self._mk_msg(conv, content=message)
		rid = "pmp_rep_" + frappe.generate_hash(length=6)
		self._mk_turn(conv, rid, seed, "queued", version=1, reserved=1)
		fake = _FakeSess()
		if describe is not _UNSET:
			fake.describe_result = describe
		fake.restore_error = restore_error
		with (
			self._gateway(fake),
			self._pump_on(),
			patch.object(turn_handler, "_session_model_patch", return_value=(True, "p/m")),
		):
			res = prepare.run_prepare(rid, self._target)
		return conv, rid, fake, res

	def _payload(self, rid):
		return json.loads(self._val(rid, "dispatch_payload"))

	def _names(self, fake):
		return [c[0] for c in fake.calls]

	def test_healthy_session_is_probed_once_and_logs_nothing(self):
		conv, rid, fake, res = self._prepare()
		self.assertTrue(res.get("ready"))
		self.assertEqual(self._names(fake), ["describe", "patch"])
		self.assertEqual(self._rows("probe_failed"), 0)
		self.assertEqual(self._rows("refused"), 0)
		payload = self._payload(rid)
		self.assertEqual(payload["session_key"], self.key)
		self.assertTrue(payload["message"].endswith("hello"))

	def test_archived_session_is_restored_before_the_model_patch(self):
		row = {"sessionId": "sid-9", "archived": True, "archivedAt": 1700000000000}
		conv, rid, fake, res = self._prepare(describe=row)
		self.assertTrue(res.get("ready"))
		self.assertEqual(self._names(fake), ["describe", "restore", "patch"])
		self.assertEqual(fake.calls[1], ("restore", self.key, "sid-9"))
		self.assertEqual(self._payload(rid)["session_key"], self.key)
		self.assertEqual(frappe.db.get_value(CONV, conv, "session_key"), self.key)
		self.assertEqual(fake.created, 0)
		# A restore keeps the transcript: the message goes out untouched.
		self.assertTrue(self._payload(rid)["message"].endswith("\n\nhello"))
		self.assertEqual(self._rows("probe_failed"), 0)

	def test_tombstoned_session_makes_no_mutating_call_and_proceeds(self):
		# Tombstone alone, and tombstone + archived: UNREPAIRABLE. No restore, no waking,
		# no Error Log row; the send goes ahead and fails into the "session-ended" copy.
		for archived in (False, True):
			with self.subTest(archived=archived):
				row = {"sessionId": "sid-9", "archived": archived, "restartRecoveryStatus": "tombstoned"}
				self._pubs.clear()
				conv, rid, fake, res = self._prepare(describe=row, message="what next?")
				self.assertTrue(res.get("ready"))
				self.assertEqual(self._names(fake), ["describe", "patch"])
				payload = self._payload(rid)
				self.assertEqual(payload["session_key"], self.key)
				self.assertTrue(payload["message"].endswith("\n\nwhat next?"))
				self.assertEqual([p for p in self._pubs if p.get("status") == "waking"], [])
				for title in ("refused", "probe_refused", "probe_failed"):
					self.assertEqual(self._rows(title), 0)
				self.assertIn("outcome=unrepairable", self._repair_lines()[-1])

	def test_a_definitive_restore_refusal_still_readies_the_turn_and_writes_one_refused_row(self):
		row = {"sessionId": "sid-9", "archived": True}
		conv, rid, fake, res = self._prepare(describe=row, restore_error=_repair_refusal())
		self.assertTrue(res.get("ready"))
		self.assertEqual(self._names(fake), ["describe", "restore", "patch"])
		self.assertEqual(self._rows("refused"), 1)
		self.assertEqual(self._rows("probe_failed"), 0)
		self.assertEqual(self._payload(rid)["session_key"], self.key)
		self.assertNotIn(self.key, " ".join(self.info_lines))
		self.assertIn("outcome=refused", self._repair_lines()[-1])

	def test_a_collab_key_is_never_probed(self):
		conv, rid, fake, res = self._prepare(
			key=f"agent:main:dashboard:collab:{frappe.generate_hash(length=6)}"
		)
		self.assertTrue(res.get("ready"))
		self.assertEqual(self._names(fake), ["patch"])
		self.assertIn("outcome=skipped", self._repair_lines()[-1])

	def test_a_key_minted_this_turn_is_never_probed(self):
		conv, rid, fake, res = self._prepare(key="")
		self.assertTrue(res.get("ready"))
		self.assertEqual(fake.created, 1)
		self.assertNotIn("describe", self._names(fake))
		self.assertTrue(self._payload(rid)["message"].endswith("\n\nhello"))
		self.assertEqual(self._rows("probe_failed"), 0)

	def test_eagerly_minted_macro_key_with_no_gateway_row_proceeds_without_error_log(self):
		# The gateway creates the session on the first send, so a null row is not a fault.
		conv, rid, fake, res = self._prepare(describe=None)
		self.assertTrue(res.get("ready"))
		self.assertEqual(self._names(fake), ["describe", "patch"])
		self.assertEqual(self._rows("probe_failed"), 0)
		self.assertEqual(self._rows("refused"), 0)
		self.assertTrue(self._payload(rid)["message"].endswith("\n\nhello"))

	def test_a_temporary_restore_failure_is_todays_retryable_prepare_error(self):
		row = {"sessionId": "sid-9", "archived": True}
		err = AgentUnreachableError("sessions.patch timed out", code="ack-timeout")
		conv, rid, fake, res = self._prepare(describe=row, restore_error=err)
		self.assertEqual(res, {"ok": False, "reason": "unreachable"})
		self.assertEqual(self._state(rid), "errored")
		self.assertIsNone(self._val(rid, "dispatch_payload"))
		self.assertEqual(int(self._val(rid, "reserved")), 0, "credit released: the turn is not stuck")
		self.assertNotIn("patch", self._names(fake))
		run_error = next(p for p in self._pubs if p.get("kind") == "run:error")
		self.assertEqual(run_error.get("code"), "unreachable")
		self.assertIs(run_error.get("changed_data"), False)

	def test_a_temporary_probe_failure_changes_nothing(self):
		err = AgentUnreachableError("unavailable", code="UNAVAILABLE")
		conv, rid, fake, res = self._prepare(describe=err)
		self.assertTrue(res.get("ready"))
		self.assertEqual(self._names(fake), ["describe", "patch"])
		self.assertEqual(self._rows("probe_failed"), 0)

	def test_waking_is_published_before_the_first_mutating_call(self):
		row = {"sessionId": "sid-9", "archived": True}
		conv, rid, fake, res = self._prepare(describe=row)
		waking = [p for p in self._pubs if p.get("kind") == "run:status" and p.get("status") == "waking"]
		self.assertEqual(len(waking), 1)
		self.assertEqual(waking[0].get("run_id"), rid)
		self.assertEqual(waking[0].get("message_id"), self._val(rid, "assistant_message"))

	def test_a_healthy_session_publishes_no_waking(self):
		conv, rid, fake, res = self._prepare()
		self.assertEqual([p for p in self._pubs if p.get("status") == "waking"], [])

	def test_a_failing_waking_publish_never_breaks_the_repair(self):
		row = {"sessionId": "sid-9", "archived": True}
		with patch.object(ts, "publish_fenced", side_effect=RuntimeError("redis down")):
			conv, rid, fake, res = self._prepare(describe=row)
		self.assertTrue(res.get("ready"))
		self.assertIn("restore", self._names(fake))

	def test_the_session_repair_info_line_is_logged_with_the_pump_path_and_run_id(self):
		row = {"sessionId": "sid-9", "archived": True}
		conv, rid, fake, res = self._prepare(describe=row)
		lines = [ln for ln in self.info_lines if ln.startswith("session_repair ")]
		self.assertEqual(len(lines), 1)
		self.assertIn("outcome=restored", lines[0])
		self.assertIn("path=pump", lines[0])
		self.assertNotIn(self.key, lines[0])

	def _repair_device(self):
		"""The bench re-paired: its current chat_device_id differs from an older key's row."""
		original = frappe.db.get_single_value("Jarvis Settings", "chat_device_id")
		frappe.db.set_single_value("Jarvis Settings", "chat_device_id", "device-after-repair")
		frappe.db.commit()

		def _restore():
			frappe.db.set_single_value("Jarvis Settings", "chat_device_id", original)
			frappe.db.commit()

		self.addCleanup(_restore)

	def test_a_stale_device_key_is_minted_not_probed_and_waking_is_published_once(self):
		# jarvis #712 on the pump path: reusing a key minted under an older pairing would
		# 401 every tool call of this conversation forever (the call_tool guard).
		self._repair_device()
		conv, rid, fake, res = self._prepare(row_device="device-before-repair")
		self.assertTrue(res.get("ready"))
		self.assertEqual(self._names(fake), ["create", "patch"], "the dead key is never probed")
		new_key = frappe.db.get_value(CONV, conv, "session_key")
		self.assertNotEqual(new_key, self.key)
		self.assertEqual(self._payload(rid)["session_key"], new_key)
		self.assertEqual(
			frappe.db.get_value(SESSION, {"session_key": new_key}, "chat_device_id"), "device-after-repair"
		)
		# The old row stays bound to the old pairing: a leaked old key is still refused.
		self.assertEqual(
			frappe.db.get_value(SESSION, {"session_key": self.key}, "chat_device_id"), "device-before-repair"
		)
		waking = [p for p in self._pubs if p.get("kind") == "run:status" and p.get("status") == "waking"]
		self.assertEqual(len(waking), 1)

	def test_a_key_on_the_current_pairing_is_reused(self):
		self._repair_device()
		conv, rid, fake, res = self._prepare(row_device="device-after-repair")
		self.assertTrue(res.get("ready"))
		self.assertEqual(fake.created, 0)
		self.assertEqual(self._names(fake), ["describe", "patch"])
		self.assertEqual(self._payload(rid)["session_key"], self.key)

	def test_kill_switch_off_sends_no_describe(self):
		for token in ("", 0, "0", False, "false", "off", "no"):
			with self.subTest(token=token):
				frappe.local.conf["jarvis_session_repair_enabled"] = token
				conv, rid, fake, res = self._prepare(describe={"sessionId": "s", "archived": True})
				self.assertTrue(res.get("ready"))
				self.assertEqual(self._names(fake), ["patch"])
				self.assertTrue(self._payload(rid)["message"].endswith("\n\nhello"))
