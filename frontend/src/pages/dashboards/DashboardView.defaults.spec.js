import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import {
	COMPANY,
	ITEM,
	dashboardHtml,
	askFor,
	sendFrameMessage,
	manualResolver,
} from "./filterSnapshotFixtures";

// Saved view: the detail already carries the resolved default and, on a token
// row, its lookup status. A failed lookup never blocks opening the dashboard.
const state = vi.hoisted(() => ({ detail: null, query: {}, resolve: null, replace: null }));
const api = vi.hoisted(() => ({
	getDashboard: vi.fn(async () => state.detail),
	getDashboardsCaps: vi.fn(async () => ({})),
	deleteDashboard: vi.fn(),
	saveDashboard: vi.fn(),
	resolveFilterDefaults: vi.fn((defs) => state.resolve(defs)),
	runDashboardSource: vi.fn(async () => ({ ok: true, data: { rows: [] } })),
	previewDashboardSource: vi.fn(),
}));
const srcdoc = vi.hoisted(() => ({ build: vi.fn((html) => "DOC:" + html) }));
vi.mock("@/api/dashboards", () => api);
vi.mock("@/api", () => ({ searchLink: vi.fn(async () => []) }));
vi.mock("@/lib/dashboardSrcdoc", async () => ({
	...(await vi.importActual("@/lib/dashboardSrcdoc")),
	buildSrcdoc: srcdoc.build,
}));
vi.mock("@/lib/dashboardEcharts", () => ({ loadEchartsSource: vi.fn(async () => "") }));
vi.mock("@/lib/dashboardExport", () => ({
	loadCaptureLib: vi.fn(),
	downloadPng: vi.fn(),
	downloadPdf: vi.fn(),
}));
vi.mock("vue-router", () => ({
	useRoute: () => ({ query: state.query }),
	useRouter: () => ({ push: vi.fn(), replace: state.replace }),
}));
vi.mock("frappe-ui", () => ({
	Button: {
		props: ["label", "loading", "disabled"],
		template: '<button :disabled="disabled"><slot>{{ label }}</slot></button>',
	},
	Autocomplete: { props: ["modelValue"], template: "<div class='ac' />" },
	Badge: { template: "<span />" },
	Breadcrumbs: { template: "<span />" },
	Dialog: { template: "<span />" },
	Dropdown: { template: "<div><slot /></div>" },
	ErrorMessage: { template: "<span />" },
	FeatherIcon: { template: "<span />" },
	toast: { error: vi.fn(), success: vi.fn() },
}));
vi.mock("@/components/LayoutHeader.vue", () => ({
	default: {
		template: '<header><slot name="left-header" /><slot name="right-header" /></header>',
	},
}));
vi.mock("@/components/JvSpinner.vue", () => ({ default: { template: "<i class='spinner' />" } }));
vi.mock("./SaveDashboardDialog.vue", () => ({ default: { template: "<div />" } }));
import DashboardView from "./DashboardView.vue";

function detailWith(filters, extra = {}) {
	return {
		name: "sales",
		dashboard_title: "Sales",
		// the saved html keeps the token; the detail carries the resolved default
		html: dashboardHtml(
			filters.map(({ default_status, default_source, ...f }) => ({
				...f,
				default: default_source ?? f.default,
			}))
		),
		filters: filters.map(({ default_source, ...f }) => f),
		theme: "Jarvis",
		sources: [],
		...extra,
	};
}
const okCompany = {
	...COMPANY,
	default: "ACME",
	default_status: "ok",
	default_source: "$user_default",
};
const failedCompany = {
	...COMPANY,
	default: "",
	default_status: "failed",
	default_source: "$user_default",
};

let resolve;
let warn; // failed lookups log a console.warn; quiet here, asserted where it matters
beforeEach(() => {
	vi.clearAllMocks();
	warn = vi.spyOn(console, "warn").mockImplementation(() => {});
	state.query = {};
	state.replace = vi.fn();
	resolve = manualResolver();
	state.resolve = resolve.fn;
});
afterEach(() => warn.mockRestore());

async function openView() {
	const w = mount(DashboardView, { attachTo: document.body, props: { id: "sales" } });
	await flushPromises();
	return w;
}
const bar = (w) => w.findComponent({ name: "DashboardFilterBar" });
const everything = (w) =>
	JSON.stringify([
		bar(w).props("modelValue"),
		bar(w).props("defs"),
		srcdoc.build.mock.calls,
		api.runDashboardSource.mock.calls,
	]);

describe("saved view with a resolved default", () => {
	it("builds and requests with the resolved company, never the token", async () => {
		state.detail = detailWith([okCompany]);
		const w = await openView();
		sendFrameMessage(w, { type: "ready" });
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();

		expect(api.runDashboardSource).toHaveBeenCalledWith("sales", "by_company", {
			company: "ACME",
		});
		expect(srcdoc.build.mock.calls[0][0]).toContain('"default":"ACME"');
		expect(everything(w)).not.toContain("$user_default");
		expect(resolve.calls).toHaveLength(0);
		w.unmount();
	});

	it("a URL value wins over the default", async () => {
		state.detail = detailWith([okCompany]);
		state.query = { f_company: "FROM-URL" };
		const w = await openView();
		expect(bar(w).props("modelValue")).toEqual({ company: "FROM-URL" });
		w.unmount();
	});

	it("a URL value equal to the token is treated as the token: resolved, never shown or sent", async () => {
		state.detail = detailWith([okCompany]);
		state.query = { f_company: "$user_default" };
		const w = await openView();
		sendFrameMessage(w, { type: "ready" });
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();

		expect(bar(w).props("modelValue")).toEqual({ company: "ACME" });
		expect(api.runDashboardSource.mock.calls[0][2]).toEqual({ company: "ACME" });
		expect(everything(w)).not.toContain("$user_default");
		w.unmount();
	});
});

describe("saved view with one failed lookup", () => {
	async function failedView(query = {}) {
		state.detail = detailWith([failedCompany, ITEM]);
		state.query = query;
		const w = await openView();
		sendFrameMessage(w, { type: "ready" });
		return w;
	}

	it("opens, renders the other widgets, pauses the one bound to the failed filter", async () => {
		const w = await failedView();
		expect(w.text()).toContain("Sales");
		expect(w.find("iframe").exists()).toBe(true);
		sendFrameMessage(w, askFor("by_company"));
		sendFrameMessage(w, askFor("plain"));
		sendFrameMessage(w, askFor("by_item"));
		await flushPromises();

		expect(api.runDashboardSource.mock.calls.map((c) => c[1])).toEqual(["plain", "by_item"]);
		expect(bar(w).text()).toContain("Couldn't load your default Company");
		w.unmount();
	});

	it("a URL token on a failed default stays failed", async () => {
		const w = await failedView({ f_company: "$user_default" });
		expect(bar(w).props("modelValue")).toEqual({ company: "", item: "" });
		expect(bar(w).text()).toContain("Retry");
		w.unmount();
	});

	it("Retry looks the default up again and runs the paused source on success", async () => {
		const w = await failedView();
		const retry = bar(w)
			.findAll("button")
			.find((b) => b.text().startsWith("Retry"));
		await retry.trigger("click");
		expect(resolve.calls[0].defs).toEqual([{ ...COMPANY, default: "$user_default" }]);
		resolve.calls[0].res({ company: { status: "ok", value: "ACME" } });
		await flushPromises();
		sendFrameMessage(w, { type: "ready" });
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();

		expect(api.runDashboardSource).toHaveBeenLastCalledWith("sales", "by_company", {
			company: "ACME",
			item: "",
		});
		expect(bar(w).text()).not.toContain("Couldn't load");
		w.unmount();
	});
});

describe("saved view remembers an explicit Clear default in the URL", () => {
	const lastQuery = () => state.replace.mock.calls.at(-1)[0].query;

	it("writes an empty f_<field>= for a cleared default and no key for an untouched field", async () => {
		state.detail = detailWith([failedCompany, ITEM]);
		const w = await openView();
		const clear = bar(w)
			.findAll("button")
			.find((b) => b.text().startsWith("Clear default"));
		await clear.trigger("click");
		await flushPromises();

		expect(lastQuery()).toEqual({ f_company: "" });
		expect(Object.keys(lastQuery())).not.toContain("f_item");
		w.unmount();
	});

	it("opens a link that carries the empty key with the field cleared, not looked up again", async () => {
		state.detail = detailWith([okCompany]);
		state.query = { f_company: "" };
		const w = await openView();
		expect(bar(w).props("modelValue")).toEqual({ company: "" });
		expect(resolve.calls).toHaveLength(0);
		w.unmount();
	});
});

describe("saved view pauses by the stored source specs", () => {
	it("runs a source whose stored spec does not bind the failed filter, though the html's does", async () => {
		const stored = {
			source_name: "by_company",
			tool: "get_list",
			spec: '{"doctype":"Customer"}',
		};
		state.detail = detailWith([failedCompany, ITEM], { sources: [stored] });
		const w = await openView();
		sendFrameMessage(w, { type: "ready" });
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();

		expect(api.runDashboardSource.mock.calls.map((c) => c[1])).toEqual(["by_company"]);
		w.unmount();
	});
});

describe("saved view when a Retry fails again", () => {
	it("says it still could not load, with the server's message", async () => {
		state.detail = detailWith([failedCompany, ITEM]);
		const w = await openView();
		const retry = bar(w)
			.findAll("button")
			.find((b) => b.text().startsWith("Retry"));
		await retry.trigger("click");
		resolve.calls[0].res({
			ok: false,
			error: { code: "InternalError", message: "Lookup broke." },
		});
		await flushPromises();

		expect(bar(w).text()).toContain("Still couldn't load your default Company.");
		expect(bar(w).text()).toContain("Lookup broke.");
		w.unmount();
	});
});

describe("saved view error flags after a Retry", () => {
	it("drops the error ring of the field a Retry resolved", async () => {
		state.detail = detailWith([failedCompany, ITEM]);
		const w = await openView();
		sendFrameMessage(w, { type: "ready" });
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();
		expect(bar(w).find("[data-error]").exists()).toBe(true);

		const retry = bar(w)
			.findAll("button")
			.find((b) => b.text().startsWith("Retry"));
		await retry.trigger("click");
		resolve.calls[0].res({ company: { status: "ok", value: "ACME" } });
		await flushPromises();

		expect(bar(w).find("[data-error]").exists()).toBe(false);
		w.unmount();
	});
});

describe("saved view passes the bar's display label to the frame", () => {
	const lastFilters = () => srcdoc.build.mock.calls.at(-1)[1].filters;
	// the filter debounce is 300ms: advance a fake clock past it
	beforeEach(() => vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] }));
	afterEach(() => vi.useRealTimers());
	const settle = async () => {
		await vi.advanceTimersByTimeAsync(350);
		await flushPromises();
	};

	it("starts with the raw value, then the picked value with its label, never the token", async () => {
		state.detail = detailWith([okCompany]);
		const w = await openView();
		expect(lastFilters().company).toEqual({ value: "ACME", label: "ACME" });

		await bar(w).vm.pick("company", { value: "BETA", label: "Beta Limited" });
		await settle();

		expect(lastFilters().company).toEqual({ value: "BETA", label: "Beta Limited" });
		expect(JSON.stringify(srcdoc.build.mock.calls.map((c) => c[1]))).not.toContain(
			"$user_default"
		);
		w.unmount();
	});
});
