import { describe, it, expect } from "vitest";
import { templateRoutineWhen } from "./agentTemplateWhen";

describe("templateRoutineWhen", () => {
	it("reads the form's own schedules in words", () => {
		expect(templateRoutineWhen({ trigger: { type: "schedule", cron: "0 9 * * *" } })).toBe(
			"Daily · 9:00 am"
		);
		expect(
			templateRoutineWhen({ trigger: { type: "schedule", cron: "0 9 * * 1,3" } })
		).toContain("Weekly on");
		expect(
			templateRoutineWhen({ trigger: { type: "schedule", cron: "30 8 1 * *" } })
		).toContain("Monthly on the 1st");
	});
	it("keeps a cron it cannot read in a plain line", () => {
		expect(templateRoutineWhen({ trigger: { type: "schedule", cron: "*/10 * * * *" } })).toBe(
			"On a schedule: */10 * * * *"
		);
	});
	it("says a record event and a manual start in words", () => {
		expect(
			templateRoutineWhen({
				trigger: {
					type: "document_event",
					event_doctype: "Sales Invoice",
					event: "on_submit",
				},
			})
		).toBe("When a Sales Invoice is submitted");
		expect(templateRoutineWhen({ trigger: { type: "manual" } })).toBe("When you run it");
		expect(templateRoutineWhen({})).toBe("When you run it");
	});
});
