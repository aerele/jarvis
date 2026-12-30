// Copy for a WhatsApp draft decided on the Approval Board (Jarvis Pending Action, kind
// whatsapp_draft). Plain text: callers escape it for an HTML sink (frappe-ui toasts).
import { chatRefusalMessage } from "./chatCardActions.js";

export const MAX_REPLY = 4096;

// The draft is saved in every case here; only the reply differs.
export function replyLine(status) {
	if (status === "Failed") return "Draft created, but the WhatsApp reply was not sent.";
	if (status === "Queued" || status === "Unconfirmed")
		return "Draft created. WhatsApp has not confirmed the reply yet, and Jarvis will not send it again.";
	return status
		? "Draft created and reply sent."
		: "Draft created. No WhatsApp reply is recorded for it.";
}

// The toast for that line: a reply nobody has confirmed is not a success.
export function replyKind(status) {
	if (status === "Failed") return "error";
	return ["Sent", "Delivered", "Read"].includes(status) ? "success" : "warning";
}

export function refusalMessage(res) {
	return res?.reason_code === "failed" && res.error?.message
		? `The draft was not created and nothing was sent: ${res.error.message}`
		: chatRefusalMessage(res);
}

export function statusLine(rec) {
	if (rec.status === "Executed") return replyLine(rec.reply_status);
	if (rec.status === "Executing") return "The draft is being created.";
	if (rec.status === "Discarded") return "Rejected. Nothing was saved or sent.";
	if (rec.status === "Superseded")
		return "Replaced by a newer draft. Nothing was saved or sent.";
	return rec.reason || "Closed. No reply was sent.";
}
