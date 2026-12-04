"""Repair legacy chat File owners with a durable audit and a guarded revert.

The hourly sweep saves its cursor between batches and resumes it on the next
run. After the 14-day window, it stops scanning when a full pass ends with no
changes across all its runs.
"""

import hashlib
import json
import os
import re
import tempfile
import time
import traceback
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta
from pathlib import Path

import frappe
from frappe.query_builder.functions import Coalesce
from frappe.utils import get_datetime, now_datetime
from pypika.terms import Case, Criterion, ValueWrapper

AUDIT_DIR = None  # Test seam. Resolve the real path in the current site's context.
CONTROL = "__jarvis_cfof"
SCAN = 500
PATCH_BUDGET = 240
SWEEP_BUDGET = 600
SWEEP_DAYS = 14
ADMIN = "Administrator"
BATCH_FAILED = "Chat file owner fix: batch failed"
STATE_REBUILT = "Chat file owner fix: state rebuilt"
PATCH_FAILED = "Chat file owner fix: patch failed"
SWEEP_FAILED = "Chat file owner fix: sweep failed"
ALERTS = {
	"held": "Chat file owner fix: held",
	"late": "Chat file owner fix: new wrong-owner rows after the fix",
	"public": "Chat file owner fix: public files",
	"repeated": "Chat file owner fix: repeated failure",
}

# These queries are for owners to run by hand.
READ_ONLY_SQL = {
	"D1": """SELECT COALESCE(f.owner,'') AS old_owner, c.owner AS new_owner, COUNT(*) AS n, SUM(f.is_private = 0) AS public_n FROM `tabFile` f JOIN `tabJarvis Chat Message` m ON m.name = f.attached_to_name JOIN `tabJarvis Conversation` c ON c.name = m.conversation JOIN `tabUser` u ON u.name = c.owner WHERE f.attached_to_doctype = 'Jarvis Chat Message' AND f.attached_to_name IS NOT NULL AND COALESCE(f.is_folder,0) = 0 AND c.owner NOT IN ('', 'Guest') AND COALESCE(f.owner,'') NOT IN (c.owner, 'Administrator') GROUP BY COALESCE(f.owner,''), c.owner""",
	"D2": """SELECT c.owner AS new_owner, COUNT(*) AS n, SUM(c.collaboration_active = 1) AS collaborative_n FROM `tabFile` f JOIN `tabJarvis Chat Message` m ON m.name = f.attached_to_name JOIN `tabJarvis Conversation` c ON c.name = m.conversation JOIN `tabUser` u ON u.name = c.owner WHERE f.attached_to_doctype = 'Jarvis Chat Message' AND f.attached_to_name IS NOT NULL AND COALESCE(f.is_folder,0) = 0 AND c.owner NOT IN ('', 'Guest', 'Administrator') AND f.owner = 'Administrator' GROUP BY c.owner""",
	"D3": """SELECT COALESCE(f.owner,'') AS old_owner, COALESCE(c.owner,'') AS conv_owner, COUNT(*) AS n FROM `tabFile` f JOIN `tabJarvis Chat Message` m ON m.name = f.attached_to_name JOIN `tabJarvis Conversation` c ON c.name = m.conversation LEFT JOIN `tabUser` u ON u.name = c.owner WHERE f.attached_to_doctype = 'Jarvis Chat Message' AND f.attached_to_name IS NOT NULL AND COALESCE(f.is_folder,0) = 0 AND (u.name IS NULL OR COALESCE(c.owner,'') IN ('', 'Guest')) AND COALESCE(f.owner,'') <> 'Administrator' GROUP BY COALESCE(f.owner,''), COALESCE(c.owner,'')""",
	"D4": """SELECT COALESCE(f.owner,'') AS old_owner, COUNT(*) AS n FROM `tabFile` f LEFT JOIN `tabJarvis Chat Message` m ON m.name = f.attached_to_name LEFT JOIN `tabJarvis Conversation` c ON c.name = m.conversation WHERE f.attached_to_doctype = 'Jarvis Chat Message' AND f.attached_to_name IS NOT NULL AND COALESCE(f.is_folder,0) = 0 AND (m.name IS NULL OR c.name IS NULL) AND COALESCE(f.owner,'') <> 'Administrator' GROUP BY COALESCE(f.owner,'')""",
	"D5": """SELECT f.name, COALESCE(f.owner,'') AS owner, f.file_url, f.creation FROM `tabFile` f WHERE f.attached_to_doctype = 'Jarvis Chat Message' AND f.attached_to_name IS NOT NULL AND COALESCE(f.is_folder,0) = 0 AND f.is_private = 0""",
	"D6": """SELECT s.name, s.share_name, s.user, s.everyone, s.owner AS shared_by, COALESCE(f.owner,'') AS file_owner FROM `tabDocShare` s JOIN `tabFile` f ON f.name = s.share_name WHERE s.share_doctype = 'File' AND f.attached_to_doctype = 'Jarvis Chat Message' AND f.attached_to_name IS NOT NULL AND COALESCE(f.is_folder,0) = 0""",
	"D7": """SELECT DISTINCT g.name, COALESCE(g.owner,'') AS owner, g.attached_to_doctype, g.attached_to_name, g.creation, g.is_private FROM `tabFile` g JOIN `tabFile` f ON f.file_url = g.file_url AND f.attached_to_doctype = 'Jarvis Chat Message' AND f.attached_to_name IS NOT NULL AND COALESCE(f.is_folder,0) = 0 LEFT JOIN `tabJarvis Chat Message` m ON m.name = f.attached_to_name LEFT JOIN `tabJarvis Conversation` c ON c.name = m.conversation LEFT JOIN `tabUser` u ON u.name = c.owner AND c.owner NOT IN ('', 'Guest') WHERE g.name <> f.name AND COALESCE(f.owner,'') <> COALESCE(u.name,'Administrator') AND COALESCE(g.owner,'') NOT IN ('Administrator', COALESCE(u.name,'Administrator'))""",
}

_SCOPE = "f.attached_to_doctype = 'Jarvis Chat Message' AND f.attached_to_name IS NOT NULL AND COALESCE(f.is_folder,0) = 0"
_KEYSET = """
	AND (f.attached_to_name > %(attached)s
	     OR (f.attached_to_name = %(attached)s AND f.name > %(name)s))
"""
_FLAG_COLUMNS = f"""
	SELECT f.name, f.owner, f.creation, f.modified, f.modified_by, f.is_private, f.file_url,
		f.content_hash, f.is_folder, f.attached_to_doctype, f.attached_to_name, ({_SCOPE}) AS in_scope,
		(f.owner <=> c.owner) AS owner_eq, (f.owner = 'Administrator') AS owner_admin,
		(m.name IS NOT NULL) AS has_msg, (c.name IS NOT NULL) AS has_conv,
		(u.name IS NOT NULL AND c.owner NOT IN ('', 'Guest')) AS conv_owner_ok,
		c.owner AS conv_owner, COALESCE(c.collaboration_active, 0) AS collab
"""
_FLAG_JOINS = """
	LEFT JOIN `tabJarvis Chat Message` m ON m.name = f.attached_to_name
	LEFT JOIN `tabJarvis Conversation` c ON c.name = m.conversation
	LEFT JOIN `tabUser` u ON u.name = c.owner
"""
_RUN_ID = re.compile(r"[0-9]{8}T[0-9]{12}-[0-9a-f]{6}")


class _AuditError(OSError):
	pass


def classify(row, first_apply_at=None):
	"""Return the first class and the new owner, if the class needs a change."""
	if not row.has_msg or not row.has_conv:
		recent = _created_since(row, first_apply_at and first_apply_at + timedelta(days=1))
		return "KO", None if row.owner_admin or recent else ADMIN
	if not row.conv_owner_ok:
		recent_and_equal = row.owner_eq and _created_since(row, first_apply_at)
		return "KX", None if row.owner_admin or recent_and_equal else ADMIN
	if row.owner_eq:
		return "K0", None
	return ("KA" if row.owner_admin else "KW"), row.conv_owner


def dry_run(limit_names=None):
	first_apply_at = _first_apply_at()
	counts = dict.fromkeys(("KO", "KX", "K0", "KA", "KW"), 0)
	report = {
		"counts": counts,
		"changes": counts.copy(),
		"shares_remove": [],
		"shares_keep": [],
		"public": [],
		"samples": {kind: [] for kind in counts},
	}
	residuals = {}
	cursor = None
	while rows := _scan(cursor, limit_names):
		by_file = _classified(rows, first_apply_at)
		shares = _read_shares(by_file)
		for name, (row, kind, owner) in by_file.items():
			counts[kind] += 1
			if len(report["samples"][kind]) < 10:
				report["samples"][kind].append(name)
			if owner:
				report["changes"][kind] += 1
				_list_residuals(residuals, row, owner)
			if row.is_private == 0:
				report["public"].append(_public_details(row, kind))
			for share in shares[name]:
				remove = owner and kind != "KA" and share.remove_grant
				report["shares_remove" if remove else "shares_keep"].append(
					{k: v for k, v in share.items() if k != "remove_grant"}
				)
		cursor = (rows[-1].attached_to_name, rows[-1].name)
	report["residual_readers"] = _with_residual_shares(residuals)
	return report


def apply(budget_s=PATCH_BUDGET, limit_names=None):
	_require_administrator()
	try:
		deadline = _monotonic() + budget_s
		if _control("hold"):
			return {"stopped": "held", "changed": 0}
		frappe.db.rollback()
		with _site_lock() as lock:
			if not lock:
				return {"stopped": "busy", "changed": 0}
			if _control("hold"):
				return {"stopped": "held", "changed": 0}
			state = _load_state(rebuild=True)
			run = _apply_locked(state, lock, deadline, limit_names)
	except Exception:
		_log_failure(BATCH_FAILED, traceback.format_exc())
		return {"stopped": "error", "changed": 0}
	if run["stopped"] == "lock_lost":
		try:
			_remember_lock_loss(run)
		except Exception:
			_log_failure(BATCH_FAILED, traceback.format_exc())
	return run


def run_job():
	"""Run the repair queued by the migration patch."""
	try:
		# Frappe can fall back to calling the job inline if Redis is down during migrate.
		if frappe.flags.in_migrate or _config_hold():
			return {"stopped": "held", "changed": 0}
		return apply(budget_s=PATCH_BUDGET)
	except Exception:
		_log_failure(PATCH_FAILED, traceback.format_exc())
		return {"stopped": "error", "changed": 0}


def status():
	first_apply_at = _first_apply_at()
	state = _load_state()
	report = dry_run()
	late_rows = Counter()
	residuals = {}
	audited = {}
	confirmed = {run["run_id"]: run.get("committed_batch", 0) for run in state["runs"]}
	for run_id in sorted(_audit_runs()):
		for record in _records(run_id):
			if record.batch > confirmed.get(run_id, 0) and not _matches_update(record):
				continue
			row = frappe._dict(
				name=record.file, owner=record.old_owner, file_url=record.file_url, creation=record.creation
			)
			_list_residuals(residuals, row, record.new_owner)
			audited[record.file] = record
			if _is_late(record, first_apply_at):
				late_rows[get_datetime(record.at).date().isoformat()] += 1
	hold = _control("hold")
	return {
		"first_apply_at": first_apply_at,
		"hold": json.loads(hold) if hold else None,
		"site_config_hold": _config_hold(),
		"state": state,
		"runs": state["runs"],
		"counts": report["counts"],
		"changes": report["changes"],
		"public": report["public"],
		"late_rows": dict(late_rows),
		"residual_readers": _with_residual_shares(residuals),
		"residual_shares": _residual_shares(audited),
	}


def revert(run_id=None, all=False, dry_run=True):
	_require_administrator()
	if bool(run_id) == bool(all) or (run_id and not _RUN_ID.fullmatch(run_id)):
		raise ValueError("Specify one run_id or all=True.")
	if dry_run:
		return _revert_runs(run_id, dry_run=True)
	if run_id:
		_require_revertible(run_id)
	hold = json.dumps({"by": ADMIN, "at": str(_now()), "run_id": run_id or "all"})
	_write_control("hold", hold)
	with _rollback_on_error():
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- publish hold before waiting for lock
	with _site_lock(timeout=900) as lock:
		if not lock:
			return {"stopped": "busy"}
		# Resume may have cleared the hold before this revert took the lock.
		if not _control("hold"):
			_write_control("hold", hold)
		with _rollback_on_error():
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- publish hold again under lock
		return _revert_runs(run_id, dry_run=False, lock=lock)


def resume():
	_require_administrator()
	with _site_lock() as lock:
		if not lock:
			raise RuntimeError("The chat file owner fix is busy.")
		frappe.db.delete("DefaultValue", {"parent": CONTROL, "defkey": "hold"})
		frappe.cache_manager.clear_defaults_cache(CONTROL)
		with _rollback_on_error():
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- clear hold before releasing lock


def sweep(limit_names=None):
	"""Run from the hourly long queue until a clean full pass after the window."""
	try:
		with _site_lock() as lock:
			if not lock:
				return
			state = _load_state()
			hold = "site config" if _config_hold() else "revert" if _control("hold") else None
			if hold:
				_alert(state, "held", f"The {hold} hold is set.", days=7)
				return
			first_apply_at = _first_apply_at()
			if first_apply_at and _clean_pass_finished_after(
				state, first_apply_at + timedelta(days=SWEEP_DAYS)
			):
				return
		result = apply(budget_s=SWEEP_BUDGET, limit_names=limit_names)
		_sweep_alerts(result, limit_names)
	except Exception:
		_log_failure(SWEEP_FAILED, traceback.format_exc())


def _clean_pass_finished_after(state, cutoff):
	if state["cursor"] is not None or not state["runs"]:
		return False
	last = state["runs"][-1]
	if last["stopped"] != "done" or not last.get("completed") or get_datetime(last["completed"]) <= cutoff:
		return False
	for run in reversed(state["runs"]):
		if run["changed"] or run["stopped"] not in {"done", "budget", "held"}:
			return False
		if run["full_pass"]:
			return True
	return False


def _apply_locked(state, lock, deadline, limit_names):
	first_apply_at = _first_apply_at()
	if first_apply_at is None:
		_write_control("first_apply_at", str(_now()))
		with _rollback_on_error():
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist first apply time before scanning
		first_apply_at = _first_apply_at()
	run = {
		"run_id": _new_run_id(state),
		"started": str(_now()),
		"stopped": "running",
		"changed": 0,
		"full_pass": state["cursor"] is None,
		"committed_batch": 0,
		"late_rows": 0,
	}
	state["runs"].append(run)
	try:
		_run_batches(state, run, lock, first_apply_at, deadline, limit_names)
	except _AuditError:
		run["stopped"] = "audit_error"
		_log_failure(BATCH_FAILED, _batch_error(state, run))
	except Exception:
		run["stopped"] = "error"
		_log_failure(BATCH_FAILED, _batch_error(state, run))
	try:
		if _lock_held(lock):
			_save_state(state)
	except Exception:
		run["stopped"] = "error"
		_log_failure(BATCH_FAILED, _batch_error(state, run))
	with suppress(Exception):
		frappe.logger("jarvis").info("Chat file owner fix: %s", run)
	return run


def _run_batches(state, run, lock, first_apply_at, deadline, limit_names):
	while True:
		if _control("hold"):
			run["stopped"] = "held"
			return
		if not _lock_held(lock):
			run["stopped"] = "lock_lost"
			return
		if _monotonic() >= deadline:
			run["stopped"] = "budget"
			return
		rows = _scan(state["cursor"], limit_names)
		candidates = [name for name, (_, _, owner) in _classified(rows, first_apply_at).items() if owner]
		# End the scan snapshot. The first consistent read after the PK locks
		# must see changes that committed before those locks were acquired.
		frappe.db.rollback()
		if not rows:
			break
		batch = run["committed_batch"] + 1
		records = _prepare_batch(run["run_id"], batch, candidates, first_apply_at)
		if not _lock_held(lock):
			frappe.db.rollback()
			run["stopped"] = "lock_lost"
			return
		_commit_batch(run["run_id"], records)
		run["committed_batch"] = batch
		run["changed"] += len(records)
		late = [record for record in records if _is_late(record, first_apply_at)]
		run["late_rows"] += len(late)
		if late:
			run["last_late_at"] = str(late[-1].at)
		state["cursor"] = (rows[-1].attached_to_name, rows[-1].name)
		if not _lock_held(lock):
			run["stopped"] = "lock_lost"
			return
		_save_state(state)
		if len(rows) < SCAN:
			break
	state["cursor"] = None
	run["stopped"] = "done"
	run["completed"] = str(_now())


def _prepare_batch(run_id, batch, names, first_apply_at):
	if not names:
		return []
	locked = _lock_files(names)
	rows = _read_locked_files(locked)
	classified = {
		name: decision
		for name, decision in _classified(rows, first_apply_at).items()
		if decision[0].in_scope and decision[2]
	}
	shares = _read_shares(classified, lock=True)
	now = _now()
	records = []
	for name, (row, kind, owner) in classified.items():
		removed, kept = [], []
		for share in shares[name]:
			if share.pop("remove_grant", False):
				removed.append(share)
			else:
				kept.append(share.name)
		modified = max(now, get_datetime(row.modified) + timedelta(microseconds=1)) if row.modified else now
		records.append(
			frappe._dict(
				run_id=run_id,
				batch=batch,
				at=now,
				file=name,
				file_url=row.file_url,
				old_owner=row.owner,
				new_owner=owner,
				old_modified=row.modified,
				new_modified=modified,
				old_modified_by=row.modified_by,
				creation=row.creation,
				is_private=row.is_private,
				removed_shares=removed,
				kept_shares=kept,
				**{"class": kind},
			)
		)
	return records


def _commit_batch(run_id, records):
	if records:
		try:
			_append_audit(run_id, records)
		except OSError as error:
			raise _AuditError("Could not sync the chat File owner audit.") from error
	for record in records:
		# MariaDB's null-safe compare-and-set also matches a missing old owner.
		frappe.db.sql(
			"""UPDATE `tabFile` SET owner = %s, modified = %s,
				modified_by = 'Administrator' WHERE name = %s AND owner <=> %s""",
			(record.new_owner, record.new_modified, record.file, record.old_owner),
		)
		if frappe.db._cursor.rowcount != 1:
			raise RuntimeError(f"Owner changed after locking File {record.file}")
		if record.removed_shares:
			frappe.db.delete("DocShare", {"name": ["in", [share.name for share in record.removed_shares]]})
		frappe.clear_document_cache("File", record.file)
	with _rollback_on_error():
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- commit each batch after syncing its audit


def _scan(cursor, limit_names):
	if limit_names is None:
		return _scan_with_index(cursor)
	if not limit_names:
		return []
	file, query = _file_flags()
	query = query.where(_in_scope(file) & file.name.isin(tuple(limit_names)))
	if cursor is not None:
		attached, name = cursor
		query = query.where(
			(file.attached_to_name > attached) | ((file.attached_to_name == attached) & (file.name > name))
		)
	return query.orderby(file.attached_to_name, file.name).limit(SCAN).run(as_dict=True)


def _scan_with_index(cursor):
	values = {"scan": SCAN}
	keyset = ""
	if cursor is not None:
		keyset = _KEYSET
		values.update(attached=cursor[0], name=cursor[1])
	# Keep the File index hint so MariaDB uses range access from the keyset cursor.
	return frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- fixed scan clauses, all cursor values bound
		f"{_FLAG_COLUMNS} FROM `tabFile` f FORCE INDEX (attached_to_doctype_attached_to_name_index)"
		f"{_FLAG_JOINS} WHERE {_SCOPE}{keyset} ORDER BY f.attached_to_name, f.name LIMIT %(scan)s",
		values,
		as_dict=True,
	)


def _in_scope(file):
	return (
		(file.attached_to_doctype == "Jarvis Chat Message")
		& file.attached_to_name.notnull()
		& (Coalesce(file.is_folder, 0) == 0)
	)


def _file_flags():
	file = frappe.qb.DocType("File")
	message = frappe.qb.DocType("Jarvis Chat Message")
	conversation = frappe.qb.DocType("Jarvis Conversation")
	user = frappe.qb.DocType("User")
	# Coalesce with NULL lets PyPika alias a compound predicate and keeps its value.
	query = (
		frappe.qb.from_(file)
		.left_join(message)
		.on(message.name == file.attached_to_name)
		.left_join(conversation)
		.on(conversation.name == message.conversation)
		.left_join(user)
		.on(user.name == conversation.owner)
		.select(
			file.name,
			file.owner,
			file.creation,
			file.modified,
			file.modified_by,
			file.is_private,
			file.file_url,
			file.content_hash,
			file.is_folder,
			file.attached_to_doctype,
			file.attached_to_name,
			Coalesce(_in_scope(file), None).as_("in_scope"),
			_null_safe_equal(file.owner, conversation.owner).as_("owner_eq"),
			(file.owner == ADMIN).as_("owner_admin"),
			message.name.notnull().as_("has_msg"),
			conversation.name.notnull().as_("has_conv"),
			Coalesce(user.name.notnull() & conversation.owner.notin(("", "Guest")), None).as_(
				"conv_owner_ok"
			),
			conversation.owner.as_("conv_owner"),
			Coalesce(conversation.collaboration_active, 0).as_("collab"),
		)
	)
	return file, query


def _null_safe_equal(left, right):
	return Coalesce((left == right) | (left.isnull() & right.isnull()), 0)


def _matches_value(field, value):
	return field.isnull() if value is None else field == value


def _classified(rows, first_apply_at):
	return {row.name: (row, *classify(row, first_apply_at)) for row in rows}


def _lock_files(names):
	file = frappe.qb.DocType("File")
	return (
		frappe.qb.from_(file)
		.force_index("PRIMARY")
		.select(file.name)
		.where(file.name.isin(tuple(names)))
		.orderby(file.name)
		.for_update()
		.run(pluck=True)
	)


def _read_locked_files(names):
	if not names:
		return []
	file, query = _file_flags()
	return query.where(file.name.isin(tuple(names))).orderby(file.name).run(as_dict=True)


def _read_shares(classified, *, lock=False):
	shares = defaultdict(list)
	if not classified:
		return shares
	owners = {name: owner for name, (_, kind, owner) in classified.items() if kind != "KA" and owner}
	table = frappe.qb.DocType("DocShare")
	scoped = frappe.qb.from_(table).where(
		(table.share_doctype == "File") & table.share_name.isin(tuple(classified))
	)
	if lock:
		keys = scoped.select(table.name, table.share_name).run(as_dict=True)
		lock_names = [key.name for key in keys if key.share_name in owners]
		for key in keys:
			if key.share_name not in owners:
				shares[key.share_name].append(key)
		if not lock_names:
			return shares
		query = (
			frappe.qb.from_(table)
			.force_index("PRIMARY")
			.where(table.name.isin(lock_names))
			.orderby(table.name)
			.for_update()
		)
	else:
		query = scoped
	remove_grant = ValueWrapper(False)
	if owners:
		new_owner = Case()
		for name, owner in owners.items():
			new_owner = new_owner.when(table.share_name == name, owner)
		remove_grant = Coalesce((table.everyone == 1) | (_null_safe_equal(table.user, new_owner) == 0), None)
	for share in query.select(table.star, remove_grant.as_("remove_grant")).run(as_dict=True):
		if share.share_doctype == "File" and share.share_name in classified:
			share.remove_grant = share.share_name in owners and share.remove_grant
			shares[share.share_name].append(share)
	return shares


def _public_details(row, kind):
	same_hash = frappe.db.count("File", {"content_hash": row.content_hash}) if row.content_hash else 0
	return {
		"name": row.name,
		"owner": row.owner,
		"file_url": row.file_url,
		"creation": row.creation,
		"class": kind,
		"same_hash_count": same_hash,
		"versions": frappe.get_all(
			"Version",
			filters={"ref_doctype": "File", "docname": row.name},
			fields=["name", "owner", "creation", "data"],
			order_by="creation",
		),
	}


def _list_residuals(result, row, owner):
	if not row.file_url:
		return
	file = frappe.qb.DocType("File")
	query = (
		frappe.qb.from_(file)
		.select(
			file.name,
			file.owner,
			file.attached_to_doctype,
			file.attached_to_name,
			file.creation,
			file.is_private,
			(file.creation > row.creation).as_("newer"),
			Coalesce(_matches_value(file.owner, row.owner), 0).as_("was_old_owner"),
		)
		.where(
			(file.file_url == row.file_url)
			& (file.name != row.name)
			& Coalesce(file.owner, "").notin((ADMIN, owner))
		)
	)
	for other in query.run(as_dict=True):
		pair = {
			"file": row.name,
			"newer": bool(other.pop("newer")),
			"was_old_owner": bool(other.pop("was_old_owner")),
		}
		if other.name not in result:
			result[other.name] = {**other, "matches": []}
		matches = result[other.name]["matches"]
		if pair not in matches:
			matches.append(pair)


def _with_residual_shares(residuals):
	for row in residuals.values():
		row["shares"] = frappe.get_all(
			"DocShare", filters={"share_doctype": "File", "share_name": row["name"]}, fields=["*"]
		)
	return list(residuals.values())


def _residual_shares(audited):
	share = frappe.qb.DocType("DocShare").as_("s")
	file = frappe.qb.DocType("File").as_("f")
	out = []
	for name, record in audited.items():
		if record["class"] == "KA":
			continue
		out.extend(
			frappe.qb.from_(share)
			.join(file)
			.on(file.name == share.share_name)
			.select(share.star)
			.where(
				(share.share_doctype == "File")
				& (share.share_name == name)
				& _matches_value(file.owner, record.new_owner)
				& ((share.everyone == 1) | (Coalesce(_matches_value(share.user, record.new_owner), 0) == 0))
			)
			.run(as_dict=True)
		)
	return out


def _revert_runs(run_id, *, dry_run, lock=None):
	if run_id:
		_require_revertible(run_id)
	runs = sorted(_audit_runs(), reverse=True)
	reports = []
	later = set()
	for source in runs:
		if _marker(source).exists():
			continue
		records = list(_records(source))
		if not run_id or source == run_id:
			report = {"run_id": source, "restored": [], "skipped": {}}
			for record in reversed(records):
				if not dry_run and not _lock_held(lock):
					return {"stopped": "lock_lost", "runs": [*reports, report]}
				reason = "later run" if record.file in later else _revert_record(record, dry_run)
				if reason:
					report["skipped"][record.file] = reason
				else:
					report["restored"].append(record.file)
			if not dry_run:
				_write_json(_marker(source), report)
			reports.append(report)
			if source == run_id:
				break
			if not dry_run:
				later.update(report["skipped"])
				continue
		later.update(record.file for record in records)
	return {"stopped": "done", "dry_run": bool(dry_run), "runs": reports}


def _revert_record(record, dry_run):
	try:
		if not dry_run and not _lock_files([record.file]):
			return "changed since"
		if not _matches_update(record):
			return "changed since"
		shares = record.removed_shares
		if any(share["share_doctype"] != "File" or share["share_name"] != record.file for share in shares):
			return "invalid audit share"
		if shares and _share_conflict(record.file, shares, lock=not dry_run):
			return "share conflict"
		if dry_run:
			return None
		# MariaDB's null-safe compare-and-set checks the audited owner and timestamp.
		frappe.db.sql(
			"""UPDATE `tabFile` SET owner = %s, modified = %s, modified_by = %s
				WHERE name = %s AND owner <=> %s AND modified <=> %s""",
			(
				record.old_owner,
				record.old_modified,
				record.old_modified_by,
				record.file,
				record.new_owner,
				record.new_modified,
			),
		)
		if frappe.db._cursor.rowcount != 1:
			return "changed since"
		if shares:
			_restore_shares(shares)
		frappe.clear_document_cache("File", record.file)
		with _rollback_on_error():
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist this file and its restored shares together
		return None
	except Exception as error:
		if frappe.db.is_primary_key_violation(error) or frappe.db.is_unique_key_violation(error):
			return "share conflict"
		raise
	finally:
		if not dry_run:
			frappe.db.rollback()


def _restore_shares(shares):
	columns = frappe.db.get_table_columns("DocShare")
	table = frappe.qb.DocType("DocShare")
	for share in shares:
		fields = [column for column in columns if column in share]
		if len(fields) != len(share):
			raise ValueError("The audit has a DocShare field that is not in this site's schema.")
		frappe.qb.into(table).columns(*fields).insert(*(share[field] for field in fields)).run()


def _share_conflict(name, shares, *, lock):
	table = frappe.qb.DocType("DocShare")
	clauses = [
		(table.everyone == 1)
		if share["everyone"] == 1
		else (Coalesce(table.everyone, 0) != 1) & _matches_value(table.user, share["user"])
		for share in shares
	]
	logical = (
		frappe.qb.from_(table)
		.select(table.name)
		.where((table.share_doctype == "File") & (table.share_name == name) & Criterion.any(clauses))
	)
	by_name = (
		frappe.qb.from_(table)
		.force_index("PRIMARY")
		.select(table.name)
		.where(table.name.isin([share["name"] for share in shares]))
	)
	if lock:
		logical, by_name = logical.for_update(), by_name.for_update()
	return bool(logical.run() or by_name.run())


def _matches_update(record):
	file = frappe.qb.DocType("File")
	return bool(
		frappe.qb.from_(file)
		.select(ValueWrapper(1))
		.where(
			(file.name == record.file)
			& _matches_value(file.owner, record.new_owner)
			& _matches_value(file.modified, record.new_modified)
			& _in_scope(file)
		)
		.run()
	)


def _remember_lock_loss(run):
	# A lost connection cannot save state. If the lock is free again, record
	# the result without overwriting another run's cursor or alerts.
	with _site_lock() as lock:
		if not lock:
			return
		state = _load_state()
		runs = {entry["run_id"]: entry for entry in state["runs"]}
		runs[run["run_id"]] = run
		state["runs"] = sorted(runs.values(), key=lambda entry: entry["run_id"])
		_save_state(state)


def _sweep_alerts(result, limit_names):
	if not result.get("run_id"):
		return
	with _site_lock() as lock:
		if not lock:
			return
		state = _load_state()
		cutoff = _now() - timedelta(days=1)
		if any(
			run.get("last_late_at") and get_datetime(run["last_late_at"]) >= cutoff for run in state["runs"]
		):
			_alert(state, "late", "New wrong-owner rows after the fix. Check for processes running old code.")
		if _has_public_files(limit_names):
			_alert(state, "public", "Public chat Files need owner review. See status().")
		runs = state["runs"][-2:]
		if len(runs) == 2 and all(run["stopped"] in {"error", "lock_lost"} for run in runs):
			_alert(state, "repeated", "Two runs stopped with an error or lost lock. See status().")


def _has_public_files(limit_names):
	if limit_names is not None and not limit_names:
		return False
	file = frappe.qb.DocType("File")
	query = frappe.qb.from_(file).select(ValueWrapper(1)).where(_in_scope(file) & (file.is_private == 0))
	if limit_names is not None:
		query = query.where(file.name.isin(tuple(limit_names)))
	return bool(query.limit(1).run())


def _alert(state, kind, message, *, days=1):
	now = _now()
	last_at = state["alerts"].get(kind)
	if not last_at or get_datetime(last_at) <= now - timedelta(days=days):
		frappe.log_error(title=ALERTS[kind], message=message)
		with _rollback_on_error():
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist alert before saving its timestamp
		state["alerts"][kind] = str(now)
		_save_state(state)


def _require_administrator():
	if frappe.session.user != ADMIN:
		raise frappe.PermissionError("Only Administrator can change the chat file owner fix.")


def _config_hold():
	return bool(frappe.conf.get("jarvis_hold_chat_file_owner_fix"))


def _control(key):
	return frappe.db.get_value("DefaultValue", {"parent": CONTROL, "defkey": key}, "defvalue", cache=False)


def _write_control(key, value):
	update = (
		"defvalue = defvalue"
		if key == "first_apply_at"
		else "defvalue = VALUES(defvalue), modified = VALUES(modified)"
	)
	now = _now()
	# MariaDB's duplicate-key clause writes a hold or keeps the first apply time.
	frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- fixed duplicate-key clauses, all values bound
		f"""INSERT INTO `tabDefaultValue`
			(name, parent, parenttype, parentfield, defkey, defvalue, creation, modified, owner, modified_by)
			VALUES (%s, %s, %s, 'system_defaults', %s, %s, %s, %s, 'Administrator', 'Administrator')
			ON DUPLICATE KEY UPDATE {update}""",
		(f"{CONTROL}_{key}", CONTROL, CONTROL, key, value, now, now),
	)
	frappe.cache_manager.clear_defaults_cache(CONTROL)


def _first_apply_at():
	value = _control("first_apply_at")
	return get_datetime(value) if value else None


def _created_since(row, cutoff):
	return bool(cutoff and row.creation and get_datetime(row.creation) >= cutoff)


def _is_late(record, first_apply_at):
	return bool(
		record["class"] in {"KW", "KA"}
		and first_apply_at
		and record.creation
		and get_datetime(record.creation) > first_apply_at
	)


def _lock_name():
	digest = hashlib.sha1(frappe.db.cur_db_name.encode()).hexdigest()[:16]
	return f"jarvis_cfof_{digest}"


@contextmanager
def _site_lock(timeout=0):
	name = _lock_name()
	connection = frappe.db.get_connection()
	won = None
	try:
		with connection.cursor() as cursor:
			# GET_LOCK acquires the site lock on this dedicated MariaDB connection.
			cursor.execute("SELECT GET_LOCK(%s, %s), CONNECTION_ID()", (name, timeout))
			won, connection_id = cursor.fetchone()
		yield (connection, name, connection_id) if won == 1 else None
	finally:
		if won == 1:
			with suppress(Exception), connection.cursor() as cursor:
				# RELEASE_LOCK releases the named lock on the connection that owns it.
				cursor.execute("SELECT RELEASE_LOCK(%s)", (name,))
		with suppress(Exception):
			connection.close()


def _lock_held(lock):
	connection, name, connection_id = lock
	try:
		with connection.cursor() as cursor:
			# IS_USED_LOCK verifies the dedicated connection still owns the named lock.
			cursor.execute("SELECT IS_USED_LOCK(%s)", (name,))
			return cursor.fetchone()[0] == connection_id
	except Exception:
		return False


def _batch_error(state, run):
	return f"Run {run['run_id']}, cursor {state['cursor']}:\n{traceback.format_exc()}"


@contextmanager
def _rollback_on_error():
	try:
		yield
	except Exception:
		with suppress(Exception):
			frappe.db.rollback()
		raise


def _log_failure(title, message):
	# A broken database or logger must not stop migrate or the scheduler.
	with suppress(Exception):
		frappe.db.rollback()
	with suppress(Exception):
		frappe.log_error(title=title, message=message)
		with _rollback_on_error():
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist failure after rollback
	with suppress(Exception):
		frappe.logger("jarvis").error("%s\n%s", title, message)


def _now():
	return now_datetime()


def _monotonic():
	return time.monotonic()


def _audit_dir():
	return Path(AUDIT_DIR or frappe.get_site_path("private", "jarvis_datafix", "chat_file_owner"))


def _load_state(*, rebuild=False):
	try:
		state = json.loads((_audit_dir() / "state.json").read_text())
		if (
			isinstance(state, dict)
			and {"cursor", "runs", "alerts"} <= state.keys()
			and (
				state["cursor"] is None
				or (
					isinstance(state["cursor"], list)
					and len(state["cursor"]) == 2
					and all(isinstance(part, str) for part in state["cursor"])
				)
			)
			and isinstance(state["runs"], list)
			and all(
				isinstance(run, dict)
				and isinstance(run.get("run_id"), str)
				and _RUN_ID.fullmatch(run["run_id"])
				and isinstance(run.get("started"), str)
				and isinstance(run.get("stopped"), str)
				and isinstance(run.get("changed"), int)
				and isinstance(run.get("full_pass"), bool)
				for run in state["runs"]
			)
			and isinstance(state["alerts"], dict)
		):
			return state
	except (OSError, ValueError):
		pass
	if rebuild and (_first_apply_at() is not None or _audit_runs()):
		frappe.log_error(title=STATE_REBUILT, message="The scan cursor and run state were reset.")
		with _rollback_on_error():
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist state recovery warning before scanning
	return {"cursor": None, "runs": [], "alerts": {}}


def _save_state(state):
	_write_json(_audit_dir() / "state.json", state)


def _audit_runs():
	return [path.stem for path in _audit_dir().glob("*.jsonl") if _RUN_ID.fullmatch(path.stem)]


def _new_run_id(state):
	previous = max([*(run["run_id"] for run in state["runs"]), *_audit_runs()], default="")
	now = _now()
	if previous:
		last_time = datetime.strptime(previous.split("-")[0], "%Y%m%dT%H%M%S%f")
		now = max(now, last_time + timedelta(microseconds=1))
	return f"{now:%Y%m%dT%H%M%S%f}-{uuid.uuid4().hex[:6]}"


def _records(run_id):
	with (_audit_dir() / f"{run_id}.jsonl").open(encoding="utf-8") as file:
		for line in file:
			# A crash during append can leave one incomplete, uncommitted line.
			if line.endswith("\n"):
				record = frappe._dict(json.loads(line))
				if record.run_id != run_id:
					raise ValueError("Audit record has the wrong run ID.")
				yield record


def _require_revertible(run_id):
	if _marker(run_id).exists():
		raise ValueError(f"Run {run_id} was already reverted.")
	if not (_audit_dir() / f"{run_id}.jsonl").is_file():
		raise ValueError(f"No audit for run {run_id}.")


def _marker(run_id):
	return _audit_dir() / f"{run_id}.reverted"


def _append_audit(run_id, records):
	folder = _audit_dir()
	_make_dir(folder)
	path = folder / f"{run_id}.jsonl"
	# nosemgrep: frappe-security-file-traversal -- generated run ID in the site's private audit directory
	with open(path, "a", encoding="utf-8", opener=_private_file) as audit:
		for record in records:
			audit.write(json.dumps(record, default=str) + "\n")
		audit.flush()
		os.fsync(audit.fileno())
	_sync_dir(folder)


def _private_file(path, flags):
	return os.open(path, flags, 0o600)


def _make_dir(folder):
	if not folder.exists():
		_make_dir(folder.parent)
		folder.mkdir(mode=0o700, exist_ok=True)
		_sync_dir(folder.parent)


def _sync_dir(path):
	fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
	try:
		os.fsync(fd)
	finally:
		os.close(fd)


def _write_json(path, value):
	_make_dir(path.parent)
	with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
		temp = Path(file.name)
		try:
			json.dump(value, file, default=str)
			file.flush()
			os.fsync(file.fileno())
			file.close()
			temp.replace(path)
			_sync_dir(path.parent)
		finally:
			temp.unlink(missing_ok=True)
