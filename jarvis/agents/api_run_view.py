"""The Runs view of the agent side panel (the caller's own runs only; see ``run_summary``)."""

from __future__ import annotations

import frappe

from jarvis.agents import run_summary
from jarvis.permissions import require_jarvis_user


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_run_view(agent: str, limit: int = 50) -> dict:
	"""``data``: [{name, routine, title, kind, status, started_at, finished_at, duration_s,
	outcome}], newest first, the caller's own runs of one agent's routines."""
	return {"ok": True, "data": run_summary.list_for_agent(agent, limit)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_run_view(name: str) -> dict:
	"""``data``: one row plus headline, steps [{state, label}], records, and for a failed run
	reason, made_nothing and fix; ``can_stop`` and ``can_retry``. The run person only."""
	return {"ok": True, "data": run_summary.one(name)}
