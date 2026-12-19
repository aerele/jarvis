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
			"<div class='chat'><header><slot name='agent-center' /><slot name='agent-actions' /></header><slot name='agent-strip' /><main /><slot name='agent-sync-note' /><slot name='agent-panel' /></div>",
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
vi.mock("./components/AgentsPauseBar.vue", () => ({
	__esModule: true,
	default: { name: "AgentsPauseBar", template: "<div />" },
}));
vi.mock("./components/AgentSetupDialog.vue", () => ({
	__esModule: true,
	default: {
		props: ["modelValue", "door"],
		emits: ["created"],
		template:
			"<div v-if='modelValue' class='create' :data-door='door'><button class='made' @click=\"$emit('created', 'UA-9')\" /></div>",
	},
}));

import {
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
	avatar: { shape: "circle", color: "#7c3aed" },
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

describe("AgentThreadFrame, the agent theme", () => {
	const root = (w) => w.find(".chat");

	it("sets the accent variables and the scoping class for a preset colour", async () => {
		thread("C1", "a");
		const w = await mountFrame();
		expect(root(w).classes()).toContain("agent-themed");
		const style = root(w).attributes("style");
		expect(style).toContain("--agent-accent: #7c3aed");
		expect(style).toContain(
			"--agent-accent-soft: color-mix(in srgb, #7c3aed 9%, var(--surface"
		);
	});

	it("uses the darker accent where the preset is too light for a white label", async () => {
		fw.listAgents.mockResolvedValue([
			agent("a", { avatar: { shape: "circle", color: "#0d9488" } }),
		]);
		thread("C1", "a");
		const w = await mountFrame();
		expect(root(w).attributes("style")).toContain("--agent-accent: #0c857a");
	});

	it("replaces the Jarvis purple tokens with the agent's own inside the chat root", async () => {
		fw.listAgents.mockResolvedValue([
			agent("a", { avatar: { shape: "circle", color: "#7c3aed" } }),
		]);
		thread("C1", "a");
		const w = await mountFrame();
		const style = root(w).attributes("style");
		for (const k of ["--brand-1", "--brand-2", "--brand-grad", "--link", "--focus-ring"])
			expect(style, k).toContain(`${k}:`);
		expect(style).toContain("--agent-on-accent: #ffffff");
	});

	it("uses the dark-theme values when the theme is dark", async () => {
		const { theme } = useJarvisTheme();
		theme.value = "dark";
		try {
			thread("C1", "a");
			const w = await mountFrame();
			// the send fill stays; the composer line is the lighter dark-theme one
			expect(root(w).attributes("style")).toContain("--agent-accent: #7c3aed");
			expect(root(w).attributes("style")).toContain("--agent-line: #9b69f1");
		} finally {
			theme.value = "light";
		}
	});

	it("drops the agent colours when the thread is left for a normal chat", async () => {
		thread("C1", "a");
		const w = await mountFrame();
		expect(root(w).attributes("style")).toContain("--brand-2");
		clearAgentThread();
		await flushPromises();
		expect(root(w).attributes("style") || "").not.toMatch(/--(agent|brand|link|focus)/);
		expect(root(w).classes()).not.toContain("agent-themed");
	});

	it("sets no variable and no class for a normal chat", async () => {
		route.params = { id: "C1" };
		syncAgentThread("C1", { agent_thread: false });
		const w = await mountFrame();
		expect(root(w).attributes("style") || "").not.toContain("--agent");
		expect(root(w).classes()).not.toContain("agent-themed");
	});

	it("sets no variable and no class for an agent without a preset colour", async () => {
		fw.listAgents.mockResolvedValue([
			agent("a", { avatar: { shape: "circle", color: "" } }),
			agent("b", { avatar: { shape: "circle", color: "#123456" } }),
		]);
		thread("C1", "a");
		let w = await mountFrame();
		expect(root(w).attributes("style") || "").not.toContain("--agent");
		expect(root(w).classes()).not.toContain("agent-themed");
		w.unmount();
		thread("C2", "b");
		w = await mountFrame();
		expect(root(w).attributes("style") || "").not.toContain("--agent");
		expect(root(w).classes()).not.toContain("agent-themed");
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

	it("hides and brings back the panel with the one header Button, which says what it will do", async () => {
		thread();
		const w = await mountFrame();
		await w.find("header [data-label='Hide agent panel']").trigger("click");
		expect(w.find(".panel").exists()).toBe(false);
		await w.find("header [data-label='Show agent panel']").trigger("click");
		expect(w.find(".panel").exists()).toBe(true);
	});

	it("on a narrow screen the panel is a Dialog opened by the Button", async () => {
		shell.mobile = true;
		thread();
		const w = await mountFrame();
		expect(w.find("[data-agent-panel]").exists()).toBe(false);
		expect(w.find(".dialog").exists()).toBe(false);
		await w.find("header [data-label='Show agent panel']").trigger("click");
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

	it("a sentence from the panel goes to this thread's composer and is not sent", async () => {
		thread();
		const w = await mountFrame();
		await w.find(".ask").trigger("click");
		expect(composer.fillAgentComposer).toHaveBeenCalledWith(
			"Help me add a routine to this agent."
		);
	});

	it("tells ChatView the agent's look and first sentence of its brief for the greeting", async () => {
		fw.listAgents.mockResolvedValue([
			agent("a", { instructions: "Chase overdue invoices. Then report." }),
		]);
		thread("C1", "a");
		await mountFrame();
		expect(agentThread.avatar).toEqual({ shape: "circle", color: "#7c3aed" });
		expect(agentThread.job).toBe("Chase overdue invoices.");
	});

	it("Start over routes to the fresh thread", async () => {
		thread("C1", "a");
		const w = await mountFrame();
		await w.find(".again").trigger("click");
		expect(router.replace).toHaveBeenCalledWith("/c/C-NEW");
	});

	it("deleting the agent leaves the deleted thread at once, for the next agent", async () => {
		thread("C1", "a");
		const w = await mountFrame();
		await w.find(".gone").trigger("click");
		// no wait for any server answer: the route has already moved
		expect(router.replace).toHaveBeenCalledWith({ name: "AgentsList", query: { agent: "b" } });
		expect(ua.startUserAgentChat).not.toHaveBeenCalled();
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

describe("AgentThreadFrame, the composer and the header", () => {
	it("puts the agents' faces in the middle of the header and no avatar or title of its own", async () => {
		thread("C1", "b");
		const w = await mountFrame();
		expect(w.find("header [data-agent-strip]").exists()).toBe(true);
		expect(w.find("[data-header-avatar]").exists()).toBe(false);
		w.unmount();
		route.params = { id: "C1" };
		syncAgentThread("C1", { agent_thread: false });
		const plain = await mountFrame();
		expect(plain.find("header [data-agent-strip]").exists()).toBe(false);
	});

	it("the panel has no hide control of its own: the header Button is the only one", async () => {
		thread("C1", "b");
		const w = await mountFrame();
		const panel = w.findComponent({ name: "AgentPanel" });
		expect(panel.props("collapsible")).not.toBe(true);
		expect(w.findAll("[data-label='Hide agent panel']")).toHaveLength(1);
	});
});

describe("AgentThreadFrame, the create dialog", () => {
	it("New agent opens the setup dialog (door page) and opens the made agent's chat at once", async () => {
		// Breaks if a new agent still waits on the Agents page loader before its chat opens.
		thread("C1", "a");
		ua.startUserAgentChat.mockResolvedValue({
			conversation: "C-NEW",
			agent_id: "x",
			agent_name: "New",
			agent: "UA-9",
		});
		const w = await mountFrame();
		await w.find("[data-label='New agent']").trigger("click");
		expect(w.find(".create").attributes("data-door")).toBe("page");
		await w.find(".made").trigger("click");
		await flushPromises();
		expect(ua.startUserAgentChat).toHaveBeenCalledWith("UA-9");
		expect(router.replace).toHaveBeenCalledWith("/c/C-NEW");
	});

	it("a refused start of the made agent falls back to the Agents page, which shows why", async () => {
		thread("C1", "a");
		ua.startUserAgentChat.mockRejectedValue(new Error("This agent is off."));
		const w = await mountFrame();
		await w.find("[data-label='New agent']").trigger("click");
		await w.find(".made").trigger("click");
		await flushPromises();
		expect(router.push).toHaveBeenCalledWith({ name: "AgentsList", query: { agent: "UA-9" } });
	});

	it("is closed when the thread page is swapped around it and is not reopened after", async () => {
		thread("C1", "a");
		const w = await mountFrame();
		await w.find("[data-label='New agent']").trigger("click");
		expect(w.find(".create").exists()).toBe(true);
		agentThread.conversation = "elsewhere"; // the swap: the thread is not on screen for a moment
		await flushPromises();
		agentThread.conversation = "C1";
		await vi.dynamicImportSettled();
		await flushPromises();
		expect(w.find(".create").exists()).toBe(false);
	});
});

describe("AgentThreadFrame, the unread mark", () => {
	it("marks another agent's pill when its last reply is newer than the one seen", async () => {
		localStorage.setItem(
			"jarvis-agent-seen",
			JSON.stringify({ a: "2026-11-01 10:00:00", b: "" })
		);
		resetAgentUnread();
		fw.listAgents.mockResolvedValue([
			agent("a", { thread: "CA", last_reply_at: "2026-11-02 10:00:00" }),
			agent("b", { thread: "CB", last_reply_at: null }),
		]);
		thread("C1", "b");
		const w = await mountFrame();
		expect(w.find("[data-agent='a'] [data-unread]").exists()).toBe(true);
		expect(w.find("[data-agent='b'] [data-unread]").exists()).toBe(false);
	});

	it("shows a dot after a reply lands while the person is in another thread, and clears it on opening that thread", async () => {
		vi.useFakeTimers();
		fw.listAgents.mockResolvedValue([
			agent("a", { thread: "CA", last_reply_at: "2026-11-02 10:00:00" }),
			agent("b", { thread: "CB", last_reply_at: null }),
		]);
		thread("C1", "b");
		const w = await mountFrame();
		// the first read is the baseline: nothing is unread yet
		expect(w.find("[data-unread]").exists()).toBe(false);
		fw.listAgents.mockResolvedValue([
			agent("a", { thread: "CA", last_reply_at: "2026-11-02 11:30:00" }),
			agent("b", { thread: "CB", last_reply_at: null }),
		]);
		await vi.advanceTimersByTimeAsync(60000);
		expect(w.find("[data-agent='a'] [data-unread]").exists()).toBe(true);
		expect(w.find("[data-agent='b'] [data-unread]").exists()).toBe(false);
		thread("C2", "a");
		await vi.advanceTimersByTimeAsync(10);
		await flushPromises();
		expect(w.find("[data-agent='a'] [data-unread]").exists()).toBe(false);
	});

	it("reads the agents again every 60 s while an agent thread is open", async () => {
		vi.useFakeTimers();
		thread("C1", "a");
		await mountFrame();
		fw.listAgents.mockClear();
		await vi.advanceTimersByTimeAsync(60000);
		expect(fw.listAgents).toHaveBeenCalledTimes(1);
		await vi.advanceTimersByTimeAsync(60000);
		expect(fw.listAgents).toHaveBeenCalledTimes(2);
	});

	it("does not poll on a normal chat", async () => {
		vi.useFakeTimers();
		route.params = { id: "C1" };
		syncAgentThread("C1", { agent_thread: false });
		await mountFrame();
		await vi.advanceTimersByTimeAsync(120000);
		expect(fw.listAgents).not.toHaveBeenCalled();
	});
});

describe("AgentThreadFrame, the app sidebar", () => {
	it("asks for a clean view on an agent thread and gives it back on unmount", async () => {
		thread("C1", "a");
		const w = await mountFrame();
		expect(shell.setSpaciousView).toHaveBeenCalledWith(true);
		w.unmount();
		expect(shell.setSpaciousView).toHaveBeenLastCalledWith(false);
	});

	it("asks for nothing on a normal chat", async () => {
		route.params = { id: "C1" };
		syncAgentThread("C1", { agent_thread: false });
		const w = await mountFrame();
		w.unmount();
		expect(shell.setSpaciousView).not.toHaveBeenCalled();
	});

	it("keeps the request across a switch from one agent to the next", async () => {
		vi.useFakeTimers();
		thread("C1", "a");
		await mountFrame();
		shell.setSpaciousView.mockClear();
		// the seed lands before the route does: for a moment the thread is not on screen
		agentThread.conversation = "elsewhere";
		await flushPromises();
		expect(shell.setSpaciousView).not.toHaveBeenCalled();
		agentThread.conversation = "C1";
		await flushPromises();
		await vi.advanceTimersByTimeAsync(1000);
		expect(shell.setSpaciousView).not.toHaveBeenCalledWith(false);
	});

	it("gives the sidebar back soon after the person goes to another chat", async () => {
		vi.useFakeTimers();
		thread("C1", "a");
		await mountFrame();
		syncAgentThread("C9", { agent_thread: false });
		await flushPromises();
		expect(shell.setSpaciousView).not.toHaveBeenCalledWith(false);
		await vi.advanceTimersByTimeAsync(1000);
		expect(shell.setSpaciousView).toHaveBeenLastCalledWith(false);
	});
});

describe("AgentThreadFrame, routines and runs refresh", () => {
	const socketMock = () => {
		const handlers = [];
		return {
			on: (name, fn) => name === "jarvis:event" && handlers.push(fn),
			off: (name, fn) => name === "jarvis:event" && handlers.splice(handlers.indexOf(fn), 1),
			emit: (ev) => handlers.forEach((h) => h(ev)),
			handlers,
		};
	};
	const mountWithSocket = async (socket) => {
		const w = mount(AgentThreadFrame, {
			attachTo: document.body,
			global: { provide: { $socket: socket } },
		});
		mounted.push(w);
		await vi.dynamicImportSettled();
		await flushPromises();
		await vi.dynamicImportSettled();
		await flushPromises();
		return w;
	};

	it("bumps the panel's refresh key when a card is settled, or a reply ends in this thread", async () => {
		vi.useFakeTimers();
		const socket = socketMock();
		thread("C1", "a");
		const w = await mountWithSocket(socket);
		const key = () => w.findComponent({ name: "AgentPanel" }).props("refreshKey");
		expect(key()).toBe(0);
		socket.emit({ kind: "action:settled" });
		await vi.advanceTimersByTimeAsync(500);
		expect(key()).toBe(1);
		socket.emit({ kind: "run:end", conversation_id: "C1" });
		await vi.advanceTimersByTimeAsync(500);
		expect(key()).toBe(2);
		socket.emit({ kind: "run:end", conversation_id: "OTHER" });
		await vi.advanceTimersByTimeAsync(500);
		expect(key()).toBe(2);
	});

	it("stops listening when the frame goes", async () => {
		const socket = socketMock();
		thread("C1", "a");
		const w = await mountWithSocket(socket);
		expect(socket.handlers).toHaveLength(1);
		w.unmount();
		expect(socket.handlers).toHaveLength(0);
	});
});

describe("AgentThreadFrame, the agent catches up after a settings change", () => {
	const pending = (extra = {}) =>
		agent("a", {
			is_owner: true,
			sync: { status: "Pending", synced_at: "2026-12-19T08:00:00" },
			...extra,
		});
	const synced = () => agent("a", { is_owner: true, sync: { status: "Synced" } });

	it("shows Updating the agent and holds the composer until get_agent says Synced", async () => {
		vi.useFakeTimers();
		fw.listAgents.mockResolvedValue([pending(), agent("b")]);
		fw.getAgent.mockResolvedValueOnce(pending()).mockResolvedValue(synced());
		thread("C1", "a");
		const w = await mountFrame();
		expect(w.find("[data-sync-note]").text()).toContain("Updating the agent");
		expect(agentThread.sync).toBe("syncing");
		await vi.advanceTimersByTimeAsync(1000);
		expect(agentThread.sync).toBe("syncing"); // asked once, still pending
		await vi.advanceTimersByTimeAsync(2500);
		expect(agentThread.sync).toBe("");
		expect(w.find("[data-sync-note]").exists()).toBe(false);
		expect(fw.getAgent).toHaveBeenCalledWith("a");
	});

	it("a NEW agent: the composer stays open, and the synced event reads the agent at once", async () => {
		// Breaks if a created agent's chat is locked like an edit ("Updating the agent"), or waits
		// for the slow poll after the server said it synced.
		vi.useFakeTimers();
		const handlers = {};
		const socket = { on: (n, fn) => (handlers[n] = fn), off: () => {} };
		const fresh = agent("a", { is_owner: true, sync: { status: "Pending", synced_at: null } });
		fw.listAgents.mockResolvedValue([fresh, agent("b")]);
		fw.getAgent.mockResolvedValueOnce(fresh).mockResolvedValue(synced());
		thread("C1", "a");
		const w = mount(AgentThreadFrame, {
			attachTo: document.body,
			global: { provide: { $socket: socket } },
		});
		mounted.push(w);
		await vi.dynamicImportSettled();
		await flushPromises();
		expect(agentThread.sync).toBe("");
		expect(w.find("[data-sync-note]").exists()).toBe(false);
		const asked = fw.getAgent.mock.calls.length;
		await handlers["jarvis_user_agent_synced"]({ agents: ["a"] });
		expect(fw.getAgent.mock.calls.length).toBe(asked + 1);
	});

	it("gives up after 2 minutes, opens the composer and offers Retry sync", async () => {
		vi.useFakeTimers();
		fw.listAgents.mockResolvedValue([pending(), agent("b")]);
		fw.getAgent.mockResolvedValue(pending());
		thread("C1", "a");
		const w = await mountFrame();
		await vi.advanceTimersByTimeAsync(125000);
		expect(agentThread.sync).toBe("stuck");
		expect(w.find("[data-sync-note]").text()).toContain("not ready yet");
		ua.retryUserAgentSync.mockResolvedValue(pending());
		fw.getAgent.mockResolvedValue(synced());
		await w.find("[data-sync-note] [data-label='Retry sync']").trigger("click");
		await vi.advanceTimersByTimeAsync(3500);
		expect(ua.retryUserAgentSync).toHaveBeenCalledWith("a");
		expect(agentThread.sync).toBe("");
	});

	it("shows nothing for an agent that is already synced", async () => {
		fw.listAgents.mockResolvedValue([synced(), agent("b")]);
		thread("C1", "a");
		const w = await mountFrame();
		expect(w.find("[data-sync-note]").exists()).toBe(false);
		expect(fw.getAgent).not.toHaveBeenCalled();
	});

	it("ChatView holds the composer only while syncing and offers the slot above it", async () => {
		const src = (await import("node:fs")).readFileSync("src/views/ChatView.vue", "utf8");
		expect(src).toContain("agentThread.sync === 'syncing'");
		expect(src.indexOf('<slot name="agent-sync-note" />')).toBeLessThan(
			src.indexOf("<Composer")
		);
	});
});
