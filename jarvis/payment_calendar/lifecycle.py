"""Narrow feature-data purge; accounting rows and company floors are untouched.

Two groups of hooks live here. The user and permission hooks purge one actor's snapshots and preferences.
The company hooks purge the per-company cache rows when a Company is deleted or renamed, when a
Transaction Deletion Record starts, runs or completes, and when the app is uninstalled. See `on_company_trash`.
A Transaction Deletion Record that deletes by a field other than `company` is site-wide: see `on_deletion_record`.

The open-item index (`open_index.purge`) is purged by the same company hooks, but NOT behind the old cache switch:
it runs whatever the old cache mode is, and does nothing when the company has no Index State row (B4).
"""

import contextlib
from functools import partial

import frappe

from jarvis.payment_calendar import cache_state, cache_store, guard, read_log, store
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import jobs, metrics, purge

# The Transaction Deletion Record statuses that purge: it is about to delete, is deleting, has deleted.
PURGE_STATUSES = ("Queued", "Running", "Completed")
# The job that purges every other company after a site-wide Transaction Deletion Record. One job id for the site
# (Frappe adds the site name), so a burst of doc events queues one job.
SITEWIDE_METHOD = "jarvis.payment_calendar.lifecycle.run_sitewide_purge"
SITEWIDE_JOB_ID = f"pcal-cache-purge-sitewide:{read_log.SITE_DIGEST}"


def _purge_restricted(actor):
	try:
		from jarvis.payment_calendar.v2.restricted import purge_user

		purge_user(actor)
	except Exception:
		frappe.logger().warning("Payment Calendar lifecycle: restricted_purge_unavailable")


def _purge_cache(actor):
	_purge_restricted(actor)
	try:
		store.purge_actor(actor)
	except Exception:
		frappe.logger().warning("Payment Calendar lifecycle: purge_unavailable")


def _purge(actor, clear_preferences=False):
	_purge_restricted(actor)
	try:
		# Retry after commit even if the immediate cache purge fails.
		frappe.db.after_commit.add(lambda: _purge_cache(actor))
		store.purge_actor(actor)
		if clear_preferences and frappe.db.has_column("Jarvis User Settings", "payment_calendar_preferences"):
			frappe.db.set_value(
				"Jarvis User Settings",
				{"user": actor},
				"payment_calendar_preferences",
				"",
				update_modified=False,
			)
	except Exception:
		# User lifecycle must complete even if cache is unavailable. Every delivery
		# checks current access; remaining feature data also has a bounded TTL.
		frappe.logger().warning("Payment Calendar lifecycle: purge_unavailable")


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


def _purge_site_cache():
	try:
		store.purge_site()
	except Exception:
		frappe.logger().warning("Payment Calendar lifecycle: purge_unavailable")


def reset_workspace():
	if frappe.db.has_column("Jarvis User Settings", "payment_calendar_preferences"):
		frappe.db.set_value(
			"Jarvis User Settings", {}, "payment_calendar_preferences", "", update_modified=False
		)
	_purge_site_cache()
	frappe.db.after_commit.add(_purge_site_cache)


# ------------------------------------------------------------------------------ cache purge
# Rules for every hook below. With the cache off (`effective_mode`, never the raw mode) a doc-event hook does no
# work. The purge runs in the CALLER's transaction (transaction control is off in a doc event), so a database
# error propagates and the Company delete or Transaction Deletion Record step fails as one unit. A job deadline
# propagates too. Any other error is logged by class (no name, no text) and the user's action goes on.


def on_company_trash(doc, method=None, *args, **kwargs):
	"""Company `on_trash`: purge the company's cache. Runs after ERPNext's own `on_trash` work."""
	_purge_company_cache(doc.name)
	_purge_company_index(doc.name)


def on_company_rename(doc, method=None, old=None, new=None, merge=False, **kwargs):
	"""Company `after_rename`: purge the OLD name (the cache rows carry it as plain text).

	A merge (`merge=True`) moves the ledger rows of `old` into the surviving company `new`, so the index of `new`
	misses them: it is purged too, and its next read runs a first fill (SEC-m2).
	"""
	_purge_company_cache(old)
	_purge_company_index(old)
	if merge:
		_purge_company_index(new)


def on_deletion_record(doc, method=None, *args, **kwargs):
	"""Transaction Deletion Record `on_submit` and `on_change`: purge the company it deletes from.

	`on_submit` always purges. `on_change` purges only when the status is one of `PURGE_STATUSES`
	(a draft save, `Failed` and `Cancelled` change nothing).

	A record is site-wide when it has no company, when any row of its To Delete or Details list deletes by a field
	other than `company` (an empty field deletes every row of the DocType, `represents_company` reaches another
	company), or on ERPNext 16.0-16.3 (no To Delete list). A site-wide record purges its own company here, in the
	caller's transaction, and queues ONE deduplicated job after the commit (`run_sitewide_purge`) for every other
	company that has a head. The caller's transaction takes no lock on the heads of another company, so
	`cache.note_opened` of another company does not wait on it. In multi-transaction mode a lost job is covered by
	the preflight refusal (`deletion_running`) and by the tick, `cache.purge_after_deletion`.
	"""
	if method == "on_change" and doc.get("status") not in PURGE_STATUSES:
		return
	_guarded(lambda: _purge_deletion_record(doc))
	_guarded(lambda: _purge_index_for_deletion_record(doc))


def run_sitewide_purge(digest: str | None = None) -> int:
	"""The job of a site-wide Transaction Deletion Record: purge every company with a head, but the record's own.

	`digest` is the digest of the record's own company (already purged in its transaction), or None when the
	record has none or the site has no encryption key: then every company is purged. Companies go in name order,
	each in its own transaction (the commit follows each, as in `cache.purge_after_deletion`). The head list is
	read after the switch check, so a cache that is off reads nothing. A database error rolls back that company
	and propagates. Returns the number of companies purged.
	"""
	if not _cache_active():
		return 0
	purged = 0
	# nosemgrep: frappe-sql-format-injection -- constant table name; no value
	for (company,) in frappe.db.sql(f"SELECT DISTINCT company FROM `tab{cache_store.HEAD}` ORDER BY company"):
		if digest is not None and read_log.company_digest_or(company) == digest:
			continue
		try:
			cache_store.purge_company(company)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- job, one company per transaction; never a request
		except BaseException:
			with contextlib.suppress(Exception):
				frappe.db.rollback()
			raise
		purged += 1
	return purged


def before_uninstall():
	"""Delete this site's `jarvis:pcal:cache:*` keys and tell the `pcal_cache_purge` hooks about each company.

	The bench-wide slot keys (`make_key(shared=True)`) carry no site prefix, so they are not touched. The tables
	are dropped by Frappe with the app's DocTypes. The mode does not matter here. A statement error that keeps
	the transaction (say a table that is already gone) is logged, never allowed to block the uninstall.
	"""
	_guarded(lambda: frappe.cache.delete_keys(cache_state.CACHE_KEY_PREFIX), database_errors_propagate=False)
	_guarded(_notify_all_companies, database_errors_propagate=False)


def _purge_company_cache(company: str | None) -> None:
	if not company:
		return
	_guarded(lambda: _purge_when_active(company))


def _purge_company_index(company: str | None) -> None:
	"""The open-item index of one company, in the caller's transaction. Not behind the old cache switch."""
	if not company:
		return
	_guarded(lambda: purge.purge_in_transaction(company))


def _cache_active() -> bool:
	return cache_state.cache_settings(lists_when_off=False).active


def _purge_when_active(company: str) -> None:
	if _cache_active():
		cache_store.purge_company(company)


def _purge_deletion_record(doc) -> None:
	"""The own company in this transaction; for a site-wide record, one job after the commit for the others."""
	if not _cache_active():
		return
	company = doc.get("company")
	# Decided before the empty-company return: a record with no company is site-wide.
	site_wide = _is_site_wide(doc)
	if company:
		cache_store.purge_company(company)
	if site_wide:
		_enqueue_sitewide_purge_after_commit(company)


def _purge_index_for_deletion_record(doc) -> None:
	"""The own company in this transaction; for a site-wide record, one job after the commit for the others."""
	company = doc.get("company")
	# Decided before the empty-company return: a record with no company is site-wide.
	site_wide = _is_site_wide(doc)
	if company:
		purge.purge_in_transaction(company)
	if site_wide and purge.has_other_states(company):
		_enqueue_index_sitewide_purge_after_commit()


def _is_site_wide(doc) -> bool:
	"""True unless every To Delete and Details row of the record deletes by exactly `company` (no query needed)."""
	if not doc.get("company") or not frappe.get_meta(doc.doctype).has_field("doctypes_to_delete"):
		return True
	by_other_field = [row.get("company_field") for row in doc.get("doctypes_to_delete") or []]
	by_other_field += [row.get("docfield_name") for row in doc.get("doctypes") or []]
	return any((field or "") != "company" for field in by_other_field)


def _enqueue_sitewide_purge_after_commit(company: str | None) -> None:
	"""Queue the job once the caller commits, with the digest of the own company (never its name).

	The deduplication runs when the callback runs, at the commit: `enqueue_after_commit` would check at call time,
	so N events would queue N jobs (the pattern of `cache_store._enqueue_purge_after_commit`). An enqueue error is
	logged by class; the preflight refusal and the tick cover a lost job.
	"""
	digest = read_log.company_digest_or(company) if company else None

	def enqueue():
		try:
			frappe.enqueue(
				SITEWIDE_METHOD, queue="long", job_id=SITEWIDE_JOB_ID, deduplicate=True, digest=digest
			)
		except TIMEOUTS:
			raise
		except Exception as exc:
			frappe.logger("payment_calendar").warning(
				"cache_purge sitewide enqueue failed class=%s", type(exc).__name__
			)

	frappe.db.after_commit.add(enqueue)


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


def _notify_all_companies() -> None:
	# nosemgrep: frappe-sql-format-injection -- constant table name; no value
	for (company,) in frappe.db.sql(f"SELECT DISTINCT company FROM `tab{cache_store.HEAD}`"):
		cache_store.notify_purged(read_log.company_digest_or(company, read_log.SITE_DIGEST))


def _guarded(step, *, database_errors_propagate: bool = True) -> None:
	"""Run a hook step so that only a non-database error is logged and the user's action goes on.

	A job deadline and a database error that may have rolled the transaction back always propagate. Any other
	database error propagates too, unless `database_errors_propagate` is False. Other errors are logged by class.
	"""
	guard.guarded(step, "cache_hook", all_database_errors=database_errors_propagate)
