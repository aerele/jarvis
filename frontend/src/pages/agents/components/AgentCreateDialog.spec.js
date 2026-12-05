import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ createAgent: vi.fn(), getAgentLimits: vi.fn() }));
const ua = vi.hoisted(() => ({ startUserAgentChat: vi.fn() }));
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("@/api/userAgents", () => ua);
vi.mock("vue-router", () => ({ useRouter: () => router }));
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentCreateDialog from "./AgentCreateDialog.vue";

const mountWizard = (extra = {}) =>
	mount(AgentCreateDialog, { props: { modelValue: true, ...extra } });
const click = (w, label) => w.find(`[data-label='${label}']`).trigger("click");

beforeEach(() => {
	api.createAgent.mockReset();
	api.getAgentLimits.mockReset();
	api.getAgentLimits.mockResolvedValue({});
	ua.startUserAgentChat.mockReset();
	router.push.mockReset();
});
afterEach(() => vi.useRealTimers());

describe("AgentCreateDialog wizard", () => {
	it("starts on step 1 with the preview, the name, four shape tiles and eight swatches", () => {
		const w = mountWizard();
		expect(w.find("h2").text()).toBe("Name and look");
		expect(w.find("[data-label='Name']").exists()).toBe(true);
		expect(w.findAll("[data-shape]")).toHaveLength(4);
		expect(w.findAll("[data-color]")).toHaveLength(8);
		expect(w.find("select").exists()).toBe(false);
		const html = w.html();
		expect(html.indexOf("data-look-preview")).toBeLessThan(html.indexOf('data-label="Name"'));
		expect(html.indexOf('data-label="Name"')).toBeLessThan(html.indexOf("data-shapes"));
	});

	it("shows the face once and the typed name as a head on every step", async () => {
		const w = mountWizard();
		expect(w.findAll("[data-look-preview]")).toHaveLength(1);
		expect(w.find("[data-head-name]").text()).toBe("Your new agent");
		expect(w.find("[data-head-name]").classes()).toContain("text-ink-gray-6");
		await w.find("input.fc").setValue("Sales bot");
		for (let i = 0; i < 2; i++) {
			expect(w.findAll("[data-look-preview]")).toHaveLength(1);
			expect(w.find("[data-head-name]").text()).toBe("Sales bot");
			await click(w, "Next");
		}
		expect(w.findAll("[data-look-preview]")).toHaveLength(1);
	});

	it("the job prop fills step 2, and the chosen starter looks selected", async () => {
		const w = mountWizard({ job: "Watch stock and tell me early." });
		await w.find("input.fc").setValue("Stock bot");
		await click(w, "Next");
		expect(w.find("textarea.fc").element.value).toBe("Watch stock and tell me early.");
		expect(w.find("textarea.fc").attributes("data-label")).toBe("Its job");
		expect(w.text()).toContain("Or start from");
		await click(w, "Watch stock levels");
		expect(w.find("[data-selected='true']").attributes("data-label")).toBe(
			"Watch stock levels"
		);
	});

	it("step 3 rows: two green checks and a lock, and the hint", async () => {
		const w = mountWizard();
		await w.find("input.fc").setValue("Stock bot");
		await click(w, "Next");
		await click(w, "Next");
		const icons = w.findAll("[data-ability-lines] i").map((i) => i.attributes("name"));
		expect(icons).toEqual(["check-circle", "check-circle", "lock"]);
		expect(w.text()).toContain("You can change all of this later in its settings.");
	});

	it("shows no step counter on any step", async () => {
		const w = mountWizard();
		await w.find("input.fc").setValue("Sales bot");
		for (let i = 0; i < 3; i++) {
			expect(w.text()).not.toMatch(/\d of 3/);
			expect(w.find("[data-step-indicator]").exists()).toBe(false);
			if (i < 2) await click(w, "Next");
		}
	});

	it("the picks change the look that Create sends", async () => {
		api.createAgent.mockResolvedValue({ name: "UA-1" });
		ua.startUserAgentChat.mockResolvedValue({ conversation: "C9", agent: "UA-1" });
		const w = mountWizard();
		await w.find("input.fc").setValue("Sales bot");
		await w.find("[data-shape='hexagon']").trigger("click");
		await w.find("[data-color='#db2777']").trigger("click");
		expect(w.find("[data-look-preview]").attributes("style")).toContain("#db2777");
		await click(w, "Next");
		await click(w, "Next");
		await click(w, "Create");
		await flushPromises();
		expect(api.createAgent).toHaveBeenCalledWith(
			expect.objectContaining({ avatar_shape: "hexagon", avatar_color: "#db2777" })
		);
	});

	it("keeps Back, Next and Create in the real Dialog actions slot", async () => {
		const w = mountWizard();
		expect(w.find(".dialog-actions [data-label='Next']").exists()).toBe(true);
		expect(w.find(".dialog-actions [data-label='Back']").exists()).toBe(false);
		await w.find("input.fc").setValue("Sales bot");
		await click(w, "Next");
		expect(w.find(".dialog-actions [data-label='Back']").exists()).toBe(true);
		await click(w, "Next");
		expect(w.find(".dialog-actions [data-label='Create']").exists()).toBe(true);
	});

	it("does not leave step 1 without a name", async () => {
		const w = mountWizard();
		await click(w, "Next");
		expect(w.find("h2").text()).toBe("Name and look");
		expect(w.find(".err").text()).toBe("Give your agent a name.");
	});

	it("step 2 asks for the job and the four quick picks fill the text, which stays editable", async () => {
		const w = mountWizard();
		await w.find("input.fc").setValue("Stock bot");
		await click(w, "Next");
		expect(w.find("h2").text()).toBe("What is its job?");
		const picks = [
			"Follow up with customers",
			"Remind about overdue invoices",
			"Watch stock levels",
			"Answer questions about my data",
		];
		for (const p of picks) expect(w.find(`[data-label='${p}']`).exists()).toBe(true);
		await click(w, "Watch stock levels");
		expect(w.find("textarea.fc").element.value).toMatch(/stock levels/i);
		await w.find("textarea.fc").setValue("Watch stock and tell me early.");
		expect(w.find("textarea.fc").element.value).toBe("Watch stock and tell me early.");
	});

	it("step 3 lists what every agent may do, with no level choice", async () => {
		const w = mountWizard();
		await w.find("input.fc").setValue("Stock bot");
		await click(w, "Next");
		await click(w, "Next");
		expect(w.find("h2").text()).toBe("What may it do?");
		expect(w.find("[data-ability-lines]").text()).toContain("Reads records and runs reports");
		expect(w.find("[data-ability]").exists()).toBe(false);
		expect(w.text()).not.toContain("Read only");
	});

	it("Back keeps what was typed", async () => {
		const w = mountWizard();
		await w.find("input.fc").setValue("Stock bot");
		await click(w, "Next");
		await w.find("textarea.fc").setValue("My job text");
		await click(w, "Back");
		expect(w.find("input.fc").element.value).toBe("Stock bot");
		await click(w, "Next");
		expect(w.find("textarea.fc").element.value).toBe("My job text");
	});

	it("Create sends the name, look and job, then opens the agent's own thread", async () => {
		const dto = { name: "UA-1", agent_name: "Stock bot" };
		api.createAgent.mockResolvedValue(dto);
		ua.startUserAgentChat.mockResolvedValue({
			conversation: "C9",
			agent: "UA-1",
			agent_name: "Stock bot",
		});
		const w = mountWizard();
		await w.find("input.fc").setValue("Stock bot");
		await click(w, "Next");
		await w.find("textarea.fc").setValue("Watch stock.");
		await click(w, "Next");
		await click(w, "Create");
		await flushPromises();
		expect(api.createAgent).toHaveBeenCalledWith({
			agent_name: "Stock bot",
			avatar_shape: "circle",
			avatar_color: "#2563eb",
			job: "Watch stock.",
			enabled: 1,
		});
		expect(w.emitted("created")[0]).toEqual([dto]);
		expect(ua.startUserAgentChat).toHaveBeenCalledWith("UA-1");
		expect(router.push).toHaveBeenCalledWith("/c/C9");
		expect(w.emitted("update:modelValue").at(-1)).toEqual([false]);
	});

	it("closes the dialog before the route is pushed, and leaves nothing open on top of the thread", async () => {
		api.createAgent.mockResolvedValue({ name: "UA-1", agent_name: "Stock bot" });
		ua.startUserAgentChat.mockResolvedValue({ conversation: "C9", agent: "UA-1" });
		const w = mount(AgentCreateDialog, {
			props: {
				modelValue: true,
				"onUpdate:modelValue": (v) => w.setProps({ modelValue: v }),
			},
		});
		let openAtPush = null;
		router.push.mockImplementation(
			() => (openAtPush = w.emitted("update:modelValue")?.at(-1)?.[0])
		);
		await w.find("input.fc").setValue("Stock bot");
		await click(w, "Next");
		await click(w, "Next");
		await click(w, "Create");
		await flushPromises();
		expect(router.push).toHaveBeenCalledWith("/c/C9");
		expect(openAtPush).toBe(false);
		expect(w.props("modelValue")).toBe(false);
		expect(w.find(".dialog").exists()).toBe(false);
		router.push.mockReset();
	});

	it("never hands the new agent to the root chat", async () => {
		const src = (await import("node:fs")).readFileSync(
			"src/pages/agents/components/AgentCreateDialog.vue",
			"utf8"
		);
		expect(src).not.toMatch(/chatPrefill|Help me set up/);
	});

	it("shows Getting the agent ready while the agent syncs, asks every 3 s, then opens the thread", async () => {
		vi.useFakeTimers();
		api.createAgent.mockResolvedValue({ name: "UA-1", agent_name: "Stock bot" });
		ua.startUserAgentChat
			.mockRejectedValueOnce(new Error("not synced"))
			.mockRejectedValueOnce(new Error("not synced"))
			.mockResolvedValue({ conversation: "C9", agent: "UA-1" });
		const w = mountWizard();
		await w.find("input.fc").setValue("Stock bot");
		await click(w, "Next");
		await click(w, "Next");
		await click(w, "Create");
		await vi.advanceTimersByTimeAsync(0);
		expect(w.text()).toContain("Getting Stock bot ready. This takes a few seconds.");
		expect(router.push).not.toHaveBeenCalled();
		await vi.advanceTimersByTimeAsync(3000);
		expect(ua.startUserAgentChat).toHaveBeenCalledTimes(2);
		await vi.advanceTimersByTimeAsync(3000);
		expect(ua.startUserAgentChat).toHaveBeenCalledTimes(3);
		expect(router.push).toHaveBeenCalledWith("/c/C9");
	});

	it("after 2 minutes says the agent is not ready and offers Try again", async () => {
		vi.useFakeTimers();
		api.createAgent.mockResolvedValue({ name: "UA-1", agent_name: "Stock bot" });
		ua.startUserAgentChat.mockRejectedValue(new Error("not synced"));
		const w = mountWizard();
		await w.find("input.fc").setValue("Stock bot");
		await click(w, "Next");
		await click(w, "Next");
		await click(w, "Create");
		await vi.advanceTimersByTimeAsync(2 * 60 * 1000 + 3500);
		expect(w.text()).toContain("not ready yet");
		expect(w.find("[data-label='Try again']").exists()).toBe(true);
	});

	it("a refused create shows the reason and creates nothing else", async () => {
		api.createAgent.mockRejectedValue(new Error("You have 5 of 5 agents."));
		const w = mountWizard();
		await w.find("input.fc").setValue("Stock bot");
		await click(w, "Next");
		await click(w, "Next");
		await click(w, "Create");
		await flushPromises();
		expect(w.find(".err").text()).toContain("5 of 5");
		expect(w.emitted("created")).toBeUndefined();
		expect(ua.startUserAgentChat).not.toHaveBeenCalled();
	});
});

describe("AgentCreateDialog computer switch", () => {
	const withOffer = (offered) => {
		api.getAgentLimits.mockResolvedValue({ computer_available: offered });
	};
	const toLastStep = async (w) => {
		await w.find("input.fc").setValue("Sales bot");
		await click(w, "Next");
		await click(w, "Next");
	};

	it("is on by default in the last step where the site offers a computer, and is sent", async () => {
		withOffer(true);
		api.createAgent.mockResolvedValue({ name: "UA-1" });
		ua.startUserAgentChat.mockResolvedValue({ conversation: "C9", agent: "UA-1" });
		const w = mountWizard();
		await flushPromises();
		await toLastStep(w);
		expect(w.text()).toContain("Give it a computer");
		expect(w.find("[data-computer-switch] .toggle").element.checked).toBe(true);
		await click(w, "Create");
		await flushPromises();
		expect(api.createAgent).toHaveBeenCalledWith(expect.objectContaining({ computer: true }));
	});

	it("can be switched off and then sends false", async () => {
		withOffer(true);
		api.createAgent.mockResolvedValue({ name: "UA-1" });
		ua.startUserAgentChat.mockResolvedValue({ conversation: "C9", agent: "UA-1" });
		const w = mountWizard();
		await flushPromises();
		await toLastStep(w);
		await w.find("[data-computer-switch] .toggle").setValue(false);
		await click(w, "Create");
		await flushPromises();
		expect(api.createAgent).toHaveBeenCalledWith(expect.objectContaining({ computer: false }));
	});

	it("is not shown, and not sent, where the site has no computer", async () => {
		withOffer(false);
		api.createAgent.mockResolvedValue({ name: "UA-1" });
		ua.startUserAgentChat.mockResolvedValue({ conversation: "C9", agent: "UA-1" });
		const w = mountWizard();
		await flushPromises();
		await toLastStep(w);
		expect(w.find("[data-computer-switch]").exists()).toBe(false);
		await click(w, "Create");
		await flushPromises();
		expect(api.createAgent.mock.calls[0][0]).not.toHaveProperty("computer");
	});

	it("shows the backend's plain refusal and stays on the step", async () => {
		withOffer(true);
		api.createAgent.mockRejectedValue({ messages: ["The computer needs a Read only agent."] });
		const w = mountWizard();
		await flushPromises();
		await toLastStep(w);
		await click(w, "Create");
		await flushPromises();
		expect(w.find(".err").text()).toContain("The computer needs a Read only agent.");
		expect(w.find("[data-label='Create']").exists()).toBe(true);
	});
});
