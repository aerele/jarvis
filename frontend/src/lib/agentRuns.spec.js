import { test, vi } from "vitest";
import assert from "node:assert/strict";

// frappe-ui's ESM entry does not resolve under vitest (see datetime.spec.js). agentRuns reads its
// stamps through utils/datetime, which imports it at module scope, so the stamps are parsed with
// the real dayjs here: a duration is a difference, the same in any zone.
vi.mock("frappe-ui", async () => {
	const dayjs = (await vi.importActual("dayjs")).default;
	return { dayjs, dayjsLocal: (d) => dayjs(d), getConfig: () => null };
});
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
	assert.equal(runStatusLabel("waiting_approval"), "Waiting for you");
	assert.equal(runStatusLabel("some_new_state"), "Some new state");
});
