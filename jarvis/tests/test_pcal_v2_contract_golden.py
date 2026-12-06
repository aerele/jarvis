# PLAN-QUESTION: F05 is a format example. Compare its formats to the context assembler's formats.
# PLAN-QUESTION: F15 retains the overview's updating count. Model all five as visible to this actor.
# PLAN-QUESTION: F46 echoes the base sort. The assembler takes the effective sort from the list reader.
# PLAN-QUESTION: Apply base masks to party amounts when those amounts can come from base fields.
# PLAN-QUESTION: Returns use posting dates in the Due view. Hide that set when a masked date can place a return.
"""Layer A compares payloads from primitive read results to the pinned contract."""

from datetime import date, datetime
from unittest import TestCase

from jarvis.payment_calendar.v2 import payload
from jarvis.payment_calendar.v2.errors import HiddenByMask
from jarvis.payment_calendar.v2.format_rules import intl_chain, number_format_block
from jarvis.payment_calendar.v2.money import dec, nadd
from jarvis.payment_calendar.v2.month_book import BookSums
from jarvis.payment_calendar.v2.open_reads import OpenDay, OpenFigures, OpenTotal
from jarvis.tests.pcal_v2_contract import load, normalize, resolve

_SIDES = ("payable", "receivable")
_INVOICES = dict(zip(_SIDES, ("Purchase Invoice", "Sales Invoice"), strict=True))
_TODAY = date(2026, 12, 5)
_BUCKETS = ("overdue", "this_month", "after_this_month", "no_due_date")
_ROW_KEYS = (
	"row_kind",
	"voucher_type",
	"voucher_no",
	"party_type",
	"party",
	"party_name",
	"posting_date",
	"due_date",
	"is_return",
	"on_hold",
	"is_opening",
	"adjustment_kind",
	"updating",
)
_SCENARIOS = {
	"F01": "companies",
	"F02": "context",
	"F03": "context",
	"F04": "context",
	"F05": "context",
	"F06": "preferences",
	"F07": "preferences",
	"F08": "preferences",
	"F10": "overview",
	"F11": "overview",
	"F12": "overview",
	"F13": "overview",
	"F14": "overview",
	"F15": "overview",
	"F16": "overview",
	"F17": "overview",
	"F18": "overview",
	"F19": "overview",
	"F20": "calendar",
	"F21": "calendar",
	"F22": "calendar",
	"F23": "calendar",
	"F24": "calendar",
	"F25": "calendar",
	"F26": "calendar",
	"F27": "calendar",
	"F28": "calendar",
	"F29": "calendar",
	"F30": "calendar",
	"F31": "calendar",
	"F32": "calendar",
	"F33": "calendar",
	"F40": "list",
	"F41": "list",
	"F42": "list",
	"F43": "list",
	"F44": "list",
	"F45": "list",
	"F46": "list",
	"F47": "list",
	"F48": "list",
	"F49": "list",
	"F50": "csv",
	"F51": "background",
	"F52": "export_status",
	"F53": "export_status",
	"F54": "export_status",
	"F55": "export_status",
	"F56": "error",
	"F57": "csv",
	"F58": "background",
	"F60": "error",
	"F61": "error",
	"F62": "error",
	"F63": "error",
	"F64": "error",
	"F65": "error",
	"F66": "error",
	"F67": "error",
	"F68": "error",
	"F69": "error",
}
# Rows on other pages, summarized as (count, N, G, T, open).
_OTHER_PAGES = {
	"F41": (17, "973978.04", "1149292.88", "1149293.29", "1094409.52"),
	"F44": (8, "223672.84", "263933.95", "263934.05", "130561.44"),
}


class TestPcalV2ContractGolden(TestCase):
	def test_case_table_covers_61(self):
		self.assertEqual(len(_SCENARIOS), 61)
		self.assertEqual(_SCENARIOS.keys(), load().keys())
		self.assertEqual(
			{fid for fid, kind in _SCENARIOS.items() if kind in _ASSEMBLERS},
			{"F05", *(fid for fid in load() if "schema" in (resolve(fid).get("data") or {}))},
		)

	def test_golden_bootstrap_F02_F05(self):
		self._assert_golden("context")

	def test_golden_overview_F10_F19(self):
		self._assert_golden("overview")

	def test_golden_calendar_F20_F33(self):
		self._assert_golden("calendar")

	def test_golden_lists_F40_F49(self):
		self._assert_golden("list")

	def test_extractor_allow_list(self):
		base = resolve("F20")["data"]
		expected = _calendar_days(base)
		base["month"] = {"forbidden_probe": "123.45"}
		line = base["days"][1]
		line["difference"] = {"net": "123.45"}
		line["payable"].update(tax="123.45", rounding="123.45", hidden_probe="123.45")
		self.assertEqual(_calendar_days(base), expected)

		base = resolve("F40")["data"]
		row = base["rows"][0]
		expected = _row(row)
		row["hidden_probe"] = "123.45"
		row["company"].update(rounding="123.45", hidden_probe="123.45")
		base["list_total"] = {"net": "123.45"}
		self.assertEqual(_row(row), expected)
		self.assertEqual(_list_totals("F40", [_row(row) for row in base["rows"]]).net, dec("303669.31"))

	def test_receive_net_null_unit(self):
		rec = payload.side_figures(BookSums(1, dec(10), dec(12), dec(12)), OpenDay(), 2, {"net"})
		pay = payload.side_figures(BookSums(1, dec(6), dec(8), dec(8)), OpenDay(), 2, set())
		self.assertIsNone(rec["net"])
		self.assertIsNone(rec["tax"])
		self.assertEqual(payload.difference(rec, pay), {"net": None, "grand": dec(4)})
		self.assertEqual(payload.difference(None, pay), {"net": None, "grand": None})

	def test_adjustment_row_nulls(self):
		facts = resolve("F43")["data"]
		row = _row(facts["rows"][0])
		for amounts in (row["company"], row["party_currency"]):
			amounts.update(net=dec(123), grand=dec(456))
		result = _list("F43", facts, facts, rows=[row])
		actual = result["rows"][0]
		for key in ("company", "party_currency"):
			self.assertIsNone(actual[key]["net"])
			self.assertIsNone(actual[key]["tax"])
			self.assertEqual(actual[key]["rounding"], "0.00")
		self.assertEqual(actual["company"]["total"], "-200000.00")
		self.assertIsNone(result["list_total"]["net"])
		self.assertIsNone(result["list_total"]["tax"])

	def test_month_sum_raw_round_once(self):
		facts = resolve("F30")["data"]
		days = {date(2027, 3, day): BookSums(1, dec("0.005"), dec("0.015"), dec("0.025")) for day in (1, 2)}
		pay = {date(2027, 3, 1): BookSums(1, dec("0.004"), dec("0.004"), dec("0.004"))}
		result = _calendar(
			"F30",
			facts,
			facts,
			sides={
				"receivable": payload.CalendarSide(days, {}),
				"payable": payload.CalendarSide(pay, {}),
			},
		)
		self.assertEqual([day["receivable"]["net"] for day in result["days"][:2]], ["0.01", "0.01"])
		self.assertEqual(result["days"][0]["difference"]["net"], "0.00")
		self.assertEqual(
			result["month"]["receivable"],
			{
				"count": 2,
				"net": "0.01",
				"tax": "0.02",
				"grand": "0.03",
				"rounding": "0.02",
				"total": "0.05",
				"outstanding": "0.00",
				"updating": 0,
			},
		)
		self.assertEqual(result["month"]["difference"]["net"], "0.01")

	def test_empty_side_payload_is_empty(self):
		facts = resolve("F26")["data"]
		base = resolve("F20")["data"]
		sides = _calendar_days(base)
		sides["payable"] = payload.CalendarSide({}, {})
		result = _calendar("F26", base, facts, sides=sides)
		self.assertIs(result["is_empty"], True)
		self.assertEqual(result["month"]["payable"]["count"], 0)
		self.assertEqual(result["month"]["payable"]["total"], "0.00")
		self.assertIsNone(result["month"]["receivable"])
		self.assertEqual(result["month"]["difference"], {"net": None, "grand": None})

	def test_f28_count_zero_day_keeps_figures(self):
		result = _assemble("F28")["data"]
		empty = [day for day in result["days"] if day["payable"]["count"] == 0]
		occupied = [day for day in result["days"] if day["payable"]["count"] > 0]
		self.assertTrue(empty)
		self.assertEqual(len(occupied), 16)
		for day in empty:
			self.assertEqual((day["payable"]["net"], day["payable"]["tax"]), ("0.00", "0.00"))
			self.assertEqual(day["difference"]["net"], day["receivable"]["net"])
		for day in occupied:
			self.assertIsNone(day["payable"]["net"])
			self.assertIsNone(day["payable"]["tax"])
			self.assertIsNone(day["difference"]["net"])

	def test_row_masks_follow_amount_source(self):
		base = resolve("F40")["data"]
		facts = resolve("F40")["data"]
		facts["access"]["payable"]["hidden"] = {"net": ["Purchase Invoice"]}
		row = _row(base["rows"][0])
		for from_base in (True, False, None):
			with self.subTest(from_base=from_base):
				row["party_amounts_from_base"] = from_base
				actual = _list("F40", base, facts, rows=[row])["rows"][0]
				self.assertIsNone(actual["company"]["net"])
				self.assertIsNone(actual["company"]["tax"])
				self.assertEqual(actual["party_currency"]["net"], "88600.06" if from_base is False else None)
				self.assertEqual(actual["party_currency"]["tax"], "15948.01" if from_base is False else None)

	def test_off_page_mask_hides_whole_list_figure(self):
		base = resolve("F40")["data"]
		base.update(page_size=1, next_cursor="next")
		facts = resolve("F40")["data"]
		facts["access"]["payable"]["hidden"] = {"grand": ["Purchase Invoice"]}
		row = _row(base["rows"][0])
		row.update(row_kind="due", voucher_type="Journal Entry")
		row["company"] = {"net": dec(1), "grand": dec(1), "total": dec(1), "outstanding": dec(1)}
		totals = payload.ListTotals(
			2,
			dec(3),
			dec(5),
			dec(6),
			dec(2),
			{"Journal Entry", "Purchase Invoice"},
		)
		actual = _list("F40", base, facts, rows=[row], totals=totals)
		self.assertEqual(actual["rows"][0]["company"]["total"], "1.00")
		self.assertIsNone(actual["list_total"]["tax"])
		self.assertIsNone(actual["list_total"]["total"])
		self.assertEqual(actual["list_total"]["net"], "3.00")

	def test_masked_posting_date_hides_due_membership_for_returns(self):
		base = resolve("F20")["data"]
		facts = resolve("F20")["data"]
		facts["access"]["payable"]["hidden"] = {"posting_basis": ["Purchase Invoice"]}
		candidates = _candidates("F20")
		candidates["payable"]["due_returns"] = {"Purchase Invoice"}
		calendar = _calendar("F20", base, facts, candidates=candidates)
		self.assertIsNone(calendar["is_empty"])
		self.assertTrue(all(value is None for value in calendar["month"]["payable"].values()))

		base = resolve("F40")["data"]
		facts = {**base, "access": facts["access"]}
		with self.assertRaises(HiddenByMask):
			_list("F40", base, facts, candidates=candidates)

		del candidates["payable"]["due_returns"]
		with self.assertRaises(HiddenByMask):
			_list("F40", base, facts, candidates=candidates)

		candidates["payable"]["due_returns"] = set()
		self.assertEqual(_list("F40", base, facts, candidates=candidates)["total"], 3)

	def _assert_golden(self, group):
		for fid, kind in _SCENARIOS.items():
			if kind == group:
				with self.subTest(fid=fid):
					self.assertEqual(normalize(_assemble(fid)), normalize(resolve(fid)))


def _assemble(fid):
	fixtures = load()
	base_id = fid
	while "$base" in fixtures[base_id]:
		base_id = fixtures[base_id]["$base"]
	data = _ASSEMBLERS[_SCENARIOS[fid]](fid, fixtures[base_id]["data"], resolve(fid)["data"])
	return {"ok": True, "data": data}


def _context(fid, base, facts):
	format_only = fid == "F05"
	company = resolve("F02")["data"]["company"] if format_only else base["company"]
	result = payload.context_payload(
		company["name"],
		company["currency"],
		_TODAY,
		facts.get("access", {}),
		facts.get("can_export", {}),
		_formats(base["formats"]),
	)
	return {"formats": result["formats"]} if format_only else result


def _overview(fid, base, facts):
	figures = {}
	for side in _SIDES:
		values = base["outstanding"][side]
		buckets = {name: _open_total(values[name]) for name in _BUCKETS}
		figures[side] = OpenFigures(
			buckets["overdue"].amount,
			dec(base["cards"][side]["due_today"]),
			buckets,
			OpenTotal(),
			_open_total(values["adjustments"]),
			(5 if fid == "F15" else 3) if side == "payable" else 2,
			False,
		)
	return payload.overview_payload(
		_header(facts),
		today=_TODAY,
		currency=base["currency"],
		p=2,
		figures=figures,
		candidates=_candidates(fid),
	)


def _calendar(fid, base, facts, *, sides=None, candidates=None):
	return payload.calendar_payload(
		_header(facts),
		view=base["view"],
		ym=base["ym"],
		currency=base["currency"],
		p=2,
		open_state=facts["open_state"],
		sides=_calendar_days(base) if sides is None else sides,
		candidates=_candidates(fid) if candidates is None else candidates,
	)


def _list(fid, base, facts, *, rows=None, totals=None, candidates=None):
	if rows is None:
		rows = [] if fid == "F48" else [_row(row) for row in base["rows"]]
	kind, side, view = (base[key] for key in ("kind", "side", "view"))
	totals = _list_totals(fid, rows) if totals is None else totals
	counts = {}
	if kind in ("day", "month"):
		counts[side] = totals.count
		counts["receivable" if side == "payable" else "payable"] = {"F41": 18, "F48": 0}.get(fid, 2)
	return payload.list_payload(
		_header(facts),
		kind=kind,
		side=side,
		view=view,
		date=facts["date"],
		ym=base["ym"],
		bucket=base["bucket"],
		sort=facts["sort"],
		order=facts["order"],
		currency=base["currency"],
		p=2,
		open_state=facts["open_state"],
		counts=counts,
		totals=totals,
		rows=rows,
		formats=_currency_blocks(base["formats"]),
		page=base["page"],
		page_size=base["page_size"],
		prev_cursor=base["prev_cursor"],
		next_cursor=base["next_cursor"],
		candidates=_candidates(fid) if candidates is None else candidates,
	)


_ASSEMBLERS = {"context": _context, "overview": _overview, "calendar": _calendar, "list": _list}


def _header(facts):
	return payload.header(
		facts["company"],
		facts["state"],
		access=facts["access"],
		today=_TODAY,
		as_of=datetime.fromisoformat(facts["as_of"]["at"]),
		job=facts["job"],
		refresh_overdue=facts["refresh_overdue"],
	)


def _candidates(fid):
	result = {}
	for side, invoice in _INVOICES.items():
		result[side] = {source: {invoice} for source in ("due", "posting", "open")}
		result[side]["el_placement"] = set()
	if fid in ("F19", "F33"):
		for source in ("due", "open", "el_placement"):
			result["payable"][source].add("Journal Entry")
	if fid == "F32":
		result["payable"]["open"].add("Journal Entry")
	return result


def _calendar_days(base):
	result = {}
	for side, invoice in _INVOICES.items():
		book_days, open_days, doctypes = {}, {}, {}
		for row in base["days"]:
			day = date.fromisoformat(row["date"])
			values = row[side]
			book_days[day] = BookSums(
				values["count"], *(dec(values[key]) for key in ("net", "grand", "total"))
			)
			open_days[day] = OpenDay(amount=dec(values["outstanding"]), updating=values["updating"])
			doctypes[day] = {invoice} if values["count"] else set()
		result[side] = payload.CalendarSide(book_days, open_days, doctypes)
	return result


def _open_total(values):
	return OpenTotal(dec(values["amount"]), values["count"])


def _row(source):
	row = {key: source[key] for key in _ROW_KEYS}
	term = source["term"]
	row["term_idx"] = term["idx"] if term else None
	row["term_count"] = term["count"] if term else source["term_count"] or 1
	for key in ("company", "party_currency"):
		amounts = source[key]
		# Rows on the wire omit G. Recover it from N + tax. Rounding is checked from T - G.
		row[key] = {
			"net": dec(amounts["net"]) if amounts["net"] is not None else None,
			"grand": nadd(amounts["net"], amounts["tax"]),
			"total": dec(amounts["total"]),
			"outstanding": dec(amounts["outstanding"]) if amounts["outstanding"] is not None else None,
		}
	row["party_currency"]["currency"] = source["party_currency"]["currency"]
	return row


def _list_totals(fid, rows):
	row_count, net, grand, total, outstanding = _OTHER_PAGES.get(fid, (0, 0, 0, 0, 0))
	doctypes = {row["voucher_type"] for row in rows}
	amounts = [row["company"] for row in rows]
	return payload.ListTotals(
		len(rows) + row_count,
		nadd(net, *(row["net"] for row in amounts)),
		nadd(grand, *(row["grand"] for row in amounts)),
		nadd(total, *(row["total"] for row in amounts)),
		nadd(outstanding, *(row["company"]["outstanding"] for row in rows if not row["updating"])),
		doctypes,
	)


def _formats(source):
	result = {
		"currency": _currency_blocks(source["currency"]),
		"date": {
			key: source["date"][key] for key in ("date_format", "time_format", "time_zone", "first_weekday")
		},
		"language": {
			"code": source["language"]["code"],
			"intl_chain": intl_chain(source["language"]["code"]),
		},
	}
	if "precision" in source:
		result["precision"] = 2
	return result


def _currency_blocks(source):
	return {
		code: number_format_block(
			code,
			block["number_format"],
			symbol=block["symbol"],
			symbol_on_right=block["symbol_on_right"],
			show_symbol=block["show_symbol"],
		)
		for code, block in source.items()
	}
