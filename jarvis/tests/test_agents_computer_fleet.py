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
from frappe.utils import add_to_date, get_datetime, now_datetime
from frappe.utils.password import get_decrypted_password

from jarvis.agents import api_agents, api_computer, card, computer, computer_fleet, computer_keep
from jarvis.chat import site_pin, user_agent_sync, user_agents
from jarvis.exceptions import AdminRateLimitedError
from jarvis.tests import race_harness
from jarvis.tests._user_agent_helpers import OWNER, _as
from jarvis.tests.test_agents_card import data
from jarvis.tests.test_agents_computer import POOL_URL, SESSION, SETTINGS, ComputerCase
from jarvis.tests.test_agents_computer_keep import KeepCase
from jarvis.tests.test_api import _FakeRequest

REMOVED_KEYS = (
	"computer_pool_url",
	"computer_pool_token",
	"computer_view_base",
	"computer_enabled",
	"computer_pool_ttl_s",
)
OTHER_HOST = "https://pool-b.test"
SITE = "https://tenant.example.com"
SWITCH_JOB = "jarvis.chat.user_agent_sync.on_computer_switch_changed"
# The real switch: ``ComputerCase`` fakes it; the switch tests below read admin's answer itself.
REAL_ENABLED = computer_fleet.enabled


def _clear_switch():
	cache = frappe.cache()
	for key in (computer_fleet.ENABLED_KEY, computer_fleet.LAST_KEY, computer_fleet.REFRESH_KEY):
		cache.delete_value(key)
	frappe.defaults.clear_default(key=computer_fleet.REMEMBERED_KEY)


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
		_clear_switch()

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
			computer_fleet.note_connection({"chat_readiness": "Ready"})  # says nothing: unchanged
			self.assertFalse(computer_fleet.enabled())
			computer_fleet.note_connection({"computer": {"enabled": True}})
			self.assertTrue(computer.available())

	def test_only_an_answer_that_says_moves_the_switch(self):
		# Breaks if an answer without computer.enabled (admin's pending, suspended and repair
		# answers leave it out) turns the computer off, which closes every open computer.
		computer_fleet.note_connection({"computer": {"enabled": True}})
		self.jobs.clear()
		for payload in (
			{"chat_readiness": "Ready"},
			{"computer": None},
			{"computer": {}},
			{"computer": {"enabled": "no"}},
			None,
		):
			with self.subTest(payload=payload):
				computer_fleet.note_connection(payload)
				self.assertTrue(computer_fleet.enabled())
		self.assertEqual(self.jobs, [])
		computer_fleet.note_connection({"computer": {"enabled": 0}})
		self.assertFalse(computer_fleet.enabled())
		self.assertEqual(self.jobs, [SWITCH_JOB])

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

	def test_the_tick_that_turns_the_computer_on_makes_the_person_salt(self):
		# Breaks if the salt is left to the first open: that open then holds its row lock for the
		# whole start of a box, and every other first open waits behind it.
		on = {"computer": {"enabled": True}}
		with (
			patch(
				"jarvis.admin_client.get_connection",
				side_effect=lambda **kw: computer_fleet.note_connection(on),
			),
			patch.object(computer_fleet, "_salt") as salt,
		):
			computer_fleet.refresh()
		salt.assert_called_once_with()

	def test_a_restarted_cache_server_does_not_turn_the_computer_off(self):
		# Breaks if the answer lives in the cache only: after a restart every agent then says "not
		# available on this site" until the next tick, and the first answer pushes every agent again.
		# The answer came with another caller's ``get_connection``, so the tick asks nothing itself.
		on = {"computer": {"enabled": True}}
		computer_fleet.note_connection(on)
		with patch("jarvis.admin_client.get_connection") as conn:
			computer_fleet.refresh()
		conn.assert_not_called()
		self.jobs.clear()
		for key in (computer_fleet.ENABLED_KEY, computer_fleet.LAST_KEY):
			frappe.cache().delete_value(key)
		self.assertTrue(computer_fleet.enabled())
		computer_fleet.note_connection(on)
		self.assertEqual(self.jobs, [])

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
		# the host's expiry (UTC, one hour on) is kept in the site's own time
		expires = get_datetime(frappe.db.get_value(SESSION, row.name, "expires_at"))
		self.assertLess(abs((expires - now_datetime()).total_seconds() - 3600), 120)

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
	def test_a_refusing_host_is_skipped_once_then_all_computers_are_busy(self):
		# Breaks if a clean refusal (busy, a refused connection, a 5xx such as docker_failed)
		# gets no second placement, the retry does not name the refused one, it retries more
		# than once, the last placement is not given back, or the sentence is not the plan's.
		for case in ("busy", "refused", "docker_failed"):
			with self.subTest(case=case):
				self.admin.places.clear()
				self.admin.closed.clear()
				self.pool.used_tickets.clear()  # clearing places restarts the fake ticket numbers
				computer.clear_open_refusal(self.agent_row.name, OWNER)
				self.pool.status_for["acquire"] = 429
				self.pool.down = case == "refused"
				self.pool.acquire_error = (502, "docker_failed") if case == "docker_failed" else None
				out = self.ok(self.call("computer_open", self.key))
				self.pool.down = False
				self.pool.acquire_error = None
				del self.pool.status_for["acquire"]
				self.assertEqual(out["message"], "All computers are busy. Try again soon.")
				self.assertIn("Do not open it again now", out["instruction"])
				self.assertEqual([p[3] for p in self.admin.places], [None, "CL-00000001"])
				# the retry_of call is admin's note of the first refusal; the last is reported
				self.assertEqual(self.admin.closed, [("CL-00000002", "host_refused", 0)])
				self.assertIsNone(self.live())

	def test_a_lost_answer_is_tried_again_on_the_same_host_without_retry_of(self):
		# Breaks if a read timeout is taken as a refusal: the first host may have opened the box,
		# and a retry_of would open a second one elsewhere (one person, two boxes).
		self.admin.sticky = "CL-STICKY"
		self.pool.lost_answers = 1
		self.ok(self.call("computer_open", self.key))
		self.assertEqual([p[3] for p in self.admin.places], [None, None])
		self.assertEqual(self.pool.kinds().count("acquire"), 2)
		self.assertEqual(len(self.pool.leases), 1)  # the same box both times
		row = self.live()
		self.assertEqual(row.placement, "CL-STICKY")
		self.assertEqual(self.secret(row), self.pool.secret_of(row.lease))
		self.assertEqual(self.admin.closed, [])

	def test_a_second_lost_answer_uses_retry_of_once(self):
		# Breaks if two lost answers on the same host never move on, or move on more than once.
		self.admin.sticky = "CL-STICKY"
		self.pool.lost_answers = 2
		self.ok(self.call("computer_open", self.key))
		self.assertEqual([p[3] for p in self.admin.places], [None, None, "CL-STICKY"])
		self.assertEqual(self.live().placement, "CL-00000003")

	def test_admins_busy_answer_to_the_retry_ends_the_open(self):
		# Breaks if a chained retry (admin answers busy: one retry per chain) loops, or the
		# person is not told in the plan's words.
		self.pool.status_for["acquire"] = 429
		self.admin.retry_refusal = {"error": "busy", "retry_after_s": None}
		out = self.ok(self.call("computer_open", self.key))
		self.assertEqual(out["message"], "All computers are busy. Try again soon.")
		self.assertEqual([p[3] for p in self.admin.places], [None, "CL-00000001"])
		self.assertEqual(self.pool.kinds().count("acquire"), 1)
		self.assertEqual(self.admin.closed, [("CL-00000001", "host_refused", 0)])
		self.assertIsNone(self.live())

	def test_admins_429_at_place_is_busy_with_one_call_and_no_retry_of(self):
		# Breaks if admin's rate limit (the real client raises AdminRateLimitedError, not an
		# answer dict) shows "not available" instead of the busy sentence, is asked again, or
		# is followed by a retry_of call.
		self.admin.place_error = AdminRateLimitedError(
			"slow down", retry_after_seconds=30, code="RateLimitExceeded"
		)
		out = self.ok(self.call("computer_open", self.key))
		self.assertEqual(out["message"], computer_fleet.ALL_BUSY)
		self.assertEqual(len(self.admin.places), 1)
		self.assertIsNone(self.admin.places[0][3])
		self.assertEqual(self.admin.closed, [])
		self.assertEqual(self.pool.calls, [])
		self.assertIsNone(self.live())

	def test_a_live_busy_answer_with_retry_after_ends_the_open_with_one_sentence(self):
		# Breaks if busy with a retry_after_s (now possible for a live open and for the answer to
		# a retry_of call) is waited on, looped, or shown as another sentence.
		self.pool.status_for["acquire"] = 429
		self.admin.retry_refusal = {"error": "busy", "retry_after_s": 30}
		out = self.ok(self.call("computer_open", self.key))
		self.assertEqual(out["message"], computer_fleet.ALL_BUSY)
		self.assertEqual([p[3] for p in self.admin.places], [None, "CL-00000001"])
		self.assertEqual(self.pool.kinds().count("acquire"), 1)
		self.admin.places.clear()
		computer.clear_open_refusal(self.agent_row.name, OWNER)
		self.admin.retry_refusal = None
		self.admin.refusal = {"error": "busy", "retry_after_s": 30}  # busy at the first ask
		out = self.ok(self.call("computer_open", self.key))
		self.assertEqual(out["message"], computer_fleet.ALL_BUSY)
		self.assertEqual(len(self.admin.places), 1)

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
		self.assertEqual([p[3] for p in self.admin.places], [None, "CL-00000001"])
		self.assertEqual(self.admin.closed, [])  # retry_of told admin; nothing else is owed
		tickets = [c[3]["Authorization"] for c in self.pool.calls if c[1] == "/v1/computer/acquire"]
		self.assertEqual(len(set(tickets)), 2)

	def test_the_tenant_limit_is_the_plans_sentence(self):
		# Breaks if admin's limit reaches the person as anything but the plan's sentence.
		self.admin.refusal = {"error": "tenant_limit", "retry_after_s": None}
		out = self.ok(self.call("computer_open", self.key))
		self.assertEqual(
			out["message"], "You have reached your computer limit. Close an open computer first."
		)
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
		# the box was destroyed at the close: its secret is gone with it
		self.assertFalse(self.secret(row))

	def test_admins_429_at_close_keeps_the_report_owed_and_costs_no_try(self):
		# Breaks if a rate-limited close report is dropped (the slot stays taken), or counts
		# toward the 20 tries (a busy admin would make the site give up a report it owes).
		self.ok(self.call("computer_open", self.key))
		row = self.live()
		self.admin.close_error = AdminRateLimitedError(
			"slow down", retry_after_seconds=30, code="RateLimitExceeded"
		)
		self.ok(self.call("computer_close", self.key))
		for _ in range(computer_fleet.REPORT_MAX_TRIES + 1):
			computer_fleet.report_closed(row.name, "closed")
		pending = frappe.db.get_value(SESSION, row.name, ["close_pending", "close_tries"], as_dict=True)
		self.assertEqual((pending.close_pending, pending.close_tries), (1, 0))
		self.admin.close_error = None
		old = add_to_date(now_datetime(), minutes=-2)
		frappe.db.set_value(SESSION, row.name, "closed_at", old, update_modified=False)
		computer_fleet.retry_reports()
		self.assertEqual([c[:2] for c in self.admin.closed], [(row.placement, "closed")])
		self.assertEqual(frappe.db.get_value(SESSION, row.name, "close_pending"), 0)

	def test_old_reports_go_first_and_a_hopeless_one_is_given_up(self):
		# Breaks if a report admin keeps refusing is retried for ever and starves newer ones.
		self.admin.close_fails = True
		rows = []
		for _ in range(4):
			self.ok(self.call("computer_open", self.key))
			rows.append(self.live())
			self.ok(self.call("computer_close", self.key))
		self.admin.close_fails = False
		ago = lambda minutes: add_to_date(now_datetime(), minutes=-minutes)  # noqa: E731
		state = {
			rows[0].name: {"closed_at": ago(25 * 60), "close_tries": 1},  # a day old: given up
			rows[1].name: {"closed_at": ago(30), "close_tries": computer_fleet.REPORT_MAX_TRIES},
			rows[2].name: {"closed_at": ago(5), "close_tries": 3},
			rows[3].name: {"closed_at": ago(10), "close_tries": 1},
		}
		for name, values in state.items():
			frappe.db.set_value(SESSION, name, values, update_modified=False)
		computer_fleet.retry_reports()
		self.assertEqual([c[0] for c in self.admin.closed], [rows[3].placement, rows[2].placement])
		pending = {r.name: frappe.db.get_value(SESSION, r.name, "close_pending") for r in rows}
		self.assertEqual(pending, {r.name: 0 for r in rows})


class TestWatchFromTheHost(FleetCase):
	def origin_sent(self, headers: dict, host: str, *, control: bool = False) -> str:
		"""The ``origin`` the site sends for a view token, for a request with ``headers`` to
		``host``; the site's canonical URL is ``SITE`` (behind a TLS proxy: its request is http)."""
		request = _FakeRequest(headers)
		request.host = host
		request.host_url = f"http://{host}/"
		with (
			_as(OWNER),
			patch.object(frappe, "request", request, create=True),
			patch("frappe.utils.get_url", return_value=SITE),
		):
			ask = api_computer.take_control if control else api_computer.watch
			answer = data(ask(self.agent_row.name))
		self.assertEqual(answer["view_url"], POOL_URL + "/view/viewtok_" + "a" * 24 + "/")
		body = next(c[2] for c in reversed(self.pool.calls) if c[1].endswith("/view-token"))
		self.assertEqual(body["mode"], "control" if control else "watch")
		return body["origin"]

	def test_the_browsers_origin_for_this_site_is_sent_as_it_is(self):
		# Breaks if the host is not told the exact origin the browser frames it from (another
		# port, upper case and a default port are the same origin to a browser).
		self.ok(self.call("computer_open", self.key))
		self.assertEqual(
			self.origin_sent({"Origin": "https://tenant.example.com:8443"}, "tenant.example.com:8443"),
			"https://tenant.example.com:8443",
		)
		self.assertEqual(
			self.origin_sent({"Origin": "HTTPS://Tenant.Example.com:443"}, "tenant.example.com"),
			"https://tenant.example.com",
		)

	def test_without_an_origin_header_the_sites_canonical_url_is_used(self):
		# Breaks if the fallback takes the request's own scheme (http behind a TLS proxy: the
		# host answers 422), or a browser that sends no Origin gets no watch link.
		self.ok(self.call("computer_open", self.key))
		self.assertEqual(self.origin_sent({}, "10.0.0.2:8000", control=True), SITE)

	def test_a_foreign_origin_header_is_never_passed_on(self):
		# Breaks if a caller-supplied origin of another host reaches the host: it would become
		# the only page allowed to frame this person's screen.
		self.ok(self.call("computer_open", self.key))
		for origin in ("https://evil.example.net", "https://tenant.example.com.evil.net", "null"):
			with self.subTest(origin=origin):
				self.assertEqual(self.origin_sent({"Origin": origin}, "tenant.example.com"), SITE)


class TestHostAddresses(FleetCase):
	def test_only_public_hosts_other_than_the_site_itself(self):
		# Breaks if a placement can point the site at an inner address (loopback, link-local,
		# private: a request forgery into this server's network), or at the site's own origin
		# (the frame's allow-same-origin would then give the screen the site's own rights).
		table = (
			("https://pool.example.com", True),
			("https://pool.example.com/pc-a", True),
			("https://8.8.8.8", True),
			("https://computer.tenant.example.com", True),
			("https://127.0.0.1", False),
			("https://127.1", False),
			("https://2130706433", False),
			("https://0x7f000001", False),
			("https://10.1.2.3:8443", False),
			("https://192.168.1.10", False),
			("https://172.16.0.1", False),
			("https://169.254.169.254", False),
			("https://0.0.0.0", False),
			("https://[::1]", False),
			("https://[fe80::1]", False),
			("https://[fd00::1]", False),
			("https://[::ffff:127.0.0.1]", False),
			("https://tenant.example.com", False),
			("https://TENANT.example.com:443/pc-a", False),
			("http://pool.example.com", False),
		)
		with patch.dict(frappe.conf, {"developer_mode": 0}), patch("frappe.utils.get_url", return_value=SITE):
			for url, allowed in table:
				with self.subTest(url=url):
					self.assertEqual(bool(computer_fleet.checked_host(url)), allowed)
		with patch.dict(frappe.conf, {"developer_mode": 1}), patch("frappe.utils.get_url", return_value=SITE):
			self.assertEqual(computer_fleet.checked_host("http://127.0.0.1:18840/"), "http://127.0.0.1:18840")
			self.assertEqual(computer_fleet.checked_host("https://tenant.example.com/pc-a"), "")


class TestSiteCopy(FleetCase):
	def test_a_restored_copy_never_reaches_a_host(self):
		# Breaks if a restored copy of this site, holding the live lease secrets, can drive or
		# destroy the real site's boxes.
		self.ok(self.call("computer_open", self.key))
		row = self.live()
		before = len(self.pool.calls)
		copy = {"blocked": True, "paired_site": "real.example.com", "current_site": "x", "reason": "copy"}
		with patch("jarvis.chat.site_pin.status", return_value=copy):
			with self.assertRaises(computer.ComputerError) as caught:
				computer_fleet.call(row, "GET", f"/v1/computer/{row.lease}", timeout=5)
			computer.release_lease(row.lease, session=row.name)
		self.assertEqual(str(caught.exception), site_pin.copy_message("real.example.com"))
		self.assertNotIn(caught.exception.status, (None, 404))
		self.assertEqual(len(self.pool.calls), before)
		self.assertIn(row.lease, self.pool.leases)


class TestStaleSitesList(FleetCase):
	def test_a_stale_box_that_cannot_be_destroyed_is_never_kept(self):
		# Breaks if the agent keeps a box with the owner's old sites list because its destroy
		# failed (the old code swallowed it and kept the box).
		self.pool.leases["leasestale0001"] = {"control": "agent", "files": {}, "key": None}
		self.pool.stale_lease = "leasestale0001"
		self.pool.status_for[None] = 500  # the DELETE of the box (a route with no kind) fails
		out = self.ok(self.call("computer_open", self.key))
		self.assertEqual(out["message"], computer.UNREACHABLE)
		self.assertIsNone(self.live())
		self.assertEqual(self.pool.kinds().count("acquire"), 1)
		self.assertEqual(self.admin.closed, [("CL-00000001", "open_failed", 0)])

	def test_a_fresh_open_that_still_has_the_old_list_is_not_kept(self):
		# Breaks if the second acquire's answer is not checked again for allow_ignored.
		real = self.pool.__call__

		def always_stale(method, url, body, headers, timeout):
			if urlsplit(url).path == "/v1/computer/acquire":
				self.pool.leases.setdefault("leasestale0001", {"control": "agent", "files": {}, "key": None})
				self.pool.stale_lease = "leasestale0001"
			return real(method, url, body, headers, timeout)

		with patch("jarvis.agents.computer._transport", side_effect=always_stale):
			out = self.ok(self.call("computer_open", self.key))
		self.assertEqual(out["message"], computer.UNREACHABLE)
		self.assertIsNone(self.live())
		self.assertEqual(self.deletes().count("leasestale0001"), 2)
		self.assertEqual(
			self.admin.closed, [("CL-00000001", "replaced", 0), ("CL-00000002", "open_failed", 0)]
		)


class TestTwoOpensAtOnce(FleetCase):
	def test_the_losing_open_uses_the_winners_row_and_secret(self):
		# Breaks if the open that lost the insert keeps its own box beside the winner's row (a
		# box nobody can reach), or the row ends up with a secret of another box.
		def the_other_request_won(lease):
			self.pool.on_acquire = None
			self.lost = lease
			self.pool.leases["leasewinner0001"] = {"control": "agent", "files": {}, "key": None}
			frappe.get_doc(
				{
					"doctype": SESSION,
					"agent": self.agent_row.name,
					"agent_id": self.agent_row.agent_id,
					"person": OWNER,
					"lease": "leasewinner0001",
					"host_url": POOL_URL,
					"placement": "CL-WINNER",
					"kind": "live",
					"lease_secret": self.pool.secret_of("leasewinner0001"),
					"state": "ready",
					"control": "agent",
					"live_key": computer.live_key(self.agent_row.name, OWNER),
				}
			).insert(ignore_permissions=True)

		self.pool.on_acquire = the_other_request_won
		self.ok(self.call("computer_open", self.key))
		row = self.live()
		self.assertEqual((row.lease, row.placement), ("leasewinner0001", "CL-WINNER"))
		self.assertEqual(self.secret(row), self.pool.secret_of("leasewinner0001"))
		self.assertIn(self.lost, self.deletes())
		self.assertEqual(self.admin.closed, [("CL-00000001", "open_failed", 0)])


class TestFirstUseByTwoAgentsAtOnce(FrappeTestCase):
	def test_the_second_first_use_reads_the_salt_the_first_one_stored(self):
		# Breaks if, on a site's very first use, every open but one fails with MariaDB's 1020
		# (a snapshot race on ``__Auth``), or the two opens end with two different person ids.
		from frappe.utils.password import encrypt

		where = (SETTINGS, SETTINGS, computer_fleet.SALT_FIELD)
		drop = "DELETE FROM `__Auth` WHERE doctype=%s AND name=%s AND fieldname=%s"
		before = computer_fleet._read_salt()
		frappe.db.rollback()

		def scenario():
			with race_harness.other_connection() as other, race_harness.snapshot_isolation_on():
				other.sql(drop, where)
				other.commit()
				race_harness.open_read_view()
				self.assertEqual(computer_fleet._read_salt(), "")
				add = "INSERT INTO `__Auth` (doctype, name, fieldname, password, encrypted) VALUES (%s, %s, %s, %s, 1)"
				other.sql(add, (*where, encrypt("first")))
				other.commit()
				try:
					return computer_fleet._salt()
				finally:
					frappe.db.rollback()
					other.sql(drop, where)
					if before:
						other.sql(add, (*where, encrypt(before)))
					other.commit()

		self.assertEqual(race_harness.assert_fix_closes_race(self, scenario), "first")


class TestAnEmptyStoredSalt(FrappeTestCase):
	def test_no_person_id_is_made_without_the_secret(self):
		# Breaks if a salt row that reads back empty gives ids made from the email alone, which
		# admin or a host could work out.
		with patch.object(computer_fleet, "_read_salt", return_value=""):
			with self.assertRaises(computer.ComputerError):
				computer_fleet.person_id(OWNER)


class TestSecretsStayOnTheServer(FleetCase):
	def test_the_generic_password_reader_refuses_the_computers_secrets(self):
		# Breaks if anyone (a System Manager, or an agent's run_method) reads a box's lease
		# secret or the site's person salt through frappe.client.get_password.
		self.ok(self.call("computer_open", self.key))
		row = self.live()
		method = frappe.get_attr(frappe.override_whitelisted_method("frappe.client.get_password"))
		for doctype, name, field in (
			(SESSION, row.name, "lease_secret"),
			("jarvis computer session", row.name, "LEASE_SECRET"),
			(SETTINGS, SETTINGS, "computer_person_salt"),
			("JARVIS SETTINGS", SETTINGS, " computer_person_salt "),
		):
			with self.subTest(doctype=doctype, field=field), self.assertRaises(frappe.PermissionError):
				method(doctype, name, field)
		# Every other Password field still goes to Frappe's own reader, unchanged.
		with patch("frappe.client.get_password", return_value="kept") as frappe_reader:
			self.assertEqual(method(SETTINGS, SETTINGS, "api_secret"), "kept")
		frappe_reader.assert_called_once_with(SETTINGS, SETTINGS, "api_secret")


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
		# Breaks if any of the six modules reads a pool address, key, view base, switch or the
		# box's time limit from site config again.
		for module in (computer, computer_keep, api_computer, user_agents, api_agents, card):
			source = inspect.getsource(module)
			for key in REMOVED_KEYS:
				with self.subTest(module=module.__name__, key=key):
					self.assertNotIn(key, source)


class TestSwitchOffKeepsTheWork(KeepCase):
	"""Admin's switch itself (the real ``enabled``, its cache and the switch hook) with open
	computers that keep their work folder."""

	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.agents.computer_fleet.enabled", REAL_ENABLED))
		_clear_switch()
		self.addCleanup(_clear_switch)
		computer_fleet.note_connection({"computer": {"enabled": True}})
		self.assertTrue(computer.available())
		self.jobs.clear()

	def switch_jobs(self) -> int:
		return sum(1 for m, _ in self.jobs if m == SWITCH_JOB)

	def test_an_answer_without_the_switch_or_a_refused_open_keeps_every_computer(self):
		# Breaks if admin's pending or suspended answer, or a "disabled" at one open (the tenant
		# is rolling), closes and destroys the people's open computers.
		agent = self.agent()
		_, _, row = self.open_box(agent)
		computer_fleet.note_connection({"chat_readiness": "Ready", "status": "Suspended"})
		self.admin.refusal = {"error": "disabled", "retry_after_s": None}
		out = self.ok(self.call("computer_open", self.thread(self.agent(agent_name="Second"))))
		self.assertEqual(out["message"], computer_fleet.NOT_AVAILABLE)
		self.assertTrue(computer.available())
		self.assertEqual(self.switch_jobs(), 0)
		self.assertEqual(frappe.db.get_value(SESSION, row.name, "state"), "ready")
		self.assertNotIn(row.lease, self.deletes())
		self.assertNotIn(row.lease, self.pool.closing)

	def test_not_running_and_an_unknown_code_fail_one_open_and_keep_every_computer(self):
		# Breaks if admin's "not_running" (the tenant's container is restarting) or a code this
		# site does not know raises a raw error, turns the switch off, or touches an open box.
		agent = self.agent()
		_, _, row = self.open_box(agent)
		second = self.agent(agent_name="Second")
		key = self.thread(second)
		for code in ("not_running", "some_future_code"):
			with self.subTest(code=code):
				computer.clear_open_refusal(second.name, OWNER)
				self.admin.refusal = {"error": code, "retry_after_s": None}
				out = self.ok(self.call("computer_open", key))
				self.assertEqual(out["message"], computer_fleet.NOT_AVAILABLE)
				self.assertTrue(computer.available())
				self.assertEqual(self.switch_jobs(), 0)
				self.assertEqual(frappe.db.get_value(SESSION, row.name, "state"), "ready")
				self.assertNotIn(row.lease, self.deletes())
		self.assertEqual(self.admin.closed, [])

	def test_admin_switching_off_closes_every_computer_with_its_final_save(self):
		# Breaks if a real switch-off destroys the boxes at once (the no-save path: the work of
		# the last minutes is lost), or a new computer can still open meanwhile.
		agent = self.agent()
		key, _, row = self.open_box(agent)
		self.pool.put_file(row.lease, "notes.txt", b"kept at the switch-off")
		computer_fleet.note_connection({"computer": {"enabled": False}})
		self.assertFalse(computer.available())
		self.assertEqual(self.switch_jobs(), 1)
		with patch.object(computer, "release_lease", wraps=computer.release_lease) as destroy:
			user_agent_sync.on_computer_switch_changed()
			closed = frappe.db.get_value(SESSION, row.name, ["state", "keep_state"], as_dict=True)
			self.assertEqual((closed.state, closed.keep_state), ("closed", "final"))
			destroy.assert_not_called()
			self.assertNotIn(row.lease, self.deletes())
			self.assertTrue(get_decrypted_password(SESSION, row.name, "lease_secret", raise_exception=False))
			self.run_jobs()
		self.assertIn(row.lease, self.pool.closing)
		self.assertEqual(set(self.kept(agent)), {"notes.txt"})
		self.assertIn(row.lease, self.deletes())  # destroyed after the save
		self.assertEqual(frappe.db.get_value(SESSION, row.name, "keep_state"), "done")
		self.assertFalse(get_decrypted_password(SESSION, row.name, "lease_secret", raise_exception=False))
		self.refused(self.call("computer_open", key), user_agents.COMPUTER_SITE_OFF)
		self.assertIsNone(frappe.db.get_value(SESSION, {"agent": agent.name, "state": "ready"}))


class TestNearTheEnd(KeepCase):
	def test_the_near_end_save_follows_the_boxs_own_expiry(self):
		# Breaks if the last-minutes save follows a guessed time limit (site config, or an hour
		# after the open) instead of the expiry the box's host gave at the open.
		agent = self.agent()
		_, _, row = self.open_box(agent)
		self.pool.put_file(row.lease, "a.txt", b"one")
		now = now_datetime()
		# Opened a day ago, saved a moment ago, its host gave it hours more: no save yet.
		frappe.db.set_value(
			SESSION,
			row.name,
			{
				"started_at": add_to_date(now, days=-1),
				"kept_at": now,
				"expires_at": add_to_date(now, hours=3),
			},
			update_modified=False,
		)
		computer_keep.check_job(row.name)
		self.assertEqual(self.kept(agent), {})
		frappe.db.set_value(
			SESSION, row.name, "expires_at", add_to_date(now, minutes=2), update_modified=False
		)
		computer_keep.check_job(row.name)
		self.assertEqual(set(self.kept(agent)), {"a.txt"})
