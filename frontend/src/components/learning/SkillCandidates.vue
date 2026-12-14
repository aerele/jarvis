<template>
	<div class="flex flex-col">
		<!-- ══════════ History ══════════ -->
		<!-- The "History" toggle sits on the host's tab row (ReviewTab), not here, so
		     the list starts right under the tabs. -->
		<template v-if="history">
			<ListView
				v-if="historyList.rows.length"
				class="!w-full"
				:columns="HISTORY_COLUMNS"
				:rows="historyList.rows"
				row-key="name"
				:options="{ selectable: false, resizeColumn: false, showTooltip: true }"
			>
				<template #default>
					<ListHeader>
						<ListHeaderItem v-for="c in HISTORY_COLUMNS" :key="c.key" :item="c" />
					</ListHeader>
					<ListRows />
				</template>
				<template #cell="{ column, row }">
					<div class="text-base">
						<span v-if="column.key === 'statement'" class="truncate text-ink-gray-8">{{
							row.statement
						}}</span>
						<Badge
							v-else-if="column.key === 'decision'"
							variant="subtle"
							:theme="row.decision === 'Rejected' ? 'red' : 'green'"
							:label="row.decision"
						/>
						<span v-else-if="column.key === 'by'" class="truncate text-ink-gray-6">{{
							row.by
						}}</span>
						<span
							v-else-if="column.key === 'at'"
							class="text-ink-gray-6"
							:title="row.at ? exactDate(row.at) : ''"
							>{{ row.at ? timeAgo(row.at) : "" }}</span
						>
					</div>
				</template>
			</ListView>
			<div v-else-if="historyList.loading" class="flex justify-center py-10">
				<JvSpinner />
			</div>
			<div v-else class="flex flex-col items-center gap-1 py-16 text-center">
				<FeatherIcon name="clock" class="size-7.5 text-ink-gray-5" />
				<span class="text-lg font-medium text-ink-gray-8">{{
					__("No decisions yet")
				}}</span>
			</div>
			<div v-if="historyList.hasMore" class="flex justify-center py-3">
				<Button
					:label="__('Load More')"
					:loading="historyList.loading"
					@click="loadHistory(true)"
				/>
			</div>
		</template>

		<!-- ══════════ Candidates ══════════ -->
		<template v-else>
			<ListView
				v-if="rows.length"
				class="!w-full"
				:columns="COLUMNS"
				:rows="rows"
				row-key="name"
				:options="{ selectable: false, resizeColumn: false, showTooltip: true }"
			>
				<template #default>
					<ListHeader>
						<ListHeaderItem v-for="c in COLUMNS" :key="c.key" :item="c" />
					</ListHeader>
					<ListRows />
				</template>
				<template #cell="{ column, row }">
					<div class="text-base">
						<div
							v-if="column.key === 'statement'"
							class="flex min-w-0 items-center gap-2"
						>
							<span class="truncate text-ink-gray-9">{{ row.statement }}</span>
							<Badge
								v-if="row.changed"
								variant="subtle"
								theme="orange"
								:label="__('Behaviour changed')"
							/>
						</div>
						<Badge
							v-else-if="column.key === 'level'"
							variant="subtle"
							theme="blue"
							:label="__('Organisation level')"
						/>
						<span v-else-if="column.key === 'area'" class="text-ink-gray-7">{{
							row.area
						}}</span>
						<span v-else-if="column.key === 'evidence'" class="text-ink-gray-6">{{
							row.evidence
						}}</span>
						<div v-else-if="column.key === 'actions'" class="flex justify-end gap-2">
							<Button
								variant="solid"
								:label="__('Apply to skills')"
								:loading="busy === row.name + ':apply'"
								:disabled="!!busy"
								@click.stop="decide(row, 'apply')"
							/>
							<Button
								variant="subtle"
								theme="red"
								:label="__('Reject')"
								:loading="busy === row.name + ':reject'"
								:disabled="!!busy"
								@click.stop="decide(row, 'reject')"
							/>
						</div>
					</div>
				</template>
			</ListView>
			<div v-else-if="loading" class="flex justify-center py-10"><JvSpinner /></div>
			<div v-else class="flex flex-col items-center gap-1 py-16 text-center">
				<FeatherIcon name="check-circle" class="size-7.5 text-ink-gray-5" />
				<span class="text-lg font-medium text-ink-gray-8">{{
					__("No skill candidates")
				}}</span>
				<span class="max-w-md text-p-base text-ink-gray-6">
					{{
						__(
							"When Behavioural Learning finds a company-wide habit, it appears here. Apply it and {0} follows it for everyone.",
							[brand.agentName]
						)
					}}
				</span>
			</div>
		</template>
	</div>
</template>

<script setup>
// SkillCandidates - Review tab > "Skill candidates": organisation-level
// Behavioural Learning findings waiting for a decision (auto-fill findings live in
// Review > Auto-filling; customer/supplier findings are never candidates). One
// click "Apply to skills" approves and applies; "Reject" rejects. Past decisions
// show under History, only when asked for.
import { ref, reactive, onMounted, watch } from "vue";
import {
	Badge,
	Button,
	FeatherIcon,
	ListHeader,
	ListHeaderItem,
	ListRows,
	ListView,
	toast,
} from "frappe-ui";
import {
	listSkillCandidates,
	applyCandidateToSkills,
	rejectCandidate,
	listCandidateHistory,
} from "@/api/learning";
import JvSpinner from "@/components/JvSpinner.vue";
import { timeAgo, exactDate } from "@/utils/datetime";
import { brand } from "@/branding";
import { errHtml } from "@/lib/errors";
import { __ } from "@/lib/i18n";

const props = defineProps({
	// Show the decision history instead of the candidates (the host's History button).
	history: { type: Boolean, default: false },
});
const emit = defineEmits(["count", "applied"]);

const COLUMNS = [
	{ label: __("Finding"), key: "statement", width: "3fr" },
	{ label: __("Level"), key: "level", width: "11rem" },
	{ label: __("Area"), key: "area", width: "7rem" },
	{ label: __("Evidence"), key: "evidence", width: "11rem" },
	{ label: "", key: "actions", width: "15rem", align: "right" },
];
const HISTORY_COLUMNS = [
	{ label: __("Finding"), key: "statement", width: "3fr" },
	{ label: __("Decision"), key: "decision", width: "10rem" },
	{ label: __("By"), key: "by", width: "12rem" },
	{ label: __("When"), key: "at", width: "8rem" },
];

const rows = ref([]);
const loading = ref(false);
const busy = ref(null);
const historyList = reactive({ rows: [], loading: false, hasMore: false });

async function reload() {
	loading.value = true;
	try {
		rows.value = ((await listSkillCandidates()) || {}).rows || [];
		emit("count", rows.value.length);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		loading.value = false;
	}
}

async function loadHistory(more = false) {
	historyList.loading = true;
	try {
		const out = (await listCandidateHistory(more ? historyList.rows.length : 0)) || {};
		historyList.rows = more ? [...historyList.rows, ...(out.rows || [])] : out.rows || [];
		historyList.hasMore = !!out.has_more;
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		historyList.loading = false;
	}
}

watch(
	() => props.history,
	(on) => {
		if (on) loadHistory();
	},
	{ immediate: true }
);

async function decide(row, action) {
	busy.value = row.name + ":" + action;
	try {
		if (action === "apply") {
			const out = await applyCandidateToSkills(row.name);
			toast.success(
				out && out.applied
					? __("Applied to skills")
					: __("Approved. Applying to skills within a minute.")
			);
			emit("applied");
		} else {
			await rejectCandidate(row.name);
			toast.success(__("Rejected"));
		}
		rows.value = rows.value.filter((r) => r.name !== row.name);
		emit("count", rows.value.length);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = null;
	}
}

onMounted(reload);
defineExpose({ reload });
</script>
