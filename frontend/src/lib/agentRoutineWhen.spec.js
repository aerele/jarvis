import { describe, it, expect } from "vitest";
import { routineWhen } from "./agentRoutineWhen";

const t = (trigger) => routineWhen({ trigger });

describe("routineWhen", () => {
	it("says what the server says, for every kind", () => {
		expect(t({ type: "document_event", when: "When a Sales Invoice is created" })).toBe(
			"When a Sales Invoice is created"
		);
		expect(t({ type: "schedule", when: "Every day at 9:00 AM" })).toBe("Every day at 9:00 AM");
		expect(t({ type: "webhook", when: "When its web address is called" })).toBe(
			"When its web address is called"
		);
	});

	it("never says a record changes for a created record", () => {
		expect(t({ type: "document_event", when: "When a Task is created" })).not.toContain(
			"changes"
		);
	});

	it("falls back for an older server", () => {
		expect(t({ type: "schedule", schedule_text: "Every hour" })).toBe("Every hour");
		expect(routineWhen({})).toBe("When you run it");
		expect(t({ type: "manual" })).toBe("When you run it");
	});
});
