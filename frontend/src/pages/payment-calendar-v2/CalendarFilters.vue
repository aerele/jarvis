<template>
	<div class="pcal2-filters">
		<div class="pcal2-filter">
			<label class="pcal2-field-label" for="pcal-v2-company">{{ __("Company") }}</label>
			<input
				v-if="searchable"
				type="search"
				class="pcal2-company-search"
				:aria-label="__('Search companies')"
				:placeholder="__('Search companies…')"
				@input="search($event.target.value)"
			/>
			<select
				id="pcal-v2-company"
				class="pcal2-company-select"
				:value="model.company"
				:disabled="model.booting || !companies.length"
				@change="$emit('company', $event.target.value)"
			>
				<option v-if="!model.company" value="" disabled>
					{{ __("Choose a company") }}
				</option>
				<option v-for="company in companies" :key="company.name" :value="company.name">
					{{ company.name }}
				</option>
			</select>
			<p v-if="emptyText" class="pcal2-company-note" role="status">{{ emptyText }}</p>
			<p v-if="model.companiesError" class="pcal2-company-note" role="alert">
				{{ __("Could not load the companies. Try again.") }}
			</p>
			<button
				v-if="model.companyCursor"
				type="button"
				class="pcal2-btn-sm pcal2-more-companies"
				:disabled="model.companiesBusy"
				@click="$emit('more-companies')"
			>
				{{ __("Load more companies") }}
			</button>
		</div>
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
						:aria-describedby="
							group.field === 'currency' && currencyCode
								? 'pcal-v2-currency-note'
								: undefined
						"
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
					<small
						v-if="group.field === 'currency' && currencyCode"
						id="pcal-v2-currency-note"
						class="pcal2-basis-note"
					>
						{{ __("Totals stay in {0}.", [currencyCode]) }}
					</small>
				</div>
			</div>
		</div>
	</div>
</template>

<script setup>
import { computed, onScopeDispose, ref, watch } from "vue";
import { __ } from "@/lib/i18n";

const SEARCH_DELAY_MS = 300;

const props = defineProps({
	model: { type: Object, required: true },
	// The company options: the loaded page, and the chosen company even when a search hides it.
	companies: { type: Array, default: () => [] },
});
const emit = defineEmits(["company", "more-companies", "search", "filter"]);
let searchTimer;
onScopeDispose(() => clearTimeout(searchTimer));

// A search box only helps when the list has more than one page, or while a search is active.
// Once it shows, it stays, so clearing the text does not take the box away.
const searchable = ref(false);
watch(
	() => !!(props.model.companyCursor || props.model.companyQuery),
	(needed) => {
		if (needed) searchable.value = true;
	},
	{ immediate: true }
);
const emptyText = computed(() => {
	if (props.model.booting || props.companies.length) return "";
	return props.model.companyQuery ? __("No companies match.") : __("No companies available.");
});

function search(text) {
	clearTimeout(searchTimer);
	searchTimer = setTimeout(() => emit("search", text.trim()), SEARCH_DELAY_MS);
}

const currencyCode = computed(() => props.model.context?.company.currency);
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
	{
		field: "currency",
		title: __("Currency"),
		items: [
			{
				value: "company",
				label: __("Company Currency"),
				tip: currencyCode.value
					? __("All amounts in {0}", [currencyCode.value])
					: undefined,
			},
			{
				value: "party",
				label: __("Party Currency"),
				tip: __("Invoice lists and CSV in each party's account currency"),
			},
		],
	},
]);
</script>
