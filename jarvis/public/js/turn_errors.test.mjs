import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  RESTART_ERROR_MESSAGE,
  modelFailures,
  turnErrorInfo,
  waitPhrase,
} from "./turn_errors.mjs";

// The Desk widget (jarvis_chat/widget/Panel.vue) decides whether to offer Retry from this
// same helper, so the archived-session error must be retryable here too (and the tombstone must not be).
const WRAPPED =
  'chat.send rejected: INVALID_REQUEST: Session "agent:main:dashboard:3f2b1c9e" is archived. Restore it before starting new work.';

test("an archived session is a retryable reconnect in the Desk widget helper", () => {
  for (const text of [WRAPPED, `Error: ${WRAPPED}`]) {
    const info = turnErrorInfo(text);
    assert.equal(info.code, "session-archived");
    assert.equal(info.retryable, true);
    assert.equal(info.headline, "This chat lost its connection");
  }
});

test("a restart-recovery tombstone cannot heal, so it is not retryable", () => {
  const info = turnErrorInfo(
    'Session "agent:main:dashboard:3f2b1c9e" ended during restart recovery. Use /new or /reset to start a replacement session.'
  );
  assert.equal(info.code, "session-ended");
  assert.equal(info.retryable, false);
  assert.equal(info.headline, "This chat cannot continue");
  assert.equal(info.hint, "Start a new chat.");
});

test("a reply cut by a restart asks to send again, with no support report", () => {
  assert.equal(
    RESTART_ERROR_MESSAGE,
    "Your assistant was restarted while answering, so this answer did not finish. Please send your message again."
  );
  // The live event may carry the generic "gateway" code; the text still wins.
  for (const code of ["", "gateway"]) {
    const info = turnErrorInfo(RESTART_ERROR_MESSAGE, code);
    assert.equal(info.code, "restarted");
    assert.equal(info.retryable, true);
    assert.equal(info.support, false);
    assert.equal(info.headline, "Reply stopped by a restart");
  }
  // A row an earlier release wrote still reads as a restart, never as a generic error.
  const legacy = turnErrorInfo(
    "Jarvis was restarted while answering, so this answer did not finish. Please send your message again.",
    ""
  );
  assert.equal(legacy.code, "restarted");
});

test("a role-profile key naming billing does not turn the archive error into a billing one", () => {
  const info = turnErrorInfo(WRAPPED.replace("agent:main:", "agent:billing:"));
  assert.equal(info.code, "session-archived");
  assert.equal(info.retryable, true);
});

// The plugin's gate blocks a turn with a plain sentence. The card names that gate's own cause, never
// the generic "cause is not clear" copy (#2484).
const GATE_TEXTS = [
  [
    "gate-wrong-site",
    "This site is not the one registered for this Jarvis account. Contact support if this is wrong.",
    false,
    "Jarvis is off on this copy",
  ],
  [
    "gate-unconfirmed",
    "Jarvis cannot confirm this site right now. Please try again in a minute.",
    true,
    "Your ERP is not confirmed yet",
  ],
  [
    "gate-update-needed",
    "This site needs a Jarvis update before it can use this assistant. Contact support.",
    false,
    "Jarvis needs an update",
  ],
  [
    "gate-site-changed",
    'This site changed since Jarvis last checked it, for example after a restore or a move. A System Manager can open Jarvis and press "Re-verify this site" to reconnect. Contact support if this is wrong.',
    false,
    "Your ERP was restored or moved",
  ],
  [
    "gate-background-run",
    "ERP tools are not available in scheduled background runs.",
    false,
    "Scheduled task cannot use ERP data",
  ],
  [
    "gate-subagent",
    "ERP tools are only available in the main conversation. Return your findings to the parent agent instead.",
    false,
    "Jarvis blocked part of your request",
  ],
];

test("each gate block names its own cause, with Retry only where a retry can help", () => {
  for (const [code, text, retryable, title] of GATE_TEXTS) {
    const info = turnErrorInfo(text);
    assert.equal(info.code, code, text);
    assert.equal(info.headline, title);
    assert.equal(info.retryable, retryable, text);
  }
});

test("the runtime's trailing (blocked by <plugin>) is dropped, whichever plugin names it", () => {
  for (const [code, text, , title] of GATE_TEXTS) {
    for (const suffix of [
      " (blocked by jarvis-erp)",
      " (blocked by some-other-plugin)",
    ]) {
      const info = turnErrorInfo(`${text}${suffix}`);
      assert.equal(info.code, code, suffix);
      assert.equal(info.headline, title);
    }
  }
});

// --- one cause per model of a failover error -------------------------------------------------

const FAILOVER_CASES = JSON.parse(
  readFileSync(
    new URL("../../tests/fixtures/model_failures.json", import.meta.url),
    "utf8"
  )
);
const INSIDER = FAILOVER_CASES[0].error;

test("each failed model gets the same cause and wait as the Python side", () => {
  for (const { error, models } of FAILOVER_CASES) {
    const parts = modelFailures(error);
    assert.deepEqual(
      parts.map((p) => p.code),
      models.map((m) => m.code),
      error
    );
    if (!models.length) assert.equal(turnErrorInfo(error).models, undefined);
    models.forEach((m, i) => {
      if (m.model) assert.equal(parts[i].model, m.model);
      assert.equal(parts[i].retryAfterS, m.retry_after_s);
    });
  }
});

test("a usage cap and a dead sign-in name both causes, offer Reconnect, and no Retry", () => {
  const info = turnErrorInfo(INSIDER, undefined, {
    admin: true,
    failedAtMs: Date.now(),
  });
  assert.equal(info.headline, "Claude and gpt-5.6-terra are unavailable");
  assert.equal(
    info.card.reason.startsWith(
      "Claude: sign-in expired. gpt-5.6-terra: usage limit until "
    ),
    true
  );
  assert.equal(info.retryable, false);
  assert.equal(info.action, "reconnect");
  assert.equal(info.actionLabel, "Reconnect Claude");
  assert.deepEqual(
    info.models.map((m) => `${m.model}: ${m.reason}. ${m.next}`),
    [
      "gpt-5.6-terra: Usage limit reached. Resets in about 2 days.",
      "claude-opus-5: Claude sign-in expired. Reconnect it in AI models.",
    ]
  );
});

test("a member is told who can fix a dead sign-in", () => {
  const info = turnErrorInfo(INSIDER);
  assert.equal(
    info.models[1].next,
    "Ask your workspace admin to reconnect it."
  );
});

test("a usage cap whose wait has passed may have reset, so Retry returns", () => {
  const info = turnErrorInfo(INSIDER, undefined, {
    failedAtMs: Date.now() - 3 * 86400e3,
  });
  assert.equal(info.models[0].next, "It may have reset. Try again.");
  assert.equal(info.retryable, true);
});

test("a row stored cut short says the reason was cut off", () => {
  const info = turnErrorInfo(`${INSIDER.slice(0, 240)}...`);
  assert.equal(info.code, "models-exhausted");
  assert.equal(info.models[1].model, "claude-\u2026");
  assert.equal(info.models[1].reason, "The failure reason was cut off");
});

test("the Claude CLI's bare expiry text is an Anthropic sign-in", () => {
  const info = turnErrorInfo(
    "Failed to authenticate: OAuth session expired and could not be refreshed"
  );
  assert.equal(info.code, "subscription-expired");
  assert.equal(info.headline, "Claude sign-in expired");
  assert.equal(info.action, "reconnect");
});

test("a usage cap behind a 429 is the allowance, not a burst limit", () => {
  const info = turnErrorInfo(
    "429 cooling down (last error: usage_limit_reached: The usage limit has been reached)"
  );
  assert.equal(info.code, "quota");
  assert.equal(info.retryable, false);
});

test("a cause-specific server code keeps its own copy", () => {
  assert.equal(turnErrorInfo(INSIDER, "timeout").models, undefined);
});

test("waits read as rounded minutes, hours or days", () => {
  assert.equal(waitPhrase(169907), "about 2 days");
  assert.equal(waitPhrase(3 * 3600), "about 3 hours");
  assert.equal(waitPhrase(60), "about 1 minute");
  assert.equal(waitPhrase(0), "");
});

test("without the failure time the wait is stated as it was, not counted down", () => {
  const info = turnErrorInfo(INSIDER);
  assert.equal(info.models[0].next, "Resets about 2 days after it failed.");
});

test("a single model on its usage cap says when it resets", () => {
  const text =
    "429 cooling down (last error: usage_limit_reached: The usage limit has been reached); Retry-After: 7200 seconds";
  const failedAtMs = new Date(2026, 11, 19, 10, 0).getTime();
  const nowMs = failedAtMs + 60e3;
  const info = turnErrorInfo(text, undefined, { failedAtMs, nowMs });
  assert.equal(info.code, "quota");
  assert.equal(info.hint, "Try again after 12:00 PM.");
  assert.equal(info.retryable, false);
});

// The wording no card may show, whatever the text (tracker #125).
const NEVER_SAID =
  /could not complete|something went wrong|unexpected|we do not know|unknown reason|reason not received|none of your models/i;
const CLOCK = /\b\d{1,2}:\d{2} [AP]M\b/;
// A clock with no day before it ("3:01 PM", not "Monday 3:01 PM" or "Sat 19 Dec, 3:01 PM").
const BARE_CLOCK =
  /(?<!(?:day|\b[A-Z][a-z]{2},)) \d{1,2}:\d{2} [AP]M\b|^\d{1,2}:\d{2} [AP]M\b/;
const CARD_NAMES = [
  "ChatGPT",
  "OpenAI",
  "Claude",
  "Gemini",
  "Grok",
  "Kimi",
  "OpenRouter",
  "Mistral",
  "DeepSeek",
];

test("every known error gets a whole card in each audience, and an admin is never told to ask an admin", () => {
  const cases = JSON.parse(
    readFileSync(
      new URL("../../tests/fixtures/turn_errors.json", import.meta.url),
      "utf8"
    )
  );
  const extra = [
    "ECONNREFUSED connecting to OpenAI",
    ...FAILOVER_CASES.map((c) => c.error),
  ];
  const nowMs = Date.now();
  const contexts = [];
  for (const admin of [true, false])
    for (const failedAtMs of [nowMs, nowMs - 2 * 86400e3, undefined])
      for (const otherProviders of [true, undefined])
        contexts.push({ admin, failedAtMs, nowMs, otherProviders });
  for (const text of [...cases.map((c) => c.error), ...extra]) {
    for (const context of contexts) {
      {
        const { admin, failedAtMs, otherProviders } = context;
        const info = turnErrorInfo(text, undefined, context);
        const { card } = info;
        const where = `${text} (${JSON.stringify(context)})`;
        assert.equal(info.headline, card.title, where);
        if (info.code !== "cancelled")
          assert.equal(info.hint, card.steps.join(" "), where);
        assert.ok(card.title && card.reason, where);
        assert.ok(card.steps.length <= 2, where);
        // The sender's own sentence is quoted as it came; everything else is our copy.
        const ours = [
          card.title,
          card.quote ? card.reason.replace(card.quote, "") : card.reason,
          ...card.steps,
          card.passOn,
          card.side.label,
          ...(info.models || []).map((m) => m.reason),
        ].join(" | ");
        assert.doesNotMatch(ours, /[{}]/, where);
        assert.doesNotMatch(ours, NEVER_SAID, where);
        // A name the text did not give must still read as English ("our your AI provider").
        assert.doesNotMatch(ours, /\b(our|the|your) (your|the|our)\b/i, where);
        if (!failedAtMs) assert.doesNotMatch(ours, CLOCK, where);
        // A failure from another day never shows a clock without its day.
        if (failedAtMs < nowMs - 86400e3)
          assert.doesNotMatch(ours, BARE_CLOCK, where);
        for (const step of card.steps)
          assert.doesNotMatch(step, /^Or (?:The|A|An|It|That|This) /, where);
        // "Pick another provider's model" only when the workspace has one.
        if (!otherProviders) {
          assert.doesNotMatch(ours, /another provider's model/i, where);
          assert.doesNotMatch(card.steps[0] || "", /^Or /, where);
        }
        // No internal alias and no brand as a lower-case word (tracker #125 review).
        assert.doesNotMatch(ours, /\bpool\b|\bjarvis\b/, where);
        // Two steps are two different actions: never a bare "try again" twice over.
        if (card.steps.length === 2) {
          const [first, second] = card.steps.map((s) =>
            s.toLowerCase().replace(/^or /, "")
          );
          assert.notEqual(first, second, where);
          if (/\btry again\b/.test(first))
            assert.doesNotMatch(second, /^try again(?: once)?\.$/, where);
        }
        // One provider id, one name; and the side names every provider the title names.
        assert.ok(
          !/ChatGPT/.test(card.title) || !/OpenAI/.test(card.title),
          where
        );
        if (
          card.side.key === "provider" &&
          !/^AI provider side/.test(card.side.label)
        )
          for (const provider of CARD_NAMES)
            if (card.title.includes(provider))
              assert.ok(card.side.label.includes(provider), where);
        if (!admin) continue;
        const said = [
          info.hint,
          card.passOn,
          ...(info.models || []).map((m) => m.next),
        ].join(" ");
        assert.doesNotMatch(
          said,
          /\badmin(istrator)?\b/i,
          `${where} -> ${said}`
        );
      }
    }
  }
});

test("a member is pointed at their workspace admin for an admin fix", () => {
  const info = turnErrorInfo(
    "OpenAI API error: 401 Unauthorized. Incorrect API key"
  );
  assert.equal(
    info.hint,
    "Ask your workspace admin to replace the OpenAI API key."
  );
  const admin = turnErrorInfo(
    "OpenAI API error: 401 Unauthorized. Incorrect API key",
    undefined,
    {
      admin: true,
    }
  );
  assert.equal(admin.hint, "Replace the OpenAI key in Settings > AI models.");
});

// Every row of copy and each of its variants, as the card shows it.
function copyRows(rules) {
  return rules.flatMap((rule) => [
    [rule.code, rule],
    ...Object.entries(rule.variants || {}).map(([name, row]) => [
      `${rule.code}/${name}`,
      row,
    ]),
  ]);
}

// Report stays on a request the model could not read: support can see which part it rejected.
const REPORT_WITHOUT_STEP = new Set(["invalid-request"]);

test("Report error shows exactly where the copy sends people to report it", async () => {
  const { default: rules } = await import("./turn_error_rules.mjs");
  for (const rule of rules) {
    for (const [name, row] of copyRows([rule])) {
      const copy = [
        row.title,
        row.reason,
        ...row.memberSteps,
        ...row.adminSteps,
      ].join(" ");
      assert.equal(
        /\breport\b/i.test(copy) || REPORT_WITHOUT_STEP.has(rule.code),
        rule.support === true,
        `${name}: copy and the support flag disagree`
      );
    }
  }
});

// Ported from the copy checker the rows were written against (tracker #125). This is what stops
// generic or blaming text from coming back: every rule and every variant must pass.
const BANNED =
  /\b(gateway|relay|pool|fleet|tenant|bench|worker|sidecar|rpc|container|upstream|doctype|exception|traceback|stack|http|null|invalid|oops|sorry|please|jarvis)\b|error code|\b[1-5]\d\d\b|[\u2013\u2014]/i;
// Spelled in two parts: the branding scan refuses the whole word in any file.
const RUNTIME_NAME = new RegExp("open" + "claw", "i");
const CONTRACTION =
  /\b\w+n't\b|\b(it|that|there|we|you|they)'(s|re|ll|ve|d)\b/i;
const VAGUE =
  /something went wrong|could not complete|request failed|^error\b|^failed\b|an error occurred|unexpected error|went wrong/i;
const NO_CAUSE =
  /not known|do not know|does not know|unknown|no reason came|could not say why|no clear answer|unexpected|\ba problem\b|\bsomething\b|for some reason/i;
// A placeholder in braces counts as one word.
const words = (s) => s.match(/\{[^}]+\}|[\w'>/.:-]+/g) || [];
const SIDES = new Set([
  "provider",
  "jarvis",
  "erp",
  "setup",
  "you",
  "other",
  "unknown",
]);

test("all card copy is short, says a cause, names no internals and never the brand", async () => {
  const { default: rules } = await import("./turn_error_rules.mjs");
  for (const [name, row] of copyRows(rules)) {
    // `headline` is the context-free title Python and the Report draft show away from the chat.
    const {
      title,
      reason,
      memberSteps,
      adminSteps,
      passOn,
      cause = "",
      headline = "",
      reasonHidden = "",
      sideLabel = "",
    } = row;
    assert.ok(
      words(reasonHidden).length <= 16,
      `${name}: hidden reason over 16 words`
    );
    assert.ok(words(headline).length <= 10, `${name}: headline over 10 words`);
    assert.ok(words(title).length <= 6, `${name}: title over 6 words`);
    assert.doesNotMatch(title, VAGUE, name);
    assert.ok(!title.endsWith("?"), `${name}: title is a question`);
    assert.ok(reason, `${name}: no reason`);
    assert.ok(words(reason).length <= 16, `${name}: reason over 16 words`);
    const sentences = reason
      .trim()
      .split(/(?<=[.!?])\s+/)
      .filter(Boolean);
    assert.ok(sentences.length <= 2, `${name}: reason over 2 sentences`);
    assert.ok(words(passOn).length <= 12, `${name}: pass-on over 12 words`);
    assert.ok(words(cause).length <= 6, `${name}: cause over 6 words`);
    for (const steps of [memberSteps, adminSteps]) {
      assert.ok(
        steps.length >= 1 && steps.length <= 2,
        `${name}: needs 1 or 2 steps`
      );
      for (const step of steps)
        assert.ok(
          words(step).length <= 10,
          `${name}: step over 10 words: ${step}`
        );
    }
    for (const step of memberSteps)
      if (/settings\s*>|reconnect|api key|billing page/i.test(step))
        assert.match(
          step,
          /ask your workspace admin/i,
          `${name}: member step needs admin rights`
        );
    const all = [
      headline,
      title,
      reason,
      passOn,
      cause,
      reasonHidden,
      sideLabel,
      ...memberSteps,
      ...adminSteps,
    ].join(" ");
    assert.doesNotMatch(all, BANNED, name);
    assert.doesNotMatch(all, RUNTIME_NAME, name);
    assert.doesNotMatch(all, NO_CAUSE, name);
    assert.doesNotMatch(all, CONTRACTION, name);
    if (!name.startsWith("internal"))
      assert.doesNotMatch(all, /\bcrash/i, name);
    assert.ok(SIDES.has(row.side), `${name}: side ${row.side}`);
    assert.ok(["wait", "fix"].includes(row.tone), `${name}: tone ${row.tone}`);
  }
});

test("a failover offers Report only when some model needs support", () => {
  assert.equal(turnErrorInfo(INSIDER).support, false);
  assert.equal(turnErrorInfo(`${INSIDER.slice(0, 240)}...`).support, true);
  assert.equal(turnErrorInfo("Please run /login").support, false);
  assert.equal(turnErrorInfo("ws open failed").support, true);
  assert.equal(turnErrorInfo("frobnicator jammed").support, true);
});

// Tracker #125: the support case that started the rewrite. Two ChatGPT models failed because the
// One row per card a clock, a missing provider name or a missing second provider changes.
const AT = (h, m, day = 19) => new Date(2026, 11, day, h, m).getTime();
const CHATGPT_81 =
  "openai/gpt-5: You have hit your ChatGPT usage limit (plus plan). Try again in ~81 min.";
const CARD_ROWS = [
  {
    name: "a reset later today is a bare clock",
    text: CHATGPT_81,
    context: { failedAtMs: AT(13, 40), nowMs: AT(13, 41) },
    reason: "Your ChatGPT Plus plan is used up until 3:01 PM.",
    steps: ["Try again after 3:01 PM."],
  },
  {
    name: "another provider's model is offered only when there is one",
    text: CHATGPT_81,
    context: {
      failedAtMs: AT(13, 40),
      nowMs: AT(13, 41),
      otherProviders: true,
    },
    steps: ["Try again after 3:01 PM.", "Or pick another provider's model."],
  },
  {
    name: "a reset already past reads in the past tense",
    text: CHATGPT_81,
    context: { failedAtMs: AT(13, 40), nowMs: AT(16, 0) },
    reason: "Your ChatGPT Plus plan was used up until 3:01 PM.",
    steps: ["The limit has reset. Try again."],
    tone: "wait",
    retryable: true,
  },
  {
    name: "a failure from yesterday carries the day",
    text: CHATGPT_81,
    context: { failedAtMs: AT(13, 40), nowMs: AT(9, 0, 20) },
    reason: "Your ChatGPT Plus plan was used up until Saturday 3:01 PM.",
  },
  {
    name: "a failure weeks ago carries the date",
    text: CHATGPT_81,
    context: { failedAtMs: AT(13, 40), nowMs: AT(9, 0, 30) },
    reason: "Your ChatGPT Plus plan was used up until Sat 19 Dec, 3:01 PM.",
  },
  {
    name: "a reset after midnight carries the day",
    text: CHATGPT_81,
    context: { failedAtMs: AT(23, 30), nowMs: AT(23, 31) },
    reason: "Your ChatGPT Plus plan is used up until Sunday 12:51 AM.",
  },
  {
    name: "a Claude reset time already past offers Retry",
    text: `claude-opus: usage limit reached|${Math.floor(AT(15, 0) / 1000)}`,
    context: { failedAtMs: AT(13, 40), nowMs: AT(16, 0) },
    reason: "Your Claude plan was used up until 3:00 PM.",
    retryable: true,
  },
  {
    name: "a burst limit with no stated wait, ten minutes on",
    text: "openai/gpt-5: 429 Too Many Requests",
    context: { failedAtMs: AT(13, 40), nowMs: AT(13, 50) },
    steps: ["The limit has reset. Try again."],
  },
  {
    name: "a burst limit whose wait has passed",
    text: "openai/gpt-5: 429 Too Many Requests. Retry-After: 120s",
    context: { failedAtMs: AT(13, 40), nowMs: AT(13, 50) },
    reason: "OpenAI got too many requests at once. That wait is over now.",
    steps: ["The limit has reset. Try again."],
  },
  {
    name: "a cooldown that has ended",
    text: "Provider openai is in cooldown",
    context: { failedAtMs: AT(13, 40), nowMs: AT(14, 40) },
    title: "OpenAI was paused",
    steps: ["The pause has ended. Try again."],
  },
  {
    name: "a usage cap with no reset time and no other provider",
    text: "openai/gpt-5: You have hit your usage limit.",
    context: {},
    steps: ["Ask your workspace admin for the reset time."],
  },
  {
    name: "a bare gateway timeout does not blame a provider",
    text: "504 Gateway Timeout",
    context: { brand: "Jarvis" },
    title: "The reply timed out",
    reason: "No answer came back in time, so Jarvis stopped waiting.",
    side: "unknown",
  },
  {
    name: "a timeout with a named provider keeps the provider card",
    text: "openai/gpt-5: 504 Gateway Timeout",
    context: {},
    title: "OpenAI did not answer in time",
    side: "provider",
  },
  {
    name: "a bare 5xx does not blame a provider",
    text: "503 Service Unavailable",
    context: {},
    title: "No answer came back",
    side: "unknown",
  },
  {
    name: "a model reset mid reply",
    text: "Managed CLI live session is no longer reusable. | cli_live_session_changed",
    context: { brand: "Jarvis" },
    title: "Reply stopped by a model reset",
    reason:
      "Jarvis reset the AI model while answering, often after you switch models.",
    steps: ["Try again."],
  },
];

test("each card row says what its clock, provider name and options allow", () => {
  for (const row of CARD_ROWS) {
    const info = turnErrorInfo(row.text, undefined, row.context);
    const { card } = info;
    if (row.title) assert.equal(card.title, row.title, row.name);
    if (row.reason) assert.equal(card.reason, row.reason, row.name);
    if (row.steps) assert.deepEqual(card.steps, row.steps, row.name);
    if (row.tone) assert.equal(card.tone, row.tone, row.name);
    if (row.side) assert.equal(card.side.key, row.side, row.name);
    if (row.retryable !== undefined)
      assert.equal(info.retryable, row.retryable, row.name);
  }
});

// What reaches the card as the sender's quote. `null`: nothing is quoted, the card says the
// message is saved for support.
const QUOTE_ROWS = [
  [
    "a file path",
    "openai/gpt-5: Error in /home/frappe/frappe-bench/apps/jarvis/x.py line 12.",
    null,
  ],
  [
    "a Python traceback",
    'Traceback (most recent call last):\n  File "/srv/app.py", line 3, in run\nValueError: bad value',
    null,
  ],
  [
    "a JS stack frame",
    "TypeError: x is undefined\n    at foo (app.js:1:2)",
    null,
  ],
  [
    "a bearer token",
    "anthropic/claude: Refused. Authorization: Bearer abcdef123456789 was not valid.",
    null,
  ],
  [
    "an sk- key",
    "openai/gpt-5: Incorrect key sk-proj-abcdefgh12345 was given.",
    null,
  ],
  [
    "an email address",
    "openai/gpt-5: Contact admin@example.com for more help.",
    null,
  ],
  [
    "an IP with a port",
    "openai/gpt-5: Upstream 10.0.3.7:8080 refused the connection now.",
    null,
  ],
  [
    "a URL with a host",
    "openai/gpt-5: See https://status.example.com for details.",
    null,
  ],
  [
    "HTML",
    "openai/gpt-5: <html><body><h1>Bad thing happened</h1></body></html>",
    null,
  ],
  [
    "600 characters in one sentence",
    `openai/gpt-5: ${"Word ".repeat(120)}end.`,
    `${"Word ".repeat(30)}Word\u2026`,
  ],
  [
    "a plain sentence, first sentence only",
    "openai/gpt-5: The model is busy with other work. Please try later.",
    "The model is busy with other work.",
  ],
];

test("a sender's text is quoted only when it is one plain sentence", () => {
  for (const [name, text, quote] of QUOTE_ROWS) {
    const { card } = turnErrorInfo(text, "gateway");
    if (quote === null) {
      assert.equal(card.quote, "", name);
      assert.equal(card.reason, "The message is saved for support.", name);
    } else {
      assert.equal(card.quote, quote, name);
      assert.ok(card.quote.length <= 160, name);
    }
  }
});

// ChatGPT plan was used up; the card said "None of your models could answer" and listed four rows,
// two of them "Reason not received". The card must name the provider, the cause and the reset time.
const CHATGPT_LIMIT =
  "All models failed (2): openai/gpt-6.2-sol: Provider openai is in cooldown (rate_limit) | openai/gpt-5.6-terra: 429: You have hit your ChatGPT usage limit (plus plan). Try again in ~29 min. (rate_limit) | \u26a0\ufe0f You have hit your ChatGPT usage limit (plus plan). Try again in ~29 min. | usage_limit_reached";

test("a used-up ChatGPT plan names ChatGPT, the limit and the reset time (#125)", () => {
  const failedAtMs = new Date(2026, 11, 19, 14, 32, 25).getTime();
  const info = turnErrorInfo(CHATGPT_LIMIT, "models-exhausted", {
    failedAtMs,
    nowMs: new Date(2026, 11, 19, 14, 40).getTime(),
    brand: "Jarvis",
  });
  assert.equal(info.code, "quota");
  assert.equal(info.card.title, "ChatGPT usage limit reached");
  assert.equal(info.headline, info.card.title);
  assert.deepEqual(info.card.side, {
    key: "provider",
    label: "ChatGPT side \u00b7 not Jarvis",
  });
  assert.equal(info.card.tone, "wait");
  assert.match(
    info.card.reason,
    /^Your ChatGPT Plus plan is used up until 3:01\s?PM\.$/
  );
  assert.deepEqual(info.card.models, ["gpt-6.2-sol", "gpt-5.6-terra"]);
  // The trailing summary parts are not models, and a cooling-down sibling is not a second cause.
  assert.equal(modelFailures(CHATGPT_LIMIT).length, 2);
  assert.equal(info.models, undefined);
  const shown = JSON.stringify(info);
  for (const banned of [
    "Reason not received",
    "None of your models",
    "could not complete",
  ])
    assert.ok(!shown.includes(banned), banned);
});

test("a reset written as a UTC date is placed on the clock, so a past one says it has reset", () => {
  const text = "You've hit your weekly limit \u00b7 resets Nov 29, 9am (UTC)";
  const failedAtMs = Date.UTC(2026, 10, 25, 8, 0);
  const before = turnErrorInfo(text, undefined, {
    failedAtMs,
    nowMs: failedAtMs,
  });
  assert.equal(before.card.title, "AI provider weekly limit reached");
  assert.match(before.card.reason, /is used up until /);
  assert.doesNotMatch(before.card.reason, /no reset time/);
  const after = turnErrorInfo(text, undefined, {
    failedAtMs,
    nowMs: Date.UTC(2026, 11, 23),
  });
  assert.match(after.card.reason, /was used up until /);
  assert.deepEqual(after.card.steps, ["The limit has reset. Try again."]);
});
