"""The ERPNext module a template belongs to, for the Templates page pills.

A ready-made template says it in its file (an optional top-level ``module``; it is not part of
the snapshot, so no checksum changes). A company template takes the module of its first pinned
stack, from the small table below. No stack, or a stack not in the table: no module (the template
shows under All only). Nothing is stored: this is read when the list is built.
"""

from __future__ import annotations

import json
from pathlib import Path

# The order the pills show in.
MODULES = (
	"Accounts",
	"Selling",
	"Buying",
	"Stock",
	"Manufacturing",
	"Projects",
	"CRM",
	"Support",
	"HR",
	"Assets",
)
STACK_MODULE = {
	"aerele.receivables": "Accounts",
	"aerele.finance": "Accounts",
	"aerele.sales": "Selling",
	"aerele.buying": "Buying",
	"aerele.stock": "Stock",
}

_cache: dict[str, tuple] = {}


def valid(module) -> bool:
	return isinstance(module, str) and module in MODULES


def shipped_modules() -> dict[str, str]:
	"""``{template_id: module}`` from the template files this site can import. A file is
	read again only when its modification time changes."""
	from jarvis.agents.site_templates import shipped

	out = {}
	for stem, path in shipped.files().items():
		out[shipped.ID_PREFIX + stem] = _file_module(path)
	return {k: v for k, v in out.items() if v}


def _file_module(path: Path) -> str:
	try:
		stamp = path.stat().st_mtime_ns
		hit = _cache.get(str(path))
		if hit and hit[0] == stamp:
			return hit[1]
		data = json.loads(path.read_text(encoding="utf-8"))
		module = data.get("module") if isinstance(data, dict) else ""
		module = module if valid(module) else ""
		_cache[str(path)] = (stamp, module)
		return module
	except (OSError, ValueError):
		return ""


def of_stacks(stacks) -> str:
	"""The module of the first pinned stack (``agent.stacks`` = [{id, version}])."""
	for s in stacks or []:
		if isinstance(s, dict):
			return STACK_MODULE.get(s.get("id"), "")
		break
	return ""


def module_of(template_id: str, snapshot: dict, shipped_map: dict) -> str:
	return shipped_map.get(template_id) or of_stacks((snapshot.get("agent") or {}).get("stacks"))
