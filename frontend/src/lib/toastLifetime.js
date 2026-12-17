// How long a chat toast stays (chat errors redesign E2). A plain toast ("Copied") fades after
// 5 seconds. An error toast that carries an action stays until the person closes it, because the
// action is the reason it is there and 5 seconds is not enough to read it and decide.
// `duration` from the caller always wins; 0 means "until closed".
export const TOAST_FADE_MS = 5000;

export function toastLifetime({ type = "info", action = null, duration = null } = {}) {
	if (duration != null) return duration;
	return type === "error" && action ? 0 : TOAST_FADE_MS;
}

// Errors interrupt the reader; everything else waits its turn.
export const toastRole = (type) => (type === "error" ? "alert" : "status");
