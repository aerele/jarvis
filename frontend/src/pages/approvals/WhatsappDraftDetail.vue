<template>
	<div :aria-busy="loading || busy !== null ? 'true' : 'false'">
		<!-- One draft that a WhatsApp message asked for, in the board's right pane: what
		     will be saved, and the exact reply that goes out with it. Text interpolation
		     only: the values are model-derived. -->
		<div v-if="loading" class="flex justify-start">
			<JvSpinner label="Loading the draft…" />
		</div>

		<div v-else-if="loadError" role="alert" class="flex items-center gap-3 text-sm">
			<span class="text-ink-red-5">{{ loadError }}</span>
			<Button variant="subtle" size="sm" label="Try again" @click="load" />
		</div>

		<template v-else-if="rec">
			<p class="text-p-sm text-ink-gray-7">
				You asked for this on WhatsApp. Nothing is saved or sent until you approve it.
			</p>

			<section v-if="part" class="mt-4" aria-label="Draft">
				<div class="text-base font-medium text-ink-gray-9">{{ part.party }}</div>
				<div class="mt-2 overflow-x-auto">
					<table class="w-full text-sm text-ink-gray-8">
						<thead class="border-b text-ink-gray-6">
							<tr>
								<th scope="col" class="py-1.5 pr-3 text-left font-normal">Item</th>
								<th scope="col" class="px-3 py-1.5 text-right font-normal">Qty</th>
								<th scope="col" class="px-3 py-1.5 text-right font-normal">
									Rate
								</th>
								<th scope="col" class="py-1.5 pl-3 text-right font-normal">
									Amount
								</th>
							</tr>
						</thead>
						<tbody>
							<tr v-for="(row, i) in part.items" :key="i" class="border-b">
								<td class="py-2 pr-3">{{ row.item }}</td>
								<td class="whitespace-nowrap px-3 py-2 text-right">
									{{ row.qty }}
								</td>
								<td class="whitespace-nowrap px-3 py-2 text-right">
									{{ row.rate }}
								</td>
								<td class="whitespace-nowrap py-2 pl-3 text-right">
									{{ row.amount }}
								</td>
							</tr>
						</tbody>
						<tfoot v-if="part.total">
							<tr v-for="(charge, i) in part.charges || []" :key="i">
								<th
									scope="row"
									colspan="3"
									class="py-1.5 pr-3 text-left font-normal"
								>
									{{ charge.label }}
								</th>
								<td class="whitespace-nowrap py-1.5 pl-3 text-right">
									{{ charge.amount }}
								</td>
							</tr>
							<tr class="font-medium text-ink-gray-9">
								<th scope="row" colspan="3" class="py-2 pr-3 text-left">Total</th>
								<td class="whitespace-nowrap py-2 pl-3 text-right">
									{{ part.total }}
								</td>
							</tr>
						</tfoot>
					</table>
				</div>
			</section>

			<div class="mt-4">
				<PendingCard v-if="card" :card="card" details="" />
				<div v-else class="text-base text-ink-gray-8">{{ rec.summary }}</div>
			</div>

			<div v-if="part" class="mt-4">
				<FormControl
					v-if="rec.can_act"
					v-model="reply"
					type="textarea"
					:rows="7"
					:maxlength="MAX_REPLY"
					:label="'WhatsApp reply to +' + part.to"
					:disabled="busy !== null"
				/>
				<template v-else>
					<div class="text-xs text-ink-gray-6">WhatsApp reply to +{{ part.to }}</div>
					<p class="mt-1 whitespace-pre-wrap text-p-base text-ink-gray-8">
						{{ part.reply }}
					</p>
				</template>
			</div>

			<div v-if="!rec.can_act" class="mt-3 text-sm text-ink-gray-7" role="status">
				{{ statusLine(rec) }}
			</div>

			<div class="mt-4 flex flex-wrap items-center gap-2">
				<template v-if="rec.can_act">
					<Button
						variant="solid"
						label="Create draft and send reply"
						:loading="busy === 'approve'"
						:disabled="busy !== null || !reply.trim()"
						@click="decide('approve')"
					/>
					<Button
						variant="ghost"
						theme="red"
						label="Reject"
						:loading="busy === 'reject'"
						:disabled="busy !== null"
						@click="decide('reject')"
					/>
				</template>
				<Button
					v-if="rec.conversation"
					variant="subtle"
					label="Open chat"
					:aria-label="'Open chat: ' + (rec.conversation_title || 'the conversation')"
					:disabled="busy !== null"
					@click="router.push('/c/' + rec.conversation)"
				/>
			</div>
			<div v-if="notice" role="alert" class="mt-2 text-sm text-ink-red-5">{{ notice }}</div>
		</template>
	</div>
</template>

<script setup>
import { ref, computed, onMounted } from "vue";
import { useRouter } from "vue-router";
import { Button, FormControl, toast } from "frappe-ui";
import PendingCard from "@/components/PendingCard.vue";
import JvSpinner from "@/components/JvSpinner.vue";
import { decideWhatsappDraft, getPendingAction } from "@/api/approvals";
import { errMessage, escapeHtml } from "@/lib/errors";
import { isChatSettled } from "@/lib/chatCardActions";
import {
	MAX_REPLY,
	refusalMessage,
	replyKind,
	replyLine,
	statusLine,
} from "@/lib/whatsappDraftActions";

const props = defineProps({
	name: { type: String, required: true },
	// A callback, not an emit: Vue drops an unmounted instance's emits, and switching
	// rows mid-decision unmounts this detail.
	onDecided: { type: Function, default: null },
});
const decided = (res) => props.onDecided && props.onDecided(res);
const router = useRouter();

const rec = ref(null);
const reply = ref("");
const loading = ref(true);
const loadError = ref("");
const busy = ref(null); // "approve" | "reject" | null
const notice = ref("");

const card = computed(() => {
	const c = rec.value?.card;
	return c && typeof c === "object" && c.kind ? c : null;
});
const part = computed(() => rec.value?.card?.whatsapp || null);

let req = 0; // monotonic: a stale load never overwrites a newer one
async function load() {
	const id = ++req;
	loading.value = !rec.value;
	loadError.value = "";
	try {
		const res = await getPendingAction(props.name);
		if (id !== req) return;
		rec.value = res || null;
		reply.value = part.value?.reply || "";
	} catch (e) {
		if (id !== req) return;
		loadError.value = errMessage(e, "This draft could not be loaded.");
	} finally {
		if (id === req) loading.value = false;
	}
}

async function decide(action) {
	if (busy.value !== null || !rec.value) return;
	busy.value = action;
	notice.value = "";
	try {
		const res = (await decideWhatsappDraft(props.name, action, reply.value)) || {};
		if (res.ok) {
			report(action, res);
			decided(res);
		} else if (isChatSettled(res)) {
			toast.error(escapeHtml(refusalMessage(res)));
			decided(res);
		} else {
			notice.value = refusalMessage(res);
		}
	} catch (e) {
		notice.value = errMessage(e);
	} finally {
		busy.value = null;
	}
}

function report(action, res) {
	if (action === "reject") return toast.success("Rejected. Nothing was saved or sent.");
	const kind = replyKind(res.reply_status);
	toast[kind](replyLine(res.reply_status));
}

// The board calls this when the card leaves its rail. Never over a decision in flight or
// a reply the person is editing.
function refresh() {
	const edited = rec.value?.can_act && reply.value !== (part.value?.reply || "");
	if (busy.value === null && !edited) load();
}

onMounted(load);
defineExpose({ refresh });
</script>
