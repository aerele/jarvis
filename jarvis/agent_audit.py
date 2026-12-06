"""Durable append-only audit sink for agent ERP writes (act-now #3).

Written best-effort from the write choke-point (``api._dispatch_and_wrap``) plus
the ``dismiss_tool`` discard path. Metadata only — never conversation content —
so leaking ``tool_args``/``tool_result``/``content``/``error`` is structurally
impossible (the doctype has no columns for them). The subject can't delete rows
(no role holds create/write/delete on ``Jarvis Agent Write``).

Two transactional invariants, both from plan-check:
- Recorded ONLY on the success + known-failure branches of ``_dispatch_and_wrap``
  (which return normally, so Frappe commits them at end-of-request) — never the
  re-raise/500 branch, whose full rollback would drop the row anyway.
- The insert is wrapped in its OWN savepoint so a failed audit insert can't
  poison the tool's transaction, and it NEVER commits (keeps ``FrappeTestCase``'s
  class-level rollback isolation intact).
"""

import difflib
from contextlib import contextmanager

import frappe

# The two enum-shaped invariants of this doctype, owned here and imported by the
# whitelisted read + the Script Report so the pane, the report, and validation
# can never silently diverge.
# ``refused``: the write-risk guard would not run it (jarvis.tools._write_risk);
# ``partial``: a guarded structure write (``jarvis.tools._guarded_structure``:
# round-2 unit J1b-cf, then J1c) that failed after part of it had committed, or
# whose worker died mid-way; its clean-up has run by the time the row is written.
OUTCOMES = frozenset({"applied", "failed", "discarded", "refused", "partial"})
# Mirrors the doctype's provenance Select; an unknown value is coerced (and
# logged) here rather than failing the insert and dropping the row.
PROVENANCES = (
	"chat",
	"auto_apply",
	"macro",
	"skill",
	"request",
	"approval",
	"reviewer_approved",
	"auto_mode",
)

# The full, explicit safe projection for the metadata-only trail. The doctype has
# NO content columns, so there is nothing content-adjacent to leak; the allowlist
# (never ``*``) keeps a future field opt-in. ``name`` leads for the record key.
AGENT_WRITE_FIELDS = (
	"name",
	"at",
	"actor",
	"actor_name",
	"tool",
	"outcome",
	"provenance",
	"provenance_name",
	"ref_doctype",
	"ref_name",
	"bulk_count",
)


# BASE-8: the user agent a write is made for, set around a confirm by ``agent_scope``.
_AGENT_KEY = "jarvis_write_agent"


@contextmanager
def agent_scope(agent: str | None):
	"""Stamp every ``record_write`` inside the block with user agent ``agent`` (its row
	name). A None ``agent`` keeps whatever an outer block set. Restored on exit."""
	previous = getattr(frappe.local, _AGENT_KEY, None)
	if agent:
		setattr(frappe.local, _AGENT_KEY, agent)
	try:
		yield
	finally:
		setattr(frappe.local, _AGENT_KEY, previous)


def current_agent() -> str | None:
	"""The user agent the write in progress is for, with no query: an ``agent_scope``
	around a confirmed card, or the routine step the runner is driving
	(``frappe.flags.agent_routine_agent``). None for any other write."""
	scoped = getattr(frappe.local, _AGENT_KEY, None)
	if scoped:
		return scoped
	if frappe.flags.get("in_agent_routine"):
		name = frappe.flags.get("agent_routine_agent")
		return name if isinstance(name, str) and name else None
	return None


def record_write(
	actor, tool, args, result, outcome, provenance, provenance_name="", ref_doctype=None, agent=None
):
	"""Insert one metadata-only ``Jarvis Agent Write`` row for an agent write.

	Best-effort: never raises and never commits, so it is safe to call from
	inside a tool's request without risking the tool's own transaction. A bulk
	call collapses to ONE row carrying ``bulk_count`` (the batch card is the
	human checkpoint, not N audit rows). Returns the new row name, or ``None``
	when anything went wrong (already logged). ``agent``: the user agent row name; by
	default ``current_agent()`` (BASE-8: the agent's Activity list reads it)."""
	try:
		from jarvis.api import _BULK_ARG_KEYS, _bulk_len, _is_bulk_call
		from jarvis.audit import _ref
		from jarvis.tools import _private_output

		if outcome not in OUTCOMES:
			outcome = "applied"
		tool = _private_output.redact_delegate_tool(tool)
		provenance = _coerce_provenance(provenance, tool)
		a = _private_output.redact_delegate_args(args)
		a = a if isinstance(a, dict) else {}

		# _ref returns a 3-tuple (doctype, name, method); we keep the first two.
		ref_doctype_from_args = ref_name = ""
		try:
			ref_doctype_from_args, ref_name, _method = _ref(a, result if isinstance(result, dict) else {})
		except Exception:
			pass

		if ref_doctype:
			# The doctype the write-risk guard refused (a run_method's own write may
			# not be the doctype its arguments name).
			ref_doctype = str(ref_doctype)
		else:
			ref_doctype = ref_doctype_from_args
		bulk_count = 0
		if _is_bulk_call(a):
			# One row per bulk call: the target doctype + N, blank ref_name (a batch
			# has no single target). Count via the authoritative batch-key helper,
			# never "the first list arg" (which could catch a fields/filters list).
			bulk_count = _bulk_len(a)
			if not ref_doctype:
				items = next((a[k] for k in _BULK_ARG_KEYS if isinstance(a.get(k), list) and a[k]), [])
				if items and isinstance(items[0], dict):
					ref_doctype = items[0].get("doctype") or ""
			ref_name = ""

		actor = actor or frappe.session.user
		doc = frappe.get_doc(
			{
				"doctype": "Jarvis Agent Write",
				"actor": actor,
				# Single-field, request-cached read — lighter than get_cached_value,
				# which unpickles the whole User doc (with its child tables) per write.
				"actor_name": frappe.db.get_value("User", actor, "full_name", cache=True) or actor,
				"tool": tool,
				"outcome": outcome,
				"provenance": provenance,
				"provenance_name": provenance_name or "",
				"ref_doctype": ref_doctype or "",
				"ref_name": ref_name or "",
				"bulk_count": bulk_count,
				"agent": agent or current_agent() or "",
				"at": frappe.utils.now(),
			}
		)

		sp = f"agent_audit_{frappe.generate_hash(length=8)}"
		frappe.db.savepoint(sp)
		try:
			doc.insert(ignore_permissions=True)  # server-authored; no role has create perm
		except Exception:
			frappe.db.rollback(save_point=sp)  # recover the outer txn; never poison the tool write
			raise
		try:
			frappe.db.release_savepoint(sp)  # tidy the stack on success, mirroring _dispatch_and_wrap
		except Exception:
			pass
		return doc.name
	except Exception:
		# File logger only (never frappe.log_error): an Error Log insert is itself a
		# DB write that could touch this same transaction. Carry tool/actor/outcome
		# so a wholesale failure is triageable from the log without the row.
		from jarvis.tools import _private_output

		frappe.logger("jarvis.agent_audit").error(
			f"agent-write audit failed (tool={_private_output.redact_delegate_tool(tool)} actor={actor} outcome={outcome})",
			exc_info=True,
		)
		return None


def _coerce_provenance(provenance, tool) -> str:
	if not provenance:
		return "chat"
	if provenance in PROVENANCES:
		return provenance
	coerced = (difflib.get_close_matches(str(provenance), PROVENANCES, n=1, cutoff=0.8) or ["chat"])[0]
	frappe.logger("jarvis.agent_audit").warning(
		f"agent-write audit: unknown provenance {provenance!r} for tool={tool} recorded as {coerced!r}"
	)
	return coerced
