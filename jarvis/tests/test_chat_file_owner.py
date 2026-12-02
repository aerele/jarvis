"""PF-3: a chat turn's generated Files belong to the turn owner, not to the pump chain user.

Real users (A = the chain user, B = the conversation owner, C = an unrelated user), real
``save_file``, real File permission code and real list queries. The gateway fixture patches
canvas fetch, media block fetch, device bearer, and the runtime profile.
Fixtures are committed (the code under test commits) and removed in ``tearDown``.
"""

import json
import os
import struct
import uuid
import zlib
from contextlib import ExitStack, contextmanager
from glob import glob
from unittest.mock import MagicMock, patch
from urllib.parse import quote

import frappe
import frappe.client
import frappe.desk.reportview
import frappe.handler
import frappe.share
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import agent_runs, agent_scope, canvas, generated_media, turn_handler, turn_recovery
from jarvis.chat import turn_state as ts
from jarvis.chat.file_permissions import file_query_conditions
from jarvis.exceptions import InvalidArgumentError
from jarvis.permissions import ensure_jarvis_admin_role, ensure_jarvis_user_role
from jarvis.tests._collaboration_committed import CommittedCollaborationCase
from jarvis.tests._collaboration_test_site import require_collaboration_test_site
from jarvis.tests._gateway_fixtures import TEST_PROFILE, synthetic_runtime_profile, transcript_message
from jarvis.tests._share_helpers import OUTSIDER, OWNER, as_user, make_message, make_user

CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
TURN = "Jarvis Chat Turn"

USER_A = "pf3-chain-a@example.com"
USER_B = "pf3-owner-b@example.com"
USER_C = "pf3-other-c@example.com"
USER_SM = "pf3-sysmgr@example.com"
USERS = (USER_A, USER_B, USER_C, USER_SM)

# Error Log titles the code under test can write; the teardown removes only these, only the
# ones created since the test started.
ERROR_TITLES = (
	"chat worker: rich outputs skipped, no turn owner",
	"chat worker: save native media failed",
	"chat worker: save generated image failed",
	"chat worker: save gateway media block failed",
	"chat worker: canvas persist failed",
	"chat worker: native media persist failed",
	"chat canvas: save_file failed",
	"chat canvas: gateway fallback detected",
	"chat canvas: gateway redirect refused",
	"chat worker: FEFO artifact persistence refused",
	"chat worker: post-yield media harvest failed",
	"chat worker: generated-image persist failed",
	"chat worker: get_generated_media failed",
	"chat worker: native media fetch returned no content",
	"chat worker: gateway media block fetch returned no content",
	"chat worker: gateway media block persist failed",
	"chat media: block refused",
	"chat media: stored media path not fetched",
	"turn_recovery: rich-output persist failed",
	"finalize.rich_outputs",
)

TRIGGER_LLM = "PF3-LLM-TRIGGER"
TRIGGER_SCRIPT = "PF3-SCRIPT-TRIGGER"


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


def make_svg(marker: str) -> bytes:
	return (
		f'<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"><title>{marker}</title></svg>'.encode()
	)


def private_dir() -> str:
	return frappe.get_site_path("private", "files")


class FileOwnerCase(FrappeTestCase):
	"""Users, one conversation owned by B, and a teardown that leaves nothing behind."""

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
			frappe.get_doc("User", USER_SM).add_roles("System Manager")
		frappe.db.commit()
		for email in (USER_A, USER_B, USER_C):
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
		self.t0 = frappe.utils.add_to_date(frappe.utils.now_datetime(), seconds=-2)
		self.uniques = []
		self.conversations = []
		self.records = []
		# Registered first, so a failure while building the fixture still cleans up.
		self.addCleanup(self.remove_fixture)
		self.conversation = self.new_conversation(USER_B)

	def remove_fixture(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		messages = frappe.get_all(MSG, {"conversation": ["in", self.conversations]}, pluck="name")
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
		# After the File deletes: those write "Attachment Removed" comments on the message.
		frappe.db.delete("Comment", {"reference_name": ["in", [*messages, *files] or ["-"]]})
		frappe.db.delete("Comment", {"owner": ["in", USERS]})
		frappe.db.delete("DocShare", {"user": ["in", USERS]})
		for doctype, name in reversed(self.records):
			if frappe.db.exists(doctype, name):
				frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
		for turn in frappe.get_all(TURN, {"conversation": ["in", self.conversations]}, pluck="name"):
			frappe.db.delete("Jarvis Turn Effect", {"turn": turn})
			frappe.db.delete(TURN, {"name": turn})
		frappe.db.delete(MSG, {"conversation": ["in", self.conversations]})
		for conversation in self.conversations:
			frappe.delete_doc(CONV, conversation, ignore_permissions=True, force=True)
		frappe.db.delete("Error Log", {"method": ["in", ERROR_TITLES], "creation": [">=", self.t0]})
		frappe.db.commit()
		# Frappe leaves a second disk copy (<name>.<ext> beside <name><hash>.<ext>): sweep by tag.
		for path in {os.path.join(private_dir(), os.path.basename(u or "")) for u in urls if u}:
			if os.path.isfile(path):
				os.unlink(path)
		for tag in self.uniques:
			for path in glob(os.path.join(private_dir(), f"*{tag}*")):
				os.unlink(path)
		frappe.clear_cache()
		frappe.set_user(self.previous_user)
		left = frappe.db.count("File", {"owner": ["in", USERS], "is_folder": 0})
		if left:
			raise AssertionError(f"{left} File rows owned by the test users were left behind")

	# ---- fixtures ---------------------------------------------------------- #

	def tag(self) -> str:
		value = uuid.uuid4().hex[:10]
		self.uniques.append(value)
		return value

	def new_conversation(self, owner, *, session_key: str = "") -> str:
		# OD-10: a media block is fetched only when its URL names the conversation's session key,
		# so every conversation of this module carries a real-format key.
		session_key = session_key or f"agent:main:dashboard:{uuid.uuid4()}"
		with as_user(owner):
			doc = frappe.get_doc({"doctype": CONV, "title": "pf3 file owner"})
			doc.session_key = session_key
			doc.insert(ignore_permissions=True)
		frappe.db.commit()
		self.conversations.append(doc.name)
		return doc.name

	def assistant_message(self, conversation=None, *, content="", inserted_by=USER_A, **values) -> str:
		"""A fresh assistant row inserted by the chain user, exactly as prepare does."""
		conversation = conversation or self.conversation
		with as_user(inserted_by):
			name = make_message(conversation, role="assistant", content=content, **values)
		frappe.db.commit()
		self.assertEqual(frappe.db.get_value(MSG, name, "owner"), inserted_by)
		return name

	def block(self, tag: str, conversation=None):
		"""Return a media block for the conversation's session and its unique image bytes."""
		key = frappe.db.get_value(CONV, conversation or self.conversation, "session_key")
		attachment = str(uuid.uuid4())
		self.uniques.append(attachment)
		url = f"/api/chat/media/outgoing/{quote(key, safe='')}/{attachment}/full"
		return {"url": url, "mime_type": "image/png"}, make_png(tag)

	def new_files(self, message: str) -> list[dict]:
		return frappe.get_all(
			"File",
			{"attached_to_doctype": MSG, "attached_to_name": message},
			["name", "owner", "file_url", "file_name", "is_private"],
		)

	def error_logs(self, title: str | None = None) -> list[dict]:
		filters = {"creation": [">=", self.t0], "method": title or ["in", ERROR_TITLES]}
		return frappe.get_all("Error Log", filters, ["name", "method", "error"])

	@contextmanager
	def gateway(self, *, svg: dict | None = None, urls: dict | None = None):
		"""Patch the gateway edge. Map canvas names and media block URLs to bytes."""
		svg, urls = svg or {}, urls or {}
		with ExitStack() as stack:
			stack.enter_context(synthetic_runtime_profile())
			stack.enter_context(
				patch.object(
					canvas,
					"fetch_canvas",
					side_effect=lambda _u, _k, name: (svg[name], "svg") if name in svg else None,
				)
			)
			stack.enter_context(
				patch.object(canvas, "_gateway_fakes_missing_canvas_as_ok", return_value=False)
			)
			stack.enter_context(
				patch.object(
					generated_media,
					"fetch_media_url",
					side_effect=lambda _u, _t, url, *, mime_type=None, failure_counts=None: urls.get(url),
				)
			)
			stack.enter_context(patch.object(turn_handler.device, "device_bearer", return_value="pf3-token"))
			stack.enter_context(patch.object(turn_handler, "_publish_to_user"))
			yield

	def persist(self, message, user, *, session=USER_A, run_id=None, **kwargs):
		"""``persist_rich_outputs`` called as ``session`` for turn owner ``user``. The session switch
		of the helper itself is not counted: ``self.set_user_calls`` holds only the calls made inside."""
		with as_user(session):
			with patch.object(frappe, "set_user", wraps=frappe.set_user) as spy:
				try:
					return turn_handler.persist_rich_outputs(
						message,
						self.conversation,
						user,
						run_id or f"pf3-run-{uuid.uuid4().hex[:6]}",
						0,
						**kwargs,
					)
				finally:
					self.set_user_calls = spy.call_count

	def doc_file(self, owner, *, attached=None, private=1, filename=None) -> str:
		"""A File row (no disk bytes) with an explicit owner, like the legacy wrong-owner rows."""
		now = frappe.utils.now()
		doc = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": filename or f"pf3-{self.tag()}.png",
				"file_url": f"/private/files/pf3-{self.tag()}.png",
				"is_private": private,
				"attached_to_doctype": attached[0] if attached else None,
				"attached_to_name": attached[1] if attached else None,
			}
		)
		doc.set_new_name()
		doc.owner = doc.modified_by = owner
		doc.creation = doc.modified = now
		doc.db_insert()
		frappe.db.commit()
		return doc.name

	def read_ok(self, name, user) -> bool:
		with as_user(user):
			return bool(frappe.has_permission("File", "read", doc=frappe.get_doc("File", name), user=user))

	def downloadable(self, name, user) -> bool:
		with as_user(user):
			return bool(frappe.get_doc("File", name).is_downloadable())

	def listed(self, user, message=None) -> set[str]:
		with as_user(user):
			return set(
				frappe.get_list(
					"File",
					filters={"attached_to_doctype": MSG, "attached_to_name": message},
					pluck="name",
					limit_page_length=0,
				)
			)


class TestChatFileOwner(FileOwnerCase):
	# ---- T1 ----------------------------------------------------------------- #

	@staticmethod
	def drop_trigger_queue():
		try:
			del frappe.local._jarvis_trigger_llm_queue
		except AttributeError:
			pass

	def settled_turn_ctx(self, message, block_item):
		run_id = f"pf3-ctx-{uuid.uuid4().hex[:8]}"
		frappe.get_doc(
			{
				"doctype": TURN,
				"run_id": run_id,
				"conversation": self.conversation,
				"relay_target_id": "pf3",
				"turn_class": "interactive",
				"state": "finalizing",
				"version": 1,
				"seed_message": message,
				"assistant_message": message,
				"enqueued_at": frappe.utils.now(),
				"terminal_payload": json.dumps({"text": "ok", "media_urls": [block_item]}),
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
		from jarvis.chat import finalize

		turn = frappe.db.get_value(
			TURN,
			run_id,
			["state", "conversation", "assistant_message", "seed_message", "dispatch_payload"],
			as_dict=True,
		)
		return finalize._Ctx(
			run_id=run_id,
			turn=turn,
			conversation=self.conversation,
			owner=USER_B,
			errored=False,
			payload={},
		)

	def trigger_map(self):
		return {
			"File": {
				"after_insert": [
					{"name": TRIGGER_LLM, "trigger_name": "pf3 llm", "action_type": "LLM", "owner": USER_C},
					{
						"name": TRIGGER_SCRIPT,
						"trigger_name": "pf3 script",
						"action_type": "Script",
						"server_script": "pf3-no-such-server-script",
						"owner": USER_C,
					},
				]
			}
		}

	def test_t1_finalize_effect_writes_file_as_turn_owner(self):
		tag = self.tag()
		item, data = self.block(tag)
		message = self.assistant_message()
		ctx = self.settled_turn_ctx(message, item)
		from jarvis.chat import finalize
		from jarvis.triggers import engine

		seen_capture, enqueued, activity_users = [], [], []
		# The trigger LLM queue lives on frappe.local; never let it leak into a later test.
		self.addCleanup(self.drop_trigger_queue)
		with as_user(USER_A):
			session_before = (frappe.local.session.sid, frappe.local.session.data)
			locals_before = (frappe.local.cache, frappe.local.form_dict, frappe.local.role_permissions)

			def spy_enqueue(method, *args, **kwargs):
				# Nothing in this block reaches the real queue (Redis).
				enqueued.append({"method": str(method), **kwargs})

			with (
				self.gateway(urls={item["url"]: data}),
				patch(
					"jarvis.intake.capture._capture",
					side_effect=lambda *a, **k: seen_capture.append(frappe.session.user),
				),
				patch.object(engine, "_triggers_map", return_value=self.trigger_map()),
				patch.object(engine, "_llm_cap_reached", return_value=False),
				patch("jarvis.triggers.llm_action.take_queue_slot", return_value=True),
				patch.object(
					engine,
					"_record_activity",
					side_effect=lambda base, **kw: activity_users.append(base["event_user"]),
				),
				patch.object(frappe, "enqueue", side_effect=spy_enqueue),
			):
				finalize._effect_rich_outputs(ctx)
			after = (frappe.session.user, frappe.local.session.sid, frappe.local.session.data)
			locals_after = (frappe.local.cache, frappe.local.form_dict, frappe.local.role_permissions)
			authenticated = getattr(frappe.local, "jarvis_authenticated_user", None)

		files = self.new_files(message)
		self.assertEqual(len(files), 1)
		file = files[0]
		self.assertEqual(file.owner, USER_B)
		self.assertTrue(file.is_private)
		for user, expected in ((USER_B, True), (USER_A, False), (USER_C, False)):
			with self.subTest(user=user):
				self.assertEqual(self.read_ok(file.name, user), expected)
				self.assertEqual(self.downloadable(file.name, user), expected)
		self.assert_no_byte_path(file, USER_A)
		self.assert_no_byte_path(file, USER_C)
		self.assert_no_byte_path(file, USER_B)  # positive control: B passes every byte path
		self.assertTrue(self.downloadable(file.name, USER_B))
		comment_owners = frappe.get_all(
			"Comment",
			{"reference_doctype": MSG, "reference_name": message, "comment_type": "Attachment"},
			pluck="owner",
		)
		self.assertTrue(comment_owners)
		self.assertEqual(set(comment_owners), {USER_B})
		self.assertEqual(frappe.db.get_value(MSG, message, "modified_by"), USER_B)
		# Identity restored: user, sid, data, the three request locals, the marker.
		self.assertEqual(after[0], USER_A)
		self.assertIs(after[1], session_before[0])
		self.assertIs(after[2], session_before[1])
		for left, right in zip(locals_before, locals_after, strict=True):
			self.assertIs(left, right)
		self.assertIsNone(authenticated)
		# Hooks of the File insert run as B (Intake capture; trigger actions).
		self.assertIn(USER_B, seen_capture)
		self.assertNotIn(USER_A, seen_capture)
		self.assertEqual(activity_users, [USER_B])
		llm_jobs = [
			job for job in enqueued if "run_llm_action" in job["method"] and job.get("trigger") == TRIGGER_LLM
		]
		self.assertEqual(len(llm_jobs), 1)
		self.assertEqual([job.get("fired_by") for job in llm_jobs], [USER_B])

	def assert_no_byte_path(self, file, user):
		"""The byte paths other than the private route: zip, download_file, read_file tool."""
		from frappe.core.doctype.file.file import File

		from jarvis.tools.read_file import read_file

		with as_user(user):
			if user == USER_B:
				self.assertNotEqual(File.zip_files([file.name]), self.empty_zip())
				frappe.handler.download_file(file.file_url)
				self.assertTrue(frappe.local.response.filecontent)
			else:
				self.assertEqual(File.zip_files([file.name]), self.empty_zip())
				with self.assertRaises(frappe.PermissionError):
					frappe.handler.download_file(file.file_url)
			if user == USER_B:
				# Positive control: the same call works for the owner, so the denial below is real.
				self.assertEqual(read_file(filename=file.file_name)["kind"], "image")
			else:
				with self.assertRaises(InvalidArgumentError):
					read_file(filename=file.file_name)

	@staticmethod
	def empty_zip() -> bytes:
		import io
		import zipfile

		buf = io.BytesIO()
		zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED).close()
		return buf.getvalue()

	def test_t1_full_run_finalize_as_chain_user(self):
		tag = self.tag()
		item, data = self.block(tag)
		message = self.assistant_message()
		ctx = self.settled_turn_ctx(message, item)
		ts.insert_required_effects(ctx.run_id, ["rich_outputs"])
		frappe.db.commit()
		from jarvis.chat import finalize

		with as_user(USER_A):
			with self.gateway(urls={item["url"]: data}), patch.object(ts, "publish_fenced"):
				result = finalize.run_finalize(ctx.run_id)
			self.assertEqual(frappe.session.user, USER_A)
		self.assertTrue(result["ok"], result)
		self.assertEqual(result["ran"], 1)
		self.assertTrue(result["done"], result)
		self.assertEqual(frappe.db.get_value(TURN, ctx.run_id, "state"), "done")
		self.assertEqual([f.owner for f in self.new_files(message)], [USER_B])

	# ---- T2 ----------------------------------------------------------------- #

	def test_t2_each_writer_saves_as_turn_owner(self):
		for kind in ("canvas", "media url block"):
			with self.subTest(kind=kind):
				tag = self.tag()
				kwargs, content = {}, ""
				if kind == "canvas":
					content = f"chart at canvas/pf3{tag}.svg"
					gateway = {"svg": {f"pf3{tag}.svg": make_svg(tag)}}
				else:
					item, data = self.block(tag)
					kwargs["media_urls"] = [item]
					gateway = {"urls": {item["url"]: data}}
				message = self.assistant_message(content=content)
				with self.gateway(**gateway):
					self.persist(message, USER_B, **kwargs)
				files = self.new_files(message)
				self.assertEqual(len(files), 1, kind)
				self.assertEqual(files[0].owner, USER_B, kind)
				self.assertFalse(self.read_ok(files[0].name, USER_A), kind)
				self.assertTrue(self.read_ok(files[0].name, USER_B), kind)

	# ---- T3 ----------------------------------------------------------------- #

	def test_t3_empty_or_guest_owner_writes_nothing_and_calls_nothing(self):
		for owner in (None, "", "Guest"):
			with self.subTest(owner=owner):
				tag = self.tag()
				item, data = self.block(tag)
				message = self.assistant_message(content=f"canvas/pf3{tag}.svg imagegen")
				baseline = len(self.error_logs("chat worker: rich outputs skipped, no turn owner"))
				with (
					self.gateway(urls={item["url"]: data}, svg={f"pf3{tag}.svg": make_svg(tag)}),
					patch.object(turn_handler, "_harvest_post_yield_media", return_value=([], [])) as harvest,
					patch.object(agent_scope, "assert_fefo_message_artifact_scope") as gate,
					patch.object(generated_media, "persist_generated_images") as imagegen,
				):
					# No media given + yield_continuation: the harvest is what would run first.
					self.persist(message, owner, yield_continuation=True)
					self.persist(message, owner, media_urls=[item], yield_continuation=True)
					harvest.assert_not_called()
					gate.assert_not_called()
					self.assertEqual(self.set_user_calls, 0)
					canvas.fetch_canvas.assert_not_called()
					generated_media.fetch_media_url.assert_not_called()
					imagegen.assert_not_called()
				self.assertEqual(self.new_files(message), [])
				logs = self.error_logs("chat worker: rich outputs skipped, no turn owner")
				self.assertEqual(len(logs), baseline + 2)
				newest = max(logs, key=lambda row: row.name)
				for needle in (message, self.conversation):
					self.assertIn(needle, frappe.db.get_value("Error Log", newest.name, "error"))
				self.assertIn("pf3-run-", frappe.db.get_value("Error Log", newest.name, "error"))
				frappe.db.delete("Error Log", {"name": ["in", [row.name for row in logs]]})
				frappe.db.commit()

	# ---- T4 ----------------------------------------------------------------- #

	def test_t4_snapshot_recovery_writes_as_conversation_owner(self):
		session_key = f"agent:main:dashboard:{uuid.uuid4()}"
		conversation = self.new_conversation(USER_B, session_key=session_key)
		self.conversation = conversation
		tag = self.tag()
		item, data = self.block(tag, conversation)
		with as_user(USER_A):
			doc = frappe.get_doc(
				{
					"doctype": MSG,
					"conversation": conversation,
					"seq": 1,
					"role": "assistant",
					"content": "partial...",
					"streaming": 1,
					"recovering": 1,
					"recovery_started_at": frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-10),
				}
			)
			doc.flags.jarvis_server_write = True
			doc.insert(ignore_permissions=True)
		frappe.db.commit()
		sess = MagicMock()
		sess._request = lambda *a, **k: {"payload": {}}
		# OD-10 (A1): recover the session's media block from a separate transcript message.
		sess.get_session_messages = lambda key, limit=50: [
			transcript_message("assistant", "Here it is.", seq=2),
			{
				"role": "assistant",
				"content": [{"type": "image", "url": item["url"], "mimeType": "image/png"}],
				TEST_PROFILE.message_metadata_key: {"seq": 3},
			},
		]
		sess.is_run_active = lambda key, timeout_s=None: False

		@contextmanager
		def fake_conn(_url):
			yield sess

		with as_user("Administrator"):
			with (
				self.gateway(urls={item["url"]: data}),
				patch.object(turn_recovery, "_recovery_connection", fake_conn),
				patch.object(turn_recovery, "publish_to_user"),
				patch.object(
					turn_recovery.frappe, "get_single", return_value=MagicMock(agent_url="wss://gw.example")
				),
			):
				outcome = turn_recovery.recover_now(conversation)
			self.assertEqual(frappe.session.user, "Administrator")
		self.assertEqual(outcome, "finalized")
		self.assertEqual([f.owner for f in self.new_files(doc.name)], [USER_B])

	# ---- T5 / T10 ----------------------------------------------------------- #

	def test_t5_direct_path_as_owner_is_a_no_op(self):
		tag = self.tag()
		item, data = self.block(tag)
		message = self.assistant_message()
		with as_user(USER_B):
			with (
				self.gateway(urls={item["url"]: data}),
				patch.object(frappe, "set_user", wraps=frappe.set_user) as set_user,
			):
				turn_handler.persist_rich_outputs(
					message, self.conversation, USER_B, "pf3-run", 0, media_urls=[item]
				)
				self.assertEqual(set_user.call_count, 0)
		self.assertEqual([f.owner for f in self.new_files(message)], [USER_B])

	def test_t10_realtime_direct_path_runs_as_administrator(self):
		tag = self.tag()
		item, data = self.block(tag)
		message = self.assistant_message()
		with self.gateway(urls={item["url"]: data}):
			self.persist(message, USER_B, session="Administrator", media_urls=[item])
		self.assertEqual(frappe.session.user, "Administrator")
		self.assertEqual([f.owner for f in self.new_files(message)], [USER_B])

	# ---- T8 ----------------------------------------------------------------- #

	def test_t8_same_bytes_as_another_users_private_file_is_skipped_and_logged(self):
		from frappe.utils.file_manager import get_file_data_from_hash, save_file

		tag = self.tag()
		item, data = self.block(tag)
		with as_user(USER_C):
			theirs = save_file(f"pf3-c-{tag}.png", data, None, None, is_private=1)
		frappe.db.commit()
		self.assertEqual(theirs.owner, USER_C)
		self.assertTrue(get_file_data_from_hash(theirs.content_hash, is_private=1), "T8 would be vacuous")
		message = self.assistant_message()
		before = len(self.error_logs())
		published = MagicMock()
		with (
			self.gateway(urls={item["url"]: data}),
			patch.object(turn_handler, "_publish_to_user", published),
		):
			self.persist(message, USER_B, media_urls=[item])
		self.assertEqual(self.new_files(message), [])
		self.assertFalse(frappe.db.exists("File", {"owner": USER_B}))
		canvas_json = frappe.db.get_value(MSG, message, "canvas") or ""
		self.assertNotIn(theirs.file_url, canvas_json)
		self.assertNotIn(theirs.file_url, json.dumps([c.args for c in published.call_args_list], default=str))
		logs = self.error_logs()
		self.assertEqual(len(logs) - before, 1)
		self.assertEqual(logs[0].method, "chat worker: save gateway media block failed")
		for user in (USER_A, USER_B):
			self.assertFalse(self.read_ok(theirs.name, user))


class TestPartTwoListScope(FileOwnerCase):
	"""T7: only the linked conversation's owner lists chat-message Files."""

	def setUp(self):
		super().setUp()
		self.message = self.assistant_message()
		self.other_conversation = self.new_conversation(USER_C)
		self.legacy = self.doc_file(USER_A, attached=(MSG, self.message))  # old wrong-owner row
		self.fresh = self.doc_file(USER_B, attached=(MSG, self.message))  # new-style row
		self.todo_doc = frappe.get_doc({"doctype": "ToDo", "description": "pf3 todo", "allocated_to": USER_C})
		with as_user(USER_C):
			self.todo_doc.insert(ignore_permissions=True)
		frappe.db.commit()
		self.records.append(("ToDo", self.todo_doc.name))
		self.todo_file = self.doc_file(USER_C, attached=("ToDo", self.todo_doc.name))
		self.conv_file = self.doc_file(USER_C, attached=(CONV, self.other_conversation))

	def test_t7_unrelated_chain_and_system_manager_users_list_nothing(self):
		for user in (USER_C, USER_A, USER_SM):
			with self.subTest(user=user):
				self.assertEqual(self.listed(user, self.message), set())
		self.assertEqual(self.listed("Administrator", self.message), {self.legacy, self.fresh})

	def test_t7_owner_lists_all_rows_of_her_conversation_messages(self):
		self.assertEqual(self.listed(USER_B, self.message), {self.fresh, self.legacy})

	def test_t7_count_and_report_view(self):
		filters = {"attached_to_doctype": MSG, "attached_to_name": self.message}
		for user, expected in ((USER_C, 0), (USER_A, 0), (USER_SM, 0), (USER_B, 2), ("Administrator", 2)):
			with self.subTest(user=user), as_user(user):
				self.assertEqual(frappe.client.get_count("File", filters=filters), expected)
				frappe.local.form_dict = frappe._dict(
					doctype="File",
					fields=json.dumps(["name", "owner", "file_url"]),
					filters=json.dumps(filters),
				)
				rows = frappe.desk.reportview.get()
				self.assertEqual(len(rows["values"]) if rows else 0, expected)

	def test_t7_other_files_stay_listed(self):
		with as_user(USER_C):
			todo = set(frappe.get_list("File", {"name": self.todo_file}, pluck="name"))
			conv = set(frappe.get_list("File", {"name": self.conv_file}, pluck="name"))
		self.assertEqual(todo, {self.todo_file})
		self.assertEqual(conv, {self.conv_file})

	def fragment_names(self, user, name):
		"""The Jarvis fragment alone (independent of core's own File condition)."""
		return {
			row[0]
			for row in frappe.db.sql(
				"select `tabFile`.name from `tabFile` where `tabFile`.name = %s and "
				+ file_query_conditions(user),
				(name,),
			)
		}

	def test_t7_system_manager_still_lists_conversation_files(self):
		# M15: the conversation clause stays unrestricted for a System Manager.
		self.assertEqual(self.fragment_names(USER_SM, self.conv_file), {self.conv_file})
		self.assertEqual(self.fragment_names(USER_A, self.conv_file), set())
		self.assertEqual(self.fragment_names(USER_SM, self.legacy), set())

	def test_t7_explicit_file_docshare_depends_on_the_frappe_major(self):
		frappe.share.add("File", self.fresh, USER_C, read=1, flags={"ignore_share_permission": True})
		frappe.db.commit()
		listed = self.listed(USER_C, self.message)
		if int(frappe.__version__.split(".")[0]) >= 16:
			self.assertEqual(listed, {self.fresh})  # v16 ORs shares with the hook result
		else:
			# v15 ORs shares only with _fetch_shared_documents, which a plain File read does not set.
			self.assertEqual(listed, set())

	def test_t7_orphan_message_file_is_listed_to_nobody_but_administrator(self):
		orphan = self.doc_file(USER_B, attached=(MSG, f"pf3-missing-{self.tag()}"))
		for user in (USER_B, USER_C, USER_SM):
			with as_user(user):
				self.assertEqual(set(frappe.get_list("File", {"name": orphan}, pluck="name")), set(), user)
		with as_user("Administrator"):
			self.assertEqual(set(frappe.get_list("File", {"name": orphan}, pluck="name")), {orphan})

	def test_t7_sql_fragment_shapes(self):
		self.assertEqual(file_query_conditions("Administrator"), "")
		plain = file_query_conditions(USER_C)
		self.assertIn("Jarvis Conversation", plain)
		sm = file_query_conditions(USER_SM)
		self.assertNotIn("!= 'Jarvis Conversation'", sm)
		for fragment in (plain, sm):
			# Pinned: a correlated scalar subquery, never an exists-join (MariaDB materialises that
			# into an uncorrelated IN over every message), and no File.owner arm for message Files.
			self.assertIn("!= 'Jarvis Chat Message'", fragment)
			self.assertIn(
				"(select c.owner from `tabJarvis Chat Message` m join `tabJarvis Conversation` c "
				"on c.name = m.conversation where m.name = `tabFile`.`attached_to_name`) = ",
				fragment,
			)
			self.assertNotIn("exists (select 1 from `tabJarvis Chat Message`", fragment)
			self.assertNotIn("`tabFile`.`owner` = 'pf3", fragment.split("!= 'Jarvis Chat Message'")[1])
		# The user name is escaped (a quote cannot end the string).
		self.assertIn("'x\\'y@example.com'", file_query_conditions("x'y@example.com"))


class TestCollaborativeRead(CommittedCollaborationCase):
	"""T6: after the chat turns collaborative, only the File owner arm can still pass."""

	def setUp(self):
		self.tags = []
		super().setUp()

	def tearDown(self):
		frappe.set_user("Administrator")
		messages = frappe.get_all(MSG, {"conversation": self.conversation}, pluck="name")
		for name in frappe.get_all("File", {"attached_to_name": ["in", messages or ["-"]]}, pluck="name"):
			url = frappe.db.get_value("File", name, "file_url")
			frappe.delete_doc("File", name, ignore_permissions=True, force=True)
			path = os.path.join(private_dir(), os.path.basename(url or ""))
			if url and os.path.isfile(path):
				os.unlink(path)
		for tag in self.tags:
			for path in glob(os.path.join(private_dir(), f"*{tag}*")):
				os.unlink(path)
		super().tearDown()

	def test_t6_owner_reads_file_written_by_a_chain_user_turn(self):
		from jarvis.chat import collaboration_files
		from jarvis.chat.chat_permissions import has_message_permission

		self.tags.append(uuid.uuid4().hex[:10])
		# OD-10: the turn's image is a block of the conversation's own session, never a path.
		session_key = f"agent:main:dashboard:{uuid.uuid4()}"
		frappe.db.set_value(CONV, self.conversation, "session_key", session_key, update_modified=False)
		attachment = str(uuid.uuid4())
		self.tags.append(attachment)
		item = {
			"url": f"/api/chat/media/outgoing/{quote(session_key, safe='')}/{attachment}/full",
			"mime_type": "image/png",
		}
		with as_user(OUTSIDER):
			message = make_message(self.conversation, role="assistant", content="")
		frappe.db.commit()
		with (
			synthetic_runtime_profile(),
			patch.object(generated_media, "fetch_media_url", return_value=make_png(self.tags[0])),
			patch.object(turn_handler.device, "device_bearer", return_value="pf3-token"),
			patch.object(turn_handler, "_publish_to_user"),
		):
			with as_user(OUTSIDER):
				turn_handler.persist_rich_outputs(
					message, self.conversation, OWNER, "pf3-run", 0, media_urls=[item]
				)
		# The chat turns collaborative AFTER the private turn wrote its File.
		frappe.db.set_value(CONV, self.conversation, "collaboration_active", 1)
		frappe.db.commit()
		item = json.loads(frappe.db.get_value(MSG, message, "canvas"))[0]
		rows = frappe.get_all("File", {"file_url": item["file_url"]}, ["name", "owner"])
		self.assertEqual(
			len(rows), 1, "the reader must be able to SEE the row; the refusal is a permission one"
		)
		# The conversation is collaborative, so the message arm refuses even its owner.
		with as_user(OWNER):
			self.assertFalse(has_message_permission(frappe.get_doc(MSG, message), "read", OWNER))
			doc = collaboration_files.read_file(self.conversation, item["file_url"])
		self.assertEqual(doc.name, rows[0].name)
		self.assertEqual(rows[0].owner, OWNER)


class TestFefoCleanupOwners(FileOwnerCase):
	"""T9 (Part 1b): the rejected-canvas cleanup accepts Files owned by the Run conversation's owner."""

	def run_cleanup(self, file_owner, *, conv_owner=USER_B, attached="FEFO-MSG"):
		"""Mocked rows, REAL ``_fefo_conversation_owner``. ``conv_owner`` is what the conversation
		lookup returns, or an Exception instance to make the lookup raise. Returns the deleted
		Files and the ``_fefo_cleanup_log`` mock."""
		run_doc = frappe._dict(
			name="FEFO-RUN", agent=agent_runs.FEFO_AGENT, dashboard="", conversation="FEFO-CONVERSATION"
		)
		message = frappe._dict(
			name="FEFO-MSG", owner=USER_A, canvas=frappe.as_json([{"file_url": "/private/files/fefo.png"}])
		)
		file_doc = frappe._dict(
			name="FEFO-FILE",
			file_url="/private/files/fefo.png",
			is_private=1,
			attached_to_doctype=MSG,
			attached_to_name=attached,
			owner=file_owner,
		)

		def get_value(doctype, name, field=None, *args, **kwargs):
			if isinstance(conv_owner, Exception):
				raise conv_owner
			return conv_owner

		with (
			patch.object(agent_scope, "fefo_run_visibility_is_current", return_value=False),
			patch.object(agent_runs, "_fefo_dedicated_conversation", return_value="FEFO-CONVERSATION"),
			patch.object(agent_runs, "_fefo_canvas_messages", return_value=[message]),
			patch.object(agent_runs.frappe, "get_all", return_value=[file_doc]),
			patch.object(agent_runs.frappe, "delete_doc") as delete_doc,
			patch.object(agent_runs.frappe.db, "set_value"),
			patch.object(agent_runs.frappe.db, "get_value", side_effect=get_value) as lookup,
			patch.object(agent_runs, "_fefo_cleanup_log") as log,
		):
			agent_runs.clear_untrusted_fefo_artifacts(
				run_doc, frappe._dict(owner=USER_B, reviewer=USER_B), proof_must_be_invalid=True
			)
		# The helper is given the verified Run conversation name and reads its owner.
		lookup.assert_any_call("Jarvis Conversation", "FEFO-CONVERSATION", "owner")
		return [call.args for call in delete_doc.call_args_list], log

	def test_t9_new_style_row_owned_by_conversation_owner_is_deleted(self):
		self.assertEqual(self.run_cleanup(USER_B)[0], [("File", "FEFO-FILE")])

	def test_t9_old_style_row_owned_by_placeholder_owner_is_deleted(self):
		self.assertEqual(self.run_cleanup(USER_A)[0], [("File", "FEFO-FILE")])

	def test_t9_row_owned_by_third_user_is_kept(self):
		self.assertEqual(self.run_cleanup(USER_C)[0], [])

	def test_t9_unreadable_conversation_owner_falls_back_to_the_old_check(self):
		deleted, log = self.run_cleanup(USER_B, conv_owner="")
		self.assertEqual(deleted, [])
		deleted, log = self.run_cleanup(USER_A, conv_owner="")
		self.assertEqual(deleted, [("File", "FEFO-FILE")])

	def test_t9_failed_owner_read_is_logged_by_the_real_helper_and_deletes_no_more(self):
		deleted, log = self.run_cleanup(USER_B, conv_owner=RuntimeError("db down"))
		self.assertEqual(deleted, [])
		messages = [call.args[0] for call in log.call_args_list]
		self.assertIn("could not read the rejected FEFO conversation owner", messages)
		deleted, _ = self.run_cleanup(USER_A, conv_owner=RuntimeError("db down"))
		self.assertEqual(deleted, [("File", "FEFO-FILE")])

	def test_t9_file_of_another_message_is_kept(self):
		self.assertEqual(self.run_cleanup(USER_B, attached="OTHER-MSG")[0], [])

	def test_t9_helper_reads_the_real_owner(self):
		self.assertEqual(agent_runs._fefo_conversation_owner(self.conversation), USER_B)
		self.assertEqual(agent_runs._fefo_conversation_owner("no-such-conversation"), "")

	def test_t9_end_to_end_part1_file_is_removed_by_the_real_cleanup(self):
		"""A File written by Part 1 (owner B, placeholder owned by A) is deleted by the real
		cleanup, with real rows; only the Run association check is stubbed."""
		tag = self.tag()
		item, data = self.block(tag)
		message = self.assistant_message()
		with self.gateway(urls={item["url"]: data}):
			self.persist(message, USER_B, media_urls=[item])
		(file,) = self.new_files(message)
		self.assertEqual(file.owner, USER_B)
		self.assertEqual(frappe.db.get_value(MSG, message, "owner"), USER_A)
		run_doc = frappe._dict(
			name="FEFO-RUN", agent=agent_runs.FEFO_AGENT, dashboard="", conversation=self.conversation
		)
		with (
			patch.object(agent_scope, "fefo_run_visibility_is_current", return_value=False),
			patch.object(agent_runs, "_fefo_dedicated_conversation", return_value=self.conversation),
		):
			agent_runs.clear_untrusted_fefo_artifacts(
				run_doc, frappe._dict(owner=USER_B, reviewer=USER_B), proof_must_be_invalid=True
			)
		self.assertEqual(self.new_files(message), [])
		self.assertFalse(frappe.db.get_value(MSG, message, "canvas"))
