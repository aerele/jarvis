"""Bench admission uses Redis and does not need MariaDB."""

import ast
from hashlib import sha256
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe

from jarvis.payment_calendar.open_index import bench_slots, constants
from jarvis.payment_calendar.open_index.constants import REBUILD_SLICE_S
from jarvis.payment_calendar.v2 import bench_slots as legacy_bench_slots


class TestBenchSlotLayering(TestCase):
	def test_legacy_module_reexports_only_the_public_slot_api(self):
		names = {"Slot", "SlotLost", "available", "claim", "release", "renew"}
		self.assertEqual(set(legacy_bench_slots.__all__), names)
		self.assertEqual({name for name in vars(legacy_bench_slots) if not name.startswith("__")}, names)
		for name in names:
			with self.subTest(name=name):
				self.assertIs(getattr(legacy_bench_slots, name), getattr(bench_slots, name))

	def test_open_index_and_duck_do_not_import_build_slot_dependencies_from_v2(self):
		calendar_dir = Path(__file__).resolve().parents[1] / "payment_calendar"
		forbidden = {
			"jarvis.payment_calendar.v2": {"bench_slots"},
			"jarvis.payment_calendar.v2.constants": {
				"BACKLOG_AFTER",
				"RESUME_RETRY_AFTER",
				"BENCH_BUILD_SLOTS",
				"BENCH_SLOT_TTL_S",
			},
		}
		for layer in ("open_index", "duck"):
			for path in sorted((calendar_dir / layer).glob("*.py")):
				with self.subTest(path=path.relative_to(calendar_dir)):
					source = path.read_text(encoding="utf-8")
					self.assertNotIn("v2.bench_slots", source)
					for node in ast.walk(ast.parse(source)):
						if isinstance(node, ast.ImportFrom) and node.module in forbidden:
							self.assertFalse(
								forbidden[node.module].intersection(alias.name for alias in node.names),
								f"Import from {node.module} on line {node.lineno}",
							)


class TestBenchSlots(TestCase):
	def setUp(self):
		prefix = f"jarvis:pcal2:test:bench_build:{uuid4().hex}:"
		self.keys = [f"{prefix}{index}" for index in range(3)]
		self.enterContext(patch.object(bench_slots, "_SLOT_PREFIX", prefix))
		self.addCleanup(frappe.cache.execute_command, "DEL", *self.keys)

	def test_bench_slot_caps_builds_across_sites(self):
		self.assertEqual(constants.BENCH_BUILD_SLOTS, 2)
		with (
			patch.object(frappe.local, "site", "first.test"),
			patch.object(frappe.local, "conf", {"db_name": "first_db"}),
		):
			self.assertTrue(bench_slots.claim("company-a", "index"))
		with (
			patch.object(frappe.local, "site", "second.test"),
			patch.object(frappe.local, "conf", {"db_name": "second_db"}),
		):
			self.assertTrue(bench_slots.claim("company-b", "duck"))
			self.assertFalse(bench_slots.claim("company-c", "index"))
		self.assertEqual(frappe.cache.execute_command("EXISTS", *self.keys), 2)

	def test_slot_token_has_no_name(self):
		with patch.object(frappe.local, "site", "first.test"):
			self.assertTrue(bench_slots.claim("company-a", "index"))
		value = frappe.cache.execute_command("GET", self.keys[0])
		self.assertEqual(value, sha256(b"first.test\0company-a\0index").hexdigest().encode())

	def test_slot_freed_on_finish_and_on_ttl(self):
		self.enterContext(patch.object(constants, "BENCH_BUILD_SLOTS", 1))
		self.assertTrue(bench_slots.claim("company-a", "index"))
		self.assertFalse(bench_slots.available())
		bench_slots.release("company-a", "index")
		self.assertTrue(bench_slots.claim("company-b", "duck"))
		self.assertGreater(frappe.cache.execute_command("TTL", self.keys[0]), 0)
		self.assertEqual(constants.BENCH_SLOT_TTL_S, 3 * REBUILD_SLICE_S)
		frappe.cache.execute_command("EXPIREAT", self.keys[0], 1)
		self.assertTrue(bench_slots.claim("company-c", "index"))
		self.assertFalse(bench_slots.renew("company-b", "duck"))
		bench_slots.release("company-b", "duck")
		self.assertTrue(bench_slots.renew("company-c", "index"))
