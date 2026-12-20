"""Stop-key checks with mocked config, queue, cache and database."""

import ast
from contextlib import nullcontext
from datetime import datetime
from importlib import import_module
from itertools import product
from json import JSONDecodeError
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
from frappe.exceptions import IncorrectSitePath
from frappe.tests.utils import FrappeTestCase
from frappe.utils import CallbackManager

from jarvis.payment_calendar.duck import build as duck_build
from jarvis.payment_calendar.duck import jobs as duck_jobs
from jarvis.payment_calendar.duck import refresh
from jarvis.payment_calendar.open_index import delta, rebuild, rebuild_flip, reconcile, state
from jarvis.payment_calendar.open_index import jobs as index_jobs
from jarvis.payment_calendar.v2 import calendar, constants, jobs, overview, switches, triggers, warm

_COMPANY = "_JPC2_Switch_Test"
_VERSION = 42
_PACKAGE = Path(delta.__file__).resolve().parents[1]
_STOP_KEY = "pcal_v2_jobs_disabled"
_DELETES = {"purge_rows", "purge_sitewide", "janitor"}
_TARGETS = {
	"delta": (delta, "run_delta", {"requeued": True}, False),
	"rebuild": (rebuild, "run_rebuild_slice", {"build_version": _VERSION}, True),
	"reconcile": (reconcile, "run_reconcile", {"full": True}, False),
	"build_slice": (duck_build, "run_build_slice", {"build_id": "id"}, True),
	"parity": (
		duck_jobs,
		"run_parity",
		{"target": "candidate", "build_id": "id", "name": "pair", "nonce": "n"},
		True,
	),
	"publish": (duck_build, "publish", {"build_id": "id", "checked_nonce": "n"}, True),
	"turn": (refresh, "run_turn", {"turn_id": "turn"}, False),
	"restore": (duck_jobs, "restore", {"seen_nonce": "n", "reader_host": "host"}, False),
	"identity_rebuild": (duck_jobs, "identity_rebuild", {"identity_fp": "fp"}, False),
}


class TestPcalV2Switches(TestCase):
	def setUp(self):
		self.conf = {}
		self.enterContext(patch.object(frappe, "get_site_config", side_effect=lambda: dict(self.conf)))
		self.enterContext(patch.object(constants, "TRIGGERS_ENABLED", True))
		self.enterContext(
			patch.dict(frappe.flags, in_test=True, pcal_v2_jobs_in_test=False, pcal_v2_triggers_in_test=False)
		)
		self.enqueue = self.enterContext(patch.object(frappe, "enqueue"))
		self.cache = self.enterContext(patch.object(frappe, "cache"))
		self.cache.make_key.side_effect = lambda key: f"test-db|{key}".encode()

	def test_jobs_and_triggers_allowed_truth_table(self):
		for flag, stopped, in_test, jobs_opt_in, triggers_opt_in in product((False, True), repeat=5):
			with (
				self.subTest(
					flag=flag, stopped=stopped, in_test=in_test, jobs=jobs_opt_in, triggers=triggers_opt_in
				),
				patch.object(constants, "TRIGGERS_ENABLED", flag),
				patch.dict(
					frappe.flags,
					in_test=in_test,
					pcal_v2_jobs_in_test=jobs_opt_in,
					pcal_v2_triggers_in_test=triggers_opt_in,
				),
			):
				self.conf[_STOP_KEY] = int(stopped)
				reason = "ok"
				if not flag:
					reason = "flag"
				elif stopped:
					reason = "key"
				elif in_test and not jobs_opt_in:
					reason = "in_test"
				allowed = reason == "ok"
				self.assertEqual(switches.gate_state(), (allowed, reason))
				self.assertIs(switches.jobs_allowed(), allowed)
				self.assertIs(switches.triggers_allowed(), allowed and (not in_test or triggers_opt_in))

	def test_stop_key_read_fresh(self):
		with patch.dict(frappe.flags, pcal_v2_jobs_in_test=True, pcal_v2_triggers_in_test=True):
			self.assertTrue(switches.triggers_allowed())
			self.conf[_STOP_KEY] = 1
			self.assertFalse(switches.triggers_allowed())
			del self.conf[_STOP_KEY]
			self.assertTrue(switches.triggers_allowed())

	def test_unreadable_or_damaged_site_config_stops_jobs(self):
		with patch.dict(frappe.flags, pcal_v2_jobs_in_test=True, pcal_v2_triggers_in_test=True):
			for error in (PermissionError(), JSONDecodeError("invalid", "{", 1)):
				with self.subTest(error=type(error).__name__):
					frappe.get_site_config.side_effect = error
					self.assertFalse(switches.jobs_allowed())
					self.assertFalse(switches.triggers_allowed())
					self.assertEqual(switches.gate_state(), (False, "key"))
			frappe.get_site_config.side_effect = lambda: dict(self.conf)
			self.assertTrue(switches.jobs_allowed())

	def test_v15_config_read_does_not_ignore_damaged_site_file(self):
		with (
			patch.object(frappe, "__version__", "15.0.0"),
			patch.object(frappe.local, "site_path", "test_jarvis"),
			patch.object(frappe, "get_file_json", side_effect=JSONDecodeError("invalid", "{", 1)),
			patch.dict(frappe.flags, pcal_v2_jobs_in_test=True),
		):
			self.assertFalse(switches.jobs_allowed())

	def test_maintenance_mode_stops_jobs(self):
		with patch.dict(frappe.flags, pcal_v2_jobs_in_test=True):
			for value in (1, True, "1", "0"):
				with self.subTest(value=value):
					self.conf[constants.MAINTENANCE_KEY] = value
					self.assertTrue(switches.maintenance_on())
					self.assertEqual(switches.gate_state(), (False, "maintenance"))
			for value in (0, None, ""):
				with self.subTest(value=value):
					self.conf[constants.MAINTENANCE_KEY] = value
					self.assertFalse(switches.maintenance_on())
					self.assertEqual(switches.gate_state(), (True, "ok"))
			del self.conf[constants.MAINTENANCE_KEY]
			self.assertFalse(switches.maintenance_on())
			self.assertEqual(switches.gate_state(), (True, "ok"))

	def test_stop_key_wins_over_maintenance(self):
		with patch.dict(frappe.flags, pcal_v2_jobs_in_test=True):
			self.conf[_STOP_KEY] = 1
			self.conf[constants.MAINTENANCE_KEY] = 1
			self.assertEqual(switches.gate_state(), (False, "key"))

	def test_gate_state_reads_the_site_config_once(self):
		with patch.dict(frappe.flags, pcal_v2_jobs_in_test=True):
			for conf in ({}, {constants.MAINTENANCE_KEY: 1}, {_STOP_KEY: 1}):
				with self.subTest(conf=conf):
					self.conf = conf
					frappe.get_site_config.reset_mock()
					switches.gate_state()
					self.assertEqual(frappe.get_site_config.call_count, 1)

	def test_open_selector_mode_values(self):
		key = constants.OPEN_SELECTOR_KEY
		for value in ("off", "shadow", "on"):
			with self.subTest(value=value):
				self.conf = {key: value}
				self.assertEqual(switches.open_selector_mode(), value)  # raw: no cap, no gate (C3-SWP-2)
		self.conf = {}
		self.assertEqual(constants.OPEN_SELECTOR_DEFAULT, "on")  # open-only by default
		self.assertEqual(switches.open_selector_mode(), "on")
		for value in ("x", "", "ON", 1, 0, True, None, ["on"]):
			with self.subTest(value=value):
				self.conf = {key: value}
				self.assertIsNone(switches.open_selector_mode())
		self.conf = {}
		for error in (
			PermissionError(),
			JSONDecodeError("invalid", "{", 1),
			TypeError(),
			IncorrectSitePath(),
		):
			with self.subTest(error=type(error).__name__):
				frappe.get_site_config.side_effect = error
				self.assertIsNone(switches.open_selector_mode())

	def test_open_selector_mode_read_fresh(self):
		key = constants.OPEN_SELECTOR_KEY
		self.conf = {key: "off"}
		self.assertEqual(switches.open_selector_mode(), "off")
		self.conf = {key: "on"}
		self.assertEqual(switches.open_selector_mode(), "on")
		self.conf = {}
		self.assertEqual(switches.open_selector_mode(), "on")
		frappe.get_site_config.reset_mock()
		switches.open_selector_mode()
		switches.open_selector_mode()
		self.assertEqual(frappe.get_site_config.call_count, 2)  # one config read per call, none remembered

	def test_maintenance_read_error_is_off(self):
		for error in (
			PermissionError(),
			JSONDecodeError("invalid", "{", 1),
			TypeError(),
			IncorrectSitePath(),
		):
			with self.subTest(error=type(error).__name__):
				frappe.get_site_config.side_effect = error
				self.assertFalse(switches.maintenance_on())
		frappe.get_site_config.side_effect = lambda: dict(self.conf)
		self.assertFalse(switches.maintenance_on())

	def test_stop_for_maintenance_marks_chain(self):
		cache = {}

		def execute(command, key, *args):
			if command == "SET":
				cache[key] = args[0]
			elif command == "GET":
				return cache.get(key)

		self.cache.execute_command.side_effect = execute
		with patch.dict(frappe.flags, pcal_v2_jobs_in_test=True):
			self.assertFalse(switches.stop_for_maintenance(_COMPANY, "index"))
			self.assertFalse(switches.chain_stopped(_COMPANY, "index"))
			self.conf[constants.MAINTENANCE_KEY] = 1
			self.assertTrue(switches.stop_for_maintenance(_COMPANY, "index"))
			self.assertTrue(switches.chain_stopped(_COMPANY, "index"))

	def test_chain_stopped_key_validates_kind_and_build_id(self):
		self.assertIsNone(switches._chain_stopped_key(_COMPANY, "duck", None))
		self.assertIsNone(switches._chain_stopped_key(_COMPANY, "duck", ""))
		with self.assertRaises(ValueError):
			switches._chain_stopped_key(_COMPANY, "duck", "bad:build/id")
		with self.assertRaises(ValueError):
			switches._chain_stopped_key(_COMPANY, "bad:kind", None)
		switches.mark_chain_stopped(_COMPANY, "duck", None)
		self.cache.execute_command.assert_not_called()

	def test_every_method_wrapper_stops_without_enqueue(self):
		for reason in ("flag", "key", "in_test"):
			flag = reason != "flag"
			self.conf[_STOP_KEY] = int(reason == "key")
			for kind, path in _job_methods().items():
				module, body, kwargs, marker = _TARGETS[kind]
				with (
					self.subTest(reason=reason, kind=kind),
					patch.object(constants, "TRIGGERS_ENABLED", flag),
					patch.dict(frappe.flags, pcal_v2_jobs_in_test=reason != "in_test"),
					patch.object(module, body) as run,
				):
					self.cache.reset_mock()
					self.assertEqual(_resolve(path)(company=_COMPANY, **kwargs), "stopped")
					run.assert_not_called()
					self.enqueue.assert_not_called()
					if marker:
						marker_kind, build_id = (
							("duck", kwargs["build_id"]) if "build_id" in kwargs else ("index", None)
						)
						self.cache.execute_command.assert_called_once_with(
							"SET",
							switches._chain_stopped_key(_COMPANY, marker_kind, build_id),
							"1",
							"EX",
							7 * 24 * 60 * 60,
						)
					else:
						self.cache.execute_command.assert_not_called()

	def test_stop_key_during_flip_replay_finishes_or_resumes(self):
		row = SimpleNamespace(building_version=_VERSION, rebuild_checkpoint=None)
		replay = rebuild_flip._Replay(_COMPANY, _VERSION)
		lock = Mock()

		def stop_between_steps():
			self.conf[_STOP_KEY] = 1

		with (
			patch.dict(frappe.flags, pcal_v2_jobs_in_test=True),
			patch.object(frappe, "db", Mock(), create=True),
			patch.object(state, "get", return_value=row),
			patch.object(state, "begin_write", return_value=row),
			patch.object(replay, "_touch_heartbeat"),
			patch.object(replay, "_recompute_windows", side_effect=stop_between_steps),
			patch.object(replay, "_verdict", return_value=rebuild_flip.FLIPPED),
			patch.object(rebuild_flip, "writer_lock", return_value=nullcontext(lock)),
			patch.object(rebuild_flip, "_Flip") as flip,
			patch.object(delta, "_with_own_lock", return_value=delta.DeltaOutcome(delta.DONE)),
			patch.object(delta, "_held_run", return_value=delta.DeltaOutcome(delta.DONE)) as catch_up,
			patch.object(delta.metrics, "flush_alerts"),
		):
			self.assertEqual(replay.run(), rebuild_flip.FLIPPED)
		catch_up.assert_called_once_with(_COMPANY, _VERSION, lock)
		flip.return_value.run.assert_called_once_with()

	def test_resume_after_stop_not_counted(self):
		row = state.IndexState(company=_COMPANY, building_version=_VERSION, rebuild_checkpoint={"resumes": 1})
		marker = switches._chain_stopped_key(_COMPANY, "index", None)
		cache = {}

		def execute(command, key, *args):
			if command == "SET":
				cache[key] = args[0].encode()
			elif command == "GET":
				return cache.get(key)
			elif command in ("DEL", "GETDEL"):
				return cache.pop(key, None)

		self.cache.execute_command.side_effect = execute
		self.cache.get.side_effect = cache.get
		self.cache.delete.side_effect = lambda key: cache.pop(key, None)
		self.conf[_STOP_KEY] = 1
		with patch.dict(frappe.flags, pcal_v2_jobs_in_test=True):
			self.assertEqual(
				_resolve(index_jobs.METHODS["rebuild"])(_COMPANY, build_version=_VERSION), "stopped"
			)
			self.assertIn(marker, cache)
			del self.conf[_STOP_KEY]
			with (
				patch.object(frappe, "db", Mock(), create=True),
				patch.object(frappe, "logger"),
				patch.object(index_jobs, "chain_job_status", return_value=None),
				patch.object(rebuild, "now_datetime", return_value=datetime(2026, 12, 6)),
				patch.object(rebuild, "writer_lock", return_value=nullcontext(Mock(spec=["assert_held"]))),
				patch.object(state, "begin_write", return_value=row),
				patch.object(state, "save") as save,
				patch.object(index_jobs, "enqueue_rebuild_slice", return_value=True) as enqueue,
			):
				self.assertTrue(rebuild.resume_if_dead(_COMPANY, row))
			enqueue.assert_called_once_with(_COMPANY, _VERSION, slice_seq=0)
			self.assertEqual(save.call_args.args[2]["rebuild_checkpoint"]["resumes"], 1)
			self.assertNotIn(marker, cache)

	def test_stop_markers_are_scoped_to_chain_and_duck_build(self):
		markers = set()

		def execute(command, key, *_):
			if command == "SET":
				markers.add(key)
			elif command == "DEL" and key in markers:
				markers.remove(key)
				return 1
			return 0

		self.cache.execute_command.side_effect = execute
		self.conf[_STOP_KEY] = 1
		self.assertEqual(_resolve(index_jobs.METHODS["rebuild"])(_COMPANY, build_version=_VERSION), "stopped")
		self.assertEqual(_resolve(duck_jobs.METHODS["build_slice"])(_COMPANY, build_id="first"), "stopped")
		self.assertEqual(
			markers,
			{
				switches._chain_stopped_key(_COMPANY, "index", None),
				switches._chain_stopped_key(_COMPANY, "duck", "first"),
			},
		)
		self.assertFalse(switches.consume_chain_stopped(_COMPANY, "duck", "second"))
		self.assertTrue(switches.consume_chain_stopped(_COMPANY, "index"))
		self.assertTrue(switches.consume_chain_stopped(_COMPANY, "duck", "first"))
		self.assertFalse(markers)

	def test_trigger_sites_do_not_enqueue_in_tests(self):
		gate = SimpleNamespace(company=_COMPANY, allowed_sides=())
		snap = SimpleNamespace(state=None)
		callbacks = CallbackManager()
		slice_ = delta._Slice(
			SimpleNamespace(company=_COMPANY, target=None, lock=Mock(spec=["assert_held"]), deferred=set())
		)
		slice_.months = {"2026-12"}
		slice_.ple = slice_.invoice = {"done": True}
		slice_.pos = Mock()
		slice_.row = SimpleNamespace(invoice_wm=None, cache_token="token", building_version=0)
		with (
			patch.dict(frappe.flags, pcal_v2_jobs_in_test=True),
			patch.object(state, "create", return_value=True) as create,
			patch.object(triggers.redis_slots, "claim", return_value=True),
			patch.object(warm, "_viewed_months_key", wraps=warm._viewed_months_key) as month_key,
			patch.object(overview, "routed_read", return_value=({}, gate, snap)),
			patch.object(calendar, "routed_read", return_value=(({}, {}), gate, snap)),
			patch.object(calendar.book_sources, "month_range"),
			patch.object(calendar, "_store_live"),
			patch.object(frappe, "db", Mock(after_commit=callbacks), create=True),
			patch.object(slice_, "_marks", return_value={}),
			patch.object(slice_, "_seen", return_value=set()),
			patch.object(slice_, "_recompute_sides", return_value=set()),
			patch.object(delta.book_month, "bump"),
			patch.object(duck_jobs.gate, "stopped", return_value=False),
			patch.object(index_jobs, "_check_backlog"),
		):
			triggers.page_open(gate, snap)
			warm.note_month(_COMPANY, "due", "2026-12")
			slice_._finish()
			callbacks.run()
			jobs.enqueue_warm()
			with switches.triggers_on_in_test():
				slice_.ple = slice_.invoice = {"done": True}
				slice_._finish()
				self.conf[_STOP_KEY] = 1
				callbacks.run()
				del self.conf[_STOP_KEY]
			with (
				patch.object(triggers, "page_open") as page_open,
				patch.object(warm, "note_month") as note_month,
			):
				overview.build_overview(gate, refresh=True)
				calendar.build_calendar(gate, "due", "2026-12")
				page_open.assert_not_called()
				note_month.assert_not_called()
		self.enqueue.assert_not_called()
		create.assert_not_called()
		month_key.assert_not_called()

	def test_methods_values_are_gated_wrappers(self):
		self.assertEqual(set(_job_methods()), set(_TARGETS))
		self.assertTrue(all(".purge." in index_jobs.METHODS[kind] for kind in _DELETES))
		with patch.dict(frappe.flags, pcal_v2_jobs_in_test=True):
			for kind, path in _job_methods().items():
				module, body, kwargs, _marker = _TARGETS[kind]
				with self.subTest(kind=kind), patch.object(module, body) as run:
					self.assertRegex(
						path, r"^jarvis\.payment_calendar\.(open_index|duck)\.job_entries\.job_\w+$"
					)
					self.assertIs(_resolve(path)(company=_COMPANY, **kwargs), run.return_value)
					run.assert_called_once_with(_COMPANY, **kwargs)

	def test_no_product_module_calls_a_wrapper(self):
		# Access by dotted string belongs to the queue. An import permits an in-process call.
		for path, node in _product_nodes():
			if isinstance(node, ast.ImportFrom):
				self.assertNotIn("job_entries", (node.module or "").split("."), path)
			if isinstance(node, (ast.Import, ast.ImportFrom)):
				for alias in node.names:
					self.assertNotIn("job_entries", alias.name.split("."), path)
			if isinstance(node, ast.Call):
				for arg in node.args:
					if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
						self.assertNotIn(".job_entries.", arg.value, path)

	def test_triggers_flag_read_only_in_switches(self):
		for path, node in _product_nodes():
			if path.name == "switches.py":
				continue
			if isinstance(node, ast.Attribute):
				self.assertNotEqual(node.attr, "TRIGGERS_ENABLED", path)
			if isinstance(node, ast.ImportFrom):
				self.assertNotIn("TRIGGERS_ENABLED", {name.name for name in node.names}, path)
			if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr":
				self.assertFalse(
					any(
						isinstance(arg, ast.Constant) and arg.value == "TRIGGERS_ENABLED" for arg in node.args
					),
					path,
				)


class TestMaintenanceCheck(TestCase):
	def test_checks_again_after_the_interval_elapses(self):
		maintenance = switches.MaintenanceCheck(interval=1.0)
		ticks = iter([100.0, 100.5, 101.5])
		with (
			patch.object(switches, "monotonic", side_effect=lambda: next(ticks)),
			patch.object(switches, "maintenance_on", return_value=True) as check,
		):
			self.assertTrue(maintenance.due_and_on())
			self.assertFalse(maintenance.due_and_on())
			self.assertTrue(maintenance.due_and_on())
		self.assertEqual(check.call_count, 2)


class TestChainStoppedMarkerSurvivesClearCache(FrappeTestCase):
	"""Real Redis: Design 8 - the marker lives under `CHAIN_STOPPED_PREFIX`, a `persistent_cache_keys`
	prefix, so it is not deleted by `frappe.clear_cache()` (the migrate/watchdog clear)."""

	def tearDown(self):
		switches.consume_chain_stopped(_COMPANY, "index")
		super().tearDown()

	def test_marker_survives_clear_cache(self):
		switches.mark_chain_stopped(_COMPANY, "index")
		self.assertTrue(switches.chain_stopped(_COMPANY, "index"))
		frappe.clear_cache()
		self.assertTrue(switches.chain_stopped(_COMPANY, "index"))


def _job_methods():
	return {
		kind: path for kind, path in (index_jobs.METHODS | duck_jobs.METHODS).items() if kind not in _DELETES
	}


def _resolve(path):
	module, name = path.rsplit(".", 1)
	return getattr(import_module(module), name)


def _product_nodes():
	for path in _PACKAGE.rglob("*.py"):
		for node in ast.walk(ast.parse(path.read_text())):
			yield path.relative_to(_PACKAGE), node
