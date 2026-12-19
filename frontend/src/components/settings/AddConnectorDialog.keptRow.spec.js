import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

// A new row that keeps the customer's own app details but never signed in survives
// the close. The pane must hear about it, or its card offers a blank form that the
// server refuses with "You already have a Personal connector".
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
	// Closing fires after-leave, as the real Dialog does once its leave transition ends.
	Dialog: {
		name: "Dialog",
		props: ["modelValue", "options"],
		emits: ["after-leave"],
		watch: {
			modelValue(open) {
				if (!open) this.$emit("after-leave");
			},
		},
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

import AddConnectorDialog from "./AddConnectorDialog.vue";

const byLabel = (wrapper, label) => wrapper.find(`button[data-label="${label}"]`);
const catalog = [
	{
		name: "Gmail",
		key: "gmail",
		auth: "static",
		category: "mail",
		description: "Gmail",
		accepts_key: false,
	},
];
const row = (extra) => ({
	name: "row-1",
	preset: "Gmail",
	label: "Gmail",
	auth_class: "static",
	auth_method: "OAuth",
	scope: "Personal",
	...extra,
});

async function open() {
	const wrapper = mount(AddConnectorDialog, {
		props: { modelValue: false, preset: "Gmail", scope: "Personal", catalog },
	});
	await wrapper.setProps({ modelValue: true });
	await flushPromises();
	return wrapper;
}

async function close(wrapper) {
	await wrapper.setProps({ modelValue: false });
	await flushPromises();
}

describe("AddConnectorDialog: a new row kept for its own app details", () => {
	beforeEach(() => {
		vi.clearAllMocks();
		api.addConnector.mockResolvedValue(row({ needs_static_client: 1 }));
		api.setOauthClientCredentials.mockResolvedValue(row({ needs_static_client: 0 }));
	});

	it("closing with saved details and no sign-in tells the page the row exists", async () => {
		const wrapper = await open();
		await wrapper.find('input[aria-label="Client ID"]').setValue("id-1");
		await wrapper.find('input[aria-label="Client secret"]').setValue("secret-1");
		await byLabel(wrapper, "Save credentials").trigger("click");
		await flushPromises();
		expect(api.setOauthClientCredentials).toHaveBeenCalledWith(
			"row-1",
			"id-1",
			"secret-1",
			false
		);

		await close(wrapper);
		expect(api.deleteConnector).not.toHaveBeenCalled();
		expect(wrapper.emitted("kept")).toHaveLength(1);
	});

	it("closing before anything was saved announces nothing", async () => {
		const wrapper = await open();
		await close(wrapper);
		expect(api.addConnector).not.toHaveBeenCalled();
		expect(wrapper.emitted("kept")).toBeUndefined();
	});
});
