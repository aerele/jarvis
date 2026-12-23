"""The work folder kept between uses (Amendments 30): open lists the kept folder and queues
its restore, close returns at once and the final save runs in the background, the periodic
save, limits, deletes, names, isolation between people, the sha256 checks, the purges and
the person's own list. The pool is faked (``FakeKeepPool``); the background jobs are run by
the tests themselves, so every step is visible."""

from __future__ import annotations

import hashlib
import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import frappe
from frappe.utils import add_days, now_datetime

from jarvis.agents import api_computer, computer, computer_fleet, computer_keep
from jarvis.chat import agent_persona, user_agents_api
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_computer import ComputerCase, FakePool

FILE_DT = computer_keep.FILE_DT


def sha(b: bytes) -> str:
	return hashlib.sha256(b).hexdigest()


class FakeKeepPool(FakePool):
	"""FakePool plus the kept-work-folder routes (pool design section 16)."""

	def __init__(self):
		super().__init__()
		self.work: dict[str, dict[str, tuple[bytes, float]]] = {}
		self.closing: set[str] = set()
		self.plans: dict[str, list] = {}
		self.reads: list[str] = []
		self.puts: list[tuple[str, str]] = []
		self.tamper: dict[str, bytes] = {}  # path -> bytes the read returns instead
		self.clock = 1000.0
		self.saving_previous = False
		self.pending: dict[str, set] = {}
		self.missing_code = "file_not_found"  # "not_found": an older pool, the same as a gone computer

	def put_file(self, lease, path, data):
		self.clock += 1
		self.work.setdefault(lease, {})[path] = (data, self.clock)

	def __call__(self, method, url, body, headers, timeout):
		parts = urlsplit(url)
		path = parts.path
		segs = path.split("/")
		if len(segs) >= 5 and segs[4] in ("closing", "work"):
			self.calls.append((method, path, body, headers, timeout))
			lease = segs[3]
			if lease not in self.leases:
				return 404, {"error": "not_found"}
			if segs[4] == "closing":
				self.closing.add(lease)
				return 200, {"state": "closing", "closing_reason": "closed"}
			if segs[5] == "manifest":
				files = [
					{"path": p, "size": len(d), "mtime": m, "sha256": sha(d)}
					for p, (d, m) in self.work.get(lease, {}).items()
				]
				gen = sha(json.dumps(sorted((f["path"], f["sha256"]) for f in files)).encode())[:32]
				return 200, {
					"state": "closing" if lease in self.closing else "ready",
					"generation": gen,
					"files": files,
					"skipped": [],
					"erp_copies": [],
					"truncated": False,
				}
			if segs[5] == "restore-plan":
				self.plans[lease] = list(body["paths"])
				self.pending.setdefault(lease, set()).update(body["paths"])
				return 200, {"restoring": len(body["paths"])}
		if len(segs) == 5 and segs[4] == "file" and body and body.get("op") in ("read", "write"):
			lease = segs[3]
			if lease in self.leases and lease not in self.closing:
				self.calls.append((method, path, body, headers, timeout))
				rel = body["path"][len("/work/") :] if body["path"].startswith("/work/") else body["path"]
				if rel in self.pending.get(lease, set()):
					# the real pool waits 10 s for a planned file, then says so
					return 409, {"error": "restoring"}
				if body["op"] == "write":
					self.put_file(lease, rel, __import__("base64").b64decode(body.get("b64") or ""))
					return 200, {"ok": True}
				if rel in self.work.get(lease, {}):
					data = self.work[lease][rel][0]
					return 200, {"b64": __import__("base64").b64encode(data).decode()}
				return 404, {"error": self.missing_code}
		if method == "GET" and len(segs) == 4 and segs[3] in self.closing:
			self.calls.append((method, path, body, headers, timeout))
			return 200, {"state": "closing", "closing_reason": "idle"}
		status, data = super().__call__(method, url, body, headers, timeout)
		if path == "/v1/computer/acquire" and status == 200 and self.saving_previous:
			data = {**data, "saving_previous": True}
		return status, data

	def fetch(self, url, headers, timeout, limit):
		parts = urlsplit(url)
		if "/work/file" not in parts.path:
			return super().fetch(url, headers, timeout, limit)
		lease = parts.path.split("/")[3]
		rel = parse_qs(parts.query)["path"][0]
		self.calls.append(("GET", parts.path, None, headers, timeout))
		self.reads.append(rel)
		if lease not in self.leases or rel not in self.work.get(lease, {}):
			return 404, b'{"error": "not_found"}', False
		data = self.tamper.get(rel, self.work[lease][rel][0])
		return 200, (data if len(data) <= limit else None), False

	def put(self, url, blob, headers, timeout):
		parts = urlsplit(url)
		lease = parts.path.split("/")[3]
		q = parse_qs(parts.query)
		rel, digest = q["path"][0], q["sha256"][0]
		self.calls.append(("PUT", parts.path, None, headers, timeout))
		if lease not in self.leases:
			return 404, {"error": "not_found"}
		if sha(blob) != digest:
			return 400, {"error": "sha_mismatch"}
		self.puts.append((lease, rel))
		self.pending.get(lease, set()).discard(rel)
		if rel in self.work.get(lease, {}):
			return 200, {"ok": True, "written": False}
		self.put_file(lease, rel, blob)
		return 200, {"ok": True, "written": True}


class KeepCase(ComputerCase):
	def setUp(self):
		super().setUp()
		frappe.conf["computer_keep"] = 1
		self.pool = FakeKeepPool()
		self._start(patch("jarvis.agents.computer._transport", self.pool))
		self._start(patch("jarvis.agents.computer._fetch_bytes", self.pool.fetch))
		self._start(patch("jarvis.agents.computer._put_bytes", self.pool.put))
		self._start(patch("jarvis.agents.computer_keep._commit_unit"))
		self._start(patch("jarvis.agents.computer_keep._fresh_read"))
		self._start(patch("jarvis.agents.computer_keep.time.sleep"))
		self.jobs: list[tuple[str, dict]] = []
		self._start(patch("frappe.enqueue", side_effect=self._record_job))
		self.addCleanup(self._drop_kept)

	def _record_job(self, method, **kwargs):
		self.jobs.append((method, kwargs))
		if method == "jarvis.agents.computer.release_lease":
			computer.release_lease(
				**{k: kwargs[k] for k in ("lease", "session", "host_url", "placement") if k in kwargs}
			)
		elif method == "jarvis.agents.computer_fleet.report_closed_job":
			computer_fleet.report_closed_job(kwargs["session"])

	def _drop_kept(self):
		for r in frappe.get_all(FILE_DT, fields=["name", "file"]):
			if r.file and frappe.db.exists("File", r.file):
				frappe.delete_doc("File", r.file, ignore_permissions=True, force=True)
		frappe.db.delete(FILE_DT)

	def queued(self, method: str) -> list[dict]:
		return [k for m, k in self.jobs if m == f"jarvis.agents.computer_keep.{method}"]

	def run_jobs(self):
		"""Run every queued keep job once, in order (the worker)."""
		jobs, self.jobs = self.jobs, []
		for m, k in jobs:
			if m.startswith("jarvis.agents.computer_keep."):
				getattr(computer_keep, m.rsplit(".", 1)[1])(
					**{a: v for a, v in k.items() if a in ("session", "files")}
				)

	def open_box(self, agent, user=OWNER):
		key = self.thread(agent, user)
		out = self.ok(self.call("computer_open", key))
		row = frappe.db.get_value(
			computer.SESSION,
			{"agent": agent.name, "person": user, "state": "ready"},
			["name", "lease"],
			as_dict=True,
		)
		return key, out, row

	def kept(self, agent, user=OWNER) -> dict:
		return {
			r.path: r
			for r in frappe.get_all(FILE_DT, filters={"agent": agent.name, "person": user}, fields=["*"])
		}

	def agent(self, **values):
		values.setdefault("computer_ask_first", 0)
		values.setdefault("computer_sites_mode", "any")
		return super().agent(**values)


class TestCloseAndSave(KeepCase):
	def test_close_returns_at_once_and_the_final_save_keeps_the_folder(self):
		agent = self.agent()
		key, _, row = self.open_box(agent)
		self.pool.put_file(row.lease, "report.csv", b"a,b\n1,2\n")
		self.pool.put_file(row.lease, "downloads/inv.txt", b"downloaded text")
		out = self.ok(self.call("computer_close", key))
		self.assertTrue(out["closed"])
		self.assertIn("kept for next time", out["note"])
		# The close asked the pool to hold the box; nothing was read or destroyed yet.
		self.assertIn(row.lease, self.pool.closing)
		self.assertEqual(self.pool.reads, [])
		self.assertNotIn(row.lease, self.deletes())
		self.assertEqual(len(self.queued("final_job")), 1)
		self.run_jobs()
		kept = self.kept(agent)
		self.assertEqual(set(kept), {"report.csv", "downloads/inv.txt"})
		f = frappe.db.get_value(
			"File", kept["report.csv"].file, ["owner", "is_private", "folder", "file_name"], as_dict=True
		)
		self.assertEqual((f.owner, f.is_private, f.file_name), (OWNER, 1, "report.csv"))
		self.assertTrue(f.folder.startswith("Home/Agent computer/"))
		self.assertEqual(kept["report.csv"].sha256, sha(b"a,b\n1,2\n"))
		self.assertIn(row.lease, self.deletes())  # destroyed after the save
		self.assertEqual(frappe.db.get_value(computer.SESSION, row.name, "keep_state"), "done")
		audit = frappe.get_all(computer.ACTION, filters={"action": "save_work"}, pluck="target")
		self.assertEqual(len(audit), 1)
		self.assertIn("saved 2 files", audit[0])
		self.assertNotIn("a,b", audit[0])

	def test_a_box_gone_before_the_final_save_is_marked_lost(self):
		agent = self.agent()
		key, _, row = self.open_box(agent)
		self.ok(self.call("computer_close", key))
		del self.pool.leases[row.lease]
		self.run_jobs()
		self.assertEqual(frappe.db.get_value(computer.SESSION, row.name, "keep_state"), "lost")

	def test_a_second_close_of_the_row_never_runs_the_final_save_again(self):
		agent = self.agent()
		key, _, row = self.open_box(agent)
		self.ok(self.call("computer_close", key))
		self.run_jobs()
		self.assertEqual(frappe.db.get_value(computer.SESSION, row.name, "keep_state"), "done")
		computer.close_row(row.name, "gone")  # a late request that saw it gone
		self.assertEqual(frappe.db.get_value(computer.SESSION, row.name, "keep_state"), "done")
		self.assertEqual(self.queued("final_job"), [])

	def test_a_file_this_site_refuses_is_not_kept_and_the_save_goes_on(self):
		agent = self.agent()
		_, _, row = self.open_box(agent)
		self.pool.put_file(row.lease, "broken.pdf", b"%PDF-1 not a real pdf")
		self.pool.put_file(row.lease, "ok.txt", b"fine")
		computer_keep.save(computer_keep._session(row.name), final=False)
		self.assertEqual(set(self.kept(agent)), {"ok.txt"})
		skipped = json.loads(frappe.db.get_value(computer.SESSION, row.name, "kept_skipped"))
		self.assertEqual(skipped, [{"path": "broken.pdf", "reason": "not_allowed"}])

	def test_keep_off_destroys_at_once_as_before(self):
		frappe.conf["computer_keep"] = 0
		agent = self.agent()
		key, _, row = self.open_box(agent)
		out = self.ok(self.call("computer_close", key))
		self.assertNotIn("note", out)
		self.assertIn(row.lease, self.deletes())
		self.assertEqual(self.queued("final_job"), [])


class TestPeriodicSave(KeepCase):
	def test_a_tick_saves_a_changed_folder_and_skips_an_unchanged_one(self):
		agent = self.agent()
		_, _, row = self.open_box(agent)
		self.pool.put_file(row.lease, "a.txt", b"one")
		frappe.db.set_value(computer.SESSION, row.name, "started_at", add_days(now_datetime(), -1))
		computer_keep.tick()
		self.assertEqual(len(self.queued("check_job")), 1)
		self.run_jobs()
		self.assertEqual(set(self.kept(agent)), {"a.txt"})
		self.assertEqual(self.pool.reads, ["a.txt"])
		# Five minutes on, nothing changed: one manifest call, no read.
		frappe.db.set_value(computer.SESSION, row.name, "kept_at", add_days(now_datetime(), -1))
		computer_keep.check_job(row.name)
		self.assertEqual(self.pool.reads, ["a.txt"])
		# A change is saved; only the changed file is read.
		self.pool.put_file(row.lease, "b.txt", b"two")
		frappe.db.set_value(computer.SESSION, row.name, "kept_at", add_days(now_datetime(), -1))
		computer_keep.check_job(row.name)
		self.assertEqual(self.pool.reads, ["a.txt", "b.txt"])

	def test_a_file_saved_for_the_person_reaches_the_kept_folder_at_once(self):
		agent = self.agent()
		key, _, row = self.open_box(agent)
		self.pool.put_file(row.lease, "downloads/report.xlsx", b"sheet")
		self.jobs.clear()
		self.ok(self.call("computer_save", key, path="downloads/report.xlsx"))
		# No wait for the 5-minute save: the Library lists the kept folder.
		self.assertEqual([j["session"] for j in self.queued("save_now_job")], [row.name])
		self.run_jobs()
		self.assertEqual(set(self.kept(agent)), {"downloads/report.xlsx"})

	def test_a_box_the_pool_is_holding_closes_the_row_and_queues_the_final_save(self):
		agent = self.agent()
		_, _, row = self.open_box(agent)
		self.pool.closing.add(row.lease)  # idle at the pool
		computer_keep.check_job(row.name)
		state = frappe.db.get_value(
			computer.SESSION, row.name, ["state", "close_reason", "keep_state"], as_dict=True
		)
		self.assertEqual((state.state, state.close_reason, state.keep_state), ("closed", "idle", "final"))
		self.assertEqual(len(self.queued("final_job")), 1)


class TestLimitsAndNames(KeepCase):
	def test_newest_first_within_the_limits_and_the_agent_is_told(self):
		frappe.conf.update({"computer_keep_max_files": 2})
		agent = self.agent()
		key, _, row = self.open_box(agent)
		for n in ("old.txt", "mid.txt", "new.txt"):
			self.pool.put_file(row.lease, n, n.encode())
		computer_keep.save(computer_keep._session(row.name), final=False)
		self.assertEqual(set(self.kept(agent)), {"mid.txt", "new.txt"})
		out = self.ok(self.call("computer_close", key))
		self.assertIn("old.txt", out["note"])
		self.assertIn("full", out["note"])
		# The next open says it too, in the open's answer (not as an error).
		_, opened, _ = self.open_box(agent)
		self.assertIn("old.txt", opened["not_kept"])

	def test_untrusted_names_are_refused(self):
		agent = self.agent()
		_, _, row = self.open_box(agent)
		for bad in ("CON.txt", "a/nul", "a\x07b", "trailing. ", "uploads/x.pdf"):
			self.pool.put_file(row.lease, bad, b"x")
		self.pool.put_file(row.lease, "Report.csv", b"1")
		self.pool.put_file(row.lease, "report.csv", b"2")
		computer_keep.save(computer_keep._session(row.name), final=False)
		self.assertEqual(len(self.kept(agent)), 1)  # one of the two case twins
		skipped = json.loads(frappe.db.get_value(computer.SESSION, row.name, "kept_skipped"))
		reasons = sorted(s["reason"] for s in skipped)
		self.assertEqual(reasons, ["bad_name"] * 5 + ["same_name"])

	def test_name_problem(self):
		ok = ("a.txt", "downloads/b.pdf", "deep/er/c.xlsx", "uploads")
		bad = ("", "../x", "/abs", "a//b", ".env", "x/.git/c", "CON", "lpt1.log", "a\\b", "x" * 256, "dot.")
		for p in ok:
			self.assertIsNone(computer_keep.name_problem(p), p)
		for p in bad:
			self.assertEqual(computer_keep.name_problem(p), "bad_name", p)

	def test_a_file_that_changed_during_the_read_is_not_kept_from_bad_bytes(self):
		agent = self.agent()
		_, _, row = self.open_box(agent)
		self.pool.put_file(row.lease, "a.txt", b"good")
		self.pool.tamper["a.txt"] = b"other bytes"
		computer_keep.save(computer_keep._session(row.name), final=False)
		self.assertEqual(self.kept(agent), {})
		# tried again on the next tick: the generation was not stamped
		self.assertFalse(frappe.db.get_value(computer.SESSION, row.name, "kept_generation"))


class TestDeletes(KeepCase):
	def saved_then_reopened(self, agent, files):
		key, _, row = self.open_box(agent)
		for p, d in files.items():
			self.pool.put_file(row.lease, p, d)
		self.ok(self.call("computer_close", key))
		self.run_jobs()
		key, _, row = self.open_box(agent)
		self.run_jobs()  # the restore
		return key, row

	def test_a_file_this_computer_deleted_leaves_the_kept_folder(self):
		agent = self.agent()
		_, row = self.saved_then_reopened(agent, {"a.txt": b"a", "b.txt": b"b", "c.txt": b"c"})
		del self.pool.work[row.lease]["a.txt"]
		computer_keep.save(computer_keep._session(row.name), final=False)
		self.assertEqual(set(self.kept(agent)), {"b.txt", "c.txt"})

	def test_an_empty_folder_is_a_lost_computer_not_deletes(self):
		agent = self.agent()
		_, row = self.saved_then_reopened(agent, {"a.txt": b"a", "b.txt": b"b", "c.txt": b"c"})
		self.pool.work[row.lease] = {}
		computer_keep.save(computer_keep._session(row.name), final=False)
		self.assertEqual(set(self.kept(agent)), {"a.txt", "b.txt", "c.txt"})
		target = frappe.get_all(
			computer.ACTION, filters={"action": "save_work"}, pluck="target", order_by="creation desc"
		)[0]
		self.assertIn("deletes held back", target)

	def test_a_file_never_in_this_computer_is_not_deleted(self):
		agent = self.agent()
		_, row = self.saved_then_reopened(agent, {"a.txt": b"a", "b.txt": b"b"})
		# b.txt never reached this computer (say its restore failed): not this computer's to drop.
		frappe.db.set_value(FILE_DT, self.kept(agent)["b.txt"].name, "last_session", "another")
		del self.pool.work[row.lease]["b.txt"]
		computer_keep.save(computer_keep._session(row.name), final=False)
		self.assertIn("b.txt", self.kept(agent))


class TestOpenAndRestore(KeepCase):
	def test_open_lists_the_kept_folder_and_restores_it_in_the_background(self):
		agent = self.agent()
		key, _, row = self.open_box(agent)
		self.pool.put_file(row.lease, "sales.xlsx", b"xlsx bytes")
		self.ok(self.call("computer_close", key))
		self.run_jobs()
		calls_before = len(self.pool.calls)
		key, opened, row2 = self.open_box(agent)
		self.assertEqual([f["path"] for f in opened["saved"]], ["sales.xlsx"])
		self.assertEqual(opened["restoring"], 1)
		# The open copies nothing itself: it only hands the pool the plan (one call).
		new = [(c[0], c[1]) for c in self.pool.calls[calls_before:]]
		self.assertEqual(
			[p for m, p in new if "/work/" in p], [f"/v1/computer/{row2.lease}/work/restore-plan"]
		)
		self.assertFalse([m for m, p in new if m == "PUT"])
		self.assertEqual(len(self.queued("restore_job")), 1)
		self.run_jobs()
		self.assertEqual(self.pool.plans[row2.lease], ["sales.xlsx"])
		self.assertEqual(self.pool.work[row2.lease]["sales.xlsx"][0], b"xlsx bytes")
		self.assertEqual(frappe.db.get_value(computer.SESSION, row2.name, "restore_state"), "done")
		self.assertEqual(self.kept(agent)["sales.xlsx"].last_session, row2.name)
		self.assertTrue(frappe.get_all(computer.ACTION, filters={"action": "restore_work", "ok": 1}))

	def test_a_kept_file_whose_bytes_changed_in_the_erp_is_not_restored(self):
		agent = self.agent()
		key, _, row = self.open_box(agent)
		self.pool.put_file(row.lease, "a.txt", b"original")
		self.ok(self.call("computer_close", key))
		self.run_jobs()
		frappe.db.set_value(FILE_DT, self.kept(agent)["a.txt"].name, "sha256", "0" * 64)
		_, _, row2 = self.open_box(agent)
		self.run_jobs()
		self.assertNotIn("a.txt", self.pool.work.get(row2.lease, {}))
		self.assertEqual(frappe.db.get_value(computer.SESSION, row2.name, "restore_state"), "done")
		target = frappe.get_all(computer.ACTION, filters={"action": "restore_work"}, pluck="target")[0]
		self.assertIn("failed the check", target)

	def test_restore_never_overwrites_what_the_computer_has(self):
		agent = self.agent()
		key, _, row = self.open_box(agent)
		self.pool.put_file(row.lease, "a.txt", b"kept")
		self.ok(self.call("computer_close", key))
		self.run_jobs()
		_, _, row2 = self.open_box(agent)
		self.pool.put_file(row2.lease, "a.txt", b"made before the restore")
		self.run_jobs()
		self.assertEqual(self.pool.work[row2.lease]["a.txt"][0], b"made before the restore")

	def test_saved_list_needs_no_computer(self):
		agent = self.agent()
		key, _, row = self.open_box(agent)
		self.pool.put_file(row.lease, "yesterday.xlsx", b"x" * 10)
		self.ok(self.call("computer_close", key))
		self.run_jobs()
		before = len(self.pool.calls)
		out = self.ok(self.call("computer_file", key, op="saved", path=""))
		self.assertEqual([(f["path"], f["size"]) for f in out["files"]], [("yesterday.xlsx", 10)])
		self.assertEqual(len(self.pool.calls), before)  # no pool call

	def test_the_persona_says_the_folder_is_kept(self):
		agent = self.agent()
		row = frappe.db.get_value(DOCTYPE, agent.name, "*", as_dict=True)
		self.assertIn(agent_persona.KEEP.strip(), agent_persona.computer_line(row))
		frappe.conf["computer_keep"] = 0
		self.assertNotIn(agent_persona.KEEP.strip(), agent_persona.computer_line(row))


class TestStopNote(KeepCase):
	"""The agent's own note about unfinished work comes back at the next open."""

	def write_note(self, agent, user, text):
		key, _, row = self.open_box(agent, user)
		self.pool.put_file(row.lease, computer_keep.STOP_NOTE, text)
		self.ok(self.call("computer_close", key))

	def test_each_person_of_a_shared_agent_gets_only_their_own_note_in_a_new_chat(self):
		agent = self.agent()
		self.share(agent, OTHER)
		self.write_note(agent, OWNER, b"Monday is saved. Tuesday is next.")
		self.run_jobs()
		_, theirs, _ = self.open_box(agent, OTHER)
		self.assertNotIn("last_time", theirs)
		_, mine, _ = self.open_box(agent, OWNER)
		self.assertEqual(mine["last_time"]["text"], "Monday is saved. Tuesday is next.")

	def test_a_note_that_may_be_old_is_never_handed_out_as_the_last_one(self):
		# Breaks if an open returns the kept copy while a newer one can exist: the last computer is
		# still being saved, or the computer is still open and the agent wrote in it since.
		agent = self.agent()
		self.write_note(agent, OWNER, b"old note")
		self.run_jobs()
		saving = computer_keep.after_open(agent.name, OWNER, "no-such-row", saving_previous=True)
		self.assertEqual(saving["last_time"], computer_keep.STOP_NOTE_READ)
		self.open_box(agent)
		_, reused, _ = self.open_box(agent)
		self.assertTrue(reused["reused"])
		self.assertEqual(reused["last_time"], computer_keep.STOP_NOTE_READ)


class TestIsolation(KeepCase):
	def test_a_shared_agent_keeps_each_persons_folder_apart(self):
		agent = self.agent()
		self.share(agent, OTHER)
		k1, _, r1 = self.open_box(agent, OWNER)
		k2, _, r2 = self.open_box(agent, OTHER)
		self.pool.put_file(r1.lease, "owner.txt", b"o")
		self.pool.put_file(r2.lease, "other.txt", b"x")
		self.ok(self.call("computer_close", k1))
		self.ok(self.call("computer_close", k2))
		self.run_jobs()
		self.assertEqual(set(self.kept(agent, OWNER)), {"owner.txt"})
		self.assertEqual(set(self.kept(agent, OTHER)), {"other.txt"})
		self.assertEqual(
			frappe.db.get_value("File", self.kept(agent, OTHER)["other.txt"].file, "owner"), OTHER
		)
		# The owner's list, the agent's saved op and a restore show only their own files.
		k1, opened, r1 = self.open_box(agent, OWNER)
		self.assertEqual([f["path"] for f in opened["saved"]], ["owner.txt"])
		self.run_jobs()
		self.assertNotIn("other.txt", self.pool.work.get(r1.lease, {}))
		with _as(OWNER):
			listed = api_computer.list_saved_files(agent.name)["data"]
		self.assertEqual([f["path"] for f in listed["files"]], ["owner.txt"])
		theirs = self.kept(agent, OTHER)["other.txt"].name
		with _as(OWNER), self.assertRaises(frappe.DoesNotExistError):
			api_computer.delete_saved_file(agent.name, theirs)
		self.assertIn("other.txt", self.kept(agent, OTHER))
		# The rows are server state: the owner cannot read the other person's row.
		self.assertFalse(
			frappe.has_permission(FILE_DT, "read", doc=frappe.get_doc(FILE_DT, theirs), user=OWNER)
		)


class TestPurges(KeepCase):
	def keep_one(self, agent, user=OWNER):
		key, _, row = self.open_box(agent, user)
		self.pool.put_file(row.lease, f"{user}.txt", b"x")
		self.ok(self.call("computer_close", key))
		self.run_jobs()
		return self.kept(agent, user)[f"{user}.txt"].file

	def test_the_person_deletes_a_kept_file(self):
		agent = self.agent()
		fname = self.keep_one(agent)
		name = next(iter(self.kept(agent).values())).name
		with _as(OWNER):
			out = api_computer.delete_saved_file(agent.name, name)["data"]
		self.assertEqual(out["count"], 0)
		self.assertFalse(frappe.db.exists("File", fname))

	def test_start_over_keeps_the_folder_and_saves_the_open_computer_first(self):
		"""Owner 2026-12-02: Start over keeps the kept work folder."""
		agent = self.agent()
		fname = self.keep_one(agent)
		key, _, row = self.open_box(agent)
		self.run_jobs()  # the restore
		self.pool.put_file(row.lease, "made-today.txt", b"new")
		with _as(OWNER):
			user_agents_api.reset_user_agent_chat(agent.name)
		self.assertEqual(
			frappe.db.get_value(computer.SESSION, row.name, ["state", "keep_state"]), ("closed", "final")
		)
		self.assertEqual([k["session"] for k in self.queued("final_job")], [row.name])
		self.run_jobs()
		self.assertEqual(set(self.kept(agent)), {f"{OWNER}.txt", "made-today.txt"})
		self.assertTrue(frappe.db.exists("File", fname))
		self.assertIn(row.lease, self.deletes())

	def test_unshare_purges_only_that_persons_folder(self):
		agent = self.agent()
		self.share(agent, OTHER)
		self.keep_one(agent, OWNER)
		self.keep_one(agent, OTHER)
		self.share(agent)  # no longer shared
		self.assertEqual(self.kept(agent, OTHER), {})
		self.assertEqual(len(self.kept(agent, OWNER)), 1)

	def test_agent_delete_purges_everyone(self):
		agent = self.agent()
		self.keep_one(agent)
		with _as(OWNER):
			frappe.delete_doc(DOCTYPE, agent.name)
		self.assertEqual(frappe.get_all(FILE_DT, filters={"agent": agent.name}), [])

	def test_a_save_running_during_a_purge_stops(self):
		agent = self.agent()
		_, _, row = self.open_box(agent)
		self.pool.put_file(row.lease, "a.txt", b"a")
		session = computer_keep._session(row.name)
		computer_keep.purge(agent=agent.name, person=OWNER)
		computer_keep.save(session, final=False)
		self.assertEqual(self.kept(agent), {})

	def test_retention_purges_an_unused_folder_only(self):
		agent = self.agent()
		self.keep_one(agent)
		computer_keep.purge_unused()
		self.assertEqual(len(self.kept(agent)), 1)
		frappe.db.set_value(
			FILE_DT, next(iter(self.kept(agent).values())).name, "used_at", add_days(now_datetime(), -31)
		)
		computer_keep.purge_unused()
		self.assertEqual(self.kept(agent), {})


class TestAccessAtStoreTime(KeepCase):
	"""Security review: a final save is stored only for a person who may still use the agent at
	the moment of storing; the same check on restore."""

	def test_unshare_and_sites_change_in_one_save(self):
		agent = self.agent()
		self.share(agent, OTHER)
		k1, _, r1 = self.open_box(agent, OWNER)
		k2, _, r2 = self.open_box(agent, OTHER)
		self.pool.put_file(r1.lease, "owner.txt", b"o")
		self.pool.put_file(r2.lease, "other.txt", b"x")
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, agent.name)
			doc.computer_sites = "example.org"
			doc.visibility = "Private"
			doc.set("access", [])
			doc.save()
		states = {
			p: frappe.db.get_value(computer.SESSION, r, "keep_state")
			for p, r in ((OWNER, r1.name), (OTHER, r2.name))
		}
		self.assertEqual(states, {OWNER: "final", OTHER: "skip"})
		self.assertEqual([k["session"] for k in self.queued("final_job")], [r1.name])
		self.run_jobs()
		self.assertEqual(set(self.kept(agent, OWNER)), {"owner.txt"})
		self.assertEqual(self.kept(agent, OTHER), {})
		self.assertIn(r2.lease, self.deletes())  # their box goes without a save

	def test_a_pending_final_save_of_someone_unshared_with_no_files_stores_nothing(self):
		agent = self.agent()
		self.share(agent, OTHER)
		k2, _, r2 = self.open_box(agent, OTHER)
		self.pool.put_file(r2.lease, "other.txt", b"x")
		self.ok(self.call("computer_close", k2))  # final queued, not run yet; no file rows
		self.assertEqual(self.kept(agent, OTHER), {})
		self.share(agent)  # unshared before the job runs
		self.assertEqual(frappe.db.get_value(computer.SESSION, r2.name, "keep_state"), "skip")
		self.run_jobs()
		self.assertEqual(self.kept(agent, OTHER), {})
		self.assertEqual(frappe.get_all(FILE_DT, filters={"person": OTHER}), [])

	def test_a_disabled_user_gets_no_final_save(self):
		agent = self.agent()
		self.share(agent, OTHER)
		k2, _, r2 = self.open_box(agent, OTHER)
		self.pool.put_file(r2.lease, "other.txt", b"x")
		self.ok(self.call("computer_close", k2))
		frappe.db.set_value("User", OTHER, "enabled", 0)
		self.addCleanup(frappe.db.set_value, "User", OTHER, "enabled", 1)
		self.run_jobs()  # the final job re-checks access before storing
		self.assertEqual(self.kept(agent, OTHER), {})
		self.assertEqual(frappe.db.get_value(computer.SESSION, r2.name, "keep_state"), "skip")
		self.assertIn(r2.lease, self.deletes())

	def test_restore_checks_access_again(self):
		agent = self.agent()
		self.share(agent, OTHER)
		k2, _, r2 = self.open_box(agent, OTHER)
		self.pool.put_file(r2.lease, "other.txt", b"x")
		self.ok(self.call("computer_close", k2))
		self.run_jobs()
		_, _, r3 = self.open_box(agent, OTHER)
		frappe.db.set_value("User", OTHER, "enabled", 0)
		self.addCleanup(frappe.db.set_value, "User", OTHER, "enabled", 1)
		self.run_jobs()
		self.assertEqual(self.pool.plans[r3.lease], [])  # nothing sent into the box
		self.assertNotIn("other.txt", self.pool.work.get(r3.lease, {}))

	def test_switching_the_agent_off_keeps_the_folders_but_stores_nothing_new(self):
		agent = self.agent()
		k1, _, r1 = self.open_box(agent)
		self.pool.put_file(r1.lease, "a.txt", b"a")
		self.ok(self.call("computer_close", k1))
		self.run_jobs()
		_, _, r2 = self.open_box(agent)
		self.run_jobs()
		self.pool.put_file(r2.lease, "b.txt", b"b")
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, agent.name)
			doc.enabled = 0
			doc.save()
		self.run_jobs()
		self.assertEqual(set(self.kept(agent)), {"a.txt"})  # kept, nothing new stored

	def test_a_reopen_during_the_last_save_restores_after_it(self):
		agent = self.agent()
		self.pool.saving_previous = True
		_, opened, row = self.open_box(agent)
		self.assertEqual(opened["restoring"], 1)  # nothing kept yet, still restored after the save
		self.run_jobs()
		self.assertEqual(self.pool.plans[row.lease], [])  # the empty plan releases the pool's wait


class TestReopenWhileTheCopyIsLate(KeepCase):
	"""Live defect 2026-12-02: "Open your computer again and read /work/hello.txt" about 30 s after
	the close; the restore job ran 29 s late (a busy worker). The pool answered the read 404
	``not_found`` (the same answer as a gone computer), the site closed the computer ("gone"), and
	the late job then restored nothing. Here the job is never run inside the turn (late)."""

	def kept_hello(self, agent):
		key, _, row = self.open_box(agent)
		self.pool.put_file(row.lease, "hello.txt", b"hello\n")
		self.ok(self.call("computer_close", key))
		self.run_jobs()
		self.assertEqual(set(self.kept(agent)), {"hello.txt"})

	def reopen_without_jobs(self, agent):
		key, opened, row = self.open_box(agent)
		self.jobs = [j for j in self.jobs if "restore_job" not in j[0]]  # the job is late
		return key, opened, row

	def test_the_exact_sequence_reads_the_file_and_never_closes(self):
		agent = self.agent()
		self.kept_hello(agent)
		key, opened, row = self.reopen_without_jobs(agent)
		self.assertEqual(opened["restoring"], 1)
		self.assertEqual(self.pool.plans[row.lease], ["hello.txt"])  # the plan went at open
		out = self.ok(self.call("computer_file", key, op="read", path="/work/hello.txt"))
		self.assertEqual(out["text"], "hello\n")  # copied in this request
		state = frappe.db.get_value(computer.SESSION, row.name, ["state", "keep_state"], as_dict=True)
		self.assertEqual((state.state, state.keep_state or ""), ("ready", ""))
		self.assertEqual(self.kept(agent)["hello.txt"].last_session, row.name)

	def test_a_file_that_cannot_be_copied_yet_says_still_copying_and_the_computer_stays(self):
		agent = self.agent()
		self.kept_hello(agent)
		key, _, row = self.reopen_without_jobs(agent)
		with patch("jarvis.agents.computer_keep.restore_one"):  # the inline copy did not happen
			out = self.ok(self.call("computer_file", key, op="read", path="hello.txt"))
		self.assertEqual(out["message"], computer.RESTORING)
		self.assertEqual(computer.RESTORING, "Your files are still being copied back. Try again in a moment.")
		self.assertNotIn("closed", out)
		self.assertEqual(frappe.db.get_value(computer.SESSION, row.name, "state"), "ready")

	def test_a_missing_file_is_not_a_gone_computer(self):
		agent = self.agent()
		key, _, row = self.open_box(agent)
		out = self.ok(self.call("computer_file", key, op="read", path="nope.txt"))
		self.assertEqual(out["message"], computer.FILE_MISSING)
		self.assertNotIn("closed", out)
		self.assertEqual(frappe.db.get_value(computer.SESSION, row.name, "state"), "ready")
		# an older pool answers "not_found" for both: the site asks the computer
		self.pool.missing_code = "not_found"
		out = self.ok(self.call("computer_file", key, op="read", path="nope.txt"))
		self.assertEqual(out["message"], computer.FILE_MISSING)
		self.assertEqual(frappe.db.get_value(computer.SESSION, row.name, "state"), "ready")

	def test_a_computer_gone_minutes_after_the_open_does_not_say_idle(self):
		agent = self.agent()
		key, _, row = self.open_box(agent)
		del self.pool.leases[row.lease]
		out = self.ok(self.call("computer_file", key, op="read", path="nope.txt"))
		self.assertEqual((out["message"], out["closed"]), (computer.STOPPED, True))
		self.assertNotIn("idle", out["message"])

	def test_a_save_after_a_restore_that_never_ran_drops_nothing(self):
		agent = self.agent()
		self.kept_hello(agent)
		key, _, row = self.reopen_without_jobs(agent)
		self.ok(self.call("computer_close", key))  # the box still has an empty folder
		self.jobs = [j for j in self.jobs if "restore_job" not in j[0]]
		self.run_jobs()  # the final save of an empty folder
		self.assertEqual(set(self.kept(agent)), {"hello.txt"})

	def test_the_copy_state_never_stays_restoring(self):
		agent = self.agent()
		self.kept_hello(agent)
		key, _, row = self.reopen_without_jobs(agent)
		self.ok(self.call("computer_close", key))
		computer_keep.restore_job(row.name)  # the late job finds the computer gone
		self.assertEqual(frappe.db.get_value(computer.SESSION, row.name, "restore_state"), "failed")

	def test_the_tick_requeues_a_late_copy_and_clears_a_closed_one(self):
		agent = self.agent()
		self.kept_hello(agent)
		_, _, row = self.reopen_without_jobs(agent)
		frappe.db.set_value(computer.SESSION, row.name, "started_at", add_days(now_datetime(), -1))
		self.jobs = []
		computer_keep.tick()
		self.assertEqual([k["session"] for k in self.queued("restore_job")], [row.name])
		self.assertEqual([k.get("queue") for m, k in self.jobs if m.endswith("restore_job")], ["long"])
		frappe.db.set_value(computer.SESSION, row.name, "state", "closed")
		computer_keep.tick()
		self.assertEqual(frappe.db.get_value(computer.SESSION, row.name, "restore_state"), "failed")

	def test_the_restore_job_runs_on_the_long_queue(self):
		agent = self.agent()
		self.kept_hello(agent)
		self.jobs = []
		self.open_box(agent)
		self.assertEqual([k.get("queue") for m, k in self.jobs if m.endswith("restore_job")], ["long"])
