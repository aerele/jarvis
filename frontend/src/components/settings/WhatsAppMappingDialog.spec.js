import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/**
 * The mapping dialog is where a wrong guess gets corrected. If it saves the wrong order or
 * lets a variable stay empty, every invoice sent with the template carries a wrong value.
 */

const api = vi.hoisted(() => ({ whatsappSetTemplateMapping: vi.fn() }));
vi.mock("@/api", () => api);

vi.mock("frappe-ui", () => ({
	Dialog: {
		name: "Dialog",
		props: ["modelValue", "options"],
		template: "<div><slot name='body-content' /><slot name='actions' /></div>",
	},
	FormControl: {
		name: "FormControl",
		props: ["modelValue", "label", "options", "type", "description"],
		emits: ["update:modelValue"],
		template: `<label :data-label="label"><span class="desc">{{ description }}</span>
			<select :value="modelValue" @change="$emit('update:modelValue', $event.target.value)">
				<option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option>
			</select></label>`,
	},
	Button: {
		name: "Button",
		props: ["label", "variant", "loading", "disabled"],
		emits: ["click"],
		template: `<button :data-label="label" :disabled="disabled" @click="$emit('click')"><slot /></button>`,
	},
	toast: { success: vi.fn(), error: vi.fn() },
}));

import WhatsAppMappingDialog from "@/components/settings/WhatsAppMappingDialog.vue";

const FACTS = [
	{ value: "customer", label: "Customer name" },
	{ value: "invoice", label: "Invoice number" },
	{ value: "amount", label: "Amount due" },
];
const template = (over = {}) => ({
	key: "dunning:en",
	name: "dunning",
	language: "en",
	components: [
		{
			type: "BODY",
			text: "Dear {{1}}, invoice {{2}} is due.",
			example: { body_text: [["Acme", "INV-1"]] },
		},
	],
	fills: ["customer", "invoice"],
	use_for: "Reminder",
	...over,
});
const mountWith = (t) =>
	mount(WhatsAppMappingDialog, { props: { modelValue: true, template: t, facts: FACTS } });
const select = (wrapper, label) => wrapper.find(`label[data-label="${label}"] select`);

describe("WhatsAppMappingDialog", () => {
	beforeEach(() => vi.clearAllMocks());

	it("starts from the saved mapping and shows Meta's example for each value", () => {
		const wrapper = mountWith(template());
		expect(select(wrapper, "Value for {{1}}").element.value).toBe("customer");
		expect(select(wrapper, "Value for {{2}}").element.value).toBe("invoice");
		expect(select(wrapper, "Offer it first for").element.value).toBe("Reminder");
		expect(wrapper.text()).toContain("Example: INV-1");
	});

	it("saves the values in template order with the purpose, then hands back the templates", async () => {
		const saved = [{ name: "dunning" }];
		api.whatsappSetTemplateMapping.mockResolvedValue({ templates: saved });
		const wrapper = mountWith(template());
		await select(wrapper, "Value for {{2}}").setValue("amount");
		await select(wrapper, "Offer it first for").setValue("Invoice");
		await wrapper.find('button[data-label="Save"]').trigger("click");
		await flushPromises();
		expect(api.whatsappSetTemplateMapping).toHaveBeenCalledWith({
			templateKey: "dunning:en",
			useFor: "Invoice",
			fills: ["customer", "amount"],
		});
		expect(wrapper.emitted("saved")[0]).toEqual([saved]);
		expect(wrapper.emitted("update:modelValue")[0]).toEqual([false]);
	});

	it("starts empty when the saved mapping does not match the template, and cannot save until each value is chosen", async () => {
		const wrapper = mountWith(template({ fills: ["customer"] }));
		expect(select(wrapper, "Value for {{1}}").element.value).toBe("");
		expect(wrapper.find('button[data-label="Save"]').attributes("disabled")).toBeDefined();
		await select(wrapper, "Value for {{1}}").setValue("customer");
		await select(wrapper, "Value for {{2}}").setValue("invoice");
		expect(wrapper.find('button[data-label="Save"]').attributes("disabled")).toBeUndefined();
	});
});
