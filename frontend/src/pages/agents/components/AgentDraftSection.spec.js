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

	it("is one card: Draft badge, Get it ready, Try then Go live, no Practice row", () => {
		const w = mountIt(agent({ practice_passed: false }));
		expect(w.find("[data-draft-badge]").text()).toBe("Draft");
		expect(w.text()).toContain("Only you can see it");
		expect(w.text()).toContain("Get it ready");
		expect(w.findAll("[data-step]").map((r) => r.attributes("data-step"))).toEqual([
			"try",
			"live",
		]);
		expect(state(w, "try")).toBe("now");
		expect(w.find("[data-step=try]").text()).toContain("Try 3 questions");
		expect(w.find("[data-step=try]").text()).toContain("1 of 3 right. Optional.");
		expect(state(w, "live")).toBe("now");
		expect(w.find("[data-step=live]").text()).toContain("Ready when you are");
	});

	it("offers Go live with nothing tried, and ticks Try at 3 right with none wrong", () => {
		const none = mountIt(agent({ practice_passed: false, tests: verdicts("", "", "") }));
		expect(none.find("[data-go-live]").exists()).toBe(true);
		const four = mountIt(agent({ tests: verdicts("right", "right", "right", "right") }));
		expect(state(four, "try")).toBe("done");
		expect(four.find("[data-step=try]").text()).toContain("3 of 3 right");
		const wrong = mountIt(agent({ tests: verdicts("right", "right", "right", "wrong") }));
		expect(state(wrong, "try")).toBe("now");
		expect(wrong.find("[data-go-live]").exists()).toBe(true);
	});

	it("the confirm says how many answers are still marked wrong", async () => {
		const message = async (...v) => {
			const w = mountIt(agent({ tests: verdicts(...v) }));
			await w.find("[data-go-live]").trigger("click");
			return w.text();
		};
		expect(await message("right", "", "")).not.toContain("marked wrong");
		expect(await message("wrong", "", "")).toContain("1 answer is still marked wrong.");
		expect(await message("wrong", "wrong", "")).toContain("2 answers are still marked wrong.");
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
