import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("frappe-ui", async () => (await import("../frappeUiStubs.js")).stubs);
import StepCheck from "./StepCheck.vue";

const setup = (plan) => ({
	gate: { passed: true, hard: [], fix: [], info: [] },
	routine_plan: plan,
});
const row = (extra = {}) => ({
	key: "pi",
	title: "Prepare Purchase Invoice drafts",
	enabled: true,
	when: "weekdays",
	when_words: "Weekdays at 9:30",
	when_options: [{ value: "weekdays", label: "Weekdays at 9:30" }],
	...extra,
});

describe("StepCheck routines", () => {
	it("says the time once: the Select shows it, the line under the title does not repeat it", () => {
		const w = mount(StepCheck, { props: { setup: setup([row()]) } });
		const sub = w.find("[data-routine-sub]");
		expect(sub.exists()).toBe(false);
	});

	it("a row without a time Select keeps its schedule words and condition", () => {
		const w = mount(StepCheck, {
			props: {
				setup: setup([row({ when_options: [], condition: "when a bill is saved" })]),
			},
		});
		expect(w.find("[data-routine-sub]").text()).toBe(
			"Weekdays at 9:30 · when a bill is saved"
		);
	});
});

describe("StepCheck adding to an agent", () => {
	const mine = { name: "UA-1", agent_name: "Bill helper" };
	it("names the routines the agent already has and lists only the new ones with a switch", () => {
		const w = mount(StepCheck, {
			props: {
				addTo: mine,
				setup: setup([
					row({
						key: "old",
						title: "Old routine",
						existing: "Bill helper",
						enabled: false,
					}),
					row({ key: "new", title: "New routine" }),
				]),
			},
		});
		expect(w.find("[data-plan]").text()).toContain("New routine");
		expect(w.find("[data-plan]").text()).not.toContain("Old routine");
		expect(w.find("[data-already]").text()).toContain("Already on Bill helper");
		expect(w.find("[data-already]").text()).toContain("Old routine");
		expect(w.text()).toContain("Check it, then add it to Bill helper.");
	});

	it("shows the nothing-new blocker words and no routine to switch", () => {
		const gate = {
			passed: false,
			hard: [
				{
					id: "NEW",
					ok: false,
					message: "Nothing new to add. Bill helper already does this work.",
					step: 3,
				},
			],
			fix: [],
			info: [],
		};
		const w = mount(StepCheck, {
			props: {
				addTo: mine,
				setup: { gate, routine_plan: [row({ existing: "Bill helper", enabled: false })] },
			},
		});
		expect(w.find("[data-blocker]").text()).toContain(
			"Nothing new to add. Bill helper already does this work."
		);
		expect(w.find("[data-plan]").exists()).toBe(false);
	});
});
