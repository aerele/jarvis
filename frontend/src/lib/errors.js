import { cookieUser } from "./sessionCookie.js";
import {
	OFFLINE,
	SESSION_EXPIRED,
	isBrowserNetworkText,
} from "../../../jarvis/public/js/shared/chat_failure_copy.mjs";

// Shared extractor for a user-facing message out of a Frappe API error.
// Single source for AccountView / OnboardingView / LlmPoolEditor so a change to
// Frappe's error envelope only has to be made once.
//
// MUST be total (#696): given ANY shape of `e`, this returns a sentence and
// never throws. frappe-ui's own call() (src/utils/call.js) can itself crash
// mid-parse - it does `try { error = JSON.parse(response) } catch {}` and then
// reads `error.exc_type` on the very next line with no guard, so a response
// body that fails to parse as JSON leaves `error` undefined and THROWS a raw
// TypeError instead of the Frappe-shaped Error call() normally builds. That
// TypeError's own .message ("Cannot read properties of undefined (reading
// 'exc_type')") is an implementation detail, never something to show a
// customer - a 403 on an unauthenticated `list_plans` call rendered exactly
// that, with no route forward but a Retry that failed identically (#696).
//
// Matched on the SPECIFIC V8 crash shape, not the TypeError class (round-4
// review F2): a blanket `instanceof TypeError` also swallowed the browser's
// own `TypeError: Failed to fetch` for a real network failure - text a
// support engineer relies on - which regressed the prior invariant that
// e.message is shown whenever present. This regex is what a property read on
// undefined/null actually throws: current V8 wording ("Cannot read
// properties of undefined (reading 'exc_type')") and the pre-2021 form
// ("Cannot read property 'exc_type' of undefined") both match.
const INTERNAL_CRASH_MESSAGE = /^Cannot read propert(y|ies) (?:'[^']*' )?of (undefined|null)\b/;
export function isInternalCrash(e) {
	return e instanceof TypeError && INTERNAL_CRASH_MESSAGE.test((e && e.message) || "");
}

// The sentence shown when there is no error object to read at all. Exported so a
// caller never has to spell it out to detect it (#699): pass a custom sentence in
// as `fallback` instead of comparing against this one.
export const GENERIC_ERROR_MESSAGE = "The server failed and sent no reason. Try again.";

// Why a request failed when the server sent no sentence of its own (#125): the
// status says it. The caller's `fallback` says WHAT failed; this says WHY and what
// to do, so no page ends on a bare "Could not save".
const SERVER_UNREADABLE =
	"The server sent a reply this page could not read. It is often restarting. Wait a minute, then try again.";
const SERVER_BUSY = "The server is restarting or busy. Wait a minute, then try again.";
const SERVER_CRASHED =
	"The server crashed and sent no reason. Try again. If it fails again, report the problem.";
const SERVER_REFUSED =
	"The server refused the request and sent no reason. Reload the page, then try again. If it is refused again, ask your admin.";
const REFUSAL_CLASS =
	/Validation|Permission|DoesNotExist|Mandatory|Duplicate|LinkExists|Timestamp/;
const STATUS_CAUSES = {
	404: "The server did not find it. Reload the page, then try again.",
	408: "The server took too long to answer. Try again.",
	413: "The file or request is too large for the server.",
	429: "Too many requests in a short time. Wait a minute, then try again.",
	502: SERVER_BUSY,
	503: SERVER_BUSY,
	504: SERVER_BUSY,
};
// frappe-ui keeps the status on the response, not on the error it throws.
function statusOf(e) {
	return (e && (e.status || (e.response && e.response.status))) || 0;
}
export function statusCause(e) {
	if (isInternalCrash(e)) return SERVER_UNREADABLE;
	const status = statusOf(e);
	if (STATUS_CAUSES[status]) return STATUS_CAUSES[status];
	if (status >= 500) return SERVER_CRASHED;
	// A 4xx, or a refusal class with the status lost, is the server saying no: not a crash.
	if (status >= 400 || REFUSAL_CLASS.test((e && e.exc_type) || "")) return SERVER_REFUSED;
	if (e && e.exc_type) return SERVER_CRASHED;
	return "";
}
// Text an error carries that was never written for a customer: frappe-ui composes
// `message` from the request URL, the exception class and the traceback head, and a
// bare status phrase ("Internal Server Error") names nothing.
const STATUS_PHRASE =
	/^(internal server error|bad gateway|service unavailable|gateway time-?out|not found|forbidden|unauthorized|bad request|(payload|request entity) too large|too many requests)$/i;
// The last branch is a dotted server function name at the start ("app.module.fn ValueError"):
// frappe-ui puts the called method first when the server sent no sentence.
const INTERNAL_TEXT = /\n|\/api\/(method|resource)\/|^https?:\/\/|^[a-z_]\w*(\.\w+){2,}(\s|$)/i;
function ownMessage(e) {
	const text = e && typeof e.message === "string" ? e.message.trim() : "";
	return text && !INTERNAL_TEXT.test(text) && !STATUS_PHRASE.test(text) ? text : "";
}
const closed = (text) => (/[.!?…]$/.test(text) ? text : `${text}.`);

// One sentence on every surface (desktop, dashboard, mobile, Desk widget).
export const SESSION_EXPIRED_MESSAGE = SESSION_EXPIRED;

// An expired session (#644): Frappe answers 403 "not whitelisted ... Login to
// access" (a PermissionError) AND clears the cookies, which is why the cookie
// is the signal (frappe-ui drops the body's `session_expired` flag). So a 401/403 that arrives while the
// cookie now reads Guest/absent is an expired session, not a permission error.
// A 403 on a live session stays a genuine permission error.
export function isSessionExpired(e) {
	if (!e) return false;
	if (typeof document === "undefined") return false;
	const status = statusOf(e);
	const authFailure = status === 401 || status === 403 || e.exc_type === "PermissionError";
	return authFailure && !cookieUser();
}

// Only what the server said ON PURPOSE (frappe.throw / _server_messages), or "".
// Never e.message: frappe-ui composes that from the method name, the exception
// class and the traceback head, which is not a sentence for a customer. For a
// caller (lib/sendDelivery.js) that builds its own cause sentence from the
// transport facts and only wants to quote the server when it actually spoke.
export function serverSentMessage(e) {
	const first = e && Array.isArray(e.messages) ? e.messages[0] : "";
	// frappe-ui fills in "Internal Server Error" itself when the server sent nothing.
	return typeof first === "string" && !STATUS_PHRASE.test(first.trim()) ? first : "";
}

// A request that never reached the server (offline, DNS, server down) rejects with the
// browser's own words ("Failed to fetch", "NetworkError when attempting to fetch resource.",
// "Load failed"). Those are not sentences for a customer: say what happened instead.
export const OFFLINE_MESSAGE = OFFLINE;
export function isNetworkFailure(e) {
	return (
		!!e &&
		!e.status &&
		!(Array.isArray(e.messages) && e.messages.length) &&
		isBrowserNetworkText(e.message)
	);
}

export function errMessage(e, fallback = GENERIC_ERROR_MESSAGE) {
	if (isSessionExpired(e)) return SESSION_EXPIRED_MESSAGE;
	if (isNetworkFailure(e)) return OFFLINE_MESSAGE;
	// The server's OWN explicit message always wins, even on a 401/403 (round-4
	// review F1): frappe.throw("You do not have permission to disconnect this
	// model") is a real, actionable remedy, and burying it under a blanket
	// "session expired" sentence sends the customer through a re-auth into the
	// SAME 403 for a reason expiry never caused - a misdiagnosis loop that is
	// arguably worse than the crash this file was written to fix.
	const crashed = isInternalCrash(e);
	const specific = messageText((!crashed && (serverSentMessage(e) || ownMessage(e))) || "");
	if (specific) return specific;
	// Only once there is nothing specific to show does a 401/403 get named
	// plainly, since an expired session / logged-out tab / permission change is
	// still the single most likely cause of an error this formatter otherwise
	// cannot explain. This outranks `fallback` deliberately: "sign in again" is
	// an actionable remedy, a caller's "Could not save." is not.
	const status = statusOf(e);
	if (status === 401 || status === 403) return SESSION_EXPIRED_MESSAGE;
	const what = messageText(fallback);
	const why = statusCause(e);
	if (!why) return what;
	return what && what !== GENERIC_ERROR_MESSAGE ? `${closed(what)} ${why}` : why;
}

// Frappe HTML-escapes throw() messages before they reach the client, so a backend
// "Settings -> Developer" arrives as "Settings -&gt; Developer" and would render
// literally if shown as-is. Decode entities and drop tags by parsing into an inert
// document (DOMParser: no script runs and no image loads, which a detached
// element's innerHTML does not guarantee). Text only, and bounded in length.
// The caps are guards against an absurd payload, not formatting: a long validation
// message is shown whole.
export const MAX_MESSAGE_CHARS = 4000;
const MAX_SOURCE_CHARS = 50000;
const MAX_PAYLOAD_CHARS = 200000;

export function messageText(raw) {
	const src = String(raw ?? "").slice(0, MAX_SOURCE_CHARS);
	if (typeof DOMParser === "undefined") return clip(src.trim());
	const doc = new DOMParser().parseFromString(src, "text/html");
	// A message that is nothing but markup has no text: the caller's fallback speaks.
	return clip((doc.body.textContent || "").trim());
}

function clip(text) {
	return text.length > MAX_MESSAGE_CHARS ? text.slice(0, MAX_MESSAGE_CHARS - 1) + "…" : text;
}

// The first message in a response's `_server_messages` (a JSON array of JSON
// strings), or "". Never throws, whatever the payload looks like.
export function firstServerMessage(raw) {
	if (typeof raw !== "string" || raw.length > MAX_PAYLOAD_CHARS) return "";
	try {
		const list = JSON.parse(raw);
		const first = Array.isArray(list) ? list[0] : list;
		const entry = typeof first === "string" ? JSON.parse(first) : first;
		return entry && typeof entry.message === "string" ? entry.message : "";
	} catch {
		return "";
	}
}

// errMessage() returns PLAIN TEXT: it decodes entities so a text sink renders
// "Settings -> Developer" rather than "Settings -&gt; Developer". That decode is
// unsafe in an HTML sink, and frappe-ui's Toast is one - Toast.vue binds its
// `message` prop with `v-html`. So the round trip through a toast is:
//
//   frappe.throw(user_value)  ->  server escapes once  ->  "&lt;img onerror=...&gt;"
//   errMessage()              ->  decodes              ->  "<img onerror=...>"
//   toast.error(...)          ->  v-html re-parses     ->  a LIVE <img> element
//
// The escaping that made the value safe is exactly what errMessage() removes,
// so the plain text has to be re-escaped on its way into an HTML sink. Use this
// for toast.*() and any other v-html binding; use errMessage() for `{{ }}`,
// textContent, and ChatView's own notify(), which interpolate as text.
// The single escape implementation in the frontend. pages/skills/escapeHtml.js
// re-exports this as `esc`, which is the name the skills review flow already
// imports at its own v-html sink (frappe-ui's ConfirmDialog).
const HTML_ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
export function escapeHtml(v) {
	// One pass over the string, so the "&" rewritten for "<" is never re-escaped.
	return String(v ?? "").replace(/[&<>"']/g, (c) => HTML_ESCAPES[c]);
}

export function errHtml(e, fallback) {
	return escapeHtml(errMessage(e, fallback));
}

// One implementation for desktop, Desk, and mobile; Python uses its rule data.
export {
	turnErrorInfo,
	subscriptionUpstreamFromError,
} from "../../../jarvis/public/js/turn_errors.mjs";
