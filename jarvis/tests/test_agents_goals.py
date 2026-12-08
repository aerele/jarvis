"""BASE-11 (M-120, wave 15): the runtime's own goal tools, beside an agent's Jarvis tools.

Goals ship on the claude-cli runtime only: the three names (and house rule 13) go out only while
the site switch is on and every model of the pool is a Claude plan. The chat reads its goal from
the gateway (``get_chat_goal``) and its owner can end it (``end_chat_goal``). The gateway is
mocked at ``agent_session_pool.checkout``, as the sibling chat tests do.
"""

from __future__ import annotations

import re
import time
from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import agent_persona, user_agent_sync, user_agents, user_agents_api
from jarvis.tests._user_agent_helpers import AGENT_URL, OTHER, OWNER, UserAgentCase, _as
from jarvis.tests.test_agents_self_knowledge import SiteOffers, stand_in

# Taken at import, before any test patches the module's names.
REAL_POOL_PUSH_IN_FLIGHT = user_agent_sync._pool_push_in_flight
REAL_REFRESH_GOAL_GATE = user_agent_sync.refresh_goal_gate


def row(**over) -> frappe._dict:
	base = {
		"name": "UA-goal",
		"agent_name": "Helper",
		"enabled": 1,
		"ability_level": user_agents.LEVEL_CHANGE,
		"memory_enabled": 1,
		"computer": 0,
		"routines_enabled": 1,
		"apps_enabled": 0,
		"files_enabled": 1,
		"tools_json": "[]",
	}
	return frappe._dict({**base, **over})


def model(provider="Anthropic", upstream="anthropic", kind="subscription", enabled=1) -> frappe._dict:
	"""A stand-in models[] row of Jarvis Settings (a Claude plan by default)."""
	accounts = [{"upstream": upstream}] if kind == "subscription" else []
	return frappe._dict(
		enabled=enabled, credential_type=kind, provider=provider, model="m", accounts=accounts
	)


def record_applied(on: bool = True, settings=None) -> str:
	"""The goal gate's stored record (Jarvis Settings, F1): the runtime holds ``settings`` (the
	site's own when None) and it is all Claude plan, or nothing known. Returns the stored value."""
	if settings is None:
		frappe.clear_document_cache(user_agents.SETTINGS, user_agents.SETTINGS)
		settings = frappe.get_cached_doc(user_agents.SETTINGS)
	value = user_agents.pool_fp(settings) if on else ""
	frappe.db.set_single_value(user_agents.SETTINGS, user_agents.APPLIED_FP, value, update_modified=False)
	return value


def stored(field: str) -> str:
	return frappe.db.get_single_value(user_agents.SETTINGS, field, cache=False) or ""


class TestGoalTools(FrappeTestCase):
	def setUp(self):
		self.conf = patch.dict(frappe.conf, {}, clear=False)
		self.conf.start()
		frappe.conf.pop(user_agents.GOALS_CONF, None)
		# An all Claude plan pool (claude-cli); the gate itself is tested in TestGoalRuntimeGate.
		self.runtime = patch.object(user_agents, "goals_runtime_ok", return_value=True)
		self.runtime.start()

	def tearDown(self):
		self.runtime.stop()
		self.conf.stop()

	def test_every_agent_gets_the_three_goal_tools_unprefixed(self):
		tools = user_agents.goal_tools(row(), ["jarvis__get_list"])
		self.assertEqual(tools, ["get_goal", "create_goal", "update_goal"])
		for name in tools:
			# The runtime's own names: never a Jarvis tool id, and a plain id fleet accepts.
			self.assertFalse(name.startswith(user_agents.TOOL_PREFIX))
			self.assertRegex(name, r"^[A-Za-z0-9_]+$")
			self.assertNotIn(name, ("exec", "process", "read", "write", "edit", "apply_patch", "ls"))

	def test_goal_tools_are_never_jarvis_tools(self):
		# A Jarvis tool name would be prefixed on the wire and checked by ``tool_refusal``.
		for over in ({}, {"ability_level": user_agents.LEVEL_CUSTOM, "tools_json": '["get_list"]'}):
			with self.subTest(**over):
				self.assertFalse(set(user_agents.GOAL_TOOLS) & set(user_agents.effective_tools(row(**over))))

	def test_the_site_switch_turns_them_off(self):
		for value in ("0", "false", "No", " off ", 0):
			with self.subTest(value=value):
				frappe.conf[user_agents.GOALS_CONF] = value
				self.assertFalse(user_agents.goals_on())
				self.assertEqual(user_agents.goal_tools(row(), []), [])
		for value in ("1", "yes", 1):
			frappe.conf[user_agents.GOALS_CONF] = value
			self.assertTrue(user_agents.goals_on())

	def test_a_switched_off_agent_gets_none(self):
		self.assertEqual(user_agents.goal_tools(row(enabled=0), []), [])
		self.assertEqual(user_agents.goal_tools(None, []), [])

	def test_they_never_push_the_list_past_the_cap(self):
		full = [f"jarvis__t{i}" for i in range(user_agents.MAX_TOOLS - len(user_agents.GOAL_TOOLS) + 1)]
		self.assertEqual(user_agents.goal_tools(row(), full), [])
		fits = full[:-1]
		self.assertEqual(len(fits + user_agents.goal_tools(row(), fits)), user_agents.MAX_TOOLS)

	def test_house_rule_13_says_how_to_use_a_goal(self):
		self.assertIn(agent_persona.GOALS, agent_persona.HOUSE_RULES)
		self.assertTrue(
			re.search(r"^13\. Goals: start a goal only when the person asks", agent_persona.HOUSE_RULES, re.M)
		)

	def test_not_sent_when_the_runtime_is_not_claude_cli(self):
		self.assertEqual(user_agents.goal_tools(row(), [], runtime_ok=False), [])
		with patch.object(user_agents, "goals_runtime_ok", return_value=False):
			self.assertEqual(user_agents.goal_tools(row(), []), [])

	def test_not_sent_to_an_agent_pinned_to_another_provider(self):
		for ref in ("openai-codex/gpt-5.1", "anthropic-0/claude-sonnet-5", "openai/gpt-5"):
			with self.subTest(ref=ref):
				self.assertEqual(user_agents.goal_tools(row(model_ref=ref), []), [])
		self.assertEqual(len(user_agents.goal_tools(row(model_ref="anthropic/claude-sonnet-5"), [])), 3)

	def test_the_reworded_rule_says_the_order_and_no_auto_continue_within_the_old_length(self):
		self.assertLessEqual(len(agent_persona.GOALS), 167)
		self.assertIn("more than one message", agent_persona.GOALS)
		self.assertIn("update_goal before your final answer", agent_persona.GOALS)
		self.assertIn("they must write", agent_persona.GOALS)


class TestGoalRuntimeGate(FrappeTestCase):
	"""``goals_runtime_ok``: every enabled model of the pool is a Claude plan, else no goals."""

	def ok(self, *models) -> bool:
		return user_agents.goals_runtime_ok(frappe._dict(models=list(models)))

	def test_an_all_claude_plan_pool_is_ok(self):
		self.assertTrue(self.ok(model()))
		self.assertTrue(self.ok(model(), model()))
		# A switched off row of another kind does not run.
		self.assertTrue(self.ok(model(), model(provider="OpenAI", upstream="openai", enabled=0)))

	def test_any_other_leg_fails_closed(self):
		chatgpt = model(provider="OpenAI", upstream="openai")
		api_key = model(provider="Anthropic", kind="api_key")
		for models in ((), (chatgpt,), (api_key,), (model(), chatgpt), (model(), api_key)):
			with self.subTest(models=models):
				self.assertFalse(self.ok(*models))

	def test_an_unreadable_pool_fails_closed(self):
		with patch("jarvis.jarvis.pool_serialize._enabled_models", side_effect=RuntimeError("boom")):
			self.assertFalse(self.ok(model()))


class TestHouseRuleFollowsTheTools(FrappeTestCase):
	def test_rule_13_only_with_the_goal_tools(self):
		self.assertEqual(agent_persona.house_rules(True), agent_persona.HOUSE_RULES)
		without = agent_persona.house_rules(False)
		self.assertNotIn(agent_persona.GOALS, without)
		self.assertNotIn("\n13. ", without)
		self.assertIn("\n12. ", without)
		self.assertTrue(without.startswith(agent_persona.HOUSE_HEAD))
		self.assertLess(len(without), len(agent_persona.HOUSE_RULES))
		agent = stand_in()
		tools = user_agents.effective_tools(agent)
		with SiteOffers():
			off = agent_persona.compose(agent, tools=tools, goals=False)
			on = agent_persona.compose(agent, tools=tools, goals=True)
		self.assertNotIn(agent_persona.GOALS, off)
		self.assertEqual(off.split("\n\n")[1], agent_persona.HOUSE_RULES_NO_GOALS)
		self.assertIn(agent_persona.GOALS, on)
		self.assertLess(len(off), len(on))

	def test_the_defaults_leave_rule_13_out(self):
		# L4: fail closed; only the push passes the real gate.
		self.assertEqual(agent_persona.house_rules(), agent_persona.HOUSE_RULES_NO_GOALS)
		agent = stand_in()
		tools = user_agents.effective_tools(agent)
		with SiteOffers():
			self.assertEqual(
				agent_persona.compose(agent, tools=tools),
				agent_persona.compose(agent, tools=tools, goals=False),
			)
			self.assertNotIn(agent_persona.GOALS, agent_persona.framework(agent, tools=tools))
			self.assertNotIn(agent_persona.GOALS, "\n".join(agent_persona.sections(agent, tools=tools)))


class TestGoalSync(UserAgentCase):
	"""The push: the three names and HR-13 together, only through the gate."""

	def setUp(self):
		super().setUp()
		self.conf = self._start(patch.dict(frappe.conf, {}, clear=False))
		frappe.conf.pop(user_agents.GOALS_CONF, None)
		self._start(patch.object(user_agent_sync.card, "models_offered", return_value=[]))
		# L1: the pool's own apply has finished (the record names the current pool), and no
		# push is recorded yet. The test transaction rolls the record back.
		record_applied()
		frappe.cache.delete_value(user_agent_sync.GOALS_SENT_KEY)
		self.addCleanup(frappe.cache.delete_value, user_agent_sync.GOALS_SENT_KEY)
		# F-A1's apply ask has its own tests (TestGoalGateRecovery); here it never asks one.
		self._start(patch.object(user_agent_sync, "_recover_goal_gate"))
		# F-A3: no pool push is in flight unless a test says so.
		self.in_flight = self._start(
			patch.object(user_agent_sync, "_pool_push_in_flight", return_value=False)
		)

	def entry(self, agent, runtime_ok=True) -> dict:
		with patch.object(user_agents, "goals_runtime_ok", return_value=runtime_ok) as gate:
			payload = user_agent_sync.build_payload()
		# One pool read for the whole push, never one per agent.
		self.assertEqual(gate.call_count, 1)
		return next(e for e in payload if e["id"] == agent.agent_id)

	def test_a_claude_agent_gets_the_tools_and_the_rule(self):
		agent = self.make_agent()
		entry = self.entry(agent)
		self.assertEqual(entry["tools_allow"][-3:], list(user_agents.GOAL_TOOLS))
		self.assertIn(agent_persona.GOALS, entry["body"])

	def test_the_site_switch_off_sends_neither(self):
		agent = self.make_agent()
		frappe.conf[user_agents.GOALS_CONF] = "0"
		entry = self.entry(agent)
		self.assertFalse(set(user_agents.GOAL_TOOLS) & set(entry["tools_allow"]))
		self.assertNotIn(agent_persona.GOALS, entry["body"])

	def test_another_runtime_sends_neither(self):
		agent = self.make_agent()
		entry = self.entry(agent, runtime_ok=False)
		self.assertFalse(set(user_agents.GOAL_TOOLS) & set(entry["tools_allow"]))
		self.assertNotIn(agent_persona.GOALS, entry["body"])
		self.assertIn(agent_persona.HOUSE_RULES_NO_GOALS, entry["body"])

	def test_an_agent_pinned_to_a_non_claude_model_gets_neither(self):
		agent = self.make_agent()
		frappe.db.set_value(user_agents.DOCTYPE, agent.name, "model_ref", "openai-codex/gpt-5.1")
		entry = self.entry(agent)
		self.assertFalse(set(user_agents.GOAL_TOOLS) & set(entry["tools_allow"]))
		self.assertNotIn(agent_persona.GOALS, entry["body"])

	def test_a_draft_is_pushed_like_any_agent(self):
		# BLD-1 / G5: a draft is on the runtime (its owner tests it in the web chat), so the
		# gate does not look at the draft flag: the owner's test chat behaves as the live one.
		agent = self.make_agent()
		frappe.db.set_value(user_agents.DOCTYPE, agent.name, "is_draft", 1)
		self.assertEqual(self.entry(agent)["tools_allow"][-3:], list(user_agents.GOAL_TOOLS))

	def test_a_pool_change_that_flips_the_verdict_pushes_again(self):
		agent = self.make_agent()
		self.sync.reset_mock()  # the save itself asked for a push
		claude = frappe._dict(models=[model()])
		mixed = frappe._dict(models=[model(), model(provider="OpenAI", upstream="openai")])
		user_agent_sync.on_goal_runtime_changed(claude, claude)
		self.sync.assert_not_called()
		user_agent_sync.on_goal_runtime_changed(claude, mixed)
		self.sync.assert_called_once()
		self.assertEqual(frappe.db.get_value(user_agents.DOCTYPE, agent.name, "sync_status"), "Pending")

	def test_a_pool_change_that_gives_goals_back_pushes_nothing_now(self):
		# L1: the new pool is applied by its own job after the save; the sweep sends the tools.
		self.make_agent()
		self.sync.reset_mock()
		claude = frappe._dict(models=[model()])
		mixed = frappe._dict(models=[model(), model(provider="OpenAI", upstream="openai")])
		user_agent_sync.on_goal_runtime_changed(mixed, claude)
		self.sync.assert_not_called()

	def test_a_change_that_takes_goals_away_forgets_the_applied_pool(self):
		self.make_agent()
		claude = frappe._dict(models=[model()])
		mixed = frappe._dict(models=[model(), model(provider="OpenAI", upstream="openai")])
		user_agent_sync.on_goal_runtime_changed(claude, mixed)
		self.assertEqual(stored(user_agents.APPLIED_FP), "")
		self.assertFalse(user_agents.pool_applied_ok())

	def test_goals_go_out_only_when_the_applied_pool_is_all_claude(self):
		agent = self.make_agent()
		has = lambda **kw: bool(set(user_agents.GOAL_TOOLS) & set(self.entry(agent, **kw)["tools_allow"]))  # noqa: E731
		self.assertTrue(has())
		# The runtime still has a pool that is not all Claude plan, or nobody knows: no tools,
		# whatever went out before and whatever ``last_sync_status`` says.
		frappe.cache.set_value(user_agent_sync.GOALS_SENT_KEY, 1)
		frappe.db.set_single_value("Jarvis Settings", "last_sync_status", "ok (old apply)")
		record_applied(False)
		self.assertFalse(has())
		# A record of another pool (an older apply, F4) counts as nothing.
		other = frappe._dict(models=[model(), model(provider="Anthropic", upstream="anthropic")])
		record_applied(settings=other)
		self.assertFalse(has())
		# Never on a pool that is not all Claude plan now, whatever was applied.
		record_applied()
		self.assertFalse(has(runtime_ok=False))

	def test_the_pool_stamps_record_what_their_apply_pushed(self):
		from jarvis.jarvis.doctype.jarvis_settings import jarvis_settings as js

		claude = frappe._dict(models=[model()])
		mixed = frappe._dict(models=[model(), model(provider="OpenAI", upstream="openai")])
		fp = user_agents.pool_fp(claude)
		for stamp in (
			lambda doc: js._stamp_pool_applied_ok(doc, {"status": "applied", "unchanged": True}),
			lambda doc: js._stamp_converged_ok(doc, is_pool=True, pushed=True),
		):
			written = []
			with (
				patch.object(
					js, "_write_settings_fields", side_effect=lambda d, f: written.append(f) or True
				),
				patch.object(js, "_commit_terminal_sync_status"),
			):
				self.assertTrue(stamp(mixed))
				self.assertTrue(stamp(claude))
			# In the stamp's own write (one transaction): lowered for mixed, this pool for Claude.
			self.assertEqual(written[0][user_agents.APPLIED_FP], "")
			self.assertEqual(written[1][user_agents.APPLIED_FP], fp)
			self.assertEqual(written[1][user_agents.PUSHED_FP], fp)
			self.assertIn("last_sync_status", written[1])

	def test_the_gate_refresh_asks_for_one_apply_only_on_an_all_claude_pool(self):
		from jarvis.jarvis.doctype.jarvis_settings import jarvis_settings as js

		with patch.object(js, "request_resync", return_value="pool") as resync:
			with patch.object(user_agents, "goals_runtime_ok", return_value=False):
				self.assertEqual(user_agent_sync.refresh_goal_gate(), "")
			resync.assert_not_called()
			with patch.object(user_agents, "goals_runtime_ok", return_value=True):
				self.assertEqual(user_agent_sync.refresh_goal_gate(), "pool")
			resync.assert_called_once()

	def test_a_converge_stamp_without_the_pushed_doc_only_lowers(self):
		# A reconcile or a poller reads settings that may be newer than the apply: it may say
		# "not all Claude plan", never "all Claude plan".
		from jarvis.jarvis.doctype.jarvis_settings import jarvis_settings as js

		claude = frappe._dict(models=[model()])
		mixed = frappe._dict(models=[model(), model(provider="OpenAI", upstream="openai")])
		fp = user_agents.pool_fp(claude)
		written = []
		with (
			patch.object(js, "_write_settings_fields", side_effect=lambda d, f: written.append(f) or True),
			patch.object(js, "_commit_terminal_sync_status"),
		):
			# Admin has not accepted this pool from a push: no promotion.
			frappe.db.set_single_value(user_agents.SETTINGS, user_agents.PUSHED_FP, "", update_modified=False)
			self.assertTrue(js._stamp_converged_ok(claude, is_pool=True))
			# It has (the reconcile finishes a push the worker gave up converging, F1): promoted.
			frappe.db.set_single_value(user_agents.SETTINGS, user_agents.PUSHED_FP, fp, update_modified=False)
			self.assertTrue(js._stamp_converged_ok(claude, is_pool=True))
			# Not all Claude plan: always lowered.
			self.assertTrue(js._stamp_converged_ok(mixed, is_pool=True))
		self.assertNotIn(user_agents.APPLIED_FP, written[0])
		self.assertEqual(written[1][user_agents.APPLIED_FP], fp)
		self.assertEqual(written[2][user_agents.APPLIED_FP], "")

	def test_a_late_stamp_of_an_older_pool_never_counts_for_a_new_one(self):
		# F4: the worker of pool A stamps after a save took the pool to B (mixed, lowered); then
		# C (all Claude) is saved. The record names A, so C has no goal tools until C applies.
		a = frappe._dict(models=[model()])
		c = frappe._dict(models=[model(), model(provider="Anthropic", upstream="anthropic")])
		record_applied(settings=a)
		self.assertTrue(user_agents.pool_applied_ok(a))
		self.assertFalse(user_agents.pool_applied_ok(c))

	def test_a_push_of_another_pool_first_takes_the_record_back(self):
		# Before the POST: nothing accepted yet, and the runtime is about to change pool.
		a = frappe._dict(models=[model()])
		b = frappe._dict(models=[model(), model(provider="OpenAI", upstream="openai")])
		record_applied(settings=a)
		self.assertEqual(
			user_agents.goal_push_starting(b), {user_agents.PUSHED_FP: "", user_agents.APPLIED_FP: ""}
		)
		# The same pool again (an unchanged re-push) keeps it.
		self.assertEqual(user_agents.goal_push_starting(a), {user_agents.PUSHED_FP: ""})
		self.assertEqual(user_agents.goal_push_answered(b), {user_agents.PUSHED_FP: user_agents.pool_fp(b)})

	def test_a_post_that_never_reached_admin_promotes_nothing(self):
		# F3: the POST failed as unreachable, so nothing was answered and PUSHED_FP stays empty;
		# admin's Ready may be the OLD pool's, and the converge stamp must not record this one.
		from jarvis.jarvis.doctype.jarvis_settings import jarvis_settings as js

		new = frappe._dict(models=[model()])
		fields = user_agents.goal_push_starting(new)
		frappe.db.set_single_value(user_agents.SETTINGS, fields, update_modified=False)
		written = []
		with (
			patch.object(js, "_write_settings_fields", side_effect=lambda d, f: written.append(f) or True),
			patch.object(js, "_commit_terminal_sync_status"),
		):
			self.assertTrue(js._stamp_converged_ok(new, is_pool=True))
		self.assertNotIn(user_agents.APPLIED_FP, written[0])

	def test_a_save_never_writes_the_gate_fields(self):
		stored_now = record_applied()
		doc = frappe.get_doc(user_agents.SETTINGS)  # to call the controller's own method
		doc.set(user_agents.APPLIED_FP, "v1:forged")
		doc.set(user_agents.PUSHED_FP, "v1:forged")
		doc._keep_goal_pool_fields()
		self.assertEqual(doc.get(user_agents.APPLIED_FP), stored_now)
		self.assertEqual(doc.get(user_agents.PUSHED_FP), stored(user_agents.PUSHED_FP))

	def test_the_release_patch_records_an_applied_all_claude_pool_once(self):
		from jarvis.patches import v2_39_goal_pool_record as patch_module

		record_applied(False)
		frappe.db.set_single_value(
			user_agents.SETTINGS,
			{"last_sync_status": "pending: applying", "llm_pool_synced_at": frappe.utils.now()},
			update_modified=False,
		)
		frappe.clear_document_cache(user_agents.SETTINGS, user_agents.SETTINGS)
		with (
			patch.object(user_agents, "is_enabled", return_value=True),
			patch.object(user_agents, "goals_runtime_ok", return_value=True),
		):
			patch_module.execute()
			self.assertEqual(stored(user_agents.APPLIED_FP), "", "a pending apply is no proof")
			frappe.db.set_single_value(
				user_agents.SETTINGS, "last_sync_status", "ok (pool_update via admin)", update_modified=False
			)
			frappe.clear_document_cache(user_agents.SETTINGS, user_agents.SETTINGS)
			patch_module.execute()
		self.assertTrue(stored(user_agents.APPLIED_FP))
		self.assertEqual(stored(user_agents.APPLIED_FP), stored(user_agents.PUSHED_FP))
		self.assertTrue(user_agents.pool_applied_ok())
		with patch.object(user_agents, "goals_runtime_ok", return_value=False):
			record_applied(False)
			frappe.clear_document_cache(user_agents.SETTINGS, user_agents.SETTINGS)
			with patch.object(user_agents, "is_enabled", return_value=True):
				patch_module.execute()
		self.assertEqual(stored(user_agents.APPLIED_FP), "", "not all Claude plan: nothing")

	def test_a_push_records_whether_it_carried_the_tools(self):
		agent = self.make_agent(synced=False)
		for runtime_ok, carried in ((True, True), (False, False)):
			with (
				self.subTest(runtime_ok=runtime_ok),
				patch.object(user_agents, "goals_runtime_ok", return_value=runtime_ok),
				patch(
					"jarvis.admin_client.post_push_user_agents",
					return_value={"user_agents": [agent.agent_id]},
				),
				patch.object(frappe.db, "commit"),
			):
				user_agent_sync.run_sync()
				self.assertIs(user_agent_sync.goals_sent(), carried)
		with (
			patch("jarvis.admin_client.post_push_user_agents", side_effect=RuntimeError("down")),
			patch.object(frappe.db, "commit"),
			patch.object(frappe.db, "rollback"),
			patch.object(user_agents, "goals_runtime_ok", return_value=True),
		):
			user_agent_sync.run_sync()
		# A push with the tools and no answer may have been applied: not known (item 3).
		self.assertIsNone(user_agent_sync.goals_sent())

	def test_an_error_after_an_accepted_send_still_records_the_tools(self):
		# Review point 2: the record is written at the send, not after the bookkeeping.
		agent = self.make_agent(synced=False)
		frappe.cache.set_value(user_agent_sync.GOALS_SENT_KEY, 0)
		with (
			patch.object(user_agents, "goals_runtime_ok", return_value=True),
			patch(
				"jarvis.admin_client.post_push_user_agents", return_value={"user_agents": [agent.agent_id]}
			),
			patch.object(user_agent_sync, "_record_success", side_effect=RuntimeError("late")),
			patch.object(frappe.db, "commit"),
			patch.object(frappe.db, "rollback"),
		):
			user_agent_sync.run_sync()
		self.assertIs(user_agent_sync.goals_sent(), True)

	def test_a_send_with_the_tools_and_no_answer_makes_the_removal_go(self):
		# Item 3: sent 0; an add push is applied on the runtime but its answer times out; then
		# the site config switch goes off (no Settings save). The sweep must not read 0 / 0.
		from jarvis.exceptions import AdminUnreachableError

		self._start(patch("frappe.utils.background_jobs.is_job_enqueued", return_value=False))
		frappe.cache.delete_value(user_agent_sync.SWEEP_KEY)
		self.addCleanup(frappe.cache.delete_value, user_agent_sync.SWEEP_KEY)
		self.make_agent()
		frappe.cache.set_value(user_agent_sync.GOALS_SENT_KEY, 0)
		with (
			patch.object(user_agents, "goals_runtime_ok", return_value=True),
			patch(
				"jarvis.admin_client.post_push_user_agents",
				side_effect=AdminUnreachableError("timed out"),
			) as push,
			patch.object(frappe.db, "commit"),
			patch.object(frappe.db, "rollback"),
		):
			user_agent_sync.run_sync()
		sent = push.call_args.kwargs["user_agents"]
		self.assertTrue(set(user_agents.GOAL_TOOLS) <= set(sent[0]["tools_allow"]), "the add went out")
		self.assertIsNone(user_agent_sync.goals_sent())
		self.sync.reset_mock()
		frappe.conf[user_agents.GOALS_CONF] = "0"
		with patch.object(user_agents, "goals_runtime_ok", return_value=True):
			self.assertEqual(user_agent_sync._goals_drift(), user_agent_sync.ASK)
			user_agent_sync.retry_pending()
		self.sync.assert_called_once()

	def test_a_failed_send_without_the_tools_keeps_a_record_of_none(self):
		# Nothing with tools went out and the runtime had none: a failure changes nothing.
		self.make_agent(synced=False)
		frappe.cache.set_value(user_agent_sync.GOALS_SENT_KEY, 0)
		with (
			patch.object(user_agents, "goals_runtime_ok", return_value=False),
			patch("jarvis.admin_client.post_push_user_agents", side_effect=RuntimeError("down")),
			patch.object(frappe.db, "commit"),
			patch.object(frappe.db, "rollback"),
		):
			user_agent_sync.run_sync()
		self.assertIs(user_agent_sync.goals_sent(), False)

	def test_the_record_is_not_known_while_a_send_with_the_tools_waits_for_its_answer(self):
		# A worker killed mid-POST never reaches an error branch: the record is cleared first.
		agent = self.make_agent(synced=False)
		frappe.cache.set_value(user_agent_sync.GOALS_SENT_KEY, 0)
		during = []

		def answer(user_agents=None):
			during.append(user_agent_sync.goals_sent())
			return {"user_agents": [agent.agent_id]}

		with (
			patch.object(user_agents, "goals_runtime_ok", return_value=True),
			patch("jarvis.admin_client.post_push_user_agents", side_effect=answer),
			patch.object(frappe.db, "commit"),
		):
			user_agent_sync.run_sync()
		self.assertEqual(during, [None])
		self.assertIs(user_agent_sync.goals_sent(), True)

	def test_the_record_before_a_send_truth_table(self):
		D = user_agent_sync
		cases = [
			# record, carried, record while the POST has no answer
			(0, False, False),
			(0, True, None),
			(1, False, None),
			(1, True, True),
			(None, False, None),
			(None, True, None),
		]
		for record, carried, result in cases:
			with self.subTest(record=record, carried=carried):
				if record is None:
					frappe.cache.delete_value(D.GOALS_SENT_KEY)
				else:
					frappe.cache.set_value(D.GOALS_SENT_KEY, record)
				D._goals_sent_unknown_unless(carried)
				self.assertIs(D.goals_sent(), result)

	def test_an_add_after_a_removal_push_does_not_wait_behind_its_back_off(self):
		# Item 2: the back-off a MARK push left must not hold the ADD that follows (and the
		# other way: a removal never waits behind an add's back-off).
		self._start(patch("frappe.utils.background_jobs.is_job_enqueued", return_value=False))
		frappe.cache.delete_value(user_agent_sync.SWEEP_KEY)
		self.addCleanup(frappe.cache.delete_value, user_agent_sync.SWEEP_KEY)
		agent = self.make_agent()
		self.sync.reset_mock()

		def pushed(carried: int) -> None:
			# The push went through: the rows are Synced and the record says what went out.
			frappe.db.set_value(user_agents.DOCTYPE, agent.name, {"sync_status": "Synced", "sync_error": ""})
			frappe.cache.set_value(user_agent_sync.GOALS_SENT_KEY, carried)

		frappe.cache.set_value(user_agent_sync.GOALS_SENT_KEY, 1)
		with patch.object(user_agents, "goals_runtime_ok", return_value=False):
			user_agent_sync.retry_pending()  # MARK
		self.assertEqual(self.sync.call_count, 1)
		pushed(0)
		with patch.object(user_agents, "goals_runtime_ok", return_value=True):
			user_agent_sync.retry_pending()  # ADD, at once
			self.assertEqual(self.sync.call_count, 2)
			pushed(1)
		with patch.object(user_agents, "goals_runtime_ok", return_value=False):
			user_agent_sync.retry_pending()  # MARK, at once
		self.assertEqual(self.sync.call_count, 3)

	def test_the_same_kind_keeps_its_back_off(self):
		self._start(patch("frappe.utils.background_jobs.is_job_enqueued", return_value=False))
		frappe.cache.delete_value(user_agent_sync.SWEEP_KEY)
		self.addCleanup(frappe.cache.delete_value, user_agent_sync.SWEEP_KEY)
		self.make_agent()
		self.sync.reset_mock()
		frappe.cache.delete_value(user_agent_sync.GOALS_SENT_KEY)
		user_agent_sync.retry_pending()
		user_agent_sync.retry_pending()
		self.sync.assert_called_once()
		state = frappe.cache.get_value(user_agent_sync.SWEEP_KEY, expires=True)
		self.assertEqual(state["kind"], user_agent_sync.ASK)

	def test_the_sweep_asks_one_push_when_nobody_knows_what_went_out(self):
		# F8: not known (redis lost, the first deploy): one push, no row changes status.
		self._start(patch("frappe.utils.background_jobs.is_job_enqueued", return_value=False))
		frappe.cache.delete_value(user_agent_sync.SWEEP_KEY)
		self.addCleanup(frappe.cache.delete_value, user_agent_sync.SWEEP_KEY)
		agent = self.make_agent()
		failed = self.make_agent(agent_name="Refused")
		frappe.db.set_value(
			user_agents.DOCTYPE, failed.name, {"sync_status": "Failed", "sync_error": "model_refused"}
		)
		self.sync.reset_mock()
		frappe.cache.delete_value(user_agent_sync.GOALS_SENT_KEY)
		# Not known is "tools may be live", whatever the site gives now: one push, no marks.
		with patch.object(user_agents, "goals_runtime_ok", return_value=False):
			user_agent_sync.retry_pending()
		self.sync.assert_called_once()
		self.assertEqual(frappe.db.get_value(user_agents.DOCTYPE, agent.name, "sync_status"), "Synced")
		self.assertEqual(
			frappe.db.get_value(user_agents.DOCTYPE, failed.name, ["sync_status", "sync_error"]),
			("Failed", "model_refused"),
		)

	def test_a_pool_change_withdraws_the_tools_even_when_every_agent_is_failed(self):
		# Review 2: a removal push is never skipped because of a status.
		agent = self.make_agent()
		frappe.db.set_value(
			user_agents.DOCTYPE, agent.name, {"sync_status": "Failed", "sync_error": "model_refused"}
		)
		self.sync.reset_mock()
		claude = frappe._dict(models=[model()])
		mixed = frappe._dict(models=[model(), model(provider="OpenAI", upstream="openai")])
		user_agent_sync.on_goal_runtime_changed(claude, mixed)
		self.sync.assert_called_once()
		self.assertEqual(
			frappe.db.get_value(user_agents.DOCTYPE, agent.name, ["sync_status", "sync_error"]),
			("Failed", "model_refused"),
		)
		self.assertFalse(
			set(user_agents.GOAL_TOOLS) & set(self.entry(agent, runtime_ok=False)["tools_allow"])
		)

	def test_the_push_really_goes_with_only_synced_and_failed_agents(self):
		# Beyond the mocked request_sync: the job itself sends every enabled agent, Failed
		# ones included, without the tools, and records what went out.
		synced = self.make_agent()
		failed = self.make_agent(agent_name="Refused")
		frappe.db.set_value(
			user_agents.DOCTYPE, failed.name, {"sync_status": "Failed", "sync_error": "model_refused"}
		)
		frappe.cache.delete_value(user_agent_sync.GOALS_SENT_KEY)
		with (
			patch.object(user_agents, "goals_runtime_ok", return_value=False),
			patch(
				"jarvis.admin_client.post_push_user_agents",
				return_value={"user_agents": [synced.agent_id, failed.agent_id]},
			) as push,
			patch.object(frappe.db, "commit"),
		):
			user_agent_sync.run_sync()
		push.assert_called_once()
		sent = push.call_args.kwargs["user_agents"]
		self.assertEqual({e["id"] for e in sent} >= {synced.agent_id, failed.agent_id}, True)
		for entry in sent:
			self.assertFalse(set(user_agents.GOAL_TOOLS) & set(entry["tools_allow"]))
		self.assertIs(user_agent_sync.goals_sent(), False)

	def test_a_known_drift_asks_a_push_when_every_agent_is_failed(self):
		self._start(patch("frappe.utils.background_jobs.is_job_enqueued", return_value=False))
		frappe.cache.delete_value(user_agent_sync.SWEEP_KEY)
		self.addCleanup(frappe.cache.delete_value, user_agent_sync.SWEEP_KEY)
		agent = self.make_agent()
		frappe.db.set_value(
			user_agents.DOCTYPE, agent.name, {"sync_status": "Failed", "sync_error": "model_refused"}
		)
		self.sync.reset_mock()
		frappe.cache.set_value(user_agent_sync.GOALS_SENT_KEY, 1)
		with patch.object(user_agents, "goals_runtime_ok", return_value=False):
			user_agent_sync.retry_pending()
		self.sync.assert_called_once()

	def test_a_known_drift_marks_every_agent_but_a_failed_one(self):
		failed = self.make_agent(agent_name="Refused")
		other = self.make_agent()
		frappe.db.set_value(
			user_agents.DOCTYPE, failed.name, {"sync_status": "Failed", "sync_error": "model_refused"}
		)
		names = user_agent_sync._mark_all()
		self.assertIn(other.name, names)
		self.assertNotIn(failed.name, names)
		self.assertEqual(frappe.db.get_value(user_agents.DOCTYPE, failed.name, "sync_error"), "model_refused")

	def test_the_sweep_sends_the_tools_once_the_pool_is_applied(self):
		self._start(patch("frappe.utils.background_jobs.is_job_enqueued", return_value=False))
		frappe.cache.delete_value(user_agent_sync.SWEEP_KEY)
		self.addCleanup(frappe.cache.delete_value, user_agent_sync.SWEEP_KEY)
		agent = self.make_agent()
		self.sync.reset_mock()
		state = lambda: frappe.db.get_value(user_agents.DOCTYPE, agent.name, "sync_status")  # noqa: E731
		with patch.object(user_agents, "goals_runtime_ok", return_value=True):
			frappe.cache.set_value(user_agent_sync.GOALS_SENT_KEY, 0)
			record_applied(False)
			user_agent_sync.retry_pending()
			self.sync.assert_not_called()
			record_applied()
			user_agent_sync.retry_pending()
		self.sync.assert_called_once()
		# F-A3: an add marks no row; the agent stays usable while the tools come.
		self.assertEqual(state(), "Synced")

	def test_an_add_waits_for_a_pool_push_in_flight_then_goes_once(self):
		self._start(patch("frappe.utils.background_jobs.is_job_enqueued", return_value=False))
		frappe.cache.delete_value(user_agent_sync.SWEEP_KEY)
		self.addCleanup(frappe.cache.delete_value, user_agent_sync.SWEEP_KEY)
		agent = self.make_agent()
		self.sync.reset_mock()
		frappe.cache.set_value(user_agent_sync.GOALS_SENT_KEY, 0)
		with patch.object(user_agents, "goals_runtime_ok", return_value=True):
			self.in_flight.return_value = True
			user_agent_sync.retry_pending()
			self.sync.assert_not_called()
			self.in_flight.return_value = False
			user_agent_sync.retry_pending()
		self.sync.assert_called_once()
		self.assertEqual(frappe.db.get_value(user_agents.DOCTYPE, agent.name, "sync_status"), "Synced")

	def test_a_removal_never_waits_for_a_pool_push(self):
		# A change from one all Claude pool to another: the record no longer names the pool,
		# so the tools go at once, pool push or not, and every agent waits for the push.
		self._start(patch("frappe.utils.background_jobs.is_job_enqueued", return_value=False))
		frappe.cache.delete_value(user_agent_sync.SWEEP_KEY)
		self.addCleanup(frappe.cache.delete_value, user_agent_sync.SWEEP_KEY)
		agent = self.make_agent()
		self.sync.reset_mock()
		frappe.cache.set_value(user_agent_sync.GOALS_SENT_KEY, 1)
		self.in_flight.return_value = True
		record_applied(False)
		with patch.object(user_agents, "goals_runtime_ok", return_value=True):
			user_agent_sync.retry_pending()
		self.sync.assert_called_once()
		self.assertEqual(frappe.db.get_value(user_agents.DOCTYPE, agent.name, "sync_status"), "Pending")

	def test_the_drift_truth_table(self):
		D = user_agent_sync
		cases = [
			# sent, given, pool push in flight, result
			(None, False, False, D.ASK),
			(None, True, True, D.ASK),
			(1, False, False, D.MARK),
			(1, False, True, D.MARK),
			(0, True, False, D.ADD),
			(0, True, True, ""),
			(1, True, True, ""),
			(0, False, True, ""),
		]
		for sent, given, flight, result in cases:
			with (
				self.subTest(sent=sent, given=given, flight=flight),
				patch.object(D, "goals_verdict", return_value=given),
			):
				if sent is None:
					frappe.cache.delete_value(D.GOALS_SENT_KEY)
				else:
					frappe.cache.set_value(D.GOALS_SENT_KEY, sent)
				self.in_flight.return_value = flight
				self.assertEqual(D._goals_drift(), result)

	def test_a_pool_push_is_in_flight_only_while_pending_and_recent(self):
		from frappe.utils import add_to_date, now_datetime

		check = REAL_POOL_PUSH_IN_FLIGHT  # setUp patched the module's own name
		cases = [
			("pending: provisioning container (pool)", now_datetime(), True),
			("pending: provisioning container (pool)", add_to_date(now_datetime(), minutes=-31), False),
			("pending: provisioning container (pool)", None, False),
			("ok (pool_update via admin)", now_datetime(), False),
		]
		for status, asked, flight in cases:
			with self.subTest(status=status, asked=asked):
				frappe.db.set_single_value(
					user_agents.SETTINGS,
					{"last_sync_status": status, "last_sync_requested_at": asked},
					update_modified=False,
				)
				self.assertIs(check(), flight)

	def test_the_sweep_takes_the_tools_back_after_the_switch_goes_off(self):
		# L2 without the helper: the sweep sees the runtime holds tools the site no longer gives.
		self._start(patch("frappe.utils.background_jobs.is_job_enqueued", return_value=False))
		frappe.cache.delete_value(user_agent_sync.SWEEP_KEY)
		self.addCleanup(frappe.cache.delete_value, user_agent_sync.SWEEP_KEY)
		self.make_agent()
		self.sync.reset_mock()
		frappe.cache.set_value(user_agent_sync.GOALS_SENT_KEY, 1)
		frappe.conf[user_agents.GOALS_CONF] = "0"
		with patch.object(user_agents, "goals_runtime_ok", return_value=True):
			user_agent_sync.retry_pending()
		self.sync.assert_called_once()

	def test_repush_all_marks_every_enabled_agent_and_queues_one_push(self):
		# L2: the site switch is site config, so no save pushes when it changes; this helper does.
		on = self.make_agent()
		off = self.make_agent(agent_name="Off", enabled=0)
		self.sync.reset_mock()
		self.assertEqual(user_agent_sync.repush_all(), 1)
		self.sync.assert_called_once()
		self.assertEqual(frappe.db.get_value(user_agents.DOCTYPE, on.name, "sync_status"), "Pending")
		self.assertEqual(frappe.db.get_value(user_agents.DOCTYPE, off.name, "sync_status"), "Synced")

	def test_repush_all_does_nothing_while_user_agents_are_off(self):
		self.make_agent()
		self.flag(False)
		self.sync.reset_mock()
		self.assertEqual(user_agent_sync.repush_all(), 0)
		self.sync.assert_not_called()

	def test_the_deploy_patch_pushes_and_leaves_a_failed_agent_its_words(self):
		# A Failed row keeps its status and its sentence (what the owner has to do); a Synced
		# one is marked Pending; the one push carries both.
		from jarvis.patches import v2_38_agent_goal_tools

		failed = self.make_agent()
		synced = self.make_agent()
		frappe.db.set_value(
			user_agents.DOCTYPE,
			failed.name,
			{"sync_status": "Failed", "sync_error": "runtime_missing", "sync_error_message": "Old words."},
		)
		frappe.db.set_value(user_agents.DOCTYPE, synced.name, {"sync_status": "Synced", "sync_error": ""})
		self.sync.reset_mock()
		v2_38_agent_goal_tools.execute()
		fields = ["sync_status", "sync_error", "sync_error_message"]
		state = frappe.db.get_value(user_agents.DOCTYPE, failed.name, fields, as_dict=True)
		self.assertEqual(
			(state.sync_status, state.sync_error, state.sync_error_message),
			("Failed", "runtime_missing", "Old words."),
		)
		state = frappe.db.get_value(user_agents.DOCTYPE, synced.name, fields, as_dict=True)
		self.assertEqual((state.sync_status, state.sync_error), ("Pending", user_agent_sync.PUSH_AGAIN))
		self.sync.assert_called_once()


class TestGoalGateRecovery(UserAgentCase):
	"""F-A1: the sweep asks for one pool apply when an applied all Claude pool has no goal gate
	record (a POST admin applied but whose answer timed out, or user agents switched on after
	the release patch): at once, then after 30 minutes, after 2 hours, then once a day, with one
	Error Log line after the 3rd ask (``GATE_RECOVERY_STEPS_S``)."""

	def setUp(self):
		super().setUp()
		self._start(patch.dict(frappe.conf, {}, clear=False))
		frappe.conf.pop(user_agents.GOALS_CONF, None)
		self._start(patch("frappe.utils.background_jobs.is_job_enqueued", return_value=False))
		for key in (user_agent_sync.SWEEP_KEY, user_agent_sync.GATE_RECOVERY_KEY):
			frappe.cache.delete_value(key)
			self.addCleanup(frappe.cache.delete_value, key)
		# The goal tool drift has its own tests (TestGoalSync).
		self._start(patch.object(user_agent_sync, "_goals_drift", return_value=""))
		self.refresh = self._start(patch.object(user_agent_sync, "refresh_goal_gate", return_value="pool"))
		self.all_claude = self._start(patch.object(user_agents, "goals_runtime_ok", return_value=True))
		# The sweep's clock (``time.time`` in the module), moved by the tests.
		self.now = [1_000_000.0]
		self._start(patch.object(user_agent_sync, "time", FakeClock(self.now)))
		# An ask needs an enabled agent (``_any_enabled``).
		self.agent = self.make_agent()
		self.status("ok (converged via admin reconcile)")
		record_applied(False)
		# The gate was seen settled before this test's episode (a missing state means a lost one).
		user_agent_sync._gate_settled()

	def status(self, value: str) -> None:
		frappe.db.set_single_value(user_agents.SETTINGS, "last_sync_status", value, update_modified=False)

	def at(self, seconds: float) -> None:
		self.now[0] = 1_000_000.0 + seconds

	def stuck_logs(self, logged) -> int:
		return sum(
			1 for c in logged.call_args_list if c.kwargs.get("title") == user_agent_sync.GATE_STUCK_TITLE
		)

	def test_an_ok_all_claude_pool_without_a_record_asks_one_apply(self):
		user_agent_sync.retry_pending()
		self.refresh.assert_called_once()
		# Its own back-off: the next sweeps ask nothing.
		user_agent_sync.retry_pending()
		user_agent_sync.retry_pending()
		self.refresh.assert_called_once()
		state = frappe.cache.get_value(user_agent_sync.GATE_RECOVERY_KEY, expires=True)
		self.assertEqual(state["tries"], 1)
		self.assertEqual(state["at"], self.now[0] + user_agent_sync.GATE_RECOVERY_STEPS_S[0])

	def test_the_asks_slow_down_and_log_once_after_the_third(self):
		steps = user_agent_sync.GATE_RECOVERY_STEPS_S
		self.assertEqual(steps, (30 * 60, 2 * 3600, 24 * 3600))
		with patch.object(frappe, "log_error") as logged:
			user_agent_sync.retry_pending()  # 1st, at 0
			self.at(steps[0] - 1)
			user_agent_sync.retry_pending()
			self.assertEqual(self.refresh.call_count, 1)
			self.at(steps[0])
			user_agent_sync.retry_pending()  # 2nd, 30 minutes on
			self.assertEqual(self.refresh.call_count, 2)
			self.at(steps[0] + steps[1] - 1)
			user_agent_sync.retry_pending()
			self.assertEqual(self.refresh.call_count, 2)
			self.assertEqual(self.stuck_logs(logged), 0)
			self.at(steps[0] + steps[1])
			user_agent_sync.retry_pending()  # 3rd, 2 hours on: the one log line
			self.assertEqual(self.refresh.call_count, 3)
			self.assertEqual(self.stuck_logs(logged), 1)
			third = self.now[0]
			for day in (1, 2):
				self.now[0] = third + day * steps[2] - 1
				user_agent_sync.retry_pending()
				self.assertEqual(self.refresh.call_count, 2 + day)
				self.now[0] = third + day * steps[2]
				user_agent_sync.retry_pending()  # once a day from now on
				self.assertEqual(self.refresh.call_count, 3 + day)
			self.assertEqual(self.stuck_logs(logged), 1, "logged once, not on every later ask")
		message = next(
			c.kwargs["message"]
			for c in logged.call_args_list
			if c.kwargs.get("title") == user_agent_sync.GATE_STUCK_TITLE
		)
		self.assertIn("last_sync_status", message)
		self.assertIn("refresh_goal_gate", message)

	def test_the_count_starts_over_once_the_record_names_the_pool(self):
		user_agent_sync.retry_pending()
		self.at(user_agent_sync.GATE_RECOVERY_STEPS_S[0])
		user_agent_sync.retry_pending()
		self.assertEqual(self.refresh.call_count, 2)
		record_applied()
		user_agent_sync.retry_pending()
		state = frappe.cache.get_value(user_agent_sync.GATE_RECOVERY_KEY, expires=True)
		self.assertEqual((state["tries"], state["at"]), (0, 0))
		# A new episode starts at the first step again, at once.
		record_applied(False)
		user_agent_sync.retry_pending()
		self.assertEqual(self.refresh.call_count, 3)
		state = frappe.cache.get_value(user_agent_sync.GATE_RECOVERY_KEY, expires=True)
		self.assertEqual(state["tries"], 1)

	def test_a_lost_state_costs_one_ask_then_the_daily_pace(self):
		user_agent_sync.retry_pending()
		self.assertEqual(self.refresh.call_count, 1)
		for lost in (None, 1):  # gone, or the plain 1 an older back-off wrote
			with self.subTest(lost=lost):
				self.refresh.reset_mock()
				if lost is None:
					frappe.cache.delete_value(user_agent_sync.GATE_RECOVERY_KEY)
				else:
					frappe.cache.set_value(user_agent_sync.GATE_RECOVERY_KEY, lost, expires_in_sec=600)
				with patch.object(frappe, "log_error") as logged:
					user_agent_sync.retry_pending()
				self.refresh.assert_called_once()
				self.assertEqual(self.stuck_logs(logged), 1)
				state = frappe.cache.get_value(user_agent_sync.GATE_RECOVERY_KEY, expires=True)
				self.assertEqual(state["at"], self.now[0] + user_agent_sync.GATE_RECOVERY_STEPS_S[-1])
				# No quick retries after a loss: the next ask waits a day.
				self.now[0] += user_agent_sync.GATE_RECOVERY_STEPS_S[0]
				user_agent_sync.retry_pending()
				self.refresh.assert_called_once()

	def test_no_ask_without_an_enabled_agent(self):
		frappe.db.set_value(user_agents.DOCTYPE, self.agent.name, "enabled", 0)
		user_agent_sync.retry_pending()
		self.refresh.assert_not_called()
		frappe.db.set_value(user_agents.DOCTYPE, self.agent.name, "enabled", 1)
		user_agent_sync.retry_pending()
		self.refresh.assert_called_once()

	def test_the_state_key_is_under_the_sweeps_persistent_prefix(self):
		from jarvis import hooks

		self.assertTrue(user_agent_sync.GATE_RECOVERY_KEY.startswith("jarvis:user_agents_sweep:"))
		self.assertIn("jarvis:user_agents_sweep:", hooks.persistent_cache_keys)

	def test_nothing_is_asked_when_the_gate_needs_no_help(self):
		cases = {
			"the record names the pool": lambda: record_applied(),
			"a pool push is not finished": lambda: self.status("pending: provisioning container (pool)"),
			"the last push failed": lambda: self.status("failed: validation: bad"),
			"the pool is not all Claude plan": lambda: setattr(self.all_claude, "return_value", False),
			"the goals switch is off": lambda: frappe.conf.update({user_agents.GOALS_CONF: "0"}),
			"user agents are off": lambda: self.flag(False),
		}
		for label, arrange in cases.items():
			with self.subTest(label):
				self.reset_state()
				arrange()
				user_agent_sync.retry_pending()
				self.refresh.assert_not_called()

	def reset_state(self):
		self.refresh.reset_mock()
		frappe.cache.delete_value(user_agent_sync.GATE_RECOVERY_KEY)
		self.flag(True)
		frappe.conf.pop(user_agents.GOALS_CONF, None)
		self.all_claude.return_value = True
		self.status("ok (converged via admin reconcile)")
		record_applied(False)

	def test_the_ask_writes_no_record_itself(self):
		# The record comes only from the apply's own stamp, once admin answered it: the ask
		# goes through the Resync verb (a real pool push) and changes nothing else.
		from jarvis.jarvis.doctype.jarvis_settings import jarvis_settings as js

		with (
			patch.object(user_agent_sync, "refresh_goal_gate", wraps=REAL_REFRESH_GOAL_GATE) as real,
			patch.object(js, "request_resync", return_value="pool") as resync,
		):
			user_agent_sync.retry_pending()
		real.assert_called_once()
		resync.assert_called_once()
		self.assertEqual(stored(user_agents.APPLIED_FP), "")
		self.assertFalse(user_agents.pool_applied_ok())

	def test_a_site_switched_on_after_the_release_patch_gets_the_record(self):
		# Item 6: user agents off at migrate, so the patch wrote nothing; once they are on, the
		# first sweep asks for the apply whose stamp writes the record.
		from jarvis.patches import v2_39_goal_pool_record as patch_module

		self.flag(False)
		frappe.db.set_single_value(
			user_agents.SETTINGS, "llm_pool_synced_at", frappe.utils.now(), update_modified=False
		)
		frappe.clear_document_cache(user_agents.SETTINGS, user_agents.SETTINGS)
		patch_module.execute()
		self.assertEqual(stored(user_agents.APPLIED_FP), "")
		user_agent_sync.retry_pending()
		self.refresh.assert_not_called()
		self.flag(True)
		user_agent_sync.retry_pending()
		self.refresh.assert_called_once()

	def test_a_failed_ask_never_breaks_the_sweep(self):
		agent = self.make_agent()
		frappe.db.set_value(user_agents.DOCTYPE, agent.name, {"sync_status": "Pending", "sync_error": ""})
		self.sync.reset_mock()
		self.refresh.side_effect = RuntimeError("down")
		with patch.object(frappe, "log_error") as logged:
			user_agent_sync.retry_pending()
		logged.assert_called_once()
		# The waiting agent still gets its push.
		self.sync.assert_called_once()


class FakeClock:
	"""Stands in for the ``time`` module of ``user_agent_sync``: ``time()`` reads ``now[0]``."""

	def __init__(self, now: list):
		self.now = now

	def time(self) -> float:
		return self.now[0]


class FakeGateway:
	"""The pooled session: ``sessions.describe`` answers ``row``; clears are recorded. ``fails``
	(a number): the first so many reads raise ``error``; without it every read does."""

	def __init__(self, row=None, error=None, fails=None, pool_hit=True):
		self.row = row
		# A pooled session reused as it was (True), or a fresh connect (False).
		self.pool_hit = pool_hit
		self.error = error
		self.fails = fails
		self.described = []
		self.cleared = []
		self.waits = []
		self.deadlines = []

	def describe_session(self, key, *, timeout_s=5):
		self.described.append((key, timeout_s))
		if self.error and (self.fails is None or len(self.described) <= self.fails):
			raise self.error
		return self.row

	def clear_session_goal(self, key, goal_id, *, session_id=None, timeout_s=5):
		self.cleared.append((key, goal_id, session_id))
		return {"status": "cleared"}

	@contextmanager
	def checkout(self, gateway_url, *, wait_s=None, connect_deadline=None):
		self.waits.append(wait_s)
		self.deadlines.append(connect_deadline)
		yield self


GOAL = {
	"schemaVersion": 1,
	"id": "goal-1",
	"objective": "Write one line about each of the 5 newest invoices.",
	"status": "active",
	"tokensUsed": 10,
	"continuationTurns": 0,
	"lastStatusNote": "raw note",
}


class TestChatGoalEndpoints(UserAgentCase):
	def setUp(self):
		super().setUp()
		self.agent = self.make_agent()
		with _as(OWNER):
			self.conv = user_agents.open_conversation(self.agent)
		self.key = frappe.db.get_value("Jarvis Conversation", self.conv, "session_key")

	def gateway(self, **kwargs) -> FakeGateway:
		fake = FakeGateway(**kwargs)
		self._start(patch("jarvis.chat.agent_session_pool.checkout", side_effect=fake.checkout))
		self._start(patch.object(user_agents_api, "_gateway_url", return_value=AGENT_URL))
		return fake

	def read(self, user=OWNER, conversation=None, kept=False):
		"""``kept``: let the 5 s answer cache serve; by default each read asks the gateway."""
		if not kept:
			frappe.cache.delete_value(user_agents_api.GOAL_CACHE_KEY.format(conversation or self.conv))
		with _as(user):
			return user_agents_api.get_chat_goal(conversation or self.conv)

	def test_no_goal_reads_null(self):
		fake = self.gateway(row={"key": self.key})
		self.assertEqual(self.read(), {"goal": None})
		self.assertEqual(fake.described, [(self.key, user_agents_api.GOAL_READ_TIMEOUT_S)])
		self.gateway(row=None)
		self.assertEqual(self.read(), {"goal": None})

	def test_the_goal_reads_as_text_and_status_only(self):
		self.gateway(row={"key": self.key, "sessionId": "s-1", "goal": GOAL})
		self.assertEqual(self.read(), {"goal": {"text": GOAL["objective"], "status": "active"}})

	def test_the_gateway_words_map_and_unknown_hides(self):
		words = {
			"active": "active",
			"paused": "paused",
			"blocked": "blocked",
			"complete": "complete",
			"budget_limited": "paused",
			"usage_limited": "paused",
		}
		for raw, shown in words.items():
			with self.subTest(raw=raw):
				self.gateway(row={"goal": {**GOAL, "status": raw}})
				self.assertEqual(self.read()["goal"]["status"], shown)
		for raw in ("someday", None, 3):
			with self.subTest(raw=raw):
				self.gateway(row={"goal": {**GOAL, "status": raw}})
				self.assertEqual(self.read(), {"goal": None})

	def test_a_goal_stored_as_json_text_reads_too(self):
		self.gateway(row={"goal": frappe.as_json(GOAL)})
		self.assertEqual(self.read()["goal"]["status"], "active")

	def test_the_text_is_capped(self):
		self.gateway(row={"goal": {**GOAL, "objective": "x" * 5000}})
		text = self.read()["goal"]["text"]
		self.assertEqual(len(text), user_agents_api.GOAL_TEXT_MAX)
		self.assertTrue(text.endswith("..."))

	def test_a_gateway_error_never_breaks_the_chat(self):
		from jarvis.chat.agent_client import AgentUnreachableError

		for error in (AgentUnreachableError("down"), TimeoutError("slow"), RuntimeError("boom")):
			with self.subTest(error=type(error).__name__):
				fake = self.gateway(error=error)
				# "Could not read" is never "no goal": the chat keeps the pill it has.
				self.assertEqual(self.read(), {"goal": None, "unknown": True})
				# Tried twice within the budget, each wait for a connection bounded.
				self.assertEqual(len(fake.described), 2)
				self.assertTrue(
					all(w is not None and w <= user_agents_api.GOAL_READ_BUDGET_S for w in fake.waits)
				)

	def test_a_stale_connection_is_retried_once(self):
		# The live cold read: a pooled connection the gateway closed while idle fails the first
		# try (and is dropped); the second try reads the goal.
		from jarvis.chat.agent_client import AgentUnreachableError

		fake = self.gateway(row={"goal": GOAL}, error=AgentUnreachableError("agent WS closed"), fails=1)
		self.assertEqual(self.read()["goal"]["status"], "active")
		self.assertEqual(len(fake.described), 2)

	def test_a_connect_that_failed_is_not_tried_again_and_every_wait_shares_one_deadline(self):
		# F5: the second try is only for a stale pooled session.
		from jarvis.chat.agent_client import AgentUnreachableError

		fake = self.gateway(error=AgentUnreachableError("WS open failed"), pool_hit=False)
		self.assertEqual(self.read(), {"goal": None, "unknown": True})
		self.assertEqual(len(fake.described), 1)
		(deadline,) = fake.deadlines
		self.assertIsNotNone(deadline)
		self.assertLessEqual(deadline - time.monotonic(), user_agents_api.GOAL_READ_BUDGET_S)

	def test_could_not_read_is_kept_a_few_seconds_and_no_goal_one(self):
		from jarvis.chat.agent_client import AgentUnreachableError

		cache_key = user_agents_api.GOAL_CACHE_KEY.format(self.conv)
		ttl = lambda: frappe.cache.ttl(frappe.cache.make_key(cache_key))  # noqa: E731
		fake = self.gateway(error=AgentUnreachableError("down"))
		self.assertEqual(self.read(), {"goal": None, "unknown": True})
		self.assertEqual(self.read(kept=True), {"goal": None, "unknown": True})
		self.assertEqual(len(fake.described), 2, "the second read is served from the cache")
		self.assertLessEqual(ttl(), user_agents_api.GOAL_UNKNOWN_CACHE_S)
		self.gateway(row={"key": self.key})
		self.assertEqual(self.read(), {"goal": None})
		self.assertLessEqual(ttl(), user_agents_api.GOAL_EMPTY_CACHE_S)

	def test_a_person_has_two_reads_at_once(self):
		fake = self.gateway(row={"goal": GOAL})
		busy = frappe.cache.make_key(user_agents_api.GOAL_BUSY_KEY.format(OWNER))
		self.addCleanup(frappe.cache.delete, busy)
		frappe.cache.set(busy, user_agents_api.GOAL_READS_AT_ONCE)
		self.assertEqual(self.read(), {"goal": None, "unknown": True})
		self.assertEqual(fake.described, [])
		self.assertEqual(int(frappe.cache.get(busy)), user_agents_api.GOAL_READS_AT_ONCE)
		frappe.cache.set(busy, 0)
		self.assertEqual(self.read()["goal"]["status"], "active")
		self.assertEqual(int(frappe.cache.get(busy)), 0, "the slot is given back")

	def test_a_known_answer_is_kept(self):
		fake = self.gateway(row={"goal": GOAL})
		self.assertEqual(self.read()["goal"]["status"], "active")
		self.assertEqual(len(fake.described), 1)
		# Kept for a few seconds: the next read does not ask the gateway.
		self.assertEqual(self.read(kept=True)["goal"]["status"], "active")
		self.assertEqual(len(fake.described), 1)
		# Ending the goal drops what was kept.
		with _as(OWNER):
			self.assertEqual(user_agents_api.end_chat_goal(self.conv), {"ok": True})
		fake.row = {"key": self.key}
		self.assertEqual(self.read(kept=True), {"goal": None})

	def test_the_pool_wait_is_bounded_when_asked(self):
		from jarvis.chat import agent_session_pool as pool
		from jarvis.chat.agent_client import AgentUnreachableError

		group = pool._GatewayGroup(gateway_url="ws://full")
		group.entries = [
			pool._PooledEntry(session=None, last_used=0, gateway_url="ws://full", in_use=True)
			for _ in range(pool.POOL_MAX_PER_GATEWAY)
		]
		with self.assertRaises(AgentUnreachableError) as raised:
			pool._acquire_entry(group, 0.05)
		self.assertEqual(raised.exception.code, "pool-wait-timeout")

	def test_a_normal_chat_reads_null_without_a_gateway_call(self):
		fake = self.gateway(row={"goal": GOAL})
		with _as(OWNER):
			plain = frappe.get_doc({"doctype": "Jarvis Conversation", "title": "plain"}).insert(
				ignore_permissions=True
			)
		self.assertEqual(self.read(conversation=plain.name), {"goal": None})
		self.assertEqual(fake.described, [])

	def test_a_key_of_another_agent_reads_null(self):
		fake = self.gateway(row={"goal": GOAL})
		frappe.db.set_value(
			"Jarvis Conversation",
			self.conv,
			"session_key",
			# Unique: session_key is unique, and a row another test committed may hold ":x".
			f"agent:agent-u-0000000000:dashboard:{frappe.generate_hash(length=10)}",
			update_modified=False,
		)
		self.assertEqual(self.read(), {"goal": None})
		self.assertEqual(fake.described, [])

	def test_a_stranger_gets_the_not_found_of_a_missing_chat(self):
		fake = self.gateway(row={"goal": GOAL})
		with self.assertRaises(frappe.DoesNotExistError) as stranger:
			self.read(user=OTHER)
		with self.assertRaises(frappe.DoesNotExistError) as missing:
			self.read(conversation="no-such-chat")
		self.assertEqual(str(stranger.exception), str(missing.exception))
		with _as(OTHER), self.assertRaises(frappe.DoesNotExistError):
			user_agents_api.end_chat_goal(self.conv)
		self.assertEqual((fake.described, fake.cleared), ([], []))

	def test_a_person_the_chat_is_shared_with_reads_but_cannot_end(self):
		from jarvis.chat import sharing

		fake = self.gateway(row={"goal": GOAL})
		doc = frappe.get_doc("Jarvis Conversation", self.conv)
		with patch.object(sharing, "_visible_share", return_value=(doc, frappe._dict(name="share"), None)):
			self.assertEqual(self.read(user=OTHER)["goal"]["status"], "active")
			with _as(OTHER), self.assertRaises(frappe.PermissionError):
				user_agents_api.end_chat_goal(self.conv)
		self.assertEqual(fake.cleared, [])

	def test_the_read_works_while_agents_are_paused(self):
		self.gateway(row={"goal": {**GOAL, "status": "paused"}})
		with patch.object(user_agents, "is_paused", return_value=True):
			self.assertEqual(self.read()["goal"]["status"], "paused")

	def test_the_owner_ends_the_goal_it_saw(self):
		fake = self.gateway(row={"sessionId": "s-1", "goal": GOAL})
		with _as(OWNER):
			self.assertEqual(user_agents_api.end_chat_goal(self.conv), {"ok": True})
		self.assertEqual(fake.cleared, [(self.key, "goal-1", "s-1")])

	def test_ending_no_goal_is_fine_and_calls_no_clear(self):
		fake = self.gateway(row={"key": self.key})
		with _as(OWNER):
			self.assertEqual(user_agents_api.end_chat_goal(self.conv), {"ok": True})
		self.assertEqual(fake.cleared, [])

	def test_an_unreachable_agent_says_so_on_end(self):
		self.gateway(error=RuntimeError("down"))
		with _as(OWNER):
			out = user_agents_api.end_chat_goal(self.conv)
		self.assertFalse(out["ok"])
		self.assertIn("couldn't reach the agent", out["reason"])

	def busy_key(self) -> bytes:
		busy = frappe.cache.make_key(user_agents_api.GOAL_BUSY_KEY.format(OWNER))
		frappe.cache.delete(busy)
		self.addCleanup(frappe.cache.delete, busy)
		return busy

	def test_the_slot_counter_gets_its_ttl_once_and_a_refusal_never_renews_it(self):
		# F-A5: a new counter always has a TTL; a refused try does not keep a leaked count alive.
		busy = self.busy_key()
		self.assertTrue(user_agents_api._take_read_slot(busy))
		self.assertTrue(0 < frappe.cache.ttl(busy) <= user_agents_api.GOAL_BUSY_TTL_S)
		frappe.cache.set(busy, user_agents_api.GOAL_READS_AT_ONCE, ex=3)
		self.assertFalse(user_agents_api._take_read_slot(busy))
		self.assertLessEqual(frappe.cache.ttl(busy), 3, "the refusal left the TTL as it was")
		self.assertEqual(int(frappe.cache.get(busy)), user_agents_api.GOAL_READS_AT_ONCE)
		# A counter left without a TTL (older code) gets one back.
		frappe.cache.set(busy, 0)
		self.assertTrue(user_agents_api._take_read_slot(busy))
		self.assertGreater(frappe.cache.ttl(busy), 0)

	def end_busy_key(self) -> bytes:
		busy = frappe.cache.make_key(user_agents_api.GOAL_END_BUSY_KEY.format(OWNER))
		frappe.cache.delete(busy)
		self.addCleanup(frappe.cache.delete, busy)
		return busy

	def test_slow_reads_never_refuse_an_end(self):
		# Item 4: an end has its own slot, so two goal reads in flight do not block it.
		fake = self.gateway(row={"sessionId": "s-1", "goal": GOAL})
		reads = self.busy_key()
		ends = self.end_busy_key()
		frappe.cache.set(reads, user_agents_api.GOAL_READS_AT_ONCE)
		with _as(OWNER):
			self.assertEqual(user_agents_api.end_chat_goal(self.conv), {"ok": True})
		self.assertEqual(len(fake.described), 1, "the end ran")
		self.assertEqual(int(frappe.cache.get(reads)), user_agents_api.GOAL_READS_AT_ONCE, "reads untouched")
		self.assertEqual(int(frappe.cache.get(ends)), 0, "the end slot is given back")

	def test_one_end_at_once_per_person(self):
		fake = self.gateway(row={"sessionId": "s-1", "goal": GOAL})
		ends = self.end_busy_key()
		self.assertEqual(user_agents_api.GOAL_ENDS_AT_ONCE, 1)
		frappe.cache.set(ends, user_agents_api.GOAL_ENDS_AT_ONCE, ex=3)
		with _as(OWNER):
			out = user_agents_api.end_chat_goal(self.conv)
		self.assertEqual(out, {"ok": False, "reason": user_agents_api._goal_unreachable()})
		self.assertEqual((fake.described, fake.cleared), ([], []))
		self.assertEqual(int(frappe.cache.get(ends)), user_agents_api.GOAL_ENDS_AT_ONCE)
		# Like the read slots: the refused try left the TTL as it was.
		self.assertLessEqual(frappe.cache.ttl(ends), 3)
		frappe.cache.set(ends, 0)
		with _as(OWNER):
			self.assertEqual(user_agents_api.end_chat_goal(self.conv), {"ok": True})
		self.assertEqual(int(frappe.cache.get(ends)), 0, "the slot is given back")

	def test_an_end_slot_gets_its_ttl_once(self):
		ends = self.end_busy_key()
		self.assertTrue(user_agents_api._take_read_slot(ends, user_agents_api.GOAL_ENDS_AT_ONCE))
		self.assertTrue(0 < frappe.cache.ttl(ends) <= user_agents_api.GOAL_BUSY_TTL_S)
		self.assertFalse(user_agents_api._take_read_slot(ends, user_agents_api.GOAL_ENDS_AT_ONCE))
		self.assertEqual(int(frappe.cache.get(ends)), 1)

	def test_ending_runs_the_read_and_the_clear_under_one_deadline(self):
		fake = self.gateway(row={"sessionId": "s-1", "goal": GOAL})
		with _as(OWNER):
			self.assertEqual(user_agents_api.end_chat_goal(self.conv), {"ok": True})
		after = time.monotonic()
		# Two checkouts (the read, the clear), each with a bounded wait and a connect deadline.
		self.assertEqual(len(fake.deadlines), 2)
		read_by, clear_by = fake.deadlines
		self.assertTrue(all(w is not None for w in fake.waits))
		self.assertLessEqual(read_by - after, user_agents_api.GOAL_END_READ_S)
		self.assertLessEqual(clear_by - after, user_agents_api.GOAL_END_BUDGET_S)
		self.assertLess(read_by, clear_by)

	def test_ending_out_of_time_says_the_agent_could_not_be_reached(self):
		unreachable = {"ok": False, "reason": user_agents_api._goal_unreachable()}
		fake = self.gateway(row={"sessionId": "s-1", "goal": GOAL})
		# No time left for the read: nothing is asked.
		with patch.object(user_agents_api, "GOAL_END_BUDGET_S", 0.0), _as(OWNER):
			self.assertEqual(user_agents_api.end_chat_goal(self.conv), unreachable)
		self.assertEqual(fake.cleared, [])
		# The read used up the time: the clear is not tried.
		with (
			patch.object(user_agents_api, "GOAL_END_BUDGET_S", 0.3),
			patch.object(user_agents_api, "_read_goal", return_value=(GOAL, "s-1")),
			_as(OWNER),
		):
			self.assertEqual(user_agents_api.end_chat_goal(self.conv), unreachable)
		self.assertEqual(fake.cleared, [])


class TestPausedAgentsCannotMoveAGoal(UserAgentCase):
	"""On claude-cli a goal moves only in an admitted turn; Pause all agents refuses every turn
	at the door, so a goal cannot move while paused (no new behaviour, the door's own gate)."""

	def test_the_door_refuses_a_chat_turn_while_paused(self):
		from jarvis.agents import door

		agent = self.make_agent()
		with (
			patch.object(user_agents, "is_paused", return_value=True),
			self.assertRaises(user_agents.AgentsPausedError),
		):
			door.admit(agent.name, OWNER, kind="chat")
