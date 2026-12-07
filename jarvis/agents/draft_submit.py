"""STEP-3 (M-122): the person submits the drafts a routine made. The routine never does.

One place for what the run view (``api_routines.submit_run_drafts``) and the Telegram buttons
(``telegram_drafts``) both do, so the rules cannot drift:

* only a record in the run's own kept drafts (``steps.DRAFTS_KEY``) can be named, and only the
  person the run belongs to may name it; a doctype or name from a client is never trusted;
* each record is read and submitted AS THAT PERSON (their own ``submit`` right, checked with
  ``frappe.has_permission`` and again by Frappe's own save), and only while it is still a draft
  (``docstatus`` 0) and unchanged since the person was shown it (``modified``);
* one savepoint per record: a record that fails is undone alone, the others stay, and every
  record gets one plain sentence;
* a record of a doctype with an active Workflow is never submitted from here (the same rule as
  the ``submit_doc`` tool: it would jump the approval); the person gets Open only;
* a kept draft carries the ``creation`` time of the record, so a name that is reused later by
  another record is never taken for this run's draft; a run without it (older) gets Open only;
* the web run view and Telegram follow the same switches: the agent on, the person's access to it
  and the site's pause (M-122, F3 of the review: the "safer default" pick);
* one durable ``Jarvis Agent Write`` row per submitted record (``approval`` provenance, the person
  as actor, the run as provenance name), so Activity shows it whatever the channel;
* the agent's money cap does not apply to a person's own submit; the confirm shows the total
  (``total_line``), using the rules of the money cap (``steps.plan._read_amount``).
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import fmt_money, get_datetime, strip_html

from jarvis._session import impersonate
from jarvis.agents import steps as S

RUN = "Jarvis Routine Run"
ROUTINE = "Jarvis Routine"
MAX_ITEMS = 50
# Records a person may submit in one minute (``api_errors`` limiter: a call costs its records,
# a Telegram question costs 1).
RATE_SCOPE = "submit_drafts"
RATE_PER_MIN = 50
MAX_WHY = 200
# Read for the total only: the money fields the cap reads (``steps.plan.MONEY_FIELDS``) with
# their company-currency twins, the record's own currency and its company.
_FACT_FIELDS = (
	"grand_total",
	"base_grand_total",
	"paid_amount",
	"base_paid_amount",
	"currency",
	"paid_from_account_currency",
	"company",
)

NOT_YOURS = "You can only open your own runs."
TOO_MANY = "You submitted a lot just now. Wait a minute and try again."
NOTHING_TO_SUBMIT = "Nothing to submit: none of the drafts of this run is left."
NO_ITEMS = "Choose at least one draft."
NOT_FROM_RUN = "{0} was not made by this run, so it was not submitted."
GONE = "{0} does not exist any more."
NOT_DRAFT = "{0} is not a draft any more, so it was not submitted."
CHANGED = "{0} was changed after you saw it. Open it, check it and submit it there."
NO_RIGHT = "You may not submit {0}."
FAILED = "{0} was not submitted: {1}"
FAILED_PLAIN = "{0} was not submitted. Open it in Jarvis to see why."
SUBMITTED = "Submitted {0}."
RELOAD = "{0} has no saved time to compare. Reload the run and try again."
WORKFLOW = "{0} goes through an approval workflow. Open it to move it on."
OPEN_ONLY = "{0} cannot be submitted from here. Open it and submit it there."
AGENT_OFF = "This agent is off, or you may not use it now. Nothing was submitted."
AUDIT_TOOL = "submit_doc"


# --- what a run kept ---------------------------------------------------------------------


def kept(run: str, user: str) -> list[dict]:
	"""The drafts ``run`` kept, ``[{doctype, name}]`` (as stored). Raises
	``frappe.PermissionError`` unless ``user`` is the run's person."""
	# system context: the run row of the person the caller says it is (checked just below)
	row = frappe.db.get_value(RUN, run, ["run_user", "state_json"], as_dict=True) if run else None
	if not row or row.run_user != user:
		frappe.throw(_(NOT_YOURS), frappe.PermissionError)
	state = frappe.parse_json(row.state_json) if row.state_json else {}
	drafts = state.get(S.DRAFTS_KEY) if isinstance(state, dict) else None
	return [d for d in drafts or [] if isinstance(d, dict) and d.get("doctype") and d.get("name")]


def current(run: str, user: str) -> list[dict]:
	"""The drafts of ``run`` that are still drafts and that the SESSION user may read, with their
	facts (``with_facts``), at most ``MAX_ITEMS``. The session user must be ``user`` (the caller
	switches with ``impersonate``). Raises ``frappe.PermissionError`` unless ``user`` is the run's
	person."""
	from jarvis.agents.steps import flow

	drafts = kept(run, user)
	return with_facts(flow.review_drafts(frappe._dict(state={S.DRAFTS_KEY: drafts})))[:MAX_ITEMS]


def with_facts(drafts: list[dict]) -> list[dict]:
	"""Each draft with the facts the person needs to act on it: ``modified`` (the stamp the
	submit compares), ``total`` and ``currency`` (None when the amount cannot be told, see
	``steps.plan._read_amount``), ``workflow`` (the doctype has an active Workflow) and
	``can_submit`` (False for a workflow doctype, and for a draft kept without its ``creation``:
	Open only). Read as the session user (``get_list``): a record they may not read, or that is
	gone, or whose ``creation`` is not the one the run kept (the name was reused), is left out."""
	from jarvis.agents.steps import plan

	by_type: dict[str, list[str]] = {}
	for d in drafts:
		by_type.setdefault(d["doctype"], []).append(d["name"])
	facts: dict[tuple[str, str], dict] = {}
	for doctype, names in by_type.items():
		try:
			meta = frappe.get_meta(doctype)
			fields = ["name", "modified", "creation", *[f for f in _FACT_FIELDS if meta.has_field(f)]]
			rows = frappe.get_list(doctype, filters={"name": ["in", names]}, fields=fields, limit=len(names))
		except frappe.PermissionError:
			frappe.clear_last_message()
			continue
		for row in rows:
			amount, currency = plan._read_amount(frappe._dict(row, meta=meta))
			# the cap's own rule: a record type with a total, or a submittable one with any
			# Currency field (Journal Entry, Stock Entry: its amount is not known, never 0)
			priced = plan._has_money(doctype)
			facts[(doctype, row.name)] = {
				"modified": str(row.modified),
				"total": amount,
				"currency": currency,
				"priced": priced,
				"workflow": has_workflow(doctype),
				"created": _stamp(row.creation),
			}
	out = []
	for d in drafts:
		fact = facts.get((d["doctype"], d["name"]))
		if fact is None or (d.get("creation") and _stamp(d["creation"]) != fact["created"]):
			continue
		shown = {k: v for k, v in fact.items() if k != "created"}
		shown["can_submit"] = bool(d.get("creation")) and not fact["workflow"]
		out.append({**{k: v for k, v in d.items() if k != "creation"}, **shown})
	return out


def has_workflow(doctype: str) -> bool:
	"""The doctype has an active Workflow: a record of it moves through its approval steps and
	is never submitted directly (the rule of the ``submit_doc`` tool, ``get_workflow_name``)."""
	return bool(get_workflow_name(doctype))


def total_line(drafts: list[dict]) -> str:
	"""One sentence with the money in ``drafts`` (from ``with_facts``): ``Total: 4,500.00 INR.``,
	one amount per currency. A draft whose amount cannot be told is named, never added as 0.
	``""`` when no draft carries money (a ToDo)."""
	sums: dict[str, float] = {}
	unknown = 0
	for d in drafts:
		if not d.get("priced"):
			continue
		if d.get("total") is None:
			unknown += 1
		else:
			sums[d.get("currency") or ""] = sums.get(d.get("currency") or "", 0.0) + d["total"]
	if not sums and not unknown:
		return ""
	if not sums:
		return _("Total: not known.")
	shown = " and ".join(fmt_money(v, currency=c or None) for c, v in sums.items())
	if unknown:
		return _("Total: {0}, not counting {1} with an amount that is not known.").format(shown, unknown)
	return _("Total: {0}.").format(shown)


# --- submitting --------------------------------------------------------------------------


def over_limit(user: str, cost: int = 1) -> bool:
	"""The shared per-person calendar-minute limiter (``api_errors``), under its own scope:
	``cost`` is the number of records about to be submitted (1 for a question)."""
	from jarvis import api_errors

	return bool(api_errors._over_report_rate_limit(user, RATE_SCOPE, RATE_PER_MIN, cost=max(cost, 1)))


def switch_refusal(run: str, user: str) -> str | None:
	"""A sentence unless the person may submit through this run's agent now: the agent is on,
	the person may still use it and the site's "Pause all agents" is off. Read fresh. The web
	run view and Telegram both stop here (F3: the owner's pick is the safer default)."""
	from jarvis.agents import access
	from jarvis.chat import user_agents

	agent = _agent_of(run)
	if not agent or not access.may_use(agent, user):
		return _(AGENT_OFF)
	if user_agents.is_paused():
		return _(user_agents.PAUSED_SENTENCE)
	return None


def _agent_of(run: str) -> str | None:
	# system context: the run's routine and its agent, read by name
	routine = frappe.db.get_value(RUN, run, "routine") if run else None
	return frappe.db.get_value(ROUTINE, routine, "agent") if routine else None


def clean_items(items) -> list[dict]:
	"""``[{doctype, name, modified}]`` from what a client sent (a list or its JSON text): text
	values only, at most ``MAX_ITEMS``. Anything else raises ``frappe.ValidationError``."""
	if isinstance(items, str):
		try:
			items = frappe.parse_json(items)
		except Exception:
			items = None
	if not isinstance(items, list) or not items:
		frappe.throw(_(NO_ITEMS))
	out = []
	for item in items[:MAX_ITEMS]:
		if not isinstance(item, dict) or not all(isinstance(item.get(k), str) for k in ("doctype", "name")):
			frappe.throw(_(NO_ITEMS))
		modified = item.get("modified")
		out.append(
			{
				"doctype": item["doctype"],
				"name": item["name"],
				"modified": modified if isinstance(modified, str) else "",
			}
		)
	return out


def submit(run: str, items: list[dict], user: str) -> list[dict]:
	"""Submit ``items`` (``clean_items``) of ``run`` as ``user``: one ``{doctype, name, ok,
	message}`` each, in order. Raises ``frappe.PermissionError`` for a run that is not the
	person's or while the agent is off, the person has lost it or the site is paused
	(``switch_refusal``) and ``frappe.TooManyRequestsError`` past the limit (a call costs its
	records); nothing else is raised."""
	allowed = {(d["doctype"], d["name"]): d.get("creation") for d in kept(run, user)}
	if sentence := switch_refusal(run, user):
		frappe.throw(sentence, frappe.PermissionError)
	items = items[:MAX_ITEMS]
	if over_limit(user, len(items)):
		frappe.throw(_(TOO_MANY), frappe.TooManyRequestsError)
	agent = _agent_of(run)
	results = []
	with impersonate(user):
		for item in items:
			label = f"{item['doctype']} {item['name']}"
			key = (item["doctype"], item["name"])
			if key not in allowed:
				results.append(_result(item, False, _(NOT_FROM_RUN).format(label)))
				continue
			result = _submit_one(item, label, allowed[key])
			if result["ok"]:
				_audit(agent, user, run, item)
			results.append(result)
	return results


def _audit(agent: str | None, user: str, run: str, item: dict) -> None:
	"""One durable row per submitted record, the kind the person's own confirm of an agent
	change leaves (``agent_audit``): the person is the actor, the agent and the run are named,
	``approval`` provenance (a person looked at it and submitted it; Activity shows "Submitted"
	with the person as the approver). Best-effort: never raises, never commits."""
	from jarvis import agent_audit

	agent_audit.record_write(
		actor=user,
		tool=AUDIT_TOOL,
		args={"doctype": item["doctype"], "name": item["name"]},
		result=None,
		outcome="applied",
		provenance="approval",
		provenance_name=run,
		agent=agent,
	)


def _submit_one(item: dict, label: str, creation=None) -> dict:
	"""``creation``: the record's creation time as the run kept it (None: an older run)."""
	doctype, name = item["doctype"], item["name"]
	savepoint = f"submit_draft_{frappe.generate_hash(length=8)}"
	frappe.db.savepoint(savepoint)
	try:
		if not frappe.db.exists(doctype, name):
			return _result(item, False, _(GONE).format(label))
		# to submit it: the Document is changed below
		doc = frappe.get_doc(doctype, name)
		if not creation:
			return _result(item, False, _(OPEN_ONLY).format(label))
		if _stamp(doc.creation) != _stamp(creation):
			return _result(item, False, _(NOT_FROM_RUN).format(label))
		if doc.docstatus != 0:
			return _result(item, False, _(NOT_DRAFT).format(label))
		if has_workflow(doctype):
			return _result(item, False, _(WORKFLOW).format(label))
		if not item.get("modified"):
			return _result(item, False, _(RELOAD).format(label))
		if _stamp(doc.modified) != _stamp(item["modified"]):
			return _result(item, False, _(CHANGED).format(label))
		if not _may_submit(doc):
			return _result(item, False, _(NO_RIGHT).format(label))
		doc.submit()
		return _result(item, True, _(SUBMITTED).format(label))
	except frappe.PermissionError:
		frappe.db.rollback(save_point=savepoint)
		return _result(item, False, _(NO_RIGHT).format(label))
	except (frappe.ValidationError, frappe.DoesNotExistError) as exc:
		frappe.db.rollback(save_point=savepoint)
		why = _plain(exc)
		return _result(item, False, _(FAILED).format(label, why) if why else _(FAILED_PLAIN).format(label))
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		frappe.log_error(title="jarvis.draft_submit.failed", message=frappe.get_traceback())
		return _result(item, False, _(FAILED_PLAIN).format(label))
	finally:
		frappe.clear_messages()


def _may_submit(doc) -> bool:
	"""The session user's own ``submit`` right on this record (roles and User Permissions)."""
	return bool(frappe.has_permission(doc.doctype, "submit", doc=doc))


def _result(item: dict, ok: bool, message: str) -> dict:
	return {"doctype": item["doctype"], "name": item["name"], "ok": ok, "message": message}


def _stamp(value) -> str:
	try:
		return str(get_datetime(value))
	except Exception:
		return str(value)


def _plain(exc: Exception) -> str:
	return " ".join(strip_html(str(exc) or "").split())[:MAX_WHY]
