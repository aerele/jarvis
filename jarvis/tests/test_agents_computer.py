"""The agent's private computer (Amendments 17 of docs/agents-framework-contract.md).

A fake pool stands in for the computer pool (its HTTP API is the slice contract of the
design, section 11). Every tool call goes through the real ``call_tool`` chain or the
real ``_run_tool``, so identity comes from the session key exactly as in production.
"""

from __future__ import annotations

import base64
import contextlib
import json
import re
from unittest.mock import patch
from urllib.parse import urlsplit

import frappe

from jarvis import api
from jarvis.agents import api_agents, api_computer, computer
from jarvis.chat import user_agent_sync, user_agents
from jarvis.chat.actions_api import confirm_tool
from jarvis.exceptions import PermissionDeniedError
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_abilities import AbilityCase
from jarvis.tests.test_agents_card import TELEGRAM_KEY, data
from jarvis.tests.test_api import _FakeRequest
from jarvis.tests.test_confirm_gate import _spy_mint
from jarvis.tests.test_part3_security import _ensure_user
from jarvis.tools import _agent_run_ctx


def _parked(result) -> bool:
	data = result.get("data") if isinstance(result, dict) else None
	return isinstance(data, dict) and data.get("status") == "pending_confirmation"


READ = user_agents.LEVEL_READ
CHANGE = user_agents.LEVEL_CHANGE
SESSION = computer.SESSION
ACTION = computer.ACTION
SETTINGS = "Jarvis Settings"
ADMIN = "uac-sysman@example.com"  # a System Manager, still not the person
POOL_URL = "http://127.0.0.1:18850"
POOL_TOKEN = "pool-credential-for-tests"
_ROUTE = re.compile(r"^/v1/computer/([^/]+)(?:/([a-z-]+))?$")


class FakePool:
	"""The pool's HTTP API (design section 11), in memory. ``calls`` records every call."""

	def __init__(self):
		self.calls: list[tuple] = []
		self.leases: dict[str, dict] = {}
		self.by_key: dict[tuple, str] = {}
		self.status_for: dict[str, int] = {}  # route kind -> forced HTTP status
		self.down = False
		self.on_acquire = None
		self.stale_lease = None  # a box the pool still holds with an older sites list
		self.page = None  # a forced browser answer

	# The pool's strict bodies (design section 11): an unknown field is a 400.
	FIELDS = {
		"acquire": {"tenant", "person", "agent_id", "files", "allow"},
		"browser": {"action", "url", "ref", "text", "key"},
		"shell": {"cmd", "timeout_s"},
		"file": {"op", "path", "b64"},
		"control": {"holder"},
		"view-token": set(),
	}

	def __call__(self, method, url, body, headers, timeout):
		path = urlsplit(url).path
		self.calls.append((method, path, body, headers, timeout))
		if self.down:
			raise ConnectionError("refused")
		if headers.get("Authorization") != f"Bearer {POOL_TOKEN}":
			return 401, {"error": "unauthorized"}
		kind_of = "acquire" if path == "/v1/computer/acquire" else (_ROUTE.match(path).group(2) or "")
		if body is not None and set(body) - self.FIELDS.get(kind_of, set()):
			return 400, {"error": "invalid_request"}
		if kind_of == "shell" and body["timeout_s"] > 120:
			return 400, {"error": "invalid_request"}
		if path == "/v1/computer/acquire":
			if self.stale_lease:
				lease, self.stale_lease = self.stale_lease, None
				return 200, {"lease": lease, "reused": True, "allow_ignored": True}
			if "acquire" in self.status_for:
				return self.status_for["acquire"], {"error": "busy"}
			key = (body["tenant"], body["person"], body["agent_id"])
			lease = self.by_key.get(key)
			reused = lease in self.leases
			if not reused:
				lease = f"lease{len(self.by_key) + 1:04d}{frappe.generate_hash(length=8)}"
				self.by_key[key] = lease
				self.leases[lease] = {"control": "agent", "files": {}, "key": key}
			for f in body.get("files") or []:
				self.leases[lease]["files"][f["name"]] = f["b64"]
			if self.on_acquire:
				self.on_acquire(lease)
			return 200, {"lease": lease, "reused": reused, "expires_at": "2026-11-30 12:00:00"}
		lease, kind = _ROUTE.match(path).groups()
		if kind in self.status_for:
			return self.status_for[kind], {"error": "forced"}
		box = self.leases.get(lease)
		if box is None:
			return 404, {"error": "gone"}
		if method == "GET":
			return 200, {
				"state": "ready",
				"control": box["control"],
				"idle_s": 0,
				"url": "https://example.com/",
				"title": "Example",
			}
		if method == "DELETE":
			del self.leases[lease]
			return 200, {"ok": True}
		if kind in ("browser", "shell", "file") and box["control"] == "person":
			return 423, {"error": "person_in_control"}
		if kind == "browser":
			action = body["action"]
			if self.page is not None and action in ("navigate", "snapshot"):
				return 200, self.page
			if body.get("ref") == "missing":
				return 400, {"error": "ref_not_found"}
			if action == "snapshot":
				return 200, {"url": "https://example.com/", "title": "Example", "text": "[e1] Sign in"}
			if action == "screenshot":
				return 200, {"png_b64": base64.b64encode(b"\x89PNG fake").decode()}
			return 200, {"ok": True, "url": body.get("url") or "https://example.com/", "title": "Example"}
		if kind == "shell":
			return 200, {"exit_code": 0, "stdout": "hello", "stderr": ""}
		if kind == "file":
			if body["op"] == "write":
				box["files"][body["path"]] = body["b64"]
				return 200, {"ok": True}
			if body["op"] == "read":
				return (
					(200, {"b64": box["files"][body["path"]]})
					if body["path"] in box["files"]
					else (404, {"error": "no file"})
				)
			return 200, {"entries": [{"name": n, "size": 1} for n in box["files"]]}
		if kind == "control":
			box["control"] = body["holder"]
			return 200, {"control": body["holder"]}
		if kind == "view-token":
			return 200, {"view_token": "viewtok_" + "a" * 24, "expires_at": "2026-11-30 12:01:00"}
		return 404, {"error": "unknown"}

	def kinds(self) -> list[str]:
		return [
			(_ROUTE.match(p).group(2) or m) if p != "/v1/computer/acquire" else "acquire"
			for m, p, *_ in self.calls
		]


class ComputerCase(AbilityCase):
	def setUp(self):
		super().setUp()
		_ensure_user(ADMIN, ["Jarvis User"])
		frappe.get_doc("User", ADMIN).add_roles("System Manager")
		# Operator values live in site config, never on Jarvis Settings.
		self.conf = {"computer_enabled": 1, "computer_pool_url": POOL_URL, "computer_pool_token": POOL_TOKEN}
		self._start(patch.dict(frappe.conf, self.conf))
		self.pool = FakePool()
		self._start(patch("jarvis.agents.computer._transport", self.pool))
		self._start(patch("frappe.enqueue", side_effect=self._run_release_now))
		frappe.db.delete(SESSION)
		frappe.db.delete(ACTION)
		self.addCleanup(frappe.db.delete, SESSION)
		self.addCleanup(frappe.db.delete, ACTION)

	@staticmethod
	def _run_release_now(method, **kwargs):
		"""The background release, run at once so the fake pool sees it."""
		if method == "jarvis.agents.computer.release_lease":
			computer.release_lease(kwargs["lease"])

	def deletes(self) -> list[str]:
		return [p.rsplit("/", 1)[-1] for m, p, *_ in self.pool.calls if m == "DELETE"]

	def switch(self, on: bool):
		frappe.conf["computer_enabled"] = 1 if on else 0

	def agent(self, level=READ, owner=OWNER, **values):
		values.setdefault("computer", 1)
		values.setdefault("computer_sites", "example.com\n*.example.com")
		return self.level_agent(level, owner, **values)

	def share(self, agent, *users):
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, agent.name)
			doc.visibility = "Shared" if users else "Private"
			doc.set("access", [{"principal_type": "User", "principal": u} for u in users])
			doc.save()

	def thread(self, agent, user=OWNER, **kw) -> str:
		"""The session key of a new web chat of ``user`` with ``agent``."""
		with _as(user):
			conv = user_agents.open_conversation(
				frappe.db.get_value(DOCTYPE, agent.name, "*", as_dict=True), **kw
			)
		return frappe.db.get_value("Jarvis Conversation", conv, "session_key")

	@contextlib.contextmanager
	def plugin(self, key, persist=False):
		headers = {"X-Jarvis-Token": "t", "X-Jarvis-Session": key}
		with contextlib.ExitStack() as stack:
			stack.enter_context(patch.object(frappe, "request", _FakeRequest(headers), create=True))
			stack.enter_context(patch("jarvis.api.validate_plugin_request", return_value=key))
			stack.enter_context(patch("jarvis.chat.site_pin.pin_if_unset"))
			if not persist:
				stack.enter_context(patch("jarvis.api._persist_and_publish_tool_call"))
			yield

	def call(self, tool, key, /, persist=False, confirm=True, **args):
		"""``tool`` through the agent's real plugin door (``call_tool``) on session ``key``.
		``persist``: also write the chat receipt, as production does. A ``computer_open``
		that parks its card (RC16) is confirmed by the chat's person, unless ``confirm`` is
		false, and the answer of the confirmed call is returned as the tool's envelope."""
		patcher, captured = _spy_mint()
		with self.plugin(key, persist), patcher:
			try:
				result = api.call_tool(tool=tool, args=args)
			finally:
				frappe.set_user("Administrator")
		self.last_token = captured.get("token")
		if not (tool == "computer_open" and confirm and _parked(result)):
			return result
		return self.confirm(
			self.last_token, frappe.db.get_value("Jarvis Chat Session", {"session_key": key}, "user")
		)

	def confirm(self, token, user):
		"""The person's Confirm click on the parked card: the confirmed call's own answer,
		or its refusal, as a tool envelope."""
		seen: dict = {}
		real = computer.open_computer

		def spy(*a, **k):
			try:
				seen["data"] = real(*a, **k)
			except Exception as exc:
				seen["error"] = str(exc)
				raise
			return seen["data"]

		with patch("jarvis.agents.computer.open_computer", side_effect=spy), _as(user):
			done = confirm_tool(token)
		if "data" in seen:
			return {"ok": True, "data": seen["data"]}
		return {"ok": False, "error": {"message": seen.get("error") or str(done)}, "confirm": done}

	def ok(self, result):
		self.assertTrue(result.get("ok"), result)
		return result["data"]

	def refused(self, result, sentence=None):
		self.assertFalse(result.get("ok"), result)
		if sentence:
			self.assertEqual(result["error"]["message"], sentence)

	def live_rows(self, agent, person=OWNER):
		return frappe.get_all(
			SESSION, filters={"agent": agent.name, "person": person, "state": "ready"}, pluck="name"
		)


class TestComputerIdentity(ComputerCase):
	def test_the_person_and_agent_come_from_the_session_only(self):
		agent = self.agent()
		self.share(agent, OTHER)
		other_agent = self.agent(agent_name="Another agent")
		mine, theirs = self.thread(agent, OWNER), self.thread(agent, OTHER)
		# Arguments naming another person or agent change nothing: the tool takes none.
		self.ok(
			self.call(
				"computer_open",
				mine,
				person=OTHER,
				user=OTHER,
				agent=other_agent.name,
				agent_id=other_agent.agent_id,
			)
		)
		self.ok(self.call("computer_open", theirs, person=OWNER, agent_id=other_agent.agent_id))
		acquires = [c[2] for c in self.pool.calls if c[1] == "/v1/computer/acquire"]
		self.assertEqual(
			[a["person"] for a in acquires], [computer.person_key(OWNER), computer.person_key(OTHER)]
		)
		self.assertEqual({a["agent_id"] for a in acquires}, {agent.agent_id})
		self.assertEqual({a["tenant"] for a in acquires}, {frappe.local.site})
		self.assertNotIn(OWNER, str(acquires))
		self.assertEqual(len(self.live_rows(agent, OWNER)), 1)
		self.assertEqual(len(self.live_rows(agent, OTHER)), 1)
		self.assertEqual(self.live_rows(other_agent), [])
		# Two people of one shared agent get two computers.
		self.assertEqual(len(self.pool.leases), 2)

	def test_the_pool_credential_is_sent_and_never_logged(self):
		agent = self.agent()
		key = self.thread(agent)
		self.pool.down = True
		with patch("jarvis.agents.computer.frappe.logger") as logger:
			out = self.ok(self.call("computer_open", key))
		self.assertEqual(out["message"], computer.UNREACHABLE)
		logged = str(logger.mock_calls)
		self.assertIn("unreachable", logged)
		self.assertNotIn(POOL_TOKEN, logged)
		self.assertEqual(self.pool.calls[0][3]["Authorization"], f"Bearer {POOL_TOKEN}")


class TestComputerGates(ComputerCase):
	def test_switch_off_takes_the_tools_away_and_refuses_them(self):
		agent = self.agent()
		row = frappe.db.get_value(DOCTYPE, agent.name, "*", as_dict=True)
		self.assertTrue(set(user_agents.COMPUTER_TOOLS) <= set(user_agents.effective_tools(row)))
		key = self.thread(agent)
		self.switch(False)
		self.assertFalse(set(user_agents.COMPUTER_TOOLS) & set(user_agents.effective_tools(row)))
		self.assertEqual(user_agents.tool_refusal(key, OWNER, "computer_open"), user_agents.COMPUTER_SITE_OFF)
		self.refused(self.call("computer_open", key), user_agents.COMPUTER_SITE_OFF)
		with patch.object(user_agent_sync.card, "models_offered", return_value=[]):
			entry = next(e for e in user_agent_sync.build_payload() if e["id"] == agent.agent_id)
		self.assertFalse([t for t in entry["tools_allow"] if "computer_" in t])
		self.assertEqual(self.pool.calls, [])

	def test_a_missing_pool_credential_is_the_switch_off(self):
		agent = self.agent()
		frappe.conf.pop("computer_pool_token")
		self.assertFalse(computer.available())
		frappe.conf["computer_pool_token"] = POOL_TOKEN
		for bad in ("ftp://pool.example.com", "pool.example.com:18850", "http://"):
			with self.subTest(url=bad), patch.dict(frappe.conf, {"computer_pool_url": bad}):
				self.assertFalse(computer.available())
		self.assertFalse(frappe.get_meta(SETTINGS).has_field("computer_pool_token"))
		frappe.conf.pop("computer_pool_token")
		self.refused(self.call("computer_open", self.thread(agent)), user_agents.COMPUTER_SITE_OFF)
		self.assertEqual(self.pool.calls, [])

	def test_an_agent_without_the_computer_is_refused(self):
		agent = self.agent(computer=0)
		key = self.thread(agent)
		for tool in user_agents.COMPUTER_TOOLS:
			with self.subTest(tool=tool):
				self.assertEqual(user_agents.tool_refusal(key, OWNER, tool), user_agents.COMPUTER_OFF)
		self.refused(self.call("computer_open", key), user_agents.COMPUTER_OFF)
		row = frappe.db.get_value(DOCTYPE, agent.name, "*", as_dict=True)
		self.assertFalse(set(user_agents.COMPUTER_TOOLS) & set(user_agents.effective_tools(row)))
		self.assertEqual(self.pool.calls, [])

	def test_an_unshared_person_is_refused_before_the_pool(self):
		agent = self.agent()
		self.share(agent, OTHER)
		key = self.thread(agent, OTHER)
		self.share(agent)
		self.refused(self.call("computer_open", key))
		self.refused(self.call("computer_shell", key, command="id"))
		# Past the limiter too: the tool body checks may_use on its own.
		_agent_run_ctx.set_session_key(key)
		with _as(OTHER), self.assertRaises(PermissionDeniedError):
			computer.open_computer()
		self.assertEqual(self.pool.calls, [])

	def test_telegram_is_refused_in_plain_words(self):
		agent = self.agent()
		key = TELEGRAM_KEY.format(agent.agent_id)
		for tool in user_agents.COMPUTER_TOOLS:
			with self.subTest(tool=tool):
				self.assertEqual(user_agents.tool_refusal(key, OWNER, tool), user_agents.COMPUTER_WEB_ONLY)
		_agent_run_ctx.set_session_key(key)
		with _as(OWNER), self.assertRaises(PermissionDeniedError) as caught:
			computer.open_computer()
		self.assertEqual(str(caught.exception), user_agents.COMPUTER_WEB_ONLY)
		self.assertNotIn("computer_", user_agents.COMPUTER_WEB_ONLY)
		self.assertEqual(self.pool.calls, [])

	def test_routines_scheduled_runs_and_plain_calls_are_refused(self):
		agent = self.agent()
		with _as(OWNER), self.assertRaises(PermissionDeniedError):
			computer.open_computer()  # no agent session at all
		frappe.flags.in_agent_routine = True
		frappe.flags.agent_routine_agent = agent.name
		with _as(OWNER), self.assertRaises(PermissionDeniedError):
			computer.open_computer()
		self._clear_routine_flags()
		self.refused(self.call("computer_open", self.thread(agent, agent_initiated=True)))
		self.assertEqual(self.pool.calls, [])

	def test_the_computer_switches_on_only_where_it_fits_and_is_offered(self):
		# Amendments 20: the core is small, so a level agent fits. A Custom agent with 56 picks,
		# memory and the 9 computer tools is over the runtime cap.
		with self.assertRaises(frappe.ValidationError):
			self.make_agent(
				ability_level=user_agents.LEVEL_CUSTOM,
				tools_json=json.dumps(sorted(user_agents.pickable_tools())[:56]),
				enabled=1,
				computer=1,
				computer_sites="example.com",
			)
		frappe.db.delete(DOCTYPE)
		self.assertTrue(user_agents.computer_fits({"ability_level": CHANGE, "memory_enabled": 1}))
		agent = self.agent(computer=0)
		self.switch(False)
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			api_agents.update_agent(agent.name, computer=1)
		self.switch(True)
		with _as(OWNER):
			dto = data(api_agents.update_agent(agent.name, computer=1))
		self.assertTrue(dto["computer"])
		self.assertTrue(dto["computer_available"])
		row = frappe.db.get_value(DOCTYPE, agent.name, "*", as_dict=True)
		self.assertTrue(user_agents.computer_fits(row))
		self.assertEqual(len(user_agents.effective_tools(row)), len(set(user_agents.effective_tools(row))))
		self.assertLessEqual(len(user_agents.effective_tools(row)), user_agents.MAX_TOOLS)
		self.switch(False)
		with _as(OWNER):
			dto = data(api_agents.get_agent(agent.name))
		self.assertEqual((dto["computer"], dto["computer_available"]), (True, False))


class TestComputerTools(ComputerCase):
	def test_open_browse_look_act_shell_file_and_close(self):
		agent = self.agent()
		key = self.thread(agent)
		opened = self.ok(self.call("computer_open", key))
		self.assertEqual((opened["state"], opened["reused"]), ("ready", False))
		self.assertEqual(
			self.ok(self.call("computer_browse", key, url="https://example.com/a?b=1"))["title"], "Example"
		)
		page = self.ok(self.call("computer_look", key))
		self.assertIn("[e1]", page["text"])
		self.ok(self.call("computer_act", key, action="type", ref="e1", text="secret words"))
		self.assertEqual(self.ok(self.call("computer_shell", key, command="echo hello"))["stdout"], "hello")
		self.ok(self.call("computer_file", key, op="write", path="notes.txt", content="abc"))
		self.assertEqual(self.ok(self.call("computer_file", key, op="read", path="notes.txt"))["text"], "abc")
		shot = self.ok(self.call("computer_screenshot", key))
		self.assertEqual(shot["kind"], "file_pages")
		self.assertEqual(shot["pages"][0]["mime"], "image/png")
		self.assertTrue(self.ok(self.call("computer_close", key))["closed"])
		self.assertEqual(self.live_rows(agent), [])
		self.assertEqual(self.pool.leases, {})
		self.assertIn("DELETE", [c[0] for c in self.pool.calls])
		# A second open after the close is a fresh computer.
		self.assertFalse(self.ok(self.call("computer_open", key))["reused"])
		log = frappe.get_all(
			ACTION, filters={"person": OWNER}, fields=["action", "target", "ok"], order_by="creation asc"
		)
		kinds = [r.action for r in log]
		self.assertEqual(kinds[:4], ["open", "browse", "look", "act"])
		self.assertIn("shell", kinds)
		self.assertEqual(next(r.target for r in log if r.action == "browse"), "example.com")
		self.assertEqual(next(r.target for r in log if r.action == "shell"), "echo hello")
		self.assertNotIn("secret words", str(log))

	def test_internal_addresses_are_refused_before_the_pool(self):
		key = self.thread(self.agent())
		self.ok(self.call("computer_open", key))
		before = len(self.pool.calls)
		site = frappe.local.site
		for url in (
			"http://127.0.0.1/",
			"http://127.1/",
			"http://2130706433/",
			"http://0x7f000001/",
			"http://0177.0.0.1/",
			"http://10.0.0.5:8080/admin",
			"http://[::1]/",
			"http://[fe80::1%25eth0]/",
			"http://169.254.169.254/latest/meta-data/",
			"http://localhost/",
			"http://LOCALHOST./",
			"http://erp.localhost/",
			"http://printer.local/",
			"http://db.internal/",
			f"https://{site}/app",
			"https://user:pass@example.com/",
			"https://example.com@evil.test/",
			"https://www.example.com:8443/x",
		):
			with self.subTest(url=url):
				self.refused(self.call("computer_browse", key, url=url), computer.ADDRESS_REFUSED)
		self.assertEqual(len(self.pool.calls), before)
		self.assertEqual(
			self.ok(self.call("computer_browse", key, url="https://www.example.com/x"))["title"],
			"Example",
		)
		self.assertEqual(len(self.pool.calls), before + 1)

	def test_an_action_before_open_says_so(self):
		key = self.thread(self.agent())
		self.refused(self.call("computer_shell", key, command="id"), computer.NOT_OPEN)

	def test_files_go_in_only_when_the_person_may_read_them(self):
		agent = self.agent()
		key = self.thread(agent)
		with _as(OTHER):
			theirs = self.private_file("theirs.txt", b"other person's data")
		with _as(OWNER):
			mine = self.private_file("mine.txt", b"my data")
		self.refused(self.call("computer_open", key, files=[mine, theirs]), computer.FILE_REFUSED)
		self.refused(self.call("computer_open", key, files=["no-such-file"]), computer.FILE_REFUSED)
		self.assertEqual(self.pool.calls, [])
		self.ok(self.call("computer_open", key, files=[mine]))
		box = next(iter(self.pool.leases.values()))
		self.assertEqual(base64.b64decode(box["files"]["mine.txt"]), b"my data")

	def test_save_makes_a_private_file_only_the_person_can_read(self):
		agent = self.agent()
		self.share(agent, OTHER)
		key = self.thread(agent)
		self.ok(self.call("computer_open", key))
		self.ok(self.call("computer_file", key, op="write", path="report.csv", content="a,b\n1,2\n"))
		saved = self.ok(self.call("computer_save", key, path="report.csv", file_name="../../etc/report.csv"))
		row = frappe.db.get_value(
			"File", saved["file"], ["owner", "is_private", "file_name", "attached_to_doctype"], as_dict=True
		)
		self.assertEqual((row.owner, row.is_private, row.attached_to_doctype), (OWNER, 1, None))
		# Frappe adds a random part to a private file's name; the path is never kept.
		self.assertTrue(row.file_name.startswith("report") and row.file_name.endswith(".csv"), row.file_name)
		self.assertTrue(frappe.has_permission("File", "read", doc=saved["file"], user=OWNER))
		self.assertFalse(frappe.has_permission("File", "read", doc=saved["file"], user=OTHER))

	def private_file(self, name, content) -> str:
		doc = frappe.get_doc({"doctype": "File", "file_name": name, "is_private": 1, "content": content})
		doc.insert(ignore_permissions=True)
		return doc.name


class TestComputerPoolAnswers(ComputerCase):
	def test_busy_person_in_control_gone_and_unreachable(self):
		agent = self.agent()
		key = self.thread(agent)
		self.pool.status_for["acquire"] = 429
		self.assertEqual(self.ok(self.call("computer_open", key))["message"], computer.BUSY)
		self.assertEqual(self.live_rows(agent), [])
		del self.pool.status_for["acquire"]
		computer.clear_open_refusal(agent.name, OWNER)  # the pause after a busy answer is over
		self.ok(self.call("computer_open", key))
		lease = next(iter(self.pool.leases))
		self.pool.leases[lease]["control"] = "person"
		self.assertEqual(
			self.ok(self.call("computer_shell", key, command="id"))["message"], computer.PERSON_IN_CONTROL
		)
		self.pool.leases[lease]["control"] = "agent"
		self.pool.down = True
		self.assertEqual(self.ok(self.call("computer_look", key))["message"], computer.UNREACHABLE)
		self.pool.down = False
		del self.pool.leases[lease]  # the reaper took it
		gone = self.ok(self.call("computer_browse", key, url="https://example.com"))
		self.assertEqual((gone["message"], gone["closed"]), (computer.GONE, True))
		self.assertEqual(self.live_rows(agent), [])
		failed = frappe.get_all(ACTION, filters={"person": OWNER, "ok": 0}, pluck="action")
		self.assertEqual(sorted(failed), ["browse", "look", "open", "shell"])
		for sentence in (computer.BUSY, computer.PERSON_IN_CONTROL, computer.GONE, computer.UNREACHABLE):
			self.assertNotIn("computer_", sentence)
			self.assertFalse(set(sentence) & {chr(0x2013), chr(0x2014)})

	def test_one_live_row_per_agent_and_person_under_concurrent_open(self):
		agent = self.agent()
		key = self.thread(agent)

		def the_other_request_won(lease):
			# The second request of the same person commits its row while this one waits
			# on the pool: this request's insert must collide and keep that row.
			self.pool.on_acquire = None
			frappe.get_doc(
				{
					"doctype": SESSION,
					"agent": agent.name,
					"agent_id": agent.agent_id,
					"person": OWNER,
					"lease": lease,
					"state": "ready",
					"control": "agent",
					"live_key": computer.live_key(agent.name, OWNER),
				}
			).insert(ignore_permissions=True)

		self.pool.on_acquire = the_other_request_won
		self.ok(self.call("computer_open", key))
		self.assertEqual(len(self.live_rows(agent)), 1)
		self.assertTrue(self.ok(self.call("computer_open", key))["reused"])
		self.assertEqual(len(self.live_rows(agent)), 1)
		self.assertEqual([k for k in self.pool.kinds() if k == "acquire"], ["acquire"])


class TestTakeControl(ComputerCase):
	def test_take_control_hand_back_and_close(self):
		agent = self.agent()
		key = self.thread(agent)
		with _as(OWNER):
			self.assertEqual(data(api_computer.get_computer(agent.name))["state"], "closed")
		self.ok(self.call("computer_open", key))
		with _as(OWNER), patch.dict(frappe.conf, {"computer_view_base": "/computer-view"}):
			view = data(api_computer.get_computer(agent.name))
			taken = data(api_computer.take_control(agent.name))
		self.assertEqual(
			(view["state"], view["control"], view["available"], view["enabled"]),
			("ready", "agent", True, True),
		)
		self.assertEqual(taken["view_url"], "/computer-view/view/viewtok_" + "a" * 24 + "/")
		self.assertEqual(taken["control"], "person")
		before = len(self.pool.calls)
		# While the person holds it, the agent waits, and the pool is not even asked.
		self.assertEqual(
			self.ok(self.call("computer_shell", key, command="id"))["message"], computer.PERSON_IN_CONTROL
		)
		self.assertEqual(len(self.pool.calls), before)
		with _as(OWNER):
			self.assertEqual(data(api_computer.hand_back(agent.name))["control"], "agent")
		self.assertEqual(self.ok(self.call("computer_shell", key, command="id"))["exit_code"], 0)
		with _as(OWNER):
			self.assertEqual(data(api_computer.close_computer(agent.name))["state"], "closed")
		self.assertEqual(self.pool.leases, {})
		self.assertEqual(self.live_rows(agent), [])

	def test_only_the_person_and_only_while_they_may_use_it(self):
		agent = self.agent()
		self.ok(self.call("computer_open", self.thread(agent)))
		for fn in (
			api_computer.get_computer,
			api_computer.take_control,
			api_computer.hand_back,
			api_computer.close_computer,
		):
			with self.subTest(fn=fn.__name__), _as(OTHER), self.assertRaises(frappe.PermissionError):
				fn(agent.name)
		self.share(agent, OTHER)
		with _as(OTHER):
			# A shared person sees their own computer, not the owner's.
			self.assertEqual(data(api_computer.get_computer(agent.name))["state"], "closed")
			with self.assertRaises(frappe.ValidationError):
				api_computer.take_control(agent.name)
		self.assertEqual(next(iter(self.pool.leases.values()))["control"], "agent")

	def test_get_computer_is_off_while_the_switch_is_off(self):
		agent = self.agent()
		self.switch(False)
		with _as(OWNER):
			out = data(api_computer.get_computer(agent.name))
		self.assertEqual((out["state"], out["available"], out["enabled"]), ("off", False, True))
		self.assertEqual(self.pool.calls, [])


class TestComputerRows(ComputerCase):
	def test_session_and_log_rows_are_the_persons_only(self):
		from jarvis.jarvis.doctype.jarvis_computer_action import jarvis_computer_action
		from jarvis.jarvis.doctype.jarvis_computer_session import jarvis_computer_session

		agent = self.agent()
		self.ok(self.call("computer_open", self.thread(agent)))
		session = self.live_rows(agent)[0]
		action = frappe.get_all(ACTION, filters={"person": OWNER}, pluck="name")[0]
		hooks = {SESSION: jarvis_computer_session, ACTION: jarvis_computer_action}
		for doctype, name in ((SESSION, session), (ACTION, action)):
			with self.subTest(doctype=doctype):
				# Like Jarvis Agent Memory: the role is System Manager only, and the row
				# hook lets only the person (and Administrator) through, System Manager not.
				doc = frappe.db.get_value(doctype, name, "*", as_dict=True)
				self.assertTrue(hooks[doctype].has_permission(doc, "read", OWNER))
				for user in (OTHER, ADMIN):
					self.assertFalse(hooks[doctype].has_permission(doc, "read", user))
					self.assertFalse(frappe.has_permission(doctype, "read", doc=name, user=user))
				with _as(ADMIN):
					self.assertEqual(frappe.get_list(doctype, pluck="name"), [])
				self.assertIn(OWNER, hooks[doctype].get_permission_query_conditions(OWNER))

	def test_the_chat_receipt_keeps_no_page_text_or_picture(self):
		_args, stored = computer.receipt(
			"computer_look",
			{"url": "https://example.com/private?q=1"},
			{"ok": True, "data": {"url": "https://example.com/x", "title": "T", "text": "page words"}},
		)
		self.assertNotIn("page words", str(stored))
		args, stored = computer.receipt(
			"computer_act",
			{"action": "type", "ref": "e1", "text": "typed secret"},
			{"ok": True, "data": {"ok": True}},
		)
		self.assertNotIn("typed secret", str(args))
		_args, stored = computer.receipt(
			"computer_screenshot",
			{},
			{"ok": True, "data": {"kind": "file_pages", "pages": [{"data_b64": "QUJD"}]}},
		)
		self.assertNotIn("QUJD", str(stored))
		self.assertTrue(stored["data"]["picture"])


class TestComputerPersona(ComputerCase):
	def entry(self, agent):
		with patch.object(user_agent_sync.card, "models_offered", return_value=[]):
			return next(e for e in user_agent_sync.build_payload() if e["id"] == agent.agent_id)

	def test_the_computer_line_says_using_it_is_part_of_the_job(self):
		"""Live test 2026-11-30: an agent whose job text says "only from ERP data" refused to open
		its computer. Switching the computer on must make using it part of what the agent is for."""
		from jarvis.chat import user_agent_sync

		self.assertIn("part of what you are set up to do", user_agent_sync._COMPUTER)
		self.assertIn("allowed sites", user_agent_sync._COMPUTER)

	def test_the_computer_line_says_when_to_use_the_command_line_and_the_browser(self):
		"""Owner reference 2026-11-30: the agent uses the command line for code, data and files, the
		browser for sites with no connected app (a connected app first), and stops for a login, a
		code or a payment."""
		from jarvis.chat import user_agent_sync

		line = user_agent_sync._COMPUTER
		for words in ("command line", "connected app", "a login, a code or a payment", "plain words"):
			self.assertIn(words, line)
		self.assertNotIn("password you", line)

	def test_the_computer_line_only_with_the_switch(self):
		agent = self.agent()
		plain = self.agent(computer=0, agent_name="No computer")
		line = user_agent_sync._COMPUTER
		on = self.entry(agent)
		self.assertIn(line, on["body"])
		self.assertNotIn(user_agent_sync._NO_SHELL, on["body"])
		self.assertTrue({f"jarvis__{t}" for t in user_agents.COMPUTER_TOOLS} <= set(on["tools_allow"]))
		self.assertNotIn(line, self.entry(plain)["body"])
		self.assertIn(user_agent_sync._NO_SHELL, self.entry(plain)["body"])
		self.switch(False)
		self.assertNotIn(line, self.entry(agent)["body"])
		for word in ("computer_", chr(0x2014), chr(0x2013)):
			self.assertNotIn(word, line)

	def test_the_computer_line_says_to_keep_it_open_until_the_person_is_done(self):
		line = user_agent_sync._COMPUTER
		for phrase in ("Keep the computer open while the conversation continues", "done", "10 idle minutes"):
			self.assertIn(phrase, line)
		self.assertIn(line, self.entry(self.agent())["body"])

	def test_flipping_the_site_switch_queues_a_push(self):
		agent = self.agent()
		frappe.db.set_value(DOCTYPE, agent.name, "sync_status", "Synced")
		self.sync.reset_mock()
		user_agent_sync.on_computer_switch_changed()
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "sync_status"), "Pending")
		self.sync.assert_called()


class TestComputerAccountChanges(ComputerCase):
	GONE_USER = "uac-gone@example.com"

	def open_for(self, user):
		agent = self.agent()
		self.share(agent, user)
		self.ok(self.call("computer_open", self.thread(agent, user)))
		return agent, next(iter(self.pool.leases))

	def test_deleting_the_person_destroys_their_computer_first(self):
		from jarvis.agents import lifecycle

		_ensure_user(self.GONE_USER, ["Jarvis User"])
		agent, lease = self.open_for(self.GONE_USER)
		# The User on_trash hook as a delete runs it (test_agents_review_fixes does the same:
		# a full User delete deadlocks on Frappe's own Contact clean-up in a test).
		lifecycle.on_user_trash(frappe._dict(name=self.GONE_USER))
		self.assertIn(lease, self.deletes())
		self.assertEqual(self.pool.leases, {})
		self.assertFalse(frappe.db.exists(SESSION, {"person": self.GONE_USER}))
		self.assertFalse(frappe.db.exists(ACTION, {"person": self.GONE_USER}))

	def test_a_user_created_again_with_the_same_id_gets_another_pool_key(self):
		_ensure_user(self.GONE_USER, ["Jarvis User"])
		first = computer.person_key(self.GONE_USER)
		self.assertEqual(computer.person_key(self.GONE_USER), first)
		# A User created again with the same id is a new row with a new creation time.
		created = frappe.db.get_value("User", self.GONE_USER, "creation")
		later = frappe.utils.add_to_date(created, seconds=1)
		frappe.db.set_value("User", self.GONE_USER, "creation", later, update_modified=False)
		self.assertNotEqual(computer.person_key(self.GONE_USER), first)

	def test_a_disabled_person_loses_the_computer_at_once(self):
		agent, lease = self.open_for(OTHER)
		key = self.thread(agent, OTHER)
		try:
			frappe.db.set_value("User", OTHER, "enabled", 0)
			# The User save hook (Desk, REST) runs the release; called as the save calls it.
			computer.on_user_update(frappe._dict(name=OTHER))
			self.assertIn(lease, self.deletes())
			self.assertEqual(self.live_rows(agent, OTHER), [])
			before = len(self.pool.calls)
			self.refused(self.call("computer_open", key))
			self.assertEqual(len(self.pool.calls), before)
		finally:
			frappe.db.set_value("User", OTHER, "enabled", 1)

	def test_unshare_agent_off_and_site_switch_off_close_the_computers(self):
		agent, lease = self.open_for(OTHER)
		self.share(agent)  # unshared: the person's computer goes
		self.assertIn(lease, self.deletes())
		self.assertEqual(self.live_rows(agent, OTHER), [])
		self.ok(self.call("computer_open", self.thread(agent, OWNER)))
		mine = next(iter(self.pool.leases))
		with _as(OWNER):
			api_agents.update_agent(agent.name, enabled=0)
		self.assertIn(mine, self.deletes())
		with _as(OWNER):
			api_agents.update_agent(agent.name, enabled=1)
		self.ok(self.call("computer_open", self.thread(agent, OWNER)))
		again = next(iter(self.pool.leases))
		self.switch(False)
		user_agent_sync.on_computer_switch_changed()
		self.assertIn(again, self.deletes())
		self.assertFalse(frappe.db.exists(SESSION, {"state": "ready"}))


class TestComputerSites(ComputerCase):
	def browse(self, key, url):
		return self.call("computer_browse", key, url=url)

	def browser_calls(self):
		return [c for c in self.pool.calls if c[1].endswith("/browser")]

	def test_an_empty_list_opens_no_site(self):
		key = self.thread(self.agent(computer_sites=""))
		self.ok(self.call("computer_open", key))
		for url in ("https://example.com/", "https://www.wikipedia.org/"):
			with self.subTest(url=url):
				self.refused(self.browse(key, url), computer.SITE_NOT_LISTED)
		self.assertEqual(self.browser_calls(), [])
		self.assertEqual(self.pool.calls[0][2]["allow"], [])

	def test_listed_hosts_and_the_subdomain_rule(self):
		key = self.thread(self.agent(computer_sites="https://Example.com/path\n*.wikipedia.org"))
		self.ok(self.call("computer_open", key))
		self.assertEqual(self.pool.calls[0][2]["allow"], ["example.com", "*.wikipedia.org"])
		for url in ("https://example.com/a", "https://en.wikipedia.org/wiki/X", "https://a.b.wikipedia.org/"):
			with self.subTest(url=url):
				self.ok(self.browse(key, url))
		for url in ("https://www.example.com/", "https://wikipedia.org/", "https://evilwikipedia.org/"):
			with self.subTest(url=url):
				self.refused(self.browse(key, url), computer.SITE_NOT_LISTED)
		self.assertEqual(len(self.browser_calls()), 3)

	def test_an_argument_cannot_widen_the_list(self):
		key = self.thread(self.agent(computer_sites="example.com"))
		self.ok(self.call("computer_open", key, allow=["evil.test"], sites=["evil.test"]))
		self.assertEqual(self.pool.calls[0][2]["allow"], ["example.com"])
		self.refused(
			self.call("computer_browse", key, url="https://evil.test/", sites=["evil.test"], allow=["*"]),
			computer.SITE_NOT_LISTED,
		)
		self.assertEqual(self.browser_calls(), [])

	def test_the_owner_edits_the_list_and_bad_lines_are_refused(self):
		agent = self.agent(computer_sites="")
		with _as(OWNER):
			dto = data(api_agents.update_agent(agent.name, computer_sites=["example.com", "*.gov.in"]))
			self.assertEqual(dto["computer_sites"], ["example.com", "*.gov.in"])
			for bad in (
				"10.0.0.1",
				"intranet.local",
				"*",
				"a*.example.com",
				"\n".join(f"s{n}.example.com" for n in range(51)),
			):
				with self.subTest(bad=bad[:20]), self.assertRaises(frappe.ValidationError):
					api_agents.update_agent(agent.name, computer_sites=bad)

	def test_changing_the_list_closes_the_open_computer(self):
		agent = self.agent()
		self.ok(self.call("computer_open", self.thread(agent)))
		lease = next(iter(self.pool.leases))
		with _as(OWNER):
			api_agents.update_agent(agent.name, computer_sites="example.com")
		self.assertIn(lease, self.deletes())
		self.assertEqual(self.live_rows(agent), [])


class TestComputerAddresses(ComputerCase):
	"""The address the pool gets is rebuilt from the parsed parts, so the host Python checked
	is the host the browser goes to."""

	def setUp(self):
		super().setUp()
		self.key = self.thread(self.agent(computer_sites="example.com\n*.example.com"))
		self.ok(self.call("computer_open", self.key))

	def sent(self):
		return [c[2]["url"] for c in self.pool.calls if c[1].endswith("/browser")]

	def test_hosts_read_two_ways_are_refused(self):
		for url in (
			"https://example.com\\@evil.com/",
			"https://example.com%5c@evil.com",
			"https://example.com%5C@evil.com",
			"https://evil.com#@example.com",
			"https://example.com@evil.com",
			"https://a@b@example.com/",
			"https://exam\tple.com/",
			"https://example.com/a\nb",
			"https://example.com/a b",
			"https://example.com:8080/",
			"https://example.com:99999/",
			"http://2130706433/",
			"http://0x7f.1/",
			"http://[::1]/",
			"https://exa_mple.com/",
			"https://example/",
			"https://example.com/" + "a" * 2000,
		):
			with self.subTest(url=url[:60]):
				self.refused(self.call("computer_browse", self.key, url=url))
		self.assertEqual(self.sent(), [])

	def test_the_rebuilt_address_is_what_the_pool_gets(self):
		for url, rebuilt in (
			("http://EXAMPLE.com./x", "http://example.com/x"),
			("https://example.com:443/a?q=1#frag", "https://example.com:443/a?q=1"),
			("https://www.example.com", "https://www.example.com/"),
			("https://bücher.example.com/p", "https://xn--bcher-kva.example.com/p"),
			("https://xn--bcher-kva.example.com/p", "https://xn--bcher-kva.example.com/p"),
		):
			with self.subTest(url=url):
				self.ok(self.call("computer_browse", self.key, url=url))
				self.assertEqual(self.sent()[-1], rebuilt)


class TestComputerLeavesNoTrace(ComputerCase):
	def test_the_chat_keeps_no_page_text_typed_text_output_or_picture(self):
		agent = self.agent()
		with _as(OWNER):
			conv = user_agents.open_conversation(frappe.db.get_value(DOCTYPE, agent.name, "*", as_dict=True))
		key = frappe.db.get_value("Jarvis Conversation", conv, "session_key")
		for tool, args in (
			("computer_open", {}),
			("computer_look", {}),
			("computer_act", {"action": "type", "ref": "e1", "text": "typed secret words"}),
			("computer_shell", {"command": "echo hi"}),
			("computer_screenshot", {}),
		):
			self.ok(self.call(tool, key, persist=True, **args))
		rows = frappe.get_all(
			"Jarvis Chat Message", filters={"conversation": conv}, fields=["tool_args", "tool_result"]
		)
		self.assertGreaterEqual(len(rows), 5)
		stored = str(rows)
		png = base64.b64encode(b"\x89PNG fake").decode()
		for secret in ("[e1] Sign in", "typed secret words", "hello", png):
			self.assertNotIn(secret, stored)

	def test_clean_ups_never_block_a_save_or_delete(self):
		from jarvis.agents import lifecycle

		agent = self.agent()
		self.ok(self.call("computer_open", self.thread(agent)))
		with patch("jarvis.agents.computer._close_and_release", side_effect=RuntimeError("db gone")):
			computer.on_user_update(frappe._dict(name=OWNER))
			lifecycle.on_user_trash(frappe._dict(name="uac-nobody@example.com"))
			with _as(OWNER):
				api_agents.update_agent(agent.name, enabled=0)
			self.switch(False)
			user_agent_sync.on_computer_switch_changed()
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "enabled"), 0)


class TestComputerPoolFacts(ComputerCase):
	"""What the running pool answers (coordinator, 2026-11-30)."""

	def setUp(self):
		super().setUp()
		self.agent_row = self.agent()
		self.key = self.thread(self.agent_row)

	def test_page_answers_that_are_not_successes(self):
		self.ok(self.call("computer_open", self.key))
		self.pool.page = {"ok": False, "error": "net::ERR_NAME_NOT_RESOLVED", "url": "", "title": ""}
		out = self.ok(self.call("computer_browse", self.key, url="https://example.com/"))
		self.assertEqual((out["message"], out["error"]), (computer.PAGE_FAILED, "net::ERR_NAME_NOT_RESOLVED"))
		self.pool.page = {
			"ok": True,
			"url": "https://example.com/",
			"title": "",
			"text": "Blocked by the workspace browser policy: x",
		}
		self.assertEqual(self.ok(self.call("computer_look", self.key))["message"], computer.SITE_NOT_LISTED)
		self.pool.page = None
		out = self.ok(self.call("computer_act", self.key, action="click", ref="missing"))
		self.assertEqual(out["message"], computer.REF_GONE)

	def test_bodies_are_strict_and_the_shell_is_held_to_120_seconds(self):
		self.ok(self.call("computer_open", self.key))
		out = self.ok(self.call("computer_shell", self.key, command="sleep 1", timeout_s=500))
		self.assertEqual(out["exit_code"], 0)
		shell = [c for c in self.pool.calls if c[1].endswith("/shell")][-1]
		self.assertEqual(shell[2]["timeout_s"], 120)
		self.assertIn("entries", self.ok(self.call("computer_file", self.key, op="list", path="")))
		self.ok(self.call("computer_browse", self.key, url="https://example.com/"))
		self.ok(self.call("computer_act", self.key, action="press", key="Enter"))
		with _as(OWNER):
			api_computer.take_control(self.agent_row.name)
			api_computer.hand_back(self.agent_row.name)
		# Not one call was refused as an unknown field.
		self.assertNotIn("invalid_request", str([c for c in self.pool.calls]))

	def test_save_waits_while_the_person_holds_control(self):
		self.ok(self.call("computer_open", self.key))
		self.ok(self.call("computer_file", self.key, op="write", path="a.txt", content="x"))
		with _as(OWNER):
			api_computer.take_control(self.agent_row.name)
		out = self.ok(self.call("computer_save", self.key, path="a.txt"))
		self.assertEqual(out["message"], computer.PERSON_IN_CONTROL)
		with _as(OWNER):
			api_computer.hand_back(self.agent_row.name)
		self.assertTrue(self.ok(self.call("computer_save", self.key, path="a.txt"))["file"])

	def test_a_box_with_an_old_sites_list_is_replaced(self):
		self.pool.leases["leasestale0001"] = {"control": "agent", "files": {}, "key": None}
		self.pool.stale_lease = "leasestale0001"
		self.ok(self.call("computer_open", self.key))
		self.assertIn("leasestale0001", self.deletes())
		self.assertEqual(self.pool.kinds().count("acquire"), 2)
		rows = self.live_rows(self.agent_row)
		self.assertEqual(len(rows), 1)
		self.assertNotEqual(frappe.db.get_value(SESSION, rows[0], "lease"), "leasestale0001")


class TestComputerRowsAreServerState(ComputerCase):
	"""Nobody but the server writes a computer row: the lease, the holder and the state are
	what the next tool call acts on."""

	def row_of(self, person, agent, **values):
		doc = frappe.get_doc(
			{
				"doctype": SESSION,
				"agent": agent.name,
				"agent_id": agent.agent_id,
				"person": person,
				"lease": "leaseowned0001",
				"state": "ready",
				"control": "agent",
				"live_key": computer.live_key(agent.name, person),
				**values,
			}
		).insert(ignore_permissions=True)
		return doc.name

	def test_no_rest_door_writes_a_session_or_log_row(self):
		from frappe import client

		agent = self.agent()
		for person in (OWNER, ADMIN):
			name = self.row_of(person, agent)
			log = frappe.get_doc(
				{"doctype": ACTION, "agent": agent.name, "person": person, "action": "open"}
			).insert(ignore_permissions=True)
			doors = {
				"set_value": lambda n=name: client.set_value(SESSION, n, "lease", "leasestolen0001"),
				"save": lambda n=name: client.save(
					{**frappe.db.get_value(SESSION, n, "*", as_dict=True), "doctype": SESSION, "lease": "x"}
				),
				"delete": lambda n=name: client.delete(SESSION, n),
				"insert": lambda p=person: client.insert(
					{"doctype": SESSION, "agent": agent.name, "person": p, "lease": "leasestolen0002"}
				),
				"log set_value": lambda n=log.name: client.set_value(ACTION, n, "ok", 1),
				"log delete": lambda n=log.name: client.delete(ACTION, n),
			}
			for door, write in doors.items():
				with self.subTest(person=person, door=door), _as(person):
					with self.assertRaises((frappe.PermissionError, frappe.ValidationError)):
						write()
			self.assertEqual(frappe.db.get_value(SESSION, name, "lease"), "leaseowned0001")
			self.assertTrue(frappe.db.exists(SESSION, name))
			for ptype in ("write", "create", "delete", "share", "export", "import"):
				with self.subTest(person=person, ptype=ptype):
					self.assertFalse(frappe.has_permission(SESSION, ptype, doc=name, user=person))
			frappe.db.delete(SESSION, {"name": name})

	def test_a_row_is_used_only_for_the_sessions_own_agent_and_person(self):
		agent = self.agent()
		self.share(agent, OTHER)
		key = self.thread(agent, OWNER)
		# A row carrying the owner's key but naming another person is never the owner's computer.
		self.row_of(OTHER, agent, live_key=computer.live_key(agent.name, OWNER))
		self.pool.leases["leaseowned0001"] = {"control": "agent", "files": {}, "key": None}
		self.refused(self.call("computer_shell", key, command="id"), computer.NOT_OPEN)
		self.assertEqual(self.pool.calls, [])


class TestOpeningAsksOnce(ComputerCase):
	"""RC16: opening the computer needs one confirm from the chatting person."""

	def setUp(self):
		super().setUp()
		self.agent_row = self.agent(computer_sites="example.com\n*.example.com")
		self.key = self.thread(self.agent_row)

	def park(self, key=None, **args):
		r = self.call("computer_open", key or self.key, confirm=False, **args)
		self.assertTrue(_parked(r), r)
		return self.last_token

	def test_the_card_names_every_site_and_file_and_nothing_runs_before_confirm(self):
		with _as(OWNER):
			doc = frappe.get_doc(
				{"doctype": "File", "file_name": "brief.txt", "is_private": 1, "content": b"brief"}
			).insert(ignore_permissions=True)
		from jarvis.chat import confirm_card as cards

		with patch.object(cards, "build_card", wraps=cards.build_card) as built:
			self.park(files=[doc.name])
		self.assertEqual(self.pool.calls, [])
		card = next(c.args for c in built.call_args_list if c.args[0] == "computer_open")
		sealed = card[1]
		self.assertEqual(sealed["sites"], ["example.com", "*.example.com"])
		self.assertEqual(sealed["files"], [doc.name])
		self.assertEqual((sealed["agent"], sealed["conversation"] is not None), (self.agent_row.name, True))
		shown = computer.confirm_card(sealed)
		self.assertEqual(shown["headline"], "Open the computer?")
		self.assertEqual(
			shown["rows"][0], {"label": computer.CARD_SITES, "value": "example.com\n*.example.com"}
		)
		self.assertEqual(shown["rows"][1], {"label": computer.CARD_FILES, "value": "brief.txt"})
		self.assertEqual(shown["text"]["body"], computer.CARD_RISK)
		self.assertEqual(shown["digest"], sealed["seal"][:16])
		empty = computer.confirm_card({**sealed, "sites": [], "files": []})
		self.assertEqual([r["value"] for r in empty["rows"]], ["No sites", "None"])
		for word in ("computer_", chr(0x2014), chr(0x2013)):
			self.assertNotIn(word, str(shown))

	def test_confirm_opens_once_and_a_reuse_does_not_ask_again(self):
		token = self.park()
		self.assertEqual(self.pool.calls, [])
		opened = self.confirm(token, OWNER)
		self.assertEqual(self.ok(opened)["state"], "ready")
		self.assertEqual(self.pool.kinds().count("acquire"), 1)
		again = self.call("computer_open", self.key, confirm=False)
		self.assertFalse(_parked(again))
		self.assertTrue(self.ok(again)["reused"])
		self.assertEqual(self.pool.kinds().count("acquire"), 1)
		# New files need a new confirm.
		with _as(OWNER):
			doc = frappe.get_doc(
				{"doctype": "File", "file_name": "more.txt", "is_private": 1, "content": b"x"}
			).insert(ignore_permissions=True)
		self.assertTrue(_parked(self.call("computer_open", self.key, confirm=False, files=[doc.name])))

	def test_another_person_cannot_confirm(self):
		token = self.park()
		self.assertFalse(self.confirm(token, OTHER)["ok"])
		self.assertEqual(self.pool.calls, [])

	def test_a_changed_sites_list_between_park_and_confirm_asks_again(self):
		token = self.park()
		with _as(OWNER):
			api_agents.update_agent(self.agent_row.name, computer_sites="example.com")
		out = self.confirm(token, OWNER)
		self.assertFalse(out["ok"])
		self.assertIn(computer.SITES_CHANGED, str(out))
		self.assertEqual(self.pool.calls, [])

	def test_a_forged_seal_or_call_never_opens(self):
		_agent_run_ctx.clear_session_key()
		with _as(OWNER), self.assertRaises(PermissionDeniedError):
			computer.open_computer(
				[], agent=self.agent_row.name, conversation="x", sites=["example.com"], seal="0" * 64
			)
		self.assertEqual(self.pool.calls, [])

	def test_auto_mode_and_armed_runs_still_park(self):
		self.assertIn("computer_open", api._BRAKE)
		self.assertNotIn("computer_open", api._COVERED)
		# The person chose auto mode for this chat (and typed "confirm all"): still a card.
		conv = frappe.db.get_value("Jarvis Conversation", {"session_key": self.key}, "name")
		frappe.db.set_value(
			"Jarvis Conversation",
			conv,
			{"auto_mode": 1, "auto_mode_at": frappe.utils.now(), "request_autorun": 1},
			update_modified=False,
		)
		self.assertTrue(_parked(self.call("computer_open", self.key, confirm=False)))
		self.assertEqual(self.pool.calls, [])

	def test_a_scheduled_run_is_refused(self):
		key = self.thread(self.agent_row, agent_initiated=True)
		r = self.call("computer_open", key, confirm=False)
		self.assertFalse(r["ok"])
		self.assertFalse(_parked(r))
		self.assertEqual(self.pool.calls, [])

	def test_the_other_tools_need_an_open_computer(self):
		for tool, args in (
			("computer_browse", {"url": "https://example.com/"}),
			("computer_look", {}),
			("computer_shell", {"command": "id"}),
			("computer_file", {"op": "list", "path": ""}),
			("computer_save", {"path": "a.txt"}),
		):
			with self.subTest(tool=tool):
				self.refused(self.call(tool, self.key, **args), computer.NOT_OPEN)
		self.assertEqual(self.pool.calls, [])


class TestOpenFailuresReachThePerson(ComputerCase):
	"""D2: a confirmed open that the pool refuses is a failed card the person can read, the
	model is told plainly not to retry, and a second open right after asks no second card."""

	def setUp(self):
		super().setUp()
		self.agent_row = self.agent()
		self.key = self.thread(self.agent_row)

	def confirm_real(self, token):
		"""The Confirm click, through the real endpoint (no spy): its own answer."""
		with _as(OWNER):
			return confirm_tool(token)

	def busy_confirm(self):
		self.pool.status_for["acquire"] = 429
		r = self.call("computer_open", self.key, confirm=False)
		self.assertTrue(_parked(r), r)
		return self.confirm_real(self.last_token)

	def test_a_busy_computer_fails_the_card_with_the_plain_sentence(self):
		done = self.busy_confirm()
		self.assertEqual(done.get("outcome"), "failed", done)
		self.assertEqual(done["error"]["message"], computer.BUSY)
		self.assertEqual(self.live_rows(self.agent_row), [])
		self.assertEqual(frappe.get_all(ACTION, filters={"person": OWNER, "ok": 0}, pluck="action"), ["open"])

	def test_the_model_is_told_it_failed_and_not_to_retry(self):
		from jarvis.chat.actions_api import _confirm_receipt_text

		done = self.busy_confirm()
		text = _confirm_receipt_text({"tool": "computer_open", "args": {}}, done)
		self.assertIn("FAILED", text)
		self.assertIn(computer.BUSY, text)
		self.assertIn("Do not open it again now", text)
		self.assertNotIn("succeeded", text)

	def test_an_unreachable_pool_fails_the_card_the_same_way(self):
		self.pool.down = True
		self.assertTrue(_parked(self.call("computer_open", self.key, confirm=False)))
		done = self.confirm_real(self.last_token)
		self.assertEqual(done.get("outcome"), "failed", done)
		self.assertEqual(done["error"]["message"], computer.UNREACHABLE)

	def test_the_inline_answer_names_the_failure_and_the_instruction(self):
		self.pool.status_for["acquire"] = 429
		answer = self.ok(self.call("computer_open", self.key))
		self.assertFalse(answer["done"])
		self.assertEqual(answer["message"], computer.BUSY)
		self.assertIn("Do not open it again now", answer["instruction"])

	def test_a_second_open_after_a_busy_answer_parks_no_second_card(self):
		self.busy_confirm()
		calls = len(self.pool.calls)
		again = self.call("computer_open", self.key, confirm=False)
		self.assertFalse(_parked(again), again)
		self.refused(again)
		self.assertIn(computer.BUSY, again["error"]["message"])
		self.assertIn("Do not open it again now", again["error"]["message"])
		self.assertEqual(len(self.pool.calls), calls)
		# The pause is short: once it is over the person is asked again.
		computer.clear_open_refusal(self.agent_row.name, OWNER)
		del self.pool.status_for["acquire"]
		self.assertTrue(_parked(self.call("computer_open", self.key, confirm=False)))

	def test_a_good_open_ends_the_pause(self):
		self.busy_confirm()
		computer.clear_open_refusal(self.agent_row.name, OWNER)
		del self.pool.status_for["acquire"]
		self.assertEqual(self.ok(self.call("computer_open", self.key))["state"], "ready")
		self.assertIsNone(computer.open_refusal(self.agent_row.name, OWNER))

	def test_the_open_result_asks_to_keep_the_computer_open(self):
		note = self.ok(self.call("computer_open", self.key))["note"]
		self.assertIn("open", note.lower())
		self.assertIn("done", note.lower())


class TestSavedFileName(ComputerCase):
	"""D5: the person's file name stays; a clash with their own file gets a readable number."""

	def setUp(self):
		super().setUp()
		self.agent_row = self.agent()
		self.key = self.thread(self.agent_row)
		self.ok(self.call("computer_open", self.key))
		self.ok(self.call("computer_file", self.key, op="write", path="date.txt", content="Mon Nov 30\n"))

	def save(self, **kw):
		return self.ok(self.call("computer_save", self.key, path="date.txt", **kw))

	def stored(self, saved):
		return frappe.db.get_value("File", saved["file"], "file_name")

	def test_the_name_is_kept_when_nothing_of_theirs_has_it(self):
		saved = self.save()
		self.assertEqual(saved["file_name"], "date.txt")
		self.assertEqual(self.stored(saved), "date.txt")
		self.addCleanup(frappe.db.delete, "File", {"name": saved["file"]})

	def test_a_name_another_person_holds_is_still_kept(self):
		with _as(OTHER):
			other = frappe.get_doc(
				{"doctype": "File", "file_name": "date.txt", "is_private": 1, "content": b"theirs"}
			).insert(ignore_permissions=True)
		self.addCleanup(frappe.db.delete, "File", {"name": other.name})
		saved = self.save()
		self.assertEqual((saved["file_name"], self.stored(saved)), ("date.txt", "date.txt"))
		self.addCleanup(frappe.db.delete, "File", {"name": saved["file"]})

	def test_a_clash_with_their_own_file_reads_as_a_number(self):
		first = self.save()
		self.addCleanup(frappe.db.delete, "File", {"name": first["file"]})
		self.ok(self.call("computer_file", self.key, op="write", path="date.txt", content="later\n"))
		second = self.save()
		self.addCleanup(frappe.db.delete, "File", {"name": second["file"]})
		self.assertEqual(second["file_name"], "date (2).txt")
		self.assertEqual(self.stored(second), "date (2).txt")
		self.ok(self.call("computer_file", self.key, op="write", path="date.txt", content="third\n"))
		third = self.save()
		self.addCleanup(frappe.db.delete, "File", {"name": third["file"]})
		self.assertEqual(third["file_name"], "date (3).txt")
		for saved in (first, second, third):
			self.assertTrue(frappe.has_permission("File", "read", doc=saved["file"], user=OWNER))
			self.assertFalse(frappe.has_permission("File", "read", doc=saved["file"], user=OTHER))
