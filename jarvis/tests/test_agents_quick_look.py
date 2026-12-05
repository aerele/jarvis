"""Quick look: a page the plugin's reader could not read is audited, counted and answered with
one plain line, and a computer page that follows it is marked.

The plugin's result hook asks ``jarvis.api.web_check`` with ``unreadable`` when the runtime's page
reader could not read a page (it cannot run JavaScript and some sites refuse it). The site writes
one ``Jarvis Web Action`` row, answers which line the agent gets, and ``computer`` marks a page
the agent then opens on its computer (same host, within five minutes). ``web.web_stats`` reads the
numbers. No model is called.
"""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from jarvis import api
from jarvis.agents import computer, web
from jarvis.chat import agent_persona, user_agents
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER
from jarvis.tests.test_agents_computer import ACTION, ComputerCase

ON = {"agents_web_enabled": 1, "agents_web_search_url": "", "agents_web_search_token": ""}
DASHES = {chr(0x2013), chr(0x2014)}


class QuickLookCase(ComputerCase):
	def setUp(self):
		super().setUp()
		self._start(patch.dict(frappe.conf, ON))
		frappe.db.delete(web.ACTION)
		self.addCleanup(frappe.db.delete, web.ACTION)

	def unreadable(self, key, target="https://example.com/shop?x=1", why="status_403"):
		return web.check(key, "read", target, None, why)

	def web_rows(self, agent, **filters):
		return frappe.get_all(
			web.ACTION,
			filters={"agent": agent.name, **filters},
			fields=["person", "kind", "target", "allowed", "reason", "detail"],
			order_by="creation asc",
		)

	def computer_rows(self, agent, **filters):
		return frappe.get_all(
			ACTION,
			filters={"agent": agent.name, **filters},
			fields=["action", "target", "ok", "detail"],
			order_by="creation asc",
		)

	def age(self, doctype, minutes):
		frappe.db.sql(
			f"UPDATE `tab{doctype}` SET creation=%s", (add_to_date(now_datetime(), minutes=-minutes),)
		)


class TestUnreadableIsAudited(QuickLookCase):
	def test_one_row_with_the_reason_and_the_line_for_an_agent_with_a_computer(self):
		agent = self.agent()
		key = self.thread(agent)
		out = self.unreadable(key)
		self.assertEqual(out, {"allowed": True, "message": web.HINT_COMPUTER})
		(row,) = self.web_rows(agent)
		self.assertEqual(
			(row.person, row.kind, row.allowed, row.reason, row.detail),
			(OWNER, "read", 1, "unreadable", "unreadable: status_403"),
		)
		# host and path only: never the query string
		self.assertEqual(row.target, "example.com/shop")

	def test_the_line_offers_the_computer_when_it_is_off_and_the_agent_may_switch_it_on(self):
		agent = self.agent(computer=0)
		out = self.unreadable(self.thread(agent))
		self.assertEqual(out["message"], web.HINT_OFFER)

	def test_the_line_is_the_plain_end_when_the_site_has_no_computer(self):
		agent = self.agent(computer=0)
		key = self.thread(agent)
		self.switch(False)
		self.assertEqual(self.unreadable(key)["message"], web.HINT_NONE)
		# also an agent whose tools leave no room for the computer
		self.switch(True)
		with patch.object(user_agents, "computer_fits", return_value=False):
			self.assertEqual(self.unreadable(key)["message"], web.HINT_NONE)

	def test_the_lines_are_plain_and_name_no_tool(self):
		for line in (web.HINT_COMPUTER, web.HINT_OFFER, web.HINT_NONE):
			with self.subTest(line=line):
				self.assertNotIn("computer_", line)
				self.assertNotIn("web_fetch", line)
				self.assertFalse(set(line) & DASHES)
		self.assertEqual(
			web.HINT_COMPUTER, "This page needs a real browser. Open your computer and read it there."
		)
		self.assertEqual(
			web.HINT_OFFER,
			"This page needs a real browser. Offer to switch on your computer (a card), then read it there.",
		)
		self.assertEqual(web.HINT_NONE, "This page cannot be read here.")

	def test_the_row_is_not_a_second_read_for_the_limit_or_the_persons_list(self):
		agent = self.agent()
		key = self.thread(agent)
		with patch.dict(frappe.conf, {"agents_web_reads_per_day": 1}):
			self.assertTrue(web.check(key, "read", "https://example.com/a")["allowed"])
			self.unreadable(key, "https://example.com/a")
			self.assertEqual(web._used_today(agent.name, "read"), 1)
		rows = web.activity(agent.name, OWNER)
		self.assertEqual([r["target"] for r in rows], ["example.com/a"])

	def test_only_a_read_with_a_short_plain_reason_is_taken(self):
		key = self.thread(self.agent())
		for kind, why in (("search", "status_403"), ("read", "Not Plain!"), ("read", "x" * 40)):
			with self.subTest(kind=kind, why=why), self.assertRaises(frappe.ValidationError):
				web.check(key, kind, "https://example.com", None, why)
		self.assertEqual(frappe.db.count(web.ACTION), 0)

	def test_a_session_that_is_not_a_user_agents_is_refused(self):
		with self.assertRaises(frappe.PermissionError):
			web.check("agent:main:dashboard:x", "read", "https://example.com", None, "thin")

	def test_the_signed_endpoint_passes_the_reason_through(self):
		agent = self.agent()
		key = self.thread(agent)
		with patch("jarvis.api.validate_plugin_request", return_value=key):
			out = api.web_check(kind="read", target="https://example.com/p", unreadable="thin")
		self.assertEqual(out["message"], web.HINT_COMPUTER)
		self.assertEqual(self.web_rows(agent)[0].detail, "unreadable: thin")

	def test_the_same_case_twice_within_seconds_is_one_row(self):
		# the plugin reports from the middleware and from after_tool_call on a runtime that runs both
		agent = self.agent()
		key = self.thread(agent)
		first = self.unreadable(key)
		again = self.unreadable(key)
		self.assertEqual(first, again)
		self.assertEqual(len(self.web_rows(agent, reason="unreadable")), 1)
		self.unreadable(key, why="thin")
		self.unreadable(key, "https://example.com/other")
		self.assertEqual(len(self.web_rows(agent, reason="unreadable")), 3)
		self.age(web.ACTION, 2)
		self.unreadable(key)
		self.assertEqual(len(self.web_rows(agent, reason="unreadable")), 4)

	def test_the_person_never_sees_the_audit_rows(self):
		agent = self.agent()
		self.unreadable(self.thread(agent))
		name = frappe.get_all(web.ACTION, filters={"agent": agent.name}, pluck="name")[0]
		self.assertFalse(frappe.has_permission(web.ACTION, "read", doc=name, user=OTHER))


class TestQuickLookIsMarked(QuickLookCase):
	def open_and_browse(self, key, url="https://example.com/shop"):
		self.ok(self.call("computer_open", key))
		return self.call("computer_browse", key, url=url)

	def test_a_computer_page_after_an_unreadable_read_of_the_same_host_is_a_quick_look(self):
		agent = self.agent()
		key = self.thread(agent)
		self.unreadable(key)
		self.ok(self.open_and_browse(key))
		(browse,) = self.computer_rows(agent, action="browse")
		self.assertEqual((browse.target, browse.ok, browse.detail), ("example.com", 1, "quick_look"))

	def test_www_makes_no_difference_and_a_subdomain_or_another_host_is_not_a_quick_look(self):
		agent = self.agent()
		key = self.thread(agent)
		self.unreadable(key, "https://www.example.com/a")
		self.ok(self.open_and_browse(key, "https://example.com/b"))
		self.ok(self.call("computer_browse", key, url="https://shop.example.com/b"))
		details = [r.detail for r in self.computer_rows(agent, action="browse")]
		self.assertEqual(details, ["quick_look", ""])

	def test_a_read_of_the_host_without_the_reader_result_is_a_quick_look_too(self):
		# where no hook reports the result (no unreadable row), the read itself is the signal
		agent = self.agent()
		key = self.thread(agent)
		web.check(key, "read", "https://example.com/shop?q=1")
		web.check(key, "read", "https://other.com/x")
		self.ok(self.open_and_browse(key))
		self.ok(self.call("computer_browse", key, url="https://shop.example.com/z"))
		details = [r.detail for r in self.computer_rows(agent, action="browse")]
		self.assertEqual(details, ["quick_look read", ""])
		# a refused read is no signal
		frappe.db.delete(ACTION)
		frappe.db.delete(web.ACTION)
		web.check(key, "read", "https://example.com/?token=abcdefgh12345678", "secret")
		self.ok(self.call("computer_browse", key, url="https://example.com/q"))
		self.assertEqual([r.detail for r in self.computer_rows(agent, action="browse")], [""])

	def test_a_browse_with_no_unreadable_read_or_a_stale_one_is_not(self):
		agent = self.agent()
		key = self.thread(agent)
		self.ok(self.open_and_browse(key))
		self.unreadable(key)
		self.age(web.ACTION, web.QUICK_LOOK_MINUTES + 1)
		self.ok(self.call("computer_browse", key, url="https://example.com/x"))
		self.assertEqual([r.detail for r in self.computer_rows(agent, action="browse")], ["", ""])

	def test_another_persons_unreadable_read_does_not_count(self):
		agent = self.agent()
		self.share(agent, OTHER)
		self.unreadable(self.thread(agent, OTHER))
		key = self.thread(agent)
		self.ok(self.open_and_browse(key))
		self.assertEqual([r.detail for r in self.computer_rows(agent, action="browse")], [""])

	def test_an_open_that_finds_no_box_after_an_unreadable_read_is_counted(self):
		agent = self.agent()
		key = self.thread(agent)
		self.unreadable(key)
		self.pool.status_for["acquire"] = 429
		self.ok(self.call("computer_open", key))
		(row,) = self.computer_rows(agent, action="open", ok=0)
		self.assertEqual(row.detail, "quick_look busy")

	def test_a_failed_open_with_no_unreadable_read_is_plain(self):
		agent = self.agent()
		self.pool.status_for["acquire"] = 429
		self.ok(self.call("computer_open", self.thread(agent)))
		(row,) = self.computer_rows(agent, action="open", ok=0)
		self.assertEqual(row.detail, "")

	def test_a_failed_lookup_never_stops_the_action(self):
		agent = self.agent()
		key = self.thread(agent)
		self.unreadable(key)
		with patch.object(web, "recent_unreadable", side_effect=RuntimeError("db")):
			self.ok(self.open_and_browse(key))
		self.assertEqual([r.detail for r in self.computer_rows(agent, action="browse")], [""])


class TestTheNumbers(QuickLookCase):
	def audit(self, agent, kind, allowed, reason="", detail="", target="x"):
		frappe.get_doc(
			{
				"doctype": web.ACTION,
				"agent": agent.name,
				"person": OWNER,
				"kind": kind,
				"target": target,
				"allowed": allowed,
				"reason": reason,
				"detail": detail,
			}
		).insert(ignore_permissions=True)

	def test_the_report_counts_searches_reads_unreadable_and_quick_looks(self):
		agent = self.agent()
		key = self.thread(agent)
		self.audit(agent, "search", 1, detail="results 8; answered: google")
		self.audit(agent, "search", 1, detail="results 0")
		self.audit(agent, "search", 1, detail="results 3; answered: bing; engines down: google")
		self.audit(agent, "search", 1, detail="results 10; answered: google")
		self.audit(agent, "search", 0, reason="service_down")
		self.audit(agent, "search", 0, reason="limit")
		self.audit(agent, "read", 1, target="example.com/a")
		self.audit(agent, "read", 1, target="example.com/b")
		self.audit(agent, "read", 0, reason="guard_secret")
		self.unreadable(key, "https://www.example.com/shop", "status_403")
		self.unreadable(key, "https://other.com/", "thin")
		self.ok(self.call("computer_open", key))
		self.ok(self.call("computer_browse", key, url="https://example.com/shop"))
		self.pool.status_for["acquire"] = 429
		self.call("computer_close", key)
		computer.clear_open_refusal(agent.name, OWNER)
		self.ok(self.call("computer_open", key))
		stats = web.web_stats(days=7)
		total = stats["total"]
		self.assertEqual(
			total["searches"],
			{
				"total": 4,
				"zero_results": 1,
				"engines_down": 1,
				"degraded": 0,
				"service_down": 1,
				"busy": 0,
				"refused": 2,
			},
		)
		self.assertEqual(
			total["reads"],
			{"total": 2, "unreadable": 2, "refused": 1, "followed_by_computer": 2},
		)
		self.assertEqual(total["quick_looks"]["total"], 1)
		self.assertEqual(total["quick_looks"]["confirmed"], 1)
		self.assertEqual(total["quick_looks"]["failed"], 0)
		self.assertEqual(stats["unreadable_why"], {"status_403": 1, "thin": 1})
		self.assertEqual(
			stats["unreadable_hosts"],
			[{"host": "example.com", "count": 1}, {"host": "other.com", "count": 1}],
		)
		today = str(frappe.utils.getdate())
		self.assertEqual(len(stats["per_day"]), 7)
		self.assertEqual(stats["per_day"][today], total)
		self.assertEqual(stats["to"], today)

	def test_a_busy_pool_after_an_unreadable_read_is_a_quick_look_with_no_box(self):
		agent = self.agent()
		key = self.thread(agent)
		self.unreadable(key)
		self.pool.status_for["acquire"] = 429
		self.ok(self.call("computer_open", key))
		self.assertEqual(
			web.web_stats(1)["total"]["quick_looks"],
			{"total": 0, "confirmed": 0, "failed": 0, "no_box": 1},
		)

	def test_reads_followed_by_a_computer_page_of_the_same_host_are_counted_without_the_result(self):
		agent = self.agent()
		key = self.thread(agent)
		web.check(key, "read", "https://example.com/a")
		web.check(key, "read", "https://www.other.com/b")
		web.check(key, "read", "https://third.com/c")
		self.ok(self.call("computer_open", key))
		self.ok(self.call("computer_browse", key, url="https://example.com/a"))
		stats = web.web_stats(1)["total"]
		self.assertEqual(stats["reads"]["total"], 3)
		self.assertEqual(stats["reads"]["followed_by_computer"], 1)
		self.assertEqual(stats["reads"]["unreadable"], 0)
		self.assertEqual(stats["quick_looks"]["total"], 1)
		self.assertEqual(stats["quick_looks"]["confirmed"], 0)

	def test_days_are_bounded_and_old_rows_fall_out(self):
		agent = self.agent()
		key = self.thread(agent)
		self.unreadable(key)
		self.age(web.ACTION, 60 * 24 * 3)
		self.assertEqual(web.web_stats(2)["total"]["reads"]["unreadable"], 0)
		self.assertEqual(web.web_stats(7)["total"]["reads"]["unreadable"], 1)
		self.assertEqual(web.web_stats(0)["days"], 7)
		self.assertEqual(web.web_stats(5000)["days"], web.MAX_STATS_DAYS)
		self.assertEqual(web.web_stats("x")["days"], 7)

	def test_it_is_an_operator_function_not_an_endpoint(self):
		self.assertNotIn(web.web_stats, frappe.whitelisted)


class TestThePersonaAgreesWithTheLine(QuickLookCase):
	def test_the_fullest_agent_says_what_the_line_says(self):
		self.assertIn("the reader says a page needs a real browser", agent_persona.WEB_WITH_COMPUTER)
		self.assertIn("real browser", agent_persona.WHERE_READER_CAN_SWITCH)
		self.assertIn("switch on your computer", agent_persona.WHERE_READER_CAN_SWITCH)
		self.assertIn("switch on your computer", web.HINT_OFFER)
		for text in (agent_persona.WEB_WITH_COMPUTER, agent_persona.WHERE_READER_CAN_SWITCH):
			self.assertFalse(set(text) & DASHES)
			self.assertNotIn("web_fetch", text)

	def test_a_search_agent_without_a_computer_is_told_to_offer_it(self):
		row = frappe.db.get_value(DOCTYPE, self.agent(computer=0).name, "*", as_dict=True)
		tools = user_agents.effective_tools(row)
		body = agent_persona.framework(row, tools=tools, computer=False, web="search")
		self.assertIn(agent_persona.WHERE_READER_CAN_SWITCH, body)
		with_computer = agent_persona.framework(row, tools=tools, computer=True, web="search")
		self.assertNotIn(agent_persona.WHERE_READER_CAN_SWITCH, with_computer)
		self.switch(False)
		self.assertNotIn(
			agent_persona.WHERE_READER_CAN_SWITCH,
			agent_persona.framework(row, tools=tools, computer=False, web="search"),
		)
