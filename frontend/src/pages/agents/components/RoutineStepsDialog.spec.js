import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import RoutineStepsDialog from "./RoutineStepsDialog.vue";

const routine = (steps) => ({ name: "r1", title: "Weekly chase", steps });
const open = (r) => mount(RoutineStepsDialog, { props: { modelValue: true, routine: r } });

describe("RoutineStepsDialog", () => {
	it("lists each step in the plain words the server made, numbered", () => {
		const w = open(
			routine([
				{
					step_no: 1,
					step: "erp.list",
					label: "",
					words: "Find ToDo records: name.",
					calc: null,
				},
				{
					step_no: 2,
					step: "notify.owner",
					label: "",
					words: "Tell you: Done.",
					calc: null,
				},
			]),
		);
		expect(w.text()).toContain("Weekly chase");
		expect(w.find("[data-step='1']").text()).toBe("1. Find ToDo records: name.");
		expect(w.find("[data-step='2']").text()).toBe("2. Tell you: Done.");
		expect(w.find("[data-calc]").exists()).toBe(false);
	});

	it("a calculation step shows its card: name, sentence, settings and one example", () => {
		const w = open(
			routine([
				{
					step_no: 1,
					step: "code.method",
					label: "",
					words: "Calculate reorder_qty.",
					calc: {
						name: "Reorder qty",
						sentence: "How much to order.",
						settings: [{ label: "Pack size", value: 5 }],
						example: "Level 50, stock 12: order 40.",
					},
				},
			]),
		);
		const card = w.find("[data-calc]").text();
		expect(card).toContain("Reorder qty");
		expect(card).toContain("How much to order.");
		expect(card).toContain("Pack size: 5");
		expect(card).toContain("Example: Level 50, stock 12: order 40.");
	});

	it("a card with no settings or example leaves those lines out", () => {
		const w = open(
			routine([
				{
					step_no: 1,
					step: "code.method",
					label: "",
					words: "Calculate.",
					calc: {
						name: "Days overdue",
						sentence: "Days past due.",
						settings: [],
						example: "",
					},
				},
			]),
		);
		expect(w.find("[data-calc-settings]").exists()).toBe(false);
		expect(w.find("[data-calc-example]").exists()).toBe(false);
	});

	it("falls back to the label when a step has no words, and says so when there are no steps", () => {
		const w = open(
			routine([{ step_no: 1, step: "x", label: "Read invoices", words: "", calc: null }]),
		);
		expect(w.find("[data-step='1']").text()).toBe("1. Read invoices");
		expect(open(routine([])).find("[data-steps-empty]").exists()).toBe(true);
	});

	it("shows nothing while closed", () => {
		const w = mount(RoutineStepsDialog, {
			props: { modelValue: false, routine: routine([]) },
		});
		expect(w.find(".dialog").exists()).toBe(false);
	});
});
