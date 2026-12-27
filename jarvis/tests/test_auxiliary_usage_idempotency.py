"""Regression tests for auxiliary execution identity and its atomic insert."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
from frappe.query_builder.builder import MariaDB

from jarvis.chat import txn, usage


class TestAuxiliaryUsageIdempotency(TestCase):
	def test_execution_identity_ignores_measurement_changes_and_scopes_gateway_sessions(self):
		insert = Mock()
		payload = {"inputTokens": 10, "outputTokens": 5}

		with (
			patch.object(usage, "_insert_turn_usage_row", insert),
			patch.object(frappe, "db", Mock(exists=Mock(return_value=None)), create=True),
			patch.object(usage, "_tu_has_column", return_value=False),
			patch.object(usage, "_snapshot_pricing_fields", return_value={}),
			patch.object(frappe.utils, "today", return_value="2026-12-20"),
		):
			for session, output in [("aux-session-a", 5), ("aux-session-a", 7), ("aux-session-b", 5)]:
				usage.record_auxiliary_usage(
					{**payload, "outputTokens": output},
					feature="title",
					provider="openai",
					session_key=session,
					run_id="test-execution",
				)
			usage.record_auxiliary_usage(payload, feature="title", provider="openai")

		self.assertEqual(insert.call_count, 3)
		first, retry, independent = [call.args[0] for call in insert.call_args_list]
		self.assertEqual(first["name"], retry["name"])
		self.assertNotEqual(first["name"], independent["name"])
		self.assertEqual(first["run_id"], "test-execution")

	def test_auxiliary_write_uses_one_atomic_statement(self):
		database = Mock(db_type="mariadb")
		fields = {"name": "aux-execution", "profile_tier": "auxiliary", "run_id": "execution's-id"}
		with (
			patch.object(frappe, "local", SimpleNamespace(db=database, flags={})),
			patch.object(frappe, "db", database, create=True),
			patch.object(frappe, "qb", MariaDB, create=True),
			patch.object(frappe, "session", frappe._dict(user="Administrator"), create=True),
			patch.object(frappe.utils, "now_datetime", return_value="2026-12-20 12:00:00"),
		):
			usage._insert_turn_usage_row(fields)

		database.sql.assert_called_once()
		statement, params = database.sql.call_args.args
		self.assertIn("ON DUPLICATE KEY UPDATE `name`=`name`", statement)
		self.assertIn(fields["name"], params.values())
		self.assertIn(fields["run_id"], params.values())
		self.assertNotIn(fields["run_id"], statement)
		database.exists.assert_not_called()

	def test_interactive_insert_uses_normal_document_insert(self):
		fields = {"profile_tier": "full", "run_id": "execution"}
		with patch.object(frappe, "get_doc") as get_doc:
			usage._insert_turn_usage_row(fields)

		get_doc.assert_called_once_with({"doctype": usage.TURN_USAGE, **fields})
		get_doc.return_value.insert.assert_called_once_with(ignore_permissions=True)


class TestAuxiliaryUsageWriteConflict(TestCase):
	"""A lost race must neither fail the finished job nor hide that its writes are gone."""

	def record(self, *, insert, at_stake=False, via_session=False):
		db = Mock(
			exists=Mock(return_value=None),
			transaction_writes=1 if at_stake else 0,
			**{
				name: Mock(_functions=[])
				for name in ("before_commit", "after_commit", "before_rollback", "after_rollback")
			},
		)
		row = {"key": "aux-session", "inputTokens": 10, "outputTokens": 5, "lastRunId": "execution"}
		with (
			patch.object(usage, "_insert_turn_usage_row", side_effect=insert) as write,
			patch.object(frappe, "db", db, create=True),
			patch.object(frappe, "logger", Mock()),
			patch.object(frappe, "log_error", create=True) as log_error,
			patch.object(txn, "owns_transaction", return_value=False),
			patch.object(usage, "_tu_has_column", return_value=False),
			patch.object(usage, "_snapshot_pricing_fields", return_value={}),
			patch.object(frappe.utils, "today", return_value="2026-12-20"),
		):
			self.write, self.db, self.log_error = write, db, log_error
			if via_session:
				sess = Mock(list_sessions=Mock(return_value=[row]))
				usage.record_gateway_throwaway_usage(sess, "aux-session", feature="title", provider="openai")
			else:
				usage.record_auxiliary_usage(row, feature="voice_stt", provider="openai", run_id="execution")

	def test_a_lost_race_is_written_again(self):
		for via_session in (False, True):
			with self.subTest(via_session=via_session):
				self.record(insert=[frappe.QueryDeadlockError("lost"), None], via_session=via_session)
				self.assertEqual(self.write.call_count, 2)
				self.db.rollback.assert_called_once_with()
				self.log_error.assert_not_called()

	def test_losing_twice_is_logged_and_does_not_fail_the_job(self):
		for via_session in (False, True):
			with self.subTest(via_session=via_session):
				self.record(insert=frappe.QueryDeadlockError("lost"), via_session=via_session)
				self.assertEqual(self.write.call_count, 2)
				self.log_error.assert_called_once()

	def test_the_caller_hears_that_its_own_writes_are_gone(self):
		for via_session in (False, True):
			with self.subTest(via_session=via_session), self.assertRaises(frappe.QueryDeadlockError):
				self.record(insert=frappe.QueryDeadlockError("lost"), at_stake=True, via_session=via_session)
			self.write.assert_called_once()
			self.db.rollback.assert_not_called()

	def test_any_other_failure_stays_quiet(self):
		self.record(insert=ValueError("bad row"))
		self.write.assert_called_once()
