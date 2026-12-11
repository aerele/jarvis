import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/**
 * The WhatsApp pane starts the Facebook sign-in in a popup and then only WATCHES for the
 * result. Breaking that means a customer who finished connecting still sees "Connect".
 */

const api = vi.hoisted(() => ({
	whatsappStatus: vi.fn(),
	whatsappConnect: vi.fn(),
	whatsappRetrySetup: vi.fn(),
	whatsappDisconnect: vi.fn(),
	whatsappSetCountryCode: vi.fn(),
	whatsappRefreshTemplates: vi.fn(),
}));
vi.mock("@/api", () => api);

vi.mock("frappe-ui", () => {
	const plain = (name, tag = "span") => ({
		name,
		props: ["label", "theme", "variant", "loading", "modelValue", "message"],
		template: `<${tag} :data-label="label"><slot /></${tag}>`,
	});
	return {
		Badge: plain("Badge"),
		ErrorMessage: plain("ErrorMessage"),
		FormControl: plain("FormControl", "input"),
		Button: {
			name: "Button",
			props: ["label", "variant", "theme", "loading"],
			emits: ["click"],
			template: `<button :data-label="label" @click="$emit('click', $event)"><slot /></button>`,
		},
		confirmDialog: vi.fn(),
		toast: { success: vi.fn() },
	};
});
vi.mock("@/components/JvSpinner.vue", () => ({ default: { template: "<i />" } }));
vi.mock("@/components/settings/SettingsPane.vue", () => ({
	default: { props: ["error"], template: "<div><span class='err'>{{ error }}</span><slot /></div>" },
}));

vi.mock("@/components/settings/WhatsAppTemplateDialog.vue", () => ({
	default: { name: "WhatsAppTemplateDialog", props: ["modelValue", "presets"], template: "<i />" },
}));
vi.mock("@/components/settings/WhatsAppTestDialog.vue", () => ({
	default: { name: "WhatsAppTestDialog", props: ["modelValue", "template"], template: "<i />" },
}));

import WhatsAppPane from "@/components/settings/WhatsAppPane.vue";

const idle = { available: true, accounts: [], templates: [] };
const active = {
	available: true,
	accounts: [{ phone_number_id: "1", display_phone_number: "+91 99999 00000", status: "Active" }],
	templates: [],
};
const button = (wrapper, label) => wrapper.find(`button[data-label="${label}"]`);

describe("WhatsAppPane", () => {
	beforeEach(() => {
		vi.useFakeTimers();
		vi.stubGlobal("open", vi.fn());
		Object.values(api).forEach((fn) => fn.mockReset());
	});
	afterEach(() => {
		vi.useRealTimers();
		vi.unstubAllGlobals();
	});

	it("says so, and offers no Connect button, when admin has not turned WhatsApp on", async () => {
		api.whatsappStatus.mockResolvedValue({ available: false, accounts: [], templates: [] });
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		expect(wrapper.text()).toContain("isn't set up");
		expect(button(wrapper, "Connect WhatsApp").exists()).toBe(false);
	});

	it("opens the connect window, then shows the number once setup finishes", async () => {
		api.whatsappStatus.mockResolvedValueOnce(idle).mockResolvedValue(active);
		api.whatsappConnect.mockResolvedValue({ connect_url: "https://admin.example/whatsapp/connect?ticket=t" });
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		await button(wrapper, "Connect WhatsApp").trigger("click");
		await flushPromises();
		expect(window.open).toHaveBeenCalledWith(
			"https://admin.example/whatsapp/connect?ticket=t",
			expect.any(String),
			expect.any(String)
		);
		expect(wrapper.text()).toContain("Waiting for you");
		await vi.advanceTimersByTimeAsync(3100);
		await flushPromises();
		expect(wrapper.text()).toContain("+91 99999 00000");
		expect(wrapper.text()).not.toContain("Waiting for you");
	});

	it("offers Retry setup for a half-finished number and shows why it stopped", async () => {
		api.whatsappStatus.mockResolvedValue({
			available: true,
			templates: [],
			accounts: [{ phone_number_id: "1", status: "Subscribed", last_error: "Turn off two-step verification." }],
		});
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		expect(button(wrapper, "Retry setup").exists()).toBe(true);
		expect(wrapper.text()).toContain("two-step verification");
	});

	it("offers a test send only for approved templates, and shows why one was rejected", async () => {
		api.whatsappStatus.mockResolvedValue({
			...active,
			templates: [
				{ name: "ok_one", language: "en", status: "APPROVED", category: "UTILITY", components: [] },
				{ name: "bad_one", language: "en", status: "REJECTED", category: "UTILITY", reason: "INVALID_FORMAT", components: [] },
			],
		});
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		expect(wrapper.findAll('button[data-label="Send test"]')).toHaveLength(1);
		expect(wrapper.text()).toContain("INVALID_FORMAT");
		await button(wrapper, "Send test").trigger("click");
		expect(wrapper.findComponent({ name: "WhatsAppTestDialog" }).props("template").name).toBe("ok_one");
	});

	it("offers templates only once a number is active", async () => {
		api.whatsappStatus.mockResolvedValue(idle);
		const idleWrapper = mount(WhatsAppPane);
		await flushPromises();
		expect(button(idleWrapper, "New template").exists()).toBe(false);
		api.whatsappStatus.mockResolvedValue(active);
		const activeWrapper = mount(WhatsAppPane);
		await flushPromises();
		expect(button(activeWrapper, "New template").exists()).toBe(true);
	});

	it("shows a load failure instead of an empty pane", async () => {
		api.whatsappStatus.mockRejectedValue(new Error("boom"));
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		expect(wrapper.find(".err").text()).not.toBe("");
	});
});
