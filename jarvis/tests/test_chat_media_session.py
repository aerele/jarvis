"""OD-10: chat media from another session is never attached to this conversation.

Two real users (A, B) with real conversations and real session keys. Real code: the
egress parser ``redact_final_with_media``, ``agent_client._chat_final_media_urls``,
``persist_rich_outputs``, ``finalize._effect_rich_outputs``, the recovery helpers, ``save_file``.
Fakes at the boundary only: the block fetcher, the device bearer, the gateway session pool
(post-yield harvest), the realtime publish, the runtime profile, a fake clock.

Fixtures are committed (the code under test commits) and removed by name in the cleanup.
"""

import json
import math
import os
import struct
import uuid
import zlib
from collections import namedtuple
from contextlib import ExitStack, contextmanager
from glob import glob
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import (
	agent_client,
	egress_rules,
	finalize,
	generated_media,
	pump,
	turn_handler,
	turn_recovery,
)
from jarvis.chat.entities import scrub
from jarvis.tests._collaboration_test_site import require_collaboration_test_site
from jarvis.tests._gateway_fixtures import install_synthetic_runtime_profile, synthetic_runtime_profile
from jarvis.tests._share_helpers import as_user, make_message, make_user
from jarvis.tests.test_pump import TEST_USER
from jarvis.tests.test_pump_pipeline import _PipelineCase

CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
TURN = "Jarvis Chat Turn"

USER_A = "od10-a@example.com"
USER_B = "od10-b@example.com"
ROOT = "/srv/test-gateway/media/"
META = "__test_gateway"

TITLE_REFUSED = "chat media: block refused"
TITLE_DRIFT = "chat media: block refused (format drift)"
TITLE_MARKER_NO_BLOCK = "chat media: marker stripped without block"
TITLE_STORED = "chat media: stored media path not fetched"
TITLE_SCAN = "chat recovery: media block scan failed"

Block = namedtuple("Block", "item url att data")


def setUpModule():
	install_synthetic_runtime_profile()


def png(marker: str, width: int = 7, height: int = 5) -> bytes:
	"""A real, decodable PNG whose bytes are unique per ``marker``."""

	def chunk(kind: bytes, data: bytes) -> bytes:
		body = kind + data
		return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

	row = b"\x00" + b"\xff\x00\x00" * width
	return (
		b"\x89PNG\r\n\x1a\n"
		+ chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
		+ chunk(b"tEXt", b"marker\x00" + marker.encode())
		+ chunk(b"IDAT", zlib.compress(row * height))
		+ chunk(b"IEND", b"")
	)


def gateway_key() -> str:
	return f"agent:main:dashboard:{uuid.uuid4()}"


def profile_key(email: str, agent: str = "main") -> str:
	"""The profile form of ``chat/api.py`` (pick a profile): ``scrub`` of the user + epoch ms."""
	return f"agent:{agent}:dashboard:jarvis-chat-{scrub(email)}-{1700000000000 + uuid.uuid4().int % 10**9}"


def outgoing(part: str, att: str, tail: str = "full") -> str:
	return f"/api/chat/media/outgoing/{part}/{att}/{tail}"


def tmsg(role: str, content, seq: int | None = None, **extra) -> dict:
	"""One raw transcript message; ``seq=None`` leaves the metadata out."""
	m = {"role": role, "content": content, **extra}
	if seq is not None:
		m[META] = {"seq": seq}
	return m


def blocks_of(*items) -> list[dict]:
	return [{"type": "image", "url": i["url"], "mimeType": i.get("mime_type", "image/png")} for i in items]


def private_dir() -> str:
	return frappe.get_site_path("private", "files")


class Fakes:
	"""The boundary fakes and the by-name clean-up, shared by every case in this module."""

	def init_fakes(self):
		self.t0 = frappe.utils.add_to_date(frappe.utils.now_datetime(), seconds=-2)
		self.url_bytes: dict[str, bytes] = {}
		self.fetched_urls: list[str] = []
		self.published: list[dict] = []
		self.logged: list[str] = []
		self.histories: list[dict] = []
		self.history_calls: list[str] = []
		self.clock = {"now": 0.0}
		self.uniques: list[str] = []
		self.messages: list[str] = []
		self.conversations: list[str] = []
		self.turns: list[str] = []
		self.addCleanup(self.remove_artifacts)

	# ---- the boundary ------------------------------------------------------ #

	@contextmanager
	def gateway(self):
		real_get_single = frappe.get_single
		real_log_error = frappe.log_error

		def get_single(doctype, *args, **kwargs):
			doc = real_get_single(doctype, *args, **kwargs)
			if doctype == "Jarvis Settings":
				doc.agent_url = "ws://od10-fake:1"  # in memory only, never saved
			return doc

		def log_error(*args, **kwargs):
			doc = real_log_error(*args, **kwargs)
			if doc is not None:
				self.logged.append(doc.name)
			return doc

		def fetch_media_url(_u, _t, url, **kwargs):
			self.fetched_urls.append(url)
			return self.url_bytes.get(url)

		@contextmanager
		def checkout(_url):
			def get_history(key, limit=20):
				self.history_calls.append(key)
				if not self.histories:
					return {"messages": []}
				return self.histories[min(len(self.history_calls) - 1, len(self.histories) - 1)]

			yield SimpleNamespace(get_history=get_history)

		with ExitStack() as stack:
			stack.enter_context(synthetic_runtime_profile())
			stack.enter_context(patch.object(frappe, "get_single", side_effect=get_single))
			stack.enter_context(patch.object(frappe, "log_error", side_effect=log_error))
			stack.enter_context(patch.object(generated_media, "fetch_media_url", side_effect=fetch_media_url))
			stack.enter_context(patch.object(turn_handler.device, "device_bearer", return_value="od10-token"))
			stack.enter_context(
				patch.object(
					turn_handler,
					"_publish_to_user",
					side_effect=lambda _u, payload: self.published.append(payload),
				)
			)
			stack.enter_context(patch.object(turn_recovery, "publish_to_user"))
			stack.enter_context(patch("jarvis.chat.agent_session_pool.checkout", checkout))
			yield

	@contextmanager
	def fake_clock(self):
		def sleep(seconds):
			self.clock["now"] += seconds

		with (
			patch("time.sleep", side_effect=sleep),
			patch("time.monotonic", side_effect=lambda: self.clock["now"]),
		):
			yield

	# ---- fixtures ---------------------------------------------------------- #

	def new_conversation(self, owner, session_key: str = "") -> str:
		with as_user(owner):
			doc = frappe.get_doc({"doctype": CONV, "title": "od10 media"})
			if session_key:
				doc.session_key = session_key
			doc.insert(ignore_permissions=True)
		frappe.db.commit()
		self.conversations.append(doc.name)
		return doc.name

	def assistant_message(self, conversation, content="ok", **values) -> str:
		with as_user("Administrator"):
			name = make_message(conversation, role="assistant", content=content, **values)
		frappe.db.commit()
		self.messages.append(name)
		return name

	def block(
		self, key: str, *, raw: bool = False, att: str | None = None, marker: str | None = None
	) -> Block:
		"""A media block of ``key`` served by the fake gateway (unique bytes unless ``marker`` repeats)."""
		att = att or str(uuid.uuid4())
		self.uniques.append(att)
		url = outgoing(key if raw else quote(key, safe=""), att)
		data = png(marker or f"blk-{att}")
		self.url_bytes[url] = data
		return Block({"url": url, "mime_type": "image/png"}, url, att, data)

	def serve(self, url: str, att: str, data: bytes) -> Block:
		self.uniques.append(att)
		self.url_bytes[url] = data
		return Block({"url": url, "mime_type": "image/png"}, url, att, data)

	def turn_row(self, conversation, message, payload: dict, *, owner=USER_B) -> "finalize._Ctx":
		run_id = f"od10-{uuid.uuid4().hex[:10]}"
		frappe.get_doc(
			{
				"doctype": TURN,
				"run_id": run_id,
				"conversation": conversation,
				"relay_target_id": "od10",
				"turn_class": "interactive",
				"state": "finalizing",
				"version": 1,
				"seed_message": message,
				"assistant_message": message,
				"enqueued_at": frappe.utils.now(),
				"terminal_payload": json.dumps(payload),
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
		self.turns.append(run_id)
		turn = frappe.db.get_value(TURN, run_id, ["state", "conversation", "assistant_message"], as_dict=True)
		return finalize._Ctx(
			run_id=run_id, turn=turn, conversation=conversation, owner=owner, errored=False, payload={}
		)

	# ---- reads ------------------------------------------------------------- #

	def files_on(self, message) -> list[dict]:
		return frappe.get_all(
			"File",
			{"attached_to_doctype": MSG, "attached_to_name": message},
			["name", "owner", "file_url", "file_name"],
		)

	def file_bytes(self, file_row) -> bytes:
		return frappe.get_doc("File", file_row["name"]).get_content()

	def canvas_items(self, message) -> list[dict]:
		return json.loads(frappe.db.get_value(MSG, message, "canvas") or "[]")

	def error_logs(self, title, reference=None) -> list[dict]:
		filters = {"method": title, "creation": [">=", self.t0]}
		if reference:
			filters["reference_name"] = reference
		return frappe.get_all("Error Log", filters, ["name", "error", "reference_name"])

	def canvas_events(self) -> list[dict]:
		return [p for p in self.published if p.get("kind") == "canvas"]

	# ---- deliveries -------------------------------------------------------- #

	def persist(
		self,
		message,
		conversation,
		*,
		rels=None,
		urls=None,
		yield_continuation=False,
		start_ms=0,
		marker_count=0,
	):
		turn_handler.persist_rich_outputs(
			message,
			conversation,
			USER_B,
			f"od10-run-{uuid.uuid4().hex[:6]}",
			start_ms,
			media_rels=rels,
			media_urls=urls,
			yield_continuation=yield_continuation,
			marker_count=marker_count,
		)

	# ---- clean-up ---------------------------------------------------------- #

	def remove_artifacts(self):
		"""By name: the Files on the messages this case made, the Error Logs it caused, the disk
		copies Frappe leaves beside a File, then the Turn rows."""
		previous = frappe.session.user
		frappe.set_user("Administrator")
		files = set(
			frappe.get_all(
				"File", {"attached_to_name": ["in", self.messages or ["-"]], "is_folder": 0}, pluck="name"
			)
		)
		urls = {frappe.db.get_value("File", name, "file_url") for name in files}
		for name in files:
			if frappe.db.exists("File", name):
				frappe.delete_doc("File", name, ignore_permissions=True, force=True)
		frappe.db.delete("Comment", {"reference_name": ["in", [*self.messages, *files] or ["-"]]})
		if self.logged:
			frappe.db.delete("Error Log", {"name": ["in", self.logged]})
		for turn in self.turns:
			frappe.db.delete("Jarvis Turn Effect", {"turn": turn})
			frappe.db.delete(TURN, {"name": turn})
		frappe.db.commit()
		candidates = {os.path.join(private_dir(), os.path.basename(u or "")) for u in urls if u}
		for tag in self.uniques:
			candidates.update(glob(os.path.join(private_dir(), f"*{tag}*")))
		for path in candidates:
			url = f"/private/files/{os.path.basename(path)}"
			if os.path.isfile(path) and not frappe.db.exists("File", {"file_url": url}):
				os.unlink(path)
		frappe.set_user(previous)


class MediaCase(Fakes, FrappeTestCase):
	"""Users A and B, one conversation each (gateway-form keys), unique media for each."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_collaboration_test_site(frappe.local.site)
		cls.created_users = []
		cls.addClassCleanup(cls.drop_users)
		for email in (USER_A, USER_B):
			if not frappe.db.exists("User", email):
				cls.created_users.append(email)
			make_user(email)
		frappe.db.commit()
		for email in (USER_A, USER_B):
			assert "System Manager" not in frappe.get_roles(email), email

	@classmethod
	def drop_users(cls):
		frappe.set_user("Administrator")
		for email in cls.created_users:
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, ignore_permissions=True, force=True)
		frappe.db.commit()

	def setUp(self):
		super().setUp()
		self.previous_user = frappe.session.user
		frappe.set_user("Administrator")
		# Registered first, so it runs LAST: the artifacts of init_fakes go before the rows.
		self.addCleanup(self.remove_fixture)
		self.init_fakes()
		self.key_a, self.key_b = gateway_key(), gateway_key()
		self.conv_a = self.new_conversation(USER_A, self.key_a)
		self.conv_b = self.new_conversation(USER_B, self.key_b)
		tag = uuid.uuid4().hex[:8]
		self.uniques.append(tag)
		self.path_a = f"{ROOT}tool-image-generation/a-{tag}.png"
		self.inbound_a = f"{ROOT}inbound/a-upload-{tag}---{uuid.uuid4()}.png"
		self.path_b = f"{ROOT}tool-image-generation/b-{tag}.png"

	def remove_fixture(self):
		frappe.set_user("Administrator")
		for conversation in self.conversations:
			frappe.db.delete(MSG, {"conversation": conversation})
			frappe.db.delete(TURN, {"conversation": conversation})
			frappe.delete_doc(CONV, conversation, ignore_permissions=True, force=True)
		frappe.db.commit()
		frappe.clear_cache()
		frappe.set_user(self.previous_user)

	def error_text(self, row) -> str:
		"""The WHOLE Error Log row as text, every column."""
		return json.dumps(frappe.get_doc("Error Log", row["name"]).as_dict(), default=str)


class TestPathsAreNeverFetched(MediaCase):
	"""S1: a path the model wrote never becomes a File."""

	def raw_redact(self, raw):
		with self.gateway():
			return egress_rules.redact_final_with_media(raw, conversation=self.conv_b, run_id="od10-redact")

	def test_t1_media_line_of_another_session(self):
		text, rels, stripped = self.raw_redact(f"Here you go.\nMEDIA:{self.path_a}")
		self.assertEqual(rels, [])
		self.assertTrue(stripped)
		self.assertNotIn("MEDIA:", text)
		self.assertNotIn(self.path_a, text)

	def test_t1b_stored_turn_row_path_is_not_fetched(self):
		msg = self.assistant_message(self.conv_b)
		with self.gateway(), patch("requests.get") as request:
			self.persist(msg, self.conv_b, rels=[self.path_a])
		request.assert_not_called()
		self.assertEqual(self.fetched_urls, [])
		self.assertEqual(self.files_on(msg), [])
		self.assertEqual(self.canvas_items(msg), [])
		self.assertEqual(self.canvas_events(), [])
		logs = self.error_logs(TITLE_STORED, msg)
		self.assertEqual(len(logs), 1)
		self.assertNotIn(self.path_a, self.error_text(logs[0]))
		self.assertIn(msg, self.error_text(logs[0]))

	def test_t1b_seed_media_with_no_sources_logs_nothing(self):
		msg = self.assistant_message(self.conv_b)
		with self.gateway():
			self.assertEqual(generated_media.seed_media(msg, "ws://x", "t", []), [])
		self.assertEqual(self.error_logs(TITLE_STORED, msg), [])

	def test_marker_without_a_delivered_block_logs_once_per_message(self):
		msg = self.assistant_message(self.conv_b, content="")
		foreign = self.block(self.key_a)
		_, rels, marker_count = self.raw_redact(f"MEDIA:{self.path_a}\nAttachment: {self.path_b}")
		with self.gateway():
			self.persist(msg, self.conv_b, rels=rels, urls=[foreign.item], marker_count=marker_count)
			self.persist(msg, self.conv_b, marker_count=marker_count)
		logs = self.error_logs(TITLE_MARKER_NO_BLOCK, msg)
		self.assertEqual([log["error"].partition("\n")[0] for log in logs], [f"message={msg} count=2"])
		self.assertNotIn(self.path_a, self.error_text(logs[0]))
		self.assertNotIn(self.path_b, self.error_text(logs[0]))
		self.assertEqual(self.fetched_urls, [])

	def test_marker_with_a_delivered_block_has_no_missing_block_log_on_replay(self):
		msg = self.assistant_message(self.conv_b, content="")
		own = self.block(self.key_b)
		with self.gateway():
			for _ in range(2):
				self.persist(msg, self.conv_b, urls=[own.item], marker_count=1)
		self.assertEqual(len(self.canvas_items(msg)), 1)
		self.assertEqual(self.error_logs(TITLE_MARKER_NO_BLOCK, msg), [])

	def test_pump_finalize_logs_the_marker_count_from_the_stored_terminal(self):
		for count in (2, None):
			with self.subTest(count=count):
				msg = self.assistant_message(self.conv_b, content="")
				payload = {"text": "", "marker_stripped": True}
				if count is not None:
					payload["marker_count"] = count
				ctx = self.turn_row(self.conv_b, msg, payload)
				with self.gateway():
					finalize._effect_rich_outputs(ctx)
					finalize._effect_rich_outputs(ctx)
				logs = self.error_logs(TITLE_MARKER_NO_BLOCK, msg)
				expected = count if count is not None else "unknown"
				self.assertEqual(
					[log["error"].partition("\n")[0] for log in logs], [f"message={msg} count={expected}"]
				)

	def test_t2_embedded_path_of_an_uploaded_image(self):
		text, rels, stripped = self.raw_redact(f"Look at this.\nAttachment: {self.inbound_a}")
		self.assertEqual(rels, [])
		self.assertTrue(stripped)
		self.assertNotIn("Attachment:", text)
		self.assertNotIn("inbound", text)

	def test_t7_path_variants(self):
		inner = f"{ROOT}tool-image-generation/x-{uuid.uuid4().hex[:6]}.png"
		variants = {
			"dotdot": f"MEDIA:{ROOT}../etc/x.png",
			"pct_dotdot": f"MEDIA:{ROOT}%2e%2e/x.png",
			"double_slash": f"MEDIA:{ROOT}/tool-image-generation/x.png",
			"backticks": f"MEDIA:`{inner}`",
			"markdown_image": f"![alt]({inner})",
			"lowercase": f"media:{inner}",
			"file_url": f"MEDIA:file://{inner}",
			"embedded": f"Attachment: {inner}",
		}
		for label, line in variants.items():
			with self.subTest(label):
				text, rels, _ = self.raw_redact(f"before\n{line}\nafter")
				self.assertEqual(rels, [])
				self.assertNotIn("MEDIA:", text)
				self.assertNotIn("media:", text)
				if label in ("markdown_image", "embedded", "backticks", "lowercase", "pct_dotdot"):
					self.assertNotIn(inner, text)


class TestHarvest(MediaCase):
	"""The post-yield harvest takes this session's own block, never a path."""

	def block_message(self, *items, ts=5001):
		return {"role": "assistant", "content": blocks_of(*items), "timestamp": ts}

	def test_t3_harvest_takes_the_block_not_the_path(self):
		blk = self.block(self.key_b)
		msg = self.assistant_message(self.conv_b)
		self.histories = [
			{
				"messages": [
					{"role": "assistant", "content": f"MEDIA:{self.path_b}", "timestamp": 5000},
					self.block_message(blk.item),
				]
			}
		]
		with self.gateway(), self.fake_clock():
			self.persist(msg, self.conv_b, yield_continuation=True, start_ms=1000)
		files = self.files_on(msg)
		self.assertEqual(len(files), 1)
		self.assertEqual(self.file_bytes(files[0]), blk.data)
		self.assertEqual(self.history_calls[:1], [self.key_b])

	def test_t3b_yield_final_with_only_a_path_still_runs_the_harvest(self):
		blk = self.block(self.key_b)
		msg = self.assistant_message(self.conv_b)
		with self.gateway():
			_, rels, stripped = egress_rules.redact_final_with_media(
				f"On it.\nMEDIA:{self.path_b}", conversation=self.conv_b, run_id="od10-t3b"
			)
		self.assertEqual(rels, [])
		self.assertTrue(stripped)
		self.histories = [{"messages": []}, {"messages": [self.block_message(blk.item)]}]
		with self.gateway(), self.fake_clock():
			self.persist(msg, self.conv_b, rels=rels or None, yield_continuation=True, start_ms=1000)
		self.assertGreaterEqual(len(self.history_calls), 2)
		self.assertEqual(set(self.history_calls), {self.key_b})
		files = self.files_on(msg)
		self.assertEqual(len(files), 1)
		self.assertEqual(self.file_bytes(files[0]), blk.data)

	def test_t3c_only_paths_in_history_polls_to_the_deadline(self):
		self.histories = [
			{"messages": [{"role": "assistant", "content": f"MEDIA:{self.path_b}", "timestamp": 5000}]}
		]
		with self.gateway(), self.fake_clock():
			result = turn_handler._harvest_post_yield_media(self.conv_b, 1000)
		self.assertEqual(result, ([], []))
		polls = (
			math.ceil(turn_handler._YIELD_MEDIA_POLL_TIMEOUT_S / turn_handler._YIELD_MEDIA_POLL_INTERVAL_S)
			+ 1
		)
		self.assertEqual(len(self.history_calls), polls)
		self.assertEqual(set(self.history_calls), {self.key_b})

	def test_harvest_polls_past_foreign_blocks_and_fetches_the_later_own_block(self):
		msg = self.assistant_message(self.conv_b)
		foreign = [self.block(self.key_a) for _ in range(9)]
		own = self.block(self.key_b)
		self.histories = [
			{"messages": [self.block_message(*(block.item for block in foreign))]},
			{"messages": [self.block_message(*(block.item for block in [*foreign, own]))]},
		]
		with self.gateway(), self.fake_clock():
			self.persist(msg, self.conv_b, yield_continuation=True, start_ms=1000)
		self.assertEqual(self.history_calls, [self.key_b, self.key_b])
		self.assertEqual(self.fetched_urls, [own.url])
		self.assertEqual([self.file_bytes(f) for f in self.files_on(msg)], [own.data])
		logs = self.error_logs(TITLE_REFUSED, msg)
		self.assertEqual(len(logs), 1)
		self.assertIn("other_session=9", self.error_text(logs[0]))

	def test_t3d_the_same_image_posted_as_two_blocks_gives_one_file(self):
		x = self.block(self.key_b, marker="same-bytes")
		y = self.block(self.key_b, marker="same-bytes")
		self.assertEqual(x.data, y.data)
		msg = self.assistant_message(self.conv_b)
		self.histories = [
			{
				"messages": [
					{
						"role": "assistant",
						"content": [{"type": "text", "text": f"MEDIA:{self.path_b}"}, *blocks_of(x.item)],
						"timestamp": 5000,
					},
					self.block_message(y.item),
				]
			}
		]
		with self.gateway(), self.fake_clock():
			self.persist(msg, self.conv_b, yield_continuation=True, start_ms=1000)
		self.assertEqual(len(self.files_on(msg)), 1)
		self.assertEqual(len(self.canvas_items(msg)), 1)

	def test_scan_filters_timestamp_and_role_on_block_messages(self):
		blk = self.block(self.key_b)
		old = self.block_message(blk.item, ts=500)
		user = {**self.block_message(blk.item), "role": "user"}
		no_ts = {"role": "assistant", "content": blocks_of(blk.item)}
		current = self.block(self.key_b)
		current_no_ts = {"role": "assistant", "content": blocks_of(current.item)}
		self.assertEqual(turn_handler._scan_history_for_media([old, user], 1000), ([], []))
		self.assertEqual(
			turn_handler._scan_history_for_media([no_ts, user, current_no_ts], 1000), ([], [current.item])
		)


class TestBlocksAreBoundToTheSession(MediaCase):
	"""S2: a block is fetched only when its URL names this conversation's session key."""

	def seed(self, msg, items):
		with self.gateway():
			return generated_media.seed_media_urls(msg, "ws://od10-fake:1", "tok", items)

	def test_t4_block_of_another_session_is_refused(self):
		keys = {
			"gateway form": (gateway_key(), None),
			"profile form": (profile_key(USER_A), None),
		}
		for label, (key_a, _) in keys.items():
			with self.subTest(label):
				blk = self.block(key_a)
				msg = self.assistant_message(self.conv_b)
				items = self.seed(msg, [blk.item])
				self.assertEqual(items, [])
				self.assertEqual(self.fetched_urls, [])
				self.assertEqual(self.files_on(msg), [])
				logs = self.error_logs(TITLE_REFUSED, msg)
				self.assertEqual(len(logs), 1)
				text = self.error_text(logs[0])
				self.assertIn("other_session=1", text)
				self.assertIn(msg, text)
				self.assertIn(self.conv_b, text)
				self.assertIn(blk.att, text)
				tail = key_a.rsplit(":", 1)[-1] if label == "gateway form" else key_a.rsplit("-", 1)[-1]
				for secret in (key_a, quote(key_a, safe=""), tail, self.key_b, quote(self.key_b, safe="")):
					self.assertNotIn(secret, text)

	def test_t5_own_blocks_are_delivered(self):
		# ``session_key`` is unique on Jarvis Conversation: every subtest gets its own key.
		makers = {
			"gateway": gateway_key,
			"profile": lambda: profile_key(USER_B),
			"profile role id": lambda: profile_key(USER_B, agent="role-x_y"),
		}
		for label, make_key in makers.items():
			for raw in (False, True):
				with self.subTest(f"{label} raw={raw}"):
					key = make_key()
					conv = self.new_conversation(USER_B, key)
					blk = self.block(key, raw=raw)
					msg = self.assistant_message(conv)
					with self.gateway():
						items = generated_media.seed_media_urls(msg, "ws://od10-fake:1", "tok", [blk.item])
					self.assertEqual(len(items), 1)
					files = self.files_on(msg)
					self.assertEqual(len(files), 1)
					self.assertEqual(self.file_bytes(files[0]), blk.data)
					self.assertEqual(self.error_logs(TITLE_REFUSED, msg), [])

	def variants(self):
		kb, att = self.key_b, str(uuid.uuid4())
		part = quote(kb, safe="")
		a_part = quote(self.key_a, safe="")
		return [
			("full.png", outgoing(part, att, "full.png"), "bad_shape", self.key_b),
			("swap one char for %2F", outgoing(quote(kb[:-1], safe="") + "%2F", att), "other_session", kb),
			("double encoded", outgoing(quote(part, safe=""), att), "other_session", kb),
			("fullX", outgoing(part, att, "fullX"), "bad_shape", kb),
			("query", outgoing(part, att, "full?x=1"), "bad_shape", kb),
			("trailing slash", outgoing(part, att, "full/"), "bad_shape", kb),
			("thumbnail", outgoing(part, att, "thumbnail"), "bad_shape", kb),
			("upper-case id", outgoing(part, att.upper()), "bad_shape", kb),
			("A key, B id", outgoing(a_part, att), "other_session", kb),
			("prefix of B key", outgoing(quote(kb[:-3], safe=""), att), "other_session", kb),
			("B key plus suffix", outgoing(quote(kb + "x", safe=""), att), "other_session", kb),
			("%2F in the part", outgoing(part + "%2F", att), "other_session", kb),
			("%zz", outgoing(part + "%zz", att), "bad_escape", kb),
			("%ff bad utf-8", outgoing(part + "%ff", att), "bad_escape", kb),
			("empty conversation key", outgoing(part, att), "empty_key", ""),
		], att

	def test_t6_variants_through_persist_rich_outputs_and_a_turn_row(self):
		cases, att = self.variants()
		for via in ("direct", "turn row"):
			for label, url, reason, conv_key in cases:
				with self.subTest(f"{via}: {label}"):
					# ``session_key`` is unique: reuse B's conversation; the empty-key variant clears
					# the key for this subtest and restores it after.
					conv = self.conv_b
					frappe.db.set_value(CONV, conv, "session_key", conv_key or None, update_modified=False)
					self.addCleanup(
						frappe.db.set_value, CONV, conv, "session_key", self.key_b, update_modified=False
					)
					msg = self.assistant_message(conv)
					item = self.serve(url, att, png(f"v-{uuid.uuid4()}")).item
					with self.gateway():
						if via == "direct":
							self.persist(msg, conv, urls=[item])
						else:
							ctx = self.turn_row(conv, msg, {"text": "ok", "media_urls": [item]})
							finalize._effect_rich_outputs(ctx)
					self.assertEqual(self.fetched_urls, [])
					self.assertEqual(self.files_on(msg), [])
					title = TITLE_DRIFT if reason in ("bad_shape", "bad_escape") else TITLE_REFUSED
					logs = self.error_logs(title, msg)
					self.assertEqual(len(logs), 1)
					self.assertIn(f"{reason}=1", self.error_text(logs[0]))

	def test_gateway_candidates_log_format_drift_and_session_refusals_separately(self):
		own = self.block(self.key_b)
		foreign = self.block(self.key_a)
		bad_shape = {**own.item, "url": own.url.removesuffix("/full") + "/download"}
		bad_escape = {**own.item, "url": outgoing("%ff", own.att)}
		payload = {"message": tmsg("assistant", blocks_of(bad_shape, foreign.item, bad_escape, own.item))}
		msg = self.assistant_message(self.conv_b)
		self.seed(msg, agent_client._chat_final_media_urls(payload))
		self.assertEqual(self.fetched_urls, [own.url])
		drift_logs = self.error_logs(TITLE_DRIFT, msg)
		session_logs = self.error_logs(TITLE_REFUSED, msg)
		self.assertEqual(len(drift_logs), 1)
		self.assertEqual(len(session_logs), 1)
		drift_text = self.error_text(drift_logs[0])
		session_text = self.error_text(session_logs[0])
		self.assertIn("reasons: bad_escape=1, bad_shape=1\n", drift_logs[0]["error"])
		self.assertIn("reasons: other_session=1\n", session_logs[0]["error"])
		for item in (bad_shape, foreign.item, bad_escape, own.item):
			self.assertNotIn(item["url"], drift_text + session_text)

	def test_t8_mixed_turn(self):
		own, foreign = self.block(self.key_b), self.block(self.key_a)
		msg = self.assistant_message(self.conv_b)
		with self.gateway():
			_, rels, _ = egress_rules.redact_final_with_media(
				f"Here.\nMEDIA:{self.path_a}", conversation=self.conv_b, run_id="od10-t8"
			)
			self.persist(msg, self.conv_b, rels=rels or None, urls=[foreign.item, own.item])
		files = self.files_on(msg)
		self.assertEqual(len(files), 1)
		self.assertEqual(self.file_bytes(files[0]), own.data)
		self.assertEqual(self.fetched_urls, [own.url])
		logs = self.error_logs(TITLE_REFUSED, msg)
		self.assertEqual(len(logs), 1)
		self.assertIn("other_session=1", self.error_text(logs[0]))

	def test_t9_pump_shape_through_the_real_finalize_effect(self):
		own, foreign = self.block(self.key_b), self.block(self.key_a)
		msg = self.assistant_message(self.conv_b)
		ctx = self.turn_row(
			self.conv_b,
			msg,
			{"text": "ok", "media_rels": [self.path_a], "media_urls": [foreign.item, own.item]},
		)
		with self.gateway():
			finalize._effect_rich_outputs(ctx)
		files = self.files_on(msg)
		self.assertEqual(len(files), 1)
		self.assertEqual(self.file_bytes(files[0]), own.data)

	def test_t10_a_failing_logger_never_stops_valid_items(self):
		own, foreign = self.block(self.key_b), self.block(self.key_a)
		msg = self.assistant_message(self.conv_b)
		with self.gateway(), patch.object(frappe, "log_error", side_effect=RuntimeError("logger down")):
			items = generated_media.seed_media_urls(msg, "ws://x", "tok", [foreign.item, own.item])
			stored = generated_media.seed_media(msg, "ws://x", "tok", [self.path_a])
		self.assertEqual(len(items), 1)
		self.assertEqual(stored, [])
		files = self.files_on(msg)
		self.assertEqual(len(files), 1)
		self.assertEqual(len(self.canvas_items(msg)), 1)
		self.assertEqual(self.fetched_urls, [own.url])

	def test_t11_no_input_means_no_database_read(self):
		msg = self.assistant_message(self.conv_b)
		reads = []
		with (
			self.gateway(),
			patch.object(frappe.db, "sql", side_effect=lambda *a, **k: reads.append("sql")),
			patch.object(frappe.db, "get_value", side_effect=lambda *a, **k: reads.append("get_value")),
		):
			self.assertEqual(generated_media.seed_media_urls(msg, "ws://x", "tok", []), [])
		self.assertEqual(reads, [])

	def test_duplicate_lookup_is_scoped_to_this_message(self):
		"""The same bytes on ANOTHER message must not hide this message's image."""
		first = self.block(self.key_b, marker="shared")
		second = self.block(self.key_b, marker="shared")
		msg_one = self.assistant_message(self.conv_b)
		msg_two = self.assistant_message(self.conv_b)
		with self.gateway():
			generated_media.seed_media_urls(msg_one, "ws://x", "tok", [first.item])
			generated_media.seed_media_urls(msg_two, "ws://x", "tok", [second.item])
		self.assertEqual(len(self.files_on(msg_one)), 1)
		self.assertEqual(len(self.files_on(msg_two)), 1)
		self.assertEqual(len(self.fetched_urls), 2)

	def test_r5_one_image_posted_as_two_blocks_gives_one_file(self):
		x = self.block(self.key_b, marker="twice")
		y = self.block(self.key_b, marker="twice")
		msg = self.assistant_message(self.conv_b)
		with self.gateway():
			generated_media.seed_media_urls(msg, "ws://x", "tok", [x.item, y.item])
		self.assertEqual(len(self.files_on(msg)), 1)
		self.assertEqual(len(self.canvas_items(msg)), 1)
		# a retry of the same effect adds nothing
		with self.gateway():
			generated_media.seed_media_urls(msg, "ws://x", "tok", [x.item, y.item])
		self.assertEqual(len(self.files_on(msg)), 1)


class TestSeamEdges(MediaCase):
	"""Branches of ``seed_media_urls`` the other cases reach only indirectly."""

	def test_same_bytes_already_on_this_message_are_not_saved_again(self):
		first = self.block(self.key_b, marker="again")
		second = self.block(self.key_b, marker="again")  # another attachment id, the same bytes
		msg = self.assistant_message(self.conv_b)
		with self.gateway():
			generated_media.seed_media_urls(msg, "ws://x", "tok", [first.item])
			generated_media.seed_media_urls(msg, "ws://x", "tok", [second.item])
		self.assertEqual(len(self.files_on(msg)), 1)
		self.assertEqual(len(self.canvas_items(msg)), 1)
		self.assertEqual(self.fetched_urls, [first.url, second.url])

	def test_existing_file_without_a_canvas_reference_is_displayed_on_retry(self):
		first = self.block(self.key_b, marker="orphaned-canvas")
		second = self.block(self.key_b, marker="orphaned-canvas")
		msg = self.assistant_message(self.conv_b)
		with self.gateway():
			generated_media.seed_media_urls(msg, "ws://x", "tok", [first.item])
			files = self.files_on(msg)
			frappe.db.set_value(MSG, msg, "canvas", "[]")
			items = generated_media.seed_media_urls(msg, "ws://x", "tok", [second.item])
		self.assertEqual(len(files), 1)
		self.assertEqual(self.files_on(msg), files)
		self.assertEqual(self.canvas_items(msg), items)
		self.assertEqual([(i["source"], i["file_url"]) for i in items], [(second.att, files[0]["file_url"])])

	def test_a_failing_duplicate_lookup_fails_open(self):
		blk = self.block(self.key_b)
		msg = self.assistant_message(self.conv_b)
		real = frappe.get_all

		def get_all(doctype, *args, **kwargs):
			if doctype == "File" and "content_hash" in (kwargs.get("filters") or {}):
				raise RuntimeError("lookup down")
			return real(doctype, *args, **kwargs)

		with self.gateway(), patch.object(frappe, "get_all", side_effect=get_all):
			items = generated_media.seed_media_urls(msg, "ws://x", "tok", [blk.item])
		self.assertEqual(len(items), 1)
		self.assertEqual(len(self.files_on(msg)), 1)

	def test_items_that_are_not_blocks_are_skipped(self):
		own = self.block(self.key_b)
		msg = self.assistant_message(self.conv_b)
		junk = [None, "text", 5, {}, {"url": ""}, {"url": 5}, {"url": None}]
		with self.gateway():
			items = generated_media.seed_media_urls(msg, "ws://x", "tok", [*junk, own.item])
		self.assertEqual(len(items), 1)
		self.assertEqual(self.fetched_urls, [own.url])
		logs = self.error_logs(TITLE_DRIFT, msg)
		self.assertEqual(len(logs), 1)
		self.assertIn("bad_shape=1", self.error_text(logs[0]))  # only the non-str url


class TestWindowMediaUrls(MediaCase):
	"""A1: the helper that takes a recovered turn's own blocks from the raw transcript."""

	def setUp(self):
		super().setUp()
		self.b = [self.block(self.key_b) for _ in range(12)]

	def urls(self, messages, **kwargs) -> list[str]:
		with synthetic_runtime_profile():
			return [i["url"] for i in turn_recovery._window_media_urls(messages, **kwargs)]

	def test_r4b_first_turn_takes_the_block_after_the_newest_user_message(self):
		messages = [
			tmsg("user", "draw it", 1),
			tmsg("assistant", f"MEDIA:{self.path_b}", 2),
			tmsg("assistant", blocks_of(self.b[0].item), 3),
		]
		self.assertEqual(self.urls(messages, min_seq=0), [self.b[0].url])

	def test_r4c_an_earlier_turn_is_not_collected(self):
		messages = [
			tmsg("user", "first", 1),
			tmsg("assistant", blocks_of(self.b[0].item), 2),
			tmsg("user", "second", 3),
			tmsg("assistant", "narration", 4),
			tmsg("assistant", blocks_of(self.b[1].item), 5),
		]
		self.assertEqual(self.urls(messages, min_seq=0), [self.b[1].url])

	def test_r4d_no_user_message_in_the_list_takes_every_assistant_block(self):
		messages = [
			tmsg("assistant", blocks_of(self.b[0].item), 7),
			tmsg("assistant", blocks_of(self.b[1].item), 8),
		]
		self.assertEqual(self.urls(messages, min_seq=0), [self.b[0].url, self.b[1].url])

	def test_bounds_with_a_watermark(self):
		messages = [
			tmsg("assistant", blocks_of(self.b[0].item), 5),
			tmsg("user", blocks_of(self.b[1].item), 11),
			tmsg("assistant", blocks_of(self.b[2].item), 12),
			tmsg("assistant", blocks_of(self.b[3].item), 30),
			tmsg("assistant", blocks_of(self.b[4].item), 31),
		]
		self.assertEqual(self.urls(messages, min_seq=10, max_seq=30), [self.b[2].url, self.b[3].url])
		# the bounds are exclusive below (``seq > min_seq``) and inclusive above (``seq <= max_seq``)
		edge = [
			tmsg("assistant", blocks_of(self.b[5].item), 10),
			tmsg("assistant", blocks_of(self.b[6].item), 11),
			tmsg("assistant", blocks_of(self.b[7].item), 30),
			tmsg("assistant", blocks_of(self.b[8].item), 31),
		]
		self.assertEqual(self.urls(edge, min_seq=10, max_seq=30), [self.b[6].url, self.b[7].url])

	def test_cap_applies_to_the_first_eight_distinct_matching_blocks_after_recovery_scan(self):
		foreign = [self.block(self.key_a) for _ in range(9)]
		messages = [
			tmsg("assistant", blocks_of(*(b.item for b in [*foreign, self.b[0]])), 11),
			tmsg("assistant", blocks_of(*(b.item for b in self.b[:10])), 12),
		]
		msg = self.assistant_message(self.conv_b)
		with self.gateway():
			candidates = turn_recovery._window_media_urls(messages, min_seq=10)
			items = generated_media.seed_media_urls(msg, "ws://x", "tok", candidates)
			replay = generated_media.seed_media_urls(msg, "ws://x", "tok", candidates)
		self.assertEqual(self.fetched_urls, [b.url for b in self.b[:8]])
		self.assertEqual([item["source"] for item in items], [b.att for b in self.b[:8]])
		self.assertEqual(replay, [])

	def test_r7_totality(self):
		good = tmsg("assistant", blocks_of(self.b[0].item), 3)
		garbage = [
			None,
			"text",
			5,
			[],
			{"role": "assistant"},
			{"role": "assistant", "content": "str"},
			{"role": "assistant", "content": 5},
			{
				"role": "assistant",
				"content": [None, 3, {"type": "image"}, {"type": "attachment", "attachment": 1}],
			},
			{"role": None, "content": []},
			{"role": "assistant", "content": blocks_of(self.b[1].item), META: {"seq": "x"}},
		]
		result = self.urls([*garbage, good], min_seq=0)
		self.assertIn(self.b[0].url, result)

	def test_r7b_missing_seq_uses_transcript_order_and_logs_nothing(self):
		messages = [
			tmsg("user", "one"),
			tmsg("assistant", blocks_of(self.b[0].item)),
			tmsg("user", "two"),
			tmsg("assistant", blocks_of(self.b[1].item)),
		]
		with patch.object(frappe, "log_error") as log:
			self.assertEqual(self.urls(messages, min_seq=0), [self.b[1].url])
			bad_meta = [
				tmsg("user", "q"),
				{**tmsg("assistant", blocks_of(self.b[2].item)), META: {"seq": None}},
				{**tmsg("assistant", blocks_of(self.b[3].item)), META: "not a dict"},
			]
			self.assertEqual(self.urls(bad_meta, min_seq=0), [self.b[2].url, self.b[3].url])
		log.assert_not_called()

	def test_r7b_a_message_that_really_raises_logs_once_and_keeps_the_others(self):
		bad_item = self.b[1].item
		messages = [
			tmsg("assistant", blocks_of(self.b[0].item), 11),
			tmsg("assistant", blocks_of(bad_item), 12),
			tmsg("assistant", blocks_of(self.b[2].item), 13),
		]
		real = agent_client._chat_final_media_urls

		def flaky(payload):
			if payload["message"].get("content") == blocks_of(bad_item):
				raise RuntimeError(f"parse failed for {bad_item['url']}")
			return real(payload)

		with (
			patch.object(agent_client, "_chat_final_media_urls", side_effect=flaky),
			patch.object(frappe, "log_error") as log,
		):
			self.assertEqual(
				self.urls(messages, min_seq=10, message_id="MSG-1"), [self.b[0].url, self.b[2].url]
			)
		log.assert_called_once()
		self.assertEqual(log.call_args.kwargs["title"], TITLE_SCAN)
		self.assertEqual(log.call_args.kwargs["reference_name"], "MSG-1")
		message = log.call_args.kwargs["message"]
		self.assertIn("message=MSG-1", message)
		self.assertIn("flaky:", message)
		self.assertNotIn(bad_item["url"], message)


class TestSnapshotRecovery(MediaCase):
	"""R1: the real ``recover_now`` -> ``_recover_one`` -> ``_finalize`` -> ``persist_rich_outputs``."""

	def recovering_message(self, conversation, watermark, **values):
		return self.assistant_message(
			conversation,
			"partial",
			streaming=1,
			recovering=1,
			recovery_started_at=frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-5),
			agent_seq_watermark=watermark,
			**values,
		)

	def fake_session(self, key, messages):
		sess = SimpleNamespace(
			get_session_messages=lambda k, limit=50: messages if k == key else [],
			is_run_active=lambda k, timeout_s=None: False,
		)

		@contextmanager
		def connection(_url):
			yield sess

		return connection

	def run_recovery(self, conversation, key, messages):
		with (
			self.gateway(),
			patch.object(turn_recovery, "_recovery_connection", self.fake_session(key, messages)),
		):
			return turn_recovery.recover_now(conversation)

	def test_r1_snapshot_recovery_delivers_only_its_own_in_window_block(self):
		self.assertEqual(self.key_b, frappe.db.get_value(CONV, self.conv_b, "session_key"))
		msg = self.recovering_message(self.conv_b, watermark=10)
		self.assistant_message(self.conv_b, "next turn", agent_seq_watermark=30)  # max_seq = 30
		below, below_after_user, user_blk, wanted, foreign, above = (
			self.block(self.key_b),
			self.block(self.key_b),
			self.block(self.key_b),
			self.block(self.key_b),
			self.block(self.key_a),
			self.block(self.key_b),
		)
		# ``below_after_user`` follows the newest user message and sits at or below ``min_seq``: only
		# the watermark keeps it out (the first-turn user boundary alone would take it).
		messages = [
			tmsg("assistant", blocks_of(below.item), 5),
			tmsg("user", blocks_of(user_blk.item), 6),
			tmsg("assistant", blocks_of(below_after_user.item), 10),
			tmsg("assistant", f"Done.\nMEDIA:{self.path_b}", 12),
			tmsg("assistant", blocks_of(wanted.item), 13),
			tmsg("assistant", blocks_of(foreign.item), 14),
			tmsg("assistant", blocks_of(above.item), 40),
		]
		self.assertEqual(self.run_recovery(self.conv_b, self.key_b, messages), "finalized")
		self.assertEqual(frappe.db.get_value(MSG, msg, "content"), "Done.")
		files = self.files_on(msg)
		self.assertEqual([self.file_bytes(f) for f in files], [wanted.data])
		logs = self.error_logs(TITLE_REFUSED, msg)
		self.assertEqual(len(logs), 1)
		self.assertIn("other_session=1", self.error_text(logs[0]))
		self.assertEqual(sorted(self.fetched_urls), sorted([wanted.url]))

	def test_snapshot_recovery_of_a_text_only_window_delivers_nothing(self):
		msg = self.recovering_message(self.conv_b, watermark=0)
		self.assertEqual(
			self.run_recovery(self.conv_b, self.key_b, [tmsg("assistant", f"Hi\nMEDIA:{self.path_b}", 2)]),
			"finalized",
		)
		self.assertEqual(self.files_on(msg), [])
		self.assertEqual(self.fetched_urls, [])
		logs = self.error_logs(TITLE_MARKER_NO_BLOCK, msg)
		self.assertEqual([log["error"].partition("\n")[0] for log in logs], [f"message={msg} count=1"])

	def test_finalize_passes_media_urls_on(self):
		msg = self.recovering_message(self.conv_b, watermark=0)
		blk = self.block(self.key_b)
		self.run_recovery(
			self.conv_b, self.key_b, [tmsg("assistant", "x", 1), tmsg("assistant", blocks_of(blk.item), 2)]
		)
		self.assertEqual([self.file_bytes(f) for f in self.files_on(msg)], [blk.data])


class TestPumpRecovery(Fakes, _PipelineCase):
	"""R2, R3, R8, R9: the pump's missed-terminal recovery carries the window's blocks."""

	def setUp(self):
		super().setUp()
		self.init_fakes()
		self.key = gateway_key()
		self.other_key = gateway_key()

	def tearDown(self):
		self.remove_artifacts()
		super().tearDown()

	def conversation(self) -> str:
		conv = self._mk_conv()
		frappe.db.set_value(CONV, conv, "session_key", self.key, update_modified=False)
		frappe.db.commit()
		self.conversations.append(conv)
		return conv

	def message(self, conv, **kwargs) -> str:
		name = self._mk_msg(conv, **kwargs)
		self.messages.append(name)
		return name

	def seed_streaming_gone(self, conv, rid, *, watermark, last_event_seq=3, dispatched_ago_s=0):
		seed = self.message(conv, content="draw it")
		amsg = self.message(
			conv, role="assistant", content="partial", streaming=1, agent_seq_watermark=watermark
		)
		epoch = self._acquire_fresh("od10rec")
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
			dispatch_payload=json.dumps({"session_key": self.key}),
		)
		self.turns.append(rid)
		return amsg, epoch

	def ctx_for(self, double, epoch):
		deps = self._deps(
			double=double, snapshot=lambda ctx: {"gateway_active": 0, "active_session_keys": set()}
		)
		ctx = pump.PumpContext(
			relay_target_id=self._target,
			epoch=epoch,
			holder="od10rec",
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

	def transcript(self):
		own, foreign = self.block(self.key), self.block(self.other_key)
		below, below2, above = self.block(self.key), self.block(self.key), self.block(self.key)
		messages = [
			tmsg("assistant", blocks_of(below.item), 5),
			tmsg("user", "draw it", 6),
			tmsg("assistant", blocks_of(below2.item), 10),
			tmsg("assistant", f"Here.\nMEDIA:{ROOT}tool-image-generation/p.png", 12),
			tmsg("assistant", blocks_of(own.item), 13, stopReason="stop"),
			tmsg("assistant", blocks_of(foreign.item), 14, stopReason="stop"),
			tmsg("assistant", blocks_of(above.item), 40),
		]
		return messages, own, foreign

	def finalize_ctx(self, conv, rid, amsg):
		turn = frappe.db.get_value(TURN, rid, ["state", "conversation", "assistant_message"], as_dict=True)
		return finalize._Ctx(
			run_id=rid, turn=turn, conversation=conv, owner=TEST_USER, errored=False, payload={}
		)

	def recover(self, rid, *, quiet=False):
		conv = self.conversation()
		amsg, epoch = self.seed_streaming_gone(
			conv, rid, watermark=10, last_event_seq=0 if quiet else 3, dispatched_ago_s=120 if quiet else 0
		)
		self.message(conv, role="assistant", content="next turn", agent_seq_watermark=30)  # max_seq
		messages, own, foreign = self.transcript()
		double = self._double()
		double.arm_sessions_get(self.key, messages)
		ctx = self.ctx_for(double, epoch)
		pump._reconcile_on_start(ctx)
		self._pump_until(ctx, lambda: self._state(rid) in ("errored", "finalizing", "done"))
		return conv, amsg, own, foreign

	def payload_of(self, rid) -> dict:
		return json.loads(self._val(rid, "terminal_payload") or "{}")

	def test_r2_pump_recovery_carries_the_window_blocks_and_finalize_delivers_own(self):
		rid = "od10_r2"
		conv, amsg, own, foreign = self.recover(rid)
		self.assertEqual(self._state(rid), "finalizing")
		self.assertEqual(frappe.db.get_value(MSG, amsg, "content"), "Here.")
		self.assertEqual(
			[i["url"] for i in self.payload_of(rid).get("media_urls", [])], [own.url, foreign.url]
		)
		with self.gateway():
			finalize._effect_rich_outputs(self.finalize_ctx(conv, rid, amsg))
		self.assertEqual([self.file_bytes(f) for f in self.files_on(amsg)], [own.data])
		logs = self.error_logs(TITLE_REFUSED, amsg)
		self.assertEqual(len(logs), 1)
		self.assertIn("other_session=1", logs[0]["error"])

	def test_r3_quiet_pump_turn_carries_the_window_blocks(self):
		rid = "od10_r3"
		conv, amsg, own, foreign = self.recover(rid, quiet=True)
		self.assertEqual(self._state(rid), "finalizing")
		self.assertEqual(
			[i["url"] for i in self.payload_of(rid).get("media_urls", [])], [own.url, foreign.url]
		)

	def test_r8_a_key_change_after_dispatch_refuses_and_still_settles_the_text(self):
		rid = "od10_r8"
		conv, amsg, own, foreign = self.recover(rid)
		frappe.db.set_value(CONV, conv, "session_key", gateway_key(), update_modified=False)
		frappe.db.commit()
		with self.gateway():
			finalize._effect_rich_outputs(self.finalize_ctx(conv, rid, amsg))
		self.assertEqual(self._state(rid), "finalizing")
		self.assertEqual(frappe.db.get_value(MSG, amsg, "content"), "Here.")
		self.assertEqual(self.fetched_urls, [])
		self.assertEqual(self.files_on(amsg), [])
		logs = self.error_logs(TITLE_REFUSED, amsg)
		self.assertEqual(len(logs), 1)
		self.assertIn("other_session=2", logs[0]["error"])

	def test_r9_replays_give_one_file_and_one_payload(self):
		rid = "od10_r9"
		conv, amsg, own, foreign = self.recover(rid)
		before = self.payload_of(rid)
		with self.gateway():
			ctx = self.finalize_ctx(conv, rid, amsg)
			finalize._effect_rich_outputs(ctx)
			finalize._effect_rich_outputs(ctx)
		self.assertEqual(self.payload_of(rid), before)
		self.assertEqual([self.file_bytes(f) for f in self.files_on(amsg)], [own.data])

	def test_r9_the_observe_replay_writes_the_same_payload(self):
		conv = self.conversation()
		rid = "od10_r9b"
		amsg, epoch = self.seed_streaming_gone(conv, rid, watermark=10)
		self.message(conv, role="assistant", content="next turn", agent_seq_watermark=30)
		messages, own, _ = self.transcript()
		double = self._double()
		double.arm_sessions_get(self.key, messages)
		ctx = self.ctx_for(double, epoch)
		sent = []
		real_observe = pump.ts.mark_terminal_observed
		failed = []
		real_set_value = frappe.db.set_value

		def observe(run_id, version, epoch_, kind, payload):
			sent.append(json.dumps(payload, sort_keys=True))
			return real_observe(run_id, version, epoch_, kind, payload)

		def set_value(dt, name, fieldname=None, *args, **kwargs):
			if dt == TURN and fieldname == "was_recovered" and not failed:
				failed.append(1)
				raise frappe.QueryDeadlockError("1020 record has changed")
			return real_set_value(dt, name, fieldname, *args, **kwargs)

		with (
			patch.object(pump.ts, "mark_terminal_observed", side_effect=observe),
			patch.object(frappe.db, "set_value", side_effect=set_value),
		):
			pump._reconcile_on_start(ctx)
			self._pump_until(ctx, lambda: self._state(rid) in ("errored", "finalizing", "done"))
		self.assertEqual(self._state(rid), "finalizing")
		self.assertEqual(len(sent), 2, "the observe step ran twice")
		self.assertEqual(sent[0], sent[1])
		self.assertEqual(len(self.payload_of(rid)["media_urls"]), 2)
