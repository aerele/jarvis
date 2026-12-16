"""The lint Context on a site: what the platform offers, read from the app and the database.

``jarvis.agents.stacks.lint`` never reads the database; this module does it once per lint.
"""

from __future__ import annotations

import frappe

from jarvis.agents import contract
from jarvis.agents.stacks import lint, model

# At most this many site names are checked for L6 (companies, customers, suppliers, people).
MAX_PRIVATE_NAMES = 2000
_NAME_SOURCES = (
	("Company", "company_name"),
	("Customer", "customer_name"),
	("Supplier", "supplier_name"),
	("Employee", "employee_name"),
)


def site_context(*, taken_slugs=(), private_names: bool = True, kind: str = model.SITE) -> lint.Context:
	"""The Context for a site stack. ``taken_slugs``: skill slugs the agent already has (other
	stacks, base), when the stack is checked for one agent (L3). ``kind``: ``aerele`` when the folder of an Aerele stack
	is checked (``aerele.available``)."""
	from jarvis.chat import user_agents

	return lint.Context(
		kind=kind,
		framework_version=contract.FRAMEWORK_VERSION,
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
	"""The skill slugs every agent may get from the base (J-Stack core, BASE-9): ``base-<name>``,
	the form they are pushed and compared in (L3 compares full slugs). Read from the base skill
	files (``jarvis.agents.base_skills``); a broken file there is a code bug its own tests catch,
	so lint then goes on without them rather than refusing every stack."""
	from jarvis.agents import base_skills

	try:
		return [skill.slug for skill in base_skills.load()]
	except (OSError, ValueError):
		return []


def known_calculations() -> dict[str, str]:
	"""``{name: first framework version}`` of the ready calculations, from the registry
	(``jarvis.agents.calculations``, STEP-4). ASSUMED: the registry has no version per
	calculation yet, so each one counts from the first framework version, ``1.0.0``, unless it
	carries its own ``since``."""
	from jarvis.agents import calculations

	first = "1.0.0"  # the framework version the first ready calculations arrived in (M-125)
	return {
		name: str(getattr(calc, "since", "") or first) for name, calc in calculations.CALCULATIONS.items()
	}


def step_tools(step_name: str) -> tuple | None:
	from jarvis.agents import step_registry

	spec = step_registry.spec(step_name)
	return spec.tools if spec else None


def check_playbook_steps(steps: list, settings=()) -> None:
	"""The routine step check (``step_registry.check_shape``) on a playbook's steps, numbered
	in their order. ``settings``: the keys the agent will declare (``{{settings.x}}``)."""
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
	step_registry.check_shape(rows, settings)


def module_of(doctype: str) -> str | None:
	return frappe.db.get_value("DocType", doctype, "module") if doctype else None


def site_names() -> list[str]:
	"""Real names on this site a stack must not hold (L6). System context: lint reads names
	the person saving may not see; a warning names only a name the person wrote themselves."""
	# A share per record type (TPL-2 review L7), so a site with many companies or customers still
	# checks its suppliers and employees; a share one type does not fill goes to the next.
	sources = [(d, f) for d, f in _NAME_SOURCES if frappe.db.exists("DocType", d)]
	names: list[str] = []
	for n, (doctype, fieldname) in enumerate(sources):
		share = (MAX_PRIVATE_NAMES - len(names)) // (len(sources) - n)
		names += frappe.get_all(doctype, pluck=fieldname, limit_page_length=share, order_by="modified desc")
	return [n for n in names if isinstance(n, str) and len(n.strip()) >= 3]
