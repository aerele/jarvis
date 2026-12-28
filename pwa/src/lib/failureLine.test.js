import { test } from "node:test";
import assert from "node:assert/strict";
import { failureLine } from "./failureLine.js";

test("a failure line says why, with one full stop per part, and drops the reason, never the steps, when long", () => {
	const info = { headline: "Too many requests", hint: "Try again.", card: { reason: "Busy." } };
	assert.equal(failureLine(info), "Too many requests. Busy. Try again.");
	assert.equal(
		failureLine({ ...info, card: { reason: '"sender text"', quote: "sender text" } }),
		"Too many requests. Try again."
	);
	const reason = "The plan is used up. ".repeat(10).trim();
	assert.equal(failureLine({ ...info, card: { reason } }), "Too many requests. Try again.");
});

test("every failure text on the phone is built for the reader's role", async () => {
	// A call with no `admin` gives an admin the member's step ("Ask your workspace admin").
	const fs = await import("node:fs");
	for (const file of ["../views/ChatView.vue", "./notifications.js"]) {
		const src = fs.readFileSync(new URL(file, import.meta.url), "utf8");
		const calls = src.split("turnErrorInfo(").slice(1);
		assert.ok(calls.length > 0, file);
		for (const call of calls.filter((c) => !c.startsWith(")") && !/^[^)]*\bfrom\b/.test(c)))
			assert.match(
				call.slice(0, call.indexOf(");")),
				/\badmin\b/,
				`${file}: ${call.slice(0, 50)}`
			);
	}
});
