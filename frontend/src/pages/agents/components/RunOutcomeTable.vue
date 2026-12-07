<template>
	<div class="flex flex-col gap-1" data-outcome>
		<ListView
			class="!w-full"
			:columns="COLUMNS"
			:rows="listed"
			row-key="name"
			:options="{
				selectable: false,
				rowHeight: 56,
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
					<span v-if="column.key === 'record'" class="text-ink-gray-8">{{
						row.record || "-"
					}}</span>
					<span v-else-if="column.key === 'name'" class="text-ink-gray-8">
						{{ row.name_shown }}
						<span
							v-if="row.uses"
							data-outcome-uses
							class="block text-p-sm text-ink-gray-5"
							>{{ row.uses }}</span
						>
					</span>
					<span v-else-if="column.key === 'action'" class="text-ink-gray-7">{{
						row.action
					}}</span>
					<span v-else class="flex flex-col items-start gap-0.5">
						<Badge
							variant="subtle"
							:theme="THEME[row.status] || 'gray'"
							:label="row.outcome"
						/>
						<span
							v-if="row.reason"
							data-outcome-reason
							class="text-p-sm text-ink-gray-6"
							>{{ row.reason }}</span
						>
					</span>
				</div>
			</template>
		</ListView>
		<p v-if="cut" data-outcome-cut class="text-sm text-ink-gray-5">
			Showing {{ rows.length }} of {{ total }}
		</p>
	</div>
</template>

<script setup>
// SLC-RC2: what a test run found, one row per item, as the server worded it (outcome_table.py):
// the record type, its name or "new", the action and the outcome with the reason. Same table as
// the changes list of an agent (ListView, Badge).
import { computed } from "vue";
import { Badge, ListHeader, ListHeaderItem, ListRows, ListView } from "frappe-ui";

const props = defineProps({
	rows: { type: Array, default: () => [] },
	total: { type: Number, default: 0 },
});

const COLUMNS = [
	{ label: "Record", key: "record", width: 1 },
	{ label: "Name", key: "name", width: 1.4 },
	{ label: "Action", key: "action", width: 1 },
	{ label: "Result", key: "outcome", width: 1.6 },
];
const THEME = { would_do: "green", set_aside: "orange", refused: "red" };

const listed = computed(() =>
	props.rows.map((r, i) => ({
		...r,
		name: `${r.step}:${r.item}:${i}`,
		name_shown: r.name || "-",
	})),
);
const cut = computed(() => props.total > props.rows.length);
</script>
