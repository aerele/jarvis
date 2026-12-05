import { describe, expect, it } from "vitest";
import { describeSchedule, routineWhen } from "./agentRoutineWhen";

const t = (trigger, opts) => routineWhen({ trigger }, opts);

// The same table as SCHEDULE_WORDS in jarvis/tests/test_agents_builder.py: [cron, words, custom].
const TABLE = [
	["0 9 * * *", "Every day at 9:00 AM", false],
	["30 17 * * *", "Every day at 5:30 PM", false],
	["0 0 * * *", "Every day at 12:00 AM", false],
	["0 12 * * *", "Every day at 12:00 PM", false],
	["0 9 * * 1-5", "Every weekday at 9:00 AM", false],
	["0 9 * * 1", "Every Monday at 9:00 AM", false],
	["0 18 * * 5", "Every Friday at 6:00 PM", false],
	["0 8 * * 0", "Every Sunday at 8:00 AM", false],
	["0 8 * * 7", "Every Sunday at 8:00 AM", false],
	["0 * * * *", "Every hour", false],
	["*/15 * * * *", "Every 15 minutes", false],
	["*/5 * * * *", "Every 5 minutes", false],
	["* * * * *", "Every minute", false],
	["0 */2 * * *", "Every 2 hours", false],
	["0 9 1 * *", "On the 1st of every month at 9:00 AM", false],
	["0 9 2 * *", "On the 2nd of every month at 9:00 AM", false],
	["0 9 3 * *", "On the 3rd of every month at 9:00 AM", false],
	["0 9 11 * *", "On the 11th of every month at 9:00 AM", false],
	["0 9 22 * *", "On the 22nd of every month at 9:00 AM", false],
	["0 9 * 1 *", "On a custom schedule", true],
	["0 9,17 * * *", "On a custom schedule", true],
	["0 9 * * 1,3", "On a custom schedule", true],
	["5-10 * * * *", "On a custom schedule", true],
	["0 25 * * *", "On a custom schedule", true],
	["61 9 * * *", "On a custom schedule", true],
	["0 9 32 * *", "On a custom schedule", true],
	["not a schedule", "On a custom schedule", true],
	["", "On a custom schedule", true],
];

describe("describeSchedule", () => {
	it.each(TABLE)("%s -> %s", (cron, words, custom) => {
		expect(describeSchedule(cron)).toEqual({ text: words, custom });
	});

	it("reads 24-hour when asked", () => {
		expect(describeSchedule("0 17 * * *", { hour12: false }).text).toBe("Every day at 17:00");
		expect(describeSchedule("5 9 * * 1-5", { hour12: false }).text).toBe(
			"Every weekday at 09:05"
		);
	});

	it("names the time zone only when it is not the person's own", () => {
		const own = "Asia/Kolkata";
		for (const tz of ["Asia/Kolkata", "Asia/Calcutta", "", undefined]) {
			expect(describeSchedule("0 9 * * *", { tz, ownTz: own }).text).toBe(
				"Every day at 9:00 AM"
			);
		}
		expect(describeSchedule("0 9 * * *", { tz: "America/New_York", ownTz: own }).text).toBe(
			"Every day at 9:00 AM (America/New_York)"
		);
		expect(describeSchedule("0 * * * *", { tz: "America/New_York", ownTz: own }).text).toBe(
			"Every hour"
		);
		expect(describeSchedule("0 9 * * 1,3", { tz: "America/New_York", ownTz: own }).text).toBe(
			"On a custom schedule"
		);
	});
});

describe("routineWhen", () => {
	it("says it in words", () => {
		expect(t({ type: "manual" })).toBe("When you run it");
		expect(t({ type: "document_event" })).toBe("When a record changes");
		expect(t({ type: "schedule", cron: "0 8 * * *" })).toBe("Every day at 8:00 AM");
		expect(t({ type: "schedule", cron: "15 17 * * 1-5" })).toBe("Every weekday at 5:15 PM");
		expect(t({ type: "schedule", cron: "0 9 * * 1" })).toBe("Every Monday at 9:00 AM");
		expect(t({ type: "schedule", cron: "*/5 * * * *" })).toBe("Every 5 minutes");
		expect(t({ type: "schedule", cron: "0 9 * * 1,3" })).toBe("On a custom schedule");
		expect(routineWhen({})).toBe("When you run it");
	});

	it("never shows a cron string, and prefers the words the server wrote", () => {
		expect(t({ type: "schedule", cron: "0 9 * * 1,3" })).not.toMatch(/\*/);
		expect(
			t({ type: "schedule", cron: "0 9 * * *", schedule_text: "Every day at 09:00" })
		).toBe("Every day at 09:00");
	});

	it("shows the time zone only when it differs from the browser's own", () => {
		const own = Intl.DateTimeFormat().resolvedOptions().timeZone;
		const other = own === "Pacific/Auckland" ? "America/New_York" : "Pacific/Auckland";
		expect(t({ type: "schedule", cron: "0 9 * * *", timezone: own })).toBe(
			"Every day at 9:00 AM"
		);
		expect(t({ type: "schedule", cron: "0 9 * * *", timezone: other })).toBe(
			`Every day at 9:00 AM (${other})`
		);
	});
});
