"""Snapshot / restore raw ``tabSingles`` rows for tests.

Several Jarvis switches read an ABSENT row as ON (the NULL=ON idiom), but
``get_single_value`` returns 0 for an absent Check and ``set_single_value(None)``
stores a row that reads as OFF. Restoring through those APIs would therefore
turn a feature off on the site the tests ran on. These helpers record whether
each row existed and put it back exactly, deleting rows that were absent.
"""

from __future__ import annotations

import frappe


def snapshot(doctype: str, fields) -> dict:
	rows = frappe.db.sql(
		"select field, value from tabSingles where doctype=%s and field in %s",
		(doctype, tuple(fields)),
	)
	present = {f: v for f, v in rows}
	return {f: (f in present, present.get(f)) for f in fields}


def restore(doctype: str, snap: dict) -> None:
	for field, (existed, value) in snap.items():
		frappe.db.sql("delete from tabSingles where doctype=%s and field=%s", (doctype, field))
		if existed:
			frappe.db.sql(
				"insert into tabSingles (doctype, field, value) values (%s, %s, %s)", (doctype, field, value)
			)
	frappe.clear_document_cache(doctype, doctype)
