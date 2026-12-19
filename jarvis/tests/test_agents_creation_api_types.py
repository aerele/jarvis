"""Creation API argument types: Frappe checks a whitelisted function's type hints on every call,
so an argument the code reads as a list (through ``_list``) must allow ``list`` in its hint, or
the SPA's JSON array is refused with a 417 (the Final check routine toggle broke this way)."""

from __future__ import annotations

import ast
import inspect

from frappe.tests.utils import FrappeTestCase

from jarvis.agents.creation import api


class TestCreationApiListArgs(FrappeTestCase):
	def test_every_argument_read_as_a_list_accepts_a_list(self):
		tree = ast.parse(inspect.getsource(api))
		wrong = []
		for fn in tree.body:
			if not isinstance(fn, ast.FunctionDef):
				continue
			listed = {
				node.args[0].id
				for node in ast.walk(fn)
				if isinstance(node, ast.Call)
				and getattr(node.func, "id", None) == "_list"
				and node.args
				and isinstance(node.args[0], ast.Name)
			}
			for arg in fn.args.args:
				if arg.arg in listed and arg.annotation is not None:
					hint = ast.unparse(arg.annotation)
					if "list" not in hint:
						wrong.append(f"{fn.name}({arg.arg}: {hint})")
		self.assertEqual(wrong, [])
