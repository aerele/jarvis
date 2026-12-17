"""Progress of an approved skill run ("Approve all") for the chat's approval card.

``approve_and_run`` confirms step 1 and opens the run; the plan's other covered writes then
run uncarded inside the continuation turn (``jarvis.api._run_tool``, the ``skill_autorun``
branch). The card has no per-step data of its own, so that branch calls ``publish`` before and
after each write, and the owner's page gets one realtime event per change:

    {kind: "approve_all:step", conversation_id, token, k, n, label, state}

``token`` is the approved card, ``k`` the step now running (1 = the first step after the one
approved by the click), ``n`` how many steps the card said "Approve all" covers (0 when it did
not say), ``label`` a fixed plain phrase built from the tool and the doctype (never the
agent's own words) and ``state`` one of ``running`` / ``done`` / ``failed``.

The run's token, n and the count so far live in one cache key. A lost key only silences the
events: the card then shows "Running" until the turn ends.
"""

import frappe
from frappe.utils import cint

EVENT_KIND = "approve_all:step"
RUNNING, DONE, FAILED = "running", "done", "failed"
_TTL_S = 3600
_MAX_STEPS = 50

# What each covered write is called. Anything else reads as its id in words.
_VERBS = {
	"create_doc": "Create",
	"create_docs": "Create",
	"update_doc": "Update",
	"submit_doc": "Submit",
	"cancel_doc": "Cancel",
	"delete_doc": "Delete",
	"amend_doc": "Amend",
}
_PLAIN = {
	"send_email": "Send an email",
	"add_comment": "Add a comment",
	"update_comment": "Change a comment",
	"add_tag": "Add a tag",
	"remove_tag": "Remove a tag",
	"assign_to": "Assign to someone",
	"unassign_from": "Take someone off",
	"attach_to_doc": "Attach a file",
	"share_doc": "Share a record",
	"apply_workflow_action": "Apply a workflow action",
	"run_import": "Import records",
	"run_method": "Run a method",
	"schedule_run": "Schedule a run",
}


def _key(conversation: str) -> str:
	return f"jarvis:approve_run:{conversation}"


def begin(conversation: str | None, token: str | None, steps) -> None:
	"""A run just opened on ``conversation``: remember its card and how many steps the card
	covers. Never raises (progress is a nicety; the run must open without it)."""
	if not conversation or not token:
		return
	try:
		n = max(0, min(cint(steps), _MAX_STEPS))
		frappe.cache().set_value(_key(conversation), {"token": token, "n": n, "k": 0}, expires_in_sec=_TTL_S)
	except Exception:
		pass


def end(conversation: str | None) -> None:
	"""The run is over: forget it. Never raises."""
	if not conversation:
		return
	try:
		frappe.cache().delete_value(_key(conversation))
	except Exception:
		pass


def label_of(tool: str, args) -> str:
	"""A fixed plain phrase for one write: "Create Sales Invoice", "Send an email". The doctype
	is used only when it is a real one; the agent's own text never reaches the label."""
	tool = str(tool or "").removeprefix("jarvis__")
	if tool in _PLAIN:
		return _PLAIN[tool]
	doctype = args.get("doctype") if isinstance(args, dict) else None
	if tool in _VERBS:
		if isinstance(doctype, str) and doctype and frappe.db.exists("DocType", doctype):
			return f"{_VERBS[tool]} {doctype}"
		return f"{_VERBS[tool]} a record"
	words = tool.replace("_", " ").strip()
	return words[:1].upper() + words[1:] if words else "Next step"


def publish(conversation: str | None, owner: str | None, tool: str, args, state: str) -> None:
	"""Tell ``owner``'s page that a step of the open run is ``state``. ``running`` moves ``k``
	on by one. Silent when no run was begun here, and never raises."""
	if not conversation or not owner:
		return
	try:
		run = frappe.cache().get_value(_key(conversation), expires=True)
		if not isinstance(run, dict) or not run.get("token"):
			return
		if state == RUNNING:
			run["k"] = cint(run.get("k")) + 1
			frappe.cache().set_value(_key(conversation), run, expires_in_sec=_TTL_S)
		from jarvis.chat.events import publish_to_user

		publish_to_user(
			owner,
			{
				"kind": EVENT_KIND,
				"conversation_id": conversation,
				"token": run["token"],
				"k": cint(run.get("k")),
				"n": cint(run.get("n")),
				"label": label_of(tool, args),
				"state": state,
			},
		)
	except Exception:
		pass
