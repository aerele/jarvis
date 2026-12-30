"""Numbers and names of the open-item index (design 4.2, 7, S-7, G-4a). No logic except `present`."""

from datetime import date, timedelta
from decimal import Decimal

import frappe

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
DOCTYPE_CANDIDATE = "Jarvis Payment Calendar Open Candidate"
DOCTYPE_BUILD_SUMMARY = "Jarvis Payment Calendar Build Summary"

STATE_TABLE = f"tab{DOCTYPE_STATE}"
ITEM_TABLE = f"tab{DOCTYPE_OPEN_ITEM}"
DAY_TABLE = f"tab{DOCTYPE_OPEN_DAY}"
OUTLIER_TABLE = f"tab{DOCTYPE_OUTLIER}"
CANDIDATE_TABLE = f"tab{DOCTYPE_CANDIDATE}"
# The tables whose rows belong to one build. The Build Summary is NOT one of them: it is evidence that outlives its
# build (Design 3), so the janitor never walks it. Only the retention sweep (`SUMMARY_KEEP_DAYS`) and the purge of a
# deleted company remove its rows, and the purge blanks the `sample` of the rows it keeps.
INDEX_TABLES = (ITEM_TABLE, DAY_TABLE, OUTLIER_TABLE, CANDIDATE_TABLE)
INDEX_DOCTYPES = (
	DOCTYPE_OPEN_ITEM,
	DOCTYPE_OPEN_DAY,
	DOCTYPE_OUTLIER,
	DOCTYPE_CANDIDATE,
)  # the same tables, for `frappe.qb`


def present(names) -> tuple:
	"""The entries of `INDEX_TABLES` or `INDEX_DOCTYPES` whose table exists on this site.

	Code from before a `migrate` runs on a site that has no table of a new DocType: every cleanup walks
	`present(...)`, so it never queries a table that is not there (1146).
	"""
	return tuple(name for name in names if frappe.db.table_exists(name.removeprefix("tab")))


# Fix B: the open-voucher selector (Design 5, 6, 8-11). The number that scopes the evidence rows moves with every rule.
# Bump it for ANY change of a selector rule, of the set-based phase 1b (c2 and the old path it falls back to) or of the
# outlier build (`rebuild_reads.outlier_terms_range`, `_outlier_row`, `window.py`): a bump clears every hold (the rows of
# the old version are not read), and the canary of mode `on` compares open invoices alone, so the closed ones are proved
# only by the tests of the code that wrote them.
SELECTOR_VERSION = 1
SELECT_COMPANY_READ_MAX = 100_000  # rows of one company that the company path reads in one unit
SELECT_COMPANY_STATEMENT_S = (
	60  # `max_statement_time` of each company-path read: a read that runs longer is a select error
)
SELECT_ENTRIES_STATEMENT_S = (
	20  # `max_statement_time` of the company-row count of the walk budget (under the writer lock)
)
NULL_WALK_MAX_ROWS = 100_000  # null-against entries of the whole site, above which the walk is `unsupported`
SELECT_PAGE_ROWS = 20_000  # first walk page; time-sized between the min and the max
SELECT_PAGE_MIN = 2_000
SELECT_PAGE_MAX = 50_000
SELECT_SCAN_ROWS = 200_000  # first scan bound per unit (rows examined on the against index)
SELECT_SCAN_MIN = 20_000
SELECT_SCAN_MAX = 1_000_000
SELECT_UNIT_TARGET_MS = 4_000  # a unit holds the writer lock: short units let the deltas run between them
SELECT_DEAD_RESUMES_MAX = 1
C2_DEAD_RESUMES_MAX = 1
OPEN_DEAD_RESUMES_MAX = (
	2  # a unit of the open pass is short and its work is kept: it may die twice before the full pass
)
OUTLIER_PAGE_START = 2_000
OUTLIER_PAGE_INVOICES = 20_000
MISS_KEYS_MAX = 200_000
DEFERRED_MARK_MAX_S = (
	30  # the flip may spend this long on settling `miss` rows of deferred parties; the rest stay `miss`
)
DEFERRED_PARTIES_MAX = 1_000
SELECT_BUDGET_SHARE = Decimal(
	"0.10"
)  # of the last full phase 2, a select that takes up to this is a good trade
# The Build Summary row that the first full reconcile after an `on` flip writes (the re-proof) has this
# `mode_effective`: `miss` holds the company, and it is never a build, so no rule that reads builds takes it for one.
RECONCILE_MODE = "reconcile"
SUMMARY_KEEP_DAYS = 400


# The budget of the selector and the first-unit prior. The numbers are set by reasoning and by the rig runs; the Build
# Summary counters `select_ms` and `rows_examined` are what tunes them.
SELECT_FIRST_UNIT_MS = 45_000  # predicted time of the first select unit, until one has been timed
C2_UNIT_TARGET_MS = (
	4_000  # target time of a set-based phase 1b (c2) unit; the same reason as `SELECT_UNIT_TARGET_MS`
)
OPEN_UNIT_TARGET_MS = (
	3_000  # target time of an open-pass unit: its page of candidates is sized by the last unit's time
)
OPEN_PAGE_START = 50  # candidates of the first open-pass unit, before one has been timed
OPEN_PAGE_MIN = 10  # the smallest page of an open-pass unit
# Why the open pass did not run (`select.open_fallback`, the Build Summary `open_fallback`); an empty word: it ran.
OPEN_FALLBACK_ERROR = (
	"error"  # a select error ended the selector (a dead unit, the budget, a lost candidate, ...)
)
OPEN_FALLBACK_VERSION = "version"  # `SELECTOR_VERSION` moved during the build
OPEN_FALLBACK_CONFIG = "config"  # the key lowered the mode during the build
SELECT_BUDGET_FACTOR = 50  # examined index entries allowed per company row...
SELECT_BUDGET_MIN = (
	1_000_000  # ...plus this many: the walk reads the whole site's against index, whoever's company
)
SELECT_BUDGET_MS = 1_200_000  # the select units of one build may spend at least this long (20 min) in all...
# ...and `SELECT_BUDGET_SHARE` of the company's last phase 2 when that is more
SELECT_BUDGET_LOOKBACK_ROWS = (
	20  # Build Summary rows (newest first) read to find the last one with a phase 2 time
)
