import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("frappe-ui", async () => (await import("../frappeUiStubs.js")).stubs);
import StepReadYou from "./StepReadYou.vue";

const profile = (extra = {}) => ({
	looked_up_at: "2026-12-15 10:00:00",
	full_name: "Kavin Demo",
	org: { roles: ["Accounts User"], employee: null },
	activity: {
		days: 90,
		doctypes: {},
		time: { active_days: 63, minutes_per_day: 100, days: 90 },
	},
	...extra,
});

describe("StepReadYou", () => {
	it("without an employee record shows her name and no 'not found' line", () => {
		const w = mount(StepReadYou, { props: { setup: { profile: profile() } } });
		expect(w.find("[data-person]").text()).toContain("Kavin Demo");
		expect(w.text()).not.toContain("employee record");
	});

	it("says the active time with its days and how it is counted", () => {
		const w = mount(StepReadYou, { props: { setup: { profile: profile() } } });
		const row = w.find("[data-row='time']").text();
		expect(row).toContain("About 1 h 40 min a day");
		expect(row).toContain("on 63 of the last 90 days");
		expect(w.find("[data-time-how]").exists()).toBe(true);
	});

	it("sums her roles up as a few ERPNext areas and opens the full list on request", async () => {
		const roles = Array.from({ length: 48 }, (_, i) => `Role ${i}`);
		const areas = ["Accounts", "Stock", "Selling", "Buying", "HR", "Projects"];
		const w = mount(StepReadYou, {
			props: { setup: { profile: profile({ org: { roles, areas, employee: null } }) } },
		});
		expect(w.find("[data-row='roles']").text()).toContain(
			"Accounts, Stock, Selling, Buying + 2 more"
		);
		expect(w.find("[data-row='roles']").text()).not.toContain("Role 7");
		expect(w.find("[data-roles-all]").exists()).toBe(false);
		const toggle = w.find("[data-roles-toggle]");
		expect(toggle.attributes("data-label") || toggle.text()).toContain("See all 48 roles");
		await toggle.trigger("click");
		expect(w.find("[data-roles-all]").text()).toContain("Role 7");
		expect(w.find("[data-row='time']").exists()).toBe(true);
	});
});
