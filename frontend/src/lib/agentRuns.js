import { toLocalMs } from "@/utils/datetime";

// Display helpers for routine runs (RunDTO of the agents framework contract).
const STATUS_THEME = {
	queued: "gray",
	running: "blue",
	waiting_approval: "orange",
	waiting_agent: "orange",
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
	waiting_agent: "Waiting for an agent",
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

// ---- The Runs view of the agent panel (rows from api_run_view.list_run_view) ----------------------
const sameDay = (a, b) =>
	a.getFullYear() === b.getFullYear() &&
	a.getMonth() === b.getMonth() &&
	a.getDate() === b.getDate();

// "9:00 am"
export const clockWords = (d) => {
	const t = toLocalMs(d);
	return t == null
		? ""
		: new Date(t)
				.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" })
				.replace(/\s?([AP])M$/i, (_m, c) => ` ${c.toLowerCase()}m`);
};

// "Today" | "Yesterday" | "12 Dec"
export function dayLabel(d, now = new Date()) {
	const t = toLocalMs(d);
	if (t == null) return "";
	const day = new Date(t);
	if (sameDay(day, now)) return "Today";
	if (sameDay(day, new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1)))
		return "Yesterday";
	return day.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
}

// "48 s", "1 min", "2 h": the run's length in words, "" while it has none
export function lengthWords(seconds) {
	if (seconds == null) return "";
	const s = Math.max(0, Math.round(seconds));
	if (s < 60) return `${s} s`;
	const m = Math.round(s / 60);
	return m < 60 ? `${m} min` : `${Math.round(m / 60)} h`;
}

// "12 s ago"
export function startedAgo(d, now = new Date()) {
	const t = toLocalMs(d);
	if (t == null) return "";
	const s = Math.max(0, Math.round((now.getTime() - t) / 1000));
	if (s < 60) return `${s} s ago`;
	const m = Math.round(s / 60);
	return m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`;
}

// The sub line of a row: "9:00 am · 3 drafts made · 48 s", "Failed · Gmail sign-in has ended",
// "Running · started 12 s ago". A practice run starts with "Done".
export function runSub(run, now = new Date()) {
	const join = (...parts) => parts.filter(Boolean).join(" · ");
	if (run.status === "failed") return join("Failed", run.outcome);
	if (run.status === "running")
		return join("Running", `started ${startedAgo(run.started_at, now)}`);
	if (run.status === "waiting") return join(clockWords(run.started_at), "Waiting for you");
	if (run.status === "stopped") return join(clockWords(run.started_at), "Stopped");
	if (run.kind === "practice") return join("Done", run.outcome, lengthWords(run.duration_s));
	return join(clockWords(run.started_at), run.outcome, lengthWords(run.duration_s));
}

// [{label, runs}] newest day first, the runs in the order given
export function groupRuns(runs, now = new Date()) {
	const groups = [];
	for (const r of runs) {
		const label = dayLabel(r.started_at, now);
		const last = groups[groups.length - 1];
		if (last && last.label === label) last.runs.push(r);
		else groups.push({ label, runs: [r] });
	}
	return groups;
}

// The line under View runs: "Last run 9:00 am, done"
export function lastRunLine(runs) {
	const r = runs && runs[0];
	if (!r) return "";
	const word = {
		done: "done",
		failed: "failed",
		running: "running",
		waiting: "waiting for you",
		stopped: "stopped",
	}[r.status];
	return `Last run ${clockWords(r.started_at)}${word ? `, ${word}` : ""}`;
}

// "Today 9:00 am · 48 s" under a run's name
export function runWhen(run, now = new Date()) {
	if (run.status === "running") return `Started ${startedAgo(run.started_at, now)}`;
	const parts = [
		`${dayLabel(run.started_at, now)} ${clockWords(run.started_at)}`.trim(),
		lengthWords(run.duration_s),
	];
	return parts.filter(Boolean).join(" · ");
}
