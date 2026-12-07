"""Ready calculations (M-125, step library design 1e and 6c): a short fixed list that Aerele
writes and reviews. A routine uses one by name in a ``code.method`` step and sets only its
number settings. Nobody on a site writes code, not a person and not the builder. A new
calculation is an Aerele release.

Each calculation reads and computes. It never writes. A routine step names it like this::

    {"step": "code.method", "out": "lines",
     "params": {"method": "round_up_to_pack", "input_from": "short",
                "inputs": {"qty": "shortfall"},     calculation input <- key of each item
                "settings": {"pack_size": 5},       numbers only
                "keep": "order_qty"}}               the key the answer goes in

``per_item`` calculations answer once per item: the item comes back with the answer under
``keep`` (an item the calculation cannot answer goes to the run's exceptions). The others
answer over all the items at once (``total_per``). ``returns`` is what the answer is:
``number``, ``rows`` or ``records_of <DocType>`` (a lookup: the answer names a record the
routine read, so a write may link to it).

Numbers are computed with ``Decimal`` so a pack size never rounds one pack too many.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_CEILING, Decimal, InvalidOperation

import frappe
from frappe import _


class Unanswerable(Exception):
	"""This item cannot be answered: one plain sentence for the run's exceptions."""


@dataclass(frozen=True)
class Calculation:
	name: str
	sentence: str
	inputs: tuple[str, ...]
	# ``{setting: {"above": number, "default": number}}``: a setting must be more than ``above``.
	settings: dict = field(default_factory=dict)
	per_item: bool = True
	returns: str = "number"
	tools: tuple[str, ...] = ()
	example: str = ""
	# A lookup that may read text from outside (the run's context, or a think step that checks every
	# value against it): exact or unique match only, read as the run person (routine app steps
	# design 5). The only lookups for which ``step_registry`` relaxes the think-fed refusal.
	from_text: bool = False


# The calculations


def round_up_to_pack(qty, pack_size) -> int | float:
	"""``qty`` rounded up to a whole number of packs. 12 with packs of 5 is 15; 0 or less is 0."""
	qty, pack = number(qty, "qty"), _positive(pack_size, "pack_size")
	if qty <= 0:
		return 0
	packs = (qty / pack).to_integral_value(rounding=ROUND_CEILING)
	return plain_number(packs * pack)


def reorder_qty(level, stock, pack_size=1) -> int | float:
	"""How much to order: ``level`` minus ``stock``, rounded up to the pack size; 0 when the
	stock is at or above the level. Level 50, stock 12, packs of 5 is 40."""
	short = number(level, "level") - number(stock, "stock")
	if short <= 0:
		return 0
	return round_up_to_pack(short, pack_size)


def days_overdue(due_date, today=None) -> int:
	"""Whole days past ``due_date`` on the site's date; 0 when it is not due yet.
	Due 2026-12-01 on 2026-12-06 is 5."""
	try:
		due = frappe.utils.getdate(due_date) if due_date not in (None, "") else None
	except Exception:
		due = None
	if due is None:
		raise Unanswerable(_("{0} is not a date.").format("due_date"))
	now = frappe.utils.getdate(today or frappe.utils.today())
	return max((now - due).days, 0)


def percent_change(old, new) -> float:
	"""The change from ``old`` to ``new`` in percent, to 2 places. 80 to 100 is 25.0.
	No answer when ``old`` is 0."""
	before, after = number(old, "old"), number(new, "new")
	if before == 0:
		raise Unanswerable(_("The change from 0 has no percent."))
	return float(((after - before) / abs(before) * 100).quantize(Decimal("0.01")))


def total_per(items: list, key: str, value: str, keep: str) -> list[dict]:
	"""The sum of ``value`` per ``key`` over all the items, in the order each key first
	appears: ``[{key: k, keep: total}]``. An item without a number is left out."""
	totals: dict = {}
	for item in items:
		if not isinstance(item, dict) or item.get(key) in (None, ""):
			continue
		try:
			amount = number(item.get(value), value)
		except Unanswerable:
			continue
		totals[item[key]] = totals.get(item[key], Decimal(0)) + amount
	return [{key: k, keep: plain_number(v)} for k, v in totals.items()]


CALCULATIONS: dict[str, Calculation] = {
	c.name: c
	for c in (
		Calculation(
			"reorder_qty",
			"How much to order: the reorder level minus the stock, rounded up to the pack size.",
			("level", "stock"),
			{"pack_size": {"above": 0, "default": 1}},
			example="Level 50, stock 12, packs of 5: order 40.",
		),
		Calculation(
			"round_up_to_pack",
			"A quantity rounded up to whole packs.",
			("qty",),
			{"pack_size": {"above": 0}},
			example="12 with packs of 5: 15.",
		),
		Calculation(
			"total_per",
			"The total of a number per key, for example the amount due per customer.",
			("key", "value"),
			per_item=False,
			returns="rows",
			example="Invoices of 100 and 50 for Asha and 30 for Ravi: Asha 150, Ravi 30.",
		),
		Calculation(
			"days_overdue",
			"How many days past its due date each item is.",
			("due_date",),
			example="Due 2026-12-01, today 2026-12-06: 5 days.",
		),
		Calculation(
			"percent_change",
			"The change from one number to another, in percent.",
			("old", "new"),
			example="From 80 to 100: 25.0.",
		),
		Calculation(
			"match_customer",
			"The one Customer a text names: an email address that is one Customer's email, or a "
			"name that is exactly one Customer's name. No match, or two, sets the item aside.",
			("text",),
			returns="records_of Customer",
			tools=("get_list",),
			from_text=True,
			example="Text orders@acme.example: the Customer with that email, if exactly one has it.",
		),
		Calculation(
			"match_supplier",
			"The one Supplier a text names: an email address that is one Supplier's email, or a "
			"name that is exactly one Supplier's name. No match, or two, sets the item aside.",
			("text",),
			returns="records_of Supplier",
			tools=("get_list",),
			from_text=True,
			example="Text Acme Traders: the Supplier named Acme Traders, if exactly one is.",
		),
		Calculation(
			"match_rows_to_items",
			"The Item each line of a list names, by its code or exactly its name. Every line must "
			"match exactly one Item, or the whole item is set aside and names the line. Each line "
			"keeps its other values (a quantity) and gets the Item's code.",
			("lines",),
			returns="records_of Item",
			tools=("get_list",),
			from_text=True,
			example="Lines [{text: Blue Shirt M, qty: 3}]: [{item_code: TSHIRT-BLUE-M, qty: 3}].",
		),
		Calculation(
			"match_items_by_code",
			"The Item each item names by its code (for example a shop SKU).",
			("code",),
			returns="records_of Item",
			tools=("get_list",),
			example="SKU TSHIRT-RED-M: the Item TSHIRT-RED-M.",
		),
	)
}


def get(name) -> Calculation | None:
	return CALCULATIONS.get(name) if isinstance(name, str) else None


def describe() -> list[dict]:
	"""The list for the builder and the step card: name, sentence, inputs, settings, example."""
	return [
		{
			"name": c.name,
			"sentence": c.sentence,
			"inputs": list(c.inputs),
			"settings": {k: dict(v) for k, v in c.settings.items()},
			"returns": c.returns,
			"example": c.example,
		}
		for c in CALCULATIONS.values()
	]


def answer(name: str, values: dict, settings: dict):
	"""The answer of a per-item calculation for one item's ``values`` (input: value). Raises
	``Unanswerable`` with a plain sentence. Not for lookups (``match_items_by_code`` reads)."""
	fn = {
		"reorder_qty": reorder_qty,
		"round_up_to_pack": round_up_to_pack,
		"days_overdue": days_overdue,
		"percent_change": percent_change,
	}[name]
	return fn(**values, **settings)


# Numbers


# A number from data is bounded before any arithmetic: a text of more than MAX_TEXT characters, more
# than MAX_DIGITS_ABOVE digits before the point or an exponent beyond the cap is "not a number"
# (``1E5000`` or ``1E999999999`` would otherwise reach ``int()``, which hangs or raises).
MAX_TEXT = 40
MAX_DIGITS_ABOVE = 15
MIN_EXPONENT = -30


def number(value, what: str) -> Decimal:
	"""``value`` as a Decimal: a number, or text that is a number ("1,200.50" too). Not a number:
	a boolean, an empty value, NaN, Infinity, a huge or tiny exponent, a very long text."""
	if isinstance(value, bool) or value is None:
		raise Unanswerable(_("{0} is not a number.").format(what))
	try:
		text = value.replace(",", "").strip() if isinstance(value, str) else str(value)
		if len(text) > MAX_TEXT:
			raise ValueError("too long")
		result = Decimal(text)
	except (InvalidOperation, ValueError):
		raise Unanswerable(_("{0} is not a number.").format(what)) from None
	if not result.is_finite():
		raise Unanswerable(_("{0} is not a number.").format(what))
	if not result:
		return Decimal(0)
	if result.adjusted() >= MAX_DIGITS_ABOVE or result.adjusted() < MIN_EXPONENT:
		raise Unanswerable(_("{0} is not a number.").format(what))
	return result


def _positive(value, what: str) -> Decimal:
	result = number(value, what)
	if result <= 0:
		raise Unanswerable(_("{0} must be more than 0.").format(what))
	return result


def plain_number(value: Decimal) -> int | float:
	"""A whole number as an int, else a float. A huge one is a float: ``int()`` of ``1E999999999``
	would run for minutes (``number`` already refuses such a value from data)."""
	if value.is_finite() and value.adjusted() >= MAX_DIGITS_ABOVE * 2:
		return float(value)
	return int(value) if value == value.to_integral_value() else float(value)
