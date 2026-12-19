<template>
	<div class="flex flex-col gap-1" data-outcome>
		<div class="overflow-x-auto">
			<table class="w-full text-left text-base">
				<thead>
					<tr class="border-b text-xs text-ink-gray-5">
						<th v-for="c in COLUMNS" :key="c" class="py-1.5 pr-3 font-normal">
							{{ c }}
						</th>
					</tr>
				</thead>
				<tbody class="divide-y">
					<tr v-for="(r, i) in rows" :key="i" class="align-top" data-outcome-row>
						<td class="py-2 pr-3 text-ink-gray-8">{{ r.record || "-" }}</td>
						<td class="py-2 pr-3 text-ink-gray-8">
							{{ r.name || "-" }}
							<span
								v-if="r.uses"
								data-outcome-uses
								class="block text-p-sm text-ink-gray-5"
								>{{ r.uses }}</span
							>
						</td>
						<td class="py-2 pr-3 text-ink-gray-7">{{ r.action }}</td>
						<td class="py-2">
							<Badge
								variant="subtle"
								:theme="THEME[r.status] || 'gray'"
								:label="r.outcome"
							/>
							<span
								v-if="r.reason"
								data-outcome-reason
								class="mt-0.5 block whitespace-pre-wrap break-words text-p-sm text-ink-gray-6"
								>{{ r.reason }}</span
							>
						</td>
					</tr>
				</tbody>
			</table>
		</div>
		<p v-if="cut" data-outcome-cut class="text-sm text-ink-gray-5">
			Showing {{ rows.length }} of {{ total }}
		</p>
	</div>
</template>

<script setup>
// SLC-RC2: what a test run found, one row per item, as the server worded it (outcome_table.py):
// the record type, its name or "new", the action and the outcome with the reason. A plain table
// with a Badge for the outcome: the frappe-ui ListView fixes its row height, and a reason is a
// whole sentence.
import { computed } from "vue";
import { Badge } from "frappe-ui";

const props = defineProps({
	rows: { type: Array, default: () => [] },
	total: { type: Number, default: 0 },
});

const COLUMNS = ["Record", "Name", "Action", "Result"];
const THEME = { would_do: "green", set_aside: "orange", refused: "red" };

const cut = computed(() => props.total > props.rows.length);
</script>
