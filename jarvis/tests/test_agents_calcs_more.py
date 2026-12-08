"""Lane w70-calcs (H1): the calculations ``group_sum``, ``ageing_buckets``, ``credit_check`` and
``join_rows``, and the record lookups ``match_purchase_order``, ``match_sales_invoice``,
``match_purchase_invoice``, ``match_project`` and ``match_user``.

The pure parts are tested as functions. The reads run for real as the routine owner (``_as``), with
User Permissions that hide one record: a record the person cannot read must get the same sentence
as one that does not exist (the w57 existence-oracle rule). Records a lookup reads are written with
``db_insert`` (a header row, no ERPNext validation): the lookups read only ``name`` and a few plain
fields. Everything is rolled back."""

from __future__ import annotations

import json
from decimal import Decimal

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.agents import builder, calculations, step_registry, step_words
from jarvis.agents import steps as S
from jarvis.agents.steps import StepError, code
from jarvis.tests._user_agent_helpers import OWNER, _as
from jarvis.tests.test_agents_match_and_trust import MatchCase

NEW = ("group_sum", "ageing_buckets", "credit_check", "join_rows")
LOOKUPS = {
	"match_purchase_order": "Purchase Order",
	"match_sales_invoice": "Sales Invoice",
	"match_purchase_invoice": "Purchase Invoice",
	"match_project": "Project",
	"match_user": "User",
}


def _ctx(state: dict | None = None, max_items: int = 100) -> S.StepContext:
	return S.StepContext(
		run="",
		routine="",
		title="",
		agent="",
		run_user=OWNER,
		step_no=2,
		label="Step 2",
		state=state if state is not None else {},
		max_items=max_items,
		max_model_calls=0,
		model_calls=0,
	)


def _join(**over) -> dict:
	params = {
		"method": "join_rows",
		"input_from": "bills",
		"join_from": "receipts",
		"inputs": {"key": "po_line", "value": "qty", "other_key": "po_line", "other_value": "qty"},
		"keep": "diff",
	}
	return {**params, **over}


class TestTheRegistry(FrappeTestCase):
	def test_every_new_calculation_is_in_the_registry_and_the_builder_guide(self):
		lines = builder.calculation_lines()
		named = {line.split(" ", 1)[0] for line in lines}
		for name in (*NEW, *LOOKUPS):
			with self.subTest(name=name):
				self.assertIsNotNone(calculations.get(name))
				self.assertIn(name, named)
		self.assertTrue(all(len(line) < 400 for line in lines))

	def test_the_lookups_are_text_matches_that_name_their_record_type(self):
		for name, doctype in LOOKUPS.items():
			with self.subTest(name=name):
				calc = calculations.get(name)
				self.assertTrue(calc.from_text)
				self.assertEqual(calc.returns, f"records_of {doctype}")
				self.assertEqual(calc.tools, ("get_list",))
				self.assertEqual(calc.inputs, ("text",))

	def test_the_shape_of_each_new_calculation(self):
		self.assertFalse(calculations.get("group_sum").per_item)
		self.assertFalse(calculations.get("ageing_buckets").per_item)
		self.assertTrue(calculations.get("credit_check").per_item)
		self.assertEqual(calculations.get("credit_check").tools, ("get_list",))
		self.assertEqual(calculations.get("join_rows").other_inputs, ("other_key", "other_value"))

	def test_the_keys_each_calculation_adds(self):
		self.assertEqual(
			calculations.added_keys("group_sum", {"key": "customer"}, "due"), {"customer", "due", "due_count"}
		)
		self.assertEqual(
			calculations.added_keys("ageing_buckets", {"party": "customer"}, "total"),
			{"customer", "total", *calculations.BUCKETS},
		)
		self.assertEqual(calculations.added_keys("join_rows", {}, "diff"), {"diff", "diff_matches"})
		self.assertEqual(calculations.added_keys("credit_check", {}, "over"), {"over"})
		self.assertIsNone(calculations.added_keys("group_sum", {}, None))

	def test_the_step_card_names_the_second_list(self):
		row = {"step": "code.method", "params_json": frappe.as_json(_join())}
		words = step_words._words("code.method", _join(), [])
		self.assertIn("against the items of", words)
		self.assertEqual(step_words.calculation_card(row)["name"], "Join rows")


class TestGroupSum(FrappeTestCase):
	items = [
		{"c": "Asha", "v": 100},
		{"c": "Ravi", "v": 30},
		{"c": "Asha", "v": "50"},
		{"c": "Mani", "v": 40},
		{"c": "Mani", "v": 1},
		{"c": "Mani", "v": 1},
	]

	def test_it_sums_and_counts_per_group_largest_first(self):
		rows, problems = calculations.group_sum(self.items, "c", "v", "total")
		self.assertEqual(
			rows,
			[
				{"c": "Asha", "total": 150, "total_count": 2},
				{"c": "Mani", "total": 42, "total_count": 3},
				{"c": "Ravi", "total": 30, "total_count": 1},
			],
		)
		self.assertEqual(problems, [])

	def test_top_and_by_count(self):
		rows, _p = calculations.group_sum(self.items, "c", "v", "total", top=1, by_count=1)
		self.assertEqual(rows, [{"c": "Mani", "total": 42, "total_count": 3}])
		rows, _p = calculations.group_sum(self.items, "c", "v", "total", top=2)
		self.assertEqual([r["c"] for r in rows], ["Asha", "Mani"])

	def test_ties_sort_by_the_key(self):
		rows, _p = calculations.group_sum([{"c": "b", "v": 1}, {"c": "a", "v": 1}], "c", "v", "t")
		self.assertEqual([r["c"] for r in rows], ["a", "b"])

	def test_an_item_left_out_is_named(self):
		items = [{"c": "Asha", "v": 1}, {"c": "", "v": 2}, {"c": "Ravi", "v": "lots"}, "text"]
		rows, problems = calculations.group_sum(items, "c", "v", "t")
		self.assertEqual(rows, [{"c": "Asha", "t": 1, "t_count": 1}])
		self.assertEqual([i for i, _s in problems], [1, 2, 3])
		# Counting, an item with no number still counts.
		rows, problems = calculations.group_sum(items, "c", "v", "t", by_count=1)
		self.assertEqual({r["c"]: r["t_count"] for r in rows}, {"Asha": 1, "Ravi": 1})
		self.assertEqual([i for i, _s in problems], [1, 3])

	def test_top_must_be_whole(self):
		with self.assertRaises(calculations.Unanswerable):
			calculations.group_sum(self.items, "c", "v", "t", top=1.5)
		self.assertTrue(calculations.settings_problem("group_sum", {"top": 2.5}))
		self.assertIsNone(calculations.settings_problem("group_sum", {"top": 3}))

	def test_the_step_sends_left_out_items_to_the_exceptions(self):
		ctx = _ctx({"orders": [{"c": "Asha", "v": 5}, {"v": 2}]})
		params = {
			"method": "group_sum",
			"input_from": "orders",
			"inputs": {"key": "c", "value": "v"},
			"keep": "t",
			"settings": {"top": 5},
		}
		self.assertEqual(code.code_method(ctx, params), [{"c": "Asha", "t": 5, "t_count": 1}])
		(left_out,) = ctx.exceptions
		self.assertEqual((left_out["item"], left_out["errors"]), (1, ["The item has no c."]))


class TestAgeingBuckets(FrappeTestCase):
	items = [
		{"p": "A", "d": "2026-12-01", "a": 100},  # 7 days
		{"p": "A", "d": "2026-09-01", "a": 50},  # 98 days
		{"p": "B", "d": "2026-11-08", "a": 10},  # 30 days: still the first bucket
		{"p": "B", "d": "2026-11-07", "a": 20},  # 31 days
		{"p": "B", "d": "2027-01-01", "a": 5},  # not due yet: 0 days
	]

	def test_amounts_go_to_their_buckets_per_party(self):
		rows, problems = calculations.ageing_buckets(self.items, "p", "d", "a", "total", today="2026-12-08")
		self.assertEqual(
			rows,
			[
				{"p": "A", "bucket_1": 100, "bucket_2": 0, "bucket_3": 0, "bucket_4": 50, "total": 150},
				{"p": "B", "bucket_1": 15, "bucket_2": 20, "bucket_3": 0, "bucket_4": 0, "total": 35},
			],
		)
		self.assertEqual(problems, [])

	def test_the_edges_are_settings(self):
		rows, _p = calculations.ageing_buckets(
			self.items, "p", "d", "a", "t", edge_1=7, edge_2=31, edge_3=97, today="2026-12-08"
		)
		self.assertEqual(rows[0]["bucket_1"], 100)
		self.assertEqual(rows[0]["bucket_4"], 50)
		self.assertEqual(rows[1]["bucket_2"], 30)

	def test_edges_must_go_up(self):
		for edges in ({"edge_2": 20}, {"edge_1": 60, "edge_2": 60}, {"edge_3": 10.5}):
			with self.subTest(edges=edges):
				self.assertTrue(calculations.settings_problem("ageing_buckets", edges))
				with self.assertRaises(calculations.Unanswerable):
					calculations.ageing_buckets(self.items, "p", "d", "a", "t", **{**edges})
		self.assertIsNone(calculations.settings_problem("ageing_buckets", {}))

	def test_an_item_with_no_date_or_amount_is_named(self):
		items = [
			{"p": "A", "d": "soon", "a": 1},
			{"p": "A", "d": "2026-12-01", "a": "x"},
			{"d": "2026-12-01"},
		]
		rows, problems = calculations.ageing_buckets(items, "p", "d", "a", "t", today="2026-12-08")
		self.assertEqual(rows, [])
		self.assertEqual(
			problems,
			[(0, "d is not a date."), (1, "a is not a number."), (2, "The item has no p.")],
		)


class TestCreditMath(FrappeTestCase):
	def test_how_much_over(self):
		self.assertEqual(calculations.credit_over(800, 300, 1000), 100)
		self.assertEqual(calculations.credit_over(800, 200, 1000), 0)
		self.assertEqual(calculations.credit_over(0, "1,500.50", 1000), 500.5)
		# No limit is never over (as ERPNext).
		self.assertEqual(calculations.credit_over(10**6, 10**6, 0), 0)
		with self.assertRaises(calculations.Unanswerable):
			calculations.credit_over(0, "lots", 1000)
		# w72: a minus amount never reads as "within limit".
		with self.assertRaises(calculations.Unanswerable):
			calculations.credit_over(800, -100000, 1000)

	def test_an_ambiguous_user_lists_no_emails(self):
		got = code._ambiguous("User", "that name", ["a@example.com", "b@example.com"])
		self.assertEqual(got.code, "ambiguous")
		self.assertNotIn("@", got.sentence)

	def test_the_limit_follows_erpnext_order(self):
		self.assertEqual(calculations.credit_limit(700, 500, 0, 1000), Decimal(700))
		self.assertEqual(calculations.credit_limit(None, 500, 0, 1000), Decimal(500))
		self.assertEqual(calculations.credit_limit(0, 500, 1, 1000), Decimal(1000))
		self.assertEqual(calculations.credit_limit(None, None, 0, None), Decimal(0))


class TestJoinRows(FrappeTestCase):
	bills = [
		{"po_line": "L1", "qty": 10},  # received 6 + 4: matches
		{"po_line": "L2", "qty": 5},  # received 3: differs by 2
		{"po_line": "L3", "qty": 4},  # never received
		{"qty": 1},  # no key
	]
	receipts = [{"po_line": "L1", "qty": 6}, {"po_line": "L1", "qty": 4}, {"po_line": "L2", "qty": 3}]

	def test_the_items_that_do_not_match(self):
		found, problems = calculations.join_compare(
			self.bills, self.receipts, "po_line", "qty", "po_line", "qty"
		)
		self.assertEqual(found, [(1, Decimal(2), 1), (2, Decimal(4), 0)])
		self.assertEqual(problems, [(3, "The item has no po_line.")])

	def test_a_tolerance_lets_a_small_difference_pass(self):
		found, _p = calculations.join_compare(
			self.bills, self.receipts, "po_line", "qty", "po_line", "qty", tolerance=2
		)
		self.assertEqual([i for i, _d, _m in found], [2])

	def test_no_match_is_kept_even_inside_the_tolerance(self):
		found, _p = calculations.join_compare([{"k": "X", "v": 0}], [], "k", "v", "k", "v", tolerance=5)
		self.assertEqual(found, [(0, Decimal(0), 0)])

	def test_a_row_with_no_number_on_the_other_side_is_never_a_match(self):
		found, problems = calculations.join_compare(
			[{"k": "X", "v": 3}], [{"k": "X", "v": 3}, {"k": "X", "v": "?"}], "k", "v", "k", "v"
		)
		self.assertEqual(found, [])
		self.assertEqual(problems, [(0, "A matching row has no number in v.")])

	def test_the_step_keeps_the_items_with_the_difference(self):
		ctx = _ctx({"bills": self.bills, "receipts": self.receipts})
		out = code.code_method(ctx, _join())
		self.assertEqual(
			out,
			[
				{"po_line": "L2", "qty": 5, "diff": 2, "diff_matches": 1},
				{"po_line": "L3", "qty": 4, "diff": 4, "diff_matches": 0},
			],
		)
		self.assertEqual([e["item"] for e in ctx.exceptions], [3])

	def test_a_full_second_list_may_be_cut_so_the_step_stops(self):
		ctx = _ctx({"bills": self.bills, "receipts": self.receipts}, max_items=3)
		with self.assertRaises(StepError) as caught:
			code.code_method(ctx, _join())
		self.assertEqual(caught.exception.code, "too_much_data")


class TestSaveRules(MatchCase):
	"""What a routine may save: ``join_from`` from read data only, settings that work, and the keys a
	new calculation makes are known to the steps after it."""

	def reads(self):
		return (
			("erp.list", {"doctype": "Purchase Order", "fields": ["name", "total_qty"]}, "bills"),
			("erp.list", {"doctype": "Purchase Receipt", "fields": ["name", "total_qty"]}, "receipts"),
		)

	def join_step(self, **over):
		inputs = {"key": "name", "value": "total_qty", "other_key": "name", "other_value": "total_qty"}
		params = {k: v for k, v in _join(inputs=inputs, **over).items() if v is not None}
		return ("code.method", params, "short")

	def test_a_join_of_two_reads_is_saved_and_its_keys_are_known(self):
		keep_if = ("check.rule", {"input_from": "short", "rule": "keep_if:diff_matches<1"}, "missing")
		self.assertTrue(self.routine(*self.reads(), self.join_step(), keep_if))

	def test_join_from_must_be_read_data(self):
		for steps in (
			(*self.reads(), self.join_step(join_from="context")),
			(*self.reads(), self.join_step(join_from="nothing")),
			(*self.reads(), self.join_step(join_from="receipts.name")),
			(self.think(), self.reads()[0], self.join_step(join_from="order")),
			(*self.reads(), self.join_step(join_from=None)),
		):
			with self.subTest(join_from=steps[-1][1].get("join_from")):
				with self.assertRaisesRegex(frappe.ValidationError, "needs join_from"):
					self.routine(*steps)

	def test_join_from_must_trace_back_to_a_list(self):
		def row(step, params, out):
			return {"step": step, "params_json": json.dumps(params), "out": out}

		think = row("think.json", {"input_from": "context.data"}, "order")
		picked = row(
			"erp.get", {"doctype": "Purchase Receipt", "name_from": "order.ref", "fields": ["name"]}, "one"
		)
		listed = row("erp.list", {"doctype": "Purchase Receipt", "fields": ["name"]}, "all")
		kept = row("check.rule", {"input_from": "all", "rule": "keep_if:total_qty>0"}, "some")
		from_think = row("check.rule", {"input_from": "order", "rule": "keep_if:total_qty>0"}, "bad")
		rows = [think, picked, listed, kept, from_think]
		self.assertFalse(step_registry.listed(rows, "one"))
		self.assertFalse(step_registry.listed(rows, "order"))
		self.assertFalse(step_registry.listed(rows, "bad"))
		self.assertFalse(step_registry.listed(rows, "context"))
		self.assertFalse(step_registry.listed(rows, "all.name"))
		self.assertTrue(step_registry.listed(rows, "all"))
		self.assertTrue(step_registry.listed(rows, "some"))

	def test_the_answer_key_must_not_clash_with_a_key_the_calculation_makes(self):
		fields = ["customer", "delivery_date", "grand_total"]
		read = ("erp.list", {"doctype": "Sales Order", "fields": fields}, "orders")
		for method, inputs, keep in (
			(
				"ageing_buckets",
				{"party": "customer", "date": "delivery_date", "amount": "grand_total"},
				"bucket_1",
			),
			("group_sum", {"key": "customer", "value": "grand_total"}, "customer"),
		):
			with self.subTest(method=method):
				step = (
					"code.method",
					{"method": method, "input_from": "orders", "inputs": inputs, "keep": keep},
					"x",
				)
				with self.assertRaisesRegex(frappe.ValidationError, "new key"):
					self.routine(read, step)

	def test_only_join_rows_takes_join_from(self):
		step = (
			"code.method",
			{
				"method": "days_overdue",
				"input_from": "bills",
				"join_from": "receipts",
				"inputs": {"due_date": "name"},
				"keep": "late",
			},
			"late",
		)
		with self.assertRaisesRegex(frappe.ValidationError, "takes no join_from"):
			self.routine(*self.reads(), step)

	def test_the_other_keys_are_checked_against_the_second_list(self):
		inputs = {"key": "name", "value": "total_qty", "other_key": "po_line", "other_value": "total_qty"}
		with self.assertRaisesRegex(frappe.ValidationError, "po_line"):
			self.routine(*self.reads(), ("code.method", _join(inputs=inputs), "short"))

	def test_bad_bucket_edges_are_refused_at_save(self):
		fields = ["customer", "delivery_date", "grand_total"]
		read = ("erp.list", {"doctype": "Sales Order", "fields": fields}, "inv")
		params = {
			"method": "ageing_buckets",
			"input_from": "inv",
			"inputs": {"party": "customer", "date": "delivery_date", "amount": "grand_total"},
			"keep": "total",
		}
		with self.assertRaisesRegex(frappe.ValidationError, "bucket edges"):
			self.routine(read, ("code.method", {**params, "settings": {"edge_2": 20}}, "aged"))
		keep_if = ("check.rule", {"input_from": "aged", "rule": "keep_if:bucket_4>0"}, "old")
		self.assertTrue(self.routine(read, ("code.method", params, "aged"), keep_if))

	def test_a_lookup_from_a_think_step_needs_the_found_in_text_check(self):
		params = {"method": "match_purchase_order", "input_from": "order", "keep": "po"}
		step = ("code.method", {**params, "inputs": {"text": "customer_text"}}, "with_po")
		with self.assertRaisesRegex(frappe.ValidationError, "not codes a think step"):
			self.routine(self.think(validators=()), step)
		self.assertTrue(self.routine(self.think(), step))


class LookupCase(MatchCase):
	"""The owner may read every lookup type, but User Permissions hide records."""

	ROLES = ("Purchase User", "Accounts User", "Projects User", "System Manager")

	def setUp(self):
		super().setUp()
		self.user.add_roles(*self.ROLES)
		self.addCleanup(lambda: frappe.get_doc("User", OWNER).remove_roles(*self.ROLES))
		self.company = frappe.db.get_value("Company", {}, "name")

	def header(self, doctype: str, name: str, **values) -> str:
		"""A bare header row (no ERPNext validation): the lookups read only plain fields."""
		frappe.get_doc({"doctype": doctype, "name": name, "docstatus": 0, **values}).db_insert()
		return name

	def make(self, method: str, tag: str) -> str:
		doctype = LOOKUPS[method]
		name = f"{tag}-{self.marker}"
		if doctype == "User":
			email = f"{tag.lower()}-{self.marker}@example.com"
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": f"{tag} {self.marker}",
					"send_welcome_email": 0,
					"enabled": 1,
					"user_type": "System User",
				}
			).insert(ignore_permissions=True)
			# A user with no role saves as a Website User; the lookup finds only System Users.
			frappe.db.set_value("User", email, "user_type", "System User")
			return email
		if doctype == "Project":
			return self.header(doctype, name, project_name=f"Project {name}", status="Open")
		party = {"Sales Invoice": "customer"}.get(doctype, "supplier")
		values = {party: "x", "company": self.company}
		if doctype == "Purchase Invoice":
			values["bill_no"] = f"BILL-{name}"
		return self.header(doctype, name, **values)

	def lookup(self, method: str, text: str, raw=None):
		state = {S.CONTEXT: {"data": raw}} if raw is not None else {}
		with _as(OWNER):
			return code._match_records(_ctx(state), method, [{"t": text}], "t")[0]


class TestLookupsFindOneRecord(LookupCase):
	def test_each_lookup_finds_its_record_by_number_or_name(self):
		for method, doctype in LOOKUPS.items():
			with self.subTest(method=method):
				name = self.make(method, "Found")
				got = self.lookup(method, name)
				self.assertEqual((got.code, got.value, got.read), ("", name, {doctype: [name]}))

	def test_a_purchase_invoice_by_the_suppliers_bill_number(self):
		name = self.make("match_purchase_invoice", "Bill")
		got = self.lookup("match_purchase_invoice", f"bill-{name}".upper())
		self.assertEqual(got.value, name)

	def test_a_project_and_a_user_by_their_names(self):
		project = self.make("match_project", "Named")
		self.assertEqual(self.lookup("match_project", f"project {project}").value, project)
		user = self.make("match_user", "Priya")
		self.assertEqual(self.lookup("match_user", f"Priya {self.marker}").value, user)

	def test_a_cancelled_or_disabled_record_is_not_found(self):
		po = self.make("match_purchase_order", "Gone")
		frappe.db.set_value("Purchase Order", po, "docstatus", 2)
		self.assertEqual(self.lookup("match_purchase_order", po).code, "no_match")
		user = self.make("match_user", "Off")
		frappe.db.set_value("User", user, "enabled", 0)
		self.assertEqual(self.lookup("match_user", user).code, "no_match")

	def test_two_users_with_one_name_are_not_picked_between(self):
		first = self.make("match_user", "Twin")
		frappe.db.set_value("User", first, "full_name", f"Same {self.marker}")
		second = self.make("match_user", "Other")
		frappe.db.set_value("User", second, "full_name", f"Same {self.marker}")
		got = self.lookup("match_user", f"Same {self.marker}")
		self.assertEqual(got.code, "ambiguous")

	def test_an_amended_copy_named_in_the_text_makes_it_ambiguous(self):
		po = self.make("match_purchase_order", "Amend")
		self.header("Purchase Order", f"{po}-1", supplier="x", company=self.company)
		self.assertEqual(
			self.lookup("match_purchase_order", po, raw={"mail": f"please see {po}-1"}).code, "ambiguous"
		)
		self.assertEqual(self.lookup("match_purchase_order", po, raw={"mail": f"please see {po}"}).value, po)

	def test_the_lookup_never_writes_and_reads_only_with_get_list(self):
		self.assertNotIn("get_all", code._match_records.__code__.co_names)
		for method in LOOKUPS:
			self.assertEqual(calculations.get(method).tools, ("get_list",))


class TestALookupNeverSaysAHiddenRecordExists(LookupCase):
	"""The w57 rule: the person reads only what they may, so a hidden record gets the sentence of a
	missing one, word for word, and a hidden longer record never makes a match ambiguous."""

	def test_a_hidden_record_reads_like_a_missing_one(self):
		for method, doctype in LOOKUPS.items():
			with self.subTest(method=method):
				visible = self.make(method, "Seen")
				hidden = self.make(method, "Hidden")
				self.allow(doctype, visible)
				self.assertEqual(self.lookup(method, visible).value, visible)
				got_hidden = self.lookup(method, hidden)
				got_missing = self.lookup(method, f"missing-{self.marker}")
				self.assertEqual(got_hidden.code, "no_match")
				self.assertEqual(got_hidden.sentence, got_missing.sentence)
				self.assertNotIn(hidden, got_hidden.sentence)
				self._drop_permissions()

	def test_a_hidden_amended_copy_changes_nothing(self):
		po = self.make("match_purchase_order", "Keep")
		self.header("Purchase Order", f"{po}-1", supplier="x", company=self.company)
		self.allow("Purchase Order", po)
		self.assertEqual(
			self.lookup("match_purchase_order", po, raw={"mail": f"please see {po}-1"}).value, po
		)

	def test_without_read_on_users_the_step_fails_and_names_nobody(self):
		frappe.get_doc("User", OWNER).remove_roles(*self.ROLES)
		if frappe.has_permission("User", "read", user=OWNER):
			# On this Frappe any desk user may read User (as in a Link picker): the lookup then
			# reveals nothing beyond the person's own rights, so there is no refusal to test.
			self.skipTest("the run person can still read User through another role")
		user = self.make("match_user", "Secret")
		with self.assertRaises(StepError) as caught:
			self.lookup("match_user", user)
		self.assertNotIn(user, caught.exception.message)


class TestCreditCheck(MatchCase):
	"""``credit_check`` reads as the run person: Customer, the credit limit rows, Company and the
	open Sales Invoices."""

	ROLES = ("Accounts User",)

	def setUp(self):
		super().setUp()
		self.user.add_roles(*self.ROLES)
		self.addCleanup(lambda: frappe.get_doc("User", OWNER).remove_roles(*self.ROLES))
		self.company = frappe.db.get_value("Company", {}, "name")
		if not self.company:
			self.skipTest("the test site has no Company")
		frappe.db.set_value("Company", self.company, "credit_limit", 0)
		# The Customer Group is a shared one (``_leaf``): start it with no limit for this company.
		self.drop_limits(self.customer_group)

	def drop_limits(self, parent: str) -> None:
		frappe.db.delete("Customer Credit Limit", {"parent": parent, "company": self.company})

	def limit(self, doctype: str, name: str, amount, bypass: int = 0) -> None:
		doc = frappe.get_doc(doctype, name)
		doc.append(
			"credit_limits",
			{"company": self.company, "credit_limit": amount, "bypass_credit_limit_check": bypass},
		)
		doc.save(ignore_permissions=True)
		self.addCleanup(self.drop_limits, name)

	def owes(self, customer: str, amount, **extra) -> None:
		frappe.get_doc(
			{
				**extra,
				"doctype": "Sales Invoice",
				"name": f"SINV-{frappe.generate_hash(length=8)}",
				"customer": customer,
				"company": self.company,
				"docstatus": 1,
				"outstanding_amount": amount,
			}
		).db_insert()

	def check(self, *items):
		ctx = _ctx({"orders": list(items)})
		params = {
			"method": "credit_check",
			"input_from": "orders",
			"inputs": {"customer": "customer", "company": "company", "amount": "grand_total"},
			"keep": "over",
		}
		with _as(OWNER):
			out = code.code_method(ctx, params)
		return out, ctx.exceptions

	def order(self, customer: str, amount) -> dict:
		return {"customer": customer, "company": self.company, "grand_total": amount}

	def test_over_and_within_the_customers_own_limit(self):
		self.limit("Customer", self.customer, 1000)
		self.owes(self.customer, 800)
		out, exceptions = self.check(self.order(self.customer, 300), self.order(self.customer, 100))
		self.assertEqual([o["over"] for o in out], [100, 0])
		self.assertEqual(exceptions, [])

	def test_the_customer_groups_limit_when_the_customer_has_none(self):
		self.limit("Customer Group", self.customer_group, 500)
		self.owes(self.customer, 450)
		out, _e = self.check(self.order(self.customer, 100))
		self.assertEqual(out[0]["over"], 50)

	def test_the_companys_limit_last_and_no_limit_is_never_over(self):
		out, _e = self.check(self.order(self.customer, 10**6))
		self.assertEqual(out[0]["over"], 0)
		frappe.db.set_value("Company", self.company, "credit_limit", 200)
		out, _e = self.check(self.order(self.customer, 250))
		self.assertEqual(out[0]["over"], 50)

	def test_a_hidden_customer_reads_like_a_missing_one(self):
		hidden = self.make_customer(f"Hidden {self.marker}")
		self.allow("Customer", self.customer)
		out, exceptions = self.check(self.order(hidden, 1), self.order(f"Missing {self.marker}", 1))
		self.assertEqual(out, [])
		self.assertEqual([e["errors"] for e in exceptions], [["No Customer has that name."]] * 2)
		self.assertEqual({e["code"] for e in exceptions}, {"no_match"})

	def test_without_read_on_invoices_the_step_fails(self):
		frappe.get_doc("User", OWNER).remove_roles(*self.ROLES)
		with self.assertRaises(StepError):
			self.check(self.order(self.customer, 1))

	def test_a_minus_amount_is_set_aside(self):
		self.limit("Customer", self.customer, 1000)
		out, exceptions = self.check(self.order(self.customer, -5000))
		self.assertEqual(out, [])
		self.assertEqual(len(exceptions), 1)

	def test_a_person_who_sees_every_invoice_gets_an_answer(self):
		self.limit("Customer", self.customer, 1000)
		self.owes(self.customer, 800)
		out, exceptions = self.check(self.order(self.customer, 300))
		self.assertEqual([o["over"] for o in out], [100])
		self.assertEqual(exceptions, [])

	def test_an_invoice_the_person_cannot_see_is_never_within_limit(self):
		self.limit("Customer", self.customer, 1000)
		centre = frappe.db.get_value("Cost Center", {}, "name")
		if not centre:
			self.skipTest("the test site has no Cost Center")
		self.owes(self.customer, 100, cost_center=centre)
		self.owes(self.customer, 5000, cost_center=f"Hidden {self.marker}")
		# One User Permission on every doctype with a Cost Center link: the second invoice is hidden.
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": OWNER,
				"allow": "Cost Center",
				"for_value": centre,
				"apply_to_all_doctypes": 1,
			}
		).insert(ignore_permissions=True)
		self.addCleanup(self._drop_permissions)
		frappe.clear_cache(user=OWNER)
		out, exceptions = self.check(self.order(self.customer, 1))
		self.assertEqual(out, [])
		self.assertEqual(exceptions[0]["errors"], ["I cannot see all invoices of this customer."])

	def test_a_hidden_customer_group_gives_no_limit(self):
		self.limit("Customer Group", self.customer_group, 1)
		self.owes(self.customer, 450)
		self.allow("Customer", self.customer)
		self.allow("Customer Group", f"Other {self.marker}")
		out, _e = self.check(self.order(self.customer, 100))
		self.assertEqual(out[0]["over"], 0)

	def test_a_company_the_person_cannot_read_is_the_same_sentence_with_or_without_a_limit(self):
		self.limit("Customer", self.customer, 1000)
		self.allow("Company", f"Other {self.marker}")
		out, exceptions = self.check(self.order(self.customer, 1))
		self.assertEqual(out, [])
		self.assertEqual(exceptions[0]["errors"], ["No Company has that name."])
