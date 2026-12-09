<template>
	<div class="pcal2-filters">
		<fieldset class="pcal2-filter" :disabled="model.booting">
			<div @focusin="prime" @click="prime">
				<Autocomplete
					:label="__('Company')"
					:placeholder="__('Search companies…')"
					:options="options"
					:modelValue="companyValue"
					:loading="loading"
					:bodyClasses="[companyOptionsClass, 'w-[var(--reka-popover-trigger-width)]']"
					@update:query="onQuery"
					@update:modelValue="pickCompany"
				>
					<!-- The visible label sits outside the trigger button. -->
					<template #prefix>
						<span ref="companyTriggerLabel" class="sr-only">{{ __("Company") }}</span>
					</template>
				</Autocomplete>
			</div>
			<p v-if="companiesError" class="pcal2-company-note" role="alert">
				{{ __("Could not load the companies. Try again.") }}
				<button type="button" class="pcal2-btn-sm" :disabled="loading" @click="retry">
					{{ __("Retry") }}
				</button>
			</p>
			<p v-else-if="showEmpty" class="pcal2-company-note" role="status">
				{{ __("No companies available.") }}
			</p>
		</fieldset>
		<div class="pcal2-filter">
			<div class="pcal2-basis-controls">
				<div v-for="group in groups" :key="group.field" class="pcal2-basis-field">
					<span class="pcal2-field-label" :id="'pcal-label-' + group.field">{{
						group.title
					}}</span>
					<div
						class="pcal2-segmented"
						role="group"
						:aria-labelledby="'pcal-label-' + group.field"
					>
						<button
							v-for="item in group.items"
							:key="item.value"
							type="button"
							:title="item.tip"
							:aria-pressed="model[group.field] === item.value"
							:disabled="!model.context"
							@click="$emit('filter', group.field, item.value)"
						>
							{{ item.label }}
						</button>
					</div>
				</div>
			</div>
		</div>
	</div>
</template>

<script setup>
import { Autocomplete } from "frappe-ui";
import { useEventListener } from "@vueuse/core";
import { computed, nextTick, onScopeDispose, ref, useId } from "vue";
import * as api from "@/api/paymentCalendarV2";
import { useLinkSearch } from "@/composables/useLinkSearch";
import { __ } from "@/lib/i18n";

const props = defineProps({
	model: { type: Object, required: true },
});
const emit = defineEmits(["company", "filter"]);
const companyTriggerLabel = ref(null);
const companyOptionsClass = `pcal2-company-options-${useId()}`;
const companiesError = ref(false);
const unfilteredEmpty = ref(null);
const {
	options: companyRows,
	query,
	loading,
	prime,
	reprime,
	onQuery,
	cleanup,
} = useLinkSearch(
	async (txt) => {
		const result = await api.listCompanies({ txt });
		if (!result?.ok) throw new Error(result?.code);
		return result.data.rows;
	},
	{
		onSettled: ({ rows, query, error }) => {
			companiesError.value = Boolean(error);
			if (!query && !error) unfilteredEmpty.value = rows.length === 0;
		},
	}
);
onScopeDispose(cleanup);

const options = computed((previous) => {
	const rows = companyRows.value;
	// A search can return the same companies as the initial lookup.
	if (
		previous?.length === rows.length &&
		rows.every(({ name }, index) => name === previous[index].value)
	) {
		return previous;
	}
	return rows.map(({ name }) => ({ label: name, value: name }));
});
const companyValue = computed(() => ({ label: props.model.company, value: props.model.company }));
const showEmpty = computed(
	() =>
		!props.model.booting &&
		!query.value &&
		(unfilteredEmpty.value ?? props.model.companies?.length === 0)
);

// The options are teleported outside the filter wrapper.
useEventListener(document, "keydown", onPickerEscape, { capture: true });

function onPickerEscape(event) {
	if (event.key !== "Escape") return;
	const panel = event.target?.closest?.(`.${companyOptionsClass}`);
	if (!panel) return;

	// Wait for the picker to handle Escape and remove the panel.
	setTimeout(() => {
		if (!panel.isConnected) focusCompanyTrigger();
	}, 0);
}

function pickCompany(option) {
	if (props.model.booting || !option?.value) return;
	const searched = Boolean(query.value);
	emit("company", option.value);
	nextTick(() => {
		// The picker clears its text on selection. Clear the old search rows before it reopens.
		if (searched) reprime();
		focusCompanyTrigger();
	});
}

function focusCompanyTrigger() {
	const activeElement = document.activeElement;
	if (activeElement === document.body || activeElement?.closest(`.${companyOptionsClass}`)) {
		companyTriggerLabel.value?.closest("button")?.focus();
	}
}

function retry() {
	const text = query.value;
	reprime();
	query.value = text;
	prime();
}

const groups = computed(() => [
	{
		field: "view",
		title: __("Date Basis"),
		items: [
			{ value: "due", label: __("Due Date") },
			{ value: "posting", label: __("Posting Date") },
		],
	},
	{
		field: "amountBasis",
		title: __("P&L Basis"),
		items: [
			{ value: "net", label: __("Net Total"), tip: __("Invoice values excluding taxes") },
			{
				value: "grand",
				label: __("Grand Total"),
				tip: __("Invoice values including taxes, before rounding"),
			},
		],
	},
]);
</script>
