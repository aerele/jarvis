# PLAN-QUESTION: The B10 signature test omits the duck budget. Use the final cycle-5 signature.
# PLAN-QUESTION: B4/B5 return a bound with one lookahead row. Reserve that row and charge
# the bound again for a sync read. Redis may discard a partial book, so a missing side is a Miss.
# PLAN-QUESTION: B15 supplies the page-open and warm modules. B10 calls them only with triggers on.
# PLAN-QUESTION: Compute keys use "calendar" for view and "due"/"posting" for basis.
# PLAN-QUESTION: Use lexical order for metric values ("duck.live"), as required by the cycle-4 rule.
# PLAN-QUESTION: 9999-12 has no representable exclusive upper bound. Treat it as invalid.

from datetime import date, timedelta
from decimal import Decimal
from inspect import signature
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch
from uuid import uuid4

import frappe
from erpnext.stock.doctype.item import item
from pymysql.err import OperationalError
from redis.exceptions import ConnectionError
from rq.job import JobStatus

from jarvis.payment_calendar import api_v2, pcal_gate
from jarvis.payment_calendar.open_index import (
	book_month,
	change_sources,
	delta,
	metrics,
	rebuild,
	state,
	writer,
)
from jarvis.payment_calendar.open_index import jobs as index_jobs
from jarvis.payment_calendar.open_index.constants import (
	DOCTYPE_BOOK_MONTH,
	DOCTYPE_OPEN_DAY,
	DOCTYPE_OPEN_ITEM,
	DOCTYPE_OUTLIER,
	DOCTYPE_STATE,
	SIDES,
)
from jarvis.payment_calendar.open_index.keys import company_prefix
from jarvis.payment_calendar.open_index.state import IndexState
from jarvis.payment_calendar.v2 import (
	book_cache,
	book_sources,
	calendar,
	constants,
	due_book,
	formats,
	jobs,
	keys,
	month_book,
	open_reads,
	overview,
	restricted,
	snapshot,
	sql_hints,
	states,
	switches,
	triggers,
)
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_api_case import V2ApiCase
from jarvis.tests.pcal_v2_fixtures import _COMPANY_ROWS, V2Fixtures, _delete_rows
from jarvis.tests.pcal_v2_open_fixtures import BUILD, CLOCK, TODAY, OpenFixtures, freeze_site_time

YM = "2026-12"
NEXT = "2027-01"
VIEW = "calendar"
BASIS = "posting"
RECEIVABLE, PAYABLE = SIDES
D = Decimal


class TestBookSources(TestCase):
	def setUp(self):
		self.company = f"_JPC2_{uuid4().hex[:10]}"
		self.snap = SimpleNamespace(
			company=self.company,
			build_version=BUILD,
			state=IndexState(company=self.company, build_version=BUILD, cache_token="token"),
		)
		self.cache = self.enterContext(patch.object(frappe, "cache", Mock()))
		self.cache.get.return_value = None
		self.cache.make_key.side_effect = lambda key: f"test|{key}".encode()
		self.enqueue = self.enterContext(patch.object(frappe, "enqueue"))
		self.enterContext(patch.object(book_cache, "generation_for", return_value=2))
		self.enterContext(patch.object(book_cache, "lookup", return_value=book_cache.Miss()))
		self.enterContext(patch.object(states, "compute_failed", return_value=False))
		self.enterContext(patch.object(states, "empty_side_state", return_value=None))
		self.status = self.enterContext(patch.object(jobs, "get_job_status", return_value=None))
		self.bound = self.enterContext(patch.object(month_book, "examined_bound", return_value=3))
		self.read = self.enterContext(patch.object(month_book, "posting_days", return_value={}))
		self.enterContext(patch.object(book_sources, "now_datetime", return_value=CLOCK))

	def months(self, side=RECEIVABLE, budget=20):
		return book_sources.month_sums(self.company, side, BASIS, [YM], self.snap, budget)

	def test_sync_vs_job_threshold(self):
		self.assertEqual(self.months(budget=6)[YM].source, "live")
		self.assertEqual(self.months(budget=5)[YM].source, "job")
		self.read.assert_called_once()
		self.enqueue.assert_called_once()

	def test_one_budget_across_sides(self):
		answers = book_sources.read_months(self.company, [(s, BASIS) for s in SIDES], [YM], self.snap, 6)
		self.assertEqual(answers[RECEIVABLE, BASIS][YM].source, "live")
		self.assertEqual(answers[PAYABLE, BASIS][YM].source, "job")
		self.bound.assert_called_once()

	def test_poll_order_no_bound_read_while_job_runs(self):
		for status in (JobStatus.QUEUED, JobStatus.STARTED, None):
			with self.subTest(status=status):
				self.status.return_value = status
				self.cache.get.return_value = b"token" if status is None else None
				self.assertEqual(self.months()[YM].state, "calculating")
		self.bound.assert_not_called()
		self.enqueue.assert_not_called()

	def test_over_budget_memo_skips_bound_read(self):
		memo = keys.over_budget_key(self.company, VIEW, YM, BASIS, 2)
		self.cache.get.side_effect = lambda key: b"1" if key == memo else None
		self.assertEqual(self.months()[YM].source, "job")
		self.bound.assert_not_called()
		self.enqueue.assert_called_once()

	def test_sync_statement_timeout_becomes_job(self):
		error = OperationalError(1969, "")
		self.read.side_effect = error
		with patch.object(frappe, "db", Mock()) as db:
			db.is_statement_timeout.side_effect = lambda exc: exc is error
			self.assertEqual(self.months()[YM].state, "calculating")
		self.cache.set.assert_called_once_with(
			keys.over_budget_key(self.company, VIEW, YM, BASIS, 2), "1", ex=constants.OVER_BUDGET_TTL_S
		)
		self.enqueue.assert_called_once()

	def test_redis_down_job_path_unavailable(self):
		states.compute_failed.side_effect = self._redis_backoff_unavailable
		self.cache.get.side_effect = ConnectionError
		self.enqueue.side_effect = ConnectionError
		self.assertEqual(self.months()[YM].source, "live")
		with self.assertRaises(TemporarilyUnavailable):
			self.months(budget=0)

	def _redis_backoff_unavailable(self, *args):
		try:
			raise ConnectionError
		except ConnectionError:
			raise TemporarilyUnavailable from None

	def test_chain_without_duck_file_spends_no_duck_budget(self):
		hit = book_sources.BookAnswer("duck", {}, "ready")
		step = Mock(return_value=book_sources.BookAnswer("live", {}, "ready"))
		with patch.object(book_sources, "MONTH_CHAIN", (step,)):
			answers = self.months()
		self.assertEqual(answers[YM], book_sources.BookAnswer("live", {}, "ready", duck_miss="not_built"))
		step.assert_called_once_with(self.company, RECEIVABLE, BASIS, YM, self.snap, 20)
		step.reset_mock()
		with (
			patch.object(book_sources, "_duck", return_value={YM: hit}),
			patch.object(book_sources, "MONTH_CHAIN", (step,)),
		):
			answers = book_sources.month_sums(self.company, RECEIVABLE, BASIS, [YM, NEXT], self.snap, 20)
		self.assertEqual(answers[YM], hit)
		step.assert_called_once_with(self.company, RECEIVABLE, BASIS, NEXT, self.snap, 20)

	def test_duck_rows_spent_reduces_live_budget(self):
		step = Mock(wraps=book_sources._live)
		with (
			patch.object(book_sources, "_duck", return_value={YM: book_sources.DuckMiss("stale", 19)}),
			patch.object(book_sources, "MONTH_CHAIN", (step, book_sources._job)),
		):
			answer = self.months()[YM]
		step.assert_called_once_with(self.company, RECEIVABLE, BASIS, YM, self.snap, 1)
		self.assertEqual((answer.source, answer.duck_miss), ("job", "stale"))

	def test_one_budget_across_duck_and_live_calls(self):
		pairs = [(side, basis) for side in SIDES for basis in ("due", "posting")]
		spent = []

		def duck(company, side, basis, months, snap, budget):
			cost = min(3, budget)
			spent.append(cost)
			return {YM: book_sources.DuckMiss("replace_cap", cost)}

		def live(company, side, basis, ym, snap, budget):
			cost = min(2, budget)
			spent.append(cost)
			return book_sources.BookAnswer("live", {}, "ready", rows_spent=cost)

		with (
			patch.object(book_sources, "_duck", side_effect=duck) as probe,
			patch.object(book_sources, "MONTH_CHAIN", (live,)),
		):
			result = book_sources.read_months(self.company, pairs, [YM, NEXT], self.snap, 19)
		self.assertEqual(probe.call_count, 4)
		self.assertEqual([entry.args[-1] for entry in probe.call_args_list], [19, 12, 5, 0])
		self.assertEqual(sum(spent), 19)
		self.assertEqual(sum(a.rows_spent for months in result.values() for a in months.values()), 19)

	def test_duck_called_once_per_side_basis_at_most_four(self):
		pairs = [(side, basis) for side in SIDES for basis in ("due", "posting")]
		hit = book_sources.BookAnswer("duck", {}, "ready")
		fallback = Mock(return_value=book_sources.BookAnswer("cache", {}, "ready"))
		with (
			patch.object(book_sources, "_duck", return_value={YM: hit}) as duck,
			patch.object(book_sources, "MONTH_CHAIN", (fallback,)),
		):
			book_sources.read_months(self.company, pairs, [YM, NEXT], self.snap, 20)
		self.assertEqual(
			duck.call_args_list,
			[call(self.company, side, basis, [YM, NEXT], self.snap, 20) for side, basis in pairs],
		)
		self.assertEqual(
			fallback.call_args_list,
			[call(self.company, side, basis, NEXT, self.snap, 20) for side, basis in pairs],
		)

	def test_chain_steps_share_one_signature(self):
		duck = ("company", "side", "basis", "months", "snap", "budget")
		self.assertEqual(tuple(signature(book_sources._duck).parameters), duck)
		for step in book_sources.MONTH_CHAIN:
			self.assertEqual(tuple(signature(step).parameters), (*duck[:3], "ym", *duck[4:]))

	def test_duck_miss_code_reaches_metrics_line(self):
		with patch.object(book_sources, "_duck", return_value={YM: book_sources.DuckMiss("stale")}):
			fields = book_sources.call_sources({(RECEIVABLE, BASIS): self.months()})
		self.assertEqual(fields["duck_miss"], (f"{YM}:{BASIS}:stale",))
		with self.assertRaises(ValueError):
			book_sources.DuckMiss("invalid")

	def test_mixed_sources_one_line_with_month_sources(self):
		cache = book_sources.BookAnswer("cache", {}, "ready")
		live = book_sources.BookAnswer("live", {}, "ready")
		fields = book_sources.call_sources({(RECEIVABLE, BASIS): {NEXT: live, YM: cache}})
		self.assertEqual(
			fields, {"source": "mixed", "month_sources": (f"{YM}:posting:cache", f"{NEXT}:posting:live")}
		)
		self.assertEqual(book_sources.call_sources({(RECEIVABLE, BASIS): {YM: cache}}), {"source": "cache"})

	def test_r1b_never_writes_duck_fields(self):
		with patch.object(book_sources, "_duck", return_value={}):
			self.assertEqual(
				book_sources.call_sources({(RECEIVABLE, BASIS): self.months()}), {"source": "live"}
			)


class TestReadRouting(V2ApiCase, TestCase):
	def setUp(self):
		super().setUp()
		self.company = f"_JPC2_{uuid4().hex[:10]}"
		self.gate = pcal_gate.Gate(
			self.company, frappe.session.user, dict.fromkeys(SIDES, pcal_gate.OPEN), {}, False
		)
		self.enterContext(patch.object(api_v2, "refresh_actor_access"))
		self.enterContext(patch.object(metrics, "flush_alerts"))
		self.entry = self.enterContext(patch.object(pcal_gate, "entry", return_value=self.gate))
		self.allowed = self.enterContext(patch.object(pcal_gate, "unrestricted", return_value=(True, [])))
		self.stamp = self.enterContext(patch.object(snapshot, "stamp", return_value=(1, BUILD, CLOCK)))
		self.snap = SimpleNamespace(company=self.company, build_version=BUILD, state=None, today=TODAY)
		self.read = self.enterContext(patch.object(open_reads, "snapshot", return_value=self.snap))
		self.restricted = self.enterContext(
			patch.object(restricted, "answer", return_value={"state": "calculating"})
		)

	def test_unrestricted_false_tuple_routes_restricted(self):
		self.allowed.return_value = False, ["drift"]
		result = api_v2.get_overview(self.company)
		self.assertTrue(result["ok"])
		self.assertEqual(result["data"]["state"], "calculating")
		self.restricted.assert_called_once()
		gate, op, args = self.restricted.call_args.args
		self.assertEqual((gate, op, args.company), (self.gate, "get_overview", self.company))
		self.read.assert_not_called()

	def test_restricted_refresh_starts_first_fill(self):
		from jarvis.payment_calendar.v2 import triggers

		self.allowed.return_value = False, ["user_permission"]
		self.stamp.return_value = None
		with (
			switches.triggers_on_in_test(),
			patch.object(triggers, "now_datetime", return_value=CLOCK),
			patch.object(triggers.state, "get", return_value=None),
			patch.object(triggers.state, "create", return_value=True) as create,
			patch.object(triggers.redis_slots, "claim", return_value=False),
			patch.object(jobs, "enqueue_first_fill") as enqueue,
		):
			self.assertTrue(api_v2.get_overview(self.company, refresh=1)["ok"])
		create.assert_called_once_with(self.company)
		enqueue.assert_called_once_with(self.company)
		self.read.assert_not_called()

	def test_dead_first_fill_refresh_enqueues_recovery_before_unavailable(self):
		row = IndexState(
			company=self.company,
			build_version=0,
			building_version=BUILD,
			building_heartbeat=CLOCK - timedelta(hours=1),
		)
		self.stamp.return_value = (1, 0, CLOCK)
		self.snap.build_version = 0
		self.snap.state = row
		self.snap.updating = self.snap.job = None
		with (
			switches.triggers_on_in_test(),
			patch.object(overview, "now_datetime", return_value=CLOCK),
			patch.object(triggers, "now_datetime", return_value=CLOCK),
			patch.object(rebuild, "now_datetime", return_value=CLOCK),
			patch.object(rebuild, "pending_job_id", return_value="missing-job"),
			patch.object(states, "get_job_status", return_value=None),
			patch.object(index_jobs, "chain_job_status", return_value=None),
			patch.object(state, "get", return_value=row) as get,
			patch.object(triggers.redis_slots, "claim", return_value=True),
			patch.object(jobs, "company_key", return_value="test|recover"),
			patch.object(frappe, "enqueue") as enqueue,
		):
			self.assertEqual(api_v2.get_overview(self.company)["code"], "temporarily_unavailable")
			enqueue.assert_not_called()
			result = api_v2.get_overview(self.company, refresh=1)
		self.assertEqual(result["code"], "temporarily_unavailable")
		get.assert_called_once_with(self.company)
		[recover] = [entry for entry in enqueue.call_args_list if entry.args[0] == jobs.RECOVER_METHOD]
		self.assertEqual(recover.kwargs["company"], self.company)
		self.assertFalse(recover.kwargs["enqueue_after_commit"])

	def test_restricted_never_reads_shared_cache_or_enqueues_compute(self):
		warm = book_cache.Hit(book_cache.BookValue({RECEIVABLE: {}}, CLOCK))
		self.allowed.return_value = False, ["drift"]
		with (
			patch.object(book_cache, "lookup", return_value=warm) as cache,
			patch.object(month_book, "posting_days") as posting,
			patch.object(due_book, "due_days") as due,
			patch.object(jobs, "enqueue_compute_month") as enqueue,
		):
			self.assertTrue(api_v2.get_calendar(self.company, BASIS, YM)["ok"])
		for operation in (self.read, cache, posting, due, enqueue):
			operation.assert_not_called()

	def test_flip_between_gate_and_snapshot_reroutes_once(self):
		self.stamp.side_effect = [(1, BUILD, CLOCK), *[(2, BUILD + 1, CLOCK)] * 3]
		self.allowed.side_effect = [(True, []), (False, ["drift"])]
		with patch.object(book_sources, "month_sums") as book:
			self.assertTrue(api_v2.get_calendar(self.company, BASIS, YM)["ok"])
		self.assertEqual(
			self.allowed.call_args_list, [call(self.company, BUILD), call(self.company, BUILD + 1)]
		)
		self.restricted.assert_called_once()
		book.assert_not_called()
		self.allowed.reset_mock(side_effect=True, return_value=True)
		self.allowed.return_value = True, []
		self.stamp.side_effect = [
			(1, BUILD, CLOCK),
			*[(2, BUILD + 1, CLOCK)] * 3,
			*[(3, BUILD + 2, CLOCK)] * 3,
		]
		with patch.object(frappe, "db", Mock(OperationalError=OperationalError)):
			result = api_v2.get_calendar(self.company, BASIS, YM)
		self.assertEqual(result["code"], "temporarily_unavailable")
		self.assertEqual(
			self.allowed.call_args_list, [call(self.company, BUILD), call(self.company, BUILD + 1)]
		)


class TestComputeJob(TestCase):
	def setUp(self):
		self.company = f"_JPC2_{uuid4().hex[:10]}"
		self.job_args = self.company, VIEW, YM, BASIS
		self.lease = keys.compute_lease_key(*self.job_args)

	def test_compute_job_default_queue_timeout_statement_cap(self):
		with patch.object(frappe, "enqueue") as enqueue:
			job_id = jobs.enqueue_compute_month(*self.job_args)
		enqueue.assert_called_once_with(
			jobs.COMPUTE_METHOD,
			queue="default",
			timeout=150,
			job_id=job_id,
			deduplicate=True,
			enqueue_after_commit=False,
			company=self.company,
			view=VIEW,
			ym=YM,
			basis=BASIS,
		)
		current = SimpleNamespace(cache_token="token", invoice_wm=CLOCK)
		snap = SimpleNamespace(build_version=BUILD, state=current)
		with (
			patch.object(frappe, "db", Mock()) as db,
			patch.object(calendar.redis_slots, "claim", return_value=True),
			patch.object(calendar.leases, "hold", return_value=True),
			patch.object(calendar.redis_slots, "release"),
			patch.object(open_reads, "snapshot", return_value=snap),
			patch.object(snapshot, "consistent", side_effect=lambda _company, read: read()),
			patch.object(
				book_cache, "generation_for", side_effect=lambda *args: 7 if snap.build_version else None
			),
			patch.object(book_cache, "store") as store,
			patch.object(book_cache, "store_first_fill") as first_fill,
			patch.object(states, "empty_side_state", return_value=None),
			patch.object(month_book, "posting_days", return_value={}),
			patch.object(calendar, "now_datetime", return_value=CLOCK),
			patch.object(states, "clear_compute_failure"),
			patch.object(metrics, "flush_alerts"),
		):
			db.sql.return_value = [(33,)]
			calendar.compute_month(*self.job_args)
			self.assertEqual(
				db.sql.call_args_list,
				[
					call("SELECT @@SESSION.max_statement_time"),
					call("SET SESSION max_statement_time = %s", (120,)),
					call("SET SESSION max_statement_time = %s", (33,)),
				],
			)
			value = book_cache.BookValue({side: {} for side in SIDES}, CLOCK, CLOCK)
			store.assert_called_once_with(self.company, "token", YM, BASIS, 7, value)
			first_fill.assert_not_called()
			store.reset_mock()
			snap.build_version = 0
			calendar.compute_month(*self.job_args)
			first_fill.assert_called_once_with(self.company, snap, YM, BASIS, value)
			store.assert_not_called()

	def test_compute_job_id_without_generation_dedupe(self):
		with patch.object(frappe, "enqueue") as enqueue:
			first = jobs.enqueue_compute_month(*self.job_args)
			second = jobs.enqueue_compute_month(*self.job_args)
		self.assertEqual(first, second)
		self.assertEqual(first, f"pcal2:compute:{jobs.company_hash(self.company)}:calendar:{YM}:posting")
		self.assertTrue(all(entry.kwargs["deduplicate"] for entry in enqueue.call_args_list))

	def test_compute_lease_shared_with_warm(self):
		require_calendar_test_site()
		self.assertTrue(calendar.redis_slots.claim(self.lease, "warm", constants.JOB_TIMEOUT_S))
		self.addCleanup(calendar.redis_slots.release, self.lease, "warm")
		with patch.object(calendar, "_compute_books") as compute, patch.object(metrics, "flush_alerts"):
			calendar.compute_month(*self.job_args)
		compute.assert_not_called()
		self.assertEqual(frappe.cache.get(self.lease), b"warm")

	def test_compute_failure_sets_backoff(self):
		require_calendar_test_site()
		failed = keys.compute_fail_key(*self.job_args)
		counter = keys.compute_fail_count_key(*self.job_args)
		self.addCleanup(frappe.cache.delete, failed, counter)
		with (
			patch.object(calendar, "_compute_books", side_effect=frappe.QueryDeadlockError),
			patch.object(frappe, "db", Mock()) as db,
			patch.object(metrics, "flush_alerts") as flush,
		):
			db.sql.return_value = [(0,)]
			with self.assertRaises(frappe.QueryDeadlockError):
				calendar.compute_month(*self.job_args)
			db.rollback.assert_called_once()
		flush.assert_called_once()
		self.assertIsNone(frappe.cache.get(self.lease))
		self.assertEqual(frappe.cache.get(failed), b"1")
		self.assertEqual(frappe.cache.get(counter), b"1")


class TestLedgerReads(V2ApiCase, TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()
		cls.enterClassContext(
			freeze_site_time(
				CLOCK,
				book_month,
				book_sources,
				calendar,
				change_sources,
				delta,
				overview,
				restricted,
				state,
				states,
				writer,
				item,
			)
		)
		cls.addClassCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		cls.fx = OpenFixtures(f"_JPC2_{uuid4().hex[:10]}")
		cls.company = cls.fx.company
		cls.addClassCleanup(cls.clean_fixture)
		frappe.db.commit()

	@classmethod
	def clean_fixture(cls):
		frappe.db.rollback()
		cls.fx.cleanup()
		frappe.db.commit()

	def setUp(self):
		super().setUp()
		self.addCleanup(self.assert_user_restored)
		for module in (formats, sql_hints, snapshot):
			module.clear()
			self.addCleanup(module.clear)
		self.addCleanup(self.clean)
		self.fx.open_build()
		frappe.db.set_value(
			DOCTYPE_STATE,
			self.company,
			{
				"last_delta_at": CLOCK,
				"last_reconcile_at": CLOCK,
				"last_rebuild_at": CLOCK,
			},
		)
		frappe.db.commit()
		self.gate = pcal_gate.Gate(
			self.company, frappe.session.user, dict.fromkeys(SIDES, pcal_gate.OPEN), {}, False
		)
		self.enterContext(patch.object(pcal_gate, "entry", return_value=self.gate))
		self.enterContext(patch.object(pcal_gate, "unrestricted", return_value=(True, [])))
		self.enterContext(patch.object(api_v2, "refresh_actor_access"))
		self.enterContext(patch.object(metrics, "flush_alerts"))
		self.enqueue = self.enterContext(patch.object(frappe, "enqueue"))
		self.enterContext(patch.object(jobs, "get_job_status", return_value=None))

	def clean(self):
		frappe.db.rollback()
		for doctype in (
			DOCTYPE_OPEN_DAY,
			DOCTYPE_OPEN_ITEM,
			DOCTYPE_OUTLIER,
			DOCTYPE_BOOK_MONTH,
			DOCTYPE_STATE,
		):
			frappe.db.delete(doctype, {"company": self.company})
		for doctype in _COMPANY_ROWS[: _COMPANY_ROWS.index("Employee")]:
			if frappe.db.exists("DocType", doctype):
				_delete_rows(doctype, {"company": self.company})
		for key in frappe.cache.scan_iter(match=f"{company_prefix(self.company)}:*"):
			frappe.cache.delete(key)
		frappe.db.commit()

	def test_fixture_imports_resolve(self):
		self.assertIsInstance(self.fx, V2Fixtures)

	def test_calendar_identities_on_real_ledger(self):
		self.fx.invoice(posting_date=TODAY, amount=D("120.25"))
		self.fx.invoice(side=PAYABLE, posting_date=TODAY, amount=D("75"))
		for basis in ("due", "posting"):
			data = self.calendar(basis)
			for side in ("receivable", "payable"):
				for row in [data["month"], *data["days"]]:
					cell = row[side]
					self.assertEqual(D(cell["net"]) + D(cell["tax"]), D(cell["grand"]))
					self.assertEqual(D(cell["grand"]) + D(cell["rounding"]), D(cell["total"]))
				for field in ("count", "net", "tax", "grand", "rounding", "total"):
					self.assertEqual(
						D(data["month"][side][field]), sum(D(day[side][field]) for day in data["days"])
					)
			self.assertEqual(D(data["month"]["difference"]["grand"]), D("45.25"))

	def test_due_basis_kind_due_live_not_cached(self):
		first = self.calendar("due")
		self.fx.journal_entry()
		self.apply_delta()
		with (
			patch.object(due_book, "index_due_rows", wraps=due_book.index_due_rows) as live,
			patch.object(due_book, "due_days", wraps=due_book.due_days) as invoice_book,
		):
			second = self.calendar("due")
		day = second["days"][TODAY.day - 1]["receivable"]
		self.assertEqual(first["month"]["receivable"]["count"], 0)
		self.assertEqual((day["count"], D(day["total"]), D(day["outstanding"])), (1, D(100), D(100)))
		self.assertEqual(live.call_count, 2)
		invoice_book.assert_not_called()

	def test_posting_open_equals_sum_invoice_open(self):
		invoice = self.fx.invoice()
		self.apply_delta()
		day = self.calendar(BASIS)["days"][TODAY.day - 1]["receivable"]
		self.assertEqual(D(day["outstanding"]), D(str(invoice.outstanding_amount)))

	def test_day_outstanding_gt_grand_by_rounding(self):
		with patch(
			"erpnext.controllers.taxes_and_totals.round_based_on_smallest_currency_fraction",
			side_effect=lambda value, _currency, _precision: round(value),
		):
			invoice = self.fx.invoice(amount=D("110.75"), posting_date=TODAY, disable_rounded_total=0)
		self.apply_delta()
		day = self.calendar(BASIS)["days"][TODAY.day - 1]["receivable"]
		self.assertEqual(D(day["outstanding"]), D(str(invoice.base_rounded_total)))
		self.assertEqual(D(day["outstanding"]) - D(day["grand"]), D(day["rounding"]))
		self.assertGreater(D(day["outstanding"]), D(day["grand"]))

	def test_debit_note_day_outstanding_zero(self):
		self.fx.invoice(side=PAYABLE, amount=D("-20"), posting_date=TODAY, terms=0)
		self.apply_delta()
		day = self.calendar("due")["days"][TODAY.day - 1]["payable"]
		self.assertEqual((D(day["total"]), D(day["outstanding"])), (D(-20), D(0)))

	def test_week_two_months_two_calls_consistent(self):
		start = date(2026, 12, 31)
		self.fx.invoice(posting_date=start, terms=0)
		self.fx.invoice(posting_date=start + timedelta(days=1), terms=0)
		first = self.calendar(BASIS)
		second = self.calendar(BASIS, NEXT)
		self.assertEqual(first["days"][-1]["date"], start.isoformat())
		self.assertEqual(second["days"][0]["date"], (start + timedelta(days=1)).isoformat())
		self.assertEqual(
			[first["days"][-1]["receivable"]["count"], second["days"][0]["receivable"]["count"]], [1, 1]
		)

	def test_forbidden_side_left_out_of_is_empty(self):
		self.fx.invoice(terms=0)
		self.gate.status[RECEIVABLE] = pcal_gate.FORBIDDEN
		data = self.calendar(BASIS)
		self.assertTrue(data["is_empty"])
		self.assertIsNone(data["month"]["receivable"])

	def test_empty_payable_side_ready_zero(self):
		frappe.db.set_value(DOCTYPE_STATE, self.company, {"lmin_payable": 1, "lmax_payable": 0})
		data = self.calendar("due")
		self.assertEqual(data["state"], "ready")
		self.assertEqual(data["month"]["payable"]["count"], 0)
		self.assertTrue(data["is_empty"])

	def test_refresh_flag_no_enqueue_when_triggers_off(self):
		with switches.triggers_on_in_test(False):
			result = api_v2.get_overview(self.company, refresh=1)
		self.assertTrue(result["ok"], result)
		self.assertEqual(result["data"]["state"], "ready")
		self.enqueue.assert_not_called()

	def test_mixed_decided_across_sides(self):
		cache = book_sources.BookAnswer("cache", {}, "ready", computed_at=CLOCK)
		live = book_sources.BookAnswer("live", {}, "ready", computed_at=CLOCK)
		with (
			patch.object(book_sources, "month_sums", side_effect=({YM: cache}, {YM: live})),
			patch.object(frappe, "logger", return_value=Mock()) as logger,
		):
			self.calendar(BASIS)
		lines = [
			entry.args[0]
			for entry in logger.return_value.info.call_args_list
			if "op=api_v2.get_calendar" in entry.args[0]
		]
		self.assertEqual(len(lines), 1)
		self.assertIn("source=mixed", lines[0])
		self.assertIn(f"month_sources={YM}:posting:cache.live", lines[0])

	def test_duck_fields_logged_line_text(self):
		cache = book_sources.BookAnswer("cache", {}, "ready")
		live = book_sources.BookAnswer("live", {}, "ready", duck_miss="lease_full")
		duck = book_sources.BookAnswer("duck", {}, "ready", duck_miss="stale")
		answers = {(RECEIVABLE, "due"): {YM: cache, NEXT: live}, (PAYABLE, "due"): {YM: cache, NEXT: duck}}
		fields = book_sources.call_sources(answers)
		with patch.object(frappe, "logger", return_value=Mock()) as logger:
			metrics.metrics_line("api_v2.get_calendar", self.company, **fields)
		logger.assert_called_once_with("payment_calendar")
		line = logger.return_value.info.call_args.args[0]
		self.assertIn(f"duck_miss={NEXT}:due:lease_full.stale", line)
		self.assertIn(f"month_sources={YM}:due:cache,{NEXT}:due:duck.live", line)
		self.assertNotIn("=unknown", line)

	def calendar(self, basis, ym=YM):
		result = api_v2.get_calendar(self.company, basis, ym)
		self.assertTrue(result["ok"], result)
		return result["data"]

	def apply_delta(self):
		self.fx.apply_delta()
		self.assertEqual(snapshot.stamp(self.company)[1], BUILD)
