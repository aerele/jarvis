"""Check every change of a plan BEFORE the approval card (W55).

A plan that asks (``ask``) is shown to a person who then approves it. A change that can never
save (ERPNext's own validate: "Please enter Delivery Date") must not reach that card: the
person would approve something that fails afterwards. So, when the card is next, ``check``
tries each prepared change once, as the run person, through the real write
(``api.trial_write``: the same guards, dispatch and error words as ``runner._write``), and
undoes all of it:

* ONE preview sandbox holds the whole check (``tools._preview_sandbox``): its savepoint is
  rolled back at the end, so every row, naming series counter and audit row of the trial is
  gone; commit is neutralised; jobs enqueued (now or after commit) are dropped; the
  before/after-commit queues and the request's realtime log are put back as they were (a
  ``frappe.db.rollback(save_point=...)`` alone does NOT clear them: Frappe ``database.py``
  rollback only issues ``rollback to savepoint``; the sandbox does the rest).
* Mail is also muted for the length of the check (``frappe.flags.mute_emails``, read by
  ``EmailQueue.can_send_now``), so a hook that tries to send mail at once sends nothing.
* Inside the sandbox each change has its own savepoint. A change that passes stays (a later
  change for the same item may be chained to the record it made: ``plan.fill_chain`` on a
  scratch chain); one that fails is undone before the next.

A change that fails is set aside exactly like a match failure: one entry in the run's
exceptions and one note ("Item 2: Please enter Delivery Date") for the closing line. The
card shows only the changes that passed. Only ``create_doc`` and ``update_doc`` are tried, as
the chat's own park does (``api._PREVIEWABLE``): an email (a send cannot be undone) and an
upsert that only uses a record it found pass as they are.

At most ``TRIAL_MAX`` (20) creates or updates are tried per run; the rest pass untried (the real
write checks each of them again). Why: InnoDB keeps a row lock taken after a savepoint when the
savepoint is rolled back, so a trial of 150 creates would hold the naming series row (``tabSeries``)
and every target row lock of the run's transaction until its next commit, and every other person who
saves a record of that series would wait for it. ``runner._prepare`` commits right after ``check``
returns (the sandbox is gone by then) so those locks go before the card is built. At most ONE Error
Log row is written per run, with the count (a payload that makes a hook crash must not flood the log).

``check`` itself never commits. ``PreviewSandboxLost`` (the trial could not be undone cleanly) is not
caught: the run fails with no card.
"""

from __future__ import annotations

import copy

import frappe
from frappe import _

from jarvis.agents.steps import (
	CHAIN_KEY,
	StepContext,
	_differs,
	_inner_ok,
	_no_permission,
	_rollback_to,
	plain,
	plan,
	tool_error,
)
from jarvis.exceptions import PreviewSandboxLost
from jarvis.tools._preview_sandbox import preview_sandbox

TRIED = frozenset(("create_doc", "update_doc"))
NOT_CHECKED = "This change could not be checked, so it was set aside."
# SE1: creates and updates tried per run (see the module docstring for why it is small).
TRIAL_MAX = 20


def check(ctx: StepContext, entries: list[dict]) -> list[dict]:
	"""The entries that passed the trial, in order. The others go to ``ctx.exceptions`` and
	the run notes. At most ``TRIAL_MAX`` creates or updates are tried; the rest pass untried."""
	rows = {int(r["step_no"]): r for r in plan.write_rows(ctx.state, ctx.step_no)}
	# What the changes made so far made (earlier runs of this lineage too), for the chained ones.
	scratch: dict = {CHAIN_KEY: copy.deepcopy(ctx.state.get(CHAIN_KEY) or {})}
	kept: list[dict] = []
	errors: list[tuple[str, str]] = []
	tried = [0]  # creates and updates tried so far (a list: ``_try`` counts into it)
	muted = frappe.flags.mute_emails
	frappe.flags.mute_emails = True
	try:
		with preview_sandbox():
			for entry in entries:
				row = rows.get(int(entry.get("step") or 0))
				line = (
					None
					if row is None or tried[0] >= TRIAL_MAX
					else _try(ctx, row, entry, scratch, errors, tried)
				)
				if line is None:
					kept.append(entry)
				else:
					_set_aside(ctx, entry, line)
	finally:
		frappe.flags.mute_emails = muted
	# After the sandbox: inside it the row would be rolled back (and Error Log may not be transactional).
	if errors:
		# SE5: one row per run, the first trace, with how many more there were.
		title, trace = errors[0]
		more = (
			f"\n\n({len(errors) - 1} more trial error(s) in this run, not logged.)" if len(errors) > 1 else ""
		)
		frappe.log_error(title=title, message=f"{trace}{more}")
	return kept


def _try(ctx: StepContext, row: dict, entry: dict, scratch: dict, errors: list, tried: list) -> str | None:
	"""None when the change passed (or is not tried); else the plain sentence the real write
	would give. Leaves nothing of a failed change in the transaction."""
	from jarvis._session import impersonate
	from jarvis.agents import runner

	index = entry["i"]
	filled, chained, problem = plan.fill_chain(scratch, row, index, entry)
	if problem:
		return plain(problem)
	tool, args = filled.get("tool"), filled.get("args") or {}
	if tool not in TRIED:
		if entry.get("action") == "use":
			plan.record_made(scratch, row, index, args.get("doctype"), args.get("name"), "found")
		return None
	if problem := plan.match_saved(row, filled, chained):  # the check the real write runs first
		return _differs(ctx.step_no, problem)
	tried[0] += 1
	savepoint = f"routine_trial_{frappe.generate_hash(length=8)}"
	frappe.db.savepoint(savepoint)
	try:
		with impersonate(ctx.run_user):
			envelope = runner._trial_write(tool, copy.deepcopy(args), ctx.run)
	except PreviewSandboxLost:
		raise
	except Exception:
		_rollback_to(savepoint)
		errors.append((f"Routine trial failed: {ctx.run} step {entry.get('step')}", frappe.get_traceback()))
		return plain(_(NOT_CHECKED))
	if envelope.get("ok") and _inner_ok(envelope):
		data = envelope.get("data")
		creates = tool == "create_doc"
		made = data.get("name") if creates and isinstance(data, dict) else args.get("name")
		plan.record_made(scratch, row, index, args.get("doctype"), made, "new" if creates else "updated")
		return None
	_rollback_to(savepoint)
	error = tool_error(envelope)
	if error.code == "permission_denied":
		return _no_permission(tool, args)
	if error.code in ("busy", "too_slow"):
		# Not a verdict on the change: the site was slow or busy. Set aside, and one Error Log row.
		errors.append(
			(
				f"Routine trial busy: {ctx.run} step {entry.get('step')}",
				getattr(error, "detail", "") or str(error.message),
			)
		)
		return plain(_(NOT_CHECKED))
	return plain(error.message)


def _set_aside(ctx: StepContext, entry: dict, line: str) -> None:
	"""The same bookkeeping as an item that failed a check when the plan was built."""
	index = entry["i"]
	ctx.exceptions.append({"step_no": entry["step"], "item": index, "code": "precheck", "errors": [line]})
	plan.note(ctx.state, plain(_("Item {0}: {1}").format(index + 1, line)))
