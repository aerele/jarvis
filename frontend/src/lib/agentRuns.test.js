import { test } from "node:test";
import assert from "node:assert/strict";
import { runDuration, stepDuration, runStatusTheme, runStatusLabel } from "./agentRuns.js";

test("run duration reads from the two stamps", () => {
	assert.equal(
		runDuration({ started_at: "2026-11-27 09:00:00", finished_at: "2026-11-27 09:01:30" }),
		"1m 30s"
	);
	assert.equal(
		runDuration({ started_at: "2026-11-27 09:00:00", finished_at: "2026-11-27 09:00:05" }),
		"5s"
	);
	assert.equal(
		runDuration({ started_at: "2026-11-27 09:00:00", finished_at: "2026-11-27 11:05:00" }),
		"2h 5m"
	);
	assert.equal(runDuration({ started_at: "2026-11-27 09:00:00", finished_at: null }), "");
});

test("step duration keeps milliseconds under a second", () => {
	assert.equal(stepDuration({ duration_ms: 30 }), "30ms");
	assert.equal(stepDuration({ duration_ms: 1200 }), "1s");
	assert.equal(stepDuration({}), "");
});

test("status themes and labels", () => {
	assert.equal(runStatusTheme("failed"), "red");
	assert.equal(runStatusTheme("nope"), "gray");
	assert.equal(runStatusLabel("waiting_approval"), "waiting approval");
});
