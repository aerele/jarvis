from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import api
from jarvis.chat.tool_menu import TOOL_MENU, menu_entry
from jarvis.tools.registry import list_tools


class TestChatToolMenu(FrappeTestCase):
	def test_every_registry_tool_has_a_human_label_and_short_help(self):
		# A new tool must not reach the "/" menu without a people-friendly label.
		for name in list_tools():
			with self.subTest(tool=name):
				self.assertIn(name, TOOL_MENU, f"{name} has no entry in jarvis/chat/tool_menu.py")
				label, help_line = TOOL_MENU[name]
				self.assertTrue(label.strip())
				self.assertTrue(help_line.strip())
				self.assertLessEqual(len(help_line.split()), 6, help_line)
				self.assertFalse(label.split()[0].lower().endswith("ing"), label)
				self.assertNotIn("—", label + help_line)

	def test_no_entry_for_a_tool_that_is_gone(self):
		self.assertEqual(set(TOOL_MENU) - set(list_tools()), set())

	def test_unknown_tool_falls_back_to_a_readable_name(self):
		self.assertEqual(
			menu_entry("zz_new_tool"), {"name": "zz_new_tool", "label": "Zz new tool", "help": ""}
		)

	def test_endpoint_returns_registry_order_with_label_and_help(self):
		rows = api.list_tool_menu()
		self.assertEqual([r["name"] for r in rows], list_tools())
		self.assertEqual(rows[0], {"name": "add_comment", "label": "Add a comment", "help": "On any record"})

	def test_endpoint_needs_jarvis_access(self):
		with patch("jarvis.permissions.has_jarvis_access", return_value=False):
			with self.assertRaises(frappe.PermissionError):
				api.list_tool_menu()
