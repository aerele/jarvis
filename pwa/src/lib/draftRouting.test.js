import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

const view = fs.readFileSync(new URL("../views/ChatView.vue", import.meta.url), "utf8");
const squash = (t) => t.replace(/\s+/g, " ").trim();
const tag = (open, from = 0) => {
	const at = view.indexOf(open, from);
	assert.ok(at >= 0, `${open} is in ChatView.vue`);
	return view.slice(at, view.indexOf("/>", at) + 2);
};

// LEGACY GUARD. A pending item that is not a server draft card keeps the amber tile and its
// sheet exactly as before the phone drew draft cards; with the site flag off no item is a draft
// card, so nothing on the phone may change. This stores the whitespace-squashed markup of the
// legacy branch. Before the phone drew draft cards the tile was
// `<DecisionCard v-for="(p, pi) in orderedPending" :key="p.token" ...rest...>`; the rest below is
// that markup unchanged, and `v-else` replaces the loop attributes that moved to the <template>.
// TO CHANGE IT ON PURPOSE: edit the legacy markup, run this file, copy the squashed text printed in
// the failure into the constant, and say in the commit why the legacy tile changed.
const LEGACY_TILE =
	'<DecisionCard v-else :summary=" (orderedPending.length > 1 ? `${pi + 1} of ${orderedPending.length}: ` : \'\') + (p.summary || p.tool || `${agentName} needs your approval`) " :earlier="!isRecentCard(p)" :proposed="proposedLabel(p.created_at, cardClock)" @open="openDecision(p)" />';
const LEGACY_NOTE =
	'<p v-if="showOlderCardsNote" class="jv-typehint"> An earlier action card is still waiting. Tap it to approve or discard. </p>';
const LEGACY_SHEET =
	'<DecisionSheet :key="`${decisionContext?.generation ?? viewGeneration}:${ decisionContext?.conversation ?? \'\' }:${decisionContext?.token ?? \'\'}`" :action="decision" :view-generation="decisionContext?.generation ?? viewGeneration" :streaming="sending" @close="onDecisionClose" @resolved="onResolved" @settled="onDecisionSettled" @busy="onDecisionBusy" />';

// Break: the amber tile, its note or its sheet changes for a pending item that is not a draft card
// (a sensitive card, a submit, anything with the flag off).
test("the legacy tile, its note and its sheet are unchanged", () => {
	assert.equal(squash(tag("<DecisionCard")), LEGACY_TILE);
	const note = view.indexOf('<p v-if="showOlderCardsNote"');
	assert.equal(squash(view.slice(note, view.indexOf("</p>", note) + 4)), LEGACY_NOTE);
	assert.equal(squash(tag("<DecisionSheet")), LEGACY_SHEET);
});

// Break: a draft item draws the tile too (two controls for one card), or a non-draft item is
// drawn by the draft card. The route is ONE v-if / v-else on the item, inside the one loop.
test("one loop over the shown order: a draft item is the inline card, everything else the tile", () => {
	assert.equal(view.split('v-for="(p, pi) in orderedPending"').length - 1, 1);
	const loop = view.slice(view.indexOf('<template v-for="(p, pi) in orderedPending"'));
	const draft = loop.indexOf('<div v-if="isToolDraftItem(p)"');
	const tile = loop.indexOf("<DecisionCard\n");
	assert.ok(
		draft > 0 && tile > draft,
		"the v-if draft branch comes first, the tile is its v-else"
	);
	assert.match(loop.slice(tile, tile + 40), /<DecisionCard\s+v-else/);
	assert.match(loop.slice(draft, tile), /class="jv-tool-draft jv-draft-tokens"/);
	assert.match(loop.slice(draft, tile), /:ctx="draftModel\.ctxMap\[p\.token\]"/);
	// Create, Review and Cancel are wired (12-16: one Review door, Edit lives inside the panel).
	assert.match(loop.slice(draft, tile), /@create="decideDraft\('create', p\)"/);
	assert.match(loop.slice(draft, tile), /@review="draftSheet\.openPreview\(p\)"/);
	assert.doesNotMatch(loop.slice(draft, tile), /@edit=|@preview=/);
	assert.match(loop.slice(draft, tile), /@cancel="decideDraft\('cancel', p\)"/);
});

// P5. A typed "confirm 2" binds to the token sitting at position 2 of `approval_tokens`
// (jarvis/chat/api.py _typed_confirmation: client_tokens[i]). The card numbers drawn on screen
// are the position in `orderedPending`; the send path passes exactly that list in that order. A
// draft card is an item of the same list, so its "confirm N" hint names the record it shows.
// Break: the send path takes the tokens from another list or order than the one the cards are
// numbered from (a typed "confirm 2" would approve a different record). The text argument may
// carry a Reply's quote in front (#2191); the tokens are what is pinned.
test("typed approval sends the tokens in the order the cards are shown and numbered", () => {
	assert.match(
		view,
		// (the text is the composer's, with a "+" menu skill token in front when one is picked;
		// the "+" menu's context follows the tokens)
		/sendRecovery\.stage\(\s*cid,[^;]*?\bbody,\s*ready,\s*orderedPending\.value\.map\(\(p\) => p\.token\),\s*plusSendContext\(\)\s*\)/
	);
	assert.match(view, /items: orderedPending\.value,/); // the draft cards' numbers
	assert.match(view, /`\$\{pi \+ 1\} of \$\{orderedPending\.length\}: `/); // the tiles' numbers
});

// Break: the view stops passing one of the three signals that make the draft card safe on the
// phone: the one-card flag, the in-flight keep in loadPending, the reset on a chat switch. The
// libs are tested on their own; only the view can lose the wiring.
test("the view wires the one-card flag, the in-flight keep and the chat-switch reset", () => {
	assert.match(
		view,
		/draftAnchor\(messages\.value, items\.value, \{ parkedDraft: draftModel\.value\.parked \}\)/
	);
	const load = view.slice(view.indexOf("async function loadPending("));
	assert.match(
		load.slice(0, load.indexOf("pending.value = next;")),
		/keepBusyItems\([\s\S]*pending\.value,\s*draftUi\.busyTokens\(\)/
	);
	const sw = view.slice(view.indexOf("() => props.id,"));
	assert.match(sw.slice(0, sw.indexOf("\n);")), /draftUi\.reset\(\);/);
});

// Break: a draft card asks the person to confirm in a window.confirm (the card's Cancel asks
// nothing more than the desktop's does); only the legacy sheet keeps its own.
test("the draft card's handlers never call window.confirm", () => {
	const at = view.indexOf("function decideDraft(");
	assert.ok(at > 0);
	assert.doesNotMatch(view.slice(at, view.indexOf("\n}\n", at)), /confirm\(/);
});

// Break: the view stops wiring the edit sheet to what makes it safe: the sheet is not mounted, a
// conversation switch or leaving the chat leaves the previous chat's form open, the phone's back
// button leaves the chat over unsaved edits, or a saved card can be put back on the list by a stale
// read (the removal does not settle its token).
test("the view mounts the edit sheet, resets it on a switch and on unmount, guards back and chat-to-chat, settles a saved card", () => {
	assert.match(view, /<DraftSheet :host="draftSheet" \/>/);
	const sw = view.slice(view.indexOf("() => props.id,"));
	assert.match(sw.slice(0, sw.indexOf("\n);")), /draftSheet\.reset\(\);/);
	const gone = view.slice(view.indexOf("onUnmounted(() => {"));
	assert.match(gone.slice(0, gone.indexOf("\n});")), /draftSheet\.reset\(\);/);
	// the guard gets the route change (it tells Back from another chat), and the sheet holds one
	// history entry through the router (the real router is run in PwaDraftSheetBack.spec.js)
	assert.match(
		view,
		/onBeforeRouteLeave\(\(to, from\) => draftSheet\.guardLeave\(to, from\)\);/
	);
	// a chat-to-chat change is an update of the same route record
	assert.match(
		view,
		/onBeforeRouteUpdate\(\(to, from\) => draftSheet\.guardLeave\(to, from\)\);/
	);
	assert.match(view, /const sheetHistory = makeSheetHistory\(router\);/);
	assert.match(view, /history: sheetHistory,/);
	// a reload with the marker in the URL is cleaned when the view mounts
	const mounted = view.slice(view.indexOf("onMounted(async () => {"));
	assert.match(mounted.slice(0, 400), /sheetHistory\.clearStale\(\);/);
	const make = view.slice(view.indexOf("const draftSheet = makeDraftSheet({"));
	const io = make.slice(0, make.indexOf("\n});"));
	assert.match(
		io,
		/removePending: \(token\) => \{[^}]*pending\.value = pending\.value\.filter[^}]*settledTokens\.value = withExcluded\(settledTokens\.value, \[token\]\)/
	);
	// the card is told which form is open and which is being built
	assert.match(view, /editingToken: draftSheet\.editingToken\.value,/);
	assert.match(view, /buildingToken: draftSheet\.building\.value,/);
});

// Break: the phone's Create / Cancel goes back to a decision of its own (a copy of the desktop's
// reply handling, which drifted: it made a card vanish while the draft was still Pending), or the
// legacy sheet's helpers are used to decide a draft card again.
test("the draft card decides a reply with the shared decision, not a phone copy", () => {
	const host = fs.readFileSync(new URL("./draftCardHost.js", import.meta.url), "utf8");
	assert.match(host, /from "\.\.\/\.\.\/\.\.\/frontend\/src\/lib\/chatCardActions\.js"/);
	for (const shared of ["confirmReplyOutcome", "dismissReplyOutcome", "thrownCardError"])
		assert.ok(host.includes(shared), shared);
	assert.doesNotMatch(host, /keptCard|denyOutcome|draftCardDecision/);
	assert.ok(!fs.existsSync(new URL("./draftCardDecision.js", import.meta.url)));
});

// Break: the view stops telling the one-card rule about a draft the thread knows (the typed draft
// card flashes on open, and right after a decision, until the list is read), keeps the tile's note
// for a draft card, or the legacy note's own markup changes.
test("the view feeds the one-card rule from the thread and from a decision settling, and words the draft's note apart", () => {
	assert.match(
		view,
		/holdsDraftRow:\s+rowsHoldPendingDraft\(olderPending\.value, messages\.value\)\s+\|\|\s+decisionsSettling\.value > 0,/
	);
	assert.match(view, /const showOlderCardsNote = computed\(\(\) => olderNotes\.value\.tile\);/);
	assert.match(
		view,
		/<p v-if="showOlderDraftNote" class="jv-typehint">\s+An earlier draft is still waiting\. Use its buttons to create or cancel it\.\s+<\/p>/
	);
});
