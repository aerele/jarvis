<template>
	<div
		class="pcal2-table-wrap"
		:tabindex="0"
		role="region"
		:aria-label="label"
		:aria-busy="loading || undefined"
	>
		<table>
			<thead>
				<tr>
					<th scope="col">{{ __("Voucher No") }}</th>
					<th scope="col">{{ __("Party") }}</th>
					<th scope="col">{{ dateFieldLabel(dateField) }}</th>
					<th v-if="partyMode" scope="col">{{ __("Currency") }}</th>
					<th v-for="field in AMOUNT_FIELDS" :key="field" scope="col" class="number">
						{{ amountLabel(field) }}
					</th>
				</tr>
			</thead>
			<tbody>
				<tr v-if="notice || !list?.rows?.length">
					<td :colspan="partyMode ? 8 : 7" class="list-empty-cell">
						<div class="list-empty">
							<div v-if="loading" class="list-skeleton" aria-hidden="true">
								<span v-for="line in 3" :key="line" />
							</div>
							<div
								v-if="notice"
								:role="error ? 'alert' : 'status'"
								:data-error-code="error || undefined"
							>
								{{ notice }}
								<small v-if="error" class="list-reference">{{
									__("Reference: {0}", [error])
								}}</small>
								<div v-if="progress != null">
									<progress :value="progress" max="100" :aria-label="notice" />
								</div>
								<button
									v-if="retryable"
									type="button"
									class="list-button"
									@click="$emit('retry')"
								>
									{{ __("Retry") }}
								</button>
								<button
									v-if="error === 'page_updated'"
									type="button"
									class="list-button"
									@click="$emit('reload')"
								>
									{{ __("Reload") }}
								</button>
							</div>
							<span v-else-if="!loading">{{ __("No records found.") }}</span>
						</div>
					</td>
				</tr>
				<tr
					v-for="row in list?.rows"
					:key="`${row.voucher_type}|${row.voucher_no}|${row.term?.idx ?? ''}`"
				>
					<td>
						<a
							class="list-truncate"
							:href="docUrl(row.voucher_type, row.voucher_no)"
							:title="row.voucher_no"
							target="_blank"
							rel="noopener"
						>
							{{ row.voucher_no }}
						</a>
						<span v-if="row.is_return" class="tag return">{{
							returnLabel(list.side)
						}}</span>
						<span v-if="row.on_hold" class="tag hold">{{ __("On Hold") }}</span>
						<span v-if="row.is_opening" class="tag">{{ __("Opening Entry") }}</span>
						<small v-if="termLabel(row, list.side)">{{
							termLabel(row, list.side)
						}}</small>
					</td>
					<td>
						<a
							v-if="row.party != null"
							class="list-truncate"
							:href="docUrl(row.party_type, row.party)"
							:title="row.party_name ?? row.party"
							target="_blank"
							rel="noopener"
						>
							{{ row.party_name ?? row.party }}
						</a>
						<span v-else class="hidden-value">{{ __("Hidden") }}</span>
					</td>
					<td>{{ rowDate(row) }}</td>
					<td v-if="partyMode">
						<span v-if="row.party_currency">{{ row.party_currency.currency }}</span>
						<span v-else class="hidden-value">{{ __("Hidden") }}</span>
					</td>
					<td v-for="field in AMOUNT_FIELDS" :key="field" class="number">
						<span
							v-if="cellState(row, field) === 'updating'"
							:title="updatingTip"
							tabindex="0"
						>
							{{ __("updating") }}
						</span>
						<span
							v-else
							:class="{
								'hidden-value': cellState(row, field) === 'hidden',
								'preparing-value': cellState(row, field) === 'preparing',
							}"
						>
							{{ rowAmount(row, field) }}
						</span>
						<small v-if="field === 'total' && rounding(row)">
							{{ __("incl. rounding {0}", [rounding(row)]) }}
						</small>
					</td>
				</tr>
			</tbody>
			<tfoot v-if="list?.list_total">
				<tr>
					<th scope="row" :colspan="partyMode ? 4 : 3">
						{{ __("Whole-list total ({0})", [list.currency]) }}
					</th>
					<td v-for="field in AMOUNT_FIELDS" :key="field" class="number">
						{{ totalAmount(field) }}
					</td>
				</tr>
			</tfoot>
		</table>
	</div>
</template>

<script setup>
import { computed } from "vue";
import { __ } from "@/lib/i18n";
import { docUrl } from "@/lib/actionSummary";
import { sign } from "@/lib/paymentCalendar/format";
import { paymentFormatter } from "@/pages/payment-calendar-v2/format";
import {
	AMOUNT_FIELDS,
	amountLabel,
	amountState,
	amountText,
	dateFieldLabel,
	isDateHidden,
} from "./listDisplay.js";
import { returnLabel, termLabel } from "./listCopy.js";

const props = defineProps({
	list: Object,
	formats: Object,
	dateField: String,
	partyMode: Boolean,
	label: String,
	loading: Boolean,
	notice: String,
	progress: Number,
	error: String,
	retryable: Boolean,
});
defineEmits(["retry", "reload"]);

// One formatter per currency code: the list payload brings the blocks of the party currencies.
const formatterFor = computed(() => {
	const cache = new Map();
	return (code) => {
		if (!cache.has(code))
			cache.set(code, paymentFormatter(props.formats, code, props.list?.formats));
		return cache.get(code);
	};
});
const listFormat = computed(() => formatterFor.value(props.list?.currency));

const updatingTip = computed(() => {
	const stamp = listFormat.value.stamp(props.list?.as_of);
	return stamp
		? __("Added after {0}; outstanding amount is being updated", [stamp])
		: __("Outstanding amount is being updated.");
});

function rowDate(row) {
	if (row[props.dateField]) return listFormat.value.date(row[props.dateField]);
	if (isDateHidden(props.list.access?.[props.list.side], props.dateField, row))
		return __("Hidden");
	return props.dateField === "due_date" ? __("No due date") : __("–");
}

function rowAmounts(row) {
	return props.partyMode ? row.party_currency : row.company;
}

function rowFormat(row) {
	return formatterFor.value(
		props.partyMode ? row.party_currency?.currency : props.list.currency
	);
}

function cellState(row, field) {
	return amountState(props.list, rowAmounts(row), field, { row, party: props.partyMode });
}

function rowAmount(row, field) {
	return amountText(cellState(row, field), rowAmounts(row)?.[field], rowFormat(row));
}

// The whole-list total is in the company currency (O28-1).
function totalAmount(field) {
	const totals = props.list.list_total;
	return amountText(amountState(props.list, totals, field), totals[field], listFormat.value);
}

function rounding(row) {
	const value = rowAmounts(row)?.rounding;
	if (!sign(value) || cellState(row, "rounding") !== "amount") return "";
	return rowFormat(row).money(value, { signed: true });
}
</script>
