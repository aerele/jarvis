<template>
	<div class="flex flex-col gap-2" data-conditions>
		<p v-if="error" class="text-p-sm text-ink-red-4">{{ error }}</p>
		<div v-else-if="!fields" class="text-p-sm text-ink-gray-6">Loading…</div>
		<template v-else-if="custom">
			<p class="text-p-sm text-ink-gray-7">
				These conditions were set another way. Saving here keeps them.
			</p>
			<div><Button label="Set new conditions" @click="replace" /></div>
		</template>
		<template v-else>
			<div
				v-for="row in rows"
				:key="row.key"
				class="flex flex-col gap-2 rounded-lg border border-outline-gray-2 p-2"
				data-condition
			>
				<div class="flex items-center gap-2">
					<div class="min-w-0 flex-1">
						<Combobox
							class="w-full"
							:options="fieldOptions"
							:modelValue="row.field || null"
							placeholder="Pick a field"
							open-on-focus
							open-on-click
							@focus="(e) => e?.target?.select?.()"
							@update:modelValue="(v) => v && pickField(row, String(v))"
						/>
					</div>
					<Button
						v-if="!need || rows.length > 1"
						variant="ghost"
						icon="x"
						label="Remove this condition"
						@click="set(rows.filter((r) => r !== row))"
					/>
				</div>
				<div class="flex items-start gap-2" :class="isDay(row) && 'flex-wrap'">
					<Select
						:class="isDay(row) ? 'w-full' : 'w-40 shrink-0'"
						:modelValue="row.op"
						:options="ops(row)"
						@update:modelValue="(op) => patch(row, { op, value: '', values: [] })"
					/>
					<DayValue
						v-if="isDay(row)"
						:modelValue="row.value"
						@update:modelValue="(value) => patch(row, { value })"
					/>
					<StartRowValue
						v-else-if="fieldOf(fields, row.field)"
						:row="row"
						:field="fieldOf(fields, row.field)"
						:count="takes(fields, row)"
						:maxText="fields.max_text"
						@change="(v) => patch(row, v)"
					/>
				</div>
			</div>
			<div v-if="rows.length < 10">
				<Button variant="ghost" iconLeft="plus" label="Add a condition" @click="add" />
			</div>
			<p v-if="!complete" class="text-p-sm text-ink-amber-3">Fill in every condition.</p>
		</template>
	</div>
</template>

<script setup>
// The conditions of a read as rows: field, test, value. The rows live here while the person types;
// the stored filters change only when every row is complete (`ready` tells the page).
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { Button, Combobox, Select } from "frappe-ui";
import StartRowValue from "@/pages/agents/components/StartRowValue.vue";
import DayValue from "./DayValue.vue";
import { blankRow, fieldOf, opsFor, takes } from "@/lib/startControls";
import { conditionsComplete, filtersFromRows, rowsFromFilters } from "@/lib/routineBuilder";

const START = "state_reached"; // every test but "changed in this save"
const props = defineProps({
	filters: { type: [Array, Object], default: null },
	fields: { type: Object, default: null },
	error: { type: String, default: "" },
	// at least one row: the form opens with an empty one
	need: { type: Boolean, default: false },
});
const emit = defineEmits(["update:filters", "ready"]);
const rows = ref([]);
const custom = ref(false);
let sent = null;

const complete = computed(() => !props.fields || conditionsComplete(rows.value, props.fields));
const fieldOptions = computed(() =>
	(props.fields?.fields || []).map((f) => ({ value: f.fieldname, label: f.label }))
);
const kind = (row) => fieldOf(props.fields, row.field)?.kind;
const isDay = (row) => kind(row) === "date" && takes(props.fields, row) === "one";
const ops = (row) =>
	opsFor(props.fields, row.field, START).map((o) => ({ value: o.op, label: o.label }));

function set(next) {
	rows.value = next;
	emit("ready", complete.value);
	if (!complete.value) return;
	sent = JSON.stringify(filtersFromRows(next, props.fields));
	emit("update:filters", JSON.parse(sent));
}
const patch = (row, v) => set(rows.value.map((r) => (r === row ? { ...r, ...v } : r)));
const add = () => set([...rows.value, blankRow(props.fields, START)]);
function pickField(row, name) {
	const first = opsFor(props.fields, name, START)[0];
	patch(row, { field: name, op: first ? first.op : "", value: "", values: [] });
}
function replace() {
	custom.value = false;
	if (props.need) add();
	else set([]);
}
watch(
	() => [props.fields, props.filters],
	() => {
		if (!props.fields || (sent !== null && sent === JSON.stringify(props.filters || [])))
			return;
		const found = rowsFromFilters(props.filters, props.fields);
		custom.value = !found;
		rows.value = found || [];
		sent = JSON.stringify(props.filters || []);
		if (props.need && found && !found.length) add();
	},
	{ immediate: true }
);
// a half-filled row goes with this form, so it must not hold the page's Save shut
onBeforeUnmount(() => emit("ready", true));
</script>
