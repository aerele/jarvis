import { describe, it, expect, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

const search = vi.hoisted(() => ({ searchApprovers: vi.fn(async () => []) }));
vi.mock("@/api/agentCreation", () => search);
vi.mock("@/data/session", () => ({ session: { user: "me@x.com" } }));
vi.mock("frappe-ui", async () => ({
	...(await import("../frappeUiStubs.js")).stubs,
	Autocomplete: {
		props: ["options", "modelValue"],
		emits: ["update:modelValue"],
		template: `<button class="ac" @click="$emit('update:modelValue', options[1] || options[0])" />`,
	},
}));

import StepFlows from "./StepFlows.vue";

const step = (extra) => ({
	key: "Draft|Send|Pending",
	state: "Draft",
	action: "Send",
	next_state: "Pending",
	agent_may: "prepare",
	condition: "",
	approver: "me@x.com",
	approver_label: "Me",
	readiness: "ready",
	mine: true,
	role: "Sales User",
	back: false,
	hidden: false,
	revise: false,
	words: "",
	...extra,
});
const part = (transitions, extra) => ({
	work_part: "WP-1",
	included: true,
	doctype: "Sales Invoice",
	title: "Sales invoices",
	transitions,
	...extra,
});
const mountIt = (...parts) => mount(StepFlows, { props: { setup: { parts } } });

describe("StepFlows", () => {
	it("lists her step with a chooser, the others with their role, and never shows Notify me", () => {
		const w = mountIt(
			part([
				step({}),
				step({
					key: "Pending|Approve|Approved",
					action: "Approve",
					state: "Pending",
					next_state: "Approved",
					mine: false,
					role: "Sales Manager",
					words: "not the maker",
				}),
			])
		);
		expect(w.find("[data-mine]").exists()).toBe(true);
		expect(w.find("[data-chip=role]").text()).toBe("Sales Manager");
		expect(w.find("[data-words]").text()).toBe("not the maker");
		expect(w.find("[data-notify]").exists()).toBe(false);
		expect(w.find("[data-end]").text()).toBe("Approved");
	});

	it("says who approves, or asks for a person when the approver is missing", () => {
		expect(
			mountIt(part([step({})]))
				.find("[data-approver-line]")
				.text()
		).toContain("You approve what it prepares");
		expect(
			mountIt(part([step({ approver: "boss@x.com", approver_label: "The Boss" })]))
				.find("[data-approver-line]")
				.text()
		).toContain("The Boss approves");
		expect(
			mountIt(part([step({ approver: "" })]))
				.find("[data-approver-missing]")
				.text()
		).toContain("Pick who approves Sales invoice drafts");
		expect(
			mountIt(part([step({ agent_may: "ask" })]))
				.find("[data-approver]")
				.exists()
		).toBe(false);
	});

	it("picking a person saves them on the steps the agent prepares", async () => {
		search.searchApprovers.mockResolvedValue([{ name: "boss@x.com", full_name: "The Boss" }]);
		const w = mountIt(part([step({})]));
		await w.find("[data-change]").trigger("click");
		await w.find("[data-approver] div").trigger("focusin");
		await flushPromises();
		expect(search.searchApprovers).toHaveBeenCalledWith("", "WP-1");
		await w.find(".ac").trigger("click");
		expect(w.emitted("change").at(-1)).toEqual([
			"WP-1",
			[
				{
					key: "Draft|Send|Pending",
					agent_may: "prepare",
					approver: "boss@x.com",
					condition: "",
				},
			],
		]);
	});

	it("a step of hers that was never answered is saved as Tell me", () => {
		const w = mountIt(part([step({ agent_may: "never", approver: "" })]));
		expect(w.emitted("change")[0][1][0].agent_may).toBe("ask");
	});

	it("with several documents the first is open and one with no step for her says so", () => {
		const w = mountIt(
			part([step({})]),
			part([step({ mine: false })], {
				work_part: "WP-2",
				doctype: "Payment Entry",
				title: "Payment entries",
			})
		);
		expect(w.find("[data-flow='Sales Invoice'] ol").exists()).toBe(true);
		expect(w.find("[data-flow='Payment Entry'] ol").exists()).toBe(false);
		expect(w.findAll("[data-summary]")[1].text()).toBe("No steps for you");
	});
});
