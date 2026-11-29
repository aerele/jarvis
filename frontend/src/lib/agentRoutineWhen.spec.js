import { describe, expect, it } from "vitest";
import { routineWhen } from "./agentRoutineWhen";

const t = (trigger) => routineWhen({ trigger });

describe("routineWhen", () => {
	it("says it in words", () => {
		expect(t({ type: "manual" })).toBe("When you run it");
		expect(t({ type: "document_event" })).toBe("When a record changes");
		expect(t({ type: "schedule", cron: "0 8 * * *" })).toBe("Every day at 8:00 am");
		expect(t({ type: "schedule", cron: "15 17 * * 1-5" })).toBe("Weekdays at 5:15 pm");
		expect(t({ type: "schedule", cron: "0 9 * * 1" })).toBe("Mondays at 9:00 am");
		expect(t({ type: "schedule", cron: "*/5 * * * *" })).toBe("On a schedule");
		expect(routineWhen({})).toBe("When you run it");
	});
});
