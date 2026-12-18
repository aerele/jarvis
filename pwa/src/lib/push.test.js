import { test } from "node:test";
import assert from "node:assert/strict";

// push.js imports the API client (frappe-ui) and install.js (window); only the pure
// key helpers are tested here, loaded from the source text.
import { readFileSync } from "node:fs";
const src = readFileSync(new URL("./push.js", import.meta.url), "utf8");
const helpers = src.slice(src.indexOf("export function fromBase64Url"));
const mod = await import(`data:text/javascript,${encodeURIComponent(helpers)}`);

test("fromBase64Url decodes unpadded base64url", () => {
	assert.deepEqual([...mod.fromBase64Url("AQID_w")], [1, 2, 3, 255]);
	assert.deepEqual([...mod.fromBase64Url("-_8")], [251, 255]);
});

test("sameKey compares a subscription's key with the server's", () => {
	const key = "BAEC_w";
	assert.equal(mod.sameKey(mod.fromBase64Url(key).buffer, key), true);
	assert.equal(mod.sameKey(new Uint8Array([4, 1, 2]).buffer, key), false);
	assert.equal(mod.sameKey(null, key), false);
});
