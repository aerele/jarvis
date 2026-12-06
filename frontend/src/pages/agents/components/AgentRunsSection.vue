<template>
	<div class="flex flex-col gap-6" data-section="runs">
		<!-- Needs you: the runs held at an approval, one soft card tinted with the agent's accent. -->
		<section v-if="waiting.length" class="flex flex-col gap-2" data-section="needs-you">
			<h3 class="px-1 text-sm text-ink-gray-7">Needs you</h3>
			<div
				data-needs-card
				class="divide-y rounded-xl border"
				:style="{
					background: 'color-mix(in srgb, var(--agent-accent, #4b5563) 8%, transparent)',
					borderColor:
						'color-mix(in srgb, var(--agent-accent, #4b5563) 25%, transparent)',
				}"
			>
				<div
					v-for="r in waiting"
					:key="r.name"
					class="flex items-center gap-3 px-4 py-3"
					:style="{
						borderColor:
							'color-mix(in srgb, var(--agent-accent, #4b5563) 25%, transparent)',
					}"
				>
					<div class="min-w-0 flex-1">
						<div class="truncate text-base text-ink-gray-9">
							{{ r.routine_title || "Routine" }}
						</div>
						<div class="truncate text-p-sm text-ink-gray-7">
							Waiting since {{ waitingSince(r.started_at) }}
						</div>
					</div>
					<!-- The solid accent keeps 4.5:1 with its label colour (lib/agentTheme.js). -->
					<Button
						variant="solid"
						label="Review"
						:data-run="r.name"
						:style="{
							background: 'var(--agent-accent, #4b5563)',
							color: 'var(--agent-on-accent, #ffffff)',
						}"
						@click="open(r)"
					/>
				</div>
			</div>
		</section>

		<!-- Everything under Needs you: the tabs and their views. The panel fills it in. -->
		<slot :has-runs="runs.length > 0" :open-runs="openRuns" />

		<!-- The last 50 runs open in a Dialog (View runs), filtered by routine; a click opens the run. -->
		<Dialog v-model="allOpen" :options="{ title: 'Runs', size: '3xl' }">
			<template #body-content>
				<Select
					v-if="routineOptions.length > 2"
					v-model="routineFilter"
					class="mb-3"
					:options="routineOptions"
				/>
				<ListView
					class="!w-full"
					:columns="COLUMNS"
					:rows="shownRuns"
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
								class="flex items-center gap-2 text-ink-gray-8"
							>
								{{ row.routine_title || "Routine" }}
								<Badge
									v-if="row.trigger === 'dry_run'"
									data-test-badge
									variant="subtle"
									theme="blue"
									:label="runStartLabel('dry_run')"
								/>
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
// Needs you (runs held at an approval, one row each with a Review button) and the Runs Dialog
// (the last 50 runs of this agent's routines, the caller's own, filtered by routine). Review or a
// row opens the run in RoutineRunDrawer, which holds approve, reject, stop and retry. The run is
// read again (get_run) before it opens, since a list row may lack the items to approve. The
// default slot is everything under Needs you; it gets `hasRuns` and `openRuns` for the
// View runs row of the routines card.
import { onMounted, ref, watch, computed } from "vue";
import {
	Badge,
	Button,
	Dialog,
	ListHeader,
	ListHeaderItem,
	ListRows,
	ListView,
	Select,
	toast,
} from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { setIfChanged } from "@/lib/sameData";
import { errHtml } from "@/lib/errors";
import { runDuration, runStartLabel, runStatusLabel, runStatusTheme } from "@/lib/agentRuns";
import { formatDate, timeAgo } from "@/utils/datetime";
import RoutineRunDrawer from "./RoutineRunDrawer.vue";

const props = defineProps({
	agent: { type: Object, required: true },
	// bumped by the panel to read the runs again
	tick: { type: Number, default: 0 },
});

const COLUMNS = [
	{ label: "Routine", key: "routine_title", width: "14rem" },
	{ label: "Status", key: "status", width: "9rem" },
	{ label: "Started", key: "started_at", width: "12rem" },
	{ label: "Duration", key: "duration", width: "8rem" },
];

const runs = ref([]);
const allOpen = ref(false);
const drawerOpen = ref(false);
const selected = ref(null);
const routineFilter = ref("");

const waiting = computed(() => runs.value.filter((r) => r.status === "waiting_approval"));
const titleOf = (r) => r.routine_title || "Routine";
const routineOptions = computed(() => [
	{ label: "All routines", value: "" },
	...[...new Set(runs.value.map(titleOf))].map((t) => ({ label: t, value: t })),
]);
const shownRuns = computed(() =>
	routineFilter.value ? runs.value.filter((r) => titleOf(r) === routineFilter.value) : runs.value
);

const waitingSince = (d) => formatDate(d, "MMM D, h:mm A");

function openRuns() {
	routineFilter.value = "";
	allOpen.value = true;
}

async function load() {
	try {
		setIfChanged(runs, (await api.listAgentRuns(props.agent.name, 50)) || []);
	} catch {
		// a background read; the list keeps what it had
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
