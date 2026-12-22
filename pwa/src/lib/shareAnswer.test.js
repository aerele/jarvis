import { test } from "node:test";
import assert from "node:assert/strict";
import { canShare, shareAnswer } from "./shareAnswer.js";

const clip = (log, fail = false) => ({
	writeText: async (t) => {
		if (fail) throw new Error("blocked");
		log.push(["copy", t]);
	},
});

test("uses the share sheet when the browser has one", async () => {
	const log = [];
	const nav = { share: async (d) => log.push(["share", d]), clipboard: clip(log) };
	assert.equal(await shareAnswer({ title: "Revenue", text: " Total: 4 " }, nav), "shared");
	assert.deepEqual(log, [["share", { title: "Revenue", text: "Total: 4" }]]);
});

test("closing the share sheet is not a failure and copies nothing", async () => {
	const log = [];
	const abort = Object.assign(new Error("x"), { name: "AbortError" });
	const nav = {
		share: async () => {
			throw abort;
		},
		clipboard: clip(log),
	};
	assert.equal(await shareAnswer({ text: "a" }, nav), "cancelled");
	assert.deepEqual(log, []);
});

test("copies when there is no share sheet, or it refuses", async () => {
	const log = [];
	assert.equal(await shareAnswer({ text: "a" }, { clipboard: clip(log) }), "copied");
	const refuse = {
		share: async () => {
			throw new Error("NotAllowed");
		},
		clipboard: clip(log),
	};
	assert.equal(await shareAnswer({ text: "b" }, refuse), "copied");
	assert.deepEqual(log, [
		["copy", "a"],
		["copy", "b"],
	]);
	assert.equal(canShare({}), false);
});

test("empty text or a blocked clipboard fails", async () => {
	assert.equal(await shareAnswer({ text: "  " }, { clipboard: clip([]) }), "failed");
	assert.equal(await shareAnswer({ text: "a" }, { clipboard: clip([], true) }), "failed");
});
