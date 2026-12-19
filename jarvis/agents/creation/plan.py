"""The routine plan of a setup (M-165): one small recipe per work part the agent PREPARES.

``build`` is deterministic and data-driven: a part with at least one transition the agent may
prepare gets one plan row; the recipe table at the bottom says which steps that row becomes.
Her edits (when, enabled) are kept by row key whenever the plan is built again. Create turns each
row into a real, switched-off routine (``create.make_routines``); until then a plan row is only
words."""

import json

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents.creation import engine

# value -> (label, start_controls settings or None for "only when I ask")
WHEN = {
	"weekdays_0930": ("Weekdays at 9:30", {"repeat": "weekdays", "time": "09:30"}),
	"daily_0900": ("Every day at 9:00", {"repeat": "daily", "time": "09:00"}),
	"weekdays_1700": ("Weekdays at 17:00", {"repeat": "weekdays", "time": "17:00"}),
	"manual": ("Only when I ask", None),
}
DEFAULT_WHEN = "weekdays_0930"
MAX_ROWS = 5
LIST_LIMIT = 20


def when_options() -> list[dict]:
	return [{"value": value, "label": _(label)} for value, (label, _settings) in WHEN.items()]


def build(setup_doc) -> list[dict]:
	"""The plan rows for the setup's included parts, keeping her ``when`` and ``enabled``."""
	kept = {r.get("key"): r for r in load(setup_doc)}
	target = existing_routines(setup_doc)
	rows = []
	for part in engine.included_parts(setup_doc):
		recipe = recipe_for(part)
		if not recipe:
			continue
		old = kept.get(recipe["key"]) or {}
		when = old.get("when") if old.get("when") in WHEN else DEFAULT_WHEN
		row = {
			**recipe,
			"when": when,
			"when_options": when_options(),
			"when_words": _(WHEN[when][0]),
			"enabled": bool(old["enabled"]) if "enabled" in old else True,
		}
		if part.name in target["parts"]:
			# add-to: the target agent already has a routine for this part. Not toggled, not counted.
			row["existing"] = target["agent_name"]
			row["enabled"] = False
		rows.append(row)
	return rows[:MAX_ROWS]


def existing_routines(setup_doc) -> dict:
	"""Add-to mode: ``{agent_name, parts}``, the target agent and the work parts that already have a
	routine on it. Empty when the setup is not adding to an agent."""
	agent = engine._json(setup_doc.answers_json).get("add_to")
	none = {"agent_name": "", "parts": set(), "linked": set()}
	if not agent or frappe.db.get_value("Jarvis User Agent", agent, "owner") != setup_doc.owner_user:
		return none  # not hers: never name it or its work
	link = frappe.qb.DocType("Jarvis User Agent Work Part")
	rows = (
		frappe.qb.from_(link)
		.select(link.work_part, link.routine)
		.where(link.parent == agent)
		.where(link.parenttype == "Jarvis User Agent")
	).run(as_dict=True)
	return {
		"agent_name": frappe.db.get_value("Jarvis User Agent", agent, "agent_name") or agent,
		"parts": {r.work_part for r in rows if r.routine},
		"linked": {r.work_part for r in rows},
	}


def refresh(setup_doc) -> list[dict]:
	"""Build the plan again and keep it on the setup (the caller saves)."""
	rows = build(setup_doc)
	setup_doc.plan_json = json.dumps(rows, default=str)
	return rows


def load(setup_doc) -> list[dict]:
	try:
		rows = json.loads(setup_doc.plan_json or "[]")
	except ValueError:
		return []
	return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def edit(setup_doc, changes: list) -> list[dict]:
	"""Apply her edits (``[{key, when, enabled}]``) to the stored plan; unknown keys are ignored."""
	rows = load(setup_doc) or refresh(setup_doc)
	by_key = {r["key"]: r for r in rows if r.get("key")}
	for item in changes or []:
		row = by_key.get((item or {}).get("key"))
		if not row or row.get("existing"):
			continue
		if item.get("when") is not None:
			if item["when"] not in WHEN:
				frappe.throw(_("Pick one of the times in the list."))
			row["when"] = item["when"]
		if "enabled" in item:
			row["enabled"] = bool(item["enabled"])
	setup_doc.plan_json = json.dumps(rows, default=str)
	return rows


def empty_words(row: dict) -> str:
	"""Why a practice run of this row has nothing to show: it found no record to work on."""
	if row.get("recipe") == "reminder":
		return _("No overdue {0} today, so nothing would be sent.").format(_("Sales Invoice"))
	if row.get("recipe") == "purchase_bill":
		return _("No new supplier bill in Gmail, so no draft {0} would be made.").format(
			_("Purchase Invoice")
		)
	return _("It found nothing to work on today, so nothing would be saved or sent.")


def chat_only(part) -> bool:
	"""True when no step of the part is one the agent may prepare."""
	return not any(t.agent_may == "prepare" for t in part.transitions)


def chat_only_reason(part) -> str:
	if any(t.agent_may == "ask" for t in part.transitions):
		return _("it only tells you and asks, it does not prepare anything")
	return _("you did not let it prepare anything here")


def enabled_apps(rows: list[dict]) -> list[str]:
	"""Every app an enabled plan row needs, once."""
	out: list[str] = []
	for row in rows:
		if row.get("enabled"):
			out += [a for a in row.get("apps") or [] if a not in out]
	return out


def app_connect(app: str) -> dict:
	"""``{app, label, connector}`` for the sign-in button: ``connector`` is the Jarvis Connector
	row the session person signs in against ("" when she has no row for it yet)."""
	from jarvis.agents import agent_apps
	from jarvis.tools.list_connector_actions import _resolve_connectors

	label = agent_apps.labels([app]).get(app) or app
	row = _resolve_connectors(app).get(app)
	return {
		"app": app,
		"label": label if label != app else app.title(),
		"connector": (row or {}).get("name") or "",
	}


def missing_apps(rows: list[dict]) -> list[str]:
	"""Apps of enabled rows that the session person has not connected."""
	needed = enabled_apps(rows)
	if not needed:
		return []
	from jarvis.agents import agent_apps

	ready = {a["key"] for a in agent_apps.connected_apps()}
	return [a for a in needed if a not in ready]


# -- recipes ------------------------------------------------------------------- #
def recipe_for(part) -> dict | None:
	"""One plan row (without ``when``/``enabled``) for a part, or None for a chat-only part."""
	prepared = [t for t in part.transitions if t.agent_may == "prepare"]
	if not prepared:
		return None
	doctype = part.doctype_name
	kind = RECIPE_OF.get(doctype, "digest")
	title, apps = RECIPE_TITLES[kind]
	return {
		"key": part.part_key or frappe.scrub(doctype),
		"title": _(title).format(_(doctype)),
		"work_part": part.name,
		"doctype": doctype,
		"recipe": kind,
		"state": prepared[0].state,
		"apps": list(apps),
	}


def steps_for(row: dict) -> list[dict]:
	"""The routine steps of a plan row (``{step_no, step, params_json, out, label}``)."""
	steps = RECIPE_STEPS[row.get("recipe") or "digest"](row)
	return [
		{
			"step_no": n,
			"step": s["step"],
			"label": s["label"],
			"out": s.get("out") or "",
			"params_json": json.dumps(s["params"]),
		}
		for n, s in enumerate(steps, start=1)
	]


def needs_email(rows: list[dict]) -> bool:
	return any(r.get("enabled") and r.get("recipe") == "reminder" for r in rows)


def _digest_filters(row: dict) -> dict:
	meta = frappe.get_meta(row["doctype"])
	state = row.get("state") or ""
	if meta.has_field("workflow_state") and frappe.db.exists(
		"Workflow", {"document_type": row["doctype"], "is_active": 1}
	):
		return {"workflow_state": state}
	if not meta.is_submittable:
		return {}
	return {"docstatus": 0 if state in ("Draft", "Saved") else 1}


def _digest(row: dict) -> list[dict]:
	meta = frappe.get_meta(row["doctype"])
	extra = [
		f
		for f in ("supplier", "customer", "party", "posting_date", "transaction_date", "grand_total")
		if meta.has_field(f)
	]
	return [
		{
			"step": "erp.list",
			"label": _("Find {0} waiting for you").format(_(row["doctype"])),
			"out": "waiting",
			"params": {
				"doctype": row["doctype"],
				"filters": _digest_filters(row),
				"fields": ["name", *extra[:4]],
				"order_by": "modified desc",
				"limit": LIST_LIMIT,
			},
		},
		{
			"step": "notify.owner",
			"label": _("Tell you what is waiting"),
			"params": {
				"template": _("These {0} records are waiting for you. Open the list to look at them.").format(
					_(row["doctype"])
				),
				"input_from": "waiting",
			},
		},
	]


def _purchase_bill(row: dict) -> list[dict]:
	bill = {
		"type": "object",
		"required": ["subject", "supplier", "bill_no", "bill_date"],
		"properties": {
			"subject": {"type": "string"},
			"supplier": {"type": "string"},
			"bill_no": {"type": "string"},
			"bill_date": {"type": "string"},
		},
	}
	return [
		{
			"step": "app.read",
			"label": _("Read bills in Gmail"),
			"out": "mails",
			"params": {
				"app": "gmail",
				"action": "search_threads",
				"args": {"query": "newer_than:3d has:attachment bill OR invoice"},
				"items": "threads.messages",
				"fields": ["from", "subject", "date", "snippet"],
			},
		},
		{
			"step": "think.json",
			"label": _("Read supplier, bill number and date"),
			"out": "bills",
			"params": {
				"prompt": "Read this mail about a supplier bill. Give the supplier name, the bill number and "
				"the bill date as written. Copy the subject exactly from the input. Leave a value empty when "
				"the mail does not say.",
				"input_from": "mails",
				"for_each": True,
				"output_schema": bill,
				"validators": ["required_fields", "names_and_numbers_from_input"],
			},
		},
		{
			"step": "check.exists",
			"label": _("Skip bills that already have a record"),
			"out": "new_bills",
			"params": {
				"input_from": "bills",
				"doctype": "Purchase Invoice",
				"match_from": {"supplier": "supplier", "bill_no": "bill_no"},
				"when_found": "skip",
			},
		},
		{
			"step": "erp.create_draft",
			"label": _("Prepare a draft {0}").format(_("Purchase Invoice")),
			"params": {
				"doctype": "Purchase Invoice",
				"values_from": "new_bills",
				"fields": ["supplier", "bill_no", "bill_date"],
			},
		},
		{
			"step": "notify.owner",
			"label": _("Tell you the drafts are ready"),
			"params": {"review_drafts": True},
		},
	]


def _reminder(row: dict) -> list[dict]:
	schema = {
		"type": "object",
		"required": ["name", "customer", "contact_email", "outstanding_amount", "subject", "body"],
		"properties": {
			"name": {"type": "string"},
			"customer": {"type": "string"},
			"contact_email": {"type": "string"},
			"outstanding_amount": {"type": "number"},
			"subject": {"type": "string"},
			"body": {"type": "string"},
		},
	}
	return [
		{
			"step": "erp.list",
			"label": _("Find overdue {0}").format(_("Sales Invoice")),
			"out": "invoices",
			"params": {
				"doctype": "Sales Invoice",
				"filters": {"status": "Overdue", "docstatus": 1},
				"fields": ["name", "customer", "contact_email", "outstanding_amount", "due_date"],
				"order_by": "due_date asc",
				"limit": LIST_LIMIT,
			},
		},
		{
			"step": "think.json",
			"label": _("Write a reminder for each one"),
			"out": "mails",
			"params": {
				"prompt": "Write a short, polite payment reminder about this overdue invoice. Name the invoice "
				"and the amount due. Do not threaten and do not promise a discount or a new due date. Copy "
				"name, customer, contact_email and outstanding_amount exactly from the input.",
				"input_from": "invoices",
				"for_each": True,
				"output_schema": schema,
				"validators": [
					"required_fields",
					"names_and_numbers_from_input",
					"no_price_promises",
					"max_length:1500",
				],
			},
		},
		{
			"step": "erp.send_email",
			"label": _("Email each reminder"),
			"params": {
				"input_from": "mails",
				"to_from": "contact_email",
				"subject_from": "subject",
				"body_from": "body",
				"doctype": "Sales Invoice",
				"name_from": "name",
			},
		},
	]


# kind -> (title format with the DocType, apps the recipe needs)
RECIPE_TITLES = {
	"purchase_bill": ("Prepare {0} drafts", ("gmail",)),
	"reminder": ("Send {0} payment reminders", ()),
	"digest": ("Check {0} waiting for you", ()),
}
RECIPE_OF = {"Purchase Invoice": "purchase_bill", "Sales Invoice": "reminder"}
RECIPE_STEPS = {"purchase_bill": _purchase_bill, "reminder": _reminder, "digest": _digest}
