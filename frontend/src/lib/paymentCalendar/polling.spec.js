import { afterEach, describe, expect, it, vi } from "vitest";
import {
	createJobTracker,
	isJobState,
	nextPollDelay,
	OVERDUE_REFRESH_MS,
	REFRESH_MS,
	refreshDelay,
	retryDelay,
	safeError,
	STALL_MS,
} from "./polling";

describe("safeError", () => {
	it("keeps only the code, state and retryable flag", () => {
		expect(
			safeError({ code: "worker_busy", state: "busy", retryable: false, trace: "x" })
		).toEqual({
			code: "worker_busy",
			state: "busy",
			retryable: false,
		});
	});
	it("falls back to a retryable internal error", () => {
		expect(safeError(undefined)).toEqual({
			code: "internal_error",
			state: "failed",
			retryable: true,
		});
	});
});

describe("nextPollDelay", () => {
	afterEach(() => vi.restoreAllMocks());
	it("backs off 1, 2, 3 then 5 seconds", () => {
		expect([0, 1, 2, 3, 4, 40].map(nextPollDelay)).toEqual([
			1000, 2000, 3000, 5000, 5000, 5000,
		]);
	});
	it("polls every 15 seconds while the tab is hidden", () => {
		vi.spyOn(document, "hidden", "get").mockReturnValue(true);
		expect(nextPollDelay(0)).toBe(15000);
	});
});

describe("Payment Calendar v2 timing policy (contract section 7)", () => {
	afterEach(() => vi.restoreAllMocks());

	it("refreshes every 15 s and every 60 s when overdue or hidden", () => {
		expect(refreshDelay({ state: "refreshing" })).toBe(REFRESH_MS);
		expect(REFRESH_MS).toBe(15000);
		expect(refreshDelay({ refresh_overdue: true })).toBe(OVERDUE_REFRESH_MS);
		vi.spyOn(document, "hidden", "get").mockReturnValue(true);
		expect(refreshDelay({ state: "refreshing" })).toBe(60000);
	});

	it("retries a failed refresh after 15, 30 and 60 s, then stops", () => {
		expect([0, 1, 2, 3].map(retryDelay)).toEqual([15000, 30000, 60000, null]);
	});

	it("knows the two job states", () => {
		expect(["calculating", "preparing"].map((state) => isJobState({ state }))).toEqual([
			true,
			true,
		]);
		expect(["ready", "refreshing", undefined].map((state) => isJobState({ state }))).toEqual([
			false,
			false,
			false,
		]);
		expect(isJobState(null)).toBe(false);
	});

	describe("job tracker", () => {
		const job = (progress, extra = {}) => ({
			state: "calculating",
			job: { progress, queued: false, ...extra },
		});

		it("backs off while a job is steady, and starts again when progress rises", () => {
			vi.spyOn(document, "hidden", "get").mockReturnValue(false);
			const tracker = createJobTracker(() => 0);
			const delays = [10, 10, 10, 30, 30].map(
				(progress) => tracker.next(job(progress)).delay
			);
			expect(delays).toEqual([1000, 2000, 3000, 1000, 2000]);
		});

		it("waits for the longer of the server delay and the backoff", () => {
			vi.spyOn(document, "hidden", "get").mockReturnValue(false);
			const tracker = createJobTracker(() => 0);
			expect(tracker.next(job(10, { retry_after_ms: 4000 })).delay).toBe(4000);
			expect(tracker.next(job(10, { retry_after_ms: 500 })).delay).toBe(2000);
		});

		it("ends a job whose progress and queue flag stay the same for the stall time", () => {
			vi.spyOn(document, "hidden", "get").mockReturnValue(false);
			let now = 0;
			const tracker = createJobTracker(() => now);
			expect(tracker.next(job(10))).toEqual({ stall: false, delay: 1000 });
			now = STALL_MS - 5000;
			expect(tracker.next(job(10))).toEqual({ stall: false, delay: 2000 });
			now = STALL_MS - 500;
			// The next wait would pass the limit: wait until the limit, then end the job.
			expect(tracker.next(job(10))).toEqual({ stall: true, delay: 500 });
			now = STALL_MS;
			expect(tracker.next(job(10))).toEqual({ stall: true, delay: 0 });
		});

		it("counts a change of the queue flag as progress", () => {
			let now = 0;
			const tracker = createJobTracker(() => now);
			tracker.next(job(0, { queued: true }));
			now = STALL_MS - 1;
			tracker.next(job(0, { queued: false }));
			now = STALL_MS + 1000;
			expect(tracker.next(job(0, { queued: false })).stall).toBe(false);
		});

		it("forgets the job after reset", () => {
			vi.spyOn(document, "hidden", "get").mockReturnValue(false);
			const tracker = createJobTracker(() => 0);
			tracker.next(job(10));
			tracker.next(job(10));
			tracker.reset();
			expect(tracker.next(job(10)).delay).toBe(1000);
		});

		it("says the stall limit is 5 minutes", () => {
			expect(STALL_MS).toBe(300000);
		});
	});
});
