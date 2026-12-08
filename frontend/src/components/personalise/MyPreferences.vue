<template>
	<div class="flex h-full min-h-0 flex-col">
		<!-- toolbar row, same placement as ListPage's (px-5 py-4) -->
		<div class="flex flex-wrap items-center justify-between gap-2 px-5 py-4">
			<div class="flex items-center gap-2">
				<Switch
					:modelValue="siteOn && suggestOn"
					:disabled="savingSwitch || !siteOn"
					size="sm"
					:label="__('Suggest preferences to me')"
					@update:modelValue="setSuggest"
				/>
				<span v-if="!siteOn" class="text-base text-ink-amber-3">
					{{ __("Turned off by your admin") }}
				</span>
			</div>
		</div>

		<!-- list body: frappe-ui ListView, as the other Skills lists -->
		<ListView
			v-if="rows.length"
			class="!w-full"
			:columns="COLUMNS"
			:rows="rows"
			row-key="_key"
			:options="{ selectable: false, resizeColumn: false, showTooltip: true }"
		>
			<template #default>
				<ListHeader class="mx-3 sm:mx-5">
					<ListHeaderItem v-for="column in COLUMNS" :key="column.key" :item="column" />
				</ListHeader>
				<ListRows class="mx-3 sm:mx-5" />
			</template>
			<template #cell="{ column, row }">
				<div class="text-base" :class="{ 'opacity-50': row._removed }">
					<span
						v-if="column.key === 'preference'"
						class="truncate font-medium text-ink-gray-9"
						:class="{ 'line-through': row._removed }"
						>{{ row.type_label }}: {{ row.value_label }}</span
					>
					<span
						v-else-if="column.key === 'description'"
						class="truncate text-ink-gray-7"
						>{{ row.description }}</span
					>
					<span v-else-if="column.key === 'source'" class="truncate text-ink-gray-6">{{
						row.source_label || __("Saved")
					}}</span>
					<span
						v-else-if="column.key === 'saved'"
						class="text-ink-gray-6"
						:title="row.saved_at ? exactDate(row.saved_at) : ''"
						>{{ row.saved_at ? timeAgo(row.saved_at) : "" }}</span
					>
					<div v-else-if="column.key === 'actions'" class="flex justify-end">
						<Button
							v-if="row._removed"
							:label="__('Undo')"
							variant="subtle"
							:loading="busy === row.name"
							@click.stop="undo(row)"
						/>
						<Button
							v-else
							:label="__('Remove')"
							variant="ghost"
							theme="red"
							:loading="busy === row.name"
							@click.stop="remove(row)"
						/>
					</div>
				</div>
			</template>
		</ListView>

		<!-- loading / empty state: ListPage's centred pattern -->
		<div v-else-if="loading" class="flex flex-1 items-center justify-center">
			<JvSpinner />
		</div>
		<div v-else class="relative flex-1">
			<div
				class="absolute left-1/2 flex w-9/12 -translate-x-1/2 flex-col items-center gap-3 sm:w-4/12"
				:style="{ top: '35%' }"
			>
				<FeatherIcon name="sliders" class="size-7.5 text-ink-gray-5" />
				<div class="flex flex-col items-center gap-1">
					<span class="text-center text-lg font-medium text-ink-gray-8">{{
						__("No preferences yet")
					}}</span>
					<span class="text-center text-p-base text-ink-gray-6">
						{{
							__(
								"When you ask for the same thing on 3 different days (for example, reports as PDF), {0} offers to remember it. What you save shows up here, and you can remove it any time.",
								[brand.agentName]
							)
						}}
					</span>
				</div>
			</div>
		</div>
	</div>
</template>

<script setup>
// MyPreferences - Personalise > "My Preferences" sub-tab. Lists the user's
// Active presentation preferences (jarvis.chat.preferences_api) with a one-click
// Remove. A removed row stays in place, greyed out with an inline Undo, until
// the next reload, so a mis-click is easy to reverse.
import { ref, onMounted } from "vue";
import {
	Button,
	FeatherIcon,
	ListHeader,
	ListHeaderItem,
	ListRows,
	ListView,
	Switch,
	toast,
} from "frappe-ui";
import {
	listMyPreferences,
	removePreference,
	restorePreference,
	setSuggestPreferences,
} from "@/api/preferences";
import JvSpinner from "@/components/JvSpinner.vue";
import { timeAgo, exactDate } from "@/utils/datetime";
import { brand } from "@/branding";
import { errHtml } from "@/lib/errors";
import { __ } from "@/lib/i18n";

// frappe-ui ListView columns (fixed-width lanes for source / saved / action).
const COLUMNS = [
	{ label: __("Preference"), key: "preference", width: "16rem" },
	{ label: __("What it does"), key: "description", width: "2fr" },
	{ label: __("Source"), key: "source", width: "14rem" },
	{ label: __("Saved"), key: "saved", width: "8rem" },
	{ label: "", key: "actions", width: "7rem", align: "right" },
];
const rows = ref([]);
const loading = ref(false);
const busy = ref(null);
const suggestOn = ref(true);
const siteOn = ref(true);
const savingSwitch = ref(false);

async function reload() {
	loading.value = true;
	try {
		const out = await listMyPreferences();
		// _key: a stable row key (Undo swaps in a fresh row name).
		rows.value = ((out && out.preferences) || []).map((r) => ({ ...r, _key: r.name }));
		suggestOn.value = !out || out.suggest_preferences !== false;
		siteOn.value = !out || out.suggestions_site_enabled !== false;
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		loading.value = false;
	}
}

async function setSuggest(v) {
	const previous = suggestOn.value;
	suggestOn.value = !!v;
	savingSwitch.value = true;
	try {
		const out = await setSuggestPreferences(v ? 1 : 0);
		suggestOn.value = !!(out && out.suggest_preferences);
	} catch (e) {
		suggestOn.value = previous;
		toast.error(errHtml(e));
	} finally {
		savingSwitch.value = false;
	}
}

async function remove(row) {
	busy.value = row.name;
	try {
		await removePreference(row.name);
		row._removed = true;
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = null;
	}
}

async function undo(row) {
	busy.value = row.name;
	try {
		const out = await restorePreference(row.name);
		// Restoring creates a fresh Active row; track it so a second Remove works.
		if (out && out.name) row.name = out.name;
		row._removed = false;
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = null;
	}
}

onMounted(reload);
defineExpose({ reload });
</script>
