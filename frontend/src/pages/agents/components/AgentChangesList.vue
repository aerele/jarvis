<template>
	<div class="flex flex-col gap-2" data-changes>
		<ErrorMessage :message="error" />
		<p
			v-if="loaded && !error && !rows.length"
			data-changes-empty
			class="px-1 text-p-sm text-ink-gray-5"
		>
			Nothing changed yet.
		</p>
		<ListView
			v-if="rows.length"
			class="!w-full"
			:columns="COLUMNS"
			:rows="rows"
			row-key="name"
			:options="{
				selectable: false,
				rowHeight: 48,
				resizeColumn: false,
				showTooltip: false,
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
					<span v-if="column.key === 'at'" class="text-ink-gray-7">{{
						timeAgo(row.at) || "-"
					}}</span>
					<span v-else-if="column.key === 'change'" class="text-ink-gray-8">
						{{ row.change }}
						<a
							v-if="row.record && row.record.name"
							data-record-link
							class="underline"
							:href="docUrl(row.record.doctype, row.record.name)"
							target="_blank"
							rel="noopener"
							>{{ row.record.name }}</a
						>
					</span>
					<Badge
						v-else-if="column.key === 'outcome'"
						variant="subtle"
						:theme="OUTCOME_THEME[row.outcome] || 'gray'"
						:label="OUTCOME_LABEL[row.outcome] || row.outcome"
					/>
					<span v-else-if="column.key === 'who'" class="text-ink-gray-7">{{
						who(row)
					}}</span>
					<span v-else class="text-ink-gray-7">{{ row.routine_title || "-" }}</span>
				</div>
			</template>
		</ListView>
		<Button
			v-if="hasMore"
			data-load-more
			label="Load more"
			:loading="loading"
			@click="load(false)"
		/>
	</div>
</template>

<script setup>
// BASE-8: what a user agent changed, newest first (list_agent_activity). A person the agent is
// shared with sees only their own changes (the server decides). Not the catalogue agents' feed.
import { onMounted, ref, watch } from "vue";
import {
	Badge,
	Button,
	ErrorMessage,
	ListHeader,
	ListHeaderItem,
	ListRows,
	ListView,
} from "frappe-ui";
import { listAgentActivity } from "@/api/agentsFramework";
import { docUrl } from "@/lib/actionSummary";
import { errMessage } from "@/lib/errors";
import { timeAgo } from "@/utils/datetime";

const PAGE = 20;
const COLUMNS = [
	{ label: "When", key: "at", width: "110px" },
	{ label: "Change", key: "change", width: 2 },
	{ label: "Result", key: "outcome", width: "100px" },
	{ label: "Approval", key: "who", width: "140px" },
	{ label: "Routine", key: "routine_title", width: 1 },
];
const OUTCOME_LABEL = { applied: "Done", partial: "Partly done", failed: "Failed" };
const OUTCOME_THEME = { applied: "green", partial: "orange", failed: "red" };

const props = defineProps({ agent: { type: String, required: true } });
const rows = ref([]);
const hasMore = ref(false);
const loading = ref(false);
const loaded = ref(false);
const error = ref("");

function who(r) {
	if (r.run_by_itself) return "Run by itself";
	return r.approved_by ? `Approved by ${r.approved_by_name || r.approved_by}` : "-";
}

// First page (reset) or the next one.
async function load(reset) {
	loading.value = true;
	error.value = "";
	try {
		const res = await listAgentActivity(props.agent, reset ? 0 : rows.value.length, PAGE);
		rows.value = reset ? res.rows || [] : [...rows.value, ...(res.rows || [])];
		hasMore.value = !!res.has_more;
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loading.value = false;
		loaded.value = true;
	}
}
onMounted(() => load(true));
watch(
	() => props.agent,
	() => load(true),
);
</script>
