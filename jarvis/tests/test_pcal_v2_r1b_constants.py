# PLAN-QUESTION: §1.1 leaves some key parameters open. Should list_key take a binding digest and an
# encoded source stamp? Use both with the sort, token and build so distinct lists cannot share a key.
"""R1b-AC00: constants, error envelopes, Redis key layout and site secrets."""

import ast
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import frappe

from jarvis.exceptions import PermissionDeniedError
from jarvis.payment_calendar.duck.constants import READERS_PER_HOST
from jarvis.payment_calendar.open_index import keys as index_keys
from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.v2 import constants, errors, keys, secret

ERROR_CASES = (
	(errors.LedgerScoped, "ledger_scope", "forbidden", False),
	(errors.InvalidRequest, "invalid_request", "invalid", False),
	(frappe.ValidationError, "invalid_request", "invalid", False),
	(frappe.PermissionError, "forbidden", "forbidden", False),
	(frappe.DoesNotExistError, "forbidden", "forbidden", False),
	(PermissionDeniedError, "forbidden", "forbidden", False),
	(errors.SideForbidden, "side_forbidden", "forbidden", False),
	(errors.HiddenByMask, "hidden_by_mask", "forbidden", False),
	(errors.PartySortMasked, "party_sort_masked", "invalid", False),
	(errors.ExportNotPermitted, "export_not_permitted", "forbidden", False),
	(errors.PcalExportRateLimited, "rate_limited", "unavailable", True),
	(errors.TemporarilyUnavailable, "temporarily_unavailable", "unavailable", True),
	(frappe.QueryDeadlockError, "temporarily_unavailable", "unavailable", True),
	(frappe.QueryTimeoutError, "temporarily_unavailable", "unavailable", True),
	(errors.CursorStale, "cursor_stale", "invalid", True),
	(errors.NotFoundOrExpired, "not_found_or_expired", "expired", False),
	(errors.PageUpdated, "page_updated", "reload", False),
	(RuntimeError, "internal_error", "failed", True),
)

COMPANY = "_JPC2_key:*"
USER = "scaffold@example.test"
EXPORT_ID = "pcx-0123456789abcdef"
HOST = "reader.example.test"
YM = "2026-03"

COMPANY_KEYS = (
	(keys.book_key, ("token", "settings", YM, "due", 2)),
	(keys.pointer_key, ("token", "settings", YM, "due")),
	(keys.first_fill_book_key, (2, YM, "due")),
	(keys.over_budget_key, ("posting", YM, "grand", 2)),
	(keys.list_key, ("token", 2, "stamp", "binding", "date")),
	(keys.key_list_lease_key, ("binding", "date")),
	(keys.restricted_key, (USER, "fingerprint", "get_list", "args", "2026-03-01")),
	(keys.compute_lease_key, ("posting", YM, "grand")),
	(keys.compute_fail_key, ("posting", YM, "grand")),
	(keys.compute_fail_count_key, ("posting", YM, "grand")),
	(keys.updating_key, (2,)),
	(keys.delta_req_key, ()),
	(keys.last_opened_key, ()),
)

SITE_KEYS = {
	keys.restricted_index_key: (USER,),
	keys.restricted_slot_keys: (),
	keys.warm_lease_key: (),
	keys.export_status_key: (EXPORT_ID,),
	keys.export_rl_key: (USER,),
	keys.export_user_key: (USER,),
	keys.export_site_slot_keys: (),
	keys.export_wait_key: (),
}


class ScaffoldCase(TestCase):
	def test_values_match_design(self):
		expected = {
			"SCHEMA": 2,
			"BOOK_FORMAT": "pcal-book-1",
			"BACKLOG_AFTER": timedelta(hours=1),
			"RESUME_RETRY_AFTER": timedelta(hours=6),
			"SCHEMA_METHODS": frozenset({"get_context", "get_overview", "get_calendar", "get_list"}),
			"PAGE_SIZE": 25,
			"PAGE_SIZE_MAX": 100,
			"COMPANY_PAGE": 20,
			"COMPANY_PAGE_MAX": 50,
			"TXT_MAX": 140,
			"EXPORT_ID_RE": r"^pcx-[0-9a-f]{16}$",
			"EXPORT_FILE_RE": r"^[a-z0-9-]{1,80}-[0-9a-f]{32}\.csv$",
			"LARGE_EXPORT_ROWS": 10_000,
			"EXPORT_RL_COUNT": 10,
			"EXPORT_RL_WINDOW_S": 600,
			"EXPORT_CHUNK": 5_000,
			"RETENTION_DEFAULT_H": 48,
			"EXPORT_TIMEOUT_S": 1_500,
			"EXPORT_HEARTBEAT_S": 30,
			"EXPORT_STALE_S": 180,
			"EXPORTS_PER_USER": 1,
			"EXPORTS_PER_SITE": 2,
			"EXPORT_SLOT_TTL_S": 180,
			"EXPORT_WAIT_MAX_S": 1_500,
			"EXPORT_SLOT_QUEUE_TTL_S": 1_500,
			"EXPORT_USER_TTL_S": 3_180,
			"EXPORT_FOLDER": "Jarvis Payment Calendar Exports",
			"EXPORT_STAGE_DIR": "jarvis_pcal_export",
			"STAGE_MIN_AGE": timedelta(hours=2),
			"DELTA_REQ_TTL_S": 60,
			"BOOK_KEY_TTL_S": 1_800,
			"COMPANY_BUDGET_BYTES": 64 * 2**20,
			"KEY_LIST_MAX_BYTES": 16 * 2**20,
			"JOB_QUEUE": "default",
			"JOB_TIMEOUT_S": 150,
			"STATEMENT_MAX_S": 120,
			"COMPUTE_BACKOFF_S": (60, 120, 240, 480, 900),
			"COMPUTE_FAIL_COUNT_TTL_S": 86_400,
			"SYNC_STATEMENT_S": 5,
			"FIRST_FILL_KEY_TTL_S": 300,
			"OVER_BUDGET_TTL_S": 1_800,
			"LEASE_TTL_S": 150,
			"RESTRICTED_TTL_S": 300,
			"RESTRICTED_JOBS_PER_SITE": 4,
			"RESTRICTED_SLOT_TTL_S": 300,
			"SYNC_ROWS_MAX": 200_000,
			"NO_PROGRESS": timedelta(minutes=5),
			"REFRESH_OVERDUE": timedelta(minutes=15),
			"UPDATING_READ_CAP": 20_000,
			"UPDATING_KEY_TTL_S": 900,
			"UPDATING_TAIL_SLACK": timedelta(minutes=10),
			"UPDATING_STORE_MAX_BYTES": 4 * 2**20,
			"DUCK_MISS_CODES": (
				"lease_full",
				"lock_error",
				"stale",
				"replace_cap",
				"hold_timeout",
				"unreadable",
				"disabled",
				"not_built",
				"site_not_ok",
			),
			"DIRECT_LIST_MAX": 1_000,
			"KEY_RECORD_BYTES": 192,
			"WARM_SLICE_S": 120,
			"LAST_OPENED_EVERY_S": 300,
			"RETRY_AFTER_MS": {"running": 2_000, "queued": 5_000},
			"DELTA_ACTIVE": timedelta(minutes=30),
			"RETENTION": timedelta(days=45),
			"REBUILD_EVERY": timedelta(days=28),
			"REBUILD_JITTER": timedelta(days=7),
			"RECONCILES_PER_TICK": 4,
			"PERIODIC_STARTS_PER_TICK": 1,
			"RETENTION_DROPS_PER_RUN": 20,
			"TICK_BUDGET_S": 60,
			"SCHEDULER_DOWN": {
				"delta": timedelta(minutes=30),
				"reconcile": timedelta(hours=12),
				"rebuild": timedelta(days=36),
			},
			"DUE_CHUNK_DAYS": 16,
		}
		for name, value in expected.items():
			with self.subTest(name=name):
				actual = getattr(constants, name)
				self.assertIs(type(actual), type(value))
				self.assertEqual(actual, value)

	def test_api_and_triggers_enabled_after_switch(self):
		self.assertIs(constants.API_ENABLED, True)
		self.assertIs(constants.TRIGGERS_ENABLED, True)

	def test_envelope_table_matches_contract_s8(self):
		for exception, code, state, retryable in ERROR_CASES:
			with self.subTest(exception=exception.__name__):
				self.assertEqual(
					errors.envelope(exception("private detail")),
					{"ok": False, "state": state, "code": code, "retryable": retryable},
				)
		retryable_by_code = {code: retryable for _, code, _, retryable in ERROR_CASES}
		self.assertEqual(errors.RETRYABLE, {**retryable_by_code, "network_error": True})

	def test_no_exception_subclasses_frappe(self):
		for exception, *_ in ERROR_CASES:
			if exception.__module__ == errors.__name__:
				with self.subTest(exception=exception.__name__):
					self.assertTrue(issubclass(exception, Exception))
					self.assertFalse(any(base.__module__.startswith("frappe") for base in exception.__mro__))

	def test_company_prefix_is_bn17_prefix(self):
		self.assertIs(keys.company_prefix, index_keys.company_prefix)
		self.assertEqual(keys.user_hash(USER), sha256(USER.encode()).hexdigest()[:32])

	def test_secret_without_encryption_key_never_writes_site_config(self):
		with (
			patch.object(frappe.local, "conf", frappe._dict(db_password="fallback")),
			patch("frappe.installer.update_site_config") as update,
			patch("frappe.utils.password.get_encryption_key") as get_key,
		):
			expected = sha256(b"pcal2-cursorfallback").digest()
			self.assertEqual(secret.derive("pcal2-cursor"), expected)
			self.assertEqual(secret.candidates("pcal2-cursor"), [expected])
			update.assert_not_called()
			get_key.assert_not_called()

	def test_secret_absent_is_temporarily_unavailable_and_alert(self):
		for derive in (secret.derive, secret.candidates):
			with (
				self.subTest(derive=derive.__name__),
				patch.object(frappe.local, "conf", frappe._dict()),
				patch.object(metrics, "queue_alert") as alert,
			):
				with self.assertRaises(errors.TemporarilyUnavailable):
					derive("pcal2-cursor")
				alert.assert_called_once()
				self.assertEqual(alert.call_args.args[:2], ("config_missing", ""))

	def test_secret_candidates_current_first(self):
		conf = frappe._dict(encryption_key="current", db_password="fallback")
		current = sha256(b"pcal2-exportcurrent").digest()
		fallback = sha256(b"pcal2-exportfallback").digest()
		with patch.object(frappe.local, "conf", conf):
			self.assertEqual(secret.derive("pcal2-export"), current)
			self.assertEqual(secret.candidates("pcal2-export"), [current, fallback])
			self.assertNotEqual(secret.derive("pcal2-cursor"), current)
			del conf["db_password"]
			self.assertEqual(secret.candidates("pcal2-export"), [current])

	def test_every_queued_alert_kind_is_registered(self):
		for path in Path(constants.__file__).parent.rglob("*.py"):
			for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
				if not isinstance(node, ast.Call):
					continue
				name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
				if name != "queue_alert":
					continue
				kind = (
					node.args[0]
					if node.args
					else next((kw.value for kw in node.keywords if kw.arg == "kind"), None)
				)
				if isinstance(kind, ast.Constant):
					self.assertIn(kind.value, metrics.ALERT_KINDS, f"{path.name}:{node.lineno}")

	def test_every_key_builder_is_company_prefixed_or_a_non_company_kind(self):
		builders = {
			builder
			for name, builder in vars(keys).items()
			if callable(builder) and not name.startswith("_") and name.endswith(("_key", "_keys"))
		}
		host_builders = {
			"duck_reader_lease": keys.duck_reader_lease_keys,
			"duck_host_split": keys.duck_host_split_key,
		}
		non_company_builders = SITE_KEYS.keys() | set(host_builders.values())
		self.assertEqual(builders, {builder for builder, _ in COMPANY_KEYS} | non_company_builders)
		self.assertIsInstance(keys.NON_COMPANY_KEYS, tuple)
		self.assertEqual({builder for _, builder in keys.NON_COMPANY_KEYS}, non_company_builders)
		self.assertEqual(len(keys.NON_COMPANY_KEYS), len(non_company_builders))
		self.assertEqual(len({kind for kind, _ in keys.NON_COMPANY_KEYS}), len(non_company_builders))
		prefix = keys.company_prefix(COMPANY) + ":"
		results = set()
		for builder, args in COMPANY_KEYS:
			with self.subTest(builder=builder.__name__):
				with patch.object(index_keys, "key", wraps=index_keys.key) as index_key:
					result = builder(COMPANY, *args)
					index_key.assert_called_once()
					self.assertEqual(index_key.call_args.args[0], COMPANY)
				self.assertTrue(result.startswith(prefix))
				self.assertNotIn(USER, result)
				self.assertNotIn(result, results)
				results.add(result)
		self.assertEqual(
			keys.book_key(COMPANY, "token", "settings", YM, "due", 2),
			prefix + "book:token:settings:pcal-book-1:2026-03:due:2",
		)
		site_prefix = frappe.cache.make_key("").decode()
		for builder, args in SITE_KEYS.items():
			with self.subTest(builder=builder.__name__):
				built = builder(*args)
				for result in (built,) if isinstance(built, str) else built:
					self.assertTrue(result.startswith(site_prefix))
					self.assertFalse(result.startswith(prefix))
					self.assertNotIn(USER, result)
					self.assertNotIn(result, results)
					results.add(result)
		registered = dict(keys.NON_COMPANY_KEYS)
		for kind, builder in host_builders.items():
			self.assertIs(registered[kind], builder)
		leases = keys.duck_reader_lease_keys(HOST)
		self.assertEqual(leases, [f"jpcal2:duck_reader:{HOST}:{index}" for index in range(READERS_PER_HOST)])
		split = keys.duck_host_split_key(HOST).decode()
		self.assertEqual(split, f"{site_prefix}jpcal2:duck_host_split:{HOST}")
		for result in (*leases, split):
			self.assertFalse(result.startswith(prefix))
			self.assertNotIn(USER, result)
			self.assertNotIn(result, results)
			results.add(result)
		self.assertEqual(len(keys.restricted_slot_keys()), constants.RESTRICTED_JOBS_PER_SITE)
		self.assertEqual(len(keys.export_site_slot_keys()), constants.EXPORTS_PER_SITE)

	def test_no_datetime_in_key_parts(self):
		builders = [(builder, (COMPANY, *args)) for builder, args in COMPANY_KEYS]
		builders.extend(SITE_KEYS.items())
		for builder, args in builders:
			for index in range(len(args)):
				with self.subTest(builder=builder.__name__, index=index):
					bad_args = (*args[:index], datetime(2026, 3, 1), *args[index + 1 :])
					with self.assertRaises((ValueError, TypeError)):
						builder(*bad_args)
			if args and args[0] == COMPANY and len(args) > 1:
				with self.subTest(builder=builder.__name__, part="separator and glob"):
					with self.assertRaises(ValueError) as raised:
						builder(*args[:-1], "private:name*")
					self.assertNotIn("private:name", str(raised.exception))
