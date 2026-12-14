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
	whatsappDeleteTemplate: vi.fn(),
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
		FeatherIcon: plain("FeatherIcon", "i"),
		Combobox: {
			name: "Combobox",
			props: ["options", "modelValue"],
			emits: ["update:modelValue", "update:query"],
			template:
				"<div class='combobox'>{{ (options.find((o) => o.value === modelValue) || {}).label }}</div>",
		},
		Button: {
			name: "Button",
			props: ["label", "tooltip", "icon", "variant", "theme", "loading"],
			emits: ["click"],
			// Icon buttons have no label, only a tooltip: find them by either.
			template: `<button :data-label="label || tooltip" @click="$emit('click', $event)"><slot /></button>`,
		},
		confirmDialog: vi.fn(),
		toast: { success: vi.fn(), error: vi.fn() },
	};
});
vi.mock("@/components/JvSpinner.vue", () => ({ default: { template: "<i />" } }));
vi.mock("@/components/settings/SettingsPane.vue", () => ({
	default: {
		props: ["error"],
		template: "<div><span class='err'>{{ error }}</span><slot /></div>",
	},
}));

vi.mock("@/components/settings/WhatsAppTemplateDialog.vue", () => ({
	default: {
		name: "WhatsAppTemplateDialog",
		props: ["modelValue", "presets"],
		template: "<i />",
	},
}));
vi.mock("@/components/settings/WhatsAppMappingDialog.vue", () => ({
	default: {
		name: "WhatsAppMappingDialog",
		props: ["modelValue", "template", "facts"],
		template: "<i />",
	},
}));
vi.mock("@/components/settings/WhatsAppTestDialog.vue", () => ({
	default: { name: "WhatsAppTestDialog", props: ["modelValue", "template"], template: "<i />" },
}));

import { confirmDialog, toast } from "frappe-ui";
import WhatsAppPane from "@/components/settings/WhatsAppPane.vue";

const idle = { available: true, accounts: [], templates: [] };
const active = {
	available: true,
	accounts: [
		{ phone_number_id: "1", display_phone_number: "+91 99999 00000", status: "Active" },
	],
	templates: [],
};
const button = (wrapper, label) => wrapper.find(`button[data-label="${label}"]`);

describe("WhatsAppPane", () => {
	let popup;
	beforeEach(() => {
		vi.useFakeTimers();
		popup = { closed: false, close: vi.fn(), location: { href: "" } };
		vi.stubGlobal("open", vi.fn(() => popup));
		toast.error.mockReset();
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
		api.whatsappConnect.mockResolvedValue({
			connect_url: "https://admin.example/whatsapp/connect?ticket=t",
		});
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		await button(wrapper, "Connect WhatsApp").trigger("click");
		// Opened inside the click, before the await, so popup blockers allow it.
		expect(window.open).toHaveBeenCalledTimes(1);
		await flushPromises();
		expect(popup.location.href).toBe("https://admin.example/whatsapp/connect?ticket=t");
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
			accounts: [
				{
					phone_number_id: "1",
					status: "Subscribed",
					last_error: "Turn off two-step verification.",
				},
			],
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
				{
					name: "ok_one",
					language: "en",
					status: "APPROVED",
					category: "UTILITY",
					components: [],
				},
				{
					name: "bad_one",
					language: "en",
					status: "REJECTED",
					category: "UTILITY",
					reason: "INVALID_FORMAT",
					components: [],
				},
			],
		});
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		expect(wrapper.findAll('button[data-label="Send test"]')).toHaveLength(1);
		expect(wrapper.text()).toContain("Invalid format");
		await button(wrapper, "Send test").trigger("click");
		expect(wrapper.findComponent({ name: "WhatsAppTestDialog" }).props("template").name).toBe(
			"ok_one",
		);
	});

	it("deletes a template only after the confirm, and shows the list admin returns", async () => {
		const one = {
			name: "old_reminder",
			language: "en",
			status: "APPROVED",
			category: "UTILITY",
			components: [],
		};
		api.whatsappStatus.mockResolvedValue({ ...active, templates: [one] });
		api.whatsappDeleteTemplate.mockResolvedValue({ templates: [] });
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		await button(wrapper, "Delete").trigger("click");
		expect(api.whatsappDeleteTemplate).not.toHaveBeenCalled();
		const hideDialog = vi.fn();
		await confirmDialog.mock.calls.at(-1)[0].onConfirm({ hideDialog });
		await flushPromises();
		expect(api.whatsappDeleteTemplate).toHaveBeenCalledWith("old_reminder:en");
		expect([hideDialog.mock.calls.length, wrapper.text().includes("old_reminder")]).toEqual([
			1,
			false,
		]);
	});

	it("says which templates still need their values mapped, and opens the mapping for one", async () => {
		const facts = [{ value: "customer", label: "Customer name" }];
		api.whatsappStatus.mockResolvedValue({
			...active,
			facts,
			templates: [
				{
					key: "mapped:en",
					name: "mapped",
					language: "en",
					status: "APPROVED",
					category: "UTILITY",
					components: [],
					use_for: "Receipt",
					ready: true,
				},
				{
					key: "unmapped:en",
					name: "unmapped",
					language: "en",
					status: "PENDING",
					category: "UTILITY",
					components: [],
					ready: false,
				},
			],
		});
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		expect(wrapper.text()).toContain("For paid invoices");
		expect(wrapper.text().match(/Values not set/g)).toHaveLength(1);
		const values = wrapper.findAll('button[data-label="Map values"]');
		expect(values).toHaveLength(2);
		await values[1].trigger("click");
		const dialog = wrapper.findComponent({ name: "WhatsAppMappingDialog" });
		expect([dialog.props("template").name, dialog.props("facts")]).toEqual([
			"unmapped",
			facts,
		]);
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

	it("shows a load failure instead of an empty pane, and does not blame the server setup", async () => {
		api.whatsappStatus.mockRejectedValue(new Error("boom"));
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		expect(wrapper.find(".err").text()).not.toBe("");
		expect(wrapper.text()).not.toContain("isn't set up");
	});

	const withCountries = {
		...active,
		default_country_code: "1",
		country_codes: [
			{ country: "Canada", code: "1" },
			{ country: "India", code: "91" },
			{ country: "United States", code: "1" },
		],
	};
	// The picker, driven through the Combobox it wraps. The click path itself was checked in a
	// real browser inside the Settings dialog.
	const shown = (wrapper) => wrapper.find(".combobox").text();
	async function choose(wrapper, country) {
		const box = wrapper.findComponent({ name: "Combobox" });
		const option = box.props("options").find((o) => o.label === country);
		box.vm.$emit("update:modelValue", option.value);
		await flushPromises();
	}

	it("shows the main country for a code that several countries share", async () => {
		api.whatsappStatus.mockResolvedValue(withCountries);
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		expect(shown(wrapper)).toBe("United States");
	});

	it("saves the code as soon as a country is picked, and keeps the country that was picked", async () => {
		api.whatsappStatus.mockResolvedValue(withCountries);
		api.whatsappSetCountryCode.mockResolvedValue({ default_country_code: "1" });
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		await choose(wrapper, "Canada");
		expect(api.whatsappSetCountryCode).toHaveBeenCalledWith("1");
		expect(shown(wrapper)).toBe("Canada");
	});

	it("finds a country by its code, and can remove the default", async () => {
		api.whatsappStatus.mockResolvedValue(withCountries);
		api.whatsappSetCountryCode.mockImplementation(async (code) => ({
			default_country_code: code,
		}));
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		await choose(wrapper, "India");
		expect(api.whatsappSetCountryCode).toHaveBeenLastCalledWith("91");
		expect(shown(wrapper)).toContain("India");
		await choose(wrapper, "No default");
		expect(api.whatsappSetCountryCode).toHaveBeenLastCalledWith("");
		expect(shown(wrapper)).toContain("No default");
	});

	it("puts the old country back when saving fails", async () => {
		api.whatsappStatus.mockResolvedValue(withCountries);
		api.whatsappSetCountryCode.mockRejectedValue(new Error("nope"));
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		await choose(wrapper, "India");
		expect(shown(wrapper)).toContain("United States");
		expect(wrapper.find(".err").text()).not.toBe("");
	});
});

describe("WhatsAppPane, more", () => {
	beforeEach(() => {
		vi.useFakeTimers();
		vi.stubGlobal("open", vi.fn(() => ({ closed: false, close: vi.fn(), location: { href: "" } })));
		Object.values(api).forEach((fn) => fn.mockReset());
		toast.error.mockReset();
		toast.success.mockReset();
	});
	afterEach(() => {
		vi.useRealTimers();
		vi.unstubAllGlobals();
	});

	it("stops waiting once setup stops with a new error, so Retry is not polled for minutes", async () => {
		const stuck = {
			available: true,
			templates: [],
			accounts: [{ phone_number_id: "1", status: "Subscribed", last_error: "Turn off two-step verification." }],
		};
		api.whatsappStatus.mockResolvedValueOnce(idle).mockResolvedValue(stuck);
		api.whatsappConnect.mockResolvedValue({ connect_url: "https://admin.example/c" });
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		await button(wrapper, "Connect WhatsApp").trigger("click");
		await flushPromises();
		await vi.advanceTimersByTimeAsync(3100);
		await flushPromises();
		expect(wrapper.text()).not.toContain("Waiting for you");
		const calls = api.whatsappStatus.mock.calls.length;
		await vi.advanceTimersByTimeAsync(30000);
		expect(api.whatsappStatus.mock.calls.length).toBe(calls);
	});

	it("keeps waiting for a second number while the first one is already Active", async () => {
		api.whatsappStatus.mockResolvedValue(active);
		api.whatsappConnect.mockResolvedValue({ connect_url: "https://admin.example/c" });
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		// The pane only offers Connect with no number; call it as "Connect again" would.
		wrapper.vm.$.setupState.connect();
		await flushPromises();
		await vi.advanceTimersByTimeAsync(3100);
		await flushPromises();
		expect(wrapper.text()).toContain("Waiting for you");
		expect(toast.success).not.toHaveBeenCalledWith("WhatsApp connected");
	});

	it("escapes a server message before it reaches the toast, which renders HTML", async () => {
		const one = { name: "old_reminder", language: "en", status: "APPROVED", category: "UTILITY", components: [] };
		api.whatsappStatus.mockResolvedValue({ ...active, templates: [one] });
		// Frappe escapes a thrown message once; errMessage decodes it back to "<img ...>".
		api.whatsappDeleteTemplate.mockRejectedValue({ messages: ["Meta said &lt;img src=x onerror=alert(1)&gt;"] });
		const wrapper = mount(WhatsAppPane);
		await flushPromises();
		await button(wrapper, "Delete").trigger("click");
		await confirmDialog.mock.calls.at(-1)[0].onConfirm({ hideDialog: vi.fn() });
		await flushPromises();
		const shown = toast.error.mock.calls.at(-1)[0];
		expect(shown).not.toContain("<img");
		expect(shown).toContain("&lt;img");
	});
});
