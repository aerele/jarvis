"""Is this site's schema behind the jarvis code it runs ("migrate pending")?

A deploy serves the new code before ``bench migrate`` has synced the new DocTypes,
columns and patches. On a healthy deploy that lasts minutes; when migrate fails or
never runs it lasts days, and every schema-dependent job fails on every run
(production, Nov 2026: about 3,700 catalog snapshot DoesNotExistError, 660 MySQL
1054 "Unknown column suggested_replies", "DocType Jarvis Connector not found").
None of those errors said "migrate did not run". This module does, once.

The stamp. ``after_install`` and ``after_migrate`` write the code's schema
fingerprint into the global default ``jarvis_schema_stamp`` (a DefaultValue row).
Not a Single DocType field: a field this module added would itself be missing on
the sites it has to detect, and the DefaultValue table belongs to Frappe, so it is
there whatever state jarvis's own schema is in. ``after_migrate`` hooks run after
the DocType sync and every patch, so a stamp means the schema was brought up to
that code. Two refusals keep that true: no stamp while a jarvis patch has no
applied ``Patch Log`` row (``bench migrate --skip-failing`` logs a failed patch as
skipped and goes on to ``after_migrate``), and no stamp outside a migrate or an
install (a console call cannot clear the state by hand). The stamp keeps the last
``HISTORY_MAX`` fingerprints too.

The fingerprint. A hash of every jarvis DocType JSON and ``patches.txt``, the
inputs migrate acts on, computed once per process from the files on disk. Not
``__version__`` (it never changes here) and not the git revision: a deploy that
changes neither DocTypes nor patches needs no migrate, so it must not read as
pending. NOT covered: scheduler events, fixtures, Custom Fields and Property
Setters, Workspace, Report and other module JSON. Code that needs those synced
before it runs is not guarded here. Any byte of ``patches.txt`` counts, so a
comment edit reads as pending until the deploy migrates (and re-stamps), which a
deploy does anyway.

The check. ``migrate_pending()`` is True when the running code's fingerprint was
never stamped on this site. A fingerprint in the history is not pending: during a
deploy the workers still running the OLD code see a newer stamp, and their code's
schema is a subset of what was synced. By design the same holds for a rollback to
code whose fingerprint is still among the last ``HISTORY_MAX`` stamps: Frappe
never drops a column on the way down, so that code finds its schema. A site
never stamped (one that has not migrated since this module shipped) falls back to
Frappe's own per-DocType ``migration_hash``: pending when a jarvis DocType is
missing or its JSON differs from what was last synced. The answer is memoised per
process and site for ``CHECK_TTL_S``, so it costs at most one read a minute (a
forking RQ worker loses the memo with each job, so there it is one read a job). Any
failure to read it is "not pending": this check must never cause an outage. The
reporter tells the two apart, and a failed check leaves its state alone.

What pending does. Schema-dependent background work skips quietly (the catalog
snapshot write, the suggested-replies job, the per-turn connected-apps line);
user requests are never refused. ``report_if_pending`` (run by the */5 error push,
ahead of the push's own gates, so a tenant that cannot reach admin still records
it) buffers ONE ``migrate_pending`` record per site and code fingerprint for the
control plane's tenant error feed, once the state has lasted ``REPORT_AFTER_MIN``,
so the short window of a healthy deploy is not reported. With
``jarvis_error_capture_off`` the state is kept but no record is buffered.

Operator check: ``bench --site <site> execute jarvis.schema_state.status``.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import frappe

from jarvis._redis_lock import redis_lock

#: Global default holding ``{"fingerprint", "at", "history"}`` as JSON.
STAMP_KEY = "jarvis_schema_stamp"

#: Global default holding ``{"fingerprint", "since", "reported"}`` while pending.
PENDING_KEY = "jarvis_migrate_pending"

#: Fingerprints kept in the stamp: older code than this reads as pending again.
HISTORY_MAX = 20

#: How long one answer of ``migrate_pending`` is reused in a process.
CHECK_TTL_S = 60

#: A pending state younger than this is not reported: a healthy deploy restarts
#: workers and migrates within minutes.
REPORT_AFTER_MIN = 30

#: How the record reaches the control plane's tenant error feed.
SURFACE = "schema"
ERROR_CODE = "migrate_pending"
ERROR_CLASS = "MigratePending"

_APP_DIR = Path(__file__).resolve().parent

_code_fingerprint: str | None = None
_code_doctype_hashes: dict[str, str] | None = None
#: site -> (monotonic expiry, pending; None when the check failed)
_memo: dict[str, tuple[float, bool | None]] = {}

_logger_name = "jarvis.schema_state"


# --------------------------------------------------------------------------- #
# The fingerprint of the running code
# --------------------------------------------------------------------------- #
def _doctype_files() -> list[Path]:
	"""Every DocType JSON of every jarvis module, sorted by path."""
	files: list[Path] = []
	for module in (_APP_DIR / "modules.txt").read_text().splitlines():
		if not module.strip():
			continue
		base = _APP_DIR / frappe.scrub(module.strip()) / "doctype"
		files.extend(p for p in base.glob("*/*.json") if p.stem == p.parent.name)
	return sorted(files)


def compute_fingerprint() -> str:
	"""Hash of the DocType JSON and ``patches.txt`` on disk: path and bytes of each."""
	digest = hashlib.sha256()
	paths = _doctype_files()
	patches = _APP_DIR / "patches.txt"
	if patches.exists():
		paths.append(patches)
	for path in paths:
		digest.update(path.relative_to(_APP_DIR).as_posix().encode())
		digest.update(b"\0")
		digest.update(path.read_bytes())
		digest.update(b"\0")
	return digest.hexdigest()[:16]


def code_fingerprint() -> str:
	"""The fingerprint of the code this process runs, computed on first use."""
	global _code_fingerprint
	if _code_fingerprint is None:
		_code_fingerprint = compute_fingerprint()
	return _code_fingerprint


# --------------------------------------------------------------------------- #
# The stamp
# --------------------------------------------------------------------------- #
def _state_get(key: str) -> str:
	# Imported here: jarvis.error_push pulls in the chat stack, which the callers of
	# migrate_pending must not pay for at import time.
	from jarvis.error_push import _state_get

	return _state_get(key)


def _state_set(key: str, value: str) -> None:
	from jarvis.error_push import _state_set

	_state_set(key, value)


def _read_json(key: str) -> dict:
	raw = _state_get(key)
	try:
		value = json.loads(raw) if raw else {}
	except ValueError:
		value = {}
	return value if isinstance(value, dict) else {}


def read_stamp() -> dict:
	return _read_json(STAMP_KEY)


def unapplied_patches() -> list[str]:
	"""Jarvis patches (``patches.txt``, comments and section headers left out) with no
	applied ``Patch Log`` row: never run, or skipped by ``--skip-failing``."""
	from frappe.modules.patch_handler import get_patches_from_app

	listed = [p.replace("finally:", "", 1).strip() for p in get_patches_from_app("jarvis")]
	listed = [p for p in listed if p]
	if not listed:
		return []
	applied = set(frappe.get_all("Patch Log", filters={"patch": ("in", listed), "skipped": 0}, pluck="patch"))
	return [p for p in listed if p not in applied]


def stamp() -> bool:
	"""Record that the schema matches the running code, and say whether it did.
	Only inside a migrate or an install, and only when every jarvis patch is applied.
	Uncommitted."""
	if not (frappe.flags.in_migrate or frappe.flags.in_install):
		frappe.logger(_logger_name).warning("schema stamp refused: not in a migrate or an install")
		return False
	unapplied = unapplied_patches()
	if unapplied:
		detail = f"schema stamp refused: {len(unapplied)} jarvis patch(es) not applied, first {unapplied[0]}"
		frappe.logger(_logger_name).warning(detail)
		print(f"jarvis: {detail}")
		return False
	fingerprint = code_fingerprint()
	history = [f for f in read_stamp().get("history") or [] if isinstance(f, str) and f != fingerprint]
	value = {
		"fingerprint": fingerprint,
		"at": str(frappe.utils.now_datetime().replace(microsecond=0)),
		"history": [fingerprint, *history][:HISTORY_MAX],
	}
	_state_set(STAMP_KEY, json.dumps(value))
	_state_set(PENDING_KEY, "")
	reset_memo()
	return True


def after_install() -> None:
	"""A fresh install syncs every DocType and marks every patch done."""
	stamp()


def after_migrate() -> None:
	"""First of the jarvis ``after_migrate`` hooks: DocType sync and patches are done by
	then. Committed at once, so a later hook that fails cannot roll the stamp back
	(Frappe rolls back the whole post-schema step on a failure)."""
	try:
		if stamp():
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the schema is synced; keep the stamp
	except Exception:
		frappe.log_error(title="jarvis: schema stamp failed", message=frappe.get_traceback())


# --------------------------------------------------------------------------- #
# The check
# --------------------------------------------------------------------------- #
def reset_memo() -> None:
	_memo.clear()


def migrate_pending() -> bool:
	"""True when this site has not migrated to the running code. Cheap and never raises;
	a check that failed reads as False."""
	return bool(_check())


def _check() -> bool | None:
	"""The memoised answer, or None when the check failed."""
	site = getattr(frappe.local, "site", None) or ""
	now = time.monotonic()
	hit = _memo.get(site)
	if hit and hit[0] > now:
		return hit[1]
	try:
		pending = _evaluate()
	except Exception:
		frappe.logger(_logger_name).warning("migrate-pending check failed", exc_info=True)
		pending = None
	_memo[site] = (now + CHECK_TTL_S, pending)
	return pending


def _evaluate() -> bool:
	stamped = read_stamp()
	if not stamped.get("fingerprint"):
		return bool(_unsynced_doctypes())
	fingerprint = code_fingerprint()
	return fingerprint != stamped["fingerprint"] and fingerprint not in (stamped.get("history") or [])


def _doctype_hashes() -> dict[str, str]:
	"""DocType name -> md5 of its JSON on disk, computed once per process."""
	global _code_doctype_hashes
	if _code_doctype_hashes is None:
		from frappe.modules.import_file import calculate_hash

		hashes = {}
		for path in _doctype_files():
			name = json.loads(path.read_bytes()).get("name")
			if name:
				hashes[name] = calculate_hash(str(path))
		_code_doctype_hashes = hashes
	return _code_doctype_hashes


def _unsynced_doctypes() -> list[str]:
	"""Jarvis DocTypes missing on the site, or whose JSON differs from the one last
	synced (Frappe's ``migration_hash`` is the md5 of the file it imported). A row
	with no hash (synced before Frappe kept one) says nothing and is skipped."""
	expected = _doctype_hashes()
	stored = dict(
		frappe.get_all(
			"DocType",
			filters={"name": ("in", list(expected))},
			fields=["name", "migration_hash"],
			as_list=True,
		)
	)
	return sorted(
		name
		for name, file_hash in expected.items()
		if name not in stored or (stored[name] and stored[name] != file_hash)
	)


def status() -> dict:
	"""For an operator: the check, uncached, and what it is based on."""
	reset_memo()
	stamped = read_stamp()
	return {
		"migrate_pending": migrate_pending(),
		"code_fingerprint": code_fingerprint(),
		"stamped_fingerprint": stamped.get("fingerprint"),
		"stamped_at": stamped.get("at"),
		"unsynced_doctypes": [] if stamped.get("fingerprint") else _unsynced_doctypes(),
		"unapplied_patches": unapplied_patches(),
		"pending_state": _read_json(PENDING_KEY),
	}


# --------------------------------------------------------------------------- #
# The one record for the control plane
# --------------------------------------------------------------------------- #
def report_if_pending() -> None:
	"""Called by ``jarvis.error_push`` at the start of every push, before its gates
	and before it collects the buffer, so the record goes out in the same cycle
	whenever admin can take it. Buffers one record per code fingerprint once the
	pending state has lasted ``REPORT_AFTER_MIN``, and forgets the state once the
	site is migrated. A failed check changes nothing. Commits its own writes. Never
	raises."""
	try:
		with redis_lock(f"schema_report:{frappe.local.site}", timeout_s=120) as held:
			if held:
				_report()
	except Exception:
		frappe.db.rollback()
		frappe.logger(_logger_name).warning("migrate-pending report failed", exc_info=True)


def _report() -> None:
	from jarvis import api_errors

	pending = _check()
	if pending is None:
		return  # unknown: keep "since" and "reported" as they are
	state = _read_json(PENDING_KEY)
	if not pending:
		if state:
			_state_set(PENDING_KEY, "")
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- scheduler job state
		return
	fingerprint = code_fingerprint()
	now = frappe.utils.now_datetime().replace(microsecond=0)
	if state.get("fingerprint") != fingerprint:
		state = {"fingerprint": fingerprint, "since": str(now), "reported": 0}
		_state_set(PENDING_KEY, json.dumps(state))
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- scheduler job state
	if state.get("reported") or api_errors.capture_off():
		return
	since = frappe.utils.get_datetime(state.get("since") or now)
	if (now - since).total_seconds() < REPORT_AFTER_MIN * 60:
		return
	_record(fingerprint, str(since))
	state["reported"] = 1
	_state_set(PENDING_KEY, json.dumps(state))
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the record and its marker together


def _record(fingerprint: str, since: str) -> None:
	"""One buffer row under the ``schema`` surface; the route carries the fingerprint so
	each code version is its own row on the control plane. If the buffer cannot take it,
	an Error Log row, which the push forwards too."""
	from jarvis import api_errors

	stamped = read_stamp()
	message = f"bench migrate has not finished for the deployed jarvis code (pending since {since})"
	detail = (
		f"code schema {fingerprint}; last migrated schema {stamped.get('fingerprint') or 'none'} "
		f"at {stamped.get('at') or 'unknown'}. Schema-dependent background jobs are skipped until "
		"migrate completes."
	)
	if not stamped.get("fingerprint"):
		detail += f" Unsynced doctypes: {len(_unsynced_doctypes())}."
	try:
		api_errors._fold(
			surface=SURFACE,
			error_code=ERROR_CODE,
			error_class=ERROR_CLASS,
			message=message,
			stack=detail,
			route=f"schema/{fingerprint}",
			user="",
			lock_wait_s=0,
		)
	except Exception:
		frappe.log_error(title=f"jarvis: migrate pending ({fingerprint})", message=f"{message}\n{detail}")
