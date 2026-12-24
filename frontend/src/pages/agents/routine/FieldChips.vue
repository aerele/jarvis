<template>
	<div class="flex flex-col gap-2">
		<div v-if="modelValue.length" class="flex flex-wrap gap-1.5">
			<span
				v-for="name in modelValue"
				:key="name"
				class="inline-flex h-7 items-center gap-1 rounded bg-surface-gray-2 pl-2 pr-1 text-base text-ink-gray-8"
			>
				{{ labelOf(name) }}
				<Button
					v-if="name !== locked"
					variant="ghost"
					class="!h-5 !w-5"
					icon="x"
					:label="`Remove ${labelOf(name)}`"
					@click="remove(name)"
				/>
			</span>
		</div>
		<Combobox
			v-if="!bare"
			class="w-full"
			:key="modelValue.length"
			:options="left"
			:modelValue="null"
			:placeholder="placeholder"
			emptyText="No field matches"
			open-on-focus
			open-on-click
			@update:modelValue="(v) => v && emit('update:modelValue', [...modelValue, String(v)])"
		/>
	</div>
</template>

<script setup>
// The fields a step uses, as chips with one box to add the next.
import { computed } from "vue";
import { Button, Combobox } from "frappe-ui";
import { words } from "@/lib/routineBuilder";

const props = defineProps({
	modelValue: { type: Array, default: () => [] },
	options: { type: Array, default: () => [] },
	locked: { type: String, default: "" },
	placeholder: { type: String, default: "Add a field" },
	bare: { type: Boolean, default: false }, // the chips alone, with no box to add one
});
const emit = defineEmits(["update:modelValue"]);
const left = computed(() => props.options.filter((o) => !props.modelValue.includes(o.value)));
const labelOf = (name) => props.options.find((o) => o.value === name)?.label || words(name);
const remove = (name) =>
	emit(
		"update:modelValue",
		props.modelValue.filter((x) => x !== name)
	);
</script>
