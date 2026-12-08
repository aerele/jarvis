"""Choose the due-date lag window from term counts."""

from collections.abc import Mapping

from jarvis.payment_calendar.open_index.constants import WINDOW_MAX_DAYS


def choose_window(lag_counts: Mapping[int, int]) -> tuple[int, int]:
	"""Return inclusive bounds that cover the most terms within the width limit."""
	if not lag_counts:
		raise ValueError("Cannot choose a window without term lags")

	lags = sorted(lag_counts)
	first, last = lags[0], lags[-1]
	if last - first <= WINDOW_MAX_DAYS:
		return first, last

	left = 0
	covered = 0
	best_window = (first, first)
	best_rank = (-lag_counts[first], abs(first), first)
	for lmax in lags:
		covered += lag_counts[lmax]
		earliest = lmax - WINDOW_MAX_DAYS
		while lags[left] < earliest:
			covered -= lag_counts[lags[left]]
			left += 1

		# Use the lower limit closest to zero that keeps every covered lag.
		lmin = min(lags[left], max(earliest, 0))
		rank = (-covered, abs(lmin), lmax)
		if rank < best_rank:
			best_rank = rank
			best_window = (lmin, lmax)
	return best_window


def is_outlier(lag: int, lmin: int, lmax: int) -> bool:
	"""Return whether the lag is outside the inclusive bounds."""
	return lag < lmin or lag > lmax
