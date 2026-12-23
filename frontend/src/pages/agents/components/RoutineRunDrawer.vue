<template>
	<!-- frappe-ui has no Drawer, so the run opens in a Dialog (ActivityDetailDialog precedent). -->
	<Dialog
		:modelValue="modelValue"
		:options="{ title: 'Run details', size: 'xl' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<template v-if="run">
				<div class="flex flex-wrap items-center gap-2">
					<Badge
						variant="subtle"
						:theme="runStatusTheme(run.status)"
						:label="runStatusLabel(run.status)"
					/>
					<Badge
						v-if="run.trigger === 'dry_run'"
						data-test-badge
						variant="subtle"
						theme="blue"
						label="Try it"
					/>
					<span v-else data-run-start class="text-sm text-ink-gray-6">{{
						runStartLabel(run.trigger)
					}}</span>
					<span v-if="duration" class="text-sm text-ink-gray-5">{{ duration }}</span>
				</div>

				<p
					v-if="run.error && !isFinishedTest"
					class="mt-3 whitespace-pre-wrap rounded bg-surface-red-1 p-3 text-sm text-ink-red-4"
				>
					{{ run.error }}
				</p>

				<ul
					v-if="exceptionLines.length"
					data-exceptions
					class="mt-3 list-inside list-disc text-sm text-ink-red-4"
				>
					<li v-for="(line, i) in exceptionLines" :key="i">{{ line }}</li>
				</ul>

				<p v-if="agentWait" data-agent-wait class="mt-3 text-sm text-ink-gray-6">
					{{ agentWait.note }}.
					<a v-if="agentWait.chat" :href="agentWait.chat" class="underline"
						>Open its chat</a
					>
				</p>

				<div v-if="gate" data-gate class="mt-4 rounded-lg border p-3">
					<div class="text-base font-medium text-ink-gray-8">Approve these changes?</div>
					<p data-gate-waiting class="mt-1 text-sm text-ink-gray-6">{{ waiting }}</p>
					<RunOutcomeTable
						v-if="gate.outcome && gate.outcome.rows.length"
						data-gate-outcome
						class="mt-3"
						:rows="gate.outcome.rows"
						:total="gate.outcome.total"
					/>
					<ul
						v-if="gate.will && gate.will.length"
						data-gate-will
						class="mt-2 text-sm text-ink-gray-7"
					>
						<li v-for="(line, i) in gate.will" :key="i">{{ line }}</li>
					</ul>
					<RunChangeList data-gate-items :items="gate.items" :labels="gate.labels" />
				</div>

				<div v-if="tried" data-test-result class="mt-4 rounded-lg border p-3">
					<p
						v-if="run.test.sentence"
						data-test-sentence
						class="text-base text-ink-gray-8"
					>
						{{ run.test.sentence }}
					</p>
					<p
						v-if="run.test.start_words"
						data-test-start
						class="mt-2 text-sm text-ink-gray-7"
					>
						{{ run.test.start_words }}
					</p>
					<RunOutcomeTable
						v-if="run.test.outcome && run.test.outcome.rows.length"
						data-test-outcome
						class="mt-3"
						:rows="run.test.outcome.rows"
						:total="run.test.outcome.total"
					/>
					<template v-if="run.test.will && run.test.will.length">
						<div class="mt-2 text-base font-medium text-ink-gray-8">Would do</div>
						<ul data-test-will class="mt-1 text-sm text-ink-gray-7">
							<li v-for="(line, i) in run.test.will" :key="i">{{ line }}</li>
						</ul>
					</template>
					<RunChangeList
						v-if="run.test.changes && run.test.changes.length"
						data-test-changes
						class="mt-2"
						:items="run.test.changes"
						:labels="run.test.labels"
					/>
					<p v-if="cut" data-test-cut class="mt-1 text-sm text-ink-gray-5">
						Showing {{ run.test.changes.length }} of {{ run.test.changes_total }}
					</p>
					<ul
						v-if="run.test.notes && run.test.notes.length"
						data-test-notes
						class="mt-2 text-sm text-ink-gray-7"
					>
						<li v-for="(line, i) in run.test.notes" :key="i">{{ line }}</li>
					</ul>
					<template v-if="run.test.notices && run.test.notices.length">
						<div class="mt-2 text-base font-medium text-ink-gray-8">Would send</div>
						<ul data-test-notices class="mt-1 text-sm text-ink-gray-7">
							<li
								v-for="(line, i) in run.test.notices"
								:key="i"
								class="whitespace-pre-wrap"
							>
								{{ line }}
							</li>
						</ul>
					</template>
					<TryVerdict
						v-if="isFinishedTest && run.routine"
						class="mt-3"
						:routine="run.routine"
						:run="run.name"
						:empty="tryEmpty"
						@done="emit('update:modelValue', false)"
						:rules="canChangeRules"
						@tried="(r) => emit('changed', r)"
						@change-rules="changeRules"
					/>
				</div>

				<div v-if="drafts.length" data-drafts class="mt-4 rounded-lg border p-3">
					<div class="flex items-center gap-2">
						<div class="text-base font-medium text-ink-gray-8">Drafts to review</div>
						<span class="flex-1" />
						<Button
							v-if="submittable.length > 1"
							data-draft-submit-all
							label="Submit all"
							:loading="busy === 'drafts'"
							@click="confirmSubmitAll"
						/>
					</div>
					<ul class="mt-2 divide-y text-sm text-ink-gray-7">
						<li
							v-for="d in drafts"
							:key="d.doctype + d.name"
							class="flex items-center gap-2 py-1.5"
						>
							<span data-draft-name class="min-w-0 flex-1 truncate">
								{{ d.doctype }} {{ d.name }}
							</span>
							<Button data-draft-open label="Open" :link="d.url" />
							<span
								v-if="d.workflow"
								data-draft-workflow
								class="text-xs text-ink-gray-5"
							>
								Needs approval
							</span>
							<Button
								v-if="d.can_submit !== false"
								data-draft-submit
								label="Submit"
								:loading="busy === 'drafts'"
								@click="confirmSubmitOne(d)"
							/>
						</li>
					</ul>
				</div>

				<ul v-if="outcome.length" data-draft-results class="mt-3 text-sm">
					<li
						v-for="r in outcome"
						:key="r.doctype + r.name"
						:class="r.ok ? 'text-ink-gray-7' : 'text-ink-red-4'"
					>
						{{ r.message }}
					</li>
				</ul>

				<div v-if="run.steps && run.steps.length" class="mt-4 divide-y rounded-lg border">
					<div
						v-for="s in run.steps"
						:key="s.step_no"
						class="flex flex-col gap-1 px-3 py-2.5"
						:data-step="s.step_no"
					>
						<div class="flex items-center gap-2">
							<span class="text-base font-medium text-ink-gray-8">
								{{ s.step_no }}. {{ s.label || `Step ${s.step_no}` }}
							</span>
							<Badge
								variant="subtle"
								:theme="stepStatusTheme(s.status)"
								:label="s.status"
							/>
							<span class="flex-1" />
							<span class="text-sm text-ink-gray-5">{{ stepDuration(s) }}</span>
						</div>
						<div class="text-sm text-ink-gray-6">
							Run as {{ s.run_as || "-" }}
							<template v-if="s.model_used">, model {{ s.model_used }}</template>
						</div>
						<div v-if="s.input_summary" class="text-sm text-ink-gray-6">
							{{ s.input_summary }}
						</div>
						<div v-if="s.error" class="text-sm text-ink-red-4">{{ s.error }}</div>
						<div v-if="s.output_summary" class="text-sm text-ink-gray-8">
							{{ s.output_summary }}
						</div>
					</div>
				</div>
			</template>
		</template>
		<template v-if="hasActions" #actions>
			<div class="flex justify-end gap-2">
				<template v-if="gate">
					<Button label="Reject" :loading="busy === 'reject'" @click="decide(false)" />
					<Button
						variant="solid"
						label="Approve"
						:loading="busy === 'approve'"
						@click="decide(true)"
					/>
				</template>
				<Button v-if="canStop" label="Stop" :loading="busy === 'stop'" @click="stop" />
				<Button
					v-if="run.status === 'failed'"
					variant="solid"
					label="Retry"
					:loading="retrying"
					@click="retry"
				/>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// One routine run: its status, error text and every step with run_as, model used and
// output. A failed run shows Retry, which starts a new run. A run waiting at its gate shows the
// items with Approve and Reject (the approvals decide endpoint), and a run that has not finished
// shows Stop. The drafts a run made show with Open, Submit and Submit all (STEP-3).
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { Badge, Button, Dialog, confirmDialog, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import RunChangeList from "./RunChangeList.vue";
import RunOutcomeTable from "./RunOutcomeTable.vue";
import TryVerdict from "./TryVerdict.vue";
import { decideApproval } from "@/api";
import { errHtml } from "@/lib/errors";
import { timeAgo } from "@/utils/datetime";
import {
	runDuration,
	runStatusLabel,
	runStartLabel,
	runStatusTheme,
	stepDuration,
	stepStatusTheme,
} from "@/lib/agentRuns";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	run: { type: Object, default: null },
	// the host opens the agent's rules on change-rules (the agent panel's sections)
	canChangeRules: { type: Boolean, default: false },
});
const emit = defineEmits(["update:modelValue", "retried", "changed", "change-rules"]);
// Wrong on a try: the agent's rules open over the panel, the run view closes.
function changeRules() {
	emit("update:modelValue", false);
	emit("change-rules");
}

const retrying = ref(false);
const busy = ref("");
const duration = computed(() => runDuration(props.run));
const gate = computed(() => {
	const a = props.run && props.run.approval;
	return props.run && props.run.status === "waiting_approval" && a && a.can_act ? a : null;
});
// Each exception's own message lines (every code, readback included), from the run.
const exceptionLines = computed(() =>
	((props.run && props.run.exceptions) || []).flatMap((x) => x.errors || [])
);
// The waiting card: what the run waits on and since when ("Waiting for your OK on 3 changes. Asked
// 5 minutes ago."). The count and the time come from the approval request.
const waiting = computed(() => {
	const g = gate.value;
	if (!g) return "";
	const n = g.total || (g.items || []).length;
	const what = n === 1 ? "1 change" : `${n} changes`;
	const since = g.since ? timeAgo(g.since) : "";
	return `Waiting for your OK on ${what}.${since ? ` Asked ${since}.` : ""}`;
});
// The agent a run waits for (a routine step handed it a task): "Waiting for Sales" or, while a pay or
// sign-in card of its turn waits, "Waiting for your approval".
const agentWait = computed(() => (props.run && props.run.agent_wait) || null);
const canStop = computed(
	() =>
		props.run &&
		["queued", "running", "waiting_approval", "waiting_agent"].includes(props.run.status)
);

const hasActions = computed(
	() => !!(props.run && (gate.value || canStop.value || props.run.status === "failed"))
);

// The result of a finished test run (U5); a run still going shows its status and Stop.
const tried = computed(() => !!(props.run && props.run.test && props.run.test.finished));
const cut = computed(() => {
	const t = props.run && props.run.test;
	return !!t && (t.changes || []).length < (t.changes_total || 0);
});
// A test that ended well is no error, whatever an older run left in its error text.
const isFinishedTest = computed(
	() => !!props.run && props.run.trigger === "dry_run" && props.run.status === "completed"
);
// A try that found nothing to change or send: Right still counts, the view says it proves little.
const tryEmpty = computed(() => {
	const t = (props.run && props.run.test) || {};
	// only a routine with a change step: a read-only routine never has anything to change
	return !!(t.will || []).length && !t.changes_total && !(t.notices || []).length;
});
const drafts = computed(() => (props.run && props.run.drafts) || []);
// A draft of a doctype with an approval workflow (or kept by an older run) is opened, not submitted here.
const submittable = computed(() => drafts.value.filter((d) => d.can_submit !== false));
// What the last Submit said about each record (a sentence each); cleared when another run opens.
const outcome = ref([]);
watch(
	() => props.run && props.run.name,
	() => (outcome.value = [])
);

async function reload() {
	emit("changed", await api.getRun(props.run.name));
}

// While the dialog is open and the run has not finished, ask for it again every 3 seconds. The
// timer stops on close, on unmount and as soon as the status is final.
const POLL_MS = 3000;
const LIVE = ["queued", "running", "waiting_approval", "waiting_agent"];
let timer = null;
function stopPolling() {
	clearInterval(timer);
	timer = null;
}
// Bumped when the person acts (Stop): an answer to a poll that began before it is stale and
// must not undo what the action just showed.
let acted = 0;
async function poll() {
	const name = props.run && props.run.name;
	if (!name || !props.modelValue) return;
	const seen = acted;
	try {
		const fresh = await api.getRun(name);
		if (seen !== acted) return;
		if (props.modelValue && props.run && props.run.name === name) emit("changed", fresh);
	} catch {
		// the next tick tries again
	}
}
watch(
	() => [props.modelValue, props.run && props.run.name, props.run && props.run.status],
	() => {
		const live = props.modelValue && props.run && LIVE.includes(props.run.status);
		if (live && !timer) timer = setInterval(poll, POLL_MS);
		else if (!live) stopPolling();
	},
	{ immediate: true }
);
onBeforeUnmount(stopPolling);

async function decide(approve) {
	busy.value = approve ? "approve" : "reject";
	try {
		await decideApproval(
			props.run.approval.name,
			approve ? "Approve" : "Reject",
			approve ? 1 : 0
		);
		await reload();
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

// STEP-3: a draft is submitted by the person, never by the routine. The server submits each one as
// them, only while it is still a draft and unchanged since the run showed it.
async function submitDrafts(list) {
	busy.value = "drafts";
	try {
		const items = list.map((d) => ({
			doctype: d.doctype,
			name: d.name,
			modified: d.modified,
		}));
		const res = await api.submitRunDrafts(props.run.name, items);
		outcome.value = res.results;
		if (res.submitted)
			toast.success(res.submitted === 1 ? "Submitted." : `Submitted ${res.submitted}.`);
		emit("changed", res.run);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

// The amount a draft carries, as the server read it: "4,500.00 INR", or why there is none.
function amountText(d) {
	if (!d.priced) return "";
	if (d.total == null) return "Amount: not known.";
	const shown = new Intl.NumberFormat("en", {
		minimumFractionDigits: 2,
		maximumFractionDigits: 2,
	}).format(d.total);
	return `Amount: ${shown}${d.currency ? ` ${d.currency}` : ""}.`;
}

// One Submit asks once too, with the amount, before it submits anything.
function confirmSubmitOne(d) {
	const amount = amountText(d);
	confirmDialog({
		title: `Submit ${d.doctype} ${d.name}?`,
		message: `You submit this yourself.${amount ? ` ${amount}` : ""}`,
		onConfirm: async ({ hideDialog }) => {
			hideDialog();
			await submitDrafts([d]);
		},
	});
}

// Submit all asks once, with the total, before it submits anything.
function confirmSubmitAll() {
	const list = submittable.value.slice();
	const total = props.run.drafts_total ? ` ${props.run.drafts_total}` : "";
	confirmDialog({
		title: `Submit ${list.length} drafts?`,
		message: `You submit these yourself.${total}`,
		onConfirm: async ({ hideDialog }) => {
			hideDialog();
			await submitDrafts(list);
		},
	});
}

async function stop() {
	busy.value = "stop";
	acted++;
	try {
		const stopped = await api.stopRun(props.run.name);
		acted++;
		emit("changed", stopped); // shown at once, not at the next poll
		// A stopped run has nothing left to approve, reject or stop: close, so no button stays live.
		emit("update:modelValue", false);
		toast.success("Stopped.");
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

async function retry() {
	retrying.value = true;
	try {
		const fresh = await api.retryRun(props.run.name);
		emit("retried", fresh);
		emit("update:modelValue", false);
		toast.success("Run started again.");
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		retrying.value = false;
	}
}
</script>
