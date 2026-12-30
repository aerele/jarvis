<script setup>
import { parkedByCard } from "@shared/lib/draftParked.js";
import { reportToolsByAssistant } from "@shared/lib/reportScope.js";
import {
	computed,
	defineAsyncComponent,
	inject,
	nextTick,
	onMounted,
	onUnmounted,
	reactive,
	ref,
	watch,
} from "vue";
import BrandMark from "../components/BrandMark.vue";
import {
	holdActive,
	raiseHold,
	clearHold,
	recheck as recheckMaintenance,
} from "../maintenanceGate";
import { agentName } from "@/branding";
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRouter } from "vue-router";
// The desktop SPA's renderer — dependency-free, and sharing it means an agent
// reply reads identically on both surfaces.
import { renderMarkdown } from "@shared/markdown.js";
import { admitEvent } from "@jsshared/pump_fence.mjs";
import { eventFence } from "../lib/pump_fence_state.js";
import { draftAnchor } from "../lib/draftAnchor.js";
import { makeDraftUi, olderCardNotes, rowsHoldPendingDraft } from "../lib/draftCardUi.js";
import { makeDraftSheet } from "../lib/draftSheetHost.js";
import { makeSheetHistory } from "../lib/sheetHistory.js";
import { receiptLines } from "../lib/draftReceiptLines.js";
import { hiddenSteps, proposeSubmitStep } from "../lib/draftReceiptHost.js";
import { makeReceiptUi } from "../lib/receiptUi.js";
import {
	cardOfItem,
	isToolDraftItem,
	keepBusyItems,
	phoneDraftModel,
	runDraftDecision,
} from "../lib/draftCardHost.js";
import { isShowCardRequest } from "../lib/showCardRequest.js";
import { isImeKey } from "../lib/composerEnter.js";
import {
	endsRecovering,
	recoveringFromEvent,
	recoveringLabel,
	recoveringOnReload,
} from "../lib/recovering.js";
import {
	canSendAgain as canSendAgainItem,
	newestAssistantKey as newestKeyOf,
	sendAgainBlocked,
	sendAgainOutcome,
} from "../lib/sendAgain.js";
import { advanceViewGeneration, isViewCurrent } from "../lib/viewGeneration.js";
import * as api from "../api";
import { store } from "../store";
import {
	actionBlockState,
	messageChips,
	parseAction,
	parseCards,
	parseCharts,
	parseSkillsUsed,
	stripAgentBlocks,
	toolStatus,
} from "../lib/blocks";
import { settledFailureMs, spanBetween } from "../lib/time";
import { proposedLabel } from "../lib/cardAge.js";
import { sortPendingCards } from "../lib/sortPendingCards.js";
import {
	admitRealtimePendingCards,
	mergePendingSources,
	pendingActionsFromRows,
	settleSafetyUpdate,
	withExcluded,
} from "../lib/pendingResync.js";
import {
	heldNewestSeq,
	mergeNewestPage,
	prependOlderPage,
	refreshNames,
} from "@shared/lib/historyPaging.js";
import {
	discardedTokens,
	isRecentCard,
	markCardsEarlier,
	typedApprovalHint as hintFor,
} from "../lib/typedCardReply.js";
import ActionCard from "../components/ActionCard.vue";
import ChartCard from "../components/ChartCard.vue";
import DraftCard from "@shared/components/chat/DraftCard.vue";
import ExportCard from "@shared/components/chat/ExportCard.vue";
import { exportSummary } from "@shared/lib/exportJobs.js";
import ReportScope from "../components/ReportScope.vue";
import Composer from "../components/Composer.vue";
import { cleanQuote, quoteMarkdown, splitQuote } from "@jsshared/reply_quote.mjs";
import SelectionActions from "@shared/components/chat/SelectionActions.vue";
import ReplyQuote from "@shared/components/chat/ReplyQuote.vue";
import SuggestedReplies from "@shared/components/chat/SuggestedReplies.vue";
import { suggestRepliesOn } from "@shared/lib/suggestRepliesPref";
import ComposerPlusMenu from "@shared/components/chat/ComposerPlusMenu.vue";
import SkillPill from "@shared/components/chat/SkillPill.vue";
import { withSkillToken } from "@shared/lib/skillToken.js";
import { createReader } from "@jsshared/read_aloud.mjs";
import {
	boundedDelivery,
	newSendRequestId,
	deliveryFailureCopy,
} from "@shared/lib/sendDelivery.js";
import SendRecoveryCard from "../components/SendRecoveryCard.vue";
import { recoveryState, sendRecovery } from "../sendRecoveryStore";
import DecisionCard from "../components/DecisionCard.vue";
import DraftReceipt from "../components/DraftReceipt.vue";
import DraftSheet from "../components/DraftSheet.vue";
import DecisionSheet from "../components/DecisionSheet.vue";
import FilePreviewSheet from "../components/FilePreviewSheet.vue";
import { turnErrorInfo } from "../../../jarvis/public/js/turn_errors.mjs";
import { failureLine } from "../lib/failureLine.js";
import {
	cancelCopy,
	failureCopy,
	uploadFailureCopy,
} from "../../../jarvis/public/js/shared/chat_failure_copy.mjs";
import {
	openErrorReport,
	showReportError,
} from "../../../jarvis/public/js/shared/support_error_report.mjs";
import MessageMedia from "../components/MessageMedia.vue";
import RecordCards from "../components/RecordCards.vue";
import Sheet from "../components/Sheet.vue";
import SkillChips from "../components/SkillChips.vue";
import ThinkingIndicator from "../components/ThinkingIndicator.vue";
import VersionPill from "../components/VersionPill.vue";
import { canShare, shareAnswer } from "../lib/shareAnswer.js";
import { haptic } from "../lib/haptics";
import { clearChatNotifications } from "../lib/push";
// Lazy: the voice sheet pulls in the shared audio recorder, and a user who never
// taps the mic should never pay for it.
const VoiceSheet = defineAsyncComponent(() => import("../components/VoiceSheet.vue"));

const props = defineProps({ id: { type: String, default: "" } });
const router = useRouter();
const socket = inject("$socket");

// "new" is a route-only placeholder: the conversation does not exist until the
// first send, which is when the backend creates (or focuses) it and tells us
// its real id.
const convId = ref(props.id === "new" ? "" : props.id);
const conversation = ref(null);
// Deep link to this thread in the desktop web chat (outside the PWA's
// /jarvis-mobile scope), where the SPA draws diagrams the PWA can't.
const webChatUrl = computed(() =>
	convId.value ? `/jarvis/c/${encodeURIComponent(convId.value)}` : "/jarvis/"
);
const messages = ref([]);
// History paging (#715 F13): `messages` is the newest page plus the older pages the
// reader scrolled up to; pending cards older than all of them ride in olderPending.
const historyPaging = ref({ hasMore: false, before: null, newest: null });
const olderPending = ref([]);
const loadingOlder = ref(false);
const input = ref("");
const loading = ref(false);
const sendBusy = ref(false);
const errorBanner = ref("");
// { [message_id]: code } from a live run:error event; not persisted, so a
// reload (messages re-fetched via load()) falls back to classifying the
// persisted error string alone. Without this, the banner above (which does
// get the live code) and this same message's inline error card would name
// the failure differently for the SAME event - the exact #702 defect this
// feature exists to fix, reproduced across two elements on one screen.
const errorMeta = ref({});
const attachments = ref([]);
const pending = ref([]); // parked writes awaiting approval
// A typed "confirm 2" binds to the token shown as number 2 here (approval_tokens),
// so the numbering must be stable: the shared, unit-tested comparator orders by
// (created_at, token by code unit), whatever order the store listed them in.
const orderedPending = computed(() => sortPendingCards(pending.value));
// Typed approval works here as on the desktop. An "Earlier" card (parked before the
// user's latest message) never gets the bare-phrase hint: only its number binds it.
const typedApprovalHint = computed(() => hintFor(orderedPending.value));
// Set when a typed yes/no bound no card (it went to Jarvis as a message); shown while
// an older card is still here, cleared with the last one (decision 13).
const olderCardsNote = ref(false);
// A tile's note and a draft card's own: a draft card has its own buttons, so the tile's "Tap it"
// line must not be shown for it (draftCardUi.olderCardNotes).
const olderNotes = computed(() =>
	olderCardNotes(orderedPending.value, {
		note: olderCardsNote.value,
		isDraft: isToolDraftItem,
		isRecent: isRecentCard,
	})
);
const showOlderCardsNote = computed(() => olderNotes.value.tile);
const showOlderDraftNote = computed(() => olderNotes.value.draft);
// A coarse clock for the "Proposed 3h ago" label on a card left waiting.
const cardClock = ref(Date.now());
let _cardClockTick = null;
const settings = ref(null);

// The turn in flight. Held separately from `messages` because it is not durable
// yet: the row exists server-side but its content arrives as a stream.
const live = ref(null); // { runId, messageId, text, tools[] }
// A reply parked for background recovery ({ messageId, reason }): a note, never a spinner.
const recovering = ref(null);
const retryingId = ref("");
// Stop is a UI-level cancel too — the backend may still finish the turn, so
// ignore what comes back rather than letting a "stopped" reply reappear.
const ignoredRuns = ref(new Set());
// JF-018: the Relay-Pump epoch/seq watermark lives in a MODULE-scope singleton
// (see ../lib/pump_fence_state.js for why): this component is route-mounted and
// unmounts on /business, /files or /, so a component-scope fence would be wiped
// on every route away and readmit the stale frames it exists to drop. The
// singleton is what actually delivers "the terminal marker outlives the view".

const decision = ref(null);
// The sheet can outlive an RPC. Bind every callback to the view that opened it
// so a late A response cannot settle or close B after a route switch.
const decisionContext = ref(null);
// The token whose Confirm/Discard RPC is currently in flight in the open
// DecisionSheet (P0c). While set, loadPending's fresh reads must not re-show
// its card: the RPC's own response already removed it, but a resync request
// issued just before the RPC committed can still return the token as live.
const inflightToken = ref(null);
function decisionIsCurrent(token, conversation, generation) {
	return (
		!!token &&
		decisionContext.value?.token === token &&
		decisionContext.value?.conversation === conversation &&
		decisionContext.value?.generation === generation &&
		isCurrent(conversation, generation)
	);
}
function openDecision(card) {
	if (!card?.token || !isCurrent(card.conversation, viewGeneration)) return;
	decisionContext.value = {
		token: card.token,
		conversation: card.conversation,
		generation: viewGeneration,
	};
	decision.value = card;
}
function clearDecision() {
	decision.value = null;
	decisionContext.value = null;
}
function settleSafetyUpdateInView(token) {
	const update = settleSafetyUpdate(
		pending.value,
		settledTokens.value,
		safetyNoticeTokens.value,
		token
	);
	pending.value = update.pending;
	settledTokens.value = update.settledTokens;
	safetyNoticeTokens.value = update.safetyNoticeTokens;
	return update.newlySettled;
}
function onDecisionClose(token, conversation, generation) {
	// Sheet close is also asynchronous: an old A sheet can finish its close
	// transition after B has opened a different sheet. Only its own view may
	// remove the decision that is currently displayed.
	if (!decisionIsCurrent(token, conversation, generation)) return;
	clearDecision();
}
function onDecisionBusy(busy, token, conversation, generation) {
	if (busy) {
		if (!decisionIsCurrent(token, conversation, generation)) return;
		inflightToken.value = token;
		return;
	}
	// A successful resolve clears decisionContext before the RPC's finally
	// emits busy:false. It still belongs to this exact view, so clear only its
	// matching in-flight token. A late A event after a switch cannot pass the
	// generation and conversation check.
	if (isCurrent(conversation, generation) && inflightToken.value === token)
		inflightToken.value = null;
}
function onDecisionSettled(token, conversation, generation) {
	// A safety update spends its token but leaves DecisionSheet open until Done.
	// Its old transcript row can still say pending, so retain the exclusion after
	// the RPC's busy guard clears and after the person acknowledges the notice.
	// Remove the matching card now as well: the terminal sheet is the only
	// actionable surface until Done, while independent safe siblings stay visible.
	if (!decisionIsCurrent(token, conversation, generation)) return;
	settleSafetyUpdateInView(token);
}
// D1: tokens a typed "no" discarded (send()'s discardedTokens, below). The
// discard only filters pending.value; messages.value keeps tool_status
// "pending" for that row until the next load(), so a resync racing that
// window (the run-scoped poll, wake, or the menu re-check) must not rebuild
// the card from it. Persists past the single RPC inflightToken covers -
// reset only on a conversation switch (below).
const settledTokens = ref(new Set());
// Typed discard uses settledTokens to keep its card out of stale reads. Keep
// safety receipts separate: a later safety update still needs its one Done
// explanation even if an old typed decision already excluded this token.
const safetyNoticeTokens = ref(new Set());
// A passive close migration can remove a cached card before the person clicks
// it. Keep one terminal explanation outside the approval sheet: it has only
// Done, never Confirm, Discard, or Retry.
const safetyUpdateNotice = ref(null);
// Several pre-close cards can be cancelled together. Keep every terminal
// receipt in order so Done acknowledges one result at a time without making a
// later cancellation silent until another transcript reload happens.
const safetyUpdateQueue = ref([]);
const SAFETY_UPDATE_COPY =
	"This confirmation was cancelled during an agent safety update. Submit the action again if it is still needed.";
function passiveSafetyUpdate(row) {
	if (row?.role !== "tool" || row.action_outcome !== "cancelled" || !row.tool_call_id)
		return null;
	let result = row.tool_result;
	if (typeof result === "string") {
		try {
			result = JSON.parse(result);
		} catch {
			return null;
		}
	}
	if (result?.reason_code !== "safety_update") return null;
	return {
		token: row.tool_call_id,
		message: result?.error?.message || SAFETY_UPDATE_COPY,
	};
}
function enqueueSafetyUpdateNotice(notice) {
	if (!safetyUpdateNotice.value) {
		safetyUpdateNotice.value = notice;
		return;
	}
	safetyUpdateQueue.value = [...safetyUpdateQueue.value, notice];
}
function observePassiveSafetyUpdates(rows) {
	for (const row of rows || []) {
		const notice = passiveSafetyUpdate(row);
		if (!notice) continue;
		const newlySettled = settleSafetyUpdateInView(notice.token);
		if (!newlySettled) continue;
		// A list response may have admitted this card before its terminal
		// transcript receipt arrived. Remove it at once so a queued receipt can
		// never leave Confirm or Discard controls on screen while it waits.
		// The sheet holds a separate card object. A passive cancellation must close
		// its matching sheet too. A direct sheet cancellation is already in
		// settledTokens and takes the continue above, so it keeps its own Done
		// result without adding a duplicate receipt here.
		if (decision.value?.token === notice.token) clearDecision();
		enqueueSafetyUpdateNotice(notice);
	}
}
function dismissSafetyUpdateNotice() {
	safetyUpdateNotice.value = safetyUpdateQueue.value[0] || null;
	safetyUpdateQueue.value = safetyUpdateQueue.value.slice(1);
}
const preview = ref(null);
const voiceOpen = ref(false);
const menuOpen = ref(false);
const renaming = ref(false);
const renameText = ref("");
const menuError = ref("");
const starred = ref(false);

const scroller = ref(null);
const composer = ref(null);

// aerele/jarvis#2191: Reply, offered on text selected in a reply, shows that text as a
// quote card at the top of the composer (WhatsApp style); the message carries it as a
// leading Markdown blockquote (the agent gets the exact text, the history keeps it, the
// bubble draws it as a quote). A new Reply replaces an unsent quote; it clears on send,
// on its close button and on a chat switch. Listen reads the selection aloud.
const quoteOf = (content) => splitQuote(content);
function replyBodyText(e) {
	const body = e?.currentTarget?.closest?.(".jv-msg-agent")?.querySelector?.(".jv-md");
	return body ? body.innerText : "";
}
const replyQuote = ref("");
function replyWith(text) {
	const quote = cleanQuote(text);
	if (!quote) return;
	replyQuote.value = quote;
	nextTick(() => composer.value?.focusEnd?.());
}
function clearReplyQuote() {
	replyQuote.value = "";
	nextTick(() => composer.value?.focusEnd?.());
}
function onSelectionAction(key, text) {
	if (key === "reply") replyWith(text);
	else if (key === "read") reader.speak("selection", text);
}
// Share: the phone's share sheet, or a copy where there is none. The chip says
// "Copied" for a moment, so a copy is not silent.
const shareCanSheet = canShare();
const sharedKey = ref("");
let sharedTimer = null;
async function shareReply(key, e) {
	const text = replyBodyText(e);
	haptic("tap");
	const result = await shareAnswer({ title: title.value, text });
	if (result === "copied") {
		sharedKey.value = key;
		clearTimeout(sharedTimer);
		sharedTimer = setTimeout(() => (sharedKey.value = ""), 1600);
	} else if (result === "failed") haptic("warn");
}
// Listen: the phone's own voice (shared/read_aloud.mjs); no chip where it has none.
// One reading at a time; it stops on a chat switch and on leaving the chat.
const reader = createReader(window);
const speakingId = ref(null);
reader.subscribe((id) => (speakingId.value = id));
watch(
	convId,
	(id) => {
		clearChatNotifications(id).catch(() => {});
	},
	{ immediate: true }
);
watch(convId, () => {
	reader.stop();
	replyQuote.value = "";
	armedSkill.value = "";
	groundWiki.value = false;
	connectorFocus.value = loadConnectorFocus(convId.value);
});

// ── the composer's "+" menu (ComposerPlusMenu, shared with the desktop chat) ──
// A picked skill rides on the next message as its "/skill_name" token (send()); wiki
// grounding is one-shot, like the desktop's book button; a connector focus holds for the
// chat until cleared, stored under the SAME per-chat key the desktop uses (same origin),
// so both screens show the same focus.
const plusSkills = ref([]);
const plusConnectors = ref([]);
const armedSkill = ref("");
const groundWiki = ref(false);
const connectorFocus = ref(null);
const _focusKey = (id) => `jarvis-connector-focus:${id}`;
function loadConnectorFocus(id) {
	if (!id) return null;
	try {
		const raw = localStorage.getItem(_focusKey(id));
		const row = raw ? JSON.parse(raw) : null;
		return row && row.key && row.label ? row : null;
	} catch {
		return null;
	}
}
function setConnectorFocus(row) {
	connectorFocus.value = row
		? { key: row.key, label: row.label, preset: row.preset || "" }
		: null;
	if (!convId.value) return;
	try {
		if (connectorFocus.value)
			localStorage.setItem(_focusKey(convId.value), JSON.stringify(connectorFocus.value));
		else localStorage.removeItem(_focusKey(convId.value));
	} catch {
		// private mode: the focus still holds for this visit
	}
}
connectorFocus.value = loadConnectorFocus(convId.value);
// Fresh lists each time the menu opens, so a skill or app added a moment ago shows.
async function onPlusMenuOpen() {
	try {
		plusSkills.value = (await api.listCustomSkills()) || [];
	} catch {
		plusSkills.value = [];
	}
	try {
		const res = await api.listConnectors();
		// Usable right now: enabled, and signed in when it is an OAuth app (as the desktop).
		plusConnectors.value = [...(res?.shared || []), ...(res?.mine || [])].filter(
			(r) => r.enabled && (r.auth_method !== "OAuth" || r.oauth_connected)
		);
	} catch {
		plusConnectors.value = [];
	}
}
// What the "+" menu adds to this send's context (the server allow-lists both keys).
function plusSendContext() {
	const ctx = {};
	if (groundWiki.value) ctx.ground_wiki = 1;
	if (connectorFocus.value)
		ctx.focus_connector = { key: connectorFocus.value.key, label: connectorFocus.value.label };
	return Object.keys(ctx).length ? ctx : null;
}
const selectionActions = computed(() => [
	{ key: "reply", label: "Reply" },
	...(reader.supported ? [{ key: "read", label: "Listen" }] : []),
]);
onUnmounted(() => reader.stop());
// An action card is a live offer, not history: only the newest assistant turn
// may still be applied. Scrolling back to last week's proposal and tapping
// Create would write a record the user has long since moved on from.
const dismissedActions = ref(new Set());
// Drafts the server turned into a gated confirmation card: key -> the note.
const parkedActions = ref(new Map());

const localRequests = computed(() =>
	recoveryState.requests.filter(
		(r) => r.conversation === convId.value || (!convId.value && r.needsAdoption)
	)
);
const sending = computed(
	() =>
		!!live.value ||
		!!queuedTurn.value ||
		!!recoveryState.starting[convId.value] ||
		sendBusy.value ||
		localRequests.value.some((r) => r.state === "sending")
);
const queuedTurn = computed(() => recoveryState.queued[convId.value]);
// Server draft cards (the tool path): busy kind and error line are kept BY TOKEN here, not on the
// items, because loadPending replaces the item objects on every read. `draftModel` is what the
// pending block draws for them: each card's ctx, the stack's typed hint line, the one-card flag.
const draftUi = makeDraftUi(reactive);
// How many draft-card decisions are settling (the card has left the list, the chat is being read).
const decisionsSettling = ref(0);
// The receipt lines of decided draft cards (draftReceiptLines.js): drawn only for a row the server
// stamped as one; every other tool row draws nothing. Submit's busy state and note are kept by
// record, outside the rows, because every reload replaces them.
const receiptUi = makeReceiptUi(reactive);
const stepsHidden = computed(() => hiddenSteps(messages.value, receiptUi.goneKeys()));
// The edit sheet of a draft card (lib/draftSheetHost.js): its state, and the shared doors that open,
// save and discard. It reads the pending list as drawn and reloads the chat and the list itself
// after a Save (a final draft starts no agent turn). Created here, in setup, because it owns a link
// search that belongs to this component.
const sheetHistory = makeSheetHistory(router);
const draftSheet = makeDraftSheet({
	// one history entry while a sheet is open, so Back always reaches the guard below
	history: sheetHistory,
	ui: draftUi,
	api,
	items: () => orderedPending.value,
	conversation: () => convId.value,
	generation: () => viewGeneration,
	isCurrent: (cid, generation) => isCurrent(cid, generation),
	streaming: () => sending.value,
	agent: () => agentName,
	removePending: (token) => {
		pending.value = pending.value.filter((p) => p.token !== token);
		settledTokens.value = withExcluded(settledTokens.value, [token]);
	},
	loadChat: () => load(),
	loadChatQuietly: () => loadQuietly(),
	loadPending: (source, opts) => loadPending(source, opts),
	refreshChats: () => store.loadConversations(),
	showQueued: (q) => showQueuedContinuation(convId.value, q),
	say: (text) => {
		errorBanner.value = text;
	},
	receiptShown: (token) =>
		messages.value.some(
			(m) => m.role === "tool" && m.tool_call_id === token && !!m.action_outcome
		),
	create: (pa) => decideDraft("create", pa),
	discard: (pa) => decideDraft("cancel", pa),
});
// The phone's back button: while a sheet is open it closes the sheet (or asks about unsaved edits)
// and the chat stays. A change from one chat to another (/c/A to /c/B) is a route UPDATE, not a
// leave, and would otherwise reset the sheet with its edits.
onBeforeRouteLeave((to, from) => draftSheet.guardLeave(to, from));
onBeforeRouteUpdate((to, from) => draftSheet.guardLeave(to, from));
const draftModel = computed(() =>
	phoneDraftModel({
		items: orderedPending.value,
		streaming: sending.value,
		stackHint: typedApprovalHint.value,
		ui: draftUi,
		editingToken: draftSheet.editingToken.value,
		buildingToken: draftSheet.building.value,
		// The thread arrives before the pending list: its row already says a draft card is pending.
		// And while a decision on one settles (the card has left the list, the chat is being read
		// again) no typed draft card may flash between the two.
		holdsDraftRow:
			rowsHoldPendingDraft(olderPending.value, messages.value) ||
			decisionsSettling.value > 0,
	})
);
// A card that left the list takes its error line with it.
watch(
	() => orderedPending.value.map((p) => p.token).join("\n"),
	() => draftUi.prune(orderedPending.value.map((p) => p.token))
);
const savedDrafts = computed(() =>
	recoveryState.parkedDrafts.filter((d) => d.conversation === convId.value)
);
const hasDraft = (draft) => !!(draft?.text || draft?.attachments?.length);
function useSavedDraft(draft) {
	const current = {
		text: input.value,
		attachments: attachments.value,
		...(!convId.value ? { picks: { ...recoveryState.newChatPicks } } : {}),
	};
	input.value = draft.text;
	attachments.value = draft.attachments;
	if (!convId.value && draft.picks) recoveryState.newChatPicks = { ...draft.picks };
	if (hasDraft(current)) Object.assign(draft, current);
	else recoveryState.parkedDrafts.splice(recoveryState.parkedDrafts.indexOf(draft), 1);
	saveDraft();
}
// Bounded reads settle exactly once: late network results cannot mutate a new check.
const boundedRead = (promise) => boundedDelivery(promise, 15000);

let queueGeneration = 0;
let queueRead = null;
let queuePoll;
async function refreshQueue() {
	const cid = convId.value;
	const generation = viewGeneration;
	const epoch = queueGeneration;
	if (!cid || queueRead?.cid === cid) return;
	const ticket = { cid };
	queueRead = ticket;
	const q = recoveryState.queued[cid];
	const starting = recoveryState.starting[cid];
	const current = () => isCurrent(cid, generation) && epoch === queueGeneration;
	try {
		const result = await boundedRead(
			q || starting ? api.queuePosition(q?.run_id || starting) : api.activeQueuedTurn(cid)
		);
		if (!current()) return;
		if (q) {
			if (!result?.ok) throw new Error("Status unavailable");
			if (["queued", "preparing", "ready"].includes(result.state)) {
				Object.assign(q, { state: result.state, position: result.position, note: "" });
			} else if (
				[
					"dispatching",
					"streaming",
					"terminal_observed",
					"finalizing",
					"recovering",
					"done",
					"errored",
					"cancelled",
				].includes(result.state)
			) {
				recoveryState.observedRuns[q.run_id] = true;
				delete recoveryState.queued[cid];
				load();
			} else throw new Error("Unknown turn state");
		} else if (starting) {
			if (!result?.ok) return; // Legacy turns may have no admission row.
			if (["done", "errored", "cancelled"].includes(result.state)) {
				recoveryState.observedRuns[starting] = true;
				delete recoveryState.starting[cid];
				load();
			} else if (["queued", "preparing", "ready"].includes(result.state)) {
				delete recoveryState.starting[cid];
				recoveryState.queued[cid] = {
					run_id: starting,
					state: result.state,
					position: result.position,
				};
			}
		} else if (
			result?.ok &&
			result.active &&
			!recoveryState.observedRuns[result.active.run_id]
		) {
			recoveryState.queued[cid] = result.active;
		}
	} catch {
		if (current() && q)
			q.note = "Could not refresh status. Your request is still accepted. Check again.";
	} finally {
		if (queueRead === ticket) queueRead = null;
	}
}
async function cancelWaiting() {
	const cid = convId.value;
	const generation = viewGeneration;
	const q = queuedTurn.value;
	if (!q || q.cancelling) return;
	q.cancelling = true;
	try {
		const result = await boundedRead(api.cancelQueuedTurn(q.run_id));
		if (!isCurrent(cid, generation) || recoveryState.queued[cid] !== q) return;
		if (result?.ok) {
			queueGeneration++;
			recoveryState.observedRuns[q.run_id] = true;
			delete recoveryState.queued[cid];
			if (cid === convId.value) load();
		} else q.note = "This request may have started. Check its status before trying again.";
	} catch {
		if (!isCurrent(cid, generation)) return;
		q.note = "Cancellation is not confirmed. Check status before trying again.";
	} finally {
		if (isCurrent(cid, generation) && recoveryState.queued[cid] === q) q.cancelling = false;
	}
}
let viewActive = true;
let viewGeneration = 0;
let loadGeneration = 0;
const isCurrent = (cid, generation) =>
	viewActive && isViewCurrent(generation, cid, viewGeneration, convId.value);

function saveDraft() {
	recoveryState.drafts[convId.value] = {
		text: input.value,
		attachments: attachments.value,
		...(!convId.value ? { picks: { ...recoveryState.newChatPicks } } : {}),
	};
}
function restoreDraft() {
	const draft = recoveryState.drafts[convId.value];
	input.value = draft?.text || "";
	attachments.value = draft?.attachments || [];
	if (!convId.value && hasDraft(draft) && draft?.picks)
		recoveryState.newChatPicks = { ...draft.picks };
}
restoreDraft();
const title = computed(
	() =>
		conversation.value?.title ||
		store.conversations.find((c) => c.name === convId.value)?.title ||
		"New chat"
);
const model = computed(
	() => conversation.value?.model_override || settings.value?.llm_model || ""
);
const micEnabled = computed(() => !!settings.value?.stt_enabled);

// Everything the agent's raw text carries, unpacked once per message. Done here
// rather than in the template: the template would re-run it on every render, and
// markdown + JSON parsing per message per frame is exactly how a chat thread
// starts dropping frames as it grows.
const view = (m) => {
	const content = m.content || "";
	const html = renderMarkdown(stripAgentBlocks(content));
	const cards = parseCards(content);
	const charts = parseCharts(content);
	const action = parseAction(content);
	const actionBad = !m.streaming && actionBlockState(content) === "bad";
	return {
		html,
		cards,
		charts,
		// Mermaid diagrams and page hand-offs can't be drawn or followed here; each
		// gets its own chip to the web chat.
		chips: messageChips(content),
		action,
		actionBad,
		skills: parseSkillsUsed(content),
		took: spanBetween(m.creation, m.modified),
		// A turn can end with nothing to show: the runtime aborts a stalled model
		// call and writes an empty assistant row. With no prose, no cards, no
		// canvas and no error text, the thread would render a blank gap and the
		// user would be left wondering whether anything happened at all.
		// A stop is not a failure: excluded here so a stopped-before-stream turn
		// (content == "") never lands in the "Jarvis didn't return a reply" error
		// branch, telling the user it failed when they are the one who stopped it.
		// The marker itself renders from a SIBLING gated on `stopped`, outside
		// this chain - the exclusion alone would leave a blank gap.
		empty:
			!html &&
			!cards &&
			!charts.length &&
			!action &&
			!m.error &&
			!(m.canvas || []).length &&
			!m.stopped &&
			// A reply still being written (or parked for recovery) is not an empty one.
			!m.streaming,
	};
};

// Mirrors ChatView.vue's (desktop) errorInfo(): a live run:error's code, when
// this session saw it, always wins over reclassifying the persisted string
// (errorMeta above). Called once per assistant item from `items` below (as
// `err`), never from the template, for the same reason view() is precomputed.
function errorNote(m) {
	return turnErrorInfo(m.error, errorMeta.value[m.name] || "", {
		provider: m.provider,
		// An admin is told the fix; a member, who can do it for them.
		admin: !!globalThis.window?.is_jarvis_admin,
		brand: agentName,
		failedAtMs: settledFailureMs(m.modified || m.creation),
	});
}

// Send again: offered on a reply a gateway restart cut off, and only on the newest reply (an
// older one would re-run a question the chat has already moved past). Re-runs the same user
// message server-side, as the desktop chat's Retry does.
const newestAssistantKey = computed(() => newestKeyOf(items.value));
const canSendAgain = (it) => canSendAgainItem(it, newestAssistantKey.value);
async function sendAgain(m) {
	const cid = convId.value;
	const generation = viewGeneration;
	if (!m?.name) return;
	if (
		sendAgainBlocked({
			retrying: retryingId.value,
			sending: sending.value,
			holdActive: holdActive.value,
		})
	)
		return;
	retryingId.value = m.name;
	errorBanner.value = "";
	try {
		const res = await api.retryMessage(m.name);
		if (!isCurrent(cid, generation)) return;
		const out = sendAgainOutcome(res, agentName, recoveryState.observedRuns);
		if (out.kind === "refused") {
			if (out.maintenance) {
				// Same as a refused send: raise the hold banner and let it heal itself.
				raiseHold(res?.message);
				recheckMaintenance();
			} else errorBanner.value = out.message;
			return;
		}
		if (out.kind === "queued") {
			queueGeneration++;
			recoveryState.queued[cid] = {
				run_id: out.runId,
				state: "queued",
				position: out.position,
			};
		} else if (out.kind === "started") recoveryState.starting[cid] = out.runId;
		await load(true);
	} catch (e) {
		if (isCurrent(cid, generation))
			errorBanner.value = failureCopy(
				e,
				"The resend was not confirmed. Check this chat for your message, then tap Send again if it is missing."
			);
	} finally {
		if (retryingId.value === m.name) retryingId.value = "";
	}
}

// Report error: only where Aerele support is the one who can fix the failure, and only for a
// user who can raise a ticket (page boot flags set by jarvis/www/jarvis_mobile.py).
const supportOn = !!(window.support_available && window.has_support_access);
const reportingFor = ref("");
function canReport(err) {
	return showReportError(err, supportOn);
}
async function reportError(m, err) {
	if (reportingFor.value || !canReport(err)) return;
	reportingFor.value = m.name;
	try {
		const opened = await openErrorReport({
			info: err,
			conversation: convId.value,
			message: m.name,
			at: m.modified || m.creation,
			fetchDetails: api.getErrorReportDetails,
			openTab: (url, target) => window.open(url, target),
			navigate: (url) => window.location.assign(url),
		});
		if (!opened)
			errorBanner.value =
				"This reply has no error details to send. Open Support and describe the problem yourself.";
	} catch {
		errorBanner.value =
			"Support page did not open and the browser gave no reason. Reload the page, then try again.";
	} finally {
		reportingFor.value = "";
	}
}

// ── thread assembly ─────────────────────────────────────────────────────────
// Tool rows BELONG to the assistant turn that ran them. The worker creates the
// assistant placeholder first and appends each tool row after it, so in `seq`
// order the tools trail the answer — render them literally and the thread reads
// backwards ("16" … then "Ran 1 step"). Attach them to the assistant message
// instead (the same rule the desktop SPA's activityByAssistant uses) and show
// the card above the prose: it worked, then it answered.
//
// Each turn therefore renders as ONE card, not one bubble per call — a wall of
// "get_list → completed" is not an answer.
const items = computed(() => {
	const out = [];
	let current = null; // the assistant item tool rows attach to
	for (const m of messages.value) {
		// The streaming row renders from `live`, not from its (empty) stored copy.
		if (
			live.value &&
			(m.name === live.value.messageId || (m.role === "assistant" && m.streaming))
		)
			continue;

		if (m.role === "user") {
			current = null;
			out.push({ type: "user", key: m.name, msg: m });
		} else if (m.role === "tool") {
			// A tool row with no assistant turn to hang off (a recovered or
			// truncated thread) still has to appear — never silently drop it.
			if (!current) {
				current = { type: "assistant", key: m.name, msg: null, view: null, tools: [] };
				out.push(current);
			}
			current.tools.push(m);
		} else {
			current = {
				type: "assistant",
				key: m.name,
				msg: m,
				view: view(m),
				err: m.error ? errorNote(m) : null,
				tools: [],
			};
			out.push(current);
		}
	}
	return out;
});

// The draft receipt lines of each item, by item key: computed once per change, not per render.
const receiptsByItem = computed(() => {
	const out = {};
	for (const it of items.value)
		if (it.tools?.length)
			out[it.key] = receiptLines(it.tools, { hiddenSteps: stepsHidden.value });
	return out;
});

// Report receipts bound to their answer by tool_call_ids, never by position.
const reportToolsByTurn = computed(() => reportToolsByAssistant(messages.value));

// The card at the tail (draftAnchor.js): the last message's own action block when it has
// one that is not a draft (`own`), else the newest unsaved draft (liveDraft.js), drawn
// under the LAST assistant message so it is always at the bottom. While a reply streams
// the tail is about to change, so the card is hidden until the turn settles.
// A parked draft card is the one card: no typed draft is live while one is pending.
const rawAnchor = computed(() =>
	draftAnchor(messages.value, items.value, { parkedDraft: draftModel.value.parked })
);
const anchor = computed(() => (live.value ? null : rawAnchor.value));

// True for the item that carries the tail's card (or its error view), unless it was
// dismissed. A draft's own message is only the anchor when it is the last one.
function showsDraftCard(it) {
	const a = anchor.value;
	return !!(
		a &&
		(a.action || a.bad) &&
		it.key === a.anchorKey &&
		!dismissedActions.value.has(a.draftKey)
	);
}

// A broken block that is the live draft shows the error card wherever it is drawn,
// so its own message must not also say "didn't return a reply".
function carriesLiveBrokenDraft(it) {
	const a = rawAnchor.value;
	return !!(a && a.bad && a.draftKey === it.key && !dismissedActions.value.has(a.draftKey));
}

// Cancel: record it on the server so it stays gone on reload and on the web app. A
// second tap while the call is in flight is ignored. If the call fails, or the card
// would still show after it (the server answered `already`, or the reload failed: load()
// keeps the old rows), hide the card for this session only.
let dismissing = false;
async function onDraftDismissed() {
	const a = anchor.value;
	if (!a || a.own || dismissing) return;
	const cid = convId.value;
	dismissing = true;
	try {
		await api.dismissDraft(cid, a.draftKey);
		await load();
		if (convId.value === cid && rawAnchor.value?.draftKey === a.draftKey)
			dismissedActions.value.add(a.draftKey);
	} catch (e) {
		console.error("Jarvis PWA: could not record the cancel", e);
		dismissedActions.value.add(a.draftKey);
	} finally {
		dismissing = false;
	}
}

// The write leaves a receipt in the conversation (a closed failure, the assistant's
// explanation), so reload rather than guess.
function onActionApplied() {
	load();
	store.loadConversations();
}

// ── scrolling ───────────────────────────────────────────────────────────────
function atBottom() {
	const el = scroller.value;
	if (!el) return true;
	return el.scrollHeight - el.scrollTop - el.clientHeight < 120;
}
// Whether new content should keep the view pinned to the newest text. Sending a
// message drops this (see send): the reply then grows DOWNWARD from where the
// turn landed instead of sliding its own opening up past the top of the viewport
// on every streamed chunk — the "large paragraph slides upward" bug. A real
// scroll back to the bottom resumes following; a fresh load restores it.
const follow = ref(true);
function onScroll() {
	follow.value = atBottom();
	if (scroller.value && scroller.value.scrollTop < 200) loadOlder({ auto: true });
}
// Follow the newest text only while `follow` holds (parked at the bottom) AND no
// reply is streaming (`live`): chasing the bottom mid-stream drags the line you
// are reading up and off the top, so a long reply never settles enough to read.
// While streaming the reply grows downward and you scroll at your own pace; a
// forced scroll (open / send / stop) always lands, and once the turn ends normal
// follow resumes so late content still keeps a bottom-parked reader pinned.
async function scrollToBottom(force = false, stillCurrent = () => true) {
	const stick = force || (follow.value && !live.value);
	await nextTick();
	if (stillCurrent() && stick && scroller.value)
		scroller.value.scrollTop = scroller.value.scrollHeight;
}

// ── loading ─────────────────────────────────────────────────────────────────
// What a read of the newest page does to the rows on screen (shared by load() and the quiet read).
function takeThreadPage(d, refresh) {
	conversation.value = d?.conversation || null;
	const page = mergeNewestPage(messages.value, historyPaging.value, d, refresh);
	messages.value = page.messages;
	historyPaging.value = page.paging;
	olderPending.value = d?.older_pending || [];
	observePassiveSafetyUpdates([...page.messages, ...olderPending.value]);
	return page;
}
// A read of the newest page that changes nothing the person sees except the rows themselves: it does
// not follow the thread to the bottom, scroll, show the loading state, write or clear the banner,
// or run send recovery, and a failed read is silent. The edit sheet's poll uses it, once, when the
// card being edited has left the server's pending list (its thread row may still say pending until
// the thread is read again). A loud load() that started meanwhile wins.
// Resolves to true when the page was taken, false when the read failed or was overtaken (a loud load,
// a chat switch): the sheet's poll counts only a read that landed.
async function loadQuietly() {
	const cid = convId.value;
	const generation = viewGeneration;
	const started = loadGeneration;
	if (!cid) return false;
	try {
		const refresh = refreshNames(messages.value);
		const after = heldNewestSeq(messages.value, historyPaging.value);
		const d = await api.getConversation(cid, { refresh, after });
		if (!isCurrent(cid, generation) || loadGeneration !== started) return false;
		takeThreadPage(d, refresh);
		return true;
	} catch {
		/* the next poll tick asks again */
		return false;
	}
}
async function load(force = false, staleRetry = true) {
	const cid = convId.value;
	const generation = viewGeneration;
	const ticket = ++loadGeneration;
	if (!cid) return;
	const current = () => isCurrent(cid, generation) && ticket === loadGeneration;
	// A fresh open / refresh follows the newest content again (streaming replies
	// arrive via socket events, never load(), so this never re-pins mid-reply).
	follow.value = true;
	loading.value = true;
	try {
		// Only the newest page is re-read; older rows on screen stay (#715 F13). `after`
		// lets the page reach back to the newest row held so the older pages join it.
		const refresh = refreshNames(messages.value);
		const after = heldNewestSeq(messages.value, historyPaging.value);
		if (!messages.value.length) olderArmed = false; // an open, not a resync
		const d = await api.getConversation(cid, { refresh, after });
		if (!current()) return;
		const page = takeThreadPage(d, refresh);
		sendRecovery.reconcile(cid, messages.value);
		const row = store.conversations.find((c) => c.name === convId.value);
		if (row) starred.value = !!row.starred;
		// A reply still streaming when we (re)opened the chat: restore the busy
		// state from the durable flag rather than assuming the turn is over.
		const last = messages.value[messages.value.length - 1];
		// A reply parked for recovery shows the note and leaves the composer open; its
		// answer arrives later through the recovery path (run_id "recovered").
		recovering.value = recoveringOnReload(messages.value);
		if (last?.role === "assistant" && last.streaming && !last.recovering && !live.value) {
			live.value = {
				runId: last.run_id || recoveryState.starting[cid] || "",
				messageId: last.name,
				text: last.content || "",
				tools: [],
			};
		}
		// Legacy turns have no admission row. On return to this chat, the
		// assistant row is the evidence that the accepted turn started or ended.
		// Streaming stays busy through `live`; a finished reply needs no Stop.
		if (last?.role === "assistant" && recoveryState.starting[cid]) {
			recoveryState.observedRuns[recoveryState.starting[cid]] = true;
			delete recoveryState.starting[cid];
			// A status read started before this transcript must not restore a queue.
			queueGeneration++;
		}
		await scrollToBottom(force, current);
		if (!current()) return;
		// An older page loaded while this read was in flight brought pending cards it
		// did not ask about: refresh once more so none stays confirmable once resolved.
		if (page.stale.length && staleRetry) load(false, false);
	} catch (e) {
		console.error("Jarvis PWA: failed to load conversation", e);
		if (current())
			errorBanner.value = failureCopy(
				e,
				"This chat would not open. Your messages are still saved. Check your internet connection, then reopen it."
			);
	} finally {
		if (current()) {
			loading.value = false;
			armOlderNextFrame(current);
		}
	}
}

// The page above the oldest loaded row, put in place with the rows the reader was
// looking at held still (their distance from the bottom does not change). A failed
// fetch pauses the scroll trigger for a while (the button still works), so scrolling
// at the top of a chat that cannot load does not repeat the request and its banner.
let olderFailedAt = 0;
const OLDER_RETRY_PAUSE_MS = 10000;
// The scroll trigger waits for an open to land on the newest message, and for a
// prepend's hold to be applied: the scrollTop of those in-between frames is not
// the reader's.
let olderArmed = false;

function armOlderNextFrame(stillCurrent = () => true) {
	requestAnimationFrame(() => {
		if (stillCurrent()) olderArmed = true;
	});
}
async function loadOlder({ auto = false } = {}) {
	const cid = convId.value;
	const generation = viewGeneration;
	const paging = historyPaging.value;
	if (!cid || !paging.hasMore || loadingOlder.value) return;
	if (auto && (!olderArmed || Date.now() - olderFailedAt < OLDER_RETRY_PAUSE_MS)) return;
	loadingOlder.value = true;
	try {
		const d = await api.getConversation(cid, { before: paging.before });
		if (!isCurrent(cid, generation) || historyPaging.value.before !== paging.before) return;
		const el = scroller.value;
		const fromBottom = el ? el.scrollHeight - el.scrollTop : null;
		olderArmed = false;
		const page = prependOlderPage(messages.value, historyPaging.value, d);
		messages.value = page.messages;
		historyPaging.value = page.paging;
		observePassiveSafetyUpdates(page.messages);
		await nextTick();
		if (!isCurrent(cid, generation)) return;
		const hold = () => {
			if (scroller.value && fromBottom !== null)
				scroller.value.scrollTop = scroller.value.scrollHeight - fromBottom;
		};
		hold();
		requestAnimationFrame(() => {
			if (isCurrent(cid, generation)) hold();
		}); // again once late layout (charts, images) lands
		armOlderNextFrame(() => isCurrent(cid, generation));
	} catch (e) {
		console.error("Jarvis PWA: failed to load earlier messages", e);
		if (isCurrent(cid, generation)) {
			olderFailedAt = Date.now();
			errorBanner.value =
				"Couldn't load earlier messages. Tap Load earlier messages to try again.";
		}
	} finally {
		if (isCurrent(cid, generation)) loadingOlder.value = false;
	}
}

// Parked writes survive a reload: re-ask rather than leaving an approval the user
// can never reach. PR-1 reliability: the durable pending action-rows
// (get_conversation) are the PRIMARY source - a reload shows a confirmable card even
// if the best-effort action:pending push was missed. list_pending (Redis) is the
// backstop. Merge rows-first, dedup by token, REPLACE so a confirmed/expired card
// (no longer a pending row and gone from Redis) drops.
// Layered re-check (phase 1): the on-demand control's handler (the header-menu entry —
// the PWA has no jump affordance to ride). loadPending merges durable rows (primary) +
// the Redis backstop, so a manual pull surfaces a parked card the auto-heal missed. The
// card appearing is the feedback.
async function recheckPending() {
	// "menu" tags this as the human-driven on-demand control so the server can
	// attribute how often it surfaces a card the silent auto-heal missed.
	await loadPending("menu");
}

// Reads the server's pending list and merges it with the thread's rows. Returns the set of tokens the
// server listed, or null when that read did not answer cleanly (a blip: the screen is kept).
// `quiet`: no transcript reload when a clean read drops a card (the edit sheet's poll reads the
// thread itself, once, when its card is missing).
async function loadPending(source, { quiet = false } = {}) {
	const cid = convId.value;
	const generation = viewGeneration;
	if (!cid) return;
	const fromRows = pendingActionsFromRows(
		[...olderPending.value, ...(messages.value || [])],
		cid
	);
	let fromBackstop = null; // null = backstop read failed/unavailable (a transient blip)
	try {
		const r = await api.listPendingConfirmations(cid, source);
		// Only a CLEAN ok:true result is authoritative. ok:false (a store blip) or a
		// missing/malformed body leaves fromBackstop null so we KEEP the on-screen queue
		// rather than wipe a live-only card (the fail-closed hole the SPA guards). This
		// helper is also the open-seed path, so durable rows below always apply.
		if (r?.ok && Array.isArray(r?.data?.pending))
			fromBackstop = r.data.pending.filter(
				(p) => p?.conversation === cid && p.pending_card_safe === true
			);
	} catch {
		/* leave null: durable rows still apply, live cards kept */
	}
	// A resync in flight across a conversation switch must not write the previous
	// conversation's cards onto the new one (freshness guard, mirrors the SPA).
	if (!isCurrent(cid, generation)) return;
	// On a blip keep the current cards; on a clean read the server list is authoritative
	// for this conversation (resolved cards drop). Durable rows always apply. Either
	// fresh source is excluded from re-adding a token whose Confirm/Discard RPC is
	// still in flight (P0c in-flight suppression) - see mergePendingSources. Only one
	// DecisionSheet is ever open, so at most one token is ever in flight.
	const base = fromBackstop === null ? pending.value : [];
	const inflight = withExcluded(
		settledTokens.value,
		inflightToken.value ? [inflightToken.value] : []
	);
	// A draft card whose Create or Cancel is in flight stays, whatever this read says.
	const next = keepBusyItems(
		mergePendingSources(base, [fromRows, fromBackstop || []], inflight),
		pending.value,
		draftUi.busyTokens()
	);
	const removedByCleanResync =
		fromBackstop !== null &&
		pending.value.some(
			(card) =>
				card?.conversation === cid &&
				!next.some((candidate) => candidate?.token === card.token) &&
				!inflight.has(card.token)
		);
	pending.value = next;
	// A clean resync can be the first evidence of a passive close. Reload the
	// transcript once so its terminal safety receipt gets the Done-only notice.
	if (removedByCleanResync && !quiet) load();
	return fromBackstop === null ? null : new Set(fromBackstop.map((p) => p.token));
}

// Auto-heal (layered design, phase 1): recover a card the live push dropped with NO user
// action. Both triggers are card-agnostic (never gated on a known pending card) and route
// through loadPending, inheriting its rows-first / failed-backstop-keeps-queue merge.
//   (a) a run-scoped, self-stopping poll: while a turn is in flight, reconcile every
//       PENDING_POLL_MS, then a couple of trailing reconciles after it settles (the
//       terminal frame can be the dropped one), then stop. Mirrors the desktop SPA.
//   (b) window focus + tab-visibility: a card minted while the app was backgrounded
//       surfaces on return. Debounced so focus + visibility co-firing is one resync.
const PENDING_POLL_MS = 2500;
const PENDING_POLL_TRAILING = 2;
let _pendingPoll = null;
let _pendingPollIdle = 0;
function startPendingPoll() {
	if (_pendingPoll) {
		_pendingPollIdle = 0;
		return;
	}
	_pendingPollIdle = 0;
	_pendingPoll = setInterval(() => {
		if (!convId.value) {
			stopPendingPoll();
			return;
		}
		loadPending("auto");
		if (live.value) _pendingPollIdle = 0;
		else if (++_pendingPollIdle > PENDING_POLL_TRAILING) stopPendingPoll();
	}, PENDING_POLL_MS);
}
function stopPendingPoll() {
	if (_pendingPoll) clearInterval(_pendingPoll);
	_pendingPoll = null;
	_pendingPollIdle = 0;
}
let _lastWake = 0;
function wakePending() {
	if (!convId.value) return;
	const now = Date.now();
	if (now - _lastWake < 2000) return; // focus + visibility often co-fire
	_lastWake = now;
	refreshQueue();
	loadPending("auto");
}
function onVisible() {
	if (document.visibilityState === "visible") wakePending();
}

// ── sending ─────────────────────────────────────────────────────────────────
// Suggested replies (jarvis.chat.suggest_replies, after Frappe Flow): the user's likely
// next messages, stored on the reply and pushed over realtime (message:replies). Shown
// under the LAST reply only, and not while a reply streams, a message is on its way, a
// confirmation waits or a draft card is up (each is already the next step).
function suggestionsFor(it) {
	if (!suggestRepliesOn.value || !it?.msg || live.value || sending.value || pending.value.length)
		return null;
	const a = anchor.value;
	if (a && (a.action || a.bad)) return null;
	const last = items.value[items.value.length - 1];
	if (!last || last.key !== it.key || last.type !== "assistant") return null;
	const s = it.msg.suggested_replies;
	return s && Array.isArray(s.replies) && s.replies.length ? s : null;
}
// A tap ticks one (never sends) and locks the composer until it is sent or unticked
// (SuggestedReplies emits "" then, or when it goes away). Send sends it through the same
// recoverable path as a typed message, leaving the composer's text and Reply quote alone.
const chosenSuggestion = ref("");
async function sendSuggestion(text) {
	const cid = convId.value;
	const generation = viewGeneration;
	if (!cid || !text || holdActive.value || sending.value) return;
	errorBanner.value = "";
	let request;
	try {
		request = sendRecovery.stage(
			cid,
			text,
			[],
			orderedPending.value.map((p) => p.token)
		);
	} catch {
		errorBanner.value =
			"The app failed before the message left this device. Send it again, or reload the page.";
		return;
	}
	const completion = dispatchRequest(request);
	await scrollToBottom(true, () => isCurrent(cid, generation));
	if (isCurrent(cid, generation)) follow.value = false;
	await completion;
}

async function send() {
	const cid = convId.value;
	const generation = viewGeneration;
	const text = input.value.trim();
	const ready = attachments.value.filter((a) => a.file_url);
	if (holdActive.value || attachments.value.some((a) => a.uploading || !a.file_url)) return;

	// Preserve the existing typed-card rescue; do not clear a newer draft after
	// its asynchronous lookup or continue sending into a different conversation.
	if (cid && !ready.length && isShowCardRequest(text)) {
		const before = pending.value.length;
		await loadPending("typed");
		if (!isCurrent(cid, generation)) return;
		if (pending.value.length > before) {
			if (input.value.trim() === text) {
				input.value = "";
				composer.value?.reset();
			}
			return;
		}
		if (input.value.trim() !== text || attachments.value.length) return;
		// Nothing new to show: the words go to the agent, also while a draft card waits at
		// the tail. This view has no notice to say a message was held back, so it never
		// holds one: the send below scrolls to the bottom, where the new message lands just
		// under that card.
	}
	if ((!text && !ready.length && !armedSkill.value) || sending.value) return;
	errorBanner.value = "";
	// A skill picked in the "+" menu rides in front as its "/skill_name" token.
	const body = armedSkill.value ? withSkillToken(input.value, armedSkill.value) : input.value;
	let request;
	try {
		request = sendRecovery.stage(
			cid,
			// aerele/jarvis#2191: a Reply's quote rides in front of the typed question.
			text && replyQuote.value ? quoteMarkdown(replyQuote.value) + body : body,
			ready,
			orderedPending.value.map((p) => p.token),
			plusSendContext()
		);
	} catch {
		errorBanner.value =
			"The app failed before the message left this device. Your draft is kept. Send it again, or reload the page.";
		return;
	}
	if (!cid) Object.assign(request, recoveryState.newChatPicks);
	input.value = "";
	replyQuote.value = "";
	armedSkill.value = "";
	groundWiki.value = false;
	composer.value?.reset();
	// The preserved request uses durable file URLs; release only local thumbnails.
	attachments.value.forEach((a) => a.preview && URL.revokeObjectURL(a.preview));
	attachments.value = [];
	saveDraft();
	// Capture/send before awaiting scroll; routing never changes the payload.
	const completion = dispatchRequest(request);
	await scrollToBottom(true, () => isCurrent(cid, generation));
	if (isCurrent(cid, generation)) follow.value = false;
	await completion;
}

async function dispatchRequest(request, historical = false) {
	const attempt = request.id;
	const operation = sendRecovery.begin(request);
	// The browser can keep a stalled POST pending indefinitely. A UI deadline
	// makes its preserved request checkable; it does not cancel server work.
	const deadline = setTimeout(() => {
		if (
			request.id === attempt &&
			request.operation === operation &&
			request.state === "sending"
		)
			sendRecovery.settle(request, null, operation);
	}, 30000);
	try {
		const outcome = await api.sendRecoverableMessage(request);
		if (request.id === attempt) {
			const fresh =
				!historical && request.operation === operation && request.state === "sending";
			sendRecovery.settle(request, outcome, operation);
			// Only a fresh send response can update global maintenance readiness.
			// A receipt read later describes the past, not current availability.
			if (fresh && ["accepted", "confirmed"].includes(request.state)) clearHold();
			else if (
				fresh &&
				request.state === "rejected" &&
				request.result?.reason === "maintenance"
			) {
				raiseHold(request.result.message);
				recheckMaintenance();
			}
		}
	} catch (error) {
		// A delivery check may have settled this attempt while its POST was
		// stalled. A late transport error must not undo that evidence.
		if (request.id === attempt && request.operation === operation) {
			sendRecovery.settle(request, null, operation);
			if (request.state === "uncertain") request.note = deliveryFailureCopy(error);
		}
	} finally {
		clearTimeout(deadline);
	}
}

async function retryRequest(request, sameId = false) {
	if (request.attachments.some((a) => a.uploading || !a.file_url)) {
		request.note = "Finish uploading or remove the failed attachment before retrying.";
		return;
	}
	if (request.conversation !== convId.value || (!sameId && (sending.value || holdActive.value)))
		return;
	try {
		if (!sendRecovery.retry(request, sameId)) return;
	} catch {
		errorBanner.value =
			"The app failed before the message left this device. It is kept. Retry it, or reload the page.";
		return;
	}
	await dispatchRequest(request, sameId);
}

async function checkRequest(request) {
	if (request.state !== "uncertain" || request.checking) return;
	const attempt = request.id;
	const operation = sendRecovery.begin(request);
	request.checking = true;
	request.note = "";
	try {
		const outcome = await boundedRead(api.checkDelivery(attempt));
		if (request.id !== attempt) return;
		sendRecovery.settle(request, outcome, operation);
		if (request.state === "uncertain")
			request.note =
				"Delivery is still not confirmed. No second message was sent. Check again later, or report the problem.";
	} catch (error) {
		if (
			request.id !== attempt ||
			request.operation !== operation ||
			request.state !== "uncertain"
		)
			return;
		request.note = deliveryFailureCopy(error);
	} finally {
		if (request.id === attempt && request.operation === operation) request.checking = false;
	}
}

function editRequest(request, text) {
	if (request.state === "rejected" && request.conversation === convId.value) request.text = text;
}

function editNewChatPicks(request) {
	if (request.state !== "rejected" || request.conversation) return;
	recoveryState.editingNewRequest = request.id;
	router.push("/c/new");
}
function openNewChatComposer() {
	const current = {
		...recoveryState.newChatPicks,
		text: input.value,
		attachments: attachments.value,
	};
	if (hasDraft(current)) {
		if (hasDraft(recoveryState.heroDraft))
			recoveryState.parkedDrafts.push({
				...recoveryState.heroDraft,
				picks: {
					model: recoveryState.heroDraft.model,
					thinking: recoveryState.heroDraft.thinking,
					autoMode: recoveryState.heroDraft.autoMode,
				},
				id: newSendRequestId(),
				conversation: "",
			});
		recoveryState.heroDraft = current;
	}
	recoveryState.editingNewRequest = null;
	input.value = "";
	attachments.value = [];
	saveDraft();
	router.push("/c/new");
}
function editAsNew(request) {
	if (request.state !== "uncertain" || request.conversation !== convId.value) return;
	const current = {
		text: input.value,
		attachments: attachments.value,
		...(!convId.value ? { picks: { ...recoveryState.newChatPicks } } : {}),
	};
	if (hasDraft(current))
		recoveryState.parkedDrafts.push({
			...current,
			id: newSendRequestId(),
			conversation: convId.value,
		});
	input.value = request.text;
	attachments.value = request.attachments.map((file, i) => ({
		...file,
		key: `${request.id}-${i}`,
	}));
	if (!request.conversation)
		recoveryState.newChatPicks = {
			model: request.model,
			thinking: request.thinking,
			autoMode: request.autoMode,
		};
	sendRecovery.remove(request);
	saveDraft();
	if (!request.conversation) openNewChatComposer();
	errorBanner.value = `Message may have already run. ${agentName} may have started your first request. Sending again could repeat its work. Check this chat for finished actions, and send only if nothing was done.`;
}
function downloadRecoveryBackup() {
	saveDraft();
	const payload = (draft) => ({
		text: draft.text,
		attachments: (draft.attachments || []).map((file) => ({
			name: file.name,
			file_url: file.file_url || null,
		})),
	});
	const backup = {
		warning:
			"Delivery status may have changed. Check the conversation before sending again. File links require access to the original Jarvis site. Unfinished uploads must be attached again.",
		requests: recoveryState.requests.map((r) => ({
			conversation: r.conversation,
			state: r.state,
			...payload(r),
		})),
		drafts: Object.fromEntries(
			Object.entries(recoveryState.drafts).map(([key, draft]) => [key, payload(draft)])
		),
		savedDrafts: recoveryState.parkedDrafts.map((draft) => ({
			conversation: draft.conversation,
			...payload(draft),
		})),
	};
	const url = URL.createObjectURL(
		new Blob([JSON.stringify(backup, null, 2)], { type: "application/json" })
	);
	const link = document.createElement("a");
	link.href = url;
	link.download = "jarvis-preserved-messages.json";
	document.body.appendChild(link);
	link.click();
	link.remove();
	setTimeout(() => URL.revokeObjectURL(url), 60000);
}
function reloadForUpdate() {
	window.location.reload();
}

// Outcome handling belongs to the currently mounted originating view. A request
// can finish while another chat (or no chat) is mounted; its state still survives.
watch(
	() => localRequests.value.map((r) => `${r.id}:${r.state}`).join("|"),
	async () => {
		const cid = convId.value;
		const generation = viewGeneration;
		for (const request of [...localRequests.value]) {
			if (!isCurrent(cid, generation)) return;
			const res = request.result;
			const discarded = discardedTokens(res);
			if (discarded.size) {
				pending.value = pending.value.filter((p) => !discarded.has(p.token));
				settledTokens.value = withExcluded(settledTokens.value, discarded);
			}
			if (request.state === "rejected") {
				// In-memory recovery cannot survive an automatic release reload.
				continue;
			}
			if (!["accepted", "confirmed"].includes(request.state)) continue;
			if (res.conversation_id && res.conversation_id !== cid) {
				if (cid) {
					saveDraft();
					request.conversation = res.conversation_id;
					for (const draft of recoveryState.parkedDrafts) {
						if (draft.conversation === cid) draft.conversation = res.conversation_id;
					}
					const source = recoveryState.drafts[cid];
					if (hasDraft(source)) {
						if (hasDraft(recoveryState.drafts[res.conversation_id])) {
							recoveryState.parkedDrafts.push({
								...source,
								id: request.id,
								conversation: res.conversation_id,
							});
						} else recoveryState.drafts[res.conversation_id] = source;
					}
					input.value = "";
					attachments.value = [];
					delete recoveryState.drafts[cid];
					router.replace(`/c/${res.conversation_id}`);
					store.loadConversations();
					return;
				}
				request.needsAdoption = false;
				request.conversation = res.conversation_id;
				// Keep any newly composed home draft on the home surface.
				if (input.value.trim() || attachments.value.length) {
					saveDraft();
					continue;
				}
				recoveryState.newChatPicks = {};
				delete recoveryState.drafts[cid];
				router.replace(`/c/${res.conversation_id}`);
				store.loadConversations();
				return;
			}
			if (request.state === "confirmed") {
				sendRecovery.remove(request);
				if (res.ok === false)
					errorBanner.value =
						"The confirmation went through, but one or more actions failed. Check the action receipts before you continue.";
			} else {
				if (
					res.queued &&
					!recoveryState.observedRuns[res.run_id] &&
					!recoveryState.queued[cid]
				) {
					queueGeneration++;
					recoveryState.queued[cid] = {
						run_id: res.run_id,
						state: "queued",
						position: res.queued_position,
					};
				}
				if (!res.queued && !recoveryState.observedRuns[res.run_id])
					recoveryState.starting[cid] = res.run_id;
				markCardsEarlier(pending.value, cid);
				olderCardsNote.value = !!res.older_cards_waiting;
			}
			await load(true);
			if (isCurrent(cid, generation)) await loadPending();
		}
	},
	{ immediate: true }
);

async function stop() {
	if (queuedTurn.value && !live.value) return cancelWaiting();
	const cid = convId.value;
	const generation = viewGeneration;
	const runId = live.value?.runId || recoveryState.starting[cid] || "";
	delete recoveryState.starting[cid];
	if (runId) recoveryState.observedRuns[runId] = true;
	// Ignore anything still arriving for this run: the backend may well finish
	// the turn anyway, and a reply the user stopped must not reappear.
	if (runId) ignoredRuns.value.add(runId);
	live.value = null;
	sendBusy.value = false;
	try {
		await api.stopRun(cid, runId);
	} catch {
		// Best-effort: the UI stop stands even if the turn finishes server-side.
	}
	if (isCurrent(cid, generation)) load();
}

// ── attachments ─────────────────────────────────────────────────────────────
async function attach(files) {
	errorBanner.value = "";
	const staged = files.map((f, i) => ({
		key: `att-${Date.now()}-${i}`,
		name: f.name,
		file: f,
		// Local thumbnail while it uploads — a picked photo should appear instantly.
		preview: f.type.startsWith("image/") ? URL.createObjectURL(f) : "",
		uploading: true,
	}));
	const target = attachments.value;
	target.push(...staged);
	const cid = convId.value;
	const generation = viewGeneration;

	await Promise.all(
		staged.map(async (a) => {
			try {
				const up = await api.uploadFile(a.file);
				// `target` belongs to the draft that started this upload. A route
				// switch replaces `attachments.value`, so completing this captured row
				// cannot paint another chat. Keep the draft live rather than returning
				// to A with an upload that stays stuck forever.
				const row = target.find((x) => x.key === a.key);
				if (row) {
					row.file_url = up.file_url;
					row.uploading = false;
				}
			} catch (e) {
				// Remove the failed captured draft row even off-view. Only the visible
				// banner is view-bound; a B chat must never receive A's error.
				const index = target.findIndex((x) => x.key === a.key);
				if (index !== -1) {
					if (target[index].preview) URL.revokeObjectURL(target[index].preview);
					target.splice(index, 1);
				}
				if (isCurrent(cid, generation)) errorBanner.value = uploadFailureCopy(e, a.name);
			}
		})
	);
}

function removeAttachment(key) {
	const row = attachments.value.find((a) => a.key === key);
	if (row?.preview) URL.revokeObjectURL(row.preview);
	attachments.value = attachments.value.filter((a) => a.key !== key);
}

// Preview a pending (not-yet-sent) attachment the user taps in the composer.
// Reuses the same bottom sheet as sent-message media; a synthesized canvas-like
// item lets previewKind route by the file_url extension. messageName is empty
// (no message exists yet) - only the html/svg CanvasFrame path needs one, and
// image/PDF (the common case) render straight from the session-authed file_url.
function onPreviewPending(a) {
	if (!a || !a.file_url) return;
	preview.value = {
		item: { file_url: a.file_url, title: a.name, name: a.file_url },
		messageName: "",
	};
}

function onTranscript(text) {
	input.value = input.value ? `${input.value} ${text}` : text;
}

// ── conversation menu ───────────────────────────────────────────────────────
async function toggleStar() {
	const generation = viewGeneration;
	const cid = convId.value;
	const next = !starred.value;
	starred.value = next;
	try {
		await api.setStar(cid, next);
		if (!isCurrent(cid, generation)) return;
		store.loadConversations();
	} catch {
		if (!isCurrent(cid, generation)) return;
		starred.value = !next;
	}
}

// Enter that confirms an IME candidate must not save a half-typed title.
function onRenameEnter(e) {
	if (isImeKey(e)) return;
	saveRename();
}

async function saveRename() {
	const generation = viewGeneration;
	const cid = convId.value;
	const t = renameText.value.trim();
	if (!t) return;
	menuError.value = "";
	try {
		await api.renameConversation(cid, t);
		if (!isCurrent(cid, generation)) return;
		if (conversation.value) conversation.value.title = t;
		store.applyRename(cid, t);
		renaming.value = false;
		menuOpen.value = false;
	} catch (e) {
		if (!isCurrent(cid, generation)) return;
		menuError.value = failureCopy(
			e,
			"Couldn't rename this chat. Check your connection and try again."
		);
	}
}

// ── realtime ────────────────────────────────────────────────────────────────
// `assistant:delta` carries the CUMULATIVE text, not an increment — assign it,
// never append, or the reply doubles up.
function onEvent(p) {
	const conv = p.conversation_id || p.conversation;
	if (conv !== convId.value) return;
	const generation = viewGeneration;
	const current = () => isCurrent(conv, generation);
	const ignored = p.run_id ? ignoredRuns.value.has(p.run_id) : false;

	// JF-018: fence out a superseded pump's straggler before it touches anything.
	// Because a delta carries the CUMULATIVE text, an out-of-order one REWINDS the
	// reply mid-stream, and a stale run:end/run:error tears down a turn that has
	// already been taken over. Dropping is invisible to the user: every terminal
	// path below calls load(), and that durable re-fetch is what converges content.
	// Same placement and the same kind set as the desktop SPA — see
	// jarvis/public/js/shared/pump_fence.mjs for the mirrored comparison ladder.
	if (!admitEvent(eventFence, p)) return;
	if (
		["run:start", "assistant:delta", "run:end", "run:error", "turn:cancelled"].includes(
			p.kind
		) &&
		p.run_id
	) {
		recoveryState.observedRuns[p.run_id] = true;
		if (recoveryState.starting[convId.value] === p.run_id)
			delete recoveryState.starting[convId.value];
		queueGeneration++;
		if (queuedTurn.value?.run_id === p.run_id) delete recoveryState.queued[convId.value];
	}
	if (p.kind === "queue:position" && queuedTurn.value?.run_id === p.run_id) {
		queueGeneration++;
		queuedTurn.value.position = p.position;
	}
	if (endsRecovering(p, recovering.value)) recovering.value = null;
	if (p.kind === "turn:cancelled") {
		errorBanner.value = cancelCopy(p.reason);
		load();
	}

	switch (p.kind) {
		case "message:replies": {
			// Suggested replies landed for a reply in this chat (a short-queue job, seconds
			// after run:end): set them on the row in place.
			const m = messages.value.find((x) => x.name === p.message_id);
			if (m && Array.isArray(p.replies)) m.suggested_replies = { replies: p.replies };
			break;
		}
		case "run:recovering":
			// The connection dropped mid-answer and the turn was parked: drop the live
			// spinner, open the composer and say the answer is still coming.
			if (ignored) return;
			recovering.value = recoveringFromEvent(p);
			sendBusy.value = false;
			live.value = null;
			break;

		case "run:start":
			if (ignored) return;
			sendBusy.value = false;
			live.value = {
				runId: p.run_id || "",
				messageId: p.message_id || "",
				text: "",
				tools: [],
			};
			// Auto-heal: poll for a parked card while this turn is in flight (self-stops
			// after it settles + a couple trailing reconciles).
			startPendingPoll();
			break;

		case "assistant:delta":
			if (ignored) return;
			if (!live.value)
				live.value = { runId: p.run_id || "", messageId: "", text: "", tools: [] };
			live.value.messageId = p.message_id || live.value.messageId;
			live.value.text = p.text || "";
			scrollToBottom(false, current);
			break;

		case "tool:start": {
			if (ignored || !live.value) return;
			const id = p.tool_call_id || `t-${live.value.tools.length}`;
			if (live.value.tools.some((t) => t.id === id)) return;
			live.value.tools.push({
				id,
				title: p.tool_title || p.tool_name || "Tool call",
				toolName: p.tool_name,
				status: "running",
			});
			scrollToBottom(false, current);
			break;
		}

		case "tool:end": {
			if (ignored || !live.value) return;
			const step = live.value.tools.find((t) => t.id === p.tool_call_id);
			if (step) step.status = toolStatus(p.status) === "error" ? "error" : "done";
			break;
		}

		case "run:end":
			sendBusy.value = false;
			live.value = null;
			// C2 self-heal: a parked confirmation card whose best-effort action:pending
			// push was missed rides the terminal here (settlement/finalize) - surface it at
			// turn-end WITHOUT a manual reload. Deduped by token; a conv-less token ("")
			// binds to this conversation, mirroring the action:pending case below. Skip a
			// run the user STOPPED - its cards were swept server-side; don't resurrect them.
			if (!ignored)
				pending.value = admitRealtimePendingCards(
					pending.value,
					p,
					settledTokens.value,
					inflightToken.value,
					conv
				);
			// The reply is durable now; reconcile against it (canvas items, final
			// formatting) instead of trusting the streamed copy.
			load();
			break;

		case "run:error":
			sendBusy.value = false;
			live.value = null;
			if (!ignored) {
				const info = turnErrorInfo(p.error, p.code, {
					admin: !!globalThis.window?.is_jarvis_admin,
					brand: agentName,
				});
				errorBanner.value = failureLine(info);
			}
			if (p.message_id)
				errorMeta.value = { ...errorMeta.value, [p.message_id]: p.code || "" };
			// C2 self-heal (mirror run:end): a card parked in a turn that then errors
			// must still auto-recover — drain p.pending here too, not only on run:end.
			// Deduped by token; a conv-less token ("") binds to this conversation; a
			// user-STOPPED run is skipped (its cards were swept server-side).
			if (!ignored)
				pending.value = admitRealtimePendingCards(
					pending.value,
					p,
					settledTokens.value,
					inflightToken.value,
					conv
				);
			load();
			break;

		case "action:pending": {
			const before = pending.value.length;
			pending.value = admitRealtimePendingCards(
				pending.value,
				p,
				settledTokens.value,
				inflightToken.value,
				conv
			);
			if (pending.value.length === before) return;
			scrollToBottom(false, current);
			// This push arrived; keep polling so a SIBLING card whose push was dropped
			// in the same turn still self-heals (mirrors the desktop SPA).
			startPendingPoll();
			break;
		}

		case "canvas":
		case "conversation:renamed":
			load();
			break;

		case "export:changed":
		case "import:finished":
			// A background export or import changed; the bench already persisted
			// its card or completion message in this conversation. The guard
			// above already confirmed this is the open conversation, so pull it
			// in the same way canvas/conversation:renamed do — a durable reload,
			// since this frame carries no message body to splice in by hand.
			load();
			break;

		case "macro:closed":
			// A macro run ended with something to say (it failed, it stopped at a
			// card) and the bench posted that as the last message of this
			// conversation (macros._post_closing_message). Same shape as
			// import:finished above: the frame carries no message body, so re-read.
			load();
			break;
	}
}

function onResolved(token, kind, conversation, generation) {
	if (!decisionIsCurrent(token, conversation, generation)) return;
	pending.value = pending.value.filter((p) => p.token !== token);
	if (decision.value?.token === token) clearDecision();
	// A real discard (P0c: Deny now calls dismiss_tool) leaves a durable
	// "discarded" receipt chip, but dismiss_tool fires no agent turn - so
	// unlike Approve (whose continuation's run:start/run:end already reloads),
	// nothing else here would ever show it. Approve needs no explicit reload:
	// the run events do it.
	if (kind === "denied") load();
}

const onResync = () => {
	refreshQueue();
	load();
	loadPending();
};

// Submit on a created draft's receipt: parks the ordinary confirmation card for the record's
// submit (the amber tile) and reloads the pending list so it shows. Nothing runs from the button.
function submitNext(step) {
	const cid = convId.value;
	const generation = viewGeneration;
	return proposeSubmitStep(step, {
		ui: receiptUi,
		propose: (s) => api.proposeNextAction(cid, s),
		current: () => isCurrent(cid, generation),
		reload: () => load(),
		reloadPending: () => loadPending(),
	});
}

// A confirmed draft that continues the chat whose turn is waiting for a slot: the same waiting card
// a queued send shows (recoveryState.queued, read and cancelled by refreshQueue / cancelWaiting).
function showQueuedContinuation(cid, q) {
	if (!q || !q.run_id || recoveryState.observedRuns[q.run_id] || recoveryState.queued[cid])
		return;
	queueGeneration++;
	recoveryState.queued[cid] = { run_id: q.run_id, state: "queued", position: q.position };
}

// Create / Cancel on an inline draft card. No window.confirm: the card's Cancel asks nothing more
// than the desktop's does. A final draft starts no agent turn, so after either one the chat and the
// pending list are reloaded here (runDraftDecision); the receipt line comes from the reloaded rows.
async function decideDraft(kind, pa) {
	decisionsSettling.value++;
	try {
		return await settleDraftDecision(kind, pa);
	} finally {
		decisionsSettling.value--;
	}
}
function settleDraftDecision(kind, pa) {
	const cid = convId.value;
	const generation = viewGeneration;
	return runDraftDecision(kind, pa, {
		ui: draftUi,
		agent: agentName,
		confirm: api.confirmTool,
		dismiss: api.dismissTool,
		streaming: () => sending.value,
		current: () => isCurrent(cid, generation),
		removePending: (token) => {
			pending.value = pending.value.filter((p) => p.token !== token);
		},
		settle: (token) => {
			settledTokens.value = withExcluded(settledTokens.value, [token]);
		},
		showQueued: (q) => showQueuedContinuation(cid, q),
		say: (text) => {
			errorBanner.value = text;
		},
		reload: () => load(),
		reloadPending: () => loadPending(),
		// a decided row for the token is loaded: the receipt line says what happened
		receiptShown: (token) =>
			messages.value.some(
				(m) => m.role === "tool" && m.tool_call_id === token && !!m.action_outcome
			),
	});
}

watch(
	() => props.id,
	(id) => {
		saveDraft();
		viewGeneration = advanceViewGeneration(viewGeneration);
		queueGeneration++;
		loadGeneration++;
		convId.value = id === "new" ? "" : id;
		restoreDraft();
		store.clearUnread(convId.value);
		messages.value = [];
		historyPaging.value = { hasMore: false, before: null, newest: null };
		olderPending.value = [];
		loadingOlder.value = false;
		olderArmed = false;
		olderFailedAt = 0;
		conversation.value = null;
		pending.value = [];
		clearDecision();
		inflightToken.value = null;
		draftSheet.reset();
		draftUi.reset();
		receiptUi.reset();
		settledTokens.value = new Set(); // a settled token belonged to the previous conversation
		safetyNoticeTokens.value = new Set();
		safetyUpdateNotice.value = null;
		safetyUpdateQueue.value = [];
		olderCardsNote.value = false; // the note was about the previous conversation's cards
		live.value = null;
		recovering.value = null;
		sendBusy.value = false;
		errorBanner.value = "";
		refreshQueue();
		stopPendingPoll(); // a poll from the previous conversation must not carry over
		load(true);
		loadPending();
	},
	// Route changes normally happen in separate ticks, but a programmatic A → B
	// → A must still consume two generations before an old response can land.
	{ flush: "sync" }
);

onMounted(async () => {
	// a reload with the sheet's marker in the URL: the sheet is gone, so the marker must not stay (it
	// would cost one extra Back); the hash is taken off in place, no history entry added
	sheetHistory.clearStale();
	refreshQueue();
	queuePoll = setInterval(() => {
		if (queuedTurn.value) refreshQueue();
	}, 10000);
	socket?.on("jarvis:event", onEvent);
	window.addEventListener("jv:resync", onResync);
	// Auto-heal: recover a card minted while the app was backgrounded, on return.
	window.addEventListener("focus", wakePending);
	document.addEventListener("visibilitychange", onVisible);
	// Opening the chat IS reading it — drop the list's dot straight away.
	store.clearUnread(convId.value);
	if (!store.loaded) store.loadConversations();
	load(true);
	loadPending();
	_cardClockTick = setInterval(() => (cardClock.value = Date.now()), 60000);
	try {
		settings.value = await api.getChatUiSettings();
	} catch {
		// The header subtitle and the mic are both optional; a failure here must
		// not stop the user from chatting.
	}
});
onUnmounted(() => {
	saveDraft();
	viewActive = false;
	viewGeneration = advanceViewGeneration(viewGeneration);
	socket?.off("jarvis:event", onEvent);
	window.removeEventListener("jv:resync", onResync);
	window.removeEventListener("focus", wakePending);
	document.removeEventListener("visibilitychange", onVisible);
	stopPendingPoll();
	draftSheet.reset();
	clearInterval(_cardClockTick);
	clearInterval(queuePoll);
	// Draft attachments remain in tab memory for a later return to this chat.
});
</script>

<template>
	<div class="jv-bar">
		<button class="jv-icon-btn" aria-label="Back" @click="router.push('/chats')">
			<svg
				viewBox="0 0 24 24"
				width="20"
				height="20"
				fill="none"
				stroke="currentColor"
				stroke-width="1.9"
				stroke-linecap="round"
				stroke-linejoin="round"
			>
				<path d="m15 18-6-6 6-6" />
			</svg>
		</button>
		<div class="jv-head">
			<div class="jv-head-title">{{ title }}</div>
			<div class="jv-head-sub">{{ model ? `${agentName} · ${model}` : agentName }}</div>
		</div>
		<!-- Release-nudge version pill (Slice 3b): always-on "how current is my
		     Jarvis" status; click opens What's-new. Hidden when the target
		     version is unknown (VersionPill's own v-if). -->
		<VersionPill />
		<button
			v-if="convId"
			class="jv-icon-btn"
			aria-label="Chat options"
			@click="menuOpen = true"
		>
			<svg viewBox="0 0 24 24" width="19" height="19" fill="currentColor">
				<circle cx="12" cy="5" r="1.7" />
				<circle cx="12" cy="12" r="1.7" />
				<circle cx="12" cy="19" r="1.7" />
			</svg>
		</button>
	</div>

	<div ref="scroller" class="jv-scroll jv-thread" @scroll.passive="onScroll">
		<!-- History paging (#715 F13): older pages load near the top; same action. -->
		<!-- Stays focusable while loading (aria-disabled, loadOlder ignores the tap);
		     the status line announces the load. -->
		<div v-if="historyPaging.hasMore && messages.length" style="text-align: center">
			<button
				type="button"
				class="jv-btn is-ghost"
				:aria-disabled="loadingOlder ? 'true' : 'false'"
				@click="loadOlder()"
			>
				Load earlier messages
			</button>
			<div role="status" aria-live="polite" style="font-size: 13px; color: var(--ink5)">
				{{ loadingOlder ? "Loading earlier messages…" : "" }}
			</div>
		</div>
		<div v-if="!items.length && !localRequests.length && !live && !loading" class="jv-empty">
			<BrandMark :size="52" :mood="holdActive ? 'upgrading' : 'star'" />
			<div style="font-size: 16px; font-weight: 600; color: var(--ink9)">
				What can I do for you?
			</div>
			<div style="font-size: 14px; line-height: 1.5">
				Try “show me this month's overdue invoices”.
			</div>
		</div>

		<template v-for="it in items" :key="it.key">
			<div v-if="it.type === 'user'" class="jv-msg-user">
				<div v-if="it.msg.content" class="jv-bubble-user">
					<template v-if="quoteOf(it.msg.content).quote">
						<div class="jv-uquote">{{ quoteOf(it.msg.content).quote }}</div>
						<span>{{ quoteOf(it.msg.content).rest }}</span>
					</template>
					<template v-else>{{ it.msg.content }}</template>
				</div>
				<MessageMedia
					:items="it.msg.canvas"
					:message-name="it.msg.name"
					@open="preview = { item: $event, messageName: it.msg.name }"
				/>
			</div>

			<!-- The assistant does not get a bubble: a reply can be a page of
			     markdown, a table and a chart, and boxing all that in a chat
			     bubble is what made this screen look like a toy next to the app. -->
			<div v-else class="jv-msg-agent">
				<template v-if="it.msg">
					<ReportScope :tools="reportToolsByTurn[it.key] || []" />
					<ExportCard v-if="exportSummary(it.msg)" :summary="exportSummary(it.msg)" />
					<div v-else-if="it.view.html" class="jv-md" v-html="it.view.html" />
					<div
						v-else-if="
							it.view.empty && !showsDraftCard(it) && !carriesLiveBrokenDraft(it)
						"
						class="jv-msg-error"
					>
						{{ agentName }} didn't return a reply for this turn. Try asking again.
					</div>
					<!-- SIBLING of the chain above, not a v-else-if in it: a partial stop
					     has non-empty html, so chaining this would let the first branch
					     win and the marker would never render - the exact defect it
					     exists to fix. Gated only on `stopped`, it shows for both the
					     partial and the empty stop. -->
					<div v-if="it.msg.stopped" class="jv-stopped">You stopped this reply.</div>
					<!-- aerele/jarvis#2191: Listen under each finished reply (Reply is offered
					     on text selected in it, by the selection bar below) -->
					<div v-if="it.view.html && !exportSummary(it.msg)" class="jv-msg-acts">
						<button
							v-if="reader.supported"
							type="button"
							class="jv-msg-act"
							:class="{ 'jv-msg-act-on': speakingId === it.key }"
							:aria-pressed="speakingId === it.key"
							@click="reader.toggle(it.key, replyBodyText($event))"
						>
							<svg
								v-if="speakingId === it.key"
								viewBox="0 0 24 24"
								fill="currentColor"
								aria-hidden="true"
							>
								<rect x="6" y="6" width="12" height="12" rx="2" />
							</svg>
							<svg
								v-else
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="1.8"
								stroke-linecap="round"
								stroke-linejoin="round"
								aria-hidden="true"
							>
								<path d="M11 5 6 9H2v6h4l5 4z" />
								<path d="M15.5 8.5a5 5 0 0 1 0 7" />
								<path d="M19 5a10 10 0 0 1 0 14" />
							</svg>
							{{ speakingId === it.key ? "Stop" : "Listen" }}
						</button>
						<button
							type="button"
							class="jv-msg-act"
							:class="{ 'jv-msg-act-on': sharedKey === it.key }"
							@click="shareReply(it.key, $event)"
						>
							<svg
								v-if="sharedKey === it.key"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="2"
								stroke-linecap="round"
								stroke-linejoin="round"
								aria-hidden="true"
							>
								<path d="M20 6 9 17l-5-5" />
							</svg>
							<svg
								v-else-if="!shareCanSheet"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="1.8"
								stroke-linecap="round"
								stroke-linejoin="round"
								aria-hidden="true"
							>
								<rect x="9" y="9" width="12" height="12" rx="2" />
								<path
									d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1"
								/>
							</svg>
							<svg
								v-else
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="1.8"
								stroke-linecap="round"
								stroke-linejoin="round"
								aria-hidden="true"
							>
								<path d="M12 3v12M8 7l4-4 4 4" />
								<path d="M5 12v7a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-7" />
							</svg>
							{{
								sharedKey === it.key ? "Copied" : shareCanSheet ? "Share" : "Copy"
							}}
						</button>
					</div>
					<!-- the user's likely next messages, under the latest reply only
					     (jarvis.chat.suggest_replies); a tap ticks one, Send sends it -->
					<SuggestedReplies
						v-if="suggestionsFor(it)"
						:key="'sr-' + it.key"
						:replies="suggestionsFor(it).replies"
						:disabled="sending"
						@pick="chosenSuggestion = $event"
						@send="sendSuggestion"
					/>
					<ActionCard
						v-if="showsDraftCard(it)"
						:action="anchor.action"
						:conversation="convId"
						:parked-note="
							parkedActions.get(anchor.draftKey) ||
							parkedByCard(pending, anchor.draftKey)
						"
						:message-key="anchor.draftKey"
						@applied="onActionApplied"
						@failed="onActionApplied"
						@parked="(n) => parkedActions.set(anchor.draftKey, n)"
						@dismissed="onDraftDismissed"
					/>
					<DraftReceipt
						v-for="line in receiptsByItem[it.key]"
						:key="line.key"
						:line="line"
						:busy="!!line.stepKey && receiptUi.busyKey() === line.stepKey"
						:note="receiptUi.note(line.stepKey)"
						@submit="submitNext"
					/>
					<RecordCards v-if="it.view.cards" :data="it.view.cards" />
					<ChartCard v-for="(c, ci) in it.view.charts" :key="ci" :spec="c" />
					<a
						v-for="chip in it.view.chips"
						:key="chip.kind"
						class="jv-diagram-chip"
						:href="webChatUrl"
						target="_blank"
						rel="noopener"
					>
						<svg
							class="jv-diagram-chip-ic"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="1.7"
							stroke-linecap="round"
							stroke-linejoin="round"
							aria-hidden="true"
						>
							<template v-if="chip.icon === 'diagram'">
								<rect x="3" y="3" width="7" height="6" rx="1" />
								<rect x="14" y="15" width="7" height="6" rx="1" />
								<path d="M6.5 9v4a2 2 0 0 0 2 2H14" />
							</template>
							<template v-else-if="chip.icon === 'calendar'">
								<rect x="3" y="4" width="18" height="18" rx="2" />
								<path d="M16 2v4M8 2v4M3 10h18" />
							</template>
							<path v-else d="M18 20V10M12 20V4M6 20v-6" />
						</svg>
						<span class="jv-diagram-chip-tx">
							<span class="jv-diagram-chip-t">{{ chip.title }}</span>
							<span class="jv-diagram-chip-s">Open in web chat</span>
						</span>
						<svg
							class="jv-diagram-chip-go"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="1.7"
							stroke-linecap="round"
							stroke-linejoin="round"
							aria-hidden="true"
						>
							<path d="M7 17 17 7M8 7h9v9" />
						</svg>
					</a>
					<SkillChips :names="it.view.skills" />
					<!-- A cancelled / aged-out queued turn is a muted note, not a
					     failure card (same as the desktop chat). -->
					<div
						v-if="it.err && it.err.code === 'cancelled'"
						class="jv-stopped"
						role="status"
					>
						{{ it.err.headline }}
					</div>
					<div v-else-if="it.err" class="jv-msg-error">
						<div v-if="it.err.card.side?.label" class="jv-msg-error-side">
							{{ it.err.card.side.label }}
						</div>
						<strong>{{ it.err.headline }}</strong>
						<p v-if="it.err.card.reason">{{ it.err.card.reason }}</p>
						<p>
							{{ it.err.hint }}
							<a
								v-if="it.err.statusUrl"
								class="jv-err-link"
								:href="it.err.statusUrl"
								target="_blank"
								rel="noopener noreferrer"
								>{{ it.err.statusLabel }}
								<span aria-hidden="true">&#8599;</span></a
							>
						</p>
						<button
							v-if="canSendAgain(it)"
							class="jv-btn is-ghost jv-err-retry"
							type="button"
							:disabled="!!retryingId || sending || holdActive"
							@click="sendAgain(it.msg)"
						>
							{{ retryingId === it.msg.name ? "Sending…" : "Send again" }}
						</button>
						<button
							v-if="canReport(it.err)"
							class="jv-err-link"
							type="button"
							:disabled="!!reportingFor"
							@click="reportError(it.msg, it.err)"
						>
							Report error
						</button>
					</div>
					<MessageMedia
						:items="it.msg.canvas"
						:message-name="it.msg.name"
						@open="preview = { item: $event, messageName: it.msg.name }"
					/>
					<div v-if="it.view.took" class="jv-took">
						<svg
							viewBox="0 0 24 24"
							width="11"
							height="11"
							fill="none"
							stroke="currentColor"
							stroke-width="2"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<circle cx="12" cy="12" r="9" />
							<path d="M12 7v5l3 2" />
						</svg>
						{{ it.view.took }}
					</div>
				</template>
				<!-- A tool row with no assistant turn to hang off (a truncated thread) still shows
				     its draft receipt. -->
				<template v-else>
					<DraftReceipt
						v-for="line in receiptsByItem[it.key]"
						:key="line.key"
						:line="line"
						:busy="!!line.stepKey && receiptUi.busyKey() === line.stepKey"
						:note="receiptUi.note(line.stepKey)"
						@submit="submitNext"
					/>
				</template>
			</div>
		</template>

		<button v-if="!convId" class="jv-btn" @click="openNewChatComposer">
			New-chat settings
		</button>
		<SendRecoveryCard
			v-for="request in localRequests"
			:key="request.id"
			:request="request"
			:backup="downloadRecoveryBackup"
			@edit-new="editAsNew(request)"
			@reload="reloadForUpdate"
			:disabled="sending || holdActive"
			@retry="retryRequest(request)"
			@retry-same="retryRequest(request, true)"
			@edit-picks="editNewChatPicks(request)"
			@check="checkRequest(request)"
			@edit="editRequest(request, $event)"
			@discard="sendRecovery.remove(request)"
		/>

		<section
			v-for="draft in savedDrafts"
			:key="draft.id"
			class="jv-waiting-card"
			aria-label="Saved draft"
		>
			<strong>Another draft is saved</strong>
			<p>{{ draft.text }}</p>
			<ul v-if="draft.attachments.length">
				<li v-for="(file, i) in draft.attachments" :key="i">{{ file.name }}</li>
			</ul>
			<p>Use this draft to edit it. Your current draft will stay saved here.</p>
			<button type="button" class="jv-btn is-ghost" @click="useSavedDraft(draft)">
				Use this draft
			</button>
		</section>
		<section v-if="queuedTurn" class="jv-waiting-card" aria-label="Waiting request">
			<div role="status" aria-live="polite">
				<strong>{{
					queuedTurn.state === "queued" ? "Message queued" : "Starting…"
				}}</strong>
				<p>
					{{
						queuedTurn.state === "queued"
							? "Your message is saved and waiting for a reply."
							: "Your reply is being prepared."
					}}
				</p>
				<p v-if="queuedTurn.position">Queue position: {{ queuedTurn.position }}</p>
				<p v-if="queuedTurn.note">{{ queuedTurn.note }}</p>
			</div>
			<button type="button" class="jv-btn is-ghost" @click="refreshQueue">
				Check status
			</button>
			<button
				type="button"
				class="jv-btn is-ghost"
				:disabled="queuedTurn.cancelling"
				@click="cancelWaiting"
			>
				{{ queuedTurn.cancelling ? "Cancelling…" : "Cancel request" }}
			</button>
		</section>

		<p v-if="recovering && !live" class="jv-recovering" role="status">
			{{ recoveringLabel(recovering) }}
		</p>

		<!-- the turn in flight -->
		<template v-if="live">
			<div v-if="live.text" class="jv-msg-agent">
				<div class="jv-md" v-html="renderMarkdown(stripAgentBlocks(live.text, true))" />
			</div>
		</template>

		<ThinkingIndicator v-if="sending && !queuedTurn && !(live && live.text)" />

		<!-- aria-live so a card surfaced by auto-heal / the menu re-check is announced to a
		     screen reader, not silently inserted. display:contents = zero layout change. -->
		<div style="display: contents" role="status" aria-live="polite">
			<section
				v-if="safetyUpdateNotice"
				class="jv-safety-update"
				aria-label="Action cancelled"
			>
				<strong>Action cancelled</strong>
				<p>{{ safetyUpdateNotice.message }}</p>
				<button type="button" class="jv-btn is-primary" @click="dismissSafetyUpdateNotice">
					Done
				</button>
			</section>
			<template v-for="(p, pi) in orderedPending" :key="p.token">
				<!-- A server draft card is drawn inline; every other pending item keeps the amber tile
				     and its sheet. The wrapper class gives the shared card the phone's colours. -->
				<div v-if="isToolDraftItem(p)" class="jv-tool-draft jv-draft-tokens">
					<DraftCard
						:card="cardOfItem(p)"
						:ctx="draftModel.ctxMap[p.token]"
						@create="decideDraft('create', p)"
						@preview="draftSheet.openPreview(p)"
						@edit="draftSheet.openEdit(p)"
						@cancel="decideDraft('cancel', p)"
					/>
					<p v-if="draftUi.error(p.token)" class="jv-msg-error" role="alert">
						{{ draftUi.error(p.token) }}
					</p>
				</div>
				<DecisionCard
					v-else
					:summary="
						(orderedPending.length > 1
							? `${pi + 1} of ${orderedPending.length}: `
							: '') + (p.summary || p.tool || `${agentName} needs your approval`)
					"
					:earlier="!isRecentCard(p)"
					:proposed="proposedLabel(p.created_at, cardClock)"
					@open="openDecision(p)"
				/>
			</template>
			<p v-if="showOlderCardsNote" class="jv-typehint">
				An earlier action card is still waiting. Tap it to approve or discard.
			</p>
			<p v-if="showOlderDraftNote" class="jv-typehint">
				An earlier draft is still waiting. Use its buttons to create or cancel it.
			</p>
		</div>
		<!-- Both ways to approve, shown once under the stack. -->
		<p v-if="draftModel.hintLine" class="jv-typehint">{{ draftModel.hintLine }}</p>
	</div>

	<div v-if="errorBanner" class="jv-banner">
		<svg
			viewBox="0 0 24 24"
			width="14"
			height="14"
			fill="none"
			stroke="currentColor"
			stroke-width="2"
			stroke-linecap="round"
		>
			<circle cx="12" cy="12" r="9" />
			<path d="M12 8v5M12 16h.01" />
		</svg>
		<span>{{ errorBanner }}</span>
		<button class="jv-banner-x" aria-label="Dismiss" @click="errorBanner = ''">
			<svg
				viewBox="0 0 24 24"
				width="14"
				height="14"
				fill="none"
				stroke="currentColor"
				stroke-width="2.2"
				stroke-linecap="round"
			>
				<path d="M18 6 6 18M6 6l12 12" />
			</svg>
		</button>
	</div>

	<!-- aerele/jarvis#2191: Reply on text selected in a reply, under the selection -->
	<SelectionActions
		:root="scroller"
		selector=".jv-msg-agent .jv-md"
		:actions="selectionActions"
		below
		@action="onSelectionAction"
	/>
	<!-- a selection being read has no chip of its own to stop it from -->
	<button
		v-if="speakingId === 'selection'"
		type="button"
		class="jv-readstop"
		@click="reader.stop()"
	>
		<svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
			<rect x="6" y="6" width="12" height="12" rx="2" />
		</svg>
		Stop
	</button>
	<Composer
		ref="composer"
		v-model="input"
		:sending="sending"
		:attachments="attachments"
		:mic-enabled="micEnabled"
		:disabled="holdActive || !!chosenSuggestion"
		:placeholder="
			chosenSuggestion ? 'Send the chosen follow-up, or untick it to type' : undefined
		"
		:extra-sendable="!!armedSkill"
		:show-attach="false"
		:auto-mode="!!conversation?.auto_mode"
		@send="send"
		@stop="stop"
		@attach="attach"
		@remove="removeAttachment"
		@preview="onPreviewPending"
		@mic="voiceOpen = true"
	>
		<template #leading="{ pickFiles }">
			<ComposerPlusMenu
				:disabled="holdActive || sending"
				:skills="plusSkills"
				:selected-skill="armedSkill"
				:connectors="plusConnectors"
				:focus="connectorFocus"
				:wiki-available="!!settings?.wiki_enabled"
				:wiki-empty="settings?.wiki_state === 'empty'"
				:wiki-on="groundWiki"
				:show-pill="false"
				@open="onPlusMenuOpen"
				@attach="pickFiles"
				@skill="armedSkill = $event ? $event.skill_name : ''"
				@connector="setConnectorFocus"
				@wiki="groundWiki = $event"
			/>
		</template>
		<template #top>
			<ReplyQuote
				v-if="replyQuote"
				:text="replyQuote"
				:who="agentName"
				@close="clearReplyQuote"
			/>
			<!-- what the "+" menu armed for this message: the row is too narrow for pills -->
			<div v-if="armedSkill || groundWiki || connectorFocus" class="jv-plus-picks">
				<SkillPill v-if="armedSkill" :name="armedSkill" @clear="armedSkill = ''" />
				<SkillPill v-if="groundWiki" kind="wiki" name="Wiki" @clear="groundWiki = false" />
				<SkillPill
					v-if="connectorFocus"
					kind="connector"
					:name="connectorFocus.label"
					@clear="setConnectorFocus(null)"
				/>
			</div>
		</template>
	</Composer>

	<!-- chat options -->
	<Sheet :open="menuOpen" @close="(menuOpen = false), (renaming = false)">
		<div class="jv-menu">
			<template v-if="renaming">
				<div class="jv-menu-title">Rename chat</div>
				<input
					v-model="renameText"
					class="jv-input"
					placeholder="Chat title"
					@keydown.enter="onRenameEnter"
				/>
				<div v-if="menuError" class="jv-menu-error">{{ menuError }}</div>
				<div class="jv-menu-actions">
					<button class="jv-btn is-ghost" @click="renaming = false">Cancel</button>
					<button
						class="jv-btn is-primary"
						:disabled="!renameText.trim()"
						@click="saveRename"
					>
						Save
					</button>
				</div>
			</template>

			<template v-else>
				<button class="jv-row-btn" @click="toggleStar">
					<svg
						viewBox="0 0 24 24"
						width="19"
						height="19"
						:fill="starred ? 'var(--amber-dot)' : 'none'"
						:stroke="starred ? 'var(--amber-dot)' : 'currentColor'"
						stroke-width="1.8"
						stroke-linecap="round"
						stroke-linejoin="round"
					>
						<path
							d="m12 2 3.1 6.3 6.9 1-5 4.9 1.2 6.8L12 17.8 5.8 21l1.2-6.8-5-4.9 6.9-1z"
						/>
					</svg>
					{{ starred ? "Starred" : "Star this chat" }}
				</button>

				<button class="jv-row-btn" @click="(renameText = title), (renaming = true)">
					<svg
						viewBox="0 0 24 24"
						width="19"
						height="19"
						fill="none"
						stroke="currentColor"
						stroke-width="1.8"
						stroke-linecap="round"
						stroke-linejoin="round"
					>
						<path d="M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5z" />
					</svg>
					Rename chat
				</button>

				<!-- Layered re-check (phase 1): the PWA has no jump affordance to ride,
				     so the on-demand control lives here (no always-visible chrome).
				     Re-surfaces a parked confirmation the silent auto-heal missed. -->
				<button class="jv-row-btn" @click="(menuOpen = false), recheckPending()">
					<svg
						viewBox="0 0 24 24"
						width="19"
						height="19"
						fill="none"
						stroke="currentColor"
						stroke-width="1.8"
						stroke-linecap="round"
						stroke-linejoin="round"
					>
						<path d="M21 12a9 9 0 1 1-2.64-6.36" />
						<path d="M21 3v6h-6" />
					</svg>
					Show confirmation
				</button>
			</template>
		</div>
	</Sheet>

	<DraftSheet :host="draftSheet" />
	<DecisionSheet
		:key="`${decisionContext?.generation ?? viewGeneration}:${
			decisionContext?.conversation ?? ''
		}:${decisionContext?.token ?? ''}`"
		:action="decision"
		:view-generation="decisionContext?.generation ?? viewGeneration"
		:streaming="sending"
		@close="onDecisionClose"
		@resolved="onResolved"
		@settled="onDecisionSettled"
		@busy="onDecisionBusy"
	/>
	<FilePreviewSheet
		:item="preview?.item"
		:message-name="preview?.messageName || ''"
		@close="preview = null"
	/>
	<VoiceSheet :open="voiceOpen" @close="voiceOpen = false" @transcript="onTranscript" />
</template>

<style scoped>
/* what the "+" menu armed for the next message, above the input */
.jv-plus-picks {
	display: flex;
	flex-wrap: wrap;
	gap: 6px;
	padding: 2px 2px 6px;
}
.jv-head {
	flex: 1;
	min-width: 0;
}
.jv-head-title {
	font-size: 16px;
	line-height: 22px;
	font-weight: 600;
	color: var(--ink9);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jv-head-sub {
	font-size: 13px;
	line-height: 18px;
	color: var(--ink5);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}

.jv-thread {
	display: flex;
	flex-direction: column;
	gap: 16px;
	padding: 16px 16px 12px;
}
.jv-msg-user {
	display: flex;
	flex-direction: column;
	align-items: flex-end;
}
/* A tinted bubble, not a solid violet slab with white text: the reply next to
   it is plain body copy, and a saturated block beside it fights for attention
   it doesn't need. Same treatment as the native app. */
.jv-bubble-user {
	max-width: 85%;
	padding: 10px 14px;
	border-radius: 16px 16px 4px 16px;
	background: var(--accent-bg);
	color: var(--ink9);
	font-size: 16px;
	line-height: 24px;
	white-space: pre-wrap;
	overflow-wrap: anywhere;
}
.jv-msg-agent {
	min-width: 0;
}
.jv-readstop {
	position: fixed;
	left: 50%;
	bottom: calc(96px + env(safe-area-inset-bottom));
	transform: translateX(-50%);
	z-index: 60;
	display: inline-flex;
	align-items: center;
	gap: 6px;
	padding: 8px 14px;
	font-size: 14px;
	color: var(--ink9);
	background: var(--card);
	border: 1px solid var(--border);
	border-radius: 999px;
	box-shadow: 0 4px 16px rgba(0, 0, 0, 0.18);
}
/* The quoted part of a Reply (aerele/jarvis#2191), above the question. */
.jv-uquote {
	margin: 0 0 7px;
	position: relative;
	padding: 6px 10px 6px 13px;
	border-radius: 8px;
	background: var(--card);
	color: var(--ink6);
	font-size: 13px;
	white-space: pre-line;
	display: -webkit-box;
	-webkit-line-clamp: 5;
	-webkit-box-orient: vertical;
	overflow: hidden;
}
/* The Jarvis brand bar (the mark's gradient), as on the Reply card. */
.jv-uquote::before {
	content: "";
	position: absolute;
	left: 0;
	top: 0;
	bottom: 0;
	width: 3px;
	border-radius: 3px 0 0 3px;
	background: var(--brand-grad, linear-gradient(135deg, #6e8bff, #8b5cf6));
}
.jv-msg-acts {
	display: flex;
	gap: 8px;
	margin-top: 8px;
}
.jv-msg-act {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	min-height: 36px;
	padding: 4px 12px;
	border: 1px solid var(--border);
	border-radius: 999px;
	background: transparent;
	color: var(--ink5);
	font-size: 12.5px;
	-webkit-tap-highlight-color: transparent;
}
.jv-msg-act-on {
	color: var(--ink9);
	border-color: var(--ink5);
}
.jv-msg-act svg {
	width: 14px;
	height: 14px;
}
/* The activity card sits above the prose it produced; give it room. (Scoped
   styles reach a child component's root element, which is what .jv-tools is.) */
.jv-msg-agent .jv-tools {
	margin-bottom: 10px;
}
.jv-msg-error {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.4;
	color: var(--red);
}
.jv-msg-error p {
	margin: 2px 0 0;
}
.jv-msg-error-side {
	font-size: 12px;
	color: var(--ink5);
}
.jv-err-link {
	font: inherit;
	color: inherit;
	background: none;
	border: 0;
	padding: 0;
	cursor: pointer;
	text-decoration: underline;
	text-underline-offset: 2px;
}
.jv-recovering {
	margin: 8px 0 0;
	font-size: 12.5px;
	line-height: 1.4;
	color: var(--ink4);
}
.jv-err-retry {
	flex: none;
	height: 40px;
	padding: 0 14px;
	margin-top: 6px;
	font-size: 13px;
}
/* The stop marker is muted (--ink5), never the error tone above it: the user
   pressed Stop on purpose, so this states what happened, it doesn't warn. */
.jv-stopped {
	margin-top: 8px;
	padding-top: 7px;
	border-top: 1px solid var(--border);
	font-size: 11.5px;
	line-height: 1.4;
	color: var(--ink5);
}
.jv-took {
	display: flex;
	align-items: center;
	gap: 4px;
	margin-top: 5px;
	font-size: 11px;
	color: var(--ink4);
}

/* Replies read at phone body size: 16/24, primary ink. */
.jv-md {
	font-size: 16px;
	line-height: 24px;
	color: var(--ink9);
	overflow-wrap: anywhere;
}

/* "Open in web chat" chip for a mermaid diagram the PWA can't draw. */
.jv-diagram-chip {
	display: flex;
	align-items: center;
	gap: 10px;
	margin: 6px 0;
	padding: 10px 12px;
	border: 1px solid var(--border);
	border-radius: 12px;
	background: var(--card);
	color: var(--ink9);
	text-decoration: none;
	-webkit-tap-highlight-color: transparent;
}
.jv-diagram-chip:active {
	background: var(--card2);
}
.jv-diagram-chip-ic {
	width: 30px;
	height: 30px;
	flex: 0 0 auto;
	padding: 6px;
	border-radius: 8px;
	background: var(--card2);
	color: var(--accent);
	box-sizing: border-box;
}
.jv-diagram-chip-tx {
	flex: 1;
	min-width: 0;
	display: flex;
	flex-direction: column;
	line-height: 1.3;
}
.jv-diagram-chip-t {
	font-size: 14px;
	font-weight: 600;
}
.jv-diagram-chip-s {
	font-size: 12.5px;
	color: var(--ink5);
}
.jv-diagram-chip-go {
	width: 16px;
	height: 16px;
	flex: 0 0 auto;
	color: var(--ink4);
}
.jv-md :deep(p) {
	margin: 0 0 12px;
}
.jv-md :deep(p:last-child) {
	margin-bottom: 0;
}
.jv-md :deep(h1),
.jv-md :deep(h2),
.jv-md :deep(h3) {
	margin: 12px 0 6px;
	color: var(--ink9);
	font-weight: 600;
	line-height: 1.3;
}
.jv-md :deep(h1) {
	font-size: 20px;
}
.jv-md :deep(h2) {
	font-size: 18px;
}
.jv-md :deep(h3) {
	font-size: 16px;
}
.jv-md :deep(strong) {
	color: var(--ink9);
	font-weight: 600;
}
.jv-md :deep(a) {
	color: var(--accent);
}
.jv-md :deep(ul),
.jv-md :deep(ol) {
	margin: 0 0 8px;
	padding-left: 20px;
}
.jv-md :deep(li) {
	margin: 2px 0;
}
/* Wide content scrolls inside its own box; the thread never scrolls sideways. */
.jv-md :deep(pre),
.jv-md :deep(table) {
	display: block;
	max-width: 100%;
	overflow-x: auto;
}
.jv-md :deep(pre) {
	padding: 10px;
	border: 1px solid var(--border);
	border-radius: 8px;
	background: var(--card2);
	font-size: 14px;
}
.jv-md :deep(code) {
	font-size: 14px;
	background: var(--card2);
	padding: 1px 5px;
	border-radius: 5px;
}
.jv-md :deep(pre code) {
	background: transparent;
	padding: 0;
}
.jv-md :deep(table) {
	border-collapse: collapse;
	font-size: 14px;
	white-space: nowrap;
}
.jv-md :deep(th),
.jv-md :deep(td) {
	padding: 6px 10px;
	border: 1px solid var(--border);
	text-align: left;
}
.jv-md :deep(th) {
	background: var(--card2);
	color: var(--ink9);
}
.jv-md :deep(blockquote) {
	margin: 0 0 8px;
	padding: 2px 10px;
	border-left: 3px solid var(--border2);
	background: var(--card2);
	border-radius: 4px;
}

/* The shared card keeps its own 12px vertical margin; here the thread's gap spaces it, as it
   does the amber tile. min-width 0 lets the card's table scroll inside it, not the page. */
.jv-tool-draft {
	min-width: 0;
}
.jv-tool-draft :deep(.dc) {
	margin: 0;
}
.jv-typehint {
	margin: 6px 4px 2px;
	font-size: 12px;
	line-height: 1.4;
	color: var(--ink5);
}
.jv-banner {
	display: flex;
	align-items: center;
	gap: 8px;
	flex: none;
	padding: 8px 14px;
	background: var(--red-bg);
	color: var(--red);
	font-size: 11.5px;
	font-weight: 500;
}
.jv-banner span {
	flex: 1;
	min-width: 0;
	line-height: 1.35;
}
.jv-banner-x {
	flex: none;
	border: 0;
	background: transparent;
	color: inherit;
	cursor: pointer;
	padding: 2px;
}

/* chat options sheet */
.jv-menu {
	padding: 4px 14px 18px;
}
.jv-menu-title {
	padding: 6px 2px 10px;
	font-size: 15px;
	font-weight: 600;
	color: var(--ink9);
}
.jv-row-btn {
	display: flex;
	align-items: center;
	gap: 12px;
	width: 100%;
	padding: 13px 4px;
	border: 0;
	border-bottom: 1px solid var(--border);
	background: transparent;
	color: var(--ink8);
	font: inherit;
	font-size: 14.5px;
	text-align: left;
	cursor: pointer;
}
.jv-row-btn svg {
	flex: none;
	color: var(--ink5);
}
.jv-input {
	width: 100%;
	height: 46px;
	padding: 0 14px;
	border: 1px solid var(--border2);
	border-radius: 12px;
	background: var(--card);
	color: var(--ink9);
	font: inherit;
	font-size: 14.5px;
	outline: none;
}
.jv-input:focus {
	border-color: var(--accent);
}
.jv-menu-error {
	margin-top: 6px;
	font-size: 12px;
	font-weight: 500;
	color: var(--red);
}
.jv-menu-actions {
	display: flex;
	gap: 10px;
	margin-top: 12px;
}
.jv-btn {
	flex: 1;
	height: 46px;
	border: 0;
	border-radius: 12px;
	font: inherit;
	font-size: 15px;
	font-weight: 600;
	cursor: pointer;
}
.jv-btn.is-primary {
	background: var(--accent-solid);
	color: #fff;
}
.jv-btn.is-ghost {
	border: 1px solid var(--border2);
	background: var(--card);
	color: var(--ink8);
}
.jv-btn:disabled {
	opacity: 0.55;
}
.jv-waiting-card {
	border: 1px solid var(--border2);
	border-radius: 12px;
	background: var(--card);
	padding: 14px;
	margin: 10px 0;
	font-size: 13px;
	overflow-wrap: anywhere;
}
.jv-waiting-card strong {
	color: var(--ink9);
}
.jv-waiting-card p,
.jv-waiting-card ul {
	color: var(--ink6);
	line-height: 1.5;
	margin: 8px 0;
	white-space: pre-wrap;
}
.jv-waiting-card .jv-btn {
	padding: 0 12px;
	margin: 6px 6px 0 0;
	font-size: 13px;
}
.jv-safety-update {
	border: 1px solid var(--border2);
	border-radius: 12px;
	background: var(--card);
	padding: 14px;
	margin: 10px 0;
	color: var(--ink8);
}
.jv-safety-update strong {
	color: var(--ink9);
}
.jv-safety-update p {
	margin: 8px 0;
	line-height: 1.5;
}
.jv-safety-update .jv-btn {
	max-width: 140px;
	padding: 0 12px;
}
</style>
