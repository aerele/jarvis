// Words and colours for one linked number, shared by the manager's list and the user's card.
export const displayNumber = (digits) => (digits ? `+${digits}` : "");

// WhatsApp can write these numbers in another way than people do, and only its own form matches.
const OTHER_FORM = { 52: "Mexico", 54: "Argentina", 55: "Brazil" };
export function otherFormHint(typed) {
	const digits = String(typed || "")
		.trim()
		.match(/^(?:\+|00)\s*(\d{2})/);
	const country = digits && OTHER_FORM[digits[1]];
	return country
		? `WhatsApp can use another form of a number from ${country}. If the code is not accepted, this number does not work with the assistant yet.`
		: "";
}

// The manager's view of a person. Off wins: a number that is off does nothing, verified or not.
export function senderBadge(sender) {
	if (!sender.enabled) return { label: "Off", theme: "gray" };
	if (!sender.can_use) return { label: "No Jarvis access", theme: "red" };
	return sender.verified
		? { label: "Verified", theme: "green" }
		: { label: "Waiting for code", theme: "orange" };
}

// Opens WhatsApp on the business number with the code typed in, ready to send.
export function codeLink(businessNumber, code) {
	const digits = String(businessNumber || "").replace(/[^0-9]/g, "");
	return digits ? `https://wa.me/${digits}?text=${encodeURIComponent(code)}` : "";
}

const CLASH_WITH = { Customer: "a customer", User: "a colleague" };
export const clashText = ({ name, with: kind }) =>
	`"${name}" is also the name of ${CLASH_WITH[kind]}. A message about them would call the assistant.`;
