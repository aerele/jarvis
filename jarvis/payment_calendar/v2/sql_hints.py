"""Resolve index hints from the schema of the current site."""

import frappe

from jarvis.payment_calendar.open_index import metrics

_HINTS: dict[tuple[str, str, str], str] = {}


def index_for(company: str, doctype: str, column: str) -> str:
	"""Find the index by column. Cache its hint or the fallback for this site."""
	key = (frappe.local.site, doctype, column)
	if key not in _HINTS:
		index = frappe.db.get_column_index(f"tab{doctype}", column)
		if index:
			name = index["Key_name"].replace("`", "``")
			_HINTS[key] = f" FORCE INDEX (`{name}`) "
		else:
			frappe.logger("payment_calendar").warning("Missing index on %s.%s", doctype, column)
			metrics.queue_alert("index_missing", company, f"doctype={doctype} column={column}")
			_HINTS[key] = " "
	return _HINTS[key]


def clear() -> None:
	"""Clear the process cache for tests."""
	_HINTS.clear()
