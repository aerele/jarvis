"""Tool registry + dispatch.

Tool modules live as siblings in jarvis.tools.<name>; the function
in each module is named the same as the file. Adding a new tool is
a two-step change: drop the module in, list the name in
``_TOOL_NAMES``. No additional import line needed here.

Previous shape: 11 explicit ``from jarvis.tools.<name> import <name>``
lines + an 11-entry dict literal. The repetition was a 2026-06-16
punch-list item. Now: one tuple of names, one comprehension that
walks ``importlib.import_module``. Each module is imported once at
registry-load time (Python caches it), so dispatch keeps the same
O(1) lookup behaviour.
"""

from __future__ import annotations

import importlib
import inspect
from collections.abc import Callable

import frappe

from jarvis.exceptions import InvalidArgumentError, PermissionDeniedError, ToolNotFoundError
from jarvis.tools import _agent_mail, _own_records
from jarvis.tools._doctype_name import canonical_doctype
from jarvis.tools._write_risk import guard_scope

_TOOL_NAMES: tuple[str, ...] = (
	"get_schema",
	# Live, permission-fenced index of the site's customizations (custom
	# apps/doctypes, custom fields on core doctypes, workflows, reports).
	"describe_customizations",
	"get_doc",
	"get_list",
	# The calling user's own roles + record-level User Permission restrictions,
	# in one bounded call — the deep-detail answer to "what can I do here" (the
	# bracket already carries roles for the one-line answer). Read-only, self-scoped.
	"get_my_access",
	# Creation context assembler: field map (mandatory/auto/readonly) + the
	# existing records most similar to the one being created, so the agent
	# decides field values from real examples instead of interrogating the
	# user. Read-only; picks no values. See jarvis-persona AGENTS.md.
	"get_creation_context",
	# Link-resolution for the create flow: which referenced records exist,
	# which have near-matches to reuse, which are missing (feed create_doc(docs=[...])).
	"resolve_links",
	"run_report",
	# Read-only Python over permissioned reads (get_list / get_doc / run_report as the
	# chat user) for totals, rankings and cross-checks in ONE call; only the small
	# shaped result comes back. Never gated: nothing it runs can write (a savepoint
	# always rolled back, write statements refused). See _compute_sandbox.py.
	"compute",
	"get_report_filters",
	"run_method",
	"query",
	"update_doc",
	# One record, or ``docs=[...]``: a batch, atomic create for a doc's missing
	# dependencies (one gated card).
	"create_doc",
	"preview_doc",
	"preview_landed_cost_voucher",
	# Read-only: static-check a Server Script / Script Report body against the
	# safe_exec sandbox (imports, get_all/db.sql, RestrictedPython compile) before
	# staging its create. See the frappe-scripting skill.
	"validate_script",
	# CSV / file import: preview_import (read-only) shows what a raw file load would
	# produce; run_import (gated) stages a Frappe Data Import and starts it. For data
	# that needs any processing first, create_doc(docs=[...]) stays the path - import
	# is only for loading a file AS-IS.
	"preview_import",
	"run_import",
	"submit_doc",
	"cancel_doc",
	"delete_doc",
	"amend_doc",
	# Workflow (state-machine) support: read the actions the current user may
	# take on a doc, then apply one. apply_workflow_action is gated in api.py;
	# submit_doc/cancel_doc refuse workflow-governed doctypes and point here.
	"get_workflow_transitions",
	"apply_workflow_action",
	# Tier 1 artifact producers: hand the agent a file/URL the customer
	# can act on, instead of a wall of JSON.
	"download_pdf",
	"report_pdf",
	"export_excel",
	# Server-side, permission-checked bulk export of a doctype query to a
	# downloadable xlsx/csv. Rows never enter model context (reference-not-rows),
	# so the export is complete; fails closed above a hard row ceiling rather
	# than return a partial file. The right tool for "export these records",
	# vs get_list + export_excel whose rows are truncatable.
	"export_query",
	# Composed report/summary (not a single record) → downloadable PDF / HTML /
	# PNG. download_pdf prints an existing record; this renders agent-composed
	# content so a "give me a PDF of this report" ask produces a real download.
	"export_document",
	"read_file",
	"query_file",
	"query_report",
	"get_file_pages",
	"attach_to_doc",
	"download_vcard",
	# Tier 2a ERPNext computed reads: numbers the LLM keeps hallucinating
	# because they need business-logic-aware math (FIFO/Moving-Avg,
	# fiscal-year boundaries, party-level GL aggregation).
	"get_stock_balance",
	"get_valuation_rate",
	"scan_barcode",
	"get_balance_on",
	"get_customer_outstanding",
	"get_party_dashboard_info",
	"get_exchange_rate",
	"get_fiscal_year",
	"get_engagement_config",
	"get_purchase_match_inputs",
	"get_receivables_review_inputs",
	# Ticket Triage is a named private source plus a typed staging endpoint.  It
	# intentionally receives no generic document/query/message/write surface.
	"get_ticket_triage_inputs",
	"stage_ticket_triage_proposals",
	# Payroll Deposit-Status: one server-owned, fixed private snapshot. The
	# delegate never selects generic queries for this evidence path.
	"get_payroll_deposit_inputs",
	"get_bank_recon_inputs",
	"prepare_reorder_review",
	"get_cycle_count_inputs",
	"get_itemised_tax_breakup",
	# Read-only GSTR-1 return-side period totals from india_compliance's filed
	# return (the gzip filed_summary File, reduced server-side to the 5 heads), for
	# a books-vs-return tie-out. Never triggers IC generation / GSTN sync.
	"get_gstr1_summary",
	# Tier 2b HRMS + Frappe computed reads: leave/shift/holiday lookups
	# the LLM gets wrong because they need policy-aware math, plus
	# Frappe linked-doc walking + naming-series preview.
	"get_leave_balance_on",
	"get_leaves_for_period",
	"get_leave_details",
	"get_holidays_for_employee",
	"get_employee_shift",
	"get_linked_docs",
	"get_submitted_linked_docs",
	"get_naming_series_preview",
	# Tier 3 desk-mirror actions: parity with the buttons a Desk user
	# can click - email, comment, share, assign, tag, follow. All
	# mutating; descriptors in tool-defs.ts carry ALWAYS-CONFIRM
	# language for the side-effectful ones.
	"send_email",
	"send_whatsapp",
	"add_comment",
	"update_comment",
	# Read side of the comment pair: a record's timeline comments under the
	# parent record's read permission (Desk's rule), since the Comment DocType
	# itself is System Manager / Website Manager only.
	"get_comments",
	"share_doc",
	"unshare_doc",
	"assign_to",
	"unassign_from",
	"add_tag",
	"remove_tag",
	"follow_document",
	"unfollow_document",
	# A one-time macro from chat ("remind me / do this on Monday at 9"): gated and a
	# brake, so it always parks a card.
	"schedule_run",
	# Tier 4 analytics + visualization: dataset stats + dashboard/chart
	# creation (independent reimplementations of capability gaps).
	"summarize_dataset",
	"create_dashboard_chart",
	"create_dashboard",
	# #884 chat/builder → saved Jarvis Dashboard: the agent authors the full
	# self-contained dashboard HTML and delivers it here (same "Option A" wire
	# as save_agent_dashboard — no hosted-canvas gateway fetch). Resolves the
	# conversation from the caller's session_key; delegates validation to
	# dashboards_api.save_dashboard; publishes a "dashboard" frame the builder
	# renders via its saved-row path.
	"save_dashboard",
	# Phase-3 delegate writeback: the auditor/operator delegate passes its
	# deterministic evaluator output here VERBATIM. It resolves the Jarvis Agent
	# Run from the caller's session_key, validates every finding (token/doctype/
	# ref/amount/severity) as the run-as user, persists them (token in rule_id,
	# company stamped), coverage-scoped auto-resolves (A16), rechecks the GL
	# consistency watermark (A17), and finalizes the Run. See A2/A16/A17.
	"record_agent_run",
	# Stock Variance has one app-owned evaluator. It captures source rows,
	# evaluates them, renders the report, and records the terminal result without
	# exposing any raw source or model-authored writeback surface.
	"run_stock_variance_evaluation",
	# Phase-4 delegate → saved dashboard: the delegate authors a self-contained,
	# A2-safe findings dashboard HTML and persists it here as a Jarvis Dashboard
	# (User-scoped to the run's owner), linked on Run.dashboard. Resolves the run
	# from the caller's session_key like record_agent_run; renders in the CSP
	# sandbox. See Phase 4 / A2.
	"save_agent_dashboard",
	# Skill + wiki self-service (voice & wiki feature): search/read/save the
	# customer's saved skills and org-wiki pages mid-turn. The write pair
	# (create_custom_skill, update_wiki) is confirmation-gated in api.py.
	"find_skills",
	"get_skill",
	"create_custom_skill",
	"read_wiki",
	"update_wiki",
	# Custom App Learning scribe delegate: self-gated source reads +
	# audited-not-gated wiki writeback. list_app_modules / read_app_source only
	# serve a running app-learning SCRIBE run (session-key-bound, admin-tier,
	# custom-apps allowlist, realpath-containment + per-run byte budget);
	# record_app_wiki applies pages server-side through apply_extracted_page_updates
	# (in _WRITE_TOOLS, NOT _GATED_WRITES — like record_agent_run);
	# finish_app_learning_run is the scribe's TERMINAL finalizer (flips the run to
	# completed with the pages tally so a success never sits running until the
	# stale-run reaper marks it failed) — same self-gate, audited-not-gated.
	"list_app_modules",
	"read_app_source",
	"record_app_wiki",
	"finish_app_learning_run",
	# MCP connectors (GitHub / Atlassian / Linear / Stripe / custom gateways):
	"call_connector",
	"list_connector_actions",
	# Per-user durable memory (bench-owned Jarvis User Memory, one row per user):
	# recall reads the current user's blob, remember full-replaces it. Scope is
	# frappe.session.user (no user arg), so the model cannot reach another user's memory.
	"recall",
	"remember",
	# The root agent's guided builder for user agents and their routines. propose_*
	# only check and describe; save_* always ask (jarvis.api _BRAKE); try_routine starts a
	# test run that changes nothing. See jarvis.agents.builder.
	"propose_agent",
	"save_agent",
	"propose_routine",
	"save_routine",
	# "Try it" (SLC-RC2): only ever a test run of the person's own routine; never writes ERP data.
	"try_routine",
	# A user agent's own settings, from its own web chat only (jarvis.agents.self_settings).
	# Reads and narrowing changes run at once; widening ones always ask (jarvis.api _BRAKE).
	"my_settings",
	# Teamwork: a user agent asks another agent of the same person (read only, shown to the
	# person). Only in an agent's own web chat; see jarvis.agents.teamwork.
	"ask_agent",
	# The agent's private computer (a browser and a shell on the computer pool), one per
	# agent and person. Only in a user agent's own web chat while the site and the agent
	# have the computer on. See jarvis.agents.computer.
	"computer_open",
	"computer_browse",
	"computer_look",
	"computer_act",
	"computer_screenshot",
	"computer_shell",
	"computer_file",
	"computer_save",
	"computer_close",
	# A user agent's web search, through the host's search service (step 2 of the web). Only in
	# a user agent's session while the site and the agent have the web on. See jarvis.agents.web.
	"web_search",
	# Read back this chat's own earlier messages from the bench transcript, for when the
	# agent's session lost them (new container, re-pair, rotation, compaction). Scope is the
	# caller's session key + owner, like recall; refused in shared chats (api.py).
	"get_conversation_history",
)


def _resolve(name: str) -> Callable:
	mod = importlib.import_module(f"jarvis.tools.{name}")
	return getattr(mod, name)


_TOOLS: dict[str, Callable] = {name: _resolve(name) for name in _TOOL_NAMES}


def _accepted_params(fn: Callable) -> set[str]:
	"""Names of the parameters ``fn`` is willing to bind by keyword.

	Computed once per tool function and cached so dispatch doesn't pay
	the inspect cost on every call. If a tool ever uses ``**kwargs``
	we surface that with an empty set + a special VAR_KEYWORD marker
	via the cache (caller skips filtering for those tools).
	"""
	return {
		p.name
		for p in inspect.signature(fn).parameters.values()
		if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
	}


_ACCEPTS_VAR_KW: dict[str, bool] = {
	name: any(p.kind == p.VAR_KEYWORD for p in inspect.signature(fn).parameters.values())
	for name, fn in _TOOLS.items()
}
_ACCEPTED_PARAMS: dict[str, set[str]] = {name: _accepted_params(fn) for name, fn in _TOOLS.items()}


def _optional_params(fn: Callable) -> frozenset[str]:
	"""Names of the keyword-bindable parameters of ``fn`` that have a default: the
	ones a caller may leave out. ``api._parse_args`` reads a blank value of one of
	these as "not sent"."""
	return frozenset(
		p.name
		for p in inspect.signature(fn).parameters.values()
		if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY) and p.default is not p.empty
	)


_OPTIONAL_PARAMS: dict[str, frozenset[str]] = {name: _optional_params(fn) for name, fn in _TOOLS.items()}


def list_tools() -> list[str]:
	return sorted(_TOOLS.keys())


def in_tool_dispatch() -> bool:
	"""True while a tool body runs inside ``dispatch`` (the S6 nesting guard's signal)."""
	return getattr(frappe.local, "jarvis_dispatch_depth", 0) > 0


_DOCTYPE_ARGS = frozenset({"doctype", "parent_doctype"})


def dispatch(tool_name: str, args: dict):
	if tool_name not in _TOOLS:
		raise ToolNotFoundError(f"no such tool: {tool_name}")
	if not isinstance(args, dict):
		raise InvalidArgumentError("args must be a dict")
	# Filter args to keys the tool's signature actually binds. Defense-
	# in-depth against an LLM that hallucinates extra keyword args - a
	# tool that does ``def get_doc(doctype, name)`` should not receive a
	# ``permission_check=False`` kwarg even if the LLM emits one.
	# ``api._parse_args`` already strips the legacy ``_user``/``_session``
	# markers; this is the wider allowlist over what the tool's own
	# parameter list declares. Tools that use ``**kwargs`` opt out
	# (currently none, but future tools wanting bag-of-args semantics
	# would skip the filter naturally).
	fn = _TOOLS[tool_name]
	if not _ACCEPTS_VAR_KW.get(tool_name, False):
		accepted = _ACCEPTED_PARAMS[tool_name]
		args = {k: v for k, v in args.items() if k in accepted}
	# A user agent never reaches Jarvis's own records through a generic tool (one helper;
	# the root chat and every other session answer None).
	if message := _own_records.refusal(tool_name, args):
		raise PermissionDeniedError(message)
	# SEC-4 (M-041): a user agent never sends mail by itself. The name layer answers first;
	# the scope below lets the mail hooks refuse whatever the name layer missed.
	agent = _own_records.in_agent()
	if message := _agent_mail.refusal(tool_name, args, agent):
		raise PermissionDeniedError(message)
	# A doctype by its canonical name, so the hooks registered under it (a doctype's
	# row scoping among them) apply to the tool's reads and writes.
	for key in _DOCTYPE_ARGS.intersection(args):
		args = {**args, key: canonical_doctype(args[key])}
	# Validate the call binds *before* invoking, so a genuine arg/signature
	# mismatch (a missing required arg - the caller's fault) becomes
	# InvalidArgumentError, while a TypeError raised inside the tool body (a real
	# bug, e.g. from a method run via run_method) propagates to the 500 handler
	# instead of being mislabeled as bad input.
	try:
		inspect.signature(fn).bind(**args)
	except TypeError as e:
		raise InvalidArgumentError(str(e))
	# The ONLY dispatch site (normal, confirmed and preview), so the depth covers
	# every tool body; gate/chat endpoints refuse while it is > 0. The write-risk
	# guard scope rides the same site (joining a confirm path's scope when one is
	# open), so every tool body runs with the ORM guard on.
	frappe.local.jarvis_dispatch_depth = getattr(frappe.local, "jarvis_dispatch_depth", 0) + 1
	try:
		with guard_scope(), _agent_mail.agent_scope(tool_name, agent):
			return _own_records.scrub(tool_name, fn(**args))
	finally:
		frappe.local.jarvis_dispatch_depth -= 1
