"""What ``run_method`` may call for an agent at "Can make changes" (Amendments 20).

A level agent's ``run_method`` is not the whole of Frappe's whitelist. The confirm card is
not enough of a guard: a person may confirm a card they do not understand. So the call is
judged here against the fully RESOLVED target, never the model's text:

* a dotted path must be one of ``LEVEL_METHODS``, and must resolve to that very function
  (no site override, no alias);
* a document method (``doctype`` given) is allowed only where the person may WRITE the
  record; ``run_method`` itself still demands that Frappe marks it whitelisted.

A Custom agent that picked ``run_method`` keeps the old behaviour: this check is not run
for it. The agent comes from the session key (or the routine run flag), never from an
argument (``user_agents.agent_context``).
"""

from __future__ import annotations

import frappe

# path -> why the core needs it. Every one checks permission on the record itself.
LEVEL_METHODS = {
	"frappe.desk.doctype.tag.tag.add_tag": "add a tag (Frappe checks write on the record)",
	"frappe.desk.doctype.tag.tag.remove_tag": "remove a tag (Frappe checks write on the record)",
	"frappe.desk.form.assign_to.add": "assign a record (checks read, shares with the person)",
	"frappe.desk.form.assign_to.remove": "take an assignment back (checks read)",
	"frappe.model.workflow.apply_workflow": "apply a workflow action (transition, role, self-approval)",
}
_BY_LOWER = {path.lower(): path for path in LEVEL_METHODS}


def canonical(method) -> str:
	"""The listed path ``method`` names, whatever its casing, spaces or leading dots, else ``""``.
	Used only to tell a near miss from an unknown path: a call is allowed only when the string
	IS its canonical form (``is_listed``), so the path checked is the path run."""
	text = method.strip().lstrip(".").strip() if isinstance(method, str) else ""
	return _BY_LOWER.get(text.lower(), "")


def level_of_context() -> tuple[bool, str | None]:
	"""``(in_agent, level)``: whether the call acts for a user agent (session key or routine
	run), and that agent's level (None when it cannot be found: fail closed)."""
	from jarvis.chat import user_agents

	context = user_agents.agent_context()
	if context is None:
		return False, None
	row = (
		frappe.db.get_value(user_agents.DOCTYPE, context.agent, ["name", "ability_level"], as_dict=True)
		if context.agent
		else None
	)
	return True, (user_agents.level_of(row) if row else None)


def refusal(args, level: str | None) -> str | None:
	"""The plain sentence when an agent of ``level`` may not make this ``run_method`` call,
	else None. Custom is never judged here; an unknown level (agent not found) is refused."""
	from jarvis.chat import user_agents

	if level == user_agents.LEVEL_READ:
		level = user_agents.LEVEL_CHANGE  # one level since Amendments 21
	if level == user_agents.LEVEL_CUSTOM:
		return None
	if level != user_agents.LEVEL_CHANGE or not isinstance(args, dict):
		return user_agents.NOT_SET_UP
	doctype = args.get("doctype")
	if doctype:
		return None if _may_write(doctype, args.get("name"), args.get("method")) else user_agents.NOT_SET_UP
	return None if _is_listed(args.get("method")) else user_agents.NOT_SET_UP


def _is_listed(method) -> bool:
	path = canonical(method)
	if not path or method != path:
		return False  # a spelling that only normalises to a listed path is refused, never rewritten
	from jarvis.tools.run_method import resolve_method

	if resolve_method(path) != path:
		return False  # a site replaced it: not the function the list names
	try:
		fn = frappe.get_attr(path)
	except Exception:
		return False
	return f"{getattr(fn, '__module__', '')}.{getattr(fn, '__qualname__', '')}" == path


def _may_write(doctype, name, method) -> bool:
	"""A document method, resolved as ``run_method`` will run it: the document loaded by the
	same ``frappe.get_doc`` call, the attribute of that very object, whitelisted on its
	controller function, and the person may write that record."""
	if not (isinstance(doctype, str) and doctype.strip() and isinstance(method, str)):
		return False
	if not method.isidentifier() or method.startswith("_"):
		return False
	try:
		doc = frappe.get_doc(doctype, name or doctype, check_permission=True)
		func = getattr(getattr(doc, method), "__func__", None) or getattr(doc, method)
		frappe.is_whitelisted(func)
		return bool(doc.has_permission("write"))
	except frappe.DoesNotExistError:
		return True  # run_method answers "does not exist" itself
	except Exception:
		return False
