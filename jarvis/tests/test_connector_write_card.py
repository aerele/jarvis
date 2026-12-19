"""The ``connector_write`` approval card: titles, the GitHub file diff, the generic fallback,
and that the card is bound to the exact arguments that run. No database: the connector row
and the broker are patched, the seal is the real one."""

import json
import unittest
from unittest.mock import patch

from jarvis.chat import connector_write_card as cwc
from jarvis.chat.pending_actions import _seal


class _Row(dict):
	pass


GITHUB_ROW = _Row(preset="GitHub", label="GitHub", key="github")
OTHER_ROW = _Row(preset="Stripe", label="Stripe", key="stripe")


def _file_resp(text, sha="abc1234"):
	return {
		"ok": True,
		"result": {
			"content": [
				{"type": "text", "text": f"successfully downloaded text file (SHA: {sha})"},
				{"type": "resource", "resource": {"uri": "repo://x", "text": text, "mimeType": "text/plain"}},
			]
		},
	}


MISSING = {
	"ok": False,
	"error": {
		"code": "tool_error",
		"message": "Failed to get file contents. The path does not point to a file or directory, "
		"or the file does not exist in the repository.",
	},
}


def _push(files, branch="fix/x"):
	return {
		"connector": "github",
		"action": "push_files",
		"args": {"owner": "aerele", "repo": "jarvis", "branch": branch, "message": "m", "files": files},
	}


class TestGithubFileWrite(unittest.TestCase):
	def _build(self, args, responses, row=GITHUB_ROW):
		calls = []

		def fake_call(connector, action, call_args=None, **kw):
			calls.append((action, call_args))
			return responses[call_args["path"]]

		with (
			patch.object(cwc, "_row", return_value=row),
			patch("jarvis.connectors.broker.call", side_effect=fake_call),
		):
			return cwc.build(args), calls

	def test_push_three_files_diffs_and_reads_only(self):
		args = _push(
			[
				{"path": "a.py", "content": "one\nTWO\nthree\n"},
				{"path": "new.py", "content": "x\ny\n"},
				{"path": "gone.bin", "content": "z"},
			]
		)
		before = json.dumps(args, sort_keys=True)
		card, calls = self._build(
			args,
			{
				"a.py": _file_resp("one\ntwo\nthree\n"),
				"new.py": MISSING,
				"gone.bin": {"ok": False, "error": {"code": "transport_error", "message": "x"}},
			},
		)
		self.assertEqual(json.dumps(args, sort_keys=True), before)  # building never edits the call
		self.assertEqual(card["kind"], "connector_write")
		self.assertEqual(card["title"], "Push 3 files to aerele/jarvis on branch fix/x")
		self.assertEqual(card["confirm_label"], "Push")
		self.assertEqual(card["target"]["branch"], "fix/x")
		# the only thing ever sent to the app is the read
		self.assertEqual({c[0] for c in calls}, {"get_file_contents"})
		self.assertEqual(calls[0][1]["ref"], "refs/heads/fix/x")
		by = {f["path"]: f for f in card["files"]}
		self.assertEqual(
			(by["a.py"]["status"], by["a.py"]["additions"], by["a.py"]["deletions"]), ("modified", 1, 1)
		)
		self.assertIn("-two", by["a.py"]["diff"])
		self.assertIn("+TWO", by["a.py"]["diff"])
		self.assertEqual((by["new.py"]["status"], by["new.py"]["additions"]), ("added", 2))
		self.assertIn("--- /dev/null", by["new.py"]["diff"])
		self.assertEqual(by["gone.bin"]["status"], "unknown")
		self.assertFalse(by["gone.bin"]["diff_available"])
		self.assertEqual(by["gone.bin"]["diff_reason"], "fetch_failed")
		self.assertFalse(card["diff_available"])

	def test_diff_is_cut_at_400_lines_with_true_counts(self):
		new = "\n".join(f"line {i}" for i in range(1000)) + "\n"
		card, _ = self._build(_push([{"path": "big.txt", "content": new}]), {"big.txt": MISSING})
		f = card["files"][0]
		self.assertTrue(f["diff_truncated"])
		self.assertEqual(len(f["diff"].splitlines()), cwc.MAX_DIFF_LINES)
		self.assertEqual(f["additions"], 1000)

	def test_a_file_over_200kb_has_no_diff_and_is_not_fetched(self):
		card, calls = self._build(_push([{"path": "huge.txt", "content": "a" * (200 * 1024 + 1)}]), {})
		f = card["files"][0]
		self.assertEqual((f["diff_reason"], f["diff_available"], f["diff"]), ("too_large", False, None))
		self.assertEqual(calls, [])
		self.assertEqual(f["size"], 200 * 1024 + 1)

	def test_fetch_budget_stops_reads(self):
		args = _push([{"path": "a", "content": "1"}, {"path": "b", "content": "2"}])
		times = iter([0.0, 0.0, 100.0, 100.0, 100.0])
		with (
			patch.object(cwc, "_row", return_value=GITHUB_ROW),
			patch.object(cwc.time, "monotonic", side_effect=lambda: next(times)),
			patch("jarvis.connectors.broker.call", return_value=MISSING) as call,
		):
			card = cwc.build(args)
		self.assertEqual(call.call_count, 1)
		self.assertEqual(card["files"][1]["diff_reason"], "timeout")

	def test_at_most_20_files_are_read(self):
		files = [{"path": f"f{i}", "content": "x"} for i in range(25)]
		responses = {f"f{i}": MISSING for i in range(25)}
		card, calls = self._build(_push(files), responses)
		self.assertEqual(len(calls), cwc.MAX_FETCHED_FILES)
		self.assertEqual(card["files_total"], 25)
		self.assertEqual(card["files"][24]["diff_reason"], "not_fetched")

	def test_secret_in_a_diff_is_masked(self):
		token = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
		card, _ = self._build(_push([{"path": ".env", "content": f"TOKEN={token}\n"}]), {".env": MISSING})
		self.assertNotIn(token, card["files"][0]["diff"])
		self.assertTrue(card["files"][0]["diff_redacted"])


class TestGithubOtherActions(unittest.TestCase):
	def _card(self, action, inner, row=GITHUB_ROW):
		with patch.object(cwc, "_row", return_value=row):
			return cwc.build({"connector": "github", "action": action, "args": inner})

	def test_pull_request(self):
		card = self._card(
			"create_pull_request",
			{
				"owner": "aerele",
				"repo": "jarvis",
				"title": "T",
				"body": "B",
				"head": "fix/x",
				"base": "develop",
			},
		)
		self.assertEqual(card["title"], "Open a pull request in aerele/jarvis")
		self.assertEqual(card["confirm_label"], "Open pull request")
		self.assertEqual(card["pull_request"]["head"], "fix/x")
		self.assertEqual(card["target"]["base"], "develop")

	def test_merge_and_issue(self):
		merge = self._card("merge_pull_request", {"owner": "aerele", "repo": "jarvis", "pullNumber": 12})
		self.assertEqual(merge["title"], "Merge pull request #12 in aerele/jarvis")
		self.assertEqual(merge["target"]["number"], 12)
		issue = self._card(
			"issue_write", {"method": "create", "owner": "aerele", "repo": "jarvis", "title": "t"}
		)
		self.assertEqual(issue["title"], "Create issue in aerele/jarvis")


TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


class TestHardening(unittest.TestCase):
	def _card(self, action, inner, calls=None, row=GITHUB_ROW):
		with (
			patch.object(cwc, "_row", return_value=row),
			patch("jarvis.connectors.broker.call", side_effect=calls or (lambda *a, **k: MISSING)),
		):
			return cwc.build({"connector": "github", "action": action, "args": inner})

	def test_free_text_is_masked_before_it_is_cut(self):
		pr = {
			"owner": "o",
			"repo": "r",
			"title": f"t {TOKEN}",
			"body": "x" * 3990 + " " + TOKEN,
			"head": "h",
			"base": "b",
		}
		card = self._card("create_pull_request", pr)
		self.assertNotIn("ghp_", json.dumps(card))
		merge = self._card(
			"merge_pull_request",
			{"owner": "o", "repo": "r", "pullNumber": 1, "commit_title": TOKEN, "commit_message": TOKEN},
			calls=lambda *a, **k: {"ok": False, "error": {"message": "x"}},
		)
		self.assertNotIn("ghp_", json.dumps(merge))
		issue = self._card(
			"issue_write", {"method": "create", "owner": "o", "repo": "r", "title": TOKEN, "body": TOKEN}
		)
		self.assertNotIn("ghp_", json.dumps(issue))
		push = self._card(
			"push_files",
			{
				"owner": "o",
				"repo": "r",
				"branch": "b",
				"message": TOKEN,
				"files": [{"path": "a", "content": "x"}],
			},
		)
		self.assertNotIn("ghp_", json.dumps(push))

	def test_a_secret_on_the_line_cut_is_still_masked(self):
		body = "".join(f"line {i}\n" for i in range(cwc.MAX_DIFF_LINES - 5)) + f"TOKEN={TOKEN}\n" * 10
		card = self._card(
			"push_files",
			{
				"owner": "o",
				"repo": "r",
				"branch": "b",
				"message": "m",
				"files": [{"path": "f", "content": body}],
			},
		)
		self.assertNotIn("ghp_", json.dumps(card))

	def test_an_unreadable_base_is_never_shown_as_a_new_file(self):
		inner = {
			"owner": "o",
			"repo": "r",
			"branch": "b",
			"message": "m",
			"files": [{"path": "f", "content": "x"}],
		}
		for resp in (
			{"ok": False, "error": {"code": "transport_error", "message": "Not Found upstream proxy"}},
			{"ok": True, "result": {"content": [{"type": "text", "text": "Resolved potential matches"}]}},
			{"ok": True, "result": "garbage"},
			None,
		):
			card = self._card("push_files", inner, calls=lambda *a, _r=resp, **k: _r)
			f = card["files"][0]
			self.assertEqual(
				(f["status"], f["diff_available"], f["diff_reason"]), ("unknown", False, "fetch_failed")
			)

	def test_no_argument_is_hidden(self):
		card = self._card(
			"create_pull_request",
			{
				"owner": "o",
				"repo": "r",
				"title": "t",
				"head": "h",
				"base": "b",
				"maintainer_can_modify": True,
			},
		)
		self.assertEqual({r["label"]: r["value"] for r in card["rows"]}, {"maintainer_can_modify": "true"})
		upd = self._card(
			"create_or_update_file",
			{
				"owner": "o",
				"repo": "r",
				"path": "p",
				"content": "c",
				"message": "m",
				"branch": "b",
				"sha": "abc",
			},
		)
		self.assertEqual([r["label"] for r in upd["rows"]], ["sha"])

	def test_push_files_shown_exactly_or_generic(self):
		base = {"owner": "o", "repo": "r", "branch": "b", "message": "m"}
		for files in (
			[{"path": "a", "content": "1"}, {"path": "a", "content": "2"}],
			[{"path": "a", "content": "1"}, "oops"],
			[{"path": "a", "content": "1", "mode": "100755"}],
			[{"path": "a", "content": 5}],
		):
			card = self._card("push_files", {**base, "files": files})
			self.assertNotIn("files_total", card)
			self.assertIn("files", {r["label"] for r in card["rows"]})

	def test_issue_write_method_is_exact(self):
		card = self._card("issue_write", {"method": "delete", "owner": "o", "repo": "r"})
		self.assertNotIn("issue", card)
		self.assertIn("method", {r["label"] for r in card["rows"]})
		self.assertEqual(
			self._card("issue_write", {"method": "update", "owner": "o", "repo": "r", "issue_number": 4})[
				"title"
			],
			"Update issue #4 in o/r",
		)

	def test_merge_card_carries_checks_and_reviews_and_fails_soft(self):
		def calls(connector, action, args=None, **kw):
			self.assertEqual(action, "pull_request_read")
			if args["method"] == "get_check_runs":
				runs = [
					{"name": "lint", "status": "completed", "conclusion": "success"},
					{"name": "test", "status": "completed", "conclusion": "failure"},
					{"name": "e2e", "status": "in_progress", "conclusion": None},
				]
				return {
					"ok": True,
					"result": {"content": [{"type": "text", "text": json.dumps({"check_runs": runs})}]},
				}
			if args["method"] == "get_reviews":
				revs = [
					{"user": {"login": "ann"}, "state": "CHANGES_REQUESTED"},
					{"user": {"login": "ann"}, "state": "APPROVED"},
					{"user": {"login": "bob"}, "state": "COMMENTED"},
				]
				return {"ok": True, "result": {"structuredContent": {"reviews": revs}}}
			return {"ok": False, "error": {"message": "no"}}

		card = self._card("merge_pull_request", {"owner": "o", "repo": "r", "pullNumber": 7}, calls=calls)
		checks, reviews = card["merge"]["checks"], card["merge"]["reviews"]
		self.assertEqual((checks["passed"], checks["failed"], checks["pending"]), (1, 1, 1))
		self.assertEqual((reviews["approved"], reviews["changes_requested"]), (1, 0))
		soft = self._card("merge_pull_request", {"owner": "o", "repo": "r", "pullNumber": 7})
		self.assertEqual(soft["merge"]["checks"], {"available": False})
		self.assertEqual(soft["title"], "Merge pull request #7 in o/r")


class TestGenericAndBinding(unittest.TestCase):
	def test_other_connector_rows_are_redacted(self):
		args = {
			"connector": "stripe",
			"action": "create_customer",
			"args": {"email": "a@b.test", "api_key": "sk_live_" + "x" * 24},
		}
		with patch.object(cwc, "_row", return_value=OTHER_ROW):
			card = cwc.build(args)
		rows = {r["label"]: r["value"] for r in card["rows"]}
		self.assertEqual(rows["email"], "a@b.test")
		self.assertNotIn("sk_live_", json.dumps(card))
		self.assertTrue(card["title"].startswith("call_connector"))

	def test_card_is_bound_to_the_sealed_args(self):
		args = _push([{"path": "a.py", "content": "x\n"}])
		with (
			patch.object(cwc, "_row", return_value=GITHUB_ROW),
			patch("jarvis.connectors.broker.call", return_value=MISSING),
		):
			card = cwc.build(args)
		row = {
			"name": "PA-1",
			"kind": "chat",
			"tool": "call_connector",
			"card": json.dumps(card),
			"preview": None,
			"summary": "s",
		}
		row["sealed_call"] = _seal.seal_call(row, args, None)
		# What Confirm unseals and runs is exactly what the card was built from ...
		self.assertEqual(cwc.args_sha256(_seal.unseal_call(row)["args"]), card["args_sha256"])
		# ... a different argument hashes differently ...
		changed = json.loads(json.dumps(args))
		changed["args"]["files"][0]["content"] = "y\n"
		self.assertNotEqual(cwc.args_sha256(changed), card["args_sha256"])
		# ... and a card edited after it was shown no longer unseals.
		edited = {**card, "title": "Something else"}
		row["card"] = json.dumps(edited)
		with self.assertRaises(_seal.SealError):
			_seal.unseal_call(row)


if __name__ == "__main__":
	unittest.main()
