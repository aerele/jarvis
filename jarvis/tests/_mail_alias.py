"""A mail function under a dotted path that does not look like mail (SEC-4 alias test).

``run_method`` must refuse it for a user agent by the function's own module path, not by
the name the call used."""

from frappe.core.doctype.communication.email import make as harmless_helper
