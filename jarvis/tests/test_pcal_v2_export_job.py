# PLAN-QUESTION: The status shape has no heartbeat format. Use epoch seconds for
# run heartbeats and keep the B14 ISO timestamp for queued_at.
# PLAN-QUESTION: A restricted membership check must cover the whole side, even
# for a one-day export. Check bounded batches of visible candidates only when a
# membership field is masked. Fail the export if a row gate cannot complete.
# PLAN-QUESTION: A poll still calls dispatch_next after an enqueue error, but
# dispatch skips handouts for that turn. A later poll can retry the failed enqueue.

"""R1b-AC49 background export queue, download, and retention tests."""

import csv
import json
import os
from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import md5
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, call, patch
from uuid import uuid4

import frappe
from frappe import translate
from frappe.core.doctype.file import file as file_controller
from frappe.model.meta import Meta
from frappe.utils.response import download_private_file
from rq.timeouts import JobTimeoutException
from werkzeug.exceptions import Forbidden
from werkzeug.test import EnvironBuilder

from jarvis.payment_calendar import access, api_v2, pcal_gate
from jarvis.payment_calendar.open_index import metrics, purge
from jarvis.payment_calendar.v2 import (
	constants,
	csv_writer,
	export,
	export_job,
	formats,
	jobs,
	keys,
	lists,
	masks,
	open_reads,
	restricted,
	snapshot,
	switches,
	updating,
)
from jarvis.payment_calendar.v2.args import Args, validate
from jarvis.payment_calendar.v2.errors import ExportNotPermitted, LedgerScoped, TemporarilyUnavailable
from jarvis.tests._frappe_local import patch_local
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_api_case import V2ApiCase
from jarvis.tests.pcal_v2_majors import current_major
from jarvis.tests.pcal_v2_open_fixtures import BUILD, CLOCK, TODAY, freeze_site_time
from jarvis.tests.test_pcal_v2_export import GERMAN_CSV_TRANSLATIONS, JE, PI, SELECTED, _gate, _row


def _any_company() -> str:
	"""Supply a Company when a fresh shard site has none."""
	company_name = frappe.db.get_value("Company", {}, "name")
	if company_name:
		return company_name

	company_name = "_Jarvis Test Company PX"
	company = frappe.get_doc(
		{
			"doctype": "Company",
			"company_name": company_name,
			"abbr": "JTCPX",
			"default_currency": "INR",
			"country": "India",
		}
	)
	company.name = company_name
	company.flags.ignore_links = True
	company.flags.ignore_mandatory = True
	company.db_insert()
	return company_name


class TestExportLanguage(TestCase):
	def test_background_headers_use_owner_language_and_restore_worker_language(self):
		worker = "Administrator"
		owner = "_JPC2_export_owner"
		job = frappe._dict(user=worker)
		record = {"args": json.dumps({"company": "Fixture", **SELECTED}), "rows": "0", "expires_at": ""}
		run = MagicMock(terminal=False)
		run.claim.return_value = "started"
		headers = []

		def write(_args, _estimated):
			headers.append(csv_writer.encode([csv_writer.HEADERS["due"]]))
			return 0

		run.write.side_effect = write
		db = Mock()
		db.sql.return_value = [("REPEATABLE-READ",)]
		with (
			patch.object(frappe, "local", SimpleNamespace(lang="en", job=job)),
			patch.object(frappe, "session", SimpleNamespace(user=worker)),
			patch.object(frappe, "set_user", side_effect=lambda user: setattr(frappe.session, "user", user)),
			patch.object(frappe, "db", db),
			patch.object(export_job, "refresh_actor_access"),
			patch.object(export_job, "_ExportRun", return_value=run),
			patch.object(export_job, "_record", return_value=record),
			patch.object(frappe.permissions, "can_export", return_value=True),
			patch.object(pcal_gate, "require_ledger"),
			patch.object(metrics, "flush_alerts"),
			patch.object(translate, "get_user_lang", side_effect={worker: "en", owner: "fr"}.get),
			patch.object(
				translate,
				"get_all_translations",
				side_effect={"en": {}, "fr": {"Net Total": "Total net"}}.get,
			),
		):
			export_job.run_export(owner, "pcx-0000000000000001", {}, 1)
			self.assertIn(b'"Total net"', headers[0])
			run.complete.assert_called_once_with(0, "")
			self.assertEqual(frappe.local.lang, "en")
			self.assertEqual(frappe.session.user, worker)
			self.assertNotIn("lang_resolved", job)

	def test_failure_notice_uses_owner_language_under_janitor(self):
		owner = "_JPC2_export_owner"
		message = "Payment Calendar export failed. Please try again."
		translated = "Échec de l’exportation. Réessayez."
		with (
			patch.object(frappe, "local", SimpleNamespace(lang="en")),
			patch.object(export_job, "_notice") as notice,
			patch.object(metrics, "queue_alert") as alert,
			patch.object(metrics, "flush_alerts"),
			patch.object(translate, "get_user_lang", side_effect={owner: "fr"}.get),
			patch.object(
				translate, "get_all_translations", side_effect={"en": {}, "fr": {message: translated}}.get
			),
		):
			export_job._failure_notice(owner, "", "internal_error")
			notice.assert_called_once_with(owner, translated)
			self.assertEqual(frappe.local.lang, "en")
		alert.assert_called_once_with("export_failed", "", "internal_error")


class TestExportRefusals(TestCase):
	def setUp(self):
		self.company = "Fixture"
		self.user = "accountant@example.test"
		self.run = MagicMock(terminal=False)
		self.run.ledger_fields = {}
		self.run.claim.return_value = "started"
		self.run.user = self.user
		self.run._finish.return_value = 1
		fail = export_job._ExportRun.fail
		self.run.fail.side_effect = lambda code, cause: fail(self.run, code, cause)
		record = {"args": json.dumps({"company": self.company, **SELECTED}), "rows": "1"}
		self.enterContext(patch.object(frappe, "local", SimpleNamespace(lang="en")))
		self.enterContext(patch.object(frappe, "session", SimpleNamespace(user=self.user)))
		self.enterContext(patch.object(frappe, "set_user"))
		self.enterContext(patch.object(frappe, "set_user_lang"))
		db = SimpleNamespace(rollback=Mock(), is_interface_error=lambda exc: False)
		self.enterContext(patch.object(frappe, "db", db))
		self.refresh = self.enterContext(patch.object(export_job, "refresh_actor_access"))
		self.enterContext(patch.object(export_job, "_ExportRun", return_value=self.run))
		self.enterContext(patch.object(export_job, "_record", return_value=record))
		self.enterContext(patch.object(translate, "get_user_lang", return_value="en"))
		self.enterContext(patch.object(translate, "get_all_translations", return_value={}))
		self.enterContext(patch.object(metrics, "flush_alerts"))
		self.notice = self.enterContext(patch.object(export_job, "_notice"))
		self.alert = self.enterContext(patch.object(metrics, "queue_alert"))
		self.line = self.enterContext(patch.object(metrics, "metrics_line"))

	def run_export(self):
		export_job.run_export(self.user, "pcx-0000000000000001", {}, 1)
		self.run.publish.assert_not_called()

	def test_guard_error_fields_are_logged_with_export_refusal(self):
		self.run.ledger_fields = {
			"ledger_types": (),
			"ledger_withheld": ("Expense_Claim",),
			"ledger_guard": "error",
		}
		self.run.write.side_effect = ExportNotPermitted("row_gate")
		self.run_export()
		self.line.assert_called_once_with(
			"export_refused",
			self.company,
			reason="ExportNotPermitted",
			cause="row_gate",
			**self.run.ledger_fields,
		)

	def test_ledger_scope_refusal_sends_notice_and_metric_without_failure_alert(self):
		self.run.write.side_effect = LedgerScoped
		self.run_export()
		self.run._finish.assert_called_once_with(state="failed", code="ledger_scope", cause="ledger_scope")
		self.alert.assert_not_called()
		self.line.assert_called_once_with(
			"export_refused", self.company, reason="LedgerScoped", cause="ledger_scope"
		)
		self.notice.assert_called_once_with(
			self.user,
			"Your User Permissions limit access to the ledger entries for this export. Ask your administrator.",
		)

	def test_invoice_export_refusal_reports_its_cause(self):
		with patch.object(frappe.permissions, "can_export", return_value=False):
			self.run.write.side_effect = lambda *_: export._check_invoice_export(PI)
			self.run_export()
		self.run._finish.assert_called_once_with(
			state="failed", code="export_not_permitted", cause="invoice_export"
		)
		self.alert.assert_not_called()
		self.line.assert_called_once_with(
			"export_refused", self.company, reason="ExportNotPermitted", cause="invoice_export"
		)
		self.notice.assert_called_once_with(
			self.user,
			"You do not have permission to export this Payment Calendar list. Ask your administrator.",
		)

	def test_disabled_actor_is_a_refusal_before_reading_rows(self):
		self.refresh.side_effect = access.refresh_actor_access
		with patch.object(frappe, "db", Mock(**{"get_value.return_value": frappe._dict(enabled=False)})):
			self.run_export()
		self.run.write.assert_not_called()
		self.assert_actor_refusal()

	def test_lost_jarvis_role_is_a_refusal_before_publication(self):
		self.refresh.side_effect = access.refresh_actor_access
		account = frappe._dict(enabled=True, user_type="System User")
		with (
			patch.object(frappe, "db", Mock(**{"get_value.return_value": account})),
			patch.object(frappe, "cache", Mock()),
			patch.object(frappe, "clear_document_cache"),
			patch.object(access, "require_jarvis_access", side_effect=[None, frappe.PermissionError]),
			patch.object(export_job, "_begin_publication"),
		):
			self.run_export()
		self.run.write.assert_called_once()
		self.run.recheck.assert_not_called()
		self.assert_actor_refusal()

	def assert_actor_refusal(self):
		self.run._finish.assert_called_once_with(
			state="failed", code="export_not_permitted", cause="permission"
		)
		self.line.assert_called_once_with(
			"export_refused", self.company, reason="ExportNotPermitted", cause="permission"
		)
		self.notice.assert_called_once_with(
			self.user,
			"You do not have permission to export this Payment Calendar list. Ask your administrator.",
		)
		self.alert.assert_not_called()

	def test_refusal_metric_does_not_swallow_job_deadline(self):
		self.run.write.side_effect = LedgerScoped
		self.line.side_effect = JobTimeoutException
		with self.assertRaises(JobTimeoutException):
			self.run_export()

	def test_failed_row_gate_in_restricted_prescan_sends_retry_notice_and_alert(self):
		rows = export_job._ExportRows.__new__(export_job._ExportRows)
		rows.gate = _gate(self.company)
		rows.side = "Payable"
		rows.scope = None
		rows.voucher_doctypes = ()
		rows.stream = Mock()
		rows.loop_check = Mock()
		source = Mock()
		source.execute.return_value = [[_row("PI-fixture")]]
		self.run.write.side_effect = lambda *_: list(rows._prescan(source))
		with (
			patch.object(frappe, "has_permission", return_value=True),
			patch.object(pcal_gate.permissions, "visible_names", side_effect=RuntimeError),
			patch.object(frappe, "logger", return_value=Mock()),
		):
			self.run_export()
		self.run._finish.assert_called_once_with(state="failed", code="temporarily_unavailable")
		self.alert.assert_called_once_with("export_failed", self.company, "temporarily_unavailable")
		self.line.assert_not_called()
		self.notice.assert_called_once_with(self.user, "Payment Calendar export failed. Please try again.")

	def test_unexpected_permission_error_remains_an_export_failure(self):
		self.run.write.side_effect = frappe.PermissionError
		self.run_export()
		self.run._finish.assert_called_once_with(state="failed", code="internal_error")
		self.alert.assert_called_once_with("export_failed", self.company, "internal_error")
		self.line.assert_not_called()


class TestExportWriteRetry(TestCase):
	def setUp(self):
		self.enterContext(patch.object(export_job, "_Heartbeat"))

	def test_write_retries_only_once_before_creating_the_part(self):
		run = export_job._ExportRun("export", "actor")
		args = object()
		with (
			patch.object(run, "_write_snapshot", side_effect=TemporarilyUnavailable) as write,
			patch.object(run.heartbeat, "check") as heartbeat,
			patch.object(frappe, "db", SimpleNamespace(rollback=Mock())) as db,
			self.assertRaises(TemporarilyUnavailable),
		):
			run.write(args, 1)
		self.assertEqual(write.call_args_list, [call(args, 1)] * 2)
		heartbeat.assert_called_once_with()
		db.rollback.assert_called_once_with()

	def test_write_does_not_retry_once_the_part_exists(self):
		run = export_job._ExportRun("export", "actor")
		run.part = Path("started.part")
		with (
			patch.object(run, "_write_snapshot", side_effect=TemporarilyUnavailable) as write,
			patch.object(run.heartbeat, "check") as heartbeat,
			self.assertRaises(TemporarilyUnavailable),
		):
			run.write(None, 1)
		write.assert_called_once_with(None, 1)
		heartbeat.assert_not_called()


class TestExportSnapshotMasks(TestCase):
	def test_snapshot_cannot_add_a_ledger_type_to_nonempty_entry_set(self):
		claim, extra = "Expense Claim", "Gratuity"
		gate = pcal_gate.Gate(
			"Company",
			"actor",
			{"Payable": pcal_gate.OPEN, "Receivable": pcal_gate.FORBIDDEN},
			{},
			False,
			ledger_types=frozenset({claim}),
		)
		args = Args(company=gate.company, side="payable", currency="party")
		snap = SimpleNamespace(company=gate.company, build_version=BUILD, open_state="ready")
		conn = Mock()
		indexed = frozenset({claim, extra})
		read = SimpleNamespace(side="Payable", invoice=PI, sort=Mock(return_value=(args.sort, args.order)))
		source = Mock()
		source.execute.return_value = [[_row("Claim", claim), _row("Gratuity", extra)]]
		with (
			patch.object(pcal_gate, "indexed_master_masks", return_value=()),
			patch.object(pcal_gate, "_index_doctypes", return_value=(indexed, frozenset({"Supplier"}))),
			patch.object(pcal_gate, "ledger_types", return_value=pcal_gate.LedgerSet(indexed, (), "ok")),
			patch.object(pcal_gate, "_role_access", side_effect=lambda doctype, **kw: doctype == "Supplier"),
			patch.object(pcal_gate.permissions, "visible_names", side_effect=lambda _, names: names),
			patch.object(pcal_gate, "visible", wraps=pcal_gate.visible) as visible,
			patch.object(export, "_check_invoice_export"),
			patch.object(export, "_hidden_map", return_value={}),
			patch.object(export, "_party_masks", return_value=(frozenset(), frozenset())),
			patch.object(lists, "_ListRead", return_value=read),
			patch.object(lists, "list_source", return_value=source),
			patch.object(masks, "hidden_map", return_value={}),
			self.assertRaises(ExportNotPermitted) as failure,
		):
			export_job._ExportRows(gate, args, snap, conn, False, loop_check=Mock())
		self.assertEqual(failure.exception.cause, "row_gate")
		for doctype in (claim, extra):
			[check] = [item for item in visible.call_args_list if item.args[0] == doctype]
			self.assertEqual(check.kwargs["ledger_types"], {claim})

	def test_restricted_export_checks_party_masks_on_the_snapshot_and_rows(self):
		with patch_local("session", SimpleNamespace(user="actor")):
			gate = _gate("Company")
		args = Args(
			company=gate.company, side="receivable", sort="outstanding", order="desc", currency="party"
		)
		snap = SimpleNamespace(company=gate.company, build_version=BUILD, open_state="ready")
		conn = Mock()
		field = pcal_gate.MaskedField("Supplier", "supplier_name", "Supplier", "Supplier Name")
		read = SimpleNamespace(
			side="Receivable",
			invoice="Sales Invoice",
			precision=2,
			sort=Mock(return_value=("outstanding", "desc")),
		)
		row = _row("JE-fixture", JE)
		source = SimpleNamespace(list_kind="due", execute=lambda *_: iter(([row],)))
		for indexed in ((field,), ()):
			with (
				self.subTest(indexed=bool(indexed)),
				patch.object(pcal_gate, "indexed_master_masks", return_value=indexed) as indexed_masks,
				patch.object(pcal_gate, "party_master_masks", return_value=(field,)) as master_masks,
				patch.object(pcal_gate, "mask_list", return_value=[]),
				patch.object(pcal_gate, "indexed_voucher_types", return_value={JE}),
				patch.object(export, "_check_invoice_export"),
				patch.object(restricted, "sales_person_scope", return_value=None),
				patch.object(restricted, "visible_rows", return_value=([row], False)),
				patch.object(lists, "_ListRead", return_value=read),
				patch.object(lists, "list_source", return_value=source),
			):
				export_rows = export_job._ExportRows(gate, args, snap, conn, False, loop_check=Mock())
				((cells,),) = export_rows.chunks()
				indexed_masks.assert_called_once_with(gate.company, "Receivable", BUILD, conn=conn)
				self.assertEqual(master_masks.call_args_list, [] if indexed else [call("Supplier")])
				self.assertIsNone(cells[3])
				self.assertEqual(export_rows.mask_metrics, {"route_reasons": ["masked_field"]})


class _QueueCase(V2ApiCase):
	def setUp(self):
		require_calendar_test_site()
		super().setUp()
		self.enterContext(freeze_site_time(CLOCK, export_job, connection_clock=True, epoch_module=export_job))
		self.user = "Administrator"
		frappe.set_user(self.user)
		self.addCleanup(self.assert_user_restored)
		self.addCleanup(frappe.set_user, self._pcal_actor)
		self.company = f"_JPC2_{uuid4().hex}"
		self.args = {"company": self.company, **SELECTED}
		self.cache = frappe.cache
		self.slots = keys.export_site_slot_keys()
		self.wait = keys.export_wait_key()
		self.redis_keys = [*self.slots, self.wait]
		self.cache.delete(*self.redis_keys)
		self.addCleanup(lambda: self.cache.delete(*self.redis_keys))
		self.clear_alert_windows(("export_failed",), self.company)
		self.clear_alert_windows(("export_failed",), "")
		self.rq_check = self.enterContext(patch.object(export_job, "is_job_enqueued", return_value=False))
		self.real_enqueue = jobs.enqueue_export
		self.enqueue = self.enterContext(patch.object(jobs, "enqueue_export", return_value=True))
		self.real_notice = export_job._notice
		self.notice = self.enterContext(patch.object(export_job, "_notice"))
		self.alert = self.enterContext(patch.object(metrics, "queue_alert", wraps=metrics.queue_alert))
		self.enterContext(patch.object(metrics, "flush_alerts"))

	def record(self, *, user=None, age=0, attempt=0, state="queued", args=None):
		user = user or self.user
		export_id = f"pcx-{uuid4().hex[:16]}"
		status = keys.export_status_key(export_id)
		user_key = keys.export_user_key(user)
		self.redis_keys.extend((status, user_key))
		self.cache.set(user_key, export_id, ex=constants.EXPORT_USER_TTL_S)
		self.save(
			export_id,
			user=user,
			owner=keys.user_hash(user),
			args=json.dumps(args or self.args),
			state=state,
			rows=1,
			queued_at=(CLOCK - timedelta(seconds=age)).isoformat(),
			expires_at=(CLOCK + timedelta(hours=48)).isoformat(),
			attempt=attempt,
		)
		self.cache.expire(status, 3600)
		return export_id

	def save(self, export_id, **fields):
		pairs = [part for item in fields.items() for part in item]
		self.cache.execute_command("HSET", keys.export_status_key(export_id), *pairs)

	def read(self, export_id, field):
		value = self.cache.execute_command("HGET", keys.export_status_key(export_id), field)
		return value.decode() if value is not None else None

	def waiting(self):
		return [value.decode() for value in self.cache.execute_command("LRANGE", self.wait, 0, -1)]

	def running(self, *, age=0, args=None):
		export_id = self.record(attempt=1, state="running", args=args)
		self.save(export_id, run="old-run", heartbeat=int(export_job.time()) - age)
		self.cache.set(self.slots[0], export_id)
		return export_id

	def assert_failed(self, export_id, code="internal_error"):
		self.assertEqual(self.read(export_id, "state"), "failed")
		self.assertEqual(self.read(export_id, "code"), code)
		self.notice.assert_called_once()
		expected = [] if code in ("ledger_scope", "export_not_permitted") else ["export_failed"]
		self.assertEqual([entry.args[0] for entry in self.alert.call_args_list], expected)


class TestExportQueue(_QueueCase, TestCase):
	def status_args(self):
		company = _any_company()
		self.assertTrue(company, "The status gate needs a test company.")
		return {**self.args, "company": company}

	def test_release_hands_slot_to_wait_head(self):
		first = self.record()
		head = self.record()
		self.cache.set(self.slots[0], first)
		self.cache.set(self.slots[1], "held")
		self.cache.execute_command("RPUSH", self.wait, head)
		self.save(first, state="complete")
		export_job.run_export(self.user, first, self.args, 0)
		self.enqueue.assert_called_once_with(self.user, head, self.args, 1)
		self.assertEqual(self.cache.get(self.slots[0]), head.encode())

	def test_fifo_order_kept(self):
		waiting = [self.record() for _ in range(3)]
		self.cache.execute_command("RPUSH", self.wait, *waiting)
		self.cache.set(self.slots[1], "held")
		for export_id in waiting:
			export_job.dispatch_next()
			self.assertEqual(self.cache.get(self.slots[0]), export_id.encode())
			self.cache.delete(self.slots[0])
		self.assertEqual([item.args[1] for item in self.enqueue.call_args_list], waiting)

	def test_wait_over_timeout_failed_alert(self):
		expired = self.record(age=constants.EXPORT_WAIT_MAX_S + 1)
		self.cache.execute_command("RPUSH", self.wait, expired)
		export_job.dispatch_next()
		self.assert_failed(expired)
		self.assertEqual(self.waiting(), [])
		self.assertIsNone(self.cache.get(keys.export_user_key(self.user)))
		self.enqueue.assert_not_called()

	def test_new_export_waits_behind_head_when_slot_becomes_free(self):
		head = self.record(age=2)
		new = self.record(user="_JPC2_new_export")
		self.cache.execute_command("RPUSH", self.wait, head)
		self.cache.set(self.slots[1], "held")
		self.assertEqual(export_job.admit("_JPC2_new_export", new), ("waiting", None))
		self.assertEqual(self.waiting(), [head, new])
		export_job.dispatch_next()
		self.enqueue.assert_called_once_with(self.user, head, self.args, 1)
		self.assertEqual(self.waiting(), [new])

	def test_stale_heartbeat_reports_failed(self):
		expired = self.running(age=constants.EXPORT_STALE_S + 1, args=self.status_args())
		response = export.export_status(expired)
		self.assertEqual(response["state"], "failed")
		self.assertEqual(response["code"], "internal_error")
		self.assert_failed(expired)

	def test_status_poll_kicks_orphan(self):
		args = self.status_args()
		orphan = self.record(args=args)
		response = api_v2.get_export_status(orphan)
		self.assertTrue(response["ok"])
		self.assertEqual(response["data"]["state"], "queued")
		self.enqueue.assert_called_once_with(self.user, orphan, args, 1)

	def test_status_rejects_other_owner_before_queue_changes(self):
		export_id = self.record(user="_JPC2_other_owner")
		with self.assertRaises(export.NotFoundOrExpired):
			export.export_status(export_id)
		self.rq_check.assert_not_called()
		self.enqueue.assert_not_called()

	def test_stale_running_handed_on(self):
		expired = self.running(age=constants.EXPORT_STALE_S + 1)
		head = self.record(user="_JPC2_waiter")
		self.cache.set(self.slots[1], "held")
		self.cache.execute_command("RPUSH", self.wait, head)
		export_job.kick(expired)
		self.assert_failed(expired)
		self.enqueue.assert_called_once_with("_JPC2_waiter", head, self.args, 1)

	def test_slot_renewed_by_heartbeat_released_by_token(self):
		export_id = self.running()
		self.cache.expire(self.slots[0], 10)
		pulse = export_job._Heartbeat(export_id, "old-run")
		pulse.check(2, 4)
		self.assertGreater(self.cache.ttl(self.slots[0]), 10)
		self.assertEqual(self.read(export_id, "progress"), "50")
		self.cache.set(self.slots[0], "other")
		export_job.run_export(self.user, export_id, self.args, 0)
		self.assertEqual(self.cache.get(self.slots[0]), b"other")

	def test_stale_run_wakes_and_stops_quietly(self):
		export_id = self.running(age=constants.EXPORT_STALE_S + 1)
		export_job.kick(export_id)
		with self.assertRaises(export_job._StopRun):
			export_job._Heartbeat(export_id, "old-run").check()
		self.assert_failed(export_id)

	def test_dispatch_and_admit_set_queue_wait_ttl(self):
		first, second = self.record(), self.record()
		self.assertEqual(export_job.admit(self.user, first), ("running", 1))
		self.cache.execute_command("RPUSH", self.wait, second)
		export_job.dispatch_next()
		for key in self.slots:
			self.assertGreater(self.cache.ttl(key), constants.EXPORT_SLOT_TTL_S)

	def test_kick_treats_finished_rq_job_as_no_job(self):
		export_id = self.record(attempt=7)
		export_job.kick(export_id)
		self.rq_check.assert_called_once_with(f"{export_id}:7")
		self.enqueue.assert_called_once_with(self.user, export_id, self.args, 8)

	def test_kick_never_takes_second_slot(self):
		export_id = self.record(attempt=1)
		self.cache.set(self.slots[0], export_id)
		export_job.kick(export_id)
		self.assertIsNone(self.cache.get(self.slots[1]))
		self.enqueue.assert_called_once_with(self.user, export_id, self.args, 2)

	def test_slot_freed_by_ttl_wakes_head_on_next_kick(self):
		complete = self.record(state="complete")
		head = self.record()
		for slot in self.slots:
			self.cache.set(slot, "held")
		self.cache.execute_command("RPUSH", self.wait, head)
		self.cache.delete(self.slots[0])
		export_job.kick(complete)
		self.enqueue.assert_called_once_with(self.user, head, self.args, 1)

	def test_run_claim_quiet_end_releases_slot_unless_duplicate(self):
		for state in ("complete", "failed", "missing", "running", "newer"):
			with self.subTest(state=state):
				export_id = self.record(attempt=2, state="queued" if state == "newer" else state)
				self.save(export_id, run="live", heartbeat=int(export_job.time()))
				if state == "missing":
					self.cache.delete(keys.export_status_key(export_id))
				self.cache.set(self.slots[0], export_id)
				export_job.run_export(self.user, export_id, self.args, 1 if state == "newer" else 2)
				expected = export_id.encode() if state in ("running", "newer") else None
				self.assertEqual(self.cache.get(self.slots[0]), expected)
		self.notice.assert_not_called()

	def test_release_clears_all_slots_with_same_token(self):
		export_id = self.record(state="complete")
		for slot in self.slots:
			self.cache.set(slot, export_id)
		export_job.run_export(self.user, export_id, self.args, 0)
		self.assertEqual(self.cache.mget(self.slots), [None, None])

	def test_enqueue_none_is_not_enqueued_new_attempt_id(self):
		export_id = self.record(attempt=1)
		self.cache.set(self.slots[0], export_id)
		with (
			patch.object(jobs, "enqueue_export", self.real_enqueue),
			patch.object(frappe, "enqueue", side_effect=[None, Mock()]) as rq_enqueue,
		):
			export_job.kick(export_id)
			self.assertEqual(self.waiting(), [export_id])
			self.assertEqual(self.read(export_id, "attempt"), "2")
			self.assertEqual(self.read(export_id, "state"), "queued")
			self.assertIsNone(self.cache.get(self.slots[0]))
			export_job.kick(export_id)
		self.assertEqual(
			[entry.kwargs["job_id"] for entry in rq_enqueue.call_args_list],
			[f"{export_id}:2", f"{export_id}:3"],
		)

	def test_outdated_enqueue_failure_keeps_newer_attempt_slot(self):
		export_id = self.record(attempt=2)
		self.cache.set(self.slots[0], export_id)
		export_job.unhand(export_id, attempt=1)
		self.assertEqual(self.cache.get(self.slots[0]), export_id.encode())
		self.assertEqual(self.waiting(), [])

	def test_dispatch_next_skips_running_head_after_raised_enqueue(self):
		export_id = self.record()
		next_id = self.record(user="_JPC2_next")
		self.cache.execute_command("RPUSH", self.wait, export_id, next_id)
		self.cache.set(self.slots[1], "held")

		def started_then_raised(user, queued_id, args, attempt):
			if queued_id == export_id:
				self.save(export_id, state="running", run="live", heartbeat=int(export_job.time()))
				raise RuntimeError

		self.enqueue.side_effect = started_then_raised
		export_job.dispatch_next()
		self.assertEqual(self.waiting(), [next_id])
		self.assertEqual(self.cache.get(self.slots[0]), export_id.encode())
		self.cache.delete(self.slots[0])
		self.cache.execute_command("LPUSH", self.wait, export_id)
		self.enqueue.side_effect = None
		export_job.dispatch_next()
		self.assertEqual(self.cache.get(self.slots[0]), next_id.encode())
		self.assertEqual(self.read(export_id, "attempt"), "1")
		self.assertEqual(self.waiting(), [])

	def test_newer_unlisted_orphan_joins_after_older_waiters(self):
		waiting = [self.record(age=20), self.record(age=10)]
		orphan = self.record()
		self.cache.execute_command("RPUSH", self.wait, *waiting)
		self.cache.set(self.slots[1], "held")
		export_job.kick(orphan)
		for _ in waiting:
			self.cache.delete(self.slots[0])
			export_job.dispatch_next()
		self.assertEqual([entry.args[1] for entry in self.enqueue.call_args_list], [*waiting, orphan])

	def test_janitor_scans_waiting_export_ids(self):
		orphan = self.record()
		with patch.object(
			self.cache, "scan_iter", return_value=[keys.export_status_key(orphan).encode()]
		) as scan:
			export_job._kick_waiting()
		scan.assert_called_once_with(match=f"{export_job._status_prefix()}pcx-*", count=1000)
		self.enqueue.assert_called_once_with(self.user, orphan, self.args, 1)

	def test_concurrency_caps_per_user_and_site(self):
		ids = [self.record(user=f"_JPC2_worker{number}") for number in range(3)]
		for number, export_id in enumerate(ids):
			self.assertEqual(
				export_job.admit(f"_JPC2_worker{number}", export_id)[0],
				"running" if number < 2 else "waiting",
			)
		self.assertEqual(self.waiting(), ids[2:])
		with self.assertRaises(export.PcalExportRateLimited):
			export._background("_JPC2_worker0", self.args, json.dumps(self.args), 1, CLOCK)

	def yielded(self, *, age=0, user=None, args=None):
		"""A record that a running export returned to the head of the wait list in maintenance."""
		export_id = self.record(user=user, attempt=1, age=age, args=args)
		self.save(export_id, **{"yield": "maintenance"})
		self.cache.execute_command("LPUSH", self.wait, export_id)
		return export_id

	def maintenance(self, on=True):
		return patch.object(switches, "maintenance_on", return_value=on)

	def pttl(self, key):
		return self.cache.execute_command("PTTL", key)

	def test_maintenance_exception_is_not_a_temporary_failure(self):
		self.assertFalse(issubclass(export_job.MaintenanceYield, TemporarilyUnavailable))

	def test_dispatch_and_kick_run_no_lua_in_maintenance(self):
		head, other = self.record(), self.record(user="_JPC2_other")
		self.cache.execute_command("RPUSH", self.wait, head, other)
		orphan = self.record(attempt=3)
		stale = self.running(age=constants.EXPORT_STALE_S + 1)
		with self.maintenance(), patch.object(self.cache, "eval", wraps=self.cache.eval) as lua:
			export_job.dispatch_next()
			export_job.kick(orphan)
			export_job.kick(stale)
		lua.assert_not_called()
		self.enqueue.assert_not_called()
		self.rq_check.assert_not_called()
		self.assertEqual(self.waiting(), [head, other])
		self.assertEqual(self.read(head, "attempt"), "0")
		self.assertEqual(self.read(orphan, "attempt"), "3")
		self.assertEqual(self.read(stale, "state"), "running")
		self.assertEqual(self.cache.get(self.slots[0]), stale.encode())

	def test_enqueue_refused_in_maintenance_goes_back_to_head(self):
		first, later = self.record(), self.record(user="_JPC2_later")
		self.assertEqual(export_job.admit(self.user, first), ("running", 1))
		self.cache.execute_command("RPUSH", self.wait, later)
		with self.maintenance():
			self.assertFalse(export_job._enqueue(first, export_job._record(first), 1))
		self.enqueue.assert_not_called()
		self.assertEqual(self.cache.mget(self.slots), [None, None])
		self.assertEqual(self.waiting(), [first, later])
		self.assertEqual(self.read(first, "attempt"), "1")
		self.assertEqual(self.read(first, "state"), "queued")

	def test_yield_step_returns_export_to_head_and_refreshes_ttls(self):
		other = self.record(user="_JPC2_other")
		self.cache.execute_command("RPUSH", self.wait, other)
		export_id = self.running()
		self.save(export_id, progress=5)
		self.cache.expire(keys.export_status_key(export_id), 100)
		self.cache.expire(keys.export_user_key(self.user), 100)
		run = export_job._ExportRun(export_id, self.user)
		run.token = "old-run"
		self.assertEqual(run.yield_for_maintenance(), 1)
		self.assertEqual(self.read(export_id, "state"), "queued")
		self.assertEqual(self.read(export_id, "yield"), "maintenance")
		self.assertEqual(self.read(export_id, "attempt"), "1")
		for field in ("run", "heartbeat", "progress"):
			self.assertIsNone(self.read(export_id, field))
		self.assertEqual(self.waiting(), [export_id, other])
		self.assertEqual(self.cache.mget(self.slots), [None, None])
		retention_ms = int(export.retention().total_seconds()) * 1000
		self.assertGreater(self.pttl(keys.export_status_key(export_id)), retention_ms - 60_000)
		self.assertGreater(
			self.pttl(keys.export_user_key(self.user)), constants.EXPORT_USER_TTL_S * 1000 - 60_000
		)

	def test_yield_step_is_a_cas_on_state_and_run_token(self):
		failed = self.running()
		self.save(failed, state="failed", code="internal_error")
		run = export_job._ExportRun(failed, self.user)
		run.token = "old-run"
		self.assertEqual(run.yield_for_maintenance(), 0)
		self.assertEqual(self.read(failed, "state"), "failed")
		self.assertIsNone(self.read(failed, "yield"))
		self.assertEqual(self.waiting(), [])
		taken = self.running()
		self.save(taken, run="new-run")
		run = export_job._ExportRun(taken, self.user)
		run.token = "old-run"
		self.assertEqual(run.yield_for_maintenance(), 0)
		self.assertEqual(self.read(taken, "state"), "running")
		self.assertEqual(self.read(taken, "run"), "new-run")
		self.assertIsNone(self.read(taken, "yield"))
		self.assertEqual(self.cache.get(self.slots[0]), taken.encode())
		self.assertEqual(self.waiting(), [])

	def test_expiry_paths_skip_a_record_marked_yielded(self):
		age = constants.EXPORT_WAIT_MAX_S + 3600
		export_id, plain = self.yielded(age=age), self.record(age=age, attempt=1)
		self.assertFalse(export_job._wait_expired(export_job._record(export_id)))
		self.assertTrue(export_job._wait_expired(export_job._record(plain)))
		# _FAIL_STALE
		export_job._expire(export_id, export_job._record(export_id))
		self.assertEqual(self.read(export_id, "state"), "queued")
		self.assertEqual(self.waiting(), [export_id])
		self.notice.assert_not_called()
		export_job._expire(plain, export_job._record(plain))
		self.assertEqual(self.read(plain, "state"), "failed")

	def test_claim_skips_expiry_for_yielded_record_and_expires_plain_one(self):
		age = constants.EXPORT_WAIT_MAX_S + 3600
		export_id, plain = self.yielded(age=age), self.record(age=age, attempt=1)
		self.assertEqual(export_job._ExportRun(plain, self.user).claim(1), "expired")
		self.assertEqual(export_job._ExportRun(export_id, self.user).claim(1), "started")

	def test_mark_cleared_only_when_claim_starts_and_queued_at_is_isoformat(self):
		age = constants.EXPORT_WAIT_MAX_S + 3600
		export_id = self.yielded(age=age)
		old_queued_at = self.read(export_id, "queued_at")
		for slot in self.slots:
			self.cache.set(slot, "held")
		self.assertEqual(export_job._ExportRun(export_id, self.user).claim(1), "waiting")
		self.assertEqual(self.read(export_id, "yield"), "maintenance")
		self.assertEqual(self.read(export_id, "queued_at"), old_queued_at)
		self.cache.delete(self.slots[0])
		export_job.dispatch_next()
		self.enqueue.assert_called_once_with(self.user, export_id, self.args, 2)
		self.assertEqual(self.read(export_id, "yield"), "maintenance")
		self.assertEqual(self.read(export_id, "queued_at"), old_queued_at)
		self.assertEqual(export_job._ExportRun(export_id, self.user).claim(2), "started")
		self.assertIsNone(self.read(export_id, "yield"))
		self.assertEqual(self.read(export_id, "state"), "running")
		self.assertEqual(self.read(export_id, "queued_at"), CLOCK.isoformat())
		self.assertEqual(datetime.fromisoformat(self.read(export_id, "queued_at")), CLOCK)
		self.save(export_id, state="queued")
		self.assertFalse(export_job._wait_expired(export_job._record(export_id)))

	def test_status_poll_restarts_a_yielded_export_only_after_maintenance(self):
		args = self.status_args()
		export_id = self.yielded(args=args, age=constants.EXPORT_WAIT_MAX_S + 3600)
		with self.maintenance():
			response = api_v2.get_export_status(export_id)
		self.assertEqual(response["data"]["state"], "queued")
		self.enqueue.assert_not_called()
		response = api_v2.get_export_status(export_id)
		self.assertEqual(response["data"]["state"], "queued")
		self.enqueue.assert_called_once_with(self.user, export_id, args, 2)

	def test_janitor_scan_restarts_a_yielded_export_only_after_maintenance(self):
		export_id = self.yielded(age=constants.EXPORT_WAIT_MAX_S + 3600)
		with patch.object(self.cache, "scan_iter", return_value=[keys.export_status_key(export_id).encode()]):
			with self.maintenance():
				export_job._kick_waiting()
			self.enqueue.assert_not_called()
			export_job._kick_waiting()
		self.enqueue.assert_called_once_with(self.user, export_id, self.args, 2)
		self.assertEqual(self.read(export_id, "state"), "queued")

	def test_dispatch_in_maintenance_then_long_window_keeps_the_yielded_head(self):
		behind = self.record(user="_JPC2_behind")
		self.cache.execute_command("RPUSH", self.wait, behind)
		export_id = self.yielded(age=constants.EXPORT_WAIT_MAX_S + 3600)
		self.assertEqual(self.waiting(), [export_id, behind])
		with self.maintenance():
			export_job.dispatch_next()
		self.enqueue.assert_not_called()
		self.assertEqual(self.waiting(), [export_id, behind])
		self.assertEqual(self.read(export_id, "attempt"), "1")
		export_job.dispatch_next()
		self.enqueue.assert_called_once_with(self.user, export_id, self.args, 2)
		self.assertEqual(self.read(export_id, "state"), "queued")
		self.assertEqual(self.waiting(), [behind])

	def test_export_keys_are_under_the_persistent_prefix(self):
		prefix = "jarvis:pcal2:site:export-"
		self.assertIn(prefix, frappe.get_hooks("persistent_cache_keys"))
		base = frappe.cache.make_key(prefix).decode()
		for key in (
			keys.export_status_key("pcx-0000000000000001"),
			keys.export_rl_key(self.user),
			keys.export_user_key(self.user),
			keys.export_wait_key(),
			*keys.export_site_slot_keys(),
		):
			self.assertTrue(key.startswith(base), key)


class _FileCase(_QueueCase):
	def setUp(self):
		super().setUp()
		self.temp_stage = Path(self.enterContext(TemporaryDirectory()))
		self.real_stage = export_job.stage_dir
		self.enterContext(patch.object(export_job, "stage_dir", return_value=self.temp_stage))
		self.names = set()
		self.created_files = set()
		self.delete_later = []
		self.folder = f"Home/{constants.EXPORT_FOLDER}"
		self.had_folder = bool(frappe.db.exists("File", self.folder))
		self.addCleanup(self.clean_files)
		self.enterContext(patch.object(export_job, "token_hex", side_effect=self.next_token))

	def next_token(self, length):
		token = uuid4().hex[: length * 2]
		if length == 8:
			self.names.add(token)
		return token

	def clean_files(self):
		frappe.db.rollback()
		root = Path(frappe.get_site_path("private", "files"))
		paths = self.created_files | {path for suffix in self.names for path in root.glob(f"*-{suffix}*.csv")}
		for path in paths:
			frappe.db.delete("File", {"file_name": path.name})
			path.unlink(missing_ok=True)
		if not self.had_folder and not frappe.db.exists("File", {"folder": self.folder}):
			frappe.db.delete("File", {"name": self.folder})
		frappe.db.commit()

	def path_for(self, export_id):
		path = Path(frappe.get_site_path("private", "files", self.read(export_id, "file_name")))
		self.created_files.add(path)
		return path


class TestExportWorker(_FileCase, TestCase):
	def setUp(self):
		super().setUp()
		self.gate = _gate(self.company)
		self.entry = self.enterContext(patch.object(pcal_gate, "entry", return_value=self.gate))
		self.real_route = pcal_gate.unrestricted
		self.route = self.enterContext(patch.object(pcal_gate, "unrestricted", return_value=(True, [])))
		self.refresh = self.enterContext(patch.object(export_job, "refresh_actor_access"))
		self.can_export = self.enterContext(patch.object(frappe.permissions, "can_export", return_value=True))
		self.hidden = self.enterContext(patch.object(masks, "hidden_map", return_value={}))
		self.candidates = self.enterContext(patch.object(masks, "candidates", return_value=frozenset({PI})))
		self.stream = MagicMock()
		self.control = self.stream.cursor.return_value.__enter__.return_value
		self.enterContext(patch.object(frappe.db, "get_connection", return_value=self.stream))
		self.stamp = self.enterContext(patch.object(snapshot, "stamp", return_value=(1, BUILD, CLOCK)))
		self.snap = SimpleNamespace(
			company=self.company,
			build_version=BUILD,
			today=TODAY,
			open_state="ready",
			updating=updating.UpdatingSet(frozenset(), frozenset(), None, False),
		)
		self.real_snapshot = open_reads.snapshot
		self.open = self.enterContext(patch.object(open_reads, "snapshot", return_value=self.snap))
		self.enterContext(patch.object(formats, "share_precision", return_value=2))
		self.enterContext(patch.object(export, "_company_currency", return_value="INR"))
		self.types = self.enterContext(
			patch.object(snapshot, "select", return_value=[frappe._dict(voucher_type=PI)])
		)
		self.source = lists.ListSource("SELECT 1", (), "due", "SELECT 2")
		self.enterContext(patch.object(lists, "list_source", return_value=self.source))
		self.control.fetchmany.side_effect = self.one_chunk()
		self.mail = self.enterContext(patch.object(frappe, "sendmail"))
		self.muted = self.enterContext(patch.object(frappe, "are_emails_muted", return_value=False))
		self.outgoing = self.enterContext(
			patch.object(export.EmailAccount, "find_one_by_filters", return_value=object())
		)

	def one_chunk(self, *rows):
		return [list(rows or (_row("PI-fixture"),)), []]

	def run_export(self, export_id=None):
		if export_id is None:
			export_id = self.record()
			export_job.admit(self.user, export_id)
		export_job.run_export(self.user, export_id, self.args, int(self.read(export_id, "attempt")))
		return export_id

	def test_large_background_notification_always_email_when_configured(self):
		notice = self.notice
		notice.side_effect = self.real_notice
		export_id = self.run_export()
		url = self.read(export_id, "file_url")
		self.addCleanup(self.clean_notice, url)
		self.assertTrue(
			frappe.db.exists("Notification Log", {"link": url, "for_user": self.user, "type": "Alert"})
		)
		notice.assert_called_once()
		self.mail.assert_called_once()
		self.assertTrue(self.mail.call_args.kwargs["now"])

	def clean_notice(self, url):
		if url:
			frappe.db.delete("Notification Log", {"link": url, "for_user": self.user})
			frappe.db.commit()

	def test_email_skipped_when_muted(self):
		self.muted.return_value = True
		self.run_export()
		self.notice.assert_called_once()
		self.mail.assert_not_called()

	def test_background_csv_translates_headers_and_preserves_party_name(self):
		self.control.fetchmany.side_effect = self.one_chunk(_row("PI-fixture", party_name="Cash"))
		with (
			patch.object(translate, "get_user_lang", return_value="de"),
			patch.object(translate, "get_all_translations", side_effect={"de": GERMAN_CSV_TRANSLATIONS}.get),
		):
			export_id = self.run_export()
		self.assertEqual(self.read(export_id, "state"), "complete")
		with self.path_for(export_id).open(encoding="utf-8-sig", newline="") as exported:
			header, row = csv.reader(exported)
		self.assertEqual(header[5], "Nettosumme")
		self.assertEqual(row[3], "Cash")

	def test_job_rechecks_mask_at_run(self):
		self.hidden.return_value = {"due_basis": [PI]}
		export_id = self.run_export()
		self.assert_failed(export_id, "export_not_permitted")

	def test_file_private_no_attached_to_jarvis_folder(self):
		export_id = self.run_export()
		path = self.path_for(export_id)
		row = frappe.get_doc("File", {"file_url": self.read(export_id, "file_url")})
		self.assertEqual(
			(row.is_private, row.folder, row.owner), (1, f"Home/{constants.EXPORT_FOLDER}", self.user)
		)
		self.assertEqual((row.attached_to_doctype, row.attached_to_name, row.attached_to_field), (None,) * 3)
		self.assertEqual(row.content_hash, md5(path.read_bytes(), usedforsecurity=False).hexdigest())

	def test_user_b_guest_system_manager_403_admin_200(self):
		export_id = self.run_export()
		url = self.read(export_id, "file_url")
		with (
			patch_local(
				"request", EnvironBuilder(path=url, headers={"X-Use-X-Accel-Redirect": "1"}).get_request()
			),
			patch_local("form_dict", frappe._dict()),
			patch("frappe.utils.response.make_access_log"),
		):
			for user in ("_JPC2_other", "Guest", "_JPC2_system_manager", "Administrator"):
				with (
					self.subTest(user=user),
					patch.dict(frappe.local.session, {"user": user}),
					patch("frappe.share.get_shared", return_value=[]),
					patch("frappe.get_roles", return_value=["System Manager"]),
				):
					if user == "Administrator":
						self.assertEqual(download_private_file(url).status_code, 200)
					else:
						with self.assertRaises(Forbidden):
							download_private_file(url)

	def test_stream_uses_fetchmany_never_fetchall(self):
		self.run_export()
		self.assertEqual(self.control.fetchmany.call_args_list, [call(constants.EXPORT_CHUNK)] * 2)
		self.control.fetchall.assert_not_called()
		self.stream.close.assert_called_once()

	def test_stream_snapshot_holds_build_and_updating(self):
		self.open.side_effect = self.real_snapshot
		with (
			patch.object(snapshot, "index_state", return_value=(SimpleNamespace(build_version=BUILD), None)),
			patch.object(snapshot, "system_date", return_value=TODAY),
			patch.object(updating, "resolved", return_value=None) as resolved,
			patch.object(updating, "inline", return_value=self.snap.updating) as inline,
		):
			order = Mock()
			order.attach_mock(resolved, "resolved")
			order.attach_mock(inline, "inline")
			self.assertEqual(self.read(self.run_export(), "state"), "complete")
		self.assertEqual(
			self.stamp.call_args_list, [call(self.company), *([call(self.company, conn=self.stream)] * 3)]
		)
		self.open.assert_called_once_with(self.company, conn=self.stream)
		self.assertEqual([entry[0] for entry in order.mock_calls], ["resolved", "inline"])
		self.assertTrue(
			all(entry.kwargs["conn"] is self.stream for entry in [resolved.call_args, inline.call_args])
		)
		self.control.execute.assert_any_call("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
		self.control.execute.assert_any_call(
			"SET SESSION net_write_timeout = %s", (constants.EXPORT_TIMEOUT_S,)
		)

	def test_restricted_ledger_claim_exports_with_invoice_export_permission(self):
		claim = "Expense Claim"
		self.route.return_value = False, ["user_permission"]
		self.entry.return_value = replace(
			self.gate, voucher_doctypes=(claim,), ledger_types=frozenset({claim})
		)
		self.control.fetchmany.side_effect = self.one_chunk(_row("Claim-visible", claim)) * 2
		self.can_export.side_effect = lambda doctype: doctype == PI
		with (
			patch.object(
				pcal_gate, "_index_doctypes", return_value=(frozenset({claim}), frozenset({"Supplier"}))
			),
			patch.object(
				pcal_gate, "ledger_types", return_value=pcal_gate.LedgerSet(frozenset({claim}), (), "ok")
			),
			patch.object(pcal_gate, "_role_access", side_effect=lambda doctype, **kw: doctype != claim),
			patch.object(pcal_gate.permissions, "visible_names", side_effect=lambda _, names: names),
		):
			export_id = self.run_export()
		self.assertEqual(self.read(export_id, "state"), "complete")
		self.assertIn(b"Claim-visible", self.path_for(export_id).read_bytes())
		self.assertTrue(all(call.args[0] == PI for call in self.can_export.call_args_list))

	def test_newer_snapshot_withholds_ledger_claim_before_writing_a_file(self):
		claim = "Expense Claim"
		self.route.return_value = False, ["unreadable"]
		self.entry.return_value = replace(
			self.gate, voucher_doctypes=(claim,), ledger_types=frozenset({claim})
		)
		self.stamp.side_effect = lambda company, conn=None: (1, BUILD + int(conn is not None), CLOCK)
		self.snap.build_version = BUILD + 1
		self.control.fetchmany.side_effect = self.one_chunk(_row("Claim-withheld", claim)) * 2
		with (
			patch.object(
				pcal_gate, "_index_doctypes", return_value=(frozenset({claim}), frozenset({"Supplier"}))
			),
			patch.object(
				pcal_gate, "ledger_types", return_value=pcal_gate.LedgerSet(frozenset(), (claim,), "error")
			) as ledger,
			patch.object(pcal_gate, "_role_access", side_effect=lambda doctype, **kw: doctype != claim),
			patch.object(pcal_gate.permissions, "visible_names", side_effect=lambda _, names: names),
			patch.object(metrics, "metrics_line") as line,
		):
			export_id = self.run_export()
		ledger.assert_called_once_with(
			self.company,
			BUILD + 1,
			frozenset({claim}),
			frozenset({"Supplier"}),
			self.gate.allowed_sides,
			user=self.gate.actor,
			conn=self.stream,
		)
		self.assert_failed(export_id, "export_not_permitted")
		self.assertEqual(self.read(export_id, "cause"), "row_gate")
		self.assertIsNone(self.read(export_id, "file_url"))
		self.assertEqual(list(self.temp_stage.iterdir()), [])
		line.assert_called_once_with(
			"export_refused",
			self.company,
			reason="ExportNotPermitted",
			cause="row_gate",
			ledger_types=(),
			ledger_withheld=("Expense_Claim",),
			ledger_guard="error",
		)

	def test_restricted_export_masks_use_the_intersected_ledger_set(self):
		claim = "Expense Claim"
		self.route.return_value = False, ["unreadable"]
		self.entry.return_value = replace(
			self.gate, voucher_doctypes=(claim,), ledger_types=frozenset({claim})
		)
		self.control.fetchmany.side_effect = self.one_chunk(_row("PI-visible")) * 2
		with (
			patch.object(
				pcal_gate, "_index_doctypes", return_value=(frozenset({claim, PI}), frozenset({"Supplier"}))
			),
			patch.object(
				pcal_gate, "ledger_types", return_value=pcal_gate.LedgerSet(frozenset(), (claim,), "ok")
			),
			patch.object(pcal_gate.permissions, "visible_names", side_effect=lambda _, names: names),
			patch.object(export, "_hidden_map", wraps=export._hidden_map) as hidden,
		):
			export_id = self.run_export()
		self.assertEqual(self.read(export_id, "state"), "complete")
		self.assertTrue(hidden.called)
		self.assertTrue(all(call.args[0].ledger_types == frozenset() for call in hidden.call_args_list))

	def test_restricted_export_refuses_an_unknown_voucher_type(self):
		missing = "PCal No Such Doctype"
		claim = "Expense Claim"
		# The real role check must load the missing DocType for this actor.
		self.user = f"pcal-export-{uuid4().hex}@example.com"
		self.route.return_value = False, [pcal_gate.EVALUATOR_ERROR]
		self.entry.return_value = replace(
			self.gate, actor=self.user, voucher_doctypes=(claim,), ledger_types=frozenset({claim})
		)
		row = _row("Unknown-claim", missing)

		def execute(query, _params=()):
			if query == self.source.sql:
				self.control.fetchmany.side_effect = self.one_chunk(row)

		self.control.execute.side_effect = execute
		with (
			patch.object(
				pcal_gate, "_index_doctypes", return_value=(frozenset({claim, missing}), frozenset())
			),
			patch.object(pcal_gate, "_role_read", return_value=False) as read,
			patch.object(pcal_gate, "has_unrestricted_read_access", return_value=True),
			patch.object(pcal_gate, "_ref_masked", return_value=False),
			patch.object(pcal_gate, "_report_guard", return_value=({}, "ok")) as snapshot_guard,
			patch.object(pcal_gate, "visible", wraps=pcal_gate.visible) as visible,
		):
			export_id = self.run_export()
		# The prescan fails before file creation, so the worker opens a new snapshot and retries once.
		self.assertEqual(read.call_args_list, [call("Customer"), call(claim, self.user)] * 2)
		guard_check = call(self.company, BUILD, frozenset({claim}), conn=self.stream)
		self.assertEqual(snapshot_guard.call_args_list, [guard_check, guard_check])
		row_check = call(
			missing, {"Unknown-claim"}, need_read=True, raise_on_failure=True, ledger_types=frozenset({claim})
		)
		self.assertEqual(visible.call_args_list, [row_check, row_check])
		self.assert_failed(export_id, "temporarily_unavailable")
		self.assertIsNone(self.read(export_id, "file_url"))
		self.assertEqual(list(self.temp_stage.iterdir()), [])

	def test_job_exports_visible_journal_with_invoice_export_permission(self):
		self.types.return_value = [frappe._dict(voucher_type=JE)]
		self.control.fetchmany.side_effect = self.one_chunk(_row("JE-fixture", JE))
		self.entry.return_value = replace(self.gate, voucher_doctypes=(JE,))
		self.can_export.side_effect = lambda doctype: doctype == PI
		export_id = self.run_export()
		self.assertEqual(self.read(export_id, "state"), "complete")
		self.assertIn(b"JE-fixture", self.path_for(export_id).read_bytes())
		self.can_export.assert_any_call(PI)

	def test_new_voucher_type_in_stream_passes_the_row_gate_without_export_permission(self):
		self.control.fetchmany.side_effect = self.one_chunk(_row("JE-fixture", JE))
		self.can_export.side_effect = lambda doctype: doctype == PI
		with patch.object(
			pcal_gate, "visible", side_effect=lambda _, names, **kw: (set(names), False)
		) as gate:
			export_id = self.run_export()
		self.assertEqual(self.read(export_id, "state"), "complete")
		self.assertIn(b"JE-fixture", self.path_for(export_id).read_bytes())
		gate.assert_any_call(JE, {"JE-fixture"}, need_read=True, raise_on_failure=True)
		self.can_export.assert_any_call(PI)

	def test_unrestricted_worker_refuses_if_invoice_export_was_removed_before_start(self):
		self.can_export.return_value = False
		with patch.object(metrics, "metrics_line") as line:
			self.assert_failed(self.run_export(), "export_not_permitted")
		self.open.assert_not_called()
		self.control.fetchmany.assert_not_called()
		self.can_export.assert_called_once_with(PI)
		self.assertEqual(list(self.temp_stage.iterdir()), [])
		line.assert_called_once_with(
			"export_refused",
			self.company,
			reason="ExportNotPermitted",
			cause="invoice_export",
			ledger_types=(),
			ledger_withheld=(),
			ledger_guard="none",
		)
		self.notice.assert_called_once_with(
			self.user,
			"You do not have permission to export this Payment Calendar list. Ask your administrator.",
		)

	def test_worker_rechecks_invoice_export_before_publication(self):
		self.types.return_value = [frappe._dict(voucher_type=JE)]
		self.control.fetchmany.side_effect = self.one_chunk(_row("JE-fixture", JE))
		self.entry.return_value = replace(self.gate, voucher_doctypes=(JE,))
		self.can_export.side_effect = lambda doctype: doctype == PI
		write = export_job._ExportRun.write

		def remove_export_right(run, args, estimated):
			count = write(run, args, estimated)
			self.assertEqual(count, 1)
			self.can_export.side_effect = None
			self.can_export.return_value = False
			return count

		with (
			patch.object(export_job._ExportRun, "write", remove_export_right),
			patch.object(export_job._ExportRun, "publish", autospec=True) as publish,
		):
			self.assert_failed(self.run_export(), "export_not_permitted")
			publish.assert_not_called()
		self.assertEqual(self.can_export.call_args_list, [call(PI), call(PI)])
		self.assertEqual(list(self.temp_stage.iterdir()), [])

	def company_party_gate(self, allowed_companies, read_values, *, book_party=None):
		self.gate = replace(self.gate, actor="_JPC2_company_permission_actor")
		self.entry.return_value = self.gate
		self.route.side_effect = self.real_route
		for name in ("_hook_reasons", "_read_reasons", "_mask_reasons"):
			self.enterContext(patch.object(pcal_gate, name, return_value=set()))
		self.enterContext(patch.object(pcal_gate, "_side_status", return_value=pcal_gate.OPEN))
		self.enterContext(patch.object(pcal_gate, "_has_sales_person_permission", return_value=False))
		self.enterContext(
			patch.object(pcal_gate, "get_server_script_map", return_value={"permission_query": {}})
		)
		if book_party:
			field = frappe._dict(fieldname="custom_pcal_company", options="Company")
			get_link_fields = Meta.get_link_fields

			def party_links(meta):
				if meta.name in ("Customer", "Supplier"):
					return [field] if meta.name == book_party else []
				return get_link_fields(meta)

			self.enterContext(patch_local("request_cache", defaultdict(dict)))
			self.enterContext(patch.object(Meta, "get_link_fields", party_links))
		else:
			self.enterContext(
				patch.object(
					pcal_gate,
					"_company_link_fields",
					side_effect=lambda doctype: ("company",) if doctype == "Employee" else (),
				)
			)
		permissions = self.enterContext(
			patch.object(
				pcal_gate,
				"get_user_permissions",
				side_effect=lambda user: (
					{"Company": [{"doc": company} for company in allowed_companies]}
					if user == self.gate.actor
					else {}
				),
			)
		)

		def select(query, params=(), *, conn=None):
			self.assertIs(conn, self.stream)
			self.control.execute.assert_any_call("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
			self.assertEqual(params[:2], (self.company, BUILD))
			if "JOIN `tabEmployee`" in query:
				return [frappe._dict(value=value) for value in read_values()]
			if "SELECT DISTINCT party_type" in query:
				return [] if book_party else [frappe._dict(party_type="Employee")]
			self.assertIn("SELECT DISTINCT voucher_type", query)
			return [] if book_party else [frappe._dict(voucher_type=PI)]

		return permissions, self.enterContext(patch.object(pcal_gate, "select", side_effect=select))

	def test_export_snapshot_company_permissions_gate_each_row(self):
		permissions, read = self.company_party_gate([self.company], lambda: [self.company, "Other company"])
		self.control.fetchmany.side_effect = (
			self.one_chunk(
				_row("PI-visible", party_type="Employee"), _row("PI-foreign", party_type="Employee")
			)
			* 2
		)

		def check_visible(doctype, names, **kwargs):
			rollback.assert_called_once_with()
			return (set(names) - {"PI-foreign"} if doctype == "Employee" else set(names), False)

		with (
			patch.object(frappe.db, "rollback", wraps=frappe.db.rollback) as rollback,
			patch.object(pcal_gate, "visible", side_effect=check_visible) as visible,
		):
			export_id = self.run_export()
		self.assertEqual(self.read(export_id, "state"), "complete")
		with self.path_for(export_id).open(encoding="utf-8-sig", newline="") as exported:
			_, row = csv.reader(exported)
		self.assertEqual(row[0], "PI-visible")
		visible.assert_any_call(
			"Employee", {"PI-visible", "PI-foreign"}, need_read=False, raise_on_failure=True
		)
		permissions.assert_called_once_with(self.gate.actor)
		self.assertEqual(sum("JOIN `tabEmployee`" in args.args[0] for args in read.call_args_list), 1)

	def test_export_snapshot_all_companies_allowed_streams_shared(self):
		other = "Other company"
		permissions, read = self.company_party_gate([self.company, other], lambda: [self.company, other])
		with patch.object(pcal_gate, "visible") as visible:
			export_id = self.run_export()
		self.assertEqual(self.read(export_id, "state"), "complete")
		with self.path_for(export_id).open(encoding="utf-8-sig", newline="") as exported:
			_, row = csv.reader(exported)
		self.assertEqual(row[0], "PI-fixture")
		visible.assert_not_called()
		permissions.assert_called_once_with(self.gate.actor)
		self.assertEqual(sum("JOIN `tabEmployee`" in args.args[0] for args in read.call_args_list), 1)

	def test_export_snapshot_evaluator_error_refuses_before_stream_with_reason(self):
		read_values = Mock(side_effect=RuntimeError("read failed"))
		permissions, _ = self.company_party_gate([self.company], read_values)
		with patch.object(metrics, "metrics_line") as log:
			export_id = self.run_export()
		self.assertEqual(self.read(export_id, "state"), "failed")
		self.assertEqual(self.read(export_id, "code"), "export_not_permitted")
		self.assertEqual([entry.args[0] for entry in self.alert.call_args_list], ["permission_drift"])
		log.assert_any_call(
			"export_gate_refused", self.company, route_reasons=[pcal_gate.DRIFT, pcal_gate.EVALUATOR_ERROR]
		)
		self.assertEqual(permissions.call_args_list, [call(self.gate.actor)] * 2)
		self.control.fetchmany.assert_not_called()
		self.assertEqual(list(self.temp_stage.iterdir()), [])

	def test_export_job_retries_transient_gate_error_without_drift(self):
		read_values = Mock(side_effect=[TemporarilyUnavailable, [self.company]])
		permissions, _ = self.company_party_gate([self.company], read_values)
		export_id = self.run_export()
		self.assertEqual(self.read(export_id, "state"), "complete")
		self.assertTrue(self.path_for(export_id).is_file())
		self.assertEqual(permissions.call_args_list, [call(self.gate.actor)] * 2)
		self.assertEqual(self.stream.close.call_count, 2)
		self.alert.assert_not_called()

	def test_export_snapshot_company_field_gates_book_only_rows(self):
		permissions, read = self.company_party_gate([self.company], Mock(), book_party="Supplier")
		self.control.fetchmany.side_effect = self.one_chunk(_row("PI-foreign")) * 2
		with patch.object(
			pcal_gate,
			"visible",
			side_effect=lambda doctype, names, **kw: (set() if doctype == "Supplier" else set(names), False),
		) as visible:
			export_id = self.run_export()
		self.assertEqual(self.read(export_id, "state"), "complete")
		self.assertEqual(self.read(export_id, "rows"), "0")
		self.assertTrue(self.path_for(export_id).is_file())
		visible.assert_any_call("Supplier", {"PI-foreign"}, need_read=False, raise_on_failure=True)
		permissions.assert_called_once_with(self.gate.actor)
		self.assertFalse(any("JOIN" in args.args[0] for args in read.call_args_list))

	def test_restricted_csv_omits_hidden_journal_without_export_permission(self):
		self.route.return_value = False, ["row_scope"]
		self.can_export.side_effect = lambda doctype: doctype == PI
		for doctypes in ((PI, JE), (PI,)):
			with self.subTest(doctypes=doctypes):
				self.types.return_value = [frappe._dict(voucher_type=doctype) for doctype in doctypes]
				self.control.fetchmany.side_effect = (
					self.one_chunk(_row("PI-visible"), _row("JE-hidden", JE)) * 2
				)
				self.can_export.reset_mock()
				with patch.object(
					pcal_gate,
					"visible",
					side_effect=lambda _, names, **kw: (set(names) - {"JE-hidden"}, False),
				):
					export_id = self.run_export()
				self.assertEqual(self.read(export_id, "state"), "complete")
				self.assertEqual(self.read(export_id, "rows"), "1")
				with self.path_for(export_id).open(encoding="utf-8-sig", newline="") as exported:
					_, row = csv.reader(exported)
				self.assertEqual(row[0], "PI-visible")
				self.can_export.assert_any_call(PI)

	def test_restricted_export_sort_ignores_hidden_types(self):
		self.route.return_value = False, ["row_scope"]
		self.args.update(sort="party", order="desc")
		self.types.return_value = [frappe._dict(voucher_type=doctype) for doctype in (PI, JE)]
		self.hidden.return_value = {"party": [JE]}
		self.control.fetchmany.side_effect = self.one_chunk(_row("PI-visible"), _row("JE-hidden", JE)) * 2
		with (
			patch.object(
				pcal_gate, "visible", side_effect=lambda _, names, **kw: (set(names) - {"JE-hidden"}, False)
			),
			patch.object(masks, "effective_sort", wraps=masks.effective_sort) as effective_sort,
		):
			export_id = self.run_export()
		self.assertEqual(self.read(export_id, "state"), "complete")
		effective_sort.assert_called_once()
		self.assertEqual(effective_sort.call_args.args[:4], ("party", "desc", {}, {PI}))
		with self.path_for(export_id).open(encoding="utf-8-sig", newline="") as exported:
			_, row = csv.reader(exported)
		self.assertEqual(row[0], "PI-visible")
		self.can_export.assert_any_call(PI)

	def test_restricted_visible_journal_exports_with_invoice_export_permission(self):
		self.route.return_value = False, ["row_scope"]
		self.types.return_value = [frappe._dict(voucher_type=JE)]
		self.can_export.side_effect = lambda doctype: doctype != JE
		self.control.fetchmany.side_effect = self.one_chunk(_row("JE-visible", JE)) * 2
		with patch.object(
			pcal_gate, "visible", side_effect=lambda _, names, **kw: (set(names), False)
		) as visible:
			export_id = self.run_export()
		self.assertEqual(self.read(export_id, "state"), "complete")
		self.assertIn(b"JE-visible", self.path_for(export_id).read_bytes())
		visible.assert_any_call(JE, {"JE-visible"}, need_read=True, raise_on_failure=True)
		self.can_export.assert_any_call(PI)

	def test_restricted_empty_export_requires_invoice_export_permission(self):
		self.route.return_value = False, ["row_scope"]
		self.control.fetchmany.side_effect = [[], []]
		self.can_export.return_value = False
		self.assert_failed(self.run_export(), "export_not_permitted")
		self.can_export.assert_called_once_with(PI)
		self.control.fetchmany.assert_not_called()
		self.assertEqual(list(self.temp_stage.iterdir()), [])

	def test_restricted_export_uses_the_snapshot_voucher_rule_for_overlapping_party_types(self):
		self.route.return_value = False, ["row_scope"]
		self.control.fetchmany.side_effect = self.one_chunk(_row("PI-fixture", party_type="Note")) * 2

		def visible(doctype, names, *, need_read, raise_on_failure):
			return (set(), True) if doctype == "Note" and need_read else (set(names), False)

		with (
			patch.object(
				pcal_gate, "indexed_voucher_types", return_value=frozenset({"Note"})
			) as voucher_types,
			patch.object(pcal_gate, "visible", side_effect=visible),
		):
			self.assert_failed(self.run_export(), "export_not_permitted")
		voucher_types.assert_called_once_with(self.company, BUILD, conn=self.stream)
		self.assertEqual(list(self.temp_stage.iterdir()), [])

	def test_restricted_export_checks_heartbeat_during_prescan(self):
		self.route.return_value = False, ["row_scope"]
		self.control.fetchmany.side_effect = [[_row("PI-first")], [_row("PI-next")], []]
		args = validate("export_list", **self.args)
		with (
			patch.object(export_job, "_Heartbeat") as heartbeat,
			patch.object(export_job._ExportRun, "_write_csv") as write_csv,
			patch.object(
				restricted,
				"visible_rows",
				side_effect=lambda _company, _side, batch, _scope, **kw: (batch, False),
			),
		):
			heartbeat.return_value.check.side_effect = [None, export_job._StopRun]
			run = export_job._ExportRun("pcx-0000000000000001", self.user)
			run.company = self.company
			with self.assertRaises(export_job._StopRun):
				run.write(args, 1)
		self.assertEqual(heartbeat.return_value.check.call_args_list, [call(), call()])
		self.assertEqual(self.control.fetchmany.call_args_list, [call(constants.EXPORT_CHUNK)] * 2)
		write_csv.assert_not_called()

	def test_two_exports_same_slug_distinct_files(self):
		first = self.path_for(self.run_export())
		self.control.fetchmany.side_effect = self.one_chunk()
		second = self.path_for(self.run_export())
		self.assertNotEqual(first, second)
		self.assertEqual(first.read_bytes(), second.read_bytes())

	def test_deadlock_fails_once_never_reraised(self):
		self.control.fetchmany.side_effect = [self.one_chunk()[0], frappe.QueryDeadlockError()]
		export_id, next_id = self.record(), self.record(user="_JPC2_next")
		export_job.admit(self.user, export_id)
		self.cache.set(self.slots[1], "held")
		self.cache.execute_command("RPUSH", self.wait, next_id)
		self.run_export(export_id)
		self.assert_failed(export_id, "temporarily_unavailable")
		self.assertEqual(self.cache.mget(self.slots), [next_id.encode(), b"held"])
		self.enqueue.assert_called_once_with("_JPC2_next", next_id, self.args, 1)
		export_job.run_export(self.user, export_id, self.args, 1)
		self.notice.assert_called_once()

	def test_rerun_by_kick_restarts_never_appends(self):
		export_id = self.record(attempt=1)
		old = self.temp_stage / "interrupted.csv.part"
		old.write_bytes(b"unfinished data")
		export_job.kick(export_id)
		self.assertEqual(self.read(export_id, "attempt"), "2")
		path = self.path_for(self.run_export(export_id))
		self.assertNotIn(old.read_bytes(), path.read_bytes())
		self.assertEqual(path.read_bytes().count(b"PI-fixture"), 1)

	def test_failure_deletes_partial_and_notifies(self):
		self.control.fetchmany.side_effect = [self.one_chunk()[0], JobTimeoutException()]
		self.assert_failed(self.run_export())
		self.assertEqual(list(self.temp_stage.iterdir()), [])
		self.stream.close.assert_called_once()

	def test_job_refreshes_access_and_gates_before_read(self):
		order = Mock()
		for name, stub in (
			("refresh", self.refresh),
			("entry", self.entry),
			("route", self.route),
			("open", self.open),
		):
			order.attach_mock(stub, name)
		with patch.object(frappe.db, "rollback", wraps=frappe.db.rollback) as rollback:
			order.attach_mock(rollback, "rollback")
			self.run_export()
		self.assertEqual(
			[entry[0] for entry in order.mock_calls],
			["refresh", "entry", "route", "open", "rollback", "refresh", "entry"],
		)

	def test_failure_rollback_before_file_row_check(self):
		order = Mock()
		with (
			patch.object(frappe.db, "rollback", wraps=frappe.db.rollback) as rollback,
			patch.object(export_job, "_discard_disk", wraps=export_job._discard_disk) as discard,
			patch.object(file_controller.File, "after_insert", side_effect=RuntimeError),
		):
			order.attach_mock(rollback, "rollback")
			order.attach_mock(discard, "discard")
			self.assert_failed(self.run_export())
		self.assertEqual([entry[0] for entry in order.mock_calls][-2:], ["rollback", "discard"])

	def test_slot_expired_in_queue_reclaimed_by_job(self):
		export_id = self.record(attempt=1)
		self.run_export(export_id)
		self.assertTrue(self.path_for(export_id).is_file())

	def test_slot_expired_and_taken_job_rejoins_head(self):
		export_id = self.record(attempt=1)
		for slot in self.slots:
			self.cache.set(slot, "held")
		later = self.record(user="_JPC2_later")
		self.cache.execute_command("RPUSH", self.wait, later)
		self.run_export(export_id)
		self.assertEqual(self.waiting(), [export_id, later])
		self.assertEqual(self.read(export_id, "state"), "queued")
		self.notice.assert_not_called()
		self.cache.delete(self.slots[0])
		export_job.dispatch_next()
		self.enqueue.assert_called_once_with(self.user, export_id, self.args, 2)

	def test_export_updating_unknown_fails_retryable(self):
		for value in (None, updating.TooLarge(None)):
			with self.subTest(value=value):
				self.snap.updating = value
				self.notice.reset_mock()
				self.alert.reset_mock()
				self.assert_failed(self.run_export(), "temporarily_unavailable")
		self.control.fetchmany.assert_not_called()

	def test_export_file_url_not_own_path_fails_cleanly(self):
		prior = self.path_for(self.run_export())
		self.control.fetchmany.side_effect = self.one_chunk()
		self.notice.reset_mock()
		insert = file_controller.File.insert

		def duplicate(doc, *args, **kwargs):
			result = insert(doc, *args, **kwargs)
			if not doc.is_folder:
				frappe.db.set_value("File", doc.name, "file_url", f"/private/files/{prior.name}")
			return result

		before = self.names.copy()
		with patch.object(file_controller.File, "insert", duplicate):
			self.assert_failed(self.run_export())
		for rand in self.names - before:
			self.assertEqual(list(prior.parent.glob(f"*-{rand}*.csv")), [])
		self.assertTrue(prior.is_file())
		self.assertEqual(list(self.temp_stage.iterdir()), [])
		self.assertEqual(frappe.db.count("File", {"file_url": f"/private/files/{prior.name}"}), 1)

	def test_heartbeat_during_long_statement(self):
		export_id = self.record()
		export_job.admit(self.user, export_id)
		start = int(export_job.time())
		clock = Mock(return_value=start)

		def slow_statement(*_args):
			if self.control.fetchmany.call_count > 1:
				return []
			pulse = thread.call_args.kwargs["target"]

			def ticks(_interval):
				clock.return_value += constants.EXPORT_HEARTBEAT_S
				# After more than one stale window, a status poll still sees a live run.
				if clock.return_value - start > constants.EXPORT_STALE_S:
					export_job.kick(export_id)
					self.assertEqual(self.read(export_id, "state"), "running")
					return True
				return False

			with patch.object(pulse.__self__.done, "wait", side_effect=ticks):
				pulse()
			return self.one_chunk()[0]

		self.control.fetchmany.side_effect = slow_statement
		with patch.object(export_job, "Thread") as thread, patch.object(export_job, "time", clock):
			self.run_export(export_id)
		self.assertEqual(self.read(export_id, "state"), "complete")

	def test_exclusive_stage_create_leaves_existing_part(self):
		rand = "1234567890abcdef"
		request = validate("export_list", **self.args)
		name = f"{csv_writer.file_slug(request, CLOCK)}-{rand}{export_job.file_mark(rand)}.csv.part"
		existing = self.temp_stage / name
		existing.write_bytes(b"existing file")
		with patch.object(export_job, "token_hex", side_effect=lambda n: rand if n == 8 else "test-run"):
			self.assert_failed(self.run_export())
		self.assertEqual(existing.read_bytes(), b"existing file")

	def test_restricted_export_checks_sales_scope_and_serializes_visible_rows(self):
		self.args["side"] = "receivable"
		self.route.return_value = (False, ["row_scope"])
		scope = restricted.SalesPersonScope(frozenset({"visible"}), frozenset())
		row = _row("SI-visible", "Sales Invoice", party="visible", party_type="Customer")
		hidden_row = _row("SI-hidden", "Sales Invoice", party="hidden", party_type="Customer")
		self.control.fetchmany.side_effect = self.one_chunk(row, hidden_row) * 2
		with (
			patch.object(restricted, "sales_person_scope", return_value=scope) as sales_scope,
			patch.object(pcal_gate, "visible", side_effect=lambda _, names, **kw: (set(names), False)),
		):
			path = self.path_for(self.run_export())
		sales_scope.assert_called_once_with(self.user)
		self.assertIn(b"SI-visible", path.read_bytes())
		self.assertNotIn(b"SI-hidden", path.read_bytes())

	def test_export_survives_company_purge(self):
		export_id = self.run_export()
		path = self.path_for(export_id)
		purge.purge_redis(self.company)
		self.assertEqual(self.read(export_id, "state"), "complete")
		self.assertTrue(path.is_file())

	def use_maintenance(self):
		state = {"on": False}
		self.enterContext(patch.object(switches, "maintenance_on", side_effect=lambda: state["on"]))
		return state

	def assert_yielded(self, export_id):
		self.assertEqual(self.read(export_id, "state"), "queued")
		self.assertEqual(self.read(export_id, "yield"), "maintenance")
		self.assertEqual(self.read(export_id, "attempt"), "1")
		for field in ("run", "heartbeat", "progress"):
			self.assertIsNone(self.read(export_id, field))
		self.assertEqual(self.waiting(), [export_id])
		self.assertEqual(self.cache.mget(self.slots), [None, None])
		self.assertEqual(list(self.temp_stage.iterdir()), [])
		self.notice.assert_not_called()
		self.assertEqual(self.alert.call_args_list, [])

	def test_export_started_in_maintenance_yields_before_the_snapshot(self):
		state = self.use_maintenance()
		state["on"] = True
		with patch.object(export_job._ExportRun, "fail") as fail:
			export_id = self.run_export()
		fail.assert_not_called()
		self.assert_yielded(export_id)
		self.stream.cursor.assert_not_called()
		self.open.assert_not_called()

	def test_maintenance_yield_writes_one_metrics_line(self):
		state = self.use_maintenance()
		state["on"] = True
		with patch.object(metrics, "metrics_line") as line:
			self.run_export()
		line.assert_called_once_with("export", "", outcome="yielded", reason="maintenance")

	def test_running_export_yields_to_maintenance_within_one_chunk(self):
		state = self.use_maintenance()
		export_id = self.record()
		export_job.admit(self.user, export_id)
		self.cache.expire(keys.export_status_key(export_id), 100)
		self.cache.expire(keys.export_user_key(self.user), 100)
		chunks = [self.one_chunk()[0], [_row("PI-second")], []]

		def fetch(_size):
			rows = chunks.pop(0)
			state["on"] = True
			return rows

		self.control.fetchmany.side_effect = fetch
		with patch.object(export_job._ExportRun, "fail") as fail:
			self.run_export(export_id)
		fail.assert_not_called()
		self.assert_yielded(export_id)
		self.assertEqual(len(chunks), 2)
		self.stream.close.assert_called_once()
		retention_ms = int(export.retention().total_seconds()) * 1000
		self.assertGreater(
			self.cache.execute_command("PTTL", keys.export_status_key(export_id)), retention_ms - 60_000
		)
		self.assertGreater(
			self.cache.execute_command("PTTL", keys.export_user_key(self.user)),
			constants.EXPORT_USER_TTL_S * 1000 - 60_000,
		)

	def test_maintenance_checked_at_most_once_a_second(self):
		rows = self.one_chunk()[0]
		self.control.fetchmany.side_effect = [rows, rows, rows, []]
		with (
			patch.object(switches, "maintenance_on", return_value=False) as check,
			patch.object(switches, "monotonic", return_value=100.0),
		):
			export_id = self.run_export()
		self.assertEqual(self.read(export_id, "state"), "complete")
		# The start check, one loop check and the dispatch_next after the export ends.
		self.assertEqual(check.call_count, 3)
		self.control.fetchmany.side_effect = [rows, rows, rows, []]
		ticks = iter(range(1000, 2000, 2))
		with (
			patch.object(switches, "maintenance_on", return_value=False) as check,
			patch.object(switches, "monotonic", side_effect=lambda: next(ticks)),
		):
			self.run_export()
		self.assertEqual(check.call_count, 5)  # start, three loop checks, dispatch_next

	def test_yielded_export_completes_after_a_long_window_with_the_same_rows(self):
		baseline = self.path_for(self.run_export()).read_bytes()
		self.notice.reset_mock()
		self.control.fetchmany.side_effect = self.one_chunk()
		state = self.use_maintenance()
		state["on"] = True
		export_id = self.run_export()
		self.assert_yielded(export_id)
		self.save(
			export_id, queued_at=(CLOCK - timedelta(seconds=constants.EXPORT_WAIT_MAX_S + 7200)).isoformat()
		)
		state["on"] = False
		export_job.kick(export_id)
		self.assertEqual(self.read(export_id, "state"), "queued")
		self.enqueue.assert_called_once_with(self.user, export_id, self.args, 2)
		self.control.fetchmany.side_effect = self.one_chunk()
		export_job.run_export(self.user, export_id, self.args, 2)
		self.assertEqual(self.read(export_id, "state"), "complete")
		self.assertIsNone(self.read(export_id, "yield"))
		self.assertEqual(self.path_for(export_id).read_bytes(), baseline)

	def test_yielded_export_survives_clear_cache_and_completes(self):
		state = self.use_maintenance()
		state["on"] = True
		export_id = self.run_export()
		self.assert_yielded(export_id)
		frappe.clear_cache()
		self.assert_yielded(export_id)
		self.assertIsNotNone(self.cache.get(keys.export_user_key(self.user)))
		state["on"] = False
		export_job.kick(export_id)
		self.enqueue.assert_called_once_with(self.user, export_id, self.args, 2)
		self.control.fetchmany.side_effect = self.one_chunk()
		export_job.run_export(self.user, export_id, self.args, 2)
		self.assertEqual(self.read(export_id, "state"), "complete")
		self.assertTrue(self.path_for(export_id).is_file())

	def test_restricted_prescan_yields_to_maintenance(self):
		state = self.use_maintenance()
		self.route.return_value = False, ["row_scope"]
		# A bounded source: if the yield check is ever skipped, the test fails instead of hanging.
		rows = [[_row("PI-first")], [_row("PI-second")], []]

		def fetch(_size):
			state["on"] = True
			return rows.pop(0)

		self.control.fetchmany.side_effect = fetch
		with (
			patch.object(export_job._ExportRun, "_write_csv") as write_csv,
			patch.object(
				restricted,
				"visible_rows",
				side_effect=lambda _company, _side, batch, _scope, **kw: (batch, False),
			),
		):
			export_id = self.run_export()
		write_csv.assert_not_called()
		self.assertEqual(self.control.fetchmany.call_count, 1)
		self.assert_yielded(export_id)

	def test_no_yield_after_the_write(self):
		state = self.use_maintenance()
		chunks = [self.one_chunk()[0], []]

		def fetch(_size):
			rows = chunks.pop(0)
			# Maintenance starts once the last chunk is read: no loop check follows it.
			state["on"] = not chunks
			return rows

		self.control.fetchmany.side_effect = fetch
		ticks = iter(range(1000, 100000, 2))
		with patch.object(switches, "monotonic", side_effect=lambda: next(ticks)):
			export_id = self.run_export()
		self.assertEqual(self.read(export_id, "state"), "complete")
		self.assertIsNone(self.read(export_id, "yield"))
		path = self.path_for(export_id)
		self.assertTrue(path.is_file())
		self.assertEqual(frappe.db.count("File", {"file_name": path.name}), 1)
		self.assertEqual(path.read_bytes().count(b"PI-fixture"), 1)

	def test_yield_after_fail_stale_leaves_the_export_failed(self):
		state = self.use_maintenance()
		export_id = self.record()
		export_job.admit(self.user, export_id)

		rows = [[_row("PI-x")], [_row("PI-y")], []]

		def fetch(_size):
			self.save(export_id, state="failed", code="internal_error")
			state["on"] = True
			return rows.pop(0)

		self.control.fetchmany.side_effect = fetch
		with patch.object(export_job._Heartbeat, "check"):
			self.run_export(export_id)
		self.assertEqual(self.read(export_id, "state"), "failed")
		self.assertIsNone(self.read(export_id, "yield"))
		self.assertEqual(self.waiting(), [])
		self.assertEqual(list(self.temp_stage.iterdir()), [])
		self.notice.assert_not_called()

	def test_yield_after_a_takeover_leaves_the_new_run_unchanged(self):
		state = self.use_maintenance()
		export_id = self.record()
		export_job.admit(self.user, export_id)

		rows = [[_row("PI-x")], [_row("PI-y")], []]

		def fetch(_size):
			self.save(export_id, run="new-run", heartbeat=int(export_job.time()))
			state["on"] = True
			return rows.pop(0)

		self.control.fetchmany.side_effect = fetch
		with patch.object(export_job._Heartbeat, "check"):
			self.run_export(export_id)
		self.assertEqual(self.read(export_id, "state"), "running")
		self.assertEqual(self.read(export_id, "run"), "new-run")
		self.assertIsNone(self.read(export_id, "yield"))
		self.assertEqual(self.cache.get(self.slots[0]), export_id.encode())
		self.assertEqual(self.waiting(), [])
		self.assertEqual(list(self.temp_stage.iterdir()), [])

	def test_stop_key_alone_keeps_exports_running(self):
		with patch.object(switches, "_stopped_by_config", return_value=True):
			self.assertFalse(switches.jobs_allowed())
			self.assertFalse(switches.maintenance_on())
			export_id = self.run_export()
			self.assertEqual(self.read(export_id, "state"), "complete")
			orphan = self.record()
			export_job.kick(orphan)
			self.enqueue.assert_called_once_with(self.user, orphan, self.args, 1)


class TestExportJanitorQuery(TestCase):
	def test_expired_files_query_is_bounded(self):
		with (
			patch.object(frappe.cache, "get_value", return_value=None),
			patch.object(frappe.db, "sql", return_value=[]) as sql,
		):
			export_job._expired_files()
		query, params = sql.call_args.args
		self.assertRegex(query, r"\bLIMIT %s\b")
		self.assertEqual(params[-1], 500)

	def test_full_batch_advances_past_files_the_janitor_cannot_delete(self):
		batch = [frappe._dict(name=f"file-{index:03}") for index in range(500)]
		next_batch = [frappe._dict(name="file-500")]
		with (
			patch.object(frappe.cache, "get_value", side_effect=[None, "file-499"]),
			patch.object(frappe.cache, "set_value") as save,
			patch.object(frappe.cache, "delete_value") as reset,
			patch.object(frappe.db, "sql", side_effect=[batch, next_batch]) as sql,
		):
			self.assertEqual(export_job._expired_files(), batch)
			self.assertEqual(export_job._expired_files(), next_batch)
		query, params = sql.call_args.args
		self.assertIn("name > %s", query)
		self.assertEqual(params[-2:], ("file-499", 500))
		save.assert_called_once()
		self.assertEqual(save.call_args.args[1], "file-499")
		reset.assert_called_once_with(save.call_args.args[0])


class TestExportJanitor(_FileCase, TestCase):
	def setUp(self):
		super().setUp()
		system_settings = frappe.get_system_settings
		self.enterContext(
			patch.object(
				frappe,
				"get_system_settings",
				side_effect=lambda field: (
					48 if field == "delete_background_exported_reports_after" else system_settings(field)
				),
			)
		)
		expired = export_job._expired_files
		self.enterContext(
			patch.object(
				export_job,
				"_expired_files",
				side_effect=lambda: [row for row in expired() if row.name in self.delete_later],
			)
		)
		self.enterContext(patch.object(export_job, "_kick_waiting"))
		self.enterContext(patch.object(export_job, "_sweep_orphaned_exports"))
		self.enterContext(patch.object(frappe, "enqueue"))

	def file(self, *, marked=True, age=49, url=None, link=False, content=None, thumbnail=None):
		content = content if content is not None else self.company.encode()
		rand = self.next_token(8)
		mark = export_job.file_mark(rand) if marked else "0" * 16
		path = Path(frappe.get_site_path("private", "files", f"fixture-{rand}{mark}.csv"))
		self.created_files.add(path)
		if link:
			target = self.temp_stage / "keep"
			target.write_bytes(b"keep")
			path.symlink_to(target)
		else:
			path.write_bytes(content)
		doc = frappe.get_doc(
			{
				"doctype": "File",
				"name": f"_JPC2_{uuid4().hex}",
				"file_name": path.name,
				"is_private": 1,
				"is_folder": 0,
				"folder": f"Home/{constants.EXPORT_FOLDER}",
				"file_url": url or f"/private/files/{path.name}",
				"thumbnail_url": thumbnail,
				"content_hash": md5(content, usedforsecurity=False).hexdigest(),
			}
		)
		doc.set_user_and_timestamp()
		doc.creation = CLOCK - timedelta(hours=age)
		doc.db_insert()
		self.delete_later.append(doc.name)
		frappe.db.commit()
		return doc, path

	def test_stage_directory_rejects_symlink(self):
		link = self.temp_stage / "stage"
		link.symlink_to(self.temp_stage, target_is_directory=True)
		with patch.object(frappe, "get_site_path", return_value=str(link)), self.assertRaises(OSError):
			self.real_stage()

	def test_janitor_deletes_marked_file_and_path(self):
		doc, path = self.file()
		export_job.janitor()
		self.assertFalse(frappe.db.exists("File", doc.name))
		self.assertFalse(path.exists())

	def test_janitor_keeps_user_upload_with_matching_prefix(self):
		doc, path = self.file(marked=False)
		export_job.janitor()
		self.assertTrue(frappe.db.exists("File", doc.name))
		self.assertTrue(path.exists())

	def test_janitor_sweeps_old_part_files(self):
		old, new = (self.temp_stage / name for name in ("old.csv.part", "new.csv.part"))
		for item in (old, new):
			item.touch()
		now = export_job.time()
		os.utime(old, (now - 8000, now - 8000))
		os.utime(new, (now, now))
		export_job.janitor()
		self.assertFalse(old.exists())
		self.assertTrue(new.exists())

	def test_retention_default_48(self):
		with patch.object(frappe, "get_system_settings", return_value=None):
			self.assertEqual(export.retention(), timedelta(hours=48))

	def test_janitor_keeps_path_shared_by_other_file_row(self):
		self.test_janitor_shared_url_no_delete_doc_file_kept_after_commit()

	def test_janitor_skips_bad_file_url_or_link_and_alerts(self):
		for values in ({"url": "/private/files/unrelated.csv"}, {"link": True}):
			with self.subTest(values=values):
				doc, path = self.file(**values)
				export_job.janitor()
				self.assertTrue(frappe.db.exists("File", doc.name))
				self.assertTrue(path.exists())
				self.alert.assert_called_with("export_failed", "", "janitor_path")

	def test_janitor_verifies_mark_with_fallback_secret(self):
		with patch.dict(frappe.local.conf, {"encryption_key": None}):
			doc, path = self.file()
		with patch.dict(frappe.local.conf, {"encryption_key": "test-key-rotation"}):
			export_job.janitor()
		self.assertFalse(path.exists())
		self.assertFalse(frappe.db.exists("File", doc.name))

	def test_janitor_disk_state_after_commit(self):
		doc, path = self.file()
		with patch.object(frappe.db, "commit", side_effect=RuntimeError):
			export_job.janitor()
		frappe.db.rollback()
		self.assertTrue(frappe.db.exists("File", doc.name))
		self.assertEqual(path.exists(), current_major() == "16")
		export_job.janitor()
		self.assertFalse(frappe.db.exists("File", doc.name))
		self.assertFalse(path.exists())

	def test_janitor_shared_url_no_delete_doc_file_kept_after_commit(self):
		doc, path = self.file()
		other, _ = self.file(url=doc.file_url, content=b"different bytes", age=0)
		with patch.object(frappe, "delete_doc", wraps=frappe.delete_doc) as delete:
			export_job.janitor()
		delete.assert_not_called()
		self.assertTrue(path.exists())
		self.assertTrue(all(frappe.db.exists("File", name) for name in (doc.name, other.name)))
		self.alert.assert_called_once_with("export_failed", "", "janitor_shared_url")

	def test_janitor_bad_path_no_delete_doc(self):
		self.file(link=True)
		with patch.object(frappe, "delete_doc", wraps=frappe.delete_doc) as delete:
			export_job.janitor()
		delete.assert_not_called()

	def test_janitor_deletes_identical_exports_sharing_content_hash(self):
		pairs = [self.file(), self.file()]
		self.assertEqual(pairs[0][0].content_hash, pairs[1][0].content_hash)
		export_job.janitor()
		for doc, path in pairs:
			self.assertFalse(frappe.db.exists("File", doc.name))
			self.assertFalse(path.exists())
		self.alert.assert_not_called()

	def test_janitor_shared_hash_keeps_other_rows_file(self):
		doc, path = self.file()
		newer, other_path = self.file(age=0)
		export_job.janitor()
		self.assertFalse(frappe.db.exists("File", doc.name))
		self.assertFalse(path.exists())
		self.assertTrue(frappe.db.exists("File", newer.name))
		self.assertTrue(other_path.is_file())
