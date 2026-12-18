import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

// The permissions card follows what the user's own sign-in granted. The sign-in
// asks for every scope; the person allows what they want on the vendor's page.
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
const oauth = vi.hoisted(() => ({ signIn: vi.fn() }));
vi.mock("@/components/settings/oauthSignin", () => oauth);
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
		props: ["modelValue", "disabled"],
		emits: ["update:modelValue"],
		template: `<input type="checkbox" data-switch :checked="modelValue" :disabled="disabled" @change="$emit('update:modelValue', $event.target.checked)" />`,
	},
	TabButtons: { name: "TabButtons", props: ["buttons", "modelValue"], template: `<span />` },
	FeatherIcon: { name: "FeatherIcon", props: ["name"], template: `<span :data-icon="name" />` },
	toast: { error: vi.fn(), success: vi.fn() },
}));

import AddConnectorDialog from "./AddConnectorDialog.vue";

const gmailRow = (extra) => ({
	name: "conn-gmail",
	preset: "Gmail",
	auth_class: "static",
	auth_method: "OAuth",
	scope: "Personal",
	oauth_connected: 1,
	last_test_status: "Passed",
	...extra,
});
const tools = [
	{ action: "search_threads", read_only: true, allowed: true, granted: true },
	{ action: "get_message", read_only: true, allowed: true, granted: false },
	{ action: "send_message", read_only: false, allowed: true, granted: true },
];

// The dialog reads the admin flag when it mounts.
async function open(connector, { admin = false } = {}) {
	window.is_system_manager = admin;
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

	it("lets an admin set a Shared row's actions whatever their own sign-in granted", async () => {
		// Each user's call is checked against that user's own sign-in, so on a
		// Shared row the admin's grant only informs.
		const wrapper = await open(gmailRow({ scope: "Shared" }), { admin: true });
		await openPermissions(wrapper);

		const action = actionLabel(wrapper, "get_message");
		const box = action.find('input[type="checkbox"]');
		expect(action.find("[data-not-granted]").exists()).toBe(false);
		expect(box.attributes("disabled")).toBeUndefined();
		expect(box.element.checked).toBe(true);

		await box.setValue(false);
		await wrapper.find('button[data-label="Save"]').trigger("click");
		await flushPromises();
		const sent = api.setConnectorAllowedActions.mock.calls[0][1];
		expect(sent).toEqual([{ action: "get_message", allowed: false }]);
	});

	it("shows a plain user the Shared policy read-only, with who blocked each action", async () => {
		api.testConnector.mockResolvedValue({
			ok: true,
			tools: [
				{ action: "search_threads", read_only: true, allowed: true, granted: true },
				{ action: "get_message", read_only: true, allowed: true, granted: false },
				{ action: "list_labels", read_only: true, allowed: false, granted: true },
				{ action: "send_message", read_only: false, allowed: false, granted: false },
			],
		});
		const wrapper = await open(gmailRow({ scope: "Shared" }));
		await openPermissions(wrapper);

		const badges = (action) => {
			const label = actionLabel(wrapper, action);
			return {
				admin: label.find("[data-admin-off]").exists(),
				grant: label.find("[data-not-granted]").exists(),
				on: label.find('input[type="checkbox"]').element.checked,
				disabled:
					label.find('input[type="checkbox"]').attributes("disabled") !== undefined,
			};
		};
		expect(badges("search_threads")).toEqual({
			admin: false,
			grant: false,
			on: true,
			disabled: true,
		});
		expect(badges("get_message")).toEqual({
			admin: false,
			grant: true,
			on: false,
			disabled: true,
		});
		expect(badges("list_labels")).toEqual({
			admin: true,
			grant: false,
			on: false,
			disabled: true,
		});
		expect(badges("send_message")).toEqual({
			admin: true,
			grant: true,
			on: false,
			disabled: true,
		});
		expect(actionLabel(wrapper, "get_message").text()).toContain(
			"Not allowed by your sign-in"
		);
		expect(actionLabel(wrapper, "list_labels").text()).toContain("Turned off by your admin");

		expect(wrapper.find("[data-admin-policy]").exists()).toBe(true);
		expect(
			wrapper.find('[data-perm-section="read"] input[data-switch]').attributes("disabled")
		).toBeDefined();
		expect(wrapper.find('button[data-label="Save"]').exists()).toBe(false);
		expect(wrapper.find('button[data-label="Delete"]').exists()).toBe(false);
		await wrapper.find('button[data-label="Close"]').trigger("click");
		expect(wrapper.emitted("update:modelValue").at(-1)).toEqual([false]);
		expect(api.setConnectorAllowedActions).not.toHaveBeenCalled();
	});

	it("disables the switch of a section the sign-in allowed nothing in", async () => {
		api.testConnector.mockResolvedValue({
			ok: true,
			tools: tools.map((t) => (t.read_only ? { ...t, granted: false } : t)),
		});
		const wrapper = await open(gmailRow());
		await openPermissions(wrapper);
		const sw = (key) => wrapper.find(`[data-perm-section="${key}"] input[data-switch]`);
		expect(sw("read").attributes("disabled")).toBeDefined();
		expect(sw("read").element.checked).toBe(false);
		expect(sw("write").attributes("disabled")).toBeUndefined();
	});

	it("offers to sign in again when the sign-in left actions out", async () => {
		const wrapper = await open(gmailRow({ signin_missing_scopes: true }));
		// A connected row opens on Permissions; the note sits with the sign-in, on step 1.
		await wrapper.find(".jv-stepper__item").trigger("click");
		await flushPromises();
		const note = wrapper.find("[data-signin-missing]");
		expect(note.exists()).toBe(true);
		expect(note.find('button[data-label="Sign in again"]').exists()).toBe(true);
	});

	it("says where to fix an own app that cannot offer the missing actions", async () => {
		const noteFor = async (row) => {
			const wrapper = await open(gmailRow({ signin_missing_scopes: true, ...row }));
			await wrapper.find(".jv-stepper__item").trigger("click");
			await flushPromises();
			return wrapper.find("[data-signin-missing] p").text();
		};
		// Who can set up the app is told where; anyone else, whom to ask.
		expect(await noteFor({})).toContain("add them to your app's OAuth consent screen first");
		expect(await noteFor({ scope: "Shared" })).toContain(
			"ask your admin to add them to the app"
		);
		// Fleet's app always offers its scopes: signing in again is the whole fix.
		expect(await noteFor({ fleet_signin: true })).toBe(
			"Your sign-in did not allow some of this app's actions. Sign in again to allow them."
		);
	});

	it("goes back to Connect when the provider revoked the sign-in", async () => {
		api.testConnector.mockResolvedValue({
			ok: false,
			signed_out: true,
			error: { code: "http_error", message: "The connector did not accept the sign-in." },
		});
		const wrapper = await open(gmailRow({ signin_missing_scopes: true }));
		await openPermissions(wrapper);
		expect(wrapper.text()).toContain("The connector did not accept the sign-in.");
		expect(wrapper.find('button[data-label="Try again"]').exists()).toBe(true);
		expect(wrapper.find("[data-signin-missing]").exists()).toBe(false);
		expect(wrapper.find("[data-perm-list]").exists()).toBe(false);
	});

	it("updates the note from each test result, not the row it opened with", async () => {
		// Opened before a partial sign-in finished: the test result knows better.
		api.testConnector.mockResolvedValue({ ok: true, tools, signin_missing_scopes: true });
		const wrapper = await open(gmailRow({ signin_missing_scopes: false }));
		await openPermissions(wrapper);
		await wrapper.find(".jv-stepper__item").trigger("click");
		await flushPromises();
		expect(wrapper.find("[data-signin-missing]").exists()).toBe(true);

		// "Sign in again" and allow everything: the test after the sign-in clears it.
		api.testConnector.mockResolvedValue({ ok: true, tools, signin_missing_scopes: false });
		oauth.signIn.mockReturnValue(
			Object.assign(Promise.resolve({ status: "connected" }), { cancel: vi.fn() })
		);
		await wrapper
			.find('[data-signin-missing] button[data-label="Sign in again"]')
			.trigger("click");
		await flushPromises();
		expect(api.testConnector).toHaveBeenCalledTimes(2);
		// The sign-in moved on to Permissions; the note lives on step 1.
		await wrapper.find(".jv-stepper__item").trigger("click");
		await flushPromises();
		expect(wrapper.find("[data-signin-missing]").exists()).toBe(false);
	});

	it("shows why a sign-in again failed, and keeps the sign-in", async () => {
		const wrapper = await open(gmailRow({ signin_missing_scopes: true }));
		await wrapper.find(".jv-stepper__item").trigger("click");
		await flushPromises();
		oauth.signIn.mockReturnValue(
			Object.assign(Promise.resolve({ status: "error", message: "Access was denied." }), {
				cancel: vi.fn(),
			})
		);
		await wrapper
			.find('[data-signin-missing] button[data-label="Sign in again"]')
			.trigger("click");
		await flushPromises();
		expect(wrapper.find("[data-connected-error]").text()).toBe("Access was denied.");
		expect(wrapper.find("[data-signin-missing]").exists()).toBe(true);
	});

	it("shows why a Disconnect failed", async () => {
		api.disconnectOauth.mockRejectedValue(new Error("Server is down."));
		const wrapper = await open(gmailRow());
		await wrapper.find(".jv-stepper__item").trigger("click");
		await flushPromises();
		await wrapper.find('button[data-label="Disconnect"]').trigger("click");
		await flushPromises();
		expect(wrapper.find("[data-connected-error]").exists()).toBe(true);
		expect(wrapper.find('button[data-label="Disconnect"]').exists()).toBe(true);
	});

	it("drops a Test result that lands after the dialog moved to another row", async () => {
		let answerX;
		api.testConnector.mockImplementationOnce(() => new Promise((r) => (answerX = r)));
		const wrapper = await open(gmailRow({ name: "conn-x" }));
		await wrapper.setProps({ modelValue: false });
		await wrapper.setProps({ connector: gmailRow({ name: "conn-y" }), modelValue: true });
		await flushPromises();
		await openPermissions(wrapper);

		answerX({
			ok: false,
			signed_out: true,
			error: { code: "http_error", message: "Row X was revoked." },
		});
		await flushPromises();
		expect(wrapper.text()).not.toContain("Row X was revoked.");
		expect(wrapper.find("[data-perm-list]").exists()).toBe(true);
	});

	it("shows no note when the sign-in allowed everything", async () => {
		const wrapper = await open(gmailRow({ signin_missing_scopes: false }));
		await wrapper.find(".jv-stepper__item").trigger("click");
		await flushPromises();
		expect(wrapper.find("[data-signin-missing]").exists()).toBe(false);
		expect(wrapper.find("[data-access-level]").exists()).toBe(false);
	});

	it("opens a Shared sign-in row at sign-in when only the admin's test passed", async () => {
		// last_test_status is the row's, so it can be the admin's. This user has not
		// signed in: no test runs, and no "Connect this app first" error shows.
		const wrapper = await open(gmailRow({ scope: "Shared", oauth_connected: 0 }));
		expect(api.testConnector).not.toHaveBeenCalled();
		expect(wrapper.text()).not.toContain("Connect this app first");
	});
});
