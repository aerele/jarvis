// Send again: the PWA's retry for a reply a gateway restart cut off. It re-runs the same user
// message through retry_message, as the desktop chat's Retry does.
import { rejectionCopy } from "../../../frontend/src/lib/sendRejectionCopy.js";

// The newest assistant item's key: only that reply offers Send again (an older one would re-run
// a question the chat has already moved past).
export function newestAssistantKey(items) {
	const list = Array.isArray(items) ? items : [];
	for (let i = list.length - 1; i >= 0; i--)
		if (list[i]?.type === "assistant" && list[i].msg) return list[i].key;
	return "";
}

export function canSendAgain(item, newestKey) {
	return (
		item?.err?.code === "restarted" &&
		item.err.retryable === true &&
		!!item.key &&
		item.key === newestKey
	);
}

// Single flight: no second retry while one is in flight, a turn is running, or Jarvis is held
// for maintenance.
export function sendAgainBlocked({ retrying, sending, holdActive }) {
	return !!retrying || !!sending || !!holdActive;
}

// What to do with retry_message's answer:
//   { kind: "refused", message, maintenance }  show the message; raise the hold on maintenance
//   { kind: "queued", runId, position }        the turn waits in the queue
//   { kind: "started", runId }                 the turn started
//   { kind: "none" }                           nothing to track (already observed, or no run id)
export function sendAgainOutcome(res, agentName = "Jarvis", observedRuns = {}) {
	if (!res || res.ok === false)
		return {
			kind: "refused",
			message: rejectionCopy(
				res,
				agentName,
				"Your message was not sent again. Tap Send again to resend it."
			).message,
			maintenance: res?.reason === "maintenance",
		};
	if (!res.run_id || observedRuns[res.run_id]) return { kind: "none" };
	if (res.queued) return { kind: "queued", runId: res.run_id, position: res.queued_position };
	return { kind: "started", runId: res.run_id };
}
