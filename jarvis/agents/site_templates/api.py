"""Site templates API: the Agents page's Templates list and the template dialog (design 8, U8).

Every endpoint is POST, returns ``{"ok": True, "data": ...}`` or throws, and refuses inside a
tool call (design 7): a template holds another person's brief and skills, which reach a model
only through the builder's fenced path (S3). A template the caller may not see, and one that
does not exist, get the same words (``sharing.NOT_FOUND``) on every endpoint. Writes need the
OWNER. "Save as template" and "Make from template" happen in the builder chat (S2, S3), not here.
"""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import cint, get_fullname

from jarvis.agents import access as agent_access
from jarvis.agents.site_templates import modules, reach, sharing, shipped, store, strip
from jarvis.chat import user_agents
from jarvis.permissions import has_jarvis_admin_access, refuse_in_tool_dispatch, require_jarvis_user

TEMPLATE = sharing.TEMPLATE
# Shown on every TemplateView (F5): the portable check is best effort.
RESIDUAL = (
	"Jarvis checks for names, numbers and secrets, but cannot catch everything. Read it before you share."
)
RESTORE_REFUSED = "Only a Jarvis admin can put a shipped template back."
# F11: at most this many share changes per person per minute (the style of
# ``api_agents._rate_limit``: per person, in the cache, Redis trouble never locks anyone out).
SHARES_PER_MINUTE = 20
_SHARE_KEY = "jarvis:template_share:{user}:{minute}"
_CARD_FIELDS = [
	"name",
	"owner",
	"template_id",
	"template_name",
	"summary",
	"origin",
	"visibility",
	"version",
	"made_count",
	"framework_version",
	"snapshot_json",
	"creation",
]


def _ok(data) -> dict:
	return {"ok": True, "data": data}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_templates() -> dict:
	"""``data``: [TemplateCard], the caller's own templates (oldest first), then the ones
	shared with them. An empty list while custom agents are off."""
	refuse_in_tool_dispatch()
	if not user_agents.is_enabled():
		return _ok([])
	user = frappe.session.user
	own = frappe.get_list(TEMPLATE, filters={"owner": user}, fields=_CARD_FIELDS, order_by="creation asc")
	by_module, colors = modules.shipped_modules(), modules.shipped_colors()
	cards = [_card(row, mine=True, shipped_map=by_module, colors=colors) for row in own]
	if agent_access.person_ok(user):
		# The query finds candidates; ``row_allows``, the rule ``get_template`` uses, decides
		# each one, so the list and the open never disagree (F1).
		cards += [
			_card(row, mine=False, shipped_map=by_module, colors=colors)
			for row in sharing.shared_rows(user, _CARD_FIELDS)
			if sharing.row_allows(row, user)
		]
	return _ok(cards)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_template(name: str) -> dict:
	"""``data``: TemplateView, the template's card and what it holds, with ``warnings`` (plain
	lines: a record type a routine works on that this person cannot open, create or change). The
	owner also gets ``source_agent``, ``access`` and ``findings``."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	user = frappe.session.user
	store.readable_row(name, user)
	row = frappe.db.get_value(TEMPLATE, name, [*_CARD_FIELDS, "stripped_json"], as_dict=True)
	mine = row.owner == user
	view = {**_card(row, mine=mine), **_contents(_json(row.snapshot_json, {}))}
	view.update(_preview(view))
	view["stripped"] = _json(row.stripped_json, [])
	view["residual"] = _(RESIDUAL)
	# TPL-2 left L5: what this person cannot reach, said before they use it.
	view["roles"] = modules.shipped_roles().get(row.template_id, [])
	view["warnings"] = reach.warnings(view["routines"], user)
	if view["warnings"] and (line := reach.role_line(view["roles"], user)):
		view["warnings"].append(line)
	if mine:
		doc = frappe.get_cached_doc(TEMPLATE, name)  # the owner's own row, with its access rows
		view["source_agent"] = doc.source_agent or None
		view["access"] = [
			{"principal_type": r.principal_type, "principal": r.principal} for r in doc.get("access") or []
		]
		view["findings"] = _json(doc.lint_json, [])
	return _ok(view)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_template_access(name: str, visibility: str, access: list | str | None = None) -> dict:
	"""Private, or Shared with ``access`` = ``[{principal_type: User|Role, principal}]``. Owner
	only. A role that reaches everyone on the site needs a Jarvis admin. ``data``:
	TemplateView."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	_rate_limit(frappe.session.user)
	rows = access or []
	if isinstance(access, str):
		try:
			rows = json.loads(access)
		except ValueError:
			rows = None
	if not isinstance(rows, list):
		frappe.throw(_("The people to share with must be a list."))
	store.set_access(frappe.session.user, name, visibility, rows)
	return get_template(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def delete_template(name: str) -> dict:
	"""Delete the caller's template. Agents made from it stay as they are. ``data``: ``{name}``."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	store.delete(frappe.session.user, name)
	return _ok({"name": name})


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def rename_template(name: str, template_name: str) -> dict:
	"""Owner only: give the template a new name. ``data``: TemplateView."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	_rate_limit(frappe.session.user)
	store.rename(frappe.session.user, name, template_name)
	return get_template(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def remove_template(name: str) -> dict:
	"""A Jarvis admin (System Manager or Jarvis Admin) takes a template down: unshared and
	deleted for good. Works while custom agents are off (a takedown must not wait). The owner
	is not told who. ``data``: ``{name}``."""
	refuse_in_tool_dispatch()
	store.remove(frappe.session.user, name)
	return _ok({"name": name})


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def restore_shipped_template(template_id: str) -> dict:
	"""A Jarvis admin brings back a shipped (Aerele) template that an admin took down with
	``remove_template``: it is imported again now, and the next migrate keeps it. Works while
	custom agents are off, as the removal does. ``data``: ``{template_id, result}``."""
	refuse_in_tool_dispatch()
	if not has_jarvis_admin_access(frappe.session.user):
		frappe.throw(_(RESTORE_REFUSED), frappe.PermissionError)
	return _ok(shipped.restore(template_id))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def export_template(name: str) -> dict:
	"""``data``: the portable form (``shipped.export``, the file a shipped template is made of):
	``{format, template_id (aerele.<slug>), template_name, summary, version, framework_version,
	checksum, snapshot}``. System Manager, for a template they can read."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	return _ok(shipped.export(frappe.session.user, name))


# --------------------------------------------------------------------------- #
# shapes
# --------------------------------------------------------------------------- #
def _card(row, *, mine: bool, shipped_map: dict | None = None, colors: dict | None = None) -> dict:
	snapshot = _json(row.snapshot_json, {})
	if shipped_map is None:
		shipped_map = modules.shipped_modules()
	if colors is None:
		colors = modules.shipped_colors()
	may_remove = has_jarvis_admin_access(frappe.session.user)
	return {
		"name": row.name,
		"template_id": row.template_id,
		"template_name": row.template_name,
		"summary": row.summary or "",
		"origin": row.origin,
		"visibility": row.visibility,
		"version": cint(row.version),
		"made_count": cint(row.made_count),
		"framework_version": row.framework_version,
		"mine": mine,
		# The ERPNext module for the Templates page pills ("" = none: shows under All only).
		"module": modules.module_of(row.template_id, snapshot, shipped_map),
		# Wave 33 A: the owner's e-mail only to the owner and to a person who may take a template
		# down (a Jarvis admin); everyone else reads the display name (``by``) only.
		"owner": row.owner if mine or may_remove else "",
		"by": get_fullname(row.owner),
		# Pure flags from the checks the endpoints already make (no new rule): the screen
		# shows Export and Remove only when the endpoint would allow them.
		"may_export": store.can_export(frappe.session.user),
		"may_remove": may_remove,
		# The agent's own face, for the card.
		"avatar": {
			"shape": (snapshot.get("agent") or {}).get("avatar_shape") or "circle",
			# a ready-made file may name its own face colour (outside the snapshot)
			"color": (snapshot.get("agent") or {}).get("avatar_color") or colors.get(row.template_id, ""),
		},
		"counts": {
			"stacks": len((snapshot.get("agent") or {}).get("stacks") or []),
			"skills": len(snapshot.get("skills") or []),
			"routines": len(snapshot.get("routines") or []),
			"questions": len(snapshot.get("questions") or []),
		},
	}


def _contents(snapshot: dict) -> dict:
	snapshot = strip.clean(snapshot)
	return {
		"agent": snapshot["agent"],
		"skills": snapshot["skills"],
		"routines": snapshot["routines"],
		"questions": snapshot["questions"],
	}


def _preview(view: dict) -> dict:
	"""TPL-2 left: what the agent can do, before Use. The builder card's own words for the tool
	groups (``builder._tool_groups``) and the app labels (``builder._labelled_apps``), and each
	routine's start in plain words (``trigger.when``, "" when it cannot be said). Nothing here is
	saved or changes the snapshot: it is read from the cleaned view."""
	from jarvis.agents import builder, builder_templates

	agent = view["agent"]
	for routine in view["routines"]:
		trigger = routine.get("trigger") or {}
		routine["trigger"] = {**trigger, "when": builder_templates._when(trigger)}
	tools = [t for t in agent.get("tools") or [] if isinstance(t, str)]
	apps = [a for a in agent.get("apps") or [] if isinstance(a, str)]
	return {"tool_groups": builder._tool_groups(tools), "apps": builder._labelled_apps(apps)}


def _rate_limit(user: str) -> None:
	"""At most ``SHARES_PER_MINUTE`` share changes per person per minute (F11: the share
	answer is one sentence, and this keeps anyone from asking it many times)."""
	key = _SHARE_KEY.format(user=user, minute=_minute())
	try:
		count = cint(frappe.cache.get_value(key, expires=True)) + 1
		frappe.cache.set_value(key, count, expires_in_sec=120)
	except Exception:
		return  # Redis trouble must not lock people out of sharing
	if count > SHARES_PER_MINUTE:
		frappe.throw(_("Too many changes. Wait a minute and try again."), frappe.TooManyRequestsError)


def _minute() -> int:
	import time

	return int(time.time() // 60)


def _json(raw, default):
	if not raw:
		return default
	try:
		value = json.loads(raw) if isinstance(raw, str) else raw
	except ValueError:
		return default
	return value if isinstance(value, type(default)) else default
