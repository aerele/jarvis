"""An agent never reads or changes Jarvis's own records through the generic tools.

Jarvis's own record types (routines, agents, chats, settings, ...) are not ERP data. An agent
that read them with ``get_list`` would see every row its person may read, other agents' routines
included. So in a user agent's session or a routine run, a call that names one of them is
refused here, with a plain sentence for the model. The root Jarvis chat and every other session
are untouched (``user_agents.agent_context`` is None for them).

ONE helper, called from ``tools.registry.dispatch`` (the single site every tool body runs from:
model path, confirmed card, routine step) and, to avoid parking a card nobody could confirm,
from ``api._run_tool``. A call names a record type in: a ``doctype``-like argument at any depth
(``query`` specs, ``from`` and ``joins``, ``run_method`` arguments, JSON text included), or a
report whose module or reference type is Jarvis's. The refusal never quotes a row name.
"""

from __future__ import annotations

import json

import frappe

from jarvis.tools._doctype_name import canonical_doctype

ROUTINES_REFUSED = "Use your routine list for this. It shows only your own routines."
OTHER_REFUSED = "That is part of Jarvis itself, not ERP data. Use your own settings instead."
TOO_DEEP = "This call nests too deep to check. Make it flatter and try again."
ROUTINE_FAMILY = "jarvis routine"
APP = "jarvis"
CACHE_KEY = "jarvis_own_record_types"
# Argument names that carry a record type; ``from`` and ``joins`` are the ``query`` spec's.
_KEYS = frozenset(
	{
		"doctype",
		"parent_doctype",
		"parenttype",
		"reference_doctype",
		"target_doctype",
		"ref_doctype",
		"document_type",
		"link_doctype",
		"dt",
		"from",
	}
)
# Argument names that carry a report (``prepared_report`` names a Prepared Report row) and a list of types.
_REPORT_KEYS = frozenset({"report_name", "report", "prepared_report"})
_LIST_KEYS = frozenset({"doctypes"})
# Tools whose answer can hold rows of types the call did not name (linked records, searches, a
# whitelisted method's result): rows and groups of Jarvis's own types are dropped from it.
_SCRUBBED = frozenset(
	{"get_linked_docs", "get_submitted_linked_docs", "resolve_links", "query_report", "run_method"}
)
# Deep enough for a routine's steps: args > steps > step > params > output_schema > properties >
# lines > items > properties > field is 9 levels, and a step list sent as JSON text adds one
# (live match demo, 2026-12-07). Past it the call is still refused (fail closed), with its own words.
_MAX_DEPTH = 32


def own_types() -> frozenset[str]:
	"""Every DocType whose module belongs to the jarvis app (child tables included), lower
	case. Decided by module, not by name. Cached; rebuilt when the site cache is cleared."""
	names = frappe.cache.get_value(CACHE_KEY, _read_types)
	return frozenset(names)


def _read_types() -> list[str]:
	table = frappe.qb.DocType("DocType")
	rows = (
		frappe.qb.from_(table).select(table.name).where(table.module.isin(frappe.get_module_list(APP)))
	).run()
	return [name.casefold() for (name,) in rows]


CONFIRM_FLAG = "jarvis_agent_confirm"


def in_agent() -> bool:
	"""True in a user agent's call. A confirmed card runs from the browser with no session
	key, so its caller marks the request (``mark_agent_confirm``) and every check here, the
	answer scrub included, treats it as the agent's call."""
	from jarvis.chat import user_agents

	return bool(frappe.flags.get(CONFIRM_FLAG)) or user_agents.agent_context() is not None


def mark_agent_confirm() -> None:
	frappe.flags[CONFIRM_FLAG] = True


def refusal(tool: str, args, *, in_agent_call: bool = False) -> str | None:
	"""The sentence when a user agent's call names a Jarvis record type or report, else None.
	``in_agent_call`` is for a confirmed card, which runs from the browser with no session key:
	the caller knows its chat is an agent's. Fails closed: an argument too deep to read is
	refused."""
	if not isinstance(args, dict) or not (in_agent_call or in_agent()):
		return None
	found = _walk(args, 0, _KEYS, _LIST_KEYS, canonical_doctype)
	reports = _walk(args, 0, _REPORT_KEYS, frozenset(), str)
	if found is None or reports is None:
		return TOO_DEEP
	mine = own_types()
	if any(_own_report(report, mine) for report in reports):
		return OTHER_REFUSED
	hit = [name for name in found if name in mine]
	if not hit:
		return None
	return ROUTINES_REFUSED if any(name.startswith(ROUTINE_FAMILY) for name in hit) else OTHER_REFUSED


def _walk(value, depth: int, keys, list_keys, norm) -> list[str] | None:
	"""Names under ``keys`` anywhere in ``value`` (lower case); None when it nests too deep.
	``list_keys`` hold a list of names. A filter ``[doctype, field, op, value]`` names its type first."""
	if depth > _MAX_DEPTH:
		return None
	if isinstance(value, str):
		text = value.strip()
		if not text.startswith(("{", "[")):
			return []
		try:
			return _walk(json.loads(text), depth + 1, keys, list_keys, norm)
		except ValueError:
			return []
	if isinstance(value, list | tuple):
		lead = []
		if keys is _KEYS and len(value) >= 4 and isinstance(value[0], str):
			lead = [norm(value[0]).strip().casefold()]
		return _merge([lead] + [_walk(item, depth + 1, keys, list_keys, norm) for item in value])
	if not isinstance(value, dict):
		return []
	own = []
	for key, item in value.items():
		name = key.casefold() if isinstance(key, str) else ""
		if name in keys and isinstance(item, str):
			own.append(norm(item).strip().casefold() if keys is _KEYS else item.strip())
		elif name in list_keys and isinstance(item, list | tuple):
			own += [norm(i).strip().casefold() for i in item if isinstance(i, str)]
	return _merge([own] + [_walk(item, depth + 1, keys, list_keys, norm) for item in value.values()])


def _merge(parts) -> list[str] | None:
	out: list[str] = []
	for part in parts:
		if part is None:
			return None
		out += part
	return out


def _own_report(report, mine: frozenset[str]) -> bool:
	"""A report that is Jarvis's own: its module is the jarvis app's, or it reads one of its
	types. A Prepared Report row is judged by the report it holds."""
	if not isinstance(report, str) or not report.strip():
		return False
	name = report.strip()
	if frappe.db.exists("Prepared Report", name):
		name = frappe.db.get_value("Prepared Report", name, "report_name") or name
	row = frappe.db.get_value("Report", name, ["module", "ref_doctype"], as_dict=True)
	if not row:
		return False
	return row.module in frappe.get_module_list(APP) or str(row.ref_doctype or "").casefold() in mine


def scrub(tool: str, result):
	"""``result`` without the rows and groups of Jarvis's own types, in a user agent's call to
	a tool that can return records the call did not name (``_SCRUBBED``). Other calls and tools
	get ``result`` back as it is."""
	if tool not in _SCRUBBED or not in_agent():
		return result
	return _drop(result, own_types(), 0)


def _drop(value, mine: frozenset[str], depth: int):
	if depth > 40:
		return None  # nothing reads this deep: leave nothing
	if isinstance(value, list):
		kept = [_drop(item, mine, depth + 1) for item in value if not _is_own_row(item, mine)]
		return [item for item in kept if item is not None]
	if isinstance(value, dict):
		return {
			key: _drop(item, mine, depth + 1)
			for key, item in value.items()
			if not (isinstance(key, str) and key.strip().casefold() in mine)
		}
	return value


def _is_own_row(item, mine: frozenset[str]) -> bool:
	if not isinstance(item, dict):
		return False
	return any(
		isinstance(item.get(key), str) and item[key].strip().casefold() in mine
		for key in ("doctype", "reference_doctype", "ref_doctype", "parenttype")
	)
