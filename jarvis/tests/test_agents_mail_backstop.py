"""SEC-4 (M-041) backstop: while a user agent's tool body runs, the mail layer itself refuses
mail, whatever name the call used (``jarvis.tools._agent_mail``).

``tools.registry.dispatch`` opens the scope; the hooks in ``hooks.py`` refuse inside it. The
root Jarvis chat, people in Desk and the sanctioned ``send_email`` tool are never judged; a
customer's Notification that fires on the agent's legitimate save stays free.
"""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.email.email_body import EMail
from frappe.tests.utils import FrappeTestCase

from jarvis.exceptions import PermissionDeniedError
from jarvis.tools import _agent_mail, registry

REFUSED = _agent_mail.EMAIL_REFUSED


def _agent_scope():
	return _agent_mail.agent_scope("create_doc", True)


def _message() -> EMail:
	# An outgoing account stub: the hook runs in make(), which never reads it.
	return EMail(
		sender="agent-test@example.com",
		recipients=["someone@example.com"],
		subject="Hello",
		email_account=frappe._dict(name="stub"),
	)


def _as_agent(value=True):
	return patch("jarvis.tools._own_records.in_agent", return_value=value)


class TestAgentMailBackstop(FrappeTestCase):
	def tearDown(self):
		frappe.local.jarvis_agent_mail_block = False
		super().tearDown()

	# The mail layer, inside and outside an agent's call

	def test_a_message_built_in_an_agent_call_is_refused(self):
		with _agent_scope(), self.assertRaises(PermissionDeniedError) as ctx:
			_message().make()
		self.assertEqual(str(ctx.exception), REFUSED)

	def test_a_message_built_outside_an_agent_call_is_not_judged(self):
		_message().make()  # no raise: a person or the root chat

	def test_an_email_queue_row_written_in_an_agent_call_is_refused(self):
		doc = frappe.get_doc(
			{
				"doctype": "Email Queue",
				"sender": "agent-test@example.com",
				"message": "hello",
				"recipients": [{"recipient": "someone@example.com"}],
			}
		)
		with _agent_scope(), self.assertRaises(PermissionDeniedError) as ctx:
			doc.insert(ignore_permissions=True)
		self.assertEqual(str(ctx.exception), REFUSED)
		self.assertFalse(
			frappe.db.exists("Email Queue", {"message": "hello", "sender": "agent-test@example.com"})
		)

	def test_an_outgoing_communication_is_refused_and_a_received_one_is_not(self):
		sent = frappe.get_doc(
			{
				"doctype": "Communication",
				"communication_medium": "Email",
				"sent_or_received": "Sent",
				"subject": "x",
				"recipients": "someone@example.com",
			}
		)
		with _agent_scope(), self.assertRaises(PermissionDeniedError):
			sent.insert(ignore_permissions=True)
		received = frappe._dict(
			doctype="Communication", communication_medium="Email", sent_or_received="Received"
		)
		phone = frappe._dict(doctype="Communication", communication_medium="Phone", sent_or_received="Sent")
		with _agent_scope():
			_agent_mail.guard_mail_doc(received)
			_agent_mail.guard_mail_doc(phone)

	def test_records_that_send_mail_later_are_refused(self):
		for doctype in ("Notification", "Auto Email Report", "Newsletter", "Email Template", "Email Account"):
			with self.subTest(doctype=doctype), _agent_scope(), self.assertRaises(PermissionDeniedError):
				_agent_mail.guard_mail_doc(frappe._dict(doctype=doctype))
		with _agent_scope():
			_agent_mail.guard_mail_doc(frappe._dict(doctype="Auto Repeat", notify_by_email=0))
			with self.assertRaises(PermissionDeniedError):
				_agent_mail.guard_mail_doc(frappe._dict(doctype="Auto Repeat", notify_by_email=1))
			with self.assertRaises(PermissionDeniedError):
				_agent_mail.guard_mail_doc(frappe._dict(doctype="Email Campaign"))

	def test_a_payment_request_that_mails_its_link_is_refused_at_submit(self):
		# ERPNext queues frappe.sendmail itself as a job on submit: stopped at the submit.
		def request(**values):
			base = {
				"doctype": "Payment Request",
				"docstatus": 1,
				"payment_request_type": "Inward",
				"payment_channel": "Email",
				"mute_email": 0,
			}
			return frappe._dict({**base, **values})

		with _agent_scope():
			with self.assertRaises(PermissionDeniedError):
				_agent_mail.guard_mail_doc(request())
			_agent_mail.guard_mail_doc(request(mute_email=1))  # muted: no mail
			_agent_mail.guard_mail_doc(request(docstatus=0))  # a draft: no mail yet
			_agent_mail.guard_mail_doc(request(payment_request_type="Outward"))
			_agent_mail.guard_mail_doc(request(payment_channel="Phone"))
		_agent_mail.guard_mail_doc(request())  # a person submits it from Desk

	def test_the_hooks_do_nothing_outside_an_agent_call(self):
		_agent_mail.guard_mail_body()
		for doctype in ("Email Queue", "Communication", "Notification", "Newsletter"):
			_agent_mail.guard_mail_doc(frappe._dict(doctype=doctype, sent_or_received="Sent"))

	# The site's own automation on the agent's legitimate save

	def test_a_customer_notification_on_the_agents_save_still_sends(self):
		from frappe.email.doctype.notification.notification import evaluate_alert

		seen = []

		def send(alert, doc):
			# Notification.send -> frappe.sendmail -> the message hook and the Email Queue hook.
			_agent_mail.guard_mail_body()
			_agent_mail.guard_mail_doc(frappe._dict(doctype="Email Queue"))
			seen.append(doc.name)

		alert = frappe.get_doc(
			{
				"doctype": "Notification",
				"subject": "New to do",
				"document_type": "ToDo",
				"event": "New",
				"channel": "Email",
				"message": "A new to do",
			}
		)
		todo = frappe.new_doc("ToDo")  # new: evaluate_alert does not reload it
		todo.update({"description": "agent made this", "name": "todo-sec4"})
		with (
			patch("frappe.email.doctype.notification.notification.Notification.send", send),
			_agent_scope(),
		):
			evaluate_alert(todo, alert, "New")
			# The same mail sent by the agent's own code is refused.
			with self.assertRaises(PermissionDeniedError):
				_agent_mail.guard_mail_body()
		self.assertEqual(seen, ["todo-sec4"])

	def test_a_document_server_script_on_the_agents_save_still_sends(self):
		from frappe.core.doctype.server_script import server_script_utils

		script = frappe._dict(execute_doc=lambda doc: _agent_mail.guard_mail_body())
		with (
			patch.object(
				server_script_utils, "get_server_script_map", return_value={"ToDo": {"Before Insert": ["s1"]}}
			),
			patch("frappe.get_cached_doc", return_value=script),
			_agent_scope(),
		):
			server_script_utils.run_server_script_for_doc_event(frappe._dict(doctype="ToDo"), "before_insert")

	# The scope: who gets it, and that it never outlives the call

	def _spy(self, seen, error=None):
		def spy(*args, **kwargs):
			seen.append(_agent_mail.active())
			if error:
				raise error
			return {"ok": True}

		return spy

	def test_a_user_agents_tool_body_runs_in_the_scope(self):
		seen = []
		with patch.dict(registry._TOOLS, {"get_doc": self._spy(seen)}), _as_agent():
			registry.dispatch("get_doc", {"doctype": "ToDo", "name": "x"})
		self.assertEqual(seen, [True])
		self.assertFalse(_agent_mail.active())

	def test_the_scope_is_cleared_when_the_tool_raises(self):
		seen = []
		with (
			patch.dict(registry._TOOLS, {"get_doc": self._spy(seen, RuntimeError("boom"))}),
			_as_agent(),
			self.assertRaises(RuntimeError),
		):
			registry.dispatch("get_doc", {"doctype": "ToDo", "name": "x"})
		self.assertEqual(seen, [True])
		self.assertFalse(_agent_mail.active())
		_message().make()  # the next call on this worker is not refused

	def test_the_main_assistant_runs_outside_the_scope(self):
		seen = []
		with patch.dict(registry._TOOLS, {"get_doc": self._spy(seen)}), _as_agent(False):
			registry.dispatch("get_doc", {"doctype": "ToDo", "name": "x"})
		self.assertEqual(seen, [False])

	def test_the_sanctioned_send_email_tool_is_not_judged(self):
		seen = []
		args = {"recipients": "someone@example.com", "subject": "s", "content": "c"}
		with (
			patch.dict(registry._TOOLS, {"send_email": self._spy(seen)}),
			patch.object(_agent_mail, "_agent_has", return_value=True),
			_as_agent(),
		):
			registry.dispatch("send_email", args)
		self.assertEqual(seen, [False])

	def test_send_email_needs_the_tool_on_the_agents_list(self):
		from jarvis.chat import user_agents

		args = {"recipients": "someone@example.com", "subject": "s", "content": "c"}
		context = frappe._dict(agent="sec4-agent", routine=False, channel=False)
		with patch.object(user_agents, "agent_context", return_value=context):
			# The agent row is gone (or never had the tool): refused.
			self.assertEqual(_agent_mail.refusal("send_email", args, True), REFUSED)
			with (
				patch.object(_agent_mail, "_agent_row", return_value=frappe._dict(name="sec4-agent")),
				patch.object(user_agents, "effective_tools", return_value=["get_list"]),
			):
				self.assertEqual(_agent_mail.refusal("send_email", args, True), REFUSED)
			with (
				patch.object(_agent_mail, "_agent_row", return_value=frappe._dict(name="sec4-agent")),
				patch.object(user_agents, "effective_tools", return_value=["send_email"]),
			):
				self.assertIsNone(_agent_mail.refusal("send_email", args, True))
		# A confirmed card (no session key) was judged at park.
		with patch.object(user_agents, "agent_context", return_value=None):
			self.assertIsNone(_agent_mail.refusal("send_email", args, True))
		# The main assistant is never judged.
		self.assertIsNone(_agent_mail.refusal("send_email", args, False))

	def test_a_routine_step_runs_in_the_scope(self):
		seen = []
		before = (frappe.flags.in_agent_routine, frappe.flags.agent_routine_agent)
		frappe.flags.in_agent_routine, frappe.flags.agent_routine_agent = True, None
		try:
			with patch.dict(registry._TOOLS, {"get_doc": self._spy(seen)}):
				registry.dispatch("get_doc", {"doctype": "ToDo", "name": "x"})
		finally:
			frappe.flags.in_agent_routine, frappe.flags.agent_routine_agent = before
		self.assertEqual(seen, [True])

	# The name layer on the agents' other write tools

	def test_an_agent_write_tool_naming_a_mail_doctype_is_refused(self):
		calls = {
			"create_doc": {"doctype": "Email Queue", "values": {"message": "x"}},
			"update_doc": {"doctype": "communication", "name": "x", "changes": {"subject": "y"}},
			"submit_doc": {"doctype": "Newsletter", "name": "x"},
			"add_comment": {"doctype": "Notification", "name": "x", "content": "y"},
		}
		for tool, args in calls.items():
			with self.subTest(tool=tool), _as_agent(), self.assertRaises(PermissionDeniedError) as ctx:
				registry.dispatch(tool, dict(args))
			self.assertEqual(str(ctx.exception), REFUSED)
			self.assertEqual(_agent_mail.refusal(tool, dict(args), True), REFUSED)
			self.assertIsNone(_agent_mail.refusal(tool, dict(args), False))

	def test_a_read_of_a_mail_doctype_is_not_refused_by_name(self):
		self.assertIsNone(_agent_mail.refusal("get_list", {"doctype": "Communication"}, True))
