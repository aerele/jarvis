import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

// A Custom URL whose server advertises a sign-in must still let the person paste
// a key: "Use a key instead" swaps the card, and the way back names the server.
const api = vi.hoisted(() => ({
	addConnector: vi.fn(),
	deleteConnector: vi.fn(),
	disconnectOauth: vi.fn(),
	oauthSigninStatus: vi.fn(),
	probeConnectorAuth: vi.fn(),
	setConnectorAllowedActions: vi.fn(),
	setOauthClientCredentials: vi.fn(),
	testConnector: vi.fn(),
	updateConnector: vi.fn(),
}));
vi.mock("@/api", () => api);
vi.mock("@/components/settings/oauthSignin", () => ({ signIn: vi.fn() }));
vi.mock("@/components/settings/ConnectorLogo.vue", () => ({
	default: { name: "ConnectorLogo", template: `<span />` },
}));

vi.mock("frappe-ui", () => ({
	Checkbox: {
		name: "Checkbox",
		props: ["modelValue"],
		emits: ["update:modelValue"],
		template: `<input type="checkbox" :checked="modelValue" @change="$emit('update:modelValue', $event.target.checked)" />`,
	},
	Dialog: {
		name: "Dialog",
		props: ["modelValue", "options"],
		template: `<div v-if="modelValue"><slot name="body-content" /><slot name="actions" /></div>`,
	},
	Button: {
		name: "Button",
		props: [
			"label",
			"variant",
			"size",
			"loading",
			"disabled",
			"theme",
			"iconLeft",
			"iconRight",
		],
		emits: ["click"],
		template: `<button :data-label="label" :disabled="disabled" @click="$emit('click')">{{ label }}<slot /></button>`,
	},
	FormControl: {
		name: "FormControl",
		props: ["label", "modelValue", "type", "placeholder"],
		emits: ["update:modelValue"],
		template: `<input :aria-label="label" :value="modelValue" @input="$emit('update:modelValue', $event.target.value)" />`,
	},
	Badge: { name: "Badge", props: ["label"], template: `<span>{{ label }}</span>` },
	Switch: { name: "Switch", props: ["modelValue"], template: `<span />` },
	TabButtons: { name: "TabButtons", props: ["buttons", "modelValue"], template: `<span />` },
	FeatherIcon: { name: "FeatherIcon", template: `<span />` },
	toast: { error: vi.fn(), success: vi.fn() },
}));

// Editing a row on a sign-in (dcr) preset: a key row - "Use a key instead", or a
// row saved while the preset was still key-only (Intercom / Zapier before
// 2026-11-27) - must reopen on its key card, not on a "Sign in" card.
import AddConnectorDialog from "./AddConnectorDialog.vue";

const catalog = [
	{
		name: "Intercom",
		key: "intercom",
		auth: "dcr",
		category: "support",
		description: "Conversations and tickets",
		accepts_key: true,
	},
];

const row = (auth_method) => ({
	name: "conn-1",
	preset: "Intercom",
	key: "intercom",
	base_url: "https://mcp.intercom.com/mcp",
	auth_class: "dcr",
	auth_method,
	scope: "Personal",
	enabled: 1,
	actions: [],
});

async function editing(connector) {
	const wrapper = mount(AddConnectorDialog, {
		props: { modelValue: false, catalog, connector },
	});
	await wrapper.setProps({ modelValue: true });
	await flushPromises();
	return wrapper;
}

describe("AddConnectorDialog: editing a row on a dcr preset", () => {
	beforeEach(() => vi.clearAllMocks());

	it("a key row reopens on its key card", async () => {
		const wrapper = await editing(row("API Key"));
		expect(wrapper.find('input[aria-label="Key"]').exists()).toBe(true);
		expect(wrapper.text()).not.toContain("You will be sent to");
	});

	it("a legacy row with no auth_method is a key row", async () => {
		const wrapper = await editing(row(""));
		expect(wrapper.find('input[aria-label="Key"]').exists()).toBe(true);
	});

	it("a sign-in row still reopens on the sign-in card", async () => {
		const wrapper = await editing(row("OAuth"));
		expect(wrapper.find('input[aria-label="Key"]').exists()).toBe(false);
	});
});

describe("AddConnectorDialog: editing a key row on a static preset", () => {
	beforeEach(() => vi.clearAllMocks());

	const staticCatalog = [
		{ name: "Linear", key: "linear", auth: "static", category: "dev", accepts_key: false },
	];
	const staticRow = (auth_method, extra = {}) => ({
		name: "conn-2",
		preset: "Linear",
		key: "linear",
		base_url: "https://mcp.linear.app/mcp",
		auth_class: "static",
		auth_method,
		scope: "Personal",
		enabled: 1,
		needs_static_client: true,
		...extra,
	});
	async function editingStatic(connector) {
		const wrapper = mount(AddConnectorDialog, {
			props: { modelValue: false, catalog: staticCatalog, connector },
		});
		await wrapper.setProps({ modelValue: true });
		await flushPromises();
		return wrapper;
	}

	it("a key row reopens on its key card, not the register card", async () => {
		const wrapper = await editingStatic(staticRow("API Key"));
		expect(wrapper.find('input[aria-label="Key"]').exists()).toBe(true);
		expect(wrapper.find('input[aria-label="Client secret"]').exists()).toBe(false);
	});

	it("a sign-in row without a client still shows the register card", async () => {
		const wrapper = await editingStatic(staticRow("OAuth"));
		expect(wrapper.find('input[aria-label="Key"]').exists()).toBe(false);
		expect(wrapper.find('input[aria-label="Client secret"]').exists()).toBe(true);
	});
});
