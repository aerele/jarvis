"""Check switch-off behavior for the batch permission evaluator."""

import ast
import inspect
import sys
from contextlib import ExitStack
from unittest.mock import patch

import frappe

from jarvis.payment_calendar import (
	batch_permission,
	compatibility,
	permissions,
	read_log,
)
from jarvis.payment_calendar.errors import CalendarSourceUnavailable
from jarvis.permission_hooks import effective_hooks
from jarvis.tests.batch_permission_fixtures import (
	HOOK_PATH,
	HOOK_STATE,
	SI,
	BatchCase,
	hooks,
	oracle,
	session_as,
	strict,
)
from jarvis.tests.test_batch_permission_limits import forget_local

SWITCH = batch_permission.SWITCH
CUSTOMER = "Customer"


def todays_visible_names(doctype, names, filters=None):
	"""`permissions.visible_names` as it was at 4452fb395, written out so the new code is not its own judge.

	Returns the visible names and whether the per-document loop ran."""
	names = sorted(set(names))
	allowed = set()
	try:
		for offset in range(0, len(names), 500):
			allowed.update(
				frappe.get_list(
					doctype,
					filters={**(filters or {}), "name": ["in", names[offset : offset + 500]]},
					pluck="name",
					limit_page_length=0,
				)
			)
	except (frappe.PermissionError, frappe.DoesNotExistError):
		return set(), False
	registered = effective_hooks("has_permission")
	if registered.get(doctype) or registered.get("*"):
		ptype = "select" if frappe.only_has_select_perm(doctype) else "read"
		visible = set()
		for name in allowed:
			try:
				if frappe.has_permission(doctype, ptype, doc=name):
					visible.add(name)
			except (frappe.DoesNotExistError, frappe.PermissionError):
				continue
		return visible, True
	return allowed, False


class SwitchOffCase(BatchCase):
	def setUp(self):
		super().setUp()
		stack = ExitStack()
		self.addCleanup(stack.close)
		stack.enter_context(patch.dict(frappe.local.conf, {SWITCH: 0}))
		forget_local()
		self.addCleanup(forget_local)
		self.addCleanup(frappe.set_user, "Administrator")
		self.parse_callers: list[str] = []
		real_parse = ast.parse

		def parse(*args, **kwargs):
			caller = sys._getframe(1).f_globals.get("__name__")
			self.parse_callers.append(caller)
			return real_parse(*args, **kwargs)

		self.commands: list[str] = []
		real_command = frappe.cache.execute_command

		def command(*args, **kwargs):
			self.commands.append(str(args[0]).upper() if args else "")
			return real_command(*args, **kwargs)

		self.plan = stack.enter_context(patch.object(batch_permission, "batch_plan"))
		self.evaluate = stack.enter_context(patch.object(batch_permission, "_evaluate_batch"))
		self.site_count = stack.enter_context(patch.object(read_log, "site_count"))
		self.stop = stack.enter_context(patch.object(batch_permission, "permission_stop"))
		stack.enter_context(patch.object(ast, "parse", parse))
		stack.enter_context(patch.object(frappe.cache, "execute_command", command))
		self.loop = stack.enter_context(
			patch.object(permissions, "_visible_names_per_doc", wraps=permissions._visible_names_per_doc)
		)

	def assert_nothing_of_the_batch_ran(self):
		self.plan.assert_not_called()
		self.evaluate.assert_not_called()
		self.site_count.assert_not_called()
		self.stop.assert_not_called()
		self.assertNotIn("jarvis.payment_calendar.compatibility", self.parse_callers)
		self.assertNotIn("EXISTS", self.commands, "no breaker key is read with the switch off")
		for name in (batch_permission.STATS, batch_permission.EVENTS, batch_permission.FREEZE):
			self.assertFalse(getattr(frappe.local, name, None), name)
		self.assertFalse(getattr(frappe.local, batch_permission.TRIPPED, False))


class TestVisibleNames(SwitchOffCase):
	def run_cases(self, extra):
		f = self.f
		ran_a_loop = []
		deny = {f.si_hook_deny, f.si_plain}
		for strict_on in (True, False):
			for user in (f.u1, f.u3, f.u4, f.u5):
				for doctype in (SI, CUSTOMER):
					with self.subTest(strict=strict_on, user=user, doctype=doctype):
						names = set(f.names(doctype))
						HOOK_STATE["deny"] = deny
						with strict(strict_on), hooks(extra), session_as(user):
							expected, looped = todays_visible_names(doctype, names)
							self.loop.reset_mock()
							got = permissions.visible_names(doctype, set(names))
						self.assertEqual(got, expected)
						self.assertEqual(self.loop.call_count, int(looped))
						ran_a_loop.append(looped)
						self.assert_nothing_of_the_batch_ran()
						self.commands.clear()
		HOOK_STATE.clear()
		self.assertTrue(any(ran_a_loop), "some case must take the per-document branch")

	def test_the_per_document_branch_gives_todays_result_and_runs_nothing_of_the_batch(self):
		self.run_cases({SI: [HOOK_PATH + "deny_listed"], CUSTOMER: [HOOK_PATH + "deny_listed"]})

	def test_a_wildcard_hook_takes_the_same_branch(self):
		self.run_cases({"*": [HOOK_PATH + "deny_listed"]})

	def test_the_entry_points_keep_their_signatures(self):
		self.assertEqual(
			str(inspect.signature(permissions.visible_names)),
			"(doctype: str, names, filters: dict | None = None) -> set[str]",
		)
		self.assertEqual(
			str(inspect.signature(self.loop._mock_wraps)),
			"(doctype: str, allowed: set[str], ptype: str) -> set[str]",
		)

	def test_a_forced_permission_pin_drift_does_not_change_the_reader_pin_check(self):
		before = compatibility.reader_pin_drift()
		with patch.object(compatibility, "permission_pin_drift", return_value=["Some.pin"]) as drift:
			self.assertEqual(compatibility.reader_pin_drift(), before)
		drift.assert_not_called()


class TestFrozenDoctypeWithTheSwitchOff(BatchCase):
	"""Once a freeze entry exists, the switch off still writes no stat, counter or event."""

	def setUp(self):
		super().setUp()
		stack = ExitStack()
		self.addCleanup(stack.close)
		stack.enter_context(patch.dict(frappe.local.conf, {SWITCH: 1}))
		self.site_count = stack.enter_context(patch.object(read_log, "site_count"))
		forget_local()
		self.addCleanup(forget_local)
		self.addCleanup(frappe.set_user, "Administrator")
		self.names = set(self.f.names(SI))
		batch_permission.begin_mode_freeze()

	def stats(self):
		return list(getattr(frappe.local, batch_permission.STATS, None) or [])

	def events(self):
		return list(getattr(frappe.local, batch_permission.EVENTS, None) or [])

	def freeze_as(self, gate):
		"""The first call of the job for the doctype, with the live gate `gate` (None: the batch runs)."""
		with patch.object(batch_permission, "_live_gate", return_value=gate), session_as(self.f.u1):
			batch_permission.batch_visible(SI, set(self.names), "read")

	def call_with_the_switch_off(self):
		frappe.local.conf[SWITCH] = 0
		with session_as(self.f.u1):
			return batch_permission.batch_visible(SI, set(self.names), "read")

	def test_a_doctype_frozen_as_per_document_stays_silent_and_gives_todays_result(self):
		self.freeze_as("breaker")
		before = (len(self.stats()), len(self.events()), self.site_count.call_count)
		got = self.call_with_the_switch_off()
		with session_as(self.f.u1):
			self.assertEqual(got, oracle(SI, self.names, "read"))
		self.assertEqual((len(self.stats()), len(self.events()), self.site_count.call_count), before)

	def test_a_doctype_frozen_as_batch_refuses_the_job_in_silence(self):
		self.freeze_as(None)
		before = (len(self.stats()), len(self.events()), self.site_count.call_count)
		with (
			patch.object(batch_permission, "_poison_view") as poison,
			self.assertRaises(CalendarSourceUnavailable) as raised,
		):
			self.call_with_the_switch_off()
		self.assertEqual(raised.exception.code, "source_changed")
		poison.assert_called_once()
		self.assertEqual((len(self.stats()), len(self.events()), self.site_count.call_count), before)

	def test_after_a_trip_the_same_call_is_recorded(self):
		self.freeze_as("breaker")
		frappe.local.conf[SWITCH] = 0
		setattr(frappe.local, batch_permission.TRIPPED, True)
		before = len(self.stats())
		with session_as(self.f.u1):
			batch_permission.batch_visible(SI, set(self.names), "read")
		self.assertEqual(len(self.stats()), before + 1)
		self.assertEqual(self.stats()[-1]["reason"], "tripped")
