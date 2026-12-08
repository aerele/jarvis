import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/**
 * jarvis#887 / builder blank-canvas regressions. Two guarantees:
 *
 *  1. Overlapping rebuilds are ordered by a generation counter, so a SLOWER
 *     earlier rebuild that resolves last cannot re-navigate the iframe to a
 *     stale document (the intermittent blank canvas).
 *  2. The spinner spans the DATA phase for live dashboards - `loading` stays
 *     true past the iframe's DOM-parse `ready` until the first data batch
 *     resolves; static dashboards (no declared sources) clear on `ready`.
 */

// echarts load is the async boundary rebuild() races on. Default: resolve
// immediately. Guard test flips to "manual" to hold each call open and resolve
// them out of order.
const echartsGate = vi.hoisted(() => {
	const state = { mode: "auto", queue: [] };
	return {
		state,
		setManual: () => (state.mode = "manual"),
		load: vi.fn(() =>
			state.mode === "manual"
				? new Promise((resolve) => state.queue.push(resolve))
				: Promise.resolve("")
		),
	};
});
vi.mock("@/lib/dashboardEcharts", () => ({ loadEchartsSource: echartsGate.load }));

// buildSrcdoc → a marker carrying the html it was built from, so a test can read
// the iframe's srcdoc and know which rebuild won; spied so a test can count how
// many rebuilds actually re-navigated the frame. parseSourcesBlock → "live" iff
// the html opts in with the word "sources".
const srcdoc = vi.hoisted(() => ({ build: vi.fn((html) => "DOC:" + html) }));
vi.mock("@/lib/dashboardSrcdoc", async () => {
	const actual = await vi.importActual("@/lib/dashboardSrcdoc");
	return {
		buildSrcdoc: srcdoc.build,
		// real parsing when the html carries a real block; the word "sources" is
		// the cheap "live" marker the older tests use
		parseSourcesBlock: (html) =>
			String(html || "").includes('id="jarvis-sources"')
				? actual.parseSourcesBlock(html)
				: String(html || "").includes("sources")
				? [{ source_name: "s1", tool: "query", spec: {} }]
				: [],
		parseFiltersBlock: actual.parseFiltersBlock,
		FILTERS_BLOCK_RE: actual.FILTERS_BLOCK_RE,
	};
});

vi.mock("@/lib/dashboardThemes", () => ({
	THEMES: { jarvis: {} },
	DEFAULT_THEME: "jarvis",
	themeKey: () => "jarvis",
}));
vi.mock("@/lib/dashboardExport", () => ({
	loadCaptureLib: vi.fn(async () => ""),
	downloadPng: vi.fn(),
	downloadPdf: vi.fn(),
}));
vi.mock("@/lib/errors", () => ({ errMessage: (e) => String((e && e.message) || e) }));

const api = vi.hoisted(() => ({
	runDashboardSource: vi.fn(async () => ({ ok: true, data: { rows: [] } })),
	previewDashboardSource: vi.fn(async () => ({ ok: true, data: { rows: [] } })),
}));
vi.mock("@/api/dashboards", () => api);

vi.mock("frappe-ui", () => ({
	Button: {
		name: "Button",
		props: ["label", "loading"],
		template: "<button>{{ label }}</button>",
	},
	ErrorMessage: {
		name: "ErrorMessage",
		props: ["message"],
		template: "<div>{{ message }}</div>",
	},
	FeatherIcon: { name: "FeatherIcon", template: "<i />" },
}));
vi.mock("@/components/JvSpinner.vue", () => ({
	default: { name: "JvSpinner", template: "<i class='spinner' />" },
}));

import DashboardCanvas from "./DashboardCanvas.vue";
import { defsKey } from "@/lib/dashboardFilterDefaults";
import { LOOKUP_TIMEOUT_MS } from "@/composables/useFilterSnapshot";
import { COMPANY, ITEM, dashboardHtml, askFor } from "./filterSnapshotFixtures";
import { parseFiltersBlock as realParseFilters } from "@/lib/dashboardSrcdoc";

// Deliver a validated frame message: onMessage requires e.source === the iframe's
// own contentWindow and a jarvis:1 stamp.
function sendFrameMessage(wrapper, data) {
	const fw = wrapper.find("iframe").element.contentWindow;
	const ev = new MessageEvent("message", { data: { jarvis: 1, ...data } });
	Object.defineProperty(ev, "source", { value: fw });
	window.dispatchEvent(ev);
}

const spinnerShown = (wrapper) => wrapper.find(".spinner").exists();

beforeEach(() => {
	echartsGate.state.mode = "auto";
	echartsGate.state.queue.length = 0;
	vi.clearAllMocks();
});

describe("DashboardCanvas rebuild ordering", () => {
	it("drops a stale rebuild that resolves after a newer one (no blank canvas)", async () => {
		echartsGate.setManual();
		const wrapper = mount(DashboardCanvas, {
			props: { mode: "view", html: "A echarts", dashboard: { name: "d1" } },
		});
		// First rebuild (A) is now awaiting its echarts load.
		await wrapper.setProps({ html: "B echarts" });
		// Two rebuilds in flight; resolve the NEWER (B) first, the stale (A) last.
		expect(echartsGate.state.queue.length).toBe(2);
		srcdoc.build.mockClear();
		echartsGate.state.queue[1]("");
		echartsGate.state.queue[0]("");
		await flushPromises();

		// Only the winning (newer) rebuild re-navigates the frame; the stale one
		// bails instead of re-assigning `doc` (which would blank the booted frame).
		expect(srcdoc.build).toHaveBeenCalledTimes(1);
		expect(wrapper.find("iframe").attributes("srcdoc")).toBe("DOC:B echarts");
	});
});

describe("DashboardCanvas single-navigation frame", () => {
	it("never renders an empty iframe before the document is built", async () => {
		// Hold rebuild's echarts await open so `doc` stays "" for a beat.
		echartsGate.setManual();
		const wrapper = mount(DashboardCanvas, {
			props: { mode: "view", html: "A echarts", dashboard: { name: "d1" } },
		});
		await flushPromises();
		// A frame mounted now (empty srcdoc) would be a FIRST navigation that the
		// real document later replaces - and on a cold load that second navigation
		// is intermittently dropped, stranding the frame on the blank page. So the
		// frame must not exist until its real document does.
		expect(wrapper.find("iframe").exists()).toBe(false);

		// Once assembled, the frame appears already carrying the real srcdoc.
		echartsGate.state.queue[0]("");
		await flushPromises();
		const iframe = wrapper.find("iframe");
		expect(iframe.exists()).toBe(true);
		expect(iframe.attributes("srcdoc")).toBe("DOC:A echarts");
	});

	it("grows the view frame to a reported height", async () => {
		const wrapper = mount(DashboardCanvas, {
			attachTo: document.body,
			props: { mode: "view", html: "static only", dashboard: { name: "d1" } },
		});
		await flushPromises();
		// Starts at the 480px floor; the frame is blank until a height frame lands.
		expect(wrapper.find("iframe").attributes("style")).toContain("height: 480px");

		sendFrameMessage(wrapper, { type: "height", height: 1200 });
		await flushPromises();
		expect(wrapper.find("iframe").attributes("style")).toContain("height: 1200px");
		wrapper.unmount();
	});
});

describe("DashboardCanvas data-phase spinner", () => {
	it("keeps the spinner until a live dashboard's first data batch resolves", async () => {
		// attachTo: the iframe only gets a real contentWindow (which onMessage
		// validates e.source against) when attached to the document.
		const wrapper = mount(DashboardCanvas, {
			attachTo: document.body,
			props: { mode: "view", html: "live sources", dashboard: { name: "d1" } },
		});
		await flushPromises();
		expect(spinnerShown(wrapper)).toBe(true);

		// DOM parsed, but live data has not arrived - spinner must stay.
		sendFrameMessage(wrapper, { type: "ready" });
		await flushPromises();
		expect(spinnerShown(wrapper)).toBe(true);

		// The widget requests its data; once it drains, the spinner clears.
		sendFrameMessage(wrapper, { type: "data", id: "1", name: "s1", tool: "query", spec: {} });
		await flushPromises();
		expect(api.runDashboardSource).toHaveBeenCalledWith("d1", "s1", {});
		expect(spinnerShown(wrapper)).toBe(false);
		wrapper.unmount();
	});

	it("clears the spinner on ready for a static dashboard (no sources)", async () => {
		const wrapper = mount(DashboardCanvas, {
			attachTo: document.body,
			props: { mode: "view", html: "static only", dashboard: { name: "d1" } },
		});
		await flushPromises();
		expect(spinnerShown(wrapper)).toBe(true);

		sendFrameMessage(wrapper, { type: "ready" });
		await flushPromises();
		expect(spinnerShown(wrapper)).toBe(false);
		wrapper.unmount();
	});
});

describe("DashboardCanvas re-drive reload (#965)", () => {
	it("remounts the iframe on a rebuild with identical html (forces a real reload)", async () => {
		const wrapper = mount(DashboardCanvas, {
			attachTo: document.body,
			props: { mode: "builder", html: "static only" },
		});
		await flushPromises();
		const first = wrapper.find("iframe").element;

		// The tab-return re-drive: rebuild() with the SAME html. Assigning an
		// identical srcdoc string would not reload the frame; a changing :key must.
		await wrapper.vm.rebuild();
		await flushPromises();
		const second = wrapper.find("iframe").element;

		expect(second).not.toBe(first);
		wrapper.unmount();
	});
});

describe("DashboardCanvas export watchdog (progress heartbeat)", () => {
	async function readyView() {
		const wrapper = mount(DashboardCanvas, {
			attachTo: document.body,
			props: { mode: "view", html: "static only", dashboard: { name: "d1" } },
		});
		await flushPromises();
		sendFrameMessage(wrapper, { type: "ready" });
		await flushPromises();
		return wrapper;
	}

	it("re-arms the watchdog on export:progress so a slow multi-slide export doesn't time out", async () => {
		vi.useFakeTimers();
		try {
			const wrapper = await readyView();
			let settled = null;
			wrapper.vm.exportAs("pdf", "T").then(
				() => (settled = "resolved"),
				() => (settled = "rejected")
			);
			await flushPromises(); // awaits loadCaptureLib, posts the export frame
			// progress keeps arriving just before each 120s window elapses
			for (let k = 0; k < 3; k++) {
				vi.advanceTimersByTime(90000);
				sendFrameMessage(wrapper, {
					type: "export:progress",
					id: "x1",
					done: k + 1,
					total: 4,
				});
				await flushPromises();
			}
			expect(settled).toBe(null); // 270s elapsed, but steady progress => still going
			sendFrameMessage(wrapper, { type: "export:result", id: "x1", ok: true, images: [] });
			await flushPromises();
			expect(settled).toBe("resolved");
			wrapper.unmount();
		} finally {
			vi.useRealTimers();
		}
	});

	it("times out when no progress arrives within the window", async () => {
		vi.useFakeTimers();
		try {
			const wrapper = await readyView();
			let settled = null;
			let msg = "";
			wrapper.vm.exportAs("pdf", "T").then(
				() => (settled = "resolved"),
				(e) => {
					settled = "rejected";
					msg = e.message;
				}
			);
			await flushPromises();
			vi.advanceTimersByTime(120000); // no progress => watchdog fires
			await flushPromises();
			expect(settled).toBe("rejected");
			expect(msg).toMatch(/timed out/i);
			wrapper.unmount();
		} finally {
			vi.useRealTimers();
		}
	});
});

describe("DashboardCanvas filters", () => {
	it("passes filter values to runDashboardSource and re-runs when they change", async () => {
		const html =
			'<script type="application/json" id="jarvis-sources">{"sources":[{"source_name":"s","tool":"get_list","spec":{"doctype":"ToDo"}}]}</script>' +
			'<script type="application/json" id="jarvis-filters">{"filters":[{"fieldname":"item","label":"Item","fieldtype":"Link","options":"Item"}]}</script>';
		const wrapper = mount(DashboardCanvas, {
			attachTo: document.body,
			props: { mode: "view", html, dashboard: { name: "D1" }, filters: { item: "A" } },
		});
		await flushPromises();
		expect(wrapper.emitted("filters")[0][0]).toEqual([
			{
				fieldname: "item",
				label: "Item",
				fieldtype: "Link",
				options: "Item",
				default: "",
				reqd: 0,
			},
		]);

		// simulate the iframe asking for data
		sendFrameMessage(wrapper, {
			type: "data",
			id: "d1",
			name: "s",
			tool: "get_list",
			spec: { doctype: "ToDo" },
		});
		await flushPromises();
		expect(api.runDashboardSource).toHaveBeenCalledWith("D1", "s", { item: "A" });

		const keyBefore = wrapper.find("iframe").attributes("data-key");
		await wrapper.setProps({ filters: { item: "B" } });
		await flushPromises();
		expect(wrapper.find("iframe").attributes("data-key")).not.toBe(keyBefore);
		wrapper.unmount();
	});
});

describe("saved dashboard refresh", () => {
	it("fetches sources again with the current filters and exposes data loading", async () => {
		const filters = { item: "ITEM-1" };
		const w = mount(DashboardCanvas, {
			attachTo: document.body,
			props: {
				mode: "view",
				html: "live sources",
				dashboard: { name: "d1" },
				filters,
			},
		});
		await flushPromises();
		sendFrameMessage(w, { type: "ready" });
		sendFrameMessage(w, { type: "data", id: "1", name: "s1" });
		await flushPromises();
		expect(w.vm.loading).toBe(false);
		const originalFrame = w.find("iframe").element;
		api.runDashboardSource.mockClear();
		await w.vm.rebuild();
		await flushPromises();
		expect(w.find("iframe").element).not.toBe(originalFrame);
		expect(w.vm.loading).toBe(true);
		sendFrameMessage(w, { type: "ready" });
		expect(w.vm.loading).toBe(true);
		sendFrameMessage(w, { type: "data", id: "1", name: "s1" });
		await flushPromises();
		expect(api.runDashboardSource).toHaveBeenCalledTimes(1);
		expect(api.runDashboardSource).toHaveBeenCalledWith("d1", "s1", filters);
		expect(w.vm.loading).toBe(false);
		w.unmount();
	});
});

describe("refresh with an older request still in flight", () => {
	it("ignores the previous frame's data and keeps the new frame loading", async () => {
		let finishOld;
		api.runDashboardSource.mockImplementationOnce(
			() =>
				new Promise((resolve) => {
					finishOld = resolve;
				})
		);
		const w = mount(DashboardCanvas, {
			attachTo: document.body,
			props: { mode: "view", html: "live sources", dashboard: { name: "d1" } },
		});
		await flushPromises();
		sendFrameMessage(w, { type: "ready" });
		sendFrameMessage(w, { type: "data", id: "1", name: "s1" });
		await flushPromises();
		await w.vm.rebuild();
		await flushPromises();
		sendFrameMessage(w, { type: "ready" });
		const post = vi.spyOn(w.find("iframe").element.contentWindow, "postMessage");
		finishOld({ ok: true, data: { rows: [{ stale: true }] } });
		await flushPromises();
		expect(post).not.toHaveBeenCalled();
		expect(w.vm.loading).toBe(true);
		sendFrameMessage(w, { type: "data", id: "1", name: "s1" });
		await flushPromises();
		expect(w.vm.loading).toBe(false);
		post.mockRestore();
		w.unmount();
	});
});

describe("data reply carries the server's completeness flag", () => {
	const reportData = { columns: [{ fieldname: "a" }], rows: [{ a: 1 }] };
	const cases = [
		[
			"a query/get_list array, complete false",
			{ rows: [{ a: 1 }], complete: false },
			[{ a: 1 }],
			false,
		],
		[
			"a query/get_list array, complete true",
			{ rows: [{ a: 1 }], complete: true },
			[{ a: 1 }],
			true,
		],
		[
			"a run_report payload, complete false",
			{ ...reportData, complete: false },
			reportData,
			false,
		],
		[
			"a run_report payload, complete true",
			{ ...reportData, complete: true },
			reportData,
			true,
		],
	];

	async function replyFor(data) {
		api.runDashboardSource.mockResolvedValueOnce({ ok: true, data });
		const w = mount(DashboardCanvas, {
			attachTo: document.body,
			props: { mode: "view", html: "live sources", dashboard: { name: "d1" } },
		});
		await flushPromises();
		const post = vi.spyOn(w.find("iframe").element.contentWindow, "postMessage");
		sendFrameMessage(w, { type: "ready" });
		sendFrameMessage(w, { type: "data", id: "1", name: "s1" });
		await flushPromises();
		const reply = post.mock.calls.map((c) => c[0]).find((m) => m.type === "data:result");
		post.mockRestore();
		w.unmount();
		return reply;
	}

	for (const [name, data, rows, complete] of cases) {
		it(`sends complete as a message field for ${name}`, async () => {
			const reply = await replyFor(data);
			expect(reply.rows).toEqual(rows);
			expect(Object.keys(reply)).toContain("complete");
			expect(reply.complete).toBe(complete);
		});
	}

	for (const [name, data] of [
		["a query/get_list array", { rows: [{ a: 1 }] }],
		["a run_report payload", reportData],
	]) {
		it(`sends no complete field when the server omits it (${name})`, async () => {
			const reply = await replyFor(data);
			expect(reply.ok).toBe(true);
			expect(Object.keys(reply)).not.toContain("complete");
		});
	}
});

// ── filter snapshot gate (plan 4.8.3) ────────────────────────────────────────
const keyOf = (html) => defsKey(realParseFilters(html));

async function mountGated(props) {
	const html = props.html || dashboardHtml();
	const w = mount(DashboardCanvas, {
		attachTo: document.body,
		props: { mode: "builder", ...props, html },
	});
	await flushPromises();
	return w;
}

describe("DashboardCanvas holds the frame until the filter snapshot settles", () => {
	it("builds nothing while the snapshot is unsettled and shows the spinner", async () => {
		const w = await mountGated({ filtersFor: "", filters: { company: "" } });
		expect(srcdoc.build).not.toHaveBeenCalled();
		expect(w.find("iframe").exists()).toBe(false);
		expect(spinnerShown(w)).toBe(true);
		w.unmount();
	});

	it("builds once, from the resolved company, when the matching snapshot arrives", async () => {
		const html = dashboardHtml();
		const w = await mountGated({ html, filtersFor: "", filters: { company: "" } });
		await w.setProps({ filtersFor: keyOf(html), filters: { company: "ACME" } });
		await flushPromises();

		expect(srcdoc.build).toHaveBeenCalledTimes(1);
		const built = srcdoc.build.mock.calls[0][0];
		expect(built).toContain('"default":"ACME"');
		expect(built).not.toContain("$user_default");
		expect(w.find("iframe").attributes("srcdoc")).not.toContain("$user_default");
		w.unmount();
	});

	it("keeps holding for a snapshot made for other html", async () => {
		const w = await mountGated({ filtersFor: "[stale]", filters: { company: "ACME" } });
		expect(srcdoc.build).not.toHaveBeenCalled();
		w.unmount();
	});

	it("sends the first data request with the resolved company, scrubbed defs, and no token", async () => {
		const html = dashboardHtml();
		const w = await mountGated({ html, filtersFor: "", filters: { company: "" } });
		await w.setProps({ filtersFor: keyOf(html), filters: { company: "ACME" } });
		await flushPromises();
		sendFrameMessage(w, { type: "ready" });
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();

		expect(api.previewDashboardSource).toHaveBeenCalledTimes(1);
		const args = api.previewDashboardSource.mock.calls[0];
		expect(args[3]).toEqual({ company: "ACME" });
		expect(args[2][0].default).toBe("ACME");
		expect(JSON.stringify(args)).not.toContain("$user_default");
		w.unmount();
	});

	it("drops the frame and its in-flight reply when the html changes to an unsettled set", async () => {
		const html = dashboardHtml();
		let finish;
		api.previewDashboardSource.mockImplementationOnce(() => new Promise((r) => (finish = r)));
		const w = await mountGated({
			html,
			filtersFor: keyOf(html),
			filters: { company: "ACME" },
		});
		const post = vi.spyOn(w.find("iframe").element.contentWindow, "postMessage");
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();

		await w.setProps({ html: dashboardHtml([COMPANY, ITEM]) }); // snapshot is for the old set
		await flushPromises();
		finish({ ok: true, data: { rows: [{ stale: 1 }] } });
		await flushPromises();

		expect(w.find("iframe").exists()).toBe(false);
		expect(post).not.toHaveBeenCalled();
		w.unmount();
	});

	it("a frame that outlives its snapshot asks for nothing", async () => {
		const html = dashboardHtml();
		const w = await mountGated({
			html,
			filtersFor: keyOf(html),
			filters: { company: "ACME" },
		});
		sendFrameMessage(w, { type: "ready" });
		await w.setProps({ filtersFor: "" });
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();
		expect(api.previewDashboardSource).not.toHaveBeenCalled();
		w.unmount();
	});

	it("an ungated canvas (no filtersFor) builds at once", async () => {
		const w = await mountGated({ filters: {} });
		expect(srcdoc.build).toHaveBeenCalledTimes(1);
		w.unmount();
	});

	it("holds a build whose snapshot was unsettled while it awaited the echarts chunk", async () => {
		echartsGate.setManual();
		const html = dashboardHtml();
		const w = await mountGated({
			html,
			filtersFor: keyOf(html),
			filters: { company: "ACME" },
		});
		await w.setProps({ filtersFor: "" }); // the filter set changed mid-await
		echartsGate.state.queue.forEach((release) => release(""));
		await flushPromises();

		expect(srcdoc.build).not.toHaveBeenCalled();
		expect(w.find("iframe").exists()).toBe(false);

		echartsGate.state.mode = "auto";
		await w.setProps({ filtersFor: keyOf(html) });
		await flushPromises();
		expect(srcdoc.build).toHaveBeenCalledTimes(1);
		w.unmount();
	});

	describe("when the snapshot never settles", () => {
		beforeEach(() => vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] }));
		afterEach(() => vi.useRealTimers());

		it("ends the hold with a failed state and Retry instead of spinning forever", async () => {
			const w = await mountGated({ filtersFor: "", filters: { company: "" } });
			vi.advanceTimersByTime(LOOKUP_TIMEOUT_MS + 1000);
			await flushPromises();
			expect(spinnerShown(w)).toBe(true);

			vi.advanceTimersByTime(2000);
			await flushPromises();
			expect(spinnerShown(w)).toBe(false);
			expect(w.text()).toContain("Couldn't load the filters for this dashboard");
			expect(w.text()).toContain("Retry");
			expect(w.emitted("state").at(-1)).toEqual(["error"]);
			w.unmount();
		});

		it("builds as soon as the snapshot settles after the valve fired", async () => {
			const html = dashboardHtml();
			const w = await mountGated({ html, filtersFor: "", filters: { company: "" } });
			vi.advanceTimersByTime(LOOKUP_TIMEOUT_MS + 3000);
			await flushPromises();
			await w.setProps({ filtersFor: keyOf(html), filters: { company: "ACME" } });
			await flushPromises();

			expect(w.text()).not.toContain("Couldn't load the filters");
			expect(w.find("iframe").exists()).toBe(true);
			w.unmount();
		});
	});
});

describe("DashboardCanvas pauses sources bound to a failed default", () => {
	async function failedCanvas(defs, extra = {}) {
		const html = dashboardHtml(defs);
		const w = await mountGated({
			html,
			mode: "builder",
			filtersFor: keyOf(html),
			filters: { company: "", item: "" },
			filtersFailed: ["company"],
			...extra,
		});
		sendFrameMessage(w, { type: "ready" });
		return w;
	}
	const reply = (post) => post.mock.calls.map((c) => c[0]).find((m) => m.type === "data:result");

	it("sends no request for a source bound to the failed filter and tells the tile to choose one", async () => {
		const w = await failedCanvas([COMPANY, ITEM]);
		const post = vi.spyOn(w.find("iframe").element.contentWindow, "postMessage");
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();

		expect(api.previewDashboardSource).not.toHaveBeenCalled();
		const r = reply(post);
		expect(r.ok).toBe(false);
		expect(r.error.code).toBe("FilterRequired");
		expect(r.error.message).toBe("Pick a value for Company above to load this data.");
		expect(w.emitted("filter-error")[0]).toEqual(["company"]);
		w.unmount();
	});

	it("still loads the sources that do not use the failed filter", async () => {
		const w = await failedCanvas([COMPANY, ITEM]);
		sendFrameMessage(w, askFor("plain"));
		sendFrameMessage(w, askFor("by_item"));
		await flushPromises();
		expect(api.previewDashboardSource).toHaveBeenCalledTimes(2);
		w.unmount();
	});

	it("never sends an empty value for a failed OPTIONAL filter as if no filter was wanted", async () => {
		const w = await failedCanvas([{ ...COMPANY, reqd: 0, default: "$user_default" }, ITEM]);
		const post = vi.spyOn(w.find("iframe").element.contentWindow, "postMessage");
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();

		expect(api.previewDashboardSource).not.toHaveBeenCalled();
		expect(reply(post).error.message).toBe(
			"Couldn't load your default Company. Pick one above, or use Clear default, to load this data."
		);
		w.unmount();
	});

	it("rebuilds the frame when the failed set changes, so the paused source asks again", async () => {
		const w = await failedCanvas([COMPANY, ITEM]);
		const before = w.find("iframe").attributes("data-key");
		await w.setProps({ filtersFailed: [] });
		await flushPromises();
		expect(w.find("iframe").attributes("data-key")).not.toBe(before);
		w.unmount();
	});

	it("pauses a saved-view source by its declared spec, and every source when it is unknown", async () => {
		const w = await failedCanvas([COMPANY, ITEM], { mode: "view", dashboard: { name: "D1" } });
		sendFrameMessage(w, { type: "data", id: "a", name: "plain" });
		sendFrameMessage(w, { type: "data", id: "b", name: "by_company" });
		sendFrameMessage(w, { type: "data", id: "c", name: "not_declared" });
		await flushPromises();
		expect(api.runDashboardSource.mock.calls.map((c) => c[1])).toEqual(["plain"]);
		w.unmount();
	});
});

describe("a saved view decides what to pause from the stored specs", () => {
	// the html declares by_company bound to company and plain unbound; the stored
	// rows say the opposite - the server runs the stored spec, so that one decides
	const stored = [
		{
			source_name: "by_company",
			tool: "get_list",
			spec: JSON.stringify({ doctype: "Sales Invoice" }),
		},
		{
			source_name: "plain",
			tool: "get_list",
			spec: JSON.stringify({
				doctype: "ToDo",
				filters: [["owner", "=", { $filter: "company" }]],
			}),
		},
	];
	async function viewWith(extra) {
		const html = dashboardHtml([COMPANY, ITEM]);
		const w = await mountGated({
			html,
			mode: "view",
			dashboard: { name: "D1" },
			filtersFor: keyOf(html),
			filters: { company: "", item: "" },
			filtersFailed: ["company"],
			...extra,
		});
		sendFrameMessage(w, { type: "ready" });
		sendFrameMessage(w, { type: "data", id: "a", name: "plain" });
		sendFrameMessage(w, { type: "data", id: "b", name: "by_company" });
		await flushPromises();
		return w;
	}

	it("pauses the source whose STORED spec binds the failed filter, whatever the html says", async () => {
		const w = await viewWith({ storedSources: stored });
		expect(api.runDashboardSource.mock.calls.map((c) => c[1])).toEqual(["by_company"]);
		w.unmount();
	});

	it("falls back to the html's specs when the detail has no stored sources", async () => {
		const w = await viewWith({ storedSources: [] });
		expect(api.runDashboardSource.mock.calls.map((c) => c[1])).toEqual(["plain"]);
		w.unmount();
	});

	it("treats a stored source with an unreadable spec as binding every filter", async () => {
		const broken = [{ source_name: "plain", tool: "get_list", spec: "{not json" }, stored[0]];
		const w = await viewWith({ storedSources: broken });
		expect(api.runDashboardSource.mock.calls.map((c) => c[1])).toEqual(["by_company"]);
		w.unmount();
	});
});

describe("DashboardCanvas hands the applied filter values to the frame", () => {
	const lastFilters = () => srcdoc.build.mock.calls.at(-1)[1].filters;
	const labels = { company: { value: "ACME", label: "Acme Limited" } };

	it("passes each declared filter's value, with the bar's label or else the raw value", async () => {
		const w = await mountGated({
			html: dashboardHtml([COMPANY, ITEM]),
			filters: { company: "ACME", item: "" },
			filterLabels: labels,
		});
		expect(lastFilters()).toEqual({
			company: { value: "ACME", label: "Acme Limited" },
			item: { value: "", label: "" },
		});
		w.unmount();
	});

	it("uses the raw value for a value that came from a default or the URL", async () => {
		const w = await mountGated({
			filters: { company: "FROM-URL", item: "" },
			filterLabels: labels,
		});
		expect(lastFilters().company).toEqual({ value: "FROM-URL", label: "FROM-URL" });
		w.unmount();
	});

	it("builds from the resolved snapshot: no token in the filters, even when the gate opens late", async () => {
		const html = dashboardHtml();
		const w = await mountGated({ html, filtersFor: "", filters: { company: "" } });
		await w.setProps({ filtersFor: keyOf(html), filters: { company: "ACME" } });
		await flushPromises();
		expect(srcdoc.build).toHaveBeenCalledTimes(1);
		expect(lastFilters().company.value).toBe("ACME");
		expect(JSON.stringify(srcdoc.build.mock.calls)).not.toContain("$user_default");
		w.unmount();
	});

	it("a switch to a company with no data still answers with that company (value from the filter, not rows)", async () => {
		const w = await mountGated({
			filters: { company: "ACME", item: "" },
			filterLabels: labels,
		});
		api.previewDashboardSource.mockResolvedValue({ ok: true, data: { rows: [] } });
		sendFrameMessage(w, { type: "ready" });
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();
		await w.setProps({ filters: { company: "EMPTY-CO", item: "" } });
		await flushPromises();

		expect(srcdoc.build).toHaveBeenCalledTimes(2);
		expect(lastFilters().company).toEqual({ value: "EMPTY-CO", label: "EMPTY-CO" });
		w.unmount();
	});

	it("a static dashboard (no filters block) gets no filter values", async () => {
		const w = await mountGated({ html: "<div>static</div>", filters: {} });
		expect(lastFilters()).toEqual({});
		w.unmount();
	});

	it("a filter change remounts the frame of a dashboard that declares filters but no sources", async () => {
		const html = `<script type="application/json" id="jarvis-filters">${JSON.stringify({
			filters: [COMPANY],
		})}</script>`;
		const w = await mountGated({ html, filters: { company: "ACME" } });
		const before = w.find("iframe").attributes("data-key");
		await w.setProps({ filters: { company: "OTHER" } });
		await flushPromises();
		expect(w.find("iframe").attributes("data-key")).not.toBe(before);
		expect(lastFilters().company.value).toBe("OTHER");
		w.unmount();
	});
});

describe("DashboardCanvas page error", () => {
	it("keeps the rendered tiles when its own frame posts a page-error, ignores other sources", async () => {
		const w = mount(DashboardCanvas, {
			attachTo: document.body,
			props: { mode: "view", html: "<div>x</div>", dashboard: { name: "d1" } },
		});
		await flushPromises();
		const stray = new MessageEvent("message", {
			data: { jarvis: 1, type: "page-error", message: "boom" },
		});
		window.dispatchEvent(stray);
		await flushPromises();
		expect(w.find('[role="alert"]').exists()).toBe(false);
		sendFrameMessage(w, { type: "page-error", message: "todoRows.map is not a function" });
		await flushPromises();
		expect(w.find("iframe").exists()).toBe(true);
		expect(w.find('[role="alert"]').text()).toBe(
			"This dashboard's page hit an error: todoRows.map is not a function"
		);
		w.unmount();
	});

	it("renders a page error as text, never as HTML", async () => {
		const w = mount(DashboardCanvas, {
			attachTo: document.body,
			props: { mode: "view", html: "<div>x</div>", dashboard: { name: "d1" } },
		});
		await flushPromises();
		sendFrameMessage(w, {
			type: "page-error",
			message: '<img src=x onerror="window.__xss=1">',
		});
		await flushPromises();
		const banner = w.find('[role="alert"]');
		expect(banner.find("img").exists()).toBe(false);
		expect(banner.text()).toContain("<img");
		w.unmount();
	});
});
