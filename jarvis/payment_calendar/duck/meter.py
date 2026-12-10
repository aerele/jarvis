"""Count MariaDB rows against the DuckDB request budget."""

from __future__ import annotations


class RowMeter:
	"""Track actual row spend. A limit of None lets a job count rows without a budget."""

	def __init__(self, limit: int | None):
		self.spent = 0
		self._limit = limit
		self._parent: RowMeter | None = None
		self._counted = 0
		self._count_pending = False

	@property
	def left(self) -> int | None:
		if self._limit is None:
			return None
		left = max(0, self._limit - self.spent)
		parent_left = self._parent.left if self._parent is not None else None
		return left if parent_left is None else min(left, parent_left)

	def count_limit(self, static_cap: int) -> int:
		"""Reserve room for the read pass. Charge the count result first."""
		self._count_pending = True
		cap_left = max(0, static_cap - self._counted)
		left = self.left
		return cap_left if left is None else min(cap_left, left // 2)

	def try_charge(self, rows: int) -> bool:
		"""Keep the full spend even when a charge exceeds the budget."""
		self.spent += rows
		if self._count_pending:
			self._counted += rows
			self._count_pending = False
		parent_ok = self._parent is None or self._parent.try_charge(rows)
		return parent_ok and (self._limit is None or self.spent <= self._limit)

	def sub(self, static_cap: int) -> RowMeter:
		"""Track a separate count cap and charge both passes to this meter."""
		child = RowMeter(2 * static_cap)
		child._parent = self
		return child
