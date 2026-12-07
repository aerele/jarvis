import { describe, it, expect } from "vitest";
import { cronWords, templateRoutineWhen } from "./agentTemplateWhen";

// The same sentences as SCHEDULE_WORDS in jarvis/tests/test_agents_builder.py (the card's words,
// written by jarvis/agents/schedule_text.py). Change both together.
const CUSTOM = "On a custom schedule";
const SCHEDULE_WORDS = [
	["0 9 * * *", "Every day at 9:00 AM"],
	["30 17 * * *", "Every day at 5:30 PM"],
	["0 0 * * *", "Every day at 12:00 AM"],
	["0 12 * * *", "Every day at 12:00 PM"],
	["0 9 * * 1-5", "Every weekday at 9:00 AM"],
	["0 9 * * 1", "Every Monday at 9:00 AM"],
	["0 18 * * 5", "Every Friday at 6:00 PM"],
	["0 8 * * 0", "Every Sunday at 8:00 AM"],
	["0 8 * * 7", "Every Sunday at 8:00 AM"],
	["0 * * * *", "Every hour"],
	["*/15 * * * *", "Every 15 minutes"],
	["*/5 * * * *", "Every 5 minutes"],
	["* * * * *", "Every minute"],
	["0 */2 * * *", "Every 2 hours"],
	["0 9 1 * *", "On the 1st of every month at 9:00 AM"],
	["0 9 2 * *", "On the 2nd of every month at 9:00 AM"],
	["0 9 3 * *", "On the 3rd of every month at 9:00 AM"],
	["0 9 11 * *", "On the 11th of every month at 9:00 AM"],
	["0 9 22 * *", "On the 22nd of every month at 9:00 AM"],
	["0 9 * 1 *", CUSTOM],
	["0 9,17 * * *", CUSTOM],
	["0 9 * * 1,3", "Every Monday and Wednesday at 9:00 AM"],
	["0 18 * * 1,4", "Every Monday and Thursday at 6:00 PM"],
	["0 7 * * 1,3,5", "Every Monday, Wednesday and Friday at 7:00 AM"],
	["0 9 * * 1,1", CUSTOM],
	["0 9 * * 1,8", CUSTOM],
	["5-10 * * * *", CUSTOM],
	["0 25 * * *", CUSTOM],
	["61 9 * * *", CUSTOM],
	["0 9 32 * *", CUSTOM],
	["not a schedule", CUSTOM],
	["", CUSTOM],
];

describe("cronWords", () => {
	it.each(SCHEDULE_WORDS)("%s reads %s", (cron, words) => {
		expect(cronWords(cron)).toBe(words);
	});
	it("never shows a cron string", () => {
		for (const [cron] of SCHEDULE_WORDS) expect(cronWords(cron)).not.toMatch(/[*/]/);
	});
});

describe("templateRoutineWhen", () => {
	it("says a schedule in the card's words", () => {
		expect(templateRoutineWhen({ trigger: { type: "schedule", cron: "0 9 * * 1" } })).toBe(
			"Every Monday at 9:00 AM"
		);
		expect(templateRoutineWhen({ trigger: { type: "schedule", cron: "*/10 * * * *" } })).toBe(
			"Every 10 minutes"
		);
		expect(templateRoutineWhen({ trigger: { type: "schedule", cron: "1 2 3 4 5" } })).toBe(
			CUSTOM
		);
	});
	it("uses the server's own words when the trigger carries them", () => {
		expect(
			templateRoutineWhen({
				trigger: { type: "schedule", cron: "0 9 * * 1", when: "Every Monday at 09:00" },
			})
		).toBe("Every Monday at 09:00");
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
