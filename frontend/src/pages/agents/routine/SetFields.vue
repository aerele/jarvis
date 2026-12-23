<template>
	<div class="flex flex-col gap-2" data-set-fields>
		<p v-if="error" class="text-p-sm text-ink-red-4">{{ error }}</p>
		<div v-else-if="!fields" class="text-p-sm text-ink-gray-6">Loading…</div>
		<template v-else>
			<div
				v-for="row in rows"
				:key="row.name"
				class="flex flex-col gap-2 rounded-lg border border-outline-gray-2 p-2"
				data-set-field
			>
				<div class="flex items-center gap-2">
					<span class="min-w-0 flex-1 truncate pl-1 text-base text-ink-gray-8">{{
						labelOf(row.name)
					}}</span>
					<Select
						class="w-48 shrink-0"
						:modelValue="row.from"
						:options="froms(row)"
						@update:modelValue="(v) => move(row, v)"
					/>
					<Button
						variant="ghost"
						icon="x"
						:label="`Remove ${labelOf(row.name)}`"
						@click="drop(row.name)"
					/>
				</div>
				<template v-if="row.from === 'fixed'">
					<DayValue
						v-if="meta(row.name)?.kind === 'date'"
						:modelValue="String(row.value ?? '')"
						@update:modelValue="(v) => fix(row.name, v)"
					/>
					<StartRowValue
						v-else-if="meta(row.name)"
						:row="{ value: String(row.value ?? ''), values: [] }"
						:field="meta(row.name)"
						:maxText="500"
						@change="(v) => fix(row.name, typed(meta(row.name), v.value))"
					/>
					<TextInput
						v-else
						:modelValue="String(row.value ?? '')"
						@update:modelValue="(v) => fix(row.name, v)"
					/>
				</template>
			</div>
			<Combobox
				class="w-full"
				:key="rows.length"
				:options="left"
				:modelValue="null"
				placeholder="Add a field to fill"
				open-on-focus
				open-on-click
				@update:modelValue="(v) => v && fix(String(v), '')"
			/>
			<p v-if="missing.length" class="text-p-sm text-ink-gray-6">
				A new {{ doctype }} may also need: {{ missing.join(", ") }}.
			</p>
		</template>
	</div>
</template>

<script setup>
// The fields a change fills. Each value is fixed, or comes from the step it works on under the same
// name: a field of the records, or an answer the writing step gives (the page adds that answer).
import { computed } from "vue";
import { Button, Combobox, Select, TextInput } from "frappe-ui";
import StartRowValue from "@/pages/agents/components/StartRowValue.vue";
import DayValue from "./DayValue.vue";
import { words } from "@/lib/routineBuilder";

const props = defineProps({
	doctype: { type: String, required: true },
	fields: { type: Object, default: null },
	error: { type: String, default: "" },
	taken: { type: Array, default: () => [] }, // names the step before gives
	given: { type: Array, default: () => [] }, // names set in another way (rows, an earlier change)
	sourceStep: { type: Number, default: 0 }, // the number of the step it works on
	writer: { type: String, default: "" }, // the writing step that can give a new answer
	names: { type: Array, default: () => [] },
	defaults: { type: Object, default: () => ({}) },
});
const emit = defineEmits(["change", "write"]);

const rows = computed(() => [
	...props.names.map((name) => ({ name, from: "item" })),
	...Object.entries(props.defaults).map(([name, value]) => ({ name, from: "fixed", value })),
]);
const meta = (name) => props.fields.write.find((f) => f.fieldname === name);
const labelOf = (name) => meta(name)?.label || words(name);
const left = computed(() =>
	props.fields.write
		.filter((f) => !rows.value.some((r) => r.name === f.fieldname))
		.map((f) => ({ value: f.fieldname, label: f.label }))
);
const missing = computed(() =>
	props.fields.write
		.filter(
			(f) =>
				f.reqd &&
				!rows.value.some((r) => r.name === f.fieldname) &&
				!props.given.includes(f.fieldname)
		)
		.map((f) => f.label)
);
function froms(row) {
	const out = [{ value: "fixed", label: "Always the same" }];
	if (props.taken.includes(row.name) || row.from === "item")
		out.push({
			value: "item",
			label: props.sourceStep ? `From step ${props.sourceStep}` : "From what started it",
		});
	else if (props.writer) out.push({ value: "write", label: "Written by Jarvis" });
	return out;
}
const typed = (f, v) => (["number", "check"].includes(f.kind) && v !== "" ? Number(v) : v);
const without = (name) => ({
	names: props.names.filter((n) => n !== name),
	defaults: Object.fromEntries(Object.entries(props.defaults).filter(([k]) => k !== name)),
});
const drop = (name) => emit("change", without(name));
function fix(name, value) {
	const next = without(name);
	const at = Object.keys(props.defaults).indexOf(name);
	const entries = Object.entries(next.defaults);
	entries.splice(at < 0 ? entries.length : at, 0, [name, value]);
	emit("change", { names: next.names, defaults: Object.fromEntries(entries) });
}
function move(row, to) {
	if (to === "fixed") return fix(row.name, "");
	const next = without(row.name);
	emit("change", { ...next, names: [...next.names, row.name] });
	if (to === "write") emit("write", row.name);
}
</script>
