import time
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.exceptions import (
	InvalidArgumentError,
	PermissionDeniedError,
	ResultTooLargeError,
)
from jarvis.tools.get_list import (
	ROW_GUARD,
	RequestedFieldsDeniedError,
	_entry_fieldnames,
	_idents,
	_list_rows,
	get_list,
)


def _ensure_master_data():
	"""Make sure root + leaf Customer Group and Territory exist so Customer inserts succeed.

	ERPNext requires Customer.customer_group / territory to point at non-group records.
	"""
	if not frappe.db.exists("Customer Group", "All Customer Groups"):
		frappe.get_doc(
			{
				"doctype": "Customer Group",
				"customer_group_name": "All Customer Groups",
				"is_group": 1,
			}
		).insert(ignore_permissions=True)
	if not frappe.db.exists("Customer Group", "_Test Customer Group"):
		frappe.get_doc(
			{
				"doctype": "Customer Group",
				"customer_group_name": "_Test Customer Group",
				"is_group": 0,
				"parent_customer_group": "All Customer Groups",
			}
		).insert(ignore_permissions=True)
	if not frappe.db.exists("Territory", "All Territories"):
		frappe.get_doc(
			{
				"doctype": "Territory",
				"territory_name": "All Territories",
				"is_group": 1,
			}
		).insert(ignore_permissions=True)
	if not frappe.db.exists("Territory", "_Test Territory"):
		frappe.get_doc(
			{
				"doctype": "Territory",
				"territory_name": "_Test Territory",
				"is_group": 0,
				"parent_territory": "All Territories",
			}
		).insert(ignore_permissions=True)


class TestGetList(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		_ensure_master_data()
		for name in ("Jarvis List A", "Jarvis List B"):
			if not frappe.db.exists("Customer", name):
				frappe.get_doc(
					{
						"doctype": "Customer",
						"customer_name": name,
						"customer_type": "Company",
						"customer_group": "_Test Customer Group",
						"territory": "_Test Territory",
					}
				).insert(ignore_permissions=True)

		# Child-table (istable) fixture: a Contact with an email row. Contact
		# (parent) owns "Contact Email" (child) via its ``email_ids`` Table
		# field - a core Frappe pair, so the child-table tests need no ERPNext
		# Timesheet setup while exercising the same istable mechanism.
		contact_fn = "Jarvis TS Contact"
		existing = frappe.db.get_value("Contact", {"first_name": contact_fn})
		if existing:
			cls.contact_name = existing
		else:
			cls.contact_name = (
				frappe.get_doc(
					{
						"doctype": "Contact",
						"first_name": contact_fn,
						"email_ids": [{"email_id": "jarvis-ts@example.com", "is_primary": 1}],
					}
				)
				.insert(ignore_permissions=True)
				.name
			)

	def test_returns_rows(self):
		rows = get_list(
			doctype="Customer",
			fields=["name", "customer_name"],
			filters={"customer_name": ["like", "Jarvis List%"]},
		)
		names = {r["name"] for r in rows}
		self.assertEqual(names, {"Jarvis List A", "Jarvis List B"})

	def test_respects_limit(self):
		rows = get_list(
			doctype="Customer",
			fields=["name"],
			filters={"customer_name": ["like", "Jarvis List%"]},
			limit=1,
		)
		self.assertEqual(len(rows), 1)

	def test_rejects_excessive_limit(self):
		with self.assertRaises(InvalidArgumentError):
			get_list(doctype="Customer", fields=["name"], limit=5000)

	def test_rejects_missing_doctype(self):
		with self.assertRaises(InvalidArgumentError):
			get_list(doctype="", fields=["name"])

	def test_row_guard_fires_above_threshold(self):
		"""A get_list call that returns more than ROW_GUARD rows must
		raise ResultTooLargeError when confirm_large is not set. DocType
		is a stable, populated system table on any Frappe site - hundreds
		of rows guaranteed - so we use it as the fixture and don't need
		to seed."""
		with self.assertRaises(ResultTooLargeError) as cm:
			get_list(
				doctype="DocType",
				fields=["name"],
				limit=ROW_GUARD + 50,
			)
		err = cm.exception
		self.assertGreater(err.row_count, ROW_GUARD)
		self.assertEqual(err.limit, ROW_GUARD)
		self.assertEqual(err.tool, "get_list")
		self.assertIn("confirm_large", str(err))

	def test_row_guard_silent_under_threshold(self):
		rows = get_list(
			doctype="DocType",
			fields=["name"],
			limit=ROW_GUARD - 50,
		)
		self.assertLessEqual(len(rows), ROW_GUARD - 50)

	def test_row_guard_opt_in_bypasses(self):
		rows = get_list(
			doctype="DocType",
			fields=["name"],
			limit=ROW_GUARD + 50,
			confirm_large=True,
		)
		self.assertGreater(len(rows), ROW_GUARD)

	def test_permission_check_blocks_unauthorized_user(self):
		user_email = "listless@example.com"
		if not frappe.db.exists("User", user_email):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": user_email,
					"first_name": "Listless",
					"send_welcome_email": 0,
				}
			).insert(ignore_permissions=True)
		frappe.set_user(user_email)
		try:
			with self.assertRaises(PermissionDeniedError):
				get_list(doctype="Customer", fields=["name"])
		finally:
			frappe.set_user("Administrator")

	def test_child_table_without_parent_doctype_errors(self):
		"""A direct get_list on a child (istable) DocType with no parent_doctype
		must raise a clear InvalidArgumentError that names the parent - not the
		opaque 'no read permission' the old code produced."""
		with self.assertRaises(InvalidArgumentError) as cm:
			get_list(doctype="Contact Email", fields=["email_id"])
		msg = str(cm.exception)
		self.assertIn("child table", msg)
		self.assertIn("parent_doctype", msg)
		self.assertIn("Contact", msg)  # the discovered owning DocType

	def test_child_table_with_parent_doctype_reads_rows(self):
		"""With parent_doctype supplied the child rows are readable (here as
		Administrator - proves the arg is forwarded and the query runs)."""
		rows = get_list(
			doctype="Contact Email",
			fields=["parent", "email_id"],
			filters={"parent": self.contact_name},
			parent_doctype="Contact",
		)
		self.assertIn("jarvis-ts@example.com", {r["email_id"] for r in rows})

	def test_child_table_permission_derived_from_parent(self):
		"""A user who cannot read the parent DocType is denied the child rows
		even with parent_doctype set - access derives from the parent, so this
		is not a permission bypass. Uses the reported Timesheet Detail / Timesheet
		pair: Timesheet is role-restricted, and the perm check fires before any
		rows are fetched so no Timesheet needs to exist."""
		user_email = "childless@example.com"
		if not frappe.db.exists("User", user_email):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": user_email,
					"first_name": "Childless",
					"send_welcome_email": 0,
				}
			).insert(ignore_permissions=True)
		frappe.set_user(user_email)
		try:
			with self.assertRaises(PermissionDeniedError):
				get_list(
					doctype="Timesheet Detail",
					fields=["activity_type"],
					parent_doctype="Timesheet",
				)
		finally:
			frappe.set_user("Administrator")

	def test_parent_doctype_harmless_for_non_child(self):
		"""Passing parent_doctype on a normal (non-child) DocType is ignored."""
		rows = get_list(
			doctype="Customer",
			fields=["name"],
			filters={"customer_name": ["like", "Jarvis List%"]},
			parent_doctype="Anything",
		)
		self.assertEqual({r["name"] for r in rows}, {"Jarvis List A", "Jarvis List B"})

	# ``_list_rows(probe=True)`` is the dashboard runner's completeness-aware read: it
	# shares the public tool's validation and permission path and reads one row past
	# the limit to say whether more rows exist.
	PROBE_FILTERS = {"customer_name": ["like", "Jarvis List%"]}

	def _probe(self, **kwargs):
		return _list_rows(
			"Customer", filters=self.PROBE_FILTERS, probe=True, **{"fields": ["name"], **kwargs}
		)

	def test_reports_more_rows_when_matches_exceed_the_limit(self):
		rows, has_more, _ = self._probe(limit=1)
		self.assertEqual(len(rows), 1)
		self.assertTrue(has_more)

	def test_reports_no_more_rows_on_an_exact_fit(self):
		rows, has_more, _ = self._probe(limit=2)
		self.assertEqual(len(rows), 2)
		self.assertFalse(has_more)

	def test_public_limit_ceiling_stays_1000_while_the_probe_reads_one_extra(self):
		with self.assertRaises(InvalidArgumentError):
			get_list(doctype="Customer", fields=["name"], limit=1001)
		with patch.object(frappe, "get_list", return_value=[]) as fetch:
			self._probe(limit=1000)
		self.assertEqual(fetch.call_args.kwargs["limit"], 1001)

	def test_public_tool_reads_exactly_the_limit_and_keeps_its_shape(self):
		with patch.object(frappe, "get_list", return_value=[{"name": "a"}]) as fetch:
			rows = get_list(doctype="Customer", fields=["name"], limit=7)
		self.assertEqual(fetch.call_args.kwargs["limit"], 7)
		self.assertEqual(rows, [{"name": "a"}])

	def test_refuses_a_requested_field_the_viewer_cannot_read(self):
		for fields in (["customer_type"], ["count(customer_type) as total"]):
			with (
				patch("jarvis.tools.get_list.get_permitted_fields", return_value=["name"]),
				patch.object(frappe, "get_list") as fetch,
				self.assertRaises(PermissionDeniedError) as denied,
			):
				self._probe(fields=fields)
			self.assertIn("customer_type", str(denied.exception))
			fetch.assert_not_called()

	def test_runs_the_publics_doctype_permission_check(self):
		with (
			patch.object(frappe, "has_permission", return_value=False),
			self.assertRaises(PermissionDeniedError),
		):
			self._probe(limit=1)

	def test_probe_reads_a_child_table_through_its_parent(self):
		rows, has_more, _ = _list_rows(
			"Contact Email",
			fields=["email_id"],
			filters={"parent": self.contact_name},
			parent_doctype="Contact",
			limit=1,
			probe=True,
		)
		self.assertEqual([r["email_id"] for r in rows], ["jarvis-ts@example.com"])
		self.assertFalse(has_more)

	def test_denied_field_error_carries_the_field_names(self):
		with (
			patch("jarvis.tools.get_list.get_permitted_fields", return_value=["name"]),
			self.assertRaises(RequestedFieldsDeniedError) as denied,
		):
			self._probe(fields=["name", "customer_type"])
		self.assertEqual(denied.exception.fields, ["customer_type"])
		self.assertIn("ask again without them", str(denied.exception))

	def test_a_virtual_field_is_refused_not_dropped_into_an_empty_answer(self):
		# Frappe selects no virtual column: it drops the field and, with it, every row.
		for kwargs in ({"probe": True}, {"list_mode": "list-page-v1"}):
			with (
				patch.object(frappe, "get_list") as fetch,
				self.assertRaises(InvalidArgumentError) as refused,
			):
				_list_rows("Scheduled Job Type", fields=["next_execution"], **kwargs)
			self.assertIn("next_execution", str(refused.exception))
			# Loading the DocType meta calls get_list too; the rows themselves must not be read.
			self.assertEqual([c for c in fetch.call_args_list if c.args[:1] == ("Scheduled Job Type",)], [])

	def test_an_alias_spelling_a_denied_field_is_not_a_read_of_it(self):
		for kwargs in ({"probe": True}, {"list_mode": "list-page-v1"}):
			with (
				patch("jarvis.tools.get_list.get_permitted_fields", return_value=["name"]),
				patch.object(frappe, "get_list", return_value=[]),
			):
				_list_rows("Customer", fields=["name as customer_type"], **kwargs)

	def test_paged_mode_refuses_a_denied_field_behind_an_alias(self):
		with (
			patch("jarvis.tools.get_list.get_permitted_fields", return_value=["name"]),
			patch.object(frappe, "get_list") as fetch,
			self.assertRaises(PermissionDeniedError) as denied,
		):
			_list_rows("Customer", fields=["customer_type as ct"], list_mode="list-page-v1")
		self.assertIn("customer_type", str(denied.exception))
		fetch.assert_not_called()

	def test_an_aggregate_dict_on_a_denied_field_is_refused(self):
		with (
			patch("jarvis.tools.get_list.get_permitted_fields", return_value=["name"]),
			patch.object(frappe, "get_list") as fetch,
			self.assertRaises(PermissionDeniedError) as denied,
		):
			self._probe(fields=[{"MAX": "customer_type"}])
		self.assertIn("customer_type", str(denied.exception))
		fetch.assert_not_called()

	def test_a_quoted_literal_spelling_a_denied_field_is_not_a_read_of_it(self):
		with (
			patch("jarvis.tools.get_list.get_permitted_fields", return_value=["name"]),
			patch.object(frappe, "get_list", return_value=[]),
		):
			self._probe(fields=["concat(name, 'customer_type') as label"])

	def test_a_quote_trick_in_a_requested_field_is_still_refused(self):
		for fields in (
			[{"MAX": '"\'", customer_type, "\'"'}],
			['sum("\'" , customer_type , "\'")'],
			["sum(1 -- '\n+ customer_type) -- '"],
			["1 + -- as\n customer_type"],
			[{"MAX": "1 + # as\n customer_type"}],
		):
			with (
				self.subTest(fields=fields),
				patch("jarvis.tools.get_list.get_permitted_fields", return_value=["name"]),
				patch.object(frappe, "get_list") as fetch,
				self.assertRaises(PermissionDeniedError) as denied,
			):
				_list_rows("Customer", fields=fields, probe=True)
			self.assertIn("customer_type", str(denied.exception))
			self.assertEqual([c for c in fetch.call_args_list if c.args[:1] == ("Customer",)], [])


class TestSelectEntryFieldnames(FrappeTestCase):
	def test_reads_the_fields_not_the_functions_or_aliases(self):
		cases = [
			("name as n", ["name"]),
			("name AS `n`", ["name"]),
			("name", ["name"]),
			("sum(rate) as total", ["rate"]),
			("max(rate)", ["rate"]),
			("`tabItem`.`rate` as r", ["tabItem", "rate"]),
			("concat(name, 'rate x') as label", ["name"]),
			("concat(name, 'it''s rate') as label", ["name"]),
			# Fail closed: a backslash or an unterminated quote may be read differently
			# by MariaDB, so nothing inside is skipped (the alias too).
			("concat(name, 'it\\'s rate') as label", ["name", "it", "s", "rate", "as", "label"]),
			("concat(name, 'unterminated rate", ["name", "unterminated", "rate"]),
			('concat(name, "rate") as label', ["name", "rate"]),
			({"MAX": "rate"}, ["rate"]),
			({"CONCAT": ["name", {"IFNULL": ["rate", "''"]}], "as": "k"}, ["name", "rate"]),
			({"items": ["rate"]}, []),
			({"COUNT": "*"}, []),
			(7, []),
		]
		for entry, expected in cases:
			with self.subTest(entry=entry):
				self.assertEqual(_entry_fieldnames(entry), expected)

	def test_a_field_run_of_32k_spaces_is_linear(self):
		for entry in ("name" + " " * 32000, " " * 32000 + "x", "name as" + " " * 32000 + "n"):
			started = time.monotonic()
			_entry_fieldnames(entry)
			self.assertLess(time.monotonic() - started, 0.1)

	def test_a_quote_trick_never_hides_a_field(self):
		"""Each payload reads ``rate`` in MariaDB; a scanner that took ``"'"`` or a
		comment's ``'`` as opening a literal would skip it."""
		payloads = [
			'"\'", rate, "\'"',
			'sum("\'" , rate , "\'")',
			"sum(1 -- '\n+ rate) -- '",
			"sum(1 /* ' */ + rate) /* ' */",
			"sum(1 # '\n+ rate) # '",
			"concat('\\', rate, '\\')",
			# A comment hides where a trailing alias starts: MariaDB reads rate.
			"1 + -- as\n rate",
			"1 + # as\n rate",
			"sum(1) + -- as\n rate",
		]
		for payload in payloads:
			with self.subTest(payload=payload):
				self.assertIn("rate", _idents(payload))
				self.assertIn("rate", _entry_fieldnames({"MAX": payload}))
				self.assertIn("rate", _entry_fieldnames(payload))
