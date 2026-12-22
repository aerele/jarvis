"""R1a-AC30: Index State and Book Month of the open-item index (G-1, G-1a, E-o, I-3, A5, A8).

Rows that must be seen by the lock's own connection are committed and deleted by prefix in `tearDownClass`.
Book Month and invoice rows of `months_of` stay in the test's transaction and roll back.
"""

import threading
from datetime import date, datetime, timedelta
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe

from jarvis.payment_calendar.open_index import book_month, state
from jarvis.payment_calendar.open_index.constants import (
	DOCTYPE_BOOK_MONTH,
	DOCTYPE_STATE,
	INDEX_FORMAT,
	OVERLAP,
	SEEN_SET_MAX_BYTES,
)
from jarvis.payment_calendar.open_index.lock import LockLost, writer_lock

PREFIX = "_JPC2_"
STATE_TABLE = f"tab{DOCTYPE_STATE}"
MONTH_TABLE = f"tab{DOCTYPE_BOOK_MONTH}"
NOW = datetime(2026, 12, 5, 12, 0, 0)
_REAL_COMPANY_EXISTS = state.company_exists  # the setUp of the cases below replaces it


def _company() -> str:
	return f"{PREFIX}{uuid4().hex[:12]}"


def _seeded() -> str:
	"""A committed Index State row, so the lock's own connection can fence on it."""
	company = _company()
	state.create(company)
	frappe.db.commit()
	return company


def _fresh(company: str, columns: str):
	frappe.db.rollback()  # a new snapshot: other connections committed
	return frappe.db.sql(f"SELECT {columns} FROM `{STATE_TABLE}` WHERE name = %s", (company,))[0]


def _bump_epoch_elsewhere(company: str) -> None:
	"""Another process takes a new grant: the epoch rises on a connection of its own."""
	connection = frappe.db.get_connection()
	try:
		with connection.cursor() as cursor:
			cursor.execute(
				f"UPDATE `{STATE_TABLE}` SET writer_epoch = writer_epoch + 1 WHERE name = %s", (company,)
			)
		connection.commit()
	finally:
		connection.close()


class StateCase(TestCase):
	@classmethod
	def tearDownClass(cls):
		frappe.db.rollback()
		frappe.db.sql(f"DELETE FROM `{STATE_TABLE}` WHERE name LIKE %s", (f"{PREFIX}%",))
		frappe.db.sql(f"DELETE FROM `{MONTH_TABLE}` WHERE company LIKE %s", (f"{PREFIX}%",))
		frappe.db.commit()

	def setUp(self):
		# The companies of these tests are made up: only the guard tests below ask whether a Company exists.
		patcher = patch.object(state, "company_exists", return_value=True)
		patcher.start()
		self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.db.rollback()

	# --- create / get -------------------------------------------------------------------------------

	def test_create_sets_defaults(self):
		company = _seeded()
		row = state.get(company)
		self.assertEqual(row.company, company)
		self.assertEqual(row.index_format, INDEX_FORMAT)
		self.assertEqual(row.build_version, 0)
		self.assertEqual(row.building_version, 0)
		self.assertEqual(row.window_set, 0)
		self.assertEqual(row.writer_epoch, 0)
		self.assertTrue(row.cache_token)
		self.assertEqual(row.system_timezone, state.system_timezone())
		self.assertIsNone(state.get(f"{PREFIX}missing"))

	def test_create_idempotent_under_race(self):
		"""A second create while the first is uncommitted waits, then changes nothing."""
		company = _company()
		self.assertTrue(state.create(company))  # uncommitted: the row is locked
		token = state.get(company).cache_token
		site = frappe.local.site
		outcome = {}

		def other_process():
			frappe.init(site)
			frappe.connect()
			try:
				outcome["created"] = state.create(company)
				frappe.db.commit()
			finally:
				frappe.destroy()

		worker = threading.Thread(target=other_process)
		worker.start()
		worker.join(0.5)
		self.assertTrue(worker.is_alive(), "the second create must wait for the first")
		frappe.db.commit()
		worker.join(10)
		self.assertFalse(worker.is_alive())
		self.assertEqual(outcome, {"created": False})
		self.assertEqual(state.get(company).cache_token, token)
		self.assertFalse(state.create(company))

	def test_state_get_never_selects_star(self):
		company = _seeded()
		queries = []
		real = frappe.db.sql

		def spy(query, *args, **kwargs):
			queries.append(str(query))
			return real(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", side_effect=spy):
			state.get(company)
		self.assertEqual(len(queries), 1)
		self.assertNotIn("*", queries[0])
		self.assertNotIn("seen_set", queries[0])
		self.assertIn("ple_wm", queries[0])

	def test_get_seen_reads_seen_set_only(self):
		company = _seeded()
		queries = []
		real = frappe.db.sql

		def spy(query, *args, **kwargs):
			queries.append(str(query))
			return real(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", side_effect=spy):
			seen = state.get_seen(company)
		self.assertEqual(len(queries), 1)
		self.assertIn("seen_set", queries[0])
		self.assertNotIn("ple_wm", queries[0])
		self.assertTrue(seen.dropped)  # a new row has no seen-set yet

	# --- fencing (A5) -------------------------------------------------------------------------------

	def test_begin_write_returns_state_with_epoch(self):
		company = _seeded()
		with writer_lock(company) as lock:
			row = state.begin_write(lock)
			self.assertEqual(row.writer_epoch, lock.epoch)
			self.assertEqual(row.company, company)

	def test_stale_epoch_aborts(self):
		company = _seeded()
		with writer_lock(company) as lock:
			_bump_epoch_elsewhere(company)
			with self.assertRaises(LockLost):
				state.begin_write(lock)

	def test_lost_lock_aborts_begin_write(self):
		company = _seeded()
		with writer_lock(company) as lock:
			frappe.db.sql(f"KILL {lock.connection_id}")
			with self.assertRaises(LockLost):
				state.begin_write(lock)

	def test_begin_write_without_row_aborts(self):
		company = _seeded()
		with writer_lock(company) as lock:
			frappe.db.sql(f"DELETE FROM `{STATE_TABLE}` WHERE name = %s", (company,))
			frappe.db.commit()
			with self.assertRaises(LockLost):
				state.begin_write(lock)

	def test_save_writes_fields_and_state(self):
		company = _seeded()
		with writer_lock(company) as lock:
			row = state.begin_write(lock)
			state.save(
				lock,
				row,
				{
					"ple_wm": NOW,
					"build_version": 77,
					"ple_cursor": {"run_from": "x", "value": 1, "name": "n"},
				},
			)
			frappe.db.commit()
		self.assertEqual(row.ple_wm, NOW)
		stored = state.get(company)
		self.assertEqual(stored.ple_wm, NOW)
		self.assertEqual(stored.build_version, 77)
		self.assertEqual(stored.ple_cursor, {"run_from": "x", "value": 1, "name": "n"})
		self.assertEqual(stored.writer_epoch, lock.epoch)  # a save never moves the epoch

	def test_save_same_values_twice_is_not_lost(self):
		"""MariaDB counts only changed rows: an identical save must still count as one."""
		company = _seeded()
		# Use stdlib mock because CI does not install freezegun.
		with writer_lock(company) as lock, patch.object(state, "now_datetime", return_value=NOW):
			row = state.begin_write(lock)
			state.save(lock, row, {"build_version": 5})
			state.save(lock, row, {"build_version": 5})
			state.save(lock, row, {})

	def test_save_zero_rows_aborts(self):
		company = _seeded()
		with writer_lock(company) as lock:
			row = state.begin_write(lock)
			frappe.db.rollback()
			_bump_epoch_elsewhere(company)
			with self.assertRaises(LockLost):
				state.save(lock, row, {"build_version": 9})
		self.assertEqual(state.get(company).build_version, 0)

	def test_save_never_recreates_a_purged_row(self):
		company = _seeded()
		with writer_lock(company) as lock:
			row = state.begin_write(lock)
			frappe.db.rollback()
			frappe.db.sql(f"DELETE FROM `{STATE_TABLE}` WHERE name = %s", (company,))
			frappe.db.commit()
			with self.assertRaises(LockLost):
				state.save(lock, row, {"build_version": 9})
		self.assertIsNone(state.get(company))

	def test_save_rejects_protected_and_unknown_columns(self):
		company = _seeded()
		with writer_lock(company) as lock:
			row = state.begin_write(lock)
			for bad in ("writer_epoch", "company", "creation", "no_such_column", "ple_wm = 1, x"):
				with self.assertRaises(ValueError, msg=bad):
					state.save(lock, row, {bad: 1})

	# --- seen-set (A8) ------------------------------------------------------------------------------

	def test_seen_set_roundtrip_and_prune(self):
		seen = state.SeenSet()
		seen.add("A", NOW - timedelta(hours=5))
		seen.add("B", NOW - timedelta(hours=2))
		seen.add("C", NOW)
		self.assertTrue(seen.contains("B", NOW - timedelta(hours=2)))
		seen.prune(NOW - timedelta(hours=2))  # the floor itself is kept
		self.assertEqual(len(seen), 2)
		self.assertFalse(seen.contains("A", NOW - timedelta(hours=5)))
		again = state.SeenSet.decode(seen.encode())
		self.assertTrue(again.contains("C", NOW))
		self.assertFalse(again.dropped)

	def test_seen_set_key_is_name_and_change(self):
		seen = state.SeenSet()
		seen.add("A", NOW)
		self.assertFalse(seen.contains("A", NOW + timedelta(microseconds=1)))
		self.assertFalse(seen.contains("B", NOW))

	def test_seen_set_byte_cap_drops_whole(self):
		company = _seeded()
		seen = state.SeenSet()
		for index in range(SEEN_SET_MAX_BYTES // 20):
			seen.add(f"ACC-PLE-{index:012d}", NOW)
		self.assertGreater(len(seen.encode().encode()), SEEN_SET_MAX_BYTES)
		queued = []
		with (
			writer_lock(company) as lock,
			patch.object(state.metrics, "queue_alert", side_effect=lambda *args: queued.append(args)),
		):
			row = state.begin_write(lock)
			state.save(lock, row, {"seen_set": seen})
			frappe.db.commit()
		self.assertTrue(seen.dropped)
		self.assertTrue(state.get_seen(company).dropped)
		self.assertEqual(len(queued), 1)
		self.assertEqual(queued[0][0], "seen_set_dropped")

	def test_seen_set_under_cap_is_stored_and_read(self):
		company = _seeded()
		seen = state.SeenSet()
		seen.add("ACC-PLE-1", NOW)
		with writer_lock(company) as lock:
			state.save(lock, state.begin_write(lock), {"seen_set": seen})
			frappe.db.commit()
		stored = state.get_seen(company)
		self.assertFalse(stored.dropped)
		self.assertTrue(stored.contains("ACC-PLE-1", NOW))

	def test_corrupt_seen_set_reads_as_dropped(self):
		self.assertTrue(state.SeenSet.decode("not json").dropped)
		self.assertTrue(state.SeenSet.decode(None).dropped)

	# --- unapplied (I-3) ----------------------------------------------------------------------------

	def _row(self, name, change):
		return frappe._dict(name=name, change=change)

	def test_unapplied_above_wm(self):
		row = state.IndexState(ple_wm=NOW)
		rows = [self._row("new", NOW + timedelta(microseconds=1)), self._row("at", NOW)]
		seen = state.SeenSet()
		seen.add("at", NOW)
		self.assertEqual([r.name for r in state.unapplied(row, seen, rows)], ["new"])

	def test_unapplied_in_overlap_not_seen(self):
		row = state.IndexState(ple_wm=NOW)
		floor = NOW - OVERLAP
		seen = state.SeenSet()
		seen.add("seen", NOW - timedelta(hours=1))
		rows = [
			self._row("seen", NOW - timedelta(hours=1)),
			self._row("late", NOW - timedelta(hours=1)),
			self._row("at_floor", floor),
			self._row("below_floor", floor - timedelta(microseconds=1)),
		]
		names = [r.name for r in state.unapplied(row, seen, rows)]
		self.assertEqual(names, ["late", "at_floor"])

	def test_unapplied_when_dropped(self):
		row = state.IndexState(ple_wm=NOW)
		rows = [
			self._row("in_overlap", NOW - timedelta(hours=1)),
			self._row("new", NOW + timedelta(seconds=1)),
		]
		names = [r.name for r in state.unapplied(row, state.SeenSet.dropped_set(), rows)]
		self.assertEqual(names, ["new"])

	def test_unapplied_without_watermark_is_everything(self):
		rows = [self._row("a", NOW)]
		self.assertEqual(len(state.unapplied(state.IndexState(), state.SeenSet(), rows)), 1)

	# --- guards, stamps, precision ------------------------------------------------------------------

	def test_create_refuses_a_company_that_does_not_exist(self):
		"""SEC-m3: no orphan state after the company is gone."""
		company = _company()
		with patch.object(state, "company_exists", _REAL_COMPANY_EXISTS):
			self.assertFalse(state.create(company))
		self.assertIsNone(state.get(company))

	def test_company_exists_asks_for_the_company_document(self):
		with patch.object(frappe.db, "exists", return_value="Acme") as exists:
			self.assertTrue(_REAL_COMPANY_EXISTS("Acme"))
		exists.assert_called_once_with("Company", "Acme")
		with patch.object(frappe.db, "exists", return_value=None):
			self.assertFalse(_REAL_COMPANY_EXISTS("Acme"))
		self.assertFalse(_REAL_COMPANY_EXISTS(""))

	def test_rows_are_stamped_administrator_whoever_asks(self):
		"""SEC-m1: a job runs as the user whose action queued it; the row never names that user."""
		company = _company()
		with patch.dict(frappe.session, {"user": "someone@example.com"}):
			state.create(company)
		frappe.db.commit()
		owner = _fresh(company, "owner, modified_by")
		self.assertEqual(tuple(owner), (state.STAMP_USER, state.STAMP_USER))
		self.assertEqual(state.STAMP_USER, "Administrator")

	def test_create_stores_the_precisions(self):
		company = _company()
		with patch.object(state, "precisions", return_value="2,3"):
			state.create(company)
		self.assertEqual(state.get(company).precisions, "2,3")

	def test_precisions_pair_comes_from_the_build_rule(self):
		with patch(
			"jarvis.payment_calendar.open_index.voucher_build.precisions", return_value=(2, 3)
		) as rule:
			self.assertEqual(state.precisions("Acme"), "2,3")
		rule.assert_called_once_with("Acme")

	# --- rebuild / reconcile decisions --------------------------------------------------------------

	def _built(self, **values):
		base = {
			"index_format": INDEX_FORMAT,
			"system_timezone": state.system_timezone(),
			"build_version": 5,
			"building_version": 0,
		}
		return state.IndexState(**{**base, **values})

	def test_needs_rebuild_on_format_change(self):
		self.assertFalse(state.needs_rebuild(self._built(), NOW))
		self.assertTrue(state.needs_rebuild(self._built(index_format="pcal-index-0"), NOW))
		self.assertEqual(state.rebuild_reason(self._built(index_format="pcal-index-0")), "format")

	def test_needs_rebuild_on_timezone_change(self):
		row = self._built(system_timezone="Asia/Kolkata")
		with patch.object(state, "system_timezone", return_value="Europe/Berlin"):
			self.assertTrue(state.needs_rebuild(row, NOW))
			self.assertEqual(state.rebuild_reason(row), "timezone")

	def test_needs_rebuild_on_precision_change(self):
		"""EDG-m4: the open or share precision moved: term shares and rounding are stale."""
		row = self._built(company="Acme", precisions="2,2")
		with patch.object(state, "precisions", return_value="2,2"):
			self.assertIsNone(state.rebuild_reason(row))
		with patch.object(state, "precisions", return_value="2,3"):
			self.assertEqual(state.rebuild_reason(row), "precision")
			self.assertTrue(state.needs_rebuild(row, NOW))
		with patch.object(state, "precisions", return_value="3,2"):
			self.assertEqual(state.rebuild_reason(row), "precision")

	def test_no_precision_reason_without_a_stored_pair(self):
		with patch.object(state, "precisions", return_value="9,9"):
			self.assertIsNone(state.rebuild_reason(self._built(company="Acme", precisions=None)))
			self.assertIsNone(
				state.rebuild_reason(self._built(precisions="2,2"))
			)  # no company: nothing to ask

	def test_needs_rebuild_first_fill_only_without_any_build(self):
		self.assertEqual(state.rebuild_reason(self._built(build_version=0)), "first_fill")
		self.assertIsNone(state.rebuild_reason(self._built(build_version=0, building_version=9)))
		self.assertFalse(state.needs_rebuild(self._built(build_version=0, building_version=9), NOW))

	def test_reconcile_due_at_6h(self):
		fresh_full = NOW - timedelta(hours=1)
		due = lambda age: state.reconcile_due(  # noqa: E731
			self._built(last_full_reconcile_at=fresh_full, last_reconcile_at=NOW - age), NOW
		)
		self.assertEqual(due(timedelta(hours=6) - timedelta(microseconds=1)), "none")
		self.assertEqual(due(timedelta(hours=6)), "partial")
		self.assertEqual(due(timedelta(hours=7)), "partial")

	def test_full_due_at_24h(self):
		recent = NOW - timedelta(minutes=5)
		due = lambda full: state.reconcile_due(  # noqa: E731
			self._built(last_full_reconcile_at=full, last_reconcile_at=recent), NOW
		)
		self.assertEqual(due(NOW - timedelta(hours=24) + timedelta(microseconds=1)), "none")
		self.assertEqual(due(NOW - timedelta(hours=24)), "full")
		self.assertEqual(due(None), "full")

	def test_a_due_mark_clears_its_own_stamp_only(self):
		"""The partial mark blanks the overview; the full mark leaves `last_reconcile_at` (and so the overview) alone."""
		for mark, cleared, kept in (
			(state.mark_reconcile_due, "last_reconcile_at", "last_full_reconcile_at"),
			(state.mark_full_reconcile_due, "last_full_reconcile_at", "last_reconcile_at"),
		):
			with self.subTest(mark=mark.__name__):
				company = _seeded()
				stamp = (datetime.now() - timedelta(hours=1)).replace(microsecond=0)
				frappe.db.sql(
					f"UPDATE `{STATE_TABLE}` SET last_reconcile_at = %s, last_full_reconcile_at = %s WHERE name = %s",
					(stamp, stamp, company),
				)
				frappe.db.commit()
				mark(company)
				values = dict(
					zip(
						("last_reconcile_at", "last_full_reconcile_at"),
						_fresh(company, "last_reconcile_at, last_full_reconcile_at"),
						strict=True,
					)
				)
				self.assertIsNone(values[cleared])
				self.assertEqual(values[kept], stamp)

	def test_build_version_nonzero(self):
		with patch.object(state.secrets, "randbits", side_effect=[0, 0, 1234]) as randbits:
			self.assertEqual(state.new_build_version(), 1234)
		randbits.assert_called_with(62)
		for _ in range(50):
			version = state.new_build_version()
			self.assertTrue(0 < version < 2**62)


class BookMonthCase(TestCase):
	@classmethod
	def tearDownClass(cls):
		frappe.db.rollback()
		frappe.db.sql(f"DELETE FROM `{STATE_TABLE}` WHERE name LIKE %s", (f"{PREFIX}%",))
		frappe.db.sql(f"DELETE FROM `{MONTH_TABLE}` WHERE company LIKE %s", (f"{PREFIX}%",))
		frappe.db.commit()

	def setUp(self):
		# The companies of these tests are made up: only the guard tests below ask whether a Company exists.
		patcher = patch.object(state, "company_exists", return_value=True)
		patcher.start()
		self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.db.rollback()

	def _generation(self, company, month):
		rows = frappe.db.sql(
			f"SELECT generation, invoice_wm, cache_token FROM `{MONTH_TABLE}` WHERE company = %s AND month = %s",
			(company, month),
		)
		return rows[0] if rows else None

	def test_bump_before_begin_write_refused(self):
		company = _seeded()
		with self.assertRaises(RuntimeError):
			book_month.bump(company, {date(2026, 12, 1)}, NOW, "tok")
		self.assertIsNone(self._generation(company, date(2026, 12, 1)))

	def test_bump_creates_then_raises_generation(self):
		company = _seeded()
		months = {date(2026, 11, 1), date(2026, 12, 1)}
		with writer_lock(company) as lock:
			state.begin_write(lock)
			book_month.bump(company, months, NOW, "tok1")
			self.assertEqual(self._generation(company, date(2026, 12, 1)), (1, NOW, "tok1"))
			book_month.bump(company, {date(2026, 12, 1)}, NOW + timedelta(hours=1), "tok2")
			self.assertEqual(
				self._generation(company, date(2026, 12, 1)), (2, NOW + timedelta(hours=1), "tok2")
			)
			self.assertEqual(self._generation(company, date(2026, 11, 1))[0], 1)
			frappe.db.commit()

	def test_bump_stamps_administrator(self):
		company = _seeded()
		with writer_lock(company) as lock, patch.dict(frappe.session, {"user": "someone@example.com"}):
			state.begin_write(lock)
			book_month.bump(company, {date(2026, 12, 1)}, NOW, "tok")
			frappe.db.commit()
		rows = frappe.db.sql(f"SELECT owner, modified_by FROM `{MONTH_TABLE}` WHERE company = %s", (company,))
		self.assertEqual(rows, (("Administrator", "Administrator"),))

	def test_bump_of_no_months_writes_nothing(self):
		company = _seeded()
		with writer_lock(company) as lock:
			state.begin_write(lock)
			book_month.bump(company, set(), NOW, "tok")
		self.assertEqual(
			frappe.db.sql(f"SELECT COUNT(*) FROM `{MONTH_TABLE}` WHERE company = %s", (company,))[0][0], 0
		)

	def test_fence_ends_with_the_transaction(self):
		company = _seeded()
		with writer_lock(company) as lock:
			state.begin_write(lock)
			frappe.db.commit()
			with self.assertRaises(RuntimeError):
				book_month.bump(company, {date(2026, 12, 1)}, NOW, "tok")
			state.begin_write(lock)
			frappe.db.rollback()
			with self.assertRaises(RuntimeError):
				book_month.bump(company, {date(2026, 12, 1)}, NOW, "tok")

	def test_fence_is_per_company(self):
		first, second = _seeded(), _seeded()
		with writer_lock(first) as lock:
			state.begin_write(lock)
			with self.assertRaises(RuntimeError):
				book_month.bump(second, {date(2026, 12, 1)}, NOW, "tok")

	def test_bump_rolls_back_with_watermark(self):
		company = _seeded()
		with writer_lock(company) as lock:
			row = state.begin_write(lock)
			book_month.bump(company, {date(2026, 12, 1)}, NOW, "tok")
			state.save(lock, row, {"invoice_wm": NOW})
			frappe.db.rollback()
		self.assertIsNone(self._generation(company, date(2026, 12, 1)))
		self.assertIsNone(state.get(company).invoice_wm)

	def test_months_of_includes_cancelled(self):
		company = _company()
		self._invoice(
			company,
			"SI-A",
			"Sales Invoice",
			date(2026, 10, 20),
			date(2026, 12, 5),
			1,
			[date(2026, 11, 30), date(2027, 1, 15)],
		)
		self._invoice(company, "SI-B", "Sales Invoice", date(2026, 3, 2), date(2026, 3, 2), 2, [])
		self._invoice(company, "SI-C", "Sales Invoice", date(2026, 2, 2), date(2026, 2, 2), 0, [])
		self._invoice(f"{company}x", "SI-D", "Sales Invoice", date(2025, 1, 2), date(2025, 1, 2), 1, [])
		self._invoice(
			company, "PI-A", "Purchase Invoice", date(2025, 6, 9), date(2025, 7, 9), 1, [date(2025, 8, 9)]
		)
		keys = [
			("Sales Invoice", f"{PREFIX}SI-A"),
			("Sales Invoice", f"{PREFIX}SI-B"),
			("Sales Invoice", f"{PREFIX}SI-C"),  # draft: no ledger rows, no months
			("Sales Invoice", f"{PREFIX}SI-D"),  # another company
			("Purchase Invoice", f"{PREFIX}PI-A"),
			("Journal Entry", "JV-1"),  # not an invoice
			("Sales Invoice", f"{PREFIX}SI-MISSING"),
		]
		self.assertEqual(
			book_month.months_of(company, keys),
			{
				date(2026, 10, 1),
				date(2026, 11, 1),
				date(2026, 12, 1),
				date(2027, 1, 1),
				date(2026, 3, 1),
				date(2025, 6, 1),
				date(2025, 7, 1),
				date(2025, 8, 1),
			},
		)
		self.assertEqual(book_month.months_of(company, []), set())

	def test_months_of_chunks_long_key_lists(self):
		company = _company()
		self._invoice(company, "SI-A", "Sales Invoice", date(2026, 10, 20), date(2026, 10, 25), 1, [])
		keys = [("Sales Invoice", f"SI-NONE-{i}") for i in range(2500)] + [("Sales Invoice", f"{PREFIX}SI-A")]
		self.assertEqual(book_month.months_of(company, keys), {date(2026, 10, 1)})

	def _invoice(self, company, name, doctype, posting, due, docstatus, term_dues):
		name = f"{PREFIX}{name}"
		stamp = NOW
		frappe.db.sql(
			f"INSERT INTO `tab{doctype}` (name, company, posting_date, due_date, docstatus, creation, modified) "
			"VALUES (%s, %s, %s, %s, %s, %s, %s)",
			(name, company, posting, due, docstatus, stamp, stamp),
		)
		for idx, term_due in enumerate(term_dues, start=1):
			frappe.db.sql(
				"INSERT INTO `tabPayment Schedule` (name, parent, parenttype, parentfield, idx, due_date, creation, modified) "
				"VALUES (%s, %s, %s, 'payment_schedule', %s, %s, %s, %s)",
				(f"{name}-{idx}", name, doctype, idx, term_due, stamp, stamp),
			)
