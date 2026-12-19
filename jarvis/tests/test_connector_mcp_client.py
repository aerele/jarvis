"""Unit tests for ``jarvis.connectors.mcp_client`` - the synchronous MCP
Streamable-HTTP client. Plain ``unittest`` (no bench): the SSRF/transport seam
``ssrf.open_pinned_request`` is mocked, so no socket is ever opened. Covers SSE
frame parsing, JSON vs SSE response paths, session-id + protocol-version header
wiring, version-negotiation rejection, and the 404 session-expiry retry.
"""

from __future__ import annotations

import json
import unittest
from unittest import mock

import requests

from jarvis.connectors import mcp_client


class _FakeResp:
	def __init__(self, status=200, headers=None, chunks=None):
		self.status = status
		self.headers = headers or {}
		self._chunks = chunks or []

	def stream(self, amt=8192, decode_content=True):
		yield from self._chunks

	def close(self):
		pass


def _json_resp(obj, status=200, headers=None):
	h = {"Content-Type": "application/json"}
	h.update(headers or {})
	return _FakeResp(status, h, [json.dumps(obj).encode("utf-8")])


def _sse_resp(frames, status=200, headers=None):
	h = {"Content-Type": "text/event-stream"}
	h.update(headers or {})
	chunks = [f.encode("utf-8") for f in frames]
	return _FakeResp(status, h, chunks)


class _Seam:
	"""Scriptable stand-in for ``ssrf.open_pinned_request``: pops the next
	response per call and records the headers/body it was called with. When the
	script is exhausted it returns a 405 (used by best-effort session DELETE)."""

	def __init__(self, responses):
		self._responses = list(responses)
		self.calls = []

	def __call__(
		self,
		url,
		*,
		method,
		headers,
		body,
		connect_timeout,
		read_timeout,
		egress_allowed,
		deadline=None,
		clock=None,
	):
		self.calls.append(
			{"url": url, "method": method, "headers": dict(headers), "body": body, "deadline": deadline}
		)
		resp = self._responses.pop(0) if self._responses else _FakeResp(405)
		return resp, mock.MagicMock(), url

	def request_calls(self):
		# Calls that carried a JSON-RPC body (i.e. not the DELETE teardown).
		return [c for c in self.calls if c["body"]]


class TestSseParsing(unittest.TestCase):
	def test_multiline_data_is_joined(self):
		raw = b'data: {"a":\ndata: 1}\n\n'
		self.assertEqual(list(mcp_client.iter_sse_messages(raw)), [{"a": 1}])

	def test_comments_and_other_fields_ignored(self):
		raw = b': keep-alive\nevent: message\nid: 42\ndata: {"x":true}\n\n'
		self.assertEqual(list(mcp_client.iter_sse_messages(raw)), [{"x": True}])

	def test_non_json_data_is_skipped(self):
		raw = b'data: not json\n\ndata: {"ok":1}\n\n'
		self.assertEqual(list(mcp_client.iter_sse_messages(raw)), [{"ok": 1}])

	def test_multiple_events(self):
		raw = b'data: {"n":1}\n\ndata: {"n":2}\n\n'
		self.assertEqual([m["n"] for m in mcp_client.iter_sse_messages(raw)], [1, 2])


class TestResponseMatching(unittest.TestCase):
	def test_notification_is_not_a_response(self):
		self.assertFalse(mcp_client._matches_response({"jsonrpc": "2.0", "method": "notifications/x"}, 1))

	def test_server_request_is_not_a_response(self):
		self.assertFalse(mcp_client._matches_response({"jsonrpc": "2.0", "id": 1, "method": "sampling/x"}, 1))

	def test_matching_id_with_result(self):
		self.assertTrue(mcp_client._matches_response({"jsonrpc": "2.0", "id": 2, "result": {}}, 2))

	def test_wrong_id_is_not_matched(self):
		self.assertFalse(mcp_client._matches_response({"jsonrpc": "2.0", "id": 9, "result": {}}, 2))

	def test_null_id_error_is_the_reply_to_our_request(self):
		# JSON-RPC 2.0 allows a null id on an error the server could not tie to a
		# request id (Mailchimp Transactional answers a bad key this way).
		msg = {"jsonrpc": "2.0", "error": {"code": -32001, "message": "Invalid API key"}, "id": None}
		self.assertTrue(mcp_client._matches_response(msg, 1))

	def test_null_id_result_is_not_matched(self):
		self.assertFalse(mcp_client._matches_response({"jsonrpc": "2.0", "id": None, "result": {}}, 1))

	def test_null_id_error_alongside_a_result_is_not_matched(self):
		msg = {"jsonrpc": "2.0", "id": None, "result": {}, "error": {"code": 1, "message": "x"}}
		self.assertFalse(mcp_client._matches_response(msg, 1))

	def test_null_id_server_request_is_not_matched(self):
		msg = {"jsonrpc": "2.0", "id": None, "method": "x", "error": {"code": 1, "message": "x"}}
		self.assertFalse(mcp_client._matches_response(msg, 1))

	def test_error_without_an_id_key_is_not_matched(self):
		self.assertFalse(mcp_client._matches_response({"jsonrpc": "2.0", "error": {"code": 1}}, 1))

	def test_wrong_non_null_id_error_is_not_matched(self):
		msg = {"jsonrpc": "2.0", "id": 9, "error": {"code": -32001, "message": "x"}}
		self.assertFalse(mcp_client._matches_response(msg, 2))


def _null_id_error(message="Invalid API key"):
	return {"jsonrpc": "2.0", "error": {"code": -32001, "message": message}, "id": None}


class TestNullIdErrorReply(unittest.TestCase):
	"""A server that refuses the key before reading the body answers every POST
	with HTTP 200 and a null-id JSON-RPC error. That must read as the server's own
	error, not as a transport fault."""

	def test_probe_raises_the_servers_error_as_an_rpc_error(self):
		# server/discover gets the error, era detection falls back to initialize,
		# which gets the same error: that one is what the person reads.
		seam = _Seam([_json_resp(_null_id_error()), _json_resp(_null_id_error())])
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			with self.assertRaises(mcp_client.McpError) as ctx:
				mcp_client.probe("https://api.example.com/mcp", "bad-key")
		self.assertEqual(ctx.exception.kind, mcp_client.ERR_RPC)
		self.assertEqual(ctx.exception.code, -32001)
		self.assertEqual(str(ctx.exception), "Invalid API key")

	def test_null_id_error_on_an_sse_stream_is_returned_not_skipped(self):
		frame = "data: " + json.dumps(_null_id_error()) + "\n\n"
		seam = _Seam([_sse_resp([frame]), _sse_resp([frame])])
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			with self.assertRaises(mcp_client.McpError) as ctx:
				mcp_client.probe("https://api.example.com/mcp", "bad-key")
		self.assertEqual(ctx.exception.kind, mcp_client.ERR_RPC)
		self.assertEqual(str(ctx.exception), "Invalid API key")


LEGACY = "2025-06-18"
MODERN = mcp_client.MODERN_PROTOCOL_VERSION
# A Google Workspace approval request (developers.google.com/workspace/guides/mcp-elicitation).
_INPUT_REQUIRED = {
	"resultType": "input_required",
	"inputRequests": {
		"approval_choice": {
			"method": "elicitation/create",
			"params": {
				"mode": "form",
				"message": "Send this email?",
				"requestedSchema": {
					"type": "object",
					"properties": {
						"approval_choice": {
							"type": "string",
							"enum": ["ALLOW_ONCE", "ALLOW_TOOL_ALWAYS", "DENY_ONCE"],
						}
					},
				},
			},
		}
	},
	"requestState": "opaque-state",
}


def _init_ok(session_id="sess-123", version="2025-06-18", request_id=1):
	return _json_resp(
		{
			"jsonrpc": "2.0",
			"id": request_id,
			"result": {
				"protocolVersion": version,
				"capabilities": {},
				"serverInfo": {"name": "s", "version": "1"},
			},
		},
		headers={"Mcp-Session-Id": session_id},
	)


def _initialized_202():
	return _FakeResp(202, {})


class TestSessionFlow(unittest.TestCase):
	def test_fetch_tools_echoes_session_and_protocol_headers(self):
		seam = _Seam(
			[
				_init_ok(),
				_initialized_202(),
				_json_resp(
					{"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "get_x", "inputSchema": {}}]}}
				),
			]
		)
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			tools = mcp_client.fetch_tools(
				"https://api.example.com/mcp", "PAT-TOKEN", protocol_version=LEGACY
			)
		self.assertEqual(tools, [{"name": "get_x", "inputSchema": {}}])

		reqs = seam.request_calls()
		# initialize carries Authorization but NOT the protocol header (no version yet)
		self.assertEqual(reqs[0]["headers"].get("Authorization"), "Bearer PAT-TOKEN")
		self.assertNotIn("MCP-Protocol-Version", reqs[0]["headers"])
		self.assertIn("application/json", reqs[0]["headers"]["Accept"])
		self.assertIn("text/event-stream", reqs[0]["headers"]["Accept"])
		# every request after initialize echoes session id + negotiated version
		for c in reqs[1:]:
			self.assertEqual(c["headers"].get("Mcp-Session-Id"), "sess-123")
			self.assertEqual(c["headers"].get("MCP-Protocol-Version"), "2025-06-18")

	def test_paginated_tools_list(self):
		seam = _Seam(
			[
				_init_ok(),
				_initialized_202(),
				_json_resp(
					{"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "a"}], "nextCursor": "c1"}}
				),
				_json_resp({"jsonrpc": "2.0", "id": 3, "result": {"tools": [{"name": "b"}]}}),
			]
		)
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			tools = mcp_client.fetch_tools("https://api.example.com/mcp", None, protocol_version=LEGACY)
		self.assertEqual([t["name"] for t in tools], ["a", "b"])

	def test_call_tool_over_sse(self):
		seam = _Seam(
			[
				_init_ok(),
				_initialized_202(),
				_sse_resp(
					[
						"data: "
						+ json.dumps(
							{
								"jsonrpc": "2.0",
								"id": 2,
								"result": {"content": [{"type": "text", "text": "hi"}], "isError": False},
							}
						)
						+ "\n\n"
					]
				),
			]
		)
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			result = mcp_client.run_tool(
				"https://api.example.com/mcp", "t", "get_x", {"q": 1}, protocol_version=LEGACY
			)
		self.assertEqual(result["content"][0]["text"], "hi")

	def test_unsupported_protocol_version_rejected(self):
		seam = _Seam([_init_ok(version="1999-01-01"), _initialized_202()])
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			with self.assertRaises(mcp_client.McpError) as cm:
				mcp_client.fetch_tools("https://api.example.com/mcp", None, protocol_version=LEGACY)
		self.assertEqual(cm.exception.kind, mcp_client.ERR_PROTOCOL)

	def test_json_rpc_error_raises_rpc_kind(self):
		seam = _Seam(
			[
				_init_ok(),
				_initialized_202(),
				_json_resp({"jsonrpc": "2.0", "id": 2, "error": {"code": -32602, "message": "Unknown tool"}}),
			]
		)
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			with self.assertRaises(mcp_client.McpError) as cm:
				mcp_client.run_tool("https://api.example.com/mcp", None, "nope", {}, protocol_version=LEGACY)
		self.assertEqual(cm.exception.kind, mcp_client.ERR_RPC)
		self.assertEqual(cm.exception.code, -32602)

	def test_404_session_expiry_triggers_one_retry(self):
		# First session: init OK, initialized, then tools/call 404 (expired).
		# Retry: fresh init, initialized, tools/call success.
		seam = _Seam(
			[
				_init_ok(session_id="s1"),
				_initialized_202(),
				_FakeResp(404, {"Content-Type": "application/json"}, [b"{}"]),
				_init_ok(session_id="s2"),
				_initialized_202(),
				_json_resp(
					{"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": "ok"}]}}
				),
			]
		)
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			result = mcp_client.run_tool(
				"https://api.example.com/mcp", None, "get_x", {}, protocol_version=LEGACY
			)
		self.assertEqual(result["content"][0]["text"], "ok")

	def test_http_500_raises_http_kind_with_code(self):
		seam = _Seam(
			[
				_init_ok(),
				_initialized_202(),
				_FakeResp(503, {"Content-Type": "application/json"}, [b"{}"]),
			]
		)
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			with self.assertRaises(mcp_client.McpError) as cm:
				mcp_client.run_tool("https://api.example.com/mcp", None, "get_x", {}, protocol_version=LEGACY)
		self.assertEqual(cm.exception.kind, mcp_client.ERR_HTTP)
		self.assertEqual(cm.exception.code, 503)

	def test_total_timeout_budget_trips(self):
		# A clock that jumps past the budget once the session is under way. An
		# infinite generator (0 for the first few calls, then 100) is robust to the
		# exact number of clock reads (_run_session now reads it too, to span the
		# retry deadline).
		def _ticks():
			for _ in range(4):
				yield 0.0
			while True:
				yield 100.0

		gen = _ticks()
		seam = _Seam([_init_ok(), _initialized_202()])
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			with self.assertRaises(mcp_client.McpError) as cm:
				mcp_client.fetch_tools(
					"https://api.example.com/mcp",
					None,
					total_timeout=5.0,
					clock=lambda: next(gen),
					protocol_version=LEGACY,
				)
		self.assertEqual(cm.exception.kind, mcp_client.ERR_TRANSPORT)

	def test_session_expired_retry_carries_remaining_budget(self):
		# A naive retry gave the second session a fresh full total_timeout, so a
		# slow first session + retry could reach ~2x the budget (past the plugin's
		# 30s AbortController). A single deadline must span both attempts: the retry
		# gets only what remained, never a second full budget.
		constructed_budgets: list[float] = []
		t = {"now": 1000.0}

		class _FakeClient:
			def __init__(self, base_url, token, **kw):
				constructed_budgets.append(kw.get("total_timeout"))
				self._first = len(constructed_budgets) == 1

			era = "legacy"
			negotiated_version = "2025-06-18"
			tools_ttl_ms = None
			server_capabilities = {}

			def connect(self):
				# Each session burns 5s of wall-clock before its op runs.
				t["now"] += 5.0

			def list_tools(self, **kw):
				if self._first:
					raise mcp_client.McpError("expired", kind=mcp_client.ERR_SESSION_EXPIRED)
				return [{"name": "x"}]

			def close(self):
				pass

		with mock.patch.object(mcp_client, "McpClient", _FakeClient):
			tools = mcp_client.fetch_tools(
				"https://api.example.com/mcp", None, total_timeout=20.0, clock=lambda: t["now"]
			)
		self.assertEqual(tools, [{"name": "x"}])
		self.assertEqual(len(constructed_budgets), 2)
		self.assertAlmostEqual(constructed_budgets[0], 20.0)
		# First session burned 5s, so the retry gets ~15s, not another full 20s.
		self.assertAlmostEqual(constructed_budgets[1], 15.0)
		self.assertLess(constructed_budgets[1], constructed_budgets[0])

	def test_session_expired_not_retried_when_budget_exhausted(self):
		# If the first session used up the whole budget, the expired-session retry
		# must NOT fire (it would add a fresh call past the deadline); the original
		# session_expired error surfaces instead.
		t = {"now": 1000.0}

		class _FakeClient:
			def __init__(self, base_url, token, **kw):
				pass

			era = "legacy"
			negotiated_version = "2025-06-18"
			tools_ttl_ms = None
			server_capabilities = {}

			def connect(self):
				t["now"] += 25.0  # blow the whole 20s budget

			def list_tools(self, **kw):
				raise mcp_client.McpError("expired", kind=mcp_client.ERR_SESSION_EXPIRED)

			def close(self):
				pass

		with mock.patch.object(mcp_client, "McpClient", _FakeClient):
			with self.assertRaises(mcp_client.McpError) as cm:
				mcp_client.fetch_tools(
					"https://api.example.com/mcp", None, total_timeout=20.0, clock=lambda: t["now"]
				)
		self.assertEqual(cm.exception.kind, mcp_client.ERR_SESSION_EXPIRED)


class _Sock:
	def __init__(self):
		self.timeouts: list[float] = []

	def settimeout(self, value):
		self.timeouts.append(value)


class _Conn:
	def __init__(self):
		self.sock = _Sock()


class _DripResp:
	"""A slow-drip response: one byte per ``read1``, each read costing ``step``
	seconds of the shared fake clock. ``stream`` must NEVER be reached while
	``read1`` is present - the whole point of the port is to stop using it."""

	def __init__(self, now: list[float], step: float, total_bytes: int = 10_000):
		self._now = now
		self._step = step
		self._left = total_bytes
		self.connection = _Conn()

	def read1(self, amt=-1, decode_content=None):
		if self._left <= 0:
			return b""
		self._left -= 1
		self._now[0] += self._step
		return b"x"

	def stream(self, amt=8192, decode_content=True):  # pragma: no cover - must not run
		raise AssertionError("stream() used although read1 is available")

	def close(self):
		pass


class TestBodyDripBoundedByBudget(unittest.TestCase):
	"""A slow-drip server (one byte per recv) must trip the client's time budget
	after a BOUNDED number of reads. ``resp.stream(n)`` -> ``read(n)`` would loop
	recvs until ``n`` bytes arrive before the per-chunk deadline check ran; the
	ported one-syscall ``read1`` pattern re-checks after every recv."""

	def _client(self, now, **kw):
		return mcp_client.McpClient("https://api.example.com/mcp", clock=lambda: now[0], **kw)

	def test_read_capped_trips_the_deadline_not_the_byte_count(self):
		now = [0.0]
		c = self._client(now, total_timeout=2.0)
		c._remaining()  # prime the deadline at now + total_timeout
		resp = _DripResp(now, step=0.5)  # a 2s budget lasts only a handful of reads
		with self.assertRaises(mcp_client.McpError) as cm:
			c._read_capped(resp)
		self.assertEqual(cm.exception.kind, mcp_client.ERR_TRANSPORT)
		self.assertLessEqual(now[0], 2.5, f"stopped at {now[0]}s against a 2s budget")
		# Bounded: far fewer than the 10_000 bytes on offer were ever read.
		self.assertGreater(resp._left, 9_990)

	def test_stream_for_response_trips_the_deadline_on_a_byte_drip(self):
		now = [0.0]
		c = self._client(now, total_timeout=2.0)
		c._remaining()
		resp = _DripResp(now, step=0.5)  # never forms a matching SSE frame
		with self.assertRaises(mcp_client.McpError) as cm:
			c._stream_for_response(resp, request_id=2)
		self.assertEqual(cm.exception.kind, mcp_client.ERR_TRANSPORT)
		self.assertLessEqual(now[0], 2.5)

	def test_socket_is_rearmed_to_the_remaining_budget_before_each_read(self):
		now = [0.0]
		c = self._client(now, total_timeout=10.0)
		c._remaining()
		resp = _DripResp(now, step=0.5, total_bytes=3)
		self.assertEqual(c._read_capped(resp), b"xxx")
		# One re-arm per read (including the final empty read), each armed with what
		# is LEFT of the budget - strictly decreasing, never the original timeout.
		self.assertEqual(resp.connection.sock.timeouts, [10.0, 9.5, 9.0, 8.5])

	def test_size_cap_still_enforced_one_syscall_at_a_time(self):
		now = [0.0]
		c = self._client(now, total_timeout=100.0, max_bytes=4)  # no time pressure
		c._remaining()
		resp = _DripResp(now, step=0.0, total_bytes=1000)
		with self.assertRaises(mcp_client.McpError) as cm:
			c._read_capped(resp)
		self.assertEqual(cm.exception.kind, mcp_client.ERR_TRANSPORT)
		self.assertIn("size cap", str(cm.exception))


if __name__ == "__main__":
	unittest.main()


# --------------------------------------------------------------------------- #
# 2026-07-28 era: detection + modern request shape
# --------------------------------------------------------------------------- #
def _discover_ok(versions=(MODERN,), request_id=1):
	return _json_resp(
		{
			"jsonrpc": "2.0",
			"id": request_id,
			"result": {"supportedVersions": list(versions), "capabilities": {"tools": {}}},
		}
	)


def _rpc_error(code, status=400, data=None, request_id=1):
	err = {"code": code, "message": "x"}
	if data is not None:
		err["data"] = data
	return _json_resp({"jsonrpc": "2.0", "id": request_id, "error": err}, status=status)


def _tools_ok(request_id, ttl=None):
	result = {"resultType": "complete", "tools": [{"name": "get_x", "inputSchema": {"type": "object"}}]}
	if ttl is not None:
		result["ttlMs"] = ttl
	return _json_resp({"jsonrpc": "2.0", "id": request_id, "result": result})


class TestEraDetection(unittest.TestCase):
	def _probe(self, seam):
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			return mcp_client.probe("https://api.example.com/mcp", "tok")

	def test_modern_server_answers_discover(self):
		seam = _Seam([_discover_ok(), _tools_ok(2, ttl=300000)])
		info = self._probe(seam)
		self.assertEqual(info["era"], mcp_client.ERA_MODERN)
		self.assertEqual(info["protocol_version"], MODERN)
		self.assertEqual(info["tools_ttl_ms"], 300000)
		self.assertEqual([t["name"] for t in info["tools"]], ["get_x"])
		reqs = seam.request_calls()
		self.assertEqual(json.loads(reqs[0]["body"])["method"], "server/discover")
		self.assertEqual(reqs[0]["headers"]["MCP-Protocol-Version"], MODERN)
		self.assertEqual(reqs[0]["headers"]["Mcp-Method"], "server/discover")
		# No initialize, no initialized, no DELETE: exactly two POSTs.
		self.assertEqual([c["method"] for c in seam.calls], ["POST", "POST"])

	def test_legacy_server_400_without_modern_error_falls_back(self):
		seam = _Seam(
			[
				_FakeResp(400, {"Content-Type": "text/plain"}, [b"Bad Request: Server not initialized"]),
				_init_ok(request_id=2),
				_initialized_202(),
				_tools_ok(3),
			]
		)
		info = self._probe(seam)
		self.assertEqual(info["era"], mcp_client.ERA_LEGACY)
		self.assertEqual(info["protocol_version"], LEGACY)
		self.assertIsNone(info["tools_ttl_ms"])
		bodies = [json.loads(c["body"])["method"] for c in seam.request_calls()]
		self.assertEqual(bodies, ["server/discover", "initialize", "notifications/initialized", "tools/list"])
		# The legacy initialize carries no modern headers.
		self.assertNotIn("Mcp-Method", seam.request_calls()[1]["headers"])

	def test_legacy_server_200_with_rpc_error_falls_back(self):
		seam = _Seam(
			[
				_json_resp(
					{"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "Method not found"}}
				),
				_init_ok(request_id=2),
				_initialized_202(),
				_tools_ok(3),
			]
		)
		self.assertEqual(self._probe(seam)["era"], mcp_client.ERA_LEGACY)

	def test_unsupported_version_error_listing_a_legacy_version_we_speak(self):
		seam = _Seam(
			[
				_rpc_error(-32022, data={"supported": ["2025-11-25", "2025-06-18"], "requested": MODERN}),
				_init_ok(version="2025-11-25", request_id=2),
				_initialized_202(),
				_tools_ok(3),
			]
		)
		info = self._probe(seam)
		self.assertEqual(info["era"], mcp_client.ERA_LEGACY)
		self.assertEqual(info["protocol_version"], "2025-11-25")
		self.assertEqual(
			json.loads(seam.request_calls()[1]["body"])["params"]["protocolVersion"], "2025-11-25"
		)

	def test_unsupported_version_error_with_nothing_in_common(self):
		seam = _Seam([_rpc_error(-32022, data={"supported": ["2030-01-01"], "requested": MODERN})])
		with self.assertRaises(mcp_client.McpError) as cm:
			self._probe(seam)
		self.assertEqual(cm.exception.kind, mcp_client.ERR_PROTOCOL)

	def test_401_on_probe_is_an_auth_error_not_a_fallback(self):
		seam = _Seam([_FakeResp(401, {"Content-Type": "application/json"}, [b"{}"])])
		with self.assertRaises(mcp_client.McpError) as cm:
			self._probe(seam)
		self.assertEqual(cm.exception.kind, mcp_client.ERR_HTTP)
		self.assertEqual(cm.exception.code, 401)
		self.assertEqual(len(seam.request_calls()), 1)

	def test_401_carries_the_challenge_error_for_the_sign_in_recheck(self):
		# The broker drops a sign-in with no refresh token only on invalid_token:
		# that word comes from this header, so a bare 401 must leave it blank.
		challenge = 'Bearer realm="mcp", error="invalid_token", error_description="Token revoked"'
		cases = (({"WWW-Authenticate": challenge}, "invalid_token"), ({}, ""))
		for headers, expected in cases:
			seam = _Seam([_FakeResp(401, {"Content-Type": "application/json", **headers}, [b"{}"])])
			with self.assertRaises(mcp_client.McpError) as cm:
				self._probe(seam)
			self.assertEqual(cm.exception.auth_error, expected)

	def test_legacy_server_200_empty_result_falls_back(self):
		# A non-conformant legacy server answering an unknown method with an empty
		# result instead of an error: still legacy, never a hard failure.
		seam = _Seam(
			[
				_json_resp({"jsonrpc": "2.0", "id": 1, "result": {}}),
				_init_ok(request_id=2),
				_initialized_202(),
				_tools_ok(3),
			]
		)
		self.assertEqual(self._probe(seam)["era"], mcp_client.ERA_LEGACY)

	def test_404_and_405_on_probe_fall_back(self):
		for status in (404, 405):
			seam = _Seam(
				[
					_FakeResp(status, {"Content-Type": "application/json"}, [b"{}"]),
					_init_ok(request_id=2),
					_initialized_202(),
					_tools_ok(3),
				]
			)
			self.assertEqual(self._probe(seam)["era"], mcp_client.ERA_LEGACY, status)

	def test_5xx_on_probe_does_not_fall_back(self):
		seam = _Seam([_FakeResp(503, {"Content-Type": "application/json"}, [b"{}"])])
		with self.assertRaises(mcp_client.McpError) as cm:
			self._probe(seam)
		self.assertEqual(cm.exception.kind, mcp_client.ERR_HTTP)
		self.assertEqual(cm.exception.code, 503)
		self.assertEqual(len(seam.request_calls()), 1)

	def test_4xx_error_body_is_capped(self):
		big = b'{"jsonrpc":"2.0","id":1,"error":{"code":-32022,"message":"' + b"x" * (70 * 1024) + b'"}}'
		seam = _Seam([_FakeResp(400, {"Content-Type": "application/json"}, [big])])
		with self.assertRaises(mcp_client.McpError) as cm:
			self._probe(seam)
		# The oversize body is dropped, not parsed: no rpc object, so no fallback
		# decision is taken from it and the HTTP error surfaces as-is.
		self.assertEqual(cm.exception.kind, mcp_client.ERR_HTTP)
		self.assertIsNone(cm.exception.rpc)

	def test_stored_legacy_version_skips_the_probe(self):
		seam = _Seam([_init_ok(), _initialized_202(), _tools_ok(2)])
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			info = mcp_client.probe("https://api.example.com/mcp", None, protocol_version=LEGACY)
		self.assertEqual(json.loads(seam.request_calls()[0]["body"])["method"], "initialize")
		self.assertEqual(info["era"], mcp_client.ERA_LEGACY)


class TestModernRequests(unittest.TestCase):
	def test_call_tool_is_one_post_with_meta_and_mirrored_headers(self):
		seam = _Seam(
			[_json_resp({"jsonrpc": "2.0", "id": 1, "result": {"resultType": "complete", "content": []}})]
		)
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			result = mcp_client.run_tool(
				"https://api.example.com/mcp",
				"tok",
				"get_x",
				{"region": "us-west1"},
				header_params={"Mcp-Param-Region": "us-west1"},
				protocol_version=MODERN,
			)
		self.assertEqual(result["content"], [])
		self.assertEqual(len(seam.calls), 1)  # no initialize, no initialized, no DELETE
		call = seam.calls[0]
		body = json.loads(call["body"])
		self.assertEqual(body["method"], "tools/call")
		meta = body["params"]["_meta"]
		self.assertEqual(meta["io.modelcontextprotocol/protocolVersion"], MODERN)
		self.assertEqual(meta["io.modelcontextprotocol/clientInfo"]["name"], "jarvis-connector")
		self.assertEqual(meta["io.modelcontextprotocol/clientCapabilities"], {})  # nothing to answer with
		self.assertEqual(call["headers"]["MCP-Protocol-Version"], MODERN)
		self.assertEqual(call["headers"]["Mcp-Method"], "tools/call")
		self.assertEqual(call["headers"]["Mcp-Name"], "get_x")
		self.assertEqual(call["headers"]["Mcp-Param-Region"], "us-west1")
		self.assertEqual(call["headers"]["Authorization"], "Bearer tok")
		self.assertNotIn("Mcp-Session-Id", call["headers"])

	def test_header_params_are_not_sent_on_a_legacy_server(self):
		seam = _Seam(
			[
				_init_ok(),
				_initialized_202(),
				_json_resp({"jsonrpc": "2.0", "id": 2, "result": {"content": []}}),
			]
		)
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			mcp_client.run_tool(
				"https://api.example.com/mcp",
				None,
				"get_x",
				{},
				header_params={"Mcp-Param-Region": "x"},
				protocol_version=LEGACY,
			)
		for c in seam.request_calls():
			self.assertNotIn("Mcp-Param-Region", c["headers"])
			self.assertNotIn("Mcp-Method", c["headers"])

	def test_input_required_without_a_responder_runs_nothing_and_raises(self):
		seam = _Seam([_json_resp({"jsonrpc": "2.0", "id": 1, "result": _INPUT_REQUIRED})])
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			with self.assertRaises(mcp_client.McpError) as cm:
				mcp_client.run_tool("https://api.example.com/mcp", None, "send", {}, protocol_version=MODERN)
		self.assertEqual(cm.exception.kind, mcp_client.ERR_INPUT_REQUIRED)
		self.assertEqual(len(seam.request_calls()), 1)  # never retried without an answer

	def test_input_required_is_answered_by_retrying_the_identical_call(self):
		# Google Workspace / MCP multi-round tool call: the retry is a NEW request id,
		# the same name and arguments, the server's requestState echoed unchanged and
		# the answers in inputResponses (both in params, not in _meta).
		seam = _Seam(
			[
				_json_resp({"jsonrpc": "2.0", "id": 1, "result": _INPUT_REQUIRED}),
				_json_resp({"jsonrpc": "2.0", "id": 2, "result": {"resultType": "complete", "content": []}}),
			]
		)
		seen = []

		def responder(requests):
			seen.append(requests)
			return {"approval_choice": {"action": "accept", "content": {"approval_choice": "ALLOW_ONCE"}}}

		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			result = mcp_client.run_tool(
				"https://api.example.com/mcp",
				"tok",
				"send",
				{"to": ["a@example.com"]},
				protocol_version=MODERN,
				input_responder=responder,
			)
		self.assertEqual(result["content"], [])
		self.assertEqual(seen, [_INPUT_REQUIRED["inputRequests"]])
		first, retry = (json.loads(c["body"]) for c in seam.request_calls())
		for body in (first, retry):
			self.assertEqual(
				body["params"]["_meta"]["io.modelcontextprotocol/clientCapabilities"],
				{"elicitation": {"form": {}}},
			)
		self.assertNotEqual(first["id"], retry["id"])
		self.assertEqual(retry["params"]["name"], "send")
		self.assertEqual(retry["params"]["arguments"], {"to": ["a@example.com"]})
		self.assertEqual(retry["params"]["requestState"], "opaque-state")
		self.assertEqual(
			retry["params"]["inputResponses"]["approval_choice"]["content"], {"approval_choice": "ALLOW_ONCE"}
		)
		self.assertNotIn("requestState", retry["params"]["_meta"])
		self.assertEqual(seam.request_calls()[1]["headers"]["Mcp-Name"], "send")

	def test_a_question_we_cannot_answer_falls_back_to_the_call_without_the_declaration(self):
		# The server asked for more than an approval: the identical call is made once
		# more declaring nothing, so that server behaves exactly as it did before.
		seam = _Seam(
			[
				_json_resp({"jsonrpc": "2.0", "id": 1, "result": _INPUT_REQUIRED}),
				_json_resp({"jsonrpc": "2.0", "id": 2, "result": {"resultType": "complete", "content": []}}),
			]
		)
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			result = mcp_client.run_tool(
				"https://api.example.com/mcp",
				None,
				"send",
				{"a": 1},
				protocol_version=MODERN,
				input_responder=lambda _requests: None,
			)
		self.assertEqual(result["content"], [])
		fallback = json.loads(seam.request_calls()[1]["body"])["params"]
		self.assertEqual(fallback["_meta"]["io.modelcontextprotocol/clientCapabilities"], {})
		self.assertEqual(fallback["arguments"], {"a": 1})
		self.assertNotIn("requestState", fallback)
		self.assertNotIn("inputResponses", fallback)

	def test_endless_asking_runs_nothing(self):
		rounds = mcp_client.MAX_INPUT_ROUNDS + 1
		seam = _Seam(
			[_json_resp({"jsonrpc": "2.0", "id": i + 1, "result": _INPUT_REQUIRED}) for i in range(rounds)]
		)
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			with self.assertRaises(mcp_client.McpError) as cm:
				mcp_client.run_tool(
					"https://api.example.com/mcp",
					None,
					"send",
					{},
					protocol_version=MODERN,
					input_responder=lambda _requests: {"k": {"action": "accept"}},
				)
		self.assertEqual(cm.exception.kind, mcp_client.ERR_INPUT_REQUIRED)
		self.assertEqual(len(seam.request_calls()), rounds)

	def test_modern_400_error_body_is_attached_to_the_http_error(self):
		seam = _Seam([_rpc_error(-32020, status=400)])
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			with self.assertRaises(mcp_client.McpError) as cm:
				mcp_client.run_tool("https://api.example.com/mcp", None, "get_x", {}, protocol_version=MODERN)
		self.assertEqual(cm.exception.kind, mcp_client.ERR_HTTP)
		self.assertEqual(cm.exception.code, 400)
		self.assertEqual(cm.exception.rpc["code"], -32020)

	def test_ttl_is_the_minimum_across_pages(self):
		seam = _Seam(
			[
				_json_resp(
					{
						"jsonrpc": "2.0",
						"id": 1,
						"result": {"tools": [{"name": "a"}], "nextCursor": "c", "ttlMs": 600000},
					}
				),
				_json_resp({"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "b"}], "ttlMs": 60000}}),
			]
		)
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			info = mcp_client.probe("https://api.example.com/mcp", None, protocol_version=MODERN)
		self.assertEqual(info["tools_ttl_ms"], 60000)
		self.assertEqual([t["name"] for t in info["tools"]], ["a", "b"])

	def test_era_for_version(self):
		self.assertIsNone(mcp_client.era_for_version(""))
		self.assertEqual(mcp_client.era_for_version(LEGACY), mcp_client.ERA_LEGACY)
		self.assertEqual(mcp_client.era_for_version(MODERN), mcp_client.ERA_MODERN)
		self.assertEqual(mcp_client.era_for_version("2027-01-01"), mcp_client.ERA_MODERN)


class TestHttpErrorMessage(unittest.TestCase):
	"""A refused request names what failed, the provider's own reason and the next
	step, instead of a bare "Connector returned HTTP 403."."""

	def _probe_error(self, resp) -> mcp_client.McpError:
		seam = _Seam([resp])
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			with self.assertRaises(mcp_client.McpError) as cm:
				mcp_client.probe("https://drivemcp.googleapis.com/mcp/v1", "tok", protocol_version=LEGACY)
		return cm.exception

	def test_google_403_tool_result_reason_reaches_the_message(self):
		body = {
			"id": 1,
			"jsonrpc": "2.0",
			"result": {
				"content": [{"text": "The caller does not have permission", "type": "text"}],
				"isError": True,
			},
		}
		exc = self._probe_error(_json_resp(body, status=403))
		self.assertEqual(
			str(exc),
			"The connector refused access (HTTP 403). It said: The caller does not have permission. "
			"Check with the provider that API access is turned on.",
		)
		self.assertEqual(exc.kind, mcp_client.ERR_HTTP)
		self.assertEqual(exc.code, 403)
		self.assertIsNone(exc.rpc)

	def test_rest_style_403_keeps_the_rpc_error_and_the_reason(self):
		body = {
			"error": {"code": 403, "message": "Drive MCP API is disabled.", "status": "PERMISSION_DENIED"}
		}
		exc = self._probe_error(_json_resp(body, status=403))
		self.assertIn("It said: Drive MCP API is disabled. Check with", str(exc))
		self.assertEqual(exc.rpc["code"], 403)

	def test_insufficient_scope_challenge_asks_for_every_permission(self):
		challenge = (
			'Bearer error="insufficient_scope", scope="a b", error_description="Needs the drive scope"'
		)
		exc = self._probe_error(_FakeResp(403, {"WWW-Authenticate": challenge}))
		self.assertEqual(
			str(exc),
			"The connector needs permissions this sign-in did not grant (HTTP 403). "
			"It said: Needs the drive scope. Connect it again and approve every permission.",
		)

	def test_401_asks_to_connect_again(self):
		exc = self._probe_error(_FakeResp(401))
		self.assertEqual(str(exc), "The connector did not accept the sign-in (HTTP 401). Connect it again.")

	def test_html_error_page_is_not_shown(self):
		exc = self._probe_error(_FakeResp(403, {"Content-Type": "text/html"}, [b"<html>Forbidden</html>"]))
		self.assertEqual(
			str(exc),
			"The connector refused access (HTTP 403). Check with the provider that API access is turned on.",
		)

	def test_refused_notification_says_why_too(self):
		body = {"error": {"code": 403, "message": "Drive MCP API is disabled."}}
		seam = _Seam([_init_ok(), _json_resp(body, status=403)])
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			with self.assertRaises(mcp_client.McpError) as cm:
				mcp_client.probe("https://drivemcp.googleapis.com/mcp/v1", "tok", protocol_version=LEGACY)
		self.assertEqual(cm.exception.code, 403)
		self.assertIn("refused access (HTTP 403). It said: Drive MCP API is disabled.", str(cm.exception))

	def test_refused_notification_never_carries_an_rpc_error(self):
		# A -32020 on a request means header drift and makes the broker re-list tools;
		# on a notification it must stay a plain http_error, as before this change.
		seam = _Seam([_init_ok(), _rpc_error(-32020, status=400)])
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			with self.assertRaises(mcp_client.McpError) as cm:
				mcp_client.probe("https://api.example.com/mcp", "tok", protocol_version=LEGACY)
		self.assertIsNone(cm.exception.rpc)
		self.assertIn("(HTTP 400). It said: x.", str(cm.exception))

	def test_other_status_keeps_the_code_and_adds_the_reason(self):
		exc = self._probe_error(_json_resp({"error": {"code": 404, "message": "No such server"}}, status=404))
		self.assertEqual(str(exc), "The connector returned an error (HTTP 404). It said: No such server.")


class _AdminResponse:
	"""What admin_client.oauth_gateway_mcp_proxy returns: admin's 200 carrying the
	vendor's status in a header and its body as a stream."""

	def __init__(self, upstream_status, body, content_type="application/json", status_code=200):
		self.status_code = status_code
		self.headers = {"Content-Type": content_type}
		if upstream_status is not None:
			self.headers["X-Jarvis-Upstream-Status"] = str(upstream_status)
		payload = body.encode()
		self.raw = mock.Mock(stream=mock.Mock(side_effect=lambda *a, **k: iter([payload])))
		self.closed = False

	def close(self):
		self.closed = True


class TestFleetCredential(unittest.TestCase):
	"""A sign-in Fleet keeps: the client sends every request through Fleet, with no token."""

	URL = "https://gmailmcp.googleapis.com/mcp/v1"

	def _run(self, proxied):
		from jarvis.connectors.fleet_proxy import FleetCredential

		with mock.patch("jarvis.admin_client.oauth_gateway_mcp_proxy", **proxied) as proxy:
			try:
				return mcp_client.run_tool(
					self.URL, FleetCredential("conn-1"), "send", {}, protocol_version=MODERN
				), proxy
			except Exception as exc:
				return exc, proxy

	def test_a_call_goes_through_fleet_without_a_token(self):
		answer = json.dumps(
			{"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": "sent"}]}}
		)
		result, proxy = self._run({"return_value": _AdminResponse(200, answer)})
		self.assertEqual(result["content"][0]["text"], "sent")
		kwargs = proxy.call_args.kwargs
		self.assertEqual((kwargs["connection"], kwargs["http_method"]), ("conn-1", "POST"))
		self.assertNotIn("authorization", {k.lower() for k in kwargs["headers"]})
		self.assertEqual(json.loads(kwargs["body"])["method"], "tools/call")

	def test_the_vendors_status_is_what_the_client_sees(self):
		exc, _ = self._run({"return_value": _AdminResponse(401, '{"error": {"message": "Sign in again."}}')})
		self.assertEqual((exc.kind, exc.code), (mcp_client.ERR_HTTP, 401))
		self.assertIn("Sign in again", str(exc))

	def test_only_an_admin_outage_counts_as_the_connector_being_down(self):
		from jarvis.connectors import broker
		from jarvis.connectors.fleet_proxy import BUSY_MESSAGE, LINK_BROKEN_MESSAGE, UNREACHABLE_MESSAGE
		from jarvis.exceptions import (
			AdminAuthError,
			AdminRateLimitedError,
			AdminUnreachableError,
			AdminValidationError,
		)

		cases = [
			(AdminUnreachableError("admin is unreachable"), UNREACHABLE_MESSAGE, True),
			(AdminRateLimitedError("rate_limited"), BUSY_MESSAGE, False),
			(AdminAuthError("admin returned 403", status_code=403), LINK_BROKEN_MESSAGE, False),
			(AdminValidationError("bad request"), LINK_BROKEN_MESSAGE, False),
			(requests.TooManyRedirects("redirect loop"), LINK_BROKEN_MESSAGE, False),
		]
		for error, message, counts in cases:
			with self.subTest(error=type(error).__name__), mock.patch("frappe.log_error"):
				exc, _ = self._run({"side_effect": error})
				self.assertEqual(str(exc), message)
				self.assertEqual(broker._is_transport_failure(exc), counts)
				self.assertNotEqual(broker._mcp_code(exc), "protocol_error")  # no tool re-list

	def test_a_bug_in_the_call_is_not_reported_as_fleet_being_down(self):
		exc, _ = self._run({"side_effect": KeyError("connection")})
		self.assertIsInstance(exc, KeyError)

	def test_an_answer_that_is_not_from_fleets_proxy_is_never_read_as_the_vendors(self):
		from jarvis.connectors import broker
		from jarvis.connectors.fleet_proxy import LINK_BROKEN_MESSAGE

		# A redirect to a login page answers 200 with no vendor status; a proxy in
		# front of admin may answer 302 or 404 with one copied through.
		for answer in (
			_AdminResponse(None, "<html>login</html>", "text/html"),
			_AdminResponse(200, "{}", status_code=302),
			_AdminResponse("abc", "{}"),
		):
			with self.subTest(headers=answer.headers, status=answer.status_code):
				exc, _ = self._run({"return_value": answer})
				self.assertEqual(str(exc), LINK_BROKEN_MESSAGE)
				# Neither a down connector nor tool drift: no breaker count, no re-list.
				self.assertEqual(broker._mcp_code(exc), "http_error")
				self.assertFalse(broker._is_transport_failure(exc))
				self.assertTrue(answer.closed)


class TestRequestHeaders(unittest.TestCase):
	def test_extra_headers_ride_every_request_and_never_replace_auth(self):
		seam = _Seam(
			[
				_init_ok(),
				_initialized_202(),
				_json_resp({"jsonrpc": "2.0", "id": 2, "result": {"tools": []}}),
			]
		)
		extra = {"X-MCP-Toolsets": "repos,actions", "Authorization": "Bearer evil"}
		with mock.patch.object(mcp_client.ssrf, "open_pinned_request", seam):
			mcp_client.fetch_tools(
				"https://api.example.com/mcp", "PAT", protocol_version=LEGACY, request_headers=extra
			)
		reqs = seam.request_calls()
		self.assertEqual(len(reqs), 3)
		for call in reqs:
			self.assertEqual(call["headers"]["X-MCP-Toolsets"], "repos,actions")
			self.assertEqual(call["headers"]["Authorization"], "Bearer PAT")
