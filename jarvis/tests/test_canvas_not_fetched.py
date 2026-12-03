"""OD-10-9: a chat reply never fetches a canvas that the model names.

A canvas file is built by the agent, often from ERP data. The canvas root of a tenant holds the
files of every user and every session. The bench used to turn each canvas name in a reply into a
private File on that reply, so user B could attach the canvas of user A by writing its name.

Now ``persist_canvases(msg, content)`` fetches nothing. It removes the runtime reference forms from
the stored reply (``[embed ...]`` markers and scheme-less ``canvas/...`` tokens) and writes one INFO
line. Real users, conversations, messages and ``persist_rich_outputs``. Only the plugin route (the
gateway edge) is replaced, by a recorder that models the real host: one canvas root for the whole
tenant that answers A's files by name, with different bytes for each name, and 404 for the rest.
Fixtures are committed (the code under test commits) and removed in ``tearDown``.
"""

import logging
import os
import signal
import time
import uuid
from contextlib import ExitStack, contextmanager
from unittest.mock import Mock, patch
from urllib.parse import quote, unquote

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import agent_scope, canvas, finalize, generated_media, turn_handler, turn_recovery
from jarvis.exceptions import InvalidArgumentError
from jarvis.permissions import ensure_jarvis_admin_role, ensure_jarvis_user_role
from jarvis.tests._collaboration_test_site import require_collaboration_test_site
from jarvis.tests._gateway_fixtures import synthetic_runtime_profile
from jarvis.tests._share_helpers import as_user, make_message, make_user

CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
TURN = "Jarvis Chat Turn"

USER_A = "od109-a@example.com"
USER_B = "od109-b@example.com"
USERS = (USER_A, USER_B)

AGENT_URL = "http://127.0.0.1:1"
ROUTE_PREFIX = "/jarvis/canvas/"
FIXED_LINE = "(A canvas was not shown.)"
PNG = bytes.fromhex(
	"89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360f8ffff3f0005fe02fea75b8d550000000049454e44ae426082"
)
ERROR_TITLES = (
	"chat worker: canvas persist failed",
	"chat canvas: save_file failed",
	"chat canvas: gateway fallback detected",
	"chat canvas: gateway redirect refused",
)


class RouteRecorder:
	"""The plugin canvas route as the real host answers it: one canvas root for the tenant."""

	def __init__(self, hosted: dict[str, bytes]):
		self.hosted = hosted
		self.calls: list[str] = []

	def __call__(self, agent_url, method, path, session_key, body=None, **kwargs):
		name = unquote(path[len(ROUTE_PREFIX) :]) if path.startswith(ROUTE_PREFIX) else path
		self.calls.append(name)
		if name in self.hosted:
			return Mock(status_code=200, content=self.hosted[name])
		return Mock(status_code=404, content=b"")  # the probe sentinel and every unknown name


class _Lines(logging.Handler):
	def __init__(self):
		super().__init__(level=logging.NOTSET)
		self.lines: list[str] = []

	def emit(self, record):
		self.lines.append(record.getMessage())


@contextmanager
def captured_logger():
	"""``frappe.logger("jarvis.chat.canvas")`` replaced by a logger at the production default level
	(ERROR), so only the pin in ``canvas._logger`` can let the INFO line through. No
	``assertLogs``: it would force the level."""
	logger = logging.getLogger("jarvis.chat.canvas.test")
	logger.propagate = False
	logger.setLevel(logging.ERROR)
	handler = _Lines()
	logger.addHandler(handler)
	real = frappe.logger
	asked = []

	def fake(name=None, *args, **kwargs):
		if name == "jarvis.chat.canvas":
			asked.append((name, kwargs.get("allow_site")))
			return logger
		return real(name, *args, **kwargs)

	try:
		with patch.object(frappe, "logger", side_effect=fake):
			yield logger, handler, asked
	finally:
		logger.removeHandler(handler)
		logger.setLevel(logging.NOTSET)


class CanvasNotFetchedCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_collaboration_test_site(frappe.local.site)
		ensure_jarvis_user_role()
		ensure_jarvis_admin_role()
		cls.created_users = []
		cls.addClassCleanup(cls.drop_users)
		for email in USERS:
			if not frappe.db.exists("User", email):
				cls.created_users.append(email)
			make_user(email)
			with as_user("Administrator"):
				if frappe.db.exists("Role", "Desk User"):
					frappe.get_doc("User", email).add_roles("Desk User")
		frappe.db.commit()
		for email in USERS:
			roles = frappe.get_roles(email)
			assert "System Manager" not in roles and "Administrator" not in roles, roles

	@classmethod
	def drop_users(cls):
		frappe.set_user("Administrator")
		for email in cls.created_users:
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, ignore_permissions=True, force=True)
		frappe.db.commit()

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.t0 = frappe.utils.add_to_date(frappe.utils.now_datetime(), seconds=-2)
		self.conversations: list[str] = []
		self.turns: list[str] = []
		self.addCleanup(self.remove_fixture)
		self.conv_a = self.new_conversation(USER_A)
		self.conv_b = self.new_conversation(USER_B)
		# A's canvases in the tenant's one canvas root, each with its own bytes.
		self.doc_id = "cv_" + uuid.uuid4().hex
		self.hosted = {
			"charts/q3-salary-review.html": b"<html>A salary review " + uuid.uuid4().bytes.hex().encode(),
			"charts/sales.html": b"<html>A sales " + uuid.uuid4().bytes.hex().encode(),
			f"documents/{self.doc_id}/index.html": b"<html>A doc " + uuid.uuid4().bytes.hex().encode(),
			"documents/payroll-summary/index.html": b"<html>A payroll " + uuid.uuid4().bytes.hex().encode(),
		}
		self.route = RouteRecorder(self.hosted)
		self.published: list[tuple] = []

	def remove_fixture(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		messages = frappe.get_all(MSG, {"conversation": ["in", self.conversations or ["-"]]}, pluck="name")
		for name in frappe.get_all(
			"File", {"attached_to_doctype": MSG, "attached_to_name": ["in", messages or ["-"]]}, pluck="name"
		):
			url = frappe.db.get_value("File", name, "file_url")
			frappe.delete_doc("File", name, ignore_permissions=True, force=True)
			path = frappe.get_site_path("private", "files", os.path.basename(url or ""))
			if url and os.path.isfile(path) and not frappe.db.exists("File", {"file_url": url}):
				os.unlink(path)
		frappe.db.delete(TURN, {"name": ["in", self.turns or ["-"]]})
		frappe.db.delete("Comment", {"reference_doctype": MSG, "reference_name": ["in", messages or ["-"]]})
		frappe.db.delete(MSG, {"name": ["in", messages or ["-"]]})
		frappe.db.delete(CONV, {"name": ["in", self.conversations or ["-"]]})
		frappe.db.delete("Error Log", {"creation": [">=", self.t0], "method": ["in", ERROR_TITLES]})
		frappe.db.commit()

	def new_conversation(self, owner) -> str:
		with as_user(owner):
			doc = frappe.get_doc(
				{"doctype": CONV, "title": "od109", "session_key": f"agent:main:dashboard:{uuid.uuid4()}"}
			).insert(ignore_permissions=True)
		frappe.db.commit()
		self.conversations.append(doc.name)
		return doc.name

	def assistant_message(self, conversation, content, **values) -> str:
		owner = frappe.db.get_value(CONV, conversation, "owner")
		with as_user(owner):
			name = make_message(conversation, role="assistant", content=content, **values)
		frappe.db.commit()
		return name

	@contextmanager
	def edge(self):
		"""Only the gateway edge: the plugin route, an unreachable ``requests``, the realtime
		publish, and ``agent_url`` in memory (never saved)."""
		real_get_single = frappe.get_single

		def get_single(doctype, *args, **kwargs):
			doc = real_get_single(doctype, *args, **kwargs)
			if doctype == "Jarvis Settings":
				doc.agent_url = AGENT_URL
			return doc

		def refuse(*args, **kwargs):
			raise AssertionError("the canvas code made a direct HTTP request")

		with ExitStack() as stack:
			stack.enter_context(synthetic_runtime_profile())
			stack.enter_context(patch.object(frappe, "get_single", get_single))
			stack.enter_context(patch("jarvis.chat.plugin_routes.route_request", self.route))
			stack.enter_context(patch("requests.request", refuse))
			stack.enter_context(
				patch.object(
					turn_handler, "_publish_to_user", side_effect=lambda u, p: self.published.append((u, p))
				)
			)
			yield

	def persist(self, conversation, content, user=None):
		"""``persist_rich_outputs`` for a fresh reply; returns (message, stored content)."""
		owner = user or frappe.db.get_value(CONV, conversation, "owner")
		message = self.assistant_message(conversation, content)
		with as_user(owner):
			turn_handler.persist_rich_outputs(
				message, conversation, owner, f"od109-{uuid.uuid4().hex[:6]}", 0
			)
		return message, frappe.db.get_value(MSG, message, "content")

	def files_on(self, message) -> list[str]:
		return frappe.get_all("File", {"attached_to_doctype": MSG, "attached_to_name": message}, pluck="name")

	def assert_nothing_attached(self, message):
		self.assertEqual(self.files_on(message), [], "a reply got a canvas File that it only named")
		self.assertIsNone(frappe.db.get_value(MSG, message, "canvas"))
		self.assertEqual([p for _u, p in self.published if p.get("kind") == "canvas"], [])

	def assert_fast(self, text, limit=1.0):
		"""``remove_canvas_references`` ends in under ``limit`` seconds. A watchdog timer stops a
		quadratic pattern at the limit (the regex engine checks signals), so a slow pattern fails
		fast and never hangs the suite."""

		def too_slow(_signum, _frame):
			raise AssertionError(f"more than {limit}s for {len(text)} characters")

		started = time.perf_counter()
		previous = signal.signal(signal.SIGALRM, too_slow)
		signal.setitimer(signal.ITIMER_REAL, limit)
		try:
			canvas.remove_canvas_references(text)
		finally:
			signal.setitimer(signal.ITIMER_REAL, 0)
			signal.signal(signal.SIGALRM, previous)
		took = time.perf_counter() - started
		self.assertLess(took, limit, f"{took:.2f}s for {len(text)} characters")


class TestCanvasRefsAreNotFetched(CanvasNotFetchedCase):
	def shapes(self):
		"""(label, reply, reply after the removal). Each names a canvas of A."""
		doc = self.doc_id
		return [
			("bare", "See canvas/charts/q3-salary-review.html now", "See now"),
			("dot-slash", "See ./canvas/charts/q3-salary-review.html now", "See now"),
			("route", "See /__test_gateway__/canvas/charts/q3-salary-review.html now", "See now"),
			("link", "Open [the report](canvas/charts/q3-salary-review.html) please", "Open please"),
			("embed-ref-id", f'Here.\n[embed ref="{doc}" title="Q3" /]', "Here.\n"),
			("embed-ref-name", 'Here [embed ref="payroll-summary" /] end', "Here end"),
			(
				"embed-url",
				f'Here [embed url="/__openclaw__/canvas/documents/{doc}/index.html" title="Q3" /] end',
				"Here end",
			),
		]

	def test_t1_each_shape_attaches_nothing_for_b(self):
		with self.edge(), captured_logger() as (_logger, handler, _asked):
			for label, reply, expected in self.shapes():
				with self.subTest(shape=label):
					before = len(handler.lines)
					message, stored = self.persist(self.conv_b, reply)
					self.assert_nothing_attached(message)
					self.assertEqual(self.route.calls, [])
					self.assertEqual(stored, expected)
					self.assertEqual(len(handler.lines) - before, 1)

	def test_t1_one_reply_with_every_shape(self):
		reply = "\n".join(reply for _label, reply, _expected in self.shapes())
		with self.edge():
			message, stored = self.persist(self.conv_b, reply)
		self.assert_nothing_attached(message)
		self.assertEqual(self.route.calls, [])
		for needle in ("canvas/", "[embed", self.doc_id, "payroll-summary"):
			self.assertNotIn(needle, stored)
		self.assertIn("See", stored)
		self.assertIn("Here", stored)

	def test_t1_the_same_human_name_never_crosses_users(self):
		"""A and B both write ``canvas/charts/sales.html``: neither chat gets bytes of the other."""
		with self.edge():
			message_a, stored_a = self.persist(self.conv_a, "Updated: canvas/charts/sales.html")
			message_b, stored_b = self.persist(self.conv_b, "Updated: canvas/charts/sales.html")
		for message, stored in ((message_a, stored_a), (message_b, stored_b)):
			self.assert_nothing_attached(message)
			self.assertEqual(stored, "Updated:")
		self.assertEqual(self.route.calls, [])

	def test_t1b_urls_code_and_other_text_stay_byte_identical(self):
		keep = [
			"Read https://docs.example.com/canvas/setup.html first",
			"Brochure: [brochure](https://cdn.example.com/canvas/b.pdf)",
			'Run:\n```python\nplt.savefig("canvas/chart.png")\n```\ndone',
			'```\ncanvas/x.html and [embed ref="a" /] in an unclosed fence',
			"Open `canvas/x.html` to see it",
			'Marker in code: `[embed ref="a" /]`',
			"The Canvas/README.md file explains it",
			"A container path [c](/srv/x/canvas/charts/a.html) stays text",
			"Chart: [c](/srv/test-gateway/canvas/charts/a.html)",
			"A word like canvas/ alone, or mycanvas/a.html, or acanvas/a.html",
		]
		with self.edge(), captured_logger() as (_logger, handler, _asked):
			for reply in keep:
				with self.subTest(reply=reply[:40]):
					self.assertEqual(canvas.remove_canvas_references(reply), (reply, 0))
					message, stored = self.persist(self.conv_b, reply)
					self.assertEqual(stored, reply)
					self.assert_nothing_attached(message)
		self.assertEqual(handler.lines, [])
		self.assertEqual(self.route.calls, [])

	def test_t1b_text_next_to_code_is_removed_only_outside_code(self):
		reply = "A canvas/a.html and `canvas/b.html` and\n```\ncanvas/c.html\n```\nand canvas/d.html end"
		cleaned, count = canvas.remove_canvas_references(reply)
		self.assertEqual(count, 2)
		self.assertEqual(cleaned, "A and `canvas/b.html` and\n```\ncanvas/c.html\n```\nand end")
		# ``~~~`` is not a fence in the chat renderer, so its content is text.
		self.assertEqual(canvas.remove_canvas_references("~~~\ncanvas/x.html\n~~~"), ("~~~\n\n~~~", 1))

	def test_t1c_embed_variants_are_fully_removed(self):
		cases = [
			("a [embed ref=foo /] b", "a b"),
			('a [embed ref="documents/x" /] b', "a b"),
			('a [embed src="/x/y" /] b', "a b"),
			("a [embed ref='q-1' /] b", "a b"),
			('a [embed ref="x" title="Q3 [draft]" /] b', "a b"),
			("a [embed] b", "a b"),
			("a [embed\tref=x] b", "a b"),
		]
		for reply, expected in cases:
			with self.subTest(reply=reply):
				self.assertEqual(canvas.remove_canvas_references(reply), (expected, 1))
		for text in ("a [embedded text] b", "a [embed-x] b", "a [Embed ref=x] b"):
			with self.subTest(text=text):
				self.assertEqual(canvas.remove_canvas_references(text), (text, 0))
		with self.edge():
			message, stored = self.persist(self.conv_b, 'a [embed ref="x" title="Q3 [draft]" /] b')
		self.assertEqual(stored, "a b")
		self.assert_nothing_attached(message)

	def test_t1d_a_reply_that_is_only_a_reference_stores_the_fixed_line(self):
		for reply in (
			f'[embed ref="{self.doc_id}"]',
			"canvas/charts/q3-salary-review.html",
			" \n[embed ref=a]\n ",
		):
			with self.subTest(reply=reply):
				with self.edge():
					message, stored = self.persist(self.conv_b, reply)
				self.assertEqual(stored, FIXED_LINE)
				self.assert_nothing_attached(message)
		self.assertEqual(canvas.remove_canvas_references(""), ("", 0))
		self.assertEqual(canvas.remove_canvas_references("   "), ("   ", 0))

	def test_t2_nine_references_are_all_removed(self):
		names = [f"canvas/charts/c{i}.html" for i in range(5)]
		embeds = [f'[embed ref="d{i}" /]' for i in range(4)]
		reply = "Nine: " + " ".join(names + embeds) + " end"
		with self.edge():
			message, stored = self.persist(self.conv_b, reply)
		self.assertEqual(self.route.calls, [])
		self.assertEqual(stored, "Nine: end")
		self.assert_nothing_attached(message)
		self.assertEqual(canvas.remove_canvas_references(reply)[1], 9)

	def test_t2b_floods_finish_in_under_a_second(self):
		floods = {
			"token without a space": "a" * 100_000 + " canvas/x.html",
			"open brackets": "[" * 100_000,
			"embed starts": "[embed " * 20_000,
			"embed starts with a quote": '[embed "' * 12_000,
			"link starts": "[a](" * 25_000,
			"link then spaces": "[a](" + " " * 100_000,
			"link then spaces and prefixes": "[a](" + " " * 50_000 + "canvas/" * 7_000,
			"bracket pairs": "[a" * 50_000,
			"canvas prefixes": "canvas/" * 14_000,
			"canvas segments": "canvas/" + "a/" * 50_000,
			"backticks": "`" * 100_000,
			"fence line with spaces": "```" + " " * 100_000 + "!",
			"fenced block": "```\n" + "x" * 100_000 + "\n```",
			"fenced block of lines": "```\n" + ("x" * 99 + "\n") * 1_000 + "```",
			"unclosed fence": "```\n" + "canvas/x.html " * 7_000,
		}
		for label, text in floods.items():
			with self.subTest(flood=label):
				self.assert_fast(text)

	def test_t3_one_info_line_with_the_message_and_a_count_only(self):
		reply = f'Look: canvas/charts/q3-salary-review.html [embed ref="{self.doc_id}"] [embed ref="payroll-summary"]'
		session_key = frappe.db.get_value(CONV, self.conv_b, "session_key")
		with self.edge(), captured_logger() as (_logger, handler, asked):
			with patch.object(frappe, "log_error") as log_error:
				message, stored = self.persist(self.conv_b, reply)
			self.assertEqual(self.route.calls, [])
			log_error.assert_not_called()
		self.assertEqual(asked, [("jarvis.chat.canvas", True)])
		self.assertEqual(len(handler.lines), 1)
		line = handler.lines[0]
		self.assertEqual(line, f"canvas references removed, not fetched msg={message} count=3")
		for secret in (
			"canvas/",
			"cv_",
			self.doc_id,
			"payroll",
			"q3-salary",
			session_key,
			"embed",
			AGENT_URL,
		):
			self.assertNotIn(secret, line)
		self.assertEqual(
			frappe.get_all("Error Log", {"creation": [">=", self.t0], "method": ["in", ERROR_TITLES]}), []
		)

	def test_t3_the_logger_is_pinned_to_info_in_a_fresh_state(self):
		with captured_logger() as (logger, _handler, _asked):
			self.assertEqual(logger.level, logging.ERROR)
			self.assertFalse(logger.isEnabledFor(logging.INFO))
			self.assertTrue(canvas._logger().isEnabledFor(logging.INFO))
			self.assertEqual(logger.level, logging.INFO)

	def test_t4_a_raising_logger_never_stops_the_write(self):
		message = self.assistant_message(self.conv_b, "Look canvas/charts/q3-salary-review.html now")
		with (
			self.edge(),
			patch.object(canvas, "_logger", side_effect=RuntimeError("log file is gone")),
			as_user(USER_B),
		):
			self.assertEqual(
				canvas.persist_canvases(message, "Look canvas/charts/q3-salary-review.html now"), []
			)
		frappe.db.rollback()  # the write was committed, not pending
		self.assertEqual(frappe.db.get_value(MSG, message, "content"), "Look now")
		self.assertEqual(self.route.calls, [])

	def test_t5_no_reference_writes_nothing_logs_nothing_calls_nothing(self):
		message = self.assistant_message(self.conv_b, "Plain text, 32,000 INR, see /var/www/index.html")
		with (
			self.edge(),
			captured_logger() as (_logger, handler, _asked),
			patch.object(frappe.db, "set_value") as set_value,
			patch.object(frappe.db, "commit") as commit,
		):
			self.assertEqual(canvas.persist_canvases(message, "Plain text, 32,000 INR"), [])
		set_value.assert_not_called()
		commit.assert_not_called()
		self.assertEqual(handler.lines, [])
		self.assertEqual(self.route.calls, [])

	def test_t6_the_fefo_gate_runs_first(self):
		with (
			self.edge(),
			captured_logger() as (_logger, handler, _asked),
			patch.object(
				agent_scope,
				"assert_fefo_message_artifact_scope",
				side_effect=InvalidArgumentError("proof unavailable"),
			) as gate,
			patch.object(frappe.db, "set_value") as set_value,
			self.assertRaises(InvalidArgumentError),
		):
			canvas.persist_canvases("FEFO-MSG", "canvas/unsafe.html")
		gate.assert_called_once_with("FEFO-MSG")
		set_value.assert_not_called()
		self.assertEqual(handler.lines, [])
		self.assertEqual(self.route.calls, [])

	def test_t6_the_fefo_gate_is_the_first_statement_even_without_a_reference(self):
		with (
			patch.object(
				agent_scope,
				"assert_fefo_message_artifact_scope",
				side_effect=InvalidArgumentError("proof unavailable"),
			) as gate,
			patch.object(canvas, "remove_canvas_references") as remover,
			self.assertRaises(InvalidArgumentError),
		):
			canvas.persist_canvases("FEFO-MSG", "plain text")
		gate.assert_called_once_with("FEFO-MSG")
		remover.assert_not_called()

	def test_t7_pump_finalize_effect_removes_and_replays_quietly(self):
		reply = f'Done.\n[embed ref="{self.doc_id}" /]'
		message = self.assistant_message(self.conv_b, reply)
		ctx = self.settled_turn_ctx(message)
		with self.edge(), captured_logger() as (_logger, handler, _asked):
			with as_user(USER_A):  # the pump chain user is not the owner
				finalize._effect_rich_outputs(ctx)
			self.assertEqual(frappe.db.get_value(MSG, message, "content"), "Done.\n")
			self.assertEqual(len(handler.lines), 1)
			with as_user(USER_A):
				finalize._effect_rich_outputs(ctx)
			self.assertEqual(frappe.db.get_value(MSG, message, "content"), "Done.\n")
			self.assertEqual(len(handler.lines), 1)
		self.assertEqual(self.route.calls, [])
		self.assert_nothing_attached(message)

	def test_t8_snapshot_recovery_removes_the_reference(self):
		message = self.assistant_message(self.conv_b, "partial", streaming=1, recovering=1)
		row = {
			"name": message,
			"conversation": self.conv_b,
			"owner": USER_B,
			"creation": frappe.db.get_value(MSG, message, "creation"),
		}
		text = f'Recovered. [embed ref="{self.doc_id}" /] canvas/charts/q3-salary-review.html'
		with self.edge(), captured_logger() as (_logger, handler, _asked):
			with (
				as_user(USER_A),
				patch.object(turn_recovery, "publish_to_user"),
				patch.object(turn_recovery, "_advance_macro"),
				patch.object(turn_recovery, "_admission_settle_conv"),
				patch("frappe.enqueue"),
			):
				turn_recovery._finalize(row, text)
		self.assertEqual(self.route.calls, [])
		self.assertEqual(frappe.db.get_value(MSG, message, "content"), "Recovered.")
		self.assertEqual(len(handler.lines), 1)
		self.assert_nothing_attached(message)

	def test_t9_a_tool_receipt_item_survives_next_to_an_own_media_item(self):
		"""The canvas block no longer writes the ``canvas`` field: an item that a tool receipt
		put there stays, and the media block of the same call appends to it."""
		receipt = [
			{"name": "receipt.pdf", "title": "Receipt", "type": "pdf", "file_url": "/private/files/r.pdf"}
		]
		message = self.assistant_message(
			self.conv_b, "Look canvas/charts/q3-salary-review.html now", canvas=frappe.as_json(receipt)
		)
		session_key = frappe.db.get_value(CONV, self.conv_b, "session_key")
		url = f"/api/chat/media/outgoing/{quote(session_key, safe='')}/{uuid.uuid4()}/full"
		with (
			self.edge(),
			patch.object(generated_media, "fetch_media_url", autospec=True, return_value=PNG) as fetch_url,
			patch("jarvis.chat.turn_handler.device.device_bearer", return_value="device-token"),
			as_user(USER_B),
		):
			turn_handler.persist_rich_outputs(
				message,
				self.conv_b,
				USER_B,
				"od109-t9",
				0,
				media_urls=[{"url": url, "mime_type": "image/png"}],
			)
		fetch_url.assert_called_once()
		self.assertEqual(fetch_url.call_args.args[2], url)
		items = frappe.parse_json(frappe.db.get_value(MSG, message, "canvas"))
		self.assertEqual(len(items), 2)
		self.assertEqual(items[0], receipt[0])
		self.assertEqual(items[1]["type"], "image")
		self.assertEqual(frappe.db.get_value(MSG, message, "content"), "Look now")
		self.assertEqual(self.route.calls, [])
		self.assertEqual(len(self.files_on(message)), 1)  # the own media File only

	def settled_turn_ctx(self, message):
		run_id = f"od109-ctx-{uuid.uuid4().hex[:8]}"
		frappe.get_doc(
			{
				"doctype": TURN,
				"run_id": run_id,
				"conversation": self.conv_b,
				"relay_target_id": "od109",
				"turn_class": "interactive",
				"state": "finalizing",
				"version": 1,
				"seed_message": message,
				"assistant_message": message,
				"enqueued_at": frappe.utils.now(),
				"terminal_payload": "{}",
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
		self.turns.append(run_id)
		turn = frappe.db.get_value(
			TURN,
			run_id,
			["state", "conversation", "assistant_message", "seed_message", "dispatch_payload"],
			as_dict=True,
		)
		return finalize._Ctx(
			run_id=run_id, turn=turn, conversation=self.conv_b, owner=USER_B, errored=False, payload={}
		)
