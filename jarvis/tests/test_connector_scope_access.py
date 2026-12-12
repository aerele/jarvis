"""Unit tests for ``jarvis.connectors.scope_access``: which tools a granted
scope covers, and what a sign-in asks for. Plain ``unittest``; the module is frappe-free."""

from __future__ import annotations

import unittest

from jarvis.connectors import catalog, scope_access

_G = "https://www.googleapis.com/auth/"


_PRESETS = ("Gmail", "Google Calendar", "Google Drive", "Google Sheets", "Google Docs")


class TestSignInAsksForEverything(unittest.TestCase):
	def test_catalog_scopes_cover_every_mapped_tool(self):
		# The sign-in asks for the catalog scopes. If one tool were left out, nobody
		# could ever allow it on the consent page.
		for preset in _PRESETS:
			asked = catalog.by_name(preset).scopes
			for action in scope_access._TOOL_SCOPES[preset]:
				with self.subTest(preset=preset, action=action):
					self.assertIs(scope_access.covers(preset, action, asked), True)

	def test_leaves_out_actions_when_the_person_allowed_less(self):
		asked = catalog.by_name("Gmail").scopes
		self.assertTrue(scope_access.leaves_out_actions("Gmail", asked, f"{_G}gmail.readonly"))
		self.assertFalse(scope_access.leaves_out_actions("Gmail", asked, asked))
		# Unknown grant or a preset without a map: nothing to offer.
		self.assertFalse(scope_access.leaves_out_actions("Gmail", asked, ""))
		self.assertFalse(scope_access.leaves_out_actions("GitHub", "repo", "read:org"))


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
