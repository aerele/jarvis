"""The private computer, round 3 fixes (Amendments 17, Round 3 block of the contract).

D1: ``hand_back``, ``take_control`` and ``close_computer`` lose a snapshot race on the
session row and still answer normally. D2: the ERP follows the pool's word on who holds
control. D3: a picture request after the close is a normal answer.
"""

from __future__ import annotations

from unittest.mock import patch

import frappe

from jarvis.agents import api_computer, computer
from jarvis.tests._user_agent_helpers import OWNER, _as
from jarvis.tests.race_harness import (
	assert_fix_closes_race,
	open_read_view,
	other_connection,
	snapshot_isolation_on,
)
from jarvis.tests.test_agents_card import data
from jarvis.tests.test_agents_computer import ACTION, SESSION, ComputerCase


class ControlCase(ComputerCase):
	def setUp(self):
		super().setUp()
		self.agent_row = self.agent()
		self.key = self.thread(self.agent_row)
		self.ok(self.call("computer_open", self.key))
		self.row = self.live_rows(self.agent_row)[0]
		self.lease = next(iter(self.pool.leases))
		self.box = dict(self.pool.leases[self.lease])

	def pool_control(self, holder: str) -> None:
		self.pool.leases[self.lease]["control"] = holder

	def row_control(self) -> str:
		return frappe.db.get_value(SESSION, self.row, "control")

	def activity_kinds(self) -> list[str]:
		return frappe.get_all(ACTION, filters={"person": OWNER}, pluck="action")


class TestSnapshotRaces(ControlCase):
	"""Two requests at once: the loser's write meets a row the winner just changed."""

	def _race(self, *, start: str, winner: dict, pool_after: str | None, call, check, replayed: bool = True):
		def reset():
			self.pool.leases[self.lease] = dict(self.box, control=start)
			with other_connection() as other:
				other.sql(
					"UPDATE `tabJarvis Computer Session` SET control=%s, state='ready', live_key=%s,"
					" closed_at=NULL WHERE name=%s",
					(start, computer.live_key(self.agent_row.name, OWNER), self.row),
				)
				other.commit()

		def scenario():
			frappe.db.commit()  # the fixtures must be visible to the second connection
			reset()
			with snapshot_isolation_on():
				open_read_view()
				with other_connection() as other:  # the request that got there first
					for sql, args in winner["sql"]:
						other.sql(sql, args)
					other.commit()
				if pool_after is None:
					self.pool.leases.pop(self.lease, None)
				else:
					self.pool_control(pool_after)
				with _as(OWNER):
					return call()

		try:
			if replayed:
				assert_fix_closes_race(self, scenario, check)
			else:
				# The row lock alone settles this one (the second close finds nothing open):
				# there is no conflict to replay, so the answer is checked directly.
				check(scenario())
		finally:
			frappe.db.rollback()
			frappe.db.delete(SESSION)
			frappe.db.delete(ACTION)
			frappe.db.commit()

	def _set(self, control: str):
		return {
			"sql": [
				(
					"UPDATE `tabJarvis Computer Session` SET control=%s WHERE name=%s",
					(control, self.row),
				)
			]
		}

	def test_a_hand_back_that_lost_the_race_still_succeeds(self):
		def check(out):
			self.assertEqual(data(out)["control"], "agent")
			self.assertEqual(self.row_control(), "agent")

		self._race(
			start="person",
			winner=self._set("agent"),
			pool_after="agent",
			call=lambda: api_computer.hand_back(self.agent_row.name),
			check=check,
		)

	def test_a_take_control_that_lost_the_race_still_succeeds(self):
		def check(out):
			self.assertEqual(data(out)["control"], "person")
			self.assertEqual(self.row_control(), "person")

		self._race(
			start="agent",
			winner=self._set("person"),
			pool_after="person",
			call=lambda: api_computer.take_control(self.agent_row.name),
			check=check,
		)

	def test_a_close_that_lost_the_race_still_succeeds(self):
		winner = {
			"sql": [
				(
					"UPDATE `tabJarvis Computer Session` SET state='closed', live_key=NULL,"
					" close_reason='closed' WHERE name=%s",
					(self.row,),
				)
			]
		}

		def check(out):
			self.assertEqual(data(out)["state"], "closed")
			with other_connection() as other:  # our own read may sit on the older snapshot
				row = other.sql("SELECT state FROM `tabJarvis Computer Session` WHERE name=%s", self.row)
			self.assertEqual(row[0][0], "closed")

		self._race(
			start="agent",
			winner=winner,
			pool_after=None,
			call=lambda: api_computer.close_computer(self.agent_row.name),
			check=check,
			replayed=False,
		)

	def test_a_step_whose_row_a_save_job_wrote_meanwhile_still_gives_its_answer(self):
		"""Breaks when the agent's page step is done but its answer fails with 1020, because the job that
		puts the kept files back wrote the session row during the step."""
		real = computer.pool_call

		def pool_call(*args, **kwargs):
			out = real(*args, **kwargs)
			with other_connection() as other:
				other.sql(
					"UPDATE `tabJarvis Computer Session` SET last_used_at=NOW(6) - INTERVAL 1 SECOND"
					" WHERE name=%s",
					(self.row,),
				)
				other.commit()
			return out

		def scenario():
			frappe.db.commit()  # the fixtures must be visible to the second connection
			with snapshot_isolation_on(), _as(OWNER), patch.object(computer, "pool_call", pool_call):
				return computer._act("look", "browser", {"action": "snapshot"}, "", ctx=self._ctx())

		answer, failed = assert_fix_closes_race(self, scenario)
		self.assertIsNone(failed)
		self.assertTrue(answer)

	def _ctx(self):
		return computer._ctx(self.agent_row, OWNER, self.key)


class TestIdempotent(ControlCase):
	def test_a_second_hand_back_is_a_success_and_leaves_one_audit_row(self):
		with _as(OWNER):
			api_computer.take_control(self.agent_row.name)
			first = data(api_computer.hand_back(self.agent_row.name))
			second = data(api_computer.hand_back(self.agent_row.name))
		self.assertEqual((first["control"], second["control"]), ("agent", "agent"))
		self.assertEqual(second["state"], "ready")
		self.assertEqual(self.activity_kinds().count("hand_back"), 1)

	def test_a_second_take_control_is_a_success_with_the_same_answer_shape(self):
		with _as(OWNER):
			first = data(api_computer.take_control(self.agent_row.name))
			second = data(api_computer.take_control(self.agent_row.name))
		self.assertEqual(set(first), set(second))
		self.assertEqual(second["control"], "person")
		self.assertEqual(self.row_control(), "person")

	def test_closing_twice_is_a_success(self):
		with _as(OWNER):
			api_computer.close_computer(self.agent_row.name)
			again = data(api_computer.close_computer(self.agent_row.name))
		self.assertEqual(again["state"], "closed")
		self.assertEqual(self.activity_kinds().count("close"), 1)


class TestTheErpFollowsThePool(ControlCase):
	def test_get_computer_takes_control_back_when_the_pool_says_agent(self):
		with _as(OWNER):
			api_computer.take_control(self.agent_row.name)
		self.assertEqual(self.row_control(), "person")
		self.pool_control("agent")  # the pool returned control by itself
		with _as(OWNER):
			view = data(api_computer.get_computer(self.agent_row.name))
		self.assertEqual(view["control"], "agent")
		self.assertEqual(self.row_control(), "agent")
		# the agent works again without anyone calling hand back
		self.assertEqual(self.ok(self.call("computer_shell", self.key, command="id"))["exit_code"], 0)

	def test_the_tools_rely_on_the_pools_423_not_on_the_row(self):
		self.pool_control("person")  # the pool holds control for the person, the row does not know
		self.assertEqual(self.row_control(), "agent")
		out = self.ok(self.call("computer_shell", self.key, command="id"))
		self.assertEqual(out["message"], computer.PERSON_IN_CONTROL)
		self.assertEqual(self.row_control(), "person")

	def test_a_stale_person_row_does_not_stop_the_tools_once_the_pool_has_control_back(self):
		with _as(OWNER):
			api_computer.take_control(self.agent_row.name)
		self.pool_control("agent")
		self.assertEqual(self.row_control(), "person")
		self.assertEqual(self.ok(self.call("computer_shell", self.key, command="id"))["exit_code"], 0)
		self.assertEqual(self.row_control(), "agent")

	def test_a_refusal_because_the_person_is_in_control_leaves_no_activity_row(self):
		with _as(OWNER):
			api_computer.take_control(self.agent_row.name)
		before = frappe.db.count(ACTION, {"person": OWNER})
		for tool, args in (
			("computer_shell", {"command": "id"}),
			("computer_browse", {"url": "https://example.com/"}),
			("computer_look", {}),
		):
			with self.subTest(tool=tool):
				out = self.ok(self.call(tool, self.key, **args))
				self.assertEqual(out["message"], computer.PERSON_IN_CONTROL)
		self.assertEqual(frappe.db.count(ACTION, {"person": OWNER}), before)


class TestPictureAfterClose(ControlCase):
	def test_a_picture_of_a_closed_computer_is_a_normal_answer(self):
		with _as(OWNER):
			api_computer.close_computer(self.agent_row.name)
			before = len(self.pool.calls)
			out = api_computer.get_preview(self.agent_row.name)
		self.assertEqual(out, {"ok": True, "data": {"image": None, "at": None, "closed": True}})
		self.assertEqual(len(self.pool.calls), before)

	def test_a_picture_when_the_pool_lost_the_box_closes_the_row_and_answers_normally(self):
		del self.pool.leases[self.lease]
		with _as(OWNER):
			out = api_computer.get_preview(self.agent_row.name)
		self.assertEqual(out, {"ok": True, "data": {"image": None, "at": None, "closed": True}})
		self.assertEqual(self.live_rows(self.agent_row), [])

	def test_an_open_computer_has_no_closed_flag(self):
		with _as(OWNER):
			out = data(api_computer.get_preview(self.agent_row.name))
		self.assertTrue(out["image"].startswith("data:image/png"))
		self.assertFalse(out.get("closed"))
