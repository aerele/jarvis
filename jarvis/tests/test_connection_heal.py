"""jarvis.connection_heal: the site picks up a moved container's address by itself.

admin_client is mocked; nothing here talks to a real control plane."""

import hashlib
import socket
from unittest.mock import patch

import frappe

from jarvis import admin_client, connection_heal, diagnostics, onboarding
from jarvis.tests.test_tenant_authority import GEN, HANDLE, _SettingsSnapshotCase


def _payload(url="wss://acme.h28.fleet.example:443", gen=8, handle="H8", ready="Ready", **extra):
	return {"agent_url": url, GEN: gen, HANDLE: handle, "chat_readiness": ready, **extra}


class _HealCase(_SettingsSnapshotCase):
	# Also written by these tests (the snapshot case does not restore them).
	_EXTRA = ("chat_was_ready_at", "chat_ready_authority")

	def setUp(self):
		super().setUp()
		s = frappe.get_single("Jarvis Settings")
		extra = {f: s.get(f) for f in self._EXTRA}

		def restore():
			doc = frappe.get_single("Jarvis Settings")
			for f, v in extra.items():
				doc.db_set(f, v)
			frappe.db.commit()

		self.addCleanup(restore)
		frappe.cache().delete_keys(connection_heal.PREFIX)
		self.addCleanup(frappe.cache().delete_keys, connection_heal.PREFIX)
		self._store("wss://acme.h21.fleet.example:443", 7, "H7")


class TestWriteConnectionOutcome(_HealCase):
	def test_each_outcome_is_reported(self):
		self.assertEqual(onboarding.write_connection(_payload()), "changed")
		self.assertEqual(onboarding.write_connection(_payload()), "unchanged")
		self.assertEqual(onboarding.write_connection(_payload(gen=6, handle="H6")), "rejected")
		self.assertEqual(onboarding.write_connection(_payload(url="wss://other:443", handle="X")), "held")
		self.assertEqual(onboarding.write_connection({"tenant_status": "pending"}), "no_url")

	def test_a_refused_write_keeps_the_ready_claim(self):
		frappe.get_single("Jarvis Settings").db_set("chat_was_ready_at", frappe.utils.now())
		self.assertEqual(onboarding.write_connection(_payload(gen=6, handle="H6")), "rejected")
		self.assertTrue(frappe.get_single("Jarvis Settings").chat_was_ready_at)

	def test_the_sync_reply_keeps_synced_and_adds_the_outcome(self):
		with (
			patch.object(admin_client, "get_connection", return_value=_payload(gen=6, handle="H6")),
			patch("frappe.model.document.Document.get_password", return_value="x"),
		):
			out = onboarding._sync_connection()
		self.assertEqual((out["synced"], out["outcome"]), (True, "rejected"))


class TestAdminIsNewer(_HealCase):
	def test_the_rules_match_the_guard(self):
		newer = connection_heal.admin_is_newer
		self.assertTrue(newer(8, "H8", url="wss://acme.h28.fleet.example:443"))
		# same assignment, new address (a host address edit)
		self.assertTrue(newer(7, "H7", url="wss://acme.h29.fleet.example:443"))
		self.assertTrue(newer(7, "H7", digest=connection_heal.url_digest("wss://new:443")))
		# nothing new
		self.assertFalse(newer(7, "H7", url="wss://acme.h21.fleet.example:443"))
		# older, or the same generation naming another container
		self.assertFalse(newer(6, "H6", url="wss://x:443"))
		self.assertFalse(newer(7, "OTHER", url="wss://x:443"))
		# no address or no handle (a suspended or destroyed tenant): never a heal
		self.assertFalse(newer(9, "H9", url=""))
		self.assertFalse(newer(9, None, url="wss://x:443"))

	def test_with_no_stored_generation_only_a_new_address_counts(self):
		# admin sends generation 0 until its backfill: the site stores 0, which reads as "none"
		self._store("wss://acme.h21.fleet.example:443", 0, "H0")
		self.assertFalse(connection_heal.admin_is_newer(0, "H0", url="wss://acme.h21.fleet.example:443"))
		self.assertFalse(connection_heal.admin_is_newer(3, "H3", url="wss://acme.h21.fleet.example:443"))
		self.assertTrue(connection_heal.admin_is_newer(3, "H3", url="wss://acme.h28.fleet.example:443"))


class TestRequestHeal(_HealCase):
	def test_a_flood_of_triggers_queues_one_heal_a_minute(self):
		with patch.object(connection_heal.frappe, "enqueue") as enqueue:
			results = [connection_heal.request_heal("nudge") for _ in range(100)]
		self.assertEqual(results.count(True), 1)
		enqueue.assert_called_once()
		self.assertFalse(enqueue.call_args.kwargs.get("enqueue_after_commit"))  # survives a GET's rollback

	def test_a_cache_error_queues_nothing(self):
		with (
			patch.object(connection_heal, "claim_once", side_effect=ConnectionError("redis down")),
			patch.object(connection_heal.frappe, "enqueue") as enqueue,
		):
			self.assertFalse(connection_heal.request_heal("nudge"))
		enqueue.assert_not_called()


class TestHeal(_HealCase):
	def _heal(self, payload, **kw):
		with (
			patch.object(admin_client, "get_connection", return_value=payload) as pull,
			patch.object(connection_heal, "_wake_dispatcher") as wake,
		):
			out = connection_heal.heal("test", **kw)
		self.pull, self.wake = pull, wake
		return out

	def test_a_newer_ready_assignment_is_written_and_the_dispatcher_woken(self):
		out = self._heal(_payload())
		self.assertEqual(out, {"outcome": "changed", "changed": True})
		self.assertEqual(self._read(), ("wss://acme.h28.fleet.example:443", 8, "H8"))
		self.wake.assert_called_once()
		self.assertNotIn("proof_nonce", self.pull.call_args.kwargs)  # never a site proof

	def test_a_container_that_is_not_ready_is_not_switched_to(self):
		self.assertEqual(self._heal(_payload(ready="Provisioning"))["outcome"], "not_ready")
		self.assertEqual(self._read()[0], "wss://acme.h21.fleet.example:443")
		self.wake.assert_not_called()

	def test_admins_switch_stops_it_except_for_the_button(self):
		self.assertEqual(self._heal(_payload(connection_heal=False))["outcome"], "disabled")
		self.assertEqual(self._heal(_payload(connection_heal=False), manual=True)["outcome"], "changed")

	def test_admin_down_is_an_outcome_not_an_error_log(self):
		with (
			patch.object(
				admin_client, "get_connection", side_effect=admin_client.AdminUnreachableError("down")
			),
			patch.object(connection_heal.frappe, "log_error") as log,
		):
			self.assertEqual(connection_heal.heal("nudge")["outcome"], "unreachable")
		log.assert_not_called()

	def test_no_address_writes_nothing(self):
		self.assertEqual(self._heal(_payload(url=""))["outcome"], "no_url")

	def test_a_payload_that_changed_nothing_is_backed_off_but_a_new_one_is_not(self):
		stale = _payload(gen=6, handle="H6")
		self.assertEqual(self._heal(stale)["outcome"], "rejected")
		self.assertEqual(self._heal(stale)["outcome"], "backoff")
		self.assertEqual(self._heal(_payload())["outcome"], "changed")  # a real move is never held back

	def test_a_running_heal_makes_the_next_one_busy(self):
		from jarvis._redis_lock import redis_lock

		with redis_lock(connection_heal._lock_name(), timeout_s=30) as held:
			self.assertTrue(held)
			self.assertEqual(self._heal(_payload())["outcome"], "busy")
		self.pull.assert_not_called()


class TestTriggers(_HealCase):
	def test_the_gate_heals_only_for_a_newer_ready_assignment(self):
		with patch.object(connection_heal, "request_heal", return_value=True) as req:
			self.assertFalse(
				connection_heal.consider(
					_payload(gen=7, handle="H7", url="wss://acme.h21.fleet.example:443"), "gate"
				)
			)
			self.assertFalse(connection_heal.consider(_payload(ready="Configuring"), "gate"))
			self.assertFalse(connection_heal.consider(_payload(connection_heal=False), "gate"))
			req.assert_not_called()
			self.assertTrue(connection_heal.consider(_payload(), "gate"))
		req.assert_called_once_with("gate")

	def test_the_heartbeat_reply_heals_on_a_newer_digest(self):
		view = {
			"generation": 8,
			"handle": "H8",
			"url_digest": connection_heal.url_digest("wss://n:443"),
			"ready": True,
			"connection_heal": True,
		}
		with patch.object(connection_heal, "request_heal", return_value=True) as req:
			self.assertFalse(connection_heal.consider_heartbeat({**view, "ready": False}))
			self.assertFalse(connection_heal.consider_heartbeat({**view, "connection_heal": False}))
			self.assertFalse(connection_heal.consider_heartbeat(None))  # an older admin
			self.assertTrue(connection_heal.consider_heartbeat(view))
		req.assert_called_once_with("heartbeat")

	def test_the_lock_belongs_to_this_site(self):
		# another site on the same bench holding its own heal lock must not make this one busy
		from jarvis._redis_lock import redis_lock

		with redis_lock(f"{connection_heal.LOCK_NAME}:another.site", timeout_s=30) as held:
			self.assertTrue(held)
			self.assertIn(frappe.local.site, connection_heal._lock_name())
			with patch.object(admin_client, "get_connection", return_value={}):
				self.assertNotEqual(connection_heal.heal("t")["outcome"], "busy")

	def test_the_ping_is_a_guest_post(self):
		# admin's ping carries no session: without allow_guest it would be refused with a 403
		self.assertIn(connection_heal.nudge, frappe.guest_methods)
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[connection_heal.nudge], ["POST"])

	def test_the_chat_gate_hands_admins_answer_to_the_heal(self):
		from jarvis import account

		with (
			patch.object(account.admin_client, "get_connection", return_value=_payload()),
			patch.object(connection_heal, "consider") as consider,
		):
			frappe.cache().delete_keys(account._CHAT_GATE_CACHE_KEY)
			account._admin_chat_gate()
		consider.assert_called_once()
		self.assertEqual(consider.call_args.args[1], "gate")

	def test_the_ping_changes_nothing_itself_and_answers_everyone_the_same(self):
		with patch.object(connection_heal, "request_heal", return_value=False) as req:
			self.assertEqual(connection_heal.nudge(), {"ok": True})
		req.assert_called_once_with("nudge")


class TestHeartbeatReadyResync(_HealCase):
	"""MP3.5 J-1: a site that is still waiting for its address (the heartbeat reply was the pending
	payload, then admin says Ready) pulls its connection at once, not on the daily sync.
	Runs the real ``push_bench_heartbeat`` -> ``heal`` path; only admin's two answers are faked."""

	NEW_URL = "wss://acme.flat.fleet.example:443"

	def setUp(self):
		super().setUp()
		self._store("", 0, "")  # a new tenant: nothing assigned yet
		self.addCleanup(frappe.set_user, frappe.session.user)  # run_heal acts as Administrator
		# The queued heal runs inline, so one heartbeat is one observable sync.
		enqueue = patch.object(
			connection_heal.frappe,
			"enqueue",
			side_effect=lambda _method, **kw: connection_heal.run_heal(trigger=kw.get("trigger", "")),
		)
		self.enqueue = enqueue.start()
		self.addCleanup(enqueue.stop)

	def _view(self, ready=True, url=NEW_URL, **extra):
		return {
			"generation": 8,
			"handle": "H8",
			"url_digest": connection_heal.url_digest(url),
			"ready": ready,
			"connection_heal": True,
			**extra,
		}

	def _beat(self, view, pulled=None):
		"""One */5 heartbeat whose reply carries ``view``; ``pulled`` is admin's get_connection answer
		(a dict, or an exception to raise)."""
		from jarvis.chat import heartbeat

		pull = {"side_effect": pulled} if isinstance(pulled, BaseException) else {"return_value": pulled}
		with (
			patch.object(heartbeat, "_admin_configured", return_value=True),
			patch("jarvis.admin_client.push_bench_heartbeat", return_value={"connection": view}),
			patch.object(admin_client, "get_connection", **pull) as get_connection,
			patch.object(connection_heal, "_wake_dispatcher"),
		):
			heartbeat.push_bench_heartbeat()  # never raises
		return get_connection

	def _stored_url(self):
		return self._read()[0] or ""

	def test_the_pending_reply_does_nothing(self):
		pending_payload = {"tenant_status": "pending", "agent_url": "", "chat_readiness": "Provisioning"}
		# The view carries a real digest and a newer generation, so only ``ready: false`` stops the sync.
		view = self._view(ready=False)
		self.assertTrue(view["url_digest"])
		get_connection = self._beat(view, pending_payload)
		get_connection.assert_not_called()
		self.enqueue.assert_not_called()
		self.assertEqual(self._stored_url(), "")

	def test_ready_with_no_stored_address_syncs_once(self):
		get_connection = self._beat(self._view(), _payload(url=self.NEW_URL))
		get_connection.assert_called_once()
		self.assertEqual(self._read(), (self.NEW_URL, 8, "H8"))
		# the next heartbeat still says Ready; with the latch lapsed, only the matching address stops a pull
		frappe.cache().delete_value(connection_heal.LATCH_KEY)
		self._beat(self._view(), _payload(url=self.NEW_URL)).assert_not_called()
		self.assertEqual(self.enqueue.call_count, 1)

	def test_ready_with_the_same_address_stored_does_not_sync(self):
		self._store(self.NEW_URL, 8, "H8")
		self._beat(self._view(), _payload(url=self.NEW_URL)).assert_not_called()
		self.enqueue.assert_not_called()

	def test_a_ready_reply_with_an_empty_digest_is_not_a_sync(self):
		# a different address is held, so only the empty-digest guard keeps this from reading as newer
		self._store("wss://acme.h21.fleet.example:443", 8, "H8")
		self._beat(self._view(url=""), _payload(url="")).assert_not_called()
		self.enqueue.assert_not_called()

	def test_a_failed_sync_is_logged_and_a_later_heartbeat_retries(self):
		with patch.object(frappe, "log_error") as log:
			self._beat(self._view(), RuntimeError("boom"))  # must not raise
		log.assert_called_once()
		self.assertEqual(self._stored_url(), "")
		# a heartbeat inside the latch window does not pull again (no loop) ...
		self._beat(self._view(), _payload(url=self.NEW_URL)).assert_not_called()
		self.assertEqual(self._stored_url(), "")
		# ... and once the latch lapses, the next one succeeds: no permanent stuck state
		frappe.cache().delete_value(connection_heal.LATCH_KEY)
		self._beat(self._view(), _payload(url=self.NEW_URL)).assert_called_once()
		self.assertEqual(self._read(), (self.NEW_URL, 8, "H8"))

	def test_an_unreachable_admin_is_retried_without_an_error_log(self):
		with patch.object(frappe, "log_error") as log:
			self._beat(self._view(), admin_client.AdminUnreachableError("down"))
		log.assert_not_called()
		self.assertEqual(self._stored_url(), "")
		frappe.cache().delete_value(connection_heal.LATCH_KEY)
		self._beat(self._view(), _payload(url=self.NEW_URL)).assert_called_once()
		self.assertEqual(self._stored_url(), self.NEW_URL)


class TestContractAndReport(_HealCase):
	def test_the_address_digest_matches_admins(self):
		self.assertEqual(
			connection_heal.url_digest(" wss://acme.h28.fleet.klerk.in:443\n"),
			hashlib.sha256(b"wss://acme.h28.fleet.klerk.in:443").hexdigest()[:16],
		)

	def test_every_connection_pull_says_the_site_heals_itself(self):
		with patch.object(admin_client, "_post", return_value={}) as post:
			admin_client.get_connection(timeout_s=5)
		self.assertEqual(post.call_args.kwargs["body"]["client_capabilities"], {"connection_heal": True})

	def test_the_report_carries_no_address_or_secret(self):
		connection_heal.note_container_connect(False, OSError("x"))
		report = connection_heal.site_report()
		self.assertEqual(report["self_heal"], True)
		self.assertEqual(report["generation"], 7)
		self.assertEqual(report["url_digest"], connection_heal.url_digest("wss://acme.h21.fleet.example:443"))
		self.assertEqual(report["health"]["container"]["ok"], False)
		text = frappe.as_json(report)
		self.assertNotIn("h21.fleet.example", text)
		self.assertNotIn("agent_token", text)

	def test_a_connect_failure_is_named_from_its_cause(self):
		try:
			try:
				raise socket.gaierror("no such host")
			except socket.gaierror as cause:
				raise RuntimeError("WS open failed") from cause
		except RuntimeError as e:
			self.assertEqual(connection_heal._error_code(e), "dns")
		self.assertEqual(connection_heal._error_code(ConnectionRefusedError()), "refused")


class TestSyncButton(_HealCase):
	def test_each_outcome_reads_as_a_plain_message(self):
		with patch.object(connection_heal, "heal", return_value={"outcome": "changed", "changed": True}):
			out = diagnostics.sync_connection_now()
		self.assertEqual((out["ok"], out["kind"]), (True, "changed"))
		self.assertNotIn("wss://", out["message"])
		for outcome, kind in (
			("busy", "busy"),
			("held", "refused"),
			("not_ready", "not_ready"),
			("no_url", "no_address"),
		):
			with patch.object(connection_heal, "heal", return_value={"outcome": outcome, "changed": False}):
				self.assertEqual(diagnostics.sync_connection_now()["kind"], kind)
		with patch.object(connection_heal, "heal", side_effect=admin_client.AdminUnreachableError("down")):
			self.assertEqual(diagnostics.sync_connection_now()["kind"], "error")
