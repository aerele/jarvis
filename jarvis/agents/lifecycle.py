"""What an unshare and a user deletion leave behind (agents framework).

* ``on_agent_update``: a person an agent is no longer shared with keeps their routines on
  it, but they cannot start any more. Their enabled routines are switched off at once, so
  the state tells the truth, and the person gets one notice per routine.
* ``on_user_trash``: deleting a User removes everything the framework holds for them
  (memory, channel links and codes, computers and their log, share rows, routines with
  their runs), so no Link blocks it.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import escape_html

from jarvis.agents import access, routine_store

AGENT = "Jarvis User Agent"
ROUTINE = "Jarvis Routine"
RUN = "Jarvis Routine Run"
RUN_STEP = "Jarvis Routine Run Step"
MEMORY = "Jarvis Agent Memory"
CHANNEL_LINK = "Jarvis Channel Link"
CHANNEL_LINK_CODE = "Jarvis Channel Link Code"
COMPUTER_SESSION = "Jarvis Computer Session"
COMPUTER_ACTION = "Jarvis Computer Action"


def on_agent_update(doc, method=None) -> None:
	"""Switch off the enabled routines of people who cannot use the agent any more."""
	# system context: other people's routines on the caller's own agent; each is switched
	# off as its own owner, through the one write path
	rows = frappe.get_all(
		ROUTINE,
		filters={"agent": doc.name, "enabled": 1, "routine_owner": ["!=", doc.owner]},
		fields=["name", "title", "routine_owner"],
	)
	if not rows:
		return
	agent = frappe.db.get_value(AGENT, doc.name, ["name", "owner", "enabled", "visibility"], as_dict=True)
	verdicts: dict[str, bool] = {}
	for row in rows:
		if row.routine_owner not in verdicts:
			verdicts[row.routine_owner] = access.reaches(agent, row.routine_owner)
		if verdicts[row.routine_owner]:
			continue
		routine_store.set_enabled(row.name, False, owner=row.routine_owner)
		notify(
			row.routine_owner,
			_("Your routine {0} was switched off: the agent {1} is no longer shared with you.").format(
				row.title or row.name, doc.agent_name or doc.name
			),
		)


def notify(user: str, subject: str) -> None:
	"""One line in the person's bell. Best effort."""
	try:
		frappe.get_doc(
			{
				"doctype": "Notification Log",
				"for_user": user,
				"type": "Alert",
				"subject": escape_html(subject[:140]),
			}
		).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(title="Routine notice failed")


def on_user_trash(doc, method=None) -> None:
	"""Delete the framework rows of a User being deleted. A routine with a run in
	progress stops the deletion with a plain sentence (stop the run first)."""
	user = doc.name
	# system context: the person is being deleted, so every row that names them goes.
	# frappe.db.delete skips the Link check on purpose, these rows must not block it.
	routines = frappe.get_all(ROUTINE, filters={"routine_owner": user}, pluck="name")
	if routine_store.run_in_progress(routines):
		frappe.throw(_(routine_store.IN_PROGRESS))
	for routine in routines:
		routine_store.delete_routine(routine, owner=user)
	for routine in frappe.get_all(RUN, filters={"run_user": user}, pluck="routine", distinct=True):
		routine_store.delete_runs(routine, user)
	runs = frappe.get_all(RUN_STEP, filters={"run_as": user}, pluck="name")
	if runs:
		frappe.db.delete(RUN_STEP, {"name": ["in", runs]})
	# the person's name in other owners' share lists: a Link that would block the delete
	frappe.db.delete(
		"Jarvis User Agent Access", {"parenttype": AGENT, "principal_type": "User", "principal": user}
	)
	frappe.db.delete(MEMORY, {"user": user})
	frappe.db.delete(CHANNEL_LINK, {"user": user})
	frappe.db.delete(CHANNEL_LINK_CODE, {"user": user})
	# Their computers: each open one is destroyed at the pool first (after the commit),
	# then the rows go.
	from jarvis.agents import computer

	computer.safely(lambda: computer.release_for_person(user, "the person was deleted"))
	from jarvis.agents import computer_keep

	# Their kept work folders with every agent (the index rows now, the Files in the background).
	computer_keep.purge_safely(person=user)
	frappe.db.delete(COMPUTER_ACTION, {"person": user})
	# Their web searches and page reads (step 1 of the web).
	frappe.db.delete("Jarvis Web Action", {"person": user})
	frappe.db.delete(COMPUTER_SESSION, {"person": user})
	# Their saved logins and the stored passwords (RC23): never kept for anyone else.
	from jarvis.agents import site_logins

	site_logins.delete_for_person(user)
