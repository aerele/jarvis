import json
import unittest

from jarvis.exceptions import ResultTooLargeError
from jarvis.tools._doc_parts import DocPart
from jarvis.tools._result_guard import MAX_RESULT_CHARS, enforce_result_budget


def _rows(n, width):
	return [{"name": f"R{i}", "blob": "x" * width} for i in range(n)]


def _size(o):
	return len(json.dumps(o, default=str, ensure_ascii=False, separators=(",", ":")))


class TestEnforceResultBudget(unittest.TestCase):
	def test_small_unchanged_no_event(self):
		data = [{"name": "A"}]
		out, ev = enforce_result_budget(data, tool="get_list")
		self.assertIs(out, data)
		self.assertIsNone(ev)

	def test_bare_list_truncated_fits_budget(self):
		data = _rows(3000, 50)
		out, ev = enforce_result_budget(data, tool="get_list")
		self.assertTrue(out["_truncated"])
		self.assertEqual(out["total"], 3000)
		self.assertEqual(out["shown"], len(out["rows"]))
		self.assertLess(out["shown"], 3000)
		self.assertIn("PARTIAL", out["note"])
		# The note and the row-guard error route a count / total / ranking the same way,
		# and never to `compute` alone: agent delegates do not have it.
		route = "one compute call or a query spec with group_by and aggregates"
		self.assertIn(route, out["note"])
		self.assertIn(route, str(ResultTooLargeError(909, 200, "query")))
		self.assertLessEqual(_size(out), MAX_RESULT_CHARS)
		self.assertEqual(ev["kind"], "truncated")
		self.assertEqual(ev["original_chars"], _size(data))

	def test_query_rows_truncated_sql_preserved(self):
		data = {"sql": "SELECT ...", "columns": ["a"], "rows": _rows(3000, 50)}
		out, ev = enforce_result_budget(data, tool="query")
		self.assertTrue(out["_truncated"])
		self.assertEqual(out["sql"], "SELECT ...")
		self.assertEqual(out["columns"], ["a"])
		self.assertEqual(out["total"], 3000)
		self.assertLessEqual(_size(out), MAX_RESULT_CHARS)

	def test_run_report_result_key_truncated(self):
		data = {"columns": ["a", "b"], "result": _rows(3000, 50)}
		out, ev = enforce_result_budget(data, tool="run_report")
		self.assertTrue(out["_truncated"])
		self.assertEqual(out["shown"], len(out["result"]))
		self.assertLessEqual(_size(out), MAX_RESULT_CHARS)

	def test_prepared_report_preview_routes_to_complete_run(self):
		data = {
			"prepared_report": True,
			"run": "run-6000",
			"status": "ready",
			"source_rows": 6000,
			"preview_complete": True,
			"columns": ["a"],
			"result": _rows(2000, 350),
			"next_query": {"tool": "query_report", "args": {"prepared_report": "run-6000"}},
		}
		out, event = enforce_result_budget(data, tool="run_report")
		self.assertLess(len(out["result"]), 100)
		self.assertEqual(out["source_rows"], 6000)
		self.assertFalse(out["preview_complete"])
		self.assertIn("query_report", out["note"])
		self.assertEqual(out["next_query"]["args"]["prepared_report"], "run-6000")
		self.assertLessEqual(_size(out), MAX_RESULT_CHARS)
		self.assertEqual(event["kind"], "truncated")

	def test_query_huge_sql_bounds_rows_keeps_sql(self):
		# The non-row bulk (the SQL text) alone exceeds the budget: rows can't be
		# truncated under the cap, so ALL rows are dropped to bound the blast radius
		# while the sql is preserved (not itself truncated). uncapped_nonrow.
		data = {"sql": "x" * (MAX_RESULT_CHARS + 5000), "rows": [{"n": 1}]}
		out, ev = enforce_result_budget(data, tool="query")
		self.assertEqual(ev["kind"], "uncapped_nonrow")
		self.assertTrue(out["_truncated"])
		self.assertEqual(out["sql"], data["sql"])
		self.assertEqual(out["rows"], [])
		self.assertEqual(out["shown"], 0)
		self.assertEqual(ev["total"], 1)

	def test_single_giant_row_returns_empty_rows_note(self):
		data = [{"blob": "x" * (MAX_RESULT_CHARS + 5000)}]
		out, ev = enforce_result_budget(data, tool="get_list")
		self.assertTrue(out["_truncated"])
		self.assertEqual(out["shown"], 0)
		self.assertEqual(out["rows"], [])
		self.assertIn("fewer fields", out["note"])
		self.assertLessEqual(_size(out), MAX_RESULT_CHARS)

	def test_non_list_passes_through_with_event(self):
		# A document-shaped result from any tool but get_doc has no continuation to
		# offer, so it still passes through and is only counted.
		data = {"doctype": "Sales Invoice", "items": [{"x": "y" * 50} for _ in range(2000)]}
		out, ev = enforce_result_budget(data, tool="create_doc")
		self.assertIs(out, data)
		self.assertEqual(ev["kind"], "uncapped")

	def test_empty_list_unchanged(self):
		out, ev = enforce_result_budget([], tool="get_list")
		self.assertEqual(out, [])
		self.assertIsNone(ev)

	def test_unserializable_never_raises(self):
		class Boom:
			def __str__(self):
				raise RuntimeError("no")

		data = [{"x": Boom()}]
		out, ev = enforce_result_budget(data, tool="get_list")
		# Cannot even measure the result: pass it through unchanged, but surface a
		# distinct measure_failed signal (not the in-budget "small" -> None).
		self.assertIs(out, data)
		self.assertEqual(ev["kind"], "measure_failed")
		self.assertIsNone(ev["original_chars"])

	def test_cjk_measured_compact_not_ascii_escaped(self):
		# ~19k CJK chars: compact (ensure_ascii=False) ~21k < 35k -> NOT truncated;
		# ascii-escaped it would be ~115k > 35k. Fails if the guard used ensure_ascii=True.
		data = [{"name": "客户" * 80} for _ in range(120)]
		out, ev = enforce_result_budget(data, tool="get_list")
		self.assertIsNone(ev)
		self.assertIs(out, data)

	def test_small_leading_row_kept_when_later_rows_huge(self):
		data = [{"blob": "y" * 10}] + [{"blob": "x" * 100000} for _ in range(3)]
		out, ev = enforce_result_budget(data, tool="get_list")
		self.assertTrue(out["_truncated"])
		# Deterministic: only the tiny leading row fits; the 3 huge rows do not.
		self.assertEqual(out["shown"], 1)
		self.assertEqual(out["rows"][0], {"blob": "y" * 10})
		self.assertIn("PARTIAL", out["note"])
		self.assertNotIn("even one row", out["note"])
		self.assertLessEqual(_size(out), MAX_RESULT_CHARS)

	def test_nested_rows_truncated_with_fat_under_budget_meta(self):
		data = {"meta": "m" * 5000, "rows": _rows(3000, 50)}
		out, ev = enforce_result_budget(data, tool="query")
		self.assertTrue(out["_truncated"])
		self.assertEqual(out["meta"], "m" * 5000)
		self.assertLess(out["shown"], 3000)
		self.assertLessEqual(_size(out), MAX_RESULT_CHARS)

	def test_uncapped_nonrow_bounds_rows(self):
		# Both the surrounding SQL AND the rows are large. The non-row bulk alone
		# blows the budget, so rows are bounded to [] (shown=0) - NOT shipped whole.
		data = {"sql": "x" * (MAX_RESULT_CHARS + 5000), "rows": _rows(3000, 50)}
		out, ev = enforce_result_budget(data, tool="query")
		self.assertEqual(ev["kind"], "uncapped_nonrow")
		self.assertEqual(ev["shown"], 0)
		self.assertEqual(ev["total"], 3000)
		self.assertEqual(out["shown"], 0)
		self.assertEqual(out["rows"], [])
		self.assertTrue(out["_truncated"])
		self.assertEqual(out["sql"], data["sql"])
		# Dropping the rows collapses the payload far below the original 265KB+.
		self.assertLess(_size(out), _size(data) // 4)

	def test_scalar_row_list(self):
		# A bare list of scalars (strings) over budget truncates like any row list.
		data = ["s" * 200 for _ in range(3000)]
		out, ev = enforce_result_budget(data, tool="get_list")
		self.assertEqual(ev["kind"], "truncated")
		self.assertTrue(out["_truncated"])
		self.assertLess(out["shown"], 3000)
		self.assertGreaterEqual(out["shown"], 1)
		self.assertEqual(out["rows"], data[: out["shown"]])
		self.assertLessEqual(_size(out), MAX_RESULT_CHARS)

	def test_decimal_and_date_rows(self):
		# default=str must carry Decimal/date/datetime through without raising.
		from datetime import date, datetime
		from decimal import Decimal

		data = [
			{
				"amt": Decimal("10.50"),
				"d": date(2026, 1, 1),
				"ts": datetime(2026, 1, 1, 12, 0, 0),
				"blob": "x" * 50,
			}
			for _ in range(3000)
		]
		out, ev = enforce_result_budget(data, tool="query")
		self.assertEqual(ev["kind"], "truncated")
		self.assertTrue(out["_truncated"])
		self.assertGreaterEqual(out["shown"], 1)
		self.assertLess(out["shown"], 3000)
		self.assertLessEqual(_size(out), MAX_RESULT_CHARS)

	def test_empty_rows_huge_sql(self):
		# n == 0 rows but the sql alone is over budget: uncapped_nonrow, no crash.
		data = {"sql": "x" * (MAX_RESULT_CHARS + 5000), "rows": []}
		out, ev = enforce_result_budget(data, tool="query")
		self.assertEqual(ev["kind"], "uncapped_nonrow")
		self.assertEqual(ev["total"], 0)
		self.assertEqual(out["rows"], [])
		self.assertEqual(out["shown"], 0)
		self.assertTrue(out["_truncated"])

	def test_guard_metadata_wins_over_colliding_data_key(self):
		# A tool result carrying its own top-level "total"/"note" key must NOT
		# overwrite the guard's authoritative metadata (regression: the M6 reorder
		# copied data keys after the metadata, letting a collision clobber it).
		data = {"total": "SUMMARY", "note": "data note", "rows": _rows(3000, 50)}
		out, ev = enforce_result_budget(data, tool="query")
		self.assertTrue(out["_truncated"])
		self.assertEqual(out["total"], 3000)  # true row count, not "SUMMARY"
		self.assertIn("PARTIAL", out["note"])  # guard's note, not "data note"
		self.assertEqual(ev["total"], 3000)
		self.assertLessEqual(_size(out), MAX_RESULT_CHARS)


def _doc(rows=300, terms=20_000, name="SINV-0001"):
	"""A get_doc-shaped invoice: header scalars, a long text field, a big and a
	small child table whose rows carry what as_dict gives every child row."""

	def row(table, child, i, width):
		return {
			"name": f"{table}-{i}",
			"idx": i + 1,
			"parent": name,
			"parentfield": table,
			"parenttype": "Sales Invoice",
			"doctype": child,
			"blob": "r" * width,
		}

	return {
		"name": name,
		"doctype": "Sales Invoice",
		"customer": "Acme",
		"total": 123.5,
		"note": "a field called note",
		"terms": "T" * terms,
		"items": [row("items", "Sales Invoice Item", i, 300) for i in range(rows)],
		"taxes": [row("taxes", "Sales Taxes and Charges", i, 50) for i in range(3)],
		"payments": [],
	}


class TestDocumentBudget(unittest.TestCase):
	"""F11 (#715): an over-budget get_doc document is bounded, keeps its shape,
	says what was cut and how to read it."""

	def bound(self, data):
		out, ev = enforce_result_budget(data, tool="get_doc")
		self.assertEqual(ev["kind"], "bounded_document")
		self.assertLessEqual(_size(out), MAX_RESULT_CHARS)
		self.assertEqual(json.loads(json.dumps(out)), out)  # plain, valid JSON
		self.assertEqual(list(out)[:2], ["_truncated", "_partial"])  # survive a head slice
		self.assertIs(out["_truncated"], True)
		return out, ev

	def test_document_over_budget_is_bounded_with_its_shape(self):
		data = _doc()
		out, ev = self.bound(data)
		partial = out["_partial"]
		self.assertEqual(set(out) - {"_truncated", "_partial"}, set(data))
		for key in ("name", "doctype", "customer", "total", "note", "payments"):
			self.assertEqual(out[key], data[key])  # never clobbered by guard metadata
		self.assertEqual(out["taxes"], data["taxes"])  # small table kept whole
		shown = partial["child_tables"]["items"]["returned"]
		self.assertGreater(shown, 0)
		self.assertEqual(out["items"], data["items"][:shown])  # whole rows, in order
		limit = partial["child_tables"]["items"]["next_call"]["args"]["limit"]
		self.assertEqual(
			partial["child_tables"]["items"],
			{
				"returned": shown,
				"total": 300,
				"has_more": True,
				"next_start": shown,
				"next_call": {
					"tool": "get_doc",
					"args": {
						"doctype": "Sales Invoice",
						"name": "SINV-0001",
						"child_table": "items",
						"start": shown,
						"limit": limit,
					},
				},
			},
		)
		# The limit is as many rows as one page carries uncut, and no more.
		room = MAX_RESULT_CHARS - 1_000
		self.assertLessEqual(_size(data["items"][shown : shown + limit]), room)
		self.assertGreater(_size(data["items"][shown : shown + limit + 1]), room)
		self.assertNotIn("taxes", partial["child_tables"])
		self.assertTrue(out["terms"].startswith("T" * 2000))
		self.assertIn("[TRUNCATED", out["terms"])
		self.assertEqual(
			partial["text_fields"]["terms"],
			{
				"returned_chars": 2000,
				"total_chars": 20_000,
				"next_offset": 2000,
				"next_call": {
					"tool": "get_doc",
					"args": {
						"doctype": "Sales Invoice",
						"name": "SINV-0001",
						"fields": ["terms"],
						"text_offset": 2000,
					},
				},
			},
		)
		self.assertIn("PARTIAL", partial["note"])
		self.assertEqual((ev["shown"], ev["total"]), (shown + 3, 303))
		self.assertEqual(ev["original_chars"], _size(data))

	def test_document_under_budget_is_untouched(self):
		data = _doc(rows=5, terms=100)
		out, ev = enforce_result_budget(data, tool="get_doc")
		self.assertIs(out, data)
		self.assertIsNone(ev)

	def test_text_only_document_shows_as_much_text_as_fits(self):
		# The audit's probe: a 100,040-char document crossed the budget unchanged.
		data = {"name": "N-1", "doctype": "Note", "content": "x" * 100_040}
		out, _ = self.bound(data)
		entry = out["_partial"]["text_fields"]["content"]
		self.assertEqual(entry["total_chars"], 100_040)
		self.assertGreater(entry["returned_chars"], 30_000)
		self.assertEqual(entry["next_offset"], entry["returned_chars"])
		self.assertEqual(
			entry["next_call"]["args"],
			{"doctype": "Note", "name": "N-1", "fields": ["content"], "text_offset": entry["returned_chars"]},
		)
		self.assertTrue(out["content"].startswith("x" * entry["returned_chars"] + " [TRUNCATED"))

	def test_tables_share_the_budget(self):
		data = _doc(rows=200, terms=10)
		data["taxes"] = [dict(r, name=f"t-{i}", parentfield="taxes") for i, r in enumerate(data["items"])]
		out, _ = self.bound(data)
		tables = out["_partial"]["child_tables"]
		self.assertGreater(tables["items"]["returned"], 0)
		self.assertLessEqual(abs(tables["items"]["returned"] - tables["taxes"]["returned"]), 1)

	def test_document_with_a_list_called_rows_is_still_a_document(self):
		# Not the row envelope: its top-level total/note would clobber real fields.
		data = {
			"name": "X-1",
			"doctype": "Odd",
			"rows": [{"name": f"r{i}", "blob": "b" * 200} for i in range(500)],
		}
		out, _ = self.bound(data)
		self.assertNotIn("shown", out)
		self.assertIn("rows", out["_partial"]["text_fields"])

	def test_a_list_that_is_not_a_child_table_is_cut_as_json_text(self):
		# Only the doctype's Table fields are paged by child_table; get_doc refuses
		# any other key there, so a list of strings must not point at one.
		data = _doc(rows=5, terms=10)
		data["tags"] = ["t" * 50] * 2000
		out, _ = self.bound(data)
		self.assertNotIn("child_tables", out["_partial"])
		entry = out["_partial"]["text_fields"]["tags"]
		self.assertIs(entry["as_json"], True)
		self.assertEqual(entry["total_chars"], _size(data["tags"]))
		self.assertEqual(entry["next_call"]["args"]["fields"], ["tags"])
		self.assertNotIn("child_table", entry["next_call"]["args"])
		self.assertTrue(out["tags"].startswith(json.dumps(data["tags"], separators=(",", ":"))[:2000]))
		self.assertEqual(out["items"], data["items"])

	def test_a_table_that_keeps_no_rows_points_at_a_page_that_fits(self):
		data = _doc(rows=40, terms=10)
		for row in data["items"]:
			row["blob"] = "r" * 10_000
		data.update({f"f{i}": 1234567.5 for i in range(1500)})  # header fills most of the budget
		out, _ = self.bound(data)
		entry = out["_partial"]["child_tables"]["items"]
		self.assertEqual((entry["returned"], out["items"]), (0, []))
		args = entry["next_call"]["args"]
		self.assertEqual((args["start"], args["limit"]), (0, 3))  # three 10K rows fit, four do not
		page = DocPart(None, args["child_table"], args["start"], args["limit"]).of(data)
		self.assertIsNone(enforce_result_budget(page, tool="get_doc")[1])  # reaches the model uncut
		self.assertEqual(page["rows"], data["items"][:3])

	def test_a_field_called_list_contract_does_not_skip_the_budget(self):
		for value in ("anything", "list-page-v1"):
			data = {"name": "N-1", "doctype": "Note", "list_contract": value, "content": "x" * 100_000}
			out, _ = self.bound(data)
			self.assertEqual(out["list_contract"], value)

	def test_too_many_fields_lists_their_names(self):
		data = {"name": "B-1", "doctype": "Sales Invoice", **{f"f{i}": 123456.75 for i in range(4000)}}
		out, _ = self.bound(data)
		partial = out["_partial"]
		self.assertEqual(set(out), {"_truncated", "_partial", "name", "doctype"})
		self.assertEqual(partial["fields"][:3], ["name", "doctype", "f0"])
		self.assertEqual((len(partial["fields"]), partial["field_count"]), (300, 4002))
		self.assertIn("fields=[...]", partial["note"])

	def test_batch_keeps_whole_documents_and_names_the_rest(self):
		docs = [_doc(rows=30, terms=10, name=f"SINV-{i}") for i in range(6)]
		data = {"doctype": "Sales Invoice", "docs": docs, "count": 6}
		out, ev = self.bound(data)
		shown = out["_partial"]["docs"]["returned"]
		self.assertGreater(shown, 0)
		self.assertLess(shown, 6)
		self.assertEqual(out["docs"], docs[:shown])
		self.assertEqual(out["count"], shown)
		self.assertEqual(
			out["_partial"]["docs"]["next_call"],
			{
				"tool": "get_doc",
				"args": {"doctype": "Sales Invoice", "names": [f"SINV-{i}" for i in range(shown, 6)]},
			},
		)
		self.assertEqual((ev["shown"], ev["total"]), (shown, 6))

	def test_a_document_with_a_docs_field_is_not_a_batch(self):
		# Codex on #1964: any list under "docs" took the batch path, so an empty
		# one raised IndexError and a full one was cut as documents.
		for docs in ([], [{"name": f"d{i}", "blob": "d" * 100} for i in range(50)]):
			with self.subTest(rows=len(docs)):
				data = {"name": "X-1", "doctype": "Odd", "docs": docs, "content": "x" * 50_000}
				out, _ = self.bound(data)
				self.assertEqual(out["name"], "X-1")
				self.assertNotIn("count", out)
				self.assertNotIn("docs", out["_partial"])
				self.assertIn("content", out["_partial"]["text_fields"])

	def test_batch_whose_first_document_alone_is_too_big_cuts_that_document(self):
		docs = [_doc(name="SINV-A"), _doc(rows=2, terms=10, name="SINV-B")]
		out, _ = self.bound({"doctype": "Sales Invoice", "docs": docs, "count": 2})
		self.assertEqual(len(out["docs"]), 1)
		self.assertIs(out["docs"][0]["_truncated"], True)
		self.assertEqual(out["docs"][0]["name"], "SINV-A")
		self.assertEqual(out["_partial"]["docs"]["next_call"]["args"]["names"], ["SINV-B"])

	def test_child_table_page_is_cut_like_a_list_page(self):
		rows = [{"name": f"r{i}", "idx": i + 1, "blob": "b" * 2000} for i in range(40, 60)]
		data = {
			"list_contract": "list-page-v1",
			"doctype": "Sales Invoice",
			"name": "SINV-0001",
			"child_table": "items",
			"rows": rows,
			"coverage": {
				"start": 40,
				"limit": 20,
				"returned": 20,
				"total": 300,
				"has_more": True,
				"next_start": 60,
			},
			"note": "page",
		}
		out, ev = enforce_result_budget(data, tool="get_doc")
		self.assertEqual(ev["kind"], "truncated")
		shown = len(out["rows"])
		self.assertEqual(out["rows"], rows[:shown])
		self.assertEqual(out["coverage"]["next_start"], 40 + shown)
		self.assertEqual(out["coverage"]["total"], 300)
		self.assertEqual(out["child_table"], "items")


class TestNoteNeverPushesPastTheCap(unittest.TestCase):
	"""The PARTIAL note is longer than the zero-row note the overhead used to be
	measured with: the envelope must still fit for every row width."""

	def test_every_row_width_fits(self):
		from jarvis.tools import _result_guard as guard

		for width in range(1, 400, 7):
			rows = [{"v": "x" * width} for _ in range(3000)]
			out, _event = guard.enforce_result_budget({"rows": rows}, "query")
			self.assertLessEqual(guard._size(out), guard.MAX_RESULT_CHARS, width)
			if out.get("_truncated") and out.get("shown"):
				self.assertIn("export_query", out["note"])


SNAPSHOT_ID = "rs_" + "A1b2C3d4" * 4


def _snapshot_run_report(count=3000, width=50, **extra):
	return {
		"columns": ["a", "b"],
		"result": _rows(count, width),
		"skip_total_row": 0,
		"run": SNAPSHOT_ID,
		"_jarvis_snapshot": True,
		**extra,
	}


class TestMeasure(unittest.TestCase):
	def test_measure_is_the_serialized_size(self):
		from jarvis.tools import _result_guard as guard

		data = _rows(20, 10)
		self.assertEqual(guard.measure(data), _size(data))

	def test_measure_failure_is_none_not_a_raise(self):
		from jarvis.tools import _result_guard as guard

		class Boom:
			def __str__(self):
				raise RuntimeError("no")

		self.assertIsNone(guard.measure([{"x": Boom()}]))

	def test_a_measured_size_is_not_measured_again(self):
		from unittest.mock import patch

		from jarvis.tools import _result_guard as guard

		data = _rows(3000, 50)
		size = guard.measure(data)
		with patch.object(guard, "_size", wraps=guard._size) as spy:
			_, event = guard.enforce_result_budget(data, tool="get_list", measured=size)
		self.assertEqual(event["original_chars"], size)
		# The envelope builder measures partial rows; the whole result is measured once, before.
		self.assertNotIn(len(data), [len(call.args[0]) for call in spy.call_args_list])

	def test_a_measured_size_inside_the_budget_returns_the_data_unchanged(self):
		data = [{"name": "A"}]
		out, event = enforce_result_budget(data, tool="get_list", measured=10)
		self.assertIs(out, data)
		self.assertIsNone(event)


class TestSnapshotEnvelope(unittest.TestCase):
	NOTE_START = "Partial preview: "

	def test_a_cut_snapshot_carries_the_snapshot_note_and_no_internal_flag(self):
		out, event = enforce_result_budget(_snapshot_run_report(), tool="run_report")
		self.assertEqual(event["kind"], "truncated")
		self.assertEqual(out["run"], SNAPSHOT_ID)
		self.assertIs(out["preview_complete"], False)
		self.assertNotIn("_jarvis_snapshot", out)
		self.assertTrue(out["note"].startswith(f"{self.NOTE_START}{out['shown']} of {out['total']} rows."))
		self.assertIn(f"prepared_report={SNAPSHOT_ID}", out["note"])
		self.assertIn("report_totals", out["note"])
		self.assertIn("Never total preview rows.", out["note"])
		self.assertTrue(out["_truncated"])
		self.assertLessEqual(_size(out), MAX_RESULT_CHARS)

	def test_the_non_row_overflow_case_gets_the_snapshot_note_too(self):
		data = _snapshot_run_report(count=3, columns=[{"label": "L" * (MAX_RESULT_CHARS + 500)}])
		out, event = enforce_result_budget(data, tool="run_report")
		self.assertEqual(event["kind"], "uncapped_nonrow")
		self.assertEqual(out["shown"], 0)
		self.assertEqual(out["result"], [])
		self.assertIs(out["preview_complete"], False)
		self.assertNotIn("_jarvis_snapshot", out)
		self.assertTrue(out["note"].startswith(f"{self.NOTE_START}0 of 3 rows."))
		self.assertEqual(out["run"], SNAPSHOT_ID)

	def test_the_note_is_at_most_600_chars_at_the_largest_counts_and_id(self):
		from jarvis.tools import _result_guard as guard

		note = guard._snapshot_note(100_000, 100_000, "rs_" + "x" * 32)
		self.assertLessEqual(len(note), 600)

	def test_a_cut_that_keeps_no_row_still_fits_the_cap_with_the_snapshot_note(self):
		data = _snapshot_run_report(count=3, width=MAX_RESULT_CHARS)
		out, event = enforce_result_budget(data, tool="run_report")
		self.assertEqual((event["kind"], event["shown"]), ("truncated", 0))
		self.assertLessEqual(_size(out), MAX_RESULT_CHARS)
		self.assertTrue(out["note"].startswith(f"{self.NOTE_START}0 of 3 rows."))
		self.assertEqual(out["run"], SNAPSHOT_ID)

	def test_every_row_width_fits_with_the_snapshot_note(self):
		for width in range(1, 400, 13):
			out, _event = enforce_result_budget(_snapshot_run_report(width=width), tool="run_report")
			self.assertLessEqual(_size(out), MAX_RESULT_CHARS, width)

	def test_without_the_snapshot_flag_the_generic_note_is_unchanged(self):
		data = _snapshot_run_report()
		data.pop("_jarvis_snapshot")
		out, _event = enforce_result_budget(data, tool="run_report")
		self.assertTrue(out["note"].startswith("Result truncated to fit the context window"))
		self.assertNotIn("preview_complete", out)

	def test_only_run_report_gets_the_snapshot_note(self):
		out, _event = enforce_result_budget(_snapshot_run_report(), tool="get_list")
		self.assertTrue(out["note"].startswith("Result truncated to fit the context window"))
		self.assertNotIn("preview_complete", out)
		self.assertNotIn("_jarvis_snapshot", out)

	def test_a_flag_on_a_non_snapshot_run_id_is_not_trusted(self):
		data = _snapshot_run_report()
		data["run"] = "PREP-0001"
		out, _event = enforce_result_budget(data, tool="run_report")
		self.assertTrue(out["note"].startswith("Result truncated to fit the context window"))


class TestConnectorResultBudget(unittest.TestCase):
	"""A call_connector answer is {ok, result: {content: [...]}}: ``result`` is a dict,
	so the row-list path never cut it (audit defect 8: 67 KB and 159 KB answers)."""

	@staticmethod
	def _answer(payload, **mcp):
		return {"ok": True, "result": {"content": [{"type": "text", "text": json.dumps(payload)}], **mcp}}

	def test_a_159kb_dict_answer_is_cut_within_the_budget(self):
		data = self._answer({"records": _rows(400, 380), "totalCount": 400})
		self.assertGreater(_size(data), 159_000)
		out, ev = enforce_result_budget(data, tool="call_connector")
		self.assertLessEqual(_size(out), MAX_RESULT_CHARS)
		self.assertTrue(out["_truncated"])
		self.assertEqual(out["total_items"], 400)
		self.assertIn("PARTIAL", out["note"])
		self.assertEqual(ev["kind"], "bounded_connector")
		self.assertEqual(ev["original_chars"], _size(data))
		self.assertEqual((ev["shown"], ev["total"]), (out["shown_items"], 400))

	def test_a_list_of_500_keeps_whole_items(self):
		out, ev = enforce_result_budget(self._answer(_rows(500, 300)), tool="call_connector")
		kept = json.loads(out["result"]["content"][0]["text"])
		self.assertEqual(kept, _rows(500, 300)[: len(kept)])
		self.assertEqual(ev["shown"], len(kept))
		self.assertEqual(ev["total"], 500)

	def test_a_small_answer_is_returned_unchanged_byte_for_byte(self):
		data = self._answer({"id": 7, "url": "https://x.test/7"}, isError=False)
		before = json.dumps(data)
		out, ev = enforce_result_budget(data, tool="call_connector")
		self.assertIs(out, data)
		self.assertIsNone(ev)
		self.assertEqual(json.dumps(out), before)

	def test_ok_and_iserror_are_preserved(self):
		out, _ev = enforce_result_budget(self._answer(_rows(500, 300), isError=True), tool="call_connector")
		self.assertIs(out["ok"], True)
		self.assertIs(out["result"]["isError"], True)

	def test_an_error_envelope_is_not_touched(self):
		data = {"ok": False, "error": {"code": "tool_error", "message": "m" * 40_000}}
		out, ev = enforce_result_budget(data, tool="call_connector")
		self.assertIs(out, data)
		self.assertEqual(ev["kind"], "uncapped")

	def test_structured_content_that_repeats_the_text_is_dropped_first(self):
		payload = {"issues": _rows(70, 300)}
		data = self._answer(payload, structuredContent=payload)
		out, ev = enforce_result_budget(data, tool="call_connector")
		self.assertNotIn("structuredContent", out["result"])
		self.assertNotIn("_truncated", out)
		self.assertEqual(ev["kind"], "bounded_connector")
		self.assertIsNone(ev["shown"])

	def test_nested_mcp_shapes_stay_valid(self):
		data = {
			"ok": True,
			"result": {
				"content": [{"type": "text", "text": "summary"}],
				"structuredContent": {"items": _rows(500, 300)},
			},
		}
		out, _ev = enforce_result_budget(data, tool="call_connector")
		self.assertLessEqual(_size(out), MAX_RESULT_CHARS)
		self.assertEqual(out["result"]["content"][0], {"type": "text", "text": "summary"})
		self.assertEqual(out["result"]["content"][-1]["type"], "text")
		self.assertLess(len(out["result"]["structuredContent"]["items"]), 500)

	def test_other_tools_keep_todays_behaviour(self):
		data = self._answer(_rows(500, 300))
		for tool in ("list_connector_actions", "get_list", "query"):
			out, ev = enforce_result_budget(data, tool=tool)
			self.assertIs(out, data)
			self.assertEqual(ev["kind"], "uncapped")
