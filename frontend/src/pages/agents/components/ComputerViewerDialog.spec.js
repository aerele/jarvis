import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import { stubs } from "./frappeUiStubs.js";

const api = vi.hoisted(() => ({
	watchComputer: vi.fn(),
	takeControl: vi.fn(),
	handBack: vi.fn(),
	closeComputer: vi.fn(),
	getComputer: vi.fn(),
	listComputerActivity: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import ComputerViewerDialog from "./ComputerViewerDialog.vue";

const agent = { name: "UA-1", agent_name: "Sales bot" };
const ready = (control = "agent") => ({ state: "ready", control });
const mounted = [];
const open = async (props = {}) => {
	const w = mount(ComputerViewerDialog, {
		props: { modelValue: true, agent, ...props },
	});
	mounted.push(w);
	await flushPromises();
	return w;
};
const btn = (w, label) => w.find(`[data-label='${label}']`);
const dialog = (w) => w.findComponent(stubs.Dialog);

beforeEach(() => {
	vi.useFakeTimers();
	Object.values(api).forEach((f) => f.mockReset());
	api.watchComputer.mockResolvedValue({ view_url: "/computer-view/view/w1/", control: "agent" });
	api.takeControl.mockResolvedValue({ view_url: "/computer-view/view/c1/", control: "person" });
	api.handBack.mockResolvedValue(ready());
	api.getComputer.mockResolvedValue(ready());
	api.listComputerActivity.mockResolvedValue([]);
});
afterEach(() => {
	mounted.splice(0).forEach((w) => w.unmount());
	vi.useRealTimers();
	vi.restoreAllMocks();
});

describe("watch mode", () => {
	it("opens in watch mode with a view-only link in a tight frame", async () => {
		const w = await open();
		expect(w.find("h2").text()).toBe("Sales bot's computer");
		expect(api.watchComputer).toHaveBeenCalledWith("UA-1");
		expect(api.takeControl).not.toHaveBeenCalled();
		const f = w.find("iframe");
		expect(f.attributes("src")).toBe("/computer-view/view/w1/");
		expect(f.attributes("sandbox")).toBe("allow-scripts allow-same-origin");
		expect(f.attributes("referrerpolicy")).toBe("no-referrer");
		expect(w.find("[data-mode-line]").text()).toBe("You are watching. The agent is working.");
		expect(btn(w, "Take control").exists()).toBe(true);
		expect(btn(w, "Close the computer").exists()).toBe(true);
	});

	it("opens in control mode when the person already holds control", async () => {
		const w = await open({ control: "person" });
		expect(api.takeControl).toHaveBeenCalledWith("UA-1");
		expect(w.find("iframe").attributes("src")).toBe("/computer-view/view/c1/");
		expect(btn(w, "Hand back").exists()).toBe(true);
	});
});

describe("control", () => {
	it("Take control swaps the frame to the interactive link, Hand back swaps a fresh view link", async () => {
		const w = await open();
		await btn(w, "Take control").trigger("click");
		await flushPromises();
		expect(api.takeControl).toHaveBeenCalledWith("UA-1");
		expect(w.find("iframe").attributes("src")).toBe("/computer-view/view/c1/");
		expect(w.find("[data-mode-line]").text()).toBe("You are in control. The agent waits.");
		expect(btn(w, "Take control").exists()).toBe(false);

		api.watchComputer.mockResolvedValue({
			view_url: "/computer-view/view/w2/",
			control: "agent",
		});
		await btn(w, "Hand back").trigger("click");
		await flushPromises();
		expect(api.handBack).toHaveBeenCalledWith("UA-1");
		expect(w.find("iframe").attributes("src")).toBe("/computer-view/view/w2/");
		expect(w.find("[data-mode-line]").text()).toBe("You are watching. The agent is working.");
		expect(btn(w, "Take control").exists()).toBe(true);
	});

	it("shows the backend's sentence when Take control fails", async () => {
		api.takeControl.mockRejectedValue({ messages: ["The agent is using it right now."] });
		const w = await open();
		await btn(w, "Take control").trigger("click");
		await flushPromises();
		expect(w.find(".err").text()).toContain("The agent is using it right now.");
		expect(w.find("[data-mode-line]").text()).toContain("You are watching.");
	});
});

describe("closing the window", () => {
	it("while watching only closes the window", async () => {
		const toast = vi.spyOn(stubs.toast, "success");
		const w = await open();
		dialog(w).vm.$emit("update:modelValue", false);
		await flushPromises();
		expect(api.handBack).not.toHaveBeenCalled();
		expect(api.closeComputer).not.toHaveBeenCalled();
		expect(toast).not.toHaveBeenCalled();
		expect(w.emitted("update:modelValue").at(-1)).toEqual([false]);
	});

	it("while in control hands back first and says so once", async () => {
		const toast = vi.spyOn(stubs.toast, "success");
		const w = await open({ control: "person" });
		dialog(w).vm.$emit("update:modelValue", false);
		await flushPromises();
		expect(api.handBack).toHaveBeenCalledWith("UA-1");
		expect(toast).toHaveBeenCalledTimes(1);
		expect(toast.mock.calls[0][0]).toBe("Handed back. The agent carries on.");
		expect(w.emitted("update:modelValue").at(-1)).toEqual([false]);
		expect(api.closeComputer).not.toHaveBeenCalled();
	});

	it("Close the computer asks first, then closes it and the window", async () => {
		const w = await open();
		await btn(w, "Close the computer").trigger("click");
		expect(w.find("[data-close-confirm]").text()).toContain(
			"Everything on it is cleared. Files you did not save are lost."
		);
		expect(api.closeComputer).not.toHaveBeenCalled();
		api.closeComputer.mockResolvedValue({ state: "closed" });
		await w.find("[data-close-confirm] [data-label='Close']").trigger("click");
		await flushPromises();
		expect(api.closeComputer).toHaveBeenCalledWith("UA-1");
		expect(w.emitted("update:modelValue").at(-1)).toEqual([false]);
	});
});

describe("one hand back per close", () => {
	it("the X asking twice sends exactly one call and one toast", async () => {
		const toast = vi.spyOn(stubs.toast, "success");
		let release;
		api.handBack.mockReturnValue(new Promise((r) => (release = r)));
		const w = await open({ control: "person" });
		dialog(w).vm.$emit("update:modelValue", false);
		dialog(w).vm.$emit("update:modelValue", false);
		release(ready());
		await flushPromises();
		expect(api.handBack).toHaveBeenCalledTimes(1);
		expect(toast).toHaveBeenCalledTimes(1);
	});

	it("the window leaving while the first hand back is out sends no second call", async () => {
		api.handBack.mockReturnValue(new Promise(() => {}));
		const w = await open({ control: "person" });
		dialog(w).vm.$emit("update:modelValue", false);
		w.unmount();
		mounted.splice(mounted.indexOf(w), 1);
		expect(api.handBack).toHaveBeenCalledTimes(1);
	});

	it("a failed hand back is shown, not hidden, and the window still closes", async () => {
		const toast = vi.spyOn(stubs.toast, "error");
		api.handBack.mockRejectedValue({ messages: ["Server error"] });
		const w = await open({ control: "person" });
		dialog(w).vm.$emit("update:modelValue", false);
		await flushPromises();
		expect(toast).toHaveBeenCalledWith("Could not hand back. Click Hand back on the Computer card.");
		expect(w.emitted("update:modelValue").at(-1)).toEqual([false]);
	});
});

describe("control taken back by the agent", () => {
	it("falls back to watch mode and says so", async () => {
		const w = await open({ control: "person" });
		expect(btn(w, "Hand back").exists()).toBe(true);
		api.getComputer.mockResolvedValue(ready("agent"));
		api.watchComputer.mockResolvedValue({ view_url: "/computer-view/view/w7/", control: "agent" });
		await vi.advanceTimersByTimeAsync(5000);
		expect(w.find("[data-notice]").text()).toBe("Control went back to the agent.");
		expect(w.find("iframe").attributes("src")).toBe("/computer-view/view/w7/");
		expect(btn(w, "Take control").exists()).toBe(true);
		expect(w.find("[data-mode-line]").text()).toBe("You are watching. The agent is working.");
		expect(api.handBack).not.toHaveBeenCalled();
	});
});

describe("a request still out when the window closes", () => {
	it("Take control landing after the window closed is handed straight back", async () => {
		let release;
		api.takeControl.mockReturnValue(new Promise((r) => (release = r)));
		const w = await open();
		await btn(w, "Take control").trigger("click");
		dialog(w).vm.$emit("update:modelValue", false);
		await flushPromises();
		expect(api.handBack).not.toHaveBeenCalled();
		release({ view_url: "/computer-view/view/late/", control: "person" });
		await flushPromises();
		expect(api.handBack).toHaveBeenCalledTimes(1);
		expect(w.find("iframe").exists()).toBe(false);
	});
});

describe("links and a closed computer", () => {
	it("asks again once when the link request says it expired", async () => {
		api.watchComputer
			.mockRejectedValueOnce({ messages: ["This link expired."] })
			.mockResolvedValue({ view_url: "/computer-view/view/w9/", control: "agent" });
		const w = await open();
		expect(api.watchComputer).toHaveBeenCalledTimes(2);
		expect(w.find("iframe").attributes("src")).toBe("/computer-view/view/w9/");
	});

	it("asks again once when the frame loads an expired page, then shows a sentence", async () => {
		const w = await open();
		const expiredPage = () =>
			Object.defineProperty(w.find("iframe").element, "contentDocument", {
				configurable: true,
				value: { title: "Link expired", body: { innerText: "This link has expired." } },
			});
		api.watchComputer.mockResolvedValue({
			view_url: "/computer-view/view/w2/",
			control: "agent",
		});
		expiredPage();
		await w.find("iframe").trigger("load");
		await flushPromises();
		expect(api.watchComputer).toHaveBeenCalledTimes(2);
		expect(w.find("iframe").attributes("src")).toBe("/computer-view/view/w2/");
		expiredPage();
		await w.find("iframe").trigger("load");
		await flushPromises();
		expect(api.watchComputer).toHaveBeenCalledTimes(2);
		expect(w.find(".err").text()).toContain("The link expired.");
	});

	it("reads the pool's short error page for a bad link", async () => {
		const w = await open();
		Object.defineProperty(w.find("iframe").element, "contentDocument", {
			configurable: true,
			value: {
				title: "",
				getElementById: () => null,
				body: {
					innerText:
						'{"ok":false,"error":"unknown_view_token","message":"this view link is not valid"}',
				},
			},
		});
		api.watchComputer.mockResolvedValue({
			view_url: "/computer-view/view/w3/",
			control: "agent",
		});
		await w.find("iframe").trigger("load");
		await flushPromises();
		expect(w.find("iframe").attributes("src")).toBe("/computer-view/view/w3/");
	});

	it("a live viewer page is left alone", async () => {
		const w = await open();
		Object.defineProperty(w.find("iframe").element, "contentDocument", {
			configurable: true,
			value: {
				title: "Remote computer",
				getElementById: (id) => (id === "screen" ? {} : null),
				body: { innerText: "Connecting... expired" },
			},
		});
		await w.find("iframe").trigger("load");
		await flushPromises();
		expect(api.watchComputer).toHaveBeenCalledTimes(1);
	});

	it("says the computer was closed and closes the window", async () => {
		const toast = vi.spyOn(stubs.toast, "error");
		const w = await open();
		api.getComputer.mockResolvedValue({ state: "closed", control: "agent" });
		await vi.advanceTimersByTimeAsync(5000);
		expect(toast).toHaveBeenCalledWith("The computer was closed.");
		expect(w.emitted("update:modelValue").at(-1)).toEqual([false]);
		expect(api.handBack).not.toHaveBeenCalled();
	});

	it("stops reading the card once the window is closed", async () => {
		const w = await open();
		dialog(w).vm.$emit("update:modelValue", false);
		await flushPromises();
		api.getComputer.mockClear();
		await vi.advanceTimersByTimeAsync(20000);
		expect(api.getComputer).not.toHaveBeenCalled();
	});
});

describe("recent activity", () => {
	it("opens a list from the soft link", async () => {
		api.listComputerActivity.mockResolvedValue([
			{ at: "2026-11-30 10:00:00", kind: "browse", target: "en.wikipedia.org", ok: true },
		]);
		const w = await open();
		await btn(w, "Recent activity").trigger("click");
		await flushPromises();
		expect(w.find("[data-activity-row]").text()).toContain("Opened a page · en.wikipedia.org");
	});
});
