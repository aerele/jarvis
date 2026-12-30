"""The open-voucher selector of the full rebuild: read only, one company at a time.

A voucher can have index rows only when it is a candidate by one of these rules (the superset table of the plan):

- `open`: it is a target (an against voucher) whose group (target, account, party_type, party) has a company sum or
  an account-currency sum that is not 0, in exact decimals. The target is the row's own (against type, against no),
  as the builder reads it. A group split across pages can only add candidates (finer partition).
- `orphan_tgt`, `orphan_wri`: the target has no ledger row of its own in ANY `delinked` state (an Exchange Rate
  Revaluation, a Payroll Entry, an order). Every active writer of such a target is a candidate whatever the sums
  (broad r2); the target is stored too, unless it is an order (the builder never builds one).
- `null_wri`: a ledger row of the voucher has a NULL/'' against type or against no. Such a row is in NO target group
  (C3-COR-1): it counts on its writer only, so its writer is a candidate whatever the sum.
- `return`: the credit-note partner of a candidate, in both directions, to a fixed point.

Two paths, chosen by the first select unit and kept for the build:

- **company path**: a company with few ledger rows (`SELECT_COMPANY_READ_MAX`) is read in ONE unit on the PLE
  `company` index with SQL `GROUP BY` sums, each read under `max_statement_time`. The groups are compared in `BINARY`
  form, because the builder's Python keys are exact. A company whose last build died or timed out on this path takes
  the walk (`walk_after_dead_company`).
- **walk path**: a larger company is read in pages on ERPNext's `(against_voucher_no, against_voucher_type)` index,
  keyset on `against_voucher_no` only. Every row of one `no` (as the database compares it) is in one page; a page
  that one `no` fills is read once more with twice the limit, then by an SQL aggregate.

The cursor of `select_unit` is a plain dict that the caller keeps in the checkpoint and resizes between units:
`path`, `company_rows` (capped), `nulls` = `{"after": "", "done": bool}` (the null read is one unit), `no` (the last
complete against no), `done`, `limit` (page rows) and `scan` (index entries one unit may pass). The first unit may add
`fallback` (why the path was forced) to it.

Every query is built with `frappe.qb` (`.force_index` for the ledger indexes, `Cast(column, "binary")` for the reads
that group or compare in `BINARY` form: the builder's Python keys are exact, the column collation is case-insensitive
and PAD SPACE). Every user value (the company, an against no) is a bound parameter, never text: a `%`, a quote or a
backslash in a company name must not reach the SQL text (`frappe.db.sql` runs `sql % values`). A read that has a
statement time is run through `_statement_timed`, the one raw text of the module: `SET STATEMENT max_statement_time=<s>
FOR` is MariaDB text that `frappe.qb` has no term for, and the bound statement (`query.walk()`) goes after it.
"""

import hashlib
import json
import time
from dataclasses import dataclass, replace
from decimal import Decimal

import frappe
from frappe.query_builder import Order
from frappe.query_builder.functions import Count, IfNull, Max, Sum
from frappe.utils import now_datetime
from pypika.functions import Cast

from jarvis.payment_calendar import read_log
from jarvis.payment_calendar.open_index import ledger_reads, state
from jarvis.payment_calendar.open_index.constants import (
	DEFERRED_MARK_MAX_S,
	DOCTYPE_BUILD_SUMMARY,
	DOCTYPE_CANDIDATE,
	DOCTYPE_STATE,
	INVOICE_DOCTYPE,
	MISS_KEYS_MAX,
	NULL_WALK_MAX_ROWS,
	PS_PARENT_CHUNK,
	RECONCILE_MODE,
	SELECT_COMPANY_READ_MAX,
	SELECT_COMPANY_STATEMENT_S,
	SELECT_ENTRIES_STATEMENT_S,
	SELECT_PAGE_ROWS,
	SELECT_SCAN_ROWS,
	SELECTOR_VERSION,
)

# Candidate reasons. The first three of `MISS_REASONS` mark a voucher that the shadow build produced and the selector
# did not find: they are evidence, never candidates.
OPEN, ORPHAN_TGT, ORPHAN_WRI, NULL_WRI, RETURN = "open", "orphan_tgt", "orphan_wri", "null_wri", "return"
MISS, LATE, DEFERRED = "miss", "late", "deferred"
CANDIDATE_REASONS = (OPEN, ORPHAN_TGT, ORPHAN_WRI, NULL_WRI, RETURN)
MISS_REASONS = (MISS, LATE, DEFERRED)

ORDER_TYPES = ("Sales Order", "Purchase Order")
INVOICE_TYPES = tuple(INVOICE_DOCTYPE.values())
INSERT_CHUNK = 1_000
MARK_PAGE = 1_000

_LEDGER = "Payment Ledger Entry"
_COMPANY_INDEX = "company"
_AGAINST_INDEX = "against_voucher_no_against_voucher_type_index"
_ZERO = Decimal(0)
WALK_AFTER_BUILDS = 3  # Build Summary rows `walk_after_dead_company` looks back over
_TIMEOUT_ERRNOS = (1969,)  # MariaDB: query execution was interrupted (max_statement_time exceeded)
ENTRIES_COUNT_MAX = (
	50_000_000  # the count of `company_entries` stops here; past it the time budget is the bound
)
FALLBACK_DEAD_COMPANY = "walk_after_dead_company"
COMPANY_FALLBACK_ERRORS = ("DeadResume", "CompanyReadTimeout")
SHADOW_MODE = "shadow"
_VERDICT_MISS = "miss"
_VERDICT_CLEAN = "clean"
# the word of the hold by the mode of the newest miss row; any other mode is a `shadow` build's own miss
_HOLD_WORDS = {RECONCILE_MODE: "reconcile_miss", "on": "canary_miss"}


class NullRowsOver(Exception):
	"""The site has more NULL/'' against entries than `NULL_WALK_MAX_ROWS`: the walk path is `unsupported`."""


class CompanyReadTimeout(Exception):
	"""A company-path read ran past `SELECT_COMPANY_STATEMENT_S`: a select error (the build fails open)."""


@dataclass(frozen=True)
class Unit:
	"""The result of one select unit.

	`rows` are the rows the unit read into Python. `examined` estimates the index entries it passed: `scan + 1` when
	the page reached its `upper` no (an upper bound: the rows of the `upper` no itself add to it), else the rows it
	read (a lower bound: the page was cut by `limit`). `groups` the groups it saw in Python (the company path only sees the
	open ones: `HAVING` drops the rest), `candidate_rows` the ledger rows of open groups.
	"""

	candidates: dict  # (voucher_type, voucher_no) -> reason
	cursor: dict
	rows: int = 0
	examined: int = 0
	groups: int = 0
	open_groups: int = 0
	orphans: int = 0
	candidate_rows: int = 0
	doubled: bool = False
	aggregated: int = 0


# -- the pure part ------------------------------------------------------------------------


def group_rows(rows) -> tuple[set, dict]:
	"""Open targets and the facts of the owner and null rules, from ledger rows (no database).

	A row is (voucher_type, voucher_no, against_voucher_type, against_voucher_no, account, party_type, party, amount,
	amount_in_account_currency); the money may be text. A row with a NULL/'' against type or no is in no group: its
	writer is a null writer. The other rows add to the exact group (target, account, party_type, party).

	Returns `(open_targets, detail)`; `detail` holds `writers` (target -> writers), `own_seen` (targets that an
	active row of their own voucher settles), `null_writers`, `groups`, `open_groups` and `open_rows`.
	"""
	cells: dict[tuple, list] = {}
	writers: dict[tuple, set] = {}
	own_seen, null_writers = set(), set()
	for (
		voucher_type,
		voucher_no,
		against_type,
		against_no,
		account,
		party_type,
		party,
		amount,
		in_account,
	) in rows:
		writer = (voucher_type, voucher_no)
		if _is_empty(against_type) or _is_empty(against_no):
			null_writers.add(writer)
			continue
		target = (against_type, against_no)
		cell = cells.setdefault((target, account, party_type, party), [_ZERO, _ZERO, 0])
		cell[0] += Decimal(amount or 0)
		cell[1] += Decimal(in_account or 0)
		cell[2] += 1
		writers.setdefault(target, set()).add(writer)
		if writer == target:
			own_seen.add(target)
	open_cells = {key: cell for key, cell in cells.items() if cell[0] != 0 or cell[1] != 0}
	detail = {
		"writers": writers,
		"own_seen": own_seen,
		"null_writers": null_writers,
		"groups": len(cells),
		"open_groups": len(open_cells),
		"open_rows": sum(cell[2] for cell in open_cells.values()),
	}
	return {key[0] for key in open_cells}, detail


def _is_empty(value) -> bool:
	"""NULL or '' as MariaDB compares them: PAD SPACE, so ' ' is empty too."""
	return not (value or "").rstrip(" ")


# -- paths ----------------------------------------------------------------------------------


def choose_path(company: str, force_walk: bool = False) -> tuple[str, int]:
	"""("company" | "walk", the company's ledger rows counted up to `SELECT_COMPANY_READ_MAX + 1`).

	The count reads at most that many entries of the `company` index and no table row (index only). `force_walk`
	takes the walk whatever the count (the company path of the last build died: C3-SWP-d).
	"""
	table, query = _ledger(_COMPANY_INDEX, company)
	total = _bounded_count(query.select(1).where(table.company == company), SELECT_COMPANY_READ_MAX + 1)
	return ("walk" if force_walk or total > SELECT_COMPANY_READ_MAX else "company"), total


def company_entries(company: str) -> int | None:
	"""The company's ledger rows (entries of the `company` index), counted up to `ENTRIES_COUNT_MAX`: index only, no row read.

	It sizes the budget of the selector for a build that walks (`rebuild._over_budget`). `choose_path` counts to the
	company-path cap only, which is the wrong measure for a company of millions of rows. The count runs under the
	writer lock, so it has a statement time (`SELECT_ENTRIES_STATEMENT_S`): a count that is stopped returns None, and
	the caller keeps the capped count of the path choice. It is not a select error.
	"""
	table, query = _ledger(_COMPANY_INDEX, company)
	counted = frappe.qb.from_(
		query.select(1).where(table.company == company).limit(ENTRIES_COUNT_MAX).as_("bounded")
	)
	try:
		return int(
			_statement_timed(*counted.select(Count("*")).walk(), seconds=SELECT_ENTRIES_STATEMENT_S)[0][0]
		)
	except CompanyReadTimeout:
		return None


def walk_after_dead_company(company: str) -> bool:
	"""True when one of the company's last `WALK_AFTER_BUILDS` builds of this selector version shows a failed company-path unit.

	A row has `counters.select_error` = `DeadResume` (the worker died in the unit) or `CompanyReadTimeout` (a read ran
	past its statement time), and `counters.path` = `company`: the next builds take the walk (C3-SWP-d, Review Focus 11),
	because the company path reads the whole company in one unit and failed. The walk build that follows has no select
	error, so the latest row alone would send the third build back to the company path: the window keeps the walk.
	"""
	if not frappe.db.table_exists(DOCTYPE_BUILD_SUMMARY):
		return False
	table = frappe.qb.DocType(DOCTYPE_BUILD_SUMMARY)
	rows = (
		frappe.qb.from_(table)
		.select(table.counters)
		.where(table.company == company)
		.where(table.selector_version == SELECTOR_VERSION)
		.where(table.mode_effective != RECONCILE_MODE)  # the re-proof row of a reconcile is no build
		.orderby(table.flipped_at, order=Order.desc)
		.orderby(table.creation, order=Order.desc)
		.orderby(table.name, order=Order.desc)
		.limit(WALK_AFTER_BUILDS)
		.run()
	)
	for (raw,) in rows:
		counters = _counters(raw)
		if counters.get("select_error") in COMPANY_FALLBACK_ERRORS and counters.get("path") == "company":
			return True
	return False


def select_unit(company: str, cursor: dict) -> Unit:
	"""One select unit from `cursor` (an empty dict starts the selector). Read only: the caller stores the result.

	The first unit chooses the path. `cursor["force_walk"]` (True/False) overrides the choice; without it a company whose
	last build died on the company path takes the walk, and the cursor then holds `fallback` = `walk_after_dead_company`
	(the caller copies it to the Build Summary).

	Raises `NullRowsOver` in the first unit of a walk when the site has too many NULL/'' against entries.
	"""
	cursor = {"done": False, **cursor}
	if not cursor.get("path"):
		force = cursor.get("force_walk")
		if force is None:
			force = walk_after_dead_company(company)
			if force:
				cursor["fallback"] = FALLBACK_DEAD_COMPANY
		cursor["path"], cursor["company_rows"] = choose_path(company, force_walk=bool(force))
	cursor.setdefault("limit", SELECT_PAGE_ROWS)
	cursor.setdefault("scan", SELECT_SCAN_ROWS)
	if cursor["path"] == "company":
		return replace(company_read(company), cursor={**cursor, "done": True})
	if cursor.get("nulls") is None:
		if null_entries(NULL_WALK_MAX_ROWS, company) > NULL_WALK_MAX_ROWS:
			raise NullRowsOver
		cursor["nulls"] = {"after": "", "done": False}
	if not cursor["nulls"]["done"]:
		return _null_page(company, cursor)
	return _main_page(company, cursor)


# -- company path -------------------------------------------------------------------------


def company_read(company: str) -> Unit:
	"""The company path: four reads on the `company` index, the whole company in one unit (C2-PRF-3).

	Each of the three big reads runs under `max_statement_time` (`SELECT_COMPANY_STATEMENT_S`); a read that is stopped
	raises `CompanyReadTimeout`. Read 4 (the targets) is not folded into read 1: read 1 keeps only the open groups
	(`HAVING`) and read 4 needs every target (plan D4: the rig decides).
	"""
	table, query = _ledger(_COMPANY_INDEX, company)
	keyed = query.where(
		(table.company == company)
		& (table.delinked == 0)
		& ledger_reads.report_lines(table)
		& (table.against_voucher_type != "")
		& (table.against_voucher_no != "")
	)
	groups = _timed(
		keyed.select(Max(table.against_voucher_type), Max(table.against_voucher_no), Count("*"))
		.groupby(
			_exact(table.against_voucher_type),
			_exact(table.against_voucher_no),
			_exact(table.account),
			_exact(table.party_type),
			_exact(table.party),
		)
		.having((Sum(table.amount) != 0) | (Sum(table.amount_in_account_currency) != 0))
	)
	targets = _timed(
		keyed.select(Max(table.against_voucher_type), Max(table.against_voucher_no))
		.groupby(_exact(table.against_voucher_type), _exact(table.against_voucher_no))
		.having(
			Max(
				(_exact(table.voucher_type) == _exact(table.against_voucher_type))
				& (_exact(table.voucher_no) == _exact(table.against_voucher_no))
			)
			== 0
		)
	)
	nulls = _timed(
		query.select(table.voucher_type, table.voucher_no)
		.distinct()
		.where(table.company == company)
		.where(table.delinked == 0)
		.where(ledger_reads.report_lines(table))
		.where((IfNull(table.against_voucher_type, "") == "") | (IfNull(table.against_voucher_no, "") == ""))
	)
	open_targets = {(kind, no) for kind, no, _ in groups}
	orphans = _owner_less(company, {(kind, no) for kind, no in targets})
	orphan_writers = _writers_of(company, orphans)
	null_writers = {(kind, no) for kind, no in nulls}
	found = _assemble(company, open_targets, orphans, orphan_writers, null_writers)
	return Unit(
		candidates=found,
		cursor={"path": "company", "done": True},
		rows=len(groups) + len(targets) + len(nulls),
		examined=len(groups) + len(targets) + len(nulls),
		groups=len(groups),
		open_groups=len(groups),
		orphans=len(orphans),
		candidate_rows=sum(int(rows_in_group) for _, _, rows_in_group in groups),
	)


def _timed(query):
	"""`query` (a `frappe.qb` read) under `max_statement_time` = `SELECT_COMPANY_STATEMENT_S`; a stopped statement raises `CompanyReadTimeout`."""
	return _statement_timed(*query.walk(), seconds=SELECT_COMPANY_STATEMENT_S)


def _statement_timed(sql: str, values: dict, seconds: float):
	"""`_query` under `max_statement_time` = `seconds`; a stopped statement (errno 1969) raises `CompanyReadTimeout`.

	`sql` and `values` are what `query.walk()` gives: the text holds no user value, they are all in `values`.

	why raw: `SET STATEMENT max_statement_time=<s> FOR <statement>` is MariaDB text that frappe.qb has no term for. The
	seconds are a constant number; the statement after it is the bound one of `frappe.qb`.
	"""
	try:
		return _query(f"SET STATEMENT max_statement_time={float(seconds):g} FOR {sql}", values)
	except Exception as exc:
		if exc.args and exc.args[0] in _TIMEOUT_ERRNOS:
			raise CompanyReadTimeout from None
		raise


# -- walk path ----------------------------------------------------------------------------


def null_entries(cap: int, company: str = "") -> int:
	"""Entries of the WHOLE site with a NULL/'' against no, counted up to `cap + 1`: index only, no company.

	It returns a count and no row, so no company filter is needed (C2-PRF-6). `company` only names the alert of a
	missing index.
	"""
	table, query = _ledger(_AGAINST_INDEX, company)
	return _bounded_count(
		query.select(1).where(table.against_voucher_no.isnull() | (table.against_voucher_no == "")), cap + 1
	)


def scan_upper(after_no: str, scan: int, company: str = "") -> str | None:
	"""The against no `scan` index entries after `after_no`, or None when fewer remain (index only, no company).

	A unit reads no further than this no, so it passes about `scan` entries whatever the company's share is.
	"""
	table, query = _ledger(_AGAINST_INDEX, company)
	rows = (
		query.select(table.against_voucher_no)
		.where(table.against_voucher_no > after_no)
		.orderby(table.against_voucher_no)
		.limit(1)
		.offset(scan)
		.run()
	)
	return rows[0][0] if rows else None


def target_aggregate(company: str, no: str) -> list[tuple]:
	"""The ledger rows against ONE exact `no` as (writer, group) sums, for a `no` that fills a doubled page.

	Rows of the same `no` in another case or with trailing spaces are other targets and stay out. The columns are
	selected raw (a selected BINARY value comes back as bytes) and grouped by their BINARY form.
	"""
	table, query = _ledger(_AGAINST_INDEX, company)
	return (
		query.select(
			Max(table.voucher_type),
			Max(table.voucher_no),
			Max(table.against_voucher_type),
			Max(table.against_voucher_no),
			Max(table.account),
			Max(table.party_type),
			Max(table.party),
			Cast(Sum(table.amount), "char"),
			Cast(Sum(table.amount_in_account_currency), "char"),
		)
		.where(table.company == company)
		.where(table.delinked == 0)
		.where(ledger_reads.report_lines(table))
		.where(
			table.against_voucher_no == no
		)  # the range of the index; the next line keeps the exact spelling
		.where(_exact(table.against_voucher_no) == no)
		.groupby(
			_exact(table.against_voucher_type),
			_exact(table.voucher_type),
			_exact(table.voucher_no),
			_exact(table.account),
			_exact(table.party_type),
			_exact(table.party),
		)
		.run()
	)


def _null_page(company: str, cursor: dict) -> Unit:
	"""The null walk, in ONE unit: the DISTINCT writers of the rows with a NULL/'' against no.

	The walk probe (`null_entries`) already capped the NULL/'' entries of the whole site at `NULL_WALK_MAX_ROWS`, so
	one read is bounded. A keyset by `name` would read the NULL entries of the index again on every page.
	"""
	table, query = _ledger(_AGAINST_INDEX, company)
	rows = (
		query.select(table.voucher_type, table.voucher_no)
		.distinct()
		.where(table.company == company)
		.where(table.delinked == 0)
		.where(ledger_reads.report_lines(table))
		.where(table.against_voucher_no.isnull() | (table.against_voucher_no == ""))
		.run()
	)
	found = _assemble(company, set(), set(), set(), {(kind, no) for kind, no in rows})
	return Unit(
		candidates=found,
		cursor={**cursor, "nulls": {"after": "", "done": True}},
		rows=len(rows),
		examined=len(rows),
	)


def _main_page(company: str, cursor: dict) -> Unit:
	"""One page of the main walk: whole against nos only, bounded by `scan` index entries."""
	after = cursor.get("no", "")
	upper = scan_upper(after, cursor["scan"], company)
	rows, last, doubled, aggregated = _whole_nos(company, after, upper, cursor["limit"])
	found, detail, orphans = _decide(company, rows)
	if last is None:  # the range up to `upper` is read to its end
		moved = {"no": upper, "done": False} if upper is not None else {"no": after, "done": True}
	else:
		moved = {"no": last, "done": False}
	return Unit(
		candidates=found,
		cursor={**cursor, **moved},
		rows=len(rows),
		examined=cursor["scan"] + 1 if upper is not None and last is None else len(rows),
		groups=detail["groups"],
		open_groups=detail["open_groups"],
		orphans=orphans,
		candidate_rows=detail["open_rows"],
		doubled=doubled,
		aggregated=aggregated,
	)


def _whole_nos(company: str, after: str, upper: str | None, limit: int):
	"""(rows, last no or None, doubled, aggregated): rows that hold every row of each no they name.

	A full page drops the rows of its last no (as the database compares it: the cursor `no > last` skips them all)
	and ends at the last complete no. A page that one no fills is read once more with twice the limit, then that
	no is read by SQL aggregate, one tuple per writer group. `last` is None when the page reached the end of the range.
	"""
	size, doubled = limit, False
	while True:
		rows = _page_rows(company, after, upper, size)
		if len(rows) < size:
			return rows, None, doubled, 0
		kept, variants = _without_last_no(company, rows)
		if kept:
			return kept, kept[-1][3], doubled, 0
		if doubled:
			break
		size, doubled = 2 * limit, True
	aggregate = [row for variant in sorted(variants) for row in target_aggregate(company, variant)]
	return aggregate, rows[-1][3], True, len(variants)


def _page_rows(company: str, after: str, upper: str | None, limit: int) -> list[tuple]:
	table, query = _ledger(_AGAINST_INDEX, company)
	query = (
		query.select(
			table.voucher_type,
			table.voucher_no,
			table.against_voucher_type,
			table.against_voucher_no,
			table.account,
			table.party_type,
			table.party,
			Cast(table.amount, "char"),
			Cast(table.amount_in_account_currency, "char"),
		)
		.where(table.company == company)
		.where(table.delinked == 0)
		.where(ledger_reads.report_lines(table))
		.where(table.against_voucher_no > after)
	)
	if upper is not None:
		query = query.where(table.against_voucher_no <= upper)
	return query.orderby(table.against_voucher_no).limit(limit).run()


def _without_last_no(company: str, rows: list[tuple]):
	"""(the rows whose no is not the last row's no, the exact spellings of that no).

	The database decides which strings are one no (case and trailing spaces): it lists them from the index.
	"""
	last = rows[-1][3]
	table, query = _ledger(_AGAINST_INDEX, company)
	found = (  # index only, no table read
		query.select(_exact(table.against_voucher_no))
		.distinct()
		.where(table.against_voucher_no == last)
		.run()
	)
	variants = {last} | {value.decode() if isinstance(value, bytes) else value for (value,) in found}
	return [row for row in rows if row[3] not in variants], variants


# -- decisions, shared by both paths ------------------------------------------------------


def _decide(company: str, rows) -> tuple[dict, dict, int]:
	"""(candidates, group detail, owner-less target count) of the rows of whole against nos."""
	open_targets, detail = group_rows(rows)
	orphans = _owner_less(company, detail["writers"].keys() - detail["own_seen"])
	orphan_writers = {writer for target in orphans for writer in detail["writers"][target]}
	found = _assemble(company, open_targets, orphans, orphan_writers, detail["null_writers"])
	return found, detail, len(orphans)


def _owner_less(company: str, targets) -> set:
	"""The `targets` that no ledger row names as its own voucher, in any `delinked` state (the builder's rule)."""
	if not targets:
		return set()
	owners = ledger_reads.ple_keys_any_state(company, sorted(targets))
	return set(targets) - {(kind, no) for kind, no, *_ in owners}


def _writers_of(company: str, targets) -> set:
	"""Every active writer of rows against the `targets`, whatever the sums."""
	wanted, writers = set(targets), set()
	for chunk in _chunks(sorted(wanted)):
		table, query = _ledger(_AGAINST_INDEX, company)
		rows = (
			query.select(
				table.voucher_type, table.voucher_no, table.against_voucher_type, table.against_voucher_no
			)
			.distinct()
			.where(table.company == company)
			.where(table.delinked == 0)
			.where(ledger_reads.report_lines(table))
			.where(table.against_voucher_no.isin(tuple({no for _, no in chunk})))
			.where(table.against_voucher_type.isin(tuple({kind for kind, _ in chunk})))
			.run()
		)
		writers |= {
			(kind, no) for kind, no, against_type, against_no in rows if (against_type, against_no) in wanted
		}
	return writers


def _assemble(company: str, open_targets, orphans, orphan_writers, null_writers) -> dict:
	"""The candidates of a unit, with the first reason that applies, and the credit-note partners of them."""
	found: dict[tuple[str, str], str] = {}
	for reason, keys in (
		(OPEN, open_targets),
		(ORPHAN_TGT, orphans),
		(ORPHAN_WRI, orphan_writers),
		(NULL_WRI, null_writers),
	):
		for key in sorted(keys):
			if key[0] not in ORDER_TYPES:  # the builder never builds an order
				found.setdefault(key, reason)
	_close_returns(company, found)
	return found


def _close_returns(company: str, found: dict) -> None:
	"""Add the credit-note partner of every invoice candidate, both directions, until nothing new comes."""
	frontier = set(found)
	while frontier:
		added = set()
		for doctype in INVOICE_TYPES:
			names = [no for kind, no in frontier if kind == doctype]
			if not names:
				continue
			added |= {
				(doctype, original)
				for original in ledger_reads.returns_against(company, doctype, names).values()
			}
			added |= {
				(doctype, credit)
				for credit in ledger_reads.returns_against(company, doctype, names, by="original")
			}
		frontier = added - found.keys()
		for key in sorted(frontier):
			found[key] = RETURN


# -- candidate table ------------------------------------------------------------------------


def candidate_name(company: str, build_version: int, voucher_type: str, voucher_no: str) -> str:
	"""The primary key of a candidate row: sha1 of the company, the build and the voucher key."""
	key = "\0".join(str(part) for part in (company, build_version, voucher_type, voucher_no))
	return hashlib.sha1(key.encode()).hexdigest()


def store(company: str, build_version: int, candidates: dict) -> int:
	"""Upsert the candidates of a unit; the first reason stays. Returns the rows that are new."""
	return _insert(company, build_version, [(key, reason) for key, reason in candidates.items()])


def is_candidate(company: str, build_version: int, keys) -> set:
	"""The `keys` that are candidates of the build: a read by primary key, so the cost follows the keys."""
	names = {candidate_name(company, build_version, kind, no): (kind, no) for kind, no in keys}
	table = frappe.qb.DocType(DOCTYPE_CANDIDATE)
	found = set()
	for chunk in _chunks(list(names)):
		rows = (
			frappe.qb.from_(table)
			.force_index(
				"PRIMARY"
			)  # the keys are sha1 names: a primary-key read, whatever the table statistics say
			.select(table.name)
			.where(table.name.isin(chunk))
			.where(table.company == company)
			.where(table.build_version == build_version)
			.where(table.reason.isin(CANDIDATE_REASONS))
			.run()
		)
		found |= {names[name] for (name,) in rows}
	return found


def record_missing(company: str, build_version: int, keys, held: int | None = None) -> tuple[int, int]:
	"""Store `keys` (produced but not candidates) as `miss` rows, up to `MISS_KEYS_MAX` for the build.

	Returns `(stored, overflow)`: the rows written, and the new keys that the cap left out. A key that the table
	holds already (a re-recorded miss, or a candidate) is neither: it costs no row and is no overflow.
	`held` is the caller's running count of the build's miss/late/deferred rows (the checkpoint keeps it and adds
	`stored`): with it the call counts no row. Without it the call counts them (up to `MISS_KEYS_MAX`).
	"""
	names = {candidate_name(company, build_version, kind, no): (kind, no) for kind, no in dict.fromkeys(keys)}
	known = _existing(company, build_version, list(names))
	fresh = [key for name, key in names.items() if name not in known]
	room = max(
		MISS_KEYS_MAX - (held if held is not None else _count(company, build_version, MISS_REASONS)), 0
	)
	stored = _insert(company, build_version, [(key, MISS) for key in fresh[:room]])
	return stored, max(len(fresh) - room, 0)


def mark_replayed(company: str, build_version: int, keys) -> int:
	"""`miss` rows of `keys` become `late`: the replay of the same build rebuilt them. Returns the rows moved."""
	return _move(company, build_version, set(keys), MISS, LATE)


def mark_deferred(company: str, build_version: int, parties, max_s: float | None = None) -> int:
	"""`miss` rows with a ledger row of a deferred party become `deferred`: the reconcile after the flip builds them.

	`parties` are (party_type, party) pairs (tuples or the lists of a checkpoint). Returns the rows moved. It runs in
	the transaction of the flip, so it stops after `max_s` seconds (default `DEFERRED_MARK_MAX_S`): the rows it did not
	reach stay `miss` (the verdict is `miss`: the safe side).
	"""
	wanted = {(party_type, party) for party_type, party in parties}
	if not wanted:
		return 0
	moved, after = 0, ("", "")
	deadline = time.monotonic() + (DEFERRED_MARK_MAX_S if max_s is None else min(max_s, DEFERRED_MARK_MAX_S))
	while time.monotonic() < deadline and (
		page := _keyset_page(company, build_version, (MISS,), after, MARK_PAGE)
	):
		rows = ledger_reads.ple_for_vouchers(company, page)
		hit = {
			key
			for key, ledger in rows.items()
			if any((row.party_type, row.party) in wanted for row in ledger)
		}
		moved += _move(company, build_version, hit, MISS, DEFERRED)
		after = page[-1]
	return moved


def miss_counts(company: str, build_version: int) -> dict:
	"""{"miss": n, "late": n, "deferred": n} of the build."""
	table = frappe.qb.DocType(DOCTYPE_CANDIDATE)
	rows = (
		frappe.qb.from_(table)
		.select(table.reason, Count("*"))
		.where(table.company == company)
		.where(table.build_version == build_version)
		.where(table.reason.isin(MISS_REASONS))
		.groupby(table.reason)
		.run()
	)
	counts = {reason: 0 for reason in MISS_REASONS}
	counts.update({reason: int(total) for reason, total in rows})
	return counts


def miss_sample(company: str, build_version: int, limit: int) -> list[tuple[str, str]]:
	"""The first `limit` keys of the build's `miss` rows, ordered by (voucher_type, voucher_no): the Build Summary `sample`."""
	return _keyset_page(company, build_version, (MISS,), ("", ""), limit)[:limit]


def candidate_page(
	company: str, build_version: int, after: tuple[str, str], limit: int
) -> list[tuple[str, str]]:
	"""The next candidates after the key `after`, ordered by (voucher_type, voucher_no), `miss` rows excluded.

	A page ends with every key that the database holds equal to its last one, so the next keyset step never skips one.
	"""
	return _keyset_page(company, build_version, CANDIDATE_REASONS, after, limit)


def count(company: str, build_version: int) -> int:
	"""The candidates of the build."""
	return _count(company, build_version, CANDIDATE_REASONS)


def _existing(company: str, build_version: int, names: list[str]) -> set[str]:
	"""The primary keys of `names` that the candidate table holds for the build, in any reason."""
	table = frappe.qb.DocType(DOCTYPE_CANDIDATE)
	found = set()
	for chunk in _chunks(names):
		rows = (
			frappe.qb.from_(table)
			.force_index("PRIMARY")  # sha1 names: a primary-key read
			.select(table.name)
			.where(table.name.isin(chunk))
			.where(table.company == company)
			.where(table.build_version == build_version)
			.run()
		)
		found |= {name for (name,) in rows}
	return found


def _count(company: str, build_version: int, reasons) -> int:
	table = frappe.qb.DocType(DOCTYPE_CANDIDATE)
	rows = (
		frappe.qb.from_(table)
		.select(Count("*"))
		.where(table.company == company)
		.where(table.build_version == build_version)
		.where(table.reason.isin(reasons))
		.run()
	)
	return int(rows[0][0])


def _insert(company: str, build_version: int, pairs) -> int:
	"""Insert (key, reason) pairs with `ON DUPLICATE KEY UPDATE name = name`: no change, no error. Returns new rows."""
	table = frappe.qb.DocType(DOCTYPE_CANDIDATE)
	stamp, user = now_datetime(), state.STAMP_USER
	inserted = 0
	for start in range(0, len(pairs), INSERT_CHUNK):
		query = frappe.qb.into(table).columns(
			table.name,
			table.company,
			table.build_version,
			table.voucher_type,
			table.voucher_no,
			table.reason,
			table.creation,
			table.modified,
			table.modified_by,
			table.owner,
		)
		for (kind, no), reason in pairs[start : start + INSERT_CHUNK]:
			name = candidate_name(company, build_version, kind, no)
			query = query.insert(name, company, build_version, kind, no, reason, stamp, stamp, user, user)
		query.on_duplicate_key_update(table.name, table.name).run()
		inserted += frappe.db._cursor.rowcount
	return inserted


def _move(company: str, build_version: int, keys, source: str, target: str) -> int:
	"""Change the reason of the rows of `keys` from `source` to `target`; returns the rows changed."""
	table = frappe.qb.DocType(DOCTYPE_CANDIDATE)
	moved = 0
	for chunk in _chunks([candidate_name(company, build_version, kind, no) for kind, no in keys]):
		(
			frappe.qb.update(table)
			.set(table.reason, target)
			.where(table.name.isin(chunk))
			.where(table.company == company)
			.where(table.build_version == build_version)
			.where(table.reason == source)
			.run()
		)
		moved += frappe.db._cursor.rowcount
	return moved


def _keyset_page(company: str, build_version: int, reasons, after: tuple[str, str], limit: int) -> list:
	"""Keys of rows with one of `reasons`, after `after`: one index-ordered range per reason, merged by the database."""
	table = frappe.qb.DocType(DOCTYPE_CANDIDATE)
	kind, no = after

	def ranged(*conditions):
		query = (
			frappe.qb.from_(table)
			.select(table.voucher_type, table.voucher_no)
			.where(table.company == company)
			.where(table.build_version == build_version)
		)
		for condition in conditions:
			query = query.where(condition)
		return query

	branches = [
		ranged(
			table.reason == reason,
			(table.voucher_type > kind) | ((table.voucher_type == kind) & (table.voucher_no > no)),
		)
		.orderby(table.voucher_type)
		.orderby(table.voucher_no)
		.limit(limit)
		for reason in reasons
	]
	merged = branches[0]
	for branch in branches[1:]:
		merged = merged.union_all(branch)
	if len(branches) > 1:
		merged = merged.orderby("voucher_type").orderby("voucher_no").limit(limit)
	page = [tuple(row) for row in merged.run()]
	if len(page) == limit:  # keys that equal the last one for the database belong to this page too
		last = page[-1]
		same = ranged(
			table.reason.isin(reasons), table.voucher_type == last[0], table.voucher_no == last[1]
		).run()
		page += [tuple(row) for row in same if tuple(row) not in page]
	return page


# -- hold and health ------------------------------------------------------------------------


def newest_row(company: str) -> frappe._dict | None:
	"""The newest Build Summary row of `company` of the current selector version, or None (no table, no row).

	One read of the `company_version` index, newest `flipped_at` first. The row is a build, or the re-proof row of a full
	reconcile (`RECONCILE_MODE`); `counters` is its parsed counters (a dict). A read error propagates: the caller decides what it means.
	"""
	if not frappe.db.table_exists(DOCTYPE_BUILD_SUMMARY):
		return None
	table = frappe.qb.DocType(DOCTYPE_BUILD_SUMMARY)
	rows = (
		frappe.qb.from_(table)
		.select(table.build_version, table.mode_effective, table.verdict, table.flipped_at, table.counters)
		.where(table.company == company)
		.where(table.selector_version == SELECTOR_VERSION)
		.orderby(table.flipped_at, order=frappe.qb.desc)
		.orderby(table.creation, order=frappe.qb.desc)
		.orderby(table.name, order=frappe.qb.desc)
		.limit(1)
		.run()
	)
	if not rows:
		return None
	build_version, mode, verdict, flipped_at, counters = rows[0]
	return frappe._dict(
		build_version=build_version,
		mode=mode,
		verdict=verdict,
		flipped_at=flipped_at,
		counters=_counters(counters),
	)


def hold_reason(company: str) -> str | None:
	"""Why the next build of `company` must run `shadow`, or None.

	A sign of a miss holds the company, and only a clean check build ends the hold. Of the Build Summary rows of the
	current selector version, the newest one that is either a `miss` or a `shadow` build with the verdict `clean` decides:
	a miss holds, a clean shadow build releases. A row of any other kind (a build that ended `no_evidence`, `failed`,
	`incomplete`, `unsupported` or `no_select`, a build that ran `off` or fell back to the full pass, the clean re-proof
	row of a reconcile) changes nothing: the company keeps its hold and its next build runs `shadow` again.
	The word names the source of the miss: `reconcile_miss` (the re-proof reconcile repaired a voucher), `canary_miss`
	(the outlier canary of an `on` build differed) or `shadow_miss` (the check build itself found a miss).
	The key `shadow` (a build the operator chose) or `off` is the operator's exit. A `SELECTOR_VERSION` bump ends every
	hold: the rows of the old version are not read. A read error propagates, so the caller (the build start) isolates it.
	"""
	row = _decisive_row(company)
	if row is None or row.verdict != _VERDICT_MISS:
		return None
	return _HOLD_WORDS.get(row.mode, "shadow_miss")


def _decisive_row(company: str) -> frappe._dict | None:
	"""The newest Build Summary row of the current version that is a miss or a clean shadow build, or None (one read)."""
	if not frappe.db.table_exists(DOCTYPE_BUILD_SUMMARY):
		return None
	table = frappe.qb.DocType(DOCTYPE_BUILD_SUMMARY)
	released = (table.mode_effective == SHADOW_MODE) & (table.verdict == _VERDICT_CLEAN)
	rows = (
		frappe.qb.from_(table)
		.select(table.mode_effective, table.verdict)
		.where(table.company == company)
		.where(table.selector_version == SELECTOR_VERSION)
		.where((table.verdict == _VERDICT_MISS) | released)
		.orderby(table.flipped_at, order=frappe.qb.desc)
		.orderby(table.creation, order=frappe.qb.desc)
		.orderby(table.name, order=frappe.qb.desc)
		.limit(1)
		.run()
	)
	return frappe._dict(mode=rows[0][0], verdict=rows[0][1]) if rows else None


def selector_counts(companies=None) -> dict:
	"""Company counts for the health check, from the Build Summary rows of this selector version; no names.

	`companies=None`: the companies opened in the last `ACTIVE_FOR`. `on`: the newest build ran the open pass;
	`fell_back`: it asked for `on` and ran the full pass (an `open_fallback`); `failed`: its verdict is `failed`;
	`held`: the company is held (`hold_reason`). The re-proof row of a reconcile is not a build for the first three.
	"""
	facts = _company_facts(companies)
	builds = [fact["build"] for fact in facts.values() if fact["build"]]
	return {
		"on": sum(1 for mode, _, fallback in builds if mode == "on" and not fallback),
		"fell_back": sum(1 for _, _, fallback in builds if fallback),
		"failed": sum(1 for _, verdict, _ in builds if verdict == "failed"),
		"held": sum(1 for fact in facts.values() if fact["held"]),
	}


def selector_companies(companies=None) -> list[dict]:
	"""The companies that are held, fell back to the full pass, or whose newest build failed, with their digest.

	For the operator, from `bench execute`: the alerts name a company by its digest only (`read_log.company_digest`),
	so this list maps a digest to the company and says why it shows. Not whitelisted: no web caller can read it.
	Each entry: `company`, `digest`, `mode` (of the newest build), `verdict` (of the newest build), `open_fallback`
	(`error`, `config`, `version` or empty), `held_by` (`hold_reason`, or empty). `companies=None`: the companies
	opened in the last `ACTIVE_FOR`. Sorted by company.
	"""
	out = []
	for company, fact in sorted(_company_facts(companies).items()):
		mode, verdict, fallback = fact["build"] or ("", "", "")
		if not (fact["held"] or fallback or verdict == "failed"):
			continue
		out.append(
			{
				"company": company,
				"digest": read_log.company_digest_or(company, read_log.SITE_DIGEST),
				"mode": mode,
				"verdict": verdict,
				"open_fallback": fallback,
				"held_by": fact["held"],
			}
		)
	return out


def _company_facts(companies) -> dict:
	"""{company: {"build": (mode, verdict, open_fallback) of its newest build or None, "held": hold word or ""}}.

	One read of the rows, oldest first. The hold is read as `hold_reason` reads it: the newest row that is a miss or a
	clean `shadow` build decides.
	"""
	rows = _summary_rows(list(dict.fromkeys(_active_companies() if companies is None else companies)))
	facts: dict = {}
	for company, mode, verdict, counters in rows:  # oldest first: the last row of a kind wins
		fact = facts.setdefault(company, {"build": None, "held": ""})
		if mode != RECONCILE_MODE:
			fact["build"] = (mode, verdict, _counters(counters).get("open_fallback", ""))
		if verdict == _VERDICT_MISS:
			fact["held"] = _HOLD_WORDS.get(mode, "shadow_miss")
		elif mode == SHADOW_MODE and verdict == _VERDICT_CLEAN:
			fact["held"] = ""
	return facts


def _active_companies() -> list[str]:
	# imported here: `v2.triggers` imports `rebuild`, which imports this module
	from jarvis.payment_calendar.v2.triggers import ACTIVE_FOR

	table = frappe.qb.DocType(DOCTYPE_STATE)
	rows = (
		frappe.qb.from_(table)
		.select(table.name)
		.where(table.last_opened >= now_datetime() - ACTIVE_FOR)
		.run()
	)
	return [company for (company,) in rows]


def _summary_rows(companies: list[str]) -> list[tuple]:
	"""(company, mode_effective, verdict, counters text) of every Build Summary row of the current selector version, oldest first."""
	if not companies or not frappe.db.table_exists(DOCTYPE_BUILD_SUMMARY):
		return []
	table = frappe.qb.DocType(DOCTYPE_BUILD_SUMMARY)
	return (
		frappe.qb.from_(table)
		.select(table.company, table.mode_effective, table.verdict, table.counters)
		.where(table.company.isin(companies))
		.where(table.selector_version == SELECTOR_VERSION)
		.orderby(table.flipped_at)
		.orderby(table.creation)
		.orderby(table.name)
		.run()
	)


def _counters(text) -> dict:
	try:
		counters = json.loads(text or "{}")
	except ValueError:
		return {}
	return counters if isinstance(counters, dict) else {}


# -- helpers --------------------------------------------------------------------------------


def _query(sql: str, values: dict | None = None):
	"""A read of rows as tuples; the text comes from `query.walk()` and holds no user value."""
	return frappe.db.sql(sql, values or ())  # nosemgrep: frappe-sql-format-injection -- the values are bound


def _exact(column):
	"""`column` in `BINARY` form: grouped and compared as the builder's exact Python keys are (case, trailing spaces)."""
	return Cast(column, "binary")


def _ledger(index: str, company: str):
	"""(the Payment Ledger Entry table, a query on it that forces `index` when the ledger has it)."""
	table = frappe.qb.DocType(_LEDGER)
	query = frappe.qb.from_(table)
	if ledger_reads.index_present(index, company):
		query = query.force_index(index)
	return table, query


def _bounded_count(query, cap: int) -> int:
	"""COUNT(*) of at most `cap` rows of `query`: the database reads no more entries than that."""
	return int(frappe.qb.from_(query.limit(cap).as_("bounded")).select(Count("*")).run()[0][0])


def _chunks(items: list):
	for start in range(0, len(items), PS_PARENT_CHUNK):
		yield tuple(items[start : start + PS_PARENT_CHUNK])
