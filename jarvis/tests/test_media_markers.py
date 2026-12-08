"""Unit tests for the native-media (``MEDIA:`` marker) consumer in
``jarvis.chat.generated_media`` — detection, stripping, the size-bounded
gateway fetch, and the seed/dedup logic. The R2 wiring into the three chat
transports is covered by the worker / pump / recovery tests.
"""

import unittest
from unittest.mock import MagicMock, Mock, call, patch
from urllib.parse import quote

import frappe

from jarvis.chat import generated_media as gm
from jarvis.tests._gateway_fixtures import install_synthetic_runtime_profile

# Independent synthetic input: the consumer must honor the injected profile.
_ROOT = "/srv/test-gateway/media/"
_IMG = _ROOT + "tool-image-generation/black-hole---4de239c0-8d05-41e5-9f52-e404ee9f0b21.png"
_IMG_REL = _IMG[len(_ROOT) :]


def setUpModule():
	install_synthetic_runtime_profile()


class TestDetectMediaPaths(unittest.TestCase):
	"""OD-10: a path the model wrote is never a fetch target, so detection returns ``[]`` for
	every input that used to qualify. The marker lines are still found (``_media_lines``) and
	validated (``_valid_media_path``): the strip and the content-overwrite gate depend on them."""

	def test_every_former_positive_case_is_empty(self):
		for text in (
			f"Here you go:\nMEDIA:{_IMG}",
			f"```\nMEDIA:{_IMG}\n```",
			f"Attachment: {_IMG}",
		):
			with self.subTest(text=text):
				self.assertEqual(gm.detect_media_paths(text), [])

	def test_empty_and_none(self):
		self.assertEqual(gm.detect_media_paths(""), [])
		self.assertEqual(gm.detect_media_paths(None), [])

	def test_media_lines_still_found(self):
		# the strip depends on these: a marker line is found in every shape the runtime accepts
		self.assertEqual([p for _, p in gm._media_lines(f"Here:\nMEDIA:{_IMG}")], [_IMG])
		self.assertEqual([p for _, p in gm._media_lines(f"media:{_IMG}")], [_IMG])
		self.assertEqual([p for _, p in gm._media_lines(f"MEDIA:`{_IMG}`")], [_IMG])
		self.assertEqual([p for _, p in gm._media_lines(f"\u3000MEDIA:{_IMG}")], [_IMG])
		# fence-unaware by design (D2 leak-safety): an unbalanced fence cannot hide a marker
		self.assertEqual([p for _, p in gm._media_lines(f"```python\nimport foo\nMEDIA:{_IMG}\n")], [_IMG])

	def test_ignored_mid_line(self):
		# A "MEDIA:" NOT at the start of the line is never a dedicated protocol marker.
		text = f"see the file MEDIA:{_IMG} inline"
		self.assertEqual([p for _, p in gm._media_lines(text)], [])

	def test_valid_media_path_rules_are_unchanged(self):
		self.assertTrue(gm._valid_media_path(_IMG))
		self.assertFalse(gm._valid_media_path("https://example.com/x.png"))
		self.assertFalse(gm._valid_media_path("/srv/test-gateway/credentials/x.png"))
		self.assertFalse(gm._valid_media_path("/etc/passwd.png"))
		self.assertFalse(gm._valid_media_path(f"{_ROOT}../../etc/passwd.png"))
		self.assertFalse(gm._valid_media_path(f"{_ROOT}tool-image-generation/report.pdf"))
		self.assertFalse(gm._valid_media_path(f"{_ROOT}tool-image-generation/chart.svg"))  # raster only
		self.assertFalse(gm._valid_media_path(_ROOT))

	def test_has_media_marker(self):
		# True for any MEDIA: line (qualifying OR not); False otherwise.
		self.assertTrue(gm.has_media_marker(f"MEDIA:{_IMG}"))
		self.assertTrue(gm.has_media_marker(f"MEDIA:{_ROOT}tool-image-generation/report.pdf"))  # non-raster
		self.assertTrue(gm.has_media_marker("MEDIA:https://example.com/x.png"))  # external
		self.assertFalse(gm.has_media_marker("a plain reply"))
		self.assertFalse(gm.has_media_marker(""))
		self.assertFalse(gm.has_media_marker(None))


class TestStripMediaLines(unittest.TestCase):
	def test_strips_handled_marker(self):
		self.assertEqual(gm.strip_media_lines(f"Here:\nMEDIA:{_IMG}"), "Here:")

	def test_strips_external_and_malformed(self):
		self.assertEqual(gm.strip_media_lines("MEDIA:https://example.com/x.png\nok"), "ok")
		# D2: a prose line that merely starts "MEDIA:" is removed (broader than the runtime)
		self.assertEqual(gm.strip_media_lines("MEDIA: coverage was extensive\ndone"), "done")

	def test_fenced_marker_is_stripped(self):
		# Fence-UNAWARE (D2): even a fenced MEDIA line is stripped. The fence markers
		# themselves remain.
		out = gm.strip_media_lines(f"```\nMEDIA:{_IMG}\n```")
		self.assertNotIn("MEDIA:", out)
		self.assertNotIn("/home/node", out)

	def test_unbalanced_fence_marker_is_stripped(self):
		# THE critical leak case: a real trailing marker after an unbalanced fence
		# must still be removed (no raw path survives).
		out = gm.strip_media_lines(f"See:\n```python\nx=1\nMEDIA:{_IMG}\n")
		self.assertNotIn("MEDIA:", out)
		self.assertNotIn("/home/node", out)

	def test_interior_backtick_line_is_stripped(self):
		# An interior backtick must not let the line evade the strip (leak-safety).
		out = gm.strip_media_lines(f"MEDIA: {_ROOT}tool-image-generation/foo`bar.png\nok")
		self.assertNotIn("/home/node", out)
		self.assertEqual(out, "ok")

	def test_collapses_blank_runs(self):
		text = f"Line one\n\nMEDIA:{_IMG}\n\nLine two"
		self.assertEqual(gm.strip_media_lines(text), "Line one\n\nLine two")

	def test_no_marker_returns_verbatim(self):
		text = "A normal reply.\n\nWith paragraphs.\n"
		self.assertEqual(gm.strip_media_lines(text), text)

	def test_empty(self):
		self.assertEqual(gm.strip_media_lines(""), "")
		self.assertIsNone(gm.strip_media_lines(None))


class TestEmbeddedMediaPaths(unittest.TestCase):
	"""the agent runtime's image/video/music generation tools unconditionally detach into
	a background task; ~25-30s later the deferred reply NAMES the generated
	file's path in free text (Attachment: / path="..." / a markdown image),
	never a ``MEDIA:`` marker line. Unlike a marker (stripped unconditionally,
	leak-safety-first), an embedded path is only touched when it FULLY
	qualifies — anything else is ordinary prose and must survive intact."""

	def test_attachment_line_detected_and_stripped(self):
		text = f"Here's the bicycle.\nAttachment: {_IMG}"
		self.assertEqual(gm.detect_media_paths(text), [])
		self.assertEqual([p for _, p in gm._embedded_media_lines(text)], [_IMG])
		self.assertEqual(gm.strip_media_lines(text), "Here's the bicycle.")
		self.assertTrue(gm.has_embedded_media_path(text))
		# has_media_marker stays MEDIA:-only - it must NOT see this embedded path.
		self.assertFalse(gm.has_media_marker(text))

	def test_path_kwarg_quoted_detected_and_stripped(self):
		text = f'1. type=image name="pic" mimeType=image/png path="{_IMG}"\nEnjoy!'
		self.assertEqual(gm.detect_media_paths(text), [])
		self.assertEqual([p for _, p in gm._embedded_media_lines(text)], [_IMG])
		out = gm.strip_media_lines(text)
		self.assertEqual(out, "Enjoy!")
		self.assertNotIn("/home/node", out)

	def test_markdown_image_detected_and_stripped(self):
		text = f"Here you go.\n![the bicycle]({_IMG})\nEnjoy!"
		self.assertEqual(gm.detect_media_paths(text), [])
		self.assertEqual([p for _, p in gm._embedded_media_lines(text)], [_IMG])
		self.assertEqual(gm.strip_media_lines(text), "Here you go.\nEnjoy!")

	def test_outside_media_root_untouched(self):
		text = "Attachment: /etc/passwd.png"
		self.assertEqual(gm.detect_media_paths(text), [])
		self.assertEqual(gm.strip_media_lines(text), text)
		self.assertFalse(gm.has_embedded_media_path(text))

	def test_traversal_untouched(self):
		text = f"Attachment: {_ROOT}../../etc/passwd.png"
		self.assertEqual(gm.detect_media_paths(text), [])
		self.assertEqual(gm.strip_media_lines(text), text)

	def test_non_image_extension_untouched(self):
		text = f"Attachment: {_ROOT}tool-image-generation/report.pdf"
		self.assertEqual(gm.detect_media_paths(text), [])
		self.assertEqual(gm.strip_media_lines(text), text)
		self.assertFalse(gm.has_embedded_media_path(text))

	def test_has_embedded_media_path_stays_off_plain_prose(self):
		self.assertFalse(gm.has_embedded_media_path("a plain reply"))
		self.assertFalse(gm.has_embedded_media_path(""))
		self.assertFalse(gm.has_embedded_media_path(None))

	def test_media_marker_behaviour_is_unchanged(self):
		# The MEDIA: marker path stays leak-safety-first (unconditional strip)
		# even though the new embedded-path detector is more conservative.
		pdf = _ROOT + "tool-image-generation/report.pdf"
		self.assertTrue(gm.has_media_marker(f"MEDIA:{pdf}"))
		self.assertEqual(gm.strip_media_lines(f"MEDIA:{pdf}\nok"), "ok")

	def test_media_line_not_double_counted_as_embedded(self):
		# A MEDIA: marker line is claimed by the marker detector; the embedded
		# scanner must skip it (no double strip / double cap consumption).
		text = f"MEDIA:{_IMG}"
		self.assertEqual([p for _, p in gm._embedded_media_lines(text)], [])

	def test_every_embedded_line_is_stripped_whatever_the_count(self):
		marker_lines = [f"MEDIA:{_ROOT}tool-image-generation/m{i}.png" for i in range(5)]
		embedded_lines = [f"Attachment: {_ROOT}tool-image-generation/e{i}.png" for i in range(5)]
		text = "\n".join(marker_lines + embedded_lines + ["done"])
		self.assertEqual(gm.detect_media_paths(text), [])
		self.assertEqual(gm.strip_media_lines(text), "done")

	def test_only_first_valid_path_per_line(self):
		a = _ROOT + "tool-image-generation/a.png"
		b = _ROOT + "tool-image-generation/b.png"
		text = f"Attachment: {a} (also see {b})"
		self.assertEqual(gm.detect_media_paths(text), [])
		self.assertEqual([p for _, p in gm._embedded_media_lines(text)], [a])

	def test_no_path_untouched(self):
		text = "Attachment: nothing generated this turn."
		self.assertEqual(gm.detect_media_paths(text), [])
		self.assertEqual(gm.strip_media_lines(text), text)


def _streamed_response(status=200, body=b"PNGDATA", chunk=64 * 1024):
	"""A Mock mimicking requests' streamed response context manager."""
	resp = Mock()
	resp.status_code = status
	resp.iter_content = Mock(return_value=[body[i : i + chunk] for i in range(0, len(body), chunk)] or [b""])
	cm = Mock()
	cm.__enter__ = Mock(return_value=resp)
	cm.__exit__ = Mock(return_value=False)
	return cm


class TestSeedMedia(unittest.TestCase):
	"""OD-10: ``seed_media`` fetches nothing. A stored Turn row from before the deploy may
	still hand it paths; it logs once (count and message id, never a path) and returns ``[]``."""

	def test_fetches_nothing_saves_nothing_and_logs_once(self):
		a = _ROOT + "tool-image-generation/black-hole---abcd1234.png"
		with (
			patch("frappe.utils.file_manager.save_file") as save,
			patch("frappe.db.set_value") as set_value,
			patch("requests.get") as fetch,
			patch("frappe.log_error") as log,
		):
			items = gm.seed_media("MSG-1", "ws://h:1", "tok", [a, _IMG])
		self.assertEqual(items, [])
		fetch.assert_not_called()
		save.assert_not_called()
		set_value.assert_not_called()
		log.assert_called_once()
		kwargs = log.call_args.kwargs
		self.assertEqual(kwargs["title"], "chat media: stored media path not fetched")
		self.assertEqual(kwargs["reference_name"], "MSG-1")
		self.assertIn("2 stored", kwargs["message"])
		self.assertNotIn("tool-image-generation", kwargs["message"])

	def test_a_failing_logger_never_reaches_the_caller(self):
		with patch("frappe.log_error", side_effect=RuntimeError("down")):
			self.assertEqual(gm.seed_media("MSG-1", "ws://h:1", "tok", [_IMG]), [])

	def test_empty_sources(self):
		with patch("frappe.log_error") as log:
			self.assertEqual(gm.seed_media("MSG-1", "ws://h:1", "tok", []), [])
			log.assert_not_called()


_SESSION_KEY = "agent:main:dashboard:6f1c2b0e-8a4d-4c63-9d0e-3b8f5a7c9e21"
_ATT_ID = "12345678-1234-1234-1234-123456789012"
_URL_ITEM = {
	"url": f"/api/chat/media/outgoing/{quote(_SESSION_KEY, safe='')}/{_ATT_ID}/full",
	"mime_type": "image/png",
}


class TestSeedMediaUrls(unittest.TestCase):
	"""Gateway-attached content blocks (image/video/audio/document on the final
	chat message itself) - a distinct delivery mechanism from seed_media's
	native MEDIA:/embedded-path markers, but the same idempotent-dedup shape."""

	def _patch_db(self, existing_canvas=None, session_key=_SESSION_KEY):
		self.saved = []
		self.set_values = []

		def fake_save_file(name, content, dt, dn, is_private=1):
			self.saved.append(name)
			return Mock(file_url=f"/private/files/{name}")

		def fake_get_value(dt, dn, field):
			# the seam reads the message's conversation, the conversation's key and the canvas
			if (dt, field) == ("Jarvis Chat Message", "conversation"):
				return "CONV-1"
			if (dt, field) == ("Jarvis Conversation", "session_key"):
				return session_key
			return existing_canvas

		def fake_set_value(dt, dn, field, value):
			self.set_values.append(value)

		p1 = patch("frappe.utils.file_manager.save_file", side_effect=fake_save_file)
		p2 = patch("frappe.db.get_value", side_effect=fake_get_value)
		p3 = patch("frappe.db.set_value", side_effect=fake_set_value)
		p4 = patch("frappe.db.commit")
		p5 = patch("frappe.get_all", return_value=[])  # no File with these bytes on the message
		self.addCleanup(p5.stop)
		p5.start()
		return p1, p2, p3, p4

	def test_seeds_and_builds_item(self):
		ps = self._patch_db(existing_canvas=None)
		with ps[0], ps[1], ps[2], ps[3], patch.object(gm, "fetch_media_url", return_value=b"PNG") as fm:
			items = gm.seed_media_urls("MSG-1", "ws://h:1", "tok", [_URL_ITEM])
		fm.assert_called_once()
		self.assertEqual(fm.call_args.args, ("ws://h:1", "tok", _URL_ITEM["url"]))
		self.assertEqual(fm.call_args.kwargs["mime_type"], "image/png")
		self.assertEqual(len(items), 1)
		it = items[0]
		self.assertEqual(it["type"], "image")
		self.assertEqual(it["source"], _ATT_ID)  # attachment id only
		self.assertNotIn("dashboard", it["source"])  # never the session-bearing url
		self.assertTrue(it["file_url"].startswith("/private/files/jarvis-media-"))

	def test_skips_failed_fetch_and_logs(self):
		ps = self._patch_db(existing_canvas=None)
		with (
			ps[0],
			ps[1],
			ps[2],
			ps[3],
			patch("requests.get", return_value=_streamed_media_url_response(content_type="text/html")),
			patch("frappe.log_error") as log,
		):
			items = gm.seed_media_urls("MSG-1", "ws://h:1", "tok", [_URL_ITEM])
		self.assertEqual(items, [])
		log.assert_called_once()
		fields = log.call_args.kwargs
		self.assertEqual(fields["reference_name"], "MSG-1")
		self.assertEqual(fields["reference_doctype"], "Jarvis Chat Message")
		self.assertIn("content_type=1", fields["message"])
		self.assertIn("conversation: CONV-1", fields["message"])
		self.assertIn(f"attachments: {_ATT_ID}", fields["message"])
		self.assertNotIn(_URL_ITEM["url"], fields["message"])
		self.assertNotIn("dashboard", fields["message"])

	def test_dedups_by_attachment_id(self):
		import json

		existing = json.dumps([{"name": "x", "type": "image", "source": _ATT_ID}])
		ps = self._patch_db(existing_canvas=existing)
		with ps[0], ps[1], ps[2], ps[3], patch.object(gm, "fetch_media_url", return_value=b"PNG") as fm:
			items = gm.seed_media_urls("MSG-1", "ws://h:1", "tok", [_URL_ITEM])
		self.assertEqual(items, [])
		fm.assert_not_called()

	def test_empty_items(self):
		with patch.object(gm, "fetch_media_url") as fm:
			self.assertEqual(gm.seed_media_urls("MSG-1", "ws://h:1", "tok", []), [])
			fm.assert_not_called()

	def test_type_derived_from_mime(self):
		video_item = {**_URL_ITEM, "mime_type": "video/mp4"}
		ps = self._patch_db(existing_canvas=None)
		with ps[0], ps[1], ps[2], ps[3], patch.object(gm, "fetch_media_url", return_value=b"VID"):
			items = gm.seed_media_urls("MSG-1", "ws://h:1", "tok", [video_item])
		self.assertEqual(items[0]["type"], "video")


def _streamed_media_url_response(status=200, body=b"PNGDATA", content_type="image/png"):
	cm = _streamed_response(status=status, body=body)
	cm.__enter__.return_value.headers = {"Content-Type": content_type}
	return cm


class TestFetchMediaUrl(unittest.TestCase):
	def test_url_and_header(self):
		with patch("requests.get", return_value=_streamed_media_url_response()) as rget:
			out = gm.fetch_media_url(
				"ws://agent.host:9000", "tok123", _URL_ITEM["url"], mime_type="image/png"
			)
		self.assertEqual(out, b"PNGDATA")
		args, kwargs = rget.call_args
		self.assertEqual(args[0], "http://agent.host:9000" + _URL_ITEM["url"])
		self.assertEqual(kwargs["headers"]["Authorization"], "Bearer tok123")
		self.assertFalse(kwargs["allow_redirects"])

	def test_content_type_mismatch_rejected(self):
		with patch("requests.get", return_value=_streamed_media_url_response(content_type="text/html")):
			out = gm.fetch_media_url("ws://h:1", "t", _URL_ITEM["url"], mime_type="image/png")
		self.assertIsNone(out)

	def test_declared_mime_type_accepted_even_when_not_image(self):
		with patch(
			"requests.get",
			return_value=_streamed_media_url_response(content_type="application/pdf"),
		):
			out = gm.fetch_media_url("ws://h:1", "t", _URL_ITEM["url"], mime_type="application/pdf")
		self.assertEqual(out, b"PNGDATA")

	def test_missing_base_or_token(self):
		self.assertIsNone(gm.fetch_media_url("", "t", _URL_ITEM["url"]))
		self.assertIsNone(gm.fetch_media_url("ws://h:1", "", _URL_ITEM["url"]))

	def test_non_200_returns_none(self):
		with patch("requests.get", return_value=_streamed_media_url_response(status=404)):
			self.assertIsNone(gm.fetch_media_url("ws://h:1", "t", _URL_ITEM["url"], mime_type="image/png"))

	def test_malformed_url_is_refused_before_any_request(self):
		url = _URL_ITEM["url"]
		for invalid in (url + "\n", url + "?x=1", url + "#fragment", url.replace("%3A", "%zz", 1)):
			with self.subTest(invalid), patch("requests.get") as request:
				self.assertIsNone(gm.fetch_media_url("ws://h:1", "t", invalid))
				request.assert_not_called()


class TestMediaRefusalWatch(unittest.TestCase):
	alert = "chat media: block refusals need attention"

	def test_alerts_on_any_format_drift_or_a_spike_in_refusals(self):
		cases = (
			(["reasons: bad_shape=1"], "bad_shape=1"),
			(["reasons: bad_escape=1"], "bad_escape=1"),
			(["reasons: other_session=6", "reasons: empty_key=5"], "empty_key=5, other_session=6"),
			(["reasons: other_session=1"] * 250, "other_session=250"),
		)
		now = frappe.utils.get_datetime("2026-12-02 12:00:00")
		since = frappe.utils.get_datetime("2026-12-01 12:00:00")
		for errors, expected in cases:

			def get_error_page(doctype, *, limit_start, limit_page_length, **kwargs):
				return errors[limit_start : limit_start + limit_page_length]

			with (
				self.subTest(expected=expected),
				patch("frappe.utils.now_datetime", return_value=now),
				patch("frappe.get_all", side_effect=get_error_page) as rows,
				patch("frappe.db.exists", side_effect=[None, "RECENT-ALERT"]) as exists,
				patch("frappe.log_error") as log,
			):
				gm.media_refusal_watch()
				gm.media_refusal_watch()
			log.assert_called_once()
			self.assertEqual(log.call_args.kwargs["title"], self.alert)
			message = log.call_args.kwargs["message"]
			self.assertIn(f"{expected},", f"{message},")
			self.assertEqual(
				rows.call_args_list,
				[
					call(
						"Error Log",
						filters={
							"method": [
								"in",
								["chat media: block refused", "chat media: block refused (format drift)"],
							],
							"creation": [">=", since],
						},
						pluck="error",
						order_by="name asc",
						limit_start=start,
						limit_page_length=100,
					)
					for start in range(0, len(errors) + 1, 100)
				]
				* 2,
			)
			exists.assert_called_with("Error Log", {"method": self.alert, "creation": [">=", since]})

	def test_stays_quiet_without_drift_at_or_below_the_threshold(self):
		for errors in ([], ["reasons: other_session=7, empty_key=3\nmessage: bad_shape=9"]):
			with (
				self.subTest(errors),
				patch("frappe.get_all", return_value=errors),
				patch("frappe.db.exists", return_value=None),
				patch("frappe.log_error") as log,
			):
				gm.media_refusal_watch()
			log.assert_not_called()


class TestMarkerWithoutBlockLog(unittest.TestCase):
	def test_log_write_failure_warns_with_only_the_count(self):
		with (
			patch.object(gm, "_message_canvas", return_value=[]),
			patch("frappe.db.exists", return_value=None),
			patch("frappe.log_error", side_effect=RuntimeError("private details")),
			patch("frappe.logger") as logger,
		):
			gm.log_marker_without_block("MSG-1", 3)
		logger.return_value.warning.assert_called_once_with(
			"%s: Error Log %s (count=%s)", "chat media: marker stripped without block", "write failed", 3
		)


class TestRedactFinalWithMedia(unittest.TestCase):
	"""The shared terminal helper: consume the marker BEFORE egress, return
	(redacted-and-stripped text, media_rels)."""

	def test_strips_before_redact_and_returns_rels(self):
		from jarvis.chat import egress_rules

		# Identity redact so we isolate the strip+detect behaviour from DB rules.
		with patch("jarvis.chat.egress_rules.redact_and_flag", side_effect=lambda t, **k: t):
			text, rels, marked = egress_rules.redact_final_with_media(
				f"Here you go:\nMEDIA:{_IMG}", run_id="R1"
			)
		self.assertEqual(text, "Here you go:")  # MEDIA line stripped before redact
		self.assertEqual(rels, [])  # OD-10: a path the model wrote is never fetched
		self.assertTrue(marked)

	def test_non_raster_marker_stripped_flag_without_rels(self):
		from jarvis.chat import egress_rules

		# A .pdf marker under the media root: stripped (marker_stripped True) but NOT
		# a fetchable image (rels empty) -> the gate still forces the content clear.
		pdf = _ROOT + "tool-image-generation/report.pdf"
		with patch("jarvis.chat.egress_rules.redact_and_flag", side_effect=lambda t, **k: t):
			text, rels, marked = egress_rules.redact_final_with_media(f"MEDIA:{pdf}")
		self.assertEqual(text, "")
		self.assertEqual(rels, [])
		self.assertTrue(marked)

	def test_embedded_attachment_line_strips_and_marks(self):
		# has_media_marker alone stays MEDIA:-only (a separate leak-safety gate) -
		# redact_final_with_media is the caller that ALSO considers embedded
		# paths, so an Attachment:-only reply still forces the content overwrite.
		from jarvis.chat import egress_rules

		with patch("jarvis.chat.egress_rules.redact_and_flag", side_effect=lambda t, **k: t):
			text, rels, marked = egress_rules.redact_final_with_media(f"Attachment: {_IMG}", run_id="R1")
		self.assertEqual(text, "")
		self.assertEqual(rels, [])  # OD-10: stripped, never fetched
		self.assertTrue(marked)

	def test_no_marker_returns_empty_rels(self):
		from jarvis.chat import egress_rules

		with patch("jarvis.chat.egress_rules.redact_and_flag", side_effect=lambda t, **k: t):
			text, rels, marked = egress_rules.redact_final_with_media("A plain reply.", run_id="R1")
		self.assertEqual(text, "A plain reply.")
		self.assertEqual(rels, [])
		self.assertFalse(marked)

	def test_none_text(self):
		from jarvis.chat import egress_rules

		with patch("jarvis.chat.egress_rules.redact_and_flag", side_effect=lambda t, **k: t):
			text, rels, marked = egress_rules.redact_final_with_media(None)
		self.assertIsNone(text)
		self.assertEqual(rels, [])
		self.assertFalse(marked)


class TestPumpThreading(unittest.TestCase):
	"""finalize._effect_rich_outputs must re-read media_rels off the Turn row and
	pass it to persist_rich_outputs — the pump (default) transport delivery path
	that a direct-relay-only wiring would silently drop."""

	def test_effect_reads_media_rels_from_turn_row(self):
		import json

		from jarvis.chat import finalize

		ctx = Mock()
		ctx.turn = {"assistant_message": "MSG-1"}
		ctx.conversation = "C1"
		ctx.owner = "u@x"
		ctx.run_id = "R1"

		payload_json = json.dumps({"text": "clean reply", "media_rels": [_IMG]})

		def fake_get_value(dt, dn, field):
			if field == "terminal_payload":
				return payload_json
			return "2026-09-10 00:00:00"  # dispatching_at for _turn_start_ms

		with (
			patch("frappe.db.get_value", side_effect=fake_get_value),
			patch("jarvis.chat.turn_handler.persist_rich_outputs") as pro,
		):
			finalize._effect_rich_outputs(ctx)

		pro.assert_called_once()
		self.assertEqual(pro.call_args.kwargs.get("media_rels"), [_IMG])

	def test_effect_no_media_rels_passes_none(self):
		import json

		from jarvis.chat import finalize

		ctx = Mock()
		ctx.turn = {"assistant_message": "MSG-1"}
		ctx.conversation = "C1"
		ctx.owner = "u@x"
		ctx.run_id = "R1"

		def fake_get_value(dt, dn, field):
			if field == "terminal_payload":
				return json.dumps({"text": "clean reply"})
			return "2026-09-10 00:00:00"

		with (
			patch("frappe.db.get_value", side_effect=fake_get_value),
			patch("jarvis.chat.turn_handler.persist_rich_outputs") as pro,
		):
			finalize._effect_rich_outputs(ctx)

		self.assertIsNone(pro.call_args.kwargs.get("media_rels"))


class TestSeedBlockWiring(unittest.TestCase):
	"""persist_rich_outputs' third block: when media_rels is present it must call
	seed_media with the right args and publish a cumulative 'canvas' event."""

	@staticmethod
	def _ordinary_message_value(*, content="", canvas=""):
		"""Return the database values for an ordinary, non-FEFO assistant message."""

		def fake_get_value(doctype, name, field, **kwargs):
			if (
				doctype == "Jarvis Chat Message"
				and name == "MSG-1"
				and field == ["conversation", "role"]
				and kwargs.get("as_dict")
			):
				return {"conversation": "C1", "role": "assistant"}
			if field == "content":
				return content
			if field == "canvas":
				return canvas
			return None

		return fake_get_value

	def test_non_fefo_message_allows_artifact_scope(self):
		from jarvis.chat import agent_scope

		get_runs = Mock(return_value=[])
		with (
			patch("frappe.db.get_value", side_effect=self._ordinary_message_value()),
			patch("frappe.get_all", get_runs),
		):
			agent_scope.assert_fefo_message_artifact_scope("MSG-1")

		get_runs.assert_called_once_with(
			"Jarvis Agent Run",
			filters={"conversation": "C1", "agent": agent_scope.FEFO_AGENT},
			fields=["name", "agent", "session_key", "scope_json", "fefo_visibility_proof_json"],
			limit_page_length=2,
		)

	def test_media_block_seeds_and_publishes_cumulative(self):
		import json

		from jarvis.chat import turn_handler

		settings = Mock(agent_url="ws://h:1")

		media_item = {"name": "img", "type": "image", "source": _IMG_REL}
		published = []
		with (
			patch("frappe.get_single", return_value=settings),
			patch(
				"frappe.db.get_value",
				side_effect=self._ordinary_message_value(
					content="",  # no canvas refs or imagegen -> first two blocks no-op
					canvas=json.dumps([{"name": "chart", "type": "svg"}, {"name": "img", "type": "image"}]),
				),
			),
			patch("frappe.get_all", return_value=[]),
			patch("jarvis.chat.device.device_bearer", return_value="tok"),
			patch("jarvis.chat.canvas.persist_canvases", return_value=[]),
			patch("jarvis.chat.generated_media.seed_media", return_value=[media_item]) as sm,
			patch("jarvis.chat.turn_handler._publish_to_user", side_effect=lambda u, p: published.append(p)),
		):
			turn_handler.persist_rich_outputs("MSG-1", "C1", "u@x", "run1", 0, media_rels=[_IMG])

		sm.assert_called_once_with("MSG-1", "ws://h:1", "tok", [_IMG])
		canvas_pubs = [p for p in published if p.get("kind") == "canvas"]
		self.assertEqual(len(canvas_pubs), 1)
		# cumulative: the published items include the pre-existing chart, not just media
		self.assertEqual(len(canvas_pubs[0]["items"]), 2)

	def test_no_media_rels_skips_seed(self):
		from jarvis.chat import turn_handler

		settings = Mock(agent_url="ws://h:1")
		with (
			patch("frappe.get_single", return_value=settings),
			patch("frappe.db.get_value", side_effect=self._ordinary_message_value()),
			patch("frappe.get_all", return_value=[]),
			patch("jarvis.chat.device.device_bearer", return_value="tok"),
			patch("jarvis.chat.canvas.persist_canvases", return_value=[]),
			patch("jarvis.chat.generated_media.seed_media") as sm,
			patch("jarvis.chat.turn_handler._publish_to_user"),
		):
			turn_handler.persist_rich_outputs("MSG-1", "C1", "u@x", "run1", 0, media_rels=None)
		sm.assert_not_called()

	def test_no_media_rels_but_not_yield_continuation_skips_harvest(self):
		from jarvis.chat import turn_handler

		with patch.object(turn_handler, "_harvest_post_yield_media") as harvest:
			with (
				patch("frappe.get_single", return_value=Mock(agent_url="ws://h:1")),
				patch("frappe.db.get_value", side_effect=self._ordinary_message_value()),
				patch("frappe.get_all", return_value=[]),
				patch("jarvis.chat.canvas.persist_canvases", return_value=[]),
				patch("jarvis.chat.turn_handler._publish_to_user"),
			):
				turn_handler.persist_rich_outputs("MSG-1", "C1", "u@x", "run1", 0)
		harvest.assert_not_called()

	def test_harvest_history_reads_the_transcript_once(self):
		# A final that beat the lifecycle end frame (the only carrier of a stripped MEDIA: line)
		# asks for ONE transcript read: no polling, unlike a yield continuation.
		from jarvis.chat import turn_handler

		with patch.object(turn_handler, "_harvest_post_yield_media", return_value=([], [])) as harvest:
			with (
				patch("frappe.get_single", return_value=Mock(agent_url="ws://h:1")),
				patch("frappe.db.get_value", side_effect=self._ordinary_message_value()),
				patch("frappe.get_all", return_value=[]),
				patch("jarvis.chat.canvas.persist_canvases", return_value=[]),
				patch("jarvis.chat.turn_handler._publish_to_user"),
			):
				turn_handler.persist_rich_outputs("MSG-1", "C1", "u@x", "run1", 0, harvest_history=True)
		harvest.assert_called_once_with("C1", 0, poll=False)

	def test_yield_continuation_with_media_already_present_skips_harvest(self):
		from jarvis.chat import turn_handler

		with patch.object(turn_handler, "_harvest_post_yield_media") as harvest:
			with (
				patch("frappe.get_single", return_value=Mock(agent_url="ws://h:1")),
				patch("frappe.db.get_value", side_effect=self._ordinary_message_value()),
				patch("frappe.get_all", return_value=[]),
				patch("jarvis.chat.canvas.persist_canvases", return_value=[]),
				patch("jarvis.chat.generated_media.seed_media", return_value=[]),
				patch("jarvis.chat.turn_handler._publish_to_user"),
			):
				turn_handler.persist_rich_outputs(
					"MSG-1", "C1", "u@x", "run1", 0, media_rels=[_IMG], yield_continuation=True
				)
		harvest.assert_not_called()

	def test_yield_continuation_with_no_media_harvests_and_seeds(self):
		from jarvis.chat import turn_handler

		settings = Mock(agent_url="ws://h:1")
		with patch.object(turn_handler, "_harvest_post_yield_media", return_value=([_IMG], [])) as harvest:
			with (
				patch("frappe.get_single", return_value=settings),
				patch("frappe.db.get_value", side_effect=self._ordinary_message_value()),
				patch("frappe.get_all", return_value=[]),
				patch("jarvis.chat.device.device_bearer", return_value="tok"),
				patch("jarvis.chat.canvas.persist_canvases", return_value=[]),
				patch("jarvis.chat.generated_media.seed_media", return_value=[]) as sm,
				patch("jarvis.chat.turn_handler._publish_to_user"),
			):
				turn_handler.persist_rich_outputs("MSG-1", "C1", "u@x", "run1", 123, yield_continuation=True)
		harvest.assert_called_once_with("C1", 123, poll=True)
		sm.assert_called_once_with("MSG-1", "ws://h:1", "tok", [_IMG])


class TestRecoveryStrip(unittest.TestCase):
	"""Recovery (D1): _latest_assistant_text strips the marker at each return
	(string / block-list / text), leaking no raw path, delivering no image."""

	def test_string_content_marker_stripped(self):
		from jarvis.chat import turn_recovery

		out = turn_recovery._latest_assistant_text([{"role": "assistant", "content": f"done\nMEDIA:{_IMG}"}])
		self.assertNotIn("MEDIA:", out)
		self.assertNotIn("/home/node", out)

	def test_block_list_content_marker_stripped(self):
		from jarvis.chat import turn_recovery

		msg = {"role": "assistant", "content": [{"type": "text", "text": f"ok\nMEDIA:{_IMG}"}]}
		out = turn_recovery._latest_assistant_text([msg])
		self.assertNotIn("MEDIA:", out)
		self.assertNotIn("/home/node", out)


_URL_MSG_IMG = f"/api/chat/media/outgoing/{quote(_SESSION_KEY, safe='')}/{_ATT_ID}/full"


class TestScanHistoryForMedia(unittest.TestCase):
	"""The deferred-reply yield's actual media arrives as SEPARATE transcript messages
	after the continuation's own final - _scan_history_for_media is the pure extractor
	_harvest_post_yield_media polls chat.history with. OD-10: only the media BLOCKS are
	taken; a ``MEDIA:`` path the model wrote is never extracted."""

	@staticmethod
	def _block_msg(timestamp=5000, **extra):
		return {
			"role": "assistant",
			"content": [{"type": "image", "url": _URL_MSG_IMG, "mimeType": "image/png"}],
			"timestamp": timestamp,
			**extra,
		}

	def test_media_line_is_not_extracted(self):
		from jarvis.chat.turn_handler import _scan_history_for_media

		msg = {"role": "assistant", "content": f"here\nMEDIA:{_IMG}", "timestamp": 5000}
		self.assertEqual(_scan_history_for_media([msg], turn_start_ms=1000), ([], []))

	def test_image_block_extracted(self):
		from jarvis.chat.turn_handler import _scan_history_for_media

		rels, urls = _scan_history_for_media([self._block_msg()], turn_start_ms=1000)
		self.assertEqual(rels, [])
		self.assertEqual(urls, [{"url": _URL_MSG_IMG, "mime_type": "image/png"}])

	def test_timestamp_filter_excludes_older_messages(self):
		from jarvis.chat.turn_handler import _scan_history_for_media

		self.assertEqual(_scan_history_for_media([self._block_msg(timestamp=500)], 1000), ([], []))
		self.assertEqual(
			_scan_history_for_media([self._block_msg(timestamp=1000)], 1000)[1],
			[{"url": _URL_MSG_IMG, "mime_type": "image/png"}],
		)

	def test_non_assistant_role_skipped(self):
		from jarvis.chat.turn_handler import _scan_history_for_media

		self.assertEqual(_scan_history_for_media([self._block_msg(role="user")], 1000), ([], []))

	def test_a_media_line_and_a_block_give_the_block_only(self):
		# The live capture shows the runtime posting the SAME image both ways - a MEDIA: text
		# message AND an image-block message. The path is never taken; the block is.
		from jarvis.chat.turn_handler import _scan_history_for_media

		media_msg = {"role": "assistant", "content": f"MEDIA:{_IMG}", "timestamp": 5000}
		rels, urls = _scan_history_for_media([media_msg, self._block_msg(timestamp=5001)], 1000)
		self.assertEqual(rels, [])
		self.assertEqual(urls, [{"url": _URL_MSG_IMG, "mime_type": "image/png"}])

	def test_no_timestamp_field_is_not_filtered_out(self):
		from jarvis.chat.turn_handler import _scan_history_for_media

		msg = self._block_msg()
		del msg["timestamp"]
		self.assertEqual(
			_scan_history_for_media([msg], 1000)[1], [{"url": _URL_MSG_IMG, "mime_type": "image/png"}]
		)

	def test_nothing_found_returns_empty(self):
		from jarvis.chat.turn_handler import _scan_history_for_media

		msg = {"role": "assistant", "content": "just a normal reply", "timestamp": 5000}
		self.assertEqual(_scan_history_for_media([msg], turn_start_ms=1000), ([], []))
		self.assertEqual(_scan_history_for_media([], turn_start_ms=1000), ([], []))


class TestHarvestPostYieldMediaPolling(unittest.TestCase):
	"""_harvest_post_yield_media: polls chat.history on the pooled gateway
	connection every _YIELD_MEDIA_POLL_INTERVAL_S, stops on the first hit,
	gives up after _YIELD_MEDIA_POLL_TIMEOUT_S."""

	def _fake_checkout(self, sess):
		import contextlib

		@contextlib.contextmanager
		def checkout(url):
			yield sess

		return checkout

	def test_stops_polling_on_first_hit(self):
		from jarvis.chat import turn_handler

		calls = {"n": 0}

		def fake_get_history(sk, limit=20):
			calls["n"] += 1
			if calls["n"] < 3:
				return {"messages": []}
			return {
				"messages": [
					{
						"role": "assistant",
						"content": [{"type": "image", "url": _URL_MSG_IMG, "mimeType": "image/png"}],
						"timestamp": 999999,
					}
				]
			}

		sess = Mock()
		sess.get_history = Mock(side_effect=fake_get_history)
		settings = Mock(agent_url="ws://h:1")

		with (
			patch("frappe.db.get_value", return_value=_SESSION_KEY),
			patch("frappe.get_single", return_value=settings),
			patch("jarvis.chat.agent_session_pool.checkout", self._fake_checkout(sess)),
			patch("time.sleep", return_value=None),
		):
			rels, urls = turn_handler._harvest_post_yield_media("C1", turn_start_ms=0)
		self.assertEqual(rels, [])
		self.assertEqual(urls, [{"url": _URL_MSG_IMG, "mime_type": "image/png"}])
		self.assertEqual(calls["n"], 3)

	def test_gives_up_after_the_cap(self):
		from jarvis.chat import turn_handler

		calls = {"n": 0}

		def fake_get_history(sk, limit=20):
			calls["n"] += 1
			return {"messages": []}

		sess = Mock()
		sess.get_history = Mock(side_effect=fake_get_history)
		settings = Mock(agent_url="ws://h:1")

		clock = {"now": 0.0}

		def fake_monotonic():
			return clock["now"]

		def fake_sleep(s):
			clock["now"] += s

		with (
			patch("frappe.db.get_value", return_value=_SESSION_KEY),
			patch("frappe.get_single", return_value=settings),
			patch("jarvis.chat.agent_session_pool.checkout", self._fake_checkout(sess)),
			patch("time.sleep", side_effect=fake_sleep),
			patch("time.monotonic", side_effect=fake_monotonic),
		):
			rels, urls = turn_handler._harvest_post_yield_media("C1", turn_start_ms=0)
		self.assertEqual((rels, urls), ([], []))
		self.assertGreaterEqual(calls["n"], 1)

	def test_missing_session_key_short_circuits(self):
		from jarvis.chat import turn_handler

		with (
			patch("frappe.db.get_value", return_value=None),
			patch("frappe.get_single", return_value=Mock(agent_url="ws://h:1")),
		):
			self.assertEqual(turn_handler._harvest_post_yield_media("C1", turn_start_ms=0), ([], []))


if __name__ == "__main__":
	unittest.main()


class TestDetachedMediaWatch(unittest.TestCase):
	"""A turn whose media-generation tool ran as a detached task (it returns at once and the
	media lands in the transcript later) gets a background watch instead of losing the media."""

	def _persist(self, *, detached, media_urls=None, yield_continuation=False):
		from jarvis.chat import turn_handler

		with (
			patch.object(turn_handler, "_turn_started_detached_media", return_value=detached),
			patch.object(turn_handler, "_harvest_post_yield_media", return_value=([], [])),
			patch("frappe.enqueue") as enqueue,
			patch("frappe.get_single", return_value=Mock(agent_url="ws://h:1")),
			patch("frappe.db.get_value", side_effect=TestSeedBlockWiring._ordinary_message_value()),
			patch("frappe.get_all", return_value=[]),
			patch("jarvis.chat.canvas.persist_canvases", return_value=[]),
			patch("jarvis.chat.generated_media.seed_media", return_value=[]),
			patch("jarvis.chat.generated_media.seed_media_urls", return_value=[]),
			patch("jarvis.chat.turn_handler._publish_to_user"),
		):
			turn_handler.persist_rich_outputs(
				"MSG-1", "C1", "u@x", "run1", 0, media_urls=media_urls, yield_continuation=yield_continuation
			)
		return [c for c in enqueue.call_args_list if c.args and c.args[0].endswith("harvest_detached_media")]

	def test_a_detached_media_turn_without_media_is_watched(self):
		calls = self._persist(detached=True)
		self.assertEqual(len(calls), 1)
		self.assertEqual(calls[0].kwargs["job_id"], "jarvis-detached-media:MSG-1")

	def test_no_watch_when_the_media_already_came_back_or_no_media_tool_ran(self):
		self.assertEqual(self._persist(detached=True, media_urls=[{"url": "/x", "mime_type": None}]), [])
		self.assertEqual(self._persist(detached=False), [])

	def test_the_yield_path_keeps_its_inline_harvest(self):
		self.assertEqual(self._persist(detached=True, yield_continuation=True), [])

	def test_the_watch_attaches_what_it_finds_with_the_long_timeout(self):
		from jarvis.chat import turn_handler

		found = [{"url": "/api/chat/media/outgoing/s/x/full", "mime_type": "image/png"}]
		with (
			patch.object(turn_handler, "_harvest_post_yield_media", return_value=([], found)) as harvest,
			patch.object(turn_handler, "persist_rich_outputs") as persist,
		):
			turn_handler.harvest_detached_media("MSG-1", "C1", "u@x", "run1", 5)
		self.assertEqual(harvest.call_args.kwargs["timeout_s"], turn_handler._DETACHED_MEDIA_POLL_TIMEOUT_S)
		persist.assert_called_once_with("MSG-1", "C1", "u@x", "run1", 5, media_rels=[], media_urls=found)

	def test_the_watch_gives_up_quietly(self):
		from jarvis.chat import turn_handler

		with (
			patch.object(turn_handler, "_harvest_post_yield_media", return_value=([], [])),
			patch.object(turn_handler, "persist_rich_outputs") as persist,
		):
			turn_handler.harvest_detached_media("MSG-1", "C1", "u@x", "run1", 5)
		persist.assert_not_called()

	def test_detection_looks_only_at_this_turns_tool_rows(self):
		from jarvis.chat import turn_handler

		with (
			patch("frappe.db.get_value", return_value=7),
			patch("frappe.get_all", return_value=["ROW"]) as get_all,
		):
			self.assertTrue(turn_handler._turn_started_detached_media("C1", "MSG-1"))
		filters = get_all.call_args.kwargs["filters"]
		self.assertEqual(filters["seq"], [">", 7])
		self.assertEqual(filters["role"], "tool")
		self.assertIn("image_generate", filters["tool_name"][1])


class TestTicketedMediaDownload(unittest.TestCase):
	"""From 2026.11 the media route refuses the device bearer; a one-time ticket from
	``artifacts.download`` (issued over the device's own session) is the download path."""

	_ITEM = {**_URL_ITEM, "artifact_id": "artifact_managed_image_12345678-1234-1234-1234-123456789012"}
	_TICKET_URL = _URL_ITEM["url"] + "?mediaTicket=abc"

	def test_the_scanner_keeps_the_artifact_id(self):
		from jarvis.chat.agent_client import _chat_final_media_urls

		block = {
			"type": "image",
			"url": _URL_ITEM["url"],
			"mimeType": "image/png",
			"artifactId": self._ITEM["artifact_id"],
		}
		self.assertEqual(
			_chat_final_media_urls({"message": {"content": [block]}}),
			[{"url": _URL_ITEM["url"], "mime_type": "image/png", "artifact_id": self._ITEM["artifact_id"]}],
		)

	def _seed(self, item, session_key=_SESSION_KEY, *, bearer=None, ticket=b"PNG"):
		ps = TestSeedMediaUrls._patch_db(Mock(), existing_canvas=None, session_key=session_key)
		with (
			ps[0],
			ps[1],
			ps[2],
			ps[3],
			patch.object(gm, "fetch_media_url", return_value=bearer),
			patch.object(gm, "fetch_media_by_ticket", return_value=ticket) as tk,
			patch("frappe.log_error") as log,
		):
			items = gm.seed_media_urls("MSG-1", "ws://h:1", "tok", [item])
		return items, tk, log

	def test_a_refused_bearer_falls_back_to_a_ticket(self):
		items, tk, log = self._seed(self._ITEM)
		tk.assert_called_once()
		self.assertEqual(tk.call_args.args, ("ws://h:1", _SESSION_KEY, self._ITEM["artifact_id"]))
		self.assertEqual(tk.call_args.kwargs["attachment_id"], _ATT_ID)
		self.assertEqual(tk.call_args.kwargs["mime_type"], "image/png")
		self.assertEqual(len(items), 1)
		log.assert_not_called()  # a bearer refusal the ticket recovered is not a fetch failure

	def test_no_ticket_without_an_artifact_id(self):
		items, tk, _ = self._seed(_URL_ITEM)
		tk.assert_not_called()
		self.assertEqual(items, [])

	def test_no_ticket_for_another_sessions_block(self):
		items, tk, _ = self._seed(self._ITEM, session_key="agent:main:dashboard:someone-else")
		tk.assert_not_called()
		self.assertEqual(items, [])

	def test_a_working_bearer_needs_no_ticket(self):
		items, tk, _ = self._seed(self._ITEM, bearer=b"PNG")
		tk.assert_not_called()
		self.assertEqual(len(items), 1)

	def _ticket(self, returned_url, *, attachment_id=_ATT_ID):
		sess = Mock()
		sess._request.return_value = {"ok": True, "payload": {"url": returned_url}}
		pool = MagicMock()
		pool.checkout.return_value.__enter__.return_value = sess
		with (
			patch("jarvis.chat.agent_session_pool.checkout", pool.checkout),
			patch.object(gm, "fetch_media_url", return_value=b"PNG") as fm,
		):
			out = gm.fetch_media_by_ticket(
				"http://h:1",
				_SESSION_KEY,
				"artifact_x",
				attachment_id=attachment_id,
				mime_type="image/png",
			)
		return out, sess, fm

	def test_the_ticket_is_downloaded_without_a_bearer_on_the_same_session(self):
		out, sess, fm = self._ticket(self._TICKET_URL)
		self.assertEqual(out, b"PNG")
		self.assertEqual(sess._request.call_args.args[0], "artifacts.download")
		self.assertEqual(fm.call_args.args, ("http://h:1", "", self._TICKET_URL))
		self.assertTrue(fm.call_args.kwargs["ticketed"])

	def test_an_untrusted_ticketless_or_foreign_url_is_refused(self):
		other = f"/api/chat/media/outgoing/{quote('agent:main:dashboard:other', safe='')}/{_ATT_ID}/full"
		for bad in (
			"https://evil.example/x?mediaTicket=1",
			_URL_ITEM["url"],
			"/api/other?mediaTicket=1",
			other + "?mediaTicket=1",
		):
			out, _, fm = self._ticket(bad)
			self.assertIsNone(out)
			fm.assert_not_called()

	def test_a_ticket_for_a_different_attachment_is_refused(self):
		out, _, fm = self._ticket(self._TICKET_URL, attachment_id="87654321-4321-4321-4321-210987654321")
		self.assertIsNone(out)
		fm.assert_not_called()


class TestTicketedFetch(unittest.TestCase):
	def _get(self, url, token="", ticketed=True):
		resp = MagicMock()
		resp.__enter__.return_value = resp
		resp.status_code = 200
		resp.headers = {"Content-Type": "image/png"}
		resp.iter_content.return_value = [b"PNG"]
		with patch("requests.get", return_value=resp) as get:
			out = gm.fetch_media_url("http://h:1", token, url, mime_type="image/png", ticketed=ticketed)
		return out, get

	def test_a_ticket_url_is_fetched_without_a_bearer(self):
		out, get = self._get(_URL_ITEM["url"] + "?mediaTicket=abc")
		self.assertEqual(out, b"PNG")
		self.assertEqual(get.call_args.kwargs["headers"], {})

	def test_a_ticketed_fetch_needs_the_ticket_and_the_outgoing_shape(self):
		for url in (_URL_ITEM["url"], "/api/other/x?mediaTicket=abc"):
			out, get = self._get(url)
			self.assertIsNone(out)
			get.assert_not_called()

	def test_a_bearer_fetch_never_carries_a_query(self):
		out, get = self._get(_URL_ITEM["url"] + "?mediaTicket=abc", token="tok", ticketed=False)
		self.assertIsNone(out)
		get.assert_not_called()
