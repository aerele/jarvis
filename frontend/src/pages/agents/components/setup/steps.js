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
