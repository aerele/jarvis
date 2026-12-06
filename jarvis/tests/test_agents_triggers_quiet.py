"""SQ19: the quiet window after a routine's own write quiets only that write, never a
person's later submit, cancel or save; an agent still never starts itself in a loop.

``runner.start`` is mocked; the touch marks are removed after each test."""

from __future__ import annotations

from unittest.mock import patch

import frappe

from jarvis.agents import triggers
from jarvis.tests._user_agent_helpers import OWNER
from jarvis.tests.test_agents_triggers_hardening import TriggerCase


class TestQuietWindow(TriggerCase):
	def setUp(self):
		super().setUp()
		self.person = self._start(patch("jarvis.agents.triggers._person_request", return_value=False))

	def written_by_routine(self):
		"""A ToDo a routine just wrote: made, then marked the way ``steps._mark_touched`` marks it."""
		doc = self.todo()
		self.start.reset_mock()
		triggers.mark_touched("ToDo", doc.name)
		key = triggers.TOUCH_KEY.format(doctype="ToDo", name=doc.name)
		self.addCleanup(lambda: frappe.cache.delete_value(key))
		return doc

	def test_mark_keeps_the_version_the_routine_wrote(self):
		doc = self.written_by_routine()
		mark = frappe.cache.get_value(triggers.TOUCH_KEY.format(doctype="ToDo", name=doc.name), expires=True)
		self.assertEqual(mark, triggers._version(frappe.db.get_value("ToDo", doc.name, "modified")))

	def test_the_routines_own_write_starts_nothing(self):
		self.doc_routine()
		doc = self.written_by_routine()
		triggers.on_doc_event(doc, "on_update")  # the echo of that very write
		self.person.return_value = True  # even seen from a web request: same version
		triggers.on_doc_event(doc, "on_update")
		self.start.assert_not_called()

	def test_a_follow_up_save_in_a_background_job_stays_quiet(self):
		self.doc_routine()
		doc = self.written_by_routine()
		doc.description = "saved again by a follow-up job"
		doc.save(ignore_permissions=True)
		self.start.assert_not_called()

	def test_a_persons_submit_of_the_routines_draft_starts_the_next_routine(self):
		name = self.doc_routine(event="on_submit")
		doc = self.written_by_routine()
		# Inside the 120 s window, and from a background job (a Telegram press runs in one).
		triggers.on_doc_event(doc, "on_submit")
		self.start.assert_called_once()
		self.assertEqual(self.start.call_args[0][0], name)
		self.assertEqual(self.start.call_args[1]["run_user"], OWNER)

	def test_a_persons_cancel_inside_the_window_starts_its_routine(self):
		self.doc_routine(event="on_cancel")
		doc = self.written_by_routine()
		triggers.on_doc_event(doc, "on_cancel")
		self.start.assert_called_once()

	def test_a_persons_later_save_from_the_web_starts_its_routine(self):
		self.doc_routine()
		doc = self.written_by_routine()
		self.person.return_value = True
		doc.description = "edited by the owner in Desk"
		doc.save(ignore_permissions=True)
		self.start.assert_called_once()

	def test_a_submit_inside_a_routine_step_never_starts_a_routine(self):
		self.doc_routine(event="on_submit")
		doc = self.written_by_routine()
		frappe.flags.in_agent_routine = True
		self.addCleanup(lambda: setattr(frappe.flags, "in_agent_routine", False))
		triggers.on_doc_event(doc, "on_submit")
		self.start.assert_not_called()

	def test_an_old_mark_without_a_version_still_quiets(self):
		self.doc_routine()
		doc = self.todo()
		self.start.reset_mock()
		key = triggers.TOUCH_KEY.format(doctype="ToDo", name=doc.name)
		frappe.cache.set_value(key, 1, expires_in_sec=triggers.TOUCH_TTL_SEC)
		self.addCleanup(lambda: frappe.cache.delete_value(key))
		self.person.return_value = True
		doc.description = "x"
		doc.save(ignore_permissions=True)
		self.start.assert_not_called()

	def test_touched_rules(self):
		doc = self.written_by_routine()
		version = frappe.db.get_value("ToDo", doc.name, "modified")
		self.assertTrue(triggers.touched("ToDo", doc.name))
		self.assertTrue(triggers.touched("ToDo", doc.name, "on_update", version))
		self.assertTrue(triggers.touched("ToDo", doc.name, "after_insert", "2031-01-01 00:00:00"))
		self.assertFalse(triggers.touched("ToDo", doc.name, "on_submit", version))
		self.assertFalse(triggers.touched("ToDo", doc.name, "on_cancel", version))
		self.person.return_value = True
		self.assertFalse(triggers.touched("ToDo", doc.name, "on_update", "2031-01-01 00:00:00"))
		self.assertTrue(triggers.touched("ToDo", doc.name, "on_update", version))
		self.assertFalse(triggers.touched("ToDo", "not-written", "on_update", version))


class TestPersonRequest(TriggerCase):
	def test_an_agent_tool_call_over_the_web_is_not_a_person(self):
		frappe.local.request = object()
		self.addCleanup(lambda: delattr(frappe.local, "request"))
		with patch("jarvis.tools.registry.in_tool_dispatch", return_value=False):
			self.assertTrue(triggers._person_request())
		with patch("jarvis.tools.registry.in_tool_dispatch", return_value=True):
			self.assertFalse(triggers._person_request())

	def test_a_background_job_is_not_a_person(self):
		self.assertFalse(triggers._person_request())
