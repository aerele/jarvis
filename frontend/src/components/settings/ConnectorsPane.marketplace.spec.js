import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	deleteConnector: vi.fn(),
	listConnectors: vi.fn(),
	testConnector: vi.fn(),
	updateConnector: vi.fn(),
}));
vi.mock("@/api", () => api);
const router = vi.hoisted(() => ({ push: vi.fn() }));
vi.mock("vue-router", () => ({ useRouter: () => router }));
vi.mock(
	"frappe-ui",
	async () => (await import("@/pages/agents/components/frappeUiStubs.js")).stubs
);
vi.mock("@/components/JvSpinner.vue", () => ({ default: { template: `<span />` } }));
vi.mock("@/components/settings/SettingsPane.vue", () => ({
	default: {
		props: ["title"],
		template: `<div :data-title="title"><slot name="actions" /><slot /></div>`,
	},
}));
vi.mock("@/components/settings/ConnectorRow.vue", () => ({ default: { template: `<div />` } }));
vi.mock("@/components/settings/AddConnectorDialog.vue", () => ({
	default: {
		props: ["modelValue", "preset"],
		template: `<div data-add-dialog :data-open="modelValue" :data-preset="preset" />`,
	},
}));
vi.mock("@/components/settings/ConnectorDirectory.vue", () => ({
	default: { template: `<div data-apps-directory />` },
}));
vi.mock("@/components/settings/StackMarketplace.vue", () => ({
	default: { template: `<div data-stacks-market />` },
}));

import ConnectorsPane from "./ConnectorsPane.vue";
import { useShellStore } from "@/stores/shell";

async function mountPane(intent) {
	useShellStore().settingsIntent = intent;
	const w = mount(ConnectorsPane);
	await flushPromises();
	return w;
}

beforeEach(() => {
	api.listConnectors.mockResolvedValue({ shared: [], mine: [], catalog: [] });
});

describe("ConnectorsPane: Templates link", () => {
	it("closes the window and opens the Templates page", async () => {
		const w = await mountPane(null);
		const store = useShellStore();
		store.settingsOpen = true;
		await w.find("[data-templates-link]").trigger("click");
		expect(store.settingsOpen).toBe(false);
		expect(router.push).toHaveBeenCalledWith({ name: "AgentsTemplates" });
	});
});

describe("ConnectorsPane: Apps and Stacks", () => {
	it("is titled Add-ons", async () => {
		const w = await mountPane(null);
		expect(w.find("[data-title]").attributes("data-title")).toBe("Add-ons");
	});

	it("switches between Apps and Stacks inside Browse", async () => {
		const w = await mountPane({ browse: true });
		const labels = w
			.findAll("[data-market-switch] button, .tab-buttons button")
			.map((b) => b.text());
		expect(labels).toContain("Apps");
		expect(labels).toContain("Stacks");
		expect(w.find("[data-apps-directory]").exists()).toBe(true);
		await w.find('button[data-tab="stacks"]').trigger("click");
		expect(w.find("[data-stacks-market]").exists()).toBe(true);
		expect(w.find("[data-apps-directory]").exists()).toBe(false);
		await w.find('button[data-tab="apps"]').trigger("click");
		expect(w.find("[data-apps-directory]").exists()).toBe(true);
	});

	it("the composer's Browse connectors intent lands on Apps", async () => {
		const w = await mountPane({ browse: true });
		expect(w.find("[data-apps-directory]").exists()).toBe(true);
		expect(w.find("[data-stacks-market]").exists()).toBe(false);
	});

	it("the deep link tab: stacks lands on Stacks", async () => {
		const w = await mountPane({ browse: true, tab: "stacks" });
		expect(w.find("[data-stacks-market]").exists()).toBe(true);
	});

	it("the Connect card's named app opens that app's add dialog, not the Browse list", async () => {
		const w = await mountPane({ browse: true, open: "Gmail" });
		const dlg = w.find("[data-add-dialog]");
		expect(dlg.attributes("data-open")).toBe("true");
		expect(dlg.attributes("data-preset")).toBe("Gmail");
		expect(w.find("[data-apps-directory]").exists()).toBe(false);
	});
});
