<template>
	<div v-if="count !== 'none'" class="min-w-0 flex-1" data-row-value>
		<template v-if="count === 'list'">
			<div v-if="field.kind === 'choice'" class="flex flex-col gap-1.5" data-row-choices>
				<Checkbox
					v-for="o in field.options || []"
					:key="String(o.value)"
					:label="o.label"
					:modelValue="row.values.includes(String(o.value))"
					@update:modelValue="(on) => toggle(String(o.value), on)"
				/>
			</div>
			<TextInput
				v-else
				data-row-list
				:modelValue="row.value"
				placeholder="Separate with commas"
				@update:modelValue="(v) => emit('change', { value: v })"
			/>
		</template>
		<Select
			v-else-if="field.kind === 'check'"
			data-row-one
			:modelValue="row.value || undefined"
			:options="YES_NO"
			placeholder="Pick one"
			@update:modelValue="(v) => emit('change', { value: String(v) })"
		/>
		<Select
			v-else-if="field.kind === 'choice'"
			data-row-one
			:modelValue="row.value || undefined"
			:options="choices"
			placeholder="Pick one"
			@update:modelValue="(v) => emit('change', { value: String(v) })"
		/>
		<Combobox
			v-else-if="field.kind === 'link'"
			data-row-one
			:options="linkOptions"
			:loading="link.loading.value"
			:modelValue="row.value || null"
			placeholder="Search"
			open-on-focus
			@focus="link.prime"
			@update:query="link.onQuery"
			@update:modelValue="(v) => emit('change', { value: v ? String(v) : '' })"
		/>
		<TextInput
			v-else
			data-row-one
			:type="inputType"
			:modelValue="row.value"
			:maxlength="field.kind === 'text' ? maxText : undefined"
			@update:modelValue="(v) => emit('change', { value: v })"
		/>
	</div>
</template>

<script setup>
// The value of one condition row, by the field's kind and by how many values the test takes.
// Every control is a frappe-ui one; a date is the browser's own date input inside the frappe-ui
// TextInput (a DatePicker popover sits outside the Dialog's focus trap).
import { computed, onBeforeUnmount, onMounted } from "vue";
import { Checkbox, Combobox, Select, TextInput } from "frappe-ui";
import { searchLink } from "@/api";
import { useLinkSearch } from "@/composables/useLinkSearch";
import { YES_NO } from "@/lib/startControls";

const props = defineProps({
	row: { type: Object, required: true },
	field: { type: Object, required: true },
	count: { type: String, default: "one" },
	maxText: { type: Number, default: 140 },
});
const emit = defineEmits(["change"]);

const inputType = computed(() =>
	props.field.kind === "number" ? "number" : props.field.kind === "date" ? "date" : "text"
);
const choices = computed(() =>
	(props.field.options || []).map((o) => ({ value: String(o.value), label: o.label }))
);

const link = useLinkSearch((q) => searchLink(props.field.link_doctype, q, 20), {
	mapper: (rows) => (rows || []).map((x) => ({ label: x.value, value: x.value })),
});
const linkOptions = computed(() => {
	const rows = link.options.value;
	const v = props.row.value;
	return v && !rows.some((r) => r.value === v) ? [{ label: v, value: v }, ...rows] : rows;
});

function toggle(value, on) {
	const set = new Set(props.row.values);
	if (on) set.add(value);
	else set.delete(value);
	emit("change", { values: [...set] });
}
onMounted(() => {
	if (props.field.kind === "link" && props.count !== "none") link.prime();
});
onBeforeUnmount(() => link.cleanup());
</script>
