"""The agent's private computer (Amendments 17 of docs/agents-framework-contract.md).

A fake pool stands in for the computer host (its HTTP API is the slice contract of the
design, section 11, with the fleet's tickets and lease secrets, contract C2) and a fake
admin places every computer on it (contract C6). Every tool call goes through the real
``call_tool`` chain or the real ``_run_tool``, so identity comes from the session key
exactly as in production.
"""

from __future__ import annotations

import base64
import contextlib
import json
import re
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from urllib.parse import urlsplit

import frappe
import requests

from jarvis import api
from jarvis.agents import api_agents, api_computer, computer, computer_fleet, site_logins
from jarvis.chat import actions_api, agent_persona, user_agent_sync, user_agents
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
POOL_URL = "https://pool.test"
_ROUTE = re.compile(r"^/v1/computer/([^/]+)(?:/([a-z-]+))?$")


class FakeAdmin:
	"""Admin's placement API (contract C6), in memory: every computer goes to ``host_url``.
	The ticket names the person and the agent, as the signed ticket does for the host."""

	def __init__(self):
		self.places: list[tuple] = []  # (person, agent_id, kind, retry_of)
		self.closed: list[tuple] = []  # (placement, reason, seconds)
		self.refusal = None  # a forced answer, e.g. {"error": "busy"}
		self.host_url = POOL_URL
		self.close_fails = False
		self.sticky = None  # one placement for every answer (admin's sticky re-place)
		self.retry_refusal = None  # a forced answer to a call with retry_of (a chained retry: busy)
		self.place_error = None  # raised by place, as the real client does (a 429 is AdminRateLimitedError)
		self.close_error = None  # raised by close

	def place(self, person, agent_id, kind, retry_of=None):
		self.places.append((person, agent_id, kind, retry_of))
		if self.place_error:
			raise self.place_error
		if self.refusal:
			return dict(self.refusal)
		if retry_of and self.retry_refusal:
			return dict(self.retry_refusal)
		if retry_of and self.sticky:
			self.sticky = None  # a retry skips the refused host: another lease
		n = len(self.places)
		return {
			"placement": self.sticky or f"CL-{n:08d}",
			"host_url": self.host_url,
			"ticket": f"tkt|{person}|{agent_id}|{n}",
			"expires_at": 2000000000,
		}

	def close(self, placement, reason, seconds):
		if self.close_error:
			raise self.close_error
		if self.close_fails:
			raise ConnectionError("admin down")
		self.closed.append((placement, reason, seconds))


class FakePool:
	"""The pool's HTTP API (design section 11), in memory. ``calls`` records every call;
	``urls`` the full address of each. Acquire takes a ticket once; every other route takes
	the lease's own secret (a wrong one is 401 ``bad_lease``)."""

	def __init__(self):
		self.calls: list[tuple] = []
		self.urls: list[str] = []
		self.secrets: dict[str, str] = {}  # lease -> lease secret
		self.used_tickets: set[str] = set()
		self.leases: dict[str, dict] = {}
		self.by_key: dict[tuple, str] = {}
		self.status_for: dict[str, int] = {}  # route kind -> forced HTTP status
		self.down = False
		self.on_acquire = None
		self.stale_lease = None  # a box the pool still holds with an older sites list
		self.lost_answers = 0  # acquires that open the box, then their answer is lost (a read timeout)
		self.page = None  # a forced browser answer
		self.page_url = "https://example.com/"  # what the status call says the page is
		self.page_title = "Example"
		self.idle_s = 0  # what the status call says about the box's quiet time
		self.login_answer = None  # a forced answer to a sign-in
		self.login_answers = []  # forced answers for the next sign-ins, one each, then login_answer
		self.logins: list[dict] = []  # every sign-in body the pool got
		self.preview_png = b"\x89PNG\r\n\x1a\n" + b"x" * 64
		self.previews = 0
		self.preview_masked = False
		self.screen_masked = False
		self.agent_takes_control = 0  # times the agent grabs control back between the two calls
		self.view_token_error = {}  # mode -> (status, code)
		self.acquire_error = None  # (status, code)
		self.browser_state = "open"  # what the status call says about the browser window
		self.browser_error = None  # (status, code) for a click, type, press, login or upload
		self.reopened = False  # the next navigate or snapshot starts the browser again
		self.act_extra: dict = {}  # added to the answer of a click, type or press
		self.upload_answer = None  # a forced answer to an upload (status, body)
		self.uploads: list[dict] = []  # every upload body the pool got
		self.batch_answer = None  # a forced answer to a batch (steps)
		self.wait_answer = None  # a forced answer to a wait

	# The pool's strict bodies (design section 11): an unknown field is a 400.
	FIELDS = {
		"acquire": {"files", "allow"},
		"browser": {
			"action",
			"url",
			"ref",
			"text",
			"key",
			"host",
			"username_ref",
			"password_ref",
			"username",
			"password",
			"submit",
			"path",
			"x",
			"y",
			"option",
			"direction",
			"amount",
			"seconds",
			"index",
			"steps",
		},
		"shell": {"cmd", "timeout_s"},
		"file": {"op", "path", "b64"},
		"control": {"holder"},
		"view-token": {"mode", "origin"},
	}

	def secret_of(self, lease: str) -> str:
		return self.secrets.setdefault(lease, f"secret-{lease}-" + frappe.generate_hash(length=16))

	def authorized(self, path: str, headers) -> bool:
		bearer = (headers.get("Authorization") or "").removeprefix("Bearer ")
		if path == "/v1/computer/acquire":
			if not bearer.startswith("tkt|") or bearer in self.used_tickets:
				return False
			self.used_tickets.add(bearer)
			return True
		lease = _ROUTE.match(path).group(1)
		return lease in self.secrets and bearer == self.secrets[lease]

	def __call__(self, method, url, body, headers, timeout):
		path = urlsplit(url).path
		self.calls.append((method, path, body, headers, timeout))
		self.urls.append(url)
		if self.down:
			raise ConnectionRefusedError("refused")
		if not self.authorized(path, headers):
			if path == "/v1/computer/acquire":
				return 401, {"error": "bad_ticket", "detail": "replayed"}
			return 401, {"error": "bad_lease"}
		kind_of = "acquire" if path == "/v1/computer/acquire" else (_ROUTE.match(path).group(2) or "")
		if body is not None and set(body) - self.FIELDS.get(kind_of, set()):
			return 400, {"error": "invalid_request"}
		if kind_of == "shell" and body["timeout_s"] > 120:
			return 400, {"error": "invalid_request"}
		if path == "/v1/computer/acquire":
			if self.stale_lease:
				lease, self.stale_lease = self.stale_lease, None
				return 200, {
					"lease": lease,
					"lease_secret": self.secret_of(lease),
					"reused": True,
					"allow_ignored": True,
				}
			if self.acquire_error:
				return self.acquire_error[0], {"error": self.acquire_error[1]}
			if "acquire" in self.status_for:
				return self.status_for["acquire"], {"error": "busy"}
			_, person, agent_id, _ = headers["Authorization"].removeprefix("Bearer ").split("|")
			key = (person, agent_id)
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
			if self.lost_answers:
				self.lost_answers -= 1
				raise requests.exceptions.ReadTimeout("read timed out")
			return 200, {
				"lease": lease,
				"lease_secret": self.secret_of(lease),
				"reused": reused,
				# the pool's own format: UTC, one hour after the open
				"expires_at": (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
			}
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
				"idle_s": self.idle_s,
				# the real box: a closed browser has no page
				"url": "" if self.browser_state == "closed" else self.page_url,
				"title": "" if self.browser_state == "closed" else self.page_title,
				"browser": self.browser_state,
			}
		if method == "DELETE":
			del self.leases[lease]
			return 200, {"ok": True}
		if kind in ("browser", "shell", "file") and box["control"] == "person":
			return 423, {"error": "person_in_control"}
		if kind == "browser":
			action = body["action"]
			if self.browser_error and action in (
				"click",
				"type",
				"press",
				"login",
				"upload",
				"scroll",
				"close_tab",
			):
				return self.browser_error[0], {"error": self.browser_error[1]}
			if action == "wait" and self.wait_answer:
				return 200, self.wait_answer
			if action == "batch":
				return 200, self.batch_answer or {
					"ok": True,
					"ran": [{"action": st["action"], "target": "", "ok": True} for st in body["steps"]],
					"stopped": None,
					"left": 0,
					"url": "https://example.com/",
					"title": "Example",
					"text": "[e1] Sign in",
				}
			if action == "upload":
				self.uploads.append(dict(body))
				if self.upload_answer is not None:
					return self.upload_answer
				return 200, {
					"ok": True,
					"file": body["path"].rsplit("/", 1)[-1],
					"url": "https://example.com/",
					"title": "Example",
				}
			if self.reopened and action in ("navigate", "snapshot"):
				self.reopened = False
				return 200, {
					"url": "https://example.com/",
					"title": "Example",
					"text": "[e1] Sign in",
					"browser_reopened": True,
				}
			if action == "login":
				self.logins.append(dict(body))
				if self.login_answers:
					return self.login_answers.pop(0)
				if self.login_answer is not None:
					return self.login_answer
				if urlsplit(self.page_url).hostname != body["host"]:
					return 409, {"error": "host_mismatch"}
				if ("username_ref" in body) != ("username" in body):
					return 400, {"error": "invalid_request"}
				return 200, {
					"ok": True,
					"submitted": True,
					"still_on_login": False,
					"url": self.page_url,
					"title": "Signed in",
				}
			if self.page is not None and action in ("navigate", "snapshot"):
				return 200, self.page
			if body.get("ref") == "missing":
				return 400, {"error": "ref_not_found"}
			if action == "snapshot":
				return 200, {"url": "https://example.com/", "title": "Example", "text": "[e1] Sign in"}
			if action == "screenshot":
				if self.screen_masked:
					return 200, {"masked": True, "png_b64": ""}
				return 200, {"masked": False, "png_b64": base64.b64encode(b"\x89PNG fake").decode()}
			return 200, {
				"ok": True,
				"url": body.get("url") or "https://example.com/",
				"title": "Example",
				**self.act_extra,
			}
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
			mode = (body or {}).get("mode") or "control"
			if mode in self.view_token_error:
				status, code = self.view_token_error[mode]
				return status, {"error": code}
			if mode == "control" and self.agent_takes_control > 0:
				self.agent_takes_control -= 1
				box["control"] = "agent"
			if mode == "control" and box["control"] != "person":
				return 423, {"error": "agent_in_control"}
			return 200, {
				"view_token": "viewtok_" + "a" * 24,
				"expires_at": "2026-11-30 12:01:00",
				"mode": mode,
			}
		return 404, {"error": "unknown"}

	def fetch(self, url, headers, timeout, limit):
		"""``computer._fetch_bytes``: the picture route answers PNG bytes."""
		path = urlsplit(url).path
		self.calls.append(("GET", path, None, headers, timeout))
		self.urls.append(url)
		if self.down:
			raise ConnectionError("refused")
		if not self.authorized(path, headers):
			return 401, b'{"error": "bad_lease"}', False
		lease, kind = _ROUTE.match(path).groups()
		if kind in self.status_for:
			return self.status_for[kind], b"", False
		if lease not in self.leases:
			return 404, b"", False
		self.previews += 1
		return 200, (self.preview_png if len(self.preview_png) <= limit else None), self.preview_masked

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
		# Operator values live in site config, never on Jarvis Settings. Whether the site offers
		# the computer, and where each one runs, come from admin (faked here).
		self.conf = {
			"computer_logins_enabled": 1,
			# These classes test the computer itself; the kept work folder (Amendments 30) has
			# its own tests (test_agents_computer_keep), where it is on.
			"computer_keep": 0,
		}
		self._start(patch.dict(frappe.conf, self.conf))
		self.fleet_on = True
		self._start(patch("jarvis.agents.computer_fleet.enabled", side_effect=lambda: self.fleet_on))
		self._start(patch("jarvis.agents.computer_fleet.refresh"))  # the tick never asks admin here
		# This site is not a restored copy (a test that needs one says so).
		self._start(
			patch(
				"jarvis.chat.site_pin.status",
				return_value={"blocked": False, "paired_site": "", "current_site": "", "reason": ""},
			)
		)
		self.admin = FakeAdmin()
		self._start(patch("jarvis.admin_client.computer_place", side_effect=self.admin.place))
		self._start(patch("jarvis.admin_client.computer_closed", side_effect=self.admin.close))
		self.pool = FakePool()
		self._start(patch("jarvis.agents.computer._transport", self.pool))
		self._start(patch("jarvis.agents.computer._fetch_bytes", self.pool.fetch))
		self._start(patch("frappe.enqueue", side_effect=self._run_release_now))
		frappe.db.delete(SESSION)
		frappe.db.delete(ACTION)
		self.addCleanup(frappe.db.delete, SESSION)
		self.addCleanup(frappe.db.delete, ACTION)
		self.addCleanup(lambda: [site_logins.delete_for_person(u) for u in (OWNER, OTHER, ADMIN)])
		frappe.cache().delete_keys("jarvis_computer_preview:")

	@staticmethod
	def _run_release_now(method, **kwargs):
		"""The background release and the close report to admin, run at once so the fakes
		see them."""
		if method == "jarvis.agents.computer.release_lease":
			computer.release_lease(
				**{k: kwargs[k] for k in ("lease", "session", "host_url", "placement") if k in kwargs}
			)
		elif method == "jarvis.agents.computer_fleet.report_closed_job":
			computer_fleet.report_closed_job(kwargs["session"])

	def deletes(self) -> list[str]:
		return [p.rsplit("/", 1)[-1] for m, p, *_ in self.pool.calls if m == "DELETE"]

	def switch(self, on: bool):
		"""Admin's switch for this site (``computer.enabled`` of ``get_connection``)."""
		self.fleet_on = on

	def agent(self, level=READ, owner=OWNER, **values):
		# The computer opens without a card for its owner (Amendments 21, F); these tests are about
		# the card, so their agents ask first. ``TestComputerOpensDirectly`` has the other half.
		values.setdefault("computer_ask_first", 1)
		values.setdefault("computer", 1)
		values.setdefault("computer_sites", "example.com\n*.example.com")
		values.setdefault("computer_sites_mode", "list")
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
		# Admin places each computer for the session's person and agent; the host's body names
		# neither (the ticket does), and no email leaves the site.
		self.assertEqual(
			[(p[0], p[1]) for p in self.admin.places],
			[(computer.person_key(OWNER), agent.agent_id), (computer.person_key(OTHER), agent.agent_id)],
		)
		self.assertTrue(all(re.fullmatch(r"[0-9a-f]{64}", p[0]) for p in self.admin.places))
		acquires = [c[2] for c in self.pool.calls if c[1] == "/v1/computer/acquire"]
		self.assertEqual([set(a) for a in acquires], [{"files", "allow"}] * 2)
		self.assertNotIn(OWNER, str(self.admin.places) + str(acquires))
		self.assertEqual(len(self.live_rows(agent, OWNER)), 1)
		self.assertEqual(len(self.live_rows(agent, OTHER)), 1)
		self.assertEqual(self.live_rows(other_agent), [])
		# Two people of one shared agent get two computers.
		self.assertEqual(len(self.pool.leases), 2)

	def test_the_ticket_and_the_lease_secret_are_sent_and_never_logged(self):
		agent = self.agent()
		key = self.thread(agent)
		self.ok(self.call("computer_open", key))
		lease = next(iter(self.pool.leases))
		self.pool.down = True
		with patch("jarvis.agents.computer.frappe.logger") as logger:
			self.ok(self.call("computer_look", key))
		logged = str(logger.mock_calls)
		self.assertIn("unreachable", logged)
		self.assertEqual(
			self.pool.calls[0][3]["Authorization"], "Bearer tkt|" + "|".join(self.admin.places[0][:2]) + "|1"
		)
		self.assertEqual(self.pool.calls[-1][3]["Authorization"], f"Bearer {self.pool.secret_of(lease)}")
		self.assertNotIn(self.pool.secret_of(lease), logged)
		self.assertNotIn("tkt|", logged)
		self.assertNotIn(lease, logged)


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

	def test_admin_saying_disabled_at_one_open_fails_that_open_only(self):
		# Breaks if one refused open (admin also says "disabled" while the tenant rolls) moves
		# the site's switch, which closes every open computer. A spy, not a stub: a call to
		# _store would also change the cached switch.
		agent = self.agent()
		self.admin.refusal = {"error": "disabled", "retry_after_s": None}
		with patch.object(computer_fleet, "_store", wraps=computer_fleet._store) as store:
			out = self.ok(self.call("computer_open", self.thread(agent), confirm=True))
		self.assertEqual(out["message"], "The computer is not available right now. Try again soon.")
		store.assert_not_called()
		self.assertEqual(self.pool.calls, [])
		self.assertEqual(self.live_rows(agent), [])
		self.assertFalse(frappe.get_meta(SETTINGS).has_field("computer_pool_token"))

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
		self.assertEqual(self.ok(self.call("computer_open", key))["message"], computer_fleet.ALL_BUSY)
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
		# opened long enough ago to have gone idle (a computer gone minutes after its open says it
		# stopped instead: test_agents_computer_keep, TestReopenWhileTheCopyIsLate)
		frappe.db.set_value(
			SESSION, {"agent": agent.name, "state": "ready"}, "started_at", "2026-01-01 00:00:00"
		)
		gone = self.ok(self.call("computer_browse", key, url="https://example.com"))
		self.assertEqual((gone["message"], gone["closed"]), (computer.GONE, True))
		self.assertEqual(self.live_rows(agent), [])
		failed = frappe.get_all(ACTION, filters={"person": OWNER, "ok": 0}, pluck="action")
		# a refusal because the person is in control never reached the page: no row
		self.assertEqual(sorted(failed), ["browse", "look", "open"])
		for sentence in (
			computer.BUSY,
			computer.PERSON_IN_CONTROL,
			computer.GONE,
			computer.UNREACHABLE,
			computer_fleet.ALL_BUSY,
			computer_fleet.TENANT_LIMIT,
		):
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
					# admin is sticky: both requests got the same placement and host
					"host_url": POOL_URL,
					"placement": "CL-00000001",
					"kind": "live",
					"lease_secret": self.pool.secret_of(lease),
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
		with _as(OWNER):
			view = data(api_computer.get_computer(agent.name))
			taken = data(api_computer.take_control(agent.name))
		self.assertEqual(
			(view["state"], view["control"], view["available"], view["enabled"]),
			("ready", "agent", True, True),
		)
		self.assertEqual(taken["view_url"], POOL_URL + "/view/viewtok_" + "a" * 24 + "/")
		self.assertEqual(taken["control"], "person")
		before = len(self.pool.calls)
		# While the person holds it, the agent waits: the pool is asked and refuses (423).
		self.assertEqual(
			self.ok(self.call("computer_shell", key, command="id"))["message"], computer.PERSON_IN_CONTROL
		)
		self.assertEqual(self.pool.kinds()[before:], ["shell"])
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
		listed = agent_persona.computer_line(frappe._dict(computer_sites_mode="list"))
		self.assertIn("Use it to run code", listed)
		self.assertIn("Only allowed sites open", listed)

	def test_the_computer_line_names_bing_as_the_default_search(self):
		"""M-057: Google robot-checks this server, so the first search site is Bing, with Google as
		the way out when Bing fails."""
		line = agent_persona.computer_line(frappe._dict(computer_sites_mode="list"))
		self.assertIn("open https://www.bing.com/search?q=", line)
		self.assertNotIn("open https://www.google.com", line)

	def test_the_computer_line_says_when_to_use_the_command_line_and_the_browser(self):
		"""Owner reference 2026-11-30: the agent uses the command line for code, data and files, the
		browser for sites with no connected app (a connected app first), and stops for a login or a
		code; a payment goes through the pay action (owner 2026-12-16)."""
		line = agent_persona.computer_line(frappe._dict(computer_sites_mode="list"))
		for words in (
			"run code, work on data",
			"connected app",
			"login action",
			"one-time codes need the person",
			"pay action",
		):
			self.assertIn(words, line)
		self.assertNotIn("password you", line)

	def test_the_computer_line_only_with_the_switch(self):
		agent = self.agent()
		plain = self.agent(computer=0, agent_name="No computer")
		line = agent_persona.computer_line(frappe._dict(computer_sites_mode="list"))
		on = self.entry(agent)
		self.assertIn(line, on["body"])
		self.assertNotIn(agent_persona.NO_SHELL, on["body"])
		self.assertTrue({f"jarvis__{t}" for t in user_agents.COMPUTER_TOOLS} <= set(on["tools_allow"]))
		self.assertNotIn(line, self.entry(plain)["body"])
		self.assertIn(agent_persona.NO_SHELL, self.entry(plain)["body"])
		self.switch(False)
		self.assertNotIn(line, self.entry(agent)["body"])
		for word in ("computer_", chr(0x2014), chr(0x2013)):
			self.assertNotIn(word, line)

	def test_the_computer_line_says_to_keep_it_open_until_the_person_is_done(self):
		line = agent_persona.computer_line(frappe._dict(computer_sites_mode="list"))
		for phrase in ("Keep it open", "done"):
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
		# the first placement is given back before the second one is asked for
		self.assertEqual(self.admin.closed, [("CL-00000001", "replaced", 0)])
		self.assertEqual([p[3] for p in self.admin.places], [None, None])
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
		# RC26b (Amendments 21): a file copy is its own question, files first, then the sites.
		self.assertEqual(shown["headline"], "Copy these files to the computer?")
		self.assertEqual(shown["rows"][0], {"label": computer.CARD_FILES, "value": "brief.txt"})
		self.assertEqual(
			shown["rows"][1], {"label": computer.CARD_SITES, "value": "example.com\n*.example.com"}
		)
		self.assertEqual(shown["text"]["body"], computer.CARD_RISK)
		self.assertEqual(shown["digest"], sealed["seal"][:16])
		empty = computer.confirm_card({**sealed, "sites": [], "files": []})
		self.assertEqual(empty["headline"], "Open the computer?")
		self.assertEqual([r["value"] for r in empty["rows"]], ["No websites", "None"])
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
		self.assertEqual(done["error"]["message"], computer_fleet.ALL_BUSY)
		self.assertEqual(self.live_rows(self.agent_row), [])
		self.assertEqual(frappe.get_all(ACTION, filters={"person": OWNER, "ok": 0}, pluck="action"), ["open"])

	def test_the_model_is_told_it_failed_and_not_to_retry(self):
		from jarvis.chat.actions_api import _confirm_receipt_text

		done = self.busy_confirm()
		text = _confirm_receipt_text({"tool": "computer_open", "args": {}}, done)
		self.assertIn("FAILED", text)
		self.assertIn(computer_fleet.ALL_BUSY, text)
		self.assertIn("Do not open it again now", text)
		self.assertNotIn("succeeded", text)

	def test_an_unreachable_admin_fails_the_card_the_same_way(self):
		self.assertTrue(_parked(self.call("computer_open", self.key, confirm=False)))
		with patch("jarvis.admin_client.computer_place", side_effect=ConnectionError("admin down")):
			done = self.confirm_real(self.last_token)
		self.assertEqual(done.get("outcome"), "failed", done)
		self.assertEqual(done["error"]["message"], computer.UNREACHABLE)

	def test_the_inline_answer_names_the_failure_and_the_instruction(self):
		self.pool.status_for["acquire"] = 429
		answer = self.ok(self.call("computer_open", self.key))
		self.assertFalse(answer["done"])
		self.assertEqual(answer["message"], computer_fleet.ALL_BUSY)
		self.assertIn("Do not open it again now", answer["instruction"])

	def test_a_second_open_after_a_busy_answer_parks_no_second_card(self):
		self.busy_confirm()
		calls = len(self.pool.calls)
		again = self.call("computer_open", self.key, confirm=False)
		self.assertFalse(_parked(again), again)
		self.refused(again)
		self.assertIn(computer_fleet.ALL_BUSY, again["error"]["message"])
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


# --------------------------------------------------------------------------- #
# Round 2 (design section 14): watch, preview, sites mode, computer by default,
# saved logins (RC19 to RC23)
# --------------------------------------------------------------------------- #
CANARY = "Canary-Pw-7f3e91!x"
LOGIN = "Jarvis Site Login"


class TestWatchAndPreview(ComputerCase):
	def test_watch_any_time_and_who_is_in_control_does_not_change(self):
		agent = self.agent()
		self.ok(self.call("computer_open", self.thread(agent)))
		with _as(OWNER):
			view = data(api_computer.get_computer(agent.name))
			watched = data(api_computer.watch(agent.name))
		self.assertTrue(view["can_watch"])
		self.assertEqual(watched["view_url"], POOL_URL + "/view/viewtok_" + "a" * 24 + "/")
		self.assertEqual(watched["control"], "agent")
		self.assertEqual(next(iter(self.pool.leases.values()))["control"], "agent")
		tokens = [c[2] for c in self.pool.calls if c[1].endswith("/view-token")]
		self.assertEqual([t["mode"] for t in tokens], ["watch"])
		self.assertTrue(tokens[0]["origin"])  # the one site that may show the screen
		with _as(OWNER):
			api_computer.take_control(agent.name)
			self.assertEqual(data(api_computer.watch(agent.name))["control"], "person")
		tokens = [c[2] for c in self.pool.calls if c[1].endswith("/view-token")]
		self.assertEqual([t["mode"] for t in tokens], ["watch", "control", "watch"])
		kinds = frappe.get_all(ACTION, filters={"person": OWNER}, pluck="action")
		self.assertIn("watch", kinds)

	def test_the_preview_is_a_png_cached_for_two_seconds_and_capped(self):
		agent = self.agent()
		self.ok(self.call("computer_open", self.thread(agent)))
		with _as(OWNER):
			first = data(api_computer.get_preview(agent.name))
			second = data(api_computer.get_preview(agent.name))
		self.assertTrue(first["image"].startswith("data:image/png;base64,"))
		self.assertEqual(base64.b64decode(first["image"].split(",", 1)[1]), self.pool.preview_png)
		self.assertTrue(first["at"])
		self.assertEqual(second, first)
		self.assertEqual(self.pool.previews, 1)
		frappe.cache().delete_keys("jarvis_computer_preview:")
		self.pool.preview_png = b"\x89PNG\r\n\x1a\n" + b"x" * (computer.MAX_PREVIEW_BYTES + 1)
		with _as(OWNER), self.assertRaises(frappe.ValidationError) as caught:
			api_computer.get_preview(agent.name)
		self.assertIn(computer.PREVIEW_TOO_BIG, str(caught.exception))
		self.pool.preview_png = b"<html>not a picture</html>"
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			api_computer.get_preview(agent.name)

	def test_closed_or_not_theirs_is_refused_without_a_pool_call(self):
		agent = self.agent()
		with _as(OWNER):
			self.assertFalse(data(api_computer.get_computer(agent.name))["can_watch"])
			with self.assertRaises(frappe.ValidationError) as caught:
				api_computer.watch(agent.name)
			self.assertIn(computer.NOT_OPEN_FOR_YOU, str(caught.exception))
			# a picture request that is late is harmless: a normal answer, no error status
			self.assertEqual(
				api_computer.get_preview(agent.name)["data"], {"image": None, "at": None, "closed": True}
			)
		self.ok(self.call("computer_open", self.thread(agent)))
		before = len(self.pool.calls)
		for fn in (api_computer.watch, api_computer.get_preview):
			with self.subTest(stranger=fn.__name__), _as(OTHER), self.assertRaises(frappe.PermissionError):
				fn(agent.name)
		self.share(agent, OTHER)
		with _as(OTHER):
			self.assertFalse(data(api_computer.get_computer(agent.name))["can_watch"])
			with self.assertRaises(frappe.ValidationError):
				api_computer.watch(agent.name)
			self.assertTrue(api_computer.get_preview(agent.name)["data"]["closed"])
		self.assertEqual(self.pool.calls[before:], [])
		self.assertEqual(self.pool.previews, 0)
		self.switch(False)
		with _as(OWNER):
			self.assertFalse(data(api_computer.get_computer(agent.name))["can_watch"])


class TestSitesMode(ComputerCase):
	def test_any_mode_opens_public_sites_and_keeps_every_other_refusal(self):
		key = self.thread(self.agent(computer_sites="", computer_sites_mode="any"))
		self.ok(self.call("computer_open", key))
		self.assertEqual(self.pool.calls[0][2]["allow"], ["*"])
		for url in ("https://www.wikipedia.org/", "https://news.example.org/a"):
			with self.subTest(url=url):
				self.ok(self.call("computer_browse", key, url=url))
		for url in (
			"http://10.0.0.1/",
			"http://169.254.169.254/latest",
			"http://localhost/",
			"https://intranet.local/",
			f"https://{frappe.local.site}/app",
			"https://example.com:8080/",
			"https://example.com\\@evil.com/",
			"ftp://example.com/",
		):
			with self.subTest(url=url):
				self.refused(self.call("computer_browse", key, url=url))
		self.assertEqual(len([c for c in self.pool.calls if c[1].endswith("/browser")]), 2)

	def test_the_owner_sets_the_mode_and_a_typed_list_locks_it(self):
		agent = self.agent(computer_sites="")
		with _as(OWNER):
			self.assertEqual(data(api_agents.get_agent(agent.name))["computer_sites_mode"], "list")
			self.assertEqual(
				data(api_agents.update_agent(agent.name, computer_sites_mode="any"))["computer_sites_mode"],
				"any",
			)
			with self.assertRaises(frappe.ValidationError):
				api_agents.update_agent(agent.name, computer_sites_mode="everything")
			# A list typed without a mode means the list.
			dto = data(api_agents.update_agent(agent.name, computer_sites=["example.com"]))
			self.assertEqual((dto["computer_sites_mode"], dto["computer_sites"]), ("list", ["example.com"]))
			# Both in one call: the owner's mode wins.
			dto = data(
				api_agents.update_agent(
					agent.name, computer_sites=["a.example.com"], computer_sites_mode="any"
				)
			)
			self.assertEqual(dto["computer_sites_mode"], "any")
		self.assertEqual(computer.sites_mode(frappe._dict(computer_sites_mode="ANY")), "list")
		self.assertEqual(computer.sites_mode(frappe._dict()), "list")

	def test_an_agent_inserted_by_any_other_path_is_list(self):
		self.assertEqual(frappe.get_meta(DOCTYPE).get_field("computer_sites_mode").default, "list")
		plain = self.level_agent(READ, computer=1, computer_sites="")
		self.assertEqual(frappe.db.get_value(DOCTYPE, plain.name, "computer_sites_mode"), "list")
		key = self.thread(plain)
		self.ok(self.call("computer_open", key))
		self.refused(
			self.call("computer_browse", key, url="https://www.wikipedia.org/"), computer.SITE_NOT_LISTED
		)

	def test_the_card_says_any_public_website_and_the_seal_covers_the_mode(self):
		agent = self.agent(computer_sites="", computer_sites_mode="any")
		key = self.thread(agent)
		from jarvis.chat import confirm_card as cards

		with patch.object(cards, "build_card", wraps=cards.build_card) as built:
			parked = self.call("computer_open", key, confirm=False)
		self.assertTrue(_parked(parked))
		sealed = next(c.args for c in built.call_args_list if c.args[0] == "computer_open")[1]
		self.assertEqual(sealed["sites"], ["*"])
		shown = computer.confirm_card(sealed)
		self.assertEqual(shown["rows"][0], {"label": "This agent can open:", "value": "Any public website"})
		self.assertEqual(shown["text"]["body"], computer.CARD_RISK_ANY)
		self.assertEqual(shown["sites_mode"], "any")
		token = self.last_token
		# The owner locks the agent to a list before the person confirms: asked again.
		with _as(OWNER):
			api_agents.update_agent(agent.name, computer_sites_mode="list")
		out = self.confirm(token, OWNER)
		self.assertFalse(out["ok"])
		self.assertIn(computer.SITES_CHANGED, str(out))
		self.assertEqual(self.pool.calls, [])

	def test_changing_the_mode_closes_the_open_computer(self):
		agent = self.agent()
		self.ok(self.call("computer_open", self.thread(agent)))
		lease = next(iter(self.pool.leases))
		with _as(OWNER):
			api_agents.update_agent(agent.name, computer_sites_mode="any")
		self.assertIn(lease, self.deletes())
		self.assertEqual(self.live_rows(agent), [])

	def test_the_persona_line_follows_the_mode(self):
		listed = self.agent(agent_name="Listed")
		anywhere = self.agent(agent_name="Anywhere", computer_sites="", computer_sites_mode="any")
		with patch.object(user_agent_sync.card, "models_offered", return_value=[]):
			entries = {e["id"]: e["body"] for e in user_agent_sync.build_payload()}
		self.assertIn("Only allowed sites open", entries[listed.agent_id])
		self.assertNotIn("Only allowed sites open", entries[anywhere.agent_id])
		for body in entries.values():
			self.assertNotIn(chr(0x2014), body)

	def test_the_patch_widens_no_agent_and_runs_twice(self):
		from jarvis.patches import v2_34_computer_sites_mode

		with_list = self.agent(agent_name="Has a list", computer_sites="example.com")
		empty = self.agent(agent_name="No list", computer_sites="")
		chose_any = self.agent(agent_name="Chose any", computer_sites="", computer_sites_mode="any")
		for agent in (with_list, empty):
			frappe.db.set_value(DOCTYPE, agent.name, "computer_sites_mode", "", update_modified=False)
		for _run in range(2):
			v2_34_computer_sites_mode.execute()
			self.assertEqual(frappe.db.get_value(DOCTYPE, with_list.name, "computer_sites_mode"), "list")
			self.assertEqual(frappe.db.get_value(DOCTYPE, empty.name, "computer_sites_mode"), "list")
			self.assertEqual(frappe.db.get_value(DOCTYPE, chose_any.name, "computer_sites_mode"), "any")
		# The old agent with an empty list still opens no site.
		key = self.thread(empty)
		self.ok(self.call("computer_open", key))
		for url in ("https://example.com/", "https://www.wikipedia.org/"):
			self.refused(self.call("computer_browse", key, url=url), computer.SITE_NOT_LISTED)

	def test_the_person_sees_their_own_computer_activity_only(self):
		agent = self.agent()
		self.share(agent, OTHER)
		key = self.thread(agent)
		self.ok(self.call("computer_open", key))
		self.ok(self.call("computer_browse", key, url="https://example.com/a"))
		self.ok(self.call("computer_act", key, action="type", ref="e1", text="typed secret words"))
		self.ok(self.call("computer_shell", key, command="cat /work/secret-plan.txt"))
		self.ok(self.call("computer_screenshot", key))
		with _as(OWNER):
			api_computer.watch(agent.name)
			rows = data(api_computer.list_computer_activity(agent.name, 10))
		self.assertEqual([r["kind"] for r in rows], ["look", "shell", "act", "browse", "open"])
		self.assertEqual([r["target"] for r in rows], ["", "", "", "example.com", ""])
		self.assertEqual(set(rows[0]), {"at", "kind", "target", "ok"})
		self.assertNotIn("secret", str(rows))
		with _as(OTHER):
			self.assertEqual(data(api_computer.list_computer_activity(agent.name, 10)), [])
		with _as(ADMIN), self.assertRaises(frappe.PermissionError):
			api_computer.list_computer_activity(agent.name, 10)


class TestComputerByDefault(ComputerCase):
	def create(self, **kw):
		with _as(OWNER):
			return data(api_agents.create_agent(agent_name=kw.pop("agent_name", "New one"), enabled=0, **kw))

	def test_every_new_agent_gets_the_computer_on_any_site(self):
		# One level since Amendments 21 (12 + routines 2 + memory 2 + computer 9 fit the cap): the
		# ability argument is ignored and every new agent gets the computer, whatever it says.
		reader = self.create(agent_name="Reader", ability="read")
		self.assertEqual((reader["computer"], reader["computer_sites_mode"]), (True, "any"))
		changer = self.create(agent_name="Changer", ability="change")
		self.assertEqual((changer["computer"], changer["computer_sites_mode"]), (True, "any"))
		self.assertTrue(self.create(agent_name="Asked", ability="change", computer=1)["computer"])
		with _as(OWNER):
			self.assertTrue(data(api_agents.get_agent_limits())["computer_available"])
		self.switch(False)
		with _as(OWNER):
			self.assertFalse(data(api_agents.get_agent_limits())["computer_available"])

	def test_the_wizard_can_switch_it_off_and_a_site_without_it_gives_none(self):
		off = self.create(agent_name="Off", ability="read", computer=0)
		self.assertEqual((off["computer"], off["computer_sites_mode"]), (False, "list"))
		self.switch(False)
		self.assertFalse(self.create(agent_name="No site", ability="read")["computer"])
		existing = self.agent(computer=0, agent_name="Old one")
		self.switch(True)
		self.create(agent_name="Another", ability="read")
		self.assertEqual(frappe.db.get_value(DOCTYPE, existing.name, "computer"), 0)


def _ready_login(agent: str, person=OWNER, host="example.com", username="alice", ask=False) -> dict:
	"""A saved login ``agent`` may use; ``ask`` False: the person ticked "Do not ask again"."""
	saved = site_logins.save(person, host, username, CANARY, agent=agent)
	if not ask:
		site_logins.set_no_ask(person, saved["name"], agent, True)
	return saved


def _calm(person=OWNER, host="example.com") -> None:
	"""Forget the person's sign-in attempts on a host (the pause and the limits count them)."""
	frappe.db.delete(ACTION, {"person": person, "action": "login", "target": host})
	frappe.db.delete(computer.LIMIT, {"name": computer._limit_name(person, host)})


def _end_pause(person=OWNER, host="example.com") -> None:
	"""The minute after a failure is over; the attempts still count."""
	frappe.db.set_value(computer.LIMIT, computer._limit_name(person, host), "failed_at", None)


def _attempts(person=OWNER, host="example.com") -> int:
	raw = frappe.db.get_value(computer.LIMIT, computer._limit_name(person, host), "attempts")
	return len(computer._json_list(raw))


class TestSavedLoginsAreServerState(ComputerCase):
	def save(self, user=OWNER, host="https://Example.com/login", username="alice", password=CANARY, **kw):
		if "agent" not in kw and "card" not in kw:
			if not getattr(self, "_login_agent", None):
				self._login_agent = self.agent(agent_name="Logins")
			if user != OWNER:
				self.share(self._login_agent, user)
			kw["agent"] = self._login_agent.name
		with _as(user):
			return data(api_computer.save_site_login(host=host, username=username, password=password, **kw))

	def doors(self, name) -> list:
		"""What every generic read door gives the caller for a login row (an answer, or the
		refusal's text)."""
		from frappe import client
		from frappe.api import v1
		from frappe.desk.form import load

		seen = []
		for door in (
			lambda: client.get(LOGIN, name),
			lambda: client.get_list(LOGIN, fields=["*"]),
			lambda: client.get_value(LOGIN, ["host", "secret"], {"name": name}),
			lambda: v1.read_doc(LOGIN, name),
			lambda: (load.getdoc(LOGIN, name), frappe.response.get("docs")),
			lambda: client.get_password(LOGIN, name, "secret"),
		):
			frappe.local.form_dict = frappe._dict()
			try:
				seen.append(door())
			except (frappe.PermissionError, frappe.DoesNotExistError) as exc:
				seen.append(f"refused {type(exc).__name__}")
		return seen

	def test_the_password_is_stored_encrypted_and_never_read_back(self):
		from frappe.utils.password import get_decrypted_password

		saved = self.save()
		name = saved["name"]
		self.assertEqual((saved["host"], saved["username"]), ("example.com", "alice"))
		self.assertNotIn(CANARY, str(saved))
		# Positive control: the store has it, the column has only the mask.
		self.assertEqual(get_decrypted_password(LOGIN, name, "secret"), CANARY)
		self.assertEqual(frappe.db.get_value(LOGIN, name, "secret"), site_logins.MASK)
		with _as(OWNER):
			mine = self.doors(name) + [data(api_computer.list_site_logins())]
		self.assertNotIn(CANARY, str(mine))
		self.assertIn("alice", str(mine[-1]))
		self.assertEqual(set(mine[-1][0]), {"name", "host", "username", "label", "last_used", "created"})
		with _as(OWNER):
			scoped = data(api_computer.list_site_logins(self._login_agent.name))
		self.assertEqual((scoped[0]["allowed"], scoped[0]["no_ask"]), (True, False))
		with _as(ADMIN):
			theirs = self.doors(name)
			self.assertEqual(frappe.get_list(LOGIN, pluck="name"), [])
		self.assertNotIn(CANARY, str(theirs))
		self.assertNotIn("alice", str(theirs))
		self.assertFalse(frappe.has_permission(LOGIN, "read", doc=name, user=ADMIN))
		for ptype in ("write", "delete", "create", "export"):
			self.assertFalse(frappe.has_permission(LOGIN, ptype, doc=name, user=OWNER))

	def test_a_system_manager_reads_only_the_mask_of_their_own_login(self):
		from frappe import client

		name = self.save(user=ADMIN)["name"]
		with _as(ADMIN):
			own = self.doors(name)
			self.assertEqual(client.get(LOGIN, name)["secret"], site_logins.MASK)
			with self.assertRaises(frappe.PermissionError):
				client.get_password(LOGIN, name, "secret")
		self.assertNotIn(CANARY, str(own))

	def test_generic_doors_cannot_write_a_login(self):
		from frappe import client

		name = self.save()["name"]
		for user in (OWNER, ADMIN):
			with _as(user):
				for door in (
					lambda: client.insert(
						{
							"doctype": LOGIN,
							"person": user,
							"host": "example.com",
							"username": "x",
							"secret": "y",
						}
					),
					lambda: client.set_value(LOGIN, name, "host", "evil.test"),
					lambda: client.delete(LOGIN, name),
				):
					with self.subTest(user=user), self.assertRaises(frappe.PermissionError):
						door()
		self.assertEqual(frappe.db.get_value(LOGIN, name, "host"), "example.com")

	def test_hosts_are_checked_like_browser_addresses_and_https_only(self):
		for bad in ("http://example.com/login", "10.0.0.1", "localhost", "intranet.local", "example", ""):
			with self.subTest(bad=bad), self.assertRaises(frappe.ValidationError) as caught:
				self.save(host=bad)
			self.assertNotIn(CANARY, str(caught.exception))
		self.assertEqual(self.save(host="EXAMPLE.com.")["host"], "example.com")
		with self.assertRaises(frappe.ValidationError):
			self.save(password="p" * (site_logins.MAX_PASSWORD + 1))

	def test_saving_again_replaces_the_password_and_delete_removes_it(self):
		from frappe.utils.password import get_decrypted_password

		first = self.save()
		second = self.save(host="example.com", password="another-one", label="Work")
		self.assertEqual(first["name"], second["name"])
		self.assertEqual(second["label"], "Work")
		self.assertEqual(frappe.db.count(LOGIN, {"person": OWNER}), 1)
		self.assertEqual(get_decrypted_password(LOGIN, first["name"], "secret"), "another-one")
		with _as(OTHER):
			self.assertEqual(data(api_computer.list_site_logins()), [])
			with self.assertRaises(frappe.DoesNotExistError):
				api_computer.delete_site_login(first["name"])
		with _as(OWNER):
			api_computer.delete_site_login(first["name"])
		self.assertFalse(frappe.db.exists(LOGIN, first["name"]))
		self.assertIsNone(get_decrypted_password(LOGIN, first["name"], "secret", raise_exception=False))

	def test_deleting_the_person_deletes_their_logins_and_passwords(self):
		from frappe.utils.password import get_decrypted_password

		from jarvis.agents import lifecycle

		gone = TestComputerAccountChanges.GONE_USER
		_ensure_user(gone, ["Jarvis User"])
		name = self.save(user=gone)["name"]
		lifecycle.on_user_trash(frappe._dict(name=gone))
		self.assertFalse(frappe.db.exists(LOGIN, {"person": gone}))
		self.assertIsNone(get_decrypted_password(LOGIN, name, "secret", raise_exception=False))

	def test_saving_logs_nothing_of_the_password(self):
		with patch("frappe.logger") as logger, patch("frappe.log_error") as log_error:
			self.save()
			with self.assertRaises(frappe.ValidationError):
				self.save(host="http://example.com/")
		self.assertNotIn(CANARY, str(logger.mock_calls) + str(log_error.mock_calls))


class TestSavedLoginsSwitch(ComputerCase):
	"""The operator's ``computer_logins_enabled`` (off by default): with it off the agent
	cannot sign in, the person cannot save a login, and nothing reaches the pool."""

	def setUp(self):
		super().setUp()
		self.agent_row = self.agent(computer_sites="example.com")
		self.key = self.thread(self.agent_row)
		self.ok(self.call("computer_open", self.key))
		self.conv = frappe.db.get_value("Jarvis Conversation", {"session_key": self.key}, "name")

	def logins(self, on: bool):
		frappe.conf["computer_logins_enabled"] = 1 if on else 0

	def sign_in(self, **extra):
		args = {"action": "login", "username_ref": "e1", "password_ref": "e2", **extra}
		return self.call("computer_act", self.key, **args)

	def test_the_default_is_off(self):
		frappe.conf.pop("computer_logins_enabled", None)
		self.assertFalse(computer.logins_enabled())
		self.assertFalse(computer.logins_available())
		self.logins(True)
		self.assertTrue(computer.logins_available())
		self.switch(False)
		self.assertFalse(computer.logins_available())

	def test_with_it_off_a_sign_in_is_refused_before_the_pool_and_parks_nothing(self):
		_ready_login(self.agent_row.name)
		self.logins(False)
		calls = list(self.pool.calls)
		pending = frappe.db.count("Jarvis Pending Action")
		for extra in ({}, {"seal": "x", "host": "example.com"}):
			result = self.sign_in(**extra)
			self.assertEqual(self.ok(result)["message"], computer.LOGINS_OFF)
			self.assertFalse(self.ok(result)["done"])
		self.assertEqual(
			computer.LOGINS_OFF,
			"Signing in for the person is not switched on here. Ask the person to take control of "
			"the computer and sign in themselves.",
		)
		self.assertEqual(self.pool.calls, calls)
		self.assertEqual(frappe.db.count("Jarvis Pending Action"), pending)
		self.assertNotIn(CANARY, str(frappe.get_all(ACTION, fields=["*"])))

	def test_with_it_on_a_sign_in_without_a_login_still_parks_a_card(self):
		self.logins(True)
		self.assertTrue(_parked(self.sign_in()))

	def test_with_it_off_the_person_cannot_save_and_sees_no_logins_but_can_delete(self):
		saved = site_logins.save(OWNER, "example.com", "alice", CANARY)
		with _as(OWNER):
			self.assertEqual(len(data(api_computer.list_site_logins())), 1)
		self.logins(False)
		with _as(OWNER):
			self.assertEqual(data(api_computer.list_site_logins()), [])
			with self.assertRaises(frappe.PermissionError):
				api_computer.save_site_login(host="example.com", username="bob", password=CANARY)
			data(api_computer.delete_site_login(saved["name"]))
		self.assertFalse(frappe.db.exists("Jarvis Site Login", saved["name"]))
		self.assertEqual(frappe.db.count("Jarvis Site Login", {"username": "bob"}), 0)

	def test_the_limits_agent_and_computer_say_whether_logins_are_available(self):
		agent = self.agent(computer_sites="example.com", agent_name="Another")
		for on in (True, False):
			self.logins(on)
			with _as(OWNER):
				self.assertEqual(data(api_agents.get_agent_limits())["logins_available"], on)
				self.assertEqual(data(api_agents.get_agent(agent.name))["logins_available"], on)
				self.assertEqual(data(api_computer.get_computer(agent.name))["logins_available"], on)
		self.logins(True)
		self.switch(False)
		with _as(OWNER):
			self.assertFalse(data(api_agents.get_agent_limits())["logins_available"])
			self.assertFalse(data(api_computer.get_computer(agent.name))["logins_available"])

	def test_the_persona_names_the_sign_in_action_only_with_it_on(self):
		agent = self.agent(agent_name="Persona")
		with patch.object(user_agent_sync.card, "models_offered", return_value=[]):
			bodies = {}
			for on in (True, False):
				self.logins(on)
				bodies[on] = next(e for e in user_agent_sync.build_payload() if e["id"] == agent.agent_id)[
					"body"
				]
		self.assertIn("call the login action", bodies[True])
		self.assertNotIn("login action", bodies[False])
		self.assertIn(
			"For a login, card number, CVV or code, ask the person to take control.",
			bodies[False],
		)
		self.assertNotEqual(bodies[True], bodies[False])

	def test_the_open_note_follows_the_switch(self):
		self.logins(False)
		self.assertNotIn("login action", computer._opened(False, [])["note"])
		self.logins(True)
		self.assertIn("login action", computer._opened(False, [])["note"])

	def test_flipping_the_key_needs_the_resync_function_to_queue_a_push(self):
		frappe.db.set_value(DOCTYPE, self.agent_row.name, "sync_status", "Synced")
		self.logins(False)
		user_agent_sync.on_computer_switch_changed()
		self.assertEqual(frappe.db.get_value(DOCTYPE, self.agent_row.name, "sync_status"), "Pending")


class TestPoolRoundTwo(ComputerCase):
	"""The pool's round 2 answers, each mapped to one plain sentence (never the pool's own words)."""

	def setUp(self):
		super().setUp()
		self.agent_row = self.agent(computer_sites="example.com")
		self.key = self.thread(self.agent_row)
		self.ok(self.call("computer_open", self.key))
		self.save = _ready_login(self.agent_row.name)

	def sign_in(self, **extra):
		args = {"action": "login", "username_ref": "e1", "password_ref": "e2", **extra}
		return self.call("computer_act", self.key, **args)

	def calm(self):
		_calm()

	def test_a_sign_in_answer_with_submitted_true_is_plain(self):
		out = self.ok(self.sign_in())
		self.assertEqual((out["ok"], out["signed_in_as"]), (True, "alice"))
		self.assertNotIn("submitted", out)
		self.assertNotIn("note", out)

	def test_a_typed_but_not_submitted_login_says_to_press_the_button(self):
		self.pool.login_answer = (
			200,
			{"ok": True, "submitted": False, "url": "https://example.com/", "title": "x"},
		)
		out = self.ok(self.sign_in())
		self.assertTrue(out["ok"])
		self.assertIs(out["submitted"], False)
		self.assertIn("I typed the login. Press the sign-in button on the page.", out["note"])
		self.assertNotIn(CANARY, str(out))

	def test_the_new_failure_codes_read_as_the_existing_sentences_and_keep_the_pause(self):
		codes = set()
		for status, code, sentence in (
			(409, "not_a_post_form", computer.LOGIN_REFUSED),
			(502, "login_failed", computer.LOGIN_FAILED),
		):
			with self.subTest(code=code):
				self.calm()
				self.pool.login_answer = (status, {"error": code, "detail": "the page said " + CANARY})
				out = self.ok(self.sign_in())
				self.assertEqual((out["done"], out["message"]), (False, sentence))
				self.assertNotIn(code, str(out))
				self.assertNotIn(CANARY, str(out))
				# a second try inside the pause never reaches the pool
				seen = len(self.pool.logins)
				self.assertEqual(self.ok(self.sign_in())["message"], computer.LOGIN_PAUSED)
				self.assertEqual(len(self.pool.logins), seen)
				codes |= {
					(d or "").split()[-1]
					for d in frappe.get_all(
						ACTION,
						filters={"action": "login", "ok": 0, "detail": ["like", "attempt % %"]},
						pluck="detail",
					)
				}
		self.assertTrue({"not_a_post_form", "login_failed"} <= codes)

	def test_a_page_that_still_asks_for_a_password_is_a_failure(self):
		self.pool.login_answer = (200, {"ok": True, "submitted": True, "still_on_login": True})
		self.pool.page = {
			"url": "https://example.com/",
			"title": "x",
			"text": '[e2] textbox(password) "Password"',
		}
		self.assertEqual(self.ok(self.sign_in())["message"], computer.LOGIN_STILL_ASKS)
		self.assertEqual(self.ok(self.sign_in())["message"], computer.LOGIN_PAUSED)
		self.assertEqual(len(self.pool.logins), 1)

	def test_an_unknown_page_state_is_signed_in_not_a_failure(self):
		for unknown in ({}, {"still_on_login": None}, {"still_on_login": "unknown"}):
			with self.subTest(answer=unknown):
				self.calm()
				self.pool.login_answer = (200, {"ok": True, "submitted": True, **unknown})
				out = self.ok(self.sign_in())
				self.assertEqual((out["ok"], out["signed_in_as"]), (True, "alice"))
				self.assertEqual(out["note"], computer.LOGIN_UNCONFIRMED)
				self.assertFalse(
					frappe.get_all(
						ACTION, filters={"action": "login", "ok": 0, "detail": ["like", "attempt % %"]}
					)
				)

	def test_a_still_on_login_answer_is_dropped_when_the_page_has_moved_on(self):
		self.pool.login_answer = (200, {"ok": True, "submitted": True, "still_on_login": True})
		self.pool.page = {"url": "https://example.com/home", "title": "Home", "text": "[e1] link Dashboard"}
		out = self.ok(self.sign_in())
		self.assertEqual((out["ok"], out["signed_in_as"]), (True, "alice"))
		self.assertNotEqual(self.ok(self.sign_in()).get("message"), computer.LOGIN_PAUSED)

	def test_still_on_login_false_is_a_plain_success_with_no_note(self):
		self.pool.login_answer = (200, {"ok": True, "submitted": True, "still_on_login": False})
		out = self.ok(self.sign_in())
		self.assertEqual((out["ok"], out["signed_in_as"]), (True, "alice"))
		self.assertNotIn("note", out)

	def calm_pause_only(self):
		_calm()

	def test_a_password_only_step_sends_no_user_name(self):
		self.ok(self.call("computer_act", self.key, action="login", password_ref="e2"))
		body = self.pool.logins[-1]
		self.assertNotIn("username_ref", body)
		self.assertNotIn("username", body)
		self.assertEqual(body["password_ref"], "e2")

	def test_the_user_name_goes_with_its_ref(self):
		self.ok(self.sign_in())
		body = self.pool.logins[-1]
		self.assertEqual((body["username_ref"], body["username"]), ("e1", "alice"))

	def test_a_masked_screenshot_sends_no_image_and_says_why(self):
		self.pool.screen_masked = True
		out = self.ok(self.call("computer_screenshot", self.key))
		self.assertTrue(out["masked"])
		self.assertNotIn("pages", out)
		self.assertNotIn("kind", out)
		self.assertIn("hidden because the page holds a password", out["note"])
		self.pool.screen_masked = False
		self.assertEqual(self.ok(self.call("computer_screenshot", self.key))["kind"], "file_pages")

	def test_the_preview_carries_the_masked_flag_and_caches_it(self):
		with _as(OWNER):
			self.assertIs(data(api_computer.get_preview(self.agent_row.name))["masked"], False)
		frappe.cache().delete_keys("jarvis_computer_preview:")
		self.pool.preview_masked = True
		with _as(OWNER):
			first = data(api_computer.get_preview(self.agent_row.name))
			second = data(api_computer.get_preview(self.agent_row.name))
		self.assertIs(first["masked"], True)
		self.assertEqual(second, first)
		self.assertTrue(first["image"].startswith("data:image/png;base64,"))

	def test_taking_control_retries_once_when_the_agent_grabs_it_back(self):
		self.pool.agent_takes_control = 1
		with _as(OWNER):
			taken = data(api_computer.take_control(self.agent_row.name))
		self.assertEqual(taken["control"], "person")
		holders = [c[2] for c in self.pool.calls if c[1].endswith("/control")]
		self.assertEqual(holders, [{"holder": "person"}] * 2)

	def test_taking_control_gives_a_plain_error_when_it_keeps_failing(self):
		self.pool.agent_takes_control = 5
		with _as(OWNER), self.assertRaises(frappe.ValidationError) as caught:
			api_computer.take_control(self.agent_row.name)
		self.assertIn(computer.AGENT_WORKING, str(caught.exception))
		self.assertNotIn("agent_in_control", str(caught.exception))
		holders = [c[2] for c in self.pool.calls if c[1].endswith("/control")]
		self.assertEqual(len(holders), 2)

	def test_too_many_watchers_is_one_plain_sentence(self):
		self.pool.view_token_error["watch"] = (429, "too_many_viewers")
		with _as(OWNER), self.assertRaises(frappe.ValidationError) as caught:
			api_computer.watch(self.agent_row.name)
		self.assertIn(
			"Too many windows are watching this computer. Close one and try again.",
			str(caught.exception),
		)
		self.assertNotIn("too_many_viewers", str(caught.exception))

	def test_watching_does_not_keep_the_computer_alive(self):
		name = self.live_rows(self.agent_row)[0]
		old = frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-9)
		frappe.db.set_value(SESSION, name, "last_used_at", old, update_modified=False)
		with _as(OWNER):
			api_computer.watch(self.agent_row.name)
		self.assertEqual(frappe.db.get_value(SESSION, name, "last_used_at"), old)

	def test_any_public_disabled_fails_the_open_with_the_plain_sentence(self):
		other = self.agent(computer_sites_mode="any", agent_name="Any one")
		key = self.thread(other)
		self.pool.acquire_error = (400, "any_public_disabled")
		answer = self.ok(self.call("computer_open", key))
		self.assertFalse(answer["done"])
		self.assertEqual(
			answer["message"],
			"Opening any public website is not switched on here. Ask your admin, or choose "
			"'Only these sites' for this agent.",
		)
		self.assertIn("Do not open it again now", answer["instruction"])
		self.assertNotIn("any_public_disabled", str(answer))
		self.assertEqual(self.live_rows(other), [])

	def test_any_public_disabled_reaches_the_person_on_the_card_outcome(self):
		other = self.agent(computer_sites_mode="any", agent_name="Any two")
		key = self.thread(other)
		self.pool.acquire_error = (400, "any_public_disabled")
		self.assertTrue(_parked(self.call("computer_open", key, confirm=False)))
		with _as(OWNER):
			done = confirm_tool(self.last_token)
		self.assertEqual(done.get("outcome"), "failed", done)
		self.assertEqual(done["error"]["message"], computer.ANY_PUBLIC_OFF)


class _SignInBase(ComputerCase):
	"""The shared set-up of the sign-in tests: an open computer on an agent locked to
	example.com, and the helpers."""

	def setUp(self):
		super().setUp()
		self.started = frappe.utils.now_datetime()
		self.agent_row = self.agent(computer_sites="example.com")
		self.key = self.thread(self.agent_row)
		self.ok(self.call("computer_open", self.key))
		self.conv = frappe.db.get_value("Jarvis Conversation", {"session_key": self.key}, "name")
		settle = patch.object(computer, "LOGIN_SETTLE_S", 0)
		settle.start()
		self.addCleanup(settle.stop)

	def save_login(self, person=OWNER, username="alice", host="example.com", ask=False):
		return _ready_login(self.agent_row.name, person, host, username, ask=ask)

	def sign_in(self, key=None, persist=False, **extra):
		args = {"action": "login", "username_ref": "e1", "password_ref": "e2", **extra}
		return self.call("computer_act", key or self.key, persist=persist, **args)

	def calm(self, host="example.com", agent=None, person=OWNER):
		"""Forget the attempts on a host (the pause and the limits count them)."""
		_calm(person, host)

	def everything_stored(self) -> str:
		rows = [
			frappe.get_all("Jarvis Chat Message", filters={"conversation": self.conv}, fields=["*"]),
			frappe.get_all(ACTION, fields=["*"]),
			frappe.get_all(SESSION, fields=["*"]),
			frappe.get_all("Jarvis Pending Action", fields=["*"]),
			frappe.get_all("Error Log", filters={"creation": [">=", self.started]}, fields=["*"]),
		]
		return str(rows)

	def park(self, key=None):
		from jarvis.chat import confirm_card as cards

		with patch.object(cards, "build_card", wraps=cards.build_card) as built:
			parked = self.sign_in(key=key)
		self.assertTrue(_parked(parked), parked)
		sealed = next(c.args for c in built.call_args_list if c.args[0] == "computer_act")[1]
		return self.last_token, sealed, parked

	def save_with_card(self, token, user=OWNER, **kw):
		kw.setdefault("username", "alice")
		kw.setdefault("password", CANARY)
		with _as(user):
			return data(api_computer.save_site_login(card=token, **kw))


class TestSignIn(_SignInBase):
	"""RC23: the agent signs in with the chatting person's saved login; the model, the chat,
	the audit and the logs never get the password."""

	def test_a_saved_login_is_typed_once_and_the_model_gets_the_user_name(self):
		saved = self.save_login()
		with patch("frappe.logger") as logger, patch("frappe.log_error") as log_error:
			result = self.sign_in(persist=True)
		out = self.ok(result)
		self.assertEqual(out, {"ok": True, "signed_in_as": "alice", "host": "example.com"})
		# Positive control: the pool got the password, once, under "password", for the host.
		self.assertEqual(len(self.pool.logins), 1)
		sent = self.pool.logins[0]
		self.assertEqual(
			(sent["password"], sent["username"], sent["host"], sent["username_ref"], sent["password_ref"]),
			(CANARY, "alice", "example.com", "e1", "e2"),
		)
		self.assertNotIn(CANARY, str(result))
		self.assertNotIn(CANARY, self.everything_stored())
		self.assertNotIn(CANARY, str(logger.mock_calls) + str(log_error.mock_calls))
		audit = frappe.get_all(ACTION, filters={"action": "login"}, fields=["target", "ok"])
		self.assertEqual([(a.target, a.ok) for a in audit], [("example.com", 1)])
		self.assertTrue(frappe.db.get_value(LOGIN, saved["name"], "last_used"))

	def test_several_logins_use_the_most_recent_and_say_which(self):
		first = self.save_login(username="alice")
		self.save_login(username="bob")
		site_logins.touch(first["name"])
		out = self.ok(self.sign_in())
		self.assertEqual(out["signed_in_as"], "alice")
		self.assertIn("alice", out["note"])

	def test_no_login_parks_a_sealed_request_and_saving_continues_the_turn(self):
		self.pool.page_url = "https://example.com/login"
		self.pool.page_title = "Sign in\x07 to Example‮" + "x" * 300
		token, sealed, parked = self.park()
		self.assertEqual(self.pool.logins, [])
		self.assertEqual(parked["data"]["preview"]["note"], computer.LOGIN_WAIT.format(host="example.com"))
		card = computer.login_card(sealed)
		self.assertEqual(card["kind"], "login_request")
		self.assertEqual(
			(card["host"], card["origin"], card["agent"], card["conversation"]),
			("example.com", "https://example.com", self.agent_row.name, self.conv),
		)
		self.assertTrue(card["page_title_untrusted"].startswith("Sign in to Example"))
		self.assertLessEqual(len(card["page_title_untrusted"]), computer.MAX_PAGE_TITLE)
		self.assertNotIn("\x07", card["page_title_untrusted"])
		self.assertNotIn("‮", card["page_title_untrusted"])
		answer = self.save_with_card(token, conversation=self.conv)
		self.assertEqual(
			(answer["host"], answer["username"], answer["continued"]), ("example.com", "alice", True)
		)
		self.assertEqual(frappe.db.get_value("Jarvis Pending Action", token, "status"), "Executed")
		# "Save and sign in": the login just saved is typed once, on the sealed page.
		self.assertEqual(len(self.pool.logins), 1)
		self.assertNotIn(CANARY, str(answer) + self.everything_stored())
		# The answered card cannot be used again, and types nothing more.
		with self.assertRaises(frappe.PermissionError):
			self.save_with_card(token, username="bob")
		self.assertFalse(frappe.db.exists(LOGIN, {"person": OWNER, "username": "bob"}))
		self.assertEqual(len(self.pool.logins), 1)
		# Saved from this agent's card: allowed for this agent, and still asked before use.
		self.assertTrue(_parked(self.sign_in()))
		self.assertEqual(len(self.pool.logins), 1)

	def test_the_card_host_cannot_be_changed_or_used_by_someone_else(self):
		token, _sealed, _parked_result = self.park()
		with self.assertRaises(frappe.PermissionError):
			self.save_with_card(token, host="evil.test")
		with self.assertRaises(frappe.PermissionError):
			self.save_with_card(token, user=OTHER, username="mallory")
		with self.assertRaises(frappe.PermissionError):
			self.save_with_card(token, conversation="another-chat")
		self.assertFalse(frappe.db.exists(LOGIN, {"username": ["in", ["alice", "mallory"]]}))
		# The same host typed in another form is the same host.
		self.assertEqual(self.save_with_card(token, host="https://EXAMPLE.com/x")["host"], "example.com")

	def test_a_confirm_a_typed_yes_or_a_batch_runs_nothing_and_the_card_stays(self):
		from jarvis.chat import pending_actions
		from jarvis.chat.actions_api import _confirm_core, confirm_tool, dismiss_tool

		token, _sealed, _parked_result = self.park()
		with _as(OWNER):
			for run in (
				lambda: confirm_tool(token),
				lambda: _confirm_core(token, self.conv),
				lambda: _confirm_core(token, self.conv, batch=True, batch_id="b1"),
				lambda: pending_actions.execute(token, conversation=self.conv),
			):
				done = run()
				self.assertFalse(done.get("ok"), done)
				self.assertIn(computer.LOGIN_USE_BUTTON, str(done))
				self.assertEqual(frappe.db.get_value("Jarvis Pending Action", token, "status"), "Pending")
			dismiss_tool(token)
		self.assertNotEqual(frappe.db.get_value("Jarvis Pending Action", token, "status"), "Pending")
		self.assertEqual(self.pool.logins, [])

	def test_a_host_from_the_model_is_never_used(self):
		self.save_login(host="example.com")
		# A seal from the model is refused before anything is read (only the card's answer runs one).
		out = self.ok(
			self.sign_in(host="evil.test", agent=self.agent_row.name, conversation=self.conv, seal="0" * 64)
		)
		self.assertEqual(out["message"], computer.LOGIN_ASK_FIRST)
		self.assertEqual(self.pool.logins, [])
		out = self.ok(self.sign_in(host="evil.test"))
		self.assertEqual((self.pool.logins[-1]["host"], out["host"]), ("example.com", "example.com"))

	def test_look_alike_and_sub_hosts_never_get_the_saved_login(self):
		agent = self.agent(agent_name="Anywhere", computer_sites="", computer_sites_mode="any")
		key = self.thread(agent)
		self.ok(self.call("computer_open", key))
		self.save_login(host="example.com")
		for page in ("https://examp1e.com/", "https://example.com.evil.net/", "https://sub.example.com/"):
			with self.subTest(page=page):
				self.pool.page_url = page
				token, sealed, _parked_result = self.park(key)
				self.assertEqual(sealed["host"], urlsplit(page).hostname)
				with _as(OWNER):
					from jarvis.chat.actions_api import dismiss_tool

					dismiss_tool(token)
		self.assertEqual(self.pool.logins, [])

	def test_list_mode_signs_in_only_on_its_sites(self):
		self.save_login(host="other.org")
		self.pool.page_url = "https://other.org/login"
		self.assertEqual(self.ok(self.sign_in())["message"], computer.SITE_NOT_LISTED)
		self.assertEqual(self.pool.logins, [])
		self.assertFalse(
			frappe.db.exists(
				"Jarvis Pending Action",
				{"tool": "computer_act", "status": "Pending", "conversation": self.conv},
			)
		)

	def test_requests_cannot_be_spammed(self):
		from jarvis.chat.actions_api import dismiss_tool

		agent = self.agent(agent_name="Anywhere", computer_sites="", computer_sites_mode="any")
		key = self.thread(agent)
		self.ok(self.call("computer_open", key))
		self.pool.page_url = "https://one.example.org/"
		token = self.park(key)[0]
		# One waiting request per person, agent and host, across their chats with the agent.
		other_chat = self.thread(agent)
		self.ok(self.call("computer_open", other_chat))
		self.assertIn("already being asked", str(self.sign_in(key=other_chat)))
		with _as(OWNER):
			dismiss_tool(token)
		for host in ("two.example.org", "three.example.org"):
			self.pool.page_url = f"https://{host}/"
			token = self.park(key)[0]
			with _as(OWNER):
				dismiss_tool(token)
		self.pool.page_url = "https://four.example.org/"
		self.assertIn(computer.LOGIN_TOO_MANY, str(self.sign_in(key=key)))
		self.assertEqual(self.pool.logins, [])

	def test_a_refused_field_pauses_and_every_attempt_counts(self):
		self.save_login()
		self.pool.login_answer = (400, {"error": "cross_origin_form"})
		self.assertEqual(self.ok(self.sign_in())["message"], computer.LOGIN_REFUSED)
		self.assertEqual(self.ok(self.sign_in())["message"], computer.LOGIN_PAUSED)
		self.assertEqual(len(self.pool.logins), 1)
		details = frappe.get_all(ACTION, filters={"action": "login", "ok": 0}, pluck="detail")
		self.assertTrue(any(d.endswith(" cross_origin_form") for d in details), details)
		self.assertNotIn(CANARY, str(details))

	def test_three_attempts_an_hour_even_when_the_box_says_ok(self):
		self.save_login()
		for _n in range(computer.LOGIN_ATTEMPTS_PER_HOUR):
			self.assertTrue(self.ok(self.sign_in())["ok"])
		limit = computer.LOGIN_LIMIT.format(host="example.com")
		self.assertEqual(self.ok(self.sign_in())["message"], limit)
		self.assertEqual(len(self.pool.logins), computer.LOGIN_ATTEMPTS_PER_HOUR)
		# The limit is per person and site: another agent of the same person is held too.
		other = self.agent(agent_name="Second", computer_sites="example.com")
		key = self.thread(other)
		self.ok(self.call("computer_open", key))
		_ready_login(other.name)
		self.assertEqual(self.ok(self.sign_in(key=key))["message"], limit)
		self.assertEqual(len(self.pool.logins), computer.LOGIN_ATTEMPTS_PER_HOUR)

	def test_ten_attempts_a_day(self):
		import json

		self.save_login()
		old = time.time() - 7200
		name = computer._limit_row(OWNER, "example.com").name
		frappe.db.set_value(
			computer.LIMIT, name, "attempts", json.dumps([old] * computer.LOGIN_ATTEMPTS_PER_DAY)
		)
		self.assertEqual(self.ok(self.sign_in())["message"], computer.LOGIN_LIMIT.format(host="example.com"))
		self.assertEqual(self.pool.logins, [])

	def test_the_limits_survive_a_cache_clear(self):
		self.save_login()
		self.pool.login_answer = (502, {"error": "login_failed"})
		self.ok(self.sign_in())
		frappe.clear_cache()
		self.assertEqual(self.ok(self.sign_in())["message"], computer.LOGIN_PAUSED)
		_end_pause()
		self.pool.login_answer = None
		self.ok(self.sign_in())
		self.ok(self.sign_in())
		frappe.clear_cache()
		self.assertEqual(self.ok(self.sign_in())["message"], computer.LOGIN_LIMIT.format(host="example.com"))
		self.assertEqual(len(self.pool.logins), 3)

	def test_an_attempt_counts_before_the_pool_answers(self):
		self.save_login()
		real = computer.pool_call
		seen = []

		def pool(row, method, path, body=None, **kw):
			if body and body.get("action") == "login":
				seen.append(_attempts())
				raise computer.ComputerError(computer.UNREACHABLE)
			return real(row, method, path, body, **kw)

		with patch.object(computer, "pool_call", side_effect=pool):
			self.ok(self.sign_in())
		self.assertEqual(seen, [1])
		self.assertEqual(self.ok(self.sign_in())["message"], computer.LOGIN_PAUSED)

	def test_without_asking_the_allowance_is_read_fresh_and_counted(self):
		saved = self.save_login()
		self.ok(self.sign_in())
		self.assertEqual(_attempts(), 1)
		frappe.db.delete(site_logins.GRANT, {"login": saved["name"]})
		self.assertTrue(_parked(self.sign_in()))  # no longer allowed: a request card, nothing typed
		self.assertEqual(len(self.pool.logins), 1)

	def test_look_stays_hidden_during_a_slow_sign_in_and_after_it_ends(self):
		from datetime import timedelta

		self.save_login()
		ctx = frappe._dict(agent=self.agent_row.name, person=OWNER)
		page = {"url": "https://example.com/", "title": "x", "text": f'[e2] value="{CANARY}"'}
		# Running for longer than the window: still hidden.
		name = computer._start_attempt(ctx, None, "example.com", "L1")
		long_ago = frappe.utils.now_datetime() - timedelta(seconds=computer.LOGIN_HIDE_S * 6)
		frappe.db.set_value(ACTION, name, {"creation": long_ago, "modified": long_ago}, update_modified=False)
		self.assertEqual(computer._recent_login(ctx), "L1")
		# Ended just now: hidden for the window after the END.
		computer._end_attempt(name, "L1", time.monotonic())
		self.assertEqual(computer._recent_login(ctx), "L1")
		frappe.db.set_value(ACTION, name, "modified", long_ago, update_modified=False)
		self.assertIsNone(computer._recent_login(ctx))
		# Never ended (a crash): hidden until the cap, not after LOGIN_HIDE_S.
		crash = computer._start_attempt(ctx, None, "example.com", "L2")
		frappe.db.set_value(
			ACTION, crash, {"creation": long_ago, "modified": long_ago}, update_modified=False
		)
		self.assertEqual(computer._recent_login(ctx), "L2")
		self.assertNotIn(CANARY, str(computer._hide_typed_login(ctx, page)))

	def test_a_failed_sign_in_after_saving_keeps_the_login_and_says_why(self):
		token = self.park()[0]
		self.pool.page_url = "https://other.example.org/login"  # the page moved after the card
		with patch(
			"jarvis.chat.actions_api.enqueue_continuation", wraps=actions_api.enqueue_continuation
		) as cont:
			answer = self.save_with_card(token, conversation=self.conv)
		receipts = " ".join(str(c.args[1]) for c in cont.call_args_list)
		self.assertTrue(answer["continued"])
		self.assertEqual(self.pool.logins, [])
		self.assertTrue(frappe.db.exists(LOGIN, {"person": OWNER, "username": "alice"}))
		# Refused (another site): said so, and the card still counts as answered.
		self.assertIn(computer.LOGIN_SAVED_NOT_SIGNED.format(host="example.com", why=""), receipts)
		self.assertNotIn(CANARY, receipts)

	def calm_pause_only(self):
		_calm()

	def test_the_pool_answers_never_reach_the_model(self):
		self.save_login()
		cases = (
			((409, {"error": "host_mismatch"}), computer.HOST_CHANGED),
			((400, {"error": "cross_origin_form"}), computer.LOGIN_REFUSED),
			((400, {"error": "not_a_post_form"}), computer.LOGIN_REFUSED),
			((400, {"error": "not_a_sign_in_form"}), computer.LOGIN_REFUSED),
			(
				(200, {"ok": False, "error": f"typed {CANARY}", "url": f"https://example.com/?p={CANARY}"}),
				computer.LOGIN_FAILED,
			),
			((500, {"error": CANARY, "message": CANARY}), computer.UNREACHABLE),
		)
		with patch("frappe.logger") as logger, patch("frappe.log_error") as log_error:
			for answer, sentence in cases:
				with self.subTest(status=answer[0], answer=str(answer[1])[:30]):
					self.calm()
					self.pool.login_answer = answer
					result = self.sign_in(persist=True)
					self.assertEqual(self.ok(result)["message"], sentence)
					self.assertNotIn(CANARY, str(result))
			self.calm()
			self.pool.login_answer = (
				200,
				{
					"ok": True,
					"still_on_login": False,
					"url": f"https://example.com/?p={CANARY}",
					"title": CANARY,
				},
			)
			result = self.sign_in(persist=True)
			self.assertEqual(self.ok(result), {"ok": True, "signed_in_as": "alice", "host": "example.com"})
			self.pool.login_answer = None
			self.pool.down = True
			self.assertNotIn(CANARY, str(self.sign_in(persist=True)))
		self.assertNotIn(CANARY, str(logger.mock_calls) + str(log_error.mock_calls))
		self.assertNotIn(CANARY, self.everything_stored())
		self.assertEqual(len(self.pool.logins), len(cases) + 1)

	STALE = (400, {"error": "not_a_password_field"})
	FORM = (
		'[e4] textbox "Email"\n[e5] textbox "Search"\n[e6] textbox(password) "Password"\n[e7] button "Log in"'
	)

	def test_stale_refs_are_read_again_from_the_page_and_typed_once_more(self):
		self.save_login()
		self.pool.login_answers = [self.STALE]
		self.pool.page = {"url": "https://example.com/login", "title": "x", "text": self.FORM}
		out = self.ok(self.sign_in())
		self.assertEqual((out["ok"], out["signed_in_as"]), (True, "alice"))
		first, second = self.pool.logins
		self.assertEqual((first["username_ref"], first["password_ref"]), ("e1", "e2"))
		# the password is the one password box; the user name the plain box just above it
		self.assertEqual((second["username_ref"], second["password_ref"]), ("e5", "e6"))
		self.assertFalse(frappe.get_all(ACTION, filters={"action": "login", "ok": 0}))

	def test_stale_refs_on_a_page_with_no_form_is_already_signed_in(self):
		self.save_login()
		self.pool.login_answers = [self.STALE]
		self.pool.page = {"url": "https://example.com/app", "title": "Home", "text": '[e1] link "Dashboard"'}
		out = self.ok(self.sign_in())
		self.assertTrue(out["ok"])
		self.assertEqual(out["note"], computer.LOGIN_ALREADY_IN)
		self.assertEqual(len(self.pool.logins), 1)

	def test_stale_refs_on_a_page_that_is_not_ready_type_nothing_and_do_not_pause(self):
		self.save_login()
		for text in ("", '[e1] link "Sign in"'):
			with self.subTest(text=text):
				self.calm()
				self.pool.logins.clear()
				self.pool.login_answers = [self.STALE]
				self.pool.page = {"url": "https://example.com/login", "title": "x", "text": text}
				out = self.ok(self.sign_in())
				self.assertEqual((out["done"], out["message"]), (False, computer.LOGIN_PAGE_MOVED))
				self.assertEqual(len(self.pool.logins), 1)
				self.assertNotEqual(self.ok(self.sign_in()).get("message"), computer.LOGIN_PAUSED)

	def test_the_same_refs_again_are_not_sent_a_second_time(self):
		self.save_login()
		self.pool.login_answers = [self.STALE]
		self.pool.page = {
			"url": "https://example.com/login",
			"title": "x",
			"text": '[e1] textbox "Email"\n[e2] textbox(password) "Password"',
		}
		out = self.ok(self.sign_in())
		self.assertEqual(out["message"], computer.LOGIN_PAGE_MOVED)
		self.assertEqual(len(self.pool.logins), 1)

	def test_a_page_still_drawing_is_waited_for(self):
		self.save_login()
		self.pool.login_answers = [self.STALE]
		pages = [
			{"url": "https://example.com/login", "title": "x", "text": ""},
			{"url": "https://example.com/login", "title": "x", "text": self.FORM},
		]
		orig = self.pool.page
		with patch.object(computer, "_snapshot", side_effect=pages):
			out = self.ok(self.sign_in())
		self.pool.page = orig
		self.assertTrue(out["ok"])
		self.assertEqual(self.pool.logins[-1]["password_ref"], "e6")

	def test_the_password_never_reaches_the_model_on_a_retry(self):
		self.save_login()
		self.pool.login_answers = [self.STALE]
		self.pool.page = {"url": "https://example.com/login", "title": "x", "text": self.FORM}
		self.assertNotIn(CANARY, str(self.ok(self.sign_in())))

	def test_look_right_after_a_sign_in_shows_no_typed_value(self):
		self.save_login()
		self.ok(self.sign_in())
		self.pool.page = {
			"url": "https://example.com/home",
			"title": "Home",
			"text": f'[e1] textbox "User" value="alice" [e2] password value={CANARY} [e3] Welcome',
		}
		out = self.ok(self.call("computer_look", self.key))
		self.assertNotIn(CANARY, str(out))
		self.assertNotIn('value="alice"', out["text"])
		self.assertIn("[e3] Welcome", out["text"])
		# The user name is not a secret: plain page text keeps it.
		self.assertIn('"User"', out["text"])
		# A click or a page load in the same seconds is cleaned the same way.
		self.pool.login_answer = None
		self.pool.page = {"url": f"https://example.com/?p={CANARY}", "title": f"Hi {CANARY}", "text": ""}
		self.assertNotIn(CANARY, str(self.call("computer_browse", self.key, url="https://example.com/next")))

	def test_a_page_without_https_is_refused(self):
		self.save_login()
		self.pool.page_url = "http://example.com/login"
		self.assertEqual(self.ok(self.sign_in())["message"], computer.LOGIN_NOT_SECURE)
		self.assertEqual(self.pool.logins, [])

	def test_a_shared_person_is_asked_and_never_gets_the_owners_login(self):
		self.save_login(person=OWNER)
		self.share(self.agent_row, OTHER)
		theirs = self.thread(self.agent_row, OTHER)
		self.ok(self.call("computer_open", theirs))
		self.assertTrue(_parked(self.sign_in(key=theirs)))
		self.assertEqual(self.pool.logins, [])

	def test_a_crash_after_typing_leaves_no_password_in_the_trace(self):
		self.save_login()
		_agent_run_ctx.set_session_key(self.key)
		self.addCleanup(_agent_run_ctx.clear_session_key)
		trace = ""
		with (
			patch.dict(frappe.conf, {"developer_mode": 1}),
			patch.object(site_logins, "touch", side_effect=RuntimeError("boom")),
			_as(OWNER),
		):
			try:
				computer.login("e1", "e2")
			except RuntimeError:
				trace = frappe.get_traceback(with_context=True)
		self.assertIn("boom", trace)
		self.assertEqual(self.pool.logins[-1]["password"], CANARY)
		self.assertNotIn(CANARY, trace)


class TestSignInConsent(_SignInBase):
	"""B4 of the saved logins review: a login is used only by the agents the person allowed,
	and every sign-in asks the person in the app first, unless they ticked "Do not ask
	again" on an earlier card for that login and agent. Nothing else can say yes."""

	def card_of(self, token) -> dict:
		import json

		preview = frappe.db.get_value("Jarvis Pending Action", token, "preview")
		return (json.loads(preview) if isinstance(preview, str) else preview or {}).get("card") or {}

	def yes(self, token, user=OWNER, remember=0):
		with _as(user):
			return data(api_computer.confirm_site_login(token, conversation=self.conv, remember=remember))

	def test_a_saved_login_asks_first_and_only_the_persons_yes_types_it(self):
		from jarvis.chat import pending_actions
		from jarvis.chat.actions_api import _confirm_core, confirm_tool

		self.save_login(ask=True)
		token, sealed, parked = self.park()
		self.assertEqual(sealed["kind"], computer.KIND_CONSENT)
		self.assertEqual(
			parked["data"]["preview"]["note"], computer.LOGIN_CONSENT_WAIT.format(host="example.com")
		)
		card = computer.login_card(sealed)
		self.assertEqual(
			(card["kind"], card["host"], card["username"], card["origin"]),
			("login_consent", "example.com", "alice", "https://example.com"),
		)
		self.assertEqual(card["headline"], "Sign in to example.com as alice?")
		self.assertEqual(self.pool.logins, [])
		with _as(OWNER):
			for run in (
				lambda: confirm_tool(token),
				lambda: _confirm_core(token, self.conv),
				lambda: _confirm_core(token, self.conv, batch=True, batch_id="b1"),
				lambda: pending_actions.execute(token, conversation=self.conv),
			):
				self.assertFalse(run().get("ok"))
				self.assertEqual(frappe.db.get_value("Jarvis Pending Action", token, "status"), "Pending")
		self.assertEqual(self.pool.logins, [])
		self.assertTrue(self.yes(token)["continued"])
		self.assertEqual(len(self.pool.logins), 1)
		self.assertEqual(self.pool.logins[0]["password"], CANARY)
		self.assertNotIn(CANARY, self.everything_stored())
		# No "do not ask again": the next sign-in asks again.
		self.assertTrue(_parked(self.sign_in()))
		self.assertEqual(len(self.pool.logins), 1)

	def test_signed_in_by_hand_closes_the_card_and_never_says_declined(self):
		self.share(self.agent_row, OTHER)
		note = "the person says they signed in to example.com by hand in the computer"
		# A request card first (no saved login), then a consent card.
		for kind in ("request", "consent"):
			with self.subTest(kind=kind):
				if kind == "consent":
					self.save_login(ask=True)
				token = self.park()[0]
				with _as(OTHER), self.assertRaises(frappe.PermissionError):
					api_computer.signed_in_by_hand(token)
				frappe.db.set_value("Jarvis Conversation", self.conv, "pending_agent_notes", None)
				with _as(OWNER):
					self.assertTrue(api_computer.signed_in_by_hand(token, conversation=self.conv)["ok"])
				self.assertEqual(frappe.db.get_value("Jarvis Pending Action", token, "status"), "Discarded")
				queued = frappe.db.get_value("Jarvis Conversation", self.conv, "pending_agent_notes")
				self.assertIn(note, queued)
				self.assertNotIn("declined the pending action", queued)
		self.assertEqual(self.pool.logins, [])
		# A pay card is not a sign-in card.
		self.pool.page = dict(TestPayApproval.CHECKOUT)
		pay = {"action": "pay", "ref": "e9", "amount": "Rs 2,499.00", "what": "2 items"}
		self.assertTrue(_parked(self.call("computer_act", self.key, persist=False, **pay)))
		with _as(OWNER), self.assertRaises(frappe.PermissionError):
			api_computer.signed_in_by_hand(self.last_token)
		self.assertEqual(frappe.db.get_value("Jarvis Pending Action", self.last_token, "status"), "Pending")

	def test_do_not_ask_again_comes_only_from_the_persons_card_and_can_be_undone(self):
		saved = self.save_login(ask=True)
		token = self.park()[0]
		self.yes(token, remember=1)
		self.assertTrue(site_logins.no_ask(saved["name"], self.agent_row.name))
		self.calm()
		self.assertEqual(self.ok(self.sign_in())["signed_in_as"], "alice")
		with _as(OWNER):
			row = data(api_computer.ask_before_sign_in(self.agent_row.name, saved["name"]))
		self.assertEqual((row["allowed"], row["no_ask"]), (True, False))
		self.calm()
		self.assertTrue(_parked(self.sign_in()))

	def test_nobody_but_the_person_answers_and_no_tool_call_can(self):
		from jarvis.tools import registry

		self.save_login(ask=True)
		token = self.park()[0]
		self.share(self.agent_row, OTHER)
		with self.assertRaises(frappe.PermissionError):
			self.yes(token, user=OTHER)
		with (
			patch.object(registry, "in_tool_dispatch", return_value=True),
			self.assertRaises(frappe.PermissionError),
		):
			self.yes(token)
		with patch.object(registry, "in_tool_dispatch", return_value=True), _as(OWNER):
			for run in (
				lambda: api_computer.allow_site_login(self.agent_row.name, "x"),
				lambda: api_computer.ask_before_sign_in(self.agent_row.name, "x"),
			):
				with self.assertRaises(frappe.PermissionError):
					run()
		self.assertEqual(self.pool.logins, [])

	def run_sealed(self, sealed, **change):
		"""The executor's call of a sealed card, inside the card's own answer (the flag set)."""
		keys = (
			"action",
			"username_ref",
			"password_ref",
			"submit",
			"host",
			"agent",
			"conversation",
			"seal",
			"kind",
			"login_name",
			"card_id",
			"lease",
			"parked_at",
		)
		args = {k: {**sealed, **change}.get(k) for k in keys}
		frappe.flags.jarvis_login_card_save = "a-card"
		try:
			with _as(OWNER):
				return computer.act(**args)
		except (frappe.PermissionError, PermissionDeniedError) as exc:
			return {"done": False, "message": str(exc)}
		finally:
			frappe.flags.jarvis_login_card_save = None

	def test_a_forged_or_changed_seal_types_nothing(self):
		self.save_login(ask=True)
		_token, sealed, _parked_result = self.park()
		for change in (
			{"host": "evil.test"},
			{"login_name": "other"},
			{"seal": "0" * 64},
			{"kind": "request"},
			{"card_id": "another"},
			{"lease": "another-lease"},
			{"parked_at": sealed["parked_at"] + 1},
		):
			with self.subTest(change=change):
				self.assertNotEqual(self.run_sealed(sealed, **change).get("ok"), True)
		self.assertEqual(self.pool.logins, [])

	def test_the_model_can_never_send_a_seal(self):
		self.save_login(ask=True)
		_token, sealed, _parked_result = self.park()
		keys = (
			"seal",
			"kind",
			"login_name",
			"card_id",
			"lease",
			"parked_at",
			"host",
			"agent",
			"conversation",
		)
		out = self.ok(self.sign_in(**{k: sealed[k] for k in keys}))
		self.assertEqual(out["message"], computer.LOGIN_ASK_FIRST)
		self.assertEqual(self.pool.logins, [])

	def test_a_used_card_cannot_be_replayed(self):
		self.save_login(ask=True)
		token, sealed, _parked_result = self.park()
		self.assertTrue(self.yes(token)["continued"])
		self.assertEqual(len(self.pool.logins), 1)
		# The same sealed call again (a replay of the executed card): its id is used up.
		self.assertEqual(self.run_sealed(sealed)["message"], computer.LOGIN_CARD_OLD)
		self.assertEqual(len(self.pool.logins), 1)

	def test_a_card_for_host_a_never_types_on_host_b(self):
		self.save_login(ask=True)
		self.save_login(ask=True, host="other.example.com")
		token, _sealed, _parked_result = self.park()
		self.pool.page_url = "https://other.example.com/login"
		self.yes(token)
		self.assertEqual(self.pool.logins, [])

	def test_a_card_from_before_the_computer_was_opened_again_types_nothing(self):
		self.save_login(ask=True)
		_token, sealed, _parked_result = self.park()
		self.assertEqual(self.run_sealed(sealed, lease="old-lease")["message"], computer.CONFIRM_AGAIN)
		frappe.db.set_value(SESSION, {"agent": self.agent_row.name, "person": OWNER}, "lease", "new-lease")
		self.assertEqual(self.run_sealed(sealed)["message"], computer.LOGIN_CARD_OLD)
		self.assertEqual(self.pool.logins, [])

	def test_an_old_card_types_nothing(self):
		self.save_login(ask=True)
		_token, sealed, _parked_result = self.park()
		with patch.object(computer.time, "time", return_value=time.time() + computer.LOGIN_CARD_TTL_S + 5):
			self.assertEqual(self.run_sealed(sealed)["message"], computer.LOGIN_CARD_OLD)
		self.assertEqual(self.pool.logins, [])

	def test_a_page_that_moved_before_the_yes_gets_nothing(self):
		self.save_login(ask=True)
		token = self.park()[0]
		self.pool.page_url = "https://example.com.evil.net/login"
		self.yes(token)
		self.assertEqual(self.pool.logins, [])

	def test_a_login_is_used_only_by_the_agents_the_person_allowed(self):
		other = self.agent(agent_name="Second", computer_sites="example.com")
		key = self.thread(other)
		self.ok(self.call("computer_open", key))
		saved = self.save_login()  # allowed (without asking) for the first agent only
		token, sealed, _parked_result = self.park(key)
		self.assertEqual(sealed["kind"], computer.KIND_REQUEST)
		self.assertEqual(self.pool.logins, [])
		with _as(OWNER):
			from jarvis.chat.actions_api import dismiss_tool

			dismiss_tool(token)
			mine = data(api_computer.list_site_logins(other.name))
			self.assertEqual((mine[0]["allowed"], mine[0]["no_ask"]), (False, False))
			row = data(api_computer.allow_site_login(other.name, saved["name"]))
		self.assertEqual((row["allowed"], row["no_ask"]), (True, False))
		# Allowed now, and still asked first on that agent.
		self.calm()
		_token, sealed, _parked_result = self.park(key)
		self.assertEqual(sealed["kind"], computer.KIND_CONSENT)
		self.assertEqual(self.pool.logins, [])

	def test_a_login_saved_before_the_rule_has_no_agent(self):
		site_logins.save(OWNER, "example.com", "alice", CANARY)
		_token, sealed, _parked_result = self.park()
		self.assertEqual(sealed["kind"], computer.KIND_REQUEST)
		self.assertEqual(self.pool.logins, [])

	def test_a_shared_agents_owner_cannot_pre_approve_for_the_person(self):
		self.share(self.agent_row, OTHER)
		self.save_login(person=OWNER)  # the owner's own, without asking
		theirs = _ready_login(self.agent_row.name, person=OTHER, ask=True)
		with _as(OWNER), self.assertRaises(frappe.DoesNotExistError):
			site_logins.set_no_ask(OWNER, theirs["name"], self.agent_row.name, True)
		key = self.thread(self.agent_row, OTHER)
		self.ok(self.call("computer_open", key))
		self.assertTrue(_parked(self.sign_in(key=key)))
		self.assertEqual(self.pool.logins, [])

	def test_saving_needs_an_agent_the_person_may_use(self):
		stranger = self.agent(agent_name="Private", owner=OTHER)
		with _as(OWNER):
			for kw in ({}, {"agent": stranger.name}):
				with self.subTest(kw=kw), self.assertRaises(frappe.PermissionError):
					api_computer.save_site_login(host="example.com", username="z", password=CANARY, **kw)
		self.assertFalse(frappe.db.exists(LOGIN, {"username": "z"}))

	def test_an_admin_acting_as_the_person_cannot_save_allow_or_say_yes(self):
		saved = self.save_login(ask=True)
		token = self.park()[0]
		acting = frappe._dict(impersonated_by="Administrator")
		for run in (
			lambda: api_computer.confirm_site_login(token, conversation=self.conv),
			lambda: api_computer.allow_site_login(self.agent_row.name, saved["name"]),
			lambda: api_computer.save_site_login(
				host="example.com", username="x", password=CANARY, agent=self.agent_row.name
			),
		):
			with _as(OWNER), patch.dict(frappe.local.session, {"data": acting}):
				with self.assertRaises(frappe.PermissionError):
					run()
		self.assertEqual(self.pool.logins, [])
		self.assertEqual(frappe.db.get_value("Jarvis Pending Action", token, "status"), "Pending")

	def test_deleting_the_agent_or_the_login_drops_its_grants(self):
		saved = self.save_login()
		site_logins.delete_for_agent(self.agent_row.name)
		self.assertFalse(frappe.db.exists(site_logins.GRANT, {"login": saved["name"]}))
		saved = self.save_login()
		site_logins.delete(OWNER, saved["name"])
		self.assertFalse(frappe.db.exists(site_logins.GRANT, {"login": saved["name"]}))


class TestPayApproval(_SignInBase):
	"""The final pay click: ``computer_act`` action ``pay`` parks a sealed card and clicks
	nothing; only the person's own Pay press makes the click, once, on the same box, host,
	page and button. A plain click on a pay-looking button is refused."""

	CHECKOUT = {
		"url": "https://example.com/checkout?x=1",
		"title": "Checkout",
		"text": '[e2] button "Add to cart"\n[e9] button "Place order"\n[e4] link "Help"',
	}

	def setUp(self):
		super().setUp()
		self.pool.page = dict(self.CHECKOUT)

	def pay(self, key=None, **extra):
		args = {
			"action": "pay",
			"ref": "e9",
			"amount": "Rs 2,499.00",
			"what": "2 items from example.com",
			**extra,
		}
		return self.call("computer_act", key or self.key, persist=False, **args)

	def clicks(self):
		return [
			c for c in self.pool.calls if c[1].endswith("/browser") and (c[2] or {}).get("action") == "click"
		]

	def park_pay(self, key=None, **extra):
		from jarvis.chat import confirm_card as cards

		with patch.object(cards, "build_card", wraps=cards.build_card) as built:
			parked = self.pay(key=key, **extra)
		self.assertTrue(_parked(parked), parked)
		sealed = next(c.args for c in built.call_args_list if c.args[0] == "computer_act")[1]
		return self.last_token, sealed, parked

	def yes(self, token, user=OWNER):
		with _as(user):
			return data(api_computer.confirm_pay(token, conversation=self.conv))

	def run_sealed(self, sealed, **change):
		keys = (
			"action", "ref", "amount", "what", "host", "agent", "conversation", "seal", "kind",
			"card_id", "lease", "parked_at", "page_url", "target",
		)  # fmt: skip
		args = {k: {**sealed, **change}.get(k) for k in keys}
		frappe.flags.jarvis_login_card_save = "a-card"
		try:
			with _as(OWNER):
				return computer.act(**args)
		except (frappe.PermissionError, PermissionDeniedError) as exc:
			return {"done": False, "message": str(exc)}
		finally:
			frappe.flags.jarvis_login_card_save = None

	def test_a_click_on_a_pay_button_is_refused_and_add_to_cart_is_allowed(self):
		refused = self.ok(self.call("computer_act", self.key, action="click", ref="e9"))
		self.assertEqual(refused["message"], computer.PAY_BUTTON_REFUSED)
		self.assertEqual(self.clicks(), [])
		self.assertTrue(self.ok(self.call("computer_act", self.key, action="click", ref="e2"))["ok"])
		self.assertEqual(len(self.clicks()), 1)

	def test_a_quote_in_the_name_does_not_hide_a_pay_button(self):
		self.pool.page = {**self.CHECKOUT, "text": '[e9] button "Ok" Place order"'}
		refused = self.ok(self.call("computer_act", self.key, action="click", ref="e9"))
		self.assertEqual(refused["message"], computer.PAY_BUTTON_REFUSED)
		self.assertEqual(self.clicks(), [])

	def test_a_mark_in_page_text_does_not_hide_a_pay_button(self):
		self.pool.page = {**self.CHECKOUT, "text": 'Note: press [e9] when done\n[e9] button "Place order"'}
		refused = self.ok(self.call("computer_act", self.key, action="click", ref="e9"))
		self.assertEqual(refused["message"], computer.PAY_BUTTON_REFUSED)
		self.assertEqual(self.clicks(), [])

	def test_an_invisible_character_does_not_hide_a_pay_button(self):
		self.pool.page = {**self.CHECKOUT, "text": '[e9] button "Pl\u00adace or\u200bder"'}
		refused = self.ok(self.call("computer_act", self.key, action="click", ref="e9"))
		self.assertEqual(refused["message"], computer.PAY_BUTTON_REFUSED)
		self.assertEqual(self.clicks(), [])

	def test_a_mark_after_other_text_is_still_checked(self):
		self.pool.page = {**self.CHECKOUT, "text": '- item [e9] button "Place order"'}
		refused = self.ok(self.call("computer_act", self.key, action="click", ref="e9"))
		self.assertEqual(refused["message"], computer.PAY_BUTTON_REFUSED)
		self.assertEqual(self.clicks(), [])

	def test_a_click_is_refused_when_the_page_cannot_be_read(self):
		# Catches the guard failing open when the snapshot call breaks (live bug 12-16).
		with patch.object(computer, "_snapshot", side_effect=RuntimeError("pool down")):
			refused = self.ok(self.call("computer_act", self.key, action="click", ref="e9"))
		self.assertEqual(refused["message"], computer.PAY_GUARD_UNREADABLE)
		self.assertEqual(self.clicks(), [])

	def test_enter_is_refused_on_a_page_with_a_pay_button(self):
		# Catches Enter pressing a focused "Place order" (or submitting the checkout form) unasked.
		for key in ("Enter", "Space", "Shift+Enter", "Enter+Shift", "Numpad Enter"):
			refused = self.ok(self.call("computer_act", self.key, action="press", key=key))
			self.assertEqual(refused["message"], computer.PAY_KEY_REFUSED)
		self.assertNotIn(
			"press", [c[2].get("action") for c in self.pool.calls if c[1].endswith("/browser") and c[2]]
		)

	def test_enter_is_refused_when_the_pay_control_is_a_link(self):
		self.pool.page = {**self.CHECKOUT, "text": '[e5] textbox "Search"\n[e7] link "Place your order"'}
		refused = self.ok(self.call("computer_act", self.key, action="press", key="Enter"))
		self.assertEqual(refused["message"], computer.PAY_KEY_REFUSED)

	def test_enter_goes_on_without_a_pay_button_and_other_keys_always(self):
		self.assertTrue(self.ok(self.call("computer_act", self.key, action="press", key="Tab"))["ok"])
		self.pool.page = {**self.CHECKOUT, "text": '[e2] button "Add to cart"\n[e5] textbox "Search"'}
		self.assertTrue(self.ok(self.call("computer_act", self.key, action="press", key="Enter"))["ok"])

	def test_a_click_goes_on_when_the_name_cannot_be_read(self):
		self.pool.page = {**self.CHECKOUT, "text": "no marks here"}
		self.assertTrue(self.ok(self.call("computer_act", self.key, action="click", ref="e9"))["ok"])

	def test_pay_parks_a_card_of_page_data_and_clicks_nothing(self):
		token, sealed, parked = self.park_pay(amount="<b>Rs 1</b>")
		self.assertEqual(parked["data"]["preview"]["note"], computer.PAY_WAIT)
		self.assertEqual(self.clicks(), [])
		card = computer.pay_card(sealed)
		self.assertEqual(
			(card["kind"], card["headline"], card["host"], card["button"], card["page_title_untrusted"]),
			("pay_approval", "Approve payment", "example.com", "Place order", "Example"),
		)
		self.assertEqual(card["agent_says"], "2 items from example.com, Rs 1")
		self.assertNotIn("warning", card)
		self.assertEqual(sealed["page_url"], "https://example.com/checkout")
		from jarvis.chat.actions_api import _confirm_core, confirm_tool

		with _as(OWNER):
			for run in (lambda: confirm_tool(token), lambda: _confirm_core(token, self.conv)):
				self.assertFalse(run().get("ok"))
		self.assertEqual(frappe.db.get_value("Jarvis Pending Action", token, "status"), "Pending")
		self.assertEqual(self.clicks(), [])
		self.assertFalse(_parked(self.pay()))

	def test_a_button_that_is_not_a_pay_button_still_parks_with_a_warning(self):
		_token, sealed, _parked_result = self.park_pay(ref="e2")
		self.assertEqual(computer.pay_card(sealed)["warning"], computer.PAY_NOT_PAYMENT)

	def test_amount_and_what_are_capped_and_a_missing_ref_is_refused(self):
		_token, sealed, _p = self.park_pay(amount="9" * 90, what="w" * 400)
		self.assertEqual((len(sealed["amount"]), len(sealed["what"])), (40, 120))
		self.assertFalse(_parked(self.pay(ref="e77")))

	def test_other_actions_are_blocked_while_the_card_waits_but_look_is_not(self):
		self.park_pay()
		for args in ({"action": "click", "ref": "e2"}, {"action": "type", "ref": "e2", "text": "x"}):
			self.assertEqual(
				self.ok(self.call("computer_act", self.key, **args))["message"], computer.PAY_WAITING
			)
		self.assertEqual(
			self.ok(self.call("computer_browse", self.key, url="https://example.com/"))["message"],
			computer.PAY_WAITING,
		)
		self.ok(self.call("computer_look", self.key))
		self.assertEqual(self.clicks(), [])

	def test_the_persons_pay_clicks_the_sealed_ref_once(self):
		token = self.park_pay()[0]
		self.assertTrue(self.yes(token)["continued"])
		clicks = self.clicks()
		self.assertEqual(len(clicks), 1)
		self.assertEqual(clicks[0][2], {"action": "click", "ref": "e9"})
		with self.assertRaises(frappe.PermissionError):
			self.yes(token)
		self.assertEqual(len(self.clicks()), 1)

	def test_another_user_cannot_pay_it(self):
		token = self.park_pay()[0]
		self.share(self.agent_row, OTHER)
		with self.assertRaises(frappe.PermissionError):
			self.yes(token, user=OTHER)
		self.assertEqual(self.clicks(), [])

	def test_a_login_card_is_not_a_pay_card_and_the_reverse(self):
		self.save_login(ask=True)
		pay_token = self.park_pay()[0]
		with _as(OWNER), self.assertRaises(frappe.PermissionError):
			api_computer.confirm_site_login(pay_token, conversation=self.conv)
		self.assertEqual(self.clicks(), [])

	def test_a_changed_page_button_host_or_box_refuses_and_says_why(self):
		_token, sealed, _p = self.park_pay()
		for change in (
			{"ref": "e1"},
			{"amount": "Rs 1.00"},
			{"host": "evil.test"},
			{"seal": "0" * 64},
			{"target": "|pay"},
		):
			with self.subTest(change=change):
				self.assertFalse(self.run_sealed(sealed, **change).get("clicked"))
		self.assertEqual(self.clicks(), [])
		self.pool.page = {**self.CHECKOUT, "url": "https://example.com/other"}
		self.assertEqual(self.run_sealed(sealed)["message"], computer.PAY_PAGE_CHANGED)
		self.pool.page = {**self.CHECKOUT, "text": '[e9] button "Cancel order"'}
		self.assertEqual(self.run_sealed(sealed)["message"], computer.PAY_PAGE_CHANGED)
		self.pool.page = dict(self.CHECKOUT)
		self.pool.page_url = "https://evil.test/"
		self.assertEqual(self.run_sealed(sealed)["message"], computer.SITE_NOT_LISTED)
		self.pool.page_url = "https://example.com/"
		row = computer._live(self.agent_row.name, OWNER)
		frappe.db.set_value(SESSION, row.name, "lease", "another-lease")
		self.assertEqual(self.run_sealed(sealed)["message"], computer.PAY_CARD_OLD)
		self.assertEqual(self.clicks(), [])

	def test_a_late_answer_clicks_nothing_and_a_good_one_clicks_once(self):
		import time
		from types import SimpleNamespace

		_token, sealed, _p = self.park_pay()
		late = SimpleNamespace(
			time=lambda: sealed["parked_at"] + computer.PAY_CARD_TTL_S + 5, monotonic=time.monotonic
		)
		with patch.object(computer, "time", late):
			self.assertEqual(self.run_sealed(sealed)["message"], computer.PAY_CARD_OLD)
		self.assertEqual(self.clicks(), [])
		self.assertTrue(self.run_sealed(sealed).get("clicked"))
		self.assertEqual(len(self.clicks()), 1)

	def test_a_model_call_with_a_made_up_seal_clicks_nothing(self):
		answer = self.pay(seal="x" * 64, kind="pay", host="example.com", card_id="c", lease="l", parked_at=1)
		self.assertEqual(self.clicks(), [])
		self.assertFalse(_parked(answer))

	def test_not_now_cancels_and_nothing_is_clicked(self):
		from jarvis.chat.actions_api import dismiss_tool

		token = self.park_pay()[0]
		with _as(OWNER):
			dismiss_tool(token, self.conv)
		self.assertEqual(self.clicks(), [])
		with self.assertRaises(frappe.PermissionError):
			self.yes(token)
		self.assertEqual(self.clicks(), [])


class TestBoxRoundThree(ComputerCase):
	"""Pool round 3: the person can close the browser window; upload is a normal page action."""

	def setUp(self):
		super().setUp()
		self.agent_row = self.agent(computer_sites="example.com")
		self.key = self.thread(self.agent_row)
		self.ok(self.call("computer_open", self.key))
		self.lease = next(iter(self.pool.leases))

	def act(self, **args):
		return self.ok(self.call("computer_act", self.key, **args))

	def failed_rows(self):
		return frappe.get_all(ACTION, filters={"person": OWNER, "ok": 0}, pluck="action")

	def browser_calls(self):
		return [c for c in self.pool.calls if c[1].endswith("/browser")]

	# (a) the window state
	def test_the_status_passes_the_browser_state_and_a_closed_one_is_normal(self):
		with _as(OWNER):
			self.assertEqual(data(api_computer.get_computer(self.agent_row.name))["browser"], "open")
			self.pool.browser_state = "closed"
			view = data(api_computer.get_computer(self.agent_row.name))
		self.assertEqual((view["state"], view["browser"], view["can_watch"]), ("ready", "closed", True))
		self.assertEqual(view["control"], "agent")
		self.assertEqual(len(self.live_rows(self.agent_row)), 1)

	def test_the_view_has_a_browser_value_when_off_or_closed(self):
		self.ok(self.call("computer_close", self.key))
		with _as(OWNER):
			view = data(api_computer.get_computer(self.agent_row.name))
		self.assertEqual((view["state"], view["browser"]), ("closed", ""))
		self.switch(False)
		with _as(OWNER):
			view = data(api_computer.get_computer(self.agent_row.name))
		self.assertEqual((view["state"], view["browser"]), ("off", ""))

	# (b) browser_reopened
	def test_a_reopened_browser_is_told_to_the_model_on_browse_look_and_act(self):
		note = "The browser was closed and I opened it again."
		self.pool.reopened = True
		out = self.ok(self.call("computer_browse", self.key, url="https://example.com"))
		self.assertIn(note, out["note"])
		self.pool.reopened = True
		out = self.ok(self.call("computer_look", self.key))
		self.assertIn(note, out["note"])
		self.assertIn("data from the website", out["note"])  # the page-is-data note stays
		self.pool.act_extra = {"browser_reopened": True}
		self.assertEqual(self.act(action="click", ref="e1")["note"], note)
		self.pool.act_extra = {}
		self.assertNotIn("note", self.act(action="click", ref="e1"))
		self.assertEqual(self.failed_rows(), [])

	# (c) 409 browser_restarted
	def test_a_restarted_browser_is_a_plain_sentence_not_a_failure(self):
		sentence = "The browser was closed. I opened it again; look at the page and try once more."
		self.pool.browser_error = (409, "browser_restarted")
		for args in (
			{"action": "click", "ref": "e1"},
			{"action": "type", "ref": "e1", "text": "hello"},
			{"action": "press", "key": "Enter"},
		):
			with self.subTest(action=args["action"]):
				out = self.act(**args)
				self.assertEqual(out["message"], sentence)
				self.assertNotIn("closed", out)
		self.assertEqual(self.failed_rows(), [])
		# what never ran leaves no row at all, as a refusal because the person holds control
		self.assertEqual(frappe.get_all(ACTION, filters={"person": OWNER, "action": "act"}), [])
		self.assertEqual(len(self.live_rows(self.agent_row)), 1)
		self.assertEqual(computer.BROWSER_RESTARTED, sentence)
		self.assertFalse(set(sentence) & {chr(0x2013), chr(0x2014)})

	def test_a_restarted_browser_never_pauses_or_counts_against_a_sign_in(self):
		_ready_login(self.agent_row.name)
		self.pool.browser_error = (409, "browser_restarted")
		for _ in range(computer.LOGIN_ATTEMPTS_PER_HOUR + 1):
			out = self.act(action="login", username_ref="e1", password_ref="e2")
			self.assertEqual(out["message"], computer.BROWSER_RESTARTED)
		self.assertEqual(self.pool.logins, [])
		self.assertEqual(self.failed_rows(), [])
		self.assertEqual(frappe.get_all(ACTION, filters={"person": OWNER, "action": "login"}), [])
		self.pool.browser_error = None
		self.assertTrue(self.act(action="login", username_ref="e1", password_ref="e2")["ok"])
		self.assertNotIn(CANARY, str(frappe.get_all(ACTION, fields=["*"])))

	def test_a_busy_browser_says_it_is_starting(self):
		self.pool.browser_error = (503, "browser_busy")
		out = self.act(action="click", ref="e1")
		self.assertEqual(out["message"], "The browser is starting. Try again in a moment.")
		self.assertEqual(len(self.live_rows(self.agent_row)), 1)
		_ready_login(self.agent_row.name)
		out = self.act(action="login", username_ref="e1", password_ref="e2")
		self.assertEqual(out["message"], computer.BROWSER_STARTING)
		self.pool.browser_error = None  # no login pause after a busy browser
		self.assertTrue(self.act(action="login", username_ref="e1", password_ref="e2")["ok"])

	def test_a_closed_browser_at_sign_in_says_so_and_costs_nothing(self):
		_ready_login(self.agent_row.name)
		self.pool.browser_state = "closed"
		cards = frappe.db.count("Jarvis Pending Action", {"tool": "computer_act"})
		for _ in range(computer.LOGIN_ATTEMPTS_PER_HOUR + 1):
			out = self.act(action="login", username_ref="e1", password_ref="e2")
			self.assertEqual(out["message"], computer.BROWSER_CLOSED)
		self.assertEqual(self.pool.logins, [])
		# no card was parked with an empty site, no failed or login row, no pause
		self.assertEqual(frappe.db.count("Jarvis Pending Action", {"tool": "computer_act"}), cards)
		self.assertEqual(self.failed_rows(), [])
		self.assertEqual(frappe.get_all(ACTION, filters={"person": OWNER, "action": "login"}), [])
		self.pool.browser_state = "open"
		self.assertTrue(self.act(action="login", username_ref="e1", password_ref="e2")["ok"])
		self.assertFalse(set(computer.BROWSER_CLOSED) & {chr(0x2013), chr(0x2014)})

	def test_a_reopened_browser_is_noted_on_a_screenshot_too(self):
		self.pool.reopened = True
		out = self.ok(self.call("computer_browse", self.key, url="https://example.com"))
		self.assertIn("opened it again", out["note"])
		shot = self.ok(self.call("computer_screenshot", self.key))
		self.assertNotIn("opened it again", shot["note"])

	# (e) upload
	def test_upload_sends_the_ref_and_the_path_and_is_an_act_row(self):
		out = self.act(action="upload", ref="e7", path="/work/uploads/cv.pdf")
		self.assertEqual((out["ok"], out["file"]), (True, "cv.pdf"))
		self.assertEqual(
			self.pool.uploads, [{"action": "upload", "ref": "e7", "path": "/work/uploads/cv.pdf"}]
		)
		row = frappe.get_all(ACTION, filters={"person": OWNER, "action": "act"}, fields=["ok", "target"])[-1]
		self.assertEqual(row.ok, 1)
		self.assertNotIn("/work", row.target)

	def test_upload_refuses_a_path_outside_the_uploads_folder_before_the_pool(self):
		seen = len(self.browser_calls())
		for path in (
			"/work/other/cv.pdf",
			"/work/uploads/../cv.pdf",
			"/work/uploads/sub/cv.pdf",
			"/work/uploads/",
			"/work/uploads",
			"/work/uploadsx/cv.pdf",
			"cv.pdf",
			"/work/uploads/cv\x00.pdf",
			"//work/uploads/cv.pdf",
			"",
		):
			with self.subTest(path=path):
				self.refused(self.call("computer_act", self.key, action="upload", ref="e7", path=path))
		self.refused(self.call("computer_act", self.key, action="upload", path="/work/uploads/cv.pdf"))
		self.assertEqual(len(self.browser_calls()), seen)

	def test_upload_answers_in_plain_sentences(self):
		for status, code, sentence in (
			(507, "upload_failed", "That file is too big to attach."),
			(400, "too_large", "That file is too big to attach."),
			(400, "not_a_file_input", computer.INVALID),
			(400, "path_outside_uploads", computer.INVALID),
			(400, "not_a_file", computer.INVALID),
			(503, "uploads_unavailable", computer.INVALID),
			(500, "boom", computer.INVALID),
		):
			with self.subTest(code=code):
				self.pool.browser_error = (status, code)
				out = self.act(action="upload", ref="e7", path="/work/uploads/cv.pdf")
				self.assertEqual((out["done"], out["message"]), (False, sentence))
				self.assertNotIn(code, str(out))
				self.assertEqual(len(self.live_rows(self.agent_row)), 1)

	def test_the_too_big_sentence_is_the_uploads_alone(self):
		self.pool.status_for["file"] = 507
		out = self.ok(self.call("computer_file", self.key, op="list", path="/work"))
		self.assertEqual(out["message"], computer.UNREACHABLE)
		self.assertNotIn("too big", str(out))

	def test_a_missing_file_is_not_a_closed_computer_but_a_gone_one_still_is(self):
		self.pool.browser_error = (404, "not_found")
		out = self.act(action="upload", ref="e7", path="/work/uploads/cv.pdf")
		self.assertEqual(out["message"], computer.INVALID)
		self.assertNotIn("closed", out)
		self.assertEqual(len(self.live_rows(self.agent_row)), 1)
		self.pool.status_for[None] = 404  # the status call: the computer is not there any more
		frappe.db.set_value(
			SESSION, {"agent": self.agent_row.name, "state": "ready"}, "started_at", "2026-01-01 00:00:00"
		)
		out = self.act(action="upload", ref="e7", path="/work/uploads/cv.pdf")
		self.assertEqual((out["message"], out["closed"]), (computer.GONE, True))
		self.assertEqual(self.live_rows(self.agent_row), [])

	def test_upload_is_one_of_the_actions_and_the_other_actions_are_unchanged(self):
		self.refused(self.call("computer_act", self.key, action="drag", ref="e1"))
		for args in ({"action": "click", "ref": "e1"}, {"action": "press", "key": "Enter"}):
			self.assertTrue(self.act(**args)["ok"])
		self.assertEqual(self.pool.uploads, [])

	# (f) the persona
	def test_the_persona_tells_the_model_how_to_attach_a_file(self):
		line = agent_persona.computer_line(frappe._dict(computer_sites_mode="list"))
		self.assertIn("/work/uploads", line)
		self.assertIn("Attach files from /work/uploads.", line)
		for word in ("computer_", chr(0x2014), chr(0x2013)):
			self.assertNotIn(word, line)


class TestSearchSite(ComputerCase):
	"""The operator picks the first search site per server (site config ``computer_search``)."""

	def line(self, value=None):
		conf = {} if value is None else {"computer_search": value}
		with patch.dict(frappe.conf, conf):
			if value is None:
				frappe.conf.pop("computer_search", None)
			return agent_persona.computer_line(frappe._dict(computer_sites_mode="list"))

	def test_bing_is_the_default(self):
		for value in (None, "bing", "BING ", "", "yahoo", 7):
			with self.subTest(value=value):
				line = self.line(value)
				self.assertIn("To research, open https://www.bing.com/search?q=...", line)
				self.assertNotIn("open https://www.google.com", line)
		self.assertEqual(computer.search_site(), "bing")

	def test_google_stays_selectable(self):
		line = self.line("google")
		self.assertIn("open https://www.google.com/search?q=", line)
		self.assertIn("robot check", line)
		self.assertIn("https://www.bing.com/search?q=", line)

	def test_bing_names_bing_first(self):
		line = self.line("bing")
		self.assertIn("To research, open https://www.bing.com/search?q=..., then open and read", line)
		self.assertIn("use https://www.google.com/search?q=...,", line)
		self.assertNotIn("open https://www.google.com", line)

	def test_duckduckgo_names_duckduckgo_only(self):
		line = self.line("duckduckgo")
		self.assertIn("To research, open https://duckduckgo.com/?q=...,", line)
		self.assertIn("use https://www.bing.com/search?q=...,", line)
		self.assertNotIn("google", line.lower())
		self.assertNotIn("open no other site", line)

	def test_the_value_is_read_from_site_config_and_falls_back_to_bing(self):
		for value, want in (
			("bing", "bing"),
			(" Bing ", "bing"),
			("duckduckgo", "duckduckgo"),
			("DuckDuckGo", "duckduckgo"),
			("google", "google"),
			("ecosia", "bing"),
			(None, "bing"),
			(["bing"], "bing"),
		):
			with self.subTest(value=value), patch.dict(frappe.conf, {"computer_search": value}):
				self.assertEqual(computer.search_site(), want)

	def test_a_new_value_reaches_the_agent_after_the_switch_function_runs(self):
		agent = self.agent()
		frappe.db.set_value(DOCTYPE, agent.name, "sync_status", "Synced")
		self.sync.reset_mock()
		frappe.conf["computer_search"] = "google"
		user_agent_sync.on_computer_switch_changed()
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "sync_status"), "Pending")
		self.sync.assert_called()
		with patch.object(user_agent_sync.card, "models_offered", return_value=[]):
			entry = next(e for e in user_agent_sync.build_payload() if e["id"] == agent.agent_id)
		self.assertIn("open https://www.google.com/search?q=", entry["body"])
		self.assertNotIn("open https://www.bing.com", entry["body"])


class TestComputerStepArgsEvent(ComputerCase):
	def _payload(self, tool, args):
		with (
			patch.object(api.frappe.db, "get_value", return_value=OWNER),
			patch("jarvis.chat.collaboration_realtime.is_shared", return_value=False),
			patch.object(api.frappe, "publish_realtime") as pub,
		):
			api.publish_computer_step_args(tool, args, "CONV-1", "call-1")
		self.assertEqual(pub.call_count, 1)
		self.assertEqual(pub.call_args.kwargs["user"], OWNER)
		return pub.call_args.args[1]

	def test_act_carries_the_action_but_never_the_typed_text_or_ref(self):
		payload = self._payload("computer_act", {"action": "type", "ref": "e94", "text": "secret123"})
		self.assertEqual(payload["kind"], "tool:args")
		self.assertEqual(payload["args"], {"action": "type"})
		self.assertNotIn("secret123", json.dumps(payload))
		self.assertNotIn("e94", json.dumps(payload))

	def test_browse_carries_only_the_host(self):
		payload = self._payload("computer_browse", {"url": "https://insider.frappe.cloud/app/timesheet?x=1"})
		self.assertEqual(payload["args"], {"host": "insider.frappe.cloud"})


class TestMoreMoves(_SignInBase):
	"""The moves the box added (click at x, y, scroll, select, tabs, ...) and ``steps``."""

	CHECKOUT = {
		"url": "https://example.com/checkout",
		"title": "Checkout",
		"text": '[e2] button "Add to cart"\n[e9] button "Place order"\n[f2e14] button "Pay now"',
	}

	def act(self, **args):
		return self.call("computer_act", self.key, **args)

	def box_calls(self, action=None):
		return [
			c
			for c in self.pool.calls
			if c[1].endswith("/browser") and (action is None or (c[2] or {}).get("action") == action)
		]

	def rows(self):
		return frappe.get_all(
			ACTION, filters={"action": "act"}, fields=["target", "ok"], order_by="creation asc"
		)

	def test_a_batch_writes_a_row_for_each_move_that_ran_and_none_for_the_rest(self):
		# Catches one row for the whole batch, or rows for the steps the box never ran.
		self.pool.batch_answer = {
			"ok": False,
			"ran": [
				{"action": "click", "ok": True},
				{"action": "select", "ok": False, "error": "option_not_found"},
			],
			"stopped": "error",
			"left": 1,
			"url": "https://example.com/",
			"title": "Example",
			"text": "[e1] Sign in",
		}
		steps = [
			{"action": "click", "ref": "e1"},
			{"action": "select", "ref": "e3", "option": "Blue"},
			{"action": "scroll", "direction": "down", "count": 2},
		]
		out = self.ok(self.act(action="steps", steps=steps))
		self.assertEqual([(r["target"], r["ok"]) for r in self.rows()], [("click e1", 1), ("select e3", 0)])
		self.assertEqual(out["stopped"], computer.OPTION_NOT_FOUND)
		self.assertEqual((out["left"], out["page"]), (1, "[e1] Sign in"))

	def test_a_page_question_in_a_batch_reaches_the_model_as_the_box_said_it(self):
		# Catches the question turned into "could not do that": the model then never asks the person.
		asked = "The page asked to confirm this step and I answered no."
		self.pool.batch_answer = {
			"ok": False,
			"ran": [{"action": "click", "ok": False, "error": asked}],
			"stopped": "question",
			"left": 1,
			"url": "https://example.com/",
			"title": "Example",
			"text": "[e1] Delete",
		}
		steps = [{"action": "click", "ref": "e1"}, {"action": "wait", "seconds": 1}]
		out = self.ok(self.act(action="steps", steps=steps))
		self.assertEqual((out["stopped"], out["ran"][0]["error"]), (asked, asked))

	def test_a_text_wait_refused_after_a_sign_in_reads_as_a_plain_sentence(self):
		# Catches the box's code (text_wait_off) reaching the model as a success or as raw text.
		self.pool.wait_answer = {
			"ok": False,
			"error": "text_wait_off",
			"url": "https://example.com/",
			"title": "x",
		}
		out = self.ok(self.act(action="wait", text="Welcome", seconds=3))
		self.assertEqual((out.get("done"), out.get("message")), (False, computer.TEXT_WAIT_OFF))

	def test_closing_the_only_tab_says_so_and_the_computer_stays(self):
		# Catches the box's 409 last_tab read as "the computer is not available" (the agent would give up).
		self.pool.browser_error = (409, "last_tab")
		out = self.ok(self.act(action="close_tab", index=1))
		self.assertEqual((out.get("done"), out.get("message")), (False, computer.LAST_TAB))

	def test_typed_text_of_a_step_is_in_no_audit_row(self):
		# Catches a row built from the box's own target, which can hold what was typed.
		self.pool.batch_answer = {
			"ok": True,
			"ran": [{"action": "type", "target": f"type e1 {CANARY}", "ok": True}],
			"stopped": None,
			"left": 0,
			"url": "https://example.com/",
			"title": "Example",
			"text": "[e1] Sign in",
		}
		out = self.ok(self.act(action="steps", steps=[{"action": "type", "ref": "e1", "text": CANARY}]))
		self.assertNotIn(CANARY, self.everything_stored())
		self.assertNotIn(CANARY, str(out))

	def test_a_batch_with_a_sign_in_or_pay_step_is_refused_before_the_pool(self):
		# Catches a login, upload or pay riding inside steps past its own gate.
		before = len(self.pool.calls)
		for step in ({"action": "login"}, {"action": "upload"}, {"action": "pay"}, {"action": "steps"}):
			self.refused(self.act(action="steps", steps=[{"action": "click", "ref": "e1"}, step]))
		self.refused(self.act(action="steps", steps=[]))
		self.refused(self.act(action="steps", steps=[{"action": "click", "ref": "e1"}] * 9))
		self.refused(self.act(action="steps", steps=[{"action": "click", "ref": "e1", "text": "x"}]))
		self.refused(self.act(action="click", ref="e1", steps=[{"action": "click", "ref": "e1"}]))
		self.assertEqual(len(self.pool.calls), before)

	def test_the_batch_page_is_cleaned_after_a_sign_in_like_look(self):
		# Catches a batch outline that skips the after-login hiding that ``look`` does.
		self.save_login()
		self.ok(self.sign_in())
		page = {"url": "https://example.com/", "title": "x", "text": f'[e2] textbox value="{CANARY}"'}
		self.pool.page = dict(page)
		self.pool.batch_answer = {"ok": True, "ran": [], "stopped": None, "left": 0, **page}
		looked = self.ok(self.call("computer_look", self.key))
		batch = self.ok(self.act(action="steps", steps=[{"action": "wait", "seconds": 1}]))
		self.assertNotIn(CANARY, str(batch))
		self.assertEqual(batch["page"], looked["text"])

	def test_a_box_that_is_too_old_reads_as_a_plain_sentence(self):
		# Catches the raw code reaching the model when the image does not know the move.
		self.pool.browser_error = (400, "bad_action")
		self.assertEqual(self.ok(self.act(action="scroll", direction="down"))["message"], computer.OLD_BOX)

	def test_a_click_spot_is_checked_before_the_pool(self):
		# Catches a negative, fractional or text spot going to the box.
		before = len(self.pool.calls)
		for x, y in ((-1, 5), (5, -1), (1.5, 2), ("5", 2), (True, 2), (5, None), (None, 5)):
			self.refused(self.act(action="click", x=x, y=y))
		self.assertEqual(len(self.pool.calls), before)

	def test_scroll_goes_to_the_box_as_amount_and_the_row_says_how_far(self):
		# Catches the site's ``count`` reaching the strict box under its own name.
		self.ok(self.act(action="scroll", direction="down", count=2))
		self.assertEqual(
			self.box_calls("scroll")[0][2], {"action": "scroll", "direction": "down", "amount": 2}
		)
		self.assertEqual(self.rows()[-1]["target"], "scroll down 2")

	def test_a_person_taking_control_during_the_steps_keeps_the_row_with_the_person(self):
		# Catches the call handing control back to the agent after the box stopped for the person.
		self.pool.batch_answer = {
			"ok": True,
			"ran": [],
			"stopped": "person_in_control",
			"left": 2,
			"url": "https://example.com/",
			"title": "Example",
			"text": "[e1] Sign in",
		}
		out = self.ok(self.act(action="steps", steps=[{"action": "click", "ref": "e1"}]))
		self.assertEqual(out["stopped"], computer.PERSON_IN_CONTROL)
		self.assertEqual(frappe.db.get_value(SESSION, self.live_rows(self.agent_row)[0], "control"), "person")
		self.assertEqual(self.rows(), [])

	def test_pay_guards_cover_every_new_move(self):
		# Catches a pay or submit slipping through a batch, a chord, a spot click or a frame ref.
		self.pool.page = dict(self.CHECKOUT)
		for args, sentence in (
			({"action": "click", "x": 10, "y": 20}, computer.PAY_POINT_REFUSED),
			({"action": "press", "key": "Ctrl+Enter"}, computer.PAY_KEY_REFUSED),
			({"action": "press", "key": "Alt+s"}, computer.PAY_KEY_REFUSED),  # a page shortcut
			({"action": "press", "key": "AltRight+s"}, computer.PAY_KEY_REFUSED),  # any spelling
			({"action": "press", "key": "Ctrl+M"}, computer.PAY_KEY_REFUSED),  # Enter to some pages
			({"action": "click", "ref": "f2e14"}, computer.PAY_BUTTON_REFUSED),
		):
			self.assertEqual(self.ok(self.act(**args))["message"], sentence, args)
		self.assertEqual(self.box_calls("click") + self.box_calls("press"), [])
		# Moving and selecting with Ctrl or Shift is no payment: it goes on, also on this page.
		for key in ("Shift+Tab", "Ctrl+A", "Ctrl+Shift+End"):
			self.ok(self.act(action="press", key=key))
		self.assertEqual(len(self.box_calls("press")), 3)
		# One refused step refuses the whole batch: nothing runs, not even the safe first step.
		for bad, sentence in (
			({"action": "press", "key": "Enter"}, computer.PAY_KEY_REFUSED),
			({"action": "click", "ref": "f2e14"}, computer.PAY_BUTTON_REFUSED),
		):
			steps = [{"action": "click", "ref": "e2"}, bad]
			self.assertEqual(self.ok(self.act(action="steps", steps=steps))["message"], sentence)
		self.assertEqual(self.box_calls("batch"), [])
		# A spot click inside steps is never allowed, whatever the page.
		self.pool.page = None
		self.refused(self.act(action="steps", steps=[{"action": "click", "x": 1, "y": 2}]))
		self.assertEqual(self.box_calls("batch"), [])
