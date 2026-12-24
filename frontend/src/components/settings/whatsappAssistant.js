// Words and colours for one linked number, shared by the manager's list and the user's card.
export const displayNumber = (digits) => (digits ? `+${digits}` : "");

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
