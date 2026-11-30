"""Scratch probe module (never in a PR): the guard-size timing run of S6 with the per-side figures printed (measure first).

The function runs in a fresh Python process (`in_fresh_process`) with a 1,800 s timeout: the CI runner process only
waits, and the child is not under the coverage tracer. `out` is a temporary folder outside any git work tree. The test
key is set on `frappe.conf` before the call and reaches the child as `PCAL_TEST_KEY`. Output lines:
`PCAL_ST:` (the summary and the wall time) and `PCAL_ST_OUT:` (the whole `out` file: per side the path, the outcome, the
router records with the fallback reason and the reader timings, the snapshot bytes), printed before any assert.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from unittest import TestCase

import frappe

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


def in_fresh_process(function: str, timeout_s: int = 1_800, **kwargs):
	done = subprocess.run(
		[sys.executable, "-c", HARNESS, frappe.local.site, os.path.abspath(frappe.local.sites_path), function]
		+ [json.dumps(kwargs)],
		capture_output=True,
		text=True,
		timeout=timeout_s,
		env={**os.environ, "PCAL_TEST_KEY": frappe.conf.get("encryption_key") or ""},
		check=False,
	)
	if done.returncode != 0:
		raise AssertionError(f"{function} failed ({done.returncode}):\n{done.stderr[-3000:]}")
	line = next(line for line in reversed(done.stdout.splitlines()) if line.startswith("RESULT:"))
	return json.loads(line[len("RESULT:") :])


def read_out(path: str) -> dict:
	"""The file the function wrote to `out`, or {}."""
	try:
		with open(path) as handle:
			return json.load(handle)
	except (OSError, ValueError):
		return {}


def measured(round_name: str, function: str, timeout_s: int = 1_800, **kwargs) -> dict | None:
	"""Run `function` in a fresh process and print its figures; a failure of the run is printed, never raised."""
	out = os.path.join(tempfile.mkdtemp(prefix="pcal-st-"), "run.json")
	started = time.monotonic()
	try:
		summary = in_fresh_process(function, timeout_s=timeout_s, out=out, **kwargs)
	except Exception as exc:
		line = {"round": round_name, "function": function, "elapsed_s": round(time.monotonic() - started, 1)}
		line["error"] = f"{type(exc).__name__}: {str(exc)[-1500:]}"
		print("PCAL_ST: " + json.dumps(line, default=str), flush=True)
		return None
	line = {"round": round_name, "function": function, "elapsed_s": round(time.monotonic() - started, 1)}
	print("PCAL_ST: " + json.dumps({**line, "summary": summary}, default=str), flush=True)
	print("PCAL_ST_OUT: " + json.dumps({**line, "out": read_out(out)}, default=str), flush=True)
	return summary


class _KeyedCase(TestCase):
	def setUp(self):
		previous = frappe.conf.get("encryption_key")
		frappe.conf["encryption_key"] = TEST_KEY

		def restore():
			if previous is None:
				frappe.conf.pop("encryption_key", None)
			else:
				frappe.conf["encryption_key"] = previous

		self.addCleanup(restore)


ROUND = "st2d"


class TestGuardSizeTiming(_KeyedCase):
	def test_the_guard_size_run(self):
		"""The st2 gate with the same assertions, after the figures are printed."""
		summary = measured(ROUND, "limits_at_guard_size", wildcard_hook=False)
		self.assertIsNotNone(summary, "the run failed; see the PCAL_ST line")
		self.assertTrue(summary.get("cleaned"), summary)
		self.assertTrue(summary["pass"], summary)  # the gate: no site-wide has_permission hook
