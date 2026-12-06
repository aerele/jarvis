import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ getAgentsPause: vi.fn(), setAgentsPause: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("frappe-ui", async () => ({
	...(await import("./frappeUiStubs.js")).stubs,
	toast: toasts,
}));

import AgentsPauseBar from "./AgentsPauseBar.vue";

const state = (extra = {}) => ({
	paused: false,
	paused_by: null,
	paused_by_name: null,
	can_change: true,
	...extra,
});
const handlers = {};
const socket = {
	on: (ev, fn) => (handlers[ev] = fn),
	off: vi.fn(),
};
const mountIt = async (s) => {
	api.getAgentsPause.mockResolvedValue(s);
	const w = mount(AgentsPauseBar, { global: { provide: { $socket: socket } } });
	await flushPromises();
	return w;
};

describe("AgentsPauseBar", () => {
	beforeEach(() => vi.clearAllMocks());

	it("shows the banner and the turn-on button while paused", async () => {
		const w = await mountIt(state({ paused: true, paused_by_name: "Asha" }));
		expect(w.find("[data-paused-banner]").text()).toBe("All agents are paused by Asha.");
		expect(w.find("[data-pause-toggle]").text()).toBe("Turn agents back on");
	});

	it("shows nothing to a person who cannot change it while agents are on", async () => {
		const w = await mountIt(state({ can_change: false }));
		expect(w.find("[data-pause-bar]").exists()).toBe(false);
	});

	it("shows only the banner to a person who cannot change it", async () => {
		const w = await mountIt(state({ paused: true, can_change: false }));
		expect(w.find("[data-paused-banner]").exists()).toBe(true);
		expect(w.find("[data-pause-toggle]").exists()).toBe(false);
	});

	it("pausing asks for a reason, sends it and toasts the stopped runs", async () => {
		api.setAgentsPause.mockResolvedValue(
			state({ paused: true, paused_by_name: "Me", changed: true, runs_stopped: 3 }),
		);
		const w = await mountIt(state());
		await w.find("[data-pause-toggle]").trigger("click");
		await w.find("input.fc").setValue("audit");
		await w.find("[data-pause-confirm]").trigger("click");
		await flushPromises();
		expect(api.setAgentsPause).toHaveBeenCalledWith(1, "audit");
		expect(toasts.success).toHaveBeenCalledWith("Stopped 3 runs.");
		expect(w.find("[data-paused-banner]").exists()).toBe(true);
	});

	it("turning back on needs no dialog and no toast for zero runs", async () => {
		api.setAgentsPause.mockResolvedValue(state({ changed: true, runs_stopped: 0 }));
		const w = await mountIt(state({ paused: true, paused_by_name: "Me" }));
		await w.find("[data-pause-toggle]").trigger("click");
		await flushPromises();
		expect(api.setAgentsPause).toHaveBeenCalledWith(0, "");
		expect(toasts.success).not.toHaveBeenCalled();
		expect(w.find("[data-paused-banner]").exists()).toBe(false);
	});

	it("reads the switch again on the realtime event", async () => {
		const w = await mountIt(state());
		api.getAgentsPause.mockResolvedValue(state({ paused: true, paused_by_name: "Zed" }));
		handlers.jarvis_agents_paused({ paused: true });
		await flushPromises();
		expect(w.find("[data-paused-banner]").text()).toContain("Zed");
	});
});
