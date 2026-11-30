import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	getComputer: vi.fn(),
	takeControl: vi.fn(),
	handBack: vi.fn(),
	closeComputer: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentComputerSection from "./AgentComputerSection.vue";

const agent = (extra = {}) => ({
	name: "UA-1",
	agent_name: "Sales bot",
	is_owner: true,
	computer: true,
	computer_available: true,
	...extra,
});
const info = (extra = {}) => ({
	available: true,
	enabled: true,
	state: "ready",
	control: "agent",
	url: "https://example.com/a",
	title: "Example page",
	...extra,
});
const mounted = [];
const mountSection = async (a = agent()) => {
	const w = mount(AgentComputerSection, { props: { agent: a } });
	mounted.push(w);
	await flushPromises();
	return w;
};
const btn = (w, label) => w.find(`[data-label='${label}']`);
const labels = (w) => w.findAll("button").map((b) => b.attributes("data-label"));

beforeEach(() => {
	vi.useFakeTimers();
	Object.values(api).forEach((f) => f.mockReset());
	api.getComputer.mockResolvedValue(info());
});
afterEach(() => {
	mounted.splice(0).forEach((w) => w.unmount());
	vi.useRealTimers();
	vi.restoreAllMocks();
});

describe("not offered on the site", () => {
	it("stays the Coming soon placeholder and never calls the server", async () => {
		const w = await mountSection(agent({ computer_available: false }));
		expect(w.find(".badge").text()).toBe("Coming soon");
		expect(w.find("button").exists()).toBe(false);
		expect(api.getComputer).not.toHaveBeenCalled();
	});
});

describe("card states", () => {
	it("off, owner: one line and a Set up button that asks for the settings", async () => {
		api.getComputer.mockResolvedValue(info({ state: "off", enabled: false }));
		const w = await mountSection();
		expect(w.text()).toContain("This agent has no computer.");
		await btn(w, "Set up").trigger("click");
		expect(w.emitted("setup")).toHaveLength(1);
	});

	it("off, not the owner: the line, no button", async () => {
		api.getComputer.mockResolvedValue(info({ state: "off" }));
		const w = await mountSection(agent({ is_owner: false }));
		expect(w.text()).toContain("This agent has no computer.");
		expect(w.find("button").exists()).toBe(false);
	});

	it("closed: the plain line and no button", async () => {
		api.getComputer.mockResolvedValue(info({ state: "closed" }));
		const w = await mountSection();
		expect(w.text()).toContain("The computer is closed. The agent opens it when it needs it.");
		expect(w.find("button").exists()).toBe(false);
	});

	it("ready, agent in control: page, badge, Take control and Close", async () => {
		const w = await mountSection();
		expect(w.find("[data-page]").text()).toBe("Example page");
		expect(w.find(".badge").text()).toBe("Agent is working");
		expect(labels(w)).toEqual(["Take control", "Close"]);
		expect(w.text()).not.toContain("The agent waits");
	});

	it("ready, no title: the address", async () => {
		api.getComputer.mockResolvedValue(info({ title: "" }));
		const w = await mountSection();
		expect(w.find("[data-page]").text()).toBe("https://example.com/a");
	});

	it("ready, person in control: badge, Open the screen, Hand back, Close, the waiting line", async () => {
		api.getComputer.mockResolvedValue(info({ control: "person" }));
		const w = await mountSection();
		expect(w.find(".badge").text()).toBe("You are in control");
		expect(labels(w)).toEqual(["Open the screen", "Hand back", "Close"]);
		expect(w.text()).toContain("The agent waits while you are in control.");
	});

	it("says nothing with a dash and shows no technical word", async () => {
		api.getComputer.mockResolvedValue(info({ control: "person" }));
		const w = await mountSection();
		expect(w.text()).not.toMatch(/[–—]|lease|pool|token|vnc/i);
	});
});

describe("actions", () => {
	it("Take control opens the returned link in a new tab and shows who is in control", async () => {
		const win = {};
		const open = vi.spyOn(window, "open").mockReturnValue(win);
		api.takeControl.mockResolvedValue({ view_url: "/computer-view/abc", control: "person" });
		api.getComputer
			.mockResolvedValueOnce(info())
			.mockResolvedValue(info({ control: "person" }));
		const w = await mountSection();
		await btn(w, "Take control").trigger("click");
		await flushPromises();
		expect(api.takeControl).toHaveBeenCalledWith("UA-1");
		expect(open).toHaveBeenCalledWith("/computer-view/abc", "_blank");
		expect(win.opener).toBeNull();
		expect(w.find(".badge").text()).toBe("You are in control");
		expect(w.find("[data-blocked]").exists()).toBe(false);
	});

	it("a blocked pop-up leaves a button that opens the same link on the next click", async () => {
		const open = vi.spyOn(window, "open").mockReturnValue(null);
		api.takeControl.mockResolvedValue({ view_url: "/computer-view/abc", control: "person" });
		api.getComputer
			.mockResolvedValueOnce(info())
			.mockResolvedValue(info({ control: "person" }));
		const w = await mountSection();
		await btn(w, "Take control").trigger("click");
		await flushPromises();
		expect(w.find("[data-blocked]").exists()).toBe(true);
		open.mockReturnValue({});
		await btn(w, "Open the screen").trigger("click");
		await flushPromises();
		expect(open).toHaveBeenLastCalledWith("/computer-view/abc", "_blank");
		expect(api.takeControl).toHaveBeenCalledTimes(1);
		expect(w.find("[data-blocked]").exists()).toBe(false);
	});

	it("Open the screen with no waiting link takes control again", async () => {
		const open = vi.spyOn(window, "open").mockReturnValue({});
		api.getComputer.mockResolvedValue(info({ control: "person" }));
		api.takeControl.mockResolvedValue({ view_url: "/v/2", control: "person" });
		const w = await mountSection();
		await btn(w, "Open the screen").trigger("click");
		await flushPromises();
		expect(api.takeControl).toHaveBeenCalledWith("UA-1");
		expect(open).toHaveBeenCalledWith("/v/2", "_blank");
	});

	it("Hand back calls the server and reads the card again", async () => {
		api.getComputer
			.mockResolvedValueOnce(info({ control: "person" }))
			.mockResolvedValue(info());
		api.handBack.mockResolvedValue(info());
		const w = await mountSection();
		await btn(w, "Hand back").trigger("click");
		await flushPromises();
		expect(api.handBack).toHaveBeenCalledWith("UA-1");
		expect(w.find(".badge").text()).toBe("Agent is working");
	});

	it("Close asks first, then closes", async () => {
		api.getComputer.mockResolvedValueOnce(info()).mockResolvedValue(info({ state: "closed" }));
		api.closeComputer.mockResolvedValue(info({ state: "closed" }));
		const w = await mountSection();
		await btn(w, "Close").trigger("click");
		expect(w.find(".dialog").text()).toContain("Close the computer?");
		expect(w.find(".dialog").text()).toContain(
			"Everything on it is cleared. Files you did not save are lost.",
		);
		expect(api.closeComputer).not.toHaveBeenCalled();
		await w.find(".dialog [data-confirm]").trigger("click");
		await flushPromises();
		expect(api.closeComputer).toHaveBeenCalledWith("UA-1");
		expect(w.text()).toContain("The computer is closed.");
		expect(w.find(".dialog").exists()).toBe(false);
	});

	it("Cancel on the close question closes nothing", async () => {
		const w = await mountSection();
		await btn(w, "Close").trigger("click");
		await w.find(".dialog [data-label='Cancel']").trigger("click");
		expect(api.closeComputer).not.toHaveBeenCalled();
	});

	it("shows the backend's sentence inline", async () => {
		api.takeControl.mockRejectedValue({
			messages: ["The computer is in use right now. Try again in a few minutes."],
		});
		const w = await mountSection();
		await btn(w, "Take control").trigger("click");
		await flushPromises();
		expect(w.find(".err").text()).toContain("The computer is in use right now.");
	});
});

describe("polling", () => {
	it("reads every 5 s while open and stops on unmount", async () => {
		const w = await mountSection();
		expect(api.getComputer).toHaveBeenCalledTimes(1);
		await vi.advanceTimersByTimeAsync(5000);
		expect(api.getComputer).toHaveBeenCalledTimes(2);
		await vi.advanceTimersByTimeAsync(5000);
		expect(api.getComputer).toHaveBeenCalledTimes(3);
		w.unmount();
		await vi.advanceTimersByTimeAsync(20000);
		expect(api.getComputer).toHaveBeenCalledTimes(3);
	});

	it("does not poll while closed", async () => {
		api.getComputer.mockResolvedValue(info({ state: "closed" }));
		await mountSection();
		await vi.advanceTimersByTimeAsync(20000);
		expect(api.getComputer).toHaveBeenCalledTimes(1);
	});

	it("stops while the tab is hidden and reads again when it returns", async () => {
		await mountSection();
		const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
		document.dispatchEvent(new Event("visibilitychange"));
		await vi.advanceTimersByTimeAsync(20000);
		expect(api.getComputer).toHaveBeenCalledTimes(1);
		hidden.mockReturnValue(false);
		document.dispatchEvent(new Event("visibilitychange"));
		await flushPromises();
		expect(api.getComputer).toHaveBeenCalledTimes(2);
		await vi.advanceTimersByTimeAsync(5000);
		expect(api.getComputer).toHaveBeenCalledTimes(3);
	});
});
