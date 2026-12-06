"""The lint Context on a site: what the platform offers, read from the app and the database.

``jarvis.agents.stacks.lint`` never reads the database; this module does it once per lint.
"""

from __future__ import annotations

import frappe

from jarvis.agents.stacks import lint, model

# At most this many site names are checked for L6 (companies, customers, suppliers, people).
MAX_PRIVATE_NAMES = 2000
_NAME_SOURCES = (
	("Company", "company_name"),
	("Customer", "customer_name"),
	("Supplier", "supplier_name"),
	("Employee", "employee_name"),
)


def site_context(*, taken_slugs=(), private_names: bool = True) -> lint.Context:
	"""The Context for a site stack. ``taken_slugs``: skill slugs the agent already has (other
	stacks, base), when the stack is checked for one agent (L3)."""
	from jarvis.chat import user_agents

	return lint.Context(
		kind=model.SITE,
		framework_version=model.FRAMEWORK_VERSION,
		platform_tools=frozenset(user_agents.pickable_tools()),
		base_tools=frozenset(user_agents.level_tools(user_agents.LEVEL_CHANGE)),
		taken_slugs=frozenset(base_skill_slugs()) | frozenset(taken_slugs or ()),
		calculations=known_calculations(),
		step_tools=step_tools,
		check_shape=check_playbook_steps,
		module_of=module_of,
		private_names=frozenset(site_names()) if private_names else frozenset(),
	)


def base_skill_slugs() -> list[str]:
	"""The skill slugs every agent has from the base (J-Stack core). None are delivered yet
	(BASE-9, BASE-15); the base track points this at its list."""
	return []


def known_calculations() -> dict[str, str]:
	"""``{name: first framework version}`` of the ready calculations. Until STEP-4 lands its
	registry (``jarvis/agents/calculations.py``), the first list from M-125."""
	return dict(lint.CALCULATIONS)


def step_tools(step_name: str) -> tuple | None:
	from jarvis.agents import step_registry

	spec = step_registry.spec(step_name)
	return spec.tools if spec else None


def check_playbook_steps(steps: list) -> None:
	"""The routine step check (``step_registry.check_shape``) on a playbook's steps, numbered
	in their order."""
	from jarvis.agents import step_registry

	rows = [
		{
			"step_no": n,
			"step": s.get("step") if isinstance(s, dict) else None,
			"params": (s.get("params") if isinstance(s, dict) else None) or {},
			"out": (s.get("out") if isinstance(s, dict) else "") or "",
			"label": (s.get("label") if isinstance(s, dict) else "") or "",
		}
		for n, s in enumerate(steps, start=1)
	]
	step_registry.check_shape(rows)


def module_of(doctype: str) -> str | None:
	return frappe.db.get_value("DocType", doctype, "module") if doctype else None


def site_names() -> list[str]:
	"""Real names on this site a stack must not hold (L6). System context: lint reads names
	the person saving may not see; a warning names only a name the person wrote themselves."""
	names: list[str] = []
	for doctype, fieldname in _NAME_SOURCES:
		if len(names) >= MAX_PRIVATE_NAMES or not frappe.db.exists("DocType", doctype):
			continue
		names += frappe.get_all(
			doctype,
			pluck=fieldname,
			limit_page_length=MAX_PRIVATE_NAMES - len(names),
			order_by="modified desc",
		)
	return [n for n in names if isinstance(n, str) and len(n.strip()) >= 3]
