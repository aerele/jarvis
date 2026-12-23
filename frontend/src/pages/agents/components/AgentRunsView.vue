<template>
	<div class="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden" data-runs-view>
		<div class="flex h-[52px] shrink-0 items-center gap-1.5 border-b px-3">
			<Button
				data-runs-back
				variant="ghost"
				icon="chevron-left"
				label="Back"
				@click="back"
			/>
			<div class="min-w-0 flex-1">
				<div data-runs-title class="truncate text-lg font-semibold text-ink-gray-9">
					{{ detail ? detail.title : "Runs" }}
				</div>
				<div v-if="detail" data-runs-when class="text-p-sm text-ink-gray-7">
					{{ runWhen(detail) }}
				</div>
			</div>
		</div>

		<div class="min-h-0 flex-1 overflow-y-auto px-4 py-3">
			<div v-if="loading" class="flex justify-center py-12">
				<LoadingIndicator class="size-5 text-ink-gray-6" />
			</div>

			<template v-else-if="detail">
				<AgentRunDetail
					:run="detail"
					:busy="busy"
					@stop="stop"
					@retry="retry"
					@connect="connect"
					@review="review"
					@submit-all="confirmSubmitAll"
				/>
			</template>

			<div
				v-else-if="!runs.length"
				data-runs-empty
				class="mt-28 flex flex-col items-center gap-2 px-4 text-center"
			>
				<FeatherIcon name="clock" class="size-6 text-ink-gray-6" />
				<div class="text-base font-semibold text-ink-gray-9">No runs yet</div>
				<p class="text-p-base text-ink-gray-7">
					Each time a routine runs, or you try one, it shows here.
				</p>
			</div>

			<div v-else class="flex flex-col gap-3">
				<section
					v-for="g in groups"
					:key="g.label"
					data-run-group
					class="flex flex-col gap-1.5"
				>
					<h3 class="px-0.5 text-p-sm text-ink-gray-7">{{ g.label }}</h3>
					<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2">
						<button
							v-for="r in g.runs"
							:key="r.name"
							type="button"
							data-run-row
							:data-run="r.name"
							:data-status="r.status"
							class="flex w-full items-center gap-2.5 px-3 py-2.5 text-left"
							@click="open(r.name)"
						>
							<LoadingIndicator
								v-if="r.status === 'running'"
								class="size-4 shrink-0 text-ink-gray-7"
							/>
							<FeatherIcon
								v-else
								:name="icon(r)"
								class="size-4 shrink-0"
								:class="
									r.status === 'done'
										? 'text-ink-green-3'
										: r.status === 'failed'
										? 'text-ink-red-4'
										: 'text-ink-gray-6'
								"
							/>
							<span class="min-w-0 flex-1">
								<span class="flex items-center gap-1.5">
									<span class="min-w-0 truncate text-base text-ink-gray-9">{{
										r.title
									}}</span>
									<Badge
										v-if="r.kind === 'practice'"
										data-practice-badge
										variant="subtle"
										theme="gray"
										label="Try it"
									/>
								</span>
								<span
									data-run-sub
									class="mt-0.5 block truncate text-p-sm"
									:class="
										r.status === 'failed'
											? 'text-ink-red-4'
											: 'text-ink-gray-7'
									"
								>
									{{ runSub(r) }}
								</span>
							</span>
							<FeatherIcon
								name="chevron-right"
								class="size-3.5 shrink-0 text-ink-gray-4"
							/>
						</button>
					</div>
				</section>
			</div>
		</div>

		<RoutineRunDrawer
			v-model="drawerOpen"
			:run="drawerRun"
			@retried="refresh"
			@changed="changed"
		/>
	</div>
</template>

<script setup>
// The agent panel's Runs view: the runs grouped by day, and one run in the same panel (back
// returns). It reads again every 3 s while a run is going (the list or the open run), and stops
// when nothing is, or when the view closes. Review (a run waiting for approval) opens the run
// drawer, which holds approve and reject.
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { Badge, Button, FeatherIcon, LoadingIndicator, confirmDialog, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { connectApp } from "@/api/agentPractice";
import { setIfChanged } from "@/lib/sameData";
import { errHtml } from "@/lib/errors";
import { groupRuns, runSub, runWhen } from "@/lib/agentRuns";
import { signIn } from "@/components/settings/oauthSignin";
import AgentRunDetail from "./AgentRunDetail.vue";
import RoutineRunDrawer from "./RoutineRunDrawer.vue";

const POLL_MS = 3000;
const props = defineProps({ agent: { type: Object, required: true } });
const emit = defineEmits(["back"]);

const runs = ref([]);
const detail = ref(null);
const loading = ref(true);
const busy = ref("");
const drawerOpen = ref(false);
const drawerRun = ref(null);
let timer = null;
let alive = true;

const groups = computed(() => groupRuns(runs.value));
const ICON = {
	done: "check-circle",
	failed: "alert-circle",
	waiting: "clock",
	stopped: "minus-circle",
};
const icon = (r) => ICON[r.status] || "clock";
const going = computed(() =>
	detail.value
		? detail.value.status === "running"
		: runs.value.some((r) => r.status === "running")
);

async function loadList() {
	try {
		setIfChanged(runs, (await api.listRunView(props.agent.name, 50)) || []);
	} catch (e) {
		if (loading.value) toast.error(errHtml(e));
	}
}

async function loadDetail(name) {
	try {
		const fresh = await api.getRunView(name);
		if (detail.value && detail.value.name === name) setIfChanged(detail, fresh);
	} catch (e) {
		toast.error(errHtml(e));
	}
}

// The run view shows each newer read of its run, and a new try (Run again) in its place.
function changed(fresh) {
	if (fresh && drawerRun.value) drawerRun.value = { ...drawerRun.value, ...fresh };
	refresh();
}

async function refresh() {
	if (detail.value) await loadDetail(detail.value.name);
	else await loadList();
}

async function open(name) {
	try {
		detail.value = await api.getRunView(name);
	} catch (e) {
		toast.error(errHtml(e));
	}
}

function back() {
	if (detail.value) {
		detail.value = null;
		loadList();
	} else emit("back");
}

async function stop() {
	busy.value = "stop";
	try {
		await api.stopRun(detail.value.name);
		await loadDetail(detail.value.name);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

// Submit all asks once, with the total, before it submits anything. The server submits each draft
// as her, only while it is still a draft and unchanged since this view showed it.
function confirmSubmitAll(list) {
	const total = detail.value.drafts_total ? ` ${detail.value.drafts_total}` : "";
	confirmDialog({
		title: `Submit ${list.length} ${list.length === 1 ? "draft" : "drafts"}?`,
		message: `You submit these yourself.${total}`,
		onConfirm: async ({ hideDialog }) => {
			hideDialog();
			await submitAll(list);
		},
	});
}

async function submitAll(list) {
	busy.value = "submit";
	try {
		const items = list.map((d) => ({
			doctype: d.doctype,
			name: d.name,
			modified: d.modified,
		}));
		const res = await api.submitRunDrafts(detail.value.name, items);
		if (res.submitted)
			toast.success(res.submitted === 1 ? "Submitted." : `Submitted ${res.submitted}.`);
		const failed = (res.results || []).filter((r) => !r.ok);
		if (failed.length) toast.error(failed.map((r) => r.message).join(" "));
		await loadDetail(detail.value.name);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

async function retry() {
	busy.value = "retry";
	try {
		const fresh = await api.retryRun(detail.value.name);
		await open(fresh.name);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

// The sign-in runs in its own tab (the shared helper opens it); the run is read again after.
async function connect(app) {
	busy.value = "connect";
	try {
		const target =
			app.connector || (async () => (await connectApp(props.agent.name, app.app)).connector);
		const res = await signIn(target, { label: app.label });
		if (res?.status === "connected") await refresh();
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

async function review() {
	try {
		drawerRun.value = await api.getRun(detail.value.name);
		drawerOpen.value = true;
	} catch (e) {
		toast.error(errHtml(e));
	}
}

function stopPolling() {
	if (timer) clearInterval(timer);
	timer = null;
}
function startPolling() {
	if (!timer) timer = setInterval(() => alive && refresh(), POLL_MS);
}
watch(going, (v) => (v ? startPolling() : stopPolling()), { immediate: true });

onMounted(async () => {
	await loadList();
	loading.value = false;
});
onBeforeUnmount(() => {
	alive = false;
	stopPolling();
});
watch(
	() => props.agent.name,
	() => {
		detail.value = null;
		loadList();
	}
);
</script>
