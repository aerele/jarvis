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
# The ONLY signals that a file is not there: GitHub MCP's own tool error for a path that is neither a
# file nor a directory (``matchFiles``), or the API's 404. Anything else is "could not read it".
_MISSING_RE = re.compile(
	r"the path does not point to a file or directory, or the file does not exist in the repository"
	r"|\b404 Not Found\b",
	re.IGNORECASE,
)

# Why a file has no diff (``files[].diff_reason``).
TOO_LARGE = "too_large"
BINARY = "binary"
FETCH_FAILED = "fetch_failed"
TIMEOUT = "timeout"
NOT_FETCHED = "not_fetched"
CARD_LIMIT = "card_limit"

_FILE_WRITES = ("create_or_update_file", "push_files", "delete_file")


class _Unshowable(Exception):
	"""The call has a shape the GitHub layout would not show exactly as sent (a repeated path, a
	malformed file entry, a value of the wrong type, an unknown method): the generic card shows it."""


# Arguments the GitHub layout of each action shows (title, target, fields). Anything else the call
# carries is listed as a redacted row. Value is the type its value must have: ``str``, ``bool`` or
# ``"num"`` (an int, or digits in a string); a value of another type makes the card generic.
_SHOWN = {
	"push_files": {"owner": str, "repo": str, "branch": str, "message": str, "files": list},
	"create_or_update_file": {
		"owner": str,
		"repo": str,
		"path": str,
		"content": str,
		"message": str,
		"branch": str,
	},
	"delete_file": {"owner": str, "repo": str, "path": str, "message": str, "branch": str},
	"create_pull_request": {
		"owner": str,
		"repo": str,
		"title": str,
		"body": str,
		"head": str,
		"base": str,
		"draft": bool,
	},
	"merge_pull_request": {
		"owner": str,
		"repo": str,
		"merge_method": str,
		"commit_title": str,
		"commit_message": str,
	},
	"issue_write": {"owner": str, "repo": str, "method": str, "title": str, "body": str, "state": str},
	"create_branch": {"owner": str, "repo": str, "branch": str, "from_branch": str},
}
_NUMBER_KEYS = ("pullNumber", "pull_number", "issue_number", "number")
_NUMBERED = ("merge_pull_request", "issue_write")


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
	except _Unshowable:
		pass  # a shape the GitHub layout would not show as sent: the generic card lists every argument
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

	_check_shape(action, inner)
	owner = _s(inner.get("owner"))
	repo = _s(inner.get("repo"))
	full = f"{owner}/{repo}" if owner and repo else ""
	number_key, number = _number(inner)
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
	shown = set(_SHOWN.get(action, ()))
	if number_key and action in _NUMBERED:
		shown.add(number_key)
	if action in _FILE_WRITES:
		out.update(_file_write(connector, action, inner, owner, repo, branch, full))
	elif action == "create_pull_request":
		out["title"] = f"Open a pull request{where}"
		out["confirm_label"] = "Open pull request"
		out["pull_request"] = {
			"title": _free(inner.get("title"), _MAX_VALUE),
			"body": _free(inner.get("body"), _MAX_BODY),
			"head": branch or None,
			"base": base or None,
			"draft": bool(inner.get("draft")),
		}
	elif action == "merge_pull_request":
		out["title"] = f"Merge pull request #{number}{where}" if number else f"Merge a pull request{where}"
		out["confirm_label"] = "Merge"
		out["merge"] = {
			"method": _s(inner.get("merge_method")) or None,
			"commit_title": _free(inner.get("commit_title"), _MAX_VALUE) or None,
			"commit_message": _free(inner.get("commit_message"), _MAX_BODY) or None,
			**_merge_context(connector, owner, repo, number),
		}
	elif action == "issue_write":
		method = inner.get("method")
		if method == "create":
			out["title"] = f"Create issue{where}"
			out["confirm_label"] = "Create issue"
		elif method == "update":
			out["title"] = f"Update issue #{number}{where}" if number else f"Update an issue{where}"
		else:
			raise _Unshowable("issue_write method")
		out["issue"] = {
			"method": method,
			"title": _free(inner.get("title"), _MAX_VALUE) or None,
			"body": _free(inner.get("body"), _MAX_BODY) or None,
			"state": _s(inner.get("state")) or None,
		}
	elif action == "create_branch":
		out["title"] = f"Create branch {branch}{where}" if branch else f"Create a branch{where}"
		out["confirm_label"] = "Create branch"
	else:
		out["title"] = f"{_humanize(action)}{where}"
		shown = {"owner", "repo"}
	hidden = {k: v for k, v in inner.items() if k not in shown}
	if hidden:
		rows, more = _rows(hidden)
		out["rows"], out["rows_more"] = rows, more
	return out


def _check_shape(action: str, inner: dict) -> None:
	"""Raise ``_Unshowable`` when a value the GitHub layout shows has the wrong type, so a
	value is never shown as something it is not (or as nothing)."""
	for key, kind in _SHOWN.get(action, {}).items():
		if key not in inner or inner[key] is None:
			continue
		value = inner[key]
		if kind is bool:
			if not isinstance(value, bool):
				raise _Unshowable(key)
		elif not isinstance(value, kind):
			raise _Unshowable(key)
	if action in _NUMBERED:
		used = [k for k in _NUMBER_KEYS if k in inner]
		if len(used) > 1 or any(not _is_number(inner[k]) for k in used):
			raise _Unshowable("number")


def _is_number(value) -> bool:
	return (isinstance(value, int) and not isinstance(value, bool)) or (
		isinstance(value, str) and value.strip().isdigit()
	)


def _free(value, limit: int) -> str:
	"""A free-text value for the card: credential-shaped text masked FIRST, then cut, so a
	secret is never cut in half and shown."""
	from jarvis.connectors.secret_scrub import scrub_text

	text = value.strip() if isinstance(value, str) else ""
	return _text(scrub_text(text)[0], limit)


def _rows(values: dict) -> tuple[list, int]:
	from jarvis.connectors import broker

	rows = [
		{"label": str(k), "value": _text(broker.redact_for_display(v), _MAX_VALUE)}
		for k, v in list(values.items())[:_MAX_ROWS]
	]
	return rows, max(0, len(values) - _MAX_ROWS)


# --------------------------------------------------------------------------- #
# merge: checks and reviews (read-only, fail soft)
# --------------------------------------------------------------------------- #
def _merge_context(connector, owner, repo, number) -> dict:
	"""``{checks, reviews}`` read with ``pull_request_read`` (get_check_runs, get_status,
	get_reviews) through the person's own row inside the shared time budget. Each part is
	``{"available": False}`` when it could not be read; a merge card never fails over it."""
	empty = {"checks": {"available": False}, "reviews": {"available": False}}
	if not (owner and repo and number):
		return empty
	deadline = time.monotonic() + FETCH_BUDGET_S
	try:
		runs = _pr_read(connector, "get_check_runs", owner, repo, number, deadline)
		status = _pr_read(connector, "get_status", owner, repo, number, deadline)
		reviews = _pr_read(connector, "get_reviews", owner, repo, number, deadline)
		return {"checks": _checks(runs, status), "reviews": _reviews(reviews)}
	except Exception:
		return empty


def _pr_read(connector, method, owner, repo, number, deadline):
	remaining = deadline - time.monotonic()
	if remaining < _MIN_CALL_S:
		return None
	from jarvis.connectors import broker
	from jarvis.tools._agent_run_ctx import get_session_key

	args = {"method": method, "owner": owner, "repo": repo, "pullNumber": number}
	result = broker.call(connector, "pull_request_read", args, run_id=get_session_key(), timeout=remaining)
	if not isinstance(result, dict) or not result.get("ok"):
		return None
	return _json_of(result.get("result"))


def _json_of(mcp):
	import json

	if not isinstance(mcp, dict):
		return None
	structured = mcp.get("structuredContent")
	if isinstance(structured, (dict, list)) and structured:
		return structured
	for item in mcp.get("content") or []:
		if isinstance(item, dict) and item.get("type") == "text":
			try:
				value = json.loads(item.get("text") or "")
			except ValueError:
				continue
			if isinstance(value, (dict, list)):
				return value
	return None


def _items(data, *keys) -> list | None:
	if isinstance(data, list):
		return data
	if isinstance(data, dict):
		for key in keys:
			if isinstance(data.get(key), list):
				return data[key]
	return None


def _checks(runs, status) -> dict:
	items = _items(runs, "check_runs")
	if items is None:
		return {"available": False}
	shown = []
	for run in items:
		if isinstance(run, dict):
			shown.append(
				{
					"name": _free(run.get("name"), 100),
					"status": _free(run.get("status"), 30),
					"conclusion": _free(run.get("conclusion"), 30) or None,
				}
			)
	failed = sum(
		1 for r in shown if r["conclusion"] in ("failure", "timed_out", "cancelled", "action_required")
	)
	pending = sum(1 for r in shown if r["status"] != "completed")
	out = {
		"available": True,
		"total": len(shown),
		"failed": failed,
		"pending": pending,
		"passed": len(shown) - failed - pending,
		"items": shown[:_MAX_ROWS],
	}
	if isinstance(status, dict) and isinstance(status.get("state"), str):
		out["status_state"] = status["state"][:30]
	return out


def _reviews(data) -> dict:
	items = _items(data, "reviews")
	if items is None:
		return {"available": False}
	latest: dict[str, str] = {}
	for review in items:
		if not isinstance(review, dict):
			continue
		user = review.get("user") if isinstance(review.get("user"), dict) else {}
		state = str(review.get("state") or "")
		if user.get("login") and state not in ("COMMENTED", "PENDING"):
			latest[str(user["login"])] = state
	shown = [{"user": _free(u, 60), "state": st[:30]} for u, st in latest.items()]
	return {
		"available": True,
		"approved": sum(1 for r in shown if r["state"] == "APPROVED"),
		"changes_requested": sum(1 for r in shown if r["state"] == "CHANGES_REQUESTED"),
		"items": shown[:_MAX_ROWS],
	}


def _humanize(action: str) -> str:
	text = (action or "change").replace("_", " ").strip()
	return text[:1].upper() + text[1:]


def _s(value) -> str:
	return value.strip() if isinstance(value, str) else ""


def _number(inner: dict):
	"""``(key, number)`` of the first number argument present, else ``(None, None)``."""
	for key in _NUMBER_KEYS:
		value = inner.get(key)
		if isinstance(value, bool):
			continue
		if isinstance(value, int):
			return key, value
		if isinstance(value, str) and value.strip().isdigit():
			return key, int(value.strip())
	return None, None


def _file_write(connector, action, inner, owner, repo, branch, full) -> dict:
	"""title, commit message, files (with diffs) of create_or_update_file / push_files /
	delete_file."""
	items = _file_items(action, inner)
	count = len(items)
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
		"commit_message": _free(inner.get("message"), _MAX_VALUE),
		"files": files[:MAX_LISTED_FILES],
		"files_total": count,
		"files_shown": min(count, MAX_LISTED_FILES),
		"additions": total_add,
		"deletions": total_del,
		"diff_available": bool(files) and all(f["diff_available"] for f in files),
	}


def _file_items(action: str, inner: dict) -> list[dict]:
	"""``[{path, content}]`` (content None for a delete), exactly as sent. A repeated path, a
	malformed entry or an extra key on an entry raises ``_Unshowable`` (the generic card shows it)."""
	if action == "push_files":
		raw = inner.get("files")
		if not isinstance(raw, list) or not raw:
			raise _Unshowable("files")
	else:
		raw = [{"path": inner.get("path"), "content": inner.get("content")}]
	items, seen = [], set()
	for entry in raw:
		if not isinstance(entry, dict) or set(entry) - {"path", "content"}:
			raise _Unshowable("file entry")
		path, content = entry.get("path"), entry.get("content")
		if not isinstance(path, str) or not path.strip() or path in seen:
			raise _Unshowable("path")
		if action != "delete_file" and not isinstance(content, str):
			raise _Unshowable("content")
		seen.add(path)
		items.append({"path": path, "content": None if action == "delete_file" else content})
	return items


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
		entry = _file_entry(
			item["path"], new, new_size, base, action == "delete_file", lines_left, chars_left
		)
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
	# No file came back (a directory, a path match list, an unreadable answer): that is not proof the
	# file is absent, so no diff and no "added".
	return ("unavailable", FETCH_FAILED, None)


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
	entry.update(
		_diff(path, old, new_text, state == "missing", deleting, min(MAX_DIFF_LINES, lines_left), chars_left)
	)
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
	# Mask the WHOLE diff before any cut, so a secret that straddles the cut is masked, not half shown.
	full, hidden = scrub_text("\n".join(diff))
	lines = full.split("\n") if diff else []
	truncated = len(lines) > line_cap
	text = "\n".join(lines[:line_cap])
	if len(text) > char_cap:
		text, truncated = text[:char_cap], True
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
