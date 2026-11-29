import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const fw = vi.hoisted(() => ({ deleteAgent: vi.fn() }));
const ua = vi.hoisted(() => ({ resetUserAgentChat: vi.fn() }));
vi.mock("@/api/agentsFramework", () => fw);
vi.mock("@/api/userAgents", () => ua);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);
vi.mock("@/components/list/TabBar.vue", () => ({
	default: {
		props: ["tabs", "modelValue"],
		template:
			"<div class='tabs'><span v-for='t in tabs' :key='t.value' class='tab'>{{ t.label }}</span></div>",
	},
}));
vi.mock("./AgentBriefTab.vue", () => ({ default: { template: "<div class='tab-body' />" } }));
vi.mock("./AgentRoutinesTab.vue", () => ({ default: { template: "<div class='tab-body' />" } }));
vi.mock("./AgentIntegrationsTab.vue", () => ({
	default: { template: "<div class='tab-body' />" },
}));
vi.mock("./AgentMemoryTab.vue", () => ({ default: { template: "<div class='tab-body' />" } }));
vi.mock("./AgentRunsTab.vue", () => ({ default: { template: "<div class='tab-body' />" } }));
vi.mock("./AgentAccessDialog.vue", () => ({ default: { template: "<div class='access' />" } }));

import { toast } from "frappe-ui";
import AgentPanel from "./AgentPanel.vue";

const agent = (extra = {}) => ({
	name: "UA-1",
	agent_name: "Sales bot",
	enabled: true,
	is_owner: true,
	avatar: { shape: "circle", color: "#2563eb" },
	...extra,
});
const mountPanel = (props = {}) => mount(AgentPanel, { props: { agent: agent(), ...props } });
const open = (w) => w.find(".dropdown-trigger").trigger("click");
const item = (w, label) => w.find(`[data-option='${label}']`);

beforeEach(() => {
	fw.deleteAgent.mockReset();
	ua.resetUserAgentChat.mockReset();
});

describe("AgentPanel header", () => {
	it("has no Chat button: the chat is the page", () => {
		const w = mountPanel();
		expect(w.find("[data-label='Chat']").exists()).toBe(false);
	});

	it("keeps the five tabs for the owner and four for a shared user", () => {
		expect(
			mountPanel()
				.findAll(".tab")
				.map((t) => t.text())
		).toEqual(["Brief", "Routines", "Integrations", "Memories", "Runs"]);
		const shared = mountPanel({ agent: agent({ is_owner: false }) });
		expect(shared.findAll(".tab")).toHaveLength(4);
	});

	it("shows Share to the owner and the badge to a shared user", () => {
		expect(mountPanel().find("[data-label='Share']").exists()).toBe(true);
		const w = mountPanel({ agent: agent({ is_owner: false }) });
		expect(w.find("[data-label='Share']").exists()).toBe(false);
		expect(w.text()).toContain("Shared with you");
	});

	it("the owner's menu has Start over and Delete agent", async () => {
		const w = mountPanel();
		await open(w);
		expect(item(w, "Start over").exists()).toBe(true);
		expect(item(w, "Delete agent").exists()).toBe(true);
	});

	it("a shared user's menu has Start over only", async () => {
		const w = mountPanel({ agent: agent({ is_owner: false }) });
		await open(w);
		expect(item(w, "Start over").exists()).toBe(true);
		expect(item(w, "Delete agent").exists()).toBe(false);
	});

	it("without a thread there is no Start over", async () => {
		const w = mountPanel({ thread: false });
		await open(w);
		expect(item(w, "Start over").exists()).toBe(false);
		expect(item(w, "Delete agent").exists()).toBe(true);
	});
});

describe("Start over", () => {
	it("asks first, then resets and tells the frame the new thread", async () => {
		const res = { conversation: "C2", agent: "UA-1" };
		ua.resetUserAgentChat.mockResolvedValue(res);
		const w = mountPanel();
		await open(w);
		await item(w, "Start over").trigger("click");
		expect(ua.resetUserAgentChat).not.toHaveBeenCalled();
		expect(w.find(".dialog").text()).toContain(
			"This starts a fresh chat with Sales bot. The old chat is archived."
		);
		await w.find(".dialog [data-confirm]").trigger("click");
		await flushPromises();
		expect(ua.resetUserAgentChat).toHaveBeenCalledWith("UA-1");
		expect(w.emitted("restarted")[0]).toEqual([res]);
		expect(w.find(".dialog").exists()).toBe(false);
	});

	it("Cancel resets nothing", async () => {
		const w = mountPanel();
		await open(w);
		await item(w, "Start over").trigger("click");
		await w.find(".dialog [data-label='Cancel']").trigger("click");
		expect(ua.resetUserAgentChat).not.toHaveBeenCalled();
		expect(w.find(".dialog").exists()).toBe(false);
	});

	it("shows the server's refusal and stays", async () => {
		const err = vi.spyOn(toast, "error");
		ua.resetUserAgentChat.mockRejectedValue(new Error("This agent is off."));
		const w = mountPanel();
		await open(w);
		await item(w, "Start over").trigger("click");
		await w.find(".dialog [data-confirm]").trigger("click");
		await flushPromises();
		expect(err).toHaveBeenCalled();
		expect(w.emitted("restarted")).toBeFalsy();
	});
});

describe("Delete agent", () => {
	it("the owner deletes after a confirmation", async () => {
		fw.deleteAgent.mockResolvedValue({ name: "UA-1" });
		const w = mountPanel();
		await open(w);
		await item(w, "Delete agent").trigger("click");
		expect(fw.deleteAgent).not.toHaveBeenCalled();
		expect(w.find(".dialog").text()).toContain("Delete Sales bot?");
		await w.find(".dialog [data-confirm]").trigger("click");
		await flushPromises();
		expect(fw.deleteAgent).toHaveBeenCalledWith("UA-1");
		expect(w.emitted("deleted")[0]).toEqual(["UA-1"]);
	});

	it("shows the server's refusal and keeps the agent", async () => {
		const err = vi.spyOn(toast, "error");
		fw.deleteAgent.mockRejectedValue(new Error("Other people have routines on this agent."));
		const w = mountPanel();
		await open(w);
		await item(w, "Delete agent").trigger("click");
		await w.find(".dialog [data-confirm]").trigger("click");
		await flushPromises();
		expect(err).toHaveBeenCalled();
		expect(w.emitted("deleted")).toBeFalsy();
	});
});
