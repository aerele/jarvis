"""RQ entries for DuckDB work."""

from jarvis.payment_calendar.duck import build, jobs, refresh
from jarvis.payment_calendar.v2 import switches


def job_build_slice(company, **kwargs):
	if not switches.jobs_allowed():
		switches.mark_chain_stopped(company, "duck", kwargs.get("build_id"))
		return "stopped"
	return build.run_build_slice(company, **kwargs)


def job_parity(company, target, **kwargs):
	if not switches.jobs_allowed():
		if target == "candidate" and kwargs.get("build_id"):
			switches.mark_chain_stopped(company, "duck", kwargs["build_id"])
		return "stopped"
	return jobs.run_parity(company, target=target, **kwargs)


def job_publish(company, **kwargs):
	if not switches.jobs_allowed():
		switches.mark_chain_stopped(company, "duck", kwargs.get("build_id"))
		return "stopped"
	return build.publish(company, **kwargs)


def job_turn(company, **kwargs):
	if not switches.jobs_allowed():
		return "stopped"
	return refresh.run_turn(company, **kwargs)


def job_restore(company, **kwargs):
	if not switches.jobs_allowed():
		return "stopped"
	return jobs.restore(company, **kwargs)


def job_identity_rebuild(company, **kwargs):
	if not switches.jobs_allowed():
		return "stopped"
	return jobs.identity_rebuild(company, **kwargs)
