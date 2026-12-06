<template>
	<div class="flex flex-col gap-3" data-start-rows>
		<div v-if="custom" class="flex flex-col gap-2" data-start-custom>
			<p class="text-p-base text-ink-gray-9">{{ custom.text }}</p>
			<p class="text-p-sm text-ink-gray-5">
				This condition was set another way. Saving here keeps it.
			</p>
			<div>
				<Button
					variant="ghost"
					label="Set a new condition"
					data-replace-condition
					@click="emit('replace')"
				/>
			</div>
		</div>
		<template v-else>
			<p v-if="error" class="text-p-base text-ink-red-4">{{ error }}</p>
			<div v-else-if="!fields" class="text-p-sm text-ink-gray-5">Loading…</div>
			<template v-else>
				<div
					v-for="row in rows"
					:key="row.key"
					class="flex flex-col gap-2 rounded-lg border border-outline-gray-2 p-2"
					data-start-row
				>
					<div class="flex items-center gap-2">
						<div class="min-w-0 flex-1">
							<Combobox
								data-row-field
								:options="fieldOptions"
								:modelValue="row.field || null"
								placeholder="Pick a field"
								emptyText="No field matches"
								open-on-focus
								open-on-click
								@focus="selectText"
								@update:modelValue="(v) => v && pickField(row, String(v))"
							/>
						</div>
						<Button
							variant="ghost"
							icon="x"
							label="Remove this condition"
							aria-label="Remove this condition"
							data-remove-row
							@click="remove(row)"
						/>
					</div>
					<div class="flex items-start gap-2">
						<div class="w-40 shrink-0">
							<Select
								data-row-op
								:modelValue="row.op"
								:options="opOptions(row)"
								@update:modelValue="
									(v) => patch(row, { op: v, value: '', values: [] })
								"
							/>
						</div>
						<StartRowValue
							v-if="fieldOf(row)"
							:row="row"
							:field="fieldOf(row)"
							:count="takes(fields, row)"
							:maxText="fields.max_text"
							@change="(p) => patch(row, p)"
						/>
					</div>
				</div>
				<div v-if="rows.length < fields.max_rows">
					<Button
						variant="ghost"
						iconLeft="plus"
						label="Add a condition"
						data-add-row
						@click="add"
					/>
				</div>
				<p v-if="rows.length >= 2" class="text-p-sm text-ink-gray-5">
					All of these must be true.
				</p>
			</template>
		</template>
	</div>
</template>

<script setup>
// The condition of a record start as rows: Field, test, value. The rows live in the Dialog; this
// shows them and sends the whole new list up. A condition the rows cannot say is shown read-only.
import { computed } from "vue";
import { Button, Combobox, Select } from "frappe-ui";
import StartRowValue from "./StartRowValue.vue";
import { blankRow, fieldOf as lookup, opsFor, takes } from "@/lib/startControls";

const props = defineProps({
	fields: { type: Object, default: null },
	error: { type: String, default: "" },
	startKind: { type: String, required: true },
	rows: { type: Array, default: () => [] },
	custom: { type: Object, default: null },
});
const emit = defineEmits(["update:rows", "replace"]);

const fieldOptions = computed(() =>
	((props.fields && props.fields.fields) || []).map((f) => ({
		value: f.fieldname,
		label: f.label,
	}))
);
// Typing replaces what is there: the field selects its text when it gets focus.
const selectText = (e) => e && e.target && e.target.select && e.target.select();
const fieldOf = (row) => lookup(props.fields, row.field);
const opOptions = (row) =>
	opsFor(props.fields, row.field, props.startKind).map((o) => ({ value: o.op, label: o.label }));

const send = (rows) => emit("update:rows", rows);
const patch = (row, p) => send(props.rows.map((r) => (r === row ? { ...r, ...p } : r)));
const remove = (row) => send(props.rows.filter((r) => r !== row));
const add = () => send([...props.rows, blankRow(props.fields, props.startKind)]);

function pickField(row, name) {
	const ops = opsFor(props.fields, name, props.startKind);
	patch(row, { field: name, op: ops[0] ? ops[0].op : "", value: "", values: [] });
}
</script>
