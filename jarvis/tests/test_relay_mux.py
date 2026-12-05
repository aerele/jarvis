"""WP-1b — tests for the one-reader WS multiplexer (`chat/relay_mux.py`).

Transport policy: the suite forbids REAL sockets (``jarvis/tests/__init__.py``
rebinds ``websocket.create_connection`` to protect a live tenant), and its
stated remedy is "mock the transport your code uses". So these tests drive the
mux through an in-process transport double at the exact ``_recv`` / ``_send``
seam ``AgentSession`` exposes (the same seam ``test_relay_consumer.py``
stubs), REPLAYING the WP-2 harness transcripts (``jarvis.tests.harness.
transcripts``) frame-for-frame. Every millisecond of reader-loop demux, lane
dispatch, integrity-class fault handling, quarantine, and the circuit breaker
is the REAL mux; only the socket is doubled. The real-socket
``fake_gateway.FakeGateway`` remains the deliberate e2e path (Stage A ran it
under ``JARVIS_ALLOW_REAL_NETWORK_IN_TESTS``); it is not used inside the guarded
suite.

Determinism comes from the double's frame ordering + waiting on the recording
callbacks' ``threading.Event``s, never fixed sleeps in the assertions.

R-21 note: the ack-before-frames protocol fact the demux relies on was
re-asserted against the REAL pinned 2026.6.8 image by Stage A's
``probe_real_gateway.py`` (output at
``implementation/wp-2/baseline/r21_real_gateway_probe.json``, ok=true); not
re-run here (read-only, no container churn).
"""

from __future__ import annotations

import itertools
import json
import queue
import threading
import time
from unittest.mock import MagicMock
from unittest.mock import patch as mock_patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import egress_rules
from jarvis.chat import steps as chat_steps
from jarvis.chat.agent_client import FAILED_FINAL_ERROR
from jarvis.chat.relay_mux import LaneHandler, RelayMux
from jarvis.chat.steps import is_preamble_step, is_step
from jarvis.exceptions import AgentUnreachableError
from jarvis.tests.harness import transcripts as _transcripts

# Player cadence (fast; deterministic). Pauses in transcripts are capped so a
# 600ms compaction pause does not slow the suite.
_CADENCE_S = 0.001
_PAUSE_CAP_S = 0.01


# --------------------------------------------------------------------------- #
# Recording lane handler
# --------------------------------------------------------------------------- #


from jarvis.tests._gateway_fixtures import TEST_PROFILE, install_synthetic_runtime_profile


def setUpModule():
	install_synthetic_runtime_profile()


class _Recorder:
	"""A lane callback set that records everything and signals completion. Poison
	is injected by making a specific callback raise — integrity-class behaviour
	is driven by the mux, not by the raise itself (OAR-7)."""

	def __init__(
		self,
		*,
		poison_delta_seq: int | None = None,
		poison_terminal: bool = False,
		poison_status_seq: int | None = None,
	):
		self.deltas: list[tuple[int, str, str]] = []
		self.tools: list[dict] = []
		self.statuses: list[tuple[int, str]] = []
		self.steps: list[tuple[int, str]] = []
		self.step_raws: list[str | None] = []
		self.step_preambles: list[bool] = []
		self.shown: list[str] = []
		# Every lane callback in arrival order, for ordering assertions.
		self.order: list[str] = []
		self.terminal: tuple[str, dict] | None = None
		self.quarantined: str | None = None
		self.closing: str | None = None
		self.poison_delta_seq = poison_delta_seq
		self.poison_terminal = poison_terminal
		self.poison_status_seq = poison_status_seq
		self.done = threading.Event()  # set on terminal | quarantine | closing

	def handler(self) -> LaneHandler:
		return LaneHandler(
			on_delta=self._on_delta,
			on_tool=self._on_tool,
			on_terminal=self._on_terminal,
			on_quarantine=self._on_quarantine,
			on_closing=self._on_closing,
			on_status=self._on_status,
			on_step=self._on_step,
		)

	def _on_delta(self, seq, text, delta, shown=None):
		if self.poison_delta_seq is not None and seq == self.poison_delta_seq:
			raise RuntimeError(f"poison delta seq={seq}")
		self.deltas.append((seq, text, delta))
		# What the chat displays (step text removed); None means same as text.
		self.shown.append(text if shown is None else shown)
		self.order.append("delta")

	def _on_step(self, seq, text, raw=None, preamble=False):
		self.steps.append((seq, text))
		self.step_raws.append(raw)
		self.step_preambles.append(preamble)
		self.order.append("step")

	def _on_tool(self, ev):
		self.tools.append(ev)
		self.order.append("tool")

	def _on_status(self, seq, status):
		if self.poison_status_seq is not None and seq == self.poison_status_seq:
			raise RuntimeError(f"poison status seq={seq}")
		self.statuses.append((seq, status))

	def _on_terminal(self, kind, payload):
		if self.poison_terminal:
			raise RuntimeError("poison terminal")
		self.terminal = (kind, payload)
		self.done.set()

	def _on_quarantine(self, reason):
		self.quarantined = reason
		self.done.set()

	def _on_closing(self, sentinel):
		self.closing = sentinel
		self.done.set()


def _agent_frame(run_id, session_key, stream, data):
	return {
		"type": "event",
		"event": "agent",
		"payload": {"runId": run_id, "sessionKey": session_key, "stream": stream, "data": data},
	}


def _chat_final_frame(run_id, session_key, text="hi"):
	content = [{"type": "text", "text": text}] if text else []
	return {
		"type": "event",
		"event": "chat",
		"payload": {
			"runId": run_id,
			"sessionKey": session_key,
			"state": "final",
			"message": {"content": content},
		},
	}


def _chat_aborted_frame(run_id, session_key, text=None):
	payload = {"runId": run_id, "sessionKey": session_key, "state": "aborted", "errorMessage": "aborted"}
	if text:
		payload["message"] = {"content": [{"type": "text", "text": text}]}
	return {"type": "event", "event": "chat", "payload": payload}


def _chat_failed_final_frame(run_id, session_key, stop_reason=None):
	"""The LIVE shape of a chat final for a turn that produced nothing (#543):
	no ``message`` key at all, and ``stopReason`` (when the runtime resolved one) at
	the TOP LEVEL rather than inside the message."""
	payload = {"runId": run_id, "sessionKey": session_key, "state": "final"}
	if stop_reason:
		payload["stopReason"] = stop_reason
	return {"type": "event", "event": "chat", "payload": payload}


def _term_text(name: str) -> str:
	return _transcripts.get(name)["terminal"]["text"]


# --------------------------------------------------------------------------- #
# In-process transport double (mocks AgentSession at the _recv/_send seam)
# --------------------------------------------------------------------------- #


def _agent_payload(run_id, session_key, op, fr):
	if op == "assistant":
		return {
			"runId": run_id,
			"sessionKey": session_key,
			"stream": "assistant",
			"data": {"text": fr.get("text", ""), "delta": fr.get("delta", "")},
		}
	if op == "tool_start":
		return {
			"runId": run_id,
			"sessionKey": session_key,
			"stream": "item",
			"data": {
				"kind": "tool",
				"phase": "start",
				"name": fr.get("name"),
				"toolCallId": fr.get("call_id"),
				"title": fr.get("title"),
			},
		}
	if op == "tool_end":
		return {
			"runId": run_id,
			"sessionKey": session_key,
			"stream": "item",
			"data": {
				"kind": "tool",
				"phase": "end",
				"name": fr.get("name"),
				"toolCallId": fr.get("call_id"),
				"status": fr.get("status", "completed"),
			},
		}
	if op == "lifecycle_error":
		return {
			"runId": run_id,
			"sessionKey": session_key,
			"stream": "lifecycle",
			"data": {"phase": "error", "error": fr.get("error")},
		}
	return None


def _terminal_frame(run_id, session_key, terminal):
	kind = terminal.get("kind", "final")
	payload = {"runId": run_id, "sessionKey": session_key}
	if kind == "final":
		# Live wire shape (#543): the runtime OMITS ``message`` entirely when the turn
		# produced no assistant text, rather than sending an empty one.
		text = terminal.get("text")
		payload.update({"state": "final"})
		if text:
			payload["message"] = {"content": [{"type": "text", "text": text}]}
	elif kind == "failed_final":
		# Live wire shape (#543): ``stopReason`` is TOP-LEVEL, not inside
		# ``message``, and a turn with no output carries no ``message`` at all.
		payload.update({"state": "final"})
		if terminal.get("stopReason"):
			payload["stopReason"] = terminal["stopReason"]
	elif kind == "aborted":
		payload.update({"state": "aborted", "errorMessage": "aborted by user"})
	else:
		payload.update(
			{
				"state": terminal.get("state", "error"),
				"errorMessage": terminal.get("errorMessage", "run error"),
			}
		)
	return {"type": "event", "event": "chat", "payload": payload}


class _FakeWs:
	def __init__(self, on_send):
		self._on_send = on_send
		self.connected = True

	def send(self, payload):
		self._on_send(payload)


class _DoubleGateway:
	"""Stands in for a connected ``AgentSession``: exposes ``_recv`` (the
	sole read seam the mux owns), ``_lock`` (the REAL serialized-send lock),
	``_ws.send`` (parses the request and plays transcript frames back), and
	``close``. Frames flow through one thread-safe recv queue — so the mux's
	single-reader invariant is exercised end-to-end.
	"""

	def __init__(self):
		self._lock = threading.Lock()
		self._q: queue.Queue = queue.Queue()
		self._ws = _FakeWs(self._on_send)
		self._armed: dict[str, tuple[str, dict]] = {}
		self._sessions_get: dict[str, list] = {}  # session_key -> raw transcript messages
		self._sessions_list: list = []  # rows returned by sessions.list (foreign-usage probe)
		self._hang_sessions_list = False  # CDX-17: when True, sessions.list never responds
		self._closed = threading.Event()
		self._players: list[threading.Thread] = []

	# -- session seam ----------------------------------------------------- #

	def _recv(self, timeout_s: float):
		if timeout_s <= 0:
			return None
		try:
			item = self._q.get(timeout=timeout_s)
		except queue.Empty:
			return None
		if isinstance(item, BaseException):
			raise item
		return item

	def close(self):
		self._closed.set()

	# -- test-side control ------------------------------------------------ #

	def arm(self, run_id: str, transcript: str = "success", **overrides):
		self._armed[run_id] = (transcript, overrides)

	def arm_sessions_get(self, session_key: str, messages: list):
		"""Arm the raw transcript ``sessions.get`` returns for a session key (used by
		the pump's missed-terminal snapshot-recovery tail). Each message may carry a
		transcript metadata sequence field so the pump's watermark windowing (OARF-2) is exercised."""
		self._sessions_get[session_key] = messages

	def arm_sessions_list(self, rows: list):
		"""Arm the rows ``sessions.list`` returns (the pump's foreign-usage capacity probe)."""
		self._sessions_list = rows

	def arm_sessions_list_hang(self):
		"""CDX-17: make ``sessions.list`` NEVER respond, simulating a stalled control RPC —
		the pump must poll its future without blocking a slice / delta application."""
		self._hang_sessions_list = True

	def stop(self):
		self._closed.set()
		for t in self._players:
			t.join(timeout=2)

	# -- request handling ------------------------------------------------- #

	def _push(self, frame):
		self._q.put(frame)

	def _on_send(self, payload: str):
		frame = json.loads(payload)
		method = frame.get("method")
		rid = frame.get("id")
		params = frame.get("params") or {}
		if method == "chat.send":
			self._handle_chat_send(rid, params)
			return
		if method == "sessions.get":
			key = params.get("key")
			self._push(
				{
					"type": "res",
					"id": rid,
					"ok": True,
					"payload": {"messages": self._sessions_get.get(key, [])},
				}
			)
			return
		if method == "sessions.list":
			if self._hang_sessions_list:
				return  # CDX-17: stalled control RPC — never respond
			self._push({"type": "res", "id": rid, "ok": True, "payload": {"sessions": self._sessions_list}})
			return
		# every other RPC (sessions.patch / sessions.create / chat.abort / ...)
		# gets a plain ok response.
		self._push({"type": "res", "id": rid, "ok": True, "payload": {}})

	def _handle_chat_send(self, rid: str, params: dict):
		run_id = params.get("idempotencyKey")
		session_key = params.get("sessionKey")
		name, overrides = self._armed.get(run_id, ("success", {}))
		transcript = _transcripts.get(name)
		ack_behavior = overrides.get("ack_behavior") or transcript.get("ack_behavior", "normal")

		if ack_behavior == "drop":
			# WS-drop MID-ACK: the socket dies with the ack outstanding. The
			# reader's next _recv raises → Closing fails the pending future.
			self._push(AgentUnreachableError("fake ack-drop", code=None))
			return
		if ack_behavior == "timeout":
			# Hold the ack past the caller's window (delivered late; the caller's
			# bounded future fires the ack-timeout sentinel first).
			threading.Timer(
				(transcript.get("ack_hold_s") or 3.0),
				lambda: self._push(
					{"type": "res", "id": rid, "ok": True, "payload": {"runId": run_id, "status": "started"}}
				),
			).start()
			return

		ack = dict(transcript.get("ack") or {"status": "started"})
		ack["runId"] = run_id
		self._push({"type": "res", "id": rid, "ok": True, "payload": ack})
		t = threading.Thread(
			target=self._play, args=(run_id, session_key, transcript, overrides), daemon=True
		)
		t.start()
		self._players.append(t)

	def _play(self, run_id, session_key, transcript, overrides):
		inject = overrides.get("inject") or transcript.get("inject") or {}
		drop_after = inject.get("drop_after_frame")
		frames = transcript.get("frames") or []
		for idx, fr in enumerate(frames):
			if self._closed.is_set():
				return
			op = fr.get("op")
			if op == "pause":
				time.sleep(min(fr.get("ms", 0) / 1000.0, _PAUSE_CAP_S))
				continue
			time.sleep(_CADENCE_S)
			payload = _agent_payload(run_id, session_key, op, fr)
			if payload is not None:
				self._push({"type": "event", "event": "agent", "payload": payload})
			if drop_after is not None and idx >= drop_after:
				self._push(AgentUnreachableError("fake mid-stream ws drop", code=None))
				return
		self._push(
			_terminal_frame(
				run_id, session_key, transcript.get("terminal") or {"kind": "final", "text": None}
			)
		)


# --------------------------------------------------------------------------- #
# White-box tests (no transport) — routing, stray counting, breaker
# --------------------------------------------------------------------------- #


class TestRelayMuxWhiteBox(FrappeTestCase):
	def _mux(self, **kw):
		return RelayMux(MagicMock(), "wb-target", **kw)

	def test_fresh_send_pre_registration_routes_early_frames(self):
		"""OAR-15: a run pre-registered under run_id routes frames immediately,
		with NO ack processing needed — the run map is keyed at issuance."""
		mux = self._mux()
		rec = _Recorder()
		mux.register_run("r1", rec.handler(), session_key="s1")  # pre-register, no ack
		mux._classify(_agent_frame("r1", "s1", "assistant", {"text": "Hello", "delta": "Hello"}))
		mux._classify(_agent_frame("r1", "s1", "assistant", {"text": "Hello there", "delta": " there"}))
		mux._classify(_chat_final_frame("r1", "s1", "Hello there"))
		mux.dispatch()
		self.assertEqual([d[0] for d in rec.deltas], [1, 2])
		self.assertEqual(rec.deltas[-1][1], "Hello there")
		self.assertIsNotNone(rec.terminal)
		self.assertEqual(rec.terminal[0], "relay:final")
		self.assertEqual(mux.stats()["stray_frames"], 0)

	def test_late_and_unknown_frames_counted_never_crash(self):
		mux = self._mux()
		mux.register_run("known", _Recorder().handler(), session_key="sk")
		before = mux.stats()["stray_frames"]
		mux._classify(
			_agent_frame("UNKNOWN", "sk", "assistant", {"text": "x", "delta": "x"})
		)  # unknown runId
		mux._classify({"type": "res", "id": "nope", "ok": True, "payload": {}})  # unknown req id
		mux._classify(
			{"type": "event", "event": "agent", "payload": {"stream": "assistant", "data": {}}}
		)  # no runId
		mux._classify({"type": "weird", "blob": 1})  # unknown frame type
		mux._classify(
			{"type": "event", "event": "mystery", "payload": {"runId": "known"}}
		)  # unknown event kind
		self.assertEqual(mux.stats()["stray_frames"], before + 5)
		# a KNOWN-run agent frame still routes (no stray) — proves it never crashed.
		mux._classify(_agent_frame("known", "sk", "assistant", {"text": "ok", "delta": "ok"}))
		self.assertEqual(mux.stats()["stray_frames"], before + 5)
		self.assertEqual(mux.dispatch(), 1)

	def test_poison_rate_circuit_breaker_fires_at_threshold(self):
		fired: list[tuple[str, int]] = []
		mux = self._mux(on_breaker=lambda t, c: fired.append((t, c)), breaker_threshold=2)
		for i in range(3):  # threshold=2 → the 3rd quarantine (count>threshold) opens it
			rec = _Recorder(poison_terminal=True)
			mux.register_run(f"r{i}", rec.handler(), session_key=f"s{i}")
			mux._classify(_chat_final_frame(f"r{i}", f"s{i}"))
			mux.dispatch()
			self.assertEqual(rec.quarantined, "precious_fault")
		self.assertTrue(mux.is_breaker_open())
		self.assertEqual(len(fired), 1)
		self.assertEqual(fired[0][0], "wb-target")
		self.assertGreater(fired[0][1], 2)
		self.assertEqual(mux.stats()["lanes_quarantined"], 3)
		# with the breaker OPEN a RE-ADOPT is refused (stop-readopting signal).
		self.assertIsNone(mux.register_run("readopt", LaneHandler(), is_readopt=True))
		self.assertIsNotNone(mux.register_run("fresh", LaneHandler()))  # fresh send still allowed

	def test_stop_flushes_a_reader_fault_queued_right_before_teardown(self):
		# Code-review finding: a reader fault (or precious-overflow) deferred
		# right before hop teardown must not wait for a dispatch() call that
		# may never come again this hop - stop() itself must flush it, or a
		# lost terminal silently falls back to the ~90s snapshot-recovery path.
		mux = self._mux()
		rec = _Recorder()
		mux.register_run("r1", rec.handler(), session_key="s1")
		frame = _chat_final_frame("r1", "s1", "hi")
		with mock_patch.object(RelayMux, "_route_terminal", side_effect=RuntimeError("forced routing fault")):
			mux._route_event(frame)
		self.assertEqual(mux.stats()["reader_errors"], 1)
		self.assertIsNone(rec.quarantined, "must not fire before stop()/dispatch() flushes it")
		mux.stop()
		self.assertEqual(rec.quarantined, "reader_fault")

	def test_reader_fault_on_an_already_retired_lane_is_a_no_op(self):
		# Code-review finding: a duplicate/replayed terminal frame racing the
		# REAL terminal's own retirement must never fire on_quarantine for a
		# turn that already settled, and must never feed the poison-rate
		# breaker for a fault that is not an actual loss.
		mux = self._mux()
		rec = _Recorder()
		mux.register_run("r1", rec.handler(), session_key="s1")
		lane = mux._runs["r1"]
		mux._retire_lane(lane)  # simulate: the REAL terminal already applied
		quarantined_before = mux.stats()["lanes_quarantined"]
		mux._on_reader_fault(lane, "chat", {"state": "final"})
		self.assertEqual(mux.stats()["reader_errors"], 1)  # still counted, just not quarantined
		self.assertIsNone(rec.quarantined)
		mux.dispatch()
		self.assertIsNone(rec.quarantined, "a retired lane must never be quarantined")
		self.assertEqual(mux.stats()["lanes_quarantined"], quarantined_before)

	def test_rekey_run_retry_attach(self):
		mux = self._mux()
		rec = _Recorder()
		mux.register_run("idem-key", rec.handler(), session_key="s1")
		self.assertTrue(mux.rekey_run("idem-key", "gw-run-77"))
		mux._classify(_agent_frame("gw-run-77", "s1", "assistant", {"text": "a", "delta": "a"}))
		mux.dispatch()
		self.assertEqual(len(rec.deltas), 1)
		self.assertFalse(mux.rekey_run("idem-key", "x"))  # old key gone

	def test_precious_overflow_quarantines_lane(self):
		"""A wedged consumer whose lane fills with precious frames quarantines
		rather than losing a precious fact (D5 §4 overflow-precious)."""
		from jarvis.chat import relay_mux as rm

		mux = self._mux()
		rec = _Recorder()
		lane = mux.register_run("r", rec.handler(), session_key="s")
		for _ in range(rm.LANE_QUEUE_MAX):
			mux._classify(
				_agent_frame(
					"r", "s", "item", {"kind": "tool", "phase": "start", "name": "t", "toolCallId": "c"}
				)
			)
		self.assertEqual(lane.state, "active")
		mux._classify(
			_agent_frame(
				"r", "s", "item", {"kind": "tool", "phase": "start", "name": "t", "toolCallId": "c2"}
			)
		)
		self.assertEqual(lane.state, "quarantined")
		mux.dispatch()  # delivers the deferred quarantine notification
		self.assertEqual(rec.quarantined, "precious_overflow")

	def test_lossy_overflow_drops_oldest_delta(self):
		from jarvis.chat import relay_mux as rm

		mux = self._mux()
		rec = _Recorder()
		lane = mux.register_run("r", rec.handler(), session_key="s")
		for i in range(rm.LANE_QUEUE_MAX + 5):  # 5 over the bound
			mux._classify(_agent_frame("r", "s", "assistant", {"text": f"t{i}", "delta": f"d{i}"}))
		self.assertEqual(lane.state, "active")  # never quarantines on lossy
		self.assertGreaterEqual(mux.stats()["deltas_dropped"], 5)

	def test_compaction_frame_routes_to_status_event(self):
		"""Task 6 fix: a ``compaction`` agent frame is routed (via ``parse_event``)
		to a LOSSY ``status`` lane event, and ``_apply`` calls
		``on_status(event_seq, status)`` with the mapped compacting/compacted
		status — the counterpart of the assistant/tool branches above."""
		mux = self._mux()
		rec = _Recorder()
		mux.register_run("r", rec.handler(), session_key="s")
		mux._classify(_agent_frame("r", "s", "compaction", {"phase": "start"}))
		mux._classify(_agent_frame("r", "s", "compaction", {"phase": "end", "completed": True}))
		mux.dispatch()
		self.assertEqual(rec.statuses, [(1, "compacting"), (2, "compacted")])

	def test_poison_status_drops_and_continues_lossy(self):
		"""A raising ``on_status`` behaves exactly like a poison delta (OAR-7):
		drop+count the ONE frame and continue the same lane — never quarantine,
		proving the new ``status`` lane event is classified LOSSY."""
		mux = self._mux()
		rec = _Recorder(poison_status_seq=1)
		lane = mux.register_run("r", rec.handler(), session_key="s")
		mux._classify(_agent_frame("r", "s", "compaction", {"phase": "start"}))
		mux._classify(_agent_frame("r", "s", "compaction", {"phase": "end", "completed": True}))
		mux.dispatch()
		self.assertEqual(lane.state, "active", "a poison status never quarantines the lane")
		self.assertEqual(rec.statuses, [(2, "compacted")], "only the poisoned frame was dropped")
		self.assertGreaterEqual(mux.stats()["deltas_dropped"], 1)

	def test_lane_fairness_hot_lane_does_not_starve_cold(self):
		# CDX-13: a backed-up hot lane must not monopolise one dispatch — the per-lane
		# quantum + round-robin service a cold lane within the same bounded call.
		from jarvis.chat import relay_mux as rm

		mux = self._mux()
		hot, cold = _Recorder(), _Recorder()
		mux.register_run("hot", hot.handler(), session_key="sh")
		mux.register_run("cold", cold.handler(), session_key="sc")
		for i in range(rm.LANE_QUANTUM * 3):  # hot backlog >> one quantum
			mux._classify(_agent_frame("hot", "sh", "assistant", {"text": f"h{i}", "delta": f"h{i}"}))
		mux._classify(_agent_frame("cold", "sc", "assistant", {"text": "c", "delta": "c"}))
		# One bounded dispatch: without the quantum this would apply only hot events and
		# never reach the cold lane; the round-robin quantum services cold within budget.
		applied = mux.dispatch(max_events=rm.LANE_QUANTUM + 1)
		self.assertEqual(applied, rm.LANE_QUANTUM + 1)
		self.assertEqual(len(cold.deltas), 1, "cold lane serviced within the budget (not starved)")
		self.assertEqual(len(hot.deltas), rm.LANE_QUANTUM, "hot lane bounded to its per-pass quantum")
		# Residue remains -> the wake is re-armed so the next dispatch continues at once.
		self.assertTrue(mux._has_work())
		self.assertTrue(mux._wake.is_set())

	def test_dispatch_round_robin_drains_all_within_default_budget(self):
		# CDX-13: fairness must not LOSE events — a moderate backlog fully drains via
		# round-robin passes within one default-budget dispatch.
		from jarvis.chat import relay_mux as rm

		mux = self._mux()
		rec = _Recorder()
		mux.register_run("r", rec.handler(), session_key="s")
		total = rm.LANE_QUANTUM * 2 + 5
		for i in range(total):
			mux._classify(_agent_frame("r", "s", "assistant", {"text": f"t{i}", "delta": f"t{i}"}))
		self.assertEqual(mux.dispatch(), total, "all events drained in one call (round-robin passes)")
		self.assertFalse(mux._has_work())


# --------------------------------------------------------------------------- #
# agent-yield continuation adoption (image/video/music tools' unconditional
# background-detach abort): pump.on_terminal parks a just-terminaled lane with
# ``await_continuation``; the deferred tool's follow-up run posts under a FRESH
# runId on the SAME session_key, which ``_route_event`` must adopt.
# --------------------------------------------------------------------------- #


class TestRelayMuxYieldContinuation(FrappeTestCase):
	def _mux(self, **kw):
		return RelayMux(MagicMock(), "wb-target", **kw)

	def test_await_continuation_keeps_lane_registered_and_flagged(self):
		mux = self._mux()
		rec = _Recorder()
		mux.register_run("r1", rec.handler(), session_key="s1")
		self.assertTrue(mux.await_continuation("r1"))
		self.assertTrue(mux._runs["r1"].awaiting)

	def test_await_continuation_false_when_lane_already_gone(self):
		mux = self._mux()
		self.assertFalse(mux.await_continuation("never-registered"))

	def test_terminal_on_awaiting_lane_is_not_retired(self):
		"""_apply must skip _retire_lane when on_terminal ITSELF parks the lane
		(mux.await_continuation) while handling this exact terminal - the real
		pump call sequence: the lane is still "active" (not yet awaiting) when
		the frame is routed, and only becomes "awaiting" during on_terminal's
		own callback. Pre-flagging the lane awaiting BEFORE the frame arrives is
		a different case entirely (a stray dead-runId frame on an
		already-parked lane) and the dead-runId stray-frame guard drops that
		one before it ever reaches on_terminal - see the sibling stray tests."""
		mux = self._mux()
		recorded = []

		def on_terminal(kind, payload):
			recorded.append((kind, payload))
			mux.await_continuation("r1")

		mux.register_run("r1", LaneHandler(on_terminal=on_terminal), session_key="s1")
		mux._classify(_chat_aborted_frame("r1", "s1"))
		mux.dispatch()

		self.assertEqual(len(recorded), 1)  # the handler still ran
		self.assertIn("r1", mux._runs)  # but the lane was NOT retired
		self.assertTrue(mux._runs["r1"].awaiting)

	def test_continuation_final_adopted_under_fresh_run_id_same_session(self):
		mux = self._mux()
		rec = _Recorder()
		mux.register_run("r1", rec.handler(), session_key="s1")
		self.assertTrue(mux.await_continuation("r1"))
		# The deferred tool's follow-up run: a DIFFERENT runId, SAME session_key.
		mux._classify(_chat_final_frame("image_generate:xyz", "s1", "here is the image"))
		mux.dispatch()
		self.assertEqual(rec.terminal[0], "relay:final")
		self.assertEqual(rec.terminal[1]["text"], "here is the image")
		# A normal (non-awaiting) terminal retires the lane, now under its NEW key.
		self.assertNotIn("r1", mux._runs)
		self.assertNotIn("image_generate:xyz", mux._runs)

	def test_continuation_aborted_on_fresh_run_id_still_adopted(self):
		"""Item 3: a continuation that itself fails must also reach on_terminal -
		not just a continuation final."""
		mux = self._mux()
		rec = _Recorder()
		mux.register_run("r1", rec.handler(), session_key="s1")
		mux.await_continuation("r1")
		mux._classify(_chat_aborted_frame("image_generate:xyz", "s1"))
		mux.dispatch()
		self.assertEqual(rec.terminal[0], "relay:error")
		self.assertEqual(rec.terminal[1]["state"], "aborted")

	def test_different_session_key_never_adopted(self):
		mux = self._mux()
		rec = _Recorder()
		mux.register_run("r1", rec.handler(), session_key="s1")
		mux.await_continuation("r1")
		before = mux.stats()["stray_frames"]
		mux._classify(_chat_final_frame("some-other-run", "OTHER-SESSION", "nope"))
		mux.dispatch()
		self.assertIsNone(rec.terminal)  # never delivered to this lane
		self.assertEqual(mux.stats()["stray_frames"], before + 1)
		self.assertIn("r1", mux._runs)  # still parked, waiting for the right session

	def test_release_continuation_drops_the_parked_lane(self):
		# Resolved by session_key, NOT a runId (the caller cannot know one once
		# adoption may have moved it onto a fresh id).
		mux = self._mux()
		rec = _Recorder()
		mux.register_run("r1", rec.handler(), session_key="s1")
		mux.await_continuation("r1")
		mux.release_continuation("s1")
		self.assertNotIn("r1", mux._runs)
		# A late continuation frame after release is now an ordinary stray.
		before = mux.stats()["stray_frames"]
		mux._classify(_chat_final_frame("image_generate:late", "s1", "too late"))
		mux.dispatch()
		self.assertIsNone(rec.terminal)
		self.assertEqual(mux.stats()["stray_frames"], before + 1)

	def test_release_continuation_after_adoption_finds_the_live_lane(self):
		# A Stop landing AFTER the continuation is adopted (streaming, not yet
		# terminaled) must still release the LIVE lane, not the dead original
		# runId (which release_continuation never even sees any more).
		mux = self._mux()
		rec = _Recorder()
		mux.register_run("r1", rec.handler(), session_key="s1")
		mux.await_continuation("r1")
		# Adopt via a non-final chat frame (the continuation is streaming).
		mux._classify(
			{
				"type": "event",
				"event": "chat",
				"payload": {"runId": "image_generate:xyz", "sessionKey": "s1", "state": "delta"},
			}
		)
		mux.dispatch()
		self.assertNotIn("r1", mux._runs)
		self.assertFalse(mux._runs["image_generate:xyz"].awaiting)

		mux.release_continuation("s1")

		self.assertNotIn("image_generate:xyz", mux._runs)

	def test_release_continuation_is_idempotent(self):
		mux = self._mux()
		mux.release_continuation("never-there")  # must not raise

	def test_stray_frame_under_dead_runid_while_parked_is_dropped(self):
		# Only a frame with a NEW runId on the same session_key may adopt the
		# lane; a frame replaying the dead original runId (the gateway's own
		# retired lane, e.g. a straggling delta) must be dropped, never routed.
		mux = self._mux()
		rec = _Recorder()
		mux.register_run("r1", rec.handler(), session_key="s1")
		mux.await_continuation("r1")
		before = mux.stats()["stray_frames"]
		mux._classify(_agent_frame("r1", "s1", "assistant", {"text": "late", "delta": "late"}))
		mux.dispatch()
		self.assertEqual(rec.deltas, [])
		self.assertEqual(mux.stats()["stray_frames"], before + 1)
		self.assertTrue(mux._runs["r1"].awaiting)  # still parked, untouched

	def test_chat_frame_replaying_the_dead_runid_does_not_self_adopt(self):
		mux = self._mux()
		rec = _Recorder()
		mux.register_run("r1", rec.handler(), session_key="s1")
		mux.await_continuation("r1")
		mux._classify(_chat_final_frame("r1", "s1", "should never adopt itself"))
		mux.dispatch()
		self.assertIsNone(rec.terminal)
		self.assertTrue(mux._runs["r1"].awaiting)

	def test_continuation_reshow_decision_uses_pump_owned_last_shown(self):
		"""Code-review finding: the reshow decision used to compare against a
		reader-thread snapshot (lane.shown_text at terminal-enqueue time). An
		agent-yield continuation re-adopts the SAME lane onto a fresh run for a
		second terminal, and if that continuation streams no deltas of its own
		before settling, the reader-side snapshot still holds what was shown
		BEFORE the FIRST terminal's own reshow ran - so the second terminal's
		"should I reshow" decision used stale data (and would wrongly redo a
		reshow the user has already seen). It must use lane.last_shown
		(pump-thread-owned, updated by every on_delta including a reshow)."""
		mux = self._mux()
		deltas = []
		terminals = []

		def on_delta(seq, text, delta, shown=None):
			deltas.append((seq, text, delta, shown))

		def on_terminal(kind, payload):
			terminals.append((kind, payload))
			if len(terminals) == 1:
				# Mimic the pump's real on_terminal: park this lane awaiting the
				# deferred tool's follow-up run on the SAME session_key.
				mux.await_continuation("r1")

		mux.register_run("r1", LaneHandler(on_delta=on_delta, on_terminal=on_terminal), session_key="s1")

		# A short answer written before a tool call: strip_steps keeps it
		# whole (removing it would leave nothing), but the live view already
		# hid it as a step - exactly the discrepancy that triggers a reshow.
		step = "Let me check the invoices."
		mux._classify(_agent_frame("r1", "s1", "assistant", {"text": step, "delta": step}))
		mux._classify(_agent_frame("r1", "s1", "item", _tool_data("start")))
		mux._classify(_agent_frame("r1", "s1", "item", _tool_data("end")))
		mux._classify(_chat_final_frame("r1", "s1", step))
		mux.dispatch()

		self.assertEqual(len(terminals), 1)
		kind1, payload1 = terminals[0]
		self.assertEqual((kind1, payload1["text"]), ("relay:final", step))
		self.assertTrue(mux._runs["r1"].awaiting, "await_continuation must have parked the lane")
		lane = mux._runs["r1"]
		self.assertEqual(lane.last_shown, step, "the reshow must update last_shown to the re-shown answer")
		self.assertEqual(len(deltas), 3, "2 ordinary deltas + 1 reshow")

		# The deferred tool's follow-up run lands on the SAME session_key under
		# a FRESH runId, adopting this lane in place, and settles with NO
		# deltas of its own before its own terminal.
		mux._classify(_chat_final_frame("r2", "s1", step))
		mux.dispatch()

		self.assertEqual(len(terminals), 2)
		kind2, payload2 = terminals[1]
		self.assertEqual(kind2, "relay:final")
		self.assertEqual(payload2["text"], step)
		self.assertTrue(payload2.get("yield_continuation"))
		# The decisive assertion: the second terminal's answer is IDENTICAL to
		# what lane.last_shown already correctly holds, so NO further reshow
		# is needed. A stale reader-side snapshot (lane.shown_text, left at ""
		# from before the first reshow) would have disagreed and wrongly
		# fired a second, needless reshow delta here.
		self.assertEqual(len(deltas), 3, "the second terminal must not trigger a needless reshow")


# --------------------------------------------------------------------------- #
# Failed-final classification (#543): the LIVE runtime terminal shapes
# --------------------------------------------------------------------------- #


class TestRelayMuxFailedFinal(FrappeTestCase):
	"""#543: a turn that fails at the provider must reach the pump as a terminal
	ERROR, never as a successful empty final.

	Both live reproductions settled with ``terminal_kind='relay:final'`` and
	``terminal_payload={"text": null}``, leaving an assistant row with no content
	AND no error, i.e. a failure rendered as an in-progress success. The frames
	are the shapes the 2026.6.8 gateway actually puts on the wire: a failed final
	carries NO ``message`` (and ``stopReason``, when resolved, at the TOP LEVEL),
	and the provider reason is named only on the agent ``lifecycle`` error frame.
	Everything from ``_classify`` down is the real mux.
	"""

	def _terminal_for(self, frames):
		mux = RelayMux(MagicMock(), "ff-target")
		rec = _Recorder()
		mux.register_run("r1", rec.handler(), session_key="s1")
		for frame in frames:
			mux._classify(frame)
		mux.dispatch()
		return rec.terminal

	def _lifecycle(self, phase, **data):
		return _agent_frame("r1", "s1", "lifecycle", {"phase": phase, **data})

	def test_bare_final_after_a_normal_end_is_a_neutral_line_not_an_error(self):
		term = self._terminal_for(
			[self._lifecycle("start"), self._lifecycle("end"), _chat_failed_final_frame("r1", "s1")]
		)
		self.assertEqual(term[0], "relay:final")
		self.assertEqual(term[1]["text"], "Okay.")

	def test_work_done_then_a_bare_final_after_a_normal_end_is_the_same_line(self):
		tool = {"kind": "tool", "phase": "start", "name": "get_list", "toolCallId": "c1"}
		term = self._terminal_for(
			[
				_agent_frame("r1", "s1", "item", tool),
				self._lifecycle("end"),
				_chat_failed_final_frame("r1", "s1", stop_reason="stop"),
			]
		)
		self.assertEqual((term[0], term[1]["text"]), ("relay:final", "Okay."))

	def test_the_silent_token_as_text_is_never_shown(self):
		term = self._terminal_for([_chat_final_frame("r1", "s1", text="NO_REPLY")])
		self.assertEqual((term[0], term[1]["text"]), ("relay:final", "Okay."))

	def test_a_lifecycle_error_or_an_error_stop_reason_stays_a_failure_after_an_end(self):
		term = self._terminal_for(
			[
				self._lifecycle("error", error="provider down (503)"),
				self._lifecycle("end"),
				_chat_failed_final_frame("r1", "s1"),
			]
		)
		self.assertEqual((term[0], term[1]["state"]), ("relay:error", "failed_final"))
		self.assertIn("503", term[1]["error"])
		term = self._terminal_for(
			[self._lifecycle("end"), _chat_failed_final_frame("r1", "s1", stop_reason="error")]
		)
		self.assertEqual(term[1]["error"], FAILED_FINAL_ERROR)

	def test_a_normal_answer_is_unchanged(self):
		term = self._terminal_for([self._lifecycle("end"), _chat_final_frame("r1", "s1", text="All done.")])
		self.assertEqual((term[0], term[1]["text"]), ("relay:final", "All done."))

	def test_final_without_a_message_is_a_terminal_error(self):
		# Repro 1: a hard provider failure (429, failover chain exhausted) ends the
		# run with a chat final that carries no assistant message at all.
		term = self._terminal_for([_chat_failed_final_frame("r1", "s1")])
		self.assertEqual(term[0], "relay:error")
		self.assertEqual(term[1]["state"], "failed_final")
		self.assertEqual(term[1]["error"], FAILED_FINAL_ERROR)

	def test_empty_final_after_tools_is_a_terminal_error(self):
		# Repro 2: the tools ran, the model returned nothing, the runtime surfaced an
		# incomplete-turn error, and the final still arrives with no message. Same
		# terminal as the hard failure above: the two repros are ONE root cause.
		term = self._terminal_for(
			[
				_agent_frame(
					"r1",
					"s1",
					"item",
					{"kind": "tool", "phase": "start", "name": "get_list", "toolCallId": "c1"},
				),
				_agent_frame(
					"r1",
					"s1",
					"item",
					{"kind": "tool", "phase": "end", "name": "get_list", "toolCallId": "c1"},
				),
				_chat_failed_final_frame("r1", "s1", stop_reason="stop"),
			]
		)
		self.assertEqual(term[0], "relay:error")
		self.assertEqual(term[1]["state"], "failed_final")

	def test_failed_final_names_the_provider_reason_from_the_lifecycle_frame(self):
		detail = (
			"Google Generative AI API error (429): You exceeded your current quota, "
			"please check your plan and billing details."
		)
		term = self._terminal_for(
			[
				_agent_frame("r1", "s1", "lifecycle", {"phase": "error", "error": detail}),
				_chat_failed_final_frame("r1", "s1"),
			]
		)
		self.assertEqual(term[0], "relay:error")
		self.assertIn("429", term[1]["error"])
		self.assertIn("quota", term[1]["error"])

	def test_lifecycle_error_never_errors_a_turn_that_still_answered(self):
		# The runtime emits a lifecycle error per FAILED candidate, then fails over. A
		# recovered turn must keep its answer: the remembered detail is only ever
		# consulted for a final that produced nothing.
		term = self._terminal_for(
			[
				_agent_frame("r1", "s1", "lifecycle", {"phase": "error", "error": "rate limited"}),
				_chat_final_frame("r1", "s1", "recovered on the fallback model"),
			]
		)
		self.assertEqual(term[0], "relay:final")
		self.assertEqual(term[1]["text"], "recovered on the fallback model")

	def test_image_content_block_rides_terminal_payload_as_media_urls(self):
		# The gateway attaches a generated image as a CONTENT BLOCK on the final
		# message, not text - a distinct delivery mechanism from media_rels.
		img_url = "/api/chat/media/outgoing/sk-enc/12345678-1234-1234-1234-123456789012/full.png"
		frame = {
			"type": "event",
			"event": "chat",
			"payload": {
				"runId": "r1",
				"sessionKey": "s1",
				"state": "final",
				"message": {
					"content": [
						{"type": "text", "text": "Here it is."},
						{"type": "image", "url": img_url, "mimeType": "image/png"},
					]
				},
			},
		}
		term = self._terminal_for([frame])
		self.assertEqual(term[0], "relay:final")
		self.assertEqual(term[1]["text"], "Here it is.")
		self.assertEqual(term[1]["media_urls"], [{"url": img_url, "mime_type": "image/png"}])

	def test_pump_terminal_preserves_eight_distinct_matching_blocks_and_marker_count(self):
		def image_urls(key):
			return [f"/api/chat/media/outgoing/{key}/00000000-0000-0000-0000-{i:012}/full" for i in range(9)]

		own = image_urls("s1")
		urls = [*image_urls("other"), own[0], *own]
		frame = _chat_final_frame("r1", "s1", "Here it is.\nMEDIA:first\nMEDIA:second")
		frame["payload"]["message"]["content"].extend(
			{"type": "image", "url": url, "mimeType": "image/png"} for url in urls
		)
		kind, payload = self._terminal_for([frame])
		self.assertEqual(kind, "relay:final")
		self.assertEqual(payload["text"], "Here it is.")
		self.assertTrue(payload["marker_stripped"])
		self.assertEqual(payload["marker_count"], 2)
		self.assertEqual([item["url"] for item in payload["media_urls"]], own[:8])

	def test_final_with_an_empty_message_and_benign_stop_reason_stays_final(self):
		# A final that DOES carry an assistant message with no text and a non-error
		# stopReason is the one empty shape that is not evidence of failure.
		frame = {
			"type": "event",
			"event": "chat",
			"payload": {
				"runId": "r1",
				"sessionKey": "s1",
				"state": "final",
				"message": {"content": [], "stopReason": "end_turn"},
			},
		}
		term = self._terminal_for([frame])
		self.assertEqual(term[0], "relay:final")
		self.assertIsNone(term[1]["text"])


class TestRelayMuxYieldViaFinal(FrappeTestCase):
	"""Corrected wire shape (verified live against the 2026.9.3 bundle): the
	image/video/music tools' background-detach yield does NOT end with
	``state=="aborted"`` - it ends through ``broadcastChatFinal``, a ``final``
	whose assistant message is the runtime's own ``createYieldAbortedResponse``:
	empty text, ``stopReason=="aborted"`` (never "error"), which can ride at
	the top level, nested in ``message``, or with ``message`` omitted
	entirely. Without ``_is_yield_aborted_final`` this reached
	``_chat_final_failed`` and was misclassified as a hard failure
	(FAILED_FINAL_ERROR) - see TestRelayMuxFailedFinal for that (still
	correct) path for every OTHER empty/failed final."""

	def _terminal_for(self, frames):
		mux = RelayMux(MagicMock(), "yf-target")
		rec = _Recorder()
		mux.register_run("r1", rec.handler(), session_key="s1")
		for frame in frames:
			mux._classify(frame)
		mux.dispatch()
		return rec.terminal

	def test_top_level_stop_reason_aborted_message_omitted_is_a_yield(self):
		term = self._terminal_for([_chat_failed_final_frame("r1", "s1", stop_reason="aborted")])
		self.assertEqual(term, ("relay:error", {"state": "aborted", "text": ""}))

	def test_top_level_stop_reason_aborted_with_message_present_is_a_yield(self):
		frame = {
			"type": "event",
			"event": "chat",
			"payload": {
				"runId": "r1",
				"sessionKey": "s1",
				"state": "final",
				"stopReason": "aborted",
				"message": {"content": [{"type": "text", "text": ""}], "stopReason": "aborted"},
			},
		}
		term = self._terminal_for([frame])
		self.assertEqual(term, ("relay:error", {"state": "aborted", "text": ""}))

	def test_nested_message_stop_reason_aborted_is_a_yield(self):
		# The transcript-projected shape: no top-level stopReason, only nested.
		frame = {
			"type": "event",
			"event": "chat",
			"payload": {
				"runId": "r1",
				"sessionKey": "s1",
				"state": "final",
				"message": {"content": [{"type": "text", "text": ""}], "stopReason": "aborted"},
			},
		}
		term = self._terminal_for([frame])
		self.assertEqual(term, ("relay:error", {"state": "aborted", "text": ""}))

	def test_stop_reason_error_is_still_failed_final_not_a_yield(self):
		term = self._terminal_for([_chat_failed_final_frame("r1", "s1", stop_reason="error")])
		self.assertEqual(term[0], "relay:error")
		self.assertEqual(term[1]["state"], "failed_final")

	def test_real_text_beats_a_stray_aborted_stop_reason(self):
		frame = {
			"type": "event",
			"event": "chat",
			"payload": {
				"runId": "r1",
				"sessionKey": "s1",
				"state": "final",
				"stopReason": "aborted",
				"message": {"content": [{"type": "text", "text": "a real answer"}]},
			},
		}
		term = self._terminal_for([frame])
		self.assertEqual(term[0], "relay:final")
		self.assertEqual(term[1]["text"], "a real answer")

	def test_bare_final_after_media_tool_start_is_a_yield(self):
		# Corrected AGAIN (live e2e): the gateway settles a yielded run with NO
		# message and NO stopReason at all when it produced no visible reply -
		# wire-identical to a genuine failed_final. The only tell is whether a
		# media-generation tool started during this run.
		term = self._terminal_for(
			[
				_agent_frame(
					"r1",
					"s1",
					"item",
					{"kind": "tool", "phase": "start", "name": "image_generate", "toolCallId": "c1"},
				),
				_chat_failed_final_frame("r1", "s1"),
			]
		)
		self.assertEqual(term, ("relay:error", {"state": "aborted", "text": ""}))

	def test_bare_final_with_no_media_tool_stays_failed_final(self):
		term = self._terminal_for(
			[
				_agent_frame(
					"r1",
					"s1",
					"item",
					{"kind": "tool", "phase": "start", "name": "get_list", "toolCallId": "c1"},
				),
				_chat_failed_final_frame("r1", "s1"),
			]
		)
		self.assertEqual(term[0], "relay:error")
		self.assertEqual(term[1]["state"], "failed_final")


# --------------------------------------------------------------------------- #
# Reader-loop tests (real reader thread + in-process transport double)
# --------------------------------------------------------------------------- #


class TestRelayMuxReaderLoop(FrappeTestCase):
	def setUp(self):
		self._doubles: list[_DoubleGateway] = []
		self._muxes: list[RelayMux] = []
		self._drivers: list[tuple[threading.Event, threading.Thread]] = []

	def tearDown(self):
		for stop, t in self._drivers:
			stop.set()
		for stop, t in self._drivers:
			t.join(timeout=3)
		for mux in self._muxes:
			try:
				mux.stop(timeout=3)
			except Exception:
				pass
		for d in self._doubles:
			try:
				d.stop()
			except Exception:
				pass

	def _start(self, *, drive: bool = True, **kw) -> tuple[_DoubleGateway, RelayMux]:
		d = _DoubleGateway()
		self._doubles.append(d)
		mux = RelayMux(d, "rl-target", **kw).start()
		self._muxes.append(mux)
		if drive:
			self._spawn_driver(mux)
		return d, mux

	def _spawn_driver(self, mux: RelayMux) -> None:
		stop = threading.Event()

		def loop():
			while not stop.is_set():
				try:
					mux.dispatch(block_s=0.05)
				except Exception:
					pass
			try:
				mux.dispatch()
			except Exception:
				pass

		t = threading.Thread(target=loop, name="mux-test-driver", daemon=True)
		t.start()
		self._drivers.append((stop, t))

	# -- tests ---------------------------------------------------------------

	def test_demux_four_concurrent_runs(self):
		d, mux = self._start()
		plan = [
			("r0", "s0", "success"),
			("r1", "s1", "tool-heavy"),
			("r2", "s2", "overflow-compaction"),
			("r3", "s3", "confirmation-card"),
		]
		recs = {}
		for run_id, sk, name in plan:
			d.arm(run_id, name)
			rec = _Recorder()
			recs[run_id] = (rec, name)
			fut = mux.send_chat(sk, "hi", run_id, rec.handler(), timeout_s=10.0)
			ack = fut.result(10.0)
			self.assertEqual((ack.get("payload") or {}).get("runId"), run_id)
		for run_id, (rec, name) in recs.items():
			self.assertTrue(rec.done.wait(20), f"{run_id} ({name}) did not complete")
			self.assertEqual(rec.terminal[0], "relay:final", run_id)
			self.assertEqual(rec.terminal[1].get("text"), _term_text(name), run_id)  # right lane's own answer
			seqs = [dd[0] for dd in rec.deltas]
			self.assertTrue(
				all(b > a for a, b in itertools.pairwise(seqs)), run_id
			)  # per-lane order preserved
			self.assertEqual(rec.deltas[-1][1], _term_text(name), run_id)
		self.assertTrue(len(recs["r1"][0].tools) >= 6)  # tool-heavy exercised precious tool path
		self.assertEqual(mux.stats()["stray_frames"], 0)

	def test_rpc_resolved_mid_stream_without_stealing_frames(self):
		d, mux = self._start()
		d.arm("run-a", "success")
		rec = _Recorder()
		send_fut = mux.send_chat("sess-a", "hi", "run-a", rec.handler(), timeout_s=10.0)
		self.assertEqual((send_fut.result(10.0).get("payload") or {}).get("runId"), "run-a")
		patch_fut = mux.set_session_model("sess-a", "acme/model-x", timeout_s=10.0)  # RPC mid-stream
		self.assertTrue(patch_fut.result(10.0).get("ok"))
		self.assertTrue(rec.done.wait(20), "run did not complete after mid-stream RPC")
		self.assertEqual(rec.terminal[0], "relay:final")
		self.assertEqual(rec.terminal[1].get("text"), _term_text("success"))  # RPC stole nothing
		self.assertEqual(mux.stats()["stray_frames"], 0)

	def test_fresh_send_streams_without_awaiting_ack(self):
		"""OAR-15 end-to-end: pre-registration routes the whole stream even if
		the caller never consumes the ack future."""
		d, mux = self._start()
		d.arm("run-x", "success")
		rec = _Recorder()
		mux.send_chat("sess-x", "hi", "run-x", rec.handler(), timeout_s=10.0)  # ack ignored
		self.assertTrue(rec.done.wait(20), "stream did not route without ack processing")
		self.assertEqual(rec.terminal[1].get("text"), _term_text("success"))
		self.assertEqual(mux.stats()["stray_frames"], 0)

	def test_poison_delta_drops_and_continues(self):
		d, mux = self._start()
		d.arm("run-pd", "success")
		rec = _Recorder(poison_delta_seq=3)  # the 3rd delta callback raises
		mux.send_chat("sess-pd", "hi", "run-pd", rec.handler(), timeout_s=10.0).result(10.0)
		self.assertTrue(rec.done.wait(20), "turn did not complete after poison delta")
		self.assertEqual(rec.terminal[0], "relay:final")  # lane CONTINUED and completed
		self.assertNotIn(3, [dd[0] for dd in rec.deltas])  # seq 3 dropped
		self.assertGreaterEqual(mux.stats()["deltas_dropped"], 1)
		self.assertEqual(mux.stats()["lanes_quarantined"], 0)  # a lossy fault never quarantines

	def test_poison_terminal_quarantines_one_lane_neighbour_finishes(self):
		d, mux = self._start()
		d.arm("run-bad", "success")
		d.arm("run-good", "tool-heavy")
		bad = _Recorder(poison_terminal=True)
		good = _Recorder()
		mux.send_chat("sess-bad", "hi", "run-bad", bad.handler(), timeout_s=10.0).result(10.0)
		mux.send_chat("sess-good", "hi", "run-good", good.handler(), timeout_s=10.0).result(10.0)
		self.assertTrue(bad.done.wait(20))
		self.assertTrue(good.done.wait(20))
		self.assertEqual(bad.quarantined, "precious_fault")  # ONE lane fenced off
		self.assertIsNone(bad.terminal)
		self.assertEqual(good.terminal[0], "relay:final")  # neighbour finished
		self.assertEqual(good.terminal[1].get("text"), _term_text("tool-heavy"))
		self.assertEqual(mux.stats()["lanes_quarantined"], 1)

	def test_ws_drop_mid_ack_fails_pending_future_immediately(self):
		"""OAR-10: a WS drop while a chat.send ack is outstanding fails the future
		immediately with the transport sentinel — no full-timeout dead-wait."""
		d, mux = self._start()
		d.arm("run-drop", "success", ack_behavior="drop")
		rec = _Recorder()
		fut = mux.send_chat("sess-drop", "hi", "run-drop", rec.handler(), timeout_s=30.0)
		t0 = time.monotonic()
		with self.assertRaises(AgentUnreachableError) as cm:
			fut.result(30.0)
		self.assertLess(time.monotonic() - t0, 5.0, "future dead-waited instead of failing on Closing")
		self.assertEqual(cm.exception.code, "ack-timeout")
		self.assertTrue(rec.done.wait(5))
		self.assertEqual(rec.closing, "transport")  # lane notified of transport loss
		self.assertTrue(mux.is_closed())

	def test_ws_drop_mid_stream_closes_notifies_and_rebuilds(self):
		d, mux = self._start()
		d.arm("run-ws", "ws-drop")  # closes the socket mid-stream
		rec = _Recorder()
		mux.send_chat("sess-ws", "hi", "run-ws", rec.handler(), timeout_s=10.0).result(10.0)
		self.assertTrue(rec.done.wait(20), "lane not notified on mid-stream drop")
		self.assertEqual(rec.closing, "transport")
		self.assertTrue(mux.is_closed())
		# REBUILD (the pump's job, simulated): a fresh transport + mux re-attaches
		# from caller-provided lane specs and streams again on the same target.
		d2, mux2 = self._start()
		d2.arm("run-rebuilt", "success")
		rec2 = _Recorder()
		mux2.send_chat("sess-ws", "hi", "run-rebuilt", rec2.handler(), timeout_s=10.0).result(10.0)
		self.assertTrue(rec2.done.wait(20), "rebuilt transport did not stream")
		self.assertEqual(rec2.terminal[0], "relay:final")
		self.assertEqual(rec2.terminal[1].get("text"), _term_text("success"))

	def test_ack_timeout_sentinel_path(self):
		"""A held ack past the caller's window resolves the future with the
		ack-timeout sentinel (park-for-recovery), not a false error."""
		d, mux = self._start()
		d.arm("run-to", "ack-timeout")  # gateway holds the ack
		rec = _Recorder()
		fut = mux.send_chat("sess-to", "hi", "run-to", rec.handler(), timeout_s=0.4)
		t0 = time.monotonic()
		with self.assertRaises(AgentUnreachableError) as cm:
			fut.result()  # the future's own 0.4s bound
		self.assertEqual(cm.exception.code, "ack-timeout")
		self.assertLess(time.monotonic() - t0, 2.0)

	def test_circuit_breaker_fires_over_transport(self):
		fired: list[tuple[str, int]] = []
		d, mux = self._start(on_breaker=lambda t, c: fired.append((t, c)), breaker_threshold=2)
		recs = []
		for i in range(3):
			d.arm(f"run-p{i}", "success")
			rec = _Recorder(poison_terminal=True)
			recs.append(rec)
			mux.send_chat(f"sess-p{i}", "hi", f"run-p{i}", rec.handler(), timeout_s=10.0).result(10.0)
		for rec in recs:
			self.assertTrue(rec.done.wait(20))
			self.assertEqual(rec.quarantined, "precious_fault")
		self.assertTrue(mux.is_breaker_open())
		self.assertEqual(len(fired), 1)

	def test_abort_rpc_issued_and_resolved(self):
		d, mux = self._start()
		d.arm("run-ab", "abort")
		rec = _Recorder()
		mux.send_chat("sess-ab", "hi", "run-ab", rec.handler(), timeout_s=10.0).result(10.0)
		# the mux issues the abort RPC when asked; authority is out-of-band.
		self.assertTrue(mux.abort("sess-ab", "run-ab", timeout_s=10.0).result(10.0).get("ok"))
		self.assertTrue(rec.done.wait(20))
		# the abort transcript ends aborted → relay:error terminal.
		self.assertEqual(rec.terminal[0], "relay:error")
		self.assertEqual(rec.terminal[1].get("state"), "aborted")


class TestRelayMuxSessionModelParams(FrappeTestCase):
	"""The pump's transport must put the SAME sessions.patch payload on the wire as the
	legacy ``AgentSession`` one (test_relay_consumer.TestSetSessionModel). If the two
	drift on the null-model RESET, the pump silently keeps a stale pin -- and an
	overridden session is the shape that zeroes agent's fallback chain. See
	``turn_handler._session_model_for``.

	Stubs ``issue_rpc``, so like its sibling it asserts INTENT only and cannot catch a
	gateway schema rejection.
	"""

	def _params(self, model_ref):
		mux = RelayMux.__new__(RelayMux)
		with mock_patch.object(RelayMux, "issue_rpc", return_value=None) as rpc:
			mux.set_session_model("sk", model_ref, timeout_s=5.0)
		return rpc.call_args.args

	def test_named_model_is_sent_verbatim(self):
		self.assertEqual(
			self._params("acme/model-x"), ("sessions.patch", {"key": "sk", "model": "acme/model-x"})
		)

	def test_none_is_sent_as_an_explicit_null(self):
		method, params = self._params(None)
		self.assertEqual(method, "sessions.patch")
		self.assertIn("model", params, "the key must be PRESENT, not dropped")
		self.assertEqual(params, {"key": "sk", "model": None})


# --------------------------------------------------------------------------- #
# Live step line: text written right before a lookup is a step, not the answer
# --------------------------------------------------------------------------- #


def _tool_data(phase, call_id="c1"):
	return {"kind": "tool", "phase": phase, "name": "jarvis__get_list", "toolCallId": call_id}


class TestEndOfLastStep(FrappeTestCase):
	def test_a_step_repeated_later_in_the_answer_does_not_move_the_mark(self):
		from jarvis.chat.relay_mux import _end_of_last_step

		step = "Checking the ledger."
		text = f"{step}\n\nThe ledger is clean.\n\nChecking the ledger. is what I did first."
		self.assertEqual(_end_of_last_step(text, [step]), len(step))

	def test_steps_are_found_in_order_and_missing_ones_skipped(self):
		from jarvis.chat.relay_mux import _end_of_last_step

		text = "A one.\n\nB two.\n\nAnswer."
		self.assertEqual(_end_of_last_step(text, ["A one.", "gone", "B two."]), text.index("B two.") + 6)
		self.assertEqual(_end_of_last_step(text, []), 0)


class TestRelayMuxSteps(FrappeTestCase):
	"""Each connection shape seen live on e2e2 (2026-09-25): Claude's CLI streams
	one growing text for the whole turn, the API-key loop (DeepSeek) streams one
	segment per model call, and the ChatGPT-subscription harness sends its step
	updates as ``preamble`` items that never reach the final text.

	The stored mirror (``deltas`` text) always keeps the raw streamed text, so a
	stop, error or recovery saves what streamed exactly as before; only what the
	chat displays (``shown``) and the saved final drop the step text."""

	def _run(
		self,
		frames,
		final_text,
		steps=None,
		register=True,
		mux=None,
		rec=None,
		preamble_steps=None,
		is_readopt=False,
	):
		mux = mux or RelayMux(MagicMock(), "steps-target")
		rec = rec or _Recorder()
		if register:
			mux.register_run(
				"r1",
				rec.handler(),
				session_key="s1",
				steps=steps,
				preamble_steps=preamble_steps,
				is_readopt=is_readopt,
			)
		for stream, data in frames:
			mux._classify(_agent_frame("r1", "s1", stream, data))
		if final_text is not None:
			mux._classify(_chat_final_frame("r1", "s1", final_text))
		mux.dispatch()
		return rec

	def test_claude_growing_text_splits_step_from_answer(self):
		step = "I'll count them now."
		answer = "There are **3 customers** on this site."
		full = f"{step}\n\n{answer}"
		rec = self._run(
			[
				("assistant", {"text": step, "delta": step}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": full, "delta": f"\n\n{answer}"}),
			],
			full,
		)
		self.assertEqual([s[1] for s in rec.steps], [step])
		self.assertEqual(rec.step_raws, [step])
		self.assertEqual(rec.step_preambles, [False])  # inferred at the tool boundary, not flagged
		# Displayed: the step, then blank while it moves to the step line, then only the answer.
		self.assertEqual(rec.shown, [step, "", answer])
		# Stored mirror never loses streamed text (a stop mid-lookup keeps it).
		self.assertEqual([d[1] for d in rec.deltas], [step, step, full])
		# The bubble is cleared before the step shows (the pump flushes on a step).
		self.assertEqual(rec.order[:4], ["delta", "delta", "step", "tool"])
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_claude_tool_stream_boundary_moves_the_step(self):
		# The Claude CLI runtime sends no item/tool frames, only the tool stream.
		step = "I'll find the top customer, then pull their recent invoices."
		answer = "**West View Software Ltd.** has the highest outstanding at 2,29,000 INR."
		full = f"{step}\n\n{answer}"
		rec = self._run(
			[
				("assistant", {"text": step, "delta": step}),
				("tool", {"phase": "start", "name": "mcp__jarvis__query", "toolCallId": "t1"}),
				("tool", {"phase": "result", "toolCallId": "t1"}),
				("assistant", {"text": full, "delta": f"\n\n{answer}"}),
			],
			full,
		)
		self.assertEqual([s[1] for s in rec.steps], [step])
		self.assertEqual(rec.tools, [])  # a boundary only, never a tool row
		self.assertEqual(rec.shown, [step, "", answer])
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_api_key_step_segment_is_a_step(self):
		step = "Checking the overdue invoices."
		answer = "**West View** has the highest outstanding."
		rec = self._run(
			[
				("assistant", {"text": step, "delta": step, "itemId": "assistant-1"}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": answer, "delta": answer, "itemId": "assistant-2", "replace": True}),
			],
			step + answer,  # the runtime glues per-call segments with no separator
		)
		self.assertEqual([s[1] for s in rec.steps], [step])
		self.assertEqual(rec.shown, [step, "", answer])
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_long_text_before_a_lookup_stays_in_the_reply(self):
		# More than one short sentence may be answer, so it is never a step (a
		# DeepSeek draft like this is saved as it streamed, as before).
		draft = (
			"Its invoices:\n\n| not found |\n\nHold on, I need to actually pull the invoice list, one moment."
		)
		answer = "**West View** has the highest outstanding."
		rec = self._run(
			[
				("assistant", {"text": draft, "delta": draft, "itemId": "assistant-1"}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": answer, "delta": answer, "itemId": "assistant-2", "replace": True}),
			],
			draft + answer,
		)
		self.assertEqual(rec.steps, [])
		self.assertEqual(rec.shown, [draft, answer])
		# R6: neither segment is a recorded step, so strip_steps is a no-op,
		# but the runtime's own glued-with-no-separator boundary is still
		# joined back with a paragraph break (see TestJoinSegments).
		self.assertEqual(rec.terminal[1]["text"], f"{draft}\n\n{answer}")

	def test_table_before_a_lookup_is_not_hidden(self):
		# Review finding: table-only text must never be hidden, or it could come
		# back duplicated after a hop.
		table = "| a | b |\n|---|---|\n| 1 | 2 |"
		rec = self._run(
			[
				("assistant", {"text": table, "delta": table}),
				("item", _tool_data("start")),
			],
			None,
		)
		self.assertEqual(rec.steps, [])
		self.assertEqual(rec.shown, [table])

	def test_chatgpt_preamble_is_a_step_and_final_is_untouched(self):
		rec = self._run(
			[
				(
					"item",
					{
						"kind": "preamble",
						"phase": "update",
						"itemId": "m1",
						"progressText": "Checking overdue invoices",
					},
				),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": "Three are overdue.", "delta": "Three are overdue."}),
			],
			"Three are overdue.",
		)
		self.assertEqual([s[1] for s in rec.steps], ["Checking overdue invoices"])
		# Not in the reply text, so nothing to keep for a hop or to strip.
		self.assertEqual(rec.step_raws, [None])
		self.assertEqual(rec.terminal[1]["text"], "Three are overdue.")

	# -- T1 (R4/root-cause B): the pooled openai-completions runtime sends a --
	# -- preamble item for text ALSO streaming as ordinary reply text. -------

	def test_preamble_in_reply_hides_before_the_step_and_records_raw(self):
		step = "I'll identify the customers with overdue invoices."
		# strip_steps keeps the final whole when what remains is shorter than
		# what it removed (a short-answer-before-a-card guard, see
		# TestStripSteps): keep this answer longer than the step to isolate
		# the preamble-hiding behaviour this test is actually about.
		answer = "Three customers currently have invoices overdue: AlphaCo, BetaCo and GammaCo, all more than 30 days late."
		full = f"{step}\n\n{answer}"
		rec = self._run(
			[
				("assistant", {"text": step, "delta": step}),
				("item", {"kind": "preamble", "phase": "update", "itemId": "m1", "progressText": step}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": full, "delta": f"\n\n{answer}"}),
			],
			full,
		)
		self.assertEqual([s[1] for s in rec.steps], [step])
		# In the reply, so it is kept for a hop re-seed (raw=text), flagged so the
		# pump keeps the flag for that re-seed too.
		self.assertEqual(rec.step_raws, [step])
		self.assertEqual(rec.step_preambles, [True])
		# Hidden BEFORE the step is offered, same order _move_pending_step uses.
		self.assertEqual(rec.order[:4], ["delta", "delta", "step", "tool"])
		# The tool boundary finds nothing left to move: no second step frame.
		self.assertEqual(len(rec.steps), 1)
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_duplicate_preamble_is_not_recorded_or_offered_again(self):
		step = "I'll check the overdue invoices for each customer."
		answer = "Two invoices are overdue: one from AlphaCo Corp and one from BetaCo Inc, both significantly late."
		rec = self._run(
			[
				("assistant", {"text": step, "delta": step}),
				("item", {"kind": "preamble", "phase": "update", "progressText": step}),
				("item", {"kind": "preamble", "phase": "end", "progressText": step}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": f"{step}\n\n{answer}", "delta": f"\n\n{answer}"}),
			],
			f"{step}\n\n{answer}",
		)
		self.assertEqual([s[1] for s in rec.steps], [step])  # recorded/offered once
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_progressive_preamble_replaces_the_recorded_step(self):
		# A growing prefix must REPLACE the recorded step, not sit alongside it
		# - two partial entries in lane.steps would each cut only part of the
		# reply text and leave a dangling remainder in the saved final.
		partial = "I'll check the overdue"
		full_step = "I'll check the overdue invoices for each customer."
		answer = "Two invoices are overdue: one from AlphaCo Corp and one from BetaCo Inc, both significantly late."
		rec = self._run(
			[
				("assistant", {"text": full_step, "delta": full_step}),
				("item", {"kind": "preamble", "phase": "update", "progressText": partial}),
				("item", {"kind": "preamble", "phase": "update", "progressText": full_step}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": f"{full_step}\n\n{answer}", "delta": f"\n\n{answer}"}),
			],
			f"{full_step}\n\n{answer}",
		)
		self.assertEqual(len(rec.steps), 2)  # two live updates, one growing step
		self.assertEqual(rec.steps[-1][1], full_step)
		self.assertEqual(rec.terminal[1]["text"], answer)  # no dangling remainder

	def test_two_distinct_preambles_before_one_tool_call_are_both_hidden(self):
		# Review round 7 F1: after the first preamble is recorded, the stretch
		# since the last tool call still starts with its raw text; the second,
		# distinct preamble follows it and must be recorded and hidden too.
		first = "I found two customers with overdue invoices."
		second = "I'm now checking their linked contacts."
		answer = (
			"Neither customer has a linked contact with an email address, so no reminders can go out yet."
		)
		text = f"{first} {second}"
		rec = self._run(
			[
				("assistant", {"text": first, "delta": first}),
				("item", {"kind": "preamble", "phase": "end", "progressText": first}),
				("assistant", {"text": text, "delta": f" {second}"}),
				("item", {"kind": "preamble", "phase": "end", "progressText": second}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": f"{text}\n\n{answer}", "delta": f"\n\n{answer}"}),
			],
			f"{text}\n\n{answer}",
		)
		self.assertEqual([s[1] for s in rec.steps], [first, second])
		self.assertEqual(rec.step_raws, [first, second])  # both recorded, both hidden
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_a_second_preamble_that_grows_replaces_its_partial(self):
		# Review round 8 F2: the runtime resends every preamble as it grows,
		# including a second one in the same stretch. Its growth must replace
		# its own partial, never fall back to the step line only or split the
		# sentence into two steps at the tool call.
		first = "I found two customers with overdue invoices."
		partial = "I'm now checking"
		second = "I'm now checking their linked contacts and open tickets."
		# Longer than the two steps together, so strip_steps' short-answer guard
		# (keep the final whole when less would remain than was removed) stays out.
		answer = (
			"Neither customer has a linked contact with an email address, so no reminders can go out yet; "
			"add a contact email on Grant Plastics Ltd. and West View Software Ltd. first."
		)
		rec = self._run(
			[
				("assistant", {"text": first, "delta": first}),
				("item", {"kind": "preamble", "phase": "end", "progressText": first}),
				("assistant", {"text": f"{first} {partial}", "delta": f" {partial}"}),
				("item", {"kind": "preamble", "phase": "update", "progressText": partial}),
				("assistant", {"text": f"{first} {second}", "delta": second[len(partial) :]}),
				("item", {"kind": "preamble", "phase": "end", "progressText": second}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": f"{first} {second}\n\n{answer}", "delta": f"\n\n{answer}"}),
			],
			f"{first} {second}\n\n{answer}",
		)
		self.assertEqual([s[1] for s in rec.steps], [first, partial, second])
		self.assertNotIn(None, rec.step_raws)  # every one recorded and hidden
		self.assertEqual(rec.terminal[1]["text"], answer)  # no fragment left behind

	def test_a_preamble_found_only_inside_the_answer_is_not_cut_from_it(self):
		# Review [0]: the match is anchored to the start of the reply since the
		# last tool call. A short preamble that merely occurs mid-answer keeps
		# today's path (step line only) and the answer stays intact.
		answer = (
			"Based on what I see, the total is 500 INR across three invoices. Let me check the due dates. "
			"Then I will compare them. After that I will summarise."
		)
		rec = self._run(
			[
				("assistant", {"text": answer, "delta": answer}),
				("item", {"kind": "preamble", "phase": "update", "progressText": "I see."}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
			],
			answer,
		)
		self.assertEqual(rec.step_raws, [None])  # offered on the step line only, never recorded
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_claude_commentary_preambles_that_never_streamed_are_cut_from_final(self):
		# #2367: the Claude subscription runtime sends pre-tool text ONLY as preamble
		# items (never as reply deltas), then its final text falls back to the CLI's
		# whole-turn result, which still carries that commentary.
		p1 = "I'll check the drafting rules and look up the supplier and item."
		p2 = "Supplier, item, and company all resolved. Now checking how similar invoices are filled here."
		answer = "This already exists: ACC-PINV-2026-00006 matches on supplier, date, item and total, so I stopped before drafting."
		rec = self._run(
			[
				("item", {"kind": "preamble", "phase": "update", "itemId": "c1", "progressText": p1}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("item", {"kind": "preamble", "phase": "update", "itemId": "c2", "progressText": p2}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": answer, "delta": answer}),
			],
			f"{p1}\n\n{p2}\n\n{answer}",
		)
		self.assertEqual([s[1] for s in rec.steps], [p1, p2])
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_a_growing_never_streamed_preamble_keeps_only_its_latest_text(self):
		answer = "Done.\n\nThe invoice is overdue by 41 days, and no payment is recorded against it."
		rec = self._run(
			[
				("item", {"kind": "preamble", "phase": "update", "itemId": "c1", "progressText": "Done."}),
				(
					"item",
					{
						"kind": "preamble",
						"phase": "end",
						"itemId": "c1",
						"progressText": "Done. Checking the ledger.",
					},
				),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": answer, "delta": answer}),
			],
			answer,
		)
		# "Done." grew into the longer line, so the answer's own "Done." stays.
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_a_never_streamed_preamble_inside_an_answer_paragraph_stays(self):
		answer = "I see. The invoice is overdue by 41 days."
		rec = self._run(
			[
				("item", {"kind": "preamble", "phase": "update", "itemId": "c1", "progressText": "I see."}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": answer, "delta": answer}),
			],
			answer,
		)
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_a_re_attached_lane_records_the_narration_written_after_the_hop(self):
		# #2367: a pump hop re-attaches mid-turn with the steps recorded before it. Once the
		# plugin's jarvis.observe_run gives the new connection the run's tool starts, the
		# narration written after the hop is a step too, and the saved reply drops it.
		before = "I'll check the drafting rules and the supplier."
		after = "Supplier and item both exist. Checking the warehouses."
		answer = (
			"Drafted ACC-PINV-2026-00031 for MA Inc.: 10 x SKU005 at 1,200.00, with 450.00 "
			"freight and 300.00 customs duty as charges. Review it before you submit."
		)
		so_far = f"{before}\n\n{after}"
		rec = self._run(
			[
				("assistant", {"text": so_far, "delta": so_far}),
				("tool", {"phase": "start", "name": "jarvis__get_list", "toolCallId": "t1"}),
				("assistant", {"text": f"{so_far}\n\n{answer}", "delta": f"\n\n{answer}"}),
			],
			f"{so_far}\n\n{answer}",
			steps=[before],
			is_readopt=True,
		)
		self.assertEqual([s[1] for s in rec.steps], [after])
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_a_tool_start_before_any_text_on_a_re_attached_lane_still_moves_its_step(self):
		# #2367, live trace 2026-11-01: reply frames come only when the text grows, so the
		# first frame a hop's new lane sees is often the tool start that follows narration
		# written before the hop. The next reply frame places it: all text before that
		# frame's delta was already there when the tool started.
		before = "I'll check the drafting rules and the supplier."
		after = "Checking the charge accounts and warehouses before I draft."
		head = "Supplier `MA Inc.` and item `SKU005` both exist."
		answer = f"{head} Drafted ACC-PINV-2026-00033 with 450.00 freight. Review it before you submit."
		so_far = f"{before}\n\n{after}"
		rec = self._run(
			[
				("tool", {"phase": "start", "name": "jarvis__get_list", "toolCallId": "t1"}),
				("tool", {"phase": "result", "name": "jarvis__get_list", "toolCallId": "t1"}),
				("assistant", {"text": f"{so_far}\n\n{head}", "delta": f"\n\n{head}"}),
				("assistant", {"text": f"{so_far}\n\n{answer}", "delta": answer[len(head) :]}),
			],
			f"{so_far}\n\n{answer}",
			steps=[before],
			is_readopt=True,
		)
		self.assertEqual([s[1] for s in rec.steps], [after])
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_a_tool_result_or_thinking_before_any_text_on_a_re_attached_lane_counts_too(self):
		# The tool's start (and maybe its result) fell in the hop gap; the new lane sees
		# only its result, or only the model thinking about it (live trace 2026-11-01).
		for first in (
			("tool", {"phase": "result", "name": "jarvis__get_list", "toolCallId": "t1"}),
			("thinking", {"text": "", "delta": ""}),
		):
			with self.subTest(first=first[0]):
				self._check_gap_boundary(first)

	def _check_gap_boundary(self, first):
		before = "I'll check the drafting rules and the supplier."
		after = "Both masters exist. Now checking how invoices for this supplier are built."
		head = "Supplier `MA Inc.` and item `SKU005` both exist."
		answer = f"{head} Drafted ACC-PINV-2026-00034 with 450.00 freight. Review it before you submit."
		so_far = f"{before}\n\n{after}"
		rec = self._run(
			[
				first,
				("assistant", {"text": f"{so_far}\n\n{head}", "delta": f"\n\n{head}"}),
				("assistant", {"text": f"{so_far}\n\n{answer}", "delta": answer[len(head) :]}),
			],
			f"{so_far}\n\n{answer}",
			steps=[before],
			is_readopt=True,
		)
		self.assertEqual([s[1] for s in rec.steps], [after])
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_a_re_attached_lane_starts_after_its_last_recorded_step(self):
		# Prose that was too long to be a step sits before the last recorded step. A
		# re-attached lane starts its tool stretch after that step, so the long prose is
		# not glued onto the next narration (which would then fail is_step and stay).
		prose = (
			"The supplier record has two addresses. The billing one is in Chennai. The "
			"shipping one is in Pune. I will use the billing one, as the order does."
		)
		before = "Checking the item."
		after = "Item found. Checking the warehouses."
		answer = "Drafted ACC-PINV-2026-00032. Review it before you submit, since freight is estimated."
		so_far = f"{prose}\n\n{before}\n\n{after}"
		frames = [
			("assistant", {"text": so_far, "delta": so_far}),
			("tool", {"phase": "start", "name": "jarvis__get_list", "toolCallId": "t1"}),
			("assistant", {"text": f"{so_far}\n\n{answer}", "delta": f"\n\n{answer}"}),
		]
		rec = self._run(frames, f"{so_far}\n\n{answer}", steps=[before], is_readopt=True)
		self.assertEqual([s[1] for s in rec.steps], [after])
		self.assertEqual(rec.terminal[1]["text"], f"{prose}\n\n{answer}")
		# Control: a fresh (not re-attached) lane keeps today's whole-text stretch.
		rec = self._run(frames, f"{so_far}\n\n{answer}", steps=[before])
		self.assertEqual(rec.steps, [])

	def test_preamble_not_in_the_reply_keeps_todays_path(self):
		# The Codex-harness shape: the preamble text never rides the reply, so
		# it is offered as a step with raw=None and the reply/final are untouched.
		rec = self._run(
			[
				("item", {"kind": "preamble", "phase": "update", "progressText": "Looking that up"}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": "Found it.", "delta": "Found it."}),
			],
			"Found it.",
		)
		self.assertEqual([s[1] for s in rec.steps], ["Looking that up"])
		self.assertEqual(rec.step_raws, [None])
		self.assertEqual(rec.terminal[1]["text"], "Found it.")

	def test_four_sentence_preamble_up_to_320_is_hidden_live_and_stripped_from_final(self):
		# A runtime-flagged preamble up to MAX_PREAMBLE_STEP_CHARS is looser than
		# is_step (three sentences at most): hidden live even when it is more than three
		# sentences, and stripped from the saved reply too (strip_preambles), so
		# the live view and the saved reply agree and no reshow is needed.
		step = (
			"I'll identify customers whose invoices are overdue. "
			"Then I'll check each customer's outstanding balance. "
			"After that I will rank them. Finally I will total each."
		)
		answer = (
			"Three customers currently have overdue invoices: AlphaCo Corp, BetaCo Inc and GammaCo "
			"LLC, each more than 30 days late and unpaid."
		)
		full = f"{step}\n\n{answer}"
		self.assertFalse(is_step(step))
		self.assertTrue(is_preamble_step(step))
		self.assertLessEqual(len(step), 320)
		rec = self._run(
			[
				("assistant", {"text": step, "delta": step}),
				("item", {"kind": "preamble", "phase": "update", "progressText": step}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": full, "delta": f"\n\n{answer}"}),
			],
			full,
		)
		self.assertEqual([s[1] for s in rec.steps], [step])  # hidden live, offered as a step
		self.assertEqual(rec.shown, [step, "", answer])  # no reshow: the final matches the live view
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_flagged_multi_sentence_preamble_is_stripped_even_before_a_longer_continuation(self):
		# The runtime called this a progress update and the user saw it as a
		# step, so it is stripped from the saved reply however long the
		# continuation is (an earlier rule kept it, on the worry that a real
		# answer opening could be flagged; the owner chose consistency with the
		# live view instead).
		preamble = (
			"I checked the sales ledger and found twelve invoices. Three are sixty days late. "
			"They need follow-up. I will pull the aging next."
		)
		continuation = (
			"Looking at the aging report, AlphaCo owes 82 days, BetaCo owes 71 days and "
			"GammaCo owes 65 days. I'd recommend calling AlphaCo first since their balance "
			"is both the oldest and the largest of the three overdue accounts by a wide margin."
		)
		full = f"{preamble}\n\n{continuation}"
		self.assertFalse(is_step(preamble))
		self.assertTrue(is_preamble_step(preamble))
		rec = self._run(
			[
				("assistant", {"text": preamble, "delta": preamble}),
				("item", {"kind": "preamble", "phase": "update", "progressText": preamble}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": full, "delta": f"\n\n{continuation}"}),
			],
			full,
		)
		self.assertEqual([s[1] for s in rec.steps], [preamble])  # hidden live
		self.assertEqual(rec.shown, [preamble, "", continuation])
		self.assertEqual(rec.terminal[1]["text"], continuation)

	def test_flagged_one_sentence_preamble_is_stripped_before_a_shorter_answer(self):
		# strip_steps' "keep whole when shorter" guard used to keep the step in
		# the saved reply and the reshow flashed it back into the answer.
		step = "Checking your customer count."
		answer = "You have **3 customers**."
		full = f"{step}\n\n{answer}"
		self.assertTrue(is_step(step))
		self.assertLess(len(answer), len(step))
		rec = self._run(
			[
				("assistant", {"text": step, "delta": step}),
				("item", {"kind": "preamble", "phase": "update", "progressText": step}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": full, "delta": f"\n\n{answer}"}),
			],
			full,
		)
		self.assertEqual([s[1] for s in rec.steps], [step])
		self.assertEqual(rec.shown, [step, "", answer])  # no reshow
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_flagged_preamble_with_nothing_after_it_keeps_the_text_whole(self):
		step = "I'll identify customers whose invoices are overdue. Then I'll check each balance."
		rec = self._run(
			[
				("assistant", {"text": step, "delta": step}),
				("item", {"kind": "preamble", "phase": "update", "progressText": step}),
			],
			step,
		)
		self.assertEqual([s[1] for s in rec.steps], [step])
		self.assertEqual(rec.terminal[1]["text"], step)

	def test_reseeded_preamble_flags_still_strip_after_a_hop(self):
		# /code-review finding: a pump hop (at most 90 s apart) used to re-seed the
		# step texts without their flags, so a four-sentence preamble recorded
		# before the hop came back into the saved answer. The pump now caches the
		# flags too (pump._read_run_preambles) and re-seeds them.
		step = (
			"I found the standard report. I'm checking its filters. "
			"Then I will run it. After that I will total it."
		)
		answer = "Three invoices are overdue, the oldest by 42 days."
		full = f"{step}\n\n{answer}"
		self.assertFalse(is_step(step))
		rec = self._run(
			[
				("item", _tool_data("end")),
				("assistant", {"text": full, "delta": f"\n\n{answer}"}),
			],
			full,
			steps=[step],
			preamble_steps=[step, "a flag whose step is gone"],
		)
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_reseeded_steps_without_flags_fall_back_to_the_is_step_rule(self):
		# A flag lost with the pump's cache: a four-sentence step recorded before
		# the hop is not is_step, so it stays in the saved reply as before.
		step = (
			"I found the standard report. I'm checking its filters. "
			"Then I will run it. After that I will total it."
		)
		answer = "Three invoices are overdue, the oldest by 42 days."
		full = f"{step}\n\n{answer}"
		self.assertFalse(is_step(step))
		rec = self._run(
			[
				("item", _tool_data("end")),
				("assistant", {"text": full, "delta": f"\n\n{answer}"}),
			],
			full,
			steps=[step],
		)
		self.assertEqual(rec.terminal[1]["text"], full)

	def test_max_preamble_step_chars_zero_restores_todays_behaviour(self):
		# R4 killswitch: with the constant at 0, an in-reply preamble is never
		# hidden/recorded early - it is offered exactly as before this feature
		# (raw=None), and whether it ends up a step at all is left to the
		# unrelated is_step-driven tool-boundary path.
		step = "I'll check the overdue invoices."
		answer = "Three invoices are currently overdue and remain unpaid."
		full = f"{step}\n\n{answer}"
		with mock_patch.object(chat_steps, "MAX_PREAMBLE_STEP_CHARS", 0):
			rec = self._run(
				[
					("assistant", {"text": step, "delta": step}),
					("item", {"kind": "preamble", "phase": "update", "progressText": step}),
					("item", _tool_data("start")),
					("item", _tool_data("end")),
					("assistant", {"text": full, "delta": f"\n\n{answer}"}),
				],
				full,
			)
		# The preamble frame is offered with raw=None (today's unconditional path).
		self.assertEqual(rec.step_raws[0], None)
		# is_step still independently recognises the same one-sentence text at
		# the tool boundary and records/strips it there, same as pre-feature.
		self.assertEqual(rec.terminal[1]["text"], answer)

	# -- T1 (R6): the saved-reply glue for a separator-free segment boundary --

	def test_glue_inserted_at_a_segment_boundary_in_the_final(self):
		first = (
			"I checked the ledger but found no results. I'll try the archive. It may be slower. Please wait."
		)
		second = "The archive has three matching entries."
		final_text = first + second  # the runtime glues per-call segments with no separator
		rec = self._run(
			[
				("assistant", {"text": first, "delta": first}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": second, "delta": second}),
			],
			final_text,
		)
		self.assertEqual(rec.steps, [])  # four sentences: not a step, stays in the reply
		self.assertEqual(rec.terminal[1]["text"], f"{first}\n\n{second}")

	def test_parallel_lookups_record_one_step(self):
		step = "Checking both lists."
		full = f"{step}\n\nDone: 3 customers and 5 submitted sales invoices."
		rec = self._run(
			[
				("assistant", {"text": step, "delta": step}),
				("item", _tool_data("start", "c1")),
				("item", _tool_data("start", "c2")),
				("item", _tool_data("end", "c1")),
				("item", _tool_data("end", "c2")),
				("assistant", {"text": full, "delta": "\n\nDone."}),
			],
			full,
		)
		self.assertEqual(len(rec.steps), 1)
		self.assertEqual(rec.terminal[1]["text"], "Done: 3 customers and 5 submitted sales invoices.")

	def test_text_without_a_following_lookup_is_the_answer(self):
		rec = self._run([("assistant", {"text": "Hello there", "delta": "Hello there"})], "Hello there")
		self.assertEqual(rec.steps, [])
		self.assertEqual(rec.terminal[1]["text"], "Hello there")

	def test_answer_written_before_the_last_lookup_survives(self):
		# A reply that ends by opening a confirmation card: four sentences, so
		# never a step, and never hidden.
		answer = (
			"I have prepared a payment reminder. It covers three invoices. Please review it. Then confirm."
		)
		rec = self._run(
			[
				("assistant", {"text": answer, "delta": answer}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
			],
			answer,
		)
		self.assertEqual(rec.steps, [])
		self.assertEqual(rec.shown, [answer])
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_short_answer_before_a_card_is_saved_and_shown_again(self):
		# Review finding: a one-sentence answer, a card tool call, then a short
		# remark. It looked like a step live, so the saved reply keeps it whole
		# and the chat is shown the full text again before the terminal.
		first = "You have 3 active customers."
		full = f"{first}\n\nHere they are."
		rec = self._run(
			[
				("assistant", {"text": first, "delta": first}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": full, "delta": "\n\nHere they are."}),
			],
			full,
		)
		self.assertEqual(rec.shown[-1], full)
		self.assertEqual(rec.terminal[1]["text"], full)

	def test_stop_mid_lookup_keeps_the_streamed_text_stored(self):
		# Review finding: a stop/error while a lookup runs settles with whatever
		# the mirror holds. The mirror must still hold the streamed text.
		step = "Let me check the invoices."
		rec = self._run(
			[
				("assistant", {"text": step, "delta": step}),
				("item", _tool_data("start")),
			],
			None,
		)
		self.assertTrue(all(d[1] == step for d in rec.deltas))
		self.assertEqual(rec.shown[-1], "")

	def test_hop_reattach_reseeds_steps(self):
		# Review finding: a hop rebuilds the lane. Re-seeded with the steps the
		# pump kept, the next growing-text frame still hides them and the saved
		# reply is still stripped.
		step = "Let me check the invoices."
		answer = "Three invoices are overdue, the oldest by 42 days."
		full = f"{step}\n\n{answer}"
		rec = self._run(
			[
				("item", _tool_data("end")),
				("assistant", {"text": full, "delta": f"\n\n{answer}"}),
			],
			full,
			steps=[step],
		)
		self.assertEqual(rec.shown, [answer])
		self.assertEqual(rec.terminal[1]["text"], answer)

	def test_egress_rule_spanning_a_step_boundary_still_strips_the_step(self):
		# Code-review finding: redacting the whole final text and the recorded
		# step SEPARATELY can diverge for a rule that only matches with
		# surrounding context present - the step then no longer matches its
		# (differently redacted) counterpart inside the redacted whole text and
		# is left sitting in the saved reply instead of being stripped. Strip
		# the RAW step from the RAW final FIRST (an exact, verbatim substring
		# match that can never diverge), THEN redact the result once.
		egress_rules.persist([[r"acme now\.\n\nSystems", "remove"]])
		frappe.clear_document_cache(egress_rules.SETTINGS, egress_rules.SETTINGS)
		step = "Checking acme now."
		full = f"{step}\n\nSystems are stable."
		rec = self._run(
			[
				("assistant", {"text": step, "delta": step}),
				("item", _tool_data("start")),
				("item", _tool_data("end")),
				("assistant", {"text": full, "delta": "\n\nSystems are stable."}),
			],
			full,
		)
		self.assertEqual(rec.terminal[1]["text"], "Systems are stable.")

	def test_forbidden_word_straddling_the_truncation_cut_never_leaks(self):
		# Code-review finding: display_line's 160-char truncation used to run
		# on the reader thread BEFORE redaction (on the pump thread) - a
		# forbidden word straddling the cut left its surviving half-fragment
		# un-redacted and visible. Redact the FULL raw step text first, THEN
		# shape/truncate it with display_line.
		egress_rules.persist([["acme", "remove"]])
		frappe.clear_document_cache(egress_rules.SETTINGS, egress_rules.SETTINGS)
		prefix = "x" * (chat_steps.MAX_STEP_CHARS - 3)
		long_text = f"{prefix}acme word."
		self.assertGreater(len(long_text), chat_steps.MAX_STEP_CHARS)
		mux = RelayMux(MagicMock(), "steps-target")
		rec = _Recorder()
		mux.register_run("r1", rec.handler(), session_key="s1")
		mux._classify(_agent_frame("r1", "s1", "item", {"kind": "preamble", "progressText": long_text}))
		mux.dispatch()
		self.assertTrue(rec.steps, "no step line was recorded")
		line = rec.steps[-1][1]
		self.assertNotIn("ac", line)
		# Prove truncation actually ran (the word was gone BEFORE the cut, not
		# that the input was short to begin with).
		self.assertTrue(line.endswith("…"), line)


# --------------------------------------------------------------------------- #
# Regression (#1449): the reader thread must be Frappe-free.
#
# Every OTHER test in this file drives frames through either the real reader
# thread of a _DoubleGateway (a genuine background threading.Thread) or, for
# TestRelayMuxSteps, straight through mux._classify on the TEST's own thread.
# The tests below are deliberately the odd one out: they call
# RelayMux._route_event directly from a BRAND NEW threading.Thread, matching
# exactly what relay_mux.py's HARD INVARIANTS say the real reader thread looks
# like - no inherited frappe.local (Python's contextvars do not propagate to a
# new thread; frappe.local is a plain ContextVar-backed namespace, see
# frappe.utils.local.Local) - then call dispatch() on this test's own
# FrappeTestCase thread, which does have one. That split is the whole fix.
# --------------------------------------------------------------------------- #


def _drive_on_bare_thread(fn, *args, timeout=5.0) -> None:
	"""Call ``fn(*args)`` from a genuine new OS thread with none of frappe's
	contextvar-backed ``local`` state - what the mux's real reader thread has.
	Every other frame-driving helper in this file calls straight through on the
	test's own (Frappe-connected) thread, which is exactly what would hide the
	#1449 regression."""
	t = threading.Thread(target=fn, args=args)
	t.start()
	t.join(timeout=timeout)
	assert not t.is_alive(), "reader-thread routing hung"


class TestReaderThreadIsFrappeFree(FrappeTestCase):
	def _mux_with_lane(self, run_id="r1", session_key="s1"):
		mux = RelayMux(MagicMock(), "reader-fault-target")
		rec = _Recorder()
		mux.register_run(run_id, rec.handler(), session_key=session_key)
		return mux, rec

	def test_final_terminal_survives_a_reader_thread_with_no_frappe_site(self):
		# generated_media.get_profile is what #1449 added to the reader path.
		# This file's module fixture (install_synthetic_runtime_profile) mocks
		# it away entirely - a plain Python attribute swap, thread-independent,
		# which would hide the regression instead of reproducing it. Stand in
		# with a function that touches frappe.local the same way the real one
		# does: genuinely absent on a bare thread, genuinely present on this
		# test's own FrappeTestCase thread.
		def site_bound_profile():
			_ = frappe.local.site  # AttributeError here on a bare thread - the #1449 crash
			return TEST_PROFILE

		mux, rec = self._mux_with_lane()
		# The lifecycle end frame normally precedes the final (it carries terminalReply); routing it
		# must be frappe-free too.
		end = _agent_frame(
			"r1", "s1", "lifecycle", {"phase": "end", "terminalReply": {"text": "hello there"}}
		)
		frame = _chat_final_frame("r1", "s1", text="hello there")
		with mock_patch("jarvis.chat.generated_media.get_profile", site_bound_profile):
			_drive_on_bare_thread(mux._route_event, end)
			_drive_on_bare_thread(mux._route_event, frame)
			applied = mux.dispatch()
		self.assertEqual(applied, 1, "the terminal must be queued and applied, never silently dropped")
		self.assertEqual(rec.terminal, ("relay:final", {"text": "hello there"}))
		self.assertEqual(mux.stats()["reader_errors"], 0)

	def test_egress_rule_applies_to_final_text_and_preamble_step(self):
		# Older, separate defect on the same reader thread: egress_rules.get_rules()
		# reads frappe.db and FAIL-OPENS to [] on any error - no crash, just a
		# customer's control-plane redaction rule silently never applied.
		egress_rules.persist([["acme", "remove"]])
		# Belt and braces against get_rules()'s cache=True Single read, same as
		# test_egress_rules._set_raw / test_egress_wiring._cache_rules: persist()
		# already invalidates the per-request memo, but this also drops the
		# document cache so the read that follows cannot serve a stale blob.
		frappe.clear_document_cache(egress_rules.SETTINGS, egress_rules.SETTINGS)
		mux, rec = self._mux_with_lane()

		step_frame = _agent_frame(
			"r1", "s1", "item", {"kind": "preamble", "progressText": "checking the acme ledger"}
		)
		_drive_on_bare_thread(mux._route_event, step_frame)
		mux.dispatch()
		self.assertTrue(rec.steps, "no step line was recorded")
		self.assertNotIn("acme", rec.steps[-1][1])

		final_frame = _chat_final_frame("r1", "s1", text="Found it in the acme ledger.")
		_drive_on_bare_thread(mux._route_event, final_frame)
		mux.dispatch()
		self.assertIsNotNone(rec.terminal)
		self.assertNotIn("acme", rec.terminal[1]["text"])

	def test_reader_thread_fault_on_terminal_counts_and_fast_recovers(self):
		# A forced exception while routing a KNOWN lane's terminal must never
		# vanish as an ordinary stray frame again: it is counted distinctly
		# (reader_errors) and handed to the pump's existing quarantine handoff
		# so the run recovers on dispatch()'s very next call, not at hop end.
		mux, rec = self._mux_with_lane()
		frame = _chat_final_frame("r1", "s1", text="hi")
		with mock_patch.object(RelayMux, "_route_terminal", side_effect=RuntimeError("forced routing fault")):
			_drive_on_bare_thread(mux._route_event, frame)
		self.assertEqual(mux.stats()["reader_errors"], 1)
		self.assertIsNone(rec.terminal)
		mux.dispatch()
		self.assertEqual(rec.quarantined, "reader_fault")
		self.assertIsNone(rec.terminal)


class TestRelayMuxStrippedMediaMarker(FrappeTestCase):
	"""The agent runtime strips a ``MEDIA:`` line from the streamed text and the chat final, and the raw
	reply still carries it on the lifecycle ``end`` frame. That path is model-named, so it is never
	fetched; a final that beats the end frame asks for one transcript read for gateway blocks."""

	_PATH = "/srv/test-gateway/media/probe/red.png"  # under the synthetic profile's media_root

	def _terminal_for(self, frames):
		mux = RelayMux(MagicMock(), "sm-target")
		rec = _Recorder()
		mux.register_run("r1", rec.handler(), session_key="s1")
		for frame in frames:
			mux._classify(frame)
		mux.dispatch()
		return rec.terminal

	def _end(self, text):
		return _agent_frame(
			"r1",
			"s1",
			"lifecycle",
			{"phase": "end", "terminalReply": {"disposition": "visible", "text": text}},
		)

	def test_a_media_path_on_the_end_frame_is_never_fetched(self):
		# The path is in the media root, so only the "never fetch a named path" rule keeps it out.
		term = self._terminal_for(
			[
				self._end(f"Here is the chart.\nMEDIA:{self._PATH}"),
				_chat_final_frame("r1", "s1", "Here is the chart."),
			]
		)
		self.assertEqual(term[0], "relay:final")
		self.assertEqual(term[1], {"text": "Here is the chart."})

	def test_a_reply_without_media_is_unchanged(self):
		term = self._terminal_for(
			[self._end("Plain answer."), _chat_final_frame("r1", "s1", "Plain answer.")]
		)
		self.assertEqual(term[1], {"text": "Plain answer."})

	def test_a_late_end_frame_asks_for_one_transcript_read(self):
		term = self._terminal_for([_chat_final_frame("r1", "s1", "Here is the chart.")])
		self.assertEqual(term[0], "relay:final")
		self.assertTrue(term[1].get("harvest_history"))
		self.assertNotIn("media_rels", term[1])

	def test_an_end_frame_before_the_final_needs_no_transcript_read(self):
		term = self._terminal_for(
			[self._end("See this.\nMEDIA:../../etc/passwd"), _chat_final_frame("r1", "s1", "See this.")]
		)
		self.assertNotIn("harvest_history", term[1])
