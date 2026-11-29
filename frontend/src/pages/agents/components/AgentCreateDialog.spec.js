import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ createAgent: vi.fn() }));
const ua = vi.hoisted(() => ({ startUserAgentChat: vi.fn() }));
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("@/api/userAgents", () => ua);
vi.mock("vue-router", () => ({ useRouter: () => router }));
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentCreateDialog from "./AgentCreateDialog.vue";

const mountWizard = () => mount(AgentCreateDialog, { props: { modelValue: true } });
const click = (w, label) => w.find(`[data-label='${label}']`).trigger("click");

beforeEach(() => {
	api.createAgent.mockReset();
	ua.startUserAgentChat.mockReset();
	router.push.mockReset();
});
afterEach(() => vi.useRealTimers());

describe("AgentCreateDialog wizard", () => {
	it("starts on step 1 of 3 with the name and the look", () => {
		const w = mountWizard();
		expect(w.find("[data-step-indicator]").text()).toBe("1 of 3");
		expect(w.find("h2").text()).toBe("Name and look");
		const labels = w.findAll("[data-label]").map((n) => n.attributes("data-label"));
		expect(labels.filter((l) => ["Name", "Shape", "Colour"].includes(l))).toEqual([
			"Name",
			"Shape",
			"Colour",
		]);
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
		expect(w.find("[data-step-indicator]").text()).toBe("1 of 3");
		expect(w.find(".err").text()).toBe("Give your agent a name.");
	});

	it("step 2 asks for the job and the four quick picks fill the text, which stays editable", async () => {
		const w = mountWizard();
		await w.find("input.fc").setValue("Stock bot");
		await click(w, "Next");
		expect(w.find("[data-step-indicator]").text()).toBe("2 of 3");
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

	it("step 3 is the two-option choice and defaults to Read only", async () => {
		const w = mountWizard();
		await w.find("input.fc").setValue("Stock bot");
		await click(w, "Next");
		await click(w, "Next");
		expect(w.find("[data-step-indicator]").text()).toBe("3 of 3");
		expect(w.find("[data-ability='read']").attributes("aria-pressed")).toBe("true");
		expect(w.find("[data-ability='change']").attributes("aria-pressed")).toBe("false");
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

	it("Create sends the name, look, job and ability, then opens the agent's own thread", async () => {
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
		await w.find("[data-ability='change']").trigger("click");
		await click(w, "Create");
		await flushPromises();
		expect(api.createAgent).toHaveBeenCalledWith({
			agent_name: "Stock bot",
			avatar_shape: "circle",
			avatar_color: "#2563eb",
			job: "Watch stock.",
			ability: "change",
			enabled: 1,
		});
		expect(w.emitted("created")[0]).toEqual([dto]);
		expect(ua.startUserAgentChat).toHaveBeenCalledWith("UA-1");
		expect(router.push).toHaveBeenCalledWith("/c/C9");
		expect(w.emitted("update:modelValue").at(-1)).toEqual([false]);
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
		expect(w.text()).toContain("Getting the agent ready");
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
