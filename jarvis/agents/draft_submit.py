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
* the agent's money cap does not apply to a person's own submit; the confirm shows the total
  (``total_line``), using the rules of the money cap (``steps.plan._read_amount``).
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import fmt_money, get_datetime, strip_html

from jarvis._session import impersonate
from jarvis.agents import steps as S

RUN = "Jarvis Routine Run"
MAX_ITEMS = 50
# Submit calls and their questions a person may make in one minute (``api_errors`` limiter).
RATE_SCOPE = "submit_drafts"
RATE_PER_MIN = 20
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
	``steps.plan._read_amount``). Read as the session user (``get_list``): a record they may not
	read, or that is gone, is left out."""
	from jarvis.agents.steps import plan

	by_type: dict[str, list[str]] = {}
	for d in drafts:
		by_type.setdefault(d["doctype"], []).append(d["name"])
	facts: dict[tuple[str, str], dict] = {}
	for doctype, names in by_type.items():
		try:
			meta = frappe.get_meta(doctype)
			fields = ["name", "modified", *[f for f in _FACT_FIELDS if meta.has_field(f)]]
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
			}
	return [{**d, **facts[(d["doctype"], d["name"])]} for d in drafts if (d["doctype"], d["name"]) in facts]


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


def over_limit(user: str) -> bool:
	"""The shared per-person calendar-minute limiter (``api_errors``), under its own scope."""
	from jarvis import api_errors

	return bool(api_errors._over_report_rate_limit(user, RATE_SCOPE, RATE_PER_MIN))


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
	person's and ``frappe.TooManyRequestsError`` past the limit; nothing else is raised."""
	allowed = {(d["doctype"], d["name"]) for d in kept(run, user)}
	if over_limit(user):
		frappe.throw(_(TOO_MANY), frappe.TooManyRequestsError)
	results = []
	with impersonate(user):
		for item in items[:MAX_ITEMS]:
			label = f"{item['doctype']} {item['name']}"
			if (item["doctype"], item["name"]) not in allowed:
				results.append(_result(item, False, _(NOT_FROM_RUN).format(label)))
				continue
			results.append(_submit_one(item, label))
	return results


def _submit_one(item: dict, label: str) -> dict:
	doctype, name = item["doctype"], item["name"]
	savepoint = f"submit_draft_{frappe.generate_hash(length=8)}"
	frappe.db.savepoint(savepoint)
	try:
		if not frappe.db.exists(doctype, name):
			return _result(item, False, _(GONE).format(label))
		# to submit it: the Document is changed below
		doc = frappe.get_doc(doctype, name)
		if doc.docstatus != 0:
			return _result(item, False, _(NOT_DRAFT).format(label))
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
