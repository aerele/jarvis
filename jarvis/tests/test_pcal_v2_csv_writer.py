# PLAN-QUESTION: Which list_kind values and list-level fields does the writer receive?
# Use due, posting, adjustments, overdue_and_today and open_bucket. Pass company_currency and open_state
# on each row, and set outstanding_hidden when a mask takes precedence over preparing.
# PLAN-QUESTION: OP-16 uses bucket names with underscores. Use hyphens to meet the ASCII slug rule.

from codecs import BOM_UTF8
from datetime import datetime
from decimal import Decimal
from itertools import chain
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from jarvis.payment_calendar.v2 import csv_writer

_HEADER_PREFIX = '"Voucher No","Voucher Type","Term","Party",'
_HEADER_SUFFIX = ',"Net Total","Taxes and Charges","Total Amount","Outstanding Amount","Currency"\r\n'
_STAMP = datetime(2026, 12, 5, 13, 8)


class TestCsvWriter(TestCase):
	def setUp(self):
		translate = patch.object(csv_writer, "_", side_effect=lambda text: text)
		self.translate = translate.start()
		self.addCleanup(translate.stop)

	def test_f50_body_exact(self):
		rows = [
			_row(
				"PINV-26-04109",
				"Purchase Invoice",
				"Lakshmi Steel Traders",
				"2026-12-05",
				("88600.06", "15948.01", "104548.00", "104548.00"),
				term={"idx": 2, "count": 2},
			),
			_row(
				"PINV-26-04150",
				"Purchase Invoice",
				"Kaveri Packaging LLP",
				"2026-12-05",
				("90568.75", "16302.38", "106871.13", "0.00"),
				term={"idx": 1, "count": 2},
			),
			_row(
				"PINV-26-04190",
				"Purchase Invoice",
				"Srivari Cables Private Limited",
				"2026-12-05",
				("124500.50", "22410.09", "146910.59", None),
				updating=True,
			),
		]
		expected = (
			_HEADER_PREFIX
			+ '"Due Date"'
			+ _HEADER_SUFFIX
			+ '"PINV-26-04109","Purchase Invoice","Term 2 of 2","Lakshmi Steel Traders","2026-12-05",'
			'88600.06,15948.01,104548.00,104548.00,"INR"\r\n'
			'"PINV-26-04150","Purchase Invoice","Term 1 of 2","Kaveri Packaging LLP","2026-12-05",'
			'90568.75,16302.38,106871.13,0.00,"INR"\r\n'
			'"PINV-26-04190","Purchase Invoice","","Srivari Cables Private Limited","2026-12-05",'
			'124500.50,22410.09,146910.59,"updating","INR"\r\n'
		)
		self.assertEqual(_body("due", rows), BOM_UTF8 + expected.encode())

	def test_f57_body_exact(self):
		items = (
			(
				"ACC-PAY-2026-00312",
				"Payment Entry",
				"Annapurna Foods Private Limited",
				"2026-11-03",
				"-200000.00",
				"advance",
			),
			(
				"SINV-RET-26-03819",
				"Sales Invoice",
				"Sundaram Electricals Limited",
				"2026-11-03",
				"-93476.76",
				"return",
			),
			(
				"ACC-PAY-2026-00314",
				"Payment Entry",
				"Murugan Engineering Works",
				"2026-11-12",
				"-71612.50",
				"unallocated_payment",
			),
			(
				"SINV-RET-26-03835",
				"Sales Invoice",
				"Sundaram Electricals Limited",
				"2026-11-27",
				"-57258.00",
				"return",
			),
			(
				"SINV-RET-26-03817",
				"Sales Invoice",
				"Annapurna Foods Private Limited",
				"2026-10-30",
				"-33333.00",
				"return",
			),
		)
		rows = [
			_row(
				no,
				doctype,
				party,
				None,
				(None, None, amount, amount),
				adjustment_kind=kind,
				posting_date=date,
			)
			for no, doctype, party, date, amount, kind in items
		]
		expected = (
			_HEADER_PREFIX
			+ '"Posting Date"'
			+ _HEADER_SUFFIX
			+ '"ACC-PAY-2026-00312","Payment Entry","Advance","Annapurna Foods Private Limited","2026-11-03",'
			',,-200000.00,-200000.00,"INR"\r\n'
			'"SINV-RET-26-03819","Sales Invoice","Credit Note","Sundaram Electricals Limited","2026-11-03",'
			',,-93476.76,-93476.76,"INR"\r\n'
			'"ACC-PAY-2026-00314","Payment Entry","Unallocated Payment","Murugan Engineering Works","2026-11-12",'
			',,-71612.50,-71612.50,"INR"\r\n'
			'"SINV-RET-26-03835","Sales Invoice","Credit Note","Sundaram Electricals Limited","2026-11-27",'
			',,-57258.00,-57258.00,"INR"\r\n'
			'"SINV-RET-26-03817","Sales Invoice","Credit Note","Annapurna Foods Private Limited","2026-10-30",'
			',,-33333.00,-33333.00,"INR"\r\n'
		)
		self.assertEqual(_body("adjustments", rows), BOM_UTF8 + expected.encode())
		for kind, doctype, label in (
			("return", "Purchase Invoice", "Debit Note"),
			("surplus", "Sales Invoice", "Overpayment"),
			("exchange_adjustment", "Journal Entry", "Exchange Gain/Loss"),
			("journal_entry", "Journal Entry", "Journal Entry"),
			("other", "Payroll Entry", "Payroll Entry"),
		):
			with self.subTest(kind=kind, doctype=doctype):
				row = _row("V-1", doctype, "Party", None, (None,) * 4, adjustment_kind=kind)
				self.assertIn(f'"V-1","{doctype}","{label}",'.encode(), _body("adjustments", [row]))

	def test_formula_escape_text_only(self):
		for char in ("=", "+", "-", "@", "\t", "\r"):
			with self.subTest(char=char):
				self.assertEqual(csv_writer.escape_text(char + "X"), "'" + char + "X")
		self.assertEqual(csv_writer.escape_text("X"), "X")
		row = _row("V-1", "Sales Invoice", 'Example, "Quoted"', "2026-12-05", ("1.00", None, None, None))
		self.translate.side_effect = lambda text: '=Parté "' if text == "Party" else text
		body = _body("due", [row])
		self.assertIn('"\'=Parté """'.encode(), body)
		self.assertIn(b'"Example, ""Quoted"""', body)
		self.assertEqual(
			[call.args[0] for call in self.translate.call_args_list], list(csv_writer.HEADERS["due"])
		)

	def test_fixed_adjustment_label_translates_and_stored_voucher_type_does_not(self):
		self.translate.side_effect = lambda text: "Journalbuchung" if text == "Journal Entry" else text
		rows = [
			_row("V-1", "Journal Entry", None, None, (None,) * 4, adjustment_kind="journal_entry"),
			_row("V-2", "Journal Entry", None, None, (None,) * 4, adjustment_kind="other"),
		]
		body = _body("adjustments", rows)
		self.assertIn(b'"V-1","Journal Entry","Journalbuchung",', body)
		self.assertIn(b'"V-2","Journal Entry","Journal Entry",', body)

	def test_negative_number_not_escaped(self):
		row = _row("V-1", "Sales Invoice", "Party", None, ("-10.005", None, "-10.005", None))
		row["party_currency"] = {
			"currency": "JPY",
			"net": Decimal("-22.5"),
			"tax": None,
			"total": "-22.5",
			"outstanding": "0E-9",
		}
		self.assertIn(b",-10.01,,-10.01,,", _body("due", [row]))
		self.assertIn(b',-23,,-23,0,"JPY"', _body("due", [row], currency_mode="party", p=0))
		row["company"]["net"] = float("-10.005")
		with self.assertRaises(TypeError):
			_body("due", [row])

	def test_party_minus_x_escaped(self):
		row = _row("V-1", "Sales Invoice", "-X", "2026-12-05", ("-1.000", None, None, None))
		row["posting_date"] = "2026-12-04"
		expected = (
			'"Voucher No","Voucher Type","Party","Posting Date"'
			+ _HEADER_SUFFIX
			+ '"V-1","Sales Invoice","\'-X","2026-12-04",-1.000,,,,"INR"\r\n'
		)
		self.assertEqual(_body("posting", [row], p=3), BOM_UTF8 + expected.encode())

	def test_null_empty_cell(self):
		for kind in ("due", "overdue_and_today", "open_bucket"):
			with self.subTest(kind=kind):
				row = _row("V-1", "Sales Invoice", None, None, (None,) * 4)
				body = _body(kind, [row], currency_mode="party")
				self.assertIn(b'"Due Date"', body)
				self.assertTrue(body.endswith(b'"V-1","Sales Invoice","",,,,,,,\r\n'))
		row = _row("V-1", "Sales Invoice", None, None, (None,) * 4, adjustment_kind=None, is_return=True)
		self.assertTrue(_body("adjustments", [row]).endswith(b'"V-1","Sales Invoice",,,,,,,,"INR"\r\n'))

	def test_updating_preparing_text(self):
		row = _row("V-1", "Sales Invoice", "Party", None, ("1.00", "0.00", "1.00", None))
		row["updating"] = True
		self.assertIn(b',"updating","INR"', _body("due", [row]))
		row.update(updating=None, open_state="preparing")
		self.assertIn(b',"preparing","INR"', _body("due", [row]))
		row["outstanding_hidden"] = True
		self.assertIn(b',1.00,,"INR"', _body("due", [row]))
		self.translate.assert_any_call("updating")
		self.translate.assert_any_call("preparing")

	def test_slug_each_kind(self):
		cases = (
			({"kind": "day", "view": "due", "date": "2026-12-05"}, "due-on-2026-12-05-payable"),
			({"kind": "month", "view": "due", "ym": "2026-12"}, "due-in-2026-12-payable"),
			({"kind": "day", "view": "posting", "date": "2026-12-05"}, "posted-on-2026-12-05-payable"),
			({"kind": "month", "view": "posting", "ym": "2026-12"}, "posted-in-2026-12-payable"),
			({"kind": "overdue_and_today"}, "overdue-payables"),
			({"kind": "overdue_and_today", "side": "receivable"}, "overdue-receivables"),
			({"kind": "open_bucket", "bucket": "overdue"}, "outstanding-payable-overdue"),
			({"kind": "open_bucket", "bucket": "this_month"}, "outstanding-payable-this-month"),
			({"kind": "open_bucket", "bucket": "after_this_month"}, "outstanding-payable-after-this-month"),
			({"kind": "open_bucket", "bucket": "no_due_date"}, "outstanding-payable-no-due-date"),
			({"kind": "adjustments", "side": "receivable"}, "adjustments-receivable"),
		)
		for selection, expected in cases:
			with self.subTest(selection=selection):
				args = SimpleNamespace(**({"side": "payable"} | selection))
				self.assertEqual(csv_writer.file_slug(args, _STAMP), expected + "-20261205-1308")

	def test_slug_ascii_token_chars_only(self):
		args = SimpleNamespace(
			kind="open_bucket", side="receivable", bucket="after_this_month", company="Ä /"
		)
		self.assertRegex(csv_writer.file_slug(args, _STAMP), r"\A[a-z0-9-]{1,80}\Z")
		for bucket in ("ä", "../x", 'x"\r\n'):
			with self.subTest(bucket=bucket), self.assertRaises(ValueError):
				csv_writer.file_slug(SimpleNamespace(kind=args.kind, side=args.side, bucket=bucket), _STAMP)


def _row(voucher_no, voucher_type, party_name, due_date, amounts, **fields):
	return {
		"voucher_no": voucher_no,
		"voucher_type": voucher_type,
		"party_name": party_name,
		"due_date": due_date,
		"company_currency": "INR",
		"company": dict(zip(("net", "tax", "total", "outstanding"), amounts, strict=True)),
		**fields,
	}


def _body(kind, rows, *, currency_mode="company", p=2):
	cells = (csv_writer.row_cells(row, kind, currency_mode, p) for row in rows)
	return csv_writer.encode(chain((csv_writer.HEADERS[kind],), cells))
