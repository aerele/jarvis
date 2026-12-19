import { toLocalMs } from "@/utils/datetime";
// The six steps of the agent creation dialog, in order (the words are the owner's).
export const STEP_NAMES = [
	"About you",
	"Your day",
	"Your workflows",
	"Start from",
	"Name and rules",
	"Final check",
];

// An approver in whatever shape the lookup sends: words, a list, or the workflow / rule / department
// sources. Returns the first name or role it finds, or "".
// Minutes as short words: 45 -> "45 min", 90 -> "1 h 30 min", 120 -> "2 h".
export function durationWords(minutes) {
	const m = Math.max(0, Math.round(Number(minutes) || 0));
	const h = Math.floor(m / 60);
	const rest = m % 60;
	if (!h) return `${rest} min`;
	return rest ? `${h} h ${rest} min` : `${h} h`;
}

export function approverWords(v) {
	if (!v) return "";
	if (typeof v === "string") return v;
	if (Array.isArray(v)) return v.map(approverWords).filter(Boolean).join(", ");
	const rules = (v.authorization_rules && v.authorization_rules.rules) || [];
	return (
		approverWords(v.name) ||
		approverWords(v.workflow) ||
		approverWords(rules.map((r) => r.approving_user || r.approving_role)) ||
		approverWords(v.department) ||
		""
	);
}

// The key that names one Connect button: the row being connected.
export const connectKey = (c) => (c && (c.connector || c.app || c.label)) || "";

// A read of the person's ERPNext work older than this is done again when the dialog opens.
export const SCAN_STALE_MS = 3600 * 1000;
export const scanIsStale = (lookedUpAt, now = Date.now()) => {
	if (!lookedUpAt) return true;
	// the stamp is in the site's timezone: read it the way timeAgo does, not as browser time
	const at = toLocalMs(lookedUpAt);
	return at === null || now - at > SCAN_STALE_MS;
};

// An open setup younger than this is the one just started: no "unfinished" prompt for it.
export const UNFINISHED_AFTER_MS = 60 * 1000;
// How long ago a setup was last saved (site time); Infinity when the stamp is missing or unreadable.
export const savedAgoMs = (modified, now = Date.now()) => {
	const at = modified ? toLocalMs(modified) : null;
	return at === null ? Infinity : now - at;
};
// Any saved answer: a step past the first, her day, parts, a name, or an answer to a question.
export const hasSavedAnswer = (s) =>
	!!s &&
	((s.step || 1) > 1 ||
		!!(s.day_text || "").trim() ||
		(s.parts || []).length > 0 ||
		!!((s.identity || {}).agent_name || "").trim() ||
		Object.keys(s.answers || {}).length > 0);

// -- Your workflows (creation V3) ---------------------------------------------------------------
// The steps of one work part that the page lists: no cancel or delete step (the agent never does
// those). `mine` comes from the server (a role she holds, docstatus rights).
export const visibleSteps = (part) => ((part && part.transitions) || []).filter((t) => !t.hidden);
export const mySteps = (part) => visibleSteps(part).filter((t) => t.mine && (!t.back || t.revise));
export const MAY_OPTIONS = [
	{ label: "Tell me", value: "ask" },
	{ label: "Prepare for my OK", value: "prepare" },
];
// "never" is not offered for her own steps: it shows as the first option
export const mayValue = (t) => (t.agent_may === "prepare" ? "prepare" : "ask");
export const mayLabel = (t) => MAY_OPTIONS.find((o) => o.value === mayValue(t)).label;
// Steps whose draft she must approve: the ones the agent prepares.
export const preparedSteps = (part) => mySteps(part).filter((t) => t.agent_may === "prepare");
export const needsApprover = (part) => preparedSteps(part).some((t) => !(t.approver || "").trim());
// A DocType in a sentence: "Sales Invoice" -> "Sales invoice"
export const sentenceCase = (s) => (s ? s.charAt(0) + s.slice(1).toLowerCase() : "");
// The first included part that still lacks an approver, as the words Next shows ("" when none).
export function missingApproverHint(parts) {
	const p = (parts || []).find((x) => x.included && needsApprover(x));
	return p ? `Pick who approves ${sentenceCase(p.doctype || p.title)} drafts to go on.` : "";
}
