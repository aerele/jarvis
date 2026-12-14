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
		attachTo: document.body, // an iframe has a contentWindow only inside the document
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
	api.watchComputer.mockResolvedValue({
		view_url: "https://computer.h1.test/view/w1/",
		control: "agent",
	});
	api.takeControl.mockResolvedValue({
		view_url: "https://computer.h1.test/view/c1/",
		control: "person",
	});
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
		expect(f.attributes("src")).toBe("https://computer.h1.test/view/w1/");
		expect(f.attributes("sandbox")).toBe("allow-scripts allow-same-origin");
		expect(f.attributes("referrerpolicy")).toBe("no-referrer");
		expect(w.find("[data-mode-line]").text()).toBe("You are watching. The agent is working.");
		expect(btn(w, "Take control").exists()).toBe(true);
		expect(btn(w, "Close the computer").exists()).toBe(true);
	});

	it("opens in control mode when the person already holds control", async () => {
		const w = await open({ control: "person" });
		expect(api.takeControl).toHaveBeenCalledWith("UA-1");
		expect(w.find("iframe").attributes("src")).toBe("https://computer.h1.test/view/c1/");
		expect(btn(w, "Hand back").exists()).toBe(true);
	});
});

describe("control", () => {
	it("Take control swaps the frame to the interactive link, Hand back swaps a fresh view link", async () => {
		const w = await open();
		await btn(w, "Take control").trigger("click");
		await flushPromises();
		expect(api.takeControl).toHaveBeenCalledWith("UA-1");
		expect(w.find("iframe").attributes("src")).toBe("https://computer.h1.test/view/c1/");
		expect(w.find("[data-mode-line]").text()).toBe("You are in control. The agent waits.");
		expect(btn(w, "Take control").exists()).toBe(false);

		api.watchComputer.mockResolvedValue({
			view_url: "https://computer.h1.test/view/w2/",
			control: "agent",
		});
		await btn(w, "Hand back").trigger("click");
		await flushPromises();
		expect(api.handBack).toHaveBeenCalledWith("UA-1");
		expect(w.find("iframe").attributes("src")).toBe("https://computer.h1.test/view/w2/");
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
		expect(toast).toHaveBeenCalledWith(
			"Could not hand back. Click Hand back on the Computer card."
		);
		expect(w.emitted("update:modelValue").at(-1)).toEqual([false]);
	});
});

describe("control taken back by the agent", () => {
	it("falls back to watch mode and says so", async () => {
		const w = await open({ control: "person" });
		expect(btn(w, "Hand back").exists()).toBe(true);
		api.getComputer.mockResolvedValue(ready("agent"));
		api.watchComputer.mockResolvedValue({
			view_url: "https://computer.h1.test/view/w7/",
			control: "agent",
		});
		await vi.advanceTimersByTimeAsync(5000);
		expect(w.find("[data-notice]").text()).toBe("Control went back to the agent.");
		expect(w.find("iframe").attributes("src")).toBe("https://computer.h1.test/view/w7/");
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
		release({ view_url: "https://computer.h1.test/view/late/", control: "person" });
		await flushPromises();
		expect(api.handBack).toHaveBeenCalledTimes(1);
		expect(w.find("iframe").exists()).toBe(false);
	});
});

describe("links and a closed computer", () => {
	it("asks again once when the link request says it expired", async () => {
		api.watchComputer
			.mockRejectedValueOnce({ messages: ["This link expired."] })
			.mockResolvedValue({
				view_url: "https://computer.h1.test/view/w9/",
				control: "agent",
			});
		const w = await open();
		expect(api.watchComputer).toHaveBeenCalledTimes(2);
		expect(w.find("iframe").attributes("src")).toBe("https://computer.h1.test/view/w9/");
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

describe("the screen reconnects by itself", () => {
	const HOST = "https://computer.h1.test";
	const hostLink = (n) => ({ view_url: `${HOST}/view/t${n}/`, control: "agent" });
	// the viewer page's own message: from the iframe window, from the host origin
	const closedMsg = (w, extra = {}) => {
		const win = w.find("iframe").element.contentWindow;
		window.dispatchEvent(
			new MessageEvent("message", {
				data: { type: "jarvis-computer-view", state: "closed" },
				origin: HOST,
				source: win,
				...extra,
			})
		);
	};
	const src = (w) => w.find("iframe").attributes("src");
	const openMsg = (w) => closedMsg(w, { data: { type: "jarvis-computer-view", state: "open" } });

	beforeEach(() => {
		api.watchComputer.mockResolvedValueOnce(hostLink(0));
	});

	it("swaps in a new link after the wait; a message that comes while the wait runs adds no second request", async () => {
		// catches: a dropped socket leaving a dead picture, or two requests for one drop
		const w = await open();
		api.watchComputer.mockResolvedValue(hostLink(1));
		closedMsg(w);
		closedMsg(w);
		await vi.advanceTimersByTimeAsync(999);
		expect(api.watchComputer).toHaveBeenCalledTimes(1);
		await vi.advanceTimersByTimeAsync(1);
		await flushPromises();
		expect(api.watchComputer).toHaveBeenCalledTimes(2);
		expect(src(w)).toBe(`${HOST}/view/t1/`);
	});

	it("asks in control mode when the person is in control", async () => {
		// catches: a drop while in control quietly turning the person into a watcher
		api.takeControl.mockReset();
		api.takeControl.mockResolvedValueOnce({ view_url: `${HOST}/view/c0/`, control: "person" });
		const w = await open({ control: "person" });
		api.takeControl.mockResolvedValue({ view_url: `${HOST}/view/c1/`, control: "person" });
		closedMsg(w);
		await vi.advanceTimersByTimeAsync(1000);
		await flushPromises();
		expect(api.takeControl).toHaveBeenCalledTimes(2);
		expect(api.watchComputer).not.toHaveBeenCalled();
		expect(src(w)).toBe(`${HOST}/view/c1/`);
	});

	it("waits 1, 2, 4, 8, 8 seconds, then shows the sentence and Retry", async () => {
		// catches: wrong waits, a sixth try, or an endless loop with no word to the person
		const w = await open();
		let n = 0;
		api.watchComputer.mockImplementation(async () => hostLink(++n));
		for (const wait of [1000, 2000, 4000, 8000, 8000]) {
			const before = api.watchComputer.mock.calls.length;
			closedMsg(w);
			await vi.advanceTimersByTimeAsync(wait - 1);
			expect(api.watchComputer.mock.calls.length).toBe(before);
			await vi.advanceTimersByTimeAsync(1);
			await flushPromises();
			expect(api.watchComputer.mock.calls.length).toBe(before + 1);
		}
		expect(w.find("[data-stopped]").exists()).toBe(false);
		closedMsg(w);
		await vi.advanceTimersByTimeAsync(60000);
		expect(api.watchComputer).toHaveBeenCalledTimes(6);
		expect(w.find("[data-stopped]").text()).toContain("The screen stopped. Open it again.");
		expect(btn(w, "Retry").exists()).toBe(true);
	});

	it("Retry starts again from the first wait", async () => {
		// catches: a Retry button that does nothing or stays stuck at the last wait
		const w = await open();
		api.watchComputer.mockRejectedValue({ messages: ["Server error"] });
		closedMsg(w);
		await vi.advanceTimersByTimeAsync(30000);
		await flushPromises();
		expect(w.find("[data-stopped]").exists()).toBe(true);
		api.watchComputer.mockReset();
		api.watchComputer.mockResolvedValue(hostLink(9));
		await btn(w, "Retry").trigger("click");
		await vi.advanceTimersByTimeAsync(1000);
		await flushPromises();
		expect(src(w)).toBe(`${HOST}/view/t9/`);
		expect(w.find("[data-stopped]").exists()).toBe(false);
	});

	it("a screen that stays connected resets the count, so later drops start at 1 second", async () => {
		// catches: tries piling up over a long session until one drop gives up at once
		const w = await open();
		let n = 0;
		api.watchComputer.mockImplementation(async () => hostLink(++n));
		for (let i = 0; i < 3; i++) {
			closedMsg(w);
			await vi.advanceTimersByTimeAsync(8000);
			await flushPromises();
			await w.find("iframe").trigger("load");
			openMsg(w);
			await vi.advanceTimersByTimeAsync(10000);
		}
		const before = api.watchComputer.mock.calls.length;
		closedMsg(w);
		await vi.advanceTimersByTimeAsync(1000);
		await flushPromises();
		expect(api.watchComputer.mock.calls.length).toBe(before + 1);
	});

	it("a socket that opens and drops at once does not reset the count", async () => {
		// catches: a flapping connection asking for new links for ever
		const w = await open();
		let n = 0;
		api.watchComputer.mockImplementation(async () => hostLink(++n));
		for (let i = 0; i < 5; i++) {
			openMsg(w);
			closedMsg(w);
			await vi.advanceTimersByTimeAsync(8000);
			await flushPromises();
		}
		openMsg(w);
		closedMsg(w);
		await vi.advanceTimersByTimeAsync(60000);
		expect(api.watchComputer).toHaveBeenCalledTimes(6);
		expect(w.find("[data-stopped]").exists()).toBe(true);
	});

	it("a loaded page that never says open is replaced after 8 seconds", async () => {
		// catches: a used or stale link leaving the host's error page in the frame for good
		const w = await open();
		api.watchComputer.mockResolvedValue(hostLink(1));
		await w.find("iframe").trigger("load");
		await vi.advanceTimersByTimeAsync(7999);
		expect(api.watchComputer).toHaveBeenCalledTimes(1);
		await vi.advanceTimersByTimeAsync(1);
		await flushPromises();
		expect(api.watchComputer).toHaveBeenCalledTimes(2);
		expect(src(w)).toBe(`${HOST}/view/t1/`);
	});

	it("an open message after the load keeps the link", async () => {
		// catches: a healthy screen torn down every 8 seconds
		const w = await open();
		await w.find("iframe").trigger("load");
		openMsg(w);
		await vi.advanceTimersByTimeAsync(30000);
		expect(api.watchComputer).toHaveBeenCalledTimes(1);
		expect(src(w)).toBe(`${HOST}/view/t0/`);
	});

	it("pages that never open use the same five tries, then the sentence", async () => {
		// catches: the load check asking for new links without end
		const w = await open();
		let n = 0;
		api.watchComputer.mockImplementation(async () => hostLink(++n));
		for (let i = 0; i < 5; i++) {
			await w.find("iframe").trigger("load");
			await vi.advanceTimersByTimeAsync(8000);
			await flushPromises();
		}
		expect(api.watchComputer).toHaveBeenCalledTimes(6);
		await w.find("iframe").trigger("load");
		await vi.advanceTimersByTimeAsync(8000);
		await flushPromises();
		expect(api.watchComputer).toHaveBeenCalledTimes(6);
		expect(w.find("[data-stopped]").text()).toContain("The screen stopped. Open it again.");
	});

	it("still reconnects after Take control and after Hand back", async () => {
		// catches: the message listener lost when the person takes or hands back control
		const w = await open();
		api.takeControl.mockResolvedValue({ view_url: `${HOST}/view/c1/`, control: "person" });
		await btn(w, "Take control").trigger("click");
		await flushPromises();
		api.takeControl.mockResolvedValue({ view_url: `${HOST}/view/c2/`, control: "person" });
		closedMsg(w);
		await vi.advanceTimersByTimeAsync(1000);
		await flushPromises();
		expect(api.takeControl).toHaveBeenCalledTimes(2);
		expect(src(w)).toBe(`${HOST}/view/c2/`);

		api.watchComputer.mockResolvedValue(hostLink(5));
		await btn(w, "Hand back").trigger("click");
		await flushPromises();
		expect(src(w)).toBe(`${HOST}/view/t5/`);
		api.watchComputer.mockResolvedValue(hostLink(6));
		closedMsg(w);
		await vi.advanceTimersByTimeAsync(1000);
		await flushPromises();
		expect(src(w)).toBe(`${HOST}/view/t6/`);
	});

	it("ignores another origin, another window and another message", async () => {
		// catches: any web page, or a script in another frame, forcing a new link (or keeping a
		// dead one by saying "open")
		const w = await open();
		closedMsg(w, { origin: "https://evil.example.com" });
		closedMsg(w, { source: window });
		closedMsg(w, { data: { type: "other", state: "closed" } });
		closedMsg(w, { data: { type: "jarvis-computer-view", state: "open" } }); // the real one: up
		await vi.advanceTimersByTimeAsync(20000);
		expect(api.watchComputer).toHaveBeenCalledTimes(1);
		// an "open" from another origin does not stop the load check
		await w.find("iframe").trigger("load");
		closedMsg(w, {
			origin: "https://evil.example.com",
			data: { type: "jarvis-computer-view", state: "open" },
		});
		api.watchComputer.mockResolvedValue(hostLink(2));
		await vi.advanceTimersByTimeAsync(8000);
		await flushPromises();
		expect(api.watchComputer).toHaveBeenCalledTimes(2);
		expect(src(w)).toBe(`${HOST}/view/t2/`);
	});

	it("closing the window cancels a pending retry and removes the listener", async () => {
		// catches: a link requested for a window nobody sees, or a listener left on the page
		const w = await open();
		const off = vi.spyOn(window, "removeEventListener");
		closedMsg(w);
		dialog(w).vm.$emit("update:modelValue", false);
		await flushPromises();
		await vi.advanceTimersByTimeAsync(20000);
		expect(api.watchComputer).toHaveBeenCalledTimes(1);
		expect(off.mock.calls.some((c) => c[0] === "message")).toBe(true);
	});

	it("a computer that was closed stops the retries and shows the closed state", async () => {
		// catches: five pointless tries against a computer that is gone
		const toast = vi.spyOn(stubs.toast, "error");
		const w = await open();
		api.watchComputer.mockRejectedValue({ messages: ["The computer is closed."] });
		closedMsg(w);
		await vi.advanceTimersByTimeAsync(1000);
		await flushPromises();
		await vi.advanceTimersByTimeAsync(30000);
		expect(api.watchComputer).toHaveBeenCalledTimes(2);
		expect(toast).toHaveBeenCalledWith("The computer was closed.");
		expect(w.emitted("update:modelValue").at(-1)).toEqual([false]);
	});

	it("no retry while the person is closing the box", async () => {
		// catches: a new link for a box the person just chose to close
		const w = await open();
		api.closeComputer.mockReturnValue(new Promise(() => {}));
		await btn(w, "Close the computer").trigger("click");
		await w.find("[data-close-confirm] [data-label='Close']").trigger("click");
		closedMsg(w);
		await vi.advanceTimersByTimeAsync(20000);
		expect(api.watchComputer).toHaveBeenCalledTimes(1);
	});
});
