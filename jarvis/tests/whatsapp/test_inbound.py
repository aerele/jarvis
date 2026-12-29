"""Which incoming WhatsApp messages this site keeps, and who may read them."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import get_datetime

from jarvis.tests.whatsapp._real_site import skip_on_a_real_site
from jarvis.whatsapp import client, inbound

SETTINGS_DT = "Jarvis WhatsApp Settings"
USER_DT = "Jarvis WhatsApp User"
INBOUND_DT = "Jarvis WhatsApp Inbound"
RAVI = "wa-ravi@example.com"
MEENA = "wa-meena@example.com"
BOSS = "wa-boss@example.com"
RAVI_NUMBER = "919999900001"
MEENA_NUMBER = "919999900002"


def make_user(email: str, *roles: str) -> str:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": email[3:7], "send_welcome_email": 0}
		).insert(ignore_permissions=True)
	user = frappe.get_doc("User", email)
	user.set("roles", [])
	user.add_roles(*roles)
	return email


def make_sender(number: str, user: str, **over) -> None:
	frappe.db.delete(USER_DT, {"name": number})
	frappe.get_doc(
		{"doctype": USER_DT, "number": number, "user": user, "enabled": 1, "verified": 1, **over}
	).insert(ignore_permissions=True)


def message(wamid="wamid.IN1", number=RAVI_NUMBER, text="Priya, invoice ABC", **over) -> dict:
	return {
		"seq": 1,
		"kind": "message",
		"wamid": wamid,
		"from": number,
		"timestamp": 1700000000,
		"type": "text",
		"text": text,
		"forwarded": False,
		"reply_to": "",
		**over,
	}


class InboundCase(IntegrationTestCase):
	def setUp(self):
		skip_on_a_real_site()
		self.addCleanup(self._cleanup)
		make_user(RAVI, "Jarvis User")
		make_user(MEENA, "Jarvis User")
		make_user(BOSS, "Jarvis Admin")
		frappe.db.delete(INBOUND_DT)
		frappe.db.delete(USER_DT)
		frappe.db.set_single_value(SETTINGS_DT, "assistant_enabled", 1)

	def _cleanup(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()


class TestRecord(InboundCase):
	def test_a_verified_senders_message_is_stored_once(self):
		make_sender(RAVI_NUMBER, RAVI)
		item = message(forwarded=True, reply_to="wamid.OLD")
		name = inbound.record(item)
		self.assertEqual(inbound.record(item), name)
		row = frappe.get_doc(INBOUND_DT, name)
		self.assertEqual(
			(row.from_number, row.whatsapp_user, row.user, row.text, row.state, row.forwarded, row.reply_to),
			(RAVI_NUMBER, RAVI_NUMBER, RAVI, "Priya, invoice ABC", "New", 1, "wamid.OLD"),
		)
		self.assertEqual(row.message_type, "text")
		self.assertLess(get_datetime(row.received_at), get_datetime("2023-11-16"))

	def test_messages_that_must_not_be_stored(self):
		cases = {
			"unknown number": {},
			"turned off": {"enabled": 0},
			"not verified": {"verified": 0},
			"assistant off": {},
			"linked user disabled": {},
		}
		for case, over in cases.items():
			with self.subTest(case):
				frappe.db.set_single_value(SETTINGS_DT, "assistant_enabled", case != "assistant off")
				if case != "unknown number":
					make_sender(RAVI_NUMBER, RAVI, **over)
				frappe.db.set_value("User", RAVI, "enabled", case != "linked user disabled")
				self.assertIsNone(inbound.record(message()))
				self.assertEqual(frappe.db.count(INBOUND_DT), 0)

	def test_a_malformed_message_raises_before_anything_is_written(self):
		for bad in ({"wamid": ""}, {"wamid": None}, {"from": "+91 99"}, {"from": None}):
			with self.subTest(bad), self.assertRaises(ValueError):
				inbound.record(message(**bad))
		with self.assertRaises(KeyError):
			inbound.record({"kind": "message"})


class TestPrivacy(InboundCase):
	def setUp(self):
		super().setUp()
		make_sender(RAVI_NUMBER, RAVI)
		make_sender(MEENA_NUMBER, MEENA)
		self.ravis = inbound.record(message())
		self.meenas = inbound.record(message("wamid.IN2", MEENA_NUMBER))

	def _visible_to(self, user):
		frappe.set_user(user)
		return set(frappe.get_list(INBOUND_DT, pluck="name"))

	def test_a_user_reads_only_their_own_messages(self):
		self.assertEqual(self._visible_to(RAVI), {self.ravis})
		self.assertTrue(frappe.get_doc(INBOUND_DT, self.ravis).has_permission("read"))
		self.assertFalse(frappe.get_doc(INBOUND_DT, self.meenas).has_permission("read"))

	def test_a_jarvis_admin_reads_no_one_elses_and_a_system_manager_reads_all(self):
		self.assertEqual(self._visible_to(BOSS), set())
		self.assertFalse(frappe.get_doc(INBOUND_DT, self.ravis).has_permission("read"))
		frappe.set_user("Administrator")
		make_user(BOSS, "System Manager")
		self.assertEqual(self._visible_to(BOSS), {self.ravis, self.meenas})

	def test_nobody_writes_or_deletes_from_desk(self):
		make_user(BOSS, "System Manager")
		for user in (RAVI, BOSS, "Administrator"):
			with self.subTest(user):
				frappe.set_user(user)
				doc = frappe.get_doc(INBOUND_DT, self.ravis)
				doc.text = "changed"
				self.assertRaises(frappe.PermissionError, doc.save)
				self.assertRaises(frappe.PermissionError, frappe.delete_doc, INBOUND_DT, self.ravis)

	def test_the_code_hash_never_leaves_the_server(self):
		make_user(BOSS, "System Manager")
		frappe.db.set_value(USER_DT, RAVI_NUMBER, "code_hash", "secret")
		frappe.set_user(BOSS)
		doc = frappe.get_doc(USER_DT, RAVI_NUMBER)
		doc.apply_fieldlevel_read_permissions()
		self.assertFalse(doc.get("code_hash"))
		with self.assertRaises(frappe.PermissionError):
			frappe.get_list(USER_DT, filters={"code_hash": ("like", "s%")})


class TestClient(IntegrationTestCase):
	def test_calls_reach_the_right_admin_methods(self):
		with patch("jarvis.whatsapp.client.admin_client._post", return_value={}) as post:
			client.set_allowed_senders([RAVI_NUMBER])
			client.send_text(idempotency_key="k", to=RAVI_NUMBER, text="Done")
			client.set_allowed_senders([])
		(first, second, cleared) = (call.kwargs for call in post.call_args_list)
		self.assertTrue(first["path"].endswith("api.whatsapp.set_allowed_senders"))
		self.assertEqual(first["body"], {"numbers": [RAVI_NUMBER]})
		self.assertEqual(first["timeout_s"], 15)  # a manager waits for this one
		self.assertTrue(second["path"].endswith("api.whatsapp.send_text"))
		self.assertEqual(second["timeout_s"], 45)  # admin waits up to 30 s for Meta
		self.assertEqual(second["body"], {"idempotency_key": "k", "to": RAVI_NUMBER, "text": "Done"})
		self.assertEqual(cleared["body"], {"numbers": []})  # admin refuses "" but takes []
