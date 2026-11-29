import { describe, it, expect, vi, beforeEach } from "vitest";
import fs from "node:fs";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ listAgentRuns: vi.fn(), getRun: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);
vi.mock("./RoutineRunDrawer.vue", () => ({
	default: {
		name: "RoutineRunDrawer",
		props: ["modelValue", "run"],
		template: `<div v-if="modelValue" class="drawer" :data-run="run && run.name" />`,
	},
}));

import AgentRunsSection from "./AgentRunsSection.vue";

const run = (name, status = "completed", extra = {}) => ({
	name,
	routine: "r1",
	routine_title: `Routine ${name}`,
	status,
	trigger: "manual",
	started_at: "2026-11-27 09:00:00",
	finished_at: "2026-11-27 09:01:00",
	steps: [],
	...extra,
});
const mountSection = () => mount(AgentRunsSection, { props: { agent: { name: "a1" } } });

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	api.getRun.mockImplementation(async (n) => run(n));
});

describe("AgentRunsSection", () => {
	it("puts the routines between Waiting for you and Recent runs", async () => {
		api.listAgentRuns.mockResolvedValue([run("w1", "waiting_approval")]);
		const w = mount(AgentRunsSection, {
			props: { agent: { name: "a1" } },
			slots: { routines: "<div data-section='routines' />" },
		});
		await flushPromises();
		const order = w
			.findAll("[data-section]")
			.map((n) => n.attributes("data-section"))
			.filter((n) => n !== "runs");
		expect(order).toEqual(["waiting", "routines", "recent"]);
	});

	it("rows use a frappe-ui Button around the Badge, no hand-rolled button", () => {
		const src = fs.readFileSync("src/pages/agents/components/AgentRunsSection.vue", "utf8");
		expect(src.slice(0, src.indexOf("<script"))).not.toMatch(/<button/);
	});

	it("hides Waiting for you when no run waits", async () => {
		api.listAgentRuns.mockResolvedValue([run("r1"), run("r2", "failed")]);
		const w = mountSection();
		await flushPromises();
		expect(w.find("[data-section='waiting']").exists()).toBe(false);
		expect(w.text()).toContain("Recent runs");
	});

	it("lists the runs in waiting_approval first, and a row opens the run view (read again)", async () => {
		api.listAgentRuns.mockResolvedValue([run("r1"), run("w1", "waiting_approval")]);
		const w = mountSection();
		await flushPromises();
		const waiting = w.find("[data-section='waiting']");
		expect(waiting.find("h3").text()).toBe("Waiting for you");
		expect(waiting.findAll("[data-run]").map((r) => r.attributes("data-run"))).toEqual(["w1"]);
		await waiting.find("[data-run='w1']").trigger("click");
		await flushPromises();
		expect(api.getRun).toHaveBeenCalledWith("w1");
		expect(w.find(".drawer").attributes("data-run")).toBe("w1");
	});

	it("shows the last 5 runs, and See all opens the list in a Dialog", async () => {
		const many = Array.from({ length: 8 }, (_, i) => run("r" + i));
		api.listAgentRuns.mockResolvedValue(many);
		const w = mountSection();
		await flushPromises();
		expect(w.find("[data-section='recent']").findAll("[data-run]")).toHaveLength(5);
		expect(w.find(".dialog").exists()).toBe(false);
		await w.find("[data-label='See all']").trigger("click");
		expect(w.find(".dialog").exists()).toBe(true);
		expect(w.findAll(".dialog .row")).toHaveLength(8);
	});

	it("has no See all with five runs or fewer", async () => {
		api.listAgentRuns.mockResolvedValue([run("r1")]);
		const w = mountSection();
		await flushPromises();
		expect(w.find("[data-label='See all']").exists()).toBe(false);
	});

	it("says there are no runs yet", async () => {
		api.listAgentRuns.mockResolvedValue([]);
		const w = mountSection();
		await flushPromises();
		expect(w.text()).toContain("No runs yet.");
	});

	it("reads the list again after the run view closes", async () => {
		api.listAgentRuns.mockResolvedValue([run("r1")]);
		const w = mountSection();
		await flushPromises();
		await w.find("[data-run='r1']").trigger("click");
		await flushPromises();
		api.listAgentRuns.mockClear();
		w.findComponent({ name: "RoutineRunDrawer" }).vm.$emit("update:modelValue", false);
		await flushPromises();
		expect(w.find(".drawer").exists()).toBe(false);
		expect(api.listAgentRuns).toHaveBeenCalledTimes(1);
	});
});
