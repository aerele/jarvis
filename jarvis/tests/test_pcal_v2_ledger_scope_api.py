"""PR-B lite API, export timelines and query counts. Run on test_jarvis."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import closing, contextmanager
from datetime import timedelta
from hashlib import md5
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch
from uuid import uuid4

import frappe
from frappe.core.doctype.user_permission.user_permission import get_user_permissions
from frappe.utils import CallbackManager
from frappe.utils.response import download_private_file
from pymysql.err import ProgrammingError
from rq.timeouts import JobTimeoutException
from werkzeug.exceptions import Forbidden
from werkzeug.test import EnvironBuilder

from jarvis.payment_calendar import access, api_v2, lifecycle, pcal_gate, permissions, read_log, visibility
from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.v2 import args, constants, errors, export, export_job, jobs, keys, restricted
from jarvis.tests._frappe_local import patch_local
from jarvis.tests.pcal_v2_majors import current_major
from jarvis.tests.pcal_v2_open_fixtures import BUILD, CLOCK, TODAY, freeze_site_time
from jarvis.tests.test_pcal_v2_ledger_scope import PLE, REFUSED, LedgerScopeCase

TEMPORARY = {"ok": False, "state": "unavailable", "code": "temporarily_unavailable", "retryable": True}
EXPORT_REFUSAL = (
	"Your User Permissions limit access to the ledger entries for this export. Ask your administrator."
)
LIST_ARGS = {"kind": "open_bucket", "side": "receivable", "bucket": "this_month"}
PERMISSION_INSERT = """
INSERT INTO `tabUser Permission` (name, user, `allow`, for_value, apply_to_all_doctypes, hide_descendants)
VALUES (%s, %s, %s, %s, 1, 1)
"""


class TestLedgerScopeWave3(TestCase):
	def setUp(self):
		self.db = self.enterContext(patch_local("db", Mock(after_commit=CallbackManager())))
		self.db.after_rollback = CallbackManager()
		self.db.OperationalError = type("OperationalError", (Exception,), {})
		self.enterContext(patch_local("flags", frappe._dict()))

	def test_bulk_permission_events_queue_once_per_user_per_commit(self):
		with (
			patch.object(lifecycle, "_purge"),
			patch.object(frappe, "get_installed_apps", return_value=["erpnext"]),
			patch.object(export_job, "enqueue_revocation") as enqueue,
		):
			for actor in ("one", "two", "one", "two", "one"):
				lifecycle.on_permission_change(SimpleNamespace(user=actor, get_doc_before_save=lambda: None))
			enqueue.assert_not_called()
			self.db.after_commit.run()
			self.assertCountEqual(enqueue.call_args_list, [call("one"), call("two")])

			enqueue.reset_mock()
			event = SimpleNamespace(user="one", get_doc_before_save=lambda: None)
			lifecycle.on_permission_change(event)
			self.db.after_commit.reset()
			self.db.after_rollback.run()
			enqueue.assert_not_called()
			lifecycle.on_permission_change(event)
			self.db.after_commit.run()
			enqueue.assert_called_once_with("one")

	def test_import_commits_share_waiting_job_and_allow_job_after_start(self):
		pending = {}

		def reserve(key, token, *, nx, ex):
			self.assertTrue(nx)
			self.assertGreater(ex, 0)
			if key in pending:
				return False
			pending[key] = token
			return True

		def clear(_script, _count, key, token):
			if pending.get(key) == token:
				del pending[key]

		def commit_permission_event():
			lifecycle.on_permission_change(event)
			self.db.after_commit.run()
			self.db.after_rollback.reset()

		def read_exports(*args, **kwargs):
			self.assertFalse(pending)
			commit_permission_event()
			return []

		event = SimpleNamespace(user="one", get_doc_before_save=lambda: None)
		cache = Mock(make_key=lambda key: key, set=Mock(side_effect=reserve), eval=Mock(side_effect=clear))
		with (
			patch.object(frappe, "cache", cache),
			patch.object(frappe, "get_installed_apps", return_value=["erpnext"]),
			patch.object(frappe, "enqueue") as enqueue,
			patch.object(frappe, "get_all", side_effect=read_exports),
			patch.object(lifecycle, "_purge"),
			patch.object(metrics, "flush_alerts"),
		):
			for _ in range(3):  # Frappe Data Import commits each permission row.
				commit_permission_event()
			self.assertEqual(enqueue.call_count, 1)
			first = enqueue.call_args.kwargs
			export_job.revoke_scoped(first["user"], queue_token=first["queue_token"])
			self.assertEqual(enqueue.call_count, 2)
			self.assertNotEqual(first["job_id"], enqueue.call_args.kwargs["job_id"])

	def test_enqueue_failure_releases_its_queue_marker(self):
		cache = Mock(make_key=lambda key: key)
		with (
			patch.object(frappe, "cache", cache),
			patch.object(frappe, "enqueue", side_effect=OSError("queue down")) as enqueue,
			self.assertRaisesRegex(OSError, "queue down"),
		):
			export_job.enqueue_revocation("one")
		cache.eval.assert_called_once()
		self.assertEqual(cache.eval.call_args.args[2:], cache.set.call_args.args)
		self.assertEqual(cache.set.call_args.args[1], enqueue.call_args.kwargs["queue_token"])

	def test_revocation_failure_has_its_own_alert_window(self):
		with (
			patch_local(metrics.LOCAL_QUEUE, {}) as queued,
			patch.object(frappe, "get_all", return_value=[SimpleNamespace(file_name="signed.csv")]),
			patch.object(export_job, "is_jarvis_file", return_value=True),
			patch.object(export_job, "_delete_export", side_effect=OSError("bad path")),
			patch.object(metrics, "flush_alerts"),
		):
			metrics.queue_alert("export_failed", "", "janitor_path")
			export_job.revoke_scoped("one")
			self.assertEqual(
				queued,
				{
					("export_failed", read_log.SITE_DIGEST): "janitor_path",
					("export_revoke_failed", read_log.SITE_DIGEST): "revoke class=OSError",
				},
			)

	def test_calendar_has_no_global_file_or_download_hook(self):
		from jarvis import hooks

		overrides = getattr(hooks, "override_doctype_class", {})
		self.assertNotIn("jarvis.payment_calendar.v2.export_job.CalendarExportFile", overrides.values())
		self.assertNotIn(
			"jarvis.payment_calendar.v2.export_job.prevent_download_caching", hooks.after_request
		)

	def test_migrate_query_error_logs_and_defers_alert_write(self):
		with (
			patch.object(frappe, "get_installed_apps", return_value=["erpnext"]),
			patch.object(frappe, "get_all", side_effect=ValueError("private details")),
			patch.object(frappe, "logger") as logger,
			patch.object(metrics, "queue_alert") as queue,
			patch.object(metrics, "flush_alerts", side_effect=OSError) as flush,
		):
			lifecycle.enqueue_retained_export_revocations()
			self.assertEqual(
				logger.return_value.warning.call_args.args,
				("Payment Calendar export revocation stage=%s class=%s", "migrate", "ValueError"),
			)
			queue.assert_called_once_with("export_revoke_failed", "", "migrate class=ValueError")
			flush.assert_not_called()
			self.db.after_commit.run()
			flush.assert_called_once_with()

	def test_no_permissions_skip_party_and_link_reads_after_lock(self):
		with (
			patch("erpnext.accounts.utils.get_party_types_from_account_type") as parties,
			patch.object(frappe, "get_all") as get_all,
			patch("erpnext.accounts.utils.get_link_fields_grouped_by_option") as links,
		):
			self.db.sql.return_value = []
			self.assertFalse(pcal_gate.ledger_scoped("Company", "reader", lock=True))
			self.db.sql.assert_called_once()
			self.assertIn("LOCK IN SHARE MODE", self.db.sql.call_args.args[0])
			parties.assert_not_called()
			get_all.assert_not_called()
			links.assert_not_called()

	def test_ledger_rule_uses_account_party_type_helper(self):
		self.db.sql.return_value = [frappe._dict(allow="Customer", applicable_for="Sales Invoice")]
		with (
			patch(
				"erpnext.accounts.utils.get_party_types_from_account_type", return_value=["Customer"]
			) as parties,
			patch("erpnext.accounts.utils.get_link_fields_grouped_by_option", return_value={}),
		):
			self.assertTrue(pcal_gate.ledger_scoped("Company", "reader"))
			parties.assert_called_once_with(("in", pcal_gate.SIDES))

	def test_publication_supports_both_isolation_variable_names(self):
		for variable in ("transaction_isolation", "tx_isolation"):
			with self.subTest(variable=variable):
				self.db.reset_mock()
				isolation = ("READ-COMMITTED",)
				read = [call.sql("SELECT @@SESSION.transaction_isolation")]
				values = [(isolation,)]
				if variable == "tx_isolation":
					read.append(call.sql("SELECT @@SESSION.tx_isolation"))
					values.insert(0, self.db.OperationalError(1193, "Unknown system variable"))
				self.db.sql.side_effect = [*values, (), ()]

				export_job._begin_publication()

				self.assertEqual(
					self.db.mock_calls,
					[
						*read,
						call.sql("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ"),
						call.rollback(),
						call.sql(f"SET SESSION {variable} = %s", isolation),
					],
				)

	def test_publication_preserves_rollback_error_if_restore_fails(self):
		rollback_error = OSError("rollback")
		self.db.rollback.side_effect = rollback_error
		self.db.sql.side_effect = [(("READ-COMMITTED",),), (), OSError("restore")]
		with self.assertRaises(OSError) as failure:
			export_job._begin_publication()
		self.assertIs(failure.exception, rollback_error)
		self.assertEqual(self.db.sql.call_count, 3)

	def test_orphan_sweep_globs_only_export_name_candidates(self):
		with TemporaryDirectory() as directory:
			root = Path(directory)
			names = ("report.csv", "report-" + "0" * 31 + ".csv", "export-" + "0" * 32 + ".csv")
			for name in names:
				(root / name).touch()
			with (
				patch.object(frappe, "get_site_path", return_value=directory),
				patch.object(export_job, "is_jarvis_file", return_value=False) as verify,
			):
				export_job._sweep_orphaned_exports()
			verify.assert_called_once_with(names[-1])


class TestLedgerScopeAPI(LedgerScopeCase, TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.peer_company = cls.fx._make_company(cls.fx._peer)
		# The export worker rolls back before it starts publication.
		frappe.db.commit()

	def setUp(self):
		super().setUp()
		self.enterContext(freeze_site_time(CLOCK, export, export_job, connection_clock=True))
		self.stage = Path(self.enterContext(TemporaryDirectory()))
		self.enterContext(patch.object(export_job, "stage_dir", return_value=self.stage))
		self.enterContext(patch.object(jobs, "enqueue_export", return_value=True))
		self.enterContext(patch.object(export_job, "_send_email"))
		self.enterContext(patch.object(export, "make_access_log"))
		self.enterContext(patch.object(export_job, "dispatch_next"))
		self.notice = self.enterContext(patch.object(export_job, "_notice"))
		self.status_ids = []
		self.files = []
		self.role_changes = {}
		self.alerts = {
			("export_failed", self.company): set(self.alert_names("export_failed", self.company)),
		}

	def tearDown(self):
		try:
			frappe.db.rollback()
			frappe.set_user("Administrator")
			for name, role in self.role_changes.items():
				frappe.db.set_value("Has Role", name, "role", role, update_modified=False)
			for export_id, owner in self.status_ids:
				export_job._release(export_id, owner)
				frappe.cache.delete(keys.export_status_key(export_id), keys.export_user_key(owner))
			frappe.cache.delete(keys.export_rl_key(self.user))
			for path in self.files:
				frappe.db.delete("File", {"file_name": path.name})
				path.unlink(missing_ok=True)
			for (kind, company), existing in self.alerts.items():
				for name in set(self.alert_names(kind, company)) - existing:
					frappe.db.delete("Error Log", {"name": name})
				self.clear_alert_windows((kind,), company)
			frappe.db.commit()
		finally:
			super().tearDown()

	def test_refused_endpoint_matrix_and_rate_limit_order(self):
		for label, scoped, rows in self.personas():
			if scoped:
				with self.subTest(persona=label):
					self.exercise_refusals(rows)
		self.link_field("Territory")
		self.exercise_refusals([("Territory", self.fx._groups["Territory"])])
		self.link_field("Company")
		self.exercise_refusals([("Company", self.company)])
		if current_major() == "15":
			self.clear_permissions()
			with self.without_accounts_role("Purchase User"):
				with self.fx.as_mask_user(self.user):
					self.assertTrue(permissions.can_run_standard_report("Accounts Payable"))
					self.assertFalse(frappe.has_permission(PLE, "read", ignore_share_permissions=True))
				# Supply the voucher read access of the D7 report user.
				with patch.object(pcal_gate, "_role_read", return_value=True):
					self.assertTrue(self.call_as(api_v2.get_context, self.company)["ok"])
					self.exercise_refusals([("Cost Center", self.fx.cost_center)])

	def exercise_refusals(self, rows):
		self.clear_permissions()
		for row in rows:
			self.permission(*row)
		frappe.db.commit()
		self.assertEqual(self.call_as(api_v2.get_context, self.company), REFUSED)
		self.assertEqual(self.call_as(api_v2.get_overview, self.company), REFUSED)
		for view in ("due", "posting"):
			self.assertEqual(self.call_as(api_v2.get_calendar, self.company, view, "2026-12"), REFUSED)
		for side in ("receivable", "payable"):
			for kind, selection in (
				("day", {"view": "due", "date": TODAY.isoformat()}),
				("month", {"view": "posting", "ym": "2026-12"}),
				("overdue_and_today", {}),
				("open_bucket", {"bucket": "this_month"}),
				("adjustments", {}),
			):
				self.assertEqual(
					self.call_as(api_v2.get_list, self.company, kind, side, **selection), REFUSED
				)
				self.assertEqual(
					self.call_as(api_v2.export_list, self.company, kind, side, **selection), REFUSED
				)
		frappe.cache.set(keys.export_rl_key(self.user), constants.EXPORT_RL_COUNT, ex=60)
		self.assertEqual(self.call_as(api_v2.export_list, self.company, **LIST_ARGS), REFUSED)
		frappe.cache.delete(keys.export_rl_key(self.user))
		export_id = self.status()
		with patch.object(export_job, "kick") as kick:
			for state in ("queued", "running", "complete", "failed"):
				self.set_status(export_id, state=state)
				self.assertEqual(self.call_as(api_v2.get_export_status, export_id), REFUSED)
			kick.assert_not_called()

	def test_allowed_payloads_and_existing_cursor_match_base(self):
		# Accounts User can read Sales Invoice but needs export access to compare the CSV bytes.
		role = frappe.get_doc(
			doctype="Has Role",
			name=f"{self.fx.prefix}-compare-export-role",
			parent=self.user,
			parenttype="User",
			parentfield="roles",
			role="System Manager",
		)
		role.db_insert()
		try:
			for label, scoped, rows in self.personas():
				if not scoped:
					with self.subTest(persona=label):
						self.compare_base(rows, multipage=label == "Unrestricted")
			self.link_field("Territory", ignore=1)
			self.compare_base([("Territory", self.fx._groups["Territory"])])
		finally:
			frappe.db.rollback()
			frappe.db.delete("Has Role", {"name": role.name})
			frappe.db.commit()
			frappe.cache.hdel("roles", self.user)

	def compare_base(self, rows, *, multipage=False):
		self.clear_permissions()
		for row in rows:
			self.permission(*row)
		frappe.db.commit()
		file, _ = self.retained_file(self.user)
		export_id = self.status(state="complete", file_url=file.file_url)
		with patch.object(pcal_gate, "require_ledger", create=True):
			expected = self.read_payloads(export_id)
			expected_csv = self.read_csv()
			first = self.read_list(**LIST_ARGS, page_size=1)
			cursor = first["next_cursor"]
			if multipage:
				self.assertTrue(cursor)
				second = self.read_list(**LIST_ARGS, cursor=cursor, page_size=1)
		self.assertEqual(self.read_payloads(export_id), expected)
		self.assertEqual(self.read_csv(), expected_csv)
		self.assertEqual(
			args._canonical_json(self.read_list(**LIST_ARGS, page_size=1)), args._canonical_json(first)
		)
		if multipage:
			self.assertEqual(
				args._canonical_json(self.read_list(**LIST_ARGS, cursor=cursor, page_size=1)),
				args._canonical_json(second),
			)

	def read_csv(self):
		frappe.cache.delete(keys.export_rl_key(self.user))
		with patch_local("response", frappe._dict()):
			result = self.call_as(api_v2.export_list, self.company, **LIST_ARGS)
			self.assertTrue(result["ok"], result)
			if result["data"] is None:
				self.assertIn("result", frappe.response, result)
				return "inline", frappe.response["result"]
		self.assertEqual(result["data"]["mode"], "background")
		export_id = result["data"]["export_id"]
		self.status_ids.append((export_id, self.user))
		self.run_worker(export_id)
		record = export_job._record(export_id)
		self.assertEqual(record["state"], "complete", record.get("code"))
		name = record["file_name"]
		self.assertTrue(export_job.is_jarvis_file(name))
		path = Path(frappe.get_site_path("private", "files", name)).resolve()
		self.files.append(path)
		return "background", path.read_bytes()

	def read_payloads(self, export_id):
		responses = [
			self.call_as(api_v2.get_context, self.company),
			self.call_as(api_v2.get_export_status, export_id),
		]
		for method, details in (
			(api_v2.get_overview, ()),
			(api_v2.get_calendar, ("due", "2026-12")),
			(api_v2.get_calendar, ("posting", "2026-12")),
		):
			response = self.call_as(method, self.company, *details)
			if response.get("data", {}).get("state") == "calculating":
				response = self.call_as(method, self.company, *details)
			responses.append(response)
		self.assertTrue(all(result["ok"] for result in responses), responses)
		return args._canonical_json(responses)

	def test_stored_current_and_older_results_are_unreachable(self):
		self.permission("Customer", self.fx.customer)
		frappe.db.commit()
		request = args.Args(company=self.company)
		with self.fx.as_mask_user(self.user):
			gate = pcal_gate.entry(self.company)
			key = restricted._result_key(gate, "get_overview", request, TODAY)
			stamp = restricted._data_stamp(self.company, "get_overview", request)
		self.addCleanup(frappe.cache.delete, key)
		for older in (False, True):
			with self.subTest(older=older):
				self.clear_permissions()
				self.permission("Customer", self.fx.customer)
				previous = [*stamp[:2], "2000-01-01T00:00:00", *stamp[3:]] if older else stamp
				frappe.cache.set(key, json.dumps({"stamp": previous, "data": {"rows": 9}}))
				self.permission("Cost Center", self.fx.cost_center)
				frappe.db.commit()
				self.assertEqual(self.call_as(api_v2.get_overview, self.company), REFUSED)

	def test_admitted_restricted_job_stores_ledger_refusal(self):
		self.permission("Customer", self.fx.customer)
		frappe.db.commit()
		with patch.object(jobs, "enqueue_restricted") as enqueue:
			result = self.call_as(api_v2.get_overview, self.company)
		self.assertEqual(result["data"]["state"], "calculating")
		user, company, op, request, key, _ = enqueue.call_args.args
		self.addCleanup(frappe.cache.delete, key)
		self.permission("Cost Center", self.fx.cost_center)
		frappe.db.commit()
		restricted.run(user, company, op, request, key)
		self.assertEqual(json.loads(frappe.cache.get(key)), {"error": REFUSED})

	def test_injected_cached_refusal_has_its_own_code(self):
		with self.fx.as_mask_user(self.user):
			gate = pcal_gate.entry(self.company)
			request = args.Args(company=self.company)
			key = restricted._result_key(gate, "get_overview", request, TODAY)
			self.addCleanup(frappe.cache.delete, key)
			frappe.cache.set(key, json.dumps({"error": REFUSED}))
			with self.assertRaises(errors.LedgerScoped):
				restricted._answer(gate, "get_overview", request, TODAY, key)

	def test_unrestricted_refuses_between_gate_and_routing(self):
		self.permission("Customer", self.fx.customer)
		frappe.db.commit()
		with self.fx.as_mask_user(self.user):
			gate = pcal_gate.entry(self.company)
			request = args.Args(company=self.company)
			key = restricted._result_key(gate, "get_overview", request, TODAY)
			self.addCleanup(frappe.cache.delete, key)
			stamp = restricted._data_stamp(self.company, "get_overview", request)
			frappe.cache.set(key, json.dumps({"stamp": stamp, "data": {"rows": 9}}))
		with (
			patch.object(pcal_gate, "ledger_scoped", side_effect=[False, True], create=True),
			patch.object(restricted, "answer", wraps=restricted.answer) as cached,
		):
			self.assertEqual(self.call_as(api_v2.get_overview, self.company), REFUSED)
			cached.assert_not_called()
		with patch.object(pcal_gate, "ledger_scoped", return_value=True, create=True):
			run = export_job._ExportRun(self.status(), self.user)
			run.company = self.company
			with self.assertRaises(errors.LedgerScoped):
				run._snapshot_allowed(gate, BUILD, BUILD, None)

	def test_queued_export_refuses_at_snapshot_gate(self):
		export_id = self.status()
		self.permission("Cost Center", self.fx.cost_center)
		frappe.db.commit()
		with patch.object(export_job._ExportRun, "publish", autospec=True) as publish:
			self.run_worker(export_id)
		publish.assert_not_called()
		self.assert_export_refusal(export_id)

	def test_running_export_rechecks_committed_permission(self):
		export_id = self.status()
		with patch.object(export_job._ExportRun, "publish", autospec=True) as publish:
			self.run_worker(export_id, after_snapshot=self.insert_from_other_connection)
		publish.assert_not_called()
		self.assert_export_refusal(export_id)
		self.assertEqual(len(self.files), 1)
		self.assertEqual(list(self.stage.iterdir()), [])
		for path in self.files:
			self.assertFalse(path.exists())
			self.assertFalse(frappe.db.exists("File", {"file_name": path.name}))

	def test_running_export_rechecks_role_on_second_connection(self):
		export_id = self.status()
		name = self.accounts_role_name()

		def remove_role():
			self.change_role(name, "Desk User")

		try:
			self.run_worker(export_id, after_snapshot=remove_role)
			self.assertEqual(self.status_field(export_id, "code"), "export_not_permitted")
			self.assertEqual(len(self.files), 1)
			self.assertFalse(frappe.db.exists("File", {"file_name": self.files[0].name}))
		finally:
			self.change_role(name, "Accounts User")

	def test_running_export_rechecks_export_role_on_second_connection(self):
		export_id = self.status()
		write = export_job._ExportRun.write

		def remove_export_role(run, parsed, estimated):
			count = write(run, parsed, estimated)
			name = run.part.name.removesuffix(".part")
			self.files.append(Path(frappe.get_site_path("private", "files", name)))
			self.change_role(role.name, "Desk User")
			return count

		with self.invoice_export_role() as role:
			with patch.object(export_job._ExportRun, "write", remove_export_role):
				self.run_worker(export_id)
			self.assertEqual(
				set(self.call_as(pcal_gate.entry, self.company).allowed_sides), {"Payable", "Receivable"}
			)
			self.assertEqual(self.status_field(export_id, "code"), "export_not_permitted")
			self.assertEqual(len(self.files), 1)
			self.assertFalse(self.files[0].exists())
			self.assertFalse(frappe.db.exists("File", {"file_name": self.files[0].name}))

	def test_retained_exports_revoked_after_commit_for_both_users(self):
		scoped = self.permission("Customer", self.fx.customer, "Sales Invoice")
		moved = self.permission("Customer", self.peer_customer)
		unrelated = self.permission("Customer", self.fx.customer, user=self.other)
		frappe.db.commit()
		old_file, old_path = self.retained_file(self.user)
		new_file, new_path = self.retained_file(self.other)
		export_id = self.status(state="complete", file_url=old_file.file_url)

		with patch.object(export_job, "enqueue_revocation") as enqueue_job:
			self.fire_hook(unrelated, self.other)
			enqueue_job.assert_not_called()
			frappe.db.commit()
			enqueue_job.assert_called_once_with(self.other)
			export_job.revoke_scoped(self.other)
			self.assertTrue(new_path.is_file())
			self.assertTrue(frappe.db.exists("File", new_file.name))
			frappe.db.set_value("User Permission", moved.name, "user", self.other)
			self.fire_hook(moved, self.user)
			self.assertEqual(enqueue_job.call_count, 1)
			frappe.db.commit()
			with patch.object(export_job, "kick") as kick:
				self.assertEqual(self.call_as(api_v2.get_export_status, export_id), REFUSED)
				kick.assert_not_called()
			moved_jobs = enqueue_job.call_args_list[1:]
			self.assertCountEqual(moved_jobs, [call(self.user), call(self.other)])
			for job in moved_jobs:
				export_job.revoke_scoped(*job.args)
			cost = self.permission("Cost Center", self.fx.cost_center, user=self.other)
			self.fire_hook(cost, None)
			frappe.db.commit()
			enqueue_job.assert_called_with(self.other)
			export_job.revoke_scoped(self.other)
		self.assertTrue(frappe.db.exists("User Permission", scoped.name))
		for file, path in ((old_file, old_path), (new_file, new_path)):
			self.assertFalse(frappe.db.exists("File", file.name))
			self.assertFalse(path.exists())
		with patch.object(export_job, "kick") as kick:
			self.assertEqual(self.call_as(api_v2.get_export_status, export_id), REFUSED)
			kick.assert_not_called()

	def test_saved_link_remains_readable_until_revocation(self):
		file, path = self.retained_file(self.user)
		self.permission("Cost Center", self.fx.cost_center)
		frappe.db.commit()
		self.assertEqual(self.download(self.user, file.file_url).status_code, 200)
		export_job.revoke_scoped(self.user)
		with self.assertRaises(Forbidden):
			self.download(self.user, file.file_url)
		self.assertFalse(path.exists())
		self.assertFalse(frappe.db.exists("File", file.name))

	def test_company_scope_revokes_other_company_and_legacy_exports(self):
		peer = self.peer_company
		export_id = self.status()
		with self.invoice_export_role():
			self.run_worker(export_id, after_snapshot=lambda: None)
		self.assert_export_complete(export_id)
		allowed = frappe.get_doc("File", {"file_url": self.status_field(export_id, "file_url")})
		allowed_path = Path(frappe.get_site_path("private", "files", allowed.file_name))
		limited, limited_path = self.retained_file(self.user, company=peer)
		legacy, legacy_path = self.retained_file(self.user)
		self.permission("Company", self.company, PLE)
		# The calendar entry gate counts both companies. The ledger row filter counts only PLE rows.
		self.permission("Company", peer, "Sales Invoice")
		frappe.db.commit()
		self.assertTrue(self.call_as(permissions.require_company, peer))
		self.assertEqual(export_job._source_company(limited), peer)
		self.assertEqual(export_job._source_company(legacy), "")
		self.assertFalse(pcal_gate.ledger_scoped(self.company, self.user))
		self.assertTrue(pcal_gate.ledger_scoped("", self.user))
		export_job.revoke_scoped(self.user)
		self.assertTrue(frappe.db.exists("File", allowed.name))
		self.assertTrue(allowed_path.is_file())
		for file, path in ((limited, limited_path), (legacy, legacy_path)):
			self.assertFalse(frappe.db.exists("File", file.name))
			self.assertFalse(path.exists())

	def test_revoked_complete_export_expires_if_access_returns(self):
		file, _ = self.retained_file(self.user)
		export_id = self.status(state="complete", file_url=file.file_url)
		self.assertEqual(self.call_as(api_v2.get_export_status, export_id)["data"]["file_url"], file.file_url)
		self.permission("Cost Center", self.fx.cost_center)
		frappe.db.commit()
		export_job.revoke_scoped(self.user)
		self.clear_permissions()
		result = self.call_as(api_v2.get_export_status, export_id)
		self.assertEqual(
			result, {"ok": False, "state": "expired", "code": "not_found_or_expired", "retryable": False}
		)

	def test_migrate_queues_revocation_for_existing_exports(self):
		file, path = self.retained_file(self.user)
		self.permission("Cost Center", self.fx.cost_center)
		frappe.db.commit()
		hook = "jarvis.payment_calendar.lifecycle.enqueue_retained_export_revocations"
		self.assertIn(hook, frappe.get_hooks("after_migrate", app_name="jarvis"))
		with patch.object(export_job, "enqueue_revocation") as enqueue:
			frappe.get_attr(hook)()
			enqueue.assert_not_called()
			frappe.db.commit()
			enqueue.assert_any_call(self.user)
		export_job.revoke_scoped(self.user)
		self.assertFalse(frappe.db.exists("File", file.name))
		self.assertFalse(path.exists())
		with patch.object(export_job, "enqueue_revocation") as enqueue:
			frappe.get_attr(hook)()
			frappe.db.commit()
			self.assertNotIn(call(self.user), enqueue.call_args_list)

	def test_janitor_recovers_a_failed_post_commit_unlink(self):
		file, path = self.retained_file(self.user)
		self.permission("Cost Center", self.fx.cost_center)
		frappe.db.commit()
		with (
			patch.object(export_job, "_remove_exact_path", side_effect=OSError) as unlink,
			patch.object(metrics, "queue_alert") as alert,
		):
			export_job.revoke_scoped(self.user)
			unlink.assert_called_once_with(path, file.file_url)
			alert.assert_not_called()
		self.assertFalse(frappe.db.exists("File", file.name))
		self.assertTrue(path.is_file())
		old = export_job.time() - constants.STAGE_MIN_AGE.total_seconds() - 10
		os.utime(path, (old, old))
		glob = Path.glob

		def marked_paths(directory, pattern):
			paths = glob(directory, pattern)
			return (item for item in paths if item == path) if directory == path.parent else paths

		with (
			patch.object(export_job, "_expired_files", return_value=[]),
			patch.object(export_job, "_kick_waiting"),
			patch.object(Path, "glob", marked_paths),
		):
			export_job.janitor()
		self.assertFalse(path.exists())

	def test_revocation_reports_shared_export_url_and_keeps_both_rows(self):
		file, path = self.retained_file(self.user)
		alias, _ = self.retained_file(self.other, url=file.file_url)
		self.permission("Cost Center", self.fx.cost_center)
		frappe.db.commit()
		with patch.object(metrics, "queue_alert") as alert:
			export_job.revoke_scoped(self.user)
			alert.assert_called_once_with("export_revoke_failed", "", "revoke class=OSError")
		self.assertTrue(frappe.db.exists("File", file.name))
		self.assertTrue(frappe.db.exists("File", alias.name))
		self.assertTrue(path.is_file())

	def test_revocation_skips_file_transferred_before_row_lock(self):
		file, path = self.retained_file(self.user)
		self.permission("Cost Center", self.fx.cost_center)
		frappe.db.commit()
		delete_export = export_job._delete_export

		def transfer(candidate, **kwargs):
			with closing(frappe.db.get_connection()) as conn, conn.cursor() as cursor:
				cursor.execute("UPDATE `tabFile` SET owner = %s WHERE name = %s", (self.other, file.name))
				conn.commit()
			return delete_export(candidate, **kwargs)

		with patch.object(export_job, "_delete_export", side_effect=transfer) as delete:
			export_job.revoke_scoped(self.user)
			delete.assert_called_once()
		self.assertEqual(frappe.db.get_value("File", file.name, "owner"), self.other)
		self.assertTrue(path.is_file())

	def test_revoke_nowait_failure_does_not_skip_second_file(self):
		first, first_path = self.retained_file(self.user)
		second, second_path = self.retained_file(self.user)
		self.permission("Cost Center", self.fx.cost_center)
		frappe.db.commit()
		with closing(frappe.db.get_connection()) as conn, conn.cursor() as cursor:
			cursor.execute("SELECT name FROM `tabFile` WHERE name = %s FOR UPDATE", (first.name,))
			self.assertEqual(cursor.fetchone(), (first.name,))
			with (
				patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert,
				patch.object(metrics, "flush_alerts"),
				patch.object(export_job, "_delete_export", wraps=export_job._delete_export) as delete,
				patch.object(metrics, "_queue", return_value={}) as queue,
			):
				metrics.queue_alert("export_failed", "", "janitor_path")
				alert.reset_mock()
				export_job.revoke_scoped(self.user)
				self.assertEqual(
					[call.args[0].name for call in delete.call_args_list], [first.name, second.name]
				)
				alert.assert_called_once()
				self.assertEqual(
					set(queue.return_value),
					{(kind, read_log.SITE_DIGEST) for kind in ("export_failed", "export_revoke_failed")},
				)
			conn.rollback()
		self.assertTrue(first_path.is_file())
		self.assertTrue(frappe.db.exists("File", first.name))
		self.assertFalse(second_path.exists())
		self.assertFalse(frappe.db.exists("File", second.name))

	def test_janitor_keeps_retained_export(self):
		file, path = self.retained_file(self.user)
		expired_files = export_job._expired_files
		with (
			patch.object(export_job, "_kick_waiting"),
			patch.object(export_job, "_sweep_orphaned_exports"),
			patch.object(
				export_job,
				"_expired_files",
				side_effect=lambda: [row for row in expired_files() if row.name == file.name],
			),
		):
			export_job.janitor()
		# Also exercise the lock guard against a row selected with an older cutoff.
		export_job._delete_export(file)
		self.assertTrue(frappe.db.exists("File", file.name))
		self.assertTrue(path.is_file())

	def test_status_refuses_missing_or_bad_arguments_before_kick(self):
		for raw in (None, "", "[]", "{}", '{"company":42}', "not JSON"):
			with self.subTest(args=raw), patch.object(export_job, "kick") as kick:
				export_id = self.status()
				if raw is None:
					frappe.cache.execute_command("HDEL", keys.export_status_key(export_id), "args")
				else:
					self.set_status(export_id, args=raw)
				response = self.call_as(api_v2.get_export_status, export_id)
				self.assertEqual(response, {**REFUSED, "code": "forbidden"})
				kick.assert_not_called()

	def test_status_refuses_lost_receivable_side_before_kick(self):
		file, _ = self.retained_file(self.user)
		export_id = self.status(state="complete", file_url=file.file_url)
		can_run = permissions.can_run_standard_report
		with (
			patch.object(
				permissions,
				"can_run_standard_report",
				side_effect=lambda report: report != "Accounts Receivable" and can_run(report),
			),
			patch.object(export_job, "kick") as kick,
		):
			self.assertEqual(self.call_as(pcal_gate.entry, self.company).allowed_sides, ("Payable",))
			result = self.call_as(api_v2.get_export_status, export_id)
			self.assertEqual(
				result, {"ok": False, "state": "forbidden", "code": "side_forbidden", "retryable": False}
			)
			kick.assert_not_called()

	def test_stale_permission_hash_is_written_after_refresh_clear(self):
		with closing(frappe.db.get_connection()) as old, old.cursor() as cursor:
			cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
			cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT")
			permission = self.permission("Cost Center", self.fx.cost_center)
			frappe.db.commit()
			cursor.execute("SELECT name FROM `tabUser Permission` WHERE user = %s", (self.user,))
			self.assertEqual(cursor.fetchall(), ())
			refresh = access.refresh_actor_access
			seen = []

			def stale_refill():
				user = refresh()
				self.assertIsNone(frappe.cache.hget("user_permissions", user))
				frappe.cache.hset("user_permissions", user, {})
				seen.append(user)
				return user

			with patch.object(access, "refresh_actor_access", side_effect=stale_refill):
				self.assertEqual(self.call_as(api_v2.get_context, self.company), REFUSED)
			self.assertEqual(seen, [self.user])
			self.assertTrue(frappe.db.exists("User Permission", permission.name))

	def test_sql_error_fails_closed_through_real_alert_queue(self):
		frappe.cache.hdel("user_permissions", self.user)
		self.clear_alert_windows(("ledger_scope_failed",), self.company)
		before = set(self.alert_names("ledger_scope_failed", self.company))
		self.alerts["ledger_scope_failed", self.company] = before
		with self.rule_read_error(ProgrammingError(1054, "injected program error")):
			self.assertEqual(self.call_as(api_v2.get_overview, self.company), TEMPORARY)
		self.assertEqual(len(set(self.alert_names("ledger_scope_failed", self.company)) - before), 1)

	def test_lock_errors_propagate_and_worker_maps_them(self):
		for failure in (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
			with self.subTest(error=failure.__name__):
				export_id = self.status()
				with (
					self.rule_read_error(failure()),
					patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as queue,
				):
					with self.assertRaises(failure):
						pcal_gate.require_ledger(self.company, self.user)
					self.assertEqual(self.call_as(api_v2.get_overview, self.company), TEMPORARY)
					self.run_worker(export_id)
					self.assertEqual(self.status_field(export_id, "code"), "temporarily_unavailable")
					self.assertNotIn("ledger_scope_failed", [call.args[0] for call in queue.call_args_list])

	def test_job_deadlines_propagate(self):
		for failure in (TimeoutError, JobTimeoutException):
			with self.subTest(error=failure.__name__), self.rule_read_error(failure()):
				with self.assertRaises(failure):
					pcal_gate.require_ledger(self.company, self.user)

	def test_worker_lock_holds_permission_insert_until_commit(self):
		export_id = self.status()
		name = self.mark_permission()
		started = Event()
		real_commit = frappe.db.commit
		real_gate = pcal_gate.require_ledger
		locked = False
		future = None
		with (
			self.invoice_export_role(),
			closing(frappe.db.get_connection()) as writer,
			ThreadPoolExecutor(max_workers=1) as pool,
		):

			def require(*pos, **kwargs):
				nonlocal locked
				result = real_gate(*pos, **kwargs)
				locked = bool(kwargs.get("lock"))
				return result

			def insert():
				with writer.cursor() as cursor:
					cursor.execute("SET SESSION innodb_lock_wait_timeout = %s", (5,))
					started.set()
					cursor.execute(PERMISSION_INSERT, (name, self.user, "Cost Center", self.fx.cost_center))
				writer.commit()

			def commit():
				nonlocal future
				if locked and future is None:
					future = pool.submit(insert)
					self.assertTrue(started.wait(5))
					with self.assertRaises(FutureTimeout):
						future.result(timeout=0.25)
				return real_commit()

			with (
				patch.object(pcal_gate, "require_ledger", side_effect=require),
				patch.object(frappe.db, "commit", side_effect=commit),
			):
				isolation, restore = export_job._read_session_isolation()
				frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
				frappe.db.rollback()
				try:
					self.assertFalse(frappe.db.exists("User Permission", {"user": self.user}))
					self.run_worker(export_id, after_snapshot=lambda: None)
					self.assertEqual(export_job._read_session_isolation()[0], "READ-COMMITTED")
				finally:
					frappe.db.sql(restore, (isolation,))
					frappe.db.rollback()
			self.assertIsNotNone(future, export_job._record(export_id))
			future.result(timeout=6)
		self.assert_export_complete(export_id)

	def test_query_counts_on_overview_status_and_refusal(self):
		file, _ = self.retained_file(self.user)
		export_id = self.status(state="complete", file_url=file.file_url)
		for method, details, extra in (
			(api_v2.get_overview, (self.company,), 2),
			(api_v2.get_export_status, (export_id,), 1),
		):
			self.assertTrue(self.call_as(method, *details)["ok"])
			with patch.object(pcal_gate, "require_ledger", create=True):
				baseline = self.record_queries(method, *details)
			actual = self.record_queries(method, *details)
			self.assertEqual(len(actual) - len(baseline), extra, actual)
			self.assertEqual(
				sum("tabUser Permission" in sql for sql in actual)
				- sum("tabUser Permission" in sql for sql in baseline),
				extra,
			)
		with self.fx.as_mask_user(self.user), patch_local("pcal_boot_ledger_scope", {}):
			# The request keeps its boot decision. The company gate must read the new rule.
			self.assertFalse(visibility._ledger_scope_blocks_boot(self.user))
			self.assertFalse(get_user_permissions(self.user))
			self.insert_from_other_connection()
			frappe.db.rollback()
			self.assertFalse(visibility._ledger_scope_blocks_boot(self.user))
			self.assertFalse(get_user_permissions(self.user))
			frappe.get_meta(PLE)
			with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
				with self.assertRaises(errors.LedgerScoped):
					pcal_gate.require_ledger(self.company, self.user)
		# A matching ledger link ends the check before it reads Party Type.
		sql.assert_called_once()
		query, parameters = sql.call_args.args
		self.assertIn("`tabUser Permission`", query)
		self.assertEqual(parameters, (self.user,))

	def record_queries(self, method, *details):
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			self.assertTrue(self.call_as(method, *details)["ok"])
		return [str(call.args[0]) for call in sql.call_args_list if call.args]

	def status(self, *, state="queued", file_url=""):
		export_id = f"pcx-{uuid4().hex[:16]}"
		self.status_ids.append((export_id, self.user))
		self.set_status(
			export_id,
			user=self.user,
			owner=keys.user_hash(self.user),
			state=state,
			rows=1,
			progress=50,
			attempt=0,
			queued_at=CLOCK.isoformat(),
			file_url=file_url,
			file_name=file_url.rsplit("/", 1)[-1],
			expires_at=(CLOCK + export.retention()).isoformat(),
			args=json.dumps({"company": self.company, **LIST_ARGS}),
		)
		return export_id

	def set_status(self, export_id, **fields):
		pairs = [part for item in fields.items() for part in item]
		frappe.cache.execute_command("HSET", keys.export_status_key(export_id), *pairs)

	def status_field(self, export_id, field):
		return export_job._record(export_id).get(field)

	def run_worker(self, export_id, *, after_snapshot=None):
		export_job.admit(self.user, export_id)
		worker_args = json.loads(self.status_field(export_id, "args"))
		attempt = int(self.status_field(export_id, "attempt"))
		if after_snapshot is None:
			export_job.run_export(self.user, export_id, worker_args, attempt)
			return

		def snapshot_write(run, parsed, estimated):
			pcal_gate.entry(run.company)
			path = self.export_path()
			run.part = self.stage / f"{path.name}.part"
			contents = b"fixture"
			run.part.write_bytes(contents)
			run.digest = md5(contents, usedforsecurity=False)
			after_snapshot()
			return 1

		with patch.object(export_job._ExportRun, "write", snapshot_write):
			export_job.run_export(self.user, export_id, worker_args, attempt)

	def assert_export_refusal(self, export_id):
		self.assertEqual(self.status_field(export_id, "state"), "failed")
		self.assertEqual(self.status_field(export_id, "code"), "ledger_scope")
		self.assertEqual(self.status_field(export_id, "cause"), "ledger_scope")
		self.assertFalse(self.status_field(export_id, "file_url"))
		self.notice.assert_called_once_with(self.user, EXPORT_REFUSAL)

	def assert_export_complete(self, export_id):
		record = export_job._record(export_id)
		self.assertEqual(record["state"], "complete", (record.get("code"), record.get("cause")))

	@contextmanager
	def invoice_export_role(self):
		# Accounts User can read Sales Invoice but cannot export it.
		role = frappe.get_doc(
			doctype="Has Role",
			name=f"{self.fx.prefix}-export-role",
			parent=self.user,
			parenttype="User",
			parentfield="roles",
			role="System Manager",
		)
		role.set_user_and_timestamp()
		role.db_insert()
		try:
			frappe.db.commit()
			yield role
		finally:
			frappe.db.rollback()
			frappe.db.delete("Has Role", {"name": role.name})
			frappe.db.commit()
			frappe.cache.hdel("roles", self.user)

	def mark_permission(self):
		name = f"{self.fx.prefix}-UP-{uuid4().hex[:12]}"
		self.permission_names.append(name)
		return name

	def insert_from_other_connection(self):
		name = self.mark_permission()
		with closing(frappe.db.get_connection()) as conn, conn.cursor() as cursor:
			cursor.execute(PERMISSION_INSERT, (name, self.user, "Cost Center", self.fx.cost_center))
			conn.commit()

	def accounts_role_name(self):
		name = frappe.db.get_value("Has Role", {"parent": self.user, "role": "Accounts User"})
		self.role_changes[name] = "Accounts User"
		return name

	def change_role(self, name, role):
		with closing(frappe.db.get_connection()) as conn, conn.cursor() as cursor:
			cursor.execute("UPDATE `tabHas Role` SET role = %s WHERE name = %s", (role, name))
			conn.commit()
		frappe.cache.hdel("roles", self.user)

	@contextmanager
	def without_accounts_role(self, role):
		name = self.accounts_role_name()
		self.change_role(name, role)
		frappe.db.rollback()
		try:
			yield
		finally:
			self.change_role(name, "Accounts User")

	@contextmanager
	def rule_read_error(self, error):
		sql = frappe.db.sql
		read_scope = pcal_gate.ledger_scoped

		def checked(query, *pos, **kwargs):
			if "tabUser Permission" in str(query):
				raise error
			return sql(query, *pos, **kwargs)

		def read(company, actor, **kwargs):
			frappe.cache.hdel("user_permissions", actor)
			with patch.object(frappe.db, "sql", side_effect=checked):
				return read_scope(company, actor, **kwargs)

		with patch.object(pcal_gate, "ledger_scoped", side_effect=read):
			yield

	def alert_names(self, kind, company):
		digest = (
			read_log.company_digest_or(company, read_log.SITE_DIGEST) if company else read_log.SITE_DIGEST
		)
		return frappe.get_all(
			"Error Log",
			filters={"method": metrics.error_title(kind), "error": ["like", f"%company={digest}%"]},
			pluck="name",
		)

	def export_path(self):
		rand = uuid4().hex[:16]
		path = Path(
			frappe.get_site_path("private", "files", f"fixture-{rand}{export_job.file_mark(rand)}.csv")
		).resolve()
		self.files.append(path)
		return path

	def retained_file(self, user, *, company=None, url=None):
		path = self.export_path()
		path.write_bytes(path.name.encode())
		url = url or f"/private/files/{path.name}"
		file = frappe.get_doc(
			doctype="File",
			name=export_job._export_file_id(path.name, company)
			if company
			else f"{self.fx.prefix}-File-{len(self.files)}",
			file_name=path.name,
			file_url=url,
			folder=export_job._folder(),
			is_private=1,
			is_folder=0,
		)
		file.set_user_and_timestamp()
		# Raw db_insert resets owner to the session user if creation is missing.
		file.creation = CLOCK
		file.owner = user
		file.db_insert()
		frappe.db.commit()
		return file, path

	def download(self, user, url):
		frappe.db.rollback()
		request = EnvironBuilder(path=url, headers={"X-Use-X-Accel-Redirect": "1"}).get_request()
		with (
			self.fx.as_mask_user(user),
			patch_local("request", request),
			patch_local("form_dict", frappe._dict()),
			patch("frappe.utils.response.make_access_log"),
		):
			return download_private_file(url)

	def fire_hook(self, doc, old_user):
		event = SimpleNamespace(
			user=frappe.db.get_value("User Permission", doc.name, "user"),
			get_doc_before_save=lambda: SimpleNamespace(user=old_user),
		)
		lifecycle.on_permission_change(event)
