"""Purge the Payment Calendar index, restricted cache and user preferences."""

import contextlib
from functools import partial

import frappe
from frappe import _
from frappe.utils import escape_html

from jarvis.payment_calendar import guard
from jarvis.payment_calendar.open_index import jobs, metrics, purge

# The Transaction Deletion Record statuses that purge: it is about to delete, is deleting, has deleted.
PURGE_STATUSES = ("Queued", "Running", "Completed")


def _purge_restricted(actor):
	try:
		from jarvis.payment_calendar.v2.restricted import purge_user

		purge_user(actor)
	except guard.TIMEOUTS:
		raise
	except Exception:
		frappe.logger().warning("Payment Calendar lifecycle: restricted_purge_unavailable")


def _purge_cache(actor):
	# The data is committed. On v15 an error from here would stop the callbacks that follow.
	try:
		_purge_restricted(actor)
	except guard.TIMEOUTS:
		frappe.logger().warning("Payment Calendar lifecycle: restricted_purge_unavailable")


def _purge(actor, clear_preferences=False):
	_purge_restricted(actor)
	try:
		# Retry after commit even if the immediate cache purge fails.
		frappe.db.after_commit.add(lambda: _purge_cache(actor))
		if clear_preferences and frappe.db.has_column("Jarvis User Settings", "payment_calendar_preferences"):
			frappe.db.set_value(
				"Jarvis User Settings",
				{"user": actor},
				"payment_calendar_preferences",
				"",
				update_modified=False,
			)
	except guard.TIMEOUTS:
		raise
	except Exception as exc:
		# The database may have rolled back the whole User save: going on would report a lost save.
		if guard.propagates(exc):
			_tell_not_saved(actor)
			raise
		# Any other error must not stop the User save. Every delivery checks current
		# access; remaining feature data also has a bounded TTL.
		frappe.logger().warning("Payment Calendar lifecycle: purge_unavailable")


def _tell_not_saved(actor):
	# Desk shows its own deadlock dialog only when the site allows tracebacks, so send our own message.
	# A bulk edit goes on with the other users, so the message names this one.
	# A failure here must not replace the database error.
	with contextlib.suppress(Exception):
		frappe.msgprint(
			_("User {0} was not changed because of a database error. Try again.").format(
				frappe.bold(escape_html(actor))
			),
			title=_("Not Saved"),
			indicator="red",
		)


def on_user_update(doc, method=None):
	old = doc.get_doc_before_save()

	def role_names(user):
		return {row.role for row in user.get("roles", [])}

	if (
		not old
		or not doc.enabled
		or any(doc.has_value_changed(field) for field in ("enabled", "user_type", "role_profile_name"))
		or role_names(old) != role_names(doc)
	):
		_purge(doc.name, clear_preferences=not doc.enabled)


def on_user_trash(doc, method=None):
	_purge(doc.name, clear_preferences=True)


def on_permission_change(doc, method=None):
	for actor in {doc.user, getattr(doc.get_doc_before_save(), "user", None)} - {None}:
		_purge(actor)
		_schedule_export_revocation(actor)


def enqueue_retained_export_revocations():
	"""Check existing exports after an upgrade, even without a permission event."""
	try:
		if "erpnext" not in frappe.get_installed_apps():
			return
		from jarvis.payment_calendar.v2.export_job import export_file_filters

		owners = frappe.get_all(
			"File", filters=export_file_filters(), distinct=True, pluck="owner", order_by="owner"
		)
		for actor in (owner for owner in owners if owner):
			_schedule_export_revocation(actor)
	except Exception as exc:
		_queue_export_revocation_error("migrate", exc)
		# The alert writer commits. Let the migration transaction finish first.
		with contextlib.suppress(Exception):
			frappe.db.after_commit.add(_flush_export_revocation_alerts)


def _schedule_export_revocation(actor):
	# A later commit needs its own job even if a job from an earlier commit is running.
	pending = frappe.flags.get("pcal_export_revocations")
	if pending is None:
		pending = set()
		frappe.db.after_rollback.add(_clear_pending_export_revocations)
		frappe.db.after_commit.add(partial(_enqueue_export_revocations, pending))
		frappe.flags.pcal_export_revocations = pending
	pending.add(actor)


def _clear_pending_export_revocations():
	frappe.flags.pop("pcal_export_revocations", None)


def _enqueue_export_revocations(actors):
	_clear_pending_export_revocations()
	for actor in actors:
		_enqueue_export_revocation(actor)


def _enqueue_export_revocation(actor):
	try:
		if "erpnext" in frappe.get_installed_apps():
			from jarvis.payment_calendar.v2.export_job import enqueue_revocation

			enqueue_revocation(actor)
	except Exception as exc:
		_queue_export_revocation_error("enqueue", exc)
		_flush_export_revocation_alerts()


def _queue_export_revocation_error(stage, exc):
	error_class = type(exc).__name__
	with contextlib.suppress(Exception):
		frappe.logger("payment_calendar").warning(
			"Payment Calendar export revocation stage=%s class=%s", stage, error_class
		)
	with contextlib.suppress(Exception):
		metrics.queue_alert("export_revoke_failed", "", f"{stage} class={error_class}")


def _flush_export_revocation_alerts():
	with contextlib.suppress(Exception):
		metrics.flush_alerts()


def reset_workspace():
	if frappe.db.has_column("Jarvis User Settings", "payment_calendar_preferences"):
		frappe.db.set_value(
			"Jarvis User Settings", {}, "payment_calendar_preferences", "", update_modified=False
		)


# Index purges run in the caller's transaction. Database errors and job deadlines propagate.
# Other errors are logged by class so the user's action can continue.


def on_company_trash(doc, method=None, *args, **kwargs):
	"""Company `on_trash`: purge the company's index. Runs after ERPNext's own `on_trash` work."""
	_purge_company_index(doc.name)


def on_company_rename(doc, method=None, old=None, new=None, merge=False, **kwargs):
	"""Company `after_rename`: purge the OLD name (the index rows carry it as plain text).

	A merge (`merge=True`) moves the ledger rows of `old` into the surviving company `new`, so the index of `new`
	misses them: it is purged too, and its next read runs a first fill (SEC-m2).
	"""
	_purge_company_index(old)
	if merge:
		# the survivor keeps its Build Summary rows, so its hold and its samples
		_purge_company_index(new, blank_sample=False)


def on_deletion_record(doc, method=None, *args, **kwargs):
	"""Transaction Deletion Record `on_submit` and `on_change`: purge the company it deletes from.

	`on_submit` always purges. `on_change` purges only when the status is one of `PURGE_STATUSES`
	(a draft save, `Failed` and `Cancelled` change nothing).

	A site-wide record purges its own company in the caller's transaction and queues one
	deduplicated job after commit when other companies have index state or any Build Summary row still holds a sample.
	"""
	if method == "on_change" and doc.get("status") not in PURGE_STATUSES:
		return
	_guarded(lambda: _purge_index_for_deletion_record(doc))


def run_sitewide_purge(*args, **kwargs):
	# R3 stub: remove in FU-2 (see R3 plan §11).
	return None


def _purge_company_index(company: str | None, *, blank_sample: bool = True) -> None:
	"""Purge one company's open-item index in the caller's transaction (and blank the samples of its Build Summary rows)."""
	if not company:
		return
	_guarded(lambda: purge.purge_in_transaction(company, blank_sample=blank_sample))


def _purge_index_for_deletion_record(doc) -> None:
	"""The own company in this transaction; for a site-wide record, one job after the commit for the others."""
	company = doc.get("company")
	# Decided before the empty-company return: a record with no company is site-wide.
	site_wide = _is_site_wide(doc)
	if company:
		purge.purge_in_transaction(company, blank_sample=True)
	if site_wide and (purge.has_other_states(company) or purge.has_summary_samples()):
		_enqueue_index_sitewide_purge_after_commit()


def _is_site_wide(doc) -> bool:
	"""True unless every To Delete and Details row of the record deletes by exactly `company` (no query needed)."""
	if not doc.get("company") or not frappe.get_meta(doc.doctype).has_field("doctypes_to_delete"):
		return True
	by_other_field = [row.get("company_field") for row in doc.get("doctypes_to_delete") or []]
	by_other_field += [row.get("docfield_name") for row in doc.get("doctypes") or []]
	return any((field or "") != "company" for field in by_other_field)


def _enqueue_index_sitewide_purge_after_commit() -> None:
	"""Queue the site-wide index purge once the caller commits; one shared job id deduplicates a burst of events.

	An enqueue error is logged by class and queues an `enqueue_failed` alert (`jobs.enqueue_sitewide_purge`), which
	is flushed here. The janitor does NOT cover this loss: the other companies keep their Index State, so the orphan
	sweep (rows of a company with no state) never reaches them. The alert tells the operator to run
	`purge.purge_sitewide_job` by hand (CDX-6, BN-41).
	"""

	def enqueue():
		jobs.enqueue_sitewide_purge()
		metrics.flush_alerts()

	frappe.db.after_commit.add(enqueue)


def _guarded(step, *, database_errors_propagate: bool = True) -> None:
	"""Run a hook step so that only a non-database error is logged and the user's action goes on.

	A job deadline and a database error that may have rolled the transaction back always propagate. Any other
	database error propagates too, unless `database_errors_propagate` is False. Other errors are logged by class.
	"""
	guard.guarded(step, "cache_hook", all_database_errors=database_errors_propagate)
