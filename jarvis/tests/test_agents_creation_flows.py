"""Flow reader for the agent creation flow (B2): Workflow or docstatus, and the person's overlay."""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.agents.creation import flows


def _part(*rows):
	doc = frappe.new_doc("Jarvis Work Part")
	for key, who, may in rows:
		state, action, next_state = key.split("|")
		doc.append(
			"transitions",
			{
				"transition_key": key,
				"state": state,
				"action": action,
				"next_state": next_state,
				"who": who,
				"agent_may": may,
				"approver": "boss@example.com",
				"readiness": "ready",
			},
		)
	return doc


class TestReadFlow(FrappeTestCase):
	def test_non_submittable_has_one_saved_state_and_one_save_step(self):
		with patch.object(flows, "get_workflow_name", return_value=None):
			flow = flows.read_flow("ToDo")
		self.assertFalse(flow["submittable"])
		self.assertEqual(flow["source"], "docstatus")
		self.assertEqual([s["doc_status"] for s in flow["states"]], [0])
		self.assertEqual([t["key"] for t in flow["transitions"]], ["Saved|Save|Saved"])

	def test_submittable_without_workflow_is_draft_submitted_cancelled(self):
		if not frappe.db.exists("DocType", "Purchase Invoice"):
			self.skipTest("ERPNext not installed")
		with patch.object(flows, "get_workflow_name", return_value=None):
			flow = flows.read_flow("Purchase Invoice")
		self.assertTrue(flow["submittable"])
		self.assertEqual([s["doc_status"] for s in flow["states"]], [0, 1, 2])
		self.assertEqual(
			[t["key"] for t in flow["transitions"]],
			["Draft|Submit|Submitted", "Submitted|Cancel|Cancelled"],
		)
		self.assertTrue(all(t["allowed"] == "" for t in flow["transitions"]))

	def test_active_workflow_gives_its_states_transitions_and_keys(self):
		for state in ("B2 Open", "B2 Done"):
			frappe.get_doc({"doctype": "Workflow State", "workflow_state_name": state}).insert(
				ignore_if_duplicate=True
			)
		frappe.get_doc({"doctype": "Workflow Action Master", "workflow_action_name": "B2 Finish"}).insert(
			ignore_if_duplicate=True
		)
		wf = frappe.get_doc(
			{
				"doctype": "Workflow",
				"workflow_name": "B2 ToDo Flow",
				"document_type": "ToDo",
				"is_active": 1,
				"workflow_state_field": "workflow_state",
				"states": [
					{"state": "B2 Open", "doc_status": "0", "allow_edit": "All"},
					{"state": "B2 Done", "doc_status": "0", "allow_edit": "All"},
				],
				"transitions": [
					{
						"state": "B2 Open",
						"action": "B2 Finish",
						"next_state": "B2 Done",
						"allowed": "All",
						"condition": "doc.priority == 'High'",
					}
				],
			}
		).insert()
		# Gone for the next test even if something commits before the rollback: a live workflow
		# on ToDo changes what every later ToDo test sees.
		self.addCleanup(self._remove_workflow, wf.name)
		frappe.cache.hdel("workflow", "ToDo")
		flow = flows.read_flow("ToDo")
		self.assertEqual(flow["source"], "workflow")
		self.assertEqual(flow["workflow"], wf.name)
		self.assertEqual([s["state"] for s in flow["states"]], ["B2 Open", "B2 Done"])
		t = flow["transitions"][0]
		self.assertEqual(t["key"], "B2 Open|B2 Finish|B2 Done")
		self.assertEqual((t["allowed"], t["condition"]), ("All", "doc.priority == 'High'"))

	@staticmethod
	def _remove_workflow(name: str) -> None:
		"""The saved workflow may already be committed (the insert does not stay in this test's
		transaction), so it is deleted for real and the delete committed, then the cache dropped."""
		frappe.db.rollback()
		if frappe.db.exists("Workflow", name):
			frappe.delete_doc("Workflow", name, force=True, ignore_permissions=True)
			frappe.db.commit()
		frappe.cache.hdel("workflow", "ToDo")

	def tearDown(self):
		frappe.db.rollback()
		frappe.cache.hdel("workflow", "ToDo")


class TestDefaultAgentMay(FrappeTestCase):
	def test_a_fresh_flow_starts_submit_and_cancel_as_ask_and_other_steps_as_never(self):
		"""Submit and Cancel defaulted to never, which put them on the agent's Never list. They must
		start as "ask"; a plain Save or Reject must still start as never."""
		flow = {
			"source": "docstatus",
			"workflow": None,
			"transitions": [
				flows._transition("Draft", "Submit", "Submitted"),
				flows._transition("Submitted", "Cancel", "Cancelled"),
				flows._transition("Pending", "Approve", "Approved"),
				flows._transition("Pending", "Reject", "Rejected"),
				flows._transition("Saved", "Save", "Saved"),
			],
		}
		part = frappe.new_doc("Jarvis Work Part")
		flows.overlay_transitions(part, flow)
		self.assertEqual(
			{r.action: r.agent_may for r in part.transitions},
			{"Submit": "ask", "Cancel": "ask", "Approve": "ask", "Reject": "never", "Save": "never"},
		)


class TestOverlay(FrappeTestCase):
	FLOW = {
		"source": "docstatus",
		"workflow": None,
		"transitions": [
			flows._transition("Draft", "Submit", "Submitted"),
			flows._transition("Submitted", "Cancel", "Cancelled"),
		],
	}

	def test_surviving_keys_keep_person_fields_new_ones_start_closed(self):
		part = _part(("Draft|Submit|Submitted", "clerk@example.com", "prepare"))
		part.status = "confirmed"
		flows.overlay_transitions(part, self.FLOW)
		rows = {r.transition_key: r for r in part.transitions}
		kept = rows["Draft|Submit|Submitted"]
		self.assertEqual(
			(kept.who, kept.agent_may, kept.approver), ("clerk@example.com", "prepare", "boss@example.com")
		)
		new = rows["Submitted|Cancel|Cancelled"]
		self.assertEqual((new.agent_may, new.readiness, new.who or ""), ("ask", "missing", ""))
		self.assertEqual(part.status, "confirmed")
		self.assertEqual(part.flow_source, "docstatus")

	def test_vanished_key_is_kept_and_marks_the_part_changed(self):
		part = _part(("Draft|Approve|Approved", "clerk@example.com", "ask"))
		part.status = "confirmed"
		self.assertEqual(flows.vanished_keys(part, self.FLOW), ["Draft|Approve|Approved"])
		flows.overlay_transitions(part, self.FLOW)
		keys = [r.transition_key for r in part.transitions]
		self.assertIn("Draft|Approve|Approved", keys)
		self.assertEqual(part.status, "changed")


class TestStepWords(FrappeTestCase):
	def test_condition_words_table(self):
		cases = {
			"": "",
			"doc.grand_total > 100000": "Only over Rs 1,00,000",
			"doc.grand_total >= 5000000": "Only Rs 50,00,000 or more",
			"doc.base_net_total < 2500.5": "Only under Rs 2,500.50",
			"doc.owner != frappe.session.user": "not the maker",
			"doc.grand_total > 100000 and doc.owner != frappe.session.user": "Only over Rs 1,00,000 \u00b7 not the maker",
			"frappe.db.get_value('X', doc.name, 'y') == 1": "Only when a set rule matches",
			"doc.grand_total > 100000 and doc.foo == 1": "Only when a set rule matches",
		}
		for condition, words in cases.items():
			self.assertEqual(flows.condition_words(condition), words, condition)

	def _flow(self):
		def t(state, action, next_state, allowed, self_approval=1, condition=""):
			return flows._transition(state, action, next_state, allowed, condition, self_approval)

		return {
			"source": "workflow",
			"submittable": True,
			"states": [
				{"state": "Draft", "doc_status": 0},
				{"state": "Pending", "doc_status": 0},
				{"state": "Approved", "doc_status": 1},
			],
			"transitions": [
				t("Draft", "Send for approval", "Pending", "Sales User"),
				t("Pending", "Approve", "Approved", "Sales Manager", self_approval=0),
				t("Pending", "Reject", "Draft", "Sales User"),
				t("Approved", "Cancel", "Draft", "Sales User"),
			],
		}

	def test_you_is_a_role_I_hold_and_not_my_own_approval_when_self_approval_is_off(self):
		out = flows.classify_steps(self._flow(), {"Sales User", "Sales Manager"})
		self.assertTrue(out["Draft|Send for approval|Pending"]["mine"])
		# the agent makes the document as me, so I cannot approve it when self approval is off
		approve = out["Pending|Approve|Approved"]
		self.assertFalse(approve["mine"])
		self.assertEqual((approve["role"], approve["words"]), ("Sales Manager", "not the maker"))
		self.assertTrue(out["Pending|Reject|Draft"]["revise"])
		self.assertTrue(out["Approved|Cancel|Draft"]["hidden"])
		self.assertFalse(
			flows.classify_steps(self._flow(), {"Accounts User"})["Draft|Send for approval|Pending"]["mine"]
		)

	def test_docstatus_flow_is_mine_by_submit_permission(self):
		flow = flows._docstatus_flow(True)
		self.assertTrue(flows.classify_steps(flow, [], can_submit=True)["Draft|Submit|Submitted"]["mine"])
		self.assertFalse(flows.classify_steps(flow, [], can_submit=False)["Draft|Submit|Submitted"]["mine"])
		self.assertTrue(
			flows.classify_steps(flow, [], can_submit=True)["Submitted|Cancel|Cancelled"]["hidden"]
		)
