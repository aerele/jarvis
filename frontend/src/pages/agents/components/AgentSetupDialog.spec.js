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
	startEdit: vi.fn(),
	saveEdit: vi.fn(),
}));
const limits = vi.hoisted(() => ({ getAgentLimits: vi.fn() }));
vi.mock("@/api/agentCreation", () => api);
vi.mock("@/api/agentsFramework", () => limits);
vi.mock("@/components/VoiceRecorder.vue", () => ({ default: { template: "<span />" } }));
// the stubbed frappe-ui has no site clock: a naive stamp is read as browser time here
vi.mock("@/utils/datetime", async (orig) => ({
	...(await orig()),
	toLocalMs: (d) => (d ? new Date(String(d).replace(" ", "T")).getTime() : null),
}));
vi.mock("vue-router", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentSetupDialog from "./AgentSetupDialog.vue";

const part = {
	work_part: "WP-1",
	included: true,
	title: "Purchase Invoice",
	doctype: "Purchase Invoice",
	evidence: { made: 4 },
	transitions: [
		{
			key: "t1",
			state: "Draft",
			action: "Send",
			next_state: "Waiting",
			who: "You",
			agent_may: "prepare",
			approver: "",
			condition: "",
			readiness: "ready",
		},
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
		{
			key: "r1",
			title: "Draft Purchase Invoices",
			when: "09:00",
			when_options: [{ value: "09:00", label: "9:00 am" }],
			enabled: true,
		},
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
// a site-time stamp this many ms ago, written the way the server writes it
const ago = (ms) => {
	const d = new Date(Date.now() - ms);
	const p = (n) => String(n).padStart(2, "0");
	return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(
		d.getMinutes()
	)}:${p(d.getSeconds())}`;
};
const createBtn = (w) => w.find("[data-label='Create agent']");

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	limits.getAgentLimits.mockReset().mockResolvedValue({ can_create: true, max_per_owner: 5 });
});

describe("AgentSetupDialog final check", () => {
	it("keeps Create off while a blocker is left, and its button jumps to the step", async () => {
		const v = view({
			gate: {
				passed: false,
				hard: [{ id: "n", ok: false, message: "Name it", step: 5 }],
				info: [],
			},
		});
		const w = await mountIt(v);
		expect(createBtn(w).attributes("disabled")).toBeDefined();
		await w.find("[data-label='Go to Name and rules']").trigger("click");
		expect(w.find("[data-step-name]").text()).toBe("Name and rules");
	});

	it("shows the stacks the server picked from her work under What it knows", async () => {
		const w = await mountIt(
			view({ stacks: [{ name: "aerele.receivables", title: "Receivables" }] })
		);
		expect(w.find("[data-knows]").text()).toContain("Receivables");
		const none = await mountIt(view({ stacks: [] }));
		expect(none.find("[data-knows]").exists()).toBe(false);
	});

	it("calls setPlan with enabled false when a routine is switched off", async () => {
		const w = await mountIt(view());
		expect(createBtn(w).attributes("disabled")).toBeUndefined();
		api.setPlan.mockResolvedValue(view());
		await w.find("[data-routine='r1'] input.toggle").setValue(false);
		expect(api.setPlan).toHaveBeenCalledWith("SU-1", [
			{ key: "r1", when: "09:00", enabled: false },
		]);
	});

	it("emits created with the agent after the hold", async () => {
		vi.useFakeTimers();
		const w = await mountIt(view());
		api.create.mockResolvedValue({ created: true, agent: "UA-1" });
		await createBtn(w).trigger("click");
		await vi.advanceTimersByTimeAsync(700);
		expect(w.emitted("created")[0]).toEqual([
			"UA-1",
			{ added: false, routines: 0, agent_name: "" },
		]);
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
	it("default never rules name no supplier, so they fit an agent that emails customers", async () => {
		const w = await mountIt(view({ step: 5, template: "", answers: {} }));
		await flushPromises();
		const text = w.find("[data-never]").text();
		expect(text).toContain("Email anyone outside the company without asking you");
		expect(text).not.toContain("supplier");
	});

	it("says Saved in the new-agent setup, where each step is saved", async () => {
		const w = await mountIt(view({ step: 5, template: "", answers: {} }));
		await flushPromises();
		expect(w.find("[data-foot]").text()).toContain("Saved. You can close and come back.");
	});

	it("lists the fixed approval rule as Always on, with no remove button", async () => {
		const w = await mountIt(view({ step: 5, template: "", answers: {} }));
		await flushPromises();
		const fixed = w.find("[data-always-never]");
		expect(fixed.text()).toContain("Submit, pay, post or file anything without your approval");
		expect(fixed.text()).toContain("Always on");
		expect(fixed.find("button").exists()).toBe(false);
	});

	it("shows a template's title and line, never its id, and tags Best fit only when scored", async () => {
		api.match.mockResolvedValue({
			offers: {
				agents: [],
				templates: [
					{
						template: "site.quote-follow-up-93da",
						title: "Quote follow up",
						description: "Chases open quotes.",
					},
					{ template: "site.other-1", title: "Other", description: "x", best_fit: true },
				],
			},
		});
		const w = await mountIt(view({ step: 4, template: "" }));
		await flushPromises();
		const text = w.text();
		expect(text).toContain("Quote follow up");
		expect(text).toContain("Chases open quotes.");
		expect(text).not.toContain("site.quote-follow-up-93da");
		expect(text.match(/Best fit/g)).toHaveLength(1);
	});

	it("shows the chosen template's questions below that template", async () => {
		api.match.mockResolvedValue({
			offers: { agents: [], templates: [{ template: "T1", name: "Accounts helper" }] },
		});
		api.chooseTemplate.mockResolvedValue(view({ step: 4, template: "T1" }));
		api.templateQuestions.mockResolvedValue([
			{ key: "co", text: "Which company?", type: "text" },
		]);
		const w = await mountIt(view({ step: 4, template: "" }));
		await flushPromises();
		await w.find("[data-choice='template']").trigger("click");
		await flushPromises();
		const html = w.html();
		expect(html.indexOf("Accounts helper")).toBeLessThan(html.indexOf("Which company?"));
		expect(html.indexOf("Which company?")).toBeLessThan(html.indexOf("Start from scratch"));
	});

	it("choosing an agent calls chooseAgent and relabels the title and Create", async () => {
		api.match.mockResolvedValue({
			offers: {
				agents: [
					{ name: "UA-7", agent_name: "Bill helper", covers: ["Purchase Invoice"] },
				],
				templates: [],
			},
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

	it("saves a short typed day a moment after the last key, without listing parts", async () => {
		vi.useFakeTimers();
		api.saveDay.mockResolvedValue(view({ step: 2, day_text: "Pay bills" }));
		const w = await mountIt(view({ step: 2, day_text: "" }));
		await w.find("textarea").setValue("Pay bills");
		expect(api.saveDay).not.toHaveBeenCalled();
		await vi.advanceTimersByTimeAsync(1000);
		expect(api.saveDay).toHaveBeenCalledWith("SU-1", "Pay bills");
		expect(api.proposeParts).not.toHaveBeenCalled();
		expect(w.find("[data-propose]").exists()).toBe(false);
		vi.useRealTimers();
	});

	it("updates the list by itself once she stops typing, saving the text once and keeping her ticks", async () => {
		vi.useFakeTimers();
		let done;
		api.proposeParts.mockImplementation(() => new Promise((r) => (done = r)));
		const w = await mountIt(view({ step: 2, day_text: "", parts: [part] }));
		api.proposeParts.mockClear();
		const tick = w.find("input[type='checkbox']");
		tick.element.value = ""; // the stub reads the field's value: empty = unticked
		await tick.trigger("input");
		await w.find("textarea").setValue("I pay supplier bills");
		await vi.advanceTimersByTimeAsync(900);
		expect(api.proposeParts).not.toHaveBeenCalled();
		await vi.advanceTimersByTimeAsync(200);
		expect(api.proposeParts).toHaveBeenCalledWith("SU-1", "I pay supplier bills", [
			{ work_part: "WP-1", included: false },
		]);
		expect(api.saveDay).not.toHaveBeenCalled();
		expect(w.find("[data-updating]").exists()).toBe(true);
		done(view({ step: 3, day_text: "I pay supplier bills" }));
		await vi.advanceTimersByTimeAsync(10);
		expect(w.find("[data-updating]").exists()).toBe(false);
		expect(api.proposeParts).toHaveBeenCalledTimes(1);
		vi.useRealTimers();
	});

	it("Next waits for the list update that is still running", async () => {
		vi.useFakeTimers();
		let done;
		api.proposeParts.mockImplementation(() => new Promise((r) => (done = r)));
		const w = await mountIt(view({ step: 2, day_text: "", parts: [part] }));
		api.proposeParts.mockClear();
		await w.find("textarea").setValue("I pay supplier bills");
		await vi.advanceTimersByTimeAsync(1100);
		expect(w.find("[data-label='Next']").attributes("disabled")).toBeDefined();
		done(view({ step: 3, day_text: "I pay supplier bills", parts: [part] }));
		await vi.advanceTimersByTimeAsync(10);
		expect(w.find("[data-label='Next']").attributes("disabled")).toBeUndefined();
		vi.useRealTimers();
	});

	it("writes the step back after the list update, which the server moves on", async () => {
		vi.useFakeTimers();
		api.proposeParts.mockResolvedValue(view({ step: 3, day_text: "I pay supplier bills" }));
		const w = await mountIt(view({ step: 2, day_text: "" }));
		api.setStep.mockClear();
		await w.find("textarea").setValue("I pay supplier bills");
		await vi.advanceTimersByTimeAsync(1100);
		expect(api.setStep).toHaveBeenLastCalledWith("SU-1", 2);
		vi.useRealTimers();
	});

	it("writes the step back after a Start from choice, which the server moves on", async () => {
		api.match.mockResolvedValue({
			offers: { agents: [], templates: [{ template: "T1", title: "Money" }] },
		});
		api.chooseTemplate.mockResolvedValue(view({ step: 5, template: "T1" }));
		api.templateQuestions.mockResolvedValue([]);
		const w = await mountIt(view({ step: 4 }));
		await flushPromises();
		api.setStep.mockClear();
		await w.find("[data-choice='template']").trigger("click");
		await flushPromises();
		expect(api.setStep).toHaveBeenLastCalledWith("SU-1", 4);
	});

	it("at the agent limit only Add to is offered, and a new agent is not", async () => {
		limits.getAgentLimits.mockResolvedValue({ can_create: false, max_per_owner: 5, owned: 5 });
		api.match.mockResolvedValue({
			offers: {
				agents: [{ name: "UA-7", agent_name: "Bill helper", covers: [] }],
				templates: [{ template: "T1", name: "Accounts helper" }],
			},
		});
		const w = await mountIt(view({ step: 4 }));
		await flushPromises();
		expect(w.find("[data-at-cap]").text()).toContain("5 agents");
		expect(w.find("[data-choice='template']").exists()).toBe(false);
		expect(w.find("[data-choice='blank']").exists()).toBe(false);
		expect(w.find("[data-choice='agent']").exists()).toBe(true);
		expect(w.find("[data-cap-hint]").text()).toBe("To make a new agent, delete one first.");
	});

	it("adding to an agent goes from step 4 to the final check, with no step 5", async () => {
		api.match.mockResolvedValue({
			offers: {
				agents: [{ name: "UA-7", agent_name: "Bill helper", covers: [] }],
				templates: [],
			},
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
		const recent = ago(0);
		const fresh = view({
			name: "SU-2",
			step: 1,
			parts: [],
			day_text: "",
			profile: { looked_up_at: recent },
		});
		api.abandon.mockResolvedValue({ name: "SU-1", status: "abandoned" });
		api.readYou.mockResolvedValue(fresh);
		const w = await mountIt(
			view({ step: 3, modified: "2026-12-14 09:30:00", profile: { looked_up_at: recent } })
		);
		api.start.mockResolvedValue(fresh);
		await w.find("[data-start-over]").trigger("click");
		await flushPromises();
		expect(api.abandon).toHaveBeenCalledWith("SU-1");
		expect(w.find("[data-unfinished]").exists()).toBe(false);
		expect(w.find("[data-step-name]").text()).toBe("About you");
		// the profile is read again even when the last read is recent
		expect(api.readYou).toHaveBeenCalled();
	});

	it("asks about a step-1 setup that holds her day text, and reads an old profile again", async () => {
		api.readYou.mockResolvedValue(
			view({ step: 1, day_text: "I pay bills", modified: "2026-12-14 09:30:00" })
		);
		const w = await mountIt(
			view({
				step: 1,
				parts: [],
				day_text: "I pay bills",
				modified: ago(3 * 3600e3),
				profile: { looked_up_at: ago(3 * 3600e3) },
			})
		);
		expect(w.find("[data-unfinished]").exists()).toBe(true);
		expect(api.readYou).toHaveBeenCalled(); // its profile read is older than an hour
	});

	it("does not ask about a setup saved a moment ago", async () => {
		const now = ago(0);
		api.readYou.mockResolvedValue(view({ step: 1, parts: [], day_text: "I pay bills" }));
		const w = await mountIt(
			view({ step: 1, parts: [], day_text: "I pay bills", modified: now })
		);
		expect(w.find("[data-unfinished]").exists()).toBe(false);
	});

	it("asks when the setup was started earlier, even if the row was saved a moment ago", async () => {
		api.readYou.mockResolvedValue(view({ step: 1, parts: [], day_text: "I pay bills" }));
		const w = await mountIt(
			view({
				step: 1,
				parts: [],
				day_text: "I pay bills",
				modified: ago(0),
				created: ago(3 * 3600e3),
			})
		);
		expect(w.find("[data-unfinished]").exists()).toBe(true);
	});

	it("shows no banner for a fresh setup", async () => {
		api.readYou.mockResolvedValue(view({ step: 1, parts: [], day_text: "" }));
		const w = await mountIt(view({ step: 1, parts: [], day_text: "" }));
		expect(w.find("[data-unfinished]").exists()).toBe(false);
	});
});

describe("AgentSetupDialog edit mode", () => {
	const edit = { agent: "UA-1", agent_name: "Bills", changes: ["Name: Bills to Invoices"] };
	const open = async () => {
		api.startEdit.mockResolvedValue(
			view({
				step: 5,
				edit,
				identity: { agent_name: "Invoices" },
				answers: { never: ["Pay"], never_confirmed: true },
			})
		);
		api.answer.mockResolvedValue(
			view({ step: 6, edit, identity: { agent_name: "Invoices" } })
		);
		api.saveEdit.mockResolvedValue({ saved: true, agent: "UA-1", agent_name: "Invoices" });
		const w = mount(AgentSetupDialog, {
			props: { modelValue: true, editAgent: { name: "UA-1", agent_name: "Bills" } },
		});
		await flushPromises();
		return w;
	};

	it("opens on Name and rules without a Back, and never starts a new setup", async () => {
		const w = await open();
		expect(api.startEdit).toHaveBeenCalledWith("UA-1");
		expect(api.start).not.toHaveBeenCalled();
		expect(w.find("[data-step-name]").text()).toBe("Rules");
		expect(w.find("[data-label='Back']").exists()).toBe(false);
	});

	it("shows a two step header, Rules then Check, not six bars", async () => {
		const w = await open();
		expect(w.findAll("[data-bar]")).toHaveLength(2);
		expect(w.findAll("[data-bar='on']")).toHaveLength(1);
		await w.find("[data-label='Next']").trigger("click");
		await flushPromises();
		expect(w.find("[data-step-name]").text()).toBe("Check");
		expect(w.findAll("[data-bar='on']")).toHaveLength(2);
	});

	it("does not say Saved in Change rules, where nothing is saved until Save", async () => {
		const w = await open();
		expect(w.find("[data-foot]").text()).not.toContain("Saved");
	});

	it("shows the existing never rules and keeps the stored face when she changes none", async () => {
		const w = await open();
		expect(w.find("[data-never]").text()).toContain("Pay");
		await w.find("[data-label='Next']").trigger("click");
		await flushPromises();
		const sent = api.answer.mock.calls.at(-1)[1];
		expect(sent.avatar_shape).toBe("");
		expect(sent.avatar_color).toBe("");
	});

	it("shows what changes on the last step and Save writes it to the agent", async () => {
		const w = await open();
		await w.find("[data-label='Next']").trigger("click");
		await flushPromises();
		expect(w.find("[data-edit-changes]").text()).toContain("Name: Bills to Invoices");
		expect(api.runGate).not.toHaveBeenCalled();
		await w.find("[data-label='Save']").trigger("click");
		await flushPromises();
		expect(api.saveEdit).toHaveBeenCalledWith("SU-1");
		expect(w.emitted("edited")).toBeTruthy();
	});
});

describe("AgentSetupDialog step minimums and loading", () => {
	const next = (w) => w.find("[data-label='Next']");
	const stuck = (w) => next(w).attributes("disabled") !== undefined;

	it("shows a calm loading state, not plain text, while the first screen loads", async () => {
		let release;
		api.start.mockReturnValue(new Promise((r) => (release = r)));
		const w = mount(AgentSetupDialog, { props: { modelValue: true } });
		await flushPromises();
		expect(w.find("[data-loading]").text()).toContain(
			"Reading your work from the last 90 days..."
		);
		expect(stuck(w)).toBe(true);
		release(view({ step: 1, parts: [] }));
		api.readYou.mockResolvedValue(view({ step: 1, parts: [] }));
		await flushPromises();
		expect(w.find("[data-loading]").exists()).toBe(false);
	});

	it("keeps Next closed while About you is read, and opens it after", async () => {
		let release;
		api.readYou.mockReturnValue(new Promise((r) => (release = r)));
		const w = await mountIt(view({ step: 1, profile: {}, parts: [] }));
		expect(stuck(w)).toBe(true);
		release(view({ step: 1, parts: [] }));
		await flushPromises();
		expect(stuck(w)).toBe(false);
	});

	it("Your day needs a line about the day, and says so", async () => {
		const w = await mountIt(view({ step: 2, day_text: "", parts: [] }));
		expect(stuck(w)).toBe(true);
		expect(w.find("[data-hint]").text()).toBe("Write a line about your day to go on.");
		await w.find("textarea").setValue("I approve bills");
		expect(stuck(w)).toBe(false);
	});

	it("Your workflows needs one part ticked", async () => {
		const w = await mountIt(view({ step: 3, parts: [{ ...part, included: false }] }));
		expect(stuck(w)).toBe(true);
		expect(w.find("[data-hint]").text()).toBe("Tick at least one part of your work to go on.");
	});

	it("Start from needs a choice when there is more than one start", async () => {
		api.match.mockResolvedValue({
			offers: { agents: [], templates: [{ template: "t1", title: "T" }] },
		});
		const w = await mountIt(view({ step: 4, template: "" }));
		expect(stuck(w)).toBe(true);
		expect(w.find("[data-hint]").text()).toBe("Pick where to start to go on.");
		api.chooseTemplate.mockResolvedValue(view({ step: 4, template: "" }));
		await w.find("[data-choice='blank']").trigger("click");
		await flushPromises();
		expect(stuck(w)).toBe(false);
	});

	it("Start from with blank as the only start opens Next by itself", async () => {
		api.match.mockResolvedValue({ offers: { agents: [], templates: [] } });
		api.chooseTemplate.mockResolvedValue(view({ step: 4, template: "" }));
		const w = await mountIt(view({ step: 4, template: "" }));
		await flushPromises();
		expect(stuck(w)).toBe(false);
	});

	it("a failed load shows the error and Retry, never an empty step", async () => {
		api.start.mockRejectedValueOnce(new Error("boom"));
		const w = mount(AgentSetupDialog, { props: { modelValue: true } });
		await flushPromises();
		expect(w.find("[data-load-failed]").exists()).toBe(true);
		api.start.mockResolvedValue(view({ step: 1 }));
		api.readYou.mockResolvedValue(view({ step: 1 }));
		await w.find("[data-retry]").trigger("click");
		await flushPromises();
		expect(w.find("[data-load-failed]").exists()).toBe(false);
		expect(w.find("[data-step='read-you']").exists()).toBe(true);
	});

	it("a step whose read fails offers Retry in its place", async () => {
		api.readYou.mockRejectedValueOnce(new Error("nope"));
		const w = await mountIt(view({ step: 1, profile: {}, parts: [] }));
		expect(w.find("[data-load-failed]").exists()).toBe(true);
		expect(w.find("[data-step='read-you']").exists()).toBe(false);
		expect(stuck(w)).toBe(true);
		api.readYou.mockResolvedValue(view({ step: 1, parts: [] }));
		await w.find("[data-retry]").trigger("click");
		await flushPromises();
		expect(w.find("[data-step='read-you']").exists()).toBe(true);
	});
});

describe("AgentSetupDialog opened with a template", () => {
	it("opens on Start from with that template picked, even one outside the top offers", async () => {
		const v = view({ step: 1, template: "" });
		api.start.mockResolvedValue(v);
		api.match.mockResolvedValue({
			...v,
			offers: { agents: [], templates: [{ template: "aerele.other", title: "Other" }] },
		});
		api.chooseTemplate.mockResolvedValue({ ...v, template: "site.chase-1a2b" });
		api.templateQuestions.mockResolvedValue([]);
		const w = mount(AgentSetupDialog, {
			props: {
				modelValue: true,
				template: { id: "site.chase-1a2b", name: "Chase payments" },
			},
		});
		await flushPromises();
		expect(api.chooseTemplate).toHaveBeenCalledWith("SU-1", "site.chase-1a2b");
		expect(w.find("[data-step-name]").text()).toBe("Start from");
		expect(w.find("[data-choice='template']").text()).toContain("Chase payments");
	});
});

describe("AgentSetupDialog opened with a template that fits nothing", () => {
	it("stays on Start from with it picked, never skipped", async () => {
		const v = view({ step: 1, template: "" });
		api.start.mockResolvedValue(v);
		api.match.mockResolvedValue({
			...v,
			offers: { agents: [], templates: [], has_templates: true },
		});
		api.chooseTemplate.mockResolvedValue({ ...v, template: "site.chase-1a2b" });
		api.templateQuestions.mockResolvedValue([]);
		const w = mount(AgentSetupDialog, {
			props: {
				modelValue: true,
				template: { id: "site.chase-1a2b", name: "Chase payments" },
			},
		});
		await flushPromises();
		expect(api.chooseTemplate).toHaveBeenCalledTimes(1);
		expect(w.find("[data-step-name]").text()).toBe("Start from");
		expect(w.find("[data-choice='template']").text()).toContain("Chase payments");
	});
});

describe("AgentSetupDialog opens a new agent", () => {
	const fresh1 = () => view({ step: 1, template: "", parts: [] });
	const offer = (v) => ({
		...v,
		offers: { agents: [], templates: [{ template: "t1", title: "Chase payments" }] },
	});
	const mountNew = async () => {
		const v = fresh1();
		api.start.mockResolvedValue(v);
		api.readYou.mockResolvedValue(v);
		api.match.mockResolvedValue(offer(v));
		api.chooseTemplate.mockResolvedValue({ ...v, template: "t1" });
		api.templateQuestions.mockResolvedValue([]);
		const w = mount(AgentSetupDialog, { props: { modelValue: true } });
		await flushPromises();
		return w;
	};

	it("opens a new agent on About you, even when templates are on offer (no Start from screen first)", async () => {
		const w = await mountNew();
		expect(w.find("[data-step='start']").exists()).toBe(false);
		expect(w.find("[data-step-name]").text()).toBe("About you");
		expect(w.find("[data-label='Next']").exists()).toBe(true);
	});
});

describe("AgentSetupDialog Start from fit", () => {
	const at3 = (offers) => {
		const v = view({ step: 3, template: "" });
		api.chooseTemplate.mockResolvedValue(view({ step: 5, template: "" }));
		api.match.mockResolvedValue({ ...v, offers });
		api.setStep.mockResolvedValue({});
		return mountIt(v);
	};
	const stepName = (w) => w.find("[data-step-name]").text();

	it("skips Start from when no agent and no template fits, and Back from Name and rules goes to step 3", async () => {
		const w = await at3({ agents: [], templates: [], has_templates: true });
		await w.find("[data-label='Next']").trigger("click");
		await flushPromises();
		expect(api.chooseTemplate).toHaveBeenCalledWith("SU-1", "");
		expect(stepName(w)).toBe("Name and rules");
		await w.find("[data-label='Back']").trigger("click");
		await flushPromises();
		expect(stepName(w)).toBe("Your workflows");
	});

	it("shows the step with the fitting offers and Start from scratch when something fits", async () => {
		const w = await at3({
			agents: [],
			templates: [{ template: "t1", title: "Chase payments" }],
			has_templates: true,
		});
		await w.find("[data-label='Next']").trigger("click");
		await flushPromises();
		expect(stepName(w)).toBe("Start from");
		expect(w.find("[data-choice='template']").text()).toContain("Chase payments");
		expect(w.find("[data-choice='blank']").text()).toContain("Start from scratch");
		expect(api.chooseTemplate).not.toHaveBeenCalled();
	});
});
