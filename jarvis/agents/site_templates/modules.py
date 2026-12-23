"""The ERPNext module a template belongs to, for the Templates page pills.

A ready-made template says it in its file (an optional top-level ``module``; it is not part of
the snapshot, so no checksum changes). A company template takes the module of its first pinned
stack, from the small table below. No stack, or a stack not in the table: no module (the template
shows under All only). Nothing is stored: this is read when the list is built.

A ready-made file may also carry an optional top-level ``color`` (``#rrggbb``), outside the
snapshot too: the card face colour, so the ready-made templates do not all look alike.

And an optional top-level ``roles``: the ERPNext roles the agent's work needs. They are only said, to
a person who cannot open what the template works on. They never give a right.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from jarvis.agents import contract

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

MAX_ROLES = 5
ROLE_RE = re.compile(r"\A[A-Za-z][A-Za-z0-9 &-]{0,59}\Z")

_cache: dict[str, tuple] = {}


def valid(module) -> bool:
	return isinstance(module, str) and module in MODULES


def valid_color(color) -> bool:
	return isinstance(color, str) and bool(contract.AVATAR_COLOR_RE.match(color))


def valid_roles(roles) -> bool:
	return (
		isinstance(roles, list)
		and 1 <= len(roles) <= MAX_ROLES
		and all(isinstance(r, str) and ROLE_RE.match(r) for r in roles)
		and len(set(roles)) == len(roles)
	)


def shipped_modules() -> dict[str, str]:
	"""``{template_id: module}`` from the template files this site can import. A file is
	read again only when its modification time changes."""
	return _shipped("module")


def shipped_colors() -> dict[str, str]:
	"""``{template_id: "#rrggbb"}``: the face colour a ready-made file names, if any."""
	return _shipped("color")


def shipped_roles() -> dict[str, list[str]]:
	"""``{template_id: [role, ...]}``: the roles a ready-made file names, if any."""
	return _shipped("roles")


def _shipped(key: str) -> dict:
	from jarvis.agents.site_templates import shipped

	out = {}
	for stem, path in shipped.files().items():
		out[shipped.ID_PREFIX + stem] = _file_meta(path)[key]
	return {k: v for k, v in out.items() if v}


def _file_meta(path: Path) -> dict:
	try:
		stamp = path.stat().st_mtime_ns
		hit = _cache.get(str(path))
		if hit and hit[0] == stamp:
			return hit[1]
		data = json.loads(path.read_text(encoding="utf-8"))
		data = data if isinstance(data, dict) else {}
		module, color = data.get("module"), data.get("color")
		roles = data.get("roles")
		meta = {
			"module": module if valid(module) else "",
			"color": color if valid_color(color) else "",
			"roles": roles if valid_roles(roles) else [],
		}
		_cache[str(path)] = (stamp, meta)
		return meta
	except (OSError, ValueError):
		return {"module": "", "color": "", "roles": []}


def of_stacks(stacks) -> str:
	"""The module of the first pinned stack (``agent.stacks`` = [{id, version}])."""
	for s in stacks or []:
		if isinstance(s, dict):
			return STACK_MODULE.get(s.get("id"), "")
		break
	return ""


def module_of(template_id: str, snapshot: dict, shipped_map: dict) -> str:
	return shipped_map.get(template_id) or of_stacks((snapshot.get("agent") or {}).get("stacks"))
