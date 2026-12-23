import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("frappe-ui", () => ({
	Badge: { props: ["label"], template: '<span class="badge">{{ label }}</span>' },
	Button: { props: ["label"], template: '<button class="btn">{{ label }}</button>' },
}));

import PendingCard from "./PendingCard.vue";

const card = (steps) => ({
	kind: "routine",
	title: "Supplier bills",
	agent: "a1",
	agent_name: "Bill helper",
	agent_owner: "",
	trigger: { type: "schedule", text: "Every day", schedule_text: "Every day" },
	steps,
	will: [],
	max_items: 50,
	max_model_calls: 60,
	enabled: false,
});

describe("routine card steps", () => {
	const steps = [
		"1. Read the supplier receipt: The model writes amount, bill_no from the record that started the run (values only).",
		"Find the supplier: Calculate match_supplier for the items of step 1 (text = supplier_text), as supplier.",
		"You approve the bill",
	];

	it("keeps the text of a filter as it is", async () => {
		const step = "Dues: Run the report Due: party_name, with invoice_no = SINV_001.";
		const w = mount(PendingCard, { props: { card: card([step]) } });
		await w.get("[data-step-details-toggle]").trigger("click");
		expect(w.get("[data-step-detail]").text()).toBe(
			"Run the report Due: party name, with invoice_no = SINV_001."
		);
	});

	it("shows labels as titles and hides the technical part until Show details", async () => {
		const w = mount(PendingCard, { props: { card: card(steps) } });
		const titles = w.findAll("[data-step-title]").map((t) => t.text());
		expect(titles).toEqual([
			"Read the supplier receipt",
			"Find the supplier",
			"You approve the bill",
		]);
		expect(w.text()).toContain("Steps · 3");
		expect(w.find("[data-step-detail]").exists()).toBe(false);

		await w.get("[data-step-details-toggle]").trigger("click");
		const details = w.findAll("[data-step-detail]").map((t) => t.text());
		expect(details).toHaveLength(2);
		expect(details[0]).toContain("amount, bill no from the record");
		expect(details[1]).toContain("match supplier");
		expect(w.get("[data-step-details-toggle]").text()).toBe("Hide details");
	});

	it("keeps an unlabelled step whole and offers no toggle when nothing is hidden", () => {
		const w = mount(PendingCard, {
			props: { card: card(["Find open quotations (Quotation): all of them"]) },
		});
		expect(w.get("[data-step-title]").text()).toBe(
			"Find open quotations (Quotation): all of them"
		);
		expect(w.find("[data-step-details-toggle]").exists()).toBe(false);
	});
});
