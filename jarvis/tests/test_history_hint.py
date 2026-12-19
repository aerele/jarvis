"""The one-line history hint: told once per session when the agent's session lost this chat's
answered history, and once per new compaction. Fixed strings, fail-open.

Rows live in the test transaction; Redis marks are deleted in tearDown.
"""

import pickle
from unittest import mock

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import history_recall as hr
from jarvis.chat import turn_handler
from jarvis.tests._gateway_fixtures import install_synthetic_runtime_profile

CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
KEY = "agent:main:dashboard:hint-test"


def setUpModule():
	install_synthetic_runtime_profile()


def _compaction(cid: str) -> dict:
	from jarvis.chat.runtime_profile import get_profile

	key = get_profile().message_metadata_key
	return {"role": "system", "content": "[Compaction]", key: {"kind": "compaction", "id": cid}}


class HintCase(FrappeTestCase):
	def setUp(self):
		self.conv = frappe.get_doc({"doctype": CONV, "title": "hint"}).insert(ignore_permissions=True).name
		self.seq = 0

	def tearDown(self):
		for prefix in (hr.HINT_KEY, hr.COMPACTED_KEY):
			frappe.cache().delete_value(prefix + self.conv)

	def _msg(self, role, **kw):
		self.seq += 1
		doc = frappe.get_doc({"doctype": MSG, "conversation": self.conv, "seq": self.seq, "role": role, **kw})
		doc.flags.jarvis_server_write = True
		return doc.insert(ignore_permissions=True)

	def _answered(self):
		self._msg("user", content="Make SO-0042")
		self._msg("assistant", content="Done, SO-0042")

	def _seed(self, content="and now?"):
		return self._msg("user", content=content).name

	def _plan(self, messages, key=KEY, seed=None):
		return hr.plan_hint(self.conv, key, messages, seed or self._seed(), path="pump", run_id="r-1")


class TestPlanHint(HintCase):
	def test_empty_session_with_answered_history_gets_the_line_once_per_session(self):
		self._answered()
		hint, marks = self._plan([])
		self.assertEqual(hint, hr.HINT_EMPTY)
		hr.store_marks(self.conv, marks)
		self.assertEqual(self._plan([]), ("", {}))  # same session: already told
		self.assertEqual(self._plan([], key=KEY + "-new")[0], hr.HINT_EMPTY)  # re-minted session

	def test_only_an_empty_read_counts_as_empty(self):
		# The locked predicate is ``messages == []``: a tail of tool results (a stopped turn
		# with many parallel calls) is a live session, not a lost one.
		self._answered()
		self.assertEqual(self._plan([{"role": "toolResult", "content": "x"}]), ("", {}))

	def test_a_session_that_still_has_the_chat_gets_nothing(self):
		self._answered()
		self.assertEqual(self._plan([{"role": "user", "content": "hi"}]), ("", {}))

	def test_a_failed_read_gets_nothing(self):
		self._answered()
		self.assertEqual(self._plan(None), ("", {}))

	def test_no_answered_history_gets_nothing(self):
		self._msg("user", content="first message, never answered")
		self._msg("assistant", content="", error="provider failed")
		self.assertEqual(self._plan([]), ("", {}))

	def test_only_automated_turns_get_nothing(self):
		self._msg("user", origin="macro", content="automated")
		self._msg("assistant", content="macro reply")
		self.assertEqual(self._plan([]), ("", {}))

	def test_only_rows_before_this_turn_count(self):
		seed = self._seed("first question")
		self._msg("assistant", content="an answer written after the seed")
		self.assertEqual(self._plan([], seed=seed), ("", {}))

	def test_the_answer_must_come_before_the_seed_not_just_exist(self):
		# A person's message answered just before this turn: counts (bound is strict <).
		self._answered()
		seed = self._seed()
		self.assertEqual(self._plan([], seed=seed)[0], hr.HINT_EMPTY)

	def test_unknown_seed_gets_nothing(self):
		self._answered()
		self.assertEqual(self._plan([], seed="no-such-message"), ("", {}))

	def _apply(self, messages):
		msg = "[Context: x]\n\nhello"
		return hr.apply_hint(
			msg,
			("[Context: x]", "\n\nhello"),
			self.conv,
			KEY,
			messages,
			self._seed(),
			path="pump",
			run_id="r-1",
		)

	def test_each_decision_logs_one_info_line_without_the_session_key(self):
		self._answered()
		with mock.patch("jarvis.chat.latency.get_logger") as get_logger:
			sent, marks = self._apply([])
			self.assertIn(hr.HINT_EMPTY, sent)
			hr.store_marks(self.conv, marks)
			self._apply([])
			self._apply([{"role": "user", "content": "x"}, _compaction("c-1")])
		lines = [c.args[0] for c in get_logger.return_value.info.call_args_list]
		self.assertEqual(
			lines,
			[
				f"history_hint kind=empty path=pump run_id=r-1 conversation={self.conv}",
				f"history_hint kind=suppressed path=pump run_id=r-1 conversation={self.conv}",
				f"history_hint kind=compacted path=pump run_id=r-1 conversation={self.conv}",
			],
		)
		self.assertFalse(any(KEY in line for line in lines))

	def test_a_hint_that_cannot_be_placed_logs_unplaced_and_stores_nothing(self):
		self._answered()
		with mock.patch("jarvis.chat.latency.get_logger") as get_logger:
			sent, marks = hr.apply_hint(
				"[Context: x]\n\nhello",
				("[Context: y]", "\n\nhello"),
				self.conv,
				KEY,
				[],
				self._seed(),
				path="legacy",
				run_id="r-2",
			)
		self.assertEqual((sent, marks), ("[Context: x]\n\nhello", {}))
		self.assertEqual(
			[c.args[0] for c in get_logger.return_value.info.call_args_list],
			[f"history_hint kind=unplaced path=legacy run_id=r-2 conversation={self.conv}"],
		)

	def test_no_split_means_no_planning_at_all(self):
		self._answered()
		with mock.patch.object(hr, "plan_hint") as plan:
			self.assertEqual(hr.apply_hint("m", None, self.conv, KEY, [], "x", path="pump"), ("m", {}))
		plan.assert_not_called()

	def test_a_broken_logger_never_costs_the_hint(self):
		self._answered()
		with mock.patch("jarvis.chat.latency.get_logger", side_effect=RuntimeError("log down")):
			self.assertEqual(self._plan([])[0], hr.HINT_EMPTY)

	def test_hint_strings_are_pinned(self):
		self.assertEqual(
			hr.HINT_EMPTY,
			"Earlier messages of this chat are not in your context. If the user refers to them, "
			"call jarvis__get_conversation_history (if it is unavailable, ask the user).",
		)
		self.assertEqual(
			hr.HINT_COMPACTED,
			"Older turns of this chat were summarised. For an exact earlier detail, call "
			"jarvis__get_conversation_history (if it is unavailable, ask the user).",
		)

	def test_a_new_compaction_gets_its_own_line_once(self):
		read = [{"role": "user", "content": "x"}, _compaction("c-1")]
		hint, marks = self._plan(read)
		self.assertEqual(hint, hr.HINT_COMPACTED)
		hr.store_marks(self.conv, marks)
		self.assertEqual(self._plan(read), ("", {}))
		self.assertEqual(self._plan(read + [_compaction("c-2")])[0], hr.HINT_COMPACTED)

	def test_switch_off_means_no_hint(self):
		self._answered()
		for off in ("0", 0, "off", "false"):
			with self.subTest(off=off), mock.patch.dict(frappe.conf, {hr.HINT_FLAG: off}):
				self.assertEqual(self._plan([]), ("", {}))
		with mock.patch.dict(frappe.conf, {hr.HINT_FLAG: 1}):
			self.assertEqual(self._plan([])[0], hr.HINT_EMPTY)

	def test_redis_down_means_no_hint_and_no_error(self):
		self._answered()
		with mock.patch.object(hr, "_get_mark", side_effect=ConnectionError("redis down")):
			self.assertEqual(self._plan([]), ("", {}))

	def test_store_marks_tolerates_redis_down(self):
		with mock.patch.object(hr, "_set_mark", side_effect=ConnectionError("redis down")):
			hr.store_marks(self.conv, {"hint": "t"})  # no raise

	def test_marks_survive_the_watchdog_cache_clear(self):
		hr.store_marks(self.conv, {"hint": "t", "compacted": "c-9"})
		frappe.clear_cache()
		self.assertEqual(hr._get_mark(hr.HINT_KEY + self.conv), "t")
		self.assertEqual(hr._get_mark(hr.COMPACTED_KEY + self.conv), "c-9")

	def test_a_mark_another_worker_wrote_is_seen(self):
		# A miss must not stick in this request's local cache.
		self.assertIsNone(hr._get_mark(hr.HINT_KEY + self.conv))
		this_request = dict(frappe.local.cache)
		hr.store_marks(self.conv, {"hint": "t"})  # written by another worker ...
		frappe.local.cache.clear()
		frappe.local.cache.update(this_request)  # ... so this request's local view is unchanged
		self.assertEqual(hr._get_mark(hr.HINT_KEY + self.conv), "t")

	def test_a_mark_that_does_not_unpickle_reads_as_none(self):
		# An older raw write: the hint may show once more, never an error.
		with mock.patch.object(frappe.cache(), "get_value", side_effect=pickle.UnpicklingError("raw")):
			self.assertIsNone(hr._get_mark(hr.HINT_KEY + self.conv))


class TestPlaceHint(HintCase):
	def test_line_goes_between_head_and_rest(self):
		msg = "[Context: x]\n\nhello"
		self.assertEqual(
			hr.place_hint(msg, ("[Context: x]", "\n\nhello"), hr.HINT_EMPTY),
			"[Context: x]\n\n" + hr.HINT_EMPTY + "\n\nhello",
		)

	def test_no_hint_or_no_exact_split_leaves_the_message_unchanged(self):
		msg = "[Context: x]\n\nhello"
		self.assertIs(hr.place_hint(msg, ("[Context: x]", "\n\nhello"), ""), msg)
		self.assertIs(hr.place_hint(msg, None, hr.HINT_EMPTY), msg)
		self.assertIs(hr.place_hint(msg, ("[Context: y]", "\n\nhello"), hr.HINT_EMPTY), msg)


class TestAssembleSplit(HintCase):
	def _assemble(self, content):
		msg = self._msg("user", content=content)
		conv = frappe.get_doc(CONV, self.conv)
		return turn_handler.assemble_prompt(
			conv,
			message_id=msg.name,
			conversation_id=self.conv,
			context={},
			attachments=[],
			user="Administrator",
		)

	def test_the_split_joins_back_to_the_sent_message_and_no_marker_leaks(self):
		ap = self._assemble("what did we do yesterday?")
		self.assertNotIn("\x00", ap.user_message)
		self.assertIsNotNone(ap.hint_split)
		head, rest = ap.hint_split
		self.assertNotIn("\x00", head + rest)
		self.assertEqual(head + rest, ap.user_message)
		self.assertTrue(head.startswith("[Context:") or "[Context:" in head)
		self.assertTrue(head.rstrip().endswith("]"))
		self.assertTrue(rest.endswith("what did we do yesterday?"))

	def test_placed_hint_sits_after_the_context_bracket(self):
		ap = self._assemble("hello again")
		sent = hr.place_hint(ap.user_message, ap.hint_split, hr.HINT_EMPTY)
		self.assertIn("]\n\n" + hr.HINT_EMPTY + "\n\nhello again", sent)
