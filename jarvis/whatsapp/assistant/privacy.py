"""What a chat from WhatsApp never shows: phone numbers, bank and identity numbers, and pay.

The answer is also on the business phone and with Meta, whatever the user may see in Jarvis.
Two layers. While a tool runs for such a chat, the guard that hides credentials from every read
tool hides these fields and records too. And ``mask`` runs on the text that leaves, because an
address, a comment or a file can hold a number that no field rule knows.
"""

import functools
import re

import frappe
from frappe.utils import cstr

HIDDEN = "[hidden on WhatsApp]"
REFUSED = (
	"{0}: phone numbers, bank and identity numbers and pay are hidden in a chat from WhatsApp. "
	"Tell the user to open Jarvis for them. Read the rest without them."
)
_FLAG = "jarvis_whatsapp_private"
_PAY_MODULE = "Payroll"
_NO_VALUE = frozenset({"Check", "Link", "Dynamic Link", "Select", "Table", "Table MultiSelect", "Button"})
# Account.account_number is a ledger code, so a bare "account_number" is not one of these.
_FIELD = re.compile(
	r"(?:^|_)(?:mobile|phone|telephone|cell_number|fax|whatsapp_(?:no|number|user)|iban|ifsc|swift|micr"
	r"|aadhaar|aadhar|passport_(?:no|number)|provident_fund_account|uan|pan_number|ctc"
	r"|(?:ac|acc|account|card)_no|(?:bank|party)_account_number)(?:_|$)|^(?:from|to)_number$"
)
_MONEY = r"(?<![₹$€£])(?<![₹$€£] )(?<!Rs )(?<!Rs\. )(?<!Rs\.)(?<!INR )(?<!INR)"
_START = _MONEY + r"(?<![\w./,-])"
_END = r"(?![\w/-])(?![.,]\d)"
_NUMBERS = re.compile(
	"|".join(
		(
			r"(?<![\w+])\+\d(?:[ ().-]{0,2}\d){7,14}(?!\d)",  # +91 98765 43210
			_START + r"(?:0|91[ -]?)?[6-9]\d{4}[ -]\d{5}" + _END,  # 98765 43210
			_START + r"\d{4}(?:[ -]\d{4}){2,4}" + _END,  # a card, or an identity number
			_START + r"\d{9,18}" + _END,  # a phone or bank account written as one number
			r"(?<!\w)[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?(?!\w)(?<=\d)",  # IBAN
		)
	)
)


def for_chat(run):
	"""Decorates the one entry point of every tool call."""

	@functools.wraps(run)
	def inner(tool, raw_args, *, conversation=None):
		from jarvis.whatsapp.assistant.chat import is_assistant_chat

		if not is_assistant_chat(conversation):
			return run(tool, raw_args, conversation=conversation)
		before = is_on()
		setattr(frappe.local, _FLAG, True)
		try:
			return run(tool, raw_args, conversation=conversation)
		finally:
			setattr(frappe.local, _FLAG, before)

	return inner


def is_on() -> bool:
	return bool(getattr(frappe.local, _FLAG, False))


def hides_doctype(doctype: str) -> bool:
	return is_on() and _module("DocType", doctype.strip()) == _PAY_MODULE


def hidden_fields(meta) -> set[str]:
	if not is_on():
		return set()
	return {
		df.fieldname
		for df in getattr(meta, "fields", None) or ()
		if df.fieldname and _is_private(df.fieldname, df.fieldtype, df.options)
	}


def for_report(run):
	"""Decorates the one place that runs a report: a pay report is refused, and the cells of a
	private column are emptied."""

	@functools.wraps(run)
	def inner(report_name, *args, **kwargs):
		if not is_on():
			return run(report_name, *args, **kwargs)
		_refuse_pay_report(report_name)
		return _without_private_cells(run(report_name, *args, **kwargs))

	return inner


def mask(text: str) -> str:
	"""``text`` without anything that looks like a phone, bank or identity number."""
	return _NUMBERS.sub(HIDDEN, text or "")


def _is_private(fieldname: str, fieldtype: str | None, options: str | None = None) -> bool:
	if fieldtype == "Phone" or options == "Phone":
		return True
	return fieldtype not in _NO_VALUE and bool(_FIELD.search(fieldname.casefold()))


def _module(doctype: str, name: str) -> str | None:
	return frappe.db.get_value(doctype, name, "module", cache=True) if name else None


def _refuse_pay_report(report_name) -> None:
	from jarvis.exceptions import PermissionDeniedError

	about = frappe.db.get_value("Report", cstr(report_name), "ref_doctype")
	if _PAY_MODULE in (_module("Report", cstr(report_name)), _module("DocType", cstr(about))):
		raise PermissionDeniedError(REFUSED.format(report_name))


def _without_private_cells(data):
	columns = data.get("columns") if isinstance(data, dict) else None
	private = [(i, _column_name(c)) for i, c in enumerate(columns or []) if _private_column(c)]
	if not private:
		return data
	rows = data.get("result") or []
	return {**data, "result": [_emptied(row, private) for row in rows]}


def _emptied(row, private: list):
	if isinstance(row, dict):
		return {**row, **{name: None for _, name in private if name in row}}
	if isinstance(row, list | tuple):
		hidden = {i for i, _ in private}
		return [None if i in hidden else cell for i, cell in enumerate(row)]
	return row


def _private_column(column) -> bool:
	name = _column_name(column)
	if isinstance(column, dict):
		label = frappe.scrub(cstr(column.get("label")))
		kind, options = column.get("fieldtype"), column.get("options")
		return _is_private(name, kind, options) or _is_private(label, kind, options)
	return _is_private(name, None)


def _column_name(column) -> str:
	"""A column is a dict, or Frappe's old "Label:Type/Options:Width" text."""
	if isinstance(column, dict):
		return cstr(column.get("fieldname") or frappe.scrub(cstr(column.get("label"))))
	return frappe.scrub(cstr(column).split(":")[0])
