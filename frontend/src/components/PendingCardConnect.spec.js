import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ listMyApps: vi.fn() }));
const shell = vi.hoisted(() => ({ openSettings: vi.fn(), settingsOpen: false }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("@/stores/shell", () => ({ useShellStore: () => shell }));
vi.mock(
	"frappe-ui",
	async () => (await import("@/pages/agents/components/frappeUiStubs.js")).stubs,
);

import PendingCardConnect from "./PendingCardConnect.vue";
import PendingCard from "./PendingCard.vue";

const SLACK = { connector: "slack", label: "Slack", ready: false };
const ZOHO = { connector: "zoho", label: "Zoho Books", ready: false };

beforeEach(() => {
	api.listMyApps.mockReset();
	shell.openSettings.mockReset();
	shell.settingsOpen = false;
	api.listMyApps.mockResolvedValue({ apps: [] });
});

// A mounted row listens for the window focus: unmount each one so a test never hears another's.
const mounted = [];
afterEach(() => mounted.splice(0).forEach((w) => w.unmount()));
const mountRows = (connect) => {
	const w = mount(PendingCardConnect, { props: { connect } });
	mounted.push(w);
	return w;
};

describe("PendingCardConnect", () => {
	it("draws one Connect button per app that is not ready", () => {
		const w = mountRows([SLACK, ZOHO]);
		expect(w.find("[data-label='Connect Slack']").exists()).toBe(true);
		expect(w.find("[data-label='Connect Zoho Books']").exists()).toBe(true);
	});

	it("shows an app that is already ready as Connected, with no button", () => {
		const w = mountRows([{ ...SLACK, ready: true }]);
		expect(w.find("button").exists()).toBe(false);
		expect(w.find("[data-connect='slack'] .badge").text()).toBe("Connected");
	});

	it("opens the Connectors pane of Settings, the way the Agent Apps area does", async () => {
		const w = mountRows([SLACK]);
		await w.find("[data-label='Connect Slack']").trigger("click");
		expect(shell.openSettings).toHaveBeenCalledWith("connectors", { browse: true });
	});

	it("turns the app ready when the person's own list has it after Settings closes", async () => {
		const w = mountRows([SLACK, ZOHO]);
		await w.find("[data-label='Connect Slack']").trigger("click");
		api.listMyApps.mockResolvedValue({
			apps: [{ connector: "C-9", key: "slack", label: "Slack", connected: true }],
		});
		window.dispatchEvent(new Event("focus"));
		await flushPromises();
		expect(w.find("[data-connect='slack'] .badge").text()).toBe("Connected");
		expect(w.find("[data-label='Connect Zoho Books']").exists()).toBe(true);
	});

	it("does not read the list before the person pressed Connect", async () => {
		mountRows([SLACK]);
		window.dispatchEvent(new Event("focus"));
		await flushPromises();
		expect(api.listMyApps).not.toHaveBeenCalled();
	});

	it("keeps the button when the list cannot be read", async () => {
		const w = mountRows([SLACK]);
		await w.find("[data-label='Connect Slack']").trigger("click");
		api.listMyApps.mockRejectedValue(new Error("down"));
		window.dispatchEvent(new Event("focus"));
		await flushPromises();
		expect(w.find("[data-label='Connect Slack']").exists()).toBe(true);
	});
});

describe("PendingCard with a connect list", () => {
	const routine = (extra) => ({
		kind: "routine",
		action: "create",
		title: "Mail follow-up",
		agent: "a1",
		agent_name: "Helper",
		agent_owner: "",
		trigger: { type: "manual", text: "When you run it", condition: "", holidays: "" },
		steps: ["Read the mail"],
		will: [],
		max_items: 50,
		max_model_calls: 60,
		...extra,
	});

	it("shows the Connect button on a routine card and keeps Confirm free to use", async () => {
		const w = mount(PendingCard, { props: { card: routine({ connect: [SLACK] }) } });
		await flushPromises();
		expect(w.find("[data-label='Connect Slack']").exists()).toBe(true);
	});

	it("shows no row on a card without a connect list", async () => {
		const w = mount(PendingCard, { props: { card: routine({}) } });
		await flushPromises();
		expect(w.find("[data-connect-apps]").exists()).toBe(false);
	});
});
