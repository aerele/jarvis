# PLAN-QUESTION: B17 gives no job-path declaration format. Check literal paths and the R1a METHODS map.
"""R1b-AC47 static guards for Payment Calendar v2."""

import ast
import re
from importlib import import_module
from importlib.util import resolve_name
from inspect import signature, unwrap
from pathlib import Path
from unittest import TestCase

from frappe.utils.typing_validations import validate_argument_types

from jarvis import hooks
from jarvis.payment_calendar.v2 import constants
from jarvis.payment_calendar.v2.errors import InvalidRequest
from jarvis.tests.share_endpoint_manifest import ENDPOINTS
from jarvis.tests.test_pcal_v2_guard import scheduler_paths

TESTS_DIR = Path(__file__).resolve().parent
APP_DIR = TESTS_DIR.parent
PCAL_DIR = APP_DIR / "payment_calendar"
V2_DIR = PCAL_DIR / "v2"
API_FILE = PCAL_DIR / "api_v2.py"
API_MODULE = "jarvis.payment_calendar.api_v2"
FROZEN_METHODS = frozenset(
	{
		"export_list",
		"get_calendar",
		"get_context",
		"get_export_status",
		"get_list",
		"get_overview",
		"get_preferences",
		"list_companies",
		"set_preferences",
	}
)
ENQUEUE_MODULES = (
	"payment_calendar/open_index/jobs.py",
	"payment_calendar/v2/jobs.py",
	"payment_calendar/duck/jobs.py",
)
SCHEDULE_GUARDED = ("jarvis.payment_calendar.v2", "jarvis.payment_calendar.duck")
V1_SCHEDULE = frozenset({"jarvis.payment_calendar.cache.tick", "jarvis.payment_calendar.shadow.dispatch"})
SWITCH_SCHEDULE = (
	"jarvis.payment_calendar.v2.schedule.pcal_tick",
	"jarvis.payment_calendar.v2.schedule.pcal_duck_turns",
	"jarvis.payment_calendar.v2.schedule.pcal_export_janitor",
	"jarvis.payment_calendar.v2.schedule.pcal_warm",
	"jarvis.payment_calendar.v2.schedule.pcal_duck_janitor",
	"jarvis.payment_calendar.v2.schedule.pcal_daily",
	"jarvis.payment_calendar.v2.schedule.pcal_parity_due",
)
SQL_CLOCK = re.compile(r"\b(?:(?:CURDATE|NOW|UTC_TIMESTAMP)\s*\(|CURRENT_DATE\b)", re.IGNORECASE)
SITE_PATH = re.compile(r"\bsites[/]")
JOB_PATH = re.compile(r"jarvis\.payment_calendar(?:\.[a-zA-Z_]\w*){3,}")
ENQUEUE_NAMES = ("frappe.enqueue", "frappe.utils.background_jobs.enqueue")


class R1bGuardCase(TestCase):
	def test_whitelist_only_api_v2_post_safe_no_guest(self):
		methods = set()
		for path in sorted(_versioned_files()):
			tree = _parse(path)
			aliases = _aliases(path, tree)
			allowed = set()
			if path == API_FILE:
				rate_limits = _references(tree, aliases, "frappe.rate_limit")
				rate_limits.update(_import_references(path, tree, "frappe.rate_limit"))
				self.assertEqual(sorted(_location(path, node) for node in rate_limits), [])
				for function, decorator, position in _api_endpoints(tree):
					with self.subTest(method=function.name, line=decorator.lineno):
						self.assertNotIn(function.name, methods)
						methods.add(function.name)
						self.assertIsInstance(decorator, ast.Call)
						allowed.add(decorator.func)
						self.assertEqual(decorator.args, [])
						self.assertEqual([keyword.arg for keyword in decorator.keywords], ["methods"])
						self.assertEqual(ast.unparse(decorator.keywords[0].value), "['POST']")
						decorators = function.decorator_list
						self.assertLess(position + 1, len(decorators), "Add @_safe below the whitelist")
						self.assertEqual(ast.unparse(decorators[position + 1]), "_safe")
			unexpected = _references(tree, aliases, "frappe.whitelist") - allowed
			if path != API_FILE:
				unexpected.update(_import_references(path, tree, "frappe.whitelist"))
			self.assertEqual(sorted(node.lineno for node in unexpected), [], str(path.relative_to(APP_DIR)))
		self.assertEqual(methods, FROZEN_METHODS)

	def test_every_api_v2_method_registered(self):
		methods = {f"{API_MODULE}.{function.name}" for function, _, _ in _api_endpoints(_parse(API_FILE))}
		registry = _parse(APP_DIR / "activity_actions.py")
		classification = next(
			ast.literal_eval(node.value)
			for node in registry.body
			if isinstance(node, ast.Assign)
			and any(_symbol(target) == "CLASSIFICATION" for target in node.targets)
		)
		self.assertEqual(sorted(methods - classification.keys()), [], "Missing CLASSIFICATION entries")
		self.assertEqual(sorted(methods - ENDPOINTS.keys()), [], "Missing ENDPOINTS entries")

	def test_api_v2_uses_future_annotations(self):
		self.assertTrue(
			any(
				isinstance(node, ast.ImportFrom)
				and node.level == 0
				and node.module == "__future__"
				and any(alias.name == "annotations" for alias in node.names)
				for node in _parse(API_FILE).body
			),
			"Use from __future__ import annotations so Frappe leaves request values intact",
		)

	def test_api_v2_parameters_are_annotated(self):
		api = import_module(API_MODULE)
		for function in _parse(API_FILE).body:
			if (
				not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef)
				or function.name not in FROZEN_METHODS
			):
				continue
			with self.subTest(method=function.name):
				self.assertIsNone(function.returns)
				self.assertIsNone(function.type_comment)
				for argument in ast.iter_child_nodes(function.args):
					if isinstance(argument, ast.arg):
						self.assertIsNotNone(argument.annotation, argument.arg)
						self.assertIsNone(argument.type_comment, argument.arg)
				endpoint = getattr(api, function.name)
				for parameter in signature(endpoint, follow_wrapped=True).parameters.values():
					self.assertIsInstance(parameter.annotation, str, parameter.name)

	def test_api_v2_validates_bad_argument_after_frappe(self):
		api = import_module(API_MODULE)
		# Skip the API wrapper that turns InvalidRequest into an error response.
		get_context = validate_argument_types(unwrap(api.get_context))
		with self.assertRaises(InvalidRequest):
			get_context(company=[])

	def test_flags_on_and_not_read_by_value(self):
		self.assertIs(constants.API_ENABLED, True)
		self.assertIs(constants.TRIGGERS_ENABLED, True)
		for path in sorted(_versioned_files()):
			for alias, symbol in _imports(path, _parse(path)):
				self.assertFalse(_matches(symbol, ("constants.API_ENABLED",)), _location(path, alias))

	def test_gate_reads_no_test_flag(self):
		if API_FILE.is_file():
			self.assertNotIn("in_test", API_FILE.read_text(encoding="utf-8"))

	def test_no_writer_import_in_v2(self):
		writer = "jarvis.payment_calendar.open_index.writer"
		for path in _v2_files():
			for alias, symbol in _imports(path, _parse(path)):
				self.assertFalse(symbol == writer or symbol.startswith(writer + "."), _location(path, alias))
		self._assert_no_calls(_v2_files(), "writer.apply")

	def test_no_rebuild_reason_function_call_in_v2(self):
		paths = set(_v2_files()) - {V2_DIR / "schedule.py"}
		self._assert_no_calls(paths, "state.rebuild_reason")

	def test_scheduler_matches_api_flag(self):
		guarded = {
			path
			for path in scheduler_paths(hooks.scheduler_events)
			if any(path == prefix or path.startswith(prefix + ".") for prefix in SCHEDULE_GUARDED)
		}
		if constants.API_ENABLED:
			self.assertEqual(guarded, set(SWITCH_SCHEDULE))
		else:
			self.assertEqual(sorted(guarded), [])

	def test_hooks_schedule_cron_keys_exact(self):
		expected = {
			"*/5 * * * *": ("pcal_tick", "pcal_duck_turns"),
			"*/10 * * * *": ("pcal_export_janitor", "pcal_warm"),
			"7 * * * *": ("pcal_duck_janitor",),
			"17 1 * * *": ("pcal_daily", "pcal_parity_due"),
		}
		events = hooks.scheduler_events
		groups = {key: paths for key, paths in events.items() if key != "cron"} | events["cron"]
		self.assertCountEqual(
			[
				(key, path)
				for key, paths in groups.items()
				for path in scheduler_paths(paths)
				if path.startswith("jarvis.payment_calendar.") and path not in V1_SCHEDULE
			],
			[
				(key, f"jarvis.payment_calendar.v2.schedule.{name}")
				for key, names in expected.items()
				for name in names
			],
		)

	def test_switch_schedule_paths_resolve(self):
		from inspect import signature

		import frappe

		for path in SWITCH_SCHEDULE:
			with self.subTest(path=path):
				method = frappe.get_attr(path)
				self.assertTrue(callable(method))
				signature(method).bind()

	def test_enqueue_only_in_enqueue_modules(self):
		allowed = {APP_DIR / path for path in ENQUEUE_MODULES}
		for path in sorted(_versioned_files() - allowed):
			tree = _parse(path)
			uses = _references(tree, _aliases(path, tree), *ENQUEUE_NAMES)
			uses.update(_import_references(path, tree, *ENQUEUE_NAMES))
			self.assertEqual(sorted(_location(path, node) for node in uses), [])

	def test_duckdb_import_only_inside_files_or_gate_functions(self):
		duck_dir = PCAL_DIR / "duck"
		allowed = {duck_dir / "files.py", duck_dir / "gate.py"}
		for path in sorted(PCAL_DIR.rglob("*.py")):
			tree = _parse(path)
			parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
			for alias, symbol in _imports(path, tree):
				if symbol.split(".")[0] != "duckdb":
					continue
				with self.subTest(location=_location(path, alias)):
					self.assertIn(path, allowed)
					node = parents.get(alias)
					while node is not None and not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
						node = parents.get(node)
					self.assertIsNotNone(node)

	def test_no_keys_helpers(self):
		self._assert_no_names(_v2_files(), "get_keys", "delete_keys")

	def test_no_get_encryption_key(self):
		self._assert_no_calls(_v2_files(), "get_encryption_key")

	def test_no_flt_in_money_paths(self):
		paths = (V2_DIR / f"{name}.py" for name in ("money", "payload", "due_book", "month_book"))
		self._assert_no_calls(paths, "flt")

	def test_no_fetchall_or_sql_clock(self):
		self._assert_no_names((V2_DIR / "export_job.py",), "fetchall")
		for path in _v2_files():
			for node in _strings(_parse(path)):
				self.assertIsNone(SQL_CLOCK.search(node.value), _location(path, node))

	def test_commit_allow_list(self):
		paths = set(V2_DIR.rglob("*.py")) - {V2_DIR / "export_job.py"}
		self._assert_no_calls(paths, "frappe.db.commit")

	def test_no_hardcoded_site_path(self):
		for path in sorted(TESTS_DIR.glob("test_pcal_v2_*.py")):
			for node in _strings(_parse(path)):
				self.assertIsNone(SITE_PATH.search(node.value), _location(path, node))

	def test_v2_job_methods_resolve(self):
		for relative in ENQUEUE_MODULES:
			path = APP_DIR / relative
			if path.parent == PCAL_DIR / "open_index" or not path.is_file():
				continue  # R1a has its own job-path test. R1b jobs land after the stack.
			module = import_module(".".join(path.relative_to(APP_DIR.parent).with_suffix("").parts))
			paths = set(getattr(module, "METHODS", {}).values())
			tree = _parse(path)
			paths.update(node.value for node in _strings(tree) if JOB_PATH.fullmatch(node.value))
			paths.update(
				value
				for value in vars(module).values()
				if isinstance(value, str) and JOB_PATH.fullmatch(value)
			)
			paths.update(_literal_enqueue_paths(path, tree))
			self.assertTrue(paths, f"No job paths found in {relative}")
			for target in sorted(paths):
				with self.subTest(method=target):
					module_name, _, method = target.rpartition(".")
					self.assertTrue(module_name and method, target)
					self.assertTrue(callable(getattr(import_module(module_name), method, None)), target)

	def _assert_no_calls(self, paths, *names):
		bad = []
		for path in sorted(paths):
			tree = _parse(path)
			aliases = _aliases(path, tree)
			for node in ast.walk(tree):
				if isinstance(node, ast.Call) and _matches(_symbol(node.func, aliases), names):
					bad.append(_location(path, node))
		self.assertEqual(bad, [], f"Forbidden calls to {', '.join(names)}")

	def _assert_no_names(self, paths, *names):
		bad = []
		for path in sorted(paths):
			tree = _parse(path)
			uses = _references(tree, _aliases(path, tree), *names) | _import_references(path, tree, *names)
			bad.extend(_location(path, node) for node in uses)
		self.assertEqual(sorted(bad), [], f"Forbidden references to {', '.join(names)}")


def _v2_files():
	files = set(V2_DIR.rglob("*.py"))
	if API_FILE.is_file():
		files.add(API_FILE)
	return sorted(files)


def _versioned_files():
	files = set(_v2_files())
	for relative in ENQUEUE_MODULES:
		files.update((APP_DIR / relative).parent.rglob("*.py"))
	return files


def _parse(path):
	# Stack tasks can run before the API or any particular v2 module lands.
	source = path.read_text(encoding="utf-8") if path.is_file() else ""
	return ast.parse(source, filename=str(path), type_comments=True)


def _imports(path, tree):
	package = ".".join(path.relative_to(APP_DIR.parent).parts[:-1])
	for node in ast.walk(tree):
		if isinstance(node, ast.Import):
			for alias in node.names:
				yield alias, alias.name
		elif isinstance(node, ast.ImportFrom):
			module = resolve_name("." * node.level + (node.module or ""), package)
			for alias in node.names:
				yield alias, f"{module}.{alias.name}"


def _aliases(path, tree):
	return {
		alias.asname or alias.name: symbol
		for alias, symbol in _imports(path, tree)
		if "." not in alias.name or alias.asname
	}


def _symbol(node, aliases=None):
	if isinstance(node, ast.Name):
		return aliases.get(node.id, node.id) if aliases else node.id
	if isinstance(node, ast.Attribute):
		return f"{_symbol(node.value, aliases)}.{node.attr}"
	return ""


def _matches(symbol, names):
	return any(symbol == name or symbol.endswith("." + name) for name in names)


def _references(tree, aliases, *names):
	return {node for node in ast.walk(tree) if _matches(_symbol(node, aliases), names)}


def _import_references(path, tree, *names):
	return {node for node, symbol in _imports(path, tree) if _matches(symbol, names)}


def _api_endpoints(tree):
	aliases = _aliases(API_FILE, tree)
	for function in tree.body:
		if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
			for position, decorator in enumerate(function.decorator_list):
				target = decorator.func if isinstance(decorator, ast.Call) else decorator
				if _symbol(target, aliases) == "frappe.whitelist":
					yield function, decorator, position


def _strings(tree):
	return (node for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str))


def _literal_enqueue_paths(path, tree):
	aliases = _aliases(path, tree)
	for node in ast.walk(tree):
		if isinstance(node, ast.Call) and _symbol(node.func, aliases) in ENQUEUE_NAMES:
			method = (
				node.args[0]
				if node.args
				else next((kw.value for kw in node.keywords if kw.arg == "method"), None)
			)
			if isinstance(method, ast.Constant) and isinstance(method.value, str):
				yield method.value


def _location(path, node):
	return f"{path.relative_to(APP_DIR)}:{node.lineno}"
