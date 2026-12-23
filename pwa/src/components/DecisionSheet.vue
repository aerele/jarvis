<script setup>
import { computed, ref, watch } from "vue";
import { renderMarkdown } from "@shared/markdown.js";
import {
	failureReferenceOf,
	pendingCardOf,
	pendingExpiry,
	personError,
} from "@shared/lib/actionSummary.js";
import { denyOutcome } from "../lib/denyOutcome.js";
import { keptCardMessage, settledReasonMessage } from "../lib/keptCard.js";
import Sheet from "./Sheet.vue";
import { haptic } from "../lib/haptics";
import PendingCard from "./PendingCard.vue";
import FailureReference from "./FailureReference.vue";
import * as api from "../api";
import { agentName } from "@/branding";
import { printableTool } from "@shared/lib/toolLabels.js";

// Approve / deny a parked write.
//
// Approve calls confirm_tool with the one-time token — the ONLY path that runs
// the parked call. Deny calls dismiss_tool (P0c): it consumes the token,
// leaves a durable "discarded" receipt chip, and fires no agent turn, exactly
// like the desktop SPA's Discard button. It sits behind a lightweight native
// confirm ("Discard this action?") - a mis-tap must not silently veto a write
// the user meant to approve. The native app puts a biometric prompt in front
// of approve; the browser has no equivalent it can trust, and this surface is
// already behind the Frappe session, so the confirmation itself is the gate.
const props = defineProps({
	action: { type: Object, default: null },
	// The parent increments this whenever the visible conversation changes.
	// Capture it with an RPC so late callbacks cannot settle a different view.
	viewGeneration: { type: Number, default: 0 },
	// PR-1: true while the parent reply is still streaming. A card is parked
	// mid-turn, so Approve/Deny stay disabled until the parent turn settles (the
	// SPA gates the same way via convStreaming) - a confirm must not run a
	// continuation turn concurrently with the reply that parked it.
	streaming: { type: Boolean, default: false },
});
// "busy" (P0c): true while EITHER Approve or Deny has an RPC in flight, so the
// parent can exclude this card's token from its pending-list resync while it
// settles (see ChatView.vue's inflightToken) - a stale resync must not
// resurrect a card the user just acted on.
const emit = defineEmits(["close", "resolved", "settled", "busy"]);

const state = ref("review"); // review | busy | approved | denied | cancelled
const error = ref("");
// A failed confirmation's own id, for support (the bench's error.reference).
const reference = ref("");
// Which of the two approve buttons is in flight, so a runnable card's pair
// (Step-by-step / Approve & run) can each show their OWN busy state instead of
// `state === "busy"` alone leaving both looking identical (P1, skill
// approve-and-run, §3.5).
const approveMode = ref("step"); // "step" | "run"

// Fresh card or fresh chat view → fresh sheet. The generation check matters
// when a user returns to A after A → B: a late A RPC must not change the new
// A sheet, even if it happens to use the same token.
watch(
	() => [props.action?.token, props.action?.conversation, props.viewGeneration],
	() => {
		state.value = "review";
		error.value = "";
		reference.value = "";
	}
);

const summary = computed(
	() => props.action?.summary || props.action?.tool || "Approve this change"
);

// F9: the server-built "what will change" card (null -> fall back to previewHtml).
const card = computed(() => pendingCardOf({ preview: props.action?.preview }));
// A new routine is only proposed: it is saved on its steps page in the full app, never here.
const reviewHref = computed(() => {
	const c = card.value;
	const token = props.action?.token;
	if (c?.kind !== "routine" || c.action !== "propose" || !c.agent || !token) return "";
	const agent = encodeURIComponent(c.agent);
	return `/jarvis/agents/${agent}/routines/new?proposal=${encodeURIComponent(token)}`;
});
// Raw dry-run JSON for the card's Details expander; empty for described-intent
// previews or when there is no dry-run doc.
const rawDetails = computed(() => {
	const pv = props.action?.preview;
	if (!pv || typeof pv === "string" || pv.described || pv.would == null) return "";
	return typeof pv.would === "string" ? pv.would : JSON.stringify(pv.would, null, 2);
});
// F15: the server's wall-clock expiry (epoch seconds) for this parked token.
const expired = computed(() => pendingExpiry(props.action?.expires_at, Date.now()).expired);

function closeSheet() {
	// A safety update has already spent the server-side confirmation. Keep the
	// terminal explanation open until the person acknowledges it, then remove
	// the card locally. A bare close during normal review still only closes the
	// sheet and keeps a live card available.
	if (state.value === "cancelled" && props.action?.token) {
		emit(
			"resolved",
			props.action.token,
			"cancelled",
			props.action.conversation,
			props.viewGeneration
		);
		return;
	}
	emit("close", props.action?.token, props.action?.conversation, props.viewGeneration);
}

function actionIsCurrent(token, conversation, generation) {
	return (
		props.action?.token === token &&
		props.action?.conversation === conversation &&
		props.viewGeneration === generation
	);
}

// The preview is either a ready-made string or {note, would} — `described` means
// the note already says it all and the payload dump would just be noise.
const previewHtml = computed(() => {
	const pv = props.action?.preview;
	if (!pv) return "";
	if (typeof pv === "string") return renderMarkdown(pv);
	const parts = [];
	if (pv.note) parts.push(pv.note);
	if (!pv.described && pv.would != null) {
		const body = typeof pv.would === "string" ? pv.would : JSON.stringify(pv.would, null, 2);
		parts.push("```\n" + body + "\n```");
	}
	return parts.length ? renderMarkdown(parts.join("\n\n")) : "";
});

// P0c: Deny used to be a pure client-side dismiss (no endpoint, "let the
// token expire" - see the file comment's history). It now calls dismiss_tool,
// the same RPC the desktop SPA's Discard button uses, behind a lightweight
// native confirm so a mis-tap can't silently veto a write the user meant to
// approve.
// Feel the outcome of a decision, not the tap: approved, discarded, or failed.
watch(state, (now, before) => {
	if (before !== "busy") return;
	if (now === "approved") haptic("success");
	else if (now === "denied") haptic("tap");
	else if (error.value) haptic("warn");
});

async function deny() {
	if (state.value === "busy" || props.streaming) return;
	const token = props.action?.token;
	const conversation = props.action?.conversation;
	const generation = props.viewGeneration;
	if (!token) return;
	if (!window.confirm("Discard this action?")) return;
	error.value = "";
	state.value = "busy";
	emit("busy", true, token, conversation, generation);
	try {
		const r = await api.dismissTool(token, conversation);
		const outcome = denyOutcome(r);
		// Match Approve's close-migration path. A direct Deny can receive the
		// terminal safety response too; exclude its token before the in-flight
		// guard clears, then leave only the cancellation Done control visible.
		if (outcome.state === "cancelled") emit("settled", token, conversation, generation);
		if (actionIsCurrent(token, conversation, generation)) {
			state.value = outcome.state;
			error.value = outcome.error;
		}
		if (outcome.resolved) emit("resolved", token, outcome.resolved, conversation, generation);
	} catch (e) {
		if (actionIsCurrent(token, conversation, generation)) {
			error.value = e?.message || "Couldn't discard this action.";
			state.value = "review";
		}
	} finally {
		emit("busy", false, token, conversation, generation);
	}
}

// mode "step" (default, low-friction): confirmTool, exactly as before - this
// is what a plain card's single Approve button, and a runnable card's own
// Step-by-step button, both call. mode "run" (deliberate, only offered when
// the card's approve_run is true): approveAndRun, the sibling endpoint that
// ALSO opens the armed skill's uninterrupted run. Same {ok,...}/
// InvalidConfirmation/storage-unavailable envelope either way, so this one
// function covers both without the two paths drifting in what a failure looks
// like to the user.
async function approve(mode = "step") {
	if (state.value === "busy" || props.streaming) return;
	const token = props.action?.token;
	const conversation = props.action?.conversation;
	const generation = props.viewGeneration;
	if (!token) return;
	error.value = "";
	reference.value = "";
	state.value = "busy";
	approveMode.value = mode;
	emit("busy", true, token, conversation, generation);
	try {
		const r =
			mode === "run"
				? await api.approveAndRun(token, conversation)
				: await api.confirmTool(token, conversation);
		if (r && r.ok === false) {
			const kept = keptCardMessage(r);
			if (kept) {
				if (actionIsCurrent(token, conversation, generation)) {
					error.value = kept;
					state.value = "review";
				}
				return;
			}
			// A safety update cancels the token before any action runs. It is a
			// terminal result, not a retryable approval failure. Keep the sheet
			// open so the person sees that no action ran before its card is removed.
			// Tell the parent first: the finally block clears its in-flight guard,
			// and a stale transcript row must not re-create this spent card while
			// the terminal explanation is still open or after Done.
			if (r.reason_code === "safety_update") {
				emit("settled", token, conversation, generation);
				if (actionIsCurrent(token, conversation, generation)) {
					error.value = settledReasonMessage(r);
					state.value = "cancelled";
				}
				return;
			}
			// The token is single-use and short-lived: a stale card must say so
			// rather than look like a failure the user can retry.
			if (r.error?.type === "InvalidConfirmation") {
				// A settled card (keptCardMessage returned "") still carrying a
				// specific reason_code (stale/target_missing/tampered/unverifiable)
				// says why. Only a bare legacy token (no reason_code at all) gets
				// the opaque guess: use the card's own wall-clock expiry (F15).
				const settledReason = settledReasonMessage(r);
				if (actionIsCurrent(token, conversation, generation)) {
					error.value =
						settledReason ||
						(pendingExpiry(props.action?.expires_at, Date.now()).expired
							? `This confirmation expired. Tell ${agentName} the action again to retry it.`
							: `Couldn't confirm. It may have been handled elsewhere. Refresh, or ask ${agentName} to try again.`);
					state.value = "review";
				}
				emit("resolved", token, "expired", conversation, generation);
				return;
			}
			// The person's words for a refusal written for the model (error.person_message).
			if (actionIsCurrent(token, conversation, generation)) {
				error.value =
					personError(r.error).message || r.reason || "Couldn't run this action.";
				reference.value = failureReferenceOf(r);
				state.value = "review";
			}
			return;
		}
		if (actionIsCurrent(token, conversation, generation)) state.value = "approved";
		emit("resolved", token, "approved", conversation, generation);
	} catch (e) {
		if (actionIsCurrent(token, conversation, generation)) {
			error.value = e?.message || "Couldn't run this action.";
			state.value = "review";
		}
	} finally {
		emit("busy", false, token, conversation, generation);
	}
}
</script>

<template>
	<Sheet :open="!!props.action" @close="closeSheet">
		<div v-if="props.action" class="jv-dsheet">
			<div
				v-if="state === 'approved' || state === 'denied' || state === 'cancelled'"
				class="jv-dresult"
			>
				<div class="jv-dresult-icon" :class="state === 'approved' ? 'is-ok' : 'is-no'">
					<svg
						v-if="state === 'approved'"
						viewBox="0 0 24 24"
						width="34"
						height="34"
						fill="none"
						stroke="currentColor"
						stroke-width="2.4"
						stroke-linecap="round"
						stroke-linejoin="round"
					>
						<path d="M20 6 9 17l-5-5" />
					</svg>
					<svg
						v-else
						viewBox="0 0 24 24"
						width="32"
						height="32"
						fill="none"
						stroke="currentColor"
						stroke-width="2.4"
						stroke-linecap="round"
					>
						<path d="M18 6 6 18M6 6l12 12" />
					</svg>
				</div>
				<div class="jv-dresult-title">
					{{
						state === "approved"
							? "Approved"
							: state === "cancelled"
							? "Confirmation cancelled"
							: "Denied"
					}}
				</div>
				<div class="jv-dresult-sub">
					{{
						state === "approved"
							? `${agentName} is running the action now. You'll see the result in the thread.`
							: state === "cancelled"
							? error
							: `The change was rejected. ${agentName} won't run this action.`
					}}
				</div>
				<button class="jv-btn is-primary" @click="closeSheet">Done</button>
			</div>

			<template v-else>
				<div class="jv-dbody">
					<div class="jv-dtags">
						<span class="jv-dtag">NEEDS APPROVAL</span>
						<span class="jv-dtool">{{ printableTool(props.action.tool) }}</span>
					</div>
					<div class="jv-dsummary">{{ summary }}</div>
					<PendingCard
						v-if="card"
						:card="card"
						:details="rawDetails"
						:item-id="action?.token || ''"
						class="jv-dcard"
					/>
					<div v-else-if="previewHtml" class="jv-dpreview" v-html="previewHtml" />
					<div v-if="expired" class="jv-dexpired">
						This confirmation expired. Tell {{ agentName }} the action again to retry
						it.
					</div>
					<div v-if="error" class="jv-derror">
						{{ error }}
						<FailureReference :id="reference" />
					</div>
					<div v-if="props.streaming" class="jv-dnote">
						Waiting for the reply to finish before this can run…
					</div>
				</div>

				<div class="jv-dactions" :class="{ 'jv-dactions--run': card?.approve_run }">
					<button
						class="jv-btn is-ghost"
						:disabled="state === 'busy' || props.streaming"
						@click="deny"
					>
						{{ card?.kind === "login_request" ? "Not now" : "Deny" }}
					</button>
					<!-- Step-by-step stays the plain, low-friction confirm - same call as
					     a non-runnable card's Approve, just relabeled when a plan is on
					     offer (D-TRIGGER). Default focus, never Approve & run. -->
					<a v-if="reviewHref" class="jv-btn is-primary jv-dapprove" :href="reviewHref"
						>Review steps</a
					>
					<button
						v-else-if="card?.kind !== 'login_request'"
						class="jv-btn is-primary jv-dapprove"
						:disabled="state === 'busy' || expired || props.streaming"
						@click="approve('step')"
					>
						<span
							v-if="state === 'busy' && approveMode !== 'run'"
							class="jv-spinner"
						/>
						<span v-else>{{ card?.approve_run ? "Step-by-step" : "Approve" }}</span>
					</button>
				</div>
				<!-- Approve & run: the deliberate, open-ended choice - its own row
				     below the default Deny/Step-by-step pair, amber-accented (clear,
				     not alarming), never the default focus. -->
				<div v-if="card?.approve_run" class="jv-drun-row">
					<button
						class="jv-btn is-run jv-drunbtn"
						aria-describedby="jv-drun-note"
						:disabled="state === 'busy' || expired || props.streaming"
						@click="approve('run')"
					>
						<span
							v-if="state === 'busy' && approveMode === 'run'"
							class="jv-spinner"
						/>
						<span v-else>▶ Approve &amp; run</span>
					</button>
					<p id="jv-drun-note" class="jv-drun-note">
						Runs the rest of this request without asking. Delete, cancel and amend
						still ask.
					</p>
				</div>
			</template>
		</div>
	</Sheet>
</template>

<style scoped>
.jv-dsheet {
	display: flex;
	flex-direction: column;
	min-height: 0;
}
.jv-dbody {
	flex: 1;
	min-height: 0;
	overflow-y: auto;
	padding: 6px 20px 12px;
}
.jv-dtags {
	display: flex;
	align-items: center;
	gap: 8px;
	margin-bottom: 8px;
}
.jv-dtag {
	padding: 2px 7px;
	border-radius: 5px;
	background: var(--amber);
	color: #fff;
	font-size: 10px;
	font-weight: 600;
}
.jv-dtool {
	font-size: 10.5px;
	font-weight: 600;
	letter-spacing: 0.5px;
	text-transform: uppercase;
	color: var(--ink5);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jv-dsummary {
	font-size: 19px;
	font-weight: 600;
	line-height: 1.3;
	letter-spacing: -0.2px;
	color: var(--ink9);
}
.jv-dpreview {
	margin-top: 12px;
	font-size: 13px;
	line-height: 1.5;
	color: var(--ink7);
}
.jv-dpreview :deep(pre) {
	display: block;
	max-width: 100%;
	overflow-x: auto;
	padding: 10px;
	border-radius: 8px;
	background: var(--card2);
	font-size: 12px;
}
.jv-dcard {
	margin-top: 12px;
}
.jv-dexpired {
	margin-top: 12px;
	padding: 11px;
	border-radius: 10px;
	background: var(--card2);
	color: var(--ink5);
	font-size: 12.5px;
	line-height: 1.45;
}
.jv-derror {
	margin-top: 12px;
	padding: 11px;
	border-radius: 10px;
	background: var(--red-bg);
	color: var(--red);
	font-size: 12.5px;
	line-height: 1.4;
}
.jv-dactions {
	display: flex;
	gap: 10px;
	flex: none;
	padding: 12px 20px 16px;
	border-top: 1px solid var(--border);
}
/* A runnable card adds the Approve & run row right below - tighten this row's
   own bottom padding so the two read as one connected action block. */
.jv-dactions--run {
	padding-bottom: 6px;
}
.jv-drun-row {
	flex: none;
	padding: 0 20px 16px;
}
.jv-drunbtn {
	width: 100%;
}
.jv-drun-note {
	margin: 8px 0 0;
	font-size: 12px;
	line-height: 1.4;
	color: var(--ink5);
	text-align: center;
}
.jv-btn.is-run {
	background: var(--amber-bg);
	color: var(--amber);
	border: 1px solid var(--amber);
}
.jv-btn {
	height: 48px;
	padding: 0 18px;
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
	width: 96px;
	flex: none;
	border: 1px solid var(--border2);
	background: var(--card);
	color: var(--ink8);
}
.jv-dapprove {
	flex: 1;
	display: grid;
	place-items: center;
}
.jv-btn:disabled {
	opacity: 0.6;
}
.jv-dresult {
	display: flex;
	flex-direction: column;
	align-items: center;
	gap: 14px;
	padding: 34px 26px 26px;
	text-align: center;
}
.jv-dresult-icon {
	display: grid;
	place-items: center;
	width: 70px;
	height: 70px;
	border-radius: 999px;
}
.jv-dresult-icon.is-ok {
	background: var(--green-bg);
	color: var(--green);
}
.jv-dresult-icon.is-no {
	background: var(--red-bg);
	color: var(--red);
}
.jv-dresult-title {
	font-size: 18px;
	font-weight: 600;
	color: var(--ink9);
}
.jv-dresult-sub {
	font-size: 13.5px;
	line-height: 1.5;
	color: var(--ink5);
}
.jv-dresult .jv-btn {
	align-self: stretch;
	margin-top: 6px;
}
.jv-spinner {
	width: 18px;
	height: 18px;
	border-radius: 50%;
	border: 2px solid rgba(255, 255, 255, 0.35);
	border-top-color: #fff;
	animation: jv-spin 0.7s linear infinite;
}
@keyframes jv-spin {
	to {
		transform: rotate(360deg);
	}
}
</style>
