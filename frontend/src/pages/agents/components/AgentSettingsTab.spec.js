import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const api = vi.hoisted(() => ({ getAgentSettings: vi.fn(), setAgentSettings: vi.fn() }));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentSettingsTab from "./AgentSettingsTab.vue";

const rows = (threshold = null) => [
	{
		key: "call_threshold",
		label: "Call above",
		type: "number",
		default: 50000,
		value: threshold,
	},
	{
		key: "tone",
		label: "Tone",
		type: "choice",
		default: "Friendly",
		value: null,
		choices: ["Friendly", "Firm"],
	},
];

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	api.getAgentSettings.mockResolvedValue(rows());
});

describe("AgentSettingsTab", () => {
	it("shows each setting with its default and reports the count", async () => {
		const w = mount(AgentSettingsTab, { props: { agent: { name: "a1" } } });
		await flushPromises();
		expect(api.getAgentSettings).toHaveBeenCalledWith("a1");
		expect(w.find("[data-setting='call_threshold'] input").element.value).toBe("50000");
		expect(w.emitted("count")[0]).toEqual([2]);
	});

	it("Save sends only the settings that changed, a number as a number", async () => {
		api.setAgentSettings.mockResolvedValue(rows(25000));
		const w = mount(AgentSettingsTab, { props: { agent: { name: "a1" } } });
		await flushPromises();
		expect(w.find("[data-label='Save']").element.disabled).toBe(true);
		await w.find("[data-setting='call_threshold'] input").setValue("25000");
		await w.find("[data-label='Save']").trigger("click");
		await flushPromises();
		expect(api.setAgentSettings).toHaveBeenCalledWith("a1", { call_threshold: 25000 });
	});
});
