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

// A read of the person's ERPNext work older than this is done again when step 1 opens.
export const SCAN_STALE_MS = 24 * 3600 * 1000;
export const scanIsStale = (lookedUpAt, now = Date.now()) => {
	if (!lookedUpAt) return true;
	// the stamp is in the site's timezone: read it the way timeAgo does, not as browser time
	const at = toLocalMs(lookedUpAt);
	return at === null || now - at > SCAN_STALE_MS;
};
