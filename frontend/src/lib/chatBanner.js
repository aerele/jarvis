// Which one note shows above the reply box (chat errors redesign E3).
//
// Only one at a time, the most serious first: everything that stops the chat from running comes
// before every heads-up. Inside each tier the order is the one the banners always had, so a
// specific cause still beats a generic one (no AI connected before "chat may not work yet").
// ChatView greys out the reply box exactly when the winner is a "blocks" one.

// [key, blocks]. `billingBlock` is billing's own "expired" phase (Chat is paused); the earlier
// phases (plan ending, overdue, retrying) are heads-up only.
export const BANNER_ORDER = [
	["offline", true],
	["copy", true],
	["replaced", true],
	["hold", true],
	// Billing's own copy is split by audience, so it wins over the readiness "paused" note.
	["billingBlock", true],
	["suspended", true],
	["noAi", true],
	["container", true],
	["network", true],
	["billingNote", false],
	["subscriptionExpired", false],
	["workersWarn", false],
	["notReady", false],
	["llmApplying", false],
	// Last: a still-converging apply always wins while it is live.
	["llmApplyStuck", false],
];

// `active` maps a key to a truthy value when that banner wants the slot.
// Returns { key, blocks } for the winner, or null.
export function pickBanner(active) {
	for (const [key, blocks] of BANNER_ORDER) {
		if (active?.[key]) return { key, blocks };
	}
	return null;
}

// Billing's phases: only "expired" stops chat.
export function billingBannerKey(alert) {
	if (!alert) return "";
	return alert.phase === "expired" ? "billingBlock" : "billingNote";
}
