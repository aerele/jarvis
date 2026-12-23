<template>
	<div class="flex flex-col gap-2" data-pairs>
		<div v-for="([left, right], i) in pairs" :key="i" class="flex items-center gap-2">
			<div class="min-w-0 flex-1">
				<Combobox
					class="w-full"
					:options="leftOptions"
					:modelValue="left || null"
					placeholder="Pick a field"
					open-on-focus
					open-on-click
					@update:modelValue="(v) => v && change(i, String(v), right)"
				/>
			</div>
			<span class="shrink-0 text-base text-ink-gray-6">is</span>
			<Select
				class="min-w-0 flex-1"
				:modelValue="right || undefined"
				:options="rightOptions"
				placeholder="Pick a value"
				@update:modelValue="(v) => change(i, left, String(v))"
			/>
			<Button
				v-if="pairs.length > 1"
				variant="ghost"
				icon="x"
				label="Remove"
				@click="send(pairs.filter((_, n) => n !== i))"
			/>
		</div>
		<div v-if="pairs.length < 3 && pairs.every((p) => p[0] && p[1])">
			<Button
				variant="ghost"
				iconLeft="plus"
				label="Add another match"
				@click="draft = true"
			/>
		</div>
	</div>
</template>

<script setup>
// 1 to 3 pairs "field of the record is value of the item", stored as {field: key}.
import { computed, ref } from "vue";
import { Button, Combobox, Select } from "frappe-ui";

const props = defineProps({
	modelValue: { type: Object, default: () => ({}) },
	leftOptions: { type: Array, default: () => [] },
	rightOptions: { type: Array, default: () => [] },
});
const emit = defineEmits(["update:modelValue"]);
const draft = ref(false);
const pairs = computed(() => {
	const all = Object.entries(props.modelValue);
	return draft.value || !all.length ? [...all, ["", ""]] : all;
});
function change(i, left, right) {
	send(pairs.value.map((p, n) => (n === i ? [left, right] : p)));
}
function send(next) {
	draft.value = false;
	emit("update:modelValue", Object.fromEntries(next.filter(([left]) => left)));
}
</script>
