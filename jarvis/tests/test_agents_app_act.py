"""Routine step ``app.act`` (step library 1d, connected apps design 6.1 and 6.2): one change in one
connected app for each item. Each test names the break it catches.

The REAL broker gate runs (only the outbound call ``broker._execute`` is stubbed, so nothing is
sent), as in ``test_agents_app_read``. The job's commit, the enqueue and the backoff sleep are
patched, so nothing here commits or waits."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import runner, step_registry
from jarvis.agents import steps as S
from jarvis.agents.steps import app_act
from jarvis.connectors import broker
from jarvis.tests._user_agent_helpers import OWNER, _as
from jarvis.tests.test_agents_app_read import CONNECTOR, KEY, ReadCase, answer, make_connector
from jarvis.tests.test_agents_match_and_trust import _model

ROUTE = "jarvis.triggers.llm_task_client._call_route"
SCHEMA = {
	"type": "object",
	"properties": {
		"thread": {"type": "string"},
		"description": {"type": "string"},
		"label": {"type": "string"},
	},
	"required": ["thread"],
}
ACTIONS = [
	{"action": "add_note", "allowed": 1, "read_only": 0, "destructive": 0},
	{"action": "off_note", "allowed": 0, "read_only": 0, "destructive": 0},
	{"action": "drop_note", "allowed": 1, "read_only": 0, "destructive": 1},
	{"action": "no_schema", "allowed": 1, "read_only": 0, "destructive": 0},
	{"action": "get_message", "allowed": 1, "read_only": 1, "destructive": 0},
]
TOOLS = {
	"tools": [
		{"name": name, "inputSchema": SCHEMA} for name in ("add_note", "off_note", "drop_note", "get_message")
	]
}


def act_params(**over) -> dict:
	return {
		"app": KEY,
		"action": "add_note",
		"input_from": "todos",
		"args_from": {"thread": "name"},
		"fields": ["description"],
		**over,
	}


class ActCase(ReadCase):
	def setUp(self):
		super().setUp()
		frappe.db.set_value(CONNECTOR, self.connector, "tools_cache", json.dumps(TOOLS))
		for row in ACTIONS:
			if not frappe.db.exists(
				"Jarvis Connector Action", {"parent": self.connector, "action": row["action"]}
			):
				doc = frappe.get_doc(CONNECTOR, self.connector)
				doc.append("allowed_actions", row)
				doc.save(ignore_permissions=True)
		with _as(OWNER):
			self.sources = [
				frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} source {n}"}).insert().name
				for n in (1, 2)
			]

	def list_step(self):
		return (
			"erp.list",
			{
				"doctype": "ToDo",
				"fields": ["name", "description"],
				"filters": {"description": ["like", f"{self.marker} source%"]},
				"order_by": "name asc",
			},
			"todos",
		)

	def act_routine(self, params=None, by_itself=True, **values) -> str:
		"""``by_itself``: the owner turned "apps by itself" on (a fresh routine has it off, and then the
		changes always wait for the owner's answer)."""
		name = self.routine(self.list_step(), ("app.act", params or act_params()), **values)
		frappe.db.set_value("Jarvis Routine", name, "apps_by_itself", 1 if by_itself else 0)
		return name

	def calls(self) -> list:
		return [c for c in self.execute.call_args_list if c.args[1] == "add_note"]

	def asks(self, *steps):
		rows = [
			{
				"step_no": i + 1,
				"step": s[0],
				"params_json": json.dumps(s[1]),
				"out": s[2] if len(s) > 2 else "",
			}
			for i, s in enumerate(steps)
		]
		with self.assertRaises(step_registry.VagueSteps) as caught:
			step_registry.check_steps(rows, agent=self.agent.name, owner=OWNER)
		return caught.exception.asks


class TestActSave(ActCase):
	def test_a_good_step_saves_and_remembers_the_connection(self):
		"""The routine keeps which connection it was saved with (``bound``), written by the server."""
		name = self.act_routine()
		params = json.loads(
			frappe.db.get_value("Jarvis Routine Step", {"parent": name, "step_no": 2}, "params_json")
		)
		self.assertEqual(params["bound"], app_act.stamp(OWNER, KEY))

	def test_an_action_the_app_does_not_list_is_refused(self):
		"""Fail closed: no entry in the app's own tool list means its arguments cannot be checked."""
		for action in ("never_heard_of", "no_schema"):
			with self.subTest(action), self.assertRaisesRegex(frappe.ValidationError, "not known to Jarvis"):
				self.act_routine(act_params(action=action))

	def test_an_argument_the_action_does_not_take_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "does not take the argument"):
			self.act_routine(act_params(args={"to": "x@example.com"}))
		with self.assertRaisesRegex(frappe.ValidationError, "does not take the argument"):
			app_act._check_arguments(
				2, act_params(fields=["description", "bogus"]), "App", "add_note", SCHEMA
			)

	def test_a_required_address_that_nobody_gives_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "needs thread"):
			self.act_routine({k: v for k, v in act_params().items() if k != "args_from"})

	def test_an_action_the_company_switched_off_or_a_delete_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "not switched on"):
			self.act_routine(act_params(action="off_note"))
		with self.assertRaisesRegex(frappe.ValidationError, "deletes things"):
			self.act_routine(act_params(action="drop_note"))

	def test_an_app_off_the_agents_list_is_refused(self):
		make_connector("afother")
		with self.assertRaisesRegex(frappe.ValidationError, "not on this agent's apps"):
			self.act_routine(act_params(app="afother"))

	def test_the_vague_questions_name_the_app_the_action_and_the_target(self):
		"""The builder must ask, not guess: app, action, and a target that the model would fill."""
		list_step = self.list_step()
		by = lambda params: {a["missing"] for a in self.asks(list_step, ("app.act", params))}  # noqa: E731
		self.assertIn("app", by({"input_from": "todos", "action": "add_note"}))
		self.assertIn("action", by({"input_from": "todos", "app": KEY}))
		# an address-like name among the model's values
		self.assertIn(
			"target",
			by({k: v for k, v in act_params(fields=["description", "thread"]).items() if k != "args_from"}),
		)
		# an address read from a field the fetch step does not read
		self.assertIn("target", by(act_params(args_from={"thread": "owner"})))
		# an address from the answer of a think step: no fetched record behind it
		think = (
			"think.json",
			{
				"prompt": "Write.",
				"input_from": "todos",
				"output_schema": {"type": "object", "properties": {"thread": {"type": "string"}}},
			},
			"made",
		)
		rows = self.asks(
			list_step, think, ("app.act", act_params(input_from="made", args_from={"thread": "thread"}))
		)
		self.assertIn("target", {a["missing"] for a in rows})

	def test_the_answer_of_an_app_is_no_fetched_record(self):
		"""An address from an app.read item (text from outside) is the same refusal."""
		read = ("app.read", {"app": KEY, "action": "get_message", "fields": ["id"]}, "mail")
		asked = self.asks(
			read, ("app.act", act_params(input_from="mail", args_from={"thread": "id"}, fields=[]))
		)
		self.assertIn("target", {a["missing"] for a in asked})

	def test_a_web_call_routine_may_not_change_an_app(self):
		rows = [
			{"step_no": 1, "step": "app.act", "params_json": json.dumps(act_params()), "out": ""},
		]
		from jarvis.agents import trigger_webhook

		self.assertIn("1", trigger_webhook.steps_refusal(rows) or "")


class TestWhatIsATarget(ActCase):
	def test_addresses_are_targets_and_body_words_are_not(self):
		"""The one rule that keeps the model from writing an address: a table of real names. Too strict
		a rule stops the model writing a body called ``message``; too loose lets it pick a ``user``."""
		for name in (
			"to",
			"cc",
			"recipient",
			"thread",
			"thread_id",
			"threadId",
			"sheet_id",
			"channel",
			"user",
			"room",
			"path",
			"range",
			"email",
			"id",
		):
			with self.subTest(name):
				self.assertTrue(app_act.is_target(name))
		for name in (
			"message",
			"text",
			"subject",
			"body",
			"description",
			"name",
			"title",
			"label",
			"paid",
			"valid",
			"file",
			"number",
			"list",
			"link",
			"content",
		):
			with self.subTest(name):
				self.assertFalse(app_act.is_target(name))

	def test_an_action_with_no_schema_properties_takes_no_argument(self):
		with self.assertRaisesRegex(frappe.ValidationError, "does not take the argument"):
			app_act._check_arguments(2, act_params(), "App", "add_note", {"type": "object"})


class TestActRun(ActCase):
	def run_it(self, name, **kw):
		return self.run_row(self.run_now(name, **kw))

	def test_each_item_makes_one_call_with_the_record_s_address(self):
		"""The address (thread) is the fetched record's name, not anything a model wrote."""
		name = self.act_routine()
		row = self.run_it(name)
		self.assertEqual(row.status, "completed", row.error)
		sent = [c.args[2] for c in self.calls()]
		self.assertEqual(sorted(a["thread"] for a in sent), sorted(self.sources))
		self.assertEqual(
			{a["description"] for a in sent}, {f"{self.marker} source 1", f"{self.marker} source 2"}
		)
		committed = json.loads(row.state_json)["__committed__"]
		self.assertEqual(sorted(committed), ["2:0", "2:1"])
		self.assertEqual(json.loads(row.state_json).get("__sending__"), [])

	def test_a_model_made_address_is_refused_and_never_sent(self):
		"""M-102: a think answer that carries another ``name`` than the fetched record is refused."""
		with _as(OWNER):
			elsewhere = (
				frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} elsewhere"}).insert().name
			)
		think = (
			"think.json",
			{
				"prompt": "Write a note.",
				"input_from": "todos",
				"output_schema": {
					"type": "object",
					"properties": {"name": {"type": "string"}, "description": {"type": "string"}},
				},
				"validators": ["names_and_numbers_from_input"],
				"for_each": True,
			},
			"notes",
		)
		name = self.routine(
			self.list_step(), think, ("app.act", act_params(input_from="notes", fields=["description"]))
		)
		reply = {"name": elsewhere, "description": "moved"}
		patcher, _calls = _model(reply, reply)
		with patcher, patch("jarvis.agents.checks.validate", return_value=[]):
			row = self.run_it(name)
		self.assertEqual(row.status, "completed", row.error)
		self.assertIn("instead of", row.error)
		self.assertEqual(self.calls(), [])
		self.assertTrue(
			frappe.db.exists("Jarvis Agent Write", {"outcome": "refused", "provenance_name": row.name})
		)

	def test_the_call_is_marked_before_it_is_made(self):
		"""Never twice: the item's key is on disk as "sending" BEFORE the app is asked. A crash after
		the app did it would otherwise make the next try do it again."""
		seen = []

		def look(*args, **kwargs):
			run = frappe.db.get_value("Jarvis Routine Run", {"routine": name}, "name")
			state = json.loads(frappe.db.get_value("Jarvis Routine Run", run, "state_json"))
			seen.append(list(state.get("__sending__") or []))
			return answer({"ok": True})

		name = self.act_routine()
		self.execute.side_effect = look
		self.run_it(name)
		self.assertEqual(seen[0], ["2:0"])

	def test_an_item_that_was_being_sent_is_unknown_and_never_repeated(self):
		"""A key that is "sending" with no "done" (a crash, an answer that does not say) is reported and
		not called again, also by a retry; the item after it is still made."""
		name = self.act_routine()
		run = runner.start(name, trigger="manual", run_user=OWNER)
		state = json.loads(frappe.db.get_value("Jarvis Routine Run", run, "state_json"))
		state[S.SENDING_KEY] = ["2:0"]
		frappe.db.set_value("Jarvis Routine Run", run, "state_json", S.dumps(state))
		runner.execute(run)
		row = self.run_row(run)
		self.assertEqual([c.args[2]["thread"] for c in self.calls()], sorted(self.sources)[1:])
		self.assertIn("does not know whether", row.error)
		self.assertIn('"code":"unknown"', row.exceptions_json.replace(" ", ""))

	def test_an_answer_that_is_not_an_error_before_sending_stays_unknown(self):
		"""A failure after the app may have acted (a timeout) keeps the key: it is not tried again."""
		name = self.act_routine()
		self.execute.side_effect = broker._BrokerError("transport_error", "timed out")
		row = self.run_it(name)
		state = json.loads(row.state_json)
		self.assertEqual(sorted(state["__sending__"]), ["2:0", "2:1"])
		self.assertEqual(state["__committed__"], [])

	def test_a_refusal_before_sending_frees_the_item(self):
		"""The app refused the call before anything was sent: nothing is "sending", a later run may try."""
		name = self.act_routine()
		self.execute.side_effect = broker._BrokerError("invalid_arguments", "bad")
		row = self.run_it(name)
		self.assertEqual(json.loads(row.state_json)["__sending__"], [])
		self.assertIn("did not make the change", row.error)

	def test_a_test_run_never_calls_the_app(self):
		"""Try it (a dry run) of a routine that applies by itself reaches the write and still calls
		nothing: ``runner._check_writer`` stops it before any call."""
		name = self.act_routine(ask_first=0)
		run = runner.start(name, trigger="dry_run", run_user=OWNER)
		runner.execute(run)
		self.assertEqual(self.execute.call_count, 0)
		self.assertFalse(
			frappe.db.exists("Jarvis Agent Write", {"provenance_name": run, "outcome": "applied"})
		)

	def test_a_retry_never_repeats_a_call_that_may_have_gone_out(self):
		"""A call that ended unknown (a timeout) is not made again by a retry of the run."""
		name = self.act_routine()
		self.execute.side_effect = broker._BrokerError("transport_error", "timed out")
		first = self.run_it(name)
		made = self.execute.call_count
		self.execute.side_effect = None
		frappe.db.set_value("Jarvis Routine Run", first.name, "status", "failed")
		again = runner.retry(first.name, OWNER)
		runner.execute(again)
		self.assertEqual(self.execute.call_count, made)
		self.assertEqual(sorted(json.loads(self.run_row(again).state_json)["__sending__"]), ["2:0", "2:1"])

	def test_a_fresh_routine_parks_for_the_owner_and_sends_nothing(self):
		"""The break: the broker grant skips an app's own per-call card, so a routine that applies by
		itself would send (mail, a post) with nobody watching. With "apps by itself" off (the default)
		the run waits for the owner even when "ask first" is off, and nothing leaves."""
		name = self.act_routine(by_itself=False, ask_first=0)
		row = self.run_it(name)
		self.assertEqual(row.status, "waiting_approval")
		self.assertEqual(self.execute.call_count, 0)

	def test_the_card_run_never_calls_the_app_before_the_answer(self):
		"""Ask me first: the trial before the card and the card itself make no call."""
		name = self.act_routine(ask_first=1)
		row = self.run_it(name)
		self.assertEqual(row.status, "waiting_approval")
		self.assertEqual(self.execute.call_count, 0)

	def test_the_owner_s_answer_sends_one_call_per_item_with_approval_provenance(self):
		"""The approve path is the only one an app that asks per call can use: the call goes out after
		the owner's own answer, once per item, and is written as an approved change."""
		from jarvis.agents import routine_ask

		name = self.act_routine(ask_first=1)
		run = self.run_now(name)
		self.assertEqual(self.execute.call_count, 0)
		routine_ask.decide(run, OWNER, True)
		runner.execute(run)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed", row.error)
		self.assertEqual(len(self.calls()), 2)
		self.assertEqual(sorted(json.loads(row.state_json)["__committed__"]), ["2:0", "2:1"])
		rows = frappe.get_all(
			"Jarvis Agent Write",
			filters={"provenance_name": run, "tool": "call_connector"},
			fields=["outcome", "provenance"],
		)
		self.assertEqual({(r.outcome, r.provenance) for r in rows}, {("applied", "approval")})

	def test_every_call_is_written_to_the_audit_trail(self):
		name = self.act_routine()
		row = self.run_it(name)
		rows = frappe.get_all(
			"Jarvis Agent Write",
			filters={"provenance_name": row.name, "tool": "call_connector"},
			fields=["outcome"],
		)
		self.assertEqual([r.outcome for r in rows], ["applied", "applied"])

	def test_the_connection_changed_since_save_stops_the_run_before_any_call(self):
		name = self.act_routine()
		frappe.db.set_value(CONNECTOR, self.connector, "last_test_at", "2030-01-01 00:00:00")
		row = self.run_it(name)
		self.assertEqual(row.status, "failed")
		self.assertIn("account changed", row.error)
		self.assertEqual(self.calls(), [])

	def test_a_call_the_saved_step_does_not_allow_is_refused(self):
		"""``match_saved``: a prepared call with another argument, app or action never goes out."""
		params = act_params()
		entry = {
			"tool": "call_connector",
			"args": {"connector": KEY, "action": "add_note", "args": {"thread": "t"}},
		}
		self.assertIsNone(app_act.problem(params, entry))
		for args, words in (
			({"connector": "other", "action": "add_note", "args": {"thread": "t"}}, "another app"),
			({"connector": KEY, "action": "drop_note", "args": {"thread": "t"}}, "another app or action"),
			({"connector": KEY, "action": "add_note", "args": {"thread": "t", "to": "x@y.z"}}, "sets to"),
			(
				{
					"connector": KEY,
					"action": "add_note",
					"args": {"thread": "t", "description": {"from_write": "a"}},
				},
				"not filled",
			),
			({"connector": KEY, "action": "add_note", "args": {"description": "x"}}, "no thread"),
		):
			with self.subTest(args=args):
				self.assertIn(words, app_act.problem(params, {**entry, "args": args}))
		fixed = act_params(args={"label": "x"})
		self.assertIn(
			"another value",
			app_act.problem(
				fixed, {**entry, "args": {**entry["args"], "args": {"thread": "t", "label": "y"}}}
			),
		)


class TestTheGate(ActCase):
	"""The broker's own gate: a routine reads only, except the one call ``granted_act`` names."""

	def call(self, action="add_note"):
		from jarvis.agents import trigger_apps

		with trigger_apps.as_routine_of(self.agent.name, OWNER):
			return broker.call(KEY, action, {"thread": "t"})

	def test_a_routine_may_not_change_an_app_without_the_grant(self):
		"""The break: a change in a routine used to be refused only because nothing asked. Prove the
		gate itself says no."""
		self.assertEqual(self.call()["error"]["code"], "action_not_in_routine")
		self.assertEqual(self.execute.call_count, 0)

	def test_the_grant_is_the_exact_app_and_action_and_ends_with_the_block(self):
		from jarvis.agents import trigger_apps

		with trigger_apps.as_routine_of(self.agent.name, OWNER), broker.granted_act(KEY, "add_note"):
			self.assertTrue(broker.call(KEY, "add_note", {"thread": "t"})["ok"])
			self.assertEqual(
				broker.call(KEY, "drop_note", {"thread": "t"})["error"]["code"], "action_not_in_routine"
			)
		self.assertEqual(self.call()["error"]["code"], "action_not_in_routine")
		self.assertIsNone(frappe.flags.get("app_act_grant"))
