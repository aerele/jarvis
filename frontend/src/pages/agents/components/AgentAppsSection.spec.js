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

const agent = (extra = {}) => ({
	name: "UA-1",
	is_owner: true,
	apps: [
		{ key: "gmail", label: "Gmail" },
		{ key: "zoom", label: "Zoom" },
	],
	...extra,
});
const mountSection = async (a = agent()) => {
	const w = mount(AgentAppsSection, { props: { agent: a } });
	await flushPromises();
	return w;
};

const NAMES = ["Gmail", "Slack", "Notion", "Stripe", "Xero", "Zoom", "Figma"];
const listOf = (n) => NAMES.slice(0, n).map((l) => ({ key: l.toLowerCase(), label: l }));
const withAgentApps = (n, extra) => agent({ apps: listOf(n), ...extra });

beforeEach(() => {
	api.listMyApps.mockReset();
	router.push.mockReset();
	router.resolve.mockReset();
	shell.openSettings.mockReset();
	api.listMyApps.mockResolvedValue({
		apps: [
			{ connector: "C-1", key: "gmail", label: "Gmail", connected: true },
			{ connector: "C-2", key: "slack", label: "Slack", connected: true },
		],
		catalogue_route: "/connectors",
	});
});

const open = async (w) => {
	await w.find("[data-label='Show apps']").trigger("click");
	return w.find(".dialog");
};

describe("AgentAppsSection row", () => {
	it("shows the agent's own apps as logos and names, not the viewer's other apps", async () => {
		const w = await mountSection();
		expect(w.findAll("[data-app-logo]")).toHaveLength(2);
		expect(w.find(".clogo").attributes("data-preset")).toBe("Gmail");
		expect(w.find(".clogo").attributes("data-size")).toBe("15");
		expect(w.find("[data-apps-summary]").text()).toBe("Gmail, Zoom");
		expect(w.text()).not.toContain("Slack");
		expect(w.text()).not.toMatch(/[\u2013\u2014]/);
	});

	it("uses the preset for the logo when the server sends one, else the label", async () => {
		api.listMyApps.mockResolvedValue({
			apps: [{ key: "gmail", label: "Work mail", preset: "Gmail", connected: true }],
		});
		const w = await mountSection(agent({ apps: [{ key: "gmail", label: "Work mail" }] }));
		expect(w.find(".clogo").attributes("data-preset")).toBe("Gmail");
	});

	it("three apps: three logos, all names", async () => {
		const w = await mountSection(withAgentApps(3));
		expect(w.findAll("[data-app-logo]")).toHaveLength(3);
		expect(w.find("[data-app-more]").exists()).toBe(false);
		expect(w.text()).toContain("Gmail, Slack, Notion");
	});

	it("four or more apps: two logos, a +N chip and 'N apps'", async () => {
		const w = await mountSection(withAgentApps(7));
		expect(w.findAll("[data-app-logo]")).toHaveLength(2);
		expect(w.find("[data-app-more]").text()).toBe("+5");
		expect(w.find("[data-apps-summary]").text()).toBe("7 apps");
	});

	it("no apps: the owner gets Choose apps, which asks for the settings", async () => {
		const w = await mountSection(agent({ apps: [] }));
		expect(w.find("[data-apps-summary]").text()).toBe("None chosen yet");
		expect(w.find("[data-app-logos]").exists()).toBe(false);
		expect(w.find("[data-label='Show apps']").exists()).toBe(false);
		await w.find("[data-choose-apps]").trigger("click");
		expect(w.emitted("choose")).toHaveLength(1);
	});

	it("no apps, legacy custom agent: no Choose apps button", async () => {
		const w = await mountSection(agent({ apps: [], ability: "custom" }));
		expect(w.find("[data-apps-summary]").text()).toBe("None chosen yet");
		expect(w.find("[data-choose-apps]").exists()).toBe(false);
	});

	it("no apps, shared agent: says so, no button", async () => {
		const w = await mountSection(agent({ apps: [], is_owner: false }));
		expect(w.find("[data-apps-summary]").text()).toBe("No apps yet");
		expect(w.find("[data-choose-apps]").exists()).toBe(false);
		expect(w.find("[data-label='Show apps']").exists()).toBe(false);
	});
});

describe("AgentAppsSection dialog", () => {
	it("lists the agent's apps, each Connected or not for the viewer", async () => {
		const w = await mountSection();
		expect(w.find(".dialog").exists()).toBe(false);
		const d = await open(w);
		expect(d.find("h2").text()).toBe("Apps");
		expect(d.findAll("[data-app]").map((r) => r.attributes("data-app"))).toEqual([
			"gmail",
			"zoom",
		]);
		expect(d.find("[data-app='gmail'] .badge").text()).toBe("Connected");
		expect(d.find("[data-app='zoom'] .badge").text()).toBe("Not connected");
		expect(d.find("[data-app='gmail'] .clogo").attributes("data-size")).toBe("20");
		expect(d.text()).not.toMatch(/Disconnect|Suggest/);
	});

	it("shows the search only with more than 5 apps, and it filters by name", async () => {
		const five = await mountSection(withAgentApps(5));
		expect((await open(five)).find("input.fc").exists()).toBe(false);

		const w = await mountSection(withAgentApps(7));
		const d = await open(w);
		const search = d.find("input.fc");
		expect(search.exists()).toBe(true);
		await search.setValue("sl");
		expect(d.findAll("[data-app-row]")).toHaveLength(1);
		expect(d.find("[data-app-row]").text()).toContain("Slack");
	});

	it("Connect apps closes the dialog and goes to the catalogue", async () => {
		router.resolve.mockReturnValue({ matched: [] });
		const w = await mountSection();
		const d = await open(w);
		await d.find("[data-browse-apps]").trigger("click");
		expect(shell.openSettings).toHaveBeenCalledWith("connectors", { browse: true });
		expect(w.find(".dialog").exists()).toBe(false);
	});
});

describe("AgentAppsSection connect", () => {
	const connect = async (w) => (await open(w)).find("[data-browse-apps]").trigger("click");

	it("goes to the catalogue route when the router knows it", async () => {
		router.resolve.mockReturnValue({ matched: [{}] });
		const w = await mountSection();
		await connect(w);
		expect(router.push).toHaveBeenCalledWith("/connectors");
		expect(shell.openSettings).not.toHaveBeenCalled();
	});

	it("treats the router's catch-all NotFound as unknown, not as the catalogue", async () => {
		router.resolve.mockReturnValue({ name: "NotFound", matched: [{}] });
		const w = await mountSection();
		await connect(w);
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
		await connect(w);
		expect(router.push).not.toHaveBeenCalled();
		expect(shell.openSettings).toHaveBeenCalledWith("connectors", { browse: true });
	});

	it("falls back when the call failed: every app shows Not connected", async () => {
		api.listMyApps.mockRejectedValue(new Error("x"));
		const w = await mountSection();
		const d = await open(w);
		expect(d.find("[data-app='gmail'] .badge").text()).toBe("Not connected");
		await d.find("[data-browse-apps]").trigger("click");
		expect(shell.openSettings).toHaveBeenCalledWith("connectors", { browse: true });
	});

	it("reads the connected apps again when the panel bumps refresh", async () => {
		const w = await mountSection(agent({ apps: [{ key: "github", label: "GitHub" }] }));
		expect(w.find("[data-apps-summary]").text()).toBe("GitHub");
		api.listMyApps.mockResolvedValue({
			apps: [{ connector: "C-9", key: "github", label: "GitHub", connected: true }],
			catalogue_route: "",
		});
		await w.setProps({ refresh: 1 });
		await flushPromises();
		expect(api.listMyApps).toHaveBeenCalledTimes(2);
		await w.find("[data-label='Show apps']").trigger("click");
		expect(w.find("[data-app='github']").text()).toContain("Connected");
	});
});
