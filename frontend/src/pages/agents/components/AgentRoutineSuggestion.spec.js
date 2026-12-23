import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	getRoutineSuggestions: vi.fn(),
	startRoutineSuggestion: vi.fn(),
	dismissRoutineSuggestions: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);
import AgentRoutineSuggestion from "./AgentRoutineSuggestion.vue";

const ROUTINE = {
	title: "Morning inbox digest",
	when: "Every weekday at 9",
	steps: ["Read new mail", "Pick the urgent ones"],
	outcome: "A short list in your chat",
	needs: ["Gmail"],
};
const ready = (extra = {}) => ({ state: "ready", routines: [ROUTINE], ...extra });

function make(props = {}) {
	return mount(AgentRoutineSuggestion, {
		props: { agent: { name: "ag1", is_owner: true }, messages: [], ...props },
	});
}

beforeEach(() => {
	vi.useFakeTimers();
	Object.values(api).forEach((f) => f.mockReset());
	api.getRoutineSuggestions.mockResolvedValue(ready());
	api.startRoutineSuggestion.mockResolvedValue({
		state: "started",
		message: "Set up my digest",
	});
	api.dismissRoutineSuggestions.mockResolvedValue({ state: "dismissed" });
});
afterEach(() => vi.useRealTimers());

describe("AgentRoutineSuggestion", () => {
	it("renders the routine with steps, outcome and needs", async () => {
		const w = make();
		await flushPromises();
		const t = w.text();
		expect(t).toContain("A routine I can run for you");
		expect(t).toContain("Morning inbox digest");
		expect(t).toContain("Every weekday at 9");
		expect(w.findAll("li").map((l) => l.text())).toEqual([
			"Read new mail",
			"Pick the urgent ones",
		]);
		expect(t).toContain("A short list in your chat");
		expect(t).toContain("Needs: Gmail");
	});

	it("uses the plural heading for two and omits Needs when empty", async () => {
		api.getRoutineSuggestions.mockResolvedValue({
			state: "ready",
			routines: [ROUTINE, { ...ROUTINE, title: "Second", needs: [] }],
		});
		const w = make();
		await flushPromises();
		expect(w.text()).toContain("Routines I can run for you");
		expect(w.findAll("[data-needs]")).toHaveLength(1);
	});

	it("is hidden when dismissed or started", async () => {
		api.getRoutineSuggestions.mockResolvedValue(ready({ state: "dismissed" }));
		let w = make();
		await flushPromises();
		expect(w.find("[data-routine-suggestion]").exists()).toBe(false);
		api.getRoutineSuggestions.mockResolvedValue(ready({ state: "started" }));
		w = make();
		await flushPromises();
		expect(w.find("[data-routine-suggestion]").exists()).toBe(false);
	});

	it("re-checks an empty first load up to 12 times, 10 s apart, then stops", async () => {
		api.getRoutineSuggestions.mockResolvedValue({ state: "pending", routines: [] });
		const w = make();
		await flushPromises();
		for (let i = 0; i < 14; i++) {
			await vi.advanceTimersByTimeAsync(10000);
		}
		expect(api.getRoutineSuggestions).toHaveBeenCalledTimes(13);
		expect(w.find("[data-set-up]").exists()).toBe(false);
	});

	it("shows the card when a re-check finds the routines", async () => {
		api.getRoutineSuggestions
			.mockResolvedValueOnce({ state: "pending", routines: [] })
			.mockResolvedValue(ready());
		const w = make();
		await flushPromises();
		await vi.advanceTimersByTimeAsync(10000);
		expect(w.find("[data-set-up]").exists()).toBe(true);
	});

	it("Set it up starts the routine, then sends the returned message", async () => {
		const w = make();
		await flushPromises();
		await w.find("[data-set-up]").trigger("click");
		await flushPromises();
		expect(api.startRoutineSuggestion).toHaveBeenCalledWith("ag1", 0, "Morning inbox digest");
		expect(w.emitted("send")).toEqual([["Set up my digest"]]);
		expect(w.find("[data-routine-suggestion]").exists()).toBe(false);
	});

	it("Not now dismisses and hides the card", async () => {
		const w = make();
		await flushPromises();
		await w.find("[data-not-now]").trigger("click");
		await flushPromises();
		expect(api.dismissRoutineSuggestions).toHaveBeenCalledWith("ag1");
		expect(w.find("[data-routine-suggestion]").exists()).toBe(false);
	});

	it("shows for a live owner agent mid-chat, not for a draft, and goes once a routine exists", async () => {
		const messages = [{ role: "user", content: "hi" }];
		const draft = make({ messages, agent: { name: "ag1", is_owner: true, draft: true } });
		await flushPromises();
		expect(draft.find("[data-routine-suggestion]").exists()).toBe(false);
		const w = make({ messages });
		await flushPromises();
		expect(w.find("[data-routine-suggestion]").exists()).toBe(true);
		api.getRoutineSuggestions.mockResolvedValue(ready({ has_routine: true }));
		await w.setProps({ tick: 1 });
		await flushPromises();
		expect(w.find("[data-routine-suggestion]").exists()).toBe(false);
	});
});
