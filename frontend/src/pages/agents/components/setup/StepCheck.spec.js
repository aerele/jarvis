import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("frappe-ui", async () => (await import("../frappeUiStubs.js")).stubs);
import StepCheck from "./StepCheck.vue";

const setup = (plan) => ({ gate: { passed: true, hard: [], fix: [], info: [] }, routine_plan: plan });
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
			props: { setup: setup([row({ when_options: [], condition: "when a bill is saved" })]) },
		});
		expect(w.find("[data-routine-sub]").text()).toBe("Weekdays at 9:30 · when a bill is saved");
	});
});
