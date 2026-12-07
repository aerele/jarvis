"""Check the watch (wave 18 follow-up): an app event routine reads its app once, for real,
when the screen asks right after a save (``check_routine_watch``) and when it is switched on,
so a watch that could never start a run is caught while the person is there; a poll that
later finds no usable list tells the owner once, after ``BAD_POLLS_BEFORE_NOTE`` in a row.

F-B1: nothing raises after a real read. A refused switch on leaves the routine off and
answers; a row the read wrote (a renewed sign-in token) is still there at the end of the
request, on every switch-on path. F-B2: the save itself reads no app.

The broker is mocked at the seam the app event tests use (``broker._resolve_row`` and
``broker.call``); no app is connected on a test site. Nothing is committed."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import get_datetime, now_datetime

from jarvis.agents import api_routines, routine_store, self_routines, start_controls, trigger_apps
from jarvis.tests import test_agents_start_controls as controls_tests
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as
from jarvis.tests.test_agents_trigger_kinds import KindsCase

ROUTINE = "Jarvis Routine"
SETTINGS = {"app": "gmail", "action": "search_threads", "args": {"query": "from:shop"}}


def answer(content) -> dict:
	"""A broker answer whose data is ``content``."""
	return {"ok": True, "result": {"structuredContent": content}}


GOOD = answer({"threads": [{"id": "t1", "subject": "A"}, {"id": "t2", "subject": "B"}], "next": "x"})
# Answers the auto-find cannot use (the gap this closes).
BAD = {
	"two lists": answer({"a": [{"id": 1}], "b": [{"id": 2}]}),
	"a nested list": answer({"data": {"items": [{"id": 1}]}}),
	"items with no id": answer({"threads": [{"subject": "x"}]}),
	"plain values": answer({"threads": ["a", "b"]}),
	"not data": {"ok": True, "result": {"content": [{"type": "text", "text": "Found 3 threads"}]}},
	"no list at all": answer({"count": 0}),
}


class TestAppWatch(KindsCase):
	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.agents.agent_apps.keys", return_value=["gmail"]))
		ready = [{"connector": "c-gmail", "key": "gmail", "label": "Gmail"}]
		self._start(patch("jarvis.agents.agent_apps.connected_apps", return_value=ready))
		rows = {"c-gmail": {k: controls_tests.APP_ROW[k] for k in ("allowed_actions", "tools_cache")}}
		self._start(patch.object(start_controls, "_connector_rows", return_value=rows))
		row = frappe._dict(controls_tests.APP_ROW)
		self._start(patch("jarvis.connectors.broker._resolve_row", return_value=row))
		self.call = self._start(patch("jarvis.connectors.broker.call", return_value=GOOD))
		self.note = self._start(patch("jarvis.agents.triggers.note_skipped"))
		hour = now_datetime().strftime("%Y%m%d%H")
		key = frappe.cache.make_key(trigger_apps.WATCH_KEY.format(owner=OWNER, hour=hour))
		frappe.cache.delete(key)
		self.addCleanup(frappe.cache.delete, key)
		self.name = self.routine(enabled=False)

	def save(self, settings=None) -> dict:
		"""The screen's save, then its check of the watch: the StartDTO with the check's
		``watch``. The save itself reads no app (F-B2)."""
		with _as(OWNER):
			reads = self.call.call_count
			data = api_routines.set_routine_start(self.name, "app_event", settings or SETTINGS)["data"]
			self.assertIsNone(data["watch"])
			self.assertEqual(self.call.call_count, reads)
			data["watch"] = api_routines.check_routine_watch(self.name)["data"]["watch"]
		return data

	def switch_on(self) -> dict:
		with _as(OWNER):
			return api_routines.set_routine_enabled(self.name, 1)["data"]

	def refused_on(self) -> str:
		"""A switch on that the read refused: an answer, never an error; the routine stays off."""
		with _as(OWNER):
			data = self.request(lambda: api_routines.set_routine_enabled(self.name, 1))["data"]
		self.assertEqual(data["enabled"], 0)
		self.assertEqual(set(data["watch"]), {"ok", "code", "count", "text"})
		self.assertFalse(data["watch"]["ok"])
		self.assertIsNone(data["watch"]["count"])
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "enabled"), 0)
		return data["watch"]["text"]

	def request(self, fn):
		"""Run ``fn`` the way Frappe ends a request: a raise rolls back what it wrote (here to a
		savepoint, so the test's own rows stay), a return keeps it."""
		point = f"req_{frappe.generate_hash(length=8)}"
		frappe.db.savepoint(point)
		try:
			return fn()
		except Exception:
			frappe.db.rollback(save_point=point)
			raise

	def renewing(self, answer) -> str:
		"""The read writes a row, as a sign-in renewal does (``mcp_oauth_store.save_token``,
		no commit), then answers ``answer``. Returns the row's marker."""
		marker = f"renewed-{frappe.generate_hash(length=10)}"

		def call(app, action, args):
			frappe.get_doc({"doctype": "ToDo", "description": marker}).insert(ignore_permissions=True)
			return answer

		self.call.side_effect = call
		return marker

	def kept(self, marker) -> bool:
		return bool(frappe.db.exists("ToDo", {"description": marker}))

	def row(self):
		return frappe.db.get_value(
			ROUTINE,
			self.name,
			["name", "agent", "routine_owner", "trigger_config", "trigger_state"],
			as_dict=True,
		)

	def state(self) -> dict | None:
		raw = frappe.db.get_value(ROUTINE, self.name, "trigger_state")
		return json.loads(raw) if raw else None

	# at save

	def test_a_save_reads_the_app_once_and_says_what_it_sees(self):
		data = self.save()
		self.assertEqual(
			data["watch"],
			{
				"ok": True,
				"code": "ok",
				"count": 2,
				"text": "Jarvis can see 2 items there now. New ones will start this routine.",
			},
		)
		self.call.assert_called_once_with("gmail", "search_threads", {"query": "from:shop"})
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "enabled"), 0)
		self.assertIsNone(self.state())  # the check after a save keeps nothing
		self.assertEqual(self.runs(self.name), [])  # and never starts a run
		with _as(OWNER):
			self.assertNotIn("watch", api_routines.get_routine_start(self.name)["data"])

	def test_one_item_and_no_items_have_their_own_words(self):
		self.call.return_value = answer({"threads": [{"id": "t1"}]})
		self.assertEqual(
			self.save()["watch"]["text"], "Jarvis can see 1 item there now. New ones will start this routine."
		)
		self.call.return_value = answer({"threads": []})
		watch = self.save({**SETTINGS, "args": {"query": "none"}})["watch"]
		self.assertEqual(
			watch,
			{
				"ok": True,
				"code": "empty",
				"count": 0,
				"text": "There is nothing there now. New items will start this routine.",
			},
		)

	def test_an_answer_with_no_usable_list_saves_off_with_a_warning_and_cannot_switch_on(self):
		for why, bad in BAD.items():
			with self.subTest(why=why):
				self.call.return_value = bad
				data = self.save({**SETTINGS, "args": {"query": why}})
				self.assertEqual(
					data["watch"],
					{"ok": False, "code": "no_list", "count": None, "text": trigger_apps.NO_LIST},
				)
				self.assertEqual((data["kind"], data["enabled"]), ("app_event", 0))
				self.assertEqual(self.refused_on(), trigger_apps.NO_LIST)
		self.assertEqual(
			trigger_apps.NO_LIST,
			"Jarvis could not find a list of items in what this app sends back. Pick another thing to watch.",
		)
		self.assertEqual(self.runs(self.name), [])

	def test_an_app_that_cannot_be_reached_does_not_block_the_save_and_a_retry_works(self):
		said = trigger_apps.UNREACHABLE.format("gmail")
		self.assertEqual(said, "Jarvis could not reach gmail just now. Try again in a few minutes.")
		for error in ("rate_limited", "reauth_required", "connector_disabled"):
			with self.subTest(error=error):
				self.call.return_value = {"ok": False, "error": {"code": error, "message": "app text"}}
				data = self.save({**SETTINGS, "args": {"query": error}})
				self.assertEqual(
					data["watch"], {"ok": False, "code": "unreachable", "count": None, "text": said}
				)
				self.assertEqual((data["kind"], data["enabled"]), ("app_event", 0))
				self.assertEqual(self.refused_on(), said)
		self.call.return_value = GOOD
		self.assertEqual(self.switch_on()["watch"]["code"], "ok")

	# at switch on

	def test_switch_on_reads_once_and_what_it_saw_is_old_news(self):
		self.save()
		self.call.reset_mock()
		before = now_datetime()
		data = self.switch_on()
		self.assertEqual(
			data["watch"]["text"], "Jarvis can see 2 items there now. New ones will start this routine."
		)
		self.call.assert_called_once()
		self.assertEqual(self.state(), {"cursor": None, "seen": ["t1", "t2"]})
		next_poll = get_datetime(frappe.db.get_value(ROUTINE, self.name, "next_run_at"))
		self.assertGreaterEqual(next_poll, before + timedelta(minutes=trigger_apps.EVERY_MINUTES - 1))
		self.assertEqual(self.runs(self.name), [])  # the check never starts a run
		# The next poll starts runs only for what is new since the check.
		self.call.return_value = answer(
			{"threads": [{"id": "t1"}, {"id": "t2"}, {"id": "t3", "subject": "C"}]}
		)
		with (
			patch("jarvis.agents.door.check"),
			patch("jarvis.agents.triggers._start", return_value="started") as start,
		):
			self.assertEqual(trigger_apps.poll(self.row()), 1)
		self.assertEqual(start.call_args.args[3]["data"], {"id": "t3", "subject": "C"})

	def test_switching_off_answers_no_watch(self):
		self.save()
		self.switch_on()
		with _as(OWNER):
			data = api_routines.set_routine_enabled(self.name, 0)["data"]
		self.assertIsNone(data["watch"])

	def test_checks_count_against_a_per_person_budget(self):
		with patch.object(trigger_apps, "WATCH_CHECKS_PER_HOUR", 2):
			self.assertEqual(self.save()["watch"]["code"], "ok")
			self.assertEqual(self.switch_on()["watch"]["code"], "ok")
			with _as(OWNER):
				api_routines.set_routine_enabled(self.name, 0)
			self.assertEqual(self.refused_on(), trigger_apps.TOO_OFTEN)
			data = self.save({**SETTINGS, "args": {"query": "again"}})
		self.assertEqual(data["watch"]["code"], "too_often")
		self.assertEqual(
			data["watch"]["text"], "Jarvis checked your apps too often in the last hour. Try again later."
		)
		self.assertEqual(self.call.call_count, 2)  # an over-budget check reads nothing

	# at poll time

	def poll(self) -> int:
		with (
			patch("jarvis.agents.door.check"),
			patch("jarvis.agents.triggers._start", return_value="started"),
		):
			return trigger_apps.poll(self.row())

	def test_a_poll_that_loses_the_list_tells_the_owner_from_the_third_and_stays_on(self):
		self.save()
		self.switch_on()
		self.call.return_value = BAD["a nested list"]
		for n in range(1, trigger_apps.BAD_POLLS_BEFORE_NOTE + 2):
			self.assertEqual(self.poll(), 0)
			self.assertEqual(self.state(), {"cursor": None, "seen": ["t1", "t2"], "bad": n})  # nothing lost
			# from the 3rd on every bad poll asks; note_skipped sends one a day per routine
			self.assertEqual(self.note.call_count, max(0, n - trigger_apps.BAD_POLLS_BEFORE_NOTE + 1))
		reason = self.note.call_args.args[2]
		self.assertEqual(reason, trigger_apps.CHANGED_ANSWER.format("gmail"))
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "enabled"), 1)
		# The app answers as before again: the count clears and new items start runs.
		self.call.return_value = answer({"threads": [{"id": "t2"}, {"id": "t3"}]})
		self.assertEqual(self.poll(), 1)
		self.assertNotIn("bad", self.state())

	def test_a_poll_with_no_list_at_all_is_an_empty_answer_not_a_change(self):
		self.save()
		self.switch_on()
		self.call.return_value = answer({"resultSizeEstimate": 0})  # apps often leave out an empty list
		self.assertEqual(self.poll(), 0)
		self.assertNotIn("bad", self.state())
		self.note.assert_not_called()

	def test_a_first_poll_that_finds_no_list_is_still_a_first_poll_later(self):
		frappe.db.set_value(
			ROUTINE, self.name, {"trigger_type": "app_event", "trigger_config": json.dumps(SETTINGS)}
		)
		self.call.return_value = BAD["two lists"]
		self.assertEqual(self.poll(), 0)
		self.assertEqual(self.state()["bad"], 1)
		self.call.return_value = GOOD
		self.assertEqual(self.poll(), 0)  # what is there now is old news, as on any first poll
		self.assertEqual(self.state(), {"cursor": None, "seen": ["t1", "t2"]})

	def test_an_unexpected_error_in_the_check_never_blocks_the_save(self):
		with patch.object(trigger_apps, "_payload", side_effect=RecursionError):
			data = self.save()
			self.assertEqual(data["watch"]["code"], "unreachable")
			self.assertEqual((data["kind"], data["enabled"]), ("app_event", 0))
			self.assertEqual(self.refused_on(), trigger_apps.UNREACHABLE.format("gmail"))

	def test_switch_on_with_routine_store_runs_the_same_check(self):
		self.save()
		self.call.return_value = BAD["items with no id"]
		self.request(lambda: routine_store.set_enabled(self.name, True, owner=OWNER))
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "enabled"), 0)
		self.assertEqual(
			trigger_apps.take_watch(self.name),
			{"ok": False, "code": "no_list", "count": None, "text": trigger_apps.NO_LIST},
		)

	# F-B1: a refused read never rolls back what the read wrote

	def test_a_refused_switch_on_keeps_the_renewed_token_on_the_api(self):
		self.save()
		for why, answer_ in (("no list", BAD["two lists"]), ("unreachable", {"ok": False, "error": {}})):
			with self.subTest(why=why):
				marker = self.renewing(answer_)
				self.refused_on()  # no raise after the read; the routine is off
				self.assertTrue(self.kept(marker))
				self.assertIsNone(self.state())
				self.assertIsNone(frappe.db.get_value(ROUTINE, self.name, "next_run_at"))

	def test_a_refused_switch_on_keeps_the_renewed_token_through_routine_store(self):
		self.save()
		marker = self.renewing(BAD["no list at all"])
		frappe.db.set_value(ROUTINE, self.name, "failed_runs", 2, update_modified=False)
		self.request(lambda: routine_store.set_enabled(self.name, True, owner=OWNER))
		self.assertTrue(self.kept(marker))
		stored = frappe.db.get_value(ROUTINE, self.name, ["enabled", "failed_runs"], as_dict=True)
		self.assertEqual((stored.enabled, stored.failed_runs), (0, 2))  # off, and its count as it was
		self.assertFalse(trigger_apps.take_watch(self.name)["ok"])

	def test_a_refused_switch_on_from_the_chat_card_answers_off_and_keeps_the_token(self):
		self.save()
		marker = self.renewing(BAD["plain values"])
		seen = str(frappe.db.get_value(ROUTINE, self.name, "modified"))
		call = {"action": "on", "routine": self.name, "agent": self.agent.name, "seen": seen}
		with _as(OWNER):
			out = self.request(lambda: self_routines.apply(call))
		self.assertEqual(
			out, {"name": self.name, "enabled": 0, "note": f"{trigger_apps.NO_LIST} The routine is off."}
		)
		self.assertTrue(self.kept(marker))
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "enabled"), 0)
		# A good read switches it on, with the usual words.
		self.call.side_effect = None
		self.call.return_value = GOOD
		call["seen"] = str(frappe.db.get_value(ROUTINE, self.name, "modified"))
		with _as(OWNER):
			out = self_routines.apply(call)
		self.assertEqual((out["enabled"], out["note"]), (1, "Switched on."))

	def test_the_chat_card_reads_no_app_before_confirm(self):
		self.save()
		self.call.reset_mock()
		with (
			patch("jarvis.agents.self_routines.chat_scope", return_value=(self.agent.name, OWNER)),
			patch("jarvis.agents.self_routines.refuse_main_chat"),
			_as(OWNER),
		):
			sealed = self_routines.precheck("on", {"routine": self.name})
		self.assertEqual(sealed["action"], "on")
		self.call.assert_not_called()  # the read happens once, at Confirm (apply)

	def test_a_refused_switch_on_from_the_desk_says_why_and_keeps_the_token(self):
		self.save()
		marker = self.renewing(BAD["a nested list"])
		doc = frappe.get_doc(ROUTINE, self.name)  # to save it as the desk does
		doc.enabled = 1
		with patch("frappe.msgprint") as said:
			self.request(doc.save)
		said.assert_any_call(f"{trigger_apps.NO_LIST} The routine is off.")
		self.assertTrue(self.kept(marker))
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "enabled"), 0)

	def test_a_new_watch_while_on_that_the_read_refuses_ends_off_and_keeps_the_token(self):
		self.save()
		self.switch_on()
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "enabled"), 1)
		marker = self.renewing(BAD["two lists"])
		doc = frappe.get_doc(ROUTINE, self.name)  # only the desk changes a watch while it is on
		doc.trigger_config = json.dumps({**SETTINGS, "args": {"query": "other"}})
		with patch("frappe.msgprint"):
			self.request(doc.save)
		self.assertTrue(self.kept(marker))
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "enabled"), 0)
		self.assertIsNone(self.state())

	def test_the_check_after_a_save_keeps_the_token_of_a_refused_read(self):
		self.save()
		marker = self.renewing(BAD["not data"])
		with _as(OWNER):
			data = self.request(lambda: api_routines.check_routine_watch(self.name))["data"]
		self.assertEqual(data["watch"]["code"], "no_list")
		self.assertTrue(self.kept(marker))

	def test_the_check_after_a_save_is_owner_only_and_null_for_other_kinds(self):
		with _as(OWNER):
			api_routines.set_routine_start(self.name, "manual", {})
			self.assertIsNone(api_routines.check_routine_watch(self.name)["data"]["watch"])
		self.call.assert_not_called()
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_routines.check_routine_watch(self.name)

	def test_a_refusal_before_any_read_still_raises(self):
		self.save()
		self.call.reset_mock()
		with (
			patch.object(trigger_apps, "MAX_ENABLED_PER_OWNER", 0),
			_as(OWNER),
			self.assertRaises(frappe.ValidationError),
		):
			api_routines.set_routine_enabled(self.name, 1)
		self.call.assert_not_called()
