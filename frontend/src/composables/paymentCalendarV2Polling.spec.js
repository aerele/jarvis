import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { report } from "@/lib/errorReporter";
import { pollPaymentCalendar } from "./paymentCalendarV2Polling";

vi.mock("@/lib/errorReporter", () => ({ report: vi.fn() }));

const result = (state, progress, extra = {}) => ({
	ok: true,
	data: { state, job: { progress, queued: false, retry_after_ms: 1000 }, ...extra },
});

beforeEach(() => {
	vi.useFakeTimers();
	vi.spyOn(document, "hidden", "get").mockReturnValue(false);
});

afterEach(() => {
	vi.useRealTimers();
	vi.restoreAllMocks();
	vi.mocked(report).mockClear();
});

describe("Payment Calendar v2 polling", () => {
	it("backs off while a job is steady, then starts again at the server delay when progress rises", async () => {
		const read = vi
			.fn()
			.mockResolvedValueOnce(result("calculating", 10))
			.mockResolvedValueOnce(result("calculating", 10))
			.mockResolvedValueOnce(
				result("calculating", 30, {
					job: { progress: 30, queued: false, retry_after_ms: 1400 },
				})
			)
			.mockResolvedValue(result("ready"));
		const receive = vi.fn();
		pollPaymentCalendar(read, receive, () => true);
		await vi.advanceTimersByTimeAsync(3000);
		expect(read.mock.calls).toEqual([[true], [false], [false]]);
		await vi.advanceTimersByTimeAsync(1399);
		expect(read).toHaveBeenCalledTimes(3);
		await vi.advanceTimersByTimeAsync(1);
		expect(read).toHaveBeenCalledTimes(4);
		expect(receive.mock.lastCall[0].state).toBe("ready");
		await vi.advanceTimersByTimeAsync(60000);
		expect(read).toHaveBeenCalledTimes(4);
	});

	it("ends a stalled job but slows and keeps polling an overdue refresh", async () => {
		const read = vi.fn().mockResolvedValue(result("preparing", 10));
		const receive = vi.fn();
		pollPaymentCalendar(read, receive, () => true);
		await vi.advanceTimersByTimeAsync(5 * 60000);
		expect(receive.mock.lastCall[1].code).toBe("temporarily_unavailable");

		const refresh = vi
			.fn()
			.mockResolvedValue(result("refreshing", null, { refresh_overdue: true }));
		const stop = pollPaymentCalendar(refresh, receive, () => true);
		await vi.advanceTimersByTimeAsync(59999);
		expect(refresh).toHaveBeenCalledTimes(1);
		await vi.advanceTimersByTimeAsync(240001);
		expect(refresh).toHaveBeenCalledTimes(6);
		expect(receive.mock.lastCall[0].state).toBe("refreshing");
		stop();
	});

	it("drops responses from a disposed read", async () => {
		let resolve;
		const read = vi.fn(
			() =>
				new Promise((done) => {
					resolve = done;
				})
		);
		const receive = vi.fn();
		const stop = pollPaymentCalendar(read, receive, () => true);
		stop();
		resolve(result("refreshing", null));
		await vi.advanceTimersByTimeAsync(60000);
		expect(receive).not.toHaveBeenCalled();
		expect(read).toHaveBeenCalledTimes(1);
	});

	describe("a refresh that fails while figures are on the screen", () => {
		const fail = { ok: false, code: "network_error", state: "failed", retryable: true };

		it("keeps the figures and retries after 15, 30 and 60 s, then stops", async () => {
			vi.setSystemTime(new Date("2026-12-05T10:00:00Z"));
			const read = vi.fn().mockResolvedValue(fail);
			const receive = vi.fn();
			pollPaymentCalendar(read, receive, () => true, { holdsData: () => true });
			await vi.advanceTimersByTimeAsync(0);
			expect(receive).toHaveBeenLastCalledWith(
				null,
				expect.objectContaining({ code: "network_error" }),
				true
			);
			await vi.advanceTimersByTimeAsync(14999);
			expect(read).toHaveBeenCalledTimes(1);
			await vi.advanceTimersByTimeAsync(1);
			expect(read).toHaveBeenCalledTimes(2);
			await vi.advanceTimersByTimeAsync(30000);
			expect(read).toHaveBeenCalledTimes(3);
			await vi.advanceTimersByTimeAsync(60000);
			expect(read).toHaveBeenCalledTimes(4);
			await vi.advanceTimersByTimeAsync(10 * 60000);
			expect(read).toHaveBeenCalledTimes(4);
			expect(
				receive.mock.calls.every(([data, , kept]) => data === null && kept === true)
			).toBe(true);
		});

		it("clears the failure count when a read works", async () => {
			const read = vi
				.fn()
				.mockResolvedValueOnce(fail)
				.mockResolvedValueOnce(result("refreshing"))
				.mockResolvedValue(fail);
			const receive = vi.fn();
			pollPaymentCalendar(read, receive, () => true, { holdsData: () => true });
			await vi.advanceTimersByTimeAsync(15000);
			expect(receive.mock.calls[1][0].state).toBe("refreshing");
			// The next failure starts the schedule again at 15 s.
			await vi.advanceTimersByTimeAsync(15000);
			expect(read).toHaveBeenCalledTimes(3);
			await vi.advanceTimersByTimeAsync(15000);
			expect(read).toHaveBeenCalledTimes(4);
		});

		it("shows the error when there is nothing to keep, or when the failure cannot be retried", async () => {
			const receive = vi.fn();
			pollPaymentCalendar(
				() => Promise.resolve(fail),
				receive,
				() => true,
				{
					holdsData: () => false,
				}
			);
			await vi.advanceTimersByTimeAsync(0);
			expect(receive).toHaveBeenCalledWith(
				null,
				expect.objectContaining({ code: "network_error" })
			);
			expect(receive.mock.calls[0]).toHaveLength(2);
			const forbidden = {
				ok: false,
				code: "forbidden",
				state: "forbidden",
				retryable: false,
			};
			const again = vi.fn();
			pollPaymentCalendar(
				() => Promise.resolve(forbidden),
				again,
				() => true,
				{
					holdsData: () => true,
				}
			);
			await vi.advanceTimersByTimeAsync(0);
			expect(again.mock.calls[0]).toHaveLength(2);
			expect(vi.getTimerCount()).toBe(0);
		});
	});

	it("reads again at once when the tab comes back while it waits for a slow refresh", async () => {
		const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
		const read = vi.fn().mockResolvedValue(result("refreshing", null));
		const stop = pollPaymentCalendar(read, vi.fn(), () => true);
		await vi.advanceTimersByTimeAsync(1000);
		expect(read).toHaveBeenCalledTimes(1);
		hidden.mockReturnValue(false);
		document.dispatchEvent(new Event("visibilitychange"));
		await vi.advanceTimersByTimeAsync(0);
		expect(read).toHaveBeenCalledTimes(2);
		stop();
		document.dispatchEvent(new Event("visibilitychange"));
		await vi.advanceTimersByTimeAsync(0);
		expect(read).toHaveBeenCalledTimes(2);
	});

	it("does not start a second read when the tab comes back during one", async () => {
		let resolve;
		const read = vi.fn(
			() =>
				new Promise((done) => {
					resolve = done;
				})
		);
		pollPaymentCalendar(read, vi.fn(), () => true);
		document.dispatchEvent(new Event("visibilitychange"));
		await vi.advanceTimersByTimeAsync(0);
		expect(read).toHaveBeenCalledTimes(1);
		resolve(result("ready"));
	});

	it("reports a job that makes no progress for five minutes, and ends it", async () => {
		vi.setSystemTime(new Date("2026-12-05T10:00:00Z"));
		const receive = vi.fn();
		pollPaymentCalendar(
			() => Promise.resolve(result("calculating", 42)),
			receive,
			() => true
		);
		await vi.advanceTimersByTimeAsync(5 * 60000 - 1);
		expect(receive.mock.calls.every(([, issue]) => issue === null)).toBe(true);
		expect(report).not.toHaveBeenCalled();
		await vi.advanceTimersByTimeAsync(1);
		expect(receive).toHaveBeenLastCalledWith(
			null,
			expect.objectContaining({ code: "temporarily_unavailable", retryable: true })
		);
		expect(report).toHaveBeenCalledTimes(1);
		expect(vi.getTimerCount()).toBe(0);
	});
});
