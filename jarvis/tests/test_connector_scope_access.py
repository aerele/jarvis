"""Unit tests for ``jarvis.connectors.scope_access``: access levels and which
tools a granted scope covers. Plain ``unittest``; the module is frappe-free."""

from __future__ import annotations

import unittest

from jarvis.connectors import catalog, scope_access

_G = "https://www.googleapis.com/auth/"


class TestLevels(unittest.TestCase):
	def test_default_level_is_the_catalog_scope(self):
		# A row seeded before levels existed must read as its preset's default level.
		for preset in ("Gmail", "Google Calendar", "Google Drive", "Google Sheets", "Google Docs"):
			with self.subTest(preset=preset):
				default = scope_access.levels(preset)[0]
				self.assertEqual(
					scope_access.normalize(default.scopes),
					scope_access.normalize(catalog.by_name(preset).scopes),
				)
				self.assertEqual(scope_access.level_key(preset, catalog.by_name(preset).scopes), default.key)

	def test_level_key_ignores_order_and_unknown_sets(self):
		self.assertEqual(
			scope_access.level_key("Gmail", f"{_G}gmail.compose {_G}gmail.readonly"), "read_write"
		)
		self.assertEqual(scope_access.level_key("Gmail", f"{_G}gmail.send"), "")
		self.assertEqual(scope_access.levels("GitHub"), ())


class TestCovers(unittest.TestCase):
	def test_granted_scopes_decide_each_tool(self):
		cases = [
			# (preset, action, granted, expected)
			("Gmail", "search_threads", f"{_G}gmail.readonly", True),
			("Gmail", "send_message", f"{_G}gmail.readonly", False),
			("Gmail", "send_message", f"{_G}gmail.readonly {_G}gmail.compose", True),
			("Gmail", "forward", f"{_G}gmail.readonly {_G}gmail.compose", False),
			("Gmail", "forward", f"{_G}gmail.modify", True),
			("Gmail", "search_threads", "https://mail.google.com/", True),
			("Gmail", "create_filter", f"{_G}gmail.modify", False),
			("Google Calendar", "create_event", f"{_G}calendar.events.readonly", False),
			("Google Drive", "list_shared_drives", f"{_G}drive.file", False),
			("Google Docs", "update_doc", f"{_G}documents", True),
		]
		for preset, action, granted, expected in cases:
			with self.subTest(action=action, granted=granted):
				self.assertIs(scope_access.covers(preset, action, granted), expected)

	def test_unknown_is_never_a_refusal(self):
		# No map, an unmapped tool, or no recorded grant: unknown, so nothing is hidden.
		self.assertIsNone(scope_access.covers("GitHub", "create_issue", "repo"))
		self.assertIsNone(scope_access.covers("Gmail", "trash_message", f"{_G}gmail.readonly"))
		self.assertIsNone(scope_access.covers("Gmail", "send_message", ""))
		self.assertIsNone(scope_access.covers("Gmail", "send_message", None))


if __name__ == "__main__":
	unittest.main()
