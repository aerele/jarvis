// Keep the card unless the Confirm answer settled it, and say why; "" = the card is
// spent. A "no" without a reason_code is a legacy card's: its token is used. Mirrors
// the SPA's lib/chatCardActions.js keepsChatCard.
const KEPT = {
	busy: "This action is being handled right now. Try again in a moment.",
	executing: "This action is already running.",
	identity_refused:
		"This action can no longer run as the person it was proposed for, for example because their access changed. Nothing ran. Ask again in the chat.",
	armed_run:
		"This macro run is stopping, so this action was withdrawn. Nothing ran. Start the macro again if you still need it.",
	// approve_and_run (C5, mirrors the SPA's chatCardActions.js): the server
	// keeps the response shape + one of these on every refusal, and the card
	// stays Pending on all of them - only the words live here.
	not_runnable: "This card no longer offers Approve & run. Use Confirm instead.",
	needs_own_confirm:
		"This action must be confirmed on its own, not run automatically. Use Confirm instead.",
	skill_not_armed:
		"The skill this would run is no longer armed, or was switched off. Use Confirm instead.",
	storage_unavailable:
		"Your approval was not stored. A storage problem stopped it, and nothing changed. Wait one minute, then try again.",
	storage_outcome_unknown:
		"Unsure if the action ran. The answer was lost. Check the record, and approve again only if nothing changed.",
};
const SETTLED_STATUS = ["Executed", "Failed", "Discarded", "Cancelled", "Superseded"];
const SETTLED_CODE = ["not_found", "already_handled", "safety_update"];

export function keptCardMessage(res) {
	if (!res || res.ok !== false || !res.reason_code) return "";
	if (SETTLED_STATUS.includes(res.pa_status) || SETTLED_CODE.includes(res.reason_code))
		return "";
	return (
		KEPT[res.reason_code] ||
		res.error?.message ||
		"The server refused this action and sent no reason. Reload the page to see where it stands."
	);
}

// D2/D3: cards never expire now, so an Approve on a card whose target changed
// settles it as Failed with a specific reason_code (mirrors the SPA's
// chatCardActions.js REFUSALS). keptCardMessage correctly treats it as
// settled (returns "" above), so DecisionSheet's InvalidConfirmation branch
// checks THIS instead, to say why rather than guess "handled elsewhere".
const SETTLED_REASONS = {
	stale: "The record changed after this was proposed, so running it could overwrite newer changes. Nothing ran. Ask again in the chat.",
	target_missing:
		"The record this targets no longer exists. Nothing ran. If you still need it, ask again in the chat.",
	tampered:
		"This action could not be checked, so it was refused. Nothing ran. Ask again in the chat. If it keeps happening, report the problem.",
	unverifiable:
		"This action can no longer be verified on this site, so it was not run. Ask again in the chat. If it keeps happening, report the problem.",
	safety_update:
		"This confirmation was cancelled during an agent safety update. Submit the action again if it is still needed.",
};
// Why a card could not be verified: the server names it in `binding` ("key" or "missing").
const UNVERIFIABLE_BY_BINDING = {
	key: "This action can no longer be verified, because the workspace security key or the stored copy changed. It was not run. Ask again in the chat.",
	missing:
		"The saved copy of this action is gone, so it could not be verified. It was not run. Ask again in the chat.",
};
export function settledReasonMessage(res) {
	if (!res || res.ok !== false || !res.reason_code) return "";
	if (res.reason_code === "unverifiable" && Object.hasOwn(UNVERIFIABLE_BY_BINDING, res.binding))
		return UNVERIFIABLE_BY_BINDING[res.binding];
	return SETTLED_REASONS[res.reason_code] || "";
}
