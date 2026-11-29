import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { waitForAgentSync } from "./agentSync";

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

const dto = (status) => ({ name: "a", sync: { status } });

describe("waitForAgentSync", () => {
	it("asks every 3 s until the agent is Synced", async () => {
		const fetchAgent = vi
			.fn()
			.mockResolvedValueOnce(dto("Pending"))
			.mockResolvedValueOnce(dto("Pending"))
			.mockResolvedValue(dto("Synced"));
		const seen = [];
		const p = waitForAgentSync(fetchAgent, { onAgent: (d) => seen.push(d.sync.status) });
		await vi.advanceTimersByTimeAsync(6100);
		expect(await p).toBe("ready");
		expect(fetchAgent).toHaveBeenCalledTimes(3);
		expect(seen).toEqual(["Pending", "Pending", "Synced"]);
	});

	it("gives up after 2 minutes", async () => {
		const fetchAgent = vi.fn().mockResolvedValue(dto("Pending"));
		const p = waitForAgentSync(fetchAgent);
		await vi.advanceTimersByTimeAsync(125000);
		expect(await p).toBe("timeout");
		expect(fetchAgent.mock.calls.length).toBeGreaterThan(30);
	});

	it("reports a failed sync at once", async () => {
		const p = waitForAgentSync(vi.fn().mockResolvedValue(dto("Failed")));
		expect(await p).toBe("failed");
	});

	it("a failed read is asked again, not a failure", async () => {
		const fetchAgent = vi
			.fn()
			.mockRejectedValueOnce(new Error("net"))
			.mockResolvedValue(dto("Synced"));
		const p = waitForAgentSync(fetchAgent);
		await vi.advanceTimersByTimeAsync(3100);
		expect(await p).toBe("ready");
	});

	it("stops when told to", async () => {
		let stop = false;
		const p = waitForAgentSync(vi.fn().mockResolvedValue(dto("Pending")), {
			shouldStop: () => stop,
		});
		await vi.advanceTimersByTimeAsync(100);
		stop = true;
		await vi.advanceTimersByTimeAsync(3100);
		expect(await p).toBe("stopped");
	});
});
