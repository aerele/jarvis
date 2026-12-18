import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({
	listTemplates: vi.fn(),
	renameTemplate: vi.fn(),
	deleteTemplate: vi.fn(),
	removeTemplate: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
const router = vi.hoisted(() => ({ push: vi.fn() }));
vi.mock("vue-router", () => ({ useRouter: () => router }));
vi.mock("frappe-ui", async () => {
	const s = (await import("./components/frappeUiStubs.js")).stubs;
	return {
		...s,
		Dialog: { template: "<div />" },
		Dropdown: { props: ["options"], template: "<div class='dd'><slot /></div>" },
		FormControl: {
			props: ["modelValue", "placeholder"],
			emits: ["update:modelValue"],
			template: `<input class="fc" :placeholder="placeholder" :value="modelValue" @input="$emit('update:modelValue', $event.target.value)" />`,
		},
	};
});
vi.mock("@/components/LayoutHeader.vue", () => ({
	default: { template: "<header><slot name='left-header' /><slot name='right-header' /></header>" },
}));
vi.mock("./components/AgentSetupDialog.vue", () => ({
	default: {
		props: ["modelValue", "template"],
		template: "<div class='setup' :data-id='template && template.id' :data-name='template && template.name' />",
	},
}));
vi.mock("./components/TemplateShareDialog.vue", () => ({ default: { template: "<i />" } }));

import AgentsTemplates from "./AgentsTemplates.vue";

const card = (extra) => ({
	name: "TPL-1",
	template_id: "site.chase-1a2b",
	template_name: "Chase payments",
	summary: "Sends a reminder to each customer who has not paid.",
	origin: "Site",
	mine: true,
	by: "Kavin",
	avatar: { shape: "circle", color: "#0d9488" },
	counts: { routines: 4, stacks: 1, questions: 1, skills: 0 },
	...extra,
});
const ready = card({ name: "TPL-2", template_id: "aerele.stock", template_name: "Stock watch", origin: "Aerele", mine: false, by: "Aerele Admin" });
const mountIt = async () => {
	const w = mount(AgentsTemplates);
	await flushPromises();
	return w;
};

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	router.push.mockReset();
	api.listTemplates.mockResolvedValue([card(), ready]);
});

describe("AgentsTemplates", () => {
	it("Use opens New agent with the template picked and never opens the detail page", async () => {
		const w = await mountIt();
		await w.find("[data-template-card='TPL-1'] [data-use]").trigger("click");
		const setup = w.find(".setup");
		expect(setup.attributes("data-id")).toBe("site.chase-1a2b");
		expect(setup.attributes("data-name")).toBe("Chase payments");
		expect(router.push).not.toHaveBeenCalled();
	});

	it("a click on the card opens its detail page", async () => {
		const w = await mountIt();
		await w.find("[data-template-card='TPL-1']").trigger("click");
		expect(router.push).toHaveBeenCalledWith({ name: "AgentsTemplateDetail", params: { id: "TPL-1" } });
	});

	it("says Ready-made, never Aerele, and gives only your own cards a menu", async () => {
		const w = await mountIt();
		expect(w.text()).not.toContain("Aerele");
		expect(w.find("[data-template-card='TPL-2'] [data-maker]").text()).toBe("Ready-made");
		expect(w.find("[data-template-card='TPL-1'] [data-maker]").text()).toBe("Yours");
		expect(w.find("[data-template-card='TPL-1'] [data-more]").exists()).toBe(true);
		expect(w.find("[data-template-card='TPL-2'] [data-more]").exists()).toBe(false);
	});

	it("filters with the pills and shows the two empty states", async () => {
		api.listTemplates.mockResolvedValue([ready]);
		const w = await mountIt();
		await w.find("[data-tab='company']").trigger("click");
		expect(w.find("[data-empty]").text()).toContain("No company templates yet");
		await w.find("[data-tab='all']").trigger("click");
		await w.find("input.fc").setValue("zzz");
		expect(w.find("[data-empty]").text()).toContain('No templates match "zzz"');
		await w.find("[data-label='Clear search']").trigger("click");
		expect(w.find("[data-template-card='TPL-2']").exists()).toBe(true);
	});
});
