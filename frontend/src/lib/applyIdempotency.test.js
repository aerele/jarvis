import test from "node:test";
import assert from "node:assert/strict";

import { createApplyKeys, applyFingerprint } from "./applyIdempotency.js";

function counter() {
	let n = 0;
	return () => `k${++n}`;
}

test("a retry of the same payload after a lost answer reuses the key", () => {
	const keys = createApplyKeys(counter());
	const fp = applyFingerprint([{ model: "a" }], "");
	const first = keys.keyFor(fp);
	// no settle(): the reply never arrived, so the outcome is unknown
	assert.equal(keys.keyFor(fp), first);
});

test("an answered attempt ends it: the next Apply gets a fresh key", () => {
	const keys = createApplyKeys(counter());
	const fp = applyFingerprint([{ model: "a" }], "");
	const first = keys.keyFor(fp);
	keys.settle();
	assert.notEqual(keys.keyFor(fp), first);
});

test("a changed payload is a new attempt even if the last one never answered", () => {
	const keys = createApplyKeys(counter());
	const first = keys.keyFor(applyFingerprint([{ model: "a" }], ""));
	const second = keys.keyFor(applyFingerprint([{ model: "b" }], ""));
	assert.notEqual(second, first);
});

test("the preset is part of the fingerprint", () => {
	assert.notEqual(
		applyFingerprint([{ model: "a" }], "Cost-saver"),
		applyFingerprint([{ model: "a" }], "")
	);
	assert.equal(applyFingerprint([{ model: "a" }], null), applyFingerprint([{ model: "a" }], ""));
});

test("the default minted key is short enough for admin's column", () => {
	const key = createApplyKeys().keyFor("x");
	assert.match(key, /^apply-/);
	assert.ok(key.length < 100);
});

test("a gateway timeout is a lost answer, an application error is not", async () => {
	const { isGatewayLoss } = await import("./applyIdempotency.js");
	assert.equal(isGatewayLoss({ status: 504 }), true);
	assert.equal(isGatewayLoss({ status: 502 }), true);
	assert.equal(isGatewayLoss({ status: 417 }), false);
	assert.equal(isGatewayLoss({ status: 500 }), false);
	assert.equal(isGatewayLoss(null), false);
	assert.equal(isGatewayLoss({}), false);
});
