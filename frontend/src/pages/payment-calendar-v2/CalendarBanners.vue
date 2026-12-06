<template>
	<div v-for="job in jobs" :key="job.label" class="pcal2-banner" role="status">
		<p>
			<strong>{{ jobText(job) }}</strong> {{ job.description }}
		</p>
		<progress
			class="pcal2-progress"
			:aria-label="job.label"
			max="100"
			:value="job.queued ? undefined : (job.progress ?? undefined)"
		/>
	</div>
	<div v-for="field in fields" :key="field.key" class="pcal2-banner pcal2-warn" role="status">
		<p>
			<strong>{{ __("You do not have permission to view {0}.", [field.label]) }}</strong>
			{{ fieldNote(field) }}
		</p>
	</div>
	<div v-if="partial" class="pcal2-banner pcal2-warn" role="status">
		<p>
			<strong>{{ __("Incomplete Data") }}</strong>
			{{ __("Some records could not be loaded. Totals may be incomplete.") }}
		</p>
		<button type="button" class="pcal2-btn" @click="$emit('retry')">{{ __("Retry") }}</button>
	</div>
	<div v-for="side in forbiddenSides" :key="side" class="pcal2-banner" role="status">
		<p v-if="side === 'receivable'">
			<strong>{{ __("Accounts Receivable is unavailable.") }}</strong>
			{{
				__("You do not have access to Accounts Receivable. Showing Accounts Payable only.")
			}}
		</p>
		<p v-else>
			<strong>{{ __("Accounts Payable is unavailable.") }}</strong>
			{{
				__("You do not have access to Accounts Payable. Showing Accounts Receivable only.")
			}}
		</p>
	</div>
</template>

<script setup>
import { computed } from "vue";
import { __ } from "@/lib/i18n";
import { forbidden, SIDES } from "./figures";

const NET_FIELDS = ["base_net_total", "net_total"];

const props = defineProps({
	overview: Object,
	books: Array,
	context: Object,
	view: String,
	basis: String,
	format: Object,
});
defineEmits(["retry"]);

const accesses = computed(() =>
	[props.context, props.overview, ...props.books].filter(Boolean).map((data) => data.access)
);
const partial = computed(() =>
	accesses.value.some((access) => SIDES.some((side) => access?.[side]?.status === "partial"))
);
const forbiddenSides = computed(() =>
	SIDES.filter((side) => accesses.value.some((access) => forbidden(access, side)))
);
const fields = computed(() => {
	const fieldsByName = new Map();
	for (const access of accesses.value) {
		for (const side of SIDES) {
			for (const field of access?.[side]?.masked ?? []) {
				const key = field.fieldname + "." + field.label;
				fieldsByName.set(key, { ...field, key });
			}
		}
	}
	return [...fieldsByName.values()];
});
const dueNote = computed(() =>
	props.view === "due"
		? __("Select Posting Date to continue.")
		: __("Showing invoices by Posting Date.")
);
// `field.label` is the ERPNext field label, translated by the server.
function fieldNote({ fieldname }) {
	if (fieldname === "due_date") return dueNote.value;
	if (NET_FIELDS.includes(fieldname) && props.basis === "net")
		return __("Select Grand Total to continue.");
	return "";
}

const jobs = computed(() => {
	const result = [];
	const calculating = [props.overview, ...props.books].find(
		(data) => data?.state === "calculating"
	);
	if (calculating) {
		result.push({
			...calculating.job,
			label: __("Calculating"),
			description: __("Calculating totals for permitted records."),
			text: __("Calculating…"),
		});
	}
	if (
		props.overview?.state === "preparing" ||
		props.books.some((book) => book?.open_state === "preparing")
	) {
		result.push({
			...props.overview?.job,
			label: __("Preparing outstanding amounts"),
			description: __("Outstanding amounts are being calculated."),
			text: __("Preparing outstanding amounts…"),
		});
	}
	return result;
});

function jobText({ text, queued, progress }) {
	if (queued) return __("{0} waiting", [text]);
	if (progress == null) return text;
	return __("{0} {1}%", [text, props.format.count(progress)]);
}
</script>
