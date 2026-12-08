"""Unit tests for AgentSession.relay_turn_events + set_session_model.

Mirror of test_agent_native_rpcs.py's harness: bypass __init__ via
AgentSession.__new__ and stub _recv (fed a scripted frame list; an
Exception instance in the list is raised) / _request.

relay_turn_events is the consumer half of the agent-native turn model:
token/tool streaming comes from broadcast "agent" event frames retagged
with the chat.send clientRunId == run_id; completion comes ONLY from the
run-scoped "chat" event (state final|aborted|error). agent lifecycle
frames are dropped.
"""

from frappe.tests.utils import FrappeTestCase

from jarvis.chat.agent_client import AgentSession
from jarvis.exceptions import AgentUnreachableError


def _agent_frame(run_id, stream, data):
	return {
		"type": "event",
		"event": "agent",
		"payload": {
			"runId": run_id,
			"stream": stream,
			"data": data,
		},
	}


def _chat_frame(run_id, session_key, state, **extra):
	payload = {"runId": run_id, "sessionKey": session_key, "state": state}
	payload.update(extra)
	return {"type": "event", "event": "chat", "payload": payload}


from jarvis.tests._gateway_fixtures import install_synthetic_runtime_profile


def _with_lifecycle_end(frames):
	"""Insert the run's lifecycle ``end`` frame before each chat final, as the gateway sends it (it
	always precedes the final: 20/20 measured runs on 2026.9.3 and 2026.10.6). Without it the relay
	treats the end as late and asks for a transcript read (``harvest_history``)."""
	out = []
	for f in frames:
		p = f.get("payload") if isinstance(f, dict) else None
		if isinstance(p, dict) and f.get("event") == "chat" and p.get("state") == "final":
			out.append(_agent_frame(p.get("runId"), "lifecycle", {"phase": "end"}))
		out.append(f)
	return out


def setUpModule():
	install_synthetic_runtime_profile()


class TestRelayTurnEvents(FrappeTestCase):
	def _sess(self, frames, with_end=True):
		sess = AgentSession.__new__(AgentSession)  # bypass __init__/WS
		queue = _with_lifecycle_end(frames) if with_end else list(frames)

		def fake_recv(_timeout):
			frame = queue.pop(0)
			if isinstance(frame, Exception):
				raise frame
			return frame

		sess._recv = fake_recv
		return sess

	def test_assistant_and_tool_frames_then_final_joined_text(self):
		sess = self._sess(
			[
				_agent_frame("r1", "assistant", {"text": "Hi there", "delta": "there"}),
				_agent_frame(
					"r1",
					"item",
					{
						"kind": "tool",
						"phase": "start",
						"name": "read_file",
						"toolCallId": "tc1",
					},
				),
				_chat_frame(
					"r1",
					"sk",
					"final",
					message={
						"content": [{"type": "text", "text": "Hi there"}],
					},
				),
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out[0], {"kind": "assistant", "text": "Hi there", "delta": "there"})
		self.assertEqual(
			out[1],
			{
				"kind": "tool",
				"phase": "start",
				"tool_name": "read_file",
				"tool_call_id": "tc1",
			},
		)
		self.assertEqual(out[2], {"kind": "relay:final", "text": "Hi there"})
		self.assertEqual(len(out), 3)

	def test_discards_frames_for_other_run_or_session_and_non_event_frames(self):
		# The terminals here all carry text: this test is about FILTERING, and a
		# textless final is a failed turn (#543), not a routing outcome.
		answered = {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}
		sess = self._sess(
			[
				_agent_frame("other-run", "assistant", {"text": "nope", "delta": "nope"}),
				{"type": "res", "id": "x", "ok": True},  # non-event frame
				None,  # soft-timeout / non-JSON noise
				_chat_frame("r1", "other-session", "final", message=answered),  # wrong sessionKey
				_chat_frame("other-run", "sk", "final", message=answered),  # wrong runId
				_agent_frame("r1", "assistant", {"text": "ok", "delta": "ok"}),
				_chat_frame("r1", "sk", "final", message=answered),
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(
			out,
			[
				{"kind": "assistant", "text": "ok", "delta": "ok"},
				{"kind": "relay:final", "text": "ok"},
			],
		)

	def test_agent_lifecycle_frames_never_yielded(self):
		sess = self._sess(
			[
				_agent_frame("r1", "lifecycle", {"phase": "start"}),
				_agent_frame("r1", "lifecycle", {"phase": "end"}),
				_chat_frame(
					"r1",
					"sk",
					"final",
					message={"role": "assistant", "content": [{"type": "text", "text": "done"}]},
				),
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out, [{"kind": "relay:final", "text": "done"}])

	def test_chat_delta_state_ignored(self):
		sess = self._sess(
			[
				_chat_frame("r1", "sk", "delta", message={"content": "partial"}),
				_chat_frame("r1", "sk", "delta", message={"content": "partial partial"}),
				_chat_frame("r1", "sk", "final", message={"content": "done"}),
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out, [{"kind": "relay:final", "text": "done"}])

	# NB: a `final` with no message used to be asserted here as a successful
	# relay:final with text=None. That is the #543 defect, and it now lives as
	# test_final_with_no_message_at_all_yields_relay_error below.

	def test_chat_error_state_yields_relay_error_with_message(self):
		sess = self._sess(
			[
				_chat_frame("r1", "sk", "error", errorMessage="provider timed out"),
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(
			out,
			[
				{"kind": "relay:error", "state": "error", "error": "provider timed out", "text": ""},
			],
		)

	def test_chat_aborted_state_falls_back_to_state_string(self):
		sess = self._sess([_chat_frame("r1", "sk", "aborted")])
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(
			out,
			[
				{"kind": "relay:error", "state": "aborted", "error": "aborted", "text": ""},
			],
		)

	def test_chat_aborted_state_carries_partial_text(self):
		# A genuine partial-content abort (NOT an agent-yield: the runtime did
		# emit some assistant text before the gateway killed the run) surfaces its
		# text so a caller (turn_handler) can tell it apart from an empty yield.
		sess = self._sess(
			[
				_chat_frame(
					"r1",
					"sk",
					"aborted",
					message={"role": "assistant", "content": "partial answer"},
				)
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out[0]["text"], "partial answer")

	def test_final_stop_reason_error_empty_content_yields_relay_error(self):
		# A terminal agent failure (e.g. a precheck context overflow that then
		# deletes the session) is broadcast as state="final" with an EMPTY,
		# sentinel-stripped message that keeps stopReason="error". It must NOT
		# read as a silent successful empty final; it must surface as an error
		# so the turn handler stamps the assistant row's `error` field.
		from jarvis.chat.agent_client import FAILED_FINAL_ERROR

		sess = self._sess(
			[
				_chat_frame(
					"r1",
					"sk",
					"final",
					message={"role": "assistant", "content": [], "stopReason": "error"},
				),
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(
			out,
			[{"kind": "relay:error", "state": "failed_final", "error": FAILED_FINAL_ERROR}],
		)

	def test_final_stream_error_sentinel_content_yields_relay_error(self):
		# Some agent builds leave the sentinel text block in the projected
		# final message instead of stripping it. That is still a failed turn,
		# not a real answer, so it maps to the same failed_final error rather
		# than rendering the raw sentinel as the assistant's reply.
		from jarvis.chat.agent_client import FAILED_FINAL_ERROR

		sess = self._sess(
			[
				_chat_frame(
					"r1",
					"sk",
					"final",
					message={
						"role": "assistant",
						"content": [
							{
								"type": "text",
								"text": "[assistant turn failed before producing content]",
							}
						],
					},
				),
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(
			out,
			[{"kind": "relay:error", "state": "failed_final", "error": FAILED_FINAL_ERROR}],
		)

	def test_final_empty_content_without_error_stop_reason_stays_final(self):
		# A genuinely successful turn that produced only rich outputs (no prose)
		# has empty text and a non-error stopReason. It must stay a normal
		# relay:final, never be misclassified as a failure. Since e6cc2aeca a turn that
		# ended normally with nothing to say stores the neutral line, not empty text.
		sess = self._sess(
			[
				_chat_frame(
					"r1",
					"sk",
					"final",
					message={"role": "assistant", "content": [], "stopReason": "end_turn"},
				),
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out, [{"kind": "relay:final", "text": "Okay."}])

	def test_final_with_no_message_at_all_yields_relay_error(self):
		# #543, the LIVE failure shape. the runtime's relay emitters omit ``message``
		# entirely when the turn produced no assistant text, so a failed turn
		# arrives as a bare {"state": "final"}. Both live reproductions settled
		# this way and wrote an assistant row with no content AND no error.
		# Since e6cc2aeca a bare final after a NORMAL lifecycle end is a silent turn (see
		# test_bare_final_after_a_normal_lifecycle_end_...); it is a failure when the run
		# did not end normally: a lifecycle error frame, or no ``end`` frame at all.
		from jarvis.chat.agent_client import failed_final_error

		sess = self._sess(
			[
				_agent_frame("r1", "lifecycle", {"phase": "error", "error": "provider down (503)"}),
				_chat_frame("r1", "sk", "final"),
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(
			out,
			[
				{
					"kind": "relay:error",
					"state": "failed_final",
					"error": failed_final_error("provider down (503)"),
				}
			],
		)

	def _end_frames(self):
		return [
			_agent_frame("r1", "lifecycle", {"phase": "start"}),
			_agent_frame("r1", "lifecycle", {"phase": "end"}),
		]

	def test_bare_final_after_a_normal_lifecycle_end_is_a_silent_turn_not_an_error(self):
		# The model answered with the silent token; the runtime delivers no text, so the
		# final has no message at all, wire-identical to a failure except the run ended.
		sess = self._sess(self._end_frames() + [_chat_frame("r1", "sk", "final")])
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out, [{"kind": "relay:final", "text": "Okay."}])

	def test_bare_final_after_tool_calls_and_a_normal_end_is_the_same_neutral_line(self):
		tool = {"kind": "tool", "phase": "start", "name": "get_list", "toolCallId": "c1"}
		sess = self._sess(
			[_agent_frame("r1", "item", tool)] + self._end_frames() + [_chat_frame("r1", "sk", "final")]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out[-1], {"kind": "relay:final", "text": "Okay."})

	def test_the_silent_token_as_text_is_never_shown(self):
		for token in ("NO_REPLY", " no_reply\n"):
			with self.subTest(token=token):
				sess = self._sess(
					[_chat_frame("r1", "sk", "final", message={"content": [{"type": "text", "text": token}]})]
				)
				out = list(sess.relay_turn_events("sk", "r1"))
				self.assertEqual(out, [{"kind": "relay:final", "text": "Okay."}])

	def test_a_token_line_next_to_an_answer_is_cut_and_the_answer_stays(self):
		text = "Done.\nNO_REPLY"
		sess = self._sess(
			[_chat_frame("r1", "sk", "final", message={"content": [{"type": "text", "text": text}]})]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out, [{"kind": "relay:final", "text": "Done."}])

	def test_a_bare_final_after_a_lifecycle_error_is_still_a_failure(self):
		from jarvis.chat.agent_client import failed_final_error

		sess = self._sess(
			[
				_agent_frame("r1", "lifecycle", {"phase": "error", "error": "provider down (503)"}),
				_agent_frame("r1", "lifecycle", {"phase": "end"}),
				_chat_frame("r1", "sk", "final"),
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(
			out,
			[
				{
					"kind": "relay:error",
					"state": "failed_final",
					"error": failed_final_error("provider down (503)"),
				}
			],
		)

	def test_an_error_stop_reason_is_a_failure_even_after_a_normal_end(self):
		from jarvis.chat.agent_client import FAILED_FINAL_ERROR

		sess = self._sess(self._end_frames() + [_chat_frame("r1", "sk", "final", stopReason="error")])
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out, [{"kind": "relay:error", "state": "failed_final", "error": FAILED_FINAL_ERROR}])

	def test_an_aborted_run_and_an_error_state_keep_their_errors(self):
		sess = self._sess(self._end_frames() + [_chat_frame("r1", "sk", "final", stopReason="aborted")])
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out, [{"kind": "relay:error", "state": "aborted", "text": ""}])
		sess = self._sess([_chat_frame("r1", "sk", "error", errorMessage="boom")])
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out[0]["state"], "error")

	def test_final_top_level_stop_reason_error_yields_relay_error(self):
		# The same emitters put ``stopReason`` at the TOP LEVEL of the chat
		# payload, NOT inside ``message`` - reading it only from the message is
		# what made the original guard dead code on the live wire.
		from jarvis.chat.agent_client import FAILED_FINAL_ERROR

		sess = self._sess([_chat_frame("r1", "sk", "final", stopReason="error")])
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(
			out,
			[{"kind": "relay:error", "state": "failed_final", "error": FAILED_FINAL_ERROR}],
		)

	def test_final_top_level_stop_reason_aborted_is_a_yield_not_a_failure(self):
		# Corrected wire shape (verified live, 2026.9.3): the image/video/music
		# tools' background-detach yield ends through a `final` whose
		# stopReason is "aborted" (never "error"), sometimes with `message`
		# omitted entirely - the SAME shape #543's failed-final guard covers,
		# but this one must route into the yield-wait, not FAILED_FINAL_ERROR.
		sess = self._sess([_chat_frame("r1", "sk", "final", stopReason="aborted")])
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out, [{"kind": "relay:error", "state": "aborted", "text": ""}])

	def test_final_nested_message_stop_reason_aborted_is_a_yield(self):
		# The transcript-projected shape: no top-level stopReason, only nested.
		sess = self._sess(
			[
				_chat_frame(
					"r1",
					"sk",
					"final",
					message={"content": [{"type": "text", "text": ""}], "stopReason": "aborted"},
				)
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out, [{"kind": "relay:error", "state": "aborted", "text": ""}])

	def test_final_real_text_beats_a_stray_aborted_stop_reason(self):
		sess = self._sess(
			[
				_chat_frame(
					"r1",
					"sk",
					"final",
					stopReason="aborted",
					message={"content": [{"type": "text", "text": "a real answer"}]},
				)
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out, [{"kind": "relay:final", "text": "a real answer"}])

	def test_bare_final_after_media_tool_start_is_a_yield(self):
		# Corrected AGAIN (live e2e): the gateway settles a yielded run with NO
		# message and NO stopReason at all when it produced no visible reply -
		# wire-identical to a genuine failed_final. The only tell is whether a
		# media-generation tool started during this run.
		sess = self._sess(
			[
				_agent_frame(
					"r1",
					"item",
					{"kind": "tool", "phase": "start", "name": "image_generate", "toolCallId": "c1"},
				),
				_chat_frame("r1", "sk", "final"),
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out[-1], {"kind": "relay:error", "state": "aborted", "text": ""})

	def test_bare_final_with_no_media_tool_is_never_a_yield(self):
		# A non-media tool does not make a bare final a yield: a failed run stays failed_final
		# (a normal end is the silent "Okay." line since e6cc2aeca).
		from jarvis.chat.agent_client import failed_final_error

		sess = self._sess(
			[
				_agent_frame(
					"r1", "item", {"kind": "tool", "phase": "start", "name": "get_list", "toolCallId": "c1"}
				),
				_agent_frame("r1", "lifecycle", {"phase": "error", "error": "provider down (503)"}),
				_chat_frame("r1", "sk", "final"),
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(
			out[-1],
			{
				"kind": "relay:error",
				"state": "failed_final",
				"error": failed_final_error("provider down (503)"),
			},
		)

	def test_failed_final_names_the_provider_reason_from_the_lifecycle_frame(self):
		# The lifecycle error frame is the ONLY place the runtime names the failure.
		# It is dropped from the terminal path (the chat event stays the single
		# terminal) but kept, so the customer is told what to fix.
		detail = (
			"Google Generative AI API error (429): You exceeded your current quota, "
			"please check your plan and billing details."
		)
		sess = self._sess(
			[
				_agent_frame("r1", "lifecycle", {"phase": "error", "error": detail}),
				_chat_frame("r1", "sk", "final"),
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(len(out), 1)
		self.assertEqual(out[0]["state"], "failed_final")
		self.assertIn("429", out[0]["error"])
		self.assertIn("quota", out[0]["error"])

	def test_failed_final_detail_that_would_reroute_falls_back_to_generic_copy(self):
		# turn_handler parks a relay:error mentioning "context overflow" for
		# snapshot recovery. That never lands for a TERMINAL failed final, so a
		# provider detail carrying the marker must not steer control flow - the
		# generic copy is used instead and the turn stays terminal.
		from jarvis.chat.agent_client import FAILED_FINAL_ERROR

		sess = self._sess(
			[
				_agent_frame(
					"r1",
					"lifecycle",
					{"phase": "error", "error": "Context overflow: prompt too large for the model"},
				),
				_chat_frame("r1", "sk", "final"),
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out[0]["error"], FAILED_FINAL_ERROR)

	def test_lifecycle_error_then_a_real_answer_stays_a_relay_final(self):
		# The runtime emits a lifecycle error per FAILED candidate and then fails
		# over. A turn the fallback model rescued must keep its answer.
		sess = self._sess(
			[
				_agent_frame("r1", "lifecycle", {"phase": "error", "error": "rate limited"}),
				_chat_frame(
					"r1",
					"sk",
					"final",
					message={"role": "assistant", "content": [{"type": "text", "text": "PONG"}]},
				),
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out, [{"kind": "relay:final", "text": "PONG"}])

	def test_final_real_text_with_error_stop_reason_keeps_the_answer(self):
		# A partial answer that also flagged an error must NOT be hidden behind
		# an error bubble: the streamed reply wins and stays a relay:final.
		sess = self._sess(
			[
				_chat_frame(
					"r1",
					"sk",
					"final",
					message={
						"role": "assistant",
						"content": [{"type": "text", "text": "here is the partial answer"}],
						"stopReason": "error",
					},
				),
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out, [{"kind": "relay:final", "text": "here is the partial answer"}])

	def test_transport_drop_yields_interrupted_transport_and_does_not_raise(self):
		sess = self._sess([AgentUnreachableError("ws closed mid-stream")])
		# The generator swallows the exception, so the pool's
		# discard-on-exception contract never fires; the consumer must close
		# the dead WS itself so the pool healthcheck evicts it instead of
		# handing the corpse to the next turn.
		closed = []
		sess.close = lambda: closed.append(True)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(len(out), 1)
		self.assertEqual(out[0]["kind"], "relay:interrupted")
		self.assertEqual(out[0]["reason"], "transport")
		self.assertIn("ws closed mid-stream", out[0]["detail"])
		self.assertEqual(closed, [True])

	def test_deadline_yields_interrupted_deadline_on_stalling_recv(self):
		sess = AgentSession.__new__(AgentSession)

		def stalling_recv(_timeout):
			import time

			time.sleep(0.05)
			return None

		sess._recv = stalling_recv
		out = list(sess.relay_turn_events("sk", "r1", soft_deadline_s=0.01))
		self.assertEqual(out, [{"kind": "relay:interrupted", "reason": "deadline"}])


class TestRelayYieldContinuation(FrappeTestCase):
	"""``AgentSession.relay_yield_continuation`` — the agent-yield wait: after
	an image/video/music tool's unconditional background-detach abort (empty
	``state=="aborted"``), wait for the deferred tool's follow-up ``chat``
	terminal on the SAME session_key under a FRESH (unknown ahead of time)
	runId."""

	def _sess(self, frames):
		"""Like TestRelayTurnEvents._sess, but returns None (soft-timeout, the
		real ``_recv`` contract) once the scripted queue is exhausted instead of
		raising - relay_yield_continuation POLLS past a non-matching frame all
		the way to its deadline, so a test with no eventual match must not blow
		up on an empty queue."""
		sess = AgentSession.__new__(AgentSession)
		queue = list(frames)

		def fake_recv(_timeout):
			if not queue:
				return None
			frame = queue.pop(0)
			if isinstance(frame, Exception):
				raise frame
			return frame

		sess._recv = fake_recv
		return sess

	def test_final_on_fresh_run_id_is_consumed(self):
		# The continuation posts under a DIFFERENT runId than the one that
		# yielded - matched purely on session_key.
		sess = self._sess(
			[
				_chat_frame(
					"image_generate:abc", "sk", "final", message={"role": "assistant", "content": "done"}
				)
			]
		)
		out = sess.relay_yield_continuation("sk", soft_deadline_s=5)
		self.assertEqual(out, {"kind": "relay:final", "text": "done", "yield_continuation": True})

	def test_final_strips_embedded_media_path_without_a_fetch_target(self):
		from jarvis.tests._gateway_fixtures import TEST_PROFILE

		path = TEST_PROFILE.media_root + "tool-image-generation/x---abcd1234.png"
		sess = self._sess(
			[
				_chat_frame(
					"image_generate:abc",
					"sk",
					"final",
					message={"role": "assistant", "content": f"Here it is.\nAttachment: {path}"},
				)
			]
		)
		out = sess.relay_yield_continuation("sk", soft_deadline_s=5)
		self.assertEqual(out["kind"], "relay:final")
		self.assertEqual(out["text"], "Here it is.")
		# OD-10: the path is stripped from the text but never handed on for a fetch
		self.assertNotIn("media_rels", out)
		self.assertNotIn(path, out["text"])
		self.assertNotIn("/home/node", out["text"])

	def test_different_session_key_never_consumed(self):
		# A final on a DIFFERENT session_key must never be adopted - it belongs to
		# another conversation entirely.
		sess = self._sess(
			[
				_chat_frame(
					"image_generate:abc",
					"other-sk",
					"final",
					message={"role": "assistant", "content": "nope"},
				),
			]
		)
		out = sess.relay_yield_continuation("sk", soft_deadline_s=0.05)
		self.assertEqual(out, {"kind": "relay:interrupted", "reason": "deadline"})

	def test_aborted_or_error_on_fresh_run_id_yields_relay_error(self):
		sess = self._sess([_chat_frame("image_generate:abc", "sk", "aborted")])
		out = sess.relay_yield_continuation("sk", soft_deadline_s=5)
		self.assertEqual(out, {"kind": "relay:error", "state": "aborted", "error": "aborted", "text": ""})

	def test_deadline_yields_interrupted_deadline(self):
		sess = AgentSession.__new__(AgentSession)
		sess._recv = lambda _timeout: None
		out = sess.relay_yield_continuation("sk", soft_deadline_s=0.01)
		self.assertEqual(out, {"kind": "relay:interrupted", "reason": "deadline"})

	def test_cancel_check_interrupts_immediately(self):
		# A Stop pressed mid-wait: no frame will ever tell this loop to give up
		# (the dead original runId posts nothing more), so cancel_check is polled
		# directly - and wins even with a long soft_deadline_s.
		sess = AgentSession.__new__(AgentSession)
		sess._recv = lambda _timeout: (_ for _ in ()).throw(AssertionError("must not recv"))
		out = sess.relay_yield_continuation("sk", soft_deadline_s=60, cancel_check=lambda: True)
		self.assertEqual(out, {"kind": "relay:interrupted", "reason": "cancelled"})

	def test_transport_drop_yields_interrupted_transport(self):
		sess = self._sess([AgentUnreachableError("ws closed")])
		closed = []
		sess.close = lambda: closed.append(True)
		out = sess.relay_yield_continuation("sk", soft_deadline_s=5)
		self.assertEqual(out["kind"], "relay:interrupted")
		self.assertEqual(out["reason"], "transport")
		self.assertEqual(closed, [True])

	def test_non_chat_frames_are_ignored_while_waiting(self):
		sess = self._sess(
			[
				_agent_frame("image_generate:abc", "assistant", {"text": "partial", "delta": "partial"}),
				_chat_frame(
					"image_generate:abc",
					"sk",
					"final",
					message={"role": "assistant", "content": "final answer"},
				),
			]
		)
		out = sess.relay_yield_continuation("sk", soft_deadline_s=5)
		self.assertEqual(out, {"kind": "relay:final", "text": "final answer", "yield_continuation": True})


_IMG_URL = "/api/chat/media/outgoing/sk-enc/12345678-1234-1234-1234-123456789012/full.png"


class TestChatFinalMediaUrls(FrappeTestCase):
	"""The gateway attaches a generated image/video/audio/document as a CONTENT
	BLOCK on the final chat message (buildManagedMediaBlock), not text. Both
	transports must extract + carry these through as media_urls."""

	def test_image_block_extracted(self):
		from jarvis.chat.agent_client import _chat_final_media_urls

		payload = {
			"message": {
				"content": [
					{"type": "text", "text": "Here it is."},
					{"type": "image", "url": _IMG_URL, "mimeType": "image/png"},
				]
			}
		}
		self.assertEqual(_chat_final_media_urls(payload), [{"url": _IMG_URL, "mime_type": "image/png"}])

	def test_audio_block_extracted(self):
		from jarvis.chat.agent_client import _chat_final_media_urls

		url = "/api/chat/media/outgoing/sk/12345678-1234-1234-1234-123456789012/full.mp3"
		payload = {"message": {"content": [{"type": "audio", "url": url, "mimeType": "audio/mpeg"}]}}
		self.assertEqual(_chat_final_media_urls(payload), [{"url": url, "mime_type": "audio/mpeg"}])

	def test_attachment_block_extracted(self):
		from jarvis.chat.agent_client import _chat_final_media_urls

		url = "/api/chat/media/outgoing/sk/12345678-1234-1234-1234-123456789012/full.pdf"
		payload = {
			"message": {
				"content": [{"type": "attachment", "attachment": {"url": url, "mimeType": "application/pdf"}}]
			}
		}
		self.assertEqual(_chat_final_media_urls(payload), [{"url": url, "mime_type": "application/pdf"}])

	def test_absolute_url_rejected(self):
		from jarvis.chat.agent_client import _chat_final_media_urls

		payload = {"message": {"content": [{"type": "image", "url": "https://evil.example" + _IMG_URL}]}}
		self.assertEqual(_chat_final_media_urls(payload), [])

	def test_traversal_rejected(self):
		from jarvis.chat.agent_client import _chat_final_media_urls

		payload = {
			"message": {
				"content": [{"type": "image", "url": "/api/chat/media/outgoing/../../etc/passwd/full.png"}]
			}
		}
		self.assertEqual(_chat_final_media_urls(payload), [])

	def test_other_prefix_rejected(self):
		from jarvis.chat.agent_client import _chat_final_media_urls

		payload = {"message": {"content": [{"type": "image", "url": "/other/prefix/1234/full.png"}]}}
		self.assertEqual(_chat_final_media_urls(payload), [])

	def test_no_url_content_yields_nothing(self):
		from jarvis.chat.agent_client import _chat_final_media_urls

		self.assertEqual(
			_chat_final_media_urls({"message": {"content": [{"type": "text", "text": "hi"}]}}), []
		)
		self.assertEqual(_chat_final_media_urls({}), [])

	def test_relay_turn_events_carries_media_urls_on_final(self):
		sess = self._sess(
			[
				_chat_frame(
					"r1",
					"sk",
					"final",
					message={
						"content": [
							{"type": "text", "text": "Here it is."},
							{"type": "image", "url": _IMG_URL, "mimeType": "image/png"},
						]
					},
				)
			]
		)
		out = list(sess.relay_turn_events("sk", "r1"))
		self.assertEqual(out[-1]["media_urls"], [{"url": _IMG_URL, "mime_type": "image/png"}])

	def _sess(self, frames):
		sess = AgentSession.__new__(AgentSession)
		queue = list(frames)

		def fake_recv(_timeout):
			frame = queue.pop(0)
			if isinstance(frame, Exception):
				raise frame
			return frame

		sess._recv = fake_recv
		return sess


class TestSetSessionModel(FrappeTestCase):
	def _capture(self, *args, **kwargs):
		sess = AgentSession.__new__(AgentSession)
		captured = {}

		def fake_request(method, params, *, timeout_s):
			captured["method"] = method
			captured["params"] = params
			return {"ok": True, "payload": {}}

		sess._request = fake_request
		sess.set_session_model(*args, **kwargs)
		return captured

	def test_sends_exact_sessions_patch_params(self):
		captured = self._capture("sk", "openai/gpt-4o")
		self.assertEqual(captured["method"], "sessions.patch")
		self.assertEqual(captured["params"], {"key": "sk", "model": "openai/gpt-4o"})

	def test_none_sends_an_explicit_null_to_reset_the_session(self):
		"""None must reach the gateway as ``"model": null`` -- PRESENT, not omitted.

		agent only clears a session's modelOverride when it actually sees
		``model: null`` (its isDefault branch). Dropping the key instead would leave a
		stale pin live -- the jarvis#299 bug -- and would leave the session overridden,
		which is what disables the fallback chain.

		This asserts only what we put ON THE WIRE. It stubs _request, so it cannot see
		gateway schema validation: an earlier attempt to add a ``modelOverrideSource``
		field passed a test shaped exactly like this one and was rejected live with
		INVALID_REQUEST. Payload-shape changes need a real container to verify.
		"""
		captured = self._capture("sk", None)
		self.assertIn("model", captured["params"], "the key must be PRESENT, not dropped")
		self.assertEqual(captured["params"], {"key": "sk", "model": None})


class TestRelayStrippedMediaMarker(FrappeTestCase):
	"""Direct relay path: a MEDIA: line on the lifecycle end frame is model-named and never fetched; a
	final that beats the end frame asks for one transcript read for gateway blocks."""

	_PATH = "/srv/test-gateway/media/probe/red.png"  # under the synthetic profile's media_root

	def _sess(self, frames):
		return TestRelayTurnEvents._sess(self, frames, with_end=False)

	def _final(self, text):
		return _chat_frame("r1", "sk", "final", message={"content": [{"type": "text", "text": text}]})

	def test_a_media_path_on_the_end_frame_is_never_fetched(self):
		# A path names no session: media reaches the bench only as a session-checked block.
		end = _agent_frame(
			"r1", "lifecycle", {"phase": "end", "terminalReply": {"text": f"Chart.\nMEDIA:{self._PATH}"}}
		)
		out = list(self._sess([end, self._final("Chart.")]).relay_turn_events("sk", "r1"))
		self.assertEqual(out[-1], {"kind": "relay:final", "text": "Chart."})

	def test_a_late_end_frame_asks_for_one_transcript_read(self):
		out = list(self._sess([self._final("Chart.")]).relay_turn_events("sk", "r1"))
		self.assertEqual(out[-1], {"kind": "relay:final", "text": "Chart.", "harvest_history": True})
