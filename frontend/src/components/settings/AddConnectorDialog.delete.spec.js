import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

// Delete in the edit dialog asks "are you sure?" in the dialog itself. Cancel
// there must keep the edit form open; the dialog closes only after the delete.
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
	// Closing fires after-leave, as the real Dialog does once its leave
	// transition ends; that is where the dialog cleans up.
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

const byLabel = (wrapper, label) => wrapper.findAll(`button[data-label="${label}"]`);
const catalog = [
	{ name: "Docs Search", key: "docs_search", auth: "open", category: "docs", description: "" },
];

async function editDialog() {
	const wrapper = mount(AddConnectorDialog, {
		props: {
			modelValue: false,
			catalog,
			connector: { name: "row-1", label: "Docs", preset: "Docs Search", scope: "Personal" },
			"onUpdate:modelValue": (v) => wrapper.setProps({ modelValue: v }),
		},
	});
	await wrapper.setProps({ modelValue: true });
	await flushPromises();
	await byLabel(wrapper, "Delete")[0].trigger("click");
	return wrapper;
}

describe("AddConnectorDialog: Delete from the edit form", () => {
	beforeEach(() => {
		vi.clearAllMocks();
		api.deleteConnector.mockResolvedValue({});
		api.testConnector.mockResolvedValue({ ok: true, tools: [] });
	});

	it("keeps the edit form open when the confirm is cancelled", async () => {
		const wrapper = await editDialog();
		await byLabel(wrapper, "Cancel")[0].trigger("click");
		await flushPromises();

		expect(wrapper.props("modelValue")).toBe(true);
		expect(api.deleteConnector).not.toHaveBeenCalled();
		expect(byLabel(wrapper, "Cancel")).toHaveLength(0);
		expect(wrapper.emitted("deleted")).toBeUndefined();
	});

	it("deletes the connector and then closes", async () => {
		const wrapper = await editDialog();
		await byLabel(wrapper, "Delete")[0].trigger("click");
		await flushPromises();

		expect(api.deleteConnector).toHaveBeenCalledWith("row-1");
		expect(wrapper.emitted("deleted")[0][0].name).toBe("row-1");
		expect(wrapper.props("modelValue")).toBe(false);
	});

	it("does not close a dialog reopened while the delete was in flight", async () => {
		let finish;
		api.deleteConnector.mockReturnValue(new Promise((resolve) => (finish = resolve)));
		const wrapper = await editDialog();
		await byLabel(wrapper, "Delete")[0].trigger("click");
		await wrapper.setProps({ modelValue: false }); // Escape mid-delete
		await wrapper.setProps({ modelValue: true }); // open a connector again
		finish({});
		await flushPromises();

		expect(wrapper.emitted("deleted")).toBeTruthy();
		expect(wrapper.props("modelValue")).toBe(true);
	});

	it("stays open when the delete fails", async () => {
		api.deleteConnector.mockRejectedValue(new Error("nope"));
		const wrapper = await editDialog();
		await byLabel(wrapper, "Delete")[0].trigger("click");
		await flushPromises();

		expect(wrapper.props("modelValue")).toBe(true);
		expect(wrapper.emitted("deleted")).toBeUndefined();
	});
});
