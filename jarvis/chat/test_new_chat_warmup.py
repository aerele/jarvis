import time

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import new_chat_warmup as ncw


class TestNewChatWarmup(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.conv = (
			frappe.get_doc({"doctype": ncw.CONV, "title": "New chat", "status": "Active"}).insert().name
		)
		self.addCleanup(frappe.set_user, "Administrator")
		self.addCleanup(frappe.cache().delete_value, f"jarvis:chat:warmup:{self.conv}")

	def test_another_users_chat_is_refused(self):
		# Breaks if anyone can warm (spend a turn on) or read the state of someone else's chat.
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			ncw.Warmup.owned(self.conv)

	def test_off_unless_the_site_flag_is_set(self):
		# Breaks if a site that never opted in starts spending warm-up turns.
		frappe.conf.pop(ncw.CONF_FLAG, None)
		self.assertEqual(ncw.Warmup.owned(self.conv).start(), ncw.OFF)
		self.assertEqual(ncw.Warmup(self.conv).state(), ncw.OFF)

	def test_ready_goes_stale_after_the_warmth_window(self):
		# Breaks if an old warm chat still claims "ready" and skips the loader cold.
		w = ncw.Warmup(self.conv)
		w._set(ncw.READY)
		self.assertEqual(w.state(), ncw.READY)
		frappe.cache().set_value(w.key, {"state": ncw.READY, "at": 0}, expires_in_sec=60)
		self.assertEqual(w.state(), ncw.STALE)

	def test_cap_counts_unused_warm_chats_only(self):
		# Breaks if a burst of new chats can start more Claude processes than the cap allows.
		cache = frappe.cache()
		frappe.conf[ncw.CONF_MAX] = 1
		self.addCleanup(frappe.conf.pop, ncw.CONF_MAX, None)
		self.addCleanup(cache.hdel, ncw.ACTIVE_KEY, self.conv)
		cache.hset(ncw.ACTIVE_KEY, self.conv, time.time())
		self.assertTrue(ncw._at_cap())
		# An entry older than the live-process window has lost its process: not counted.
		cache.hset(ncw.ACTIVE_KEY, self.conv, 0)
		self.assertFalse(ncw._at_cap())

	def test_warm_up_tool_calls_leave_no_row_in_the_chat(self):
		# Breaks if the warm turn's recall lands in the chat: it then looks used, so
		# every New Chat makes and warms another chat instead of reusing this one.
		from jarvis.api import persist_tool_receipt

		w = ncw.Warmup(self.conv)
		w._set(ncw.WARMING)
		self.assertFalse(persist_tool_receipt(self.conv, "recall", {}, {"ok": True}))
		self.assertTrue(w._is_blank_chat())
