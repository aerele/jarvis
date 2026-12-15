# PLAN-QUESTION: F54 has a four-hex file suffix. Keep the pinned fixture verbatim and
# make normalize reject it, as EXPORT_FILE_RE requires 32 hex characters.
# PLAN-QUESTION: C0 replaced F28's $map with $set. Check each F28 day and use F25 to test $map.
# PLAN-QUESTION: F48 is empty, but F20 has a payable row on that date.
# Check F48's zero figures against its own rows and use F40 for day-list parity.

from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from jarvis.payment_calendar.v2.constants import SCHEMA, SCHEMA_METHODS
from jarvis.tests import pcal_v2_contract as contract

_ROOT = Path(__file__).resolve().parents[2]
_FIXTURE_PATH = _ROOT / "frontend/src/api/paymentCalendarV2Fixtures.json"
_SIDES = ("payable", "receivable")
_BUCKETS = ("overdue", "this_month", "after_this_month", "no_due_date")


class TestContractLoader(TestCase):
	def test_61_ids(self):
		expected = {
			f"F{number:02d}" for number in (*range(1, 9), *range(10, 34), *range(40, 59), *range(60, 70))
		}
		self.assertEqual(set(contract.load()), expected)
		self.assertEqual(len(expected), 61)

	def test_pinned_sha256(self):
		self.assertEqual(
			sha256(_FIXTURE_PATH.read_bytes()).hexdigest(),
			"2ad9f16662d6bdaad5247331557607f63d33380f2c647a72e4ce502bc8f8e0aa",
		)

	def test_duckdb_declared_with_frappe_range(self):
		config = (_ROOT / "pyproject.toml").read_text(encoding="utf-8")
		self.assertIn('"duckdb~=1.4.3",', (line.strip() for line in config.splitlines()))

	def test_every_overlay_resolves(self):
		for fid, fixture in contract.load().items():
			with self.subTest(fid=fid):
				result = contract.resolve(fid)
				self.assertIn("ok", result)
				self.assertFalse({"$base", "$merge", "$set", "$map"} & result.keys())
				if "$base" not in fixture:
					self.assertTrue(result == fixture, "Base fixture changed")

		f31 = contract.resolve("F31")["data"]
		self.assertEqual(f31["state"], "refreshing")
		self.assertIs(f31["refresh_overdue"], True)
		f31["as_of"].clear()
		self.assertTrue(contract.resolve("F31")["data"]["as_of"])

	def test_set_replaces_with_empty_object(self):
		for fid, base in (("F45", "F40"), ("F48", "F40"), ("F49", "F42")):
			with self.subTest(fid=fid):
				self.assertEqual(contract.resolve(fid)["data"]["formats"], {})
				self.assertTrue(contract.resolve(base)["data"]["formats"])
		self.assertIsNone(contract.resolve("F45")["data"]["rows"])
		self.assertEqual(contract.resolve("F48")["data"]["rows"], [])
		for row in contract.resolve("F49")["data"]["rows"]:
			self.assertIsNone(row["party"])
			self.assertIsNone(row["party_name"])
			self.assertIsNone(row["party_currency"])

	def test_map_applies_to_every_day(self):
		due_days = contract.resolve("F20")["data"]["days"]
		mapped_days = contract.resolve("F25")["data"]["days"]
		self.assertEqual(len(mapped_days), 31)
		for base, day in zip(due_days, mapped_days, strict=True):
			with self.subTest(fid="F25", date=base["date"]):
				self.assertEqual(day["date"], base["date"])
				for side in _SIDES:
					self.assertEqual(day[side], {**base[side], "outstanding": None, "updating": None})

		posting_days = contract.resolve("F21")["data"]["days"]
		masked = contract.resolve("F28")["data"]
		masked_count = 0
		for base, day in zip(posting_days, masked["days"], strict=True):
			with self.subTest(fid="F28", date=base["date"]):
				if base["payable"]["count"]:
					expected = {
						**base,
						"payable": {**base["payable"], "net": None, "tax": None},
						"difference": {**base["difference"], "net": None},
					}
					self.assertEqual(day, expected)
					masked_count += 1
				else:
					self.assertEqual(day, base)
		self.assertEqual(masked_count, 16)
		self.assertIsNone(masked["month"]["payable"]["net"])
		self.assertIsNone(masked["month"]["payable"]["tax"])
		self.assertIsNone(masked["month"]["difference"]["net"])

	def test_s10_identities_hold_in_fixtures(self):
		for fid in contract.load():
			with self.subTest(fid=fid):
				data = contract.resolve(fid).get("data") or {}
				if data.get("days") is not None:
					self._assert_calendar_identities(data)
				if data.get("cards") is not None:
					self._assert_overview_identities(data)
				if data.get("list_total") is not None:
					self._assert_list_row_identities(data)

		overview = contract.resolve("F10")["data"]
		day_list = contract.resolve("F40")["data"]
		day = next(day for day in contract.resolve("F20")["data"]["days"] if day["date"] == day_list["date"])
		figures = day[day_list["side"]]
		self.assertEqual(day_list["total"], figures["count"])
		self.assertEqual(day_list["list_total"], {key: figures[key] for key in day_list["list_total"]})
		for key in ("net", "tax", "total"):
			self.assertEqual(
				_sum_amounts(row["company"][key] for row in day_list["rows"]), Decimal(figures[key])
			)
		open_rows = (row["company"]["outstanding"] for row in day_list["rows"] if not row["updating"])
		self.assertEqual(_sum_amounts(open_rows), Decimal(figures["outstanding"]))

		empty = contract.resolve("F48")["data"]
		self.assertEqual(empty["total"], len(empty["rows"]))
		self.assertEqual(empty["counts"], dict.fromkeys(_SIDES, 0))
		self.assertTrue(all(Decimal(amount) == 0 for amount in empty["list_total"].values()))

		month_list = contract.resolve("F41")["data"]
		month = contract.resolve("F21")["data"]["month"][month_list["side"]]
		self.assertEqual(month_list["list_total"], {key: month[key] for key in month_list["list_total"]})
		for fid in ("F42", "F49"):
			data = contract.resolve(fid)["data"]
			bucket = overview["outstanding"][data["side"]][data["bucket"]]
			self.assertEqual(data["total"], bucket["count"])
			self.assertEqual(data["list_total"]["outstanding"], bucket["amount"])
			self.assertEqual(
				_sum_amounts(row["company"]["outstanding"] for row in data["rows"]),
				Decimal(bucket["amount"]),
			)
		adjustments = contract.resolve("F43")["data"]
		adjustment_total = adjustments["list_total"]
		self.assertEqual(
			adjustment_total["outstanding"], overview["outstanding"]["receivable"]["adjustments"]["amount"]
		)
		self.assertIsNone(adjustment_total["net"])
		self.assertIsNone(adjustment_total["tax"])
		card_list = contract.resolve("F44")["data"]
		self.assertEqual(
			card_list["list_total"]["outstanding"], overview["cards"][card_list["side"]]["total"]
		)

	def test_schema_only_in_schema_methods(self):
		methods = {
			"get_context": (2, 3, 4),  # F05 supplies only formats.
			"get_overview": range(10, 20),
			"get_calendar": range(20, 34),
			"get_list": range(40, 50),
		}
		self.assertEqual(set(methods), SCHEMA_METHODS)
		expected = {f"F{number:02d}" for numbers in methods.values() for number in numbers}
		for fid in contract.load():
			with self.subTest(fid=fid):
				data = contract.resolve(fid).get("data")
				if fid in expected:
					self.assertEqual(data["schema"], SCHEMA)
				else:
					self.assertNotIn("schema", data or {})
		self.assertIsNone(contract.resolve("F07")["data"])

	def test_overlay_operation_order(self):
		fixtures = {
			"base": {"data": {"rows": [{"base": True}], "empty": {"keep": True}}},
			"child": {
				"$base": "base",
				"$map": {"rows": {"value": "map"}},
				"$set": {"data.rows": [{"value": "set", "from_set": True}]},
				"$merge": {"data": {"rows": [{"value": "merge"}], "empty": {}}},
			},
		}
		with patch.object(contract, "load", return_value=fixtures):
			self.assertEqual(
				contract.resolve("child"),
				{"data": {"rows": [{"value": "map", "from_set": True}], "empty": {"keep": True}}},
			)
			self.assertEqual(contract.resolve("base")["data"]["rows"], [{"base": True}])

	def test_normalize_only_replaces_contract_tokens(self):
		payload = {
			"ok": True,
			"data": {
				"prev_cursor": None,
				"next_cursor": "opaque",
				"export_id": "pcx-0123456789abcdef",
				"file_url": "/private/files/report-" + "0" * 32 + ".csv",
				"file_name": "report.csv",
				"rows": [{"total": "-0.00", "updating": False}],
			},
		}
		expected = {
			**payload["data"],
			"next_cursor": "<cursor>",
			"export_id": "<export_id>",
			"file_url": "/private/files/<file>",
		}
		self.assertEqual(contract.normalize(payload), {"ok": True, "data": expected})
		self.assertEqual(payload["data"]["next_cursor"], "opaque")
		self.assertEqual(contract.normalize(contract.resolve("F07")), {"ok": True, "data": None})
		self.assertIsNone(contract.normalize(contract.resolve("F52"))["data"]["file_url"])

	def test_normalize_rejects_bad_export_tokens(self):
		for field, value in (
			("export_id", "pcx-0123456789abcdef\n"),
			("export_id", 1),
			("export_id", None),
			("file_url", "/private/files/report-" + "0" * 32 + ".csv?x=1"),
			("file_url", 1),
		):
			with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
				contract.normalize({"ok": True, "data": {field: value}})
		with self.assertRaisesRegex(ValueError, "file_url"):
			contract.normalize(contract.resolve("F54"))

	def _assert_calendar_identities(self, data):
		for period in [data["month"], *data["days"]]:
			for side in _SIDES:
				figures = period[side]
				if figures:
					if figures["net"] is not None and figures["tax"] is not None:
						self._assert_sum(figures["grand"], figures["net"], figures["tax"])
					self._assert_sum(figures["total"], figures["grand"], figures["rounding"])
			for field in ("net", "grand"):
				recv, pay = ((period[side] or {}).get(field) for side in ("receivable", "payable"))
				difference = period["difference"][field]
				if recv is None or pay is None:
					self.assertIsNone(difference)
				else:
					self.assertEqual(Decimal(difference), Decimal(recv) - Decimal(pay))
		for side in _SIDES:
			for field, total in (data["month"][side] or {}).items():
				self._assert_sum(total, *((day[side] or {}).get(field) for day in data["days"]))

	def _assert_overview_identities(self, data):
		for side in _SIDES:
			card = data["cards"][side]
			if card:
				self._assert_sum(card["total"], card["overdue"], card["due_today"])
			outstanding = (data.get("outstanding") or {}).get(side)
			if outstanding and outstanding["total"]:
				for field in ("amount", "count"):
					self._assert_sum(
						outstanding["total"][field], *(outstanding[bucket][field] for bucket in _BUCKETS)
					)

	def _assert_list_row_identities(self, data):
		for row in data["rows"]:
			if row["row_kind"] == "adjustment":
				for key in ("company", "party_currency"):
					self.assertIsNone(row[key]["net"])
					self.assertIsNone(row[key]["tax"])
			if row["updating"]:
				self.assertIsNone(row["company"]["outstanding"])
				self.assertIsNotNone(row["company"]["total"])

	def _assert_sum(self, total, *parts):
		expected = _sum_amounts(parts)
		if expected is None:
			self.assertIsNone(total)
		else:
			self.assertEqual(Decimal(total), expected)


def _sum_amounts(values):
	total = Decimal(0)
	for value in values:
		if value is None:
			return None
		total += Decimal(value)
	return total
