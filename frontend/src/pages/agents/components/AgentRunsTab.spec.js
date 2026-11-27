import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ listAgentRuns: vi.fn(), retryRun: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);
vi.mock("./RoutineRunDrawer.vue", () => ({
	default: {
		name: "RoutineRunDrawer",
		props: ["modelValue", "run"],
		emits: ["retried"],
		template: `<div v-if="modelValue" class="drawer" :data-run="run && run.name"><button class="retry" @click="$emit('retried', { name: 'new1' })" /></div>`,
	},
}));

import AgentRunsTab from "./AgentRunsTab.vue";

const run = (name, status, extra = {}) => ({
	name,
	routine: "r1",
	routine_title: "Overdue chase",
	status,
	trigger: "manual",
	started_at: "2026-11-27 09:00:00",
	finished_at: "2026-11-27 09:01:30",
	error: "",
	steps: [],
	...extra,
});

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	api.listAgentRuns.mockResolvedValue([run("run1", "completed"), run("run2", "failed")]);
});

describe("AgentRunsTab", () => {
	it("lists the last 50 runs with status, trigger and duration", async () => {
		const w = mount(AgentRunsTab, { props: { agent: { name: "a1" } } });
		await flushPromises();
		expect(api.listAgentRuns).toHaveBeenCalledWith("a1", 50);
		expect(w.findAll(".row")).toHaveLength(2);
		expect(w.find(".row[data-name='run2']").text()).toContain("Failed");
		expect(w.find(".row[data-name='run1']").text()).toContain("manual");
		expect(w.find(".row[data-name='run1']").text()).toContain("1m 30s");
	});

	it("shows the routine title column", async () => {
		const w = mount(AgentRunsTab, { props: { agent: { name: "a1" } } });
		await flushPromises();
		expect(w.find(".row[data-name='run1']").text()).toContain("Overdue chase");
	});

	it("opens the drawer for a clicked run", async () => {
		const w = mount(AgentRunsTab, { props: { agent: { name: "a1" } } });
		await flushPromises();
		await w.find(".row[data-name='run2']").trigger("click");
		expect(w.find(".drawer").attributes("data-run")).toBe("run2");
	});

	it("reloads after a retry", async () => {
		const w = mount(AgentRunsTab, { props: { agent: { name: "a1" } } });
		await flushPromises();
		await w.find(".row[data-name='run2']").trigger("click");
		await w.find(".retry").trigger("click");
		await flushPromises();
		expect(api.listAgentRuns).toHaveBeenCalledTimes(2);
	});

	it("shows an empty state with no runs", async () => {
		api.listAgentRuns.mockResolvedValue([]);
		const w = mount(AgentRunsTab, { props: { agent: { name: "a1" } } });
		await flushPromises();
		expect(w.text()).toContain("No runs yet");
	});

	it("marks a run that waits for approval with a Waiting for you badge", async () => {
		api.listAgentRuns.mockResolvedValue([
			run("run1", "completed"),
			run("run3", "waiting_approval"),
		]);
		const w = mount(AgentRunsTab, { props: { agent: { name: "a1" } } });
		await flushPromises();
		expect(w.find("[data-name='run3']").text()).toContain("Waiting for you");
		expect(w.find("[data-name='run1']").text()).not.toContain("Waiting for you");
	});

	it("shows one status badge on a waiting run, in plain words", async () => {
		api.listAgentRuns.mockResolvedValue([
			run("r1", "queued"),
			run("r2", "running"),
			run("r3", "waiting_approval"),
			run("r4", "completed"),
			run("r5", "failed"),
			run("r6", "stopped"),
		]);
		const w = mount(AgentRunsTab, { props: { agent: { name: "a1" } } });
		await flushPromises();
		const labels = ["Queued", "Running", "Waiting for you", "Completed", "Failed", "Stopped"];
		labels.forEach((label, i) => {
			const badges = w.findAll(`.row[data-name='r${i + 1}'] .cell-status .badge`);
			expect(badges.map((b) => b.text())).toEqual([label]);
		});
	});

	it("reloads the list when the run view closes, not on every change", async () => {
		const w = mount(AgentRunsTab, { props: { agent: { name: "a1" } } });
		await flushPromises();
		await w.find(".row[data-name='run1']").trigger("click");
		api.listAgentRuns.mockClear();
		const drawer = w.findComponent({ name: "RoutineRunDrawer" });
		drawer.vm.$emit("changed", run("run1", "stopped"));
		await flushPromises();
		expect(api.listAgentRuns).not.toHaveBeenCalled();
		drawer.vm.$emit("update:modelValue", false);
		await flushPromises();
		expect(api.listAgentRuns).toHaveBeenCalled();
	});
});
