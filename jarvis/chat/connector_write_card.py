"""The approval card of a connector WRITE (``call_connector``), kind ``connector_write``.

Built at park from the exact arguments that are sealed and run on Confirm (the gate hands
``build`` the same ``args`` it stores), so what the person approves is what runs. The card
carries ``args_sha256``, the hash of those arguments, and the seal also binds the card's own
hash (``pending_actions._seal.card_sha256``): a card edited in the table, or arguments
swapped after the card was shown, never dispatch.

GitHub gets a plain title per action, the target (owner, repo, branch, base, number), the pull
request's title and body and, for a file write, one entry per file with a unified diff against
what the branch holds now. That base is read with ``get_file_contents`` through the SAME
connector row and credential as the person (``broker.call``), inside a time budget. The only
tool this module ever calls is that read; a write is never sent while a card is built. Every
other connector gets a title and its arguments as redacted rows.

No raw network or SQL here; all I/O goes through the broker.
"""

from __future__ import annotations

import difflib
import hashlib
import re
import time

KIND = "connector_write"

MAX_DIFF_LINES = 400  # per file, headers included
MAX_FILE_BYTES = 200 * 1024  # either side; a larger file shows no diff
MAX_FETCHED_FILES = 20  # base reads per card
MAX_LISTED_FILES = 100
FETCH_BUDGET_S = 8.0  # all base reads together
MAX_TOTAL_DIFF_LINES = 1500  # all files together, so the stored card stays small
MAX_TOTAL_DIFF_CHARS = 150_000
_MIN_CALL_S = 0.5
_MAX_ROWS = 20
_MAX_VALUE = 500
_MAX_BODY = 4000

_READ_ACTION = "get_file_contents"
_SHA_RE = re.compile(r"\(SHA: ([0-9a-f]{7,64})\)")
_MISSING_RE = re.compile(r"not found|no matches|404|does not exist|no such", re.IGNORECASE)

# Why a file has no diff (``files[].diff_reason``).
TOO_LARGE = "too_large"
BINARY = "binary"
FETCH_FAILED = "fetch_failed"
TIMEOUT = "timeout"
NOT_FETCHED = "not_fetched"
CARD_LIMIT = "card_limit"

_FILE_WRITES = ("create_or_update_file", "push_files", "delete_file")


def build(args: dict) -> dict:
	"""The card for ``call_connector(**args)``. Never raises: any failure in the GitHub
	shape falls back to the generic card (title + redacted rows)."""
	a = args if isinstance(args, dict) else {}
	connector = str(a.get("connector") or "")
	action = str(a.get("action") or "")
	inner = a.get("args") if isinstance(a.get("args"), dict) else {}
	card = {
		"kind": KIND,
		"connector": connector,
		"connector_label": connector,
		"action": action,
		"args_sha256": args_sha256(a),
	}
	try:
		row = _row(connector)
		if row is not None:
			card["connector_label"] = str(row.get("label") or connector)
		if row is not None and row.get("preset") == "GitHub":
			card.update(_github(connector, action, inner))
			return card
	except Exception:
		import frappe

		frappe.log_error(title="connector_write_card: github shape failed", message=frappe.get_traceback())
	card.update(_generic(a, connector, action, inner))
	return card


def args_sha256(args) -> str:
	"""Hash of the call exactly as the seal stores it (``_seal.canonical``)."""
	from jarvis.chat.pending_actions import _seal

	return hashlib.sha256(_seal.canonical(args).encode()).hexdigest()


def _row(connector: str):
	if not connector:
		return None
	from jarvis.connectors import broker

	return broker.resolve_for_status(connector)


# --------------------------------------------------------------------------- #
# generic
# --------------------------------------------------------------------------- #
def _generic(args: dict, connector: str, action: str, inner: dict) -> dict:
	from jarvis import api
	from jarvis.connectors import broker

	rows = []
	for key, value in list(inner.items())[:_MAX_ROWS]:
		shown = broker.redact_for_display(value)
		rows.append({"label": str(key), "value": _text(shown, _MAX_VALUE)})
	more = max(0, len(inner) - _MAX_ROWS)
	return {
		"title": _generic_title(args, action),
		"summary": api._describe_call("call_connector", args),
		"confirm_label": "Confirm",
		"target": None,
		"rows": rows,
		"rows_more": more,
	}


def _generic_title(args: dict, action: str) -> str:
	from jarvis import api

	return api._describe_call("call_connector", args) if action else "Change an outside app"


def _text(value, limit: int) -> str:
	import json

	text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
	return text if len(text) <= limit else text[:limit] + "..."


# --------------------------------------------------------------------------- #
# GitHub
# --------------------------------------------------------------------------- #
def _github(connector: str, action: str, inner: dict) -> dict:
	from jarvis import api

	owner = _s(inner.get("owner"))
	repo = _s(inner.get("repo"))
	full = f"{owner}/{repo}" if owner and repo else ""
	number = _number(inner)
	branch = _s(inner.get("branch")) or _s(inner.get("head"))
	base = _s(inner.get("base")) or _s(inner.get("from_branch"))
	out = {
		"summary": api._describe_call("call_connector", {"connector": connector, "action": action}),
		"target": {
			"owner": owner or None,
			"repo": repo or None,
			"branch": branch or None,
			"base": base or None,
			"number": number,
		},
		"confirm_label": "Confirm",
	}
	where = f" in {full}" if full else ""
	if action in _FILE_WRITES:
		out.update(_file_write(connector, action, inner, owner, repo, branch, full))
	elif action == "create_pull_request":
		out["title"] = f"Open a pull request{where}"
		out["confirm_label"] = "Open pull request"
		out["pull_request"] = {
			"title": _text(_s(inner.get("title")), _MAX_VALUE),
			"body": _text(_s(inner.get("body")), _MAX_BODY),
			"head": branch or None,
			"base": base or None,
			"draft": bool(inner.get("draft")),
		}
	elif action == "merge_pull_request":
		out["title"] = f"Merge pull request #{number}{where}" if number else f"Merge a pull request{where}"
		out["confirm_label"] = "Merge"
		out["merge"] = {
			"method": _s(inner.get("merge_method")) or None,
			"commit_title": _text(_s(inner.get("commit_title")), _MAX_VALUE) or None,
			"commit_message": _text(_s(inner.get("commit_message")), _MAX_BODY) or None,
		}
	elif action == "issue_write":
		creating = _s(inner.get("method")) != "update"
		if creating:
			out["title"] = f"Create issue{where}"
			out["confirm_label"] = "Create issue"
		else:
			out["title"] = f"Update issue #{number}{where}" if number else f"Update an issue{where}"
		out["issue"] = {
			"title": _text(_s(inner.get("title")), _MAX_VALUE) or None,
			"body": _text(_s(inner.get("body")), _MAX_BODY) or None,
			"state": _s(inner.get("state")) or None,
		}
	elif action == "create_branch":
		out["title"] = f"Create branch {branch}{where}" if branch else f"Create a branch{where}"
		out["confirm_label"] = "Create branch"
	else:
		generic = _generic({"connector": connector, "action": action, "args": inner}, connector, action, inner)
		out["title"] = f"{_humanize(action)}{where}"
		out["rows"] = generic["rows"]
		out["rows_more"] = generic["rows_more"]
	return out


def _humanize(action: str) -> str:
	text = (action or "change").replace("_", " ").strip()
	return text[:1].upper() + text[1:]


def _s(value) -> str:
	return value.strip() if isinstance(value, str) else ""


def _number(inner: dict):
	for key in ("pullNumber", "pull_number", "issue_number", "number"):
		value = inner.get(key)
		if isinstance(value, bool):
			continue
		if isinstance(value, int):
			return value
		if isinstance(value, str) and value.strip().isdigit():
			return int(value.strip())
	return None


def _file_write(connector, action, inner, owner, repo, branch, full) -> dict:
	"""title, commit message, files (with diffs) of create_or_update_file / push_files /
	delete_file."""
	items = _file_items(action, inner)
	count = len(items)
	where = f" in {full}" if full else ""
	on = f" on branch {branch}" if branch else ""
	if action == "delete_file":
		name = items[0]["path"] if items else "a file"
		title = f"Delete {name} from {full}{on}" if full else f"Delete {name}{on}"
	else:
		noun = "1 file" if count == 1 else f"{count} files"
		title = f"Push {noun} to {full}{on}" if full else f"Push {noun}{on}"
	files = _files_with_diffs(connector, action, items, owner, repo, branch)
	total_add = sum(f["additions"] or 0 for f in files)
	total_del = sum(f["deletions"] or 0 for f in files)
	return {
		"title": title,
		"confirm_label": "Push" if action != "delete_file" else "Delete",
		"commit_message": _text(_s(inner.get("message")), _MAX_VALUE),
		"files": files[:MAX_LISTED_FILES],
		"files_total": count,
		"files_shown": min(count, MAX_LISTED_FILES),
		"additions": total_add,
		"deletions": total_del,
		"diff_available": bool(files) and all(f["diff_available"] for f in files),
	}


def _file_items(action: str, inner: dict) -> list[dict]:
	"""``[{path, content}]`` (content None for a delete), in call order, deduplicated by path
	with the LAST write winning, as a commit would end up."""
	if action == "push_files":
		raw = inner.get("files") if isinstance(inner.get("files"), list) else []
	else:
		raw = [{"path": inner.get("path"), "content": inner.get("content")}]
	items: dict[str, dict] = {}
	for entry in raw:
		if not isinstance(entry, dict) or not _s(entry.get("path")):
			continue
		content = entry.get("content") if action != "delete_file" and isinstance(entry.get("content"), str) else None
		items[_s(entry["path"])] = {"path": _s(entry["path"]), "content": content}
	return list(items.values())


def _files_with_diffs(connector, action, items, owner, repo, branch) -> list[dict]:
	deadline = time.monotonic() + FETCH_BUDGET_S
	files, lines_left, chars_left = [], MAX_TOTAL_DIFF_LINES, MAX_TOTAL_DIFF_CHARS
	for index, item in enumerate(items):
		new = item["content"]
		new_size = len(new.encode("utf-8", "replace")) if isinstance(new, str) else None
		if index >= MAX_FETCHED_FILES:
			base = ("unavailable", NOT_FETCHED, None)
		elif new_size is not None and new_size > MAX_FILE_BYTES:
			base = ("unavailable", TOO_LARGE, None)
		else:
			base = _read_base(connector, owner, repo, branch, item["path"], deadline)
		entry = _file_entry(item["path"], new, new_size, base, action == "delete_file", lines_left, chars_left)
		lines_left -= len(entry["diff"].splitlines()) if entry["diff"] else 0
		chars_left -= len(entry["diff"] or "")
		files.append(entry)
	return files


def _read_base(connector, owner, repo, branch, path, deadline):
	"""``(state, detail, text)``: ``("text", sha, content)``, ``("missing", None, None)`` or
	``("unavailable", reason, None)``. One ``get_file_contents`` through the person's own row;
	GitHub answers from the default branch when the branch is new."""
	remaining = deadline - time.monotonic()
	if remaining < _MIN_CALL_S:
		return ("unavailable", TIMEOUT, None)
	from jarvis.connectors import broker
	from jarvis.tools._agent_run_ctx import get_session_key

	call_args = {"owner": owner, "repo": repo, "path": path}
	if branch:
		call_args["ref"] = f"refs/heads/{branch}"
	if not owner or not repo:
		return ("unavailable", FETCH_FAILED, None)
	result = broker.call(connector, _READ_ACTION, call_args, run_id=get_session_key(), timeout=remaining)
	if not isinstance(result, dict) or not result.get("ok"):
		message = ((result or {}).get("error") or {}).get("message") or ""
		if _MISSING_RE.search(message):
			return ("missing", None, None)
		return ("unavailable", FETCH_FAILED, None)
	return _parse_read(result.get("result"))


def _parse_read(mcp) -> tuple:
	content = mcp.get("content") if isinstance(mcp, dict) else None
	sha = None
	for item in content or []:
		if not isinstance(item, dict):
			continue
		if item.get("type") == "text":
			found = _SHA_RE.search(str(item.get("text") or ""))
			sha = sha or (found.group(1) if found else None)
		elif item.get("type") == "resource_link":
			return ("unavailable", TOO_LARGE, None)
		elif item.get("type") == "resource":
			resource = item.get("resource") if isinstance(item.get("resource"), dict) else {}
			if isinstance(resource.get("text"), str):
				return ("text", sha, resource["text"])
			if resource.get("blob") is not None:
				return ("unavailable", BINARY, None)
	# No file came back (a directory, or a path match list): nothing is there to compare.
	return ("missing", None, None)


def _file_entry(path, new, new_size, base, deleting, lines_left, chars_left) -> dict:
	state, detail, old = base
	entry = {
		"path": path,
		"status": "unknown",
		"additions": None,
		"deletions": None,
		"size": new_size,
		"diff": None,
		"diff_truncated": False,
		"diff_available": False,
		"diff_reason": None,
	}
	if state == "unavailable":
		entry["diff_reason"] = detail
		entry["status"] = "deleted" if deleting else "unknown"
		return entry
	if state == "missing":
		entry["status"] = "deleted" if deleting else "added"
		old = ""
	else:
		entry["status"] = "deleted" if deleting else "modified"
		if detail:
			entry["base_sha"] = detail
	new_text = "" if deleting else new
	if not isinstance(new_text, str):
		entry["diff_reason"] = FETCH_FAILED
		return entry
	if len(old.encode("utf-8", "replace")) > MAX_FILE_BYTES or (new_size or 0) > MAX_FILE_BYTES:
		entry["diff_reason"] = TOO_LARGE
		return entry
	if lines_left <= 0 or chars_left <= 0:
		entry["diff_reason"] = CARD_LIMIT
		return entry
	entry.update(_diff(path, old, new_text, state == "missing", deleting, min(MAX_DIFF_LINES, lines_left), chars_left))
	return entry


def _diff(path, old: str, new: str, was_missing: bool, deleting: bool, line_cap: int, char_cap: int) -> dict:
	"""Unified diff of ``old`` -> ``new`` with the true +/- counts, the text cut at ``line_cap``
	lines (``diff_truncated``) and scrubbed of anything credential-shaped (``diff_redacted``)."""
	from jarvis.connectors.secret_scrub import scrub_text

	diff = list(
		difflib.unified_diff(
			old.splitlines(),
			new.splitlines(),
			fromfile="/dev/null" if was_missing else f"a/{path}",
			tofile="/dev/null" if deleting else f"b/{path}",
			n=3,
			lineterm="",
		)
	)
	additions = sum(1 for line in diff if line.startswith("+") and not line.startswith("+++"))
	deletions = sum(1 for line in diff if line.startswith("-") and not line.startswith("---"))
	truncated = len(diff) > line_cap
	text = "\n".join(diff[:line_cap])
	if len(text) > char_cap:
		text, truncated = text[:char_cap], True
	text, hidden = scrub_text(text)
	out = {
		"additions": additions,
		"deletions": deletions,
		"diff": text,
		"diff_truncated": truncated,
		"diff_available": True,
		"diff_reason": None,
	}
	if hidden:
		out["diff_redacted"] = True
	if not diff:
		out["unchanged"] = True
	return out
