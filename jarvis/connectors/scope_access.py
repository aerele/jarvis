"""What a sign-in's scopes let a connector do: the access levels an admin picks
from, and which scopes each of the vendor's tools accepts.

A bring-your-own-app sign-in asks for the scopes of the level the admin picked
(stored as the row's ``MCP OAuth Client.scope``). The vendor answers with the
scopes the user actually granted (``MCP OAuth Token.granted_scopes``), and only
the tools those scopes cover are shown and callable.

Tool scopes come from Google's per-tool MCP reference pages ("Authorization
Scopes", any one of). A tool missing from a map is unknown: never hidden, and
the vendor's own ``insufficient_scope`` answer still applies. No frappe import.
"""

from __future__ import annotations

from dataclasses import dataclass

_GOOGLE_PREFIX = "https://www.googleapis.com/auth/"
_GMAIL_FULL = "https://mail.google.com/"


@dataclass(frozen=True)
class Level:
	key: str
	label: str
	#: Space-separated, in the form the authorize request sends.
	scopes: str


def _google(*names: str) -> str:
	return " ".join(_GOOGLE_PREFIX + name for name in names)


# The default level of each preset (the first) is the catalog's own ``scopes``,
# so a row seeded before levels existed reads as that level.
_LEVELS: dict[str, tuple[Level, ...]] = {
	"Gmail": (
		Level("read_write", "Read, draft and send", _google("gmail.readonly", "gmail.compose")),
		Level("read", "Read only", _google("gmail.readonly")),
		Level(
			"full",
			"Full: also labels, trash, spam and filters",
			_google("gmail.modify", "gmail.compose", "gmail.settings.basic"),
		),
	),
	"Google Calendar": (
		Level(
			"read_write",
			"See calendars, create and change events",
			_google("calendar.calendarlist.readonly", "calendar.events", "calendar.events.freebusy"),
		),
		Level(
			"read",
			"See calendars and events only",
			_google("calendar.calendarlist.readonly", "calendar.events.readonly", "calendar.events.freebusy"),
		),
	),
	"Google Drive": (
		Level(
			"read_write",
			"Read all files, change files Jarvis creates",
			_google("drive.readonly", "drive.file"),
		),
		Level("read", "Read files only", _google("drive.readonly")),
		Level("full", "Read and change all files", _google("drive")),
	),
	"Google Sheets": (
		Level(
			"read_write",
			"Read and edit spreadsheets",
			_google("drive.readonly", "drive.file", "spreadsheets.readonly", "spreadsheets"),
		),
		Level("read", "Read spreadsheets only", _google("drive.readonly", "spreadsheets.readonly")),
	),
	"Google Docs": (
		Level(
			"read_write",
			"Read and edit documents",
			_google("drive.readonly", "drive.file", "documents.readonly", "documents"),
		),
		Level("read", "Read documents only", _google("drive.readonly", "documents.readonly")),
	),
}

_MAIL = "mail.google.com"
_GMAIL_READ = frozenset(
	{_MAIL, "gmail.messages", "gmail.messages.readonly", "gmail.modify", "gmail.readonly"}
)
_GMAIL_LABEL = frozenset({_MAIL, "gmail.messages", "gmail.messages.modify", "gmail.modify"})
_GMAIL_TRASH = frozenset({_MAIL, "gmail.messages", "gmail.messages.delete", "gmail.modify"})
_GMAIL_MODIFY = frozenset({_MAIL, "gmail.messages", "gmail.modify"})
_CAL_READ = frozenset({"calendar", "calendar.events", "calendar.events.readonly", "calendar.readonly"})
_CAL_WRITE = frozenset({"calendar", "calendar.events"})
_DRIVE_READ = frozenset(
	{
		"drive",
		"drive.appdata",
		"drive.file",
		"drive.meet.readonly",
		"drive.metadata",
		"drive.metadata.readonly",
		"drive.photos.readonly",
		"drive.readonly",
	}
)
_DRIVE_WRITE = frozenset({"drive", "drive.appdata", "drive.file"})
_SHEETS_READ = frozenset({"drive.readonly", "spreadsheets.readonly", "drive", "drive.file", "spreadsheets"})
_SHEETS_WRITE = frozenset({"drive", "drive.file", "spreadsheets"})

# Gmail's trash_message page is missing (404), so it stays unknown on purpose.
_TOOL_SCOPES: dict[str, dict[str, frozenset[str]]] = {
	"Gmail": {
		"search_threads": _GMAIL_READ,
		"get_thread": _GMAIL_READ,
		"get_message": _GMAIL_READ,
		"create_draft": frozenset({_MAIL, "gmail.modify", "gmail.compose"}),
		"update_draft": frozenset({_MAIL, "gmail.compose", "gmail.drafts", "gmail.modify"}),
		"get_draft": frozenset(
			{
				_MAIL,
				"gmail.modify",
				"gmail.compose",
				"gmail.readonly",
				"gmail.drafts",
				"gmail.drafts.readonly",
			}
		),
		"list_drafts": frozenset({_MAIL, "gmail.modify", "gmail.compose", "gmail.readonly"}),
		"send_message": frozenset({_MAIL, "gmail.compose", "gmail.modify", "gmail.send", "gmail.send.self"}),
		"reply": frozenset({_MAIL, "gmail.send", "gmail.modify", "gmail.compose"}),
		"forward": frozenset({_MAIL, "gmail.modify"}),
		"list_labels": frozenset({_MAIL, "gmail.modify", "gmail.readonly", "gmail.labels", "gmail.metadata"}),
		"create_label": frozenset({_MAIL, "gmail.labels", "gmail.labels.create", "gmail.modify"}),
		"update_label": frozenset({_MAIL, "gmail.labels", "gmail.modify"}),
		"label_message": frozenset({_MAIL, "gmail.modify"}),
		"label_thread": _GMAIL_LABEL,
		"unlabel_message": _GMAIL_LABEL,
		"unlabel_thread": _GMAIL_LABEL,
		"update_message_labels": _GMAIL_LABEL,
		"trash_thread": _GMAIL_TRASH,
		"untrash_message": _GMAIL_TRASH,
		"untrash_thread": _GMAIL_TRASH,
		"mark_message_spam": _GMAIL_MODIFY,
		"mark_thread_spam": _GMAIL_MODIFY,
		"unmark_message_spam": _GMAIL_MODIFY,
		"unmark_thread_spam": _GMAIL_MODIFY,
		"apply_sensitive_message_label": _GMAIL_MODIFY,
		"apply_sensitive_thread_label": _GMAIL_MODIFY,
		"create_filter": frozenset({"gmail.settings.basic", "gmail.settings.filters"}),
		"list_filters": frozenset(
			{
				_MAIL,
				"gmail.modify",
				"gmail.readonly",
				"gmail.settings.basic",
				"gmail.settings.filters",
				"gmail.settings.filters.readonly",
			}
		),
	},
	"Google Calendar": {
		"list_events": _CAL_READ,
		"get_event": _CAL_READ,
		"search_events": _CAL_READ,
		"list_calendars": frozenset(
			{"calendar", "calendar.readonly", "calendar.calendarlist", "calendar.calendarlist.readonly"}
		),
		"suggest_time": frozenset(
			{
				"calendar",
				"calendar.readonly",
				"calendar.events",
				"calendar.events.freebusy",
				"calendar.freebusy",
			}
		),
		"create_event": _CAL_WRITE,
		"update_event": _CAL_WRITE,
		"delete_event": _CAL_WRITE,
		"respond_to_event": _CAL_WRITE,
	},
	"Google Drive": {
		"search_files": _DRIVE_READ,
		"read_file_content": _DRIVE_READ,
		"download_file_content": _DRIVE_READ,
		"get_file_metadata": _DRIVE_READ,
		"list_recent_files": _DRIVE_READ,
		"get_file_permissions": _DRIVE_READ,
		"list_file_revisions": _DRIVE_READ,
		"get_shared_drive_metadata": frozenset({"drive", "drive.readonly"}),
		"list_shared_drives": frozenset({"drive", "drive.readonly"}),
		"create_file": _DRIVE_WRITE,
		"update_file": _DRIVE_WRITE,
		"copy_file": _DRIVE_WRITE,
		"trash_file": _DRIVE_WRITE,
		"upload_file_revision": _DRIVE_WRITE,
		"request_access": frozenset({"drive", "drive.file"}),
	},
	"Google Sheets": {
		"get_spreadsheet": _SHEETS_READ,
		"get_values": _SHEETS_READ,
		"update_values": _SHEETS_WRITE,
		"append_values": _SHEETS_WRITE,
		"update_spreadsheet": _SHEETS_WRITE,
		"update_formulas": _SHEETS_WRITE,
		"batch_clear_values": _SHEETS_WRITE,
		"insert_dimension": _SHEETS_WRITE,
		"copy_sheet_to_another_spreadsheet": _SHEETS_WRITE,
	},
	"Google Docs": {
		"read_doc": frozenset({"drive.readonly", "documents.readonly", "drive", "drive.file", "documents"}),
		"update_doc": frozenset({"drive", "drive.file", "documents"}),
	},
}


def levels(preset: str) -> tuple[Level, ...]:
	"""The access levels an admin may pick for ``preset``; empty when it has none."""
	return _LEVELS.get((preset or "").strip(), ())


def level_by_key(preset: str, key: str) -> Level | None:
	return next((level for level in levels(preset) if level.key == key), None)


def level_key(preset: str, scope: str) -> str:
	"""The key of the level whose scopes are exactly ``scope``, else ``""``."""
	wanted = normalize(scope)
	return next((level.key for level in levels(preset) if normalize(level.scopes) == wanted), "")


def covers(preset: str, action: str, granted_scope: str) -> bool | None:
	"""Whether ``granted_scope`` lets ``action`` run. ``None`` when that is unknown:
	the preset or action has no map, or no granted scopes are recorded."""
	accepted = _TOOL_SCOPES.get((preset or "").strip(), {}).get(action)
	granted = normalize(granted_scope)
	if accepted is None or not granted:
		return None
	return bool(accepted & granted)


def normalize(scope: str | None) -> frozenset[str]:
	"""Scope strings in their short form, so a full URL and a short name compare equal."""
	return frozenset(_short(token) for token in (scope or "").split() if token)


def _short(token: str) -> str:
	if token.rstrip("/") == _GMAIL_FULL.rstrip("/"):
		return _MAIL
	return token[len(_GOOGLE_PREFIX) :] if token.startswith(_GOOGLE_PREFIX) else token
