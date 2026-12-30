import test from "node:test";
import assert from "node:assert/strict";
import { errorText } from "./errorText.js";

test("errorText: a status phrase from frappe-ui never stands in for the reason", () => {
	for (const [messages, expected] of [
		[["Internal Server Error"], /^Your note was not saved\. The server crashed/],
		[["Title is required"], /^Title is required$/],
	]) {
		const e = Object.assign(new Error("x"), { status: 500, messages });
		assert.match(errorText(e, "Your note was not saved."), expected);
	}
});
