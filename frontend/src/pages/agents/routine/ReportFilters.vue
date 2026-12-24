<template>
	<div class="flex flex-col gap-2" data-report-filters>
		<div
			v-for="name in filterOrder(modelValue, filters)"
			:key="name"
			class="flex flex-wrap items-center gap-2"
			:data-report-filter="name"
		>
			<span
				class="flex min-h-7 min-w-0 flex-1 items-center rounded bg-surface-gray-2 px-2 text-base text-ink-gray-8"
			>
				<span class="truncate" :title="of(name).label">{{ of(name).label }}</span>
			</span>
			<span class="shrink-0 text-base text-ink-gray-6">is</span>
			<div class="flex min-w-0" :class="wide(name) ? 'order-last basis-full' : 'flex-1'">
				<ReportValue
					v-if="known(name)"
					:filter="of(name)"
					:value="modelValue[name]"
					:filters="modelValue"
					@change="(v) => set(name, v)"
				/>
				<span v-else class="truncate py-1.5 text-base text-ink-gray-7">{{
					said(modelValue[name])
				}}</span>
			</div>
			<span v-if="wide(name)" class="flex-1" />
			<Button
				variant="ghost"
				icon="x"
				:label="`Remove ${of(name).label}`"
				@click="drop(name)"
			/>
		</div>
		<Combobox
			v-if="left.length"
			class="w-full"
			:key="Object.keys(modelValue).length"
			:options="left"
			:modelValue="null"
			placeholder="Add a filter"
			emptyText="No filter matches"
			open-on-focus
			open-on-click
			@update:modelValue="(v) => v && add(String(v))"
		/>
		<p v-if="missing.length" class="text-p-sm text-ink-amber-3">
			This report needs: {{ missing.join(", ") }}.
		</p>
	</div>
</template>

<script setup>
// The filters of a report as rows, "Company is Aerele". Stored as {fieldname: value}, the form the
// report takes; one the page has no control for is shown and kept as it is.
import { computed } from "vue";
import { Button, Combobox } from "frappe-ui";
import ReportValue from "./ReportValue.vue";
import { dayOf, filterOrder, missingFilters, words } from "@/lib/routineBuilder";

const props = defineProps({
	modelValue: { type: Object, default: () => ({}) },
	filters: { type: Array, default: () => [] },
});
const emit = defineEmits(["update:modelValue"]);

const find = (name) => props.filters.find((f) => f.fieldname === name);
const of = (name) => find(name) || { fieldname: name, label: words(name), kind: "" };
const isObject = (v) => !!v && typeof v === "object" && !Array.isArray(v);
const known = (name) => {
	const f = find(name);
	const v = props.modelValue[name];
	return !!f && !isObject(v) && (f.kind === "many" || !Array.isArray(v));
};
const said = (v) => (typeof v === "string" ? v : JSON.stringify(v));
// more than one control in the value: it gets a line of its own
const wide = (name) => {
	const f = of(name);
	if (f.kind === "many") return true;
	return (
		f.kind === "date" &&
		["date", "after", "before"].includes(dayOf(props.modelValue[name]).kind)
	);
};
const left = computed(() =>
	props.filters
		.filter((f) => !(f.fieldname in props.modelValue))
		.map((f) => ({ value: f.fieldname, label: f.label }))
);
const missing = computed(() => missingFilters(props.modelValue, props.filters));

const EMPTY = { many: () => [], check: () => 1, date: () => "{{today}}" };
const add = (name) => {
	const first = (f) => f.start ?? f.default ?? (EMPTY[f.kind] ? EMPTY[f.kind]() : "");
	const f = find(name);
	const next = { ...props.modelValue };
	// it says what may be picked, so it comes along and stands first
	const type = f.type_from && !(f.type_from in next) && find(f.type_from);
	if (type) next[type.fieldname] = first(type);
	emit("update:modelValue", { ...next, [name]: first(f) });
};
function set(name, value) {
	const next = { ...props.modelValue, [name]: value };
	// the picked records are of the type the other filter names
	for (const f of props.filters)
		if (f.type_from === name && f.fieldname in next && props.modelValue[name] !== value)
			next[f.fieldname] = f.kind === "many" ? [] : "";
	emit("update:modelValue", next);
}
const drop = (name) =>
	emit(
		"update:modelValue",
		Object.fromEntries(Object.entries(props.modelValue).filter(([k]) => k !== name))
	);
</script>
