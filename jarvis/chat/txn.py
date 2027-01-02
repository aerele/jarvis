"""Snapshot-isolation write conflicts: one policy for every shared-row write.

MariaDB 11.6.2+ ships ``innodb_snapshot_isolation=ON`` (MDEV-35124). Under
REPEATABLE-READ a transaction's first plain read fixes its snapshot, and a later
LOCKING read or WRITE (``FOR UPDATE``, ``UPDATE``, ``DELETE``, ``set_value``,
``save``, an ``INSERT`` meeting a unique key) on a row another connection committed
after that snapshot fails with ER_CHECKREAD 1020 "Record has changed since last
read". The server then aborts the WHOLE transaction: every earlier write in it is
gone and every savepoint with it (``ROLLBACK TO SAVEPOINT`` fails with 1305).
Frappe raises it as ``frappe.QueryDeadlockError`` (a plain ``Exception``), so
``execute_job``'s deadlock retry, which catches ``InternalError``, never replays it.

In chat this showed up as a spreadsheet export stalling ~80 s: the pump locked the
reply row on a snapshot older than the web request's file-card write 27 ms before,
lost, and parked the turn until the next hop. #713 was the same race on Jarvis
Settings; ``jarvis_settings._write_settings_fields`` fixed it there and its rules are
the ones generalised here:

* A retry on the same snapshot fails forever. The rollback before a replay is what
  makes the next attempt read the present.
* Only replay where nothing else is lost. The server has already discarded the
  whole transaction, so replaying one unit after the caller's own writes vanished
  would publish our write without theirs. ``replay_on_conflict`` checks this at run
  time (``replay_is_safe``) and otherwise re-raises to the transaction's owner.
* Only end a transaction you own (``owns_transaction``): a background job or a
  migrate. A web request's transaction belongs to the request.

Every defence against this race goes through this module (call sites use
``txn.fresh_snapshot()`` / ``txn.replay_on_conflict(...)``, never a local copy), so
the race tests can switch the whole defence off and prove each one is load-bearing
(``jarvis.tests.race_harness.fix_disabled``).

The other half of the policy is for code that runs inside someone else's write and
swallows errors: ``raise_if_transaction_lost`` stops the write when the server dropped
its transaction, so that the later part is never committed on its own.
"""

import contextlib
import traceback
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TypeVar

import frappe
from frappe import _
from frappe.utils import escape_html
from rq.timeouts import JobTimeoutException

T = TypeVar("T")

_NO_SUCH_SAVEPOINT = 1305  # MariaDB ER_SP_DOES_NOT_EXIST

# Marks on the errors raised here. Attributes, not subclasses: Desk and API clients go by
# the class name (``exc_type``). The leading underscore keeps a sandboxed script from
# setting them, because the sandbox refuses such a name.
_LOST = "_jarvis_transaction_lost"
_CHECK_FAILED = "_jarvis_check_failed"
_HIDDEN = "_jarvis_hidden_error"
_NOTICE = "jarvis_not_saved"  # key of our message; its value is the record


@dataclass(eq=False)
class _Run:
	"""One open ``raise_if_transaction_lost`` block."""

	savepoint: str
	checked: bool = False
	lost: Exception | None = None  # what the release said when the savepoint was gone


_WRITE_CONFLICT_ERRORS: tuple[type[BaseException], ...] = (frappe.QueryDeadlockError,)


def is_write_conflict(e: BaseException) -> bool:
	"""Did MariaDB refuse this statement because another connection moved a row after
	our transaction's snapshot opened?

	Frappe folds ER_CHECKREAD 1020 into ``QueryDeadlockError`` alongside a true
	ER_LOCK_DEADLOCK 1213 (``frappe/database/mariadb/database.py``: ``is_deadlocked``
	tests for both), and both want the same treatment: the statement did not land, the
	transaction is gone, and a replay from a fresh snapshot is the whole recovery.
	Matching the class rather than the errno keeps an older server that reports the
	same lost race as a plain 1213 on this branch too."""
	return isinstance(e, _WRITE_CONFLICT_ERRORS)


@contextlib.contextmanager
def raise_if_transaction_lost() -> Iterator[None]:
	"""The block ends in the transaction it started in, or it raises.

	A write conflict (1020) or a deadlock (1213) drops the WHOLE transaction. A block that
	swallows that error lets the caller's write go on in a new one, which commits only its
	later part. So this asks the server, not the error: a savepoint set before the block
	must still be there at the end, and just before a commit (which drops every savepoint).
	If it is gone, ``QueryDeadlockError`` is raised, whatever the block did with the error,
	and ``is_transaction_lost`` is true for it. A job deadline passes unchanged. A lock wait
	timeout (1205) undoes one statement and passes, unless ``innodb_rollback_on_timeout``
	is ON: then it is a real loss.

	Not seen: what the block does after its own commit (also an outer block, after a commit
	in a nested one); a commit after a full rollback in the block, or after the block ran
	``frappe.db.before_commit.run()`` itself. A commit that skips ``before_commit`` reads as
	a loss (rare: DDL sent through ``frappe.db.sql``, or run while a fence has replaced
	``commit``). MariaDB only: Postgres refuses every statement after an error."""
	db = frappe.db
	if db.db_type != "mariadb":
		yield
		return
	control = getattr(db, "_disable_transaction_control", None)  # not in version-15
	run = _Run(f"jarvis_txn_{frappe.generate_hash(length=10)}")
	db.savepoint(run.savepoint)
	runs = _open_runs()
	runs.append(run)
	if _check_before_commit not in db.before_commit._functions:
		db.before_commit.add(_check_before_commit)
	try:
		yield
	except JobTimeoutException:
		raise  # the job must end, and its rollback undoes everything
	except Exception as e:
		_check(run, hidden=e)
		raise
	else:
		_check(run)
	finally:
		runs.remove(run)
		if not runs:
			with contextlib.suppress(ValueError):
				db.before_commit._functions.remove(_check_before_commit)
		# A schema change that fails leaves this counter wrong, and then nothing commits.
		if control is not None:
			db._disable_transaction_control = control


def is_transaction_lost(e: BaseException) -> bool:
	"""Did ``raise_if_transaction_lost`` raise ``e`` because the transaction is gone?"""
	return getattr(e, _LOST, False)


def is_check_failure(e: BaseException) -> bool:
	"""Did the check itself fail (a lost connection, for example)? The caller must not
	treat that as an error of the code in the block."""
	return getattr(e, _CHECK_FAILED, False)


def hidden_error_trace(e: BaseException) -> str:
	"""The block's own error behind a lost transaction, as a traceback. It can carry record
	values, so it is for managers only."""
	hidden = getattr(e, _HIDDEN, None)
	return "".join(traceback.format_exception(hidden)) if hidden else ""


def an_open_block_will_raise() -> bool:
	"""Asked after a block raised for a loss: will a block around it raise too? One that is
	not checked yet will (its savepoint is older, so it is gone). One that was checked at a
	commit, before the loss, will not."""
	return any(not run.checked or run.lost is not None for run in _open_runs())


def tell_user_not_saved(doctype: str, name: str | None) -> None:
	"""Say it once for each record. Desk shows its own deadlock dialog only where error
	tracebacks are on. The message counts as an error, so a bulk action lists the record as
	failed."""
	record = [doctype, str(name or "")]
	log = _message_log()
	if log is None or any(m.get(_NOTICE) == record for m in log):
		return
	if name:
		text = _("{0} {1} was not changed because of a database conflict. Please try again.").format(
			_(doctype), escape_html(str(name))
		)
	else:
		text = _("A new {0} was not saved because of a database conflict. Please try again.").format(
			_(doctype)
		)
	before = len(log)
	frappe.msgprint(text, title=_("Not Saved"), indicator="red")
	for entry in log[before:]:  # nothing is logged when messages are muted
		entry["raise_exception"] = 1
		entry[_NOTICE] = record


def _message_log() -> list | None:
	"""The messages that wait for the user. None where frappe.local holds no request state."""
	return getattr(frappe.local, "message_log", None)


def owns_transaction() -> bool:
	"""May this code END the current transaction (commit or roll back)?

	True only where this process started one and nothing upstream depends on it: a
	background job (``frappe.local.job`` is set exclusively by ``execute_job``) or a
	migrate patch, where committing between units is normal.

	False in a web request, whose transaction belongs to the request: frappe commits
	it on success and rolls it back on any exception, and code that ends it halfway
	takes that decision away. False from ``bench execute`` and the CLI too, which is
	imprecise (they do own their transaction) but harmless: the only thing withheld
	there is a commit that would have shrunk the race window."""
	return bool(getattr(frappe.local, "job", None) or frappe.flags.in_migrate)


def fresh_snapshot(*, owned: bool = False) -> bool:
	"""End our own transaction so the NEXT statement reads the present.

	Call it after the slow part of a job (an HTTP call, a gateway poll, a sleep) and
	right before a write to a row other processes also write: it shrinks the exposure
	from "everything since the job started" to "this one write". A no-op where the
	transaction is not ours (``owns_transaction``). Returns whether it committed.

	``owned=True`` is for code that owns its transaction in every context, not only in
	a job: the pump's tool applier, whose commit-first #1523 made unconditional (its
	tests call it outside a job). Going through here rather than ``frappe.db.commit()``
	keeps it switchable by the race tests."""
	if not (owned or owns_transaction()):
		return False
	# A job owns its transaction and the runtime only commits it at the job's end;
	# ending it here is what drops a snapshot that would otherwise fail the write
	# below with 1020. Callers only reach this with their earlier work complete.
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- end snapshot before write
	return True


def replay_is_safe() -> bool:
	"""Would a server-side abort of the current transaction destroy nothing but reads?

	True when the transaction holds no uncommitted write and no queued commit or
	rollback callback (a realtime publish, an ``enqueue_after_commit`` job, a file
	cleanup). Then rolling back and running a unit again is equivalent to running it
	the first time. The attribute names are Frappe internals; ``test_race_harness``
	pins them so a Frappe upgrade that renames one fails loudly instead of silently
	turning every replay off."""
	db = frappe.db
	return db.transaction_writes == 0 and not any(
		cb._functions for cb in (db.before_commit, db.after_commit, db.before_rollback, db.after_rollback)
	)


def report_lost_race(e: BaseException, *, title: str) -> None:
	"""The shared end of a replay that still lost: call it from ``except Exception as e``
	around a ``replay_on_conflict`` whose caller must not raise (a job that promises
	never to raise out, an endpoint that answers with its own shape).

	Anything that is not a write conflict is re-raised untouched. A write conflict
	has already aborted the transaction on the server: roll Frappe's side back so the
	next statement starts clean, and log it once under ``title``. The caller then
	returns its own fallback."""
	if not is_write_conflict(e):
		raise e
	try:
		frappe.db.rollback()
	except Exception:
		pass
	frappe.log_error(title=title, message=frappe.get_traceback())


def replay_on_conflict(
	fn: Callable[[], T],
	*,
	label: str,
	attempts: int = 2,
	fresh: bool = False,
	before_replay: Callable[[], None] | None = None,
	also: tuple[type[BaseException], ...] = (),
) -> T:
	"""Run ``fn``, replaying it from a fresh transaction if it loses a snapshot race.

	``fn`` is one self-contained unit of DB work: it may read, lock and write, and it
	must be safe to run again after a rollback (the server undid its first attempt).
	Side effects outside the database (publish, enqueue, Redis) belong after the
	commit that follows the unit, not inside it.

	``fresh=True`` first calls ``fresh_snapshot()`` (a no-op outside a job), so in a job
	the unit starts on a snapshot taken now and the first attempt usually wins.

	Replay happens only when ``replay_is_safe()`` held BEFORE the first attempt;
	otherwise the conflict is re-raised to the transaction's owner, which is the only
	code that knows what else the transaction held. ``before_replay`` runs after the
	rollback and before the next attempt (for example to re-read a version the unit
	fences on). The last attempt's conflict is re-raised.

	``also`` names further exceptions that mean the same lost race for THIS unit. The
	one in use is ``frappe.TimestampMismatchError``: on a server without snapshot
	isolation (MariaDB 10.x, where the check is off) a ``doc.save()`` whose row moved
	after the load does not fail in the engine; Frappe's own ``check_if_latest`` refuses
	it instead. Only a unit that reloads its document inside ``fn`` may pass it, so the
	replay saves on the present row. It is opt-in per call rather than part of
	``is_write_conflict``, which other code (the #713 settings workers) also relies on."""
	if fresh:
		fresh_snapshot()
	safe = replay_is_safe()
	messages_before = len(_message_log() or [])
	attempt = 1
	while True:
		try:
			result = fn()
		except Exception as e:
			lost_race = is_write_conflict(e) or (bool(also) and isinstance(e, also))
			if not lost_race or not safe or attempt >= attempts:
				raise
			# MariaDB has already aborted the transaction; this resets Frappe's side
			# (value cache, callbacks) and starts the fresh one the replay reads from.
			frappe.db.rollback()
			_withdraw_not_saved_notices(since=messages_before)  # the next attempt speaks for itself
			frappe.logger("jarvis.txn").warning(
				"write conflict in %s (attempt %d of %d), replaying: %s", label, attempt, attempts, e
			)
			if before_replay is not None:
				before_replay()
			attempt += 1
		else:
			return result


def _open_runs() -> list[_Run]:
	"""The open blocks of this request or job, oldest first. They nest: a script can save
	a document that runs another script."""
	runs = getattr(frappe.local, "jarvis_transaction_runs", None)
	if runs is None:
		runs = frappe.local.jarvis_transaction_runs = []
	return runs


def _check(run: _Run, hidden: Exception | None = None) -> None:
	if not run.checked:
		run.checked, run.lost = True, _release(run.savepoint)
	if run.lost is not None:
		error = _lost_transaction()
		setattr(error, _HIDDEN, hidden)
		# The traceback of this error can reach the saving user; the block's own must not.
		raise error from None


def _check_before_commit() -> None:
	queue = frappe.db.before_commit
	runs = _open_runs()
	if not any(run.lost is not None for run in runs):  # a known loss is refused at once
		if queue._functions:
			queue.add(_check_before_commit)  # go last: a conflict in another callback counts too
			return
		unchecked = [run for run in runs if not run.checked]
		if not unchecked:
			return
		lost = _release(unchecked[0].savepoint)  # the oldest one: its release drops the later ones
		for run in unchecked:
			run.checked, run.lost = True, lost
		if lost is None:
			return
	queue.add(_check_before_commit)  # stay, so that every later commit is refused too
	raise _lost_transaction() from None


def _release(savepoint: str) -> Exception | None:
	"""Release ``savepoint``. Returns the server's answer when it no longer exists."""
	try:
		frappe.db.release_savepoint(savepoint)
	except Exception as e:
		if e.args and e.args[0] == _NO_SUCH_SAVEPOINT:
			return e
		setattr(e, _CHECK_FAILED, True)
		raise
	return None


def _lost_transaction() -> frappe.QueryDeadlockError:
	# No full stop in this text: Desk takes the class name from the last traceback line
	# by splitting on full stops.
	error = frappe.QueryDeadlockError("Database transaction lost, the save was stopped, try again")
	setattr(error, _LOST, True)
	return error


def _withdraw_not_saved_notices(since: int) -> None:
	"""The attempt that logged them is replayed, so they are no longer true."""
	log = _message_log()
	if log:
		log[since:] = [m for m in log[since:] if _NOTICE not in m]
