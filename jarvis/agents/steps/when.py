"""Which items of its list a step takes ("Only when" and "Otherwise").

``only_when``: ``[[field, op, value], ...]``, the form of a filter; every test must hold.
``otherwise``: the items that no earlier ``only_when`` step on the SAME list took.

A path is judged from the conditions and the stored lists, never from what succeeded, so a retry
sends each item the same way. A test on an empty value has no answer: such an item is on no path,
"otherwise" included, and is listed once for the person. The stored list of the earlier step never
changes; a step reads its part through ``StepContext.view``, with the numbers of the full list."""

from __future__ import annotations

import operator

import frappe
from frappe import _
from frappe.utils import cint, get_datetime, getdate

from jarvis.agents import calculations, step_registry
from jarvis.agents.steps import SKIPPED_KEY, STEPS_KEY, StepContext, as_items, plan

ONLY, OTHERWISE = "only_when", "otherwise"
MAX_TESTS = 10
MAX_LIST = 20
ORDER = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le}
OPS = ("=", "!=", "in", "not in", "is", *ORDER)
NO_VALUE = "no_value"
NOTHING = "No item matched, so nothing was done."

BOTH = 'Step {0} cannot have both "only when" and "otherwise".'
NO_LIST = "Step {0} has a condition, so it needs a list from an earlier step."
EMPTY = 'Step {0} has "only when" with no condition. Add one, or let the step always run.'
BAD_TESTS = "Step {0} has a condition Jarvis cannot read. Write it as [[field, sign, value]], at most {1}."
BAD_OP = "Step {0} has a condition with a sign Jarvis does not know: {1}. The signs are {2}."
NO_FIELD = "Step {0} has a condition on {1}, but {2} does not give {1}. It gives: {3}."
BAD_VALUE = "Step {0} has a condition on {1} with a value that does not fit the field."
NO_FIRST = 'Step {0} uses "otherwise", but no earlier step has a condition on the same list.'
OTHER_PATH = (
	"Step {0} uses what step {1} made, but the two steps do not take the same items. "
	"Give both steps the same condition."
)


def has(params) -> bool:
	return isinstance(params, dict) and (params.get(ONLY) is not None or bool(params.get(OTHERWISE)))


def source_ref(params: dict) -> str:
	return params.get("input_from") or params.get("values_from") or ""


# At save


def check(n: int, params: dict, before: list) -> None:
	if not has(params):
		return
	if params.get(ONLY) is not None and params.get(OTHERWISE):
		frappe.throw(_(BOTH).format(n))
	ref = source_ref(params)
	if not ref:
		frappe.throw(_(NO_LIST).format(n))
	if params.get(OTHERWISE):
		if not _earlier(before, ref):
			frappe.throw(_(NO_FIRST).format(n))
		return
	tests = params[ONLY]
	if tests == []:
		frappe.throw(_(EMPTY).format(n))
	if not isinstance(tests, list) or not 0 < len(tests) <= MAX_TESTS:
		frappe.throw(_(BAD_TESTS).format(n, MAX_TESTS))
	found = step_registry.item_source(before, ref)
	for test in tests:
		_check_test(n, test, before, ref, found)


def _check_test(n: int, test, before: list, ref: str, found: dict) -> None:
	if not isinstance(test, list) or len(test) != 3 or not all(isinstance(t, str) for t in test[:2]):
		frappe.throw(_(BAD_TESTS).format(n, MAX_TESTS))
	field, op, value = test
	if op not in OPS:
		frappe.throw(_(BAD_OP).format(n, op, ", ".join(OPS)))
	keys = found.get("keys")
	if keys is not None and field not in keys:
		shown = ", ".join(sorted(k for k in keys if isinstance(k, str))[:12]) or "-"
		frappe.throw(_(NO_FIELD).format(n, field, found.get("label") or _("the earlier step"), shown))
	if not _value_fits(kind_of(before, ref, field), op, value):
		frappe.throw(_(BAD_VALUE).format(n, field))


def _value_fits(kind: str | None, op: str, value) -> bool:
	from jarvis.agents import triggers

	if op == "is":
		return value in ("set", "not set")
	if op in ("in", "not in"):
		return (
			isinstance(value, list)
			and 0 < len(value) <= MAX_LIST
			and all(_value_fits(kind, "=", v) for v in value)
		)
	if value in (None, "") or isinstance(value, list | dict) or kind == "time":
		return False
	if isinstance(value, str) and "{{" in value:
		return True  # filled when the run starts; a value that does not fit then matches nothing
	if op in ORDER:
		if kind in ("text", "check"):
			return False
		if kind is None:
			return _number(value) is not None or _day(value) is not None
	return triggers._operand_ok(kind or "text", value)


def same_path(n: int, params: dict, no: int, producer: dict, before: list) -> None:
	"""A step that uses the record step ``no`` made for the same item must not take an item that
	step ``no`` passes over: there is no record for it."""
	made = step_registry.params_of(producer) or {}
	if has(made) and _path(params, before) != _path(made, before[: no - 1]):
		frappe.throw(_(OTHER_PATH).format(n, no))


def _path(params: dict, before: list):
	if params.get(OTHERWISE):
		return ["not", [t for _no, t in _earlier(before, source_ref(params))]]
	return params.get(ONLY)


def _earlier(before: list, ref: str) -> list[tuple]:
	"""``[(step place, tests)]`` of the earlier "only when" steps on the list ``ref``."""
	out = []
	for no, row in enumerate(before, start=1):
		params = step_registry.params_of(row) or {}
		if params.get(ONLY) is not None and source_ref(params) == ref:
			out.append((no, params[ONLY]))
	return out


def kind_of(rows: list, ref: str, field: str) -> str | None:
	"""What ``field`` of the items of ``ref`` holds: number, date, check, text or time. None when
	the steps before do not say; the value of the test then decides."""
	from jarvis.agents import triggers

	for _hop in range(len(rows) + 1):
		head, _sep, key = (ref or "").partition(".")
		found = step_registry._producer_row(rows, head)
		if found is None or key:
			return None
		step, params = found[1].get("step"), step_registry.params_of(found[1]) or {}
		if step in step_registry.FETCH_STEPS:
			doctype = params.get("doctype")
			if not isinstance(doctype, str) or not frappe.db.exists("DocType", doctype):
				return None
			meta = frappe.get_meta(doctype)
			df = meta.get_field(field)
			return "time" if df and df.fieldtype == "Time" else triggers._field_kind(meta, field)
		if step == "think.json":
			prop = ((params.get("output_schema") or {}).get("properties") or {}).get(field)
			what = prop.get("type") if isinstance(prop, dict) else None
			return {"number": "number", "integer": "number", "boolean": "check"}.get(what)
		if step == "code.method":
			calc = calculations.get(params.get("method"))
			if params.get("keep") == field:
				return "number" if calc and calc.returns in ("number", "rows") else "text"
			if calc is None or not calc.per_item:
				return None
		elif step not in step_registry.CHECK_STEPS:
			return None
		ref = params.get("input_from")
	return None


# In a run


def enter(ctx: StepContext, row: dict) -> bool:
	"""Before a step runs: give it its part of the list (``ctx.view``). False when the step has
	nothing to do: no item is on its path, or it reads only what a skipped step would have made."""
	params = step_registry.params_of(row) or {}
	if _reads_skipped(ctx.state, params):
		return False
	taken = kept(ctx, row)
	if taken is None:
		return True
	ref = source_ref(params)
	ctx.took = (len(taken), len(_full(ctx, ref)))
	if row.get("step") not in plan.WRITE_TOOLS:
		# A write step reads the plan, which was built with the same path (``plan.build``).
		ctx.view = (ref, taken)
	return bool(taken)


def kept(ctx: StepContext, row: dict) -> list[int] | None:
	"""The places in the full list of the items the step takes; None when it takes them all."""
	params = step_registry.params_of(row) or {}
	if not has(params):
		return None
	rows = step_registry.ordered(ctx.state.get(STEPS_KEY) or [])
	before = [r for r in rows if cint(r.get("step_no")) < cint(row.get("step_no"))]
	ref = source_ref(params)
	items = _full(ctx, ref)
	if params.get(OTHERWISE):
		paths = [tests for _no, tests in _earlier(before, ref)]
		return [i for i, x in enumerate(items) if all(judge(before, ref, t, x) is False for t in paths)]
	out = []
	for i, item in enumerate(items):
		answer = judge(before, ref, params[ONLY], item)
		if answer:
			out.append(i)
		elif answer is None:
			_no_path(ctx, row, i, item, before)
	return out


def _full(ctx: StepContext, ref: str) -> list:
	return as_items(plan._resolve(ctx.state, ref))[: ctx.max_items]


def judge(before: list, ref: str, tests: list, item) -> bool | None:
	"""True when every test holds, False when one does not, None when a value is missing."""
	answers = [_test(kind_of(before, ref, f), op, value, _value(item, f)) for f, op, value in tests]
	if any(a is False for a in answers):
		return False
	return None if any(a is None for a in answers) else True


def _value(item, field: str):
	return item.get(field) if isinstance(item, dict) else None


def _test(kind: str | None, op: str, operand, value) -> bool | None:
	if kind == "check":
		value = cint(value)  # an unset tick is not ticked
	empty = plan._empty(value)
	if op == "is":
		return empty == (operand == "not set")
	if empty:
		return None
	if op in ("in", "not in"):
		answers = [_test(kind, "=", o, value) for o in operand]
		if any(answers):
			return op == "in"
		return None if any(a is None for a in answers) else op == "not in"
	left, right = _pair(kind or _guess(op, operand), operand, value)
	if left is None or right is None:
		return None
	if op in ORDER:
		return ORDER[op](left, right)
	return (left == right) == (op == "=")


def _guess(op: str, operand) -> str:
	if isinstance(operand, bool):
		return "check"
	if isinstance(operand, int | float) or (op in ORDER and _number(operand) is not None):
		return "number"
	return "date" if op in ORDER else "text"


def _pair(kind: str, operand, value) -> tuple:
	"""``(value, operand)`` in one type; None for a side that is not of it."""
	if kind == "check":
		return cint(value), cint(operand)
	if kind == "number":
		return _number(value), _number(operand)
	if kind == "date":
		left, right = _day(value), _day(operand)
		# a day without a time means the whole day: "at most 23 Dec" holds at 5 PM on the 23rd
		if left and right and len(str(operand)) <= 10:
			return getdate(left), getdate(right)
		return left, right
	# as the database compares in Find records: capitals and outer spaces do not count
	return str(value).strip().casefold(), str(operand).strip().casefold() or None


def _number(value):
	try:
		return calculations.number(value, "")
	except calculations.Unanswerable:
		return None


def _day(value):
	if isinstance(value, bool | int | float) or value in (None, ""):
		return None
	try:
		return get_datetime(value)
	except Exception:
		return None


def _no_path(ctx: StepContext, row: dict, index: int, item, before: list) -> None:
	"""List an item that no path takes, once per list however many steps test it."""
	params = step_registry.params_of(row) or {}
	ref, tests = source_ref(params), params[ONLY]
	if any(
		x.get("code") == NO_VALUE and (x.get("list"), x.get("item")) == (ref, index) for x in ctx.exceptions
	):
		return
	field = next(f for f, op, v in tests if _test(kind_of(before, ref, f), op, v, _value(item, f)) is None)
	ctx.exceptions.append(
		{
			"step_no": cint(row.get("step_no")),
			"item": index,
			"code": NO_VALUE,
			"list": ref,
			"input": plan._trimmed(item),
			"errors": [
				_("{0} is empty or does not fit the condition, so no step took this item.").format(field)
			],
		}
	)


def _reads_skipped(state: dict, params: dict) -> bool:
	"""True when the step's list, text or record comes from a step that was skipped."""
	skipped = set(state.get(SKIPPED_KEY) or [])
	if not skipped:
		return False
	outs = {
		(r.get("out") or "").strip()
		for r in state.get(STEPS_KEY) or []
		if cint(r.get("step_no")) in skipped and (r.get("out") or "").strip()
	}
	refs = [params.get("input_from"), params.get("values_from")]
	if params.get("review_drafts"):
		return any(isinstance(r, str) and r.partition(".")[0] in outs for r in refs)  # the drafts were made
	# ``body_from`` and ``name_from`` name a step only as "out.key"; else a field of the item
	refs += [r for r in (params.get("body_from"), params.get("name_from")) if isinstance(r, str) and "." in r]
	return any(isinstance(r, str) and r.partition(".")[0] in outs for r in refs)


def nothing_done(state: dict) -> bool:
	"""True when the run only read: every step that thinks, tells or changes was skipped."""
	skipped = set(state.get(SKIPPED_KEY) or [])
	work = [
		cint(r.get("step_no"))
		for r in state.get(STEPS_KEY) or []
		if (s := step_registry.spec(r.get("step"))) and s.kind not in ("fetch", "check")
	]
	return bool(skipped) and all(no in skipped for no in work)


# In words


def words(params: dict, before: list) -> str:
	"""The condition for the person, "" without one."""
	from jarvis.agents import step_words

	if params.get(OTHERWISE):
		places = [_("step {0}").format(no) for no, _tests in _earlier(before, source_ref(params))]
		return _("Otherwise: only the items not taken by {0}.").format(
			", ".join(places) or _("an earlier step")
		)
	if params.get(ONLY):
		return _("Only when {0}.").format(step_words.filter_words(params[ONLY]))
	return ""
