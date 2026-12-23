"""Guards of the daily turn cleanup (jarvis.chat.turn_retention).

Each old turn below is protected by exactly one rule; deleting it would break a reader
that still needs it (retry, sidebar streaming chip, shared chats, macros, support reports,
an unfinished effect). One turn has no protection and must be the only one picked.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import admission, turn_retention

P = "trt-"


def _clean():
	for table, col in (
		("Jarvis Turn Effect", "turn"),
		("Jarvis Chat Turn", "name"),
		("Jarvis Chat Message", "name"),
		("Jarvis Macro Run", "name"),
		("Jarvis Conversation", "name"),
	):
		frappe.db.sql(f"DELETE FROM `tab{table}` WHERE `{col}` LIKE %s", (P + "%",))
	frappe.db.commit()  # the job under test commits per batch, so fixtures must be committed too


class TestTurnRetention(FrappeTestCase):
	def setUp(self):
		_clean()
		self.old = frappe.utils.add_days(frappe.utils.now_datetime(), -40)
		self.cutoff = frappe.utils.add_days(frappe.utils.now_datetime(), -30)

	def tearDown(self):
		_clean()

	def _chat(
		self,
		case: str,
		*,
		newer_turn=True,
		state="done",
		done_at=None,
		collab="",
		reply_streaming=0,
		reply_recovering=0,
		reply_error="",
		failed_reply_after_seed=False,
		live_macro="",
		effect_status="done",
		user_before_reply=False,
	) -> str:
		"""One chat with an old turn named trt-<case>, plus (by default) a newer turn."""
		conv = f"{P}c-{case}"
		frappe.db.sql(
			"INSERT INTO `tabJarvis Conversation` (name, title, status, owner, creation, modified)"
			" VALUES (%s, 'retention test', 'Active', 'Administrator', %s, %s)",
			(conv, self.old, self.old),
		)
		self._msg(conv, f"{P}u-{case}", 1, "user")
		if user_before_reply:  # the turn's seed is then not the message just before its reply
			self._msg(conv, f"{P}ub-{case}", 2, "user")
		self._msg(conv, f"{P}a-{case}", 3, "assistant", streaming=reply_streaming, error=reply_error)
		if reply_recovering:
			frappe.db.sql(
				"UPDATE `tabJarvis Chat Message` SET recovering = 1 WHERE name = %s", (f"{P}a-{case}",)
			)
		if failed_reply_after_seed:
			self._msg(conv, f"{P}f-{case}", 4, "assistant", error="model failed")
		turn = f"{P}{case}"
		self._turn(turn, conv, state, f"{P}u-{case}", f"{P}a-{case}", done_at or self.old, self.old, collab)
		frappe.db.sql(
			"INSERT INTO `tabJarvis Turn Effect` (name, turn, effect_name, status, creation, modified)"
			" VALUES (%s, %s, 'usage', %s, %s, %s)",
			(f"{turn}::usage", turn, effect_status, self.old, self.old),
		)
		if newer_turn:
			now = frappe.utils.now_datetime()
			self._msg(conv, f"{P}u2-{case}", 5, "user")
			self._turn(f"{turn}-new", conv, "done", f"{P}u2-{case}", None, now, now, "")
		if live_macro:
			frappe.db.sql(
				"INSERT INTO `tabJarvis Macro Run` (name, conversation, status, creation, modified)"
				" VALUES (%s, %s, %s, %s, %s)",
				(f"{P}r-{case}", conv, live_macro, self.old, self.old),
			)
		return turn

	def _msg(self, conv, name, seq, role, streaming=0, error=""):
		frappe.db.sql(
			"INSERT INTO `tabJarvis Chat Message` (name, conversation, seq, role, content, streaming,"
			" recovering, error, creation, modified) VALUES (%s, %s, %s, %s, 'x', %s, 0, %s, %s, %s)",
			(name, conv, seq, role, streaming, error or None, self.old, self.old),
		)

	def _turn(self, name, conv, state, seed, reply, done_at, created, collab):
		frappe.db.sql(
			"INSERT INTO `tabJarvis Chat Turn` (name, run_id, conversation, relay_target_id, state,"
			" seed_message, assistant_message, done_at, collaboration_binding, creation, modified)"
			" VALUES (%s, %s, %s, 'default', %s, %s, %s, %s, %s, %s, %s)",
			(name, name, conv, state, seed, reply, done_at, collab or None, created, created),
		)

	def test_only_the_unprotected_old_turn_is_picked(self):
		deletable = {self._chat("free"), self._chat("free-cancelled", state="cancelled")}
		protected = {
			self._chat("newest", newer_turn=False): "its chat has no newer turn",
			self._chat("errored", state="errored"): "errored turns are kept",
			self._chat(
				"recent", done_at=frappe.utils.add_days(frappe.utils.now_datetime(), -10)
			): "too recent",
			self._chat("collab", collab="binding-1"): "shared-chat turn",
			self._chat("streaming", reply_streaming=1): "its reply still streams",
			self._chat(
				"failed", reply_error="boom", user_before_reply=True
			): "its reply failed: retry reads it",
			self._chat("seed", failed_reply_after_seed=True): "seeds the reply before a failed one",
			self._chat("recovering", reply_recovering=1): "its reply is still being recovered",
			self._chat("macro", live_macro="running"): "a macro run is live in its chat",
			self._chat("macro-report", live_macro="waiting_report"): "a macro run waits for a report",
			self._chat("effect", effect_status="pending"): "an effect is not done",
			self._chat("effect-null", effect_status=None): "an effect has no status",
		}
		frappe.db.commit()  # see _clean

		picked = {n for n in turn_retention._deletable_turns(self.cutoff, 100000) if n.startswith(P)}

		self.assertLessEqual(deletable, picked)
		for turn, why in protected.items():
			self.assertNotIn(turn, picked, why)
		self.assertEqual(picked, deletable, "newer turns are recent, so none of them is picked")

	def test_a_batch_deletes_the_turn_and_its_effects_but_never_messages(self):
		turn = self._chat("batch")
		frappe.db.commit()  # see _clean
		messages = frappe.db.count("Jarvis Chat Message", {"conversation": f"{P}c-batch"})

		turn_retention._delete_batch([turn])

		self.assertFalse(frappe.db.exists("Jarvis Chat Turn", turn))
		self.assertFalse(frappe.db.exists("Jarvis Turn Effect", {"turn": turn}))
		self.assertTrue(frappe.db.exists("Jarvis Chat Turn", f"{turn}-new"))
		self.assertEqual(frappe.db.count("Jarvis Chat Message", {"conversation": f"{P}c-batch"}), messages)
		self.assertTrue(frappe.db.exists("Jarvis Conversation", f"{P}c-batch"))

	def test_keep_days_unset_is_30_zero_is_off_and_others_stay_in_range(self):
		cases = ((None, 30), ("", 30), ("0", 0), ("-5", 0), ("3", 7), ("45", 45), ("999999", 36500))
		for raw, expected in cases:
			with (
				self.subTest(raw=raw),
				patch.object(frappe.db, "sql", return_value=[(raw,)] if raw is not None else []),
			):
				self.assertEqual(turn_retention.keep_days(), expected)

	def test_deleting_a_chat_deletes_its_effects(self):
		turn = self._chat("trash")
		admission.on_conversation_trash(frappe._dict(name=f"{P}c-trash"))
		self.assertFalse(frappe.db.exists("Jarvis Chat Turn", turn))
		self.assertFalse(frappe.db.exists("Jarvis Turn Effect", {"turn": turn}))

	def test_off_deletes_nothing(self):
		with (
			patch.object(turn_retention, "keep_days", return_value=0),
			patch.object(turn_retention, "_deletable_turns") as pick,
		):
			self.assertEqual(turn_retention.purge_old_turns(), 0)
		pick.assert_not_called()
