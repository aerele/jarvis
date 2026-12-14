"""Computer fleet, the site's part (plan task P1, design section 9): admin decides whether the
site offers the computer and where each one runs; every call goes to the row's own host with
the row's own lease secret; admin hears of every close.

Admin and the host are faked (``FakeAdmin``, ``FakePool`` of ``test_agents_computer``); every
tool call goes through the real ``call_tool`` chain."""

from __future__ import annotations

import inspect
from unittest.mock import patch
from urllib.parse import urlsplit

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime
from frappe.utils.password import get_decrypted_password

from jarvis.agents import api_agents, api_computer, card, computer, computer_fleet, computer_keep
from jarvis.chat import user_agents
from jarvis.tests._user_agent_helpers import OWNER, _as
from jarvis.tests.test_agents_card import data
from jarvis.tests.test_agents_computer import POOL_URL, SESSION, ComputerCase
from jarvis.tests.test_agents_computer_keep import KeepCase
from jarvis.tests.test_api import _FakeRequest

REMOVED_KEYS = ("computer_pool_url", "computer_pool_token", "computer_view_base", "computer_enabled")
OTHER_HOST = "https://pool-b.test"


class TestAdminSwitch(FrappeTestCase):
	"""``computer_fleet.enabled`` itself: nothing of it is faked here but admin."""

	def setUp(self):
		super().setUp()
		self.addCleanup(self._clear)
		self._clear()
		self.jobs = []
		enqueue = patch("frappe.enqueue", side_effect=lambda method, **kw: self.jobs.append(method))
		enqueue.start()
		self.addCleanup(enqueue.stop)

	def _clear(self):
		cache = frappe.cache()
		for key in (computer_fleet.ENABLED_KEY, computer_fleet.LAST_KEY, computer_fleet.REFRESH_KEY):
			cache.delete_value(key)

	def test_admin_off_wins_over_an_old_site_config(self):
		# Breaks if the switch (or a pool address) is read from site config again.
		old = {
			"computer_enabled": 1,
			"computer_pool_url": "https://old-pool.test",
			"computer_pool_token": "old-token-0000000000",
			"computer_view_base": "/computer-view",
		}
		with patch.dict(frappe.conf, old), patch("jarvis.chat.user_agents.is_enabled", return_value=True):
			computer_fleet.note_connection({"computer": {"enabled": False}})
			self.assertFalse(computer_fleet.enabled())
			self.assertFalse(computer.available())
			computer_fleet.note_connection({"chat_readiness": "Ready"})  # an older admin: off
			self.assertFalse(computer_fleet.enabled())
			computer_fleet.note_connection({"computer": {"enabled": True}})
			self.assertTrue(computer.available())

	def test_an_admin_outage_keeps_the_last_answer_and_asks_once(self):
		# Breaks if a failed refresh switches the computer off (final saves would be skipped), if
		# a request path calls admin, or if every tick asks admin while it is down.
		computer_fleet.note_connection({"computer": {"enabled": True}})
		frappe.cache().delete_value(computer_fleet.ENABLED_KEY)  # the fresh answer is old now
		with patch("jarvis.admin_client.get_connection", side_effect=ConnectionError("down")) as conn:
			self.assertTrue(computer_fleet.enabled())
			self.assertEqual(conn.call_count, 0)
			computer_fleet.refresh()
			computer_fleet.refresh()
			self.assertTrue(computer_fleet.enabled())
		self.assertEqual(conn.call_count, 1)

	def test_a_stale_answer_is_read_again_through_get_connection(self):
		# Breaks if the tick's refresh does not take admin's new answer, or asks while it is fresh.
		def answer(**kw):
			payload = {"computer": {"enabled": True}}
			computer_fleet.note_connection(payload)
			return payload

		self.assertFalse(computer_fleet.enabled())  # admin never answered
		with patch("jarvis.admin_client.get_connection", side_effect=answer) as conn:
			computer_fleet.refresh()
			computer_fleet.refresh()
		self.assertTrue(computer_fleet.enabled())
		self.assertEqual(conn.call_count, 1)

	def test_a_change_of_admins_switch_pushes_the_agents_again(self):
		# Breaks if agents never gain or lose the computer tools when admin flips the switch.
		push = "jarvis.chat.user_agent_sync.on_computer_switch_changed"
		computer_fleet.note_connection({"computer": {"enabled": False}})  # first answer, off
		self.assertEqual(self.jobs, [])
		computer_fleet.note_connection({"computer": {"enabled": True}})
		computer_fleet.note_connection({"computer": {"enabled": True}})
		self.assertEqual(self.jobs, [push])
		computer_fleet.note_connection({"computer": {"enabled": False}})
		self.assertEqual(self.jobs, [push, push])


class FleetCase(ComputerCase):
	def setUp(self):
		super().setUp()
		self.agent_row = self.agent(computer_ask_first=0)
		self.key = self.thread(self.agent_row)

	def live(self):
		return frappe.db.get_value(
			SESSION,
			{"agent": self.agent_row.name, "person": OWNER, "state": "ready"},
			["name", "lease", "host_url", "placement", "kind", "close_pending"],
			as_dict=True,
		)

	def secret(self, row) -> str:
		return get_decrypted_password(SESSION, row.name, "lease_secret", raise_exception=False)


class TestOpenOnThePlacedHost(FleetCase):
	def test_open_places_then_acquires_with_the_ticket_and_keeps_host_and_secret(self):
		# Breaks if the body names a tenant or a person, the ticket is not the credential, or
		# the secret is stored in the row's column instead of encrypted.
		self.ok(self.call("computer_open", self.key))
		self.assertEqual(
			self.admin.places, [(computer_fleet.person_id(OWNER), self.agent_row.agent_id, "live", None)]
		)
		method, path, body, headers, _ = self.pool.calls[0]
		self.assertEqual((method, path), ("POST", "/v1/computer/acquire"))
		self.assertEqual(self.pool.urls[0], POOL_URL + "/v1/computer/acquire")
		self.assertEqual(set(body), {"files", "allow"})
		self.assertTrue(headers["Authorization"].startswith("Bearer tkt|"))
		row = self.live()
		self.assertEqual((row.host_url, row.placement, row.kind), (POOL_URL, "CL-00000001", "live"))
		self.assertEqual(self.secret(row), self.pool.secret_of(row.lease))
		column = frappe.db.get_value(SESSION, row.name, "lease_secret")
		self.assertNotEqual(column, self.pool.secret_of(row.lease))

	def test_every_later_call_sends_the_lease_secret_to_the_rows_host(self):
		# Breaks if a call goes to one fixed address, or with any credential but the row's.
		self.ok(self.call("computer_open", self.key))
		row = self.live()
		self.ok(self.call("computer_browse", self.key, url="https://example.com/"))
		self.ok(self.call("computer_look", self.key))
		for (_, _, _, headers, _), url in list(zip(self.pool.calls, self.pool.urls, strict=True))[1:]:
			self.assertEqual(headers["Authorization"], f"Bearer {self.pool.secret_of(row.lease)}")
			self.assertTrue(url.startswith(POOL_URL + "/v1/computer/" + row.lease))
		frappe.db.set_value(SESSION, row.name, "host_url", OTHER_HOST, update_modified=False)
		self.ok(self.call("computer_look", self.key))
		self.assertEqual(urlsplit(self.pool.urls[-1]).netloc, urlsplit(OTHER_HOST).netloc)

	def test_a_reopen_of_a_live_computer_keeps_its_box_and_secret(self):
		# Breaks if a reopen places again, acquires again, or closes the box.
		self.ok(self.call("computer_open", self.key))
		first = self.live()
		again = self.ok(self.call("computer_open", self.key))
		self.assertTrue(again["reused"])
		self.assertEqual(self.live(), first)
		self.assertEqual(len(self.admin.places), 1)
		self.assertEqual(self.pool.kinds().count("acquire"), 1)
		self.assertEqual(self.admin.closed, [])


class TestPlacementRefusals(FleetCase):
	def test_a_busy_or_silent_host_is_skipped_once_then_all_computers_are_busy(self):
		# Breaks if there is no second placement, the retry does not name the refused one, a
		# refused placement is not given back, or the sentence is not the plan's.
		for case in ("busy", "silent"):
			with self.subTest(case=case):
				self.admin.places.clear()
				self.admin.closed.clear()
				computer.clear_open_refusal(self.agent_row.name, OWNER)
				self.pool.status_for["acquire"] = 429
				self.pool.down = case == "silent"
				out = self.ok(self.call("computer_open", self.key))
				self.pool.down = False
				del self.pool.status_for["acquire"]
				self.assertEqual(out["message"], "All computers are busy. Try again soon.")
				self.assertIn("Do not open it again now", out["instruction"])
				(first, second) = self.admin.places
				self.assertEqual((first[3], second[3]), (None, "CL-00000001"))
				self.assertEqual(
					self.admin.closed,
					[("CL-00000001", "host_refused", 0), ("CL-00000002", "host_refused", 0)],
				)
				self.assertIsNone(self.live())

	def test_a_busy_first_host_and_a_free_second_one_opens(self):
		# Breaks if the second try reuses the first ticket or keeps the refused placement.
		real = self.pool.__call__
		refused = []

		def first_busy(method, url, body, headers, timeout):
			if urlsplit(url).path == "/v1/computer/acquire" and not refused:
				refused.append(url)
				self.pool.calls.append((method, urlsplit(url).path, body, headers, timeout))
				return 429, {"error": "busy"}
			return real(method, url, body, headers, timeout)

		with patch("jarvis.agents.computer._transport", side_effect=first_busy):
			self.ok(self.call("computer_open", self.key))
		self.assertEqual(self.live().placement, "CL-00000002")
		self.assertEqual(self.admin.closed, [("CL-00000001", "host_refused", 0)])
		tickets = [c[3]["Authorization"] for c in self.pool.calls if c[1] == "/v1/computer/acquire"]
		self.assertEqual(len(set(tickets)), 2)

	def test_the_tenant_limit_is_the_plans_sentence(self):
		# Breaks if admin's limit reaches the person as anything but the plan's sentence.
		self.admin.refusal = {"error": "tenant_limit", "retry_after_s": None}
		out = self.ok(self.call("computer_open", self.key))
		self.assertEqual(out["message"], "Your plan allows one computer at a time. Close the open one first.")
		self.assertEqual(self.pool.calls, [])

	def test_a_plain_http_host_is_refused_unless_developer_mode(self):
		# Breaks if a ticket is ever sent over plain http outside developer mode.
		self.admin.host_url = "http://pool.test"
		with patch.dict(frappe.conf, {"developer_mode": 0}):
			out = self.ok(self.call("computer_open", self.key))
		self.assertEqual(out["message"], computer.UNREACHABLE)
		self.assertEqual(self.pool.calls, [])
		self.assertEqual(self.admin.closed, [("CL-00000001", "open_failed", 0)])
		computer.clear_open_refusal(self.agent_row.name, OWNER)
		with patch.dict(frappe.conf, {"developer_mode": 1}):
			self.ok(self.call("computer_open", self.key))
			self.assertEqual(self.live().host_url, "http://pool.test")


class TestLostComputers(FleetCase):
	def test_a_401_or_404_on_a_live_row_closes_it_as_restarted_and_tells_admin(self):
		# Breaks if a host that lost the box leaves the row open, or admin keeps the slot.
		for case in ("401", "404"):
			with self.subTest(case=case):
				self.admin.closed.clear()
				self.ok(self.call("computer_open", self.key))
				row = self.live()
				if case == "401":
					self.pool.secrets[row.lease] = "another-secret-0000000"
				else:
					del self.pool.leases[row.lease]
				out = self.ok(self.call("computer_look", self.key))
				self.assertTrue(out["closed"])
				closed = frappe.db.get_value(
					SESSION, row.name, ["state", "close_reason", "close_pending"], as_dict=True
				)
				self.assertEqual(
					(closed.state, closed.close_reason, closed.close_pending),
					("closed", "The computer was restarted", 0),
				)
				self.assertEqual(
					[c[:2] for c in self.admin.closed], [(row.placement, "The computer was restarted")]
				)
				self.pool.leases.pop(row.lease, None)

	def test_a_row_from_before_the_fleet_is_a_lost_box(self):
		# Breaks if a session opened before deploy (no host on its row) crashes a call or is
		# sent anywhere.
		frappe.get_doc(
			{
				"doctype": SESSION,
				"agent": self.agent_row.name,
				"agent_id": self.agent_row.agent_id,
				"person": OWNER,
				"lease": "leaseoldpool0001",
				"state": "ready",
				"control": "agent",
				"live_key": computer.live_key(self.agent_row.name, OWNER),
				"started_at": "2026-01-01 00:00:00",
			}
		).insert(ignore_permissions=True)
		out = self.ok(self.call("computer_look", self.key))
		self.assertTrue(out["closed"])
		self.assertEqual(self.pool.calls, [])
		self.assertEqual(self.admin.closed, [])
		reason = frappe.db.get_value(SESSION, {"lease": "leaseoldpool0001"}, "close_reason")
		self.assertEqual(reason, "The computer was restarted")
		self.ok(self.call("computer_open", self.key))  # the next open places a new box
		self.assertEqual(self.live().host_url, POOL_URL)

	def test_a_live_computer_whose_host_does_not_answer_is_replaced_at_the_open(self):
		# ASSUMED (design 9.5): breaks if a dead host keeps the person's computer stuck open, or
		# admin is not told before the new placement (it would stick to the dead host).
		self.ok(self.call("computer_open", self.key))
		old = self.live()
		real = self.pool.__call__

		def old_host_dead(method, url, body, headers, timeout):
			if f"/v1/computer/{old.lease}" in url:
				raise ConnectionError("no route to host")
			return real(method, url, body, headers, timeout)

		self.pool.leases.pop(old.lease)
		with patch("jarvis.agents.computer._transport", side_effect=old_host_dead):
			self.ok(self.call("computer_open", self.key))
		closed = frappe.db.get_value(SESSION, old.name, ["state", "close_reason"], as_dict=True)
		self.assertEqual((closed.state, closed.close_reason), ("closed", "The computer was restarted"))
		self.assertEqual([c[:2] for c in self.admin.closed], [(old.placement, "The computer was restarted")])
		self.assertEqual(len(self.admin.places), 2)
		self.assertNotEqual(self.live().name, old.name)

	def test_a_late_close_report_never_frees_a_reused_placement(self):
		# Breaks if admin's sticky re-place gives the new box the old placement and the old
		# row's late report then frees the slot of the live computer.
		self.admin.sticky = "CL-STICKY"
		self.ok(self.call("computer_open", self.key))
		old = self.live()
		# The old box was lost; its report has not gone out yet (it runs after the commit).
		frappe.db.set_value(
			SESSION,
			old.name,
			{"state": "closed", "live_key": None, "close_pending": 1},
			update_modified=False,
		)
		self.pool.leases.pop(old.lease)
		self.ok(self.call("computer_open", self.key))
		self.assertEqual(self.live().placement, "CL-STICKY")
		computer_fleet.report_closed(old.name, "closed")
		self.assertEqual(self.admin.closed, [])
		self.assertEqual(frappe.db.get_value(SESSION, old.name, "close_pending"), 0)

	def test_a_failed_close_report_is_sent_again_by_the_tick(self):
		# Breaks if admin keeps a slot for ever when it was down at the close.
		self.ok(self.call("computer_open", self.key))
		row = self.live()
		self.admin.close_fails = True
		self.ok(self.call("computer_close", self.key))
		self.assertEqual(frappe.db.get_value(SESSION, row.name, "close_pending"), 1)
		self.admin.close_fails = False
		computer_fleet.retry_reports()  # too soon: a minute has not passed
		self.assertEqual(self.admin.closed, [])
		old = add_to_date(now_datetime(), minutes=-2)
		frappe.db.set_value(SESSION, row.name, "closed_at", old, update_modified=False)
		computer_fleet.retry_reports()
		self.assertEqual([c[:2] for c in self.admin.closed], [(row.placement, "closed")])
		self.assertEqual(frappe.db.get_value(SESSION, row.name, "close_pending"), 0)


class TestWatchFromTheHost(FleetCase):
	def test_watch_sends_the_browsers_origin_and_answers_the_hosts_link(self):
		# Breaks if the watch link points at the site instead of the host, or the host is not
		# told which origin may frame it.
		self.ok(self.call("computer_open", self.key))
		request = _FakeRequest({"Origin": "https://tenant.example.com:8443"})
		with _as(OWNER), patch.object(frappe, "request", request, create=True):
			watched = data(api_computer.watch(self.agent_row.name))
		self.assertEqual(watched["view_url"], POOL_URL + "/view/viewtok_" + "a" * 24 + "/")
		body = next(c[2] for c in reversed(self.pool.calls) if c[1].endswith("/view-token"))
		self.assertEqual(body, {"mode": "watch", "origin": "https://tenant.example.com:8443"})

	def test_without_an_origin_header_the_request_address_is_used(self):
		# Breaks if a browser that sends no Origin gets no watch link, or a path leaks in.
		self.ok(self.call("computer_open", self.key))
		request = _FakeRequest({})
		request.host_url = "https://tenant.example.com/"
		with _as(OWNER), patch.object(frappe, "request", request, create=True):
			data(api_computer.take_control(self.agent_row.name))
		body = next(c[2] for c in reversed(self.pool.calls) if c[1].endswith("/view-token"))
		self.assertEqual(body, {"mode": "control", "origin": "https://tenant.example.com"})


class TestKeepUsesTheRowsHost(KeepCase):
	def test_save_and_restore_jobs_call_the_rows_host_with_its_secret(self):
		# Breaks if a background save or restore still calls one fixed pool, or another box's key.
		agent = self.agent()
		key, _, row = self.open_box(agent)
		self.pool.put_file(row.lease, "notes.txt", b"kept")
		computer_keep.save(computer_keep._session(row.name), final=False)
		self.ok(self.call("computer_close", key))
		self.run_jobs()
		self.open_box(agent)
		self.run_jobs()
		self.assertTrue(self.pool.puts, "the restore copied the kept file in")
		secrets = set(self.pool.secrets.values())
		for method, path, _, headers, _ in self.pool.calls:
			if path == "/v1/computer/acquire":
				continue
			with self.subTest(method=method, path=path):
				self.assertIn(headers["Authorization"].removeprefix("Bearer "), secrets)
				lease = path.split("/")[3]
				self.assertEqual(headers["Authorization"], f"Bearer {self.pool.secret_of(lease)}")


class TestNoSiteConfigForThePool(ComputerCase):
	def test_no_code_path_reads_the_removed_site_config_keys(self):
		# Breaks if any of the six modules reads a pool address, key, view base or switch from
		# site config again.
		for module in (computer, computer_keep, api_computer, user_agents, api_agents, card):
			source = inspect.getsource(module)
			for key in REMOVED_KEYS:
				with self.subTest(module=module.__name__, key=key):
					self.assertNotIn(key, source)
