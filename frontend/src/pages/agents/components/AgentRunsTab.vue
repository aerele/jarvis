<template>
	<div class="flex min-h-0 flex-col gap-4 p-5">
		<div>
			<h2 class="text-lg font-medium text-ink-gray-9">Runs</h2>
			<p class="text-p-base text-ink-gray-6">The last 50 runs of this agent's routines.</p>
		</div>

		<div v-if="loading && !runs.length" class="py-6 text-sm text-ink-gray-5">Loading…</div>
		<div v-else-if="error" class="flex items-center gap-3 text-sm text-ink-red-4">
			{{ error }}
			<Button label="Try again" @click="load" />
		</div>
		<div v-else-if="!runs.length" class="flex flex-col items-center gap-1 py-10 text-center">
			<FeatherIcon name="activity" class="size-7.5 text-ink-gray-5" />
			<span class="mt-2 text-lg font-medium text-ink-gray-8">No runs yet</span>
			<span class="text-p-base text-ink-gray-6">Runs show up here after a routine runs.</span>
		</div>

		<ListView
			v-else
			class="!w-full"
			:columns="COLUMNS"
			:rows="runs"
			row-key="name"
			:options="{ selectable: false, rowHeight: 48, resizeColumn: false, showTooltip: true }"
		>
			<template #default>
				<ListHeader>
					<ListHeaderItem v-for="c in COLUMNS" :key="c.key" :item="c" />
				</ListHeader>
				<ListRows>
					<PlainRows />
				</ListRows>
			</template>
			<template #cell="{ column, row }">
				<div class="text-base">
					<Badge
						v-if="column.key === 'status'"
						variant="subtle"
						:theme="runStatusTheme(row.status)"
						:label="runStatusLabel(row.status)"
					/>
					<Badge
						v-if="column.key === 'status' && row.status === 'waiting_approval'"
						class="ml-1"
						variant="subtle"
						theme="orange"
						label="Waiting for you"
					/>
					<span v-else-if="column.key === 'routine_title'" class="text-ink-gray-8">
						{{ row.routine_title || row.routine }}
					</span>
					<span v-else-if="column.key === 'trigger'" class="text-ink-gray-7">
						{{ row.trigger }}
					</span>
					<Button
						v-else-if="column.key === 'started_at'"
						variant="ghost"
						:data-open-run="row.name"
						:label="timeAgo(row.started_at) || 'Open'"
						@click="open(row)"
					/>
					<span v-else class="text-ink-gray-7">{{ runDuration(row) || "-" }}</span>
				</div>
			</template>
		</ListView>

		<RoutineRunDrawer v-model="drawerOpen" :run="selected" @retried="load" @changed="changed" />
	</div>
</template>

<script setup>
// Runs tab: the last 50 runs of the agent's routines (the caller's own). A click opens
// the run in RoutineRunDrawer; a retry reloads the list.
import { onMounted, ref, watch } from "vue";
import {
	Badge,
	Button,
	FeatherIcon,
	ListHeader,
	ListHeaderItem,
	ListRows,
	ListView,
} from "frappe-ui";
import PlainRows from "@/components/list/PlainRows.vue";
import * as api from "@/api/agentsFramework";
import { errMessage } from "@/lib/errors";
import { runDuration, runStatusLabel, runStatusTheme } from "@/lib/agentRuns";
import { timeAgo } from "@/utils/datetime";
import RoutineRunDrawer from "./RoutineRunDrawer.vue";

const props = defineProps({ agent: { type: Object, required: true } });

const COLUMNS = [
	{ label: "Routine", key: "routine_title", width: "14rem" },
	{ label: "Status", key: "status", width: "9rem" },
	{ label: "Trigger", key: "trigger", width: "9rem" },
	{ label: "Started", key: "started_at", width: "12rem" },
	{ label: "Duration", key: "duration", width: "8rem" },
];

const runs = ref([]);
const loading = ref(false);
const error = ref("");
const drawerOpen = ref(false);
const selected = ref(null);

async function load() {
	loading.value = true;
	error.value = "";
	try {
		runs.value = (await api.listAgentRuns(props.agent.name, 50)) || [];
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loading.value = false;
	}
}

function changed(fresh) {
	selected.value = { ...selected.value, ...fresh };
	load();
}

function open(row) {
	selected.value = row;
	drawerOpen.value = true;
}

onMounted(load);
watch(() => props.agent.name, load);
</script>
