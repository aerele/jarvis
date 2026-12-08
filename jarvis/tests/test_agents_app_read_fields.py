"""app.read field matching (w71): Gmail's nested headers, and a plain failure when no field fits."""

from __future__ import annotations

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
		self.assertEqual(app_step._keys_of(items), "pass_word, id")
		many = [{f"k{n}": n for n in range(50)}]
		self.assertEqual(len(app_step._keys_of(many).split(", ")), 20)
