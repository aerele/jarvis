"""Payment Calendar v2 R1a T1: the open-item index DocTypes and their deny hooks.

Proves R1a-AC01 (fields, types, indexes), AC02 (only Administrator reads, on every path), AC03 (no rename, no
global search, no Version or Deleted Document on a SQL delete) and AC04 (no index added to a core table).

The tables reach ``test_jarvis`` through ``migrate`` or ``reload_doc`` only. Nothing here commits: every test
runs in a savepoint that tearDown rolls back.

Run ONLY on the test site:
    bench --site test_jarvis run-tests --module jarvis.tests.test_pcal_v2_doctypes
"""

import json
import re
from unittest import TestCase
from unittest.mock import patch

import frappe
import frappe.handler
from frappe.tests.utils import FrappeTestCase

from jarvis.payment_calendar.open_index import constants, state
from jarvis.tests.test_pcal_v2_r1b_guard import SWITCH_SCHEDULE

PREFIX = "Jarvis Payment Calendar "
OPEN_ITEM = PREFIX + "Open Item"
OPEN_DAY = PREFIX + "Open Day"
OUTLIER = PREFIX + "Outlier Term"
STATE = PREFIX + "Index State"
BOOK_MONTH = PREFIX + "Book Month"
CANDIDATE = PREFIX + "Open Candidate"
BUILD_SUMMARY = PREFIX + "Build Summary"
INDEX_DOCTYPES = (OPEN_ITEM, OPEN_DAY, OUTLIER, STATE, BOOK_MONTH, CANDIDATE, BUILD_SUMMARY)
CORE_TABLES = (
	"Payment Ledger Entry",
	"GL Entry",
	"Sales Invoice",
	"Purchase Invoice",
	"Payment Schedule",
	"Unreconcile Payment",
	"Repost Accounting Ledger",
)
MANAGER = "pcal2-doctypes-manager@example.com"
ACCOUNTS = "pcal2-doctypes-accounts@example.com"
SAVEPOINT = "pcal2_doctypes"
DUPLICATE_ENTRY = 1062  # MariaDB error code of a unique-key violation
COMPANY = "PCAL2-T1 Company"

# Frappe widens any Data column shorter than 64 to varchar(64) (frappe/database/schema.py get_definition).
_MIN_VARCHAR = 64


def _data(length=140):
	return ("varchar", max(length, _MIN_VARCHAR))


BIGINT = ("bigint", 20)
INT = ("int", 11)
DATE = ("date", None)
DATETIME = ("datetime", 6)
MONEY = ("decimal", "21,9")
CHECK = "Check"
LONGTEXT = ("longtext", None)

DUCK_COLUMNS = {
	"duck_pair_status": _data(16),
	"duck_reason": _data(32),
	"duck_active": _data(1),
	"duck_file_a": _data(80),
	"duck_file_b": _data(80),
	"duck_wm_a": DATETIME,
	"duck_wm_b": DATETIME,
	"duck_nonce_a": _data(32),
	"duck_nonce_b": _data(32),
	"duck_pair_id": _data(32),
	"duck_format": _data(32),
	"duck_token": _data(32),
	"duck_settings_fp": _data(40),
	"duck_p": INT,
	"duck_caught_up_at": DATETIME,
	"duck_bytes": BIGINT,
	"duck_published_bytes": BIGINT,
	"duck_build_status": _data(16),
	"duck_build_file": _data(80),
	"duck_build_file2": _data(80),
	"duck_build_id": _data(32),
	"duck_build_nonce": _data(32),
	"duck_build_wm": DATETIME,
	"duck_build_format": _data(32),
	"duck_build_token": _data(32),
	"duck_build_settings_fp": _data(40),
	"duck_build_p": INT,
	"duck_build_heartbeat": DATETIME,
	"duck_build_recoveries": INT,
	"duck_build_progress": None,
	"duck_build_failed_at": DATETIME,
	"duck_rebuild_fp": _data(40),
	"duck_restore_nonce": _data(32),
	"duck_auto_day": DATE,
	"duck_auto_count": INT,
	"duck_parity_at": DATETIME,
}

# Plan section 1.2, written independently of the DocType JSON: column -> (db type, size).
EXPECTED = {
	OPEN_ITEM: {
		"company": _data(),
		"build_version": BIGINT,
		"side": _data(12),
		"voucher_type": _data(),
		"voucher_no": _data(),
		"account": _data(),
		"party_type": _data(),
		"party": _data(),
		"term_idx": INT,
		"due_date": DATE,
		"posting_date": DATE,
		"kind": _data(12),
		"adjustment_kind": _data(24),
		"amount_company": MONEY,
		"open_company": MONEY,
		"open_account": MONEY,
		"account_currency": _data(10),
		"amount_account": MONEY,
		"is_opening": CHECK,
		"return_against": _data(),
		"row_hash": _data(40),
	},
	OPEN_DAY: {
		"company": _data(),
		"build_version": BIGINT,
		"side": _data(12),
		"date_basis": _data(8),
		"day": DATE,
		"kind": _data(12),
		"open_company": MONEY,
		"item_count": INT,
		"voucher_count": INT,
	},
	OUTLIER: {
		"company": _data(),
		"build_version": BIGINT,
		"side": _data(12),
		"invoice": _data(),
		"term_idx": INT,
		"due_date": DATE,
		"posting_date": DATE,
	},
	STATE: {
		"company": _data(),
		"index_format": _data(32),
		"code_version": _data(64),
		"writer_epoch": BIGINT,
		"build_version": BIGINT,
		"building_version": BIGINT,
		"building_large": CHECK,
		"building_started": DATETIME,
		"building_heartbeat": DATETIME,
		"rebuild_start": None,  # JSON: longtext on MariaDB, json elsewhere; checked as a family below
		"rebuild_checkpoint": None,
		"rebuild_reason": _data(32),
		"cache_token": _data(32),
		"system_timezone": _data(64),
		"precisions": _data(16),
		"ple_wm": DATETIME,
		"invoice_wm": DATETIME,
		"unreconcile_wm": DATETIME,
		"ral_wm": DATETIME,
		"ple_cursor": None,
		"invoice_cursor": None,
		"seen_set": LONGTEXT,
		"lmin_receivable": INT,
		"lmax_receivable": INT,
		"lmin_payable": INT,
		"lmax_payable": INT,
		"window_set": CHECK,
		"building_lmin_receivable": INT,
		"building_lmax_receivable": INT,
		"building_lmin_payable": INT,
		"building_lmax_payable": INT,
		"building_window_set": CHECK,
		"index_rows": BIGINT,
		"last_delta_at": DATETIME,
		"last_delta_outcome": _data(32),
		"last_rebuild_at": DATETIME,
		"last_rebuild_outcome": _data(32),
		"last_reconcile_at": DATETIME,
		"last_reconcile_outcome": _data(32),
		"last_full_reconcile_at": DATETIME,
		"reconcile_mark": None,
		"last_opened": DATETIME,
		"error_code": _data(64),
		**DUCK_COLUMNS,
	},
	BOOK_MONTH: {
		"company": _data(),
		"month": DATE,
		"generation": BIGINT,
		"invoice_wm": DATETIME,
		"cache_token": _data(32),
	},
	CANDIDATE: {
		"company": _data(),
		"build_version": BIGINT,
		"voucher_type": _data(),
		"voucher_no": _data(),
		"reason": _data(12),
	},
	BUILD_SUMMARY: {
		"company": _data(),
		"build_version": BIGINT,
		"selector_version": INT,
		"flipped_at": DATETIME,
		"mode_frozen": _data(12),
		"mode_effective": _data(12),
		"verdict": _data(12),
		"counters": LONGTEXT,
		"sample": LONGTEXT,
	},
}
JSON_COLUMNS = {
	STATE: (
		"rebuild_start",
		"rebuild_checkpoint",
		"ple_cursor",
		"invoice_cursor",
		"reconcile_mark",
		"duck_build_progress",
	),
}
REQUIRED = {
	OPEN_ITEM: ("company", "build_version", "side"),
	OPEN_DAY: ("company", "build_version", "side", "date_basis", "day", "kind"),
	OUTLIER: ("company", "build_version"),
	STATE: ("company",),
	BOOK_MONTH: ("company", "month"),
	CANDIDATE: ("company", "build_version"),
	BUILD_SUMMARY: ("company", "build_version"),
}
# Standard columns Frappe adds to every table.
STANDARD = {
	"name",
	"creation",
	"modified",
	"modified_by",
	"owner",
	"docstatus",
	"idx",
	"_user_tags",
	"_comments",
	"_assign",
	"_liked_by",
}

# (unique, columns) by index name; Frappe's own `modified` (v15) / `creation` (v16) index and PRIMARY are allowed.
INDEXES = {
	OPEN_ITEM: {
		"company_build_side_kind_open": (False, ["company", "build_version", "side", "kind", "open_company"]),
		"company_build_side_due": (False, ["company", "build_version", "side", "due_date"]),
		"company_build_side_posting": (False, ["company", "build_version", "side", "posting_date"]),
		"company_build_voucher": (False, ["company", "build_version", "voucher_type", "voucher_no"]),
		"company_build_party": (False, ["company", "build_version", "party_type", "party"]),
	},
	OPEN_DAY: {
		"company_build_side_basis_day_kind": (
			True,
			["company", "build_version", "side", "date_basis", "day", "kind"],
		),
	},
	OUTLIER: {
		"company_build_side_due": (False, ["company", "build_version", "side", "due_date"]),
		"company_build_invoice": (False, ["company", "build_version", "invoice"]),
	},
	STATE: {},
	BOOK_MONTH: {"company_month": (True, ["company", "month"])},
	CANDIDATE: {
		"company_build_reason": (
			False,
			["company", "build_version", "reason", "voucher_type", "voucher_no"],
		),
	},
	# the purge blanks `sample` by company: without this index that UPDATE locks the whole table (review cycle 1, M1)
	BUILD_SUMMARY: {"company_version": (False, ["company", "selector_version"])},
}
FRAPPE_INDEXES = {"PRIMARY", "creation", "modified"}


def _describe(doctype: str) -> dict[str, str]:
	return {
		row["Field"]: row["Type"].lower() for row in frappe.db.sql(f"describe `tab{doctype}`", as_dict=True)
	}


def _indexes(table: str) -> dict[str, tuple[bool, list[str]]]:
	"""Every index of the table: name -> (unique, columns in index order)."""
	found: dict[str, list] = {}
	unique: dict[str, bool] = {}
	for row in frappe.db.sql(f"show index from `tab{table}`", as_dict=True):
		found.setdefault(row["Key_name"], []).append((row["Seq_in_index"], row["Column_name"]))
		unique[row["Key_name"]] = not row["Non_unique"]
	return {
		name: (unique[name], [column for _, column in sorted(columns)]) for name, columns in found.items()
	}


def _type_matches(actual: str, expected: tuple) -> bool:
	base, size = expected
	if size is None:
		return actual == base
	return actual == f"{base}({size})"


def _ensure_user(email: str, role: str) -> None:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "pcal2doctypes",
				"send_welcome_email": 0,
				"enabled": 1,
				"user_type": "System User",
			}
		).insert(ignore_permissions=True)
	frappe.get_doc("User", email).add_roles(role)


def _seed() -> dict[str, str]:
	"""One row per index table, by SQL like the writer does. Returns doctype -> name."""
	names = {doctype: f"pcal2-t1-{index}" for index, doctype in enumerate(INDEX_DOCTYPES)}
	for doctype, name in names.items():
		frappe.db.sql(
			f"insert into `tab{doctype}` (name, creation, modified, company) values (%s, now(6), now(6), %s)",
			(name, COMPANY),
		)
	return names


class Pcal2DoctypeCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		for doctype in INDEX_DOCTYPES:
			frappe.reload_doc("jarvis", "doctype", frappe.scrub(doctype), force=True)
			frappe.clear_cache(doctype=doctype)

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint(SAVEPOINT)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point=SAVEPOINT)
		for doctype in INDEX_DOCTYPES:
			frappe.clear_cache(doctype=doctype)
		frappe.local.role_permissions = {}


class TestSchema(Pcal2DoctypeCase):
	def test_columns_and_types(self):
		check_type = frappe.db.type_map[CHECK]
		for doctype, columns in EXPECTED.items():
			actual = _describe(doctype)
			self.assertEqual(set(actual) - STANDARD, set(columns), doctype)
			for column, expected in columns.items():
				if expected is None:
					self.assertIn(actual[column], ("longtext", "json"), (doctype, column))
				else:
					if expected == CHECK:
						expected = check_type
					self.assertTrue(
						_type_matches(actual[column], expected), (doctype, column, actual[column])
					)

	def test_json_columns_are_declared_json(self):
		for doctype, columns in JSON_COLUMNS.items():
			meta = frappe.get_meta(doctype)
			for column in columns:
				self.assertEqual(meta.get_field(column).fieldtype, "JSON", (doctype, column))

	def test_adjustment_kind_column(self):
		meta = frappe.get_meta(OPEN_ITEM)
		self.assertEqual(meta.get_field("adjustment_kind").fieldtype, "Data")
		self.assertEqual(meta.get_field("adjustment_kind").length, 24)
		self.assertFalse(meta.get_field("adjustment_kind").reqd)
		# the longest value the design allows fits the column
		self.assertTrue(max(map(len, constants.ADJUSTMENT_KINDS)) <= 24)
		self.assertTrue(max(map(len, constants.KINDS)) <= 12)

	def test_required_columns_are_exactly_the_key_columns(self):
		for doctype, required in REQUIRED.items():
			actual = {df.fieldname for df in frappe.get_meta(doctype).fields if df.reqd}
			self.assertEqual(actual, set(required), doctype)

	def test_constants_name_the_doctypes(self):
		self.assertEqual(
			(
				constants.DOCTYPE_OPEN_ITEM,
				constants.DOCTYPE_OPEN_DAY,
				constants.DOCTYPE_OUTLIER,
				constants.DOCTYPE_STATE,
				constants.DOCTYPE_BOOK_MONTH,
				constants.DOCTYPE_CANDIDATE,
				constants.DOCTYPE_BUILD_SUMMARY,
			),
			INDEX_DOCTYPES,
		)

	def test_indexes_lead_with_company_build(self):
		for doctype, expected in INDEXES.items():
			actual = _indexes(doctype)
			extra = set(actual) - set(expected) - FRAPPE_INDEXES
			self.assertEqual(extra, set(), doctype)
			for name, (unique, columns) in expected.items():
				self.assertEqual(actual.get(name), (unique, columns), (doctype, name))
			if doctype not in (BOOK_MONTH, STATE, BUILD_SUMMARY):
				for name, (_, columns) in expected.items():
					self.assertEqual(columns[:2], ["company", "build_version"], (doctype, name))
			if doctype == BUILD_SUMMARY:
				for name, (_, columns) in expected.items():
					self.assertEqual(columns[0], "company", (doctype, name))

	def test_every_index_has_at_most_five_varchar_columns(self):
		for doctype, expected in INDEXES.items():
			types = _describe(doctype)
			for name, (_, columns) in expected.items():
				varchars = [c for c in columns if types[c].startswith("varchar")]
				self.assertLessEqual(len(varchars), 5, (doctype, name))

	def test_state_columns_unchanged(self):
		"""Fix B adds no Index State column: every read names its columns, so a new one fails with 1054 until migrate."""
		self.assertEqual(set(state.STATE_COLUMNS) | {"seen_set"}, set(EXPECTED[STATE]))
		self.assertEqual(set(_describe(STATE)) - STANDARD, set(EXPECTED[STATE]))

	def test_state_has_no_secondary_index(self):
		self.assertEqual(set(_indexes(STATE)) - FRAPPE_INDEXES, set())

	def test_open_day_unique_key(self):
		key = ("c", 1, "Receivable", "due", "2026-01-01", "term")
		insert = (
			f"insert into `tab{OPEN_DAY}` (name, creation, modified, company, build_version, side, "
			"date_basis, day, kind) values (%s, now(6), now(6), %s, %s, %s, %s, %s, %s)"
		)
		frappe.db.sql(insert, ("a", *key))
		with self.assertRaises(Exception) as caught:
			frappe.db.sql(insert, ("b", *key))
		self.assertEqual(caught.exception.args[0], DUPLICATE_ENTRY)
		# a different kind is a different key
		frappe.db.sql(insert, ("c", *key[:-1], "due"))

	def test_book_month_unique_key(self):
		insert = (
			f"insert into `tab{BOOK_MONTH}` (name, creation, modified, company, month) "
			"values (%s, now(6), now(6), %s, %s)"
		)
		frappe.db.sql(insert, ("a", "c", "2026-01-01"))
		with self.assertRaises(Exception) as caught:
			frappe.db.sql(insert, ("b", "c", "2026-01-01"))
		self.assertEqual(caught.exception.args[0], DUPLICATE_ENTRY)
		frappe.db.sql(insert, ("c", "c", "2026-02-01"))
		frappe.db.sql(insert, ("d", "d", "2026-01-01"))

	def test_doctype_settings(self):
		for doctype in INDEX_DOCTYPES:
			meta = frappe.get_meta(doctype)
			self.assertEqual(
				(meta.track_changes, meta.in_create, meta.read_only, meta.istable, meta.issingle),
				(0, 1, 1, 0, 0),
				doctype,
			)
			self.assertEqual(meta.autoname, "Prompt", doctype)
			self.assertEqual(meta.engine, "InnoDB", doctype)
			# the JSON declares no permission; Frappe adds its System Manager row, which the deny hooks close
			roles = {
				row.role for row in frappe.get_all("DocPerm", filters={"parent": doctype}, fields=["role"])
			}
			self.assertLessEqual(roles, {"System Manager"}, doctype)

	def test_money_is_currency_and_company_is_data(self):
		for doctype in INDEX_DOCTYPES:
			for df in frappe.get_meta(doctype).fields:
				if df.fieldname.startswith(("amount_", "open_")):
					self.assertEqual(df.fieldtype, "Currency", (doctype, df.fieldname))
			self.assertEqual(frappe.get_meta(doctype).get_field("company").fieldtype, "Data", doctype)


class TestDuckStateColumns(TestCase):
	def setUp(self):
		frappe.db.savepoint(SAVEPOINT)
		self.addCleanup(frappe.db.rollback, save_point=SAVEPOINT)
		self.name = "_JPC2_duck_state"
		frappe.db.sql(
			"INSERT INTO `tabJarvis Payment Calendar Index State` (name, company, build_version) "
			"VALUES (%s, %s, %s)",
			(self.name, self.name, 1),
		)

	def test_columns_added_named_reads(self):
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			row = state.get(self.name)
		query, parameters = sql.call_args.args
		fields = re.search(r"SELECT (.+?) FROM ", query, re.IGNORECASE).group(1).replace("`", "")
		selected = {field.strip() for field in fields.split(",")}
		self.assertEqual(parameters, (self.name,))
		self.assertNotIn("*", selected)
		self.assertNotIn("seen_set", selected)
		self.assertEqual({name for name in selected if name.startswith("duck_")}, DUCK_COLUMNS.keys())
		self.assertEqual(row.build_version, 1)

	def test_null_duck_columns_read_as_none(self):
		frappe.db.sql(
			"UPDATE `tabJarvis Payment Calendar Index State` "
			"SET duck_pair_status = %s, duck_build_status = %s WHERE name = %s",
			(None, None, self.name),
		)
		row = state.get(self.name)
		self.assertIsNone(row.duck_pair_status)
		self.assertIsNone(row.duck_build_status)
		self.assertIsNone(row.duck_file_a)
		self.assertIsNone(row.duck_build_progress)
		self.assertEqual(row.build_version, 1)

	def test_duck_p_zero_is_a_valid_p(self):
		frappe.db.sql(
			"UPDATE `tabJarvis Payment Calendar Index State` "
			"SET duck_pair_status = %s, duck_p = %s, duck_build_status = %s, "
			"duck_build_p = %s, duck_build_progress = %s WHERE name = %s",
			("ready", 0, "building", 0, '{"months": 1}', self.name),
		)
		row = state.get(self.name)
		self.assertEqual((row.duck_pair_status, row.duck_p), ("ready", 0))
		self.assertEqual((row.duck_build_status, row.duck_build_p), ("building", 0))
		self.assertEqual(row.duck_build_progress, {"months": 1})


class TestNoCoreIndexAdded(Pcal2DoctypeCase):
	# A forced reload runs DDL, which commits implicitly and ends a savepoint: this class writes no rows, so none is taken.
	@classmethod
	def setUpClass(cls):
		# No reload here: the test itself reloads, after it has taken its "before" snapshot.
		FrappeTestCase.setUpClass.__func__(cls)

	def setUp(self):
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_no_core_index_added(self):
		before = {table: _indexes(table) for table in CORE_TABLES}
		targets = []
		real_add_index, real_add_unique = frappe.db.add_index, frappe.db.add_unique

		def record(real):
			def wrapper(doctype, *args, **kwargs):
				targets.append(doctype)
				return real(doctype, *args, **kwargs)

			return wrapper

		with (
			patch.object(frappe.db, "add_index", record(real_add_index)),
			patch.object(frappe.db, "add_unique", record(real_add_unique)),
		):
			for doctype in INDEX_DOCTYPES:
				frappe.reload_doc("jarvis", "doctype", frappe.scrub(doctype), force=True)
		# every index request of the controllers names one of the index tables
		self.assertTrue(targets)
		self.assertEqual(set(targets) - set(INDEX_DOCTYPES), set())
		after = {table: _indexes(table) for table in CORE_TABLES}
		self.assertEqual(before, after)
		ours = {name for expected in INDEXES.values() for name in expected}
		for table, indexes in after.items():
			self.assertEqual(ours & set(indexes), set(), table)


class TestRecordRules(Pcal2DoctypeCase):
	def test_not_renamable(self):
		names = _seed()
		for doctype, name in names.items():
			with self.assertRaises(frappe.PermissionError, msg=doctype):
				frappe.rename_doc(doctype, name, name + "-renamed", force=True)
			self.assertTrue(frappe.db.exists(doctype, name), doctype)
			self.assertFalse(frappe.db.exists(doctype, name + "-renamed"), doctype)
		for doctype in INDEX_DOCTYPES:
			self.assertEqual(frappe.get_meta(doctype).allow_rename, 0, doctype)

	def test_no_global_search(self):
		for doctype in INDEX_DOCTYPES:
			meta = frappe.get_meta(doctype)
			self.assertFalse(meta.get("show_in_global_search"), doctype)
			self.assertEqual([df.fieldname for df in meta.fields if df.in_global_search], [], doctype)

	def test_no_version_or_deleted_document_on_sql_delete(self):
		names = _seed()
		versions = frappe.db.count("Version", {"ref_doctype": ["in", list(INDEX_DOCTYPES)]})
		deleted = frappe.db.count("Deleted Document", {"deleted_doctype": ["in", list(INDEX_DOCTYPES)]})
		for doctype, name in names.items():
			frappe.db.delete(doctype, {"name": ["in", [name]]})
		self.assertEqual(frappe.db.count("Version", {"ref_doctype": ["in", list(INDEX_DOCTYPES)]}), versions)
		self.assertEqual(
			frappe.db.count("Deleted Document", {"deleted_doctype": ["in", list(INDEX_DOCTYPES)]}), deleted
		)


class TestDenied(Pcal2DoctypeCase):
	def setUp(self):
		super().setUp()
		_ensure_user(MANAGER, "System Manager")
		_ensure_user(ACCOUNTS, "Accounts User")
		for doctype in INDEX_DOCTYPES:
			for role in ("System Manager", "Accounts User"):
				frappe.get_doc(
					{
						"doctype": "Custom DocPerm",
						"parent": doctype,
						"parenttype": "DocType",
						"parentfield": "permissions",
						"role": role,
						"permlevel": 0,
						"read": 1,
						"write": 1,
						"create": 1,
						"delete": 1,
						"share": 1,
						"export": 1,
						"report": 1,
					}
				).insert(ignore_permissions=True)
			frappe.clear_cache(doctype=doctype)
		frappe.local.role_permissions = {}
		self.names = _seed()

	def _as(self, user):
		frappe.set_user(user)
		frappe.local.role_permissions = {}

	def _api_rows(self, doctype):
		try:
			found = frappe.call(
				frappe.client.get_list, doctype=doctype, fields=json.dumps(["name"]), limit_page_length=0
			)
		except frappe.PermissionError:
			return []
		return [str(row["name"]) for row in found]

	def _list_rows(self, doctype):
		try:
			return [str(name) for name in frappe.get_list(doctype, pluck="name", limit=0)]
		except frappe.PermissionError:
			return []

	def _reportview_rows(self, doctype):
		from frappe.desk import reportview

		frappe.form_dict.update(
			{"doctype": doctype, "fields": json.dumps(["`name`"]), "limit_page_length": 0}
		)
		try:
			result = reportview.get()
		except frappe.PermissionError:
			return []
		finally:
			for key in ("doctype", "fields", "limit_page_length"):
				frappe.form_dict.pop(key, None)
		values = result.get("values", []) if isinstance(result, dict) else []
		return [str(row[0]) for row in values]

	def _export_rows(self, doctype):
		from frappe.core.doctype.data_export.exporter import export_data

		frappe.response.pop("result", None)
		try:
			export_data(doctype=doctype, with_data=1, file_type="CSV", all_doctypes=0)
		except frappe.PermissionError:
			return []
		return [str(frappe.response.get("result", ""))]

	def test_administrator_passes(self):
		for doctype, name in self.names.items():
			self.assertIn(name, self._list_rows(doctype), doctype)
			self.assertIn(name, self._api_rows(doctype), doctype)
			self.assertIn(name, self._reportview_rows(doctype), doctype)
			self.assertIn(name, self._export_rows(doctype)[0], doctype)
			self.assertTrue(frappe.has_permission(doctype, "read", doc=name), doctype)
			frappe.get_doc(doctype, name).check_permission("read")

	def test_denied_for_system_manager_all_paths(self):
		for user in (MANAGER, ACCOUNTS):
			self._as(user)
			for doctype, name in self.names.items():
				with self.subTest(user=user, doctype=doctype):
					self.assertEqual(self._list_rows(doctype), [])
					self.assertEqual(self._api_rows(doctype), [])
					self.assertEqual(self._reportview_rows(doctype), [])
					self.assertTrue(all(name not in text for text in self._export_rows(doctype)))
					for ptype in ("read", "write", "create", "delete", "share", "export", "report"):
						self.assertFalse(frappe.has_permission(doctype, ptype, doc=name), ptype)
					with self.assertRaises(frappe.PermissionError):
						frappe.get_doc(doctype, name).check_permission("read")
					with self.assertRaises(frappe.PermissionError):
						frappe.call(frappe.client.get, doctype=doctype, name=name)

	def test_control_ordinary_doctype_stays_readable(self):
		# The denial above comes from the hooks, not from a broken test user.
		self._as(ACCOUNTS)
		self.assertTrue(frappe.has_permission("Account", "read"))

	def test_new_tables_denied_to_desk(self):
		"""System Manager reads no row of the two new tables (C2-SWP-11).

		Two plan assertions do not hold in Frappe and are not made: `has_permission(doctype, "read")` without a row
		reads the role table alone (True for System Manager), and `get_list` returns no rows (the `1=0` query
		condition) without raising. The deny hook closes the row check and the list."""
		self._as(MANAGER)
		for doctype in (CANDIDATE, BUILD_SUMMARY):
			with self.subTest(doctype=doctype):
				self.assertFalse(frappe.has_permission(doctype, "read", doc=self.names[doctype]))
				self.assertEqual(self._list_rows(doctype), [])
		self._as("Administrator")
		for doctype in (CANDIDATE, BUILD_SUMMARY):
			self.assertIn(
				self.names[doctype], self._list_rows(doctype), doctype
			)  # the rows exist: the denial is real

	def test_chat_tools_denied(self):
		from jarvis.exceptions import PermissionDeniedError
		from jarvis.tools.get_doc import get_doc
		from jarvis.tools.get_list import get_list
		from jarvis.tools.query import query

		def rows(call):
			"""Rows a tool returns; a permission error is a denial, so no rows."""
			try:
				return call()
			except (frappe.PermissionError, PermissionDeniedError):
				return []

		for user in (MANAGER, ACCOUNTS):
			self._as(user)
			for doctype, name in self.names.items():
				with self.subTest(user=user, doctype=doctype):
					self.assertEqual(rows(lambda: get_list(doctype, fields=["name"])), [])
					found = rows(lambda: query({"from": doctype, "select": ["name"]}))
					self.assertEqual(found["rows"] if found else [], [])
					with self.assertRaises((frappe.PermissionError, PermissionDeniedError)):
						get_doc(doctype, name)

	def test_chat_tools_pass_administrator(self):
		from jarvis.tools.get_doc import get_doc
		from jarvis.tools.get_list import get_list

		for doctype, name in self.names.items():
			# Filtered by name: rows of other tests (a Build Summary or Open Candidate of a fixture company) must not
			# push the seeded row out of the page.
			rows = get_list(doctype, fields=["name"], filters={"name": name}, limit=5)
			self.assertEqual([row["name"] for row in rows], [name], doctype)
			self.assertEqual(get_doc(doctype, name)["name"], name, doctype)


class TestHooksRegistered(FrappeTestCase):
	def test_hooks_registered_for_all_index_doctypes(self):
		for hook, path in (
			("has_permission", "jarvis.permissions.deny_cache_table_permission"),
			("permission_query_conditions", "jarvis.permissions.deny_cache_table_query_conditions"),
		):
			registered = frappe.get_hooks(hook)
			for doctype in INDEX_DOCTYPES:
				found = registered.get(doctype)
				self.assertEqual([found] if isinstance(found, str) else found, [path], (hook, doctype))
				self.assertTrue(callable(frappe.get_attr(path)), path)

	def test_no_doc_event_or_scheduler_entry_for_the_index(self):
		"""DEP-m2: the exact set of Jarvis doc_events handlers and scheduler entries that touch the calendar.

		A new entry fails here, so it is a reviewed decision: R1a adds none for the open-item index."""
		allowed_events = {
			("User", "on_update", "jarvis.payment_calendar.lifecycle.on_user_update"),
			("User", "on_trash", "jarvis.payment_calendar.lifecycle.on_user_trash"),
			("User Permission", "on_update", "jarvis.payment_calendar.lifecycle.on_permission_change"),
			("User Permission", "on_trash", "jarvis.payment_calendar.lifecycle.on_permission_change"),
			("Company", "on_trash", "jarvis.payment_calendar.lifecycle.on_company_trash"),
			("Company", "after_rename", "jarvis.payment_calendar.lifecycle.on_company_rename"),
			(
				"Transaction Deletion Record",
				"on_submit",
				"jarvis.payment_calendar.lifecycle.on_deletion_record",
			),
			(
				"Transaction Deletion Record",
				"on_change",
				"jarvis.payment_calendar.lifecycle.on_deletion_record",
			),
		}
		events = set()
		for doctype, by_event in frappe.get_hooks("doc_events").items():
			for event, paths in by_event.items():
				for path in [paths] if isinstance(paths, str) else paths:
					if path.startswith("jarvis.payment_calendar."):
						events.add((doctype, event, path))
		self.assertEqual(events, allowed_events)
		scheduled = {
			path
			for paths in frappe.get_hooks("scheduler_events").values()
			for path in (paths if isinstance(paths, list) else [x for group in paths.values() for x in group])
			if path.startswith("jarvis.payment_calendar.")
		}
		self.assertEqual(scheduled, set(SWITCH_SCHEDULE))
