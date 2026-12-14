import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	start: vi.fn(),
	readYou: vi.fn(),
	proposeParts: vi.fn(),
	setParts: vi.fn(),
	setFlow: vi.fn(),
	match: vi.fn(),
	chooseTemplate: vi.fn(),
	chooseAgent: vi.fn(),
	saveDay: vi.fn(),
	templateQuestions: vi.fn(),
	answer: vi.fn(),
	setPlan: vi.fn(),
	connectUrl: vi.fn(),
	runGate: vi.fn(),
	create: vi.fn(),
	setStep: vi.fn(),
	abandon: vi.fn(),
}));
const limits = vi.hoisted(() => ({ getAgentLimits: vi.fn() }));
vi.mock("@/api/agentCreation", () => api);
vi.mock("@/api/agentsFramework", () => limits);
vi.mock("@/components/VoiceRecorder.vue", () => ({ default: { template: "<span />" } }));
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentSetupDialog from "./AgentSetupDialog.vue";

const part = {
	work_part: "WP-1",
	included: true,
	title: "Purchase Invoice",
	doctype: "Purchase Invoice",
	evidence: { made: 4 },
	transitions: [
		{ key: "t1", state: "Draft", action: "Send", next_state: "Waiting", who: "You", agent_may: "prepare", approver: "", condition: "", readiness: "ready" },
	],
};
const view = (extra = {}) => ({
	name: "SU-1",
	step: 6,
	parts: [part],
	profile: { looked_up_at: "x" },
	identity: {},
	answers: {},
	gate: { passed: true, hard: [], info: [] },
	routine_plan: [
		{ key: "r1", title: "Draft Purchase Invoices", when: "09:00", when_options: [{ value: "09:00", label: "9:00 am" }], enabled: true },
	],
	...extra,
});
const mountIt = async (v) => {
	api.start.mockResolvedValue(v);
	api.runGate.mockResolvedValue(v);
	const w = mount(AgentSetupDialog, { props: { modelValue: true } });
	await flushPromises();
	return w;
};
const createBtn = (w) => w.find("[data-label='Create agent']");

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	limits.getAgentLimits.mockReset().mockResolvedValue({ can_create: true, max_per_owner: 5 });
});

describe("AgentSetupDialog final check", () => {
	it("keeps Create off while a blocker is left, and its button jumps to the step", async () => {
		const v = view({ gate: { passed: false, hard: [{ id: "n", ok: false, message: "Name it", step: 5 }], info: [] } });
		const w = await mountIt(v);
		expect(createBtn(w).attributes("disabled")).toBeDefined();
		await w.find("[data-label='Go to Name and rules']").trigger("click");
		expect(w.find("[data-step-name]").text()).toBe("Name and rules");
	});

	it("calls setPlan with enabled false when a routine is switched off", async () => {
		const w = await mountIt(view());
		expect(createBtn(w).attributes("disabled")).toBeUndefined();
		api.setPlan.mockResolvedValue(view());
		await w.find("[data-routine='r1'] input.toggle").setValue(false);
		expect(api.setPlan).toHaveBeenCalledWith("SU-1", [{ key: "r1", when: "09:00", enabled: false }]);
	});

	it("emits created with the agent after the hold", async () => {
		vi.useFakeTimers();
		const w = await mountIt(view());
		api.create.mockResolvedValue({ created: true, agent: "UA-1" });
		await createBtn(w).trigger("click");
		await vi.advanceTimersByTimeAsync(700);
		expect(w.emitted("created")[0]).toEqual(["UA-1", { added: false, routines: 0, agent_name: "" }]);
		vi.useRealTimers();
	});

	it("stays open with the error and a Try again button when Create fails", async () => {
		const w = await mountIt(view());
		api.create.mockRejectedValue(new Error("boom"));
		await createBtn(w).trigger("click");
		await flushPromises();
		expect(w.find(".err").exists()).toBe(true);
		expect(w.find("[data-label='Try again']").exists()).toBe(true);
	});
});

describe("AgentSetupDialog start from", () => {
	it("shows the chosen template's questions below that template", async () => {
		api.match.mockResolvedValue({ offers: { agents: [], templates: [{ template: "T1", name: "Accounts helper" }] } });
		api.chooseTemplate.mockResolvedValue(view({ step: 4, template: "T1" }));
		api.templateQuestions.mockResolvedValue([{ key: "co", text: "Which company?", type: "text" }]);
		const w = await mountIt(view({ step: 4, template: "" }));
		await flushPromises();
		await w.find("[data-choice='template']").trigger("click");
		await flushPromises();
		const html = w.html();
		expect(html.indexOf("Accounts helper")).toBeLessThan(html.indexOf("Which company?"));
		expect(html.indexOf("Which company?")).toBeLessThan(html.indexOf("Start blank"));
	});

	it("choosing an agent calls chooseAgent and relabels the title and Create", async () => {
		api.match.mockResolvedValue({
			offers: { agents: [{ name: "UA-7", agent_name: "Bill helper", covers: ["Purchase Invoice"] }], templates: [] },
		});
		api.chooseAgent.mockResolvedValue(view({ step: 4 }));
		const w = await mountIt(view({ step: 4 }));
		await flushPromises();
		await w.find("[data-choice='agent']").trigger("click");
		await flushPromises();
		expect(api.chooseAgent).toHaveBeenCalledWith("SU-1", "UA-7");
		expect(w.find("h2").text()).toBe("Add to Bill helper");
		await w.find("[data-choice='blank']").trigger("click");
		await flushPromises();
		expect(api.chooseAgent).toHaveBeenLastCalledWith("SU-1", "");
		expect(w.find("h2").text()).toBe("New agent");
	});

	it("keeps the typed day when the dialog closes on step 2", async () => {
		api.saveDay.mockResolvedValue(view({ step: 2, day_text: "I pay bills" }));
		const w = await mountIt(view({ step: 2, day_text: "" }));
		await w.find("textarea").setValue("I pay bills");
		await w.find("[data-icon='x']").trigger("click");
		await flushPromises();
		expect(api.saveDay).toHaveBeenCalledWith("SU-1", "I pay bills");
	});

	it("at the agent limit only Add to is offered, and a new agent is not", async () => {
		limits.getAgentLimits.mockResolvedValue({ can_create: false, max_per_owner: 5, owned: 5 });
		api.match.mockResolvedValue({
			offers: { agents: [{ name: "UA-7", agent_name: "Bill helper", covers: [] }], templates: [{ template: "T1", name: "Accounts helper" }] },
		});
		const w = await mountIt(view({ step: 4 }));
		await flushPromises();
		expect(w.find("[data-at-cap]").text()).toContain("5 agents");
		expect(w.find("[data-choice='template']").exists()).toBe(false);
		expect(w.find("[data-choice='blank']").exists()).toBe(false);
		expect(w.find("[data-choice='agent']").exists()).toBe(true);
	});

	it("adding to an agent goes from step 4 to the final check, with no step 5", async () => {
		api.match.mockResolvedValue({
			offers: { agents: [{ name: "UA-7", agent_name: "Bill helper", covers: [] }], templates: [] },
		});
		api.chooseAgent.mockResolvedValue(view({ step: 4, answers: { add_to: "UA-7" } }));
		api.answer.mockResolvedValue(view());
		const w = await mountIt(view({ step: 4 }));
		await flushPromises();
		await w.find("[data-choice='agent']").trigger("click");
		await flushPromises();
		await w.find("[data-label='Next']").trigger("click");
		await flushPromises();
		expect(w.find("[data-step-name]").text()).toBe("Final check");
		await w.find("[data-label='Back']").trigger("click");
		expect(w.find("[data-step-name]").text()).toBe("Start from");
	});

	it("keeps the step she is on, so a resume opens there", async () => {
		const w = await mountIt(view({ step: 4 }));
		await flushPromises();
		await w.find("[data-label='Back']").trigger("click");
		await flushPromises();
		expect(api.setStep).toHaveBeenLastCalledWith("SU-1", 3);
		await w.find("[data-icon='x']").trigger("click");
		await flushPromises();
		expect(api.setStep).toHaveBeenLastCalledWith("SU-1", 3);
	});
});

describe("AgentSetupDialog unfinished setup", () => {
	it("says an older setup was resumed, and Continue keeps it", async () => {
		const w = await mountIt(view({ step: 3, modified: "2026-12-14 09:30:00" }));
		expect(w.find("[data-unfinished]").text()).toContain("You have an unfinished setup from");
		await w.find("[data-continue]").trigger("click");
		expect(w.find("[data-unfinished]").exists()).toBe(false);
		expect(api.abandon).not.toHaveBeenCalled();
		expect(w.find("[data-step-name]").text()).toBe("Your workflows");
	});

	it("Start over closes the old setup and opens a fresh one", async () => {
		const recent = new Date().toISOString().slice(0, 19).replace("T", " ");
		const fresh = view({ name: "SU-2", step: 1, parts: [], day_text: "", profile: { looked_up_at: recent } });
		api.abandon.mockResolvedValue({ name: "SU-1", status: "abandoned" });
		api.readYou.mockResolvedValue(fresh);
		const w = await mountIt(view({ step: 3, modified: "2026-12-14 09:30:00" }));
		api.start.mockResolvedValue(fresh);
		await w.find("[data-start-over]").trigger("click");
		await flushPromises();
		expect(api.abandon).toHaveBeenCalledWith("SU-1");
		expect(w.find("[data-unfinished]").exists()).toBe(false);
		expect(w.find("[data-step-name]").text()).toBe("About you");
		// the profile is read again even when the last read is recent
		expect(api.readYou).toHaveBeenCalled();
	});

	it("shows no banner for a fresh setup", async () => {
		api.readYou.mockResolvedValue(view({ step: 1, parts: [], day_text: "" }));
		const w = await mountIt(view({ step: 1, parts: [], day_text: "" }));
		expect(w.find("[data-unfinished]").exists()).toBe(false);
	});
});
