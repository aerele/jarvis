<template>
	<div class="flex flex-col gap-1" data-activity>
		<p v-if="loading" class="px-1 text-p-sm text-ink-gray-5">Loading…</p>
		<ErrorMessage :message="error" />
		<p v-if="!loading && !error && !rows.length" class="px-1 text-p-sm text-ink-gray-5">
			Nothing yet.
		</p>
		<div
			v-if="rows.length"
			class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1"
		>
			<div
				v-for="(r, i) in rows"
				:key="i"
				data-activity-row
				class="flex items-center gap-3 px-4 py-2"
			>
				<span class="min-w-0 flex-1 truncate text-p-base text-ink-gray-8">
					{{ activityLine(r) }}
				</span>
				<span class="shrink-0 text-p-sm text-ink-gray-5">{{ timeAgo(r.at) }}</span>
			</div>
		</div>
	</div>
</template>

<script setup>
// The person's own recent computer actions with this agent, newest first, 20 rows.
import { onMounted, ref } from "vue";
import { ErrorMessage } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { activityLine } from "@/lib/computerActivity";
import { errMessage } from "@/lib/errors";
import { timeAgo } from "@/utils/datetime";

const LIMIT = 20;
const props = defineProps({ agent: { type: String, required: true } });
const rows = ref([]);
const loading = ref(true);
const error = ref("");

onMounted(async () => {
	try {
		rows.value = ((await api.listComputerActivity(props.agent, LIMIT)) || []).slice(0, LIMIT);
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loading.value = false;
	}
});
</script>
