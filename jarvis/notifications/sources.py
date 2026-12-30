"""One class per kind of Approval Board item: is it waiting, who can answer it,
where a click lands. Every ``may_answer`` asks the board's own access function;
do not add a second rule here."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, now_datetime, time_diff_in_seconds

from jarvis.chat import approval_reviewers
from jarvis.chat.collaboration import is_collaborative
from jarvis.chat.pending_actions import _store
from jarvis.notifications.trigger import AR, PA
from jarvis.permissions import JARVIS_REVIEWER_ROLES, is_skill_reviewer

CONV = "Jarvis Conversation"
APP = "/jarvis"

# Preference groups: each is a check field on Jarvis User Settings.
MY_CHATS = "notify_my_chats"
MY_DOCUMENTS = "notify_my_documents"
REVIEWS = "notify_reviews"
MANAGER = "notify_manager_items"


def _users_with_roles(*roles: str) -> set[str]:
	"""Candidates only; ``may_answer`` decides. Administrator holds every role, so it
	is left out here and reaches an item only by owning it or being named on it."""
	# Skips permissions: a system job, and it only decides who to check.
	users = frappe.get_all("Has Role", filters={"role": ["in", roles], "parenttype": "User"}, pluck="parent")
	return set(users) - {"Administrator"}


def _conversation_value(conversation: str | None, field: str):
	return frappe.db.get_value(CONV, conversation, field) if conversation else None


def _chat_link(conversation: str) -> str:
	if _conversation_value(conversation, "origin_page") == "dashboards":
		return f"{APP}/dashboards?conversation={conversation}"
	return f"{APP}/c/{conversation}"


def _shared_link(conversation: str, user: str) -> str:
	if _conversation_value(conversation, "owner") == user:
		return f"{APP}/c/{conversation}"
	return f"{APP}/shared/{conversation}"


def _card_title(doc) -> str:
	"""A chat card in plain words. Its ``summary`` is for the log: raw tool and field names."""
	card = frappe.parse_json(doc.card or "{}")
	card = card if isinstance(card, dict) else {}
	verb = {"create": _("New"), "update": _("Update")}.get(card.get("kind"))
	verb = verb or card.get("action") or card.get("verb")
	if not verb:
		verb = str(doc.tool or "").removeprefix("jarvis__").removesuffix("_doc").replace("_", " ")
	verb = verb[:1].upper() + verb[1:]
	doctype = card.get("doctype")
	what = f"{verb} {_(doctype).lower()}" if doctype else verb
	names = [n for n in [card.get("name"), *(card.get("targets") or [])] if n and isinstance(n, str)]
	if names:
		more = max(cint(card.get("count")), 1) - 1
		what = f"{what}: {names[0]}" + (f" + {more} more" if more else "")
	return what or _("an action")


class Source:
	needs_jarvis_access = True

	def is_open(self, doc) -> bool:
		return doc.status == "Pending"

	def is_due(self, doc) -> bool:
		"""False while an open item is too young to be worth a notice."""
		return True

	def candidates(self, doc) -> set[str]:
		raise NotImplementedError

	def may_answer(self, doc, user: str) -> bool:
		raise NotImplementedError

	def link(self, doc, user: str) -> str:
		raise NotImplementedError

	def group(self, doc, user: str) -> str:
		raise NotImplementedError

	def title(self, doc) -> str:
		raise NotImplementedError

	def already_popped(self, doc, user: str) -> bool:
		"""True when another event already showed this user an in-app pop-up."""
		return False


# --------------------------------------------------------------------------- #
# Jarvis Pending Action
# --------------------------------------------------------------------------- #
class PendingCard(Source):
	def title(self, doc) -> str:
		return doc.summary or doc.tool or "an action"

	def candidates(self, doc) -> set[str]:
		return {doc.owner_user}

	def may_answer(self, doc, user: str) -> bool:
		from jarvis.chat.pending_actions._execute import authorize

		return authorize(doc, user, doc.kind)[0]


class ChatCard(PendingCard):
	"""A confirm card in the user's own chat. It reaches the bell only once it has
	waited as long as the board badge does; the chat already pops it up."""

	def title(self, doc) -> str:
		return _card_title(doc)

	def is_open(self, doc) -> bool:
		from jarvis.chat.approvals_api import _safe_chat_badge_rows

		# The board's own admission rule: it hides a card whose close fences are stale.
		return doc.status == "Pending" and any(
			row.name == doc.name for row in _safe_chat_badge_rows(doc.owner_user, strict=True)
		)

	def is_due(self, doc) -> bool:
		from jarvis.chat.approvals_api import BOARD_BADGE_DELAY_S

		return time_diff_in_seconds(now_datetime(), doc.creation) >= BOARD_BADGE_DELAY_S

	def group(self, doc, user: str) -> str:
		return MY_CHATS

	def link(self, doc, user: str) -> str:
		return _chat_link(doc.conversation) if doc.conversation else f"{APP}/approvals?held={doc.name}"

	def already_popped(self, doc, user: str) -> bool:
		return True


class SharedChatCard(Source):
	"""A confirm card in a shared chat: only the person whose turn parked it."""

	def candidates(self, doc) -> set[str]:
		return {doc.actor}

	def may_answer(self, doc, user: str) -> bool:
		from jarvis.chat.collaboration_actions import _row_binding

		_row_binding(doc, doc.conversation, user)  # raises PermissionError
		return True

	def title(self, doc) -> str:
		return _card_title(doc)

	def group(self, doc, user: str) -> str:
		return MY_CHATS

	def link(self, doc, user: str) -> str:
		return _shared_link(doc.conversation, user)


class HeldRecord(PendingCard):
	"""A File Box record waiting for its dropper or a System Manager."""

	def candidates(self, doc) -> set[str]:
		return {doc.owner_user} | _users_with_roles("System Manager")

	def group(self, doc, user: str) -> str:
		return MY_DOCUMENTS if user == doc.owner_user else MANAGER

	def link(self, doc, user: str) -> str:
		return f"{APP}/approvals?held={doc.name}"

	def already_popped(self, doc, user: str) -> bool:
		return user == doc.owner_user


class Sheet(HeldRecord):
	"""A File Box approval sheet. Not waiting while it still collects; still waiting
	while it applies, because a failed apply hands it back."""

	def is_open(self, doc) -> bool:
		return doc.status in ("Pending", "Executing") and not cint(doc.collecting)


# --------------------------------------------------------------------------- #
# Jarvis Approval Request
# --------------------------------------------------------------------------- #
class Request(Source):
	"""A File Box, routing or agent-created question: the board's generic rule."""

	def is_open(self, doc) -> bool:
		# A question linked to a sheet is answered on the sheet, never on its own.
		return doc.status == "Pending" and not doc.get("sheet")

	def candidates(self, doc) -> set[str]:
		owner = _conversation_value(doc.conversation, "owner")
		return _users_with_roles("System Manager") | ({owner} if owner else set())

	def may_answer(self, doc, user: str) -> bool:
		from jarvis.chat.approvals_api import _may_act_on

		return _may_act_on(doc.conversation, user)

	def title(self, doc) -> str:
		return doc.title or doc.question or doc.name

	def group(self, doc, user: str) -> str:
		if user != _conversation_value(doc.conversation, "owner"):
			return MANAGER
		return MY_DOCUMENTS if cint(_conversation_value(doc.conversation, "file_box")) else MY_CHATS

	def link(self, doc, user: str) -> str:
		return f"{APP}/approvals/{doc.name}"


class ChatQuestion(Request):
	"""The requester and the reviewers tagged on it."""

	def candidates(self, doc) -> set[str]:
		tagged = {row.user for row in approval_reviewers.reviewers(doc.name)}
		return {approval_reviewers.requester(doc)} | tagged

	def may_answer(self, doc, user: str) -> bool:
		return not is_collaborative(doc.conversation) and approval_reviewers.may_review(doc, user)

	def group(self, doc, user: str) -> str:
		return MY_CHATS if user == approval_reviewers.requester(doc) else REVIEWS

	def link(self, doc, user: str) -> str:
		if (
			user == approval_reviewers.requester(doc)
			and _conversation_value(doc.conversation, "origin_page") == "dashboards"
		):
			return _chat_link(doc.conversation)
		return super().link(doc, user)

	def already_popped(self, doc, user: str) -> bool:
		return user == approval_reviewers.requester(doc)


class SharedQuestion(Request):
	def candidates(self, doc) -> set[str]:
		return {doc.actor}

	def may_answer(self, doc, user: str) -> bool:
		from jarvis.chat.collaboration import resolve_binding
		from jarvis.chat.collaboration_asks import _binding

		# Not ``require_live``: it takes row locks, and a notice never locks.
		resolve_binding(_binding(doc, doc.conversation, user).session_key)
		return True

	def group(self, doc, user: str) -> str:
		return MY_CHATS

	def link(self, doc, user: str) -> str:
		return _shared_link(doc.conversation, user)


class AgentReview(Request):
	"""The one reviewer named on the assessment."""

	def _reviewer(self, doc) -> str | None:
		return frappe.parse_json(doc.assessment_evidence or "{}").get("reviewer")

	def candidates(self, doc) -> set[str]:
		reviewer = self._reviewer(doc)
		return {reviewer} if reviewer else set()

	def may_answer(self, doc, user: str) -> bool:
		from jarvis.chat.operator_review import may_review

		return not is_collaborative(doc.conversation) and may_review(doc, user)

	def group(self, doc, user: str) -> str:
		return REVIEWS


class TicketTriage(AgentReview):
	def may_answer(self, doc, user: str) -> bool:
		from jarvis.chat.ticket_triage import RUN, _require_reviewer

		run = frappe.db.get_value(RUN, doc.run, ["conversation"], as_dict=True) or {}
		evidence = frappe.parse_json(doc.assessment_evidence)
		# ``write=False``: rejecting needs only read, and rejecting is an answer.
		_require_reviewer(run, evidence, write=False, user=user)  # raises PermissionError
		return True

	def link(self, doc, user: str) -> str:
		return f"{APP}/ticket-triage?proposal={doc.name}"


class WikiPage(Request):
	def is_open(self, doc) -> bool:
		# The reviewer lane's "Actionable": an approved write that did not land still
		# needs a reviewer to retry it.
		if doc.status == "Approved":
			return (doc.get("apply_status") or "Pending") != "Applied"
		return doc.status == "Pending"

	def candidates(self, doc) -> set[str]:
		return _users_with_roles(*JARVIS_REVIEWER_ROLES) | {doc.owner}

	def may_answer(self, doc, user: str) -> bool:
		return not is_collaborative(doc.conversation) and is_skill_reviewer(user)

	def group(self, doc, user: str) -> str:
		return MANAGER

	def link(self, doc, user: str) -> str:
		return f"{APP}/approvals?wiki={doc.name}"


class Intake(Request):
	# A rule owner who has lost Jarvis access is still told, as before #3226: they can
	# read the request on the desk form, though only a Jarvis user can answer it.
	needs_jarvis_access = False

	def _rule_owner(self, doc) -> str | None:
		from jarvis.intake.review import _NO_REVIEWER, _trigger_owner

		owner = _trigger_owner(doc.intake_activity or "")
		return None if owner in _NO_REVIEWER else owner

	def candidates(self, doc) -> set[str]:
		owner = self._rule_owner(doc)
		return _users_with_roles("System Manager") | ({owner} if owner else set())

	def may_answer(self, doc, user: str) -> bool:
		from jarvis.intake.review import may_decide

		return may_decide(doc, user)

	def group(self, doc, user: str) -> str:
		return MY_DOCUMENTS if user == self._rule_owner(doc) else MANAGER

	def link(self, doc, user: str) -> str:
		from jarvis.permissions import has_jarvis_access

		if has_jarvis_access(user):
			return super().link(doc, user)
		return f"/app/jarvis-approval-request/{doc.name}"


def _request_source(doc) -> Source:
	"""In the order ``approvals_api.decide`` tells the kinds apart."""
	from jarvis.chat.approvals_api import _is_intake, _is_wiki_write
	from jarvis.chat.ticket_triage import is_ticket_triage_approval

	if _is_intake(doc):
		return Intake()
	if is_ticket_triage_approval(doc):
		return TicketTriage()
	if _is_wiki_write(doc):
		return WikiPage()
	if doc.get("assessment_key"):
		return AgentReview()
	if doc.get("collaboration_binding"):
		return SharedQuestion()
	if approval_reviewers.is_chat(doc):
		return ChatQuestion()
	return Request()


def resolve(doctype: str, name: str) -> tuple[Source, object] | None:
	"""The item's source and row; None when it is gone or not a board item."""
	if doctype == PA:
		row = _store.get_row(name)
		if not row:
			return None
		if row.kind == "chat":
			return (SharedChatCard() if row.get("collaboration_binding") else ChatCard()), row
		if row.kind == "file_box_held":
			return HeldRecord(), row
		if row.kind == _store.SHEET:
			return Sheet(), row
		return None
	if doctype == AR:
		# Skips permissions: a system job, and ``may_answer`` checks each person's access.
		row = frappe.db.get_value(AR, name, "*", as_dict=True)
		return (_request_source(row), row) if row else None
	return None


def candidates(source: Source, doc) -> set[str]:
	"""``source.candidates`` with a live account, in one query however many there are."""
	users = source.candidates(doc) - {None, "", "Guest"}
	if not users:
		return set()
	# Skips permissions: it only decides who to check.
	return set(frappe.get_all("User", filters={"name": ["in", list(users)], "enabled": 1}, pluck="name"))


def may_answer(source: Source, doc, user: str) -> bool:
	"""``source.may_answer`` plus what holds for every kind: Jarvis access where the
	answer goes through Jarvis, and the count-plan read gate."""
	from jarvis.permissions import has_jarvis_access

	if source.needs_jarvis_access and not has_jarvis_access(user):
		return False
	if doc.get("agent") == "cycle-count-planner-operator":
		from jarvis.chat.cycle_count_permissions import may_read_count_plan

		if not may_read_count_plan(doc, user):
			return False
	try:
		return bool(source.may_answer(doc, user))
	except frappe.PermissionError:
		# Several board checks refuse by throwing; drop the message they queued.
		frappe.clear_last_message()
		return False
