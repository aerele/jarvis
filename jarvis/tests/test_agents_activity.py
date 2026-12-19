"""BASE-8: each user agent's Activity list (``api_controls.list_agent_activity``).

The list reads ``Jarvis Agent Write`` rows stamped with the agent: a routine step is
stamped from the runner's flags, a confirmed chat or Telegram card from ``agent_scope``
around the confirm. The owner sees every row, a shared person only their own.
"""

from __future__ import annotations

import frappe

from jarvis import agent_audit
from jarvis.agents import api_controls
from jarvis.chat import user_agents
from jarvis.chat.pending_actions import _execute
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_runner import SM_USER
from jarvis.tests.test_agents_runner import TestRoutineRunner as _Runner

WRITE = "Jarvis Agent Write"


class TestAgentActivity(_Runner):
	"""Reuses the runner fixtures; the inherited runner tests are dropped below."""

	def auto_routine(self):
		"""A routine set to "Run by itself" that creates a ToDo per item of step 1."""
		return self.routine(
			self.list_step(),
			(
				"erp.create_draft",
				{"doctype": "ToDo", "values_from": "todos", "fields": ["description"]},
				"made",
			),
		)

	def write(self, actor=OWNER, agent=None, **values):
		"""One audit row as the sink writes it (``record_write``), for the agent."""
		args = {"doctype": "ToDo", "name": values.pop("ref_name", "TD-0001")}
		with agent_audit.agent_scope(agent or self.agent.name):
			return agent_audit.record_write(
				actor=actor,
				tool=values.pop("tool", "update_doc"),
				args=args,
				result=None,
				outcome=values.pop("outcome", "applied"),
				provenance=values.pop("provenance", "chat"),
			)

	def activity(self, user=OWNER, **kw):
		with _as(user):
			return api_controls.list_agent_activity(self.agent.name, **kw)["data"]

	# the stamp

	def test_the_scope_stamps_and_restores(self):
		self.assertIsNone(agent_audit.current_agent())
		with agent_audit.agent_scope("outer"):
			with agent_audit.agent_scope(None):
				self.assertEqual(agent_audit.current_agent(), "outer")
			with agent_audit.agent_scope("inner"):
				self.assertEqual(agent_audit.current_agent(), "inner")
			self.assertEqual(agent_audit.current_agent(), "outer")
		self.assertIsNone(agent_audit.current_agent())
		name = self.write()
		self.assertEqual(frappe.db.get_value(WRITE, name, "agent"), self.agent.name)
		plain = agent_audit.record_write(OWNER, "update_doc", {"doctype": "ToDo"}, None, "applied", "chat")
		self.assertEqual(frappe.db.get_value(WRITE, plain, "agent") or "", "")

	def test_a_routine_step_is_stamped_from_the_runner_flags(self):
		frappe.flags.in_agent_routine, frappe.flags.agent_routine_agent = True, self.agent.name
		try:
			self.assertEqual(agent_audit.current_agent(), self.agent.name)
		finally:
			frappe.flags.in_agent_routine, frappe.flags.agent_routine_agent = None, None

	def test_a_card_names_its_agent(self):
		row = frappe.db.get_value(DOCTYPE, self.agent.name, "*", as_dict=True)
		with _as(OWNER):
			conv = user_agents.open_conversation(row)
		card = frappe._dict(name="PA-AF-1", kind="chat", conversation=conv)
		self.assertEqual(_execute._write_agent(card), self.agent.name)
		self.assertIsNone(_execute._write_agent(frappe._dict(name="PA-AF-2", kind="chat", conversation=None)))
		frappe.get_doc(
			{
				"doctype": "Jarvis Channel Card",
				"token_hash": f"af-activity-{frappe.generate_hash(length=8)}",
				"pending_action": "PA-AF-3",
				# Closed: a live card with no expiry is swept by ``expire_cards`` once a later
				# test in this class commits (the approval does), and it fails other suites.
				"status": "Approved",
				"agent": self.agent.name,
			}
		).insert(ignore_permissions=True)
		telegram = frappe._dict(name="PA-AF-3", kind="telegram", conversation=None)
		self.assertEqual(_execute._write_agent(telegram), self.agent.name)

	# routines end to end

	def test_a_routine_that_runs_by_itself_shows_run_by_itself(self):
		run = self.run_now(self.auto_routine())
		self.assertEqual(self.run_row(run).status, "completed", self.run_row(run).error)
		rows = self.activity()["rows"]
		mine = [r for r in rows if r["run"] == run]
		self.assertTrue(mine, rows)
		for r in mine:
			self.assertTrue(r["run_by_itself"])
			self.assertIsNone(r["approved_by"])
			self.assertEqual(r["change"], "Created")
			self.assertEqual(r["record"]["doctype"], "ToDo")
			self.assertEqual(r["routine_title"], "AF routine")
			self.assertEqual(r["by"], OWNER)

	def test_an_approved_routine_write_names_the_approver(self):
		run, request = self.park()
		self.approve(request)
		from jarvis.agents import runner

		runner.resume(run, OWNER)
		rows = [r for r in self.activity()["rows"] if r["run"] == run]
		self.assertTrue(rows)
		for r in rows:
			self.assertFalse(r["run_by_itself"])
			self.assertEqual(r["approved_by"], OWNER)

	# who sees what

	def test_a_shared_person_sees_only_their_own_changes(self):
		self.share(OTHER)
		self.write(actor=OWNER, ref_name="TD-OWNER")
		self.write(actor=OTHER, ref_name="TD-OTHER")
		mine = self.activity(OTHER)
		self.assertEqual(mine["scope"], "mine")
		self.assertEqual({r["by"] for r in mine["rows"]}, {OTHER})
		every = self.activity(OWNER)
		self.assertEqual(every["scope"], "all")
		self.assertEqual({r["by"] for r in every["rows"]}, {OWNER, OTHER})

	def test_the_owner_does_not_see_the_name_of_a_record_they_cannot_read(self):
		self.share(OTHER)
		with _as(OTHER):
			todo = frappe.get_doc({"doctype": "ToDo", "description": "private to other"}).insert()
		self.write(actor=OTHER, ref_name=todo.name)
		(row,) = [r for r in self.activity(OWNER)["rows"] if r["by"] == OTHER]
		self.assertEqual(row["record"], {"doctype": "ToDo", "name": "", "title": ""})
		with _as(SM_USER):
			admin = api_controls.list_agent_activity(self.agent.name)["data"]
		(seen,) = [r for r in admin["rows"] if r["by"] == OTHER]
		self.assertEqual(seen["record"]["name"], todo.name)

	def test_a_row_carries_the_record_title_when_the_doctype_has_one(self):
		todo = frappe.get_doc({"doctype": "Note", "title": "Follow up Ravi", "public": 1}).insert()
		self.write(ref_name="TD-0001")
		with agent_audit.agent_scope(self.agent.name):
			agent_audit.record_write(
				actor=OWNER,
				tool="update_doc",
				args={"doctype": "Note", "name": todo.name},
				result=None,
				outcome="applied",
				provenance="chat",
			)
		rows = self.activity()["rows"]
		note = [r for r in rows if r["record"]["doctype"] == "Note"]
		self.assertEqual(note[0]["record"], {"doctype": "Note", "name": todo.name, "title": "Follow up Ravi"})
		# ToDo has no title field: the title stays empty, the name is shown
		plain = [r for r in rows if r["record"]["doctype"] == "ToDo"]
		self.assertEqual(plain[0]["record"]["title"], "")

	def test_a_comment_row_shows_the_record_it_is_on(self):
		# Catches an activity row that says only "Comment" and not what was commented on.
		note = frappe.get_doc({"doctype": "Note", "title": "Call Ravi", "public": 1}).insert()
		comment = note.add_comment("Comment", "sent the quote")
		with agent_audit.agent_scope(self.agent.name):
			agent_audit.record_write(
				actor=OWNER,
				tool="create_doc",
				args={"doctype": "Comment", "name": comment.name},
				result=None,
				outcome="applied",
				provenance="chat",
			)
		rows = [r for r in self.activity()["rows"] if r["tool"] == "create_doc"]
		self.assertEqual(rows[0]["record"], {"doctype": "Note", "name": note.name, "title": "Call Ravi"})

	def test_the_owner_does_not_see_the_title_of_another_persons_routine(self):
		"""Security review finding 7: a shared person's routine is private to them."""
		run = self.run_now(self.auto_routine())
		self.assertEqual(self.run_row(run).status, "completed", self.run_row(run).error)
		routine = frappe.db.get_value("Jarvis Routine Run", run, "routine")
		# Stand in for a routine a shared person made on this agent: it is theirs, not the owner's.
		frappe.db.set_value("Jarvis Routine", routine, "routine_owner", OTHER)
		rows = [r for r in self.activity(OWNER)["rows"] if r["run"] == run]
		self.assertTrue(rows)
		self.assertEqual({r["routine_title"] for r in rows}, {""})
		with _as(SM_USER):
			admin = api_controls.list_agent_activity(self.agent.name)["data"]["rows"]
		self.assertEqual({r["routine_title"] for r in admin if r["run"] == run}, {"AF routine"})

	def test_anyone_else_is_refused_with_the_same_words(self):
		with _as(OTHER):
			for agent in (self.agent.name, "no-such-agent"):
				with self.subTest(agent=agent), self.assertRaises(frappe.PermissionError) as raised:
					api_controls.list_agent_activity(agent)
				self.assertIn("cannot see this agent's activity", str(raised.exception))

	def test_discarded_and_refused_writes_are_left_out_and_pages_work(self):
		for i in range(3):
			self.write(ref_name=f"TD-{i}")
		self.write(outcome="discarded")
		self.write(outcome="refused")
		page = self.activity(page_length=2)
		self.assertEqual(len(page["rows"]), 2)
		self.assertTrue(page["has_more"])
		rest = self.activity(start=2, page_length=2)
		self.assertEqual(len(rest["rows"]), 1)
		self.assertFalse(rest["has_more"])
		self.assertEqual({r["outcome"] for r in page["rows"] + rest["rows"]}, {"applied"})
		self.assertTrue(all(r["approved_by"] == OWNER for r in page["rows"]))


for _name in [n for n in dir(_Runner) if n.startswith("test_")]:
	setattr(TestAgentActivity, _name, None) if _name not in TestAgentActivity.__dict__ else None
