"""Stack lint L1 to L9, versions and the stack shape (STK-2).

Pure: no site, no database. The rules read a Context, so each test passes the platform facts
it needs. Runs under the bench runner and under plain ``python -m unittest``.
"""

from __future__ import annotations

import copy
import json
import unittest

from jarvis.agents import contract
from jarvis.agents.stacks import lint, model, semver

SKILL = model.render_skill(
	"payment-terms",
	"How to explain payment terms. Use when a person asks when an invoice is due.",
	"Read the invoice with `get_customer_outstanding`, then explain the terms.\n"
	"Mention only amounts above {{settings.remind_above}}.",
)
BOOK = {
	"key": "month_end",
	"title": "Month-end receivables",
	"steps": [
		{
			"step": "erp.list",
			"out": "inv",
			"params": {"doctype": "Sales Invoice", "limit": "{{settings.remind_above}}"},
		},
		{"step": "notify.owner", "params": {"input_from": "inv", "template": "{count} overdue."}},
	],
}
STEP_TOOLS = {
	"erp.list": ("get_list",),
	"erp.update": ("update_doc",),
	"notify.owner": (),
	"check.exists": ("get_list",),
	"think.json": (),
	"code.method": (),
}


def _stack(kind: str = "site") -> dict:
	card = {
		"id": f"{kind}.finance",
		"name": "Finance",
		"description": "Receivables work in ERPNext. Use for overdue invoices.",
		"version": "1.0.0",
		"needs": {"apps": ["erpnext"], "jarvis": ">=1.0", "modules": ["Accounts"]},
		"tools": ["get_customer_outstanding"],
		"skills": ["payment-terms"],
		"principles": "principles.md",
		"playbooks": ["playbooks/month_end.json"],
		"settings": [{"key": "remind_above", "type": "number", "label": "Remind above", "default": 10000}],
	}
	files = {
		"skills/payment-terms/SKILL.md": SKILL,
		"principles.md": "Never post to a closed period.",
		"playbooks/month_end.json": json.dumps(BOOK),
	}
	stack = {"card": card, "files": files}
	if kind == "aerele":
		card.update({"author": "Aerele", "base": ">=1.0 <2"})
		files[model.GOLDEN] = "\n".join(json.dumps({"q": n}) for n in range(3))
		card["cost"] = model.cost_of(stack)
	return stack


def _ctx(**kw) -> lint.Context:
	values = {
		"kind": "site",
		"platform_tools": frozenset({"get_customer_outstanding", "get_list", "update_doc", "compute"}),
		"base_tools": frozenset({"get_list"}),
		"step_tools": STEP_TOOLS.get,
		"module_of": {"Sales Invoice": "Accounts", "Issue": "Support"}.get,
	}
	values.update(kw)
	return lint.Context(**values)


def _rules(result, rule: str, level: str | None = None) -> list[str]:
	return [f.message for f in result.findings if f.rule == rule and (level is None or f.level == level)]


class TestCleanStack(unittest.TestCase):
	def test_a_clean_site_stack_has_no_finding(self):
		result = lint.lint(_stack(), _ctx())
		self.assertEqual(result.as_list(), [])
		self.assertTrue(result.passed(strict=True))

	def test_a_clean_aerele_stack_passes_strict(self):
		result = lint.lint(_stack("aerele"), _ctx(kind="aerele"))
		self.assertEqual(result.as_list(), [])

	def test_strict_fails_on_a_warning_soft_does_not(self):
		stack = _stack()
		stack["files"]["skills/stray/SKILL.md"] = "x"
		result = lint.lint(stack, _ctx())
		self.assertEqual([f.level for f in result.findings], ["warning"])
		self.assertTrue(result.passed())
		self.assertFalse(result.passed(strict=True))


class TestL1Card(unittest.TestCase):
	def test_missing_card(self):
		result = lint.lint({"card": None, "files": {}}, _ctx())
		self.assertEqual([(f.rule, f.level) for f in result.findings], [("L1", "error")])

	def test_required_fields_and_reserved_prefixes(self):
		stack = _stack()
		del stack["card"]["version"]
		stack["card"]["id"] = "site.jarvis-core"
		stack["card"]["extra"] = 1
		result = lint.lint(stack, _ctx())
		errors = " ".join(_rules(result, "L1", "error"))
		self.assertIn("needs version", errors)
		self.assertIn("jarvis-", errors)
		self.assertTrue(_rules(result, "L1", "warning"))

	def test_a_site_cannot_use_the_aerele_prefix(self):
		stack = _stack("aerele")
		self.assertTrue(any("site." in m for m in _rules(lint.lint(stack, _ctx()), "L1", "error")))

	def test_aerele_needs_author_base_needs(self):
		stack = _stack("aerele")
		del stack["card"]["base"]
		self.assertIn("The card needs base.", _rules(lint.lint(stack, _ctx(kind="aerele")), "L1"))

	def test_bad_values(self):
		stack = _stack()
		card = stack["card"]
		card.update(
			{
				"description": "x" * (model.MAX_DESCRIPTION + 1),
				"version": "1.0",
				"needs": {"jarvis": "soon"},
				"tools": ["not_a_tool"],
				"settings": [{"key": "A", "type": "date", "label": ""}] * 4,
				"forked_from": "finance",
			}
		)
		messages = " ".join(_rules(lint.lint(stack, _ctx()), "L1", "error"))
		for part in (
			"200",
			"1.2.0",
			"needs.jarvis",
			"not_a_tool",
			"at most 3",
			"lowercase",
			"number, text",
			"label",
			"default",
			"forked_from",
		):
			self.assertIn(part, messages)

	def test_paths_stay_inside_and_exist(self):
		stack = _stack()
		stack["card"]["playbooks"] = ["../x.json", "meta/notes.json", "playbooks/missing.json"]
		stack["card"]["skills"].append("ghost")
		messages = _rules(lint.lint(stack, _ctx()), "L1", "error")
		self.assertEqual(sum("inside the stack folder" in m for m in messages), 2)
		self.assertTrue(any("missing" in m for m in messages))
		self.assertTrue(any("ghost" in m for m in messages))


class TestL2Skills(unittest.TestCase):
	def test_name_must_match_folder_and_description_is_needed(self):
		stack = _stack()
		stack["files"]["skills/payment-terms/SKILL.md"] = model.render_skill("other", "", "body")
		messages = " ".join(_rules(lint.lint(stack, _ctx()), "L2", "error"))
		self.assertIn("same as its folder", messages)
		self.assertIn("one-line description", messages)

	def test_no_front_matter_and_long_body(self):
		stack = _stack()
		stack["files"]["skills/payment-terms/SKILL.md"] = "just text"
		self.assertTrue(_rules(lint.lint(stack, _ctx()), "L2", "error"))
		stack["files"]["skills/payment-terms/SKILL.md"] = model.render_skill(
			"payment-terms", "Use when asked.", "line\n" * (model.MAX_SKILL_LINES + 1)
		)
		self.assertTrue(any("500 lines" in m for m in _rules(lint.lint(stack, _ctx()), "L2")))

	def test_when_clue_is_a_warning(self):
		stack = _stack()
		stack["files"]["skills/payment-terms/SKILL.md"] = model.render_skill(
			"payment-terms", "Payment terms explained.", "Body."
		)
		self.assertTrue(_rules(lint.lint(stack, _ctx()), "L2", "warning"))

	def test_slug_too_long(self):
		stack = _stack()
		long_name = "a" * 60
		stack["card"]["skills"] = [long_name]
		stack["files"] = {
			model.skill_path(long_name): model.render_skill(long_name, "Use when asked.", "Body.")
		}
		self.assertTrue(any("too long" in m for m in _rules(lint.lint(stack, _ctx()), "L2", "error")))

	def test_slug_shape(self):
		self.assertEqual(model.skill_slug("site.finance", "payment-terms"), "stk-finance-payment-terms")
		self.assertEqual(
			model.skill_slug("aerele.finance", "payment-terms"), "stk-aerelefinance-payment-terms"
		)
		self.assertTrue(model.slug_ok("stk-finance-payment-terms"))
		self.assertFalse(model.slug_ok("stk-" + "a" * 61))


class TestL3Clash(unittest.TestCase):
	def test_a_slug_the_agent_has_is_an_error(self):
		ctx = _ctx(taken_slugs=frozenset({"stk-finance-payment-terms"}))
		self.assertTrue(_rules(lint.lint(_stack(), ctx), "L3", "error"))

	def test_whole_slugs_are_compared(self):
		# The wire key drops the stack name's hyphens, so the stack of a slug is never unclear.
		self.assertEqual(model.skill_slug("site.a-b", "c"), "stk-ab-c")
		self.assertNotEqual(model.skill_slug("site.a", "b-c"), model.skill_slug("site.a-b", "c"))

	def test_the_stack_key_is_one_wire_segment(self):
		self.assertEqual(model.stack_key("site.collections-tone"), "collectionstone")
		self.assertEqual(model.stack_key("aerele.finance"), "aerelefinance")
		self.assertTrue(contract.STACK_KEY_RE.fullmatch(model.stack_key("site.a-1-b")))
		slug = model.skill_slug("site.collections-tone", "polite-reminder")
		self.assertEqual(contract.STACK_SKILL_RE.fullmatch(slug).group(1), "collectionstone")


class TestL4DeclaredAgainstUsed(unittest.TestCase):
	def test_named_tool_not_declared(self):
		stack = _stack()
		stack["card"]["tools"] = []
		self.assertTrue(
			any("get_customer_outstanding" in m for m in _rules(lint.lint(stack, _ctx()), "L4", "error"))
		)

	def test_plain_word_is_not_a_tool(self):
		stack = _stack()
		stack["files"]["principles.md"] = "Always compute the total first."
		self.assertEqual(_rules(lint.lint(stack, _ctx()), "L4"), [])

	def test_unused_tool_and_setting_warn(self):
		stack = _stack()
		stack["card"]["tools"].append("update_doc")
		stack["card"]["settings"].append({"key": "spare", "type": "text", "label": "Spare", "default": ""})
		warnings = " ".join(_rules(lint.lint(stack, _ctx()), "L4", "warning"))
		self.assertIn("update_doc", warnings)
		self.assertIn("spare", warnings)

	def test_undeclared_setting_is_an_error(self):
		stack = _stack()
		stack["files"]["principles.md"] = "Wait {{settings.days}} days."
		self.assertTrue(any("days" in m for m in _rules(lint.lint(stack, _ctx()), "L4", "error")))

	def test_record_type_module_must_be_needed(self):
		stack = _stack()
		stack["card"]["needs"]["modules"] = []
		self.assertTrue(any("Accounts" in m for m in _rules(lint.lint(stack, _ctx()), "L4", "error")))


class TestL5Playbooks(unittest.TestCase):
	def test_step_tool_must_be_on_the_card(self):
		stack = _stack()
		book = copy.deepcopy(BOOK)
		book["steps"].append({"step": "erp.update", "params": {"doctype": "Sales Invoice"}})
		stack["files"]["playbooks/month_end.json"] = json.dumps(book)
		self.assertTrue(any("update_doc" in m for m in _rules(lint.lint(stack, _ctx()), "L5", "error")))

	def test_check_shape_sees_filled_settings_and_its_error_is_kept(self):
		seen = []

		def shape(rows):
			seen.append(rows[0]["params"]["limit"])
			raise ValueError("Step 2 uses an unknown step type: x.")

		result = lint.lint(_stack(), _ctx(check_shape=shape))
		self.assertEqual(seen, [10000])
		self.assertIn("Step 2 uses an unknown step type: x.", _rules(result, "L5", "error"))

	def test_run_time_value_never_names_a_target(self):
		stack = _stack()
		book = copy.deepcopy(BOOK)
		book["steps"][0]["params"]["doctype"] = "{{settings.remind_above}}"
		stack["files"]["playbooks/month_end.json"] = json.dumps(book)
		self.assertTrue(any("doctype" in m for m in _rules(lint.lint(stack, _ctx()), "L5", "error")))

	def test_reading_a_checked_input_warns(self):
		stack = _stack()
		book = copy.deepcopy(BOOK)
		book["steps"].insert(
			1,
			{
				"step": "check.exists",
				"out": "clear",
				"params": {
					"input_from": "inv",
					"doctype": "Sales Invoice",
					"match_from": {"customer": "customer"},
				},
			},
		)
		stack["files"]["playbooks/month_end.json"] = json.dumps(book)
		self.assertTrue(any("clear" in m for m in _rules(lint.lint(stack, _ctx()), "L5", "warning")))

	def test_a_playbook_needs_key_title_steps(self):
		stack = _stack()
		stack["files"]["playbooks/month_end.json"] = json.dumps({"key": "Bad Key"})
		messages = " ".join(_rules(lint.lint(stack, _ctx()), "L5", "error"))
		self.assertIn("key", messages)
		self.assertIn("title", messages)
		self.assertIn("steps", messages)


class TestL6Portable(unittest.TestCase):
	def _with(self, text: str) -> lint.Result:
		stack = _stack()
		stack["files"]["principles.md"] = text
		return lint.lint(stack, _ctx(private_names=frozenset({"Asha Traders"})))

	def test_secret_is_an_error(self):
		token = "gh" + "p_" + "a" * 30
		self.assertTrue(_rules(self._with(f"Use {token}."), "L6", "error"))
		self.assertTrue(_rules(self._with("api_key = abcdefgh12345678"), "L6", "error"))
		self.assertFalse(_rules(self._with("Keep the secret configuration safe."), "L6", "error"))

	def test_private_data_warns(self):
		for text in (
			"Mail ravi@example.com.",
			"Call +91 98765 43210.",
			"Post in #sales-team.",
			"See SINV-2026-00012.",
			"Never email Asha Traders.",
		):
			with self.subTest(text=text):
				self.assertTrue(_rules(self._with(text), "L6", "warning"))

	def test_dates_and_standards_do_not_warn(self):
		self.assertEqual(_rules(self._with("Due 2026-12-06 per ISO-8601 and SHA-256."), "L6"), [])


class TestL7Sizes(unittest.TestCase):
	def test_rules_and_skill_caps(self):
		stack = _stack()
		stack["files"]["principles.md"] = "x" * (model.MAX_PRINCIPLES + 1)
		stack["card"]["skills"] = [f"s{n}" for n in range(model.MAX_SKILLS + 1)]
		messages = " ".join(_rules(lint.lint(stack, _ctx()), "L7", "error"))
		self.assertIn("400", messages)
		self.assertIn("8 skills", messages)

	def test_aerele_cost_must_be_current(self):
		stack = _stack("aerele")
		stack["card"]["cost"] = {"skill_list_tokens": 1, "principles_chars": 1}
		self.assertTrue(_rules(lint.lint(stack, _ctx(kind="aerele")), "L7", "error"))


class TestL8Golden(unittest.TestCase):
	def test_aerele_needs_three_cases_site_does_not(self):
		stack = _stack("aerele")
		stack["files"][model.GOLDEN] = '{"q": 1}\n'
		self.assertTrue(_rules(lint.lint(stack, _ctx(kind="aerele")), "L8", "error"))
		self.assertEqual(_rules(lint.lint(_stack(), _ctx()), "L8"), [])


class TestL9Calculations(unittest.TestCase):
	def _with_calc(self, name: str, jarvis: str | None = ">=1.0") -> lint.Result:
		stack = _stack()
		book = copy.deepcopy(BOOK)
		book["steps"].insert(1, {"step": "code.method", "out": "days", "params": {"method": name}})
		stack["files"]["playbooks/month_end.json"] = json.dumps(book)
		if jarvis is None:
			del stack["card"]["needs"]["jarvis"]
		else:
			stack["card"]["needs"]["jarvis"] = jarvis
		return lint.lint(stack, _ctx(calculations={"days_overdue": "1.0.0", "newer_calc": "1.2.0"}))

	def test_known_calculation_passes(self):
		self.assertEqual(_rules(self._with_calc("days_overdue"), "L9"), [])

	def test_unknown_calculation(self):
		self.assertTrue(_rules(self._with_calc("my_script"), "L9"))

	def test_needs_jarvis_is_required_and_must_cover_the_calculation(self):
		self.assertTrue(_rules(self._with_calc("days_overdue", None), "L9"))
		self.assertTrue(any(">=1.2.0" in m for m in _rules(self._with_calc("newer_calc", ">=1.0"), "L9")))

	def test_needs_a_newer_jarvis_than_this_one(self):
		self.assertTrue(any("1.0.0" in m for m in _rules(self._with_calc("days_overdue", ">=2.0"), "L9")))

	def test_default_list_is_the_m125_list(self):
		self.assertEqual(
			set(lint.CALCULATIONS),
			{
				"reorder_qty",
				"round_up_to_pack",
				"total_per",
				"days_overdue",
				"percent_change",
				"match_items_by_code",
			},
		)
		self.assertEqual(model.FRAMEWORK_VERSION, "1.0.0")


class TestSemver(unittest.TestCase):
	def test_ranges(self):
		self.assertTrue(semver.satisfies("1.4.0", "^1.2"))
		self.assertFalse(semver.satisfies("2.0.0", "^1.2"))
		self.assertTrue(semver.satisfies("0.3.9", "^0.3"))
		self.assertFalse(semver.satisfies("0.4.0", "^0.3"))
		self.assertTrue(semver.satisfies("1.2.9", "~1.2"))
		self.assertFalse(semver.satisfies("1.3.0", "~1.2"))
		self.assertTrue(semver.satisfies("1.0.0", ">=1.0 <2"))
		self.assertTrue(semver.satisfies("1.0.0", ">=1.0, <2"))
		self.assertFalse(semver.is_range(">=X.Y"))
		self.assertEqual(semver.lowest(">1.0.0 <2"), (1, 0, 1))
		self.assertEqual(semver.lowest("<2"), (0, 0, 0))

	def test_bump(self):
		self.assertEqual(semver.bump(None), "1.0.0")
		self.assertEqual(semver.bump("1.2.3"), "1.3.0")
		self.assertEqual(semver.bump("1.2.3", "patch"), "1.2.4")
		self.assertEqual(semver.bump("1.2.3", "major"), "2.0.0")
		self.assertFalse(semver.is_version("01.2.3"))


class TestModel(unittest.TestCase):
	def test_skill_round_trip_and_changes(self):
		stack = _stack()
		self.assertEqual(model.skills_of(stack)[0]["name"], "payment-terms")
		self.assertIn("Use when", model.skills_of(stack)[0]["description"])
		newer = copy.deepcopy(stack)
		newer["files"]["principles.md"] = "Never threaten."
		newer["card"]["tools"].append("update_doc")
		lines = model.changes_between(model.snapshot(stack), model.snapshot(newer))
		self.assertIn("The rules changed.", lines)
		self.assertIn("New tools: update_doc.", lines)
		self.assertEqual(model.changes_between(None, stack), ["First version."])
		self.assertEqual(model.changes_between(stack, stack), ["No change to what the agent gets."])

	def test_from_doc_builds_the_same_shape(self):
		doc = {
			"stack_id": "site.finance",
			"stack_name": "Finance",
			"description": "Receivables work in ERPNext. Use for overdue invoices.",
			"owner": "a@example.com",
			"principles": "Never post to a closed period.",
			"tools_json": '["get_customer_outstanding"]',
			"needs_json": '{"apps": ["erpnext"], "jarvis": ">=1.0", "modules": ["Accounts"]}',
			"settings_json": json.dumps(_stack()["card"]["settings"]),
			"skills": [
				{
					"skill_name": "payment-terms",
					"description": "How to explain payment terms. Use when a person asks when an invoice is due.",
					"body": model.parse_skill(SKILL)[1],
				}
			],
			"playbooks": [{"playbook_key": "month_end", "playbook_json": json.dumps(BOOK)}],
		}
		stack = model.from_doc(doc, version="1.0.0")
		self.assertEqual(lint.lint(stack, _ctx()).as_list(), [])
		self.assertEqual(model.skills_of(stack), model.skills_of(_stack()))


if __name__ == "__main__":
	unittest.main()
