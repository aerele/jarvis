"""An app's failure in plain words (SLC-S4a, connected apps design 8.3).

One map from what went wrong to the sentence a person (and an agent) reads, used by every
surface: the fenced error of ``tools.call_connector`` and the notes of a routine's app watch
(``agents.trigger_apps``). A sentence names the app by its label and ends with the next step.

Only ``tool_error`` carries the app's own words. They are cut to ``APP_WORDS_MAX`` characters
and flattened to plain text (no line breaks, no control characters); the caller puts the whole
sentence inside the untrusted-data fence, because an app can put instructions in its error text.
Every other sentence is written here, so it needs no fence, and the app's reason is left out.

No frappe import except the translation call: unit-tested flat.
"""

from __future__ import annotations

import re

from frappe import _ as translate


def _(text: str) -> str:
	"""The translation of ``text``; the English text itself when no site is loaded."""
	try:
		return translate(text)
	except Exception:
		return text


APP_WORDS_MAX = 200

NOT_CONNECTED = "not_connected"
SIGN_IN_ENDED = "sign_in_ended"
SCOPE = "scope"
GOOGLE_PROJECT = "google_project"
BUSY = "busy"
TOOL_ERROR = "tool_error"

# The broker's own codes and the keys above, mapped to one key of the table.
_KEY_OF = {
	"not_connected": NOT_CONNECTED,
	"connector_not_ready": NOT_CONNECTED,
	"sign_in_ended": SIGN_IN_ENDED,
	"scope": SCOPE,
	"google_project": GOOGLE_PROJECT,
	"busy": BUSY,
	"circuit_open": BUSY,
	"at_capacity": BUSY,
	"rate_limited": BUSY,
	"tool_error": TOOL_ERROR,
	"rpc_error": TOOL_ERROR,
	"protocol_error": TOOL_ERROR,
}
# What the bench wrote at the start of an ``http_error`` message (``mcp_client._http_message``):
# "<headline> (HTTP 403)." The status is read from there; the app's reason follows it.
_HTTP_HEAD = re.compile(r"The connector [^()]{0,100}\(HTTP (\d{3})\)\.")
_SCOPE_HEAD = "needs permissions this sign-in did not grant"
# Where Google says its API is off for the customer's project (the reason it gives with a 403).
_GOOGLE_MARKERS = ("accessnotconfigured", "service_disabled", "has not been used in project")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f  ]+")


def code_of(error) -> str:
	"""The key of the table for a broker error ``{code, message}``. A 401 is a sign-in that has
	ended, a 403 that names a missing permission is ``scope``, a 403 whose reason says the API is
	off for the Google project is ``google_project``, a 429 is ``busy``; every other app answer is
	``tool_error`` (the app's own words); a code that is not an app's (the bench wrote it) is
	returned as it is."""
	if not isinstance(error, dict):
		return TOOL_ERROR
	code = str(error.get("code") or "")
	if code != "http_error":
		return _KEY_OF.get(code, code)
	message = str(error.get("message") or "")
	found = _HTTP_HEAD.match(message)
	status = int(found.group(1)) if found else 0
	if status == 401:
		return SIGN_IN_ENDED
	if status == 429:
		return BUSY
	if status == 403:
		if _SCOPE_HEAD in message[: found.end()]:
			return SCOPE
		if any(mark in message.lower() for mark in _GOOGLE_MARKERS):
			return GOOGLE_PROJECT
	return TOOL_ERROR


def words(code, app_label, app_text=None) -> str:
	"""The plain sentence for ``code`` (a key of the table or a broker code) about the app
	``app_label``. ``app_text``: the app's own words, used only by ``tool_error`` (and by a code
	this table does not know), cut to ``APP_WORDS_MAX`` characters as plain text."""
	label = _label(app_label)
	head = label[:1].upper() + label[1:]  # for a sentence that starts with the name
	key = _KEY_OF.get(str(code or ""), str(code or ""))
	if key == NOT_CONNECTED:
		return _("You have not connected {0} yet. Connect it in Settings.").format(label)
	if key == SIGN_IN_ENDED:
		return _("Your sign-in to {0} has ended. Connect it again in Settings.").format(label)
	if key == SCOPE:
		return _(
			"{0} needs a permission you did not give. Connect it again and allow every permission."
		).format(head)
	if key == GOOGLE_PROJECT:
		return _(
			"{0} is not switched on for your company's Google project. Ask whoever set up Google in Jarvis."
		).format(head)
	if key == BUSY:
		return _("{0} is busy. I will not repeat a change. Try again in a few minutes.").format(head)
	if spoken := plain_text(app_text):
		return _("{0} said: {1}").format(head, spoken)
	if key == TOOL_ERROR:
		return _("{0} reported an error.").format(head)
	return _("{0} could not do that ({1}).").format(head, re.sub(r"[^a-z0-9_]", "", key.lower())[:40])


def plain_text(text, limit: int = APP_WORDS_MAX) -> str:
	"""``text`` as one line of plain text: control characters and line breaks turned into single
	spaces, then cut to ``limit`` characters."""
	if not isinstance(text, str):
		return ""
	return " ".join(_CONTROL.sub(" ", text).split())[:limit].strip()


def _label(app_label) -> str:
	return plain_text(app_label, 60) or "the app"
