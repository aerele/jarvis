"""w71: the person names a NEW agent on the builder card. The model's name is a suggestion; the
card carries ``name_suggested`` and ``rename_agent_card`` changes ONLY the name of the sealed call.
"""

from __future__ import annotations

from unittest.mock import patch

import frappe

from jarvis.agents import api_agents
from jarvis.chat.pending_actions import _park, _seal, _store
from jarvis.tests import test_agents_builder as tb
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as


class TestRenameAgentCard(tb.CardCase):
	def park_row(self, spec=None, user=OWNER):
		"""A real waiting Jarvis Pending Action for a save_agent create, from the gate's own card."""
		spec = spec or {"agent_name": "Monday Quote Chaser", "tools": ["get_list"]}
		card, sealed, _token = self.parked("save_agent", spec, user)
		with _as(user):
			name = _park.park(
				kind="chat",
				owner_user=user,
				exec_user=user,
				tool="save_agent",
				args=sealed,
				card=card,
				preview={"described": True, "summary": "Create agent Monday Quote Chaser", "card": card},
				summary="Create agent Monday Quote Chaser",
			)
		self.addCleanup(lambda: frappe.db.delete("Jarvis Pending Action", {"name": name}))
		return name, card, sealed

	def rename(self, token, name, user=OWNER):
		with _as(user):
			return api_agents.rename_agent_card(token, name)

	def test_a_new_agent_card_marks_the_name_as_a_suggestion(self):
		card, _sealed, _token = self.parked("save_agent", {"agent_name": "Made Up", "tools": ["get_list"]})
		self.assertTrue(card["name_suggested"])

	def test_a_name_only_change_is_resealed_and_runs_with_the_new_name(self):
		token, _card, sealed = self.park_row()
		out = self.rename(token, "  Quote   Nudger ")["data"]
		self.assertEqual(out["name"], "Quote Nudger")
		self.assertEqual(out["card"]["name"], "Quote Nudger")
		row = _store.get_row(token)
		args = _seal.unseal_call(row)["args"]  # the seal still verifies over the new card
		self.assertEqual(args["agent_name"], "Quote Nudger")
		self.assertEqual(
			{k: v for k, v in args.items() if k != "agent_name"},
			{k: v for k, v in sealed.items() if k != "agent_name"},
		)
		self.assertIn("Quote Nudger", row.summary)
		self.assertEqual(row.status, "Pending")

	def test_a_bad_name_leaves_the_row_as_it_was(self):
		token, _card, sealed = self.park_row()
		before = _store.get_row(token).sealed_call
		for bad in ("", "   ", "<img src=x onerror=alert(1)>", "x" * 400, None, 7):
			with self.assertRaises(frappe.ValidationError, msg=repr(bad)):
				self.rename(token, bad)
		self.assertEqual(_store.get_row(token).sealed_call, before)
		self.assertEqual(_seal.unseal_call(_store.get_row(token))["args"], sealed)

	def test_a_name_that_clashes_with_another_agent_is_refused(self):
		self.parked("save_agent", {"agent_name": "Taken", "tools": ["get_list"]})
		with _as(OWNER):
			frappe.get_doc(
				{
					"doctype": DOCTYPE,
					"agent_name": "Taken",
					"enabled": 1,
					"tools_json": "[]",
					"instructions": "Help with quotes.",
				}
			).insert(ignore_permissions=True)
		token, _card, _sealed = self.park_row()
		before = _store.get_row(token).sealed_call
		with self.assertRaises(frappe.ValidationError):
			self.rename(token, "Taken")
		self.assertEqual(_store.get_row(token).sealed_call, before)

	def test_a_name_with_other_case_or_spacing_clashes(self):
		with _as(OWNER):
			frappe.get_doc(
				{
					"doctype": DOCTYPE,
					"agent_name": "Taken Name",
					"enabled": 1,
					"tools_json": "[]",
					"instructions": "Help with quotes.",
				}
			).insert(ignore_permissions=True)
		token, _card, _sealed = self.park_row()
		before = _store.get_row(token).sealed_call
		with self.assertRaises(frappe.ValidationError):
			self.rename(token, "  taken   NAME ")
		self.assertEqual(_store.get_row(token).sealed_call, before)

	def test_the_stored_preview_card_shows_the_new_name_after_a_reload(self):
		import json

		token, _card, _sealed = self.park_row()
		self.rename(token, "Quote Nudger")
		row = frappe.db.get_value("Jarvis Pending Action", token, ["card", "preview"], as_dict=True)
		self.assertEqual(json.loads(row.card)["name"], "Quote Nudger")
		self.assertEqual(json.loads(row.preview)["card"]["name"], "Quote Nudger")
		_seal.unseal_call(_store.get_row(token))  # the seal covers that preview

	def test_a_card_that_cannot_be_built_is_a_plain_refusal(self):
		token, _card, _sealed = self.park_row()
		with patch("jarvis.chat.confirm_card.build_card", return_value=None):
			with self.assertRaises(frappe.ValidationError):
				self.rename(token, "Fine Name")

	def test_another_person_cannot_rename_the_card(self):
		token, _card, _sealed = self.park_row()
		before = _store.get_row(token).sealed_call
		with self.assertRaises(frappe.PermissionError):
			self.rename(token, "Hijacked", user=OTHER)
		self.assertEqual(_store.get_row(token).sealed_call, before)

	def test_only_a_waiting_save_agent_create_card_can_be_renamed(self):
		token, _card, _sealed = self.park_row()
		frappe.db.set_value("Jarvis Pending Action", token, "status", "Cancelled", update_modified=False)
		with self.assertRaises(frappe.PermissionError):
			self.rename(token, "Late")
		with self.assertRaises(frappe.PermissionError):
			self.rename("does-not-exist", "Nope")

	def test_any_other_key_changed_is_refused(self):
		"""The rebuilt call must equal the sealed one except for the name."""
		token, _card, sealed = self.park_row()
		from jarvis.agents import builder

		original = builder.precheck

		def widened(tool, args):
			return {**original(tool, args), "instructions": "Do something else."}

		with patch("jarvis.agents.builder.precheck", widened), _as(OWNER):
			with self.assertRaises(frappe.ValidationError):
				api_agents.rename_agent_card(token, "Fine Name")
		self.assertEqual(_seal.unseal_call(_store.get_row(token))["args"], sealed)
