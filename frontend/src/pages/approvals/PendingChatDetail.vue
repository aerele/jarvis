<template>
	<div :aria-busy="loading || busy !== null ? 'true' : 'false'">
		<!-- One chat action card, in the board's right pane: the card the chat shows
		     (PendingCard, text interpolation only - the values are model-derived),
		     decided with the chat's own Confirm / Discard. Only its owner sees it (D1). -->
		<div v-if="loading" class="flex justify-start">
			<JvSpinner label="Loading the proposed action…" />
		</div>

		<div v-else-if="loadError" role="alert" class="flex items-center gap-3 text-sm">
			<span class="text-ink-red-5">{{ loadError }}</span>
			<Button variant="subtle" size="sm" label="Try again" @click="load" />
		</div>

		<template v-else-if="rec">
			<section
				v-if="safetyUpdateNotice"
				class="mt-3 text-sm text-ink-gray-7"
				role="status"
				aria-live="polite"
				aria-label="Action cancelled"
			>
				<p>{{ safetyUpdateNotice }}</p>
				<Button class="mt-3" variant="solid" label="Done" @click="dismissSafetyUpdate" />
			</section>

			<template v-else-if="!dismissedSafetyUpdate">
				<p class="text-sm text-ink-gray-6">
					Jarvis proposed this in
					<span class="font-medium text-ink-gray-8">{{
						rec.conversation_title || "a chat"
					}}</span>
					and runs it only once you confirm.
				</p>

				<div class="mt-3">
					<PendingCard v-if="card" :card="card" details="" />
					<div v-else class="text-base text-ink-gray-8">
						{{ rec.summary || printableTool(rec.tool) }}
					</div>
				</div>

				<div v-if="!rec.can_act" class="mt-3 text-sm text-ink-gray-6" role="status">
					{{ closedText }}
				</div>
				<FailureReference v-if="rec.status === 'Failed'" :id="rec.name" />

				<div class="mt-4 flex flex-wrap items-center gap-2">
					<template v-if="canAct">
						<!-- A new routine is only proposed: it is saved on its page, never here. -->
						<Button
							v-if="reviewRoute"
							variant="solid"
							label="Review steps"
							data-review-steps
							:disabled="busy !== null"
							:route="reviewRoute"
						/>
						<Button
							v-else
							variant="solid"
							:theme="view.danger ? 'red' : 'gray'"
							:label="view.primary"
							:loading="busy === 'confirm'"
							:disabled="busy !== null"
							@click="decide('confirm')"
						/>
						<Button
							variant="ghost"
							:label="view.ghost || 'Cancel'"
							:loading="busy === 'discard'"
							:disabled="busy !== null"
							@click="decide('discard')"
						/>
					</template>
					<Button
						v-if="rec.conversation"
						variant="subtle"
						label="Open chat"
						:aria-label="
							'Open chat: ' + (rec.conversation_title || 'the conversation')
						"
						:disabled="busy !== null"
						@click="openChat"
					/>
				</div>
				<div v-if="notice" role="alert" class="mt-2 text-sm text-ink-red-5">
					{{ notice }}
				</div>
			</template>
		</template>
	</div>
</template>

<script setup>
// Detail + decision for one chat action card on the Approval Board (PR-3c). The
// board adds no decide path of its own: Confirm / Discard call confirm_tool /
// dismiss_tool exactly as the chat does, so the server re-checks everything and
// the chat continues after a Confirm. The words live in lib/chatCardActions.
import { approvalViewOf } from "@/lib/approvalCardView";
import { proposalRoute } from "@/lib/routineProposal";
import { printableTool } from "@/lib/toolLabels";
import { ref, computed, onMounted, onBeforeUnmount } from "vue";
import { useRouter } from "vue-router";
import { Button, toast } from "frappe-ui";
import PendingCard from "@/components/PendingCard.vue";
import JvSpinner from "@/components/JvSpinner.vue";
import FailureReference from "@/components/FailureReference.vue";
import { getPendingAction } from "@/api/approvals";
import { confirmTool, dismissTool } from "@/api";
import { errMessage, escapeHtml } from "@/lib/errors";
import {
	chatOutcomeMessage,
	chatRefusalMessage,
	chatStatusLine,
	isChatSettled,
} from "@/lib/chatCardActions";

const props = defineProps({
	name: { type: String, required: true },
	// Called with each settled answer. A callback, not an emit: Vue drops an unmounted
	// instance's emits, and switching rows mid-decision unmounts this detail.
	onDecided: { type: Function, default: null },
});
const decided = (res) => props.onDecided && props.onDecided(res);
const router = useRouter();

const rec = ref(null);
const loading = ref(true);
const loadError = ref("");
const busy = ref(null); // "confirm" | "discard" | null
const notice = ref("");
const dismissedSafetyUpdate = ref(false);
const SAFETY_UPDATE_COPY =
	"This confirmation was cancelled during an agent safety update. Submit the action again if it is still needed.";

// Only a plain object with a kind renders as a card; anything else is the summary line.
const card = computed(() => {
	const c = rec.value && rec.value.card;
	return rec.value?.pending_card_safe === true && c && typeof c === "object" && c.kind
		? c
		: null;
});
const view = computed(() =>
	approvalViewOf(card.value, { tool: rec.value?.tool, summary: rec.value?.summary })
);
const canAct = computed(() => rec.value?.can_act && rec.value?.pending_card_safe === true);
const reviewRoute = computed(() => proposalRoute(card.value, rec.value?.name));
const closedText = computed(() => chatStatusLine(rec.value));
// A fenced read can turn a durable Pending row into a terminal safety receipt.
// This surface must not keep its old Confirm/Discard wording or controls around it.
const safetyUpdateNotice = computed(() => {
	if (
		dismissedSafetyUpdate.value ||
		rec.value?.pending_card_safe === true ||
		rec.value?.reason_code !== "safety_update"
	)
		return "";
	return rec.value?.reason || SAFETY_UPDATE_COPY;
});

let req = 0; // monotonic: a stale load never overwrites a newer one
let alive = true;
async function load() {
	const id = ++req;
	loading.value = !rec.value;
	loadError.value = "";
	try {
		const res = await getPendingAction(props.name);
		if (id !== req) return;
		rec.value = res || null;
	} catch (e) {
		if (id !== req) return;
		loadError.value = errMessage(e, "This action could not be loaded.");
	} finally {
		if (id === req) loading.value = false;
	}
}

async function decide(action) {
	if (busy.value !== null || !rec.value) return;
	busy.value = action;
	notice.value = "";
	try {
		const send = action === "confirm" ? confirmTool : dismissTool;
		const res = (await send(props.name, rec.value.conversation, "board")) || {};
		if (res.ok) {
			toast.success(escapeHtml(chatOutcomeMessage(res, action)));
			decided(res);
			return;
		}
		// A direct Confirm or Discard can race the close migration. Its token is
		// terminal and must not leave this board detail on the generic retry path.
		// Keep the standard Done-only notice here until the person acknowledges it;
		// then the board removes only this selected row and leaves other cards alone.
		if (res.reason_code === "safety_update") {
			// A row switch unmounts this detail. There is then no person left to
			// press Done here, so settle the old selected row through its key-bound
			// callback instead of leaving a terminal token in the board lane.
			if (!alive) {
				decided(res);
				return;
			}
			rec.value = {
				...rec.value,
				status: "Cancelled",
				can_act: 0,
				pending_card_safe: false,
				reason_code: "safety_update",
				reason: res.error?.message || SAFETY_UPDATE_COPY,
			};
			return;
		}
		const message = chatRefusalMessage(res);
		if (isChatSettled(res)) {
			toast.error(escapeHtml(message));
			decided(res);
			return;
		}
		notice.value = message;
	} catch (e) {
		notice.value = errMessage(e);
	} finally {
		busy.value = null;
	}
}

function openChat() {
	const conversation = rec.value && rec.value.conversation;
	if (!conversation) return;
	router.push(
		rec.value.origin_page === "dashboards"
			? { name: "DashboardsPage", query: { conversation } }
			: "/c/" + conversation
	);
}

function dismissSafetyUpdate() {
	if (!safetyUpdateNotice.value) return;
	dismissedSafetyUpdate.value = true;
	// This is a local terminal receipt, not a second decision RPC. Tell the board
	// to remove the selected stale row if it still has one.
	decided({
		ok: false,
		pa_status: rec.value?.status || "",
		reason_code: "safety_update",
		outcome: "cancelled",
	});
}

// The board calls this when the card leaves its rail: show the settled status, but
// never over a decision in flight.
function refresh() {
	if (busy.value === null) load();
}

onMounted(load);
onBeforeUnmount(() => {
	alive = false;
});
defineExpose({ refresh });
</script>
