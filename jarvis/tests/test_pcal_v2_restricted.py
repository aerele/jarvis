# PLAN-QUESTION: B12 has no shared key codec in this checkout. Use the existing
# five-field list key and the frozen record width. The date fallback compresses
# blocks of records. Return temporarily_unavailable if that still exceeds the cap.
# PLAN-QUESTION: The API wraps successful data. Replay cached refusals through
# its existing exceptions. If a delivery check drops a row, withhold list totals.

import json
from collections import defaultdict
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from inspect import getsource
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import frappe
from erpnext.stock.doctype.item import item
from redis.exceptions import ConnectionError as RedisConnectionError
from rq.exceptions import InvalidJobOperation

from jarvis.payment_calendar import access, api_v2, lifecycle, pcal_gate, permissions
from jarvis.payment_calendar.open_index import metrics, purge, state, writer
from jarvis.payment_calendar.open_index.constants import DOCTYPE_OPEN_ITEM, SIDES
from jarvis.payment_calendar.open_index.keys import company_prefix
from jarvis.payment_calendar.v2 import (
	constants,
	formats,
	jobs,
	key_records,
	keys,
	masks,
	restricted,
	snapshot,
	sql_hints,
	states,
	updating,
)
from jarvis.payment_calendar.v2.args import Args, validate
from jarvis.payment_calendar.v2.errors import InvalidRequest, TemporarilyUnavailable
from jarvis.payment_calendar.v2.updating import UpdatingSet
from jarvis.tests._frappe_local import patch_local
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_api_case import V2ApiCase
from jarvis.tests.pcal_v2_fixtures import V2Fixtures
from jarvis.tests.pcal_v2_open_fixtures import BUILD, CLOCK, TODAY, freeze_site_time
from jarvis.tests.pcal_v2_restricted_fixtures import RestrictedFixtures


class TestRestrictedReadBatches(TestCase):
	def test_open_items_use_a_per_side_cap_and_keyset(self):
		read = restricted._RestrictedRead.__new__(restricted._RestrictedRead)
		read.snap = SimpleNamespace(company="Company", build_version=BUILD)
		read.rows_read = 0
		rows = [
			frappe._dict(row_id="a", due_date=None),
			frappe._dict(row_id="b", due_date=TODAY),
		]
		queries = []

		def sql(query, params, *, as_dict):
			queries.append((query, dict(params)))
			after = params.get("after_name")
			return rows[:1] if after is None else rows[1:] if after == "a" else []

		with (
			patch_local("db", SimpleNamespace(sql=sql)),
			patch.object(constants, "RESTRICTED_READ_MAX_ROWS", 2),
			patch.object(restricted, "PS_PARENT_CHUNK", 1),
		):
			for side in SIDES:
				self.assertEqual(list(read._open_item_batches(side, None)), [[rows[0]], [rows[1]]])
			self.assertEqual(read.rows_read, 4)
			with patch.object(constants, "RESTRICTED_READ_MAX_ROWS", 1):
				with self.assertRaises(InvalidRequest):
					list(read._open_item_batches("Receivable", None))
		self.assertNotIn("after_name", queries[0][1])
		self.assertIn("due_date IS NULL AND name >", queries[1][0])
		self.assertIn("due_date = %(after_date)s AND name >", queries[2][0])
		self.assertTrue(all(values["batch"] == 1 for _, values in queries))


class TestRestrictedFingerprint(TestCase):
	def setUp(self):
		self.gate = SimpleNamespace(
			actor="user@example.test",
			company="Company",
			masked={},
			status={},
			voucher_doctypes=(),
			ledger_types=(),
		)
		self.enterContext(patch_local("session", SimpleNamespace(user=self.gate.actor)))
		self.enterContext(patch_local("db", SimpleNamespace(get_single_value=lambda *a, **kw: 0)))
		self.enterContext(patch.object(frappe, "get_roles", return_value=[]))
		self.enterContext(patch.object(frappe, "get_hooks", return_value={}))
		self.enterContext(patch.object(access, "gl_dimension_doctypes", return_value=[]))
		self.enterContext(patch.object(restricted, "get_server_script_map", return_value={}))
		self.enterContext(patch.object(restricted, "is_safe_exec_enabled", return_value=True))
		self.enterContext(patch.object(restricted, "has_native_field_masks", return_value=False))
		self.enterContext(patch.object(formats, "settings_fp", return_value="settings"))

	def test_report_link_property_change_invalidates_the_hash(self):
		row = {"doc_type": "Project", "property": "track_changes", "value": "0"}
		self.assert_row_edit_changes_hash("Property Setter", row, "value", "1")

	def test_permission_query_script_edit_invalidates_the_hash(self):
		row = {
			"script_type": "Permission Query",
			"reference_doctype": "Sales Invoice",
			"script": "conditions = '1=1'",
			"modified": "2026-03-01 08:00:00",
		}
		self.assert_row_edit_changes_hash("Server Script", row, "script", "conditions = '1=0'")

	def assert_row_edit_changes_hash(self, table, row, field, value):
		def get_all(doctype, *, filters, **kwargs):
			if doctype != table:
				return []
			for key, condition in filters.items():
				if isinstance(condition, tuple) and condition[0] == "in":
					if row[key] not in condition[1]:
						return []
				elif row[key] != condition:
					return []
			return [dict(row)]

		def fingerprint():
			with patch_local("request_cache", defaultdict(dict)):
				return restricted.fingerprint(self.gate.actor, self.gate.company, self.gate)

		with patch.object(frappe, "get_all", side_effect=get_all):
			before = fingerprint()
			self.assertEqual(fingerprint(), before)
			row[field] = value
			self.assertNotEqual(fingerprint(), before)


class TestRestrictedBuildFence(TestCase):
	def test_job_rejects_gate_from_an_older_build(self):
		company, user = "Company", "actor"
		gate = pcal_gate.Gate(company, user, dict.fromkeys(SIDES, "ok"), {}, False, build_version=BUILD - 1)
		db = SimpleNamespace(rollback=Mock(), sql=Mock(return_value=[(0,)]))
		with (
			patch_local("session", SimpleNamespace(user=user)),
			patch_local("db", db),
			patch.object(frappe, "set_user"),
			patch.object(restricted, "getdate", return_value=TODAY),
			patch.object(restricted, "_failure_key", return_value="failure"),
			patch.object(restricted, "_valid_job_key", return_value=True),
			patch.object(restricted.keys, "restricted_slot_keys", return_value=("slot",)),
			patch.object(restricted.leases, "hold_any", return_value="slot"),
			patch.object(restricted.redis_slots, "release"),
			patch.object(restricted, "refresh_actor_access"),
			patch.object(snapshot, "stamp", return_value=(1, BUILD, CLOCK)),
			patch.object(pcal_gate, "entry", return_value=gate),
			patch.object(pcal_gate, "unrestricted") as routing,
			patch.object(restricted, "_build_result") as read,
			patch.object(restricted, "_store") as store,
			patch.object(restricted.jobs, "read_job_failed") as failure,
			patch.object(metrics, "flush_alerts"),
			patch.object(metrics, "metrics_line"),
		):
			restricted.run(user, company, "get_overview", Args(company=company), "key")
		routing.assert_not_called()
		read.assert_not_called()
		store.assert_not_called()
		self.assertIsInstance(failure.call_args.args[-1], TemporarilyUnavailable)


class TestRestrictedRedis(TestCase):
	def setUp(self):
		require_calendar_test_site()
		self.enterContext(freeze_site_time(CLOCK, restricted))
		original_user = frappe.session.user
		self.addCleanup(frappe.set_user, original_user)
		self.user = f"pcal2-restricted-{uuid4().hex[:12]}@example.com"
		frappe.set_user(self.user)
		self.company = f"_JPC2_{uuid4().hex[:12]}"
		self.slots = keys.restricted_slot_keys()
		frappe.cache.delete(*self.slots)
		self.addCleanup(frappe.cache.delete, *self.slots)
		self.addCleanup(restricted.purge_user, self.user)
		self.gate = pcal_gate.Gate(
			self.company, self.user, dict.fromkeys(SIDES, "ok"), {}, False, build_version=BUILD
		)
		self.args = Args(company=self.company)
		self.real_fingerprint = restricted.fingerprint
		self.fingerprint = self.enterContext(patch.object(restricted, "fingerprint", return_value="proof"))
		self.enterContext(patch.object(formats, "share_precision", return_value=2))
		self.enterContext(patch.object(restricted, "get_job_status", return_value=None))
		self.enqueue = self.enterContext(patch.object(frappe, "enqueue", return_value=object()))
		self.enterContext(patch.object(metrics, "flush_alerts"))
		self.key = restricted._result_key(self.gate, "get_overview", self.args, TODAY)
		self.stamp = self.enterContext(
			patch.object(restricted, "_data_stamp", return_value=[BUILD, 0, CLOCK.isoformat(), "", ""])
		)
		self.read = self.enterContext(
			patch.object(
				restricted, "_build_result", return_value=({"data": {"state": "ready", "job": None}}, None)
			)
		)
		self.enterContext(patch.object(restricted, "_company_currency", return_value="INR"))
		self.actor = self.enterContext(
			patch.object(restricted, "refresh_actor_access", return_value=self.user)
		)
		self.entry = self.enterContext(patch.object(pcal_gate, "entry", return_value=self.gate))
		self.routing = self.enterContext(
			patch.object(pcal_gate, "unrestricted", return_value=(False, ["drift"]))
		)
		self.enterContext(patch.object(snapshot, "stamp", return_value=(1, BUILD, CLOCK)))
		self.enterContext(patch.object(frappe.db, "rollback"))

	def poll(self, args=None, op="get_overview"):
		return restricted.answer(self.gate, op, args or self.args)

	def run_job(self):
		kw = self.enqueue.call_args.kwargs
		# The worker queries the session timeout. Polls use real metadata reads.
		with patch.object(frappe.db, "sql", return_value=[(0,)]):
			restricted.run(*(kw[name] for name in ("user", "company", "op", "args", "key")))

	def test_key_differs_per_month_and_op(self):
		key_for = restricted._result_key
		nov = replace(self.args, ym="2026-11", view="posting")
		dec = replace(nov, ym="2026-12")
		self.assertNotEqual(
			key_for(self.gate, "get_calendar", nov, TODAY), key_for(self.gate, "get_calendar", dec, TODAY)
		)
		self.assertNotEqual(
			key_for(self.gate, "get_calendar", nov, TODAY), key_for(self.gate, "get_list", nov, TODAY)
		)

	def test_compressed_date_keys_read_one_page_across_blocks(self):
		rows = [
			frappe._dict(
				row_kind="invoice", voucher_type="Sales Invoice", voucher_no=f"doc-{i}", term_idx=0, row_id=""
			)
			for i in range(key_records.RECORDS_PER_BLOCK + 5)
		]
		records, offsets = restricted._pack_keys(list(map(key_records.row_key, rows)), compressed=True)
		frappe.cache.set(self.key, "metadata")
		frappe.cache.set(restricted._rows_key(self.key), records)
		self.addCleanup(frappe.cache.delete, self.key, restricted._rows_key(self.key))
		first = 250
		page = restricted._page_keys(self.key, b"metadata", 26, 10, len(rows), offsets)
		self.assertEqual([key[2] for key in page], [row.voucher_no for row in rows[first : first + 10]])

	def test_key_differs_per_user_same_permissions(self):
		other = replace(self.gate, actor="another-actor@example.com")
		self.assertNotEqual(self.key, restricted._result_key(other, "get_overview", self.args, TODAY))

	def test_new_format_misses_the_base_format_and_legacy_results(self):
		self.fingerprint.side_effect = self.real_fingerprint
		base_format = 2
		legacy_fingerprint = access.fingerprint_hash(
			{
				"user": self.user,
				"company": self.company,
				"sides": tuple(sorted(self.gate.status.items())),
				"masked": (),
				"voucher_doctypes": (),
				"policy": {},
				"settings": "settings",
			}
		)
		legacy_key = keys.restricted_key(
			self.company,
			self.user,
			legacy_fingerprint,
			"get_overview",
			self.args.digest(paging=False),
			TODAY.isoformat(),
		)
		with (
			patch.object(restricted, "_permission_data", return_value={}),
			patch.object(formats, "settings_fp", return_value="settings"),
		):
			with (
				patch_local("request_cache", defaultdict(dict)),
				patch.object(constants, "RESTRICTED_FORMAT", base_format),
			):
				base_key = restricted._result_key(self.gate, "get_overview", self.args, TODAY)
			for key in (base_key, legacy_key):
				self.addCleanup(frappe.cache.delete, key)
				frappe.cache.set(
					key,
					json.dumps({"stamp": self.stamp.return_value, "data": {"state": "ready", "job": None}}),
					ex=60,
				)
			with patch_local("request_cache", defaultdict(dict)):
				self.assertEqual(self.poll()["state"], "calculating")
		self.assertEqual(constants.RESTRICTED_FORMAT, base_format + 1)
		self.enqueue.assert_called_once()
		self.assertNotIn(self.enqueue.call_args.kwargs["key"], (base_key, legacy_key))

	def test_midnight_key_changes(self):
		with freeze_site_time(CLOCK + timedelta(days=1)):
			self.poll()
		self.assertNotEqual(self.key, self.enqueue.call_args.kwargs["key"])

	def test_job_reruns_entry_gate(self):
		self.poll()
		self.entry.side_effect = frappe.PermissionError
		self.run_job()
		self.read.assert_not_called()
		self.assertIn(b'"code":"forbidden"', frappe.cache.get(self.key))

	def test_job_refreshes_actor_access_before_gate(self):
		order = Mock()
		order.attach_mock(self.actor, "refresh")
		order.attach_mock(self.entry, "entry")
		order.attach_mock(self.routing, "routing")
		order.attach_mock(self.read, "read")
		self.poll()
		self.run_job()
		self.assertEqual([call[0] for call in order.mock_calls], ["refresh", "entry", "routing", "read"])

	def test_transient_restricted_failure_retries_after_short_backoff(self):
		from rq.timeouts import JobTimeoutException

		failure = restricted._failure_key(self.company, self.key)
		self.addCleanup(frappe.cache.delete, failure, failure + ":count")
		self.poll()
		self.read.side_effect = JobTimeoutException
		with (
			patch.object(metrics, "queue_alert") as alert,
			patch.object(metrics, "metrics_line") as line,
			self.assertRaises(JobTimeoutException),
		):
			self.run_job()
		alert.assert_called_once_with(
			"compute_failed", self.company, "restricted_failed class=JobTimeoutException"
		)
		self.assertEqual(line.call_args.args, ("restricted", self.company))
		self.assertEqual(line.call_args.kwargs["rows"], 0)
		with self.assertRaises(TemporarilyUnavailable):
			self.poll()
		self.enqueue.assert_called_once()
		self.assertGreater(frappe.cache.ttl(failure), 0)
		self.assertLess(frappe.cache.ttl(failure), constants.RESTRICTED_TTL_S)
		frappe.cache.delete(failure)
		self.read.side_effect = None
		self.assertEqual(self.poll()["state"], "calculating")
		self.run_job()
		self.assertEqual(self.poll()["state"], "ready")

	def test_unavailable_routing_does_not_store_a_result_and_releases_slot(self):
		failure = restricted._failure_key(self.company, self.key)
		self.addCleanup(frappe.cache.delete, failure, failure + ":count")
		self.poll()
		unavailable = TemporarilyUnavailable()
		self.routing.side_effect = [unavailable, (False, ["row_scope"])]
		with patch.object(jobs, "read_job_failed", wraps=jobs.read_job_failed) as failed:
			self.run_job()
		failed.assert_called_once_with(self.company, "restricted", failure, unavailable)
		self.assertIsNone(frappe.cache.get(self.key))
		self.assertTrue(all(frappe.cache.get(slot) is None for slot in self.slots))
		self.read.assert_not_called()
		frappe.cache.delete(failure)
		self.assertEqual(self.poll()["state"], "calculating")
		self.assertEqual(self.enqueue.call_count, 2)
		self.run_job()
		self.assertEqual(self.poll()["state"], "ready")

	def test_restricted_run_logs_route_reasons(self):
		self.poll()
		with patch.object(metrics, "metrics_line") as line:
			self.run_job()
		self.assertEqual(line.call_args.args, ("restricted", self.company))
		self.assertEqual(line.call_args.kwargs.get("route_reasons"), ["drift"])

	def test_restricted_page_requests_explicit_primary_index(self):
		read = Mock()
		read.args.view = "due"
		read.query.return_value = "SELECT 1", {}
		selected = (("due", "Journal Entry", "voucher", 1, "row"),)
		with patch.object(frappe.db, "sql", return_value=[]):
			self.assertEqual(restricted._find_page_rows(read, selected), [])
		read.query.assert_called_once_with(keys=selected, index="PRIMARY")

	def test_slots_queue_not_refuse(self):
		for slot in self.slots:
			frappe.cache.set(slot, "other")
		result = self.poll()
		self.assertEqual(result["state"], "calculating")
		self.assertTrue(result["job"]["queued"])
		self.enqueue.assert_not_called()

	def test_admit_keeps_calendar_queued_if_finished_job_disappears(self):
		args = replace(self.args, ym="2026-11", view="posting")
		key = restricted._result_key(self.gate, "get_calendar", args, TODAY)
		self.enqueue.side_effect = [InvalidJobOperation, None]
		with patch.object(restricted, "get_job_status", return_value="finished"):
			job = restricted._admit(self.gate, "get_calendar", args, key)
		self.assertEqual(self.enqueue.call_count, 2)
		self.assertEqual(
			job,
			{"progress": None, "queued": True, "retry_after_ms": constants.RETRY_AFTER_MS["queued"]},
		)

	def test_slots_redis_down_unavailable(self):
		with patch.object(restricted.leases, "hold_any", side_effect=RedisConnectionError):
			with self.assertRaises(TemporarilyUnavailable):
				self.poll()
		self.enqueue.assert_not_called()

	def test_job_runs_as_user_on_retry(self):
		self.poll()
		self.read.side_effect = [frappe.QueryDeadlockError, self.read.return_value]
		with patch.object(frappe, "set_user", wraps=frappe.set_user) as switch:
			with self.assertRaises(frappe.QueryDeadlockError):
				self.run_job()
			self.run_job()
		self.assertEqual([call.args for call in switch.call_args_list], [(self.user,)] * 4)
		self.assertEqual(frappe.session.user, self.user)
		self.assertEqual(self.poll()["state"], "ready")

	def test_purge_user_by_index_no_scan(self):
		self.poll()
		self.run_job()
		with (
			patch.object(frappe.cache, "scan_iter", side_effect=AssertionError),
			patch.object(restricted, "purge_user", wraps=restricted.purge_user) as purge_user,
		):
			lifecycle._purge_cache(self.user)
		purge_user.assert_called_once_with(self.user)
		self.assertIsNone(frappe.cache.get(self.key))
		self.assertFalse(frappe.cache.execute_command("EXISTS", keys.restricted_index_key(self.user)))

	def test_index_set_has_ttl_after_store(self):
		self.poll()
		self.run_job()
		index = keys.restricted_index_key(self.user)
		self.assertIn(self.key.encode(), frappe.cache.execute_command("SMEMBERS", index))
		self.assertGreater(frappe.cache.ttl(index), 0)
		self.assertLessEqual(frappe.cache.ttl(index), constants.RESTRICTED_TTL_S)

	def test_restricted_keys_removed_by_company_purge(self):
		self.poll()
		self.run_job()
		self.assertTrue(self.key.startswith(company_prefix(self.company) + ":"))
		purge.purge_redis(self.company)
		self.assertIsNone(frappe.cache.get(self.key))

	def test_paging_reuses_one_job(self):
		args = validate("get_list", company=self.company, kind="adjustments", side="receivable")
		self.poll(replace(args, page_size=1), "get_list")
		first = self.enqueue.call_args.kwargs
		with patch.object(restricted, "get_job_status", return_value="queued"):
			for page in range(2, 4):
				self.poll(replace(args, page_size=page, cursor=f"page-{page}"), "get_list")
		self.enqueue.assert_called_once()
		self.assertEqual(first["key"], restricted._result_key(self.gate, "get_list", args, TODAY))
		self.assertIsNone(first["args"]["cursor"])

	def test_older_stamp_same_build_refreshing_one_job(self):
		self.poll()
		self.run_job()
		self.assertEqual(self.poll()["state"], "ready")
		self.enqueue.reset_mock()
		self.stamp.return_value = [BUILD, 0, (CLOCK + timedelta(minutes=1)).isoformat(), "", ""]
		self.assertEqual(self.poll()["state"], "refreshing")
		with patch.object(restricted, "get_job_status", return_value="queued"):
			self.assertEqual(self.poll()["state"], "refreshing")
		self.enqueue.assert_called_once()

	def test_restricted_backoff_serves_older_as_refreshing(self):
		stored = {"state": "ready", "job": None, "total": "118.00"}
		self.read.return_value = {"data": stored}, None
		self.poll()
		self.run_job()
		failure = restricted._failure_key(self.company, self.key)
		self.addCleanup(frappe.cache.delete, failure)
		frappe.cache.set(failure, "1", ex=60)
		self.stamp.return_value = [BUILD, 0, (CLOCK + timedelta(minutes=1)).isoformat(), "", ""]
		self.enqueue.reset_mock()
		self.assertEqual(self.poll(), {**stored, "state": "refreshing"})
		self.enqueue.assert_not_called()

	def test_restricted_backoff_keeps_calculating_job_hint(self):
		args = replace(self.args, ym="2026-12", view="due")
		job = {"progress": 25, "queued": False, "retry_after_ms": 2000}
		stored = {"state": "calculating", "job": job, "month": None, "days": None, "is_empty": None}
		self.read.return_value = {"data": stored}, None
		self.poll(args, "get_calendar")
		self.run_job()
		key = restricted._result_key(self.gate, "get_calendar", args, TODAY)
		failure = restricted._failure_key(self.company, key)
		self.addCleanup(frappe.cache.delete, failure)
		frappe.cache.set(failure, "1", ex=60)
		self.stamp.return_value = [BUILD, 0, (CLOCK + timedelta(minutes=1)).isoformat(), "", ""]
		self.enqueue.reset_mock()
		self.assertEqual(self.poll(args, "get_calendar"), stored)
		self.enqueue.assert_not_called()

	def test_slot_expired_in_queue_reclaimed_by_job(self):
		self.poll()
		frappe.cache.delete(*self.slots)

		def read(*args):
			self.assertEqual(
				[owner for slot in self.slots if (owner := frappe.cache.get(slot)) is not None],
				[restricted._slot_token(self.key).encode()],
			)
			return self.read.return_value

		self.read.side_effect = read
		self.run_job()
		self.assertEqual(self.poll()["state"], "ready")
		self.assertFalse(frappe.cache.execute_command("EXISTS", *self.slots))

	def test_job_without_slot_ends_and_next_poll_readmits(self):
		self.poll()
		for slot in self.slots:
			frappe.cache.set(slot, "other")
		self.run_job()
		self.read.assert_not_called()
		frappe.cache.delete(self.slots[0])
		self.poll()
		self.assertEqual(self.enqueue.call_count, 2)


class TestRestrictedRowGates(TestCase):
	def setUp(self):
		self.real_visible = pcal_gate.visible
		self.company = "_JPC2_restricted_rows"
		self.gate = pcal_gate.Gate(self.company, frappe.session.user, dict.fromkeys(SIDES, "ok"), {}, False)
		self.visible = self.enterContext(
			patch.object(pcal_gate, "visible", side_effect=lambda _, names, **kw: (set(names), False))
		)

	def row(self, **fields):
		return frappe._dict(
			{
				"voucher_type": "Sales Invoice",
				"voucher_no": "booked",
				"party_type": "Customer",
				"party": "party",
				**fields,
			}
		)

	def test_customer_has_permission_hook(self):
		row = self.row()
		self.visible.side_effect = [(set(["booked"]), False), (set(), False)]
		self.assertEqual(
			restricted.visible_rows(self.company, "Receivable", [row], None, voucher_doctypes=()), ([], False)
		)
		self.assertEqual(
			[call.args[0] for call in self.visible.call_args_list], ["Sales Invoice", "Customer"]
		)

	def test_select_only_journal_entry_is_removed_before_party_queries(self):
		self.visible.side_effect = self.real_visible
		row = self.row(voucher_type="Journal Entry", voucher_no="journal", party_type="Supplier")

		def has_permission(doctype, ptype, **kw):
			return doctype != "Journal Entry" or ptype == "select"

		with (
			patch.object(frappe, "has_permission", side_effect=has_permission),
			patch.object(permissions, "visible_names", side_effect=lambda _, names: set(names)) as names,
		):
			self.assertEqual(
				restricted.visible_rows(self.company, "Payable", [row], None, voucher_doctypes=()), ([], True)
			)
		names.assert_not_called()

	def test_one_shared_je(self):
		shared = self.row(voucher_type="Journal Entry", voucher_no="shared")
		private = self.row(voucher_type="Journal Entry", voucher_no="private")
		self.visible.side_effect = lambda _, names, **kw: (set(names) - {"private"}, False)
		self.assertEqual(
			restricted.visible_rows(self.company, "Receivable", [shared, private], None, voucher_doctypes=()),
			([shared], False),
		)

	def test_invoice_gate_uses_frappe_get_list(self):
		self.visible.side_effect = self.real_visible
		with (
			patch.object(frappe, "has_permission", return_value=True),
			patch.object(permissions, "effective_hooks", return_value={}),
			patch.object(frappe, "get_list", return_value=[]) as query_gate,
		):
			self.assertEqual(
				restricted.visible_rows(self.company, "Receivable", [self.row()], None, voucher_doctypes=()),
				([], False),
			)
		query_gate.assert_called_once_with(
			"Sales Invoice", filters={"name": ["in", ["booked"]]}, pluck="name", limit_page_length=0
		)

	def test_gate_error_partial(self):
		self.visible.side_effect = self.real_visible
		row = self.row()
		broken = self.row(voucher_type="Journal Entry", voucher_no="journal")
		read = restricted._RestrictedRead.__new__(restricted._RestrictedRead)
		read.gate = self.gate
		read.sales_scope = None, False
		read.access = {"receivable": {"status": "ok"}}

		def visible_names(doctype, names):
			if doctype == "Journal Entry":
				raise RuntimeError("row gate failed")
			return set(names)

		with (
			patch.object(frappe, "has_permission", return_value=True),
			patch.object(frappe, "logger"),
			patch.object(permissions, "visible_names", side_effect=visible_names),
		):
			self.assertEqual(read._filter_batch("Receivable", [row, broken]), [row])
			self.assertEqual(read.access["receivable"]["status"], "partial")
			with self.assertRaises(TemporarilyUnavailable):
				restricted.visible_rows(
					self.company,
					"Receivable",
					[row, broken],
					None,
					voucher_doctypes=(),
					raise_on_failure=True,
				)

	def test_gate_failure_uses_propagation_helper(self):
		self.enterContext(patch.object(frappe, "logger"))
		error = ValueError()
		with patch.object(pcal_gate, "_must_propagate", return_value=True):
			with self.assertRaises(ValueError) as raised:
				pcal_gate._gate_failed(error, raise_on_failure=False)
		self.assertIs(raised.exception, error)

		with patch.object(pcal_gate, "_must_propagate", return_value=False):
			self.assertEqual(pcal_gate._gate_failed(error, raise_on_failure=False), (set(), True))

		self.assertEqual(
			[
				line
				for line in getsource(pcal_gate).splitlines()
				if "guard." in line and not line.startswith(("import ", "from "))
			],
			[line for line in getsource(pcal_gate._must_propagate).splitlines() if "guard." in line],
		)

	def test_sales_person_rule_erpnext_both_majors(self):
		by_customer = self.row(voucher_no="another")
		by_invoice = self.row(party="another")
		payment = self.row(
			voucher_type="Payment Entry", voucher_no="payment", party="another", against_voucher_no="booked"
		)
		outside = self.row(voucher_no="outside", party="another")
		scope = restricted.SalesPersonScope(frozenset({"party"}), frozenset({"booked"}))
		self.assertIn(int(frappe.__version__.split(".")[0]), (15, 16))
		self.assertEqual(
			restricted.visible_rows(
				self.company,
				"Receivable",
				[by_customer, by_invoice, payment, outside],
				scope,
				voucher_doctypes=(),
			),
			([by_customer, by_invoice, payment], False),
		)

	def test_sales_person_rule_on_export_and_candidates(self):
		row = self.row()
		skipped = self.row(
			voucher_type="Journal Entry", voucher_no="hidden", party="outside", against_voucher_no=""
		)
		scope = restricted.SalesPersonScope(frozenset({"party"}), frozenset())
		gated, _ = restricted.visible_rows(
			self.company, "Receivable", [row, skipped], scope, voucher_doctypes=()
		)
		self.assertEqual(gated, [row])
		self.assertEqual(
			masks.candidates(self.company, "Receivable", masks.VisibleRows("open", gated), BUILD, self.gate),
			frozenset({"Sales Invoice"}),
		)

	def test_sales_person_empty_permitted_list_matches_nothing(self):
		with (
			patch.object(
				restricted,
				"get_user_permissions",
				return_value={"Sales Person": [{"doc": "only", "applicable_for": "Project"}]},
			),
			patch.object(frappe.db, "sql", return_value=[]) as sql,
		):
			scope = restricted.sales_person_scope(self.gate.actor)
		self.assertIsNotNone(scope)
		self.assertEqual(
			restricted.visible_rows(self.company, "Receivable", [self.row()], scope, voucher_doctypes=()),
			([], False),
		)
		for call in sql.call_args_list:
			self.assertEqual(call.args[1][-1], ("",))

	def test_sales_person_party_match_needs_customer_party_type(self):
		scope = restricted.SalesPersonScope(frozenset({"party"}), frozenset())
		self.assertEqual(
			restricted.visible_rows(
				self.company, "Receivable", [self.row(party_type="Supplier")], scope, voucher_doctypes=()
			),
			([], False),
		)

	def test_masks_candidates_after_gates(self):
		self.visible.side_effect = lambda _, names, **kwargs: (set(names) - {"booked"}, False)
		rows, _ = restricted.visible_rows(self.company, "Receivable", [self.row()], None, voucher_doctypes=())
		self.assertEqual(
			masks.candidates(self.company, "Receivable", masks.VisibleRows("open", rows), BUILD, self.gate),
			frozenset(),
		)


class TestRestrictedLedger(V2ApiCase, TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()
		cls.enterClassContext(freeze_site_time(CLOCK, restricted, state, writer, item))
		cls.addClassCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		cls.fx = RestrictedFixtures(f"_JPC2_{uuid4().hex[:10]}")
		cls.addClassCleanup(cls.fx.clean_restricted)
		cls.fx.restricted_build()
		# The API rolls back the transaction when a read fails. Keep the class data across cases.
		frappe.db.commit()

	def setUp(self):
		super().setUp()
		self.company = self.fx.company
		self.addCleanup(self.clean_case)
		for module in (formats, sql_hints, snapshot):
			module.clear()
			self.addCleanup(module.clear)
		self.user = self.fx.mask_user()
		self.addCleanup(self.assert_user_restored)
		self.addCleanup(restricted.purge_user, self.user)
		frappe.cache.delete(*keys.restricted_slot_keys())
		self.addCleanup(frappe.cache.delete, *keys.restricted_slot_keys())
		self.enterContext(patch.object(metrics, "flush_alerts"))
		self.enterContext(patch.object(snapshot, "isolation_ok", return_value=True))
		self.enterContext(patch.object(restricted, "get_job_status", return_value=None))
		self.enterContext(
			patch(
				"jarvis.payment_calendar.v2.updating.resolved",
				return_value=UpdatingSet(frozenset(), frozenset(), None, False),
			)
		)
		self.enqueue = self.enterContext(patch.object(frappe, "enqueue"))
		self.enterContext(patch.object(pcal_gate, "unrestricted", return_value=(False, ["user_permission"])))

	def clean_case(self):
		frappe.db.rollback()
		self.fx.clear_mask_caches()

	def test_fixture_imports_resolve(self):
		self.assertIsInstance(self.fx, V2Fixtures)

	def _job(self):
		kw = self.enqueue.call_args.kwargs
		self.assertEqual(self.enqueue.call_args.args[0], jobs.RESTRICTED_METHOD)
		with (
			patch.object(frappe.db, "rollback"),
			patch_local("request_cache", defaultdict(dict)),
		):
			restricted.run(*(kw[name] for name in ("user", "company", "op", "args", "key")))

	def _poll(self, method, *args, **kwargs):
		with (
			self.fx.as_mask_user(self.user),
			patch_local("request_cache", defaultdict(dict)),
		):
			response = method(self.company, *args, **kwargs)
		self.assertTrue(response["ok"], response)
		return response["data"]

	def _overview(self):
		return self._poll(api_v2.get_overview)

	def _list(self, **kwargs):
		return self._poll(api_v2.get_list, "open_bucket", "receivable", bucket="this_month", **kwargs)

	def _fingerprint(self):
		with (
			self.fx.as_mask_user(self.user),
			patch_local("request_cache", defaultdict(dict)),
		):
			gate = pcal_gate.entry(self.company)
			return restricted.fingerprint(self.user, self.company, gate)

	def test_restricted_end_to_end_through_get_overview(self):
		self.fx.indexed_invoice("25")
		self.assertEqual(self._overview()["state"], "calculating")
		self._job()
		result = self._overview()
		self.assertEqual(result["state"], "ready")
		self.assertEqual(Decimal(result["outstanding"]["receivable"]["total"]["amount"]), Decimal("25"))

	def test_restricted_pending_overview_rechecks_after_updating_resolves(self):
		self.fx.indexed_invoice("25")
		self.addCleanup(frappe.cache.delete, keys.updating_key(self.company, BUILD))
		with (
			patch.object(updating, "resolved", return_value=None),
			patch.object(updating, "inline", return_value=None),
			patch.object(states, "get_job_status", return_value="queued"),
			patch.object(jobs, "enqueue_updating", return_value="update-job") as enqueue,
		):
			self.assertEqual(self._overview()["state"], "calculating")
			self._job()
			enqueue.assert_called_once_with(self.company, BUILD)
			self.assertEqual(self._overview()["state"], "preparing")
		result = UpdatingSet(frozenset(), frozenset(), None, False)
		with patch.object(updating, "_scan_in_transaction", return_value=(b'{"rows":[]}', False)):
			updating.resolve(self.company, BUILD)
		with patch.object(updating, "resolved", return_value=result):
			self.assertEqual(self._overview()["state"], "calculating")
			self._job()
			self.assertEqual(self._overview()["state"], "ready")

	def test_restricted_book_source_stops_at_row_cap(self):
		self.fx.invoice(terms=0)
		self.fx.invoice(terms=0)
		with patch.object(constants, "RESTRICTED_READ_MAX_ROWS", 1):
			book = ("month", "receivable", "posting", None, TODAY.strftime("%Y-%m"))
			self.assert_restricted_read_refused(api_v2.get_list, *book)

	def test_restricted_open_source_stops_at_row_cap(self):
		self.fx.indexed_invoice("25")
		self.fx.indexed_invoice("15")
		with patch.object(constants, "RESTRICTED_READ_MAX_ROWS", 1):
			self.assert_restricted_read_refused(api_v2.get_overview)

	def test_restricted_open_list_at_cap_reads_each_batch_once(self):
		first = self.fx.indexed_invoice("25")
		self.fx.indexed_invoice("15")
		with (
			patch.object(constants, "RESTRICTED_READ_MAX_ROWS", 2),
			patch.object(restricted, "PS_PARENT_CHUNK", 1),
			patch.object(restricted, "visible_rows", wraps=restricted.visible_rows) as visible,
		):
			self.assertEqual(self._list(page_size=1)["state"], "calculating")
			self._job()
		visible_row_counts = [len(call.args[2]) for call in visible.call_args_list if call.args[2]]
		self.assertEqual(visible_row_counts, [1, 1])
		result = self._list(page_size=1)
		self.assertEqual(result["state"], "ready")
		self.assertEqual(result["rows"][0]["voucher_no"], first.name)
		self.assertEqual(Decimal(result["list_total"]["outstanding"]), Decimal("40"))

	def test_restricted_book_and_open_reads_have_separate_caps(self):
		self.fx.indexed_invoice("25")
		self.fx.indexed_invoice("15")
		with patch.object(constants, "RESTRICTED_READ_MAX_ROWS", 2):
			book = ("month", "receivable", "posting", None, TODAY.strftime("%Y-%m"))
			self.assertEqual(self._poll(api_v2.get_list, *book)["state"], "calculating")
			self._job()
			result = self._poll(api_v2.get_list, *book)
		self.assertEqual(result["counts"]["receivable"], 2)

	def test_restricted_due_book_reuses_open_item_at_cap(self):
		row = self.fx.open_item(
			"due", doctype="Journal Entry", kind="due", party=self.fx.customer, amount_company=35
		)
		frappe.get_doc(doctype=DOCTYPE_OPEN_ITEM, **row).db_insert()
		book = ("month", "receivable", "due", None, TODAY.strftime("%Y-%m"))
		with (
			patch.object(constants, "RESTRICTED_READ_MAX_ROWS", 1),
			patch.object(pcal_gate, "visible", side_effect=lambda _, names, **kw: (set(names), False)),
		):
			self.assertEqual(self._poll(api_v2.get_list, *book)["state"], "calculating")
			self._job()
			result = self._poll(api_v2.get_list, *book)
		self.assertEqual(result["rows"][0]["voucher_no"], row["voucher_no"])
		self.assertEqual(Decimal(result["list_total"]["total"]), Decimal("35"))

	def assert_restricted_read_refused(self, op, *args):
		self.assertEqual(self._poll(op, *args)["state"], "calculating")
		self._job()
		with self.fx.as_mask_user(self.user):
			answer = op(self.company, *args)
		self.assertEqual(answer.get("code"), "invalid_request")
		self.assertFalse(answer["retryable"])

	def test_restricted_end_to_end_through_get_list(self):
		invoice = self.fx.indexed_invoice("25")
		self.fx.indexed_invoice("15")
		self.assertEqual(self._list(page_size=1)["state"], "calculating")
		self._job()
		first = self._list(page_size=1)
		self.assertEqual(first["rows"][0]["voucher_no"], invoice.name)
		self.assertEqual(Decimal(first["rows"][0]["company"]["total"]), Decimal("25"))
		second = self._list(page_size=1, cursor=first["next_cursor"])
		self.assertNotEqual(first["rows"][0]["voucher_no"], second["rows"][0]["voucher_no"])
		self.assertEqual(self.enqueue.call_count, 1)

	def test_totals_equal_visible_rows(self):
		invoice = self.fx.indexed_invoice("25")
		self.fx.indexed_invoice("98")
		with patch.object(
			permissions,
			"visible_names",
			side_effect=lambda dt, names: (
				set(names) & {invoice.name} if dt == invoice.doctype else set(names)
			),
		):
			self._overview()
			self._job()
			overview = self._overview()
			self._list()
			self._job()
			page = self._list()
		value = sum(Decimal(row["company"]["outstanding"]) for row in page["rows"])
		self.assertEqual(Decimal(overview["outstanding"]["receivable"]["total"]["amount"]), value)
		self.assertEqual(value, Decimal("25"))

	def test_permission_query_server_script_on_si(self):
		self.fx.indexed_invoice("25")
		script = frappe.get_doc(
			doctype="Server Script",
			name=self.fx._next_name("RejectRow"),
			script_type="Permission Query",
			reference_doctype="Sales Invoice",
			script=f"if user == {self.user!r}:\n    conditions = '1 = 0'",
		).insert(ignore_permissions=True)
		script_map = {"permission_query": {"Sales Invoice": script.name}}
		with (
			patch("frappe.utils.safe_exec.is_safe_exec_enabled", return_value=True),
			patch("frappe.model.db_query.get_server_script_map", return_value=script_map),
			patch(
				"frappe.core.doctype.server_script.server_script_utils.get_server_script_map",
				return_value=script_map,
			),
			patch.object(restricted, "get_server_script_map", return_value=script_map),
		):
			self._overview()
			self._job()
			result = self._overview()
		self.assertEqual(Decimal(result["outstanding"]["receivable"]["total"]["amount"]), Decimal(0))

	def test_territory_user_permission(self):
		invoice = self.fx.indexed_invoice("25")
		other = self.fx._make_party("Customer", "OtherTerritory")
		root = frappe.db.get_value("Territory", {"is_group": 1}, "name")
		territory = frappe.get_doc(
			doctype="Territory", territory_name=self.fx._next_name("Territory"), parent_territory=root
		).insert(ignore_permissions=True)
		frappe.db.set_value("Customer", other, "territory", territory.name)
		self.fx.indexed_invoice("98", customer=other)
		self.fx.permit(self.user, "Territory", frappe.db.get_value("Customer", invoice.customer, "territory"))
		self._overview()
		self._job()
		visible = self._overview()["outstanding"]["receivable"]["total"]
		self.assertEqual(Decimal(visible["amount"]), Decimal("25"))
		self.assertEqual(visible["count"], 1)

	def test_restricted_calendar_totals_equal_visible_posting_rows(self):
		invoice = self.fx.indexed_invoice("25")
		self.fx.indexed_invoice("98")

		def visible(doctype, names, **kw):
			return set(names) & {invoice.name} if doctype == invoice.doctype else set(names), False

		with patch.object(pcal_gate, "visible", side_effect=visible):
			self.assertEqual(self._poll(api_v2.get_calendar, "posting", "2026-12")["state"], "calculating")
			self._job()
			month = self._poll(api_v2.get_calendar, "posting", "2026-12")["month"]["receivable"]
		self.assertEqual(Decimal(month["total"]), Decimal("25"))
		self.assertEqual(month["count"], 1)

	def test_masked_posting_membership_covers_an_empty_month(self):
		self.fx.indexed_invoice("25")
		self.fx.hide_field("Sales Invoice", "posting_date")
		self.assertEqual(self._poll(api_v2.get_calendar, "posting", "2027-01")["state"], "calculating")
		self._job()
		month = self._poll(api_v2.get_calendar, "posting", "2027-01")["month"]["receivable"]
		self.assertIsNone(month["count"])

	def test_permission_revoke_no_stale_cache(self):
		self.fx.indexed_invoice("25")
		other = self.fx._make_party("Customer", "OtherPermission")
		permission = self.fx.permit(self.user, "Customer", self.fx.customer)
		self._overview()
		self._job()
		ready = self._overview()
		self.assertEqual(Decimal(ready["outstanding"]["receivable"]["total"]["amount"]), Decimal("25"))
		frappe.db.set_value("User Permission", permission.name, "for_value", other)
		self.assertEqual(self._overview()["state"], "calculating")
		self._job()
		ready = self._overview()
		self.assertEqual(Decimal(ready["outstanding"]["receivable"]["total"]["amount"]), Decimal(0))

	def test_share_revoke_misses_cache(self):
		from frappe.share import add_docshare

		invoice = self.fx.indexed_invoice("25")
		share = add_docshare(
			invoice.doctype, invoice.name, self.user, flags={"ignore_share_permission": True}
		)
		before = self._fingerprint()
		frappe.db.delete("DocShare", {"name": share.name})
		self.assertNotEqual(self._fingerprint(), before)

	def test_new_field_mask_misses_cache(self):
		before = self._fingerprint()
		self.fx.hide_field("Sales Invoice", "base_net_total")
		self.assertNotEqual(self._fingerprint(), before)

	def test_fingerprint_once_per_request(self):
		with (
			self.fx.as_mask_user(self.user),
			patch_local("request_cache", defaultdict(dict)),
			patch.object(restricted, "_permission_data", wraps=restricted._permission_data) as reader,
		):
			gate = pcal_gate.entry(self.company)
			one = restricted.fingerprint(self.user, self.company, gate)
			two = restricted.fingerprint(self.user, self.company, replace(gate))
		self.assertEqual(one, two)
		reader.assert_called_once()

	def test_list_rows_rechecked_at_delivery(self):
		invoice = self.fx.indexed_invoice("25")
		self._list()
		self._job()
		self.assertEqual([row["voucher_no"] for row in self._list()["rows"]], [invoice.name])
		with patch.object(pcal_gate, "visible", return_value=(set(), False)):
			result = self._list()
		self.assertEqual(result["rows"], [])
		self.assertEqual(result["access"]["receivable"]["status"], "partial")
		self.assertIsNone(result["list_total"])

	def test_payroll_target_uses_the_report_rule_on_v16(self):
		target = self.fx.payroll_target(build=BUILD)
		with patch.object(pcal_gate, "visible", wraps=pcal_gate.visible) as visible:
			self._overview()
			self._job()
			result = self._overview()
		if int(frappe.__version__.split(".")[0]) == 16:
			self.assertNotEqual(result["access"]["payable"]["status"], "partial")
			self.assertEqual(Decimal(result["outstanding"]["payable"]["total"]["amount"]), Decimal(600))
			self._poll(api_v2.get_list, "open_bucket", "payable", bucket="this_month")
			self._job()
			[payroll] = self._poll(api_v2.get_list, "open_bucket", "payable", bucket="this_month")["rows"]
			self.assertEqual(
				(payroll["voucher_type"], payroll["voucher_no"]), ("Payroll Entry", target.target.name)
			)
			from jarvis.tests.pcal_v2_report_parity import report_rows

			[amount] = report_rows(self.user, "Payable", self.company, TODAY, {"Payroll Entry"}).values()
			self.assertEqual(Decimal(payroll["company"]["outstanding"]), amount)
			self.user = self.fx.mask_user("Accounts User", "HR Manager")
			self.addCleanup(restricted.purge_user, self.user)
			self._poll(api_v2.get_list, "open_bucket", "payable", bucket="this_month")
			self._job()
			page = self._poll(api_v2.get_list, "open_bucket", "payable", bucket="this_month")
			[payroll] = page["rows"]
			self.assertEqual(payroll["voucher_type"], "Payroll Entry")
			self.assertEqual(payroll["voucher_no"], target.target.name)
			from erpnext.accounts.report.accounts_payable.accounts_payable import execute

			report = execute({"company": self.company, "report_date": TODAY, "party_type": "Supplier"})[1]
			[report_row] = [row for row in report if row.get("voucher_no") == target.target.name]
			self.assertEqual(
				Decimal(payroll["company"]["outstanding"]), Decimal(str(report_row["outstanding"]))
			)

		else:
			gated = {call.args[0] for call in visible.call_args_list}
			self.assertIn("Journal Entry", gated)
			self.assertNotIn("Payroll Entry", gated)

	def _hr_index(self, *, changed_account=False):
		from jarvis.payment_calendar.open_index import voucher_build
		from jarvis.tests.pcal_v2_hr_fixtures import employee, expense_claim_for, gratuity_line

		fx = self.fx
		worker = employee(fx)
		claim = expense_claim_for(fx, worker, 100)
		keys = [("Expense Claim", claim.name)]
		control = None
		if changed_account:
			account = fx._account("Gratuity Payable", "Liability", "Payable")
			self.addCleanup(self.clean_hr_ledger, len(fx.created))
			control = gratuity_line(fx, worker, account=account)
			keys.append(("Gratuity", control))
		for row in voucher_build.build(fx.company, BUILD, keys, window={}).items:
			frappe.get_doc(doctype=DOCTYPE_OPEN_ITEM, **row).db_insert()
		if changed_account:
			frappe.db.set_value("Account", fx.payable, "account_type", "Receivable")
		return claim.name, control

	def clean_hr_ledger(self, start):
		frappe.db.rollback()
		self.fx.delete_raw_ledger_rows(start)
		frappe.db.commit()

	def test_supplier_permission_keeps_employee_claim_in_restricted_rows(self):
		claim, _ = self._hr_index()
		self.fx.permit(self.user, "Supplier", self.fx.supplier)
		with self.fx.as_mask_user(self.user):
			self.assertFalse(pcal_gate.ledger_scoped(self.company, self.user))
			reasons = pcal_gate._restriction_reasons(self.company, BUILD, conn=None, actor=self.user)
			self.assertIn("user_permission", reasons)
			gate = pcal_gate.entry(self.company)
			row = frappe._dict(
				voucher_type="Expense Claim",
				voucher_no=claim,
				party_type="Employee",
				party=frappe.db.get_value("Expense Claim", claim, "employee"),
			)
			self.assertEqual(
				restricted.visible_rows(
					self.company,
					"Payable",
					[row],
					None,
					voucher_doctypes=gate.voucher_doctypes,
					ledger_types=gate.ledger_types,
				),
				([row], False),
			)
		query = ("open_bucket", "payable")
		self.assertEqual(self._poll(api_v2.get_list, *query, bucket="this_month")["state"], "calculating")
		self._job()
		page = self._poll(api_v2.get_list, *query, bucket="this_month")
		self.assertEqual([row["voucher_no"] for row in page["rows"]], [claim])
		self.assertNotEqual(page["access"]["payable"]["status"], "partial")

	def test_changed_account_type_keeps_claim_out_of_card_and_list(self):
		claim, control = self._hr_index(changed_account=True)
		self.fx.permit(self.user, "Supplier", self.fx.supplier)
		self._overview()
		self._job()
		overview = self._overview()
		self.assertEqual(overview["access"]["payable"]["status"], "partial")
		self.assertEqual(Decimal(overview["outstanding"]["payable"]["total"]["amount"]), Decimal(60))
		query = ("open_bucket", "payable")
		self._poll(api_v2.get_list, *query, bucket="this_month")
		self._job()
		page = self._poll(api_v2.get_list, *query, bucket="this_month")
		self.assertNotIn(claim, {row["voucher_no"] for row in page["rows"]})
		self.assertEqual([row["voucher_no"] for row in page["rows"]], [control])

	def test_restricted_job_metrics_keep_ledger_type_names(self):
		self._hr_index()
		self.fx.permit(self.user, "Supplier", self.fx.supplier)
		self._overview()
		guard_keys = list(frappe.cache.scan_iter(match=company_prefix(self.company) + ":ledger-guard:*"))
		if guard_keys:
			frappe.cache.delete(*guard_keys)
		with patch.object(frappe, "logger") as logger:
			self._job()
		[line] = [
			call.args[0]
			for call in logger.return_value.info.call_args_list
			if "op=restricted " in call.args[0]
		]
		self.assertIn("ledger_types=Expense_Claim ", line)
		self.assertIn("ledger_guard=ok", line)
