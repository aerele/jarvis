"""R0a probes of the open-item index on the playground's real data (design 9 R0a, B5). Read only.

`s3_change_sources` (T0a, S3): for every read of the delta (source 1, invoice watermark, sources 2 and 6),
the reconcile (party enumeration and chunk) and the T17 ledger reads, the plan (EXPLAIN), the rows the
engine reads (ANALYZE), the rows returned and the Handler counters of the session. It also counts the
ledger rows with a finance book and lists every raw writer of Payment Ledger Entry in the installed apps.

Guards, all before the first read:
* `require_site(PLAYGROUND_SITE)`: no other site, `test_jarvis` included;
* `prepare_out`: the result goes outside every git work tree;
* `read_only_session()`: the database itself refuses a write;
* `frappe.enqueue` and its two siblings raise `EnqueueRefused` (no job, no timer write);
* `read_sql`: only SELECT, EXPLAIN / ANALYZE FORMAT=JSON SELECT and SHOW STATUS / INDEX / VARIABLES run.

`s6_child_fields` (T0b, S6): `frappe.get_list` of Sales Invoice and Purchase Invoice with Payment Schedule
fields, as an unrestricted user and as restricted ones: which forms are allowed, refused or masked, and the
rows and values against SQL. It adds three guards to the five above: every statement `get_list` runs goes
through the SQL read guard, the acting user is always restored, and the unrestricted user is checked to be one.
A restricted user that the site does not have is built on `test_jarvis` (`_JPC2_` data), never on the playground.

`exactness` (T16, R0a exactness): the index build against the live AR / AP report on the playground's real
data, for a bounded sample of vouchers per side, per voucher (terms OFF) and per term (terms ON). It also
EXPLAINs the phase-1 read and the reconcile chunk (S4 / S7 shape). Same guards as S3. Speed is "not proven at
scale" (R0b measures it).

Names stay out of the result: a company is an HMAC digest. The in-tree map takes `summary["lines"]`
(pass / fail and index names, no count); counts, timings and Handler figures stay in the `out` file.

Run by hand (bench execute commits nothing; the session is read only):

    PYTHONPATH=<worktree> bench --site jarvis_playground.localhost execute \\
        jarvis.tests.pcal_v2_r0a_probe.s3_change_sources \\
        --kwargs "{'company': '<C>', 'out': '/home/navin/pcal-r0/results/r0a-s3.json'}"

    PYTHONPATH=<worktree> bench --site jarvis_playground.localhost execute \\
        jarvis.tests.pcal_v2_r0a_probe.s6_child_fields \\
        --kwargs "{'company': '<C>', 'out': '/home/navin/pcal-r0-results/r0a-s6.json', \\
                   'unrestricted_user': '<U>', 'restricted_users': ['<R1>', '<R2>']}"

    PYTHONPATH=<worktree> bench --site jarvis_playground.localhost execute \\
        jarvis.tests.pcal_v2_r0a_probe.exactness \\
        --kwargs "{'company': '<C>', 'out': '/home/navin/pcal-r0-results/r0a-exactness.json'}"
"""

from __future__ import annotations

import hashlib
import json
import re
import string
import time
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.model import get_permitted_fields
from frappe.utils import add_months, getdate, now_datetime, nowdate

from jarvis.payment_calendar.open_index import ledger_reads, metrics, voucher_build
from jarvis.payment_calendar.open_index.constants import (
	DOCTYPE_OPEN_ITEM,
	INVOICE_DOCTYPE,
	PS_PARENT_CHUNK,
	SIDES,
)
from jarvis.payment_calendar.open_index.window import choose_window
from jarvis.tests.payment_calendar_acceptance_support import (
	PLAYGROUND_SITE,
	digest,
	peak_rss_mb,
	prepare_out,
	read_only_session,
	require_site,
	write_out,
)

PLE = "`tabPayment Ledger Entry`"
SLICE_LIMIT = 5000  # rows of one keyset slice
WINDOW_ROWS = 20_000  # the pending delta the probe builds: this many of the newest rows of the company
SMALL_TABLE_ROWS = 10_000  # a full scan of a table up to this size is accepted (v16 source 2 and 6)
PARTY_CHUNK = 100
QUIET_EXAMINED_BUDGET = 1000  # design 8: "< 1,000 rows" (returned; examined is only recorded)
SYNTHETIC_QUIET = "~pcal-r0a-quiet-company~"

_READ_STATEMENT = re.compile(
	r"^(SELECT|SHOW\s+(SESSION\s+|GLOBAL\s+)?(STATUS|VARIABLES)|SHOW\s+INDEX|"
	r"EXPLAIN\s+FORMAT=JSON\s+SELECT|ANALYZE\s+FORMAT=JSON\s+SELECT)\b",
	re.IGNORECASE,
)
_WRITE_PART = re.compile(r"\bINTO\b|\bFOR\s+UPDATE\b|\bLOCK\s+IN\s+SHARE\s+MODE\b", re.IGNORECASE)


class EnqueueRefused(RuntimeError):
	"""A probe tried to queue a job."""


class WriteRefused(RuntimeError):
	"""A probe tried to run a statement that is not a plain read."""


def assert_read_statement(sql: str) -> None:
	"""Refuse anything that is not a plain read: one statement, no INTO, no lock, no ANALYZE TABLE."""
	text = " ".join(str(sql).split())
	if not _READ_STATEMENT.match(text) or _WRITE_PART.search(text) or ";" in text.rstrip(";"):
		raise WriteRefused("the probe runs reads only; this statement is refused")


def read_sql(sql: str, params=None, as_dict: bool = False):
	assert_read_statement(sql)
	return (
		frappe.db.sql(sql, params, as_dict=as_dict)
		if params is not None
		else frappe.db.sql(sql, as_dict=as_dict)
	)


@contextmanager
def no_enqueue():
	"""While active, queueing a job raises; the three entry points, so no path can write a job or a timer."""

	def refuse(*args, **kwargs):
		raise EnqueueRefused("the probe never queues a job")

	with (
		patch.object(frappe, "enqueue", refuse),
		patch.object(frappe, "enqueue_doc", refuse),
		patch("frappe.utils.background_jobs.enqueue", refuse),
	):
		yield


@contextmanager
def read_only_sql():
	"""While active, every statement `frappe.db.sql` gets (the framework's own too) must be a plain read."""
	real = frappe.db.sql

	def guarded(query, *args, **kwargs):
		assert_read_statement(str(query))
		return real(query, *args, **kwargs)

	with patch.object(frappe.db, "sql", guarded):
		yield


@contextmanager
def acting_as(user: str):
	"""Run as `user`; the previous user comes back on every path, also an error."""
	previous = frappe.session.user
	frappe.set_user(user)
	try:
		yield
	finally:
		frappe.set_user(previous)


def s3_change_sources(company: str, out: str, quiet_company: str | None = None) -> dict:
	"""AC R1a-AC70: the change-source reads and the reconcile and ledger reads, EXPLAINed on real data.

	Returns the summary (digest of the company, one check per read, pass / fail lines). The same plus the
	counts and Handler figures are written to `out` (mode 0600, outside every git work tree).
	"""
	require_site(PLAYGROUND_SITE)
	path = prepare_out(out)
	_require_company(company)
	with read_only_session(), no_enqueue():
		measured = _measure(company, quiet_company)
	checks = measured["checks"]
	lines = [f"{check['result']} {check['id']}: {check['note']}" for check in checks]
	summary = {
		"site": "playground",
		"company": digest(company),
		"change_column": measured.get("change_column"),
		"checks": [{k: check[k] for k in ("id", "result", "note")} for check in checks],
		"lines": lines,
		"failed": sum(check["result"] == "FAIL" for check in checks),
		"passed": sum(check["result"] == "PASS" for check in checks),
	}
	write_out(path, {"summary": summary, "details": measured["details"]})
	return summary


def _require_company(company: str) -> None:
	if not frappe.db.exists("Company", company):
		raise RuntimeError("no such company on this site")


# ---- the measurement ----------------------------------------------------------------------------------


def _measure(company: str, quiet_company: str | None) -> dict:
	column = change_column("Payment Ledger Entry")
	checks, details = [], {}

	def record(check: dict, detail=None) -> None:
		checks.append(check)
		if detail is not None:
			details[check["id"]] = detail

	record(_column_check(column), {"column": column})
	if column:
		ctx = _context(company, column)
		details["context"] = {
			**{key: ctx[key] for key in ("window_rows", "have_anchor", "invoice_names")},
			"party_chunk_size": len(ctx["party_chunk"]),
		}
		for check, detail in _delta_checks(ctx):
			record(check, detail)
		for check, detail in _reconcile_checks(ctx):
			record(check, detail)
		for check, detail in _ledger_read_checks(ctx):
			record(check, detail)
		if ctx["have_anchor"]:
			check, detail = _quiet_company_check(ctx, quiet_company)
			record(check, detail)
			record(_examined_check(detail), None)
	check, detail = _finance_book_check(company)
	record(check, detail)
	check, detail = _writer_scan_check()
	record(check, detail)
	return {"change_column": column, "checks": checks, "details": details}


def change_column(doctype: str) -> str | None:
	"""The change column of a DocType: its `sort_field`, accepted only when a single-column index leads on it."""
	field = frappe.get_meta(doctype).sort_field or "modified"
	if field not in ("creation", "modified"):
		return None
	return field if frappe.db.get_column_index(f"tab{doctype}", field) else None


def _column_check(column: str | None) -> dict:
	if column:
		return _check("change_column", "PASS", f"{column} is the sort field and has a leading index")
	return _check("change_column", "FAIL", "no indexed change column: source_contract_unavailable")


def _check(check_id: str, result: str, note: str) -> dict:
	return {"id": check_id, "result": result, "note": note}


# ---- sampling real parameter values -------------------------------------------------------------------


def _context(company: str, column: str) -> dict:
	"""Real parameter values: a window of WINDOW_ROWS pending rows, a keyset anchor, key lists, a party chunk."""
	oldest = read_sql(
		f"SELECT {column} FROM {PLE} WHERE company = %s ORDER BY {column} DESC LIMIT 1 OFFSET {WINDOW_ROWS}",
		(company,),
	) or read_sql(f"SELECT MIN({column}) FROM {PLE} WHERE company = %s", (company,))
	wm = oldest[0][0] if oldest and oldest[0][0] else now_datetime()
	anchor = read_sql(
		f"SELECT {column}, name FROM {PLE} WHERE company = %s AND {column} >= %s "
		f"ORDER BY {column}, name LIMIT 1 OFFSET 100",
		(company, wm),
	) or read_sql(
		f"SELECT {column}, name FROM {PLE} WHERE company = %s ORDER BY {column}, name LIMIT 1", (company,)
	)
	ctx = {
		"company": company,
		"column": column,
		"wm": wm,
		"have_anchor": bool(anchor),
		"last": anchor[0][0] if anchor else wm,
		"lastname": anchor[0][1] if anchor else "",
		"window_rows": _scalar(
			f"SELECT COUNT(*) FROM {PLE} WHERE company = %s AND {column} >= %s", (company, wm)
		),
	}
	for doctype in ("Sales Invoice", "Purchase Invoice"):
		ctx[doctype] = _names(doctype, company)
	ctx["Journal Entry"] = _names("Journal Entry", company)
	ctx["invoice_names"] = len(ctx["Sales Invoice"]) + len(ctx["Purchase Invoice"])
	ctx.update(_party_sample(company, column))
	return ctx


def _scalar(sql: str, params=None) -> int:
	rows = read_sql(sql, params)
	return int(rows[0][0] or 0) if rows else 0


def _names(doctype: str, company: str) -> list[str]:
	"""Up to a full key list (PS_PARENT_CHUNK) of the newest submitted vouchers of the company."""
	rows = read_sql(
		f"SELECT name FROM `tab{doctype}` WHERE company = %s AND docstatus = 1 ORDER BY creation DESC LIMIT {PS_PARENT_CHUNK}",
		(company,),
	)
	return [row[0] for row in rows]


def _party_sample(company: str, column: str) -> dict:
	"""A chunk of parties as the enumeration gives them, and the busiest party of the newest rows."""
	chunk = read_sql(
		f"SELECT party_type, party FROM {PLE} WHERE company = %s AND party IS NOT NULL AND party != '' "
		f"GROUP BY party_type, party ORDER BY party_type, party LIMIT {PARTY_CHUNK}",
		(company,),
	)
	busiest = read_sql(
		f"SELECT party_type, party, COUNT(*) AS n FROM (SELECT party_type, party FROM {PLE} WHERE company = %s "
		f"ORDER BY {column} DESC LIMIT {WINDOW_ROWS}) t GROUP BY party_type, party ORDER BY n DESC LIMIT 1",
		(company,),
	)
	party_type = chunk[0][0] if chunk else ""
	return {
		"party_type": party_type,
		"party_chunk": [row[1] for row in chunk if row[0] == party_type],
		"first_party": chunk[0][1] if chunk else "",
		"busiest": (busiest[0][0], busiest[0][1]) if busiest else None,
	}


# ---- plan, rows read, rows returned -------------------------------------------------------------------


def statement_report(sql: str, params) -> dict:
	"""EXPLAIN, ANALYZE and one measured run of a SELECT: the plan, the rows the engine read, Handler figures."""
	plan = json.loads(read_sql(f"EXPLAIN FORMAT=JSON {sql}", params)[0][0])
	analyzed = json.loads(read_sql(f"ANALYZE FORMAT=JSON {sql}", params)[0][0])
	before = _handler()
	started = time.perf_counter()
	rows = read_sql(sql, params)
	seconds = round(time.perf_counter() - started, 4)
	after = _handler()
	tables, flags = _plan_tables(plan)
	read_rows, _ = _plan_tables(analyzed)
	return {
		"tables": [_table_summary(table) for table in tables],
		"filesort": "filesort" in flags,
		"temporary": "temporary_table" in flags,
		"examined": sum(_analyzed_rows(table) for table in read_rows),
		"rows_returned": len(rows),
		"handler": {name: after[name] - before[name] for name in after},
		"seconds": seconds,
	}


def _handler() -> dict:
	rows = read_sql("SHOW SESSION STATUS LIKE 'Handler_read%'")
	return {name: int(value) for name, value in rows}


def _plan_tables(node, tables=None, flags=None):
	"""Every table node of an EXPLAIN / ANALYZE JSON plan, and which of filesort / temporary_table occur."""
	tables = [] if tables is None else tables
	flags = set() if flags is None else flags
	if isinstance(node, dict):
		if "table_name" in node:
			tables.append(node)
		flags.update(key for key in ("filesort", "temporary_table") if key in node)
		for value in node.values():
			_plan_tables(value, tables, flags)
	elif isinstance(node, list):
		for item in node:
			_plan_tables(item, tables, flags)
	return tables, flags


def _table_summary(table: dict) -> dict:
	return {
		"table": table.get("table_name"),
		"access": table.get("access_type"),
		"key": table.get("key"),
		"est_rows": table.get("rows"),
	}


def _analyzed_rows(table: dict) -> int:
	return int(float(table.get("r_rows") or 0) * float(table.get("r_loops") or 1))


def uses_index(report: dict) -> bool:
	return bool(report["tables"]) and all(table["key"] for table in report["tables"])


def keys_of(report: dict) -> list:
	return [table["key"] for table in report["tables"]]


def small_table(doctype: str) -> bool:
	return _scalar(f"SELECT COUNT(*) FROM `tab{doctype}`") <= SMALL_TABLE_ROWS


def _index_check(
	check_id: str, title: str, report: dict, *, want=None, bound=None, allow_small=None, grouped=False
) -> dict:
	"""PASS: every table of the plan uses an index (one of `want`), no filesort, the rows read within `bound`.

	`allow_small`: a DocType whose full scan is accepted when the table is small (EXEMPT).
	`grouped`: the read aggregates, so the sort of its groups is no fault of the access path.
	"""
	if not uses_index(report):
		if allow_small and small_table(allow_small):
			return _check(check_id, "EXEMPT", f"{title}: full scan of a small table")
		return _check(check_id, "FAIL", f"{title}: a table is read without an index")
	if want and not set(want) & set(keys_of(report)):
		return _check(check_id, "FAIL", f"{title}: key {keys_of(report)}, wanted one of {list(want)}")
	if report["filesort"] and not grouped:
		return _check(check_id, "FAIL", f"{title}: needs a filesort")
	if bound is not None and report["examined"] > bound:
		return _check(check_id, "FAIL", f"{title}: reads more rows than its bound")
	return _check(check_id, "PASS", f"{title}: key {', '.join(str(key) for key in keys_of(report))}")


# ---- the delta: source 1, invoice watermark, source 2, source 6 ---------------------------------------


def _delta_checks(ctx: dict) -> list:
	if not ctx["have_anchor"]:
		return [(_check("source1_keyset", "SKIPPED", "the company has no ledger row"), None)]
	column = ctx["column"]
	params = {k: ctx[k] for k in ("company", "wm", "last", "lastname")}
	base = f"SELECT name, voucher_type, voucher_no, against_voucher_type, against_voucher_no, {column} FROM {PLE}"
	tail = f"ORDER BY {column}, name LIMIT {SLICE_LIMIT}"
	keyset = f"({column} > %(last)s OR ({column} = %(last)s AND name > %(lastname)s))"
	reports = {
		"source1_first_slice": statement_report(
			f"{base} WHERE company = %(company)s AND {column} >= %(wm)s {tail}", params
		),
		"source1_keyset": statement_report(f"{base} WHERE company = %(company)s AND {keyset} {tail}", params),
		"source1_row_constructor": statement_report(
			f"{base} WHERE company = %(company)s AND ({column}, name) > (%(last)s, %(lastname)s) {tail}",
			params,
		),
		"source1_empty_read_advance": statement_report(
			f"SELECT MAX({column}) FROM {PLE} WHERE {column} >= %(wm)s", params
		),
		"invoice_watermark": statement_report(
			f"SELECT voucher_type, voucher_no, {column}, name FROM {PLE} WHERE company = %(company)s "
			f"AND voucher_type IN ('Sales Invoice', 'Purchase Invoice') AND {keyset} {tail}",
			params,
		),
	}
	checks = [
		(
			_index_check(
				"source1_first_slice",
				"first slice, company filter",
				reports["source1_first_slice"],
				bound=2 * SLICE_LIMIT,
			),
			reports["source1_first_slice"],
		),
		(
			_index_check(
				"source1_keyset",
				"keyset, expanded OR",
				reports["source1_keyset"],
				want=(column,),
				bound=2 * SLICE_LIMIT,
			),
			reports["source1_keyset"],
		),
		(_row_constructor_check(reports["source1_row_constructor"]), reports["source1_row_constructor"]),
		(
			_empty_read_check(reports["source1_empty_read_advance"], column),
			reports["source1_empty_read_advance"],
		),
		(
			_index_check(
				"invoice_watermark", "invoice watermark, keyset", reports["invoice_watermark"], want=(column,)
			),
			reports["invoice_watermark"],
		),
	]
	return checks + _small_table_sources(ctx)


def _row_constructor_check(report: dict) -> dict:
	"""Informational: the form `(change, name) > (a, b)` is not used when it reads far more than one slice."""
	usable = uses_index(report) and report["examined"] <= 2 * SLICE_LIMIT
	return _check(
		"source1_row_constructor",
		"INFO",
		"row-value tuple form is usable"
		if usable
		else "row-value tuple form reads more than one slice: use the expanded OR form",
	)


def _empty_read_check(report: dict, column: str) -> dict:
	"""The empty-read advance `MAX(change)` is answered from the index alone: no table scan."""
	if report["tables"] and not all(table["key"] for table in report["tables"]):
		return _check("source1_empty_read_advance", "FAIL", "MAX over the change column scans the table")
	return _check("source1_empty_read_advance", "PASS", f"MAX({column}) is answered from the index")


def _small_table_sources(ctx: dict) -> list:
	"""Sources 2 and 6: small tables, read by `modified` (a draft submitted later keeps its old creation)."""
	params = {"company": ctx["company"], "wm": ctx["wm"], "names": ("",)}
	unreconcile = statement_report(
		"SELECT name, voucher_type, voucher_no FROM `tabUnreconcile Payment` "
		"WHERE docstatus = 1 AND company = %(company)s AND modified >= %(wm)s",
		params,
	)
	allocations = statement_report(
		"SELECT parent, reference_doctype, reference_name FROM `tabUnreconcile Payment Entries` WHERE parent IN %(names)s",
		params,
	)
	repost = statement_report(
		"SELECT name FROM `tabRepost Accounting Ledger` "
		"WHERE docstatus = 1 AND company = %(company)s AND modified >= %(wm)s",
		params,
	)
	repost_creation = statement_report(
		"SELECT name FROM `tabRepost Accounting Ledger` "
		"WHERE docstatus = 1 AND company = %(company)s AND creation >= %(wm)s",
		params,
	)
	items = statement_report(
		"SELECT voucher_type, voucher_no FROM `tabRepost Accounting Ledger Items` WHERE parent IN %(names)s",
		params,
	)
	return [
		(
			_index_check(
				"source2_unreconcile",
				"Unreconcile Payment by modified",
				unreconcile,
				allow_small="Unreconcile Payment",
			),
			unreconcile,
		),
		(
			_index_check(
				"source2_allocations",
				"Unreconcile Payment Entries by parent",
				allocations,
				allow_small="Unreconcile Payment Entries",
			),
			allocations,
		),
		(
			_index_check(
				"source6_repost",
				"Repost Accounting Ledger by modified",
				repost,
				allow_small="Repost Accounting Ledger",
			),
			repost,
		),
		(
			_check(
				"source6_repost_creation",
				"INFO",
				"by creation, a draft submitted later is missed: read source 6 by modified",
			),
			repost_creation,
		),
		(
			_index_check(
				"source6_items",
				"Repost Accounting Ledger Items by parent",
				items,
				allow_small="Repost Accounting Ledger Items",
			),
			items,
		),
	]


# ---- the reconcile: party enumeration and chunk --------------------------------------------------------

# Forms of the keyset over the parties. PLE has single-column indexes only, so a company filter and the
# party order cannot both come from one index: each form is measured and the result names the ones that work.
ENUMERATION_FORMS = {
	"distinct_party_site_wide": (
		f"SELECT DISTINCT party FROM {PLE} WHERE party > %(party)s ORDER BY party LIMIT %(limit)s"
	),
	"group_party_company_forced": (
		f"SELECT party, MIN(party_type), MAX(party_type) FROM {PLE} FORCE INDEX (`party`) "
		"WHERE company = %(company)s AND party > %(party)s GROUP BY party ORDER BY party LIMIT %(limit)s"
	),
	"group_party_type_plain": (
		f"SELECT party, party_type FROM {PLE} WHERE company = %(company)s AND party != '' "
		"AND (party > %(party)s OR (party = %(party)s AND party_type > %(party_type)s)) "
		"GROUP BY party, party_type ORDER BY party, party_type LIMIT %(limit)s"
	),
}


def _reconcile_checks(ctx: dict) -> list:
	if not ctx["party_chunk"]:
		return [(_check("reconcile_party_enumeration", "SKIPPED", "the company has no party row"), None)]
	params = {"company": ctx["company"], "party": "", "party_type": "", "limit": 100}
	reports = {name: statement_report(sql, params) for name, sql in ENUMERATION_FORMS.items()}
	working = [name for name, report in reports.items() if _enumeration_ok(report)]
	if working:
		enumeration = _check(
			"reconcile_party_enumeration", "PASS", f"keyset over parties works as: {', '.join(working)}"
		)
	else:
		enumeration = _check(
			"reconcile_party_enumeration",
			"FAIL",
			"no form reads the party index without a sort or temporary table",
		)
	return [(enumeration, reports)] + _chunk_checks(ctx)


def _enumeration_ok(report: dict) -> bool:
	return uses_index(report) and not report["filesort"] and not report["temporary"]


PARTY_BALANCES = (
	"SELECT account, against_voucher_type, against_voucher_no, party_type, party, "
	"CAST(SUM(amount) AS CHAR), CAST(SUM(amount_in_account_currency) AS CHAR), COUNT(*) "
	f"FROM {PLE} {{hint}}WHERE company = %(company)s AND delinked = 0 AND party_type = %(party_type)s "
	"AND party IN %(parties)s "
	"GROUP BY account, against_voucher_type, against_voucher_no, party_type, party"
)


def _chunk_checks(ctx: dict) -> list:
	"""`party_balances` for one chunk of parties (the forced form is the recommended one) and the busiest party."""
	params = {
		"company": ctx["company"],
		"parties": tuple(ctx["party_chunk"]) or ("",),
		"party_type": ctx["party_type"],
	}
	rows_of_chunk = _scalar(
		f"SELECT COUNT(*) FROM {PLE} WHERE company = %(company)s AND party_type = %(party_type)s "
		"AND party IN %(parties)s",
		params,
	)
	plain = statement_report(PARTY_BALANCES.format(hint=""), params)
	forced = statement_report(PARTY_BALANCES.format(hint="FORCE INDEX (`party`) "), params)
	for report in (plain, forced):
		report["rows_of_chunk"] = rows_of_chunk
	bound = int(rows_of_chunk * 1.1) + 10
	checks = [
		(
			_index_check(
				"read_party_balances", "party chunk, FORCE INDEX (party)", forced, bound=bound, grouped=True
			),
			forced,
		),
		(_plain_form_check("read_party_balances_plain", "party chunk", plain, bound), plain),
	]
	if ctx["busiest"]:
		worst_params = {**params, "parties": (ctx["busiest"][1],), "party_type": ctx["busiest"][0]}
		worst = statement_report(PARTY_BALANCES.format(hint=""), worst_params)
		checks.append(
			(_index_check("source3_busiest_party", "one party, grouped", worst, grouped=True), worst)
		)
	return checks


def _plain_form_check(check_id: str, title: str, report: dict, bound: int) -> dict:
	"""The same read without a hint: informational (the optimizer may pick a table scan at this chunk size)."""
	judged = _index_check(check_id, title, report, bound=bound, grouped=True)
	if judged["result"] == "PASS":
		return _check(check_id, "INFO", f"{title}: the optimizer picks the index without a hint")
	return _check(
		check_id, "INFO", f"{title}: the optimizer does not pick the index without a hint: force it"
	)


# ---- the T17 ledger reads -------------------------------------------------------------------------------


def _ledger_read_checks(ctx: dict) -> list:
	sales, purchase, journals = ctx["Sales Invoice"], ctx["Purchase Invoice"], ctx["Journal Entry"]
	if not (sales or purchase):
		return [(_check("read_ple_for_invoices", "SKIPPED", "the company has no submitted invoice"), None)]
	invoice_type, names = ("Sales Invoice", sales) if sales else ("Purchase Invoice", purchase)
	params = {
		"company": ctx["company"],
		"voucher_type": invoice_type,
		"names": tuple(names) or ("",),
		"journals": tuple(journals) or ("",),
		"account_type": "Receivable" if invoice_type == "Sales Invoice" else "Payable",
	}
	columns = (
		"voucher_type, voucher_no, against_voucher_type, against_voucher_no, account, account_type, "
		"party_type, party, posting_date, due_date, account_currency, "
		"CAST(amount AS CHAR), CAST(amount_in_account_currency AS CHAR), delinked"
	)
	reads = {
		"read_ple_for_invoices": (
			f"SELECT {columns} FROM {PLE} WHERE company = %(company)s AND delinked = 0 "
			"AND account_type = %(account_type)s AND against_voucher_type = %(voucher_type)s "
			"AND against_voucher_no IN %(names)s",
			("against_voucher_no_against_voucher_type_index", "against_voucher_no"),
		),
		"read_ple_for_vouchers": (
			f"SELECT {columns} FROM {PLE} WHERE company = %(company)s AND delinked = 0 "
			"AND voucher_type = 'Journal Entry' AND voucher_no IN %(journals)s",
			("voucher_no_voucher_type_index", "voucher_no"),
		),
		"read_ple_keys_any_state": (
			"SELECT voucher_type, voucher_no, against_voucher_type, against_voucher_no "
			f"FROM {PLE} WHERE company = %(company)s AND voucher_type = %(voucher_type)s AND voucher_no IN %(names)s",
			("voucher_no_voucher_type_index", "voucher_no"),
		),
		"read_invoice_headers": (
			f"SELECT name, posting_date, is_return, return_against, party_account_currency FROM `tab{invoice_type}` "
			"WHERE company = %(company)s AND docstatus IN (1, 2) AND name IN %(names)s",
			("PRIMARY",),
		),
		"read_schedules": (
			"SELECT ps.parent, ps.due_date, ps.invoice_portion, CAST(ps.base_payment_amount AS CHAR), "
			f"CAST(ps.payment_amount AS CHAR) FROM `tabPayment Schedule` ps JOIN `tab{invoice_type}` inv "
			"ON inv.name = ps.parent WHERE ps.parenttype = %(voucher_type)s AND ps.parent IN %(names)s "
			"AND inv.company = %(company)s",
			("parent",),
		),
		"read_returns_against": (
			f"SELECT name, return_against FROM `tab{invoice_type}` FORCE INDEX (`return_against`) "
			"WHERE company = %(company)s AND docstatus = 1 AND is_return = 1 AND return_against IN %(names)s",
			("return_against",),
		),
		"read_return_original": (
			f"SELECT name, return_against FROM `tab{invoice_type}` WHERE company = %(company)s AND name IN %(names)s",
			("PRIMARY",),
		),
	}
	checks = []
	for check_id, (sql, keys) in reads.items():
		report = statement_report(sql, params)
		bound = (
			2 * report["rows_returned"] + PS_PARENT_CHUNK
		)  # a key list may read its index entries, not a scan
		title = check_id.removeprefix("read_").replace("_", " ")
		checks.append((_index_check(check_id, title, report, want=keys, bound=bound), report))
	plain = statement_report(
		reads["read_returns_against"][0].replace("FORCE INDEX (`return_against`) ", ""), params
	)
	checks.append(
		(_plain_form_check("read_returns_against_plain", "returns against", plain, PS_PARENT_CHUNK), plain)
	)
	return checks


# ---- quiet company, finance book, raw writers -----------------------------------------------------------


def _quiet_company_check(ctx: dict, quiet_company: str | None) -> tuple[dict, dict]:
	"""Source 1 for a company with no row while another company has a full window pending (design 5 R1).

	Two reads: a company with no ledger row over the busy window, and the company itself over an empty
	window (after its newest row). A quiet company WITH history on a busy site needs a second company: not
	provable on a site with one company in the ledger.
	"""
	column = ctx["column"]
	sql = (
		f"SELECT name FROM {PLE} WHERE company = %(company)s AND {column} >= %(wm)s "
		f"ORDER BY {column}, name LIMIT {SLICE_LIMIT}"
	)
	name = quiet_company or _company_without_rows() or SYNTHETIC_QUIET
	no_rows = statement_report(sql, {"company": name, "wm": ctx["wm"]})
	no_rows["window_rows_of_other_company"] = ctx["window_rows"]
	newest = read_sql(f"SELECT MAX({column}) FROM {PLE} WHERE company = %s", (ctx["company"],))[0][0]
	empty = statement_report(sql, {"company": ctx["company"], "wm": newest + timedelta(seconds=1)})
	detail = {"no_rows_company": no_rows, "empty_window": empty, **no_rows}
	return _quiet_verdict(no_rows, empty, column), detail


def _quiet_verdict(no_rows: dict, empty: dict, column: str) -> dict:
	if no_rows["rows_returned"] or empty["rows_returned"]:
		return _check("quiet_company", "FAIL", "a quiet company read returned a row")
	if not (uses_index(no_rows) and uses_index(empty)):
		return _check("quiet_company", "FAIL", "a quiet company read scans the table")
	return _check(
		"quiet_company",
		"PASS",
		f"no row returned; no-row company key {', '.join(map(str, keys_of(no_rows)))}, "
		f"empty window key {', '.join(map(str, keys_of(empty)))}",
	)


def _company_without_rows() -> str | None:
	rows = read_sql(
		f"SELECT name FROM `tabCompany` c WHERE NOT EXISTS (SELECT 1 FROM {PLE} p WHERE p.company = c.name) "
		"ORDER BY name LIMIT 1"
	)
	return rows[0][0] if rows else None


def _examined_check(quiet_detail: dict) -> dict:
	"""The rows the engine read for the quiet company are recorded, not judged (T0a records, R0b decides)."""
	over = any(
		quiet_detail[name]["examined"] > QUIET_EXAMINED_BUDGET
		or quiet_detail[name]["handler"].get("Handler_read_next", 0) > QUIET_EXAMINED_BUDGET
		for name in ("no_rows_company", "empty_window")
	)
	return _check(
		"quiet_company_examined",
		"INFO",
		"the engine read more rows than the 1,000-row budget: R0b decides"
		if over
		else "the engine read within the 1,000-row budget",
	)


def _finance_book_check(company: str) -> tuple[dict, dict]:
	rows = read_sql(
		f"SELECT COUNT(*), COALESCE(SUM(finance_book IS NOT NULL AND finance_book != ''), 0) FROM {PLE} WHERE company = %s",
		(company,),
	)
	total, with_book = int(rows[0][0]), int(rows[0][1])
	detail = {"rows_total": total, "rows_with_finance_book": with_book}
	note = (
		"ledger rows carry a finance book: the no-filter rule (R16) needs an owner check"
		if with_book
		else "no ledger row carries a finance book"
	)
	return _check("finance_book", "INFO", note), detail


_RAW_UPDATE = re.compile(
	r"\b(?:qb|frappe\.qb)\.update\(\s*(ple|adv|payment_ledger\w*)\b|UPDATE\s+`tabPayment Ledger Entry`"
	r"|frappe\.db\.set_value\(\s*[\"']Payment Ledger Entry"
)
_RAW_FROM = re.compile(r"\bfrom_\(\s*(ple|adv)\s*\)")
_RAW_DELETE = re.compile(
	r"frappe\.db\.delete\(\s*[\"']Payment Ledger Entry|DELETE\s+FROM\s+`tabPayment Ledger Entry`|\.delete\(\)"
)
_DEF = re.compile(r"\s*def (\w+)")

# (app, path inside the app package, function): every raw writer the S3 map covers, each with its row there.
MAPPED_WRITERS = {
	("erpnext", "accounts/utils.py", "update_accounting_ledgers_after_reference_removal"),
	("erpnext", "accounts/utils.py", "_delete_pl_entries"),
	("erpnext", "accounts/utils.py", "_delete_adv_pl_entries"),
	("erpnext", "accounts/utils.py", "delink_original_entry"),
	("erpnext", "controllers/accounts_controller.py", "_remove_advance_payment_ledger_entries"),
	("erpnext", "controllers/accounts_controller.py", "on_trash"),
	("erpnext", "patches/v14_0/update_pos_return_ledger_entries.py", "fix_incorrect_against_voucher_ref"),
	("erpnext", "patches/v15_0/update_payment_ledger_entries_against_advance_doctypes.py", "execute"),
	("lending", "loan_management/doctype/loan/loan.py", "on_trash"),
}


def scan_raw_writers(apps=("erpnext", "hrms", "lending", "india_compliance", "payments")) -> list[dict]:
	"""Every raw update or delete of Payment Ledger Entry in the installed apps (regex, heuristic)."""
	found = []
	installed = set(frappe.get_installed_apps())
	for app in apps:
		if app not in installed:
			continue
		root = Path(frappe.get_app_path(app))
		for source in sorted(root.rglob("*.py")):
			relative = source.relative_to(root).as_posix()
			if "/tests/" in f"/{relative}" or "/test_" in f"/{relative}" or "/report/" in f"/{relative}":
				continue
			found.extend(_writers_in(app, relative, source.read_text(errors="ignore").splitlines()))
	return found


def _writers_in(app: str, relative: str, lines: list[str]) -> list[dict]:
	out = []
	for index, line in enumerate(lines):
		kind = _writer_kind(line, lines[index : index + 3])
		if kind:
			function = next((m.group(1) for j in range(index, -1, -1) if (m := _DEF.match(lines[j]))), "?")
			out.append({"app": app, "file": relative, "line": index + 1, "function": function, "kind": kind})
	return out


def _writer_kind(line: str, following: list[str]) -> str | None:
	if _RAW_UPDATE.search(line):
		return "update"
	if _RAW_FROM.search(line) and any(_RAW_DELETE.search(item) for item in following):
		return "delete"
	if _RAW_DELETE.search(line) and "Payment Ledger" in line:
		return "delete"
	return None


def _writer_scan_check() -> tuple[dict, dict]:
	writers = scan_raw_writers()
	unmapped = sorted({(w["app"], w["file"], w["function"]) for w in writers} - MAPPED_WRITERS)
	detail = {"writers": writers, "unmapped": [list(item) for item in unmapped]}
	if unmapped:
		return _check(
			"raw_writers_mapped", "FAIL", "a raw writer of Payment Ledger Entry has no row in the S3 map"
		), detail
	return _check(
		"raw_writers_mapped", "PASS", "every raw writer of Payment Ledger Entry has a row in the S3 map"
	), detail


# ---- S6: get_list child fields (T0b) ----------------------------------------------------------------------

S6_DOCTYPES = {"Sales Invoice": "si", "Purchase Invoice": "pi"}
CHILD_DOCTYPE = "Payment Schedule"
CHILD_TABLE = "payment_schedule"
CHILD_FIELDS = ("due_date", "base_payment_amount", "paid_amount", "discounted_amount", "invoice_portion")
ERROR_NOTE_CHARS = 160
EARLIEST_DATE = "1900-01-01"


def s6_child_fields(company: str, out: str, unrestricted_user: str, restricted_users=()) -> dict:
	"""AC R1a-AC71: `get_list` of SI and PI with Payment Schedule fields, per user, against SQL (v16 only).

	`unrestricted_user` must pass the plain-role part of the unrestricted test (read on both invoices, no User
	Permission, every child field permitted): the probe checks it. `restricted_users` are existing users that
	the site already has; none is created. Returns the summary; the details go to `out` (mode 0600).
	"""
	require_site(PLAYGROUND_SITE)
	path = prepare_out(out)
	_require_company(company)
	users = _s6_users(unrestricted_user, restricted_users)
	with acting_as(frappe.session.user), read_only_session(), no_enqueue(), read_only_sql():
		measured = _s6_measure(company, users)
	checks = measured["checks"]
	summary = {
		"site": "playground",
		"company": digest(company),
		"users": {label: digest(user) for label, user in users},
		"checks": [{k: check[k] for k in ("id", "result", "note")} for check in checks],
		"lines": [f"{check['result']} {check['id']}: {check['note']}" for check in checks],
		"failed": sum(check["result"] == "FAIL" for check in checks),
		"passed": sum(check["result"] == "PASS" for check in checks),
	}
	write_out(path, {"summary": summary, "details": measured["details"]})
	return summary


def _s6_users(unrestricted_user: str, restricted_users) -> list[tuple[str, str]]:
	"""(label, user) pairs: the unrestricted user first; every user exists, none twice, never Guest."""
	restricted = [restricted_users] if isinstance(restricted_users, str) else list(restricted_users or ())
	labels = [
		"restricted" if index == 0 else f"restricted_{string.ascii_lowercase[index]}"
		for index in range(len(restricted))
	]
	users = [("unrestricted", unrestricted_user), *zip(labels, restricted, strict=True)]
	names = [user for _, user in users]
	if len(set(names)) != len(names):
		raise RuntimeError("a user is named twice")
	for user in names:
		if user == "Guest" or not frappe.db.exists("User", user):
			raise RuntimeError("a user is Guest or does not exist on this site")
	return users


def _s6_measure(company: str, users: list[tuple[str, str]]) -> dict:
	checks, details = [], {}
	oracle = {doctype: _s6_oracle(doctype, company) for doctype in S6_DOCTYPES}
	for label, user in users:
		facts = _s6_user_facts(user)
		details[f"s6_{label}_user"] = facts
		checks.append(_s6_user_check(label, facts))
		for doctype, short in S6_DOCTYPES.items():
			if not oracle[doctype]["parents"]:
				checks.append(_check(f"s6_{label}_{short}", "SKIPPED", f"the company has no {doctype}"))
				continue
			for check, detail in _s6_doctype_checks(label, user, doctype, short, company, oracle[doctype]):
				checks.append(check)
				details[check["id"]] = detail
	return {"checks": checks, "details": details}


# ---- the SQL oracle -----------------------------------------------------------------------------------


def _norm(value):
	"""One comparable form of a date or an amount: numbers to six places, dates to text, None stays None."""
	if value is None:
		return None
	if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
		return str(value)
	return round(float(value), 6)


def _s6_oracle(doctype: str, company: str) -> dict:
	"""Every invoice of the company (not cancelled) with each of its schedule rows; a row of None where it has none."""
	columns = ", ".join(f"ps.{field}" for field in CHILD_FIELDS)
	rows = read_sql(
		f"SELECT i.name, {columns} FROM `tab{doctype}` i LEFT JOIN `tab{CHILD_DOCTYPE}` ps ON ps.parent = i.name "
		f"AND ps.parenttype = %s AND ps.parentfield = '{CHILD_TABLE}' WHERE i.company = %s AND i.docstatus < 2",
		(doctype, company),
	)
	by_parent: dict[str, list[tuple]] = {}
	for name, *values in rows:
		by_parent.setdefault(name, []).append(tuple(_norm(value) for value in values))
	return {"parents": set(by_parent), "by_parent": by_parent}


def _expected(oracle: dict, visible: set, fields: tuple, *, filtered: bool = False) -> Counter:
	"""The (parent, values of `fields`) rows SQL gives for the visible parents; `filtered`: a schedule row is needed."""
	indexes = [CHILD_FIELDS.index(field) for field in fields]
	counter = Counter()
	for parent in visible & oracle["parents"]:
		for values in oracle["by_parent"][parent]:
			due = values[CHILD_FIELDS.index("due_date")]
			if filtered and (due is None or due < EARLIEST_DATE):
				continue
			counter[(parent, tuple(values[index] for index in indexes))] += 1
	return counter


# ---- the user ------------------------------------------------------------------------------------------


def _s6_user_facts(user: str) -> dict:
	"""What decides whether the user is restricted: read on both invoices, User Permissions, masked child fields."""
	with acting_as(user):
		reads = {doctype: bool(frappe.has_permission(doctype, "read", user=user)) for doctype in S6_DOCTYPES}
		permitted = {
			doctype: sorted(
				set(CHILD_FIELDS) & set(get_permitted_fields(CHILD_DOCTYPE, parenttype=doctype, user=user))
			)
			for doctype in S6_DOCTYPES
		}
	return {
		"reads": reads,
		"user_permissions": _scalar("SELECT COUNT(*) FROM `tabUser Permission` WHERE user = %s", (user,)),
		"permitted_child_fields": permitted,
		"all_child_fields_permitted": all(set(fields) == set(CHILD_FIELDS) for fields in permitted.values()),
	}


def _s6_user_check(label: str, facts: dict) -> dict:
	unrestricted = (
		all(facts["reads"].values()) and not facts["user_permissions"] and facts["all_child_fields_permitted"]
	)
	if label == "unrestricted":
		if unrestricted:
			return _check(
				"s6_unrestricted_user",
				"PASS",
				"read on both invoices, no User Permission, every child field permitted",
			)
		return _check(
			"s6_unrestricted_user",
			"FAIL",
			"this user is restricted: name another one as the unrestricted user",
		)
	reasons = [
		reason
		for reason, applies in (
			("no read on an invoice type", not all(facts["reads"].values())),
			("User Permissions", bool(facts["user_permissions"])),
			("a masked child field", not facts["all_child_fields_permitted"]),
		)
		if applies
	]
	if reasons:
		return _check(f"s6_{label}_user", "INFO", "restricted by: " + ", ".join(reasons))
	return _check(f"s6_{label}_user", "INFO", "no restriction found: this user is not restricted")


# ---- the reads ------------------------------------------------------------------------------------------


def _alias(field: str) -> str:
	return f"ps_{field}"


def _s6_forms(company: str) -> list[dict]:
	"""Each way to ask for Payment Schedule fields: one by one, all together, the legacy form, child query, filter."""
	base = [["company", "=", company], ["docstatus", "<", 2]]
	dotted = [f"{CHILD_TABLE}.{field} as {_alias(field)}" for field in CHILD_FIELDS]
	legacy = [f"`tab{CHILD_DOCTYPE}`.{field} as {_alias(field)}" for field in CHILD_FIELDS]
	forms = [{"id": "parent_only", "fields": ["name"], "filters": base, "child": ()}]
	forms += [
		{"id": f"each_{field}", "fields": ["name", dotted[index]], "filters": base, "child": (field,)}
		for index, field in enumerate(CHILD_FIELDS)
	]
	forms += [
		{"id": "all_dotted", "fields": ["name", *dotted], "filters": base, "child": CHILD_FIELDS},
		{"id": "all_legacy_tab", "fields": ["name", *legacy], "filters": base, "child": CHILD_FIELDS},
		{
			"id": "child_query",
			"fields": ["name", {CHILD_TABLE: list(CHILD_FIELDS)}],
			"filters": base,
			"child": CHILD_FIELDS,
			"nested": True,
		},
		{
			"id": "child_filter",
			"fields": ["name"],
			"filters": [*base, [CHILD_DOCTYPE, "due_date", ">=", EARLIEST_DATE]],
			"child": (),
			"filtered": True,
		},
	]
	return forms


def _s6_doctype_checks(label, user, doctype, short, company, oracle) -> list:
	visible_names = _s6_visible(user, doctype, company)
	visible = set(visible_names["names"])
	out = []
	for form in _s6_forms(company):
		with acting_as(user):
			run = _s6_run(doctype, form)
		run.update(_s6_compare(run, form, oracle, visible, visible_names["refused"]))
		detail = {key: value for key, value in run.items() if key not in ("values", "parents")}
		out.append((_s6_verdict(f"s6_{label}_{short}_{form['id']}", label, form, run, oracle), detail))
	return out


def _s6_visible(user: str, doctype: str, company: str) -> dict:
	"""The invoices the parent list gives the user: the bound of every child read."""
	form = _s6_forms(company)[0]
	with acting_as(user):
		run = _s6_run(doctype, form)
	return {"names": run["parents"], "refused": run["outcome"] == "refused"}


def _s6_run(doctype: str, form: dict) -> dict:
	"""One `get_list` as the acting user: allowed, refused, masked (fields dropped) or an error; rows and parents."""
	try:
		rows = frappe.get_list(doctype, fields=form["fields"], filters=form["filters"], limit_page_length=0)
	except frappe.PermissionError as error:
		return _s6_failed("refused", error)
	except WriteRefused:
		raise
	except Exception as error:
		if "read-only transaction" in str(error).lower():
			raise
		return _s6_failed("error", error)
	flat = _s6_flatten(rows, form)
	delivered = _s6_delivered(flat, form)
	outcome = (
		"allowed"
		if not rows or len(delivered) == len(form["child"])
		else ("partial" if delivered else "dropped")
	)
	return {
		"outcome": outcome,
		"rows": len(rows),
		"child_rows": len(flat),
		"delivered": list(delivered),
		"parents": sorted({row["name"] for row in rows}),
		"values": Counter((row["name"], tuple(_norm(row.get(_alias(f))) for f in delivered)) for row in flat),
	}


def _s6_failed(outcome: str, error: Exception) -> dict:
	note = f"{type(error).__name__}: {' '.join(str(error).split())}"[:ERROR_NOTE_CHARS]
	return {
		"outcome": outcome,
		"error": note,
		"rows": 0,
		"child_rows": 0,
		"delivered": [],
		"parents": [],
		"values": Counter(),
	}


def _s6_flatten(rows: list, form: dict) -> list[dict]:
	"""One dict per (invoice, schedule row); a child query nests them, an invoice with none gives one empty row."""
	if not form.get("nested"):
		return rows
	flat = []
	for row in rows:
		children = row.get(CHILD_TABLE) or [{}]
		flat.extend({"name": row["name"], **{_alias(k): v for k, v in child.items()}} for child in children)
	return flat


def _s6_delivered(flat: list[dict], form: dict) -> tuple:
	"""The requested child fields present in the rows; the first row tells (a masked field is dropped from all)."""
	present = set().union(*(row.keys() for row in flat)) if flat else set()
	if form.get("nested"):
		present = {key for key in present if key != "name"}
	return tuple(field for field in form["child"] if _alias(field) in present)


def _s6_compare(run: dict, form: dict, oracle: dict, visible: set, parent_refused: bool) -> dict:
	"""Rows and values against SQL for the invoices of the parent list; parents outside it are a leak."""
	leak = len(set(run["parents"]) - visible)
	fields = tuple(run["delivered"]) if form["child"] else ()
	expected = _expected(oracle, visible, fields, filtered=form.get("filtered", False))
	if form["id"] == "parent_only":
		expected = Counter({(name, ()): 1 for name in visible & oracle["parents"]})
	if form.get("nested"):
		expected_rows = len(visible & oracle["parents"])
	else:
		expected_rows = sum(expected.values())
	comparable = run["outcome"] in ("allowed", "partial")
	return {
		"leak": leak,
		"rows_expected": expected_rows,
		"match": (run["values"] == expected and run["rows"] == expected_rows) if comparable else None,
		"parent_list_refused": parent_refused,
	}


def _s6_verdict(check_id: str, label: str, form: dict, run: dict, oracle: dict) -> dict:
	title = f"{form['id']} as {label}"
	if form["id"] == "parent_only" and label == "unrestricted":
		same = set(run["parents"]) == oracle["parents"] and run["outcome"] == "allowed"
		return _check(
			check_id,
			"PASS" if same else "FAIL",
			f"{title}: the parent list {'equals SQL' if same else 'differs from SQL'}",
		)
	if run["leak"]:
		return _check(check_id, "FAIL", f"{title}: reads an invoice that the parent list refuses")
	if run["match"] is False and run["outcome"] == "allowed":
		return _check(check_id, "FAIL", f"{title}: rows or values differ from SQL")
	if label == "unrestricted":
		if run["outcome"] != "allowed":
			return _check(check_id, "FAIL", f"{title}: {run['outcome']}")
		return _check(check_id, "PASS", f"{title}: allowed, rows and values equal SQL")
	return _check(
		check_id,
		"INFO",
		f"{title}: {run['outcome']}" + (", rows and values equal SQL" if run["match"] else ""),
	)


# ---- exactness: the index build against the AR / AP report (T16, R0a exactness) ---------------------------

EXACT_SAMPLE = 2000  # vouchers per side (design 9 R0a)
EXACT_BUILD_CAP = 10_000  # vouchers built in one run, the closure of the sample included
EXACT_SEED = "r0a-exactness-1"
EXACT_BUILD_VERSION = 1  # the build is in memory: this number is never written anywhere
MISMATCH_ROWS = 200  # differences listed in the out file; the count is exact
# The named divergence classes of 4.3 the probe can see. `own_settlement`: the invoice settles part of itself in its
# own ledger rows (write-off, withholding tax, POS payment); the schedule already leaves it out and the report
# takes it off the term a second time.
NAMED_HINTS = ("write_off", "advance", "own_settlement", "basis_residual")
AR_ARGS = {
	"Receivable": {"account_type": "Receivable", "naming_by": ["Selling Settings", "cust_master_name"]},
	"Payable": {"account_type": "Payable", "naming_by": ["Buying Settings", "supp_master_name"]},
}
AR_FIELDS = (
	"voucher_type",
	"voucher_no",
	"party",
	"party_account",
	"due_date",
	"outstanding",
	"outstanding_in_account_currency",
)
_SIDE_OF = {doctype: side for side, doctype in INVOICE_DOCTYPE.items()}
INTERNAL_FLAG = {"Sales Invoice": "is_internal_customer", "Purchase Invoice": "is_internal_supplier"}
TERM_KINDS = ("term", "due")
NOT_PROVEN = "not proven at scale"

# Phase-1 read of the rebuild (plan T11): the lag of every term of a K-44 invoice in one posting-date chunk.
PHASE1 = (
	"SELECT DATEDIFF(ps.due_date, inv.posting_date) AS lag, COUNT(*) AS terms "
	"FROM `tab{doctype}` inv JOIN `tabPayment Schedule` ps ON ps.parent = inv.name AND ps.parenttype = %(doctype)s "
	"WHERE inv.company = %(company)s AND inv.docstatus = 1 AND inv.posting_date >= %(start)s "
	"AND inv.posting_date < %(end)s AND ps.due_date IS NOT NULL "
	"AND IFNULL(CASE WHEN IFNULL(inv.rounding_adjustment, 0) != 0 AND IFNULL(inv.rounded_total, 0) != 0 "
	"THEN inv.rounded_total ELSE inv.grand_total END, 0) != 0 "
	"AND NOT (IFNULL(inv.{internal}, 0) = 1 AND IFNULL(inv.represents_company, '') = %(company)s) "
	"GROUP BY lag"
)


def exactness(company: str, out: str, sample: int = EXACT_SAMPLE, seed: str = EXACT_SEED) -> dict:
	"""AC R1a-AC160: `voucher_build.build` in memory against `ReceivablePayableReport(...).run(args)`.

	Per side, a deterministic sample of `sample` vouchers (half of them open in the report, half not) grows to
	its closure and is built; every built voucher is compared per voucher (terms OFF, company and account
	currency) and per term (terms ON). Also EXPLAIN of the phase-1 read and the reconcile chunk.
	Returns the summary; the digests, counts and differences go to `out` (mode 0600, outside every git tree).
	"""
	require_site(PLAYGROUND_SITE)
	path = prepare_out(out)
	sample = _positive_int(sample)
	_require_company(company)
	with read_only_session(), no_enqueue():
		measured = _exact_measure(company, sample, str(seed))
	checks = measured["checks"]
	summary = {
		"site": "playground",
		"company": digest(company),
		"checks": [{k: check[k] for k in ("id", "result", "note")} for check in checks],
		"lines": [f"{check['result']} {check['id']}: {check['note']}" for check in checks],
		"failed": sum(check["result"] == "FAIL" for check in checks),
		"passed": sum(check["result"] == "PASS" for check in checks),
	}
	write_out(path, {"summary": summary, "details": measured["details"]})
	return summary


def _positive_int(value) -> int:
	try:
		number = int(value)
	except (TypeError, ValueError):
		raise RuntimeError("the sample is not a number") from None
	if number < 1:
		raise RuntimeError("the sample must be at least one voucher")
	return number


def _exact_measure(company: str, sample: int, seed: str) -> dict:
	checks, details = [], {}

	def record(check: dict, detail=None) -> None:
		checks.append(check)
		if detail is not None:
			details[check["id"]] = detail

	try:
		precision = voucher_build.precisions()[0]
		report_date = _exact_report_date(company)
		ar = {
			side: {mode: _ar_rows(company, side, mode == "on", report_date) for mode in ("off", "on")}
			for side in SIDES
		}
		universe = _universe(company)
		opened = {
			side: {(row["voucher_type"], row["voucher_no"]) for row in ar[side]["off"]} & set(universe[side])
			for side in SIDES
		}
		picked = _sample_keys(universe, opened, sample, seed)
		windows, window_details = _windows(company)
		with _index_pointer_guard() as pointer_present:
			built = _build_all(company, sorted({key for side in SIDES for key in picked[side]}), windows)
		details["context"] = {
			"report_date": str(report_date),
			"precision": precision,
			"index_table_present": pointer_present,
			"windows": window_details,
		}
		members = set(built["keys"])
		for side in SIDES:
			for check, detail in _side_checks(company, side, ar[side], built, members, precision):
				record(check, detail)
			record(*_sample_check(side, universe[side], opened[side], picked[side], ar[side], built, members))
		record(*_build_shape_check(built, windows))
		for side in SIDES:
			record(*_phase1_check(company, side))
		record(*_reconcile_chunk_check(company))
	finally:
		metrics._reset_queue()  # an index_missing alert is queued in memory only; none must outlive the probe
	return {"checks": checks, "details": details}


# ---- the sample ---------------------------------------------------------------------------------------------


def _exact_report_date(company: str) -> date:
	"""Today, or the newest ledger date when later: the report is as of a day, the index has no day."""
	newest = read_sql(f"SELECT MAX(posting_date) FROM {PLE} WHERE company = %s", (company,))[0][0]
	return max(getdate(nowdate()), getdate(newest)) if newest else getdate(nowdate())


def _universe(company: str) -> dict:
	"""{side: [(voucher_type, voucher_no)]} of every voucher with an active ledger row on that side."""
	rows = read_sql(
		f"SELECT account_type, voucher_type, voucher_no FROM {PLE} WHERE company = %s AND delinked = 0 "
		"AND account_type IN ('Receivable', 'Payable') GROUP BY account_type, voucher_type, voucher_no",
		(company,),
	)
	universe = {side: [] for side in SIDES}
	for side, voucher_type, voucher_no in rows:
		universe[side].append((voucher_type, voucher_no))
	return universe


def _sample_keys(universe: dict, opened: dict, sample: int, seed: str) -> dict:
	"""At most `sample` keys per side, in a fixed order of a seeded hash: half open in the report, half not.

	A stratum that is short gives its places to the other one, so a small universe is taken whole.
	"""
	picked = {}
	for side in SIDES:
		ordered = sorted(
			universe.get(side, ()),
			key=lambda key, side=side: hashlib.sha1(f"{seed}|{side}|{key[0]}|{key[1]}".encode()).hexdigest(),
		)
		open_keys = [key for key in ordered if key in opened.get(side, ())]
		closed_keys = [key for key in ordered if key not in opened.get(side, ())]
		take_open = min(len(open_keys), max(sample // 2, sample - len(closed_keys)))
		take_closed = min(len(closed_keys), sample - take_open)
		picked[side] = open_keys[:take_open] + closed_keys[:take_closed]
	return picked


# ---- the report ---------------------------------------------------------------------------------------------


def _ar_rows(company: str, side: str, based_on_payment_terms: bool, report_date: date) -> list[dict]:
	"""The data rows of the live AR / AP report; the class itself, never `Report.execute_script_report`."""
	from erpnext.accounts.report.accounts_receivable.accounts_receivable import ReceivablePayableReport

	filters = {
		"company": company,
		"report_date": report_date,
		"based_on_payment_terms": int(based_on_payment_terms),
		"ageing_based_on": "Due Date",
		"range": "30,60,90,120",
		"group_by_party": 0,
		"ignore_accounts": 0,
	}
	data = ReceivablePayableReport(filters).run(dict(AR_ARGS[side]))[1]
	return [{name: row.get(name) for name in AR_FIELDS} for row in data if row.get("voucher_no")]


def _money(value, precision: int) -> Decimal:
	"""A report float or an index Decimal at the site precision, half up (the report rounds with `flt`)."""
	return Decimal(str(0 if value is None else value)).quantize(
		Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP
	)


def _totals_ar(rows: list[dict], precision: int) -> dict:
	"""{(voucher_type, voucher_no, account, party): (company, account currency)} of the terms OFF report."""
	totals = defaultdict(lambda: [Decimal(0), Decimal(0)])
	for row in rows:
		total = totals[(row["voucher_type"], row["voucher_no"], row["party_account"], row["party"])]
		total[0] += _money(row["outstanding"], precision)
		total[1] += _money(row["outstanding_in_account_currency"], precision)
	return {key: tuple(value) for key, value in totals.items()}


def _totals_index(items: list[dict], precision: int) -> dict:
	"""The same keys, summed over every kind of row of a voucher: terms, dues, adjustments, the breach row."""
	totals = defaultdict(lambda: [Decimal(0), Decimal(0)])
	for item in items:
		total = totals[(item["voucher_type"], item["voucher_no"], item["account"], item["party"])]
		total[0] += item["open_company"]
		total[1] += item["open_account"]
	return {key: tuple(_money(amount, precision) for amount in value) for key, value in totals.items()}


def _diff_totals(ar: dict, index: dict, members: set, position: int) -> list[dict]:
	"""Differences of the amount at `position` (0 company, 1 account currency) for the built vouchers only."""
	zero = (Decimal(0), Decimal(0))
	found = []
	for key in sorted(set(ar) | set(index)):
		if key[:2] not in members:
			continue
		reported, indexed = ar.get(key, zero)[position], index.get(key, zero)[position]
		if reported != indexed:
			kind = "only_ar" if key not in index else "only_index" if key not in ar else "amount"
			found.append({"key": key, "kind": kind, "ar": reported, "index": indexed})
	return found


def _term_day(value, voucher_type: str) -> str:
	"""The due day of a term. The report gives a non-invoice voucher no due date (the index uses its posting date)."""
	return str(getdate(value)) if value and voucher_type in INVOICE_DOCTYPE.values() else ""


def _term_totals_ar(rows: list[dict], precision: int) -> dict:
	"""{(voucher_type, voucher_no, account, party, due date): open} of the terms ON rows that are open (> 0)."""
	totals = defaultdict(Decimal)
	for row in rows:
		amount = _money(row["outstanding"], precision)
		if amount > 0:
			totals[
				(
					row["voucher_type"],
					row["voucher_no"],
					row["party_account"],
					row["party"],
					_term_day(row["due_date"], row["voucher_type"]),
				)
			] += amount
	return dict(totals)


def _term_totals_index(items: list[dict], precision: int) -> dict:
	"""The same keys from the open rows of the index (> 0).

	An invoice counts its term and due rows; its adjustments and breach rows stay out. The report shows a
	non-invoice voucher as one row, so every positive row of such a voucher counts, an exchange adjustment too.
	"""
	totals = defaultdict(Decimal)
	for item in items:
		amount = _money(item["open_company"], precision)
		counted = item["kind"] in TERM_KINDS or item["voucher_type"] not in INVOICE_DOCTYPE.values()
		if counted and item["kind"] != "breach" and amount > 0:
			totals[
				(
					item["voucher_type"],
					item["voucher_no"],
					item["account"],
					item["party"],
					_term_day(item["due_date"], item["voucher_type"]),
				)
			] += amount
	return dict(totals)


def _diff_terms(ar: dict, index: dict, members: set) -> list[dict]:
	found = []
	for key in sorted(set(ar) | set(index)):
		if key[:2] not in members:
			continue
		reported, indexed = ar.get(key, Decimal(0)), index.get(key, Decimal(0))
		if reported != indexed:
			kind = "only_ar" if key not in index else "only_index" if key not in ar else "amount"
			found.append({"key": key, "kind": kind, "ar": reported, "index": indexed})
	return found


# ---- divergence classes ---------------------------------------------------------------------------------------


def _hints(header, terms, precision: int, own_settlement: bool = False) -> list[str]:
	"""What the invoice shows that can explain a per-term difference (heuristic; the owner reads the list at R2)."""
	if header is None:
		return ["not_an_invoice"]
	hints = []
	write_off, advance = header.base_write_off_amount, header.total_advance
	if write_off:
		hints.append("write_off")
	if advance:
		hints.append("advance")
	if own_settlement:
		hints.append("own_settlement")
	if terms:
		total = (
			header.base_rounded_total
			if header.base_rounding_adjustment and header.base_rounded_total
			else header.base_grand_total
		)
		residual = total - write_off - advance - sum((term.base_payment_amount for term in terms), Decimal(0))
		if abs(residual) >= Decimal(1).scaleb(-precision):
			hints.append("basis_residual")
	else:
		hints.append("no_schedule")
	if header.is_return:
		hints.append("return")
	return hints


def _divergence_class(hints: list[str]) -> str:
	"""`named` when a hint is one of the named classes of 4.3; else `unexplained`, and the line is red."""
	return "named" if set(hints) & set(NAMED_HINTS) else "unexplained"


def _voucher_hints(company: str, diffs: list[dict], precision: int) -> dict:
	"""{(voucher_type, voucher_no): hints} for the vouchers named in `diffs`."""
	wanted = {diff["key"][:2] for diff in diffs}
	hints = {}
	for doctype in INVOICE_DOCTYPE.values():
		names = sorted(name for voucher_type, name in wanted if voucher_type == doctype)
		headers = ledger_reads.invoice_headers(company, doctype, names) if names else {}
		schedules = ledger_reads.schedules(company, doctype, names) if names else {}
		ledger = ledger_reads.ple_for_invoices(company, _SIDE_OF[doctype], names) if names else {}
		for name in names:
			own = any(
				row.voucher_type == doctype and row.voucher_no == name and row.amount < 0
				for row in ledger.get(name, ())
			)
			hints[(doctype, name)] = _hints(headers.get(name), schedules.get(name, []), precision, own)
	for voucher_type, name in wanted:
		hints.setdefault((voucher_type, name), ["not_an_invoice"])
	return hints


# ---- the build ------------------------------------------------------------------------------------------------


@contextmanager
def _index_pointer_guard():
	"""Source 5 of the closure reads the Open Item table; a site that has none (the playground) has no pointer.

	No table is the same as an empty index: the read is replaced by an empty set while the guard is active.
	Yields whether the table is present.
	"""
	if frappe.db.table_exists(DOCTYPE_OPEN_ITEM):
		yield True
		return
	with patch.object(voucher_build, "_index_targets", lambda *args: set()):
		yield False


def _windows(company: str) -> tuple[dict, dict]:
	"""Per side, the window `choose_window` gives from the schedule lags of every month (T11 phase 1 shape)."""
	windows, details = {}, {}
	for side in SIDES:
		doctype = INVOICE_DOCTYPE[side]
		lags = Counter()
		for start, end in _months(company, doctype):
			for lag, terms in read_sql(_phase1_sql(doctype), _phase1_params(company, doctype, start, end)):
				lags[int(lag)] += int(terms)
		if lags:
			windows[side] = choose_window(lags)
		details[side] = {
			"window": list(windows[side]) if side in windows else None,
			"distinct_lags": len(lags),
		}
	return windows, details


def _months(company: str, doctype: str) -> list[tuple[date, date]]:
	low, high = read_sql(
		f"SELECT MIN(posting_date), MAX(posting_date) FROM `tab{doctype}` WHERE company = %s AND docstatus = 1",
		(company,),
	)[0]
	if not low:
		return []
	months, start = [], getdate(low).replace(day=1)
	while start <= getdate(high):
		months.append((start, add_months(start, 1)))
		start = add_months(start, 1)
	return months


def _phase1_sql(doctype: str) -> str:
	return PHASE1.format(doctype=doctype, internal=INTERNAL_FLAG[doctype])


def _phase1_params(company: str, doctype: str, start: date, end: date) -> dict:
	return {"company": company, "doctype": doctype, "start": start, "end": end}


def _build_all(company: str, keys: list, windows: dict) -> dict:
	"""Close the keys and build every batch in memory; no write. `voucher_build` is called as the writer will."""
	pending, built_keys, by_voucher = list(keys), set(), {}
	breaches, outliers, outlier_keys, batch_seconds = {}, 0, 0, []
	truncated = False
	while pending:
		if len(built_keys) >= EXACT_BUILD_CAP:
			truncated = True
			break
		started = time.perf_counter()
		closed = voucher_build.closure(company, EXACT_BUILD_VERSION, pending)
		result = voucher_build.build(company, EXACT_BUILD_VERSION, closed.batch, windows)
		batch_seconds.append(round(time.perf_counter() - started, 4))
		for key in result.voucher_keys:
			by_voucher[key] = []
		for item in result.items:
			by_voucher[(item["voucher_type"], item["voucher_no"])].append(item)
		built_keys.update(result.voucher_keys)
		breaches.update(dict(result.breaches))
		outliers += len(result.outliers)
		outlier_keys += len(result.outlier_keys)
		pending = [key for key in closed.overflow if key not in built_keys]
	return {
		"keys": built_keys,
		"items": [item for items in by_voucher.values() for item in items],
		"breaches": breaches,
		"outlier_rows": outliers,
		"outlier_invoices": outlier_keys,
		"batch_seconds": batch_seconds,
		"truncated": truncated,
		"peak_rss_mb": peak_rss_mb(),
	}


# ---- the checks -----------------------------------------------------------------------------------------------


def _mismatch_detail(company: str, diffs: list[dict], hints: dict | None = None) -> dict:
	listed = []
	for diff in diffs[:MISMATCH_ROWS]:
		voucher_type, voucher_no = diff["key"][:2]
		entry = {
			"voucher": digest(company, voucher_type, voucher_no),
			"voucher_type": voucher_type,
			"kind": diff["kind"],
			"ar": str(diff["ar"]),
			"index": str(diff["index"]),
		}
		if hints is not None:
			entry["hints"] = hints[(voucher_type, voucher_no)]
			entry["class"] = _divergence_class(entry["hints"])
		listed.append(entry)
	return {"total": len(diffs), "listed": len(listed), "mismatches": listed}


def _side_checks(company, side, ar, built, members, precision) -> list:
	"""Per voucher (company and account currency, terms OFF) and per term (terms ON) for one side."""
	name = side.lower()
	items = [item for item in built["items"] if item["side"] == side]
	ar_off, index_off = _totals_ar(ar["off"], precision), _totals_index(items, precision)
	out = []
	for position, label, suffix in ((0, "company currency", "company"), (1, "account currency", "account")):
		diffs = _diff_totals(ar_off, index_off, members, position)
		kinds = ", ".join(sorted({diff["kind"] for diff in diffs}))
		check = (
			_check(
				f"exact_voucher_{suffix}_{name}", "PASS", f"{side} per voucher, {label}: equal to the report"
			)
			if not diffs
			else _check(
				f"exact_voucher_{suffix}_{name}",
				"FAIL",
				f"{side} per voucher, {label}: differs from the report ({kinds})",
			)
		)
		out.append((check, _mismatch_detail(company, diffs)))
	diffs = _diff_terms(_term_totals_ar(ar["on"], precision), _term_totals_index(items, precision), members)
	hints = _voucher_hints(company, diffs, precision)
	classes = {_divergence_class(hints[diff["key"][:2]]) for diff in diffs}
	term_id = f"exact_term_{name}"
	if not diffs:
		check = _check(term_id, "PASS", f"{side} per term: equal to the report")
	elif "unexplained" in classes:
		check = _check(term_id, "FAIL", f"{side} per term: unexplained differences, classes in the out file")
	else:
		check = _check(
			term_id, "INFO", f"{side} per term: differences only in named classes, the owner reviews them"
		)
	out.append((check, _mismatch_detail(company, diffs, hints)))
	return out


def _sample_check(side, universe, opened, picked, ar, built, members) -> tuple[dict, dict]:
	compared = {
		key[:2]
		for key in {
			**_totals_ar(ar["off"], 2),
			**_totals_index([i for i in built["items"] if i["side"] == side], 2),
		}
	} & members
	detail = {
		"universe": len(universe),
		"open_in_report": len(opened),
		"sampled": len(picked),
		"sampled_open": len(set(picked) & opened),
		"built_vouchers": len(built["keys"]),
		"closure_truncated": built["truncated"],
		"compared_vouchers": len(compared),
		"ar_rows_off": len(ar["off"]),
		"ar_rows_on": len(ar["on"]),
	}
	note = (
		f"{side} sample of open and closed vouchers; the closure was cut at the build cap"
		if built["truncated"]
		else f"{side} sample of open and closed vouchers; the closure was complete"
	)
	return _check(f"exact_sample_{side.lower()}", "INFO", note), detail


def _build_shape_check(built: dict, windows: dict) -> tuple[dict, dict]:
	"""Shape of S4 on the sample: batches, time, memory, breach and outlier rows. Speed is not judged here."""
	seconds = sum(built["batch_seconds"])
	detail = {
		"batches": len(built["batch_seconds"]),
		"vouchers": len(built["keys"]),
		"batch_seconds": built["batch_seconds"],
		"vouchers_per_second": round(len(built["keys"]) / seconds, 1) if seconds else None,
		"peak_rss_mb": built["peak_rss_mb"],
		"breach_vouchers": len(built["breaches"]),
		"breach_reasons": dict(Counter(built["breaches"].values())),
		"outlier_rows": built["outlier_rows"],
		"outlier_invoices": built["outlier_invoices"],
		"sides_with_a_window": sorted(windows),
	}
	note = f"voucher build in memory ran to its end (S4 shape, {NOT_PROVEN})"
	if built["breaches"]:
		note += "; some vouchers fell back to a breach row"
	return _check("exact_build_shape", "INFO", note), detail


def _phase1_check(company: str, side: str) -> tuple[dict, dict | None]:
	"""EXPLAIN of the phase-1 read on the newest posting-date month of the side."""
	check_id, doctype = f"exact_phase1_{side.lower()}", INVOICE_DOCTYPE[side]
	months = _months(company, doctype)
	if not months:
		return _check(check_id, "SKIPPED", f"the company has no {doctype}"), None
	start, end = months[-1]
	report = statement_report(_phase1_sql(doctype), _phase1_params(company, doctype, start, end))
	title = f"phase-1 read, {side}, newest month ({NOT_PROVEN})"
	return _index_check(check_id, title, report, allow_small=doctype, grouped=True), report


def _reconcile_chunk_check(company: str) -> tuple[dict, dict | None]:
	"""EXPLAIN of the real `party_balances` statement for one chunk of parties (S7 shape)."""
	sample = _party_sample(company, "creation")
	if not sample["party_chunk"]:
		return _check("exact_reconcile_chunk", "SKIPPED", "the company has no party row"), None
	party_keys = [(sample["party_type"], party) for party in sample["party_chunk"]]
	captured = []
	real = frappe.db.sql

	def spy(query, *args, **kwargs):
		if str(query).lstrip().upper().startswith("SELECT") and "GROUP BY" in str(query).upper():
			captured.append((query, args[0] if args else kwargs.get("values")))
		return real(query, *args, **kwargs)

	with patch.object(frappe.db, "sql", spy):
		ledger_reads.party_balances(company, party_keys)
	params = {"company": company, "parties": tuple(sample["party_chunk"]), "party_type": sample["party_type"]}
	rows_of_chunk = _scalar(
		f"SELECT COUNT(*) FROM {PLE} WHERE company = %(company)s AND party_type = %(party_type)s AND party IN %(parties)s",
		params,
	)
	sql, values = captured[0]
	report = statement_report(sql, values)
	report["rows_of_chunk"] = rows_of_chunk
	title = f"reconcile party chunk, party_balances ({NOT_PROVEN})"
	return _index_check(
		"exact_reconcile_chunk", title, report, bound=int(rows_of_chunk * 1.1) + 10, grouped=True
	), report
