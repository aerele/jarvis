// A new or just re-enabled agent may not be synced yet, so asking for its thread is refused for
// a short while. This asks again every 3 s for up to 2 minutes. One loop for the create wizard
// and the /agents page ("Getting the agent ready").
export const READY_EVERY_MS = 3000;
export const READY_FOR_MS = 2 * 60 * 1000;

// `attempt()` returns true once the thread is open. `shouldStop()` ends the loop early (another
// pick, the page went). Resolves true when it opened, false when it gave up or was stopped.
export async function waitForAgentChat(
	attempt,
	{ shouldStop = () => false, everyMs = READY_EVERY_MS, forMs = READY_FOR_MS } = {}
) {
	const until = Date.now() + forMs;
	while (!shouldStop() && Date.now() < until) {
		if (await attempt()) return true;
		await new Promise((r) => setTimeout(r, everyMs));
	}
	return false;
}

// The server's stable code (the error's exc_type) for "on, but still syncing". Only this
// refusal is worth waiting out; switched off or not shared never mends by itself.
export const NOT_READY_CODE = "UserAgentNotReadyError";
export const isNotReady = (e) => !!e && e.exc_type === NOT_READY_CODE;
