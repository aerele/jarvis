"""OD-7: the tenant-wide codex image pull must never attach an image to a chat turn.

The fleet listing behind ``admin_client.get_generated_media`` reads ONE ``codex-home`` that every
user and session of the tenant shares, and the wire carries no session, turn or user id. Before the
fix, user B's reply (any reply containing the word ``imagegen``) took every image written in
``[turn start - 60 s, finalize]``, including user A's.

Real users, real conversations and messages, real ``save_file``, the real pump effect
``finalize._effect_rich_outputs`` and the real ``persist_rich_outputs``. Only the gateway edge is
patched. The fake fleet source applies the REAL listing rules (``FakeFleet``). Fixtures are
committed (the code under test commits) and removed in ``tearDown``.
"""

import ast
import base64
import json
import logging
import os
import shutil
import struct
import tempfile
import time
import uuid
import zlib
from contextlib import ExitStack
from glob import glob
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import quote

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils.file_manager import get_content_hash

import jarvis
from jarvis.chat import agent_client, finalize, generated_media, turn_handler
from jarvis.permissions import ensure_jarvis_admin_role, ensure_jarvis_user_role
from jarvis.tests._collaboration_test_site import require_collaboration_test_site
from jarvis.tests._gateway_fixtures import synthetic_runtime_profile
from jarvis.tests._share_helpers import as_user, make_message, make_user

CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
TURN = "Jarvis Chat Turn"

USER_A = "od7-user-a@example.com"
USER_B = "od7-user-b@example.com"
USERS = (USER_A, USER_B)

LOGGER_NAME = "jarvis.chat.generated_media"
IMAGEGEN_ERROR_TITLES = (
	"chat worker: generated-image persist failed",
	"chat worker: get_generated_media failed",
	"chat worker: save generated image failed",
)
ERROR_TITLES = (
	*IMAGEGEN_ERROR_TITLES,
	"chat worker: save native media failed",
	"chat worker: save gateway media block failed",
	"chat worker: native media persist failed",
	"chat worker: canvas persist failed",
)

SECOND_MS = 1000


def make_png(marker: str, width: int = 7, height: int = 5) -> bytes:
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


class FakeFleet:
	"""The fleet-agent listing over a temp dir laid out the way codex writes it.

	Test-local copy of the listing rules of ``jarvis-fleet-agent`` ``jarvis_fleet_agent/media.py``
	``list_generated_media`` at commit ``1c9b85e84cc``: recursive walk of ``generated_images/``,
	image files only, ``mtime_ms >= since_ms``, newest first, at most 6, basename only (the codex
	session directory is dropped), items ``{filename, mtime_ms, mime, size, b64}``. No import from
	the other repository. ``calls`` records every ``since_ms`` the code under test asked for.
	"""

	EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}

	def __init__(self):
		self.root = Path(tempfile.mkdtemp(prefix="od7-codex-home-"))
		self.gen_dir = self.root / "generated_images"
		self.gen_dir.mkdir()
		self.calls: list[int] = []

	def add(self, codex_session: str, call_id: str, content: bytes, mtime_ms: int) -> str:
		"""Write ``generated_images/<codex session>/ig_<call id>.png`` with an exact file time."""
		folder = self.gen_dir / codex_session
		folder.mkdir(exist_ok=True)
		name = f"ig_{call_id}.png"
		path = folder / name
		path.write_bytes(content)
		os.utime(path, ns=(mtime_ms * 1_000_000, mtime_ms * 1_000_000))
		return name

	def __call__(self, since_ms: int = 0) -> list[dict]:
		self.calls.append(since_ms)
		found = []
		for root, _dirs, files in os.walk(self.gen_dir):
			for fn in files:
				ext = os.path.splitext(fn)[1].lower()
				if ext not in self.EXTS:
					continue
				path = Path(root) / fn
				mtime_ms = int(path.lstat().st_mtime_ns // 1_000_000)
				if mtime_ms < since_ms:
					continue
				found.append((mtime_ms, path.stat().st_size, fn, path))
		found.sort(reverse=True)
		out = []
		for mtime_ms, size, fn, path in found[:6]:
			out.append(
				{
					"filename": fn,
					"mtime_ms": mtime_ms,
					"mime": "image/png",
					"size": size,
					"b64": base64.b64encode(path.read_bytes()).decode("ascii"),
				}
			)
		return out

	def cleanup(self):
		shutil.rmtree(self.root, ignore_errors=True)


def private_dir() -> str:
	return frappe.get_site_path("private", "files")


class Spy:
	"""Records ``(args, kwargs, return value)`` of the real ``persist_generated_images``.

	A ``wraps=`` mock records calls but not results; this stores each return value.
	"""

	def __init__(self, real):
		self.real = real
		self.records: list[tuple[tuple, dict, object]] = []

	def __call__(self, *args, **kwargs):
		result = self.real(*args, **kwargs)
		self.records.append((args, kwargs, result))
		return result


class ImagegenPullCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_collaboration_test_site(frappe.local.site)
		ensure_jarvis_user_role()
		ensure_jarvis_admin_role()
		cls.created_users = []
		for email in USERS:
			if not frappe.db.exists("User", email):
				cls.created_users.append(email)
			make_user(email)
		frappe.db.commit()
		for email in USERS:
			assert "System Manager" not in frappe.get_roles(email), email

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for email in cls.created_users:
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, ignore_permissions=True, force=True)
		frappe.db.commit()
		super().tearDownClass()

	def setUp(self):
		super().setUp()
		self.previous_user = frappe.session.user
		frappe.set_user("Administrator")
		# Error Logs of the titles the code under test can write that exist BEFORE this test: the
		# teardown deletes only the names that are new (by name, never by time).
		self.error_logs_before = set(
			frappe.get_all("Error Log", {"method": ["in", list(ERROR_TITLES)]}, pluck="name")
		)
		# One integer time base, read once: every file time is T0 plus an exact offset.
		self.T0 = int(time.time()) * SECOND_MS
		self.conversations: list[str] = []
		self.uniques: list[str] = []
		self.hashes: set[str] = set()
		self.fleet = FakeFleet()
		self.addCleanup(self.fleet.cleanup)
		self.install_log_capture()
		self.published = MagicMock(name="publish_to_user")
		self.spy = Spy(generated_media.persist_generated_images)
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		self.stack.enter_context(synthetic_runtime_profile())
		self.stack.enter_context(patch("jarvis.admin_client.get_generated_media", side_effect=self.fleet))
		self.stack.enter_context(patch("jarvis.chat.worker.publish_to_user", self.published))
		self.stack.enter_context(patch.object(turn_handler.device, "device_bearer", return_value="od7-token"))
		self.stack.enter_context(
			patch.object(generated_media, "persist_generated_images", side_effect=self.spy)
		)
		self.conv_a = self.new_conversation(USER_A)
		self.conv_b = self.new_conversation(USER_B)

	def tearDown(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		messages = frappe.get_all(MSG, {"conversation": ["in", self.conversations or ["-"]]}, pluck="name")
		files = set(
			frappe.get_all(
				"File", {"attached_to_name": ["in", messages or ["-"]], "is_folder": 0}, pluck="name"
			)
		)
		files |= set(frappe.get_all("File", {"owner": ["in", USERS], "is_folder": 0}, pluck="name"))
		urls = {frappe.db.get_value("File", name, "file_url") for name in files}
		for name in files:
			if frappe.db.exists("File", name):
				frappe.delete_doc("File", name, ignore_permissions=True, force=True)
		# After the File loop: deleting a File can itself leave a Comment behind.
		frappe.db.delete("Comment", {"reference_name": ["in", [*messages, *files] or ["-"]]})
		for turn in frappe.get_all(TURN, {"conversation": ["in", self.conversations or ["-"]]}, pluck="name"):
			frappe.db.delete("Jarvis Turn Effect", {"turn": turn})
			frappe.db.delete(TURN, {"name": turn})
		frappe.db.delete(MSG, {"conversation": ["in", self.conversations or ["-"]]})
		for conversation in self.conversations:
			frappe.delete_doc(CONV, conversation, ignore_permissions=True, force=True)
		for name in self.new_error_logs_names():
			frappe.delete_doc("Error Log", name, ignore_permissions=True, force=True)
		frappe.db.commit()
		# Frappe leaves a second disk copy (<name>.<ext> beside <name><hash>.<ext>): sweep by tag.
		for path in {os.path.join(private_dir(), os.path.basename(u or "")) for u in urls if u}:
			if os.path.isfile(path):
				os.unlink(path)
		for tag in self.uniques:
			for path in glob(os.path.join(private_dir(), f"*{tag}*")):
				os.unlink(path)
		# The saved names do not carry the tag, but the PNG bytes do (the tEXt marker): sweep by content.
		for path in self.tagged_disk_files():
			os.unlink(path)
		self.assertEqual(self.tagged_disk_files(), [], "leftover disk files with this test's image bytes")
		self.assertEqual(
			frappe.db.count("File", {"owner": ["in", USERS], "is_folder": 0}),
			0,
			"leftover File rows owned by test users",
		)
		self.assertEqual(
			frappe.db.count(MSG, {"conversation": ["in", self.conversations or ["-"]]}),
			0,
			"leftover messages",
		)
		frappe.clear_cache()
		frappe.set_user(self.previous_user)
		super().tearDown()

	# ---- log capture (production level: no assertLogs, log_level None) ------ #

	def install_log_capture(self):
		"""Hand the code under test a freshly created ``jarvis.chat.generated_media`` logger the way
		production does it (``frappe.log_level`` unset), and add one recording handler.

		The logger object is shared by name, so the cleanups remove every handler this harness
		added and put the cached entry back; otherwise a later ``frappe.logger`` call would attach a
		second set of file handlers (every line written twice, frappe ``utils/logger.py:84-86``).
		Every undo step is registered with ``addCleanup`` the moment its change is made, so a failing
		setUp cannot leave the logger changed.
		"""
		self.log_name = f"{LOGGER_NAME}-{frappe.local.site}"
		std_logger = logging.getLogger(self.log_name)
		self.std_logger = std_logger
		self.addCleanup(
			self.restore_logger,
			list(std_logger.handlers),
			std_logger.level,
			frappe.loggers.pop(self.log_name, None),
		)
		level_patch = patch.object(frappe, "log_level", None)
		level_patch.start()
		self.addCleanup(level_patch.stop)
		logger = frappe.logger(LOGGER_NAME, allow_site=True)
		self.assertIs(logger, std_logger)
		self.log_records: list[logging.LogRecord] = []
		records = self.log_records

		class Capture(logging.Handler):
			def emit(self, record):
				records.append(record)

		capture = Capture()
		logger.addHandler(capture)
		self.addCleanup(logger.removeHandler, capture)

	def restore_logger(self, handlers_before, level_before, cached_before):
		for handler in list(self.std_logger.handlers):
			if handler not in handlers_before:
				self.std_logger.removeHandler(handler)
				handler.close()
		self.std_logger.setLevel(level_before)
		frappe.loggers.pop(self.log_name, None)
		if cached_before is not None:
			frappe.loggers[self.log_name] = cached_before

	# ---- fixtures ---------------------------------------------------------- #

	def tagged_disk_files(self) -> list[str]:
		"""Small ``jarvis-*`` files in the private dir whose bytes hold one of this test's tags."""
		tags = [tag.encode() for tag in self.uniques]
		found = []
		for path in glob(os.path.join(private_dir(), "jarvis-*")):
			if os.path.getsize(path) > 4096:
				continue
			with open(path, "rb") as handle:
				content = handle.read()
			if any(tag in content for tag in tags):
				found.append(path)
		return found

	def tag(self) -> str:
		value = uuid.uuid4().hex[:10]
		self.uniques.append(value)
		return value

	def new_conversation(self, owner, *, session_key: str = "") -> str:
		with as_user(owner):
			doc = frappe.get_doc({"doctype": CONV, "title": "od7 imagegen pull"})
			if session_key:
				doc.session_key = session_key
			doc.insert(ignore_permissions=True)
		frappe.db.commit()
		self.conversations.append(doc.name)
		return doc.name

	def assistant_message(self, conversation, content, *, owner) -> str:
		with as_user(owner):
			name = make_message(conversation, role="assistant", content=content)
		frappe.db.commit()
		return name

	def image(self, marker: str, *, session: str, mtime_ms: int):
		"""One unique image on the fake codex disk. Returns (codex filename, bytes)."""
		content = make_png(f"{marker}-{self.tag()}")
		name = self.fleet.add(session, uuid.uuid4().hex[:12], content, mtime_ms)
		self.hashes.add(get_content_hash(content))
		return name, content

	def files_on(self, message) -> list[dict]:
		return frappe.get_all(
			"File",
			{"attached_to_doctype": MSG, "attached_to_name": message},
			["name", "owner", "file_url", "file_name", "content_hash"],
		)

	def canvas_of(self, message) -> list[dict]:
		raw = frappe.db.get_value(MSG, message, "canvas")
		return (frappe.parse_json(raw) if raw else []) or []

	def files_with_bytes(self, content: bytes) -> list[str]:
		return frappe.get_all("File", {"content_hash": get_content_hash(content)}, pluck="name")

	def new_error_logs_names(self, titles=ERROR_TITLES) -> list[str]:
		"""Error Logs of these titles written since setUp, found by name (not by time)."""
		now = set(frappe.get_all("Error Log", {"method": ["in", list(titles)]}, pluck="name"))
		return sorted(now - self.error_logs_before)

	def error_logs(self, titles=ERROR_TITLES) -> list[str]:
		return self.new_error_logs_names(titles)

	def turn_ctx(self, message, conversation, owner, turn_start_ms, *, terminal_payload=None):
		"""A real Turn row and the pump context ``finalize._effect_rich_outputs`` receives."""
		run_id = f"od7-run-{uuid.uuid4().hex[:8]}"
		frappe.get_doc(
			{
				"doctype": TURN,
				"run_id": run_id,
				"conversation": conversation,
				"relay_target_id": "od7",
				"turn_class": "interactive",
				"state": "finalizing",
				"version": 1,
				"seed_message": message,
				"assistant_message": message,
				"enqueued_at": frappe.utils.now(),
				"terminal_payload": json.dumps(terminal_payload) if terminal_payload else None,
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
		turn = frappe.db.get_value(
			TURN,
			run_id,
			["state", "conversation", "assistant_message", "seed_message", "dispatch_payload"],
			as_dict=True,
		)
		return finalize._Ctx(
			run_id=run_id,
			turn=turn,
			conversation=conversation,
			owner=owner,
			errored=False,
			payload={"turn_start_ms": turn_start_ms},
		)

	def pump_effect(self, message, conversation, owner, turn_start_ms, *, terminal_payload=None, ctx=None):
		"""The REAL pump finalize effect, run as the turn owner."""
		ctx = ctx or self.turn_ctx(
			message, conversation, owner, turn_start_ms, terminal_payload=terminal_payload
		)
		with as_user(owner):
			finalize._effect_rich_outputs(ctx)
		return ctx

	def canvas_events_to(self, user) -> list[dict]:
		out = []
		for call in self.published.call_args_list:
			target, payload = call.args[0], call.args[1]
			if target == user and payload.get("kind") == "canvas":
				out.append(payload)
		return out

	# ---- shared assertions ------------------------------------------------- #

	def assert_stopped(self, message, conversation, turn_start_ms, *, index=-1):
		"""The imagegen block RAN for this message (so a no-op is not a vacuous pass), got ``[]``."""
		self.assertTrue(self.spy.records, "persist_generated_images was never called: the block did not run")
		args, kwargs, result = self.spy.records[index]
		self.assertEqual((*args, *kwargs.values()), (message, conversation, turn_start_ms))
		self.assertEqual(result, [])

	def assert_nothing_attached(self, *messages):
		for message in messages:
			self.assertEqual(self.files_on(message), [], message)
			self.assertEqual(self.canvas_of(message), [], message)

	def assert_line_for(self, record, message, conversation):
		self.assertEqual(record.levelno, logging.INFO)
		text = record.getMessage()
		self.assertIn(message, text)
		self.assertIn(conversation, text)


class TestImagegenPullStopped(ImagegenPullCase):
	# ---- T1 ----------------------------------------------------------------- #

	def test_t1_two_users_overlapping_turns_leak_nothing(self):
		T0 = self.T0
		start_a, start_b = T0 - 120 * SECOND_MS, T0 - 90 * SECOND_MS
		msg_a = self.assistant_message(self.conv_a, "A used the imagegen skill. Done.", owner=USER_A)
		msg_b = self.assistant_message(self.conv_b, "B used the imagegen skill. Done.", owner=USER_B)
		name_a, bytes_a = self.image("a", session="codex-session-a", mtime_ms=T0 - 100 * SECOND_MS)
		name_b, bytes_b = self.image("b", session="codex-session-b", mtime_ms=T0 - 80 * SECOND_MS)

		self.pump_effect(msg_b, self.conv_b, USER_B, start_b)
		self.assert_stopped(msg_b, self.conv_b, start_b)
		self.assertEqual(len(self.log_records), 1)
		self.assert_line_for(self.log_records[0], msg_b, self.conv_b)
		self.pump_effect(msg_a, self.conv_a, USER_A, start_a)
		self.assert_stopped(msg_a, self.conv_a, start_a)
		self.assertEqual(len(self.log_records), 2)
		self.assert_line_for(self.log_records[1], msg_a, self.conv_a)

		self.assert_nothing_attached(msg_a, msg_b)
		self.assertEqual(self.files_with_bytes(bytes_a), [], "A's image became a File")
		self.assertEqual(self.files_with_bytes(bytes_b), [], "B's image became a File")
		for name in (name_a, name_b):
			for message in (msg_a, msg_b):
				self.assertNotIn(name, json.dumps(self.canvas_of(message)))
		self.assertEqual(self.canvas_events_to(USER_B), [])
		self.assertEqual(self.canvas_events_to(USER_A), [])
		self.assertEqual(self.fleet.calls, [], "the fleet source must not be called")
		self.assertEqual(self.error_logs(), [])

	# ---- T2 ----------------------------------------------------------------- #

	def test_t2_reply_with_the_word_only_gets_no_foreign_image(self):
		T0 = self.T0
		start_b = T0 - 30 * SECOND_MS
		msg_b = self.assistant_message(
			self.conv_b, "imagegen is the image skill; I did not use it.", owner=USER_B
		)
		_name, bytes_a = self.image("a", session="codex-session-a", mtime_ms=T0 - 50 * SECOND_MS)

		self.pump_effect(msg_b, self.conv_b, USER_B, start_b)

		self.assert_stopped(msg_b, self.conv_b, start_b)
		self.assert_nothing_attached(msg_b)
		self.assertEqual(self.files_with_bytes(bytes_a), [])
		self.assertEqual(self.canvas_events_to(USER_B), [])
		self.assertEqual(self.fleet.calls, [])

	# ---- T3 ----------------------------------------------------------------- #

	def test_t3_nothing_attached_at_the_skew_edge_or_during_the_turn(self):
		T0 = self.T0
		start_b = T0 - 30 * SECOND_MS
		msg_b = self.assistant_message(self.conv_b, "imagegen: done.", owner=USER_B)
		edge = start_b - 60 * SECOND_MS
		images = [
			self.image("edge", session="codex-session-a", mtime_ms=edge),
			self.image("before-edge", session="codex-session-a", mtime_ms=edge - 1),
			self.image("during", session="codex-session-a", mtime_ms=start_b + SECOND_MS),
		]

		self.pump_effect(msg_b, self.conv_b, USER_B, start_b)

		self.assert_stopped(msg_b, self.conv_b, start_b)
		self.assert_nothing_attached(msg_b)
		for _name, content in images:
			self.assertEqual(self.files_with_bytes(content), [])
		self.assertEqual(self.canvas_events_to(USER_B), [])
		self.assertEqual(self.fleet.calls, [])

	# ---- T4 ----------------------------------------------------------------- #

	def test_t4_recovery_shape_does_not_take_an_hour_old_image(self):
		T0 = self.T0
		msg_b = self.assistant_message(self.conv_b, "imagegen: recovered reply.", owner=USER_B)
		_name, bytes_a = self.image("a", session="codex-session-a", mtime_ms=T0 - 3600 * SECOND_MS)

		with as_user(USER_B):
			turn_handler.persist_rich_outputs(msg_b, self.conv_b, USER_B, "recovered", 0)

		self.assert_stopped(msg_b, self.conv_b, 0)
		self.assert_nothing_attached(msg_b)
		self.assertEqual(self.files_with_bytes(bytes_a), [])
		self.assertEqual(self.fleet.calls, [])

	def test_t4_direct_worker_shape_does_not_take_a_foreign_image(self):
		T0 = self.T0
		msg_b = self.assistant_message(self.conv_b, "imagegen: direct worker reply.", owner=USER_B)
		_name, bytes_a = self.image("a", session="codex-session-a", mtime_ms=T0 - 10 * SECOND_MS)

		with as_user(USER_B):
			turn_handler.persist_rich_outputs(msg_b, self.conv_b, USER_B, "od7-direct-run", T0)

		self.assert_stopped(msg_b, self.conv_b, T0)
		self.assert_nothing_attached(msg_b)
		self.assertEqual(self.files_with_bytes(bytes_a), [])
		self.assertEqual(self.fleet.calls, [])

	# ---- T5 ----------------------------------------------------------------- #

	def test_t5_one_info_line_for_each_call_at_the_production_level(self):
		T0 = self.T0
		start_b = T0 - 30 * SECOND_MS
		msg_b = self.assistant_message(self.conv_b, "imagegen: done.", owner=USER_B)
		self.image("a", session="codex-session-a", mtime_ms=T0 - 50 * SECOND_MS)
		self.assertIsNone(frappe.log_level, "this test must run with frappe.log_level unset")

		ctx = self.pump_effect(msg_b, self.conv_b, USER_B, start_b)

		self.assertEqual(len(self.log_records), 1)
		self.assert_line_for(self.log_records[0], msg_b, self.conv_b)
		logger = frappe.logger(LOGGER_NAME, allow_site=True)
		self.assertLessEqual(logger.getEffectiveLevel(), logging.INFO)
		# A retry of the same turn attaches nothing and writes a second line.
		self.pump_effect(msg_b, self.conv_b, USER_B, start_b, ctx=ctx)
		self.assert_nothing_attached(msg_b)
		self.assertEqual(len(self.log_records), 2)
		self.assert_line_for(self.log_records[1], msg_b, self.conv_b)

	def test_t5_a_broken_log_never_changes_the_result(self):
		T0 = self.T0
		start_b = T0 - 30 * SECOND_MS
		msg_b = self.assistant_message(self.conv_b, "imagegen: done.", owner=USER_B)

		with patch.object(generated_media, "_logger", side_effect=RuntimeError("log file gone")):
			self.pump_effect(msg_b, self.conv_b, USER_B, start_b)

		self.assert_stopped(msg_b, self.conv_b, start_b)
		self.assert_nothing_attached(msg_b)
		self.assertEqual(self.error_logs(IMAGEGEN_ERROR_TITLES), [])

	# ---- T6 ----------------------------------------------------------------- #

	def test_t6_no_module_calls_get_generated_media(self):
		"""An AST scan (docstrings do not match): nobody but ``admin_client`` may call it."""
		root = Path(jarvis.__file__).parent
		offenders = []
		for dirpath, dirnames, files in os.walk(root):
			dirnames[:] = sorted(d for d in dirnames if d not in ("__pycache__", "tests"))
			for fname in sorted(files):
				if not fname.endswith(".py"):
					continue
				path = Path(dirpath) / fname
				if path == root / "admin_client.py":
					continue
				tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
				for node in ast.walk(tree):
					if not isinstance(node, ast.Call):
						continue
					func = node.func
					name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
					if name == "get_generated_media":
						offenders.append(f"{path.relative_to(root)}:{node.lineno}")
		self.assertEqual(offenders, [])


class TestGatewayPathsUnchanged(ImagegenPullCase):
	def gateway(self, urls=None, media=None):
		"""Patch only the gateway fetchers: media URL -> bytes, container path -> bytes."""
		urls, media = urls or {}, media or {}
		stack = ExitStack()
		stack.enter_context(
			patch.object(
				generated_media,
				"fetch_media_url",
				side_effect=lambda _u, _t, url, mime_type=None: urls.get(url),
			)
		)
		stack.enter_context(
			patch.object(generated_media, "fetch_media", side_effect=lambda _u, _t, path: media.get(path))
		)
		self.addCleanup(stack.close)
		return stack

	# ---- T7 ----------------------------------------------------------------- #

	def test_t7_media_marker_and_media_block_paths_still_deliver(self):
		T0 = self.T0
		start_b = T0 - 30 * SECOND_MS
		session_key = f"agent:main:od7-{self.tag()}"
		conv = self.new_conversation(USER_B, session_key=session_key)
		msg_b = self.assistant_message(conv, "imagegen: here are both images.", owner=USER_B)
		media_path = f"/srv/test-gateway/media/tool-image-generation/od7{self.tag()}.png"
		media_bytes = make_png(f"rels-{self.tag()}")
		url = f"/api/chat/media/outgoing/{quote(session_key, safe='')}/{uuid.uuid4()}/full"
		url_bytes = make_png(f"url-{self.tag()}")
		self.gateway(urls={url: url_bytes}, media={media_path: media_bytes})
		self.image("a", session="codex-session-a", mtime_ms=T0 - 50 * SECOND_MS)

		self.pump_effect(
			msg_b,
			conv,
			USER_B,
			start_b,
			terminal_payload={
				"text": "ok",
				"media_rels": [media_path],
				"media_urls": [{"url": url, "mime_type": "image/png"}],
			},
		)

		# "Contains", not "equals": on develop the pull adds a third image, which is the bug the other
		# tests catch. Here only the two gateway paths are under test.
		on_message = {f["file_url"] for f in self.files_on(msg_b)}
		urls_for = {}
		for label, content in (("rels", media_bytes), ("url", url_bytes)):
			rows = frappe.get_all(
				"File",
				{"content_hash": get_content_hash(content), "attached_to_name": msg_b},
				pluck="file_url",
			)
			self.assertEqual(len(rows), 1, label)
			urls_for[label] = rows[0]
		self.assertTrue(set(urls_for.values()) <= on_message)
		canvas_urls = {item["file_url"] for item in self.canvas_of(msg_b) if item["type"] == "image"}
		self.assertTrue(set(urls_for.values()) <= canvas_urls)
		events = self.canvas_events_to(USER_B)
		self.assertTrue(events)
		last_urls = {item["file_url"] for item in events[-1]["items"]}
		self.assertTrue(set(urls_for.values()) <= last_urls, "the last published canvas holds both")

	# ---- T8 ----------------------------------------------------------------- #

	def test_t8_one_codex_image_shows_once(self):
		"""The 2026.9.3 shape: the same image arrives as a gateway ``image`` block AND sits in the
		fleet listing as ``ig_x.png``. Exactly one File, no fleet call."""
		T0 = self.T0
		start_b = T0 - 30 * SECOND_MS
		session_key = f"agent:main:od7-{self.tag()}"
		conv = self.new_conversation(USER_B, session_key=session_key)
		msg_b = self.assistant_message(conv, "imagegen: here is your image.", owner=USER_B)
		_name, same_bytes = self.image("one", session="codex-session-b", mtime_ms=T0 - 20 * SECOND_MS)
		url = f"/api/chat/media/outgoing/{quote(session_key, safe='')}/{uuid.uuid4()}/full"
		payload = {"message": {"content": [{"type": "image", "url": url, "mimeType": "image/png"}]}}
		media_urls = agent_client._chat_final_media_urls(payload)
		self.assertEqual(len(media_urls), 1)
		self.gateway(urls={url: same_bytes})

		self.pump_effect(
			msg_b, conv, USER_B, start_b, terminal_payload={"text": "ok", "media_urls": media_urls}
		)

		files = self.files_on(msg_b)
		self.assertEqual(len(files), 1, files)
		self.assertEqual(len(self.canvas_of(msg_b)), 1)
		self.assertEqual(self.fleet.calls, [])
