"""Proof that a user holds the phone their number belongs to.

The linked user gets a code in Jarvis and sends it from that phone to the business number.
Only a keyed hash is kept, so nobody who can read the row, a manager included, learns it.
"""

import hashlib
import hmac
import re
import secrets

import frappe
from frappe.utils import add_to_date, get_datetime, now_datetime
from frappe.utils.password import get_encryption_key

USER_DT = "Jarvis WhatsApp User"
CODE_DIGITS = 6
CODE_TTL_MIN = 15
MAX_ATTEMPTS = 5
_CODE = re.compile(rf"[0-9]{{{CODE_DIGITS}}}")


def new_code(number: str, user: str) -> dict:
	"""Make a code for the user this number is linked to. It is readable only in this reply.

	An older code stops working.
	"""
	row = frappe.db.get_value(
		USER_DT, {"name": number, "user": user}, ["enabled", "verified"], as_dict=True, for_update=True
	)
	if not row or not row.enabled:
		frappe.throw(frappe._("This number is not linked to you, or it is turned off."))
	if row.verified:
		frappe.throw(frappe._("This number is already verified."))
	code = str(secrets.randbelow(10**CODE_DIGITS)).zfill(CODE_DIGITS)
	expires_at = add_to_date(now_datetime(), minutes=CODE_TTL_MIN)
	frappe.db.set_value(
		USER_DT,
		number,
		{"code_hash": _hash(number, user, code), "code_expires_at": expires_at, "code_attempts": 0},
	)
	return {"code": code, "valid_minutes": CODE_TTL_MIN}


def take_code(sender, text: str, sent_at) -> bool:
	"""True when the message is the sender's code, which also verifies the number.

	The caller holds the row's lock. A message counts as an attempt only when it is nothing
	but six digits, so ordinary chat does not use up the attempts. The hash stays until it
	expires, so a code sent twice is not stored as a message the second time.
	"""
	guess = re.sub(r"[\s-]", "", text)
	if not _CODE.fullmatch(guess) or code_state(sender, sent_at) != "pending":
		return False
	if hmac.compare_digest(sender.code_hash, _hash(sender.name, sender.user, guess)):
		if not sender.verified:
			frappe.db.set_value(USER_DT, sender.name, {"verified": 1, "verified_at": now_datetime()})
		return True
	if not sender.verified:
		frappe.db.set_value(USER_DT, sender.name, "code_attempts", sender.code_attempts + 1)
	return False


def code_state(row, at=None) -> str:
	"""`none`, `pending`, `expired` or `locked` (too many wrong codes)."""
	if not row.code_hash:
		return "none"
	if get_datetime(row.code_expires_at) < get_datetime(at or now_datetime()):
		return "expired"
	return "locked" if row.code_attempts >= MAX_ATTEMPTS else "pending"


def _hash(number: str, user: str, code: str) -> str:
	# Keyed: six digits behind a plain hash could be found by trying them all.
	message = f"{number}:{user}:{code}".encode()
	return hmac.new(get_encryption_key().encode(), message, hashlib.sha256).hexdigest()
