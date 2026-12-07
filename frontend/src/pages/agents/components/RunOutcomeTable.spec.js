import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import RunOutcomeTable from "./RunOutcomeTable.vue";

const row = (extra = {}) => ({
	step: 2,
	item: 1,
	record: "ToDo",
	name: "new",
	action: "Create",
	outcome: "Would do",
	status: "would_do",
	reason: "",
	uses: "",
	...extra,
});

describe("RunOutcomeTable", () => {
	it("shows the record type, its name or new, the action and the outcome", () => {
		const w = mount(RunOutcomeTable, {
			props: { rows: [row(), row({ item: 2, name: "T-1", action: "Update" })], total: 2 },
		});
		expect(w.find("td").text()).toBe("ToDo");
		expect(w.findAll("tr[data-outcome-row]").map((r) => r.findAll("td")[1].text())).toEqual([
			"new",
			"T-1",
		]);
		expect(w.findAll("tr[data-outcome-row]").map((r) => r.findAll("td")[2].text())).toEqual([
			"Create",
			"Update",
		]);
		expect(w.find(".badge").text()).toBe("Would do");
		expect(w.find("[data-outcome-cut]").exists()).toBe(false);
	});

	it("colours set aside orange and refused red, each with its reason", () => {
		const w = mount(RunOutcomeTable, {
			props: {
				rows: [
					row({
						outcome: "Set aside",
						status: "set_aside",
						action: "Skip",
						reason: "No level.",
					}),
					row({
						item: 2,
						outcome: "Refused",
						status: "refused",
						action: "Skip",
						reason: "Not allowed.",
					}),
				],
				total: 2,
			},
		});
		expect(w.findAll(".badge").map((b) => b.attributes("data-theme"))).toEqual([
			"orange",
			"red",
		]);
		expect(w.findAll("[data-outcome-reason]").map((r) => r.text())).toEqual([
			"No level.",
			"Not allowed.",
		]);
	});

	it("shows a dash for a missing record or name and says when the rows are cut", () => {
		const w = mount(RunOutcomeTable, {
			props: { rows: [row({ record: "", name: "" })], total: 60 },
		});
		expect(w.find("td").text()).toBe("-");
		expect(w.findAll("td")[1].text()).toBe("-");
		expect(w.find("[data-outcome-cut]").text()).toBe("Showing 1 of 60");
	});

	it("names the earlier change a write uses", () => {
		const w = mount(RunOutcomeTable, {
			props: { rows: [row({ uses: "Uses the Customer made in step 3." })], total: 1 },
		});
		expect(w.find("[data-outcome-uses]").text()).toBe("Uses the Customer made in step 3.");
	});
});
