"""Migrate pending (jarvis.schema_state): new code on an old schema is detected once,
schema-dependent background work stays quiet, and one record per code version goes to
the control plane.

Several tests commit (the reporter commits its own writes, and dropping a column is
DDL), so each one puts the stamp, the pending state and the buffer rows back."""

import json
from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis import api_errors, catalog_store, error_push, hooks, schema_state
from jarvis.chat import suggest_replies as sr
from jarvis.error_push import _state_get, _state_set

OTHER = "0123456789abcdef"
MSG = "Jarvis Chat Message"


@contextmanager
def migrating():
	"""Inside ``bench migrate``, where ``after_migrate`` runs."""
	before = frappe.flags.in_migrate
	frappe.flags.in_migrate = True
	try:
		yield
	finally:
		frappe.flags.in_migrate = before


def stamp() -> bool:
	with migrating():
		return schema_state.stamp()


def after_migrate() -> None:
	with migrating():
		schema_state.after_migrate()


def _pending_rows() -> list:
	return frappe.get_all(
		api_errors.DT,
		filters={"error_code": schema_state.ERROR_CODE},
		fields=["surface", "route", "error_class", "message", "stack", "count"],
	)


class SchemaStateCase(FrappeTestCase):
	def setUp(self):
		self._saved = {key: _state_get(key) for key in (schema_state.STAMP_KEY, schema_state.PENDING_KEY)}
		schema_state._code_fingerprint = None
		schema_state.reset_memo()

	def tearDown(self):
		frappe.db.rollback()
		for key, value in self._saved.items():
			_state_set(key, value)
		frappe.db.delete(api_errors.DT, {"error_code": schema_state.ERROR_CODE})
		frappe.db.commit()
		schema_state._code_fingerprint = None
		schema_state.reset_memo()

	def stamp_other(self, history=()):
		"""The site was last migrated for some other code: this code is ahead of it."""
		value = {"fingerprint": OTHER, "at": "2026-11-15 19:02:00", "history": [OTHER, *history]}
		_state_set(schema_state.STAMP_KEY, json.dumps(value))
		schema_state.reset_memo()

	def clear_stamp(self):
		_state_set(schema_state.STAMP_KEY, "")
		schema_state.reset_memo()


class TestCheck(SchemaStateCase):
	def test_fingerprint_is_stable_and_short(self):
		self.assertEqual(schema_state.compute_fingerprint(), schema_state.code_fingerprint())
		self.assertEqual(len(schema_state.code_fingerprint()), 16)
		self.assertGreater(len(schema_state._doctype_files()), 50)

	def test_a_migrated_site_is_not_pending(self):
		self.assertTrue(stamp())
		self.assertFalse(schema_state.migrate_pending())
		self.assertEqual(schema_state.read_stamp()["history"][0], schema_state.code_fingerprint())

	def test_code_ahead_of_the_stamp_is_pending(self):
		self.stamp_other()
		self.assertTrue(schema_state.migrate_pending())

	def test_old_code_after_a_newer_migrate_is_not_pending(self):
		"""Mid-deploy, a worker still on the old code sees the new stamp: its own
		fingerprint is in the history, and its schema is already there."""
		self.stamp_other(history=[schema_state.code_fingerprint()])
		self.assertFalse(schema_state.migrate_pending())

	def test_stamp_keeps_a_bounded_history(self):
		self.stamp_other(history=[f"{i:016x}" for i in range(40)])
		self.assertTrue(stamp())
		history = schema_state.read_stamp()["history"]
		self.assertEqual(len(history), schema_state.HISTORY_MAX)
		self.assertEqual(history[:2], [schema_state.code_fingerprint(), OTHER])

	def test_unstamped_site_falls_back_to_doctype_hashes(self):
		self.clear_stamp()
		self.assertEqual(schema_state._unsynced_doctypes(), [])
		self.assertFalse(schema_state.migrate_pending())

		frappe.db.set_value("DocType", "Jarvis Connector", "migration_hash", "stale", update_modified=False)
		schema_state.reset_memo()
		self.assertTrue(schema_state.migrate_pending())
		self.assertEqual(schema_state._unsynced_doctypes(), ["Jarvis Connector"])

		# A row synced before Frappe kept a hash says nothing.
		frappe.db.set_value("DocType", "Jarvis Connector", "migration_hash", None, update_modified=False)
		schema_state.reset_memo()
		self.assertFalse(schema_state.migrate_pending())

	def test_check_is_memoised_per_site(self):
		with patch.object(schema_state, "_evaluate", return_value=True) as evaluate:
			self.assertTrue(schema_state.migrate_pending())
			self.assertTrue(schema_state.migrate_pending())
		self.assertEqual(evaluate.call_count, 1)

	def test_a_failed_check_reads_as_not_pending(self):
		with patch.object(schema_state, "read_stamp", side_effect=RuntimeError("db down")):
			self.assertFalse(schema_state.migrate_pending())

	def test_after_migrate_clears_it(self):
		self.stamp_other()
		_state_set(schema_state.PENDING_KEY, json.dumps({"fingerprint": "x", "since": "2026-11-15"}))
		self.assertTrue(schema_state.migrate_pending())
		after_migrate()
		self.assertFalse(schema_state.migrate_pending())
		self.assertEqual(_state_get(schema_state.PENDING_KEY), "")

	def test_no_stamp_outside_a_migrate_or_an_install(self):
		self.stamp_other()
		self.assertFalse(schema_state.stamp())
		self.assertEqual(schema_state.read_stamp()["fingerprint"], OTHER)
		before = frappe.flags.in_install
		frappe.flags.in_install = "jarvis"
		try:
			schema_state.after_install()
		finally:
			frappe.flags.in_install = before
		self.assertEqual(schema_state.read_stamp()["fingerprint"], schema_state.code_fingerprint())

	def test_no_stamp_while_a_patch_is_skipped_or_missing(self):
		"""``bench migrate --skip-failing`` logs the failed patch as skipped and still
		runs after_migrate: the code stays pending."""
		patches = frappe.get_all(
			"Patch Log", filters={"patch": ("like", "jarvis.patches.%"), "skipped": 0}, pluck="patch", limit=2
		)
		self.assertEqual(len(patches), 2)
		self.assertEqual(schema_state.unapplied_patches(), [])
		self.stamp_other()
		frappe.db.set_value("Patch Log", {"patch": patches[0]}, "skipped", 1, update_modified=False)
		frappe.db.delete("Patch Log", {"patch": patches[1]})
		self.assertEqual(sorted(schema_state.unapplied_patches()), sorted(patches))
		self.assertFalse(stamp())
		after_migrate()
		self.assertEqual(schema_state.read_stamp()["fingerprint"], OTHER)
		self.assertTrue(schema_state.migrate_pending())

	def test_hooks(self):
		self.assertEqual(hooks.after_migrate[0], "jarvis.schema_state.after_migrate")
		self.assertIn("jarvis.schema_state.after_install", hooks.after_install)


class TestCatalogSnapshot(SchemaStateCase):
	"""The flood: ``refresh`` saved to a ``Jarvis Catalog Snapshot`` DocType that did not
	exist yet and logged it twice an hour for days."""

	PAYLOAD = [{"key": "m1"}]

	def drop_snapshot_doctype(self):
		frappe.db.delete("DocType", {"name": catalog_store.SNAPSHOT_DT})
		frappe.clear_cache(doctype=catalog_store.SNAPSHOT_DT)

	def tearDown(self):
		super().tearDown()
		frappe.clear_cache(doctype=catalog_store.SNAPSHOT_DT)

	def refresh(self):
		with (
			patch.object(catalog_store.CatalogStore, "_fetch_from_admin", return_value=self.PAYLOAD),
			patch.object(catalog_store.CatalogStore, "_backing_off", return_value=False),
			patch("frappe.log_error") as log_error,
		):
			result = catalog_store.MODELS.refresh()
		return result, log_error

	def test_missing_doctype_logs_when_not_pending(self):
		"""Control: the simulation reproduces the production error."""
		self.assertTrue(stamp())
		self.drop_snapshot_doctype()
		result, log_error = self.refresh()
		self.assertEqual(result, self.PAYLOAD)
		self.assertIn("snapshot failed", log_error.call_args.kwargs["title"])

	def test_missing_doctype_is_pending_and_refresh_stays_quiet(self):
		self.clear_stamp()
		self.drop_snapshot_doctype()
		self.assertTrue(schema_state.migrate_pending())
		self.assertIn(catalog_store.SNAPSHOT_DT, schema_state._unsynced_doctypes())
		result, log_error = self.refresh()
		self.assertEqual(result, self.PAYLOAD)  # still served, from Redis
		log_error.assert_not_called()
		self.assertEqual(catalog_store.MODELS._cached(), self.PAYLOAD)

	def test_stamp_mismatch_skips_the_save(self):
		self.stamp_other()
		with patch.object(catalog_store.CatalogStore, "_save_snapshot") as save:
			_result, log_error = self.refresh()
		save.assert_not_called()
		log_error.assert_not_called()


class TestSuggestionsAndConnectors(SchemaStateCase):
	def test_job_skips_without_the_column(self):
		frappe.db.sql_ddl(f"alter table `tab{MSG}` drop column `suggested_replies`")
		try:
			columns = [r[0] for r in frappe.db.sql(f"show columns from `tab{MSG}`")]
			self.assertNotIn("suggested_replies", columns)
			self.stamp_other()
			with (
				patch.object(sr, "enabled", return_value=True),
				patch.object(sr, "_generate_via_gateway") as generate,
				patch("frappe.log_error") as log_error,
			):
				self.assertEqual(sr.skip_reason("C1", "M1", "u@example.com"), "migrate_pending")
				sr.job("C1", "M1", "u@example.com")
			generate.assert_not_called()
			log_error.assert_not_called()
		finally:
			frappe.db.updatedb(MSG)
			frappe.db.commit()
		self.assertTrue(frappe.db.sql(f"show columns from `tab{MSG}` like 'suggested_replies'"))

	def test_connected_apps_line_is_skipped(self):
		from jarvis.chat import connected_apps, turn_handler

		self.stamp_other()
		with (
			patch.object(connected_apps, "prompt_line", side_effect=AssertionError("not called")),
			patch("frappe.log_error") as log_error,
		):
			self.assertEqual(turn_handler._prepend_connected_apps("hi", {}, "u@example.com"), "hi")
		log_error.assert_not_called()


class TestReport(SchemaStateCase):
	def test_one_record_per_code_version(self):
		self.stamp_other()
		with patch.object(schema_state, "REPORT_AFTER_MIN", 0):
			for _ in range(3):
				schema_state.reset_memo()
				schema_state.report_if_pending()
			rows = _pending_rows()
			self.assertEqual(len(rows), 1)
			row = rows[0]
			self.assertEqual((row.surface, row.error_class, row.count), ("schema", "MigratePending", 1))
			self.assertEqual(row.route, f"schema/{schema_state.code_fingerprint()}")
			self.assertIn("bench migrate has not finished", row.message)
			self.assertIn(OTHER, row.stack)

			# The next deploy, still not migrated: its own record.
			schema_state._code_fingerprint = "feedfacecafebeef"
			schema_state.reset_memo()
			schema_state.report_if_pending()
			schema_state.report_if_pending()
			self.assertEqual(len(_pending_rows()), 2)

			# Migrate completes: nothing more, and the state is forgotten.
			after_migrate()
			schema_state.report_if_pending()
		self.assertEqual(len(_pending_rows()), 2)
		self.assertEqual(_state_get(schema_state.PENDING_KEY), "")

	def test_a_short_window_is_not_reported(self):
		self.stamp_other()
		schema_state.report_if_pending()
		self.assertEqual(_pending_rows(), [])
		state = json.loads(_state_get(schema_state.PENDING_KEY))
		self.assertEqual(state["reported"], 0)

		state["since"] = str(frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-1))
		_state_set(schema_state.PENDING_KEY, json.dumps(state))
		schema_state.report_if_pending()
		self.assertEqual(len(_pending_rows()), 1)

	def test_a_failed_check_leaves_the_state_alone(self):
		"""A check that fails reads as not pending for the guards, but must not wipe
		"since" and "reported" (that restarted the clock and allowed a second record)."""
		self.stamp_other()
		state = {
			"fingerprint": schema_state.code_fingerprint(),
			"since": "2026-11-15 19:02:00",
			"reported": 1,
		}
		_state_set(schema_state.PENDING_KEY, json.dumps(state))
		with patch.object(schema_state, "_evaluate", side_effect=RuntimeError("db blip")):
			self.assertFalse(schema_state.migrate_pending())
			schema_state.report_if_pending()
		self.assertEqual(json.loads(_state_get(schema_state.PENDING_KEY)), state)
		schema_state.reset_memo()
		with patch.object(schema_state, "REPORT_AFTER_MIN", 0):
			schema_state.report_if_pending()
		self.assertEqual(_pending_rows(), [])

	def test_capture_off_keeps_the_state_but_buffers_nothing(self):
		self.stamp_other()
		with (
			patch.object(schema_state, "REPORT_AFTER_MIN", 0),
			patch.object(api_errors, "capture_off", return_value=True),
		):
			schema_state.report_if_pending()
		self.assertEqual(_pending_rows(), [])
		state = json.loads(_state_get(schema_state.PENDING_KEY))
		self.assertEqual((state["fingerprint"], state["reported"]), (schema_state.code_fingerprint(), 0))

	def test_a_migrated_site_reports_nothing(self):
		self.assertTrue(stamp())
		with patch.object(schema_state, "REPORT_AFTER_MIN", 0):
			schema_state.report_if_pending()
		self.assertEqual(_pending_rows(), [])

	def test_the_record_is_an_error_on_the_exception_lane(self):
		self.assertEqual(error_push._lane_of("schema"), {"kind": "exception", "severity": "error"})

	def test_a_tenant_admin_cannot_hear_still_records(self):
		"""Not onboarded, or backing off after an outage: the push stops at its gates,
		but the pending state and the record are kept for when it can send."""
		self.stamp_other()
		for gate in ({"_admin_configured": False}, {"_backing_off": True}):
			with (
				patch.object(
					error_push, "_admin_configured", return_value=gate.get("_admin_configured", True)
				),
				patch.object(error_push, "_backing_off", return_value=gate.get("_backing_off", False)),
				patch.object(schema_state, "REPORT_AFTER_MIN", 0),
				patch.object(error_push, "_do_push") as do_push,
			):
				error_push.push_error_rollup()
			do_push.assert_not_called()
		self.assertEqual(len(_pending_rows()), 1)

	def test_the_push_reports_before_it_collects(self):
		calls = []
		with (
			patch.object(error_push, "_admin_configured", return_value=True),
			patch.object(error_push, "_backing_off", return_value=False),
			patch.object(schema_state, "report_if_pending", side_effect=lambda: calls.append("report")),
			patch.object(error_push, "_do_push", side_effect=lambda: calls.append("push")),
		):
			error_push.push_error_rollup()
		self.assertEqual(calls, ["report", "push"])

	def test_the_buffer_failing_falls_back_to_the_error_log(self):
		self.stamp_other()
		with (
			patch.object(schema_state, "REPORT_AFTER_MIN", 0),
			patch.object(api_errors, "_fold", side_effect=RuntimeError("no buffer")),
			patch("frappe.log_error") as log_error,
		):
			schema_state.report_if_pending()
		self.assertIn("migrate pending", log_error.call_args.kwargs["title"])
		self.assertEqual(json.loads(_state_get(schema_state.PENDING_KEY))["reported"], 1)
