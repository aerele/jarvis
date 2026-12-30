"""Send a document to its customer or supplier with an approved WhatsApp template, or, with
``to`` "me", any printable document as a PDF to the user's own number (``whatsapp.own_pdf``).

Mirrors the Desk "Send on WhatsApp" button: validates permissions and submitted
status, picks or resolves an approved template, fills its values from the template's
saved mapping and the document (never from the model), finds the number and its
opt-in, and delivers via ``jarvis.whatsapp.send.send_document``, which writes a
``Jarvis WhatsApp Message`` audit row with an idempotency key.

A message reaches a real customer and cannot be recalled. Ordinary chat, auto mode and
"confirm all" show a confirmation card; a File Box run refuses it. An armed macro or an
approved skill run sends without one, as it does email, but never sends to a number that
has not opted in: only Confirm on a card can override a missing opt-in
(``api._run_covered_write`` clears the flag).
"""

from __future__ import annotations

import re

import frappe

from jarvis.exceptions import InvalidArgumentError, InvalidFieldValueError
from jarvis.tools import require_doctype_and_name

_PLACEHOLDER_RE = re.compile(r"\{\{(\d+)\}\}")
_CALL_KEYS = frozenset({"doctype", "name", "template", "language", "params", "to", "opt_in_confirmed"})


# The codes of a send that stopped before WhatsApp was asked, or that WhatsApp refused:
# this tool's checks, Frappe's validation and permission, admin's sign-in or rate limit.
_NOT_SENT_CODES = frozenset({"InvalidArgumentError", "PermissionDeniedError", "WhatsAppUnavailableError"})


def may_have_sent(result) -> bool:
	"""Whether a failed send_whatsapp may still have reached the customer.

	Its audit row is committed on purpose (Queued, then Failed), so a commit during the call
	is no sign of a partial write. Fail-safe: only a code known to mean nothing went out
	reads as not sent. Anything else (its own unknown outcome, a crash, a lock error, no
	envelope at all) may be out, so nobody is told to send it again."""
	from jarvis.tools._write_risk import REFUSAL_CODES

	error = result.get("error") if isinstance(result, dict) else None
	code = error.get("code") if isinstance(error, dict) else None
	return code not in _NOT_SENT_CODES and code not in REFUSAL_CODES


def _require_text(**values) -> None:
	"""The model sends JSON: a number or a list where text belongs is its mistake to fix."""
	for key, value in values.items():
		if value is not None and not isinstance(value, str):
			raise InvalidArgumentError(f"`{key}` must be text, not {type(value).__name__}.")


def _as_bool(value) -> bool:
	if isinstance(value, bool):
		return value
	if isinstance(value, str):
		return value.strip().lower() in ("1", "true", "yes", "on")
	return bool(value)


def _canonical_doctype(doctype: str) -> str:
	from jarvis.tools.registry import canonical_doctype

	return canonical_doctype(doctype) if doctype else doctype


def _whatsapp_modules():
	from jarvis.whatsapp import facts, mapping, send
	from jarvis.whatsapp.api import _templates

	return facts, mapping, send, _templates


def _resolve_template(doc, approved: list[dict], template: str | None, language: str | None) -> dict:
	from jarvis.whatsapp import documents

	_facts, mapping, send, _tpls = _whatsapp_modules()
	if not approved:
		raise InvalidArgumentError(
			"No approved WhatsApp templates are available. Sync approved templates in WhatsApp settings first."
		)
	kind = documents.kind(doc)
	fitting = [row for row in approved if mapping.fits(doc, row["use_for"])]
	name_arg = (template or "").strip()
	lang_arg = (language or "").strip()
	if not name_arg:
		suggested_key = mapping.suggest(doc, fitting)
		if not suggested_key:
			raise InvalidArgumentError(
				f"No approved WhatsApp template is for a {kind}. The user can add one in Jarvis Settings > "
				"WhatsApp, and Meta reviews it first."
			)
		for row in approved:
			if row["key"] == suggested_key:
				return row
		raise InvalidArgumentError("Suggested WhatsApp template is no longer available.")

	name, lang = _split_template(name_arg, lang_arg)
	matches = [r for r in approved if r["name"] == name and (not lang or r["language"] == lang)]
	if len(matches) == 1:
		return matches[0]
	if len(matches) > 1:
		langs = ", ".join(sorted(r["language"] for r in matches))
		raise InvalidArgumentError(
			f"Template '{name}' is approved in multiple languages ({langs}); pass `language` explicitly."
		)
	filters = {"template_name": name, **({"language": lang} if lang else {})}
	if frappe.db.exists(send.TEMPLATE_DT, filters):
		raise InvalidArgumentError(f"WhatsApp template '{name_arg}' is not approved by WhatsApp yet.")
	raise InvalidArgumentError(f"unknown WhatsApp template: {name_arg}")


def _split_template(name_arg: str, lang_arg: str) -> tuple[str, str]:
	"""`name` or `name:language`. WhatsApp template names hold no colon, so a colon always
	starts the language; `language`, when also given, must agree with it."""
	if ":" not in name_arg:
		return name_arg, lang_arg
	name, lang = name_arg.rsplit(":", 1)
	if lang_arg and lang_arg != lang:
		raise InvalidArgumentError(
			f"`template` says language '{lang}' but `language` says '{lang_arg}'. Pass one of them."
		)
	return name, lang


def _template_values(doc, tpl: dict) -> list[str]:
	"""The values the template's saved mapping gives this document, as the Desk dialog
	sends them. The model never writes the message text: in an armed run nobody would
	read it before the customer does."""
	_facts, _mapping, send, _tpls = _whatsapp_modules()
	if not tpl["ready"]:
		raise InvalidArgumentError(
			f"WhatsApp template '{tpl['name']}' has no saved value mapping, so it cannot be "
			"sent to a customer. Ask the user to map it in Jarvis Settings > WhatsApp, or "
			"pick another template."
		)
	try:
		return send._document_values(tpl, doc, None)
	except frappe.ValidationError as exc:
		raise InvalidArgumentError(
			f"WhatsApp template '{tpl['name']}' could not be filled from {doc.doctype} {doc.name}: {exc}"
		) from exc


def _missing_number(doctype: str, name: str, choices: list[dict]) -> str:
	if not choices:
		return (
			f"`to`: no WhatsApp number is known for {doctype} {name} (no Contact of its customer, supplier or "
			"lead has a mobile number). Ask the user for the number and pass it as `to`."
		)
	from jarvis.whatsapp.assistant import privacy

	if privacy.is_on():  # a chat from WhatsApp never shows a number, so nobody could choose there
		return (
			f"`to`: {doctype} {name} has several Contacts with a mobile number, and numbers "
			"are hidden here. Tell the user to send this one from Jarvis, where they can choose."
		)
	listed = "; ".join(
		f"{c['contact']}: {c['number']}" + (" (opted in)" if c["opt_in"] else "") for c in choices
	)
	return (
		f"`to`: {doctype} {name} has several Contacts with a mobile number ({listed}). "
		"Ask the user which one to use and pass it as `to`."
	)


def render_body(components: list, values: list[str]) -> str:
	"""Substitute ``{{1}}``..``{{N}}`` slots in the template body for confirmation preview."""
	_facts, mapping, _send, _tpls = _whatsapp_modules()
	body = mapping.body_text(components)
	if not body:
		return ""
	return _PLACEHOLDER_RE.sub(
		lambda m: values[int(m.group(1)) - 1] if 1 <= int(m.group(1)) <= len(values) else m.group(0),
		body,
	)


def resolve_send(
	doctype: str,
	name: str,
	*,
	template: str | None = None,
	language: str | None = None,
	to: str | None = None,
	opt_in_confirmed: bool = False,
) -> dict:
	"""Validate permissions, WhatsApp connection, template, values, number, and opt-in."""
	_require_text(doctype=doctype, name=name, template=template, language=language, to=to)
	facts, _mapping, send, _templates = _whatsapp_modules()
	from jarvis.whatsapp import documents, own_pdf

	doctype = _canonical_doctype((doctype or "").strip())
	name = (name or "").strip()
	require_doctype_and_name(doctype, name)
	own = own_pdf.is_own(to)
	if doctype not in documents.DOCTYPES and not own:
		allowed = ", ".join(documents.DOCTYPES)
		raise InvalidArgumentError(f"{doctype} cannot be sent on WhatsApp (supported: {allowed}).")
	if not frappe.db.exists(doctype, name):
		raise InvalidArgumentError(f"unknown {doctype}: {name}")
	if own:
		_require_connection(send)
		return own_pdf.resolve(doctype, name, to)

	try:
		send.check_access(doctype, name)
	except frappe.PermissionError:
		raise
	except frappe.ValidationError as exc:
		raise InvalidArgumentError(str(exc)) from exc

	_require_connection(send)
	doc = documents.load(doctype, name)
	approved = [row for row in _templates() if row["status"] == "APPROVED"]
	tpl = _resolve_template(doc, approved, template, language)
	values = _template_values(doc, tpl)

	rec = facts.contact_for(doc, (to or "").strip())
	if not rec["number"]:
		raise InvalidFieldValueError(_missing_number(doctype, name, rec.get("choices") or []))
	try:
		number = send._number(rec["number"])
	except frappe.ValidationError as exc:
		raise InvalidFieldValueError(f"`to`: {exc}") from exc

	# Not opted in does not refuse here: the confirmation card warns, and Confirm on it
	# is a manager's override (prepare_park_args). A call that skips the card refuses in send_whatsapp.
	confirmed = _as_bool(opt_in_confirmed)
	opt_in = bool(rec["opt_in"])

	return {
		"doctype": doctype,
		"name": name,
		"template": tpl["name"],
		"language": tpl["language"],
		"params": values,
		"to": number,
		"opt_in_confirmed": confirmed,
		"opt_in": opt_in,
		"contact": rec["contact"],
		"has_pdf": send._wants_pdf(tpl),
		"rendered_body": render_body(tpl["components"], values),
	}


def _require_connection(send) -> None:
	if not frappe.db.get_single_value(send.SETTINGS_DT, "connected"):
		raise InvalidArgumentError(
			"WhatsApp is not connected for this site. Connect a WhatsApp Business number in Jarvis Settings first."
		)


def prepare_park_args(call: dict) -> tuple[dict, dict]:
	"""Pre-park validation and canonicalization for ``api._run_tool``.

	Freezes the resolved ``template``, ``language``, ``to`` and the values the card shows
	(``params``) into the parked call. Confirm makes the values again from the mapping and
	refuses when they differ, so a card never sends text it did not show.
	"""
	from jarvis.whatsapp import consent, own_pdf

	resolved = resolve_send(
		call.get("doctype") or "",
		call.get("name") or "",
		template=call.get("template"),
		language=call.get("language"),
		to=call.get("to"),
		opt_in_confirmed=call.get("opt_in_confirmed", False),
	)
	if resolved.get("own"):
		return own_pdf.parked_call(resolved), resolved
	if not resolved["opt_in"] and not consent.can_override():
		raise InvalidArgumentError(consent.refusal())
	canonical_args = {k: resolved[k] for k in _CALL_KEYS if k in resolved}
	# The card shows "not opted in" and Confirm on it is the user's consent, so the parked
	# call carries it. Never taken from the model: a value it sent is replaced here.
	canonical_args["opt_in_confirmed"] = not resolved["opt_in"]
	# Preserve explicit international prefix so subsequent resolve_send / send._number
	# calls are idempotent and never prepend default_country_code a second time.
	canonical_args["to"] = f"+{resolved['to']}"
	return canonical_args, resolved


def send_whatsapp(
	doctype: str,
	name: str,
	template: str | None = None,
	language: str | None = None,
	to: str | None = None,
	opt_in_confirmed: bool = False,
	params: list[str] | None = None,
) -> dict:
	"""Send a document (documents.DOCTYPES) to its customer or supplier with an approved template.

	The values always come from the template's mapping and the document. `params` is not
	for the model: a parked call carries the values its card showed, and a send whose
	values no longer match them (the document or the mapping changed) is refused."""
	from jarvis.whatsapp import own_pdf

	_facts, _mapping, send, _tpls = _whatsapp_modules()
	resolved = resolve_send(
		doctype,
		name,
		template=template,
		language=language,
		to=to,
		opt_in_confirmed=opt_in_confirmed,
	)
	if resolved.get("own"):
		return own_pdf.deliver(resolved)
	if params is not None and (not isinstance(params, list) or params != resolved["params"]):
		raise InvalidArgumentError(
			"The message changed after it was shown (the document or the template's mapping "
			"changed). Nothing was sent. Send it again to see the new message."
		)
	if not resolved["opt_in"] and not resolved["opt_in_confirmed"]:
		# Only a confirmation card can override a missing opt-in. A run with no card
		# (an armed macro, an approved skill run) stops here.
		raise InvalidArgumentError(
			"This customer has not opted in to WhatsApp messages. Send it from chat, where the "
			"confirmation card lets the user send anyway."
		)
	result = send.send_document(
		resolved["doctype"],
		resolved["name"],
		template=resolved["template"],
		language=resolved["language"],
		params=resolved["params"],
		# With its "+": send_document normalises again and would add the country code twice.
		to=f"+{resolved['to']}",
		opt_in_confirmed=resolved["opt_in_confirmed"],
	)
	return {
		"doctype": resolved["doctype"],
		"name": resolved["name"],
		# With its "+": passed back as `to`, bare digits would get the country code again.
		"to": f"+{resolved['to']}",
		"template": resolved["template"],
		"language": resolved["language"],
		"message": result["message"],
		"wamid": result["wamid"],
		"has_pdf": resolved["has_pdf"],
		"opt_in": resolved["opt_in"],
		"opt_in_confirmed": resolved["opt_in_confirmed"],
	}
