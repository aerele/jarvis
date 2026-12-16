"""Check that the rebuild tests load before the due-book clock is frozen."""

import ast
from pathlib import Path
from unittest import TestCase


class TestClockIsolation(TestCase):
	def test_due_book_imports_rebuild_cleanup_before_freezing_the_clock(self):
		path = Path(__file__).with_name("test_pcal_v2_due_book.py")
		module = ast.parse(path.read_bytes(), filename=str(path))
		self.assertTrue(
			any(
				isinstance(statement, ast.ImportFrom)
				and statement.level == 0
				and statement.module == "jarvis.tests.test_pcal_v2_rebuild"
				and any(alias.name == "_wipe" for alias in statement.names)
				for statement in module.body
			),
			"Import _wipe at module scope so the rebuild tests cannot capture a frozen clock.",
		)
