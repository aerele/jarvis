// Shared by desktop, Desk and mobile. Python reads the same ordered rules.
import rules from "./turn_error_rules.mjs";

const compiled = rules.map((rule) => ({
  ...rule,
  test: new RegExp(rule.pattern, "i"),
}));
const byCode = Object.fromEntries(compiled.map((rule) => [rule.code, rule]));
const MAX_CLASSIFY_CHARS = 8192;
// The text the server stores on a reply a gateway restart cut off (the partial answer is kept
// above it). chat/turn_recovery.py writes the same literal; the rule data pins it.
export const RESTART_ERROR_MESSAGE = byCode.restarted.message;

// Chat-subscription sign-ins. The labels and the upstream patterns live in the
// subscription-expired rule data, which chat/error_taxonomy.py also reads.
const SUBSCRIPTION = byCode["subscription-expired"].upstreams;
export const SUBSCRIPTION_LABELS = SUBSCRIPTION.labels;
// `providers=<id>` is how CLIProxy names the account that failed.
const PROVIDERS_TOKEN = /providers=([a-z]+)/i;
const SIGNAL = new RegExp(SUBSCRIPTION.signal, "i");
const MENTIONS = Object.entries(SUBSCRIPTION.mentions).map(
  ([upstream, pattern]) => [upstream, new RegExp(pattern, "gi")]
);
// The message's persisted provider id, when the text names no upstream.
const PROVIDER_ALIASES = {
  openai: "openai",
  "openai-codex": "openai",
  anthropic: "anthropic",
  anthropic_cli: "anthropic",
  "claude-cli": "anthropic",
  xai: "xai",
  kimi: "kimi",
  moonshot: "kimi",
};

function toText(raw) {
  return (
    typeof raw === "object" && raw !== null
      ? JSON.stringify(raw)
      : String(raw ?? "")
  ).slice(0, MAX_CLASSIFY_CHARS);
}

// Which subscription upstream an error text is about: "openai" | "anthropic" |
// "xai" | "kimi", or "" when it cannot be told. A `providers=<id>` token wins;
// else the upstream named nearest BEFORE the first sign-in-dead signal (the one
// that failed in "openai/gpt: 500 auth_unavailable ... | xai/grok: timeout"),
// else the first one after it. `contextProvider` is the chat message's own
// provider id, used only when the text names nothing.
// KEEP IN SYNC with subscription_upstream_from_error in chat/error_taxonomy.py
// (fixtures/subscription_upstreams.json pins both).
export function subscriptionUpstreamFromError(raw, contextProvider = "") {
  const text = toText(raw);
  const token = PROVIDERS_TOKEN.exec(text)?.[1].toLowerCase();
  // Own keys only: "providers=constructor" must not resolve to a prototype member.
  const named = Object.hasOwn(SUBSCRIPTION.providerTokens, token)
    ? SUBSCRIPTION.providerTokens[token]
    : "";
  if (named) return named;
  const signalAt = SIGNAL.exec(text)?.index ?? text.length;
  let before = null;
  let after = null;
  for (const [upstream, pattern] of MENTIONS) {
    for (const match of text.matchAll(pattern)) {
      if (match.index < signalAt) {
        if (!before || match.index > before.at)
          before = { upstream, at: match.index };
      } else if (!after || match.index < after.at) {
        after = { upstream, at: match.index };
      }
    }
  }
  const nearest = before || after;
  if (nearest) return nearest.upstream;
  if (/refresh_token_/i.test(text)) return "openai";
  if (
    /\/login|\bnot logged in\b|oauth session expired and could not be refreshed/i.test(
      text
    )
  )
    return "anthropic";
  return PROVIDER_ALIASES[String(contextProvider || "").toLowerCase()] || "";
}
// Routing / inference hosts: when one of these is named it is the provider
// that answered, whatever model brand the text also mentions.
const HOSTS = new Set(["openrouter", "groq", "together"]);
// Official status destinations only; never turn a URL in an error into a link.
// An OpenAI-compatible endpoint does not identify OpenAI as the provider.
// [key, status page name, status URL, pattern, the name a card shows]
const providers = [
  [
    "openrouter",
    "OpenRouter",
    "https://status.openrouter.ai/",
    /\bopenrouter\b/i,
    "OpenRouter",
  ],
  ["groq", "Groq", "https://groqstatus.com/", /\bgroq\b/i, "Groq"],
  [
    "together",
    "Together AI",
    "https://status.together.ai/",
    // Suffix is mandatory: bare "together" is ordinary prose ("all retries
    // failed together"), and this entry outranks model-author matches.
    /\btogether(?:\.ai|\s?ai|computer)\b/i,
    "Together AI",
  ],
  [
    "anthropic",
    "Claude",
    "https://status.claude.com/",
    /\b(anthropic|claude)\b/i,
    "Claude",
  ],
  [
    "openai",
    "OpenAI / ChatGPT",
    "https://status.openai.com/",
    /\b(openai(?![_ -]compat)|chatgpt|codex)\b/i,
    "OpenAI",
  ],
  [
    "google",
    "Google Gemini",
    "https://aistudio.google.com/status",
    /\b(google|gemini)\b/i,
    "Gemini",
  ],
  [
    "mistral",
    "Mistral AI",
    "https://status.mistral.ai/",
    /\bmistral\b/i,
    "Mistral",
  ],
  [
    "deepseek",
    "DeepSeek",
    "https://status.deepseek.com/",
    /\bdeepseek\b/i,
    "DeepSeek",
  ],
  ["xai", "xAI", "https://status.x.ai/", /\b(xai|x\.ai|grok)\b/i, "Grok"],
  [
    "moonshot",
    "Moonshot / Kimi",
    "https://status.moonshot.cn/",
    /\b(moonshot|kimi)\b/i,
    "Kimi",
  ],
];
function providerFor(raw, context) {
  // Persisted actual provider outranks model names (e.g. Claude via OpenRouter).
  if (context?.provider) {
    const id = String(context.provider).toLowerCase();
    return providers.find(
      ([key]) =>
        key === id ||
        (key === "google" && id === "gemini") ||
        (key === "openai" && id === "openai-codex")
    );
  }
  // Do not infer a hosting company from a model name alone or the current
  // model picker: failover may have used a different connection for this run.
  if (/openai[_ -]compat|\b(ollama|vllm|azure|bedrock|vertex)\b/i.test(raw))
    return;
  const matches = providers.filter(([, , , pattern]) => pattern.test(raw));
  const hosts = matches.filter(([key]) => HOSTS.has(key));
  // Exactly one host named: it outranks model brands ("claude via openrouter").
  // Two hosts, or several brands and no host: ambiguous, so no link.
  if (hosts.length === 1) return hosts[0];
  return matches.length === 1 && hosts.length === 0 ? matches[0] : undefined;
}

// A provider id from a "provider/model:" prefix, a subscription upstream or the message row.
function providerByKey(id) {
  const key = String(id || "").toLowerCase();
  const upstream = Object.hasOwn(PROVIDER_ALIASES, key)
    ? PROVIDER_ALIASES[key]
    : "";
  const wanted =
    upstream === "kimi"
      ? "moonshot"
      : upstream || (key === "gemini" ? "google" : key);
  return providers.find(([name]) => name === wanted);
}

// The card names a ChatGPT plan "ChatGPT", not "OpenAI": that is the account the customer pays for.
const CHATGPT_NAMED = /\b(?:chatgpt|codex)\b/i;
const PLAN = /\b(plus|pro|team|max|business|enterprise) plan\b/i;

function providerName(entry, text, upstream) {
  const key = entry?.[0] || "";
  if (
    upstream === "openai" ||
    ((!key || key === "openai") && CHATGPT_NAMED.test(text)) ||
    (key === "openai" && PLAN.test(text))
  )
    return "ChatGPT";
  return entry?.[4] || "";
}

// The name a dead subscription sign-in goes by, on the card and on its Reconnect button alike.
function upstreamName(upstream) {
  return (
    providerName(providerByKey(upstream), "", upstream) ||
    SUBSCRIPTION_LABELS[upstream]
  );
}

// Codes that say "the provider failed" without saying why. A dead sign-in on a pool tenant arrives
// this way (CLIProxy's 503 is flattened to a bare "provider internal error"), so these are the only
// codes the site's own expired-sign-in state may upgrade. Specific causes (authentication, quota,
// rate-limit, safety, ...) are never overridden, nor is empty-reply-tools: its warning that some
// actions may already be done must stay.
const GENERIC_CODES = new Set([
  "provider",
  "gateway",
  "service-unavailable",
  "internal",
  "empty-reply",
]);
// "openai_compat/gpt-5.6-terra" and "gpt-5.6-terra" are the same model.
const bareModel = (id) =>
  String(id ?? "")
    .trim()
    .split("/")
    .pop();

// A failed turn's row has no `model` (only answered turns are stamped), but the agent runtime writes
// "<provider>/<model> request failed (...)" into the error, so read the model from there.
const FAILED_MODEL =
  /^[\s\p{Extended_Pictographic}\uFE0F]*[\w.-]+\/([\w.:+-]+) request failed/u;

function expiredUpstreamFor(code, context, text) {
  const map = context?.expiredModels;
  const model = bareModel(context?.model) || FAILED_MODEL.exec(text)?.[1] || "";
  if (!model || !map || !GENERIC_CODES.has(code)) return "";
  for (const [id, entry] of Object.entries(map)) {
    if (
      bareModel(id) === model &&
      Object.hasOwn(SUBSCRIPTION_LABELS, entry?.upstream)
    )
      return entry.upstream;
  }
  return "";
}

function inferCode(text) {
  return compiled.find((rule) => rule.test.test(text))?.code || "gateway";
}

// The code and the flags of one error text; the card is built from them separately.
function singleErrorInfo(text, explicitCode, context) {
  const inferred = inferCode(text);
  // Older servers publish broad gateway/provider codes. Refine those from
  // the saved text too, so historical and live errors get the same remedy.
  let code =
    !explicitCode || ["gateway", "provider"].includes(explicitCode)
      ? inferred === "gateway"
        ? explicitCode || inferred
        : inferred
      : explicitCode;
  // A dead chat-subscription sign-in needs an upstream to name. Without one, or
  // when the caller says the workspace has no subscription row for it (an array
  // that lacks it; undefined means "unknown"), the plain authentication copy fits.
  let upstream = "";
  if (code === "subscription-expired") {
    upstream = subscriptionUpstreamFromError(text, context?.provider);
    const known = context?.subscriptionUpstreams;
    if (!upstream || (Array.isArray(known) && !known.includes(upstream)))
      code = "authentication";
  }
  // The site already holds this model's sign-in as expired (admin poll): a generic failure on
  // that model is that sign-in, whatever the flattened error text says.
  const expiredUpstream = expiredUpstreamFor(code, context, text);
  if (expiredUpstream) {
    code = "subscription-expired";
    upstream = expiredUpstream;
  }
  // A code this build does not know (a newer server) gets the no-cause rows, never the crash copy.
  const rule = Object.hasOwn(byCode, code) ? byCode[code] : byCode.gateway;
  if (code === "subscription-expired") {
    return {
      code,
      rule,
      retryable: rule.retryable,
      support: false,
      statusUrl: "",
      statusLabel: "",
      action: "reconnect",
      actionLabel: `Reconnect ${upstreamName(upstream)}`,
      upstream,
    };
  }
  // A status link supplements the cause-specific guidance; it must not
  // turn a timeout or connection failure into an asserted provider outage.
  const provider = rule.status ? providerFor(text, context) : undefined;
  return {
    code,
    rule,
    retryable: rule.retryable,
    support: rule.support === true,
    statusUrl: provider?.[2] || "",
    statusLabel: provider ? `Check ${provider[1]} status` : "",
  };
}

// "All models failed (2): <provider>/<model>: <reason> | <provider>/<model>: <reason>" is how the
// agent runtime reports a failover run in which every model failed. Each part names its own cause,
// and they often differ (one model out of allowance, another signed out), so one headline for the
// whole text hides the one the customer can act on.
// KEEP IN SYNC with model_failures in chat/error_taxonomy.py (fixtures/model_failures.json pins both).
const FAILOVER_HEAD = /\bAll models failed \((\d+)\):\s*/i;
const FAILOVER_PART = /^([\w.-]+)\/([^\s:]+):\s*\S/;
// A part stored cut before its colon still names its provider ("anthropic/claude-...").
const CLIPPED_PROVIDER = /^([\w.-]+)\//;
// A pool proxy answers under its own alias; the model it was asked for is named in the reason.
const NAMED_MODEL = /\bfor model ([\w.:+-]+)/i;
const RETRY_AFTER = /\bretry-after:\s*(\d+)\s*s/i;
// "Try again in ~29 min", "resets in 2 hours", "retry in 3 days".
const WAIT_IN =
  /\b(?:try again|retry|resets?)\s+in\s+(?:about\s+|~\s*)?(\d{1,7})\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h|days?|d)\b/i;
const UNIT_SECONDS = { s: 1, m: 60, h: 3600, d: 86400 };
// "Provider openai is in cooldown" / "... has auth issue (skipping all models)" are the effect of an
// earlier failure of that provider, not causes of their own.
const COOLDOWN = /\bis in cooldown\b/i;
const AUTH_EFFECT = /\bhas auth issue\b/i;
const isEffect = (code, text) =>
  (code === "rate-limit" && COOLDOWN.test(text)) ||
  (code === "authentication" && AUTH_EFFECT.test(text));
// Older rows were stored cut at 240 characters ("... | anthropic/claude-...").
const CUT_TAIL = /(?:\.\.\.|\u2026)\s*$/;

// The wait an error text states, in seconds, or null.
function waitSeconds(text) {
  const retry = RETRY_AFTER.exec(text);
  if (retry) return Number(retry[1]);
  const wait = WAIT_IN.exec(text);
  return wait ? Number(wait[1]) * UNIT_SECONDS[wait[2][0].toLowerCase()] : null;
}

function failoverPart(segment, isLast) {
  const cut = isLast && CUT_TAIL.test(segment);
  const named = FAILOVER_PART.exec(segment);
  if (!named) {
    const bare = segment
      .replace(CUT_TAIL, "")
      .split("/")
      .pop()
      .replace(/:.*$/, "");
    return {
      model: bare ? `${bare}\u2026` : "",
      provider: CLIPPED_PROVIDER.exec(segment)?.[1].toLowerCase() || "",
      segment,
      causeText: segment,
      clipped: true,
      cut,
      code: "",
      cooldown: false,
      retryAfterS: null,
    };
  }
  const inferred = inferCode(segment);
  // A reason cut mid-sentence that no rule recognises says nothing.
  const code = cut && inferred === "gateway" ? "" : inferred;
  return {
    model: NAMED_MODEL.exec(segment)?.[1] || named[2],
    provider: named[1].toLowerCase(),
    // A pool proxy's own alias ("openai_compat/<alias>") names no model a customer knows.
    alias: /^openai[_-]compat$/i.test(named[1]) && !NAMED_MODEL.test(segment),
    segment,
    causeText: segment,
    clipped: false,
    cut,
    code,
    cooldown: isEffect(code, segment),
    retryAfterS: waitSeconds(segment),
  };
}

// A cooling-down model takes the cause a sibling of the same provider names.
function inheritCooldownCause(parts) {
  for (const part of parts) {
    if (!part.cooldown) continue;
    const cause = parts.find(
      (other) =>
        other.provider === part.provider &&
        !other.cooldown &&
        other.code &&
        other.code !== "gateway"
    );
    if (cause)
      Object.assign(part, {
        code: cause.code,
        cooldown: false,
        causeText: cause.causeText,
        retryAfterS: cause.retryAfterS,
      });
  }
}

export function modelFailures(raw) {
  const text = toText(raw);
  const head = FAILOVER_HEAD.exec(text);
  if (!head) return [];
  const count = Number(head[1]);
  const pieces = text
    .slice(head.index + head[0].length)
    .split(/\s+\|\s+/)
    .map((piece) => piece.trim());
  // After the N parts the head announces, a piece with no "provider/model:" prefix is the run's
  // own summary of the last failure: it adds to that model's cause and is never a model.
  const summary = [];
  const parts = [];
  pieces.forEach((segment, i) => {
    if (i >= count && !FAILOVER_PART.test(segment)) summary.push(segment);
    else parts.push(failoverPart(segment, i === pieces.length - 1));
  });
  const last = [...parts].reverse().find((part) => !part.clipped);
  if (last && summary.length) {
    last.causeText = [last.segment, ...summary].join(" | ");
    last.code = inferCode(last.causeText);
    last.cooldown = isEffect(last.code, last.segment);
    last.retryAfterS = waitSeconds(last.causeText);
  }
  inheritCooldownCause(parts);
  return parts;
}

// "about 2 days" / "about 3 hours" / "about 20 minutes" for a wait in seconds.
export function waitPhrase(seconds) {
  const s = Number(seconds);
  if (!Number.isFinite(s) || s <= 0) return "";
  const unit = (n, word) => `about ${n} ${word}${n === 1 ? "" : "s"}`;
  if (s >= 36 * 3600) return unit(Math.round(s / 86400), "day");
  if (s >= 90 * 60) return unit(Math.round(s / 3600), "hour");
  return unit(Math.max(1, Math.round(s / 60)), "minute");
}

const WAIT_CODES = new Set(["quota", "rate-limit"]);

// The wait still left: Retry-After counts from when the turn failed (`failedAtMs`, when the caller
// knows it), not from now.
// Without the failure time the stated wait is reported as it was, never counted down from now.
function waitLeft(seconds, failedAtMs, nowMs = Date.now()) {
  if (!Number.isFinite(Number(seconds)) || Number(seconds) <= 0)
    return { phrase: "", over: false, known: false };
  if (!Number.isFinite(failedAtMs))
    return { phrase: waitPhrase(seconds), over: false, known: false };
  const left = (failedAtMs + Number(seconds) * 1000 - nowMs) / 1000;
  return left > 0
    ? { phrase: waitPhrase(left), over: false, known: true, seconds: left }
    : { phrase: "", over: true, known: true };
}

function resetLine(left) {
  if (left.over) return "It may have reset. Try again.";
  if (!left.phrase) return "Wait for it to reset.";
  return left.known
    ? `Resets in ${left.phrase}.`
    : `Resets ${left.phrase} after it failed.`;
}

// --- the card: what failed, why, what to do, whose side --------------------------------------

// Owner decision pending (tracker #125): quote the sender's own sentence on the card, or hide it.
const QUOTE_SENDER_TEXT = true;
const QUOTE_MAX = 160;
const PREFIX = /^[^\w]*([\w.-]+)\/([^\s:]+):\s*/;
// Long tokens with a digit (run ids, keys, hashes) never go into a quote.
const ID_TOKEN = /\b(?=[\w:-]*\d)[\w:-]{16,}\b/g;
// The runtime's bare "Agent run failed" carries no reason at all.
const NO_REASON = /^\W*(?:agent )?run failed\b(?:\s*\([^)]*\))?\W*$/i;
// chat/agent_client.py FAILED_FINAL_ERROR: the run ended with no output. Never quoted (its wording is
// the generic kind a card must not show); it reads as the model's empty reply.
const FAILED_FINAL =
  /^\W*the assistant could not complete this response and the turn ended without any output/i;
// The same file's "The assistant could not complete this response: <detail>": only the detail speaks.
const FAILED_DETAIL = /^\W*the assistant could not complete this response:\s*/i;
// "MCP connector google_drive failed: ...": a connector of the workspace, not the AI provider.
const CONNECTOR = /\bmcp connector(?: ([\w.-]+))? failed\b:?\s*/i;

// The first sentence of a text, without ids or a list, at most QUOTE_MAX characters; or "".
function firstSentence(text) {
  // Cut first: splitting the whole capped text on a long run of spaces is slow.
  const first = String(text)
    .slice(0, 400)
    .split(/\s+\|\s+/)[0]
    .replace(PREFIX, "")
    .replace(/^[^\w"']+/, "");
  const sentence = (first.match(/^[\s\S]*?[.!?](?=\s|$)/)?.[0] ?? first)
    .replace(ID_TOKEN, "")
    .replace(/\s+/g, " ")
    .trim();
  if (sentence.split(" ").length < 2) return "";
  return sentence.length <= QUOTE_MAX
    ? sentence
    : `${sentence.slice(0, QUOTE_MAX - 1).replace(/\s+\S*$/, "")}\u2026`;
}

// Texts never quoted on a card, wherever in the text they sit: a file path, a traceback or stack
// frame, a key or token, a URL or address with a host, an email address, markup. The card then
// says the message is saved for support instead.
const UNSAFE_QUOTE = [
  // "/home/frappe/x.py", "C:\app\x.py", "x.py line 12"
  /(?:^|[\s"'(=:])\/[\w.@-]{1,64}\/[\w.@-]|\b[a-z]:\\[\w\\]|\b[\w-]{1,64}\.(?:py|js|mjs|ts|go|rb|java|php)\b/i,
  // Python traceback, JS and Java stack frames
  /\btraceback \(most recent call|\bfile "[^"\n]{1,200}", line \d|\bat [\w$.<>]+ \([^)\n]{0,200}:\d+(?::\d+)?\)|\bat [\w$]+(?:\.[\w$<>]+)+\([\w$]+\.java:\d+\)/im,
  // Keys and tokens
  /\bbearer\s+[\w.~+/=-]{6,}|\bsk-[\w-]{6,}|\b(?:api[_-]?key|token|secret|password|passwd|authorization)\b\s*[:=]\s*["']?[\w.~+/=-]{6,}|\beyJ[\w-]{8,}\.|\b(?:gh[pousr]_|xox[abprs]-|AKIA)[\w-]{8,}/i,
  // URLs with a host, IP addresses, emails
  /\b[a-z][\w+.-]{1,15}:\/\/[^\s/]|\b\d{1,3}(?:\.\d{1,3}){3}\b|\blocalhost:\d|\b[\w.+-]{1,64}@[\w-]{1,64}\.[a-z]/i,
  // Markup
  /<\/?[a-z!][^>\n]{0,200}>/i,
];

function safeToQuote(text) {
  return !UNSAFE_QUOTE.some((pattern) => pattern.test(text));
}

// ONE sentence of the sender's text for the card, or "" while quoting is off or the text is unsafe.
function senderQuote(text) {
  return QUOTE_SENDER_TEXT && safeToQuote(text) ? firstSentence(text) : "";
}

const WINDOW =
  /\b(session|weekly|daily|monthly|hourly|5-hour|five-hour) limit\b/i;
// "resets 7:20am (UTC)", "resets Mon 9:00am": the provider's own reset time, kept as written.
const RESET_AT =
  /\bresets?\s+(?:at\s+|on\s+)?(\d[^\n|\u00b7\u2219]{0,30}|(?:mon|tue|wed|thu|fri|sat|sun|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+[^\n|\u00b7\u2219]{1,30})/i;
// "Nov 29, 9am (UTC)": a full date in UTC can be placed on the clock, so the card can tell
// when it has passed. The year is the failure's, or the next one for a date before it.
const RESET_UTC_DATE =
  /^(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+(\d{1,2}),?\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)\s*\(UTC\)/i;
function utcDateMs(stated, failedAtMs) {
  const m = RESET_UTC_DATE.exec(stated);
  if (!m || !Number.isFinite(failedAtMs)) return NaN;
  const month = MONTHS.findIndex((x) => x.toLowerCase() === m[1].toLowerCase());
  const hour = (Number(m[3]) % 12) + (m[5].toLowerCase() === "pm" ? 12 : 0);
  const year = new Date(failedAtMs).getUTCFullYear();
  const at = (y) => Date.UTC(y, month, Number(m[2]), hour, Number(m[4] || 0));
  return at(year) < failedAtMs - 24 * 3600 * 1000 ? at(year + 1) : at(year);
}
// Claude's "usage limit reached|1760000000": the reset as epoch seconds.
const RESET_EPOCH = /usage limit reached\|(\d{10})\b/i;
const KEY_REJECTED =
  /api[_ -]?key|x-api-key|incorrect api key|api_key_invalid/i;
const NOT_CONNECTED =
  /\bnot connected\b|no (?:auth|credentials?|api key) (?:found|configured|available)/i;
const NOT_IN_PLAN = /\bplan\b|not allowed|does not have (?:access|permission)/i;
const WEEKDAYS = [
  "Sunday",
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
];

const MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");
const WEEK_MS = 6 * 24 * 3600 * 1000;

const sameDay = (a, b) =>
  new Date(a).toDateString() === new Date(b).toDateString();

// "3:01 PM" when both the reset and the failure are today. Otherwise the day goes with it:
// "Monday 3:01 PM" within a week of now, "Sat 19 Dec, 3:01 PM" further off. Built by hand:
// locale formatting differs between browsers and Node builds.
function clockTime(ms, failedAtMs, nowMs) {
  const at = new Date(ms);
  const hours = at.getHours();
  const time = `${hours % 12 || 12}:${String(at.getMinutes()).padStart(
    2,
    "0"
  )} ${hours < 12 ? "AM" : "PM"}`;
  if (sameDay(ms, nowMs) && sameDay(failedAtMs, nowMs)) return time;
  if (Math.abs(ms - nowMs) < WEEK_MS) return `${WEEKDAYS[at.getDay()]} ${time}`;
  const day = WEEKDAYS[at.getDay()].slice(0, 3);
  return `${day} ${at.getDate()} ${MONTHS[at.getMonth()]}, ${time}`;
}

// When a usage limit resets: a clock time (with `ms`, to tell whether it already passed), or
// (without the failure time) a wait to state as given.
function resetWhen(text, waitS, failedAtMs, nowMs) {
  const at = (ms) => ({ time: clockTime(ms, failedAtMs, nowMs), wait: "", ms });
  if (waitS && Number.isFinite(failedAtMs))
    return at(failedAtMs + waitS * 1000);
  // Without the failure time the card prints no clock at all, even for an exact reset.
  const epoch = Number.isFinite(failedAtMs) ? RESET_EPOCH.exec(text) : null;
  if (epoch) return at(Number(epoch[1]) * 1000);
  const stated = RESET_AT.exec(text);
  if (stated) {
    const written = stated[1].trim().replace(/[.,;:]+$/, "");
    const ms = utcDateMs(written, failedAtMs);
    return Number.isFinite(ms) ? at(ms) : { time: written, wait: "", ms: NaN };
  }
  return { time: "", wait: waitS ? waitPhrase(waitS) : "", ms: NaN };
}

// The caller's clock: `context.nowMs` (tests, replays), else the real one.
function nowOf(context) {
  return Number.isFinite(context?.nowMs) ? context.nowMs : Date.now();
}

// "one minute" / "12 minutes" / "3 hours" for a wait that reads "{minutes} minutes" in the copy.
function minutesPhrase(seconds) {
  const s = Number(seconds);
  const m = Math.max(1, Math.round(s / 60));
  if (!Number.isFinite(s) || s <= 0 || m === 1) return "one minute";
  return s < 90 * 60 ? `${m} minutes` : waitPhrase(s).replace(/^about /, "");
}

// "google_drive" -> "Google Drive".
function readableName(id) {
  return String(id || "")
    .split(/[_.-]+/)
    .filter(Boolean)
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1).toLowerCase())
    .join(" ");
}

// Everything a card can say about one cause, read from its text and the caller's context.
function factsFor(text, info, context, model) {
  const prefix = PREFIX.exec(text);
  const connector = CONNECTOR.exec(text);
  // The words a quote may take: never the connector head or the product's own wrapper.
  const spoken = connector
    ? text.slice(connector.index + connector[0].length)
    : text.replace(FAILED_DETAIL, "");
  const entry = info.upstream
    ? providerByKey(info.upstream)
    : prefix
    ? providerByKey(prefix[1])
    : providerFor(text, context);
  const waitS = waitSeconds(text);
  const plan = PLAN.exec(text)?.[1] || "";
  return {
    text,
    prefix: Boolean(prefix),
    provider: providerName(entry, text, info.upstream),
    model:
      model ||
      bareModel(context?.model) ||
      FAILED_MODEL.exec(text)?.[1] ||
      NAMED_MODEL.exec(text)?.[1] ||
      prefix?.[2] ||
      "",
    plan: plan && plan[0].toUpperCase() + plan.slice(1).toLowerCase(),
    window: WINDOW.exec(text)?.[1].toLowerCase() || "",
    waitS,
    connector: connector ? readableName(connector[1]) : "",
    fromConnector: Boolean(connector),
    // Whether there is a sentence to quote, whatever the quote switch says.
    // A text held back as unsafe still has a message: the card says it is saved for support.
    hasSentence: Boolean(firstSentence(spoken)) || !safeToQuote(spoken),
    quote: senderQuote(spoken),
    // The server's own cancel note, always shown as written.
    sentence: info.code === "cancelled" ? firstSentence(text) : "",
  };
}

// Which of the rule's rows fits this text: the rule itself, or one of its named variants.
function copyFor(rule, facts, when) {
  const variant = (name) => rule.variants?.[name] || rule;
  switch (rule.code) {
    case "quota":
      if (!when.time && !when.wait) return variant("noTime");
      if (facts.window) return variant(when.past ? "windowPast" : "window");
      return when.past ? variant("past") : rule;
    case "rate-limit":
      if (COOLDOWN.test(facts.text))
        return variant(when.past ? "cooldownPast" : "cooldown");
      return when.past ? variant("past") : rule;
    case "timeout":
    case "service-unavailable":
    case "provider":
      // No provider named anywhere: the card cannot say whose side stopped answering.
      return facts.provider ? rule : variant("noProvider");
    case "authentication":
      if (NOT_CONNECTED.test(facts.text)) return variant("notConnected");
      return KEY_REJECTED.test(facts.text) ? variant("keyRejected") : rule;
    case "model-unavailable":
      return NOT_IN_PLAN.test(facts.text) ? variant("notInPlan") : rule;
    case "gateway":
      if (NO_REASON.test(facts.text) || !facts.hasSentence) return rule;
      if (facts.fromConnector) return variant("connectorText");
      return facts.prefix ? variant("providerText") : variant("unsortedText");
    case "cancelled":
      if (/^\W*waited too long in the queue/i.test(facts.text))
        return variant("queue");
      return /^\W*stopped before it started/i.test(facts.text)
        ? variant("stopped")
        : rule;
    default:
      return rule;
  }
}

const FALLBACK = {
  provider: "your AI provider",
  model: "the AI model",
  connector: "the connector",
};

// Fill a copy line. A name the text did not give reads "your AI provider" / "the AI model".
function fill(template, values) {
  let out = String(template || "");
  if (!values.time && values.wait)
    out = out
      .replace(/\buntil \{time\}/g, `for ${values.wait} after it failed`)
      .replace(/\bafter \{time\}/g, `${values.wait} after it failed`);
  if (!values.connector)
    out = out
      .replace(/\b(the|our) \{connector\} connector\b/gi, "$1 connector")
      .replace(/^\{connector\} connector\b/, "A connector")
      .replace(/^\{connector\}(?= sign-in| \u00b7)/, "Connector");
  out = out
    .replace(/\{minutes\} minutes/g, values.minutes || "one minute")
    .replace(/\b(the|your|our) \{(provider|model)\}/gi, (match, article, key) =>
      values[key]
        ? `${article} ${values[key]}`
        : `${article} ${FALLBACK[key].replace(/^\w+ /, "")}`
    )
    .replace(/\{(\w+)\}/g, (match, key, at, whole) => {
      if (values[key]) return values[key];
      const fallback = FALLBACK[key] || "";
      // A title names the limit, not its owner: "AI provider weekly limit reached".
      if (key === "provider" && at === 0 && / limit reached$/.test(whole))
        return "AI provider";
      const startsSentence = at === 0 || /[.!?]\s+$/.test(whole.slice(0, at));
      return startsSentence
        ? fallback.charAt(0).toUpperCase() + fallback.slice(1)
        : fallback;
    });
  return out
    .replace(/ {2,}/g, " ")
    .replace(/ ([.,:])/g, "$1")
    .trim();
}

// "A", "A and B", "A, B and C".
function nameList(names) {
  return names.length > 1
    ? `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`
    : names[0] || "";
}

function sideLabel(key, names, brand, template = "", values = {}) {
  if (template) return fill(template, { ...values, brand });
  switch (key) {
    case "provider":
      return `${nameList(names) || "AI provider"} side \u00b7 not ${brand}`;
    case "jarvis":
      return `${brand} side`;
    case "erp":
      return `Your ERP \u00b7 not ${brand}`;
    case "setup":
      return "Your workspace setup";
    case "you":
      return "Your input";
    case "other":
      return `Network \u00b7 not ${brand}`;
    default:
      return "Side not confirmed";
  }
}

function brandOf(context) {
  return String(context?.brand || "").trim() || "Jarvis";
}

// A pass-on line names the failure's reference only when the caller has one.
function passOnLine(template, values) {
  if (!template) return "";
  const line = values.ref
    ? template
    : template.replace(/\s*[^.]*\{ref\}[^.]*\./, "");
  return fill(line, values);
}

// "Pick another provider's model" is a step only when the workspace has one to pick.
const OTHER_PROVIDER_STEP = /\banother provider's model\b/i;

function offeredSteps(steps, context) {
  if (context?.otherProviders === true) return steps;
  return steps
    .filter((step) => !OTHER_PROVIDER_STEP.test(step))
    .map((step, i) =>
      i === 0 && /^Or /.test(step)
        ? step.charAt(3).toUpperCase() + step.slice(4)
        : step
    );
}

function makeCard(copy, values, context, models, sideNames) {
  const admin = context?.admin === true;
  const quotes = /\{provider_text\}/.test(copy.reason);
  // With quoting off a sender's text is not shown; the row says where it went instead.
  const reason =
    quotes && copy.reasonHidden && !values.sender_quote
      ? copy.reasonHidden
      : copy.reason;
  return {
    title: fill(copy.title, values),
    reason: fill(reason, values),
    steps: offeredSteps(
      admin ? copy.adminSteps : copy.memberSteps,
      context
    ).map((step) => fill(step, values)),
    passOn: admin ? "" : passOnLine(copy.passOn, values),
    side: {
      key: copy.side,
      label: sideLabel(
        copy.side,
        sideNames,
        values.brand,
        copy.sideLabel,
        values
      ),
    },
    tone: copy.tone,
    quote: quotes ? values.sender_quote || "" : "",
    models,
  };
}

// The values every copy line of one cause can use.
function causeValues(facts, info, context) {
  const failedAtMs = context?.failedAtMs;
  const nowMs = nowOf(context);
  const when = resetWhen(facts.text, facts.waitS, failedAtMs, nowMs);
  // A burst limit or cooldown with no stated wait: the card says one minute or five minutes.
  const waitS =
    info.code === "rate-limit" && !facts.waitS
      ? COOLDOWN.test(facts.text)
        ? 300
        : 60
      : facts.waitS;
  const left =
    info.code === "rate-limit" ? waitLeft(waitS, failedAtMs, nowMs) : null;
  return {
    past: info.code === "quota" ? when.ms <= nowMs : Boolean(left?.over),
    brand: brandOf(context),
    provider: facts.provider,
    model: facts.model,
    plan: facts.plan,
    window: facts.window,
    time: when.time,
    wait: when.wait,
    minutes: minutesPhrase(left?.over ? 0 : left?.seconds ?? facts.waitS),
    connector: facts.connector,
    provider_text: facts.sentence || facts.quote,
    sender_quote: facts.quote,
    ref: String(context?.ref || ""),
  };
}

function causeCard(
  info,
  text,
  context,
  { model = "", models = [], providerLabel = "" } = {}
) {
  const facts = factsFor(text, info, context, model);
  if (providerLabel && !info.upstream) facts.provider = providerLabel;
  const values = causeValues(facts, info, context);
  const copy = copyFor(info.rule, facts, values);
  const names = facts.provider ? [facts.provider] : [];
  return {
    copy,
    values,
    name: facts.provider,
    card: makeCard(copy, values, context, models, names),
  };
}

// --- failover: one card for one cause, one card naming two causes -----------------------------

// The per-model reason when the stored row lost it.
const CUT_OFF = {
  code: "",
  reason: "The failure reason was cut off",
  next: "",
  retryable: true,
  support: true,
};
const CUT_OFF_CAUSE = "reason was cut off";
// A provider sentence no rule knows, as one cause among several (row T1-22's own words).
const NEW_MESSAGE_CAUSE = "sent a new failure message";
// What the card calls a pool proxy's alias: never the alias itself.
const SHARED_MODEL = "shared AI model";

// The model id a card may show.
const shownModel = (part) => (part.alias ? SHARED_MODEL : part.model);

function partContext(context, part) {
  return { ...context, provider: "", model: part.model };
}

// One short line per failed model (the `models` rows older readers list): cause and next step.
function modelLine(part, context) {
  if (part.clipped || !part.code)
    return { model: shownModel(part), ...CUT_OFF };
  const ctx = partContext(context, part);
  const info = singleErrorInfo(part.causeText, part.code, ctx);
  const admin = context?.admin === true;
  const left = WAIT_CODES.has(info.code)
    ? waitLeft(part.retryAfterS, context?.failedAtMs, nowOf(context))
    : { phrase: "", over: false, known: false };
  const title = () => causeCard(info, part.causeText, ctx).card.title;
  const copy = {
    quota: ["Usage limit reached", resetLine(left)],
    "rate-limit": [
      "Too many requests",
      left.phrase && left.known
        ? `Try again in ${left.phrase}.`
        : "Try again shortly.",
    ],
    "subscription-expired": [
      null,
      admin
        ? "Reconnect it in AI models."
        : "Ask your workspace admin to reconnect it.",
    ],
    authentication: [
      "Sign-in or key not accepted",
      admin
        ? "Check it in AI models."
        : "Ask your workspace admin to check it.",
    ],
    billing: ["Billing problem", "Ask the account owner to check billing."],
  }[info.code] || [null, ""];
  return {
    model: shownModel(part),
    code: info.code,
    reason: copy[0] ?? title(),
    next: copy[1],
    // A usage cap whose wait has run out is worth one more try.
    retryable: info.retryable || left.over,
    support: info.support === true,
    upstream: info.upstream || "",
  };
}

// Lower-case a leading common word only: "Try again" -> "try again", never a name like "ChatGPT".
const COMMON_START =
  /^(?:try|ask|pick|send|start|check|add|reconnect|replace|connect|wait|reword|delete|report|if|or|then|use|update|open)\b/i;
const lowerFirst = (s) =>
  COMMON_START.test(s) ? s.charAt(0).toLowerCase() + s.slice(1) : s;

// Two steps are one action when they are the same words, both "try again" in some form, or one
// is a bare "try again" the other already ends with ("Reconnect ChatGPT, then try again.").
function sameAction(x, y) {
  const core = (s) =>
    s
      .toLowerCase()
      .replace(/^or\s+/, "")
      .replace(/[^a-z ]/g, "")
      .trim();
  const [a, b] = [core(x), core(y)];
  const retry = /^try again\b/;
  const bare = /^try again(?: once)?$/;
  return (
    a === b ||
    (retry.test(a) && retry.test(b)) ||
    (bare.test(b) && /\btry again\b/.test(a)) ||
    (bare.test(a) && /\btry again\b/.test(b))
  );
}

// One name per provider id on a card, read from every part of that provider: a ChatGPT plan named
// in one part names its sibling too.
function providerLabels(parts) {
  const labels = {};
  for (const id of new Set(parts.map((part) => part.provider))) {
    const texts = parts
      .filter((part) => part.provider === id)
      .map((part) => part.causeText)
      .join(" | ");
    labels[id] = providerName(providerByKey(id), texts, "");
  }
  return labels;
}

// The failed parts grouped by provider and cause, in the order they first failed.
function causeGroups(parts, lines) {
  const groups = new Map();
  parts.forEach((part, i) => {
    const key = `${part.provider}|${lines[i].code}|${part.cooldown}`;
    if (!groups.has(key)) groups.set(key, { parts: [], lines: [] });
    groups.get(key).parts.push(part);
    groups.get(key).lines.push(lines[i]);
  });
  return [...groups.values()];
}

// The card of one group's cause, built from every text of that group.
function groupCard(group, context, models, labels) {
  const [part] = group.parts;
  const [line] = group.lines;
  if (!line.code) {
    const info = { code: "gateway", rule: byCode.gateway };
    const built = causeCard(info, "", context, { models });
    // The reason is gone but the "provider/" prefix usually survived the cut.
    const name = labels[part.provider] ?? "";
    return { ...built, cause: CUT_OFF_CAUSE, name, info, cut: true };
  }
  const text = [...new Set(group.parts.map((p) => p.causeText))].join(" | ");
  const ctx = partContext(context, part);
  const info = singleErrorInfo(text, line.code, ctx);
  const built = causeCard(info, text, ctx, {
    model: part.alias ? "" : part.model,
    models,
    providerLabel: labels[part.provider] ?? "",
  });
  let cause = NEW_MESSAGE_CAUSE;
  if (built.copy.cause) cause = fill(built.copy.cause, built.values);
  else if (info.code !== "gateway") cause = lowerFirst(built.card.title);
  return { ...built, cause, info, alias: part.alias };
}

// The name of one cause group in the T1-21 title or reason ("" when it has none to show).
function groupName(group, inTitle, first) {
  if (group.name) return group.name;
  if (!group.alias) return group.models[0] || "";
  if (!inTitle) return "Shared AI model";
  return first ? "The shared AI model" : "the shared AI model";
}

// Up to two different actions: the first group's first step, then the next step that differs.
function severalSteps(a, b) {
  const steps = [a.card.steps[0]].filter(Boolean);
  // A step that opens with a statement ("The pause has ended. Try again.") offers its action.
  const action = (step) =>
    COMMON_START.test(step)
      ? step
      : /[.!?]\s+([^.!?]+[.!?])$/.exec(step)?.[1] ?? step;
  const candidates = [...b.card.steps, ...a.card.steps.slice(1)].map(action);
  const next = candidates.find(
    (step) => step && !steps.some((kept) => sameAction(kept, step))
  );
  if (next)
    steps.push(/^(Or|If) /.test(next) ? next : `Or ${lowerFirst(next)}`);
  return steps;
}

// Two or more different causes or providers (row T1-21): name the first two, steps from both.
function severalCausesCard(built, context, models) {
  // The cause someone can fix now comes first, then the one that clears by itself, then a
  // part whose reason was cut off.
  const rank = (g) => (g.cut ? 2 : g.card.tone === "fix" ? 0 : 1);
  const ordered = [...built].sort((a, b) => rank(a) - rank(b));
  const [a, b] = ordered;
  // Two causes on one provider: the model ids tell them apart.
  const sameName = groupName(a, false) === groupName(b, false);
  const name = (g, inTitle, first) =>
    sameName && !g.alias ? g.models[0] : groupName(g, inTitle, first);
  const rule = byCode["models-exhausted"];
  const copy = built.length > 2 ? rule.variants.many : rule;
  const base = {
    brand: brandOf(context),
    cause_a: a.cause,
    cause_b: b.cause,
    n: String(models.length),
  };
  const titleValues = {
    ...base,
    provider_a: name(a, true, true),
    provider_b: name(b, true, false),
  };
  const reasonValues = {
    ...base,
    provider_a: name(a, false),
    provider_b: name(b, false),
  };
  // The side names every provider the title names; one it cannot name makes it "AI provider".
  const named = built.length > 2 ? ordered : [a, b];
  const names = named.every((g) => g.name)
    ? [...new Set(named.map((g) => g.name))]
    : [];
  const side = ordered.some((g) => g.card.side.key === "provider" || g.cut)
    ? "provider"
    : a.card.side.key;
  return {
    title: fill(copy.title, titleValues),
    reason: fill(copy.reason, reasonValues),
    steps: severalSteps(a, b),
    passOn:
      context?.admin === true
        ? ""
        : ordered.map((g) => g.card.passOn).find(Boolean) || "",
    side: { key: side, label: sideLabel(side, names, base.brand) },
    tone: ordered.some((g) => g.card.tone === "fix") ? "fix" : "wait",
    quote: "",
    models,
  };
}

function failoverInfo(whole, parts, context) {
  const lines = parts.map((part) => modelLine(part, context));
  const ids = parts.map(shownModel).filter(Boolean);
  const labels = providerLabels(parts);
  const signedOut = lines.find((m) => m.code === "subscription-expired");
  const groups = causeGroups(parts, lines).map((group) => ({
    ...groupCard(group, context, ids, labels),
    models: group.parts.map(shownModel),
  }));
  const reconnect = signedOut
    ? {
        action: "reconnect",
        actionLabel: `Reconnect ${upstreamName(signedOut.upstream)}`,
        upstream: signedOut.upstream,
      }
    : {};
  const shared = {
    retryable: lines.some((m) => m.retryable),
    // Report error only when some model failed in a way only support can fix.
    support: lines.some((m) => m.support),
    statusUrl: "",
    statusLabel: "",
  };
  // Same provider and same cause on every model: that cause's own card, no per-model rows.
  if (groups.length === 1 && lines[0].code) {
    const [{ card }] = groups;
    return {
      code: lines[0].code,
      ...shared,
      ...reconnect,
      card,
      headline: card.title,
      hint: card.steps.join(" "),
    };
  }
  const card =
    groups.length === 1
      ? groups[0].card
      : severalCausesCard(groups, context, ids);
  return {
    code: whole.code,
    ...shared,
    models: lines,
    ...reconnect,
    card,
    headline: card.title,
    hint: card.steps.join(" "),
  };
}

// --- the entry point ------------------------------------------------------------------------

const TEXT_CODES = new Set([
  "gateway",
  "provider",
  "models-exhausted",
  "subscription-expired",
]);
// "All models failed: <text>" with no per-model parts: the text after it is the cause.
const EXHAUSTED_HEAD =
  /^[\s\S]{0,200}?\ball (?:models|providers|fallbacks) failed\b[^:]{0,20}:?\s*/i;

function singleInfo(text, explicitCode, context) {
  const info = singleErrorInfo(text, explicitCode, context);
  let causeInfo = info;
  let causeText = text;
  if (info.code === "models-exhausted") {
    // The old form without a count ("All models failed: A 401; B 503"): the first cause speaks.
    causeText = text.replace(EXHAUSTED_HEAD, "").slice(0, 600).split(/;\s+/)[0];
    const inner = singleErrorInfo(causeText, undefined, context);
    causeInfo =
      inner.code === "models-exhausted"
        ? { ...inner, rule: byCode.gateway }
        : inner;
  }
  if (causeInfo.code === "gateway" && FAILED_FINAL.test(causeText))
    causeInfo = { ...causeInfo, rule: byCode["empty-reply"] };
  const { card, values } = causeCard(causeInfo, causeText, context, {
    models: bareModel(context?.model) ? [bareModel(context.model)] : [],
  });
  let retryable = info.retryable;
  // A single model on its usage cap (an explicit pick never fails over): Retry once it reset,
  // exactly when the card says it has.
  if (info.code === "quota") retryable = values.past;
  const { rule, ...flags } = info;
  return {
    ...flags,
    retryable,
    headline: card.title,
    // The cancelled note is muted and offers nothing: its readers key on an empty hint.
    hint: info.code === "cancelled" ? "" : card.steps.join(" "),
    card,
  };
}

// The card for a failure inside this classifier itself.
function crashInfo(context) {
  const rule = byCode.internal;
  const brand = brandOf(context);
  const steps = context?.admin === true ? rule.adminSteps : rule.memberSteps;
  const card = {
    title: rule.title.replace("{brand}", brand),
    reason: rule.reason.replace("{brand}", brand),
    steps: [...steps],
    passOn: "",
    side: { key: "jarvis", label: `${brand} side` },
    tone: "fix",
    quote: "",
    models: [],
  };
  return {
    code: "internal",
    headline: card.title,
    hint: card.steps.join(" "),
    retryable: true,
    support: true,
    statusUrl: "",
    statusLabel: "",
    card,
  };
}

// `context` (every key optional):
//   admin                  the reader is a workspace admin (steps they can take, no "ask your admin")
//   brand                  the assistant's name in copy (default "Jarvis")
//   model, provider        the chat message's own model and provider id
//   failedAtMs             when the turn failed; without it no clock time is shown
//   nowMs                  the reader's clock (default Date.now()): past resets, and when a time needs its day
//   otherProviders         true when the workspace has a model from another provider to pick;
//                          "Pick another provider's model" is offered only then
//   subscriptionUpstreams  the chat subscriptions the workspace has (array), when known
//   expiredModels          models whose sign-in the site already holds as expired
//   ref                    the reference a member passes to their admin, when there is one
export function turnErrorInfo(raw, explicitCode, context = {}) {
  try {
    // Cap what the regexes see: error text is model-supplied and unbounded,
    // and a few patterns have bounded-but-real backtracking. Same cap as
    // the Python classifier so both sides read the same prefix.
    const text = toText(raw);
    const parts =
      explicitCode && !TEXT_CODES.has(explicitCode) ? [] : modelFailures(text);
    if (!parts.length) return singleInfo(text, explicitCode, context);
    const whole = singleErrorInfo(text, explicitCode, context);
    return failoverInfo(whole, parts, context);
  } catch {
    return crashInfo(context);
  }
}
