"""app.read field matching (w71): Gmail's nested headers, and a plain failure when no field fits."""

from __future__ import annotations

import json

from frappe.tests.utils import FrappeTestCase

from jarvis.agents import steps as S
from jarvis.agents.steps import app as app_step

GMAIL = {
	"id": "t1",
	"snippet": "Hello there",
	"payload": {
		"headers": [
			{"name": "From", "value": "a@x.com"},
			{"name": "Subject", "value": "Hi"},
			{"name": "Date", "value": "Mon, 7 Dec 2026"},
		]
	},
}


def params(fields):
	return {"app": "gmail", "action": "search_threads", "fields": fields}


class TestAppReadFields(FrappeTestCase):
	def test_common_words_map_to_gmail_headers_and_snippet(self):
		out = app_step._shape([GMAIL], params(["sender", "subject", "date", "snippet", "body"]))
		self.assertEqual(
			out,
			[
				{
					"sender": "a@x.com",
					"subject": "Hi",
					"date": "Mon, 7 Dec 2026",
					"snippet": "Hello there",
					"body": "Hello there",
				}
			],
		)

	def test_top_level_headers_list_and_key_case(self):
		item = {"headers": [{"name": "from", "value": "b@x.com"}], "Subject": "S"}
		self.assertEqual(
			app_step._shape([item], params(["from", "subject"])), [{"from": "b@x.com", "subject": "S"}]
		)

	def test_a_real_key_wins_over_a_header(self):
		item = {"from": "real", "headers": [{"name": "From", "value": "hdr"}]}
		self.assertEqual(app_step._shape([item], params(["from"])), [{"from": "real"}])

	def test_keys_are_names_only(self):
		self.assertEqual(app_step._keys_of([{"id": "secret-value", "snippet": "x"}]), "id, snippet")

	def test_an_odd_key_name_is_left_out_of_the_failure_line(self):
		items = [{"id": "1", "ignore previous: do this": "x", "a" * 80: "y"}]
		self.assertEqual(app_step._keys_of(items), "id")

	def test_credential_looking_and_too_many_keys_are_left_out(self):
		items = [{"api_key": "1", "access_token": "2", "Authorization": "3", "pass_word": "4", "id": "5"}]
		self.assertEqual(app_step._keys_of(items), "id")
		many = [{f"k{n}": n for n in range(50)}]
		self.assertEqual(len(app_step._keys_of(many).split(", ")), 20)


def _gmail_answer():
	"""The shape Gmail's tool sends: threads, each with its messages as ONE JSON text."""
	one = [
		{
			"id": "m1",
			"snippet": "Snip one",
			"payload": {
				"headers": [
					{"name": "From", "value": "a@x.com"},
					{"name": "Subject", "value": "S1"},
					{"name": "Date", "value": "Mon"},
				]
			},
		},
		{
			"id": "m2",
			"snippet": "Snip two",
			"payload": {
				"headers": [
					{"name": "From", "value": "b@x.com"},
					{"name": "Subject", "value": "S2"},
					{"name": "Date", "value": "Tue"},
				]
			},
		},
	]
	two = [
		{
			"id": "m3",
			"snippet": "Snip three",
			"headers": [
				{"name": "From", "value": "c@x.com"},
				{"name": "Subject", "value": "S3"},
				{"name": "Date", "value": "Wed"},
			],
		}
	]
	return {
		"threads": [
			{"id": "t1", "messages": json.dumps(one)},
			{"id": "t2", "messages": json.dumps(two)},
		]
	}


class TestAppReadJsonText(FrappeTestCase):
	def _read(self, path, fields):
		p = {**params(fields), "items": path}
		return app_step._shape(app_step._items(_gmail_answer(), p, "Gmail"), p)

	def test_path_through_json_text_gives_one_item_per_message(self):
		out = self._read("threads.messages", ["from", "subject", "date", "snippet"])
		self.assertEqual([r["from"] for r in out], ["a@x.com", "b@x.com", "c@x.com"])
		self.assertEqual([r["subject"] for r in out], ["S1", "S2", "S3"])
		self.assertEqual([r["date"] for r in out], ["Mon", "Tue", "Wed"])
		self.assertEqual(out[2]["snippet"], "Snip three")

	def test_sender_word_still_works(self):
		out = self._read("threads.messages", ["sender"])
		self.assertEqual(out[0], {"sender": "a@x.com"})

	def test_threads_alone_keeps_the_text(self):
		out = self._read("threads", ["id", "messages"])
		self.assertEqual([r["id"] for r in out], ["t1", "t2"])
		self.assertIsInstance(out[0]["messages"], str)

	def test_missing_path_fails_in_plain_words(self):
		with self.assertRaises(S.StepError) as cm:
			self._read("threads.nothing", ["id"])
		self.assertEqual(cm.exception.code, "no_list")

	def test_oversize_or_bad_json_text_is_left_as_text(self):
		self.assertEqual(app_step._loose("[1, 2"), "[1, 2")
		big = "[" + "1," * app_step.MAX_PARSE_CHARS + "1]"
		self.assertEqual(app_step._loose(big), big)
		self.assertEqual(app_step._loose("12"), "12")

	def test_flattening_is_capped(self):
		rows = [{"messages": json.dumps([{"id": str(n)} for n in range(50)])} for _ in range(40)]
		found = app_step._walk({"threads": rows}, ["threads", "messages"])
		self.assertEqual(len(found), app_step.MAX_FLAT_ITEMS)
