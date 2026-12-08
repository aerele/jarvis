import { test } from "node:test";
import assert from "node:assert/strict";
import {
	canSendAgain,
	newestAssistantKey,
	sendAgainBlocked,
	sendAgainOutcome,
} from "./sendAgain.js";

const restarted = { code: "restarted", retryable: true };
const items = [
	{ type: "user", key: "u1", msg: {} },
	{ type: "assistant", key: "a1", msg: {}, err: restarted },
	{ type: "user", key: "u2", msg: {} },
	{ type: "assistant", key: "a2", msg: {}, err: restarted },
	{ type: "assistant", key: "t-orphan", msg: null },
];

test("only the newest reply offers Send again, and only for a restart cut", () => {
	const newest = newestAssistantKey(items);
	assert.equal(newest, "a2");
	assert.equal(canSendAgain(items[3], newest), true);
	assert.equal(canSendAgain(items[1], newest), false);
	assert.equal(
		canSendAgain({ ...items[3], err: { code: "gateway", retryable: true } }, newest),
		false
	);
	assert.equal(
		canSendAgain({ ...items[3], err: { ...restarted, retryable: false } }, newest),
		false
	);
	assert.equal(canSendAgain({ ...items[3], err: null }, newest), false);
	assert.equal(newestAssistantKey([]), "");
	assert.equal(canSendAgain({ key: "", err: restarted }, ""), false);
});

test("single flight: blocked while retrying, while a turn runs, or while held", () => {
	assert.equal(sendAgainBlocked({ retrying: "", sending: false, holdActive: false }), false);
	assert.equal(sendAgainBlocked({ retrying: "a2", sending: false, holdActive: false }), true);
	assert.equal(sendAgainBlocked({ retrying: "", sending: true, holdActive: false }), true);
	assert.equal(sendAgainBlocked({ retrying: "", sending: false, holdActive: true }), true);
});

test("a refusal shows customer copy, never the raw code", () => {
	for (const reason of [
		"subscription_suspended",
		"usage_limit",
		"site_is_copy",
		"release_update_required",
		"workspace_resetting",
	]) {
		const out = sendAgainOutcome({ ok: false, reason }, "Jarvis");
		assert.equal(out.kind, "refused");
		assert.equal(out.maintenance, false);
		assert.ok(out.message.includes(" "), `${reason}: ${out.message}`);
		assert.ok(!out.message.includes(reason), `${reason} leaked: ${out.message}`);
	}
	assert.equal(
		sendAgainOutcome({ ok: false, reason: "subscription_suspended" }).message,
		"Your subscription has lapsed. Renew it to keep chatting."
	);
	// The server's own sentence is kept.
	assert.equal(
		sendAgainOutcome({ ok: false, reason: "A reply is already in progress." }).message,
		"A reply is already in progress."
	);
	const held = sendAgainOutcome({ ok: false, reason: "maintenance", message: "Back at 10" });
	assert.equal(held.kind, "refused");
	assert.equal(held.maintenance, true);
});

test("an accepted retry is tracked as queued or started, once", () => {
	assert.deepEqual(sendAgainOutcome({ ok: true, run_id: "r1" }), {
		kind: "started",
		runId: "r1",
	});
	assert.deepEqual(
		sendAgainOutcome({ ok: true, run_id: "r1", queued: true, queued_position: 2 }),
		{
			kind: "queued",
			runId: "r1",
			position: 2,
		}
	);
	assert.deepEqual(sendAgainOutcome({ ok: true, run_id: "r1" }, "Jarvis", { r1: true }), {
		kind: "none",
	});
	assert.deepEqual(sendAgainOutcome({ ok: true }), { kind: "none" });
});
