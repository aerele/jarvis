# PLAN-QUESTION: F05 is a format catalogue. Check the context format blocks across separate company reads.
# PLAN-QUESTION: F05 omits formats.precision. B3 requires this integer in the context format block.
# PLAN-QUESTION: F54 has a legacy 4-hex URL suffix. Check its shape and enforce the current 32-hex rule.
# PLAN-QUESTION: F19/F32/F33 have a side-specific JE mask. Inject that mask at the field gate.
# PLAN-QUESTION: F40 says ready with an updating invoice. Check its shape and the live refreshing state.
# PLAN-QUESTION: F46 echoes outstanding while preparing. Check the effective date sort.
"""R1b-AC50. Run on a disposable site through bench run-tests."""

import ast
from collections import Counter
from decimal import Decimal
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe
from pymysql.err import OperationalError

from jarvis.payment_calendar import api_v2, pcal_gate
from jarvis.payment_calendar.v2 import constants, errors, export_job
from jarvis.tests.pcal_v2_api_case import V2ApiCase
from jarvis.tests.pcal_v2_book_fixtures import BookFixtures
from jarvis.tests.pcal_v2_contract import load, normalize, resolve
from jarvis.tests.pcal_v2_e2e_fixtures import (
	E2EFixtures,
	day_due,
	inline_export_status,
	post_csv,
)
from jarvis.tests.pcal_v2_fixtures import V2Fixtures

BOOTSTRAP = ("F01", "F02", "F03", "F04", "F05", "F07", "F06", "F08")
OVERVIEWS = tuple(f"F{number}" for number in range(10, 20))
CALENDARS = tuple(f"F{number}" for number in range(20, 34))
LISTS = ("F41", "F42", "F43", "F44", "F45", "F48", "F49", "F46", "F47", "F40")
ERRORS = ("F56", *(f"F{number}" for number in range(60, 70)))
CSV = ("F50", "F57")
BACKGROUND_RUNS = (("F51", "F52", "F53", "F54"), ("F58", "F54"), ("F55",))
SIDES = ("payable", "receivable")
BUCKETS = ("overdue", "this_month", "after_this_month", "no_due_date")


@api_v2._safe
def _page_updated():
	raise errors.PageUpdated


class TestPaymentCalendarContractE2E(V2ApiCase, TestCase):
	def test_fixture_imports_resolve(self):
		self.assertTrue(issubclass(E2EFixtures, BookFixtures))
		self.assertTrue(issubclass(E2EFixtures, V2Fixtures))

	def test_e2e_covers_every_fixture(self):
		background = dict.fromkeys(fid for run in BACKGROUND_RUNS for fid in run)
		fixtures = (*BOOTSTRAP, *OVERVIEWS, *CALENDARS, *LISTS, *ERRORS, *CSV, *background)
		self.assertEqual(Counter(fixtures), Counter(load().keys()))
		self.assertEqual(len(fixtures), 61)

	def test_errors_exact_F56_F60_F69(self):
		fx = self._fixture()
		fx.seed_errors()
		unknown_id = f"pcx-{uuid4().hex[:16]}"
		for fid in ERRORS:
			with self.subTest(fixture=fid):
				result = self._error(fx, fid, unknown_id)
				self.assertEqual(result, resolve(fid))

	def test_shape_F02_F49(self):
		fx = self._fixture(export_access=True)
		fx.seed_shape_ledger()
		for scenarios, run in (
			(BOOTSTRAP, fx.bootstrap),
			(OVERVIEWS, fx.overview_case),
			(CALENDARS, fx.calendar_case),
			(LISTS, fx.list_case),
		):
			for fid in scenarios:
				with self.subTest(fixture=fid):
					expected = resolve(fid)
					if fid == "F05":
						expected["data"]["formats"]["precision"] = 0  # B3 integer shape
					answer = run(fid)
					self._assert_shape(answer, expected)
					self._assert_scenario(answer, expected, fid)

	def test_csv_exact_F50_F57(self):
		fx = self._fixture(export_access=True)
		# F57's row inputs include both voucher types. The live export gate must find both.
		fx.advance()
		fx.credit_note()
		fx.build_index()
		for fid in CSV:
			with self.subTest(fixture=fid):
				response = post_csv(fx, fid)
				expected = resolve(fid)["data"]
				self.assertEqual(response.status_code, 200)
				self.assertEqual(response.content_type, "text/csv; charset=utf-8")
				self.assertEqual(response.get_data(), expected["csv"].encode("utf-8"))
				self.assertEqual(
					response.headers["Content-Disposition"], f'attachment; filename="{expected["filename"]}"'
				)
				self.assertEqual(response.headers["Cache-Control"], "no-store")

	def test_background_F51_F58(self):
		fx = self._fixture(export_access=True)
		fx.seed_background()
		self.clear_alert_windows(("export_failed",), fx.company)
		self.enterContext(patch.object(constants, "LARGE_EXPORT_ROWS", 0))
		sendmail = self.enterContext(patch.object(frappe, "sendmail"))
		for fid, *states in BACKGROUND_RUNS:
			with self.subTest(fixture=fid):
				mail = fid == "F51"
				with fx.mail_configured(mail):
					result, export_id, job = fx.start_export()
					if fid != "F55":
						self._assert_shape(result, resolve(fid))
						self.assertEqual(result["data"]["mode"], "background")
						self.assertEqual(result["data"]["notify"], resolve(fid)["data"]["notify"])
					self.assertGreater(result["data"]["rows"], 0)
					if "F52" in states:
						self._assert_status(fx, export_id, "F52")
					if fid == "F55":
						with fx.mask_fields(("Sales Invoice", "due_date")):
							fx.run_job(job)
						self._assert_status(fx, export_id, "F55")
						self.assertEqual(len(fx.notices()), 1)
						self.assertFalse(fx.notices()[0].link)
					else:
						with inline_export_status(fx, export_id) as running:
							fx.run_job(job)
						self.assertEqual(len(running), 1)
						if "F53" in states:
							self._assert_status_payload(running[0], "F53")
						complete = self._assert_status(fx, export_id, "F54")
						self.assertEqual(complete["rows"], result["data"]["rows"])
						fx.check_file(self, complete)
						self.assertEqual([notice.link for notice in fx.notices()], [complete["file_url"]])
					self.assertEqual(sendmail.call_count, int(mail))
					sendmail.reset_mock()
					fx.clear_notices()

	def test_s10_identities_real_ledger(self):
		fx = self._fixture()
		pending = fx.seed_identities()
		overview = fx.data("get_overview")
		self.assertEqual(overview["state"], "ready")
		for view in ("posting", "due"):
			with self.subTest(view=view):
				calendar = fx.data("get_calendar", view=view, ym="2026-12")
				self.assertEqual(calendar["state"], "ready")
				self.assertTrue(calendar["days"])
				self._assert_calendar_sums(calendar)
				for side in SIDES:
					self._assert_book_lists(fx, calendar, side)
		for side in SIDES:
			with self.subTest(side=side):
				self._assert_open_lists(fx, overview, side)
		fx.mark_pending(pending)
		result = fx.data(
			"get_list", kind="day", side="receivable", view="posting", date=str(pending.posting_date)
		)
		[row] = [row for row in result["rows"] if row["voucher_no"] == pending.name]
		self.assertTrue(row["updating"])
		self.assertIsNone(row["company"]["outstanding"])
		self.assertIsNone(row["party_currency"]["outstanding"])
		self.assertIsNotNone(row["company"]["total"])

	def test_no_stub_left(self):
		root = Path(api_v2.__file__).parent / "v2"
		files = sorted(root.rglob("*.py"))
		self.assertTrue(files)
		for path in files:
			tree = ast.parse(path.read_text(encoding="utf-8"))
			stubs = [
				node.lineno
				for node in ast.walk(tree)
				if (isinstance(node, ast.Name) and node.id == "NotImplementedError")
				or (isinstance(node, ast.Attribute) and node.attr == "NotImplementedError")
			]
			self.assertEqual(stubs, [], path.name)

	def _fixture(self, *, export_access=False):
		return E2EFixtures.for_test(self, export_access=export_access)

	def _error(self, fx, fid, unknown_id):
		match fid:
			case "F56":
				return fx.call("get_export_status", export_id=unknown_id)
			case "F60":
				return fx.call("get_calendar", view="due", ym="2026-13")
			case "F61":
				return fx.call("get_context", user=fx.no_jarvis_user())
			case "F62" | "F66":
				exc = OperationalError(2013, "Fixture connection lost") if fid == "F62" else RuntimeError()
				with patch.object(pcal_gate, "entry", side_effect=exc):
					return fx.call("get_context")
			case "F63":
				first = fx.data(
					"get_list", kind="month", view="posting", side="receivable", ym="2026-12", page_size=1
				)
				token = first["next_cursor"]
				self.assertIsInstance(token, str)
				index = len(token) // 2
				replacement = "B" if token[index] == "A" else "A"
				tampered = token[:index] + replacement + token[index + 1 :]
				return fx.call(
					"get_list",
					kind="month",
					view="posting",
					side="receivable",
					ym="2026-12",
					page_size=1,
					cursor=tampered,
				)
			case "F64":
				user = fx.mask_user("Accounts Manager", "System Manager")
				frappe.db.commit()
				selection = day_due(day="2026-12-06")
				for _ in range(10):
					self.assertEqual(
						fx.call("export_list", user=user, **selection), {"ok": True, "data": None}
					)
				return fx.call("export_list", user=user, **selection)
			case "F65":
				with fx.as_mask_user(fx.user):
					return frappe.call(f"{__name__}._page_updated")
			case "F67":
				with fx.as_mask_user(fx.user):
					self.assertFalse(frappe.permissions.can_export("Purchase Invoice"))
				return fx.call("export_list", **day_due())
			case "F68":
				with fx.close_receivable():
					return fx.call("get_list", **day_due(side="receivable"))
			case "F69":
				with fx.mask_fields(("Purchase Invoice", "due_date")):
					return fx.call_ready("get_list", **day_due())
		self.fail(f"Unknown scenario {fid}")

	def _assert_shape(self, actual, expected, path=()):
		label = ".".join(map(str, path)) or "response"
		if isinstance(expected, dict):
			self.assertIsInstance(actual, dict, label)
			self.assertEqual(actual.keys(), expected.keys(), label)
			for key in expected:
				self._assert_shape(actual[key], expected[key], (*path, key))
		elif isinstance(expected, list):
			self.assertIsInstance(actual, list, label)
			if path[-1] == "days":
				self.assertEqual(len(actual), len(expected), label)
				for index, (day, fixture) in enumerate(zip(actual, expected, strict=True)):
					self.assertEqual(day["date"], fixture["date"], label)
					self._assert_shape(day, fixture, (*path, index))
			else:
				self.assertEqual(
					{_shape(item) for item in actual}, {_shape(item) for item in expected}, label
				)
		else:
			self.assertIs(type(actual), type(expected), label)
			if path and path[-1] in {
				"ok",
				"open_state",
				"is_empty",
				"queued",
				"refresh_overdue",
				"status",
				"schema",
			}:
				self.assertEqual(actual, expected, label)

	def _assert_scenario(self, actual, expected, fid):
		data, fixture = actual["data"], expected["data"]
		if data is None:
			return
		if "state" in fixture:
			self.assertEqual(data["state"], "refreshing" if fid == "F40" else fixture["state"])
		if "can_export" in fixture:
			self.assertEqual(data["can_export"], fixture["can_export"])
		if "rows" in fixture and fixture["rows"] and "row_kind" in fixture["rows"][0]:
			for field in ("row_kind", "adjustment_kind"):
				self.assertEqual(
					{row[field] for row in data["rows"]}, {row[field] for row in fixture["rows"]}
				)
		if fid in {"F46", "F47"}:
			self.assertEqual((data["sort"], data["order"]), ("date", "asc"))
		if fid == "F40":
			rows = data["rows"]
			self.assertEqual(sum(row["updating"] is True for row in rows), 1)
			self.assertTrue(
				any(Decimal(row["company"]["outstanding"]) == 0 for row in rows if not row["updating"])
			)
		if fid in {"F41", "F44"}:
			self.assertEqual(data["page"], fixture["page"])

	def _assert_status(self, fx, export_id, fid):
		result = fx.call("get_export_status", export_id=export_id)
		self._assert_status_payload(result, fid)
		self.assertEqual(result["data"]["export_id"], export_id)
		return result["data"]

	def _assert_status_payload(self, result, fid):
		expected = resolve(fid)
		self._assert_shape(result, expected)
		# The contract's old URL example has only four hex digits.
		normalize(result)
		self.assertEqual(result["data"]["state"], expected["data"]["state"])
		self.assertEqual(result["data"]["code"], expected["data"]["code"])
		self.assertEqual(result["data"].get("cause"), expected["data"].get("cause"))
		progress = result["data"]["progress"]
		if fid == "F53":
			self.assertTrue(0 < progress < 100)
		else:
			self.assertEqual(progress, expected["data"]["progress"])

	def _assert_calendar_sums(self, calendar):
		periods = [calendar["month"], *calendar["days"]]
		for period in periods:
			for side in SIDES:
				figures = period[side]
				self.assertEqual(Decimal(figures["grand"]), _sum(figures, "net", "tax"))
				self.assertEqual(Decimal(figures["total"]), _sum(figures, "grand", "rounding"))
			for field in ("net", "grand"):
				rec, pay = (Decimal(period[side][field]) for side in ("receivable", "payable"))
				self.assertEqual(Decimal(period["difference"][field]), rec - pay)
		for side in SIDES:
			for field, total in calendar["month"][side].items():
				self.assertEqual(
					Decimal(total),
					sum((Decimal(day[side][field]) for day in calendar["days"]), Decimal(0)),
					(side, field),
				)

	def _assert_book_lists(self, fx, calendar, side):
		view = calendar["view"]
		for day in calendar["days"]:
			figures = day[side]
			if not figures["count"]:
				continue
			result = fx.data("get_list", kind="day", side=side, view=view, date=day["date"])
			self.assertEqual(result["counts"][side], figures["count"])
			self.assertEqual(result["total"], figures["count"])
			for field, amount in result["list_total"].items():
				self.assertEqual(amount, figures[field])
		month = fx.data("get_list", kind="month", side=side, view=view, ym=calendar["ym"])
		self.assertGreater(month["total"], 0)
		self.assertEqual(month["total"], calendar["month"][side]["count"])
		self.assertEqual(month["counts"][side], month["total"])
		self.assertIsNone(month["next_cursor"])
		for field, amount in month["list_total"].items():
			self.assertEqual(amount, calendar["month"][side][field])
			self.assertEqual(
				Decimal(amount), sum((Decimal(row["company"][field]) for row in month["rows"]), Decimal(0))
			)

	def _assert_open_lists(self, fx, overview, side):
		cards = overview["cards"][side]
		outstanding = overview["outstanding"][side]
		self.assertEqual(Decimal(cards["total"]), _sum(cards, "overdue", "due_today"))
		self.assertEqual(cards["overdue"], outstanding["overdue"]["amount"])
		overdue = fx.data("get_list", kind="overdue_and_today", side=side)
		self.assertEqual(overdue["list_total"]["outstanding"], cards["total"])
		for field in ("amount", "count"):
			self.assertEqual(
				Decimal(outstanding["total"][field]),
				sum((Decimal(outstanding[bucket][field]) for bucket in BUCKETS), Decimal(0)),
			)
		for bucket in BUCKETS:
			result = fx.data("get_list", kind="open_bucket", side=side, bucket=bucket)
			self.assertEqual(result["list_total"]["outstanding"], outstanding[bucket]["amount"])
			self.assertEqual(result["total"], outstanding[bucket]["count"])
		adjustments = fx.data("get_list", kind="adjustments", side=side)
		self.assertEqual(adjustments["total"], outstanding["adjustments"]["count"])
		self.assertEqual(adjustments["list_total"]["total"], outstanding["adjustments"]["amount"])
		for row in adjustments["rows"]:
			for field in ("company", "party_currency"):
				self.assertIsNone(row[field]["net"])
				self.assertIsNone(row[field]["tax"])


def _shape(value):
	if isinstance(value, dict):
		return frozenset((key, _shape(item)) for key, item in value.items())
	if isinstance(value, list):
		return frozenset(_shape(item) for item in value)
	return type(value)


def _sum(figures, *keys):
	return sum((Decimal(figures[key]) for key in keys), Decimal(0))
