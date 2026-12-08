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
``keep`` (an item the calculation cannot answer goes to the run's exceptions; ``join_rows`` gives
back only the items that do not match). The others answer over all the items at once and make new
rows (``total_per``, ``group_sum``, ``ageing_buckets``). ``returns`` is what the answer is:
``number``, ``rows`` or ``records_of <DocType>`` (a lookup: the answer names a record the
routine read, so a write may link to it).

Numbers are computed with ``Decimal`` so a pack size never rounds one pack too many.
"""

from __future__ import annotations

import itertools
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
	# Inputs that name a key of the items of the step's ``join_from`` (``join_rows``), not of
	# ``input_from``.
	other_inputs: tuple[str, ...] = ()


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


def group_sum(items: list, key: str, value: str, keep: str, top=0, by_count=0) -> tuple[list[dict], list]:
	"""Items grouped by ``key``: per group the sum of ``value`` (``keep``) and how many items it has
	(``<keep>_count``), largest first (by the count when ``by_count`` is above 0), ties by key, at
	most ``top`` groups (0 is all). Returns ``(rows, problems)``: ``problems`` are ``(index,
	sentence)`` of the items left out (no key, or no number when it sums)."""
	count_key = f"{keep}_count"
	totals: dict = {}
	counts: dict = {}
	problems = []
	counting = number(by_count, "by_count") > 0
	for i, item in enumerate(items):
		group = item.get(key) if isinstance(item, dict) else None
		if group in (None, "") or not isinstance(group, str | int | float):
			problems.append((i, _("The item has no {0}.").format(key)))
			continue
		try:
			amount = number(item.get(value), value)
		except Unanswerable as e:
			if not counting:
				problems.append((i, str(e)))
				continue
			amount = Decimal(0)
		totals[group] = totals.get(group, Decimal(0)) + amount
		counts[group] = counts.get(group, 0) + 1
	order = sorted(totals, key=lambda g: (-(counts[g] if counting else totals[g]), str(g)))
	limit = _whole(top, "top")
	if limit > 0:
		order = order[:limit]
	return [{key: g, keep: plain_number(totals[g]), count_key: counts[g]} for g in order], problems


# The four buckets of ``ageing_buckets``: fixed keys, whatever the edges (``bucket_1`` is 0 to
# ``edge_1`` days, ``bucket_4`` is more than ``edge_3`` days).
BUCKETS = ("bucket_1", "bucket_2", "bucket_3", "bucket_4")


def ageing_buckets(
	items: list, party: str, date: str, amount: str, keep: str, edge_1=30, edge_2=60, edge_3=90, today=None
) -> tuple[list[dict], list]:
	"""Per ``party``, the sum of ``amount`` in four buckets by the age of ``date`` in days on the
	site's date (a date in the future is 0 days old): ``bucket_1`` 0 to ``edge_1``, ``bucket_2`` to
	``edge_2``, ``bucket_3`` to ``edge_3``, ``bucket_4`` above; ``keep`` is the party's total. Rows
	in the order each party first appears. Returns ``(rows, problems)`` as ``group_sum``."""
	edges = [
		_whole(edge, name) for edge, name in ((edge_1, "edge_1"), (edge_2, "edge_2"), (edge_3, "edge_3"))
	]
	problem = edges_problem(edges)
	if problem:
		raise Unanswerable(problem)
	now = frappe.utils.getdate(today or frappe.utils.today())
	rows: dict = {}
	problems = []
	for i, item in enumerate(items):
		who = item.get(party) if isinstance(item, dict) else None
		if who in (None, "") or not isinstance(who, str | int | float):
			problems.append((i, _("The item has no {0}.").format(party)))
			continue
		try:
			try:
				age = days_overdue(item.get(date), now)
			except Unanswerable:
				raise Unanswerable(_("{0} is not a date.").format(date)) from None
			value = number(item.get(amount), amount)
		except Unanswerable as e:
			problems.append((i, str(e)))
			continue
		bucket = BUCKETS[sum(1 for edge in edges if age > edge)]
		row = rows.setdefault(who, {b: Decimal(0) for b in BUCKETS})
		row[bucket] += value
	return [
		{party: who, **{b: plain_number(v) for b, v in row.items()}, keep: plain_number(sum(row.values()))}
		for who, row in rows.items()
	], problems


def edges_problem(edges: list) -> str | None:
	"""Why the bucket edges cannot be used (each a whole number above 0, each above the one before)."""
	if any(e <= 0 for e in edges) or any(b <= a for a, b in itertools.pairwise(edges)):
		return _("The bucket edges must be whole days above 0, each more than the one before.")
	return None


def credit_over(outstanding, amount, limit) -> int | float:
	"""How much ``outstanding`` plus ``amount`` is above the credit ``limit``; 0 when it is not.
	A limit of 0 or less is no limit (as ERPNext), so the answer is 0. Owes 800, new 300,
	limit 1000: 100."""
	cap = number(limit or 0, "credit_limit")
	if cap <= 0:
		return 0
	new = number(amount, "amount")
	if new < 0:
		# A minus amount (from a mail or a web call) would push any customer under the limit.
		raise Unanswerable(_("The amount must be 0 or more."))
	over = number(outstanding or 0, "outstanding") + new - cap
	return plain_number(over) if over > 0 else 0


def credit_limit(own, group, group_bypass, company) -> Decimal:
	"""ERPNext's order (``erpnext.selling.doctype.customer.customer.get_credit_limit``): the
	customer's own limit for the company, else its Customer Group's unless the group bypasses the
	check, else the Company's. 0 is no limit."""
	for value, skip in ((own, False), (group, bool(group_bypass)), (company, False)):
		if skip or value in (None, ""):
			continue
		cap = number(value, "credit_limit")
		if cap:
			return cap
	return Decimal(0)


def join_compare(
	items: list, others: list, key: str, value: str, other_key: str, other_value: str, tolerance=0
) -> tuple[list[tuple[int, Decimal, int]], list]:
	"""The items of ``items`` that do not match ``others`` on the key: no other row has the same
	key, or the item's ``value`` and the sum of ``other_value`` of the others with that key differ
	by more than ``tolerance``. Returns ``(found, problems)``: ``found`` is ``(index, value minus
	the others' sum, how many others match)``; ``problems`` as ``group_sum``. An item whose key
	has another row with no number is a problem, never a match or a difference."""
	allowed = number(tolerance, "tolerance")
	sums: dict = {}
	counts: dict = {}
	bad: set = set()
	for row in others:
		got = _join_key(row.get(other_key) if isinstance(row, dict) else None)
		if got is None:
			continue
		counts[got] = counts.get(got, 0) + 1
		try:
			sums[got] = sums.get(got, Decimal(0)) + number(row.get(other_value), other_value)
		except Unanswerable:
			bad.add(got)
	found, problems = [], []
	for i, item in enumerate(items):
		got = _join_key(item.get(key) if isinstance(item, dict) else None)
		if got is None:
			problems.append((i, _("The item has no {0}.").format(key)))
			continue
		if got in bad:
			problems.append((i, _("A matching row has no number in {0}.").format(other_value)))
			continue
		try:
			mine = number(item.get(value), value)
		except Unanswerable as e:
			problems.append((i, str(e)))
			continue
		difference = mine - sums.get(got, Decimal(0))
		if not counts.get(got) or abs(difference) > allowed:
			found.append((i, difference, counts.get(got, 0)))
	return found, problems


def _join_key(value) -> str | None:
	if value in (None, "") or isinstance(value, bool) or not isinstance(value, str | int | float):
		return None
	return str(value).strip() or None


def _whole(value, what: str) -> int:
	result = number(value, what)
	if result != result.to_integral_value():
		raise Unanswerable(_("{0} must be a whole number.").format(what))
	return int(result)


def added_keys(name: str, inputs: dict, keep) -> set | None:
	"""The keys a calculation puts on each item it gives back: for a per-item one the answer
	(``keep``, and ``<keep>_matches`` for ``join_rows``); for one that makes new rows, every key of
	those rows. None when ``keep`` is not a text."""
	if not isinstance(keep, str):
		return None
	if name == "join_rows":
		return {keep, f"{keep}_matches"}
	if name == "group_sum":
		return {inputs.get("key"), keep, f"{keep}_count"} - {None}
	if name == "ageing_buckets":
		return {inputs.get("party"), keep, *BUCKETS} - {None}
	if name == "total_per":
		return {inputs.get("key"), keep} - {None}
	return {keep}


def clashes(name: str, inputs: dict, keep) -> bool:
	"""True when ``keep`` is also another key of the rows ``name`` makes: the party and the four
	buckets of ``ageing_buckets``, or the group key of ``group_sum`` and ``total_per``."""
	others = {
		"ageing_buckets": {inputs.get("party"), *BUCKETS},
		"group_sum": {inputs.get("key")},
		"total_per": {inputs.get("key")},
	}
	return keep in others.get(name, ())


def settings_problem(name: str, settings: dict) -> str | None:
	"""A plain sentence when the settings of ``name`` (with its defaults) cannot work together;
	checked at save, so a routine never meets it at run."""
	calc = get(name)
	if calc is None:
		return None
	full = {k: settings.get(k, rule.get("default")) for k, rule in calc.settings.items()}
	try:
		if name == "ageing_buckets":
			return edges_problem([_whole(full[k], k) for k in ("edge_1", "edge_2", "edge_3")])
		if name == "group_sum":
			_whole(full["top"], "top")
	except Unanswerable as e:
		return str(e)
	return None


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
		Calculation(
			"group_sum",
			"Items grouped by a key: the total of a number per group (keep) and the count "
			"(keep_count), largest first. top keeps that many groups (0 is all); by_count 1 sorts by "
			"the count.",
			("key", "value"),
			{"top": {"above": -1, "default": 0}, "by_count": {"above": -1, "default": 0}},
			per_item=False,
			returns="rows",
			example="Orders 100 and 50 for Asha, 30 for Ravi, top 1: Asha 150 (2 orders).",
		),
		Calculation(
			"ageing_buckets",
			"Per party, the amounts by the age of a date in days: bucket_1 0 to edge_1, bucket_2 to "
			"edge_2, bucket_3 to edge_3, bucket_4 above; keep is the total.",
			("party", "date", "amount"),
			{
				"edge_1": {"above": 0, "default": 30},
				"edge_2": {"above": 0, "default": 60},
				"edge_3": {"above": 0, "default": 90},
			},
			per_item=False,
			returns="rows",
			example="Asha owes 100 from 10 days ago and 50 from 95 days ago: bucket_1 100, bucket_4 50.",
		),
		Calculation(
			"credit_check",
			"How much a customer goes over their credit limit for the company with a new amount: the "
			"open amount of their submitted Sales Invoices plus the new amount, minus the limit. 0 is "
			"within the limit or no limit. It only marks the item.",
			("customer", "company", "amount"),
			tools=("get_list",),
			example="Owes 800, new order 300, limit 1000: 100 over.",
		),
		Calculation(
			"join_rows",
			"The items that do not match a second read (join_from, an earlier erp.list with no "
			"limit) on a key: no row there has the key, or the number differs from the sum there by "
			"more than tolerance. keep is the difference, keep_matches how many rows there match.",
			("key", "value", "other_key", "other_value"),
			{"tolerance": {"above": -1, "default": 0}},
			other_inputs=("other_key", "other_value"),
			example="Bank line UTR-7 for 500, payments with UTR-7 for 400: kept, difference 100.",
		),
		Calculation(
			"match_purchase_order",
			"The one Purchase Order a text names by its number. Not cancelled. No match, or two, "
			"sets the item aside.",
			("text",),
			returns="records_of Purchase Order",
			tools=("get_list",),
			from_text=True,
			example="Text PUR-ORD-2026-00012: that Purchase Order, if you can read it.",
		),
		Calculation(
			"match_sales_invoice",
			"The one Sales Invoice a text names by its number. Not cancelled. No match, or two, "
			"sets the item aside.",
			("text",),
			returns="records_of Sales Invoice",
			tools=("get_list",),
			from_text=True,
			example="Text ACC-SINV-2026-00007: that Sales Invoice, if you can read it.",
		),
		Calculation(
			"match_purchase_invoice",
			"The one Purchase Invoice a text names by its number or the supplier's bill number. Not "
			"cancelled. No match, or two, sets the item aside.",
			("text",),
			returns="records_of Purchase Invoice",
			tools=("get_list",),
			from_text=True,
			example="Text INV-889: the Purchase Invoice with bill number INV-889, if exactly one has it.",
		),
		Calculation(
			"match_project",
			"The one Project a text names by its id or exactly its name. Not cancelled. No match, "
			"or two, sets the item aside.",
			("text",),
			returns="records_of Project",
			tools=("get_list",),
			from_text=True,
			example="Text Website Revamp: the Project named Website Revamp.",
		),
		Calculation(
			"match_user",
			"The one active system user a text names by email or exactly their full name. No "
			"match, or two, sets the item aside.",
			("text",),
			returns="records_of User",
			tools=("get_list",),
			from_text=True,
			example="Text Priya Raman: the user with that full name, if exactly one has it.",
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
