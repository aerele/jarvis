// One source of truth for the parked confirmation-card order in the Desk widget.
//
// A typed "confirm 2" selects by the number the user sees: the server binds it to
// the token this client showed in that position (approval_tokens), so numbered
// cards order stably, by (created_at ascending, then token by CODE UNIT) - the
// key every client (and the server's own listing) uses. created_at (P0c) is the
// mint time; expires_at is only the fallback for a card minted before created_at
// existed (a mixed deploy).
//
// Code unit, not localeCompare: locale rules disagree on mixed-case tokens and
// would number the same cards differently from client to client.
//
// This widget is a separate build from the SPA/PWA, so the comparator is
// duplicated here and pinned by its own test (pending_order.test.mjs). The bug
// this guards against was not the comparator itself but a card built WITHOUT
// expires_at, so the tests also assert the field survives onto the item.

function sortEpoch(c) {
  return c.created_at ?? c.expires_at ?? 0;
}

export function comparePendingCards(a, b) {
  return (
    sortEpoch(a) - sortEpoch(b) ||
    (a.token < b.token ? -1 : a.token > b.token ? 1 : 0)
  );
}

export function sortPendingCards(cards) {
  return [...(cards || [])].sort(comparePendingCards);
}

// The tokens a typed "no" discarded (send_message's `typed_rejection`),
// mirrors frontend/src/lib/typedCardReply.js / pwa/src/lib/typedCardReply.js.
export function discardedTokens(res) {
  const d = res && res.typed_rejection && res.typed_rejection.discarded;
  return new Set(
    (Array.isArray(d) ? d : []).map((x) => x && x.token).filter(Boolean)
  );
}

// A typed "no" discards its cards before the turn starts; drop them from the
// stack so they never linger as live offers. Tolerates a server that sends no
// such field.
export function dropDiscarded(cards, res) {
  return withoutTokens(cards, discardedTokens(res));
}

// D1: dropDiscarded only settles the on-screen stack for one call; resyncPending
// rebuilds rowItems from messages.value on every poll, and that transcript row
// stays "pending" until the next load(). Send() folds each newly-discarded
// token in here (mirrors the SPA/PWA's settledTokens) so a stale row can't
// resurrect a card the user already sent "no" to.
export function withExcluded(exclusions, tokens) {
  const out = new Set(exclusions || []);
  for (const t of tokens || []) if (t) out.add(t);
  return out;
}

// Drop entries whose token is excluded - used to keep a locally-settled token
// (withExcluded, above) out of a merge built from a stale transcript row or a
// backstop read that raced the discard.
export function withoutTokens(items, excluded) {
  if (!excluded || !excluded.size) return items || [];
  return (items || []).filter((c) => !excluded.has(c.token));
}

// A safety-update terminal receipt can arrive through two paths: first in the
// durable transcript, then as the direct Confirm response (or in the other
// order). Both paths must remove the spent token. Only the first path may add
// its Done-only notice. Keep a notice set separate from `settledTokens`: a
// typed discard also settles a token, but must not hide a later safety reason.
export function safetyUpdateTransition(state, token) {
  const settledTokens = withExcluded(state?.settledTokens, [token]);
  const safetyNoticeTokens = state?.safetyNoticeTokens || new Set();
  const shouldEnqueue = !!token && !safetyNoticeTokens.has(token);
  return {
    settledTokens,
    safetyNoticeTokens: withExcluded(safetyNoticeTokens, [token]),
    pending: withoutTokens(state?.pending, settledTokens),
    shouldEnqueue,
  };
}

// Keep the card unless the Confirm answer settled it, with why (mirrors the SPA's
// lib/chatCardActions.js keepsChatCard); "" = the card is spent, retire it. A "no"
// without a reason_code is a legacy card's: its token is used.
const KEPT = {
  busy: "This action is being handled right now. Try again in a moment.",
  executing: "This action is already running.",
  identity_refused:
    "This action can no longer run as the person it was proposed for, for example because their access changed. Nothing ran. Ask again in the chat.",
  armed_run:
    "This macro run is stopping, so this action was withdrawn. Nothing ran. Start the macro again if you still need it.",
};
const SETTLED_STATUS = [
  "Executed",
  "Failed",
  "Discarded",
  "Cancelled",
  "Superseded",
];
const SETTLED_CODE = ["not_found", "already_handled", "safety_update"];
export function keptCardMessage(res) {
  if (!res || res.ok !== false || !res.reason_code) return "";
  if (
    SETTLED_STATUS.includes(res.pa_status) ||
    SETTLED_CODE.includes(res.reason_code)
  )
    return "";
  return (
    KEPT[res.reason_code] ||
    (res.error && res.error.message) ||
    "The server refused this action and sent no reason. Reload the page to see where it stands."
  );
}

// A terminal outcome removes the card from the stack. Most outcomes have no
// safe client-side recovery message. A safety update is different: the server
// cancelled the card before dispatch, so the person must be told that no action
// ran and that they can submit it again if still needed.
const SETTLED_REASONS = {
  safety_update:
    "This confirmation was cancelled during an agent safety update. Submit the action again if it is still needed.",
};
export function settledReasonMessage(res) {
  if (!res || res.ok !== false || !res.reason_code) return "";
  return SETTLED_REASONS[res.reason_code] || "";
}

// Typed yes/no scope (decision 6), mirrored from frontend/src/lib/typedCardReply.js:
// a bare or sweep phrase ("go ahead", "confirm all") binds only the cards parked
// since the user's latest message (the server's `recent`). An older card is
// "Earlier" and only its number binds it, so the hint never offers it a bare phrase.
export function isRecentCard(card) {
  return !!card && card.recent !== false;
}

export function typedApprovalHint(cards) {
  const n = (cards || []).length;
  if (!n) return "";
  const allRecent = cards.every(isRecentCard);
  if (n > 1)
    return allRecent
      ? `or type "confirm all", or "confirm 1 and ${n}"`
      : `or type "confirm 1 and ${n}"`;
  return allRecent ? 'or type "go ahead"' : 'or type "confirm 1"';
}

// The hint the panel prints under its stack. A typed "go ahead" or "confirm all" approves every
// card it binds, a draft among them, and the panel cannot show what a draft holds (it only offers
// "Review in full chat"). So while ANY card is a draft (`draft_title`, pending_items.mjs) the hint
// never offers a bare or stack-wide phrase; it offers only the number of each ORDINARY card, its
// 1-based position in the shown order (= the sent approval_tokens order, which is what the server
// binds "confirm N" to). All drafts: no hint. The composer still works; a typed reply is not blocked.
export function visibleTypedHint(cards) {
  const list = cards || [];
  if (!list.some((c) => c && c.draft_title)) return typedApprovalHint(list);
  const numbers = [];
  list.forEach((c, i) => {
    if (c && !c.draft_title) numbers.push(`"confirm ${i + 1}"`);
  });
  return numbers.length ? `or type ${numbers.join(" or ")}` : "";
}

// An accepted send means the user just spoke: the cards on screen when they sent
// (`tokens`) are now older than their latest message.
export function markCardsEarlier(cards, tokens) {
  const shown = new Set(tokens || []);
  return (cards || []).map((c) =>
    shown.has(c.token) ? { ...c, recent: false } : c
  );
}

// A card only ever ages, so when a resync's sources disagree the Earlier reading
// wins: a transcript row loaded before the send must not re-offer a bare phrase.
export function keepEarlier(cards, ...sources) {
  const older = new Set();
  for (const src of sources)
    for (const c of src || []) if (c && c.recent === false) older.add(c.token);
  return (cards || []).map((c) =>
    older.has(c.token) && isRecentCard(c) ? { ...c, recent: false } : c
  );
}
