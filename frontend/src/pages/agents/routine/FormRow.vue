<template>
	<div>
		<label class="mb-1.5 block text-xs text-ink-gray-6">{{ label }}</label>
		<slot />
		<p v-if="hint" class="mt-1.5 text-p-sm text-ink-gray-6">{{ hint }}</p>
	</div>
</template>

<script setup>
defineProps({ label: { type: String, required: true }, hint: { type: String, default: "" } });
</script>
