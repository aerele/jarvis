// Display helpers for routine runs (RunDTO of the agents framework contract).
const STATUS_THEME = {
	queued: "gray",
	running: "blue",
	waiting_approval: "orange",
	completed: "green",
	failed: "red",
	stopped: "gray",
};
const STEP_THEME = { ok: "green", error: "red", skipped: "gray", waiting: "orange" };

export const runStatusTheme = (s) => STATUS_THEME[s] || "gray";
export const stepStatusTheme = (s) => STEP_THEME[s] || "gray";
const STATUS_LABEL = {
	queued: "Queued",
	running: "Running",
	waiting_approval: "Waiting for you",
	completed: "Completed",
	failed: "Failed",
	stopped: "Stopped",
};
export const runStatusLabel = (s) =>
	STATUS_LABEL[s] ||
	String(s || "")
		.replace(/_/g, " ")
		.replace(/^./, (c) => c.toUpperCase());

// How a run started (Run.trigger), in plain words. One map for the run view and the runs list.
const START_LABEL = {
	manual: "Run by hand",
	schedule: "On a schedule",
	document_event: "When a record changed",
	state_reached: "When a record reached a state",
	app_event: "When a connected app sent something",
	webhook: "When its web address was called",
	dry_run: "Test",
};
export const runStartLabel = (t) => START_LABEL[t] || "Started another way";

// Both stamps are naive site datetimes, so their difference needs no zone.
function ms(d) {
	if (!d) return null;
	const t = Date.parse(String(d).replace(" ", "T"));
	return Number.isNaN(t) ? null : t;
}

function spoken(totalSeconds) {
	const s = Math.max(0, Math.round(totalSeconds));
	if (s < 60) return `${s}s`;
	const m = Math.floor(s / 60);
	if (m < 60) return s % 60 ? `${m}m ${s % 60}s` : `${m}m`;
	const h = Math.floor(m / 60);
	return m % 60 ? `${h}h ${m % 60}m` : `${h}h`;
}

// "" while the run has no end yet.
export function runDuration(run) {
	const a = ms(run && run.started_at);
	const b = ms(run && run.finished_at);
	return a == null || b == null ? "" : spoken((b - a) / 1000);
}

export function stepDuration(step) {
	const v = step && step.duration_ms;
	if (v == null) return "";
	return v < 1000 ? `${v}ms` : spoken(v / 1000);
}
