# PLAN-QUESTION: Frappe rejects a continuation with the running rebuild job's ID.
# Give each continuation its own job ID so it can be queued while the previous slice runs.
# Frappe workers disable the RQ scheduler. Apply the janitor retry delay inside the job.

"""Regression tests for the six R1a review findings in K6."""

import json
from contextlib import nullcontext
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

import frappe

from jarvis.payment_calendar.open_index import (
	constants,
	jobs,
	ledger_reads,
	purge,
	rebuild,
	rebuild_flip,
	reconcile,
	state,
)

COMPANY = "_JPC2_K6"
STARTED = datetime(2026, 12, 6, 12)


class TestK6(TestCase):
	def stub(self, obj, name, **options):
		patcher = patch.object(obj, name, **options)
		self.addCleanup(patcher.stop)
		return patcher.start()

	def test_rebuild_resume_documents_per_slice_ids(self):
		doc = rebuild.resume_if_dead.__doc__
		self.assertIn("pcal2:rebuild:<hash>:<ver>:<seq>", doc)
		self.assertIn("A queued continuation counts as alive", doc)
		self.assertIn("no duplicate enqueue", doc)
		self.assertNotIn("a wrong guess is harmless", doc)

	def test_busy_janitor_queues_one_delayed_continuation(self):
		self.stub(frappe, "db", new=Mock())
		self.stub(frappe, "logger", return_value=Mock())
		row = SimpleNamespace(build_version=1, building_version=0)
		self.stub(rebuild_flip.state, "get", side_effect=lambda company: row if company == COMPANY else None)
		self.stub(rebuild_flip, "_versions_of", return_value=[("Open Item", 0)])
		self.stub(rebuild_flip, "writer_lock", side_effect=rebuild_flip.WriterBusy())
		self.stub(rebuild_flip, "_captured_pairs", side_effect=[{("_JPC2_K6_orphan", 1)}, set()])
		self.stub(rebuild_flip, "delete_build_chunk", return_value=1)
		self.stub(rebuild_flip, "JANITOR_SLICE_S", new=0)
		self.stub(purge.metrics, "flush_alerts")
		background = {"id": None, "queued": {}}

		def enqueue(method, *, job_id=None, deduplicate=False, **kwargs):
			queued = background["queued"]
			if deduplicate and (job_id == background["id"] or job_id in queued):
				return None
			queued[job_id] = (method, kwargs)
			return Mock()

		def lookup(job_id):
			if job_id == background["id"]:
				return Mock(get_status=Mock(return_value="started"))
			if job_id in background["queued"]:
				return Mock(get_status=Mock(return_value="queued"))
			return None

		self.stub(frappe, "enqueue", side_effect=enqueue)
		self.stub(jobs, "get_job", side_effect=lookup)
		self.stub(jobs, "create_job_id", create=True, side_effect=lambda job_id: job_id)
		self.stub(
			jobs, "get_current_job", create=True, side_effect=lambda: SimpleNamespace(id=background["id"])
		)
		queue_redis = Mock(lock=Mock(side_effect=lambda *args, **kwargs: nullcontext()))
		self.stub(jobs, "get_redis_conn", create=True, return_value=queue_redis)
		self.stub(
			frappe,
			"local",
			new=SimpleNamespace(job={"method": jobs.METHODS["janitor"], "kwargs": {"company": COMPANY}}),
		)
		first_id = f"pcal2:janitor:{jobs.company_hash(COMPANY)}"
		background["id"] = first_id
		self.assertEqual(purge.janitor_job(COMPANY), 1)
		[next_id] = background["queued"]
		self.assertIsInstance(next_id, str)
		self.assertTrue(next_id.startswith(first_id + ":"))
		background["id"] = None
		self.assertFalse(jobs.enqueue_janitor(COMPANY))
		method, kwargs = background["queued"].pop(next_id)
		self.assertEqual(method, jobs.METHODS["janitor"])
		self.assertEqual(kwargs["company"], COMPANY)
		background["id"] = next_id
		delay = self.stub(purge.time, "sleep")
		self.assertEqual(purge.janitor_job(COMPANY, retry=kwargs["retry"]), 0)
		delay.assert_called_once_with(30)
		self.assertEqual(list(background["queued"]), [first_id])

	def test_index_tables_are_shared_constants(self):
		self.assertIs(rebuild.STATE_TABLE, constants.STATE_TABLE)
		self.assertIs(rebuild_flip.STATE_TABLE, constants.STATE_TABLE)
		self.assertIs(purge.STATE_TABLE, constants.STATE_TABLE)
		self.assertIs(state.TABLE, constants.STATE_TABLE)
		self.assertIs(rebuild_flip.INDEX_TABLES, constants.INDEX_TABLES)
		self.assertIs(purge.INDEX_TABLES, constants.INDEX_TABLES)

	def test_open_day_resumes_after_last_repaired_key(self):
		self.stub_reconcile("open_day", full=True)
		self.stub(reconcile, "INSERT_CHUNK", new=1)
		# A full run ends with the re-proof read of Build Summary. frappe.db is a bare Mock here: on Frappe 15
		# the query returns that Mock (TypeError), on Frappe 16 it reaches the real site. Keep it out.
		self.stub(reconcile.build_summary, "reproof_target", return_value=None)
		self.stub(reconcile.build_summary, "reproof_owed", return_value=False)
		first = ("Receivable", "due", date(2026, 12, 1), "term")
		second = ("Receivable", "due", date(2026, 12, 2), "term")
		third = ("Receivable", "due", date(2026, 12, 3), "term")
		plan = [first, second, third]

		def repair(_days, keys):
			if keys == [first]:
				plan.remove(first)
			return {"missing": 0, "extra": 0, "wrong": 0}

		self.stub(reconcile._OpenDay, "plan", side_effect=lambda: plan.copy())
		repair_chunk = self.stub(reconcile._OpenDay, "repair", autospec=True, side_effect=repair)
		self.assertEqual(reconcile.run_reconcile(COMPANY, full=True).status, "continue")
		self.assertEqual(reconcile.run_reconcile(COMPANY, full=True).status, "continue")
		self.assertEqual(reconcile.run_reconcile(COMPANY, full=True).status, "done")
		self.assertEqual(
			[entry.args[1] for entry in repair_chunk.call_args_list], [[first], [second], [third]]
		)

	def test_reconcile_alerts_once_with_totals_from_all_jobs(self):
		row, alert = self.stub_reconcile("ple")

		def advance(_run, cursor):
			if cursor["phase"] == "index":
				cursor["phase"] = "done"
			elif cursor.get("after"):
				cursor["phase"] = "index"
			else:
				cursor["after"] = "P"
			return [("Customer", "P")]

		self.stub(reconcile._Run, "_advance", autospec=True, side_effect=advance)
		self.stub(
			reconcile,
			"reconcile_parties",
			side_effect=[
				reconcile.ReconcileStats(changed=3, rows=4, differing=1, reread=5),
				reconcile.ReconcileStats(changed=2, rows=1, differing=3, reread=4),
				reconcile.ReconcileStats(),
			],
		)
		self.assertEqual(reconcile.run_reconcile(COMPANY).status, "continue")
		self.assertEqual(reconcile.run_reconcile(COMPANY).status, "continue")
		self.assertEqual(alert.call_count, 0)
		self.assertEqual(reconcile.run_reconcile(COMPANY).status, "done")
		self.assertEqual(
			alert.call_args_list,
			[
				call(
					"reconcile_mismatch",
					COMPANY,
					"reconcile_mismatch vouchers=5 rows=5 differing=4 reread=9 open_day missing=0 extra=0 wrong=0",
				)
			],
		)
		self.assertEqual(row.last_reconcile_outcome, "repaired")

	def test_foreign_only_balance_group_does_not_count_as_differing(self):
		voucher = ("Journal Entry", "JE")
		party = ("Customer", "P")
		own_key = (*voucher, "A", *party)
		rows = [
			frappe._dict(
				against_voucher_type=voucher[0],
				against_voucher_no=voucher[1],
				account=account,
				party_type=party[0],
				party=party[1],
				amount=Decimal("10"),
				amount_in_account_currency=Decimal("10"),
				has_own_row=has_own_row,
			)
			for account, has_own_row in (("A", 1), ("B", 0))
		]
		self.stub(ledger_reads, "party_balances", return_value=rows)
		self.stub(ledger_reads, "ple_keys_any_state", return_value={(*voucher, *voucher)})
		self.stub(ledger_reads, "returns_against", return_value={})
		self.stub(ledger_reads, "journal_voucher_types", return_value={})
		self.stub(reconcile.voucher_build, "precisions", return_value=(2, 2))
		differ = reconcile._Differ(COMPANY, 1, [party])
		indexed = self.stub(differ, "_index", return_value=({own_key: (Decimal("10"), Decimal("10"))}, set()))
		self.stub(differ, "_moved_dates", return_value=set())
		self.assertEqual(differ.vouchers(), (set(), {voucher}))
		indexed.return_value = ({}, set())
		self.assertEqual(differ.vouchers()[0], {voucher})

	def stub_reconcile(self, phase, *, full=False):
		self.stub(frappe, "db", new=Mock())
		self.stub(reconcile.time, "sleep")
		self.stub(reconcile, "DELTA_SLICE_S", new=-1)
		self.stub(reconcile, "now_datetime", return_value=STARTED)
		lock = SimpleNamespace(assert_held=Mock())
		self.stub(reconcile, "writer_lock", side_effect=lambda company: nullcontext(lock))
		self.stub(reconcile.writer, "retry_slice", side_effect=lambda fn: fn())
		self.stub(reconcile.jobs, "enqueue_reconcile")
		self.stub(reconcile.metrics, "flush_alerts")
		self.stub(reconcile.metrics, "metrics_line")
		alert = self.stub(reconcile.metrics, "queue_alert")
		row = SimpleNamespace(
			build_version=1,
			system_timezone="UTC",
			ple_wm=None,
			reconcile_mark={
				"cursor": {"phase": phase, "full": full, "started": STARTED.isoformat(), "patch_log": []}
			},
		)
		self.stub(state, "system_timezone", return_value="UTC")
		self.stub(state, "begin_write", return_value=row)

		def save(_lock, row, values):
			row.reconcile_mark = json.loads(json.dumps(values["reconcile_mark"]))
			if "last_reconcile_outcome" in values:
				row.last_reconcile_outcome = values["last_reconcile_outcome"]

		self.stub(state, "save", side_effect=save)
		return row, alert
