"""Payment Calendar: the nightly shadow comparison of the built-in reader against today's read.

No test commits a mode: `routing.reader_settings` is patched. Real Redis keys use a far-future night and
are removed by digest in `tearDown`. Real-data tests build committed fixtures like the snapshot tests.

Run ONLY on the test site:
    bench --site test_jarvis run-tests --module jarvis.tests.test_payment_calendar_shadow
"""

import inspect
import io
import json
import traceback
from contextlib import ExitStack, contextmanager, redirect_stdout
from time import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

import frappe
from frappe.tests.utils import FrappeTestCase
from rq.timeouts import JobTimeoutException

from jarvis.payment_calendar import read_log, routing, shadow, shadow_state
from jarvis.payment_calendar import sources as today_sources
from jarvis.payment_calendar.errors import TIMEOUTS, CalendarSourceUnavailable, ReaderFallback
from jarvis.tests.payment_calendar_drift import frozen_clock
from jarvis.tests.payment_calendar_fixtures import (
	CalendarFixtures,
	require_calendar_test_site,
	sync_outstanding,
)
from jarvis.tests.payment_calendar_majors import GATE_BANK_ONE_PASS_V15, interface_error, v16_only

# Names and keys are per run: parallel runs on the shared test site never meet. The ordinal of NIGHT is a
# multiple of 6, so the per-night rotation starts at the first company for two or three companies.
RUN = uuid4().hex[:8]
TEST_PREFIX = f"jarvis:pcal:shadowtest-{RUN}:"
NIGHT = "2031-03-15"
YESTERDAY = "2031-03-14"
COMPANY_A, COMPANY_B = f"Shadow Test Co A {RUN}", f"Shadow Test Co B {RUN}"
BUILD = "b" * 12
OTHER_BUILD = "c" * 12
DIFF_TITLE = "Payment Calendar reader shadow diff"
FALLBACK_TITLE = "Payment Calendar reader shadow fallback"
INCOMPLETE_TITLE = "Payment Calendar reader shadow incomplete"


def key_prefix():
	"""This run's own key root for the shadow state; started by each case, stopped by its `patch.stopall`."""
	return patch.object(shadow_state, "PREFIX", TEST_PREFIX).start()


MODULE_KEY = "k" * 44
_site_key = []
_start_settings = []


def setUpModule():
	"""Use a fixed test key and save the site key for module cleanup.

	Frappe reloads `frappe.local.conf` at class cleanup, so each setup must set the key again.
	Use direct assignment: `patch.stopall` must not remove the key before Redis cleanup.
	The explicit no-key tests patch an empty key and restore the test key.
	"""
	_site_key.append(frappe.conf.get("encryption_key"))
	frappe.conf["encryption_key"] = MODULE_KEY
	# The reader switch as the site has it now: the last test checks that the run left it as it was.
	_start_settings.append(routing.reader_settings())


def tearDownModule():
	try:
		frappe.conf["encryption_key"] = MODULE_KEY
		purge_keys()
	finally:
		original = _site_key.pop() if _site_key else None
		if original is None:
			frappe.conf.pop("encryption_key", None)
		else:
			frappe.conf["encryption_key"] = original


def settings(mode="shadow", served=(), shadow_list=(COMPANY_A, COMPANY_B)):
	return routing.ReaderSettings(mode, tuple(served), tuple(shadow_list))


def rows(*ids, party="ACME-SECRET"):
	return {
		"rows": [
			{"id": row_id, "voucher_no": f"V-{index}", "party": party, "remaining": "10"}
			for index, row_id in enumerate(ids)
		],
		"canonical_total": "10",
		"generated_at": "x",
	}


def digest(company):
	return read_log.company_digest(company)


def done(outcome="compared", reason=None, build=BUILD, over_guard=False, **extra):
	"""A finished record. `over_guard` is always there (a record of the gate without it counts as over the guard)."""
	return {
		"state": "done",
		"outcome": outcome,
		"reason": reason,
		"reader_build": build,
		"over_guard": over_guard,
		**extra,
	}


def source_major(major):
	"""A source of this Frappe major, as `company_units` and `_runnable_units` read it."""
	return patch.object(shadow, "source_profile", return_value=SimpleNamespace(major=major))


def per_company():
	"""The units of one company on the installed major: eight on Frappe 15, nine on 16."""
	return len(shadow.company_units())


def total_units():
	"""The units of a night of the two test companies on the installed major."""
	return 2 * per_company()


class Clock:
	"""A fake `monotonic`: the test moves it."""

	def __init__(self):
		self.now = 1000.0

	def __call__(self):
		return self.now

	def advance(self, seconds):
		self.now += seconds


def purge_keys():
	"""Every key of this run: the test prefix, and the keys named by a test company's digest."""
	frappe.cache.delete_keys(TEST_PREFIX)
	for company in (COMPANY_A, COMPANY_B):
		purge_digest_keys(company)


def purge_digest_keys(company):
	"""The Error Log windows, day counters and router memo of one company."""
	name = digest(company)
	for operation in ("shadow-diff", "shadow-fallback", "shadow-incomplete", "reader-daily", "reader"):
		frappe.cache.delete_keys(f"jarvis:pcal:errlog:{operation}:{name}")
	frappe.cache.delete_keys(f"jarvis:pcal:reader:day:{name}")
	frappe.cache.delete_keys(f"jarvis:pcal:reader:memo:{name}")


class ShadowCase(FrappeTestCase):
	"""Dispatch, units and the gate with the settings, the clock, the queue and the commit patched."""

	def setUp(self):
		frappe.conf["encryption_key"] = MODULE_KEY
		frappe.set_user("Administrator")
		key_prefix()
		purge_keys()
		self.addCleanup(purge_keys)
		self.current = settings()
		self.missing = ()  # the test companies are not real: none is "listed but missing" unless a test says so
		for target in (
			patch.object(routing, "reader_settings", side_effect=lambda: self.current),
			patch.object(routing, "reader_build", return_value=BUILD + "0" * 52),
			patch.object(routing, "listed_but_missing", side_effect=lambda current: self.missing),
			patch.object(shadow, "_today", return_value=NIGHT),
			patch.object(frappe.db, "commit"),
		):
			target.start()
			self.addCleanup(target.stop)
		self.enqueue = patch("frappe.enqueue").start()
		self.log_error = patch.object(frappe, "log_error").start()
		self.addCleanup(patch.stopall)

	def start_night(self, count=None, **kwargs):
		shadow_state.start_night(NIGHT, total_units() if count is None else count, **kwargs)

	def run_unit(self, n=0, measure=None):
		"""Run unit `n` with `_measure` replaced (it gives a `done()` record unless `measure` is given)."""
		measure = measure or MagicMock(return_value=done())
		with patch.object(shadow, "_measure", measure):
			shadow.run_unit(n, NIGHT)
		return measure

	def unit_record(self, company, field):
		return shadow_state.records(digest(company), NIGHT).get(field)


class TestComparison(TestCase):
	def compare(self, today, reader):
		return shadow.compare_unit(today, reader, digest=lambda text: "d" * 16)

	def test_equal_results_with_equal_ids_compare(self):
		reordered = rows("a", "b")
		reordered["rows"].reverse()
		outcome = self.compare((rows("a", "b"), None), (reordered, None))
		self.assertEqual(outcome["outcome"], "compared")

	def test_a_difference_only_in_the_ids_is_a_diff(self):
		outcome = self.compare((rows("a"), None), (rows("z"), None))
		self.assertEqual(outcome["outcome"], "diff")
		self.assertEqual(outcome["counts"]["ids_differ"], 1)

	def test_a_difference_in_content_is_a_diff_with_counts_and_digests(self):
		reader = rows("a", "b")
		reader["rows"][1]["remaining"] = "99"
		outcome = self.compare((rows("a", "b"), None), (reader, None))
		self.assertEqual(outcome["outcome"], "diff")
		self.assertEqual(outcome["counts"]["only_today"], 1)
		self.assertEqual(outcome["counts"]["only_reader"], 1)
		self.assertEqual(outcome["digests"], ["d" * 16, "d" * 16])

	def test_a_difference_outside_the_rows_is_a_diff_that_names_the_field(self):
		reader = rows("a")
		reader["canonical_total"] = "11"
		outcome = self.compare((rows("a"), None), (reader, None))
		self.assertEqual(outcome["outcome"], "diff")
		self.assertEqual(outcome["counts"]["fields"], ["canonical_total"])

	def test_a_diff_keeps_at_most_twenty_digests_and_no_names(self):
		today = rows(*[f"t{i}" for i in range(30)])
		outcome = shadow.compare_unit(
			(today, None), (rows(), None), digest=lambda text: f"{abs(hash(text)) % 10**16:016d}"
		)
		self.assertEqual(len(outcome["digests"]), 20)
		self.assertNotIn("ACME-SECRET", json.dumps(outcome))
		self.assertNotIn("V-", json.dumps(outcome))

	def test_only_one_side_refusing_is_a_diff(self):
		refusal = CalendarSourceUnavailable("too_large")
		self.assertEqual(self.compare((rows("a"), None), (None, refusal))["outcome"], "diff")
		self.assertEqual(self.compare((None, refusal), (rows("a"), None))["outcome"], "diff")

	def test_the_same_refusal_agrees_and_different_refusals_differ(self):
		too_large, mismatch = CalendarSourceUnavailable("too_large"), CalendarSourceUnavailable("forbidden")
		self.assertEqual(self.compare((None, too_large), (None, too_large))["outcome"], "agree_refusal")
		self.assertEqual(self.compare((None, too_large), (None, mismatch))["outcome"], "diff")

	def test_a_reader_fallback_is_not_compared(self):
		for reason in ("deadline", "too_many_lines", "control_total"):
			outcome = self.compare((rows("a"), None), (None, ReaderFallback(reason)))
			self.assertEqual((outcome["outcome"], outcome["reason"]), ("not_compared", f"fallback:{reason}"))

	def test_an_ineligible_reader_is_not_compared(self):
		outcome = self.compare((rows("a"), None), (None, ReaderFallback("ineligible")))
		self.assertEqual((outcome["outcome"], outcome["reason"]), ("not_compared", "ineligible"))

	def test_an_unexpected_error_is_not_compared_and_carries_only_its_class(self):
		outcome = self.compare((rows("a"), None), (None, RuntimeError("secret company name")))
		self.assertEqual((outcome["outcome"], outcome["reason"]), ("not_compared", "error:RuntimeError"))
		self.assertNotIn("secret", json.dumps(outcome))


class TestCanonical(TestCase):
	def test_canonical_drops_ids_and_sorts_rows(self):
		first, second = shadow.canonical(rows("a", "b")), shadow.canonical(rows("b", "a"))
		self.assertEqual(first, second)
		self.assertTrue(all("id" not in row for row in first["rows"]))

	def test_canonical_reply_drops_only_generated_at_and_keeps_ids(self):
		reply = {"generated_at": "now", "projection": {"x": 1}, "rows": [{"id": "r1"}]}
		self.assertEqual(shadow.canonical_reply(reply), {"projection": {"x": 1}, "rows": [{"id": "r1"}]})
		self.assertIn("generated_at", reply)

	def test_the_differential_uses_the_one_canonical_and_the_one_lift(self):
		from jarvis.tests import payment_calendar_differential as differential

		self.assertIs(differential._canonical, shadow.canonical)
		self.assertEqual(differential.LIFTED, shadow.LIFTED)
		self.assertNotIn("builtin_reader", vars(differential))


class TestScopesAndUnits(TestCase):
	def test_the_months_are_previous_current_next_in_site_time(self):
		self.assertEqual(shadow.month_keys("2026-11-20"), ("2026-10", "2026-11", "2026-12"))
		self.assertEqual(shadow.month_keys("2026-12-31"), ("2026-11", "2026-12", "2027-01"))
		self.assertEqual(shadow.month_keys("2026-01-01"), ("2025-12", "2026-01", "2026-02"))

	def test_today_is_the_site_date_not_the_utc_date(self):
		with patch("frappe.utils.data.get_system_timezone", return_value="Pacific/Kiritimati"):
			east = shadow._today()
			self.assertEqual(east, frappe.utils.nowdate())
		with patch("frappe.utils.data.get_system_timezone", return_value="Etc/GMT+12"):
			west = shadow._today()
			self.assertEqual(west, frappe.utils.nowdate())
		self.assertNotEqual(east, west)

	def test_a_company_has_its_units_in_a_fixed_order_the_bank_unit_last_where_it_has_one(self):
		sides = [(s, k) for s in ("Payable", "Receivable") for k in ("previous", "current", "next", "window")]
		for major, expected in (("16", [*sides, ("Bank", "all")]), ("15", sides)):
			with self.subTest(major), source_major(major):
				units = shadow.units_for(settings(shadow_list=(COMPANY_B,), served=(COMPANY_A,)))
				size = len(expected)
				self.assertEqual(len(units), 2 * size)
				self.assertEqual(units[0], (COMPANY_A, "Payable", "previous"))
				self.assertEqual([(side, scope) for _, side, scope in units[:size]], expected)
				self.assertEqual({company for company, _, _ in units[size:]}, {COMPANY_B})

	def test_a_company_on_both_lists_is_one_company(self):
		units = shadow.units_for(settings(served=(COMPANY_A,), shadow_list=(COMPANY_A,)))
		self.assertEqual(len(units), per_company())

	def test_the_start_company_rotates_with_the_night_so_no_company_is_always_last(self):
		current = settings(shadow_list=("Co A", "Co B", "Co C"))
		first = {
			night: shadow.units_for(current, night)[0][0]
			for night in ("2031-03-15", "2031-03-16", "2031-03-17", "2031-03-18")
		}
		# Three nights in a row start three different companies; the fourth wraps.
		self.assertEqual(len({first["2031-03-15"], first["2031-03-16"], first["2031-03-17"]}), 3)
		self.assertEqual(first["2031-03-18"], first["2031-03-15"])

	def test_a_rotated_night_keeps_each_company_block_whole_and_the_same_units(self):
		current = settings(shadow_list=("Co A", "Co B", "Co C"))
		plain, rotated = shadow.units_for(current), shadow.units_for(current, "2031-03-16")
		self.assertEqual(sorted(rotated), sorted(plain))
		size = per_company()
		for start in range(0, 3 * size, size):
			self.assertEqual(len({company for company, _, _ in rotated[start : start + size]}), 1)
		self.assertEqual(shadow.units_for(current, "2031-03-16"), rotated)

	def test_no_night_means_no_rotation(self):
		current = settings(shadow_list=("Co B", "Co A"))
		self.assertEqual(shadow.units_for(current)[0][0], "Co A")


class TestUnitsPerMajor(TestCase):
	"""D7a: a v15 source has the eight side units; any other source, and any doubt, nine (fail closed)."""

	def setUp(self):
		frappe.conf["encryption_key"] = MODULE_KEY

	def test_the_side_units_are_the_company_units_without_the_bank_unit(self):
		self.assertEqual(shadow.SIDE_UNITS, shadow.COMPANY_UNITS[:-1])
		self.assertNotIn(shadow.BANK_UNIT, shadow.SIDE_UNITS)
		self.assertEqual((len(shadow.SIDE_UNITS), len(shadow.COMPANY_UNITS)), (8, 9))

	def test_company_units_are_eight_on_a_v15_source_and_nine_on_a_v16_source(self):
		with source_major("15"):
			self.assertEqual(shadow.company_units(), shadow.SIDE_UNITS)
		with source_major("16"):
			self.assertEqual(shadow.company_units(), shadow.COMPANY_UNITS)

	def test_company_units_keep_the_bank_unit_on_any_other_major_and_on_any_error(self):
		cases = {
			"14": source_major("14"),
			"17": source_major("17"),
			"unavailable": patch.object(shadow, "source_profile", side_effect=CalendarSourceUnavailable()),
			"runtime": patch.object(shadow, "source_profile", side_effect=RuntimeError("boom")),
			"attribute": patch.object(shadow, "source_profile", side_effect=AttributeError("major")),
			"import": patch.object(shadow, "source_profile", side_effect=ImportError("erpnext")),
		}
		for name, patcher in cases.items():
			with self.subTest(name), patcher:
				self.assertEqual(shadow.company_units(), shadow.COMPANY_UNITS)

	def test_company_units_let_a_job_timeout_through(self):
		for timeout in TIMEOUTS:
			with (
				self.subTest(timeout.__name__),
				patch.object(shadow, "source_profile", side_effect=timeout),
				self.assertRaises(timeout),
			):
				shadow.company_units()

	def test_the_shadow_runs_on_15_and_16_and_not_on_14(self):
		current = settings(shadow_list=(COMPANY_A,))
		for major, expected in (("15", 8), ("16", 9)):
			with self.subTest(major), source_major(major):
				self.assertEqual(len(shadow._runnable_units(current)), expected)
		with source_major("14"):
			self.assertIsNone(shadow._runnable_units(current))
		with patch.object(shadow, "source_profile", side_effect=CalendarSourceUnavailable()):
			self.assertIsNone(shadow._runnable_units(current))

	def test_each_company_gets_the_units_of_its_major(self):
		current = settings(served=(COMPANY_A,), shadow_list=(COMPANY_B, "Shadow Test Co C"))
		for major, size in (("15", 8), ("16", 9)):
			with self.subTest(major), source_major(major):
				units = shadow.units_for(current, NIGHT)
				self.assertEqual(len(units), 3 * size)
				self.assertEqual(len([unit for unit in units if unit[1] == "Bank"]), 3 if size == 9 else 0)


class TestDispatch(ShadowCase):
	def dispatch(self):
		shadow.dispatch()

	def test_a_night_starts_with_one_job_for_unit_zero(self):
		self.dispatch()
		self.enqueue.assert_called_once()
		args, kwargs = self.enqueue.call_args
		self.assertEqual(args[0], "jarvis.payment_calendar.shadow.run_unit")
		self.assertEqual(kwargs["queue"], "long")
		self.assertEqual(kwargs["timeout"], 600)
		self.assertEqual(kwargs["job_id"], f"pcal-shadow:{NIGHT}:0")
		self.assertTrue(kwargs["deduplicate"])
		self.assertEqual((kwargs["n"], kwargs["night"]), (0, NIGHT))
		self.assertEqual(shadow_state.night_info(NIGHT)["count"], total_units())

	def test_it_does_nothing_in_mode_off_with_empty_lists_without_a_key_or_on_an_unsupported_major(self):
		cases = {
			"off": lambda: setattr(self, "current", settings(mode="off")),
			"empty": lambda: setattr(self, "current", settings(shadow_list=())),
		}
		for name, arrange in cases.items():
			with self.subTest(name):
				arrange()
				self.dispatch()
				self.enqueue.assert_not_called()
				self.assertIsNone(shadow_state.night_info(NIGHT))
				self.current = settings()
		with patch.dict(frappe.conf, {"encryption_key": ""}):
			self.dispatch()
		self.enqueue.assert_not_called()
		with source_major("14"):
			self.dispatch()
		self.enqueue.assert_not_called()

	def test_it_starts_a_night_of_eight_units_per_company_on_v15_and_nine_on_v16(self):
		for major, size in (("15", 8), ("16", 9)):
			with self.subTest(major), source_major(major):
				self.dispatch()
				self.enqueue.assert_called_once()
				self.assertEqual(shadow_state.night_info(NIGHT)["count"], 2 * size)
				self.enqueue.reset_mock()
				frappe.cache.delete_keys(TEST_PREFIX)

	def test_it_runs_while_the_mode_is_on_too(self):
		self.current = settings(mode="on", served=(COMPANY_A,), shadow_list=())
		self.dispatch()
		self.enqueue.assert_called_once()
		self.assertEqual(shadow_state.night_info(NIGHT)["count"], per_company())

	def test_a_held_lease_means_a_unit_is_running_and_dispatch_waits(self):
		token = shadow_state.take_lease()
		self.addCleanup(shadow_state.release_lease, token)
		self.dispatch()
		self.enqueue.assert_not_called()

	def test_a_finished_night_is_not_started_again(self):
		self.start_night()
		shadow_state.set_cursor(NIGHT, total_units())
		self.dispatch()
		self.enqueue.assert_not_called()

	def test_a_killed_unit_is_marked_and_the_chain_resumes_with_the_next_one(self):
		self.start_night()
		shadow_state.set_cursor(NIGHT, 3)
		units = shadow.units_for(self.current)
		company, side, scope = units[3]
		shadow_state.put_record(
			digest(company), NIGHT, f"{side}:{scope}", {"state": "in_progress", "reader_build": BUILD}
		)
		self.dispatch()
		record = self.unit_record(company, f"{side}:{scope}")
		self.assertEqual((record["outcome"], record["reason"]), ("not_compared", "killed"))
		self.assertEqual(shadow_state.cursor(NIGHT), 4)
		self.assertEqual(self.enqueue.call_args.kwargs["job_id"], f"pcal-shadow:{NIGHT}:4")

	def test_a_pending_unit_is_enqueued_again_under_its_own_job_id(self):
		self.start_night()
		shadow_state.set_cursor(NIGHT, 5)
		self.dispatch()
		self.assertEqual(self.enqueue.call_args.kwargs["job_id"], f"pcal-shadow:{NIGHT}:5")
		self.assertTrue(self.enqueue.call_args.kwargs["deduplicate"])

	def test_units_after_the_night_budget_get_time_cap(self):
		self.start_night(started=time() - shadow.NIGHT_BUDGET_S - 5)
		total = total_units()
		shadow_state.set_cursor(NIGHT, total - 2)
		self.dispatch()
		self.enqueue.assert_not_called()
		for n in (total - 2, total - 1):
			company, side, scope = shadow.units_for(self.current)[n]
			record = self.unit_record(company, f"{side}:{scope}")
			self.assertEqual((record["outcome"], record["reason"]), ("not_compared", "time_cap"))
		self.assertEqual(shadow_state.cursor(NIGHT), total)

	def test_the_night_stores_a_digest_of_its_unit_list_not_the_names(self):
		self.dispatch()
		info = shadow_state.night_info(NIGHT)
		self.assertEqual(info["restarts"], 0)
		self.assertRegex(info["units"], r"^[0-9a-f]{16}$")
		for name in (COMPANY_A, COMPANY_B):
			self.assertNotIn(name, info["units"])

	def test_a_changed_company_list_restarts_the_night_once_instead_of_stopping(self):
		self.dispatch()
		shadow_state.set_cursor(NIGHT, 5)
		self.enqueue.reset_mock()
		self.current = settings(shadow_list=(COMPANY_A,))
		self.dispatch()
		info = shadow_state.night_info(NIGHT)
		self.assertEqual((info["count"], info["cursor"], info["restarts"]), (per_company(), 0, 1))
		self.assertEqual(self.enqueue.call_args.kwargs["job_id"], f"pcal-shadow:{NIGHT}:0")
		incomplete = [c for c in self.log_error.call_args_list if c.kwargs["title"] == INCOMPLETE_TITLE]
		self.assertEqual(len(incomplete), 1)
		self.assertIn("reason=units_changed", incomplete[0].kwargs["message"])

	def test_a_swap_of_one_company_for_another_with_the_same_count_also_restarts(self):
		self.dispatch()
		self.enqueue.reset_mock()
		self.current = settings(shadow_list=(COMPANY_A, COMPANY_B + " other"))
		self.dispatch()
		self.assertEqual(shadow_state.night_info(NIGHT)["restarts"], 1)
		self.enqueue.assert_called_once()

	def test_a_second_change_the_same_night_stops_the_chain_with_a_row(self):
		self.dispatch()
		self.current = settings(shadow_list=(COMPANY_A,))
		self.dispatch()
		self.enqueue.reset_mock()
		self.log_error.reset_mock()
		self.current = settings(shadow_list=(COMPANY_B,))
		self.dispatch()
		self.enqueue.assert_not_called()
		self.assertEqual(shadow_state.night_info(NIGHT)["restarts"], 1)
		self.assertEqual(self.log_error.call_args.kwargs["title"], INCOMPLETE_TITLE)
		self.assertIn("reason=units_changed_again", self.log_error.call_args.kwargs["message"])

	def test_a_killed_unit_writes_an_incomplete_row_with_the_digest_and_no_name(self):
		self.start_night()
		shadow_state.set_cursor(NIGHT, 2)
		shadow_state.put_record(
			digest(COMPANY_A), NIGHT, "Payable:next", {"state": "in_progress", "reader_build": BUILD}
		)
		self.dispatch()
		kwargs = self.log_error.call_args.kwargs
		self.assertEqual(kwargs["title"], INCOMPLETE_TITLE)
		self.assertIn("reason=killed", kwargs["message"])
		self.assertIn(f"company={digest(COMPANY_A)}", kwargs["message"])
		self.assertNotIn(COMPANY_A, kwargs["message"])

	def test_the_time_cap_writes_one_incomplete_row_per_company(self):
		self.start_night(started=time() - shadow.NIGHT_BUDGET_S - 5)
		shadow_state.set_cursor(NIGHT, 6)
		self.dispatch()
		rows_written = [c for c in self.log_error.call_args_list if c.kwargs["title"] == INCOMPLETE_TITLE]
		self.assertEqual(len(rows_written), 2)
		self.assertTrue(all("reason=time_cap" in c.kwargs["message"] for c in rows_written))

	def test_the_dispatch_starts_the_night_at_the_rotated_company(self):
		night = "2031-03-16"
		with patch.object(shadow, "_today", return_value=night):
			self.dispatch()
		units = shadow.units_for(self.current, night)
		self.assertEqual(self.enqueue.call_args.kwargs["night"], night)
		self.assertEqual(units[0][0], COMPANY_B)


class TestStorageReads(TestCase):
	def test_record_reads_propagate_both_job_timeouts(self):
		for timeout in TIMEOUTS:
			with (
				self.subTest(timeout.__name__),
				patch.object(frappe.cache, "execute_command", side_effect=timeout),
				self.assertRaises(timeout),
			):
				shadow_state.records("digest", NIGHT)

	def test_day_counts_propagate_both_job_timeouts(self):
		for timeout in TIMEOUTS:
			with (
				self.subTest(timeout.__name__),
				patch.object(frappe.cache, "execute_command", side_effect=timeout),
				self.assertRaises(timeout),
			):
				read_log.day_counts("digest", NIGHT)

	def test_a_cache_failure_still_returns_empty_records_and_counts(self):
		with patch.object(frappe.cache, "execute_command", side_effect=ConnectionError):
			self.assertEqual(shadow_state.records("digest", NIGHT), {})
			self.assertEqual(read_log.day_counts("digest", NIGHT), {})


class TestDailyRow(ShadowCase):
	def test_a_timeout_in_any_daily_step_stops_dispatch(self):
		for timeout in TIMEOUTS:
			for target, name in (
				(routing, "listed_but_missing"),
				(read_log, "day_counts"),
				(read_log, "error_log_once"),
			):
				with (
					self.subTest(timeout=timeout.__name__, step=name),
					patch.object(target, name, side_effect=timeout),
					self.assertRaises(timeout),
				):
					self.count(COMPANY_A, "probe")
					shadow.dispatch()
		self.enqueue.assert_not_called()

	def count(self, company, field, value=1, date=YESTERDAY):
		key = frappe.cache.make_key(f"jarvis:pcal:reader:day:{digest(company)}:{date}")
		frappe.cache.execute_command("HINCRBY", key, field, value)

	def test_failures_of_yesterday_write_one_row_however_often_dispatch_runs(self):
		self.count(COMPANY_A, "fallback:control_total", 2)
		for _ in range(3):
			shadow.dispatch()
		self.assertEqual(self.log_error.call_count, 1)
		kwargs = self.log_error.call_args.kwargs
		self.assertEqual(kwargs["title"], "Payment Calendar reader daily")
		self.assertIn(f"company={digest(COMPANY_A)}", kwargs["message"])
		self.assertIn("fallback:control_total=2", kwargs["message"])
		self.assertNotIn(COMPANY_A, kwargs["message"])

	def test_a_failure_class_with_digits_is_kept(self):
		self.count(COMPANY_A, "reader_exception:Error2Class", 3)
		shadow.dispatch()
		self.assertIn("reader_exception:Error2Class=3", self.log_error.call_args.kwargs["message"])

	def test_the_row_lists_every_counter_served_included_when_any_class_but_served_is_above_zero(self):
		for name, value in (("served", 40), ("probe", 3), ("busy", 1), ("ineligible:column_filter", 9)):
			self.count(COMPANY_A, name, value)
		shadow.dispatch()
		message = self.log_error.call_args.kwargs["message"]
		for part in ("served=40", "probe=3", "busy=1", "ineligible:column_filter=9", "failures=0"):
			self.assertIn(part, message)

	def test_a_listed_company_that_does_not_exist_is_in_the_row_even_with_no_other_counter(self):
		self.missing = (COMPANY_B,)
		shadow.dispatch()
		self.assertEqual(self.log_error.call_count, 1)
		message = self.log_error.call_args.kwargs["message"]
		self.assertIn(f"company={digest(COMPANY_B)}", message)
		self.assertIn("listed_but_missing=1", message)
		self.assertNotIn(COMPANY_B, message)

	def test_the_row_is_the_one_read_log_builds(self):
		self.count(COMPANY_A, "probe", 3)
		expected = read_log.daily_report(digest(COMPANY_A), YESTERDAY, extra={"listed_but_missing": 0})
		shadow.dispatch()
		self.assertEqual(self.log_error.call_args.kwargs["message"], expected)

	def test_a_company_that_was_only_served_writes_no_row(self):
		self.count(COMPANY_A, "served", 12)
		shadow.dispatch()
		self.log_error.assert_not_called()

	def test_a_company_that_was_never_served_because_of_its_size_is_not_silent(self):
		self.count(COMPANY_B, "probe", 30)
		shadow.dispatch()
		self.assertEqual(self.log_error.call_count, 1)
		self.assertIn("probe=30", self.log_error.call_args.kwargs["message"])

	def test_the_row_is_written_before_the_mode_check(self):
		self.current = settings(mode="off")
		self.count(COMPANY_B, "reader_exception:RuntimeError")
		shadow.dispatch()
		self.assertEqual(self.log_error.call_count, 1)

	def test_a_cache_failure_writes_no_row(self):
		self.count(COMPANY_A, "fallback:deadline")
		original = frappe.cache.execute_command

		def failing(*args, **kwargs):
			if args[0] == "SET" and b"errlog" in args[1]:
				raise ConnectionError
			return original(*args, **kwargs)

		with patch.object(frappe.cache, "execute_command", side_effect=failing):
			shadow.dispatch()
		self.log_error.assert_not_called()

	def test_each_company_has_its_own_row(self):
		self.count(COMPANY_A, "fallback:deadline")
		self.count(COMPANY_B, "fallback:deadline")
		shadow.dispatch()
		self.assertEqual(self.log_error.call_count, 2)


class TestRunUnit(ShadowCase):
	def test_a_unit_stores_its_record_advances_the_cursor_and_chains_the_next(self):
		self.start_night()
		self.run_unit(0)
		record = self.unit_record(COMPANY_A, "Payable:previous")
		self.assertEqual(
			(record["state"], record["outcome"], record["reader_build"]), ("done", "compared", BUILD)
		)
		self.assertEqual(shadow_state.cursor(NIGHT), 1)
		self.assertEqual(self.enqueue.call_args.kwargs["job_id"], f"pcal-shadow:{NIGHT}:1")

	def test_the_last_unit_chains_nothing(self):
		self.start_night()
		self.run_unit(total_units() - 1)
		self.enqueue.assert_not_called()
		self.assertEqual(shadow_state.cursor(NIGHT), total_units())

	def test_the_lease_is_held_with_a_token_while_it_runs_and_freed_before_the_next_job(self):
		self.start_night()
		seen = {}

		def measure(*args):
			seen["token"] = shadow_state.lease_value()
			seen["record"] = self.unit_record(COMPANY_A, "Payable:previous")
			return done()

		self.enqueue.side_effect = lambda *a, **k: seen.setdefault(
			"held_at_enqueue", shadow_state.lease_held()
		)
		self.run_unit(0, MagicMock(side_effect=measure))
		self.assertTrue(seen["token"])
		self.assertEqual(seen["record"]["state"], "in_progress")
		self.assertFalse(seen["held_at_enqueue"])
		self.assertFalse(shadow_state.lease_held())

	def test_a_unit_does_not_run_while_another_holds_the_lease(self):
		self.start_night()
		token = shadow_state.take_lease()
		self.addCleanup(shadow_state.release_lease, token)
		measure = self.run_unit(0)
		measure.assert_not_called()
		self.assertTrue(shadow_state.lease_held())

	def test_a_lease_is_released_only_by_its_token(self):
		token = shadow_state.take_lease()
		self.addCleanup(shadow_state.release_lease, token)
		shadow_state.release_lease("not-the-token")
		self.assertTrue(shadow_state.lease_held())
		shadow_state.release_lease(token)
		self.assertFalse(shadow_state.lease_held())

	def test_an_unexpected_error_is_a_not_compared_record_and_an_error_log_row_without_text(self):
		self.start_night()
		self.run_unit(0, MagicMock(side_effect=RuntimeError("Shadow Test Co A leaked")))
		record = self.unit_record(COMPANY_A, "Payable:previous")
		self.assertEqual((record["outcome"], record["reason"]), ("not_compared", "error:RuntimeError"))
		self.assertEqual(self.log_error.call_args.kwargs["title"], DIFF_TITLE)
		self.assertNotIn("leaked", self.log_error.call_args.kwargs["message"])
		self.assertEqual(shadow_state.cursor(NIGHT), 1)

	def test_a_job_timeout_leaves_the_marker_frees_the_lease_and_chains_nothing(self):
		self.start_night()
		with self.assertRaises(JobTimeoutException):
			self.run_unit(0, MagicMock(side_effect=JobTimeoutException()))
		self.assertEqual(self.unit_record(COMPANY_A, "Payable:previous")["state"], "in_progress")
		self.assertFalse(shadow_state.lease_held())
		self.enqueue.assert_not_called()
		self.assertEqual(shadow_state.cursor(NIGHT), 0)
		shadow.dispatch()  # the resume cron
		self.assertEqual(self.unit_record(COMPANY_A, "Payable:previous")["reason"], "killed")
		self.assertEqual(self.enqueue.call_args.kwargs["job_id"], f"pcal-shadow:{NIGHT}:1")

	def test_a_diff_writes_one_error_log_row_per_unit_and_night_with_its_counts(self):
		self.start_night()
		diff = done("diff", counts={"only_today": 1}, digests=["d" * 16])
		self.run_unit(0, MagicMock(return_value=diff))
		self.run_unit(1, MagicMock(return_value=diff))
		self.assertEqual(self.log_error.call_count, 2)
		messages = [call.kwargs["message"] for call in self.log_error.call_args_list]
		self.assertIn("unit=Payable:previous", messages[0])
		self.assertIn("unit=Payable:current", messages[1])
		for message in messages:
			self.assertIn(f"company={digest(COMPANY_A)}", message)
			self.assertIn('counts={"only_today": 1}', message)
			self.assertIn(f"digests={['d' * 16]}", message)
			self.assertNotIn(COMPANY_A, message)

	def test_the_same_unit_diffing_again_the_same_night_writes_no_second_row(self):
		self.start_night()
		diff = done("diff", counts={"only_today": 1})
		self.run_unit(0, MagicMock(return_value=diff))
		shadow_state.set_cursor(NIGHT, 0)
		shadow_state.put_record(digest(COMPANY_A), NIGHT, "Payable:previous", {**diff, "state": "retry"})
		self.run_unit(0, MagicMock(return_value=diff))
		self.assertEqual(self.log_error.call_count, 1)

	def test_a_unit_writes_one_info_line_with_digest_outcome_and_times_and_no_name(self):
		self.start_night()
		record = done(today_ms=120, reader_ms=45)
		with patch.object(frappe, "logger") as logger:
			self.run_unit(0, MagicMock(return_value=record))
		logger.assert_called_with("payment_calendar")
		line = logger.return_value.info.call_args.args[0]
		for part in (
			f"company={digest(COMPANY_A)}",
			"unit=Payable:previous",
			"outcome=compared",
			"today_ms=120",
			"reader_ms=45",
		):
			self.assertIn(part, line)
		self.assertNotIn(COMPANY_A, line)
		self.assertEqual(logger.return_value.info.call_count, 1)

	def test_a_compared_unit_writes_no_error_log_row(self):
		self.start_night()
		self.run_unit(0)
		self.log_error.assert_not_called()

	def test_an_already_finished_unit_is_not_run_again(self):
		self.start_night()
		shadow_state.put_record(digest(COMPANY_A), NIGHT, "Payable:previous", done())
		measure = self.run_unit(0)
		measure.assert_not_called()
		self.assertEqual(self.enqueue.call_args.kwargs["job_id"], f"pcal-shadow:{NIGHT}:1")

	def test_a_unit_after_the_night_budget_is_capped_not_run(self):
		self.start_night(started=time() - shadow.NIGHT_BUDGET_S - 5)
		measure = self.run_unit(2)
		measure.assert_not_called()
		self.assertEqual(self.unit_record(COMPANY_A, "Payable:next")["reason"], "time_cap")

	def test_mode_off_stops_the_unit(self):
		self.start_night()
		self.current = settings(mode="off")
		self.assertEqual(self.run_unit(0).call_count, 0)
		self.enqueue.assert_not_called()

	def test_a_changed_list_restarts_the_night_once_and_the_unit_runs_on_the_new_list(self):
		self.start_night(units_hash="0" * 16)
		self.assertEqual(self.run_unit(0).call_count, 1)
		self.assertEqual(shadow_state.night_info(NIGHT)["restarts"], 1)
		self.assertEqual(shadow_state.night_info(NIGHT)["cursor"], 1)

	def test_a_second_mismatch_stops_the_unit(self):
		self.start_night(units_hash="0" * 16, restarts=1)
		self.assertEqual(self.run_unit(0).call_count, 0)
		self.enqueue.assert_not_called()

	def test_a_unit_chain_covers_the_rotated_order(self):
		night = "2031-03-16"
		units = shadow.units_for(self.current, night)
		measure = MagicMock(return_value=done())
		with patch.object(shadow, "_measure", measure):
			shadow.run_unit(0, night)
		self.assertEqual(measure.call_args.args[0], units[0][0])
		self.assertEqual(units[0][0], COMPANY_B)

	def test_the_lease_outlives_a_unit_the_queue_kills_late(self):
		# RQ kills a hung job at its timeout plus a grace; the lease must still be held until then.
		self.assertGreaterEqual(shadow_state.LEASE_TTL, 900)
		self.assertGreater(shadow_state.LEASE_TTL, shadow.UNIT_TIMEOUT_S + 60)
		token = shadow_state.take_lease()
		self.addCleanup(shadow_state.release_lease, token)
		ttl = frappe.cache.execute_command("TTL", frappe.cache.make_key(shadow_state.lease_key()))
		self.assertGreater(ttl, 890)

	def test_a_job_timeout_reaches_the_runner_as_a_fresh_exception_with_no_names_in_its_traceback(self):
		self.start_night()

		def measure(company, side, scope):
			secret_party = "PARTY-" + company  # a local of a frame under the unit
			raise JobTimeoutException(secret_party)

		with patch.dict(frappe.conf, {"developer_mode": 1}), self.assertRaises(JobTimeoutException) as raised:
			self.run_unit(0, MagicMock(side_effect=measure))
		error = raised.exception
		self.assertIsNone(error.__cause__)
		self.assertTrue(error.__suppress_context__)
		self.assertEqual(error.args, ())
		# What Frappe's job runner stores in developer mode: the traceback with the locals of every frame.
		try:
			raise error
		except JobTimeoutException:
			report = frappe.utils.get_traceback(with_context=True)
		self.assertNotIn(COMPANY_A, report)
		self.assertNotIn("PARTY-", report)
		for frame, _ in traceback.walk_tb(error.__traceback__):
			self.assertNotIn(COMPANY_A, repr(frame.f_locals))
		self.assertEqual(self.unit_record(COMPANY_A, "Payable:previous")["state"], "in_progress")
		self.assertFalse(shadow_state.lease_held())

	def test_a_plain_timeout_error_is_fresh_too(self):
		self.start_night()
		with self.assertRaises(TimeoutError) as raised:
			self.run_unit(0, MagicMock(side_effect=TimeoutError("secret " + COMPANY_A)))
		self.assertEqual(raised.exception.args, ())

	def test_a_transient_database_error_is_retryable_and_writes_no_row(self):
		self.start_night()
		retry = done("not_compared", "error_transient", state="retry")
		self.run_unit(0, MagicMock(return_value=retry))
		record = self.unit_record(COMPANY_A, "Payable:previous")
		self.assertEqual((record["state"], record["attempts"]), ("retry", 1))
		self.log_error.assert_not_called()
		self.assertEqual(shadow_state.cursor(NIGHT), 1)

	def test_a_unit_in_retry_state_runs_again_and_a_success_replaces_it(self):
		self.start_night()
		shadow_state.put_record(
			digest(COMPANY_A),
			NIGHT,
			"Payable:previous",
			done("not_compared", "error_transient", state="retry", attempts=1),
		)
		measure = self.run_unit(0)
		measure.assert_called_once()
		self.assertEqual(self.unit_record(COMPANY_A, "Payable:previous")["outcome"], "compared")

	def test_the_second_transient_failure_ends_the_unit_as_done(self):
		self.start_night()
		shadow_state.put_record(
			digest(COMPANY_A),
			NIGHT,
			"Payable:previous",
			done("not_compared", "error_transient", state="retry", attempts=1),
		)
		retry = done("not_compared", "error_transient", state="retry")
		self.run_unit(0, MagicMock(return_value=retry))
		record = self.unit_record(COMPANY_A, "Payable:previous")
		self.assertEqual(
			(record["state"], record["attempts"], record["reason"]), ("done", 2, "error_transient")
		)

	def test_a_retry_unit_run_moves_neither_the_cursor_nor_the_chain(self):
		self.start_night()
		shadow_state.set_cursor(NIGHT, total_units())
		shadow_state.put_record(
			digest(COMPANY_A),
			NIGHT,
			"Payable:previous",
			done("not_compared", "error_transient", state="retry", attempts=1),
		)
		with patch.object(shadow, "_measure", MagicMock(return_value=done())):
			shadow.run_unit(0, NIGHT, retry=True)
		self.assertEqual(shadow_state.cursor(NIGHT), total_units())
		self.enqueue.assert_not_called()

	def test_a_finished_night_re_enqueues_a_retry_unit_under_its_own_job_id(self):
		self.start_night()
		shadow_state.set_cursor(NIGHT, total_units())
		shadow_state.put_record(
			digest(COMPANY_A),
			NIGHT,
			"Payable:next",
			done("not_compared", "error_transient", state="retry", attempts=1),
		)
		shadow.dispatch()
		self.assertEqual(self.enqueue.call_args.kwargs["job_id"], f"pcal-shadow:{NIGHT}:2:r1")
		self.assertIs(self.enqueue.call_args.kwargs["retry"], True)

	def test_a_finished_night_without_retry_units_enqueues_nothing(self):
		self.start_night()
		shadow_state.set_cursor(NIGHT, total_units())
		shadow_state.put_record(digest(COMPANY_A), NIGHT, "Payable:next", done())
		shadow.dispatch()
		self.enqueue.assert_not_called()

	def test_a_killed_retry_run_leaves_a_retry_record_with_the_attempt_counted_not_a_stuck_marker(self):
		self.start_night()
		shadow_state.set_cursor(NIGHT, total_units())
		shadow_state.put_record(
			digest(COMPANY_A),
			NIGHT,
			"Payable:previous",
			done("not_compared", "error_transient", state="retry", attempts=1),
		)
		with self.assertRaises(JobTimeoutException):
			with patch.object(shadow, "_measure", MagicMock(side_effect=JobTimeoutException())):
				shadow.run_unit(0, NIGHT, retry=True)
		record = self.unit_record(COMPANY_A, "Payable:previous")
		self.assertEqual((record["state"], record["attempts"]), ("retry", 2))
		self.assertFalse(shadow_state.lease_held())

	def test_a_retry_unit_out_of_attempts_is_closed_as_done_and_not_enqueued_again(self):
		self.start_night()
		shadow_state.set_cursor(NIGHT, total_units())
		shadow_state.put_record(
			digest(COMPANY_A),
			NIGHT,
			"Payable:next",
			done("not_compared", "error_transient", state="retry", attempts=shadow.RETRY_MAX),
		)
		shadow.dispatch()
		self.enqueue.assert_not_called()
		record = self.unit_record(COMPANY_A, "Payable:next")
		self.assertEqual((record["state"], record["reason"]), ("done", "error_transient"))

	def test_a_failed_row_write_does_not_skip_the_commit_or_the_next_unit(self):
		self.start_night()
		diff = done("diff", counts={"only_today": 1})
		with patch.object(read_log, "error_log_once", side_effect=RuntimeError("db blip")):
			self.run_unit(0, MagicMock(return_value=diff))
		self.assertEqual(self.unit_record(COMPANY_A, "Payable:previous")["outcome"], "diff")
		self.assertEqual(shadow_state.cursor(NIGHT), 1)
		self.assertEqual(self.enqueue.call_args.kwargs["job_id"], f"pcal-shadow:{NIGHT}:1")
		frappe.db.commit.assert_called()

	def test_a_job_timeout_in_the_row_write_still_propagates(self):
		self.start_night()
		with patch.object(read_log, "error_log_once", side_effect=JobTimeoutException()):
			with self.assertRaises(JobTimeoutException):
				self.run_unit(0, MagicMock(return_value=done("diff")))

	def test_a_shadow_fallback_writes_one_row_per_company_night_and_reason(self):
		self.start_night()
		fallback = done("not_compared", "fallback:control_total")
		self.run_unit(0, MagicMock(return_value=fallback))
		self.run_unit(1, MagicMock(return_value=fallback))
		rows_written = [c for c in self.log_error.call_args_list if c.kwargs["title"] == FALLBACK_TITLE]
		self.assertEqual(len(rows_written), 1)
		message = rows_written[0].kwargs["message"]
		self.assertIn("reason=fallback:control_total", message)
		self.assertIn(f"company={digest(COMPANY_A)}", message)
		self.assertNotIn(COMPANY_A, message)

	def test_an_ineligible_unit_and_a_size_skip_write_a_fallback_row(self):
		self.start_night()
		self.run_unit(0, MagicMock(return_value=done("not_compared", "ineligible")))
		self.run_unit(1, MagicMock(return_value=done("not_compared", "shadow_too_large")))
		titles = [c.kwargs["title"] for c in self.log_error.call_args_list]
		self.assertEqual(titles, [FALLBACK_TITLE, FALLBACK_TITLE])

	def test_a_bank_unit_that_could_not_prove_the_one_pass_writes_a_fallback_row_per_reason(self):
		for reason in ("unpinned", "one_pass_unavailable"):
			record = done("not_compared", reason)
			shadow._write_unit_row(digest(COMPANY_A), NIGHT, "Bank:all", record)
		rows_written = [(c.kwargs["title"], c.kwargs["message"]) for c in self.log_error.call_args_list]
		self.assertEqual([title for title, _ in rows_written], [FALLBACK_TITLE, FALLBACK_TITLE])
		self.assertIn("reason=unpinned", rows_written[0][1])
		self.assertIn("reason=one_pass_unavailable", rows_written[1][1])

	def test_a_source_change_and_a_kill_marker_write_no_fallback_row(self):
		self.start_night()
		self.run_unit(0, MagicMock(return_value=done("not_compared", "source_changed")))
		self.log_error.assert_not_called()

	def test_records_are_json_so_a_redis_failure_raises_instead_of_vanishing(self):
		original = frappe.cache.execute_command

		def failing(*args, **kwargs):
			if args[0] in ("HSET", "EXPIRE"):
				raise ConnectionError
			return original(*args, **kwargs)

		with (
			patch.object(frappe.cache, "execute_command", side_effect=failing),
			self.assertRaises(ConnectionError),
		):
			shadow_state.put_record(digest(COMPANY_A), NIGHT, "Payable:next", done())
		shadow_state.put_record(
			digest(COMPANY_A), NIGHT, "Payable:next", done(counts={"rows": 3}, digests=["a"])
		)
		self.assertEqual(
			shadow_state.records(digest(COMPANY_A), NIGHT)["Payable:next"]["counts"], {"rows": 3}
		)

	def store_a_record(self):
		"""One stored record, written the way a unit writes it, so these cases need no unit run."""
		self.start_night()
		shadow._store(digest(COMPANY_A), NIGHT, "Payable:previous", shadow._not_compared("test"))

	def test_records_keys_are_under_the_persistent_prefix_with_a_ttl(self):
		self.store_a_record()
		name = shadow_state.record_key(digest(COMPANY_A), NIGHT)
		persistent = frappe.get_hooks("persistent_cache_keys")
		for key in (name, shadow_state.lease_key(), shadow_state.night_key(NIGHT)):
			self.assertTrue(key.startswith("jarvis:pcal:"), key)
			self.assertTrue(any(key.startswith(prefix) for prefix in persistent), key)
		ttl = frappe.cache.execute_command("TTL", frappe.cache.make_key(name))
		self.assertTrue(34 * 86400 < ttl <= 35 * 86400, ttl)

	def test_records_survive_a_full_cache_clear(self):
		self.store_a_record()
		frappe.clear_cache()
		self.assertIn("Payable:previous", shadow_state.records(digest(COMPANY_A), NIGHT))
		self.assertIsNotNone(shadow_state.night_info(NIGHT))


class TestUnitErrorsOnV15(ShadowCase):
	"""AC-8a: on a v15 source a side unit's read error is a record, and the chain goes on to the next unit."""

	def setUp(self):
		super().setUp()
		scope = {"anchor": NIGHT, "window_start": NIGHT, "window_end": NIGHT}
		for target in (
			source_major("15"),
			patch.object(shadow, "_scope", return_value=scope),
			patch.object(shadow, "consistent_read", self.view),
		):
			target.start()

	@contextmanager
	def view(self):
		yield {}

	def fail_unit(self, error, n=0):
		"""Run unit `n` through the real `_measure` and `_in_view`, with the side read raising `error`."""
		self.start_night()
		with patch.object(shadow, "_read_sides", side_effect=error):
			self.run_unit(n, measure=shadow._measure)

	def test_a_database_error_in_the_read_is_a_retryable_record_and_the_chain_goes_on(self):
		self.fail_unit(frappe.db.OperationalError(2013, "lost"))
		record = self.unit_record(COMPANY_A, "Payable:previous")
		self.assertEqual(
			(record["state"], record["outcome"], record["reason"], record["attempts"]),
			("retry", "not_compared", "error_transient", 1),
		)
		self.log_error.assert_not_called()
		self.assertEqual(shadow_state.cursor(NIGHT), 1)
		self.assertEqual(self.enqueue.call_args.kwargs["job_id"], f"pcal-shadow:{NIGHT}:1")

	def test_any_other_error_in_the_read_is_a_done_record_with_its_class_and_the_chain_goes_on(self):
		self.fail_unit(ValueError("Shadow Test Co A leaked"))
		record = self.unit_record(COMPANY_A, "Payable:previous")
		self.assertEqual((record["state"], record["reason"]), ("done", "error:ValueError"))
		self.assertEqual(self.log_error.call_args.kwargs["title"], DIFF_TITLE)
		self.assertNotIn("leaked", self.log_error.call_args.kwargs["message"])
		self.assertEqual(self.enqueue.call_args.kwargs["job_id"], f"pcal-shadow:{NIGHT}:1")

	def test_the_chain_goes_from_the_last_side_unit_of_a_company_to_the_next_company(self):
		self.start_night()
		self.run_unit(7)
		self.assertEqual(self.enqueue.call_args.kwargs["job_id"], f"pcal-shadow:{NIGHT}:8")
		self.assertEqual(shadow.units_for(self.current)[8], (COMPANY_B, "Payable", "previous"))

	def test_the_last_unit_of_the_night_is_the_sixteenth(self):
		self.start_night()
		self.run_unit(15)
		self.enqueue.assert_not_called()
		self.assertEqual(shadow_state.cursor(NIGHT), 16)


class TestMeasure(ShadowCase):
	"""One unit with the two reads patched: the view, the caps, the user and what is stored."""

	def setUp(self):
		super().setUp()
		self.clock = Clock()
		self.events = []
		self.in_view = False
		# `normalize_scope` checks that the company exists: a CI site has none, so this test makes one (bare, in
		# its own transaction; the commit is patched and the rows are deleted at the end).
		require_calendar_test_site()
		self.fx = CalendarFixtures()
		self.addCleanup(self.drop_fixture_rows)
		self.company = self.fx.company
		self.addCleanup(purge_real_keys, self.company)
		# One date for the fixtures, the scope check and the month assertions: a run over midnight keeps it.
		clock = ExitStack()
		clock.enter_context(frozen_clock(frappe.utils.now()[:19]))
		self.addCleanup(clock.close)
		patch.object(shadow, "_today", frappe.utils.nowdate).start()  # normalize_scope checks the real date
		patch.object(shadow, "monotonic", self.clock).start()
		patch.object(routing, "monotonic", self.clock).start()  # routing._ms times the reads
		patch.object(shadow, "consistent_read", self.view).start()
		patch.object(shadow, "_rss_mb", return_value=10.0).start()
		patch.object(today_sources, "_ledger_rows_exceed", return_value=False).start()
		self.today = MagicMock(side_effect=self.read_today)
		self.reader = MagicMock(side_effect=self.read_reader)
		patch.object(shadow, "today_unguarded", self.today).start()
		patch.object(shadow.builtin_reader, "read_obligations", self.reader).start()

	def drop_fixture_rows(self):
		for doctype, name in reversed(self.fx.created):
			frappe.db.delete(doctype, {"name": name})

	@contextmanager
	def view(self):
		self.views = getattr(self, "views", 0) + 1
		self.in_view = True
		try:
			yield {}
		finally:
			self.in_view = False

	def read_today(self, *args, **kwargs):
		self.assertTrue(self.in_view, "today's read ran outside the view")
		self.assertEqual(frappe.session.user, "Administrator")
		return rows("a")

	def read_reader(self, *args, **kwargs):
		self.assertTrue(self.in_view, "the reader ran outside the view")
		self.assertEqual(frappe.session.user, "Administrator")
		return rows("a")

	def measure(self, side="Payable", scope="current"):
		return shadow._measure(self.company, side, scope)

	def test_both_reads_run_in_one_view_and_compare(self):
		record = self.measure()
		self.assertEqual(self.views, 1)
		self.assertEqual(record["outcome"], "compared")
		self.assertEqual(record["reader_build"], BUILD)
		self.assertFalse(record["would_deadline"])
		self.today.assert_called_once()
		self.reader.assert_called_once()

	def counting_today(self, vouchers):
		def read(*args, **kwargs):
			today_sources._voucher_sink["vouchers"] = vouchers
			return rows("a")

		return read

	def test_a_side_record_says_whether_todays_guarded_read_would_refuse(self):
		self.assertIs(self.measure()["over_guard"], True)  # a read that counted nothing: the safe side
		self.today.side_effect = self.counting_today(3)
		with patch.object(today_sources, "MAX_VOUCHERS", 2):
			self.assertIs(self.measure()["over_guard"], True)
		with patch.object(today_sources, "MAX_VOUCHERS", 3):
			self.assertIs(self.measure()["over_guard"], False)

	def test_the_reads_get_the_scope_of_the_unit(self):
		self.measure("Receivable", "next")
		args = self.today.call_args.args
		self.assertEqual((args[0], args[1]), (self.company, "Receivable"))
		first, last = args[3], args[4]
		self.assertEqual(first[:7], shadow.month_keys(frappe.utils.nowdate())[2])
		self.assertEqual(last[:7], first[:7])
		self.measure("Receivable", "window")
		args = self.today.call_args.args
		self.assertLess(args[3], args[4])
		self.assertGreater(len(args[4]), 0)
		self.assertNotEqual(args[3][:7], args[4][:7])

	def test_the_reader_has_a_sixty_second_stop_and_the_user_is_restored(self):
		frappe.set_user("Guest")
		self.addCleanup(frappe.set_user, "Administrator")
		self.measure()
		self.assertEqual(frappe.session.user, "Guest")
		deadline = self.reader.call_args.kwargs["deadline"]
		self.assertAlmostEqual(deadline - self.clock.now, shadow.READER_STOP_S, delta=1)
		self.assertIsInstance(self.reader.call_args.kwargs["stats"], dict)

	def test_a_ledger_over_the_cap_is_not_compared_and_neither_read_runs(self):
		with patch.object(today_sources, "_ledger_rows_exceed", return_value=True) as probe:
			record = self.measure()
		self.assertEqual(probe.call_args.args[3], shadow.SHADOW_LEDGER_CAP)
		self.assertEqual((record["outcome"], record["reason"]), ("not_compared", "shadow_too_large"))
		self.today.assert_not_called()
		self.reader.assert_not_called()

	def test_the_shadow_ledger_cap_is_todays_own_guard_so_the_oracle_read_stays_bounded(self):
		self.assertEqual(shadow.SHADOW_LEDGER_CAP, today_sources.MAX_LEDGER_ROWS)
		self.assertEqual(shadow.WOULD_DEADLINE_S, routing.READER_DEADLINE_S)
		self.assertNotIn("ERROR_LOG_WINDOW", vars(shadow))
		self.assertNotIn("_ms", vars(shadow))  # routing's helper is the one
		self.assertEqual(shadow_state.RECORD_TTL, read_log.COUNTER_TTL_S)

	def test_the_probe_runs_before_the_oracle_read(self):
		order = []
		with patch.object(
			today_sources, "_ledger_rows_exceed", side_effect=lambda *a: order.append("probe") or False
		):
			self.today.side_effect = lambda *a, **k: order.append("oracle") or rows("a")
			self.measure()
		self.assertEqual(order[:2], ["probe", "oracle"])

	def test_memory_over_the_cap_between_the_reads_skips_the_reader(self):
		with patch.object(shadow, "_rss_mb", side_effect=[10.0, shadow.RSS_CAP_MB + 1]):
			record = self.measure()
		self.assertEqual((record["outcome"], record["reason"]), ("not_compared", "rss_cap"))
		self.today.assert_called_once()
		self.reader.assert_not_called()

	def test_memory_over_the_cap_before_the_oracle_skips_both_reads(self):
		with patch.object(shadow, "_rss_mb", return_value=shadow.RSS_CAP_MB + 1):
			record = self.measure()
		self.assertEqual((record["outcome"], record["reason"]), ("not_compared", "rss_cap"))
		self.today.assert_not_called()
		self.reader.assert_not_called()

	def test_a_reader_that_ran_past_thirty_seconds_sets_would_deadline(self):
		self.reader.side_effect = lambda *a, **k: (self.clock.advance(31), rows("a"))[1]
		record = self.measure()
		self.assertTrue(record["would_deadline"])
		self.assertEqual(record["outcome"], "compared")

	def test_a_fast_reader_does_not_set_would_deadline(self):
		self.reader.side_effect = lambda *a, **k: (self.clock.advance(29), rows("a"))[1]
		self.assertFalse(self.measure()["would_deadline"])

	def test_a_reader_fallback_is_not_compared(self):
		self.reader.side_effect = ReaderFallback("deadline")
		record = self.measure()
		self.assertEqual((record["outcome"], record["reason"]), ("not_compared", "fallback:deadline"))

	def test_a_broken_view_is_source_changed(self):
		@contextmanager
		def broken():
			yield {}
			raise CalendarSourceUnavailable("source_changed")

		with patch.object(shadow, "consistent_read", broken):
			record = self.measure()
		self.assertEqual((record["outcome"], record["reason"]), ("not_compared", "source_changed"))

	def test_a_lost_connection_in_a_read_is_a_retryable_record_not_a_fallback(self):
		for error in (
			frappe.db.OperationalError(2013, "lost"),
			interface_error(),
			frappe.QueryDeadlockError("deadlock"),
			frappe.QueryTimeoutError("timeout"),
		):
			with self.subTest(type(error).__name__):
				self.today.side_effect = error
				record = self.measure()
				self.assertEqual(
					(record["state"], record["outcome"], record["reason"]),
					("retry", "not_compared", "error_transient"),
				)

	def test_a_transient_error_in_the_reader_is_retryable_too(self):
		self.reader.side_effect = frappe.db.OperationalError(2013, "lost")
		record = self.measure()
		self.assertEqual((record["state"], record["reason"]), ("retry", "error_transient"))

	def test_any_other_error_is_a_done_error_record_with_its_class(self):
		self.reader.side_effect = RuntimeError("boom")
		record = self.measure()
		self.assertEqual((record["state"], record["reason"]), ("done", "error:RuntimeError"))

	def test_the_shadow_no_longer_imports_the_view_lost_test(self):
		self.assertNotIn("is_view_lost", vars(shadow))

	def test_the_two_reads_are_compared_after_the_view_is_closed(self):
		seen = []
		original = shadow.compare_unit

		def compare(*args, **kwargs):
			seen.append(self.in_view)
			return original(*args, **kwargs)

		with patch.object(shadow, "compare_unit", compare):
			self.assertEqual(self.measure()["outcome"], "compared")
		self.assertEqual(seen, [False])

	def test_a_job_timeout_in_a_read_propagates(self):
		self.reader.side_effect = JobTimeoutException()
		with self.assertRaises(JobTimeoutException):
			self.measure()

	def test_nothing_is_written_while_the_view_is_open(self):
		self.current = settings(shadow_list=(self.company,))
		self.today.side_effect = lambda *a, **k: rows("a", "b")
		self.reader.side_effect = lambda *a, **k: rows("a")

		def guarded(original):
			def wrapper(*args, **kwargs):
				self.assertFalse(self.in_view, "a write ran inside the view")
				return original(*args, **kwargs)

			return wrapper

		with (
			patch.object(shadow_state, "put_record", guarded(shadow_state.put_record)),
			patch.object(shadow.read_log, "error_log_once", guarded(read_log.error_log_once)),
			patch.object(frappe.cache, "execute_command", guarded(frappe.cache.execute_command)),
		):
			shadow.run_unit(0, NIGHT)
		record = shadow_state.records(digest(self.company), NIGHT)["Payable:previous"]
		self.assertEqual(record["outcome"], "diff")
		self.assertEqual(self.views, 1)

	def test_a_measured_unit_is_stored_without_names_or_rows(self):
		self.current = settings(shadow_list=(self.company,))
		shadow.run_unit(1, NIGHT)
		record = shadow_state.records(digest(self.company), NIGHT)["Payable:current"]
		text = json.dumps(record)
		self.assertNotIn(self.company, text)
		self.assertNotIn("ACME-SECRET", text)
		self.assertNotIn("V-a", text)


class RealShadowCase(TestCase):
	"""Real fixtures, the real view and the real reader (committed rows, as the snapshot tests)."""

	def setUp(self):
		require_calendar_test_site()
		frappe.conf["encryption_key"] = MODULE_KEY
		frappe.set_user("Administrator")
		self.fx = CalendarFixtures()
		self.fx.invoice((100,))
		self.fx.invoice((100,), side="Receivable")
		self.fx.fiscal_year()
		self.fx.gl(1000)
		# A reader read falls back with `control_total` when an invoice header is stale against the ledger.
		sync_outstanding(self.fx.company)
		frappe.db.commit()
		key_prefix()
		patch.object(
			routing, "reader_settings", return_value=settings(shadow_list=(self.fx.company,))
		).start()
		self.addCleanup(patch.stopall)
		self.addCleanup(self.cleanup_rows)
		self.addCleanup(purge_real_keys, self.fx.company)

	def cleanup_rows(self):
		frappe.db.rollback()
		for doctype, name in reversed(self.fx.created):
			frappe.db.delete(doctype, {"name": name})
		frappe.db.commit()
		frappe.cache.hdel("fiscal_years", self.fx.company)
		frappe.clear_document_cache("Company", self.fx.company)

	def window_args(self, side="Payable"):
		start = frappe.utils.add_days(self.fx.today, -30)
		return (self.fx.company, side, self.fx.today, start, frappe.utils.add_days(self.fx.today, 40))


def purge_real_keys(company):
	"""The keys of a company other than the two test names: records under the test prefix, windows, counters."""
	frappe.cache.delete_keys(TEST_PREFIX)
	purge_digest_keys(company)


class TestTodayUnguarded(RealShadowCase):
	def test_below_the_guard_it_is_todays_read(self):
		today = today_sources.read_obligations(*self.window_args())
		self.assertEqual(shadow.today_unguarded(*self.window_args()), today)

	def test_the_voucher_count_is_there_when_todays_guarded_read_refuses(self):
		with patch.object(today_sources, "MAX_VOUCHERS", 0), today_sources.voucher_count() as counted:
			with self.assertRaises(CalendarSourceUnavailable) as raised:
				today_sources.read_obligations(*self.window_args())
		self.assertEqual(raised.exception.code, "too_large")
		self.assertGreater(counted["vouchers"], 0)

	def test_above_the_guard_it_is_the_lifted_read_and_the_guards_come_back(self):
		below = today_sources.read_obligations(*self.window_args())
		with (
			patch.object(today_sources, "MAX_VOUCHERS", 0),
			patch.object(today_sources, "MAX_LEDGER_ROWS", 0),
		):
			with self.assertRaises(CalendarSourceUnavailable) as raised:
				today_sources.read_obligations(*self.window_args())
			self.assertEqual(raised.exception.code, "too_large")
			lifted = shadow.today_unguarded(*self.window_args())
			self.assertEqual((today_sources.MAX_VOUCHERS, today_sources.MAX_LEDGER_ROWS), (0, 0))
		self.assertEqual(shadow.canonical(lifted), shadow.canonical(below))


class TestRealUnit(RealShadowCase):
	def run_real(self, n):
		shadow_state.start_night(NIGHT, per_company())
		with patch("frappe.enqueue"):
			shadow.run_unit(n, NIGHT)
		return shadow_state.records(digest(self.fx.company), NIGHT)

	# The fixture terms fall due 10 and 20 days from today. The window scope covers them on any day of the
	# month; a month scope would hold no due voucher late in the month.
	def test_a_real_unit_compares_the_reader_with_todays_read(self):
		records = self.run_real(3)  # Payable:window
		record = records["Payable:window"]
		self.assertEqual((record["outcome"], record.get("reason")), ("compared", None), record)
		self.assertGreater(record["counts"]["rows"], 0)
		self.assertIs(record["over_guard"], False)

	def test_above_todays_guard_the_reader_is_compared_with_the_lifted_read(self):
		with (
			patch.object(today_sources, "MAX_VOUCHERS", 0),
			patch.object(today_sources, "MAX_LEDGER_ROWS", 0),
		):
			records = self.run_real(7)  # Receivable:window
		self.assertEqual(records["Receivable:window"]["outcome"], "compared", records)
		self.assertIs(records["Receivable:window"]["over_guard"], True)


class TestVoucherCount(TestCase):
	"""`sources.voucher_count()`: how the shadow learns how many vouchers today's read held."""

	def test_it_yields_a_fresh_dict_and_puts_the_previous_sink_back(self):
		before = today_sources._voucher_sink
		with today_sources.voucher_count() as sink:
			self.assertEqual(sink, {})
			self.assertIs(today_sources._voucher_sink, sink)
		self.assertIs(today_sources._voucher_sink, before)

	def test_it_puts_the_previous_sink_back_when_the_read_raises(self):
		before = today_sources._voucher_sink
		with self.assertRaises(RuntimeError), today_sources.voucher_count():
			raise RuntimeError("boom")
		self.assertIs(today_sources._voucher_sink, before)

	def test_nested_use_puts_the_outer_sink_back(self):
		with today_sources.voucher_count() as outer:
			with today_sources.voucher_count() as inner:
				self.assertIsNot(inner, outer)
				self.assertIs(today_sources._voucher_sink, inner)
			self.assertIs(today_sources._voucher_sink, outer)


class TestOverGuard(TestCase):
	"""D7b: `over_guard` is the lifted read's voucher count against the SAVED guard."""

	ARGS = ("Any Company", "Payable", "2031-03-15", "2031-03-01", "2031-03-31")

	def setUp(self):
		for target in (
			patch.object(today_sources, "_ledger_rows_exceed", return_value=False),
			patch.object(shadow, "_rss_mb", return_value=10.0),
			patch.object(shadow, "_read_reader", return_value=rows("a")),
		):
			target.start()
			self.addCleanup(target.stop)

	def over_guard(self, today):
		with patch.object(shadow, "today_unguarded", today):
			return shadow._read_sides(self.ARGS)[2]["over_guard"]

	@staticmethod
	def counting(vouchers, then=None):
		"""A fake `today_unguarded`: it writes the count into the active sink while the guards are lifted."""

		def read(*args, **kwargs):
			with shadow.lifted_guards():
				today_sources._voucher_sink["vouchers"] = vouchers
			if then:
				raise then
			return rows("a")

		return read

	def test_it_is_true_above_the_guard_and_false_at_or_below_it(self):
		with patch.object(today_sources, "MAX_VOUCHERS", 5):
			for count, expected in ((6, True), (5, False), (4, False), (0, False)):
				with self.subTest(count):
					self.assertIs(self.over_guard(self.counting(count)), expected)

	def test_the_comparison_is_with_the_saved_guard_not_the_lifted_one(self):
		# 100 is far below the lifted guard and above the saved one.
		with patch.object(today_sources, "MAX_VOUCHERS", 50):
			self.assertIs(self.over_guard(self.counting(100)), True)
			self.assertEqual(today_sources.MAX_VOUCHERS, 50)

	def test_a_read_that_never_reached_the_guard_counts_as_over_it(self):
		"""No count is the safe side of the gate: such a side then needs a new posting."""

		def fails(*args, **kwargs):
			raise RuntimeError("boom")

		with patch.object(today_sources, "MAX_VOUCHERS", 0):
			self.assertIs(self.over_guard(fails), True)

	def test_a_read_that_counted_and_then_failed_keeps_its_count(self):
		with patch.object(today_sources, "MAX_VOUCHERS", 5):
			refusing = self.counting(6, then=CalendarSourceUnavailable("too_large"))
			self.assertIs(self.over_guard(refusing), True)


class TestBankComparison(TestCase):
	"""The outcome of a bank unit from `(amounts, error)` pairs of today's read and the one pass."""

	def compare(self, today, one_pass, precision=2):
		return shadow.compare_bank(today, one_pass, precision=precision, digest=lambda text: "d" * 16)

	def test_equal_amounts_compare_and_count_the_accounts(self):
		amounts = {"Bank 1": 70.0, "Bank 2": 0.0}
		self.assertEqual(
			self.compare((amounts, None), (dict(amounts), None)),
			{"outcome": "compared", "counts": {"accounts": 2}},
		)

	def test_amounts_are_compared_as_the_reply_shows_them(self):
		self.assertEqual(self.compare(({"A": 70.004}, None), ({"A": 70.0}, None))["outcome"], "compared")
		self.assertEqual(
			self.compare(({"A": 70.004}, None), ({"A": 70.0}, None), precision=3)["outcome"], "diff"
		)

	def test_a_differing_amount_is_a_diff_with_counts_and_digests_and_no_name(self):
		result = self.compare(({"A": 1.0, "B": 2.0}, None), ({"A": 1.0, "B": 2.5}, None))
		self.assertEqual(result["outcome"], "diff")
		self.assertEqual(result["counts"], {"accounts": 2, "differing": 1})
		self.assertEqual(result["digests"], ["d" * 16])
		self.assertNotIn("B", json.dumps(result))

	def test_an_account_only_one_path_returned_is_a_diff(self):
		result = self.compare(({"A": 1.0, "B": 2.0}, None), ({"A": 1.0}, None))
		self.assertEqual((result["outcome"], result["counts"]["differing"]), ("diff", 1))

	def test_a_diff_keeps_at_most_twenty_digests(self):
		today = {f"A{index}": 1.0 for index in range(30)}
		result = self.compare((today, None), ({name: 2.0 for name in today}, None))
		self.assertEqual((result["counts"]["differing"], len(result["digests"])), (30, shadow.MAX_DIGESTS))

	def test_without_a_digest_function_a_diff_carries_counts_only(self):
		result = shadow.compare_bank(({"A": 1.0}, None), ({"A": 2.0}, None), precision=2)
		self.assertEqual((result["outcome"], result["digests"]), ("diff", []))

	def test_the_same_refusal_agrees_and_different_refusals_differ(self):
		book = CalendarSourceUnavailable("multibook_unsupported")
		year = CalendarSourceUnavailable("fiscal_year_unavailable")
		self.assertEqual(
			self.compare((None, book), (None, CalendarSourceUnavailable("multibook_unsupported"))),
			{"outcome": "agree_refusal", "reason": "multibook_unsupported"},
		)
		differ = self.compare((None, book), (None, year))
		self.assertEqual(
			(differ["outcome"], differ["counts"]),
			("diff", {"refusals": ["multibook_unsupported", "fiscal_year_unavailable"]}),
		)

	def test_only_one_path_refusing_is_a_diff(self):
		book = CalendarSourceUnavailable("multibook_unsupported")
		self.assertEqual(self.compare(({"A": 1.0}, None), (None, book))["outcome"], "diff")
		self.assertEqual(self.compare((None, book), ({"A": 1.0}, None))["outcome"], "diff")

	def test_an_unexpected_error_is_not_compared_and_carries_only_its_class(self):
		result = self.compare(({"A": 1.0}, None), (None, ValueError("Bank Secret")))
		self.assertEqual(result, {"outcome": "not_compared", "reason": "error:ValueError"})
		self.assertEqual(
			self.compare((None, KeyError("x")), ({"A": 1.0}, None)),
			{"outcome": "not_compared", "reason": "error:KeyError"},
		)

	def test_a_database_error_is_transient(self):
		result = self.compare(({"A": 1.0}, None), (None, frappe.db.OperationalError(2013, "lost")))
		self.assertEqual(result, {"outcome": "not_compared", "reason": shadow.TRANSIENT})

	def test_a_transient_error_is_the_drivers_own_interface_error_not_an_attribute_lookup(self):
		class DriverInterfaceError(Exception):
			pass

		driver = SimpleNamespace(
			OperationalError=frappe.db.OperationalError,
			InterfaceError=ValueError,  # a different class: a lookup by this name would say False
			is_interface_error=lambda error: isinstance(error, DriverInterfaceError),
		)
		with patch.object(frappe, "db", driver):
			self.assertTrue(shadow._is_transient(DriverInterfaceError("closed")))
			self.assertFalse(shadow._is_transient(ValueError("closed")))
			self.assertFalse(shadow._is_transient(RuntimeError("boom")))

	def test_a_missing_index_is_not_compared(self):
		result = self.compare(({"A": 1.0}, None), (None, None))
		self.assertEqual(result, {"outcome": "not_compared", "reason": "one_pass_unavailable"})

	def test_a_missing_index_is_not_compared_even_when_todays_read_refused(self):
		book = CalendarSourceUnavailable("multibook_unsupported")
		expected = {"outcome": "not_compared", "reason": "one_pass_unavailable"}
		self.assertEqual(self.compare((None, book), (None, None)), expected)
		self.assertEqual(self.compare((None, ValueError("x")), (None, None)), expected)


class TestBankPathsInterface(TestCase):
	"""The shadow calls public functions of `banks` and `books`: a rename must fail here, not a night's record."""

	def test_the_bank_functions_have_the_parameters_the_shadow_passes(self):
		for module, name, parameters in (
			(shadow.banks, "today_amounts", ["company", "names", "as_of", "get_balance_on"]),
			(
				shadow.banks,
				"one_pass_amounts",
				["company", "names", "as_of", "row_precision", "default_book"],
			),
			(shadow.banks, "bank_read_inputs", ["company", "as_of"]),
			(shadow.books, "allowed_books", ["company", "default_book"]),
			(shadow.books, "ple_book_groups_direct", ["company", "as_of"]),
			(shadow.books, "validate_bank_ple_books", ["company", "as_of"]),
		):
			with self.subTest(name):
				self.assertEqual(list(inspect.signature(getattr(module, name)).parameters), parameters)

	def test_the_account_cap_is_the_one_a_request_is_held_to(self):
		self.assertEqual(shadow.banks.MAX_BANK_ACCOUNTS, 50)
		with patch.object(shadow.banks, "MAX_BANK_ACCOUNTS", 1), self.assertRaises(frappe.ValidationError):
			shadow.banks.validate_bank_accounts("Any Company", ["A", "B"])


# a2 record: the one-pass bank read stays closed on v15 (a v15 company has no bank unit, `company_units`).
@v16_only(GATE_BANK_ONE_PASS_V15)
class TestRealBankUnit(RealShadowCase):
	"""Real fixtures: both bank paths in one view as Administrator; nothing is served."""

	BANK_UNIT = 8

	def run_bank(self):
		shadow_state.start_night(NIGHT, 9)
		with patch("frappe.enqueue"):
			shadow.run_unit(self.BANK_UNIT, NIGHT)
		return shadow_state.records(digest(self.fx.company), NIGHT)["Bank:all"]

	def bank_names(self):
		return [
			self.fx.bank,
			self.fx.account("Bank2", "Bank", "Asset"),
			self.fx.account("Cash1", "Cash", "Asset"),
		]

	def test_the_two_paths_compare_on_every_bank_and_cash_account(self):
		bank2, cash = self.bank_names()[1:]
		self.fx.gl(250, account=bank2)
		self.fx.gl(-30, account=cash)
		frappe.db.commit()
		record = self.run_bank()
		self.assertEqual((record["state"], record["outcome"]), ("done", "compared"), record)
		self.assertEqual(record["counts"], {"accounts": 3})
		self.assertEqual(record["reader_build"], shadow._build())
		self.assertGreaterEqual(record["today_ms"], 0)
		self.assertGreaterEqual(record["reader_ms"], 0)

	def test_a_group_and_a_disabled_account_are_not_read(self):
		for suffix, field in (("Group", "is_group"), ("Off", "disabled")):
			frappe.db.set_value("Account", self.fx.account(suffix, "Bank", "Asset"), field, 1)
		frappe.db.commit()
		self.assertEqual(self.run_bank()["counts"], {"accounts": 1})

	def test_a_company_without_a_bank_account_compares_nothing_and_passes(self):
		frappe.db.set_value("Account", self.fx.bank, "disabled", 1)
		frappe.db.commit()
		record = self.run_bank()
		self.assertEqual((record["outcome"], record["counts"]), ("compared", {"accounts": 0}))

	def test_more_accounts_than_a_request_may_select_are_not_compared_and_no_path_runs(self):
		self.bank_names()
		frappe.db.commit()
		with (
			patch.object(shadow.banks, "MAX_BANK_ACCOUNTS", 2),
			patch.object(shadow.banks, "today_amounts") as today,
			patch.object(shadow.banks, "one_pass_amounts") as one_pass,
		):
			record = self.run_bank()
		self.assertEqual((record["outcome"], record["reason"]), ("not_compared", "shadow_too_large"))
		today.assert_not_called()
		one_pass.assert_not_called()

	def test_exactly_the_cap_is_compared_with_one_call_per_path(self):
		self.bank_names()
		frappe.db.commit()
		with patch.object(shadow.banks, "MAX_BANK_ACCOUNTS", 3):
			with (
				patch.object(shadow.banks, "today_amounts", wraps=shadow.banks.today_amounts) as today,
				patch.object(
					shadow.banks, "one_pass_amounts", wraps=shadow.banks.one_pass_amounts
				) as one_pass,
			):
				record = self.run_bank()
		self.assertEqual((record["outcome"], record["counts"]), ("compared", {"accounts": 3}))
		self.assertEqual((today.call_count, one_pass.call_count), (1, 1))

	def test_a_changed_one_pass_query_is_a_diff_with_a_row_and_no_name(self):
		query = shadow.banks._ONE_PASS_SQL.replace("is_cancelled = 0", "is_cancelled = 1")
		with patch.object(shadow.banks, "_ONE_PASS_SQL", query):
			record = self.run_bank()
		self.assertEqual(record["outcome"], "diff", record)
		self.assertEqual(record["counts"], {"accounts": 1, "differing": 1})
		self.assertEqual(len(record["digests"]), 1)
		self.assertNotIn(self.fx.bank, json.dumps(record))
		self.assertNotIn(self.fx.company, json.dumps(record))
		rows = frappe.get_all(
			"Error Log", {"method": DIFF_TITLE, "error": ["like", f"%company={digest(self.fx.company)}%"]}
		)
		self.addCleanup(frappe.db.delete, "Error Log", {"name": ["in", [row.name for row in rows]]})
		self.assertEqual(len(rows), 1)
		text = frappe.db.get_value("Error Log", rows[0].name, "error")
		self.assertIn('counts={"accounts": 1, "differing": 1}', text)
		self.assertIn(f"digests={record['digests']}", text)
		self.assertNotIn(self.fx.bank, text)

	def test_an_alternative_book_refuses_alike_on_both_paths(self):
		self.fx.gl(1, finance_book="Other Finance Book")
		frappe.db.commit()
		record = self.run_bank()
		self.assertEqual((record["outcome"], record["reason"]), ("agree_refusal", "multibook_unsupported"))

	def test_an_unexpected_error_in_the_one_pass_is_a_done_record_with_its_class(self):
		with patch.object(shadow.banks, "one_pass_amounts", side_effect=ValueError("secret")):
			record = self.run_bank()
		self.assertEqual(
			(record["state"], record["outcome"], record["reason"]),
			("done", "not_compared", "error:ValueError"),
		)
		self.assertNotIn("secret", json.dumps(record))

	def test_a_missing_index_is_not_compared(self):
		with patch.object(shadow.banks, "one_pass_amounts", return_value=None):
			record = self.run_bank()
		self.assertEqual((record["outcome"], record["reason"]), ("not_compared", "one_pass_unavailable"))

	def test_a_source_that_is_not_an_audited_revision_is_not_compared_and_runs_no_one_pass(self):
		with (
			patch.object(shadow, "bank_one_pass_blocker", return_value="unpinned"),
			patch.object(shadow.banks, "one_pass_amounts") as one_pass,
		):
			record = self.run_bank()
		self.assertEqual((record["outcome"], record["reason"]), ("not_compared", "unpinned"))
		one_pass.assert_not_called()

	def test_no_fiscal_year_is_not_compared(self):
		from erpnext.accounts.utils import FiscalYearError

		with patch("erpnext.accounts.utils.get_fiscal_year", side_effect=FiscalYearError):
			record = self.run_bank()
		self.assertEqual((record["outcome"], record["reason"]), ("not_compared", "fiscal_year_unavailable"))

	def test_a_database_error_makes_the_unit_retryable(self):
		error = frappe.db.OperationalError(2013, "lost")
		with patch.object(shadow.banks, "today_amounts", side_effect=error):
			record = self.run_bank()
		self.assertEqual((record["state"], record["reason"]), ("retry", shadow.TRANSIENT))

	def test_the_unit_runs_as_administrator_in_one_view_and_restores_the_user(self):
		views, users = [], []
		original = shadow.consistent_read

		def view():
			views.append(1)
			users.append(frappe.session.user)
			return original()

		frappe.set_user("Guest")
		self.addCleanup(frappe.set_user, "Administrator")
		with patch.object(shadow, "consistent_read", view):
			record = shadow._measure(self.fx.company, "Bank", "all")
		self.assertEqual((record["outcome"], views, users), ("compared", [1], ["Administrator"]))
		self.assertEqual(frappe.session.user, "Guest")

	def serve_company(self):
		"""Mode `on` with the fixture company served: the view memo answers the Payment Ledger book check."""
		patch.object(
			routing,
			"reader_settings",
			return_value=settings(mode="on", served=(self.fx.company,), shadow_list=()),
		).start()

	def ple_only_alternative_book(self):
		invoice = self.fx.invoice()
		self.fx.ple("OtherBook", "Purchase Invoice", invoice, 5, finance_book="Other Finance Book")
		frappe.db.commit()

	def test_a_served_company_compares_and_reads_the_book_groups_once_beside_the_memo(self):
		self.serve_company()
		with patch.object(
			shadow.books, "ple_book_groups_direct", wraps=shadow.books.ple_book_groups_direct
		) as direct:
			record = self.run_bank()
		self.assertEqual((record["outcome"], record["counts"]), ("compared", {"accounts": 1}))
		# The memo's one scan (shared by both paths) and the unit's own, the only one that never meets the memo.
		self.assertEqual(direct.call_count, 2)

	def test_a_served_company_with_an_alternative_book_only_in_the_ledger_agrees_on_the_refusal(self):
		self.serve_company()
		self.ple_only_alternative_book()
		record = self.run_bank()
		self.assertEqual((record["outcome"], record["reason"]), ("agree_refusal", "multibook_unsupported"))

	def test_a_memo_that_does_not_refuse_where_the_ledger_does_is_a_diff(self):
		self.serve_company()
		self.ple_only_alternative_book()
		with patch.object(shadow.books, "validate_bank_ple_books"):
			record = self.run_bank()
		self.assertEqual(record["outcome"], "diff", record)
		self.assertEqual(record["counts"], {"memo_refuses": 0, "direct_refuses": 1})

	def test_a_memo_that_refuses_where_the_ledger_does_not_is_a_diff(self):
		self.serve_company()
		refusal = CalendarSourceUnavailable("multibook_unsupported")
		with patch.object(shadow.books, "validate_bank_ple_books", side_effect=refusal):
			record = self.run_bank()
		self.assertEqual(record["outcome"], "diff", record)
		self.assertEqual(record["counts"], {"memo_refuses": 1, "direct_refuses": 0})

	def test_without_the_memo_serving_the_book_groups_are_not_read_a_third_time(self):
		with patch.object(shadow.books, "ple_book_groups_direct") as direct:
			record = self.run_bank()
		self.assertEqual(record["outcome"], "compared")
		direct.assert_not_called()

	def test_the_two_paths_are_compared_after_the_view_is_closed(self):
		open_views, seen = [], []
		original_view, original_compare = shadow.consistent_read, shadow.compare_bank

		@contextmanager
		def view():
			open_views.append(1)
			try:
				with original_view():
					yield
			finally:
				open_views.pop()

		def compare(*args, **kwargs):
			seen.append(len(open_views))
			return original_compare(*args, **kwargs)

		with patch.object(shadow, "consistent_read", view), patch.object(shadow, "compare_bank", compare):
			record = shadow._measure(self.fx.company, "Bank", "all")
		self.assertEqual(record["outcome"], "compared")
		self.assertEqual(seen, [0])

	def test_the_unit_serves_nothing_and_leaves_the_switch_alone(self):
		with patch("jarvis.payment_calendar.banks.read_bank_balances") as served:
			self.run_bank()
		served.assert_not_called()
		self.assertEqual(routing.reader_settings().mode, "shadow")


class GateCase(ShadowCase):
	"""The shared setup of the gate tests: seeded nights for one company."""

	NIGHTS = 3

	def setUp(self):
		super().setUp()
		self.current = settings(shadow_list=(COMPANY_A,))
		self.addCleanup(self.delete_error_rows)

	@staticmethod
	def delete_error_rows():
		for company in (COMPANY_A, COMPANY_B):
			frappe.db.delete(
				"Error Log", {"method": DIFF_TITLE, "error": ["like", f"%company={digest(company)}%"]}
			)

	def seed(self, nights=NIGHTS, company=COMPANY_A, units=None, guarded=(), **overrides):
		"""`nights` nights of `compared` records for every unit of the installed (or patched) major.

		A side in `guarded` has `over_guard` on its records: today's guarded read refuses it.
		"""
		for back in range(nights):
			night = frappe.utils.add_days(NIGHT, -back)
			for side, scope in units or shadow.company_units():
				record = done(over_guard=side in guarded, **overrides)
				shadow_state.put_record(digest(company), night, f"{side}:{scope}", record)

	def summary(self, **kwargs):
		return shadow.summary(days=self.NIGHTS, **kwargs)[COMPANY_A]


class TestGate(GateCase):
	def test_enough_compared_nights_on_the_deployed_build_pass(self):
		self.seed()
		result = self.summary()
		self.assertTrue(result["pass"], result)
		self.assertEqual(result["missing"], [])

	def test_too_few_nights_fail_and_the_missing_nights_are_listed(self):
		self.seed(nights=2)
		result = self.summary()
		self.assertFalse(result["pass"])
		self.assertIn("Payable:current 2/3", result["missing"])
		self.assertEqual(len(result["missing"]), per_company())

	def test_a_missing_bank_unit_fails_and_is_listed(self):
		source_major("16").start()
		self.seed()
		for night in range(self.NIGHTS):
			frappe.cache.execute_command(
				"HDEL",
				frappe.cache.make_key(
					shadow_state.record_key(digest(COMPANY_A), frappe.utils.add_days(NIGHT, -night))
				),
				"Bank:all",
			)
		result = self.summary()
		self.assertFalse(result["pass"])
		self.assertEqual(result["missing"], ["Bank:all 0/3"])

	def test_a_bank_diff_record_fails_the_gate_like_any_other_unit(self):
		source_major("16").start()
		self.seed()
		shadow_state.put_record(digest(COMPANY_A), NIGHT, "Bank:all", done("diff", counts={"accounts": 1}))
		result = self.summary()
		self.assertFalse(result["pass"])
		self.assertEqual(result["diff_records"], 1)

	def test_a_night_on_another_reader_build_does_not_count(self):
		self.seed()
		shadow_state.put_record(digest(COMPANY_A), NIGHT, "Payable:window", done(build=OTHER_BUILD))
		result = self.summary()
		self.assertFalse(result["pass"])
		self.assertEqual(result["missing"], ["Payable:window 2/3"])

	def test_a_missing_side_fails(self):
		self.seed()
		frappe.cache.execute_command(
			"HDEL",
			frappe.cache.make_key(shadow_state.record_key(digest(COMPANY_A), NIGHT)),
			"Receivable:next",
		)
		self.assertFalse(self.summary()["pass"])

	def test_an_error_log_row_for_a_diff_fails_the_gate(self):
		self.seed()
		with patch.object(shadow, "_diff_error_rows", return_value=1) as query:
			result = self.summary()
		self.assertFalse(result["pass"])
		self.assertEqual(result["diff_rows"], 1)
		self.assertEqual(query.call_args.args[0], digest(COMPANY_A))

	def test_the_real_error_log_query_counts_only_this_companys_rows_in_the_period(self):
		self.seed()
		before = self.summary()
		self.assertTrue(before["pass"])
		for company, expected in ((COMPANY_B, True), (COMPANY_A, False)):
			row = frappe.get_doc(
				{
					"doctype": "Error Log",
					"method": DIFF_TITLE,
					"error": f"unit=Payable:current outcome=diff company={digest(company)} build={BUILD}",
				}
			).insert(ignore_permissions=True)
			frappe.db.set_value("Error Log", row.name, "creation", f"{NIGHT} 03:00:00")
			self.assertEqual(self.summary()["pass"], expected, company)

	def test_a_diff_record_on_the_deployed_build_fails_even_without_a_row(self):
		self.seed()
		shadow_state.put_record(
			digest(COMPANY_A), NIGHT, "Payable:window", done("diff", counts={"ids_differ": 1})
		)
		# Two compared nights are still enough: the diff alone fails the gate.
		self.assertFalse(self.summary(nights=2)["pass"])

	def test_an_error_after_seven_good_nights_fails_when_its_log_row_cannot_be_written(self):
		self.seed(nights=8)
		with patch.object(shadow, "_write_unit_row", side_effect=RuntimeError):
			shadow._finish(
				digest(COMPANY_A), NIGHT, "Payable:window", done("not_compared", "error:RuntimeError")
			)
		result = shadow.summary(days=7)[COMPANY_A]
		self.assertEqual(result["missing"], [])
		self.assertEqual(result["diff_rows"], 0)
		self.assertFalse(result["pass"], result)
		self.assertEqual(result["error_records"], 1)

	def test_an_error_record_on_an_old_build_does_not_fail_the_current_build(self):
		self.seed(nights=8)
		shadow_state.put_record(
			digest(COMPANY_A),
			NIGHT,
			"Payable:window",
			done("not_compared", "error:RuntimeError", build=OTHER_BUILD),
		)
		result = shadow.summary(days=7)[COMPANY_A]
		self.assertTrue(result["pass"], result)
		self.assertEqual(result["error_records"], 0)

	def test_an_ids_only_difference_counts_as_a_diff(self):
		outcome = shadow.compare_unit((rows("a"), None), (rows("z"), None))
		self.seed()
		shadow_state.put_record(
			digest(COMPANY_A), NIGHT, "Payable:window", {**outcome, "state": "done", "reader_build": BUILD}
		)
		self.assertFalse(self.summary(nights=2)["pass"])

	def test_would_deadline_fails(self):
		self.seed()
		shadow_state.put_record(digest(COMPANY_A), NIGHT, "Payable:window", done(would_deadline=True))
		self.assertFalse(self.summary(nights=2)["pass"])

	def test_a_deadline_or_assemble_budget_fallback_fails(self):
		for reason in ("fallback:deadline", "fallback:assemble_budget"):
			with self.subTest(reason):
				self.seed()
				shadow_state.put_record(
					digest(COMPANY_A), NIGHT, "Payable:window", done("not_compared", reason)
				)
				self.assertTrue(self.summary(nights=2)["missing"] == [])
				self.assertFalse(self.summary(nights=2)["pass"])

	def test_a_missing_night_gets_its_reasons_counted_per_unit(self):
		self.seed(nights=2)
		shadow_state.put_record(
			digest(COMPANY_A),
			frappe.utils.add_days(NIGHT, -2),
			"Payable:window",
			done("not_compared", "fallback:control_total"),
		)
		shadow_state.put_record(
			digest(COMPANY_A),
			frappe.utils.add_days(NIGHT, -3),
			"Payable:window",
			done("not_compared", "fallback:control_total"),
		)
		shadow_state.put_record(
			digest(COMPANY_A),
			frappe.utils.add_days(NIGHT, -4),
			"Payable:window",
			done("not_compared", "killed"),
		)
		result = shadow.summary(days=5, nights=5)[COMPANY_A]
		self.assertEqual(result["reasons"]["Payable:window"], {"fallback:control_total": 2, "killed": 1})
		self.assertIn("Payable:window 2/5", result["missing"])

	def test_a_transient_unit_is_not_compared_not_a_diff_and_not_an_error_row(self):
		self.seed()
		shadow_state.put_record(
			digest(COMPANY_A),
			NIGHT,
			"Payable:window",
			done("not_compared", "error_transient", state="retry", attempts=1),
		)
		result = self.summary(nights=2)
		self.assertEqual((result["diff_rows"], result["diff_records"]), (0, 0))
		self.assertTrue(result["pass"], result)
		self.assertEqual(self.summary()["reasons"]["Payable:window"], {"error_transient": 1})

	def test_the_error_log_query_counts_only_the_diff_title(self):
		self.seed()
		for title in (FALLBACK_TITLE, INCOMPLETE_TITLE, "Payment Calendar reader daily"):
			row = frappe.get_doc(
				{
					"doctype": "Error Log",
					"method": title,
					"error": f"unit=Payable:current company={digest(COMPANY_A)} build={BUILD}",
				}
			).insert(ignore_permissions=True)
			frappe.db.set_value("Error Log", row.name, "creation", f"{NIGHT} 03:00:00")
		self.assertTrue(self.summary()["pass"])

	def test_deleting_the_redis_keys_makes_the_gate_false(self):
		self.seed()
		self.assertTrue(self.summary()["pass"])
		purge_keys()
		self.assertFalse(self.summary()["pass"])

	def test_seven_nights_before_tonight_pass_a_seven_day_gate_before_tonights_run(self):
		# 01:30 site time: tonight's chain has not started, the seven earlier nights are complete.
		for back in range(1, 8):
			night = frappe.utils.add_days(NIGHT, -back)
			for side, scope in shadow.company_units():
				shadow_state.put_record(digest(COMPANY_A), night, f"{side}:{scope}", done())
		self.assertEqual(shadow_state.records(digest(COMPANY_A), NIGHT), {})
		result = shadow.summary(days=7)[COMPANY_A]
		self.assertTrue(result["pass"], result)

	def test_six_nights_before_tonight_do_not_pass_a_seven_night_gate(self):
		for back in range(1, 7):
			night = frappe.utils.add_days(NIGHT, -back)
			for side, scope in shadow.company_units():
				shadow_state.put_record(digest(COMPANY_A), night, f"{side}:{scope}", done())
		self.assertFalse(shadow.summary(days=7)[COMPANY_A]["pass"])

	def test_the_nights_default_to_the_days(self):
		self.seed(nights=2)
		self.assertFalse(shadow.summary(days=3)[COMPANY_A]["pass"])
		self.assertTrue(shadow.summary(days=3, nights=2)[COMPANY_A]["pass"])

	def test_a_company_without_a_bank_record_passes_on_a_v15_source_and_fails_on_a_v16_source(self):
		self.seed(units=shadow.SIDE_UNITS)
		for major, expected in (("15", True), ("16", False)):
			with self.subTest(major), source_major(major):
				result = self.summary()
				self.assertEqual(result["pass"], expected, result)
				self.assertEqual(result["missing"], [] if expected else ["Bank:all 0/3"])

	def test_a_v15_company_needs_all_eight_side_units(self):
		self.seed(nights=2)
		with source_major("15"):
			self.assertEqual(len(self.summary()["missing"]), 8)

	def test_a_side_over_the_guard_with_no_new_posting_fails_and_is_named(self):
		self.seed(guarded=("Payable",))
		with patch.object(shadow, "_posted_between", return_value=False):
			result = self.summary()
		self.assertFalse(result["pass"])
		self.assertEqual(result["missing"], ["Payable:no_new_postings"])
		self.assertEqual(result["new_postings"], {"Payable": False, "Receivable": False})
		self.assertEqual(result["notes"], ["Receivable:quiet"])

	def test_a_side_over_the_guard_in_any_one_compared_record_needs_a_new_posting(self):
		self.seed()
		oldest = frappe.utils.add_days(NIGHT, -(self.NIGHTS - 1))
		shadow_state.put_record(digest(COMPANY_A), oldest, "Payable:window", done(over_guard=True))
		with patch.object(shadow, "_posted_between", return_value=False):
			self.assertEqual(self.summary()["missing"], ["Payable:no_new_postings"])

	def test_a_side_over_the_guard_with_a_new_posting_passes(self):
		self.seed(guarded=("Payable",))
		only_payable = lambda company, side, *dates: side == "Payable"  # noqa: E731
		with patch.object(shadow, "_posted_between", side_effect=only_payable):
			result = self.summary()
		self.assertTrue(result["pass"], result)
		self.assertEqual(result["new_postings"], {"Payable": True, "Receivable": False})
		self.assertEqual(result["notes"], ["Receivable:quiet"])

	def test_a_quiet_side_that_is_not_over_the_guard_is_a_note_and_does_not_fail(self):
		self.seed()
		with patch.object(shadow, "_posted_between", return_value=False):
			result = self.summary()
		self.assertTrue(result["pass"], result)
		self.assertEqual(result["notes"], ["Payable:quiet", "Receivable:quiet"])

	def test_the_posting_window_runs_from_the_day_after_the_oldest_compared_night_to_the_newest(self):
		self.seed()
		with patch.object(shadow, "_posted_between", return_value=False) as posted:
			self.summary()
		first, newest = frappe.utils.add_days(NIGHT, -(self.NIGHTS - 2)), NIGHT
		posted.assert_any_call(COMPANY_A, "Payable", first, newest)
		posted.assert_any_call(COMPANY_A, "Receivable", first, newest)

	def test_a_side_with_one_compared_night_has_an_empty_window(self):
		day_after_newest = frappe.utils.add_days(NIGHT, 1)
		self.assertIs(shadow._posted_between(COMPANY_A, "Payable", day_after_newest, NIGHT), False)
		self.seed(nights=1, guarded=("Payable",))
		result = self.summary(nights=1)
		self.assertEqual(result["new_postings"], {"Payable": False, "Receivable": False})
		self.assertEqual(result["missing"], ["Payable:no_new_postings"])


class TestGateNewPostingsOnTheLedger(ShadowCase):
	"""AC-8b on a real Payment Ledger Entry whose `creation` the test sets: the window is
	`day after the oldest compared night <= creation < the newest compared night's date`."""

	NIGHTS = 3

	def setUp(self):
		super().setUp()
		require_calendar_test_site()
		self.fx = CalendarFixtures()
		self.addCleanup(self.drop_fixture_rows)
		self.addCleanup(purge_real_keys, self.fx.company)
		self.current = settings(shadow_list=(self.fx.company,))
		self.oldest = frappe.utils.add_days(NIGHT, -(self.NIGHTS - 1))
		self.entry = self.fx.ple("Boundary", "Purchase Invoice", self.fx.prefix + "INV", 5)

	def drop_fixture_rows(self):
		for doctype, name in reversed(self.fx.created):
			frappe.db.delete(doctype, {"name": name})

	def seed(self, guarded=()):
		for back in range(self.NIGHTS):
			for side, scope in shadow.company_units():
				record = done(over_guard=side in guarded)
				night = frappe.utils.add_days(NIGHT, -back)
				shadow_state.put_record(digest(self.fx.company), night, f"{side}:{scope}", record)

	def gate_after_creating(self, created):
		"""The gate of the company with the one ledger entry created at `created`."""
		frappe.db.set_value("Payment Ledger Entry", self.entry, "creation", created, update_modified=False)
		return shadow.summary(days=self.NIGHTS)[self.fx.company]

	def test_only_a_row_created_between_the_day_after_the_oldest_night_and_the_newest_date_counts(self):
		self.seed()
		day_after = frappe.utils.add_days(self.oldest, 1)
		for created, counts in (
			(f"{self.oldest} 00:00:01", False),
			(f"{self.oldest} 23:59:59", False),
			(f"{day_after} 00:00:00", True),
			(f"{day_after} 23:59:59", True),
			(f"{NIGHT} 00:00:00", False),
			(f"{NIGHT} 12:00:00", False),
			(f"{frappe.utils.add_days(NIGHT, 1)} 08:00:00", False),
		):
			with self.subTest(created):
				found = self.gate_after_creating(created)["new_postings"]
				self.assertEqual(found, {"Payable": counts, "Receivable": False})

	def test_a_delinked_row_or_a_future_dated_row_is_no_evidence(self):
		self.seed()
		inside = f"{frappe.utils.add_days(self.oldest, 1)} 10:00:00"
		frappe.db.set_value("Payment Ledger Entry", self.entry, "creation", inside, update_modified=False)
		self.assertTrue(shadow.summary(days=self.NIGHTS)[self.fx.company]["new_postings"]["Payable"])
		for label, field, value in (
			("delinked", "delinked", 1),
			("posted after the newest compared night", "posting_date", frappe.utils.add_days(NIGHT, 5)),
		):
			with self.subTest(label):
				original = frappe.db.get_value("Payment Ledger Entry", self.entry, field)
				frappe.db.set_value("Payment Ledger Entry", self.entry, field, value, update_modified=False)
				self.addCleanup(
					frappe.db.set_value,
					"Payment Ledger Entry",
					self.entry,
					field,
					original,
					update_modified=False,
				)
				found = shadow.summary(days=self.NIGHTS)[self.fx.company]["new_postings"]
				self.assertEqual(found, {"Payable": False, "Receivable": False})
				frappe.db.set_value(
					"Payment Ledger Entry", self.entry, field, original, update_modified=False
				)

	def test_a_side_over_the_guard_passes_only_with_a_row_inside_the_window(self):
		self.seed(guarded=("Payable",))
		inside = f"{frappe.utils.add_days(self.oldest, 1)} 10:00:00"
		outside = self.gate_after_creating(f"{self.oldest} 10:00:00")
		self.assertEqual(outside["missing"], ["Payable:no_new_postings"])
		self.assertEqual(self.gate_after_creating(inside)["missing"], [])


class TestNewPostingsFailClosed(GateCase):
	"""A database error, or a record without `over_guard`, never lets an over-guard side pass."""

	def test_a_database_error_on_a_side_is_no_new_posting_and_the_gate_still_answers(self):
		self.seed(guarded=("Payable",))
		boom = frappe.db.OperationalError(1205, "lock wait timeout")
		with (
			patch.object(shadow, "_posted_between", side_effect=boom),
			patch.object(frappe, "logger") as logger,
		):
			result = self.summary()
		self.assertEqual(result["new_postings"], {"Payable": False, "Receivable": False})
		self.assertEqual(result["missing"], ["Payable:no_new_postings"])
		self.assertFalse(result["pass"])
		logger.return_value.warning.assert_called_with("shadow_new_postings_unavailable")

	def test_a_job_timeout_in_the_check_is_not_swallowed(self):
		self.seed()
		with (
			patch.object(shadow, "_posted_between", side_effect=TIMEOUTS[0]()),
			self.assertRaises(TIMEOUTS[0]),
		):
			self.summary()

	def test_a_current_build_record_without_over_guard_counts_as_over_the_guard(self):
		self.seed()
		for back in range(self.NIGHTS):
			night = frappe.utils.add_days(NIGHT, -back)
			record = done()
			del record["over_guard"]
			shadow_state.put_record(digest(COMPANY_A), night, "Payable:window", record)
		with patch.object(shadow, "_posted_between", return_value=False):
			result = self.summary()
		self.assertEqual(result["missing"], ["Payable:no_new_postings"])


class TestNoNewPostingsExplains(GateCase):
	"""The operator sees why `<side>:no_new_postings` fails and what to do."""

	def test_the_gate_lines_and_the_status_name_the_side_the_window_and_the_remedy(self):
		self.current = settings(mode="on", served=(COMPANY_A,), shadow_list=())
		self.seed(guarded=("Payable",))
		with patch.object(shadow, "_posted_between", return_value=False):
			result = self.summary()
			lines = shadow._gate_lines(result, self.NIGHTS)
			out = io.StringIO()
			with redirect_stdout(out):
				shadow.status(days=self.NIGHTS)
		text = "\n".join(lines)
		self.assertIn("Payable:no_new_postings  because Payable is over today's guard", text)
		self.assertIn("wait for real postings", text)
		self.assertIn(result["posting_windows"]["Payable"][0], text)
		self.assertEqual(result["over_guard_nights"]["Payable"], self.NIGHTS * len(shadow.SCOPES))
		status = out.getvalue()
		self.assertIn("new postings: {'Payable': False, 'Receivable': False}", status)
		self.assertIn("Payable:no_new_postings", status)
		self.assertIn("note Receivable:quiet", status)

	def test_a_v15_company_prints_that_the_bank_unit_does_not_run(self):
		self.current = settings(mode="on", served=(COMPANY_A,), shadow_list=())
		with source_major("15"):
			self.seed()
			out = io.StringIO()
			with redirect_stdout(out), patch.object(shadow, "_posted_between", return_value=False):
				shadow.status(days=self.NIGHTS)
		self.assertIn("bank unit: not run on v15", out.getvalue())


class TestErrorLogOnceExtension(FrappeTestCase):
	def setUp(self):
		frappe.conf["encryption_key"] = MODULE_KEY
		self.log_error = patch.object(frappe, "log_error").start()
		self.addCleanup(patch.stopall)
		self.addCleanup(frappe.cache.delete_keys, "jarvis:pcal:errlog:shadow-test-op")

	def test_the_window_is_the_key_ttl(self):
		read_log.error_log_once("t", "m", "shadow-test-op", "Cls", window=86_400)
		ttl = frappe.cache.execute_command(
			"TTL", frappe.cache.make_key("jarvis:pcal:errlog:shadow-test-op:Cls")
		)
		self.assertTrue(86_000 < ttl <= 86_400, ttl)

	def test_the_default_window_and_cache_down_rule_are_unchanged(self):
		with patch.object(frappe.cache, "execute_command", side_effect=ConnectionError):
			read_log.error_log_once("t", "m", "shadow-test-op", "Cls")
		self.assertEqual(self.log_error.call_count, 1)

	def test_when_cache_down_false_writes_no_row(self):
		with patch.object(frappe.cache, "execute_command", side_effect=ConnectionError):
			read_log.error_log_once("t", "m", "shadow-test-op", "Cls", when_cache_down=False)
		self.log_error.assert_not_called()

	def test_the_digest_is_stable_sixteen_hex_and_hides_the_name(self):
		first = read_log.company_digest("Some Company")
		self.assertEqual(first, read_log.company_digest("Some Company"))
		self.assertRegex(first, r"^[0-9a-f]{16}$")
		self.assertNotEqual(first, read_log.company_digest("Other Company"))
		self.assertNotIn("Some", first)

	def test_the_digest_needs_a_key_and_never_makes_one(self):
		with patch.dict(frappe.conf, {"encryption_key": ""}), self.assertRaises(RuntimeError):
			read_log.ops_digest("x")


class TestStatus(ShadowCase):
	"""`bench --site <site> execute jarvis.payment_calendar.shadow.status`: the operator's view."""

	def setUp(self):
		super().setUp()
		self.current = settings(mode="on", served=(COMPANY_A,), shadow_list=(COMPANY_B,))

	def status(self, **kwargs):
		out = io.StringIO()
		with redirect_stdout(out):
			result = shadow.status(**kwargs)
		return result, out.getvalue()

	def test_it_prints_the_mode_the_lists_and_the_digest_of_each_company(self):
		_, text = self.status()
		self.assertIn("mode: on", text)
		self.assertIn(f"served: {COMPANY_A}", text)
		self.assertIn(f"shadow: {COMPANY_B}", text)
		for company in (COMPANY_A, COMPANY_B):
			self.assertIn(f"{digest(company)} = {company}", text)

	def test_it_prints_todays_and_yesterdays_counters_per_company(self):
		key = lambda date: frappe.cache.make_key(f"jarvis:pcal:reader:day:{digest(COMPANY_A)}:{date}")  # noqa: E731
		frappe.cache.execute_command("HINCRBY", key(NIGHT), "served", 4)
		frappe.cache.execute_command("HINCRBY", key(YESTERDAY), "probe", 2)
		result, text = self.status()
		self.assertEqual(result["companies"][COMPANY_A]["counters"][NIGHT], {"served": 4})
		self.assertEqual(result["companies"][COMPANY_A]["counters"][YESTERDAY], {"probe": 2})
		self.assertIn("served=4", text)
		self.assertIn("probe=2", text)

	def test_it_prints_the_gate_per_side_and_scope_with_the_reasons_of_missing_nights(self):
		shadow_state.put_record(
			digest(COMPANY_B), NIGHT, "Payable:window", done("not_compared", "fallback:control_total")
		)
		result, text = self.status(days=3)
		gate = result["companies"][COMPANY_B]["gate"]
		self.assertFalse(gate["pass"])
		self.assertIn("Payable:window", text)
		self.assertIn("0/3", text)
		self.assertIn("fallback:control_total=1", text)
		self.assertIn("gate: FAIL", text)

	def test_it_prints_the_newest_bank_record_with_counts_and_digests(self):
		with source_major("16"):
			self.check_the_newest_bank_record()

	def check_the_newest_bank_record(self):
		shadow_state.put_record(
			digest(COMPANY_B), frappe.utils.add_days(NIGHT, -1), "Bank:all", done("compared")
		)
		shadow_state.put_record(
			digest(COMPANY_B),
			NIGHT,
			"Bank:all",
			done("diff", counts={"accounts": 2, "differing": 1}, digests=["d" * 16]),
		)
		result, text = self.status(days=3)
		self.assertEqual(result["companies"][COMPANY_B]["bank"]["night"], NIGHT)
		self.assertIn(f"bank unit: {NIGHT} outcome=diff", text)
		self.assertIn('counts={"accounts": 2, "differing": 1}', text)
		self.assertIn("d" * 16, text)

	def test_it_says_when_a_company_has_no_bank_record(self):
		with source_major("16"):
			result, text = self.status(days=3)
		self.assertIsNone(result["companies"][COMPANY_A]["bank"])
		self.assertIn("bank unit: no record", text)

	def test_a_passing_company_says_so(self):
		for back in range(2):
			for side, scope in shadow.company_units():
				shadow_state.put_record(
					digest(COMPANY_A), frappe.utils.add_days(NIGHT, -back), f"{side}:{scope}", done()
				)
		_, text = self.status(days=2)
		self.assertIn("gate: PASS", text)

	def test_it_names_the_build_and_runs_with_the_mode_off(self):
		self.current = settings(mode="off", shadow_list=(COMPANY_A,))
		result, text = self.status()
		self.assertIn("mode: off", text)
		self.assertEqual(result["mode"], "off")
		self.assertEqual(result["build"], BUILD)

	def test_it_names_a_site_without_a_key_instead_of_failing(self):
		with patch.dict(frappe.conf, {"encryption_key": ""}):
			result, text = self.status()
		self.assertIn("no encryption key", text)
		self.assertEqual(result["companies"], {})

	def test_it_is_reachable_by_bench_execute_with_no_arguments(self):
		import inspect

		self.assertEqual(
			[p for p in inspect.signature(shadow.status).parameters.values() if p.default is p.empty], []
		)


class TestZZNothingLeftBehind(FrappeTestCase):
	"""Scoped to this run's key prefix: another session may run the shadow on the shared site at the time."""

	def test_no_test_left_a_lease_a_night_or_a_mode(self):
		with patch.object(shadow_state, "PREFIX", TEST_PREFIX):
			self.assertEqual(frappe.cache.get_keys(shadow_state.lease_key()), [])
			self.assertEqual(frappe.cache.get_keys(shadow_state.night_key("")), [])
		self.assertEqual(frappe.cache.get_keys(TEST_PREFIX), [])
		self.assertEqual(routing.reader_settings(), _start_settings[-1])
