"""Payment Calendar DuckDB constants (R1c §1.4)."""

from datetime import timedelta

DUCK_FORMAT_BASE = "pcal-duck-2"
DIR_NAME = "jarvis_pcal"
TMP_DIR = "tmp"
DISABLE_KEY = "pcal_duckdb_disabled"
NAME_RE = r"^[0-9a-f]{32}\.duckdb$"
TMP_RE = r"^[0-9]{1,10}-[0-9a-f]{16}$"
SIDECARS = (".wal", ".tmp")

MIN_FRAPPE = {"15": (15, 115, 0), "16": (16, 27, 0)}
GATE_CACHE_S = 60
UNREADABLE_CACHE_S = 60
HOST_SPLIT_TTL_S = 86_400
ENQUEUE_MEMO_S = 600

MIN_FREE_BYTES = 5 * 2**30
WEB_MAX_TEMP = "256MiB"
JOB_MAX_TEMP = "1GiB"
SPILL_RESERVE_BYTES = 4 * 2**28 + 2 * 2**30
WEB = {"memory_limit": "256MB", "threads": 2}
JOB = {"memory_limit": "384MB", "threads": 2}

REPLACE_MAX = 5_000
C_SCAN_ROWS_MAX = 20_000
CORRECTION_ROWS_MAX = 20_000
BATCH_VOUCHERS = 5_000
TURN_CHANGED_MAX = 50_000
READERS_PER_HOST = 4
READER_LEASE_TTL_S = 30
WEB_HOLD_S = 3
MIN_DUCK_BUDGET = 1_000
UNCOUNTED_READS_MAX = 50

BUILD_SLICE_S = 240
TURN_SLICE_S = 120
HEARTBEAT_EVERY_S = 60
BUILD_STALE = timedelta(minutes=20)
BUILD_PENDING_TTL_S = 6 * 3600
# A writer retry can be visible in the cache before it reaches RQ.
BUILD_DISPATCH_GRACE_S = 30
PARITY_TRIES_MAX = 3
WRITER_RETRY_FOR_S = 1800
SITE_BUILDS = 1
BUILD_FAIL_BACKOFF = timedelta(hours=24)
BUILD_RECOVERIES_MAX = 2
AUTO_REBUILDS_PER_DAY = 3
TURN_OWNER_TTL_S = 2 * TURN_SLICE_S
ACTIVE_FOR = timedelta(days=7)

JANITOR_MIN_AGE = timedelta(hours=1)
PARITY_DUE_AFTER = timedelta(days=6)
PARITY_CATCHUP_AFTER = timedelta(days=8)
PARITY_RANDOM_DUE_MONTHS = 2
PARITY_ROTATING_MONTHS = 12

FLIP_STALL_TURNS = 2
# Allow the longest v16 tick gap (8 minutes) per miss, plus 4 minutes for queue delay.
FLIP_MISS_TTL_S = 8 * 60 * FLIP_STALL_TURNS + 4 * 60
FLIP_BACKOFF_S = (1, 2, 4)
REPOST_WINDOW = timedelta(hours=2)
COMPACT_FACTOR = 2

NETWORK_FS_PREFIXES = ("nfs", "cifs", "smb", "fuse", "9p", "virtiofs", "ceph", "glusterfs")
REPOST_JOB_PREFIX = "repost_accounting_ledger::"

AUTO_REASONS = (
	"initial",
	"restore",
	"identity",
	"parity",
	"compact",
	"turn_size",
	"inactive_unreadable",
	"identity_changed",
)
MANUAL_REASON = "manual"
