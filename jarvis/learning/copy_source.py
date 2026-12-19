"""The past record a chat draft was copied from.

``get_creation_context`` shows the agent one past record (or the ERP's mapped
document). It is remembered per chat, user, doctype and party, so a draft value
can be told apart: copied from that record, or chosen by someone.
"""

from __future__ import annotations

import frappe
from frappe import _

# How long a remembered copy source still tells "copied" apart from "typed" for a
# draft that is still being worked on. Unrelated to draft_fills.MATCH_WINDOW_HOURS
# (that one bounds how a CONFIRMED card's fills get settled, long after this cache
# has already expired).
TTL_SECONDS = 6 * 3600

# Header fields that name the draft itself: equal values there are not "copied".
_IDENTITY = frozenset(
	"company customer customer_name supplier supplier_name party party_name quotation_to currency "
	"conversion_rate price_list_currency plc_conversion_rate posting_date transaction_date".split()
)
# What an item row is matched on, then its own identity.
_ROW_MATCH = ("item_code", "activity_type")
_ROW_IDENTITY = frozenset((*_ROW_MATCH, "item_name", "description", "qty", "idx", "doctype"))


class CopySource:
	def __init__(self, name: str, values: dict, mapped: bool):
		self.name = name
		self.values = values
		# True: the ERP's own mapper built these, so they are never replaced.
		self.mapped = mapped

	@classmethod
	def load(cls, conversation: str | None, user: str, doctype: str, values: dict) -> CopySource | None:
		if not conversation:
			return None
		data = frappe.cache().get_value(_key(conversation, user, doctype, values))
		return cls(**data) if data else None

	def has(self, draft: dict, key: str, value) -> bool:
		"""Does this record hold ``value`` at ``key``? An item row is matched on
		its item, never on its position."""
		parts = key.split(".")
		if len(parts) != 3:
			return _same(self.values.get(key), value)
		table, idx, field = parts
		rows = draft.get(table) or []
		row = rows[int(idx)] if int(idx) < len(rows) else None
		return any(_same(r.get(field), value) for r in self._rows_for(table, row))

	def due_dates(self) -> set:
		rows = [self.values, *(self.values.get("payment_schedule") or [])]
		return {str(r["due_date"]) for r in rows if r.get("due_date")}

	def copied(self, doctype: str, draft: dict) -> list[tuple[str, str, object]]:
		"""``(key, label, value)`` for every draft value this record also holds."""
		meta = frappe.get_meta(doctype)
		out = []
		for field, value in draft.items():
			df = meta.get_field(field)
			if not df:
				continue
			if isinstance(value, list):
				out.extend(self._copied_rows(draft, df, value))
			elif field not in _IDENTITY and value not in (None, "", 0) and self.has(draft, field, value):
				out.append((field, _(df.label or field), value))
		return out

	def _copied_rows(self, draft: dict, table_df, rows: list) -> list[tuple[str, str, object]]:
		meta = frappe.get_meta(table_df.options)
		out = []
		for idx, row in enumerate(rows):
			for field, value in (row if isinstance(row, dict) else {}).items():
				df = meta.get_field(field)
				key = f"{table_df.fieldname}.{idx}.{field}"
				if not df or field in _ROW_IDENTITY or value in (None, "", 0):
					continue
				if self.has(draft, key, value):
					out.append((key, _("{0} (row {1})").format(_(df.label or field), idx + 1), value))
		return out

	def _rows_for(self, table: str, row: dict | None) -> list[dict]:
		match = next((f for f in _ROW_MATCH if row and row.get(f)), None)
		if not match:
			return []
		return [r for r in self.values.get(table) or [] if r.get(match) == row[match]]


def remember(conversation: str | None, result: dict, user: str | None = None) -> None:
	"""Keep what a ``get_creation_context`` call showed. Never raises."""
	try:
		data = result.get("data") if result.get("ok") else None
		if not conversation or not isinstance(data, dict):
			return
		if data.get("mapped"):
			source = {"name": data["mapped_from"]["source_name"], "values": data["mapped"], "mapped": True}
		elif data.get("example") and data.get("similar"):
			source = {"name": data["similar"][0]["name"], "values": data["example"], "mapped": False}
		else:
			return
		key = _key(conversation, user or frappe.session.user, data["doctype"], source["values"])
		frappe.cache().set_value(key, source, expires_in_sec=TTL_SECONDS)
	except Exception:
		frappe.log_error(title="draft fills: remember source failed", message=frappe.get_traceback())


def _key(conversation: str, user: str, doctype: str, values: dict) -> str:
	from jarvis.learning.draft_fills import PARTY

	_party_doctype, party_field = PARTY.get(doctype, (None, None))
	party = (values.get(party_field) if party_field else None) or ""
	return f"jarvis:copy_source:{conversation}:{user}:{doctype}:{party}"


def _same(a, b) -> bool:
	if a in (None, "") or b in (None, ""):
		return False
	if isinstance(a, (int, float)) or isinstance(b, (int, float)):
		try:
			return abs(float(a) - float(b)) < 0.005
		except (TypeError, ValueError):
			return False
	return str(a) == str(b)
