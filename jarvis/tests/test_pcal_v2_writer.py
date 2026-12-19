"""R1a-AC60: the writer of the open-item index (design I-1, S-7, A5; plan T7, BN-18).

`apply` never commits: the caller owns the transaction (`test_apply_never_commits`). The helper `_apply`
plays the caller and commits; every committed row carries the `_JPC2_` company prefix and is deleted in
`tearDownClass`.
"""

import hashlib
import random
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe

from jarvis.payment_calendar.open_index import state, writer
from jarvis.payment_calendar.open_index.constants import (
	DEADLOCK_RETRIES,
	DOCTYPE_OPEN_DAY,
	DOCTYPE_OPEN_ITEM,
	DOCTYPE_OUTLIER,
	DOCTYPE_STATE,
	UNDATED,
)
from jarvis.payment_calendar.open_index.lock import LockLost, writer_lock
from jarvis.payment_calendar.open_index.voucher_build import BuildResult

PREFIX = "_JPC2_"
ITEM_TABLE = f"tab{DOCTYPE_OPEN_ITEM}"
DAY_TABLE = f"tab{DOCTYPE_OPEN_DAY}"
OUTLIER_TABLE = f"tab{DOCTYPE_OUTLIER}"
STATE_TABLE = f"tab{DOCTYPE_STATE}"
BUILD = 7_000_000_000_000_001
OTHER_BUILD = 7_000_000_000_000_002
DAY = date(2026, 12, 5)
SI, PI, PE, JE = "Sales Invoice", "Purchase Invoice", "Payment Entry", "Journal Entry"


def _company() -> str:
	return f"{PREFIX}{uuid4().hex[:12]}"


def _seeded(build_version: int = BUILD, building_version: int = 0, index_rows: int = 0) -> str:
	"""A committed Index State row (the lock's own connection fences on it)."""
	company = _company()
	with patch.object(state, "company_exists", return_value=True):  # a made-up company
		state.create(company)
	frappe.db.sql(
		f"UPDATE `{STATE_TABLE}` SET build_version = %s, building_version = %s, index_rows = %s WHERE name = %s",
		(build_version, building_version, index_rows, company),
	)
	frappe.db.commit()
	return company


def _sha1(*parts) -> str:
	return hashlib.sha1("\0".join(str(part) for part in parts).encode()).hexdigest()


def _item(company, build_version, voucher_type, voucher_no, **over) -> dict:
	"""A row in the shape `voucher_build._item` returns."""
	row = {
		"company": company,
		"build_version": build_version,
		"side": "Payable" if voucher_type == PI else "Receivable",
		"voucher_type": voucher_type,
		"voucher_no": voucher_no,
		"account": "Debtors",
		"party_type": "Customer",
		"party": "Cust",
		"term_idx": 1,
		"due_date": DAY,
		"posting_date": DAY - timedelta(days=30),
		"kind": "term",
		"adjustment_kind": None,
		"amount_company": Decimal("100"),
		"open_company": Decimal("100"),
		"open_account": Decimal("100"),
		"account_currency": "INR",
		"amount_account": Decimal("100"),
		"is_opening": 0,
		"return_against": None,
	}
	row.update(over)
	row["name"] = _sha1(
		company,
		build_version,
		voucher_type,
		voucher_no,
		row["account"],
		row["party_type"],
		row["party"],
		row["term_idx"],
		row["kind"],
		row["adjustment_kind"] or "",
	)
	row["row_hash"] = _sha1(row["side"], row["due_date"], row["posting_date"], row["open_company"])
	return row


def _outlier(company, build_version, side, invoice, term_idx=1) -> dict:
	return {
		"name": _sha1(company, build_version, side, invoice, term_idx),
		"company": company,
		"build_version": build_version,
		"side": side,
		"invoice": invoice,
		"term_idx": term_idx,
		"due_date": DAY + timedelta(days=900),
		"posting_date": DAY,
	}


def _result(items=(), keys=None, outliers=(), outlier_keys=()) -> BuildResult:
	if keys is None:
		keys = {(row["voucher_type"], row["voucher_no"]) for row in items}
	return BuildResult(
		voucher_keys=tuple(sorted(keys)),
		items=tuple(items),
		outlier_keys=tuple(sorted(outlier_keys)),
		outliers=tuple(outliers),
		breaches=(),
		window_unknown=(),
	)


def _put(table: str, rows: list[dict], fields: list[str]) -> None:
	"""Rows of other companies or builds, written straight in the test's transaction."""
	stamp = frappe.utils.now_datetime()
	values = [(*(row[f] for f in fields), stamp, stamp, "Administrator", "Administrator") for row in rows]
	frappe.db.bulk_insert(
		table[3:], [*fields, "creation", "modified", "modified_by", "owner"], values, chunk_size=1000
	)


ITEM_FIELDS = [
	"name",
	"company",
	"build_version",
	"side",
	"voucher_type",
	"voucher_no",
	"account",
	"party_type",
	"party",
	"term_idx",
	"due_date",
	"posting_date",
	"kind",
	"amount_company",
	"open_company",
	"open_account",
	"account_currency",
	"amount_account",
	"is_opening",
]


def _expected_days(company, build_version, items) -> dict:
	"""I-1 written out on its own, from the item dicts: {(side, basis, day, kind): (open, items, vouchers)}."""
	sums = defaultdict(lambda: [Decimal(0), 0, set()])
	for row in items:
		if row["company"] != company or row["build_version"] != build_version or row["kind"] == "breach":
			continue
		keys = []
		if row["kind"] == "adjustment":
			keys.append((row["side"], "due", UNDATED, "adjustment"))
		else:
			keys.append((row["side"], "due", row["due_date"] or UNDATED, row["kind"]))
		if row["voucher_type"] in (SI, PI) and row["kind"] == "term" and not row["is_opening"]:
			keys.append((row["side"], "posting", row["posting_date"], "term"))
		for key in keys:
			entry = sums[key]
			entry[0] += row["open_company"]
			entry[1] += 1
			entry[2].add((row["voucher_type"], row["voucher_no"]))
	return {key: (open_, count, len(vouchers)) for key, (open_, count, vouchers) in sums.items()}


def _actual_days(company, build_version) -> dict:
	rows = frappe.db.sql(
		f"SELECT side, date_basis, day, kind, CAST(open_company AS CHAR), item_count, voucher_count "
		f"FROM `{DAY_TABLE}` WHERE company = %s AND build_version = %s",
		(company, build_version),
	)
	return {(r[0], r[1], r[2], r[3]): (Decimal(r[4]), r[5], r[6]) for r in rows}


def _item_names(company, build_version) -> set:
	rows = frappe.db.sql(
		f"SELECT name FROM `{ITEM_TABLE}` WHERE company = %s AND build_version = %s", (company, build_version)
	)
	return {r[0] for r in rows}


def _apply(company, result, build_version=BUILD):
	"""One writer pass as a caller makes it: lock, `begin_write`, `apply`, then the CALLER's commit.

	The commit also frees the state row, so the next pass can take a new grant. The rows are prefixed and
	deleted in `tearDownClass`."""
	with writer_lock(company) as lock:
		state.begin_write(lock)
		stats = writer.apply(lock, company, build_version, result)
		frappe.db.commit()
		return stats


class WriterCase(TestCase):
	@classmethod
	def tearDownClass(cls):
		frappe.db.rollback()
		for table in (ITEM_TABLE, DAY_TABLE, OUTLIER_TABLE):
			frappe.db.sql(f"DELETE FROM `{table}` WHERE company LIKE %s", (f"{PREFIX}%",))
		frappe.db.sql(f"DELETE FROM `{STATE_TABLE}` WHERE name LIKE %s", (f"{PREFIX}%",))
		frappe.db.commit()

	def tearDown(self):
		frappe.db.rollback()

	def assertDaysMatch(self, company, items, build_version=BUILD):
		self.assertEqual(_actual_days(company, build_version), _expected_days(company, build_version, items))

	# --- Open Day = GROUP BY of Open Item ------------------------------------------------------------

	def test_open_day_equals_group_by_open_item(self):
		for seed in (1, 2, 3):
			with self.subTest(seed=seed):
				company = _seeded()
				rng = random.Random(seed)
				first = self._random_items(rng, company, "A", 40)
				_apply(company, _result(first))
				self.assertDaysMatch(company, first)
				# second pass: some vouchers change, some vanish (no new rows), some are new
				keys = {(r["voucher_type"], r["voucher_no"]) for r in first}
				changed = self._random_items(rng, company, "A", 20)
				touched = keys | {(r["voucher_type"], r["voucher_no"]) for r in changed}
				_apply(company, _result(changed, keys=touched))
				self.assertDaysMatch(company, changed)  # vouchers with no new row are gone
				frappe.db.rollback()

	def _random_items(self, rng, company, tag, count) -> list:
		items, seen = [], set()
		for number in range(count):
			voucher_type = rng.choice([SI, PI, PE, JE])
			voucher_no = f"{tag}-{rng.randint(1, 15)}-{voucher_type[:2]}"
			side = rng.choice(["Receivable", "Payable"])
			kind = "term" if voucher_type in (SI, PI) else rng.choice(["due", "adjustment"])
			if voucher_type in (SI, PI):
				side = "Payable" if voucher_type == PI else "Receivable"
			row = _item(
				company,
				BUILD,
				voucher_type,
				voucher_no,
				side=side,
				kind=kind,
				term_idx=rng.randint(1, 3) if kind == "term" else 0,
				due_date=rng.choice([None, DAY, DAY + timedelta(days=rng.randint(1, 5))]),
				posting_date=DAY - timedelta(days=rng.randint(0, 4)),
				open_company=Decimal(rng.randint(-50, 500)) / Decimal(4),
				is_opening=int(voucher_type in (SI, PI) and rng.random() < 0.2),
				adjustment_kind="other" if kind == "adjustment" else None,
				party=f"P{rng.randint(1, 3)}",
			)
			if row["name"] not in seen:
				seen.add(row["name"])
				items.append(row)
		return items

	def test_posting_basis_excludes_opening(self):
		company = _seeded()
		items = [
			_item(company, BUILD, SI, "SI-1", is_opening=1),
			_item(company, BUILD, SI, "SI-2", is_opening=0),
			_item(company, BUILD, PE, "PE-1", kind="due", term_idx=0),
		]
		_apply(company, _result(items))
		days = _actual_days(company, BUILD)
		posting = {k: v for k, v in days.items() if k[1] == "posting"}
		post_day = DAY - timedelta(days=30)
		self.assertEqual(posting, {("Receivable", "posting", post_day, "term"): (Decimal(100), 1, 1)})
		# the opening invoice still counts on the due basis
		self.assertEqual(days[("Receivable", "due", DAY, "term")], (Decimal(200), 2, 2))
		self.assertEqual(days[("Receivable", "due", DAY, "due")], (Decimal(100), 1, 1))

	def test_undated_and_adjustments_sentinel(self):
		company = _seeded()
		items = [
			_item(company, BUILD, SI, "SI-1", due_date=None),
			_item(company, BUILD, PE, "PE-1", kind="adjustment", adjustment_kind="advance", term_idx=0),
			_item(
				company,
				BUILD,
				PE,
				"PE-2",
				kind="adjustment",
				adjustment_kind="advance",
				term_idx=0,
				due_date=None,
				open_company=Decimal("-30"),
			),
		]
		_apply(company, _result(items))
		days = _actual_days(company, BUILD)
		self.assertEqual(days[("Receivable", "due", UNDATED, "term")], (Decimal(100), 1, 1))
		self.assertEqual(days[("Receivable", "due", UNDATED, "adjustment")], (Decimal(70), 2, 2))
		self.assertNotIn(("Receivable", "due", DAY, "adjustment"), days)
		self.assertDaysMatch(company, items)

	def test_breach_not_summed(self):
		company = _seeded()
		breach = _item(
			company, BUILD, SI, "SI-B", kind="breach", term_idx=0, due_date=None, open_company=Decimal(0)
		)
		good = _item(company, BUILD, SI, "SI-G")
		_apply(company, _result([breach, good]))
		kinds = {key[3] for key in _actual_days(company, BUILD)}
		self.assertEqual(kinds, {"term"})
		self.assertEqual(
			frappe.db.sql(
				f"SELECT COUNT(*) FROM `{ITEM_TABLE}` WHERE company = %s AND kind = 'breach'", (company,)
			)[0][0],
			1,
			"the breach row itself stays in Open Item",
		)
		self.assertDaysMatch(company, [breach, good])

	def test_emptied_key_deleted(self):
		company = _seeded()
		item = _item(company, BUILD, SI, "SI-1")
		_apply(company, _result([item]))
		self.assertEqual(len(_actual_days(company, BUILD)), 2)  # due + posting
		_apply(company, _result([], keys={(SI, "SI-1")}))
		self.assertEqual(_actual_days(company, BUILD), {})
		self.assertEqual(_item_names(company, BUILD), set())

	def test_moved_row_empties_old_key(self):
		company = _seeded()
		_apply(company, _result([_item(company, BUILD, SI, "SI-1", due_date=DAY)]))
		moved = _item(company, BUILD, SI, "SI-1", due_date=DAY + timedelta(days=9))
		_apply(company, _result([moved]))
		self.assertNotIn(("Receivable", "due", DAY, "term"), _actual_days(company, BUILD))
		self.assertDaysMatch(company, [moved])

	# --- BN-18: every voucher key and outlier key is replaced ---------------------------------------

	def test_voucher_without_new_rows_loses_old_rows(self):
		company = _seeded()
		keep = _item(company, BUILD, SI, "SI-KEEP")
		drop = _item(company, BUILD, SI, "SI-DROP")
		_apply(company, _result([keep, drop]))
		_apply(company, _result([], keys={(SI, "SI-DROP")}))
		self.assertEqual(_item_names(company, BUILD), {keep["name"]})
		self.assertDaysMatch(company, [keep])

	def test_outlier_rows_replaced_for_every_outlier_key(self):
		company = _seeded()
		first = [
			_outlier(company, BUILD, "Receivable", "SI-1"),
			_outlier(company, BUILD, "Receivable", "SI-2"),
		]
		_apply(
			company,
			_result(
				[],
				keys={(SI, "SI-1"), (SI, "SI-2")},
				outliers=first,
				outlier_keys=[(SI, "SI-1"), (SI, "SI-2")],
			),
		)
		self.assertEqual(self._outlier_names(company, BUILD), {r["name"] for r in first})
		# SI-1 has no outlier any more (not returned), SI-2 stays outlier with a new term
		second = [_outlier(company, BUILD, "Receivable", "SI-2", term_idx=2)]
		_apply(
			company,
			_result(
				[],
				keys={(SI, "SI-1"), (SI, "SI-2")},
				outliers=second,
				outlier_keys=[(SI, "SI-1"), (SI, "SI-2")],
			),
		)
		self.assertEqual(self._outlier_names(company, BUILD), {second[0]["name"]})

	def test_side_without_window_keeps_its_outlier_rows(self):
		company = _seeded()
		old = _outlier(company, BUILD, "Payable", "PI-1")
		_apply(company, _result([], keys={(PI, "PI-1")}, outliers=[old], outlier_keys=[(PI, "PI-1")]))
		# a later build for a side with no window: PI-1 is a voucher key, not an outlier key
		_apply(company, _result([_item(company, BUILD, PI, "PI-1")]))
		self.assertEqual(self._outlier_names(company, BUILD), {old["name"]})

	def _outlier_names(self, company, build_version) -> set:
		rows = frappe.db.sql(
			f"SELECT name FROM `{OUTLIER_TABLE}` WHERE company = %s AND build_version = %s",
			(company, build_version),
		)
		return {r[0] for r in rows}

	# --- idempotence -----------------------------------------------------------------------------------

	def test_reapply_idempotent(self):
		company = _seeded()
		items = self._random_items(random.Random(9), company, "R", 30)
		result = _result(
			items, outliers=[_outlier(company, BUILD, "Receivable", "SI-X")], outlier_keys=[(SI, "SI-X")]
		)
		_apply(company, result)
		snapshot = frappe.db.sql(
			f"SELECT name, row_hash, CAST(open_company AS CHAR) FROM `{ITEM_TABLE}` WHERE company = %s ORDER BY name",
			(company,),
		)
		days = _actual_days(company, BUILD)
		stats = _apply(company, result)
		again = frappe.db.sql(
			f"SELECT name, row_hash, CAST(open_company AS CHAR) FROM `{ITEM_TABLE}` WHERE company = %s ORDER BY name",
			(company,),
		)
		self.assertEqual(snapshot, again)
		self.assertEqual(days, _actual_days(company, BUILD))
		self.assertEqual(stats.rows_delta, 0)
		self.assertEqual(self._outlier_names(company, BUILD), {r["name"] for r in result.outliers})

	# --- isolation -----------------------------------------------------------------------------------

	def test_other_company_rows_untouched(self):
		company = _seeded()
		other = _company()
		mine = _item(company, BUILD, SI, "SI-1")
		theirs = _item(other, BUILD, SI, "SI-1")  # same voucher, same build number, other company
		_put(ITEM_TABLE, [theirs], ITEM_FIELDS)
		_put(
			OUTLIER_TABLE,
			[_outlier(other, BUILD, "Receivable", "SI-1")],
			list(_outlier(other, BUILD, "Receivable", "SI-1")),
		)
		_apply(company, _result([mine], keys={(SI, "SI-1")}, outlier_keys=[(SI, "SI-1")]))
		_apply(company, _result([], keys={(SI, "SI-1")}, outlier_keys=[(SI, "SI-1")]))
		self.assertEqual(_item_names(other, BUILD), {theirs["name"]})
		self.assertEqual(len(self._outlier_names(other, BUILD)), 1)
		days = _actual_days(other, BUILD)
		self.assertEqual(days, {})  # nothing of mine leaked into their Open Day

	def test_every_statement_names_company_and_build(self):
		"""Defence in depth: the primary key makes a foreign delete unlikely, the WHERE makes it impossible."""
		company = _seeded()
		_apply(
			company,
			_result(
				[_item(company, BUILD, SI, "SI-1")],
				outliers=[_outlier(company, BUILD, "Receivable", "SI-1")],
				outlier_keys=[(SI, "SI-1")],
			),
		)
		statements = []
		real = frappe.db.sql

		def spy(query, *args, **kwargs):
			statements.append(str(query))
			return real(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", side_effect=spy):
			_apply(company, _result([], keys={(SI, "SI-1")}, outlier_keys=[(SI, "SI-1")]))
		own = [q for q in statements if "Jarvis Payment Calendar" in q and "Index State" not in q]
		self.assertTrue(any(q.lstrip().startswith("DELETE") for q in own))
		for query in own:
			self.assertIn("company = %(company)s", query)
			self.assertIn("build_version = %(build_version)s", query)

	def test_other_company_open_day_untouched(self):
		company = _seeded()
		other = _company()
		_put(
			DAY_TABLE,
			[
				{
					"name": writer.open_day_name(other, BUILD, "Receivable", "due", DAY, "term"),
					"company": other,
					"build_version": BUILD,
					"side": "Receivable",
					"date_basis": "due",
					"day": DAY,
					"kind": "term",
					"open_company": Decimal(5),
					"item_count": 1,
					"voucher_count": 1,
				}
			],
			[
				"name",
				"company",
				"build_version",
				"side",
				"date_basis",
				"day",
				"kind",
				"open_company",
				"item_count",
				"voucher_count",
			],
		)
		_apply(company, _result([_item(company, BUILD, SI, "SI-1")]))
		_apply(company, _result([], keys={(SI, "SI-1")}))
		self.assertEqual(_actual_days(other, BUILD), {("Receivable", "due", DAY, "term"): (Decimal(5), 1, 1)})

	def test_other_build_rows_untouched(self):
		company = _seeded(building_version=OTHER_BUILD)
		current = _item(company, BUILD, SI, "SI-1")
		building = _item(company, OTHER_BUILD, SI, "SI-1")
		_apply(company, _result([current]), BUILD)
		_apply(company, _result([building]), OTHER_BUILD)
		_apply(company, _result([], keys={(SI, "SI-1")}), OTHER_BUILD)  # empties the building copy only
		self.assertEqual(_item_names(company, BUILD), {current["name"]})
		self.assertEqual(_item_names(company, OTHER_BUILD), set())
		self.assertDaysMatch(company, [current])
		self.assertEqual(_actual_days(company, OTHER_BUILD), {})

	# --- fence and lock -------------------------------------------------------------------------------

	def test_wrong_target_build_aborts(self):
		company = _seeded()
		for wrong in (12345, 0):
			item = _item(company, wrong, SI, "SI-1")
			with self.subTest(build=wrong), self.assertRaises(LockLost):
				_apply(company, _result([item]), wrong)
			frappe.db.rollback()
		self.assertEqual(_item_names(company, 12345), set())

	def test_building_version_is_a_valid_target(self):
		company = _seeded(building_version=OTHER_BUILD)
		_apply(company, _result([_item(company, OTHER_BUILD, SI, "SI-1")]), OTHER_BUILD)
		self.assertEqual(len(_item_names(company, OTHER_BUILD)), 1)

	def test_stale_epoch_aborts_before_any_write(self):
		company = _seeded()
		with writer_lock(company) as lock:
			frappe.db.sql(
				f"UPDATE `{STATE_TABLE}` SET writer_epoch = writer_epoch + 1 WHERE name = %s", (company,)
			)
			frappe.db.commit()  # another grant happened: this lock's epoch is stale
			with self.assertRaises(LockLost):
				writer.apply(lock, company, BUILD, _result([_item(company, BUILD, SI, "SI-1")]))
		frappe.db.rollback()
		self.assertEqual(_item_names(company, BUILD), set())

	def test_no_commit_without_lock(self):
		company = _seeded()
		result = _result([_item(company, BUILD, SI, "SI-1")])
		with writer_lock(company) as lock:
			real = lock.assert_held
			calls = []

			def lost_late():
				calls.append(1)
				if len(calls) > 1:
					raise LockLost("lost after the writes")
				real()

			with (
				patch.object(lock, "assert_held", side_effect=lost_late),
				patch.object(frappe.db, "commit") as commit,
				self.assertRaises(LockLost),
			):
				writer.apply(lock, company, BUILD, result)
			commit.assert_not_called()
		frappe.db.rollback()
		self.assertEqual(_item_names(company, BUILD), set())

	def test_apply_never_commits(self):
		company = _seeded()
		with writer_lock(company) as lock, patch.object(frappe.db, "commit") as commit:
			state.begin_write(lock)
			writer.apply(lock, company, BUILD, _result([_item(company, BUILD, SI, "SI-1")]))
			commit.assert_not_called()

	# --- conflict: apply never retries (BN-35), the slice owner does ----------------------------------

	def test_apply_conflict_raises_without_retry(self):
		company = _seeded()
		for failure in (frappe.QueryDeadlockError("deadlock"), frappe.QueryTimeoutError("wait")):
			with (
				writer_lock(company) as lock,
				patch.object(frappe.db, "bulk_insert", side_effect=failure) as insert,
				patch.object(writer.time, "sleep") as sleep,
				patch.object(frappe.db, "rollback", wraps=frappe.db.rollback) as rollback,
				self.assertRaises(writer.WriteConflict),
			):
				writer.apply(lock, company, BUILD, _result([_item(company, BUILD, SI, "SI-1")]))
			self.assertEqual(insert.call_count, 1, "no retry inside apply")
			self.assertEqual(rollback.call_count, 1, "rolled back once, before the error leaves")
			sleep.assert_not_called()
		self.assertEqual(_item_names(company, BUILD), set())

	def test_native_errno_is_a_conflict(self):
		company = _seeded()
		error = frappe.db.OperationalError(1213, "Deadlock found")
		with (
			writer_lock(company) as lock,
			patch.object(frappe.db, "bulk_insert", side_effect=error),
			self.assertRaises(writer.WriteConflict),
		):
			writer.apply(lock, company, BUILD, _result([_item(company, BUILD, SI, "SI-1")]))

	def test_slice_retries_whole_slice_on_conflict(self):
		"""Two applies in one transaction; a conflict on the second rolls both back, the retry writes both."""
		company = _seeded()
		real_insert = frappe.db.bulk_insert
		inserts = []

		def flaky(*args, **kwargs):
			inserts.append(1)
			if len(inserts) == 2:  # the second apply of the first run
				raise frappe.QueryDeadlockError("deadlock")
			return real_insert(*args, **kwargs)

		def slice_():
			with writer_lock(company) as lock:
				state.begin_write(lock)
				writer.apply(lock, company, BUILD, _result([_item(company, BUILD, SI, "SI-1")]))
				writer.apply(lock, company, BUILD, _result([_item(company, BUILD, SI, "SI-2")]))
				frappe.db.commit()
			return "done"

		with (
			patch.object(frappe.db, "bulk_insert", side_effect=flaky),
			patch.object(writer.time, "sleep") as sleep,
		):
			self.assertEqual(writer.retry_slice(slice_), "done")
		self.assertEqual(len(inserts), 4, "two runs of two applies")
		sleep.assert_called_once_with(writer._BACKOFF_S)
		self.assertEqual(
			len(_item_names(company, BUILD)),
			2,
			"the first apply's rows are back after the retry: no lost write",
		)

	def test_slice_calls_reset_before_each_retry(self):
		calls = []

		def slice_():
			calls.append("run")
			if calls.count("run") == 1:
				raise writer.WriteConflict("x")

		with patch.object(writer.time, "sleep"):
			writer.retry_slice(slice_, reset=lambda: calls.append("reset"))
		self.assertEqual(calls, ["run", "reset", "run"])

	def test_slice_gives_up_after_retries(self):
		calls = []

		def slice_():
			calls.append(1)
			raise writer.WriteConflict("deadlock")

		with patch.object(writer.time, "sleep") as sleep, self.assertRaises(writer.WriteConflict):
			writer.retry_slice(slice_)
		self.assertEqual(len(calls), DEADLOCK_RETRIES + 1)
		self.assertEqual(
			[call.args[0] for call in sleep.call_args_list],
			[writer._BACKOFF_S * 2**n for n in range(DEADLOCK_RETRIES)],
		)

	def test_slice_retries_raw_deadlock_and_lock_wait(self):
		"""A deadlock outside `apply` (state save, book bump) reaches the slice as a raw Frappe or DB error."""
		errors = (
			frappe.QueryDeadlockError("d"),
			frappe.QueryTimeoutError("t"),
			frappe.db.OperationalError(1213, "d"),
			frappe.db.OperationalError(1205, "t"),
		)
		for error in errors:
			with self.subTest(error=type(error).__name__, args=error.args):
				calls = []

				def slice_(error=error, calls=calls):
					calls.append(1)
					if len(calls) == 1:
						raise error
					return "done"

				with (
					patch.object(writer.time, "sleep"),
					patch.object(frappe.db, "rollback") as rollback,
					patch.object(writer.frappe, "logger") as logger,
				):
					self.assertEqual(writer.retry_slice(slice_), "done")
				self.assertEqual(len(calls), 2)
				rollback.assert_called_once()  # a raw error left the transaction open: the retry starts clean
				line = logger.return_value.warning.call_args
				self.assertIn("pcal2_write_retry", line.args[0])
				self.assertIn(type(error).__name__, line.args)

	def test_slice_raw_conflict_past_the_limit_is_a_write_conflict(self):
		calls = []

		def slice_():
			calls.append(1)
			raise frappe.QueryDeadlockError("secret text")

		with (
			patch.object(writer.time, "sleep"),
			patch.object(frappe.db, "rollback"),
			self.assertRaises(writer.WriteConflict) as caught,
		):
			writer.retry_slice(slice_)
		self.assertEqual(len(calls), DEADLOCK_RETRIES + 1)
		self.assertNotIn("secret", str(caught.exception))

	def test_write_conflict_retry_logs_one_line_each(self):
		calls = []

		def slice_():
			calls.append(1)
			if len(calls) <= 2:
				raise writer.WriteConflict("x")

		with patch.object(writer.time, "sleep"), patch.object(writer.frappe, "logger") as logger:
			writer.retry_slice(slice_)
		self.assertEqual(logger.return_value.warning.call_count, 2)

	def test_rows_are_stamped_administrator_whoever_runs_the_job(self):
		"""SEC-m1: the job runs as the user whose action queued it; the index rows never name that user."""
		company = _seeded()
		with patch.dict(frappe.session, {"user": "someone@example.com"}):
			_apply(company, _result([_item(company, BUILD, SI, "SI-1")]))
		for table in (ITEM_TABLE, DAY_TABLE):
			rows = frappe.db.sql(
				f"SELECT DISTINCT owner, modified_by FROM `{table}` WHERE company = %s", (company,)
			)
			self.assertEqual(rows, (("Administrator", "Administrator"),), table)

	def test_slice_does_not_retry_other_errors(self):
		calls = []

		def slice_():
			calls.append(1)
			raise ValueError("bad")

		with self.assertRaises(ValueError):
			writer.retry_slice(slice_)
		self.assertEqual(len(calls), 1)

	def test_other_errors_not_retried(self):
		company = _seeded()
		with (
			writer_lock(company) as lock,
			patch.object(frappe.db, "bulk_insert", side_effect=ValueError("bad")) as insert,
			self.assertRaises(ValueError),
		):
			writer.apply(lock, company, BUILD, _result([_item(company, BUILD, SI, "SI-1")]))
		self.assertEqual(insert.call_count, 1)

	# --- index_rows and stats ------------------------------------------------------------------------

	def test_index_rows_adjusted_for_current_build(self):
		company = _seeded(index_rows=10)
		stats = _apply(
			company,
			_result([_item(company, BUILD, SI, "SI-1"), _item(company, BUILD, SI, "SI-1", term_idx=2)]),
		)
		self.assertEqual((stats.items_inserted, stats.items_deleted, stats.rows_delta), (2, 0, 2))
		self.assertEqual(state.get(company).index_rows, 12)
		stats = _apply(company, _result([], keys={(SI, "SI-1")}))
		self.assertEqual((stats.items_deleted, stats.rows_delta), (2, -2))
		self.assertEqual(state.get(company).index_rows, 10)

	def test_index_rows_untouched_for_building_build(self):
		company = _seeded(building_version=OTHER_BUILD, index_rows=10)
		stats = _apply(company, _result([_item(company, OTHER_BUILD, SI, "SI-1")]), OTHER_BUILD)
		self.assertEqual(stats.rows_delta, 1)
		self.assertEqual(state.get(company).index_rows, 10)

	# --- guards on the result ------------------------------------------------------------------------

	def test_foreign_rows_refused(self):
		company = _seeded()
		cases = {
			"other company": _item(_company(), BUILD, SI, "SI-1"),
			"other build": _item(company, OTHER_BUILD, SI, "SI-1"),
		}
		for label, item in cases.items():
			with self.subTest(label), self.assertRaises(ValueError):
				_apply(company, _result([item]))
			frappe.db.rollback()

	def test_item_outside_voucher_keys_refused(self):
		company = _seeded()
		item = _item(company, BUILD, SI, "SI-1")
		with self.assertRaises(ValueError):
			_apply(company, _result([item], keys={(SI, "SI-OTHER")}))

	def test_outlier_outside_outlier_keys_refused(self):
		company = _seeded()
		with self.assertRaises(ValueError):
			_apply(
				company,
				_result([], keys={(SI, "SI-1")}, outliers=[_outlier(company, BUILD, "Receivable", "SI-1")]),
			)

	def test_duplicate_names_refused(self):
		company = _seeded()
		item = _item(company, BUILD, SI, "SI-1")
		with self.assertRaises(ValueError):
			_apply(company, _result([item, dict(item)]))

	def test_recompute_needs_the_fence(self):
		company = _seeded()
		with self.assertRaises(RuntimeError):
			writer.recompute_open_day(company, BUILD, {("Receivable", "due", DAY, "term")})

	def test_recompute_repairs_a_wrong_row(self):
		company = _seeded()
		item = _item(company, BUILD, SI, "SI-1")
		_apply(company, _result([item]))
		frappe.db.sql(
			f"UPDATE `{DAY_TABLE}` SET open_company = 1, item_count = 9 WHERE company = %s", (company,)
		)
		with writer_lock(company) as lock:
			state.begin_write(lock)
			written, removed = writer.recompute_open_day(company, BUILD, writer.open_day_keys([item]))
		self.assertEqual((written, removed), (2, 0))
		self.assertDaysMatch(company, [item])

	def test_fixture_rows_use_decimal_not_float(self):
		company = _seeded()
		item = _item(company, BUILD, SI, "SI-1", open_company=Decimal("0.100000001"))
		_apply(company, _result([item]))
		stored = frappe.db.sql(
			f"SELECT CAST(open_company AS CHAR) FROM `{DAY_TABLE}` WHERE company = %s AND date_basis = 'due'",
			(company,),
		)[0][0]
		self.assertEqual(Decimal(stored), Decimal("0.100000001"))
