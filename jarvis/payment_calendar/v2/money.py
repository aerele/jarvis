"""Convert, add, and display Decimal amounts for Payment Calendar v2."""

from decimal import ROUND_HALF_UP, Decimal, localcontext

_Amount = str | Decimal | int


def dec(x: _Amount) -> Decimal:
	if isinstance(x, bool) or not isinstance(x, (str, Decimal, int)):
		raise TypeError("Expected a string, Decimal, or integer amount")
	amount = Decimal(x)
	if not amount.is_finite():
		raise ValueError("Expected a finite amount")
	return amount


def q(x: _Amount, p: int) -> Decimal:
	amount = dec(x)
	with localcontext() as context:
		# Leave room for a carry into a new digit when rounding.
		context.prec = max(context.prec, amount.adjusted() + p + 2)
		return amount.quantize(Decimal(f"1e{-p}"), rounding=ROUND_HALF_UP)


def money(x: _Amount | None, p: int) -> str | None:
	if x is None:
		return None
	amount = q(x, p)
	if amount.is_zero():
		amount = amount.copy_abs()
	return format(amount, "f")


def nadd(*xs: _Amount | None) -> Decimal | None:
	if any(x is None for x in xs):
		return None
	if not xs:
		return Decimal(0)

	amounts = [dec(x) for x in xs]
	most_significant = max(amount.adjusted() for amount in amounts)
	least_significant = min(amount.as_tuple().exponent for amount in amounts)
	# Keep all input digits and allow for carries from the sum.
	with localcontext() as context:
		context.prec = max(context.prec, most_significant - least_significant + len(str(len(amounts))) + 1)
		return sum(amounts, Decimal(0))


def nsub(a: _Amount | None, b: _Amount | None) -> Decimal | None:
	if a is None or b is None:
		return None
	return nadd(a, dec(b).copy_negate())
