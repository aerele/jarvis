"""The one sanctioned write path for Jarvis Routine rows.

Jarvis User has no write role on a routine on purpose, so every insert, update,
enable switch and delete goes through here (the routines API and the builder
tools call these; they never save a routine themselves). Each function acts for
``owner`` and refuses when the stored routine belongs to someone else.

The callers (``jarvis.agents.api_routines`` and the builder tools) have already
checked that ``owner`` is the session user and may use the agent. These functions
check the stored row's owner again, because that is the last line before a write.
"""

import frappe
from frappe import _
from frappe.utils import cint

# Fields a caller never sets through ``values``: identity, ownership, and the ones
# the server or ``set_enabled`` own.
RUN = "Jarvis Routine Run"
RUN_STEP = "Jarvis Routine Run Step"
APPROVAL = "Jarvis Approval Request"
ACTIVE_STATUSES = ("queued", "running", "waiting_approval", "waiting_agent")
IN_PROGRESS = "This routine has a run in progress. Wait for it to finish or stop it first."
# Routines one person may keep on one agent (Amendments 9).
MAX_PER_AGENT = 20
FULL = "This agent already has {0} of your routines. Delete one first."
# A confirmed change whose routine moved after its card was made (``seen``).
CHANGED = "The routine changed after the card was made, so nothing was done. Ask me again."
# The routine page makes a routine before its first step.
NO_STEPS = "This routine has no steps yet. Add a step first."
_NOT_SETTABLE = (
	"name",
	"doctype",
	"owner",
	"routine_owner",
	"enabled",
	"version",
	"next_run_at",
	"needs_fix",
	"failed_runs",
	# Raised only by the owner's own answer (``set_apps_by_itself``), never by a values dict:
	# not from the builder, a template, a copy or a model's arguments.
	"apps_by_itself",
	"outside_seen_json",
)


def save_routine(
	values: dict,
	*,
	owner: str,
	name: str | None = None,
	seen: str | None = None,
	switch_off: bool = False,
	slots_open: bool = False,
) -> str:
	"""Insert a routine for ``owner``, or update the routine ``name``; return its name.

	A new routine is always saved off (``validate`` forces it); turn it on with
	``set_enabled``. ``values`` never moves ownership, ``enabled``, ``version`` or
	``next_run_at``. Raises ``frappe.PermissionError`` when ``name`` belongs to
	another person.

	For a confirmed update (internal callers only, never from tool input): ``seen`` is the
	routine's ``modified`` the card showed, compared again with the row locked; ``switch_off``
	saves it off in the same write, so it cannot be switched on between a check and the save.

	``slots_open`` (internal, a NEW routine only: a routine made from a template whose agent step
	has no agent yet): the steps are not checked on this first save, so the routine can be kept off
	with its agent step empty. Switching it on checks every step, as always."""
	fields = {k: v for k, v in (values or {}).items() if k not in _NOT_SETTABLE}
	if name:
		doc = _owned(name, owner, for_update=seen is not None or switch_off)
		if seen is not None and str(doc.modified) != seen:
			frappe.throw(_(CHANGED))
		doc.update(fields)
		if switch_off:
			doc.enabled = 0
	else:
		check_room(fields.get("agent"), owner)
		doc = frappe.new_doc("Jarvis Routine")
		doc.update(fields)
		if slots_open:
			doc.flags.template_slots_open = True
		doc.routine_owner = owner
	doc.owner = owner
	doc.flags.from_agents_api = True
	# system context: the caller (jarvis.agents.api_routines / the builder tools) has already checked
	# that `owner` is the session user and may use the agent; Jarvis User has no write role on purpose
	doc.save(ignore_permissions=True)
	return doc.name


def check_room(agent: str | None, owner: str) -> None:
	"""Refuse a new routine when ``owner`` already keeps ``MAX_PER_AGENT`` on ``agent``.
	Every insert path (the page's copy, the builder) comes through ``save_routine``."""
	# system context: a count of the owner's own routines on one agent
	if agent and frappe.db.count("Jarvis Routine", {"agent": agent, "routine_owner": owner}) >= MAX_PER_AGENT:
		frappe.throw(_(FULL).format(MAX_PER_AGENT))


def set_enabled(name: str, enabled: bool, *, owner: str) -> None:
	"""Turn the routine on or off. The only path that can switch a routine on:
	``validate`` saves every new routine off and the role row is read-only."""
	doc = _owned(name, owner)
	if cint(enabled) and not doc.steps:
		frappe.throw(_(NO_STEPS))
	doc.enabled = 1 if cint(enabled) else 0
	doc.flags.from_agents_api = True
	# system context: owner checked by the caller and again by _owned; Jarvis User has no write role on purpose
	doc.save(ignore_permissions=True)


def set_apps_by_itself(name: str, value: bool, *, owner: str) -> None:
	"""Let the owner's routine make changes that follow outside text with no question (``True``),
	or ask again (``False``). The only path that can raise it: call it only from the owner's own
	confirm (a card in the agent's chat, or the routine's screen), never from tool input. The
	controller keeps the stored value for every other save and resets it when the steps change."""
	doc = _owned(name, owner, for_update=True)
	doc.apps_by_itself = 1 if cint(value) else 0
	doc.flags.apps_by_itself_confirmed = True
	doc.flags.from_agents_api = True
	# system context: owner checked by the caller and again by _owned; Jarvis User has no write role on purpose
	doc.save(ignore_permissions=True)


def delete_routine(name: str, *, owner: str) -> None:
	"""Delete the routine together with its runs. Raises ``frappe.PermissionError`` for
	another person's routine and ``frappe.ValidationError`` while a run of it is queued,
	running or waiting for approval. Runs are the person's history of this routine, so
	they go with it: the run steps and the gate requests of those runs too."""
	_owned(name, owner)
	if run_in_progress([name], working_only=True):
		frappe.throw(_(IN_PROGRESS))
	stop_waiting_runs([name])
	delete_runs(name, owner)
	_unlink_creation(name)
	# system context: owner checked by the caller and again by _owned; Jarvis User has no write role on purpose
	frappe.delete_doc("Jarvis Routine", name, ignore_permissions=True)


def _unlink_creation(routine: str) -> None:
	"""Clear what the creation flow keeps about a routine, so its delete is not blocked as a
	link: the work part row that names it and its entry in the agent's practice list."""
	import json

	# system context: the routine is the caller's own (checked by _owned); child rows and the
	# practice list are the maker's bookkeeping about it.
	frappe.db.set_value(
		"Jarvis User Agent Work Part", {"routine": routine}, "routine", None, update_modified=False
	)
	agent = frappe.db.get_value("Jarvis Routine", routine, "agent")
	raw = frappe.db.get_value("Jarvis User Agent", agent, "practice_json") if agent else None
	if not raw:
		return
	try:
		data = json.loads(raw)
	except ValueError:
		return
	rows = data.get("routines") if isinstance(data, dict) else None
	if not rows or not any(isinstance(r, dict) and r.get("routine") == routine for r in rows):
		return
	data["routines"] = [r for r in rows if not (isinstance(r, dict) and r.get("routine") == routine)]
	frappe.db.set_value("Jarvis User Agent", agent, "practice_json", json.dumps(data), update_modified=False)


def stop_waiting_runs(routines: list[str]) -> None:
	"""A run that only waits for an answer does no work: stop it (its request is dismissed) so the
	routine can go. Queued and running runs are left for ``run_in_progress`` to refuse."""
	from jarvis.agents import runner

	if not routines:
		return
	run = frappe.qb.DocType(RUN)
	# system context: the waiting runs of routines the caller owns (checked by the caller); each is
	# stopped as its own person, as the Stop button does
	waiting = (
		frappe.qb.from_(run)
		.select(run.name, run.run_user)
		.where(run.routine.isin(routines) & run.status.isin(["waiting_approval", "waiting_agent"]))
		.run(as_dict=True)
	)
	for row in waiting:
		runner.stop(row.name, row.run_user, commit=False)


def run_in_progress(routines: list[str], working_only: bool = False) -> bool:
	"""True when any of the routines has a queued, running or waiting run; with ``working_only``
	a run that only waits for an answer does not count."""
	if not routines:
		return False
	statuses = ("queued", "running") if working_only else ACTIVE_STATUSES
	run = frappe.qb.DocType(RUN)
	# system context: a yes/no about runs of routines the caller owns (checked by the caller)
	return bool(
		frappe.qb.from_(run)
		.select(run.name)
		.where(run.routine.isin(routines) & run.status.isin(statuses))
		.limit(1)
		.run()
	)


def delete_runs(routine: str, owner: str) -> None:
	"""Remove the owner's runs of the routine, their steps and gate requests, in the
	caller's transaction."""
	# system context: the routine is the caller's own (checked by _owned) and a run of it
	# belongs to the run person; frappe.db.delete skips the Link check on purpose, since
	# these rows are removed together with the routine.
	runs = frappe.get_all(RUN, filters={"routine": routine, "run_user": owner}, pluck="name")
	if not runs:
		return
	requests = frappe.get_all(APPROVAL, filters={"routine_run": ["in", runs]}, pluck="name")
	frappe.db.delete(RUN_STEP, {"run": ["in", runs]})
	from jarvis.agents import agent_wait

	agent_wait.close_chats_of_runs(runs)  # the task chats close first: no turn of theirs can go on
	frappe.db.delete("Jarvis Routine Agent Task", {"run": ["in", runs]})
	frappe.db.delete(RUN, {"name": ["in", runs]})
	if requests:
		frappe.db.delete("DocShare", {"share_doctype": APPROVAL, "share_name": ["in", requests]})
		frappe.db.delete(APPROVAL, {"name": ["in", requests]})


def _owned(name: str, owner: str, for_update: bool = False):
	"""The stored routine, when ``owner`` owns it; its row locked until the end of the
	transaction with ``for_update``."""
	stored = frappe.db.get_value("Jarvis Routine", name, "routine_owner")
	if stored is None:
		raise frappe.DoesNotExistError(_("Routine not found."))
	if stored != owner:
		frappe.throw(_("That routine belongs to someone else."), frappe.PermissionError)
	return frappe.get_doc("Jarvis Routine", name, for_update=for_update)  # to save or delete it
