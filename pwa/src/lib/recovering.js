// A reply parked for background recovery: the connection to Jarvis dropped mid-answer (or the
// conversation is being compacted), and the answer lands later through the recovery path. The
// chat shows a "still working" note and keeps the composer open, as the desktop chat does.

export const RECOVERING_COPY = "Reconnecting. Your answer will appear here when it's ready.";
export const COMPACTING_COPY = "That was a big one, reorganizing the conversation and retrying…";

// Events after which a parked reply is no longer parked: it started again, streamed, ended or
// failed. Only an event about THAT reply (or the recovery path's own run) clears the note.
const ENDS_RECOVERING = new Set([
	"run:start",
	"assistant:delta",
	"run:end",
	"run:error",
	"turn:cancelled",
]);
// The recovery path delivers a parked reply's answer under this run id.
const RECOVERED_RUN = "recovered";

export function recoveringLabel(state) {
	return state?.reason === "compacting" ? COMPACTING_COPY : RECOVERING_COPY;
}

// The state a `run:recovering` event sets. "interrupted" when the event names no reason.
export function recoveringFromEvent(p) {
	return { messageId: p?.message_id || "", reason: p?.reason || "interrupted" };
}

// Does event `p` end the parked state `state`? An event for another reply (or a turn on another
// row) leaves the note; a note that never learned its reply clears on any ending event.
export function endsRecovering(p, state) {
	if (!state || !ENDS_RECOVERING.has(p?.kind)) return false;
	if (!state.messageId) return true;
	if (p.message_id) return p.message_id === state.messageId;
	return (p.kind === "run:end" || p.kind === "run:error") && p.run_id === RECOVERED_RUN;
}

// On (re)opening a chat: the newest reply still marked streaming AND recovering is parked, even
// when a later row exists. A streaming reply that is not recovering is a live turn.
export function recoveringOnReload(messages) {
	const rows = Array.isArray(messages) ? messages : [];
	for (let i = rows.length - 1; i >= 0; i--) {
		const m = rows[i];
		if (m?.role === "assistant" && m.streaming && m.recovering && !m.stopped)
			return { messageId: m.name, reason: "interrupted" };
	}
	return null;
}
