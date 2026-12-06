"""Tests for jarvis.tools.run_method - classify-and-dispatch between a
whitelisted Python method (dotted path) and a Server Script API method
(bare api_method name), plus the Jarvis Settings blocklist and input /
permission errors. Runs against real Frappe (the whitelist gate and the
server-script map are the real security boundary; exercising them for real
is more meaningful than mocking them)."""

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.exceptions import InvalidArgumentError, PermissionDeniedError
from jarvis.tests._safe_exec import enable_safe_exec
from jarvis.tools.run_method import run_method

# An API-type Server Script created once for the whole class. Its api_method
# is a bare name (no dots), exactly what run_method must recognise as a
# server script rather than a Python dotted path.
_API_METHOD = "jarvis_test_say_my_name"
_SCRIPT = "frappe.response['message'] = 'name is ' + (frappe.form_dict.get('who') or 'nobody')"

# A second API script that returns via frappe.flags instead of frappe.response,
# to cover run_method's flags-return branch.
_FLAGS_METHOD = "jarvis_test_flags_out"
_FLAGS_SCRIPT = "frappe.flags['result'] = 'via flags: ' + (frappe.form_dict.get('who') or 'nobody')"

# A non-single doctype whose controller has a whitelisted method
# (Report.toggle_disable) for the doc-bound dispatch path.
_REPORT = "jarvis_test_report"


def _set_blocklist(value: str) -> None:
	# Write straight to the Single instead of doc.save(): saving Jarvis Settings
	# fires its on_update control-plane sync, which raises AdminAuthError on a bench
	# that isn't onboarded (e.g. CI's baked test site). set_single_value is how the
	# rest of the suite sets Jarvis Settings fields in tests.
	frappe.db.set_single_value("Jarvis Settings", "run_method_blocklist", value)
	frappe.clear_document_cache("Jarvis Settings")


class TestRunMethod(FrappeTestCase):
	@staticmethod
	def _ensure_api_script(name: str, script: str) -> None:
		if not frappe.db.exists("Server Script", name):
			frappe.get_doc(
				{
					"doctype": "Server Script",
					"name": name,
					"script_type": "API",
					"api_method": name,
					"allow_guest": 0,
					"script": script,
				}
			).insert(ignore_permissions=True)
			frappe.db.commit()

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# CI's baked test site does not set server_script_enabled in
		# common_site_config; enable safe exec for this class so the Server Script
		# dispatch tests can execute (mirrors frappe's own server-script tests).
		cls.enterClassContext(enable_safe_exec())
		cls._ensure_api_script(_API_METHOD, _SCRIPT)
		cls._ensure_api_script(_FLAGS_METHOD, _FLAGS_SCRIPT)
		if not frappe.db.exists("Report", _REPORT):
			frappe.get_doc(
				{
					"doctype": "Report",
					"report_name": _REPORT,
					"ref_doctype": "ToDo",
					"report_type": "Report Builder",
					"is_standard": "No",
				}
			).insert(ignore_permissions=True)
			frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		for dt, name in (
			("Server Script", _API_METHOD),
			("Server Script", _FLAGS_METHOD),
			("Report", _REPORT),
		):
			if frappe.db.exists(dt, name):
				frappe.delete_doc(dt, name, force=True, ignore_permissions=True)
		frappe.db.commit()
		super().tearDownClass()

	def setUp(self):
		_set_blocklist("")

	def tearDown(self):
		_set_blocklist("")

	# --- whitelisted Python method branch (unchanged behaviour) ---

	def test_calls_whitelisted_method(self):
		self.assertEqual(run_method("frappe.ping"), "pong")

	def test_blocks_resolvable_but_non_whitelisted_method(self):
		# frappe.get_all / frappe.delete_doc resolve but are NOT @whitelist'd.
		with self.assertRaises(PermissionDeniedError):
			run_method("frappe.get_all", {"doctype": "ToDo"})
		with self.assertRaises(PermissionDeniedError):
			run_method("frappe.delete_doc", {"doctype": "ToDo", "name": "x"})

	def test_unknown_dotted_method_raises(self):
		with self.assertRaises(InvalidArgumentError):
			run_method("nope.not.a.real.method")

	def test_unknown_bare_name_raises(self):
		# A bare name that is neither a server-script api_method nor an
		# importable attribute is still an unknown method.
		with self.assertRaises(InvalidArgumentError):
			run_method("definitely_not_a_server_script_or_method")

	def test_blank_method_raises(self):
		with self.assertRaises(InvalidArgumentError):
			run_method("")

	def test_non_dict_args_raises(self):
		with self.assertRaises(InvalidArgumentError):
			run_method("frappe.ping", args="not-a-dict")

	def test_unknown_arg_is_rejected(self):
		# A mistyped/extra arg must error, not be silently dropped by frappe.call.
		with self.assertRaises(InvalidArgumentError):
			run_method("frappe.ping", {"bogus_arg": 1})

	def test_get_count_ignores_the_outer_request(self):
		"""Aerele-RnD/jarvis-admin-v2#750: frappe.client.get_count reads its query from
		frappe.form_dict. Run inside the Confirm request, whose form_dict carries
		token / conversation, it raised "unexpected keyword argument 'token'"; it
		must see only its own args, return the permission-filtered count, and leave
		the outer request's form_dict as it was."""
		outer = frappe._dict({"token": "jarvis-test-token", "conversation": "jarvis-test-conv"})
		frappe.local.form_dict = outer
		try:
			expected = len(frappe.get_list("ToDo", pluck="name", limit_page_length=0))
			self.assertEqual(run_method("frappe.client.get_count", {"doctype": "ToDo"}), expected)
			expected_open = len(
				frappe.get_list("ToDo", filters={"status": "Open"}, pluck="name", limit_page_length=0)
			)
			self.assertEqual(
				run_method("frappe.client.get_count", {"doctype": "ToDo", "filters": {"status": "Open"}}),
				expected_open,
			)
			self.assertIs(frappe.local.form_dict, outer, "the outer request's form_dict is put back")
			self.assertEqual(dict(outer), {"token": "jarvis-test-token", "conversation": "jarvis-test-conv"})
		finally:
			frappe.local.form_dict = frappe._dict({})

	def test_no_arg_method_still_runs_inside_a_request(self):
		"""The #750 comparison call: a method with no args is unaffected."""
		frappe.local.form_dict = frappe._dict({"token": "jarvis-test-token"})
		try:
			self.assertEqual(run_method("frappe.auth.get_logged_user"), frappe.session.user)
		finally:
			frappe.local.form_dict = frappe._dict({})

	# --- Server Script API branch (classified via the server-script map) ---

	def test_calls_server_script_api(self):
		self.assertEqual(run_method(_API_METHOD), {"message": "name is nobody"})

	def test_server_script_receives_args(self):
		# args are injected into frappe.form_dict, which the script reads.
		self.assertEqual(run_method(_API_METHOD, {"who": "navin"}), {"message": "name is navin"})

	def test_server_script_returns_flags(self):
		# Covers the flags-return branch: a script that sets frappe.flags rather
		# than frappe.response['message'].
		self.assertEqual(run_method(_FLAGS_METHOD, {"who": "navin"}), {"result": "via flags: navin"})

	def test_form_dict_restored_after_server_script(self):
		frappe.local.form_dict = frappe._dict({"sentinel": "keep"})
		try:
			run_method(_API_METHOD, {"who": "x"})
			self.assertEqual(frappe.local.form_dict.get("sentinel"), "keep")
			self.assertNotIn("who", frappe.local.form_dict)
		finally:
			frappe.local.form_dict = frappe._dict({})

	# --- doc-bound whitelisted controller method (doctype + name) ---

	def test_calls_doc_method_with_args_and_name(self):
		# Report.toggle_disable(disable) is a @frappe.whitelist() controller
		# method; dispatch it against a specific document, passing args.
		self.assertEqual(frappe.db.get_value("Report", _REPORT, "disabled"), 0)
		run_method("toggle_disable", args={"disable": 1}, doctype="Report", name=_REPORT)
		self.assertEqual(frappe.db.get_value("Report", _REPORT, "disabled"), 1)

	def test_doc_method_unknown_method_raises(self):
		with self.assertRaises(InvalidArgumentError):
			run_method("no_such_controller_method", doctype="Report", name=_REPORT)

	def test_doc_method_not_whitelisted_raises(self):
		# `validate` exists on the controller but is NOT @frappe.whitelist()'d.
		with self.assertRaises(PermissionDeniedError):
			run_method("validate", doctype="Report", name=_REPORT)

	def test_blocklist_blocks_doc_method_by_composed_name(self):
		_set_blocklist("Report.toggle_disable")
		with self.assertRaises(PermissionDeniedError):
			run_method("toggle_disable", args={"disable": 1}, doctype="Report", name=_REPORT)

	def test_blocklist_blocks_doc_method_by_wildcard(self):
		# The blocklist target for a doc method is `<doctype>.<method>`, so
		# `*.toggle_disable` blocks it on every doctype.
		_set_blocklist("*.toggle_disable")
		with self.assertRaises(PermissionDeniedError):
			run_method("toggle_disable", args={"disable": 1}, doctype="Report", name=_REPORT)

	# --- blocklist (Jarvis Settings.run_method_blocklist), fnmatch, fail-open ---

	def test_blocklist_blocks_python_method(self):
		_set_blocklist("frappe.*")
		with self.assertRaises(PermissionDeniedError):
			run_method("frappe.ping")

	def test_blocklist_blocks_server_script(self):
		_set_blocklist(_API_METHOD)
		with self.assertRaises(PermissionDeniedError):
			run_method(_API_METHOD)

	def test_blocklist_fnmatch_wildcard_matches(self):
		_set_blocklist("*ping")
		with self.assertRaises(PermissionDeniedError):
			run_method("frappe.ping")

	def test_blocklist_unmatched_pattern_allows(self):
		_set_blocklist("erpnext.*\n*.delete_doc")
		self.assertEqual(run_method("frappe.ping"), "pong")

	def test_empty_blocklist_blocks_nothing(self):
		# Fail-open: an empty blocklist blocks nothing.
		_set_blocklist("")
		self.assertEqual(run_method("frappe.ping"), "pong")


class TestRunMethodEmailBlock(FrappeTestCase):
	"""SEC-4 (M-041): a user agent never sends e-mail through run_method."""

	def _as_agent(self, level="Custom"):
		from unittest.mock import patch

		return patch("jarvis.tools.run_method._level_methods.level_of_context", return_value=(True, level))

	def test_an_agent_cannot_send_mail_by_dotted_path(self):
		for path in (
			"frappe.core.doctype.communication.email.make",
			"frappe.email.doctype.email_queue.email_queue.send_now",
			"frappe.email.queue.flush",
		):
			with self.subTest(path=path), self._as_agent(), self.assertRaises(PermissionDeniedError) as ctx:
				run_method(path, {"recipients": "a@example.com"})
			self.assertEqual(str(ctx.exception), "This agent cannot send e-mail.")

	def test_an_agent_cannot_send_mail_by_document_method(self):
		with self._as_agent(), self.assertRaises(PermissionDeniedError) as ctx:
			run_method("send_emails", doctype="Newsletter", name="x")
		self.assertEqual(str(ctx.exception), "This agent cannot send e-mail.")

	def test_the_main_assistant_is_not_blocked_by_the_agent_rule(self):
		from jarvis.tools import run_method as module

		self.assertTrue(module._sends_email("frappe.core.doctype.communication.email.make", None))
		with self.assertRaises(Exception) as ctx:
			run_method("jarvis.no_such.method")
		self.assertNotEqual(str(ctx.exception), module.EMAIL_REFUSED)

	# Finding 1: a name check that an alias, an override or another spelling slips past.

	def test_an_alias_of_a_mail_function_is_refused_by_its_own_path(self):
		from jarvis.tools import run_method as module

		alias = "jarvis.tests._mail_alias.harmless_helper"
		with self._as_agent(), self.assertRaises(PermissionDeniedError) as ctx:
			run_method(alias, {"recipients": "a@example.com"})
		self.assertEqual(str(ctx.exception), module.EMAIL_REFUSED)
		# Judged again on the function that really runs, past the first check.
		with self.assertRaises(PermissionDeniedError) as ctx:
			module._run_whitelisted(alias, {}, agent=True)
		self.assertEqual(str(ctx.exception), module.EMAIL_REFUSED)

	def test_a_site_override_that_sends_mail_is_refused(self):
		from unittest.mock import patch

		from jarvis.tools import run_method as module

		overrides = {"jarvis.custom.approve_order": "frappe.core.doctype.communication.email.make"}
		with (
			patch.object(module, "resolve_method", side_effect=lambda m: overrides.get(m, m)),
			self._as_agent(),
			self.assertRaises(PermissionDeniedError) as ctx,
		):
			run_method("jarvis.custom.approve_order", {"recipients": "a@example.com"})
		self.assertEqual(str(ctx.exception), module.EMAIL_REFUSED)

	def test_a_mail_doctype_in_another_case_is_refused(self):
		from jarvis.tools import run_method as module

		for doctype, method in (
			("newsletter", "send_emails"),
			("COMMUNICATION", "anything"),
			("email queue", "x"),
		):
			with (
				self.subTest(doctype=doctype),
				self._as_agent(),
				self.assertRaises(PermissionDeniedError) as ctx,
			):
				run_method(method, doctype=doctype, name="x")
			self.assertEqual(str(ctx.exception), module.EMAIL_REFUSED)

	def test_a_controller_method_is_judged_by_its_real_name(self):
		from unittest.mock import patch

		from jarvis.tools import run_method as module

		class Doc:
			doctype = "ToDo"

			def send_email(self):
				raise AssertionError("must not run")

			notify = send_email  # an alias attribute: the call says "notify"

		with patch("frappe.get_doc", return_value=Doc()), self.assertRaises(PermissionDeniedError) as ctx:
			module._run_doc_method("notify", "ToDo", "x", {}, agent=True)
		self.assertEqual(str(ctx.exception), module.EMAIL_REFUSED)

	# Finding 2: generic writes of the mail record types.

	def test_a_generic_write_of_a_mail_doctype_is_refused(self):
		import json

		from jarvis.tools import _agent_mail
		from jarvis.tools import run_method as module

		for doctype in sorted(_agent_mail.MAIL_DOCTYPES):
			with (
				self.subTest(doctype=doctype),
				self._as_agent(),
				self.assertRaises(PermissionDeniedError) as ctx,
			):
				run_method("frappe.client.insert", {"doc": {"doctype": doctype, "subject": "x"}})
			self.assertEqual(str(ctx.exception), module.EMAIL_REFUSED)
		for method, args in (
			(
				"frappe.desk.form.save.savedocs",
				{"doc": json.dumps({"doctype": "Email Queue"}), "action": "Save"},
			),
			("frappe.client.insert_many", {"docs": [{"doctype": "ToDo"}, {"doctype": "communication"}]}),
			(
				"frappe.client.set_value",
				{"doctype": "Notification", "name": "x", "fieldname": "enabled", "value": 1},
			),
			("frappe.client.bulk_update", {"docs": json.dumps([{"doctype": "Newsletter", "docname": "x"}])}),
		):
			with (
				self.subTest(method=method),
				self._as_agent(),
				self.assertRaises(PermissionDeniedError) as ctx,
			):
				run_method(method, args)
			self.assertEqual(str(ctx.exception), module.EMAIL_REFUSED)

	def test_a_confirmed_card_of_an_agent_chat_is_refused_too(self):
		# A card runs from the browser: no session key, so level_of_context says "not an
		# agent"; dispatch_confirmed marks the request (_own_records.CONFIRM_FLAG) instead.
		from unittest.mock import patch

		from jarvis.tools import _own_records
		from jarvis.tools import run_method as module

		before = frappe.flags.get(_own_records.CONFIRM_FLAG)
		frappe.flags[_own_records.CONFIRM_FLAG] = True
		try:
			with (
				patch("jarvis.tools.run_method._level_methods.level_of_context", return_value=(False, None)),
				self.assertRaises(PermissionDeniedError) as ctx,
			):
				run_method("frappe.core.doctype.communication.email.make", {"recipients": "a@example.com"})
		finally:
			frappe.flags[_own_records.CONFIRM_FLAG] = before
		self.assertEqual(str(ctx.exception), module.EMAIL_REFUSED)

	# C: Server Script API methods.

	def test_an_agent_cannot_run_a_server_script_api(self):
		from unittest.mock import patch

		from jarvis.tools import run_method as module

		scripts = {"_api": {"jarvis_test_mail_script": "jarvis_test_mail_script"}}
		with (
			patch.object(module, "get_server_script_map", return_value=scripts),
			patch.object(module, "_run_server_script", return_value={"ran": True}) as ran,
		):
			with self._as_agent(), self.assertRaises(PermissionDeniedError) as ctx:
				run_method("jarvis_test_mail_script")
			self.assertEqual(str(ctx.exception), module.SCRIPT_REFUSED)
			ran.assert_not_called()
			# The main assistant still runs it (its own confirm card is the guard).
			with (
				patch("jarvis.tools.run_method._level_methods.level_of_context", return_value=(False, None)),
				patch("jarvis.tools._own_records.in_agent", return_value=False),
			):
				self.assertEqual(run_method("jarvis_test_mail_script"), {"ran": True})

	def test_the_main_assistant_is_not_judged_by_the_mail_rule(self):
		from unittest.mock import patch

		from jarvis.tools import run_method as module

		with (
			patch("jarvis.tools.run_method._level_methods.level_of_context", return_value=(False, None)),
			patch("jarvis.tools._own_records.in_agent", return_value=False),
			patch.object(module, "_run_whitelisted", return_value={"sent": True}) as ran,
		):
			self.assertEqual(
				run_method("frappe.core.doctype.communication.email.make", {"recipients": "a@example.com"}),
				{"sent": True},
			)
		self.assertFalse(ran.call_args.kwargs["agent"])
