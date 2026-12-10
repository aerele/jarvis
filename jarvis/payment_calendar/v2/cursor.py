"""Sign page positions in the context of a request binding."""

import base64
import hmac
import json
import re

from jarvis.payment_calendar.v2 import secret
from jarvis.payment_calendar.v2.args import _canonical_json
from jarvis.payment_calendar.v2.errors import CursorStale


def sign(binding: dict, position: dict) -> str:
	payload = _canonical_json(position)
	encoded = base64.urlsafe_b64encode(payload).decode("ascii")
	return f"{encoded}.{_mac(binding, payload)}"


def verify(token, binding) -> dict:
	if not isinstance(token, str):
		raise CursorStale
	encoded, _, tag = token.partition(".")
	if not re.fullmatch(r"[a-f0-9]{64}", tag):
		raise CursorStale
	try:
		payload = base64.b64decode(encoded, altchars=b"-_", validate=True)
	except ValueError:
		raise CursorStale from None
	if base64.urlsafe_b64encode(payload).decode("ascii") != encoded:
		raise CursorStale
	if not hmac.compare_digest(_mac(binding, payload), tag):
		raise CursorStale
	try:
		position = json.loads(payload)
	except (ValueError, RecursionError):
		raise CursorStale from None
	if not isinstance(position, dict):
		raise CursorStale
	return position


def _mac(binding, payload):
	key = secret.derive("pcal2-cursor")
	return hmac.digest(key, _canonical_json(binding) + b"\n" + payload, "sha256").hex()
