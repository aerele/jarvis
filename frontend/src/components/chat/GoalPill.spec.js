import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ getChatGoal: vi.fn(), endChatGoal: vi.fn() }));
vi.mock("@/api/userAgents", () => api);
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("frappe-ui", async () => ({
	...(await import("@/pages/agents/components/frappeUiStubs.js")).stubs,
	toast: toasts,
}));

import GoalPill from "./GoalPill.vue";

const goalOf = (status, text = "Ship the report") => ({ goal: { text, status } });
const mountIt = async (goal, props = {}) => {
	api.getChatGoal.mockResolvedValue(goal);
	const w = mount(GoalPill, { props: { conversation: "C1", canEnd: true, ...props } });
	await flushPromises();
	return w;
};
const openIt = async (w) => {
	await w.find("[data-goal-badge]").trigger("click");
	await flushPromises();
};

beforeEach(() => {
	vi.clearAllMocks();
});

describe("GoalPill", () => {
	it("is hidden when there is no goal", async () => {
		const w = await mountIt({ goal: null });
		expect(w.find("[data-goal-pill]").exists()).toBe(false);
	});

	it.each([
		["active", "Goal: in progress"],
		["paused", "Goal: paused"],
		["blocked", "Goal: stuck"],
		["complete", "Goal: done"],
	])("says %s in plain words", async (status, words) => {
		const w = await mountIt(goalOf(status));
		expect(w.find("[data-goal-badge]").text()).toBe(words);
	});

	it("shows the text and one line per status", async () => {
		const w = await mountIt(goalOf("paused"));
		await openIt(w);
		expect(w.find("[data-goal-text]").text()).toBe("Ship the report");
		expect(w.find("[data-goal-line]").text()).toBe("It is paused. End it, then ask again.");
	});

	it("has no line for a finished goal and offers Clear", async () => {
		const w = await mountIt(goalOf("complete"));
		await openIt(w);
		expect(w.find("[data-goal-line]").exists()).toBe(false);
		expect(w.find("[data-goal-end]").attributes("data-label")).toBe("Clear");
	});

	it("gives the owner End goal and not a person it is shared with", async () => {
		const owner = await mountIt(goalOf("active"));
		await openIt(owner);
		expect(owner.find("[data-goal-end]").attributes("data-label")).toBe("End goal");
		const sharee = await mountIt(goalOf("active"), { canEnd: false });
		await openIt(sharee);
		expect(sharee.find("[data-goal-text]").exists()).toBe(true);
		expect(sharee.find("[data-goal-end]").exists()).toBe(false);
	});

	it("End goal removes the pill and says so", async () => {
		api.endChatGoal.mockResolvedValue({ ok: true });
		const w = await mountIt(goalOf("blocked"));
		await openIt(w);
		await w.find("[data-goal-end]").trigger("click");
		await flushPromises();
		expect(api.endChatGoal).toHaveBeenCalledWith("C1");
		expect(w.find("[data-goal-pill]").exists()).toBe(false);
		expect(toasts.success).toHaveBeenCalledWith("Goal ended.");
	});

	it("shows the reason when the goal cannot be ended, and keeps the pill", async () => {
		api.endChatGoal.mockResolvedValue({ ok: false, reason: "The agent is not reachable." });
		const w = await mountIt(goalOf("paused"));
		await openIt(w);
		await w.find("[data-goal-end]").trigger("click");
		await flushPromises();
		expect(toasts.error).toHaveBeenCalledWith("The agent is not reachable.");
		expect(w.find("[data-goal-badge]").exists()).toBe(true);
	});

	it("disables the button while the call runs", async () => {
		let done;
		api.endChatGoal.mockReturnValue(new Promise((r) => (done = r)));
		const w = await mountIt(goalOf("paused"));
		await openIt(w);
		await w.find("[data-goal-end]").trigger("click");
		expect(w.find("[data-goal-end]").attributes("disabled")).toBeDefined();
		done({ ok: true });
		await flushPromises();
	});

	it("makes no call without a conversation", async () => {
		const w = await mountIt(goalOf("active"), { conversation: "" });
		expect(api.getChatGoal).not.toHaveBeenCalled();
		expect(w.find("[data-goal-pill]").exists()).toBe(false);
	});

	it("reads again when a turn ends, not when it starts", async () => {
		const w = await mountIt(goalOf("active"));
		expect(api.getChatGoal).toHaveBeenCalledTimes(1);
		await w.setProps({ busy: true });
		expect(api.getChatGoal).toHaveBeenCalledTimes(1);
		api.getChatGoal.mockResolvedValue(goalOf("complete"));
		await w.setProps({ busy: false });
		await flushPromises();
		expect(api.getChatGoal).toHaveBeenCalledTimes(2);
		expect(w.find("[data-goal-badge]").text()).toBe("Goal: done");
	});

	it("keeps the pill when a later read could not reach the agent, and reads once more", async () => {
		vi.useFakeTimers();
		const w = await mountIt(goalOf("active"));
		await w.setProps({ busy: true });
		api.getChatGoal.mockResolvedValue({ goal: null, unknown: true });
		await w.setProps({ busy: false });
		await flushPromises();
		expect(w.find("[data-goal-badge]").text()).toBe("Goal: in progress");
		api.getChatGoal.mockResolvedValue(goalOf("paused"));
		vi.advanceTimersByTime(10000);
		await flushPromises();
		expect(api.getChatGoal).toHaveBeenCalledTimes(3);
		expect(w.find("[data-goal-badge]").text()).toBe("Goal: paused");
		vi.useRealTimers();
	});

	it("keeps the pill when a later read throws, and reads once more", async () => {
		vi.useFakeTimers();
		const w = await mountIt(goalOf("active"));
		await w.setProps({ busy: true });
		api.getChatGoal.mockRejectedValue(new Error("429"));
		await w.setProps({ busy: false });
		await flushPromises();
		expect(w.find("[data-goal-badge]").text()).toBe("Goal: in progress");
		expect(toasts.error).not.toHaveBeenCalled();
		api.getChatGoal.mockResolvedValue(goalOf("paused"));
		vi.advanceTimersByTime(10000);
		await flushPromises();
		expect(api.getChatGoal).toHaveBeenCalledTimes(3);
		expect(w.find("[data-goal-badge]").text()).toBe("Goal: paused");
		vi.useRealTimers();
	});

	it("stays silent when the read fails", async () => {
		api.getChatGoal.mockRejectedValue(new Error("boom"));
		const w = mount(GoalPill, { props: { conversation: "C1", canEnd: true } });
		await flushPromises();
		expect(w.find("[data-goal-pill]").exists()).toBe(false);
		expect(toasts.error).not.toHaveBeenCalled();
	});
});

describe("ChatView wiring", () => {
	it("mounts the pill for an agent chat only", async () => {
		const fs = await import("node:fs");
		const src = fs.readFileSync("src/views/ChatView.vue", "utf8");
		expect(src).toContain('v-if="agentMode && currentId"');
		expect(src).toMatch(/<GoalPill[^>]*:conversation="currentId"/s);
	});
});
