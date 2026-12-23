<template>
	<div class="flex min-w-0 flex-1 gap-2">
		<Select
			class="min-w-0 flex-1"
			:modelValue="day.kind"
			:options="DAY_KINDS"
			@update:modelValue="pick"
		/>
		<TextInput
			v-if="day.kind === 'after' || day.kind === 'before'"
			class="w-20 shrink-0"
			type="number"
			aria-label="Number of days"
			:modelValue="day.days"
			@update:modelValue="(v) => emit('update:modelValue', dayValue({ ...day, days: v }))"
		/>
		<TextInput
			v-if="day.kind === 'date'"
			class="w-36 shrink-0"
			type="date"
			aria-label="Date"
			:modelValue="day.date"
			@update:modelValue="(v) => emit('update:modelValue', v)"
		/>
	</div>
</template>

<script setup>
// A day: one that moves with the run ("7 days after the run") or a fixed date.
import { computed } from "vue";
import { Select, TextInput } from "frappe-ui";
import { DAY_KINDS, dayOf, dayValue } from "@/lib/routineBuilder";

const props = defineProps({ modelValue: { type: String, default: "" } });
const emit = defineEmits(["update:modelValue"]);
const day = computed(() => dayOf(props.modelValue));
const pick = (kind) =>
	emit("update:modelValue", dayValue({ kind, days: day.value.days || 7, date: "" }));
</script>
