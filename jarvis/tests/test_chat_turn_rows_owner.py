"""A chat turn's rows belong to the turn owner, not to the user whose pump hop ran the job.

``frappe.enqueue`` stamps a job with the session user and a hop chain keeps the identity of the
send that started it, so user A's hop prepares, serves and finalizes user B's turn. The jobs run
as A; the rows they insert (placeholder, tool receipt, session row, effect ledger, usage) and the
chat-ask decision must still say B. Real prepare / pump tool applier / settlement ledger /
finalize against the real DB; only the gateway socket is faked.
"""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import patch

import frappe

from jarvis.chat import finalize, prepare, pump
from jarvis.chat import turn_state as ts
from jarvis.tests.test_pump import TEST_USER, _cleanup, _ensure_test_user
from jarvis.tests.test_pump_pipeline import (
	CONV,
	MSG,
	SESSION,
	TURN,
	_FakeSess,
	_PipelineCase,
	setUpModule,
)

OWNER_B = "jarvis-turn-owner-b@example.com"
APPROVAL = "Jarvis Approval Request"
TURN_USAGE = "Jarvis Turn Usage"


@contextmanager
def _as(user: str):
	previous = frappe.session.user
	frappe.set_user(user)
	try:
		yield
	finally:
		frappe.set_user(previous)


class TestTurnRowsOwner(_PipelineCase):
	"""The hop runs as ``TEST_USER`` (user A); every conversation here is owned by ``OWNER_B``."""

	def setUp(self):
		super().setUp()
		_ensure_test_user(OWNER_B)
		self.addCleanup(self._drop_owner_b_rows)

	def _drop_owner_b_rows(self):
		frappe.db.delete(APPROVAL, {"owner": OWNER_B})
		frappe.db.delete(APPROVAL, {"conversation": ["in", self._b_convs]})
		frappe.db.delete(SESSION, {"user": OWNER_B})
		frappe.db.delete(TURN_USAGE, {"user": OWNER_B})
		_cleanup(OWNER_B)

	@property
	def _b_convs(self) -> list[str]:
		return frappe.get_all(CONV, filters={"owner": OWNER_B}, pluck="name") or [""]

	def _b_conversation(self) -> tuple[str, str]:
		"""A conversation and its seed message, both written by B."""
		with _as(OWNER_B):
			conv = self._mk_conv()
			seed = self._mk_msg(conv, content="hello from B")
		return conv, seed

	def _owner_of(self, doctype: str, name: str) -> tuple[str, str]:
		return tuple(frappe.db.get_value(doctype, name, ["owner", "modified_by"]))

	def test_hop_user_prepare_writes_the_turn_owners_rows(self):
		"""Break caught: prepare run by A's hop stamped A on B's placeholder row, B's Jarvis Chat
		Session row and the Chat ask B's message answered (decided_by)."""
		conv, seed = self._b_conversation()
		rid = "tro_prepare"
		self._mk_turn(conv, rid, seed, "queued", version=1, reserved=1)
		with _as(OWNER_B):
			ask = frappe.get_doc(
				{
					"doctype": APPROVAL,
					"title": "Which supplier?",
					"question": "Which supplier?",
					"options": '["Acme","Globex"]',
					"status": "Pending",
					"source": "Chat",
					"conversation": conv,
				}
			)
			ask.insert(ignore_permissions=True)
		frappe.db.commit()
		self.assertEqual(frappe.session.user, TEST_USER, "the job runs as the hop user")

		with self._gateway(_FakeSess()), self._pump_on():
			prepare.run_prepare(rid, self._target)

		self.assertEqual(frappe.session.user, TEST_USER, "the hop user is restored")
		placeholder = self._val(rid, "assistant_message")
		self.assertTrue(placeholder)
		self.assertEqual(self._owner_of(MSG, placeholder), (OWNER_B, OWNER_B))
		session_key = frappe.db.get_value(CONV, conv, "session_key")
		session_row = frappe.db.get_value(SESSION, {"session_key": session_key}, ["owner", "user"])
		self.assertEqual(tuple(session_row), (OWNER_B, OWNER_B))
		self.assertEqual(frappe.db.get_value(APPROVAL, ask.name, "decided_by"), OWNER_B)

	def test_hop_user_tool_rows_belong_to_the_turn_owner(self):
		"""Break caught: the pump hop of A inserted and closed B's tool receipt as A."""
		conv, seed = self._b_conversation()
		rid = "tro_tool"
		self._mk_turn(conv, rid, seed, "streaming", version=3, pump_epoch=1)
		ctx = self._make_ctx(self._deps(), with_mux=False)
		ctx.epoch = int(frappe.db.get_value("Jarvis Relay Pump", self._target, "pump_epoch"))
		rs = pump._RunState(
			run_id=rid,
			conversation=conv,
			owner=OWNER_B,
			assistant_message=None,
			session_key="s",
			version=int(self._val(rid, "version")),
		)

		pump._default_apply_tool(
			ctx, rs, {"event_seq": 1, "phase": "start", "tool_name": "browser", "tool_call_id": "tro-t1"}
		)
		row = frappe.db.get_value(MSG, {"conversation": conv, "tool_call_id": "tro-t1"}, "name")
		self.assertEqual(self._owner_of(MSG, row), (OWNER_B, OWNER_B), "start row")

		pump._default_apply_tool(
			ctx,
			rs,
			{
				"event_seq": 2,
				"phase": "end",
				"tool_name": "browser",
				"tool_call_id": "tro-t1",
				"status": "completed",
			},
		)
		self.assertEqual(self._owner_of(MSG, row), (OWNER_B, OWNER_B), "end update")
		self.assertEqual(frappe.session.user, TEST_USER)

	def test_hop_user_finalize_writes_the_turn_owners_rows(self):
		"""Break caught: A's settlement and finalize jobs stamped A on B's Jarvis Turn Effect
		rows and on B's Jarvis Turn Usage row."""
		conv, seed = self._b_conversation()
		with _as(OWNER_B):
			amsg = self._mk_msg(conv, role="assistant", content="answer", streaming=0)
		rid = "tro_final"
		frappe.db.set_value(CONV, conv, "session_key", "sess-tro")
		with _as(OWNER_B):
			frappe.get_doc({"doctype": SESSION, "session_key": "sess-tro", "user": OWNER_B}).insert(
				ignore_permissions=True
			)
		self._mk_turn(conv, rid, seed, "finalizing", version=5, assistant_message=amsg)
		ts.insert_required_effects(rid, ("usage",))
		frappe.db.commit()
		effect = frappe.db.get_value("Jarvis Turn Effect", {"turn": rid, "effect_name": "usage"}, "name")
		self.assertEqual(self._owner_of("Jarvis Turn Effect", effect), (OWNER_B, OWNER_B), "ledger row")

		fake = _FakeSess()
		fake._key = "sess-tro"
		with self._gateway(fake):
			out = finalize.run_finalize(rid, self._target)

		self.assertTrue(out["done"], out)
		usage = frappe.get_all(TURN_USAGE, filters={"run_id": rid}, fields=["owner", "modified_by", "user"])
		self.assertEqual(len(usage), 1, "the usage effect wrote its row")
		self.assertEqual((usage[0].owner, usage[0].modified_by), (OWNER_B, OWNER_B))
		self.assertEqual(frappe.session.user, TEST_USER, "the hop user is restored")

	def test_impersonation_is_undone_when_the_job_raises(self):
		"""Break caught: an exception inside the owner block must leave the job as the hop user."""
		conv, seed = self._b_conversation()
		rid = "tro_raise"
		self._mk_turn(conv, rid, seed, "queued", version=1, reserved=1)
		with (
			self._gateway(_FakeSess()),
			self._pump_on(),
			self.assertRaises(RuntimeError),
			patch.object(prepare, "_load_context", side_effect=RuntimeError("boom")),
		):
			prepare.run_prepare(rid, self._target)
		self.assertEqual(frappe.session.user, TEST_USER)
