"""What the agent must never read: credentials, one-time keys, raw payloads and mails.

One definition for every read path. ``compute`` adds its own rule on top (it refuses
the jarvis app's doctypes too); ``get_doc``, ``get_list``, ``query`` and the exports use
only what is here, because they read Jarvis's own records on purpose.
"""

import json
import re

import frappe

from jarvis.exceptions import PermissionDeniedError
from jarvis.whatsapp.assistant import privacy

# Tier 1, every read tool: doctypes that are credential stores and nothing else. Their
# plain fields (and for a bearer token, the document name) are live sign-in tokens.
CREDENTIAL_DOCTYPES = frozenset(
	{
		"OAuth Bearer Token",
		"OAuth Authorization Code",
		"OAuth Client",
		"Token Cache",
		# The provider's user id for a social sign-in: a child table of User, dropped whole.
		"User Social Login",
	}
)
# Tier 2, ``compute`` only (``wide=True``): logs and payload stores where tokens, keys
# and password-reset links can end up. ``get_doc`` and ``get_list`` still read these on
# purpose: a user asks why a mail failed, what an error was, or what changed on a record.
PAYLOAD_DOCTYPES = frozenset(
	{
		"Error Log",
		"Email Queue",
		"Email Queue Recipient",
		"Unhandled Email",
		"Deleted Document",
		"Webhook Request Log",
		"Recorder",
		"System Console",
		"OAuth Client Role",
		"OAuth Scope",
		"OAuth Settings",
		"OAuth Provider Settings",
		"Connected App",
		"Social Login Key",
		"Social Login Keys",
		"LDAP Settings",
		"LDAP Group Mapping",
	}
)
SECRET_DOCTYPES = CREDENTIAL_DOCTYPES | PAYLOAD_DOCTYPES

# Tier 1 fields: credentials or one-time keys on doctypes the agent otherwise reads (a
# System Manager reads User, but its password-reset key is a login). Never selected,
# filtered, sorted or grouped on, and stripped from records. Besides these, every
# Password field and every text field named like a secret (SECRET_NAME).
CREDENTIAL_FIELDS = {
	# frappe
	"User": frozenset({"reset_password_key", "api_key", "api_secret"}),
	"Document Share Key": frozenset({"key"}),
	"User Invitation": frozenset({"key"}),
	"Web Form Request": frozenset({"key"}),
	"Webhook Header": frozenset({"value"}),
	"Website Settings": frozenset({"indexing_authorization_code", "indexing_refresh_token"}),
	"Google Settings": frozenset({"api_key"}),
	"Google Drive": frozenset({"refresh_token"}),
	"Push Notification Settings": frozenset({"api_key"}),
	"Email Account": frozenset({"api_key"}),
	# Request and response headers carry Authorization values; the body and the error stay
	# readable, because a user asks why a payment or a webhook call failed.
	"Integration Request": frozenset({"request_headers", "response_headers"}),
	"Webhook Request Log": frozenset({"headers"}),
	# erpnext
	"Currency Exchange Settings": frozenset({"access_key"}),
	# Query parameters sent to the exchange-rate service: the API key is one of them.
	"Currency Exchange Settings Details": frozenset({"value"}),
	"Video Settings": frozenset({"api_key"}),
	"Appointment": frozenset({"verification_token"}),
	"Bank": frozenset({"plaid_access_token"}),
	# payments
	"GoCardless Settings": frozenset({"access_token", "webhooks_secret"}),
	# India Compliance: GST portal sign-in (password and api_secret are Password fields).
	"GST Credential": frozenset({"username", "session_key", "auth_token", "app_key", "session_ip"}),
	# jarvis
	"Jarvis Mobile Device": frozenset({"secret_hash"}),
}
# Tier 2 fields, ``compute`` only: payloads that may carry a token or a one-time code.
PAYLOAD_FIELDS = {
	"Integration Request": frozenset(
		{"data", "output", "error", "url", "request_headers", "response_headers"}
	),
	# Serialized documents and exported pages (a Version can record an api_key change).
	"Version": frozenset({"data"}),
	"Access Log": frozenset({"page", "filters"}),
	# One-time codes sent by SMS for two-factor sign-in.
	"SMS Log": frozenset({"message"}),
}
SECRET_NAME = re.compile(
	r"secret|password|passwd|passcode|private_key|(?:^|_)(?:token|api_key|access_key|otp|nonce|session_id)$",
	re.IGNORECASE,
)
# Field types that can hold a secret (a Check or a Date named "password_..." cannot).
TEXT_FIELDTYPES = frozenset(
	{"Data", "Small Text", "Text", "Long Text", "Code", "Password", "Read Only", "JSON", "Text Editor"}
)

_CREDENTIAL_FOLDED = frozenset(name.casefold() for name in CREDENTIAL_DOCTYPES)
_SECRET_DOCTYPES_FOLDED = frozenset(name.casefold() for name in SECRET_DOCTYPES)


def is_secret_doctype(doctype: str, wide: bool = False) -> bool:
	"""True when ``doctype`` is refused as a whole (compared without regard to case).
	``wide`` adds the payload stores, for ``compute``."""
	if not isinstance(doctype, str):
		return False
	folded = doctype.strip().casefold()
	return folded in (_SECRET_DOCTYPES_FOLDED if wide else _CREDENTIAL_FOLDED) or privacy.hides_doctype(
		doctype
	)


def secret_fields(doctype: str, wide: bool = False) -> frozenset:
	"""The fields of ``doctype`` that hold credentials or one-time keys: the listed ones
	and every Password field. ``wide`` (``compute``) adds the payload fields and every
	text field merely NAMED like a secret. The read tools do not use the name rule: a
	site's own field called ``secret_note`` is governed by its permission level and
	mask, and users who may see it must still get it. In a chat from WhatsApp the private
	fields (``privacy``) count too."""
	return _credential_fields(doctype, wide) | privacy.hidden_fields(frappe.get_meta(doctype))


def _credential_fields(doctype: str, wide: bool = False) -> frozenset:
	meta = frappe.get_meta(doctype)
	# One scan per doctype per request. A cached answer counts only while it was built
	# from this very meta object, so clearing the meta cache clears it too.
	cache = getattr(frappe.local, "jarvis_secret_fields", None)
	if cache is None:
		cache = frappe.local.jarvis_secret_fields = {}
	hit = cache.get((doctype, wide))
	if hit and hit[0] is meta:
		return hit[1]
	found = cache[(doctype, wide)] = (meta, _scan_secret_fields(meta, doctype, wide))
	return found[1]


def _scan_secret_fields(meta, doctype: str, wide: bool) -> frozenset:
	# meta.name is the stored spelling ("user" reads the same table as "User").
	stored = getattr(meta, "name", None) or doctype
	names = set(CREDENTIAL_FIELDS.get(stored, ()))
	if wide:
		names |= PAYLOAD_FIELDS.get(stored, frozenset())
	for df in getattr(meta, "fields", None) or ():
		fieldtype, fieldname = getattr(df, "fieldtype", None), getattr(df, "fieldname", None)
		if not fieldname:
			continue
		if fieldtype == "Password" or (
			wide and fieldtype in TEXT_FIELDTYPES and SECRET_NAME.search(fieldname)
		):
			names.add(fieldname)
	return frozenset(names)


def refuse_secret_doctype(doctype: str) -> None:
	if is_secret_doctype(doctype):
		if privacy.hides_doctype(doctype):
			raise PermissionDeniedError(privacy.REFUSED.format(doctype))
		raise PermissionDeniedError(
			f"{doctype} holds credentials or raw request and mail payloads; the assistant does not read it."
		)


def refuse_secret_fields(doctype: str, names) -> None:
	"""Refuse when any of ``names`` is a secret field of ``doctype``. ``names`` are bare
	field names."""
	# Column names are not case-sensitive in MariaDB: ``API_KEY`` reads ``api_key``.
	asked = {name.casefold() for name in names if isinstance(name, str)}
	hit = sorted(name for name in secret_fields(doctype) if name.casefold() in asked)
	if hit:
		if not _credential_fields(doctype) & set(hit):
			raise PermissionDeniedError(privacy.REFUSED.format(f"{doctype} {', '.join(hit)}"))
		raise PermissionDeniedError(
			f"{doctype} field(s) {', '.join(hit)} hold credentials or one-time keys; the assistant does "
			"not read, filter or sort on them."
		)


def refuse_printed_secrets(doctype: str) -> None:
	"""Refuse to render a record of ``doctype`` when its print could show a credential.
	The standard print format renders every field not marked ``print_hide`` and a custom
	one any field it names, so the format asked for makes no difference."""
	# Every print path goes through here, so the whole-doctype refusal lives here too.
	refuse_secret_doctype(doctype)
	fields = _printable_secrets(doctype, set())
	# A print shows the stored JSON of these two as it is; it cannot be scrubbed.
	if isinstance(doctype, str) and doctype.casefold() in ("deleted document", "version"):
		fields.append(f"{doctype}.data")
	if fields:
		raise PermissionDeniedError(
			f"A print of {doctype} can show credential fields ({', '.join(fields)}), so the assistant "
			"does not make one. Read the record with get_doc instead."
		)


def _printable_secrets(doctype: str, seen: set) -> list[str]:
	"""``DocType.field`` for every secret field of ``doctype`` and its child tables that a
	print can show. A Password column holds only a mask, so it is not one."""
	seen.add(doctype)
	meta = frappe.get_meta(doctype)
	masked = {df.fieldname for df in meta.fields if df.fieldtype == "Password"}
	found = [f"{doctype}.{name}" for name in sorted(_credential_fields(doctype) - masked)]
	for df in meta.get_table_fields():
		if df.options and df.options not in seen:
			if is_secret_doctype(df.options):
				found.append(f"{doctype}.{df.fieldname}")
			else:
				found += _printable_secrets(df.options, seen)
	return found


def holds_secrets(doctype: str, _seen: set | None = None) -> bool:
	"""Whether a whole record of ``doctype`` (as a deleted copy keeps it, child rows
	included) can carry a secret: a credential or payload store, or a doctype with a
	secret field such as ``User.api_key``, itself or in a child table. A doctype that
	can no longer be read counts as one."""
	seen = _seen if _seen is not None else set()
	if doctype in seen:
		return False
	seen.add(doctype)
	if is_secret_doctype(doctype, wide=True):
		return True
	try:
		# The copy is raw JSON, outside field masking, so the name rule applies too.
		if secret_fields(doctype, wide=True):
			return True
		children = [df.options for df in frappe.get_meta(doctype).get_table_fields() if df.options]
	except Exception:
		return True
	return any(holds_secrets(child, seen) for child in children)


def scrub_deleted_copy(doctype: str, row: dict) -> dict:
	"""A Deleted Document row keeps the whole deleted record as JSON in ``data``. When
	that record was a credential record, or the row does not say what it was, the copy
	is dropped: a credential store must not be readable through its archived copy."""
	if isinstance(doctype, str) and doctype.casefold() == "deleted document" and "data" in row:
		was = row.get("deleted_doctype")
		if not isinstance(was, str) or not was or holds_secrets(was):
			row.pop("data", None)
	return row


def scrub_version_data(doctype: str, row: dict) -> dict:
	"""A Version row keeps old and new field values as JSON in ``data``. The values of
	secret fields are removed, child rows included. ``data`` is dropped whole when the row
	does not say which doctype it is about, when that doctype is a credential or payload
	store, or when the JSON cannot be read."""
	if not isinstance(doctype, str) or doctype.casefold() != "version" or not row.get("data"):
		return row
	try:
		row["data"] = _scrubbed_diff(row.get("ref_doctype"), row["data"])
	except Exception:
		# Fail closed: an unreadable diff or a doctype that no longer exists.
		row.pop("data", None)
	return row


def _scrubbed_diff(ref_doctype: str, data: str) -> str:
	"""``data`` of a Version of ``ref_doctype`` without secret values; raises when that
	cannot be guaranteed. See ``frappe.core.doctype.version.version.get_diff``."""
	if not ref_doctype or is_secret_doctype(ref_doctype, wide=True):
		raise ValueError("no doctype to check the values against")
	diff = json.loads(data)
	meta = frappe.get_meta(ref_doctype)
	if diff.get("changed"):
		diff["changed"] = _without_secret_changes(ref_doctype, diff["changed"])
	# (table field, row index, row name, changes)
	rows = []
	for table_field, index, row_name, changes in diff.get("row_changed") or ():
		child = _child_doctype(meta, table_field)
		if child:
			rows.append([table_field, index, row_name, _without_secret_changes(child, changes)])
	if "row_changed" in diff:
		diff["row_changed"] = rows
	# (table field, whole child row)
	for key in ("added", "removed"):
		if key not in diff:
			continue
		kept = []
		for table_field, child_row in diff[key]:
			child = _child_doctype(meta, table_field)
			if child:
				kept.append([table_field, strip_secret_fields(child, child_row, wide=True)])
		diff[key] = kept
	return json.dumps(diff, separators=(",", ":"))


def _child_doctype(meta, table_field: str) -> str | None:
	"""The doctype of a table field's rows; None when it is unknown or a secret store."""
	df = meta.get_field(table_field)
	if not df or not df.options or is_secret_doctype(df.options, wide=True):
		return None
	return df.options


def _without_secret_changes(doctype: str, changes: list) -> list:
	"""``[field, old, new]`` entries of ``doctype``, without those of secret fields."""
	secret = {name.casefold() for name in secret_fields(doctype, wide=True)}
	return [change for change in changes if change[0].casefold() not in secret]


def strip_secret_fields(doctype: str, record: dict, hidden=is_secret_doctype, wide: bool = False) -> dict:
	"""``record`` (a document or a row) without its secret fields, child rows included.
	A child table whose doctype ``hidden`` says is refused is dropped whole."""
	for name in secret_fields(doctype, wide):
		record.pop(name, None)
	scrub_deleted_copy(doctype, record)
	scrub_version_data(doctype, record)
	for df in getattr(frappe.get_meta(doctype), "get_table_fields", list)():
		if hidden(df.options):
			record.pop(df.fieldname, None)
			continue
		for child in record.get(df.fieldname) or ():
			if isinstance(child, dict):
				strip_secret_fields(df.options, child, hidden, wide)
	return record
