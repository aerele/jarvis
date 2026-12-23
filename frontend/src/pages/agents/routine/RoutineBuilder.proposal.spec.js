// The routine page with ?proposal=<id>: a new routine the agent proposed in chat, filled in and not
// made until Save. Save makes it in ONE call, then the page moves to the routine's own address.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	getAgent: vi.fn(),
	getRoutineProposal: vi.fn(),
	saveRoutineProposal: vi.fn(),
	saveRoutineSteps: vi.fn(),
	createRoutine: vi.fn(),
	getRoutineEditor: vi.fn(),
	getRecordFields: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
const router = vi.hoisted(() => ({ replace: vi.fn(), push: vi.fn() }));
vi.mock("vue-router", () => ({
	useRouter: () => router,
	useRoute: () => ({ query: { proposal: "PA-1" } }),
	onBeforeRouteLeave: () => {},
}));
vi.mock(
	"frappe-ui",
	async () => (await import("@/pages/agents/components/frappeUiStubs.js")).stubs
);
vi.mock("@/lib/routineBlanks", () => ({ blanks: () => ({}) }));
const stub = vi.hoisted(() => (name) => ({ default: { name, template: "<div />" } }));
vi.mock("./FlowView.vue", () => stub("FlowView"));
vi.mock("./StepPanel.vue", () => stub("StepPanel"));
vi.mock("./StepPicker.vue", () => stub("StepPicker"));
vi.mock("./RoutineRuns.vue", () => stub("RoutineRuns"));
vi.mock("@/pages/agents/components/RoutineStartDialog.vue", () => stub("RoutineStartDialog"));
vi.mock("@/pages/agents/components/RoutineRunDrawer.vue", () => stub("RoutineRunDrawer"));
vi.mock("@/pages/agents/components/AgentAvatar.vue", () => stub("AgentAvatar"));

import RoutineBuilder from "./RoutineBuilder.vue";

const STEP = {
	step_no: 1,
	step: "erp.list",
	label: "Find to dos",
	out: "todos",
	params: { doctype: "ToDo" },
};
const routine = (name, extra = {}) => ({
	name,
	agent: "a1",
	title: "Monday to dos",
	enabled: 0,
	ask_first: 0,
	practice: null,
	steps: [STEP],
	...extra,
});
const START = { kind: "schedule", when: "Every Monday at 9:00 AM" };

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	router.replace.mockReset();
	api.getAgent.mockResolvedValue({ name: "a1", agent_name: "Helper" });
	api.getRoutineProposal.mockResolvedValue({
		editor: { routine: routine(""), seen: "", busy: 0, proposal: "PA-1" },
		lists: { steps: [] },
		start: START,
		saved_as: "",
	});
});

async function page() {
	const w = mount(RoutineBuilder, { props: { agent: "a1", routine: "new" } });
	await flushPromises();
	return w;
}

describe("the routine page with a proposal", () => {
	it("opens filled in with Save open and the switch, Try it and Runs shut", async () => {
		const w = await page();
		expect(api.getRoutineProposal).toHaveBeenCalledWith("PA-1");
		expect(api.createRoutine).not.toHaveBeenCalled();
		expect(w.find("[data-title]").element.value).toBe("Monday to dos");
		expect(w.find("[data-save]").attributes("disabled")).toBeUndefined();
		expect(w.find("[data-try]").attributes("disabled")).toBeDefined();
		expect(w.find("[data-enabled] input").attributes("disabled")).toBeDefined();
		expect(w.find("[data-tab='runs']").exists()).toBe(false);
		expect(w.find("[data-note]").text()).toBe("Not saved yet. Save, then try it.");
	});

	it("Save makes the routine in one call, then goes to its own address", async () => {
		api.saveRoutineProposal.mockResolvedValue({
			routine: routine("R-1"),
			seen: "2026-12-23 10:00:00",
			busy: 0,
			saved: 1,
			problems: [],
			start: { ...START, name: "R-1" },
		});
		const w = await page();
		await w.find("[data-save]").trigger("click");
		await flushPromises();
		expect(api.saveRoutineProposal).toHaveBeenCalledWith("PA-1", {
			title: "Monday to dos",
			steps: [
				{
					step: "erp.list",
					label: "Find to dos",
					out: "todos",
					params: { doctype: "ToDo" },
				},
			],
			ask_first: false,
		});
		expect(api.saveRoutineSteps).not.toHaveBeenCalled();
		expect(api.createRoutine).not.toHaveBeenCalled();
		expect(router.replace).toHaveBeenCalledWith({
			name: "RoutineBuilder",
			params: { agent: "a1", routine: "R-1" },
		});
		expect(w.find("[data-note]").exists()).toBe(false); // saved: nothing to leave behind
	});

	it("a refused step keeps the page where it is", async () => {
		api.saveRoutineProposal.mockResolvedValue({
			saved: 0,
			problems: [{ step: 1, missing: "", text: "Pick a record type." }],
		});
		const w = await page();
		await w.find("[data-save]").trigger("click");
		await flushPromises();
		expect(router.replace).not.toHaveBeenCalled();
		expect(w.find("[data-save]").attributes("disabled")).toBeUndefined();
	});
});
