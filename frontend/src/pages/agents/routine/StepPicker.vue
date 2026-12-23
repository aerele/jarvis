<template>
	<div class="flex flex-col gap-4 p-6" data-picker>
		<div class="flex items-start gap-2">
			<div class="min-w-0 flex-1">
				<h2 class="text-lg font-semibold text-ink-gray-9">Add a step</h2>
				<p class="mt-1 text-p-sm text-ink-gray-6">{{ where }}</p>
			</div>
			<Button variant="ghost" icon="x" label="Close" @click="emit('close')" />
		</div>
		<TextInput v-model="query" placeholder="Search steps" aria-label="Search steps">
			<template #prefix
				><FeatherIcon name="search" class="size-4 text-ink-gray-5"
			/></template>
		</TextInput>
		<div v-for="g in groups" :key="g.key" class="flex flex-col gap-2">
			<h3 class="text-sm font-medium text-ink-gray-8">{{ g.label }}</h3>
			<p v-if="g.note" class="text-p-sm text-ink-gray-6">{{ g.note }}</p>
			<div class="grid grid-cols-2 gap-2">
				<Button
					v-for="t in g.types"
					:key="t.type"
					class="!justify-start"
					variant="outline"
					:iconLeft="t.icon"
					:label="t.label"
					:disabled="!t.ok"
					:data-type="t.type"
					@click="emit('pick', t.type)"
				/>
			</div>
		</div>
		<p v-if="!groups.length" class="text-p-base text-ink-gray-6">No step matches.</p>
	</div>
</template>

<script setup>
// The steps the engine has, in four groups. One that may not stand at this place is shown switched
// off with the reason, so nobody looks for it.
import { computed, ref } from "vue";
import { Button, FeatherIcon, TextInput } from "frappe-ui";
import { GROUPS, mayStand, NO_FORM, STEP_TYPES, stepName } from "@/lib/routineBuilder";

const props = defineProps({
	steps: { type: Array, required: true },
	index: { type: Number, required: true },
	known: { type: Array, default: () => [] }, // the step types this server has
});
const emit = defineEmits(["pick", "close"]);
const query = ref("");
const where = computed(() =>
	props.index
		? `After step ${stepName(props.steps, props.index - 1).replace(". ", ", ")}`
		: "The first step"
);
const NOTES = {
	change: "These go at the end. Press the last + to add one.",
	other: "Reading and thinking come before the changes.",
};
const groups = computed(() => {
	const q = query.value.trim().toLowerCase();
	return GROUPS.map((g) => {
		const types = Object.entries(STEP_TYPES)
			.filter(
				([type, t]) =>
					t.group === g.key && props.known.includes(type) && !NO_FORM.includes(type)
			)
			.filter(([, t]) => !q || t.label.toLowerCase().includes(q))
			.map(([type, t]) => ({ ...t, type, ok: mayStand(type, props.steps, props.index) }));
		const shut = types.some((t) => !t.ok);
		return { ...g, types, note: shut ? NOTES[g.key] || NOTES.other : "" };
	}).filter((g) => g.types.length);
});
</script>
