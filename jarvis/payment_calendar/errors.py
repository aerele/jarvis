import frappe
from rq.timeouts import JobTimeoutException

# A job deadline must reach the job runner untouched: broad `except` blocks re-raise these first.
TIMEOUTS = (TimeoutError, JobTimeoutException)


class TemporarilyUnavailable(Exception):
	pass


class CalendarSourceUnavailable(frappe.ValidationError):
	def __init__(self, code="source_contract_unavailable"):
		self.code = code
		super().__init__("The accounting source cannot provide complete Payment Calendar data.")
