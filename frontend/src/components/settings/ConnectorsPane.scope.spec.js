import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

// The Add button under each section decides who the new connector is for.
const api = vi.hoisted(() => ({
	deleteConnector: vi.fn(),
	listConnectors: vi.fn(),
	testConnector: vi.fn(),
	updateConnector: vi.fn(),
}));
vi.mock("@/api", () => api);
vi.mock("frappe-ui", () => ({
	Checkbox: {
		name: "Checkbox",
		props: ["modelValue"],
		emits: ["update:modelValue"],
		template: `<input type="checkbox" :checked="modelValue" @change="$emit('update:modelValue', $event.target.checked)" />`,
	},
	Button: {
		name: "Button",
		props: ["label"],
		emits: ["click"],
		template: `<button :data-label="label" @click="$emit('click')">{{ label }}</button>`,
	},
	FeatherIcon: { name: "FeatherIcon", template: `<span />` },
	FormControl: {
		name: "FormControl",
		props: ["modelValue", "placeholder"],
		template: `<input />`,
	},
	TabButtons: { name: "TabButtons", props: ["buttons", "modelValue"], template: `<span />` },
	confirmDialog: vi.fn(),
	toast: { error: vi.fn(), success: vi.fn() },
}));
vi.mock("@/components/JvSpinner.vue", () => ({ default: { template: `<span />` } }));
vi.mock("@/components/settings/SettingsPane.vue", () => ({
	default: {
		name: "SettingsPane",
		template: `<div><slot name="actions" /><slot /></div>`,
	},
}));
vi.mock("@/components/settings/ConnectorRow.vue", () => ({
	default: {
		name: "ConnectorRow",
		props: ["row"],
		emits: ["test"],
		template: `<button class="row-test" :data-connected="!!row.oauth_connected" @click="$emit('test')" />`,
	},
}));
vi.mock("@/components/settings/ConnectorDirectory.vue", () => ({
	default: {
		name: "ConnectorDirectory",
		props: ["catalog"],
		emits: ["add", "add-custom", "open-settings"],
		template: `<div><button class="card" @click="$emit('add', 'GitHub')">GitHub</button><button class="settings-card" @click="$emit('open-settings', 'whatsapp')" /><span class="names">{{ (catalog || []).map((e) => e.name).join(",") }}</span></div>`,
	},
}));
vi.mock("@/components/settings/AddConnectorDialog.vue", () => ({
	default: {
		name: "AddConnectorDialog",
		props: ["modelValue", "scope", "preset", "connector"],
		template: `<div class="dialog" :data-open="modelValue" :data-scope="scope" :data-row="connector && connector.name" />`,
	},
}));

import ConnectorsPane from "./ConnectorsPane.vue";
import { useShellStore } from "@/stores/shell";

const byLabel = (wrapper, label) => wrapper.findAll(`button[data-label="${label}"]`);

async function mountPane() {
	const wrapper = mount(ConnectorsPane);
	await flushPromises();
	return wrapper;
}

// Add under Shared is the first "Add connector", Mine's is the second.
async function addFromSection(wrapper, index) {
	await byLabel(wrapper, "Add connector")[index].trigger("click");
	await wrapper.find(".card").trigger("click");
	return wrapper.find(".dialog");
}

describe("ConnectorsPane: scope of a new connector", () => {
	beforeEach(() => {
		useShellStore().settingsIntent = null;
		window.is_system_manager = true;
		window.is_jarvis_admin = false;
		api.listConnectors.mockResolvedValue({ shared: [], mine: [], catalog: [] });
	});
	afterEach(() => {
		delete window.is_system_manager;
		delete window.is_jarvis_admin;
	});

	it("Add under Shared opens the dialog with Everyone", async () => {
		const wrapper = await mountPane();
		const dialog = await addFromSection(wrapper, 0);
		expect(dialog.attributes("data-open")).toBe("true");
		expect(dialog.attributes("data-scope")).toBe("Shared");
	});

	it("Add under Mine opens the dialog with Only me", async () => {
		const wrapper = await mountPane();
		const dialog = await addFromSection(wrapper, 1);
		expect(dialog.attributes("data-scope")).toBe("Personal");
	});

	it("an app already on Mine opens that row, never a second blank one", async () => {
		window.is_system_manager = false;
		api.listConnectors.mockResolvedValue({
			shared: [],
			mine: [{ name: "row-1", preset: "GitHub", scope: "Personal", auth_method: "OAuth" }],
			catalog: [],
		});
		const wrapper = await mountPane();
		const dialog = await addFromSection(wrapper, 0);
		expect(dialog.attributes("data-open")).toBe("true");
		expect(dialog.attributes("data-row")).toBe("row-1");
	});

	it("a plain user signs in on the Shared row an admin installed", async () => {
		window.is_system_manager = false;
		const sharedRow = {
			name: "shared-gh",
			preset: "GitHub",
			scope: "Shared",
			auth_method: "OAuth",
			needs_static_client: false,
		};
		api.listConnectors.mockResolvedValue({ shared: [sharedRow], mine: [], catalog: [] });
		const wrapper = await mountPane();
		const dialog = await addFromSection(wrapper, 0);
		expect(dialog.attributes("data-row")).toBe("shared-gh");

		// Its app not registered yet: the user may still start their own row.
		api.listConnectors.mockResolvedValue({
			shared: [{ ...sharedRow, needs_static_client: true }],
			mine: [],
			catalog: [],
		});
		const fresh = await mountPane();
		const own = await addFromSection(fresh, 0);
		expect(own.attributes("data-row")).toBeUndefined();
		expect(own.attributes("data-scope")).toBe("Personal");
	});

	it("an admin under Mine starts a Personal row even if a Shared one exists", async () => {
		api.listConnectors.mockResolvedValue({
			shared: [
				{
					name: "shared-gh",
					preset: "GitHub",
					scope: "Shared",
					auth_method: "OAuth",
					needs_static_client: false,
				},
			],
			mine: [],
			catalog: [],
		});
		const wrapper = await mountPane();
		const dialog = await addFromSection(wrapper, 1);
		expect(dialog.attributes("data-row")).toBeUndefined();
		expect(dialog.attributes("data-scope")).toBe("Personal");
	});

	it("a plain user only has the Mine button and gets Only me", async () => {
		window.is_system_manager = false;
		const wrapper = await mountPane();
		expect(byLabel(wrapper, "Add connector")).toHaveLength(1);
		const dialog = await addFromSection(wrapper, 0);
		expect(dialog.attributes("data-scope")).toBe("Personal");
	});

	it("a Test that finds the sign-in revoked shows the row as not connected", async () => {
		window.is_system_manager = false;
		api.listConnectors.mockResolvedValue({
			shared: [],
			mine: [{ name: "row-1", preset: "Gmail", scope: "Personal", oauth_connected: 1 }],
			catalog: [],
		});
		api.testConnector.mockResolvedValue({
			ok: false,
			signed_out: true,
			error: { message: "The connector did not accept the sign-in." },
		});
		const wrapper = await mountPane();
		const row = wrapper.find(".row-test");
		expect(row.attributes("data-connected")).toBe("true");
		await row.trigger("click");
		await flushPromises();
		expect(wrapper.find(".row-test").attributes("data-connected")).toBe("false");
	});
});

describe("ConnectorsPane: WhatsApp card", () => {
	const metaWhatsApp = {
		name: "WhatsApp Business",
		key: "whatsapp_business",
		coming_soon: true,
	};
	beforeEach(() => {
		window.is_jarvis_admin = false;
		api.listConnectors.mockResolvedValue({ shared: [], mine: [], catalog: [metaWhatsApp] });
	});
	afterEach(() => {
		delete window.is_system_manager;
		delete window.is_jarvis_admin;
	});
	async function browse() {
		const wrapper = await mountPane();
		await byLabel(wrapper, "Add connector")[0].trigger("click");
		await flushPromises();
		return wrapper;
	}

	it("shows an admin one WhatsApp card that opens the WhatsApp settings", async () => {
		window.is_system_manager = true;
		const wrapper = await browse();
		expect(wrapper.find(".names").text()).toBe("WhatsApp");
		const store = useShellStore();
		const open = vi.spyOn(store, "openSettings").mockResolvedValue();
		await wrapper.find(".settings-card").trigger("click");
		expect(open).toHaveBeenCalledWith("whatsapp");
	});

	it("shows a plain user no WhatsApp card: they cannot open that section", async () => {
		window.is_system_manager = false;
		const wrapper = await browse();
		expect(wrapper.find(".names").text()).toBe("");
	});
});
