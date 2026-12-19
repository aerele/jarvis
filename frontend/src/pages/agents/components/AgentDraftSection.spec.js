import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ goLive: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentDraftSection from "./AgentDraftSection.vue";

const verdicts = (...v) => v.map((verdict, i) => ({ question: `Q${i}?`, expect: "a", verdict }));
const agent = (extra = {}) => ({
	name: "UA-1",
	agent_name: "Sales bot",
	is_owner: true,
	draft: true,
	needs_practice: true,
	practice_passed: true,
	routines_count: 3,
	routines_on: 2,
	routines_right: 2,
	tests: verdicts("right", "", ""),
	...extra,
});
const mountIt = (a = agent()) => mount(AgentDraftSection, { props: { agent: a } });
const state = (w, key) => w.find(`[data-step=${key}]`).attributes("data-state");

describe("AgentDraftSection", () => {
	beforeEach(() => vi.clearAllMocks());

	it("is one card: Draft badge, Get it ready, the three steps with their lines", () => {
		const w = mountIt();
		expect(w.find("[data-draft-badge]").text()).toBe("Draft");
		expect(w.text()).toContain("Only you can see it");
		expect(w.text()).toContain("Get it ready");
		expect(w.findAll("[data-step]").map((r) => r.attributes("data-step"))).toEqual([
			"practice",
			"try",
			"live",
		]);
		expect(state(w, "practice")).toBe("done");
		// routines_count is 3 (one is off): the line counts the ON routines marked right
		expect(w.find("[data-step=practice]").text()).toContain("2 routines right");
		expect(state(w, "try")).toBe("now");
		expect(w.find("[data-step=try]").text()).toContain("1 of 3 right");
		expect(w.find("[data-step=live]").text()).toContain("After the steps above");
	});

	it("has no Go live button until 3 answers are right and none wrong", () => {
		expect(mountIt().find("[data-go-live]").exists()).toBe(false);
		const two = mountIt(agent({ tests: verdicts("right", "right", "") }));
		expect(two.find("[data-go-live]").exists()).toBe(false);
		const wrong = mountIt(agent({ tests: verdicts("right", "right", "right", "wrong") }));
		expect(wrong.find("[data-go-live]").exists()).toBe(false);
		const ready = mountIt(agent({ tests: verdicts("right", "right", "right") }));
		expect(ready.find("[data-go-live]").exists()).toBe(true);
		expect(state(ready, "live")).toBe("now");
	});

	it("has no Go live button while the practice has not passed, even with 3 right", () => {
		const w = mountIt(
			agent({ practice_passed: false, tests: verdicts("right", "right", "right") })
		);
		expect(state(w, "practice")).toBe("now");
		expect(w.find("[data-step=practice]").text()).toContain("Not run yet");
		expect(state(w, "try")).toBe("done");
		expect(w.find("[data-go-live]").exists()).toBe(false);
	});

	it("a chat-only agent shows no Practice row; Try is step 1", () => {
		const w = mountIt(
			agent({ needs_practice: false, routines_count: 0, tests: verdicts("", "", "") })
		);
		expect(w.find("[data-step=practice]").exists()).toBe(false);
		expect(w.findAll("[data-step]").map((r) => r.attributes("data-step"))).toEqual([
			"try",
			"live",
		]);
		expect(w.find("[data-step=try]").text()).toContain("0 of 3 right");
		expect(w.find("[data-step=live]").text()).toContain("After the step above");
	});

	it("renders nothing for a live agent or a non-owner", () => {
		expect(
			mountIt(agent({ draft: false }))
				.find("[data-section=draft]")
				.exists()
		).toBe(false);
		expect(
			mountIt(agent({ is_owner: false }))
				.find("[data-section=draft]")
				.exists()
		).toBe(false);
	});

	it("Go live asks first, then calls goLive", async () => {
		api.goLive.mockResolvedValue(agent({ draft: false }));
		const w = mountIt(agent({ tests: verdicts("right", "right", "right") }));
		await w.find("[data-go-live]").trigger("click");
		expect(api.goLive).not.toHaveBeenCalled();
		await w.find("[data-confirm]").trigger("click");
		await flushPromises();
		expect(api.goLive).toHaveBeenCalledWith("UA-1");
		expect(w.emitted("updated")[0][0].draft).toBe(false);
	});
});
