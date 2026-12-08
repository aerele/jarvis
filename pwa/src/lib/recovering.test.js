import { test } from "node:test";
import assert from "node:assert/strict";
import {
	COMPACTING_COPY,
	RECOVERING_COPY,
	endsRecovering,
	recoveringFromEvent,
	recoveringLabel,
	recoveringOnReload,
} from "./recovering.js";

test("the copy matches the desktop chat, compaction has its own line", () => {
	assert.equal(RECOVERING_COPY, "Reconnecting. Your answer will appear here when it's ready.");
	assert.equal(recoveringLabel({ reason: "interrupted" }), RECOVERING_COPY);
	assert.equal(recoveringLabel(recoveringFromEvent({ message_id: "m1" })), RECOVERING_COPY);
	assert.equal(recoveringLabel({ reason: "compacting" }), COMPACTING_COPY);
});

test("a recovering event names its reply, and a missing reason reads as interrupted", () => {
	assert.deepEqual(recoveringFromEvent({ message_id: "m1", reason: "compacting" }), {
		messageId: "m1",
		reason: "compacting",
	});
	assert.equal(recoveringFromEvent({ message_id: "m1" }).reason, "interrupted");
});

test("only an ending event for the parked reply (or the recovery run) clears the note", () => {
	const state = { messageId: "a1", reason: "interrupted" };
	for (const kind of ["run:start", "assistant:delta", "run:end", "run:error", "turn:cancelled"])
		assert.equal(endsRecovering({ kind, message_id: "a1" }, state), true, kind);
	// Another reply's events leave the note up.
	assert.equal(endsRecovering({ kind: "run:end", message_id: "a2" }, state), false);
	assert.equal(endsRecovering({ kind: "run:start", run_id: "r2" }, state), false);
	// The recovery path ends it under its own run id.
	assert.equal(endsRecovering({ kind: "run:end", run_id: "recovered" }, state), true);
	assert.equal(endsRecovering({ kind: "run:error", run_id: "recovered" }, state), true);
	for (const kind of ["tool:start", "run:recovering", "queue:position"])
		assert.equal(endsRecovering({ kind, message_id: "a1" }, state), false, kind);
	assert.equal(endsRecovering({ kind: "run:end", message_id: "a1" }, null), false);
	// A note that never learned its reply clears on any ending event.
	assert.equal(endsRecovering({ kind: "run:end", message_id: "zz" }, { messageId: "" }), true);
});

test("a reload shows the note for a parked reply, not for a live or finished one", () => {
	const user = { role: "user", name: "u1" };
	const parked = { role: "assistant", name: "a1", streaming: 1, recovering: 1 };
	assert.deepEqual(recoveringOnReload([user, parked]), {
		messageId: "a1",
		reason: "interrupted",
	});
	// A tool row after the parked reply does not hide it.
	assert.equal(recoveringOnReload([user, parked, { role: "tool", name: "t1" }]).messageId, "a1");
	assert.equal(recoveringOnReload([user, { ...parked, recovering: 0 }]), null);
	assert.equal(recoveringOnReload([user, { ...parked, streaming: 0 }]), null);
	assert.equal(recoveringOnReload([user, { ...parked, stopped: 1 }]), null);
	// A parked reply under a later finished one is still parked.
	assert.equal(
		recoveringOnReload([parked, user, { role: "assistant", name: "a2", streaming: 0 }])
			.messageId,
		"a1"
	);
	// The newest parked reply wins.
	assert.equal(recoveringOnReload([parked, { ...parked, name: "a3" }]).messageId, "a3");
	assert.equal(recoveringOnReload([]), null);
	assert.equal(recoveringOnReload(undefined), null);
});
