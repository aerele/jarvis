import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	listAgents: vi.fn(),
	getAgentLimits: vi.fn(),
	listTemplates: vi.fn(async () => []),
}));
const ua = vi.hoisted(() => ({ startUserAgentChat: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("@/api/userAgents", () => ua);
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
		emits: ["deleted", "updated"],
		template:
			"<div class='panel' :data-agent='agent.name' :data-thread='String(thread)'><button class='gone' @click=\"$emit('deleted', agent.name)\" /><button class='enable' @click=\"$emit('updated', { ...agent, enabled: 1 })\" /></div>",
	},
}));

vi.mock("./components/AgentSetupDialog.vue", () => ({
	default: {
		props: ["modelValue", "door", "job", "template"],
		emits: ["created"],
		template:
			"<div v-if='modelValue' class='create setup' :data-door='door' :data-job='job' :data-template='template && template.id'><button class='made' @click=\"$emit('created', 'UA-9')\" /></div>",
	},
}));

vi.mock("./components/TemplateCard.vue", () => ({
	default: {
		props: ["template"],
		emits: ["open", "use"],
		template:
			"<div class='tcard'><button class='open' @click=\"$emit('open', template)\" /><button class='use' @click=\"$emit('use', template)\" /></div>",
	},
}));

const screen = vi.hoisted(() => ({ enterAgentsScreen: vi.fn(), leaveAgentsScreen: vi.fn() }));
vi.mock("@/lib/agentsScreen", () => screen);

import { resetAgentUnread } from "@/lib/agentUnread";
import {
	clearAgentThread,
	isAgentThreadOn,
	refuseAgentStart,
	rememberAgent,
} from "@/lib/agentThread";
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
	resetAgentUnread();
	screen.enterAgentsScreen.mockReset();
	screen.leaveAgentsScreen.mockReset();
	for (const m of [api.listAgents, api.getAgentLimits, ua.startUserAgentChat]) m.mockReset();
	api.getAgentLimits.mockResolvedValue(limits());
	api.listTemplates.mockReset();
	api.listTemplates.mockResolvedValue([]);
	router.push.mockReset();
	router.replace.mockReset();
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
		expect(w.text()).toContain("Make your first agent");
		expect(w.find("[data-label='New agent']").exists()).toBe(true);
		expect(ua.startUserAgentChat).not.toHaveBeenCalled();
		expect(router.replace).not.toHaveBeenCalled();
	});

	it("a new agent joins the list; the wizard opens its thread, the root chat is not used", async () => {
		api.listAgents.mockResolvedValue([]);
		const w = await mountHome();
		await w.find("[data-label='New agent']").trigger("click");
		api.listAgents.mockResolvedValue([agent("UA-9")]); // the dialog made it on the server
		await w.find(".made").trigger("click");
		await flushPromises();
		expect(router.push).not.toHaveBeenCalled();
		// the new agent is selected, so closing the wizard early leaves its panel, not a blank page
		expect(w.find(".panel").exists()).toBe(true);
	});

	it("disables New agent with a reason when can_create is false", async () => {
		api.getAgentLimits.mockResolvedValue(limits({ can_create: false, owned: 5 }));
		api.listAgents.mockResolvedValue([]);
		const w = await mountHome();
		expect(w.find("[data-label='New agent']").attributes("disabled")).toBeDefined();
		expect(w.find("[data-limit]").text()).toContain("5");
		expect(w.find("[data-starter]").exists()).toBe(false);
		expect(w.text()).not.toContain("Start from a template");
	});

	it("empty page: the top 3 real templates; Use opens New agent with that template picked", async () => {
		api.listAgents.mockResolvedValue([]);
		const tpl = (n) => ({
			name: `T${n}`,
			template_id: `tid-${n}`,
			template_name: `Template ${n}`,
		});
		api.listTemplates.mockResolvedValue([tpl(1), tpl(2), tpl(3), tpl(4)]);
		const w = await mountHome();
		expect(w.text()).toContain("Start from a template");
		expect(w.findAll(".tcard")).toHaveLength(3);
		expect(w.find(".create").exists()).toBe(false);
		await w.findAll(".tcard .use")[1].trigger("click");
		expect(w.find(".create").attributes("data-template")).toBe("tid-2");
		expect(w.find(".create").attributes("data-job") || "").toBe("");
		await w.find("[data-browse-templates]").trigger("click");
		expect(router.push).toHaveBeenCalledWith({ name: "AgentsTemplates" });
	});

	it("empty page: no templates (or a failed read) hides the template row", async () => {
		api.listAgents.mockResolvedValue([]);
		api.listTemplates.mockRejectedValue(new Error("x"));
		const w = await mountHome();
		expect(w.find(".tcard").exists()).toBe(false);
		expect(w.text()).not.toContain("Start from a template");
	});

	it("empty page: the New agent button opens the dialog with no job", async () => {
		api.listAgents.mockResolvedValue([]);
		const w = await mountHome();
		await w.find("[data-label='New agent']").trigger("click");
		expect(w.find(".create").exists()).toBe(true);
		expect(w.find(".create").attributes("data-job") || "").toBe("");
	});

	it("feature off: one line, no button, no thread", async () => {
		api.getAgentLimits.mockResolvedValue(
			limits({ feature_enabled: false, can_create: false, owned: 0, max_per_owner: 0 })
		);
		api.listAgents.mockResolvedValue([agent("a")]);
		const w = await mountHome();
		expect(w.text()).toContain("Agents are not turned on");
		expect(w.text()).toContain("Ask your workspace admin to turn them on.");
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
		expect(w.text()).toContain("Make your first agent");
	});

	it("has Templates and New agent in the header and no Marketplace button", async () => {
		api.listAgents.mockResolvedValue([]);
		const w = await mountHome();
		expect(w.find("header [data-label='Marketplace']").exists()).toBe(false);
		await w.find("header [data-label='Templates']").trigger("click");
		expect(router.push).toHaveBeenCalledWith({ name: "AgentsTemplates" });
		await w.find("[data-header-new]").trigger("click");
		expect(w.find(".create").exists()).toBe(true);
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

	it("a refusal the strip already got is shown without a second start call (U4)", async () => {
		api.listAgents.mockResolvedValue([agent("a"), agent("b")]);
		route.query = { agent: "b" };
		refuseAgentStart("b", "This agent is switched off.");
		const w = await mountHome();
		expect(ua.startUserAgentChat).not.toHaveBeenCalled();
		expect(w.text()).toContain("This agent is switched off.");
		expect(w.find(".panel").attributes("data-agent")).toBe("b");
	});

	it("enabling it says it is getting ready, asks every 3 s and opens the thread (U3)", async () => {
		vi.useFakeTimers();
		try {
			api.listAgents.mockResolvedValue([{ ...agent("a"), enabled: 0 }]);
			ua.startUserAgentChat.mockRejectedValue(new Error("This agent is switched off."));
			const w = await mountHome();
			expect(w.text()).toContain("This agent is switched off.");
			ua.startUserAgentChat.mockClear();
			api.listAgents.mockResolvedValue([
				{ ...agent("a"), enabled: 1, sync: { status: "Pending", synced_at: "x" } },
			]);
			await w.find(".enable").trigger("click");
			await flushPromises();
			expect(w.text()).toContain("Waking up");
			expect(w.find("[data-agent-panel]").exists()).toBe(true); // the panel keeps its side column
			expect(w.text()).not.toContain("This agent is switched off.");
			await vi.advanceTimersByTimeAsync(3000);
			expect(w.text()).toContain("Waking up");
			expect(ua.startUserAgentChat).not.toHaveBeenCalled(); // the card is read, not the chat
			api.listAgents.mockResolvedValue([
				{ ...agent("a"), enabled: 1, sync: { status: "Synced" } },
			]);
			ua.startUserAgentChat.mockResolvedValue(thread("C7", "a"));
			await vi.advanceTimersByTimeAsync(3000);
			expect(router.replace).toHaveBeenCalledWith("/c/C7");
		} finally {
			vi.useRealTimers();
		}
	});

	const notReady = (msg = "This agent is not ready yet.") =>
		Object.assign(new Error(msg), { exc_type: "UserAgentNotReadyError" });

	it("a NEW agent (never synced) opens its chat at once, the server holds the message", async () => {
		// Breaks if a created agent waits for the 3 s card poll before its chat opens.
		api.listAgents.mockResolvedValue([
			{ ...agent("a"), enabled: 1, sync: { status: "Pending", synced_at: null } },
		]);
		route.query = { agent: "a" };
		ua.startUserAgentChat.mockResolvedValue(thread("C5", "a"));
		await mountHome();
		expect(ua.startUserAgentChat).toHaveBeenCalledTimes(1);
		expect(router.replace).toHaveBeenCalledWith("/c/C5");
	});

	it("a still-syncing agent: getting ready starts by itself and opens the thread when ready", async () => {
		vi.useFakeTimers();
		try {
			const card = (status) => [
				{ ...agent("a"), enabled: 1, sync: { status, synced_at: "x" } },
			];
			api.listAgents.mockResolvedValue(card("Pending"));
			route.query = { agent: "a" };
			ua.startUserAgentChat.mockResolvedValue(thread("C9", "a"));
			const w = await mountHome();
			expect(w.text()).toContain("Waking up");
			// still syncing: only the card is read, the chat is never asked for (no 417, no Error Log)
			await vi.advanceTimersByTimeAsync(9000);
			expect(ua.startUserAgentChat).not.toHaveBeenCalled();
			expect(router.replace).not.toHaveBeenCalled();
			api.listAgents.mockResolvedValue(card("Synced"));
			await vi.advanceTimersByTimeAsync(3000);
			expect(ua.startUserAgentChat).toHaveBeenCalledTimes(1);
			expect(router.replace).toHaveBeenCalledWith("/c/C9");
		} finally {
			vi.useRealTimers();
		}
	});

	it("a switched-off agent does not start the loop", async () => {
		vi.useFakeTimers();
		try {
			api.listAgents.mockResolvedValue([{ ...agent("a"), enabled: 0 }]);
			ua.startUserAgentChat.mockRejectedValue(
				Object.assign(new Error("This agent is switched off."), {
					exc_type: "UserAgentUnavailableError",
				})
			);
			const w = await mountHome();
			await vi.advanceTimersByTimeAsync(9000);
			expect(ua.startUserAgentChat).toHaveBeenCalledTimes(1);
			expect(w.text()).toContain("This agent is switched off.");
			expect(w.text()).not.toContain("Waking up");
		} finally {
			vi.useRealTimers();
		}
	});

	it("a not-ready refusal the strip got starts the loop without a second call first", async () => {
		vi.useFakeTimers();
		try {
			const b = (status) => [
				agent("a"),
				{ ...agent("b"), enabled: 1, sync: { status, synced_at: "x" } },
			];
			api.listAgents.mockResolvedValue(b("Pending"));
			route.query = { agent: "b" };
			refuseAgentStart("b", "This agent is not ready yet.", true);
			ua.startUserAgentChat.mockResolvedValue(thread("C4", "b"));
			const w = await mountHome();
			expect(w.text()).toContain("Waking up");
			expect(router.replace).not.toHaveBeenCalled();
			api.listAgents.mockResolvedValue(b("Synced"));
			await vi.advanceTimersByTimeAsync(3000);
			expect(router.replace).toHaveBeenCalledWith("/c/C4");
		} finally {
			vi.useRealTimers();
		}
	});

	it("gives up after 2 minutes and offers Retry (U3)", async () => {
		vi.useFakeTimers();
		try {
			api.listAgents.mockResolvedValue([{ ...agent("a"), enabled: 0 }]);
			ua.startUserAgentChat.mockRejectedValue(new Error("Still syncing."));
			const w = await mountHome();
			await w.find(".enable").trigger("click");
			await vi.advanceTimersByTimeAsync(2 * 60 * 1000 + 4000);
			expect(w.text()).not.toContain("Waking up");
			expect(w.text()).toContain("Still syncing.");
			expect(w.find("[data-label='Retry']").exists()).toBe(true);
			ua.startUserAgentChat.mockResolvedValue(thread("C8", "a"));
			await w.find("[data-label='Retry']").trigger("click");
			await flushPromises();
			expect(router.replace).toHaveBeenCalledWith("/c/C8");
		} finally {
			vi.useRealTimers();
		}
	});

	it("stops asking when the page goes away (U3)", async () => {
		vi.useFakeTimers();
		try {
			api.listAgents.mockResolvedValue([{ ...agent("a"), enabled: 0 }]);
			ua.startUserAgentChat.mockRejectedValue(new Error("off"));
			const w = await mountHome();
			await w.find(".enable").trigger("click");
			await flushPromises();
			w.unmount();
			const n = ua.startUserAgentChat.mock.calls.length;
			await vi.advanceTimersByTimeAsync(10000);
			expect(ua.startUserAgentChat.mock.calls.length).toBe(n);
		} finally {
			vi.useRealTimers();
		}
	});

	it("deleting it selects another agent, the last one gives the empty state", async () => {
		const w = await offAgent();
		await w.find(".gone").trigger("click");
		await flushPromises();
		expect(w.find("[data-agent='a']").exists()).toBe(false);
		await w.find(".gone").trigger("click");
		await flushPromises();
		expect(w.text()).toContain("Make your first agent");
	});
});

describe("AgentsHome, a clean view and the unread mark", () => {
	it("asks for the clean view on entering and lets go at once on leaving", async () => {
		api.listAgents.mockResolvedValue([agent("a")]);
		ua.startUserAgentChat.mockResolvedValue(thread("C1", "a"));
		const w = await mountHome();
		expect(screen.enterAgentsScreen).toHaveBeenCalledTimes(1);
		w.unmount();
		expect(screen.leaveAgentsScreen).toHaveBeenCalledWith({ immediate: true });
	});

	it("asks for nothing when it only forwards to the marketplace", async () => {
		route.hash = "#featured";
		api.listAgents.mockResolvedValue([agent("a")]);
		const w = await mountHome();
		w.unmount();
		expect(screen.enterAgentsScreen).not.toHaveBeenCalled();
		expect(screen.leaveAgentsScreen).not.toHaveBeenCalled();
	});

	it("marks the pill of an agent whose reply has not been looked at, and reads again every 60 s", async () => {
		vi.useFakeTimers();
		try {
			api.listAgents.mockResolvedValue([
				{ ...agent("a"), thread: "CA", last_reply_at: "2026-11-02 10:00:00" },
				{ ...agent("b"), thread: "CB", last_reply_at: null },
			]);
			ua.startUserAgentChat.mockRejectedValue(new Error("This agent is switched off."));
			const w = await mountHome();
			expect(w.find("[data-unread]").exists()).toBe(false);
			api.listAgents.mockResolvedValue([
				{ ...agent("a"), thread: "CA", last_reply_at: "2026-11-02 12:00:00" },
				{ ...agent("b"), thread: "CB", last_reply_at: null },
			]);
			await vi.advanceTimersByTimeAsync(60000);
			expect(w.find("[data-agent='a'] [data-unread]").exists()).toBe(true);
			w.unmount();
		} finally {
			vi.useRealTimers();
		}
	});
});
