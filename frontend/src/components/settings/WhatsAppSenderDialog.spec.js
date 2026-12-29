import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	whatsappSearchUsers: vi.fn(),
	whatsappAddSender: vi.fn(),
	whatsappSetSenderUser: vi.fn(),
}));
vi.mock("@/api", () => api);
vi.mock("frappe-ui", () => ({
	Button: {
		props: ["label", "disabled"],
		emits: ["click"],
		template: `<button :data-label="label" :disabled="disabled" @click="$emit('click')" />`,
	},
	Combobox: {
		name: "Combobox",
		props: ["options", "modelValue", "emptyText"],
		emits: ["update:open", "update:query", "update:modelValue"],
		template: "<div />",
	},
	Dialog: {
		props: ["modelValue"],
		template:
			"<div v-if='modelValue'><slot name='body-content' /><slot name='actions' /></div>",
	},
	FormControl: {
		name: "FormControl",
		props: ["modelValue", "label"],
		emits: ["update:modelValue"],
		template: `<input :value="modelValue" @input="$emit('update:modelValue', $event.target.value)" />`,
	},
	toast: { success: vi.fn(), error: vi.fn() },
}));

import { toast } from "frappe-ui";
import WhatsAppSenderDialog from "@/components/settings/WhatsAppSenderDialog.vue";

const ravi = { name: "ravi@example.com", full_name: "Ravi" };
async function open(sender = null) {
	const wrapper = mount(WhatsAppSenderDialog, { props: { modelValue: false, sender } });
	await wrapper.setProps({ modelValue: true });
	const people = wrapper.findComponent({ name: "Combobox" });
	people.vm.$emit("update:open", true);
	await flushPromises();
	return { wrapper, people };
}
const save = (w, label) => w.find(`button[data-label="${label}"]`);

describe("WhatsAppSenderDialog", () => {
	beforeEach(() => {
		Object.values(api).forEach((fn) => fn.mockReset());
		toast.error.mockReset();
		api.whatsappSearchUsers.mockResolvedValue([ravi]);
	});

	it("adds a number for the picked person", async () => {
		const { wrapper, people } = await open();
		expect(people.props("options")).toEqual([
			{ value: ravi.name, label: "Ravi", description: ravi.name },
		]);
		expect(save(wrapper, "Add person").attributes("disabled")).toBeDefined();
		await wrapper.find("input").setValue("+91 99999 00001");
		people.vm.$emit("update:modelValue", ravi.name);
		await flushPromises();
		api.whatsappAddSender.mockResolvedValue({ senders: [] });
		await save(wrapper, "Add person").trigger("click");
		await flushPromises();
		expect(api.whatsappAddSender).toHaveBeenCalledWith({
			number: "+91 99999 00001",
			user: ravi.name,
		});
		expect(wrapper.emitted("saved")[0]).toEqual([{ senders: [] }]);
		expect(wrapper.emitted("update:modelValue").at(-1)).toEqual([false]);
	});

	it("moves a number only to someone else, and says it must be verified again", async () => {
		const sender = { number: "919999900001", user: ravi.name, full_name: "Ravi" };
		const { wrapper, people } = await open(sender);
		expect(wrapper.text()).toContain("must verify the number again");
		people.vm.$emit("update:modelValue", ravi.name);
		await flushPromises();
		expect(save(wrapper, "Change person").attributes("disabled")).toBeDefined();
		people.vm.$emit("update:modelValue", "meena@example.com");
		await flushPromises();
		api.whatsappSetSenderUser.mockRejectedValue(new Error("no"));
		await save(wrapper, "Change person").trigger("click");
		await flushPromises();
		expect(toast.error).toHaveBeenCalled();
		expect(wrapper.emitted("saved")).toBeUndefined();
	});

	it("warns about a country whose numbers WhatsApp writes in another way", async () => {
		const { wrapper } = await open();
		const hint = () =>
			wrapper.findComponent({ name: "FormControl" }).attributes("description");
		expect(hint()).toContain("with its country code");
		for (const [typed, country] of [
			["+52 55 1234 5678", "Mexico"],
			["0055 11 91234 5678", "Brazil"],
			["+54 9 11 1234 5678", "Argentina"],
		]) {
			await wrapper.find("input").setValue(typed);
			expect(hint()).toContain(country);
		}
		await wrapper.find("input").setValue("+91 99999 00001");
		expect(hint()).toContain("with its country code");
	});

	it("says when the people could not be loaded", async () => {
		api.whatsappSearchUsers.mockRejectedValue(new Error("down"));
		const { people } = await open();
		expect(people.props("emptyText")).toBe("Could not load people");
	});
});
