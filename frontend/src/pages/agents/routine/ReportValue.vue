<template>
	<TextInput
		v-if="own"
		class="min-w-0 flex-1"
		disabled
		:aria-label="filter.label"
		:modelValue="own"
	/>
	<DayValue
		v-else-if="filter.kind === 'date'"
		:modelValue="String(value ?? '')"
		@update:modelValue="(v) => emit('change', v)"
	/>
	<p v-else-if="filter.type_from && !type" class="py-1.5 text-p-sm text-ink-gray-6">
		Pick the {{ words(filter.type_from) }} first.
	</p>
	<div v-else-if="filter.kind === 'many'" class="flex min-w-0 flex-1 flex-col gap-2">
		<FieldChips
			v-if="picked.length"
			:modelValue="picked"
			:options="picked.map((v) => ({ value: v, label: v }))"
			bare
			@update:modelValue="(v) => emit('change', v)"
		/>
		<RecordTypePicker
			v-if="type"
			:key="`${type} ${picked.length}`"
			:doctype="type"
			:placeholder="picked.length ? 'Add one more' : 'Pick one or more'"
			@update:modelValue="(v) => emit('change', [...new Set([...picked, v])])"
		/>
		<TextInput
			v-else
			placeholder="Separate with commas"
			:aria-label="filter.label"
			:modelValue="picked.join(', ')"
			@change="(e) => emit('change', parts(e.target.value))"
		/>
	</div>
	<div v-else-if="filter.kind === 'link'" class="min-w-0 flex-1">
		<RecordTypePicker
			:key="type"
			:doctype="type"
			:modelValue="String(value ?? '')"
			placeholder="Pick one"
			@update:modelValue="(v) => emit('change', v)"
		/>
	</div>
	<StartRowValue
		v-else
		:row="{ value: String(value ?? ''), values: [] }"
		:field="field"
		:maxText="500"
		@change="(v) => emit('change', typed(v.value))"
	/>
</template>

<script setup>
// The value of one report filter, by the filter's kind. A list filter always gives a list.
import { computed } from "vue";
import { TextInput } from "frappe-ui";
import StartRowValue from "@/pages/agents/components/StartRowValue.vue";
import DayValue from "./DayValue.vue";
import FieldChips from "./FieldChips.vue";
import RecordTypePicker from "./RecordTypePicker.vue";
import { filledWords, words } from "@/lib/routineBuilder";

const props = defineProps({
	filter: { type: Object, required: true },
	value: { type: null, default: "" },
	filters: { type: Object, default: () => ({}) }, // all of them: one may say another's record type
});
const emit = defineEmits(["change"]);

const own = computed(() => filledWords(props.value));
const type = computed(() =>
	props.filter.type_from
		? String(props.filters[props.filter.type_from] || "")
		: props.filter.link_doctype || ""
);
const picked = computed(() => {
	const v = props.value;
	return (Array.isArray(v) ? v : v ? [v] : []).map(String);
});
// a choice the list does not have stays visible
const field = computed(() => {
	const f = props.filter;
	const now = String(props.value ?? "");
	if (f.kind !== "choice" || !now || f.options.some((o) => String(o.value) === now)) return f;
	return { ...f, options: [...f.options, { value: now, label: now }] };
});
const typed = (v) => (["number", "check"].includes(props.filter.kind) && v !== "" ? Number(v) : v);
const parts = (text) => [
	...new Set(
		text
			.split(",")
			.map((x) => x.trim())
			.filter(Boolean)
	),
];
</script>
