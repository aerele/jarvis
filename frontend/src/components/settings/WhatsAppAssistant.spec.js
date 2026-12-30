import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/**
 * The manager's side of the WhatsApp assistant. What must not break: a list the Jarvis
 * server has not accepted is never shown as done, and the code never appears here.
 */

const api = vi.hoisted(() => ({
	whatsappAssistant: vi.fn(),
	whatsappSaveAssistant: vi.fn(),
	whatsappSetSenderEnabled: vi.fn(),
	whatsappRemoveSender: vi.fn(),
	whatsappRetryPush: vi.fn(),
}));
vi.mock("@/api", () => api);
vi.mock("frappe-ui", () => {
	const plain = (name, tag = "span") => ({
		name,
		props: ["label", "theme", "name"],
		template: `<${tag} :data-label="label" :data-theme="theme"><slot /></${tag}>`,
	});
	return {
		Badge: plain("Badge"),
		FeatherIcon: plain("FeatherIcon", "i"),
		Switch: {
			name: "Switch",
			props: ["modelValue", "disabled"],
			emits: ["update:modelValue"],
			template:
				"<button role='switch' :disabled='disabled' @click=\"$emit('update:modelValue', !modelValue)\" />",
		},
		FormControl: {
			name: "FormControl",
			props: ["modelValue", "label"],
			emits: ["update:modelValue"],
			template:
				"<input :data-field='label' :value='modelValue' @input=\"$emit('update:modelValue', $event.target.value)\" />",
		},
		Button: {
			name: "Button",
			props: ["label", "tooltip", "icon", "loading", "disabled"],
			emits: ["click"],
			template: `<button :data-label="label || tooltip" :disabled="disabled" @click="$emit('click')" />`,
		},
		Dialog: {
			name: "Dialog",
			props: ["modelValue"],
			template:
				"<div v-if='modelValue' class='dialog'><slot name='body-content' /><slot name='actions' /></div>",
		},
		toast: { success: vi.fn(), error: vi.fn() },
	};
});
vi.mock("@/components/JvSpinner.vue", () => ({ default: { template: "<i class='spinner' />" } }));
vi.mock("@/components/settings/WhatsAppSenderDialog.vue", () => ({
	default: {
		name: "WhatsAppSenderDialog",
		props: ["modelValue", "sender"],
		emits: ["update:modelValue", "saved"],
		template: "<i v-if='modelValue' class='sender-dialog' />",
	},
}));

import { toast } from "frappe-ui";
import WhatsAppAssistant from "@/components/settings/WhatsAppAssistant.vue";

const ravi = {
	number: "919999900001",
	user: "ravi@example.com",
	full_name: "Ravi",
	enabled: 1,
	verified: 0,
	can_use: true,
};
const state = (over = {}) => ({
	enabled: false,
	name: "Priya",
	aliases: "",
	message_retention_days: 90,
	name_clashes: [],
	senders: [ravi],
	push: { pending: false, error: "" },
	...over,
});
const button = (w, label) => w.find(`button[data-label="${label}"]`);
const field = (w, label) => w.find(`[data-field="${label}"]`);
async function open(over) {
	api.whatsappAssistant.mockResolvedValue(state(over));
	const wrapper = mount(WhatsAppAssistant);
	await flushPromises();
	return wrapper;
}

describe("WhatsAppAssistant", () => {
	beforeEach(() => {
		Object.values(api).forEach((fn) => fn.mockReset());
		toast.success.mockReset();
		toast.error.mockReset();
	});

	it("waits, then offers Retry when it cannot load", async () => {
		api.whatsappAssistant.mockRejectedValueOnce(new Error("down")).mockResolvedValue(state());
		const wrapper = mount(WhatsAppAssistant);
		expect(wrapper.find(".spinner").exists()).toBe(true);
		await flushPromises();
		expect(wrapper.text()).toContain("Could not load the assistant.");
		await button(wrapper, "Retry").trigger("click");
		await flushPromises();
		expect(wrapper.text()).toContain("Ravi");
	});

	it("says it is an AI, and invites the manager to add the first person", async () => {
		const wrapper = await open({ senders: [] });
		expect(wrapper.text()).toContain("An AI that your team can write to");
		expect(wrapper.text()).toContain("No one can use the assistant yet.");
		await button(wrapper, "Add a person").trigger("click");
		expect(wrapper.find(".sender-dialog").exists()).toBe(true);
	});

	it.each([
		[{}, "Waiting for code", "orange"],
		[{ verified: 1 }, "Verified", "green"],
		[{ verified: 1, enabled: 0 }, "Off", "gray"],
		[{ verified: 1, can_use: false }, "No Jarvis access", "red"],
	])("shows a person %o as %s", async (over, label, theme) => {
		const wrapper = await open({ senders: [{ ...ravi, ...over }] });
		const badge = wrapper.find("[data-sender] [data-theme]");
		expect(badge.attributes("data-label")).toBe(label);
		expect(badge.attributes("data-theme")).toBe(theme);
	});

	it("shows a list the server has not accepted, and why, until a retry works", async () => {
		const wrapper = await open({ push: { pending: true, error: "admin is down" } });
		expect(wrapper.text()).toContain("does not have your latest list yet");
		expect(wrapper.text()).toContain("admin is down");
		api.whatsappRetryPush.mockResolvedValue(state());
		await button(wrapper, "Try now").trigger("click");
		await flushPromises();
		expect(wrapper.text()).not.toContain("does not have your latest list yet");
	});

	it("saves the form, keeps the switch as it was, and warns about a shared name", async () => {
		const wrapper = await open({ enabled: true });
		expect(button(wrapper, "Save changes").attributes("disabled")).toBeDefined();
		await field(wrapper, "Name").setValue("Meena");
		api.whatsappSaveAssistant.mockResolvedValue(
			state({
				enabled: true,
				name: "Meena",
				name_clashes: [{ name: "Meena", with: "User" }],
			})
		);
		await button(wrapper, "Save changes").trigger("click");
		await flushPromises();
		expect(api.whatsappSaveAssistant).toHaveBeenCalledWith({
			name: "Meena",
			aliases: "",
			days: 90,
		});
		// Not sent, so the server keeps it: a colleague may have turned it off since this pane loaded.
		expect(api.whatsappSaveAssistant.mock.calls[0][0].enabled).toBeUndefined();
		expect(wrapper.find("[data-clash]").text()).toContain("the name of a colleague");
		expect(button(wrapper, "Save changes").attributes("disabled")).toBeDefined();
	});

	it("cannot be turned on without a name", async () => {
		const wrapper = await open({ name: "" });
		expect(wrapper.find("[role=switch]").attributes("disabled")).toBeDefined();
		await field(wrapper, "Name").setValue("Priya");
		await wrapper.find("[role=switch]").trigger("click");
		expect(api.whatsappSaveAssistant).toHaveBeenCalledWith(
			expect.objectContaining({ enabled: true, name: "Priya" })
		);
	});

	it("can always be turned off, whatever is typed in the form", async () => {
		const wrapper = await open({ enabled: true });
		await field(wrapper, "Name").setValue("");
		await field(wrapper, "Other spellings").setValue("!!");
		api.whatsappSaveAssistant.mockResolvedValue(state({ enabled: false }));
		expect(wrapper.find("[role=switch]").attributes("disabled")).toBeUndefined();
		await wrapper.find("[role=switch]").trigger("click");
		await flushPromises();
		expect(api.whatsappSaveAssistant).toHaveBeenCalledWith({
			enabled: false,
			name: "Priya",
			aliases: "",
			days: 90,
		});
		expect(field(wrapper, "Other spellings").element.value).toBe("!!");
	});

	it("keeps a half-typed name when a person is turned off", async () => {
		const wrapper = await open();
		await field(wrapper, "Name").setValue("Mee");
		api.whatsappSetSenderEnabled.mockResolvedValue(
			state({ senders: [{ ...ravi, enabled: 0 }] })
		);
		await button(wrapper, "Turn off").trigger("click");
		await flushPromises();
		expect(api.whatsappSetSenderEnabled).toHaveBeenCalledWith("919999900001", false);
		expect(field(wrapper, "Name").element.value).toBe("Mee");
	});

	it("asks before it removes a person, and stays open when that fails", async () => {
		const wrapper = await open();
		await button(wrapper, "Remove").trigger("click");
		expect(api.whatsappRemoveSender).not.toHaveBeenCalled();
		const confirm = () => wrapper.find('.dialog button[data-label="Remove"]');
		api.whatsappRemoveSender.mockRejectedValueOnce(new Error("no"));
		await confirm().trigger("click");
		await flushPromises();
		expect(toast.error).toHaveBeenCalled();
		api.whatsappRemoveSender.mockResolvedValue(state({ senders: [] }));
		await confirm().trigger("click");
		await flushPromises();
		expect(wrapper.find(".dialog").exists()).toBe(false);
		expect(wrapper.text()).toContain("No one can use the assistant yet.");
	});
});
