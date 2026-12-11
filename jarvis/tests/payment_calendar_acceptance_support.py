"""Shared acceptance helpers for isolated reads and output without record names."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import resource
import signal
import sys
import traceback
from contextlib import contextmanager
from pathlib import Path

import frappe

from jarvis.tests.payment_calendar_fixtures import is_calendar_test_site

TEST_SITE = "test_jarvis"
PLAYGROUND_SITE = "jarvis_playground.localhost"
SIDES = ("Receivable", "Payable")
REPO = Path(__file__).resolve().parents[2]
_INHERITED = []  # connections a forked child inherited; only the child ever appends


def require_site(expected: str) -> None:
	"""Refuse before any read or write when this is not the site the run is meant for.

	The playground functions name their site; the test-site functions (`expected` is `TEST_SITE`) accept
	only the allow-list of the calendar fixtures (`is_calendar_test_site`): `test_jarvis`, or `jarvis-ci.test`
	under CI. A site's own `allow_tests` flag is not enough: a real-data site may carry it.
	"""
	allowed = is_calendar_test_site() if expected == TEST_SITE else frappe.local.site == expected
	if not allowed:
		raise RuntimeError(f"this acceptance run is for {expected} only; the site is another one")


def prepare_out(out: str) -> Path:
	"""The output path: its folder exists and it is not in a git work tree or a `public` directory.

	The result holds HMAC digests and counts about a real company, so it must never land where a commit
	or a web server could pick it up. Any parent holding a `.git` entry (a directory, or the file of a
	linked worktree) is a work tree; any path part named `public` may be served.
	"""
	path = Path(out).resolve()
	if not path.parent.is_dir():
		raise RuntimeError("the output folder does not exist")
	if path == REPO or REPO in path.parents:
		raise RuntimeError("the output must be written outside the repository")
	if any((parent / ".git").exists() for parent in (path, *path.parents)):
		raise RuntimeError("the output must be written outside any git work tree")
	if "public" in path.parts:
		raise RuntimeError("the output must not be written inside a public directory")
	return path


def write_out(path: Path, data: dict) -> None:
	"""Write the result readable by the owner only (mode 0600, also when the file already existed)."""
	descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
	with os.fdopen(descriptor, "w") as handle:
		os.fchmod(handle.fileno(), 0o600)
		handle.write(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n")


DIGEST_DOMAIN = b"pcal-acceptance"


def _digest_key() -> bytes:
	"""A key for this harness only: HMAC(encryption_key, domain), so the site key itself never keys a digest."""
	key = frappe.conf.get("encryption_key")
	if not key:
		raise RuntimeError("the site has no encryption_key; a digest needs one")
	return hmac.new(str(key).encode(), DIGEST_DOMAIN, hashlib.sha256).digest()


def digest(*parts) -> str:
	"""A stable 16-hex-digit identity for a name; not reversible without the site's key."""
	return hmac.new(_digest_key(), "\x1f".join(map(str, parts)).encode(), hashlib.sha256).hexdigest()[:16]


def peak_rss_mb() -> float:
	"""Lifetime peak resident memory of THIS process (Linux reports kilobytes).

	It never goes down, so it is no measure of one read: use `run_isolated` for that.
	"""
	return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)


def current_rss_mb() -> float:
	"""Resident memory of this process right now."""
	with open("/proc/self/statm") as statm:
		pages = int(statm.read().split()[1])
	return round(pages * resource.getpagesize() / 2**20, 1)


def run_isolated(work, *, reopen: bool) -> tuple[dict, dict]:
	"""Run `work()` (returns a JSON-able dict) in a forked child; return it with the child's memory figures.

	The child's peak starts at the parent's resident size at the fork (Linux copies the page counts), so
	`read_growth_mb` = child peak - resident size at the fork is what the work itself added. The parent's
	lifetime peak (a fixture built in Python, an earlier read) is never in it. Wall time is measured by
	`work` itself, inside the child.

	`reopen=True` gives the child its own DB connection (committed data only; the inherited one is kept
	untouched and never closed). `reopen=False` is for a fixture the parent holds in an open transaction: the
	child then borrows the parent's connection while the parent waits, only SELECTs run on it, and
	`os._exit` ends the child without a rollback, a quit packet or any other write on the shared socket.
	The parent's transaction and savepoints are unchanged either way. Process-local caches are rebuilt by
	each child, as for a new request; Redis caches stay warm across reads.
	"""
	sys.stdout.flush()
	sys.stderr.flush()
	read_fd, write_fd = os.pipe()
	pid = os.fork()
	if pid == 0:
		code = 1
		try:
			os.close(read_fd)
			payload = _child_run(work, reopen)
			with os.fdopen(write_fd, "w") as pipe:
				pipe.write(json.dumps(payload, default=str))
			code = 0
		except BaseException:
			# Before `os._exit` (which skips every handler): without this the parent only sees a status.
			traceback.print_exc(file=sys.stderr)
			sys.stderr.flush()
		finally:
			os._exit(code)
	os.close(write_fd)
	try:
		with os.fdopen(read_fd) as pipe:
			data = pipe.read()
		_, status = os.waitpid(pid, 0)
	except BaseException:
		# An interrupt or timeout in the parent must not leave a child reading on the borrowed connection.
		_stop_child(pid)
		raise
	if status != 0 or not data:
		raise RuntimeError(f"the isolated read failed (wait status {status})")
	payload = json.loads(data)
	return payload["work"], payload["memory"]


def _stop_child(pid: int) -> None:
	"""Kill the child and reap it; a child that already ended is fine."""
	try:
		os.kill(pid, signal.SIGKILL)
	except ProcessLookupError:
		pass
	try:
		os.waitpid(pid, 0)
	except ChildProcessError:
		pass


def _child_run(work, reopen: bool) -> dict:
	baseline = current_rss_mb()
	# Kept alive until `os._exit`: freeing the inherited connection would send a quit on the parent's socket.
	_INHERITED.append(frappe.local.db)
	if reopen:
		frappe.connect(set_admin_as_user=False)
	try:
		done = work()
	finally:
		if reopen:
			frappe.local.db.close()
	peak = peak_rss_mb()
	return {
		"work": done,
		"memory": {
			"baseline_rss_mb": baseline,
			"peak_rss_mb": peak,
			"read_growth_mb": round(max(0.0, peak - baseline), 1),
		},
	}


@contextmanager
def read_only_session():
	"""Make the database refuse writes for the duration of the run."""
	# End the open transaction (and the empty one Frappe's rollback begins): a session mode applies to the
	# NEXT transaction only.
	frappe.db.rollback()
	frappe.db.sql("ROLLBACK")
	frappe.db.sql("SET SESSION TRANSACTION READ ONLY")
	try:
		yield
	finally:
		# Session first: the rollback opens the next transaction with the session's mode.
		frappe.db.sql("SET SESSION TRANSACTION READ WRITE")
		frappe.db.rollback()
