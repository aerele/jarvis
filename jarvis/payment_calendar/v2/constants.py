"""Payment Calendar v2 constants (R1b §1.4)."""

from datetime import timedelta

from jarvis.payment_calendar.open_index.constants import (
	BACKLOG_AFTER,
	BENCH_BUILD_SLOTS,
	BENCH_SLOT_TTL_S,
	REBUILD_SLICE_S,
	RESUME_RETRY_AFTER,
)

SCHEMA = 2
BOOK_FORMAT = "pcal-book-1"
API_ENABLED = True
TRIGGERS_ENABLED = True
STOP_KEY = "pcal_v2_jobs_disabled"
MAINTENANCE_KEY = "maintenance_mode"
OPEN_SELECTOR_KEY = "pcal_v2_open_selector"
OPEN_SELECTOR_MODES = ("off", "shadow", "on")
# an absent key is open-only; `off` and `shadow` are the kill switch and the debug mode
OPEN_SELECTOR_DEFAULT = "on"
CHAIN_STOPPED_PREFIX = "jarvis:pcal_chain_stopped:"
SCHEMA_METHODS = frozenset({"get_context", "get_overview", "get_calendar", "get_list"})

PAGE_SIZE = 25
PAGE_SIZE_MAX = 100
COMPANY_PAGE = 20
COMPANY_PAGE_MAX = 50
TXT_MAX = 140

EXPORT_ID_RE = r"^pcx-[0-9a-f]{16}$"
EXPORT_FILE_RE = r"^[a-z0-9-]{1,80}-[0-9a-f]{32}\.csv$"
LARGE_EXPORT_ROWS = 10_000
EXPORT_RL_COUNT = 10
EXPORT_RL_WINDOW_S = 600
EXPORT_CHUNK = 5_000
RETENTION_DEFAULT_H = 48
EXPORT_TIMEOUT_S = 1_500
EXPORT_HEARTBEAT_S = 30
EXPORT_STALE_S = 180
EXPORTS_PER_USER = 1
EXPORTS_PER_SITE = 2
EXPORT_SLOT_TTL_S = EXPORT_STALE_S
EXPORT_WAIT_MAX_S = EXPORT_TIMEOUT_S
EXPORT_SLOT_QUEUE_TTL_S = EXPORT_WAIT_MAX_S
EXPORT_USER_TTL_S = EXPORT_TIMEOUT_S + EXPORT_WAIT_MAX_S + EXPORT_STALE_S
EXPORT_FOLDER = "Jarvis Payment Calendar Exports"
EXPORT_STAGE_DIR = "jarvis_pcal_export"
STAGE_MIN_AGE = timedelta(hours=2)

DELTA_REQ_TTL_S = 60
BOOK_KEY_TTL_S = 1_800
COMPANY_BUDGET_BYTES = 64 * 2**20
KEY_LIST_MAX_BYTES = 16 * 2**20

JOB_QUEUE = "default"
JOB_TIMEOUT_S = 150
STATEMENT_MAX_S = 120
COMPUTE_BACKOFF_S = (60, 120, 240, 480, 900)
COMPUTE_FAIL_COUNT_TTL_S = 86_400

SYNC_STATEMENT_S = 5
FIRST_FILL_KEY_TTL_S = 300
OVER_BUDGET_TTL_S = 1_800
LEASE_TTL_S = 150
RESTRICTED_FORMAT = 3
RESTRICTED_TTL_S = 300
RESTRICTED_JOBS_PER_SITE = 4
RESTRICTED_SLOT_TTL_S = 2 * JOB_TIMEOUT_S
RESTRICTED_READ_MAX_ROWS = 50_000
READ_JOB_BACKOFF_S = (30, 60, 120, 240, 480, 900)
SYNC_ROWS_MAX = 200_000

NO_PROGRESS = timedelta(minutes=5)
REFRESH_OVERDUE = timedelta(minutes=15)
REFRESH_SINCE_TTL_S = 4 * int(REFRESH_OVERDUE.total_seconds())
CANDIDATE_TYPES_TTL_S = 300
UPDATING_READ_CAP = 20_000
UPDATING_KEY_TTL_S = 900
UPDATING_TAIL_SLACK = timedelta(minutes=10)
UPDATING_STORE_MAX_BYTES = 4 * 2**20
DUCK_MISS_CODES = (
	"lease_full",
	"lock_error",
	"stale",
	"replace_cap",
	"hold_timeout",
	"unreadable",
	"disabled",
	"not_built",
	"site_not_ok",
)

DIRECT_LIST_MAX = 1_000
KEY_RECORD_BYTES = 192
WARM_SLICE_S = 120
LAST_OPENED_EVERY_S = 300
RECOVER_MEMO_S = 300
RETRY_AFTER_MS = {"running": 2_000, "queued": 5_000}
DELTA_ACTIVE = timedelta(minutes=30)
RETENTION = timedelta(days=45)
REBUILD_EVERY = timedelta(days=28)
REBUILD_JITTER = timedelta(days=7)
RECONCILES_PER_TICK = 4
PERIODIC_STARTS_PER_TICK = 1
RETENTION_DROPS_PER_RUN = 20
TICK_BUDGET_S = 60
SCHEDULER_DOWN = {
	"delta": timedelta(minutes=30),
	"reconcile": timedelta(hours=12),
	"rebuild": timedelta(days=36),
}
DUE_CHUNK_DAYS = 16
