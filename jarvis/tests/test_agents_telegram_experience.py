"""The Telegram experience, phase 1: the site's own messages and buttons on Telegram.

Layouts built by the app (``telegram_layouts``), one HTML sender with a plain fallback
(``telegram_out``), routine notices as HTML, a run started by a Telegram button reporting back
to that chat (``run_reply``), the next-step buttons (``telegram_buttons``: every refusal case of
the security model) and the text shortcuts (``telegram_commands``). No model, no job, no real
Telegram: the Bot API is a fake. The code under test commits, so its rows are wiped at the end.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime

from jarvis.agents import channels, run_reply, runner, telegram_buttons, telegram_commands, telegram_out
from jarvis.agents import steps as S
from jarvis.agents import telegram_layouts as layout
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_runner import TestRoutineRunner as _Runner

BUTTON = telegram_buttons.DOCTYPE
LINK = channels.LINK
RUN = "Jarvis Routine Run"
ROUTINE = "Jarvis Routine"
TOKEN = "123456789:AAH" + "x" * 32
SENDER = "5550101"
OTHER_SENDER = "5550102"


class TestTelegramLayouts(FrappeTestCase):
	"""The three layouts and the cutting rules (no database rows)."""

	def test_every_value_is_escaped_and_only_the_layout_adds_markup(self):
		lines = layout.record(
			"Sales Order",
			"SO-<1>",
			"Acme & <i>Co</i>",
			[("Customer", "<b>Acme</b>"), ("Total", 12400.5), ("Paid", True), ("Note", ""), ("Due", None)],
		)
		markup, plain = layout.joined(lines)
		self.assertEqual(lines[0].html, "<b>Sales Order SO-&lt;1&gt;</b>")
		self.assertIn("Acme &amp; &lt;i&gt;Co&lt;/i&gt;", markup)
		self.assertIn("Customer: &lt;b&gt;Acme&lt;/b&gt;", markup)
		self.assertIn("Total: 12400.5", markup)
		self.assertIn("Paid: Yes", markup)
		# Empty values are left out of a record.
		self.assertNotIn("Note", markup)
		self.assertNotIn("Due", markup)
		self.assertEqual(markup.count("<b>"), 1)
		self.assertIn("Customer: <b>Acme</b>", plain)

	def test_a_record_shows_at_most_eight_fields_and_one_line_each(self):
		fields = [(f"F{i}", f"v{i}\nnext") for i in range(12)]
		lines = layout.record("ToDo", "T-1", None, fields)
		self.assertEqual(len(lines), 1 + layout.MAX_FIELDS)
		self.assertTrue(all("\n" not in line.html for line in lines))

	def test_a_list_shows_ten_lines_then_and_n_more(self):
		rows = [(f"SO-{i:04d}", f"{i * 100}") for i in range(14)]
		lines = layout.listing("Open orders", rows)
		self.assertEqual(lines[0].html, "<b>Open orders</b>")
		self.assertEqual(lines[1].plain, "SO-0000 · 0")
		self.assertEqual(len(lines), 1 + 10 + 1)
		self.assertEqual(lines[-1].plain, "and 4 more")
		self.assertEqual(layout.listing("X", rows[:2], total=7)[-1].plain, "and 5 more")

	def test_a_routine_result_keeps_its_line_breaks(self):
		lines = layout.routine_result("Stock report", "Finished.", ["- first", "", "- second"])
		self.assertEqual(layout.joined(lines)[0], "<b>Stock report</b>\nFinished.\n\n- first\n- second")

	def test_a_cut_falls_between_lines_never_inside_markup(self):
		lines = [layout.bold("Head")] + [layout.text(f"line {i} " + "&" * 30) for i in range(300)]
		pieces = layout.split(lines, 500)
		self.assertGreater(len(pieces), 3)
		for piece in pieces:
			markup, _plain = layout.joined(piece)
			self.assertLessEqual(len(markup), 500)
			self.assertEqual(markup.count("<b>"), markup.count("</b>"))
		# A single line longer than the limit is cut as text and escaped again.
		(long,) = [layout.text("<" * 2000)]
		for piece in layout.split([long], 400):
			self.assertLessEqual(len(layout.joined(piece)[0]), 400)

	def test_callback_data_fits_telegram(self):
		for letter in telegram_buttons.VERBS:
			data = f"{telegram_buttons.NAMESPACE}:{letter}:" + "A" * 22
			self.assertLessEqual(len(data.encode()), 64)


class TestTelegramExperience(_Runner):
	"""Reuses the runner fixtures; the inherited tests are dropped below."""

	def setUp(self):
		self.addCleanup(self._wipe)
		super().setUp()
		self.bot_calls: list[tuple[str, dict]] = []
		self.refuse_html = False
		self.next_id = 100
		self._start(patch("jarvis.agents.telegram_out.requests.post", side_effect=self._bot_api))
		self._start(patch("jarvis.agents.channels.requests.get", side_effect=OSError("offline")))
		self._start(patch("jarvis.chat.events.publish_to_user"))
		frappe.db.delete(LINK)
		frappe.db.delete(BUTTON)
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.agent.name)
			doc.update({"telegram_enabled": 1, "telegram_bot_token": TOKEN, "routines_enabled": 1})
			doc.save()
		self.account = frappe.db.get_value(DOCTYPE, self.agent.name, "agent_id")
		self.link(OWNER, SENDER)

	def _wipe(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		frappe.db.delete(BUTTON)
		frappe.db.delete(LINK)
		agents = frappe.get_all(DOCTYPE, pluck="name")
		routines = frappe.get_all(ROUTINE, filters={"agent": ["in", agents or [""]]}, pluck="name")
		runs = frappe.get_all(RUN, filters={"routine": ["in", routines or [""]]}, pluck="name")
		frappe.db.delete("Jarvis Routine Run Step", {"run": ["in", runs or [""]]})
		frappe.db.delete(RUN, {"name": ["in", runs or [""]]})
		frappe.db.delete("Jarvis Routine Step", {"parent": ["in", routines or [""]]})
		frappe.db.delete(ROUTINE, {"name": ["in", routines or [""]]})
		frappe.db.delete("ToDo", {"description": ["like", "afr-%"]})
		frappe.db.delete(DOCTYPE)
		frappe.db.commit()

	# helpers

	def _bot_api(self, url, json=None, timeout=None):
		method = url.rsplit("/", 1)[-1]
		self.bot_calls.append((method, json))
		resp = MagicMock()
		if self.refuse_html and json.get("parse_mode") == "HTML":
			resp.status_code = 400
			resp.json.return_value = {"ok": False, "description": "Bad Request: can't parse entities"}
			return resp
		self.next_id += 1
		resp.status_code = 200
		resp.json.return_value = {"ok": True, "result": {"message_id": self.next_id}}
		return resp

	def link(self, user, sender, status="active"):
		doc = frappe.new_doc(LINK)
		doc.update(
			{
				"channel": "telegram",
				"account": self.account,
				"sender_id": sender,
				"user": user,
				"status": status,
				"linked_at": now_datetime(),
			}
		)
		doc.insert(ignore_permissions=True)
		channels.forget(channels.CHANNEL, self.account, sender)
		return doc.name

	def sends(self):
		return [body for method, body in self.bot_calls if method == "sendMessage"]

	def buttons(self, body) -> dict:
		"""``{label: callback data or url}`` of a sent message."""
		rows = (body.get("reply_markup") or {}).get("inline_keyboard") or []
		return {b["text"]: b.get("callback_data") or b.get("url") for row in rows for b in row}

	def command(self, name, sender=SENDER, signed=None, **over):
		req = {"command": name, "channel": "telegram", "account": self.account, "sender_id": sender, **over}
		frappe.set_user("Guest")
		try:
			return telegram_commands.command(signed or channels.session_key_for(self.account, sender), req)
		finally:
			frappe.set_user("Administrator")

	def press(self, data, message_id, sender=SENDER, signed=None, **over):
		_ns, letter, token = data.split(":", 2)
		req = {
			"channel": "telegram",
			"account": self.account,
			"sender_id": sender,
			"chat_id": sender,
			"message_id": message_id,
			"verb": letter,
			"token": token,
			"is_group": False,
			**over,
		}
		frappe.set_user("Guest")
		try:
			return telegram_buttons.press(signed or channels.session_key_for(self.account, sender), req)
		finally:
			frappe.set_user("Administrator")

	def runs(self, routine):
		return frappe.get_all(RUN, filters={"routine": routine}, pluck="name", order_by="creation asc")

	def notify_routine(self, *templates, title="Stock report", owner=OWNER):
		steps = [self.list_step(), *[("notify.owner", {"template": t}) for t in templates]]
		return self.routine(*steps, title=title, owner=owner)

	def run_now_button(self, routine):
		"""``/routines`` and the Run now button of ``routine`` with its message id."""
		out = self.command("routines")
		self.assertEqual(out, {"ok": True, "sent": True})
		body = self.sends()[-1]
		title = frappe.db.get_value(ROUTINE, routine, "title")
		return self.buttons(body)[f"Run {title}"], self.next_id

	# the HTML sender and the routine notices

	def test_a_switched_off_schedule_says_so_in_the_list(self):
		self.assertEqual(
			telegram_commands._state({"on": False, "when": "Every day at 09:00"}),
			"Every day at 09:00, switched off",
		)
		self.assertEqual(
			telegram_commands._state({"on": True, "when": "Every day at 09:00"}), "Every day at 09:00"
		)
		self.assertEqual(
			telegram_commands._state({"on": False, "when": telegram_commands.MANUAL}),
			telegram_commands.MANUAL,
		)

	def test_a_routine_notice_goes_as_html_with_its_subject_in_bold(self):
		runner._notify(OWNER, self.agent.name, "Routine <Stock>", "Low: 2 items\n<b>Bolt</b> & nut")
		(body,) = self.sends()
		self.assertEqual(body["parse_mode"], "HTML")
		self.assertEqual(body["chat_id"], SENDER)
		self.assertEqual(
			body["text"], "<b>Routine &lt;Stock&gt;</b>\nLow: 2 items\n&lt;b&gt;Bolt&lt;/b&gt; &amp; nut"
		)

	def test_html_refused_by_telegram_goes_again_as_the_plain_lines(self):
		self.refuse_html = True
		self.assertTrue(channels.send(OWNER, self.agent.name, "a & b", subject="Head"))
		first, second = self.sends()
		self.assertEqual(first["parse_mode"], "HTML")
		self.assertNotIn("parse_mode", second)
		self.assertEqual(second["text"], "Head\na & b")

	def test_no_link_no_send(self):
		frappe.db.delete(LINK)
		self.assertFalse(channels.send(OWNER, self.agent.name, "x"))
		self.assertFalse(channels.send(OTHER, self.agent.name, "x"))
		self.assertEqual(self.sends(), [])

	def test_a_url_button_only_on_a_public_https_site(self):
		with patch("jarvis.agents.telegram_out.get_url", return_value="http://site.local/jarvis/agents"):
			self.assertIsNone(telegram_out.url_button("Open in Jarvis", "/jarvis/agents"))
		with patch(
			"jarvis.agents.telegram_out.get_url", return_value="https://erp.example.com/jarvis/agents"
		):
			self.assertEqual(
				telegram_out.url_button("Open in Jarvis", "/jarvis/agents"),
				{"text": "Open in Jarvis", "url": "https://erp.example.com/jarvis/agents"},
			)

	# /routines, Run now, the result back on Telegram, Run again, Show more

	def test_run_now_starts_the_run_and_one_result_comes_back_with_run_again(self):
		routine = self.notify_routine("Report for {title}:\n- first\n- second")
		data, message_id = self.run_now_button(routine)
		listed = self.sends()[-1]
		self.assertIn("<b>Your routines</b>", listed["text"])
		self.assertIn("Stock report · Only when run by hand", listed["text"])
		out = self.press(data, message_id)
		self.assertEqual(out["action"], "reply")
		self.assertEqual(out["text"], "Started Stock report. The result will come here.")
		(run,) = self.runs(routine)
		state = json.loads(frappe.db.get_value(RUN, run, "state_json"))
		self.assertEqual(state[S.TELEGRAM_KEY], {"account": self.account, "sender": SENDER})
		self.assertNotIn(S.CHAT_KEY, state)
		before = len(self.sends())
		runner.execute(run)
		self.assertEqual(frappe.db.get_value(RUN, run, "status"), "completed")
		# ONE message: the notify step skipped Telegram; the result carries its text.
		(result,) = self.sends()[before:]
		self.assertTrue(result["text"].startswith("<b>Stock report</b>\nFinished.\n\n"), result["text"])
		self.assertIn("Report for Stock report:\n- first\n- second", result["text"])
		self.assertEqual(list(self.buttons(result)), ["Run again"])
		# Run again starts the same routine once more.
		again = self.press(self.buttons(result)["Run again"], self.next_id)
		self.assertEqual(again["text"], "Started Stock report. The result will come here.")
		self.assertEqual(len(self.runs(routine)), 2)

	def test_a_long_report_has_show_more_which_sends_the_rest_once(self):
		# Two notices of 20 lines each (one notice keeps at most 1,500 characters).
		parts = ["\n".join(f"Line {i} " + "x" * 60 for i in range(k, k + 20)) for k in (0, 20)]
		routine = self.notify_routine(*parts)
		data, message_id = self.run_now_button(routine)
		self.press(data, message_id)
		(run,) = self.runs(routine)
		runner.execute(run)
		result = self.sends()[-1]
		self.assertLessEqual(len(result["text"]), run_reply.TELEGRAM_FIRST)
		self.assertEqual(list(self.buttons(result)), ["Run again", "Show more"])
		before = len(self.sends())
		out = self.press(self.buttons(result)["Show more"], self.next_id)
		self.assertEqual(out["action"], "done")
		rest = self.sends()[before:]
		self.assertGreaterEqual(len(rest), 1)
		shown = result["text"] + "\n" + "\n".join(b["text"] for b in rest)
		for i in range(40):
			self.assertIn(f"Line {i} ", shown)
		self.assertEqual(
			self.press(self.buttons(result)["Show more"], self.next_id - len(rest))["text"],
			telegram_buttons.USED_TEXT,
		)

	def test_a_waiting_run_says_so_with_the_approval_link(self):
		routine = self.gated()
		data, message_id = self.run_now_button(routine)
		self.press(data, message_id)
		(run,) = self.runs(routine)
		before = len(self.sends())
		with patch("jarvis.agents.telegram_out.get_url", side_effect=lambda p: "https://erp.example.com" + p):
			runner.execute(run)
		(msg,) = self.sends()[before:]
		self.assertIn("Waiting for your approval: 2 item(s).", msg["text"])
		self.assertTrue(
			self.buttons(msg)["Open the approval"].startswith("https://erp.example.com/jarvis/approvals/")
		)

	def test_a_run_from_the_web_or_a_schedule_never_goes_to_telegram_as_a_result(self):
		routine = self.notify_routine("Hello")
		run = runner.start(routine, trigger="manual", run_user=OWNER)
		runner.execute(run)
		# Only the routine's own notice (the bell's twin on Telegram), with no buttons.
		(notice,) = self.sends()
		self.assertNotIn("reply_markup", notice)
		self.assertTrue(notice["text"].startswith("<b>Routine Stock report</b>"))

	def test_a_double_tap_starts_one_run(self):
		routine = self.notify_routine("Hello")
		data, message_id = self.run_now_button(routine)
		self.press(data, message_id)
		self.assertEqual(self.press(data, message_id)["text"], telegram_buttons.USED_TEXT)
		self.assertEqual(len(self.runs(routine)), 1)

	def test_a_refused_start_gives_the_button_back(self):
		routine = self.notify_routine("Hello")
		data, message_id = self.run_now_button(routine)
		with patch(
			"jarvis.agents.runner.door.admit", side_effect=frappe.ValidationError("Out of runs today.")
		):
			out = self.press(data, message_id)
		self.assertEqual(out["text"], "Out of runs today.")
		self.assertEqual(self.runs(routine), [])
		self.assertEqual(self.press(data, message_id)["action"], "reply")
		self.assertEqual(len(self.runs(routine)), 1)

	# every refusal of a press

	def refused(self, out, text=telegram_buttons.NEUTRAL):
		self.assertEqual(out, {"ok": False, "action": "reply", "text": text})

	def test_refusals_change_nothing(self):
		routine = self.notify_routine("Hello")
		data, message_id = self.run_now_button(routine)
		self.link(OTHER, OTHER_SENDER)
		other_key = channels.session_key_for(self.account, OTHER_SENDER)
		cases = {
			"another person presses": dict(sender=OTHER_SENDER),
			"signed with another sender's key": dict(signed=other_key),
			"in a group": dict(is_group=True),
			"in another chat": dict(chat_id="5550999"),
			"on another message": dict(message_id=message_id + 1),
			"another channel": dict(channel="slack"),
			"a malformed token": dict(token="short"),
			"another verb letter": dict(verb="m"),
		}
		for name, over in cases.items():
			with self.subTest(name):
				kw = {k: over.pop(k) for k in ("sender", "signed") if k in over}
				self.refused(self.press(data, over.pop("message_id", message_id), **kw, **over))
		self.assertEqual(self.runs(routine), [])
		row = frappe.get_all(BUTTON, filters={"verb": "run_now"}, fields=["refused_presses", "status"])[0]
		self.assertGreaterEqual(row.refused_presses, 1)
		self.assertEqual(row.status, telegram_buttons.LIVE)

	def test_a_revoked_link_refuses_the_press(self):
		routine = self.notify_routine("Hello")
		data, message_id = self.run_now_button(routine)
		frappe.db.set_value(LINK, {"sender_id": SENDER}, "status", channels.REVOKED)
		self.refused(self.press(data, message_id))
		self.assertEqual(self.runs(routine), [])

	def test_a_relinked_sender_cannot_use_the_old_persons_button(self):
		routine = self.notify_routine("Hello")
		data, message_id = self.run_now_button(routine)
		frappe.db.set_value(LINK, {"sender_id": SENDER}, "user", OTHER)
		self.refused(self.press(data, message_id))

	def test_telegram_off_or_agent_off_refuses(self):
		routine = self.notify_routine("Hello")
		data, message_id = self.run_now_button(routine)
		frappe.db.set_value(DOCTYPE, self.agent.name, "telegram_enabled", 0)
		self.refused(self.press(data, message_id))
		frappe.db.set_value(DOCTYPE, self.agent.name, {"telegram_enabled": 1, "enabled": 0})
		self.refused(self.press(data, message_id), telegram_buttons.CANNOT)
		self.assertEqual(self.runs(routine), [])

	def test_routines_switched_off_refuses(self):
		routine = self.notify_routine("Hello")
		data, message_id = self.run_now_button(routine)
		frappe.db.set_value(DOCTYPE, self.agent.name, "routines_enabled", 0)
		self.refused(self.press(data, message_id), telegram_buttons.CANNOT)

	def test_an_expired_button_is_refused_and_used_up(self):
		routine = self.notify_routine("Hello")
		data, message_id = self.run_now_button(routine)
		frappe.db.set_value(
			BUTTON, {"verb": "run_now"}, "expires_at", add_to_date(now_datetime(), minutes=-1)
		)
		self.refused(self.press(data, message_id), telegram_buttons.EXPIRED)
		self.refused(self.press(data, message_id), telegram_buttons.USED_TEXT)
		self.assertEqual(self.runs(routine), [])

	def test_another_agents_or_persons_routine_is_refused(self):
		second = self.make_agent(tools_json='["get_list"]', schedule_prompt="", agent_name="Second")
		theirs = self.routine(self.list_step(), agent=second.name, title="Not this agent")
		self.share(OTHER)
		owners = self.notify_routine("Hello", title="Owner's own")
		who = {"user": OWNER, "agent": self.agent.name, "account": self.account, "sender": SENDER}
		for routine, user in ((theirs, OWNER), (owners, OTHER)):
			with self.subTest(routine=routine):
				if user == OTHER:
					frappe.db.set_value(LINK, {"sender_id": SENDER}, "user", OTHER)
				name, button = telegram_buttons.make("run_now", routine=routine, **{**who, "user": user})
				frappe.db.set_value(BUTTON, name, {"status": telegram_buttons.LIVE, "message_id": "900"})
				self.refused(self.press(button["callback_data"], 900), telegram_buttons.NOT_YOURS)
				self.assertEqual(self.runs(routine), [])

	def test_a_disabled_user_with_a_kept_link_is_refused(self):
		routine = self.notify_routine("Hello")
		data, message_id = self.run_now_button(routine)
		# A disabled user keeps an active link (it works again once re-enabled, behind the checks).
		self.addCleanup(lambda: frappe.db.set_value("User", OWNER, "enabled", 1))
		frappe.db.set_value("User", OWNER, "enabled", 0)
		self.refused(self.press(data, message_id), telegram_buttons.CANNOT)
		self.assertEqual(self.command("routines"), {"ok": True, "text": telegram_commands.NOT_SET_UP})
		self.assertEqual(self.command("link"), {"ok": True, "text": telegram_commands.NOT_SET_UP})
		self.assertEqual(self.runs(routine), [])

	def test_a_routine_already_running_says_so_and_keeps_the_button(self):
		routine = self.notify_routine("Hello")
		data, message_id = self.run_now_button(routine)
		busy = runner.start(routine, trigger="manual", run_user=OWNER)
		self.refused(self.press(data, message_id), runner.BUSY)
		self.assertEqual(self.runs(routine), [busy])
		row = frappe.get_all(BUTTON, filters={"verb": "run_now"}, fields=["status"])[0]
		self.assertEqual(row.status, telegram_buttons.LIVE)

	def test_the_daily_purge_drops_only_old_buttons(self):
		routine = self.notify_routine("Hello")
		self.run_now_button(routine)
		(name,) = frappe.get_all(BUTTON, pluck="name")
		telegram_buttons.purge()
		self.assertTrue(frappe.db.exists(BUTTON, name))
		frappe.db.set_value(BUTTON, name, "expires_at", add_to_date(now_datetime(), days=-2))
		telegram_buttons.purge()
		self.assertFalse(frappe.db.exists(BUTTON, name))

	# the text shortcuts

	def test_an_unlinked_sender_gets_only_the_hint(self):
		for name in telegram_commands.COMMANDS:
			with self.subTest(name):
				self.assertEqual(self.command(name, sender=OTHER_SENDER), {"ok": True, "text": channels.HINT})
		self.assertEqual(
			self.command("routines", signed=channels.session_key_for(self.account, OTHER_SENDER)),
			{"ok": True, "text": channels.HINT},
		)
		self.assertEqual(self.command("new"), {"ok": True, "text": channels.HINT})
		self.assertEqual(self.command("routines", is_group=True), {"ok": True, "text": channels.HINT})
		self.assertEqual(self.sends(), [])

	def test_link_says_who_and_help_follows_the_switches(self):
		frappe.db.set_value("User", OWNER, "full_name", "Asha")
		self.assertIn("linked to Jarvis as Asha", self.command("link")["text"])
		self.assertNotIn("@", self.command("link")["text"])
		lines = self.command("help")["text"].split("\n")
		self.assertEqual(
			lines,
			[telegram_commands.HELP_ASK, telegram_commands.HELP_READ_ONLY, telegram_commands.HELP_ROUTINES],
		)
		self.assertEqual(self.command("start"), self.command("help"))
		frappe.db.set_value(DOCTYPE, self.agent.name, "routines_enabled", 0)
		self.assertEqual(self.command("help")["text"].split("\n")[2], telegram_commands.HELP_NO_ROUTINES)
		self.assertEqual(self.command("routines"), {"ok": True, "text": telegram_commands.NO_ROUTINES})

	def test_routines_lists_only_the_persons_own_with_at_most_five_run_now(self):
		for i in range(7):
			self.notify_routine("x", title=f"R{i}")
		self.share(OTHER)
		self.link(OTHER, OTHER_SENDER)
		self.assertEqual(self.command("routines"), {"ok": True, "sent": True})
		body = self.sends()[-1]
		self.assertEqual(len(self.buttons(body)), telegram_commands.MAX_RUN_NOW)
		for data in self.buttons(body).values():
			self.assertLessEqual(len(data.encode()), 64)
		# A shared person sees the owner's routines only as templates: none listed for them.
		self.assertEqual(
			self.command("routines", sender=OTHER_SENDER), {"ok": True, "text": telegram_commands.NONE_YET}
		)

	def test_an_agent_without_telegram_answers_not_set_up(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "telegram_enabled", 0)
		self.assertEqual(self.command("routines"), {"ok": True, "text": telegram_commands.NOT_SET_UP})


for _name in [n for n in dir(_Runner) if n.startswith("test_")]:
	setattr(TestTelegramExperience, _name, None) if _name not in TestTelegramExperience.__dict__ else None
