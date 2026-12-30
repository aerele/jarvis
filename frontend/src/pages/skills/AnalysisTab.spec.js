import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/** Analysis tab: clean settings, Past runs on demand, How it works, no Personalisation card. */

const { stub } = vi.hoisted(() => ({
	stub: (name, tpl = "<div><slot /></div>") => ({
		name,
		template: tpl,
		props: [
			"label",
			"modelValue",
			"variant",
			"theme",
			"text",
			"loading",
			"iconLeft",
			"icon",
			"items",
			"type",
			"size",
			"options",
		],
	}),
}));
vi.mock("frappe-ui", () => ({
	ListView: {
		name: "ListView",
		props: ["columns", "rows", "rowKey", "options"],
		template: `<div class="stub-list"><div v-for="row in rows" :key="row[rowKey]" class="stub-row"><div v-for="c in columns" :key="c.key"><slot name="cell" :column="c" :row="row" :item="row[c.key]" /></div></div></div>`,
	},
	ListHeader: { name: "ListHeader", template: "<div />" },
	ListHeaderItem: { name: "ListHeaderItem", props: ["item"], template: "<div />" },
	ListRows: { name: "ListRows", template: "<div />" },
	Badge: stub("Badge", "<span class='badge'>{{ label }}</span>"),
	Breadcrumbs: stub("Breadcrumbs", "<nav />"),
	Button: {
		name: "Button",
		props: ["label", "variant", "loading", "iconLeft", "icon", "tooltip"],
		emits: ["click"],
		template:
			"<button class='stub-button' @click=\"$emit('click', $event)\">{{ label }}</button>",
	},
	FeatherIcon: stub("FeatherIcon", "<i />"),
	FormControl: stub("FormControl", "<label>{{ label }}</label>"),
	Switch: stub("Switch", "<input type='checkbox' />"),
	Tooltip: stub("Tooltip"),
	Dialog: {
		name: "Dialog",
		props: ["modelValue", "options"],
		template:
			"<div v-if='modelValue' class='stub-dialog'><h4>{{ options && options.title }}</h4><slot name='body-content' /></div>",
	},
	toast: { error: vi.fn(), success: vi.fn() },
	confirmDialog: vi.fn(),
}));
const route = vi.hoisted(() => ({ state: null }));
vi.mock("vue-router", async () => {
	const { reactive } = await import("vue");
	const state = reactive({ hash: "" });
	route.state = state;
	return { useRouter: () => ({ push: vi.fn(), currentRoute: { value: state } }) };
});
vi.mock("@/components/LayoutHeader.vue", () => ({
	default: {
		template: "<header><slot name='left-header' /><slot name='right-header' /></header>",
	},
}));
vi.mock("@/components/learning/AppLearningCard.vue", () => ({
	default: {
		template: "<section class='app-learning'>Learn from custom apps</section>",
		methods: { reload() {} },
	},
}));
vi.mock("@/components/learning/SkillCandidates.vue", () => ({
	default: {
		props: ["history"],
		emits: ["count"],
		template:
			"<section class='skill-candidates' @click='$emit(\"count\", 2)'>Skill candidates list</section>",
	},
}));
vi.mock("@/components/learning/AutofillList.vue", () => ({
	default: {
		template: "<section class='autofill-list'>Autofill list</section>",
	},
}));
vi.mock("./SyncPill.vue", () => ({
	default: {
		template: "<div class='sync-pill' />",
		methods: { checkNow() {} },
	},
}));
vi.mock("@/utils/datetime", () => ({ timeAgo: () => "1 day ago", exactDate: (d) => String(d) }));
vi.mock("@/branding", () => ({ brand: { agentName: "Jarvis" } }));
vi.mock("@/lib/errors", () => ({ errHtml: (e) => String(e) }));

const api = vi.hoisted(() => ({
	runPatternAnalysisNow: vi.fn(),
	getLearningSettings: vi.fn(() =>
		Promise.resolve({ settings: { pattern_learning_enabled: 1, pattern_autofill_enabled: 1 } })
	),
	setLearningSettings: vi.fn(),
	getLearningStatus: vi.fn(() => Promise.resolve({ enabled: 1 })),
	listLearningRuns: vi.fn(),
}));
vi.mock("@/api/learning", () => api);

import AnalysisTab from "./AnalysisTab.vue";

function btn(w, text) {
	return w.findAll(".stub-button").find((b) => b.text() === text);
}

describe("AnalysisTab", () => {
	beforeEach(() => {
		vi.clearAllMocks();
		route.state.hash = "";
	});

	it("is clean: settings, Past runs, custom apps; no Personalisation card or old text", async () => {
		const w = mount(AnalysisTab);
		await flushPromises();
		expect(w.text()).toContain("Behavioural learning");
		expect(w.text()).toContain("Auto-fill invoices and orders from past data");
		expect(w.text()).toContain("Past runs");
		expect(w.text()).toContain("Learn from custom apps");
		expect(w.text()).not.toContain("Personalisation questions");
		expect(w.text()).not.toContain("Personalise questions");
		expect(api.listLearningRuns).not.toHaveBeenCalled();
	});

	it("Past runs loads only when shown", async () => {
		api.listLearningRuns.mockResolvedValue({
			runs: [
				{
					name: "RUN-1",
					status: "Completed",
					kind: "Site data",
					trigger: "Scheduled",
					started_at: "2026-11-29",
					found: 12,
					new: 3,
					updated: 4,
				},
			],
		});
		const w = mount(AnalysisTab);
		await flushPromises();
		await btn(w, "Past runs").trigger("click");
		await flushPromises();
		expect(api.listLearningRuns).toHaveBeenCalled();
		expect(w.text()).toContain("Site data");
		expect(w.text()).toContain("Scheduled");
		expect(w.text()).toContain("12");
		await btn(w, "Back to settings").trigger("click");
		expect(w.text()).not.toContain("Site data");
	});

	it("Save sends the settings loaded from the server back, autofill toggle included", async () => {
		api.getLearningSettings.mockResolvedValueOnce({
			settings: {
				pattern_learning_enabled: 1,
				pattern_autofill_enabled: 0,
				pattern_window_start: "22:00",
				pattern_window_end: "05:00",
				pattern_max_proposals_per_run: 20,
				pattern_row_budget_per_night: 100000,
			},
		});
		api.setLearningSettings.mockResolvedValue({ settings: {} });
		const w = mount(AnalysisTab);
		await flushPromises();
		await btn(w, "Save").trigger("click");
		await flushPromises();
		expect(api.setLearningSettings).toHaveBeenCalledWith(
			expect.objectContaining({ pattern_learning_enabled: 1, pattern_autofill_enabled: 0 })
		);
	});

	it("a failed save reports the error and never claims success", async () => {
		const { toast } = await import("frappe-ui");
		api.setLearningSettings.mockRejectedValue(new Error("server unavailable"));
		const w = mount(AnalysisTab);
		await flushPromises();
		await btn(w, "Save").trigger("click");
		await flushPromises();
		expect(toast.error).toHaveBeenCalledWith("Error: server unavailable");
		expect(toast.success).not.toHaveBeenCalled();
	});

	it("How it works opens the guide", async () => {
		const w = mount(AnalysisTab);
		await flushPromises();
		expect(w.find(".stub-dialog").exists()).toBe(false);
		await btn(w, "How it works").trigger("click");
		expect(w.text()).toContain("How Behavioural Learning works");
		expect(w.text()).toContain("Where findings go");
	});

	it("switches between Settings, Skill candidates, and Auto-filling", async () => {
		const w = mount(AnalysisTab);
		await flushPromises();
		await btn(w, "Skill candidates").trigger("click");
		expect(w.find(".skill-candidates").exists()).toBe(true);
		expect(btn(w, "History")).toBeTruthy();
		await btn(w, "Auto-filling").trigger("click");
		expect(w.find(".autofill-list").exists()).toBe(true);
	});

	it("non-admin reviewers land on Skill candidates without Settings or Run analysis", async () => {
		const w = mount(AnalysisTab, { props: { canAdmin: false } });
		await flushPromises();
		expect(w.find(".skill-candidates").exists()).toBe(true);
		expect(btn(w, "Settings")).toBeFalsy();
		expect(btn(w, "Run analysis now")).toBeFalsy();
		expect(api.getLearningStatus).not.toHaveBeenCalled();
	});

	it("an admin who follows the badge link lands on Skill candidates, not Settings", async () => {
		route.state.hash = "#analysis?section=candidates";
		const w = mount(AnalysisTab, { props: { canAdmin: true } });
		await flushPromises();
		expect(w.find(".skill-candidates").exists()).toBe(true);
	});

	it("the badge link also works when the tab is already open", async () => {
		const w = mount(AnalysisTab, { props: { canAdmin: true } });
		await flushPromises();
		expect(w.find(".skill-candidates").exists()).toBe(false);
		route.state.hash = "#analysis?section=candidates";
		await flushPromises();
		expect(w.find(".skill-candidates").exists()).toBe(true);
	});

	it("tells the page when the pending candidate count changes, so the badge refreshes", async () => {
		const w = mount(AnalysisTab, { props: { canAdmin: false } });
		await flushPromises();
		await w.find(".skill-candidates").trigger("click");
		expect(w.emitted("changed")).toHaveLength(1);
		await w.find(".skill-candidates").trigger("click"); // same count again
		expect(w.emitted("changed")).toHaveLength(1);
	});
});
