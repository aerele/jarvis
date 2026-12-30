"""Shared fixtures for the WhatsApp assistant suites. The model and admin are faked."""

from __future__ import annotations

import json
from unittest import addModuleCleanup
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from jarvis import api
from jarvis.tests._erpnext_masters import (
	COMPANY,
	ensure_customer,
	ensure_fiscal_years,
	ensure_item,
	ensure_ledger_company,
	ensure_selling_price_list,
)
from jarvis.tests._pending_action_helpers import (
	CONV,
	MSG,
	OTHER,
	OWNER,
	PA,
	PendingActionTestMixin,
	as_user,
	ensure_user,
)
from jarvis.tests.whatsapp._real_site import skip_on_a_real_site
from jarvis.whatsapp.assistant import chat

SETTINGS_DT = "Jarvis WhatsApp Settings"
USER_DT = "Jarvis WhatsApp User"
INBOUND_DT = "Jarvis WhatsApp Inbound"
MESSAGE_DT = "Jarvis WhatsApp Message"
NUMBER = "919999900011"
CUSTOMER = "WA Assistant Customer"
ITEM = "WA Assistant Item"
SALES_ROLES = ("Jarvis User", "Sales User", "Accounts User", "Accounts Manager")
CLIENT = "jarvis.whatsapp.client._call"


def make_masters() -> None:
	"""CI's site never ran the setup wizard, so nothing a draft needs may be taken for granted."""
	ensure_ledger_company()
	ensure_fiscal_years(frappe.utils.today())
	ensure_item(ITEM, is_stock_item=0)
	customer = ensure_customer(CUSTOMER)
	frappe.db.set_value("Customer", customer, "default_price_list", ensure_selling_price_list())
	frappe.db.commit()


def drop_company() -> None:
	"""These suites commit, and a company left behind would change what other suites see."""
	frappe.db.rollback()
	if not frappe.db.exists("Company", COMPANY):
		return
	frappe.set_user("Administrator")
	frappe.db.delete("Fiscal Year Company", {"company": COMPANY})
	frappe.db.delete("Fiscal Year", {"name": ("like", "\\_J2A FY%")})
	frappe.delete_doc("Company", COMPANY, force=True, ignore_permissions=True, delete_permanently=True)
	frappe.db.commit()
	frappe.clear_cache()


def draft_args(doctype="Sales Invoice", **values) -> dict:
	party = (
		{"quotation_to": "Customer", "party_name": CUSTOMER}
		if doctype == "Quotation"
		else {"customer": CUSTOMER}
	)
	dates = (
		{"delivery_date": frappe.utils.add_days(frappe.utils.today(), 7)} if doctype == "Sales Order" else {}
	)
	return {
		"doctype": doctype,
		"values": {
			"company": COMPANY,
			**party,
			**dates,
			"items": [{"item_code": ITEM, "qty": 10, "rate": 1200}],
			**values,
		},
	}


class AssistantCase(PendingActionTestMixin, IntegrationTestCase):
	"""One verified sender: OWNER at NUMBER. OTHER may use Jarvis but not create invoices."""

	@classmethod
	def setUpClass(cls):
		skip_on_a_real_site()
		super().setUpClass()
		addModuleCleanup(drop_company)  # one company for the whole file: making it takes seconds
		make_masters()

	def setUp(self):
		super().setUp()
		self.addCleanup(self._assistant_cleanup)
		ensure_user(OWNER, SALES_ROLES)
		frappe.db.commit()
		self._assistant_cleanup()
		frappe.db.set_single_value(
			SETTINGS_DT,
			{"assistant_enabled": 1, "assistant_name": "Priya", "assistant_aliases": "PA\nபிரியா"},
		)
		self.sender()
		frappe.db.commit()
		later = patch("jarvis.whatsapp.assistant.answer._later")
		self.later = later.start()  # the answers a worker would send
		self.addCleanup(later.stop)
		notice = patch("jarvis.whatsapp.assistant.notices._later")
		self.notice = notice.start()  # and its notices
		self.addCleanup(notice.stop)

	def _assistant_cleanup(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		frappe.db.delete(INBOUND_DT)
		frappe.db.delete(USER_DT, {"name": NUMBER})
		frappe.db.delete(MESSAGE_DT, {"to_number": NUMBER})
		frappe.db.delete("Notification Log", {"for_user": ("in", (OWNER, OTHER))})
		for doctype in ("Sales Invoice", "Sales Order", "Quotation"):
			frappe.db.delete(doctype, {"owner": ("in", (OWNER, OTHER))})
		frappe.db.set_single_value(SETTINGS_DT, "assistant_enabled", 0)
		frappe.cache().delete_value(f"jarvis:whatsapp:assistant_limit:{OWNER}")
		frappe.db.commit()

	def sender(self, user=OWNER, **over) -> None:
		frappe.db.delete(USER_DT, {"name": NUMBER})
		frappe.get_doc(
			{"doctype": USER_DT, "number": NUMBER, "user": user, "enabled": 1, "verified": 1, **over}
		).insert(ignore_permissions=True)
		frappe.db.commit()

	def store(self, text="Priya, invoice ABC", *, minutes_ago=0.0, user=OWNER, **over) -> str:
		"""One stored message, as the pull leaves it."""
		doc = frappe.get_doc(
			{
				"doctype": INBOUND_DT,
				"wamid": f"wamid.{frappe.generate_hash(length=12)}",
				"from_number": NUMBER,
				"whatsapp_user": NUMBER,
				"user": user,
				"received_at": add_to_date(now_datetime(), seconds=-int(minutes_ago * 60)),
				"message_type": "text",
				"text": text,
				"forwarded": 0,
				"state": "New",
				**over,
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
		return doc.name

	def assistant_chat(self, owner=OWNER) -> str:
		"""A chat as intake leaves it: marked, with its request and the message behind it."""
		conversation = chat.create(owner, "WhatsApp: invoice ABC")
		message = self.say(conversation, "Priya, invoice ABC", origin="whatsapp")
		self.store(user=owner, state="Handled", conversation=conversation, request_message=message)
		return conversation

	def say(self, conversation, text, origin="human", role="user", **over) -> str:
		seq = frappe.db.count(MSG, {"conversation": conversation}) + 1
		doc = frappe.get_doc(
			{
				"doctype": MSG,
				"conversation": conversation,
				"seq": seq,
				"role": role,
				"content": text,
				"origin": origin if role == "user" else "",
				"streaming": 0,
				**over,
			}
		)
		doc.flags.jarvis_server_write = True
		doc.insert(ignore_permissions=True)
		frappe.db.commit()
		return doc.name

	def turn(self, conversation, seed, reply=None, state="finalizing") -> str:
		"""The row of one turn. Returns its run id."""
		doc = frappe.get_doc(
			{
				"doctype": "Jarvis Chat Turn",
				"run_id": frappe.generate_hash(length=12),
				"conversation": conversation,
				"seed_message": seed,
				"assistant_message": reply,
				"relay_target_id": "test",
				"state": state,
			}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.db.delete, "Jarvis Chat Turn", {"name": doc.name})
		frappe.db.commit()
		return doc.run_id

	def tool(self, conversation, tool, args, user=OWNER) -> dict:
		"""The model's call, through the real gate."""
		with as_user(user):
			return api._run_tool(tool, args, conversation=conversation)

	def propose(self, conversation, args=None, user=OWNER) -> str:
		out = self.tool(conversation, "create_doc", args or draft_args(), user)
		self.assertTrue(out.get("ok"), out)
		return self.cards(conversation, "Pending")[0]

	def sent_texts(self) -> list[str]:
		"""Run the queued sends. What reached admin, in order."""
		from jarvis.whatsapp.assistant import answer

		with admin() as call:
			for queued in self.later.call_args_list:
				answer.deliver(*queued.args)
		self.later.reset_mock()
		return [c.kwargs["text"] for c in call.call_args_list if c.args[0] == "send_text"]

	def cards(self, conversation, *status) -> list[str]:
		filters = {"conversation": conversation}
		if status:
			filters["status"] = ("in", status)
		return frappe.get_all(PA, filters=filters, pluck="name", order_by="creation desc")

	def shown(self, name) -> dict:
		return json.loads(frappe.db.get_value(PA, name, "card"))["whatsapp"]

	def drafts(self, doctype="Sales Invoice") -> int:
		return frappe.db.count(doctype, {"owner": ("in", (OWNER, OTHER))})

	def bell(self, user=OWNER) -> list[str]:
		return frappe.get_all("Notification Log", filters={"for_user": user}, pluck="subject")


def admin(answer=None, error=None):
	"""Fake admin. Every call lands in the mock; nothing leaves the site."""
	return patch(CLIENT, side_effect=error, return_value=answer or {"wamid": "wamid.OUT1", "status": "sent"})
