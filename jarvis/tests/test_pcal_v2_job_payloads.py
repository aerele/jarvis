import json
from contextlib import nullcontext
from dataclasses import asdict
from datetime import date, datetime
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import ANY, Mock, patch
from uuid import UUID

import frappe
from frappe.utils import response

from jarvis.payment_calendar.v2 import formats, jobs, key_lists, key_records, lists, restricted, snapshot
from jarvis.payment_calendar.v2.args import Args
from jarvis.tests._frappe_local import patch_local


class TestPaymentCalendarJobPayloads(TestCase):
	def test_enqueue_kwargs_are_json_serializable_without_hooks(self):
		company = "Test Company"
		user = "calendar@example.test"
		args = Args(company=company, sort="outstanding")
		binding = key_lists.Binding(args, "digest", "list-key", {"user": user}, "capacity-key")
		cases = (
			(jobs.enqueue_compute_month, (company, "due", "2026-03", "net"), {}),
			(jobs.enqueue_updating, (company, 1), {}),
			(jobs.enqueue_first_fill, (company,), {}),
			(jobs.enqueue_note_opened, (company, datetime(2026, 3, 5)), {}),
			(jobs.enqueue_recover, (company,), {}),
			(jobs.enqueue_warm, (), {}),
			(jobs.enqueue_warm, (), {"lease_token": "token", "work": [(company, "due")]}),
			(jobs.enqueue_key_list, (company, binding, "outstanding"), {}),
			(jobs.enqueue_key_list, (company, binding, "outstanding"), {"lease_token": "token"}),
			(jobs.enqueue_restricted, (user, company, "get_list", args, "result-key", "job-id"), {}),
			(jobs.enqueue_export, (user, "export-id", {"company": company}, 1), {}),
			(jobs.enqueue_export_revocation, (user, "token"), {}),
		)
		with (
			patch.object(frappe, "enqueue") as enqueue,
			patch.object(jobs, "require_read_job_available"),
			patch.object(jobs, "company_key", return_value="company-key"),
			patch.object(jobs.redis_slots, "claim", return_value=True),
			patch.object(jobs.switches, "triggers_allowed", return_value=True),
			patch.object(jobs.index_jobs, "_dispatch", wraps=jobs.index_jobs._dispatch) as dispatch,
			patch.object(
				response, "hasattr", lambda obj, name: name != "__json__" and hasattr(obj, name), create=True
			),
		):
			for helper, positional, keywords in cases:
				with self.subTest(helper=helper.__name__, continuation="lease_token" in keywords):
					enqueue.reset_mock()
					helper(*positional, **keywords)
					enqueue.assert_called_once()
					frappe.as_json(enqueue.call_args.kwargs)
			dispatch.assert_called_once()
			self.assertEqual(dispatch.call_args.kwargs["kwargs"], {"company": company})


class TestReadJobPayloads(TestCase):
	def setUp(self):
		self.user = "calendar@example.test"
		self.company = "Test Company"
		self.today = date(2026, 3, 5)
		self.args = Args(
			company=self.company,
			kind="overdue_and_today",
			side="receivable",
			sort="outstanding",
			order="desc",
		)
		self.enterContext(patch_local("session", frappe._dict(user=self.user)))
		self.enterContext(patch_local("db", Mock()))
		self.cache = self.enterContext(patch.object(frappe, "cache"))
		self.cache.make_key.side_effect = lambda key: f"test|{key}".encode()
		self.cache.eval.return_value = True
		self.cache.exists.return_value = 0
		self.failed = self.enterContext(patch.object(jobs, "read_job_failed"))
		self.warning = self.enterContext(patch.object(frappe, "logger")).return_value.warning
		self.enterContext(patch.object(snapshot, "stamp", return_value=(1, 42, self.today)))
		self.enterContext(patch.object(snapshot, "consistent", side_effect=lambda company, read: read()))
		self.enterContext(patch.object(jobs.redis_slots, "release"))
		self.enterContext(patch.object(jobs.metrics, "flush_alerts"))
		self.line = self.enterContext(patch.object(jobs.metrics, "metrics_line"))

	def test_restricted_args_formats_store_same_result(self):
		key = self._stub_restricted_worker()
		for payload in (self.args, asdict(self.args)):
			restricted.run(self.user, self.company, "get_list", payload, key)
			self.assertEqual(self.result.call_args.args[2].digest(), self.args.digest())

		legacy, current = self.cache.eval.call_args_list
		self.assertEqual(legacy, current)
		self.assertEqual(current.args[2], key)
		self.assertEqual(json.loads(current.args[6]), {"stamp": [42], "total": 2})
		self.failed.assert_not_called()
		self.warning.assert_not_called()

	def test_restricted_refuses_malformed_args(self):
		key = self._stub_restricted_worker()
		values = asdict(self.args)
		missing = values.copy()
		del missing["refresh"]
		for label, payload in (
			("extra field", dict(values, extra=1)),
			("missing field", missing),
			("non-dict", []),
		):
			with self.subTest(payload=label):
				self.result.reset_mock()
				self.cache.eval.reset_mock()
				self.failed.reset_mock()
				self.warning.reset_mock()
				restricted.run(self.user, self.company, "get_list", payload, key)
				self.result.assert_not_called()
				self.cache.eval.assert_not_called()
				self._assert_refused(
					"restricted",
					restricted._failure_key(self.company, key),
					"pcal2_restricted_invalid_job_args",
				)

	def test_key_list_binding_formats_build_same_list(self):
		binding = self._stub_key_list_worker()
		for payload in (binding, binding.job_payload()):
			key_lists.build(self.company, payload, self.args.sort)

		legacy, current = self.cache.eval.call_args_list
		self.assertEqual(legacy, current)
		self.assertEqual(current.args[2], binding.key)
		value = current.args[-2]
		header_end = 8 + int(value[:8], 16)
		self.assertEqual(json.loads(value[8:header_end])["count"], 1)
		self.assertEqual(key_records.unpack(value[header_end:]), [("due", "Journal Entry", "JE-1", 0, "row")])
		self.failed.assert_not_called()
		self.warning.assert_not_called()

	def test_key_list_does_not_store_stale_binding(self):
		binding = self._stub_key_list_worker()
		for field in ("key", "capacity_key", "digest"):
			with self.subTest(field=field):
				self.cache.eval.reset_mock()
				payload = dict(binding.job_payload(), **{field: "stale"})
				key_lists.build(self.company, payload, self.args.sort)
				self.cache.eval.assert_not_called()
				self.failed.assert_not_called()
				self.warning.assert_not_called()

	def test_key_list_refuses_malformed_binding(self):
		binding = self._stub_key_list_worker()
		values = binding.job_payload()
		missing = values.copy()
		del missing["capacity_key"]
		cases = (
			("extra field", dict(values, extra=1), True),
			("missing field", missing, True),
			("extra Args field", dict(values, args=dict(values["args"], extra=1)), True),
			("non-string digest", dict(values, digest=19), False),
			("missing digest", {key: value for key, value in values.items() if key != "digest"}, False),
			("unusable digest", dict(values, digest="bad:digest"), False),
			("non-dict", [], False),
		)
		for label, payload, backoff in cases:
			with self.subTest(payload=label):
				self.failed.reset_mock()
				self.warning.reset_mock()
				self.line.reset_mock()
				key_lists.build(self.company, payload, self.args.sort)
				self.cache.eval.assert_not_called()
				self.claim.assert_not_called()
				self.line.assert_called_once_with(
					"key_list", self.company, rows=0, ms=ANY, outcome="invalid_job_binding"
				)
				if backoff:
					self._assert_refused(
						"key_list", key_lists._failure_key(binding), "pcal2_key_list_invalid_job_binding"
					)
				else:
					self.failed.assert_not_called()
					self.warning.assert_called_once_with("pcal2_key_list_invalid_job_binding")

	def _stub_restricted_worker(self):
		# run() checks the gate's build version and logs its ledger metrics.
		gate = SimpleNamespace(
			company=self.company,
			actor=self.user,
			build_version=42,
			ledger_types=(),
			ledger_withheld=(),
			ledger_guard=None,
		)
		frappe.db.sql.return_value = [(0,)]
		self.enterContext(patch.object(frappe, "set_user"))
		self.enterContext(patch.object(restricted, "getdate", return_value=self.today))
		self.enterContext(patch.object(restricted, "refresh_actor_access"))
		self.enterContext(patch.object(restricted, "fingerprint", return_value="proof"))
		self.enterContext(patch.object(restricted.leases, "hold_any", return_value="slot"))
		self.enterContext(patch.object(restricted.pcal_gate, "entry", return_value=gate))
		self.enterContext(patch.object(restricted.pcal_gate, "unrestricted", return_value=(True, ())))
		self.enterContext(patch.object(restricted, "_data_stamp", return_value=[42]))
		self.result = self.enterContext(
			patch.object(restricted, "_build_result", return_value=({"total": 2}, None))
		)
		return restricted._result_key(gate, "get_list", self.args, self.today)

	def _stub_key_list_worker(self):
		snap = SimpleNamespace(
			company=self.company,
			today=self.today,
			build_version=42,
			open_state="ready",
			updating=None,
			state=SimpleNamespace(cache_token="cache-token", last_delta_at=self.today),
		)
		row = {
			"row_kind": "due",
			"voucher_type": "Journal Entry",
			"voucher_no": "JE-1",
			"row_id": "row",
			"term_idx": 0,
			"updating": 0,
			"net": 2,
			"grand": 2,
			"total": 2,
			"open_company": 2,
		}
		self.enterContext(patch.object(key_lists.open_reads, "snapshot", return_value=snap))
		self.enterContext(patch.object(formats, "settings_fp", return_value="settings"))
		self.enterContext(patch.object(key_lists.leases, "hold", return_value=True))
		self.claim = self.enterContext(patch.object(jobs.redis_slots, "claim", return_value=True))
		self.enterContext(patch.object(key_lists, "uuid4", return_value=UUID(int=1)))
		self.enterContext(
			patch.object(key_lists, "_stream", side_effect=lambda *args: nullcontext(iter([row])))
		)
		return key_lists.bind(lists._ListRead(self.args, snap), self.args.sort, self.args.order)

	def _assert_refused(self, op, failure, title):
		self.failed.assert_called_once()
		self.assertEqual(self.failed.call_args.args[:3], (self.company, op, failure))
		self.assertIsInstance(self.failed.call_args.args[3], TypeError)
		self.warning.assert_called_once_with(title)
