"""Read-only compare of two builds of one company's open-item index (Fix B, Task 7).

`snapshot(company, build_version)` reads the rows of one build into frozensets of tuples; `diff(a, b)` says what
differs. Both are meant for the superset suite and for the equality harness: they write nothing.

A snapshot holds the business columns only. It never holds `name`, `build_version`, `creation` or `modified`,
because the name embeds the build and the times differ between two builds of the same ledger (C2-TST-5). So two
builds that write the same rows give equal snapshots. Money is read as text and kept as `Decimal` (G-7); a float
never enters a key.

Keys of a snapshot:

- `item`: one tuple per Open Item row, the columns of `ITEM_COLUMNS`;
- `day`: one tuple per Open Day row, the columns of `DAY_COLUMNS`;
- `outlier`: one tuple per Outlier Term row, the columns of `OUTLIER_COLUMNS`;
- `row_hash`: one `(voucher_type, voucher_no, row_hash)` tuple per Open Item row, so a changed hash shows up
  on its own even when the columns beside it agree.

Every read filters `company` and `build_version`.
"""

from decimal import Decimal

import frappe
from pypika.functions import Cast

from jarvis.payment_calendar.open_index.constants import (
	DOCTYPE_OPEN_DAY,
	DOCTYPE_OPEN_ITEM,
	DOCTYPE_OUTLIER,
)

ITEM_COLUMNS = (
	"side",
	"voucher_type",
	"voucher_no",
	"account",
	"party_type",
	"party",
	"term_idx",
	"due_date",
	"posting_date",
	"kind",
	"adjustment_kind",
	"amount_company",
	"open_company",
	"open_account",
	"account_currency",
	"amount_account",
	"is_opening",
	"return_against",
	"row_hash",
)
DAY_COLUMNS = ("side", "date_basis", "day", "kind", "open_company", "item_count", "voucher_count")
OUTLIER_COLUMNS = ("side", "invoice", "term_idx", "due_date", "posting_date")

_MONEY = frozenset({"amount_company", "open_company", "open_account", "amount_account"})
_DAY_MONEY = frozenset({"open_company"})
_PARTS = ("item", "day", "outlier", "row_hash")


def snapshot(company: str, build_version: int) -> dict[str, frozenset]:
	"""The rows of one build of `company`, business columns only (see the module doc for the keys)."""
	items = _rows(DOCTYPE_OPEN_ITEM, ITEM_COLUMNS, _MONEY, company, build_version)
	at = {name: index for index, name in enumerate(ITEM_COLUMNS)}
	return {
		"item": items,
		"day": _rows(DOCTYPE_OPEN_DAY, DAY_COLUMNS, _DAY_MONEY, company, build_version),
		"outlier": _rows(DOCTYPE_OUTLIER, OUTLIER_COLUMNS, frozenset(), company, build_version),
		"row_hash": frozenset(
			(row[at["voucher_type"]], row[at["voucher_no"]], row[at["row_hash"]]) for row in items
		),
	}


def diff(a: dict, b: dict) -> dict[str, tuple[frozenset, frozenset]]:
	"""Per key that differs: `(rows only in a, rows only in b)`. An empty dict means the two builds are equal."""
	found = {}
	for part in _PARTS:
		only_a, only_b = (
			a.get(part, frozenset()) - b.get(part, frozenset()),
			b.get(part, frozenset()) - a.get(part, frozenset()),
		)
		if only_a or only_b:
			found[part] = (only_a, only_b)
	return found


def item_vouchers(snap: dict) -> set[tuple[str, str]]:
	"""The `(voucher_type, voucher_no)` of every Open Item row of a snapshot."""
	at = {name: index for index, name in enumerate(ITEM_COLUMNS)}
	return {(row[at["voucher_type"]], row[at["voucher_no"]]) for row in snap["item"]}


def _rows(doctype: str, columns: tuple, money: frozenset, company: str, build_version: int) -> frozenset:
	table = frappe.qb.DocType(doctype)
	# Money is read as CHAR: the database layer gives a DECIMAL column back as a float.
	fields = [Cast(table[name], "char") if name in money else table[name] for name in columns]
	rows = (
		frappe.qb.from_(table)
		.select(*fields)
		.where(table.company == company)
		.where(table.build_version == build_version)
		.run()
	)
	return frozenset(
		tuple(_value(name, value, money) for name, value in zip(columns, row, strict=True)) for row in rows
	)


def _value(name: str, value, money: frozenset):
	return Decimal(value) if name in money and value is not None else value
