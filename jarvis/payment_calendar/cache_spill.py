"""Unnamed temporary files of the bucket build (Payment Calendar S4 B5, D-B8).

A bucketed generation keeps no row list in memory. Each bucket's rows are encoded as they come and written to
an unnamed file (`O_TMPFILE` in `<site>/private`: the file has no directory entry at any time, so nothing is left
after a success, a failure, a job timeout or a SIGKILL). Two kinds of file use it:

* `RowSpill` holds the encoded rows of all buckets (id + stored values) with an order-free running digest. The
  rows are read back as a stream when the generation is written.
* `LineFiles` holds the generic ledger lines of the one read of each generic type (Phase G): one file per key
  (bucket and generic type), read back as a stream by the bucket engine. At most `MAX_LINE_FILES` stay open, each
  with a `LINE_BUFFER_BYTES` write buffer, so the open files stay inside the Phase G allowance of the memory rule.
  The pre-pass uses separate instances for the P1 party strings and the U3 candidate names.

Nothing here names a company, party or voucher. A file is never named, never in `private/files`, never mapped.
Disk: each file group checks free space every `CHUNK_BYTES` written
against the floor and the bytes the caller still expects; an ENOSPC or a reserve breach ends in `SpillNoDisk`.
A site that cannot make an unnamed file (a filesystem or a kernel without `O_TMPFILE`) ends in `SpillUnsupported`;
the caller never falls back to a named file. Too many open files (EMFILE) is `SpillTooManyFiles`, a resource
limit (`history_too_large`), not a missing feature.

The line files hold Python tuples written with `pickle`. The file is unnamed and mode 0600, so another uid cannot
open it; a process of the same uid could read it through `/proc/<pid>/fd`, as it could read this process's memory.
Each line file's count is compared at the end of its read, so a truncated file is an error and not a short read.
"""

import errno
import hashlib
import json
import os
import pickle
import shutil
from collections.abc import Callable, Iterable, Iterator

import frappe

from jarvis.payment_calendar import cache_store
from jarvis.payment_calendar.errors import ReaderFallback

# Bytes written, over all files of one build, between two free-disk checks.
CHUNK_BYTES = 8 * 1024 * 1024
# The write buffer of the row spill (one file) and of each line file (up to `MAX_LINE_FILES` of them).
_BUFFER_BYTES = 1024 * 1024
LINE_BUFFER_BYTES = 64 * 1024
# Open line files (buckets x generic types): 512 files hold at most 32 MiB of buffers, half of the 64 MiB allowance.
MAX_LINE_FILES = 512
_PICKLE_PROTOCOL = 5
# `open(2)` errors that mean "this filesystem or kernel cannot make an unnamed file".
_UNSUPPORTED = (errno.EOPNOTSUPP, errno.EISDIR, errno.EINVAL, errno.ENOSYS)
_NO_DISK = (errno.ENOSPC, errno.EDQUOT)
_TOO_MANY = (errno.EMFILE, errno.ENFILE)


class SpillUnsupported(cache_store.StoreStop):
	"""The site cannot make an unnamed temporary file: the build is not possible here."""

	klass = "not_buildable:spill_unsupported"


class SpillNoDisk(cache_store.StoreStop):
	"""The disk is full or would drop under the reserve: the build stops, the current generation stays."""

	klass = "spill_no_disk"


class SpillTooManyFiles(cache_store.StoreStop):
	"""The process has no file descriptor left for another spill file: a resource limit of the build."""

	klass = "history_too_large"


def _log(event: str, **fields) -> None:
	text = " ".join(f"{key}={value}" for key, value in fields.items())
	frappe.logger("payment_calendar").warning(f"cache_spill {event} {text}".rstrip())


def free_disk_bytes() -> int:
	return shutil.disk_usage(frappe.get_site_path("private")).free


def open_unnamed(buffering: int = _BUFFER_BYTES):
	"""A read-write binary file with no directory entry, in `<site>/private`."""
	flag = getattr(os, "O_TMPFILE", None)
	if flag is None:
		_log("unsupported", errno="no_O_TMPFILE")
		raise SpillUnsupported
	try:
		descriptor = os.open(frappe.get_site_path("private"), flag | os.O_RDWR, 0o600)
	except OSError as exc:
		if exc.errno in _UNSUPPORTED:
			_log("unsupported", errno=exc.errno)
			raise SpillUnsupported from exc
		if exc.errno in _NO_DISK:
			_log("no_disk", errno=exc.errno, free_mb=free_disk_bytes() // (1024 * 1024))
			raise SpillNoDisk from exc
		if exc.errno in _TOO_MANY:
			_log("too_many_files", errno=exc.errno)
			raise SpillTooManyFiles from exc
		raise
	try:
		return os.fdopen(descriptor, "w+b", buffering=buffering)
	except Exception:
		os.close(descriptor)
		raise


def probe() -> None:
	"""`SpillUnsupported` unless an unnamed file can be made, written and read back here."""
	with open_unnamed() as handle:
		handle.write(b"x")
		handle.flush()
		handle.seek(0)
		if handle.read(1) != b"x":
			_log("unsupported", errno="read_mismatch")
			raise SpillUnsupported


class _Budget:
	"""The bytes written since the last free-disk check, shared by every file of one build."""

	__slots__ = ("since",)

	def __init__(self):
		self.since = 0


class _File:
	"""One unnamed file with the disk rule: a write that fails with ENOSPC, or a reserve breach, is `SpillNoDisk`."""

	def __init__(self, floor_bytes: int, budget: _Budget | None = None, buffering: int = _BUFFER_BYTES):
		self.handle = open_unnamed(buffering)
		self.floor = floor_bytes
		self.bytes = 0
		self.budget = budget or _Budget()

	def write(self, data: bytes, remaining: Callable[[], int] | int = 0) -> None:
		try:
			self.handle.write(data)
		except OSError as exc:
			raise self._no_disk(exc) from exc
		self.bytes += len(data)
		self.budget.since += len(data)
		if self.budget.since >= CHUNK_BYTES:
			self.budget.since = 0
			self.check_disk(remaining() if callable(remaining) else remaining)

	def check_disk(self, remaining: int = 0) -> None:
		free = free_disk_bytes()
		if free < self.floor + max(0, remaining):
			_log("no_disk", free_mb=free // (1024 * 1024), floor_mb=self.floor // (1024 * 1024))
			raise SpillNoDisk

	def rewind(self) -> None:
		try:
			self.handle.flush()
		except OSError as exc:
			raise self._no_disk(exc) from exc
		self.handle.seek(0)

	@staticmethod
	def _no_disk(exc: OSError) -> Exception:
		if exc.errno in _NO_DISK:
			_log("no_disk", errno=exc.errno)
			return SpillNoDisk()
		return exc

	def close(self) -> None:
		try:
			self.handle.close()
		except OSError:
			pass


class RowSpill:
	"""The encoded rows of every bucket, a running order-free digest and the counts `publish` would measure."""

	def __init__(self, side: str, floor_bytes: int):
		self.side = side
		self.file = _File(floor_bytes)
		self.digest = cache_store.RowDigest()
		self.size = 0
		self.residue = 0
		self.excluded = 0

	@property
	def rows(self) -> int:
		return self.digest.count

	@property
	def bytes(self) -> int:
		return self.file.bytes

	def add_rows(self, rows: Iterable[tuple], remaining: Callable[[], int] | int = 0) -> int:
		"""Encode `rows` (one bucket's, in any order) into the file. Returns the rows added.

		The occurrence count behind `row_id` is per call: one call per bucket. Bodies carry the exact party, and
		the party classes of two buckets are disjoint, so the per-bucket count equals the one of a single pass.
		The counter is keyed by the 32-byte digest of the body, not by the body.
		"""
		seen: dict[bytes, int] = {}
		added = 0
		for row in rows:
			encoded = cache_store.encode_row(row)
			body = json.dumps(encoded["canon"], separators=(",", ":"), ensure_ascii=False)
			key = hashlib.sha256(body.encode()).digest()
			seen[key] = seen.get(key, 0) + 1
			encoded["row_id"] = cache_store.row_id(self.side, body, seen[key])
			self.digest.add(encoded)
			self.size += encoded["bytes"]
			self.residue += 1 if encoded["values"][cache_store._RESIDUE_AT] else 0
			self.excluded += 1 if encoded["values"][cache_store._KIND_AT] == cache_store.KIND_EXCLUDED else 0
			line = json.dumps(
				[encoded["row_id"], *encoded["values"]], separators=(",", ":"), ensure_ascii=False
			)
			self.file.write(line.encode() + b"\n", remaining)
			added += 1
		return added

	def stored_rows(self) -> Iterator[tuple[str, list]]:
		"""`(row_id, stored values)` of every row, as a stream (the file is read line by line, never whole)."""
		self.file.rewind()
		for line in self.file.handle:
			row_id, *values = json.loads(line)
			yield row_id, values

	def close(self) -> None:
		self.file.close()


class LineFiles:
	"""One unnamed file of ledger-line tuples per key, a `(bucket, generic type)` pair (Phase G)."""

	def __init__(self, floor_bytes: int):
		self.floor = floor_bytes
		self.files: dict = {}
		self.counts: dict = {}
		self.budget = _Budget()

	def add(self, key, row: tuple, remaining: Callable[[], int] | int = 0) -> None:
		file = self.files.get(key)
		if file is None:
			if len(self.files) >= MAX_LINE_FILES:
				raise ReaderFallback("too_many_lines", ("bucket_files",))
			file = self.files[key] = _File(self.floor, self.budget, LINE_BUFFER_BYTES)
		file.write(pickle.dumps(row, protocol=_PICKLE_PROTOCOL), remaining)
		self.counts[key] = self.counts.get(key, 0) + 1

	@property
	def bytes(self) -> int:
		return sum(file.bytes for file in self.files.values())

	def read(self, key) -> Iterator[tuple]:
		"""The tuples of one key, one at a time, in the order written."""
		file = self.files.get(key)
		if file is None:
			return
		file.rewind()
		seen = 0
		while True:
			try:
				row = pickle.load(file.handle)  # an unnamed 0600 file this process wrote
			except EOFError:
				break
			seen += 1
			yield row
		if seen != self.counts.get(key, 0):
			raise ReaderFallback("reader_error", ("line_file_count",))

	def close(self) -> None:
		for file in self.files.values():
			file.close()
		self.files.clear()
