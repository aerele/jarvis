<template>
	<ul class="max-h-80 divide-y overflow-y-auto text-sm text-ink-gray-7">
		<li v-for="(item, i) in items" :key="i" class="flex flex-col gap-1 py-2" data-gate-item>
			<div v-for="(value, field) in item" :key="field" :data-gate-field="field">
				<div class="text-xs text-ink-gray-5">{{ labelOf(field) }}</div>
				<div data-gate-value class="whitespace-pre-wrap break-words text-ink-gray-8">
					{{ shown(value) }}
				</div>
			</div>
		</li>
	</ul>
</template>

<script setup>
// The changes of a run as the approval card shows them: one block per record, one line per
// field with the DocType's label. Used by the approval card and by the result of a test run.
const props = defineProps({
	items: { type: Array, default: () => [] },
	labels: { type: Object, default: () => ({}) },
});

// A text shows as it is; a number, yes/no, list or empty value shows as JSON text.
function shown(value) {
	return typeof value === "string" ? value : JSON.stringify(value);
}

// The DocType's field label from the server; without one, the key made readable.
function labelOf(field) {
	const label = props.labels && props.labels[field];
	if (label) return label;
	const text = String(field).replace(/_/g, " ").trim();
	return text.charAt(0).toUpperCase() + text.slice(1);
}
</script>
