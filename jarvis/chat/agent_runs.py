"""Deterministic Run + Findings persistence for the delegate agents (O2).

``record_delegate_run`` writes ONE ``Jarvis Agent Run`` + N ``Jarvis Agent
Finding`` rows from a delegate evaluator's VALIDATED findings. It is DETERMINISTIC
server code, NOT model-mediated: the delegate narrates the transcript, but the
stored, severity-tagged, deduped finding rows are the reproducibility guarantee
(same evaluator output -> same rows, re-runnable by a peer reviewer).

Findings dedupe across runs on a stable ``fingerprint`` (sha256 of
``rule_id + ref_doctype + ref_name``): a finding still ``open`` from a prior run
has its ``last_seen_run`` bumped instead of being duplicated. ``status=partial``
marks a scan that hit the turn envelope (never masquerades as ``completed``).
Auto-resolve is coverage-scoped (A16) + gated on the GL consistency watermark
(A17), scoped visibility (A12) and row under-read — never an unconditional sweep.
"""

import hashlib
import json

import frappe
from frappe.utils import getdate

from jarvis.chat import coverage_reasons as cr
from jarvis.chat.agent_activity import log_activity
from jarvis.chat.finding_presentation import finding_text
from jarvis.chat.macro_scheduler import compute_next_run

RUN = "Jarvis Agent Run"
FINDING = "Jarvis Agent Finding"
INSTALLATION = "Jarvis Agent Installation"
LISTING = "Jarvis Agent Listing"
DASHBOARD = "Jarvis Dashboard"
SESSION = "Jarvis Chat Session"
NEGATIVE_STOCK_AGENT = "negative-stock-valuation-auditor"
_NEGATIVE_STOCK_SCOPE_REJECTION = "The evaluator scope did not match the server-stamped Warehouse boundary."
FEFO_AGENT = "fefo-expiry-compliance-auditor"
_FEFO_SCOPE_REJECTION = "The evaluator scope did not match the server-stamped FEFO boundary."


def _fefo_run_as_user(run_doc) -> str:
	"""Read the immutable delegate identity for FEFO scope revalidation."""
	key = str(run_doc.get("session_key") or "").strip()
	if not key:
		raise frappe.ValidationError("FEFO run-as identity is unavailable")
	user = str(frappe.db.get_value(SESSION, {"session_key": key}, "user") or "").strip()
	if not user or user == "Guest":
		raise frappe.ValidationError("FEFO run-as identity is unavailable")
	return user


# --------------------------------------------------------------------------- #
# Phase 4 — saved dashboard delivery + A8 session teardown
# --------------------------------------------------------------------------- #
_SEV_LABEL = {"blocker": "Blockers", "warning": "Warnings", "note": "Notes"}


def teardown_run_session(session_key: str | None) -> None:
	"""A8 (zero-trace): delete the per-run ``Jarvis Chat Session`` row once the
	run is finalized (completed/partial/failed) or reaped.

	The session row is a BEARER CREDENTIAL — ``session_key`` + a valid device id
	resolves the run-as user (``api.py`` → impersonate) — so it must not linger
	past the run. The ``session_key`` string stays stamped on the Run for audit
	(harmless without the row); only the resolvable row is destroyed. Best-effort:
	never breaks finalization.

	TODO(A8 fleet piece): the CONTAINER-side session transcript (its jsonl —
	which embeds MB-scale chunked payloads — and its ``sessions.json`` entry) is
	fleet-owned. It is pruned via the fleet-agent's ``session_hygiene`` (gateway
	RPC when the container is live, else deferred) on the next Apply / uninstall
	or a dedicated prune verb. Do NOT prune the container side from the bench.
	"""
	key = (session_key or "").strip()
	if not key:
		return
	try:
		frappe.db.delete(SESSION, {"session_key": key})
	except Exception:
		frappe.log_error(
			title="jarvis agent: run-session teardown failed",
			message=frappe.get_traceback(),
		)


def _default_dashboard_title(run_doc, listing_title: str) -> str:
	""" "<agent title> — <period>" (A2-safe: agent name + fiscal period only)."""
	import json as _json

	period = ""
	try:
		scope = _json.loads(run_doc.get("scope_json") or "{}")
		period = str(scope.get("fiscal_year") or scope.get("to_date") or "").strip()
	except Exception:
		period = ""
	if not period:
		period = frappe.utils.today()
	base = (listing_title or "Agent").strip()
	return f"{base} - {period}"[:140]


def _esc(value) -> str:
	from frappe.utils import escape_html

	return escape_html(str(value if value is not None else ""))


# PP-2: the in-body (screenshot-safe) coverage-verdict heading. Label + colour
# per state; rendered as a first-class block inside the document body, NEVER as a
# detachable banner, so a crop/PDF keeps it.
_STATE_HEADING = {
	"evaluated_clean": ("Evaluated: clean coverage", "#065f46", "#d1fae5"),
	"partial": ("Partial coverage: not a clean result", "#92400e", "#fef3c7"),
	"not_evaluable": ("Not evaluable: required checks could not run", "#991b1b", "#fee2e2"),
	"failed": ("Run failed: no result produced", "#991b1b", "#fee2e2"),
}

# PP-2: the empty-findings sentence is state-conditional. "No exceptions were
# found" is UNREACHABLE unless result_state == evaluated_clean.
_EMPTY_SENTENCE = {
	"evaluated_clean": "No exceptions were found for this run.",
	"partial": (
		"Partial coverage: this run did not evaluate every required check; "
		"absence of findings is not a clean result."
	),
	"not_evaluable": "This run could not evaluate the required checks (see reasons below).",
	"failed": "This run failed to produce a result.",
}


def _clean_attestation_allowed(
	result_state: str, findings_count, *, advisory_findings_count=0, shadow: bool
) -> bool:
	"""R5-J1 TWO-CONDITION render gate for the "No exceptions were found" sentence
	(and any equivalent clean/compliant attestation).

	``run_state`` alone is a COVERAGE verdict — a completed close that surfaced
	exceptions is still ``evaluated_clean`` (``coverage_reasons.RUN_STATES``). The
	absence-of-exceptions claim is a SEPARATE, stronger statement, so it may render
	ONLY when BOTH hold:

	  1. ``result_state == evaluated_clean`` (every required check evaluated), AND
	  2. the run persisted ZERO NON-ADVISORY findings
	     (``findings_count − advisory_findings_count == 0``).

	Advisory findings (RET-3/RET-6-class signals bound to a listing ``advisory_token``,
	never a required-coverage token) are visible worklist items but NON-attesting: they
	are EXEMPT from this gate, so a run that surfaced only advisory items may still read
	"no (statutory) exceptions". Any real (non-advisory) finding blocks it — a mis-count
	that drove ``advisory_findings_count`` above ``findings_count`` leaves the difference
	non-zero and therefore still SUPPRESSES (fail-closed). ``advisory_findings_count``
	defaults 0 so an agent with no advisory tokens is byte-identical to the old gate.

	A run that evaluated full coverage but DID persist a real finding therefore can never
	read "no exceptions", closing the false-clean render R4-P0-03/R5 targeted. The
	sentence is also unconditionally suppressed while the installation is in
	shadow/preview (PP-4 — a preview issues no outward attestation)."""
	non_advisory = int(findings_count or 0) - int(advisory_findings_count or 0)
	return not shadow and result_state == cr.CLEAN_RUN_STATE and non_advisory == 0


def _fallback_dashboard_html(
	title: str,
	findings: list,
	counts: dict,
	coverage_note: str,
	*,
	result_state: str = "partial",
	advisory_findings_count: int = 0,
	coverage_notes: list | None = None,
	shadow: bool = False,
	integrity_digest: str | None = None,
) -> str:
	"""A minimal, self-contained, A2-safe findings summary — the server-generated
	FLOOR used only when the delegate produced findings but authored no dashboard
	(so a completed/partial run always yields ONE saved dashboard). It renders the
	already-persisted, already-lossy finding fields (authored ``note`` + ref +
	amount + severity + PP-1 ``result_class``) — NEVER the opaque token, and never
	any rule id/threshold. Inline styles only (CSP sandbox). The Jarvis theme
	injects the surrounding CSS variables; sane fallbacks keep it legible standalone.

	PP-1: every row shows its ``result_class`` label beside the amount, and its
	authored note is routed through the strong-verb helper so "saved/recovered/
	prevented" can never render for a non-``confirmed_outcome`` row. PP-2: the
	coverage-verdict ``result_state`` is rendered as an in-body heading and the
	empty-findings sentence is state-conditional. PP-3: the coverage gaps section
	surfaces each not_evaluable check's typed remediation text.

	PP-4: when ``shadow`` is set the artifact is a reviewer-only PREVIEW — no
	outward clean/compliant attestation renders even when ``result_state ==
	evaluated_clean`` (the clean heading and the "No exceptions were found" sentence
	are both suppressed in favour of an explicit preview banner). PP-6: when an
	``integrity_digest`` is supplied it is stamped into the document BODY (same
	in-body, screenshot-safe placement as the state block) so the coverage/integrity
	digest travels with the numbers on a saved/exported meter artifact."""
	total = sum(counts.get(s, 0) for s in ("blocker", "warning", "note"))
	cards = "".join(
		f'<div style="flex:1;min-width:120px;padding:14px 16px;border:1px solid var(--jarvis-border,#e5e7eb);'
		f'border-radius:10px;background:var(--jarvis-surface,#fff)">'
		f'<div style="font-size:26px;font-weight:700;color:var(--jarvis-text,#111827)">{counts.get(sev, 0)}</div>'
		f'<div style="font-size:12px;text-transform:uppercase;letter-spacing:.04em;'
		f'color:var(--jarvis-muted,#6b7280)">{_SEV_LABEL[sev]}</div></div>'
		for sev in ("blocker", "warning", "note")
	)
	rows = ""
	order = {"blocker": 0, "warning": 1, "note": 2}
	for f in sorted(findings or [], key=lambda x: (order.get(x.get("severity"), 3), str(x.get("ref_name")))):
		sev = f.get("severity") or "note"
		amt = f.get("amount")
		try:
			amt = "-" if amt is None or amt == "" else f"{float(amt):,.2f}"
		except (TypeError, ValueError):
			amt = _esc(amt)
		# PP-1 strong-verb gate: an evaluator row is never confirmed_outcome, so the
		# helper strips saved/recovered/prevented/… from the authored note.
		finding_title, detail = finding_text(f)
		safe_note = cr.render_value_text(
			detail or f"{finding_title}. No explanation was recorded for this finding.",
			f.get("result_class"),
			outcome_provenance=f.get("outcome_provenance"),
		)
		rows += (
			f'<tr style="border-top:1px solid var(--jarvis-border,#e5e7eb)">'
			f'<td style="padding:8px 10px;white-space:nowrap;text-transform:capitalize">{_esc(sev)}</td>'
			f'<td style="padding:8px 10px;white-space:nowrap;color:var(--jarvis-muted,#6b7280)">'
			f"{_esc(f.get('result_class'))}</td>"
			f'<td style="padding:8px 10px">{_esc(safe_note)}</td>'
			f'<td style="padding:8px 10px;white-space:nowrap;color:var(--jarvis-muted,#6b7280)">'
			f"{_esc(f.get('ref_doctype'))} · {_esc(f.get('ref_name'))}</td>"
			f'<td style="padding:8px 10px;text-align:right;white-space:nowrap">{amt}</td></tr>'
		)
	if not rows:
		# R5-J1 two-condition render gate: the clean "No exceptions were found"
		# sentence renders ONLY when result_state == evaluated_clean AND the run
		# persisted ZERO findings (``total``), and NEVER while shadow (PP-4 — a
		# preview issues no outward attestation). ``_clean_attestation_allowed``
		# is the single predicate both conditions flow through, so a run that
		# persisted findings can never read "no exceptions" even under full
		# coverage. For every other case the PP-2 state-conditional (non-clean)
		# sentence renders; ``evaluated_clean`` WITH findings can never reach the
		# clean sentence because condition 2 fails.
		if shadow:
			sentence = (
				"Preview (shadow) run - findings are visible to the reviewer only; "
				"no clean or compliant attestation is issued while this capability is in preview."
			)
		elif _clean_attestation_allowed(
			result_state, total, advisory_findings_count=advisory_findings_count, shadow=shadow
		):
			sentence = _EMPTY_SENTENCE["evaluated_clean"]
		else:
			# Not both conditions met: never the clean sentence. An evaluated_clean
			# verdict with findings present (condition 2 failed) is downgraded to the
			# non-clean partial-style sentence rather than the "no exceptions" claim.
			state_for_sentence = result_state if result_state != cr.CLEAN_RUN_STATE else "partial"
			sentence = _EMPTY_SENTENCE.get(state_for_sentence, _EMPTY_SENTENCE["partial"])
		rows = (
			'<tr><td colspan="5" style="padding:14px 10px;color:var(--jarvis-muted,#6b7280)">'
			f"{_esc(sentence)}</td></tr>"
		)

	# PP-2 in-body coverage-verdict heading (screenshot-safe — inside the body).
	# PP-4: in shadow the outward clean/compliant heading is REPLACED by a preview
	# banner, so a computed evaluated_clean never surfaces as an outward attestation.
	if shadow:
		label, fg, bg = ("Preview (shadow) - not a compliant attestation", "#3730a3", "#e0e7ff")
		state_attr = "shadow"
	else:
		label, fg, bg = _STATE_HEADING.get(result_state, _STATE_HEADING["partial"])
		state_attr = result_state
	state_block = (
		f'<div data-result-state="{_esc(state_attr)}" '
		f'style="display:inline-block;margin:0 0 16px;padding:6px 12px;border-radius:8px;'
		f'font-size:13px;font-weight:600;color:{fg};background:{bg}">{_esc(label)}</div>'
	)

	# PP-6 in-body coverage/integrity digest — stamped onto the numbers, screenshot-
	# safe (inside the body, never a separable page), so a saved/exported meter
	# artifact always carries its evaluator integrity digest and coverage caveat.
	digest_block = ""
	if integrity_digest:
		caveat = _esc(coverage_note) if coverage_note else "full coverage for the reported windows"
		digest_block = (
			f'<div data-digest-block style="margin:20px 0 0;padding:12px 14px;'
			f"border:1px dashed var(--jarvis-border,#e5e7eb);border-radius:8px;"
			f'color:var(--jarvis-muted,#6b7280);font-size:12px">'
			f'<div style="text-transform:uppercase;letter-spacing:.04em;font-weight:600;margin:0 0 6px">'
			f"Coverage &amp; integrity digest</div>"
			f"<div>Evaluator integrity digest: <code>{_esc(integrity_digest)}</code></div>"
			f"<div>Coverage caveats: {caveat}</div>"
			f"<div>Reporting windows are computed server-side and fixed on this artifact.</div>"
			f"</div>"
		)

	# PP-3 coverage-gaps section: typed remediation text per not_evaluable check.
	gaps = ""
	if coverage_notes:
		items = "".join(
			f'<li style="margin:0 0 6px"><strong>{_esc(n.get("reason_code"))}</strong>: '
			f"{_esc(n.get('remediation'))}"
			f"{(' (' + _esc(n.get('detail')) + ')') if n.get('detail') else ''}</li>"
			for n in coverage_notes
		)
		gaps = (
			f'<div style="margin:20px 0 0"><h2 style="font-size:15px;margin:0 0 8px">Coverage gaps</h2>'
			f'<ul style="margin:0;padding-left:18px;color:var(--jarvis-text,#111827);font-size:13px">'
			f"{items}</ul></div>"
		)

	banner = ""
	if coverage_note:
		banner = (
			f'<div style="margin:0 0 16px;padding:10px 14px;border-radius:8px;'
			f"background:var(--jarvis-warn-bg,#fef3c7);color:var(--jarvis-warn-text,#92400e);"
			f'font-size:13px">Partial run - {_esc(coverage_note)}</div>'
		)
	return (
		f'<!doctype html><html><head><meta charset="utf-8">'
		f"<title>{_esc(title)}</title></head>"
		f'<body style="margin:0;font-family:var(--jarvis-font,system-ui,-apple-system,Segoe UI,Roboto,sans-serif);'
		f'color:var(--jarvis-text,#111827);background:var(--jarvis-bg,#f9fafb);padding:24px">'
		f'<h1 style="font-size:20px;margin:0 0 8px">{_esc(title)}</h1>'
		f"{state_block}"
		f'<p style="margin:0 0 18px;color:var(--jarvis-muted,#6b7280);font-size:13px">'
		f"{total} finding(s) this run.</p>"
		f"{banner}"
		f'<div style="display:flex;gap:12px;margin:0 0 20px;flex-wrap:wrap">{cards}</div>'
		f'<div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-size:14px">'
		f'<thead><tr style="text-align:left;color:var(--jarvis-muted,#6b7280);font-size:12px;'
		f'text-transform:uppercase;letter-spacing:.04em">'
		f'<th style="padding:8px 10px">Severity</th><th style="padding:8px 10px">Class</th>'
		f'<th style="padding:8px 10px">Finding</th>'
		f'<th style="padding:8px 10px">Reference</th>'
		f'<th style="padding:8px 10px;text-align:right">Amount</th></tr></thead>'
		f"<tbody>{rows}</tbody></table></div>"
		f"{gaps}{digest_block}</body></html>"
	)


def _visibility_owner(inst) -> str:
	"""PP-4 — WHO may see this installation's outputs. While ``shadow`` the named
	reviewer alone sees the findings/dashboards/activity (not the general owner
	surface, not any customer-facing attestation); once ``live`` the installer owner
	sees them. The agent permission-query hooks (``agent_permissions``) and the
	dashboard scope condition both gate reads on the row ``owner``/``target_user``,
	so re-homing the persisted rows to THIS identity is what enforces shadow
	visibility on every read path — the SPA, the Desk, and generic REST alike."""
	if (inst.get("activation_state") or "shadow") == "shadow":
		return inst.get("reviewer") or inst.owner
	return inst.owner


def _fefo_scope_rejection_coverage(tokens: set) -> dict:
	"""Return a fail-closed coverage envelope for an untrusted FEFO scope."""
	return {
		token: {
			"state": "not_evaluable",
			"reason_code": "unsupported_customisation",
			"detail": _FEFO_SCOPE_REJECTION,
		}
		for token in tokens
	}


def _fefo_dedicated_conversation(run_doc) -> str | None:
	"""Return the exact dedicated FEFO Run conversation, or refuse ambiguity."""
	conversation = str(run_doc.get("conversation") or "").strip()
	if not conversation:
		return None
	try:
		runs = frappe.get_all(
			RUN,
			filters={"conversation": conversation},
			fields=["name", "agent"],
			limit_page_length=2,
		)
	except Exception as exc:
		raise frappe.ValidationError("could not safely verify rejected FEFO output provenance") from exc
	if len(runs) != 1 or runs[0].get("name") != run_doc.name or runs[0].get("agent") != FEFO_AGENT:
		raise frappe.ValidationError("could not safely verify rejected FEFO output provenance")
	return conversation


def _fefo_conversation_owner(conversation: str) -> str:
	"""Owner of the verified dedicated Run conversation, or ``""`` when it cannot be read.

	Rich-output Files are written as the turn owner (the conversation owner), which is not
	always the user who owns the assistant placeholder row (prepare inserts it as the pump
	chain user).  Cleanup accepts either owner; an empty answer means only the placeholder
	owner is accepted, so a failed read never makes the cleanup delete more."""
	try:
		owner = frappe.db.get_value("Jarvis Conversation", conversation, "owner")
	except Exception:
		_fefo_cleanup_log("could not read the rejected FEFO conversation owner")
		return ""
	return owner.strip() if isinstance(owner, str) else ""


def _fefo_canvas_messages(conversation: str) -> list[dict]:
	"""Return only assistant canvas metadata from the verified Run conversation."""
	try:
		return frappe.get_all(
			"Jarvis Chat Message",
			filters={"conversation": conversation, "role": "assistant"},
			fields=["name", "canvas", "owner"],
			order_by="seq asc",
			limit_page_length=0,
		)
	except Exception as exc:
		raise frappe.ValidationError("could not safely verify rejected FEFO canvas output") from exc


def _fefo_canvas_file_urls(value) -> tuple[set[str], bool]:
	"""Return verified private URLs and whether the canvas also has unsafe data.

	An invalid File reference must never broaden deletion.  It also must not keep
	a separately proven dashboard, File, or Run link visible after a rejected
	FEFO result.  The boolean lets cleanup retain and report only the ambiguous
	part while it removes the safe part.
	"""
	try:
		if isinstance(value, str):
			value = json.loads(value)
	except Exception:
		return set(), True
	if value in (None, ""):
		return set(), False
	if not isinstance(value, list):
		return set(), True
	urls = set()
	unsafe = False
	for item in value:
		url = item.get("file_url") if isinstance(item, dict) else None
		if not isinstance(url, str) or not url.startswith("/private/files/"):
			unsafe = True
			continue
		urls.add(url)
	return urls, unsafe


def _fefo_cleanup_log(message: str) -> None:
	"""Record an internal cleanup refusal without blocking run terminalization."""
	try:
		frappe.log_error(
			title="jarvis agent: FEFO rejected-output cleanup retained artifact", message=message
		)
	except Exception:
		# A failing error-log sink must not leave a rejected run linked to output.
		pass


def _clear_fefo_run_artifact_links(run_doc) -> None:
	"""Remove every Run-owned output link even if an external artifact is unsafe."""
	values = {
		"assessment_output_json": None,
		"canvas_ref": None,
		"integrity_digest": None,
		"dashboard": None,
	}
	try:
		frappe.db.set_value(RUN, run_doc.name, values, update_modified=False)
	except Exception:
		_fefo_cleanup_log("could not clear rejected FEFO Run artifact links")
	for field in values:
		run_doc[field] = None


def clear_untrusted_fefo_artifacts(run_doc, inst, *, proof_must_be_invalid: bool = False) -> None:
	"""Remove exact rejected-FEFO output after a fresh server-side proof check.

	The cleanup does not trust a caller's error text.  When the rejection was a
	stale/missing proof it proves that condition again before deletion.  A forged
	evaluator scope can also require cleanup while the proof remains current; that
	path still uses only a dedicated Run conversation, assistant message canvas
	metadata, and File attachment provenance.
	"""
	from jarvis.chat.agent_scope import fefo_run_visibility_is_current

	try:
		proof_current = fefo_run_visibility_is_current(run_doc)
	except Exception:
		proof_current = False
	if proof_must_be_invalid and proof_current:
		raise frappe.ValidationError("could not safely remove rejected FEFO output")

	dashboard_name = str(run_doc.get("dashboard") or "").strip()
	conversation = None
	try:
		conversation = _fefo_dedicated_conversation(run_doc)
	except Exception:
		_fefo_cleanup_log("could not verify rejected FEFO conversation provenance")
	canvas_messages = []
	if conversation:
		try:
			canvas_messages = _fefo_canvas_messages(conversation)
		except Exception:
			_fefo_cleanup_log("could not verify rejected FEFO canvas provenance")

	# A dashboard has a separate exact provenance check.  An ambiguous File must
	# not prevent this known dashboard from being removed.
	dashboard = None
	owners = {
		str(value).strip() for value in (inst.get("owner"), inst.get("reviewer")) if str(value or "").strip()
	}
	if dashboard_name and conversation and owners:
		try:
			candidate = frappe.db.get_value(
				DASHBOARD,
				dashboard_name,
				["name", "source_conversation", "owner", "target_user"],
				as_dict=True,
			)
			if candidate and (
				candidate.get("name") == dashboard_name
				and candidate.get("source_conversation") == conversation
				and candidate.get("owner") == candidate.get("target_user")
				and candidate.get("owner") in owners
			):
				dashboard = candidate
			elif candidate:
				_fefo_cleanup_log("retained a rejected FEFO dashboard with ambiguous provenance")
		except Exception:
			_fefo_cleanup_log("could not verify rejected FEFO dashboard provenance")
	elif dashboard_name:
		_fefo_cleanup_log("retained a rejected FEFO dashboard without exact provenance")

	# Build only individually proven File deletion candidates.  Bad canvas JSON,
	# an external URL, a public File, or an owner mismatch is retained and logged;
	# it cannot abort terminal cleanup for other artifacts.
	canvas_files = {}
	conversation_owner = _fefo_conversation_owner(conversation) if canvas_messages else ""
	for message in canvas_messages:
		if not hasattr(message, "get"):
			_fefo_cleanup_log("could not verify rejected FEFO assistant canvas message provenance")
			continue
		message_name = str(message.get("name") or "").strip()
		if not message_name:
			_fefo_cleanup_log("could not verify rejected FEFO assistant canvas message provenance")
			continue
		urls, unsafe_canvas = _fefo_canvas_file_urls(message.get("canvas"))
		if unsafe_canvas:
			_fefo_cleanup_log("retained an ambiguous rejected FEFO canvas File reference")
		if urls:
			try:
				files = frappe.get_all(
					"File",
					filters={
						"attached_to_doctype": "Jarvis Chat Message",
						"attached_to_name": message_name,
						"file_url": ["in", sorted(urls)],
					},
					fields=[
						"name",
						"file_url",
						"is_private",
						"attached_to_doctype",
						"attached_to_name",
						"owner",
					],
					limit_page_length=0,
				)
			except Exception:
				files = []
				_fefo_cleanup_log("could not verify rejected FEFO canvas File provenance")
			for file_doc in files:
				if not hasattr(file_doc, "get"):
					_fefo_cleanup_log("retained a rejected FEFO canvas File with ambiguous provenance")
					continue
				file_name = str(file_doc.get("name") or "").strip()
				if (
					file_name
					and file_doc.get("file_url") in urls
					and frappe.utils.cint(file_doc.get("is_private"))
					and file_doc.get("attached_to_doctype") == "Jarvis Chat Message"
					and file_doc.get("attached_to_name") == message_name
					and (
						file_doc.get("owner") == message.get("owner")
						or (bool(conversation_owner) and file_doc.get("owner") == conversation_owner)
					)
				):
					canvas_files[file_name] = file_doc
				else:
					_fefo_cleanup_log("retained a rejected FEFO canvas File with ambiguous provenance")

	if dashboard:
		try:
			frappe.delete_doc(DASHBOARD, dashboard.name, ignore_permissions=True, force=True)
		except Exception:
			try:
				frappe.db.delete(DASHBOARD, {"name": dashboard.name})
			except Exception:
				_fefo_cleanup_log("could not remove a proven rejected FEFO dashboard")
	for file_doc in canvas_files.values():
		try:
			frappe.delete_doc("File", file_doc.get("name"), ignore_permissions=True, force=True)
		except Exception:
			try:
				frappe.db.delete("File", {"name": file_doc.get("name")})
			except Exception:
				_fefo_cleanup_log("could not remove a proven rejected FEFO canvas File")
	for message in canvas_messages:
		if not hasattr(message, "get"):
			continue
		message_name = str(message.get("name") or "").strip()
		if message_name and message.get("canvas"):
			try:
				# Removing the conversation link makes a retained ambiguous File
				# unreadable from the rejected assistant message.
				frappe.db.set_value(
					"Jarvis Chat Message", message_name, "canvas", None, update_modified=False
				)
			except Exception:
				_fefo_cleanup_log("could not clear a rejected FEFO assistant canvas link")

	_clear_fefo_run_artifact_links(run_doc)


def persist_agent_dashboard(
	run_doc, inst, html: str, *, title=None, description=None, set_on_run: bool = True, owner_override=None
) -> str:
	"""Create ONE ``Jarvis Dashboard`` from a self-contained HTML document and
	(by default) link it on the Run.

	Written server-side with ignore_permissions and re-homed to the human
	``inst.owner`` — the SAME identity convention as the Run/Finding rows (owner =
	the installer, so it appears in THEIR Dashboards list next to the run), not
	the (possibly service-account) run_as_user. User-scoped, Static (no live
	sources → no query specs that could leak rule shape; the summary is
	self-contained). The controller enforces the html/title caps + CSP contract.
	Returns the new dashboard name.

	PP-4: ``owner_override`` re-homes the saved dashboard to the reviewer while the
	installation is in shadow (so ``_validate_scope`` pins ``target_user`` to the
	reviewer and the owner surface never shows a shadow dashboard); it defaults to
	the installer owner for a live installation."""
	owner = owner_override or inst.owner
	listing_title = frappe.db.get_value(LISTING, run_doc.agent, "title") or run_doc.agent
	dash_title = (title or "").strip()[:140] or _default_dashboard_title(run_doc, listing_title)

	doc = frappe.get_doc(
		{
			"doctype": DASHBOARD,
			"dashboard_title": dash_title,
			"description": (description or "").strip()[:255] or None,
			"html": html,
			"scope": "User",
			# "Custom", not "Jarvis": an agent-run dashboard is bespoke, not a
			# builder canvas. Its body is either _fallback_dashboard_html (this
			# module's own hardcoded inline-styled attestation layout, with
			# --jarvis-* fallbacks) or delegate-AUTHORED html that never saw the
			# dashboards skill's theme cheatsheet - and either way the PP-4 shadow
			# banner is injected into it server-side. None of that can satisfy a
			# curated theme's design rules, so claiming one would make every run
			# fail to save. Custom relaxes the design rules while keeping the
			# safety bans (@font-face, external URLs) absolute.
			"theme": "Custom",
			"source_conversation": run_doc.get("conversation") or "",
		}
	)
	# Pre-set owner so the controller pins target_user to the human owner (its
	# _validate_scope reads self.owner, set before insert). ignore_permissions —
	# trusted server infrastructure, exactly like the Finding rows above.
	doc.owner = owner
	doc.flags.ignore_permissions = True
	doc.insert(ignore_permissions=True)
	# Frappe stamps the active session user as ``owner`` on insert, even when a
	# trusted server caller pre-set a different owner.  Re-home both the owner and
	# User-scope target so a fallback never lands on a run-as account's dashboard
	# surface by accident.
	if owner and frappe.db.get_value(DASHBOARD, doc.name, "owner") != owner:
		frappe.db.set_value(
			DASHBOARD,
			doc.name,
			{"owner": owner, "target_user": owner},
			update_modified=False,
		)
	if set_on_run:
		frappe.db.set_value(RUN, run_doc.name, "dashboard", doc.name, update_modified=False)
	return doc.name


def _visibility_coverage_note(visibility_state: str) -> str:
	"""Customer-safe explanation for a receipt that cannot prove full HR view."""
	if visibility_state == "sliced":
		return "The scheduled user sees only part of the HR data; this is not a complete workforce result."
	return "HR visibility could not be verified for this run; this is not a complete workforce result."


def persist_visibility_fallback(
	run_doc,
	inst,
	visibility_state: str,
	*,
	findings: list | None = None,
	counts: dict | None = None,
	coverage_note: str | None = None,
	advisory_findings_count: int = 0,
	integrity_digest: str | None = None,
) -> str:
	"""Replace or create the one safe dashboard for a restricted run.

	A delegate-authored dashboard must never survive a sliced or unverified
	receipt.  If this run already owns a dashboard, replace its body in place so
	it cannot remain readable from the dashboard list during terminal writeback.
	An untrusted link is detached rather than edited; then a new server dashboard
	is created.  This helper intentionally accepts no delegate HTML.
	"""
	if visibility_state not in ("sliced", "unknown"):
		raise ValueError("visibility fallback requires sliced or unknown state")
	findings = list(findings or [])
	counts = counts or {"blocker": 0, "warning": 0, "note": 0}
	note = coverage_note or _visibility_coverage_note(visibility_state)
	listing_title = frappe.db.get_value(LISTING, run_doc.agent, "title") or run_doc.agent
	title = _default_dashboard_title(run_doc, listing_title)
	html = _fallback_dashboard_html(
		title,
		findings,
		counts,
		note,
		result_state="partial",
		advisory_findings_count=advisory_findings_count,
		integrity_digest=integrity_digest,
	)
	visibility_owner = _visibility_owner(inst)
	dashboard_name = frappe.db.get_value(RUN, run_doc.name, "dashboard")
	if dashboard_name and frappe.db.exists(DASHBOARD, dashboard_name):
		# The only dashboard we may overwrite is one the run itself created.  The
		# source conversation is server-stamped by persist_agent_dashboard; an
		# arbitrary dashboard link must be detached, never repurposed.
		source = frappe.db.get_value(DASHBOARD, dashboard_name, "source_conversation") or ""
		if source == (run_doc.get("conversation") or ""):
			# A saved delegate dashboard is static, but clear any unexpected child
			# sources/filters before repurposing it.  A safe fallback must never keep
			# a stale live-data path from an earlier artifact.
			frappe.db.delete("Jarvis Dashboard Source", {"parent": dashboard_name})
			frappe.db.delete("Jarvis Dashboard Filter", {"parent": dashboard_name})
			frappe.db.set_value(
				DASHBOARD,
				dashboard_name,
				{
					"dashboard_title": title,
					"description": note[:255],
					"html": html,
					"scope": "User",
					"target_role": None,
					"target_user": visibility_owner,
					"theme": "Custom",
					"dashboard_type": "Static",
				},
				update_modified=False,
			)
			_reassign_owner(DASHBOARD, dashboard_name, visibility_owner)
			return dashboard_name
	frappe.db.set_value(RUN, run_doc.name, "dashboard", None, update_modified=False)
	return persist_agent_dashboard(
		run_doc,
		inst,
		html,
		title=title,
		description=note[:255],
		owner_override=visibility_owner,
	)


def _notify_owner_dashboard(
	owner: str,
	run_name: str,
	dashboard_name: str,
	agent_title: str,
	status: str,
	findings_count: int,
	blocker_count: int,
	coverage_note: str = "",
	advisory_findings_count: int = 0,
) -> None:
	"""Best-effort bell notification to the human owner that a run finished + a
	dashboard is ready to open. Never raises."""
	if not owner or owner in ("Administrator", "Guest"):
		return
	try:
		# a data-gap run reads status "completed" but left coverage gaps: the bell must not
		# read identical to a genuinely clean run's — "completed with issues" whenever a
		# coverage_note is present (mirrors the activity ``run_action`` / frontend coverageWarned).
		if status not in ("completed", "partial"):
			verb = "finished"
		elif coverage_note or status == "partial":
			verb = "completed with issues"
		else:
			verb = "completed"
		frappe.get_doc(
			{
				"doctype": "Notification Log",
				"for_user": owner,
				"type": "Alert",
				# advisory findings are non-attesting: the bell counts only ACTIONABLE
				# (non-advisory) findings so an advisory-only run never reads like real exceptions;
				# any advisory items are named separately.
				"subject": f"{agent_title or 'Agent'} run {verb}: "
				f"{max(0, findings_count - advisory_findings_count)} finding(s), "
				f"{blocker_count} blocker(s)"
				+ (f" (+{advisory_findings_count} advisory)" if advisory_findings_count else ""),
				"email_content": "Your agent finished a run. Open its findings dashboard from the "
				"run, or the Dashboards page.",
				"document_type": DASHBOARD,
				"document_name": dashboard_name,
			}
		).insert(ignore_permissions=True)
	except Exception:
		pass


def _fingerprint(rule_id, ref_doctype, ref_name, record_scope=None) -> str:
	"""Stable dedupe key for a finding — identity only (rule + the doc it hit),
	NOT the amount (which can drift run to run while it stays the same finding)."""
	raw = "|".join([str(rule_id or ""), str(ref_doctype or ""), str(ref_name or "")])
	if record_scope:
		import json

		raw += "|" + json.dumps(record_scope, sort_keys=True, separators=(",", ":"))
	return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def _record_scope(raw):
	"""Use the record boundary saved by the launcher, never a delegate claim."""
	import json

	try:
		value = json.loads(raw or "{}").get("record_scope")
		if isinstance(value, dict) and all(value.get(k) for k in ("doctype", "name")):
			return {k: str(value[k]) for k in ("doctype", "name")}
	except (ValueError, TypeError, AttributeError):
		pass
	return None


def _safe_date(value):
	if not value:
		return None
	try:
		return getdate(value)
	except Exception:
		return None


def _reassign_owner(doctype: str, name: str, owner: str) -> None:
	"""Hand a server-inserted (ignore_permissions) row to the installation owner
	so ``if_owner`` shows it to the right customer only — mirrors macros.py."""
	if owner and owner != frappe.session.user:
		frappe.db.set_value(doctype, name, "owner", owner, update_modified=False)


# --------------------------------------------------------------------------- #
# Phase 3 — delegate findings writeback (A16 coverage-scoped auto-resolve +
# A17 watermark recheck). The container evaluator computes the findings; this is
# the DETERMINISTIC bench-side persister the ``record_agent_run`` tool calls once
# the caller's session_key has been resolved to a running Run + validated. Its
# auto-resolve is coverage-scoped and gated (drift / scoped / under-read), so it
# never silently closes real blockers a chunk-scoped/partial run never observed.
# --------------------------------------------------------------------------- #
def _parse_legacy_coverage(st: str) -> tuple[str, str | None, str]:
	"""Map a legacy free-string per-token coverage value to
	``(state, reason_code_or_None, detail)``. Handles ``evaluated``,
	``not_evaluable`` / ``not_evaluable(<reason>)``, ``truncated`` and any other
	free string (treated as a not_evaluable whose raw text is preserved as
	``detail`` so PP-3 fail-safe coercion keeps it)."""
	if st == "evaluated":
		return "evaluated", None, ""
	if st.startswith("truncated"):
		return "truncated", "run_truncated_watermark", ""
	if st.startswith("not_evaluable"):
		inner = ""
		if "(" in st and st.endswith(")"):
			inner = st[st.index("(") + 1 : -1].strip()
		return "not_evaluable", (inner or None), ""
	# an unrecognised free string — keep it, let coerce_reason_code preserve it.
	return "not_evaluable", st, ""


# PP-3: each placeholdered reason-code template names ONE substitution key; the
# typed coverage manifest's ``detail`` is the concrete subject that fills it (the
# app name, the setting, the doctype, ...). Threading it here — with a neutral noun
# when the evaluator supplied no detail — is what stops the LITERAL ``{app}`` /
# ``{setting}`` brace-string leaking to the customer in the coverage-gap remediation
# text (``remediation_for`` called with no fmt renders the raw, unsubstituted brace).
_REASON_PLACEHOLDER = {
	"app_absent_or_ineligible": ("app", "the required app"),
	"configuration_missing": ("setting", "the required setting"),
	"record_coverage_insufficient": ("records", "records"),
	"source_stale": ("source", "source"),
	"external_evidence_absent": ("evidence", "the required evidence"),
	"unsupported_customisation": ("doctype", "this doctype"),
}


# Words that make a ``detail`` a sentence rather than the short subject a template slot
# expects ("Stock Settings", "erpnext"). Evaluators send both.
_SENTENCE_WORDS = frozenset(
	("is", "are", "was", "were", "has", "have", "had", "did", "does", "do", "not", "no", "cannot", "could")
)


def _is_subject(detail: str) -> bool:
	words = detail.rstrip(".").split()
	return 0 < len(words) <= 4 and not any(w.lower() in _SENTENCE_WORDS for w in words)


def _remediation_text(reason_code: str, detail: str = "") -> str:
	"""Customer-facing PP-3 remediation for a reason code, with its ``{...}``
	placeholder filled from the typed manifest ``detail`` (a neutral noun when the
	evaluator supplied none) so a literal ``{app}`` / ``{setting}`` brace NEVER
	reaches the customer. Reason codes without a placeholder pass straight through.

	A ``detail`` that is a whole sentence ("The evaluator scope did not match ...")
	is not spliced into the slot, which read "A customisation on The evaluator scope
	... is not supported by this check": the slot takes the neutral noun and the
	sentence follows on its own."""
	slot = _REASON_PLACEHOLDER.get(reason_code)
	if not slot:
		return cr.remediation_for(reason_code)
	key, default = slot
	detail = (detail or "").strip()
	if not detail or _is_subject(detail):
		return cr.remediation_for(reason_code, **{key: detail or default})
	sentence = detail if detail.endswith((".", "!", "?")) else detail + "."
	return f"{cr.remediation_for(reason_code, **{key: default})} {sentence}"


def _parse_token_json(raw) -> set:
	"""Parse an id-only token JSON array from a listing field into a set of str tokens;
	NULL / empty / malformed / non-list -> empty set (fail-safe, never raises)."""
	import json as _json

	if not raw:
		return set()
	try:
		parsed = _json.loads(raw)
	except Exception:
		return set()
	return {str(t) for t in parsed if t} if isinstance(parsed, list) else set()


def _listing_token_sets(agent: str) -> tuple[set, set]:
	"""``(coverage_tokens, advisory_tokens)`` for the agent's ``Jarvis Agent Listing``.

	``coverage_tokens = rule_tokens − advisory_tokens`` is the AUTHORITATIVE PP-2
	required-check set (the tokens that gate the clean/partial verdict). ``advisory_tokens``
	is the NON-gating subset — valid for findings but exempt from the coverage verdict AND
	the clean-attestation count. Advisory is intersected with rule_tokens (``& rule``) so a
	stray advisory id OUTSIDE rule_tokens is ignored (it would be dropped by the writeback
	anyway). NOTE: this intersection is NOT a disjointness guard — an advisory id that IS a
	statutory coverage id would still be subtracted from coverage here. That disjointness
	(advisory ∩ statutory-coverage = ∅) is enforced AUTHORITATIVELY at the moat choke point
	(``export_registry._token_sets`` fails loud on overlap); this bench path trusts the
	vendored ``rule_tokens``/``advisory_tokens`` to have come faithfully from that export
	(the sync logs a warning if the vendored advisory set is not a subset of rule_tokens).
	Empty for operators / legacy agents (no rule tokens -> no coverage bar; advisory_tokens
	defaults [] so every existing agent's coverage set is byte-identical to its rule_tokens)."""
	row = frappe.db.get_value(LISTING, agent, ["rule_tokens", "advisory_tokens"], as_dict=True) or {}
	rule = _parse_token_json(row.get("rule_tokens"))
	advisory = _parse_token_json(row.get("advisory_tokens")) & rule
	return (rule - advisory, advisory)


def _listing_rule_tokens(agent: str) -> set:
	"""The agent's PP-2 required-coverage set — ``rule_tokens − advisory_tokens`` (see
	``_listing_token_sets``). Sourcing the required tokens from the listing (NOT from the
	writeback-supplied coverage keys) is what stops a delegate under-reporting its coverage to
	earn a false ``evaluated_clean``. Advisory tokens are DELIBERATELY excluded here — they are
	non-attesting (a finding, never a required check)."""
	return _listing_token_sets(agent)[0]


def _listing_advisory_tokens(agent: str) -> set:
	"""The agent's advisory (non-attesting) token set — see ``_listing_token_sets``. A finding
	whose token is in here is stamped ``advisory`` and exempted from the clean-attestation gate
	and ``blocker_count``."""
	return _listing_token_sets(agent)[1]


def _coverage_summary(coverage: dict) -> tuple[set, list]:
	"""Resolve the per-check coverage manifest into
	``(fully-evaluated token set, [typed not_evaluable/truncated notes])`` (PP-3).

	Each manifest value is either the typed form
	``{state, reason_code, detail}`` or the legacy string form
	``{token: "evaluated"|"not_evaluable(reason)"|"truncated"}``. A non-``evaluated``
	token yields a typed note dict carrying the closed PP-3 ``reason_code`` (an
	unknown code is coerced to ``unsupported_customisation`` with the raw string in
	``detail`` — never dropped) plus its customer remediation, retryability and
	support routing, so the dashboard / support UI / telemetry all read one shape."""
	evaluated, notes = set(), []
	for token, raw in (coverage or {}).items():
		if isinstance(raw, dict):
			state = str(raw.get("state") or "")
			reason_raw = raw.get("reason_code")
			detail = str(raw.get("detail") or "")
		else:
			state, reason_raw, detail = _parse_legacy_coverage(str(raw or ""))
		if state == "evaluated":
			evaluated.add(token)
			continue
		if not state and reason_raw is None and not detail:
			continue  # empty / unset token — no coverage signal
		code, coerced_detail = cr.coerce_reason_code(reason_raw)
		detail = detail or coerced_detail
		notes.append(
			{
				"token": token,
				"state": state or "not_evaluable",
				"reason_code": code,
				"detail": detail,
				"remediation": _remediation_text(code, detail),
				"retryable": cr.is_retryable(code),
				"routing": cr.routing_for(code),
			}
		)
	return evaluated, notes


def _watermark_drift(run_doc, scope: dict) -> bool:
	"""A17: recompute {count, max(modified)} over the scope's GL as-of window and
	compare to the watermark stamped at launch. True when the GL changed mid-scan
	(a backdated JV between two chunk fetches) so the run must NOT read as
	``completed``. No stamped watermark / no scope -> no drift signal (False)."""
	from jarvis.chat.operator_review import AGENTS as REVIEW_OPERATORS

	if run_doc.get("agent") in REVIEW_OPERATORS:
		return False
	stamped_count = run_doc.get("wm_row_count")
	company = (scope or {}).get("company")
	to_date = (scope or {}).get("to_date")
	if stamped_count is None or not company or not to_date:
		return False
	try:
		wm = frappe.db.sql(
			"""select count(*) n, max(modified) m from `tabGL Entry`
			   where company = %(company)s and posting_date <= %(to_date)s""",
			{"company": company, "to_date": to_date},
			as_dict=True,
		)[0]
	except Exception:
		return False
	if int(wm.n or 0) != int(stamped_count or 0):
		return True
	stamped_mod = run_doc.get("wm_gl_max_modified")
	new_mod = wm.m
	if bool(stamped_mod) != bool(new_mod):
		return True
	if stamped_mod and new_mod:
		from frappe.utils import get_datetime

		return get_datetime(stamped_mod) != get_datetime(new_mod)
	return False


_VISIBILITY_UNSET = object()


def _run_session_user(run_doc) -> str:
	"""Return the server-bound run-as identity, never an installation fallback."""
	key = (run_doc.get("session_key") or "").strip()
	if not key:
		return ""
	user = frappe.db.get_value(SESSION, {"session_key": key}, "user")
	return user.strip() if isinstance(user, str) else ""


def visibility_receipt_state(run_doc, inst) -> str | None:
	"""Return ``complete``, ``sliced``, ``unknown``, or no extra policy.

	A reviewed registry ``visibility_domain`` activates this gate.  The receipt is
	checked against the immutable launch profile and, for a clean launch, against
	a fresh server profile for the identity bound to the live run session.  The
	delegate never receives either object.  Any missing, malformed, or changed
	fact is ``unknown`` and the caller must treat the result as partial.
	"""
	from jarvis.chat.agent_catalog import registry_visibility_domain
	from jarvis.chat.agent_visibility import make_visibility_receipt, parse_visibility_receipt

	domain = registry_visibility_domain(run_doc.get("agent") or inst.get("agent"))
	raw_receipt = run_doc.get("visibility_receipt_json")
	if domain is None:
		# The catalog is mutable, but a receipt means this run launched under a
		# reviewed policy.  A later catalog rollback/removal must not silently turn
		# that protected run back into the legacy measurement classifier.
		return "unknown" if raw_receipt else None
	receipt = parse_visibility_receipt(raw_receipt, domain)
	if receipt is None:
		return "unknown"
	state = receipt["state"]
	if state != "complete":
		# A sliced or unknown launch can never become clean in flight.
		return state

	# The receipt must still match the server-captured launch profile.  A durable
	# complete bit is not enough: it must carry the profile digest that produced it.
	launch = make_visibility_receipt(run_doc.get("permission_profile"), domain)
	if launch.get("state") != "complete" or launch.get("profile_hash") != receipt.get("profile_hash"):
		return "unknown"

	# The session row is the launch's server-side identity binding.  Do not use the
	# mutable installation.run_as_user as a fallback: a missing session cannot prove
	# who the delegate was and therefore cannot prove complete visibility.
	run_as_user = _run_session_user(run_doc)
	if not run_as_user:
		return "unknown"
	try:
		from jarvis.chat.agent_scheduler import _permission_profile

		current_profile = _permission_profile(run_as_user)
	except Exception:
		frappe.log_error(
			title=f"jarvis agent: visibility profile refresh failed: {run_doc.name}",
			message=frappe.get_traceback(),
		)
		return "unknown"
	current = make_visibility_receipt(current_profile, domain)
	if current.get("state") != "complete" or current.get("profile_hash") != receipt.get("profile_hash"):
		return "unknown"
	return "complete"


def _scoped_visibility(run_doc, inst, *, visibility_state=_VISIBILITY_UNSET) -> bool:
	"""Return whether this run must be treated as record-scoped.

	A reviewed receipt policy is authoritative when present.  Otherwise payroll
	keeps its existing two-fact launch-profile + scope rule and other domains keep
	the established profile-then-installation fallback.
	"""
	import json as _json

	from jarvis.chat.agent_catalog import registry_domain
	from jarvis.chat.agent_visibility import exact_bool, is_payroll_domain, profile_scoped_visibility
	from jarvis.chat.operator_review import AGENTS as REVIEW_OPERATORS

	if visibility_state is _VISIBILITY_UNSET:
		visibility_state = visibility_receipt_state(run_doc, inst)
	if visibility_state is not None:
		return visibility_state != "complete"
	if run_doc.get("agent") in REVIEW_OPERATORS:
		return False
	domain = registry_domain(run_doc.get("agent") or inst.get("agent"))
	profile_state = profile_scoped_visibility(run_doc.get("permission_profile"), domain)
	if is_payroll_domain(domain):
		try:
			scope = _json.loads(run_doc.get("scope_json") or "{}")
		except (TypeError, ValueError):
			scope = {}
		persisted_state = exact_bool(scope.get("scoped_visibility")) if isinstance(scope, dict) else None
		# Only the pair (profile=False, persisted=False) proves a complete payroll
		# view. It also prevents a delegate's later writeback from widening a run.
		return not (profile_state is False and persisted_state is False)
	if profile_state is True:
		return True
	# Preserve the legacy non-payroll fallback exactly.
	return bool(inst.get("scoped_visibility"))


def _rowcount_shortfall(run_doc, rows_consumed) -> bool:
	"""FIX 6: did the evaluator actually READ the ledger? The watermark stamped at
	launch (``wm_row_count`` — count of in-scope GL entries) proves whether the
	ledger is non-empty. If the evaluator reports it consumed ZERO rollup rows while
	the watermark shows rows exist, its fetch under-read: a green, zero-finding run
	that would otherwise auto-resolve real blockers it never observed. Force partial
	+ skip auto-resolve.

	Only the ZERO-read is gated. A per-account rollup count is NOT magnitude-
	comparable to the GL-entry watermark (cancelled + pre-period entries legitimately
	differ), so a non-zero count is deliberately not asserted equal — that would be a
	false-positive machine. ``rows_consumed=None`` (a delegate/evaluator that does not
	yet report it) means "cannot reconcile", never a false shortfall."""
	from jarvis.chat.operator_review import AGENTS as REVIEW_OPERATORS

	if run_doc.get("agent") in REVIEW_OPERATORS:
		return False
	stamped = run_doc.get("wm_row_count")
	if stamped is None:
		return False
	try:
		if int(stamped) <= 0:
			return False  # empty (or unknown) ledger — nothing to under-read
	except (TypeError, ValueError):
		return False
	if rows_consumed is None:
		return False
	try:
		return int(rows_consumed) <= 0
	except (TypeError, ValueError):
		return False


def _negative_stock_scope_rejection_coverage(tokens: set) -> dict:
	"""Return a fail-closed coverage envelope for an untrusted writeback scope."""
	return {
		token: {
			"state": "not_evaluable",
			"reason_code": "unsupported_customisation",
			"detail": _NEGATIVE_STOCK_SCOPE_REJECTION,
		}
		for token in tokens
	}


def clear_untrusted_negative_stock_artifacts(run_doc, inst) -> None:
	"""Delete a proven wrong-scope delegate dashboard or refuse finalization.

	A dashboard can be saved before writeback. Only the exact Run conversation and
	the installation's current or prior visibility owner prove that the linked
	dashboard belongs to this run. If that proof or deletion is unavailable, do not
	finalize the rejected output: deleting an arbitrary dashboard is unsafe, while
	letting a possibly wrong-scope dashboard survive as a completed run is a leak.
	"""
	dashboard_name = str(run_doc.get("dashboard") or "").strip()
	if not dashboard_name:
		frappe.db.set_value(
			RUN,
			run_doc.name,
			{"dashboard": None, "canvas_ref": None, "integrity_digest": None},
			update_modified=False,
		)
		return
	conversation = str(run_doc.get("conversation") or "").strip()
	owners = {
		str(value).strip() for value in (inst.get("owner"), inst.get("reviewer")) if str(value or "").strip()
	}
	if not conversation or not owners:
		raise frappe.ValidationError("could not safely remove rejected dashboard output")
	try:
		dashboard = frappe.db.get_value(
			DASHBOARD,
			dashboard_name,
			["name", "source_conversation", "owner", "target_user"],
			as_dict=True,
		)
	except Exception as error:
		frappe.log_error(
			title="jarvis agent: rejected dashboard provenance lookup failed",
			message=frappe.get_traceback(),
		)
		raise frappe.ValidationError("could not safely remove rejected dashboard output") from error
	if dashboard and (
		dashboard.get("source_conversation") != conversation
		or dashboard.get("owner") != dashboard.get("target_user")
		or dashboard.get("owner") not in owners
	):
		frappe.logger("jarvis.agent_runs").warning(
			"refused to delete a dashboard without negative-stock run provenance"
		)
		raise frappe.ValidationError("could not safely remove rejected dashboard output")
	if dashboard:
		try:
			frappe.delete_doc(DASHBOARD, dashboard.name, ignore_permissions=True, force=True)
		except Exception:
			try:
				frappe.db.delete(DASHBOARD, {"name": dashboard.name})
			except Exception as error:
				frappe.log_error(
					title="jarvis agent: rejected dashboard removal failed",
					message=frappe.get_traceback(),
				)
				raise frappe.ValidationError("could not safely remove rejected dashboard output") from error
	frappe.db.set_value(
		RUN,
		run_doc.name,
		{"dashboard": None, "canvas_ref": None, "integrity_digest": None},
		update_modified=False,
	)
	run_doc.dashboard = None


def record_delegate_run(
	run,
	installation,
	findings: list,
	*,
	coverage: dict | None = None,
	scope: dict | None = None,
	truncated: bool = False,
	partial: bool = False,
	dropped: list | None = None,
	canvas_ref: str | None = None,
	integrity_digest: str | None = None,
	dashboard: str | None = None,
	rows_consumed: int | None = None,
):
	"""Persist a delegate's evaluator findings onto its running Run (A16/A17).

	``run`` is the already-resolved ``running`` Jarvis Agent Run (the tool
	resolves it from the caller's session_key). ``findings`` are the VALIDATED
	rows (each ``{token, ref_doctype, ref_name, amount, severity, note}`` —
	invalid rows already dropped by the tool and passed as ``dropped``).
	``coverage`` is the per-rule manifest; ``scope`` the resolved run scope
	(carries ``company`` stamped on every Finding + used to scope auto-resolve and
	recompute the watermark). ``partial`` preserves a trusted evaluator's
	completed-subset result and blocks auto-resolution. Returns the reloaded Run
	doc.
	"""
	import json as _json

	inst = installation if hasattr(installation, "owner") else frappe.get_doc(INSTALLATION, installation)
	run_doc = run if hasattr(run, "name") else frappe.get_doc(RUN, run)
	# PP-4: WHO the persisted run/findings/dashboard are re-homed to for read
	# visibility — the reviewer while shadow, the installer once live. The row
	# ``owner`` is the single axis the agent permission hooks scope on, so this
	# reassignment IS the shadow-visibility enforcement (owner cannot read shadow
	# output; the named reviewer can). Every read path below MUST filter/re-home
	# on visibility_owner, not inst.owner directly, or a reviewer != owner
	# installation silently breaks dedupe/auto-resolve (#454).
	shadow = (inst.get("activation_state") or "shadow") == "shadow"
	visibility_owner = _visibility_owner(inst)
	agent = inst.agent
	# PP-2 coverage set (gates the verdict) + the advisory set (non-attesting findings),
	# read ONCE. A finding whose token is advisory is stamped ``advisory`` and exempted
	# from the clean gate + blocker_count; advisory tokens are excluded from required_tokens.
	required_coverage_tokens, advisory_token_set = _listing_token_sets(agent)
	coverage = coverage or {}
	scope = scope if isinstance(scope, dict) else {}
	dropped = dropped or []
	partial = bool(partial)
	scope_rejected = False
	if agent == NEGATIVE_STOCK_AGENT:
		# ``record_delegate_run`` is also a server-side API. Normalize its scope
		# before ANY side effect (finding company, watermark, or A16) so a direct
		# caller cannot retain a trusted Run snapshot while persisting data for a
		# different company/date/Warehouse boundary.
		from jarvis.chat.agent_scope import negative_stock_output_scope

		try:
			stamped = _json.loads(frappe.db.get_value(RUN, run_doc.name, "scope_json") or "{}")
		except Exception:
			stamped = {}
		trusted_scope = negative_stock_output_scope(stamped)
		submitted_scope = negative_stock_output_scope(scope)
		if trusted_scope is None or submitted_scope != trusted_scope:
			scope_rejected = True
			findings = []
			coverage = _negative_stock_scope_rejection_coverage(required_coverage_tokens)
			scope = trusted_scope or {}
			rows_consumed = None
			canvas_ref = None
			integrity_digest = None
			dashboard = None
			dropped.append(
				{
					"ref_doctype": "Warehouse",
					"ref_name": (trusted_scope or {}).get("record_scope", {}).get("name") or "?",
					"reason": "scope did not match server-stamped Warehouse boundary",
				}
			)
			clear_untrusted_negative_stock_artifacts(run_doc, inst)
		else:
			# Strip model-only keys before all downstream persistence decisions.
			scope = trusted_scope
	if agent == FEFO_AGENT:
		# FEFO may run company-wide only when the launch stamp omitted the leaf.
		# Compare the full safe projection, then revalidate any stamped leaf as the
		# immutable run-as user and its opaque native-visibility proof before
		# findings or artifacts can be persisted.
		from jarvis.chat.agent_scope import fefo_output_scope, fefo_stamped_scope, fefo_stamped_scope_as_user

		try:
			stamped = _json.loads(frappe.db.get_value(RUN, run_doc.name, "scope_json") or "{}")
		except Exception:
			stamped = {}
		trusted_scope = fefo_stamped_scope(stamped)
		submitted_scope = fefo_output_scope(scope)
		scope_mismatch = trusted_scope is None or submitted_scope != trusted_scope
		# Recompute even when evaluator output is forged. Terminal cleanup must know
		# whether the server proof is stale; it cannot infer that from model scope.
		try:
			fresh_scope = fefo_stamped_scope_as_user(
				stamped,
				_fefo_run_as_user(run_doc),
				run_doc.get("fefo_visibility_proof_json"),
			)
		except Exception:
			fresh_scope = None
		proof_invalid = fresh_scope is None
		scope_rejected = scope_mismatch or proof_invalid
		if not scope_rejected:
			trusted_scope = fresh_scope
		if scope_rejected:
			findings = []
			coverage = _fefo_scope_rejection_coverage(required_coverage_tokens)
			scope = fefo_stamped_scope(stamped) or {}
			rows_consumed = None
			canvas_ref = None
			integrity_digest = None
			dashboard = None
			dropped.append(
				{
					"ref_doctype": "Warehouse",
					"ref_name": (scope.get("record_scope") or {}).get("name") or "?",
					"reason": "scope did not match server-stamped FEFO boundary",
				}
			)
			clear_untrusted_fefo_artifacts(run_doc, inst, proof_must_be_invalid=proof_invalid)
		else:
			scope = trusted_scope
	company = (scope.get("company") or "").strip()
	negative_stock_run_scope = scope.get("record_scope") if agent == NEGATIVE_STOCK_AGENT else None
	fefo_run_scope = scope if agent == FEFO_AGENT else None
	# Internal callers may retain a Run object from before the launch stamp was
	# saved. Use the same persisted boundary as the stock and FEFO guards above.
	launch_scope_json = frappe.db.get_value(RUN, run_doc.name, "scope_json")
	record_scope = _record_scope(launch_scope_json)
	try:
		stamp = _json.loads(launch_scope_json or "{}")
		if not isinstance(stamp, dict):
			stamp = {}
	except (TypeError, ValueError):
		stamp = {}
	# Older delegates omit the new clock key. An explicit different instant (or
	# an instant with no launch stamp) must not create or resolve findings.
	clock_mismatch = any(
		scope.get(key) is not None and str(scope[key]) != str(stamp.get(key) or "")
		for key in ("report_date", "report_datetime", "execution_user")
	)
	record_mismatch = bool(record_scope) and not (
		scope.get("record_scope") == record_scope
		and all(
			str(scope.get(k) or "") == str(stamp.get(k) or "")
			for k in (
				"company",
				"from_date",
				"to_date",
				"report_date",
				"prior_period_from",
				"prior_period_to",
			)
		)
	)
	scope_mismatch = clock_mismatch or record_mismatch
	if scope_mismatch:
		dropped = [
			*dropped,
			*[
				{
					"ref_doctype": f.get("ref_doctype"),
					"ref_name": f.get("ref_name"),
					"reason": "assessment scope mismatch",
				}
				for f in findings or []
			],
		]
		findings = []
		coverage = {
			token: {
				"state": "not_evaluable",
				"reason_code": "unsupported_customisation",
				"detail": "assessment record or period scope",
			}
			for token in required_coverage_tokens
		}
		dashboard = canvas_ref = integrity_digest = None

	# Collapse this run's findings by fingerprint (token + doc identity), so a doc
	# flagged twice by one rule is ONE finding and counts stay consistent.
	by_fp: dict = {}
	for f in findings or []:
		token = f.get("token") or f.get("rule_id")
		fp = _fingerprint(token, f.get("ref_doctype"), f.get("ref_name"), record_scope)
		by_fp.setdefault(fp, f)
	seen_fps = set(by_fp)

	counts = {"blocker": 0, "warning": 0, "note": 0}
	advisory_count = 0
	for fp, f in by_fp.items():
		token = f.get("token") or f.get("rule_id")
		# ADVISORY is derived from the listing's advisory_tokens (the trusted synced manifest),
		# NEVER from the model's payload — a delegate cannot self-declare a finding non-attesting.
		advisory = token in advisory_token_set
		sev = f.get("severity") or "note"
		# An advisory finding is non-attesting; it must never carry blocker severity (which would
		# leak into blocker_count / the must-block badge). Coerce a mislabelled advisory blocker
		# down to warning and log it (defence beside the clean-gate exemption).
		if advisory and sev == "blocker":
			frappe.logger("jarvis.agent_runs").warning(
				f"advisory finding {agent}/{token} carried blocker severity; coerced to warning"
			)
			sev = "warning"
		counts[sev] = counts.get(sev, 0) + 1
		if advisory:
			advisory_count += 1
		title, note = finding_text(f)

		existing = frappe.db.get_value(
			FINDING,
			{"owner": visibility_owner, "agent": agent, "fingerprint": fp, "state": "open"},
			["name", "title", "detail_md"],
			as_dict=True,
		)
		if existing:
			updates = {"last_seen_run": run_doc.name}
			if not (existing.get("detail_md") or "").strip() and note:
				updates["detail_md"] = note
				fallback_title, _ = finding_text(
					{"ref_doctype": f.get("ref_doctype"), "ref_name": f.get("ref_name")}
				)
				if not (existing.get("title") or "").strip() or existing.title == fallback_title:
					updates["title"] = title
			frappe.db.set_value(FINDING, existing.name, updates, update_modified=False)
			continue

		# PP-1: the epistemic class + its class-conditional metadata, already
		# validated by the tool (result_class in-enum, never confirmed_outcome, and
		# the required candidate/legal fields present). Persisted verbatim; the
		# controller set-once guard makes result_class immutable thereafter, and
		# confirmation_status stays ``unconfirmed`` until the PP-5 ledger moves it.
		result_class = f.get("result_class")
		fd = frappe.get_doc(
			{
				"doctype": FINDING,
				"run": run_doc.name,
				"agent": agent,
				# A2: the OPAQUE rule token lives in rule_id — the real rule_id / catalog
				# identifier never reaches the bench; fingerprint dedup keeps working.
				"rule_id": token or "",
				"severity": sev,
				"result_class": result_class,
				# derived from the listing advisory_tokens (never model-supplied) — a
				# non-attesting worklist signal, exempt from the clean gate + blocker_count.
				"advisory": 1 if advisory else 0,
				# A2: authored, outcome-level text only (the evaluator's fixed-template
				# note). No as-coded threshold / carve-out text.
				"title": title,
				"detail_md": note,
				"section": f.get("section") or "",
				"effective_date": _safe_date(f.get("effective_date")),
				# derived_candidate metadata (empty for other classes).
				"confidence": f.get("confidence"),
				"match_basis": f.get("match_basis") or "",
				"false_positive_path": f.get("false_positive_path") or "",
				# legal_scenario metadata (empty for other classes).
				"rule_version": f.get("rule_version") or "",
				"assumptions": f.get("assumptions") or "",
				"known_exceptions": f.get("known_exceptions") or "",
				"source": f.get("source") or "",
				"reviewer": f.get("reviewer") or None,
				"ref_doctype": f.get("ref_doctype") or "",
				"ref_name": f.get("ref_name") or "",
				# A16: stamp the company scope so a Company-B run never auto-resolves a
				# Company-A finding; empty legacy rows are exempt until re-seen.
				"company": company or None,
				"amount": f.get("amount") or 0,
				"disclaimer": f.get("disclaimer") or "",
				"fingerprint": fp,
				"state": "open",
				"first_seen_run": run_doc.name,
				"last_seen_run": run_doc.name,
			}
		)
		fd.flags.ignore_permissions = True
		fd.insert()
		# PP-4: re-home to the reviewer while shadow (visibility_owner), the installer
		# once live — the row owner is what the finding read path gates on.
		_reassign_owner(FINDING, fd.name, visibility_owner)

	# --- A17 watermark recheck (FIX 2: HOISTED before the A16 gate) ------------
	# Computed BEFORE the auto-resolve loop so it can gate it: a run that observed an
	# INCONSISTENT GL snapshot (a backdated JV landing between two chunk fetches) must
	# not close prior findings on that drifted view — the same "never close on an
	# inconsistent snapshot" principle already applied to ``truncated``. Depends only
	# on run_doc + scope, so the hoist is side-effect-free.
	wm_drift = _watermark_drift(run_doc, scope)

	# --- A12 scoped-visibility recheck (FIX 1) --------------------------------
	# A record-sliced run-as identity computes numerically WRONG aggregates, so a
	# scoped run must never auto-resolve findings it could not see.  A reviewed
	# visibility receipt wins over the legacy catalog-domain classifier: it is
	# checked against the fresh server profile and is never model-visible scope.
	visibility_state = visibility_receipt_state(run_doc, inst)
	scoped = _scoped_visibility(run_doc, inst, visibility_state=visibility_state)

	# --- ledger under-read reconciliation (FIX 6) -----------------------------
	# The watermark proves the ledger is non-empty; a zero-read means the evaluator
	# fetched nothing — a green "zero findings" run that would otherwise auto-resolve
	# real blockers. Gate it.
	row_shortfall = _rowcount_shortfall(run_doc, rows_consumed)

	# --- A16 coverage-scoped auto-resolve --------------------------------------
	# HARD RULE: a run that is truncated, drift-inconsistent (A17), scope-sliced (A12)
	# or under-read auto-resolves NOTHING — its findings list is not a trustworthy
	# full view of the books, and closing an unseen blocker would be a silent
	# regression. Only findings whose token was FULLY EVALUATED this run AND that
	# belong to THIS run's company scope are eligible; empty-company legacy rows are
	# exempt.
	from jarvis.chat.operator_review import AGENTS as REVIEW_OPERATORS

	evaluated_tokens, coverage_notes = _coverage_summary(coverage)

	# PP-2 (false-clean gate): the required-check set is the agent's DECLARED
	# rule-token manifest (authoritative), NEVER the writeback-supplied coverage
	# keys — a delegate under-reporting its coverage must not be able to define its
	# own bar. A declared token the run never returned ``evaluated`` (absent from,
	# or not_evaluable in, the coverage payload) is un-evaluated required coverage:
	# it forces the run partial so an empty/narrow manifest can never read as clean.
	# ``required_coverage_tokens`` = rule_tokens − advisory_tokens (computed once above); advisory
	# tokens are deliberately NOT required coverage, so an advisory check never forces partial.
	required_tokens = required_coverage_tokens
	required_unevaluated = required_tokens - evaluated_tokens

	if (
		not truncated
		and not scope_rejected
		and not partial
		and not dropped
		and not scope_mismatch
		and not wm_drift
		and not scoped
		and not row_shortfall
		and evaluated_tokens
		and agent not in REVIEW_OPERATORS
	):
		candidates = frappe.get_all(
			FINDING,
			filters={
				"owner": visibility_owner,
				"agent": agent,
				"state": "open",
				"rule_id": ["in", list(evaluated_tokens)],
			},
			fields=["name", "fingerprint", "company", "run", "last_seen_run"],
		)
		candidate_runs = {c.last_seen_run or c.run for c in candidates if c.last_seen_run or c.run}
		run_scopes = (
			{
				r.name: _record_scope(r.scope_json)
				for r in frappe.get_all(
					RUN, filters={"name": ["in", list(candidate_runs)]}, fields=["name", "scope_json"]
				)
			}
			if candidate_runs
			else {}
		)
		prior_record_scopes = {}
		if agent in {FEFO_AGENT, NEGATIVE_STOCK_AGENT}:
			from jarvis.chat.agent_scope import fefo_stamped_scope, negative_stock_record_scope

			run_names = sorted(
				{
					str(candidate.get("last_seen_run") or "").strip()
					for candidate in candidates
					if str(candidate.get("last_seen_run") or "").strip()
				}
			)
			try:
				prior_runs = (
					frappe.get_all(
						RUN,
						filters={"name": ["in", run_names]},
						fields=["name", "scope_json", "fefo_visibility_proof_json"],
					)
					if run_names
					else []
				)
			except Exception:
				prior_runs = []
			for prior_run in prior_runs:
				try:
					prior_scope = _json.loads(prior_run.get("scope_json") or "{}")
				except Exception:
					prior_scope = {}
				if agent == NEGATIVE_STOCK_AGENT:
					prior_record_scopes[prior_run.name] = negative_stock_record_scope(
						prior_scope.get("record_scope") if isinstance(prior_scope, dict) else None
					)
					continue
				# Only replacement runs carry the server-owned marker. A legacy
				# v0.2.2 snapshot can look like the same company-wide projection,
				# but it did not produce this coverage contract and stays open. A
				# v0.4.2 marker without its opaque proof is also not an eligible
				# predecessor: it cannot establish this source-completeness lifecycle.
				from jarvis.chat.agent_scope import _fefo_visibility_proof_value

				prior_record_scopes[prior_run.name] = (
					fefo_stamped_scope(prior_scope)
					if _fefo_visibility_proof_value(prior_run.get("fefo_visibility_proof_json"))
					else None
				)
		for c in candidates:
			if run_scopes.get(c.last_seen_run or c.run) != record_scope:
				continue
			if c.fingerprint in seen_fps:
				continue  # still present this run
			# Company scope gate: only resolve a finding whose company matches this
			# run's company (both non-empty). A scopeless run, or an empty-company
			# legacy row, is left untouched (exempt) — never cross-company resolved.
			if not company or not c.company or c.company != company:
				continue
			if (
				agent == NEGATIVE_STOCK_AGENT
				and prior_record_scopes.get(c.get("last_seen_run")) != negative_stock_run_scope
			):
				continue
			if agent == FEFO_AGENT and prior_record_scopes.get(c.get("last_seen_run")) != fefo_run_scope:
				continue
			# PP-5 review provenance: an A16 coverage-scoped auto-resolve is machine,
			# not human — stamp resolution_kind + resolved_at so a coverage close is
			# forever separable from a person acknowledging the finding (which stamps
			# resolution_kind = human + resolved_by).
			frappe.db.set_value(
				FINDING,
				c.name,
				{
					"state": "resolved",
					"resolution_kind": "auto_coverage",
					"resolved_at": frappe.utils.now(),
				},
				update_modified=False,
			)

	# --- status + coverage note ------------------------------------------------
	dropped_notes = [
		f"rejected {d.get('ref_doctype', '?')}/{d.get('ref_name', '?')} ({d.get('reason', 'invalid')})"
		for d in dropped
	]
	# Execution-lifecycle ``status`` vs the coverage-verdict ``result_state`` are SEPARATE
	# axes. A run that finished executing reads ``completed`` even when it could not evaluate
	# some checks BECAUSE THE INPUT DATA IS MISSING (a data-gap reason code) — that gap is the
	# coverage verdict's job, not a lifecycle failure. ``partial`` is reserved for an execution
	# problem OR a coverage gap that needs attention (permanent code, permission slice, or a
	# truncation note). ``coverage_note`` still fires the warning on a data-gap ``completed`` run.
	execution_partial = (
		bool(truncated)
		or scope_rejected
		or partial
		or wm_drift
		or scoped
		or row_shortfall
		or bool(dropped)
		or scope_mismatch
	)
	non_data_gap = any(not cr.is_data_gap(n.get("reason_code")) for n in coverage_notes)
	status = "partial" if (execution_partial or non_data_gap) else "completed"

	# PP-2: resolve EXACTLY one coverage-verdict run_state from the DECLARED required
	# checks. ``required_tokens`` is the agent's declared manifest (resolved above, NOT the
	# writeback coverage keys, so a delegate cannot under-report to define its own bar):
	# all-required-unevaluated -> not_evaluable; some required token unevaluated -> partial;
	# else evaluated_clean. ANY coverage gap (data-gap included) drives the verdict off
	# ``evaluated_clean`` WITHOUT touching ``status`` — so the false-clean gate stays closed
	# even when the run reads ``completed``. The ``partial`` argument is DELIBERATELY the full
	# set (execution + every coverage_note + required_unevaluated), NOT the status boolean:
	# a data-gap note on a token outside required_tokens must still block evaluated_clean.
	result_state = cr.resolve_run_state(
		required_tokens=required_tokens,
		evaluated_tokens=evaluated_tokens,
		partial=execution_partial or bool(coverage_notes) or bool(required_unevaluated),
		failed=False,
	)

	note_parts = []
	if truncated:
		note_parts.append("scan truncated; findings incomplete")
	if partial:
		note_parts.append("source review incomplete; findings not auto-resolved")
	if wm_drift:
		note_parts.append("GL changed during scan - re-run advised")
	if visibility_state in ("sliced", "unknown"):
		note_parts.append(_visibility_coverage_note(visibility_state))
	elif scoped:
		note_parts.append("scoped visibility - findings not auto-resolved")
	if row_shortfall:
		note_parts.append("ledger under-read vs watermark - re-run advised")
	if coverage_notes:
		# PP-3: surface the CUSTOMER remediation sentence (placeholder-filled) that the
		# amber "Partial scan — {coverageNote}" banner reads day to day, NOT the raw
		# internal reason-code enum slug.
		note_parts.append(
			"not evaluable: " + "; ".join(f"{n['token']}: {n['remediation']}" for n in coverage_notes)
		)
	# PP-2: a DECLARED required token entirely omitted from the coverage manifest
	# (no evaluator note of its own) still made the run partial — name the shortfall
	# so the banner is not silently blank when that is the only reason for partial.
	absent_required = required_unevaluated - {n["token"] for n in coverage_notes}
	if absent_required:
		note_parts.append(f"{len(absent_required)} required check(s) not evaluated this run")
	if dropped_notes:
		note_parts.append("dropped: " + "; ".join(dropped_notes))
	coverage_note = " | ".join(note_parts)

	# Full, machine-readable coverage manifest for the Findings board / Phase 4:
	# the per-rule coverage + not_evaluable + dropped refs + every auto-resolve-gate
	# verdict (drift / scoped / under-read) so the board can explain WHY a run held
	# findings open. When scoped, the fully-evaluated tokens are surfaced as
	# not-evaluable-scoped (their container verdicts ran on a sliced view).
	coverage_blob = _json.dumps(
		{
			"coverage": coverage,
			"required_tokens": sorted(required_tokens),
			"result_state": result_state,
			"not_evaluable": coverage_notes,
			"not_evaluable_scoped": sorted(evaluated_tokens) if scoped else [],
			"dropped": dropped,
			"watermark_drift": wm_drift,
			"scope_rejected": scope_rejected,
			"scope_proof_valid": agent != FEFO_AGENT or not scope_rejected,
			"scoped_visibility": scoped,
			"row_shortfall": row_shortfall,
			"rows_consumed": rows_consumed,
			"wm_row_count": run_doc.get("wm_row_count"),
			"truncated": bool(truncated),
			"partial": partial,
		},
		sort_keys=True,
		default=str,
	)

	run_values = {
		"status": status,
		"result_state": result_state,
		"findings_count": len(seen_fps),
		# advisory subset of findings_count (same post-dedup by_fp basis) — the clean gate
		# counts only findings_count − advisory_findings_count.
		"advisory_findings_count": advisory_count,
		"blocker_count": counts.get("blocker", 0),
		"finished_at": frappe.utils.now(),
		"coverage_note": coverage_note[:140],
		"coverage_json": coverage_blob[:60000],
	}
	if scope:
		# Merge the delegate's writeback scope ONTO the trigger-stamped scope rather
		# than overwriting it. The delegate forwards only the core dims (company,
		# fiscal_year, from_date, to_date), so a blind overwrite drops the
		# bench-stamped as-of date (report_date) and prior-FY bounds -- and a run
		# persisted without report_date replays against to_date, changing findings and
		# the integrity digest. Delegate values win where present; bench-only keys survive.
		import json as _json

		base = {}
		try:
			base = _json.loads(frappe.db.get_value(RUN, run_doc.name, "scope_json") or "{}")
			if not isinstance(base, dict):
				base = {}
		except Exception:
			base = {}
		pinned_keys = (
			(
				"company",
				"from_date",
				"to_date",
				"report_date",
				"report_datetime",
				"execution_user",
				"prior_period_from",
				"prior_period_to",
			)
			if record_scope
			else ("prior_period_from", "prior_period_to", "report_date", "report_datetime", "execution_user")
		) + ("scoped_visibility",)
		pinned = {k: base[k] for k in pinned_keys if k in base and k != "scoped_visibility"}
		# Keep only the typed launch fact. A malformed legacy value is treated as
		# unknown and removed rather than copied into a delegate-controlled scope.
		from jarvis.chat.agent_visibility import exact_bool

		scoped_visibility = exact_bool(base.get("scoped_visibility"))
		if scoped_visibility is not None:
			pinned["scoped_visibility"] = scoped_visibility
		if agent == NEGATIVE_STOCK_AGENT:
			# Defence in depth for direct internal callers: negative-stock output
			# may carry only the canonical five-field projection and its Warehouse
			# boundary must equal the one the server stamped at launch. Never merge
			# raw model scope/config into this Run snapshot.
			from jarvis.chat.agent_scope import negative_stock_output_scope

			trusted_scope = negative_stock_output_scope(base)
			submitted_scope = negative_stock_output_scope(scope)
			if trusted_scope is not None:
				if submitted_scope == trusted_scope:
					base.update(submitted_scope)
				base["record_scope"] = trusted_scope["record_scope"]
		elif agent == FEFO_AGENT:
			from jarvis.chat.agent_scope import fefo_output_scope, fefo_stamped_scope

			trusted_scope = fefo_stamped_scope(base)
			submitted_scope = fefo_output_scope(scope)
			if trusted_scope is not None and submitted_scope == trusted_scope:
				base.update(trusted_scope)
		else:
			base.update(scope)
		for key in pinned_keys:
			if key in pinned:
				base[key] = pinned[key]
			else:
				base.pop(key, None)
		if record_scope:
			base["record_scope"] = record_scope
		else:
			base.pop("record_scope", None)
		run_values["scope_json"] = frappe.as_json(base)[:60000]
	if integrity_digest:
		run_values["integrity_digest"] = str(integrity_digest)[:64]
	if canvas_ref:
		run_values["canvas_ref"] = str(canvas_ref)[:255]
	frappe.db.set_value(RUN, run_doc.name, run_values, update_modified=False)

	# PP-4: re-home the run itself to the visibility owner (reviewer while shadow,
	# installer once live) so the run history read path (owner-scoped) shows a shadow
	# run only to its reviewer. Raw set_value bypasses the launch-fields controller.
	if visibility_owner and frappe.db.get_value(RUN, run_doc.name, "owner") != visibility_owner:
		frappe.db.set_value(RUN, run_doc.name, "owner", visibility_owner, update_modified=False)

	# --- Phase 4: exactly ONE saved Jarvis Dashboard per run ------------------
	# Precedence: for a reviewed sliced/unknown receipt, ONLY the server fallback
	# may be retained.  This removes both authored-dashboard paths before they can
	# claim a clean workforce result.  Complete and legacy runs retain the existing
	# authored -> explicit -> fallback precedence.  Best-effort: a dashboard hiccup
	# must never fail the writeback.
	agent_title = frappe.db.get_value(LISTING, agent, "title")
	dashboard_name = frappe.db.get_value(RUN, run_doc.name, "dashboard")
	if visibility_state in ("sliced", "unknown"):
		try:
			dashboard_name = persist_visibility_fallback(
				run_doc,
				inst,
				visibility_state,
				findings=list(by_fp.values()),
				counts=counts,
				coverage_note=coverage_note,
				advisory_findings_count=advisory_count,
				integrity_digest=integrity_digest,
			)
		except Exception:
			# Do not let a prior authored link win if a fallback persistence failure
			# occurs.  The unlinked artifact can be investigated without presenting it
			# as this run's result.
			frappe.db.set_value(RUN, run_doc.name, "dashboard", None, update_modified=False)
			dashboard_name = None
			frappe.log_error(
				title="jarvis agent: visibility fallback dashboard failed",
				message=frappe.get_traceback(),
			)
	else:
		if not scope_rejected and not dashboard_name and dashboard and frappe.db.exists(DASHBOARD, dashboard):
			frappe.db.set_value(RUN, run_doc.name, "dashboard", dashboard, update_modified=False)
			dashboard_name = dashboard
	if not scope_rejected and not dashboard_name and visibility_state not in ("sliced", "unknown"):
		try:
			title = _default_dashboard_title(run_doc, agent_title)
			html = _fallback_dashboard_html(
				title,
				list(by_fp.values()),
				counts,
				coverage_note,
				result_state=result_state,
				advisory_findings_count=advisory_count,
				coverage_notes=coverage_notes,
				# PP-4: a shadow run's fallback artifact issues no outward clean/compliant
				# attestation. PP-6: stamp the evaluator integrity digest in-body.
				shadow=shadow,
				integrity_digest=integrity_digest,
			)
			dashboard_name = persist_agent_dashboard(
				run_doc, inst, html, title=title, owner_override=visibility_owner
			)
		except Exception:
			frappe.log_error(
				title="jarvis agent: fallback dashboard build failed",
				message=frappe.get_traceback(),
			)

	# Activity trail (best-effort, Link-free) + completion notification. PP-4: the
	# completion row + bell carry finding COUNTS, so in shadow they go to the reviewer
	# (visibility_owner), never the general owner surface — the owner sees the
	# preview's results only after promotion re-homes them.
	# A data-gap run reads status ``completed`` but still carries a coverage_note; keep the
	# amber "Run completed with issues" action (run_partial) so the feed never shows a lone
	# green check for a run that left coverage gaps. Mirrors the frontend ``coverageWarned``.
	run_action = (
		"run_failed"
		if status == "failed"
		else "run_partial"
		if (coverage_note or status == "partial")
		else "run_completed"
	)
	log_activity(
		agent=agent,
		agent_title=agent_title,
		installation=inst.name,
		action=run_action,
		run=run_doc.name,
		detail=f"{len(seen_fps)} findings, {counts.get('blocker', 0)} blockers"
		+ (f"; {coverage_note}" if coverage_note else "")
		+ (f"; dashboard {dashboard_name}" if dashboard_name else ""),
		owner=visibility_owner,
	)
	if dashboard_name:
		_notify_owner_dashboard(
			visibility_owner,
			run_doc.name,
			dashboard_name,
			agent_title,
			status,
			len(seen_fps),
			counts.get("blocker", 0),
			coverage_note,
			advisory_findings_count=advisory_count,
		)

	# A8 (zero-trace): the per-run session bearer must not outlive the run.
	teardown_run_session(run_doc.get("session_key"))

	# Stamp the installation completion: last_run_at whatever the trigger;
	# next_run_at only for a scheduled install.
	inst_values = {"last_run_at": frappe.utils.now()}
	if inst.schedule_enabled:
		inst_values["next_run_at"] = compute_next_run(
			inst.schedule_frequency,
			inst.schedule_time,
			weekday=inst.schedule_weekday,
			day_of_month=inst.schedule_day_of_month,
		)
	frappe.db.set_value(INSTALLATION, inst.name, inst_values, update_modified=False)
	# Under FrappeTestCase the enclosing transaction is rolled back at teardown; a
	# mid-test commit would defeat that and leak Run/Finding/Provenance/Dashboard
	# rows onto the shared site. All in-test asserts read the same connection, so the
	# uncommitted writes are visible without it.
	if not frappe.flags.in_test:
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist before readers

	run_doc.reload()
	return run_doc
