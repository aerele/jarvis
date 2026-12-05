import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const fw = vi.hoisted(() => ({ listAgents: vi.fn(), getAgentLimits: vi.fn(), getAgent: vi.fn() }));
const ua = vi.hoisted(() => ({ startUserAgentChat: vi.fn(), retryUserAgentSync: vi.fn() }));
const composer = vi.hoisted(() => ({ fillAgentComposer: vi.fn() }));
const shell = vi.hoisted(() => ({
	mobile: false,
	setSpaciousView: vi.fn(),
	unreadConvs: new Set(),
	clearUnread: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => fw);
vi.mock("@/api/userAgents", () => ua);
vi.mock("@/composables/agentComposer", () => composer);
vi.mock("@/stores/shell", () => ({ useShellStore: () => shell }));
const route = vi.hoisted(() => ({ params: {}, name: "Conversation" }));
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
vi.mock("vue-router", () => ({ useRoute: () => route, useRouter: () => router }));
vi.mock("frappe-ui", async () => (await import("./components/frappeUiStubs.js")).stubs);
// ChatView offers the two slots the frame fills; everything else about it is not under test.
vi.mock("@/views/ChatView.vue", () => ({
	default: {
		template:
			"<div class='chat'><header><slot name='agent-title' /></header><slot name='agent-strip' /><main /><slot name='agent-sync-note' /><slot name='agent-panel' /><slot name='agent-pending' /><i class='jarvis-mark' /></div>",
	},
}));
vi.mock("./components/AgentPanel.vue", () => ({
	__esModule: true,
	default: {
		name: "AgentPanel",
		props: {
			agent: Object,
			thread: { default: true },
			collapsible: Boolean,
			refreshKey: Number,
		},
		emits: ["deleted", "restarted", "ask", "collapse"],
		template:
			"<div class='panel' :data-agent='agent.name'><button class='ask' @click=\"$emit('ask', 'Help me add a routine to this agent.')\" /><button class='gone' @click=\"$emit('deleted', agent.name)\" /><button class='again' @click=\"$emit('restarted', { conversation: 'C-NEW', agent: agent.name })\" /></div>",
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
	pageState,
	agentThread,
	clearAgentThread,
	seedAgentThread,
	syncAgentThread,
} from "@/lib/agentThread";
import { resetAgentUnread } from "@/lib/agentUnread";
import { resetAgentsScreen } from "@/lib/agentsScreen";
import { useJarvisTheme } from "@/theme";
import AgentThreadFrame from "./AgentThreadFrame.vue";

// jsdom has no matchMedia; the theme singleton reads it once (light, no change events).
window.matchMedia ||= () => ({ matches: false, addEventListener() {}, removeEventListener() {} });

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
	mounted.push(w);
	// the strip, panel and create dialog are async components
	await vi.dynamicImportSettled();
	await flushPromises();
	await vi.dynamicImportSettled();
	await flushPromises();
	return w;
};

const mounted = [];
afterEach(() => {
	vi.useRealTimers();
	mounted.splice(0).forEach((w) => w.unmount());
});

beforeEach(() => {
	clearAgentThread();
	resetAgentsScreen();
	shell.setSpaciousView.mockReset();
	shell.unreadConvs = new Set();
	localStorage.clear();
	resetAgentUnread();
	route.params = {};
	route.name = "Conversation";
	shell.mobile = false;
	for (const m of [fw.listAgents, fw.getAgentLimits, ua.startUserAgentChat]) m.mockReset();
	router.push.mockReset();
	router.replace.mockReset();
	composer.fillAgentComposer.mockReset();
	fw.getAgent.mockReset();
	fw.listAgents.mockResolvedValue([agent("a"), agent("b", { model_ref: "gpt" })]);
	fw.getAgentLimits.mockResolvedValue({
		feature_enabled: true,
		can_create: true,
		owned: 2,
		max_per_owner: 5,
	});
	document.body.innerHTML = "";
});

const THREADS = "jarvis-agent-threads";
const hint = (id, row = "a", avatar = { shape: "circle", color: "#0d9488" }) =>
	localStorage.setItem(
		THREADS,
		JSON.stringify({ [id]: { row, agentId: "x", name: `Agent ${row}`, avatar, job: "" } })
	);

beforeEach(() => {
	pageState.settled = false;
	route.name = "Conversation";
});
const settle = async () => {
	await vi.dynamicImportSettled();
	await flushPromises();
	await vi.dynamicImportSettled();
	await flushPromises();
};

describe("first paint of /c/<id> on a reload", () => {
	it("shows a neutral screen, not the main chat, while the kind of chat is unknown", async () => {
		route.params = { id: "C1" };
		fw.listAgents.mockReturnValue(new Promise(() => {}));
		const w = await mountFrame();
		expect(w.find("[data-agent-pending]").exists()).toBe(true);
		expect(w.find("[data-agent-strip], [data-strip-hold]").exists()).toBe(false);
		expect(w.attributes("class") || "").not.toContain("agent-themed");
	});

	it("with a hint from the last visit, paints the agent frame at once", async () => {
		route.params = { id: "C1" };
		hint("C1");
		fw.listAgents.mockReturnValue(new Promise(() => {}));
		const w = await mountFrame();
		expect(w.find("[data-agent-pending]").exists()).toBe(false);
		expect(w.classes()).toContain("agent-themed");
		expect(w.attributes("style")).toContain("--agent-accent");
		expect(w.find("[data-header-avatar]").exists()).toBe(true);
		// the room of the strip and of the panel is held while the agents load
		expect(w.find("[data-strip-hold]").exists()).toBe(true);
		expect(w.find("[data-agent-panel]").exists()).toBe(true);
	});

	it("the server says it is not an agent thread: main chat, hint removed, no agent marks", async () => {
		route.params = { id: "C1" };
		hint("C1");
		const w = await mountFrame();
		expect(w.classes()).toContain("agent-themed");
		syncAgentThread("C1", { agent_thread: false });
		await settle();
		expect(w.classes()).not.toContain("agent-themed");
		expect(w.attributes("style") || "").not.toContain("--agent-accent");
		expect(w.find("[data-agent-strip]").exists()).toBe(false);
		expect(w.find("[data-agent-pending]").exists()).toBe(false);
		expect(localStorage.getItem(THREADS)).not.toContain("C1");
	});

	it("the server says agent thread: the neutral screen goes, the row's look replaces the hint", async () => {
		route.params = { id: "C1" };
		const w = await mountFrame();
		expect(w.find("[data-agent-pending]").exists()).toBe(true);
		vi.useFakeTimers();
		syncAgentThread("C1", conv("a"));
		await settle();
		await vi.advanceTimersByTimeAsync(300); // the skeleton's minimum stay
		await settle();
		expect(w.find("[data-agent-pending]").exists()).toBe(false);
		expect(w.find("[data-agent-strip]").exists()).toBe(true);
		expect(w.attributes("style")).toContain("--agent-accent");
		expect(JSON.parse(localStorage.getItem(THREADS)).C1.avatar.color).toBe("#2563eb");
	});

	it("a main chat reload never shows an agent frame", async () => {
		route.params = { id: "C1" };
		const w = await mountFrame();
		expect(w.find("[data-agent-strip], [data-strip-hold], [data-agent-panel]").exists()).toBe(
			false
		);
		vi.useFakeTimers();
		syncAgentThread("C1", { agent_thread: false });
		await settle();
		await vi.advanceTimersByTimeAsync(300);
		await settle();
		expect(w.find("[data-agent-pending]").exists()).toBe(false);
		expect(fw.listAgents).not.toHaveBeenCalled();
	});

	it("the root chat and a later switch never show the neutral screen", async () => {
		route.params = {};
		const w = await mountFrame();
		expect(w.find("[data-agent-pending]").exists()).toBe(false);
		route.params = { id: "C2" };
		expect(pageState.settled).toBe(true);
	});

	it("gives up after 8 seconds if the server never answers", async () => {
		vi.useFakeTimers();
		route.params = { id: "C1" };
		const w = mount(AgentThreadFrame, { attachTo: document.body });
		mounted.push(w);
		expect(w.find("[data-agent-pending]").exists()).toBe(true);
		await vi.advanceTimersByTimeAsync(8100);
		expect(w.find("[data-agent-pending]").exists()).toBe(false);
	});

	it("a stale hint of a lost agent self-corrects to a locked thread, no previous colour kept", async () => {
		route.params = { id: "C1" };
		hint("C1", "gone");
		const w = await mountFrame();
		syncAgentThread("C1", conv("", { user_agent_row: "", user_agent_name: "" }));
		await settle();
		expect(w.attributes("style") || "").not.toContain("--agent-accent");
		expect(agentThread.avatar).toBe(null);
	});

	it("starting another agent clears the last agent's look", () => {
		seedAgentThread({ conversation: "C1", agent: "a" });
		agentThread.avatar = { shape: "circle", color: "#2563eb" };
		seedAgentThread({ conversation: "C2", agent: "b" });
		expect(agentThread.avatar).toBe(null);
	});
});
