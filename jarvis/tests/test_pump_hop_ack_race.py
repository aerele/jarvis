"""R2: a pump hop that lands while a turn's ``chat.send`` waits for its ack.

The hop ended at its soft budget with the ack future still parked in
``ctx.pending_acks``; ``mux.stop()`` cancelled it and nobody processed the ack. The
successor re-attached the turn while it was still ``dispatching`` with no
``gateway_run_id``, so every frame and the final lost their ``streaming`` CAS and were
dropped. The turn waited for the watchdog (about 25 minutes).

These tests drive two REAL hops (``run_pump_hop``) against one fake runtime that
serves several connections, the way a hop dials a fresh one. The fake answers a
repeated ``chat.send`` the way the runtime does (one run per ``idempotencyKey``: a
retry while admitting is a retryable ``UNAVAILABLE``, after that ``in_flight``; other
params under the same key are a conflict) and records every ``chat.send`` on the wire,
so a test can prove the pump never asks for a second run.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from unittest.mock import patch

import frappe

from jarvis.chat import pump
from jarvis.chat.relay_mux import RelayMux
from jarvis.tests._gateway_fixtures import install_synthetic_runtime_profile
from jarvis.tests.test_pump import MSG, _PumpTestCase, _Recorder
from jarvis.tests.test_relay_mux import _agent_frame, _chat_final_frame


def setUpModule():
	# Settling a final reads the runtime profile (as in test_pump_pipeline).
	install_synthetic_runtime_profile()


ROOT_KEY = "agent:main:dashboard:jarvis-chat-r2-root"
AGENT_KEY = "agent:agent-u-0123456789:dashboard:jarvis-chat-r2-agent"

# Short hops: the first hop ends long before its held ack comes back.
# The soft budget starts before the hop connects and reconciles, so keep margins wide.
SOFT_S = 2.0
HARD_S = 3.0


class _Conn:
	"""One gateway connection, the seam ``RelayMux`` reads (``_recv``, ``_lock``,
	``_ws.send``, ``close``)."""

	def __init__(self, gw: _Runtime):
		self._gw = gw
		self._lock = threading.Lock()
		self._q: queue.Queue = queue.Queue()
		self.closed = False
		conn = self

		class _Ws:
			connected = True

			def send(self, payload):
				gw.on_send(conn, json.loads(payload))

		self._ws = _Ws()

	def _recv(self, timeout_s: float):
		if timeout_s <= 0:
			return None
		try:
			return self._q.get(timeout=timeout_s)
		except queue.Empty:
			return None

	def close(self):
		self.closed = True


class _Runtime:
	"""A fake agent runtime shared by every connection of a test."""

	def __init__(self):
		self._lock = threading.Lock()
		self.conns: list[_Conn] = []
		self.sends: list[dict] = []  # every chat.send on the wire, in order
		self.runs: dict[str, dict] = {}  # idempotencyKey -> the params that started it
		self.hold_ack: set[str] = set()  # first send's ack is held (see ``release``)
		self.held: dict[str, tuple[_Conn, str]] = {}
		self.mute: set[str] = set()  # this key gets no answer at all, ever
		self.admitting: dict[str, int] = {}  # key -> retries answered UNAVAILABLE first
		self.reject_resend: dict[str, str] = {}  # key -> error code for every retry
		self.play_on_connect: dict[int, tuple[str, str, float]] = {}  # conn no. -> run

	def connect(self) -> _Conn:
		conn = _Conn(self)
		with self._lock:
			self.conns.append(conn)
			number = len(self.conns)
		job = self.play_on_connect.get(number)
		if job:
			threading.Timer(job[2], self.play, args=(job[0], job[1])).start()
		return conn

	def sends_for(self, key: str) -> list[dict]:
		return [p for p in self.sends if p.get("idempotencyKey") == key]

	def _answer(self, conn: _Conn, rid, ok: bool, payload=None, error=None):
		frame = {"type": "res", "id": rid, "ok": ok}
		if ok:
			frame["payload"] = payload or {}
		else:
			frame["error"] = error
		conn._q.put(frame)

	def on_send(self, conn: _Conn, frame: dict):
		method, rid, params = frame.get("method"), frame.get("id"), frame.get("params") or {}
		if method == "sessions.list":
			self._answer(conn, rid, True, {"sessions": []})
			return
		if method != "chat.send":
			self._answer(conn, rid, True, {})
			return
		key = params["idempotencyKey"]
		with self._lock:
			self.sends.append(params)
			first = key not in self.runs
			if first:
				self.runs[key] = params
		if key in self.mute:
			return
		if first:
			if key in self.hold_ack:
				self.held[key] = (conn, rid)
			else:
				self._answer(conn, rid, True, {"runId": key, "status": "started"})
			return
		# A retry of a known key never starts a second run.
		if params != self.runs[key]:
			self._answer(conn, rid, False, error={"code": "chat-request-conflict", "message": "conflict"})
		elif key in self.reject_resend:
			self._answer(conn, rid, False, error={"code": self.reject_resend[key], "message": "no"})
		elif self.admitting.get(key):
			self.admitting[key] -= 1
			self._answer(
				conn,
				rid,
				False,
				error={
					"code": "UNAVAILABLE",
					"message": "Chat input is being admitted; retry the same request.",
				},
			)
		else:
			self._answer(conn, rid, True, {"runId": key, "status": "in_flight"})

	def release(self, key: str):
		"""Answer a held first send, on the connection it came in on."""
		conn, rid = self.held.pop(key)
		self._answer(conn, rid, True, {"runId": key, "status": "started"})

	def play(self, key: str, session_key: str, text: str = "Hello there"):
		"""The run streams: chat events reach every open connection."""
		frames = [
			_agent_frame(key, session_key, "assistant", {"text": "Hello", "delta": "Hello"}),
			_agent_frame(key, session_key, "assistant", {"text": text, "delta": text[5:]}),
			_chat_final_frame(key, session_key, text),
		]
		for fr in frames:
			for conn in list(self.conns):
				if not conn.closed:
					conn._q.put(fr)
			time.sleep(0.01)


class _HopRaceCase(_PumpTestCase):
	def setUp(self):
		super().setUp()
		self.gw = _Runtime()
		self.settled: list[str] = []
		self.successors = _Recorder()

	def _deps(self, **kw):
		deps = super()._deps(**kw)

		def make_mux(target, epoch):
			mux = RelayMux(self.gw.connect(), target).start()
			self._muxes.append(mux)
			return mux

		def settlement(run_id, **k):
			self.settled.append(run_id)
			pump._default_invoke_settlement(run_id, **k)

		deps.make_mux = make_mux
		deps.invoke_settlement = settlement
		deps.enqueue_pump_job = self.successors
		return deps

	def _ready_turn(self, rid: str, session_key: str, **payload_extra) -> str:
		conv = self._mk_conv()
		seed = self._mk_msg(conv, content="hi")
		amsg = self._mk_msg(conv, role="assistant", content="", streaming=1)
		payload = {"session_key": session_key, "message": "hi", **payload_extra}
		self._mk_turn(
			conv,
			rid,
			seed,
			"ready",
			version=2,
			reserved=1,
			assistant_message=amsg,
			ready_at=frappe.utils.now(),
			dispatch_payload=json.dumps(payload),
		)
		return amsg

	def _hop(self, hop_counter: int, *, soft=SOFT_S, hard=HARD_S) -> dict:
		started = time.monotonic()
		out = pump.run_pump_hop(
			self._target,
			hop_counter=hop_counter,
			deps=self._deps(),
			soft_budget_s=soft,
			hard_deadline_s=hard,
		)
		out["seconds"] = time.monotonic() - started
		return out

	def _hop_two_runs_the_reply(self, rid: str, session_key: str, *, soft=3.0, hard=4.0) -> dict:
		# The run streams shortly after the successor connects (connection no. 2).
		self.gw.play_on_connect[2] = (rid, session_key, 0.8)
		return self._hop(1, soft=soft, hard=hard)


class TestHopDuringUnackedSend(_HopRaceCase):
	"""The R2 race: the ack is still out when the first hop must hand over."""

	def _race(self, rid: str, session_key: str):
		amsg = self._ready_turn(rid, session_key)
		self.gw.hold_ack.add(rid)  # the first send's ack never comes back on its connection
		first = self._hop(0)
		self.assertEqual(first["exit"], "handoff")
		self.assertEqual(self.successors.count, 1, "the hop handed over to a successor")
		self.assertEqual(self._state(rid), "dispatching", "the ack is lost with the first hop")
		self.assertFalse(self._val(rid, "gateway_run_id"))

		self._hop_two_runs_the_reply(rid, session_key)

		self.assertEqual(self.settled, [rid], "the successor settled the reply")
		self.assertEqual(self._state(rid), "finalizing")
		self.assertEqual(self._val(rid, "gateway_run_id"), rid)
		self.assertEqual(frappe.db.get_value(MSG, amsg, "content"), "Hello there")
		# No second run: the successor's re-send carries the SAME key and the SAME
		# params, which the runtime answers from its record of the first run.
		sends = self.gw.sends_for(rid)
		self.assertEqual(len(sends), 2, "one original send and one re-send")
		self.assertEqual(sends[0], sends[1], "the re-send is byte-for-byte the first request")
		self.assertEqual(len(self.gw.runs), 1, "the runtime started exactly one run")

	def test_root_chat(self):
		self._race("pmp_r2_root", ROOT_KEY)

	def test_agent_thread(self):
		self._race("pmp_r2_agent", AGENT_KEY)

	def test_resend_carries_thinking_and_attachments_unchanged(self):
		rid = "pmp_r2_attach"
		attachments = [{"type": "image", "mimeType": "image/png", "content": "aGk="}]
		self._ready_turn(rid, ROOT_KEY, thinking="low", attachments=attachments)
		self.gw.hold_ack.add(rid)
		self._hop(0)
		self._hop_two_runs_the_reply(rid, ROOT_KEY)
		sends = self.gw.sends_for(rid)
		self.assertEqual(len(sends), 2)
		self.assertEqual(sends[0], sends[1])
		self.assertEqual(sends[1]["attachments"], attachments)
		self.assertEqual(sends[1]["thinking"], "low")
		self.assertEqual(self._state(rid), "finalizing")

	def test_retry_while_the_runtime_is_still_admitting(self):
		# The slow pre-ack phase: a same-key retry is told to retry, never a new run.
		rid = "pmp_r2_admitting"
		self._ready_turn(rid, ROOT_KEY)
		self.gw.hold_ack.add(rid)
		self.gw.admitting[rid] = 2
		self._hop(0)
		with _fast_adopt_retry():
			self._hop_two_runs_the_reply(rid, ROOT_KEY)
		self.assertEqual(self._state(rid), "finalizing")
		sends = self.gw.sends_for(rid)
		self.assertEqual(len(sends), 4, "original + two refused retries + the accepted one")
		self.assertTrue(all(s == sends[0] for s in sends))
		self.assertEqual(len(self.gw.runs), 1)


class TestAckInsideTheHardDeadline(_HopRaceCase):
	"""First line of defence: a hop past its soft budget keeps serving while an ack is
	out (no new sends), so an ack that lands before the hard deadline is processed
	by the hop that sent it and nothing is re-sent."""

	def test_hop_waits_for_the_ack_then_hands_over(self):
		rid = "pmp_r2_wait"
		self._ready_turn(rid, ROOT_KEY)
		self.gw.hold_ack.add(rid)
		# The held ack comes back 0.3 s past the soft budget, inside the hard one.
		release = threading.Timer(SOFT_S + 1.0, self.gw.release, args=(rid,))
		release.start()
		out = self._hop(0, soft=SOFT_S, hard=SOFT_S + 4.0)
		release.join()
		self.assertEqual(out["exit"], "handoff")
		self.assertEqual(self._state(rid), "streaming")
		self.assertEqual(self._val(rid, "gateway_run_id"), rid)
		self.assertEqual(len(self.gw.sends_for(rid)), 1, "nothing re-sent")

	def test_no_new_dispatch_once_sends_are_closed(self):
		rid = "pmp_r2_late"
		self._ready_turn(rid, ROOT_KEY)
		ctx = self._make_ctx(self._deps())
		ctx.sends_closed = True  # what the hop sets past its soft budget
		pump.drain_slice(ctx)
		self.assertEqual(self.gw.sends_for(rid), [], "a hop that is handing over sends nothing new")
		self.assertEqual(self._state(rid), "ready", "the successor dispatches it")

	def test_a_hop_with_nothing_in_flight_ends_at_the_soft_budget(self):
		# Unchanged: no ack out, so the hop hands over at the soft budget as before. A
		# streaming turn keeps the shard busy so the hop does not idle-exit.
		rid = "pmp_r2_busy"
		conv = self._mk_conv()
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="part", streaming=1)
		self._mk_turn(
			conv,
			rid,
			seed,
			"streaming",
			version=4,
			reserved=1,
			assistant_message=amsg,
			gateway_run_id=rid,
			dispatching_at=frappe.utils.now(),
			last_event_seq=2,
			dispatch_payload=json.dumps({"session_key": ROOT_KEY, "message": "hi"}),
		)
		out = self._hop(0, soft=SOFT_S, hard=SOFT_S + 6.0)
		self.assertEqual(out["exit"], "handoff")
		self.assertLess(out["seconds"], SOFT_S + 4.0, "did not wait for the hard deadline")
		self.assertEqual(self.gw.sends_for(rid), [], "an acked turn is never re-sent")
		self.assertEqual(self._state(rid), "streaming")


class TestUnackedAdoptionLimits(_HopRaceCase):
	def _lost_ack(self, rid, session_key=ROOT_KEY):
		amsg = self._ready_turn(rid, session_key)
		self.gw.hold_ack.add(rid)
		self._hop(0)
		self.assertEqual(self._state(rid), "dispatching")
		return amsg

	def test_a_resend_that_never_gets_an_ack_parks_the_turn_not_an_error(self):
		rid = "pmp_r2_mute"
		amsg = self._lost_ack(rid)
		self.gw.mute.add(rid)
		with _short_ack_window():
			self._hop(1, soft=3.0, hard=4.0)
		# The runtime may still run it, so this is the ack-timeout park (banner, composer
		# unlocked), never an error that says nothing changed.
		self.assertEqual(self._state(rid), "recovering")
		self.assertEqual(int(frappe.db.get_value(MSG, amsg, "recovering") or 0), 1)
		self.assertFalse(self._val(rid, "error"))
		sends = self.gw.sends_for(rid)
		self.assertGreaterEqual(len(sends), 2)
		self.assertTrue(all(s == sends[0] for s in sends))

	def test_a_rejected_resend_is_not_a_definite_rejection(self):
		# A refusal of the SECOND copy says nothing about the first: park, never error.
		rid = "pmp_r2_reject"
		self._lost_ack(rid)
		self.gw.reject_resend[rid] = "policy_denied"
		with _short_ack_window(), _fast_adopt_retry():
			self._hop(1, soft=3.0, hard=4.0)
		self.assertEqual(self._state(rid), "recovering")
		self.assertFalse(self._val(rid, "error"))
		self.assertEqual(len(self.gw.runs), 1)
		# Only "being admitted, retry" is retried: a refusal parks at once.
		self.assertEqual(len(self.gw.sends_for(rid)), 2)

	def test_a_stopped_turn_is_not_resent(self):
		rid = "pmp_r2_stop"
		self._lost_ack(rid)
		frappe.db.set_value("Jarvis Chat Turn", rid, "cancel_requested", 1, update_modified=False)
		frappe.db.commit()
		self._hop(1, soft=3.0, hard=4.0)
		self.assertEqual(len(self.gw.sends_for(rid)), 1, "the Stop wins: no re-send")
		self.assertNotEqual(self._state(rid), "dispatching")

	def test_an_old_claim_is_parked_not_resent(self):
		# The pump was gone for minutes (worker killed, tenant restarted): do not
		# re-send a stale request; park it for the recovery route.
		rid = "pmp_r2_old"
		self._lost_ack(rid)
		frappe.db.set_value(
			"Jarvis Chat Turn",
			rid,
			"dispatching_at",
			frappe.utils.add_to_date(None, seconds=-(pump.ADOPT_MAX_AGE_S + 60)),
			update_modified=False,
		)
		frappe.db.commit()
		self._hop(1, soft=3.0, hard=4.0)
		self.assertEqual(len(self.gw.sends_for(rid)), 1)
		self.assertEqual(self._state(rid), "recovering")

	def test_reply_that_ended_in_the_gap_gets_a_transcript_check(self):
		# The run finished while no hop was listening: its final went to the dead
		# connection. The re-send's duplicate ack proves the run; a transcript check is
		# then scheduled in this hop instead of waiting for the next hop's reconcile.
		rid = "pmp_r2_gap"
		self._lost_ack(rid)
		scheduled = []
		real = pump._schedule_adopted_check

		def spy(ctx, run_id):
			scheduled.append((run_id, ctx.quiet_waits.get(run_id)))
			real(ctx, run_id)
			scheduled.append((run_id, ctx.quiet_waits.get(run_id)))

		with patch.object(pump, "_schedule_adopted_check", spy):
			self._hop(1, soft=3.0, hard=4.0)
		self.assertEqual(self._state(rid), "streaming", "acked by the duplicate answer")
		self.assertEqual(self._val(rid, "gateway_run_id"), rid)
		self.assertEqual([r for r, _ in scheduled], [rid, rid])
		self.assertIsNotNone(scheduled[-1][1], "the quiet run waits for a transcript check")


class _fast_adopt_retry:
	def __enter__(self):
		self._prev = pump.ADOPT_RETRY_S
		pump.ADOPT_RETRY_S = 0.05

	def __exit__(self, *exc):
		pump.ADOPT_RETRY_S = self._prev


class _short_ack_window:
	def __enter__(self):
		self._prev = pump.ACK_TIMEOUT_S
		pump.ACK_TIMEOUT_S = 0.4

	def __exit__(self, *exc):
		pump.ACK_TIMEOUT_S = self._prev
