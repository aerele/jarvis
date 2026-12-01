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
_REPORT_TOOLS = frozenset({"run_report", "get_report_filters", "report_pdf"})
_MAX_DEPTH = 8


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


def refusal(tool: str, args, *, in_agent: bool = False) -> str | None:
	"""The sentence when a user agent's call names a Jarvis record type, else None.
	``in_agent`` is for a confirmed card, which runs from the browser with no session key:
	the caller knows its chat is an agent's. Fails closed: an argument too deep to read is
	refused."""
	from jarvis.chat import user_agents

	if not isinstance(args, dict) or not (in_agent or user_agents.agent_context() is not None):
		return None
	found = _names(args, 0)
	if found is None:
		return OTHER_REFUSED
	mine = own_types()
	if tool in _REPORT_TOOLS and _own_report(args.get("report_name"), mine):
		return OTHER_REFUSED
	hit = [name for name in found if name in mine]
	if not hit:
		return None
	return ROUTINES_REFUSED if any(name.startswith(ROUTINE_FAMILY) for name in hit) else OTHER_REFUSED


def _names(value, depth: int) -> list[str] | None:
	"""Record types named in ``value`` (lower case); None when it nests too deep."""
	if depth > _MAX_DEPTH:
		return None
	if isinstance(value, str):
		text = value.strip()
		if not text.startswith(("{", "[")):
			return []
		try:
			return _names(json.loads(text), depth + 1)
		except ValueError:
			return []
	if isinstance(value, list | tuple):
		# A filter ``[doctype, field, op, value]`` names its record type first.
		lead = (
			[canonical_doctype(value[0]).strip().casefold()]
			if len(value) >= 4 and isinstance(value[0], str)
			else []
		)
		return _merge([lead] + [_names(item, depth + 1) for item in value])
	if not isinstance(value, dict):
		return []
	own = []
	for key, item in value.items():
		if isinstance(key, str) and key.casefold() in _KEYS and isinstance(item, str):
			own.append(canonical_doctype(item).strip().casefold())
	return _merge([own] + [_names(item, depth + 1) for item in value.values()])


def _merge(parts) -> list[str] | None:
	out: list[str] = []
	for part in parts:
		if part is None:
			return None
		out += part
	return out


def _own_report(report, mine: frozenset[str]) -> bool:
	"""A report that is Jarvis's own: its module is the jarvis app's, or it reads one of its types."""
	if not isinstance(report, str) or not report.strip():
		return False
	row = frappe.db.get_value("Report", report.strip(), ["module", "ref_doctype"], as_dict=True)
	if not row:
		return False
	return row.module in frappe.get_module_list(APP) or str(row.ref_doctype or "").casefold() in mine
