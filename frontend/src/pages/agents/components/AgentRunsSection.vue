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
		<slot :has-runs="runs.length > 0" :last-run="lastRun" />

		<RoutineRunDrawer
			v-model="drawerOpen"
			:run="selected"
			@retried="load"
			@changed="changed"
		/>
	</div>
</template>

<script setup>
// Needs you (runs held at an approval, one row each with a Review button). Review opens the run
// in RoutineRunDrawer, which holds approve, reject, stop and retry. The run is read again
// (get_run) before it opens, since a list row may lack the items to approve. The default slot is
// everything under Needs you; it gets `hasRuns` and `lastRun` (the line under View runs). The
// Runs view itself is AgentRunsView, in the panel.
import { onMounted, ref, watch, computed } from "vue";
import { Button, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { setIfChanged } from "@/lib/sameData";
import { errHtml } from "@/lib/errors";
import { lastRunLine } from "@/lib/agentRuns";
import { formatDate } from "@/utils/datetime";
import RoutineRunDrawer from "./RoutineRunDrawer.vue";

const props = defineProps({
	agent: { type: Object, required: true },
	// bumped by the panel to read the runs again
	tick: { type: Number, default: 0 },
});

const runs = ref([]);
const drawerOpen = ref(false);
const selected = ref(null);

const waiting = computed(() => runs.value.filter((r) => r.status === "waiting_approval"));
const WORD = {
	completed: "done",
	waiting_approval: "waiting",
	waiting_agent: "waiting",
	queued: "running",
};
const lastRun = computed(() =>
	lastRunLine(runs.value.map((r) => ({ ...r, status: WORD[r.status] || r.status })))
);
const waitingSince = (d) => formatDate(d, "MMM D, h:mm A");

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
