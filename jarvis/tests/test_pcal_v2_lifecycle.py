"""R1a-AC130: purge and inert lifecycle handlers of the open-item index (design 5 Purge, G-3a, A6, B4; plan T13,
BN-17, BN-37).

The handlers run in the caller's transaction (a Company delete, a Transaction Deletion Record). The rows of these
tests are committed (the writer lock and the forked child see them only then); they carry the `_JPC2_` prefix and
every test removes what it made. `frappe.enqueue` is replaced by a recorder: no test starts a worker or queues a
real job.

Run: bench --site test_jarvis run-tests --module jarvis.tests.test_pcal_v2_lifecycle
"""

import json
import os
import time
import traceback
from contextlib import contextmanager
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, call, patch
from uuid import uuid4

import frappe
from frappe.query_builder.functions import Coalesce
from frappe.utils import add_days, now_datetime

from jarvis import hooks
from jarvis.payment_calendar import lifecycle, read_log
from jarvis.payment_calendar.open_index import (
	book_month,
	jobs,
	keys,
	metrics,
	open_selector,
	purge,
	rebuild,
	rebuild_flip,
	state,
)
from jarvis.payment_calendar.open_index.constants import (
	DOCTYPE_BOOK_MONTH,
	DOCTYPE_BUILD_SUMMARY,
	DOCTYPE_CANDIDATE,
	DOCTYPE_OPEN_DAY,
	DOCTYPE_OPEN_ITEM,
	DOCTYPE_OUTLIER,
	DOCTYPE_STATE,
	SELECTOR_VERSION,
	SUMMARY_KEEP_DAYS,
)
from jarvis.payment_calendar.open_index.lock import writer_lock
from jarvis.payment_calendar.v2 import constants, schedule, switches
from jarvis.payment_calendar.v2 import keys as v2_keys
from jarvis.tests import payment_calendar_acceptance_support as acceptance

PREFIX = "_JPC2_"
KEY = "k" * 44
TDR = "Transaction Deletion Record"
STATE_TABLE = f"tab{DOCTYPE_STATE}"
MONTH_TABLE = f"tab{DOCTYPE_BOOK_MONTH}"
ITEM_TABLE = f"tab{DOCTYPE_OPEN_ITEM}"
DAY_TABLE = f"tab{DOCTYPE_OPEN_DAY}"
OUTLIER_TABLE = f"tab{DOCTYPE_OUTLIER}"
CANDIDATE_TABLE = f"tab{DOCTYPE_CANDIDATE}"
SUMMARY_TABLE = f"tab{DOCTYPE_BUILD_SUMMARY}"
INDEX_TABLES = (ITEM_TABLE, DAY_TABLE, OUTLIER_TABLE)
ALL_TABLES = (*INDEX_TABLES, MONTH_TABLE)
OLD, NEW, BUILDING = 7_400_000_000_000_001, 7_400_000_000_000_002, 7_400_000_000_000_003
PKG = "jarvis.payment_calendar.open_index"


def _count(table: str, company: str, build_version: int | None = None) -> int:
	frappe.db.rollback()
	sql, values = f"SELECT COUNT(*) FROM `{table}` WHERE company = %s", [company]
	if build_version is not None:
		sql += " AND build_version = %s"
		values.append(build_version)
	return frappe.db.sql(sql, values)[0][0]


def _state_count(company: str) -> int:
	frappe.db.rollback()
	return frappe.db.sql(f"SELECT COUNT(*) FROM `{STATE_TABLE}` WHERE name = %s", (company,))[0][0]


def _remaining(company: str) -> dict:
	"""Rows left of the company in each of the five tables."""
	found = {table: _count(table, company) for table in ALL_TABLES}
	found[STATE_TABLE] = _state_count(company)
	return found


def _doc(company: str, status: str = "Queued"):
	return frappe._dict(doctype=TDR, name=f"TDR-{uuid4().hex[:6]}", company=company, status=status)


class LifecycleBase(TestCase):
	def setUp(self):
		frappe.db.rollback()
		patcher = patch.dict(frappe.conf, {"encryption_key": frappe.conf.get("encryption_key") or KEY})
		patcher.start()
		self.addCleanup(patcher.stop)
		self.enqueue = patch.object(frappe, "enqueue", return_value=MagicMock()).start()
		patch.object(state, "company_exists", return_value=True).start()  # made-up companies
		self.addCleanup(patch.stopall)
		self.companies: set[str] = set()
		self.addCleanup(self._wipe)

	def _wipe(self):
		frappe.db.rollback()
		for company in self.companies:
			for table in INDEX_TABLES + (MONTH_TABLE, CANDIDATE_TABLE, SUMMARY_TABLE):
				frappe.db.sql(f"DELETE FROM `{table}` WHERE company = %s", (company,))
			frappe.db.sql(f"DELETE FROM `{STATE_TABLE}` WHERE name = %s", (company,))
		frappe.db.commit()

	def company(self, name: str | None = None) -> str:
		company = name or f"{PREFIX}Lc{uuid4().hex[:10]}"
		self.companies.add(company)
		return company

	def seed(self, company: str, build_version: int = NEW, *, rows: int = 2, **state_columns) -> None:
		"""Rows of every table; the Index State and Book Month rows only when the build is the current one."""
		self.companies.add(company)
		stamp = now_datetime()
		stamps = (stamp, stamp, "Administrator", "Administrator")
		day = [
			(f"{company}-{build_version}-{n}", company, build_version, "Receivable", "due", add_days(stamp, n), "term", *stamps)
			for n in range(rows)
		]  # fmt: skip
		frappe.db.bulk_insert(
			DOCTYPE_OPEN_DAY,
			["name", "company", "build_version", "side", "date_basis", "day", "kind", "creation", "modified", "modified_by", "owner"],
			day,
		)  # fmt: skip
		columns = ["name", "company", "build_version", "side", "creation", "modified", "modified_by", "owner"]
		for doctype, suffix in ((DOCTYPE_OPEN_ITEM, "i"), (DOCTYPE_OUTLIER, "o")):
			frappe.db.bulk_insert(
				doctype, columns, [(f"{row[0]}-{suffix}", *row[1:4], *stamps) for row in day]
			)
		frappe.db.commit()

	def seed_candidates(self, company: str, build_version: int, *, rows: int = 2) -> None:
		self.companies.add(company)
		stamp = now_datetime()
		frappe.db.bulk_insert(
			DOCTYPE_CANDIDATE,
			["name", "company", "build_version", "voucher_type", "voucher_no", "reason", "creation", "modified", "modified_by", "owner"],
			[
				(f"{company}-{build_version}-c{n}", company, build_version, "Sales Invoice", f"SINV-{n}", "open", stamp, stamp, "Administrator", "Administrator")
				for n in range(rows)
			],
		)  # fmt: skip
		frappe.db.commit()

	def seed_summary(
		self,
		company: str,
		build_version: int,
		*,
		age_days: int = 0,
		sample: str = "[]",
		verdict: str = "clean",
		mode: str | None = None,
	) -> None:
		"""One Build Summary row; `flipped_at` is backdated by `age_days` (no freezegun in CI)."""
		self.companies.add(company)
		stamp = now_datetime()
		frappe.db.bulk_insert(
			DOCTYPE_BUILD_SUMMARY,
			["name", "company", "build_version", "selector_version", "flipped_at", "mode_effective", "verdict", "sample", "creation", "modified", "modified_by", "owner"],
			[(f"{company}-{build_version}-s", company, build_version, SELECTOR_VERSION, add_days(stamp, -age_days), mode, verdict, sample, stamp, stamp, "Administrator", "Administrator")],
		)  # fmt: skip
		frappe.db.commit()

	def seed_state(self, company: str, **columns) -> None:
		self.companies.add(company)
		state.create(company)
		frappe.db.commit()
		if columns:
			assignments = ", ".join(f"`{name}` = %s" for name in columns)
			frappe.db.sql(
				f"UPDATE `{STATE_TABLE}` SET {assignments} WHERE name = %s", (*columns.values(), company)
			)
		self.seed_months(company)
		frappe.db.commit()

	def seed_months(self, company: str) -> None:
		stamp = now_datetime()
		for month in (date(2026, 11, 1), date(2026, 12, 1)):
			frappe.db.sql(
				f"INSERT INTO `{MONTH_TABLE}` (name, company, month, generation, creation, modified, owner, modified_by) "
				"VALUES (%s, %s, %s, 1, %s, %s, 'Administrator', 'Administrator')",
				(book_month.book_month_name(company, month), company, month, stamp, stamp),
			)

	def full(self, company: str, **columns) -> None:
		"""A company that has a state, a current build with rows, and Book Month rows."""
		self.seed_state(company, build_version=NEW, **columns)
		self.seed(company, NEW)

	def commit(self) -> None:
		"""The caller's commit: it runs the after-commit callbacks of the purge."""
		frappe.db.commit()

	def row_jobs(self) -> list:
		return [job for job in self.enqueue.call_args_list if job.args[0].endswith("purge_rows_job")]

	def run_row_jobs(self) -> None:
		for job in self.row_jobs():
			purge.purge_rows_job(job.kwargs["company"], job.kwargs["versions"])


class TestLifecycleHooks(TestCase):
	def test_the_doc_events_keep_the_handlers_that_were_already_there(self):
		on_update = frappe.get_hooks("doc_events").get("Company", {}).get("on_update", [])
		on_update = [on_update] if isinstance(on_update, str) else on_update
		self.assertIn("jarvis.holiday_touch.cache.rotate_after_commit", on_update)

	def test_the_cache_table_deny_hooks_remain_registered(self):
		self.assertEqual(len(hooks._PCAL_CACHE_DOCTYPES), 3)
		for hook, path in (
			("has_permission", "jarvis.permissions.deny_cache_table_permission"),
			("permission_query_conditions", "jarvis.permissions.deny_cache_table_query_conditions"),
		):
			registered = frappe.get_hooks(hook)
			for doctype in hooks._PCAL_CACHE_DOCTYPES:
				with self.subTest(hook=hook, doctype=doctype):
					found = registered.get(doctype)
					self.assertEqual([found] if isinstance(found, str) else found, [path])
					self.assertTrue(callable(frappe.get_attr(path)))

	def test_deletion_record_scope_follows_both_row_lists(self):
		with patch.object(frappe, "get_meta") as get_meta:
			meta = get_meta.return_value
			meta.has_field.return_value = True
			doc = frappe._dict(
				doctype=TDR,
				company="Company A",
				doctypes_to_delete=[{"company_field": "company"}],
				doctypes=[{"docfield_name": "company"}],
			)
			self.assertFalse(lifecycle._is_site_wide(doc))
			for field in ("", None, "represents_company"):
				with self.subTest(field=field):
					doc.doctypes_to_delete = [{"company_field": field}]
					self.assertTrue(lifecycle._is_site_wide(doc))
					doc.doctypes_to_delete = [{"company_field": "company"}]
					doc.doctypes = [{"docfield_name": field}]
					self.assertTrue(lifecycle._is_site_wide(doc))
					doc.doctypes = [{"docfield_name": "company"}]
			meta.has_field.return_value = False
			self.assertTrue(lifecycle._is_site_wide(doc))


class InertCase(LifecycleBase):
	def test_inert_without_index_state(self):
		company = self.company()
		frappe.db.table_exists(DOCTYPE_STATE)  # warm the table cache: the handler may use it
		before = len(frappe.db.after_commit._functions)
		real = frappe.db.sql
		with patch.object(frappe.db, "sql", wraps=real) as sql:
			lifecycle.on_company_trash(frappe._dict(name=company))
			self.assertEqual(
				sql.call_count, 2
			)  # one PK read of the state row, then the read of the sample names (a Build Summary outlives its state)
			query = str(sql.call_args_list[0].args[0]).upper()
			self.assertTrue(query.lstrip().startswith("SELECT"))
			self.assertIn("WHERE NAME", query)
			self.assertNotIn(
				"FOR UPDATE", query
			)  # a locking read of a missing row would gap-lock its neighbours
			blank = str(
				sql.call_args_list[1].args[0]
			).upper()  # N4: a plain read of the names, no lock, no UPDATE
			self.assertTrue(blank.lstrip().startswith("SELECT"))
			self.assertNotIn("FOR UPDATE", blank)
			self.assertIn(DOCTYPE_BUILD_SUMMARY.upper(), blank)
			sql.reset_mock()
			lifecycle.on_company_rename(frappe._dict(name="New"), "after_rename", old=company, new="New")
			self.assertEqual(sql.call_count, 2)  # the same two: the old name is purged like a deleted company
		self.assertEqual(len(frappe.db.after_commit._functions), before)  # no after-commit work, so no job
		frappe.db.commit()
		self.enqueue.assert_not_called()

	def test_inert_when_tables_missing(self):
		company = self.company()
		with (
			patch.object(frappe.db, "table_exists", return_value=False) as exists,
			patch.object(lifecycle, "_is_site_wide", return_value=True),
			patch.object(frappe.db, "sql", side_effect=AssertionError("no query")) as sql,
		):
			lifecycle.on_company_trash(frappe._dict(name=company))
			lifecycle.on_company_rename(frappe._dict(name="New"), "after_rename", old=company, new="New")
			lifecycle.on_deletion_record(_doc(company), "on_submit")
		sql.assert_not_called()
		self.assertIn(DOCTYPE_STATE, [entry.args[0] for entry in exists.call_args_list])
		frappe.db.commit()
		self.enqueue.assert_not_called()

	def test_missing_company_name_is_inert(self):
		with patch.object(frappe.db, "sql", side_effect=AssertionError("no query")):
			lifecycle.on_company_rename(frappe._dict(name="New"), "after_rename", old=None, new="New")
			self.assertIsNone(purge.purge_in_transaction(""))


class PurgeCase(LifecycleBase):
	def test_company_trash_purges_all_five(self):
		company = self.company()
		self.full(company)
		before = _remaining(company)
		self.assertTrue(all(before.values()), before)
		lifecycle.on_company_trash(frappe._dict(name=company))
		# In the caller's transaction: the state and the books are gone; the rows wait for the job.
		self.assertEqual(_remaining_in_txn(company), {**before, STATE_TABLE: 0, MONTH_TABLE: 0})
		self.commit()
		self.assertEqual(len(self.row_jobs()), 1)
		self.run_row_jobs()
		self.assertEqual(_remaining(company), dict.fromkeys(ALL_TABLES + (STATE_TABLE,), 0))

	def test_company_rename_purges_old_name(self):
		old, new = self.company(), self.company()
		self.full(old)
		self.full(new)
		lifecycle.on_company_rename(frappe._dict(name=new), "after_rename", old=old, new=new)
		self.commit()
		self.run_row_jobs()
		self.assertEqual(sum(_remaining(old).values()), 0)
		self.assertTrue(all(_remaining(new).values()))

	def test_company_rename_with_merge_purges_the_survivor_too(self):
		"""SEC-m2: the ledger rows of `old` moved into `new`; the index of `new` misses them and is rebuilt."""
		old, new, other = self.company(), self.company(), self.company()
		for company in (old, new, other):
			self.full(company)
		lifecycle.on_company_rename(frappe._dict(name=new), "after_rename", old=old, new=new, merge=True)
		self.commit()
		self.run_row_jobs()
		self.assertEqual(sum(_remaining(old).values()), 0)
		self.assertEqual(sum(_remaining(new).values()), 0)
		self.assertTrue(all(_remaining(other).values()))

	def test_company_merge_blanks_only_the_old_samples(self):
		"""N5: the survivor of a merge keeps its Build Summary samples (its evidence is still its own)."""
		old, new = self.company(), self.company()
		for company in (old, new):
			self.full(company)
			self.seed_summary(company, NEW, sample='["Sales Invoice|SINV-1"]')
		lifecycle.on_company_rename(frappe._dict(name=new), "after_rename", old=old, new=new, merge=True)
		self.commit()
		sample = lambda company: frappe.db.sql(  # noqa: E731
			f"SELECT sample FROM `{SUMMARY_TABLE}` WHERE company = %s", (company,)
		)[0][0]
		self.assertIsNone(sample(old))
		self.assertTrue(sample(new))

	def test_tdr_own_company(self):
		own, other = self.company(), self.company()
		self.full(own)
		self.full(other)
		with patch.object(lifecycle, "_is_site_wide", return_value=False):
			lifecycle.on_deletion_record(_doc(own), "on_change")
			lifecycle.on_deletion_record(_doc(own), "on_submit")  # a second event finds nothing to purge
		self.commit()
		self.assertEqual(len(self.row_jobs()), 1)
		self.assertEqual([c for c in self.enqueue.call_args_list if c.args[0] == purge_sitewide_method()], [])
		self.run_row_jobs()
		self.assertEqual(sum(_remaining(own).values()), 0)
		self.assertTrue(all(_remaining(other).values()))

	def test_tdr_status_that_does_not_purge_changes_nothing(self):
		company = self.company()
		self.full(company)
		with patch.object(lifecycle, "_is_site_wide", return_value=False):
			lifecycle.on_deletion_record(_doc(company, "Failed"), "on_change")
		self.commit()
		self.assertTrue(all(_remaining(company).values()))
		self.enqueue.assert_not_called()

	def test_tdr_sitewide_all_companies(self):
		own, second, third = self.company(), self.company(), self.company()
		for company in (own, second, third):
			self.full(company)
		with patch.object(lifecycle, "_is_site_wide", return_value=True):
			lifecycle.on_deletion_record(_doc(own), "on_submit")
			lifecycle.on_deletion_record(_doc(own, "Running"), "on_change")
		self.assertEqual(
			_remaining_in_txn(own)[STATE_TABLE], 0
		)  # the own company: in the caller's transaction
		self.assertEqual(_remaining_in_txn(second)[STATE_TABLE], 1)  # the others wait for the job
		self.commit()
		sitewide = [c for c in self.enqueue.call_args_list if c.args[0] == purge_sitewide_method()]
		self.assertEqual(len(sitewide), 2)  # both events queue it; the shared id makes the queue keep one
		self.assertEqual(
			{c.kwargs["job_id"] for c in sitewide}, {f"pcal2:purge_sitewide:{read_log.SITE_DIGEST}"}
		)
		self.assertTrue(
			all(c.kwargs["deduplicate"] is True and c.kwargs["queue"] == "long" for c in sitewide)
		)
		self.assertEqual(sitewide[0].kwargs.get("company"), None)
		self.assertGreaterEqual(purge.purge_sitewide_job(), 2)  # commits per company: the row jobs queue then
		# The job takes every company of the site: the three here, and any other Index State of the test site.
		self.assertEqual(
			{c.kwargs["company"] for c in self.row_jobs()} & {own, second, third}, {own, second, third}
		)
		self.run_row_jobs()
		for company in (own, second, third):
			self.assertEqual(sum(_remaining(company).values()), 0, company)

	def test_tdr_sitewide_enqueue_failure_alerts(self):
		"""CDX-6: a lost site-wide job leaves the other companies' state; the operator is told."""
		own, second = self.company(), self.company()
		self.full(own)
		self.full(second)
		self.enqueue.side_effect = ConnectionError(f"redis down for {own}")
		queued = {}
		with (
			patch.object(lifecycle, "_is_site_wide", return_value=True),
			patch.object(metrics, "flush_alerts", side_effect=lambda: queued.update(metrics._queue())),
		):
			lifecycle.on_deletion_record(_doc(own), "on_submit")
			self.commit()
		self.assertIn(("enqueue_failed", read_log.SITE_DIGEST), queued)
		self.assertEqual(queued[("enqueue_failed", read_log.SITE_DIGEST)], "enqueue_failed op=purge_sitewide")
		self.assertEqual(_state_count(second), 1)  # still there: the alert is the recovery path

	def test_tdr_sitewide_without_any_other_state_queues_no_job(self):
		own = self.company()
		self.full(own)
		with (
			patch.object(lifecycle, "_is_site_wide", return_value=True),
			patch.object(purge, "has_other_states", return_value=False),
			patch.object(purge, "has_summary_samples", return_value=False),
		):
			lifecycle.on_deletion_record(_doc(own), "on_submit")
		self.commit()
		self.assertEqual([c for c in self.enqueue.call_args_list if c.args[0] == purge_sitewide_method()], [])
		self.assertEqual(len(self.row_jobs()), 1)  # the own company is purged all the same

	def test_has_other_states(self):
		first, second = self.company(), self.company()
		self.seed_state(first)
		self.assertTrue(purge.has_other_states(second))  # `first` is another company's state
		self.assertTrue(purge.has_other_states(""))
		with patch.object(frappe.db, "sql", return_value=()) as sql:
			self.assertFalse(purge.has_other_states(first))
		self.assertIn("name !=", str(sql.call_args.args[0]))

	def test_tdr_sitewide_with_no_company_queues_the_job(self):
		other = self.company()
		self.full(other)
		with patch.object(lifecycle, "_is_site_wide", return_value=True):
			lifecycle.on_deletion_record(_doc(""), "on_submit")
		self.commit()
		self.assertEqual(
			len([c for c in self.enqueue.call_args_list if c.args[0] == purge_sitewide_method()]), 1
		)

	def test_other_company_untouched(self):
		"""Names that a LIKE pattern would match (`_` is one character, `%` any run) keep their rows."""
		stem = f"{PREFIX}Q{uuid4().hex[:8]}"
		target, lookalike, percent = (
			self.company(f"{stem}_x"),
			self.company(f"{stem}Yx"),
			self.company(f"{stem}%"),
		)
		for company in (target, lookalike, percent):
			self.full(company)
		lifecycle.on_company_trash(frappe._dict(name=target))
		self.commit()
		self.run_row_jobs()
		self.assertEqual(sum(_remaining(target).values()), 0)
		for company in (lookalike, percent):
			self.assertEqual(_state_count(company), 1)
			self.assertEqual(_count(MONTH_TABLE, company), 2)
			self.assertEqual([_count(table, company) for table in INDEX_TABLES], [2, 2, 2])

	def test_purge_job_spares_recreated_company_build(self):
		company = self.company()
		self.full(company)
		lifecycle.on_company_trash(frappe._dict(name=company))
		self.commit()
		versions = self.row_jobs()[0].kwargs["versions"]
		self.assertEqual(versions, [NEW])
		# The company is created again before the job runs: its new build must stay.
		self.seed_state(company, build_version=BUILDING)
		self.seed(company, BUILDING)
		purge.purge_rows_job(company, versions)
		self.assertEqual([_count(table, company, NEW) for table in INDEX_TABLES], [0, 0, 0])
		self.assertEqual([_count(table, company, BUILDING) for table in INDEX_TABLES], [2, 2, 2])
		self.assertEqual(_state_count(company), 1)

	def test_versions_are_pointers_and_row_versions(self):
		company = self.company()
		self.seed_state(company, build_version=NEW, building_version=BUILDING)
		self.seed(company, OLD)  # a stale build the janitor has not removed yet
		self.seed(company, NEW)
		self.assertEqual(purge.purge_in_transaction(company), [OLD, NEW, BUILDING])
		self.commit()
		self.assertEqual(self.row_jobs()[0].kwargs["versions"], [OLD, NEW, BUILDING])

	def test_versions_exclude_zero(self):
		company = self.company()
		self.seed_state(company)  # a fresh state: no build, no rows
		self.assertEqual(purge.purge_in_transaction(company), [])
		self.commit()
		# No rows to delete, but the job also clears the company's Redis keys (it never runs in the request).
		self.assertEqual([job.kwargs["versions"] for job in self.row_jobs()], [[]])
		self.assertEqual(_remaining(company), dict.fromkeys(ALL_TABLES + (STATE_TABLE,), 0))

	def test_rolled_back_purge_queues_nothing_and_keeps_rows(self):
		company = self.company()
		self.full(company)
		lifecycle.on_company_trash(frappe._dict(name=company))
		frappe.db.rollback()
		self.assertEqual(_state_count(company), 1)
		self.assertEqual(_count(MONTH_TABLE, company), 2)
		self.enqueue.assert_not_called()

	def test_purge_db_error_fails_delete(self):
		company = self.company()
		self.full(company)
		real = frappe.db.sql

		def fail_on_book_month(query, *args, **kwargs):
			if str(query).lstrip().upper().startswith("DELETE") and MONTH_TABLE in str(query):
				# A statement error that keeps the transaction (an unknown column): it must still fail the delete.
				raise frappe.db.ProgrammingError(1054, "Unknown column")
			return real(query, *args, **kwargs)

		with (
			patch.object(frappe.db, "sql", side_effect=fail_on_book_month),
			self.assertRaises(frappe.db.ProgrammingError),
		):
			lifecycle.on_company_trash(frappe._dict(name=company))
		frappe.db.rollback()
		self.assertEqual(_state_count(company), 1)
		self.enqueue.assert_not_called()

	def test_a_non_database_error_is_logged_and_the_action_goes_on(self):
		company = self.company()
		self.full(company)
		logger = MagicMock()
		with (
			patch.object(purge, "purge_in_transaction", side_effect=RuntimeError(f"boom {company}")),
			patch.object(frappe, "logger", return_value=logger),
		):
			lifecycle.on_company_trash(frappe._dict(name=company))
		message = " ".join(str(part) for part in logger.warning.call_args.args)
		self.assertIn("RuntimeError", message)
		self.assertNotIn(company, message)

	def test_site_wide_detection_is_kept(self):
		self.assertTrue(lifecycle._is_site_wide(frappe._dict(doctype=TDR, company="")))


class RetentionCase(LifecycleBase):
	def test_daily_retention_drops_46_keeps_44_days(self):
		now = now_datetime().replace(microsecond=0)
		old, recent, boundary, building = (self.company() for _ in range(4))
		self.seed_state(old, last_opened=None, creation=now - timedelta(days=46))
		self.seed_state(recent, last_opened=now - timedelta(days=44), creation=now - timedelta(days=50))
		self.seed_state(boundary, last_opened=now - timedelta(days=45))
		self.seed_state(building, last_opened=now - timedelta(days=46), building_version=BUILDING)
		with self.only_fixture_candidates() as attempts:
			self.assertEqual(purge.retention_drop(now - timedelta(days=45)), 1)
		self.assertEqual(attempts, [old])
		self.assertEqual(_state_count(old), 0)
		for company in (recent, boundary, building):
			self.assertEqual(_state_count(company), 1)
		self.assertEqual([job.kwargs["company"] for job in self.row_jobs()], [old])

	def test_retention_drop_keeps_the_summary_sample(self):
		"""Only a Company delete or a Transaction Deletion blanks `sample`; an inactive company that exists keeps it."""
		now = now_datetime().replace(microsecond=0)
		old = self.company()
		self.seed_state(old, last_opened=now - timedelta(days=46))
		self.seed_summary(old, NEW, sample='["Sales Invoice|SINV-1"]')
		with self.only_fixture_candidates():
			self.assertEqual(purge.retention_drop(now - timedelta(days=45)), 1)
		self.assertEqual(_state_count(old), 0)
		self.assertEqual(
			frappe.db.sql(f"SELECT sample FROM `{SUMMARY_TABLE}` WHERE company = %s", (old,))[0][0],
			'["Sales Invoice|SINV-1"]',
		)

	def test_company_delete_after_retention_blanks_the_kept_sample(self):
		"""Retention keeps the sample; the later Company delete finds no state row and still blanks it."""
		now = now_datetime().replace(microsecond=0)
		old = self.company()
		self.seed_state(old, last_opened=now - timedelta(days=46))
		self.seed_summary(old, NEW, sample='["Sales Invoice|SINV-1"]')
		with self.only_fixture_candidates():
			self.assertEqual(purge.retention_drop(now - timedelta(days=45)), 1)
		self.assertEqual(_state_count(old), 0)
		lifecycle.on_company_trash(frappe._dict(name=old))
		self.commit()
		self.assertIsNone(
			frappe.db.sql(f"SELECT sample FROM `{SUMMARY_TABLE}` WHERE company = %s", (old,))[0][0]
		)

	def test_retention_recheck_under_lock_keeps_reopened(self):
		now = now_datetime().replace(microsecond=0)
		cutoff = now - timedelta(days=45)
		sql = frappe.db.sql
		for opened_at in (now, cutoff):
			with self.subTest(opened_at=opened_at):
				company = self.company()
				self.seed_state(company, last_opened=now - timedelta(days=46))
				locked = []

				def reopen_before_lock(query, values=(), **kwargs):
					if "FOR UPDATE" in query and values == (company,):
						locked.append(True)
						sql(
							f"UPDATE `{STATE_TABLE}` SET last_opened = %s WHERE name = %s",
							(opened_at, company),
						)
					return sql(query, values, **kwargs)

				with patch.object(frappe.db, "sql", side_effect=reopen_before_lock):
					with self.only_fixture_candidates():
						self.assertEqual(purge.retention_drop(cutoff), 0)
				self.assertEqual(locked, [True])
				self.assertEqual(_state_count(company), 1)
		self.enqueue.assert_not_called()

	def test_retention_recheck_under_lock_keeps_live_reopen_claim(self):
		now = now_datetime().replace(microsecond=0)
		company = self.company()
		self.seed_state(company, last_opened=now - timedelta(days=46))
		claim = v2_keys.last_opened_key(company)
		self.addCleanup(frappe.cache.delete, claim)
		sql = frappe.db.sql

		def open_before_lock(query, values=(), **kwargs):
			if "FOR UPDATE" in query and values == (company,):
				frappe.cache.set(claim, now.isoformat(), ex=constants.LAST_OPENED_EVERY_S)
			return sql(query, values, **kwargs)

		with patch.object(frappe.db, "sql", side_effect=open_before_lock), self.only_fixture_candidates():
			self.assertEqual(purge.retention_drop(now - constants.RETENTION), 0)
		self.assertEqual(_state_count(company), 1)
		self.enqueue.assert_not_called()

	def test_retention_pages_past_failed_purges_and_logs_one_error_row(self):
		now = now_datetime().replace(microsecond=0)
		oldest, older, old = (self.company() for _ in range(3))
		for company, days in ((oldest, 48), (older, 47), (old, 46)):
			self.seed_state(company, last_opened=now - timedelta(days=days))
		remove = purge.purge_in_transaction

		def fail_oldest(company, **kwargs):
			if company != old:
				raise RuntimeError(company)
			return remove(company, **kwargs)

		seen = set()

		def claim(key, _token, _ttl):
			if key in seen:
				return False
			seen.add(key)
			return True

		with (
			patch.object(purge, "purge_in_transaction", side_effect=fail_oldest),
			patch.object(constants, "RETENTION_DROPS_PER_RUN", 2),
			patch.object(jobs.redis_slots, "claim", side_effect=claim),
			patch.object(frappe, "log_error") as log,
			patch.object(frappe, "logger") as logger,
			self.only_fixture_candidates() as attempts,
		):
			self.assertEqual(purge.retention_drop(now - constants.RETENTION), 1)
		self.assertEqual(attempts, [oldest, older, old])
		self.assertEqual(_state_count(oldest), 1)
		self.assertEqual(_state_count(older), 1)
		self.assertEqual(_state_count(old), 0)
		log.assert_called_once()
		self.assertEqual(log.call_args.kwargs["title"], "jarvis.payment_calendar.schedule_retention")
		self.assertIn("RuntimeError", log.call_args.kwargs["message"])
		first, repeated = logger.return_value.warning.call_args_list
		self.assertIsNotNone(first.kwargs["exc_info"][2])
		self.assertEqual(repeated, call("pcal2 %s failed class=%s", "schedule_retention", "RuntimeError"))

	def test_retention_cap_per_run(self):
		now = now_datetime().replace(microsecond=0)
		for _ in range(21):
			self.seed_state(self.company(), last_opened=now - timedelta(days=46))
		with self.only_fixture_candidates():
			self.assertEqual(purge.retention_drop(now - timedelta(days=45)), 20)
			self.assertEqual(purge.retention_drop(now - timedelta(days=45)), 1)
		self.assertEqual(len(self.row_jobs()), 21)

	@contextmanager
	def only_fixture_candidates(self):
		sql = frappe.db.sql

		def scoped(query, values=(), **kwargs):
			if f"FROM `{STATE_TABLE}`" in query and "LIMIT" in query:
				names = tuple(sorted(self.companies))
				binds = ", ".join(["%s"] * len(names))
				query = query.replace("WHERE ", f"WHERE name IN ({binds}) AND ", 1)
				values = (*names, *values)
			return sql(query, values, **kwargs)

		purge_one = purge.purge_in_transaction
		attempts = []

		def fixture_purge(company, **kwargs):
			self.assertIn(company, self.companies)
			attempts.append(company)
			return purge_one(company, **kwargs)

		with (
			patch.object(frappe.db, "sql", side_effect=scoped),
			patch.object(purge, "purge_in_transaction", side_effect=fixture_purge),
		):
			yield attempts


class TickOrderCase(LifecycleBase):
	def test_tick_visits_delta_and_building_rows_before_oldest_reconcile(self):
		now = now_datetime().replace(microsecond=0)
		old_open, old_reconcile, recent, building = (self.company() for _ in range(4))
		for company, opened, reconciled, version in (
			(old_open, now - timedelta(days=6), now - timedelta(hours=6), 0),
			(old_reconcile, now - timedelta(days=2), now - timedelta(days=1), 0),
			(recent, now - constants.DELTA_ACTIVE, now, 0),
			(building, now - timedelta(days=9), now, BUILDING),
		):
			self.seed_state(
				company, last_opened=opened, last_reconcile_at=reconciled, building_version=version
			)

		sql = frappe.db.sql

		def fixture_rows(query, values=(), **kwargs):
			if f"FROM `{STATE_TABLE}`" in query:
				query = query.replace("WHERE ", "WHERE name IN %s AND (", 1)
				query = query.replace("ORDER BY", ") ORDER BY", 1)
				values = ((old_open, old_reconcile, recent, building), *values)
			return sql(query, values, **kwargs)

		with (
			patch.object(switches, "jobs_allowed", return_value=True),
			patch.object(schedule, "now_datetime", return_value=now),
			patch.object(schedule, "monotonic", return_value=0),
			patch.object(schedule, "_bench_park_count"),
			patch.object(schedule._Tick, "_visit") as visit,
			patch.object(frappe.db, "sql", side_effect=fixture_rows),
		):
			schedule.pcal_tick()

		visited = [entry.args[0] for entry in visit.call_args_list]
		self.assertEqual(set(visited[:2]), {recent, building})
		self.assertEqual(visited[2:], [old_reconcile, old_open])


class PurgeConcurrencyCase(LifecycleBase):
	def test_purge_concurrent_with_bump(self):
		"""The delta holds the Index State row after its Book Month bump: the purge waits, then both finish."""
		company = self.company()
		self.full(company)
		token = state.get(company).cache_token

		def purge_elsewhere():
			with patch.object(frappe, "enqueue", return_value=MagicMock()):
				lifecycle.on_company_trash(frappe._dict(name=company))
				frappe.db.commit()
			return {"purged": True}

		with writer_lock(company) as lock:
			state.begin_write(lock)  # FOR UPDATE on the Index State row
			book_month.bump(company, {date(2026, 12, 1)}, None, token)
			pid, read_fd = _spawn(purge_elsewhere)
			time.sleep(1.5)
			self.assertEqual(os.waitpid(pid, os.WNOHANG), (0, 0), "the purge must wait for the delta")
			# A purge that took the books before the state row would hold these two and wait for the delta:
			# a deadlock. It waits on the state row first, so the delta goes on to bump more books.
			book_month.bump(company, {date(2026, 11, 1), date(2027, 1, 1)}, None, token)
			frappe.db.commit()  # the delta commits: the lock on the state row ends
		self.assertEqual(_join(pid, read_fd), {"purged": True})
		self.assertEqual(_state_count(company), 0)
		self.assertEqual(_count(MONTH_TABLE, company), 0)  # also the month the bump created


class RedisCase(LifecycleBase):
	def test_redis_scan_not_keys(self):
		company = self.company("Acme *")
		fake = MagicMock()
		fake.make_key = frappe.cache.make_key  # the prefix is the real one
		fake.scan.side_effect = [(17, [b"a", b"b"]), (0, [b"c"])]
		with patch.object(frappe, "cache", fake):
			deleted = purge.purge_redis(company)
		self.assertEqual(deleted, 3)
		pattern = keys.company_prefix(company) + ":*"
		self.assertEqual([entry.kwargs["match"] for entry in fake.scan.call_args_list], [pattern, pattern])
		self.assertEqual([entry.kwargs["cursor"] for entry in fake.scan.call_args_list], [0, 17])
		self.assertEqual([entry.args for entry in fake.unlink.call_args_list], [(b"a", b"b"), (b"c",)])
		for banned in ("keys", "get_keys", "delete_keys", "delete_value"):
			getattr(fake, banned).assert_not_called()

	def test_purge_redis_deletes_only_the_company_keys(self):
		company, other = self.company(), self.company(f"{PREFIX}Other{uuid4().hex[:6]}")
		mine = [keys.key(company, "book", n) for n in ("a", "b")]
		theirs = [keys.key(other, "book", "a"), "jarvis:pcal2:unrelated"]
		for name in mine + theirs:
			frappe.cache.set(name, 1)
		self.addCleanup(lambda: frappe.cache.unlink(*theirs))
		self.assertEqual(purge.purge_redis(company), 2)
		# The names are full keys already: `shared=True` keeps `exists` from adding the site prefix again.
		self.assertEqual([frappe.cache.exists(name, shared=True) for name in mine], [0, 0])
		self.assertEqual([frappe.cache.exists(name, shared=True) for name in theirs], [1, 1])

	def test_redis_down_purge_rows_still_go(self):
		"""RES-m7: Redis is cleared in the job, not in the request; a Redis outage alerts and the rows still go."""
		company = self.company()
		self.full(company)
		logger = MagicMock()
		with (
			patch.object(
				frappe.cache, "scan", side_effect=ConnectionError(f"redis down for {company}")
			) as scan,
			patch.object(frappe, "logger", return_value=logger),
		):
			lifecycle.on_company_trash(frappe._dict(name=company))
			self.commit()  # the after-commit callbacks run: no Redis call in the request
			scan.assert_not_called()
			self.assertEqual(len(self.row_jobs()), 1)
			with patch.object(metrics, "flush_alerts") as flush:
				queued = {}
				flush.side_effect = lambda: queued.update(metrics._queue())
				self.run_row_jobs()
		message = " ".join(str(part) for part in logger.warning.call_args_list[0].args)
		self.assertIn("ConnectionError", message)
		self.assertNotIn(company, message)
		self.assertEqual(queued, {("purge_failed", read_log.company_digest(company)): "purge_redis_failed"})
		self.assertEqual(sum(_remaining(company).values()), 0)

	def test_job_deadline_in_redis_purge_is_not_swallowed(self):
		with (
			patch.object(frappe.cache, "scan", side_effect=TimeoutError("deadline")),
			self.assertRaises(TimeoutError),
		):
			purge.purge_redis(self.company())


class PurgeRowsJobCase(LifecycleBase):
	def test_rows_go_in_primary_key_chunks_by_version(self):
		company = self.company()
		self.seed(company, OLD, rows=5)
		self.seed(company, NEW, rows=2)
		with patch.object(purge, "DELETE_CHUNK", 2):
			deleted = purge.purge_rows_job(company, [OLD])
		self.assertEqual(deleted, 15)
		self.assertEqual([_count(table, company, OLD) for table in INDEX_TABLES], [0, 0, 0])
		self.assertEqual([_count(table, company, NEW) for table in INDEX_TABLES], [2, 2, 2])

	def test_job_flushes_alerts_after_its_commit(self):
		with patch.object(purge.metrics, "flush_alerts") as flush:
			purge.purge_rows_job(self.company(), [OLD])
		flush.assert_called_once_with()

	def test_job_writes_one_purge_metrics_line(self):
		company = self.company()
		self.seed(company, OLD)
		with (
			patch.object(purge.metrics, "metrics_line") as line,
			patch.object(purge, "purge_redis", return_value=4),
		):
			purge.purge_rows_job(company, [OLD, NEW])
		line.assert_called_once_with("purge", company, rows=6, versions=2, redis_deleted=4, requeued=False)

	def test_job_past_its_budget_queues_itself_for_the_same_versions(self):
		"""RES-m4: a long purge stops at the budget and goes on in the next job; what is deleted stays deleted."""
		company = self.company()
		self.seed(company, OLD, rows=5)
		with (
			patch.object(purge, "DELETE_CHUNK", 2),
			patch.object(purge, "PURGE_SLICE_S", -1),
			patch.object(purge.jobs, "enqueue_purge_rows") as again,
			patch.object(purge.metrics, "metrics_line") as line,
		):
			first = purge.purge_rows_job(company, [OLD])
		again.assert_called_once_with(company, [OLD])
		self.assertEqual(first, 2)  # one chunk, then the budget check
		self.assertEqual(line.call_args.kwargs["requeued"], True)
		with patch.object(purge, "DELETE_CHUNK", 2):
			self.assertEqual(purge.purge_rows_job(company, [OLD]), 13)
		self.assertEqual([_count(table, company, OLD) for table in INDEX_TABLES], [0, 0, 0])

	def test_job_that_finishes_queues_nothing(self):
		company = self.company()
		self.seed(company, OLD)
		with patch.object(purge.jobs, "enqueue_purge_rows") as again:
			purge.purge_rows_job(company, [OLD])
		again.assert_not_called()

	def test_after_commit_queues_the_job_and_flushes_a_refusal(self):
		company = self.company()
		self.full(company)
		self.enqueue.side_effect = ConnectionError("down")
		with patch.object(metrics, "flush_alerts") as flush:
			lifecycle.on_company_trash(frappe._dict(name=company))
			flush.assert_not_called()  # nothing in the request before the commit
			queued = {}
			flush.side_effect = lambda: queued.update(metrics._queue())
			self.commit()
		flush.assert_called_once_with()
		self.assertEqual(
			queued, {("enqueue_failed", read_log.company_digest(company)): "enqueue_failed op=purge_rows"}
		)

	def test_job_takes_text_versions_too(self):
		company = self.company()
		self.seed(company, OLD)
		self.assertEqual(purge.purge_rows_job(company, [str(OLD)]), 6)


class SummaryBlankOutCase(LifecycleBase):
	"""Review cycle 1, M1 and m1: the sample blank-out locks one company, after the Index State row."""

	def statements(self, action):
		"""The SQL texts that `action` sends, in order (one string each, upper-cased, `FOR UPDATE` kept)."""
		real = frappe.db.sql
		seen = []

		def wrapper(sql, *args, **kwargs):
			seen.append(str(sql).upper())
			return real(sql, *args, **kwargs)

		with patch.object(frappe.db, "sql", wrapper):
			action()
		return seen

	def position(self, seen, *needles):
		return next(index for index, text in enumerate(seen) if all(needle in text for needle in needles))

	def test_blank_out_follows_the_state_lock_and_delete(self):
		"""A flip writes the state row, then its summary row: the purge takes the same order (no 1213)."""
		company = self.company()
		self.full(company)
		self.seed_summary(company, NEW, sample='["Sales Invoice|SINV-1"]')
		seen = self.statements(lambda: lifecycle.on_company_trash(frappe._dict(name=company)))
		lock = self.position(seen, "FOR UPDATE", STATE_TABLE.upper())
		deleted = self.position(seen, "DELETE FROM", STATE_TABLE.upper())
		blank = self.position(seen, "UPDATE", SUMMARY_TABLE.upper())
		self.assertLess(lock, deleted)
		self.assertLess(deleted, blank)
		self.commit()
		self.assertIsNone(
			frappe.db.sql(f"SELECT sample FROM `{SUMMARY_TABLE}` WHERE company = %s", (company,))[0][0]
		)

	def test_blank_out_updates_by_primary_key_chunks(self):
		"""N4: the UPDATE names its rows, so no gap lock spans the rows of another company."""
		company = self.company()
		self.full(company)
		for build in (OLD, NEW, BUILDING):
			self.seed_summary(company, build, sample='["Sales Invoice|SINV-1"]')
		with patch.object(purge, "DELETE_CHUNK", 2):
			seen = self.statements(lambda: lifecycle.on_company_trash(frappe._dict(name=company)))
		updates = [text for text in seen if "UPDATE" in text and SUMMARY_TABLE.upper() in text]
		self.assertEqual(len(updates), 2)  # 3 rows in chunks of 2
		for text in updates:
			self.assertIn("`NAME` IN", text)
			self.assertNotIn("`COMPANY`", text)
		self.commit()
		samples = frappe.db.sql(f"SELECT sample FROM `{SUMMARY_TABLE}` WHERE company = %s", (company,))
		self.assertEqual(samples, ((None,),) * 3)

	def test_blank_out_without_a_state_row_comes_last(self):
		company = self.company()
		self.seed_summary(company, NEW, sample='["Sales Invoice|SINV-1"]')
		seen = self.statements(lambda: lifecycle.on_company_trash(frappe._dict(name=company)))
		self.assertLess(
			self.position(seen, "SELECT", STATE_TABLE.upper()),
			self.position(seen, "UPDATE", SUMMARY_TABLE.upper()),
		)

	def test_a_recheck_that_refuses_blanks_nothing(self):
		company = self.company()
		self.full(company)
		self.seed_summary(company, NEW, sample='["Sales Invoice|SINV-1"]')
		self.assertIsNone(purge.purge_in_transaction(company, recheck=lambda *_: False, blank_sample=True))
		self.commit()
		self.assertEqual(_state_count(company), 1)
		self.assertTrue(
			frappe.db.sql(f"SELECT sample FROM `{SUMMARY_TABLE}` WHERE company = %s", (company,))[0][0]
		)

	def test_the_summary_table_has_a_company_index(self):
		"""Without it the blank-out takes next-key locks on every row of the table under REPEATABLE READ."""
		self.assertTrue(frappe.db.has_index(SUMMARY_TABLE, "company_version"))
		columns = frappe.db.sql(
			"SELECT COLUMN_NAME FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE() "
			"AND TABLE_NAME = %s AND INDEX_NAME = 'company_version' ORDER BY SEQ_IN_INDEX",
			(SUMMARY_TABLE,),
		)
		self.assertEqual([row[0] for row in columns], ["company", "selector_version"])

	def test_the_blank_out_reads_through_the_company_index(self):
		company = self.company()
		self.seed_summary(company, NEW, sample='["Sales Invoice|SINV-1"]')
		plan = frappe.db.sql(
			f"EXPLAIN SELECT name FROM `{SUMMARY_TABLE}` WHERE company = %s AND sample IS NOT NULL",
			(company,),
			as_dict=True,
		)
		self.assertEqual(plan[0]["key"], "company_version")

	def test_a_summary_blank_out_needs_no_state_table(self):
		company = self.company()
		self.seed_summary(company, NEW, sample='["Sales Invoice|SINV-1"]')
		with patch.object(frappe.db, "table_exists", side_effect=lambda name, *a: name != DOCTYPE_STATE):
			self.assertIsNone(purge.purge_in_transaction(company, blank_sample=True))
		self.commit()
		self.assertIsNone(
			frappe.db.sql(f"SELECT sample FROM `{SUMMARY_TABLE}` WHERE company = %s", (company,))[0][0]
		)

	def test_purge_in_the_middle_of_a_select_unit_leaves_no_candidate_row(self):
		"""A build that is selecting (candidates written, no summary yet) goes with its company; evidence stays blank."""
		company = self.company()
		self.seed_state(company, build_version=NEW, building_version=BUILDING)
		self.seed_candidates(company, BUILDING, rows=3)
		self.seed_candidates(company, NEW, rows=1)
		self.seed_summary(company, NEW, sample='["Sales Invoice|SINV-1"]')
		lifecycle.on_company_trash(frappe._dict(name=company))
		self.commit()
		self.run_row_jobs()
		self.assertEqual(_count(CANDIDATE_TABLE, company), 0)
		self.assertEqual(
			_count(SUMMARY_TABLE, company), 1
		)  # the old evidence stays; no row for the dead build
		self.assertEqual(_count(SUMMARY_TABLE, company, BUILDING), 0)
		self.assertIsNone(
			frappe.db.sql(f"SELECT sample FROM `{SUMMARY_TABLE}` WHERE company = %s", (company,))[0][0]
		)

	def test_sitewide_job_blanks_every_sample_even_without_a_state(self):
		"""m1: a site-wide Transaction Deletion clears the samples of companies that have no Index State."""
		stateless, with_state = self.company(), self.company()
		self.full(with_state)
		for name in (stateless, with_state):
			self.seed_summary(name, NEW, sample='["Sales Invoice|SINV-1"]')
		self.assertTrue(purge.has_summary_samples())
		purge.purge_sitewide_job()
		for name in (stateless, with_state):
			self.assertIsNone(
				frappe.db.sql(f"SELECT sample FROM `{SUMMARY_TABLE}` WHERE company = %s", (name,))[0][0], name
			)
			self.assertEqual(_count(SUMMARY_TABLE, name), 1)  # the evidence row stays
		self.assertFalse(purge.has_summary_samples())

	def test_sitewide_record_queues_the_job_for_samples_alone(self):
		own = self.company()
		self.full(own)
		self.seed_summary(self.company(), NEW, sample='["Sales Invoice|SINV-1"]')
		with (
			patch.object(lifecycle, "_is_site_wide", return_value=True),
			patch.object(purge, "has_other_states", return_value=False),
		):
			lifecycle.on_deletion_record(_doc(own), "on_submit")
		self.commit()
		self.assertEqual(
			len([c for c in self.enqueue.call_args_list if c.args[0] == purge_sitewide_method()]), 1
		)

	def test_sitewide_job_rolls_back_when_the_final_blank_out_fails(self):
		"""The blank-out of every sample is part of the job: its failure is rolled back and raised like a company's."""
		self.full(self.company())
		events, real_rollback = [], frappe.db.rollback

		def failing_blank():
			events.append("blank")
			raise RuntimeError("blank failed")

		def rollback(*args, **kwargs):
			events.append("rollback")
			return real_rollback(*args, **kwargs)

		with (
			patch.object(purge, "blank_all_summary_samples", failing_blank),
			patch.object(frappe.db, "rollback", rollback),
		):
			with self.assertRaises(RuntimeError):
				purge.purge_sitewide_job()
		self.assertEqual(events[-2:], ["blank", "rollback"])

	def test_sitewide_job_without_the_tables(self):
		with patch.object(frappe.db, "table_exists", return_value=False):
			self.assertEqual(purge.purge_sitewide_job(), 0)
			self.assertEqual(purge.blank_all_summary_samples(), 0)
			self.assertFalse(purge.has_summary_samples())


class NewTablesCase(LifecycleBase):
	"""The open candidate rows go with their company; the Build Summary rows (the hold of the company) stay."""

	def test_purge_deletes_candidates_keeps_summaries(self):
		company = self.company()
		self.full(company)
		self.seed_candidates(company, NEW, rows=3)
		self.seed_candidates(company, OLD, rows=2)
		self.seed_summary(company, NEW, sample='["Sales Invoice|SINV-1"]')
		lifecycle.on_company_trash(frappe._dict(name=company))
		self.commit()
		self.run_row_jobs()
		self.assertEqual(
			(_count(CANDIDATE_TABLE, company, NEW), _count(CANDIDATE_TABLE, company, OLD)), (0, 0)
		)
		self.assertEqual(_count(SUMMARY_TABLE, company), 1)  # kept (C2-DEP-1)
		sample, verdict = frappe.db.sql(
			f"SELECT sample, verdict FROM `{SUMMARY_TABLE}` WHERE company = %s", (company,)
		)[0]
		self.assertFalse(sample)  # blanked: it is the one column that holds voucher names
		self.assertEqual(verdict, "clean")

	def test_a_company_created_again_under_its_name_inherits_the_hold(self):
		"""The Build Summary rows are keyed by the company name and outlive the company: a company created again
		under the same name starts held, and its next build is the one check build. A rename frees the new name."""
		company, renamed = self.company(), self.company()
		self.full(company)
		self.seed_summary(company, NEW, verdict="miss", mode="on")
		self.assertEqual(open_selector.hold_reason(company), "canary_miss")
		lifecycle.on_company_trash(frappe._dict(name=company))
		self.commit()
		self.run_row_jobs()
		self.assertEqual(
			open_selector.hold_reason(company), "canary_miss"
		)  # a company created again inherits it
		lifecycle.on_company_rename(frappe._dict(name=renamed), old=company, new=renamed)
		self.commit()
		self.assertIsNone(open_selector.hold_reason(renamed))  # the new name has no rows

	def test_purge_blanks_only_its_own_companys_sample(self):
		company, other = self.company(), self.company()
		self.full(company)
		self.full(other)
		for name in (company, other):
			self.seed_summary(name, NEW, sample='["Sales Invoice|SINV-1"]')
		lifecycle.on_company_trash(frappe._dict(name=company))
		self.commit()
		self.assertTrue(
			frappe.db.sql(f"SELECT sample FROM `{SUMMARY_TABLE}` WHERE company = %s", (other,))[0][0]
		)

	def test_drop_old_summaries(self):
		old, recent = self.company(), self.company()
		self.seed_summary(old, NEW, age_days=SUMMARY_KEEP_DAYS + 1)
		self.seed_summary(recent, NEW, age_days=SUMMARY_KEEP_DAYS - 1)
		self.assertGreaterEqual(purge.drop_old_summaries(), 1)
		self.assertEqual((_count(SUMMARY_TABLE, old), _count(SUMMARY_TABLE, recent)), (0, 1))

	def test_drop_old_summaries_ages_a_row_without_flipped_at_by_creation(self):
		old, recent = self.company(), self.company()
		for company, age in ((old, SUMMARY_KEEP_DAYS + 1), (recent, SUMMARY_KEEP_DAYS - 1)):
			self.seed_summary(company, NEW)
			frappe.db.sql(
				f"UPDATE `{SUMMARY_TABLE}` SET flipped_at = NULL, creation = %s WHERE company = %s",
				(add_days(now_datetime(), -age), company),
			)
		frappe.db.commit()
		self.assertGreaterEqual(purge.drop_old_summaries(), 1)
		self.assertEqual((_count(SUMMARY_TABLE, old), _count(SUMMARY_TABLE, recent)), (0, 1))

	def test_drop_old_summaries_without_the_table_is_a_noop(self):
		with patch.object(frappe.db, "table_exists", return_value=False):
			self.assertEqual(purge.drop_old_summaries(), 0)

	def read_open(self, sql: str, company: str):
		"""A read in the open transaction: no rollback first, so an uncommitted change shows."""
		return frappe.db.sql(sql, (company,))[0][0]

	def test_blank_all_summary_samples_rolls_back_the_chunk_that_fails_to_commit(self):
		company = self.company()
		self.seed_summary(company, NEW, sample='["Sales Invoice|SINV-1"]')
		with (
			patch.object(purge, "DELETE_CHUNK", 10_000),
			patch.object(frappe.db, "commit", side_effect=OSError("lost connection")),
		):
			with self.assertRaises(OSError):
				purge.blank_all_summary_samples()
		self.assertTrue(
			self.read_open(f"SELECT sample FROM `{SUMMARY_TABLE}` WHERE company = %s", company),
			"the UPDATE of the failed chunk must be rolled back",
		)

	def test_drop_old_summaries_rolls_back_the_chunk_that_fails_to_commit(self):
		company = self.company()
		self.seed_summary(company, NEW, age_days=SUMMARY_KEEP_DAYS + 1)
		with (
			patch.object(purge, "DELETE_CHUNK", 10_000),
			patch.object(frappe.db, "commit", side_effect=OSError("lost connection")),
		):
			with self.assertRaises(OSError):
				purge.drop_old_summaries()
		self.assertEqual(
			self.read_open(f"SELECT COUNT(*) FROM `{SUMMARY_TABLE}` WHERE company = %s", company),
			1,
			"the DELETE of the failed chunk must be rolled back",
		)

	def park_foreign_aged_summaries(self, *own: str) -> None:
		"""Make every aged Build Summary row of another company stop matching the age predicate of the purge.

		`drop_old_summaries` rolls back first and commits per chunk, so a change made in the test's open
		transaction would be lost and a deleted foreign row would stay deleted. The rows are therefore re-dated by
		`flipped_at` in a committed write, and the cleanup puts each original value back (also a NULL).
		"""
		summary = frappe.qb.DocType(DOCTYPE_BUILD_SUMMARY)
		cutoff = now_datetime() - timedelta(days=SUMMARY_KEEP_DAYS)
		aged = (
			frappe.qb.from_(summary)
			.select(summary.name, summary.flipped_at)
			.where((Coalesce(summary.flipped_at, summary.creation) < cutoff) & summary.company.notin(own))
			.run()
		)

		def restore():
			frappe.db.rollback()
			for name, flipped_at in aged:
				frappe.qb.update(summary).set(summary.flipped_at, flipped_at).where(
					summary.name == name
				).run()
			frappe.db.commit()

		self.addCleanup(restore)
		for name, _ in aged:
			frappe.qb.update(summary).set(summary.flipped_at, now_datetime()).where(
				summary.name == name
			).run()
		frappe.db.commit()

	def test_the_chunk_jobs_keep_what_an_earlier_chunk_committed(self):
		"""A failure in chunk 2 undoes chunk 2 only: chunk 1 is committed and stays."""
		first, second = self.company(), self.company()
		for company in (first, second):
			self.seed_summary(company, NEW, age_days=SUMMARY_KEEP_DAYS + 1)
		# A chunk of 1 takes any aged row of the site: only these two may match, or chunk 1 can be a foreign row.
		self.park_foreign_aged_summaries(first, second)
		real, calls = frappe.db.commit, []

		def commit_once():
			calls.append(1)
			if len(calls) > 1:
				raise OSError("lost connection")
			real()

		with patch.object(purge, "DELETE_CHUNK", 1), patch.object(frappe.db, "commit", commit_once):
			with self.assertRaises(OSError):
				purge.drop_old_summaries()
		counts = [
			self.read_open(f"SELECT COUNT(*) FROM `{SUMMARY_TABLE}` WHERE company = %s", name)
			for name in (first, second)
		]
		self.assertEqual(sorted(counts), [0, 1])  # the chunk that committed is gone, the other one is back


class JanitorWiringCase(LifecycleBase):
	def test_janitor_job_runs_the_company_then_the_orphan_sweep(self):
		order = MagicMock()
		order.company.return_value = 4
		order.sweep.return_value = 3
		with (
			patch.object(rebuild, "janitor_company", order.company),
			patch.object(rebuild, "sweep_orphans", order.sweep),
			patch.object(purge.metrics, "flush_alerts", order.flush),
		):
			self.assertEqual(purge.janitor_job("Co"), 7)
		self.assertEqual([entry[0] for entry in order.mock_calls], ["company", "sweep", "flush"])
		order.company.assert_called_once()
		self.assertEqual(order.company.call_args.args, ("Co",))
		self.assertIs(order.company.call_args.kwargs["requeue"], order.sweep.call_args.kwargs["requeue"])

	def test_janitor_job_resumes_a_dead_rebuild_first(self):
		"""A janitor run restarts a dead rebuild chain of a company that has a building build."""
		order = MagicMock()
		order.company.return_value = 1
		order.sweep.return_value = 2
		building = SimpleNamespace(building_version=9)
		with (
			patch.object(switches, "jobs_allowed", return_value=True),
			patch.object(purge.state, "get", return_value=building),
			patch.object(rebuild, "resume_if_dead", order.resume),
			patch.object(rebuild, "janitor_company", order.company),
			patch.object(rebuild, "sweep_orphans", order.sweep),
			patch.object(purge.metrics, "flush_alerts", order.flush),
		):
			purge.janitor_job("Co")
		self.assertEqual([entry[0] for entry in order.mock_calls], ["resume", "company", "sweep", "flush"])
		order.resume.assert_called_once_with("Co", building)

	def test_janitor_keeps_deleting_with_the_job_gate_closed(self):
		with (
			patch.object(switches, "jobs_allowed", return_value=False),
			patch.object(purge.state, "get", return_value=SimpleNamespace(building_version=9)),
			patch.object(rebuild, "resume_if_dead") as resume,
			patch.object(rebuild, "janitor_company", return_value=4) as company,
			patch.object(rebuild, "sweep_orphans", return_value=3) as sweep,
		):
			self.assertEqual(purge.janitor_job("Co"), 7)
		resume.assert_not_called()
		company.assert_called_once()
		sweep.assert_called_once()

	def test_janitor_job_does_not_resume_without_a_building_build(self):
		for row in (None, SimpleNamespace(building_version=0)):
			with (
				patch.object(purge.state, "get", return_value=row),
				patch.object(rebuild, "resume_if_dead") as resume,
				patch.object(rebuild, "janitor_company", return_value=0),
				patch.object(rebuild, "sweep_orphans", return_value=0),
			):
				purge.janitor_job("Co")
			resume.assert_not_called()

	def test_flip_queues_the_janitor_after_its_commit(self):
		order = MagicMock()
		flip = rebuild_flip._Flip.__new__(rebuild_flip._Flip)
		flip.lock, flip.row = SimpleNamespace(assert_held=order.held), SimpleNamespace(company="Co")
		flip.checkpoint = {}
		with (
			patch.object(flip, "_fields", return_value={"x": 1}),
			patch.object(
				flip, "_summarize"
			),  # the summary step has its own tests; this one is about the janitor order
			patch.object(rebuild_flip.state, "save", order.save),
			patch.object(frappe.db, "commit", order.commit),
			patch.object(rebuild_flip.jobs, "enqueue_janitor", order.janitor),
		):
			flip.run()
		self.assertEqual([entry[0] for entry in order.mock_calls], ["save", "held", "commit", "janitor"])
		order.janitor.assert_called_once_with("Co")

	def test_a_failed_flip_queues_no_janitor(self):
		flip = rebuild_flip._Flip.__new__(rebuild_flip._Flip)
		flip.lock = SimpleNamespace(assert_held=MagicMock(side_effect=RuntimeError("lost")))
		flip.row = SimpleNamespace(company="Co")
		with (
			patch.object(flip, "_fields", return_value={}),
			patch.object(flip, "_summarize"),
			patch.object(rebuild_flip.state, "save"),
			patch.object(frappe.db, "commit") as commit,
			patch.object(rebuild_flip.jobs, "enqueue_janitor") as janitor,
			self.assertRaises(RuntimeError),
		):
			flip.run()
		commit.assert_not_called()
		janitor.assert_not_called()


# --- helpers that need the test classes' names --------------------------------------------------


def purge_sitewide_method() -> str:
	return jobs.METHODS["purge_sitewide"]


def _remaining_in_txn(company: str) -> dict:
	"""The counts of `_remaining` inside the open transaction (no rollback: the purge is not committed)."""
	found = {
		table: frappe.db.sql(f"SELECT COUNT(*) FROM `{table}` WHERE company = %s", (company,))[0][0]
		for table in ALL_TABLES
	}
	found[STATE_TABLE] = frappe.db.sql(f"SELECT COUNT(*) FROM `{STATE_TABLE}` WHERE name = %s", (company,))[
		0
	][0]
	return found


def _spawn(work):
	"""Fork a child that runs `work()` on a connection of its own; the parent reads the result with `_join`."""
	read_fd, write_fd = os.pipe()
	pid = os.fork()
	if pid == 0:
		code = 1
		try:
			os.close(read_fd)
			payload = acceptance._child_run(work, True)
			with os.fdopen(write_fd, "w") as pipe:
				pipe.write(json.dumps(payload["work"], default=str))
			code = 0
		except BaseException:
			traceback.print_exc()
		finally:
			os._exit(code)
	os.close(write_fd)
	return pid, read_fd


def _join(pid: int, read_fd: int) -> dict:
	with os.fdopen(read_fd) as pipe:
		data = pipe.read()
	_, status = os.waitpid(pid, 0)
	if status != 0 or not data:
		raise RuntimeError(f"the child failed (wait status {status})")
	return json.loads(data)
