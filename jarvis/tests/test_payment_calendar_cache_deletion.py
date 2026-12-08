"""Payment Calendar S4b B9: the Transaction Deletion Record guard (review-B7 MINOR-1, review-B9 M1).

ERPNext sets the status of a Transaction Deletion Record with `db_set`, and `db_set` runs `on_change`
(frappe/model/document.py `db_set`), so `lifecycle.on_deletion_record` purges on Queued, Running and Completed:
`TestMainPath` proves that with a real `db_set`. Two more rules close the edges:

* the refresh preflight refuses while a record is Queued or Running (`deletion_running`, no failure count). A
  record blocks only its own company when every row of its list deletes by the `company` field. A row that
  deletes by any other field (empty, NULL, `represents_company`) makes the record site-wide: it blocks every
  company and purges every company that has a cache head (the own company in the caller's transaction, the
  others by one deduplicated job after the commit). Without the To Delete table (ERPNext 16.0-16.3) every
  record is site-wide;
* the tick, `cache.purge_after_deletion`, is a BACKSTOP: it purges a company once when a submitted Completed
  record is newer than its current generation (a lost purge job, a record completed while the hooks were not
  installed, a build that finished after the event). `TestPurgeAfterCompleted` inserts rows by SQL, so it
  proves the backstop only. It follows the same company rule as the preflight;
* `TestRealTransactionDeletion` runs a real ERPNext record inline (`process_in_single_transaction=1`). It never
  commits and removes what it made by name.

Run ONLY on the test site:
    bench --site test_jarvis run-tests --module jarvis.tests.test_payment_calendar_cache_deletion
"""

from datetime import timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, call, patch

import frappe
from frappe.utils import background_jobs
from rq.timeouts import JobTimeoutException

from jarvis.payment_calendar import (
	cache,
	cache_alerts,
	cache_refresh,
	cache_state,
	cache_store,
	lifecycle,
	read_log,
)
from jarvis.tests import test_payment_calendar_cache_status as status_tests
from jarvis.tests import test_payment_calendar_cache_tick as tick_tests
from jarvis.tests.test_payment_calendar_cache_store import GENERATION, HEAD, _sql, site_offset_s

TDR = "Transaction Deletion Record"
TO_DELETE = "Transaction Deletion Record To Delete"
DETAILS = "Transaction Deletion Record Details"
ITEM = "Transaction Deletion Record Item"
OTHER = "PCAL-B9-OTHER"
# `insert(company=NULL)` writes SQL NULL.
NULL = object()
# The three kinds of row that make a record site-wide, as (To Delete rows, Details rows).
SITE_WIDE = {
	"empty field": ([("Note", "")], []),
	"NULL field": ([("Note", None)], []),
	"represents_company": ([("Sales Invoice", "represents_company")], []),
	"only a Details row": ([("Sales Invoice", "company")], [("Sales Invoice", "represents_company")]),
	"a Details row with NULL": ([("Sales Invoice", "company")], [("Sales Invoice", None)]),
}


class DeletionCase(status_tests.StableCase):
	NAME = "PCAL-B9-TDR-2"

	def setUp(self):
		super().setUp()
		self.addCleanup(self.drop)
		self.drop()

	def drop(self):
		frappe.db.rollback()
		frappe.db.delete(TDR, {"name": ["like", "PCAL-B9-TDR-%"]})
		for child in (TO_DELETE, DETAILS):
			frappe.db.delete(child, {"parent": ["like", "PCAL-B9-TDR-%"]})
		frappe.db.commit()

	def insert(
		self,
		status,
		*,
		company=None,
		seconds_ago=0,
		name=None,
		docstatus=1,
		to_delete=(),
		details=(),
	):
		"""A record stamped in SITE time, as Frappe stamps it (the database clock is another zone).

		`to_delete` is a list of (DocType, company field) and `details` a list of (DocType, docfield name);
		a field of None is stored as NULL. `company=NULL` stores a NULL company.
		"""
		offset = site_offset_s()
		name = name or self.NAME
		stored = None if company is NULL else self.company if company is None else company
		_sql(
			f"INSERT INTO `tab{TDR}` (name, creation, modified, modified_by, owner, docstatus, company, status) "
			"VALUES (%s, now(6) + interval %s second, now(6) + interval %s second - interval %s second, "
			"'Administrator', 'Administrator', %s, %s, %s)",
			(name, offset, offset, seconds_ago, docstatus, stored, status),
		)
		for table, field, rows in (
			(TO_DELETE, "company_field", to_delete),
			(DETAILS, "docfield_name", details),
		):
			for idx, (doctype, value) in enumerate(rows, 1):
				_sql(
					f"INSERT INTO `tab{table}` (name, creation, modified, modified_by, owner, docstatus, idx, "
					f"parent, parentfield, parenttype, doctype_name, {field}) "
					"VALUES (%s, now(6), now(6), 'Administrator', 'Administrator', 0, %s, %s, %s, %s, %s, %s)",
					(
						f"{name}-{table[-6:].strip()}-{idx}",
						idx,
						name,
						"doctypes_to_delete" if table == TO_DELETE else "doctypes",
						TDR,
						doctype,
						value,
					),
				)
		frappe.db.commit()

	def other_head(self, company=OTHER, *, side="Receivable", age=600):
		"""A committed Head and a current Generation of another company (no `claim`: it needs a real Company)."""
		generation = frappe.db.get_next_sequence_val(GENERATION)
		_sql(
			f"INSERT INTO `tab{GENERATION}` (name, creation, modified, company, side, state, as_of, deadline) "
			"VALUES (%s, now(6), now(6), %s, %s, 'current', now(6) - interval %s second, now(6))",
			(generation, company, side, age),
		)
		_sql(
			f"INSERT INTO `tab{HEAD}` (name, creation, modified, company, side, current_generation) "
			"VALUES (%s, now(6), now(6), %s, %s, %s)",
			(cache_store.head_name(company, side), company, side, generation),
		)
		frappe.db.commit()

	def states(self):
		"""{company: (purge_epoch, current_generation)}, read without a rollback (a test may hold an open transaction)."""
		rows = _sql(f"SELECT company, purge_epoch, current_generation FROM `tab{HEAD}` ORDER BY company")
		return {company: (epoch, generation) for company, epoch, generation in rows}

	def tdr_doc(self, status="Running", *, company=None, to_delete=(), details=()):
		"""An unsaved record for the doc event."""
		return frappe.get_doc(
			{
				"doctype": TDR,
				"name": "PCAL-B9-TDR-DOC",
				"company": self.company if company is None else company,
				"status": status,
				"doctypes_to_delete": [{"doctype_name": d, "company_field": f} for d, f in to_delete],
				"doctypes": [{"doctype_name": d, "docfield_name": f} for d, f in details],
			}
		)

	def run_after_commit(self):
		"""Run the after-commit callbacks of the cache only (the ones this code added), never a foreign one."""
		callbacks = frappe.db.after_commit
		own = [
			f
			for f in callbacks._functions
			if getattr(f, "__module__", "") in (lifecycle.__name__, cache_store.__name__)
		]
		callbacks.reset()
		for callback in own:
			callback()

	def fire(self, doc, method="on_change"):
		lifecycle.on_deletion_record(doc, method)

	def job(self, queued):
		"""Run the site-wide job function with the arguments of one queued call."""
		return lifecycle.run_sitewide_purge(digest=queued.kwargs["digest"])

	def sitewide_calls(self):
		return [c for c in self.enqueue.call_args_list if c.args and c.args[0] == lifecycle.SITEWIDE_METHOD]

	def insert_in_zone(self, offset: int, seconds_ago: int):
		"""A Completed record stamped by a site whose clock is `offset` seconds ahead of the database."""
		stamp = _sql("select now(6)")[0][0] + timedelta(seconds=offset - seconds_ago)
		_sql(
			f"INSERT INTO `tab{TDR}` (name, creation, modified, modified_by, owner, docstatus, company, status) "
			"VALUES (%s, %s, %s, 'Administrator', 'Administrator', 1, %s, 'Completed')",
			(self.NAME, stamp, stamp, self.company),
		)
		frappe.db.commit()

	def in_zone(self, offset: int):
		"""Make `frappe.utils.now_datetime` read as a site whose zone is `offset` seconds from the database's."""
		return patch(
			"frappe.utils.now_datetime",
			side_effect=lambda: _sql("select now(6)")[0][0] + timedelta(seconds=offset),
		)

	def epoch(self):
		return self.head().purge_epoch


class TestPreflightRefuses(DeletionCase):
	def test_a_queued_or_running_record_is_a_running_deletion(self):
		for status, expected in (
			("Queued", True),
			("Running", True),
			("Completed", False),
			("Failed", False),
		):
			with self.subTest(status=status):
				self.drop()
				self.insert(status)
				self.assertEqual(cache_refresh._tdr_running(self.company), expected)

	def test_the_static_skip_names_it_deletion_running(self):
		self.insert("Running")
		with patch.object(cache_refresh, "_scheduler_inactive", return_value=False):
			self.assertEqual(cache_refresh._static_skip(self.company), "deletion_running")

	def test_a_completed_record_does_not_block_the_refresh(self):
		self.insert("Completed")
		with patch.object(cache_refresh, "_scheduler_inactive", return_value=False):
			self.assertIsNone(cache_refresh._static_skip(self.company))


class TestMainPath(DeletionCase):
	"""A real `db_set` on a real record reaches `lifecycle.on_deletion_record` (the doc event of hooks.py)."""

	def record(self, status="Running"):
		self.insert(status)
		return frappe.get_doc(TDR, self.NAME)

	def epoch(self):
		return _sql(f"select max(purge_epoch) from `tab{HEAD}` where company=%s", (self.company,))[0][0]

	def test_db_set_completed_purges_the_company_through_the_doc_event(self):
		self.make_head(age=600)
		doc = self.record()
		before = self.epoch()
		doc.db_set("status", "Completed")
		self.assertEqual(self.epoch(), before + 1)
		self.assertEqual({row[0] for row in _sql(f"select state from `tab{GENERATION}`")}, {"purged"})
		frappe.db.rollback()

	def test_db_set_running_purges_too(self):
		self.make_head(age=600)
		doc = self.record("Queued")
		before = self.epoch()
		doc.db_set("status", "Running")
		self.assertEqual(self.epoch(), before + 1)
		frappe.db.rollback()

	def test_db_set_failed_purges_nothing(self):
		self.make_head(age=600)
		doc = self.record()
		before = self.epoch()
		doc.db_set("status", "Failed")
		self.assertEqual(self.epoch(), before)
		frappe.db.rollback()

	def test_the_handler_is_called_with_the_company(self):
		doc = self.record()
		with patch.object(cache_store, "purge_company") as purge:
			doc.db_set("status", "Completed")
		purge.assert_called_once_with(self.company)
		frappe.db.rollback()


class TestPurgeAcrossZones(DeletionCase):
	"""The record's `modified` is site time and the generation's `as_of` is database time: one clock for both."""

	# The generation is 600 s old. A record completed 300 s ago is newer; one completed 900 s ago is older.
	def purged(self, offset: int, seconds_ago: int) -> bool:
		self.make_head(age=600)
		before = self.epoch()
		self.insert_in_zone(offset, seconds_ago)
		with self.in_zone(offset):
			cache.purge_after_deletion()
		return self.epoch() == before + 1

	def test_a_site_ahead_of_the_database_keeps_the_generation_for_an_older_record(self):
		self.assertFalse(self.purged(5 * 3600 + 1800, 900))

	def test_a_site_ahead_of_the_database_purges_for_a_newer_record(self):
		self.assertTrue(self.purged(5 * 3600 + 1800, 300))

	def test_a_site_behind_the_database_purges_for_a_newer_record(self):
		self.assertTrue(self.purged(-3 * 3600, 300))

	def test_a_site_behind_the_database_keeps_the_generation_for_an_older_record(self):
		self.assertFalse(self.purged(-3 * 3600, 900))

	def test_one_clock_for_site_and_database_still_works(self):
		self.assertTrue(self.purged(0, 300))


class TestPurgeAfterCompleted(DeletionCase):
	def test_a_record_completed_after_the_build_purges_the_company_once(self):
		self.make_head(age=600)
		before = self.epoch()
		self.insert("Completed")
		cache.purge_after_deletion()
		head = self.head()
		self.assertEqual((head.purge_epoch, head.current_generation), (before + 1, None))
		states = {row[0] for row in _sql(f"select state from `tab{GENERATION}`")}
		self.assertEqual(states, {"purged"})
		cache.purge_after_deletion()
		self.assertEqual(self.epoch(), before + 1)

	def test_the_purge_job_is_queued_after_the_commit(self):
		self.make_head(age=600)
		self.insert("Completed")
		self.enqueue.reset_mock()
		cache.purge_after_deletion()
		self.assertEqual(self.enqueue.call_args.args, (cache_store.PURGE_METHOD,))

	def test_a_record_older_than_the_generation_changes_nothing(self):
		self.make_head(age=60)
		before = self.epoch()
		self.insert("Completed", seconds_ago=600)
		cache.purge_after_deletion()
		self.assertEqual(self.epoch(), before)
		self.assertIsNotNone(self.head().current_generation)

	def test_a_queued_or_running_record_is_left_to_the_doc_event(self):
		self.make_head(age=600)
		before = self.epoch()
		for status in ("Queued", "Running", "Failed", "Cancelled"):
			self.drop()
			self.insert(status)
			cache.purge_after_deletion()
		self.assertEqual(self.epoch(), before)

	def test_a_draft_or_cancelled_record_never_purges(self):
		self.make_head(age=600)
		before = self.epoch()
		for docstatus in (0, 2):
			with self.subTest(docstatus=docstatus):
				self.drop()
				self.insert("Completed", docstatus=docstatus)
				cache.purge_after_deletion()
				self.assertEqual(self.epoch(), before)
		self.assertIsNotNone(self.head().current_generation)

	def test_a_record_of_another_company_changes_nothing(self):
		self.make_head(age=600)
		before = self.epoch()
		self.insert("Completed", company="PCAL-B9-OTHER")
		cache.purge_after_deletion()
		self.assertEqual(self.epoch(), before)

	def test_a_company_with_no_current_generation_is_not_bumped_again(self):
		self.make_head(age=600)
		_sql(f"update `tab{HEAD}` set current_generation=NULL")
		frappe.db.commit()
		before = self.epoch()
		self.insert("Completed")
		cache.purge_after_deletion()
		self.assertEqual(self.epoch(), before)

	def test_a_database_error_rolls_back_and_propagates(self):
		self.make_head(age=600)
		self.insert("Completed")

		def bump_then_fail(company):
			cache_store.bump_epoch(company)
			raise frappe.QueryDeadlockError

		with (
			patch.object(cache_store, "purge_company", side_effect=bump_then_fail),
			patch.object(frappe.db, "rollback", wraps=frappe.db.rollback) as rolled,
			self.assertRaises(frappe.QueryDeadlockError),
		):
			cache.purge_after_deletion()
		rolled.assert_called()


class TestTickCallsIt(DeletionCase):
	def setUp(self):
		super().setUp()
		self.start(patch.object(cache_alerts, "alerts"))

	def test_the_tick_purges_after_a_completed_record(self):
		self.make_head(age=600)
		before = self.epoch()
		self.insert("Completed")
		cache.tick()
		self.assertEqual(self.epoch(), before + 1)

	def test_an_error_in_it_does_not_stop_the_enqueues_of_the_tick(self):
		self.make_head(age=3000)
		with patch.object(cache, "purge_after_deletion", side_effect=ValueError(self.company)):
			cache.tick()
		self.assertTrue(self.enqueue.called)

	def test_with_the_switch_off_the_tick_does_not_look_at_records(self):
		self.settings = cache_state.CacheSettings("off", (), False)
		with patch.object(cache, "purge_after_deletion") as purge:
			cache.tick()
		purge.assert_not_called()


# ---------------------------------------------------------------------------------- the company rule (D-1..D-3)


class TestPreflightPerCompany(DeletionCase):
	"""D-1: a record blocks its own company, or every company when a row deletes by a field other than `company`."""

	def blocked(self, company=None):
		return cache_refresh._tdr_running(company or self.company)

	def test_a_record_of_another_company_whose_rows_all_use_company_does_not_block(self):
		for status in ("Queued", "Running"):
			with self.subTest(status=status):
				self.drop()
				self.insert(
					status,
					company=OTHER,
					to_delete=[("Sales Invoice", "company"), ("Task", "company")],
					details=[("Sales Invoice", "company")],
				)
				self.assertFalse(self.blocked())
				self.assertTrue(self.blocked(OTHER))

	def test_a_record_of_this_company_blocks(self):
		for status in ("Queued", "Running"):
			with self.subTest(status=status):
				self.drop()
				self.insert(status, to_delete=[("Task", "company")])
				self.assertTrue(self.blocked())

	def test_a_record_with_no_company_blocks_every_company(self):
		for label, company in (("NULL", NULL), ("empty", "")):
			with self.subTest(company=label):
				self.drop()
				self.insert("Queued", company=company, to_delete=[("Task", "company")])
				self.assertTrue(self.blocked())

	def test_a_row_that_deletes_by_another_field_blocks_every_company(self):
		for label, (to_delete, details) in SITE_WIDE.items():
			for status in ("Queued", "Running"):
				with self.subTest(kind=label, status=status):
					self.drop()
					self.insert(status, company=OTHER, to_delete=to_delete, details=details)
					self.assertTrue(self.blocked())

	def test_one_row_with_another_field_among_company_rows_blocks(self):
		self.insert(
			"Running",
			company=OTHER,
			to_delete=[("Task", "company"), ("Sales Invoice", "company"), ("Customer", "represents_company")],
		)
		self.assertTrue(self.blocked())

	def test_a_record_that_is_not_queued_or_running_blocks_nothing(self):
		for label, (to_delete, details) in SITE_WIDE.items():
			for status, docstatus in (("Completed", 1), ("Failed", 1), ("Cancelled", 2), ("", 0)):
				with self.subTest(kind=label, status=status):
					self.drop()
					self.insert(
						status, company=OTHER, docstatus=docstatus, to_delete=to_delete, details=details
					)
					self.assertFalse(self.blocked())

	def test_an_error_in_the_query_blocks_and_a_deadline_passes_through(self):
		with patch.object(cache_store, "_has_to_delete_table", return_value=True):
			with patch.object(frappe.db, "sql", side_effect=RuntimeError):
				self.assertTrue(self.blocked())
			with patch.object(frappe.db, "sql", side_effect=TimeoutError), self.assertRaises(TimeoutError):
				self.blocked()

	def test_without_the_to_delete_table_any_queued_or_running_record_blocks(self):
		with patch.object(cache_store, "_has_to_delete_table", return_value=False):
			self.insert("Queued", company=OTHER, to_delete=[("Task", "company")])
			self.assertTrue(self.blocked())
			self.drop()
			self.insert("Completed", company=OTHER)
			self.assertFalse(self.blocked())
			self.drop()
			self.insert("Running", company=OTHER)
			sql = MagicMock(side_effect=AssertionError("no To Delete query without the table"))
			with patch.object(frappe.db, "sql", sql):
				self.assertTrue(self.blocked())


class TestTickPerCompany(DeletionCase):
	"""D-3: the backstop purges the record's company, or every company with a head for a site-wide record."""

	def setUp(self):
		super().setUp()
		self.make_head(age=600)
		self.other_head()

	def untouched(self):
		return {self.company: (0, True), OTHER: (0, True)}

	def summary(self):
		return {c: (epoch, generation is not None) for c, (epoch, generation) in self.states().items()}

	def test_a_company_record_purges_only_its_company(self):
		self.insert("Completed", company=OTHER, to_delete=[("Task", "company")])
		cache.purge_after_deletion()
		self.assertEqual(self.summary(), {self.company: (0, True), OTHER: (1, False)})

	def test_a_site_wide_record_purges_every_company_once(self):
		for label, (to_delete, details) in SITE_WIDE.items():
			with self.subTest(kind=label):
				self.drop()
				self._purge_everything()
				self.make_head(age=600)
				self.other_head()
				self.insert("Completed", company="PCAL-B9-THIRD", to_delete=to_delete, details=details)
				cache.purge_after_deletion()
				self.assertEqual(self.summary(), {self.company: (1, False), OTHER: (1, False)})
				cache.purge_after_deletion()
				self.assertEqual(self.summary(), {self.company: (1, False), OTHER: (1, False)})

	def test_a_record_with_no_company_purges_every_company(self):
		for label, company in (("NULL", NULL), ("empty", "")):
			with self.subTest(company=label):
				self.drop()
				self._purge_everything()
				self.make_head(age=600)
				self.other_head()
				self.insert("Completed", company=company, to_delete=[("Task", "company")])
				cache.purge_after_deletion()
				self.assertEqual(self.summary(), {self.company: (1, False), OTHER: (1, False)})

	def test_a_site_wide_record_older_than_the_generations_changes_nothing(self):
		self.insert("Completed", company="PCAL-B9-THIRD", seconds_ago=3600, to_delete=[("Note", "")])
		cache.purge_after_deletion()
		self.assertEqual(self.summary(), self.untouched())

	def test_a_site_wide_record_that_is_not_completed_changes_nothing(self):
		"""Only a site-wide or empty-company row shows an OR group that is not in brackets (the status term is lost)."""
		for label, (to_delete, details) in SITE_WIDE.items():
			for status, docstatus in (
				("Queued", 1),
				("Running", 1),
				("Cancelled", 2),
				("", 0),
				("Failed", 1),
			):
				with self.subTest(kind=label, status=status):
					self.drop()
					self.insert(
						status, company=OTHER, docstatus=docstatus, to_delete=to_delete, details=details
					)
					cache.purge_after_deletion()
					self.assertEqual(self.summary(), self.untouched())
		for label, company in (("NULL", NULL), ("empty", "")):
			for status, docstatus in (("Queued", 1), ("Cancelled", 2), ("", 0)):
				with self.subTest(company=label, status=status):
					self.drop()
					self.insert(status, company=company, docstatus=docstatus)
					cache.purge_after_deletion()
					self.assertEqual(self.summary(), self.untouched())

	def test_a_completed_but_draft_site_wide_record_changes_nothing(self):
		self.insert("Completed", company=OTHER, docstatus=0, to_delete=[("Note", "")])
		cache.purge_after_deletion()
		self.assertEqual(self.summary(), self.untouched())

	def test_without_the_to_delete_table_a_completed_record_purges_every_company(self):
		with patch.object(cache_store, "_has_to_delete_table", return_value=False):
			self.insert("Completed", company="PCAL-B9-THIRD", to_delete=[("Task", "company")])
			cache.purge_after_deletion()
		self.assertEqual(self.summary(), {self.company: (1, False), OTHER: (1, False)})

	def test_without_the_to_delete_table_a_record_that_is_not_completed_changes_nothing(self):
		with patch.object(cache_store, "_has_to_delete_table", return_value=False):
			for status, docstatus in (("Queued", 1), ("Running", 1), ("Cancelled", 2), ("", 0)):
				with self.subTest(status=status):
					self.drop()
					self.insert(status, company=OTHER, docstatus=docstatus)
					cache.purge_after_deletion()
					self.assertEqual(self.summary(), self.untouched())


class TestHasToDeleteTable(TestCase):
	"""`cache_store._has_to_delete_table`: Frappe's per-site answer, no memo of its own, a deadline passes."""

	def test_it_asks_frappe_for_the_table(self):
		with patch.object(frappe.db, "table_exists", return_value=True) as exists:
			self.assertTrue(cache_store._has_to_delete_table())
		exists.assert_called_once_with("Transaction Deletion Record To Delete")

	def test_an_error_gives_false_for_that_call_only(self):
		with patch.object(frappe.db, "table_exists", side_effect=[RuntimeError, True, False]):
			self.assertFalse(cache_store._has_to_delete_table())
			self.assertTrue(cache_store._has_to_delete_table())
			self.assertFalse(cache_store._has_to_delete_table())

	def test_a_deadline_passes_through(self):
		for error in (TimeoutError, JobTimeoutException):
			with self.subTest(error=error.__name__):
				with patch.object(frappe.db, "table_exists", side_effect=error), self.assertRaises(error):
					cache_store._has_to_delete_table()

	def test_two_sites_in_one_process_get_their_own_answers(self):
		def answer(doctype):
			return frappe.local.site == "has-table.test"

		with patch.object(frappe.db, "table_exists", side_effect=answer):
			with patch.object(frappe.local, "site", "has-table.test"):
				self.assertTrue(cache_store._has_to_delete_table())
			with patch.object(frappe.local, "site", "old-erpnext.test"):
				self.assertFalse(cache_store._has_to_delete_table())
			with patch.object(frappe.local, "site", "has-table.test"):
				self.assertTrue(cache_store._has_to_delete_table())


# ----------------------------------------------------------------------- the doc event (D-2) and the job


class SiteWideCase(DeletionCase):
	"""The doc event with real heads. Nothing here commits: `frappe.db.commit` is a mock (it is also the spy)."""

	def setUp(self):
		super().setUp()
		self.make_head(age=600)
		self.other_head(OTHER)
		self.commit = self.start(patch.object(frappe.db, "commit"))
		self.addCleanup(frappe.db.rollback)


class TestSiteWideDocEvent(SiteWideCase):
	def test_a_site_wide_record_purges_its_company_now_and_queues_one_job_after_the_commit(self):
		for label, (to_delete, details) in SITE_WIDE.items():
			with self.subTest(kind=label):
				frappe.db.rollback()
				self.enqueue.reset_mock()
				doc = self.tdr_doc("Running", to_delete=to_delete, details=details)
				with patch.object(cache_store, "bump_epoch", wraps=cache_store.bump_epoch) as bump:
					self.fire(doc)
					self.fire(doc)
				# Only the own company, in the caller's transaction: no lock on the heads of another company (AC-13).
				self.assertEqual([c.args for c in bump.call_args_list], [(self.company,)] * 2)
				self.assertEqual(self.sitewide_calls(), [])
				self.run_after_commit()
				calls = self.sitewide_calls()
				self.assertEqual(len(calls), 2, "one call for each event; the queue deduplicates")
				for queued in calls:
					self.assertEqual(
						queued.kwargs["job_id"], f"pcal-cache-purge-sitewide:{read_log.SITE_DIGEST}"
					)
					self.assertIs(queued.kwargs["deduplicate"], True)
					self.assertNotIn("enqueue_after_commit", queued.kwargs)
					self.assertEqual(queued.kwargs["queue"], "long")
					self.assertNotIn(self.company, str(queued))
				self.assertIsNotNone(self.states()[OTHER][1], "no other company before the job")
				self.assertEqual(self.states()[self.company][1], None)

	def test_the_job_purges_every_other_head_once_in_name_order_with_a_commit_after_each(self):
		self.other_head("PCAL-B9-OTHER-B")
		self.other_head("PCAL-B9-OTHER-A", side="Payable")
		self.other_head("PCAL-B9-OTHER-A", side="Receivable")
		self.fire(self.tdr_doc("Running", to_delete=[("Note", "")]))
		self.run_after_commit()
		queued = self.sitewide_calls()[0]
		manager = MagicMock()
		with (
			patch.object(cache_store, "purge_company", wraps=cache_store.purge_company) as purge,
			patch.object(frappe.db, "commit", manager.commit),
		):
			manager.attach_mock(purge, "purge")
			self.job(queued)
		self.assertEqual(
			manager.mock_calls,
			[
				entry
				for company in ("PCAL-B9-OTHER", "PCAL-B9-OTHER-A", "PCAL-B9-OTHER-B")
				for entry in (call.purge(company), call.commit())
			],
		)
		states = self.states()
		for company in ("PCAL-B9-OTHER", "PCAL-B9-OTHER-A", "PCAL-B9-OTHER-B"):
			self.assertEqual(states[company][1], None, company)
		self.assertNotIn("PCAL-B9-NO-HEAD", states)

	def test_a_company_record_purges_its_company_and_queues_no_job(self):
		for to_delete in ([], [("Task", "company")], [("Task", "company"), ("Sales Invoice", "company")]):
			with self.subTest(rows=len(to_delete)):
				frappe.db.rollback()
				self.enqueue.reset_mock()
				with patch.object(cache_store, "purge_company", wraps=cache_store.purge_company) as purge:
					self.fire(self.tdr_doc("Running", to_delete=to_delete))
				purge.assert_called_once_with(self.company)
				self.run_after_commit()
				self.assertEqual(self.sitewide_calls(), [])

	def test_a_record_with_no_company_purges_every_company_by_the_job(self):
		self.fire(self.tdr_doc("Running", company="", to_delete=[("Task", "company")]))
		self.run_after_commit()
		self.assertEqual(len(self.sitewide_calls()), 1)
		self.assertIsNone(self.sitewide_calls()[0].kwargs["digest"])
		self.job(self.sitewide_calls()[0])
		self.assertEqual({c: g for c, (_, g) in self.states().items()}, {self.company: None, OTHER: None})

	def test_a_record_that_is_not_in_a_purge_status_does_nothing(self):
		self.fire(self.tdr_doc("Failed", to_delete=[("Note", "")]))
		self.run_after_commit()
		self.assertEqual(self.sitewide_calls(), [])
		self.assertTrue(all(generation is not None for _, generation in self.states().values()))

	def test_the_submit_event_is_site_wide_too(self):
		self.fire(self.tdr_doc("", to_delete=[("Note", "")]), "on_submit")
		self.run_after_commit()
		self.assertEqual(len(self.sitewide_calls()), 1)

	def test_without_the_to_delete_field_in_the_meta_the_record_is_site_wide(self):
		real = frappe.get_meta
		meta = SimpleNamespace(has_field=lambda field: field != "doctypes_to_delete")

		def get_meta(doctype, *args, **kwargs):
			return meta if doctype == TDR else real(doctype, *args, **kwargs)

		doc = self.tdr_doc("Running")
		with patch.object(frappe, "get_meta", get_meta):
			with patch.object(cache_store, "bump_epoch", wraps=cache_store.bump_epoch) as bump:
				self.fire(doc)
		self.assertEqual([c.args for c in bump.call_args_list], [(self.company,)])
		self.run_after_commit()
		self.assertEqual(len(self.sitewide_calls()), 1)
		self.job(self.sitewide_calls()[0])
		self.assertTrue(all(generation is None for _, generation in self.states().values()))

	def test_two_events_in_one_transaction_push_one_job_at_the_commit(self):
		"""AC-14: the deduplication runs when the callback runs, so the real `frappe.enqueue` must see the first push."""
		pushed = []

		class Queue:
			count = 0

			def enqueue_call(self, *args, **kwargs):
				pushed.append(kwargs["job_id"])
				return object()

		def get_job(job_id):
			if background_jobs.create_job_id(job_id) not in pushed:
				return None
			return SimpleNamespace(
				id=job_id,
				get_status=lambda refresh=False: background_jobs.JobStatus.QUEUED,
				delete=lambda: None,
			)

		doc = self.tdr_doc("Running", to_delete=[("Note", "")])
		self.fire(doc)
		self.fire(doc)
		with (
			patch.object(frappe, "enqueue", background_jobs.enqueue),
			patch.object(background_jobs, "get_queue", return_value=Queue()),
			patch.object(background_jobs, "get_job", get_job),
		):
			self.run_after_commit()
		sitewide = [job_id for job_id in pushed if "pcal-cache-purge-sitewide" in job_id]
		self.assertEqual(len(sitewide), 1, pushed)

	def test_a_job_that_was_lost_leaves_the_tick_to_purge_after_completion(self):
		self.fire(self.tdr_doc("Running", to_delete=[("Note", "")]))
		self.assertIsNotNone(self.states()[OTHER][1])
		self.insert("Completed", company="PCAL-B9-THIRD", to_delete=[("Note", "")])
		self.commit.reset_mock()
		cache.purge_after_deletion()
		self.assertIsNone(self.states()[OTHER][1])


class TestSiteWideSwitchOff(SiteWideCase):
	def setUp(self):
		super().setUp()
		self.settings = cache_state.CacheSettings("off", (), False)

	def test_the_doc_event_queues_nothing_and_reads_no_head(self):
		with (
			patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql,
			patch.object(cache_store, "purge_company") as purge,
		):
			self.fire(self.tdr_doc("Running", to_delete=[("Note", "")]))
			self.run_after_commit()
		purge.assert_not_called()
		self.assertEqual(self.sitewide_calls(), [])
		self.assertEqual([c for c in sql.call_args_list if HEAD in str(c.args[0])], [])
		self.assertEqual([c for c in sql.call_args_list if TDR in str(c.args[0])], [])

	def test_a_job_that_starts_after_the_switch_went_off_reads_no_head_and_purges_nothing(self):
		with (
			patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql,
			patch.object(cache_store, "purge_company") as purge,
		):
			lifecycle.run_sitewide_purge(digest=None)
		purge.assert_not_called()
		self.assertEqual([c for c in sql.call_args_list if HEAD in str(c.args[0])], [])
		self.commit.assert_not_called()

	def test_the_tick_does_not_look_at_the_deletion_tables(self):
		with patch.object(cache_alerts, "alerts"), patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			cache.tick()
		self.assertEqual([c for c in sql.call_args_list if TDR in str(c.args[0])], [])


# ------------------------------------------------------------------- the same rule, with a real ERPNext record


class TestRealTransactionDeletion(DeletionCase):
	"""T-10: a real record through submit and the real task chain, inline (`process_in_single_transaction=1`).

	It never commits: `frappe.db.commit` is a mock for the whole body (the heads are made before the patch), the
	test reads the heads with `_sql` (no rollback), and it ends with `frappe.db.rollback()`. What it makes is removed
	by name: the record, its child rows and the Redis keys of its DocTypes.
	"""

	def setUp(self):
		super().setUp()
		blocking = frappe.db.get_all(
			TDR, filters={"status": ("in", ["Queued", "Running"]), "docstatus": 1}, pluck="name"
		)
		if blocking:
			self.fail(
				f"A Queued or Running Transaction Deletion Record exists that this test did not make: {blocking}"
			)
		self.make_head(age=600)
		self.other_head()
		self.before = self.states()
		self.commit = self.start(patch.object(frappe.db, "commit"))

	def remove(self, name):
		frappe.db.rollback()
		for child in (TO_DELETE, DETAILS, ITEM):
			frappe.db.delete(child, {"parent": name})
		frappe.db.delete(TDR, {"name": name})
		for doctype in ("Note", "Task"):
			key = f"deletion_running_doctype:{doctype}"
			if frappe.cache.get_value(key) == name:
				frappe.cache.delete_value(key)

	def run_record(self, rows):
		frappe.set_user("Administrator")
		doc = frappe.get_doc(
			{
				"doctype": TDR,
				"company": self.company,
				"process_in_single_transaction": 1,
				"doctypes_to_delete": [
					{"doctype_name": doctype, "company_field": field, "document_count": 0}
					for doctype, field in rows
				],
			}
		)
		doc.insert()
		self.addCleanup(self.commit_after_remove, doc.name)
		doc.submit()
		return doc.name

	def commit_after_remove(self, name):
		# Runs after the patch of `frappe.db.commit` is stopped (cleanups run last in, first out).
		self.remove(name)
		frappe.db.commit()

	def status(self, name):
		return _sql(f"SELECT status FROM `tab{TDR}` WHERE name=%s", (name,))[0][0]

	def test_a_row_with_an_empty_field_purges_this_company_now_and_every_other_by_the_job(self):
		name = self.run_record([("Note", "")])
		self.assertEqual(self.status(name), "Completed")
		states = self.states()
		self.assertGreater(states[self.company][0], self.before[self.company][0])
		self.assertIsNone(states[self.company][1])
		self.assertEqual(states[OTHER], self.before[OTHER], "no other company in the caller's transaction")
		self.enqueue.reset_mock()
		self.run_after_commit()
		calls = self.sitewide_calls()
		self.assertTrue(calls)
		for queued in calls:
			self.assertEqual(queued.kwargs["job_id"], f"pcal-cache-purge-sitewide:{read_log.SITE_DIGEST}")
			self.assertIs(queued.kwargs["deduplicate"], True)
			self.assertNotIn("enqueue_after_commit", queued.kwargs)
		self.job(calls[0])
		states = self.states()
		self.assertGreater(states[OTHER][0], self.before[OTHER][0])
		self.assertIsNone(states[OTHER][1])
		self.commit.reset_mock()
		cache.purge_after_deletion()
		self.commit.assert_not_called()

	def test_a_row_that_uses_company_purges_only_this_company(self):
		name = self.run_record([("Task", "company")])
		self.assertEqual(self.status(name), "Completed")
		states = self.states()
		self.assertGreater(states[self.company][0], self.before[self.company][0])
		self.assertIsNone(states[self.company][1])
		self.assertEqual(states[OTHER], self.before[OTHER])
		self.enqueue.reset_mock()
		self.run_after_commit()
		self.assertEqual(self.sitewide_calls(), [])
		self.assertEqual(self.states()[OTHER], self.before[OTHER])
		self.commit.reset_mock()
		cache.purge_after_deletion()
		self.commit.assert_not_called()
		self.assertEqual(self.states()[OTHER], self.before[OTHER])
