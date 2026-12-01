<template>
	<div class="flex flex-col gap-6" data-section="runs">
		<section v-if="waiting.length" class="flex flex-col gap-2" data-section="waiting">
			<h3 class="px-1 text-sm text-ink-gray-5">Waiting for you</h3>
			<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1">
				<div v-for="r in waiting" :key="r.name" class="flex items-center gap-3 px-4 py-3">
					<!-- The agent's accent; the panel can sit outside the themed chat, so it has a fallback. -->
					<span
						data-accent-dot
						class="size-2 shrink-0 rounded-full"
						:style="{ background: 'var(--agent-accent, #4b5563)' }"
					/>
					<span class="min-w-0 flex-1 truncate text-base text-ink-gray-9">
						{{ r.routine_title || "Routine" }}
					</span>
					<Button variant="ghost" :data-run="r.name" @click="open(r)">
						<Badge variant="subtle" theme="orange" label="Waiting for you" />
					</Button>
				</div>
			</div>
		</section>

		<!-- Routines sit between the two run lists: Waiting for you, Routines, Recent runs. -->
		<slot name="routines" />

		<section class="flex flex-col gap-2" data-section="recent">
			<div class="flex items-center justify-between gap-2 px-1">
				<h3 class="text-sm text-ink-gray-5">Recent runs</h3>
				<Button
					v-if="runs.length > RECENT"
					variant="ghost"
					label="See all"
					@click="allOpen = true"
				/>
			</div>
			<div v-if="!loaded" class="px-1 text-sm text-ink-gray-5">Loading…</div>
			<div v-else-if="error" class="flex items-center gap-3 px-1 text-sm text-ink-red-4">
				{{ error }}
				<Button label="Try again" @click="load" />
			</div>
			<p v-else-if="!runs.length" class="px-1 text-p-sm text-ink-gray-5">No runs yet.</p>
			<div v-else class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1">
				<div v-for="r in recent" :key="r.name" class="flex items-center gap-3 px-4 py-3">
					<div class="min-w-0 flex-1">
						<div class="truncate text-base text-ink-gray-9">
							{{ r.routine_title || "Routine" }}
						</div>
						<div class="truncate text-p-sm text-ink-gray-5">
							{{ timeAgo(r.started_at) || "-" }}
						</div>
					</div>
					<Button variant="ghost" :data-run="r.name" @click="open(r)">
						<Badge
							variant="subtle"
							:theme="runStatusTheme(r.status)"
							:label="runStatusLabel(r.status)"
						/>
					</Button>
				</div>
			</div>
		</section>

		<!-- The full list (the last 50) opens in a Dialog; a click opens the run. -->
		<Dialog v-model="allOpen" :options="{ title: 'Recent runs', size: '3xl' }">
			<template #body-content>
				<ListView
					class="!w-full"
					:columns="COLUMNS"
					:rows="runs"
					row-key="name"
					:options="{
						selectable: false,
						onRowClick: open,
						rowHeight: 48,
						resizeColumn: false,
						showTooltip: true,
					}"
				>
					<template #default>
						<ListHeader>
							<ListHeaderItem v-for="c in COLUMNS" :key="c.key" :item="c" />
						</ListHeader>
						<ListRows />
					</template>
					<template #cell="{ column, row }">
						<div class="text-base">
							<Badge
								v-if="column.key === 'status'"
								variant="subtle"
								:theme="runStatusTheme(row.status)"
								:label="runStatusLabel(row.status)"
							/>
							<span
								v-else-if="column.key === 'routine_title'"
								class="text-ink-gray-8"
							>
								{{ row.routine_title || "Routine" }}
							</span>
							<span v-else-if="column.key === 'started_at'" class="text-ink-gray-7">
								{{ timeAgo(row.started_at) || "-" }}
							</span>
							<span v-else class="text-ink-gray-7">{{
								runDuration(row) || "-"
							}}</span>
						</div>
					</template>
				</ListView>
			</template>
		</Dialog>

		<RoutineRunDrawer
			v-model="drawerOpen"
			:run="selected"
			@retried="load"
			@changed="changed"
		/>
	</div>
</template>

<script setup>
// Waiting for you (runs held at an approval) and Recent runs (the last 5, See all opens the
// last 50 in a Dialog) of this agent's routines, the caller's own. A click opens the run in
// RoutineRunDrawer, which holds approve, reject, stop and retry. The run is read again
// (get_run) before it opens, since a list row may lack the items to approve.
import { onMounted, ref, watch, computed } from "vue";
import {
	Badge,
	Button,
	Dialog,
	ListHeader,
	ListHeaderItem,
	ListRows,
	ListView,
	toast,
} from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { setIfChanged } from "@/lib/sameData";
import { errHtml, errMessage } from "@/lib/errors";
import { runDuration, runStatusLabel, runStatusTheme } from "@/lib/agentRuns";
import { timeAgo } from "@/utils/datetime";
import RoutineRunDrawer from "./RoutineRunDrawer.vue";

const props = defineProps({
	agent: { type: Object, required: true },
	// bumped by the panel to read the runs again
	tick: { type: Number, default: 0 },
});

const RECENT = 5;
const COLUMNS = [
	{ label: "Routine", key: "routine_title", width: "14rem" },
	{ label: "Status", key: "status", width: "9rem" },
	{ label: "Started", key: "started_at", width: "12rem" },
	{ label: "Duration", key: "duration", width: "8rem" },
];

const runs = ref([]);
// the first read only: a background read never shows "Loading…" or blanks the list
const loaded = ref(false);
const error = ref("");
const allOpen = ref(false);
const drawerOpen = ref(false);
const selected = ref(null);

const waiting = computed(() => runs.value.filter((r) => r.status === "waiting_approval"));
const recent = computed(() => runs.value.slice(0, RECENT));

async function load() {
	try {
		setIfChanged(runs, (await api.listAgentRuns(props.agent.name, 50)) || []);
		error.value = "";
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loaded.value = true;
	}
}

async function open(row) {
	try {
		selected.value = await api.getRun(row.name);
		allOpen.value = false;
		drawerOpen.value = true;
	} catch (e) {
		toast.error(errHtml(e));
	}
}

function changed(fresh) {
	selected.value = { ...selected.value, ...fresh };
}

// The lists show the runs' final states once the run view closes.
watch(drawerOpen, (v) => {
	if (!v) load();
});

onMounted(load);
watch(() => props.agent.name, load);
watch(() => props.tick, load);
</script>
