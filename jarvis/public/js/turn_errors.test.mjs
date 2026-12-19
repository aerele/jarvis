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
    assert.equal(info.headline, "This chat needs to reconnect");
  }
});

test("a restart-recovery tombstone cannot heal, so it is not retryable", () => {
  const info = turnErrorInfo(
    'Session "agent:main:dashboard:3f2b1c9e" ended during restart recovery. Use /new or /reset to start a replacement session.'
  );
  assert.equal(info.code, "session-ended");
  assert.equal(info.retryable, false);
  assert.equal(info.headline, "This chat can't continue");
  assert.equal(info.hint, "Start a new chat to keep going.");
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
    assert.equal(info.headline, "Your assistant was restarted while answering");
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

// The plugin's gate blocks a turn with a plain sentence that tells the customer what to do. The
// bubble must show that sentence, not the generic "cause is not clear" copy (#2484).
const GATE_TEXTS = [
  [
    "gate-wrong-site",
    "This site is not the one registered for this Jarvis account. Contact support if this is wrong.",
    false,
  ],
  [
    "gate-unconfirmed",
    "Jarvis cannot confirm this site right now. Please try again in a minute.",
    true,
  ],
  [
    "gate-update-needed",
    "This site needs a Jarvis update before it can use this assistant. Contact support.",
    false,
  ],
  [
    "gate-site-changed",
    'This site changed since Jarvis last checked it, for example after a restore or a move. A System Manager can open Jarvis and press "Re-verify this site" to reconnect. Contact support if this is wrong.',
    false,
  ],
  [
    "gate-background-run",
    "ERP tools are not available in scheduled background runs.",
    false,
  ],
  [
    "gate-subagent",
    "ERP tools are only available in the main conversation. Return your findings to the parent agent instead.",
    false,
  ],
];

// The plugin's sentence is only DETECTED (the rule pattern); the card shows a short title and a hint.
const GATE_COPY = {
  "gate-wrong-site": [
    "This site isn't registered",
    "Contact support if this is wrong.",
  ],
  "gate-unconfirmed": [
    "Jarvis can't confirm this site",
    "Try again in a minute.",
  ],
  "gate-update-needed": ["This site needs an update", "Contact support."],
  "gate-site-changed": [
    "This site changed",
    'A System Manager can press "Re-verify this site" in Jarvis. Contact support if this is wrong.',
  ],
  "gate-background-run": [
    "ERP tools are off here",
    "Scheduled background runs can't use ERP tools.",
  ],
  "gate-subagent": [
    "ERP tools are for the main chat",
    "Return your findings to the parent agent instead.",
  ],
};

test("each gate block text is detected, shown as a short title and hint, with Retry only where a retry can help", () => {
  for (const [code, text, retryable] of GATE_TEXTS) {
    const info = turnErrorInfo(text);
    assert.equal(info.code, code, text);
    assert.equal(info.headline, GATE_COPY[code][0]);
    assert.equal(info.hint, GATE_COPY[code][1]);
    assert.equal(info.retryable, retryable, text);
  }
});

test("the runtime's trailing (blocked by <plugin>) is dropped, whichever plugin names it", () => {
  for (const [code, text] of GATE_TEXTS) {
    for (const suffix of [
      " (blocked by jarvis-erp)",
      " (blocked by some-other-plugin)",
    ]) {
      const info = turnErrorInfo(`${text}${suffix}`);
      assert.equal(info.code, code, suffix);
      assert.equal(info.headline, GATE_COPY[code][0]);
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
    const info = turnErrorInfo(error);
    if (!models.length) {
      assert.equal(info.models, undefined, error);
      continue;
    }
    assert.deepEqual(
      info.models.map((m) => m.code),
      models.map((m) => m.code),
      error
    );
    const parts = modelFailures(error);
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
  assert.equal(info.headline, "Jarvis couldn't answer");
  assert.equal(info.retryable, false);
  assert.equal(info.action, "reconnect");
  assert.equal(info.actionLabel, "Reconnect");
  assert.deepEqual(
    info.models.map((m) => `${m.model}: ${m.reason}. ${m.next}`),
    [
      "gpt-5.6-terra: Usage limit reached. Resets in about 2 days.",
      "claude-opus-5: Anthropic sign-in expired. Reconnect it in AI models.",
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

test("a row stored cut short says the reason was not received", () => {
  const info = turnErrorInfo(`${INSIDER.slice(0, 240)}...`);
  assert.equal(info.code, "models-exhausted");
  assert.equal(info.models[1].model, "claude-\u2026");
  assert.equal(info.models[1].reason, "Reason not received");
});

test("the Claude CLI's bare expiry text is an Anthropic sign-in", () => {
  const info = turnErrorInfo(
    "Failed to authenticate: OAuth session expired and could not be refreshed"
  );
  assert.equal(info.code, "subscription-expired");
  assert.equal(info.headline, "Anthropic sign-in expired");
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
  const info = turnErrorInfo(text, undefined, { failedAtMs: Date.now() });
  assert.equal(info.code, "quota");
  assert.match(info.hint, /^Resets in about 2 hours\. /);
  assert.equal(info.retryable, false);
});

test("a system error keeps its raw text as the reason (which file, which resource)", async () => {
  const { showsRawReason } = await import("./turn_errors.mjs");
  const eperm = turnErrorInfo(
    "Error: EPERM: operation not permitted, chmod /data/agent.sqlite"
  );
  assert.equal(eperm.code, "runtime-permission");
  assert.equal(showsRawReason(eperm), true);
  assert.equal(showsRawReason(turnErrorInfo(INSIDER)), false);
  assert.equal(showsRawReason(turnErrorInfo("Please run /login")), false);
});

test("an admin is never told to ask an admin, for any known error", () => {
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
  for (const text of [...cases.map((c) => c.error), ...extra]) {
    const info = turnErrorInfo(text, undefined, {
      admin: true,
      failedAtMs: Date.now(),
    });
    const said = [info.hint, ...(info.models || []).map((m) => m.next)].join(
      " "
    );
    assert.doesNotMatch(said, /\badmin(istrator)?\b/i, `${text} -> ${said}`);
  }
});

test("a member is pointed at their workspace admin for an admin fix", () => {
  const info = turnErrorInfo(
    "OpenAI API error: 401 Unauthorized. Incorrect API key"
  );
  assert.equal(info.hint, "Ask your admin to reconnect it or update its key.");
  const admin = turnErrorInfo(
    "OpenAI API error: 401 Unauthorized. Incorrect API key",
    undefined,
    {
      admin: true,
    }
  );
  assert.equal(admin.hint, "Reconnect it or update its key in AI models.");
});

test("Report error shows exactly where the copy sends people to support", async () => {
  const { default: rules } = await import("./turn_error_rules.mjs");
  for (const rule of rules) {
    const copy = [rule.headline, rule.hint, rule.adminHint || ""].join(" ");
    assert.equal(
      /\bsupport\b/i.test(copy),
      rule.support === true,
      `${rule.code}: copy and the support flag disagree`
    );
  }
});

test("a failover offers Report only when some model needs support", () => {
  assert.equal(turnErrorInfo(INSIDER).support, false);
  assert.equal(turnErrorInfo(`${INSIDER.slice(0, 240)}...`).support, true);
  assert.equal(turnErrorInfo("Please run /login").support, false);
  assert.equal(turnErrorInfo("ws open failed").support, true);
  assert.equal(turnErrorInfo("frobnicator jammed").support, true);
});
