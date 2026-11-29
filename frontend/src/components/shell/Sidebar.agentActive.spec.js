import { mount } from "@vue/test-utils";
import { reactive } from "vue";
import { beforeEach, describe, expect, it, vi } from "vitest";

// While an agent thread is open (route /c/:id), the sidebar highlights Agents, not a chat row.
const route = reactive({ path: "/", name: "Chat", params: {} });
vi.mock("vue-router", () => ({ useRoute: () => route, useRouter: () => ({ push: vi.fn() }) }));
vi.mock("frappe-ui", () => ({
	Badge: { template: "<span/>" },
	FeatherIcon: { template: "<i/>" },
	KeyboardShortcut: { template: "<span/>" },
}));
vi.mock("@/stores/shell", async () => {
	const { reactive } = await import("vue");
	const store = reactive({
		mobile: false,
		sidebarCollapsed: false,
		sidebarWidth: 240,
		conversations: [],
		conversationsLoading: false,
		approvalsCount: 0,
		paletteOpen: false,
		requestNewChat: vi.fn(),
	});
	return { useShellStore: () => store };
});
vi.mock("@/api", () => ({
	getMySettings: vi.fn(async () => ({})),
	setSidebarOrder: vi.fn(async () => ({})),
}));
vi.mock("./UserMenu.vue", () => ({ default: { template: "<div/>" } }));
vi.mock("./ConversationRow.vue", () => ({ default: { template: "<div/>" } }));
vi.mock("./SidebarLink.vue", () => ({
	default: {
		props: ["label", "onClick", "isActive"],
		template: '<a class="link" :data-active="String(!!isActive)">{{ label }}</a>',
	},
}));

import { clearAgentThread, syncAgentThread } from "@/lib/agentThread";
import Sidebar from "./Sidebar.vue";

const active = (w) => w.findAll(".link").filter((l) => l.attributes("data-active") === "true");

beforeEach(() => {
	clearAgentThread();
	Object.assign(route, { path: "/", name: "Chat", params: {} });
});

describe("Sidebar highlight for an agent thread", () => {
	it("highlights Agents on /c/:id when the conversation is an agent thread", async () => {
		syncAgentThread("C1", { agent_thread: true, user_agent_row: "UA-1" });
		Object.assign(route, { path: "/c/C1", name: "Conversation", params: { id: "C1" } });
		const w = mount(Sidebar);
		expect(active(w).map((l) => l.text())).toEqual(["Agents"]);
	});

	it("highlights nothing for an ordinary chat", async () => {
		syncAgentThread("C1", { agent_thread: false });
		Object.assign(route, { path: "/c/C1", name: "Conversation", params: { id: "C1" } });
		expect(active(mount(Sidebar))).toHaveLength(0);
	});

	it("still highlights Agents on /agents", async () => {
		Object.assign(route, { path: "/agents", name: "AgentsList", params: {} });
		expect(active(mount(Sidebar)).map((l) => l.text())).toEqual(["Agents"]);
	});
});
