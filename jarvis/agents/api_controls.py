"""Owner controls for user agents: the site's "Pause all agents" switch (BASE-7) and
each agent's Activity list (BASE-8).

Every endpoint returns ``{"ok": True, "data": ...}`` or throws, like the other agents
APIs. Reading the switch is open to every Jarvis user (the Agents page shows a banner);
changing it is for System Managers only.

The switch lives in ``Jarvis Settings`` (``agents_paused``, ``agents_paused_by``,
``agents_paused_at``). The admission door (``door._gate``) and the agent tool limiter
(``user_agents.tool_refusal``) read it fresh on every call, so a pause applies to the
next chat turn, routine start, channel message and tool call. A pause also stops every
routine run still queued or running; a run waiting for an answer keeps waiting and its
approval is refused until the agents are back on. Each change leaves an
``Info`` comment on Jarvis Settings: who, when, on or off, and the reason if given.

The Activity list reads ``Jarvis Agent Write``: one metadata row per ERP write, stamped
with the user agent (``agent``) by ``agent_audit`` for a confirmed chat or Telegram card
and for every routine step. It shows what was changed, on which record, and who approved
it, or "Run by itself" for a routine set to run on its own.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.query_builder import Order
from frappe.utils import cint, now_datetime

from jarvis.agents import access
from jarvis.chat import user_agents
from jarvis.permissions import has_jarvis_admin_access, refuse_in_tool_dispatch, require_jarvis_user

SETTINGS = user_agents.SETTINGS
PAUSE_FIELDS = (user_agents.PAUSE_FLAG, "agents_paused_by", "agents_paused_at")
MANAGER = "System Manager"
MAX_REASON = 140
RUN = "Jarvis Routine Run"
PAUSED_RUN = "Stopped: all agents were paused on this site."
# A run waiting for its owner's answer keeps waiting: its approval is refused while paused
# (``routine_ask.decide``), and it can be approved once the agents are back on.
STOP_STATUSES = ("queued", "running", "waiting_agent")
REALTIME_EVENT = "jarvis_agents_paused"

AGENT_WRITE = "Jarvis Agent Write"
ROUTINE = "Jarvis Routine"
# What the Activity list shows: writes that changed something or tried to. A discarded
# card and a write the risk guard refused changed nothing.
ACTIVITY_OUTCOMES = ("applied", "partial", "failed")
# Provenances where nobody looked at the change first (``agent_audit.PROVENANCES``).
RUN_BY_ITSELF = frozenset({"auto_apply", "auto_mode", "macro", "skill"})
ROUTINE_PROVENANCES = ("auto_apply", "approval")
CHANGE_WORDS = {
	"create_doc": "Created",
	"update_doc": "Updated",
	"submit_doc": "Submitted",
	"cancel_doc": "Cancelled",
	"amend_doc": "Amended",
	"delete_doc": "Deleted",
	"run_method": "Ran an action",
	"run_import": "Imported",
	"apply_workflow_action": "Moved in its workflow",
	"send_email": "Sent an email",
	"add_comment": "Commented",
	"update_comment": "Edited a comment",
	"share_doc": "Shared",
	"unshare_doc": "Stopped sharing",
	"assign_to": "Assigned",
	"unassign_from": "Removed an assignment",
	"add_tag": "Tagged",
	"remove_tag": "Removed a tag",
	"attach_to_doc": "Attached a file",
	"call_connector": "Used a connected app",
}
DEFAULT_PAGE = 20
MAX_PAGE = 50
NO_ACTIVITY_ACCESS = "You cannot see this agent's activity."


def _ok(data) -> dict:
	return {"ok": True, "data": data}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_agents_pause() -> dict:
	"""``data``: ``PauseState`` (see ``pause_state``)."""
	return _ok(pause_state())


@frappe.whitelist(methods=["POST"])
def set_agents_pause(paused: int | str, reason: str | None = None) -> dict:
	"""Pause (``paused=1``) or resume (``paused=0``) every user agent on the site. System
	Managers only. ``data``: ``PauseState`` plus ``changed`` (False when the switch was
	already there: nothing is written) and ``runs_stopped`` (routine runs stopped)."""
	refuse_in_tool_dispatch()
	frappe.only_for(MANAGER)
	want = bool(cint(paused))
	reason = " ".join(str(reason or "").split())[:MAX_REASON]
	if user_agents.is_paused() == want and _field_present():
		return _ok({**pause_state(), "changed": False, "runs_stopped": 0})
	user = frappe.session.user
	at = now_datetime()
	from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import JarvisSettings

	# The only path allowed to change the pause fields (``JarvisSettings._guard_pause_fields``
	# refuses any save without this request-local flag).
	frappe.flags[JarvisSettings.PAUSE_API_FLAG] = True
	try:
		frappe.db.set_single_value(
			SETTINGS,
			{
				user_agents.PAUSE_FLAG: 1 if want else 0,
				"agents_paused_by": user if want else None,
				"agents_paused_at": at if want else None,
			},
		)
	finally:
		frappe.flags[JarvisSettings.PAUSE_API_FLAG] = False
	stopped = _stop_active_runs() if want else 0
	_audit(user, want, reason, stopped)
	frappe.publish_realtime(REALTIME_EVENT, {"paused": want}, after_commit=True)
	return _ok({**pause_state(), "changed": True, "runs_stopped": stopped})


def pause_state() -> dict:
	"""``{paused, paused_by, paused_by_name, paused_at, can_change}``. ``paused`` is
	True also when the switch cannot be read (the door refuses then too); ``paused_by``
	and ``paused_at`` are None in that case and while not paused."""
	paused = user_agents.is_paused()
	values = {}
	if paused and _field_present():
		values = frappe.db.get_value(SETTINGS, SETTINGS, list(PAUSE_FIELDS[1:]), as_dict=True) or {}
	by = values.get("agents_paused_by") or None
	return {
		"paused": paused,
		"paused_by": by,
		"paused_by_name": (frappe.db.get_value("User", by, "full_name") or by) if by else None,
		"paused_at": str(values["agents_paused_at"]) if values.get("agents_paused_at") else None,
		"can_change": MANAGER in frappe.get_roles(),
	}


def _field_present() -> bool:
	try:
		return frappe.get_meta(SETTINGS).has_field(user_agents.PAUSE_FLAG)
	except Exception:
		return False


def _stop_active_runs() -> int:
	"""Stop every routine run that is queued or running, as its
	own person (``runner.stop`` allows only the run person). A running job sees the new
	status before its next step and stops there. Returns how many runs were stopped."""
	from jarvis.agents import runner

	# system context: an emergency stop of every person's runs by a System Manager
	runs = frappe.get_all(RUN, filters={"status": ["in", list(STOP_STATUSES)]}, fields=["name", "run_user"])
	stopped = 0
	for row in runs:
		savepoint = f"agents_pause_{frappe.generate_hash(length=8)}"
		frappe.db.savepoint(savepoint)
		try:
			runner.stop(row.name, row.run_user, commit=False)
			frappe.db.set_value(RUN, row.name, "error", _(PAUSED_RUN), update_modified=False)
			stopped += 1
		except Exception:
			# Already over (a race with its own finish) or a card that could not close: the
			# pause itself still holds, the door refuses its next start.
			frappe.db.rollback(save_point=savepoint)
			frappe.clear_messages()
			frappe.logger("jarvis.agents").warning(
				f"pause: could not stop routine run {row.name}", exc_info=True
			)
	return stopped


def _audit(user: str, paused: bool, reason: str, stopped: int) -> None:
	"""One ``Info`` comment on Jarvis Settings and one log line per change."""
	text = _("Paused all agents.") if paused else _("Turned all agents back on.")
	if paused and stopped:
		text += " " + _("Stopped {0} routine runs.").format(stopped)
	if reason:
		text += " " + _("Reason: {0}").format(frappe.utils.escape_html(reason))
	frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Info",
			"reference_doctype": SETTINGS,
			"reference_name": SETTINGS,
			"comment_email": user,
			"content": text,
		}
	).insert(ignore_permissions=True)  # system context: the audit row of a System Manager action
	frappe.logger("jarvis.agents").info(
		f"agents pause set to {int(paused)} by {user}; runs stopped: {stopped}"
	)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_agent_activity(agent: str, start: int | str = 0, page_length: int | str = DEFAULT_PAGE) -> dict:
	"""``data``: ``{rows: [ActivityRow], has_more, scope}``, newest first, for agent
	``agent`` (its row name). ``scope`` is ``"all"`` for the agent's owner and for Jarvis
	admins, and ``"mine"`` for a person the agent is shared with: they see only the
	changes they made through it. Anyone else gets ``frappe.PermissionError``.

	ActivityRow: ``{name, at, change, tool, outcome, count, record: {doctype, name, title} | None,
	approved_by, approved_by_name, run_by_itself, by, by_name, run, routine_title}``.
	``record.title`` is the record's title (its DocType's title field), empty when the
	DocType has none or the viewer may not read the record; ``record.name`` is empty when the owner may not read a record another person changed;
	``routine_title`` is empty unless the viewer owns that routine or is a Jarvis admin."""
	user = frappe.session.user
	scope = _activity_scope(agent, user)
	start = max(cint(start), 0)
	size = min(max(cint(page_length) or DEFAULT_PAGE, 1), MAX_PAGE)
	rows = _comments_on_their_records(
		_activity_rows(agent, user if scope == "mine" else None, start, size + 1)
	)
	admin = has_jarvis_admin_access(user)
	titles = _record_titles(rows[:size])
	return _ok(
		{
			"rows": [_activity_row(r, user, admin, titles) for r in rows[:size]],
			"has_more": len(rows) > size,
			"scope": scope,
		}
	)


def _activity_scope(agent: str, user: str) -> str:
	if not agent or not isinstance(agent, str) or not frappe.db.exists(user_agents.DOCTYPE, agent):
		frappe.throw(_(NO_ACTIVITY_ACCESS), frappe.PermissionError)
	if access.may_edit(agent, user) or has_jarvis_admin_access(user):
		return "all"
	if access.reaches(
		frappe.db.get_value(
			user_agents.DOCTYPE, agent, ["name", "owner", "visibility", "is_draft"], as_dict=True
		),
		user,
	):
		return "mine"
	frappe.throw(_(NO_ACTIVITY_ACCESS), frappe.PermissionError)


def _activity_rows(agent: str, only_actor: str | None, start: int, limit: int) -> list:
	"""One read with explicit joins: the agent's write rows (indexed ``agent``), each with
	its routine run and routine title when a routine made it. The caller checked access,
	so this reads the audit table directly (no role but the admins reads it in Desk)."""
	aw = frappe.qb.DocType(AGENT_WRITE)
	run = frappe.qb.DocType(RUN)
	routine = frappe.qb.DocType(ROUTINE)
	query = (
		frappe.qb.from_(aw)
		.left_join(run)
		.on((run.name == aw.provenance_name) & aw.provenance.isin(ROUTINE_PROVENANCES))
		.left_join(routine)
		.on(routine.name == run.routine)
		.select(
			aw.name,
			aw.at,
			aw.actor,
			aw.actor_name,
			aw.tool,
			aw.outcome,
			aw.provenance,
			aw.ref_doctype,
			aw.ref_name,
			aw.bulk_count,
			run.name.as_("run"),
			routine.title.as_("routine_title"),
			routine.routine_owner.as_("routine_owner"),
		)
		.where(aw.agent == agent)
		.where(aw.outcome.isin(ACTIVITY_OUTCOMES))
		.orderby(aw.at, order=Order.desc)
		.orderby(aw.name, order=Order.desc)
		.limit(limit)
		.offset(start)
	)
	if only_actor:
		query = query.where(aw.actor == only_actor)
	return query.run(as_dict=True)


def _comments_on_their_records(rows: list) -> list:
	"""A created Comment shows the record it is on. One read for the page's comments. Jarvis
	users have no read right on Comment itself, so this is a system read of two link fields;
	what the viewer sees of the target is still decided by ``_may_read`` and ``_record_titles``."""
	names = {r.ref_name for r in rows if r.ref_doctype == "Comment" and r.ref_name}
	if not names:
		return rows
	on = {
		c.name: c
		for c in frappe.get_all(  # system context: see the docstring
			"Comment",
			filters={"name": ["in", list(names)]},
			fields=["name", "reference_doctype", "reference_name"],
		)
		if c.reference_doctype and c.reference_name
	}
	for r in rows:
		target = on.get(r.ref_name) if r.ref_doctype == "Comment" else None
		if target:
			r.ref_doctype, r.ref_name = target.reference_doctype, target.reference_name
	return rows


def _record_titles(rows: list) -> dict:
	"""``{(doctype, name): title}`` for the rows' records: one permitted ``get_list`` per
	DocType (the viewer's own permissions), only for DocTypes that have a title field."""
	wanted: dict[str, set] = {}
	for r in rows:
		if r.ref_doctype and r.ref_name:
			wanted.setdefault(r.ref_doctype, set()).add(r.ref_name)
	titles = {}
	for doctype, names in wanted.items():
		try:
			field = frappe.get_meta(doctype).title_field
			if not field or field == "name":
				continue
			for rec in frappe.get_list(
				doctype, filters={"name": ["in", list(names)]}, fields=["name", field]
			):
				titles[(doctype, rec.name)] = rec.get(field) or ""
		except Exception:
			# A deleted DocType or one the viewer may not list: the name is shown instead.
			frappe.clear_messages()
	return titles


def _activity_row(row, viewer: str, admin: bool, titles: dict | None = None) -> dict:
	by_itself = row.provenance in RUN_BY_ITSELF
	record = None
	if row.ref_doctype:
		name = row.ref_name or ""
		if name and row.actor != viewer and not admin and not _may_read(row.ref_doctype, name, viewer):
			name = ""  # HR-6: another person's record the viewer may not read
		title = (titles or {}).get((row.ref_doctype, name), "") if name else ""
		record = {"doctype": row.ref_doctype, "name": name, "title": title}
	return {
		"name": row.name,
		"at": str(row.at) if row.at else None,
		"change": _(CHANGE_WORDS.get(row.tool, "Changed")),
		"tool": row.tool,
		"outcome": row.outcome,
		"count": cint(row.bulk_count) or None,
		"record": record,
		"approved_by": None if by_itself else row.actor,
		"approved_by_name": None if by_itself else (row.actor_name or row.actor),
		"run_by_itself": by_itself,
		"by": row.actor,
		"by_name": row.actor_name or row.actor,
		"run": row.run or None,
		"routine_title": _routine_title(row, viewer, admin),
	}


def _routine_title(row, viewer: str, admin: bool) -> str | None:
	"""The routine's title for its owner and for a Jarvis admin only (security review finding
	7): a routine is private to its owner, so the agent owner sees an empty title for a write
	made by a shared person's own routine. None when no routine made the write."""
	if not row.routine_title:
		return None
	return row.routine_title if admin or row.routine_owner == viewer else ""


def _may_read(doctype: str, name: str, user: str) -> bool:
	try:
		return bool(frappe.has_permission(doctype, "read", doc=name, user=user))
	except Exception:
		# A deleted record or a doctype that is gone: say nothing about it.
		return False
