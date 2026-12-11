"""Tenant error capture: scrubbing, fingerprinting, the report endpoint, the
jarvis-only Error Log reader, and the self-gating push."""

from __future__ import annotations

import contextlib
import json
import time
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis import api_errors, error_push

# NB: self-hosted mode was removed (commit 9f8d984a deleted ``jarvis/selfhost.py``),
# so error_push no longer imports it and push_error_rollup gates only on
# ``_admin_configured()``. ``test_pushes_when_admin_configured`` drives the real
# entry point - the earlier push tests only exercise ``_do_push``, which is how a
# stale ``import jarvis.selfhost`` shipped a silently-dead push job with green tests.

DT = api_errors.DT
USER = "apierr-user@example.com"


@contextlib.contextmanager
def _as(user: str):
	orig = frappe.session.user
	frappe.set_user(user)
	try:
		yield
	finally:
		frappe.set_user(orig)


class ApiErrorsBase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("User", USER):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": USER,
					"first_name": "apierr",
					"send_welcome_email": 0,
					"user_type": "System User",
				}
			).insert(ignore_permissions=True)

	def setUp(self):
		super().setUp()
		frappe.db.delete(DT)
		frappe.db.commit()

	def tearDown(self):
		frappe.db.delete(DT)
		frappe.db.commit()
		super().tearDown()


# --------------------------------------------------------------------------- #
# Scrubbing
# --------------------------------------------------------------------------- #
class TestScrub(ApiErrorsBase):
	def test_redacts_data_keeps_taxonomy(self):
		text = (
			"PermissionDeniedError: user other@corp.com cannot read invoice 'ACME Corp Pvt Ltd' "
			"balance 42.50 token=sk-abcdef1234567890abcdef hash 0123456789abcdef0123456789abcdef"
		)
		out = api_errors._scrub_error_text(text, keep_email=USER)
		# taxonomy / structure survives
		self.assertIn("PermissionDeniedError", out)
		# values are gone
		self.assertNotIn("other@corp.com", out)
		self.assertNotIn("42.50", out)
		self.assertNotIn("sk-abcdef1234567890abcdef", out)
		self.assertNotIn("0123456789abcdef0123456789abcdef", out)
		# a short, alphabetic *quoted* entity name is gone too (the old length/
		# digit heuristic left these behind)
		self.assertNotIn("ACME", out)

	def test_removes_bare_unquoted_entity_names(self):
		# The blocking finding: ERP messages interpolate entity names bare
		# (frappe.throw(_("...{0}...").format(name))), so they are neither quoted
		# nor numeric and no value regex catches them. A capitalised multi-word run
		# must be redacted.
		for text, leaked in (
			("Could not find Customer: 'Tata Steel Ltd'", "Tata Steel"),
			("Employee Priya Sharma has base salary 85000", "Priya Sharma"),
			("Item Titanium Rod not available for Supplier Reliance Industries", "Reliance Industries"),
			('customer_name "Bharat Petroleum"', "Bharat Petroleum"),
		):
			out = api_errors._scrub_error_text(text)
			self.assertNotIn(leaked, out, f"entity name leaked: {out!r}")
		# a single-token CamelCase exception class is NOT a run, so it survives
		self.assertIn("ValidationError", api_errors._scrub_error_text("ValidationError: rejected"))

	def test_redacts_id_shaped_tokens(self):
		# Fixed-width UPPERCASE alphanumeric IDs (GSTIN/PAN/serials) are ERP
		# identifiers, not taxonomy - they must not ride along.
		out = api_errors._scrub_error_text("filing for GSTIN 27AAPFU0939F1ZV was rejected")
		self.assertNotIn("27AAPFU0939F1ZV", out)
		# a pure-letter token (an exception class) has no digit and survives
		self.assertIn("PermissionDeniedError", api_errors._scrub_error_text("PermissionDeniedError: no"))
		# a CamelCase class name that HAPPENS to carry a digit has a lowercase run,
		# so it is not ID-shaped and survives (R2 - taxonomy must not be eaten).
		for cls in ("OAuth2Error", "Base64DecodeError", "Http404Error", "S3UploadError"):
			self.assertIn(cls, api_errors._scrub_error_text(f"raised {cls} in handler"), cls)

	def test_keeps_the_reporting_users_own_email(self):
		out = api_errors._scrub_error_text(f"failed for {USER}", keep_email=USER)
		self.assertIn(USER, out)

	def test_empty_is_safe(self):
		self.assertEqual(api_errors._scrub_error_text(None), "")

	def test_json_keys_stay_legible_values_redacted(self):
		# #745: a payment_transition telemetry record must scrub to legible keys -
		# only the values become [VAL]. All-string values so the comparison is exact
		# (a bare int would survive _NUMBER_RE untouched and break the equality).
		payload = {
			"event": "payment.captured",
			"from": "pending",
			"to": "paid",
			"code": "200",
			"provider": "razorpay",
			"generation": "gen-1",
			"elapsed_bucket": "0-5s",
			"source": "webhook",
		}
		out = api_errors._scrub_error_text(json.dumps(payload))
		expected = json.dumps({k: "[VAL]" for k in payload})
		self.assertEqual(out, expected)
		# every value is actually gone
		for v in payload.values():
			self.assertNotIn(v, out)

	def test_value_that_looks_like_a_key_is_still_redacted(self):
		# A quoted VALUE that happens to spell a plausible key name (here the
		# string "provider" used as a value, not a key) must still be redacted -
		# position, not content, decides.
		out = api_errors._scrub_error_text(json.dumps({"note": "provider"}))
		self.assertEqual(out, '{"note": "[VAL]"}')
		self.assertNotIn('"provider"', out)

	def test_non_json_quoted_string_still_redacted(self):
		# No regression on the original PII guarantee: outside JSON there is no
		# key position at all, so every quoted literal is redacted as before -
		# including one immediately followed by a colon in ordinary prose (the
		# naive "redact unless followed by ':'" fix would leak this).
		out = api_errors._scrub_error_text("Item 'widget': not found")
		self.assertNotIn("widget", out)
		self.assertIn("[VAL]", out)

	def test_nested_objects_keep_keys_legible(self):
		payload = {"outer": {"inner": "secret-value", "sibling": "another"}}
		out = api_errors._scrub_error_text(json.dumps(payload))
		expected = json.dumps({"outer": {"inner": "[VAL]", "sibling": "[VAL]"}})
		self.assertEqual(out, expected)


# --------------------------------------------------------------------------- #
# Fingerprint
# --------------------------------------------------------------------------- #
class TestFingerprint(ApiErrorsBase):
	def test_digits_normalized_so_similar_errors_group(self):
		a = api_errors._fingerprint("run_error", "RunError", "42 units missing", "spa_chat")
		b = api_errors._fingerprint("run_error", "RunError", "7 units missing", "spa_chat")
		self.assertEqual(a, b)

	def test_different_class_or_surface_splits(self):
		a = api_errors._fingerprint("run_error", "RunError", "boom", "spa_chat")
		b = api_errors._fingerprint("run_error", "RunError", "boom", "onboarding")
		self.assertNotEqual(a, b)


# --------------------------------------------------------------------------- #
# report_client_errors
# --------------------------------------------------------------------------- #
class TestReportEndpoint(ApiErrorsBase):
	def test_inserts_and_dedupes(self):
		# Messages differing only by digits normalize to one fingerprint (the same
		# error recurring with a different number), so they fold into one row.
		row = {
			"surface": "spa_chat",
			"error_code": "export_failed",
			"error_class": "ExportError",
			"message": "the export failed after 3 tries",
			"route": "/c/abc?x=1",
		}
		with _as(USER):
			r1 = api_errors.report_client_errors([row])
			r2 = api_errors.report_client_errors([dict(row, message="the export failed after 8 tries")])
		self.assertEqual(r1["accepted"], 1)
		self.assertEqual(r2["accepted"], 1)
		rows = frappe.get_all(DT, filters={"user": USER}, fields=["name", "count", "route", "message"])
		self.assertEqual(len(rows), 1, "same fingerprint must fold into one row")
		self.assertEqual(rows[0].count, 2)
		self.assertEqual(rows[0].route, "/c/abc", "query string stripped")
		self.assertIn("8 tries", rows[0].message, "the newest sample overwrites")

	def test_fingerprint_groups_by_scrubbed_message(self):
		# Different entity names in the SAME error shape scrub to the same text
		# ("Missing [NAME]") and MUST fold into one group - otherwise one bug across
		# N customers becomes N rows at count=1 (R1). Grouping keys on the scrubbed
		# message; _SCRUB_VERSION makes a future scrubber change a deliberate re-key.
		with _as(USER):
			api_errors.report_client_errors(
				[{"surface": "spa", "error_code": "e", "message": "Missing Tata Steel Ltd"}]
			)
			api_errors.report_client_errors(
				[{"surface": "spa", "error_code": "e", "message": "Missing Reliance Industries"}]
			)
		rows = frappe.get_all(DT, filters={"user": USER}, fields=["count", "message"])
		self.assertEqual(len(rows), 1, "same error shape, different names -> one group")
		self.assertEqual(rows[0].count, 2, "occurrences accumulate")
		# ...and the stored copy is scrubbed (the names never land on disk).
		self.assertNotIn("Tata Steel", rows[0].message)
		self.assertNotIn("Reliance Industries", rows[0].message)

	def test_different_word_is_a_different_group(self):
		with _as(USER):
			api_errors.report_client_errors([{"surface": "spa", "error_code": "e", "message": "disk full"}])
			api_errors.report_client_errors(
				[{"surface": "spa", "error_code": "e", "message": "network down"}]
			)
		self.assertEqual(frappe.db.count(DT, {"user": USER}), 2)

	def test_scrubs_before_store(self):
		with _as(USER):
			api_errors.report_client_errors(
				[{"surface": "spa_chat", "error_code": "x", "message": "amount 99.99 for other@corp.com"}]
			)
		msg = frappe.get_all(DT, filters={"user": USER}, pluck="message")[0]
		self.assertNotIn("99.99", msg)
		self.assertNotIn("other@corp.com", msg)

	def test_guest_refused(self):
		with _as("Guest"), self.assertRaises(frappe.AuthenticationError):
			api_errors.report_client_errors([{"message": "x"}])

	def test_json_string_body_accepted(self):
		with _as(USER):
			r = api_errors.report_client_errors('[{"surface":"pwa","error_code":"c","message":"m"}]')
		self.assertEqual(r["accepted"], 1)

	def test_bad_rows_do_not_sink_the_batch(self):
		with _as(USER):
			r = api_errors.report_client_errors([None, "nope", {"surface": "spa", "message": "ok"}])
		self.assertEqual(r["accepted"], 1)

	def test_drops_non_jarvis_origin_desk_error(self):
		# A stray ERPNext Desk error (positive non-jarvis asset marker in the raw
		# stack, no jarvis marker) is filtered server-side, not stored/forwarded.
		with _as(USER):
			r = api_errors.report_client_errors(
				[
					{
						"surface": "desk",
						"error_code": "uncaught",
						"message": "boom",
						"stack": "at handler (/assets/erpnext/js/erpnext.bundle.js:1:2)",
					}
				]
			)
		self.assertEqual(r["accepted"], 0)
		self.assertEqual(frappe.db.count(DT, {"user": USER}), 0)

	def test_keeps_jarvis_origin_desk_error(self):
		# Same shape, but the stack points at a jarvis asset -> kept.
		with _as(USER):
			r = api_errors.report_client_errors(
				[
					{
						"surface": "desk",
						"error_code": "uncaught",
						"message": "boom",
						"stack": "at handler (/assets/jarvis/js/jarvis_widget.bundle.js:1:2)",
					}
				]
			)
		self.assertEqual(r["accepted"], 1)
		self.assertEqual(frappe.db.count(DT, {"user": USER}), 1)

	def test_rate_limit_throttles_past_the_cap(self):
		# The endpoint short-circuits the limiter under frappe.flags.in_test, so
		# exercise the bucket directly with the flag flipped off. The clock is
		# FROZEN so the calendar-minute bucket cannot roll mid-loop (otherwise the
		# (N+1)th call would land in a fresh bucket and spuriously pass).
		probe = "ratelimit-probe@example.com"
		frozen = 1_800_000_000  # fixed epoch
		bucket = frozen // 60
		# incrby uses the raw redis key, site-prefixed; clear with delete().
		key = f"{frappe.local.site}:jarvis.client_error_report.{probe}.{bucket}"
		frappe.cache.delete(key)
		orig = frappe.flags.in_test
		frappe.flags.in_test = False
		try:
			with patch("jarvis.api_errors.time.time", return_value=frozen):
				for _ in range(api_errors.REPORT_RATE_PER_MIN):
					self.assertFalse(api_errors._over_report_rate_limit(probe))
				self.assertTrue(api_errors._over_report_rate_limit(probe), "the (N+1)th call is throttled")
		finally:
			frappe.flags.in_test = orig
			frappe.cache.delete(key)


# --------------------------------------------------------------------------- #
# Error Log reader — jarvis-only
# --------------------------------------------------------------------------- #
class TestErrorLogReader(ApiErrorsBase):
	def test_is_jarvis_error(self):
		self.assertTrue(api_errors.is_jarvis_error("jarvis.chat.api.send_message", ""))
		self.assertTrue(api_errors.is_jarvis_error("", 'File "/x/apps/jarvis/jarvis/api.py", line 3, in f'))
		self.assertFalse(api_errors.is_jarvis_error("erpnext.stock.get_stock", ""))
		self.assertFalse(api_errors.is_jarvis_error("frappe.model.document.save", "no app path"))

	def test_collect_filters_to_jarvis_and_advances_watermark(self):
		# Pinned like the tests below: since=None scans oldest-first, so on a used
		# site the two fresh rows fall outside the limit window.
		since = str(frappe.utils.now_datetime())
		jtb = (
			"Traceback (most recent call last):\n"
			'  File "/home/x/apps/jarvis/jarvis/chat/api.py", line 10, in send_message\n'
			"    boom()\n"
			"ValueError: bad thing 4242"
		)
		etb = (
			"Traceback (most recent call last):\n"
			'  File "/home/x/apps/erpnext/erpnext/stock/x.py", line 5, in get\n'
			"    boom()\n"
			"KeyError: nope"
		)
		j = frappe.get_doc({"doctype": "Error Log", "method": "jarvis.chat.api.send_message", "error": jtb})
		j.insert(ignore_permissions=True)
		# Written without hooks, as by ERPNext code with no jarvis frame on the
		# stack: inserted from here, the origin tag would rightly name this test.
		e = frappe.get_doc({"doctype": "Error Log", "method": "erpnext.stock.x.get", "error": etb})
		e.set_new_name()
		e.db_insert()
		frappe.db.commit()

		self.addCleanup(frappe.delete_doc, "Error Log", j.name, force=True, ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "Error Log", e.name, force=True, ignore_permissions=True)

		result = api_errors.collect_error_log(since=since, limit=500)
		classes = [r["error_class"] for r in result["rows"]]
		self.assertIn("ValueError", classes)
		self.assertNotIn("KeyError", classes, "an ERPNext exception must never be forwarded")
		# a forwarded jarvis row is scrubbed (the digits in the message are gone)
		vrow = next(r for r in result["rows"] if r["error_class"] == "ValueError")
		self.assertNotIn("4242", vrow["message"])
		self.assertEqual(vrow["kind"], "exception")
		self.assertIsNotNone(result["watermark"])

	# -- C1: user_ref from Error Log.owner (code-level exceptions) ---------- #
	def test_user_ref_unit(self):
		self.assertEqual(api_errors._error_log_user_ref(USER), USER)
		self.assertEqual(api_errors._error_log_user_ref("Administrator"), "")
		self.assertEqual(api_errors._error_log_user_ref("Guest"), "")
		self.assertEqual(api_errors._error_log_user_ref(None), "")
		self.assertEqual(api_errors._error_log_user_ref(""), "")

	def test_collect_error_log_sets_user_ref_from_real_owner(self):
		# `since` pinned to just before the insert (not None): on a live-used
		# site collect_error_log(since=None) scans oldest-first and a fresh row
		# can fall outside the `limit` window, same trap the neighbouring
		# jarvis-origin test above doesn't yet guard against.
		since = str(frappe.utils.now_datetime())
		tb = (
			"Traceback (most recent call last):\n"
			'  File "/home/x/apps/jarvis/jarvis/chat/api.py", line 1, in f\n'
			"    boom()\n"
			"ValueError: real owner boom"
		)
		with _as(USER):
			doc = frappe.get_doc({"doctype": "Error Log", "method": "jarvis.chat.api.f", "error": tb})
			doc.insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "Error Log", doc.name, force=True, ignore_permissions=True)
		frappe.db.commit()
		result = api_errors.collect_error_log(since=since, limit=500)
		row = next(r for r in result["rows"] if "real owner boom" in r["stack"])
		self.assertEqual(row["user_ref"], USER)

	def test_collect_error_log_blanks_user_ref_for_administrator_owner(self):
		since = str(frappe.utils.now_datetime())
		tb = (
			"Traceback (most recent call last):\n"
			'  File "/home/x/apps/jarvis/jarvis/chat/api.py", line 2, in g\n'
			"    boom()\n"
			"TypeError: admin owner boom"
		)
		# No _as() wrapper: the test runner's session user (Administrator) is
		# stamped as owner, which must NOT be forwarded as a per-user attribution.
		doc = frappe.get_doc({"doctype": "Error Log", "method": "jarvis.chat.api.g", "error": tb})
		doc.insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "Error Log", doc.name, force=True, ignore_permissions=True)
		frappe.db.commit()
		result = api_errors.collect_error_log(since=since, limit=500)
		row = next(r for r in result["rows"] if "admin owner boom" in r["stack"])
		self.assertEqual(row["user_ref"], "")


def _stored_traceback(rel_path: str, func: str = "boom", exc: str = "ValueError('bad 4242')") -> str:
	"""A traceback exactly as Frappe stores it in Error Log: raised from code whose
	file sits at ``<bench>/<rel_path>``, captured with ``frappe.get_traceback()``,
	which strips the bench path. Every hand-written absolute path above passed
	while real tracebacks (``File "apps/jarvis/..."``) were all dropped."""
	from frappe.utils import get_bench_path

	# The raise AND the except both live in the compiled file, so the traceback
	# holds only its frames - not this test's, which sits under apps/jarvis/ in
	# CI and would make every traceback look like a jarvis one.
	src = (
		f"def {func}():\n    raise {exc}\n"
		f"def _catch():\n    try:\n        {func}()\n    except Exception:\n        return frappe.get_traceback()\n"
	)
	scope: dict = {"frappe": frappe}
	exec(compile(src, f"{get_bench_path()}/{rel_path}", "exec"), scope)
	return scope["_catch"]()


class TestRealTracebacks(ApiErrorsBase):
	"""Regression: the Error Log lane must read tracebacks the way Frappe writes them."""

	def test_stored_traceback_has_a_relative_path(self):
		tb = _stored_traceback("apps/jarvis/jarvis/chat/api.py")
		self.assertIn('File "apps/jarvis/jarvis/chat/api.py"', tb)

	def test_a_jarvis_error_is_recognised(self):
		tb = _stored_traceback("apps/jarvis/jarvis/chat/api.py")
		self.assertTrue(api_errors.is_jarvis_error("pump.make_mux", tb))

	def test_other_apps_are_not(self):
		for path in (
			"apps/erpnext/erpnext/stock/utils.py",
			"apps/frappe/frappe/model/document.py",
			"apps/jarvis_admin/jarvis_admin/api.py",
			"apps/jarvis_partner/jarvis_partner/builder.py",
		):
			self.assertFalse(api_errors.is_jarvis_error("x", _stored_traceback(path)), path)

	def test_frames_group_errors_by_where_they_happen(self):
		a = api_errors._parse_traceback(_stored_traceback("apps/jarvis/jarvis/chat/api.py", "send"))
		b = api_errors._parse_traceback(_stored_traceback("apps/jarvis/jarvis/chat/pump.py", "make_mux"))
		self.assertEqual(a[0], "ValueError")
		self.assertEqual(a[2], ["jarvis/chat/api.py:_catch", "jarvis/chat/api.py:send"])
		self.assertEqual(b[2], ["jarvis/chat/pump.py:_catch", "jarvis/chat/pump.py:make_mux"])
		self.assertNotEqual(
			api_errors._traceback_fingerprint(a[0], a[2]), api_errors._traceback_fingerprint(b[0], b[2])
		)

	def test_the_reporters_own_failures_stay_local(self):
		for rel in (
			"error_push.py",
			"api_errors.py",
			"chat/heartbeat.py",
			"admin_client.py",
			"chat/usage_push.py",
		):
			tb = _stored_traceback(f"apps/jarvis/jarvis/{rel}")
			self.assertFalse(api_errors.is_jarvis_error("jarvis errors: rollup push failed", tb), rel)

	def test_collect_forwards_a_stored_jarvis_error(self):
		since = str(frappe.utils.now_datetime())
		tb = _stored_traceback("apps/jarvis/jarvis/chat/pump.py", "make_mux", "RuntimeError('relay gone')")
		doc = frappe.get_doc({"doctype": "Error Log", "method": "pump.make_mux", "error": tb})
		# db_insert skips the before_insert tag hook, so only the real traceback can
		# make this row jarvis's (inserted from here, the hook would rescue it).
		doc.set_new_name()
		doc.db_insert()
		self.addCleanup(frappe.delete_doc, "Error Log", doc.name, force=True, ignore_permissions=True)
		frappe.db.commit()
		rows = api_errors.collect_error_log(since=since, limit=500)["rows"]
		row = next(r for r in rows if r["error_class"] == "RuntimeError")
		self.assertEqual(row["kind"], "exception")


def _long_traceback(*, with_variables: bool, secrets: bool = False, pad: int = 0) -> str:
	"""A Frappe request traceback whose outer frames alone overflow MAX_STACK: the
	shape of the production rows whose raising frame was cut off."""
	head = "Traceback with variables" if with_variables else "Traceback"
	lines = [f"{head} (most recent call last):"]
	outer = [("apps/frappe/frappe/app.py", "application"), ("apps/frappe/frappe/api/v1.py", "handle")]
	outer += [(f"apps/frappe/frappe/handler_{i}.py", f"execute_cmd_{i}") for i in range(30)]
	outer += [
		("apps/jarvis/jarvis/api.py", "call_tool"),
		("apps/jarvis/jarvis/chat/apply.py", "apply_action"),
	]
	for n, (path, func) in enumerate(outer, 1):
		lines.append(f'  File "{path}", line {n}, in {func}')
		lines.append(f"    result = {func}(args)")
		if n == 1 and pad:
			lines += ["    x"] * pad  # pushes the text past the scrubber's window
		if with_variables:
			lines += [f"      local_{k} = 'some outer local value {k}'" for k in range(6)]
	if secrets:
		# The last frame: values a scrubber must never let through.
		if with_variables:
			lines += ["      password = hunter2", "      contact = a@b.com"]
		lines.append("ValueError: login failed password=hunter2 for a@b.com")
	else:
		lines.append("TypeError: unsupported operand type(s) for +: 'int' and 'NoneType'")
	return "\n".join(lines)


def _real_traceback_with_variables() -> str:
	"""Frappe's own "Traceback with variables" (developer mode): 4-space source lines,
	6-space variable lines, a ``builtins.TypeError:`` exception line."""

	def leaf(customer_note, n):
		contact = "a@b.com"  # noqa: F841 - a local the format would print
		return n + None

	def step(depth, payload):
		if depth == 0:
			return leaf("deliver to the back door", 1)
		return step(depth - 1, payload)

	try:
		step(30, "outer payload " * 10)
	except TypeError:
		with patch.dict(frappe.conf, {"developer_mode": 1}):
			return frappe.get_traceback(with_context=True)


class TestStackTail(ApiErrorsBase):
	"""Production: 57 of 169 pushed stacks sat at the 2,000-character cap with only the
	outer request frames in them, so the raising frame and the exception line never
	left the bench. A long Python traceback keeps its head and its tail."""

	def _row(self, tb: str) -> dict:
		return api_errors._error_log_row(frappe._dict(error=tb, method="call_tool", owner="Administrator"))

	def test_the_failing_frame_and_exception_line_survive(self):
		for with_variables in (False, True):
			with self.subTest(with_variables=with_variables):
				tb = _long_traceback(with_variables=with_variables)
				self.assertGreater(len(tb), api_errors.MAX_STACK)
				stack = self._row(tb)["stack"]
				self.assertLessEqual(len(stack), api_errors.MAX_STACK)
				self.assertIn("in apply_action", stack)
				self.assertIn("in call_tool", stack)
				self.assertIn("TypeError: unsupported operand", stack)
				self.assertIn("in application", stack, "the head is kept too")
				self.assertRegex(stack, r"\n\.\.\. \[\d+ chars cut\] \.\.\.\n")

	def test_only_the_last_two_frames_keep_variable_names_and_no_frame_keeps_values(self):
		tb = _long_traceback(with_variables=True)
		kept = api_errors._drop_frame_variables(tb)
		self.assertEqual(kept.count("      local_0 = ...\n"), 2)
		self.assertNotIn("some outer local value", kept)
		self.assertTrue(kept.endswith("TypeError: unsupported operand type(s) for +: 'int' and 'NoneType'"))
		self.assertIn("    result = execute_cmd_0(args)", kept, "source lines stay")
		self.assertEqual(
			api_errors._drop_frame_variables(_long_traceback(with_variables=False)),
			_long_traceback(with_variables=False),
		)

	def test_the_fingerprint_does_not_move(self):
		# sha1("TypeError\njarvis/api.py:call_tool\njarvis/chat/apply.py:apply_action"), the
		# value the reporter gave this traceback before the stack was cut differently.
		expected = "9d11c27282001da67448b6f68e2541a9d74aac4e"
		for with_variables in (False, True):
			with self.subTest(with_variables=with_variables):
				self.assertEqual(
					self._row(_long_traceback(with_variables=with_variables))["fingerprint"], expected
				)

	def test_secrets_in_the_last_frame_are_redacted(self):
		for pad in (0, 5000):
			for with_variables in (False, True):
				with self.subTest(pad=pad, with_variables=with_variables):
					tb = _long_traceback(with_variables=with_variables, secrets=True, pad=pad)
					if pad:
						self.assertGreater(len(tb), api_errors._SCRUB_MAX_CHARS)
					else:
						self.assertLess(len(tb), api_errors._SCRUB_MAX_CHARS)
					stack = self._row(tb)["stack"]
					self.assertIn("ValueError: login failed", stack)
					self.assertIn("in apply_action", stack)
					self.assertNotIn("hunter2", stack)
					self.assertNotIn("a@b.com", stack)
					if with_variables:
						# The name survives (the scrubber's key=value rule then marks it).
						self.assertIn("      password", stack)
						self.assertIn("      contact = ...", stack)

	def test_frappes_real_traceback_with_variables(self):
		tb = _real_traceback_with_variables()
		self.assertRegex(tb, r"^Traceback with variables \(most recent call last\):")
		self.assertIn("\n      customer_note = ", tb)
		self.assertGreater(len(tb), api_errors.MAX_STACK)
		stack = api_errors._stack_for_push(tb)
		self.assertLessEqual(len(stack), api_errors.MAX_STACK)
		self.assertIn("in leaf", stack)
		self.assertIn("    return n + None", stack)
		self.assertIn("builtins.TypeError: unsupported operand", stack)
		self.assertIn("      contact = ...", stack)
		self.assertNotIn("a@b.com", stack)
		self.assertNotIn("back door", stack)
		self.assertNotIn("outer payload", stack)

	def test_a_tagged_traceback_with_variables_is_read_as_a_traceback(self):
		tb = _long_traceback(with_variables=True)
		text = tb + '\n\nLogged from:\n  File "apps/jarvis/jarvis/chat/apply.py", line 9, in apply_action\n'
		row = self._row(text)
		self.assertEqual(row["error_class"], "TypeError")
		self.assertTrue(row["stack"].startswith("Logged from:"))
		self.assertIn("TypeError: unsupported operand", row["stack"])

	def test_a_traceback_past_the_scrubber_window_still_keeps_its_tail(self):
		tb = _long_traceback(with_variables=False, pad=5000)
		self.assertGreater(len(tb), api_errors._SCRUB_MAX_CHARS)
		stack = self._row(tb)["stack"]
		self.assertLessEqual(len(stack), api_errors.MAX_STACK)
		self.assertIn("in apply_action", stack)
		self.assertIn("TypeError: unsupported operand", stack)

	def test_a_browser_stack_keeps_its_head(self):
		js = "TypeError: x is undefined\n" + "".join(f"    at fn{i} (app.js:1:{i})\n" for i in range(400))
		self.assertEqual(
			api_errors._stack_for_push(js), api_errors._scrub_error_text(js)[: api_errors.MAX_STACK]
		)

	def test_a_tagged_traceback_keeps_its_tag(self):
		tb = _long_traceback(with_variables=False)
		text = tb + '\n\nLogged from:\n  File "apps/jarvis/jarvis/chat/apply.py", line 9, in apply_action\n'
		stack = self._row(text)["stack"]
		self.assertTrue(stack.startswith("Logged from:"))
		self.assertIn("TypeError: unsupported operand", stack)


# --------------------------------------------------------------------------- #
# Push job — self-gating + never-raise
# --------------------------------------------------------------------------- #
class TestPushSelfGates(ApiErrorsBase):
	# push_error_rollup gates only on _admin_configured() now (self-hosted mode
	# removed). Patch only the importable error_push / admin_client seams.
	def test_pushes_when_admin_configured(self):
		# Regression: the real */5 entry point must REACH the push when admin is
		# configured. A stale `from jarvis import selfhost` (module deleted in
		# 9f8d984a) made every tick raise ModuleNotFoundError, swallowed by the
		# never-raise guard, so tenant errors were silently never forwarded - and
		# the suite stayed green because the other push tests drive _do_push
		# directly and never push_error_rollup itself.
		with (
			patch.object(error_push, "_admin_configured", return_value=True),
			patch.object(error_push, "_do_push") as do_push,
			patch.object(error_push, "_log_push_failure_throttled") as logged,
		):
			error_push.push_error_rollup()
		do_push.assert_called_once()
		logged.assert_not_called()  # no swallowed import/other error

	def test_skips_when_admin_unconfigured(self):
		from jarvis import admin_client

		with (
			patch.object(error_push, "_admin_configured", return_value=False),
			patch.object(admin_client, "push_error_rollup") as push,
		):
			error_push.push_error_rollup()
		push.assert_not_called()

	def test_never_raises(self):
		# Any exception in the push path must be swallowed, not propagated. Force
		# one via the importable _admin_configured seam.
		with patch.object(error_push, "_admin_configured", side_effect=RuntimeError("boom")):
			error_push.push_error_rollup()


# --------------------------------------------------------------------------- #
# Push job — claim / confirm / revert (occurrences never lost, outage safe)
# --------------------------------------------------------------------------- #
class TestPushClaimConfirm(ApiErrorsBase):
	def _seed(self, message="boom"):
		with _as(USER):
			api_errors.report_client_errors([{"surface": "spa", "error_code": "e", "message": message}])

	def _run_do_push(self, push_impl):
		"""Drive the claim/confirm/revert core directly with the admin push replaced
		by ``push_impl``. Goes through ``_do_push`` (not ``push_error_rollup``) to
		isolate the claim/confirm/revert logic; the entry-point gate is covered by
		TestPushSelfGates. ``admin_client`` imports cleanly."""
		from jarvis import admin_client

		with patch.object(admin_client, "push_error_rollup", push_impl):
			error_push._do_push()

	def test_success_marks_pushed(self):
		self._seed()
		push = Mock()
		self._run_do_push(push)
		push.assert_called_once()
		self.assertEqual(frappe.db.count(DT, {"user": USER, "pushed": 0}), 0, "claimed + sent")
		self.assertEqual(frappe.db.count(DT, {"user": USER, "pushed": 1}), 1)

	def test_failed_push_reverts_claim(self):
		from jarvis.exceptions import AdminUnreachableError

		self._seed()
		# _do_push reverts the claim, then re-raises for push_error_rollup to
		# classify (silent for transient admin errors). We assert both here.
		with self.assertRaises(AdminUnreachableError):
			self._run_do_push(Mock(side_effect=AdminUnreachableError("down")))
		self.assertEqual(frappe.db.count(DT, {"user": USER, "pushed": 0}), 1)
		self.assertEqual(frappe.db.count(DT, {"user": USER, "pushed": 1}), 0)

	def test_occurrence_arriving_after_claim_is_not_lost(self):
		self._seed("window boom")

		def _during_push(errors, **kw):
			# Same error reported again mid-flight: it must land in a FRESH pushed=0
			# row (it can't fold into the already-claimed one), so its count lives.
			with _as(USER):
				api_errors.report_client_errors(
					[{"surface": "spa", "error_code": "e", "message": "window boom"}]
				)

		self._run_do_push(_during_push)
		self.assertEqual(frappe.db.count(DT, {"user": USER, "pushed": 1}), 1, "original sent once")
		self.assertEqual(frappe.db.count(DT, {"user": USER, "pushed": 0}), 1, "mid-flight occurrence kept")
