"""Step 1 of "search and read the web without the browser" for user agents.

Every agent gets a "Web" extra (``web_enabled``, on by default) that adds the runtime's own page
reader, and its search where the workspace has one, behind the operator's site switch
``agents_web_enabled`` (off by default: nothing changes for a site until it is turned on). The
plugin's web guard asks ``jarvis.api.web_check`` once per search or page read: the person, both
switches and the daily limits are checked there and one ``Jarvis Web Action`` row is written.
No model is called.
"""

from __future__ import annotations

import itertools
import json
import os
import re
from unittest.mock import patch

import frappe
import requests
from frappe.utils import add_days, add_to_date, now_datetime

from jarvis import api
from jarvis.agents import api_agents, api_web, parity, self_settings, web
from jarvis.agents import web_search_client as client
from jarvis.chat import agent_persona, user_agent_sync, user_agents
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_self_knowledge import FORBIDDEN, SiteOffers, scannable, stand_in
from jarvis.tests.test_agents_self_settings import SettingsCase
from jarvis.tools import _agent_run_ctx

CHANGE = user_agents.LEVEL_CHANGE
CUSTOM = user_agents.LEVEL_CUSTOM
ON = {"agents_web_enabled": 1, "agents_web_search_url": "", "agents_web_search_token": ""}
SERVICE = {"agents_web_search_url": "http://127.0.0.1:18850", "agents_web_search_token": "t" * 40}
SEARCH = {"agents_web_enabled": 1, **SERVICE}
COMPUTER_TOOLS = set(user_agents.COMPUTER_TOOLS)


def conf(values):
	return patch.dict(frappe.conf, values)


def no_conf():
	"""Neither web key in site config, whatever the bench has."""
	return patch.dict(
		frappe.conf, {"agents_web_enabled": 0, "agents_web_search_url": "", "agents_web_search_token": ""}
	)


def framework(row, web_mode: str, computer: bool | None = None) -> str:
	tools = user_agents.effective_tools(row)
	on = COMPUTER_TOOLS <= set(tools) if computer is None else computer
	# The 13-rule block (goals): the size checks measure the longest house rules.
	return agent_persona.framework(row, tools=tools, computer=on, web=web_mode, goals=True)


class WebCase(SettingsCase):
	def entry(self, name):
		agent_id = frappe.db.get_value(DOCTYPE, name, "agent_id")
		return next(e for e in user_agent_sync.build_payload() if e["id"] == agent_id)

	def key_of(self, conv) -> str:
		return frappe.db.get_value("Jarvis Conversation", conv, "session_key")

	def rows(self, **filters):
		return frappe.get_all(
			web.ACTION,
			filters={"agent": self.agent.name, **filters},
			fields=["person", "kind", "target", "allowed", "reason"],
			order_by="creation asc",
		)

	def setUp(self):
		super().setUp()
		frappe.db.delete(web.ACTION)


# --------------------------------------------------------------------------- #
# the switch, the sync payload and the room under the cap
# --------------------------------------------------------------------------- #
class TestTheWebExtra(WebCase):
	def test_nothing_changes_while_the_operator_switch_is_off(self):
		with no_conf():
			entry = self.entry(self.agent.name)
			self.assertFalse(web.enabled())
			row = frappe.db.get_value(DOCTYPE, self.agent.name, "*", as_dict=True)
			tools = user_agents.effective_tools(row)
			computer = COMPUTER_TOOLS <= set(tools)
			# Like with like: the house rules as the push gate gave them (goals or not).
			goals = bool(set(user_agents.GOAL_TOOLS) & set(entry["tools_allow"]))
			old_body = agent_persona.compose(row, tools=tools, computer=computer, goals=goals)
		self.assertNotIn("web_fetch", entry["tools_allow"])
		self.assertNotIn("web_search", entry["tools_allow"])
		self.assertEqual(entry["body"], old_body)
		self.assertTrue(all(t.startswith(user_agents.TOOL_PREFIX) for t in entry["tools_allow"]))

	def test_the_site_switch_gives_the_reader_and_search_only_with_a_source(self):
		with conf(ON):
			read_only = self.entry(self.agent.name)["tools_allow"]
		with conf(SEARCH):
			both = self.entry(self.agent.name)["tools_allow"]
		self.assertEqual(read_only[-1:], ["web_fetch"])
		self.assertNotIn("jarvis__web_search", read_only)
		self.assertEqual(both[-2:], ["web_fetch", "jarvis__web_search"])
		# never prefixed, never stored as picks
		self.assertNotIn("jarvis__web_fetch", both)
		self.assertNotIn("web", frappe.db.get_value(DOCTYPE, self.agent.name, "tools_json") or "")

	def test_the_agent_switch_is_on_by_default_and_turns_it_off(self):
		self.assertEqual(cint_of(self.agent.web_enabled), 1)
		self.assertTrue(web.switch_on({}))
		self.assertTrue(web.switch_on({"web_enabled": None}))
		frappe.db.set_value(DOCTYPE, self.agent.name, "web_enabled", 0)
		with conf(SEARCH):
			allow = set(self.entry(self.agent.name)["tools_allow"])
			self.assertFalse({"web_fetch", "jarvis__web_search"} & allow)

	def test_search_needs_the_search_service_in_site_config_whatever_the_model(self):
		with conf(SEARCH):
			self.assertEqual(web.search_source(), "service")
			self.assertTrue(web.search_for({"model_ref": ""}))
			self.assertTrue(web.search_for({"model_ref": "openai/gpt-5"}))
		with conf({**ON, "agents_web_search_url": "", "agents_web_search_token": ""}):
			self.assertFalse(web.search_for({"model_ref": ""}))
		for half in ({"agents_web_search_url": "http://x:1"}, {"agents_web_search_token": "t" * 40}):
			with conf({**ON, "agents_web_search_url": "", "agents_web_search_token": "", **half}):
				self.assertEqual(web.search_source(), "", half)

	def test_the_web_gives_way_when_the_other_tools_fill_the_cap(self):
		full = [f"t{i}" for i in range(user_agents.MAX_TOOLS - 1)]
		row = frappe._dict(enabled=1, web_enabled=1, model_ref="")
		with conf(SEARCH):
			self.assertEqual(web.tools_for(row, full), [])
			self.assertEqual(web.tools_for(row, full[:-1]), ["web_fetch", "jarvis__web_search"])
		with conf(ON):
			self.assertEqual(web.tools_for(row, full), ["web_fetch"])
			self.assertEqual(web.tools_for(row, full + ["t63"]), [])

	def test_a_switch_change_marks_the_agent_pending_and_the_dto_says_it(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "sync_status", "Synced")
		with conf(SEARCH):
			out = self.api(api_agents.update_agent, OWNER, self.agent.name, web_enabled=0)
			self.assertEqual(out["sync"]["status"], "Pending")
			self.assertFalse(out["web_enabled"])
			self.assertTrue(out["web_available"])
			self.assertTrue(out["web_search_available"])
		with no_conf():
			out = self.api(api_agents.get_agent, OWNER, self.agent.name)
			self.assertFalse(out["web_available"])
			self.assertFalse(out["web_search_available"])

	def test_an_operator_switch_change_marks_every_enabled_agent_pending_and_pushes_once(self):
		off = self.make_agent(agent_name="Off agent", enabled=0)
		frappe.db.set_value(DOCTYPE, self.agent.name, "sync_status", "Synced")
		self.sync.reset_mock()
		web.on_site_switch_changed()
		self.assertEqual(frappe.db.get_value(DOCTYPE, self.agent.name, "sync_status"), "Pending")
		self.assertEqual(frappe.db.get_value(DOCTYPE, off.name, "sync_status"), off.sync_status)
		self.sync.assert_called_once()
		self.flag(False)
		self.sync.reset_mock()
		web.on_site_switch_changed()
		self.sync.assert_not_called()

	def test_the_parity_table_has_the_web_row(self):
		row = next(r for r in parity.rows() if r["key"] == "web")
		self.assertEqual(
			(row["how"], row["tool"], row["when"]), (parity.CHAT, "web_search, web_fetch", "web")
		)
		self.assertIn("web", next(r for r in parity.rows() if r["key"] == "extras_off")["what"])


def cint_of(value) -> int:
	return int(value or 0)


# --------------------------------------------------------------------------- #
# the agent switches the web from its own chat
# --------------------------------------------------------------------------- #
class TestMySettingsWeb(WebCase):
	def test_off_at_once_and_on_with_a_card(self):
		conv = self.thread()
		with conf(ON):
			r, token, _c = self.settings({"action": "show"}, conv=conv)
			self.assertTrue(r["data"]["switches"]["web"])
			r, token, _c = self.settings({"action": "off", "what": "web"}, conv=conv)
			self.assertTrue(r["ok"], r)
			self.assertIsNone(token)
			self.assertEqual(self.value("web_enabled"), 0)
			r, token, card = self.settings({"action": "on", "what": "web"}, conv=conv)
			self.assertIsNotNone(token)
			self.assertIn("web search", card["headline"].lower())
			self.assertEqual(self.value("web_enabled"), 0)
			self.confirm(token)
			self.assertEqual(self.value("web_enabled"), 1)

	def test_the_web_is_not_a_switch_while_the_site_has_it_off(self):
		conv = self.thread()
		with no_conf():
			r, _t, _c = self.settings({"action": "show"}, conv=conv)
			self.assertNotIn("web", r["data"]["switches"])
			r, _t, _c = self.settings({"action": "off", "what": "web"}, conv=conv)
			self.assertFalse(r["ok"])
		self.assertIn("web", self_settings.SWITCHES)


# --------------------------------------------------------------------------- #
# the persona
# --------------------------------------------------------------------------- #
class TestWebPersona(WebCase):
	LEAD = (
		"To find things on the web, search, open the best pages and check them before you answer. "
		"Use your computer only when a site needs clicking or a login, or the reader says a page needs a "
		"real browser; on a robot check, take a screenshot and click it at x,y once yourself; if it stays, ask the person to take control. One entry per business; a directory or listing is a "
		"source, not an answer. Name each site, never the search engine. Never invent."
	)

	def combinations(self):
		for memory, comp, routines, apps, files, telegram in itertools.product((0, 1), repeat=6):
			yield {
				"memory_enabled": memory,
				"computer": comp,
				"computer_in_routines": comp,  # the routine line is part of the fullest agent
				"routines_enabled": routines,
				"apps_enabled": apps,
				"files_enabled": files,
				"telegram_enabled": telegram,
			}

	def test_search_with_the_computer_says_the_owners_words_and_drops_the_search_engine(self):
		with SiteOffers():
			text = framework(stand_in(computer=1), "search")
		self.assertIn(self.LEAD, text)
		self.assertIn("is on the web: search the web.", text)
		self.assertNotIn("use your computer.", text)
		self.assertNotIn("To research, open", text)
		self.assertNotIn("robot check or finds nothing twice", text)
		self.assertIn("search the web", text.split("In short: I ")[1])

	def test_search_says_to_read_the_best_pages_one_entry_per_business_and_the_site_not_the_engine(self):
		for comp in (0, 1):
			with SiteOffers():
				text = framework(stand_in(computer=comp), "search")
			with self.subTest(computer=comp):
				self.assertIn("open the best pages and check them before you answer", text)
				self.assertIn("One entry per business", text)
				self.assertIn("a directory or listing is a source, not an answer", text)
				self.assertIn("never the search engine", text)

	def test_search_without_the_computer_has_no_browser_sentences(self):
		with SiteOffers(computer_on=False):
			text = framework(stand_in(), "search")
		self.assertIn(agent_persona.WEB_SEARCH, text)
		self.assertIn(agent_persona.WEB_RESEARCH, text)
		self.assertIn(agent_persona.WEB_NO_DATA, text)
		self.assertNotIn("Open your computer", text)
		self.assertIn("is on the web: search the web.", text)

	def test_the_reader_only_says_it_cannot_search(self):
		with SiteOffers(computer_on=False):
			text = framework(stand_in(), "read")
		self.assertIn("You can read a page when you have its address; you cannot search.", text)
		self.assertNotIn("search the web.", text)
		self.assertIn("read web pages", text.split("In short: I ")[1])
		with SiteOffers(computer_on=True):
			can_switch = framework(stand_in(), "read", computer=False)
		self.assertIn(agent_persona.WHERE_SEARCH_CAN_SWITCH, can_switch)

	def test_the_computer_without_search_keeps_the_browser_search_wording(self):
		with SiteOffers():
			for mode in ("", "read"):
				with self.subTest(web=mode):
					text = framework(stand_in(computer=1), mode)
					self.assertIn("is on the web: use your computer.", text)
					self.assertIn("To research, open https://www.bing.com/search?q=...", text)
					self.assertIn(agent_persona.ERP_DATA, text)

	def test_neither_says_it_cannot_reach_the_outside_world(self):
		with SiteOffers(computer_on=False):
			text = agent_persona.framework(stand_in(), tools=["get_list"], computer=False, web="")
		self.assertIn("You cannot reach the outside world", text)

	def test_web_off_is_the_old_text_byte_for_byte(self):
		with SiteOffers():
			for c in self.combinations():
				row = stand_in(**c)
				tools = user_agents.effective_tools(row)
				on = COMPUTER_TOOLS <= set(tools)
				self.assertEqual(
					agent_persona.framework(row, tools=tools, computer=on),
					agent_persona.framework(row, tools=tools, computer=on, web=""),
				)

	def test_every_combination_keeps_the_budget_and_the_ceiling(self):
		worst = {}
		for site in ("google", "bing", "duckduckgo"):
			for mode in ("", "read", "search"):
				with conf({"computer_search": site, **(ON if mode else {})}):
					with SiteOffers(computer_on=False):
						plain = len(framework(stand_in(), mode))
					with SiteOffers():
						longest = max(
							len(framework(stand_in(computer_sites_mode=sites, **c), mode))
							for c in self.combinations()
							for sites in ("any", "list")
						)
				worst[(site, mode)] = longest
				with self.subTest(site=site, web=mode):
					self.assertLessEqual(plain, agent_persona.FRAMEWORK_BUDGET, "a default agent")
					self.assertLessEqual(longest, agent_persona.FRAMEWORK_CEILING, "the fullest agent")

	def test_telegram_changes_web_and_the_computer_together_keep_the_ceiling(self):
		"""After the Telegram approve work (Amendments 27): the fullest agent, every switch on."""
		longest = 0
		for site in ("google", "bing", "duckduckgo"):
			for mode in ("", "read", "search"):
				with (
					conf({"computer_search": site, **(ON if mode else {})}),
					SiteOffers(),
					patch("jarvis.agents.telegram_cards.site_on", return_value=True),
				):
					for c in self.combinations():
						for extra in ({"telegram_changes": 0}, {"telegram_changes": 1}):
							for sites in ("any", "list"):
								row = stand_in(computer_sites_mode=sites, **c, **extra)
								longest = max(longest, len(framework(row, mode)))
		self.assertLessEqual(longest, agent_persona.FRAMEWORK_CEILING)

	def test_an_agent_with_the_web_switched_off_offers_it_only_without_the_computer(self):
		with conf(ON), SiteOffers(computer_on=False), patch.object(web, "enabled", return_value=True):
			off = framework(stand_in(web_enabled=0), "")
			with_computer = framework(stand_in(web_enabled=0, computer=1), "", computer=True)
		self.assertIn("web search (Extras)", off)
		self.assertNotIn("web search (Extras)", with_computer)

	def test_no_web_text_uses_a_forbidden_word_a_dash_or_the_runtime_name(self):
		for mode in ("read", "search"):
			for comp in (0, 1):
				with SiteOffers():
					text = framework(stand_in(computer=comp), mode)
				clean = scannable(text)
				with self.subTest(web=mode, computer=comp):
					self.assertIsNone(FORBIDDEN.search(clean), FORBIDDEN.search(clean))
					self.assertNotRegex(text, "[\u2013\u2014]")
					self.assertNotIn("open" + "claw", text.lower())
					self.assertNotIn("web_search", text)
					self.assertNotIn("web_fetch", text)


# --------------------------------------------------------------------------- #
# the check the plugin's guard calls, the limits and the audit
# --------------------------------------------------------------------------- #
class TestWebCheck(WebCase):
	def check(self, conv, kind="search", target="polo t-shirt makers in Tirupur", rule=None):
		return web.check(self.key_of(conv), kind, target, rule)

	def test_an_allowed_search_and_read_write_one_row_each(self):
		conv = self.thread()
		with conf(SEARCH):
			self.assertEqual(self.check(conv), {"allowed": True, "message": ""})
			out = self.check(conv, "read", "https://www.example.com/makers/list?token=abc&page=2")
		self.assertTrue(out["allowed"])
		rows = self.rows()
		self.assertEqual(
			[(r.kind, r.allowed, r.person) for r in rows], [("search", 1, OWNER), ("read", 1, OWNER)]
		)
		self.assertEqual(rows[0].target, "polo t-shirt makers in Tirupur")
		# the host and path only: never the query string
		self.assertEqual(rows[1].target, "www.example.com/makers/list")

	def test_the_runtime_names_are_accepted_as_kinds(self):
		conv = self.thread()
		with conf(SEARCH):
			self.assertTrue(web.check(self.key_of(conv), "web_search", "cotton yarn price", None)["allowed"])
			self.assertTrue(
				web.check(self.key_of(conv), "jarvis__web_search", "cotton yarn price", None)["allowed"]
			)
			self.assertTrue(web.check(self.key_of(conv), "web_fetch", "https://example.com", None)["allowed"])
		with conf(SEARCH), self.assertRaises(frappe.ValidationError):
			web.check(self.key_of(conv), "browse", "x", None)

	def test_a_guard_refusal_is_recorded_with_its_rule_and_never_counted(self):
		conv = self.thread()
		with conf(SEARCH):
			out = self.check(conv, target="mail a@b.com and c@d.com", rule="email")
		self.assertEqual(out, {"allowed": False, "message": web.NOT_TO_WEB})
		row = self.rows()[0]
		self.assertEqual((row.allowed, row.reason), (0, "guard_email"))
		with conf(SEARCH):
			self.check(conv, rule="Not A Rule!")
		self.assertEqual(self.rows()[-1].reason, "guard")
		self.assertEqual(web._used_today(self.agent.name, web.SEARCH), 0)

	def test_each_switch_refuses_in_its_own_words(self):
		conv = self.thread()
		with no_conf():
			self.assertEqual(self.check(conv)["message"], web.WEB_SITE_OFF)
		with conf(ON):
			self.assertEqual(self.check(conv)["message"], web.NO_SEARCH)
			self.assertTrue(self.check(conv, "read", "https://example.com/a")["allowed"])
		frappe.db.set_value(DOCTYPE, self.agent.name, "web_enabled", 0)
		with conf(SEARCH):
			self.assertEqual(self.check(conv)["message"], web.WEB_OFF)
		frappe.db.set_value(DOCTYPE, self.agent.name, {"web_enabled": 1, "enabled": 0})
		with conf(SEARCH):
			self.assertEqual(self.check(conv)["message"], web.NOT_THIS_AGENT)
		reasons = [r.reason for r in self.rows()]
		self.assertEqual(reasons, ["site_off", "no_search", "", "agent_off", "not_this_agent"])

	def test_the_workspace_own_hosts_and_addresses_without_a_public_name_are_refused(self):
		conv = self.thread()
		# The site's own name is among the own hosts, as it is for real (the last case below).
		own = {"erp.acme.com", "admin.example.net", frappe.local.site}
		with conf(SEARCH), patch.object(web, "own_hosts", return_value=own):
			for target, reason in (
				("https://erp.acme.com/app/customer", "own_site"),
				("https://admin.example.net/api", "own_site"),
				("https://eu.admin.example.net/x", "own_site"),
				("http://10.0.0.5/", "bad_address"),
				("ftp://example.com/file", "bad_address"),
				("not an address", "bad_address"),
				(
					f"https://{frappe.local.site}/x",
					"bad_address" if frappe.local.site.endswith(".localhost") else "own_site",
				),
			):
				with self.subTest(target=target):
					out = self.check(conv, "read", target)
					self.assertFalse(out["allowed"])
					self.assertEqual(self.rows()[-1].reason, reason)
			self.assertEqual(self.check(conv, "read", "https://erp.acme.com/x")["message"], web.OWN_SITE)
		self.assertIn(frappe.local.site, web.own_hosts())

	def test_the_shared_host_vectors(self):
		"""The same list the plugin's web guard is tested with (keep both copies identical)."""
		path = os.path.join(os.path.dirname(__file__), "web_host_vectors.json")
		with open(path) as fh:
			vectors = json.load(fh)
		with patch.object(web, "own_hosts", return_value={"erp.acme.com"}):
			for url in vectors["pass"]:
				with self.subTest(url=url):
					self.assertEqual(web._address_problem(url), "")
			for url in vectors["refuse"]:
				with self.subTest(url=url):
					self.assertEqual(web._address_problem(url), "bad_address")
			self.assertEqual(web._address_problem("https://erp.acme.com./x"), "own_site")
			self.assertEqual(web._address_problem("https://eu.ERP.acme.com/x"), "own_site")

	def test_the_daily_limits_per_agent(self):
		conv = self.thread()
		with conf({**SEARCH, "agents_web_searches_per_day": 2, "agents_web_reads_per_day": 1}):
			self.assertEqual(web.limits(), {"search": 2, "read": 1})
			self.assertTrue(self.check(conv)["allowed"])
			self.assertTrue(self.check(conv)["allowed"])
			self.assertEqual(self.check(conv)["message"], web.SEARCH_LIMIT)
			self.assertTrue(self.check(conv, "read", "https://example.com")["allowed"])
			self.assertEqual(self.check(conv, "read", "https://example.com")["message"], web.READ_LIMIT)
			# yesterday's calls do not count
			frappe.db.sql(
				f"UPDATE `tab{web.ACTION}` SET creation=%s WHERE agent=%s",
				(add_days(now_datetime(), -1), self.agent.name),
			)
			self.assertTrue(self.check(conv)["allowed"])
		with conf({**SEARCH, "agents_web_searches_per_day": "x", "agents_web_reads_per_day": -3}):
			self.assertEqual(web.limits(), {"search": 60, "read": 200})

	def test_the_limit_is_per_agent_for_every_person(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "visibility", "Shared")
		mine, theirs = self.thread(OWNER), self.thread(OTHER)
		with conf({**SEARCH, "agents_web_searches_per_day": 1}):
			self.assertTrue(self.check(mine)["allowed"])
			self.assertFalse(self.check(theirs)["allowed"])

	def test_what_is_stored_is_short_and_hides_long_codes(self):
		long_code = "sk_live_" + "A1b2C3d4" * 6
		self.assertEqual(web.clean_target("search", f"price list {long_code}"), "price list [hidden]")
		self.assertEqual(web.clean_target("read", "https://user:pw@Example.COM/a/b?x=1#f"), "example.com/a/b")
		self.assertEqual(len(web.clean_target("search", "word " * 100)), web.MAX_TARGET)

	def test_a_session_that_is_not_a_user_agents_is_refused(self):
		for key in ("agent:main:dashboard:x", "agent:agent-u-0000000000:dashboard:nobody", "", None):
			with self.subTest(key=key), conf(SEARCH), self.assertRaises(frappe.PermissionError):
				web.check(key, "search", "x", None)

	def test_the_endpoint_answers_what_the_check_says_and_403_on_a_bad_session(self):
		conv = self.thread()
		key = self.key_of(conv)
		with conf(SEARCH), patch("jarvis.api.validate_plugin_request", return_value=key):
			out = api.web_check(kind="search", target="cotton yarn")
		self.assertEqual(out, {"allowed": True, "message": ""})
		with conf(SEARCH), patch("jarvis.api.validate_plugin_request", return_value="agent:main:x"):
			out = api.web_check(kind="search", target="cotton yarn")
		self.assertEqual(frappe.local.response.http_status_code, 403)
		self.assertNotIn("allowed", out)
		frappe.local.response.http_status_code = 200

	def test_the_person_sees_only_their_own_activity(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "visibility", "Shared")
		mine, theirs = self.thread(OWNER), self.thread(OTHER)
		with conf(SEARCH):
			self.check(mine, target="mine")
			self.check(theirs, target="theirs")
		with _as(OWNER):
			rows = api_web.list_web_activity(self.agent.name)["data"]
		self.assertEqual([r["target"] for r in rows], ["mine"])
		self.assertEqual(set(rows[0]), {"at", "kind", "target", "allowed"})
		with _as(OTHER):
			self.assertEqual(
				[r["target"] for r in api_web.list_web_activity(self.agent.name)["data"]], ["theirs"]
			)

	def test_a_new_doctype_row_is_server_state_and_person_only(self):
		conv = self.thread()
		with conf(SEARCH):
			self.check(conv)
		name = frappe.get_all(web.ACTION, filters={"agent": self.agent.name}, pluck="name")[0]
		self.assertTrue(frappe.has_permission(web.ACTION, "read", doc=name, user="Administrator"))
		self.assertFalse(frappe.has_permission(web.ACTION, "read", doc=name, user=OTHER))
		self.assertTrue(re.fullmatch(r"[0-9a-z]+", name))
		self.assertEqual(json.loads(json.dumps(web.KINDS))["web_fetch"], "read")


# --------------------------------------------------------------------------- #
# step 2: the search tool, the site's search service and its client
# --------------------------------------------------------------------------- #

GOOD = {
	"results": [
		{
			"title": "Acme Knits",
			"url": "https://acmeknits.example/?utm_source=x&id=7#top",
			"snippet": "Polo makers",
			"engine": "google",
		},
		{
			"title": "Acme Knits again",
			"url": "https://acmeknits.example/?id=7&fbclid=abc",
			"snippet": "dup",
			"engine": "bing",
		},
		{"title": "Inside", "url": "http://10.1.2.3/admin", "snippet": "x", "engine": "bing"},
		{"title": "Local", "url": "http://intranet/", "snippet": "x", "engine": "bing"},
		{"title": "Own", "url": "https://erp.acme.com/app", "snippet": "x", "engine": "bing"},
		{"title": "Script", "url": "javascript:alert(1)", "snippet": "x", "engine": "bing"},
		{"title": "T" * 400, "url": "https://long.example/p", "snippet": "S" * 900, "engine": "brave"},
		"junk",
	],
	"unresponsive_engines": ["duckduckgo"],
}


class FakeService:
	"""The search service, answering from a list of ``(status, body)``; an Exception raises."""

	def __init__(self, *answers):
		self.answers = list(answers)
		self.calls = []

	def __call__(self, url, body, headers, timeout):
		self.calls.append({"url": url, "body": body, "headers": headers, "timeout": timeout})
		answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
		if isinstance(answer, Exception):
			raise answer
		return answer


class TestSearchServiceClient(WebCase):
	def query(self, fake, **kw):
		with (
			conf(SEARCH),
			patch.object(client, "_transport", fake),
			patch.object(web, "own_hosts", return_value={"erp.acme.com"}),
		):
			return client.query(kw.pop("q", "polo makers"), **kw)

	def test_success_is_cleaned_deduped_capped_and_has_no_internal_hosts(self):
		fake = FakeService((200, GOOD))
		out = self.query(fake, count=8, site="indiamart.com", fresh="week")
		urls = [r["url"] for r in out["results"]]
		self.assertEqual(urls, ["https://acmeknits.example/?id=7", "https://long.example/p"])
		long = out["results"][1]
		self.assertEqual(len(long["snippet"]), client.MAX_SNIPPET)
		self.assertEqual(len(long["title"]), client.MAX_TITLE)
		self.assertEqual(set(out["results"][0]), {"title", "url", "snippet", "engine"})
		self.assertEqual(out["unresponsive_engines"], ["duckduckgo"])
		call = fake.calls[0]
		self.assertEqual(call["url"], "http://127.0.0.1:18850/v1/search")
		self.assertEqual(
			call["body"],
			{
				"query": "polo makers",
				"count": 8,
				"site": "indiamart.com",
				"fresh": "week",
				"language": client.site_language(),
			},
		)
		self.assertEqual(call["headers"]["Authorization"], "Bearer " + "t" * 40)
		self.assertEqual(call["headers"]["X-Jarvis-Site"], frappe.local.site)
		self.assertEqual(call["timeout"], client.TIMEOUT_S)

	def test_one_retry_then_the_plain_failure(self):
		for answers in (
			((502, {"error": "search_unavailable"}),),
			(OSError("reset"),),
			((200, None),),
			((200, {"results": "nope"}),),
		):
			fake = FakeService(*answers)
			with self.subTest(answers=answers), self.assertRaises(client.SearchUnavailable):
				self.query(fake)
			self.assertEqual(len(fake.calls), 2)
		fake = FakeService(OSError("reset"), (200, GOOD))
		self.assertEqual(len(self.query(fake)["results"]), 2)

	def test_a_timeout_is_not_retried_so_a_paid_call_is_not_repeated(self):
		for error in (TimeoutError("slow"), requests.exceptions.ReadTimeout("slow")):
			fake = FakeService(error, (200, GOOD))
			with self.subTest(error=type(error)), self.assertRaises(client.SearchUnavailable):
				self.query(fake)
			self.assertEqual(len(fake.calls), 1)
		self.assertEqual(client.TIMEOUT_S, 10)

	def test_a_refusal_of_the_service_is_not_retried(self):
		for status in (400, 401, 429):
			fake = FakeService((status, {"error": "x"}))
			with self.subTest(status=status), self.assertRaises(client.SearchUnavailable):
				self.query(fake)
			self.assertEqual(len(fake.calls), 1)

	def test_the_language_hint_is_the_sites_language_and_country(self):
		def settings(lang, country):
			values = {"language": lang, "country": country}
			return patch.object(frappe.db, "get_single_value", side_effect=lambda dt, f, *a, **k: values[f])

		with settings("en", "India"), patch.object(frappe.db, "get_value", return_value="in"):
			self.assertEqual(client.site_language(), "en-IN")
		with settings("fr-FR", None):
			self.assertEqual(client.site_language(), "fr")
		with settings("english!", "India"), patch.object(frappe.db, "get_value", return_value="in"):
			self.assertEqual(client.site_language(), "en-IN")
		with settings("en", "Nowhere"), patch.object(frappe.db, "get_value", return_value="xyz"):
			self.assertEqual(client.site_language(), "en")
		with patch.object(frappe.db, "get_single_value", side_effect=RuntimeError):
			self.assertEqual(client.site_language(), "en")

	def test_tracking_parameters_are_stripped(self):
		self.assertEqual(
			client.strip_tracking("https://a.example/p?utm_medium=x&gclid=1&q=shirts&mc_eid=2#frag"),
			"https://a.example/p?q=shirts",
		)
		self.assertEqual(client.strip_tracking("https://a.example/"), "https://a.example/")

	def test_not_configured_is_unavailable_without_a_call(self):
		fake = FakeService((200, GOOD))
		with conf(ON), patch.object(client, "_transport", fake), self.assertRaises(client.SearchUnavailable):
			client.query("x")
		self.assertEqual(fake.calls, [])

	def test_the_transport_posts_json_and_never_follows_a_redirect(self):
		import requests

		resp = type("R", (), {"status_code": 200, "json": lambda self: {"results": []}})()
		with patch.object(requests, "post", return_value=resp) as post:
			self.assertEqual(
				client._transport("http://x/v1/search", {"query": "a"}, {"H": "1"}, 5), (200, {"results": []})
			)
		self.assertFalse(post.call_args.kwargs["allow_redirects"])
		bad = type("R", (), {"status_code": 200, "json": lambda self: (_ for _ in ()).throw(ValueError())})()
		with patch.object(requests, "post", return_value=bad):
			self.assertEqual(client._transport("http://x", {}, {}, 5), (200, None))


class TestTheSearchTool(WebCase):
	def search(self, conv, fake, **args):
		_agent_run_ctx.set_session_key(self.key_of(conv))
		with conf(SEARCH), patch.object(client, "_transport", fake), _as(OWNER):
			return web.search(**args)

	def test_a_search_answers_the_compact_list_and_writes_one_row(self):
		conv = self.thread()
		fake = FakeService((200, GOOD))
		out = self.search(conv, fake, query="polo makers Tirupur", count=3)
		self.assertTrue(out["done"])
		self.assertEqual(out["results"][0]["url"], "https://acmeknits.example/?id=7")
		self.assertNotIn("unresponsive_engines", out)
		for hit in out["results"]:
			self.assertEqual(set(hit), {"title", "url", "snippet"}, "no search engine name for the model")
		row = self.rows()[-1]
		self.assertEqual((row.kind, row.allowed, row.target), ("search", 1, "polo makers Tirupur"))
		detail = frappe.db.get_value(web.ACTION, {"agent": self.agent.name}, "detail")
		self.assertIn("duckduckgo", detail)
		self.assertIn(
			"answered: bing, brave, google", detail, "the engines that answered stay in the audit row"
		)
		self.assertEqual(fake.calls[0]["body"]["count"], 3)

	def test_the_service_down_is_a_plain_sentence_and_not_counted(self):
		conv = self.thread()
		out = self.search(conv, FakeService((502, {})), query="cotton yarn")
		self.assertEqual(out, {"done": False, "message": client.NOT_ANSWERING})
		self.assertEqual(self.rows()[-1].reason, "service_down")
		self.assertEqual(web._used_today(self.agent.name, web.SEARCH), 0)

	def test_switches_limits_and_bad_arguments_refuse_before_the_service(self):
		conv = self.thread()
		fake = FakeService((200, GOOD))
		with conf({"agents_web_searches_per_day": 1}):
			self.assertTrue(self.search(conv, fake, query="a")["done"])
			out = self.search(conv, fake, query="b")
		self.assertEqual(out, {"done": False, "message": web.SEARCH_LIMIT})
		for args, sentence in (
			({"query": ""}, web.BAD_QUERY),
			({"query": "x" * 201}, web.BAD_QUERY),
			({"query": "a", "site": "http://10.0.0.1/"}, web.BAD_SITE),
			({"query": "a", "fresh": "hour"}, web.BAD_FRESH),
			({"query": "!!g polo makers"}, web.BAD_QUERY),
			({"query": "polo !go"}, web.BAD_QUERY),
		):
			with self.subTest(args=args):
				self.assertEqual(self.search(conv, fake, **args), {"done": False, "message": sentence})
				self.assertEqual(self.rows()[-1].reason, "bad_args")
		self.assertEqual(len(fake.calls), 1)
		frappe.db.set_value(DOCTYPE, self.agent.name, "web_enabled", 0)
		self.assertEqual(self.search(conv, fake, query="c"), {"done": False, "message": web.WEB_OFF})

	def test_the_real_tool_gate_runs_it_without_a_card_and_writes_one_row(self):
		conv = self.thread()
		fake = FakeService((200, GOOD))
		with conf(SEARCH), patch.object(client, "_transport", fake):
			r, token, card = self.call("web_search", {"query": "polo makers Tirupur", "count": 2}, conv=conv)
		self.assertTrue(r["ok"], r)
		self.assertIsNone(token)
		self.assertIsNone(card)
		self.assertEqual(r["data"]["results"][0]["url"], "https://acmeknits.example/?id=7")
		self.assertEqual([(x.kind, x.allowed) for x in self.rows()], [("search", 1)])
		with conf(ON), patch.object(client, "_transport", fake):
			r, _t, _c = self.call("web_search", {"query": "a"}, conv=conv)
		# the tool answers a plain failure (call_tool's own tool_refusal is tested above)
		self.assertEqual(r["data"], {"done": False, "message": web.NO_SEARCH})

	def test_only_a_user_agent_session_may_search(self):
		_agent_run_ctx.clear_session_key()
		with conf(SEARCH), _as(OWNER), self.assertRaises(frappe.PermissionError):
			web.search(query="a")

	def test_the_tool_is_registered_and_refused_outside_the_agents_switch(self):
		from jarvis.chat.collaboration_tools import tool_kind
		from jarvis.tools.registry import list_tools

		self.assertIn("web_search", list_tools())
		self.assertEqual(tool_kind("web_search"), "refused")
		conv = self.thread()
		key = self.key_of(conv)
		with conf(SEARCH):
			self.assertIsNone(user_agents.tool_refusal(key, OWNER, "web_search"))
		with conf(ON):
			self.assertEqual(user_agents.tool_refusal(key, OWNER, "web_search"), web.NO_SEARCH)
		frappe.db.set_value(DOCTYPE, self.agent.name, "web_enabled", 0)
		with conf(SEARCH):
			self.assertEqual(user_agents.tool_refusal(key, OWNER, "web_search"), web.WEB_OFF)
		with no_conf():
			self.assertEqual(user_agents.tool_refusal(key, OWNER, "web_search"), web.WEB_SITE_OFF)

	def test_the_tool_module_passes_its_arguments(self):
		from jarvis.tools.web_search import web_search

		with patch.object(web, "search", return_value={"done": True}) as s:
			self.assertEqual(web_search(query="a", count=2, site="x.com", fresh="day"), {"done": True})
		s.assert_called_once_with(query="a", count=2, site="x.com", fresh="day")

	def test_the_persona_searches_with_the_service_and_keeps_the_ceiling(self):
		with conf(SEARCH):
			row = stand_in()
			self.assertEqual(web.mode_of(web.tools_for(frappe._dict(row, enabled=1), [])), "search")
		with conf(ON):
			self.assertEqual(web.mode_of(web.tools_for(frappe._dict(row, enabled=1), [])), "read")


# --------------------------------------------------------------------------- #
# search hardening: degraded answers, the busy ceiling, the alert
# --------------------------------------------------------------------------- #
def _service_answer(**extra):
	return {"results": GOOD["results"][:1], "unresponsive_engines": ["google", "bing"], **extra}


class TestSearchHardening(WebCase):
	def setUp(self):
		super().setUp()
		frappe.db.delete("Error Log", {"method": web.ALERT_TITLE})

	def search(self, conv, fake, **args):
		_agent_run_ctx.set_session_key(self.key_of(conv))
		with conf(SEARCH), patch.object(client, "_transport", fake), _as(OWNER):
			return web.search(**{"query": "polo makers", **args})

	def last_detail(self):
		return frappe.get_all(
			web.ACTION,
			filters={"agent": self.agent.name},
			fields=["detail"],
			order_by="creation desc",
			limit_page_length=1,
		)[0].detail

	def alerts(self):
		return frappe.db.count("Error Log", {"method": web.ALERT_TITLE})

	def backdate_all(self, minutes):
		for r in frappe.get_all(web.ACTION, filters={"agent": self.agent.name}, pluck="name"):
			frappe.db.set_value(
				web.ACTION,
				r,
				"creation",
				add_to_date(now_datetime(), minutes=-minutes),
				update_modified=False,
			)

	def test_a_degraded_answer_is_said_in_plain_words_audited_and_counted(self):
		conv = self.thread()
		out = self.search(conv, FakeService((200, _service_answer(degraded=True))))
		self.assertTrue(out["done"])
		self.assertEqual(out["message"], f"{client.LIMITED} {web.DATES_RULE}")
		self.assertEqual(out["results"][0]["url"], "https://acmeknits.example/?id=7")
		self.assertEqual(self.rows()[-1].allowed, 1)
		self.assertIn(web.DEGRADED_MARK, self.last_detail())
		self.assertEqual(web.web_stats(1)["total"]["searches"]["degraded"], 1)

	def test_source_and_attribution_pass_through_and_bad_ones_are_dropped(self):
		for extra, want in (
			({"source": "brave", "attribution": "Powered by Brave"}, ("brave", "Powered by Brave")),
			({"source": "searxng"}, ("searxng", None)),
			({"source": "tavily"}, ("tavily", None)),
			({"source": "bing", "attribution": "x" * 41}, (None, None)),
			({"source": 5, "attribution": ["a"]}, (None, None)),
		):
			with (
				conf(SEARCH),
				patch.object(client, "_transport", FakeService((200, _service_answer(**extra)))),
			):
				out = client.query("polo makers")
			self.assertEqual((out.get("source"), out.get("attribution")), want)

	def test_a_tavily_answer_has_no_attribution_and_no_credit_line(self):
		conv = self.thread()
		out = self.search(conv, FakeService((200, _service_answer(source="tavily"))))
		self.assertNotIn("attribution", out)
		self.assertNotIn("Show the words", out.get("message", ""))

	def test_a_brave_answer_tells_the_model_to_show_the_attribution(self):
		conv = self.thread()
		extra = {"source": "brave", "attribution": "Powered by Brave"}
		out = self.search(conv, FakeService((200, _service_answer(**extra))))
		self.assertEqual(out["attribution"], "Powered by Brave")
		self.assertEqual(
			out["message"],
			f'Results powered by Brave. Show the words "Powered by Brave" under these results. {web.DATES_RULE}',
		)
		degraded = self.search(conv, FakeService((200, _service_answer(degraded=True, **extra))))
		self.assertTrue(degraded["message"].startswith(client.LIMITED))
		self.assertTrue(degraded["message"].endswith(web.DATES_RULE))
		self.assertNotIn("attribution", self.search(conv, FakeService((200, _service_answer()))))

	def test_a_result_date_passes_through_and_a_bad_one_is_dropped(self):
		items = [
			{
				"title": "a",
				"url": "https://dated.example/a",
				"snippet": "s",
				"engine": "x",
				"date": "2026-12-01",
			},
			{
				"title": "b",
				"url": "https://bad.example/b",
				"snippet": "s",
				"engine": "x",
				"date": "yesterday",
			},
			{"title": "c", "url": "https://none.example/c", "snippet": "s", "engine": "x"},
			{"title": "d", "url": "https://int.example/d", "snippet": "s", "engine": "x", "date": 20261201},
		]
		with conf(SEARCH), patch.object(client, "_transport", FakeService((200, {"results": items}))):
			out = client.query("polo")
		self.assertEqual([r.get("date") for r in out["results"]], ["2026-12-01", None, None, None])

	def test_the_answer_shows_dates_and_carries_the_dates_rule(self):
		conv = self.thread()
		items = [
			{
				"title": "a",
				"url": "https://dated.example/a",
				"snippet": "s",
				"engine": "x",
				"date": "2026-12-01",
			}
		]
		out = self.search(conv, FakeService((200, {"results": items})))
		self.assertEqual(out["results"][0]["date"], "2026-12-01")
		self.assertIn("never call it latest or current", out["message"])
		self.assertIn("search with a time range (fresh)", out["message"])
		self.assertLess(len(web.DATES_RULE), 400)

	def test_an_old_service_without_the_flag_is_not_degraded(self):
		conv = self.thread()
		out = self.search(conv, FakeService((200, _service_answer())))
		self.assertEqual(out["message"], web.DATES_RULE, "only the dates rule, no degraded note")
		self.assertNotIn(web.DEGRADED_MARK, self.last_detail())

	def test_the_global_ceiling_is_busy_not_down_and_never_alerts(self):
		conv = self.thread()
		fake = FakeService((429, {"error": "search_busy", "message": "x"}))
		out = self.search(conv, fake)
		self.assertEqual(out, {"done": False, "message": client.BUSY})
		self.assertEqual(len(fake.calls), 1, "a busy answer is not retried")
		self.assertEqual(self.rows()[-1].reason, "service_busy")
		self.backdate_all(120)
		self.search(conv, fake)
		self.assertEqual(self.alerts(), 0)
		# Two days: the first row is moved 2 hours back, which is yesterday before 02:00.
		stats = web.web_stats(2)["total"]["searches"]
		self.assertEqual((stats["busy"], stats["service_down"], stats["refused"]), (2, 0, 2))
		self.assertEqual(web._used_today(self.agent.name, web.SEARCH), 0)

	def test_a_per_site_rate_limit_is_still_just_unavailable(self):
		conv = self.thread()
		out = self.search(conv, FakeService((429, {"error": "rate_limited"})))
		self.assertEqual(out["message"], client.NOT_ANSWERING)

	def test_degraded_for_over_30_minutes_writes_one_error_log_row_an_hour(self):
		conv = self.thread()
		bad = FakeService((200, _service_answer(degraded=True)))
		self.search(conv, bad)
		self.assertEqual(self.alerts(), 0, "just started")
		self.backdate_all(40)
		self.search(conv, bad)
		self.assertEqual(self.alerts(), 1)
		self.search(conv, bad)
		self.assertEqual(self.alerts(), 1, "once an hour at most")
		frappe.db.set_value(
			"Error Log",
			{"method": web.ALERT_TITLE},
			"creation",
			add_to_date(now_datetime(), minutes=-61),
			update_modified=False,
		)
		self.search(conv, bad)
		self.assertEqual(self.alerts(), 2)

	def test_down_counts_like_degraded_and_a_good_search_resets_the_clock(self):
		conv = self.thread()
		down = FakeService((502, {}))
		self.search(conv, down)
		self.backdate_all(45)
		self.search(conv, down)
		self.assertEqual(self.alerts(), 1)
		frappe.db.delete("Error Log", {"method": web.ALERT_TITLE})
		self.search(conv, FakeService((200, _service_answer())))  # a good one
		self.search(conv, down)
		self.assertEqual(self.alerts(), 0, "the bad stretch began after the good search")

	def test_the_alarm_never_breaks_a_search(self):
		conv = self.thread()
		self.search(conv, FakeService((502, {})))
		self.backdate_all(40)
		with patch.object(frappe, "log_error", side_effect=RuntimeError("x")):
			out = self.search(conv, FakeService((502, {})))
		self.assertEqual(out["message"], client.NOT_ANSWERING)
