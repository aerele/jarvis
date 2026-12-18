"""Numbers and names of the open-item index (design 4.2, 7, S-7, G-4a). No logic."""

from datetime import date, timedelta
from decimal import Decimal

INDEX_FORMAT = "pcal-index-2"
OVERLAP = timedelta(hours=4)
SIDES = ("Receivable", "Payable")
INVOICE_DOCTYPE = {"Receivable": "Sales Invoice", "Payable": "Purchase Invoice"}
KINDS = ("term", "due", "adjustment", "breach")
ADJUSTMENT_KINDS = (
	"advance",
	"unallocated_payment",
	"return",
	"surplus",
	"exchange_adjustment",
	"journal_entry",
	"other",
)
DATE_BASES = ("due", "posting")
UNDATED = date(9999, 12, 31)

VOUCHERS_PER_TXN = 500
INSERT_CHUNK = 1000
DELETE_CHUNK = 1000
PS_PARENT_CHUNK = 1000

DELTA_SLICE_S = 120
REBUILD_SLICE_S = 240
REBUILD_VOUCHERS = 50_000
REBUILD_SHARE = Decimal("0.20")
REBUILD_SHARE_MIN_ROWS = 50_000
LARGE_REBUILD_ROWS = 50_000

BACKLOG_AFTER = timedelta(hours=1)
RESUME_RETRY_AFTER = timedelta(hours=6)
BENCH_BUILD_SLOTS = 2
BENCH_SLOT_TTL_S = 3 * REBUILD_SLICE_S

RECONCILE_INTERVAL = timedelta(hours=6)
FULL_RECONCILE_INTERVAL = timedelta(hours=24)
RECONCILE_CHUNK_S = 2
RECONCILE_PAUSE_S = 0.5

WINDOW_MAX_DAYS = 120
LOCK_TIMEOUT_S = 5
DEADLOCK_RETRIES = 3
SEEN_SET_MAX_BYTES = 1_000_000

# G-4a: 5 min + drift (v15 1 min, v16 4 min) + the 2 min delta slice.
STALE_AFTER = {"15": timedelta(minutes=8), "16": timedelta(minutes=11)}
REDIS_PREFIX = "jarvis:pcal2:"

DOCTYPE_OPEN_ITEM = "Jarvis Payment Calendar Open Item"
DOCTYPE_OPEN_DAY = "Jarvis Payment Calendar Open Day"
DOCTYPE_OUTLIER = "Jarvis Payment Calendar Outlier Term"
DOCTYPE_STATE = "Jarvis Payment Calendar Index State"
DOCTYPE_BOOK_MONTH = "Jarvis Payment Calendar Book Month"

STATE_TABLE = f"tab{DOCTYPE_STATE}"
ITEM_TABLE = f"tab{DOCTYPE_OPEN_ITEM}"
DAY_TABLE = f"tab{DOCTYPE_OPEN_DAY}"
OUTLIER_TABLE = f"tab{DOCTYPE_OUTLIER}"
INDEX_TABLES = (ITEM_TABLE, DAY_TABLE, OUTLIER_TABLE)
INDEX_DOCTYPES = (DOCTYPE_OPEN_ITEM, DOCTYPE_OPEN_DAY, DOCTYPE_OUTLIER)  # the same tables, for `frappe.qb`
