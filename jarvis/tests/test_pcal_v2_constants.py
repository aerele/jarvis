"""R1a-AC00: the open-item index constants match the design (G-4a, SC2, section 4.2)."""

from datetime import date, timedelta
from decimal import Decimal
from unittest import TestCase

from jarvis.payment_calendar.open_index import constants as c


class ConstantsCase(TestCase):
	def test_values_match_design(self):
		self.assertEqual(c.INDEX_FORMAT, "pcal-index-2")
		self.assertEqual(c.OVERLAP, timedelta(hours=4))
		self.assertEqual(c.SIDES, ("Receivable", "Payable"))
		self.assertEqual(c.INVOICE_DOCTYPE, {"Receivable": "Sales Invoice", "Payable": "Purchase Invoice"})
		self.assertEqual(c.KINDS, ("term", "due", "adjustment", "breach"))
		self.assertEqual(
			c.ADJUSTMENT_KINDS,
			(
				"advance",
				"unallocated_payment",
				"return",
				"surplus",
				"exchange_adjustment",
				"journal_entry",
				"other",
			),
		)
		self.assertEqual(c.DATE_BASES, ("due", "posting"))
		self.assertEqual(c.UNDATED, date(9999, 12, 31))

	def test_sizes_and_slices_match_design(self):
		self.assertEqual(c.VOUCHERS_PER_TXN, 500)
		self.assertEqual(c.INSERT_CHUNK, 1000)
		self.assertEqual(c.DELETE_CHUNK, 1000)
		self.assertEqual(c.PS_PARENT_CHUNK, 1000)
		self.assertEqual(c.DELTA_SLICE_S, 120)
		self.assertEqual(c.REBUILD_SLICE_S, 240)
		self.assertEqual(c.REBUILD_VOUCHERS, 50_000)
		self.assertEqual(c.REBUILD_SHARE, Decimal("0.20"))
		self.assertIsInstance(c.REBUILD_SHARE, Decimal)
		self.assertEqual(c.REBUILD_SHARE_MIN_ROWS, 50_000)
		self.assertEqual(c.LARGE_REBUILD_ROWS, 50_000)
		self.assertEqual(c.WINDOW_MAX_DAYS, 120)
		self.assertEqual(c.LOCK_TIMEOUT_S, 5)
		self.assertEqual(c.DEADLOCK_RETRIES, 3)
		self.assertEqual(c.SEEN_SET_MAX_BYTES, 1_000_000)

	def test_reconcile_and_staleness_match_design(self):
		self.assertEqual(c.RECONCILE_INTERVAL, timedelta(hours=6))
		self.assertEqual(c.FULL_RECONCILE_INTERVAL, timedelta(hours=24))
		self.assertEqual(c.RECONCILE_CHUNK_S, 2)
		self.assertEqual(c.RECONCILE_PAUSE_S, 0.5)
		# G-4a: 5 min + drift (v15 1 min, v16 4 min) + 2 min slice.
		self.assertEqual(c.STALE_AFTER, {"15": timedelta(minutes=8), "16": timedelta(minutes=11)})
		self.assertEqual(c.REDIS_PREFIX, "jarvis:pcal2:")

	def test_doctype_names(self):
		self.assertEqual(c.DOCTYPE_OPEN_ITEM, "Jarvis Payment Calendar Open Item")
		self.assertEqual(c.DOCTYPE_OPEN_DAY, "Jarvis Payment Calendar Open Day")
		self.assertEqual(c.DOCTYPE_OUTLIER, "Jarvis Payment Calendar Outlier Term")
		self.assertEqual(c.DOCTYPE_STATE, "Jarvis Payment Calendar Index State")
		self.assertEqual(c.DOCTYPE_BOOK_MONTH, "Jarvis Payment Calendar Book Month")
