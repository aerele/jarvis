"""Payment Calendar v2 error envelopes (API contract §8)."""

import frappe

from jarvis.exceptions import PermissionDeniedError
from jarvis.payment_calendar.errors import TemporarilyUnavailable as TemporarilyUnavailable


class PcalExportRateLimited(Exception):
	pass


class LedgerScoped(Exception):
	pass


class SideForbidden(Exception):
	pass


class HiddenByMask(Exception):
	pass


class PartySortMasked(Exception):
	pass


class ExportNotPermitted(Exception):
	def __init__(self, cause: str = "permission"):
		super().__init__(cause)
		self.cause = cause


class CursorStale(Exception):
	pass


class NotFoundOrExpired(Exception):
	pass


class PageUpdated(Exception):
	pass


class InvalidRequest(Exception):
	pass


_ERRORS = {
	"invalid_request": ("invalid", False),
	"forbidden": ("forbidden", False),
	"ledger_scope": ("forbidden", False),
	"side_forbidden": ("forbidden", False),
	"hidden_by_mask": ("forbidden", False),
	"party_sort_masked": ("invalid", False),
	"export_not_permitted": ("forbidden", False),
	"rate_limited": ("unavailable", True),
	"temporarily_unavailable": ("unavailable", True),
	"cursor_stale": ("invalid", True),
	"not_found_or_expired": ("expired", False),
	"page_updated": ("reload", False),
	"internal_error": ("failed", True),
	"network_error": ("failed", True),  # Client only.
}
RETRYABLE: dict[str, bool] = {code: retryable for code, (_, retryable) in _ERRORS.items()}

_EXCEPTION_CODES = (
	(PcalExportRateLimited, "rate_limited"),
	(LedgerScoped, "ledger_scope"),
	(SideForbidden, "side_forbidden"),
	(HiddenByMask, "hidden_by_mask"),
	(PartySortMasked, "party_sort_masked"),
	(ExportNotPermitted, "export_not_permitted"),
	(CursorStale, "cursor_stale"),
	(NotFoundOrExpired, "not_found_or_expired"),
	(PageUpdated, "page_updated"),
	(
		(TemporarilyUnavailable, frappe.QueryDeadlockError, frappe.QueryTimeoutError),
		"temporarily_unavailable",
	),
	(InvalidRequest, "invalid_request"),
	((frappe.PermissionError, PermissionDeniedError, frappe.DoesNotExistError), "forbidden"),
	(frappe.ValidationError, "invalid_request"),
)


def envelope(exc: Exception) -> dict:
	"""Return a fixed error envelope. Exception details stay private."""
	code = next((code for classes, code in _EXCEPTION_CODES if isinstance(exc, classes)), "internal_error")
	state, retryable = _ERRORS[code]
	return {"ok": False, "state": state, "code": code, "retryable": retryable}
