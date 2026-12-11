"""Remove the retired Payment Calendar v1 data and site cache keys."""

import re
from time import sleep

import frappe
from redis.exceptions import RedisError, ResponseError

DROP_STATEMENTS = {
	"Jarvis Payment Calendar Cache Head": "DROP TABLE IF EXISTS `tabJarvis Payment Calendar Cache Head`",
	"Jarvis Payment Calendar Cache Generation": "DROP TABLE IF EXISTS `tabJarvis Payment Calendar Cache Generation`",
	"Jarvis Payment Calendar Cache Row": "DROP TABLE IF EXISTS `tabJarvis Payment Calendar Cache Row`",
	"Jarvis Payment Calendar Settings": "DROP TABLE IF EXISTS `tabJarvis Payment Calendar Settings`",
}
DOCTYPES = tuple(DROP_STATEMENTS)
SETTINGS_FIELDS = (
	"payment_calendar_chat_handoff",
	"payment_calendar_reader",
	"payment_calendar_reader_companies",
	"payment_calendar_reader_shadow_companies",
	"payment_calendar_cache",
	"payment_calendar_cache_companies",
	"payment_calendar_cache_full_cadence",
)
REDIS_KEY_ROOT = "jarvis:pcal:"
ACTOR_FAMILY = "[0-9a-f]" * 32 + ":*"
ACTOR_KEY = re.compile(rb"[0-9a-f]{32}:")
REDIS_FAMILIES = ("actors", "active:*", "index:*", "reader:*", "cache:*", "shadow:*", ACTOR_FAMILY)
REDIS_BATCH_SIZE = 500
LOCK_WAIT_SECONDS = 60
LOCK_RETRY_SECONDS = 5
UNKNOWN_TABLE = 1051


def execute(
	*,
	doctypes=DOCTYPES,
	settings_doctype="Jarvis Settings",
	settings_fields=SETTINGS_FIELDS,
	redis_key_root=REDIS_KEY_ROOT,
	redis_families=REDIS_FAMILIES,
):
	for doctype in doctypes:
		frappe.db.delete("Custom Field", {"dt": doctype})
		frappe.db.delete("Property Setter", {"doc_type": doctype})
		frappe.db.delete("Custom DocPerm", {"parent": doctype})
		if frappe.db.exists("DocType", doctype):
			frappe.delete_doc("DocType", doctype, force=True, ignore_missing=True, ignore_on_trash=True)
		frappe.clear_cache(doctype=doctype)

	frappe.db.delete("Singles", {"doctype": settings_doctype, "field": ("in", settings_fields)})
	singles_removed = frappe.db.sql("SELECT ROW_COUNT()")[0][0]
	frappe.clear_document_cache(settings_doctype, settings_doctype)
	frappe.clear_cache(doctype=settings_doctype)

	# Commit metadata changes before the first DDL. Orphan removal may have already deleted the records.
	frappe.db.commit()
	tables_dropped = _drop_tables(doctypes)
	keys_removed = _purge_redis(redis_key_root, redis_families)
	print(
		f"Payment Calendar v1 retirement: {tables_dropped} tables dropped, "
		f"{singles_removed} Singles rows removed, {keys_removed} Redis keys removed."
	)


def _drop_tables(doctypes):
	if not doctypes:
		return 0
	previous_settings = frappe.db.sql(
		"SELECT @@SESSION.lock_wait_timeout, @@SESSION.sql_notes, @@SESSION.max_error_count"
	)[0]
	set_settings = "SET SESSION lock_wait_timeout = %s, sql_notes = %s, max_error_count = %s"
	# Record DROP notes even if the session normally suppresses them.
	frappe.db.sql(set_settings, (LOCK_WAIT_SECONDS, 1, 64))
	completed = False
	try:
		tables_dropped = sum(_drop_table(doctype) for doctype in doctypes)
		completed = True
	finally:
		try:
			frappe.db.sql(set_settings, previous_settings)
		except Exception:
			# Preserve the original DROP error if the connection failed.
			if completed:
				raise
	return tables_dropped


def _drop_table(doctype):
	drop = DROP_STATEMENTS[doctype]
	retry_errors = (frappe.QueryTimeoutError, frappe.QueryDeadlockError)
	# Metadata is already committed. In v16, sql_ddl can leave transaction control changed on error.
	try:
		frappe.db.sql(drop)
	except retry_errors:
		sleep(LOCK_RETRY_SECONDS)
		try:
			frappe.db.sql(drop)
		except retry_errors as exc:
			cause = "lock wait timed out" if isinstance(exc, frappe.QueryTimeoutError) else "deadlock"
			raise RuntimeError(
				f"Could not drop tab{doctype} after retry ({cause}). Stop the workers, then run migrate again."
			) from exc
	# DROP TABLE IF EXISTS reports an absent table as a note.
	return not any(code == UNKNOWN_TABLE for _, code, _ in frappe.db.sql("SHOW WARNINGS"))


def _purge_redis(key_root=REDIS_KEY_ROOT, families=REDIS_FAMILIES):
	removed = 0
	try:
		cache = frappe.cache
		site_root = cache.make_key(key_root)
		# The site prefix is literal, even if the database name includes Redis glob characters.
		match_root = re.sub(rb"([\\*?\[\]])", rb"\\\1", site_root)
		batch = []
		for family in families:
			pattern = match_root + family.encode()
			for key in cache.scan_iter(match=pattern, count=REDIS_BATCH_SIZE):
				if family == ACTOR_FAMILY and not ACTOR_KEY.match(key[len(site_root) :]):
					continue
				batch.append(key)
				if len(batch) == REDIS_BATCH_SIZE:
					removed += _unlink(cache, batch)
					batch.clear()
		if batch:
			removed += _unlink(cache, batch)
	except RedisError as exc:
		frappe.log_error(
			title="Payment Calendar R3: Redis purge skipped",
			message=f"The Redis purge stopped with {type(exc).__name__}. Some retired keys may remain.",
		)
	return removed


def _unlink(cache, keys):
	try:
		return cache.unlink(*keys)
	except ResponseError as exc:
		if not str(exc).lower().startswith("unknown command "):
			raise
		return cache.delete(*keys)
