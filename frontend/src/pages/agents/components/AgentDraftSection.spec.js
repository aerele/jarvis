import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ goLive: vi.fn(), markTest: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentDraftSection from "./AgentDraftSection.vue";

const agent = (extra = {}) => ({
	name: "UA-1",
	agent_name: "Sales bot",
	is_owner: true,
	draft: true,
	tests: [
		{ question: "Q1?", expect: "a", verdict: "right" },
		{ question: "Q2?", expect: "b", verdict: "" },
		{ question: "Q3?", expect: "c", verdict: "" },
	],
	...extra,
});
const mountIt = (a = agent()) => mount(AgentDraftSection, { props: { agent: a } });
const btn = (w, sel) => w.findAll(sel);

describe("AgentDraftSection", () => {
	beforeEach(() => vi.clearAllMocks());

	it("shows the badge and marks for a draft owner", () => {
		const w = mountIt();
		expect(w.find("[data-draft-badge]").text()).toContain("Draft, only you");
		expect(w.find("[data-test-marks]").text()).toBe("1 of 3 right");
	});

	it("an agent with no routines skips Practice and Try is the test questions in chat", () => {
		const w = mountIt(agent({ needs_practice: false }));
		expect(w.find("[data-journey-step=Practice]").attributes("data-state")).toBe("skipped");
		expect(w.find("[data-journey-step=Try]").attributes("data-state")).toBe("now");
		const hint = w.find("[data-try-hint]").text();
		expect(hint).toContain("Ask each question below in the chat");
		expect(hint).not.toContain("menu");
		expect(w.findAll("[data-test-ask]")).toHaveLength(3);
	});

	it("an agent that still has to practise says so and hides the questions", () => {
		const w = mountIt(agent({ needs_practice: true, practice_passed: false }));
		expect(w.find("[data-journey-step=Practice]").attributes("data-state")).toBe("now");
		expect(w.find("[data-try-hint]").text()).toContain("Run practice");
		expect(w.find("[data-tests]").exists()).toBe(false);
	});

	it("renders nothing for a live agent or a non-owner", () => {
		expect(mountIt(agent({ draft: false })).find("[data-section=draft]").exists()).toBe(false);
		expect(mountIt(agent({ is_owner: false })).find("[data-section=draft]").exists()).toBe(false);
	});

	it("a question button asks, then Right and Wrong appear", async () => {
		const w = mountIt();
		expect(btn(w, "[data-mark-right]")).toHaveLength(1); // Q1 is already marked
		await btn(w, "[data-test-ask]")[1].trigger("click");
		expect(w.emitted("ask")[0]).toEqual(["Q2?"]);
		expect(btn(w, "[data-mark-right]")).toHaveLength(2);
	});

	it("Wrong calls markTest and emits the new agent", async () => {
		api.markTest.mockResolvedValue(agent({ tests: [] }));
		const w = mountIt();
		await btn(w, "[data-test-ask]")[1].trigger("click");
		await btn(w, "[data-mark-wrong]")[1].trigger("click");
		await flushPromises();
		expect(api.markTest).toHaveBeenCalledWith("UA-1", 1, "wrong");
		expect(w.emitted("updated")).toHaveLength(1);
	});

	it("Go live asks first, then calls goLive", async () => {
		api.goLive.mockResolvedValue(agent({ draft: false }));
		const w = mountIt();
		await w.find("[data-go-live]").trigger("click");
		expect(api.goLive).not.toHaveBeenCalled();
		await w.find("[data-confirm]").trigger("click");
		await flushPromises();
		expect(api.goLive).toHaveBeenCalledWith("UA-1");
		expect(w.emitted("updated")[0][0].draft).toBe(false);
	});
});
