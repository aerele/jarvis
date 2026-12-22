"""Metrics line and alerts of the open-item index (design section 7, R1a-AC13, B6).

`metrics_line` writes one INFO line per run. A company appears only as its digest
(`read_log.company_digest_or`), never by name; a text value that is not plain words is written as `unknown`.

An alert is queued while a job runs (`queue_alert` only stores it on `frappe.local`) and written by
`flush_alerts`, which the job calls AFTER its own commit or rollback. A queued alert therefore survives a
rolled-back delta. `flush_alerts` writes each alert (one row per kind and
company digest in 86 400 seconds, `read_log.window_open`), commits, and only then closes the window, so a failed
commit never hides the alert.

An Error Log title starts with `jarvis.`: only such a row is forwarded to the Jarvis error feed. A message holds
fixed words and counts, never a company name and never an amount.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

import frappe

from jarvis.payment_calendar import guard, read_log
from jarvis.payment_calendar.errors import TIMEOUTS

ALERT_KINDS = (
	"delta_over_budget",
	"rebuild_failed",
	"reconcile_mismatch",
	"permission_drift",
	"queue_backlog",
	"seen_set_dropped",
	"index_missing",
	"enqueue_failed",  # a job could not be queued (log by class too); the caller flushes the alert
	"purge_failed",  # the Redis purge of a company failed (the rows go on)
	# R1b alerts (BN-24): registered here so `queue_alert` never raises for them.
	"no_progress",
	"refresh_overdue",
	"scheduler_down",
	"export_failed",
	"export_revoke_failed",
	"ledger_scope_failed",
	"ledger_rule_withheld",
	"ledger_rule_stale_rows",
	"updating_cap",
	"compute_failed",
	"precision_excess",
	"isolation_not_rr",
	"config_missing",
	"duck_unusable",
	"duck_flip_stalled",
	"duck_low_disk",
	"duck_parity",
	"duck_restore_rebuild",
	"duck_replace_cap",
	"duck_stale",
	"duck_build_failed",
	"duck_host_split",
	"duck_rebuild_cap",
	"duck_lease_full",
	"duck_lock_error",
	"duck_read_error",
	"slot_wait",
	"duck_parity_retry_expired",
	"duck_publish_retry_expired",
	"open_selector_failed",  # Fix B: the set-based phase 1b (c2) or the open selector failed; the build goes on
	"open_selector_miss",  # Fix B: the shadow build missed a voucher or an outlier row (queued at the flip, once per build)
	# Fix B: the flip could not write the Build Summary row (no evidence). Its own kind: one alert is kept per kind and
	# company in a run, so a select, c2, compare or mark alert of the same build cannot hide this one.
	"open_selector_summary_failed",
	# Their own kinds, because one alert is kept per kind and company in a run and a day: a canary miss of an `on`
	# build must not hide (or be hidden by) a shadow miss, and a reconcile miss is a different event again.
	"open_selector_canary_miss",  # the outlier canary of an `on` build found a difference (queued at the flip)
	"open_selector_reconcile_miss",  # a full reconcile repaired a voucher of a company whose newest build ran `on`
	# The hold of a company could not be read at the start of a build: the build ran `on`. Its own kind, so that the
	# `mode_unknown` alert of the same build (`open_selector_failed`) cannot hide it.
	"open_selector_hold_read_failed",
)
TITLE_PREFIX = "jarvis.payment_calendar."
# One Error Log row per (kind, company digest) in one day.
ALERT_WINDOW_S = 86_400
LOCAL_QUEUE = "pcal_v2_alert_queue"
LOCAL_BUILDS = (
	"pcal_v2_alert_builds"  # (kind, digest) -> the build version an alert belongs to, when it names one
)
WITHHELD = "withheld"
_UNKNOWN = "unknown"
_WORD = re.compile(r"[A-Za-z0-9_.:-]{1,80}")
_FIELD_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
_MESSAGE = re.compile(r"[A-Za-z0-9_.:=, -]{1,200}")
# Fields the line writes itself: a caller cannot override them.
_RESERVED = frozenset({"op", "company"})


def error_title(op: str) -> str:
	"""The Error Log title of an operation or alert kind: `jarvis.payment_calendar.<op>`."""
	return f"{TITLE_PREFIX}{op}"


def metrics_line(op: str, company: str, *, level: str = "info", **fields) -> None:
	"""One INFO line of a finished run: op, company digest, then the fields the caller measured.

	`level="error"` writes the line at ERROR, which production keeps (the INFO lines are not written there).

	The fields are whatever the caller passes (for example rows, ms, build_version, sources: a name or a
	sequence of names); none is required and a name or value that is not plain words is written as `unknown`.
	Best effort: a logging failure never changes the run. A job deadline always propagates.
	"""
	try:
		digest = read_log.company_digest_or(company, read_log.SITE_DIGEST)
		parts = [f"op={_word(op, company)}", f"company={digest}"]
		for name, value in fields.items():
			if _FIELD_NAME.fullmatch(name) and name not in _RESERVED:
				parts.append(f"{name}={_value(value, company)}")
		getattr(frappe.logger("payment_calendar"), level)("pcal2_metrics " + " ".join(parts))
	except TIMEOUTS:
		raise
	except Exception:
		pass


def error_detail(exc: BaseException) -> str:
	"""`class=<Name>`, and for a database error ` errno=<number>`: the part of an alert that names a failure.

	The text of an error is never in it: a database error text holds the query, and a query holds a company name.
	The number tells a lock wait (1205) from a deadlock (1213), a missing table (1146) or a full disk (1114) when
	the file log is not read: the production log level (ERROR) never writes the `pcal2_*` warning lines.
	"""
	number = exc.args[0] if exc.args and type(exc.args[0]) is int else None
	text = f"class={type(exc).__name__}"
	return (
		f"{text} errno={number}" if number is not None and isinstance(exc, guard.database_errors()) else text
	)


def queue_alert(kind: str, company: str, message: str, build_version: int | None = None) -> None:
	"""Remember an alert for `flush_alerts`. It writes nothing and never touches the database.

	One alert per (kind, company) is kept in a run: the first message wins. An empty `company` stands for the
	site. `build_version` (optional) joins the one-day window key: a second failure of a NEW build, after a manual
	restart, is not hidden by the alert of the first one (OPS-m8).
	"""
	if kind not in ALERT_KINDS:
		raise ValueError(f"unknown alert kind {kind!r}")
	digest = read_log.company_digest_or(company, read_log.SITE_DIGEST) if company else read_log.SITE_DIGEST
	queue = _queue()
	if (kind, digest) not in queue:
		queue[(kind, digest)] = _safe_message(message, company)
		if build_version is not None:
			_builds()[(kind, digest)] = int(build_version)


def flush_alerts() -> None:
	"""Write the queued alerts. Call it AFTER the job's own commit or rollback.

	Each alert is written once per kind and company digest and day (a cache that is down still writes the
	row), committed, and then its window is closed. An error that is not a deadline or a lost
	transaction is logged by class and the next alert goes on (`guard.guarded`).
	"""
	pending = _take_queue()
	builds = _take_builds()
	for (kind, digest), message in pending.items():
		build_version = builds.get((kind, digest))
		guard.guarded(
			lambda kind=kind, digest=digest, message=message, build_version=build_version: _write(
				kind, digest, message, build_version
			),
			f"pcal2_alert {kind}",
		)


def _write(kind: str, digest: str, message: str, build_version: int | None = None) -> None:
	operation = f"pcal2:{kind}" + (f":b{build_version}" if build_version is not None else "")
	# None = the cache is down: the row is written anyway. The window closes only after the commit, so a
	# failed commit leaves it open and the next flush writes the alert again.
	if read_log.window_open(operation, digest) is False:
		return
	frappe.log_error(title=error_title(kind), message=f"company={digest} {message}")
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- own commit after the job's rollback or commit (B6)
	read_log.close_window(operation, digest, ALERT_WINDOW_S)


def _queue() -> dict[tuple[str, str], str]:
	queue = getattr(frappe.local, LOCAL_QUEUE, None)
	if queue is None:
		queue = {}
		setattr(frappe.local, LOCAL_QUEUE, queue)
	return queue


def _take_queue() -> dict[tuple[str, str], str]:
	queue = _queue()
	setattr(frappe.local, LOCAL_QUEUE, {})
	return queue


def _builds() -> dict[tuple[str, str], int]:
	builds = getattr(frappe.local, LOCAL_BUILDS, None)
	if builds is None:
		builds = {}
		setattr(frappe.local, LOCAL_BUILDS, builds)
	return builds


def _take_builds() -> dict[tuple[str, str], int]:
	builds = _builds()
	setattr(frappe.local, LOCAL_BUILDS, {})
	return builds


def _reset_queue() -> None:
	"""Drop every queued alert (tests and a job that gives up)."""
	setattr(frappe.local, LOCAL_QUEUE, {})
	setattr(frappe.local, LOCAL_BUILDS, {})


def _safe_message(message: str, company: str) -> str:
	text = str(message)
	if not _MESSAGE.fullmatch(text) or (company and company in text):
		return WITHHELD
	return text


def _word(text: str, company: str) -> str:
	return text if _WORD.fullmatch(text) and not (company and company in text) else _UNKNOWN


def _value(value, company: str) -> str:
	if isinstance(value, bool):
		return str(int(value))
	if isinstance(value, int):
		return str(value)
	if isinstance(value, float):
		return f"{value:.3f}"
	if isinstance(value, str):
		return _word(value, company)
	if isinstance(value, Iterable):
		return ",".join(_word(str(item), company) for item in value) or "-"
	return _UNKNOWN
