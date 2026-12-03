"""The bucket build of a per-company cache generation (Payment Calendar S4 B5, rev 8 and Amendment B5-R2).

A side too large for one pass is read in buckets. A bucket is a set of party classes. The pre-pass and every
bucket run inside ONE `consistent_read` view, in one process; the rows go to an unnamed spill file (`cache_spill`)
and one generation is written from it afterwards. `builtin_reader.py` and `sources.py` are not edited: the bucket
engine is a subclass of the reader's engine that replaces module functions through `cache_refresh._set_attr`.

Module size: the owner accepted this file for B5. The pre-pass, planner, engine and driver will be split
in a follow-up. No further growth.

Order of one build (`build_buckets`), all in the view:

1. `cache_refresh._read_side`: the single-pass prefix runs up to `RefreshEngine._discover`. It can hand over
   the in-view control, global discovery and reader state in a `Handover`.
2. `prepass`: the collation guard, P1 (party, class key, type pair, sum, count; streamed, ordered by the class key, so
   a class id is a counter), the party map (keyed digests, no party string kept), the union rules U3' (windowed
   streams, a private candidate file) and U4 (sorted casefold digests), the routing rows of every discovered invoice
   (also the rows U1 and U2 need), the components and their weights. All of it on packed arrays; the
   `DriverBudget` refuses before a step that would pass `DRIVER_MAX_BYTES`.
3. The planner (first-fit decreasing over the roots) from a static bin capacity (D-B5, with P0' = P0 + the
   planner's transient + the sample reservation) gives the immutable `BucketPlan`.
4. The oracle sample plan: read the chosen components' exact party strings from the private file written by P1.
5. Phase G: each generic ledger type is streamed once and split into one line file per bucket.
6. Per bucket: the memory guard, the engine (the reader's engine over the bucket's routed names, its generic lines
   read from its line file), `_assemble`, the rows encoded into the spill.
7. After all buckets: the control total once (the one-pass rule), the source contract once, the payload merge.

Exactness (the proof is in the plan, section 5). Every key of the reader has one party, and a line touches only
keys of its own exact party string. A bucket reads exactly the lines of its classes, so each key's computation
is the one-pass computation, if no cross-key coupling reaches across two buckets. The couplings are merged
(`U1` multi-account invoices, `U2` return groups, `U3'` voucher-name strings, `U4` casefold maps, and the routing
of discovered invoices), so a bucket's result is the one-pass result restricted to its classes, and the merged
side has the one-pass identity checksum. A class is the set of party strings that the database treats as equal:
`WEIGHT_STRING(party AS CHAR(n))`, computed by the database, never in Python. Raw `WEIGHT_STRING`, RTRIM and
casefold are not equality. No bucket statement carries a party filter.

Proof dependencies. The bucket engine overrides, and the proof rests on, the code of these objects (a test pins
the sha256 of the AST of each; a change must be re-verified against the plan, section 5, and the overrides):
`builtin_reader` engine methods `_read_data`, `_narrow_lines`, `_discover`, `_read`, `_read_keyed`,
`_other_lines_of_read_vouchers`, `_unresolved_targets`, `_target_key`, `_creates_row`, `_narrow_invoice_details`,
`_check_control_total`, `_check_line_caps`, `_multi_account`, `_close_returns`, `_unordered_query`;
`builtin_reader` functions `read_obligations`, `_engine_factory`, `sort_like_the_report`, `collation_ranks`,
`plain_ranks`, and `Discovery.invoices`; the report class methods `prepare_ple_query` (ERPNext), `build_data`,
`_seed_party_details`, `_fetch_schedule_rows`; `sources._assemble`.

Failures: a data refusal of a bucket (`CalendarSourceUnavailable`, `ReaderFallback("control_total")`) ends the
build, so no row is stored; a resource limit ends it with `ReaderFallback("too_many_lines")` (the class
`history_too_large`); `BucketNotBuildable` and `BucketCoupling` have their own failure classes. Nothing here puts a
party, company or voucher name in a log, a failure or a statistic.
"""

import contextlib
import contextvars
import ctypes
import functools
import gc
import hashlib
import heapq
import itertools
import os
import random
import re
import sys
import time
import warnings
from array import array
from bisect import bisect_left
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import NamedTuple

import frappe
from frappe.query_builder import Criterion
from frappe.query_builder.functions import Count
from frappe.query_builder.terms import NamedParameterWrapper
from pypika.enums import Equality
from pypika.terms import (
	BasicCriterion,
	ComplexCriterion,
	ContainsCriterion,
	Function,
	LiteralValue,
	NullCriterion,
	ValueWrapper,
)

from jarvis.payment_calendar import builtin_reader, cache_refresh, cache_spill, cache_store, snapshot, sources
from jarvis.payment_calendar.builtin_reader import Discovery, LedgerControl
from jarvis.payment_calendar.errors import CalendarSourceUnavailable, ReaderFallback

LEDGER = "tabPayment Ledger Entry"
MIB = 1024 * 1024
# Names per `IN` list of the pre-pass statements (the reader's own chunk).
NAME_CHUNK = 500
# Driver state caps (D-R2-10): distinct party strings and invoice names, and the real-size budget of the pre-pass.
DRIVER_MAX_NAMES = 1_000_000
DRIVER_MAX_INVOICES = 1_000_000
DRIVER_MAX_BYTES = 88 * MIB
# Packed-array sizes of the pre-pass: ids are 20 bits (<= 1,048,575 parties, classes and routing names), a bucket
# index is 32 bits (the sentinel is the top value), a weight is 43 bits (it shares a sorted int with a 20-bit id).
_ID_BITS = 20
_ID_MASK = (1 << _ID_BITS) - 1
_HI_BITS = 44
NOCLASS = 0xFFFFFFFF
W_MAX = (1 << 43) - 1
MAX_BUCKETS = 65_535
MAX_PAIR_TYPES = 65_535
# Measured per-item costs of the budget (Python 3.14, pinned by tests): a sorted int in a list, the party sort and its
# two sorted arrays alive together, the over-allocation of a packed array, a list slot, the allowances of a step.
SORT_ITEM_BYTES = 48
SORT_BUILD_BYTES = 64
ARRAY_SLACK = 1.07
LIST_ITEM_BYTES = 8
ROUTING_LIST_BYTES = 13
STREAM_ALLOWANCE = 2 * MIB
CHUNK_ALLOWANCE = 4 * MIB
GROUP_ENTRY_BYTES = 200
SET_ENTRY_BYTES = 120
BITMAP_BYTES = 1 << 21
# The strings of the oracle sample (D-R2-9): at most this many bytes, in equal shares per chosen component.
SAMPLE_MAX_BYTES = 16 * MIB
# Bytes one ledger line takes in the bucket planner (the whole bucket pipeline at its peak: 3.3-3.55 KB measured,
# times 1.2; owner decision OD-B5-CP1). The one-pass limits of `cache_refresh` keep their own constant (3072).
BUCKET_BYTES_PER_LINE = 3686
# Rows between two clock checks inside a long loop (Phase G, the oracle scans, the routed-name loops).
CLOCK_EVERY_ROWS = 5000
# Rows per `fetchmany` of a stream.
STREAM_BATCH = 1000
# The memory rule (D-B5, D-B6): the plateau of the peak across buckets (+10 %) times the one-bucket allowance
# (+10 %), the fixed allowance for Phase G and engine constants, and the share of the address space a build may fill.
PLATEAU = 1.21
FIXED_ALLOWANCE_BYTES = 64 * MIB
FILL_SHARE = 0.95
# Rows of one merged generation (write plus read-back limit 1.14 M, T0 section 4.2).
MAX_GENERATION_ROWS = 1_000_000
# A Payment Schedule row held in Python, in bytes (T0: 4.6 KB).
SCHEDULE_ROW_BYTES = 4710
# At cap entry the peak may exceed the size by this much; more is a peak older than this build.
PEAK_GAP_BYTES = 64 * MIB
# The against types whose voucher-name strings U3' follows (the created-key arms stay off under the fixed filters;
# a test pins `_creates_row`).
_NAME_TYPES = ("Sales Invoice", "Purchase Invoice", "Journal Entry", "Payroll Entry")
_INVOICE_TYPES = ("Sales Invoice", "Purchase Invoice")
_MEMORY_ERROR_CODE = 2008  # mysqlclient CR_OUT_OF_MEMORY
_PEAK_LINE = re.compile(r"^VmPeak:\s+(\d+) kB", re.MULTILINE)
_SIZE_LINE = re.compile(r"^VmSize:\s+(\d+) kB", re.MULTILINE)


class BucketNotBuildable(Exception):
	"""A fixed reason the side cannot be built in buckets here (`bucket_collation`, `peak_unmeasured`, ...)."""

	def __init__(self, reason: str):
		self.reason = reason
		super().__init__(reason)


class BucketCoupling(Exception):
	"""A bucket read a line of another bucket's class: the proof is violated. No re-run, no row stored.

	Fixed words and counts only (never a name): the bucket's index and how many foreign lines the read returned.
	"""

	def __init__(self, bucket_index: int = -1, foreign_lines: int = 0):
		self.bucket_index, self.foreign_lines = bucket_index, foreign_lines
		self.detail = f"bucket={bucket_index:d} foreign_lines={foreign_lines:d}"
		super().__init__(self.detail)


class NightOnly(Exception):
	"""A day build found, in its view, that the side needs bucket mode: it ends; the next night builds it."""


class HandOver(Exception):
	"""Raised inside `_discover` of an engine that gives the build to the bucket driver; carries the `Handover`."""

	def __init__(self, handover: "Handover"):
		self.handover = handover
		super().__init__("hand-over")


# ------------------------------------------------------------------------------------------ the view's facts


class ViewMemo:
	"""Things the view reads once, whichever engine asks: the inputs, the pin check and the eligibility reasons.

	Installed around the single-pass prefix, the first caller runs the real function and every later caller (the
	bucket engines) takes the memoised answer. A later call with different arguments is `reader_error`.
	"""

	def __init__(self):
		self.inputs = None
		self._pins_done = False
		self._eligibility = None

	@contextmanager
	def installed(self):
		real_inputs = sources._require_inputs
		real_pins = builtin_reader.require_supported_source
		real_eligibility = builtin_reader.reader_ineligibility

		def inputs(*args, **kwargs):
			result = real_inputs(*args, **kwargs)
			self.inputs = result
			return result

		def pins():
			if not self._pins_done:
				real_pins()
				self._pins_done = True

		def eligibility(*args, **kwargs):
			if self._eligibility is None:
				self._eligibility = ((args, kwargs), real_eligibility(*args, **kwargs))
			elif self._eligibility[0] != (args, kwargs):
				raise ReaderFallback("reader_error", ("view_memo",))
			return list(self._eligibility[1])

		with ExitStack() as stack:
			stack.enter_context(cache_refresh._set_attr(sources, "_require_inputs", inputs))
			stack.enter_context(cache_refresh._set_attr(builtin_reader, "require_supported_source", pins))
			stack.enter_context(cache_refresh._set_attr(builtin_reader, "reader_ineligibility", eligibility))
			yield self


@dataclass
class BucketContext:
	"""What `cache_refresh` tells its engine for one build: bucket mode may take over at `_discover`.

	`force` is the operator's bucket count (any flag); None for a scheduled build at flag 1. `entry_gap` is
	VmPeak - VmSize when the build began (a peak older than the build is `peak_unmeasured`).
	"""

	force: int | None
	memo: "ViewMemo"
	entry_gap: int = 0


_CONTEXT: contextvars.ContextVar = contextvars.ContextVar("pcal_bucket_context", default=None)


def current_context() -> "BucketContext | None":
	"""The context of the build that runs now; None means today's single pass (flag 0, no `force_buckets`)."""
	return _CONTEXT.get()


@contextmanager
def bucket_context(context: BucketContext):
	token = _CONTEXT.set(context)
	try:
		yield context
	finally:
		_CONTEXT.reset(token)


def peak_gap() -> int:
	"""VmPeak - VmSize now, in bytes: how much of the peak is older than the process's present size."""
	return max(0, _vm_peak() - _vm_size())


def collation_guard(side: str) -> "Schema":
	"""`BucketNotBuildable("bucket_collation")` unless the party and name columns share one `utf8mb4` collation (D-B2).

	A catalog that cannot answer is a refusal of its own, so the runbook does not send the operator to align
	collations: not MariaDB is `bucket_not_mariadb`, a column that is missing is `bucket_schema`. The preflight must
	give a reason it can memoise, and the in-view read of the schema still raises its own `reader_error`.
	"""
	try:
		return read_schema(side)
	except ReaderFallback as exc:
		reason = "bucket_not_mariadb" if exc.detail == ("not_mariadb",) else "bucket_schema"
		raise BucketNotBuildable(reason) from exc


@dataclass
class Handover:
	"""What the single-pass prefix knows at `_discover`; the bucket driver continues in the same view."""

	company: str = field(repr=False)
	side: str
	anchor: date
	window: tuple
	control: LedgerControl = field(repr=False)
	discovery: Discovery = field(repr=False)
	return_entries: dict = field(repr=False)
	err_journals: list = field(repr=False)
	side_accounts: list = field(repr=False)
	invoice_type: str
	account_field: str
	query: object = field(repr=False)
	memo: ViewMemo = field(repr=False)

	@classmethod
	def from_engine(cls, engine, control: LedgerControl, discovery: Discovery, memo: ViewMemo) -> "Handover":
		"""The hand-over of a reader engine that has just run `_discover` (the engine is dropped after)."""
		return cls(
			company=engine.filters.company,
			side=engine.account_type,
			anchor=engine.filters.report_date,
			window=(engine.window_start, engine.window_end),
			control=control,
			discovery=discovery,
			return_entries=dict(engine.return_entries),
			err_journals=list(engine.err_journals),
			side_accounts=list(engine.side_accounts),
			invoice_type=engine.invoice_type,
			account_field=engine.account_field,
			query=engine._unordered_query(),
			memo=memo,
		)


# --------------------------------------------------------------------------------------------- the stream


def stream(db, query: str, values, sink: Callable[[tuple], None], expected: int | None) -> int:
	"""Run one SELECT on an unbuffered cursor of `db` and give each row to `sink`; returns the row count.

	No iterator leaves this function: the rows are consumed inside the `with` block of the cursor, and no other
	statement runs on the connection until EOF. The helper executes and fetches from its OWN captured cursor (not
	through `db.sql(as_iterator=True)`, which fetches from `db._cursor` at each batch). It is driver-neutral
	(mysqlclient, the default, and pymysql). `expected` is required: P1 passes None (its checks are the pair counts
	of the control); anything else must match. The statements that end with `COUNT(*) OVER ()` take the second, in-
	statement form of `expected` through `_stream_windowed` (the count comes from the server in every row). A cut
	stream is silent on mysqlclient (the rest yields no rows). The count and cursor checks detect a cut stream.
	If the sink raises, the cursor closes, the unread rows are discarded and the error propagates.
	"""
	if query.lstrip()[:6].lower() != "select":
		raise ReaderFallback("reader_error", ("stream_not_select",))
	count = 0
	with warnings.catch_warnings(), db.unbuffered_cursor():
		# pymysql warns when a statement starts while a result is unread: here that is a cut stream. Only this warning.
		warnings.filterwarnings("error", message="Previous unbuffered result", category=UserWarning)
		cursor = db._cursor
		try:
			try:
				cursor.execute(query.strip(), values)
			except db.OperationalError as exc:
				_raise_mapped(exc)
			held = cursor._result
			while True:
				try:
					batch = cursor.fetchmany(STREAM_BATCH)
				except db.OperationalError as exc:
					_raise_mapped(exc)
				if not batch:
					break
				for row in batch:
					sink(row)
				count += len(batch)
		except MemoryError as exc:
			snapshot.release_failed_read(exc, skip=1)
			raise
		except UserWarning as exc:
			raise ReaderFallback("reader_error", ("stream_warning",)) from exc
		if cursor._result is not held:
			raise ReaderFallback("reader_error", ("stream_cursor",))
	if expected is not None and count != expected:
		raise ReaderFallback("reader_error", ("stream_count",))
	return count


def _raise_mapped(exc: BaseException) -> None:
	"""Re-raise `exc`; mysqlclient client error 2008 (out of memory) becomes a `MemoryError` (`history_too_large`)."""
	if exc.args and exc.args[0] == _MEMORY_ERROR_CODE:
		raise MemoryError from exc
	raise exc


@contextmanager
def _memory_errors():
	"""Release failed reads before leaving the bucket contexts and map client error 2008 to `MemoryError`."""
	try:
		yield
	except MemoryError as exc:
		# Skip the generator frame as well as the frame that a plain except skips.
		snapshot.release_failed_read(exc, skip=2)
		raise
	except frappe.db.OperationalError as exc:
		_raise_mapped(exc)


# ---------------------------------------------------------------------------------------------- the schema


@dataclass(frozen=True)
class Schema:
	"""Lengths and the shared collation, read once per view from `information_schema`."""

	party_length: int
	name_length: int
	collation: str
	# @@max_sort_length (None: not read, e.g. a test schema); P1's ORDER BY needs 4 x the party length
	max_sort_length: int | None = None


_SCHEMAS: dict = {}


def read_schema(side: str) -> Schema:
	"""`n` (party length), `M` (the longest name column) and the one collation, or `BucketNotBuildable`.

	One length M for every name key (U2, U3', routing): `AS CHAR(n)` pads to n, so two lengths would give one
	string two keys. The guard needs the party and name columns of the ledger, the invoice party column of the side
	and the name columns of both invoice types and Journal Entry to share one collation, and that collation to be a
	`utf8mb4` one (the routing step converts to `utf8mb4`). Asked once per process and side, like the reader's own
	catalog reads (a collation changed under a live worker is picked up at the next restart).
	"""
	if frappe.db.db_type != "mariadb":
		raise ReaderFallback("reader_error", ("not_mariadb",))
	cached = _SCHEMAS.get((frappe.local.site, side))
	if cached is not None:
		return cached
	invoice_party = {
		"Receivable": ("tabSales Invoice", "customer"),
		"Payable": ("tabPurchase Invoice", "supplier"),
	}[side]
	names = [
		(LEDGER, "voucher_no"),
		(LEDGER, "against_voucher_no"),
		("tabSales Invoice", "name"),
		("tabPurchase Invoice", "name"),
		("tabJournal Entry", "name"),
	]
	wanted = [(LEDGER, "party"), invoice_party, *names]
	found: dict = {}
	for table in sorted({table for table, _ in wanted}):
		for column, length, collation in frappe.db.sql(
			"SELECT COLUMN_NAME, CHARACTER_MAXIMUM_LENGTH, COLLATION_NAME FROM information_schema.COLUMNS "
			"WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME IN %s",
			(table, tuple({column for t, column in wanted if t == table})),
		):
			found[(table, column)] = (length, collation)
	if any(pair not in found for pair in wanted):
		raise ReaderFallback("reader_error", ("schema",))
	collations = {found[pair][1] for pair in wanted}
	if len(collations) != 1 or None in collations or not next(iter(collations)).startswith("utf8mb4_"):
		raise BucketNotBuildable("bucket_collation")
	schema = Schema(
		party_length=int(found[(LEDGER, "party")][0]),
		name_length=max(int(found[pair][0]) for pair in names),
		collation=builtin_reader._safe_collation(collations.pop()),
		max_sort_length=int(frappe.db.sql("SELECT @@max_sort_length", ())[0][0]),
	)
	_SCHEMAS[(frappe.local.site, side)] = schema
	return schema


def _weight(column: str, length: int) -> str:
	"""The class or name key of a column of the ledger, computed by the database (never in Python)."""
	return f"WEIGHT_STRING(`{column}` AS CHAR({int(length)}))"


def _short(raw) -> bytes | None:
	"""A 16-byte form of a padded `WEIGHT_STRING` key (equal keys give equal short keys; a collision only merges).

	The padded key of a 140-character column is about 280 bytes, which would be the dominant driver state at
	250k names. Hashed here as soon as it arrives, nothing keeps the long form.
	"""
	return None if raw is None else hashlib.blake2b(bytes(raw), digest_size=16).digest()


def _predicate(handover: Handover):
	"""The report's own ledger predicate (`_ledger_predicate`) plus the anchor: P1's, routing's and U3''s predicate."""
	ple = frappe.qb.DocType("Payment Ledger Entry")
	criteria = builtin_reader._ledger_predicate(ple, handover.company, handover.side, handover.side_accounts)
	return ple, Criterion.all(criteria) & (ple.posting_date <= handover.anchor)


def _predicate_sql(handover: Handover, wrapper: NamedParameterWrapper) -> str:
	"""The predicate as statement text whose values (company, accounts, date) are query parameters of `wrapper`."""
	return _predicate(handover)[1].get_sql(quote_char="`", param_wrapper=wrapper)


# ---------------------------------------------------------------------------------------------- the budget


class DriverBudget:
	"""The real-size cap of the pre-pass (D-R2-10): a phase schedule, one authoritative check per step.

	`hold` registers a live array or list (its size is read from the object, never from a formula), `charge` an
	explicit amount (a dict, a bitmap, an allowance). `check(phase, transient)` is `held + the ONE largest transient
	of the coming step`; above `DRIVER_MAX_BYTES` it refuses (`history_too_large`, detail `('driver_bytes', phase)`)
	BEFORE the step runs. Integers only: the figures and phases are the only things a log or a stat sees.
	"""

	def __init__(self):
		self._live: dict = {}
		self._charged: dict = {}
		self.peak = 0
		self.phase = None
		self.by_phase: dict = {}
		self.last = 0

	def __repr__(self):
		return f"DriverBudget(peak_mib={self.peak // MIB}, phase={self.phase})"

	def hold(self, name: str, obj) -> None:
		self._live[name] = obj

	def drop(self, *names: str) -> None:
		for name in names:
			self._live.pop(name, None)
			self._charged.pop(name, None)

	def charge(self, name: str, nbytes: int) -> None:
		self._charged[name] = int(nbytes)

	def held(self) -> int:
		total = 0.0
		for obj in self._live.values():
			if isinstance(obj, array):
				total += len(obj) * obj.itemsize * ARRAY_SLACK
			else:
				total += len(obj) * LIST_ITEM_BYTES
		return int(total) + sum(self._charged.values())

	def check(self, phase: str, transient: int = 0) -> int:
		figure = self.held() + int(transient)
		self.last = figure
		if figure > self.by_phase.get(phase, 0):
			self.by_phase[phase] = figure
		if figure > self.peak:
			self.peak, self.phase = figure, phase
		if figure > DRIVER_MAX_BYTES:
			raise ReaderFallback("too_many_lines", ("driver_bytes", phase))
		return figure

	def note(self, phase: str, figure: int) -> None:
		"""Record the figure for a step that has its own cap."""
		self.last = int(figure)
		self.by_phase[phase] = max(self.by_phase.get(phase, 0), int(figure))
		if figure > self.peak:
			self.peak, self.phase = int(figure), phase

	@property
	def peak_mib(self) -> int:
		return self.peak // MIB


def _sort_transient(parties: int) -> int:
	"""The one largest transient of the party-map sort or the fold sort (they never run together)."""
	return max(SORT_BUILD_BYTES, SORT_ITEM_BYTES) * parties


# --------------------------------------------------------------------------------------------- the pre-pass


def _batches(items, size: int | None = None):
	"""Lists of up to `size` items (`NAME_CHUNK`, read when the iteration starts): streaming, nothing sorted or copied whole."""
	size = size or NAME_CHUNK
	batch: list = []
	for item in items:
		batch.append(item)
		if len(batch) >= size:
			yield batch
			batch = []
	if batch:
		yield batch


class UnionFind:
	"""Disjoint sets of class ids on a packed array; the root of a set is its smallest class id.

	`merges` counts the unions that joined two sets (an extra union only merges components: it never splits one).
	"""

	def __init__(self, size: int):
		self.parent = array("I", range(size))
		self.merges = 0

	def find(self, item: int) -> int:
		parent = self.parent
		while parent[item] != item:
			parent[item] = parent[parent[item]]
			item = parent[item]
		return item

	def union(self, items: Iterable[int]) -> None:
		roots = sorted({self.find(item) for item in items})
		for other in roots[1:]:
			self.parent[other] = roots[0]
			self.merges += 1


def _salt() -> bytes:
	"""The key of the party and fold digests: random per build, kept in memory only (never logged, stored or in a repr)."""
	return os.urandom(16)


def _party_digest(salt: bytes, text: str) -> tuple[int, int]:
	"""`(hi, chk)` of an exact party string: 44 bits for the sort key, 64 bits for the check (keyed BLAKE2b-128)."""
	raw = hashlib.blake2b(text.encode("utf-8"), digest_size=16, key=salt, person=b"pcal-party").digest()
	return int.from_bytes(raw[:8], "big") >> (64 - _HI_BITS), int.from_bytes(raw[8:], "big")


def _fold_digest(salt: bytes, text: str) -> int:
	"""The 44-bit digest of a casefolded string (its own personalisation: independent of `_party_digest`)."""
	raw = hashlib.blake2b(text.encode("utf-8"), digest_size=16, key=salt, person=b"pcal-fold").digest()
	return int.from_bytes(raw[:8], "big") >> (64 - _HI_BITS)


class PartyMap:
	"""Exact party string -> class id, without keeping the strings (D-R2-2).

	Two sorted packed arrays: `key_cid` (`hi << 20 | class id`) and `chk`. A party is found by its `hi` run and its
	`chk`. Every pair of entries with an equal `(hi, chk)` and different classes was unioned at build time, so the
	class returned is always a class of the party's own component (exact bucket assignment). A string that P1 did
	not return is `reader_error('class_map')` (digest-based: a foreign string passes only on a 108-bit collision of a
	random per-build key).
	"""

	def __init__(self, salt: bytes, key_cid: array, chk: array, null_cid: int = -1):
		self._salt = salt
		self.key_cid = key_cid
		self.chk = chk
		self.null_cid = null_cid  # the class of the party-less lines (R2-NP), -1 when there are none

	def __repr__(self):
		return f"PartyMap(parties={len(self.key_cid)})"

	def __len__(self):
		return len(self.key_cid)

	@classmethod
	def build(cls, salt: bytes, p1: "_P1", uf: UnionFind) -> "PartyMap":
		"""Sort the arrivals by `hi`, take the classes and checks in that order, and union equal `(hi, chk)`."""
		order = sorted(p1.pm_key)
		key_cid = array("Q", (((x >> _ID_BITS) << _ID_BITS) | p1.pm_cid[x & _ID_MASK] for x in order))
		chk = array("Q", (p1.pm_chk[x & _ID_MASK] for x in order))
		del order
		size = len(key_cid)
		start = 0
		while start < size:
			hi = key_cid[start] >> _ID_BITS
			end = start + 1
			while end < size and key_cid[end] >> _ID_BITS == hi:
				end += 1
			if end - start > 1:
				seen: dict = {}
				for at in range(start, end):
					cid = key_cid[at] & _ID_MASK
					first = seen.setdefault(chk[at], cid)
					if first != cid:
						uf.union((first, cid))
			start = end
		return cls(salt, key_cid, chk, 0 if p1.has_null else -1)

	def class_of(self, party) -> int:
		"""The class of an exact party string (a class of the party's component); a miss is `reader_error`, never a skip.

		`None` (a party-less line) is the null class when the side has one (R2-NP), else a miss.
		"""
		if party is None and self.null_cid >= 0:
			return self.null_cid
		if not isinstance(party, str):
			raise ReaderFallback("reader_error", ("class_map",))
		hi, chk = _party_digest(self._salt, party)
		key_cid = self.key_cid
		at = bisect_left(key_cid, hi << _ID_BITS)
		size = len(key_cid)
		while at < size and key_cid[at] >> _ID_BITS == hi:
			if self.chk[at] == chk:
				return key_cid[at] & _ID_MASK
			at += 1
		raise ReaderFallback("reader_error", ("class_map",))


class _P1:
	"""What P1 leaves, flat: arrays by arrival and by class (no per-party object, no per-class object)."""

	def __init__(self):
		self.party_count = 0
		self.class_count = 0
		self.has_null = False  # party-less lines exist: they are class 0 (the null class)
		self.pm_key = array("Q")  # hi << 20 | arrival index
		self.pm_chk = array("Q")
		self.pm_cid = array("I")
		self.fold = array("Q")  # fold hi << 20 | class id
		self.pair_cid = array("I")
		self.pair_id = array("H")
		self.pair_count = array("I")
		self.weight = array("Q")  # per class: generic lines; later the component weight at the root
		self.pair_types: list = []
		self.p1_pairs: dict = {}
		self.total = Decimal(0)


def _p1_query(handover: Handover, schema: Schema) -> tuple[str, dict]:
	"""P1's statement and its parameters (company, accounts and date are parameters, never text).

	Ordered by the class key, then by the exact party bytes: a class id is a counter and no class dict exists. Both
	ORDER BY terms are aggregates (valid under ONLY_FULL_GROUP_BY). The order is checked again in the sink.
	"""
	wrapper = NamedParameterWrapper()
	# MIN(...) of a group of identical binary strings is that string: the select list is valid under
	# ONLY_FULL_GROUP_BY, which `GROUP BY CAST(party AS BINARY)` would otherwise break.
	query = (
		f"SELECT MIN(party), MIN({_weight('party', schema.party_length)}) AS cls, voucher_type, "
		f"against_voucher_type, CAST(SUM(amount) AS CHAR), COUNT(*) FROM `{LEDGER}` "
		f"WHERE {_predicate_sql(handover, wrapper)} "
		"GROUP BY CAST(party AS BINARY), voucher_type, against_voucher_type "
		"ORDER BY cls, MIN(CAST(party AS BINARY))"
	)
	return query, wrapper.get_parameters()


def _read_p1(
	handover: Handover, schema: Schema, db, check, budget: DriverBudget, salt: bytes, party_files=None
) -> _P1:
	"""P1: the ordered stream, the class ids, the pair rows, the party-map and fold entries. Checked against the control."""
	if schema.max_sort_length is not None and schema.max_sort_length < 4 * schema.party_length:
		raise ReaderFallback("reader_error", ("p1_sort_length",))
	query, values = _p1_query(handover, schema)
	p1 = _P1()
	invoice_type = handover.invoice_type
	for name in ("pm_key", "pm_chk", "pm_cid", "fold", "pair_cid", "pair_id", "pair_count", "weight"):
		budget.hold(name, getattr(p1, name))
	pair_ids: dict = {}
	current: dict = {}
	p1_pairs = p1.p1_pairs
	state = {"cls": None, "pb": None, "rows": 0, "total": Decimal(0), "seen_party": False}

	def flush():
		cid = p1.class_count - 1
		for pid, count in current.items():
			p1.pair_cid.append(cid)
			p1.pair_id.append(pid)
			p1.pair_count.append(count)
		current.clear()

	def sink(row):
		party, cls, voucher_type, against_type, amount, count = row
		state["rows"] += 1
		rows = state["rows"]
		if rows % CLOCK_EVERY_ROWS == 0:
			check()
		if rows % STREAM_BATCH == 0:
			budget.check("p1", _sort_transient(p1.party_count) + STREAM_ALLOWANCE)
		key = (voucher_type, against_type)
		p1_pairs[key] = p1_pairs.get(key, 0) + count
		state["total"] += Decimal(amount or 0)
		if party is None:
			if state["seen_party"]:  # NULL sorts first: a NULL after a party is an order violation
				raise ReaderFallback("reader_error", ("p1_order",))
			if not p1.has_null:
				# the null class (R2-NP): the party-less lines are ONE class (id 0), whatever their type pair
				p1.has_null = True
				p1.class_count += 1
				p1.weight.append(0)
		else:
			if not isinstance(party, str):
				raise ReaderFallback("reader_error", ("class_map",))
			state["seen_party"] = True
			party_bytes = party.encode("utf-8")
			previous = state["cls"]
			if previous is not None and (cls < previous or (cls == previous and party_bytes < state["pb"])):
				raise ReaderFallback("reader_error", ("p1_order",))
			if previous is None or cls != previous:
				if p1.class_count:
					flush()
				p1.class_count += 1
				p1.weight.append(0)
				state["cls"], state["pb"] = cls, None
			if party_bytes != state["pb"]:
				state["pb"] = party_bytes
				if p1.party_count >= DRIVER_MAX_NAMES:
					raise ReaderFallback("too_many_lines", ("driver_names",))
				cid = p1.class_count - 1
				hi, chk = _party_digest(salt, party)
				p1.pm_key.append((hi << _ID_BITS) | p1.party_count)
				p1.pm_chk.append(chk)
				p1.pm_cid.append(cid)
				p1.fold.append((_fold_digest(salt, party.casefold()) << _ID_BITS) | cid)
				p1.party_count += 1
				if party and party_files is not None:
					party_files.add("parties", (cid, party))
		pid = pair_ids.get(key)
		if pid is None:
			if len(pair_ids) >= MAX_PAIR_TYPES:
				raise ReaderFallback("too_many_lines", ("driver_pairs",))
			pid = pair_ids[key] = len(pair_ids)
			p1.pair_types.append(key)
		current[pid] = current.get(pid, 0) + count
		if against_type != invoice_type:
			p1.weight[p1.class_count - 1] += count

	check()
	stream(db, query, values, sink, None)
	if p1.class_count:
		flush()  # the last class (the BucketPlan pair-sum guard catches a missed one)
	p1.total = state["total"]
	if p1_pairs != handover.control.pairs or state["total"] != handover.control.total:
		raise ReaderFallback("reader_error", ("p1_control",))
	budget.check("p1", _sort_transient(p1.party_count) + STREAM_ALLOWANCE)
	return p1


def _union_casefold(fold: array, uf: UnionFind) -> None:
	"""U4: classes whose exact strings have an equal `str.casefold()` (the party-detail and schedule maps fold).

	A sorted array of 44-bit casefold digests: every run of equal digests is unioned (equal casefold -> equal digest;
	a 44-bit collision of different casefolds only adds a union).
	"""
	ordered = sorted(fold)
	for at in range(1, len(ordered)):
		if ordered[at] >> _ID_BITS == ordered[at - 1] >> _ID_BITS:
			uf.union((ordered[at - 1] & _ID_MASK, ordered[at] & _ID_MASK))


def _stream_windowed(db, query: str, values, sink: Callable[[tuple], None], check) -> int:
	"""Stream a statement that ends with `COUNT(*) OVER ()`: the row count comes from the server in every row.

	The one in-statement form of `stream`'s `expected` (D-R2-5): the clock check runs before the statement and every
	`CLOCK_EVERY_ROWS` rows, the sink gets the row without its last column, and after EOF the streamed count must
	equal the window count (no rows: 0). A difference is `reader_error('stream_count')`. Every windowed statement
	of the pre-pass goes through here; no call site checks counts by itself.
	"""
	check()
	window: list = []
	count = [0]

	def each(row):
		if not window:
			window.append(row[-1])
		count[0] += 1
		if count[0] % CLOCK_EVERY_ROWS == 0:
			check()
		sink(row[:-1])

	stream(db, query, values, each, None)
	if (window[0] if window else 0) != count[0]:
		raise ReaderFallback("reader_error", ("stream_count",))
	return count[0]


def _u3_candidates_query(handover: Handover, schema: Schema) -> tuple[str, dict]:
	"""U3' step 1: `(name key, one name, own invoice line, window count)` of the name keys that more than one party carries."""
	m = schema.name_length
	wrapper = NamedParameterWrapper()
	predicate = _predicate_sql(handover, wrapper)
	types = ", ".join(f"'{name}'" for name in _NAME_TYPES)
	return (
		f"SELECT nk, MIN(n), MAX(own_inv), COUNT(*) OVER () FROM ("
		f"SELECT {_weight('voucher_no', m)} AS nk, voucher_no AS n, party, "
		f"voucher_type IN ('Sales Invoice', 'Purchase Invoice') AS own_inv "
		f"FROM `{LEDGER}` WHERE {predicate} "
		f"UNION ALL SELECT {_weight('against_voucher_no', m)}, against_voucher_no, party, 0 "
		f"FROM `{LEDGER}` WHERE {_predicate_sql(handover, wrapper)} AND against_voucher_type IN ({types})"
		") x GROUP BY nk HAVING COUNT(DISTINCT party) + MAX(party IS NULL) > 1 ORDER BY NULL",
		wrapper.get_parameters(),
	)


def _keyed_rows_query(
	handover: Handover, schema: Schema, column: str, extra, *, counted: bool
) -> tuple[str, dict]:
	"""`(name key, party[, line count], window count)` of the ledger lines of P1's predicate and `extra`.

	One row per (key, exact party). The key is made in a derived table and the outer statement groups by it, so the
	select list is valid under ONLY_FULL_GROUP_BY (an expression repeated in `GROUP BY` is not matched by every
	server). The last column is the in-statement row count (`_stream_windowed`).
	"""
	ple, criterion = _predicate(handover)
	wrapper = NamedParameterWrapper()
	where = (criterion & extra(ple)).get_sql(quote_char="`", param_wrapper=wrapper)
	count = ", COUNT(*)" if counted else ""
	return (
		f"SELECT nk, MIN(party){count}, COUNT(*) OVER () FROM (SELECT {_weight(column, schema.name_length)} AS nk, "
		f"party, CAST(party AS BINARY) AS pb FROM `{LEDGER}` WHERE {where}) x GROUP BY nk, pb ORDER BY NULL",
		wrapper.get_parameters(),
	)


def _u3_classes_query(handover: Handover, schema: Schema, column: str, chunk: list) -> tuple[str, dict]:
	"""U3' step 3: the lines whose `column` is one of `chunk`."""

	def extra(ple):
		criterion = getattr(ple, column).isin(chunk)
		if column == "against_voucher_no":
			criterion &= ple.against_voucher_type.isin(list(_NAME_TYPES))
		return criterion

	return _keyed_rows_query(handover, schema, column, extra, counted=False)


def _union_name_strings(
	handover: Handover,
	schema: Schema,
	party_map: PartyMap,
	uf: UnionFind,
	db,
	check,
	files,
	budget: DriverBudget,
) -> dict:
	"""U3': the classes that share a voucher-name string (windowed streams, chunked through a private disk file).

	Step 1 streams the candidates to `files` (nothing is kept in memory); they are read back in batches: population
	(a) per batch, the kept names are flushed in groups of `NAME_CHUNK` through step 3, one `by_key` across both
	columns of a flush. Every statement that can return a fan-out is streamed; the buffered ones return at most
	one row per name.
	"""
	budget.check("u3", STREAM_ALLOWANCE + CHUNK_ALLOWANCE)
	stats = {"u3_candidates": 0, "u3_kept": 0}

	def collect(row):
		nk, name, own = row
		files.add("u3", (_short(nk), bool(own), name))

	query, values = _u3_candidates_query(handover, schema)
	stats["u3_candidates"] = _stream_windowed(db, query, values, collect, check)
	if not stats["u3_candidates"]:
		return stats

	def flush(kept: list):
		by_key: dict = {}

		def sink(row):
			nk, party = row
			cid = party_map.class_of(party)
			first = by_key.setdefault(_short(nk), cid)
			if first != cid:
				uf.union((first, cid))

		for column in ("voucher_no", "against_voucher_no"):
			for chunk in _batches(kept):
				query, values = _u3_classes_query(handover, schema, column, chunk)
				_stream_windowed(db, query, values, sink, check)

	kept: list = []
	for batch in _batches(files.read("u3")):
		check()
		populated = _population(handover, schema, [name for _, _, name in batch], check)
		kept.extend(name for nk, own, name in batch if own or nk in populated)
		if len(kept) >= NAME_CHUNK:
			stats["u3_kept"] += len(kept)
			flush(kept)
			kept = []
	if kept:
		stats["u3_kept"] += len(kept)
		flush(kept)
	return stats


def _population(handover: Handover, schema: Schema, names: list, check) -> set:
	"""The name keys of the headers the reader would read: Sales and Purchase Invoices, Journal Entries with a bill no."""
	m = schema.name_length
	keys: set = set()
	for doctype in (*_INVOICE_TYPES, "Journal Entry"):
		table = frappe.qb.DocType(doctype)
		for chunk in _batches(names):
			check()
			query = (
				frappe.qb.from_(table)
				.select(Function("WEIGHT_STRING", LiteralValue(f"`name` AS CHAR({int(m)})")))
				.where(
					(table.posting_date <= handover.anchor)
					& (table.company == handover.company)
					& (table.docstatus == 1)
					& table.name.isin(chunk)
				)
			)
			if doctype == "Journal Entry":
				query = query.where(Function("CHAR_LENGTH", table.bill_no) > 0)
			keys.update(_short(key) for (key,) in query.run())
	return keys


def _fetch_name_keys(schema: Schema, chunk: list) -> list:
	"""`(name, name key)` of each exact name of `chunk`, computed by the database in the form of the column's key."""
	selects = " UNION ALL ".join(
		f"SELECT %s, WEIGHT_STRING(CONVERT(%s USING utf8mb4) COLLATE {schema.collation} "
		f"AS CHAR({int(schema.name_length)}))"
		for _ in chunk
	)
	return list(frappe.db.sql(selects, [value for each in chunk for value in (each, each)]))


def _against_query(handover: Handover, schema: Schema, chunk: list) -> tuple[str, dict]:
	"""`(name key, party, line count, window count)` of the lines against these invoice names (the side's invoice type only)."""
	return _keyed_rows_query(
		handover,
		schema,
		"against_voucher_no",
		lambda ple: (ple.against_voucher_type == handover.invoice_type) & ple.against_voucher_no.isin(chunk),
		counted=True,
	)


def _fetch_schedule(handover: Handover, chunk: list) -> list:
	"""`(invoice name, Payment Schedule row count)` for `chunk`."""
	schedule = frappe.qb.DocType("Payment Schedule")
	return list(
		frappe.qb.from_(schedule)
		.select(schedule.parent, Count("*"))
		.where((schedule.parenttype == handover.invoice_type) & schedule.parent.isin(chunk))
		.groupby(schedule.parent)
		.run()
	)


def _bit_of(salt: bytes, key: bytes) -> int:
	"""The bitmap index of a name key: a salt-keyed digest, so crafted names cannot fill `repeat_keys`."""
	return int.from_bytes(hashlib.blake2b(key, digest_size=3, key=salt).digest(), "big")


@dataclass
class _Routing:
	"""What routing leaves: the sorted invoice names, each name's routed class, and the per-class weights."""

	names: list = field(repr=False)
	routed_class: array = field(repr=False)
	route_weight: array = field(repr=False)
	sched_weight: array = field(repr=False)
	stats: dict = field(default_factory=dict)


def _routing(
	handover: Handover,
	schema: Schema,
	party_map: PartyMap,
	uf: UnionFind,
	class_count: int,
	db,
	check,
	budget: DriverBudget,
	salt: bytes,
) -> _Routing:
	"""Ledger routing (D-B4) with the rows of U1 and U2: one sorted name list, two passes, exact weights.

	The key pass stores every name's 128-bit key (and finds the in-D keys that occur twice with a 2 MiB bitmap); the
	against pass streams the lines of each batch of names and unions every class of every key at once (this is the
	routing union and U1, both "all classes of one key"), U2 unions the first class of a key with the representative
	of each return group of the name (a name in two groups is in both: N-3). A key's line count goes to its first
	class once. The rows of a key come back in every batch that holds a spelling of it; only in-D names count.
	"""
	discovery = handover.discovery
	sets = (
		discovery.open,
		discovery.due_in_window,
		discovery.fx,
		discovery.multi,
		discovery.orphans,
		discovery.returns,
	)
	groups: dict = {}
	for ret, original in handover.return_entries.items():
		if original:
			groups.setdefault(original, {original}).add(ret)
	group_of: dict = {}
	for number, group in enumerate(groups.values()):
		for name in group:
			group_of[name] = (*group_of.get(name, ()), number)
	group_count = len(groups)
	del groups
	budget.charge("group_of", len(group_of) * GROUP_ENTRY_BYTES)
	total = sum(len(each) for each in sets) + len(group_of)
	budget.check("routing", total * ROUTING_LIST_BYTES)
	names = [*itertools.chain(*sets, group_of)]
	names.sort()
	kept = 0
	for name in names:  # the dedupe, in place
		if kept == 0 or name != names[kept - 1]:
			names[kept] = name
			kept += 1
	del names[kept:]
	if kept > DRIVER_MAX_INVOICES:
		raise ReaderFallback("too_many_lines", ("driver_invoices",))
	budget.charge("names", sys.getsizeof(names))
	key_hi = array("Q", [0]) * (kept)
	key_lo = array("Q", [0]) * (kept)
	routed_class = array("I", [NOCLASS]) * kept
	route_weight = array("I", [0]) * (class_count)
	sched_weight = array("I", [0]) * (class_count)
	for name, obj in (
		("key_hi", key_hi),
		("key_lo", key_lo),
		("routed_class", routed_class),
		("route_weight", route_weight),
		("sched_weight", sched_weight),
	):
		budget.hold(name, obj)
	bitmap = bytearray(BITMAP_BYTES)
	budget.charge("bitmap", BITMAP_BYTES)
	budget.check("routing", CHUNK_ALLOWANCE + STREAM_ALLOWANCE)

	def in_d(name: str) -> bool:
		return any(name in each for each in sets)

	repeat_keys: set = set()
	counted: set = set()
	group_rep = array("i", [-1]) * group_count
	stats = {"routing_keys": 0, "routing_keys_repeated": 0}
	size = NAME_CHUNK
	# the key pass ends before the against pass starts
	for start in range(0, kept, size):
		check()
		chunk = names[start : start + size]
		keys = dict(_fetch_name_keys(schema, chunk))
		for offset, name in enumerate(chunk):
			short = _short(keys[name])
			at = start + offset
			key_hi[at] = int.from_bytes(short[:8], "big")
			key_lo[at] = int.from_bytes(short[8:], "big")
			if in_d(name):
				bit = _bit_of(salt, short)
				if bitmap[bit >> 3] & (1 << (bit & 7)):
					repeat_keys.add(short)
				else:
					bitmap[bit >> 3] |= 1 << (bit & 7)
		budget.charge("repeat_keys", len(repeat_keys) * SET_ENTRY_BYTES)
		budget.check("routing", CHUNK_ALLOWANCE)
	for start in range(0, kept, size):
		chunk = names[start : start + size]
		by_key: dict = {}

		def sink(row, by_key=by_key):
			nk, party, count = row
			cid = party_map.class_of(party)
			key = _short(nk)
			entry = by_key.get(key)
			if entry is None:
				by_key[key] = [cid, count]
				return
			if entry[0] != cid:
				uf.union((entry[0], cid))
			entry[1] += count

		budget.check("routing", CHUNK_ALLOWANCE + STREAM_ALLOWANCE)
		query, values = _against_query(handover, schema, chunk)
		_stream_windowed(db, query, values, sink, check)
		routed_here: list = []
		for offset, name in enumerate(chunk):
			at = start + offset
			key = key_hi[at].to_bytes(8, "big") + key_lo[at].to_bytes(8, "big")
			entry = by_key.get(key)
			if entry is None:
				continue
			first, count = entry
			if in_d(name):
				routed_class[at] = first
				routed_here.append(at)
				if key not in repeat_keys:
					route_weight[first] += count
					stats["routing_keys"] += 1
				elif key not in counted:
					counted.add(key)
					route_weight[first] += count
					stats["routing_keys"] += 1
				else:
					stats["routing_keys_repeated"] += 1
			for number in group_of.get(name, ()):
				if group_rep[number] < 0:
					group_rep[number] = first
				else:
					uf.union((group_rep[number], first))
		budget.charge("counted", len(counted) * SET_ENTRY_BYTES)
		if routed_here:
			by_name = {names[at]: at for at in routed_here}
			folded: dict | None = None
			for parent, rows in _fetch_schedule(handover, [names[at] for at in routed_here]):
				at = by_name.get(parent)
				if at is None:
					# `IN` matches letter case loosely: a schedule parent may be spelled differently from the name
					folded = folded or {each.casefold(): idx for each, idx in by_name.items()}
					at = folded.get(parent.casefold())
				if at is not None:
					sched_weight[routed_class[at]] += -(-rows * SCHEDULE_ROW_BYTES // BUCKET_BYTES_PER_LINE)
		del by_key
	budget.drop("key_hi", "key_lo", "group_of", "bitmap", "repeat_keys", "counted")
	return _Routing(names, routed_class, route_weight, sched_weight, stats)


class Comp(NamedTuple):
	"""One component: its root class, its weight in ledger lines and its member count."""

	root: int
	weight: int
	size: int


@dataclass(frozen=True)
class Prepass:
	"""What the pre-pass leaves for the buckets (arrays only). Names and keys are never in a repr (it could reach a log)."""

	schema: Schema
	party_map: PartyMap = field(repr=False)
	party_count: int
	class_count: int
	root: array = field(repr=False)
	weight: array = field(repr=False)  # at a root: the component's weight
	comp_size: array = field(repr=False)  # at a root: its member count
	pair_cid: array = field(repr=False)
	pair_id: array = field(repr=False)
	pair_count: array = field(repr=False)
	pair_types: list = field(repr=False)
	p1_pairs: dict = field(repr=False)
	p1_total: Decimal = field(repr=False)
	names: list = field(repr=False)
	routed_class: array = field(repr=False)
	null_class: int = -1  # the class of the party-less lines (R2-NP), -1 when there are none
	merges: int = 0
	stats: dict = field(default_factory=dict)

	def class_of(self, party) -> int:
		"""The class of an exact party string: a class of the party's component (see `PartyMap`)."""
		return self.party_map.class_of(party)

	def component_of(self, cid: int) -> int:
		return self.root[cid]

	def components(self) -> Iterator[Comp]:
		for cid in range(self.class_count):
			if self.root[cid] == cid:
				yield Comp(cid, self.weight[cid], self.comp_size[cid])

	@property
	def component_count(self) -> int:
		return sum(1 for cid in range(self.class_count) if self.root[cid] == cid)


def prepass(
	handover: Handover,
	schema: Schema,
	*,
	db=None,
	check=None,
	floor: int = 0,
	budget: DriverBudget | None = None,
	party_files: cache_spill.LineFiles | None = None,
) -> Prepass:
	"""P1, the party map, the union rules, the routing of discovered invoices, the components and their weights.

	P1 equals the in-view `ledger_control` pair by pair and in total (else `reader_error`). The party-less lines
	(party IS NULL) are ONE class, the null class (class 0, Amendment R2-NP): their open and settled lines stay in one
	bucket. The window filter guard in `_capturing_assemble` applies to each bucket before scope reasons merge.
	`check` checks the view clock before each statement and during long loops. The `budget` refuses
	(`history_too_large`, detail `driver_bytes`) before a step that would pass `DRIVER_MAX_BYTES`.
	When the caller supplies `party_files`, P1 writes the exact nonempty strings for oracle sampling.
	"""
	db = db or frappe.db
	check = check or (lambda: None)
	budget = budget if budget is not None else DriverBudget()
	try:
		return _prepass(handover, schema, db, check, floor, budget, party_files)
	except ReaderFallback as exc:
		if exc.detail and exc.detail[0] == "driver_bytes":
			_log_refused(handover, exc, budget)
		raise


def _log_refused(handover: Handover, exc: ReaderFallback, budget: DriverBudget) -> None:
	"""One log line of a budget refusal: integers and fixed words only (the build logs nothing else on a refusal)."""
	frappe.logger("payment_calendar").info(
		"cache_refresh driver_refused digest=%s side=%s phase=%s checked_mib=%s",
		cache_refresh.read_log.company_digest_or(handover.company),
		handover.side,
		exc.detail[1] if len(exc.detail) > 1 else "",
		budget.last // MIB,
	)


def _prepass(handover, schema, db, check, floor, budget, party_files) -> Prepass:
	salt = _salt()
	p1 = _read_p1(handover, schema, db, check, budget, salt, party_files)
	uf = UnionFind(p1.class_count)
	budget.hold("parent", uf.parent)
	party_map = PartyMap.build(salt, p1, uf)
	digest_unions = uf.merges
	budget.drop("pm_key", "pm_chk", "pm_cid")
	p1.pm_key = p1.pm_chk = p1.pm_cid = None
	budget.hold("party_map_key", party_map.key_cid)
	budget.hold("party_map_chk", party_map.chk)
	budget.check("p1", _sort_transient(p1.party_count) + STREAM_ALLOWANCE)
	_union_casefold(p1.fold, uf)
	fold_unions = uf.merges - digest_unions
	budget.drop("fold")
	p1.fold = None
	files = cache_spill.LineFiles(floor)
	try:
		u3 = _union_name_strings(handover, schema, party_map, uf, db, check, files, budget)
	finally:
		files.close()
	routing = _routing(handover, schema, party_map, uf, p1.class_count, db, check, budget, salt)
	root = array("I", (uf.find(cid) for cid in range(p1.class_count)))
	weight = p1.weight
	size = array("I", [0]) * (p1.class_count)
	for cid in range(p1.class_count):
		at = root[cid]
		if at == cid:
			weight[cid] += routing.route_weight[cid] + routing.sched_weight[cid]
		else:
			weight[at] += weight[cid] + routing.route_weight[cid] + routing.sched_weight[cid]
		size[at] += 1
	budget.hold("root", root)
	budget.hold("comp_size", size)
	budget.drop("parent", "route_weight", "sched_weight")
	components = sum(1 for cid in range(p1.class_count) if root[cid] == cid)
	stats = {
		"parties": p1.party_count,
		"null_class": int(p1.has_null),
		"classes": p1.class_count,
		"components": components,
		"digest_unions": digest_unions,
		"fold_unions": fold_unions,
		**u3,
		**routing.stats,
		"driver_peak_mib": budget.peak_mib,
		"driver_peak_phase": budget.phase or "",
	}
	return Prepass(
		schema=schema,
		party_map=party_map,
		party_count=p1.party_count,
		class_count=p1.class_count,
		root=root,
		weight=weight,
		comp_size=size,
		pair_cid=p1.pair_cid,
		pair_id=p1.pair_id,
		pair_count=p1.pair_count,
		pair_types=p1.pair_types,
		p1_pairs=p1.p1_pairs,
		p1_total=p1.total,
		names=routing.names,
		routed_class=routing.routed_class,
		null_class=party_map.null_cid,
		merges=uf.merges,
		stats=stats,
	)


# --------------------------------------------------------------------------------------------- the planner


def bucket_lines(limit_bytes: int, p0_bytes: int) -> int:
	"""The static bin capacity in ledger lines (D-B5): `A = limit - P0'`, `(0.95 A - 64 MiB) / 1.21 / BYTES_PER_LINE`.

	P0' is P0 plus the planning transient and the sample reservation (D-R2-9). A full bin at the plateau and the
	one-bucket allowance, plus the fixed allowance, reaches exactly 0.95 A; the last 5 % of `A` is the clean-up
	reserve. Zero or negative headroom gives 0 (every component is then too large).
	"""
	headroom = limit_bytes - p0_bytes
	return max(0, int((FILL_SHARE * headroom - FIXED_ALLOWANCE_BYTES) / PLATEAU / BUCKET_BYTES_PER_LINE))


def _plan_sort_bytes(pre: Prepass) -> int:
	"""The FFD pass: the sorted list of roots, `bucket_of_root` and the per-bin loads (alive together)."""
	roots = pre.component_count
	return int((SORT_ITEM_BYTES * roots + 4 * pre.class_count + 8 * roots) * ARRAY_SLACK)


def _plan_array_bytes(pre: Prepass, buckets: int) -> int:
	"""The `BucketPlan` arrays (after the sorted list is freed): `bucket_of_class`, the name indices, K x pair types."""
	routed = sum(1 for at in pre.routed_class if at != NOCLASS)
	return int((4 * pre.class_count + 4 * routed + 4 * buckets * max(1, len(pre.pair_types))) * ARRAY_SLACK)


def planning_transient(pre: Prepass) -> int:
	"""What the planner and the `BucketPlan` need on top of the pre-pass state: the larger of the two steps (D-R2-9)."""
	return max(_plan_sort_bytes(pre), _plan_array_bytes(pre, pre.component_count))


def _order(pre: Prepass, tie_seed: int | None) -> list:
	"""The roots as `((W_MAX - weight) << 20) | root` keys: weight descending, then root ascending (a test seed shuffles equal weights)."""
	weights = pre.weight
	keys = []
	for cid in range(pre.class_count):
		if pre.root[cid] == cid:
			if weights[cid] > W_MAX:
				raise ReaderFallback("too_many_lines", ("driver_weight",))
			keys.append(((W_MAX - weights[cid]) << _ID_BITS) | cid)
	if tie_seed is None:
		keys.sort()
		return keys
	rng = random.Random(tie_seed)
	return sorted(keys, key=lambda key: (key >> _ID_BITS, rng.random()))


def _early_refusal(pre: Prepass, capacity: int) -> None:
	total = sum(comp.weight for comp in pre.components())
	if capacity <= 0:
		if total > 0:
			raise ReaderFallback("too_many_lines", ("component_too_large",))
	elif -(-total // capacity) > MAX_BUCKETS:
		raise ReaderFallback("too_many_lines", ("bucket_count",))


def plan_capacity(
	pre: Prepass, capacity: int, tie_seed: int | None = None, budget: DriverBudget | None = None
) -> array:
	"""First-fit decreasing over `capacity` lines: `bucket_of_root` (`array('I')`, sentinel for a non-root).

	A component above the capacity is `history_too_large` (no sub-party split); more bins than `MAX_BUCKETS` is too.
	The early refusals run before the sort and the FFD loop.
	"""
	_early_refusal(pre, capacity)
	if budget is not None:
		budget.check("planning", _plan_sort_bytes(pre))
	order = _order(pre, tie_seed)
	bucket_of_root = array("I", [NOCLASS]) * pre.class_count
	loads = array("Q")
	for key in order:
		root = key & _ID_MASK
		weight = W_MAX - (key >> _ID_BITS)
		if weight > capacity:
			raise ReaderFallback("too_many_lines", ("component_too_large",))
		for index in range(len(loads)):
			if loads[index] + weight <= capacity:
				loads[index] += weight
				bucket_of_root[root] = index
				break
		else:
			if len(loads) >= MAX_BUCKETS:
				raise ReaderFallback("too_many_lines", ("bucket_count",))
			loads.append(weight)
			bucket_of_root[root] = len(loads) - 1
	del order
	return bucket_of_root


def plan_balanced(
	pre: Prepass, count: int, tie_seed: int | None = None, budget: DriverBudget | None = None
) -> array:
	"""`count` bins of about equal weight (the operator's `force_buckets`): `bucket_of_root`; an empty bin is dropped later."""
	if budget is not None:
		budget.check("planning", _plan_sort_bytes(pre))
	order = _order(pre, tie_seed)
	bucket_of_root = array("I", [NOCLASS]) * pre.class_count
	loads = array("Q", [0]) * (max(1, count))
	for key in order:
		root = key & _ID_MASK
		index = loads.index(min(loads))
		loads[index] += W_MAX - (key >> _ID_BITS)
		bucket_of_root[root] = index
	del order
	return bucket_of_root


def _roots_to_array(pre: Prepass, bins: list) -> array:
	"""A test partition (a list of lists of roots) as `bucket_of_root`; a root left out or in two bins is `bucket_plan`."""
	bucket_of_root = array("I", [NOCLASS]) * pre.class_count
	for index, bucket in enumerate(bins):
		for item in bucket:
			root = getattr(item, "root", item)
			if not 0 <= root < pre.class_count or pre.root[root] != root or bucket_of_root[root] != NOCLASS:
				raise ReaderFallback("reader_error", ("bucket_plan",))
			bucket_of_root[root] = index
	return bucket_of_root


@dataclass(frozen=True)
class BucketPlan:
	"""Which bucket every class, every routed invoice name and every pair count belongs to. Immutable after `_plan`."""

	count: int
	bucket_of_class: array = field(repr=False)
	weights: array = field(repr=False)
	pairs: array = field(repr=False)  # K x pair types, row-major
	pair_types: list = field(repr=False)
	name_index: array = field(repr=False)
	name_offset: array = field(repr=False)
	names: list = field(repr=False)
	pre: Prepass = field(repr=False)

	def bucket_of_party(self, party) -> int:
		return self.bucket_of_class[self.pre.class_of(party)]

	def weight(self, bucket: int) -> int:
		return self.weights[bucket]

	def control(self, bucket: int) -> LedgerControl:
		"""The bucket's ledger control: its pair counts; the total is None (no bucket-mode path reads it)."""
		width = len(self.pair_types)
		row = self.pairs[bucket * width : (bucket + 1) * width]
		return LedgerControl(
			None, {pair: count for pair, count in zip(self.pair_types, row, strict=True) if count}
		)

	def routed_names(self, bucket: int) -> frozenset:
		"""The discovered invoice names routed to `bucket`: its own indices only."""
		start, end = self.name_offset[bucket], self.name_offset[bucket + 1]
		return frozenset(self.names[at] for at in self.name_index[start:end])


def _bucket_plan(pre: Prepass, bucket_of_root: array) -> BucketPlan:
	"""The immutable plan with its invariants: every root in one bin, every class a bucket in [0, K), pair sums = P1's."""
	used = sorted({bucket_of_root[cid] for cid in range(pre.class_count) if pre.root[cid] == cid})
	if any(item == NOCLASS for item in used):
		raise ReaderFallback("reader_error", ("bucket_plan",))
	if not used:
		used = [0]  # an empty side: one empty bucket (the one pass publishes an empty generation)
	remap = {old: new for new, old in enumerate(used)} if used != list(range(len(used))) else None
	count = len(used)
	bucket_of_class = array("I", [0]) * (pre.class_count)
	for cid in range(pre.class_count):
		bucket = bucket_of_root[pre.root[cid]]
		if bucket == NOCLASS:
			raise ReaderFallback("reader_error", ("bucket_plan",))
		bucket = remap[bucket] if remap else bucket
		if bucket >= count:
			raise ReaderFallback("reader_error", ("bucket_plan",))
		bucket_of_class[cid] = bucket
	weights = array("Q", [0]) * (count)
	for comp in pre.components():
		weights[bucket_of_class[comp.root]] += comp.weight
	width = len(pre.pair_types)
	pairs = array("I", [0]) * (count * width)
	for at in range(len(pre.pair_cid)):
		pairs[bucket_of_class[pre.pair_cid[at]] * width + pre.pair_id[at]] += pre.pair_count[at]
	sums = {
		pair: sum(pairs[bucket * width + number] for bucket in range(count))
		for number, pair in enumerate(pre.pair_types)
	}
	if {pair: total for pair, total in sums.items() if total} != pre.p1_pairs:
		raise ReaderFallback("reader_error", ("bucket_plan",))
	offsets = array("I", [0]) * (count + 1)
	for at in pre.routed_class:
		if at != NOCLASS:
			offsets[bucket_of_class[at] + 1] += 1
	for bucket in range(count):
		offsets[bucket + 1] += offsets[bucket]
	index = array("I", [0]) * (offsets[count])
	cursor = array("I", offsets[:count])
	for number, at in enumerate(pre.routed_class):
		if at != NOCLASS:
			bucket = bucket_of_class[at]
			index[cursor[bucket]] = number
			cursor[bucket] += 1
	return BucketPlan(count, bucket_of_class, weights, pairs, pre.pair_types, index, offsets, pre.names, pre)


# -------------------------------------------------------------------------------------------------- memory


def _proc_status(pattern: re.Pattern) -> int:
	with open("/proc/self/status") as handle:  # nosemgrep: frappe-security-file-traversal -- constant path
		found = pattern.search(handle.read())
	return int(found.group(1)) * 1024 if found else 0


def _vm_peak() -> int:
	"""VmPeak of this process in bytes (one function, patched in tests)."""
	return _proc_status(_PEAK_LINE)


def _vm_size() -> int:
	return _proc_status(_SIZE_LINE)


def _address_limit() -> int | None:
	import resource

	soft = resource.getrlimit(resource.RLIMIT_AS)[0]
	return None if soft == resource.RLIM_INFINITY else soft


def _release_memory() -> None:
	"""Between buckets: collect, then give free heap pages back (it lowers RSS, not VmSize)."""
	gc.collect()
	with contextlib.suppress(OSError, AttributeError):  # a job deadline must pass through
		ctypes.CDLL("libc.so.6").malloc_trim(0)


def predicted_bytes(weight: int) -> int:
	return weight * BUCKET_BYTES_PER_LINE


def memory_guard(peak: int, p0: int, limit: int, past_weights: list) -> None:
	"""Refuse (`history_too_large`) before a bucket b >= 2 when VmPeak - P0 is above the plateau rule.

	The rule: `1.21 * max(predicted bytes of the buckets already run) + 64 MiB`, never more than 0.95 of the address
	space left after the pre-pass. Only past buckets count: bucket 1 is never a divisor. Growth beyond the
	prediction inside a bucket is stopped by `RLIMIT_AS`, not here.
	"""
	allowed = min(
		PLATEAU * predicted_bytes(max(past_weights)) + FIXED_ALLOWANCE_BYTES, FILL_SHARE * (limit - p0)
	)
	if peak - p0 > allowed:
		raise ReaderFallback("too_many_lines", ("bucket_memory",))


# --------------------------------------------------------------------------------------------- Phase G


def _generic_criterion(ple, against):
	"""The criterion of one generic read, in the form the reader issues it (`_narrow_lines`)."""
	return ple.against_voucher_type.isnull() if against is None else ple.against_voucher_type == against


def generic_type_of(criterion) -> tuple[bool, str | None]:
	"""`(True, type)` when `criterion` is the reader's generic read of one against type (None: a NULL type), else `(False, None)`.

	Decided on the shape of the criterion, never on statement text: `against_voucher_type = <value>` or
	`against_voucher_type IS NULL`, nothing else.
	"""
	if (
		isinstance(criterion, NullCriterion)
		and getattr(criterion.term, "name", None) == "against_voucher_type"
	):
		return True, None
	if (
		isinstance(criterion, BasicCriterion)
		and criterion.comparator == Equality.eq
		and getattr(criterion.left, "name", None) == "against_voucher_type"
		and isinstance(criterion.right, ValueWrapper)
	):
		return True, criterion.right.value
	return False, None


def is_against_read(criterion, invoice_type: str) -> bool:
	"""True for the reader's against-invoices read: `against_voucher_type = <invoice type> AND against_voucher_no IN (...)`."""
	if not isinstance(criterion, ComplexCriterion):
		return False
	left, right = criterion.left, criterion.right
	return (
		generic_type_of(left) == (True, invoice_type)
		and isinstance(right, ContainsCriterion)
		and getattr(right.term, "name", None) == "against_voucher_no"
	)


def phase_g(
	handover: Handover, pre: Prepass, plan: "BucketPlan", files: cache_spill.LineFiles, db, check
) -> None:
	"""Stream every generic type once and write each line to the file of its class's bucket.

	The query is the reader's own (`_unordered_query` of the hand-over) with one criterion per type, the form
	the reader's `_read` gives; its values are query parameters. Each stream's row count must equal the sum of
	P1's counts for that type. The clock is checked every `CLOCK_EVERY_ROWS` rows.
	"""
	ple = frappe.qb.DocType("Payment Ledger Entry")
	bytes_left = [0]
	for against in handover.discovery.generic_types:
		query = handover.query.where(_generic_criterion(ple, against))
		fields = tuple(term.alias or term.name for term in query._selects)
		party_at = fields.index("party")
		expected = sum(count for (_, pair_against), count in pre.p1_pairs.items() if pair_against == against)
		written = [0]

		def sink(row, party_at=party_at, written=written, against=against):
			bucket = plan.bucket_of_party(row[party_at])
			files.add((bucket, against), row, lambda: bytes_left[0])
			written[0] += 1
			if written[0] % CLOCK_EVERY_ROWS == 0:
				check()
			if written[0] % 1000 == 0:
				_estimate_remaining(files, written[0], expected, bytes_left)

		check()
		wrapper = NamedParameterWrapper()
		stream(db, query.get_sql(param_wrapper=wrapper), wrapper.get_parameters(), sink, expected)


def _estimate_remaining(files: cache_spill.LineFiles, written: int, expected: int, bytes_left: list) -> None:
	"""Bytes still to come in this type, from the average row so far (the disk check at the next chunk)."""
	average = files.bytes / max(1, sum(files.counts.values()))
	bytes_left[0] = int(max(0, expected - written) * average)


# --------------------------------------------------------------------------------------------- engines


@dataclass
class BucketRun:
	"""Facts one bucket engine leaves for the merge and the deferred checks (no names)."""

	index: int
	weight: int
	lines: int = 0
	init_only: int = 0
	balances: Decimal = Decimal(0)
	lines_total: Decimal = Decimal(0)
	precision: int | None = None
	foreign_skipped: int = 0
	rows: int = 0
	payload: dict | None = None
	doctypes: frozenset = frozenset()


@functools.cache
def _bucket_class():
	"""The reader's engine restricted to one bucket (D-B6). Its state is set by `_engine_factory`."""

	class BucketEngine(cache_refresh._READER_CLASS()):
		state = None  # a `_BucketState`

		def get_return_entries(self):
			self.return_entries = frappe._dict(self.state.handover.return_entries)

		def get_exchange_rate_revaluations(self):
			self.err_journals = list(self.state.handover.err_journals)

		def _side_accounts(self):
			return list(self.state.handover.side_accounts)

		def _discover(self, control):
			"""The global discovery restricted to the bucket's routed names; generic types from the bucket's pairs."""
			state = self.state
			whole = state.handover.discovery
			routed = state.routed

			def keep(names):
				return frozenset(name for name in names if name in routed)

			generic = tuple(
				sorted(
					{against for (_, against) in control.pairs if against != self.invoice_type},
					key=lambda against: (against is not None, against or ""),
				)
			)
			discovery = Discovery(
				open=keep(whole.open),
				due_in_window=keep(whole.due_in_window),
				fx=keep(whole.fx),
				multi=keep(whole.multi),
				orphans=keep(whole.orphans),
				returns=keep(whole.returns),
				generic_types=generic,
			)
			self.reader_stats["counts"].update(
				open=len(discovery.open),
				due_in_window=len(discovery.due_in_window),
				fx=len(discovery.fx),
				multi=len(discovery.multi),
				orphans=len(discovery.orphans),
				returns=len(discovery.returns),
				generic_types=len(discovery.generic_types),
			)
			return discovery

		def _read(self, criterion):
			"""A generic read comes from the bucket's line file; every other read is the reader's own, then the class filter.

			A line of a foreign class on an AGAINST read violates the routing proof (`BucketCoupling`); on the other
			reads (probe by voucher number, init-only) a foreign line is normal and is dropped here, as the reader
			itself drops the keys it does not own.
			"""
			state = self.state
			generic, against_type = generic_type_of(criterion)
			if generic:
				query = self._unordered_query().where(criterion)
				fields = tuple(term.alias or term.name for term in query._selects)
				row_type = self._line_classes.setdefault(fields, builtin_reader.line_class(fields))
				with self._timed("read"):
					return [row_type._make(row) for row in state.lines.read((state.index, against_type))]
			lines = super()._read(criterion)
			against = is_against_read(criterion, self.invoice_type)
			kept = []
			foreign = 0
			for line in lines:
				if state.plan.bucket_of_party(line.party) == state.index:
					kept.append(line)
				elif against:
					foreign += 1
				else:
					state.run.foreign_skipped += 1
			if foreign:
				raise BucketCoupling(state.index, foreign)
			return kept

		def _check_control_total(self, control):
			"""Record the bucket's three sums and do not raise: the driver checks them once, over all buckets."""
			run = self.state.run
			run.balances = sum(
				(
					Decimal(str(row.invoiced)) - Decimal(str(row.paid)) - Decimal(str(row.credit_note))
					for row in self.voucher_balance.values()
				),
				Decimal(0),
			)
			run.lines_total = self._lines_total
			run.precision = self.currency_precision
			counts = self.reader_stats["counts"]
			run.lines = counts.get("lines", 0)
			run.init_only = counts.get("init_only_lines", 0)

	return BucketEngine


@dataclass
class _BucketState:
	handover: Handover = field(repr=False)
	index: int
	plan: "BucketPlan" = field(repr=False)
	routed: frozenset = field(repr=False)
	lines: cache_spill.LineFiles
	run: BucketRun


def _run_bucket(state: _BucketState, inputs: tuple, clock, spill: cache_spill.RowSpill, deadline: float):
	"""One bucket engine, its `_assemble`, and its rows into the spill. Returns nothing the engine holds."""
	report, start, end, anchor, company_values = inputs
	handover = state.handover
	control = state.plan.control(state.index)
	holder: dict = {}

	def factory(filters, window_start, window_end):
		engine = _bucket_class()(filters, window_start, window_end)
		engine.state = state
		engine.deadline = deadline
		return engine

	with (
		cache_refresh._capturing_assemble(holder),
		cache_refresh._set_attr(builtin_reader, "ledger_control", lambda *args, **kwargs: control),
		_memory_errors(),
	):
		engine = sources._run_engine(
			factory, sources._engine_filters(handover.company, anchor), handover.side, start, end
		)
		try:
			builtin_reader._check_row_cap(engine)
			with builtin_reader._permission_deadline(deadline):
				result = sources._assemble(engine, report, handover.side, start, end, company_values)
		except (
			AttributeError,
			KeyError,
			TypeError,
		) as exc:  # as `read_obligations`: today's refusal, not an error class
			raise CalendarSourceUnavailable() from exc
	extract = holder["extract"]
	checked = _checked(
		itertools.chain(
			(cache_refresh._row_tuple(row) for row in result["rows"]),
			(cache_refresh._row_tuple(row) for row in result["excluded_rows"]),
			(cache_store.row_tuple(fields) for fields in extract.residue),
		),
		clock,
	)
	state.run.rows = spill.add_rows(checked)
	state.run.payload = cache_refresh._payload(handover.company, handover.side, result, extract)
	state.run.doctypes = frozenset(extract.vouchers | extract.parties)


def _checked(rows, clock, every: int = 2000):
	"""The rows, with a clock check every `every` rows (long spill loops stay inside the view's time)."""
	for count, row in enumerate(rows):
		if count % every == 0:
			clock.check()
		yield row


# ------------------------------------------------------------------------------------------ the merge


def merge_payloads(payloads: list, base_reasons: list) -> dict:
	"""D-B7: the payload of the merged side from the payloads of the buckets (exact sums, mode-free)."""
	first = payloads[0]
	for key in ("currency", "precision", "permission_columns"):
		if any(payload[key] != first[key] for payload in payloads):
			raise ReaderFallback("reader_error", ("payload_merge",))
	merged = dict(first)
	merged["voucher_doctypes"] = sorted(set().union(*(p["voucher_doctypes"] for p in payloads)))
	merged["party_doctypes"] = sorted(set().union(*(p["party_doctypes"] for p in payloads)))
	merged["canonical_total"] = str(
		Decimal(0) + sum((Decimal(p["canonical_total"]) for p in payloads), Decimal(0))
	)
	# Keep the one-pass order for the identity checksum when every bucket has the base reasons.
	if all(p["scope_reasons"] == base_reasons for p in payloads):
		reasons = list(base_reasons)
	else:
		reasons = sorted(set().union(*(p["scope_reasons"] for p in payloads)))
	merged["scope_reasons"] = reasons
	merged["complete_for_company"] = not reasons
	notes = {}
	count = sum(p["notes"].get("invoice_level", {}).get("count", 0) for p in payloads)
	if count:
		notes["invoice_level"] = {"count": count}
	excluded = [
		p["notes"]["currency_residue_excluded"] for p in payloads if "currency_residue_excluded" in p["notes"]
	]
	if excluded:
		notes["currency_residue_excluded"] = {
			"count": sum(item["count"] for item in excluded),
			"amount": str(sum((Decimal(item["amount"]) for item in excluded), Decimal(0))),
		}
	merged["notes"] = notes
	merged["residue_rows"] = sum(p["residue_rows"] for p in payloads)
	merged["window_refusals"] = sum(p["window_refusals"] for p in payloads)
	return merged


def check_control_total(runs: list, control: LedgerControl) -> None:
	"""The one-pass rule, once over all buckets: the keys' balances and the lines read both sum to the ledger."""
	precision = runs[0].precision
	balances = sum((run.balances for run in runs), Decimal(0))
	lines = sum((run.lines_total for run in runs), Decimal(0))
	if not (
		builtin_reader.control_total_matches(balances, control.total, precision)
		and builtin_reader.control_total_matches(lines, control.total, precision)
	):
		raise ReaderFallback("control_total")


# ---------------------------------------------------------------------------------------------- the driver


@dataclass
class Options:
	"""How the buckets are cut. All None: the capacity plan (production). The others are the operator's and the tests'."""

	force_count: int | None = None
	capacity_lines: int | None = None
	partition: Callable | None = None
	tie_seed: int | None = None
	floor_bytes: int | None = None
	limit_bytes: int | None = None
	check_memory: bool = True
	peak_gap: int | None = None
	db: object = None


# The night oracle of a bucket build samples at most this many components (merged ones first), plus one per bucket.
ORACLE_COMPONENT_SAMPLE = 20


@dataclass(frozen=True)
class SampleComponent:
	"""A component the oracle may compare: its exact party strings (never logged), its full-history ledger line count and bucket."""

	weight: int
	bucket: int
	classes: int
	parties: tuple = field(repr=False)


@dataclass(frozen=True)
class SamplePlan:
	components: tuple = field(repr=False)
	parties_total: int
	components_total: int


@dataclass
class BucketedSide:
	"""The merged side: the open row spill (the caller closes it), the payload, the doctypes and the numbers."""

	spill: cache_spill.RowSpill
	payload: dict = field(repr=False)
	doctypes: frozenset = field(repr=False)
	stats: dict
	runs: list = field(repr=False, default_factory=list)
	sample: SamplePlan | None = None


def build_buckets(handover: Handover, clock, options: Options | None = None, *, hits=None) -> BucketedSide:
	"""The whole bucket build after the hand-over, in the caller's view. See the module docstring for the order."""
	options = options or Options()
	db = options.db or frappe.db
	floor = cache_refresh.FREE_DISK_FLOOR_BYTES if options.floor_bytes is None else options.floor_bytes
	if options.peak_gap is not None and options.peak_gap > PEAK_GAP_BYTES:
		raise BucketNotBuildable("peak_unmeasured")
	check = clock.check
	deadline = clock.started + clock.cap_s
	files = cache_spill.LineFiles(floor)
	spill = None
	try:
		check()
		schema = read_schema(handover.side)
		budget = DriverBudget()
		with contextlib.closing(cache_spill.LineFiles(floor)) as party_files:
			pre = prepass(
				handover, schema, db=db, check=check, floor=floor, budget=budget, party_files=party_files
			)
			# P0' includes the planner's transient and the sample reservation.
			p0 = _vm_peak() + planning_transient(pre) + SAMPLE_MAX_BYTES
			limit = options.limit_bytes if options.limit_bytes is not None else _address_limit()
			plan = _plan(pre, options, p0, limit, budget)
			if plan.count * len(handover.discovery.generic_types) > cache_spill.MAX_LINE_FILES:
				raise ReaderFallback("too_many_lines", ("bucket_files",))
			sample, sample_stats = sample_plan(handover, pre, plan, party_files, check=check, budget=budget)
			party_bytes = party_files.bytes
		check()
		phase_g(handover, pre, plan, files, db, check)
		spill = cache_spill.RowSpill(handover.side, floor)
		runs = _run_buckets(handover, pre, plan, clock, files, spill, p0, limit, options, deadline)
		check()
		check_control_total(runs, handover.control)
		done = _finish(
			handover, hits, runs, spill, pre, files, plan, {**sample_stats, **_budget_stats(budget)}
		)
		done.stats["spill_bytes"] += party_bytes
		done.sample = sample
		return done
	except BaseException as exc:
		if isinstance(exc, MemoryError):
			snapshot.release_failed_read(exc, skip=1)
		if spill is not None:
			spill.close()
		raise
	finally:
		files.close()


def _budget_stats(budget: DriverBudget) -> dict:
	return {"driver_peak_mib": budget.peak_mib, "driver_peak_phase": budget.phase or ""}


def _choose_components(pre: Prepass, plan: BucketPlan, anchor: date) -> list:
	"""The component roots the night oracle may compare, on arrays (D-R2-9): merged ones first, then seeded random ones.

	At most `ORACLE_COMPONENT_SAMPLE` components, and at least one per bucket. The seed is the anchor date, so a
	re-run picks the same ones. O(sample) memory: a heap of the largest merged roots, seeded draws of class ids (a
	non-root is rejected), one pass for the buckets that have none.
	"""
	rng = random.Random(anchor.isoformat())
	merged = heapq.nlargest(
		ORACLE_COMPONENT_SAMPLE, ((comp.weight, -comp.root) for comp in pre.components() if comp.size > 1)
	)
	chosen = [-negative for _, negative in merged]
	taken = set(chosen)
	need = min(ORACLE_COMPONENT_SAMPLE - len(chosen), pre.stats["components"] - len(chosen))
	attempts = 0
	while need > 0 and attempts < 50 * need + 1000:
		attempts += 1
		cid = rng.randrange(pre.class_count)
		if pre.root[cid] == cid and cid not in taken:
			chosen.append(cid)
			taken.add(cid)
			need -= 1
	if need > 0:  # roots are sparse among the classes: take the first ones in root order
		for comp in pre.components():
			if comp.root not in taken:
				chosen.append(comp.root)
				taken.add(comp.root)
				need -= 1
				if need <= 0:
					break
	covered = {plan.bucket_of_class[root] for root in chosen}
	if len(covered) < plan.count:
		for comp in pre.components():
			bucket = plan.bucket_of_class[comp.root]
			if bucket not in covered:
				chosen.append(comp.root)
				covered.add(bucket)
				if len(covered) == plan.count:
					break
	return sorted(chosen, key=lambda root: (plan.bucket_of_class[root], root))


def sample_plan(
	handover: Handover,
	pre: Prepass,
	plan: BucketPlan,
	party_files: cache_spill.LineFiles,
	*,
	check=None,
	budget: DriverBudget | None = None,
) -> tuple[SamplePlan | None, dict]:
	"""Take exact party strings from P1's file. Drop any component above its equal share of the sample budget."""
	check = check or (lambda: None)
	started = time.monotonic()
	check()
	chosen = _choose_components(pre, plan, handover.anchor)
	strings = {root: [] for root in chosen}
	used = dict.fromkeys(chosen, 0)
	dropped: set = set()
	if chosen:
		share = SAMPLE_MAX_BYTES // len(chosen)
		for index, (cid, party) in enumerate(party_files.read("parties"), 1):
			if index % CLOCK_EVERY_ROWS == 0:
				check()
			root = pre.root[cid]
			if root not in used or root in dropped:
				continue
			used[root] += ((sys.getsizeof(party) + 7) & ~7) + LIST_ITEM_BYTES
			if used[root] > share:
				dropped.add(root)
				strings[root].clear()
				used[root] = 0
			else:
				strings[root].append(party)
	if budget is not None:
		budget.note("sample", budget.held() + sum(used.values()) + STREAM_ALLOWANCE)
	# Count all P1 lines, including settled invoice lines outside the build window.
	counts = dict.fromkeys((root for root in chosen if strings[root]), 0)
	if counts:
		for index, (cid, count) in enumerate(zip(pre.pair_cid, pre.pair_count, strict=True), 1):
			if index % CLOCK_EVERY_ROWS == 0:
				check()
			root = pre.root[cid]
			if root in counts:
				counts[root] += count
	components = tuple(
		SampleComponent(count, plan.bucket_of_class[root], pre.comp_size[root], tuple(sorted(strings[root])))
		for root, count in counts.items()
	)
	stats = {
		"sample_outcome": ("components_dropped" if dropped else "ok") if components else "empty",
		"components_dropped": len(dropped),
		"sample_ms": int((time.monotonic() - started) * 1000),
	}
	# P1's party count includes empty strings and excludes NULL. The oracle compares only named parties.
	return (SamplePlan(components, pre.party_count, pre.stats["components"]) if components else None), stats


def _plan(
	pre: Prepass, options: Options, p0: int, limit: int | None, budget: DriverBudget | None = None
) -> BucketPlan:
	"""The plan. A side with no ledger line has no component: one empty bucket still runs (the one pass publishes an empty generation)."""
	if options.partition is not None:
		bucket_of_root = _roots_to_array(pre, options.partition(pre))
	elif options.force_count is not None:
		bucket_of_root = plan_balanced(pre, options.force_count, options.tie_seed, budget)
	else:
		capacity = options.capacity_lines
		if capacity is None:
			if limit is None:
				raise ReaderFallback("reader_error", ("no_address_limit",))
			capacity = bucket_lines(limit, p0)
		bucket_of_root = plan_capacity(pre, capacity, options.tie_seed, budget)
	if budget is not None:
		buckets = max((item for item in bucket_of_root if item != NOCLASS), default=0) + 1
		# the sorted list is freed: the plan arrays plus the sample reservation (D-R2-10)
		budget.check("planning", _plan_array_bytes(pre, buckets) + SAMPLE_MAX_BYTES)
	plan = _bucket_plan(pre, bucket_of_root)
	if budget is not None:  # the plan's arrays stay alive through sampling and the buckets
		for name in ("bucket_of_class", "weights", "pairs", "name_index", "name_offset"):
			budget.hold("plan_" + name, getattr(plan, name))
	return plan


def _run_buckets(handover, pre, plan, clock, files, spill, p0, limit, options, deadline) -> list:
	inputs = handover.memo.inputs
	if inputs is None:
		raise ReaderFallback("reader_error", ("no_inputs",))
	runs, past = [], []
	with handover.memo.installed():
		for index in range(plan.count):
			weight = plan.weight(index)
			if index and options.check_memory and limit is not None:
				memory_guard(_vm_peak(), p0, limit, past)
			clock.check()
			run = BucketRun(index, weight)
			state = _BucketState(
				handover=handover,
				index=index,
				plan=plan,
				routed=plan.routed_names(index),
				lines=files,
				run=run,
			)
			_run_bucket(state, inputs, clock, spill, deadline)
			if (
				spill.rows > MAX_GENERATION_ROWS
			):  # a side that will pass the limit stops at once, not after every bucket
				raise ReaderFallback("too_many_lines", ("generation_rows",))
			runs.append(run)
			past.append(weight)
			del state
			_release_memory()
	return runs


def _finish(handover, hits, runs, spill, pre, files, plan, extra: dict | None = None) -> BucketedSide:
	"""The source contract once on the merged side, the payload merge and the numbers."""
	if spill.rows > MAX_GENERATION_ROWS:
		raise ReaderFallback("too_many_lines", ("generation_rows",))
	payload = merge_payloads([run.payload for run in runs], sources.incomplete_scope_reasons())
	if hits is not None:
		merged = {"currency": payload["currency"], "precision": payload["precision"]}
		profile = cache_refresh.source_profile()
		cache_refresh.snapshot.require_defaults_cache_hit(hits, {handover.side: merged}, profile)
		cache_refresh.snapshot.check_source_contract(
			hits, {handover.side: merged}, None, merged["currency"], merged["precision"], profile
		)
	doctypes = frozenset().union(*(run.doctypes for run in runs))
	stats = {
		"bucket_count": plan.count,
		"bucket_merges": pre.merges,
		"max_bucket_mb": max(predicted_bytes(run.weight) for run in runs) // MIB,
		"spill_bytes": spill.bytes + files.bytes,
		"rows": spill.rows,
		"lines": sum(run.lines + run.init_only for run in runs),
		**pre.stats,
		**(extra or {}),
	}
	return BucketedSide(spill, payload, doctypes, stats, runs)
