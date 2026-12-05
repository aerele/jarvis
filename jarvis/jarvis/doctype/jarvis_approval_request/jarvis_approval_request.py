# Copyright (c) 2026, Aerele and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

WIKI_SOURCE = "File Box Wiki"
TICKET_TRIAGE_SOURCE = "Ticket Triage"
INTAKE_SOURCE = "Intake"
ROUTINE_SOURCE = "Routine"
_SERVER_SOURCES = (WIKI_SOURCE, "Agent Review", TICKET_TRIAGE_SOURCE, INTAKE_SOURCE, ROUTINE_SOURCE)
# Written only by server code that sets ``flags.jarvis_server_write`` (raw-SQL
# transitions never reach validate). No Administrator / ignore_permissions exemption.
_SERVER_FIELDS = (
	"wiki_payload",
	"apply_status",
	"apply_reason",
	"wiki_digest",
	"routing",
	"sheet",
	"assessment_key",
	"assessment_evidence",
	"assessment_input_digest",
	"resume_state",
	# Document Intake: approving builds a draft from these with no AI check, so a
	# forged activity link or value must not come in through the ORM.
	"intake_activity",
	"intake_missing",
	# A routine gate request: naming a run is what lets approving it resume that run.
	"routine_run",
)
# A decided review-scoped Chat question's outcome. It is written only by raw-SQL
# server transitions (decide/dismiss/restore/answer and the chat continuation), so
# an ORM change, whoever makes it, would rewrite or reopen someone's decision.
_OUTCOME_FIELDS = ("status", "decision", "decided_by", "decided_at", "resume_state")
# Frozen on a wiki proposal: what the reviewer reads and where it lands.
_WIKI_FIELDS = ("title", "question", "context_md", "document_type", "conversation", "source", "status")
# Frozen on a File Box routing question (its answer is validated against its options)
# and on a question linked to a File Box sheet (answered with the sheet).
_ROUTING_FIELDS = (*_WIKI_FIELDS, "options", "decision", "decided_by", "decided_at")


def _differs(before, after, is_datetime: bool) -> bool:
	if is_datetime:
		before = frappe.utils.get_datetime(before) if before else None
		after = frappe.utils.get_datetime(after) if after else None
	return (before or None) != (after or None)


def sheet_ready() -> bool:
	"""``sheet`` is migrated (code may be served ahead of the migrate): SQL names it
	only then (``filebox_migrated``)."""
	from jarvis.chat.pending_actions._store import filebox_migrated

	return filebox_migrated()


class JarvisApprovalRequest(NotRenamable, Document):
	"""A decision the agent needs a human for.

	Created by the agent itself (via the generic ``jarvis__create_doc``
	tool, per the ocr-data-entry skill contract). The chat turn ENDS
	there - the customer decides later from the Approvals pane/page, and
	the decision is posted back into the linked conversation so the
	agent resumes with full context.
	"""

	def validate(self):
		from jarvis.chat import approval_reviewers
		from jarvis.chat.collaboration_asks import guard_record

		guard_record(self)
		if not self.is_new() and not self.flags.jarvis_server_write:
			before = self.get_doc_before_save()
			if approval_reviewers.is_chat(self) or (before and approval_reviewers.is_chat(before)):
				if self.has_value_changed("source") or self.has_value_changed("conversation"):
					frappe.throw(
						"A Chat question's source and conversation cannot be changed.", frappe.PermissionError
					)
		self._freeze_decided_outcome()
		self._guard_server_fields()
		self._guard_decided_fields()
		if self.status != "Pending" and not self.decision:
			frappe.throw("A decided approval must carry the decision text.")

	def _freeze_decided_outcome(self):
		"""A reviewer's (or the requester's) recorded outcome on a scoped Chat
		question is final for every ORM path: REST, Desk, agent tools,
		ignore_permissions and Administrator saves alike. Metadata (title,
		question, references...) stays editable."""
		if self.is_new() or self.flags.jarvis_server_write:
			return
		from jarvis.chat import approval_reviewers

		before = self.get_doc_before_save()
		if not before or (before.status or "Pending") == "Pending" or not approval_reviewers.is_chat(before):
			return
		changed = [f for f in _OUTCOME_FIELDS if _differs(before.get(f), self.get(f), f == "decided_at")]
		if changed:
			frappe.throw(
				frappe._("A decided question's outcome cannot be changed: {0}").format(", ".join(changed)),
				frappe.PermissionError,
			)

	def validate_share(self, _share):
		from jarvis.chat import approval_reviewers

		if approval_reviewers.is_chat(self):
			frappe.throw("Use Tag for review for a Chat question.", frappe.PermissionError)

	def _guard_server_fields(self):
		"""PR-1 §1: a document-injected model running as an Admin/SM dropper must not
		forge or swap a wiki proposal, its apply outcome, a File Box routing question or
		a question linked to a sheet through the ORM."""
		if self.flags.jarvis_server_write:
			return
		if self.is_new():
			meta = self.meta
			# A field not migrated yet (code served ahead of its migrate) is skipped.
			touched = [
				f
				for f in _SERVER_FIELDS
				if meta.has_field(f) and (self.get(f) or "") not in ("", meta.get_field(f).default or "")
			]
			if self.source in _SERVER_SOURCES:
				touched.append("source")
		else:
			touched = [f for f in _SERVER_FIELDS if self.has_value_changed(f)]
			before = self.get_doc_before_save()
			if (before and before.source in _SERVER_SOURCES) or self.source in _SERVER_SOURCES:
				touched += [f for f in _WIKI_FIELDS if self.has_value_changed(f)]
			if any((before and before.get(f)) or self.get(f) for f in ("routing", "sheet")):
				touched += [f for f in _ROUTING_FIELDS if self.has_value_changed(f)]
			if (before and before.get("assessment_key")) or self.get("assessment_key"):
				touched += [
					f
					for f in (
						*_ROUTING_FIELDS,
						"agent",
						"run",
						"ref_doctype",
						"ref_name",
						"preparation_mode",
						"result_class",
					)
					if self.has_value_changed(f)
				]
		if touched:
			frappe.throw(
				frappe._("These approval fields are server-managed: {0}").format(
					", ".join(sorted(set(touched)))
				),
				frappe.PermissionError,
			)

	def _guard_decided_fields(self):
		"""TASK 25(b): the decided-outcome fields (status / decision / decided_by /
		decided_at / trace_comment_added) are permlevel-1 (SM-only), so a normal
		Jarvis User's REST create/write cannot set them — but assert the invariant
		here too so no doc.save path can forge a decided or misattributed approval:

		  * a NEW row by a normal caller must be Pending & undecided;
		  * a CHANGE to ``decided_by`` must set it to the acting user.

		Server transitions bypass this entirely: the real decide/dismiss/restore
		flows use raw ``db.sql`` / ``db.set_value`` (never reach validate), and the
		chat-ask materializer + agent tool insert with ``ignore_permissions``.
		Administrator is trusted. An update that leaves ``decided_by`` untouched
		(e.g. the agent filling ref_doctype/ref_name after the decision) is allowed."""
		if self.flags.ignore_permissions:
			return
		user = frappe.session.user
		if user == "Administrator":
			return
		if self.is_new():
			if (self.status or "Pending") != "Pending" or self.decision or self.decided_by:
				frappe.throw(
					"A new approval request must be Pending and undecided.",
					frappe.PermissionError,
				)
			return
		if self.has_value_changed("decided_by") and self.decided_by and self.decided_by != user:
			frappe.throw(
				"decided_by must be the deciding user.",
				frappe.PermissionError,
			)

	def on_update(self):
		self._leave_trace_comment()
		self._recount_badge()

	def _recount_badge(self):
		"""A Pending row decided, dismissed or restored moves the board badge: tell the
		owner's other tabs and devices to re-count (the acting tab already does)."""
		if not self.has_value_changed("status") or self.is_new():
			return
		from jarvis.chat import approval_reviewers
		from jarvis.chat.events import publish_to_user

		if approval_reviewers.is_chat(self):
			approval_reviewers.queue_settled(self)
			return
		owner = (
			frappe.db.get_value("Jarvis Conversation", self.conversation, "owner")
			if self.conversation
			else None
		)
		payload = {"kind": "action:settled", "name": self.name, "status": self.status}
		# after the commit, so a re-count never reads the row before its new status lands
		frappe.db.after_commit.add(lambda: publish_to_user(owner or self.owner, payload))

	def _leave_trace_comment(self):
		"""Audit trail ON the business document: once this approval is
		decided AND points at a real document, add a Comment to that
		document in the name of the deciding user. Runs on every save so
		it also fires when the agent fills ref_doctype/ref_name AFTER the
		decision (the resumed flow creates the document later)."""
		if (
			self.status == "Pending"
			or self.trace_comment_added
			or not (self.ref_doctype and self.ref_name)
			or not frappe.db.exists(self.ref_doctype, self.ref_name)
		):
			return
		decider = self.decided_by or frappe.session.user
		# TASK 4: the trace comment is an ignore_permissions write attributed to
		# the decider on a user-controllable ref_doctype/ref_name. Do not plant
		# an attributed comment on a document the decider cannot access — that
		# would be a permission-bypass write driven by attacker-chosen fields.
		# Skip the trace (the decision itself is still recorded) when the decider
		# lacks read+write on the target.
		if not (
			frappe.has_permission(self.ref_doctype, "read", self.ref_name, user=decider)
			and frappe.has_permission(self.ref_doctype, "write", self.ref_name, user=decider)
		):
			return
		comment = frappe.get_doc(
			{
				"doctype": "Comment",
				"comment_type": "Comment",
				"reference_doctype": self.ref_doctype,
				"reference_name": self.ref_name,
				"content": (
					f"Approval <b>{self.name}</b> ({frappe.utils.escape_html(self.title or '')}): "
					f"<b>{self.status}</b> - {frappe.utils.escape_html(self.decision or '')}"
				),
				"comment_email": decider,
				"comment_by": frappe.utils.get_fullname(decider),
			}
		)
		comment.flags.ignore_permissions = True
		comment.insert(ignore_permissions=True)
		# owner = the approver, so the trace reads as their action.
		frappe.db.set_value("Comment", comment.name, "owner", decider, update_modified=False)
		self.db_set("trace_comment_added", 1, update_modified=False)
