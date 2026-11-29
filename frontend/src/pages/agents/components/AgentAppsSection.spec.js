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

const mountSection = async () => {
	const w = mount(AgentAppsSection);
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
			{ connector: "gmail", label: "Gmail", connected: true },
			{ connector: "slack", label: "Slack", connected: false },
		],
		catalogue_route: "/connectors",
	});
});

describe("AgentAppsSection", () => {
	it("lists connected apps with a Connected Badge and says it once", async () => {
		const w = await mountSection();
		expect(w.text()).toContain("Gmail");
		expect(w.text()).not.toContain("Slack");
		expect(w.find(".badge").text()).toBe("Connected");
		expect(w.text()).toContain("Connect an app once. All your agents can use it.");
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
