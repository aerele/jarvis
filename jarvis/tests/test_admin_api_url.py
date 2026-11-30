"""MP3.5 J-2: the admin API base URL and its sticky pre-TLS fallback.

The server-to-server transport calls ``https://join.fleet.klerk.in``. The pay origin, the
human links, the private-network targets and ``Jarvis Settings.jarvis_admin_url`` keep
``https://fleet.klerk.in``. A failure BEFORE TLS is established on the new name falls back to
the old one, only before the first success, and never on a certificate-verify failure.

All HTTP is mocked. The sticky flag is held in memory so no test needs the new Settings column.
"""

import hashlib
import json
import os
import re
import socket
import ssl
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
import requests
import urllib3.exceptions as u3
from frappe.tests.utils import FrappeTestCase

from jarvis import admin_client, onboarding_contract
from jarvis.exceptions import AdminAmbiguousError, AdminUnreachableError

NEW = "https://join.fleet.klerk.in"
OLD = "https://fleet.klerk.in"
METHOD = "/api/method/jarvis_admin_v2.api.tenant.get_connection"  # an idempotent read
WRITE = "/api/method/jarvis_admin_v2.api.tenant.renew"  # not idempotent


def _settings(url=""):
	return SimpleNamespace(jarvis_admin_url=url)


def _ok(status=200, body=None):
	resp = MagicMock(spec=requests.Response)
	resp.status_code = status
	resp.json.return_value = body if body is not None else {"message": {"ok": True, "data": {}}}
	resp.text = ""
	return resp


# ---- failure builders: the real exception shapes requests raises ------------------------


def _max_retry(reason):
	return u3.MaxRetryError(None, "/x", reason)


def dns_failure():
	return requests.ConnectionError(
		_max_retry(
			u3.NameResolutionError(
				"join.fleet.klerk.in", None, socket.gaierror(-2, "Name or service not known")
			)
		)
	)


def tcp_refused():
	new = u3.NewConnectionError(None, "Failed to establish a new connection")
	new.__cause__ = ConnectionRefusedError(111, "Connection refused")
	return requests.ConnectionError(_max_retry(new))


def tcp_connect_timeout():
	return requests.ConnectTimeout(_max_retry(u3.ConnectTimeoutError(None, "connect timed out")))


def sni_reset():
	return requests.exceptions.SSLError(
		_max_retry(u3.SSLError(ssl.SSLEOFError(8, "EOF occurred in violation of protocol")))
	)


def reset_after_sni():
	return requests.ConnectionError(
		u3.ProtocolError("Connection aborted.", ConnectionResetError(104, "Connection reset by peer"))
	)


def sni_drop_timeout():
	return requests.ReadTimeout(_max_retry(u3.ReadTimeoutError(None, "/x", "Read timed out.")))


def proxy_refusal():
	return requests.exceptions.ProxyError(
		_max_retry(
			u3.ProxyError("Unable to connect to proxy", OSError("Tunnel connection failed: 403 Forbidden"))
		)
	)


def _verify_error():
	return ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")


def cert_in_reason():
	return requests.exceptions.SSLError(_max_retry(u3.SSLError(_verify_error())))


def cert_in_cause():
	err = requests.ConnectionError("tls")
	err.__cause__ = _verify_error()
	return err


def cert_in_context():
	err = requests.ConnectionError("tls")
	err.__context__ = _verify_error()
	return err


def cert_in_args():
	return requests.ConnectionError(OSError("wrapped", _verify_error()))


def cert_urllib3_certificate_error():
	from urllib3.util.ssl_match_hostname import CertificateError

	return requests.exceptions.SSLError(
		_max_retry(CertificateError("hostname 'join.fleet.klerk.in' doesn't match"))
	)


def cert_urllib3_bare_cause():
	"""A bare __cause__, no SSLError wrapper, and no 'certificate' in the text: only the
	CertificateError class can tell this is a verify failure."""
	from urllib3.util.ssl_match_hostname import CertificateError

	err = requests.ConnectionError("tls")
	err.__cause__ = CertificateError("hostname 'join.fleet.klerk.in' doesn't match 'x.example.com'")
	return err


def cert_text_in_a_plain_node():
	"""The verify failure survives only as text on a non-SSL node (a rebuilt wrapper)."""
	return requests.ConnectionError(
		"(Caused by SSLError(SSLCertVerificationError(1, '[SSL: CERTIFICATE_VERIFY_FAILED] x')))"
	)


def too_long_chain():
	"""A chain longer than the walk limit: the part past the limit cannot be read."""
	err = requests.ConnectionError("end")
	for _ in range(30):
		wrapper = requests.ConnectionError("hop")
		wrapper.__cause__ = err
		err = wrapper
	return err


def sni_rejected_by_alert():
	"""A server that refuses the SNI with the unrecognized_name alert."""
	return requests.exceptions.SSLError(
		_max_retry(u3.SSLError(ssl.SSLError(1, "[SSL: TLSV1_UNRECOGNIZED_NAME] unrecognized_name")))
	)


def ssl_error_without_handshake_text():
	return requests.exceptions.SSLError(_max_retry(u3.SSLError(ssl.SSLError(1, "[SSL] bad record mac"))))


def cert_message_only():
	return requests.exceptions.SSLError(
		"HTTPSConnectionPool: certificate verify failed: unable to get local issuer"
	)


class _FakeCache:
	"""A dict-backed stand-in for ``frappe.cache()``."""

	def __init__(self):
		self.data = {}
		self.ttls = {}

	def get_value(self, key, **kwargs):
		return self.data.get(key)

	def set_value(self, key, value, expires_in_sec=None, **kwargs):
		self.data[key] = value
		self.ttls[key] = expires_in_sec


class _Marker:
	"""The sticky ``jarvis_admin_api_new_name_ok_at`` site_config key, held in memory.
	``write`` records the value and mirrors it into ``frappe.conf`` like the real writer."""

	def __init__(self, value=None):
		self.value = value
		self.writes = 0
		self.cache = _FakeCache()

	@property
	def log(self):
		return self._log

	def __enter__(self):
		admin_client._new_name_ok_sites.clear()
		if self.value:
			frappe.conf[admin_client._ADMIN_API_OK_KEY] = self.value
		else:
			frappe.conf.pop(admin_client._ADMIN_API_OK_KEY, None)
		self.patches = [
			patch.object(admin_client, "_write_new_name_ok_at", side_effect=self._write),
			patch("frappe.cache", return_value=self.cache),
		]
		for p in self.patches:
			p.start()
		log_patch = patch.object(admin_client, "_log_fallback_once")
		self._log = log_patch.start()
		self.patches.append(log_patch)
		# The cache is faked, so the real error log (which reads DocType meta through it) is too.
		error_patch = patch("frappe.log_error")
		self.error_log = error_patch.start()
		self.patches.append(error_patch)
		return self

	def _write(self, when):
		self.writes += 1
		self.value = when
		frappe.conf[admin_client._ADMIN_API_OK_KEY] = when

	def __exit__(self, *exc):
		for p in self.patches:
			p.stop()
		frappe.conf.pop(admin_client._ADMIN_API_OK_KEY, None)
		admin_client._new_name_ok_sites.clear()


class _Post:
	"""A scripted ``requests.post``: one queued item per call (an exception is raised)."""

	def __init__(self, *items):
		self.queue = list(items)
		self.urls = []
		self.timeouts = []

	def __call__(self, url, **kwargs):
		self.urls.append(url)
		self.timeouts.append(kwargs.get("timeout"))
		item = self.queue.pop(0)
		if isinstance(item, BaseException):
			raise item
		return item


def _clean_conf(conf):
	for key in ("jarvis_admin_url", "jarvis_admin_api_url"):
		if key not in (conf or {}):
			frappe.conf.pop(key, None)


def _call(url_suffix, side_effects, flag=None, conf=None, settings_url=""):
	"""One ``_do_post`` on the resolved API base. Returns (urls requested, result|exception, marker)."""
	post = _Post(*side_effects)
	with _Marker(flag) as state, patch.dict(frappe.conf, conf or {}, clear=False):
		_clean_conf(conf)
		base = admin_client._admin_api_url(_settings(settings_url))
		with patch("requests.post", side_effect=post):
			try:
				out = admin_client._do_post(base + url_suffix, {}, {}, 5, base)
			except Exception as e:
				out = e
		state.timeouts = post.timeouts
		return post.urls, out, state


class TestApiBaseResolution(FrappeTestCase):
	def _resolve(self, conf=None, settings_url=""):
		with patch.dict(frappe.conf, conf or {}, clear=False):
			_clean_conf(conf)
			return admin_client._admin_api_url(_settings(settings_url))

	def test_built_in_default_is_the_join_name(self):
		self.assertEqual(self._resolve(), NEW)

	def test_api_url_site_config_wins_and_loses_its_trailing_slash(self):
		out = self._resolve(
			{"jarvis_admin_api_url": "https://api.example.com/", "jarvis_admin_url": "https://x.example.com"}
		)
		self.assertEqual(out, "https://api.example.com")

	def test_a_non_stock_site_config_admin_url_wins_for_the_api(self):
		self.assertEqual(
			self._resolve({"jarvis_admin_url": "http://127.0.0.1:8002/"}), "http://127.0.0.1:8002"
		)

	def test_a_non_stock_settings_admin_url_wins_for_the_api(self):
		self.assertEqual(
			self._resolve(settings_url="https://erp.reseller.example/"), "https://erp.reseller.example"
		)

	def test_either_stock_name_is_stock_so_the_api_gets_the_new_name(self):
		for stock in (
			OLD,
			OLD + "/",
			"https://Fleet.Klerk.IN",
			NEW,
			NEW + "/",
			"https://JOIN.fleet.klerk.in",
		):
			with self.subTest(stock=stock):
				self.assertEqual(self._resolve({"jarvis_admin_url": stock}), NEW)
				self.assertEqual(self._resolve(settings_url=stock), NEW)

	def test_blank_api_url_is_ignored(self):
		self.assertEqual(self._resolve({"jarvis_admin_api_url": "  "}), NEW)

	def test_the_stock_set_holds_both_names(self):
		self.assertEqual(admin_client._AERELE_STOCK_ADMIN_URLS, frozenset({OLD, NEW}))


class TestUnchangedSurfaces(FrappeTestCase):
	def tearDown(self):
		frappe.conf.pop("jarvis_admin_url", None)
		frappe.conf.pop("jarvis_admin_api_url", None)

	def test_human_admin_url_keeps_the_old_name(self):
		frappe.conf.pop("jarvis_admin_url", None)
		self.assertEqual(admin_client._admin_url(_settings("")), OLD)

	def test_pay_origin_and_digest_ignore_the_api_url(self):
		frappe.conf.pop("jarvis_admin_url", None)
		frappe.conf["jarvis_admin_api_url"] = "https://api.example.com"
		origin = onboarding_contract._resolved_pay_origin()
		self.assertEqual(origin, OLD)
		self.assertEqual(
			onboarding_contract.pay_origin_digest(origin), hashlib.sha256(OLD.encode()).hexdigest()
		)

	def test_pay_origin_with_the_stock_default_is_unchanged(self):
		frappe.conf.pop("jarvis_admin_url", None)
		frappe.conf.pop("jarvis_admin_api_url", None)
		self.assertEqual(onboarding_contract._resolved_pay_origin(), OLD)


class TestTransportUsesTheApiBase(FrappeTestCase):
	def test_a_call_goes_to_the_new_name_and_records_the_first_success(self):
		urls, _out, state = _call(METHOD, [_ok()])
		self.assertEqual(urls, [NEW + METHOD])
		self.assertEqual(state.writes, 1)

	def test_the_first_attempt_has_a_short_connect_timeout_and_keeps_the_read_timeout(self):
		_urls, _out, state = _call(METHOD, [_ok()])
		self.assertEqual(state.timeouts, [(admin_client._NEW_NAME_CONNECT_TIMEOUT_S, 5)])

	def test_a_caller_timeout_shorter_than_the_cap_is_not_raised(self):
		self.assertEqual(admin_client._with_short_connect(2), (2, 2))
		self.assertEqual(admin_client._with_short_connect((1, 9)), (1, 9))
		self.assertEqual(
			admin_client._with_short_connect(None), (admin_client._NEW_NAME_CONNECT_TIMEOUT_S, None)
		)

	def test_only_a_real_api_answer_sets_the_marker(self):
		not_answers = (
			_ok(404, {"message": "not found"}),
			_ok(502, {"message": {"ok": False, "error": {"message": "x"}}}),
			_ok(503, {"message": "x"}),
			_ok(200, {"unexpected": "shape"}),
			_ok(200, ["not", "an", "object"]),
		)
		for resp in not_answers:
			with self.subTest(status=resp.status_code):
				urls, _out, state = _call(METHOD, [resp])
				self.assertEqual(urls, [NEW + METHOD], "an HTTP answer never falls back")
				self.assertEqual(state.writes, 0)

	def test_a_non_json_200_does_not_set_the_marker(self):
		resp = _ok(200)
		resp.json.side_effect = ValueError("not json")
		_urls, _out, state = _call(METHOD, [resp])
		self.assertEqual(state.writes, 0)

	def test_an_oauth_token_reply_counts_as_an_answer(self):
		self.assertTrue(admin_client._is_admin_api_answer(_ok(200, {"access_token": "t"}), {}))

	def test_a_streamed_reply_is_never_read_for_the_marker(self):
		resp = _ok()
		self.assertFalse(admin_client._is_admin_api_answer(resp, {"stream": True}))
		resp.json.assert_not_called()

	def test_a_rebranded_bench_has_no_fallback(self):
		urls, out, state = _call(
			METHOD, [dns_failure()], conf={"jarvis_admin_url": "https://erp.reseller.example"}
		)
		self.assertEqual(urls, ["https://erp.reseller.example" + METHOD])
		self.assertIsInstance(out, AdminUnreachableError)
		self.assertEqual(state.writes, 0)

	def test_an_explicit_api_url_has_no_fallback(self):
		urls, out, _state = _call(METHOD, [dns_failure()], conf={"jarvis_admin_api_url": NEW})
		self.assertEqual(urls, [NEW + METHOD])
		self.assertIsInstance(out, AdminUnreachableError)


class TestPostUsesTheApiBase(FrappeTestCase):
	"""``_post`` is the main transport: every authenticated call goes through it."""

	def _drive(self, *, oauth, items):
		settings = MagicMock()
		settings.jarvis_admin_url = ""
		settings.jarvis_admin_customer_email = "c@example.com" if oauth else ""
		settings.get_password.return_value = "k"
		post = _Post(*items)
		token_bases = []

		def fake_token(_settings, base, **kwargs):
			token_bases.append(base)
			return "tok" if oauth else None

		with (
			_Marker(None),
			patch("frappe.get_single", return_value=settings),
			patch("requests.post", side_effect=post),
			patch.object(admin_client.site_pin, "assert_not_copy"),
			patch.object(admin_client, "_admin_access_token", side_effect=fake_token),
		):
			_clean_conf({})
			try:
				out = admin_client._post(path=METHOD, body={})
			except Exception as e:
				out = e
		return post, token_bases, out

	def test_the_bearer_path_uses_the_api_base_for_the_call_and_the_token(self):
		post, token_bases, _out = self._drive(oauth=True, items=[_ok()])
		self.assertEqual(post.urls, [NEW + METHOD])
		self.assertEqual(token_bases, [NEW])

	def test_the_legacy_key_path_uses_the_api_base(self):
		post, _bases, _out = self._drive(oauth=False, items=[_ok()])
		self.assertEqual(post.urls, [NEW + METHOD])

	def test_the_fallback_works_through_post(self):
		post, _bases, out = self._drive(oauth=False, items=[dns_failure(), _ok()])
		self.assertEqual(post.urls, [NEW + METHOD, OLD + METHOD])
		self.assertNotIsInstance(out, Exception)


class TestFallbackBranches(FrappeTestCase):
	"""Each failure before TLS is established on the new name falls back to the old one."""

	def _falls_back(self, failure, suffix=METHOD):
		urls, out, state = _call(suffix, [failure(), _ok()])
		self.assertEqual(urls, [NEW + suffix, OLD + suffix], failure.__name__)
		self.assertNotIsInstance(out, Exception)
		self.assertEqual(state.writes, 0, "a fallback success must not set the sticky marker")
		state.log.assert_called_once()

	def test_dns_resolution_failure(self):
		self._falls_back(dns_failure)
		self._falls_back(dns_failure, WRITE)

	def test_tcp_connect_refused(self):
		self._falls_back(tcp_refused)
		self._falls_back(tcp_refused, WRITE)

	def test_tcp_connect_timeout(self):
		self._falls_back(tcp_connect_timeout)
		self._falls_back(tcp_connect_timeout, WRITE)

	def test_sni_reset_ssleoferror(self):
		self._falls_back(sni_reset)
		self._falls_back(sni_reset, WRITE)

	def test_proxy_connect_refusal(self):
		self._falls_back(proxy_refusal)
		self._falls_back(proxy_refusal, WRITE)

	def test_tcp_reset_after_sni_on_an_idempotent_call(self):
		self._falls_back(reset_after_sni)

	def test_sni_drop_timeout_on_an_idempotent_call(self):
		self._falls_back(sni_drop_timeout)

	def test_an_unrecognized_name_alert_falls_back_for_every_call(self):
		self._falls_back(sni_rejected_by_alert)
		self._falls_back(sni_rejected_by_alert, WRITE)

	def test_a_tls_error_without_a_handshake_step_falls_back_for_an_idempotent_call_only(self):
		self._falls_back(ssl_error_without_handshake_text)
		urls, out, _state = _call(WRITE, [ssl_error_without_handshake_text(), _ok()])
		self.assertEqual(urls, [NEW + WRITE])
		self.assertIsInstance(out, AdminAmbiguousError)

	def test_a_failure_on_both_names_surfaces_and_sets_no_marker(self):
		urls, out, state = _call(METHOD, [dns_failure(), tcp_refused()])
		self.assertEqual(urls, [NEW + METHOD, OLD + METHOD])
		self.assertIsInstance(out, AdminUnreachableError)
		self.assertEqual(state.writes, 0)

	def test_the_error_log_names_the_old_name_when_the_fallback_failed(self):
		_urls, _out, state = _call(METHOD, [dns_failure(), tcp_refused()])
		self.assertIn(OLD, state.error_log.call_args.kwargs["message"].split("error=")[0])


class TestNegativeCache(FrappeTestCase):
	"""A pre-TLS failure routes the next calls straight to the old name for ten minutes."""

	def _two_calls(self, failure, second_items):
		first = _Post(failure, _ok())
		second = _Post(*second_items)
		with _Marker(None) as state, patch.dict(frappe.conf, {}, clear=False):
			_clean_conf({})
			with patch("requests.post", side_effect=first):
				admin_client._do_post(NEW + METHOD, {}, {}, 5, NEW)
			with patch("requests.post", side_effect=second):
				admin_client._do_post(NEW + METHOD, {}, {}, 5, NEW)
		return first, second, state

	def test_the_second_call_makes_one_request_to_the_old_name_with_the_full_timeout(self):
		first, second, state = self._two_calls(dns_failure(), [_ok()])
		self.assertEqual(first.urls, [NEW + METHOD, OLD + METHOD])
		self.assertEqual(second.urls, [OLD + METHOD])
		self.assertEqual(second.timeouts, [5])
		self.assertEqual(state.cache.ttls[admin_client._NEW_NAME_DOWN_KEY], 600)

	def test_a_non_idempotent_call_that_did_not_fall_back_sets_no_negative_cache(self):
		_urls, _out, state = _call(WRITE, [sni_drop_timeout()])
		self.assertNotIn(admin_client._NEW_NAME_DOWN_KEY, state.cache.data)

	def test_a_certificate_failure_sets_no_negative_cache(self):
		_urls, _out, state = _call(METHOD, [cert_in_reason()])
		self.assertNotIn(admin_client._NEW_NAME_DOWN_KEY, state.cache.data)

	def test_the_new_name_is_tried_again_once_the_cache_expires(self):
		with _Marker(None) as state, patch.dict(frappe.conf, {}, clear=False):
			_clean_conf({})
			state.cache.data[admin_client._NEW_NAME_DOWN_KEY] = 1
			state.cache.data.pop(admin_client._NEW_NAME_DOWN_KEY)  # expired
			post = _Post(_ok())
			with patch("requests.post", side_effect=post):
				admin_client._do_post(NEW + METHOD, {}, {}, 5, NEW)
		self.assertEqual(post.urls, [NEW + METHOD])

	def test_a_confirmed_bench_ignores_the_negative_cache(self):
		with _Marker("2026-12-01T10:00:00") as state, patch.dict(frappe.conf, {}, clear=False):
			_clean_conf({})
			state.cache.data[admin_client._NEW_NAME_DOWN_KEY] = 1
			post = _Post(_ok())
			with patch("requests.post", side_effect=post):
				admin_client._do_post(NEW + METHOD, {}, {}, 5, NEW)
		self.assertEqual(post.urls, [NEW + METHOD])

	def test_the_key_survives_the_watchdog_cache_clear(self):
		self.assertTrue(
			any(
				admin_client._NEW_NAME_DOWN_KEY.startswith(k)
				for k in frappe.get_hooks("persistent_cache_keys")
			)
		)


class TestNonIdempotentCallsNeverRunTwice(FrappeTestCase):
	def test_timeout_on_a_non_idempotent_call_does_not_retry_on_the_old_name(self):
		urls, out, state = _call(WRITE, [sni_drop_timeout(), _ok()])
		self.assertEqual(urls, [NEW + WRITE])
		self.assertIsInstance(out, AdminAmbiguousError)
		self.assertEqual(state.writes, 0)

	def test_a_reset_on_a_non_idempotent_call_does_not_retry_on_the_old_name(self):
		urls, out, _state = _call(WRITE, [reset_after_sni(), _ok()])
		self.assertEqual(urls, [NEW + WRITE])
		self.assertIsInstance(out, AdminAmbiguousError)


class TestNeverFallBackOnCertificateFailure(FrappeTestCase):
	def test_a_certificate_failure_anywhere_in_the_chain_never_falls_back(self):
		for build in (
			cert_in_reason,
			cert_in_cause,
			cert_in_context,
			cert_in_args,
			cert_urllib3_certificate_error,
			cert_urllib3_bare_cause,
			cert_text_in_a_plain_node,
			cert_message_only,
		):
			for suffix in (METHOD, WRITE):
				with self.subTest(build=build.__name__, suffix=suffix):
					urls, out, state = _call(suffix, [build(), _ok()])
					self.assertEqual(urls, [NEW + suffix])
					self.assertIsInstance(out, AdminUnreachableError)
					self.assertEqual(state.writes, 0)
					state.log.assert_not_called()

	def test_a_chain_too_long_to_read_in_full_never_falls_back(self):
		for suffix in (METHOD, WRITE):
			with self.subTest(suffix=suffix):
				urls, _out, _state = _call(suffix, [too_long_chain(), _ok()])
				self.assertEqual(urls, [NEW + suffix])

	def test_a_certificate_failure_wins_over_a_handshake_marker_in_the_same_chain(self):
		err = requests.exceptions.SSLError(_max_retry(u3.SSLError(_verify_error())))
		urls, _out, _state = _call(METHOD, [err, _ok()])
		self.assertEqual(urls, [NEW + METHOD])


class TestSharedChainWalker(FrappeTestCase):
	def test_request_maybe_delivered_reads_the_shared_walker(self):
		with patch.object(
			admin_client, "_exception_chain", return_value=([ConnectionRefusedError()], False)
		) as walker:
			self.assertFalse(admin_client._request_maybe_delivered(requests.ConnectionError("x")))
		walker.assert_called_once()

	def test_the_walker_reports_a_truncated_chain(self):
		nodes, truncated = admin_client._exception_chain(too_long_chain())
		self.assertEqual((len(nodes), truncated), (20, True))
		nodes, truncated = admin_client._exception_chain(dns_failure())
		self.assertFalse(truncated)


class TestStickyAfterFirstSuccess(FrappeTestCase):
	def test_after_the_first_success_no_failure_falls_back(self):
		for build in (
			dns_failure,
			tcp_refused,
			tcp_connect_timeout,
			sni_reset,
			reset_after_sni,
			sni_drop_timeout,
			proxy_refusal,
		):
			with self.subTest(build=build.__name__):
				urls, out, state = _call(METHOD, [build(), _ok()], flag="2026-12-01T10:00:00")
				self.assertEqual(urls, [NEW + METHOD])
				self.assertIsInstance(out, AdminUnreachableError)
				state.log.assert_not_called()

	def test_after_the_first_success_the_connect_timeout_is_the_callers(self):
		_urls, _out, state = _call(METHOD, [_ok()], flag="2026-12-01T10:00:00")
		self.assertEqual(state.timeouts, [5])

	def test_the_marker_is_not_written_again_after_a_success(self):
		_urls, _out, state = _call(METHOD, [_ok()], flag="2026-12-01T10:00:00")
		self.assertEqual(state.writes, 0)


class TestOnceADayLog(FrappeTestCase):
	def test_the_log_is_written_once_a_day(self):
		cache = MagicMock()
		cache.get_value.side_effect = [None, 1]
		with patch("frappe.cache", return_value=cache), patch("frappe.log_error") as log_error:
			admin_client._log_fallback_once(dns_failure())
			admin_client._log_fallback_once(dns_failure())
		self.assertEqual(log_error.call_count, 1)
		cache.set_value.assert_called_once()
		self.assertEqual(cache.set_value.call_args.kwargs["expires_in_sec"], 24 * 3600)

	def test_the_throttle_key_survives_the_watchdog_cache_clear(self):
		self.assertTrue(
			any(
				admin_client._FALLBACK_LOG_KEY.startswith(k)
				for k in frappe.get_hooks("persistent_cache_keys")
			)
		)


class TestStickyMarkerStorage(FrappeTestCase):
	"""The marker is a site_config key: no database, no migrate, no transaction."""

	def setUp(self):
		admin_client._new_name_ok_sites.clear()

	def tearDown(self):
		frappe.conf.pop(admin_client._ADMIN_API_OK_KEY, None)
		admin_client._new_name_ok_sites.clear()
		admin_client._marker_retry_after = 0.0

	def test_the_marker_is_written_to_the_file_not_the_database(self):
		frappe.conf.pop(admin_client._ADMIN_API_OK_KEY, None)
		with (
			patch.object(admin_client, "_write_new_name_ok_at") as write,
			patch.object(frappe.db, "set_single_value") as set_single,
			patch.object(frappe.db, "sql") as sql,
		):
			admin_client._record_new_name_ok()
		write.assert_called_once()
		self.assertRegex(write.call_args.args[0], r"^\d{4}-\d{2}-\d{2}T")
		set_single.assert_not_called()
		sql.assert_not_called()

	def test_a_set_marker_is_not_rewritten(self):
		frappe.conf[admin_client._ADMIN_API_OK_KEY] = "2026-12-01T10:00:00"
		with patch.object(admin_client, "_write_new_name_ok_at") as write:
			admin_client._record_new_name_ok()
		write.assert_not_called()

	def test_the_marker_survives_a_database_rollback(self):
		frappe.conf.pop(admin_client._ADMIN_API_OK_KEY, None)

		def fake_write(when):
			frappe.conf[admin_client._ADMIN_API_OK_KEY] = when  # what the real writer does last

		with patch.object(admin_client, "_write_new_name_ok_at", side_effect=fake_write):
			admin_client._record_new_name_ok()
		frappe.db.rollback()
		self.assertTrue(admin_client._marker_in_config())

	def test_the_real_write_lands_in_the_file_and_the_real_reader_sees_it(self):
		frappe.conf.pop(admin_client._ADMIN_API_OK_KEY, None)
		with tempfile.TemporaryDirectory() as tmp:
			path = os.path.join(tmp, "site_config.json")
			with open(path, "w") as f:
				json.dump({"db_name": "x"}, f)
			os.chmod(path, 0o640)
			with (
				patch("frappe.installer.get_site_config_path", return_value=path),
				patch("os.replace", wraps=os.replace) as replace,
			):
				self.assertFalse(admin_client._new_name_confirmed())
				admin_client._record_new_name_ok()
			with open(path) as f:
				stored = json.load(f)
			mode = os.stat(path).st_mode & 0o777
			leftovers = os.listdir(tmp)
		self.assertEqual(stored["db_name"], "x")
		self.assertRegex(stored[admin_client._ADMIN_API_OK_KEY], r"^\d{4}-\d{2}-\d{2}T")
		self.assertTrue(admin_client._new_name_confirmed())
		self.assertEqual(mode, 0o640, "the file mode is kept")
		self.assertEqual(replace.call_count, 1, "the file is replaced whole, not rewritten in place")
		self.assertEqual(leftovers, ["site_config.json"], "no temp file is left behind")

	def test_an_existing_marker_in_the_file_is_kept_not_overwritten(self):
		frappe.conf.pop(admin_client._ADMIN_API_OK_KEY, None)
		with tempfile.TemporaryDirectory() as tmp:
			path = os.path.join(tmp, "site_config.json")
			with open(path, "w") as f:
				json.dump({admin_client._ADMIN_API_OK_KEY: "2026-01-01T00:00:00"}, f)
			with patch("frappe.installer.get_site_config_path", return_value=path):
				admin_client._write_new_name_ok_at("2026-12-01T10:00:00")
			with open(path) as f:
				self.assertEqual(json.load(f)[admin_client._ADMIN_API_OK_KEY], "2026-01-01T00:00:00")

	def test_a_failed_replace_leaves_the_file_and_no_temp_file(self):
		frappe.conf.pop(admin_client._ADMIN_API_OK_KEY, None)
		with tempfile.TemporaryDirectory() as tmp:
			path = os.path.join(tmp, "site_config.json")
			with open(path, "w") as f:
				json.dump({"db_name": "x"}, f)
			with (
				patch("frappe.installer.get_site_config_path", return_value=path),
				patch("os.replace", side_effect=OSError("disk full")),
			):
				with self.assertRaises(OSError):
					admin_client._write_new_name_ok_at("2026-12-01T10:00:00")
			with open(path) as f:
				self.assertEqual(json.load(f), {"db_name": "x"})
			self.assertEqual(os.listdir(tmp), ["site_config.json"])

	def test_the_suite_block_drops_a_marker_write_onto_the_site_config(self):
		"""The suite's os.replace guard (jarvis/tests/__init__.py) protects the bench running the
		tests. Shown on a temp directory standing in for the site: if the guard were missing the
		file would be replaced here, never the real site's."""
		frappe.conf.pop(admin_client._ADMIN_API_OK_KEY, None)
		with tempfile.TemporaryDirectory() as site:
			os.mkdir(os.path.join(site, "locks"))
			path = os.path.join(site, "site_config.json")
			with open(path, "w") as f:
				f.write("{}")
			with patch.object(frappe.local, "site_path", site):
				admin_client._write_new_name_ok_at("2026-12-01T10:00:00")
			with open(path) as f:
				self.assertEqual(f.read(), "{}")
			self.assertEqual(sorted(os.listdir(site)), ["locks", "site_config.json"])

	def test_a_failed_write_still_closes_the_fallback_in_this_process(self):
		with _Marker(None):
			admin_client._marker_retry_after = 0.0
			self.addCleanup(setattr, admin_client, "_marker_retry_after", 0.0)
			with patch.object(admin_client, "_write_new_name_ok_at", side_effect=OSError("read-only")):
				first = _Post(_ok())
				with patch("requests.post", side_effect=first):
					admin_client._do_post(NEW + METHOD, {}, {}, 5, NEW)
				later = _Post(dns_failure(), _ok())
				with patch("requests.post", side_effect=later):
					with self.assertRaises(AdminUnreachableError):
						admin_client._do_post(NEW + METHOD, {}, {}, 5, NEW)
		self.assertEqual(later.urls, [NEW + METHOD], "no fallback after a success, marker or not")

	def test_the_write_is_retried_on_a_later_success_once_the_wait_is_over(self):
		self.addCleanup(setattr, admin_client, "_marker_retry_after", 0.0)
		frappe.conf.pop(admin_client._ADMIN_API_OK_KEY, None)
		with patch.object(admin_client, "_write_new_name_ok_at", side_effect=OSError("read-only")) as write:
			admin_client._marker_retry_after = 0.0
			admin_client._record_new_name_ok()
			admin_client._record_new_name_ok()  # inside the wait: no new attempt
			admin_client._marker_retry_after = 0.0  # the wait is over
			admin_client._record_new_name_ok()
		self.assertEqual(write.call_count, 2)
		self.assertTrue(admin_client._new_name_confirmed())

	def test_a_failed_write_is_not_retried_or_logged_on_every_call(self):
		frappe.conf.pop(admin_client._ADMIN_API_OK_KEY, None)
		self.addCleanup(setattr, admin_client, "_marker_retry_after", 0.0)
		admin_client._marker_retry_after = 0.0
		with patch.object(admin_client, "_write_new_name_ok_at", side_effect=OSError("read-only")) as write:
			admin_client._record_new_name_ok()
			admin_client._record_new_name_ok()
			admin_client._record_new_name_ok()
		self.assertEqual(write.call_count, 1)

	def test_reading_the_marker_touches_no_database(self):
		with patch.object(frappe.db, "sql") as sql, patch.object(frappe.db, "get_single_value") as get:
			admin_client._new_name_confirmed()
		sql.assert_not_called()
		get.assert_not_called()

	def test_a_blank_marker_is_not_confirmed(self):
		for blank in (None, "", "  "):
			with self.subTest(blank=blank):
				frappe.conf[admin_client._ADMIN_API_OK_KEY] = blank
				self.assertFalse(admin_client._new_name_confirmed())

	def test_a_storage_failure_never_breaks_the_call(self):
		frappe.conf.pop(admin_client._ADMIN_API_OK_KEY, None)
		self.addCleanup(setattr, admin_client, "_marker_retry_after", 0.0)
		admin_client._marker_retry_after = 0.0
		with patch.object(admin_client, "_write_new_name_ok_at", side_effect=OSError("read-only")):
			admin_client._record_new_name_ok()

	def test_no_settings_field_is_added(self):
		root = Path(frappe.get_app_path("jarvis"))
		doctype = (root / "jarvis/doctype/jarvis_settings/jarvis_settings.json").read_text()
		self.assertNotIn("admin_api_new_name_ok_at", doctype)


class TestIdempotentAllowlist(FrappeTestCase):
	def test_every_allowlisted_name_is_a_real_admin_method_used_here(self):
		source = Path(admin_client.__file__).read_text()
		for name in admin_client._IDEMPOTENT_ADMIN_METHODS:
			with self.subTest(name=name):
				self.assertRegex(source, rf'_m\("[\w.]*\.{name}"\)')

	def test_the_decision_reads_the_last_dotted_segment(self):
		self.assertTrue(admin_client._is_idempotent_admin_call(NEW + METHOD))
		self.assertFalse(admin_client._is_idempotent_admin_call(NEW + WRITE))


class TestOtherTransportPaths(FrappeTestCase):
	"""The OAuth token request and the raw (media) call share the same base and fallback."""

	def _token(self, grant, failures):
		post = _Post(*failures, _ok(200, {"access_token": "t"}))
		with (
			_Marker(None),
			patch.dict(frappe.conf, {}, clear=False),
			patch("requests.post", side_effect=post),
		):
			_clean_conf({})
			token, _ = admin_client._oauth_token_request(NEW, grant)
		return post.urls, token

	def test_the_password_grant_falls_back_on_a_timeout(self):
		urls, token = self._token({"grant_type": "password"}, [sni_drop_timeout()])
		self.assertEqual(urls, [NEW + admin_client._OAUTH_TOKEN_PATH, OLD + admin_client._OAUTH_TOKEN_PATH])
		self.assertEqual(token, {"access_token": "t"})

	def test_the_refresh_grant_does_not_retry_on_a_timeout(self):
		urls, token = self._token({"grant_type": "refresh_token"}, [sni_drop_timeout()])
		self.assertEqual(urls, [NEW + admin_client._OAUTH_TOKEN_PATH])
		self.assertIsNone(token)

	def test_the_refresh_grant_still_falls_back_when_nothing_was_sent(self):
		urls, token = self._token({"grant_type": "refresh_token"}, [dns_failure()])
		self.assertEqual(len(urls), 2)
		self.assertEqual(token, {"access_token": "t"})

	def test_the_raw_call_uses_the_api_base_and_falls_back(self):
		post = _Post(dns_failure(), _ok(200))
		settings = MagicMock()
		settings.jarvis_admin_url = ""
		settings.jarvis_admin_customer_email = ""
		settings.get_password.return_value = "k"
		with (
			_Marker(None),
			patch("frappe.get_single", return_value=settings),
			patch("requests.post", side_effect=post),
			patch.object(admin_client.site_pin, "assert_not_copy"),
			patch.object(admin_client, "_admin_access_token", return_value=None),
			patch.object(admin_client, "_raise_for_admin_raw", side_effect=lambda r: r),
		):
			_clean_conf({})
			admin_client._authenticated_raw("/api/method/x.y.get_invoice_pdf", {}, timeout_s=5)
		path = "/api/method/x.y.get_invoice_pdf"
		self.assertEqual(post.urls, [NEW + path, OLD + path])

	def test_the_raw_call_is_idempotent_so_a_read_timeout_falls_back(self):
		post = _Post(sni_drop_timeout(), _ok(200))
		settings = MagicMock()
		settings.jarvis_admin_url = ""
		settings.jarvis_admin_customer_email = ""
		settings.get_password.return_value = "k"
		with (
			_Marker(None),
			patch("frappe.get_single", return_value=settings),
			patch("requests.post", side_effect=post),
			patch.object(admin_client.site_pin, "assert_not_copy"),
			patch.object(admin_client, "_admin_access_token", return_value=None),
			patch.object(admin_client, "_raise_for_admin_raw", side_effect=lambda r: r),
		):
			_clean_conf({})
			admin_client._authenticated_raw("/api/method/x.y.get_invoice_pdf", {}, timeout_s=5)
		self.assertEqual(len(post.urls), 2)
