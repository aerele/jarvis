import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

// Combobox itself is frappe-ui's; these tests cover what the picker feeds it and emits.
vi.mock("frappe-ui", () => ({
	Combobox: {
		name: "Combobox",
		props: ["options", "modelValue", "placeholder"],
		emits: ["update:modelValue", "update:query"],
		template: "<div><slot name='item-suffix' :item='{ value: options[1]?.value }' /></div>",
	},
}));

import CountryPicker from "@/components/settings/CountryPicker.vue";

const countries = [
	{ country: "British Indian Ocean Territory", code: "246" },
	{ country: "Heard Island and McDonald Islands", code: "" },
	{ country: "India", code: "91" },
	{ country: "Kuwait", code: "965" },
];
const box = (wrapper) => wrapper.findComponent({ name: "Combobox" });
const labels = (wrapper) =>
	box(wrapper)
		.props("options")
		.map((o) => o.label);

describe("CountryPicker", () => {
	it("offers No default first, and leaves out places without a dialling code", () => {
		const wrapper = mount(CountryPicker, { props: { countries } });
		expect(labels(wrapper)).toEqual([
			"No default",
			"British Indian Ocean Territory",
			"India",
			"Kuwait",
		]);
		expect(box(wrapper).props("modelValue")).toBe("none");
	});

	it("puts the code in each value, so a search for 91 or +91 finds India", () => {
		const wrapper = mount(CountryPicker, { props: { countries, modelValue: "India" } });
		expect(box(wrapper).props("modelValue")).toBe("India +91");
		expect(wrapper.text()).toContain("+246");
	});

	it("lists names that start with the search first", async () => {
		const wrapper = mount(CountryPicker, { props: { countries } });
		box(wrapper).vm.$emit("update:query", "Ind");
		await wrapper.vm.$nextTick();
		expect(labels(wrapper).slice(0, 3)).toEqual([
			"No default",
			"India",
			"British Indian Ocean Territory",
		]);
	});

	it("emits the country name, or an empty value for No default", () => {
		const wrapper = mount(CountryPicker, { props: { countries, modelValue: "India" } });
		box(wrapper).vm.$emit("update:modelValue", "Kuwait +965");
		box(wrapper).vm.$emit("update:modelValue", "none");
		box(wrapper).vm.$emit("update:modelValue", null);
		expect(wrapper.emitted("update:modelValue")).toEqual([["Kuwait"], [""]]);
	});
});
