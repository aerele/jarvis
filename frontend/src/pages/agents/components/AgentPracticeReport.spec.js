import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);
import AgentPracticeReport from "./AgentPracticeReport.vue";

const routine = (extra = {}) => ({ routine: "R1", title: "Remind", when_words: "Weekdays", enabled: 1, steps: [], ...extra });
const report = (extra = {}) => ({
	status: "done",
	purpose: {
		will: ["Purchase Invoice: prepares Submit", "Sales Invoice: prepares Submit"],
		never: ["Never pay", "Submit, pay, post or file anything without your approval"],
		asks_before: [],
		approvers: ["Accounts Manager"],
	},
	routines: [routine()],
	...extra,
});

describe("practice report", () => {
	it("draws I will and I never as one line per item", () => {
		const w = mount(AgentPracticeReport, { props: { report: report() } });
		expect(w.findAll("[data-purpose-list='I will'] li").map((l) => l.text())).toEqual([
			"Purchase Invoice: prepares Submit",
			"Sales Invoice: prepares Submit",
		]);
		expect(w.findAll("[data-purpose-list='I never'] li")).toHaveLength(2);
	});

	it("says in words why there is no mail to show", () => {
		const note = "No overdue Sales Invoice today, so nothing would be sent.";
		const w = mount(AgentPracticeReport, { props: { report: report({ routines: [routine({ note })] }) } });
		expect(w.find("[data-outcome-note]").text()).toBe(note);
		expect(w.find("[data-would-send]").exists()).toBe(false);
	});

	it("shows the first mail it would send, with its recipient", () => {
		const would_send = { to: "a@b.com", subject: "Overdue", body: "Please pay" };
		const w = mount(AgentPracticeReport, { props: { report: report({ routines: [routine({ would_send })] }) } });
		expect(w.find("[data-would-send]").text()).toContain("Would send to a@b.com: Overdue");
		expect(w.find("[data-outcome-note]").exists()).toBe(false);
	});

	it("a wrong routine offers Change rules, which asks the page to open the rules edit", async () => {
		const w = mount(AgentPracticeReport, { props: { report: report({ routines: [routine({ verdict: "wrong" })] }) } });
		await w.find("[data-change-rules]").trigger("click");
		expect(w.emitted("change")[0]).toEqual(["rules"]);
	});
});
