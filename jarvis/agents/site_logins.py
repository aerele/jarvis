"""Saved logins for the agent's computer (RC23, design section 14).

A person saves a login for a website once, in a popup of the Jarvis app (never in the chat,
never through the model). When their agent's computer needs to sign in on that website,
the server reads the password and hands it to the pool in one call; the pool types it only
when the page's host is the saved host, over https. The model gets ``signed_in_as`` and
never the password.

Rules kept here:

- A login is always the CHATTING person's own, never the agent owner's: every function
  takes the person from its caller, which takes it from the session.
- The password lives only in Frappe's encrypted password store (``__Auth``). The row's
  ``secret`` column holds ``MASK``; no document is ever loaded or saved with the password
  on it. It is read in exactly one place, ``secret_of``, for the sign-in call.
- The password is held in a local named ``password`` and sent under the key ``password``:
  Frappe's error log and traceback cleaners hide values by those names. It is never put in
  a message, a log line or an exception.
"""

from __future__ import annotations

from urllib.parse import urlsplit

import frappe
from frappe import _
from frappe.utils import now_datetime

from jarvis.exceptions import InvalidArgumentError

DOCTYPE = "Jarvis Site Login"
FIELD = "secret"
MASK = "********"
MAX_PASSWORD = 256
MAX_USERNAME = 140
MAX_LABEL = 140
MAX_PER_PERSON = 200

HTTPS_ONLY = "Logins are saved only for websites that use https."
NOT_A_SITE = "Enter the website, for example portal.example.com."
NO_USERNAME = "Enter the user name."
NO_PASSWORD = "Enter the password."
TOO_LONG = "This is too long."
TOO_MANY = "You have saved too many logins. Delete one first."
NOT_FOUND = "This login was not found."


def login_host(raw) -> str:
	"""The host a login is saved for and matched on: the host the computer's address check
	(``computer._web_address``) keeps, so a login and a page are compared the same way.
	``example.com`` or ``https://example.com/login``; any other scheme is refused."""
	from jarvis.agents import computer

	if not isinstance(raw, str) or not raw.strip():
		raise InvalidArgumentError(NOT_A_SITE)
	text = raw.strip()
	if "://" in text:
		if urlsplit(text).scheme.lower() != "https":
			raise InvalidArgumentError(HTTPS_ONLY)
		address = text
	else:
		address = f"https://{text}"
	try:
		host = urlsplit(computer._web_address(address, computer.ANY_SITES)).hostname
	except InvalidArgumentError:
		raise InvalidArgumentError(NOT_A_SITE) from None
	if not host:
		raise InvalidArgumentError(NOT_A_SITE)
	return host


def list_for(person: str) -> list[dict]:
	"""The person's own logins, newest use first: ``[{name, host, username, label,
	last_used, created}]`` (``created``: when it was first saved). Never the password."""
	# system context: the role row is System Manager only (server state); the filter is
	# the person the caller took from the session.
	rows = frappe.get_all(
		DOCTYPE,
		filters={"person": person},
		fields=["name", "host", "username", "label", "last_used", "creation"],
		order_by="host asc, last_used desc, creation desc",
		limit_page_length=MAX_PER_PERSON,
	)
	return [
		{
			"name": r.name,
			"host": r.host,
			"username": r.username,
			"label": r.label or "",
			"last_used": str(r.last_used) if r.last_used else None,
			"created": str(r.creation) if r.creation else None,
		}
		for r in rows
	]


def save(person: str, host, username, password, label=None) -> dict:
	"""Save (or replace the password of) the person's login for ``host`` and ``username``.
	Returns the row as ``list_for`` shows it."""
	site = login_host(host)
	user_name = _clean(username, NO_USERNAME, MAX_USERNAME)
	shown = _clean(label, None, MAX_LABEL) if label not in (None, "") else ""
	if not isinstance(password, str) or not password:
		raise InvalidArgumentError(NO_PASSWORD)
	if len(password) > MAX_PASSWORD or "\x00" in password:
		raise InvalidArgumentError(TOO_LONG)
	name = frappe.db.get_value(DOCTYPE, {"person": person, "host": site, "username": user_name}, "name")
	if not name:
		if frappe.db.count(DOCTYPE, {"person": person}) >= MAX_PER_PERSON:
			raise InvalidArgumentError(TOO_MANY)
		# system context: the server writes the person's own row. The password is never on
		# the document: the column gets the mask and the store gets the password below.
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"person": person,
				"host": site,
				"username": user_name,
				"label": shown,
				FIELD: MASK,
			}
		)
		doc.flags.ignore_save_passwords = True
		doc.insert(ignore_permissions=True)
		name = doc.name
	elif label is not None:
		frappe.db.set_value(DOCTYPE, name, "label", shown, update_modified=False)
	from frappe.utils.password import set_encrypted_password

	set_encrypted_password(DOCTYPE, name, password, FIELD)
	return next(r for r in list_for(person) if r["name"] == name)


def delete(person: str, name) -> None:
	"""Delete the person's own login and its stored password."""
	if not isinstance(name, str) or frappe.db.get_value(DOCTYPE, name, "person") != person:
		frappe.throw(_(NOT_FOUND), frappe.DoesNotExistError)
	_remove([name])


def delete_for_person(person: str) -> None:
	"""Every login of a person, and their stored passwords (the person is deleted)."""
	# system context: the account is going; their own rows, read by the server.
	_remove(frappe.get_all(DOCTYPE, filters={"person": person}, pluck="name"))


def _remove(names: list[str]) -> None:
	from frappe.utils.password import delete_all_passwords_for

	for name in names:
		delete_all_passwords_for(DOCTYPE, name)
	if names:
		frappe.db.delete(DOCTYPE, {"name": ["in", names]})


def pick(person: str, host: str) -> tuple[frappe._dict | None, int]:
	"""``(login, how many)`` of the person's logins for exactly ``host``: the most recently
	used one (a never used one counts as oldest, then the newest saved)."""
	# system context: the chatting person's own rows (the caller took the person from the
	# session); the role row is System Manager only.
	rows = frappe.get_all(
		DOCTYPE,
		filters={"person": person, "host": host},
		fields=["name", "username", "last_used", "creation"],
		limit_page_length=MAX_PER_PERSON,
	)
	if not rows:
		return None, 0
	rows.sort(key=lambda r: (r.last_used is not None, r.last_used or r.creation, r.creation), reverse=True)
	return rows[0], len(rows)


def has_login(person: str, host: str) -> bool:
	return bool(frappe.db.exists(DOCTYPE, {"person": person, "host": host}))


def secret_of(name: str) -> str | None:
	"""The stored password of a login, for the sign-in call only. None when missing."""
	from frappe.utils.password import get_decrypted_password

	return get_decrypted_password(DOCTYPE, name, FIELD, raise_exception=False)


def touch(name: str) -> None:
	frappe.db.set_value(DOCTYPE, name, "last_used", now_datetime(), update_modified=False)


def _clean(value, empty: str | None, limit: int) -> str:
	if not isinstance(value, str) or not value.strip():
		raise InvalidArgumentError(empty or TOO_LONG)
	text = value.strip()
	if len(text) > limit or any(ord(c) < 0x20 or ord(c) == 0x7F for c in text):
		raise InvalidArgumentError(TOO_LONG)
	return text
