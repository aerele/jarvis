"""Fakes of the bucket pre-pass (B5-R2): a `Prepass` built from weights, and a cursor-level fake of the P1 statement.

Shared by the unit tests (`test_payment_calendar_cache_buckets_core`, `..._r2`) and by the measurement harness
`measure_m3_r2.py`. Nothing here touches the database.
"""

import itertools
from array import array
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from jarvis.payment_calendar import refresh_reader
from jarvis.payment_calendar.builtin_reader import LedgerControl


def fake_prepass(weights, *, sizes=None, pair_types=None, routed=()) -> "refresh_reader.Prepass":
	"""A `Prepass` of `len(weights)` classes, each its own component of the given weight (no party map entries)."""
	count = len(weights)
	pair_types = pair_types or [("Payment Entry", None)]
	pair_cid, pair_id, pair_count = array("I"), array("H"), array("I")
	pairs: dict = {}
	for cid, weight in enumerate(weights):
		if weight:
			pair_cid.append(cid)
			pair_id.append(0)
			pair_count.append(weight)
			pairs[pair_types[0]] = pairs.get(pair_types[0], 0) + weight
	names = [name for name, _ in routed]
	routed_class = array("I", [refresh_reader.NOCLASS]) * len(names)
	for at, (_, cid) in enumerate(routed):
		routed_class[at] = cid
	empty = refresh_reader.PartyMap(b"\0" * 16, array("Q"), array("Q"))
	return refresh_reader.Prepass(
		schema=refresh_reader.Schema(party_length=140, name_length=140, collation="utf8mb4_unicode_ci"),
		party_map=empty,
		party_count=count,
		class_count=count,
		root=array("I", range(count)),
		weight=array("Q", weights),
		comp_size=array("I", sizes or [1] * count),
		pair_cid=pair_cid,
		pair_id=pair_id,
		pair_count=pair_count,
		pair_types=pair_types,
		p1_pairs=pairs,
		p1_total=Decimal(0),
		names=names,
		routed_class=routed_class,
		stats={"components": count, "classes": count, "parties": count},
	)


def bins_of(pre, bucket_of_root) -> list:
	"""The bins as lists of roots (ascending), from a `bucket_of_root` array."""
	bins: dict = {}
	for comp in pre.components():
		bins.setdefault(bucket_of_root[comp.root], []).append(comp.root)
	return [bins[key] for key in sorted(bins)]


# ------------------------------------------------------------------------------------- P1 at the statement seam

PAIR_SETS = {
	3: (
		("Sales Invoice", "Sales Invoice", 5),
		("Payment Entry", "Sales Invoice", 4),
		("Payment Entry", None, 2),
	),
}


def pair_list(pairs: int) -> tuple:
	"""`pairs` distinct (voucher type, against type, count) triples: the first three are the real ones."""
	if pairs in PAIR_SETS:
		return PAIR_SETS[pairs]
	base = PAIR_SETS[3]
	extra = tuple(("Journal Entry", f"Other Type {n}", 1 + n % 3) for n in range(pairs - 3))
	return (*base, *extra)[:pairs]


def fresh_str(text: str) -> str:
	"""A new `str` object with the same text (a driver gives a new object per row)."""
	return (text + " ")[:-1]


def fresh_bytes(raw: bytes) -> bytes:
	return (raw + b"x")[:-1]


def party_name(n: int, length: int) -> str:
	return f"Customer {n:08d} variant {0:03d} Ltd".ljust(length, "x")[:length]


def p1_rows(parties: int, classes: int, length: int, pairs: int = 3):
	"""The rows of P1 in `(class key, party bytes)` order by construction; every string and bytes made at call time."""
	per = max(1, parties // classes)
	triples = pair_list(pairs)
	made = 0
	for c in range(classes):
		for v in range(per):
			if made >= parties:
				return
			made += 1
			party = f"Customer {c:08d} variant {v:03d} Ltd".ljust(length, "x")[:length]
			cls = f"c{c:08d}".encode().ljust(2 * length, b"\0")
			for vt, at, count in triples:
				yield (
					party,
					bytes(cls),
					fresh_str(vt),
					None if at is None else fresh_str(at),
					"12.50",
					count,
				)


def p1_control(parties: int, classes: int, length: int, pairs: int = 3) -> LedgerControl:
	per = max(1, parties // classes)
	rows = {}
	made = 0
	for _ in range(classes):
		for _ in range(per):
			if made >= parties:
				break
			made += 1
			for vt, at, count in pair_list(pairs):
				rows[(vt, at)] = rows.get((vt, at), 0) + count
	return LedgerControl(Decimal("12.50") * parties * len(pair_list(pairs)), rows)


def handover_for(control, *, discovery=None, return_entries=None, invoice_type="Sales Invoice"):
	"""A hand-over stand-in for the statements that need only the predicate inputs and the control."""
	empty = frozenset()
	return SimpleNamespace(
		company="Acme Ltd",
		side="Receivable",
		side_accounts=["Debtors - A"],
		anchor=date(2026, 12, 1),
		invoice_type=invoice_type,
		control=control,
		discovery=discovery
		or SimpleNamespace(
			open=empty,
			due_in_window=empty,
			fx=empty,
			multi=empty,
			orphans=empty,
			returns=empty,
			generic_types=(),
		),
		return_entries=return_entries or {},
	)


# ----------------------------------------------------------------------------------- a fake at the cursor level


class FakeCursor:
	"""`execute` / `fetchmany` / `_result`: the surface `refresh_reader.stream` uses, so the REAL stream helper runs."""

	def __init__(self, source):
		self.source = source
		self._result = None
		self._rows = iter(())

	def execute(self, query, values=None):
		self._rows = iter(self.source(query, values))
		self._result = object()

	def fetchmany(self, size):
		return list(itertools.islice(self._rows, size))


class FakeDB:
	"""A database object for `stream(db, ...)`: `source(query, values)` returns the rows of that statement."""

	class OperationalError(Exception):
		pass

	def __init__(self, source):
		self._cursor = FakeCursor(source)

	@contextmanager
	def unbuffered_cursor(self):
		yield self._cursor


class Synthetic:
	"""The rows of every statement of the pre-pass for one measured shape (P parties, I invoice names, C classes ...).

	Every `str` and `bytes` a statement returns is made at call time. Party q is in class `q // (P / C)`; name n is
	paid by party `n % P` (and, for every 16th name, by the next party too: a coupling); U3' candidates are the first
	`share` of the names. Padded keys have their real length (2 x the column length).
	"""

	def __init__(self, parties, invoices, classes, length, share, invoice_length, pairs=3):
		self.P, self.I, self.C, self.L = parties, invoices, classes, length
		self.share, self.IL, self.pairs = share, invoice_length, pairs
		self.per = max(1, parties // classes)
		self.candidates = int(invoices * share)

	# names and keys
	def party(self, q: int) -> str:
		return f"Customer {q // self.per:08d} variant {q % self.per:03d} Ltd".ljust(self.L, "x")[: self.L]

	def invoice(self, n: int) -> str:
		return f"ACC-SINV-2026-{n:07d}".ljust(self.IL, "x")[: self.IL]

	def number(self, name: str) -> int:
		return int(name[4:].rstrip("x")) if name.startswith("RET-") else int(name[14:21])

	def key(self, n: int) -> bytes:
		return f"nk{n:09d}".encode().ljust(2 * self.IL, b"\0")

	def return_name(self, n: int) -> str:
		return f"RET-{n}"

	# the sets of the discovery: independent objects, partly overlapping
	def discovery(self):
		names = range(self.I)
		sets = {
			"open": frozenset(self.invoice(n) for n in names if n % 10 < 5),
			"due_in_window": frozenset(self.invoice(n) for n in names if 3 <= n % 10 <= 6),
			"fx": frozenset(self.invoice(n) for n in names if n % 97 == 0),
			"multi": frozenset(self.invoice(n) for n in names if n % 16 == 0),
			"orphans": frozenset(self.invoice(n) for n in names if n % 10 >= 7),
			"returns": frozenset(self.invoice(n) for n in names if n % 50 == 0),
		}
		return SimpleNamespace(**sets, generic_types=())

	def return_entries(self):
		return {self.return_name(n): self.invoice(n) for n in range(0, self.I, 50)}

	# the statements
	def source(self, query, values):
		text = str(query)
		chunk = [
			value
			for value in (values or {}).values()
			if isinstance(value, str) and value[:4] in ("ACC-", "RET-")
		]
		if text.startswith("SELECT MIN(party), MIN(WEIGHT_STRING"):
			return p1_rows(self.P, self.C, self.L, self.pairs)
		if "HAVING COUNT(DISTINCT party)" in text:
			return self.step_one()
		if "MIN(party), COUNT(*), COUNT(*) OVER ()" in text:
			return self.against(chunk)
		if "MIN(party), COUNT(*) OVER ()" in text:
			return self.step_three(chunk)
		raise AssertionError(text[:80])

	def step_one(self):
		window = self.candidates
		return ((self.key(n), self.invoice(n), 0, window) for n in range(window))

	def step_three(self, chunk):
		rows = [(self.key(self.number(name)), self.party(self.number(name) % self.P)) for name in chunk]
		rows += [
			(self.key(self.number(name)), self.party((self.number(name) + 1) % self.P)) for name in chunk
		]
		return [(*row, len(rows)) for row in rows]

	def against(self, chunk):
		rows = []
		for name in chunk:
			n = self.number(name)
			rows.append((self.key(n), self.party(n % self.P), 3))
			if n % 16 == 0:
				rows.append((self.key(n), self.party((n + 1) % self.P), 1))
		return [(*row, len(rows)) for row in rows]

	# the buffered statements (patched at their functions)
	def name_keys(self, schema, chunk):
		return [(name, self.key(self.number(name))) for name in chunk]

	def population(self, handover, schema, names, check):
		return {
			refresh_reader._short(self.key(self.number(name))) for name in names if self.number(name) % 2 == 0
		}

	def schedule(self, handover, chunk):
		return [(name, 2) for name in chunk if self.number(name) % 3 == 0 and not name.startswith("RET-")]

	def patches(self):
		from unittest.mock import patch

		return (
			patch.object(refresh_reader, "_fetch_name_keys", self.name_keys),
			patch.object(refresh_reader, "_population", self.population),
			patch.object(refresh_reader, "_fetch_schedule", self.schedule),
		)


def prepass_of(classes, *, weights=None, party_files=None):
	"""A real `Prepass` of small classes (lists of exact party strings) and a fake DB.

	P1 runs for real over rows in `(class key, party bytes)` order; U3' finds no candidate; there is no discovery.
	Returns `(handover, pre, db)`. `weights` maps each exact party string to its line count.
	"""
	rows = []
	for index, parties in enumerate(classes):
		for party in sorted(parties, key=lambda each: b"" if each is None else each.encode()):
			cls = None if party is None else f"c{index:04d}".encode()  # a party-less line has no class key
			rows.append((party, cls, "Payment Entry", None, "1.00", (weights or {}).get(party, 1)))
	rows.sort(key=lambda row: (row[1] is not None, row[1] or b""))  # NULL sorts first
	total = sum(row[5] for row in rows)
	pairs = {("Payment Entry", None): total} if rows else {}
	control = LedgerControl(Decimal("1.00") * len(rows), pairs)
	handover = handover_for(control)

	def source(query, values):
		text = str(query)
		if text.startswith("SELECT MIN(party), MIN(WEIGHT_STRING"):
			return rows
		return []  # U3' step 1: no candidate

	db = FakeDB(source)
	schema = refresh_reader.Schema(
		party_length=140, name_length=140, collation="utf8mb4_unicode_ci", max_sort_length=1024
	)
	pre = refresh_reader.prepass(
		handover, schema, db=db, check=lambda: None, floor=0, party_files=party_files
	)
	return handover, pre, db
