<template>
	<div v-if="own ? sources().length : source" class="flex flex-col gap-2" data-when-box>
		<FormRow label="When">
			<Select
				class="w-full"
				data-when
				:modelValue="kind"
				:options="options"
				@update:modelValue="pick"
			/>
		</FormRow>
		<FormRow v-if="own && kind !== 'always'" label="Look at the items of">
			<Select
				class="w-full"
				data-when-source
				:modelValue="source || undefined"
				:options="sources(source)"
				placeholder="Pick a step"
				@update:modelValue="(v) => patch({ input_from: v })"
			/>
		</FormRow>
		<ConditionRows
			v-if="kind === 'only'"
			:key="source"
			need
			:filters="p.only_when"
			:fields="fields.data"
			:error="fields.error"
			@update:filters="(only_when) => patch({ only_when })"
			@ready="(ok) => emit('ready', ok)"
		/>
		<p v-if="hint" class="text-p-sm text-ink-gray-6">{{ hint }}</p>
	</div>
</template>

<script setup>
// Which items of its list a step works on: all, those that pass a condition, or the rest.
import { computed } from "vue";
import { Select } from "frappe-ui";
import ConditionRows from "./ConditionRows.vue";
import FormRow from "./FormRow.vue";
import { linesOf, pathsBefore, sourceKey, whenKind } from "@/lib/routineBuilder";
import { conditionFields, useRoutineForm } from "./useRoutineForm";

const props = defineProps({
	step: { type: Object, required: true },
	index: { type: Number, required: true },
	// the form has no source of its own (Tell me), so the list to test is picked here
	own: { type: Boolean, default: false },
});
const emit = defineEmits(["update", "ready"]);
const { form, p, patch, without, steps, sources } = useRoutineForm(props, emit);

// a condition looks at the lines of a report, never at the whole of it
const source = computed(() => linesOf(steps.value, p.value[sourceKey(props.step)] || ""));
const kind = computed(() => whenKind(props.step));
const before = computed(() => pathsBefore(steps.value, props.index, source.value));
// Tell me has no list yet: the one the nearest step with a condition works on, else the nearest
const offered = computed(() => {
	if (source.value || !props.own) return source.value;
	const lists = sources().map((o) => o.value);
	const split = lists.filter((v) => pathsBefore(steps.value, props.index, v).length);
	return split.at(-1) || lists.at(-1) || "";
});
const left = computed(() => pathsBefore(steps.value, props.index, offered.value));
const fields = computed(() => conditionFields(form, props.index, source.value));
const options = computed(() => [
	{ value: "always", label: "Always", description: "Every item" },
	{ value: "only", label: "Only when", description: "You set the condition" },
	...(left.value.length || kind.value === "otherwise"
		? [
				{
					value: "otherwise",
					label: "Otherwise",
					description: left.value.length
						? `The items that step ${left.value.join(" and ")} did not take`
						: "No earlier step has a condition on this list",
				},
		  ]
		: []),
]);
const hint = computed(() => {
	if (kind.value === "only")
		return "Other items go past this step. A later step can still use them.";
	if (kind.value !== "otherwise") return "";
	return before.value.length
		? `It takes the items that step ${before.value.join(" and ")} did not take.`
		: "No earlier step has a condition on this list. Pick Always or Only when.";
});
function pick(v) {
	const params = without("only_when", "otherwise");
	if (v === "only") params.only_when = [];
	if (v === "otherwise") params.otherwise = true;
	if (v !== "always" && !props.own) params[sourceKey(props.step)] = source.value;
	if (props.own) {
		if (v === "always") delete params.input_from;
		else params.input_from = offered.value;
	}
	emit("update", { ...props.step, params });
}
</script>
