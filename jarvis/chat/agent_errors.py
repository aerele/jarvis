"""What a user agent's model reads when a tool call is refused or fails (Amendments 21).

The plugin hands the model ``<code>: <message>`` for every ``{ok: false}`` answer of
``call_tool``. For the session of a user agent, ``jarvis.api.call_tool`` runs the answer
through ``plain`` last, after the failure was recorded for the admin feed with its real
code, so the model is never given an exception class, a login id, an API word or a
"ask your administrator" hint to repeat to the person. Any other session is untouched.

The codes the model sees are short stable words (``CODES``), never a class name.
"""

from __future__ import annotations

import re

import frappe

from jarvis.chat import user_agents

# The old wire code -> the code an agent's model sees. Anything else is "failed".
CODES = {
	"PermissionDeniedError": "not_allowed",
	"PermissionError": "not_allowed",
	"CapabilityDeniedError": "not_allowed",
	"InvalidArgumentError": "invalid_request",
	"RetryLaterError": "try_again",
	"QueryTooSlowError": "too_slow",
	"ResultTooLargeError": "too_large",
	"OutgoingEmailError": "email_not_set_up",
	"FeatureDisabledError": "switched_off",
	"ConfirmationUnavailableError": "try_again",
}
FALLBACK_CODE = "failed"
MAX_MESSAGE = 400

_DENIED = re.compile(r"^no (?P<ptype>\w+) permission on (?P<what>.+?)(?:; .*)?$", re.IGNORECASE | re.DOTALL)
_CLASS = re.compile(r"\b[A-Z][A-Za-z]*(?:Error|Exception)\b:?\s*")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
# What the permission word becomes in "You do not have permission to <verb> ...".
_VERBS = {
	"read": "read",
	"write": "change",
	"create": "create",
	"delete": "delete",
	"submit": "submit",
	"cancel": "cancel",
	"amend": "amend",
	"print": "print",
	"email": "email",
	"export": "export",
	"import": "import",
	"share": "share",
	"report": "run reports on",
	"select": "read",
}


def plain_for_session(session_key, envelope, user: str | None = None):
	"""``envelope`` made plain when ``session_key`` is a user agent's session, else as it was."""
	key = session_key if isinstance(session_key, str) else ""
	if not key.lower().startswith(user_agents.SESSION_PREFIX):
		return envelope
	return plain(envelope, user or frappe.session.user)


def plain(envelope, user: str | None = None):
	"""A copy of a failed ``call_tool`` answer with a stable plain code and a plain message
	(no class name, no login id, no ``detail`` or ``hint``). A successful answer, or
	anything that is not an envelope, is returned as it is."""
	if not isinstance(envelope, dict) or envelope.get("ok") is not False:
		return envelope
	error = envelope.get("error") if isinstance(envelope.get("error"), dict) else {}
	code = CODES.get(str(error.get("code") or ""), FALLBACK_CODE)
	message = plain_message(str(error.get("message") or ""), user)
	out = {"code": code, "message": message}
	if error.get("kind"):
		out["kind"] = error["kind"]
	return {**{k: v for k, v in envelope.items() if k != "error"}, "error": out}


def plain_message(message: str, user: str | None = None) -> str:
	"""One plain sentence: a permission refusal names the action and the record type; any
	other text loses class names, the person's login id and the word doctype."""
	text = " ".join(frappe.utils.strip_html(message or "").split())
	denied = _DENIED.match(text)
	if denied:
		return _denied_sentence(denied.group("ptype"), denied.group("what"))
	if user:
		text = re.sub(re.escape(user), "you", text, flags=re.IGNORECASE)
	text = _CLASS.sub("", text)
	text = re.sub(r"\bdoc ?types?\b", "record type", text, flags=re.IGNORECASE)
	text = text.replace("—", ", ").replace("–", ", ")
	text = text.strip() or "This did not work."
	return text[:MAX_MESSAGE]


def _denied_sentence(ptype: str, what: str) -> str:
	verb = _VERBS.get(ptype.lower(), ptype.lower())
	return f"You do not have permission to {verb} {_record_type(what)} in the ERP."


def _record_type(what: str) -> str:
	"""The record type in "no read permission on Sales Order SAL-ORD-1": the longest start
	of ``what`` that is a record type on this site (a record name follows it), else a
	generic word. A name in quotes is dropped first."""
	words = re.sub(r"\s*['\"].*$", "", what.strip()).split()
	for size in range(len(words), 0, -1):
		candidate = " ".join(words[:size])
		try:
			if frappe.db.exists("DocType", candidate):
				return f"{candidate} records"
		except Exception:
			break
	return "these records"
