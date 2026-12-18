"""The builder after wave 3 (track F2).

* The routine engine's new steps in the builder (``check.exists``, ``code.method`` with the
  ready calculations, ``erp.upsert``, item ``rows``, ``from_write``) and ``{{ask.x}}`` in steps
  the builder writes itself.
* BLD-3 (M-131, M-132, design 3b): ``propose_agent`` answers ``reuse``, ``apps`` and
  ``features``; the card and the call carry memory, web, the app list and the look.
* BLD-4 (U22): an app the job needs that the person has not connected comes back in
  ``connect`` with the link where they connect it.

The shared cases come from ``test_agents_builder`` as a module, so its own tests are not
collected twice."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis import api
from jarvis.agents import builder, calculations
from jarvis.tests import test_agents_builder as base
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as

TOOLS = '["get_list", "get_doc", "create_doc", "update_doc", "send_email"]'


def _action_steps(note="{{ask.note}}"):
	"""Every new step shape in one routine: find open ToDos due before today, skip the ones
	that already have a follow-up, count the days late, find each by its text, then make a
	follow-up linked to the record the find step gave (a chained write)."""
	return [
		{
			"step": "erp.list",
			"out": "todos",
			"params": {
				"doctype": "ToDo",
				"fields": ["name", "description", "date"],
				"filters": {"status": "Open", "date": ["<", "{{today}}"]},
			},
		},
		{
			"step": "check.exists",
			"out": "clear",
			"params": {"input_from": "todos", "doctype": "ToDo", "match_from": {"reference_name": "name"}},
		},
		{
			"step": "code.method",
			"out": "aged",
			"params": {
				"method": "days_overdue",
				"input_from": "clear",
				"inputs": {"due_date": "date"},
				"keep": "late",
			},
		},
		{
			"step": "erp.upsert",
			"out": "t",
			"params": {
				"doctype": "ToDo",
				"values_from": "aged",
				"key": {"description": "description"},
				"when_found": "use",
			},
		},
		{
			"step": "erp.create_draft",
			"out": "kids",
			"params": {
				"doctype": "ToDo",
				"values_from": "aged",
				"defaults": {"description": f"Follow up: {note}", "reference_type": "ToDo"},
				"from_write": {"reference_name": "t.name"},
			},
		},
	]


class TestRoutineGuideKnowsTheNewSteps(base.BuilderCase):
	def test_the_guide_names_every_new_step_and_each_ready_calculation(self):
		guide = builder.routine_guide()
		text = json.dumps(guide)
		for words in ("check.exists", "code.method", "erp.upsert", "rows_from", "from_write", "{{ask.key}}"):
			with self.subTest(words=words):
				self.assertIn(words, text)
		named = {line.split(" ", 1)[0] for line in guide["calculations"]}
		self.assertEqual(named, set(calculations.CALCULATIONS))
		self.assertIn("pack_size > 0 (default 1)", " ".join(guide["calculations"]))
		self.assertNotIn("Agents page", text)
		skill = builder.guide_text()
		for words in ("check.exists", "code.method", "erp.upsert"):
			with self.subTest(words=words):
				self.assertIn(words, skill)
		self.assertLess(len(skill), 8000)

	def test_an_action_routine_with_every_new_step_is_checked_and_described(self):
		agent = self.make_agent(tools_json=TOOLS, enabled=1)
		out = self.tool(
			"propose_routine",
			agent=agent.name,
			title="Follow up late tasks",
			steps=_action_steps(),
			answers={"note": "late tasks"},
		)
		self.assertTrue(out["valid"], out)
		self.assertEqual(self.routines(), 0)
		self.assertEqual(len(out["plain_steps"]), 5)
		self.assertEqual(
			[s["step"] for s in out["steps"]][1:4], ["check.exists", "code.method", "erp.upsert"]
		)
		made = out["steps"][4]["params"]
		self.assertEqual(made["defaults"]["description"], "Follow up: late tasks", "the answer is filled")
		self.assertEqual(made["from_write"], {"reference_name": "t.name"})
		# A run-time placeholder stays for the run to fill.
		self.assertEqual(out["steps"][0]["params"]["filters"]["date"], ["<", "{{today}}"])

	def test_the_sealed_call_holds_the_answer_not_the_question(self):
		agent = self.make_agent(tools_json=TOOLS, enabled=1)
		args = {
			"agent": agent.name,
			"title": "Follow up late tasks",
			"steps": _action_steps(),
			"answers": {"note": "late tasks"},
		}
		with _as(OWNER):
			sealed = builder.precheck("save_routine", args)
			self.assertEqual(builder.precheck("save_routine", sealed), sealed, "the sealed form is final")
		self.assertNotIn("answers", sealed)
		self.assertNotIn("{{ask.", json.dumps(sealed))
		out = self.tool("save_routine", **sealed)
		stored = frappe.get_all(
			"Jarvis Routine Step", filters={"parent": out["routine"]}, pluck="params_json", order_by="idx asc"
		)
		self.assertIn("Follow up: late tasks", stored[4])

	def test_an_unanswered_question_or_bad_answers_are_refused(self):
		agent = self.make_agent(tools_json=TOOLS, enabled=1)
		kwargs = {"agent": agent.name, "title": "Ask", "steps": _action_steps()}
		out = self.tool("propose_routine", **kwargs)
		self.assertFalse(out["valid"])
		self.assertIn("still has the question {{ask.note}}", out["problems"][0])
		out = self.tool("propose_routine", answers="late tasks", **kwargs)
		self.assertFalse(out["valid"])
		self.assertIn("answers must be an object", out["problems"][0])
		self.assertEqual(self.routines(), 0)

	def test_a_calculation_jarvis_does_not_have_is_refused(self):
		agent = self.make_agent(tools_json=TOOLS, enabled=1)
		steps = _action_steps("x")
		steps[2]["params"]["method"] = "run_my_code"
		out = self.tool("propose_routine", agent=agent.name, title="Code", steps=steps)
		self.assertFalse(out["valid"])
		self.assertIn("calculation Jarvis does not have", out["problems"][0])


class TestInterviewReuseAppsFeatures(base.BuilderCase):
	def test_reuse_lists_own_and_shared_agents_with_my_routines_and_a_job_only_for_mine(self):
		own = self.make_agent(tools_json='["get_list"]', enabled=1, agent_name="Stock watcher")
		self.tool("save_routine", agent=own.name, template="low_stock_alert")
		shared = self.make_agent(
			owner=OTHER,
			enabled=1,
			agent_name="Team collector",
			instructions="You chase overdue invoices.\nNever promise a discount.",
			visibility="Shared",
			access=[{"principal_type": "User", "principal": OWNER}],
		)
		hidden = self.make_agent(
			owner=OTHER,
			enabled=1,
			agent_name="Hidden draft",
			visibility="Shared",
			access=[{"principal_type": "User", "principal": OWNER}],
		)
		# A shared draft cannot be saved; set the flag raw to prove the read leaves one out.
		frappe.db.set_value(DOCTYPE, hidden.name, "is_draft", 1)
		out = self.tool("propose_agent")
		by_name = {r["agent_name"]: r for r in out["reuse"]}
		self.assertEqual(set(by_name), {"Stock watcher", "Team collector"}, "a draft is its owner's only")
		mine = by_name["Stock watcher"]
		self.assertEqual((mine["agent"], mine["mine"], mine["owner"], mine["on"]), (own.name, True, "", True))
		self.assertEqual(len(mine["my_routines"]), 1)
		theirs = by_name["Team collector"]
		self.assertEqual((theirs["agent"], theirs["mine"]), (shared.name, False))
		self.assertIn(theirs["owner"], (frappe.db.get_value("User", OTHER, "full_name"), OTHER))
		# Security review finding 8: another person's brief never reaches the chat.
		self.assertNotIn("job", theirs)
		self.assertNotIn("overdue invoices", json.dumps(out["reuse"]))
		self.assertEqual(mine["job"], "List overdue Sales Invoices and draft reminders.")
		self.assertEqual(theirs["my_routines"], [])
		self.assertNotIn("my_agents", out)

	def test_features_have_a_default_a_place_and_a_cue_and_never_the_shell(self):
		out = self.tool("propose_agent")
		names = [f["feature"] for f in out["features"]]
		for feature in ("apps", "memory", "web search", "telegram", "browser", "computer", "sharing"):
			with self.subTest(feature=feature):
				self.assertIn(feature, names)
		self.assertNotIn("shell", " ".join(names))
		for f in out["features"]:
			self.assertEqual(set(f), {"feature", "default", "place", "suggest_when"})
		telegram = next(f for f in out["features"] if f["feature"] == "telegram")
		self.assertIn("Settings only", telegram["place"])

	def test_apps_split_connected_not_ready_and_can_add(self):
		from jarvis.connectors import catalog

		rows = {
			"afbgmail": {"name": "c1", "key": "afbgmail", "label": "Gmail"},
			"afbslack": {"name": "c2", "key": "afbslack", "label": "Slack"},
		}
		connected = [{"connector": "c1", "key": "afbgmail", "label": "Gmail"}]
		with (
			patch("jarvis.agents.agent_apps.connected_apps", return_value=connected),
			patch("jarvis.tools.list_connector_actions._resolve_connectors", return_value=rows),
			patch("jarvis.connectors.action_rows.by_parent", return_value={}),
			patch("jarvis.connectors.readiness.reasons", return_value={"c1": None, "c2": "not_signed_in"}),
		):
			out = self.tool("propose_agent")
		apps = out["apps"]
		self.assertEqual(apps["connected"], [{"key": "afbgmail", "label": "Gmail"}])
		self.assertEqual(
			apps["not_ready"],
			[{"key": "afbslack", "label": "Slack", "why": builder.NOT_READY_WORDS["not_signed_in"]}],
		)
		self.assertEqual(apps["how_to_connect"], builder.CONNECT_HOW)
		self.assertNotIn("settings=connectors", json.dumps(apps))
		self.assertEqual(apps["can_add"], list(catalog.preset_names())[: builder.MAX_CHOICES])

	def test_the_model_is_told_to_use_a_connect_block_never_an_address(self):
		how = builder.CONNECT_HOW
		self.assertIn("```jarvis-connect", how)
		self.assertNotIn("http", how)
		self.assertNotIn("settings=", how)

	def test_the_connect_card_opens_connectors_for_a_catalogue_app_and_echoes_no_unknown_key(self):
		"""No Gmail connector of hers yet: the card must still offer Connect (the Connectors page);
		a key outside the catalogue gets nothing back, so the answer never echoes a probe."""
		from jarvis.agents import api_agents

		# no connector row of hers (the test site may hold a shared one from other tests)
		with _as(OWNER), patch("jarvis.tools.list_connector_actions._resolve_connectors", return_value={}):
			gmail = api_agents.connect_card("gmail")["data"]
			unknown = api_agents.connect_card("zzprobe123")["data"]
		self.assertEqual(
			gmail,
			{
				"app": "gmail",
				"label": "Gmail",
				"preset": "Gmail",
				"connector": "",
				"connected": False,
				"browse": True,
			},
		)
		self.assertEqual(unknown, {})

	def test_the_interview_answers_when_the_connectors_cannot_be_read(self):
		with patch(
			"jarvis.tools.list_connector_actions._resolve_connectors", side_effect=RuntimeError("down")
		):
			out = self.tool("propose_agent")
		self.assertEqual(out["apps"]["not_ready"], [])
		self.assertEqual(out["apps"]["how_to_connect"], builder.CONNECT_HOW)


class TestFeaturesOnTheCard(base.CardCase):
	def test_a_new_agent_names_memory_web_apps_and_look_and_the_card_shows_them(self):
		self.connector("afbgmail", actions=("send",))
		args = {
			"agent_name": "Mailer",
			"memory_enabled": False,
			"web_enabled": False,
			"apps": ["afbgmail"],
			"avatar_shape": "star",
			"avatar_color": "#2f80ed",
		}
		card, sealed, _token = self.parked("save_agent", args)
		for key, value in (
			("memory_enabled", 0),
			("web_enabled", 0),
			("apps", ["afbgmail"]),
			("avatar_shape", "star"),
			("avatar_color", "#2f80ed"),
		):
			with self.subTest(key=key):
				self.assertEqual(sealed[key], value)
		self.assertEqual((card["memory"], card["web"]), (False, False))
		self.assertEqual(
			card["apps"],
			{"changed": True, "count": 1, "items": [{"key": "afbgmail", "label": "AF afbgmail"}]},
		)
		self.assertEqual(card["avatar"], {"shape": "star", "color": "#2f80ed", "changed": True})
		with _as(OWNER):
			self.assertEqual(builder.precheck("save_agent", sealed), sealed, "the sealed form is final")
			self.assertIn("apps: afbgmail", builder.describe_save("save_agent", sealed))
			r = api.dispatch_confirmed("save_agent", sealed, allow_risky=True)
		self.assertTrue(r["ok"], r)
		row = frappe.db.get_value(
			DOCTYPE,
			r["data"]["name"],
			["memory_enabled", "web_enabled", "avatar_shape", "avatar_color", "apps_enabled"],
			as_dict=True,
		)
		self.assertEqual(
			(row.memory_enabled, row.web_enabled, row.avatar_shape, row.avatar_color, row.apps_enabled),
			(0, 0, "star", "#2f80ed", 1),
		)

	def test_a_new_agent_without_them_gets_the_defaults_in_its_call(self):
		card, sealed, _token = self.parked("save_agent", {"agent_name": "Plain"})
		self.assertEqual(
			{k: sealed[k] for k in ("memory_enabled", "web_enabled", "apps", "avatar_shape")},
			{"memory_enabled": 1, "web_enabled": 1, "apps": [], "avatar_shape": "circle"},
		)
		self.assertEqual(card["apps"], {"changed": True, "count": 0, "items": []})
		self.assertTrue(card["web"])

	def test_an_update_shows_only_what_changes(self):
		agent = self.make_agent(enabled=1)
		with _as(OWNER):
			call = builder.precheck("save_agent", {"agent": agent.name, "web_enabled": False})
		self.assertEqual(call, {"agent": agent.name, "web_enabled": 0})
		card, sealed, _token = self.parked("save_agent", {"agent": agent.name, "web_enabled": False})
		self.assertEqual(sealed["web_enabled"], 0)
		self.assertEqual((card["web"], card["web_changed"], card["memory_changed"]), (False, True, False))
		self.assertFalse(card["apps"]["changed"])
		self.assertFalse(card["avatar"]["changed"])

	def test_a_bad_look_or_switch_is_a_plain_problem(self):
		for args, words in (
			({"avatar_shape": "triangle"}, "avatar shape"),
			({"avatar_color": "blue"}, "hex color"),
			({"web_enabled": "yes"}, "web_enabled must be true or false"),
		):
			with self.subTest(args=args):
				out = self.tool("propose_agent", agent_name="Looks", **args)
				self.assertFalse(out["valid"])
				self.assertIn(words, out["problems"][0])

	def test_an_app_not_connected_comes_back_with_where_to_connect_it(self):
		"""BLD-4: the connector is visible but its test never passed, so the person cannot use
		it yet: the draft is valid and ``connect`` names it."""
		self.connector("afbgmail", actions=("send",))
		out = self.tool("propose_agent", agent_name="Mailer", apps=["afbgmail"])
		self.assertTrue(out["valid"], out)
		self.assertEqual(
			out["connect"], [{"key": "afbgmail", "label": "AF afbgmail"}]
		)
		self.assertIn("Apps: AF afbgmail", out["preview"])
		ready = [{"connector": "x", "key": "afbgmail", "label": "AF afbgmail"}]
		with patch("jarvis.agents.agent_apps.connected_apps", return_value=ready):
			out = self.tool("propose_agent", agent_name="Mailer", apps=["afbgmail"])
		self.assertEqual(out["connect"], [])

	def test_an_app_nobody_added_is_refused_with_connect_first(self):
		out = self.tool("propose_agent", agent_name="Mailer", apps=["afbnothere"])
		self.assertFalse(out["valid"])
		self.assertIn("Connect it first", out["problems"][0])
