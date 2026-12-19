"""Check that the remaining Payment Calendar paths and queued jobs resolve."""

import ast
import re
from collections import ChainMap, defaultdict
from collections.abc import Mapping
from importlib import import_module
from importlib.util import resolve_name
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import frappe
import frappe.utils.background_jobs as background_jobs

from jarvis.payment_calendar import batch_permission, compatibility, eligibility
from jarvis.payment_calendar.open_index import jobs

APP = Path(__file__).resolve().parents[1]
CALENDAR = APP / "payment_calendar"
FRONTEND = APP.parent / "frontend" / "src"
DOTTED_PATH = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+")
FRONTEND_PATH = re.compile(r"(?<![\w.])jarvis(?:\.[A-Za-z_]\w*)+")
FRONTEND_CALENDAR_PREFIX = re.compile(r"""\bconst\s+PREFIX\s*=\s*["'](jarvis\.payment_calendar\.\w+\.)["']""")
FRONTEND_REQUEST = re.compile(r"""\brequest\(\s*["']([a-z_]\w*)["']""")

# Exact list of strings that describe a path or label without naming a Python target.
NON_IMPORT_PATHS = {
	# Calendar log labels and negative hook assertions.
	"jarvis.payment_calendar.compute_failed",
	"jarvis.payment_calendar.delta",
	"jarvis.payment_calendar.get_calendar",
	"jarvis.payment_calendar.get_preferences",
	"jarvis.payment_calendar.precision_excess",
	"jarvis.payment_calendar.rq_cleanup_failed",
	"jarvis.payment_calendar.schedule_janitors",
	"jarvis.payment_calendar.schedule_orphans",
	"jarvis.payment_calendar.schedule_reconcile",
	"jarvis.payment_calendar.schedule_retention",
	"jarvis.payment_calendar.schedule_summaries",
	"jarvis.payment_calendar.schedule_tick",
	"jarvis.payment_calendar.schedule_visit",
	"jarvis.payment_calendar.v2.export_job.CalendarExportFile",
	"jarvis.payment_calendar.v2.export_job.prevent_download_caching",
}

STUBS = {
	"jarvis.payment_calendar.jobs.run_snapshot": {"actor": "worker", "snapshot_id": "queued"},
	"jarvis.payment_calendar.jobs.run_account_balances": {"actor": "worker", "balances_id": "queued"},
	"jarvis.payment_calendar.cache_refresh.run": {
		"digest": "queued",
		"side": "Payable",
		"night": True,
		"opened": False,
	},
	"jarvis.payment_calendar.shadow.run_unit": {"n": 1, "night": "2026-12-10", "retry": True},
	"jarvis.payment_calendar.cache_store.run_purge": {"digest": "queued"},
	"jarvis.payment_calendar.lifecycle.run_sitewide_purge": {"digest": "queued"},
}
STUB_FILES = ("jobs.py", "cache_refresh.py", "shadow.py", "cache_store.py")
RETIREMENT_PATCH = "jarvis.patches.v2_37_retire_payment_calendar_v1"


class TestPaymentCalendarImports(TestCase):
	def test_calendar_modules_import(self):
		for file in sorted(CALENDAR.rglob("*.py")):
			module = ".".join(file.relative_to(APP.parent).with_suffix("").parts).removesuffix(".__init__")
			with self.subTest(module=module):
				self.assertIsNotNone(import_module(module))

	def test_dotted_paths_resolve(self):
		for path, sources in sorted(_dotted_paths().items()):
			if path in NON_IMPORT_PATHS:
				continue
			with self.subTest(path=path, sources=", ".join(sorted(sources))):
				_resolve_path(path)

	def test_dotted_path_exceptions_are_still_needed(self):
		paths = _dotted_paths()
		for path in sorted(NON_IMPORT_PATHS):
			with self.subTest(path=path):
				self.assertIn(path, paths)
				with self.assertRaises((ModuleNotFoundError, AttributeError)):
					_resolve_path(path)

	def test_patch_targets_in_kept_tests_resolve(self):
		targets = defaultdict(set)
		tests = set((APP / "tests").rglob("*.py")) | set(APP.rglob("test_*.py"))
		for file in sorted(tests):
			module = ".".join(file.relative_to(APP.parent).with_suffix("").parts)
			for path, line in _patch_targets(_parse(file), module.rpartition(".")[0]):
				targets[path].add(f"{file.relative_to(APP.parent)}:{line}")
		self.assertTrue(targets)
		for path, sources in sorted(targets.items()):
			with self.subTest(path=path, sources=", ".join(sorted(sources))):
				_assert_patch_target_exists(path)

	def test_patch_scan_finds_aliased_imports_and_nested_targets(self):
		tree = ast.parse("""
from importlib import import_module
from unittest import mock
from unittest.mock import patch as replace
from jarvis.payment_calendar import lifecycle as hooks

def test_hooks():
    restricted = import_module("jarvis.payment_calendar.v2.restricted")
    with mock.patch.object(hooks.store, "purge_actor"):
        pass
    with replace.object(target=restricted, attribute="purge_user"):
        pass
    with replace("jarvis.payment_calendar.lifecycle.on_user_trash"):
        pass
""")
		paths = [path for path, _ in _patch_targets(tree, "jarvis.tests")]
		self.assertEqual(
			paths,
			[
				"jarvis.payment_calendar.lifecycle.store.purge_actor",
				"jarvis.payment_calendar.v2.restricted.purge_user",
				"jarvis.payment_calendar.lifecycle.on_user_trash",
			],
		)
		with self.assertRaises(AttributeError):
			_assert_patch_target_exists(paths[0])

	def test_dynamic_targets_exist(self):
		for module, names in (
			(
				compatibility,
				(
					"CONTROLLER_ALLOWLIST",
					"LAZY_CLASS_ROWS",
					"permission_pin_drift",
					"permission_identity_failures",
					"reader_pin_drift",
					"source_profile",
					"has_native_field_masks",
				),
			),
			(eligibility, ("AUDITED_HOOKS", "AUDITED_SOURCE_NAMES")),
		):
			for name in names:
				with self.subTest(module=module.__name__, name=name):
					self.assertTrue(hasattr(module, name))

		for file in ("batch_permission_plan.py", "batch_permission_eval.py"):
			for node in ast.walk(_parse(CALENDAR / file)):
				if (
					isinstance(node, ast.Attribute)
					and isinstance(node.value, ast.Call)
					and isinstance(node.value.func, ast.Name)
					and node.value.func.id == "_entry"
				):
					with self.subTest(file=file, name=node.attr):
						self.assertTrue(hasattr(batch_permission, node.attr))

	def test_queued_jobs_make_no_writes_or_enqueues(self):
		for path, kwargs in STUBS.items():
			with self.subTest(path=path):
				stub = frappe.get_attr(path)
				with (
					patch.object(frappe, "db") as db,
					patch.object(frappe, "cache") as cache,
					patch.object(frappe, "enqueue") as enqueue,
					patch.object(background_jobs, "enqueue") as enqueue_job,
				):
					self.assertIsNone(stub())
					self.assertIsNone(stub(**kwargs))
					self.assertIsNone(stub("queued", **kwargs))
					self.assertEqual(db.mock_calls, [])
					self.assertEqual(cache.mock_calls, [])
					enqueue.assert_not_called()
					enqueue_job.assert_not_called()

	def test_queued_job_files_contain_no_imports(self):
		for file in STUB_FILES:
			with self.subTest(file=file):
				path = CALENDAR / file
				self.assertTrue(
					path.read_text(encoding="utf-8").startswith(
						"# R3 stub: remove in FU-2 (see R3 plan §11).\n"
					)
				)
				self.assertFalse(
					any(isinstance(node, (ast.Import, ast.ImportFrom)) for node in ast.walk(_parse(path)))
				)


def _dotted_paths():
	if not FRONTEND.is_dir():
		raise AssertionError(f"Missing frontend source directory: {FRONTEND}")
	paths = defaultdict(set)
	sources = {
		"Python": _python_dotted_paths(),
		"patches.txt": _patch_list_paths(),
		"Frappe hooks": ((path, "Frappe hooks") for path in _hook_paths(frappe.get_hooks(app_name="jarvis"))),
		"open_index.jobs.METHODS": ((path, "open_index.jobs.METHODS") for path in jobs.METHODS.values()),
		"frontend": _frontend_dotted_paths(),
	}
	for name, entries in sources.items():
		found = False
		for path, location in entries:
			if _is_calendar_path(path):
				paths[path].add(location)
				found = True
		if not found:
			raise AssertionError(f"No Payment Calendar paths found in {name}")
	return paths


def _python_dotted_paths():
	for file in APP.rglob("*.py"):
		if file == Path(__file__).resolve():
			continue
		for node in ast.walk(_parse(file)):
			value = _literal_string(node)
			if value and DOTTED_PATH.fullmatch(value):
				yield value, f"{file.relative_to(APP.parent)}:{node.lineno}"


def _patch_list_paths():
	for number, line in enumerate((APP / "patches.txt").read_text(encoding="utf-8").splitlines(), start=1):
		# Patch comments can distinguish repeated runs of the same dotted path.
		path = line.partition("#")[0].strip()
		if DOTTED_PATH.fullmatch(path):
			yield path, f"jarvis/patches.txt:{number}"


def _frontend_dotted_paths():
	for file in FRONTEND.rglob("*"):
		if file.suffix not in {".js", ".mjs", ".cjs", ".ts", ".vue", ".jsx", ".tsx"}:
			continue
		source = file.read_text(encoding="utf-8")
		location = str(file.relative_to(APP.parent))
		for match in FRONTEND_PATH.finditer(source):
			yield match.group(), location
		# The Calendar client joins its module prefix and the request method at runtime.
		prefix = FRONTEND_CALENDAR_PREFIX.search(source)
		if prefix:
			for method in FRONTEND_REQUEST.findall(source):
				yield prefix[1] + method, location


def _is_calendar_path(path):
	return path == RETIREMENT_PATCH or path.startswith("jarvis.payment_calendar.")


_SCOPES = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
_PATCH = ("unittest.mock.patch", "mock.patch")
_PATCH_OBJECT = tuple(path + ".object" for path in _PATCH)


def _patch_targets(scope, package, inherited=None):
	bindings = inherited.new_child() if inherited is not None else ChainMap()
	nodes = list(_scope_nodes(scope))
	for node in nodes:
		if isinstance(node, ast.Import):
			for imported in node.names:
				name = imported.asname or imported.name.split(".")[0]
				bindings[name] = imported.name if imported.asname else name
		elif isinstance(node, ast.ImportFrom):
			module = resolve_name("." * node.level + (node.module or ""), package)
			for imported in node.names:
				bindings[imported.asname or imported.name] = f"{module}.{imported.name}"

	for node in nodes:
		if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
			module = _reference(node.value, bindings)
			if module:
				for target in node.targets:
					if isinstance(target, ast.Name):
						bindings[target.id] = module

	for node in nodes:
		if isinstance(node, _SCOPES):
			yield from _patch_targets(node, package, bindings)
		elif isinstance(node, ast.Call):
			patcher = _reference(node.func, bindings)
			if patcher not in (*_PATCH, *_PATCH_OBJECT):
				continue
			kwargs = {keyword.arg: keyword.value for keyword in node.keywords}
			create = kwargs.get("create")
			if isinstance(create, ast.Constant) and create.value is True:
				continue  # The test explicitly creates this attribute.
			target = node.args[0] if node.args else kwargs.get("target")
			if patcher in _PATCH:
				path = _literal_string(target)
			else:
				attribute = node.args[1] if len(node.args) > 1 else kwargs.get("attribute")
				name = _literal_string(attribute)
				base = _reference(target, bindings)
				path = f"{base}.{name}" if base and name else None
			if path and path.startswith("jarvis."):
				yield path, node.lineno


def _scope_nodes(scope):
	for child in ast.iter_child_nodes(scope):
		yield child
		if not isinstance(child, _SCOPES):
			yield from _scope_nodes(child)


def _reference(node, bindings):
	if isinstance(node, ast.Name):
		return bindings.get(node.id)
	if isinstance(node, ast.Attribute):
		parent = _reference(node.value, bindings)
		if parent:
			return f"{parent}.{node.attr}"
	if (
		isinstance(node, ast.Call)
		and node.args
		and _reference(node.func, bindings) == "importlib.import_module"
	):
		return _literal_string(node.args[0])
	return None


def _literal_string(node):
	return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _parse(file):
	return ast.parse(file.read_text(encoding="utf-8"), filename=str(file))


def _assert_patch_target_exists(path):
	parent, _, attribute = path.rpartition(".")
	getattr(_resolve_path(parent), attribute)


def _hook_paths(value):
	if isinstance(value, Mapping):
		for item in value.values():
			yield from _hook_paths(item)
	elif isinstance(value, (list, tuple, set)):
		for item in value:
			yield from _hook_paths(item)
	elif isinstance(value, str) and DOTTED_PATH.fullmatch(value):
		yield value


def _resolve_path(path):
	"""Resolve modules, module attributes and nested attributes such as mocked class methods."""
	parts = path.split(".")
	for split in range(len(parts), 0, -1):
		prefix = ".".join(parts[:split])
		try:
			value = import_module(prefix)
		except ModuleNotFoundError as exc:
			if exc.name is None or (prefix != exc.name and not prefix.startswith(exc.name + ".")):
				raise
			continue
		for attr in parts[split:]:
			value = getattr(value, attr)
		return value
	raise ModuleNotFoundError(path)
