"""``effective_hooks`` drops only ERPNext's audited ``"*"`` hooks, only while inert, only on an audited major."""

import ast
import inspect
import sys
import unittest
from unittest.mock import MagicMock, patch

import erpnext
import frappe

import jarvis.permission_hooks as permission_hooks
from jarvis.permission_hooks import AUDITED_WILDCARD_HOOKS, AUDITED_WILDCARD_MAJORS, effective_hooks

QUERY = "permission_query_conditions"
DOC = "has_permission"
AUDITED_QUERY = sorted(AUDITED_WILDCARD_HOOKS[QUERY])
AUDITED_DOC = sorted(AUDITED_WILDCARD_HOOKS[DOC])
UNKNOWN = "other_app.hooks.slice"


def _hooks(registered):
	def get_hooks(key=None, default=None, **kwargs):
		return registered.get(key, default)

	return get_hooks


def _effective(registered, hook_name, user_permissions, configured=True, major="16"):
	with (
		patch.object(erpnext, "__version__", f"{major}.0.0"),
		patch.object(frappe, "get_hooks", side_effect=_hooks(registered)),
		patch("jarvis.permission_hooks.get_user_permissions", return_value=user_permissions),
		patch("jarvis.permission_hooks._restriction_configured", return_value=configured),
	):
		return effective_hooks(hook_name, "someone@example.com")


class TestEffectiveHooks(unittest.TestCase):
	def test_audited_wildcard_is_dropped_when_the_user_has_no_company_permission_on_16(self):
		for name, paths in ((QUERY, AUDITED_QUERY), (DOC, AUDITED_DOC)):
			with self.subTest(name):
				registered = {name: {"*": paths, "Item": ["erpnext.item_hook"]}}
				self.assertEqual(
					_effective(registered, name, {"Territory": []}), {"Item": ["erpnext.item_hook"]}
				)

	def test_audited_wildcard_is_kept_on_15_where_no_audit_exists(self):
		for name, paths in ((QUERY, AUDITED_QUERY), (DOC, AUDITED_DOC)):
			with self.subTest(name):
				registered = {name: {"*": paths, "Item": ["erpnext.item_hook"]}}
				self.assertEqual(
					_effective(registered, name, {"Territory": []}, major="15"),
					{"*": paths, "Item": ["erpnext.item_hook"]},
				)

	def test_audited_wildcard_is_kept_on_a_major_that_is_not_audited(self):
		self.assertEqual(AUDITED_WILDCARD_MAJORS, frozenset({"16"}))
		registered = {QUERY: {"*": AUDITED_QUERY}}
		for major in ("14", "17", "garbage"):
			with self.subTest(major=major):
				self.assertEqual(_effective(registered, QUERY, {}, major=major), {"*": AUDITED_QUERY})

	def test_audited_wildcard_is_kept_when_erpnext_cannot_be_imported(self):
		registered = {QUERY: {"*": AUDITED_QUERY}}
		with patch.dict(sys.modules, {"erpnext": None}):
			self.assertEqual(
				effective_hooks_with(registered, QUERY, {"Territory": []}),
				{"*": AUDITED_QUERY},
			)

	def test_an_unreadable_version_keeps_the_hook_and_does_not_raise(self):
		registered = {QUERY: {"*": AUDITED_QUERY}}
		for version in (None, 16, ""):
			with self.subTest(version=version):
				with (
					patch.object(erpnext, "__version__", version),
					patch.object(frappe, "get_hooks", side_effect=_hooks(registered)),
					patch("jarvis.permission_hooks.get_user_permissions", return_value={}),
				):
					self.assertEqual(effective_hooks(QUERY, "someone@example.com"), {"*": AUDITED_QUERY})

	def test_the_major_is_read_only_after_the_audited_subset_check(self):
		registered = {QUERY: {"*": [UNKNOWN]}}
		with patch.object(permission_hooks, "_audited_major", side_effect=AssertionError("read too early")):
			self.assertEqual(_effective(registered, QUERY, {}), {"*": [UNKNOWN]})

	def test_the_module_imports_nothing_from_the_payment_calendar(self):
		tree = ast.parse(inspect.getsource(permission_hooks))
		names = [
			node.module if isinstance(node, ast.ImportFrom) else alias.name
			for node in ast.walk(tree)
			if isinstance(node, (ast.Import, ast.ImportFrom))
			for alias in (node.names if isinstance(node, ast.Import) else [None])
		]
		self.assertFalse([name for name in names if name and "payment_calendar" in name], names)

	def test_audited_wildcard_stays_for_a_user_with_a_company_permission(self):
		registered = {QUERY: {"*": AUDITED_QUERY}}
		self.assertEqual(_effective(registered, QUERY, {"Company": []}), {"*": AUDITED_QUERY})

	def test_audited_wildcard_is_dropped_while_no_master_is_restricted_on_16(self):
		registered = {DOC: {"*": AUDITED_DOC}}
		self.assertEqual(_effective(registered, DOC, {"Company": []}, configured=False), {})

	def test_audited_wildcard_is_kept_while_no_master_is_restricted_on_15(self):
		registered = {DOC: {"*": AUDITED_DOC}}
		self.assertEqual(
			_effective(registered, DOC, {"Company": []}, configured=False, major="15"), {"*": AUDITED_DOC}
		)

	def test_restriction_probe_reports_configured_unless_every_probe_is_empty(self):
		from jarvis.permission_hooks import _restriction_configured

		def probe(**kwargs):
			with patch("jarvis.permission_hooks.frappe.db", MagicMock(**kwargs), create=True):
				return _restriction_configured()

		self.assertFalse(probe(**{"exists.return_value": None}))
		self.assertTrue(probe(**{"exists.side_effect": [None, None, 1]}))
		self.assertTrue(probe(**{"exists.return_value": "CR-1"}))
		self.assertTrue(probe(**{"exists.side_effect": RuntimeError("no table")}))

	def test_restriction_probe_is_false_at_once_without_the_table_on_an_unaudited_major(self):
		from jarvis.permission_hooks import _restriction_configured

		for major in ("15", "17"):
			with self.subTest(major=major):
				db = MagicMock(**{"table_exists.return_value": False})
				with (
					patch.object(erpnext, "__version__", f"{major}.0.0"),
					patch("jarvis.permission_hooks.frappe.db", db, create=True),
				):
					self.assertFalse(_restriction_configured())
				db.table_exists.assert_called_once_with("Company Restriction")
				db.exists.assert_not_called()

	def test_restriction_probe_ignores_a_stale_table_list_on_an_audited_major(self):
		"""v16 keeps the `exists` probes whatever the cached table list says: a stale list must not say 'none'."""
		from jarvis.permission_hooks import _restriction_configured

		db = MagicMock(**{"table_exists.return_value": False, "exists.return_value": "CR-1"})
		with (
			patch.object(erpnext, "__version__", "16.55.0"),
			patch("jarvis.permission_hooks.frappe.db", db, create=True),
		):
			self.assertTrue(_restriction_configured())
		db.table_exists.assert_not_called()
		db.exists.assert_called()

	def test_restriction_probe_runs_the_exists_probes_when_the_major_cannot_be_read(self):
		from jarvis.permission_hooks import _restriction_configured

		db = MagicMock(**{"table_exists.return_value": False, "exists.return_value": "CR-1"})
		with (
			patch.dict(sys.modules, {"erpnext": None}),
			patch("jarvis.permission_hooks.frappe.db", db, create=True),
		):
			self.assertTrue(_restriction_configured())
		db.table_exists.assert_not_called()

	def test_restriction_probe_stays_closed_when_the_table_check_fails(self):
		from jarvis.permission_hooks import _restriction_configured

		db = MagicMock(**{"table_exists.side_effect": RuntimeError("no connection")})
		with (
			patch.object(erpnext, "__version__", "15.127.0"),
			patch("jarvis.permission_hooks.frappe.db", db, create=True),
		):
			self.assertTrue(_restriction_configured())

	def test_an_unknown_wildcard_is_never_dropped(self):
		for paths in ([UNKNOWN], [*AUDITED_QUERY, UNKNOWN]):
			with self.subTest(paths=paths):
				registered = {QUERY: {"*": paths}}
				self.assertEqual(_effective(registered, QUERY, {}), {"*": paths})

	def test_an_audited_path_of_the_other_hook_kind_is_unknown(self):
		registered = {QUERY: {"*": AUDITED_DOC}}
		self.assertEqual(_effective(registered, QUERY, {}), {"*": AUDITED_DOC})

	def test_doctype_specific_hooks_and_odd_shapes_pass_through(self):
		registered = {QUERY: {"Item": AUDITED_QUERY}}
		self.assertEqual(_effective(registered, QUERY, {}), {"Item": AUDITED_QUERY})
		for odd in ({"*": []}, {"*": None}, {"*": 7}):
			with self.subTest(odd=odd):
				self.assertEqual(_effective({QUERY: odd}, QUERY, {}), odd)

	def test_no_wildcard_at_all_is_the_framework_answer(self):
		self.assertEqual(_effective({QUERY: {}}, QUERY, {}), {})


def effective_hooks_with(registered, hook_name, user_permissions):
	"""`effective_hooks` with the framework hooks and the user permissions faked; the caller patches the import."""
	with (
		patch.object(frappe, "get_hooks", side_effect=_hooks(registered)),
		patch("jarvis.permission_hooks.get_user_permissions", return_value=user_permissions),
		patch("jarvis.permission_hooks._restriction_configured", return_value=False),
	):
		return effective_hooks(hook_name, "someone@example.com")
