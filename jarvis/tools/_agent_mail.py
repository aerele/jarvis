"""A user agent never sends e-mail by itself (SEC-4, M-041), whatever path it takes.

Two layers, both for a user agent's call only (``_own_records.in_agent``: its session key, a
routine run, or a confirmed card of its chat). The root Jarvis chat and people in Desk are
never judged here.

* The name layer (``refusal``) answers the model with a plain sentence before anything runs,
  and before a card is parked: a write tool that names a mail record type anywhere in its
  arguments, and a ``run_method`` call that reaches a mail method by any of its names
  (``run_method.agent_refusal``).
* The backstop does not depend on the names the call used. ``tools.registry.dispatch`` (the
  one place every tool body runs from: the model's call, a confirmed card, a routine step)
  opens ``agent_scope`` around a user agent's tool body. While it is open, the hooks in
  ``hooks.py`` refuse: every message Frappe builds in this request (``make_email_body_message``,
  which ``frappe.sendmail`` runs before it queues anything, also for a send it hands to a
  background job), every Email Queue row, an outgoing Communication, a save of the records that
  make the site send mail later (Notification, Auto Email Report, Newsletter, ...), and the
  submit of a Payment Request that would mail its payment link.
  The scope is NOT carried into background jobs. A controller that queues ``frappe.sendmail``
  itself as a job builds the message in the worker, out of sight: Payment Request is the one
  ERPNext case, hence its own rule; any other such code is a known gap.

Mail that is the SITE's own automation stays free: a Notification the customer set up, or a
document Server Script, that fires on a record the agent saved for a good reason. The backstop
tells them apart by the call stack: Frappe's own ``evaluate_alert`` or
``run_server_script_for_doc_event`` is on it (matched by code object, so no name can fake it).
Mail sent by any other code during the agent's call, an ERPNext controller included, is
refused, and the whole call with it.

``send_email`` is Jarvis's own mail tool and the routine step ``erp.send_email``: always a
confirm card in chat, the routine's own approval in a run. It runs outside the backstop. The
name layer lets an agent call it only when the agent's tool list holds it
(``user_agents.effective_tools``, read from the agent row, not from the runtime); a per-agent
e-mail switch (PICK-2, M-058) is not built yet.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager

import frappe
from frappe.utils import cint

from jarvis.exceptions import PermissionDeniedError

EMAIL_REFUSED = "This agent cannot send e-mail."
# Jarvis's own mail tool: gated by its card and the agent's tool list, outside the backstop.
SANCTIONED_TOOLS = frozenset({"send_email"})
# Record types that send or queue mail, or set up mail the site sends later. A type missing on
# this site (an ERPNext one without ERPNext) is harmless here.
MAIL_DOCTYPES = frozenset(
	{
		"Email Queue",
		"Email Queue Recipient",
		"Communication",
		"Notification",
		"Notification Log",
		"Auto Email Report",
		"Newsletter",
		"Email Template",
		"Email Account",
		"Email Domain",
		"Email Digest",
		"Process Statement Of Accounts",
		"Email Campaign",
	}
)
_MAIL_LOWER = frozenset(name.casefold() for name in MAIL_DOCTYPES)
_LOCAL = "jarvis_agent_mail_block"
_AUTOMATION_CODES = None


# The name layer


def refusal(tool: str, args, agent: bool | None = None) -> str | None:
	"""The sentence when a user agent's call would send mail by name, else None.
	``agent`` is the caller's ``_own_records.in_agent()`` when it has it already."""
	if not isinstance(args, dict) or not (agent if agent is not None else _in_agent()):
		return None
	if tool in SANCTIONED_TOOLS:
		return None if _agent_has(tool) else EMAIL_REFUSED
	if tool == "run_method":
		from jarvis.tools.run_method import agent_refusal

		return agent_refusal(args.get("method"), args.get("args"), args.get("doctype"))
	from jarvis.api import _WRITE_TOOLS

	return EMAIL_REFUSED if tool in _WRITE_TOOLS and names_mail_doctype(args) else None


def names_mail_doctype(value) -> bool:
	"""Whether ``value`` names a mail record type anywhere: a ``doctype``-like key at any depth,
	JSON text included (``_own_records._walk``). Too deep to read counts as yes."""
	from jarvis.tools import _own_records
	from jarvis.tools._doctype_name import canonical_doctype

	if value is None:
		return False
	found = _own_records._walk(value, 0, _own_records._KEYS, _own_records._LIST_KEYS, canonical_doctype)
	return found is None or bool(_MAIL_LOWER.intersection(found))


def is_mail_doctype(doctype) -> bool:
	from jarvis.tools._doctype_name import canonical_doctype

	return isinstance(doctype, str) and canonical_doctype(doctype).strip().casefold() in _MAIL_LOWER


def _agent_has(tool: str) -> bool:
	"""Whether the agent this call acts for has ``tool`` on its list. A confirmed card runs
	with no session key: it was judged at park, where the key was there, so it passes."""
	from jarvis.chat import user_agents

	context = user_agents.agent_context()
	if context is None:
		return True
	row = _agent_row(context.agent)
	return bool(row) and tool in user_agents.effective_tools(row)


def _agent_row(name):
	from jarvis.chat import user_agents

	return frappe.db.get_value(user_agents.DOCTYPE, name, "*", as_dict=True) if name else None


def _in_agent() -> bool:
	from jarvis.tools import _own_records

	return _own_records.in_agent()


# The backstop


@contextmanager
def agent_scope(tool: str, agent: bool) -> Iterator[None]:
	"""Mark the tool body running now as a user agent's (``agent``), unless it is the
	sanctioned mail tool. A nested call never clears an outer mark. Restored in finally, so
	the mark never outlives the call, also when it raises."""
	prev = getattr(frappe.local, _LOCAL, False)
	setattr(frappe.local, _LOCAL, bool(prev) or (bool(agent) and tool not in SANCTIONED_TOOLS))
	try:
		yield
	finally:
		setattr(frappe.local, _LOCAL, prev)


def active() -> bool:
	"""Whether a user agent's tool body is running in this request now."""
	return bool(getattr(frappe.local, _LOCAL, False))


def blocking() -> bool:
	"""Mail must be refused now: a user agent's tool body runs, and the mail does not come
	from the site's own automation."""
	return active() and not _from_site_automation()


def guard_mail_body(*args, **kwargs) -> None:
	"""``make_email_body_message`` hook: Frappe builds every message through it, in the request
	that asked for the send, before the Email Queue row or the job that writes it."""
	if blocking():
		raise PermissionDeniedError(EMAIL_REFUSED)


def guard_mail_doc(doc, method=None, *args, **kwargs) -> None:
	"""doc_events hook on the mail record types (see ``hooks.py``)."""
	if not blocking():
		return
	if doc.doctype == "Communication" and not _outgoing(doc):
		return
	if doc.doctype == "Auto Repeat" and not cint(doc.get("notify_by_email")):
		return
	if doc.doctype == "Payment Request" and not _mails_payment_link(doc):
		return
	raise PermissionDeniedError(EMAIL_REFUSED)


def _mails_payment_link(doc) -> bool:
	"""ERPNext mails an Inward Payment Request's link on submit, from a job it queues
	(``frappe.sendmail`` itself is the job), so only the submit can be stopped here."""
	flags = getattr(doc, "flags", None) or frappe._dict()
	return (
		cint(doc.get("docstatus")) == 1
		and doc.get("payment_request_type") == "Inward"
		and doc.get("payment_channel") != "Phone"
		and not (cint(doc.get("mute_email")) or flags.get("mute_email"))
	)


def _outgoing(doc) -> bool:
	return (
		doc.get("sent_or_received") != "Received" and (doc.get("communication_medium") or "Email") == "Email"
	)


def _from_site_automation() -> bool:
	"""Whether Frappe's Notification run or a document Server Script is on the call stack."""
	codes = _automation_codes()
	frame = sys._getframe(1)
	while frame is not None:
		if frame.f_code in codes:
			return True
		frame = frame.f_back
	return False


def _automation_codes() -> frozenset:
	global _AUTOMATION_CODES
	if _AUTOMATION_CODES is None:
		import inspect

		from frappe.core.doctype.server_script import server_script_utils
		from frappe.email.doctype.notification import notification

		fns = (notification.evaluate_alert, server_script_utils.run_server_script_for_doc_event)
		_AUTOMATION_CODES = frozenset(
			code for code in (getattr(inspect.unwrap(fn), "__code__", None) for fn in fns) if code
		)
	return _AUTOMATION_CODES
