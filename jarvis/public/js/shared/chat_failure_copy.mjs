// Plain words for a chat action that failed before any model ran (a send, a confirm, a load,
// an upload, a rename). The single source for the session-expired and offline sentences and for
// spotting the browser's own network-failure text: the desktop app's frontend/src/lib/errors.js
// imports them from here, and the mobile app and the Desk widget use this module directly.
// The send-refusal sentences below mirror frontend/src/lib/sendRejectionCopy.js; a test there
// fails if the two tables drift.

export const SESSION_EXPIRED =
  "Your session has expired. Please sign in again.";
export const OFFLINE =
  "Jarvis could not reach the server. Check your internet connection and try again.";

const BROWSER_NETWORK_TEXT =
  /^(failed to fetch|networkerror\b|load failed|network request failed)/i;

// The browser's own words for a request that never reached the server.
export function isBrowserNetworkText(message) {
  return BROWSER_NETWORK_TEXT.test(String(message || "").trim());
}

// What the server said on purpose (frappe.throw), as plain text, or "".
function serverSentence(e) {
  const first = e && Array.isArray(e.messages) ? e.messages[0] : "";
  if (typeof first !== "string") return "";
  return first
    .replace(/<[^>]*>/g, "")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&amp;/g, "&")
    .trim()
    .slice(0, MAX_REASON_CHARS);
}

// "session" | "refused" | "offline" | "other". Total: any value, including undefined, is safe.
// A 403 the server explained is a permission refusal ("refused"): its own sentence says what to
// do, and "sign in again" would send the user through a login into the same refusal. A 401, or
// a 403 with nothing said, is most likely an expired session (same rule as errors.js).
export function failureKind(e) {
  if (!e || typeof e !== "object") return "other";
  if (e.status === 401) return "session";
  if (e.status === 403) return serverSentence(e) ? "refused" : "session";
  const spoke = Array.isArray(e.messages) && e.messages.length > 0;
  // jQuery (the Desk's frappe.call) reports a dead connection as status 0 / readyState 0;
  // fetch (frappe-ui) throws the browser's own TypeError text.
  if (e.status === 0 && !spoke) return "offline";
  if (!e.status && !spoke && isBrowserNetworkText(e.message)) {
    return "offline";
  }
  return "other";
}

// `fallback` is the sentence for every other failure. It should already carry the next step.
export function failureCopy(e, fallback) {
  const kind = failureKind(e);
  if (kind === "session") return SESSION_EXPIRED;
  if (kind === "refused") return serverSentence(e);
  if (kind === "offline") return OFFLINE;
  return fallback;
}

// A send the server refused ({ ok: false, reason }). Returns a sentence, or "" for a reason
// this table does not know (the caller then uses its own fallback). Same copy as the desktop
// app's sendRejectionCopy.js.
const WINDOW_COPY = {
  Daily:
    "You reached today's usage limit. It resets at midnight. Wait, or ask your workspace admin to raise it.",
  Weekly:
    "You reached this week's usage limit. It resets on Sunday. Wait, or ask your workspace admin to raise it.",
  Monthly:
    "You reached this month's usage limit. It resets on the 1st. Wait, or ask your workspace admin to raise it.",
};

export function refusalCopy(reason, brand, envelope) {
  const name = (brand || "").trim() || "Jarvis";
  const known = {
    maintenance: `${name} is paused for an upgrade. Wait a few minutes, then send your message again.`,
    usage_limit:
      WINDOW_COPY[envelope && envelope.limit_period] ||
      `You reached your usage limit. Ask your ${name} workspace admin to raise it.`,
    llm_not_configured:
      "No AI model is connected. Connect one in Settings → AI models.",
    workspace_resetting:
      "Your workspace is being rebuilt by an admin. Wait a few minutes, then send your message again.",
    queue_full: `${name} is busy and too many messages are waiting, so yours was not accepted. Wait one minute, then send it again.`,
    already_claimed:
      "That message was already sent. Sending it again could repeat the work. Check the chat for the answer.",
    subscription_suspended:
      "Your subscription has lapsed. Renew it to keep chatting.",
  };
  return typeof reason === "string" && Object.hasOwn(known, reason)
    ? known[reason]
    : "";
}

// A queued turn that was cancelled ({ kind: "turn:cancelled", reason }). The server sends a
// sentence it wrote (jarvis.chat.admission USER_CANCEL_REASON, AGE_OUT_REASON), which reads
// fine. A machine code or JSON-looking text never does: those get one plain sentence.
export const CANCEL_FALLBACK =
  "Your waiting request was cancelled. Send it again.";

export function cancelCopy(reason) {
  const text = typeof reason === "string" ? reason.trim() : "";
  return /\s/.test(text) && !/[{}]|Traceback/.test(text)
    ? text
    : CANCEL_FALLBACK;
}

// Why an AI change got stuck ("Your last AI update didn't finish" banner). The server sends one
// closed token, `apply_state`, on the llm_apply_stuck readiness reply. Each row is the cause,
// then the step an admin takes. A member is always sent to their admin.
const APPLY_STUCK_ROWS = {
  pending: [
    "Your AI change was sent, but no confirmation came back.",
    "Select Retry to send it again.",
  ],
  waiting: [
    "Your AI change is still waiting its turn.",
    "Wait a few minutes. If it does not finish, select Retry.",
  ],
  unreachable: [
    "Your ERP could not send the AI change: the connection failed.",
    "Select Retry. If it fails again, report the problem to support.",
  ],
  rate_limited: [
    "Too many requests were in progress when your AI change was sent.",
    "Wait a few minutes, then select Retry.",
  ],
};
const APPLY_STUCK_MEMBER_STEP = "Ask your workspace admin to retry the change.";

// The cause and the next step for a stuck AI change, or "" for a missing or unknown token (the
// caller then keeps its own sentence).
export function applyStuckCopy(state, isAdmin) {
  if (
    typeof state !== "string" ||
    !Object.prototype.hasOwnProperty.call(APPLY_STUCK_ROWS, state)
  )
    return "";
  const [cause, adminStep] = APPLY_STUCK_ROWS[state];
  return `${cause} ${isAdmin ? adminStep : APPLY_STUCK_MEMBER_STEP}`;
}

// Mirrors MAX_MESSAGE_CHARS in frontend/src/lib/errors.js (smaller, for the panel).
const MAX_REASON_CHARS = 300;

// Best human-readable reason in a Frappe error body: _server_messages (a JSON
// list of JSON strings), then message, then exception. HTML tags are stripped.
export function serverReason(body) {
  if (!body || typeof body !== "object") return "";
  let text = "";
  try {
    const first = JSON.parse(body._server_messages || "[]")[0];
    text = first ? JSON.parse(first).message || "" : "";
  } catch (e) {
    text = "";
  }
  if (!text && typeof body.message === "string") text = body.message;
  if (!text && typeof body.exception === "string") {
    // Only the text after the first colon; a bare class name is no use to users.
    text = body.exception.split(":").slice(1).join(":");
  }
  text = text
    .replace(/<\/?[a-zA-Z][^>]*>/g, " ")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&#(\d+);/g, (_m, n) => String.fromCharCode(Number(n)))
    .replace(/&amp;/g, "&")
    .replace(/\s+/g, " ")
    .trim();
  return text.length > MAX_REASON_CHARS
    ? text.slice(0, MAX_REASON_CHARS - 1) + "…"
    : text;
}

// A file that would not upload. `e.status` and `e.serverReason` come from the uploader
// (widget panel_api.mjs, mobile api.js); the server's own sentence, such as "File type is not
// allowed", is already plain and says the fix.
export function uploadFailureCopy(e, fileName = "") {
  // A refusal the server explained (no permission for this file) is its own sentence.
  if (
    e &&
    e.status === 403 &&
    typeof e.serverReason === "string" &&
    e.serverReason.trim()
  )
    return e.serverReason.trim();
  const kind = failureKind(e);
  if (kind === "session") return SESSION_EXPIRED;
  if (kind === "refused") return serverSentence(e);
  if (kind === "offline") return OFFLINE;
  const what = fileName ? `"${fileName}"` : "That file";
  if (e && e.status === 413)
    return `${what} is bigger than the upload limit, so it was not attached. Shrink or split the file, then attach it again.`;
  if (e && typeof e.serverReason === "string" && e.serverReason)
    return e.serverReason;
  if (e && [502, 503, 504].includes(e.status))
    return `${what} was not attached because the server is restarting. Wait 5 minutes, then try again.`;
  return `${what} was not attached and the server sent no reason. Try again once. If it fails again, report the problem.`;
}
