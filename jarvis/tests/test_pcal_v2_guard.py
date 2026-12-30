"""R1a-AC190: the majors guard and the static checks of the open-item index (plan T19).

Every check here reads source with `ast`, or reads `hooks.py` as data. Nothing needs a site.

Run: bench --site test_jarvis run-tests --module jarvis.tests.test_pcal_v2_guard
"""

import ast
from pathlib import Path
from typing import NamedTuple
from unittest import TestCase
from unittest.mock import patch

from jarvis.tests import pcal_v2_majors

TESTS_DIR = Path(__file__).resolve().parent
APP_DIR = TESTS_DIR.parent
OPEN_INDEX_DIR = APP_DIR / "payment_calendar" / "open_index"
GATE_FILE = APP_DIR / "payment_calendar" / "pcal_gate.py"

# Every way a test file can skip a test. The helper `major_only` is the only allowed way.
SKIP_NAMES = frozenset({"skipTest", "SkipTest", "skip", "skipIf", "skipUnless"})
MAJORS = ("15", "16")
SINGLE_PREFIX = "single:"


class Use(NamedTuple):
	path: str
	func: str
	line: int
	major: str | None
	pair: str | None
	literal: bool


def _is_major_only(node: ast.expr) -> bool:
	if not isinstance(node, ast.Call):
		return False
	target = node.func
	return (isinstance(target, ast.Name) and target.id == "major_only") or (
		isinstance(target, ast.Attribute) and target.attr == "major_only"
	)


def _skip_name(node: ast.AST) -> str | None:
	if isinstance(node, ast.Attribute) and node.attr in SKIP_NAMES:
		return node.attr
	if isinstance(node, ast.Name) and node.id in SKIP_NAMES:
		return node.id
	if isinstance(node, ast.ImportFrom):
		for alias in node.names:
			if alias.name in SKIP_NAMES:
				return alias.name
	return None


def bare_skips(source: str) -> list[tuple[int, str]]:
	"""(line, name) of each skip outside the body of a function decorated with `major_only`."""
	found: list[tuple[int, str]] = []

	def visit(node: ast.AST, exempt: bool) -> None:
		name = _skip_name(node)
		if name and not exempt:
			found.append((node.lineno, name))
		is_func = isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
		body_exempt = exempt or (is_func and any(_is_major_only(d) for d in node.decorator_list))
		for child in ast.iter_child_nodes(node):
			# A decorator is not part of the body: a skip decorator beside `major_only` still counts.
			in_body = is_func and child not in node.decorator_list
			visit(child, body_exempt if in_body else exempt)

	visit(ast.parse(source), False)
	return found


def _literal_str(node: ast.expr | None) -> str | None:
	if isinstance(node, ast.Constant) and isinstance(node.value, str):
		return node.value
	return None


def major_only_uses(source: str, path: str = "<src>") -> list[Use]:
	"""One `Use` per `major_only(...)` decorator in the source."""
	uses: list[Use] = []
	for node in ast.walk(ast.parse(source)):
		if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
			continue
		for dec in node.decorator_list:
			if not _is_major_only(dec):
				continue
			major_node = dec.args[0] if dec.args else None
			pair_node = dec.args[1] if len(dec.args) > 1 else None
			for kw in dec.keywords:
				if kw.arg == "major":
					major_node = kw.value
				elif kw.arg == "pair":
					pair_node = kw.value
			major = _literal_str(major_node)
			pair = _literal_str(pair_node)
			pair_is_none = pair_node is None or (
				isinstance(pair_node, ast.Constant) and pair_node.value is None
			)
			literal = major is not None and (pair is not None or pair_is_none)
			uses.append(Use(path, node.name, dec.lineno, major, pair, literal))
	return uses


def pair_problems(uses: list[Use]) -> list[str]:
	"""Each way a `pair=` fails: a bad major, an empty reason, a missing partner, a partner on the same major."""
	by_name: dict[str, list[Use]] = {}
	for use in uses:
		by_name.setdefault(use.func, []).append(use)
	problems = []
	for use in uses:
		where = f"{use.path}:{use.line} {use.func}"
		if not use.literal:
			problems.append(f"{where}: major_only arguments must be string literals")
			continue
		if use.major not in MAJORS:
			problems.append(f"{where}: major {use.major!r} is not one of {MAJORS}")
		if use.pair is None:
			continue
		if use.pair.startswith(SINGLE_PREFIX):
			if not use.pair[len(SINGLE_PREFIX) :].strip():
				problems.append(f"{where}: 'single:' needs a reason")
			continue
		partners = [p for p in by_name.get(use.pair, []) if p.major in MAJORS and p.major != use.major]
		if not partners:
			problems.append(f"{where}: pair {use.pair!r} is not a test decorated for the other major")
	return problems


def both_major_problems(uses: list[Use]) -> list[str]:
	"""A test pinned to both majors is skipped on every major."""
	majors: dict[tuple[str, str], set] = {}
	for use in uses:
		majors.setdefault((use.path, use.func), set()).add(use.major)
	return [
		f"{path} {func}: decorated for both majors" for (path, func), seen in majors.items() if len(seen) > 1
	]


def whitelisted(source: str) -> list[tuple[int, str]]:
	"""(line, form) of each use of `frappe.whitelist`, aliased or not."""
	found = []
	for node in ast.walk(ast.parse(source)):
		if isinstance(node, ast.Attribute) and node.attr == "whitelist":
			found.append((node.lineno, "attribute"))
		elif isinstance(node, ast.Name) and node.id == "whitelist":
			found.append((node.lineno, "name"))
		elif isinstance(node, ast.ImportFrom) and any(a.name == "whitelist" for a in node.names):
			found.append((node.lineno, "import"))
	return found


def scheduler_paths(scheduler_events) -> list[str]:
	"""Every method path string found anywhere in the `scheduler_events` value."""
	if isinstance(scheduler_events, str):
		return [scheduler_events]
	if isinstance(scheduler_events, dict):
		return [p for value in scheduler_events.values() for p in scheduler_paths(value)]
	if isinstance(scheduler_events, list | tuple | set):
		return [p for value in scheduler_events for p in scheduler_paths(value)]
	return []


def _test_files() -> list[Path]:
	return sorted(TESTS_DIR.glob("test_pcal_v2_*.py"))


def _index_files() -> list[Path]:
	files = sorted(OPEN_INDEX_DIR.glob("*.py"))
	if GATE_FILE.exists():
		files.append(GATE_FILE)
	return files


def _all_uses() -> list[Use]:
	uses: list[Use] = []
	for path in _test_files():
		uses.extend(major_only_uses(path.read_text(), path.name))
	return uses


class MajorsGuardCase(TestCase):
	def test_ledger_guard_runbook_covers_decisions_and_rebuild(self):
		doc = Path(__file__).resolve().parents[2] / "docs/architecture/payment-calendar.md"
		runbook = doc.read_text()
		for value in ("none", "ok", "cached", "error", "ref_owner_only", "ref_masked"):
			self.assertIn(f"| `{value}` |", runbook)
		for field in ("ledger_types", "ledger_withheld", "ledger_guard"):
			self.assertIn(f"`{field}`", runbook)
		self.assertIn("execute jarvis.payment_calendar.open_index.rebuild.start_rebuild", runbook)
		self.assertIn("once per company after deploy", runbook)
		self.assertIn("burst of rebuild slices", runbook)
		self.assertIn("always drops Receivable ledger rows", runbook)

	def test_no_bare_skips(self):
		files = _test_files()
		self.assertIn("test_pcal_v2_guard.py", [p.name for p in files])
		found = [f"{p.name}:{line} {name}" for p in files for line, name in bare_skips(p.read_text())]
		self.assertEqual(found, [], "a test may skip only through @major_only")

	def test_scanner_flags_each_bare_form(self):
		# The scan must see every way to skip, or the guard above proves nothing.
		forms = {
			"self.skipTest('x')": "def test_a(self):\n\tself.skipTest('x')\n",
			"raise SkipTest": "def test_a(self):\n\traise SkipTest('x')\n",
			"raise unittest.SkipTest": "def test_a(self):\n\traise unittest.SkipTest('x')\n",
			"@unittest.skip": "@unittest.skip('x')\ndef test_a(self):\n\tpass\n",
			"@skipIf": "@skipIf(True, 'x')\ndef test_a(self):\n\tpass\n",
			"from unittest import skip": "from unittest import skip\n",
			"skip beside major_only": "@unittest.skip('x')\n@major_only('16')\ndef test_a(self):\n\tpass\n",
		}
		for label, source in forms.items():
			with self.subTest(label):
				self.assertTrue(bare_skips(source), label)

	def test_scanner_allows_skip_inside_major_only(self):
		source = "@major_only('16')\ndef test_a(self):\n\tif x:\n\t\tself.skipTest('x')\n"
		self.assertEqual(bare_skips(source), [])
		# the exemption stops at the function: a sibling method is still checked
		source += "def test_b(self):\n\tself.skipTest('y')\n"
		self.assertEqual([name for _, name in bare_skips(source)], ["skipTest"])

	def test_pairs_exist(self):
		uses = _all_uses()
		self.assertEqual(pair_problems(uses), [])
		self.assertEqual(both_major_problems(uses), [])

	def test_pair_checker_finds_each_problem(self):
		src16 = "@major_only('16', pair='test_b')\ndef test_a(self):\n\tpass\n"
		src15 = "@major_only('15', pair='test_a')\ndef test_b(self):\n\tpass\n"
		self.assertEqual(pair_problems(major_only_uses(src16) + major_only_uses(src15)), [])
		# the named test is missing
		self.assertEqual(len(pair_problems(major_only_uses(src16))), 1)
		# the named test is decorated for the SAME major
		same = "@major_only('16')\ndef test_b(self):\n\tpass\n"
		self.assertEqual(len(pair_problems(major_only_uses(src16) + major_only_uses(same))), 1)
		# 'single:' needs a reason; with one it passes
		self.assertEqual(
			len(pair_problems(major_only_uses("@major_only('16', pair='single:')\ndef t(s): pass"))), 1
		)
		self.assertEqual(
			pair_problems(major_only_uses("@major_only('16', pair='single:why')\ndef t(s): pass")), []
		)
		# an unknown major, and a non-literal argument
		self.assertEqual(len(pair_problems(major_only_uses("@major_only('14')\ndef t(s): pass"))), 1)
		self.assertEqual(len(pair_problems(major_only_uses("@major_only(MAJOR)\ndef t(s): pass"))), 1)
		# a test decorated for both majors
		both = "@major_only('15')\n@major_only('16')\ndef t(s): pass"
		self.assertEqual(len(both_major_problems(major_only_uses(both))), 1)

	def test_no_whitelisted_functions(self):
		files = _index_files()
		self.assertIn("__init__.py", [p.name for p in files])
		found = [f"{p.name}:{line} {form}" for p in files for line, form in whitelisted(p.read_text())]
		self.assertEqual(found, [], "R1a has no caller: no method may be whitelisted")

	def test_whitelist_scanner_flags_each_form(self):
		forms = {
			"@frappe.whitelist()": "@frappe.whitelist()\ndef f():\n\tpass\n",
			"from frappe import whitelist": "from frappe import whitelist\n",
			"@whitelist": "@whitelist(allow_guest=True)\ndef f():\n\tpass\n",
			"alias call": "w = frappe.whitelist\n",
		}
		for label, source in forms.items():
			with self.subTest(label):
				self.assertTrue(whitelisted(source), label)
		self.assertEqual(whitelisted("def f():\n\treturn 1\n"), [])

	def test_no_scheduler_entry(self):
		from jarvis import hooks

		paths = scheduler_paths(hooks.scheduler_events)
		self.assertTrue(paths, "hooks.scheduler_events must still list the existing jobs")
		bad = [p for p in paths if "open_index" in p or "pcal_gate" in p]
		self.assertEqual(bad, [], "Keep open_index and pcal_gate paths out of scheduler_events")

	def test_scheduler_walker_finds_nested_paths(self):
		events = {"cron": {"* * * * *": ["a.b.c"]}, "daily": ["x.y"], "hourly_long": ("z",)}
		self.assertEqual(sorted(scheduler_paths(events)), ["a.b.c", "x.y", "z"])


class MajorOnlyHelperCase(TestCase):
	def _decorate(self, current: str, major: str, **kwargs):
		def target(self):
			return "ran"

		with patch.object(pcal_v2_majors, "current_major", return_value=current):
			return pcal_v2_majors.major_only(major, **kwargs)(target)

	def test_runs_on_its_own_major(self):
		func = self._decorate("16", "16")
		self.assertFalse(getattr(func, "__unittest_skip__", False))
		self.assertEqual(func(None), "ran")

	def test_skips_on_the_other_major(self):
		func = self._decorate("15", "16")
		self.assertTrue(func.__unittest_skip__)
		self.assertIn("16", func.__unittest_skip_why__)

	def test_records_itself_on_both_majors(self):
		before = len(pcal_v2_majors.REGISTRY)
		self._decorate("16", "16", pair="test_x")
		self._decorate("15", "16", pair="single:no native masks")
		added = pcal_v2_majors.REGISTRY[before:]
		self.assertEqual(
			[(e.major, e.pair) for e in added], [("16", "test_x"), ("16", "single:no native masks")]
		)
		self.assertTrue(all(e.func == "target" for e in added))

	def test_rejects_bad_arguments(self):
		for kwargs in ({"major": "14"}, {"major": "16", "pair": ""}, {"major": "16", "pair": "single:"}):
			with self.subTest(kwargs), self.assertRaises(ValueError):
				pcal_v2_majors.major_only(**kwargs)

	def test_current_major_reads_frappe(self):
		with patch("frappe.__version__", "15.43.0"):
			self.assertEqual(pcal_v2_majors.current_major(), "15")
		with patch("frappe.__version__", "16.0.0-dev"):
			self.assertEqual(pcal_v2_majors.current_major(), "16")
