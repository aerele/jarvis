import { mount, flushPromises } from "@vue/test-utils";
import { reactive } from "vue";
import { beforeEach, describe, expect, it, vi } from "vitest";

// The Agents item of the sidebar shows a small dot while any agent has a reply nobody has looked at.
const route = reactive({ path: "/skills", name: "SkillsList", params: {} });
vi.mock("vue-router", () => ({ useRoute: () => route, useRouter: () => ({ push: vi.fn() }) }));
vi.mock("frappe-ui", () => ({
	Badge: { template: "<span/>" },
	FeatherIcon: { template: "<i/>" },
	KeyboardShortcut: { template: "<span/>" },
}));
const shell = vi.hoisted(() => ({ store: null }));
vi.mock("@/stores/shell", async () => {
	const { reactive } = await import("vue");
	shell.store = reactive({
		mobile: false,
		sidebarCollapsed: false,
		sidebarWidth: 240,
		conversations: [],
		conversationsLoading: false,
		approvalsCount: 0,
		hasUnseenShares: false,
		paletteOpen: false,
		unreadConvs: new Set(),
		clearUnread: vi.fn(),
		requestNewChat: vi.fn(),
	});
	return { useShellStore: () => shell.store };
});
vi.mock("@/api", () => ({
	getMySettings: vi.fn(async () => ({})),
	setSidebarOrder: vi.fn(async () => ({})),
}));
const fw = vi.hoisted(() => ({ listAgents: vi.fn() }));
vi.mock("@/api/agentsFramework", () => fw);
vi.mock("./UserMenu.vue", () => ({ default: { template: "<div/>" } }));
vi.mock("./ConversationRow.vue", () => ({ default: { template: "<div/>" } }));
vi.mock("./SidebarLink.vue", () => ({
	default: {
		props: ["label", "icon"],
		template:
			'<a class="link" :data-label="label"><component :is="icon" v-if="icon && typeof icon !== \'string\'" />{{ label }}<slot name="right" /></a>',
	},
}));

import { publishAgents, resetAgentUnread } from "@/lib/agentUnread";
import Sidebar from "./Sidebar.vue";

const row = (last) => ({ name: "UA-1", thread: "C1", last_reply_at: last });
// The sidebar reads the list once on mount: seed the baseline, then answer with a newer reply.
const withReply = () => {
	publishAgents([row("2026-11-02 10:00:00")]);
	fw.listAgents.mockResolvedValue([row("2026-11-02 11:00:00")]);
};
const dot = (w) => w.find("[aria-label='New agent replies']");

beforeEach(() => {
	localStorage.clear();
	resetAgentUnread();
	shell.store.sidebarCollapsed = false;
	shell.store.unreadConvs = new Set();
	fw.listAgents.mockReset();
	fw.listAgents.mockResolvedValue([]);
});

describe("Sidebar dot on Agents", () => {
	it("shows no dot when no agent has an unread reply", async () => {
		publishAgents([row("2026-11-02 10:00:00")]);
		const w = mount(Sidebar);
		await flushPromises();
		expect(dot(w).exists()).toBe(false);
	});

	it("shows a dot, not a count, on the Agents item when an agent replied", async () => {
		withReply();
		const w = mount(Sidebar);
		await flushPromises();
		const agents = w.find(".link[data-label='Agents']");
		expect(agents.find("[aria-label='New agent replies']").exists()).toBe(true);
		expect(agents.text()).toBe("Agents");
		// the other items stay quiet
		expect(w.findAll("[aria-label='New agent replies']")).toHaveLength(1);
	});

	it("follows the live signal of the shell store and goes when the thread is opened", async () => {
		fw.listAgents.mockResolvedValue([row("2026-11-02 10:00:00")]);
		const w = mount(Sidebar);
		await flushPromises();
		expect(dot(w).exists()).toBe(false);
		shell.store.unreadConvs = new Set(["C1"]);
		await flushPromises();
		expect(dot(w).exists()).toBe(true);
		shell.store.unreadConvs = new Set();
		await flushPromises();
		expect(dot(w).exists()).toBe(false);
	});

	it("shows the floating dot on the collapsed rail", async () => {
		shell.store.sidebarCollapsed = true;
		withReply();
		const w = mount(Sidebar);
		await flushPromises();
		expect(w.find("div.absolute[aria-label='New agent replies']").exists()).toBe(true);
	});

	it("reads the agents once on mount so the dot is right before Agents is opened", async () => {
		fw.listAgents.mockResolvedValue([row("2026-11-02 10:00:00")]);
		mount(Sidebar);
		await flushPromises();
		expect(fw.listAgents).toHaveBeenCalledTimes(1);
	});
});

describe("Sidebar Agents link, pinned under the logo", () => {
	it("shows New until the person opens Agents once, then never again", async () => {
		const w = mount(Sidebar);
		await flushPromises();
		expect(w.find(".link[data-label='Agents'] [data-agents-new]").exists()).toBe(true);
		route.path = "/agents";
		await flushPromises();
		expect(w.find(".link[data-label='Agents'] [data-agents-new]").exists()).toBe(false);
		expect(localStorage.getItem("jarvis-agents-visited")).toBe("1");
		route.path = "/skills";
		const again = mount(Sidebar);
		await flushPromises();
		expect(again.find(".link[data-label='Agents'] [data-agents-new]").exists()).toBe(false);
	});

	it("sits first, outside the reorderable list, so a saved order can never move it", async () => {
		const w = mount(Sidebar);
		await flushPromises();
		const labels = w.findAll(".link").map((l) => l.attributes("data-label"));
		expect(labels[0]).toBe("Agents");
		expect(labels.filter((l) => l === "Agents")).toHaveLength(1);
	});

	it("draws the line face in the text colour, so it follows light and dark", async () => {
		const w = mount(Sidebar);
		await flushPromises();
		const svg = w.find(".link[data-label='Agents'] svg");
		expect(svg.attributes("stroke")).toBe("currentColor");
		expect(svg.findAll("rect")).toHaveLength(3);
	});
});
