"""RQ entries for open-index work."""

from jarvis.payment_calendar.open_index import delta, rebuild, reconcile, state
from jarvis.payment_calendar.v2 import switches


def job_delta(company, **kwargs):
	if not switches.jobs_allowed():
		return "stopped"
	return delta.run_delta(company, **kwargs)


def job_rebuild_slice(company, **kwargs):
	if not switches.jobs_allowed():
		switches.mark_chain_stopped(company, "index")
		return "stopped"
	return rebuild.run_rebuild_slice(company, **kwargs)


def job_reconcile(company, **kwargs):
	if not switches.jobs_allowed():
		if switches.maintenance_on():
			state.mark_reconcile_due(company)  # queued before maintenance: its work is kept for the tick
		return "stopped"
	return reconcile.run_reconcile(company, **kwargs)
