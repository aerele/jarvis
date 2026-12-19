"""The Build Summary row of a flipped build, and the verdict of its shadow compare (Fix B, Design 3, 8, 9, 11).

`record(row, checkpoint)` runs in the transaction of the flip (`rebuild_flip._Flip`), inside a savepoint of the caller.
It settles the `miss` rows of the build (a miss whose party the replay deferred becomes `deferred`), counts them, decides
the verdict, writes one row and, for the verdict `miss`, queues the one alert of the build.

The row is the gate evidence and the Pranera measurement. Its `counters` hold numbers and plain words only (voucher names
are in the `sample` column alone, a desk-denied column of the site). They are:

- the run: `wall_ms`, `busy_ms`, `slices`, `units`, `stopped`, `resumes`, `mode_frozen`, `mode_effective`,
  `mode_unknown` (the key was unreadable at the start: the build ran as `off`), `fallback` (why the first select unit
  took the walk), `path`, `company_rows`, `company_entries` (the walk's real row count, the budget measure), `phase2_ms`, `replay_ms`, `hist_ms`, `outliers_ms`;
- the set-based phase 1b: `c2_units`, `c2_unit_max_ms`, `c2_error`, `c2_dead_resumes`;
- the selector: `select_ms`, `select_pages`, `select_rows`, `rows_examined`, `select_unit_max_ms`, `doubled`,
  `aggregated`, `null_rows`, `candidates`, `candidate_ple_rows`, `select_budget_ms` (the time budget of the build's
  select units: the floor, or the scaled one of OD-R2b; 0 with no selector), and `select_error` (the class that ended it:
  `DeadResume`, `Budget`, `NullRowsOver`, `NoProgress` or the class of an error);
- the compare and the marks: `built`, `produced`, `missing`, `late`, `deferred`, `misses`, `miss_overflow`,
  `outlier_diff`, `compare_error`, `mark_error` (the replay could not move `miss` rows to `late`: the verdict is `failed`).

`outlier_diff` compares the rows of phase 1b with the rows of the build for every invoice not modified since the invoice
watermark of the build's start. That watermark is the site maximum of the ledger's change column, taken when the build
started (`change_sources.site_max_change`), not the time of the start: on a quiet site it is old, so more invoices are
left out of the compare (weaker coverage, no false positive). One false difference is possible: an invoice edited before
the start but committed after phase 1b read it.

The alert holds counts and the initials of voucher types, so it is safe in a log line, and the Error Log row that leaves
the bench carries its title only.
"""

import hashlib
import json
import re
from datetime import datetime

import frappe
from frappe.utils import get_datetime, now_datetime

from jarvis.payment_calendar.open_index import metrics, open_selector, state
from jarvis.payment_calendar.open_index.constants import (
	DOCTYPE_BUILD_SUMMARY,
	DOCTYPE_CANDIDATE,
	SELECT_BUDGET_MS,
	SELECTOR_VERSION,
)

SAMPLE_MAX = 50  # the miss keys that the `sample` column holds
ALERT_MAX = 120  # characters of the alert message
_NO_COUNTS = {open_selector.MISS: 0, open_selector.LATE: 0, open_selector.DEFERRED: 0}


def effective_mode(select: dict | None) -> str:
	"""The mode a build runs in: the frozen one, as far as the key has lowered it (`select.effective`); `off` with no selector."""
	return "off" if select is None else select.get("effective", select["mode"])


def verdict(checkpoint: dict, misses: int) -> str:
	"""The verdict of a flipped build (Design 11), first match.

	`no_select` (no `select` block); `incomplete` (the key went `off`, the selector never finished, or too many parties
	were deferred to list); `miss` (an overflow of the miss rows or an outlier difference); `failed` (a mark error: the
	replay could not move `miss` rows to `late`, so their count proves nothing); `miss` (a miss row);
	`no_evidence` (a dead select unit, or a selector that spent its budget); `unsupported` (too many null-against rows);
	`failed` (any other selector error, a compare error, a c2 error); then a dead c2 unit, which is a gap in the evidence
	and no failure: `no_evidence`; else `clean`.
	"""
	select = checkpoint.get("select")
	if select is None:
		return "no_select"
	c2_error = (checkpoint.get("c2") or {}).get("error")
	error = select.get("error")
	if effective_mode(select) == "off" or select.get("deferred_overflow") or not select.get("done"):
		return "incomplete"
	if select.get("miss_overflow") or select.get("outlier_diff"):
		return "miss"
	if select.get("mark_error"):
		return "failed"
	if misses > 0:
		return "miss"
	if error in ("DeadResume", "Budget"):
		return "no_evidence"
	if error == "NullRowsOver":
		return "unsupported"
	if error or select.get("compare_error") or (c2_error and c2_error != "DeadResume"):
		return "failed"
	return "no_evidence" if c2_error == "DeadResume" else "clean"


def record(row: state.IndexState, checkpoint: dict, *, mark_s: float | None = None) -> str:
	"""Settle the miss rows of the building build of `row`, write its summary row and queue the alert. Return the verdict.

	`no_table` (nothing written) when the Build Summary table does not exist yet. `mark_s` is the time that the flip may
	spend on settling the `miss` rows of deferred parties (`open_selector.mark_deferred`).

	The caller runs it inside a savepoint: a failure here never stops the flip.
	"""
	if not frappe.db.table_exists(
		DOCTYPE_BUILD_SUMMARY
	):  # code from before a `migrate`: nothing to write, nothing to log
		return "no_table"
	company, build_version = row.company, row.building_version
	counts = _settle(company, build_version, checkpoint.get("select"), mark_s)
	result = verdict(checkpoint, counts[open_selector.MISS])
	sample = (
		open_selector.miss_sample(company, build_version, SAMPLE_MAX) if counts[open_selector.MISS] else []
	)
	now = now_datetime()
	numbers = _counters(row, checkpoint, counts, now)
	_insert(company, build_version, result, numbers, sample, now)
	if result == "miss":
		metrics.queue_alert("open_selector_miss", company, _alert_message(numbers, sample), build_version)
	metrics.metrics_line(
		"rebuild_summary",
		company,
		verdict=result,
		wall_ms=numbers["wall_ms"],
		busy_ms=numbers["busy_ms"],
		path=numbers["path"] or "none",
		produced=numbers["produced"],
		misses=numbers["misses"],
	)
	return result


def summary_name(company: str, build_version: int) -> str:
	"""The primary key of a summary row: sha1 of the company and the build."""
	return hashlib.sha1(f"{company}\0{build_version}".encode()).hexdigest()


def _settle(company: str, build_version: int, select: dict | None, mark_s: float | None) -> dict:
	"""The counts of `miss`, `late` and `deferred` rows of the build, after the deferred parties are applied (Design 9)."""
	if select is None or not frappe.db.table_exists(DOCTYPE_CANDIDATE):
		return dict(_NO_COUNTS)
	parties = select.get("deferred_parties") or []
	if parties and not select.get("deferred_overflow"):
		open_selector.mark_deferred(company, build_version, parties, mark_s)
	return open_selector.miss_counts(company, build_version)


def _counters(row: state.IndexState, checkpoint: dict, counts: dict, now: datetime) -> dict:
	select = checkpoint.get("select") or {}
	cursor = select.get("cursor") or {}
	c2 = checkpoint.get("c2") or {}
	phase_ms = checkpoint.get("phase_ms") or {}
	started = get_datetime(row.building_started) if row.building_started else None
	return {
		"wall_ms": round((now - started).total_seconds() * 1000) if started else 0,
		"busy_ms": sum(phase_ms.values()),
		"slices": checkpoint.get("slice_seq", 0) + 1,
		"units": checkpoint.get("units", 0),
		"stopped": checkpoint.get("stopped", 0),
		"resumes": checkpoint.get("resumes", 0),
		"mode_frozen": select.get("mode", "off"),
		"mode_effective": effective_mode(select or None),
		"mode_unknown": checkpoint.get("mode_unknown", 0),
		"fallback": select.get("fallback", ""),
		"path": _path(select, cursor),
		"company_rows": cursor.get("company_rows", 0),
		"company_entries": select.get("company_entries", 0),
		"hist_ms": phase_ms.get("hist", 0),
		"outliers_ms": phase_ms.get("outliers", 0),
		"c2_units": c2.get("units", 0),
		"c2_unit_max_ms": c2.get("unit_max_ms", 0),
		"c2_error": c2.get("error", ""),
		"c2_dead_resumes": c2.get("dead_resumes", 0),
		"select_ms": phase_ms.get("select", 0),
		"select_budget_ms": select.get("budget_ms", SELECT_BUDGET_MS if select else 0),
		"select_error": select.get("error", ""),
		"select_pages": select.get("units", 0),
		"select_rows": select.get("rows", 0),
		"rows_examined": select.get("examined", 0),
		"select_unit_max_ms": select.get("unit_max_ms", 0),
		"doubled": select.get("doubled", 0),
		"aggregated": select.get("aggregated", 0),
		"null_rows": select.get("null_rows", 0),
		"candidates": select.get("candidates", 0),
		"candidate_ple_rows": select.get("candidate_rows", 0),
		"built": select.get("built", 0),
		"produced": select.get("produced", 0),
		"missing": select.get("missing", 0),
		"late": counts[open_selector.LATE],
		"deferred": counts[open_selector.DEFERRED],
		"misses": counts[open_selector.MISS],
		"miss_overflow": select.get("miss_overflow", 0),
		"outlier_diff": select.get("outlier_diff", 0),
		"compare_error": select.get("compare_error", ""),
		"mark_error": select.get("mark_error", ""),
		"phase2_ms": phase_ms.get("invoices", 0) + phase_ms.get("others", 0),
		"replay_ms": phase_ms.get("replay", 0),
	}


def _path(select: dict, cursor: dict) -> str:
	"""The path of the selector. A select unit that failed before its first commit (it died, or its company read timed out)
	left no cursor: it read the company whole in one unit (the company path). `open_selector.walk_after_dead_company`
	reads that word for the next build."""
	if cursor.get("path"):
		return cursor["path"]
	failed = select.get("error") in open_selector.COMPANY_FALLBACK_ERRORS
	return "company" if failed and not select.get("units") else ""


def _insert(
	company: str, build_version: int, result: str, numbers: dict, sample: list, now: datetime
) -> None:
	table = frappe.qb.DocType(DOCTYPE_BUILD_SUMMARY)
	(
		frappe.qb.into(table)
		.columns(
			table.name,
			table.company,
			table.build_version,
			table.selector_version,
			table.flipped_at,
			table.mode_frozen,
			table.mode_effective,
			table.verdict,
			table.counters,
			table.sample,
			table.creation,
			table.modified,
			table.modified_by,
			table.owner,
		)
		.insert(
			summary_name(company, build_version),
			company,
			build_version,
			SELECTOR_VERSION,
			now,
			numbers["mode_frozen"],
			numbers["mode_effective"],
			result,
			json.dumps(numbers, sort_keys=True),
			json.dumps([list(key) for key in sample]) if sample else None,
			now,
			now,
			state.STAMP_USER,
			state.STAMP_USER,
		)
		.run()
	)


def _alert_message(numbers: dict, sample: list) -> str:
	"""Counts and the initials of the types of the sample, at most `ALERT_MAX` characters of `metrics._MESSAGE`'s alphabet."""
	text = (
		f"shadow_miss misses={numbers['misses']} late={numbers['late']} deferred={numbers['deferred']} "
		f"outlier_diff={numbers['outlier_diff']} overflow={numbers['miss_overflow']}"
	)
	counted: dict[str, int] = {}
	for voucher_type, _ in sample:
		initials = _initials(voucher_type)
		counted[initials] = counted.get(initials, 0) + 1
	for initials, total in sorted(counted.items()):
		extra = f" {initials}={total}"
		if len(text) + len(extra) > ALERT_MAX:
			break
		text += extra
	return text


def _initials(voucher_type: str) -> str:
	"""`Sales Invoice` -> `SI`; a word that has no letter or digit adds nothing."""
	words = re.findall(r"[A-Za-z0-9]+", voucher_type or "")
	return "".join(word[0].upper() for word in words) or "X"
