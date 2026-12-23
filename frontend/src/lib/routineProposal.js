// A new routine the agent proposed in chat (jarvis/agents/routine_proposal.py). Nothing is saved:
// its card opens the routine page filled in, and the person saves it there. Pure.

export function isRoutineProposal(card) {
	return !!card && card.kind === "routine" && card.action === "propose";
}

// "Not saved yet. 3 steps. Every day at 9:00 AM"
export function proposalLine(card) {
	const n = (card && card.steps && card.steps.length) || 0;
	const trigger = (card && card.trigger) || {};
	const when = trigger.schedule_text || trigger.text || "";
	return ["Not saved yet.", `${n} step${n === 1 ? "" : "s"}.`, when].filter(Boolean).join(" ");
}

// The routine page of the proposal `id` (the parked card's token), or null.
export function proposalRoute(card, id) {
	if (!isRoutineProposal(card) || !card.agent || !id) return null;
	return {
		name: "RoutineBuilder",
		params: { agent: card.agent, routine: "new" },
		query: { proposal: id },
	};
}
