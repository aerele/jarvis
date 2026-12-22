import { test } from "node:test";
import assert from "node:assert/strict";
import { failureLine } from "./failureLine.js";

test("a failure line says why, with one full stop per part, and drops steps when long", () => {
	const info = { headline: "Too many requests", hint: "Try again.", card: { reason: "Busy." } };
	assert.equal(failureLine(info), "Too many requests. Busy. Try again.");
	assert.equal(
		failureLine({ ...info, card: { reason: '"sender text"', quote: "sender text" } }),
		"Too many requests. Try again."
	);
	const hint = "Try again. ".repeat(20).trim();
	assert.equal(failureLine({ ...info, hint }), "Too many requests. Busy.");
});
