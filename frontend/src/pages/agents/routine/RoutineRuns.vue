<template>
	<div class="mx-auto w-full max-w-2xl px-6 py-8">
		<div v-if="error" class="flex items-center gap-3 text-p-base text-ink-red-4">
			{{ error }}<Button label="Try again" @click="load" />
		</div>
		<p v-else-if="!runs" class="text-p-base text-ink-gray-6">Loading…</p>
		<p v-else-if="!runs.length" class="text-p-base text-ink-gray-7">
			No runs yet. Press Try it to test the steps.
		</p>
		<div v-else class="divide-y rounded-lg border">
			<button
				v-for="r in runs"
				:key="r.name"
				type="button"
				class="flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-surface-gray-1"
				data-run
				@click="emit('open', r)"
			>
				<Badge
					variant="subtle"
					:theme="runStatusTheme(r.status)"
					:label="runStatusLabel(r.status)"
				/>
				<span class="min-w-0 flex-1 truncate text-base text-ink-gray-8">
					{{ runStartLabel(r.trigger)
					}}<template v-if="r.error">: {{ r.error }}</template>
				</span>
				<span class="shrink-0 text-sm text-ink-gray-6">{{
					timeAgo(r.started_at || r.creation)
				}}</span>
				<FeatherIcon name="chevron-right" class="size-4 shrink-0 text-ink-gray-5" />
			</button>
		</div>
	</div>
</template>

<script setup>
// The runs of this routine, newest first. One opens in the same run view as in the agent's panel.
import { onMounted, ref, watch } from "vue";
import { Badge, Button, FeatherIcon } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errMessage } from "@/lib/errors";
import { runStartLabel, runStatusLabel, runStatusTheme } from "@/lib/agentRuns";
import { timeAgo } from "@/utils/datetime";

const props = defineProps({
	routine: { type: String, required: true },
	tick: { type: Number, default: 0 },
});
const emit = defineEmits(["open"]);
const runs = ref(null);
const error = ref("");
async function load() {
	error.value = "";
	try {
		runs.value = (await api.listRuns(props.routine)) || [];
	} catch (e) {
		error.value = errMessage(e);
	}
}
onMounted(load);
watch(() => props.tick, load);
</script>
