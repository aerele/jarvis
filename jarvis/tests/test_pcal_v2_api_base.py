# PLAN-QUESTION: B2 registers three endpoints. Use guarded probes for the other six until their tasks add them.
# PLAN-QUESTION: Read rev-4 {company, basis} and pre-currency {company, basis, amountBasis} with defaults.
# PLAN-QUESTION: A real lock wait gives QueryTimeoutError. Inject QueryDeadlockError separately.
"""R1b-AC11 checks for the Payment Calendar v2 bootstrap API."""

import json
from contextlib import closing, contextmanager
from datetime import date
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import frappe
from frappe.tests import test_api as frappe_test_api
from pymysql.err import OperationalError, ProgrammingError
from redis import exceptions as redis_errors

from jarvis.exceptions import PermissionDeniedError
from jarvis.payment_calendar import api_v2, preferences, read_log
from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.v2 import args, constants, cursor, due_book, errors, prefs
from jarvis.tests._frappe_local import patch_local
from jarvis.tests.payment_calendar_fixtures import is_calendar_test_site
from jarvis.tests.pcal_v2_api_case import V2ApiCase

METHODS = {
	"list_companies": {},
	"get_context": {"company": "_JPC2_company"},
	"get_preferences": {},
	"set_preferences": {
		"company": "_JPC2_company",
		"view": "posting",
		"amount_basis": "net",
		"currency": "party",
	},
	"get_overview": {"company": "_JPC2_company"},
	"get_calendar": {"company": "_JPC2_company", "view": "due", "ym": "2026-12"},
	"get_list": {"company": "_JPC2_company", "kind": "adjustments", "side": "payable"},
	"export_list": {"company": "_JPC2_company", "kind": "adjustments", "side": "payable"},
	"get_export_status": {"export_id": "pcx-0123456789abcdef"},
}

RETRYABLE = {
	"rate_limited": True,
	"side_forbidden": False,
	"hidden_by_mask": False,
	"party_sort_masked": False,
	"export_not_permitted": False,
	"cursor_stale": True,
	"not_found_or_expired": False,
	"page_updated": False,
	"temporarily_unavailable": True,
	"invalid_request": False,
	"forbidden": False,
	"ledger_scope": False,
	"internal_error": True,
	"network_error": True,
}


def _probe(name, body=None):
	def endpoint(company=None, side=None, view=None, **kwargs):
		return body() if body else {}

	endpoint.__name__ = name
	return api_v2._safe(endpoint)


@contextmanager
def _test_flags(value):
	with (
		patch.dict(frappe.flags, {"in_test": value}),
		patch.object(frappe, "in_test", value, create=True),
	):
		yield


class TestApiBase(V2ApiCase, TestCase):
	def setUp(self):
		super().setUp()
		self.enterContext(patch.object(api_v2, "refresh_actor_access", return_value=frappe.session.user))
		self.db = self.enterContext(patch.object(frappe.local, "db", Mock()))
		self.db.OperationalError = OperationalError
		self.db.ProgrammingError = ProgrammingError
		self.db.is_table_missing.side_effect = lambda exc: exc.args[:1] == (1146,)
		self.db.is_statement_timeout.side_effect = lambda exc: exc.args[:1] == (1969,)
		self.enterContext(patch_local("response", frappe._dict()))
		self.enterContext(patch.object(read_log, "error_log_once"))

	def _check_closed(self):
		for name, values in METHODS.items():
			with self.subTest(method=name):
				method = getattr(api_v2, name, None) or _probe(name, self.fail)
				self.assertEqual(
					method(**values),
					{"ok": False, "state": "forbidden", "code": "forbidden", "retryable": False},
				)
		api_v2.refresh_actor_access.assert_not_called()
		self.assertEqual(self.db.mock_calls, [])

	def test_api_gate_forbidden_each_method_in_production(self):
		with patch.object(constants, "API_ENABLED", False), _test_flags(False):
			self._check_closed()

	def test_developer_mode_does_not_open_gate(self):
		with (
			patch.object(constants, "API_ENABLED", False),
			patch.dict(frappe.conf, {"developer_mode": 1}),
			_test_flags(False),
		):
			self._check_closed()

	def test_gate_ignores_stray_flags_in_test(self):
		with patch.object(constants, "API_ENABLED", False), _test_flags(True):
			self._check_closed()

	def test_api_gate_open_only_by_api_enabled_patch(self):
		self.db.get_value.return_value = None
		with _test_flags(False):
			self.assertEqual(api_v2.get_preferences(), {"ok": True, "data": None})
		api_v2.refresh_actor_access.assert_called_once()

	def test_retryable_per_code(self):
		self.assertEqual(errors.RETRYABLE, RETRYABLE)

	def test_error_never_csv(self):
		frappe.response.update(type="csv", result=b"private", doctype="test", filecontent=b"private")
		frappe.local.pcal_v2_csv = "test"
		frappe.local.message_log = ["private"]
		result = _probe("export_list", Mock(side_effect=errors.InvalidRequest))()
		self.assertEqual(result["code"], "invalid_request")
		self.assertEqual(frappe.response, {})
		self.assertIsNone(frappe.local.pcal_v2_csv)
		self.assertEqual(frappe.local.message_log, [])

	def test_one_metrics_line_per_call_no_names(self):
		def read():
			frappe.local.pcal_v2_metrics.update(
				source="mixed",
				month_sources=("2026-12:due:cache.live",),
				rows=2,
			)
			return {}

		with patch.object(frappe, "logger") as logger:
			with patch.dict(frappe.conf, {"encryption_key": "test-key"}):
				_probe("get_calendar", read)(company="_JPC2_company", side="payable", view="due")
			logger.return_value.info.assert_called_once()
			line = logger.return_value.info.call_args.args[0]
		self.assertIn("pcal2_metrics op=api_v2.get_calendar", line)
		self.assertIn("source=mixed", line)
		self.assertIn("month_sources=2026-12:due:cache.live", line)
		self.assertNotIn("_JPC2_company", line)
		self.assertIn("rows=2", line)

	def test_internal_error_title_prefix(self):
		body = Mock(side_effect=RuntimeError("_JPC2_private_company and party"))
		self.assertEqual(_probe("get_preferences", body)()["code"], "internal_error")
		read_log.error_log_once.assert_called_once()
		title, message, *_ = read_log.error_log_once.call_args.args
		self.assertEqual(title, "jarvis.payment_calendar.get_preferences")
		self.assertNotIn("private", message)
		self.assertNotIn("party", message)

	def test_internal_error_logs_frames_and_class_without_data(self):
		def fail():
			company = "private company"
			raise KeyError(company)

		def fail_elsewhere():
			raise KeyError("private party")

		with patch.object(frappe, "logger") as logger:
			for body in (fail, fail_elsewhere, fail):
				self.assertEqual(_probe("get_calendar", body)()["code"], "internal_error")
		logs = read_log.error_log_once.call_args_list
		self.assertEqual(logs[0].args[0], "jarvis.payment_calendar.get_calendar")
		self.assertRegex(logs[0].args[1], r"test_pcal_v2_api_base:\d+:fail\b")
		self.assertIn("KeyError", logs[0].args[1])
		self.assertNotEqual(logs[0].args[2], logs[1].args[2])
		self.assertEqual(logs[0].args[2], logs[2].args[2])
		for log, metric in zip(logs, logger.return_value.info.call_args_list, strict=True):
			self.assertNotIn("private", log.args[1])
			self.assertIn("reason=internal_error", metric.args[0])
			self.assertIn("class=KeyError", metric.args[0])

	def test_due_window_overflow_is_invalid_request(self):
		for start, end, lag in (
			(date.min, date(1, 2, 1), 1),
			(date(9999, 12, 1), date.max, -1),
		):
			with self.subTest(lag=lag):
				reader = due_book._DueRead("Fixture", "Payable", start, end)
				result = _probe(
					"get_calendar", lambda: reader.set_window(due_book.Window(lag, lag, 1), None)
				)()
				self.assertEqual(result["code"], "invalid_request")
		read_log.error_log_once.assert_not_called()

	def test_like_wildcards_escaped_for_v16(self):
		with (
			patch.object(api_v2, "_FRAPPE_ESCAPES_LIKE", False),
			patch.object(frappe, "get_list", return_value=[]) as get_list,
		):
			self.assertTrue(api_v2.list_companies(txt=r"A\%_")["ok"])
		get_list.assert_called_once_with(
			"Company",
			fields=["name", "default_currency as currency"],
			filters=[["name", "like", r"%A\\\%\_%"]],
			order_by="name asc",
			limit_page_length=21,
		)

	def test_company_keyset_no_500_refusal(self):
		rows = [{"name": f"Company {idx:03}", "currency": "INR"} for idx in range(503)]

		def get_list(doctype, *, filters, limit_page_length, **kwargs):
			after = next((value for _, op, value in filters if op == ">"), "")
			return [row for row in rows if row["name"] > after][:limit_page_length]

		current = None
		seen = []
		with patch.object(frappe, "get_list", side_effect=get_list) as query:
			for _ in range(11):
				page = api_v2.list_companies(cursor=current, page_size=50)["data"]
				seen.extend(page["rows"])
				current = page["next_cursor"]
		self.assertEqual(seen, rows)
		self.assertIsNone(current)
		self.assertEqual(query.call_count, 11)

	def test_company_cursor_bound_to_txt(self):
		row = {"name": "Company 001", "currency": "INR"}
		with patch.object(frappe, "get_list", return_value=[row, row]) as query:
			token = api_v2.list_companies(txt="Company", page_size=1)["data"]["next_cursor"]
			self.assertEqual(
				api_v2.list_companies(txt="Other", cursor=token, page_size=1)["code"], "cursor_stale"
			)
		query.assert_called_once()

	def test_schema_per_method_matches_fixtures(self):
		with patch.object(frappe, "get_list", return_value=[]):
			self.assertEqual(api_v2.list_companies(), {"ok": True, "data": {"rows": [], "next_cursor": None}})
		self.db.get_value.return_value = None
		self.assertEqual(api_v2.get_preferences(), {"ok": True, "data": None})
		values = METHODS["set_preferences"]
		stored = {"company": values["company"], "basis": "due", "amountBasis": "grand", "currency": "company"}
		self.db.get_value.return_value = json.dumps(stored)
		with patch.object(prefs.permissions, "require_company"):
			self.assertEqual(
				api_v2.get_preferences(),
				{
					"ok": True,
					"data": {**values, "view": "due", "amount_basis": "grand", "currency": "company"},
				},
			)
		with patch.object(prefs, "save", return_value=values):
			self.assertEqual(api_v2.set_preferences(**values), {"ok": True, "data": values})
		for name in constants.SCHEMA_METHODS:
			with self.subTest(method=name):
				self.assertEqual(_probe(name)(), {"ok": True, "data": {"schema": 2}})
				self.assertEqual(_probe(name, lambda: None)(), {"ok": True, "data": None})

	def test_prefs_unreadable_company_null(self):
		self.db.get_value.return_value = {"company": "_JPC2_old", "basis": "posting"}
		with patch.object(prefs.permissions, "require_company", side_effect=frappe.PermissionError):
			self.assertEqual(
				api_v2.get_preferences(),
				{
					"ok": True,
					"data": {
						"company": None,
						"view": "posting",
						"amount_basis": "grand",
						"currency": "company",
					},
				},
			)

	def test_set_prefs_requires_company_permission(self):
		with (
			patch.object(prefs.permissions, "require_company", side_effect=frappe.PermissionError) as require,
			patch("jarvis.chat.usage.get_or_create_user_settings") as settings,
		):
			self.assertEqual(api_v2.set_preferences(**METHODS["set_preferences"])["code"], "forbidden")
		require.assert_called_once_with("_JPC2_company")
		settings.assert_not_called()
		self.db.savepoint.assert_called_once()
		self.db.rollback.assert_called_once_with(save_point=self.db.savepoint.call_args.args[0])

	def test_v2_save_keeps_v1_accounts(self):
		values = METHODS["set_preferences"]
		legacy = {"company": values["company"]}
		accounts = [f"Account {number}" for number in range(50)]
		for stored, expected in (
			(json.dumps({**legacy, "accounts": accounts}), accounts),
			(json.dumps({**legacy, "accounts": accounts + ["Extra"]}), []),
			(json.dumps({**legacy, "accounts": ["Account", 1]}), []),
			(json.dumps({**legacy, "accounts": '["Account"]'}), []),
			(json.dumps(legacy), []),
			("{", []),
		):
			with (
				self.subTest(stored=stored),
				patch.object(prefs.permissions, "require_company"),
				patch("jarvis.chat.usage.get_or_create_user_settings") as settings,
				patch.object(frappe, "get_doc") as load,
			):
				doc = load.return_value
				doc.get.return_value = stored
				self.assertEqual(api_v2.set_preferences(**values), {"ok": True, "data": values})
				load.assert_called_once_with(preferences.DOCTYPE, settings.return_value.name, for_update=True)
				field, raw = doc.set.call_args.args
				self.assertEqual(field, preferences.FIELD)
				self.assertEqual(
					json.loads(raw),
					{
						**legacy,
						"basis": "posting",
						"amountBasis": "net",
						"currency": "party",
						"accounts": expected,
					},
				)
				doc.save.assert_called_once_with()

	def test_v1_reads_v2_shape_returns_company_and_accounts(self):
		company = METHODS["set_preferences"]["company"]
		stored = {"company": company, "basis": "posting", "amountBasis": "net", "currency": "party"}
		for raw, accounts in ((stored, []), ({**stored, "accounts": ["A"]}, ["A"])):
			with (
				self.subTest(raw=raw),
				patch.object(preferences, "refresh_actor_access", return_value=frappe.session.user),
				patch.object(
					preferences, "normalize_scope", return_value={"company": company, "accounts": accounts}
				) as scope,
			):
				self.db.get_value.return_value = json.dumps(raw)
				self.assertEqual(preferences.get_preferences(), {"company": company, "accounts": accounts})
				scope.assert_called_once_with(company, accounts)

	def test_post_only_each_method(self):
		built = []
		for name in METHODS:
			fn = getattr(api_v2, name, None)
			if fn is None:
				continue
			built.append(name)
			with self.subTest(method=name):
				self.assertIn(fn, frappe.whitelisted)
				self.assertEqual(tuple(frappe.allowed_http_methods_for_whitelisted_func[fn]), ("POST",))
				self.assertNotIn(fn, frappe.guest_methods)
		self.assertTrue({"list_companies", "get_preferences", "set_preferences"}.issubset(built))

	def test_metrics_line_keyword_fields_only(self):
		with patch.object(metrics, "metrics_line") as line, patch.object(frappe, "get_list", return_value=[]):
			api_v2.list_companies()
		line.assert_called_once()
		self.assertEqual(line.call_args.args, ("api_v2.list_companies", ""))
		self.assertTrue(
			{
				"side",
				"view",
				"source",
				"reason",
				"rows",
				"ms",
				"rss_delta_kb",
				"updating",
				"ple_since",
			}.issubset(line.call_args.kwargs)
		)


class TestApiArguments(TestCase):
	def test_args_each_invalid_value(self):
		bad = (
			("get_context", {"company": []}),
			("get_context", {"company": ""}),
			("get_calendar", {"ym": "2026-13"}),
			("get_calendar", {"ym": "2026-1"}),
			("get_calendar", {"view": "booked"}),
			("get_list", {"kind": "open_bucket"}),
			("get_list", {"kind": "day", "view": "due", "date": "2026-02-29"}),
			("get_list", {"kind": "month", "ym": "2026-12"}),
			("get_list", {"side": []}),
			("get_list", {"sort": "voucher"}),
			("get_list", {"order": "up"}),
			("get_list", {"page_size": 101}),
			("get_list", {"cursor": []}),
			("get_overview", {"refresh": 2}),
			("get_overview", {"refresh": True}),
			("list_companies", {"txt": "X" * 141}),
			("list_companies", {"page_size": 51}),
			("get_export_status", {"export_id": "pcx-0123456789ABCDEF"}),
			("export_list", {"currency": "account"}),
			("set_preferences", {"amount_basis": "tax"}),
		)
		for method, values in bad:
			with self.subTest(method=method, values=values), self.assertRaises(errors.InvalidRequest):
				args.validate(method, **(METHODS[method] | values))
		first = args.validate("get_list", **METHODS["get_list"])
		second = args.validate("get_list", **METHODS["get_list"], page_size="50", cursor="next")
		self.assertEqual((first.sort, first.order, first.page_size), ("outstanding", "desc", 25))
		self.assertEqual(first.digest(paging=False), second.digest(paging=False))
		self.assertNotEqual(first.digest(), second.digest())

	def test_year_0001_is_invalid_request(self):
		self._assert_invalid_year("0001", "1900")

	def test_year_1899_is_invalid_request(self):
		self._assert_invalid_year("1899", "1900")

	def test_year_9999_is_invalid_request(self):
		self._assert_invalid_year("9999", "9998")

	def _assert_invalid_year(self, invalid, valid):
		with self.assertRaises(errors.InvalidRequest):
			args.validate("get_calendar", **(METHODS["get_calendar"] | {"ym": f"{invalid}-12"}))
		self.assertEqual(
			args.validate("get_calendar", **(METHODS["get_calendar"] | {"ym": f"{valid}-12"})).ym,
			f"{valid}-12",
		)
		for method in ("get_list", "export_list"):
			values = METHODS[method] | {"kind": "day", "view": "due"}
			with self.subTest(method=method), self.assertRaises(errors.InvalidRequest):
				args.validate(method, **values, date=f"{invalid}-12-31")
			self.assertEqual(args.validate(method, **values, date=f"{valid}-12-31").date, f"{valid}-12-31")

	def test_prefs_forms(self):
		legacy = {"company": "_JPC2_company", "basis": "posting"}
		canonical = {**legacy, "amountBasis": "grand", "currency": "company"}
		self.assertEqual(
			prefs.normalize({"company": legacy["company"], "accounts": ["A"]}),
			{**canonical, "basis": "due"},
		)
		self.assertEqual(prefs.normalize(legacy), canonical)
		self.assertEqual(
			prefs.normalize({**legacy, "amountBasis": "net"}), {**canonical, "amountBasis": "net"}
		)
		self.assertEqual(prefs.normalize(json.dumps(canonical)), canonical)
		with self.assertRaises(frappe.ValidationError):
			prefs.normalize({**canonical, "amount": "100.00"})

	def test_v1_rejects_unknown_extra_key(self):
		stored = {"company": "C", "accounts": ["A"], "basis": "due"}
		selection = {"company": "C", "accounts": ["A"]}
		with patch.object(preferences, "normalize_scope", return_value=selection) as scope:
			with self.assertRaises(frappe.ValidationError):
				preferences.normalize_preferences({**stored, "balance": "100.00"})
			scope.assert_not_called()
			self.assertEqual(preferences.normalize_preferences(stored), selection)
			self.assertEqual(
				preferences.normalize_preferences('{"company":"C","accounts":["A","A"]}'),
				selection,
			)

	def test_v1_rejects_missing_accounts_and_basis(self):
		cases = ({"company": "C"}, {"company": "C", "amountBasis": "net"})
		with patch.object(preferences, "normalize_scope") as scope:
			for value in cases:
				with self.subTest(value=value), self.assertRaises(frappe.ValidationError):
					preferences.normalize_preferences(value)
			scope.assert_not_called()

	def test_cursor_tamper_stale(self):
		binding = {"user": "a", "company": "_JPC2_company"}
		with patch.object(cursor.secret, "derive", return_value=b"test-key") as derive:
			token = cursor.sign(binding, {"name": "row"})
			self.assertEqual(cursor.verify(token, binding), {"name": "row"})
			with self.assertRaises(errors.CursorStale):
				cursor.verify(token[:-1] + ("1" if token[-1] == "0" else "0"), binding)
		derive.assert_called_with("pcal2-cursor")

	def test_cursor_other_user_stale(self):
		with patch.object(cursor.secret, "derive", return_value=b"test-key"):
			token = cursor.sign({"user": "a"}, {"name": "row"})
			with self.assertRaises(errors.CursorStale):
				cursor.verify(token, {"user": "b"})

	def test_cursor_new_build_stale(self):
		with patch.object(cursor.secret, "derive", return_value=b"test-key"):
			token = cursor.sign({"user": "a", "build_version": 1}, {"name": "row"})
			with self.assertRaises(errors.CursorStale):
				cursor.verify(token, {"user": "a", "build_version": 2})


class TestApiDatabase(V2ApiCase, TestCase):
	def setUp(self):
		super().setUp()
		assert is_calendar_test_site(), "B2 integration tests require the disposable local or CI test site"
		self.addCleanup(frappe.db.rollback)

	def test_company_search_matches_literal_like_wildcards(self):
		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		prefix = f"PCAL2 {uuid4().hex}"
		name = f"{prefix}_Test%"
		other = f"{prefix}xTestx"
		for company in (name, other):
			frappe.get_doc(
				doctype="Company", name=company, company_name=company, default_currency="INR"
			).db_insert()

		exact = api_v2.list_companies(txt=name)
		self.assertEqual(
			exact, {"ok": True, "data": {"rows": [{"name": name, "currency": "INR"}], "next_cursor": None}}
		)

		percent = api_v2.list_companies(txt="%", page_size=50)
		self.assertTrue(percent["ok"], percent)
		matches = [row["name"] for row in percent["data"]["rows"]]
		self.assertIn(name, matches)
		self.assertTrue(all("%" in company for company in matches), matches)

	def test_safe_order_each_exception(self):
		class RateLimitPermissionError(errors.PcalExportRateLimited, frappe.PermissionError):
			pass

		for exception, code in (
			(errors.PcalExportRateLimited(), "rate_limited"),
			(RateLimitPermissionError(), "rate_limited"),
			(errors.SideForbidden(), "side_forbidden"),
			(errors.HiddenByMask(), "hidden_by_mask"),
			(errors.PartySortMasked(), "party_sort_masked"),
			(errors.ExportNotPermitted(), "export_not_permitted"),
			(errors.CursorStale(), "cursor_stale"),
			(errors.NotFoundOrExpired(), "not_found_or_expired"),
			(errors.PageUpdated(), "page_updated"),
			(errors.TemporarilyUnavailable(), "temporarily_unavailable"),
			(frappe.QueryDeadlockError(), "temporarily_unavailable"),
			*(
				(OperationalError(errno), "temporarily_unavailable")
				for errno in (1205, 1213, 2006, 2013, 1969)
			),
			(ProgrammingError(1146), "temporarily_unavailable"),
			(ProgrammingError(1064), "internal_error"),
			(redis_errors.ConnectionError(), "temporarily_unavailable"),
			(redis_errors.TimeoutError(), "temporarily_unavailable"),
			(errors.InvalidRequest(), "invalid_request"),
			(frappe.PermissionError(), "forbidden"),
			(PermissionDeniedError(), "forbidden"),
			(frappe.DoesNotExistError(), "forbidden"),
			(frappe.ValidationError(), "invalid_request"),
			(RuntimeError(), "internal_error"),
		):
			body = Mock(side_effect=exception)
			with (
				self.subTest(exception=exception),
				patch.object(api_v2, "refresh_actor_access"),
				patch.object(frappe.db, "rollback"),
				patch.object(read_log, "error_log_once"),
			):
				result = _probe("get_preferences", body)()
				self.assertEqual((result["code"], result["retryable"]), (code, RETRYABLE[code]))
				frappe.db.rollback.assert_called_once_with()

		connection = frappe.db
		timeout = connection.sql("SELECT @@SESSION.innodb_lock_wait_timeout")[0][0]
		self.addCleanup(connection.sql, "SET SESSION innodb_lock_wait_timeout = %s", (timeout,))
		sql = "SELECT name FROM tabUser WHERE name = %s FOR UPDATE"
		values = ("Administrator",)
		with closing(connection.get_connection()) as blocker, blocker.cursor() as reader:
			reader.execute("START TRANSACTION")
			reader.execute(sql, values)
			self.assertEqual(reader.fetchone()[0], values[0])
			connection.sql("SET SESSION innodb_lock_wait_timeout = 1")

			def lock_row():
				try:
					connection.sql(sql, values)
				except frappe.QueryTimeoutError:
					timed_out.append(True)
					raise

			timed_out = []
			with patch.object(api_v2, "refresh_actor_access"):
				self.assertEqual(_probe("get_preferences", lock_row)()["code"], "temporarily_unavailable")
			self.assertEqual(timed_out, [True])

	def test_error_rolls_back_then_flushes_alert(self):
		stamp = f"_JPC2_{uuid4().hex}"
		kind = "compute_failed"
		message = f"probe_{uuid4().hex}"
		title = metrics.error_title(kind)
		self.clear_alert_windows((kind,), stamp)
		self.addCleanup(self._delete_alert, stamp, kind, message)

		# Set up the pending write outside _safe so a fixture error cannot look like the probe error.
		todo = frappe.get_doc(doctype="ToDo", description=stamp).insert(ignore_permissions=True)
		self.assertTrue(frappe.db.exists("ToDo", todo.name))

		def fail_after_queueing():
			metrics.queue_alert(kind, stamp, message)
			raise errors.InvalidRequest

		with (
			patch.object(api_v2, "refresh_actor_access"),
			patch.object(frappe.db, "commit", wraps=frappe.db.commit) as commit,
		):
			self.assertEqual(_probe("get_preferences", fail_after_queueing)()["code"], "invalid_request")
			commit.assert_called_once_with()
		self.assertFalse(frappe.db.exists("ToDo", todo.name))
		frappe.db.rollback()
		alerts = frappe.db.sql(
			"SELECT COUNT(*) FROM `tabError Log` WHERE method = %s AND LOCATE(%s, error) > 0",
			(title, message),
		)
		self.assertEqual(alerts[0][0], 1)

	def _delete_alert(self, stamp, kind, message):
		frappe.db.rollback()
		frappe.db.delete("ToDo", {"description": stamp})
		frappe.db.delete("Error Log", {"method": metrics.error_title(kind), "error": ["like", f"%{message}"]})
		frappe.db.commit()
		self.clear_alert_windows((kind,), stamp)

	def test_set_prefs_real_doc_save_owner_ok_other_user_refused(self):
		values = METHODS["set_preferences"]
		original = frappe.session.user
		try:
			frappe.set_user("Administrator")
			user = self._insert_jarvis_user()
			frappe.set_user(user)
			with patch.object(prefs.permissions, "require_company"):
				self.assertEqual(api_v2.set_preferences(**values), {"ok": True, "data": values})
			doc = frappe.get_doc("Jarvis User Settings", {"user": user})
			self.assertEqual(
				json.loads(doc.get(preferences.FIELD)),
				{
					"company": values["company"],
					"basis": "posting",
					"amountBasis": "net",
					"currency": "party",
					"accounts": [],
				},
			)
			frappe.set_user("Administrator")
			doc.set(preferences.FIELD, json.dumps({"company": values["company"], "basis": "due"}))
			with self.assertRaises(frappe.PermissionError):
				doc.save()
		finally:
			frappe.set_user(original)
		self.assert_user_restored()

	def test_set_prefs_saves_complete_selection_from_stale_doc(self):
		self._assert_save_after_settings_change(
			{
				"company": "_JPC2_other",
				"basis": "due",
				"amountBasis": "grand",
				"currency": "company",
				"accounts": ["Other account"],
			},
			[],
		)

	def test_set_prefs_keeps_current_legacy_accounts_from_stale_doc(self):
		company = METHODS["set_preferences"]["company"]
		self._assert_save_after_settings_change(
			{"company": company, "accounts": ["Current account"]}, ["Current account"]
		)

	def _assert_save_after_settings_change(self, concurrent_selection, expected_accounts):
		from jarvis.chat import usage

		values = METHODS["set_preferences"]
		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		user = self._insert_jarvis_user()
		self.addCleanup(self._delete_committed_user, user)
		frappe.set_user(user)
		doc = usage.get_or_create_user_settings(user)
		stale_selection = {"company": values["company"], "accounts": ["Stale account"]}
		frappe.db.set_value(preferences.DOCTYPE, doc.name, preferences.FIELD, json.dumps(stale_selection))
		frappe.db.commit()

		stale_doc = usage.get_or_create_user_settings(user)
		with closing(frappe.db.get_connection()) as writer, writer.cursor() as cursor:
			cursor.execute(
				"""
				UPDATE `tabJarvis User Settings`
				SET payment_calendar_preferences = %s, modified = TIMESTAMPADD(MICROSECOND, 1, modified)
				WHERE name = %s
				""",
				(json.dumps(concurrent_selection), stale_doc.name),
			)
			self.assertEqual(cursor.rowcount, 1)
			writer.commit()

		with (
			patch.object(usage, "get_or_create_user_settings", return_value=stale_doc),
			patch.object(prefs.permissions, "require_company"),
		):
			self.assertEqual(api_v2.set_preferences(**values), {"ok": True, "data": values})
		stored = frappe.db.get_value(preferences.DOCTYPE, stale_doc.name, preferences.FIELD)
		self.assertEqual(
			json.loads(stored),
			{
				"company": values["company"],
				"basis": values["view"],
				"amountBasis": values["amount_basis"],
				"currency": values["currency"],
				"accounts": expected_accounts,
			},
		)

	def _insert_jarvis_user(self):
		return (
			frappe.get_doc(
				doctype="User",
				email=f"_JPC2_{uuid4().hex}@example.com",
				first_name="B2 Test",
				send_welcome_email=0,
				user_type="System User",
				roles=[{"role": "Jarvis User"}],
			)
			.insert()
			.name
		)

	def _delete_committed_user(self, user):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		frappe.delete_doc(preferences.DOCTYPE, user, ignore_permissions=True, delete_permanently=True)
		frappe.delete_doc("User", user, ignore_permissions=True, force=True, delete_permanently=True)
		frappe.db.commit()


class TestApiHttp(V2ApiCase, frappe_test_api.FrappeAPITestCase):
	def test_v2_api_case_opens_gate_over_http(self):
		assert is_calendar_test_site(), "B2 HTTP tests require the disposable local or CI test site"
		response = self.post(
			self.method("jarvis.payment_calendar.api_v2.list_companies"),
			{"sid": self.sid, "txt": "_JPC2_http_absent"},
		)
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json["message"], {"ok": True, "data": {"rows": [], "next_cursor": None}})
