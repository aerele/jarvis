"""Set response headers for Payment Calendar v2 exports."""

import re
from contextlib import suppress

import frappe

from jarvis.activity_actions import _method_from

_EXPORT = "jarvis.payment_calendar.api_v2.export_list"
_SLUG = re.compile(r"[a-z0-9-]{1,80}")


def mark_csv(slug):
	if not _SLUG.fullmatch(slug):
		raise ValueError("Invalid CSV slug")
	frappe.local.pcal_v2_csv = slug


def mark_export_refusal(cause):
	# Keep the error body compatible with the v2 contract.
	frappe.local.pcal_v2_export_cause = cause


def after_request(response=None, request=None):
	if response is None:
		return
	try:
		slug = getattr(frappe.local, "pcal_v2_csv", None)
		if slug and _SLUG.fullmatch(slug):
			response.headers["Cache-Control"] = "no-store"
			response.headers["Content-Disposition"] = f'attachment; filename="{slug}.csv"'
			response.headers["Content-Type"] = "text/csv; charset=utf-8"
		elif request is not None and _is_export_request(request):
			response.headers["Cache-Control"] = "no-store"
			if cause := getattr(frappe.local, "pcal_v2_export_cause", None):
				response.headers["X-Payment-Calendar-Export-Cause"] = cause
	except Exception as exc:
		with suppress(Exception):
			frappe.logger("payment_calendar").warning("pcal2_headers_failed class=%s", type(exc).__name__)


def _is_export_request(request):
	captured = getattr(frappe.local, "jarvis_activity_req", None)
	if captured is not None and (captured.method, captured.doctype) == (_EXPORT, None):
		return True
	return _method_from(getattr(frappe.local, "form_dict", None), request.path or "") == (_EXPORT, None)
