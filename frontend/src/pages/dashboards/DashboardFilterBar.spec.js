import { describe, it, expect, vi } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

// frappe-ui's ESM entry does not resolve under vitest (see every other spec
// in this app that imports from "frappe-ui", e.g. FilterValueControl.spec.js).
vi.mock("frappe-ui", () => ({
	Autocomplete: {
		name: "Autocomplete",
		props: ["options", "loading", "modelValue", "placeholder", "bodyClasses"],
		emits: ["update:query", "update:modelValue"],
		template: `<div>
			<input :placeholder="placeholder" @focus="$emit('update:query', '')" />
			<button
				v-for="o in options"
				:key="o.value"
				:data-option="o.value"
				@click="$emit('update:modelValue', o)"
			>{{ o.label }}</button>
		</div>`,
	},
	// label -> aria-label on icon-only frappe-ui buttons; the real
	// component does this, the mock below adds it so the clear-button
	// test can query by aria-label.
	Button: {
		name: "Button",
		props: ["label", "icon", "variant", "loading"],
		emits: ["click"],
		template: `<button :aria-label="label" :data-icon="icon" :data-loading="loading ? '' : null" @click="$emit('click')"><slot /></button>`,
	},
}));

vi.mock("@/api", () => ({
	searchLink: vi.fn(async () => [{ value: "ITEM-001", description: "Widget" }]),
}));
import { searchLink } from "@/api";
import DashboardFilterBar from "./DashboardFilterBar.vue";

const DEFS = [
	{ fieldname: "item", label: "Item", fieldtype: "Link", options: "Item", default: "", reqd: 1 },
];

describe("DashboardFilterBar", () => {
	it("renders nothing without defs", () => {
		const w = mount(DashboardFilterBar, { props: { defs: [], modelValue: {} } });
		expect(w.html()).toBe("<!--v-if-->");
	});
	it("renders one control per def with its label and required marker", () => {
		const w = mount(DashboardFilterBar, { props: { defs: DEFS, modelValue: { item: "" } } });
		expect(w.text()).toContain("Item");
		expect(w.find("[data-reqd]").exists()).toBe(true);
	});
	it("emits update:modelValue with the picked name", async () => {
		const w = mount(DashboardFilterBar, { props: { defs: DEFS, modelValue: { item: "" } } });
		await w.vm.pick("item", { value: "ITEM-001", label: "Widget" });
		expect(w.emitted("update:modelValue")[0][0]).toEqual({ item: "ITEM-001" });
	});
	it("emits update:labels with the display label of a picked value", async () => {
		const w = mount(DashboardFilterBar, { props: { defs: DEFS, modelValue: { item: "" } } });
		await w.vm.pick("item", { value: "ITEM-001", label: "Widget" });
		expect(w.emitted("update:labels")[0][0]).toEqual({
			item: { value: "ITEM-001", label: "Widget" },
		});
	});
	it("drops the label when the value is cleared", async () => {
		const w = mount(DashboardFilterBar, { props: { defs: DEFS, modelValue: { item: "" } } });
		await w.vm.pick("item", { value: "ITEM-001", label: "Widget" });
		await w.vm.pick("item", null);
		expect(w.emitted("update:labels")[1][0]).toEqual({});
	});
	it("does not label a field whose value changed since the pick", async () => {
		const defs = [...DEFS, { ...DEFS[0], fieldname: "other", label: "Other" }];
		const w = mount(DashboardFilterBar, {
			props: { defs, modelValue: { item: "", other: "" } },
		});
		await w.vm.pick("item", { value: "ITEM-001", label: "Widget" });
		// the page replaced item's value (a default lookup), then another field is picked
		await w.setProps({ modelValue: { item: "ITEM-009", other: "" } });
		await w.vm.pick("other", { value: "ITEM-002", label: "Gadget" });
		expect(w.emitted("update:labels")[1][0]).toEqual({
			other: { value: "ITEM-002", label: "Gadget" },
		});
	});
	it("marks a control when errors flags it", () => {
		const w = mount(DashboardFilterBar, {
			props: { defs: DEFS, modelValue: { item: "" }, errors: { item: true } },
		});
		expect(w.find("[data-error]").exists()).toBe(true);
	});
	it("reprimes a field when its options (link target) change under the same fieldname", async () => {
		const defsV1 = [
			{
				fieldname: "item",
				label: "Item",
				fieldtype: "Link",
				options: "Item",
				default: "",
				reqd: 0,
			},
			{
				fieldname: "loc",
				label: "Location",
				fieldtype: "Link",
				options: "Warehouse",
				default: "",
				reqd: 0,
			},
		];
		const w = mount(DashboardFilterBar, {
			props: { defs: defsV1, modelValue: { item: "", loc: "WH-001" } },
		});
		await flushPromises();
		searchLink.mockClear();

		// the builder re-parsed the html and "loc" now points at a different
		// DocType, same fieldname
		const defsV2 = [defsV1[0], { ...defsV1[1], options: "Company" }];
		await w.setProps({ defs: defsV2 });
		await flushPromises();

		// the old value belonged to Warehouse, not Company - cleared
		expect(w.emitted("update:modelValue").at(-1)[0]).toEqual({ item: "", loc: "" });

		// an explicit search on the retargeted control hits the NEW doctype,
		// not the stale one it was created against
		searchLink.mockClear();
		vi.useFakeTimers();
		try {
			await w.findAll("input")[1].trigger("focus");
			await vi.advanceTimersByTimeAsync(300);
		} finally {
			vi.useRealTimers();
		}
		await flushPromises();
		expect(searchLink).toHaveBeenCalledWith("Company", "", 10);
	});
	it("clears every retargeted field in ONE emit when several change together", async () => {
		const defsV1 = [
			{
				fieldname: "item",
				label: "Item",
				fieldtype: "Link",
				options: "Item",
				default: "",
				reqd: 0,
			},
			{
				fieldname: "loc",
				label: "Location",
				fieldtype: "Link",
				options: "Warehouse",
				default: "",
				reqd: 0,
			},
			{
				fieldname: "branch",
				label: "Branch",
				fieldtype: "Link",
				options: "Company",
				default: "",
				reqd: 0,
			},
		];
		const w = mount(DashboardFilterBar, {
			props: {
				defs: defsV1,
				modelValue: { item: "IT-001", loc: "WH-001", branch: "C-001" },
			},
		});
		await flushPromises();

		// "loc" and "branch" both retarget in the SAME defs change; "item"
		// keeps its DocType and value.
		const defsV2 = [
			defsV1[0],
			{ ...defsV1[1], options: "Company" },
			{ ...defsV1[2], options: "Territory" },
		];
		await w.setProps({ defs: defsV2 });
		await flushPromises();

		// a naive per-field emit would fire twice off the same stale
		// props.modelValue snapshot, and a parent that replaces its state
		// wholesale would keep only the LAST emit - un-clearing "loc" again.
		const emits = w.emitted("update:modelValue");
		expect(emits.length).toBe(1);
		expect(emits[0][0]).toEqual({ item: "IT-001", loc: "", branch: "" });
	});
	it("shows a clear button once a filter has a value, and clears it on click", async () => {
		const w = mount(DashboardFilterBar, {
			props: { defs: DEFS, modelValue: { item: "ITEM-001" } },
		});
		const clearBtn = w.find('[aria-label="Clear Item"]');
		expect(clearBtn.exists()).toBe(true);

		await clearBtn.trigger("click");
		const emits = w.emitted("update:modelValue");
		expect(emits.length).toBe(1);
		expect(emits[0][0]).toEqual({ item: "" });
	});
	it("renders no clear button when the filter has no value", () => {
		const w = mount(DashboardFilterBar, { props: { defs: DEFS, modelValue: { item: "" } } });
		expect(w.find('[aria-label="Clear Item"]').exists()).toBe(false);
	});

	it("keeps a retargeted field's value when it is the new target's own declared default", async () => {
		const v1 = {
			fieldname: "loc",
			label: "Location",
			fieldtype: "Link",
			options: "Warehouse",
		};
		const w = mount(DashboardFilterBar, {
			props: { defs: [{ ...v1, default: "WH-1" }], modelValue: { loc: "WH-1" } },
		});
		await flushPromises();
		await w.setProps({
			defs: [{ ...v1, options: "Company", default: "ACME" }],
			modelValue: { loc: "ACME" }, // the host revised both together
		});
		await flushPromises();
		expect(w.emitted("update:modelValue")).toBeUndefined();
	});

	it("shows a quiet loading hint in a field whose default is being looked up", () => {
		const w = mount(DashboardFilterBar, {
			props: { defs: DEFS, modelValue: { item: "" }, loading: { item: true } },
		});
		expect(w.find("input").attributes("placeholder")).toBe("Loading your default Item...");
		const idle = mount(DashboardFilterBar, {
			props: { defs: DEFS, modelValue: { item: "" } },
		});
		expect(idle.find("input").attributes("placeholder")).toBe("Search Item…");
	});

	describe("failed default lookup", () => {
		const failedProps = (extra = {}) => ({
			defs: DEFS,
			modelValue: { item: "" },
			failed: { item: true },
			...extra,
		});
		const byText = (w, text) => w.findAll("button").find((b) => b.text().startsWith(text));
		const retryBtn = (w) => byText(w, "Retry loading default Item");
		const clearBtn = (w) => byText(w, "Clear default for Item");
		it("says the default could not be loaded and offers Retry and Clear default", () => {
			const w = mount(DashboardFilterBar, { props: failedProps() });
			expect(w.text()).toContain("Couldn't load your default Item");
			expect(retryBtn(w).exists()).toBe(true);
			expect(clearBtn(w).exists()).toBe(true);
		});
		it("is an alert whose buttons are small", () => {
			const w = mount(DashboardFilterBar, { props: failedProps() });
			expect(w.find('[role="alert"]').text()).toContain("Couldn't load your default Item");
			expect(retryBtn(w).attributes("size")).toBe("sm");
			expect(clearBtn(w).attributes("size")).toBe("sm");
		});
		it("shows the server's reason when there is one", () => {
			const w = mount(DashboardFilterBar, {
				props: failedProps({ reasons: { item: "Link options must name a DocType." } }),
			});
			expect(w.find('[role="alert"]').text()).toContain("Link options must name a DocType.");
		});
		it("says it still could not load after a Retry failed", () => {
			const w = mount(DashboardFilterBar, {
				props: failedProps({ retryFailed: { item: true } }),
			});
			expect(w.find('[role="alert"]').text()).toContain(
				"Still couldn't load your default Item."
			);
		});
		it("shows nothing extra for a field that did not fail", () => {
			const w = mount(DashboardFilterBar, { props: failedProps({ failed: {} }) });
			expect(w.text()).not.toContain("Couldn't load");
			expect(retryBtn(w)).toBeUndefined();
		});
		it("hides the notice once a value is chosen", () => {
			const w = mount(DashboardFilterBar, {
				props: failedProps({ modelValue: { item: "ITEM-001" } }),
			});
			expect(w.text()).not.toContain("Couldn't load");
		});
		it("emits retry and clear-default, and shows Retry as loading while it runs", async () => {
			const w = mount(DashboardFilterBar, { props: failedProps({ retrying: true }) });
			expect(retryBtn(w).attributes("data-loading")).toBeDefined();
			await retryBtn(w).trigger("click");
			await clearBtn(w).trigger("click");
			expect(w.emitted("retry")).toHaveLength(1);
			expect(w.emitted("clear-default")[0]).toEqual(["item"]);
		});
	});
});
