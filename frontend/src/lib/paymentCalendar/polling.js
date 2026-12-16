// Shared by the snapshot, ledger and balances composables.
const POLL_DELAYS = [1000, 2000, 3000, 5000];
const HIDDEN_POLL_MS = 15000;

// Backoff for a job that is still queued or running; slower while the tab is hidden.
export function nextPollDelay(attempt) {
	if (document.hidden) return HIDDEN_POLL_MS;
	return POLL_DELAYS[Math.min(attempt, POLL_DELAYS.length - 1)];
}

// The part of an API failure that is safe to keep and show.
export function safeError(result) {
	return {
		code: result?.code || "internal_error",
		state: result?.state || "failed",
		retryable: result?.retryable !== false,
	};
}

// Payment Calendar v2 timing policy (contract section 7). The page and the list dialog share it.
export const STALL_MS = 5 * 60 * 1000;
export const REFRESH_MS = 15000;
export const OVERDUE_REFRESH_MS = 60000;
// Waits before the retries of a refresh that failed while figures are on the screen.
export const RETRY_DELAYS = [15000, 30000, 60000];
export const STALL_ERROR = {
	code: "temporarily_unavailable",
	state: "unavailable",
	retryable: true,
};

// Figures stay on screen while a refresh runs: ask again every 15 s, 60 s when the tab is hidden
// or the server says the refresh is overdue.
export function refreshDelay(data) {
	return data?.refresh_overdue || document.hidden ? OVERDUE_REFRESH_MS : REFRESH_MS;
}

// The wait before retry number `tries` (0 based) after a failed refresh; null when the budget is spent.
export function retryDelay(tries) {
	return RETRY_DELAYS[tries] ?? null;
}

export const isJobState = (data) => ["calculating", "preparing"].includes(data?.state);

// Follows one job (a "calculating" or "preparing" answer). `next(data)` returns the wait before the
// next read and whether that wait ends in "temporarily_unavailable": the client backstop for a job
// whose progress and queue flag have not changed for STALL_MS.
export function createJobTracker(now = () => Date.now()) {
	let last = null;
	let changedAt = now();
	let attempt = 0;
	return {
		reset() {
			last = null;
			attempt = 0;
		},
		next(data) {
			const job = data.job ?? {};
			const changed =
				last?.state !== data.state ||
				last.progress !== job.progress ||
				last.queued !== job.queued;
			if (!last || changed) changedAt = now();
			if (last?.state !== data.state || (job.progress ?? -1) > (last?.progress ?? -1)) {
				attempt = 0;
			}
			last = { state: data.state, progress: job.progress, queued: job.queued };
			const timeLeft = STALL_MS - (now() - changedAt);
			if (timeLeft <= 0) return { stall: true, delay: 0 };
			const delay = Math.max(job.retry_after_ms ?? 0, nextPollDelay(attempt++));
			return delay >= timeLeft ? { stall: true, delay: timeLeft } : { stall: false, delay };
		},
	};
}
