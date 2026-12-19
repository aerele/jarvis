import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

const call = vi.fn();
vi.mock("frappe-ui", () => ({ call: (...a) => call(...a) }));

import { useNewChatWarmup } from "./useNewChatWarmup";

const flush = async (ms = 0) => {
	await vi.advanceTimersByTimeAsync(ms);
};

describe("useNewChatWarmup for a new agent's first chat", () => {
	beforeEach(() => {
		vi.useFakeTimers();
		call.mockReset();
	});
	afterEach(() => vi.useRealTimers());

	it("shows the loader while syncing, asks start (not status), and goes on to warming", async () => {
		// Breaks if the loader vanishes (an unknown state reads as finished) while the agent is
		// still syncing, or if the lost server-side warm-up start is never made up for.
		const w = useNewChatWarmup(ref("C1"));
		call
			.mockResolvedValueOnce({ state: "syncing", pushed: false })
			.mockResolvedValueOnce({ state: "syncing", pushed: true })
			.mockResolvedValue({ state: "warming" });
		w.begin("C1");
		await flush(10);
		expect(w.showLoader.value).toBe(true);
		expect(w.stages.value.map((s) => s.state)).toEqual(["done", "active", "todo", "todo"]);
		await flush(4000);
		expect(call.mock.calls[1][0]).toBe("jarvis.chat.new_chat_warmup.start");
		expect(w.stages.value.map((s) => s.state)).toEqual(["done", "done", "active", "todo"]);
		await flush(4000);
		expect(call.mock.calls[2][0]).toBe("jarvis.chat.new_chat_warmup.start");
		await flush(1000);
		expect(call.mock.calls[3][0]).toBe("jarvis.chat.new_chat_warmup.status");
		expect(w.stages.value.map((s) => s.state)).toEqual(["done", "done", "done", "active"]);
	});

	it("does not give up on the loader after the warm-up's 45 s while the push is still running", async () => {
		// Breaks if sync (about 25 s) plus warm-up (about 30 s) is cut off by one 45 s clock.
		const w = useNewChatWarmup(ref("C1"));
		call.mockResolvedValue({ state: "syncing", pushed: true });
		w.begin("C1");
		await flush(60000);
		expect(w.showLoader.value).toBe(true);
	});

	it("nudge asks at once when the realtime event arrives", async () => {
		// Breaks if the loader waits for its next 1 s tick after the server said the agent synced.
		const w = useNewChatWarmup(ref("C1"));
		call.mockResolvedValue({ state: "syncing", pushed: true });
		w.begin("C1");
		await flush(10);
		const before = call.mock.calls.length;
		w.nudge();
		await flush(0);
		expect(call.mock.calls.length).toBe(before + 1);
		// the pending tick was replaced, not doubled: one more answer, one more tick
		await flush(4000);
		expect(call.mock.calls.length).toBe(before + 2);
	});
});
