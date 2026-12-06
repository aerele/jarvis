"""Open index seeds and a second database session for B6."""

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from threading import Event
from zoneinfo import ZoneInfo

import frappe
from freezegun import freeze_time

from jarvis.payment_calendar.open_index import delta, state, writer
from jarvis.payment_calendar.open_index.change_sources import SOURCES
from jarvis.payment_calendar.open_index.constants import DOCTYPE_STATE
from jarvis.payment_calendar.open_index.lock import writer_lock
from jarvis.tests.pcal_v2_fixtures import V2Fixtures
from jarvis.tests.test_pcal_v2_writer import _item, _result

CLOCK = datetime(2026, 12, 6, 12)
TODAY = CLOCK.date()
BUILD = 71


class OpenFixtures(V2Fixtures):
	def open_build(self):
		state.create(self.company)
		frappe.db.set_value(
			DOCTYPE_STATE,
			self.company,
			{
				"build_version": BUILD,
				"window_set": 1,
				"lmin_receivable": 0,
				"lmax_receivable": 90,
				"lmin_payable": 0,
				"lmax_payable": 90,
				**{f"{source}_wm": CLOCK - timedelta(minutes=1) for source in SOURCES},
			},
		)

	def apply_items(self, *rows, build=BUILD):
		with writer_lock(self.company) as lock:
			current = state.begin_write(lock)
			writer.apply(lock, self.company, build, _result(rows))
			state.save(lock, current, {})
			frappe.db.commit()

	def open_item(self, label, *, doctype="Sales Invoice", build=BUILD, **fields):
		return _item(
			self.company,
			build,
			doctype,
			f"{self.prefix}-{label}",
			**{"posting_date": TODAY, "due_date": TODAY, **fields},
		)

	def apply_delta(self):
		frappe.db.commit()
		return delta.run_delta(self.company, requeued=True)

	def forked_delta(self):
		with ThreadPoolExecutor(max_workers=1) as pool:
			return pool.submit(self._fresh_session(delta.run_delta), self.company, requeued=True).result()

	@contextmanager
	def uncommitted_invoice(self):
		submitted = Future()
		finish = Event()

		def submit():
			try:
				invoice = self.invoice(terms=0)
				submitted.set_result(invoice.name)
				if not finish.wait(timeout=20):
					raise TimeoutError("The updating scan did not finish")
				frappe.db.commit()
			except Exception as error:
				if not submitted.done():
					submitted.set_exception(error)
				raise

		with ThreadPoolExecutor(max_workers=1) as pool:
			worker = pool.submit(self._fresh_session(submit))
			try:
				yield submitted.result(timeout=20)
			finally:
				finish.set()
				worker.result()

	def _fresh_session(self, fn):
		site, sites_path = frappe.local.site, frappe.local.sites_path

		def run(*args, **kwargs):
			frappe.init(site, sites_path=sites_path)
			try:
				frappe.connect()
				return fn(*args, **kwargs)
			finally:
				frappe.destroy()

		return run


def freeze_site_time(moment):
	return freeze_time(moment.replace(tzinfo=ZoneInfo(frappe.utils.get_system_timezone())))


@contextmanager
def reader(isolation):
	conn = frappe.db.get_connection()
	try:
		with conn.cursor() as cursor:
			cursor.execute(f"SET SESSION TRANSACTION ISOLATION LEVEL {isolation}")
			cursor.execute("START TRANSACTION READ ONLY")
		yield conn
	finally:
		conn.close()
