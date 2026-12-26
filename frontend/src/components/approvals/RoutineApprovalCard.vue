<script setup>
// The one approval card of a routine run, in every state: waiting for the answer (tick table,
// Approve n changes, Reject all), blocked, being made, made (per change), rejected, ended, answered
// in Telegram. It sits in the Approval Board and in the agent's chat. The frame is the chat
// ApprovalCard look (grey header band, white body), the table is the RecordsCard tick table.
// Everything in `card` comes from an agent: it is shown as text only, never as HTML.
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { Badge, Button, Checkbox, FeatherIcon, toast } from "frappe-ui";
import { getApprovalCard, decideRoutineCard } from "@/api/approvals";
import { runRoutineNow } from "@/api/agentsFramework";
import { errHtml } from "@/lib/errors";
import {
	approveLabel,
	endsLabel,
	failedCount,
	hasWhy,
	isLong,
	leaveOutOf,
	recordHref,
	resultTitle,
	titleOf,
	toggled,
	whenWords,
} from "@/lib/routineCard";

const props = defineProps({ card: { type: Object, required: true } });
const emit = defineEmits(["decided"]);

const POLL_MS = 3000;
const POLL_MAX_MS = 5 * 60 * 1000;

const current = ref(props.card);
const ticked = ref(new Set((props.card.changes || []).map((c) => c.index)));
const deciding = ref(false);

watch(
	() => props.card,
	(card) => {
		const fresh = card.request !== current.value.request;
		current.value = card;
		if (fresh) ticked.value = new Set((card.changes || []).map((c) => c.index));
	}
);

const changes = computed(() => current.value.changes || []);
const showWhy = computed(() => hasWhy(current.value));
const hasOutcome = computed(() => changes.value.some((c) => ["made", "failed"].includes(c.state)));
const phase = computed(() => {
	const c = current.value;
	if (c.busy) return "busy";
	if (c.status === "Pending" && c.open) return "open";
	if (c.status === "Approved") return hasOutcome.value ? "made" : "approved";
	if (c.status === "Rejected") return "rejected";
	if (c.status === "Dismissed") return "ended";
	return "closed";
});

const title = computed(() =>
	phase.value === "made" ? resultTitle(current.value) : titleOf(current.value)
);
const badge = computed(() => {
	const failed = failedCount(current.value);
	switch (phase.value) {
		case "open":
			return { label: "Waiting for you", theme: "orange" };
		case "busy":
			return { label: "Making the changes", theme: "blue" };
		case "made":
			return failed
				? { label: `${failed} failed`, theme: "red" }
				: { label: "Done", theme: "green" };
		case "approved":
			return { label: "Approved", theme: "green" };
		case "rejected":
			return { label: "Rejected", theme: "gray" };
		case "ended":
			return { label: "Ended", theme: "gray" };
		default:
			return null;
	}
});

const count = computed(() => ticked.value.size);
const endsText = computed(() => endsLabel(current.value));
const there = computed(() => (current.value.answered_on === "Telegram" ? " in Telegram" : ""));
const atText = computed(() => {
	const w = whenWords(current.value.decided_at).replace(/^today /, "");
	return w ? ` ${w}` : "";
});
const answeredLine = computed(() => {
	const verb = current.value.status === "Rejected" ? "rejected" : "approved";
	return `You ${verb} this${there.value}${atText.value}.`;
});
const endedLine = computed(
	() => current.value.ended || "Nobody answered in 24 hours, so nothing changed."
);
const canApprove = computed(() => !current.value.blocked && count.value > 0 && !deciding.value);

function onTick(c, on) {
	if (deciding.value) return;
	ticked.value = toggled(changes.value, ticked.value, c.index, !!on);
}

function tickAll() {
	if (deciding.value) return;
	const all = count.value === changes.value.length;
	ticked.value = new Set(all ? [] : changes.value.map((c) => c.index));
}

async function reread() {
	try {
		const res = await getApprovalCard({ request: current.value.request });
		if (res && res.data) current.value = res.data;
	} catch {
		// the next poll or the next answer reads it again
	}
}

async function decide(approve) {
	if (deciding.value || phase.value !== "open") return;
	if (approve && !canApprove.value) return;
	deciding.value = true;
	try {
		const res = await decideRoutineCard(
			current.value.request,
			approve,
			approve ? leaveOutOf(changes.value, ticked.value) : []
		);
		await reread();
		emit("decided", { approve, result: res, card: current.value });
	} catch (e) {
		toast.error(errHtml(e));
		await reread();
	} finally {
		deciding.value = false;
	}
}

// While the changes are being made the card asks again every few seconds, for five minutes at most.
let timer = null;
let pollSince = 0;
function stopPoll() {
	if (timer) clearInterval(timer);
	timer = null;
}
function startPoll() {
	if (timer) return;
	pollSince = Date.now();
	timer = setInterval(async () => {
		if (Date.now() - pollSince > POLL_MAX_MS) return stopPoll();
		await reread();
	}, POLL_MS);
}
watch(
	() => !!current.value.busy,
	(busy) => (busy ? startPoll() : stopPoll()),
	{ immediate: true }
);
onBeforeUnmount(stopPoll);

// Ended: start the routine again. The card stays; a run that starts asks for its own approval.
const starting = ref(false);
async function runAgain() {
	if (starting.value || !current.value.routine) return;
	starting.value = true;
	try {
		await runRoutineNow(current.value.routine);
		toast.success("The routine started again");
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		starting.value = false;
	}
}

const ICON = {
	made: { name: "check", cls: "text-ink-green-3" },
	failed: { name: "alert-circle", cls: "text-ink-red-3" },
	left_out: { name: "minus", cls: "text-ink-gray-5" },
	waiting: { name: "clock", cls: "text-ink-gray-5" },
};
const iconOf = (c) => ICON[c.state] || ICON.waiting;
</script>

<template>
	<section
		class="min-w-0 max-w-full overflow-clip rounded-xl border border-outline-gray-2 bg-surface-white text-base text-ink-gray-9"
		role="group"
		:aria-label="title"
		data-testid="routine-approval-card"
		:data-phase="phase"
	>
		<header
			class="flex min-h-12 items-center gap-2 border-b border-outline-gray-2 bg-surface-gray-1 px-4 py-2"
		>
			<h3 class="m-0 min-w-0 text-lg font-semibold text-ink-gray-9 [overflow-wrap:anywhere]">
				{{ title }}
			</h3>
			<Badge v-if="badge" variant="subtle" :theme="badge.theme" :label="badge.label" />
			<span
				v-if="current.target"
				class="ml-auto min-w-0 truncate text-sm text-ink-gray-6"
				data-testid="rc-target"
				>{{ current.target }}</span
			>
		</header>

		<!-- waiting for the answer -->
		<template v-if="phase === 'open'">
			<ul
				v-if="(current.will || []).length"
				class="m-0 list-none space-y-1 px-4 pt-3 text-p-sm text-ink-gray-7"
				data-testid="rc-will"
			>
				<li v-for="(w, i) in current.will" :key="i">{{ w }}</li>
			</ul>
			<p
				v-if="current.blocked"
				class="mx-4 mb-0 mt-3 rounded-lg bg-surface-amber-1 px-4 py-3 text-p-sm text-ink-amber-3"
				data-testid="rc-blocked"
			>
				{{ current.blocked }}
			</p>
			<div class="overflow-x-auto">
				<table class="mt-0 w-full min-w-80 table-fixed border-separate border-spacing-0">
					<colgroup>
						<!-- 6% : 58.1% : 35.9% (Change : Why = 1.618 : 1); a phone keeps 40px for the tick -->
						<col class="w-10 sm:w-[6%]" />
						<col />
						<col v-if="showWhy" class="w-[35.9%]" />
					</colgroup>
					<thead>
						<tr class="text-sm text-ink-gray-6">
							<th
								class="border-b border-outline-gray-1 py-2 pl-4 pr-0 text-left font-normal"
							>
								<Checkbox
									size="sm"
									:model-value="count === changes.length"
									:disabled="deciding"
									aria-label="Select all"
									data-testid="rc-tick-all"
									@update:model-value="tickAll"
								/>
							</th>
							<th
								class="border-b border-outline-gray-1 py-2 pr-4 text-left font-normal"
							>
								Change
							</th>
							<th
								v-if="showWhy"
								class="border-b border-outline-gray-1 py-2 pr-4 text-left font-normal"
							>
								Why
							</th>
						</tr>
					</thead>
					<tbody>
						<tr v-for="c in changes" :key="c.index" data-testid="rc-row">
							<td class="border-b border-outline-gray-1 py-3 pl-4 align-top">
								<Checkbox
									size="sm"
									:model-value="ticked.has(c.index)"
									:disabled="deciding"
									:aria-label="`Make change ${c.index + 1}`"
									data-testid="rc-tick"
									@update:model-value="(v) => onTick(c, v)"
								/>
							</td>
							<td class="min-w-0 border-b border-outline-gray-1 py-3 pr-4 align-top">
								<div class="text-base text-ink-gray-9 [overflow-wrap:anywhere]">
									{{ c.change }}
								</div>
								<template v-for="(f, i) in c.fields" :key="i">
									<div
										v-if="!isLong(f.value)"
										class="text-p-sm text-ink-gray-6 [overflow-wrap:anywhere]"
									>
										{{ f.label }}: {{ f.value }}
									</div>
									<div
										v-else
										class="mt-2 max-h-48 overflow-y-auto whitespace-pre-wrap rounded-lg bg-surface-gray-2 px-3 py-2 text-p-sm text-ink-gray-8 [overflow-wrap:anywhere]"
										role="group"
										:aria-label="f.label"
										tabindex="0"
										data-testid="rc-long"
									>
										{{ f.value }}
									</div>
								</template>
							</td>
							<td
								v-if="showWhy"
								class="border-b border-outline-gray-1 py-3 pr-4 align-top text-p-sm text-ink-gray-7 [overflow-wrap:anywhere]"
							>
								{{ c.why }}
							</td>
						</tr>
					</tbody>
				</table>
			</div>
			<div
				class="sticky bottom-0 flex flex-wrap items-center gap-2 bg-surface-white p-4"
				data-testid="rc-foot"
			>
				<Button
					variant="solid"
					theme="gray"
					:label="approveLabel(current, count)"
					:loading="deciding"
					:disabled="!canApprove"
					:title="current.blocked || ''"
					data-testid="rc-approve"
					@click="decide(true)"
				/>
				<Button
					variant="ghost"
					label="Reject all"
					:disabled="deciding"
					data-testid="rc-reject"
					@click="decide(false)"
				/>
				<span
					v-if="endsText"
					class="ml-auto text-sm text-ink-gray-6"
					data-testid="rc-ends"
					>{{ endsText }}</span
				>
			</div>
		</template>

		<!-- being made, or made -->
		<div v-else-if="phase === 'busy' || phase === 'made'" class="px-4 py-2">
			<p
				v-if="phase === 'busy'"
				class="m-0 flex items-center gap-2 py-2 text-sm text-ink-gray-7"
				data-testid="rc-busy"
			>
				<FeatherIcon name="loader" class="size-4 animate-spin text-ink-gray-5" />
				Making the changes. This takes a moment.
			</p>
			<p
				v-else-if="current.answered_on === 'Telegram'"
				class="m-0 py-2"
				data-testid="rc-line"
			>
				{{ answeredLine }}
			</p>
			<ul class="m-0 list-none p-0">
				<li
					v-for="c in changes"
					:key="c.index"
					class="flex gap-2 py-2"
					:data-state="c.state"
					data-testid="rc-result"
				>
					<FeatherIcon
						:name="iconOf(c).name"
						:class="['mt-0.5 size-4 shrink-0', iconOf(c).cls]"
					/>
					<div class="min-w-0">
						<div class="text-base text-ink-gray-9 [overflow-wrap:anywhere]">
							{{ c.change }}
						</div>
						<div
							v-if="c.state === 'failed'"
							class="text-p-sm text-ink-gray-6 [overflow-wrap:anywhere]"
							data-testid="rc-reason"
						>
							{{ c.reason }}
						</div>
						<div v-else-if="c.state === 'left_out'" class="text-sm text-ink-gray-6">
							Left out
						</div>
						<a
							v-else-if="c.state === 'made' && recordHref(c)"
							:href="recordHref(c)"
							target="_blank"
							rel="noopener"
							class="text-sm text-ink-gray-6 underline"
							data-testid="rc-link"
							>{{ c.doctype }} {{ c.name }}</a
						>
					</div>
				</li>
			</ul>
		</div>

		<!-- answered, nothing made yet or nothing to make; rejected -->
		<div v-else-if="phase === 'approved' || phase === 'rejected'" class="px-4 py-4">
			<p class="m-0" data-testid="rc-line">{{ answeredLine }}</p>
		</div>

		<!-- nobody answered -->
		<div v-else-if="phase === 'ended'" class="px-4 py-4">
			<p class="m-0" data-testid="rc-ended">{{ endedLine }}</p>
			<Button
				v-if="current.routine"
				class="mt-3"
				variant="subtle"
				label="Run again"
				iconLeft="play"
				:loading="starting"
				:disabled="starting"
				data-testid="rc-run-again"
				@click="runAgain"
			/>
		</div>

		<div v-else class="px-4 py-4">
			<p class="m-0 text-sm text-ink-gray-7" data-testid="rc-closed">
				This can no longer be answered here.
			</p>
		</div>
	</section>
</template>
