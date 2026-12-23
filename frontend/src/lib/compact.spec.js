import { describe, it, expect } from "vitest";
import { parseCompactCommand, compactFailureCopy, compactOutcome } from "./compact.js";

describe("parseCompactCommand", () => {
	it("returns null for normal text", () => {
		expect(parseCompactCommand("compact the invoice")).toBeNull();
		expect(parseCompactCommand("/compactor")).toBeNull();
	});
	it("parses the bare command and a hint", () => {
		expect(parseCompactCommand("/compact")).toEqual({ hint: "" });
		expect(parseCompactCommand("  /compact keep the invoice inputs ")).toEqual({
			hint: "keep the invoice inputs",
		});
		expect(parseCompactCommand("/COMPACT: keep totals")).toEqual({ hint: "keep totals" });
	});
});

describe("compactFailureCopy", () => {
	it("maps reasons to copy", () => {
		expect(compactFailureCopy("runtime_declined")).toBe("Nothing to compact yet");
		expect(compactFailureCopy("runtime_failed")).toBe(
			"The compact step failed and gave no reason. Wait a minute, then try again."
		);
		expect(compactFailureCopy("nothing_to_compact")).toBe("Nothing new to compact yet");
		expect(compactFailureCopy("conversation_busy")).toBe(
			"A reply is in progress. Wait for it to finish, then compact."
		);
		expect(compactFailureCopy("bad_hint")).toBe("The hint cannot start with a slash");
		expect(compactFailureCopy("directive_refused")).toBe(
			"Model and runtime changes are not available in chat."
		);
		expect(compactFailureCopy("whatever")).toBe(
			"This chat was not compacted. The server gave a reason this page does not know. Try again."
		);
	});
});

describe("compactOutcome", () => {
	it("shows no-op outcomes as info and everything else as error", () => {
		expect(compactOutcome("runtime_declined")).toEqual({
			text: "Nothing to compact yet",
			type: "info",
		});
		expect(compactOutcome("nothing_to_compact").type).toBe("info");
		expect(compactOutcome("runtime_failed").type).toBe("error");
		expect(compactOutcome(undefined)).toEqual({
			text: "This chat was not compacted. The server gave a reason this page does not know. Try again.",
			type: "error",
		});
	});
});
