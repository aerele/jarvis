import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import { nextTick, reactive } from "vue";
import {
	COMPANY,
	ITEM,
	dashboardHtml,
	askFor,
	sendFrameMessage,
	manualResolver,
} from "./filterSnapshotFixtures";

// Builder: a `$user_default` filter is looked up before the first frame build.
const resolver = vi.hoisted(() => ({ calls: [], fn: null }));
const api = vi.hoisted(() => ({
	getDashboardsCaps: vi.fn(async () => ({})),
	getDashboard: vi.fn(),
	getDashboardConversation: vi.fn(),
	listDashboardConversations: vi.fn(async () => []),
	resolveFilterDefaults: vi.fn((defs) => resolver.fn(defs)),
	runDashboardSource: vi.fn(),
	previewDashboardSource: vi.fn(async () => ({ ok: true, data: { rows: [] } })),
}));
const srcdoc = vi.hoisted(() => ({ build: vi.fn((html) => "DOC:" + html) }));
vi.mock("@/api/dashboards", () => api);
vi.mock("@/api", () => ({ getCanvas: vi.fn(), searchLink: vi.fn(async () => []) }));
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
vi.mock("@/data/session", () => ({ session: { user: "review@example.test" } }));
vi.mock("@/stores/shell", () => ({ useShellStore: () => ({ setSpaciousView: vi.fn() }) }));
const navigation = vi.hoisted(() => ({ route: {}, push: vi.fn(), replace: vi.fn() }));
vi.mock("vue-router", () => ({
	useRoute: () => navigation.route,
	useRouter: () => navigation,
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
vi.mock("./SaveDashboardDialog.vue", () => ({
	default: { name: "SaveDashboardDialog", props: ["html"], template: "<div />" },
}));
vi.mock("./DashboardChatPane.vue", () => ({ default: { template: "<div />" } }));
vi.mock("./SavedDashboardsTab.vue", () => ({ default: { template: "<div />" } }));
import DashboardsPage from "./DashboardsPage.vue";

let resolve;
let warn; // failed lookups log a console.warn; quiet here, asserted where it matters
beforeEach(() => {
	vi.clearAllMocks();
	navigation.route = reactive({ query: {}, hash: "", name: "DashboardsPage" });
	warn = vi.spyOn(console, "warn").mockImplementation(() => {});
	resolve = manualResolver();
	resolver.fn = resolve.fn;
});
afterEach(() => warn.mockRestore());

it("keeps the calendar refusal on Saved until closed and clears the URL marker", async () => {
	navigation.route.hash = "#saved";
	navigation.route.query = { denied: "payment-calendar", filter: "mine" };
	const options = { attachTo: document.body, global: { stubs: { "router-link": true } } };
	vi.useFakeTimers();
	const wrapper = mount(DashboardsPage, options);
	try {
		const notice = wrapper.get('[role="alert"]');
		expect(notice.text()).toContain(
			"Ask your administrator to check your roles, company access or site setup."
		);
		expect(navigation.replace).toHaveBeenCalledWith({
			query: { filter: "mine" },
			hash: "#saved",
		});
		await vi.advanceTimersByTimeAsync(10_000);
		const close = notice.get("button");
		expect(close.text()).toBe("Close notice");
		close.element.focus();
		await close.trigger("click");
		await nextTick();
		expect(wrapper.find('[role="alert"]').exists()).toBe(false);
		const saved = wrapper.get('[role="tab"][aria-selected="true"]');
		expect(saved.text()).toBe("Saved");
		expect(document.activeElement).toBe(saved.element);
	} finally {
		wrapper.unmount();
		vi.useRealTimers();
	}
	navigation.route.query = { filter: "mine" };
	const reloaded = mount(DashboardsPage, options);
	expect(reloaded.find('[role="alert"]').exists()).toBe(false);
	reloaded.unmount();
});

it("shows the calendar refusal when the guard redirects from Builder to Saved", async () => {
	const wrapper = mount(DashboardsPage, { global: { stubs: { "router-link": true } } });
	try {
		await flushPromises();
		const selectedTab = () => wrapper.get('[role="tab"][aria-selected="true"]').text();
		expect(selectedTab()).toBe("Builder");
		expect(wrapper.find('[role="alert"]').exists()).toBe(false);

		// Vue Router exposes /dashboards?denied=payment-calendar#saved as query and hash.
		navigation.route.query = { denied: "payment-calendar" };
		navigation.route.hash = "#saved";
		await nextTick();

		expect(selectedTab()).toBe("Saved");
		expect(wrapper.get('[role="alert"]').text()).toContain(
			"You do not have access to the Payment Calendar."
		);
		expect(navigation.replace).toHaveBeenCalledWith({ query: {}, hash: "#saved" });
	} finally {
		wrapper.unmount();
	}
});

it.each(["", "#saved"])(
	"clears the calendar refusal on Builder (initial hash %s)",
	async (hash) => {
		navigation.route.hash = hash;
		navigation.route.query = { denied: "payment-calendar" };
		const wrapper = mount(DashboardsPage, { global: { stubs: { "router-link": true } } });
		try {
			await flushPromises();
			const notice = () => wrapper.find('[role="alert"]');
			if (hash)
				expect(notice().text()).toContain(
					"You do not have access to the Payment Calendar."
				);
			else expect(notice().exists()).toBe(false);
			navigation.route.query = {};
			navigation.route.hash = "";
			await nextTick();
			expect(notice().exists()).toBe(false);
			navigation.route.hash = "#saved";
			await nextTick();
			expect(notice().exists()).toBe(false);
		} finally {
			wrapper.unmount();
		}
	}
);

async function openBuilder(defs = [COMPANY]) {
	const w = mount(DashboardsPage, {
		attachTo: document.body,
		global: { stubs: { "router-link": true } },
	});
	await flushPromises();
	w.vm.builderHtml = dashboardHtml(defs);
	await flushPromises();
	return w;
}
const bar = (w) => w.findComponent({ name: "DashboardFilterBar" });
const everything = (w) =>
	JSON.stringify([
		bar(w).props("modelValue"),
		bar(w).props("defs"),
		srcdoc.build.mock.calls,
		api.previewDashboardSource.mock.calls,
		w.find("iframe").exists() ? w.find("iframe").attributes("srcdoc") : "",
	]);

describe("builder with a $user_default Company filter", () => {
	it("holds the frame while the lookup runs, with an empty value and no token anywhere", async () => {
		const w = await openBuilder();
		expect(resolve.calls).toHaveLength(1);
		expect(resolve.calls[0].defs).toEqual([COMPANY]);
		expect(srcdoc.build).not.toHaveBeenCalled();
		expect(w.find("iframe").exists()).toBe(false);
		expect(bar(w).props("modelValue")).toEqual({ company: "" });
		expect(everything(w)).not.toContain("$user_default");
		w.unmount();
	});

	it("builds the first frame and sends the first request with the resolved company", async () => {
		const w = await openBuilder();
		resolve.calls[0].res({ company: { status: "ok", value: "ACME" } });
		await flushPromises();

		expect(srcdoc.build).toHaveBeenCalledTimes(1);
		expect(srcdoc.build.mock.calls[0][0]).toContain('"default":"ACME"');
		sendFrameMessage(w, { type: "ready" });
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();

		expect(api.previewDashboardSource).toHaveBeenCalledTimes(1);
		expect(api.previewDashboardSource.mock.calls[0][3]).toEqual({ company: "ACME" });
		expect(bar(w).props("modelValue")).toEqual({ company: "ACME" });
		expect(everything(w)).not.toContain("$user_default");
		w.unmount();
	});

	it("saves the ORIGINAL html with the token, never the scrubbed frame copy", async () => {
		const w = await openBuilder();
		resolve.calls[0].res({ company: { status: "ok", value: "ACME" } });
		await flushPromises();

		const dialog = w.findComponent({ name: "SaveDashboardDialog" });
		expect(dialog.props("html")).toBe(dashboardHtml([COMPANY]));
		expect(dialog.props("html")).toContain('"default":"$user_default"');
		expect(srcdoc.build.mock.calls[0][0]).not.toBe(dialog.props("html"));
		w.unmount();
	});

	it("keeps a company the user picked during the wait when the late reply arrives", async () => {
		const w = await openBuilder();
		await bar(w).vm.pick("company", { value: "PICKED", label: "Picked Co" });
		resolve.calls[0].res({ company: { status: "ok", value: "ACME" } });
		await flushPromises();

		expect(bar(w).props("modelValue")).toEqual({ company: "PICKED" });
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();
		expect(api.previewDashboardSource.mock.calls[0][3]).toEqual({ company: "PICKED" });
		w.unmount();
	});

	it("drops the reply of a filter set that was replaced while it ran", async () => {
		const w = await openBuilder();
		w.vm.builderHtml = dashboardHtml([COMPANY, ITEM]);
		await flushPromises();
		expect(resolve.calls).toHaveLength(2);

		resolve.calls[0].res({ company: { status: "ok", value: "OLD" } });
		await flushPromises();
		expect(srcdoc.build).not.toHaveBeenCalled();
		expect(bar(w).props("modelValue")).toEqual({ company: "", item: "" });

		resolve.calls[1].res({ company: { status: "ok", value: "NEW" } });
		await flushPromises();
		expect(bar(w).props("modelValue")).toEqual({ company: "NEW", item: "" });
		expect(srcdoc.build).toHaveBeenCalledTimes(1);
		w.unmount();
	});
});

describe("builder when the default lookup fails", () => {
	async function failedBuilder(defs = [COMPANY, ITEM]) {
		const w = await openBuilder(defs);
		resolve.calls[0].rej(new Error("boom"));
		await flushPromises();
		sendFrameMessage(w, { type: "ready" });
		return w;
	}

	it("pauses the sources bound to it, keeps the rest, and offers Retry", async () => {
		const w = await failedBuilder();
		sendFrameMessage(w, askFor("by_company"));
		sendFrameMessage(w, askFor("plain"));
		await flushPromises();

		expect(api.previewDashboardSource).toHaveBeenCalledTimes(1);
		expect(api.previewDashboardSource.mock.calls[0][1]).toEqual({ doctype: "ToDo" });
		expect(bar(w).text()).toContain("Couldn't load your default Company");
		expect(bar(w).text()).toContain("Retry");
		w.unmount();
	});

	it("Retry that succeeds runs the paused source with the resolved company", async () => {
		const w = await failedBuilder();
		const retry = bar(w)
			.findAll("button")
			.find((b) => b.text().startsWith("Retry"));
		await retry.trigger("click");
		expect(resolve.calls).toHaveLength(2);
		expect(resolve.calls[1].defs).toEqual([COMPANY]);
		resolve.calls[1].res({ company: { status: "ok", value: "ACME" } });
		await flushPromises();

		expect(bar(w).text()).not.toContain("Couldn't load");
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();
		expect(api.previewDashboardSource.mock.calls.at(-1)[3]).toEqual({
			company: "ACME",
			item: "",
		});
		w.unmount();
	});

	it("an optional filter sends nothing until the viewer clears the default", async () => {
		const w = await failedBuilder([{ ...COMPANY, reqd: 0 }]);
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();
		expect(api.previewDashboardSource).not.toHaveBeenCalled();

		const clear = bar(w)
			.findAll("button")
			.find((b) => b.text().startsWith("Clear default"));
		await clear.trigger("click");
		await flushPromises();
		sendFrameMessage(w, { type: "ready" });
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();
		expect(api.previewDashboardSource).toHaveBeenCalledTimes(1);
		expect(api.previewDashboardSource.mock.calls[0][3]).toEqual({ company: "" });
		w.unmount();
	});
});

describe("builder applies a saved row whose html equals the canvas html", () => {
	it("re-inits the snapshot: the bar stays and a data request is answered", async () => {
		const w = await openBuilder();
		resolve.calls[0].res({ company: { status: "ok", value: "ACME" } });
		await flushPromises();

		// a first save adopts the row for the html already on the canvas: a new
		// identity resets the snapshot, but the canvas sees no html change to re-init from
		w.vm.applyEditDetail({ name: "DASH-1", html: dashboardHtml([COMPANY]) });
		await flushPromises();
		expect(bar(w).exists()).toBe(true);
		expect(resolve.calls).toHaveLength(2);
		resolve.calls[1].res({ company: { status: "ok", value: "ACME" } });
		await flushPromises();

		sendFrameMessage(w, { type: "ready" });
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();
		expect(api.previewDashboardSource).toHaveBeenCalledTimes(1);
		expect(api.previewDashboardSource.mock.calls[0][3]).toEqual({ company: "ACME" });
		expect(bar(w).props("modelValue")).toEqual({ company: "ACME" });
		w.unmount();
	});
});

describe("builder shows how the lookup went", () => {
	it("marks the field loading while the lookup runs, then shows the server's reason on failure", async () => {
		const w = await openBuilder();
		expect(bar(w).props("loading")).toEqual({ company: true });

		resolve.calls[0].res({
			ok: false,
			error: { code: "InvalidArgumentError", message: "Bad options." },
		});
		await flushPromises();
		expect(bar(w).props("loading")).toEqual({});
		expect(bar(w).text()).toContain("Bad options.");
		expect(warn).toHaveBeenCalledTimes(1);
		w.unmount();
	});
});

describe("builder revises the declared filters", () => {
	it("looks up a default the revision newly declares as $user_default", async () => {
		const w = await openBuilder([ITEM]);
		expect(resolve.calls).toHaveLength(0);
		w.vm.builderHtml = dashboardHtml([{ ...ITEM, default: "$user_default" }]);
		await flushPromises();

		expect(resolve.calls).toHaveLength(1);
		expect(bar(w).props("modelValue")).toEqual({ item: "" });
		resolve.calls[0].res({ item: { status: "ok", value: "WIDGET" } });
		await flushPromises();
		expect(bar(w).props("modelValue")).toEqual({ item: "WIDGET" });
		w.unmount();
	});

	it("drops a carried value when the revision points the field at another DocType", async () => {
		const w = await openBuilder([{ ...ITEM, default: "I-1" }]);
		expect(bar(w).props("modelValue")).toEqual({ item: "I-1" });
		w.vm.builderHtml = dashboardHtml([{ ...ITEM, options: "Supplier", default: "" }]);
		await flushPromises();
		expect(bar(w).props("modelValue")).toEqual({ item: "" });
		w.unmount();
	});

	it("takes the new default of a field the revision points at another DocType", async () => {
		const w = await openBuilder([{ ...ITEM, default: "I-1" }]);
		w.vm.builderHtml = dashboardHtml([{ ...ITEM, options: "Supplier", default: "S-1" }]);
		await flushPromises();
		expect(bar(w).props("modelValue")).toEqual({ item: "S-1" });
		w.unmount();
	});

	it("keeps a value the user picked when the revision only changes its default", async () => {
		const w = await openBuilder([ITEM]);
		await bar(w).vm.pick("item", { value: "I-9", label: "Item nine" });
		w.vm.builderHtml = dashboardHtml([{ ...ITEM, default: "I-1" }]);
		await flushPromises();
		expect(bar(w).props("modelValue")).toEqual({ item: "I-9" });
		w.unmount();
	});
});

describe("builder error flags after a Retry", () => {
	it("drops the error ring of the field a Retry resolved", async () => {
		const w = await openBuilder([COMPANY, ITEM]);
		resolve.calls[0].rej(new Error("boom"));
		await flushPromises();
		sendFrameMessage(w, { type: "ready" });
		sendFrameMessage(w, askFor("by_company"));
		await flushPromises();
		expect(bar(w).find("[data-error]").exists()).toBe(true);

		const retry = bar(w)
			.findAll("button")
			.find((b) => b.text().startsWith("Retry"));
		await retry.trigger("click");
		resolve.calls[1].res({ company: { status: "ok", value: "ACME" } });
		await flushPromises();

		expect(bar(w).find("[data-error]").exists()).toBe(false);
		w.unmount();
	});
});

describe("builder passes the bar's display label to the frame", () => {
	const lastFilters = () => srcdoc.build.mock.calls.at(-1)[1].filters;
	// the filter debounce is 300ms: advance a fake clock past it
	beforeEach(() => vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] }));
	afterEach(() => vi.useRealTimers());
	const settle = async () => {
		await vi.advanceTimersByTimeAsync(350);
		await flushPromises();
	};

	it("starts with the raw value, then the picked value with its label, never the token", async () => {
		const w = await openBuilder();
		resolve.calls[0].res({ company: { status: "ok", value: "ACME" } });
		await flushPromises();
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
