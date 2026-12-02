import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ listMyApps: vi.fn() }));
const router = vi.hoisted(() => ({ push: vi.fn(), resolve: vi.fn() }));
const shell = vi.hoisted(() => ({ openSettings: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("vue-router", () => ({ useRouter: () => router }));
vi.mock("@/stores/shell", () => ({ useShellStore: () => shell }));
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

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

describe("AgentAppsSection", () => {
	it("lists the agent's own apps, each Connected or not for the viewer", async () => {
		const w = await mountSection();
		expect(w.findAll("[data-app]").map((r) => r.attributes("data-app"))).toEqual([
			"gmail",
			"zoom",
		]);
		expect(w.text()).not.toContain("Slack");
		expect(w.find("[data-app='gmail'] .badge").text()).toBe("Connected");
		expect(w.find("[data-app='zoom'] .badge").text()).toBe("Not connected");
		expect(w.text()).not.toContain("All your agents can use it.");
		expect(w.text()).not.toMatch(/[\u2013\u2014]/);
	});

	it("says there are no apps yet, and where the owner ticks them", async () => {
		let w = await mountSection(agent({ apps: [] }));
		expect(w.find("[data-apps-empty]").text()).toBe("No apps yet. Tick them in its settings.");
		w = await mountSection(agent({ apps: [], is_owner: false }));
		expect(w.find("[data-apps-empty]").text()).toBe("No apps yet.");
	});

	it("Connect apps goes to the catalogue route when the router knows it", async () => {
		router.resolve.mockReturnValue({ matched: [{}] });
		const w = await mountSection();
		await w.find("[data-label='Connect apps']").trigger("click");
		expect(router.push).toHaveBeenCalledWith("/connectors");
		expect(shell.openSettings).not.toHaveBeenCalled();
	});

	it("falls back to the Connectors pane of Settings: the router has no catalogue page", async () => {
		router.resolve.mockReturnValue({ matched: [] });
		const w = await mountSection();
		await w.find("[data-label='Connect apps']").trigger("click");
		expect(router.push).not.toHaveBeenCalled();
		expect(shell.openSettings).toHaveBeenCalledWith("connectors", { browse: true });
	});

	it("treats the router's catch-all NotFound as unknown, not as the catalogue", async () => {
		router.resolve.mockReturnValue({ name: "NotFound", matched: [{}] });
		const w = await mountSection();
		await w.find("[data-label='Connect apps']").trigger("click");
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
		await w.find("[data-label='Connect apps']").trigger("click");
		expect(router.push).not.toHaveBeenCalled();
		expect(shell.openSettings).toHaveBeenCalledWith("connectors", { browse: true });
	});

	it("falls back too when the server sent no route or the call failed", async () => {
		api.listMyApps.mockRejectedValue(new Error("x"));
		const w = await mountSection();
		await w.find("[data-label='Connect apps']").trigger("click");
		expect(shell.openSettings).toHaveBeenCalledWith("connectors", { browse: true });
	});
});
