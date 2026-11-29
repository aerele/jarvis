import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ listAgents: vi.fn(), getAgentLimits: vi.fn() }));
const ua = vi.hoisted(() => ({ startUserAgentChat: vi.fn() }));
const prefill = vi.hoisted(() => ({ setChatPrefill: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("@/api/userAgents", () => ua);
vi.mock("@/composables/chatPrefill", () => prefill);
const route = vi.hoisted(() => ({ hash: "", name: "AgentsList", query: {} }));
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
vi.mock("vue-router", () => ({ useRoute: () => route, useRouter: () => router }));
vi.mock("frappe-ui", async () => (await import("./components/frappeUiStubs.js")).stubs);
vi.mock("@/components/JvSpinner.vue", () => ({ default: { template: "<i class='spinner' />" } }));
vi.mock("@/components/LayoutHeader.vue", () => ({
	default: {
		template: "<header><slot name='left-header' /><slot name='right-header' /></header>",
	},
}));
vi.mock("./components/AgentPanel.vue", () => ({
	default: {
		name: "AgentPanel",
		props: ["agent", "thread"],
		emits: ["deleted"],
		template:
			"<div class='panel' :data-agent='agent.name' :data-thread='String(thread)'><button class='gone' @click=\"$emit('deleted', agent.name)\" /></div>",
	},
}));
vi.mock("./components/AgentCreateDialog.vue", () => ({
	default: {
		props: ["modelValue"],
		emits: ["created"],
		template:
			"<div v-if='modelValue' class='create'><button class='made' @click=\"$emit('created', { name: 'UA-9', agent_name: 'Nine' })\" /></div>",
	},
}));

import { clearAgentThread, isAgentThreadOn, rememberAgent } from "@/lib/agentThread";
import AgentsHome from "./AgentsHome.vue";

const agent = (name) => ({
	name,
	agent_name: `Agent ${name}`,
	avatar: { shape: "circle", color: "#2563eb" },
});
const thread = (conversation, a) => ({ conversation, agent: a, agent_id: "x", agent_name: "n" });
const mountHome = async () => {
	const w = mount(AgentsHome);
	await flushPromises();
	return w;
};
const limits = (extra = {}) => ({
	feature_enabled: true,
	can_create: true,
	owned: 1,
	max_per_owner: 5,
	...extra,
});

beforeEach(() => {
	clearAgentThread();
	localStorage.clear();
	for (const m of [api.listAgents, api.getAgentLimits, ua.startUserAgentChat]) m.mockReset();
	api.getAgentLimits.mockResolvedValue(limits());
	router.push.mockReset();
	router.replace.mockReset();
	prefill.setChatPrefill.mockReset();
	route.hash = "";
	route.query = {};
});

describe("AgentsHome opens the agent's one thread", () => {
	it("starts the first agent's thread and replaces the route with it", async () => {
		api.listAgents.mockResolvedValue([agent("a"), agent("b")]);
		ua.startUserAgentChat.mockResolvedValue(thread("C1", "a"));
		await mountHome();
		expect(ua.startUserAgentChat).toHaveBeenCalledWith("a");
		expect(router.replace).toHaveBeenCalledWith("/c/C1");
		expect(isAgentThreadOn("C1")).toBe(true);
	});

	it("keeps the loading page up after a successful start, so no panel flashes", async () => {
		api.listAgents.mockResolvedValue([agent("a")]);
		ua.startUserAgentChat.mockResolvedValue(thread("C1", "a"));
		const w = await mountHome();
		expect(w.find(".spinner").exists()).toBe(true);
		expect(w.find(".panel").exists()).toBe(false);
	});

	it("prefers the last agent from storage", async () => {
		rememberAgent("b");
		api.listAgents.mockResolvedValue([agent("a"), agent("b")]);
		ua.startUserAgentChat.mockResolvedValue(thread("C2", "b"));
		await mountHome();
		expect(ua.startUserAgentChat).toHaveBeenCalledWith("b");
	});

	it("ignores a last agent that is gone", async () => {
		rememberAgent("zzz");
		api.listAgents.mockResolvedValue([agent("a")]);
		ua.startUserAgentChat.mockResolvedValue(thread("C1", "a"));
		await mountHome();
		expect(ua.startUserAgentChat).toHaveBeenCalledWith("a");
	});

	it("an ?agent= in the address wins", async () => {
		rememberAgent("a");
		route.query = { agent: "b" };
		api.listAgents.mockResolvedValue([agent("a"), agent("b")]);
		ua.startUserAgentChat.mockResolvedValue(thread("C2", "b"));
		await mountHome();
		expect(ua.startUserAgentChat).toHaveBeenCalledWith("b");
	});

	it("shows the loading page while it resolves", async () => {
		let release;
		api.listAgents.mockReturnValue(new Promise((r) => (release = r)));
		const w = mount(AgentsHome);
		await flushPromises();
		expect(w.find(".spinner").exists()).toBe(true);
		expect(w.text()).toContain("Loading your agents");
		release([]);
		await flushPromises();
		expect(w.find(".spinner").exists()).toBe(false);
	});
});

describe("AgentsHome states", () => {
	it("no agents: the empty state with New agent, and no thread is started", async () => {
		api.listAgents.mockResolvedValue([]);
		const w = await mountHome();
		expect(w.text()).toContain("No agents yet");
		expect(w.find("[data-label='New agent']").exists()).toBe(true);
		expect(ua.startUserAgentChat).not.toHaveBeenCalled();
		expect(router.replace).not.toHaveBeenCalled();
	});

	it("a new agent is set up in the root chat", async () => {
		api.listAgents.mockResolvedValue([]);
		const w = await mountHome();
		await w.find("[data-label='New agent']").trigger("click");
		await w.find(".made").trigger("click");
		expect(prefill.setChatPrefill).toHaveBeenCalledWith({
			text: "Help me set up my agent Nine.",
			autoSend: true,
		});
		expect(router.push).toHaveBeenCalledWith("/");
	});

	it("disables New agent with a reason when can_create is false", async () => {
		api.getAgentLimits.mockResolvedValue(limits({ can_create: false, owned: 5 }));
		api.listAgents.mockResolvedValue([]);
		const w = await mountHome();
		expect(w.find("[data-label='New agent']").attributes("disabled")).toBeDefined();
		expect(w.find(".tooltip[data-text*='5']").exists()).toBe(true);
	});

	it("feature off: one line, no button, no thread", async () => {
		api.getAgentLimits.mockResolvedValue(
			limits({ feature_enabled: false, can_create: false, owned: 0, max_per_owner: 0 })
		);
		api.listAgents.mockResolvedValue([agent("a")]);
		const w = await mountHome();
		expect(w.text()).toContain("Agents are not turned on for your workspace.");
		expect(w.find("[data-label='New agent']").exists()).toBe(false);
		expect(ua.startUserAgentChat).not.toHaveBeenCalled();
	});

	it("a failed list shows the error and Try again", async () => {
		api.listAgents.mockRejectedValueOnce(new Error("Server down"));
		const w = await mountHome();
		expect(w.text()).toContain("Server down");
		api.listAgents.mockResolvedValue([]);
		await w.find("[data-label='Try again']").trigger("click");
		await flushPromises();
		expect(w.text()).toContain("No agents yet");
	});

	it("keeps the marketplace reachable from the header", async () => {
		api.listAgents.mockResolvedValue([]);
		const w = await mountHome();
		await w.find("[data-label='Marketplace']").trigger("click");
		expect(router.push).toHaveBeenCalledWith({ name: "AgentsMarketplace" });
	});

	it("forwards the old marketplace hashes", async () => {
		route.hash = "#installed";
		await mountHome();
		expect(router.replace).toHaveBeenCalledWith({
			name: "AgentsMarketplace",
			hash: "#installed",
		});
		expect(api.listAgents).not.toHaveBeenCalled();
	});
});

describe("AgentsHome when the agent cannot start (it is off)", () => {
	const offAgent = async () => {
		api.listAgents.mockResolvedValue([agent("a"), agent("b")]);
		ua.startUserAgentChat.mockRejectedValue(new Error("Turn this agent on to chat."));
		return mountHome();
	};

	it("says why and shows the strip and the panel without a thread", async () => {
		const w = await offAgent();
		expect(router.replace).not.toHaveBeenCalled();
		expect(w.text()).toContain("Turn this agent on to chat.");
		expect(w.find("[data-agent-strip]").exists()).toBe(true);
		const panel = w.find(".panel");
		expect(panel.attributes("data-agent")).toBe("a");
		expect(panel.attributes("data-thread")).toBe("false");
	});

	it("another agent on the strip is tried again", async () => {
		const w = await offAgent();
		ua.startUserAgentChat.mockResolvedValue(thread("C5", "b"));
		await w.find("[data-agent='b']").trigger("click");
		await flushPromises();
		expect(ua.startUserAgentChat).toHaveBeenLastCalledWith("b");
		expect(router.replace).toHaveBeenCalledWith("/c/C5");
	});

	it("deleting it selects another agent, the last one gives the empty state", async () => {
		const w = await offAgent();
		await w.find(".gone").trigger("click");
		await flushPromises();
		expect(w.find("[data-agent='a']").exists()).toBe(false);
		await w.find(".gone").trigger("click");
		await flushPromises();
		expect(w.text()).toContain("No agents yet");
	});
});
