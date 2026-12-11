"""Unit tests for jarvis.chat.dashboard_filters (parse / validate / bind).
Pure functions plus frappe.db.exists lookups; no dashboards are saved here."""

from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat.dashboard_filters import (
	FilterRequiredError,
	bind_spec,
	check_placeholders,
	coerce_values,
	is_token,
	lookup_user_default,
	normalize_filter_rows,
	parse_filters_block,
	resolve_defaults_with_status,
	resolve_token_values,
	validate_filter_defs,
)
from jarvis.exceptions import InvalidArgumentError

ITEM = {"fieldname": "item", "label": "Item", "fieldtype": "Link", "options": "Item"}
ITEM_REQ = {**ITEM, "reqd": 1}
HTML = (
	'<html><body><script type="application/json" id="jarvis-filters">'
	'{"filters": [{"fieldname": "item", "label": "Item", "fieldtype": "Link", "options": "Item"}]}'
	"</script></body></html>"
)

COMPANY_TOKEN = {
	"fieldname": "company",
	"label": "Company",
	"fieldtype": "Link",
	"options": "Company",
	"default": "$user_default",
}


@contextmanager
def company_defaults(per_user: dict, global_value=None):
	"""Set the (scrubbed-key) Company default per user and the global one, then
	restore. A user missing from ``per_user`` is not touched; ``None`` means no
	default. The global default is cleared too, because it shows through for a
	user who has none of their own."""
	key = "company"
	users = list(per_user)
	saved_global = frappe.defaults.get_defaults_for("__default").get(key)
	saved = {u: frappe.defaults.get_defaults_for(u).get(key) for u in users}

	def put(parent, value):
		frappe.defaults.clear_default(key, parent=parent)
		if value:
			frappe.defaults.set_default(key, value, parent)

	try:
		put("__default", global_value)
		for u, v in per_user.items():
			put(u, v)
		yield
	finally:
		put("__default", saved_global)
		for u, v in saved.items():
			put(u, v)


class TestParseAndValidate(FrappeTestCase):
	def test_no_block_is_empty(self):
		self.assertEqual(parse_filters_block("<h1>x</h1>"), [])

	def test_block_parses(self):
		self.assertEqual(parse_filters_block(HTML), [ITEM])

	def test_malformed_block_throws(self):
		bad = HTML.replace('{"filters"', '{"filtres"')
		with self.assertRaises(frappe.ValidationError):
			parse_filters_block(bad)

	def test_normalize_fills_defaults(self):
		rows = normalize_filter_rows([ITEM])
		self.assertEqual(
			rows,
			[
				{
					"fieldname": "item",
					"label": "Item",
					"fieldtype": "Link",
					"options": "Item",
					"default_value": "",
					"reqd": 0,
				}
			],
		)

	def test_validate_ok(self):
		validate_filter_defs(normalize_filter_rows([ITEM]))

	def test_validate_rejects_unknown_key(self):
		with self.assertRaises(frappe.ValidationError):
			validate_filter_defs(normalize_filter_rows([{**ITEM, "bogus": 1}]))

	def test_validate_rejects_bad_fieldname(self):
		with self.assertRaises(frappe.ValidationError):
			validate_filter_defs(normalize_filter_rows([{**ITEM, "fieldname": "Item-1"}]))

	def test_validate_rejects_duplicate(self):
		with self.assertRaises(frappe.ValidationError):
			validate_filter_defs(normalize_filter_rows([ITEM, ITEM]))

	def test_validate_rejects_non_link_type(self):
		with self.assertRaises(frappe.ValidationError):
			validate_filter_defs(normalize_filter_rows([{**ITEM, "fieldtype": "Date", "options": ""}]))

	def test_validate_rejects_missing_or_child_options(self):
		with self.assertRaises(frappe.ValidationError):
			validate_filter_defs(normalize_filter_rows([{**ITEM, "options": ""}]))
		with self.assertRaises(frappe.ValidationError):
			validate_filter_defs(normalize_filter_rows([{**ITEM, "options": "Sales Invoice Item"}]))
		with self.assertRaises(frappe.ValidationError):
			validate_filter_defs(normalize_filter_rows([{**ITEM, "options": "No Such DocType"}]))

	def test_validate_rejects_too_many(self):
		rows = normalize_filter_rows([{**ITEM, "fieldname": f"f{i}"} for i in range(9)])
		with self.assertRaises(frappe.ValidationError):
			validate_filter_defs(rows)


class TestPlaceholders(FrappeTestCase):
	def test_query_where_value_ok(self):
		spec = {
			"from": "Sales Invoice",
			"where": [{"field": "customer", "op": "=", "value": {"$filter": "item"}}],
		}
		self.assertEqual(check_placeholders("query", spec, {"item"}), {"item"})

	def test_query_nested_exists_ok(self):
		spec = {
			"from": "Sales Invoice",
			"where": [
				{
					"op": "exists",
					"value": {
						"from": "Sales Invoice Item",
						"where": [{"field": "item_code", "op": "=", "value": {"$filter": "item"}}],
					},
				}
			],
		}
		self.assertEqual(check_placeholders("query", spec, {"item"}), {"item"})

	def test_query_placeholder_in_field_rejected(self):
		spec = {"from": "Sales Invoice", "where": [{"field": {"$filter": "item"}, "op": "=", "value": "x"}]}
		with self.assertRaises(InvalidArgumentError):
			check_placeholders("query", spec, {"item"})

	def test_query_placeholder_in_from_rejected(self):
		with self.assertRaises(InvalidArgumentError):
			check_placeholders("query", {"from": {"$filter": "item"}}, {"item"})

	def test_undeclared_name_rejected(self):
		spec = {
			"from": "Sales Invoice",
			"where": [{"field": "customer", "op": "=", "value": {"$filter": "nope"}}],
		}
		with self.assertRaises(InvalidArgumentError):
			check_placeholders("query", spec, {"item"})

	def test_get_list_dict_and_list_forms(self):
		d = {"doctype": "Sales Invoice", "filters": {"customer": {"$filter": "item"}}}
		lst = {"doctype": "Sales Invoice", "filters": [["customer", "=", {"$filter": "item"}]]}
		self.assertEqual(check_placeholders("get_list", d, {"item"}), {"item"})
		self.assertEqual(check_placeholders("get_list", lst, {"item"}), {"item"})

	def test_get_list_placeholder_in_doctype_rejected(self):
		with self.assertRaises(InvalidArgumentError):
			check_placeholders("get_list", {"doctype": {"$filter": "item"}}, {"item"})

	def test_run_report_filters_ok_and_name_rejected(self):
		ok = {"report_name": "R", "filters": {"item_code": {"$filter": "item"}}}
		self.assertEqual(check_placeholders("run_report", ok, {"item"}), {"item"})
		with self.assertRaises(InvalidArgumentError):
			check_placeholders("run_report", {"report_name": {"$filter": "item"}}, {"item"})


class TestValuesAndBind(FrappeTestCase):
	def setUp(self):
		self.rows = normalize_filter_rows([ITEM])
		self.rows_req = normalize_filter_rows([ITEM_REQ])

	def test_coerce_ok_and_empty(self):
		self.assertEqual(coerce_values(self.rows, {"item": "ITEM-001"}), {"item": "ITEM-001"})
		self.assertEqual(coerce_values(self.rows, None), {"item": ""})
		self.assertEqual(coerce_values(self.rows, {"item": None}), {"item": ""})

	def test_coerce_rejects_unknown_and_bad(self):
		with self.assertRaises(InvalidArgumentError):
			coerce_values(self.rows, {"other": "x"})
		with self.assertRaises(InvalidArgumentError):
			coerce_values(self.rows, {"item": ["a"]})
		with self.assertRaises(InvalidArgumentError):
			coerce_values(self.rows, {"item": "x" * 141})

	def test_resolve_defaults_literal_and_user_default(self):
		rows = normalize_filter_rows([{**ITEM, "default": "ITEM-001"}])
		self.assertEqual(
			resolve_defaults_with_status(rows, "Administrator"),
			{"item": {"status": "ok", "value": "ITEM-001"}},
		)
		rows = normalize_filter_rows([{**ITEM, "options": "Company", "default": "$user_default"}])
		# frappe.defaults.get_user_default("Company", ...) falls back to the SCRUBBED
		# key ("company") for any key that differs from its scrub (every DocType name
		# does): a value set under the raw "Company" key is never read back. Use the
		# scrubbed key here, matching how ERPNext itself calls set_user_default.
		frappe.defaults.set_user_default("company", "Jarvis Agebt", "Administrator")
		self.assertEqual(
			resolve_defaults_with_status(rows, "Administrator"),
			{"item": {"status": "ok", "value": "Jarvis Agebt"}},
		)
		frappe.defaults.clear_user_default("company", "Administrator")

	def test_bind_query_substitutes(self):
		spec = {
			"from": "Sales Invoice",
			"where": [{"field": "customer", "op": "=", "value": {"$filter": "item"}}],
		}
		out = bind_spec("query", spec, self.rows, {"item": "C-1"})
		self.assertEqual(out["where"], [{"field": "customer", "op": "=", "value": "C-1"}])
		# input untouched
		self.assertEqual(spec["where"][0]["value"], {"$filter": "item"})

	def test_bind_query_drops_empty_optional(self):
		spec = {
			"from": "Sales Invoice",
			"where": [
				{"field": "docstatus", "op": "=", "value": 1},
				{"field": "customer", "op": "=", "value": {"$filter": "item"}},
			],
			"having": [{"agg": "sum", "field": "grand_total", "op": ">", "value": {"$filter": "item"}}],
		}
		out = bind_spec("query", spec, self.rows, {"item": ""})
		self.assertEqual(out["where"], [{"field": "docstatus", "op": "=", "value": 1}])
		self.assertNotIn("having", out)

	def test_bind_query_required_empty_raises(self):
		spec = {
			"from": "Sales Invoice",
			"where": [{"field": "customer", "op": "=", "value": {"$filter": "item"}}],
		}
		with self.assertRaises(FilterRequiredError) as cm:
			bind_spec("query", spec, self.rows_req, {"item": ""})
		self.assertEqual(cm.exception.fieldname, "item")
		self.assertEqual(cm.exception.label, "Item")

	def test_bind_query_keeps_a_predicate_with_no_value(self):
		"""``is null`` / ``is not null`` carry no ``value`` key: binding leaves them as
		they are instead of failing every run of the source with KeyError."""
		spec = {
			"from": "Sales Invoice",
			"where": [
				{"field": "customer", "op": "=", "value": {"$filter": "item"}},
				{"field": "project", "op": "is not null"},
			],
			"having": [{"agg": "max", "field": "due_date", "op": "is null"}],
		}
		out = bind_spec("query", spec, self.rows, {"item": "C-1"})
		self.assertEqual(
			out["where"],
			[
				{"field": "customer", "op": "=", "value": "C-1"},
				{"field": "project", "op": "is not null"},
			],
		)
		self.assertEqual(out["having"], [{"agg": "max", "field": "due_date", "op": "is null"}])
		out = bind_spec("query", spec, self.rows, {"item": ""})
		self.assertEqual(out["where"], [{"field": "project", "op": "is not null"}])

	def test_placeholder_check_accepts_a_predicate_with_no_value(self):
		spec = {
			"from": "Sales Invoice",
			"where": [
				{"field": "customer", "op": "=", "value": {"$filter": "item"}},
				{"field": "project", "op": "is null"},
			],
		}
		self.assertEqual(check_placeholders("query", spec, {"item"}), {"item"})

	def test_bind_get_list_dict_and_list(self):
		d = {"doctype": "Sales Invoice", "filters": {"customer": {"$filter": "item"}, "docstatus": 1}}
		self.assertEqual(
			bind_spec("get_list", d, self.rows, {"item": "C-1"})["filters"],
			{"customer": "C-1", "docstatus": 1},
		)
		self.assertEqual(bind_spec("get_list", d, self.rows, {"item": ""})["filters"], {"docstatus": 1})
		lst = {
			"doctype": "Sales Invoice",
			"filters": [["customer", "=", {"$filter": "item"}], ["docstatus", "=", 1]],
		}
		self.assertEqual(
			bind_spec("get_list", lst, self.rows, {"item": ""})["filters"], [["docstatus", "=", 1]]
		)

	def test_bind_run_report(self):
		spec = {"report_name": "R", "filters": {"item_code": {"$filter": "item"}, "company": "X"}}
		self.assertEqual(
			bind_spec("run_report", spec, self.rows, {"item": "I-1"})["filters"],
			{"item_code": "I-1", "company": "X"},
		)
		self.assertEqual(bind_spec("run_report", spec, self.rows, {"item": ""})["filters"], {"company": "X"})


class TestUserDefaultLookup(FrappeTestCase):
	def setUp(self):
		self.row = normalize_filter_rows([COMPANY_TOKEN])[0]

	def test_lookup_returns_the_users_default(self):
		with company_defaults({"Administrator": "Dash Co A"}):
			self.assertEqual(
				lookup_user_default(self.row, "Administrator"), {"status": "ok", "value": "Dash Co A"}
			)

	def test_no_default_is_ok_and_empty(self):
		with company_defaults({"Administrator": None}):
			self.assertEqual(lookup_user_default(self.row, "Administrator"), {"status": "ok", "value": ""})

	def test_failed_lookup_is_failed_and_logged_once(self):
		with (
			patch("frappe.defaults.get_user_default", side_effect=RuntimeError("db down")),
			patch("jarvis.chat.dashboard_filters.frappe.log_error") as log_error,
		):
			self.assertEqual(lookup_user_default(self.row, "Administrator"), {"status": "failed"})
		log_error.assert_called_once()

	def test_with_status_covers_literals_and_tokens(self):
		rows = normalize_filter_rows([{**ITEM, "default": "ITEM-001"}, COMPANY_TOKEN])
		with company_defaults({"Administrator": "Dash Co A"}):
			out = resolve_defaults_with_status(rows, "Administrator")
		self.assertEqual(
			out,
			{
				"item": {"status": "ok", "value": "ITEM-001"},
				"company": {"status": "ok", "value": "Dash Co A"},
			},
		)

	def test_failed_lookup_log_names_the_filter_options_and_user(self):
		with (
			patch("frappe.defaults.get_user_default", side_effect=RuntimeError("db down")),
			patch("jarvis.chat.dashboard_filters.frappe.log_error") as log_error,
		):
			lookup_user_default(self.row, "viewer@example.com")
		kwargs = log_error.call_args.kwargs
		self.assertEqual(kwargs["title"], "Jarvis: dashboard filter default lookup failed")
		for part in ("company", "Company", "viewer@example.com", "RuntimeError"):
			self.assertIn(part, kwargs["message"])

	def test_a_failing_log_never_breaks_the_lookup(self):
		with (
			patch("frappe.defaults.get_user_default", side_effect=RuntimeError("db down")),
			patch("jarvis.chat.dashboard_filters.frappe.log_error", side_effect=RuntimeError("log down")),
		):
			self.assertEqual(lookup_user_default(self.row, "Administrator"), {"status": "failed"})

	def test_is_token_matches_the_trimmed_token_only(self):
		self.assertTrue(is_token("$user_default"))
		self.assertTrue(is_token("  $user_default "))
		for value in ("", "Company A", "$user_default2", None, 5, ["$user_default"]):
			self.assertFalse(is_token(value), value)


class TestResolveTokenValues(FrappeTestCase):
	def setUp(self):
		self.rows = normalize_filter_rows([COMPANY_TOKEN, {**ITEM, "default": "X"}])

	def test_swaps_a_token_for_the_users_default_and_leaves_other_values(self):
		with company_defaults({"Administrator": "Dash Co A"}):
			out = resolve_token_values(
				self.rows, {"company": " $user_default ", "item": "I-1"}, "Administrator"
			)
		self.assertEqual(out, {"company": "Dash Co A", "item": "I-1"})

	def test_a_successful_lookup_with_no_default_is_an_empty_value(self):
		with company_defaults({"Administrator": None}):
			out = resolve_token_values(self.rows, {"company": "$user_default"}, "Administrator")
		self.assertEqual(out, {"company": ""})

	def test_a_failed_lookup_is_filter_required_even_for_an_optional_filter(self):
		with (
			patch("frappe.defaults.get_user_default", side_effect=RuntimeError("db down")),
			patch("jarvis.chat.dashboard_filters.frappe.log_error"),
			self.assertRaises(FilterRequiredError) as required,
		):
			resolve_token_values(self.rows, {"company": "$user_default"}, "Administrator")
		self.assertEqual((required.exception.fieldname, required.exception.label), ("company", "Company"))
