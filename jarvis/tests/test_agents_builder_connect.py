"""BLD-4 (M-131, U22): the builder card lists the apps its job needs that the person has not
connected, so the card can draw a [Connect <App>] button and Telegram can say where to connect.

``connect`` is a list of ``{connector, label, ready}``. ``connector`` is the app KEY (the one an
agent's list and ``list_my_apps`` use), never a connector row name. Only the caller's own
readiness counts. Fakes only: no connector is read, nothing is saved."""

from __future__ import annotations

import json
from unittest.mock import patch

from frappe.tests.utils import FrappeTestCase

from jarvis.agents import agent_apps, builder, telegram_cards

READY = [{"connector": "ROW-SOMEONE-ELSE-1", "key": "gmail", "label": "Gmail"}]
LABELS = {"gmail": "Gmail", "slack": "Slack", "zoho": "Zoho Books"}


def fake_labels(keys):
	return {k: LABELS.get(k, k) for k in keys}


def step(app, name="app.read"):
	return {"step": name, "params_json": json.dumps({"app": app, "action": "list"})}


class ConnectCase(FrappeTestCase):
	def setUp(self):
		super().setUp()
		for name, new in (("connected_apps", lambda: READY), ("labels", fake_labels)):
			patcher = patch.object(agent_apps, name, new)
			patcher.start()
			self.addCleanup(patcher.stop)


class TestConnectRows(ConnectCase):
	def test_only_apps_that_are_not_ready_are_listed(self):
		rows = agent_apps.connect_rows(["gmail", "slack"])
		self.assertEqual(rows, [{"connector": "slack", "label": "Slack", "ready": False}])

	def test_nothing_to_connect_gives_an_empty_list(self):
		self.assertEqual(agent_apps.connect_rows(["gmail"]), [])
		self.assertEqual(agent_apps.connect_rows([]), [])

	def test_the_row_carries_the_key_never_a_connector_row_name(self):
		rows = agent_apps.connect_rows(["slack", "zoho"])
		for row in rows:
			self.assertEqual(set(row), {"connector", "label", "ready"})
		self.assertNotIn("ROW-SOMEONE-ELSE-1", json.dumps(rows))
		self.assertEqual([r["connector"] for r in rows], ["slack", "zoho"])

	def test_a_repeated_or_bad_key_is_listed_once_or_dropped(self):
		rows = agent_apps.connect_rows(["slack", "slack", None, "", 7])
		self.assertEqual([r["connector"] for r in rows], ["slack"])

	def test_an_unreadable_connector_list_shows_no_button_and_does_not_raise(self):
		with (
			patch.object(agent_apps, "connected_apps", side_effect=RuntimeError("down")),
			patch("frappe.log_error") as logged,
		):
			self.assertEqual(agent_apps.connect_rows(["slack"]), [])
		logged.assert_called_once()


class TestCardPart(ConnectCase):
	def test_the_key_is_absent_when_everything_is_ready(self):
		self.assertEqual(builder._connect_part(["gmail"]), {})

	def test_the_key_holds_the_rows_when_an_app_is_missing(self):
		part = builder._connect_part(["gmail", "slack"])
		self.assertEqual(part, {"connect": [{"connector": "slack", "label": "Slack", "ready": False}]})

	def test_a_routine_needs_each_app_step_and_an_app_event_start(self):
		steps = [step("slack"), step("zoho", "app.read"), {"step": "think.json", "params_json": "{}"}]
		self.assertEqual(builder._routine_app_keys({"trigger_type": "manual"}, steps), ["slack", "zoho"])
		event = {"trigger_type": "app_event", "trigger_config": json.dumps({"app": "gmail", "action": "x"})}
		self.assertEqual(builder._routine_app_keys(event, []), ["gmail"])

	def test_a_broken_params_text_is_skipped_not_raised(self):
		steps = [{"step": "app.read", "params_json": "{not json"}, {"step": "app.read", "params_json": "[]"}]
		keys = builder._routine_app_keys({"trigger_type": "manual"}, steps)
		self.assertEqual(builder._connect_part(keys), {})


class TestTelegramLine(ConnectCase):
	def card(self, connect):
		return {
			"kind": "routine",
			"action": "create",
			"title": "Mail follow-up",
			"trigger": {"text": "Every day"},
			"steps": ["Read the mail"],
			"connect": connect,
		}

	def test_a_missing_app_gets_one_plain_line_and_no_button(self):
		text = telegram_cards.self_card_text(
			self.card([{"connector": "slack", "label": "Slack", "ready": False}])
		)
		self.assertIn("Needs Slack: connect it in Jarvis.", text.splitlines())
		self.assertEqual(sum("Needs" in line for line in text.splitlines()), 1)

	def test_the_label_is_escaped(self):
		text = telegram_cards.self_card_text(
			self.card([{"connector": "x", "label": "<b>A&B</b>", "ready": False}])
		)
		self.assertIn("Needs &lt;b&gt;A&amp;B&lt;/b&gt;: connect it in Jarvis.", text)

	def test_no_line_when_nothing_is_missing_or_it_is_ready(self):
		for connect in (None, [], [{"connector": "slack", "label": "Slack", "ready": True}]):
			card = self.card(connect)
			if connect is None:
				del card["connect"]
			self.assertNotIn("Needs", telegram_cards.self_card_text(card))
