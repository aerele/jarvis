// After a settings change the agent syncs to its runtime for a short while, and a message sent
// meanwhile is refused ("not ready yet"). This asks get_agent every 3 s for up to 2 minutes until
// the agent reports Synced. One loop for the thread frame.
export const SYNC_EVERY_MS = 3000;
export const SYNC_FOR_MS = 2 * 60 * 1000;

// `fetchAgent()` returns the AgentDTO. `onAgent(dto)` sees every answer. `shouldStop()` ends the
// loop early (another thread, the page went). Resolves "ready", "failed" (the sync gave up and
// says so), "timeout" or "stopped". A failed read counts as "not yet", not as a failure.
export async function waitForAgentSync(
	fetchAgent,
	{
		onAgent = () => {},
		shouldStop = () => false,
		everyMs = SYNC_EVERY_MS,
		forMs = SYNC_FOR_MS,
	} = {}
) {
	const until = Date.now() + forMs;
	while (!shouldStop()) {
		let dto = null;
		try {
			dto = await fetchAgent();
		} catch {
			// the next round asks again
		}
		if (shouldStop()) break;
		if (dto) {
			onAgent(dto);
			const status = dto.sync?.status;
			if (status === "Synced") return "ready";
			if (status === "Failed") return "failed";
		}
		if (Date.now() >= until) return "timeout";
		await new Promise((r) => setTimeout(r, everyMs));
	}
	return "stopped";
}
