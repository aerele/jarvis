import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ listMyApps: vi.fn() }));
const router = vi.hoisted(() => ({ push: vi.fn(), resolve: vi.fn() }));
const shell = vi.hoisted(() => ({ openSettings: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("vue-router", () => ({ useRouter: () => router }));
vi.mock("@/stores/shell", () => ({ useShellStore: () => shell }));
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);
vi.mock("@/components/settings/ConnectorLogo.vue", () => ({
	default: {
		props: ["preset", "size"],
		template: `<span class="clogo" :data-preset="preset" :data-size="size" />`,
	},
}));

import AgentAppsSection from "./AgentAppsSection.vue";

const mountSection = async () => {
	const w = mount(AgentAppsSection);
	await flushPromises();
	return w;
};

const app = (label, extra = {}) => ({
	connector: label.toLowerCase(),
	label,
	connected: true,
	...extra,
});
const NAMES = ["Gmail", "Slack", "Notion", "Stripe", "Xero", "Zoom", "Figma"];
const withApps = (n, extra) => {
	api.listMyApps.mockResolvedValue({
		apps: NAMES.slice(0, n).map((l) => app(l, extra)),
		catalogue_route: "/connectors",
	});
};

beforeEach(() => {
	api.listMyApps.mockReset();
	router.push.mockReset();
	router.resolve.mockReset();
	shell.openSettings.mockReset();
	api.listMyApps.mockResolvedValue({
		apps: [app("Gmail"), app("Slack", { connected: false })],
		catalogue_route: "/connectors",
	});
});

describe("AgentAppsSection row", () => {
	it("shows the connected apps as logos and names, and skips apps that are not connected", async () => {
		const w = await mountSection();
		expect(w.findAll("[data-app-logo]")).toHaveLength(1);
		expect(w.find(".clogo").attributes("data-preset")).toBe("Gmail");
		expect(w.find(".clogo").attributes("data-size")).toBe("15");
		expect(w.text()).toContain("Apps");
		expect(w.text()).toContain("Gmail");
		expect(w.text()).not.toContain("Slack");
		expect(w.find("[data-app-more]").exists()).toBe(false);
	});

	it("uses the preset for the logo when the server sends one, else the label", async () => {
		api.listMyApps.mockResolvedValue({
			apps: [app("My drive", { preset: "Google Drive" })],
		});
		const w = await mountSection();
		expect(w.find(".clogo").attributes("data-preset")).toBe("Google Drive");
	});

	it("two apps: two logos, both names in the sub line", async () => {
		withApps(2);
		const w = await mountSection();
		expect(w.findAll("[data-app-logo]")).toHaveLength(2);
		expect(w.text()).toContain("Gmail, Slack");
	});

	it("three apps: three logos, all names", async () => {
		withApps(3);
		const w = await mountSection();
		expect(w.findAll("[data-app-logo]")).toHaveLength(3);
		expect(w.find("[data-app-more]").exists()).toBe(false);
		expect(w.text()).toContain("Gmail, Slack, Notion");
	});

	it("four or more apps: two logos, a +N chip and 'N apps connected'", async () => {
		withApps(7);
		const w = await mountSection();
		expect(w.findAll("[data-app-logo]")).toHaveLength(2);
		expect(w.find("[data-app-more]").text()).toBe("+5");
		expect(w.text()).toContain("7 apps connected");
		expect(w.text()).not.toContain("Gmail, Slack");
	});

	it("no apps: None connected and a Connect button, no chevron", async () => {
		api.listMyApps.mockResolvedValue({ apps: [], catalogue_route: "/connectors" });
		const w = await mountSection();
		expect(w.text()).toContain("None connected");
		expect(w.find("[data-app-logos]").exists()).toBe(false);
		expect(w.find("[data-label='Show apps']").exists()).toBe(false);
		router.resolve.mockReturnValue({ matched: [{}] });
		await w.find("[data-label='Connect']").trigger("click");
		expect(router.push).toHaveBeenCalledWith("/connectors");
	});
});

describe("AgentAppsSection dialog", () => {
	const open = async (w) => {
		await w.find("[data-label='Show apps']").trigger("click");
		return w.find(".dialog");
	};

	it("opens from the chevron with the intro, the Connected (N) label and one row per app", async () => {
		withApps(3, { scope: "Shared" });
		const w = await mountSection();
		expect(w.find(".dialog").exists()).toBe(false);
		const d = await open(w);
		expect(d.find("h2").text()).toBe("Apps");
		expect(d.text()).toContain("Connect an app once. All your agents can use it.");
		expect(d.text()).toContain("Connected (3)");
		const rows = d.findAll("[data-app-row]");
		expect(rows.map((r) => r.find(".truncate").text())).toEqual(["Gmail", "Slack", "Notion"]);
		expect(rows[0].find(".clogo").attributes("data-size")).toBe("20");
		expect(rows[0].text()).toContain("Shared by your team");
	});

	it("says 'Connected by you' for a personal app and nothing for an unknown scope", async () => {
		api.listMyApps.mockResolvedValue({
			apps: [app("Gmail", { scope: "Personal" }), app("Slack")],
		});
		const w = await mountSection();
		const rows = (await open(w)).findAll("[data-app-row]");
		expect(rows[0].text()).toContain("Connected by you");
		expect(rows[1].text()).toBe("Slack");
	});

	it("has no disconnect, no Connected badge and no suggestions", async () => {
		withApps(2);
		const w = await mountSection();
		const d = await open(w);
		expect(d.text()).not.toMatch(/Disconnect|Add more|Suggest/);
		expect(d.find(".badge").exists()).toBe(false);
	});

	it("shows the search only with more than 5 apps, and it filters by name", async () => {
		withApps(5);
		const five = await mountSection();
		expect((await open(five)).find("input.fc").exists()).toBe(false);

		withApps(7);
		const w = await mountSection();
		const d = await open(w);
		const search = d.find("input.fc");
		expect(search.exists()).toBe(true);
		await search.setValue("sl");
		expect(d.findAll("[data-app-row]")).toHaveLength(1);
		expect(d.find("[data-app-row]").text()).toContain("Slack");
	});

	it("Browse all apps closes the dialog and goes to the catalogue", async () => {
		withApps(2);
		router.resolve.mockReturnValue({ matched: [] });
		const w = await mountSection();
		const d = await open(w);
		await d.find("[data-browse-apps]").trigger("click");
		expect(shell.openSettings).toHaveBeenCalledWith("connectors", { browse: true });
		expect(w.find(".dialog").exists()).toBe(false);
	});
});

describe("AgentAppsSection connect", () => {
	it("Connect goes to the catalogue route when the router knows it", async () => {
		api.listMyApps.mockResolvedValue({ apps: [], catalogue_route: "/connectors" });
		router.resolve.mockReturnValue({ matched: [{}] });
		const w = await mountSection();
		await w.find("[data-label='Connect']").trigger("click");
		expect(router.push).toHaveBeenCalledWith("/connectors");
		expect(shell.openSettings).not.toHaveBeenCalled();
	});

	it("falls back to the Connectors pane of Settings: the router has no catalogue page", async () => {
		api.listMyApps.mockResolvedValue({ apps: [], catalogue_route: "/connectors" });
		router.resolve.mockReturnValue({ matched: [] });
		const w = await mountSection();
		await w.find("[data-label='Connect']").trigger("click");
		expect(router.push).not.toHaveBeenCalled();
		expect(shell.openSettings).toHaveBeenCalledWith("connectors", { browse: true });
	});

	it("treats the router's catch-all NotFound as unknown, not as the catalogue", async () => {
		api.listMyApps.mockResolvedValue({ apps: [], catalogue_route: "/connectors" });
		router.resolve.mockReturnValue({ name: "NotFound", matched: [{}] });
		const w = await mountSection();
		await w.find("[data-label='Connect']").trigger("click");
		expect(router.push).not.toHaveBeenCalled();
		expect(shell.openSettings).toHaveBeenCalledWith("connectors", { browse: true });
	});

	it("opens the pane a ?settings= route names, since the app reads that param only on load", async () => {
		api.listMyApps.mockResolvedValue({ apps: [], catalogue_route: "/?settings=connectors" });
		router.resolve.mockReturnValue({
			name: "Chat",
			matched: [{}],
			query: { settings: "connectors" },
		});
		const w = await mountSection();
		await w.find("[data-label='Connect']").trigger("click");
		expect(router.push).not.toHaveBeenCalled();
		expect(shell.openSettings).toHaveBeenCalledWith("connectors", { browse: true });
	});

	it("falls back too when the server sent no route or the call failed", async () => {
		api.listMyApps.mockRejectedValue(new Error("x"));
		const w = await mountSection();
		await w.find("[data-label='Connect']").trigger("click");
		expect(shell.openSettings).toHaveBeenCalledWith("connectors", { browse: true });
	});
});
