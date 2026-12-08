import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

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

describe("AddConnectorDialog: stacked collapsible permissions", () => {
	beforeEach(() => {
		vi.clearAllMocks();
	});

	it("renders Read access before Write access in one vertical column and toggles both sections independently", async () => {
		api.testConnector.mockResolvedValue({
			ok: true,
			tools: [
				{
					action: "list_repos",
					description: "List repositories",
					read_only: true,
					allowed: true,
				},
				{
					action: "get_repo",
					description: "Get repository details",
					read_only: true,
					allowed: true,
				},
				{
					action: "list_issues",
					description: "List issues",
					read_only: true,
					allowed: true,
				},
				{
					action: "get_issue",
					description: "Get an issue",
					read_only: true,
					allowed: true,
				},
				{
					action: "create_issue",
					description: "Open a new issue",
					read_only: false,
					allowed: false,
				},
				{
					action: "delete_issue",
					description: "Delete an issue",
					read_only: false,
					allowed: false,
					destructive: true,
				},
			],
		});

		const wrapper = mount(AddConnectorDialog, {
			props: {
				modelValue: false,
				catalog: [
					{
						name: "GitHub",
						auth: "static",
						auth_type: "oauth_static",
						accepts_key: false,
					},
				],
				connector: {
					name: "conn-gh",
					preset: "GitHub",
					auth_method: "OAuth",
					scope: "Personal",
					oauth_connected: 1,
					last_test_status: "Passed",
				},
			},
		});
		await wrapper.setProps({ modelValue: true });
		await flushPromises();

		const permsTab = wrapper.findAll("button").find((b) => b.text().includes("Permissions"));
		await permsTab.trigger("click");
		await flushPromises();

		const sections = wrapper.findAll("[data-perm-section]");
		expect(sections.map((s) => s.attributes("data-perm-section"))).toEqual(["read", "write"]);

		// Fixed-height scrollable Read+Write container keeps the outer modal still on search/toggle.
		const scrollContainer = wrapper.find("[data-perm-scroll]");
		expect(scrollContainer.classes()).toContain("h-80");
		expect(scrollContainer.classes()).toContain("overflow-y-auto");
		expect(wrapper.find("#perm-panel-read").exists()).toBe(true);
		expect(wrapper.find("#perm-panel-write").exists()).toBe(true);
		expect(wrapper.text()).toContain("list_repos");
		expect(wrapper.text()).toContain("create_issue");

		// Collapsing Read hides its list while leaving Write visible and Read's master switch untouched.
		const readToggle = sections[0].find("button[aria-expanded]");
		await readToggle.trigger("click");
		expect(readToggle.attributes("aria-expanded")).toBe("false");
		expect(wrapper.find("#perm-panel-read").exists()).toBe(false);
		expect(wrapper.find("#perm-panel-write").exists()).toBe(true);

		// Searching re-expands a collapsed section that has matching actions.
		await wrapper.find('input[aria-label="Search permissions…"]').setValue("list_repos");
		expect(wrapper.find("#perm-panel-read").exists()).toBe(true);
	});
});
