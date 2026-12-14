import { describe, it, expect, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

const search = vi.hoisted(() => ({ searchApprovers: vi.fn(async () => []) }));
vi.mock("@/api/agentCreation", () => search);
vi.mock("frappe-ui", async () => ({
	...(await import("../frappeUiStubs.js")).stubs,
	Dropdown: { props: ["options"], template: "<span class='dd'><slot /></span>" },
	Autocomplete: {
		props: ["options", "modelValue"],
		emits: ["update:modelValue"],
		template: `<button class="ac" :data-value="modelValue && modelValue.value" @click="$emit('update:modelValue', options[1] || options[0])" />`,
	},
}));

import StepFlows from "./StepFlows.vue";

const step = (extra) => ({
	key: "Draft|Submit|Submitted",
	state: "Draft",
	action: "Submit",
	next_state: "Submitted",
	who: "",
	agent_may: "never",
	condition: "",
	approver: "",
	approver_label: "",
	readiness: "ready",
	...extra,
});
const mountIt = (t) =>
	mount(StepFlows, {
		props: { setup: { parts: [{ work_part: "WP-1", included: true, doctype: "Purchase Invoice", transitions: [t] }] } },
	});

describe("StepFlows approver", () => {
	it("asks who approves only for a step the agent prepares or asks about", () => {
		expect(mountIt(step({ agent_may: "never" })).find("[data-approver]").exists()).toBe(false);
		expect(mountIt(step({ agent_may: "prepare", approver: "me@x.com", approver_label: "Me" })).find("[data-approver]").exists()).toBe(true);
		expect(mountIt(step({ agent_may: "ask" })).find("[data-approver]").exists()).toBe(true);
	});

	it("picking a person saves them as the approver of that step", async () => {
		search.searchApprovers.mockResolvedValue([{ name: "boss@x.com", full_name: "The Boss" }]);
		const w = mountIt(step({ agent_may: "prepare" }));
		await w.find("[data-approver]").trigger("focusin");
		await flushPromises();
		await w.find(".ac").trigger("click");
		expect(w.emitted("change")[0]).toEqual([
			"WP-1",
			[{ key: "Draft|Submit|Submitted", agent_may: "prepare", approver: "boss@x.com", condition: "" }],
		]);
	});
});
