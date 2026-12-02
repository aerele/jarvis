// The right panel must not flicker: a background read that brings the same answer changes no
// node, and a changed answer changes only what changed. Found live on 2026-12-01: every 30 s
// tick set a loading flag, so an empty list swapped "No runs yet." for "Loading…" and back.
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	listAgentRuns: vi.fn(),
	getRun: vi.fn(),
	listRoutines: vi.fn(),
	getComputer: vi.fn(),
	getPreview: vi.fn(),
	listComputerActivity: vi.fn(),
	closeComputer: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);
vi.mock("./RoutineRunDrawer.vue", () => ({ default: { template: "<div />" } }));
vi.mock("./ComputerViewerDialog.vue", () => ({ default: { template: "<div />" } }));

import AgentRunsSection from "./AgentRunsSection.vue";
import AgentRoutinesSection from "./AgentRoutinesSection.vue";
import AgentComputerSection from "./AgentComputerSection.vue";

const agent = {
	name: "UA-1",
	agent_name: "Sales bot",
	is_owner: true,
	computer: true,
	computer_available: true,
};
const Host = {
	components: { AgentRunsSection, AgentRoutinesSection, AgentComputerSection },
	props: ["agent", "tick"],
	template: `<div id="root"><AgentRunsSection :agent="agent" :tick="tick"><template #default="{ hasRuns, openRuns }">
		<AgentRoutinesSection :agent="agent" :tick="tick" :has-runs="hasRuns" @view-runs="openRuns" /><AgentComputerSection :agent="agent" />
	</template></AgentRunsSection></div>`,
};
const run = (name, status = "completed") => ({
	name,
	routine_title: `R ${name}`,
	status,
	started_at: "2026-11-27 09:00:00",
});

// Watch every added or removed node, attribute and text change under the panel root.
function watchDom(el) {
	const log = [];
	const mo = new MutationObserver((l) => l.forEach((r) => log.push(r)));
	mo.observe(el, { subtree: true, childList: true, attributes: true, characterData: true });
	return {
		log,
		stop: () => mo.disconnect(),
		flush: () => mo.takeRecords().forEach((r) => log.push(r)),
	};
}

let w;
async function setup(computer) {
	api.getComputer.mockImplementation(async () => ({ ...computer }));
	w = mount(Host, { props: { agent, tick: 0 }, attachTo: document.body });
	await flushPromises();
}
beforeEach(() => {
	vi.useFakeTimers();
	Object.values(api).forEach((f) => f.mockReset());
	api.listComputerActivity.mockResolvedValue([]);
	api.getPreview.mockImplementation(async () => ({ image: "data:image/png;base64,AAA", at: 1 }));
});
afterEach(() => {
	w?.unmount();
	vi.useRealTimers();
});

describe("the panel columns on background refreshes", () => {
	it.each([
		["empty lists", [], []],
		[
			"filled lists",
			[run("a"), run("b", "waiting_approval")],
			[
				{
					name: "r1",
					title: "Daily",
					enabled: 1,
					is_owner: true,
					trigger: { type: "manual" },
					steps: [],
				},
			],
		],
	])("N refreshes with the same data change no node (%s)", async (_n, runs, routines) => {
		api.listAgentRuns.mockImplementation(async () => JSON.parse(JSON.stringify(runs)));
		api.listRoutines.mockImplementation(async () => JSON.parse(JSON.stringify(routines)));
		await setup({ state: "closed", control: "agent" });
		const dom = watchDom(w.element);
		for (let i = 1; i <= 5; i++) {
			await w.setProps({ tick: i });
			await vi.advanceTimersByTimeAsync(5000);
			await flushPromises();
		}
		dom.flush();
		expect(api.listAgentRuns.mock.calls.length).toBeGreaterThan(5);
		expect(api.getComputer.mock.calls.length).toBeGreaterThan(5);
		expect(dom.log).toEqual([]);
	});

	it("never shows Loading after the first read, empty or not", async () => {
		api.listAgentRuns.mockResolvedValue([]);
		api.listRoutines.mockResolvedValue([]);
		await setup({ state: "off" });
		const seen = [];
		const dom = watchDom(w.element);
		await w.setProps({ tick: 1 });
		seen.push(w.text());
		await flushPromises();
		dom.flush();
		expect(seen[0]).not.toContain("Loading");
		expect(dom.log).toEqual([]);
	});

	it("a changed run list changes only the changed row text", async () => {
		let runs = [run("a", "waiting_approval")];
		api.listAgentRuns.mockImplementation(async () => JSON.parse(JSON.stringify(runs)));
		api.listRoutines.mockResolvedValue([]);
		await setup({ state: "closed", control: "agent" });
		const first = w.find("[data-section=needs-you] [data-run=a]").element;
		const dom = watchDom(w.element);
		runs = [{ ...run("a", "waiting_approval"), routine_title: "Renamed" }];
		await w.setProps({ tick: 1 });
		await flushPromises();
		dom.flush();
		// Vue sets text through the element: every record sits on the one changed title
		expect(dom.log.length).toBeGreaterThan(0);
		expect(
			dom.log.every(
				(r) =>
					r.target.textContent === "Renamed" ||
					r.target.parentElement?.textContent.trim() === "Renamed"
			)
		).toBe(true);
		expect(w.find("[data-section=needs-you] [data-run=a]").element).toBe(first);
	});

	it("an open computer keeps the same picture element across ticks with new data", async () => {
		api.listAgentRuns.mockResolvedValue([]);
		api.listRoutines.mockResolvedValue([]);
		let n = 0;
		api.getPreview.mockImplementation(async () => ({
			image: `data:image/png;base64,F${++n}`,
			at: n,
		}));
		await setup({
			state: "ready",
			control: "agent",
			url: "https://x.test",
			title: "X",
			can_watch: true,
		});
		const img = w.find("[data-preview] img").element;
		const shell = w.find("[data-preview]").element;
		const dom = watchDom(w.element);
		for (let i = 0; i < 4; i++) {
			await vi.advanceTimersByTimeAsync(3000);
			await flushPromises();
		}
		dom.flush();
		expect(w.find("[data-preview] img").element).toBe(img);
		expect(w.find("[data-preview]").element).toBe(shell);
		expect(dom.log.every((r) => r.type === "attributes" && r.attributeName === "src")).toBe(
			true
		);
		expect(dom.log.some((r) => r.removedNodes.length || r.addedNodes.length)).toBe(false);
		expect(img.getAttribute("src")).toContain("base64,F");
	});

	it("a changed page title changes one text node of the open card", async () => {
		api.listAgentRuns.mockResolvedValue([]);
		api.listRoutines.mockResolvedValue([]);
		let title = "A";
		await setup({ state: "ready", control: "agent", url: "u", title: "A", can_watch: true });
		api.getComputer.mockImplementation(async () => ({
			state: "ready",
			control: "agent",
			url: "u",
			title,
			can_watch: true,
		}));
		const dom = watchDom(w.element);
		title = "B";
		await vi.advanceTimersByTimeAsync(5000);
		await flushPromises();
		dom.flush();
		const page = w.find("[data-page]").element;
		expect(dom.log.length).toBeGreaterThan(0);
		expect(dom.log.every((r) => r.target === page)).toBe(true);
		expect(w.find("[data-page]").text()).toBe("B");
	});
});
