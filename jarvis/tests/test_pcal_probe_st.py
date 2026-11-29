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
from unittest import TestCase

import frappe

ROUND = "st2"
FUNCTION = "limits_at_guard_size"
KWARGS = {"wildcard_hook": False}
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
		summary = in_fresh_process(FUNCTION, out=out, **KWARGS)
		print(
			"PCAL_ST: " + json.dumps({"round": ROUND, "function": FUNCTION, "summary": summary}, default=str),
			flush=True,
		)
		self.assertTrue(summary.get("cleaned"), summary)
		self.assertTrue(summary["pass"], summary)  # the gate: no site-wide has_permission hook
