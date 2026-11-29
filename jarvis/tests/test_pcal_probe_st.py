"""Scratch probe module (never in a PR): the guard-size timing run of S6 (plan 5.3, sT), one function per round.

The function runs in a fresh Python process (`in_fresh_process`, below) with a 1,800 s timeout: the CI runner
process only waits, and the child is not under the coverage tracer. `out` is a temporary folder outside any git
work tree. The test key is set on `frappe.conf` before the call and reaches the child as `PCAL_TEST_KEY`. The summary is
printed as one `PCAL_ST:` line. Fixtures are raw-inserted in a savepoint of the child and rolled back there.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from unittest import TestCase

import frappe

ROUND = "st1"
FUNCTION = "timing_guard_size"
KWARGS = {"vouchers": 10000, "ledger_rows": 100000}
TEST_KEY = "t" * 44
HARNESS = (
	"import json, os, sys, frappe\n"
	"frappe.init(sys.argv[1], sites_path=sys.argv[2])\n"
	"frappe.connect()\n"
	"if os.environ.get('PCAL_TEST_KEY'): frappe.conf['encryption_key'] = os.environ['PCAL_TEST_KEY']\n"
	"from jarvis.tests import payment_calendar_reader_acceptance as acceptance\n"
	"kwargs = json.loads(sys.argv[4])\n"
	"print('RESULT:' + json.dumps(getattr(acceptance, sys.argv[3])(**kwargs), default=str))\n"
)


def in_fresh_process(function: str, **kwargs):
	done = subprocess.run(
		[sys.executable, "-c", HARNESS, frappe.local.site, os.path.abspath(frappe.local.sites_path), function]
		+ [json.dumps(kwargs)],
		capture_output=True,
		text=True,
		timeout=1_800,
		env={**os.environ, "PCAL_TEST_KEY": frappe.conf.get("encryption_key") or ""},
		check=False,
	)
	if done.returncode != 0:
		raise AssertionError(f"{function} failed ({done.returncode}):\n{done.stderr[-3000:]}")
	line = next(line for line in reversed(done.stdout.splitlines()) if line.startswith("RESULT:"))
	return json.loads(line[len("RESULT:") :])


def read_out(path: str) -> dict:
	"""The file the function wrote to `out` (it holds the fixture seconds and the memory stages), or {}."""
	try:
		with open(path) as handle:
			return json.load(handle)
	except (OSError, ValueError):
		return {}


class TestGuardSizeTiming(TestCase):
	def setUp(self):
		previous = frappe.conf.get("encryption_key")
		frappe.conf["encryption_key"] = TEST_KEY

		def restore():
			if previous is None:
				frappe.conf.pop("encryption_key", None)
			else:
				frappe.conf["encryption_key"] = previous

		self.addCleanup(restore)

	def test_the_guard_size_run(self):
		out = os.path.join(tempfile.mkdtemp(prefix="pcal-st-"), "run.json")
		started = time.monotonic()
		summary = in_fresh_process(FUNCTION, out=out, **KWARGS)
		elapsed = round(time.monotonic() - started, 1)
		detail = read_out(out)
		line = {
			"round": ROUND,
			"function": FUNCTION,
			"elapsed_s": elapsed,
			"summary": summary,
			"memory_mb": detail.get("memory_mb"),
			"fixture": detail.get("fixture"),
		}
		print("PCAL_ST: " + json.dumps(line, default=str), flush=True)
		self.assertTrue(summary.get("cleaned"), summary)
		# A reader that refuses at once gives short times: every read must have been served, with its control total.
		self.assertTrue(summary["served"], summary)
		self.assertTrue(summary["control_passed"], summary)
		for side, data in summary["per_side"].items():
			self.assertTrue(
				all(o == "served" for o in data["today_outcomes"]), (side, data["today_outcomes"])
			)
		self.assertTrue(summary["no_regression"], summary)
