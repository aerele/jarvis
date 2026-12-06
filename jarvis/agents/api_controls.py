"""Owner controls for user agents: the site's "Pause all agents" switch (BASE-7).

Every endpoint returns ``{"ok": True, "data": ...}`` or throws, like the other agents
APIs. Reading the switch is open to every Jarvis user (the Agents page shows a banner);
changing it is for System Managers only.

The switch lives in ``Jarvis Settings`` (``agents_paused``, ``agents_paused_by``,
``agents_paused_at``). The admission door (``door._gate``) and the agent tool limiter
(``user_agents.tool_refusal``) read it fresh on every call, so a pause applies to the
next chat turn, routine start, channel message and tool call. A pause also stops every
routine run still queued, running or waiting for an answer. Each change leaves an
``Info`` comment on Jarvis Settings: who, when, on or off, and the reason if given.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from jarvis.chat import user_agents
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user

SETTINGS = user_agents.SETTINGS
PAUSE_FIELDS = (user_agents.PAUSE_FLAG, "agents_paused_by", "agents_paused_at")
MANAGER = "System Manager"
MAX_REASON = 140
RUN = "Jarvis Routine Run"
PAUSED_RUN = "Stopped: all agents were paused on this site."
REALTIME_EVENT = "jarvis_agents_paused"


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
	frappe.db.set_single_value(
		SETTINGS,
		{
			user_agents.PAUSE_FLAG: 1 if want else 0,
			"agents_paused_by": user if want else None,
			"agents_paused_at": at if want else None,
		},
	)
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
	"""Stop every routine run that is queued, running or waiting for an answer, as its
	own person (``runner.stop`` allows only the run person). A running job sees the new
	status before its next step and stops there. Returns how many runs were stopped."""
	from jarvis.agents import runner

	# system context: an emergency stop of every person's runs by a System Manager
	runs = frappe.get_all(RUN, filters={"status": ["in", list(runner.ACTIVE)]}, fields=["name", "run_user"])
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
