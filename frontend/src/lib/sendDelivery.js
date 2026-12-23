import { isInternalCrash, messageText, serverSentMessage } from "./errors.js";

// Request identity survives uncertain delivery; only definite rejection gets a new ID.
export function newSendRequestId(rng = globalThis.crypto) {
	const bytes = rng.getRandomValues(new Uint8Array(16));
	return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export function deliveryOutcome(envelope) {
	const r = envelope?.delivery === "settled" ? envelope.result : null;
	if (r?.confirmed === true)
		return typeof r.ok === "boolean" && r.conversation_id ? "confirmed" : "uncertain";
	if (r?.ok === true && r.conversation_id && r.message_id && r.run_id) return "accepted";
	return r?.ok === false ? "rejected" : "uncertain";
}

// The deadline exposes recovery; it does not discard a later authoritative result.
export async function observeDelivery(promise, onTimeout, timeout = 30000) {
	const timer = setTimeout(onTimeout, timeout);
	try {
		return await promise;
	} finally {
		clearTimeout(timer);
	}
}

// Fixed vocabulary: server/transport exception text never becomes recovery copy.
export function deliveryDiagnostic(status) {
	return (
		{
			missing:
				"The server has no record of this message. Select Retry same request to send it safely.",
			pending:
				"Your message arrived, but there is no answer yet. Some actions may already be done. Select Check delivery. Retry same request will not run it twice.",
			interrupted:
				"The work stopped partway. Some actions may already be done. Check the chat before you send a new message. Retry same request will not repeat the work.",
			conversation_deleted:
				"The chat this message belonged to was deleted, so the message was not delivered. Start a new chat and paste your message into it.",
			unavailable:
				"The delivery record is gone. Some actions may already be done. Check the chat before you send the message again.",
			// send_requests.send_message: the request ID was already claimed by a
			// different payload, so this one was never dispatched.
			// Recovery keeps the same ID (that is the whole point of the uncertain
			// state), so a same-request retry would mismatch again: the way out is
			// a new send from the composer.
			request_mismatch:
				"This message was mistaken for a repeat of an older one, so it was not sent. Copy your message, then send it again in a new chat.",
			// check_delivery's own read failed server-side ({delivery: "unknown"}
			// with no receipt_status): the receipt may exist, it just could not be read.
			unknown:
				"Delivery not confirmed. The server could not read the delivery record just now. Select Check delivery again in a moment.",
		}[status] ||
		"Delivery not confirmed. Your message may have arrived, and some actions may be done. Select Check delivery."
	);
}

export function settledSendResult(envelope) {
	if (deliveryOutcome(envelope) !== "uncertain") return envelope.result;
	// `reason` is only ever the server's request_mismatch; any other spelling
	// must not collide with a receipt_status key by accident.
	const status =
		envelope?.receipt_status ||
		(envelope?.reason === "request_mismatch" ? "request_mismatch" : undefined) ||
		(envelope?.delivery === "unknown" ? "unknown" : undefined);
	const error = new Error(deliveryDiagnostic(status));
	error.deliveryUncertain = true;
	throw error;
}

export async function boundedDelivery(promise, timeout = 30000) {
	let timer;
	try {
		return await Promise.race([
			promise,
			new Promise((_, reject) => {
				timer = setTimeout(() => reject(new Error("Delivery check timed out")), timeout);
			}),
		]);
	} finally {
		clearTimeout(timer);
	}
}

// A send whose answer never came within the deadline: not an exception, so the
// catch blocks never see it. observeDelivery's timeout callback builds this
// marker and hands it to deliveryFailureCopy like any other failure.
export function deliveryTimeoutError(timeoutMs) {
	return { deliveryTimeout: true, timeoutMs };
}

const SERVER_MESSAGE_CHARS = 240;
const NO_ANSWER =
	"No answer came back for this message. Select Check delivery before you send it again.";
// The browser's own wording for a fetch that never reached a server (Chrome,
// Firefox, Safari, React Native). A TypeError with any OTHER message is a bug
// in this app, not the network, and is reported as such.
const NETWORK_ERROR_RE = /failed to fetch|networkerror|load failed|network request failed/i;

// WHAT stopped the answer, in a fixed vocabulary keyed on transport facts: the
// deadline, the browser's network state and the HTTP status. The server's own
// sentence is quoted only when Frappe sent one on purpose (_server_messages /
// frappe.throw); a raw traceback, an exception class name or the browser's
// TypeError text never reaches the customer (the Reference ID is what support
// uses to find those). Before this, every one of these read as "Delivery not
// confirmed." and support had nothing to go on.
export function deliveryFailureCause(error) {
	if (!error) return NO_ANSWER;
	if (error.deliveryTimeout) {
		const seconds = Math.max(1, Math.round((error.timeoutMs || 30000) / 1000));
		return `No reply came within ${seconds} seconds, but your message may still be running. Wait 2 minutes, then select Check delivery.`;
	}
	if (/^delivery check timed out$/i.test(error.message || ""))
		return "The delivery check got no answer in time. Wait a minute, then select Check delivery.";
	const status = Number(error.status);
	const said = serverSentence(error);
	// A definite server answer outranks the browser's network flag: the device
	// going offline AFTER a 500 arrived does not change what happened.
	if (status === 502 || status === 503 || status === 504)
		return "The server may be restarting. This usually clears within a few minutes. Wait 5 minutes, then select Check delivery.";
	if (status === 429)
		return "The server is busy and asked you to wait. Your message is kept. Wait one minute, then select Check delivery.";
	if (status === 413)
		return "The message and its files are bigger than the server accepts. Remove the largest file, or send the files in separate messages.";
	if (status >= 500)
		return said
			? `The server crashed while sending your message.${said} Select Check delivery before you send it again.`
			: "The server crashed and sent no reason. Select Check delivery before you send it again. If it fails again, report the problem.";
	if (status >= 400)
		return said
			? `The server refused your message.${said}`
			: "The server refused your message and sent no reason.";
	if (typeof navigator !== "undefined" && navigator.onLine === false)
		return "Your device is offline, so the message could not reach the server. Check your internet connection, then select Check delivery.";
	if (NETWORK_ERROR_RE.test(error.message || ""))
		return "Your connection dropped before the server answered. Check your internet connection, then select Check delivery.";
	// frappe-ui's call() crashes on a non-JSON body (#696): it reads
	// `error.exc_type` off the failed JSON.parse. That body is what nginx sends
	// for a 502/504 and what a restarting bench sends, so this crash shape IS
	// the gateway error, seen from the browser (the real 502 above was
	// captured on the live site exactly this way).
	if (isInternalCrash(error))
		return "The reply stopped before finishing, and the server may be restarting. Wait 2 minutes, then select Check delivery.";
	if (error instanceof TypeError) return "The app failed before the message left this device.";
	return said ? `${said.trim()} Select Check delivery before you send it again.` : NO_ANSWER;
}

function serverSentence(error) {
	const first = serverSentMessage(error);
	if (!first.trim()) return "";
	// frappe-ui fills this in when the server sent nothing; it adds no information.
	if (/^internal server error$/i.test(first.trim())) return "";
	// messageText drops markup via DOMParser in the browser and passes text
	// through untouched under node (errors.test pins that); the tags are cut
	// here first so the note reads the same in both. Plain text in both sinks
	// (the bubble's note and the chat toast interpolate text), so the decoded
	// entities are safe.
	const text = messageText(first.replace(/<[^>]*>/g, ""))
		.replace(/\s+/g, " ")
		.trim();
	if (!text) return "";
	const clipped =
		text.length > SERVER_MESSAGE_CHARS ? text.slice(0, SERVER_MESSAGE_CHARS - 1) + "…" : text;
	// Always ends a sentence: the recovery step follows it in the same note.
	return ` The server said: ${clipped}${/[.!?…]$/.test(clipped) ? "" : "."}`;
}

// The last 8 characters of the request ID: enough for support to find the
// server's own "Chat send interrupted" log line, which carries the full key.
function referenceClause(requestId) {
	return requestId ? ` Reference ${String(requestId).slice(-8)}.` : "";
}

// Transport gates need an actionable recovery step, not raw server exception text.
// Keep the same request ID: a failed check does not disprove an earlier dispatch.
export function deliveryFailureCopy(error, requestId) {
	return deliveryFailureLead(error) + referenceClause(requestId);
}

function deliveryFailureLead(error) {
	if (error?.exc_type === "CSRFTokenError")
		return "Your sign-in went out of date. Copy this message, reload the page, then check delivery before you send it again.";
	if (
		error?.status === 401 ||
		["AuthenticationError", "SessionExpired"].includes(error?.exc_type)
	)
		return "You were signed out. Sign in again, then check delivery before you send it again. Your message is kept in this tab.";
	if (error?.status === 403 || error?.exc_type === "PermissionError")
		return "Access was refused. Sign in again, or ask your workspace admin to restore your access, then check delivery. Your message is kept.";
	if (error?.deliveryUncertain) return error.message;
	// Every note ends on the delivery check: a message that looks unsent may have run.
	const cause = deliveryFailureCause(error);
	return /check delivery/i.test(cause)
		? cause
		: `${cause} Your message is kept here. Check delivery before you send it again.`;
}

// The toast beside the bubble lives 3 seconds: the title and where to look,
// not the whole note. The note under the message carries the detail.
export const DELIVERY_TOAST =
	"Delivery not confirmed. Your message may have arrived. See the note under it.";
