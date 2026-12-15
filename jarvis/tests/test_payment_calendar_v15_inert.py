"""Check that batch permissions stay on the per-document path on Frappe 15."""

from unittest import TestCase
from unittest.mock import patch

import frappe

from jarvis.payment_calendar import (
	batch_permission,
	read_log,
)
from jarvis.payment_calendar.scope import normalize_scope
from jarvis.tests.payment_calendar_fixtures import (
	CalendarFixtures,
	require_calendar_test_site,
	sync_outstanding,
)
from jarvis.tests.payment_calendar_majors import v15_only

KEY = "k" * 44
# A far-future date, so the counters of these cases never meet a real day's counters.
COUNTER_DATE = "2031-08-14"
SAVEPOINT = "calendar_v15_inert"
V15 = "a v15-only module"


def error_rows() -> int:
	"""The Error Log rows with a batch permission title; a case compares its own before and after."""
	query = "SELECT COUNT(*) FROM `tabError Log` WHERE method LIKE %s"
	return frappe.db.sql(query, ("Payment Calendar batch permission%",))[0][0]


def forget_batch_state():
	"""The per-request state of the batch permission check on `frappe.local` (stats, events, memos, trip)."""
	for name in (
		batch_permission.STATS,
		batch_permission.EVENTS,
		batch_permission.FREEZE,
		batch_permission.TRIPPED,
		batch_permission.PLAN_MEMO,
	):
		if hasattr(frappe.local, name):
			delattr(frappe.local, name)


class InertCase(TestCase):
	"""One savepoint and an explicit encryption key per case."""

	def setUp(self):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		frappe.db.savepoint(SAVEPOINT)
		self.addCleanup(self.rollback)
		patcher = patch.dict(frappe.conf, {"encryption_key": KEY})
		patcher.start()
		self.addCleanup(patcher.stop)
		patcher = patch.object(batch_permission, "_today", return_value=COUNTER_DATE)
		patcher.start()
		self.addCleanup(patcher.stop)
		self.rows_before = None

	def rollback(self):
		frappe.local.form_dict = frappe._dict()
		frappe.set_user("Administrator")
		forget_batch_state()
		frappe.db.rollback(save_point=SAVEPOINT)
		frappe.db.rollback()  # ends the transaction, so the raw writes leave no lock behind

	def watch_error_log(self):
		"""Count the batch permission Error Log rows now; `assert_no_new_error_log_row` compares."""
		self.rows_before = error_rows()

	def assert_no_new_error_log_row(self):
		self.assertIsNotNone(self.rows_before, "the case did not call watch_error_log")
		self.assertEqual(error_rows(), self.rows_before)

	def restricted_user(self):
		"""A user who may read the invoices of one company but not the one of another; (user, names, denied)."""
		fx, _ = self.fixtures()
		other = CalendarFixtures()
		own = {
			fx.insert("Sales Invoice", f"Inert{n}", customer=fx.customer, company=fx.company)
			for n in range(5)
		}
		denied = other.insert("Sales Invoice", "InertDenied", customer=other.customer, company=other.company)
		user = fx.user()
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": user,
				"allow": "Company",
				"for_value": fx.company,
				"apply_to_all_doctypes": 1,
			}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=user)
		self.addCleanup(frappe.clear_cache, user=user)
		return user, own | {denied}, denied

	def fixtures(self):
		"""A company with a fiscal year, a payable and a receivable invoice, and its scope."""
		fx = CalendarFixtures()
		fx.fiscal_year()
		frappe.cache().hdel("fiscal_years", fx.company)
		fx.invoice((100, 50), side="Payable", paid=30)
		fx.invoice((200,), side="Receivable", paid=20)
		sync_outstanding(fx.company)
		return fx, normalize_scope(fx.company, [fx.bank])

	def frappe_visible(self, doctype, names):
		"""The names the session user may read, by Frappe's own check, one document at a time."""
		return {name for name in names if frappe.has_permission(doctype, "read", doc=name)}


@v15_only(V15)
class TestInactiveOnADefaultSite(InertCase):
	"""The switch and operator status on a v15 site."""

	def test_the_batch_switch_absent_is_the_per_document_loop_and_writes_nothing(self):
		"""The site must not set the switch (a site that does fails this case on purpose)."""
		user, names, denied = self.restricted_user()
		self.assertNotIn(batch_permission.SWITCH, frappe.conf)
		frappe.set_user(user)
		self.assertEqual(batch_permission._live_gate("Sales Invoice"), "switch_off")
		with (
			patch.object(batch_permission, "batch_plan") as plan,
			patch.object(read_log, "site_count") as site_count,
			patch.object(batch_permission, "queue_event") as queue_event,
		):
			result = batch_permission.batch_visible("Sales Invoice", names, "read")
		# An oracle that does not share the code under test: Frappe's own document check. It must filter.
		oracle = self.frappe_visible("Sales Invoice", names)
		self.assertTrue(oracle)
		self.assertIn(denied, names)
		self.assertNotIn(denied, oracle)
		self.assertEqual(result, oracle)
		plan.assert_not_called()
		site_count.assert_not_called()
		queue_event.assert_not_called()
		for name in (batch_permission.STATS, batch_permission.EVENTS, batch_permission.FREEZE):
			self.assertFalse(getattr(frappe.local, name, None), name)

	def test_the_batch_switch_on_stays_per_document_while_the_permission_pins_have_no_v15_entry(self):
		"""Switch = 1 by the request config only: the plan reason is `pin_drift` and Frappe's own check decides."""
		user, names, denied = self.restricted_user()
		self.assertGreater(len(names), batch_permission.SMALL_INPUT)
		frappe.set_user(user)
		with (
			patch.dict(frappe.local.conf, {batch_permission.SWITCH: 1}),
			# A key prefix of this case only: the site's own breaker keys are neither read nor deleted.
			patch.object(
				batch_permission, "BREAKER_KEY", f"jarvis:pcal:inert:{frappe.generate_hash(length=8)}:"
			),
			patch.object(frappe.installer, "update_site_config") as update_site_config,
			patch.object(read_log, "error_log_once") as error_log,
			patch.object(read_log, "site_count", return_value=1) as site_count,
		):
			forget_batch_state()
			result = batch_permission.batch_visible("Sales Invoice", names, "read")
			plan = batch_permission.batch_plan("Sales Invoice")
			oracle = self.frappe_visible("Sales Invoice", names)
		self.assertEqual((plan.mode, plan.reason), ("per_doc", "pin_drift"))
		self.assertTrue(oracle)
		self.assertNotIn(denied, oracle)
		self.assertEqual(result, oracle)
		update_site_config.assert_not_called()
		site_count.assert_any_call("permission_batch:pin_drift", COUNTER_DATE)
		# The pin check of the plan builder queues one event for the drift, and nothing else is written.
		titles = {call.args[0] for call in error_log.call_args_list}
		self.assertEqual(titles, {f"{batch_permission.EVENT_TITLE} pcal_permission_pin_drift"})

	def test_batch_permission_status_on_a_default_site_only_reads(self):
		"""The operator's recipe (`batch_permission.status`): the switch is off, the plans are per document, nothing is written."""
		self.watch_error_log()
		with (
			# a key prefix of this case only: no breaker of the site is read
			patch.object(
				batch_permission, "BREAKER_KEY", f"jarvis:pcal:inert:{frappe.generate_hash(length=8)}:"
			),
			patch.object(read_log, "site_count") as site_count,
		):
			report = batch_permission.status()
		self.assertFalse(report["switch"])
		self.assertEqual(
			(report["breakers"], report["latch_write_failed"], report["counters"]), ([], False, {})
		)
		self.assertTrue(report["pin_drift"])  # no v15 entry: the pins have drifted by definition
		self.assertEqual(
			{doctype: (plan["mode"], plan["reason"]) for doctype, plan in report["plans"].items()},
			{doctype: ("per_doc", "pin_drift") for doctype in batch_permission.EXPECT_BATCH},
		)
		site_count.assert_not_called()
		self.assert_no_new_error_log_row()
