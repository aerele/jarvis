import { afterEach, describe, expect, it, vi } from "vitest";
import { READY_EVERY_MS, READY_FOR_MS, waitForAgentChat } from "./agentStartLoop";

afterEach(() => vi.useRealTimers());

describe("waitForAgentChat", () => {
	it("asks every 3 s for up to 2 minutes", () => {
		expect(READY_EVERY_MS).toBe(3000);
		expect(READY_FOR_MS).toBe(120000);
	});

	it("resolves true as soon as an attempt opens the thread", async () => {
		vi.useFakeTimers();
		const attempt = vi.fn().mockResolvedValueOnce(false).mockResolvedValue(true);
		const p = waitForAgentChat(attempt);
		await vi.advanceTimersByTimeAsync(3000);
		expect(await p).toBe(true);
		expect(attempt).toHaveBeenCalledTimes(2);
	});

	it("gives up after the time and resolves false", async () => {
		vi.useFakeTimers();
		const attempt = vi.fn().mockResolvedValue(false);
		const p = waitForAgentChat(attempt, { forMs: 9000 });
		await vi.advanceTimersByTimeAsync(12000);
		expect(await p).toBe(false);
		expect(attempt.mock.calls.length).toBeGreaterThanOrEqual(3);
	});

	it("stops when told to", async () => {
		vi.useFakeTimers();
		let stop = false;
		const attempt = vi.fn().mockImplementation(async () => {
			stop = true;
			return false;
		});
		const p = waitForAgentChat(attempt, { shouldStop: () => stop });
		await vi.advanceTimersByTimeAsync(3000);
		expect(await p).toBe(false);
		expect(attempt).toHaveBeenCalledTimes(1);
	});
});
