"""Meta gives times as epoch seconds; Frappe stores them in the site's timezone."""

from datetime import UTC, datetime

from frappe.utils import convert_utc_to_system_timezone, now_datetime


def local_time(epoch) -> str:
	try:
		return str(
			convert_utc_to_system_timezone(datetime.fromtimestamp(int(epoch), tz=UTC)).replace(tzinfo=None)
		)
	except (TypeError, ValueError, OverflowError):
		return str(now_datetime())
