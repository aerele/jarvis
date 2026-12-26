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
	getStepLists: vi.fn(),
	getRoutineStart: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
const router = vi.hoisted(() => ({ replace: vi.fn(), push: vi.fn() }));
// The page's leave guard, so a spec can leave the page.
const leave = vi.hoisted(() => ({ guard: null }));
vi.mock("vue-router", async () => {
	const { reactive } = await import("vue");
	const route = reactive({ query: { proposal: "PA-1" } });
	return {
		useRouter: () => router,
		useRoute: () => route,
		onBeforeRouteLeave: (fn) => (leave.guard = fn),
		__route: route,
	};
});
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
vi.mock("@/pages/agents/components/RoutineStartDialog.vue", () => ({
	default: {
		name: "RoutineStartDialog",
		props: ["modelValue"],
		template: `<div v-if="modelValue" data-start-open />`,
	},
}));
vi.mock("@/pages/agents/components/RoutineRunDrawer.vue", () => stub("RoutineRunDrawer"));
vi.mock("@/pages/agents/components/AgentAvatar.vue", () => stub("AgentAvatar"));
vi.mock("@/pages/agents/components/AgentSettingsDialog.vue", () => ({
	default: {
		name: "AgentSettingsDialog",
		props: ["modelValue", "section"],
		template: `<div v-if="modelValue" data-settings :data-section="section" />`,
	},
}));

import { __route } from "vue-router";
import { confirmCalls } from "@/pages/agents/components/frappeUiStubs.js";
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
	__route.query = { proposal: "PA-1" };
	confirmCalls.length = 0;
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
	it("opens filled in with Save open and the switch, the run button and Runs shut", async () => {
		const w = await page();
		expect(api.getRoutineProposal).toHaveBeenCalledWith("PA-1");
		expect(api.createRoutine).not.toHaveBeenCalled();
		expect(w.find("[data-title]").element.value).toBe("Monday to dos");
		expect(w.find("[data-save]").attributes("disabled")).toBeUndefined();
		expect(w.find("[data-try]").attributes("disabled")).toBeDefined();
		expect(w.find("[data-enabled] input").attributes("disabled")).toBeDefined();
		expect(w.find("[data-tab='runs']").exists()).toBe(false);
		// said once, at every width: the badge beside the name, the note only says what is next
		expect(w.find("[data-not-saved]").text()).toBe("Not saved");
		expect(w.find("[data-note]").text()).toBe("Save it to use it.");
	});

	it("leaving an untouched proposal asks nothing; leaving after a change asks once", async () => {
		const w = await page();
		const next = vi.fn();
		leave.guard({}, {}, next);
		expect(next).toHaveBeenCalledWith();
		expect(confirmCalls).toHaveLength(0);
		const unload = new Event("beforeunload", { cancelable: true });
		window.dispatchEvent(unload);
		expect(unload.defaultPrevented).toBe(false);
		await w.find("[data-title]").setValue("Weekly to dos");
		const stay = vi.fn();
		leave.guard({}, {}, stay);
		expect(stay).not.toHaveBeenCalled();
		expect(confirmCalls).toHaveLength(1);
		expect(confirmCalls[0].title).toBe("Leave without saving?");
		w.unmount();
	});

	it("a proposal opened from the Runs tab of a saved routine shows its steps", async () => {
		__route.query = {};
		api.getRoutineEditor.mockResolvedValue({ routine: routine("R-0"), seen: "", busy: 0 });
		api.getStepLists.mockResolvedValue({ steps: [] });
		api.getRoutineStart.mockResolvedValue({ ...START, name: "R-0" });
		const w = mount(RoutineBuilder, { props: { agent: "a1", routine: "R-0" } });
		await flushPromises();
		expect(w.find("[data-not-saved]").exists()).toBe(false);
		await w.find("[data-tab='runs']").trigger("click");
		expect(w.findComponent({ name: "RoutineRuns" }).exists()).toBe(true);
		__route.query = { proposal: "PA-1" };
		await w.setProps({ routine: "new" });
		await flushPromises();
		expect(w.find("[data-not-saved]").exists()).toBe(true);
		expect(w.findComponent({ name: "RoutineRuns" }).exists()).toBe(false);
		expect(w.findComponent({ name: "FlowView" }).exists()).toBe(true);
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
			ask_on_telegram: false,
		});
		expect(api.saveRoutineSteps).not.toHaveBeenCalled();
		expect(api.createRoutine).not.toHaveBeenCalled();
		expect(router.replace).toHaveBeenCalledWith({
			name: "RoutineBuilder",
			params: { agent: "a1", routine: "R-1" },
		});
		expect(w.find("[data-note]").exists()).toBe(false); // saved: nothing to leave behind
		expect(w.find("[data-not-saved]").exists()).toBe(false);
		expect(w.find("[data-start-open]").exists()).toBe(false); // no web address, no secret
	});

	it("a saved web address routine opens its start window to make the secret", async () => {
		const hook = { kind: "webhook", webhook: { url: "", has_secret: 0 } };
		api.getRoutineProposal.mockResolvedValue({
			editor: { routine: routine(""), seen: "", busy: 0, proposal: "PA-1" },
			lists: { steps: [] },
			start: hook,
			saved_as: "",
		});
		api.saveRoutineProposal.mockResolvedValue({
			routine: routine("R-1"),
			seen: "",
			busy: 0,
			saved: 1,
			problems: [],
			start: { ...hook, name: "R-1" },
		});
		const w = await page();
		expect(w.find("[data-start-open]").exists()).toBe(false);
		await w.find("[data-save]").trigger("click");
		await flushPromises();
		expect(w.find("[data-start-open]").exists()).toBe(true);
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

describe("the routine page: where it asks", () => {
	const saved = (extra = {}) => ({
		routine: routine("R-0", {
			ask_first: 1,
			ask_on_telegram: 0,
			telegram_place: { state: "ready", bot: "jil_bot" },
			...extra,
		}),
		seen: "s1",
		busy: 0,
	});
	async function open(extra) {
		__route.query = {};
		api.getAgent.mockResolvedValue({ name: "a1", agent_name: "Helper", is_owner: true });
		api.getRoutineEditor.mockResolvedValue(saved(extra));
		api.getStepLists.mockResolvedValue({ steps: [] });
		api.getRoutineStart.mockResolvedValue({ ...START, name: "R-0" });
		const w = mount(RoutineBuilder, { props: { agent: "a1", routine: "R-0" } });
		await flushPromises();
		w.findComponent({ name: "FlowView" }).vm.$emit("select", "ask");
		await flushPromises();
		return w;
	}

	it("ready: the Telegram switch is saved with the page's Save, for a saved routine", async () => {
		api.saveRoutineSteps.mockResolvedValue({
			...saved({ ask_on_telegram: 1 }),
			saved: 1,
			problems: [],
		});
		const w = await open();
		expect(w.find("[data-place='telegram']").text()).toContain("Your chat with @jil_bot");
		expect(w.find("[data-save]").attributes("disabled")).toBeDefined();
		await w.find("[data-ask-telegram] input").setValue(true);
		expect(w.find("[data-save]").attributes("disabled")).toBeUndefined();
		await w.find("[data-save]").trigger("click");
		await flushPromises();
		expect(api.saveRoutineSteps.mock.calls[0][1]).toMatchObject({ ask_on_telegram: true });
	});

	it("asking off hides the list", async () => {
		const w = await open({ ask_first: 0 });
		expect(w.find("[data-places]").exists()).toBe(false);
		expect(w.find("[data-ask-line]").text()).toBe("It makes its changes without asking.");
		expect(w.text()).not.toContain("You see every change and approve it.");
	});

	it("no bot and changes off send the person to the agent's Telegram settings; off shows no row", async () => {
		let w = await open({ telegram_place: { state: "no_bot", bot: "" } });
		expect(w.find("[data-ask-telegram]").exists()).toBe(false);
		await w.find("[data-telegram-fix='no_bot']").trigger("click");
		expect(w.find("[data-settings]").attributes("data-section")).toBe("telegram");
		w = await open({ telegram_place: { state: "changes_off", bot: "jil_bot" } });
		expect(w.find("[data-telegram-fix='changes_off']").text()).toBe("Turn on");
		w = await open({ telegram_place: { state: "off", bot: "" } });
		expect(w.find("[data-place='telegram']").exists()).toBe(false);
	});

	it("not linked shows the Link Telegram row", async () => {
		const w = await open({ telegram_place: { state: "not_linked", bot: "jil_bot" } });
		expect(w.find("[data-link-hint]").exists()).toBe(true);
		expect(w.find("[data-section='telegram']").text()).toContain("Link Telegram");
	});
});
