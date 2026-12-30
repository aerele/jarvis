"""send_whatsapp: pre-park validation, the confirmation card, armed runs and delivery.

Real records throughout: an invoice row, the customer's Contacts with their opt-in, and
the template's saved mapping. Only admin (the WhatsApp send) and the PDF render are faked.
"""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from jarvis import api
from jarvis.chat import confirm_card, pending_confirm
from jarvis.exceptions import (
	AdminAuthError,
	AdminContractError,
	AdminRateLimitedError,
	AdminUnreachableError,
	InvalidArgumentError,
)
from jarvis.tests._conv_helpers import CONV, _make_conv
from jarvis.tools import send_whatsapp as tool
from jarvis.whatsapp import documents, facts, install

SETTINGS_DT = "Jarvis WhatsApp Settings"
TEMPLATE_DT = "Jarvis WhatsApp Template"
MESSAGE_DT = "Jarvis WhatsApp Message"
MSG_CHAT = "Jarvis Chat Message"
INVOICE = "ACC-SINV-WA-TOOL-1"
FILLS = ["customer", "invoice", "amount", "due"]
_NO_ACCESS_USER = "wa-tool-no-access@example.com"
# Sending a document on WhatsApp needs the email permission on it, as emailing it does.
# System Manager alone does not have it on Sales Invoice; Accounts User does.
TEST_USER = "wa-tool-sender@example.com"


def _ensure_user(email: str, roles: tuple[str, ...]) -> None:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": "WA Tool", "send_welcome_email": 0}
		).insert(ignore_permissions=True)
	if roles:
		frappe.get_doc("User", email).add_roles(*roles)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- parking commits, and must see the user


def _make_template(
	*, name="invoice_pdf_utility", language="en", status="APPROVED", components=None, fills=FILLS
):
	key = f"{name}:{language}"
	frappe.db.delete(TEMPLATE_DT, {"name": key})
	components = (
		[
			{"type": "HEADER", "format": "DOCUMENT"},
			{"type": "BODY", "text": "Hi {{1}}, invoice {{2}} for {{3}} due {{4}}."},
		]
		if components is None
		else components
	)
	frappe.get_doc(
		{
			"doctype": TEMPLATE_DT,
			"template_key": key,
			"template_name": name,
			"language": language,
			"status": status,
			"use_for": "Invoice",
			"components": json.dumps(components),
			"fills": json.dumps(fills),
		}
	).insert(ignore_permissions=True)
	return key


def _invoice(customer: str, *, contact: str = "", is_return: int = 0, name: str = INVOICE) -> str:
	"""A bare submitted Sales Invoice row: the tool reads only these columns, so the ledger
	an ERPNext submit would need is not made."""
	frappe.db.delete("Sales Invoice", {"name": name})
	frappe.get_doc(
		{
			"doctype": "Sales Invoice",
			"name": name,
			"docstatus": 1,
			"is_return": is_return,
			"customer": customer,
			"customer_name": "Acme Ltd",
			"contact_person": contact or None,
			"outstanding_amount": 1200,
			"grand_total": 1200,
			"currency": "INR",
			"due_date": "2026-12-31",
			"posting_date": "2026-12-01",
		}
	).db_insert()
	return name


class _Fixture(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		_ensure_user(TEST_USER, ("System Manager", "Accounts User"))
		_ensure_user(_NO_ACCESS_USER, ())
		install.ensure_opt_in_field()

	def setUp(self):
		self.addCleanup(self._cleanup)
		frappe.db.set_single_value(SETTINGS_DT, {"connected": 1, "default_country_code": "91"})
		_make_template()
		self.customer = (
			frappe.get_doc(
				{"doctype": "Customer", "customer_name": f"WA Tool {frappe.generate_hash(length=6)}"}
			)
			.insert(ignore_permissions=True)
			.name
		)
		self.contact = self._contact("Accounts", "+91 99999 00001", opt_in=True)
		_invoice(self.customer, contact=self.contact)
		self._orig_user = frappe.session.user
		frappe.set_user(TEST_USER)
		pub = patch("jarvis.chat.events.publish_to_user")
		pub.start()
		self.addCleanup(pub.stop)

	def _contact(self, first_name: str, mobile: str, *, opt_in: bool) -> str:
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": first_name,
				"phone_nos": [{"phone": mobile, "is_primary_mobile_no": 1}],
				"links": [{"link_doctype": "Customer", "link_name": self.customer}],
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Contact", contact.name, install.FIELD, 1 if opt_in else 0)
		return contact.name

	def _cleanup(self):
		frappe.set_user(self._orig_user)
		for conv in frappe.get_all(CONV, filters={"owner": TEST_USER}, pluck="name"):
			pending_confirm.clear_for_conversation(TEST_USER, conv)
			frappe.db.delete(MSG_CHAT, {"conversation": conv})
			frappe.delete_doc(CONV, conv, force=True, ignore_permissions=True)
		frappe.db.delete("Sales Invoice", {"name": ("like", "ACC-SINV-WA-TOOL-%")})
		for name in frappe.get_all(
			"Dynamic Link", filters={"link_name": self.customer, "parenttype": "Contact"}, pluck="parent"
		):
			frappe.delete_doc("Contact", name, force=True, ignore_permissions=True)
		frappe.delete_doc("Customer", self.customer, force=True, ignore_permissions=True)
		frappe.db.delete(MESSAGE_DT)
		frappe.db.delete(TEMPLATE_DT)
		frappe.db.set_single_value(SETTINGS_DT, {"connected": 0, "default_country_code": ""})
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- parking and sending commit their rows

	def _values(self, name: str = INVOICE) -> list[str]:
		return facts.values(documents.load("Sales Invoice", name), FILLS)

	def _park(self, args: dict):
		"""Park a call from chat; return (result, the args the card froze, the preview)."""
		conv = _make_conv(TEST_USER)
		captured = {}
		mint = pending_confirm.mint

		def spy(*a, **kw):
			token = mint(*a, **kw)
			captured["args"] = a[2] if len(a) > 2 else kw.get("args")
			captured["preview"] = a[3] if len(a) > 3 else kw.get("preview")
			return token

		with (
			patch.object(pending_confirm, "mint", side_effect=spy),
			patch("jarvis.whatsapp.send.client.send_template") as send_call,
		):
			res = api._run_tool("send_whatsapp", args, conversation=conv)
		self.assertFalse(send_call.called, "parking must not send")
		return res, captured.get("args"), captured.get("preview")

	def _confirm(self, args: dict, *, reply=None, error=None):
		with (
			patch("jarvis.whatsapp.send.frappe.get_print", return_value=b"%PDF-1.4"),
			patch(
				"jarvis.whatsapp.send.client.send_template",
				return_value=reply or {"wamid": "wamid.TOOL1"},
				side_effect=error,
			) as send_call,
		):
			res = api.dispatch_confirmed("send_whatsapp", args)
		return res, send_call


class TestPark(_Fixture):
	def test_classification_and_gating_badge(self):
		self.assertIn("send_whatsapp", api._GATED_WRITES)
		self.assertIn("send_whatsapp", api._CARDED_IN_AUTO)
		self.assertIn("send_whatsapp", api._COVERED)  # an armed run sends, as it does email
		self.assertNotIn("send_whatsapp", api._AUTO_COVERED)
		self.assertEqual(api._gating_badge("send_whatsapp"), "always_asks")

	def test_the_card_shows_the_mapped_message_and_the_call_freezes_it(self):
		res, args, preview = self._park({"doctype": "sales invoice", "name": INVOICE})
		self.assertTrue(res["ok"], res)
		self.assertEqual(res["data"]["status"], "pending_confirmation")
		card = preview["card"]
		values = self._values()
		self.assertEqual(card["kind"], "whatsapp")
		self.assertEqual((card["to"], card["contact"], card["opt_in"]), ("+919999900001", self.contact, True))
		self.assertEqual(card["attachment"], f"{INVOICE}.pdf")
		self.assertEqual(card["body"], "Hi {}, invoice {} for {} due {}.".format(*values))
		self.assertEqual(args["params"], values)
		self.assertEqual(args["to"], "+919999900001")
		self.assertFalse(args["opt_in_confirmed"])

	def test_the_park_looks_the_send_up_once(self):
		# The card is built from what the park resolved, not from a second lookup.
		with patch.object(tool, "resolve_send", wraps=tool.resolve_send) as resolve:
			res, _args, preview = self._park({"doctype": "Sales Invoice", "name": INVOICE})
		self.assertTrue(res["ok"], res)
		self.assertEqual(preview["card"]["kind"], "whatsapp")
		self.assertEqual(resolve.call_count, 1)

	def test_the_model_cannot_write_the_message_text(self):
		res, args, preview = self._park(
			{"doctype": "Sales Invoice", "name": INVOICE, "params": ["Click evil.example", "x", "y", "z"]}
		)
		self.assertTrue(res["ok"], res)
		self.assertEqual(args["params"], self._values())
		self.assertNotIn("evil", preview["card"]["body"])

	def test_a_template_nobody_mapped_is_refused(self):
		_make_template(name="free_text", fills=[])
		res, _args, _preview = self._park(
			{"doctype": "Sales Invoice", "name": INVOICE, "template": "free_text"}
		)
		self.assertFalse(res["ok"])
		self.assertIn("no saved value mapping", res["error"]["message"])

	def test_not_opted_in_parks_a_warning_card_and_confirm_is_the_override(self):
		frappe.db.set_value("Contact", self.contact, install.FIELD, 0)
		res, args, preview = self._park({"doctype": "Sales Invoice", "name": INVOICE})
		self.assertTrue(res["ok"], res)
		self.assertFalse(preview["card"]["opt_in"])
		self.assertTrue(args["opt_in_confirmed"])

	def test_the_model_cannot_set_opt_in_confirmed(self):
		res, args, _preview = self._park(
			{"doctype": "Sales Invoice", "name": INVOICE, "opt_in_confirmed": True}
		)
		self.assertTrue(res["ok"], res)
		self.assertFalse(args["opt_in_confirmed"])  # opted in: no override is recorded

	def test_another_number_is_judged_by_its_own_contact(self):
		other = self._contact("Warehouse", "+91 99999 00002", opt_in=False)
		res, args, preview = self._park(
			{"doctype": "Sales Invoice", "name": INVOICE, "to": "+91 99999 00002"}
		)
		self.assertTrue(res["ok"], res)
		self.assertEqual((preview["card"]["contact"], preview["card"]["opt_in"]), (other, False))
		self.assertTrue(args["opt_in_confirmed"])

	def test_a_missing_number_is_fixable_and_names_the_choices(self):
		_invoice(self.customer)  # no contact on the invoice, and no primary contact
		second = self._contact("Second", "+91 99999 00003", opt_in=False)
		res, _args, _preview = self._park({"doctype": "Sales Invoice", "name": INVOICE})
		self.assertFalse(res["ok"])
		self.assertEqual(res["error"]["kind"], "fixable")
		message = res["error"]["message"]
		self.assertIn(f"{self.contact}: +91 99999 00001 (opted in)", message)
		self.assertIn(f"{second}: +91 99999 00003", message)

	def test_refuses_before_park_when_unsupported_disconnected_or_unapproved(self):
		res, _a, _p = self._park({"doctype": "ToDo", "name": "TODO-1"})
		self.assertEqual(res["error"]["code"], "InvalidArgumentError")

		frappe.db.set_single_value(SETTINGS_DT, "connected", 0)
		res, _a, _p = self._park({"doctype": "Sales Invoice", "name": INVOICE})
		self.assertIn("not connected", res["error"]["message"])

		frappe.db.set_single_value(SETTINGS_DT, "connected", 1)
		_make_template(name="pending_tpl", status="PENDING")
		res, _a, _p = self._park({"doctype": "Sales Invoice", "name": INVOICE, "template": "pending_tpl"})
		self.assertIn("not approved", res["error"]["message"])

	def test_ambiguous_template_language_requires_explicit_language(self):
		_make_template(name="multi_lang", language="en")
		_make_template(name="multi_lang", language="de")
		res, _a, _p = self._park({"doctype": "Sales Invoice", "name": INVOICE, "template": "multi_lang"})
		self.assertIn("multiple languages", res["error"]["message"])


class TestCard(_Fixture):
	def test_zero_variable_template_without_pdf(self):
		_make_template(
			name="statement_ready", components=[{"type": "BODY", "text": "Your invoice is ready."}], fills=[]
		)
		card = confirm_card.build_card(
			"send_whatsapp", {"doctype": "Sales Invoice", "name": INVOICE, "template": "statement_ready"}, {}
		)
		self.assertEqual(
			(card["kind"], card["attachment"], card["body"]), ("whatsapp", "", "Your invoice is ready.")
		)

	def test_a_card_that_cannot_resolve_logs_why_and_never_claims_an_opt_in(self):
		args = {"doctype": "Sales Invoice", "name": INVOICE, "opt_in_confirmed": "false", "params": ["a"]}

		def fail(*_a, **_kw):
			# nosemgrep: frappe-missing-translate-function-python -- test text
			frappe.msgprint("left by a failed resolve")
			raise RuntimeError("boom")

		frappe.clear_messages()
		with patch.object(tool, "resolve_send", side_effect=fail):
			card = confirm_card.build_card("send_whatsapp", args, {})
		self.assertFalse(card["opt_in"])
		self.assertFalse(card["opt_in_confirmed"])  # "false" is not a yes
		self.assertEqual(frappe.local.message_log, [])
		self.assertTrue(
			frappe.db.exists("Error Log", {"method": "jarvis whatsapp card: could not resolve the send"})
		)


class TestAccess(_Fixture):
	"""check_access runs for real here: nothing patches it."""

	def test_a_user_without_permission_on_the_invoice_is_refused(self):
		frappe.set_user(_NO_ACCESS_USER)
		with self.assertRaises(frappe.PermissionError):
			tool.resolve_send("Sales Invoice", INVOICE)

	def test_a_credit_note_never_takes_an_invoice_template(self):
		credit_note = _invoice(self.customer, contact=self.contact, is_return=1, name="ACC-SINV-WA-TOOL-RET")
		with self.assertRaisesRegex(InvalidArgumentError, "for a Credit Note"):
			tool.resolve_send("Sales Invoice", credit_note)


class TestSend(_Fixture):
	def test_confirm_delivers_and_records_the_opt_in_override(self):
		frappe.db.set_value("Contact", self.contact, install.FIELD, 0)
		_res, args, _preview = self._park({"doctype": "Sales Invoice", "name": INVOICE})
		res, send_call = self._confirm(args)
		self.assertTrue(res["ok"], res)
		self.assertEqual(res["data"]["wamid"], "wamid.TOOL1")
		body = json.loads(send_call.call_args.kwargs["components"])[0]["parameters"]
		self.assertEqual([p["text"] for p in body], self._values())
		row = frappe.db.get_value(
			MESSAGE_DT, res["data"]["message"], ["status", "opt_in_override", "wamid", "to_number"]
		)
		# The country code is added once, though the number is normalised at park and at send.
		self.assertEqual(row, ("Sent", 1, "wamid.TOOL1", "919999900001"))

	def test_a_confirm_after_the_document_changed_sends_nothing(self):
		_res, args, _preview = self._park({"doctype": "Sales Invoice", "name": INVOICE})
		frappe.db.set_value("Sales Invoice", INVOICE, "outstanding_amount", 999)
		res, send_call = self._confirm(args)
		self.assertFalse(res["ok"])
		self.assertIn("changed after it was shown", res["error"]["message"])
		self.assertFalse(send_call.called)

	def test_an_unknown_outcome_is_not_a_fixable_argument_error(self):
		_res, args, _preview = self._park({"doctype": "Sales Invoice", "name": INVOICE})
		res, _send_call = self._confirm(args, error=AdminUnreachableError("timeout"))
		self.assertFalse(res["ok"])
		self.assertEqual((res["error"]["code"], res["error"]["kind"]), ("OutcomeUnknownError", "not_fixable"))
		self.assertIn("Do not send it again", res["error"]["hint"])

	def test_a_send_without_a_card_refuses_without_opt_in(self):
		frappe.db.set_value("Contact", self.contact, install.FIELD, 0)
		with patch("jarvis.whatsapp.send.client.send_template") as send_call:
			with self.assertRaisesRegex(InvalidArgumentError, "not opted in"):
				tool.send_whatsapp("Sales Invoice", INVOICE)
		self.assertFalse(send_call.called)

	def test_an_armed_run_never_carries_the_opt_in_override(self):
		# A macro step or the model may hold opt_in_confirmed=True: an armed run drops it.
		frappe.db.set_value("Contact", self.contact, install.FIELD, 0)
		conv = _make_conv(TEST_USER)
		with patch("jarvis.whatsapp.send.client.send_template") as send_call:
			res = api._run_covered_write(
				"send_whatsapp",
				{"doctype": "Sales Invoice", "name": INVOICE, "opt_in_confirmed": True},
				conv=conv,
				owner_user=TEST_USER,
				provenance_kind="skip_confirmation",
				provenance_name=None,
			)
		self.assertFalse(res["ok"])
		self.assertIn("not opted in", res["error"]["message"])
		self.assertFalse(send_call.called)

	def test_an_armed_run_sends_to_an_opted_in_contact(self):
		conv = _make_conv(TEST_USER)
		with (
			patch("jarvis.whatsapp.send.frappe.get_print", return_value=b"%PDF-1.4"),
			patch("jarvis.whatsapp.send.client.send_template", return_value={"wamid": "wamid.ARMED"}),
		):
			res = api._run_covered_write(
				"send_whatsapp",
				{"doctype": "Sales Invoice", "name": INVOICE},
				conv=conv,
				owner_user=TEST_USER,
				provenance_kind="skip_confirmation",
				provenance_name=None,
			)
		self.assertTrue(res["ok"], res)
		self.assertEqual(res["data"]["wamid"], "wamid.ARMED")


class TestLegacyConfirm(_Fixture):
	"""The older token confirm (actions_api._dispatch_call): send_whatsapp commits its audit
	row on purpose, so that commit must not turn a plain refusal into "partial"."""

	def _confirm_legacy(self, error):
		from jarvis.chat.actions_api import _dispatch_call

		_res, args, _preview = self._park({"doctype": "Sales Invoice", "name": INVOICE})
		with (
			patch("jarvis.whatsapp.send.frappe.get_print", return_value=b"%PDF-1.4"),
			patch("jarvis.whatsapp.send.client.send_template", side_effect=error),
		):
			return _dispatch_call(
				{"tool": "send_whatsapp", "args": args, "exec_user": TEST_USER},
				"test-wa-token",
				None,
				"confirm dispatch crashed",
			)

	def test_a_refusal_from_whatsapp_failed_and_sent_nothing(self):
		env = self._confirm_legacy(AdminContractError("Add a payment method.", code="PaymentMethodMissing"))
		self.assertFalse(env["ok"])
		self.assertNotEqual(env.get("outcome"), "partial")
		self.assertEqual(frappe.db.get_value(MESSAGE_DT, {}, "status"), "Failed")

	def test_an_unknown_outcome_is_unknown_and_keeps_its_own_hint(self):
		env = self._confirm_legacy(AdminUnreachableError("timeout"))
		self.assertEqual((env["outcome"], env["error"]["code"]), ("unknown", "OutcomeUnknownError"))
		self.assertIn("Do not send it again", env["error"]["hint"])

	def test_may_have_sent_is_false_only_for_a_send_that_never_went_out(self):
		for code in ("OutcomeUnknownError", "InternalError", "RetryLaterError", "SomethingNew"):
			self.assertTrue(tool.may_have_sent(api._error(code, "may be out")), code)
		self.assertTrue(tool.may_have_sent(None))
		for code in ("InvalidArgumentError", "PermissionDeniedError", "WhatsAppUnavailableError"):
			self.assertFalse(tool.may_have_sent(api._error(code, "refused")), code)
		self.assertFalse(tool.may_have_sent(api._error("sensitive_refused", "refused")))

	def test_a_crash_is_unknown_never_not_saved(self):
		from jarvis.chat.actions_api import _dispatch_call, _legacy_chip

		_res, args, _preview = self._park({"doctype": "Sales Invoice", "name": INVOICE})
		with (
			# Past _deliver's own handling: an exception nothing translates.
			patch("jarvis.whatsapp.send.send_document", side_effect=RuntimeError("crashed mid-send")),
			patch("frappe.log_error"),
		):
			env = _dispatch_call(
				{"tool": "send_whatsapp", "args": args, "exec_user": TEST_USER}, "t", None, "crashed"
			)
		self.assertEqual((env["outcome"], env["error"]["code"]), ("unknown", "InternalError"))
		self.assertEqual(_legacy_chip("send_whatsapp", env), "unknown")
		self.assertNotIn("not saved", env["error"]["message"])


class TestBadInput(_Fixture):
	def test_a_value_of_the_wrong_type_is_a_fixable_error_not_a_crash(self):
		for args in (
			{"doctype": "Sales Invoice", "name": INVOICE, "to": 919999900001},
			{"doctype": "Sales Invoice", "name": INVOICE, "template": ["x"]},
		):
			with self.subTest(args=args):
				res, _args, _preview = self._park(args)
				self.assertEqual(res["error"]["code"], "InvalidArgumentError", res)
				self.assertIn("must be text", res["error"]["message"])

	def test_params_that_are_not_a_list_are_refused(self):
		with self.assertRaisesRegex(InvalidArgumentError, "changed after it was shown"):
			tool.send_whatsapp("Sales Invoice", INVOICE, params=5)

	def test_an_armed_run_ignores_values_a_macro_step_recorded(self):
		conv = _make_conv(TEST_USER)
		with (
			patch("jarvis.whatsapp.send.frappe.get_print", return_value=b"%PDF-1.4"),
			patch("jarvis.whatsapp.send.client.send_template", return_value={"wamid": "wamid.MACRO"}),
		):
			res = api._run_covered_write(
				"send_whatsapp",
				{"doctype": "Sales Invoice", "name": INVOICE, "params": ["old", "values", "from", "before"]},
				conv=conv,
				owner_user=TEST_USER,
				provenance_kind="skip_confirmation",
				provenance_name=None,
			)
		self.assertTrue(res["ok"], res)

	def test_whatsapp_settings_and_templates_are_sensitive_to_write(self):
		from jarvis.tools import _write_risk

		self.assertEqual(_write_risk.risk_class("Jarvis WhatsApp Settings"), "settings")
		self.assertEqual(_write_risk.risk_class("Jarvis WhatsApp Template"), "settings")


class TestTemplateName(_Fixture):
	def test_name_and_language_may_be_given_together(self):
		res, args, _preview = self._park(
			{
				"doctype": "Sales Invoice",
				"name": INVOICE,
				"template": "invoice_pdf_utility:en",
				"language": "en",
			}
		)
		self.assertTrue(res["ok"], res)
		self.assertEqual((args["template"], args["language"]), ("invoice_pdf_utility", "en"))

	def test_a_language_that_disagrees_is_refused(self):
		res, _args, _preview = self._park(
			{
				"doctype": "Sales Invoice",
				"name": INVOICE,
				"template": "invoice_pdf_utility:en",
				"language": "de",
			}
		)
		self.assertIn("says language 'en'", res["error"]["message"])

	def test_an_unapproved_name_with_its_language_says_not_approved(self):
		_make_template(name="pending_tpl", status="PENDING")
		res, _args, _preview = self._park(
			{"doctype": "Sales Invoice", "name": INVOICE, "template": "pending_tpl:en"}
		)
		self.assertIn("not approved", res["error"]["message"])


class TestRefusals(_Fixture):
	def test_the_returned_number_keeps_its_plus_so_it_can_be_passed_back(self):
		_res, args, _preview = self._park({"doctype": "Sales Invoice", "name": INVOICE})
		res, _call = self._confirm(args)
		self.assertEqual(res["data"]["to"], "+919999900001")
		_res, again, _preview = self._park(
			{"doctype": "Sales Invoice", "name": INVOICE, "to": res["data"]["to"]}
		)
		self.assertEqual(again["to"], "+919999900001")  # the country code is not added twice

	def test_a_sign_in_or_rate_limit_refusal_is_not_fixable_and_sent_nothing(self):
		for error in (AdminAuthError("token rejected"), AdminRateLimitedError("slow down")):
			with self.subTest(error=type(error).__name__):
				_res, args, _preview = self._park({"doctype": "Sales Invoice", "name": INVOICE})
				res, _call = self._confirm(args, error=error)
				self.assertEqual(
					(res["error"]["code"], res["error"]["kind"]), ("WhatsAppUnavailableError", "not_fixable")
				)
				self.assertIn("Nothing was sent", res["error"]["hint"])

	def test_a_refusal_reads_as_plain_text(self):
		_res, args, _preview = self._park({"doctype": "Sales Invoice", "name": INVOICE})
		error = AdminContractError('Template "invoice" isn\'t approved & ready', code="TemplateRejected")
		res, _call = self._confirm(args, error=error)
		self.assertIn('Template "invoice" isn\'t approved & ready', res["error"]["message"])
		self.assertNotIn("&quot;", res["error"]["message"] + res["error"].get("detail", ""))

	def test_a_failed_error_log_after_the_send_still_reports_it_sent(self):
		_res, args, _preview = self._park({"doctype": "Sales Invoice", "name": INVOICE})
		with (
			patch("jarvis.whatsapp.send.sync.apply_orphan", side_effect=RuntimeError("status")),
			patch("jarvis.whatsapp.send.frappe.log_error", side_effect=RuntimeError("no log")),
		):
			res, _call = self._confirm(args)
		self.assertTrue(res["ok"], res)


class TestUnknownOutcome(_Fixture):
	"""A message that may be out reads "unknown" everywhere, never "failed" or "partly"."""

	def test_the_card_confirm_settles_as_unknown_and_a_refusal_as_failed(self):
		from jarvis.chat import pending_actions as pa

		for error, outcome in (
			(AdminUnreachableError("timeout"), "unknown"),
			(AdminContractError("Add a payment method.", code="PaymentMethodMissing"), "failed"),
		):
			with self.subTest(outcome=outcome):
				_res, args, preview = self._park({"doctype": "Sales Invoice", "name": INVOICE})
				conv = _make_conv(TEST_USER)
				name = pa.park(
					kind="chat",
					owner_user=TEST_USER,
					exec_user=TEST_USER,
					tool="send_whatsapp",
					args=args,
					card=preview["card"],
					preview=preview,
					summary="Send on WhatsApp",
					conversation=conv,
				)
				self.addCleanup(frappe.db.delete, "Jarvis Pending Action", {"name": name})
				with (
					patch("jarvis.whatsapp.send.frappe.get_print", return_value=b"%PDF-1.4"),
					patch("jarvis.whatsapp.send.client.send_template", side_effect=error),
				):
					out = pa.execute(name, conversation=conv)
				self.assertEqual(out["outcome"], outcome, out)

	def test_a_crash_during_the_send_settles_as_unknown(self):
		from jarvis.chat import pending_actions as pa

		_res, args, preview = self._park({"doctype": "Sales Invoice", "name": INVOICE})
		conv = _make_conv(TEST_USER)
		name = pa.park(
			kind="chat",
			owner_user=TEST_USER,
			exec_user=TEST_USER,
			tool="send_whatsapp",
			args=args,
			card=preview["card"],
			preview=preview,
			summary="Send on WhatsApp",
			conversation=conv,
		)
		self.addCleanup(frappe.db.delete, "Jarvis Pending Action", {"name": name})
		with (
			patch("jarvis.whatsapp.send.send_document", side_effect=RuntimeError("crashed mid-send")),
			patch("frappe.log_error"),
		):
			out = pa.execute(name, conversation=conv)
		self.assertEqual(out["outcome"], "unknown", out)

	def test_an_armed_run_does_not_ask_to_re_approve_a_message_that_may_be_out(self):
		unknown = api._error("OutcomeUnknownError", "may be out")
		refused = api._error("InvalidArgumentError", "refused")
		self.assertNotIn("re-approve", api._run_ended_note("approved run", "send_whatsapp", unknown))
		self.assertIn("re-approve", api._run_ended_note("approved run", "send_whatsapp", refused))
		self.assertIn("re-approve", api._run_ended_note("approved run", "send_email", unknown))
		for code in ("InternalError", "RetryLaterError"):
			crashed = api._error(code, "nothing was saved")
			self.assertNotIn("re-approve", api._run_ended_note("approved run", "send_whatsapp", crashed))

	def test_an_armed_receipt_of_a_crash_or_a_lock_error_says_unknown(self):
		from jarvis.tests._conv_helpers import CONV
		from jarvis.tools import _agent_run_ctx

		conv = _make_conv(TEST_USER)
		key = f"wa-armed-{frappe.generate_hash(length=8)}"
		frappe.db.set_value(CONV, conv, "session_key", key)
		for code, outcome in (
			("InternalError", "unknown"),
			("RetryLaterError", "unknown"),
			("InvalidArgumentError", "failed"),
		):
			with self.subTest(code=code):
				_agent_run_ctx.set_armed_by_skill("wa-skill")
				with patch("jarvis.api.persist_tool_receipt") as persist:
					api._persist_and_publish_tool_call(
						session_key=key, tool="send_whatsapp", args={}, result=api._error(code, "x")
					)
				self.assertEqual(persist.call_args.kwargs["action_outcome"], outcome)

	def test_the_older_confirm_says_unknown(self):
		from jarvis.chat.actions_api import _dispatch_call, _legacy_chip

		_res, args, _preview = self._park({"doctype": "Sales Invoice", "name": INVOICE})
		with (
			patch("jarvis.whatsapp.send.frappe.get_print", return_value=b"%PDF-1.4"),
			patch("jarvis.whatsapp.send.client.send_template", side_effect=AdminUnreachableError("timeout")),
		):
			env = _dispatch_call(
				{"tool": "send_whatsapp", "args": args, "exec_user": TEST_USER}, "t", None, "crashed"
			)
		self.assertEqual(env["outcome"], "unknown")
		self.assertEqual(_legacy_chip("send_whatsapp", env), "unknown")
