"""The core tools and the jobs they do (Amendments 20 of docs/agents-framework-contract.md).

A level agent has six reading tools, or those and six changing tools. Comments, tags,
assignments and workflow steps have no tool of their own: each is one of the core calls,
read here as a person without the System Manager role (a Jarvis User) would run it.
"""

from __future__ import annotations

import json
import re
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis import api
from jarvis.api import dispatch
from jarvis.chat import agent_persona, user_agent_sync, user_agents
from jarvis.chat.confirm_card import build_card
from jarvis.exceptions import InvalidArgumentError, PermissionDeniedError
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_abilities import AbilityCase
from jarvis.tests.test_agents_card import TELEGRAM_KEY, WEB_KEY
from jarvis.tools import _agent_run_ctx, _level_methods
from jarvis.tools.create_doc import (
	_validate_create_args,
	create_doc,
	reference_fields,
	require_reference_access,
)
from jarvis.tools.update_doc import update_doc

READ = user_agents.LEVEL_READ
CHANGE = user_agents.LEVEL_CHANGE
CUSTOM = user_agents.LEVEL_CUSTOM
TAG_ADD = "frappe.desk.doctype.tag.tag.add_tag"
TAG_REMOVE = "frappe.desk.doctype.tag.tag.remove_tag"
ASSIGN_ADD = "frappe.desk.form.assign_to.add"
ASSIGN_REMOVE = "frappe.desk.form.assign_to.remove"
WORKFLOW = "frappe.model.workflow.apply_workflow"


def _card(tool: str, args: dict) -> dict | None:
	return build_card(tool, args, {"preview": False})


class CoreCase(AbilityCase):
	def note(self, owner: str = OWNER) -> str:
		"""A Note the person can read and write: the stand-in for 'a record'."""
		with _as(owner):
			doc = frappe.get_doc(
				{"doctype": "Note", "title": f"core {frappe.generate_hash(length=6)}"}
			).insert()
		self.addCleanup(lambda: frappe.delete_doc("Note", doc.name, force=True, ignore_permissions=True))
		return doc.name

	def run_core(self, tool: str, args: dict, user: str = OWNER):
		with _as(user):
			return dispatch(tool, args)

	def comment_rows(self, note: str) -> list:
		return frappe.get_all(
			"Comment",
			filters={"reference_doctype": "Note", "reference_name": note, "comment_type": "Comment"},
			fields=["name", "content", "comment_email", "comment_type"],
		)


class TestCommentWithCreate(CoreCase):
	def values(self, note: str, **extra) -> dict:
		return {"reference_doctype": "Note", "reference_name": note, "content": "Called them.", **extra}

	def test_a_person_without_comment_rights_adds_a_comment_to_a_record_they_can_read(self):
		self.assertFalse(frappe.has_permission("Comment", "create", user=OWNER), "the premise")
		note = self.note()
		out = self.run_core("create_doc", {"doctype": "Comment", "values": self.values(note)})
		self.assertEqual(out["doctype"], "Comment")
		rows = self.comment_rows(note)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].comment_email, OWNER, "the author is the person, not what the call says")
		self.assertIn("Called them.", rows[0].content)

	def test_comment_type_comment_is_accepted_and_every_other_key_or_type_is_refused(self):
		note = self.note()
		with _as(OWNER):
			create_doc(doctype="Comment", values=self.values(note, comment_type="Comment"))
			for extra in (
				{"comment_by": "Someone else"},
				{"comment_email": "x@example.com"},
				{"published": 1},
			):
				with self.subTest(extra=extra), self.assertRaises(InvalidArgumentError):
					create_doc(doctype="Comment", values=self.values(note, **extra))
			with self.assertRaises(InvalidArgumentError):
				create_doc(doctype="Comment", values=self.values(note, comment_type="Like"))
			with self.assertRaises(InvalidArgumentError):
				create_doc(doctype="Comment", values={"reference_doctype": "Note", "content": "x"})
		self.assertEqual(len(self.comment_rows(note)), 1)

	def test_a_record_the_person_cannot_read_gets_no_comment(self):
		other_note = self.note(OTHER)
		with _as(OWNER), self.assertRaises(frappe.PermissionError):
			create_doc(doctype="Comment", values=self.values(other_note))
		self.assertEqual(self.comment_rows(other_note), [])

	def test_the_dry_run_of_a_comment_is_valid_and_writes_nothing(self):
		note = self.note()
		out = self.run_core("preview_doc", {"doctype": "Comment", "values": self.values(note)})
		self.assertTrue(out["valid"], out)
		self.assertEqual(self.comment_rows(note), [])

	def test_a_batch_may_hold_comments(self):
		note = self.note()
		with _as(OWNER):
			out = create_doc(docs=[{"doctype": "Comment", "values": self.values(note)}])
		self.assertEqual(out["created"][0]["doctype"], "Comment")
		self.assertEqual(len(self.comment_rows(note)), 1)

	def test_a_task_that_points_at_a_record_needs_read_on_that_record(self):
		mine, theirs = self.note(), self.note(OTHER)
		with _as(OWNER):
			create_doc(
				doctype="ToDo",
				values={"description": "Call", "reference_type": "Note", "reference_name": mine},
			)
			with self.assertRaises(frappe.PermissionError):
				create_doc(
					doctype="ToDo",
					values={"description": "Call", "reference_type": "Note", "reference_name": theirs},
				)
		frappe.db.delete("ToDo", {"reference_type": "Note", "reference_name": mine})


class TestTagsAndAssignmentsWithRunMethod(CoreCase):
	def test_a_tag_is_added_and_removed_with_the_tag_methods(self):
		note = self.note()
		self.run_core("run_method", {"method": TAG_ADD, "args": {"tag": "vip", "dt": "Note", "dn": note}})
		self.assertIn("vip", frappe.db.get_value("Note", note, "_user_tags") or "")
		self.run_core("run_method", {"method": TAG_REMOVE, "args": {"tag": "vip", "dt": "Note", "dn": note}})
		self.assertNotIn("vip", frappe.db.get_value("Note", note, "_user_tags") or "")

	def test_a_tag_on_a_record_the_person_cannot_write_is_refused(self):
		note = self.note(OTHER)
		# Frappe checks write after it stores the tag; a refused tool call is rolled back to its
		# savepoint (``api._run_tool``), which the test repeats here.
		frappe.db.savepoint("core_tag")
		with self.assertRaises((PermissionDeniedError, frappe.PermissionError)):
			self.run_core("run_method", {"method": TAG_ADD, "args": {"tag": "vip", "dt": "Note", "dn": note}})
		frappe.db.rollback(save_point="core_tag")
		self.assertNotIn("vip", frappe.db.get_value("Note", note, "_user_tags") or "")

	def test_an_assignment_is_made_and_taken_back_with_the_assign_methods(self):
		note = self.note()
		call = {"doctype": "Note", "name": note, "assign_to": [OTHER], "description": "Please call."}
		self.run_core("run_method", {"method": ASSIGN_ADD, "args": {"args": call}})
		todo = {"reference_type": "Note", "reference_name": note, "allocated_to": OTHER}
		self.assertEqual(frappe.db.get_value("ToDo", todo, "status"), "Open")
		self.run_core(
			"run_method",
			{"method": ASSIGN_REMOVE, "args": {"doctype": "Note", "name": note, "assign_to": OTHER}},
		)
		self.assertEqual(frappe.db.get_value("ToDo", todo, "status"), "Cancelled")
		frappe.db.delete("ToDo", {"reference_type": "Note", "reference_name": note})

	def test_an_assignment_to_a_record_the_person_cannot_read_is_refused(self):
		note = self.note(OTHER)
		call = {"doctype": "Note", "name": note, "assign_to": [OWNER]}
		with self.assertRaises((PermissionDeniedError, frappe.PermissionError)):
			self.run_core("run_method", {"method": ASSIGN_ADD, "args": {"args": call}})

	def test_a_workflow_step_resolves_to_the_guarded_method(self):
		from jarvis.tools import run_method as rm

		self.assertIn(WORKFLOW, rm._call_paths(WORKFLOW))
		self.assertNotIn(WORKFLOW, rm._DENIED)
		self.assertFalse(rm._is_denied_path(WORKFLOW))


class TestNotInTheCore(CoreCase):
	def test_an_amend_cannot_be_made_with_a_create(self):
		with _as("Administrator"), self.assertRaises(InvalidArgumentError):
			create_doc(doctype="ToDo", values={"description": "x", "amended_from": "T-1"})

	def test_the_other_tools_are_not_in_any_level(self):
		for tool in ("add_comment", "update_comment", "add_tag", "remove_tag", "assign_to", "unassign_from"):
			for level in (READ, CHANGE):
				self.assertNotIn(tool, user_agents.level_tools(level))
		agent = self.level_agent(CHANGE)
		for tool in ("send_email", "attach_to_doc", "amend_doc", "get_comments", "apply_workflow_action"):
			self.assertNotIn(tool, user_agents.ability_tools({"ability_level": CHANGE, "files_enabled": 1}))
			want = user_agents.EMAIL_OFF if tool == "send_email" else user_agents.NOT_SET_UP  # W70 extra
			self.assertEqual(
				user_agents.tool_refusal(WEB_KEY.format(agent.agent_id), OWNER, tool), want
			)


class TestCoreCards(CoreCase):
	def assert_plain(self, card_: dict):
		self.assertEqual(card_["kind"], "change")
		self.assertNotRegex(card_["headline"], r"\b[a-z]+_[a-z_]+\b")
		self.assertNotIn("frappe.", json.dumps(card_))

	def test_a_comment_created_with_create_shows_the_plain_comment_card(self):
		args = {
			"doctype": "Comment",
			"values": {
				"reference_doctype": "Sales Order",
				"reference_name": "SO-1",
				"content": "Pay on Friday.",
				"comment_type": "Comment",
			},
		}
		c = _card("create_doc", args)
		self.assert_plain(c)
		self.assertEqual(c["headline"], "Add a comment to Sales Order SO-1")
		self.assertEqual(c["text"], {"label": "Comment", "body": "Pay on Friday."})
		self.assertEqual(c["targets"], ["SO-1"])

	def test_a_comment_with_an_extra_key_or_a_wrong_type_keeps_the_generic_card(self):
		base = {"reference_doctype": "Sales Order", "reference_name": "SO-1", "content": "x"}
		for values in ({**base, "comment_by": "Y"}, {**base, "comment_type": "Like"}):
			c = _card("create_doc", {"doctype": "Comment", "values": values})
			self.assertTrue(c is None or c["kind"] == "create", c)
		c = _card("create_doc", {"doctype": "Comment", "values": base, "fields": ["owner"]})
		self.assertEqual(c["kind"], "create")

	def test_a_task_created_with_create_shows_the_assign_card(self):
		values = {
			"allocated_to": "ann@example.com",
			"reference_type": "Customer",
			"reference_name": "Acme",
			"description": "Call them.",
			"date": "2026-12-01",
		}
		c = _card("create_doc", {"doctype": "ToDo", "values": values})
		self.assert_plain(c)
		self.assertEqual(c["headline"], "Assign Customer Acme to ann@example.com")
		self.assertEqual(c["text"], {"label": "Task", "body": "Call them."})
		self.assertIn({"label": "Due date", "value": "2026-12-01"}, c["rows"])
		plain = _card("create_doc", {"doctype": "ToDo", "values": {"description": "Just a task"}})
		self.assertEqual(plain["kind"], "create", "a task that names no record keeps the generic card")
		extra = _card("create_doc", {"doctype": "ToDo", "values": {**values, "status": "Closed"}})
		self.assertEqual(extra["kind"], "create")

	def test_an_assignment_by_method_shows_the_assign_card(self):
		call = {"doctype": "Customer", "name": "Acme", "assign_to": ["ann@example.com"]}
		c = _card("run_method", {"method": ASSIGN_ADD, "args": {"args": call}})
		self.assert_plain(c)
		self.assertEqual(c["headline"], "Assign Customer Acme to ann@example.com")
		c = _card(
			"run_method",
			{
				"method": ASSIGN_REMOVE,
				"args": {"doctype": "Customer", "name": "Acme", "assign_to": "ann@example.com"},
			},
		)
		self.assert_plain(c)
		self.assertEqual(c["headline"], "Take ann@example.com off Customer Acme")
		two = {**call, "assign_to": ["a@example.com", "b@example.com"]}
		self.assertEqual(_card("run_method", {"method": ASSIGN_ADD, "args": {"args": two}})["kind"], "method")

	def test_a_tag_by_method_shows_the_tag_card(self):
		c = _card("run_method", {"method": TAG_ADD, "args": {"tag": "vip", "dt": "Customer", "dn": "Acme"}})
		self.assert_plain(c)
		self.assertEqual(c["headline"], "Add the tag vip to Customer Acme")
		c = _card(
			"run_method", {"method": TAG_REMOVE, "args": {"tag": "vip", "dt": "Customer", "dn": "Acme"}}
		)
		self.assertEqual(c["headline"], "Remove the tag vip from Customer Acme")
		extra = {"tag": "vip", "dt": "Customer", "dn": "Acme", "color": "#fff"}
		self.assertEqual(_card("run_method", {"method": TAG_ADD, "args": extra})["kind"], "method")

	def test_a_workflow_step_by_method_shows_a_plain_card(self):
		doc = json.dumps({"doctype": "Leave Application", "name": "HR-LAP-1"})
		c = _card("run_method", {"method": WORKFLOW, "args": {"doc": doc, "action": "Approve"}})
		self.assert_plain(c)
		self.assertEqual(c["headline"], "Approve Leave Application HR-LAP-1")

	def test_the_other_shapes_keep_their_existing_cards(self):
		for tool, args, kind in (
			("create_doc", {"doctype": "Customer", "values": {"customer_name": "Acme"}}, "create"),
			("run_method", {"method": "frappe.client.get_count", "args": {"doctype": "User"}}, "method"),
			("run_method", {"method": "set_status", "doctype": "Note", "name": "N-1"}, "method"),
			("submit_doc", {"doctype": "Sales Order", "name": "SO-1"}, "verb"),
			("cancel_doc", {"doctype": "Sales Order", "name": "SO-1"}, "verb"),
			("delete_doc", {"doctype": "Sales Order", "name": "SO-1"}, "verb"),
		):
			with self.subTest(tool=tool, args=args):
				self.assertEqual(_card(tool, args)["kind"], kind)


class TestPersonaPerLevel(CoreCase):
	"""One persona for every agent (Amendments 21): the sections of ``agent_persona``."""

	def body(self, **values):
		agent = self.make_agent(**values)
		with patch("jarvis.agents.card.models_offered", return_value=[]):
			return next(e for e in user_agent_sync.build_payload() if e["id"] == agent.agent_id)["body"]

	def test_an_agent_says_it_reads_records_and_runs_reports(self):
		body = self.body(tools_json="[]", ability_level=READ, enabled=1)
		self.assertIn("You can: read records and run reports;", body)

	def test_an_agent_lists_the_six_changes_and_the_card_rule(self):
		body = self.body(tools_json="[]", ability_level=CHANGE, enabled=1)
		self.assertIn("create, update, delete, submit and cancel records", body)
		self.assertIn(agent_persona.CARD_RULE, body)
		self.assertNotIn("send email (with a card)", body)

	def test_how_to_follows_the_changing_tools_short_and_free_of_tool_names(self):
		how = agent_persona.HOW_TO
		self.assertLessEqual(len(how), 500)
		self.assertNotRegex(how, "[\u2013\u2014]")
		without_paths = re.sub(r"frappe(\.\w+)+", "", how)
		# ``assign_to`` is also the name of the argument of the Frappe assignment function
		without_paths = without_paths.replace("assign_to", "")
		for tool in user_agents.pickable_tools():
			self.assertNotIn(tool, without_paths, tool)
		for words in ("comment", "tag", "assignment", "workflow"):
			self.assertIn(words, how.lower())
		self.assertIn(how, self.body(tools_json="[]", ability_level=CHANGE, enabled=1))
		# a Custom agent with no changing pick gets no recipe
		self.assertNotIn(
			"Common jobs",
			self.body(tools_json='["get_list"]', ability_level=CUSTOM, enabled=1, agent_name="C"),
		)

	def test_an_agent_says_what_to_do_when_there_is_no_way_to_do_it(self):
		body = self.body(tools_json="[]", ability_level=CHANGE, enabled=1)
		self.assertIn("You cannot send email.", body)
		self.assertNotIn("files and exports (Extras)", body)
		self.assertIn("Never claim what you did not do", body)
		self.assertIn("You cannot create other agents", body)
		self.assertNotRegex(body, "[\u2013\u2014]")


class TestTelegramCore(CoreCase):
	def setUp(self):
		super().setUp()
		from unittest.mock import patch

		self._start(patch("jarvis.agents.channels.link_refusal", return_value=None))

	def test_the_core_reads_are_in_the_pure_read_catalogue(self):
		for tool in user_agents.CORE_READ:
			self.assertTrue(user_agents.is_pure_read(tool), tool)

	def test_a_telegram_session_keeps_the_core_reads_and_refuses_the_core_changes(self):
		agent = self.level_agent(CHANGE)
		key = TELEGRAM_KEY.format(agent.agent_id)
		for tool in user_agents.CORE_READ:
			with self.subTest(tool=tool):
				self.assertIsNone(user_agents.tool_refusal(key, OWNER, tool))
		for tool in set(user_agents.CORE_CHANGE) - set(user_agents.CORE_READ):
			with self.subTest(tool=tool):
				self.assertEqual(user_agents.tool_refusal(key, OWNER, tool), user_agents.TELEGRAM_READ_ONLY)


class TestCustomAgentsAreUntouched(CoreCase):
	def test_a_custom_agent_keeps_exactly_its_picks_whatever_the_switches_say(self):
		picks = ["get_list", "add_comment", "send_email", "export_excel"]
		agent = self.make_agent(
			tools_json=json.dumps(picks), enabled=1, memory_enabled=0, files_enabled=1, apps_enabled=1
		)
		row = frappe.db.get_value("Jarvis User Agent", agent.name, "*", as_dict=True)
		# its picks, and the two routine tools the routines switch (default on) gives it
		self.assertEqual(
			user_agents.effective_tools(row),
			[*sorted(picks), "propose_routine", "save_routine", "my_settings"],
		)
		key = WEB_KEY.format(agent.agent_id)
		for tool in picks:
			self.assertIsNone(user_agents.tool_refusal(key, OWNER, tool), tool)
		self.assertIsNone(user_agents.tool_refusal(key, OWNER, "save_routine"))
		frappe.db.set_value("Jarvis User Agent", agent.name, "routines_enabled", 0)
		self.assertIsNotNone(user_agents.tool_refusal(key, OWNER, "save_routine"))


class TestCustomFileToolsFollowThePicks(CoreCase):
	def test_files_always_on_does_not_add_file_tools_to_a_custom_agent(self):
		# OWNER 2026-12-02: files are always on for the levels; Custom keeps its own picks.
		agent = self.make_agent(
			tools_json=json.dumps(["get_list", "read_file"]), enabled=1, memory_enabled=0, files_enabled=0
		)
		row = frappe.db.get_value("Jarvis User Agent", agent.name, "*", as_dict=True)
		tools = user_agents.effective_tools(row)
		self.assertIn("read_file", tools)
		self.assertNotIn("export_excel", tools)
		self.assertNotIn("download_pdf", tools)


class TestRoutineSentenceForLevels(CoreCase):
	def test_a_level_agent_is_told_plainly_when_a_routine_needs_more_than_it_has(self):
		from jarvis.agents import step_registry

		sentence = step_registry.missing_tools_sentence(CHANGE, ["create_doc"], 4)
		self.assertNotIn("send_email", sentence)
		self.assertNotRegex(sentence, "[\u2013\u2014]")
		self.assertIn("main Jarvis chat", sentence)


class TestLevelMethods(CoreCase):
	"""``run_method`` at a level is an explicit list, judged on the resolved target and on the
	agent the session key names (Amendments 20)."""

	def listed(self, method, doctype=None, name=None):
		return _level_methods.refusal({"method": method, "doctype": doctype, "name": name}, CHANGE)

	def test_the_list_holds_exactly_what_the_core_needs_each_with_a_reason(self):
		self.assertEqual(
			set(_level_methods.LEVEL_METHODS),
			{TAG_ADD, TAG_REMOVE, ASSIGN_ADD, ASSIGN_REMOVE, WORKFLOW},
		)
		self.assertTrue(all(_level_methods.LEVEL_METHODS.values()))
		for path in _level_methods.LEVEL_METHODS:
			self.assertIsNone(self.listed(path), path)

	def test_a_listed_method_reaches_the_confirm_card_for_a_level_agent(self):
		agent = self.level_agent(CHANGE)
		note = self.note()
		args = {"method": TAG_ADD, "args": {"tag": "vip", "dt": "Note", "dn": note}}
		r, captured, _conv = self.park_in_thread(agent, "run_method", args)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertIsNotNone(captured.get("token"))

	def test_a_whitelisted_function_that_is_not_listed_is_refused_for_a_level_agent(self):
		args = {"method": "frappe.client.get_count", "args": {"doctype": "User"}}
		frappe.is_whitelisted(frappe.get_attr(args["method"]))  # the premise: raises when it is not
		agent = self.level_agent(CHANGE)
		r, captured, _conv = self.park_in_thread(agent, "run_method", args)
		self.assertFalse(r["ok"], r)
		self.assertEqual(r["error"]["message"], user_agents.NOT_SET_UP)
		self.assertIsNone(captured.get("token"), "no card is parked")

	def test_the_same_function_still_parks_for_a_custom_agent_that_picked_run_method(self):
		args = {"method": "frappe.client.get_count", "args": {"doctype": "User"}}
		custom = self.make_agent(tools_json='["get_list", "run_method"]', enabled=1, agent_name="Picked")
		r, captured, _conv = self.park_in_thread(custom, "run_method", args)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertIsNotNone(captured.get("token"))

	def test_every_spelling_that_is_not_the_exact_path_is_refused(self):
		"""The path checked is the path run: a spelling that only normalises to a listed path is
		refused, never rewritten."""
		for odd in (
			".frappe.desk.form.assign_to.add",
			"frappe.desk.form.assign_to.add.",
			"frappe..desk.form.assign_to.add",
			"..FRAPPE.Desk.Form.Assign_To.Add",
			"Frappe.desk.form.assign_to.add",
			"  frappe.desk.form.assign_to.add  ",
			"frappe.desk.form.assign_to.add\n",
			"frappe.desk.form.assign_to.add_multiple",
			"frappe.desk.form.assign_to",
			"x.frappe.desk.form.assign_to.add",
			"",
		):
			with self.subTest(method=odd):
				self.assertEqual(self.listed(odd), user_agents.NOT_SET_UP)
		self.assertIsNone(self.listed(ASSIGN_ADD))

	def test_a_near_miss_is_refused_at_park_in_the_tool_and_at_confirm(self):
		agent = self.level_agent(CHANGE)
		note = self.note()
		odd = {"method": "." + TAG_ADD.upper(), "args": {"tag": "vip", "dt": "Note", "dn": note}}
		r, captured, conv = self.park_in_thread(agent, "run_method", odd)
		self.assertEqual(r["error"]["message"], user_agents.NOT_SET_UP)
		self.assertIsNone(captured.get("token"))
		self.assertFalse(api._agent_method_refusal(odd, conv)["ok"])
		_agent_run_ctx.set_session_key(WEB_KEY.format(agent.agent_id))
		self.addCleanup(_agent_run_ctx.clear_session_key)
		with self.assertRaises(PermissionDeniedError):
			self.run_core("run_method", odd)
		self.assertNotIn("vip", frappe.db.get_value("Note", note, "_user_tags") or "")

	def test_the_parked_card_and_the_executed_call_carry_the_identical_path(self):
		agent = self.level_agent(CHANGE)
		note = self.note()
		args = {"method": TAG_ADD, "args": {"tag": "vip", "dt": "Note", "dn": note}}
		_r, captured, conv = self.park_in_thread(agent, "run_method", args)
		sealed = captured["kwargs"]["args"]
		self.assertEqual(sealed["method"], TAG_ADD)
		self.assertEqual(captured["kwargs"]["preview"]["card"]["headline"], f"Add the tag vip to Note {note}")
		self.assertIsNone(api._agent_method_refusal(sealed, conv))
		_agent_run_ctx.set_session_key(WEB_KEY.format(agent.agent_id))
		self.addCleanup(_agent_run_ctx.clear_session_key)
		self.run_core("run_method", sealed)
		self.assertIn("vip", frappe.db.get_value("Note", note, "_user_tags") or "")
		with self.assertRaises(PermissionDeniedError):
			self.run_core("run_method", {"method": "frappe.client.get_count", "args": {"doctype": "User"}})

	def test_a_replaced_method_is_not_the_listed_one(self):
		with patch("frappe.override_whitelisted_method", return_value="frappe.client.get_count"):
			self.assertEqual(self.listed(ASSIGN_ADD), user_agents.NOT_SET_UP)

	def test_a_document_method_needs_write_on_the_record(self):
		mine, theirs = self.note(), self.note(OTHER)
		with _as(OWNER):
			self.assertIsNone(self.listed("add_comment", "Note", mine))
			self.assertEqual(self.listed("add_comment", "Note", theirs), user_agents.NOT_SET_UP)
			# the same lookup the runner does: a method that is not whitelisted, private or
			# missing is not a document method the level may call
			for method in ("validate", "_validate", "no_such_method", "add_comment ", "Add_Comment"):
				with self.subTest(method=method):
					self.assertEqual(self.listed(method, "Note", mine), user_agents.NOT_SET_UP)

	def test_an_agent_that_cannot_be_found_gets_nothing_and_a_stored_read_only_is_the_one_level(self):
		args = {"method": TAG_ADD}
		self.assertEqual(_level_methods.refusal(args, None), user_agents.NOT_SET_UP)
		self.assertIsNone(_level_methods.refusal(args, READ))
		self.assertIsNone(_level_methods.refusal(args, CUSTOM))
		self.assertEqual(_level_methods.level_of_context(), (False, None))

	def test_the_level_is_read_from_the_session_agent_not_from_the_arguments(self):
		reader = self.level_agent(READ, agent_name="Reader")
		_agent_run_ctx.set_session_key(WEB_KEY.format(reader.agent_id))
		self.addCleanup(_agent_run_ctx.clear_session_key)
		self.assertEqual(_level_methods.level_of_context(), (True, CHANGE))
		with self.assertRaises(PermissionDeniedError):
			self.run_core(
				"run_method",
				{
					"method": "frappe.client.get_count",
					"args": {"doctype": "User"},
					"agent": "x",
					"level": CUSTOM,
				},
			)

	def test_a_confirm_for_a_method_the_list_does_not_name_is_refused(self):
		agent = self.level_agent(CHANGE)
		note = self.note()
		args = {"method": TAG_ADD, "args": {"tag": "vip", "dt": "Note", "dn": note}}
		_r, _captured, conv = self.park_in_thread(agent, "run_method", args)
		self.assertIsNone(api._agent_method_refusal(args, conv))
		other = {"method": "frappe.client.get_count", "args": {"doctype": "User"}}
		self.assertFalse(api._agent_method_refusal(other, conv)["ok"])
		self.assertIsNone(api._agent_method_refusal(args, None), "an ordinary chat is not judged")


class TestReferenceParity(CoreCase):
	def todo(self, note: str) -> str:
		with _as(OWNER):
			doc = frappe.get_doc(
				{"doctype": "ToDo", "description": "Call", "reference_type": "Note", "reference_name": note}
			).insert()
		self.addCleanup(lambda: frappe.delete_doc("ToDo", doc.name, force=True, ignore_permissions=True))
		return doc.name

	def test_the_create_branch_runs_and_refuses_a_task_on_a_record_the_person_cannot_read(self):
		theirs = self.note(OTHER)
		with _as(OWNER), self.assertRaises(frappe.PermissionError):
			_validate_create_args(
				"ToDo", {"description": "x", "reference_type": "Note", "reference_name": theirs}
			)
			self.fail("the guard did not refuse")

	def test_moving_a_tasks_reference_through_update_is_judged_on_the_stored_values(self):
		mine, theirs = self.note(), self.note(OTHER)
		todo = self.todo(mine)
		with _as(OWNER):
			with self.assertRaises(frappe.PermissionError):
				update_doc(doctype="ToDo", name=todo, changes={"reference_name": theirs})
			update_doc(doctype="ToDo", name=todo, changes={"description": "Call again"})
			again = self.note()
			update_doc(doctype="ToDo", name=todo, changes={"reference_name": again})
		self.assertEqual(frappe.db.get_value("ToDo", todo, "reference_name"), again)

	def test_changing_only_the_kind_is_judged_with_the_stored_name(self):
		mine = self.note()
		todo = self.todo(mine)
		with (
			_as(OWNER),
			self.assertRaises((frappe.PermissionError, frappe.DoesNotExistError, frappe.ValidationError)),
		):
			update_doc(doctype="ToDo", name=todo, changes={"reference_type": "User"})

	def test_a_bulk_update_is_judged_per_record(self):
		mine, theirs = self.note(), self.note(OTHER)
		first, second = self.todo(mine), self.todo(self.note())
		frappe.db.savepoint("ref_bulk")
		with _as(OWNER), self.assertRaises(frappe.PermissionError):
			update_doc(
				doctype="ToDo",
				updates=[
					{"name": first, "changes": {"description": "ok"}},
					{"name": second, "changes": {"reference_name": theirs}},
				],
			)
		frappe.db.rollback(save_point="ref_bulk")
		self.assertEqual(frappe.db.get_value("ToDo", second, "reference_name") != theirs, True)

	def test_a_comment_and_a_tag_link_point_only_where_the_person_may(self):
		mine, theirs = self.note(), self.note(OTHER)
		with _as(OWNER):
			require_reference_access("Comment", {"reference_doctype": "Note", "reference_name": mine})
			require_reference_access("Tag Link", {"document_type": "Note", "document_name": mine})
			with self.assertRaises(frappe.PermissionError):
				require_reference_access("Comment", {"reference_doctype": "Note", "reference_name": theirs})
			with self.assertRaises(frappe.PermissionError):
				require_reference_access("Tag Link", {"document_type": "Note", "document_name": theirs})
			with self.assertRaises(frappe.PermissionError):
				_validate_create_args(
					"Tag Link", {"document_type": "Note", "document_name": theirs, "tag": "vip"}
				)
			_validate_create_args("Tag Link", {"document_type": "Note", "document_name": mine, "tag": "vip"})
		self.assertEqual(reference_fields("Comment"), ("reference_doctype", "reference_name"))
		self.assertEqual(reference_fields("Customer"), ())
