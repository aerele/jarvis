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
	it("puts Needs you above the slot (the tabs and their views)", async () => {
		api.listAgentRuns.mockResolvedValue([run("w1", "waiting_approval")]);
		const w = mount(AgentRunsSection, {
			props: { agent: { name: "a1" } },
			slots: { default: "<div data-section='routines' />" },
		});
		await flushPromises();
		const order = w
			.findAll("[data-section]")
			.map((n) => n.attributes("data-section"))
			.filter((n) => n !== "runs");
		expect(order).toEqual(["needs-you", "routines"]);
	});

	it("uses frappe-ui Buttons, no hand-rolled button", () => {
		const src = fs.readFileSync("src/pages/agents/components/AgentRunsSection.vue", "utf8");
		expect(src.slice(0, src.indexOf("<script"))).not.toMatch(/<button/);
	});

	it("hides Needs you when no run waits, and has no Recent runs list", async () => {
		api.listAgentRuns.mockResolvedValue([run("r1"), run("r2", "failed")]);
		const w = mountSection();
		await flushPromises();
		expect(w.find("[data-section='needs-you']").exists()).toBe(false);
		expect(w.find("[data-section='recent']").exists()).toBe(false);
		expect(w.text()).not.toMatch(/Recent runs|Waiting for you/);
	});

	it("lists one row per waiting run with its routine title and since-time, in the agent accent", async () => {
		api.listAgentRuns.mockResolvedValue([
			run("r1"),
			run("w1", "waiting_approval"),
			run("w2", "waiting_approval", { routine_title: "Overdue reminders" }),
		]);
		const w = mountSection();
		await flushPromises();
		const sec = w.find("[data-section='needs-you']");
		expect(sec.find("h3").text()).toBe("Needs you");
		expect(sec.findAll("[data-run]").map((r) => r.attributes("data-run"))).toEqual([
			"w1",
			"w2",
		]);
		expect(sec.text()).toContain("Overdue reminders");
		expect(sec.text()).toContain("Waiting since");
		const card = sec.find("[data-needs-card]");
		expect(card.attributes("style")).toContain("var(--agent-accent, #4b5563) 8%");
		expect(card.attributes("style")).toContain("var(--agent-accent, #4b5563) 25%");
		const review = sec.find("[data-run='w1']");
		expect(review.text()).toBe("Review");
		expect(review.attributes("style")).toContain("var(--agent-accent");
		expect(review.attributes("style")).toContain("var(--agent-on-accent");
	});

	it("Review reads the run again and opens the run view", async () => {
		api.listAgentRuns.mockResolvedValue([run("r1"), run("w1", "waiting_approval")]);
		const w = mountSection();
		await flushPromises();
		await w.find("[data-section='needs-you'] [data-run='w1']").trigger("click");
		await flushPromises();
		expect(api.getRun).toHaveBeenCalledWith("w1");
		expect(w.find(".drawer").attributes("data-run")).toBe("w1");
	});

	it("gives the slot hasRuns and openRuns: View runs opens the Runs Dialog with every run", async () => {
		const many = Array.from({ length: 8 }, (_, i) => run("r" + i));
		api.listAgentRuns.mockResolvedValue(many);
		const w = mount(AgentRunsSection, {
			props: { agent: { name: "a1" } },
			slots: {
				default: `<template #default="{ hasRuns, openRuns }"><button class="vr" :data-has="String(hasRuns)" @click="openRuns" /></template>`,
			},
		});
		await flushPromises();
		expect(w.find(".vr").attributes("data-has")).toBe("true");
		expect(w.find(".dialog").exists()).toBe(false);
		await w.find(".vr").trigger("click");
		expect(w.find(".dialog h2").text()).toBe("Runs");
		expect(w.findAll(".dialog .row")).toHaveLength(8);
	});

	it("hasRuns is false with no runs", async () => {
		api.listAgentRuns.mockResolvedValue([]);
		const w = mount(AgentRunsSection, {
			props: { agent: { name: "a1" } },
			slots: {
				default: `<template #default="{ hasRuns }"><i class="vr" :data-has="String(hasRuns)" /></template>`,
			},
		});
		await flushPromises();
		expect(w.find(".vr").attributes("data-has")).toBe("false");
	});

	it("filters the Runs Dialog by routine", async () => {
		api.listAgentRuns.mockResolvedValue([
			run("r1", "completed", { routine_title: "Daily" }),
			run("r2", "completed", { routine_title: "Weekly" }),
			run("r3", "failed", { routine_title: "Daily" }),
		]);
		const w = mount(AgentRunsSection, {
			props: { agent: { name: "a1" } },
			slots: {
				default: `<template #default="{ openRuns }"><button class="vr" @click="openRuns" /></template>`,
			},
		});
		await flushPromises();
		await w.find(".vr").trigger("click");
		const select = w.find(".dialog select.select");
		expect([...select.findAll("option")].map((o) => o.text())).toEqual([
			"All routines",
			"Daily",
			"Weekly",
		]);
		await select.setValue("Daily");
		expect(w.findAll(".dialog .row").map((r) => r.attributes("data-name"))).toEqual([
			"r1",
			"r3",
		]);
		await select.setValue("");
		expect(w.findAll(".dialog .row")).toHaveLength(3);
	});

	it("a row of the Runs Dialog closes it and opens the run", async () => {
		api.listAgentRuns.mockResolvedValue([run("r1")]);
		const w = mount(AgentRunsSection, {
			props: { agent: { name: "a1" } },
			slots: {
				default: `<template #default="{ openRuns }"><button class="vr" @click="openRuns" /></template>`,
			},
		});
		await flushPromises();
		await w.find(".vr").trigger("click");
		await w.find(".dialog .row").trigger("click");
		await flushPromises();
		expect(w.find(".dialog").exists()).toBe(false);
		expect(w.find(".drawer").attributes("data-run")).toBe("r1");
	});

	it("reads the list again after the run view closes", async () => {
		api.listAgentRuns.mockResolvedValue([run("w1", "waiting_approval")]);
		const w = mountSection();
		await flushPromises();
		await w.find("[data-run='w1']").trigger("click");
		await flushPromises();
		api.listAgentRuns.mockClear();
		w.findComponent({ name: "RoutineRunDrawer" }).vm.$emit("update:modelValue", false);
		await flushPromises();
		expect(w.find(".drawer").exists()).toBe(false);
		expect(api.listAgentRuns).toHaveBeenCalledTimes(1);
	});
});
