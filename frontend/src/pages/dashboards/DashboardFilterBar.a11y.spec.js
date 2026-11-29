import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

// The REAL frappe-ui Button: it writes its `label` prop into aria-label after the
// passed attrs, so a stubbed Button cannot show whether the notice buttons keep
// the field name in their accessible name.
vi.mock("frappe-ui", async () => ({
	Button: (await import("../../../node_modules/frappe-ui/src/components/Button/Button.vue"))
		.default,
	Autocomplete: { props: ["modelValue"], template: "<div />" },
}));
vi.mock("@/api", () => ({ searchLink: vi.fn(async () => []) }));
import DashboardFilterBar from "./DashboardFilterBar.vue";

const DEFS = [
	{ fieldname: "item", label: "Item", fieldtype: "Link", options: "Item", default: "", reqd: 0 },
	{
		fieldname: "co",
		label: "Company",
		fieldtype: "Link",
		options: "Company",
		default: "",
		reqd: 0,
	},
];

describe("DashboardFilterBar notice buttons, rendered with the real Button", () => {
	const mountFailed = () =>
		mount(DashboardFilterBar, {
			props: {
				defs: DEFS,
				modelValue: { item: "", co: "" },
				failed: { item: true, co: true },
			},
		});

	it("name each button with the field it acts on", () => {
		const names = mountFailed()
			.findAll('[role="alert"] button')
			.map((b) => b.text());
		expect(names).toEqual([
			"Retry loading default Item",
			"Clear default for Item",
			"Retry loading default Company",
			"Clear default for Company",
		]);
	});

	it("keep the short visible text; the field name is screen-reader only", () => {
		const buttons = mountFailed().findAll('[role="alert"] button');
		const hidden = buttons.map((b) => b.find(".sr-only").text());
		expect(hidden).toEqual([
			"loading default Item",
			"for Item",
			"loading default Company",
			"for Company",
		]);
		expect(buttons.map((b) => b.text().replace(b.find(".sr-only").text(), "").trim())).toEqual([
			"Retry",
			"Clear default",
			"Retry",
			"Clear default",
		]);
	});
});
