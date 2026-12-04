import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

// The permissions card follows what the user's own sign-in granted, and the admin
// (or a Personal row's owner) picks what the sign-in asks for.
const api = vi.hoisted(() => ({
	addConnector: vi.fn(),
	deleteConnector: vi.fn(),
	disconnectOauth: vi.fn(),
	oauthSigninStatus: vi.fn(),
	probeConnectorAuth: vi.fn(),
	setConnectorAllowedActions: vi.fn(),
	setOauthAccessLevel: vi.fn(),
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
		props: ["label", "variant", "size", "loading", "disabled"],
		emits: ["click"],
		template: `<button :data-label="label" :disabled="disabled" @click="$emit('click')">{{ label }}</button>`,
	},
	FormControl: {
		name: "FormControl",
		props: ["label", "modelValue", "type", "placeholder"],
		emits: ["update:modelValue"],
		template: `<input :aria-label="label || placeholder" :value="modelValue" @input="$emit('update:modelValue', $event.target.value)" />`,
	},
	Badge: { name: "Badge", props: ["label"], template: `<span>{{ label }}</span>` },
	Switch: {
		name: "Switch",
		props: ["modelValue"],
		emits: ["update:modelValue"],
		template: `<input type="checkbox" :checked="modelValue" @change="$emit('update:modelValue', $event.target.checked)" />`,
	},
	TabButtons: { name: "TabButtons", props: ["buttons", "modelValue"], template: `<span />` },
	FeatherIcon: { name: "FeatherIcon", props: ["name"], template: `<span :data-icon="name" />` },
	toast: { error: vi.fn(), success: vi.fn() },
}));

import AddConnectorDialog from "./AddConnectorDialog.vue";

const levels = [
	{ key: "read_write", label: "Read, draft and send" },
	{ key: "full", label: "Full" },
];
const gmailRow = (extra) => ({
	name: "conn-gmail",
	preset: "Gmail",
	auth_class: "static",
	auth_method: "OAuth",
	scope: "Personal",
	oauth_connected: 1,
	last_test_status: "Passed",
	access_levels: levels,
	access_level: "read_write",
	...extra,
});
const tools = [
	{ action: "search_threads", read_only: true, allowed: true, granted: true },
	{ action: "get_message", read_only: true, allowed: true, granted: false },
	{ action: "send_message", read_only: false, allowed: true, granted: true },
];

async function open(connector) {
	const wrapper = mount(AddConnectorDialog, {
		props: {
			modelValue: false,
			catalog: [{ name: "Gmail", auth: "static", accepts_key: false }],
			connector,
		},
	});
	await wrapper.setProps({ modelValue: true });
	await flushPromises();
	return wrapper;
}

async function openPermissions(wrapper) {
	const tab = wrapper.findAll("button").find((b) => b.text().includes("Permissions"));
	await tab.trigger("click");
	await flushPromises();
}

const actionLabel = (wrapper, action) =>
	wrapper.findAll("[data-perm-list] label").find((l) => l.text().includes(action));

describe("AddConnectorDialog: permissions follow the user's sign-in", () => {
	beforeEach(() => {
		vi.clearAllMocks();
		api.testConnector.mockResolvedValue({ ok: true, tools });
		api.updateConnector.mockResolvedValue(gmailRow());
	});

	it("greys out an action the sign-in did not grant, and never saves it", async () => {
		const wrapper = await open(gmailRow());
		await openPermissions(wrapper);

		const blocked = actionLabel(wrapper, "get_message");
		expect(blocked.text()).toContain("Not allowed by your sign-in");
		expect(blocked.find('input[type="checkbox"]').attributes("disabled")).toBeDefined();
		expect(blocked.find('input[type="checkbox"]').element.checked).toBe(false);
		expect(actionLabel(wrapper, "search_threads").text()).not.toContain("Not allowed");

		// "None" then "All" on Read touches only what the sign-in allows.
		const read = wrapper.find('[data-perm-section="read"]');
		await read.find('button[data-label="None"]').trigger("click");
		await read.find('button[data-label="All"]').trigger("click");
		await wrapper.find('button[data-label="Save"]').trigger("click");
		await flushPromises();
		const sent = api.setConnectorAllowedActions.mock.calls[0][1];
		expect(sent.map((a) => a.action)).toEqual(["search_threads"]);
	});

	it("lets the owner pick the access level", async () => {
		api.setOauthAccessLevel.mockResolvedValue(
			gmailRow({ access_level: "full", signin_missing_scopes: true })
		);
		const wrapper = await open(gmailRow());
		// A connected row opens on Permissions; the picker sits with the sign-in, on step 1.
		await wrapper.find(".jv-stepper__item").trigger("click");
		await flushPromises();
		const picker = wrapper.find('[data-access-level] input[aria-label="Access to ask for"]');
		expect(picker.exists()).toBe(true);
		expect(wrapper.find("[data-signin-missing]").exists()).toBe(false);

		await picker.setValue("full");
		await flushPromises();
		expect(api.setOauthAccessLevel).toHaveBeenCalledWith("conn-gmail", "full");
		// The wider level is not in this sign-in yet: offer to sign in again.
		expect(wrapper.find("[data-signin-missing]").exists()).toBe(true);
	});

	it("shows no picker on an app without access levels", async () => {
		const wrapper = await open(
			gmailRow({ access_levels: undefined, access_level: undefined })
		);
		expect(wrapper.find("[data-access-level]").exists()).toBe(false);
	});
});
