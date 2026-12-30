import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

// A Fleet one-click preset (Gmail) can sign in with the customer's own app instead.
// The card must follow what the row really signs in with, and the switch must not
// strand a Fleet sign-in or sign everyone out of a connected one.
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
	useFleetSignin: vi.fn(),
}));
vi.mock("@/api", () => api);
const confirmDialog = vi.hoisted(() => vi.fn());
const signIn = vi.hoisted(() => vi.fn());
vi.mock("@/components/settings/oauthSignin", () => ({ signIn }));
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
	confirmDialog,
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
		fleet_oauth: true,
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

async function open(props) {
	const wrapper = mount(AddConnectorDialog, {
		props: { modelValue: false, preset: "Gmail", catalog, ...props },
	});
	await wrapper.setProps({ modelValue: true });
	await flushPromises();
	return wrapper;
}

async function saveOwnApp(wrapper) {
	await byLabel(wrapper, "Use your own app instead").trigger("click");
	await wrapper.find('input[aria-label="Client ID"]').setValue("id-1");
	await wrapper.find('input[aria-label="Client secret"]').setValue("secret-1");
	await byLabel(wrapper, "Save credentials").trigger("click");
	await flushPromises();
}

describe("AddConnectorDialog: your own app on a Fleet preset", () => {
	beforeEach(() => {
		vi.clearAllMocks();
		// A new row on a Fleet preset signs in through Fleet until own details are saved.
		api.addConnector.mockResolvedValue(row({ needs_static_client: 0, fleet_signin: true }));
		api.setOauthClientCredentials.mockResolvedValue(
			row({ needs_static_client: 0, fleet_signin: false })
		);
		api.testConnector.mockResolvedValue({ ok: true, tools: [] });
	});

	it("saved details lead to that app's sign-in, not back to an empty register card", async () => {
		const wrapper = await open();
		await saveOwnApp(wrapper);
		expect(api.setOauthClientCredentials).toHaveBeenCalledWith(
			"row-1",
			"id-1",
			"secret-1",
			false
		);
		expect(byLabel(wrapper, "Connect").exists()).toBe(true);
		expect(wrapper.text()).not.toContain("Register your Gmail app once");
		// The row signs in with the saved app now, not through Fleet.
		expect(wrapper.text()).not.toContain("no app to register");
	});

	it("closing with saved details and no sign-in tells the page the row exists", async () => {
		const wrapper = await open();
		await saveOwnApp(wrapper);
		await wrapper.setProps({ modelValue: false });
		await flushPromises();
		expect(api.deleteConnector).not.toHaveBeenCalled();
		expect(wrapper.emitted("kept")).toHaveLength(1);
	});

	it("an own-app row offers Connect with that app, or one click instead", async () => {
		api.useFleetSignin.mockResolvedValue(row({ fleet_signin: true, needs_static_client: 0 }));
		const wrapper = await open({
			connector: row({ fleet_signin: false, needs_static_client: 0 }),
		});
		expect(byLabel(wrapper, "Connect").exists()).toBe(true);
		expect(wrapper.text()).not.toContain("no app to register");
		expect(byLabel(wrapper, "Use your own app instead").exists()).toBe(false);
		await byLabel(wrapper, "Use one-click sign-in instead").trigger("click");
		await flushPromises();
		expect(api.useFleetSignin).toHaveBeenCalledWith("row-1", false);
		expect(wrapper.text()).toContain("no app to register");
		expect(byLabel(wrapper, "Use your own app instead").exists()).toBe(true);
	});

	it("a switch to one click that signs others out waits for the user to confirm", async () => {
		const others = Object.assign(
			new Error("2 other people signed in to this app will be signed out."),
			{
				exc_type: "SignsOutOthersError",
			}
		);
		api.useFleetSignin
			.mockRejectedValueOnce(others)
			.mockResolvedValueOnce(row({ fleet_signin: true, needs_static_client: 0 }));
		const wrapper = await open({
			connector: row({ fleet_signin: false, needs_static_client: 0 }),
		});
		await byLabel(wrapper, "Use one-click sign-in instead").trigger("click");
		await flushPromises();
		expect(confirmDialog).toHaveBeenCalledTimes(1);
		expect(confirmDialog.mock.calls[0][0].message).toContain("2 other people");
		expect(wrapper.text()).not.toContain("no app to register");
		confirmDialog.mock.calls[0][0].onConfirm({ hideDialog: vi.fn() });
		await flushPromises();
		expect(api.useFleetSignin).toHaveBeenLastCalledWith("row-1", true);
		expect(wrapper.text()).toContain("no app to register");
	});

	it("saving own details that sign others out waits for the user to confirm", async () => {
		const others = Object.assign(
			new Error("1 other person signed in to this app will be signed out."),
			{
				exc_type: "SignsOutOthersError",
			}
		);
		api.setOauthClientCredentials.mockRejectedValueOnce(others);
		const wrapper = await open();
		await saveOwnApp(wrapper);
		expect(confirmDialog).toHaveBeenCalledTimes(1);
		expect(wrapper.text()).not.toContain(others.message); // asked, not shown as a failure
		confirmDialog.mock.calls[0][0].onConfirm({ hideDialog: vi.fn() });
		await flushPromises();
		expect(api.setOauthClientCredentials).toHaveBeenLastCalledWith(
			"row-1",
			"id-1",
			"secret-1",
			true
		);
		expect(byLabel(wrapper, "Connect").exists()).toBe(true);
	});

	it("a failed switch to one click keeps the own app and says why", async () => {
		api.useFleetSignin.mockRejectedValue(new Error("One-click sign-in is not available"));
		const wrapper = await open({
			connector: row({ fleet_signin: false, needs_static_client: 0 }),
		});
		await byLabel(wrapper, "Use one-click sign-in instead").trigger("click");
		await flushPromises();
		expect(wrapper.text()).toContain("One-click sign-in is not available");
		expect(wrapper.text()).not.toContain("no app to register");
	});

	it("the one-click link works again after the dialog closed during the switch", async () => {
		let settle;
		api.useFleetSignin.mockReturnValueOnce(new Promise((resolve) => (settle = resolve)));
		const wrapper = await open({
			connector: row({ fleet_signin: false, needs_static_client: 0 }),
		});
		await byLabel(wrapper, "Use one-click sign-in instead").trigger("click");
		await wrapper.setProps({ modelValue: false });
		await flushPromises();
		await wrapper.setProps({ modelValue: true });
		await flushPromises();
		settle(row({ fleet_signin: false, needs_static_client: 0 }));
		await flushPromises();
		api.useFleetSignin.mockResolvedValue(row({ fleet_signin: true, needs_static_client: 0 }));
		await byLabel(wrapper, "Use one-click sign-in instead").trigger("click");
		await flushPromises();
		expect(api.useFleetSignin).toHaveBeenCalledTimes(2);
	});

	it("a connected own-app row takes a Disconnect before one click", async () => {
		const wrapper = await open({
			connector: row({ fleet_signin: false, needs_static_client: 0, oauth_connected: 1 }),
		});
		const connectTab = wrapper.findAll("button").find((b) => b.text().trim() === "Connect");
		await connectTab.trigger("click");
		await flushPromises();
		expect(byLabel(wrapper, "Use one-click sign-in instead").exists()).toBe(false);
	});

	it("hides the switch while a Fleet sign-in is open", async () => {
		signIn.mockReturnValue(Object.assign(new Promise(() => {}), { cancel: vi.fn() }));
		const wrapper = await open();
		expect(byLabel(wrapper, "Use your own app instead").exists()).toBe(true);
		await byLabel(wrapper, "Connect").trigger("click");
		await flushPromises();
		expect(signIn).toHaveBeenCalled();
		expect(byLabel(wrapper, "Use your own app instead").exists()).toBe(false);
	});

	it("hides the switch on a connected Fleet row, which takes a Disconnect first", async () => {
		const wrapper = await open({
			connector: row({ fleet_signin: true, needs_static_client: 0, oauth_connected: 1 }),
		});
		// A connected row opens on Permissions; go back to the Connect step.
		const connectTab = wrapper.findAll("button").find((b) => b.text().trim() === "Connect");
		await connectTab.trigger("click");
		await flushPromises();
		expect(wrapper.text()).toContain("Connected");
		expect(byLabel(wrapper, "Use your own app instead").exists()).toBe(false);
	});

	it("switching mode drops the other mode's error", async () => {
		api.setOauthClientCredentials.mockRejectedValue(new Error("Bad client secret"));
		const wrapper = await open();
		await saveOwnApp(wrapper);
		expect(wrapper.text()).toContain("Bad client secret");
		await byLabel(wrapper, "Use one-click sign-in instead").trigger("click");
		expect(wrapper.text()).not.toContain("Bad client secret");
		expect(byLabel(wrapper, "Connect").exists()).toBe(true);
	});
});
