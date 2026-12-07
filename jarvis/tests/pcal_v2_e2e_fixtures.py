"""Small submitted ledgers and request drivers for the v2 contract tests."""

import csv
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import frappe
from erpnext.stock.doctype.item import item
from frappe.email.doctype.email_account.email_account import EmailAccount
from frappe.model import naming
from frappe.sessions import Session, delete_session
from frappe.utils import get_test_client, set_request
from rq.job import JobStatus

from jarvis.payment_calendar import pcal_gate
from jarvis.payment_calendar.open_index import (
	book_month,
	change_sources,
	delta,
	purge,
	rebuild,
	rebuild_flip,
	state,
	writer,
)
from jarvis.payment_calendar.open_index.constants import (
	DOCTYPE_BOOK_MONTH,
	DOCTYPE_OPEN_DAY,
	DOCTYPE_OPEN_ITEM,
	DOCTYPE_OUTLIER,
	DOCTYPE_STATE,
)
from jarvis.payment_calendar.v2 import (
	book_sources,
	calendar,
	export,
	export_job,
	formats,
	jobs,
	keys,
	lists,
	overview,
	restricted,
	snapshot,
	sql_hints,
	states,
)
from jarvis.tests.pcal_v2_book_fixtures import BookFixtures
from jarvis.tests.pcal_v2_contract import resolve
from jarvis.tests.pcal_v2_fixtures import _delete_rows
from jarvis.tests.pcal_v2_open_fixtures import freeze_site_time
from jarvis.tests.pcal_v2_restricted_fixtures import RestrictedFixtures

CLOCK = datetime(2026, 12, 5, 13, 8)
METHOD = "jarvis.payment_calendar.api_v2"
DAY = CLOCK.date().isoformat()
LIST_DAY = "2026-12-08"
PI = "Purchase Invoice"
SI = "Sales Invoice"
JE = "Journal Entry"
PS = "Payment Schedule"
INDEX_DOCTYPES = (DOCTYPE_OPEN_DAY, DOCTYPE_OPEN_ITEM, DOCTYPE_OUTLIER, DOCTYPE_BOOK_MONTH, DOCTYPE_STATE)
_DELTA_CLOCKS = (book_month, change_sources, delta, state, writer)


class E2EFixtures(RestrictedFixtures, BookFixtures):
	"""Own a real actor, a committed ledger and all Redis state used by its requests."""

	@classmethod
	def for_test(cls, test, *, export_access=False):
		test.enterContext(
			freeze_site_time(
				CLOCK,
				*_DELTA_CLOCKS,
				frappe.utils,
				naming,
				rebuild,
				rebuild_flip,
				book_sources,
				calendar,
				export,
				export_job,
				lists,
				overview,
				restricted,
				states,
				item,
				connection_clock=True,
				epoch_module=export_job,
			)
		)
		test.addCleanup(test.assert_user_restored)
		test.enterContext(cls.as_mask_user("Administrator"))
		for module in (formats, sql_hints, snapshot):
			module.clear()
			test.addCleanup(module.clear)
		enqueue = test.enterContext(patch.object(frappe, "enqueue", return_value=object()))
		for module in (jobs, restricted, states):
			test.enterContext(patch.object(module, "get_job_status", return_value=None))
		test.enterContext(patch.object(export_job, "is_job_enqueued", return_value=True))
		cls.clear_slots()
		test.addCleanup(cls.clear_slots)
		fixture = cls(f"_JPC2_{uuid4().hex[:10]}")
		test.addCleanup(fixture.clean)
		fixture.enqueue = enqueue
		roles = ("Accounts Manager", "System Manager") if export_access else ("Accounts Manager",)
		fixture.user = fixture.mask_user(*roles)
		return fixture

	def __init__(self, prefix):
		super().__init__(prefix)
		self.user = None
		self.exports = set()
		self.files = set()
		self.http_sid = None

	def seed_errors(self):
		self.invoice(terms=0)
		self.invoice(terms=0)
		self.invoice(side="Payable", terms=0, posting_date=self.today - timedelta(days=10))
		self.build_index()

	def seed_background(self):
		self.invoice(terms=0, posting_date=self.today - timedelta(days=14))
		self.build_index()

	def seed_identities(self):
		for side in ("Payable", "Receivable"):
			invoice = self.inclusive_tax_invoice(side=side, posting_date=self.today - timedelta(days=10))
			self.invoice(side=side, amount=Decimal("65.23"), terms=0)
			self.invoice(
				side=side, amount=Decimal("42.37"), terms=0, posting_date=self.today - timedelta(days=14)
			)
			self.credit_note(side=side, amount=Decimal("5.21"))
		self.build_index()
		return invoice

	def seed_shape_ledger(self):
		# F28 needs both occupied and empty days in the payable posting book.
		for day in (2, 4, 5, 7, 9, 11, 12, 13, 14, 16, 17, 18, 21, 22, 26, 30):
			self.invoice(
				side="Payable",
				terms=0,
				posting_date=date(2026, 11, day),
				due_date=date(2026, 11, day) + timedelta(days=11),
			)
		for day in range(1, 8):
			invoice = self.invoice(terms=2 if day in (2, 5) else 0, posting_date=date(2026, 11, day))
			if day == 6:
				# A historical invoice can have an empty source due date.
				frappe.db.set_value(SI, invoice.name, "due_date", None)
		self.usd_payable = self.foreign_party("Payable", "USD")
		eur = self.foreign_party("Payable", "EUR")
		self.invoice(side="Payable", terms=2, posting_date=date(2026, 11, 2), **eur)
		self.invoice(side="Payable", terms=0, posting_date=date(2026, 11, 2), **self.usd_payable)
		self.invoice(terms=0, amount=Decimal("990"), posting_date=date(2026, 11, 10))
		self.invoice(terms=2, amount=Decimal("1200"), posting_date=date(2026, 11, 12))
		self.advance()
		self.credit_note()
		with patch.multiple(self, **self.foreign_party("Receivable", "USD")):
			self.payment_entry()
		self.journal_entry()
		self.build_index()

	def foreign_party(self, side, currency):
		if side == "Payable":
			account = self._account(f"{currency} Creditors", "Liability", "Payable", currency=currency)
			supplier = self._make_party("Supplier", currency, account=account, currency=currency)
			return dict(currency=currency, conversion_rate=80, credit_to=account, supplier=supplier)
		account = self._account(f"{currency} Debtors", "Asset", "Receivable", currency=currency)
		customer = self._make_party("Customer", currency, account=account, currency=currency)
		return dict(customer=customer, receivable=account)

	def build_index(self):
		version = rebuild.start_rebuild(self.company, "first_fill")
		assert version
		for _ in range(8):
			outcome = rebuild.run_rebuild_slice(self.company, version)
			if outcome == "flipped":
				break
			assert outcome in (rebuild.CONTINUE, rebuild.REPLAY), outcome
		assert state.get(self.company).build_version == version
		self.set_index(last_delta_at=CLOCK - timedelta(minutes=1), last_reconcile_at=CLOCK)
		frappe.db.commit()

	def bootstrap(self, fid):
		match fid:
			case "F01":
				return self.call("list_companies", txt=self.prefix)
			case "F02":
				return self.call("get_context")
			case "F03":
				with self.close_receivable():
					return self.call("get_context")
			case "F04":
				with self.mask_fields((PI, "due_date"), (SI, "due_date"), (PS, "due_date")):
					return self.call("get_context")
			case "F05":
				return self.format_catalogue()
			case "F07":
				return self.call("get_preferences")
			case "F06":
				self.data("set_preferences", view="due", amount_basis="grand", currency="company")
				return self.call("get_preferences")
			case "F08":
				return self.call("set_preferences", view="posting", amount_basis="net", currency="party")
		raise AssertionError(fid)

	def overview_case(self, fid):
		match fid:
			case "F10":
				return self.call_ready("get_overview")
			case "F11" | "F12" | "F13":
				with self.rebuild_in_progress(fid), self.job_state(queued=fid == "F12"):
					return self.call("get_overview")
			case "F14":
				with self.restrict_to_customer():
					self.call_ready("get_overview")
					with self.index_fields(last_delta_at=CLOCK):
						return self.call("get_overview")
			case "F15":
				with self.close_receivable():
					return self.call_ready("get_overview")
			case "F16":
				with self.mask_fields((PI, "due_date"), (SI, "due_date"), (PS, "due_date")):
					return self.call_ready("get_overview")
			case "F17":
				with self.partial_receivable():
					return self.call_ready("get_overview")
			case "F18":
				with self.mask_fields((PI, "is_return")):
					return self.call_ready("get_overview")
			case "F19":
				with self.payable_journal_mask():
					return self.call_ready("get_overview")
		raise AssertionError(fid)

	def calendar_case(self, fid):
		expected = resolve(fid)["data"]
		options = {"view": expected["view"], "ym": expected["ym"]}
		match fid:
			case "F20" | "F22" | "F26" | "F31" | "F33":
				with (
					self.index_fields(last_delta_at=CLOCK - timedelta(minutes=35)),
					self.calendar_refresh_case(fid, options),
				):
					return self.call_ready("get_calendar", **options)
			case "F23" | "F24":
				with self.rebuild_in_progress(fid), self.job_state(queued=fid == "F24"):
					return self.call("get_calendar", **options)
			case "F25":
				with self.open_preparing():
					return self.call_ready("get_calendar", **options)
			case "F27":
				with self.mask_fields((PI, "due_date"), (SI, "due_date"), (PS, "due_date")):
					return self.call_ready("get_calendar", **options)
			case "F28":
				with self.mask_fields((PI, "base_net_total")):
					return self.call_ready("get_calendar", **options)
			case "F29":
				with self.partial_receivable():
					return self.call_ready("get_calendar", **options)
			case "F32":
				with self.payable_journal_mask():
					return self.call_ready("get_calendar", **options)
			case "F21" | "F30":
				return self.call_ready("get_calendar", **options)
		raise AssertionError(fid)

	def list_case(self, fid):
		match fid:
			case "F41":
				options = dict(
					kind="month",
					view="posting",
					side="receivable",
					ym="2026-11",
					sort="date",
					order="asc",
					page_size=3,
				)
				first = self.data("get_list", **options)
				assert first["next_cursor"]
				return self.call_ready("get_list", **options, cursor=first["next_cursor"])
			case "F42" | "F49":
				with (
					self.mask_fields((PI, "supplier"), (PI, "supplier_name"), (PI, "party_account_currency"))
					if fid == "F49"
					else nullcontext()
				):
					return self.call_ready("get_list", kind="open_bucket", side="payable", bucket="overdue")
			case "F43":
				return self.call_ready("get_list", kind="adjustments", side="receivable")
			case "F44":
				return self.call_ready("get_list", kind="overdue_and_today", side="receivable", page_size=2)
			case "F45":
				with self.rebuild_in_progress(fid):
					return self.call("get_list", **day_due())
			case "F48":
				return self.call_ready("get_list", **day_due(day="2026-12-06"))
			case "F46":
				self.seed_due_day_list()
				with self.open_preparing():
					return self.call_ready("get_list", **day_due(day=LIST_DAY))
			case "F47":
				with self.mask_fields((PI, "outstanding_amount")):
					return self.call_ready("get_list", **day_due(day=LIST_DAY))
			case "F40":
				self.mark_pending(self.due_day_invoice)
				return self.call_ready("get_list", **day_due(day=LIST_DAY))
		raise AssertionError(fid)

	def call(self, operation, *, user=None, **options):
		if operation not in {"list_companies", "get_preferences", "get_export_status"}:
			options.setdefault("company", self.company)
		with (
			self.as_mask_user(user or self.user),
			patch.object(frappe.local, "response", frappe._dict(), create=True),
			patch.object(frappe.local, "pcal_v2_csv", None, create=True),
		):
			return frappe.call(f"{METHOD}.{operation}", **options)

	def call_ready(self, operation, **options):
		previous = self.enqueue.call_count
		answer = self.call(operation, **options)
		if answer.get("data") and answer["data"].get("state") == "calculating":
			for queued in self.enqueue.call_args_list[previous:]:
				if queued.args[0] == jobs.RESTRICTED_METHOD:
					self.run_job(queued)
					return self.call(operation, **options)
		return answer

	def data(self, operation, **options):
		answer = self.call_ready(operation, **options)
		assert answer["ok"], answer.get("code")
		return answer["data"]

	def run_job(self, queued):
		fields = {
			jobs.RESTRICTED_METHOD: ("user", "company", "op", "args", "key"),
			jobs.EXPORT_METHOD: ("user", "export_id", "args", "attempt"),
		}
		method = queued.args[0]
		frappe.call(method, **{key: queued.kwargs[key] for key in fields[method]})

	def no_jarvis_user(self):
		user = self.mask_user()
		frappe.get_doc("User", user).remove_roles("Jarvis User")
		frappe.db.commit()
		return user

	@contextmanager
	def close_receivable(self):
		report = "Accounts Receivable"
		custom_role = frappe.get_doc(doctype="Custom Role", report=report, roles=[{"role": "Stock Manager"}])
		custom_role.insert(ignore_permissions=True)
		frappe.clear_document_cache("Report", report)
		frappe.clear_cache()
		frappe.db.commit()
		try:
			yield
		finally:
			frappe.db.rollback()
			frappe.delete_doc(
				"Custom Role", custom_role.name, ignore_permissions=True, delete_permanently=True
			)
			frappe.db.commit()
			frappe.clear_document_cache("Report", report)
			frappe.clear_cache()

	@contextmanager
	def mask_fields(self, *fields):
		changes = {}
		try:
			for doctype, field in fields:
				name = f"{doctype}-{field}-permlevel"
				old = frappe.db.get_value("Property Setter", name, "value")
				if frappe.db.exists("Property Setter", name):
					frappe.db.set_value("Property Setter", name, "value", "2")
					frappe.clear_cache(doctype=doctype)
					changes[name] = (doctype, True, old)
				else:
					self.hide_field(doctype, field)
					changes[name] = (doctype, False, None)
			frappe.db.commit()
			yield
		finally:
			frappe.db.rollback()
			for name, (doctype, existed, old) in changes.items():
				if existed:
					frappe.db.set_value("Property Setter", name, "value", old)
				else:
					frappe.db.delete("Property Setter", {"name": name})
				frappe.clear_cache(doctype=doctype)
			frappe.db.commit()

	@contextmanager
	def payable_journal_mask(self):
		original = pcal_gate.masked_fields

		def masked(side, **kwargs):
			fields = original(side, **kwargs)
			if side == "Payable":
				return [*fields, pcal_gate.MaskedField(JE, "posting_date", JE, "Posting Date")]
			return fields

		with patch.object(pcal_gate, "masked_fields", side_effect=masked):
			yield

	@contextmanager
	def restrict_to_customer(self):
		permission = self.permit(self.user, "Customer", self.customer)
		frappe.db.commit()
		try:
			yield
		finally:
			frappe.db.rollback()
			frappe.delete_doc(
				"User Permission", permission.name, ignore_permissions=True, delete_permanently=True
			)
			frappe.db.commit()
			frappe.clear_cache(user=self.user)

	@contextmanager
	def partial_receivable(self):
		original = pcal_gate.permissions.visible_names

		def visible(doctype, names, filters=None):
			if doctype == SI:
				raise RuntimeError("Fixture invoice gate failed")
			return original(doctype, names, filters)

		with (
			self.restrict_to_customer(),
			patch.object(pcal_gate.permissions, "visible_names", side_effect=visible),
		):
			yield

	def set_index(self, **fields):
		frappe.db.set_value(DOCTYPE_STATE, self.company, fields)

	@contextmanager
	def index_fields(self, **fields):
		previous = frappe.db.get_value(DOCTYPE_STATE, self.company, list(fields), as_dict=True)
		self.set_index(**fields)
		frappe.db.commit()
		try:
			yield
		finally:
			frappe.db.rollback()
			self.set_index(**previous)
			frappe.db.commit()

	def rebuild_in_progress(self, fid):
		fields = dict(
			building_version=state.get(self.company).build_version + 1,
			building_window_set=0,
			building_started=CLOCK,
			building_heartbeat=CLOCK,
			rebuild_checkpoint=json.dumps({"phase": "2", "done": 42, "total": 100}),
		)
		if fid in {"F11", "F12"}:
			fields["build_version"] = 0
		elif fid == "F13":
			fields.update(lmin_payable=1, lmax_payable=0)
		else:
			fields["window_set"] = 0
			purge.purge_redis(self.company)
		return self.index_fields(**fields)

	@staticmethod
	def job_state(*, queued):
		return patch.object(
			states, "get_job_status", return_value=JobStatus.QUEUED if queued else JobStatus.STARTED
		)

	@contextmanager
	def open_preparing(self):
		current = state.get(self.company)
		key = keys.updating_key(self.company, current.build_version)
		watermark = current.ple_wm
		frappe.cache.set(
			key,
			json.dumps({"too_large": True, "ple_wm": watermark.isoformat() if watermark else None}),
			ex=60,
		)
		try:
			yield
		finally:
			frappe.cache.delete(key)

	def calendar_refresh_case(self, fid, options):
		if fid == "F26":
			return self.close_receivable()
		if fid == "F33":
			return self.payable_journal_mask()
		if fid == "F31":
			states.refresh_overdue(self.company, (options["ym"], options["view"]), False)
			states.refresh_overdue(
				self.company, (options["ym"], options["view"]), True, now=CLOCK - timedelta(minutes=30)
			)
		return nullcontext()

	def seed_due_day_list(self):
		# Leave the journal on the overview date while these invoice terms use a separate day.
		with freeze_site_time(CLOCK + timedelta(seconds=1), *_DELTA_CLOCKS, naming, item):
			self.invoice(side="Payable", terms=2, posting_date=date(2026, 11, 18))
			paid = self.invoice(side="Payable", terms=2, posting_date=date(2026, 11, 28), **self.usd_payable)
			self.payment_entry(paid, amount=Decimal("50"), term=paid.payment_schedule[0].payment_term)
			self.due_day_invoice = self.invoice(side="Payable", terms=0, posting_date=date(2026, 11, 28))
			frappe.db.commit()
			outcome = delta.run_delta(self.company, requeued=True)
			assert outcome.status == delta.DONE, outcome.status
		self.set_index(last_delta_at=CLOCK)
		frappe.db.commit()

	def mark_pending(self, invoice):
		term = next((row.payment_term for row in invoice.payment_schedule if row.payment_term), None)
		with freeze_site_time(CLOCK + timedelta(seconds=2)):
			self.payment_entry(invoice, amount=Decimal("10"), term=term)
			frappe.db.commit()

	def format_catalogue(self):
		# Each API answer contains only the requested company's currency.
		currencies = {}
		for code in resolve("F05")["data"]["formats"]["currency"]:
			frappe.db.set_value("Company", self.company, "default_currency", code)
			frappe.clear_document_cache("Company", self.company)
			try:
				with patch.object(frappe.local, "lang", "zh-TW"):
					data = self.data("get_context")
				currencies[code] = data["formats"]["currency"][code]
			finally:
				frappe.db.rollback()
				frappe.clear_document_cache("Company", self.company)
		return {"ok": True, "data": {"formats": {**data["formats"], "currency": currencies}}}

	@staticmethod
	@contextmanager
	def mail_configured(enabled):
		with (
			patch.object(EmailAccount, "find_one_by_filters", return_value=object() if enabled else None),
			patch.object(EmailAccount, "find_from_config", return_value=None),
			patch.object(frappe, "are_emails_muted", return_value=False),
		):
			yield

	def start_export(self):
		request = dict(kind="open_bucket", side="receivable", bucket="overdue")
		result = self.call("export_list", **request)
		assert result["ok"], result.get("code")
		export_id = result["data"]["export_id"]
		self.exports.add(export_id)
		queued = self.enqueue.call_args
		assert queued.args[0] == jobs.EXPORT_METHOD
		assert queued.kwargs["export_id"] == export_id
		return result, export_id, queued

	def check_file(self, test, complete):
		filename = complete["file_name"]
		url = complete["file_url"]
		self.files.add(url)
		test.assertTrue(export_job.is_jarvis_file(filename))
		test.assertEqual(url, f"/private/files/{filename}")
		file = frappe.db.get_value("File", {"file_url": url}, ("owner", "is_private"), as_dict=True)
		test.assertIsNotNone(file)
		test.assertEqual(file.owner, self.user)
		test.assertEqual(file.is_private, 1)
		filename = Path(frappe.get_site_path("private", "files", filename))
		with filename.open(encoding="utf-8-sig", newline="") as stream:
			header, *rows = csv.reader(stream)
		test.assertEqual(header[0], "Voucher No")
		test.assertEqual(len(rows), complete["rows"])

	def notices(self):
		return frappe.get_all("Notification Log", filters={"for_user": self.user}, fields=["link"])

	def clear_notices(self):
		frappe.db.delete("Notification Log", {"for_user": self.user})
		frappe.db.commit()

	def clean(self):
		frappe.db.rollback()
		if self.http_sid:
			delete_session(self.http_sid, user=self.user)
		purge.purge_redis(self.company)
		for export_id in self.exports:
			key = keys.export_status_key(export_id)
			url = frappe.cache.execute_command("HGET", key, "file_url")
			if url:
				self.files.add(url.decode())
			frappe.cache.delete(key)
		for url in self.files:
			for name in frappe.get_all("File", filters={"file_url": url, "owner": self.user}, pluck="name"):
				frappe.delete_doc("File", name, ignore_permissions=True, delete_permanently=True)
			filename = url.rsplit("/", 1)[-1]
			if export_job.is_jarvis_file(filename):
				Path(frappe.get_site_path("private", "files", filename)).unlink(missing_ok=True)
		for user in self._mask_users:
			restricted.purge_user(user)
			frappe.cache.delete(keys.export_rl_key(user), keys.export_user_key(user))
			for doctype, field in (
				("Notification Log", "for_user"),
				("Access Log", "user"),
				("Jarvis User Settings", "user"),
				("User Permission", "user"),
			):
				_delete_rows(doctype, {field: user})
			frappe.delete_doc("User", user, ignore_permissions=True, force=True, delete_permanently=True)
		for doctype in INDEX_DOCTYPES:
			frappe.db.delete(doctype, {"company": self.company})
		self.cleanup()
		frappe.db.commit()

	@staticmethod
	def clear_slots():
		frappe.cache.delete(
			*keys.restricted_slot_keys(),
			*keys.export_site_slot_keys(),
			keys.export_wait_key(),
			keys.warm_lease_key(),
		)


def day_due(*, side="payable", day=DAY):
	return dict(kind="day", view="due", side=side, date=day)


@contextmanager
def inline_export_status(fixture, export_id):
	"""Observe the public poll after the worker's first chunk records progress."""
	original = export_job._Heartbeat.check
	running = []

	def check(heartbeat, written=None, estimated=None):
		original(heartbeat, written, estimated)
		if written is not None and not running:
			running.append(fixture.call("get_export_status", export_id=export_id))

	with patch.object(export_job._Heartbeat, "check", check):
		yield running


def post_csv(fixture, fid):
	"""Run the real POST and CSV response hook with the contract's fixed row inputs."""
	selection = day_due() if fid == "F50" else {"kind": "adjustments", "side": "receivable"}
	rows = _csv_rows(fid)
	original = lists.ListSource.execute

	def execute(source, conn, chunk):
		if isinstance(source.params, dict) and source.params.get("company") == fixture.company:
			yield rows
		else:
			yield from original(source, conn, chunk)

	client = get_test_client(use_cookies=False)
	site, sites_path = frappe.local.site, frappe.local.sites_path
	with (
		patch("frappe.app._sites_path", sites_path),
		patch.object(lists.ListSource, "execute", execute),
		patch.object(formats, "share_precision", return_value=2),
	):
		with ThreadPoolExecutor(max_workers=1) as pool:
			if fixture.http_sid is None:
				fixture.http_sid = pool.submit(_http_session, site, sites_path, fixture.user).result()
			request = partial(
				client.post,
				f"/api/method/{METHOD}.export_list",
				headers={
					"X-Frappe-Site-Name": site,
					"Cookie": f"sid={fixture.http_sid}",
					"Accept-Language": "en",
				},
				json={"company": fixture.company, **selection},
				buffered=True,
			)
			return pool.submit(_read_http, request).result()


def _http_session(site, sites_path, user):
	frappe.init(site, sites_path=sites_path)
	try:
		frappe.connect()
		set_request(path="/")
		frappe.local.request_ip = "127.0.0.1"
		return Session(user=user, user_type="System User").sid
	finally:
		frappe.destroy()


def _read_http(request):
	response = request()
	try:
		response.get_data()
		return response
	finally:
		response.close()


def _csv_rows(fid):
	"""Use the JSON list rows as independent inputs for the exact CSV goldens."""
	rows = resolve("F40" if fid == "F50" else "F43")["data"]["rows"]
	if fid == "F57":
		order = (
			"ACC-PAY-2026-00312",
			"SINV-RET-26-03819",
			"ACC-PAY-2026-00314",
			"SINV-RET-26-03835",
			"SINV-RET-26-03817",
		)
		by_number = {row["voucher_no"]: row for row in rows}
		rows = [by_number[voucher] for voucher in order]
	return [_sql_row(row) for row in rows]


def _sql_row(row):
	companies = ("net", "grand", "total")
	company = row["company"]
	party = row["party_currency"]
	term = row["term"] or {"idx": 0, "count": 1}
	return {
		**row,
		"term_idx": term["idx"],
		"term_count": term["count"],
		"account_currency": party["currency"],
		"party_amounts_from_base": False,
		**dict(zip(companies, _book_amounts(company), strict=True)),
		**{f"party_{key}": value for key, value in zip(companies, _book_amounts(party), strict=True)},
		"open_company": company["outstanding"],
		"open_account": party["outstanding"],
	}


def _book_amounts(amounts):
	net = amounts["net"]
	grand = str(Decimal(net) + Decimal(amounts["tax"])) if net is not None else None
	return net, grand, amounts["total"]
