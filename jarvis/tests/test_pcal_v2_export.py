# PLAN-QUESTION: A restricted request cannot report an ungated row count or use it
# for a mask refusal. Report zero until the worker counts visible rows, and defer
# its candidate-based refusals to the worker after the row gates.
# PLAN-QUESTION: X2 currently calls the "open" header "open_bucket". Use the due
# headers for open lists and pass "open" to row_cells.

# PLAN-QUESTION: The task forbids company names in logs. The access log records
# the company hash with the other export arguments.
# PLAN-QUESTION: D and the unrestricted row count are required before admission.
# Apply the statement cap to both and use the examined-row budget for the CSV read.
"""R1b-AC44 export request, CSV, and admission checks."""

import csv
import json
import re
import sys
from dataclasses import replace
from datetime import datetime
from io import StringIO
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch
from uuid import uuid4

import frappe
from erpnext.stock.doctype.item import item
from frappe import translate
from frappe.tests import test_api as frappe_test_api
from pymysql.err import OperationalError
from redis.exceptions import ConnectionError as RedisConnectionError
from werkzeug.wrappers import Response

from jarvis.payment_calendar import api_v2, pcal_gate
from jarvis.payment_calendar.open_index import metrics, writer
from jarvis.payment_calendar.open_index import state as index_state
from jarvis.payment_calendar.open_index.constants import SIDES
from jarvis.payment_calendar.open_index.jobs import company_hash
from jarvis.payment_calendar.v2 import (
	constants,
	export,
	export_job,
	formats,
	http,
	keys,
	lists,
	masks,
	month_book,
	open_reads,
	restricted,
	snapshot,
	sql_hints,
	switches,
	updating,
)
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable
from jarvis.tests._frappe_local import patch_local
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_api_case import V2ApiCase
from jarvis.tests.pcal_v2_contract import resolve
from jarvis.tests.pcal_v2_fixtures import V2Fixtures
from jarvis.tests.pcal_v2_list_fixtures import ListFixtures
from jarvis.tests.pcal_v2_majors import current_major
from jarvis.tests.pcal_v2_mask_fixtures import MaskFixtures
from jarvis.tests.pcal_v2_open_fixtures import BUILD, CLOCK, TODAY, freeze_site_time

METHOD = "jarvis.payment_calendar.api_v2.export_list"
PI = "Purchase Invoice"
JE = "Journal Entry"
USERS = ("_JPC2_export_1", "_JPC2_export_2", "_JPC2_export_3")
EXPORT_IDS = tuple(f"pcx-{number:016x}" for number in range(1, 4))
SELECTED = {"kind": "day", "side": "payable", "view": "due", "date": "2026-12-05"}
F50_STAMP = "2026-12-05 13:08:00"
GERMAN_CSV_TRANSLATIONS = {"Cash": "Bargeld", "Net Total": "Nettosumme"}


def _gate(company):
	return pcal_gate.Gate(company, frappe.session.user, dict.fromkeys(SIDES, pcal_gate.OPEN), {}, False)


def _clear_export_keys(users):
	cache = frappe.cache
	statuses = set(EXPORT_IDS)
	for user in users:
		holder = cache.execute_command("GET", keys.export_user_key(user))
		if holder:
			statuses.add(holder.decode())
		cache.delete(keys.export_user_key(user), keys.export_rl_key(user))
	cache.delete(
		*keys.export_site_slot_keys(),
		keys.export_wait_key(),
		*(keys.export_status_key(export_id) for export_id in statuses),
	)


def _row(voucher, doctype=PI, **values):
	return {
		"row_kind": "term",
		"voucher_type": doctype,
		"voucher_no": voucher,
		"party_type": "Supplier",
		"party": voucher,
		"party_name": "Export fixture",
		"posting_date": "2026-12-04",
		"due_date": SELECTED["date"],
		"term_idx": 0,
		"term_count": 1,
		"net": "100.00",
		"grand": "118.00",
		"total": "118.00",
		"open_company": "118.00",
		"open_account": "118.00",
		"account_currency": "INR",
		"party_amounts_from_base": True,
		"party_net": "100.00",
		"party_grand": "118.00",
		"party_total": "118.00",
		**values,
	}


def _f50_rows():
	first, second, third = (
		_row(voucher, party_name=party, net=net, grand=total, total=total, open_company=outstanding)
		for voucher, _, _, party, _, net, _, total, outstanding, _ in list(
			csv.reader(StringIO(resolve("F50")["data"]["csv"].removeprefix("\ufeff")))
		)[1:]
	)
	return [
		{**first, "term_idx": 2, "term_count": 2, "grand": "104548.07"},
		{**second, "term_idx": 1, "term_count": 2},
		{**third, "updating": True, "open_company": None},
	]


def _stub_ledger(case, company, *, rows=None):
	case.rows = [_row("PI-fixture")] if rows is None else rows
	case.gate = _gate(company)
	case.snap = SimpleNamespace(
		company=company, today=TODAY, build_version=BUILD, state=None, open_state="ready"
	)
	case.entry = case.enterContext(patch.object(pcal_gate, "entry", side_effect=lambda _: case.gate))
	case.allowed = case.enterContext(patch.object(pcal_gate, "unrestricted", return_value=(True, [])))
	case.enterContext(patch.object(snapshot, "stamp", return_value=(1, BUILD, CLOCK)))
	case.enterContext(patch.object(open_reads, "snapshot", return_value=case.snap))
	case.enterContext(patch.object(formats, "share_precision", return_value=2))
	case.enterContext(patch.object(export, "_company_currency", return_value="INR"))
	case.can_export = case.enterContext(patch.object(frappe.permissions, "can_export", return_value=True))
	case.hidden = case.enterContext(patch.object(masks, "hidden_map", return_value={}))
	case.candidates = case.enterContext(patch.object(masks, "candidates", return_value=frozenset({PI})))
	case.bound = case.enterContext(patch.object(lists._ListRead, "examined_bound", return_value=1))
	case.source = lists.ListSource(
		"SELECT * FROM export_fixture ORDER BY voucher_no",
		{},
		"due",
		"SELECT DISTINCT voucher_type FROM export_fixture",
	)
	case.enterContext(patch.object(lists, "list_source", return_value=case.source))
	case.execute = case.enterContext(
		patch.object(lists.ListSource, "execute", autospec=True, side_effect=lists.ListSource.execute)
	)
	case.types = [PI]

	def select(sql, params, *, as_dict=False):
		if sql == case.source.voucher_types_sql:
			return [(doctype,) for doctype in case.types]
		if as_dict:
			return case.rows[: params["export_limit"]]
		return [(len(case.rows),)]

	case.select = case.enterContext(patch.object(month_book, "_select", side_effect=select))
	case.log = case.enterContext(patch.object(export, "make_access_log"))
	case.enterContext(patch.object(api_v2, "refresh_actor_access"))
	case.enterContext(patch.object(metrics, "metrics_line"))
	case.enterContext(patch.object(metrics, "flush_alerts"))


class TestExportHttp(V2ApiCase, frappe_test_api.FrappeAPITestCase):
	def setUp(self):
		super().setUp()
		require_calendar_test_site()
		stamp = datetime.fromisoformat(F50_STAMP)
		self.enterContext(freeze_site_time(stamp, frappe.utils, export))
		self.company = f"_JPC2_{uuid4().hex[:10]}"
		_clear_export_keys(("Administrator",))
		self.addCleanup(_clear_export_keys, ("Administrator",))
		_stub_ledger(self, self.company, rows=_f50_rows())
		self.enterContext(patch("jarvis.payment_calendar.v2.csv_writer._", side_effect=lambda value: value))

	def test_f50_http_body_headers(self):
		response = self._post()
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.content_type, "text/csv; charset=utf-8")
		self.assertEqual(response.get_data(), resolve("F50")["data"]["csv"].encode())
		self.assertEqual(response.headers["Cache-Control"], "no-store")

	def test_content_disposition_quoted_matches_ui_parser(self):
		response = self._post()
		filename = resolve("F50")["data"]["filename"]
		header = response.headers["Content-Disposition"]
		self.assertEqual(header, f'attachment; filename="{filename}"')
		self.assertEqual(re.search(r'filename="([^"]+)"', header).group(1), filename)

	def test_no_store_v2_route_and_cmd(self):
		values = {"sid": self.sid, "company": self.company, **SELECTED}
		self.can_export.return_value = False
		for path, args in (
			(f"/api/v2/method/{METHOD}", values),
			("/", {**values, "cmd": METHOD}),
		):
			with self.subTest(path=path):
				response = self.post(path, args)
				self.assertEqual(response.status_code, 200)
				self.assertEqual(response.headers["Cache-Control"], "no-store")
				self.assertNotIn("Content-Disposition", response.headers)
				self.assertEqual(response.headers["X-Payment-Calendar-Export-Cause"], "invoice_export")

	def test_rate_limited_envelope_http_200(self):
		frappe.cache.execute_command(
			"SET", keys.export_rl_key("Administrator"), constants.EXPORT_RL_COUNT, "EX", 60
		)
		response = self._post()
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json["message"], resolve("F64"))
		self.execute.assert_not_called()

	def _post(self):
		return self.post(self.method(METHOD), {"sid": self.sid, "company": self.company, **SELECTED})


class TestExportHeaders(TestCase):
	def test_refusal_cause_header_keeps_the_f67_body(self):
		response = Response()
		with (
			patch.object(frappe, "local", SimpleNamespace(message_log=[], response={}, flags=frappe._dict())),
			patch.object(frappe, "session", SimpleNamespace(user="actor")),
			patch.object(frappe, "db", Mock()),
			patch.object(api_v2, "refresh_actor_access"),
			patch.object(api_v2.pcal_gate, "entry"),
			patch.object(export, "rate_limit"),
			patch.object(frappe.permissions, "can_export", return_value=False),
			patch.object(export, "export_list", side_effect=lambda *a: export._check_invoice_export(PI)),
			patch.object(metrics, "metrics_line"),
			patch.object(metrics, "flush_alerts"),
		):
			self.assertEqual(api_v2.export_list(company="Fixture", **SELECTED), resolve("F67"))
			request = SimpleNamespace(path=f"/api/method/{METHOD}")
			http.after_request(response, request)
		self.assertEqual(response.headers.get("X-Payment-Calendar-Export-Cause"), "invoice_export")

	def test_failed_job_status_adds_the_cause_when_present(self):
		failed = resolve("F55")["data"]
		legacy = failed.copy()
		del legacy["cause"]
		record = {
			b"args": json.dumps({"company": "Fixture", "side": "payable"}).encode(),
			b"state": b"failed",
			b"rows": str(failed["rows"]).encode(),
			b"code": b"export_not_permitted",
		}
		with (
			patch.object(export, "_owned_export", return_value=record),
			patch.object(pcal_gate, "entry", return_value=SimpleNamespace(allowed_sides=SIDES)),
			patch.object(export_job, "kick"),
		):
			self.assertEqual(export.export_status(failed["export_id"]), legacy)
			record[b"cause"] = b"mask"
			self.assertEqual(export.export_status(failed["export_id"]), failed)

	def test_after_request_none_response(self):
		with patch_local("pcal_v2_csv", "some-export"):
			self.assertIsNone(http.after_request(response=None))

	def test_after_request_never_raises(self):
		response = Mock(spec=Response)
		response.headers = Mock(spec_set=[])
		logger = Mock()
		with (
			patch_local("pcal_v2_csv", "some-export"),
			patch.object(frappe, "logger", return_value=logger),
		):
			http.after_request(response)
		logger.warning.assert_called_once()
		self.assertIn("TypeError", logger.warning.call_args.args)


class TestExportRequest(V2ApiCase, TestCase):
	def setUp(self):
		super().setUp()
		require_calendar_test_site()
		self.company = f"_JPC2_{uuid4().hex[:10]}"
		self.enterContext(freeze_site_time(datetime.fromisoformat(F50_STAMP), export, export_job))
		self.enterContext(patch_local("response", frappe._dict()))
		self.enterContext(patch_local("pcal_v2_csv", None))
		self.enterContext(patch.object(frappe, "are_emails_muted", return_value=True))
		_stub_ledger(self, self.company)
		self.enqueue = self.enterContext(patch.object(frappe, "enqueue", return_value=object()))
		self.enterContext(patch.object(export, "token_hex", side_effect=[key[4:] for key in EXPORT_IDS]))
		self._cache = frappe.cache
		_clear_export_keys(USERS)
		self.addCleanup(_clear_export_keys, USERS)
		self.session = self.enterContext(patch.object(frappe, "session", SimpleNamespace(user=USERS[0])))
		self.gate = pcal_gate.Gate(self.company, USERS[0], self.gate.status, {}, False)

	def test_limiter_redis_down_fails_closed(self):
		with patch.object(self._cache, "eval", side_effect=RedisConnectionError):
			result = self._export()
		self.assertEqual(result["code"], "temporarily_unavailable")
		self.can_export.assert_not_called()
		self.entry.assert_called_once_with(self.company)
		self.execute.assert_not_called()
		self.log.assert_not_called()
		self._assert_no_csv()

	def test_inline_csv_needs_export_on_the_invoice_only(self):
		self.types = [PI, JE]
		self.gate = replace(self.gate, voucher_doctypes=(JE,))
		self.rows = [_row("JE-visible", JE)]
		self.can_export.side_effect = lambda doctype: doctype == PI
		self.assertTrue(self._export()["ok"])
		self.can_export.assert_called_once_with(PI)
		self.assertEqual(self._csv_row()[0], "JE-visible")

	def test_unrestricted_export_without_invoice_export_permission_is_refused(self):
		self.assert_request_refused_without_invoice_export()

	def test_restricted_export_without_invoice_export_permission_is_refused(self):
		self.allowed.return_value = False, ["row_scope"]
		self.assert_request_refused_without_invoice_export()

	def assert_request_refused_without_invoice_export(self):
		self.can_export.return_value = False
		self.assertEqual(self._export(), resolve("F67"))
		self.can_export.assert_called_once_with(PI)
		self.hidden.assert_not_called()
		self.execute.assert_not_called()
		self.enqueue.assert_not_called()
		self.log.assert_not_called()
		self._assert_no_csv()

	def test_restricted_user_always_background(self):
		self.allowed.return_value = False, ["drift"]
		self.assertEqual(self._export()["data"]["mode"], "background")
		self.execute.assert_not_called()
		self.assertEqual(self._status(EXPORT_IDS[0])["data"]["rows"], 0)

	def test_restricted_small_selection_with_hidden_journal_queues_export(self):
		self.allowed.return_value = False, ["row_scope"]
		self.types = [PI, JE]
		self.rows.append(_row("JE-hidden", JE))
		self.can_export.side_effect = lambda doctype: doctype == PI
		result = self._export()
		self.assertTrue(result["ok"], result)
		self.assertEqual(result["data"]["mode"], "background")
		self.assertEqual(result["data"]["rows"], 0)
		self.can_export.assert_called_once_with(PI)
		self.hidden.assert_not_called()
		self.bound.assert_not_called()
		self.select.assert_not_called()
		self._assert_no_csv()

	def test_access_log_last_with_filters(self):
		from frappe.core.doctype.access_log import access_log

		order = Mock()
		order.attach_mock(self.can_export, "can_export")
		order.attach_mock(self.execute, "read")
		order.attach_mock(metrics.flush_alerts, "flush")
		doc = Mock()
		order.attach_mock(doc.db_insert, "insert")
		with (
			patch.object(export, "make_access_log", wraps=access_log.make_access_log) as log,
			patch.object(frappe, "get_doc", return_value=doc),
			patch.object(frappe, "in_test", True, create=True),
			patch.dict(frappe.local.flags, {"in_test": False}),
			patch.object(frappe.db, "commit", side_effect=order.commit),
		):
			self.assertTrue(self._export()["ok"])
		self.assertEqual(
			order.mock_calls[:3],
			[
				call.can_export(PI),
				call.read(self.execute.call_args.args[0], frappe.db, constants.EXPORT_CHUNK),
				call.insert(),
			],
		)
		self.assertEqual(order.mock_calls[-1], call.flush())
		if current_major() == "15":
			self.assertEqual(order.mock_calls[-2], call.commit())
		fields = log.call_args.kwargs
		self.assertEqual(fields["doctype"], PI)
		self.assertEqual(fields["method"], "Export")
		self.assertEqual(fields["file_type"], "CSV")
		self.assertEqual(fields["report_name"], frappe.response.doctype)
		self.assertNotIn("cursor", json.loads(fields["filters"]))
		self.assertNotIn(self.company, fields["filters"])
		self.assertEqual(json.loads(fields["filters"])["company_hash"], company_hash(self.company))

	def test_masked_cells_empty(self):
		self.hidden.return_value = {"net": [PI], "party": [PI], "outstanding": [PI]}
		self.rows = [_row("PI-fixture", updating=True)]
		self.assertTrue(self._export()["ok"])
		row = self._csv_row()
		self.assertEqual(row[3], "")
		self.assertEqual(row[5:9], ["", "", "118.00", ""])

	def test_small_csv_translates_headers_and_preserves_party_name(self):
		self.rows = [_row("PI-fixture", party_name="Cash")]
		with (
			patch.object(frappe.local, "lang", "de"),
			patch.object(translate, "get_all_translations", side_effect={"de": GERMAN_CSV_TRANSLATIONS}.get),
		):
			self.assertTrue(self._export()["ok"])
		header, row = csv.reader(StringIO(frappe.response.result.decode("utf-8-sig")))
		self.assertEqual(header[5], "Nettosumme")
		self.assertEqual(row[3], "Cash")

	def test_small_csv_hides_a_foreign_party_master_found_in_the_rows(self):
		self.types = [JE]
		self.gate = replace(self.gate, voucher_doctypes=(JE,))
		self.rows = [
			_row("JE-customer", JE, party_type="Customer", party_name="Hidden customer"),
			_row("JE-supplier", JE, party_name="Visible supplier"),
		]
		customer_mask = pcal_gate.MaskedField("Customer", "customer_name", "Customer", "Customer Name")
		with (
			patch.object(pcal_gate, "indexed_master_masks", return_value=()),
			patch.object(pcal_gate, "party_master_masks", return_value=(customer_mask,)) as master_masks,
		):
			result = self._export()

		self.assertTrue(result["ok"])
		self.assertEqual(frappe.response.type, "csv")
		master_masks.assert_called_once_with("Customer")
		_, customer, supplier = csv.reader(StringIO(frappe.response.result.decode("utf-8-sig")))
		self.assertEqual((customer[0], customer[3]), ("JE-customer", ""))
		self.assertEqual((supplier[0], supplier[3]), ("JE-supplier", "Visible supplier"))

	def test_updating_preparing_cells(self):
		self.rows = [_row("PI-fixture", updating=True)]
		for state, cell in (("ready", "updating"), ("preparing", "preparing")):
			with self.subTest(state=state):
				self.snap.open_state = state
				self.assertTrue(self._export()["ok"])
				self.assertEqual(self._csv_row()[8], cell)

	def test_status_owner_only_expired(self):
		self.allowed.return_value = False, ["drift"]
		self.assertTrue(self._export()["ok"])
		expect = resolve("F56")
		self.assertEqual(self._status(EXPORT_IDS[1]), expect)
		self.session.user = USERS[1]
		self.assertEqual(self._status(EXPORT_IDS[0]), expect)
		self.session.user = USERS[0]
		self._cache.delete(keys.export_status_key(EXPORT_IDS[0]))
		self.assertEqual(self._status(EXPORT_IDS[0]), expect)

	def test_exports_never_import_duckdb(self):
		with patch.dict(sys.modules, {"duckdb": None}):
			self.assertTrue(self._export()["ok"])
			self.bound.return_value = constants.SYNC_ROWS_MAX + 1
			self.assertEqual(self._export()["data"]["mode"], "background")

	def test_small_export_new_voucher_type_passes_the_row_gate_without_export_permission(self):
		row = _row("JE-new", JE)
		self.rows = [row]
		self.can_export.side_effect = lambda doctype: doctype == PI
		with patch.object(restricted, "visible_rows", return_value=([row], False)) as visible:
			self.assertTrue(self._export()["ok"])
		self.can_export.assert_called_once_with(PI)
		visible.assert_called_once()
		self.assertEqual(self._csv_row()[0], "JE-new")

	def test_small_export_reports_failed_row_gate_as_retryable(self):
		self.rows = [_row("JE-new", JE)]
		with (
			patch.object(frappe, "has_permission", return_value=True),
			patch.object(pcal_gate.permissions, "visible_names", side_effect=RuntimeError),
		):
			reply = self._export()
		self.assertFalse(reply["ok"])
		self.assertTrue(reply["retryable"])
		self.assertEqual(reply["code"], "temporarily_unavailable")
		self._assert_no_csv()

	def test_small_export_new_type_membership_mask_refused(self):
		self.rows.append(_row("JE-new", JE))
		self.hidden.side_effect = lambda _gate, _side, types, *, indexed_masks: (
			{"due_basis": [JE]} if JE in types else {}
		)
		self.candidates.return_value = frozenset({PI, JE})
		with patch_local("pcal_v2_export_cause", None):
			self.assertEqual(self._export(), resolve("F67"))
			self.assertEqual(frappe.local.pcal_v2_export_cause, "mask")
		self._assert_no_csv()

	def test_small_export_over_request_budget_goes_background(self):
		self.bound.return_value = constants.SYNC_ROWS_MAX + 1
		data = self._export()["data"]
		self.assertEqual(data["mode"], "background")
		self.assertEqual(data["rows"], 0)
		self.bound.assert_called_once_with(constants.SYNC_ROWS_MAX)
		self.select.assert_not_called()
		self.enqueue.assert_called_once()
		self.execute.assert_not_called()

	def test_examined_bound_timeout_goes_background(self):
		self.bound.side_effect = frappe.QueryTimeoutError(OperationalError(1969, "Statement timed out"))
		result = self._export()
		self.assertTrue(result["ok"])
		self.assertEqual(result["data"]["mode"], "background")
		self.assertEqual(result["data"]["rows"], 0)
		self.select.assert_not_called()
		self.execute.assert_not_called()
		self.enqueue.assert_called_once()
		self._assert_no_csv()

	def test_distinct_statement_timeout_queues_background_export(self):
		select = self.select.side_effect

		def timed_out(sql, params, **kwargs):
			if sql == self.source.voucher_types_sql:
				raise OperationalError(1969, "Statement timed out")
			return select(sql, params, **kwargs)

		self.select.side_effect = timed_out
		result = self._export()
		self.assertTrue(result["ok"], result)
		self.assertEqual(result["data"]["mode"], "background")
		self.assertEqual(result["data"]["rows"], 0)
		self.select.assert_called_once_with(self.source.voucher_types_sql, self.source.params)
		self.enqueue.assert_called_once()
		self.execute.assert_not_called()
		self._assert_no_csv()

	def test_count_statement_timeout_queues_background_export(self):
		select = self.select.side_effect

		def timed_out(sql, params, **kwargs):
			if sql.startswith("SELECT COUNT(*)"):
				raise OperationalError(1969, "Statement timed out")
			return select(sql, params, **kwargs)

		self.select.side_effect = timed_out
		result = self._export()
		self.assertTrue(result["ok"])
		self.assertEqual(result["data"]["mode"], "background")
		self.assertEqual(result["data"]["rows"], 0)
		self.enqueue.assert_called_once()
		self.execute.assert_not_called()

	def test_second_background_export_same_user_rate_limited(self):
		self.bound.return_value = constants.SYNC_ROWS_MAX + 1
		self.assertTrue(self._export()["ok"])
		self.assertEqual(self._export(), resolve("F64"))
		self.enqueue.assert_called_once()

	def test_user_key_freed_when_holder_failed(self):
		self.bound.return_value = constants.SYNC_ROWS_MAX + 1
		self.assertTrue(self._export()["ok"])
		self._cache.execute_command("HSET", keys.export_status_key(EXPORT_IDS[0]), "state", "failed")
		self.assertTrue(self._export()["ok"])
		self.assertEqual(
			self._cache.execute_command("GET", keys.export_user_key(USERS[0])), EXPORT_IDS[1].encode()
		)

	def test_third_site_export_waits_queued(self):
		self.bound.return_value = constants.SYNC_ROWS_MAX + 1
		for user, export_id in zip(USERS, EXPORT_IDS, strict=True):
			self.session.user = user
			self.gate = _gate(self.company)
			self.assertEqual(self._export()["data"]["export_id"], export_id)
		self.assertEqual(self.enqueue.call_count, 2)
		self.assertEqual(
			self._cache.execute_command("LRANGE", keys.export_wait_key(), 0, -1), [EXPORT_IDS[2].encode()]
		)
		self.assertEqual(export_job.admit(USERS[2], EXPORT_IDS[2]), ("waiting", None))
		self.assertEqual(self._cache.execute_command("LLEN", keys.export_wait_key()), 1)
		status = self._status(EXPORT_IDS[2])
		self.assertEqual(
			status, {"ok": True, "data": {**resolve("F52")["data"], "export_id": EXPORT_IDS[2], "rows": 0}}
		)

	def test_admit_redis_down_unavailable(self):
		self.bound.return_value = constants.SYNC_ROWS_MAX + 1
		with patch.object(export_job, "admit", side_effect=RedisConnectionError):
			self.assertEqual(self._export()["code"], "temporarily_unavailable")
		self.enqueue.assert_not_called()
		self._assert_no_csv()

	def test_failed_admission_releases_request_and_slot_for_retry(self):
		self.bound.return_value = constants.SYNC_ROWS_MAX + 1
		admit = export_job.admit

		def response_lost(user, export_id):
			admit(user, export_id)
			raise RedisConnectionError

		with patch.object(export_job, "admit", side_effect=response_lost):
			self.assertEqual(self._export()["code"], "temporarily_unavailable")
		self.assertFalse(self._cache.exists(keys.export_status_key(EXPORT_IDS[0])))
		self.assertFalse(self._cache.exists(keys.export_user_key(USERS[0])))
		self.assertFalse(self._cache.exists(keys.export_site_slot_keys()[0]))

		with patch.object(export_job, "admit", side_effect=TemporarilyUnavailable):
			self.assertEqual(self._export()["code"], "temporarily_unavailable")
		self.assertFalse(self._cache.exists(keys.export_status_key(EXPORT_IDS[1])))
		self.assertEqual(self._export()["data"]["export_id"], EXPORT_IDS[2])

	def test_background_failure_releases_user_key(self):
		self.bound.return_value = constants.SYNC_ROWS_MAX + 1
		admit = export_job.admit
		evaluate = export_job._eval
		cleanup_failed = False

		def admission_response_lost(user, export_id):
			admit(user, export_id)
			raise RedisConnectionError

		def cleanup_interrupted(script, *args):
			nonlocal cleanup_failed
			if script == export_job._CANCEL_ADMISSION and not cleanup_failed:
				cleanup_failed = True
				raise RedisConnectionError
			return evaluate(script, *args)

		with (
			patch.object(export_job, "admit", side_effect=admission_response_lost),
			patch.object(export_job, "_eval", side_effect=cleanup_interrupted),
		):
			self.assertEqual(self._export()["code"], "temporarily_unavailable")
		self.assertTrue(cleanup_failed)
		self.assertFalse(self._cache.exists(keys.export_status_key(EXPORT_IDS[0])))
		self.assertFalse(self._cache.exists(keys.export_user_key(USERS[0])))
		self.assertFalse(self._cache.exists(keys.export_site_slot_keys()[0]))
		self.enqueue.assert_not_called()
		self.assertEqual(self._export()["data"]["export_id"], EXPORT_IDS[1])

	def test_create_response_lost_releases_request_for_retry(self):
		self.bound.return_value = constants.SYNC_ROWS_MAX + 1
		evaluate = self._cache.eval

		def response_lost(script, *values):
			result = evaluate(script, *values)
			if script == export._CREATE_REQUEST:
				raise RedisConnectionError
			return result

		with patch.object(self._cache, "eval", side_effect=response_lost):
			self.assertEqual(self._export()["code"], "temporarily_unavailable")
		self.assertFalse(self._cache.exists(keys.export_status_key(EXPORT_IDS[0])))
		self.assertFalse(self._cache.exists(keys.export_user_key(USERS[0])))
		self.assertEqual(self._export()["data"]["export_id"], EXPORT_IDS[1])

	def test_admit_idempotent_one_slot_per_export_id(self):
		self.bound.return_value = constants.SYNC_ROWS_MAX + 1
		self.assertTrue(self._export()["ok"])
		self.assertEqual(export_job.admit(USERS[0], EXPORT_IDS[0]), ("running", 1))
		slots = [self._cache.execute_command("GET", key) for key in keys.export_site_slot_keys()]
		self.assertEqual(slots.count(EXPORT_IDS[0].encode()), 1)
		self.assertEqual(self._cache.execute_command("LLEN", keys.export_wait_key()), 0)

	def test_admit_slot_ttl_covers_queue_wait(self):
		self.bound.return_value = constants.SYNC_ROWS_MAX + 1
		self.assertTrue(self._export()["ok"])
		ttl = self._cache.execute_command("TTL", keys.export_site_slot_keys()[0])
		self.assertIn(
			ttl, range(constants.EXPORT_SLOT_QUEUE_TTL_S - 1, constants.EXPORT_SLOT_QUEUE_TTL_S + 1)
		)

	def test_status_record_holds_user_and_args_not_returned(self):
		self.bound.return_value = constants.SYNC_ROWS_MAX + 1
		self.assertTrue(self._export()["ok"])
		record = self._cache.execute_command("HGETALL", keys.export_status_key(EXPORT_IDS[0]))
		self.assertEqual(record[b"user"].decode(), USERS[0])
		self.assertEqual(json.loads(record[b"args"])["company"], self.company)
		self.assertNotIn("cursor", json.loads(record[b"args"]))
		self.assertNotIn("user", self._status(EXPORT_IDS[0])["data"])
		self.assertNotIn("args", self._status(EXPORT_IDS[0])["data"])

	def test_small_export_buffered_read_on_frappe_db(self):
		with patch.object(frappe.db, "unbuffered_cursor") as unbuffered:
			self.assertTrue(self._export()["ok"])
		self.execute.assert_called_once_with(
			self.execute.call_args.args[0], frappe.db, constants.EXPORT_CHUNK
		)
		unbuffered.assert_not_called()

	def test_enqueue_none_or_error_returns_export_to_wait_head(self):
		self.bound.return_value = constants.SYNC_ROWS_MAX + 1
		for user, export_id, failure in zip(USERS[:2], EXPORT_IDS[:2], (None, RuntimeError), strict=True):
			with self.subTest(failure=failure):
				self.session.user = user
				self.gate = _gate(self.company)
				self.enqueue.return_value = None
				self.enqueue.side_effect = failure
				self.assertTrue(self._export()["ok"])
				self.enqueue.assert_called_with(
					"jarvis.payment_calendar.v2.export_job.run_export",
					queue="long",
					timeout=constants.EXPORT_TIMEOUT_S,
					job_id=f"{export_id}:1",
					deduplicate=True,
					enqueue_after_commit=False,
					user=user,
					export_id=export_id,
					args=json.loads(
						self._cache.execute_command("HGET", keys.export_status_key(export_id), "args")
					),
					attempt=1,
				)
				self.assertEqual(
					self._cache.execute_command("LINDEX", keys.export_wait_key(), 0), export_id.encode()
				)
				self.assertIsNone(self._cache.execute_command("GET", keys.export_site_slot_keys()[0]))
				self.assertEqual(self._status(export_id)["data"]["state"], "queued")
				self._cache.execute_command("LPOP", keys.export_wait_key())

	def test_maintenance_parks_a_newly_admitted_export_without_enqueueing(self):
		self.bound.return_value = constants.SYNC_ROWS_MAX + 1
		export_id = EXPORT_IDS[0]
		with patch.object(switches, "maintenance_on", return_value=True):
			self.assertTrue(self._export()["ok"])
		self.enqueue.assert_not_called()
		metrics.metrics_line.assert_any_call("export", self.company, outcome="parked", reason="maintenance")
		# Read Redis directly: `export_status` (whitelisted) calls `kick`, which would itself restart it.
		self.assertEqual(
			self._cache.execute_command("HGET", keys.export_status_key(export_id), "state"), b"queued"
		)
		self.assertEqual(self._cache.execute_command("LINDEX", keys.export_wait_key(), 0), export_id.encode())
		self.assertIsNone(self._cache.execute_command("GET", keys.export_site_slot_keys()[0]))
		# Marked like a yielded export: the wait expiry (EXPORT_WAIT_MAX_S) must not take it during the deploy.
		record = export_job._record(export_id)
		self.assertEqual(record["yield"], "maintenance")
		self.assertFalse(export_job._wait_expired({**record, "queued_at": "2000-01-01T00:00:00"}))
		with patch.object(switches, "maintenance_on", return_value=False):
			export_job.dispatch_next()
		self.enqueue.assert_called_once()
		self.assertEqual(self.enqueue.call_args.kwargs["export_id"], export_id)
		self.assertEqual(self.enqueue.call_args.kwargs["attempt"], 2)

	def test_enqueue_error_keeps_slot_of_started_run(self):
		self.bound.return_value = constants.SYNC_ROWS_MAX + 1
		export_id = EXPORT_IDS[0]

		def start_then_fail(*args, **kwargs):
			self._cache.execute_command("HSET", keys.export_status_key(export_id), "state", "running")
			raise RuntimeError

		self.enqueue.side_effect = start_then_fail
		self.assertTrue(self._export()["ok"])
		self.assertEqual(self._status(export_id)["data"]["state"], "running")
		slot = keys.export_site_slot_keys()[0]
		self.assertEqual(self._cache.execute_command("GET", slot), export_id.encode())
		self.assertEqual(self._cache.execute_command("LLEN", keys.export_wait_key()), 0)

	def _export(self):
		frappe.local.response.clear()
		frappe.local.pcal_v2_csv = None
		return api_v2.export_list(company=self.company, **SELECTED)

	def _status(self, export_id):
		return api_v2.get_export_status(export_id)

	def _assert_no_csv(self):
		self.assertNotIn("result", frappe.response)
		self.assertNotIn("type", frappe.response)
		self.assertIsNone(frappe.local.pcal_v2_csv)

	def _csv_row(self):
		return list(csv.reader(StringIO(frappe.response.result.decode("utf-8-sig"))))[1]


class TestExportLedger(V2ApiCase, TestCase):
	def setUp(self):
		super().setUp()
		require_calendar_test_site()
		self.enterContext(freeze_site_time(CLOCK, export, index_state, writer, item))
		self.addCleanup(self.assert_user_restored)
		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		for module in (formats, sql_hints, snapshot):
			module.clear()
			self.addCleanup(module.clear)
		_clear_export_keys(("Administrator",))
		self.addCleanup(_clear_export_keys, ("Administrator",))
		self.enterContext(patch_local("response", frappe._dict()))
		self.enterContext(patch_local("pcal_v2_csv", None))
		self.enterContext(patch.object(api_v2, "refresh_actor_access"))
		self.enterContext(patch.object(metrics, "flush_alerts"))
		self.enterContext(patch.object(export, "make_access_log"))
		self.enterContext(patch.object(pcal_gate, "entry", side_effect=_gate))
		self.enterContext(patch.object(pcal_gate, "unrestricted", return_value=(True, [])))
		self.enterContext(patch.object(masks, "hidden_map", return_value={}))

	def test_fixture_imports_resolve(self):
		self.assertTrue(issubclass(ListFixtures, V2Fixtures))
		self.assertTrue(issubclass(MaskFixtures, V2Fixtures))

	def test_k44_not_in_file(self):
		fixture = ListFixtures(f"_JPC2_{uuid4().hex[:10]}")
		self.addCleanup(fixture.clean_lists)
		fixture.open_build()
		cases = fixture.k48_invoices(side="Payable")
		result = api_v2.export_list(fixture.company, "day", "payable", "posting", str(fixture.today))
		self.assertTrue(result["ok"], result)
		rows = csv.reader(StringIO(frappe.response.result.decode("utf-8-sig")))
		next(rows)
		self.assertEqual(
			{row[0] for row in rows}, {cases[key].name for key in ("other_company", "null", "empty")}
		)

	def test_payroll_target_exports_with_invoice_export_permission(self):
		fixture = MaskFixtures(f"_JPC2_{uuid4().hex[:10]}")
		self.addCleanup(fixture.cleanup)
		payroll = fixture.payroll_target(BUILD)
		if current_major() == "16":
			self.assertFalse(frappe.db.exists("Payment Ledger Entry", {"voucher_no": payroll.target.name}))
			voucher = payroll.target
		else:
			voucher = payroll.accrual
		doctype = voucher.doctype
		self.assertEqual({row["voucher_type"] for row in payroll.items if row["kind"] == "due"}, {doctype})
		state = SimpleNamespace(build_version=BUILD)
		snap = open_reads.OpenSnapshot(
			fixture.company,
			state,
			None,
			fixture.today,
			updating=updating.UpdatingSet(frozenset(), frozenset(), None, False),
		)
		with (
			patch.object(snapshot, "stamp", return_value=(1, BUILD, CLOCK)),
			patch.object(open_reads, "snapshot", return_value=snap),
			patch.object(
				frappe.permissions, "can_export", side_effect=lambda name: name != doctype
			) as can_export,
			patch.object(frappe.db, "rollback"),
		):
			result = api_v2.export_list(fixture.company, "overdue_and_today", "payable")
		self.assertTrue(result["ok"], result)
		can_export.assert_called_once_with(PI)
		rows = csv.reader(StringIO(frappe.response.result.decode("utf-8-sig")))
		next(rows)
		self.assertIn([voucher.name, doctype], [row[:2] for row in rows])


class TestInlineLedgerExport(V2ApiCase, TestCase):
	def test_shared_export_uses_invoice_export_permission_for_claim(self):
		from jarvis.tests.pcal_v2_hr_fixtures import employee, expense_claim_for
		from jarvis.tests.test_pcal_v2_index_oracle import _first_fill, _wipe

		require_calendar_test_site()
		self.enterContext(patch.object(frappe, "enqueue", return_value="job"))
		self.enterContext(patch.object(metrics, "flush_alerts"))
		self.addCleanup(frappe.set_user, self._pcal_actor)
		frappe.set_user("Administrator")
		fx = MaskFixtures(f"_JPC2_hrcsv{uuid4().hex[:8]}")
		self.addCleanup(self.clean_company, fx, _wipe)
		claim = expense_claim_for(fx, employee(fx), 100)
		frappe.db.commit()
		_first_fill(fx.company)

		role = fx._next_name("PIExport")
		frappe.get_doc(doctype="Role", role_name=role).insert(ignore_permissions=True)
		owned = [("Role", role)]
		self.addCleanup(self.clean_permissions, owned)
		before = set(frappe.get_all("Custom DocPerm", filters={"parent": PI}, pluck="name"))
		try:
			frappe.permissions.setup_custom_perms(PI)
			frappe.get_doc(
				doctype="Custom DocPerm",
				parent=PI,
				role=role,
				permlevel=0,
				read=1,
				export=1,
			).insert(ignore_permissions=True)
		finally:
			after = set(frappe.get_all("Custom DocPerm", filters={"parent": PI}, pluck="name"))
			owned.extend(("Custom DocPerm", name) for name in after - before)
		frappe.clear_cache(doctype=PI)
		user = fx.mask_user("Accounts User", role)
		owned.append(("User", user))
		self.addCleanup(_clear_export_keys, (user,))
		frappe.set_user(user)
		self.assertFalse(pcal_gate._role_read("Expense Claim"))
		self.assertTrue(frappe.permissions.can_export(PI))
		self.assertFalse(frappe.permissions.can_export("Expense Claim"))

		with (
			patch_local("response", frappe._dict()),
			patch_local("pcal_v2_csv", None),
			patch.object(export, "make_access_log"),
		):
			result = api_v2.export_list(fx.company, "open_bucket", "payable", bucket="this_month")
			if (result.get("data") or {}).get("mode") == "background":
				self.addCleanup(frappe.cache.delete, keys.export_status_key(result["data"]["export_id"]))
			self.assertTrue(result["ok"], result)
			self.assertEqual(frappe.response.get("type"), "csv", result)
			_, row = csv.reader(StringIO(frappe.response.result.decode("utf-8-sig")))
			self.assertEqual(row[:2], [claim.name, "Expense Claim"])

	def clean_permissions(self, owned):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		for doctype, name in reversed(owned):
			if doctype == "User":
				if frappe.db.exists(doctype, name):
					frappe.delete_doc(doctype, name, force=True, ignore_permissions=True)
			else:
				frappe.db.delete(doctype, {"name": name})
		frappe.db.commit()

	def clean_company(self, fx, wipe):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		frappe.clear_cache(doctype=PI)
		wipe(fx.company)
		fx.cleanup()
		frappe.db.commit()
