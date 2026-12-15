// The "Set up an agent" hand-off: Jarvis's propose_agent tool answers a request for a NEW agent
// with a `setup` block; the chat turns each such tool row into a card that opens the setup dialog.
export function setupHandoffs(messages) {
	const out = [];
	for (const m of messages || []) {
		if (m?.role !== "tool" || m.name !== "propose_agent") continue;
		let res = m.tool_result;
		if (typeof res === "string") {
			try {
				res = JSON.parse(res);
			} catch {
				continue;
			}
		}
		const s = res?.setup;
		if (!s || s.card !== "agent_setup") continue;
		out.push({
			key: m.tool_call_id || m.name + out.length,
			job: s.job || "",
			atCap: !!s.at_cap,
			max: s.max || 5,
		});
	}
	return out;
}
