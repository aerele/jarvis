<template>
	<div class="flex flex-col">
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
					<div v-if="column.key === 'fill'" class="flex min-w-0 flex-col">
						<span class="truncate font-medium text-ink-gray-9"
							>{{ row.field }} → {{ row.value }}</span
						>
						<span class="truncate text-sm text-ink-gray-6"
							>{{ row.for_kind }}: {{ row.for }}</span
						>
					</div>
					<div v-else-if="column.key === 'applies'" class="flex min-w-0 flex-col">
						<span class="truncate text-ink-gray-7" :title="row.applies_to">{{
							row.applies_to
						}}</span>
						<span class="truncate text-sm text-ink-gray-6" :title="row.how">{{
							row.how
						}}</span>
					</div>
					<span
						v-else-if="column.key === 'learned'"
						class="truncate text-ink-gray-6"
						:title="row.learned_from"
						>{{ row.evidence || "" }}</span
					>
					<span v-else-if="column.key === 'usage'" class="text-ink-gray-7">{{
						__("{0} used · {1} kept · {2} changed", [
							row.filled,
							row.kept,
							row.changed,
						])
					}}</span>
					<Badge
						v-else-if="column.key === 'state'"
						variant="subtle"
						:theme="stateOf(row).theme"
						:label="stateOf(row).label"
					/>
					<div v-else-if="column.key === 'actions'" class="flex justify-end">
						<!-- A Stale pattern has no Turn on: that would skip the review
						     lifecycle. It fills again once the nightly scan or a reviewer
						     makes it live; Turn off still keeps it from ever filling. -->
						<Button
							v-if="row.state === 'off' || row.state === 'forgotten'"
							:label="__('Turn on')"
							variant="subtle"
							:loading="busy === row.name"
							@click.stop="setOn(row, true)"
						/>
						<Button
							v-else
							:label="__('Turn off')"
							variant="ghost"
							:loading="busy === row.name"
							@click.stop="setOn(row, false)"
						/>
					</div>
				</div>
			</template>
		</ListView>
		<div v-else-if="loading" class="flex justify-center py-10"><JvSpinner /></div>
		<div v-else-if="loadError" class="flex flex-col items-center gap-2 py-16 text-center">
			<FeatherIcon name="alert-circle" class="size-7.5 text-ink-red-3" />
			<span class="text-lg font-medium text-ink-gray-8" role="alert">{{
				__("Could not load the auto-filling list")
			}}</span>
			<Button :label="__('Try again')" variant="subtle" @click="reload" />
		</div>
		<div v-else class="flex flex-col items-center gap-1 py-16 text-center">
			<FeatherIcon name="edit-3" class="size-7.5 text-ink-gray-5" />
			<span class="text-lg font-medium text-ink-gray-8">{{
				__("Nothing is auto-filling yet")
			}}</span>
			<span class="max-w-md text-p-base text-ink-gray-6">
				{{
					__(
						"Values {0} fills into new invoices and orders from past data appear here. If people change a filled value, it is dropped on its own; you can also turn one off.",
						[brand.agentName]
					)
				}}
			</span>
		</div>
	</div>
</template>

<script setup>
// AutofillList - Review tab > "Auto-filling": the Behavioural Learning patterns
// Jarvis fills into new documents (jarvis.learning.draft_fills), how often people
// kept or changed the value, and a per-pattern Turn off / Turn on. Optional for
// admins: auto-fill works without anyone visiting this list.
import { ref, onMounted } from "vue";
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
import { listAutofillPatterns, setPatternAutofill } from "@/api/learning";
import JvSpinner from "@/components/JvSpinner.vue";
import { brand } from "@/branding";
import { errHtml } from "@/lib/errors";
import { __ } from "@/lib/i18n";

const COLUMNS = [
	{ label: __("Fill"), key: "fill", width: "16rem" },
	{ label: __("Where and how"), key: "applies", width: "3fr" },
	{ label: __("Learned from"), key: "learned", width: "8rem" },
	{ label: __("Usage"), key: "usage", width: "14rem" },
	{ label: __("Status"), key: "state", width: "13rem" },
	{ label: "", key: "actions", width: "7rem", align: "right" },
];
const STATE = {
	on: { label: __("Filling"), theme: "green" },
	off: { label: __("Turned off"), theme: "gray" },
	forgotten: { label: __("Dropped: people changed it"), theme: "orange" },
	changed_recently: { label: __("Paused: recent change"), theme: "orange" },
	stale: { label: __("Paused: waiting for review"), theme: "orange" },
};

// An unknown state (a newer server) still renders, as a gray badge with its name.
const stateOf = (row) => STATE[row.state] || { label: row.state || __("Unknown"), theme: "gray" };

const rows = ref([]);
const loading = ref(false);
const loadError = ref(false);
const busy = ref(null);

async function reload() {
	loading.value = true;
	loadError.value = false;
	try {
		rows.value = ((await listAutofillPatterns()) || {}).rows || [];
	} catch (e) {
		loadError.value = true;
		toast.error(errHtml(e));
	} finally {
		loading.value = false;
	}
}

async function setOn(row, on) {
	busy.value = row.name;
	try {
		const res = await setPatternAutofill(row.name, on);
		row.state = res?.state || (on ? "on" : "off");
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = null;
	}
}

onMounted(reload);
defineExpose({ reload });
</script>
