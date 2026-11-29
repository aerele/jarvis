import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const fw = vi.hoisted(() => ({ listAgents: vi.fn(), getAgentLimits: vi.fn() }));
const ua = vi.hoisted(() => ({ startUserAgentChat: vi.fn() }));
const prefill = vi.hoisted(() => ({ setChatPrefill: vi.fn() }));
const shell = vi.hoisted(() => ({ mobile: false }));
vi.mock("@/api/agentsFramework", () => fw);
vi.mock("@/api/userAgents", () => ua);
vi.mock("@/composables/chatPrefill", () => prefill);
vi.mock("@/stores/shell", () => ({ useShellStore: () => shell }));
const route = vi.hoisted(() => ({ params: {}, name: "Conversation" }));
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
vi.mock("vue-router", () => ({ useRoute: () => route, useRouter: () => router }));
vi.mock("frappe-ui", async () => (await import("./components/frappeUiStubs.js")).stubs);
// ChatView offers the two slots the frame fills; everything else about it is not under test.
vi.mock("@/views/ChatView.vue", () => ({
	default: {
		template:
			"<div class='chat'><header /><slot name='agent-strip' /><main /><slot name='agent-panel' /></div>",
	},
}));
vi.mock("./components/AgentPanel.vue", () => ({
	__esModule: true,
	default: {
		name: "AgentPanel",
		props: ["agent", "thread"],
		emits: ["deleted", "restarted"],
		template:
			"<div class='panel' :data-agent='agent.name'><button class='gone' @click=\"$emit('deleted', agent.name)\" /><button class='again' @click=\"$emit('restarted', { conversation: 'C-NEW', agent: agent.name })\" /></div>",
	},
}));
vi.mock("./components/AgentCreateDialog.vue", () => ({
	__esModule: true,
	default: {
		props: ["modelValue"],
		emits: ["created"],
		template:
			"<div v-if='modelValue' class='create'><button class='made' @click=\"$emit('created', { name: 'UA-9', agent_name: 'Nine' })\" /></div>",
	},
}));

import {
	agentThread,
	clearAgentThread,
	seedAgentThread,
	syncAgentThread,
} from "@/lib/agentThread";
import AgentThreadFrame from "./AgentThreadFrame.vue";

const agent = (name, extra = {}) => ({
	name,
	agent_name: `Agent ${name}`,
	avatar: { shape: "circle", color: "#2563eb" },
	...extra,
});
const conv = (row = "a", extra = {}) => ({
	agent_thread: true,
	user_agent: "x",
	user_agent_row: row,
	user_agent_name: `Agent ${row}`,
	...extra,
});
const thread = (id = "C1", row = "a") => {
	route.params = { id };
	syncAgentThread(id, conv(row));
};
const mountFrame = async () => {
	const w = mount(AgentThreadFrame, { attachTo: document.body });
	// the strip, panel and create dialog are async components
	await vi.dynamicImportSettled();
	await flushPromises();
	await vi.dynamicImportSettled();
	await flushPromises();
	return w;
};

beforeEach(() => {
	clearAgentThread();
	route.params = {};
	route.name = "Conversation";
	shell.mobile = false;
	for (const m of [fw.listAgents, fw.getAgentLimits, ua.startUserAgentChat]) m.mockReset();
	router.push.mockReset();
	router.replace.mockReset();
	prefill.setChatPrefill.mockReset();
	fw.listAgents.mockResolvedValue([agent("a"), agent("b", { model_ref: "gpt" })]);
	fw.getAgentLimits.mockResolvedValue({
		feature_enabled: true,
		can_create: true,
		owned: 2,
		max_per_owner: 5,
	});
	document.body.innerHTML = "";
});

describe("AgentThreadFrame, a normal conversation", () => {
	it("adds nothing around the chat", async () => {
		route.params = { id: "C1" };
		syncAgentThread("C1", { agent_thread: false });
		const w = await mountFrame();
		expect(w.html()).toBe(
			mount({ template: "<div class='chat'><header /><main /></div>" }).html()
		);
		expect(fw.listAgents).not.toHaveBeenCalled();
	});

	it("adds nothing on the root chat, even with a stale agent state", async () => {
		route.params = {};
		seedAgentThread({ conversation: "C1", agent: "a" });
		const w = await mountFrame();
		expect(w.find("[data-agent-strip]").exists()).toBe(false);
		expect(w.find(".panel").exists()).toBe(false);
	});

	it("adds nothing while another conversation than the agent thread is on screen", async () => {
		syncAgentThread("C1", conv());
		route.params = { id: "C2" };
		const w = await mountFrame();
		expect(w.find("[data-agent-strip]").exists()).toBe(false);
		expect(fw.listAgents).not.toHaveBeenCalled();
	});
});

describe("AgentThreadFrame, an agent thread", () => {
	it("shows the strip under the header and the panel after the chat", async () => {
		thread("C1", "b");
		const w = await mountFrame();
		const html = w.html();
		expect(html.indexOf("<header")).toBeLessThan(html.indexOf("data-agent-strip"));
		expect(html.indexOf("<main")).toBeLessThan(html.indexOf("data-agent-panel"));
		expect(w.find("[data-agent='b'][aria-pressed='true']").exists()).toBe(true);
		expect(w.find("[data-agent='a'][aria-pressed='false']").exists()).toBe(true);
		expect(w.find(".panel").attributes("data-agent")).toBe("b");
		expect(w.find("[data-agent-panel]").classes()).toContain("w-[380px]");
	});

	it("tells ChatView the agent's own model", async () => {
		thread("C1", "b");
		await mountFrame();
		expect(agentThread.modelRef).toBe("gpt");
	});

	it("has no vertical rail: the strip is the only navigation it adds", async () => {
		thread();
		const w = await mountFrame();
		expect(w.find("[data-agent-strip] [data-agent-scroll]").classes()).toContain(
			"overflow-x-auto"
		);
	});

	it("hides the panel when the caller can no longer use the agent, and keeps the strip", async () => {
		route.params = { id: "C1" };
		syncAgentThread("C1", conv("")); // user_agent_row empty
		const w = await mountFrame();
		expect(w.find(".panel").exists()).toBe(false);
		expect(w.find("[data-agent-strip]").exists()).toBe(true);
	});

	it("collapses and brings back the panel with a Button", async () => {
		thread();
		const w = await mountFrame();
		await w.find("[data-label='Agent panel']").trigger("click");
		expect(w.find(".panel").exists()).toBe(false);
		await w.find("[data-label='Agent panel']").trigger("click");
		expect(w.find(".panel").exists()).toBe(true);
	});

	it("on a narrow screen the panel is a Dialog opened by the Button", async () => {
		shell.mobile = true;
		thread();
		const w = await mountFrame();
		expect(w.find("[data-agent-panel]").exists()).toBe(false);
		expect(w.find(".dialog").exists()).toBe(false);
		await w.find("[data-label='Agent panel']").trigger("click");
		await flushPromises();
		expect(w.find(".dialog .panel").exists()).toBe(true);
	});

	it("clicking another agent opens its one thread", async () => {
		thread("C1", "a");
		ua.startUserAgentChat.mockResolvedValue({
			conversation: "C7",
			agent: "b",
			agent_name: "Agent b",
		});
		const w = await mountFrame();
		await w.find("[data-agent='b']").trigger("click");
		await flushPromises();
		expect(ua.startUserAgentChat).toHaveBeenCalledWith("b");
		expect(router.push).toHaveBeenCalledWith("/c/C7");
		expect(agentThread.conversation).toBe("C7");
	});

	it("clicking the agent already open does nothing", async () => {
		thread("C1", "a");
		const w = await mountFrame();
		await w.find("[data-agent='a']").trigger("click");
		expect(ua.startUserAgentChat).not.toHaveBeenCalled();
	});

	it("an agent that cannot start (it is off) is handled on /agents, where its panel lives", async () => {
		thread("C1", "a");
		ua.startUserAgentChat.mockRejectedValue(new Error("This agent is off."));
		const w = await mountFrame();
		await w.find("[data-agent='b']").trigger("click");
		await flushPromises();
		expect(router.push).toHaveBeenCalledWith({ name: "AgentsList", query: { agent: "b" } });
	});

	it("New agent opens the create dialog; a new agent is set up in the root chat", async () => {
		thread();
		const w = await mountFrame();
		await w.find("[data-label='New agent']").trigger("click");
		await w.find(".made").trigger("click");
		expect(prefill.setChatPrefill).toHaveBeenCalledWith({
			text: "Help me set up my agent Nine.",
			autoSend: true,
		});
		expect(router.push).toHaveBeenCalledWith("/");
	});

	it("Start over routes to the fresh thread", async () => {
		thread("C1", "a");
		const w = await mountFrame();
		await w.find(".again").trigger("click");
		expect(router.replace).toHaveBeenCalledWith("/c/C-NEW");
	});

	it("deleting the agent opens the next agent's thread", async () => {
		thread("C1", "a");
		ua.startUserAgentChat.mockResolvedValue({ conversation: "C8", agent: "b" });
		const w = await mountFrame();
		await w.find(".gone").trigger("click");
		await flushPromises();
		expect(ua.startUserAgentChat).toHaveBeenCalledWith("b");
		expect(router.replace).toHaveBeenCalledWith("/c/C8");
	});

	it("deleting the last agent goes to /agents", async () => {
		fw.listAgents.mockResolvedValue([agent("a")]);
		thread("C1", "a");
		const w = await mountFrame();
		await w.find(".gone").trigger("click");
		await flushPromises();
		expect(router.replace).toHaveBeenCalledWith("/agents");
	});
});
