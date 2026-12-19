import { describe, it, expect } from "vitest";
import fs from "fs";
import path from "path";

/**
 * A typed go-ahead is answered by the server running the confirmation, NOT by
 * starting a turn. So no run:start, no assistant:delta and no run:end are
 * coming, and the client has to take the spinner down itself. If it does not,
 * the composer locks forever on the one interaction the whole gate depends on.
 *
 * These pin the client half of that contract at the source level, the same way
 * chatAction.spec.js pins the two gates that used to disagree.
 */

const src = fs.readFileSync(path.resolve(__dirname, "../views/ChatView.vue"), "utf8");

// send()'s confirmed handling sits on the ACCEPTED path, after the rejection
// block. It has to: the voice-dictation lifecycle tests anchor on the FIRST
// occurrence of the one-shot context clear and the voice release, so a second
// copy of either above the rejection block silently moves their anchor.
const CONFIRMED = "if (r && r.confirmed) {";
const confirmedAt = src.indexOf(CONFIRMED);
const sendConfirmedBlock = src.slice(confirmedAt, confirmedAt + 700);

describe("send() handles a confirmed response", () => {
	it("keeps a confirmed response OUT of the rejection branch", () => {
		// A failed confirmation carries ok:false AND confirmed:true. Falling into the
		// rejection branch would restore the text to the composer and tell the user
		// the send failed, when in fact their card was spent. The guard excludes it
		// explicitly rather than relying on branch order.
		expect(confirmedAt).toBeGreaterThan(-1);
		expect(src).toContain("if (r && r.ok === false && !r.confirmed) {");
	});

	it("reuses the accepted path's one-shot clear and voice release", () => {
		// Duplicating them above the rejection block is what broke the voice
		// lifecycle tests, which anchor on the FIRST occurrence of each.
		const sendStart = src.indexOf("async function send(textArg, resendAck)");
		const consumed = src.indexOf(
			"consumeRecoveredContext(sendRequest, _sentScope);",
			sendStart
		);
		expect(consumed).toBeGreaterThan(sendStart);
		expect(consumed).toBeLessThan(confirmedAt);
		expect(src.indexOf("if (_voiceAck) voiceStore?.acknowledge(_voiceAck);")).toBeLessThan(
			confirmedAt
		);
	});

	it("unlocks the composer, since no run will arrive to do it", () => {
		const block = sendConfirmedBlock;
		expect(block).toContain("sending.value = false;");
		expect(block).toContain("waiting.value = false;");
	});

	it("retires EVERY card the server confirmed, not just the first", () => {
		// A bulk approval spends N tokens in one response. Removing one would leave
		// the rest on screen as live-looking offers for writes that already ran.
		expect(sendConfirmedBlock).toContain("for (const t of r.tokens || []) removePending(t);");
	});

	it("drops the optimistic bubble, because nothing was persisted for it", () => {
		// The button records no user message either. Leaving the bubble would show a
		// message that a reload does not bring back.
		const block = sendConfirmedBlock;
		expect(block).toContain("messages.value.filter((x) => x.name !== tmpName)");
	});

	it("routes both outcomes through one shared resolver", () => {
		// The typed path and the button must not drift in what the user then sees.
		expect(src).toContain(
			"async function onTypedConfirmResolved(r, view = captureChatView())"
		);
		expect(src).toContain("await onTypedConfirmResolved(r, _sentView);");
	});

	it("fences a late typed-confirm response to the view that sent it", () => {
		const sendStart = src.indexOf("async function send(textArg, resendAck)");
		const sendBody = src.slice(
			sendStart,
			src.indexOf("// Proactive (Jarvis-initiated)", sendStart)
		);
		expect(sendBody).toContain("const _sentView = captureChatView();");
		expect(sendConfirmedBlock).toContain("if (!chatViewIsCurrent(_sentView)) return;");
	});
});

describe("the shared resolver covers every outcome", () => {
	const fnAt = src.indexOf("async function onTypedConfirmResolved(r, view = captureChatView())");
	const fn = src.slice(fnAt, src.indexOf("// Dismiss: consume the token server-side", fnAt));

	it("surfaces a storage outage and re-reads the parked list", () => {
		// The write did NOT run and the card is already off screen, so the list has
		// to be re-read or the user loses the card entirely.
		expect(fn).toContain("confirmationStorageUnavailable(r)");
		expect(fn).toContain("resyncPendingConfirmations(view.conversation)");
		expect(fn).toContain("if (!chatViewIsCurrent(view)) return;");
	});

	it("explains an invalid token instead of failing silently", () => {
		expect(fn).toContain('r.error.type === "InvalidConfirmation"');
	});

	it("reloads so the durable receipt chip is what the user sees", () => {
		expect(fn).toContain("loadConversation(view.conversation)");
	});

	it("raises the queued chip when the continuation is queued", () => {
		expect(fn).toContain("queuedTurn.value = {");
		expect(fn).toContain("sending.value = true;");
	});
});

describe("the card advertises both ways to approve", () => {
	it("shows the hint once per stack, on the last card", () => {
		// A queue of five must not repeat the same line five times.
		// the formatter may wrap the value onto its own lines
		expect(src).toMatch(
			/:hint="\s*pi === visiblePendingActions\.length - 1 \? typedApprovalHint : ''\s*"/
		);
	});

	it("builds the hint from the unit-tested helper, never for an Earlier card's bare phrase", () => {
		// PR-3b: the hint text (dynamic numbers, and no bare "go ahead" for a card
		// parked before the user's latest message) lives in lib/typedCardReply.js,
		// whose behaviour is pinned by typedCardReply.spec.js.
		expect(src).toContain(
			"const typedApprovalHint = computed(() => hintFor(visiblePendingActions.value));"
		);
		expect(src).not.toContain('or type "go ahead"');
	});

	it("labels a card parked before the user's latest message Earlier", () => {
		expect(src).toContain('<span v-if="!isRecentCard(pa)" class="jv-pending-earlier"');
	});

	it("numbers the cards, since a typed selection picks by that number", () => {
		// whitespace-tolerant: the card sits one level deeper (under the draft/legacy branch), so
		// the formatter may put the two attributes on separate lines
		expect(src).toMatch(/v-if="visiblePendingActions\.length > 1"\s+class="jv-pending-num"/);
		expect(src).toContain("{{ pi + 1 }} of {{ visiblePendingActions.length }}");
	});

	it("orders the cards through the shared, unit-tested comparator", () => {
		// The order a typed "confirm 1" resolves against is now the single
		// sortPendingCards() source of truth (behaviour pinned in
		// sortPendingCards.spec.js with real inputs), not an inline sort grepped
		// for its text - a source grep passes even when a client drops expires_at,
		// which is exactly how the Desk-widget wrong-write bug shipped.
		expect(src).toContain("sortPendingCards(");
	});
});

describe("a typed reply that goes on to Jarvis (decisions 13 and 14)", () => {
	const at = src.indexOf("const _spokeIn = r?.conversation_id || sentFrom;");
	const accepted = src.slice(at, src.indexOf("if (r && r.queued", at));

	it("drops the cards a typed no discarded, without a mid-send reload", () => {
		expect(accepted).toContain("for (const t of discardedTokens(r)) removePending(t);");
		expect(accepted).not.toContain("loadConversation(");
	});

	it("ages the stack and raises the non-blocking older-card note", () => {
		expect(accepted).toContain("markCardsEarlier(pendingActions.value, _spokeIn);");
		expect(accepted).toContain(
			'olderCardsNoteFor.value = r?.older_cards_waiting ? _spokeIn : "";'
		);
	});

	it("keeps the note only while an older card is still on screen", () => {
		expect(src).toContain("visiblePendingActions.value.some((pa) => !isRecentCard(pa))");
		expect(src).toContain(
			'<div class="jv-pending-older-note" role="status" aria-live="polite">'
		);
	});

	it("honours a discard that rode a refused send (the admission race)", () => {
		const start = src.indexOf("if (r && r.ok === false && !r.confirmed) {");
		const refused = src.slice(start, src.indexOf("const _plan = planRejectedSend", start));
		expect(refused).toContain("for (const t of discardedTokens(r)) removePending(t);");
	});
});

describe("a typed go-ahead is deliberately confirm-only (never approve_and_run)", () => {
	// D-TRIGGER (skill approve-and-run, §3.5): the typed shortcut pins to
	// step-by-step. approve_and_run is reachable ONLY through a runnable card's
	// own "Approve & run" button - a typed phrase must never open one, however
	// many gated writes it declares.
	it("documents the pin at the approvalTokens send site", () => {
		expect(src).toContain(
			"const approvalTokens = visiblePendingActions.value.map((a) => a.token);"
		);
		expect(src).toContain("Deliberately confirm-only (step-by-step)");
	});

	it("calls api.approveAndRun from exactly one place - approveAndRunPending, never send()", () => {
		const callSites = src.split("api.approveAndRun(").length - 1;
		expect(callSites).toBe(1);
		const fnAt = src.indexOf("async function approveAndRunPending(pa)");
		expect(fnAt).toBeGreaterThan(-1);
		// The one call site sits AFTER the function's own declaration, i.e. inside
		// its body - not inside send()/onTypedConfirmResolved above it.
		expect(src.indexOf("api.approveAndRun(")).toBeGreaterThan(fnAt);
	});

	it("gives approveAndRunPending its own busy token, never reusing pa.busy alone to pick a label", () => {
		// Two buttons (Step-by-step / Approve & run) now share one card's pa.busy -
		// without a second signal neither button could tell which one is running.
		expect(src).toContain("const approveRunBusyToken = ref(null);");
		expect(src).toContain("approveRunBusyToken.value = token;");
	});
});

describe("the older-cards note", () => {
	it("is a permanent polite live region whose text alone toggles", () => {
		// A region inserted together with its text is often not announced, so it must
		// stay mounted (no v-if / v-show) and only its content changes.
		const at = src.indexOf('class="jv-pending-older-note"');
		expect(at).toBeGreaterThan(-1);
		const open = src.slice(src.lastIndexOf("<div", at), src.indexOf(">", at) + 1);
		expect(open).toContain('role="status"');
		expect(open).toContain('aria-live="polite"');
		expect(open).not.toMatch(/v-if|v-show|v-else/);
		expect(src.slice(at, src.indexOf("</div>", at))).toContain("{{ olderCardsNoteText }}");
		expect(src).toMatch(
			/const olderCardsNoteText = computed\(\(\) =>\s+showOlderCardsNote\.value/
		);
	});
});
