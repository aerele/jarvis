"""List-surface scoping for the GLOBAL ``File`` doctype (security review PART 3,
TASK 22).

``File`` is a Frappe core doctype used app-wide (avatars, print formats, every
doctype's attachments). Core already registers a permissive
``permission_query_conditions["File"]`` that, for a desk (System User) role,
admits any file whose ``attached_to_doctype`` is a doctype the caller can read.
The ``Jarvis User`` role grants read on ``Jarvis Conversation`` (the doctype),
so that clause admits EVERY user's inbound-doc File rows — leaking filenames,
``content_hash`` (an existence oracle), owner and the private ``file_url`` (the
bytes stay protected by core's per-doc ``File.has_permission`` deferral, but the
metadata leaks).

Frappe **ANDs** every registered ``permission_query_conditions`` hook for a
doctype, so this Jarvis fragment MUST be permissive for non-Jarvis files: it
only restricts rows attached to ``Jarvis Conversation`` or ``Jarvis Chat Message`` and
lets everything else through. A conversation-attached File is visible when the caller owns
the File itself OR owns the linked conversation. A chat-message-attached File (generated
image, canvas) is visible only to the owner of the LINKED conversation, with no
``File.owner`` arm; a System Manager is limited the same way, Administrator is not. All
other files (``attached_to_doctype`` neither of the two, including NULL / other doctypes /
public files) pass this fragment unconditionally and are then subject only to core's own
condition. An explicit File DocShare is ORed with this result on Frappe v16, so a share recipient
still lists the File; on v15 shares are ORed only when the query sets
``_fetch_shared_documents``, which a plain read of File does not.

We register ONLY ``permission_query_conditions["File"]`` — deliberately NO
``has_permission["File"]`` hook: the private download route calls core's
``File.has_permission`` directly and skips app hooks, and that function returns True for
the File's OWNER before it looks at the attached document. The bytes are therefore
protected by writing chat Files as the conversation owner
(``turn_handler.persist_rich_outputs``), not by a hook here; this fragment only closes the
LIST discovery path.

Every interpolated value goes through ``frappe.db.escape``.
"""

from __future__ import annotations

import frappe

CONVERSATION = "Jarvis Conversation"
MESSAGE = "Jarvis Chat Message"


def _is_sm(user: str) -> bool:
	return user == "Administrator" or "System Manager" in frappe.get_roles(user)


def _conversation_clause(esc: str) -> str:
	return (
		f"(ifnull(`tabFile`.`attached_to_doctype`, '') != '{CONVERSATION}' "
		f"or `tabFile`.`owner` = {esc} "
		f"or exists (select 1 from `tab{CONVERSATION}` c "
		f"where c.name = `tabFile`.`attached_to_name` and c.owner = {esc}))"
	)


def _message_clause(esc: str) -> str:
	"""A chat-message File lists only for the owner of the LINKED conversation. There is
	deliberately NO ``File.owner`` arm (that arm is the defect this closes).

	A correlated scalar subquery, not an ``exists (... join ...)``: MariaDB rewrites that
	into a MATERIALIZED uncorrelated IN over every message of the user's conversations
	(``Jarvis Conversation.owner`` has no index), a cost that grows with the site and not with
	the Files touched. The scalar form is two ``eq_ref`` primary-key lookups per File row.
	A missing message or conversation gives NULL, so the row is not listed (as before)."""
	return (
		f"(ifnull(`tabFile`.`attached_to_doctype`, '') != '{MESSAGE}' "
		f"or (select c.owner from `tab{MESSAGE}` m join `tab{CONVERSATION}` c on c.name = m.conversation "
		f"where m.name = `tabFile`.`attached_to_name`) = {esc})"
	)


def file_query_conditions(user: str | None = None) -> str:
	"""Restrict the Jarvis-attached File rows a caller can list; every other File passes.

	Two separate conditions, joined with AND (Frappe ANDs this result with core's File
	condition, so only an AND can narrow it):

	- ``Jarvis Conversation``-attached rows: visible when the caller owns the File itself or
	  the linked conversation. Empty (no restriction) for System Manager / Administrator.
	- ``Jarvis Chat Message``-attached rows: visible only when the caller owns the LINKED
	  conversation. There is no ``File.owner`` arm: core's own owner arm comes BEFORE the
	  attached-document check, so the pump chain user could otherwise list every File it
	  wrote for another user. Only Administrator is exempt; a System Manager is scoped too,
	  as ``message_query_conditions`` does.
	"""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	esc = frappe.db.escape(user)
	clauses = [_message_clause(esc)]
	if not _is_sm(user):
		clauses.insert(0, _conversation_clause(esc))
	return "(" + " and ".join(clauses) + ")"
