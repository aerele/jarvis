"""Web Push for the phone app (jarvis.mobile.push): subscriptions belong to the signed-in
user, a send reaches only the browsers that want that kind of event, and a subscription
its push service reports as gone is deleted."""

from __future__ import annotations

import json
import sys
import types
from unittest import mock

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.mobile import push
from jarvis.tests.test_part3_security import _as, _ensure_user

ALICE = "push-alice@example.com"
BOB = "push-bob@example.com"


def _browser_keys() -> dict:
	# Real keys in the form PushManager gives them: the subscription refuses anything else.
	import base64

	from cryptography.hazmat.primitives import serialization
	from cryptography.hazmat.primitives.asymmetric import ec

	point = (
		ec.generate_private_key(ec.SECP256R1())
		.public_key()
		.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
	)
	b64 = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=").decode()  # noqa: E731
	return {"p256dh": b64(point), "auth": b64(bytes(range(16)))}


KEYS = _browser_keys()


def _sub(tag: str) -> dict:
	return {"endpoint": f"https://fcm.googleapis.com/fcm/send/{tag}", "keys": dict(KEYS)}


class _PushError(Exception):
	def __init__(self, status: int):
		super().__init__(f"HTTP {status}")
		self.response = types.SimpleNamespace(status_code=status)


class TestPush(FrappeTestCase):
	def setUp(self):
		for user in (ALICE, BOB):
			_ensure_user(user, ["Jarvis User"])
		frappe.db.delete(push.DOCTYPE, {"user": ("in", [ALICE, BOB])})
		# Keys are made once per site; a test must not write site_config.json.
		self._keys = mock.patch.object(push, "_vapid_keys", return_value=("priv", "pub"))
		self._keys.start()
		self.sent = []
		fake = types.ModuleType("pywebpush")
		fake.WebPushException = _PushError
		fake.webpush = lambda **kw: self.sent.append(kw)
		self._lib = mock.patch.dict(sys.modules, {"pywebpush": fake})
		self._lib.start()

	def tearDown(self):
		self._keys.stop()
		self._lib.stop()
		frappe.db.rollback()

	def test_subscribe_is_owned_by_the_session_user_and_idempotent(self):
		with _as(ALICE):
			push.subscribe(json.dumps(_sub("a")), notify_done=1, notify_decision=0)
			push.subscribe(json.dumps(_sub("a")), notify_done=1, notify_decision=1)
		rows = frappe.get_all(push.DOCTYPE, filters={"user": ALICE}, fields=["notify_decision"])
		self.assertEqual(rows, [{"notify_decision": 1}])

	def test_a_browser_moves_to_whoever_signs_in(self):
		with _as(ALICE):
			push.subscribe(_sub("shared"))
		with _as(BOB):
			push.subscribe(_sub("shared"))
		self.assertEqual(frappe.get_all(push.DOCTYPE, filters={"user": ALICE}), [])
		self.assertEqual(len(frappe.get_all(push.DOCTYPE, filters={"user": BOB})), 1)

	def test_unsubscribe_only_removes_your_own_row(self):
		with _as(ALICE):
			push.subscribe(_sub("a"))
		with _as(BOB):
			push.unsubscribe(_sub("a")["endpoint"])
		self.assertEqual(len(frappe.get_all(push.DOCTYPE, filters={"user": ALICE})), 1)
		with _as(ALICE):
			push.unsubscribe(_sub("a")["endpoint"])
		self.assertEqual(frappe.get_all(push.DOCTYPE, filters={"user": ALICE}), [])

	def test_guest_cannot_subscribe_or_read_the_key(self):
		with _as("Guest"):
			self.assertRaises(frappe.AuthenticationError, push.get_push_config)
			self.assertRaises(frappe.AuthenticationError, push.subscribe, _sub("g"))

	def test_only_browser_push_services_are_accepted(self):
		# The server POSTs to the endpoint: anything else would let a user aim it anywhere.
		with _as(ALICE):
			for url in (
				"http://fcm.googleapis.com/fcm/send/x",
				"https://intranet.local/hook",
				"https://fcm.googleapis.com:8443/fcm/send/x",
				"https://evil.test/.push.apple.com",
				"https://user:pw@fcm.googleapis.com/fcm/send/x",
			):
				self.assertRaises(frappe.ValidationError, push.subscribe, {**_sub("x"), "endpoint": url})
			for url in (
				"https://web.push.apple.com/QGuQ",
				"https://updates.push.services.mozilla.com/wpush/v2/x",
				"https://wns2-par02p.notify.windows.com/w/?token=x",
			):
				push.subscribe({**_sub("x"), "endpoint": url})

	def test_send_respects_each_browsers_preferences(self):
		with _as(ALICE):
			push.subscribe(_sub("done-only"), notify_done=1, notify_decision=0)
			push.subscribe(_sub("both"), notify_done=1, notify_decision=1)
		push.send_push(ALICE, {"kind": "action:pending", "summary": "Pay"})
		self.assertEqual([s["subscription_info"]["endpoint"] for s in self.sent], [_sub("both")["endpoint"]])
		message = json.loads(self.sent[0]["data"])
		self.assertEqual(message["body"], "Pay")
		self.assertEqual(self.sent[0]["vapid_private_key"], "priv")

	def test_gone_subscription_is_deleted_and_others_count_failures(self):
		with _as(ALICE):
			push.subscribe(_sub("gone"))
			push.subscribe(_sub("flaky"))
		statuses = {_sub("gone")["endpoint"]: 410, _sub("flaky")["endpoint"]: 500}

		def fail(**kw):
			raise _PushError(statuses[kw["subscription_info"]["endpoint"]])

		sys.modules["pywebpush"].webpush = fail
		push.send_push(ALICE, {"kind": "run:end"})
		rows = frappe.get_all(push.DOCTYPE, filters={"user": ALICE}, fields=["endpoint", "failures"])
		self.assertEqual(rows, [{"endpoint": _sub("flaky")["endpoint"], "failures": 1}])

	def test_queue_push_skips_users_without_a_subscription(self):
		with mock.patch.object(frappe, "enqueue") as enqueue:
			push.queue_push(BOB, {"kind": "run:end", "conversation_id": "c1"})
			enqueue.assert_not_called()
			with _as(BOB):
				push.subscribe(_sub("b"))
			push.queue_push(BOB, {"kind": "assistant", "delta": "x"})
			enqueue.assert_not_called()
			push.queue_push(BOB, {"kind": "run:end", "conversation_id": "c1"})
			enqueue.assert_called_once()
			self.assertEqual(enqueue.call_args.kwargs["payload"], {"kind": "run:end", "conversation": "c1"})

	def test_keys_the_browser_did_not_make_are_refused(self):
		# A bad key fails inside every send (ValueError, not a push-service error), so it
		# is refused at the door.
		with _as(ALICE):
			for keys in (
				{"p256dh": "P" * 87, "auth": KEYS["auth"]},
				{"p256dh": "%%%", "auth": KEYS["auth"]},
				{"p256dh": KEYS["p256dh"], "auth": "AA"},
				{"p256dh": KEYS["p256dh"], "auth": ""},
				{"p256dh": KEYS["p256dh"][:40], "auth": KEYS["auth"]},
			):
				self.assertRaises(frappe.ValidationError, push.subscribe, {**_sub("x"), "keys": keys})
		self.assertEqual(frappe.get_all(push.DOCTYPE, filters={"user": ALICE}), [])

	def test_one_unreachable_browser_does_not_stop_the_others(self):
		# A timeout is not a WebPushException: it must be counted, not end the loop.
		with _as(ALICE):
			push.subscribe(_sub("dead"))
			push.subscribe(_sub("alive"))

		def send(**kw):
			if kw["subscription_info"]["endpoint"] == _sub("dead")["endpoint"]:
				raise TimeoutError("read timed out")
			self.sent.append(kw)

		sys.modules["pywebpush"].webpush = send
		push.send_push(ALICE, {"kind": "run:end"})
		self.assertEqual([s["subscription_info"]["endpoint"] for s in self.sent], [_sub("alive")["endpoint"]])
		dead = push.endpoint_hash(_sub("dead")["endpoint"])
		self.assertEqual(frappe.db.get_value(push.DOCTYPE, dead, "failures"), 1)

	def test_sign_out_everywhere_and_user_delete_forget_subscriptions(self):
		with _as(ALICE):
			push.subscribe(_sub("a1"))
			push.subscribe(_sub("a2"))
		with _as(BOB):
			push.subscribe(_sub("b1"))
		self.assertEqual(push.forget_user(ALICE), 2)
		self.assertEqual(frappe.get_all(push.DOCTYPE, filters={"user": ALICE}), [])
		push.on_user_trash(frappe._dict(name=BOB))
		self.assertEqual(frappe.get_all(push.DOCTYPE, filters={"user": BOB}), [])
		self.assertRaises(ValueError, push.forget_user, "")

	def test_revoke_all_devices_also_stops_push(self):
		from jarvis.mobile import auth

		with _as(ALICE):
			push.subscribe(_sub("lost-phone"))
			with mock.patch.object(auth.device_auth, "revoke_all", return_value=0):
				auth.revoke_all_mobile_devices()
		self.assertEqual(frappe.get_all(push.DOCTYPE, filters={"user": ALICE}), [])

	def test_a_racing_subscribe_updates_the_row_the_other_call_made(self):
		with _as(ALICE):
			push.subscribe(_sub("race"), notify_decision=1)
			# The second call saw no row, then lost the insert to the first.
			with mock.patch.object(frappe.db, "exists", return_value=False):
				push.subscribe(_sub("race"), notify_decision=0)
		rows = frappe.get_all(push.DOCTYPE, filters={"user": ALICE}, fields=["notify_decision"])
		self.assertEqual(rows, [{"notify_decision": 0}])


class TestVapidKeys(FrappeTestCase):
	"""The site's VAPID pair: the forms pywebpush and PushManager.subscribe take, made once."""

	def test_new_key_pair_is_a_matching_p256_pair(self):
		import base64

		from cryptography.hazmat.primitives import serialization
		from cryptography.hazmat.primitives.asymmetric import ec

		private, public = push._new_key_pair()
		raw_private = base64.urlsafe_b64decode(private + "==")
		raw_public = base64.urlsafe_b64decode(public + "==")
		self.assertEqual(len(raw_private), 32)
		self.assertEqual((len(raw_public), raw_public[0]), (65, 0x04))
		derived = ec.derive_private_key(int.from_bytes(raw_private, "big"), ec.SECP256R1())
		self.assertEqual(
			derived.public_key().public_bytes(
				serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
			),
			raw_public,
		)

	def test_keys_are_made_once_and_then_reused(self):
		conf = {}
		written = []

		def write(key, value):
			written.append(key)
			conf[key] = value

		# Never the real site_config.json.
		with (
			mock.patch.object(frappe, "get_site_config", side_effect=lambda: dict(conf)),
			mock.patch.object(push, "update_site_config", side_effect=write),
			mock.patch.dict(frappe.local.conf, {}),
		):
			first = push._vapid_keys()
			second = push._vapid_keys()
		self.assertEqual(first, second)
		self.assertEqual(sorted(written), sorted([push.PRIVATE_KEY_CONF, push.PUBLIC_KEY_CONF]))

	def test_subject_is_an_https_url_or_a_mailto(self):
		with mock.patch.dict(frappe.local.conf, {push.SUBJECT_CONF: ""}):
			with mock.patch.object(frappe.utils, "get_url", return_value="https://erp.example.com"):
				self.assertEqual(push._subject(), "https://erp.example.com")
			with mock.patch.object(frappe.utils, "get_url", return_value="http://localhost:8000"):
				self.assertTrue(push._subject().startswith("mailto:"))
