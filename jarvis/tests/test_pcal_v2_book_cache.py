# PLAN-QUESTION: The frozen store signature has no snapshot. Pass the generation
# returned by generation_for before SQL. None means there is no current build.
# PLAN-QUESTION: A month/basis key has no side. The value holds days grouped by side.
# PLAN-QUESTION: B10 owns enqueue and live fallback. Test their inputs at the cache
# boundary. B9 owns the page state when a cache hit has no last_delta_at.
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe
from freezegun import freeze_time
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from jarvis.payment_calendar.open_index import book_month, metrics, state
from jarvis.payment_calendar.open_index.constants import DOCTYPE_BOOK_MONTH, DOCTYPE_STATE
from jarvis.payment_calendar.open_index.lock import writer_lock
from jarvis.payment_calendar.v2 import book_cache, constants, formats, keys, states
from jarvis.payment_calendar.v2.month_book import BookSums
from jarvis.payment_calendar.v2.open_reads import OpenSnapshot

_MONTH = "2026-12"
_FIRST_DAY = date(2026, 12, 1)
_BASIS = "posting"
_TOKEN = "test-token"
_FP = "test-settings"
_NOW = datetime(2026, 12, 6, 12)
_TICK = timedelta(microseconds=1)


class TestPcalV2BookCache(TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.company = f"_JPC2_{uuid4().hex[:12]}"
		cls.other = f"_JPC2_{uuid4().hex[:12]}"

	def setUp(self):
		formats.clear()
		metrics._reset_queue()
		self.addCleanup(metrics._reset_queue)
		self.addCleanup(self._clear_company, self.company)
		self.addCleanup(self._clear_company, self.other)
		clock = freeze_time(_NOW)
		clock.start()
		self.addCleanup(clock.stop)
		self.fingerprint = patch.object(formats, "settings_fp", return_value=_FP)
		self.fingerprint.start()
		self.addCleanup(self.fingerprint.stop)

	def test_fixture_imports_resolve(self):
		from jarvis.tests.pcal_v2_open_fixtures import OpenFixtures

		self.assertTrue(callable(OpenFixtures.open_build))

	def test_result_computed_before_bump_never_ready(self):
		from jarvis.tests.pcal_v2_open_fixtures import OpenFixtures

		fx = OpenFixtures(self.company)
		self.addCleanup(self._clear_company, fx.company)
		self.addCleanup(self._clean_fixture, fx)
		fx.open_build()
		frappe.db.commit()
		current = state.get(fx.company)
		snap = OpenSnapshot(fx.company, current, state.SeenSet.dropped_set(), _NOW.date())
		token = current.cache_token
		before = book_cache.generation_for(fx.company, snap, _MONTH)
		self.assertEqual(before, 0)
		computed = self._value()

		def bump():
			with writer_lock(fx.company) as lock:
				current = state.begin_write(lock)
				book_month.bump(fx.company, {_FIRST_DAY}, _NOW, token)
				state.save(lock, current, {"invoice_wm": _NOW})
				frappe.db.commit()

		with ThreadPoolExecutor(max_workers=1) as pool:
			pool.submit(fx._fresh_session(bump)).result()
		frappe.db.rollback()
		self.assertEqual(book_cache.generation_for(fx.company, snap, _MONTH), 1)
		book_cache.store(fx.company, token, _MONTH, _BASIS, before, computed)
		answer = book_cache.lookup(fx.company, snap, token, _MONTH, _BASIS)
		self.assertIsInstance(answer, book_cache.Stale)
		self.assertEqual(answer.value, computed)

	def test_pointer_forward_only(self):
		self._store(1)
		self._store(3)
		self.assertIsNone(self._redis().get(self._book_key(1)))
		self._store(2)
		self.assertEqual(self._redis().get(self._pointer_key()), b"3")
		self.assertGreater(self._redis().ttl(self._book_key(2)), 0)
		self.assertLessEqual(self._redis().ttl(self._book_key(2)), constants.BOOK_KEY_TTL_S)
		self.assertEqual(self._lookup(4).value, self._value())

	def test_pointer_reread_once(self):
		self._store(1)
		redis = self._redis()
		get = redis.get

		def move_on_old_key(key):
			if key == self._book_key(1):
				self._store(2)
			return get(key)

		with patch.object(redis, "get", side_effect=move_on_old_key) as read:
			self.assertIsInstance(self._lookup(2), book_cache.Hit)
		self.assertEqual(sum(call.args == (self._pointer_key(),) for call in read.call_args_list), 2)
		redis.delete(self._book_key(2))
		with patch.object(redis, "get", wraps=redis.get) as read:
			self.assertIsInstance(self._lookup(3), book_cache.Miss)
		self.assertEqual(sum(call.args == (self._pointer_key(),) for call in read.call_args_list), 2)

	def test_newer_pointer_than_snapshot_is_miss(self):
		self._store(3)
		self.assertIsInstance(self._lookup(2), book_cache.Miss)

	def test_no_store_no_hit_during_first_fill(self):
		snap = self._snap(build=0)
		self._store(0)
		self.assertIsInstance(self._lookup(snap=snap), book_cache.Miss)
		generation = book_cache.generation_for(self.company, snap, _MONTH)
		self.assertIsNone(generation)
		self._store(generation, value=self._value(200))
		self.assertEqual(self._lookup(0).value, self._value())

	def test_first_fill_same_stamp_hit_older_stamp_refreshing_one_job(self):
		snap = self._snap(build=0)
		poll = self._first_fill_poller()
		self.assertEqual(poll(snap), "calculating")
		self._store_first_fill(snap)
		self.assertEqual(poll(snap), "ready")
		newer = self._snap(build=0, ple_wm=_NOW + _TICK)
		for _ in range(3):
			self.assertEqual(poll(newer), "refreshing")
			self.assertEqual(self._lookup_first_fill(newer).value, self._value())
		self._store_first_fill(newer, self._value(200))
		self.assertEqual(poll(newer), "ready")
		self.assertEqual(poll.enqueued, 2)

	def test_first_fill_newer_stamp_than_snapshot_is_miss(self):
		self._store_first_fill(self._snap(build=0))
		for fields in (
			{"ple_wm": _NOW - _TICK},
			{"invoice_wm": _NOW - _TICK},
			{"ple_wm": _NOW + _TICK, "invoice_wm": _NOW - _TICK},
			{"ple_wm": None},
		):
			with self.subTest(fields=fields):
				self.assertIsInstance(self._lookup_first_fill(self._snap(build=0, **fields)), book_cache.Miss)

	def test_first_fill_store_never_overwrites_newer_stamp(self):
		old = self._snap(build=0)
		new = self._snap(build=0, ple_wm=_NOW + _TICK)
		self._store_first_fill(new, self._value(200))
		redis = self._redis()
		with patch.object(redis, "eval", wraps=redis.eval) as evaluate:
			self._store_first_fill(old)
		evaluate.assert_called_once()
		self.assertEqual(self._lookup_first_fill(new).value, self._value(200))
		self.assertIsInstance(self._lookup_first_fill(old), book_cache.Miss)

	def test_first_fill_request_stores_sync_result(self):
		snap = self._snap(build=0, ple_wm=None, invoice_wm=None)
		self.assertIsInstance(self._lookup_first_fill(snap), book_cache.Miss)
		value = self._value()
		self._store_first_fill(snap, value)
		self.assertEqual(self._lookup_first_fill(snap), book_cache.Hit(value))
		ttl = self._redis().ttl(self._first_fill_key(snap))
		self.assertGreater(ttl, 0)
		self.assertLessEqual(ttl, constants.FIRST_FILL_KEY_TTL_S)

	def test_first_fill_key_has_no_wm_part(self):
		for step in range(5):
			snap = self._snap(build=0, ple_wm=_NOW + step * _TICK)
			self._store_first_fill(snap)
		pattern = keys.company_prefix(self.company) + ":first-fill-book:*"
		self.assertEqual(list(self._redis().scan_iter(match=pattern)), [self._first_fill_key(snap).encode()])
		other_build = self._snap(build=0, building=3)
		self.assertIsInstance(self._lookup_first_fill(other_build), book_cache.Miss)
		self._store_first_fill(other_build)
		self.assertCountEqual(
			self._redis().scan_iter(match=pattern),
			[self._first_fill_key(snap).encode(), self._first_fill_key(other_build).encode()],
		)

	def test_first_fill_key_never_read_after_flip(self):
		snap = self._snap(build=0)
		self._store_first_fill(snap)
		after = self._snap(build=2)
		redis = self._redis()
		with patch.object(redis, "get", wraps=redis.get) as read:
			self.assertIsInstance(self._lookup_first_fill(after), book_cache.Miss)
		read.assert_not_called()
		self.assertIsInstance(self._lookup(0, snap=after), book_cache.Miss)

	def test_first_fill_poll_does_not_loop_jobs(self):
		poll = self._first_fill_poller()
		snap = self._snap(build=0)
		self.assertEqual(poll(snap), "calculating")
		self._store_first_fill(snap)
		self.assertEqual(poll(snap), "ready")
		for step in range(1, 11):
			snap = self._snap(build=0, ple_wm=_NOW + step * _TICK)
			self.assertEqual(poll(snap), "refreshing")
			self.assertEqual(poll(snap), "refreshing")
		self.assertEqual(poll.enqueued, 2)
		self._store_first_fill(snap)
		self.assertEqual(poll(snap), "ready")

	def test_null_last_delta_is_stale(self):
		self._store(0)
		snap = self._snap(last_delta_at=None)
		answer = self._lookup(0, snap=snap)
		self.assertEqual(answer.value, self._value())
		with patch.object(states, "empty_side_state", return_value=None):
			page = states.calendar_state(snap, "Receivable", _MONTH, _NOW)
		self.assertEqual(page.state, "refreshing")

	def test_flushall_calculating_not_wrong(self):
		self._store(0)
		self.assertIsInstance(self._lookup(0), book_cache.Hit)
		# Simulate a Redis restart for this company without deleting shared test data.
		self._clear_company(self.company)
		answer = self._lookup(0)
		self.assertIsInstance(answer, book_cache.Miss)
		with patch.object(states, "check_progress", return_value={}):
			page = states.calendar_state(self._snap(), "Receivable", _MONTH, _NOW, calculating=True)
		self.assertEqual(page.state, "calculating")

	def test_redis_down_live(self):
		redis = self._redis()
		snap = self._snap(build=0)
		for error in (RedisConnectionError, RedisTimeoutError):
			with (
				self.subTest(error=error),
				patch.object(redis, "get", side_effect=error),
				patch.object(redis, "eval", side_effect=error),
			):
				self._store(0)
				self._store_first_fill(snap)
				self.assertIsInstance(self._lookup(0), book_cache.Miss)
				self.assertIsInstance(self._lookup_first_fill(snap), book_cache.Miss)
		self.assertIsNone(redis.get(self._book_key(0)))
		self.assertIsNone(redis.get(self._first_fill_key(snap)))

	def test_settings_change_misses(self):
		self.fingerprint.stop()
		settings = {"currency_precision": "2", "number_format": "#,###.##", "time_zone": "UTC"}
		currency = {"default_currency": "INR", "number_format": "#,##,###.##"}
		with (
			patch.object(frappe.db, "get_single_value", side_effect=lambda dt, field, **kw: settings[field]),
			patch.object(frappe.db, "get_value", side_effect=lambda dt, name, field: currency[field]),
		):
			first_fill = self._snap(build=0)
			self._store(0)
			self._store_first_fill(first_fill)
			for mapping in (settings, currency):
				for field in mapping:
					with self.subTest(field=field), patch.dict(mapping, {field: "changed"}):
						self.assertIsInstance(self._lookup(0), book_cache.Miss)
						self.assertIsInstance(self._lookup_first_fill(first_fill), book_cache.Miss)

	def test_budget_evicts_lru_within_company(self):
		self._store(0)
		snap = self._snap(build=0)
		self._store_first_fill(snap)
		first_fill = self._first_fill_key(snap)
		redis = self._redis()
		book = self._book_key(0)
		limit = redis.strlen(book) + redis.strlen(first_fill)
		key_list = keys.list_key(self.company, _TOKEN, 1, 0, "binding", "date")
		with patch.object(constants, "COMPANY_BUDGET_BYTES", limit):
			self.assertIsInstance(self._lookup(0), book_cache.Hit)
			redis.set(key_list, "a" * redis.strlen(first_fill), ex=60)
			book_cache.touch_budget(self.company, key_list, redis.strlen(key_list))
			# The key builders already add the site prefix.
			self.assertTrue(redis.exists(key_list, shared=True))
			self.assertTrue(redis.exists(book, shared=True))
			self.assertFalse(redis.exists(first_fill, shared=True))

	def test_other_company_untouched(self):
		self._store(0, company=self.other)
		other_key = self._book_key(0, company=self.other)
		redis = self._redis()
		with patch.object(constants, "COMPANY_BUDGET_BYTES", redis.strlen(other_key)):
			self._store(0)
			book_cache.touch_budget(self.company, other_key, redis.strlen(other_key))
			self._store(0, month="2026-11")
		self.assertFalse(redis.exists(self._book_key(0), shared=True))
		self.assertTrue(redis.exists(other_key, shared=True))
		self.assertIsInstance(self._lookup(0, company=self.other), book_cache.Hit)

	def test_no_keys_helper(self):
		from pathlib import Path

		source = Path(book_cache.__file__).read_text()
		for method in (".get_keys(", ".delete_keys(", ".keys("):
			self.assertNotIn(method, source)

	def _snap(self, build=1, building=2, *, company=None, **fields):
		row = SimpleNamespace(
			build_version=build,
			building_version=building,
			**{"ple_wm": _NOW, "invoice_wm": _NOW, "last_delta_at": _NOW, **fields},
		)
		return OpenSnapshot(company or self.company, row, state.SeenSet.dropped_set(), _NOW.date())

	def _value(self, count=1):
		return book_cache.BookValue(
			{
				"Receivable": {_FIRST_DAY: BookSums(count, Decimal("9.013"), Decimal("10"), Decimal("10"))},
				"Payable": {},
			},
			_NOW,
			_NOW,
		)

	def _store(self, generation, *, company=None, month=_MONTH, value=None):
		book_cache.store(company or self.company, _TOKEN, month, _BASIS, generation, value or self._value())

	def _lookup(self, generation=0, *, snap=None, company=None):
		company = company or self.company
		with patch.object(book_cache, "generation_for", return_value=generation):
			return book_cache.lookup(company, snap or self._snap(company=company), _TOKEN, _MONTH, _BASIS)

	def _store_first_fill(self, snap, value=None):
		book_cache.store_first_fill(self.company, snap, _MONTH, _BASIS, value or self._value())

	def _lookup_first_fill(self, snap):
		return book_cache.lookup_first_fill(self.company, snap, _MONTH, _BASIS)

	def _book_key(self, generation, *, company=None):
		return keys.book_key(company or self.company, _TOKEN, _FP, _MONTH, _BASIS, generation)

	def _pointer_key(self):
		return keys.pointer_key(self.company, _TOKEN, _FP, _MONTH, _BASIS)

	def _first_fill_key(self, snap):
		return keys.first_fill_book_key(self.company, snap.state.building_version, _MONTH, _BASIS)

	def _first_fill_poller(self):
		# Model one B10 job ID. The cache's answer is the only input to admission.
		def poll(snap):
			answer = self._lookup_first_fill(snap)
			if isinstance(answer, book_cache.Hit):
				poll.pending = False
				return "ready"
			if not poll.pending:
				poll.enqueued += 1
				poll.pending = True
			return "refreshing" if isinstance(answer, book_cache.Stale) else "calculating"

		poll.pending = False
		poll.enqueued = 0
		return poll

	def _clear_company(self, company):
		redis = self._redis()
		for key in redis.scan_iter(match=keys.company_prefix(company) + ":*"):
			redis.delete(key)

	def _clean_fixture(self, fx):
		frappe.db.rollback()
		frappe.db.delete(DOCTYPE_BOOK_MONTH, {"company": fx.company})
		frappe.db.delete(DOCTYPE_STATE, {"company": fx.company})
		fx.cleanup()
		frappe.db.commit()

	def _redis(self):
		return frappe.cache
