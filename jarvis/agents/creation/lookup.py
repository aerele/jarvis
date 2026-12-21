"""B3 of the agent creation flow: what the person's own records say about her work.

Everything here is read AS the person (``frappe.get_list``, permission checked), so a
DocType or a colleague she cannot open never shows up. The one exception is the Workflow
setup read through ``flows.read_flow`` (System Manager data). ``build_profile`` stores the
result on her private ``Jarvis Work Profile`` row; "Look again" calls it a second time.
"""

from __future__ import annotations

import json
from collections import Counter

import frappe
from frappe import _
from frappe.utils import add_days, add_to_date, get_datetime, now_datetime

PROFILE = "Jarvis Work Profile"
ACCOUNTS_DEFAULTS = (
	"Purchase Invoice",
	"Sales Invoice",
	"Payment Entry",
	"Journal Entry",
	"Bank Transaction",
)
# DocTypes a role usually works on. Only a starting list: each one still needs her read right.
ROLE_DOCTYPES = {
	"Accounts User": ACCOUNTS_DEFAULTS,
	"Accounts Manager": ACCOUNTS_DEFAULTS,
	"Sales User": ("Sales Order", "Sales Invoice", "Quotation", "Delivery Note", "Payment Entry"),
	"Sales Manager": ("Sales Order", "Sales Invoice", "Quotation", "Delivery Note"),
	"Purchase User": ("Purchase Order", "Purchase Receipt", "Purchase Invoice", "Supplier Quotation"),
	"Purchase Manager": ("Purchase Order", "Purchase Receipt", "Purchase Invoice", "Supplier Quotation"),
	"Stock User": ("Delivery Note", "Purchase Receipt", "Stock Entry"),
	"Stock Manager": ("Delivery Note", "Purchase Receipt", "Stock Entry"),
	"Projects User": ("Task", "Timesheet", "Project"),
	"Projects Manager": ("Task", "Timesheet", "Project"),
	"Support Team": ("Issue",),
}
PARTY_FIELDS = ("supplier", "customer", "party")
MANAGER_LEVELS = 3
# One window of her own records is read for the weekday/hour spread; more adds no signal.
RECORD_CAP = 1000
APPROVAL_WORDS = ("approv", "authori", "sanction")


def candidate_doctypes(user: str, template_doctypes: list[str]) -> list[str]:
	"""Template DocTypes, the DocTypes her roles work on, and the accounts defaults that she
	may read, unique, in order."""
	roles = frappe.get_roles(user)
	from_roles = [dt for role, dts in ROLE_DOCTYPES.items() if role in roles for dt in dts]
	seen: list[str] = []
	for dt in [*template_doctypes, *from_roles, *ACCOUNTS_DEFAULTS]:
		if (
			dt not in seen
			and frappe.db.exists("DocType", dt)
			and frappe.has_permission(dt, "read", user=user)
		):
			seen.append(dt)
	return seen


WINDOW_DAYS = 90


def activity(user: str, doctypes: list[str], days: int = WINDOW_DAYS) -> dict:
	"""Per DocType she may read: what she made and changed in the window, and how it looks."""
	since = add_days(now_datetime(), -days)
	result: dict = {"days": days, "doctypes": {}, "skipped": []}
	stamps: list = []
	for dt in doctypes:
		if not frappe.db.exists("DocType", dt) or not frappe.has_permission(dt, "read", user=user):
			result["skipped"].append(dt)
			continue
		result["doctypes"][dt] = _activity_one(dt, user, since, stamps)
	time_since = add_days(now_datetime(), -_trail_days(days))
	trail = [at for at in stamps if at >= time_since] + _own_log_stamps(user, time_since)
	result["time"] = {**active_time(trail), "days": _trail_days(days)}
	return result


SLOT_MINUTES = 15
# Her own trail in Frappe's logs: reports, lists and pages opened (Route History; a form open is
# not logged there), saves (Version), exports and prints (Access Log), logins (Activity Log).
# Read in system context (these DocTypes are System Manager only), always filtered to her rows.
LOG_SOURCES = (
	("Route History", "user"),
	("Version", "owner"),
	("Access Log", "user"),
	("Activity Log", "user"),
)
LOG_CAP = 20000


def _trail_days(days: int) -> int:
	"""The window, cut to how long the site keeps page visits (Log Settings), so days whose
	visits were already cleared do not pull the average down."""
	kept = frappe.db.get_value("Logs To Clear", {"ref_doctype": "Route History"}, "days")
	return min(days, int(kept)) if kept else days


def _own_log_stamps(user: str, since) -> list:
	stamps: list = []
	for dt, who in LOG_SOURCES:
		if frappe.db.exists("DocType", dt):
			stamps += frappe.get_all(
				dt,
				filters=[[who, "=", user], ["creation", ">=", since]],
				pluck="creation",
				limit_page_length=LOG_CAP,
			)
	return stamps


def active_time(stamps: list) -> dict:
	"""Rough time she spends in the ERP: every 15-minute slot with at least one action counts
	as 15 minutes; the total is averaged over the days she did anything."""
	slots: set = set()
	for stamp in stamps:
		at = get_datetime(stamp)
		slots.add((at.date(), at.hour, at.minute // SLOT_MINUTES))
	active_days = len({slot[0] for slot in slots})
	if not active_days:
		return {"active_days": 0, "minutes_per_day": 0}
	return {"active_days": active_days, "minutes_per_day": round(len(slots) * SLOT_MINUTES / active_days)}


def _activity_one(dt: str, user: str, since, stamps: list) -> dict:
	meta = frappe.get_meta(dt)
	made = [["owner", "=", user], ["creation", ">=", since]]
	changed = [["modified_by", "=", user], ["owner", "!=", user], ["modified", ">=", since]]
	out = {
		"made": _count(dt, made),
		"changed": _count(dt, changed),
		"by_docstatus": _group(dt, made, "docstatus") if meta.is_submittable else {},
		"by_workflow_state": _group(dt, made, "workflow_state") if meta.has_field("workflow_state") else {},
		"top_parties": {},
		"weekday": [0] * 7,
		"hour": [0] * 24,
		"recent": [],
	}
	for field in PARTY_FIELDS:
		if meta.has_field(field):
			out["top_parties"] = _group(dt, made, field, top=5)
			break
	# Her newest records (as her): the spread is computed from them and the last 3 names feed the dry run.
	rows = frappe.get_list(
		dt,
		filters=made,
		fields=["name", "creation"],
		order_by="creation desc",
		limit_page_length=RECORD_CAP,
	)
	for row in rows:
		created = get_datetime(row.creation)
		stamps.append(created)
		out["weekday"][created.weekday()] += 1
		out["hour"][created.hour] += 1
	out["recent"] = [row.name for row in rows[:3]]
	return out


def _count(dt: str, filters: list) -> int:
	"""One permission-checked ``count(name)`` query."""
	rows = frappe.get_list(dt, filters=filters, fields=[{"COUNT": "name", "as": "n"}])
	return int(rows[0].n) if rows else 0


def _group(dt: str, filters: list, field: str, top: int | None = None) -> dict:
	"""``{value: count}`` of her records grouped by one field, biggest first."""
	rows = frappe.get_list(
		dt,
		filters=filters,
		fields=[field, {"COUNT": "name", "as": "n"}],
		group_by=field,
		order_by="n desc",
		limit_page_length=top or 0,
	)
	return {str(row.get(field)): int(row.n) for row in rows if row.get(field) not in (None, "")}


def org(user: str, doctypes: list[str]) -> dict:
	"""Who she is, who she reports to, who reports to her, and who approves her DocTypes."""
	result: dict = {"employee": None, "managers": [], "reports": {"count": 0, "names": []}, "approvers": {}}
	me = _employee_of(user)
	if me:
		result["employee"] = me
		result["managers"] = _manager_chain(me)
		result["reports"] = _direct_reports(me.name)
	department = me.department if me else None
	for dt in doctypes:
		result["approvers"][dt] = _approvers(dt, department)
	return result


def _employee_of(user: str):
	"""Her Employee row, read as her. No read right on Employee = none: the builder asks her."""
	if not frappe.has_permission("Employee", "read", user=user):
		return None
	rows = frappe.get_list(
		"Employee",
		filters={"user_id": user},
		fields=["name", "employee_name", "designation", "department", "branch", "company", "reports_to"],
		limit_page_length=1,
	)
	return rows[0] if rows else None


def _manager_chain(me) -> list[dict]:
	"""Up to three levels of ``reports_to``; a manager she may not read is only a role word."""
	chain: list[dict] = []
	seen = {me.name}
	nxt = me.reports_to
	for _level in range(MANAGER_LEVELS):
		if not nxt or nxt in seen:
			break
		seen.add(nxt)
		rows = frappe.get_list(
			"Employee",
			filters={"name": nxt},
			fields=["name", "employee_name", "designation", "reports_to"],
			limit_page_length=1,
		)
		if not rows:
			chain.append({"role_words": _("your manager")})
			break
		chain.append(
			{"name": rows[0].employee_name, "designation": rows[0].designation, "employee": rows[0].name}
		)
		nxt = rows[0].reports_to
	return chain


def _direct_reports(employee: str) -> dict:
	rows = frappe.get_list(
		"Employee",
		filters={"reports_to": employee},
		fields=["employee_name"],
		limit_page_length=50,
	)
	return {"count": len(rows), "names": [r.employee_name for r in rows]}


def _approvers(dt: str, department: str | None) -> dict:
	"""Approval roles/users for one DocType from three sources; roles are never expanded to users."""
	return {
		"workflow": _workflow_approvers(dt),
		"authorization_rules": _authorization_rules(dt),
		"department": _department_approvers(department) if department else [],
	}


def _workflow_approvers(dt: str) -> list[str]:
	"""Roles allowed on a Workflow transition that leads into an approval-like state."""
	from jarvis.agents.creation import flows

	flow = flows.read_flow(dt)
	roles: list[str] = []
	for tr in flow.get("transitions") or []:
		text = f"{tr.get('next_state') or ''} {tr.get('action') or ''}".lower()
		role = tr.get("allowed")
		if role and any(word in text for word in APPROVAL_WORDS) and role not in roles:
			roles.append(role)
	return roles


def _authorization_rules(dt: str) -> dict:
	if not frappe.has_permission("Authorization Rule", "read"):
		return {"rules": [], "note": _("You cannot read approval rules.")}
	rows = frappe.get_list(
		"Authorization Rule",
		filters={"transaction": dt},
		fields=["based_on", "value", "approving_role", "approving_user"],
		limit_page_length=50,
	)
	return {"rules": [dict(r) for r in rows], "note": ""}


def _department_approvers(department: str) -> list[str]:
	"""HRMS only: the approver users of her department, when she may read them."""
	if not frappe.db.exists("DocType", "Department Approver"):
		return []
	rows = frappe.get_list(
		"Department Approver",
		filters={"parent": department, "parentfield": "expense_approvers"},
		fields=["approver"],
		limit_page_length=20,
		parent_doctype="Department",
	)
	return [r.approver for r in rows if r.approver]


STALE_MINUTES = 10


def refresh_if_stale(user: str) -> bool:
	"""Look again when her stored profile is older than ``STALE_MINUTES`` or her roles changed after
	it was built (the profile of a person set up an hour ago still says "no records, no rights").
	No profile yet means nothing to refresh: step 1 builds it. Returns whether it looked again."""
	row = frappe.db.get_value(PROFILE, {"user": user}, ["looked_up_at", "activity_json"], as_dict=True)
	if not row or frappe.session.user != user:
		return False
	built = get_datetime(row.looked_up_at) if row.looked_up_at else None
	if (
		built
		and built > add_to_date(now_datetime(), minutes=-STALE_MINUTES)
		and not _roles_changed_since(user, built)
	):
		return False
	known = list(json.loads(row.activity_json or "{}").get("doctypes") or {})
	build_profile(user, list(dict.fromkeys([*known, *candidate_doctypes(user, [])])))
	return True


def _roles_changed_since(user: str, since) -> bool:
	"""Her User was saved after ``since`` (its ``Has Role`` rows carry that save time)."""
	return bool(
		frappe.db.exists("Has Role", {"parent": user, "parenttype": "User", "modified": [">", since]})
	)


def build_profile(user: str, doctypes: list[str]) -> str:
	"""Run both lookups as ``user`` and keep one Jarvis Work Profile row per person."""
	if frappe.session.user != user:
		frappe.throw(
			_("A work profile can only be built by the person it describes."), frappe.PermissionError
		)
	acts = activity(user, doctypes)
	people = org(user, doctypes)
	values = {
		"org_json": json.dumps(people, default=str),
		"activity_json": json.dumps(acts, default=str),
		"looked_up_at": now_datetime(),
		"employee": (people["employee"] or {}).get("name") if people["employee"] else None,
	}
	name = frappe.db.get_value(PROFILE, {"user": user})
	doc = frappe.get_doc(PROFILE, name) if name else frappe.get_doc({"doctype": PROFILE, "user": user})
	doc.update(values)
	# Her own row, user asserted above; the DocType grants no role, only the person_only hook.
	doc.flags.ignore_permissions = True
	doc.save() if name else doc.insert()
	return doc.name
