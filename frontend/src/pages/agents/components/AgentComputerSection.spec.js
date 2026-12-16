import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	getComputer: vi.fn(),
	getPreview: vi.fn(),
	listComputerActivity: vi.fn(),
	takeControl: vi.fn(),
	handBack: vi.fn(),
	closeComputer: vi.fn(),
	listSavedFiles: vi.fn(),
	deleteSavedFile: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

vi.mock("./ComputerViewerDialog.vue", () => ({
	default: {
		name: "ComputerViewerDialog",
		props: ["modelValue", "agent", "control"],
		template: "<div class='viewer' :data-control='control' />",
	},
}));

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
	api.getPreview.mockResolvedValue({ image: "data:image/png;base64,AAA", at: 1 });
	api.listComputerActivity.mockResolvedValue([]);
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

	it("ready, agent in control: the picture, the badge and page, Close", async () => {
		const w = await mountSection();
		expect(w.find("[data-page]").text()).toBe("Example page");
		expect(w.find(".badge").text()).toBe("Agent is working");
		expect(w.find("[data-preview] img").attributes("src")).toBe("data:image/png;base64,AAA");
		expect(labels(w).filter(Boolean)).toEqual(["Close", "Recent activity"]);
		expect(w.text()).not.toContain("Take control");
	});

	it("ready, no title: the address", async () => {
		api.getComputer.mockResolvedValue(info({ title: "" }));
		const w = await mountSection();
		expect(w.find("[data-page]").text()).toBe("https://example.com/a");
	});

	it("ready, person in control: the badge says so", async () => {
		api.getComputer.mockResolvedValue(info({ control: "person" }));
		const w = await mountSection();
		expect(w.find(".badge").text()).toBe("You are in control");
	});

	it("says nothing with a dash and shows no technical word", async () => {
		api.getComputer.mockResolvedValue(info({ control: "person" }));
		const w = await mountSection();
		expect(w.text()).not.toMatch(/[–—]|lease|pool|token|vnc/i);
	});
});

describe("the picture and the viewer window", () => {
	it("the picture is a keyboard reachable button that opens the viewer", async () => {
		const w = await mountSection();
		const b = w.find("button[data-preview]");
		expect(b.attributes("aria-label")).toBe("Open the computer");
		expect(w.find(".viewer").exists()).toBe(false);
		await b.trigger("click");
		expect(w.find(".viewer").exists()).toBe(true);
		expect(w.find(".viewer").attributes("data-control")).toBe("agent");
	});

	it("passes who is in control to the viewer", async () => {
		api.getComputer.mockResolvedValue(info({ control: "person" }));
		const w = await mountSection();
		await w.find("button[data-preview]").trigger("click");
		expect(w.find(".viewer").attributes("data-control")).toBe("person");
	});

	it("shows a neutral placeholder while there is no picture", async () => {
		api.getPreview.mockRejectedValue({ messages: ["The computer is closed."] });
		const w = await mountSection();
		expect(w.find("[data-preview] img").exists()).toBe(false);
		expect(w.find("[data-placeholder]").exists()).toBe(true);
	});

	it("says the picture is hidden while a password is on the page, and not otherwise", async () => {
		api.getPreview.mockResolvedValue({
			image: "data:image/png;base64,AAA",
			at: 1,
			masked: true,
		});
		let w = await mountSection();
		expect(w.find("[data-masked]").text()).toBe("Hidden while a password is on the page.");
		expect(w.find("[data-preview] img").exists()).toBe(true);
		api.getPreview.mockResolvedValue({
			image: "data:image/png;base64,AAA",
			at: 1,
			masked: false,
		});
		w = await mountSection();
		expect(w.find("[data-masked]").exists()).toBe(false);
	});

	it("Recent activity opens the list", async () => {
		api.listComputerActivity.mockResolvedValue([
			{ at: "2026-11-30 10:00:00", kind: "shell", target: "ls", ok: true },
		]);
		const w = await mountSection();
		await btn(w, "Recent activity").trigger("click");
		await flushPromises();
		expect(api.listComputerActivity).toHaveBeenCalledWith("UA-1", 20);
		expect(w.find("[data-activity-row]").text()).toContain("Ran a command");
	});
});

describe("actions", () => {
	it("Close asks first, then closes", async () => {
		api.getComputer.mockResolvedValueOnce(info()).mockResolvedValue(info({ state: "closed" }));
		api.closeComputer.mockResolvedValue(info({ state: "closed" }));
		const w = await mountSection();
		await btn(w, "Close").trigger("click");
		expect(w.find(".dialog").text()).toContain("Close the computer?");
		expect(w.find(".dialog").text()).toContain(
			"Everything on it is cleared. Files you did not save are lost."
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

	it("shows the backend's sentence inline when Close fails", async () => {
		api.closeComputer.mockRejectedValue({ messages: ["The computer is in use right now."] });
		const w = await mountSection();
		await btn(w, "Close").trigger("click");
		await w.find(".dialog [data-confirm]").trigger("click");
		await flushPromises();
		expect(w.find(".err").text()).toContain("The computer is in use right now.");
	});
});

describe("the picture and the close", () => {
	it("stops the picture timer before it sends the close", async () => {
		const w = await mountSection();
		const order = [];
		api.getPreview.mockImplementation(async () => {
			order.push("picture");
			return { image: "data:image/png;base64,AAA", at: 1 };
		});
		api.closeComputer.mockImplementation(async () => {
			order.push("close");
			// a picture tick that would have fired while the close is out
			await vi.advanceTimersByTimeAsync(9000);
			return info({ state: "closed" });
		});
		api.getComputer.mockResolvedValue(info({ state: "closed" }));
		await btn(w, "Close").trigger("click");
		await w.find(".dialog [data-confirm]").trigger("click");
		await flushPromises();
		expect(order).toEqual(["close"]);
	});

	it("a picture answer that says closed stops the pictures and reads the card", async () => {
		const w = await mountSection();
		api.getPreview.mockResolvedValue({ image: null, at: null, closed: true });
		api.getComputer.mockResolvedValue(info({ state: "closed" }));
		api.getComputer.mockClear();
		api.getPreview.mockClear();
		await vi.advanceTimersByTimeAsync(3000);
		expect(api.getPreview).toHaveBeenCalledTimes(1);
		expect(api.getComputer).toHaveBeenCalledTimes(1);
		await vi.advanceTimersByTimeAsync(9000);
		// no more pictures; the state is still read so a reopen is seen
		expect(api.getPreview).toHaveBeenCalledTimes(1);
		w.unmount();
		mounted.splice(mounted.indexOf(w), 1);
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

	it("keeps reading the state while closed, and asks for no picture", async () => {
		// the agent opens the computer from the chat: the card must notice by itself
		api.getComputer.mockResolvedValue(info({ state: "closed" }));
		await mountSection();
		await vi.advanceTimersByTimeAsync(20000);
		expect(api.getComputer).toHaveBeenCalledTimes(5);
		expect(api.getPreview).not.toHaveBeenCalled();
	});

	it("shows the desktop as soon as the agent opens the computer", async () => {
		api.getComputer.mockResolvedValue(info({ state: "closed" }));
		const w = await mountSection();
		expect(w.find("img").exists()).toBe(false);
		api.getComputer.mockResolvedValue(info({ state: "ready" }));
		await vi.advanceTimersByTimeAsync(5000);
		await flushPromises();
		expect(api.getPreview).toHaveBeenCalled();
		expect(w.text()).toContain("Agent is working");
	});

	it("does not read at all when this agent has no computer", async () => {
		api.getComputer.mockResolvedValue(info({ state: "off", enabled: false }));
		await mountSection();
		await vi.advanceTimersByTimeAsync(20000);
		expect(api.getComputer).toHaveBeenCalledTimes(1);
	});

	it("reads the picture now, then every 3 s, and stops on unmount", async () => {
		const w = await mountSection();
		expect(api.getPreview).toHaveBeenCalledTimes(1);
		await vi.advanceTimersByTimeAsync(3000);
		expect(api.getPreview).toHaveBeenCalledTimes(2);
		await vi.advanceTimersByTimeAsync(3000);
		expect(api.getPreview).toHaveBeenCalledTimes(3);
		w.unmount();
		await vi.advanceTimersByTimeAsync(20000);
		expect(api.getPreview).toHaveBeenCalledTimes(3);
	});

	it("keeps the last picture while the next one fails or loads", async () => {
		const w = await mountSection();
		expect(w.find("[data-preview] img").attributes("src")).toContain("AAA");
		api.getPreview.mockRejectedValue({ messages: ["Try again."] });
		await vi.advanceTimersByTimeAsync(3000);
		expect(w.find("[data-preview] img").attributes("src")).toContain("AAA");
		api.getPreview.mockResolvedValue({ image: "data:image/png;base64,BBB", at: 2 });
		await vi.advanceTimersByTimeAsync(3000);
		expect(w.find("[data-preview] img").attributes("src")).toContain("BBB");
	});

	it("takes no picture while the computer is closed", async () => {
		api.getComputer.mockResolvedValue(info({ state: "closed" }));
		await mountSection();
		await vi.advanceTimersByTimeAsync(10000);
		expect(api.getPreview).not.toHaveBeenCalled();
	});

	it("does not stack picture reads while one is still loading", async () => {
		let release;
		api.getPreview.mockReturnValue(new Promise((r) => (release = r)));
		await mountSection();
		await vi.advanceTimersByTimeAsync(9000);
		expect(api.getPreview).toHaveBeenCalledTimes(1);
		release({ image: "x", at: 1 });
	});

	it("stops while the tab is hidden and reads again when it returns", async () => {
		await mountSection();
		const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
		document.dispatchEvent(new Event("visibilitychange"));
		await vi.advanceTimersByTimeAsync(20000);
		expect(api.getComputer).toHaveBeenCalledTimes(1);
		expect(api.getPreview).toHaveBeenCalledTimes(1);
		hidden.mockReturnValue(false);
		document.dispatchEvent(new Event("visibilitychange"));
		await flushPromises();
		expect(api.getComputer).toHaveBeenCalledTimes(2);
		await vi.advanceTimersByTimeAsync(5000);
		expect(api.getComputer).toHaveBeenCalledTimes(3);
	});
});

describe("kept work folder (Amendments 30)", () => {
	it("shows the Library row only when the site keeps work, also while closed, and no Kept files button", async () => {
		let w = await mountSection();
		expect(w.find("[data-library-row]").exists()).toBe(false);
		expect(w.find("[data-kept-toggle]").exists()).toBe(false);
		api.getComputer.mockResolvedValue(info({ state: "closed", keeps_work: true }));
		api.listSavedFiles.mockResolvedValue({ files: [{ name: "k1" }], count: 3 });
		w = await mountSection();
		expect(api.listSavedFiles).toHaveBeenCalledWith("UA-1");
		expect(w.find("[data-library-row]").text()).toContain("Saves its work to the Library");
		expect(w.find("[data-library-count]").text()).toBe("3 files");
		expect(w.find("[data-kept-toggle]").exists()).toBe(false);
		expect(w.find("[data-saved]").exists()).toBe(false);
	});

	it("clicking the Library row asks the panel to switch to the Library tab", async () => {
		api.getComputer.mockResolvedValue(info({ keeps_work: true }));
		api.listSavedFiles.mockResolvedValue({ files: [], count: 0 });
		const w = await mountSection();
		await w.find("[data-library-row]").trigger("click");
		expect(w.emitted("open-library")).toHaveLength(1);
	});

	it("the close confirm says the work folder is kept", async () => {
		api.getComputer.mockResolvedValue(info({ keeps_work: true }));
		const w = await mountSection();
		const dialog = w
			.findAllComponents({ name: "AgentConfirmDialog" })
			.find((d) => d.props("title") === "Close the computer?");
		expect(dialog.props("message")).toContain("kept for next time");
	});
});
