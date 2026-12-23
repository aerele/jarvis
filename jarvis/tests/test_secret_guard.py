"""The agent's read tools hold the rule the prompt states: never surface credentials.

compute's own refusals are covered in test_compute.py; the shared definitions are the
same module, so these tests cover the other tools. Run as Administrator on purpose: no
role may read a credential through the agent.
"""

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.exceptions import InvalidArgumentError, PermissionDeniedError
from jarvis.tools._export.resolvers import from_query
from jarvis.tools.download_pdf import download_pdf
from jarvis.tools.get_doc import get_doc
from jarvis.tools.get_linked_docs import get_linked_docs
from jarvis.tools.get_list import assert_no_secret_read, get_list, strip_selected_secrets
from jarvis.tools.query import query

_TODO_USER = {
	"from": "ToDo",
	"alias": "t",
	"joins": [{"doctype": "User", "alias": "u", "on": {"u.name": "t.allocated_to"}}],
}


class TestReadToolsRefuseSecrets(FrappeTestCase):
	def test_a_whole_secret_doctype_is_refused_by_every_entry_point(self):
		with self.assertRaisesRegex(PermissionDeniedError, "credentials"):
			get_list("OAuth Bearer Token")
		with self.assertRaisesRegex(PermissionDeniedError, "credentials"):
			get_doc("OAuth Bearer Token", "any-token")
		with self.assertRaisesRegex(PermissionDeniedError, "credentials"):
			query({"from": "OAuth Client", "select": ["name"]})
		with self.assertRaisesRegex(PermissionDeniedError, "credentials"):
			download_pdf("Token Cache", "x")

	def test_get_list_shapes_that_name_another_table_or_change_case_are_refused(self):
		for kwargs in (
			{"filters": [["User", "api_key", "like", "a%"]]},  # four-part condition
			{"filters": {"API_KEY": ["like", "a%"]}},  # column names ignore case
			{"order_by": "`tabUser`.`api_key` asc"},  # table-qualified sort
			{"filters": [["OAuth Bearer Token", "access_token", "like", "a%"]]},
		):
			with self.subTest(kwargs=kwargs), self.assertRaises(PermissionDeniedError):
				get_list("User", **kwargs)

	def test_a_deleted_credential_record_is_not_readable_through_its_copy(self):
		from jarvis.tools._secret_guard import scrub_deleted_copy

		kept = scrub_deleted_copy("Deleted Document", {"deleted_doctype": "ToDo", "data": "{}"})
		self.assertIn("data", kept)
		for was in ("OAuth Bearer Token", "Connected App", "User", None):
			with self.subTest(was=was):
				row = {"deleted_doctype": was, "data": "{}"} if was else {"data": "{}"}
				self.assertNotIn("data", scrub_deleted_copy("Deleted Document", row))

	def test_get_list_reads_a_deleted_copy_only_when_pinned_to_safe_doctypes(self):
		ok = get_list("Deleted Document", fields=["data"], filters={"deleted_doctype": "ToDo"})
		self.assertIsInstance(ok, list | dict)
		for kwargs in (
			{"fields": ["data"]},  # not pinned
			{"fields": ["data as x"], "filters": {"deleted_doctype": "OAuth Bearer Token"}},  # alias
			{"fields": ["*"], "filters": {"deleted_doctype": ["in", ["ToDo", "Connected App"]]}},
			{"fields": ["data"], "filters": {"deleted_doctype": ["like", "%"]}},
			{"fields": ["data"], "filters": {"deleted_doctype": "User"}},  # has api_key
			{"fields": ["data"], "filters": {"deleted_doctype": "OAuth Bearer Token "}},  # trailing space
			{"fields": ["data"], "filters": {"deleted_doctype": "oauth bearer token"}},  # case
			{"fields": ["*, name"]},  # star inside a comma entry, not pinned
			{"fields": [{"CONCAT": ["name", "data"], "as": "x"}]},  # inside a function
		):
			with self.subTest(kwargs=kwargs), self.assertRaises(PermissionDeniedError):
				get_list("deleted document", **kwargs)

	def test_a_star_in_any_unusual_form_is_refused(self):
		for entry in ("distinct *", "`tabUser`.* as u", "(*)"):
			with self.subTest(entry=entry), self.assertRaises(PermissionDeniedError):
				get_list("User", fields=[entry])

	def test_arithmetic_and_count_stars_are_not_column_stars(self):
		from jarvis.tools.get_list import _star_parts

		for entry in ("count(*) as n", "ifnull(count(*), 0) as n", "sum(qty * rate) as total"):
			with self.subTest(entry=entry):
				self.assertEqual(_star_parts(entry), [])
		self.assertEqual(_star_parts("name, *"), ["*"])

	def test_a_bare_secret_name_is_refused_once_its_table_is_named(self):
		with self.assertRaises(PermissionDeniedError):
			get_list("ToDo", fields=["name", "api_key"], filters=[["User", "enabled", "=", 1]])

	def test_double_qualified_and_double_quoted_references_are_refused(self):
		for entry in ("a.b.api_key", '"tabUser".api_key', "1 -- x\n + `tabUser`.api_key"):
			with self.subTest(entry=entry), self.assertRaises(InvalidArgumentError):
				get_list("ToDo", fields=[entry])
		with self.assertRaisesRegex(PermissionDeniedError, "api_key"):
			get_list("User", fields=["1 -- x\n + api_key"])

	def test_logs_and_history_stay_readable_outside_compute(self):
		# Users ask why a mail failed, what an error was and what changed on a record:
		# only compute hides these stores. The read tools must keep answering.
		from jarvis.tools import _secret_guard

		for doctype in ("Error Log", "Email Queue", "Version"):
			with self.subTest(doctype=doctype):
				self.assertFalse(_secret_guard.is_secret_doctype(doctype))
		self.assertNotIn("data", _secret_guard.secret_fields("Version"))
		self.assertIn("data", _secret_guard.secret_fields("Version", wide=True))
		self.assertTrue(_secret_guard.is_secret_doctype("Error Log", wide=True))
		self.assertIsInstance(get_list("Version", fields=["name", "data"], limit=1), (list, dict))

	def test_version_data_is_returned_without_credential_values(self):
		diff = {
			"changed": [["api_key", "old-key", "new-key"], ["full_name", "a", "b"]],
			"added": [["social_logins", {"userid": "social-id"}], ["roles", {"role": "Blogger"}]],
			"row_changed": [["roles", 0, "r1", [["role", "a", "b"]]]],
		}
		version = frappe.get_doc(
			{"doctype": "Version", "ref_doctype": "User", "docname": "x", "data": frappe.as_json(diff)}
		).insert(ignore_permissions=True)
		rows = get_list("Version", fields=["data"], filters={"name": version.name})
		self.assertEqual(list(rows[0]), ["data"])  # ref_doctype was only borrowed
		for data in (rows[0]["data"], get_doc("Version", version.name)["data"]):
			kept = frappe.parse_json(data)
			self.assertEqual(kept["changed"], [["full_name", "a", "b"]])
			self.assertEqual(kept["added"], [["roles", {"role": "Blogger"}]])
			self.assertEqual(kept["row_changed"], diff["row_changed"])

	def test_version_data_is_scrubbed_in_child_rows_and_dropped_when_unknown(self):
		from jarvis.tools._secret_guard import scrub_version_data

		headers = {"key": "Authorization", "value": "token"}
		data = frappe.as_json(
			{
				"removed": [["webhook_headers", headers]],
				"row_changed": [["webhook_headers", 0, "r1", [["value", "a", "b"]]]],
			}
		)
		row = scrub_version_data("Version", {"ref_doctype": "Webhook", "data": data})
		kept = frappe.parse_json(row["data"])
		self.assertEqual(kept["removed"], [["webhook_headers", {"key": "Authorization"}]])
		self.assertEqual(kept["row_changed"], [["webhook_headers", 0, "r1", []]])
		for ref_doctype, text in (
			(None, data),
			("Connected App", data),
			("No Such DocType", data),
			("ToDo", "{not json"),
		):
			with self.subTest(ref_doctype=ref_doctype):
				row = scrub_version_data("Version", {"ref_doctype": ref_doctype, "data": text})
				self.assertNotIn("data", row)

	def test_version_data_is_refused_where_it_cannot_be_scrubbed(self):
		for kwargs in (
			{"fields": ["data as x"]},
			{"fields": ["data", "docname as ref_doctype"]},  # would fake the doctype checked
			{"fields": ["DATA"]},
			{"fields": [{"IFNULL": ["data", "''"]}]},
			{"filters": {"data": ["like", "%api_key%"]}},
			{"order_by": "data asc"},
		):
			with self.subTest(kwargs=kwargs), self.assertRaisesRegex(PermissionDeniedError, "Version.data"):
				get_list("Version", **kwargs)
		with self.assertRaisesRegex(PermissionDeniedError, "Version.data"):
			query({"from": "Version", "select": ["data"]})
		with self.assertRaisesRegex(PermissionDeniedError, "Version.data"):
			from_query("Version", fields=["data"])

	def test_a_print_that_could_show_a_credential_is_refused(self):
		from jarvis.tools._secret_guard import refuse_printed_secrets
		from jarvis.tools.send_email import _send_one

		with self.assertRaisesRegex(PermissionDeniedError, "api_key"):
			download_pdf("User", "Administrator")
		with self.assertRaisesRegex(PermissionDeniedError, "api_key"):
			_send_one(["a@example.com"], "s", "c", "User", "Administrator", print_format="Standard")
		with self.assertRaisesRegex(PermissionDeniedError, "Webhook Header.value"):
			refuse_printed_secrets("Webhook")  # the credential sits in a child table
		# A credential store, and the two doctypes that keep whole records as JSON.
		for doctype in ("OAuth Bearer Token", "Deleted Document", "Version"):
			with self.subTest(doctype=doctype), self.assertRaises(PermissionDeniedError):
				refuse_printed_secrets(doctype)
		refuse_printed_secrets("ToDo")

	def test_a_secret_doctype_hidden_behind_a_join_is_refused(self):
		spec = {
			"from": "User",
			"alias": "u",
			"joins": [{"doctype": "OAuth Bearer Token", "alias": "b", "on": {"b.user": "u.name"}}],
			"select": ["u.name"],
		}
		with self.assertRaisesRegex(PermissionDeniedError, "credentials"):
			query(spec)

	def test_get_doc_drops_credentials_and_keeps_ordinary_fields(self):
		doc = get_doc("User", "Administrator")
		self.assertNotIn("api_key", doc)
		self.assertNotIn("api_secret", doc)
		self.assertNotIn("reset_password_key", doc)
		self.assertEqual(doc["name"], "Administrator")
		self.assertIn("email", doc)

	def test_get_doc_drops_a_plain_text_key_of_a_settings_record(self):
		doc = get_doc("Google Settings")
		self.assertNotIn("api_key", doc)
		self.assertIn("enable", doc)

	def test_get_doc_refuses_to_page_or_pick_a_secret_field(self):
		with self.assertRaisesRegex(PermissionDeniedError, "api_key"):
			get_doc("User", "Administrator", fields=["api_key"])

	def test_get_list_refuses_selecting_filtering_or_sorting_a_secret_field(self):
		for kwargs in (
			{"fields": ["name", "api_key"]},
			{"fields": [{"MAX": "api_secret"}]},
			{"filters": [["api_key", "like", "a%"]]},
			{"filters": {"reset_password_key": ["like", "a%"]}},
			{"order_by": "api_key desc"},
			{"fields": [{"CONCAT": ["name", {"IFNULL": ["api_key", "''"]}], "as": "k"}]},  # nested
		):
			with self.subTest(kwargs=kwargs), self.assertRaisesRegex(PermissionDeniedError, "credentials"):
				get_list("User", **kwargs)

	def test_get_list_star_select_drops_secret_columns(self):
		rows = get_list("User", fields=["*"], filters={"name": "Administrator"})
		self.assertEqual(rows[0]["name"], "Administrator")
		self.assertNotIn("api_key", rows[0])
		self.assertNotIn("api_secret", rows[0])

	def test_a_star_hidden_in_a_comma_entry_still_drops_secret_columns(self):
		# Frappe splits "*, name" into two fields, so the star must be seen inside the entry.
		for fields in (["*, name"], ["name, *"], "*, name"):
			with self.subTest(fields=fields):
				try:
					rows = get_list("User", fields=fields, filters={"name": "Administrator"})
				except frappe.DataError:
					continue  # Frappe 15 refuses a star after a comma itself, so nothing is read
				self.assertEqual(rows[0]["name"], "Administrator")
				self.assertNotIn("api_key", rows[0])
				self.assertNotIn("reset_password_key", rows[0])

	def test_a_star_of_another_table_is_refused(self):
		for fields in (["`tabUser`.*"], ["name, `tabUser`.*"], ["allocated_to.*"]):
			with self.subTest(fields=fields), self.assertRaises(PermissionDeniedError):
				assert_no_secret_read("ToDo", fields, None, None)
		assert_no_secret_read("ToDo", ["`tabToDo`.*", "count(*)"], None, None)

	def test_a_star_keeps_a_column_named_like_a_secret_of_a_linked_doctype(self):
		# Webhook nests Webhook Header, whose "value" is a credential. A Webhook column
		# that is also called "value" is its own and stays.
		rows = strip_selected_secrets("Webhook", ["*"], [{"name": "w", "value": "keep"}])
		self.assertEqual(rows, [{"name": "w", "value": "keep"}])
		rows = strip_selected_secrets("Webhook Header", ["*"], [{"key": "k", "value": "secret"}])
		self.assertEqual(rows, [{"key": "k"}])

	def test_references_are_checked_against_the_doctype_they_read(self):
		# A bare name secret only on a linked doctype is not secret here.
		assert_no_secret_read("Webhook", ["name", "value"], {"value": "x"}, "value asc")
		assert_no_secret_read("ToDo", ["allocated_to.full_name"], None, None)
		for fields, filters in (
			(["allocated_to.api_key"], None),  # dotted link reference
			(["webhook_headers.value"], None),  # dotted child table reference
			(["`tabUser`.`api_key`"], None),
			(["name"], [["User", "api_key", "like", "a%"]]),  # four-part filter
			(["name"], {"allocated_to.api_secret": "x"}),
			([{"webhook_headers": [{"IFNULL": ["value", "''"]}]}], None),  # inside a child query
		):
			with self.subTest(fields=fields, filters=filters), self.assertRaises(PermissionDeniedError):
				assert_no_secret_read(
					"ToDo" if "webhook" not in str(fields) else "Webhook", fields, filters, None
				)

	def test_an_unresolvable_reference_fails_closed_only_for_named_doctypes(self):
		assert_no_secret_read("ToDo", ["nolink.api_key"], None, None)
		with self.assertRaises(PermissionDeniedError):
			assert_no_secret_read("ToDo", ["nolink.api_key"], [["User", "name", "=", "x"]], None)

	def test_a_credential_parent_doctype_is_refused(self):
		with self.assertRaisesRegex(PermissionDeniedError, "credentials"):
			assert_no_secret_read("ToDo", None, None, None, parent_doctype="OAuth Bearer Token")

	def test_filters_that_cannot_be_read_are_refused(self):
		group = [["status", "=", "Open"], "or", ["status", "=", "Closed"]]
		for filters in (
			"{not json",
			5,
			[["status", "=", "Open"], "or"],
			[group],  # a list where the field goes
			[[["ToDo"], "status", "=", "Open"]],  # a list where the doctype goes
			["name", "like", "api_key"],  # flat: Frappe would swap it with the fields
		):
			with self.subTest(filters=filters), self.assertRaises(InvalidArgumentError):
				assert_no_secret_read("ToDo", ["name"], filters, None)
		with self.assertRaises(InvalidArgumentError):
			assert_no_secret_read("ToDo", [{"MAX": {"name"}}], None, None)  # a set cannot be walked
		# The alias of an expression is a name, not a read.
		assert_no_secret_read("User", [{"MAX": "name", "as": "api_key"}], None, None)
		# An "or" in the filters must never widen a pin on the deleted copy.
		with self.assertRaises(InvalidArgumentError):
			get_list("Deleted Document", fields=["data"], filters=[["deleted_doctype", "=", "ToDo"], "or"])

	def test_query_refuses_a_secret_column_directly_and_through_a_join_alias(self):
		for clause in (
			{"select": ["u.api_key"]},
			{"select": ["t.name"], "where": [{"field": "u.api_key", "op": "like", "value": "a%"}]},
			{"select": ["t.name"], "order_by": [{"field": "u.api_secret"}]},
			{"select": [{"agg": "max", "field": "u.api_key", "as": "k"}]},
		):
			with self.subTest(clause=clause), self.assertRaisesRegex(PermissionDeniedError, "api_"):
				query({**_TODO_USER, **clause})
		with self.assertRaisesRegex(PermissionDeniedError, "api_key"):
			query({"from": "User", "select": ["api_key"]})
		with self.assertRaisesRegex(PermissionDeniedError, "deleted_doctype"):
			query({"from": "Deleted Document", "select": ["data"]})

	def test_linked_names_of_a_secret_doctype_are_not_listed(self):
		linked = get_linked_docs("User", "Administrator")["linked"]
		self.assertNotIn("OAuth Bearer Token", linked)

	def test_ordinary_reads_are_unchanged(self):
		self.assertEqual(get_list("User", filters={"name": "Administrator"})[0]["name"], "Administrator")
		self.assertEqual(
			query(
				{
					"from": "User",
					"select": ["name", "email"],
					"where": [{"field": "name", "op": "=", "value": "Administrator"}],
				}
			)["rows"][0]["name"],
			"Administrator",
		)
		self.assertTrue(frappe.db.exists("User", "Administrator"))
